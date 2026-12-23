"""成长之路：任务进度、领奖和放在最后做的次序。全部离线。"""

import unittest
from unittest import mock

from zmxy import core, login, protocol as p
from zmxy.core import Session, TaskContext, UncertainOutcome, load_tasks
from zmxy.tasks import growth_road as g
from tests.support import FakeConn


def info(quests=(), day=0, week=0, day_claimed=(), week_claimed=(), progress=None):
    progress = progress or {}
    return {
        "quest": [{"id": q, "status": s, **({"progress": progress[q]} if q in progress else {})} for q, s in quests],
        "everyDaySetting": {"activePoint": day, "livenessReward": {str(i): 1 for i in day_claimed}},
        "everyWeekSetting": {"activePoint": week, "livenessReward": {str(i): 1 for i in week_claimed}},
    }


def make(conn, *snapshots):
    """snapshots：依次作为 refresh 返回的角色信息。"""
    s = Session(p.ClientConfig(uid=1, username="u"))
    s._conn, s._link = conn, object()
    s.bind(load_tasks()[g.ID])
    it = iter(snapshots)

    def enter(_link):
        s.info = next(it)
        return s.info

    patcher = mock.patch.object(login, "enter", enter)
    patcher.start()
    return s, TaskContext(s), patcher


class GrowthRoadTests(unittest.TestCase):
    def run_task(self, conn, *snapshots):
        s, ctx, patcher = make(conn, *snapshots)
        try:
            return load_tasks()[g.ID].run(ctx)
        finally:
            patcher.stop()

    def test_runs_last(self):
        self.assertTrue(load_tasks()[g.ID].last)

    def test_nothing_to_claim_is_skipped(self):
        conn = FakeConn()
        r = self.run_task(conn, info([(990001, 1)], day=20))
        self.assertEqual(r.status, "skipped")
        self.assertEqual(conn.sent, [])

    def test_claims_quest_then_rewards_from_local_points(self):
        """领任务后照客户端在本地加活跃度，不重读（第二份快照不该被用到）。"""
        points = g.state.num(g.data.table("Liveness")["990001"]["activePoint"])
        need = g.state.num(g.data.table("LivenessReward")["1"]["activePoint"])
        conn = FakeConn()
        before = info([(990001, 2)], day=need - points)
        r = self.run_task(conn, before, info(day=0))
        self.assertEqual(r.status, "submitted")
        self.assertEqual(conn.sent, [(g.quest.R_COMMIT, {"qId": 990001}), (g.ROUTE_REWARD, {"rewardId": 1})])
        self.assertEqual(before["everyDaySetting"]["activePoint"], need)
        self.assertEqual(before["everyWeekSetting"]["activePoint"], points)

    def test_refused_reward_after_local_points_rereads_once(self):
        """本地算多了、领奖被拒：读一次服务器的活跃度重新算，不算失败。"""
        points = g.state.num(g.data.table("Liveness")["990001"]["activePoint"])
        need = g.state.num(g.data.table("LivenessReward")["1"]["activePoint"])
        conn = FakeConn({g.ROUTE_REWARD: "活跃度不足"})
        r = self.run_task(conn, info([(990001, 2)], day=need - points), info(day=need - 1))
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual([b for _, b in conn.sent], [{"qId": 990001}, {"rewardId": 1}])

    def test_claimed_and_weekly_rewards(self):
        conn = FakeConn()
        r = self.run_task(conn, info(day=60, week=450, day_claimed=[1]))
        self.assertEqual(r.status, "submitted")
        self.assertEqual([b for _, b in conn.sent], [{"rewardId": 2}, {"rewardId": 11}])

    def test_missing_quest_state_blocks(self):
        conn = FakeConn()
        r = self.run_task(conn, {"everyDaySetting": {"activePoint": 99}})
        self.assertEqual(r.status, "blocked")
        self.assertEqual(conn.sent, [])

    def test_missing_points_blocks_rewards_instead_of_assuming_zero(self):
        conn = FakeConn()
        r = self.run_task(conn, {"quest": []})
        self.assertEqual(r.status, "blocked")
        self.assertEqual(conn.sent, [])

    def test_quest_failure_stops_and_does_not_claim_rewards(self):
        conn = FakeConn({g.quest.R_COMMIT: "不可领取"})
        r = self.run_task(conn, info([(990001, 2), (990002, 2)], day=100))
        self.assertEqual(r.status, "blocked")
        self.assertEqual([route for route, _ in conn.sent], [g.quest.R_COMMIT] * 2)  # 几项一起领：一项被拒不影响另一项，但不接着领奖励

    def test_quests_go_together_then_rewards_together(self):
        """一起领；其中一项被拒，领到的照样计数，被拒的不重发。"""
        for refused, status, batches in ((None, "submitted", [2, 2]), (990002, "blocked", [2])):
            conn, sizes = FakeConn({g.quest.R_COMMIT: lambda b, bad=refused: "不可领取" if b["qId"] == bad else {}}), []
            conn.request_many = lambda route, bodies, c=conn, n=sizes: n.append(len(bodies)) or [c.request(route, b) for b in bodies]
            r = self.run_task(conn, info([(990001, 2), (990002, 2)], day=60))
            self.assertEqual((r.status, sizes), (status, batches), r.detail)
            self.assertIn(f"成长任务 {1 if refused else 2} 项", r.detail)
            self.assertEqual(len(conn.sent), len({str(x) for x in conn.sent}))

    def test_doing_but_reached_is_tried_after_ready_ones(self):
        """像万兽秘境 990033 那样（测试表里没有它，用同样 1/1 的 990016）：状态还是进行中、进度够了也试领；990029 进度 1/2 不领。"""
        conn = FakeConn()
        snap = info([(990016, 1), (990029, 1), (990001, 2)], progress={990016: {"0": 1}, 990029: {"0": 1}})
        r = self.run_task(conn, snap, info([], day=0))
        self.assertEqual(r.status, "submitted")
        self.assertEqual([b for _, b in conn.sent], [{"qId": 990001}, {"qId": 990016}])

    def test_doing_but_reached_refusal_is_noted_not_fatal(self):
        conn = FakeConn({g.quest.R_COMMIT: "任务未完成"})
        r = self.run_task(conn, info([(990016, 1)], day=0, progress={990016: {"0": 1}}))
        self.assertEqual(r.status, "skipped")
        self.assertIn("进度已够但服务器未让领：", r.detail)
        self.assertEqual(len(conn.sent), 1)

    def test_timeout_is_uncertain_and_not_retried(self):
        conn = FakeConn(exc=TimeoutError("t"))
        with self.assertRaises(UncertainOutcome):
            self.run_task(conn, info([(990001, 2)]))
        self.assertEqual(len(conn.sent), 1)


class OrderTests(unittest.TestCase):
    def test_last_task_moves_to_end(self):
        calls = []

        def fake(tid, last):
            return core.TaskSpec(tid, tid, lambda ctx, t=tid: calls.append(t) or core.TaskResult(t, "submitted"), last=last)

        reg = {"a": fake("a", True), "b": fake("b", False), "c": fake("c", False)}
        session = mock.MagicMock()
        session.__enter__.return_value = session
        with mock.patch("zmxy.taskdef.load_tasks", return_value=reg), mock.patch("zmxy.session.Session", return_value=session):
            core.run_account(core.Account("x", p.ClientConfig(uid=1, username="u"), tasks=("a", "b", "c")))
        self.assertEqual(calls, ["b", "c", "a"])


if __name__ == "__main__":
    unittest.main()
