# h2h-seeder

**大会のプール割当を、直近の対戦 (H2H = head-to-head) が同プールに集中しないように最適化するツール。**

ランキング (JSONL) と参加者リスト (TSV) と過去の試合履歴 (JSONL) を入力として、サーペンタイン配置を初期解に Simulated Annealing で同プール内の H2H ペナルティを最小化し、シード CSV を出力する。外部依存なし (Python 3.11+ 標準ライブラリのみ)。

## 特徴

- **サーペンタイン (snake) 初期配置**: start.gg 等と同じ蛇行シードで公正な初期プールを構築
- **within_pool_seed を保存したまま最適化**: 第 1 シードはデフォルト固定 (必要なら `--shift-constraint "1:N"` で可動化可能)、各プレイヤーの「プール内順位」は不変
- **シフト制約**: seed 2 は ±1 プール、seed 3 は ±2 プールまで、というようにシード層ごとに移動幅を制限可能
- **tiered / recency / count 評価関数**: 古い試合の重みをどう下げるかを選べる (月単位の階段 or 指数減衰)
- **priority_pair**: どうしても避けたいペアを強制分離
- **move_penalty**: 不必要な移動を抑え、初期サーペンタインに近い解を優先
- **多点スタート SA (`--restarts N`)**: 独立な乱数 seed で N 回走らせ全試行中のベストを採用。単発より高確率で大域最適に近い解へ到達 (詳細: [ALGORITHM.md §6.4](ALGORITHM.md#64-多点スタート焼きなまし-multi-start-simulated-annealing))
- **並列実行対応**: 各 restart は完全に独立なので GNU parallel / xargs / shell で別プロセスとして並列化可能。DELTA Open では 20 restarts × 16 並列で ~30 分 (詳細: [USAGE.md §10](USAGE.md#10-並列実行による高速化))
- **restarts + atomic CSV write**: 複数シードで探索、ベスト更新のたびに CSV を tmp → rename で安全に上書き

## インストール

外部依存はない。リポジトリをクローンするだけで使える (Python 3.11+)。

```bash
git clone <このリポジトリ>
cd h2h-seeder
python3 -m src.seeder --help
```

pip 経由でインストールする場合:

```bash
pip install .            # pyproject.toml 経由で h2h-seeder コマンドをインストール
h2h-seeder --help
```

## クイックスタート

サンプル (16人 / 4プール / 架空プレイヤー) を実行:

```bash
bash examples/run_example.sh
```

または同等のコマンド:

```bash
python3 -m src.seeder \
    --participants examples/participants.txt \
    --ranking examples/ranking.jsonl \
    --matches examples/matches.jsonl \
    --pools 4 \
    --h2h-days 365 \
    --eval-date 2025-09-01 \
    --iterations 3000 \
    --restarts 2 \
    --out examples/seeding_out.csv
```

サンプルの期待結果: Initial energy 188 → Best energy 0 (全 H2H ペアを別プールに分離)。

テスト実行:

```bash
python3 -m unittest discover -s tests
```

## 入力フォーマット

### 参加者 TSV (`--participants`)

`user_id<TAB>display_name` 形式。`#` で始まる行は無視。

```tsv
1001	Alice
1002	Bob
1003	Charlie
```

後方互換として `seed<TAB>user_id<TAB>display` の3列形式も受け付ける。

### ランキング JSONL (`--ranking`)

1行1プレイヤー。必須フィールド: `rank`, `user_id`。任意: `display`, `final_score` 他。

```json
{"rank": 1, "user_id": 1001, "display": "Alice", "final_score": 100.0}
{"rank": 2, "user_id": 1002, "display": "Bob",   "final_score": 95.3}
```

ランキングに載っていない参加者は末尾 (unranked) として扱う。

### 試合履歴 JSONL (`--matches`)

1行1試合。必須: `winner_id`, `loser_id`, `timestamp` (unix 秒) または `date` (ISO 8601)。

```json
{"winner_id": 1001, "loser_id": 1008, "timestamp": 1750000000, "tournament": "Weekly #1"}
{"winner_id": 1002, "loser_id": 1007, "date": "2025-06-15"}
```

`--matches` を省略すると H2H 情報なしの純粋なサーペンタイン配置となる。

## 出力フォーマット

CSV (列: `pool, within_pool_seed, user_id, display, ranking_rank, initial_pool, initial_pool_seed`)。`initial_*` は SA 前のサーペンタイン配置での位置 (移動量の確認用)。

## プール数 (`--pools`) の選び方

`--pools N` で「ブラケット数 = プール数」を指定する (必須・1 以上)。`参加者数 / プール数 ≒ 1 プールあたりの層数 (= within_pool_seed の最大値)` となる。

| 大会規模 | 参加者の目安 | 推奨プール数 | 1 プールあたり人数 |
|---|---|---|---|
| 大規模 | 500 人+ | 32 | 15〜20 人 |
| 中規模 | 100〜200 人 | 16 | 6〜12 人 |
| 小規模 | 32〜60 人 | 8 | 4〜8 人 |
| 簡易 | 16〜32 人 | 4 | 4〜8 人 |
| 最小 | 8 人以下 | 2 | 4 人以下 |

補足:

- `N / K` が割り切れない場合は末尾プールが 1 人少なくなる (不均等プールも正しく処理される)
- `--pools 1` (全員 1 プール) や `--pools = 参加者数` (1 人 1 プール) のような極端なケースも動作するが、H2H 最適化はほぼ無意味になる
- プール数を増やすとプール内の層数 (within_pool_seed) が減り、SA の探索空間も狭まる

## アルゴリズム概要

サーペンタイン配置で「global rank 1..K を Pool 1..K、K+1..2K を Pool K..1」と蛇行させ、同じ within_pool_seed 行内でのみスワップを許す SA で同プール H2H スコアを最小化する。エネルギー関数は `sum(pair_scores) + max_penalty × max_pair + move_penalty × total_moves`。pair_score は試合日からの経過日数で tiered に重み付け。第 1 シード (within_pool_seed=1) はデフォルトで固定 (必要に応じて `--shift-constraint "1:N"` で可動化可能。詳細は [USAGE.md §8](USAGE.md#8-第-1-シードの扱い) を参照)。

詳細: [ALGORITHM.md](ALGORITHM.md) (数式、冷却スケジュール、不変量)

詳細 CLI: [USAGE.md](USAGE.md) (全オプション、トラブルシューティング、ランキング統合ツール)

- 大規模大会 (500 人 / 32 プール) での本格運用例は [USAGE.md §9](USAGE.md#9-大規模大会での本格運用例-500-人--32-プール)
- 第 1 シード可動化オプションの運用指針は [USAGE.md §8](USAGE.md#8-第-1-シードの扱い)
- 並列実行 (GNU parallel / xargs / shell script) による大規模探索の高速化手順は [USAGE.md §10](USAGE.md#10-並列実行による高速化)

## ライセンス

MIT License. 詳細は [LICENSE](LICENSE) を参照。
