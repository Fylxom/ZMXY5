"""幻兽试炼。全部离线。"""

import unittest

from tests.support import day, FakeConn, run_daily as run
from zmxy.core import load_tasks


class FairyTrialTests(unittest.TestCase):
    def test_claims_due_slot(self):
        slots = {"0": {"fairy": ["a", "b"], "expiredTime": 10, "id": 1}, "1": {"fairy": [], "expiredTime": 0, "id": 2}, "2": {"fairy": [], "expiredTime": 0, "id": 3}}
        emptied = {"fairyCollectData": {"0": {"fairy": [], "expiredTime": 0, "id": 1}, "1": slots["1"], "2": slots["2"]}}
        conn = FakeConn({"scene.fairyHandler.getCollectReward": emptied})
        r = run("fairy_trial", conn, {"fairyCollectData": slots, **day()})
        self.assertIn("scene.fairyHandler.getCollectReward", conn.routes())
        self.assertEqual(conn.bodies("scene.fairyHandler.getCollectReward"), [{"pos": 0}])
        self.assertIn(r.status, ("submitted", "blocked", "skipped"))

    def test_unconfirmed_claim_stops(self):
        slots = {"0": {"fairy": ["a", "b"], "expiredTime": 10, "id": 1}}
        conn = FakeConn({"scene.fairyHandler.getCollectReward": {}})
        r = run("fairy_trial", conn, {"fairyCollectData": slots, **day()})
        self.assertEqual(r.status, "blocked")
        self.assertEqual(conn.routes(), ["scene.fairyHandler.getCollectReward"])

    def test_missing_data_blocks(self):
        conn = FakeConn()
        self.assertEqual(run("fairy_trial", conn, {}).status, "blocked")
        self.assertEqual(conn.sent, [])

    def test_refresh_only_free_type(self):
        spec = load_tasks()["fairy_trial"]
        slots = {str(i): {"fairy": [], "expiredTime": 0, "id": 999999} for i in range(3)}  # 表里没有的任务 → 无法派遣
        conn = FakeConn({"scene.fairyHandler.refreshCollectTask": {"fairyCollectData": slots}})
        run("fairy_trial", conn, {"fairyCollectData": slots, **day()})
        for body in conn.bodies("scene.fairyHandler.refreshCollectTask"):
            self.assertEqual(body, {"type": 0})
        self.assertLessEqual(len(conn.bodies("scene.fairyHandler.refreshCollectTask")), 2)  # 每日免费刷新 2 次
        self.assertIn("scene.fairyHandler.refreshCollectTask", spec.spends)

    def test_refreshes_when_sends_used_up_and_nothing_fits(self):
        slots = {str(i): {"fairy": [], "expiredTime": 0, "id": 999999} for i in range(3)}
        conn = FakeConn({"scene.fairyHandler.refreshCollectTask": {"fairyCollectData": slots}})
        r = run("fairy_trial", conn, {"fairyCollectData": slots, **day(fairySendDayNum=99)})
        self.assertEqual(conn.routes(), ["scene.fairyHandler.refreshCollectTask"] * 2)
        self.assertIn("今天的免费派遣用完了", r.detail)

    def test_no_refresh_when_sends_and_refreshes_used_up(self):
        slots = {str(i): {"fairy": [], "expiredTime": 0, "id": 999999} for i in range(3)}
        conn = FakeConn()
        run("fairy_trial", conn, {"fairyCollectData": slots, **day(fairySendDayNum=99, fairyRefreshDayNum=99)})
        self.assertEqual(conn.sent, [])


if __name__ == "__main__":
    unittest.main()
