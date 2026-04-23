#!/usr/bin/env python3
"""src/seeder.py の単体テスト。"""
from __future__ import annotations

import datetime as dt
import itertools
import sys
import unittest
from pathlib import Path

# src/ をインポートパスに追加
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.seeder import (  # noqa: E402
    eval_raw_count,
    make_eval_recency_weighted,
    pool_energy,
    pools_to_slots,
    serpentine_assignment,
    set_priority_pairs,
    simulated_anneal,
    slots_to_pools,
    total_energy,
)


class TestSerpentine(unittest.TestCase):
    def test_16_players_4_pools(self):
        uids = list(range(1, 17))
        pools = serpentine_assignment(uids, 4)
        self.assertEqual(pools[0], [1, 8, 9, 16])
        self.assertEqual(pools[1], [2, 7, 10, 15])
        self.assertEqual(pools[2], [3, 6, 11, 14])
        self.assertEqual(pools[3], [4, 5, 12, 13])

    def test_9_players_4_pools(self):
        uids = list(range(1, 10))
        pools = serpentine_assignment(uids, 4)
        # ranks 1-4 → Pool 0-3 ; 5-8 → Pool 3-0 ; 9 → Pool 0
        self.assertEqual(pools[0], [1, 8, 9])
        self.assertEqual(pools[1], [2, 7])
        self.assertEqual(pools[2], [3, 6])
        self.assertEqual(pools[3], [4, 5])

    def test_all_pools_nonempty(self):
        pools = serpentine_assignment(list(range(1, 17)), 4)
        self.assertTrue(all(len(p) >= 1 for p in pools))


class TestSlotConversion(unittest.TestCase):
    def test_round_trip(self):
        pools = [[1, 8, 9, 16], [2, 7, 10, 15], [3, 6, 11, 14], [4, 5, 12, 13]]
        slots = pools_to_slots(pools)
        self.assertEqual(slots[0], [1, 2, 3, 4])
        self.assertEqual(slots[1], [8, 7, 6, 5])
        self.assertEqual(slots[2], [9, 10, 11, 12])
        self.assertEqual(slots[3], [16, 15, 14, 13])
        recon = slots_to_pools(slots)
        self.assertEqual(recon, pools)

    def test_jagged_pools(self):
        pools = [[1, 8, 9], [2, 7], [3, 6], [4, 5]]
        slots = pools_to_slots(pools)
        self.assertEqual(slots[0], [1, 2, 3, 4])
        self.assertEqual(slots[1], [8, 7, 6, 5])
        self.assertEqual(slots[2], [9, None, None, None])
        self.assertEqual(slots_to_pools(slots), pools)


class TestEnergy(unittest.TestCase):
    def setUp(self):
        # 各テストの独立性のため priority pairs をクリア
        set_priority_pairs({})

    def test_count_eval(self):
        h2h = {
            (1, 2): [dt.date(2025, 1, 1), dt.date(2025, 2, 1)],
            (1, 3): [dt.date(2025, 3, 1)],
        }
        pool = [1, 2, 3]
        self.assertEqual(pool_energy(pool, h2h, eval_raw_count), 3.0)

    def test_recency_weighted(self):
        ref = dt.date(2025, 4, 1)
        h2h = {
            (1, 2): [ref, ref - dt.timedelta(days=60), ref - dt.timedelta(days=120)],
        }
        fn = make_eval_recency_weighted(60.0, ref)
        self.assertAlmostEqual(pool_energy([1, 2], h2h, fn), 1.0 + 0.5 + 0.25, places=4)


class TestSAInvariants(unittest.TestCase):
    def setUp(self):
        set_priority_pairs({})
        self.uids = list(range(1, 17))
        self.pools = serpentine_assignment(self.uids, 4)
        self.slots = pools_to_slots(self.pools)
        self.h2h = {
            (1, 8): [dt.date(2025, 1, 1)] * 10,
            (2, 7): [dt.date(2025, 1, 1)] * 10,
            (1, 2): [],
        }
        self.initial_pos = {
            uid: (pi, wi)
            for pi, pool in enumerate(self.pools)
            for wi, uid in enumerate(pool)
        }
        self.initial_first_seeds = [p[0] for p in self.pools]

    def run_sa(self, iterations=2000):
        final_slots, _ = simulated_anneal(
            [row[:] for row in self.slots],
            self.h2h, eval_raw_count,
            iterations=iterations, t_start=1.0, t_end=0.01,
            seed=1, verbose=False,
        )
        return final_slots, slots_to_pools(final_slots)

    def test_first_seeds_fixed(self):
        _, final_pools = self.run_sa()
        final_first_seeds = [p[0] for p in final_pools]
        self.assertEqual(final_first_seeds, self.initial_first_seeds)

    def test_within_pool_seed_preserved(self):
        _, final_pools = self.run_sa()
        for pi, pool in enumerate(final_pools):
            for wi, uid in enumerate(pool):
                init_pi, init_wi = self.initial_pos[uid]
                self.assertEqual(
                    wi, init_wi,
                    f"uid={uid} moved from seed {init_wi + 1} to {wi + 1}"
                )

    def test_pool_sizes_preserved(self):
        _, final_pools = self.run_sa()
        self.assertEqual(
            [len(p) for p in final_pools],
            [len(p) for p in self.pools],
        )

    def test_all_players_present(self):
        _, final_pools = self.run_sa()
        all_uids = sorted(u for pool in final_pools for u in pool)
        self.assertEqual(all_uids, sorted(self.uids))

    def test_energy_decreases_or_equal(self):
        initial_e = total_energy(self.pools, self.h2h, eval_raw_count)
        _, final_pools = self.run_sa()
        final_e = total_energy(final_pools, self.h2h, eval_raw_count)
        self.assertLessEqual(final_e, initial_e)


