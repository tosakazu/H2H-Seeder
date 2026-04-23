#!/usr/bin/env python3
"""H2H 回避シーディング本体 (Serpentine + Simulated Annealing)。

ランキングJSONLと参加者TSVを受け取り、サーペンタイン配置を初期解とする
Simulated Annealing により、同プールに近接過去の対戦相手が集まる度合い
(H2Hペナルティ) を最小化するシード CSV を出力する。

- 第一シード (within_pool_seed=1) はデフォルトで固定
  (``--shift-constraint "1:N"`` (N >= 1) を明示指定すると swap 候補に含める)
- スワップは同じ within_pool_seed 行内でのみ発生 (プール内順位を保存)
- シフト制約 / move_penalty / priority_pair をサポート

使用例:
    python -m src.seeder \
        --participants participants.txt \
        --ranking ranking.jsonl \
        --matches matches.jsonl \
        --pools 8 --h2h-days 180 \
        --iterations 50000 --restarts 3 \
        --out seeding.csv
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import itertools
import json
import math
import random
from collections import defaultdict
from pathlib import Path
from typing import Callable


# ---------------------------------------------------------------------------
# 入力ファイル読み込み
# ---------------------------------------------------------------------------
def load_participants(path: Path) -> list[int]:
    """参加者ファイル (TSV) を読み込み、user_id のリストを返す。

    フォーマット (TAB区切り、`#` 行頭コメント可):
        user_id<TAB>display_name
        12345<TAB>プレイヤーA
        67890<TAB>プレイヤーB

    後方互換: 列数が 3 以上の場合は 2 列目を user_id とする (seed_num<TAB>uid<TAB>display)。
    """
    uids: list[int] = []
    seen: set[int] = set()
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.rstrip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 2:
                # 1列のみ: user_id そのもの
                try:
                    uid = int(parts[0])
                except ValueError:
                    continue
            else:
                # 2列目を user_id として扱う
                # (1列目が seed番号 or user_id のどちらでも動くよう、int化できる方を採用)
                try:
                    uid = int(parts[0])
                    # parts[1] が数値でない場合 → parts[0] が uid、parts[1] が display
                    try:
                        int(parts[1])
                        # 両方 int: parts[1] を user_id とみなす (レガシー形式: seed\tuid\tdisplay)
                        uid = int(parts[1])
                    except ValueError:
                        pass
                except ValueError:
                    try:
                        uid = int(parts[1])
                    except ValueError:
                        continue
            if uid in seen:
                continue
            seen.add(uid)
            uids.append(uid)
    return uids


def load_ranking(path: Path) -> dict[int, dict]:
    """ランキング JSONL を読み込み、{user_id: record} を返す。

    各行に最低 `user_id` と `rank` が必要。`display`, `final_score` 等は任意。
    """
    idx: dict[int, dict] = {}
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            d = json.loads(line)
            idx[int(d["user_id"])] = d
    return idx


def rank_participants(participants: list[int], ranking: dict[int, dict]) -> list[int]:
    """参加者をランキング順に並べる。未掲載プレイヤーは末尾に (参加者ファイル順)。"""
    ranked = [(p, ranking[p]["rank"]) for p in participants if p in ranking]
    unranked = [p for p in participants if p not in ranking]
    ranked.sort(key=lambda x: x[1])
    return [uid for uid, _ in ranked] + unranked


# ---------------------------------------------------------------------------
# H2H データ読み込み (汎用 JSONL)
# ---------------------------------------------------------------------------
def load_matches(
    path: Path,
    participants: set[int],
    eval_date: dt.datetime,
    days: int,
) -> dict[tuple[int, int], list[dt.date]]:
    """汎用 JSONL から H2H 日付リストを構築する。

    各行に最低必要なフィールド:
      - winner_id (int), loser_id (int)
      - timestamp (unix秒, int) または date (ISO8601, 例 "2025-03-01")

    ``eval_date - days`` 以降、``eval_date`` 以前の試合のみ採用。
    参加者でない側を含む試合は捨てる。
    """
    since = (eval_date - dt.timedelta(days=days)).date()
    until = eval_date.date()
    h2h: dict[tuple[int, int], list[dt.date]] = defaultdict(list)

    if not path.exists():
        return h2h

    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                m = json.loads(line)
            except json.JSONDecodeError:
                continue
            try:
                wid = int(m["winner_id"])
                lid = int(m["loser_id"])
            except (KeyError, ValueError, TypeError):
                continue
            if wid == lid:
                continue
            if wid not in participants or lid not in participants:
                continue
            mdate: dt.date | None = None
            if "timestamp" in m and m["timestamp"] is not None:
                try:
                    mdate = dt.datetime.fromtimestamp(int(m["timestamp"])).date()
                except (OSError, ValueError, TypeError):
                    mdate = None
            if mdate is None and "date" in m:
                try:
                    mdate = dt.date.fromisoformat(str(m["date"]))
                except ValueError:
                    mdate = None
            if mdate is None:
                continue
            if mdate < since or mdate > until:
                continue
            key = (min(wid, lid), max(wid, lid))
            h2h[key].append(mdate)
    return h2h


# ---------------------------------------------------------------------------
# サーペンタイン (snake) シーディング
# ---------------------------------------------------------------------------
def serpentine_assignment(ordered_uids: list[int], num_pools: int) -> list[list[int]]:
    """サーペンタイン (snake) 配置。

    global rank 1..K を Pool 0..K-1、K+1..2K を Pool K-1..0、と交互に配置する。

    Args:
        ordered_uids: ランキング順に並んだ user_id のリスト。
        num_pools: プール数 K (1 以上)。

    Returns:
        pools[pool_idx] = [uid_at_seed_1, uid_at_seed_2, ...]

    Raises:
        ValueError: num_pools が 1 未満の場合。
    """
    if num_pools < 1:
        raise ValueError(
            f"プール数 (num_pools) は 1 以上を指定してください (受け取った値: {num_pools})"
        )
    pools: list[list[int]] = [[] for _ in range(num_pools)]
    for idx, uid in enumerate(ordered_uids):
        layer = idx // num_pools    # 0, 1, 2, ...
        offset = idx % num_pools     # 0..K-1
        pool_idx = offset if (layer % 2 == 0) else (num_pools - 1 - offset)
        pools[pool_idx].append(uid)
    return pools


def pools_to_slots(pools: list[list[int]]) -> list[list[int | None]]:
    """pools を slots[within_pool_seed][pool_idx] の形に変形する。

    プール長が揃わない場合は None で埋める。
    """
    max_seed = max(len(p) for p in pools)
    slots = [[None] * len(pools) for _ in range(max_seed)]
    for pi, pool in enumerate(pools):
        for wi, uid in enumerate(pool):
            slots[wi][pi] = uid
    return slots


def slots_to_pools(slots: list[list[int | None]]) -> list[list[int]]:
    """pools_to_slots の逆変換。"""
    num_pools = len(slots[0]) if slots else 0
    pools: list[list[int]] = [[] for _ in range(num_pools)]
    for row in slots:
        for pi, uid in enumerate(row):
            if uid is not None:
                pools[pi].append(uid)
    return pools


# ---------------------------------------------------------------------------
# 評価関数 (差し替え可能)
# ---------------------------------------------------------------------------
DateList = list[dt.date]
EvalFn = Callable[[DateList], float]


def eval_raw_count(dates: DateList) -> float:
    """単純な対戦回数カウント。"""
    return float(len(dates))


def make_eval_recency_weighted(half_life_days: float, ref_date: dt.date) -> EvalFn:
    """半減期方式: weight = 0.5 ^ (age / half_life)。"""
    def fn(dates: DateList) -> float:
        total = 0.0
        for d in dates:
            age = (ref_date - d).days
            total += 0.5 ** (max(0, age) / half_life_days)
        return total
    return fn


def make_eval_count_plus_recent(
    ref_date: dt.date,
    recent_days: int = 30,
    recent_multiplier: float = 4.0,
) -> EvalFn:
    """pair_score = count + recent_multiplier × (recent_days 以内の試合数)。"""
    def fn(dates: DateList) -> float:
        base = 0.0
        recent_bonus = 0.0
        for d in dates:
            base += 1.0
            age = (ref_date - d).days
            if age <= recent_days:
                recent_bonus += 1.0
        return base + recent_multiplier * recent_bonus
    return fn


def make_eval_tiered(
    ref_date: dt.date,
    tiers: list[tuple[int, float]] | None = None,
) -> EvalFn:
    """tiered 方式: 経過日数を階段状に重み付け。

    ``tiers`` は (max_age_days, weight) の昇順リスト。最初に age <= max_age を満たす段の weight を採用。
    最後の段より古い試合は 0 (無視)。

    デフォルト (DELTA Open 運用で使用した設定):
      - 0..30   日: 5.0
      - 30..60  日: 4.0
      - 60..90  日: 3.0
      - 90..149 日: 2.0
      - 150..365 日: 1.0
      - >365    日: 0
    """
    if tiers is None:
        tiers = [(30, 5.0), (60, 4.0), (90, 3.0), (149, 2.0), (365, 1.0)]
    tiers = sorted(tiers, key=lambda x: x[0])

    def fn(dates: DateList) -> float:
        total = 0.0
        for d in dates:
            age = max(0, (ref_date - d).days)
            for max_age, w in tiers:
                if age <= max_age:
                    total += w
                    break
        return total
    return fn


# ---------------------------------------------------------------------------
# エネルギー関数
# ---------------------------------------------------------------------------
# priority_pair で boost したペアのマルチプライヤ ({(min_uid, max_uid): multiplier})
_PAIR_MULTIPLIERS: dict[tuple[int, int], float] = {}


def set_priority_pairs(pairs: dict[tuple[int, int], float]) -> None:
    """priority_pair のマルチプライヤをセット (CLI以外から呼ぶ場合)。"""
    _PAIR_MULTIPLIERS.clear()
    _PAIR_MULTIPLIERS.update(pairs)


def pool_pair_scores(pool: list[int], h2h: dict, eval_fn: EvalFn) -> list[float]:
    """単一プールの非ゼロ per-pair スコア列。

    _PAIR_MULTIPLIERS に登録されたペアには multiplier を乗じる。
    過去 H2H が無くとも priority_pair に含まれるペアは、multiplier を合成スコアとして加える。
    """
    scores: list[float] = []
    for a, b in itertools.combinations(pool, 2):
        key = (min(a, b), max(a, b))
        if key in h2h:
            s = eval_fn(h2h[key]) * _PAIR_MULTIPLIERS.get(key, 1.0)
            if s > 0:
                scores.append(s)
    for a, b in itertools.combinations(pool, 2):
        key = (min(a, b), max(a, b))
        if key not in h2h and key in _PAIR_MULTIPLIERS:
            scores.append(_PAIR_MULTIPLIERS[key])
    return scores


def pool_stats(pool: list[int], h2h: dict, eval_fn: EvalFn) -> tuple[float, float]:
    """単一プールの (sum, max) per-pair スコア。"""
    scores = pool_pair_scores(pool, h2h, eval_fn)
    if not scores:
        return 0.0, 0.0
    return sum(scores), max(scores)


def pool_energy(pool: list[int], h2h: dict, eval_fn: EvalFn) -> float:
    """レガシー/テスト用: プール毎の sum のみを返す。"""
    return pool_stats(pool, h2h, eval_fn)[0]


def total_energy(
    pools: list[list[int]],
    h2h: dict,
    eval_fn: EvalFn,
    max_penalty: float = 0.0,
) -> float:
    """E = sum(pair_scores) + max_penalty × max(pair_scores globally)。"""
    sums = []
    maxes = []
    for p in pools:
        s, m = pool_stats(p, h2h, eval_fn)
        sums.append(s)
        maxes.append(m)
    g_sum = sum(sums)
    g_max = max(maxes) if maxes else 0.0
    return g_sum + max_penalty * g_max


# ---------------------------------------------------------------------------
# Simulated Annealing (SA)
# ---------------------------------------------------------------------------
def simulated_anneal(
    slots: list[list[int | None]],
    h2h: dict,
    eval_fn: EvalFn,
    iterations: int = 50000,
    t_start: float = 2.0,
    t_end: float = 0.01,
    seed: int = 42,
    verbose: bool = True,
    max_penalty: float = 0.0,
    shift_constraints: dict[int, int] | None = None,
    move_penalty: float = 0.0,
    on_new_best: Callable[[list[list[int | None]], float], None] | None = None,
) -> tuple[list[list[int | None]], list[float]]:
    """SA 本体。同じ within_pool_seed 行 (0行目を除く) の中でのみスワップする。

    Energy = sum(pair_scores) + max_penalty × max(pair_scores) + move_penalty × total_moves。
    sum / max は per-pool キャッシュで差分更新することで効率化。

    Returns:
        (final_slots, energy_history_sampled)
    """
    rng = random.Random(seed)
    num_pools = len(slots[0])
    shift_constraints = shift_constraints or {}

    # 各プレイヤーの初期プール (0-indexed) を記録 (shift制約・move_penaltyのため)
    initial_pool_by_uid: dict[int, int] = {}
    for r_idx, row in enumerate(slots):
        for p_idx, uid in enumerate(row):
            if uid is not None:
                initial_pool_by_uid[uid] = p_idx

    # スワップ対象行: row に 2 人以上居る行のみ対象。
    # 第 1 シード (row 0) はデフォルトで固定。shift_constraints に明示指定があれば swap 候補に含める
    # (例: --shift-constraint "1:1" → shift_constraints={0: 1} により row 0 も動く)。
    swap_rows = [r for r in range(len(slots)) if sum(1 for u in slots[r] if u is not None) >= 2]
    if 0 not in shift_constraints:
        swap_rows = [r for r in swap_rows if r != 0]
    if not swap_rows:
        return slots, []

    pools = slots_to_pools(slots)
    pool_sum = [0.0] * num_pools
    pool_max = [0.0] * num_pools
    for pi, p in enumerate(pools):
        s, m = pool_stats(p, h2h, eval_fn)
        pool_sum[pi] = s
        pool_max[pi] = m

    total_move_cost = 0

    def compute_total(psum, pmax, move_cost):
        return sum(psum) + max_penalty * (max(pmax) if pmax else 0.0) + move_penalty * move_cost

    total_e = compute_total(pool_sum, pool_max, total_move_cost)
    history = [total_e]
    best_e = total_e
    best_slots = [row[:] for row in slots]

    def h2h_only_energy(psum, pmax):
        return sum(psum) + max_penalty * (max(pmax) if pmax else 0.0)

    best_h2h_e = h2h_only_energy(pool_sum, pool_max)

    log_ratio = math.log(t_end / t_start) / max(1, iterations)
    accepted = 0
    proposed = 0

    for step in range(iterations):
        T = t_start * math.exp(log_ratio * step)
        row = rng.choice(swap_rows)
        candidates = [p for p in range(num_pools) if slots[row][p] is not None]
        if len(candidates) < 2:
            continue
        i, j = rng.sample(candidates, 2)
        uid_i = slots[row][i]
        uid_j = slots[row][j]

        # シフト制約: スワップ後の pool_idx が初期プールから max_shift 以内に収まること
        max_shift = shift_constraints.get(row)
        if max_shift is not None:
            init_i = initial_pool_by_uid.get(uid_i)
            init_j = initial_pool_by_uid.get(uid_j)
            if init_i is not None and abs(j - init_i) > max_shift:
                continue
            if init_j is not None and abs(i - init_j) > max_shift:
                continue

        # 仮スワップ
        slots[row][i], slots[row][j] = uid_j, uid_i

        new_pool_i = [slots[r][i] for r in range(len(slots)) if slots[r][i] is not None]
        new_pool_j = [slots[r][j] for r in range(len(slots)) if slots[r][j] is not None]
        new_s_i, new_m_i = pool_stats(new_pool_i, h2h, eval_fn)
        new_s_j, new_m_j = pool_stats(new_pool_j, h2h, eval_fn)

        # move_cost の差分
        move_delta = 0
        if move_penalty != 0.0:
            init_i = initial_pool_by_uid.get(uid_i)
            init_j = initial_pool_by_uid.get(uid_j)
            if init_i is not None:
                move_delta += abs(j - init_i) - abs(i - init_i)
            if init_j is not None:
                move_delta += abs(i - init_j) - abs(j - init_j)

        tmp_sum = pool_sum[:]
        tmp_max = pool_max[:]
        tmp_sum[i], tmp_sum[j] = new_s_i, new_s_j
        tmp_max[i], tmp_max[j] = new_m_i, new_m_j
        new_move_cost = total_move_cost + move_delta
        new_total = compute_total(tmp_sum, tmp_max, new_move_cost)
        delta = new_total - total_e

        proposed += 1
        accept = delta <= 0 or rng.random() < math.exp(-delta / max(T, 1e-9))

        if accept:
            pool_sum = tmp_sum
            pool_max = tmp_max
            total_move_cost = new_move_cost
            total_e = new_total
            accepted += 1
            if total_e < best_e:
                best_e = total_e
                best_slots = [r[:] for r in slots]
            new_h2h_e = h2h_only_energy(pool_sum, pool_max)
            if new_h2h_e < best_h2h_e:
                best_h2h_e = new_h2h_e
                if on_new_best is not None:
                    on_new_best([r[:] for r in slots], new_h2h_e)
        else:
            slots[row][i], slots[row][j] = uid_i, uid_j

        if verbose and (step + 1) % max(1, iterations // 10) == 0:
            g_max = max(pool_max) if pool_max else 0.0
            print(f"  step {step + 1:>6}/{iterations}  T={T:.4f}  E={total_e:.2f}  "
                  f"sum={sum(pool_sum):.2f}  max={g_max:.2f}  moves={total_move_cost}  "
                  f"best={best_e:.2f}  acc={accepted}/{proposed}")
            history.append(total_e)

    return best_slots, history


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_argparser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--participants", required=True,
                    help="参加者 TSV ファイル (user_id<TAB>display の形式)")
    ap.add_argument("--ranking", required=True,
                    help="ランキング JSONL ファイル (必須キー: rank, user_id。任意: display など)")
    ap.add_argument("--matches", default=None,
                    help="試合履歴 JSONL ファイル (winner_id, loser_id, timestamp または date)。"
                         "省略時は H2H 情報無しの純サーペンタイン配置を出力する")
    ap.add_argument("--pools", type=int, required=True,
                    help="プール数 (ブラケット数)。1 以上の整数を指定。"
                         "典型値: 大規模大会=32、中規模=16、小規模=8、簡易=4。"
                         "参加者数 / プール数 がプールあたりの層数 (within_pool_seed の最大値) になる。"
                         "N がプール数で割り切れない場合は末尾プールが 1 人少なくなる (不均等プール対応)")
    ap.add_argument("--h2h-days", type=int, default=180,
                    help="H2H 評価期間 (日数)。eval_date からこの日数遡った範囲の試合のみ集計する (デフォルト: 180)")
    ap.add_argument("--eval-date", default=None,
                    help="H2H 窓の基準日 (YYYY-MM-DD 形式)。省略時は実行時の今日")
    ap.add_argument("--iterations", type=int, default=50000,
                    help="SA の 1 restart あたりの反復回数 (デフォルト: 50000)。"
                         "大規模 (500 人以上) は 1_000_000 程度を推奨")
    ap.add_argument("--t-start", type=float, default=2.0,
                    help="SA の初期温度 (デフォルト: 2.0)。高いほど序盤に悪化スワップを許容しやすい")
    ap.add_argument("--t-end", type=float, default=0.01,
                    help="SA の終了温度 (デフォルト: 0.01)。小さいほど終盤で貪欲に収束")
    ap.add_argument("--seed", type=int, default=42,
                    help="乱数シード (デフォルト: 42)。restart r 回目では seed + r が使われる")
    ap.add_argument("--restarts", type=int, default=1,
                    help="SA を独立に再実行する回数 (デフォルト: 1)。全試行中のベストを採用")
    ap.add_argument("--eval-fn", default="count_plus_recent",
                    choices=["count", "recency", "count_plus_recent", "tiered"],
                    help="per-pair スコア関数。count=素の試合数、"
                         "recency=半減期方式、count_plus_recent=直近ブースト、tiered=段階重み")
    ap.add_argument("--half-life-days", type=float, default=60.0,
                    help="(recency 専用) 半減期の日数 (デフォルト: 60)")
    ap.add_argument("--recent-days", type=int, default=30,
                    help="(count_plus_recent 専用) 直近扱いする日数の閾値 (デフォルト: 30)")
    ap.add_argument("--recent-multiplier", type=float, default=4.0,
                    help="(count_plus_recent 専用) 直近試合に加算する追加重み (デフォルト: 4.0)")
    ap.add_argument("--max-penalty", type=float, default=5.0,
                    help="最悪プールの per-pair 最大値に掛ける min-max 項の係数 (デフォルト: 5.0)")
    ap.add_argument("--shift-constraint", action="append", default=[],
                    help="シード層ごとの最大プール移動量を 'within_pool_seed:max_shift' で指定。"
                         "繰り返し可。例: '2:1' '3:2' '4:4'。"
                         "第 1 シード (within_pool_seed=1) はデフォルトで固定だが、"
                         "'1:N' (N >= 1) を明示指定すると swap 候補に含めて動かせる。"
                         "'1:0' は従来通り固定と等価")
    ap.add_argument("--move-penalty", type=float, default=0.1,
                    help="1 プール移動あたりのペナルティ (デフォルト: 0.1)。"
                         "初期サーペンタインに近い解を優先したい場合に有効。0 で無効化")
    ap.add_argument("--priority-pair", action="append", default=[],
                    help="強制分離ペアを 'uid_a,uid_b,multiplier' で指定。繰り返し可。例: '100,200,10'")
    ap.add_argument("--quiet", action="store_true",
                    help="進捗ログを抑制する")
    ap.add_argument("--out", required=True,
                    help="出力 CSV ファイルのパス")
    return ap


def _display(uid: int, ranking: dict[int, dict]) -> str:
    r = ranking.get(uid)
    if r:
        return r.get("display", f"uid={uid}")
    return f"(unranked uid={uid})"


def _write_seeding_csv(
    out_path: Path,
    slots: list[list[int | None]],
    initial_pos: dict[int, tuple[int, int]],
    ranking: dict[int, dict],
) -> None:
    """CSV を一時ファイル経由の atomic write で出力。"""
    pool_list = slots_to_pools(slots)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["pool", "within_pool_seed", "user_id", "display",
                    "ranking_rank", "initial_pool", "initial_pool_seed"])
        for pi, pool in enumerate(pool_list):
            for wi, uid in enumerate(pool):
                ip, iw = initial_pos.get(uid, (None, None))
                rr = ranking.get(uid, {}).get("rank", "")
                w.writerow([
                    pi + 1, wi + 1, uid, _display(uid, ranking), rr,
                    (ip + 1) if ip is not None else "",
                    (iw + 1) if iw is not None else "",
                ])
    tmp.replace(out_path)


def run(args: argparse.Namespace) -> None:
    if args.pools < 1:
        raise SystemExit(
            f"エラー: --pools は 1 以上の整数を指定してください (指定値: {args.pools})"
        )

    eval_date = (
        dt.datetime.fromisoformat(args.eval_date)
        if args.eval_date else dt.datetime.now()
    )
    verbose = not args.quiet

    participants = load_participants(Path(args.participants))
    ranking = load_ranking(Path(args.ranking))
    ordered = rank_participants(participants, ranking)
    unranked = [u for u in participants if u not in ranking]
    if verbose:
        print(f"参加者数: {len(participants)} 人 (うち unranked {len(unranked)} 人)")
        print(f"プール数: {args.pools}")
        if args.pools > len(participants):
            print(f"  注意: プール数 ({args.pools}) が参加者数 ({len(participants)}) を超えています。"
                  f"空プールが生じます")

    pools = serpentine_assignment(ordered, args.pools)
    slots = pools_to_slots(pools)

    participant_set = set(participants)
    if args.matches:
        h2h = load_matches(Path(args.matches), participant_set, eval_date, args.h2h_days)
    else:
        h2h = {}
    matchup_count = sum(len(v) for v in h2h.values())
    pair_count = sum(1 for v in h2h.values() if v)
    if verbose:
        print(f"H2H (直近 {args.h2h_days} 日): {pair_count} ペア / {matchup_count} 試合")

    if args.eval_fn == "count":
        eval_fn = eval_raw_count
    elif args.eval_fn == "recency":
        eval_fn = make_eval_recency_weighted(args.half_life_days, eval_date.date())
    elif args.eval_fn == "tiered":
        eval_fn = make_eval_tiered(eval_date.date())
    else:
        eval_fn = make_eval_count_plus_recent(
            eval_date.date(),
            recent_days=args.recent_days,
            recent_multiplier=args.recent_multiplier,
        )

    _PAIR_MULTIPLIERS.clear()
    for spec in args.priority_pair:
        parts = spec.split(",")
        if len(parts) != 3:
            print(f"[priority-pair] 形式が不正です: '{spec}' ('uid_a,uid_b,multiplier' を期待)")
            continue
        a, b, mult = int(parts[0]), int(parts[1]), float(parts[2])
        _PAIR_MULTIPLIERS[(min(a, b), max(a, b))] = mult
    if _PAIR_MULTIPLIERS and verbose:
        print(f"強制分離ペア: {_PAIR_MULTIPLIERS}")

    shift_constraints: dict[int, int] = {}
    for spec in args.shift_constraint:
        if ":" not in spec:
            print(f"[shift-constraint] 形式が不正です: '{spec}' ('seed:max_shift' を期待)")
            continue
        s, m = spec.split(":", 1)
        row_idx = int(s) - 1    # 1-based within_pool_seed → 0-based row
        shift_constraints[row_idx] = int(m)
    if shift_constraints and verbose:
        print(f"シフト制約 (row_idx -> max_shift): {shift_constraints}")

    initial_e = total_energy(pools, h2h, eval_fn, max_penalty=args.max_penalty)
    if verbose:
        print(f"初期エネルギー: {initial_e:.2f} (max_penalty={args.max_penalty}, "
              f"eval_fn={args.eval_fn})")

    initial_pos = {uid: (pi, wi) for pi, pool in enumerate(pools) for wi, uid in enumerate(pool)}
    out_path = Path(args.out).resolve()

    global_best_e = [float("inf")]
    global_best_slots: list[list[list[int | None]] | None] = [None]

    def on_new_best(snapshot: list[list[int | None]], energy: float) -> None:
        if energy < global_best_e[0]:
            global_best_e[0] = energy
            global_best_slots[0] = [row[:] for row in snapshot]
            _write_seeding_csv(out_path, snapshot, initial_pos, ranking)

    best_slots: list[list[int | None]] | None = None
    best_e = float("inf")
    for r in range(args.restarts):
        seed_r = args.seed + r
        if args.restarts > 1 and verbose:
            print(f"\n--- Restart {r + 1}/{args.restarts} (seed={seed_r}) ---")
        run_slots = [row[:] for row in slots]
        run_slots, _ = simulated_anneal(
            run_slots, h2h, eval_fn,
            iterations=args.iterations,
            t_start=args.t_start, t_end=args.t_end,
            seed=seed_r,
            verbose=verbose,
            max_penalty=args.max_penalty,
            shift_constraints=shift_constraints,
            move_penalty=args.move_penalty,
            on_new_best=on_new_best,
        )
        run_pools = slots_to_pools(run_slots)
        run_e = total_energy(run_pools, h2h, eval_fn, max_penalty=args.max_penalty)
        if verbose:
            print(f"  run {r + 1} 終了: E={run_e:.2f}  "
                  f"(ここまでのグローバルベスト: E={global_best_e[0]:.2f})")
        if run_e < best_e:
            best_e = run_e
            best_slots = run_slots

    final_slots = global_best_slots[0] if global_best_slots[0] is not None else best_slots
    assert final_slots is not None
    final_pools = slots_to_pools(final_slots)
    final_e = total_energy(final_pools, h2h, eval_fn, max_penalty=args.max_penalty)
    if verbose:
        reduction_pct = (1 - final_e / max(initial_e, 1e-9)) * 100
        print(f"\nベストエネルギー: {final_e:.2f}  "
              f"(削減量: {initial_e - final_e:.2f}、{reduction_pct:.1f}%)")

    _write_seeding_csv(out_path, final_slots, initial_pos, ranking)
    if verbose:
        print(f"CSV 出力: {out_path}")

    if verbose and h2h:
        print()
        print("同プール内に残った H2H ペア:")
        remaining = []
        for pi, pool in enumerate(final_pools):
            for a, b in itertools.combinations(pool, 2):
                key = (min(a, b), max(a, b))
                if key in h2h and h2h[key]:
                    remaining.append((pi + 1, len(h2h[key]), a, b))
        remaining.sort(key=lambda x: -x[1])
        for pi, n, a, b in remaining[:15]:
            print(f"  Pool {pi}: {_display(a, ranking)} vs {_display(b, ranking)} "
                  f"(直近 {args.h2h_days} 日で {n} 試合)")


def main(argv: list[str] | None = None) -> None:
    args = build_argparser().parse_args(argv)
    run(args)


if __name__ == "__main__":
    main()
