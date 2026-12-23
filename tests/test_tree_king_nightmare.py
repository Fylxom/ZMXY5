"""噩梦天树王。全部离线。"""

import unittest

from tests.support import Fake, new_session, run, Together
from zmxy.core import load_tasks, TaskContext, UncertainOutcome


class NightmareTreeKingTests(unittest.TestCase):
    def conn(self, cnt=2, drop=None, boss=700601):
        state = {"cnt": cnt}

        def handler(route, body):
            name = route.rsplit(".", 1)[1]
            if name == "getDungeonWingId":
                return {"dungeonId": boss, "cnt": state["cnt"]}
            if name == "beginDungeonWing":
                return {"drop": [{"id": 1}, None, {"id": 2, "dropIndex": 7}]} if drop is None else drop
            if name == "endDungeonWing":
                state["cnt"] -= 1
        return Fake(handler)

    def test_halt_after_begin_counts_when_server_count_dropped(self):
        """开打后领宝箱失败：服务器次数已扣就算一次（断点里不再补），没扣就不算。"""
        for charged, expected in ((True, {"n": 1}), (False, {"n": 0})):
            left = {"cnt": 2}

            def handler(route, body):
                name = route.rsplit(".", 1)[1]
                if name == "getDungeonWingId":
                    return {"dungeonId": 700601, "cnt": left["cnt"]}
                if name == "beginDungeonWing":
                    left["cnt"] -= charged
                    return {"drop": [{"id": 1}]}
                if name == "getDungeonWingReward":
                    return "背包已满"
            conn = Fake(handler)
            s = new_session(conn, {})
            s.bind(load_tasks()["tree_king_nightmare"])
            ctx = TaskContext(s, {"times": 2})
            r = load_tasks()["tree_king_nightmare"].run(ctx)
            self.assertEqual(r.status, "blocked")
            self.assertEqual(ctx.progress, expected)
            self.assertNotIn("endDungeonWing", conn.routes())

    def test_begin_rejected_stops_and_keeps_settled_result(self):
        """第二场开打被拒：转成停止，结果保留“×1”，不冲出循环。"""
        left, begins = {"cnt": 2}, []

        def handler(route, body):
            name = route.rsplit(".", 1)[1]
            if name == "getDungeonWingId":
                return {"dungeonId": 700601, "cnt": left["cnt"]}
            if name == "beginDungeonWing":
                begins.append(1)
                return "活动未开启" if len(begins) == 2 else {"drop": [{"id": 1}]}
            if name == "endDungeonWing":
                left["cnt"] -= 1
        r = run("tree_king_nightmare", Fake(handler), {}, {"times": 2})
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertIn("×1", r.detail)
        self.assertIn("开打被拒", r.detail)

    def test_runs_until_count_used_up(self):
        conn = self.conn()
        r = run("tree_king_nightmare", conn, {}, {"times": 2})
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertIn("×2", r.detail)
        self.assertEqual([b["index"] for b in conn.bodies("getDungeonWingReward")], [0, 7, 0, 7])
        self.assertEqual(conn.bodies("endDungeonWing")[0]["win"], 0)
        self.assertEqual(conn.routes().count("beginDungeonWing"), 2)

    def test_chests_are_claimed_together_and_settled_only_when_all_arrived(self):
        conn = Together(self.conn().handler)
        run("tree_king_nightmare", conn, {}, {"times": 1})
        self.assertEqual(conn.batches, [[("getDungeonWingReward", {"index": 0}), ("getDungeonWingReward", {"index": 7})]])
        inner = self.conn().handler
        conn = Together(lambda route, body: "背包已满" if body == {"index": 7} else inner(route, body))
        r = run("tree_king_nightmare", conn, {}, {"times": 1})
        self.assertEqual(r.status, "blocked")
        self.assertIn("宝箱 7（", r.detail)
        self.assertNotIn("endDungeonWing", conn.routes())

    def test_zero_unknown_or_foreign_boss(self):
        self.assertEqual(run("tree_king_nightmare", self.conn(cnt=0), {}).status, "skipped")
        conn = Fake(lambda route, body: {"dungeonId": 700601})  # 没有 cnt
        self.assertEqual(run("tree_king_nightmare", conn, {}).status, "blocked")
        conn = self.conn(boss=700101)  # 普通天树王不是噩梦妖王
        self.assertEqual(run("tree_king_nightmare", conn, {}).status, "blocked")
        self.assertNotIn("beginDungeonWing", conn.routes())

    def test_missing_or_empty_drop_does_not_settle(self):
        for drop in ({}, {"drop": []}, {"drop": [None]}):
            conn = self.conn(drop=drop)
            self.assertEqual(run("tree_king_nightmare", conn, {}).status, "blocked")
            self.assertNotIn("endDungeonWing", conn.routes())

    def test_claim_failure_does_not_settle_and_timeout_is_uncertain(self):
        base = self.conn()
        def reject(route, body):
            return "领取失败" if route.endswith("getDungeonWingReward") else base.handler(route, body)
        conn = Fake(reject)
        self.assertEqual(run("tree_king_nightmare", conn, {}).status, "blocked")
        self.assertNotIn("endDungeonWing", conn.routes())

        def boom(route, body):
            if route.endswith("endDungeonWing"):
                raise TimeoutError("t")
            return base.handler(route, body)
        with self.assertRaises(UncertainOutcome):
            run("tree_king_nightmare", Fake(boom), {})


if __name__ == "__main__":
    unittest.main()
