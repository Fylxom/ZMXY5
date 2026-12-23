"""三打白骨精（消除小游戏）：只在确认今天没挑战过时开局、走满步数、领血线奖励；选步规则。全部离线。"""

import random
import threading
import unittest
from unittest import mock

from zmxy import state
from zmxy.tasks.events import three_hit as th
from zmxy.tasks.events import three_hit_solver as sv
from zmxy.core import UncertainOutcome, load_tasks
from tests.support import FakeConn, day, run, ts

START, MOVE, REWARD = th.R_START, th.R_MOVE, th.R_REWARD
# 真表 cg1_20261116_2 ThreeHitHelper[1] / ThreeHitEnergy（测试快照里没有这两张表）
CONFIG = {"activityId": 2017, "challengeNum": 1, "challengeTicket": 200, "round": 20, "time": 81,
          "bossHpMax": 8100, "killHp": "2700;5400;8100"}
ENERGY = [{"id": i, "score": s, "advanceTarget": a} for i, s, a in (
    (11, 5, 12), (12, 20, 13), (13, 80, -1), (21, 3, 22), (22, 12, 23), (23, 48, -1),
    (31, 4, 32), (32, 16, 33), (33, 64, -1))]
RULES = sv.Rules({r["id"]: (r["score"], r["advanceTarget"]) for r in ENERGY})
NOW = ts(2026, 9, 1)
POOL = [[11, 21, 31] * 3, [21, 31, 11] * 3, [31, 11, 21] * 3]


def info(**act):
    return {**day(), "eliminateAct": act}


class Server:
    """假服务器：每步回空合成记录，走满 round 步回 eliminateAct。"""

    def __init__(self, steps=20, total=0, reward=None):
        self.steps, self.total, self.reward, self.moves = steps, total, reward or [], 0

    def start(self, body):
        return {"ballPool": [row[:] for row in POOL], "step": 0, "score": 0}

    def move(self, body):
        self.moves += 1
        if body.get("timeEnd") or self.moves >= self.steps:
            return {"score": 600, "eliminateAct": {"count": 1, "totalHit": self.total + 600, "reward": self.reward}}
        return {"log": [], "step": self.moves, "score": self.moves * 10}

    def conn(self, **extra):
        return FakeConn({START: self.start, MOVE: self.move, **extra})


