# 使い方の詳細

## 目次

1. [CLI: `src.seeder`](#1-cli-srcseeder)
2. [補助 CLI: `src.ranking_merge`](#2-補助-cli-srcranking_merge)
3. [入力ファイル仕様](#3-入力ファイル仕様)
4. [出力 CSV 仕様](#4-出力-csv-仕様)
5. [ユースケース集](#5-ユースケース集)
6. [トラブルシューティング](#6-トラブルシューティング)
7. [スコープ外](#7-スコープ外)
8. [第 1 シードの扱い](#8-第-1-シードの扱い)
9. [大規模大会での本格運用例 (500 人 / 32 プール)](#9-大規模大会での本格運用例-500-人--32-プール)
10. [並列実行による高速化](#10-並列実行による高速化)

---

## 1. CLI: `src.seeder`

`python3 -m src.seeder --help` で一覧表示。主要オプション:

### 必須

| オプション | 意味 |
|---|---|
| `--participants PATH` | 参加者 TSV (`user_id<TAB>display`) |
| `--ranking PATH` | ランキング JSONL (`rank`, `user_id`, `display`…) |
| `--pools INT` | プール数 K (1 以上の整数)。典型値は後述 |
| `--out PATH` | 出力 CSV パス |

#### `--pools` の選び方 (典型値)

| 規模 | 参加者の目安 | 推奨 `--pools` |
|---|---|---|
| 大規模 | 500 人+ | `32` |
| 中規模 | 100〜200 人 | `16` |
| 小規模 | 32〜60 人 | `8` |
| 簡易 | 16〜32 人 | `4` |
| 最小 | 8 人以下 | `2` |

- `参加者数 / プール数` がプール内の層数 (= within_pool_seed の最大値) になる
- `N % K != 0` の場合は末尾プールが 1 人少なくなる (不均等プールも対応)
- `--pools 1` (全員 1 プール) や `--pools N` (1 人 1 プール) のようなエッジケースも動作するが、H2H 最適化の効果は乏しい
- 実際の運用例: DELTA Open では 32 プール、西武撃 Open では 16 プールを使用

### H2H 関連

| オプション | デフォルト | 意味 |
|---|---|---|
| `--matches PATH` | なし | 試合履歴 JSONL (`winner_id`, `loser_id`, `timestamp` or `date`)。省略時は純サーペンタイン出力 |
| `--h2h-days INT` | 180 | eval_date から何日遡って H2H をカウントするか |
| `--eval-date YYYY-MM-DD` | 今日 | H2H 窓の基準日。ログと再現性のため通常は明示を推奨 |
| `--eval-fn {count,recency,count_plus_recent,tiered}` | `count_plus_recent` | per-pair スコア関数 |
| `--half-life-days FLOAT` | 60.0 | (recency 専用) 0.5^(age/half_life) |
| `--recent-days INT` | 30 | (count_plus_recent 専用) 直近扱いの閾値日数 |
| `--recent-multiplier FLOAT` | 4.0 | (count_plus_recent 専用) 直近試合の追加重み |

### SA 関連

| オプション | デフォルト | 意味 |
|---|---|---|
| `--iterations INT` | 50000 | 1 restart あたりのステップ数 |
| `--restarts INT` | 1 | 異なるランダムシードでの再スタート回数 |
| `--t-start FLOAT` | 2.0 | 初期温度 |
| `--t-end FLOAT` | 0.01 | 終了温度 |
| `--seed INT` | 42 | 乱数シード (restart r では `seed + r`) |
| `--max-penalty FLOAT` | 5.0 | `max_penalty × max(per-pair)` の min-max 項重み |
| `--move-penalty FLOAT` | 0.1 | 1 プール移動あたりのペナルティ (0 で無効) |
| `--shift-constraint "seed:max_shift"` | 無し | シード層別の最大移動幅 (繰り返し可)。`"1:N"` (N >= 1) で第 1 シードも可動 (後述) |
| `--priority-pair "uid_a,uid_b,mult"` | 無し | 強制分離ペア (繰り返し可) |
| `--quiet` | false | 進捗出力を抑制 |

### 使用例

**最小** (純サーペンタインだけ):

```bash
python3 -m src.seeder \
    --participants participants.txt --ranking ranking.jsonl \
    --pools 8 --out seeding.csv
```

**標準** (H2H ありの中規模大会):

```bash
python3 -m src.seeder \
    --participants participants.txt \
    --ranking ranking.jsonl \
    --matches matches.jsonl \
    --pools 16 --h2h-days 180 --eval-date 2026-01-01 \
    --iterations 50000 --restarts 5 \
    --eval-fn tiered --max-penalty 5.0 --move-penalty 0.1 \
    --out seeding.csv
```

**本番級** (500+ 人、32 プール、全機能投入):

```bash
python3 -m src.seeder \
    --participants participants.txt \
    --ranking final_ranking.jsonl \
    --matches matches.jsonl \
    --pools 32 --h2h-days 365 --eval-date 2026-04-16 \
    --iterations 1000000 --restarts 20 \
    --t-start 5.0 --t-end 0.001 \
    --eval-fn tiered --max-penalty 10.0 --move-penalty 0.1 \
    --shift-constraint "2:1" --shift-constraint "3:2" \
    --shift-constraint "4:4" --shift-constraint "5:8" \
    --shift-constraint "6:16" \
    --priority-pair "12345,67890,20" \
    --out seeding.csv
```

---

## 2. 補助 CLI: `src.ranking_merge`

複数のランキング JSONL を **平均順位** で統合し、必要なら参加者絞り込み・手動 override を適用する補助ツール。

```bash
python3 -m src.ranking_merge \
    --input ranking_a.jsonl \
    --input ranking_b.jsonl \
    --filter-to-participants participants.txt \
    --override "Alice=5" --override "Bob=10" \
    --out final_ranking.jsonl
```

オプション:

| オプション | 意味 |
|---|---|
| `--input PATH` | 統合したい JSONL (繰り返し可) |
| `--out PATH` | 出力 JSONL |
| `--require-all` | 全入力に存在するプレイヤーのみ採用 (デフォルトは和集合) |
| `--filter-to-participants PATH` | 参加者 TSV で絞り込み、ランクを 1..N に振り直す |
| `--override "name=rank"` | `display` の部分一致でプレイヤーを特定し、目的の rank に挿入 (繰り返し可) |

挙動:

- 各ソースに存在しないプレイヤーは「そのソースの最大 rank + 1」のペナルティ順位で平均される
- override は「target_rank 昇順」で順次挿入され、残りのプレイヤーは詰め直される
- `--filter-to-participants` 指定時、参加者にランキング外の人が居れば末尾に追加される

### 補足: 手動 override の設計思想

大会運営上、過去実績だけでは測れないプレイヤー (ランキング対象外の上位勢、長期ブランク復帰者など) を手動で上位に配置したいケースがある。本ツールの `override` は「ルールベースのランキングを基本とし、ピンポイントの例外だけ人間が手で修正する」スタイル。

---

## 3. 入力ファイル仕様

### 参加者 TSV

- UTF-8、TAB 区切り
- `#` 始まりはコメント、空行スキップ
- 2 列形式: `user_id<TAB>display_name` (推奨)
- 3 列形式: `seed<TAB>user_id<TAB>display_name` (レガシー互換)
- 1 列形式: `user_id` のみも許容 (display は不明になる)

例:

```tsv
# 2026 DELTA Open 参加者
1001	Alice
1002	Bob
1003	Charlie
```

### ランキング JSONL

- 1 行 1 レコード
- 必須: `rank` (int, 1-based), `user_id` (int)
- 推奨: `display` (str)
- その他任意フィールド (`final_score`, `num_tournaments`, …) はそのまま無視される

例:

```json
{"rank": 1, "user_id": 1001, "display": "Alice", "final_score": 100.0}
{"rank": 2, "user_id": 1002, "display": "Bob",   "final_score": 95.3, "num_tournaments": 12}
```

### 試合履歴 JSONL

- 1 行 1 試合
- 必須: `winner_id` (int), `loser_id` (int)
- 日付: `timestamp` (unix 秒) **または** `date` (ISO 8601)。両方あれば `timestamp` 優先
- その他フィールド (`tournament`, `event`, …) は無視される

例:

```json
{"winner_id": 1001, "loser_id": 1008, "timestamp": 1750000000, "tournament": "Weekly #1"}
{"winner_id": 1002, "loser_id": 1007, "date": "2025-06-15"}
```

H2H の抽出ルール:

- `--eval-date` から `--h2h-days` 日前までの窓内の試合のみ採用
- 勝者・敗者のどちらかが参加者でない試合は捨てる
- 自己対戦 (`winner_id == loser_id`) は捨てる

---

## 4. 出力 CSV 仕様

UTF-8、ヘッダー付き:

| 列 | 意味 |
|---|---|
| `pool` | プール番号 (1-based) |
| `within_pool_seed` | プール内順位 (1-based) |
| `user_id` | プレイヤー ID |
| `display` | 表示名 (ランキングから引用、なければ `uid=XXX`) |
| `ranking_rank` | ランキングでの順位 (空の場合は unranked) |
| `initial_pool` | SA 前のサーペンタイン配置でのプール (移動量確認用) |
| `initial_pool_seed` | SA 前の within_pool_seed (常に現在の値と等しい、不変量確認用) |

例:

```csv
pool,within_pool_seed,user_id,display,ranking_rank,initial_pool,initial_pool_seed
1,1,1001,Alice,1,1,1
1,2,1005,Eve,5,4,2
1,3,1009,Ivan,9,1,3
...
```

`initial_pool ≠ pool` の行が SA により移動したプレイヤー、`initial_pool == pool` は動いていないプレイヤー。

---

## 5. ユースケース集

### 5.1 16 プールの標準大会

```bash
python3 -m src.seeder \
    --participants p.txt --ranking r.jsonl --matches m.jsonl \
    --pools 16 --h2h-days 180 \
    --iterations 100000 --restarts 5 \
    --out seeding.csv
```

### 5.2 シード層を段階的に移動制限 (32 プール)

```bash
python3 -m src.seeder ... --pools 32 \
    --shift-constraint "2:1" --shift-constraint "3:2" \
    --shift-constraint "4:4" --shift-constraint "5:8"
```

seed 1 は固定、seed 2 は 1 プール以内、seed 3 は 2 プール以内、… という緩和。

### 5.3 特定ペアを強制分離

```bash
python3 -m src.seeder ... \
    --priority-pair "12345,67890,20" \
    --priority-pair "100,200,10"
```

過去対戦が無くても、登録ペアが同プールに居ると「合成スコア = multiplier」が加算されるため、SA が確実に分離するよう動く。

### 5.4 ランキングを統合してから流す

```bash
# Step 1: 複数ランキングを平均し、参加者に絞り込み、override を適用
python3 -m src.ranking_merge \
    --input glicko2.jsonl --input openskill_bt.jsonl \
    --filter-to-participants participants.txt \
    --override "Star Player=5" \
    --out final_ranking.jsonl

# Step 2: 結果を seeder に渡す
python3 -m src.seeder \
    --participants participants.txt \
    --ranking final_ranking.jsonl \
    --matches matches.jsonl \
    --pools 32 --out seeding.csv
```

### 5.5 H2H なしでサーペンタインだけ出力

```bash
python3 -m src.seeder \
    --participants p.txt --ranking r.jsonl \
    --pools 8 --iterations 0 --out seeding.csv
```

`--matches` を省くと H2H 空、`--iterations 0` にするとほぼ SA がスキップされ初期配置がそのまま出る。

### 5.6 プール数を変えて比較する

典型的な大会規模別の `--pools` 指定例:

```bash
# 簡易 (16〜32 人)
python3 -m src.seeder ... --pools 4 --iterations 5000 --restarts 2

# 小規模 (32〜60 人)
python3 -m src.seeder ... --pools 8 --iterations 10000 --restarts 3

# 中規模 (100〜200 人)
python3 -m src.seeder ... --pools 16 --iterations 50000 --restarts 5

# 大規模 (500+ 人)
python3 -m src.seeder ... --pools 32 --iterations 1000000 --restarts 20
```

`--pools 1` や `--pools = 参加者数` のような極端な値も受け付けるが、前者は全員が同プールなので H2H が減らせず、後者は 1 プール 1 人なので最適化対象がなく、いずれもほぼサーペンタインがそのまま出力される (警告が表示される場合あり)。

---

## 6. トラブルシューティング

### Q1. プールサイズが揃わない (`N % K != 0`)

→ 末尾層が短くなる (`pools_to_slots` で `None` 埋め)。SA は None をスキップするため動作上の問題はない。出力 CSV にも末尾プールが他より 1 行少ない形で正しく書き出される。

### Q2. シフト制約により SA がほぼ動かない

→ `max_shift` が厳しすぎる、または H2H が分散困難な構造になっている可能性。まず `--shift-constraint` を外して「制約なしで解けるか」を確認するとよい。それでも残る H2H ペアは、`priority_pair` で重み付けして再実行する。

### Q3. SA が途中で止まる / クラッシュした

→ ベスト更新のたびに `--out` CSV が atomic に更新されているので、途中で止めても最新ベストが残っている。再実行時は `--restarts` を減らすか `--seed` を変えて続けるとよい。

### Q4. `--matches` が大きすぎて読み込みが遅い

→ 現状 JSONL の逐次読み込みしかしていないので、大規模 DB では事前に「参加者 vs 参加者の試合のみ」に絞って中間ファイルを作るとよい。`jq` の例:

```bash
jq -c '. | select(.winner_id as $w | .loser_id as $l |
                   [1001,1002,...] | index($w) and index($l))' \
    all_matches.jsonl > matches_filtered.jsonl
```

### Q5. 「expected_seeding.csv と差分が出る」

→ Python のバージョンや OS によって浮動小数の微小差異で SA の経路が変わり、最終シードが別の等価な最適解に落ちることがある。エネルギーが同じなら問題ない。厳密に再現したい場合は `--seed` とイテレーション数を固定すれば同じ環境なら同じ結果になる。

### Q6. 初期エネルギーが 0 にならない / SA で改善しない

→ シフト制約が厳しすぎて分離の自由度がない、または `priority_pair` がそもそも設定されていない可能性。`--iterations` を増やし、`--t-start` を上げて探索性を確保するのが第一手。

---

## 7. スコープ外

このツールは「シード CSV を出力する」ところまでが責務。以下は**含まない**:

- **start.gg API 連携**: CSV を大会管理プラットフォームにアップロードするのは別ツール (start.gg 本家の UI、または自前の GraphQL 経由)
- **ランキング計算 (Glicko2 / OpenSkill / Banzuke 等)**: 外部で計算した結果を JSONL で与える前提。`src.ranking_merge` は複数ランキングの「統合」のみで、レーティング計算そのものは行わない
- **Bracket 生成**: 出力はプール割当のみ。prefix phase から elimination bracket への遷移は別プロセス
- **参加者取得**: ランキングと参加者リストは外部から手で (あるいは別ツールで) 用意する

本ツールは **入力 3 種 (ranking / participants / matches) → CSV 1 枚** の変換に特化した純粋関数として設計されている。他ツールとの連携はパイプで繋げるだけで済むようになっている。

---

## 8. 第 1 シードの扱い

デフォルトでは **第 1 シード (`within_pool_seed=1`) は完全に固定** される。これは

- 大会前に「各プールのトップシードは誰か」を告知済みのケースで整合性を壊さない
- サーペンタイン配置の骨格 (上位層を均等に散らす) を維持する

という 2 つの運用要請から来ている。

一方、極端な H2H (各プールのトップシード同士が直近で何度も対戦している、など) の場合は、第 1 シードも動かせた方が良い結果になる。そのため **`--shift-constraint "1:N"` (N >= 1) を明示指定したときのみ**、第 1 シードも swap 候補に含めるようにしている。

### 挙動まとめ

| 指定 | 第 1 シードの扱い |
|---|---|
| `--shift-constraint` なし / `"1:"` を含まない | 完全固定 (デフォルト) |
| `--shift-constraint "1:0"` | swap 候補には入るが max_shift=0 なので実質固定 |
| `--shift-constraint "1:1"` | ±1 プールまで動ける |
| `--shift-constraint "1:N"` (N >= 2) | ±N プールまで動ける |

### 使用例

```bash
python3 -m src.seeder \
    --participants p.txt --ranking r.jsonl --matches m.jsonl \
    --pools 8 --eval-fn tiered \
    --shift-constraint "1:1" \
    --shift-constraint "2:2" \
    --out seeding.csv
```

### 推奨

**通常は第 1 シードは動かさない (`"1:N"` を指定しない) ほうが良い。** 事前告知との整合性や、「最上位シード同士を別プールに散らすのは運営の基本設計」という前提を崩すため、明確な理由 (特定ペアが構造上分離不可能、など) がある場合に限定的に使う。

SA は「動かしても良いが動かさなくても同等のエネルギーになる」場合は `move_penalty` によって動かさない方を選ぶため、動かす動機 (H2H 削減) が強くなければ第 1 シードの初期配置は概ね維持される。

---

## 9. 大規模大会での本格運用例 (500 人 / 32 プール)

500 人規模の大会で、過去 1 年の H2H を tiered 重みで最小化する例。
上位シード層ほど移動を抑え、下位ほど自由に動かす典型パターン。

### 想定ケース

- 参加者 500 人、32 プール (各プール 15〜16 人)
- 直近 4 ヶ月の再戦を避けたい + 特定ペア 2 組は強制分離
- 上位シード (seed 1) は固定、seed 2 は最小限、seed 5 以降は自由

### コマンド

```bash
python3 -m src.seeder \
    --participants tournament_participants.txt \
    --ranking final_ranking.jsonl \
    --matches matches_1yr.jsonl \
    --pools 32 \
    --eval-fn tiered \
    --eval-date 2026-04-16 \
    --h2h-days 365 \
    --iterations 1000000 \
    --restarts 20 \
    --t-start 5.0 --t-end 0.001 \
    --max-penalty 10.0 \
    --move-penalty 0.1 \
    --shift-constraint "2:1" \
    --shift-constraint "3:2" \
    --shift-constraint "4:4" \
    --shift-constraint "5:8" \
    --shift-constraint "6:16" \
    --priority-pair "<uid_a>,<uid_b>,20" \
    --priority-pair "<uid_c>,<uid_d>,20" \
    --out seeding.csv
```

### パラメータの意図

- `--iterations 1000000 --restarts 20`: 大規模探索で局所解回避
- `--t-start 5.0 --t-end 0.001`: 幾何冷却、広く探索してから収束
- `--max-penalty 10.0`: 最悪プールのペア和を強く引き下げる
- `--move-penalty 0.1`: 初期サーペンタインに近い配置を優先
- `--shift-constraint "2:1" "3:2" "4:4" "5:8" "6:16"`: seed 層ごとに許容移動幅を指数的に緩める
- `--priority-pair ... 20`: 特定の要注意ペア (例: 直近で複数回対戦) を強制分離 (通常 tiered 重みの 4 倍程度)

### 期待される結果

- 直近 60 日の再戦数: 初期 50〜60 → 最終 0〜2
- 365 日以内の総ペア: 約 -85%
- `priority_pair` に指定したペア: 確実に別プール

### 第 1 シードも動かしたい場合

デフォルトでは第 1 シード (`within_pool_seed=1`) は固定。動かすには `--shift-constraint "1:N"` (N >= 1) を指定する。例えば `--shift-constraint "1:1"` で第 1 シードも ±1 プール動ける。**運用上は固定推奨** (大会前告知との整合性のため)。詳細は [第 1 シードの扱い](#8-第-1-シードの扱い) を参照。

---

## 10. 並列実行による高速化

多点スタート焼きなまし ([ALGORITHM.md §6.4](ALGORITHM.md#64-多点スタート焼きなまし-multi-start-simulated-annealing)) の各 restart は独立な乱数 seed を使うので **完全に並列化可能**。DELTA Open (500 人 / 32 プール、1M iterations × 20 restarts) では 16 並列で実行時間を ~30 分に短縮した。

`--seed` で乱数を明示指定して、外部シェル (GNU parallel / xargs / shell script) から別プロセスとして `--restarts 1` で N 個走らせる構成が最もシンプル。シーダー本体の並列化オプションは提供していないが、プロセスレベルで十分に並列化できる。

### アプローチ A: GNU parallel

```bash
seq 1 20 | parallel -j 8 '
  python3 -m src.seeder \
    --participants participants.txt \
    --ranking ranking.jsonl \
    --matches matches.jsonl \
    --pools 32 --eval-fn tiered \
    --eval-date 2026-04-16 \
    --iterations 1000000 --restarts 1 \
    --seed {} \
    --t-start 5.0 --t-end 0.001 \
    --max-penalty 10.0 --move-penalty 0.1 \
    --shift-constraint "2:1" --shift-constraint "3:2" \
    --shift-constraint "4:4" --shift-constraint "5:8" \
    --out seeding_seed{}.csv \
    > seeding_seed{}.log 2>&1
'
```

20 個の seed を `-j 8` で 8 プロセス同時に実行。出力ファイル名に seed を含めて衝突回避。進捗ログ (seeder は stdout に出す) を seed 別ファイルに保存しておくと、後工程でベスト run を特定しやすい (`> file 2>&1` で stdout + stderr を両方捕捉)。

### アプローチ B: xargs

```bash
seq 1 20 | xargs -P 8 -I {} bash -c '
  python3 -m src.seeder \
    --participants participants.txt --ranking ranking.jsonl \
    --matches matches.jsonl --pools 32 --eval-fn tiered \
    --iterations 1000000 --restarts 1 --seed {} \
    --t-start 5.0 --t-end 0.001 \
    --max-penalty 10.0 --move-penalty 0.1 \
    --out seeding_seed{}.csv > seeding_seed{}.log 2>&1
'
```

GNU parallel が入っていない環境向け。`xargs -P N` で同時実行数 N を指定。

### アプローチ C: シェルスクリプト (同期バッチ)

```bash
#!/bin/bash
BATCH=8
for seed in $(seq 1 20); do
    python3 -m src.seeder \
        --participants participants.txt --ranking ranking.jsonl \
        --matches matches.jsonl --pools 32 \
        --iterations 1000000 --restarts 1 --seed $seed \
        --out seeding_seed$seed.csv > seeding_seed$seed.log 2>&1 &
    if (( seed % BATCH == 0 )); then
        wait  # 8 個同時起動したら全部終わるまで待つ
    fi
done
wait  # 残りを待つ
```

`&` で非同期起動、`BATCH` 個ごとに `wait` で同期を取る方式。GNU parallel / xargs が使えない最小環境でも動く。

### 最良解の選択

並列実行後、N 個の CSV から最良 (energy 最小) を選ぶ:

```bash
# 各 run のログに "ベストエネルギー: X" が出るので grep で拾う
best_seed=""
best_e=""
for f in seeding_seed*.log; do
    seed=$(echo $f | sed 's/.*seed//;s/.log//')
    e=$(grep "ベストエネルギー:" $f | tail -1 | awk '{print $2}')
    if [[ -z "$best_e" ]] || (( $(echo "$e < $best_e" | bc -l) )); then
        best_e=$e
        best_seed=$seed
    fi
done
echo "Best: seed=$best_seed, energy=$best_e"
cp seeding_seed${best_seed}.csv seeding_final.csv
```

各 CSV は atomic write で出力されているので、途中で止まった run の CSV も「そこまでの最良解」として有効 (ただし早期終了した run のエネルギーは他より悪いはずなので、上記ログベースの選択で自然に除外される)。

### DELTA 本番での運用

実績値:

- `--iterations 1000000 --restarts 20` (合計 2000 万イテレーション) の大規模探索を **16 並列** で実行
- CPU コア 16 個で通算 ~30 分 (sequential なら ~8 時間)
- best 更新のたびに CSV を atomic write (tmp → rename) していたため、途中経過の保全と異常終了からの復旧が両立
- 最終的に energy 最小の CSV を採用 → start.gg にアップロード

### 並列化の利点と注意

利点:

- **線形スケーリング**: 各 restart は完全に独立なのでロック競合なし。CPU コア数ぶん速くなる
- **探索多様性**: sequential な 20 restart と並列な 20 restart は (seed 系列が同じなら) 探索する解空間が同一なので品質は変わらない
- **フェイルソフト**: 1 プロセスが落ちても他の run は生き残る

注意点:

- 各 run が `--iterations 1000000` で数百 MB 以上のメモリを使う場合があるので、`-j N` の N はマシンの物理 RAM と CPU コア数を考慮して決める
- 出力ファイル名 (`--out`) は必ず seed ごとにユニークにする。同名への並行書き込みは atomic write でも race condition を招く
- 進捗ログ (seeder は stdout に出す) は混在すると読めないので、必ず `> seeding_seed$seed.log 2>&1` で seed 別ファイルに分離する