class TestShiftConstraint(unittest.TestCase):
    """within_pool_seed=2 のプレイヤーは初期プール ±max_shift を超えないこと。"""

    def setUp(self):
        set_priority_pairs({})

    def test_seed2_shift_constraint(self):
        n_pools = 32
        uids = list(range(1, 32 * 3 + 1))  # 96人、3行
        pools = serpentine_assignment(uids, n_pools)
        slots = pools_to_slots(pools)
        initial_seed2_pool = {}
        for p_idx, pool in enumerate(pools):
            if len(pool) >= 2:
                initial_seed2_pool[pool[1]] = p_idx

        h2h = {}
        d = dt.date(2025, 1, 1)
        seed2_uids = [pool[1] for pool in pools if len(pool) >= 2]
        for a, b in itertools.combinations(seed2_uids, 2):
            h2h[(min(a, b), max(a, b))] = [d] * 3

        MAX_SHIFT = 2
        final_slots, _ = simulated_anneal(
            [row[:] for row in slots],
            h2h, eval_raw_count,
            iterations=5000, t_start=1.0, t_end=0.01, seed=1, verbose=False,
            shift_constraints={1: MAX_SHIFT},
        )
        final_pools = slots_to_pools(final_slots)
        for p_idx, pool in enumerate(final_pools):
            if len(pool) >= 2:
                uid = pool[1]
                init_p = initial_seed2_pool[uid]
                shift = abs(p_idx - init_p)
                self.assertLessEqual(
                    shift, MAX_SHIFT,
                    f"uid={uid} moved from pool {init_p} to {p_idx} "
                    f"(shift={shift} > {MAX_SHIFT})",
                )


class TestJaggedPoolsSA(unittest.TestCase):
    """N が K で割り切れない場合に SA が機能すること。"""

    def setUp(self):
        set_priority_pairs({})

    def test_9_players_4_pools(self):
        uids = list(range(1, 10))
        pools = serpentine_assignment(uids, 4)
        slots = pools_to_slots(pools)
        h2h = {(1, 8): [dt.date(2025, 1, 1)] * 5}
        initial_first_seeds = [p[0] for p in pools]
        initial_pos = {u: (pi, wi) for pi, p in enumerate(pools) for wi, u in enumerate(p)}
        final_slots, _ = simulated_anneal(
            slots, h2h, eval_raw_count,
            iterations=500, t_start=1.0, t_end=0.01, seed=1, verbose=False,
        )
        final_pools = slots_to_pools(final_slots)
        self.assertEqual([p[0] for p in final_pools], initial_first_seeds)
        for pi, pool in enumerate(final_pools):
            for wi, uid in enumerate(pool):
                self.assertEqual(wi, initial_pos[uid][1])
        self.assertEqual([len(p) for p in final_pools], [len(p) for p in pools])