class ThreeHitTaskTests(unittest.TestCase):
    def setUp(self):
        for target, name, value in ((th, "STEP_DELAY", (0.0, 0.0)), (sv, "WIDE", 3), (sv, "SHORTLIST", 2), (sv, "LOOKAHEAD", 2),
                                    (sv, "PATHS", 3), (sv, "NEXT_PATHS", 2), (sv, "CHAIN_NODES", 5), (sv, "NEXT_NODES", 2),
                                    (sv, "TAIL_SAMPLES", 1)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_task(self, conn, information, activity_open=True, stop=None, log=None, options=None):
        with mock.patch.object(state, "row", side_effect=lambda table, key: CONFIG if table == "ThreeHitHelper" else None), \
             mock.patch.object(state, "table_rows", side_effect=lambda name: ENERGY if name == "ThreeHitEnergy" else []), \
             mock.patch.object(state, "activity_open", return_value=activity_open):
            return run("three_hit", conn, information, options=options, now=NOW, stop=stop, log=log)

    def test_plays_one_free_round_until_server_ends_it(self):
        server = Server()
        conn = server.conn()
        result = self.run_task(conn, info(count=0, totalHit=0))
        self.assertEqual(result.status, "submitted", result.detail)
        self.assertEqual(conn.routes().count(START), 1)
        self.assertEqual(conn.routes().count(MOVE), 20)
        self.assertNotIn({"oldPos": {}, "newPos": {}, "timeEnd": 1}, conn.bodies(MOVE))
        for body in conn.bodies(MOVE):
            self.assertEqual(set(body), {"oldPos", "newPos"})
            self.assertNotEqual(body["oldPos"], body["newPos"])
        self.assertIn("伤害 600", result.detail)

    def test_first_move_is_a_real_merge_in_server_coordinates(self):
        pool = [[11, 11, 21, 31, 21, 31, 21, 31, 21], [31, 21, 31, 21, 31, 11, 31, 21, 31], [21, 31, 21, 31, 21, 31, 21, 31, 21]]
        server = Server()
        conn = FakeConn({START: {"ballPool": pool}, MOVE: server.move})
        self.run_task(conn, info(count=0))
        first = conn.bodies(MOVE)[0]
        cells = flat(pool)
        a = first["oldPos"]["y"] * 9 + first["oldPos"]["x"]
        b = first["newPos"]["y"] * 9 + first["newPos"]["x"]
        cells[a], cells[b] = cells[b], cells[a]
        self.assertTrue(RULES.groups(cells), first)

    def test_rule_check_is_reported(self):
        merged = {"log": [{"merge": [{"x": 0, "y": 0, "v": 12}], "new": [{"x": 1, "y": 0, "v": 21}, {"x": 2, "y": 0, "v": 31}]}]}
        pool = [[11, 11, 21, 31, 21, 31, 21, 31, 21], [31, 21, 31, 21, 31, 11, 31, 21, 31], [21, 31, 21, 31, 21, 31, 21, 31, 21]]
        moves = []

        def move(body):
            moves.append(body)
            return merged if len(moves) == 1 else {"score": 30, "eliminateAct": {"count": 1, "totalHit": 30}}

        with mock.patch.object(sv, "choose", return_value=(2, 9 + 5)):  # 最下行 x=2 ↔ 中间行 x=5 的 11
            result = self.run_task(FakeConn({START: {"ballPool": pool}, MOVE: move}), info(count=0))
        self.assertEqual(moves[0], {"oldPos": {"x": 2, "y": 0}, "newPos": {"x": 5, "y": 1}})
        self.assertIn("合成规则核对 1/1 步一致", result.detail)

    def test_log_without_merge_is_not_counted_as_mismatch(self):
        no_merge = {"log": [{"new": [{"x": 1, "y": 0, "v": 21}]}]}
        moves = []

        def move(body):
            moves.append(body)
            return no_merge if len(moves) == 1 else {"score": 30, "eliminateAct": {"count": 1, "totalHit": 30}}

        result = self.run_task(FakeConn({START: {"ballPool": POOL}, MOVE: move}), info(count=0))
        self.assertNotIn("合成规则核对", result.detail)

    def test_stop_during_step_wait_sends_no_more_moves(self):
        stop = threading.Event()
        server = Server(steps=99)
        with mock.patch.object(th, "STEP_DELAY", (0.01, 0.01)):
            conn = server.conn(**{START: lambda body: stop.set() or server.start(body)})
            result = self.run_task(conn, info(count=0), stop=stop)
        self.assertEqual(conn.bodies(MOVE), [{"oldPos": {}, "newPos": {}, "timeEnd": 1}])  # 等待中停止：这一步不发，直接收尾
        self.assertEqual(result.status, "blocked", result.detail)

    def test_server_log_updates_board_and_reports_first_merges(self):
        known = {r["id"]: 0 for r in ENERGY}
        cells = flat(POOL)
        first = th.apply_log(cells, [{"merge": [{"x": 0, "y": 0, "v": 12}], "new": [{"x": 1, "y": 0, "v": 33}, {"x": 2, "y": 0, "v": 23}]},
                                     {"merge": [{"x": 4, "y": 1, "v": 22}], "new": []}], known)
        self.assertEqual(first, [0])
        self.assertEqual(cells[:3], [12, 33, 23])
        self.assertEqual(cells[13], 22)
        self.assertIsNone(th.apply_log(cells, [{"merge": [{"x": 9, "y": 0, "v": 12}]}], known))
        self.assertIsNone(th.apply_log(cells, [{"merge": [{"x": 0, "y": 0, "v": 99}]}], known))

    def test_ends_with_time_end_when_server_does_not_finish(self):
        conn = Server(steps=99).conn()
        result = self.run_task(conn, info(count=0))
        self.assertEqual(result.status, "submitted", result.detail)
        self.assertEqual(conn.bodies(MOVE)[-1], {"oldPos": {}, "newPos": {}, "timeEnd": 1})
        self.assertEqual(len(conn.bodies(MOVE)), 21)

    def test_refused_time_end_still_claims_rewards_after_refresh(self):
        # 服务器已先超时结束本轮：收尾被明确拒绝，不重发；刷新拿到最新累计伤害照常领奖，结果里说明
        server = Server(steps=99)

        def move(body):
            return "本轮已结束" if body.get("timeEnd") else server.move(body)

        conn = server.conn(**{MOVE: move, REWARD: {}})
        fresh = info(count=1, totalHit=3000, reward=[0, 0, 0])
        with mock.patch("zmxy.core.Session.refresh", lambda s: fresh):
            result = self.run_task(conn, info(count=0, totalHit=0))
        self.assertEqual(conn.bodies(MOVE).count({"oldPos": {}, "newPos": {}, "timeEnd": 1}), 1)
        self.assertEqual(conn.bodies(REWARD), [{"index": 0}])
        self.assertIn("收尾“时间到”被服务器拒绝", result.detail)
        self.assertIn("伤害 未知", result.detail)
        self.assertEqual(result.status, "submitted", result.detail)

    def test_refused_time_end_with_failed_refresh_uses_login_info(self):
        server = Server(steps=99)
        conn = server.conn(**{MOVE: lambda body: "本轮已结束" if body.get("timeEnd") else server.move(body)})

        def refresh(s):
            raise th.p.AllianceError("断了")

        with mock.patch("zmxy.core.Session.refresh", refresh):
            result = self.run_task(conn, info(count=0, totalHit=5500, reward=[1]))
        self.assertEqual(conn.bodies(REWARD), [{"index": 1}])  # 按登录时的 5500 领第 2 档
        self.assertIn("刷新角色失败", result.detail)

    def test_uncertain_time_end_is_raised(self):
        server = Server(steps=99)

        def move(body):
            if body.get("timeEnd"):
                raise TimeoutError("t")
            return server.move(body)

        with self.assertRaises(UncertainOutcome):
            self.run_task(server.conn(**{MOVE: move}), info(count=0))

    def test_already_played_today_never_starts(self):
        conn = Server().conn()
        result = self.run_task(conn, info(count=1, totalHit=0))
        self.assertEqual(result.status, "skipped", result.detail)
        self.assertEqual(conn.sent, [])

    def test_missing_eliminate_act_blocks_to_protect_tickets(self):
        conn = Server().conn()
        result = self.run_task(conn, day())
        self.assertEqual(result.status, "blocked")
        self.assertIn("点券", result.detail)
        self.assertEqual(conn.sent, [])

    def test_claims_reached_unclaimed_reward_lines(self):
        conn = Server(total=5000, reward=[1]).conn()
        result = self.run_task(conn, info(count=0, totalHit=5000, reward=[1]))
        self.assertEqual(result.status, "submitted", result.detail)
        self.assertEqual(conn.bodies(REWARD), [{"index": 1}])

    def test_claims_rewards_even_when_free_round_used(self):
        conn = Server().conn()
        result = self.run_task(conn, info(count=1, totalHit=8100, reward=[1, 1]))
        self.assertEqual(conn.routes(), [REWARD])
        self.assertEqual(conn.bodies(REWARD), [{"index": 2}])
        self.assertEqual(result.status, "submitted", result.detail)

    def test_closed_activity_skips(self):
        conn = Server().conn()
        result = self.run_task(conn, info(count=0), activity_open=False)
        self.assertEqual(result.status, "skipped")
        self.assertEqual(conn.sent, [])

    def test_stop_mid_round_still_closes_round(self):
        stop = threading.Event()
        server = Server(steps=99)

        def move(body):
            if server.moves == 2:
                stop.set()
            return server.move(body)

        conn = server.conn(**{MOVE: move})
        result = self.run_task(conn, info(count=0), stop=stop)
        self.assertEqual(result.status, "blocked", result.detail)
        self.assertEqual(conn.bodies(MOVE)[-1], {"oldPos": {}, "newPos": {}, "timeEnd": 1})
        self.assertEqual(conn.routes().count(START), 1)

    def test_high_mode_is_passed_to_solver_and_shown(self):
        server = Server()
        with mock.patch.object(sv, "choose", wraps=sv.choose) as spy:
            result = self.run_task(server.conn(), info(count=0), options={"mode": sv.HIGH})
        self.assertEqual(result.status, "submitted", result.detail)
        self.assertTrue(spy.call_args_list)
        self.assertTrue(all(call.kwargs["mode"] == sv.HIGH for call in spy.call_args_list))
        self.assertIn("冲高分", result.detail)

    def test_default_mode_is_stable(self):
        result = self.run_task(Server().conn(), info(count=0))
        self.assertIn("求稳", result.detail)

    def test_unknown_mode_blocks_without_request(self):
        conn = Server().conn()
        result = self.run_task(conn, info(count=0), options={"mode": "乱写"})
        self.assertEqual(result.status, "blocked")
        self.assertEqual(conn.sent, [])

    def test_declares_routes_and_no_spends(self):
        spec = load_tasks()["three_hit"]
        self.assertEqual(spec.title, "三打白骨精")
        self.assertEqual(spec.modes, ((sv.STABLE, "求稳"), (sv.HIGH, "冲高分")))
        self.assertEqual(spec.default_mode, sv.STABLE)
        self.assertEqual(spec.group, "活动")
        self.assertEqual(spec.spends, frozenset())
        self.assertEqual(spec.writes, frozenset({START, MOVE, REWARD}))

    def test_transport_failure_on_start_is_uncertain_and_not_resent(self):
        conn = FakeConn(exc=TimeoutError("t"))
        with self.assertRaises(UncertainOutcome):
            self.run_task(conn, info(count=0))
        self.assertEqual(conn.sent, [(START, {})])


def flat(board):
    """服务器给的三行棋盘 → 求解器用的一整串。"""
    return [v for row in board for v in row]


def cells_of(top, mid, bottom):
    """按屏幕上看的顺序写（上 / 中 / 下），转成服务器坐标（y=0 最下）。"""
    return flat([bottom, mid, top])


# 上、中两行交错排，任何一列都不会竖着三连
TOP = [21, 31, 21, 31, 21, 31, 21, 31, 21]
MID = [31, 21, 31, 21, 31, 21, 31, 21, 31]


class SolverRuleTests(unittest.TestCase):
    def test_base_balls_and_mean_refill(self):
        self.assertEqual(RULES.base, [11, 21, 31])
        self.assertEqual(RULES.refill_mean, 4.0)

    def test_horizontal_three_merges_into_left_cell(self):
        cells = cells_of(TOP, MID, [11, 11, 11, 21, 31, 21, 31, 21, 31])
        self.assertEqual(RULES.resolve(cells), (20 - 15, 1))
        self.assertEqual(cells[:3], [12, None, None])

    def test_long_run_splits_into_threes_from_left(self):
        cells = cells_of(TOP, MID, [11, 11, 11, 11, 11, 21, 31, 21, 31])
        RULES.resolve(cells)
        self.assertEqual(cells[:5], [12, None, None, 11, 11])

    def test_level_three_never_merges(self):
        cells = cells_of(TOP, MID, [13, 13, 13, 21, 31, 21, 31, 21, 31])
        self.assertEqual(RULES.resolve(cells), (0.0, 0))

    def test_vertical_merge_lands_at_bottom(self):
        cells = cells_of([11] + TOP[1:], [11] + MID[1:], [11, 21, 31, 21, 31, 21, 31, 21, 31])
        self.assertEqual(RULES.groups(cells), [(0, 9, 18)])
        RULES.resolve(cells)
        self.assertEqual((cells[0], cells[9], cells[18]), (12, None, None))

    def test_overlapping_groups_use_each_cell_once_lowest_first(self):
        cells = cells_of([11] + TOP[1:], [11] + MID[1:], [11, 11, 11, 21, 31, 21, 31, 21, 31])
        self.assertEqual(RULES.groups(cells), [(0, 1, 2)])

    def test_upgraded_ball_cascades_before_refill(self):
        # 最下行 12 12 11 11 _：把中间行 x=2 的 11 换到最下行 x=4 → 11 三连合成 12 → 12 三连再合成 13
        mid = [31, 21, 11, 21, 31, 21, 31, 21, 31]
        bottom = [12, 12, 11, 11, 31, 21, 31, 21, 31]
        cells = cells_of(TOP, mid, bottom)
        quick, after, merges = RULES.immediate(cells, 4, 9 + 2)
        self.assertEqual(merges, 2)
        self.assertEqual(after[:5], [13, None, None, None, None])
        self.assertEqual(quick, (20 - 15) + (80 - 60) + 4 * RULES.refill_mean)

    def test_choose_takes_a_merging_swap(self):
        cells = cells_of(TOP, [31, 21, 31, 21, 31, 11, 31, 21, 31], [11, 11, 21, 31, 21, 31, 21, 31, 21])
        with mock.patch.multiple(sv, WIDE=4, SHORTLIST=3, LOOKAHEAD=3, PATHS=6, NEXT_PATHS=3):  # 只测选出的是能合成的交换，不测完整参数
            a, b = sv.choose(RULES, cells, 20, random.Random(1))
        cells[a], cells[b] = cells[b], cells[a]
        self.assertTrue(RULES.groups(cells))

    def test_both_modes_take_a_merging_swap(self):
        cells = cells_of(TOP, [31, 21, 31, 21, 31, 11, 31, 21, 31], [11, 11, 21, 31, 21, 31, 21, 31, 21])
        with mock.patch.multiple(sv, WIDE=4, SHORTLIST=3, LOOKAHEAD=3, PATHS=6, NEXT_PATHS=3):
            for mode in (sv.STABLE, sv.HIGH):
                board = list(cells)
                a, b = sv.choose(RULES, board, 20, random.Random(1), mode)
                board[a], board[b] = board[b], board[a]
                self.assertTrue(RULES.groups(board), mode)

    def test_exact_chain_expectation_matches_sampling(self):
        rng = random.Random(5)
        cells = [rng.choice(RULES.base) for _ in range(sv.CELLS)]
        RULES.resolve(cells)
        RULES.chain(cells, rng)
        opts = sorted((r for a, b in sv.SWAPS if (r := RULES.immediate(cells, a, b)) and r[2]), key=lambda r: -r[0])
        after = opts[0][1]
        exact = RULES.expect(after, 10 ** 6, random.Random(1))
        sampled = sum(RULES.chain(list(after), random.Random(s), paid=True) for s in range(20000)) / 20000
        self.assertAlmostEqual(exact, sampled, delta=0.5)

    def test_expectation_is_zero_when_refill_cannot_merge(self):
        # 唯一的空位两边是不同颜色、上下也不同：补什么都凑不成三连
        cells = cells_of(TOP, MID, [None, 21, 31, 21, 31, 21, 31, 21, 31])
        cells[9], cells[18] = 11, 21
        self.assertEqual(RULES.expect(cells, 100, random.Random(1)), 0.0)

    def test_merge_swaps_finds_every_merging_swap_on_stable_board(self):
        rng = random.Random(9)
        for _ in range(20):
            cells = [rng.choice(RULES.base) for _ in range(sv.CELLS)]
            RULES.resolve(cells)
            RULES.chain(cells, rng)
            every = {(a, b) for a, b in sv.SWAPS if (r := RULES.immediate(cells, a, b)) and r[2]}
            self.assertEqual(set(RULES.merge_swaps(cells)), every)

    def test_refill_chain_fills_every_empty_cell(self):
        cells = cells_of(TOP, MID, [None, None, 11, 21, 31, 21, 31, 21, 31])
        gain = RULES.chain(cells, random.Random(3))
        self.assertNotIn(None, cells)
        self.assertGreater(gain, 0)


if __name__ == "__main__":
    unittest.main()
