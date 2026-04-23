#!/usr/bin/env bash
# サンプル実行: 16人 / 4プール の架空大会で H2H 回避シーディングを試す。
#
# 期待される結果: Initial energy 188 → Best energy 0 (100% 削減)
# 出力先: examples/seeding_out.csv
#
# 使い方:
#   cd $(git rev-parse --show-toplevel) && bash examples/run_example.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

python3 -m src.seeder \
    --participants examples/participants.txt \
    --ranking examples/ranking.jsonl \
    --matches examples/matches.jsonl \
    --pools 4 \
    --h2h-days 365 \
    --eval-date 2025-09-01 \
    --iterations 3000 \
    --restarts 2 \
    --seed 42 \
    --eval-fn tiered \
    --max-penalty 5.0 \
    --move-penalty 0.1 \
    --out examples/seeding_out.csv

echo
echo "生成した CSV:"
cat examples/seeding_out.csv
echo
echo "期待される出力との差分:"
diff examples/expected_seeding.csv examples/seeding_out.csv \
    && echo "  (一致しました)" \
    || echo "  (差分あり — 環境差や SA の seed 依存で多少ズレる可能性があります)"