class TestFirstSeedMovable(unittest.TestCase):
    """--shift-constraint '1:N' (N >= 1) 指定で第 1 シードも swap 候補に含まれる。

    デフォルト動作 (shift_constraints に 0 を指定しない) では従来どおり固定。
    """

    def setUp(self):
        set_priority_pairs({})

    def _build(self):
        # 16 人 / 4 プール。第 1 シード (row 0) 全員が互いに H2H を持つ構造を作り、
        # デフォルトでは動かないが shift=1 以上の制約を明示すれば動けるようにする。
        uids = list(range(1, 17))
        pools = serpentine_assignment(uids, 4)
        slots = pools_to_slots(pools)
        # row 0 = [1, 2, 3, 4] (各プールの第 1 シード)。これら全ペアに強い H2H を与える。
        seed1_uids = [pool[0] for pool in pools]
        h2h = {}
        d = dt.date(2025, 1, 1)
        for a, b in itertools.combinations(seed1_uids, 2):
            h2h[(min(a, b), max(a, b))] = [d] * 5
        return uids, pools, slots, h2h, seed1_uids

    def test_default_behavior_first_seed_fixed(self):
        """shift_constraints に 0 が無い場合、第 1 シードは固定 (既存動作の再確認)。"""
        _, pools, slots, h2h, seed1_uids = self._build()
        initial_first_seeds = [p[0] for p in pools]
        final_slots, _ = simulated_anneal(
            [row[:] for row in slots],
            h2h, eval_raw_count,
            iterations=2000, t_start=1.0, t_end=0.01, seed=1, verbose=False,
            shift_constraints={1: 1},    # row 1 の制約のみ、row 0 の指定は無し
        )
        final_pools = slots_to_pools(final_slots)
        # 第 1 シードは初期と同一のまま
        self.assertEqual([p[0] for p in final_pools], initial_first_seeds)

    def test_first_seed_movable_when_constraint_specified(self):
        """--shift-constraint '1:N' を指定すると第 1 シードも動ける。"""
        _, pools, slots, h2h, seed1_uids = self._build()
        initial_seed1_pool = {pool[0]: p_idx for p_idx, pool in enumerate(pools)}
        MAX_SHIFT = 3    # row 0 を最大 3 プール動かす許容
        final_slots, _ = simulated_anneal(
            [row[:] for row in slots],
            h2h, eval_raw_count,
            iterations=5000, t_start=1.0, t_end=0.01, seed=1, verbose=False,
            shift_constraints={0: MAX_SHIFT},
        )
        final_pools = slots_to_pools(final_slots)
        # shift 制約は超えていない
        for p_idx, pool in enumerate(final_pools):
            uid = pool[0]
            init_p = initial_seed1_pool[uid]
            shift = abs(p_idx - init_p)
            self.assertLessEqual(
                shift, MAX_SHIFT,
                f"uid={uid} (seed 1) moved from pool {init_p} to {p_idx} "
                f"(shift={shift} > {MAX_SHIFT})",
            )
        # row 0 の顔ぶれ (マルチセット) は不変 (swap のみ、欠落/増殖なし)
        final_first_seeds = sorted(p[0] for p in final_pools)
        self.assertEqual(final_first_seeds, sorted(seed1_uids))

    def test_first_seed_shift_zero_keeps_fixed(self):
        """--shift-constraint '1:0' を指定しても第 1 シードは動かない (max_shift=0 で固定と等価)。"""
        _, pools, slots, h2h, _ = self._build()
        initial_first_seeds = [p[0] for p in pools]
        final_slots, _ = simulated_anneal(
            [row[:] for row in slots],
            h2h, eval_raw_count,
            iterations=2000, t_start=1.0, t_end=0.01, seed=1, verbose=False,
            shift_constraints={0: 0},    # row 0 を swap 候補に含めるが max_shift=0 → 事実上固定
        )
        final_pools = slots_to_pools(final_slots)
        self.assertEqual([p[0] for p in final_pools], initial_first_seeds)


class TestPriorityPair(unittest.TestCase):
    """priority_pair を与えたとき、該当ペアが分離されやすくなること。"""

    def setUp(self):
        set_priority_pairs({})

    def test_priority_pair_separates(self):
        # 16人 / 4プール。history 無し でも priority_pair があれば分離を試みる。
        uids = list(range(1, 17))
        pools = serpentine_assignment(uids, 4)
        slots = pools_to_slots(pools)

        # uid 1 と 8 は同じ Pool 0 に初期配置される → 分離してほしい
        self.assertEqual(pools[0][0], 1)
        self.assertEqual(pools[0][1], 8)

        # H2H は空だが priority_pair で強制分離
        h2h: dict = {}
        set_priority_pairs({(1, 8): 100.0})

        final_slots, _ = simulated_anneal(
            [row[:] for row in slots],
            h2h, eval_raw_count,
            iterations=2000, t_start=1.0, t_end=0.01, seed=1, verbose=False,
        )
        final_pools = slots_to_pools(final_slots)
        # 1 と 8 は異なるプールに
        pool_of_1 = next(pi for pi, p in enumerate(final_pools) if 1 in p)
        pool_of_8 = next(pi for pi, p in enumerate(final_pools) if 8 in p)
        self.assertNotEqual(pool_of_1, pool_of_8)

        # テスト後クリーンアップ
        set_priority_pairs({})


if __name__ == "__main__":
    unittest.main()
