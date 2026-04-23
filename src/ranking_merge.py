#!/usr/bin/env python3
"""複数のランキング JSONL を平均順位で統合し、手動 override を適用する。

使用例:
    python -m src.ranking_merge \
        --input ranking_a.jsonl \
        --input ranking_b.jsonl \
        --filter-to-participants participants.txt \
        --override "Alice=5" --override "Bob=10" \
        --out final_ranking.jsonl
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def load_ranking(path: Path) -> dict[int, dict]:
    """ランキング JSONL を {user_id: record} として読み込む。"""
    idx: dict[int, dict] = {}
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            d = json.loads(line)
            idx[int(d["user_id"])] = d
    return idx


def build_argparser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--input", action="append", required=True,
                    help="統合したいランキング JSONL ファイル (繰り返し指定可)")
    ap.add_argument("--out", required=True,
                    help="統合結果の出力先 JSONL パス")
    ap.add_argument("--require-all", action="store_true",
                    help="全入力ソースに存在するプレイヤーのみ採用する "
                         "(デフォルトはいずれかに存在すれば採用)")
    ap.add_argument("--filter-to-participants", default=None,
                    help="参加者 TSV (user_id<TAB>display) のパス。"
                         "指定時は該当プレイヤーのみ抽出し rank を 1..N に振り直す")
    ap.add_argument("--override", action="append", default=[],
                    help="手動で rank を再配置する指定 'name=target_rank' (display との部分一致)。"
                         "繰り返し指定可")
    return ap


def run(args: argparse.Namespace) -> None:
    sources = []
    for p in args.input:
        path = Path(p)
        src = load_ranking(path)
        print(f"読み込み: {path.name} ({len(src)} 人)")
        sources.append(src)

    if args.require_all:
        uids = set(sources[0].keys())
        for s in sources[1:]:
            uids &= set(s.keys())
    else:
        uids = set()
        for s in sources:
            uids |= set(s.keys())

    # 欠落したソースでは max_rank+1 をペナルティ rank とする
    max_ranks = [max((r["rank"] for r in s.values()), default=0) + 1 for s in sources]

    rows = []
    for uid in uids:
        ranks = []
        display = None
        n_tours_total = 0
        for src, maxr in zip(sources, max_ranks):
            if uid in src:
                ranks.append(src[uid]["rank"])
                display = display or src[uid].get("display")
                n_tours_total += src[uid].get("num_tournaments", 0)
            else:
                ranks.append(maxr)
        avg_rank = sum(ranks) / len(ranks)
        rows.append((uid, display or f"uid={uid}", avg_rank, ranks, n_tours_total))

    rows.sort(key=lambda x: x[2])

    # 参加者フィルタ (指定者のみ抽出、未ランクは末尾に追加)
    if args.filter_to_participants:
        participant_order: list[tuple[int, str]] = []
        participant_uids: set[int] = set()
        with open(args.filter_to_participants, encoding="utf-8") as f:
            for line in f:
                line = line.rstrip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split("\t")
                if len(parts) >= 2:
                    try:
                        # 2列目を uid とするレガシー形式 / 1列目を uid とする新形式
                        try:
                            uid = int(parts[1])
                        except ValueError:
                            uid = int(parts[0])
                        if uid not in participant_uids:
                            participant_uids.add(uid)
                            # display 候補: 最後の列
                            display = parts[-1] if len(parts) >= 2 else f"uid={uid}"
                            participant_order.append((uid, display))
                    except ValueError:
                        continue
        before = len(rows)
        rows = [r for r in rows if r[0] in participant_uids]
        ranked_uids = {r[0] for r in rows}
        unranked_added = 0
        max_rank = max((r[3][0] for r in rows), default=0)
        for uid, display in participant_order:
            if uid not in ranked_uids:
                rows.append((uid, display, float(10 ** 9), [max_rank + 1, max_rank + 1], 0))
                unranked_added += 1
        print(f"参加者で絞り込み: {before} -> "
              f"ランク付き {len(rows) - unranked_added} + unranked {unranked_added} = {len(rows)} 人")

    # 手動 override の解釈
    override_uids: dict[int, int] = {}
    for spec in args.override:
        if "=" not in spec:
            print(f"[override] 形式が不正なのでスキップ: '{spec}'")
            continue
        name, rank_s = spec.rsplit("=", 1)
        name = name.strip()
        try:
            target_rank = int(rank_s.strip())
        except ValueError:
            print(f"[override] rank が数値ではありません: '{spec}'")
            continue
        match = None
        for uid, display, *_ in rows:
            if display and name.lower() in display.lower():
                match = uid
                break
        if match is None:
            print(f"[override] '{name}' に一致するプレイヤーが見つかりませんでした")
            continue
        override_uids[match] = target_rank
        print(f"[override] '{name}' (uid={match}) -> rank {target_rank}")

    if override_uids:
        non_override = [r for r in rows if r[0] not in override_uids]
        by_uid = {r[0]: r for r in rows}
        final_list = list(non_override)
        for uid in sorted(override_uids, key=lambda u: override_uids[u]):
            target = override_uids[uid]
            idx = max(0, min(target - 1, len(final_list)))
            final_list.insert(idx, by_uid[uid])
        rows = final_list

    out_path = Path(args.out)
    with out_path.open("w", encoding="utf-8") as f:
        for final_rank, (uid, display, avg_rank, ranks, n_tours) in enumerate(rows, 1):
            rec = {
                "rank": final_rank,
                "user_id": uid,
                "display": display,
                "final_score": round(avg_rank, 2),
                "num_tournaments": n_tours // len(sources) if sources else 0,
                "component_ranks": ranks,
            }
            if uid in override_uids:
                rec["manual_override"] = override_uids[uid]
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"出力完了: {len(rows)} 人を {out_path} に書き出しました")


def main(argv: list[str] | None = None) -> None:
    args = build_argparser().parse_args(argv)
    run(args)


if __name__ == "__main__":
    main()
