# アルゴリズム詳細

本ドキュメントは h2h-seeder が採用する「サーペンタイン初期配置 + Simulated Annealing (SA) による H2H 最適化」について、数式と実装上の選択を含めて記述する。

## 目次

1. [概要](#1-概要)
2. [記号](#2-記号)
3. [サーペンタイン (snake) 初期配置](#3-サーペンタイン-snake-初期配置)
4. [H2H 評価関数](#4-h2h-評価関数)
5. [エネルギー関数](#5-エネルギー関数)
6. [Simulated Annealing](#6-simulated-annealing)
7. [シフト制約](#7-シフト制約)
8. [不変量と正当性](#8-不変量と正当性)
9. [典型パラメータ](#9-典型パラメータ)

---

## 1. 概要

大会のプール割当において、以下 3 点を同時に達成したい:

- **公平性**: 各プールの強さをなるべく揃える (→ サーペンタイン)
- **再戦回避**: 最近対戦したプレイヤーを同プールに入れない (→ SA)
- **意図的な保守性**: 意味の無い移動を避け、初期配置になるべく近い解を採用 (→ move_penalty)

アルゴリズムは 2 段階:

1. ランキング順に serpentine 配置で初期プール割当
2. 「同じ within_pool_seed (プール内順位) 同士」の swap のみを許す SA で、同プール H2H エネルギーを最小化

この設計により、**各プレイヤーのプール内順位 (=シード層) は不変**。第一シード (各プールの最上位) は完全に固定される。

---

## 2. 記号

| 記号 | 意味 |
|---|---|
| `N` | 参加者数 |
| `K` | プール数 |
| `rank(i) ∈ {1..N}` | プレイヤー `i` のグローバルランキング |
| `pool(i) ∈ {1..K}` | プレイヤー `i` のプール番号 (1-based) |
| `within_pool_seed(i)` | プール内順位 (1=最上位) |
| `layer(r) = (r-1) // K` | rank `r` の「サーペンタイン層」 (0-based) |
| `offset(r) = (r-1) % K` | 層内オフセット |
| `h2h[(a,b)]` | プレイヤー `a, b` 間の過去対戦日リスト |
| `age(d)` | 評価日 `e` からの経過日数 `(e - d).days` |
| `score(a,b)` | ペア `(a,b)` のスコア (= evaluator によって H2H 日付リストを実数に還元) |

---

## 3. サーペンタイン (snake) 初期配置

グローバルランキング 1..N を下記の規則で K 個のプールに割り当てる:

```
pool(r) = offset(r) + 1                   if layer(r) is even
        = K - offset(r)                   if layer(r) is odd
```

pseudo-code:

```python
for r in 1..N:
    layer = (r - 1) // K
    offset = (r - 1) % K
    if layer % 2 == 0:
        pool = offset            # 0..K-1, zero-indexed
    else:
        pool = K - 1 - offset    # reverse
    pools[pool].append(uid_of_rank(r))
```

結果として:

- 層 0 (ranks 1..K): Pool 1..K
- 層 1 (ranks K+1..2K): Pool K..1 (逆順)
- 層 2 (ranks 2K+1..3K): Pool 1..K
- ...

`within_pool_seed(r) = layer(r) + 1`。各プールは「各層から 1 人ずつ」を集めた形になる (プレイヤー数が K の倍数でない場合は末尾の層が短くなる)。

**スロット表現**: プールを `slots[layer][pool_idx]` (0-indexed) に縦横変換して扱うと SA の swap が素直に書ける:

```
slots[0] = [seed-1 of Pool 0, seed-1 of Pool 1, ..., seed-1 of Pool K-1]
slots[1] = [seed-2 of Pool 0, seed-2 of Pool 1, ..., seed-2 of Pool K-1]
...
```

SA のスワップは `slots[row][i] ↔ slots[row][j]` の形に限る (同じ `row` = 同じ within_pool_seed 内のみ)。

---

## 4. H2H 評価関数

per-pair スコア `score(a, b)` は、過去対戦日のリスト `h2h[(a,b)]` を実数に還元する callable。本ツールは 4 種類を提供:

### 4.1 `count` (素の試合数)

```
score(a, b) = |h2h[(a, b)]|
```

### 4.2 `recency` (半減期方式)

```
score(a, b) = Σ_{d ∈ h2h[(a,b)]} 0.5 ^ (age(d) / half_life_days)
```

`half_life_days` (デフォルト 60 日): 60 日前の試合は 0.5 点、120 日前は 0.25 点、今日なら 1.0 点。

### 4.3 `count_plus_recent` (シンプル2段階)

```
score(a, b) = count + recent_multiplier × (# matches with age ≤ recent_days)
```

デフォルト (`recent_days=30`, `recent_multiplier=4.0`) では直近30日以内の試合に 5倍相当の重みを与える。

### 4.4 `tiered` (多段階の階段)

`tiers = [(max_age, weight), ...]` を昇順に評価、最初に `age ≤ max_age` を満たす段の weight を加算。

デフォルト (DELTA Open の本番設定):

| age (日) | weight |
|---:|---:|
| 0-29   | 5.0 |
| 30-59  | 4.0 |
| 60-89  | 3.0 |
| 90-149 | 2.0 |
| 150-365 | 1.0 |
| 365超 | 0 (無視) |

### 4.5 priority_pair ブースト

特定ペアに対し倍率 `m` を CLI から与えると `score(a, b) *= m`。過去 H2H が 0 でも、`priority_pair` に登録したペアは「合成スコア = m」として同プール時に加算されるため、強制分離のハンマーとして機能する。

---

## 5. エネルギー関数

プール `p` の per-pair スコア列:

```
scores(p) = [ score(a, b)  for (a, b) in combinations(p, 2) if score > 0 ]
          + [ multiplier(a, b)  for priority pairs (a, b) in p with no H2H history ]
```

プール別の集計:

```
sum(p) = Σ scores(p)
max(p) = max scores(p)   (空なら 0)
```

全体エネルギー:

```
E = Σ_p sum(p)  +  max_penalty × max_p max(p)  +  move_penalty × total_moves
```

- 第 1 項 `Σ sum(p)`: 基本ペナルティ (全 H2H 合計)
- 第 2 項 `max_penalty × ...`: **偏り防止の min-max 項**。1 プールに重い H2H ペアが集中しないよう、最悪プールのスコアを加重
- 第 3 項 `move_penalty × total_moves`: 初期プールから離れたプレイヤー数 × 離れた距離の総和 (L1)。不要な移動を抑え、複数の局所最適から「より初期サーペンタインに近い」解を選ぶ効果

### 5.1 total_moves の定義

```
total_moves = Σ_i  | pool_current(i) - pool_initial(i) |
```

SA の各 swap でインクリメンタルに更新:

```
uid_i: pool i → pool j
uid_j: pool j → pool i
move_delta = (|j - init_i| - |i - init_i|) + (|i - init_j| - |j - init_j|)
```

---

## 6. Simulated Annealing

### 6.1 遷移 (neighbor 生成)

1. スワップ可能な行 `row` (第 1 シード行を除き、かつその行に非 None が 2 人以上いる行) からランダムに 1 つ選ぶ
2. 同行から 2 つの pool index `i, j` をランダムに選ぶ
3. `slots[row][i] ↔ slots[row][j]` をスワップ (within_pool_seed は不変)
4. シフト制約違反なら reject (→ ステップ 1 に戻る、proposed にカウントせず)
5. 差分 `ΔE` を計算

ステップ 5 での差分計算は、**変更されたプール `i, j` の `sum(p), max(p)` だけを再計算**して高速化 (`pool_stats` キャッシュ)。

### 6.2 受理確率

```
if ΔE ≤ 0:
    accept
else:
    accept with probability exp(-ΔE / T)
```

### 6.3 冷却スケジュール (幾何冷却)

```
T(step) = T_start × (T_end / T_start) ^ (step / total_steps)
       = T_start × exp(log(T_end / T_start) × step / total_steps)
```

推奨値: `T_start=2.0~5.0`, `T_end=0.001~0.01`, `iterations ≥ 50_000`。

### 6.4 多点スタート焼きなまし (Multi-start Simulated Annealing)

単発の SA は冷却スケジュールと初期解次第で **局所最適解に捕まる** 可能性がある。特に H2H 回避は:

- 離散空間 (プレイヤーの swap 組み合わせ) が広大
- エネルギー landscape に多数の谷が存在
- 初期サーペンタイン + 最初の数千回の swap が以後の探索範囲を大きく制約する

**多点スタート焼きなまし** は、このような問題に対して:

1. 独立な乱数 seed で N 回 SA を走らせる
2. 各 restart は独自の初期経路・温度スケジュール進行をたどる
3. 全 restart の中で **最小 energy を達成した解** を採用

これにより単発 run より高い確率で大域最適に近い解へ到達できる。コストは線形 (N 倍の CPU 時間) だが、ユニークな探索軌道が得られる。

典型的な効果:

- N=1 vs N=20 で best energy が 10-30% 低くなることが多い
- 特に priority_pair や shift 制約が厳しい場合、N を増やすほど有効

CLI では `--restarts N` で指定 (デフォルト 1)。`--seed S` を指定すると restart r 回目では `seed = S + r` が使われるため、各 restart の試行は完全に決定的 (再現可能) な独立軌道になる。

### 6.5 Restarts と atomic write

`--restarts R` を指定すると異なる `seed + r` で R 回走らせ全試行中のベストを採用する。探索中のベスト更新ごとに:

1. CSV を `.tmp` に書き出す
2. `tmp.replace(out_path)` で atomic rename

これにより中断しても「直近最良解」が CSV に残る。各 restart は独立な乱数 seed で決定されるため、外部シェルで別プロセスとして並列実行することもできる (USAGE.md §10 を参照)。

### 6.6 2 つのベストを追跡する理由

実装では 2 種類のエネルギーを別々に追跡する:

- **total_e** (内部用): `sum + max_penalty*max + move_penalty*moves` — SA の目的関数
- **h2h_only_e** (CSV 出力トリガ): `sum + max_penalty*max` — 本当に評価したい H2H 指標

CSV 出力は h2h_only_e が改善したときのみ発火する。move_penalty は「SA 内の副作用最小化」のための補助項であり、外部から見た「良さ」に含めない方が混乱しないため。

---

## 7. シフト制約

`--shift-constraint "seed:max_shift"` (例: `2:1`, `3:2`, `4:4`, `5:8`) でシード層ごとの最大プール移動量を制限できる。

### 7.1 意味

- 上位シードの大きな横移動は、シード順位の逆転を招き大会参加者の不信を生む
- seed 層を下げるに従って許容幅を広げ、下位シードほど自由に swap

### 7.2 実装

swap 提案時に「スワップ後のプールが初期プールから max_shift を超えていないか」をチェックして reject する (受理/拒否判定より前の段階で除外)。

```python
max_shift = shift_constraints.get(row)
if max_shift is not None:
    if abs(j - init_i) > max_shift or abs(i - init_j) > max_shift:
        skip
```

### 7.3 典型値

過去実績:

| within_pool_seed | max_shift |
|---:|---:|
| 1 | 0 (完全固定、SA対象外) |
| 2 | 1 |
| 3 | 2 |
| 4 | 4 |
| 5 | 8 |
| 6 | 16 |
| 7+ | 制約なし |

等比 (2^n) に緩めるのは、シード層が下がるほどランキング逆転の許容度が高いため。

---

## 8. 不変量と正当性

本ツールの SA は以下の不変量を保証する:

1. **第一シード固定**: `within_pool_seed=1` のプレイヤーは初期プールから動かない (swap_rows から row 0 が除外される)
2. **within_pool_seed 保存**: 各プレイヤーは初期のプール内順位を永続保持する (swap は同じ行内でのみ起こる)
3. **プールサイズ保存**: swap は 1 対 1 の交換なので、N が K で割り切れなくても jagged プールサイズは保たれる
4. **ユーザー ID の一意性**: swap なので重複・消失なし
5. **シフト制約の厳守**: 提案時に reject するため、`max_shift` を超える配置は絶対に現れない

これらは `tests/test_seeder.py` の 15 件の unit tests で検証されている:

```bash
python3 -m unittest discover -s tests
```

---

## 9. 典型パラメータ

### 小規模 (16-32 人、4-8 プール)
```
--iterations 5000 --restarts 2 --t-start 2.0 --t-end 0.01 --eval-fn tiered
```

### 中規模 (100-200 人、16 プール)
```
--iterations 50000 --restarts 5 --t-start 2.0 --t-end 0.01 --eval-fn tiered \
--max-penalty 5.0 --move-penalty 0.1 \
--shift-constraint "2:1" --shift-constraint "3:2" --shift-constraint "4:4"
```

### 大規模 (500+ 人、32 プール)
```
--iterations 1000000 --restarts 20 --t-start 5.0 --t-end 0.001 --eval-fn tiered \
--max-penalty 10.0 --move-penalty 0.1 --h2h-days 365 \
--shift-constraint "2:1" --shift-constraint "3:2" \
--shift-constraint "4:4" --shift-constraint "5:8" --shift-constraint "6:16" \
--priority-pair "100,200,20"
```

### パラメータの効き方 (直感)

- **`t_start` を上げる**: 探索の初期段階で悪化スワップを受理しやすくなり、局所解から抜け出しやすい
- **`iterations` を増やす**: 大規模プールではイテレーションが足りないと冷え切らない (500+ 人は 1M 推奨)
- **`restarts` を増やす**: 初期シードの偏りを平均化。5-20 の範囲で改善効果が頭打ちになる
- **`max_penalty` を上げる**: 「最悪プールの重いペア」を優先的に解消するようになる。0 にすると純粋な合計最小化
- **`move_penalty` を上げる**: 同等エネルギーの別解が複数あるとき、初期配置からの移動が少ない解を選ぶ。0.1 で十分効く
- **`priority_pair` multiplier を上げる**: 20 以上で「どんな年代の試合でも確実に分離」を実現
