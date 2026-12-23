"""万象古树。全部离线。"""

import unittest

from tests.support import all_unlocked, Fake, run
from zmxy import dungeon

setUpModule, tearDownModule = all_unlocked()  # 这里不关心关卡解锁


class WanxiangTests(unittest.TestCase):
    OPT = {"levels": [300113], "times": 3}

    def conn(self):
        def handler(route, body):
            if route == dungeon.R_CREATE:
                return {"rnd": 7, "drops": [{"monsterId": 1, "type": 3, "num": 1}, None]}
            if route == dungeon.R_TREASURE_DROP:
                return {"drop": [{"id": 1}, {"id": 2}]}
        return Fake(handler)

    def test_ground_drops_and_chest_then_settle_without_card(self):
        conn = self.conn()
        r = run("wanxiang_tree", conn, {"dungeonTreasure": {"1400600": {"remainCnt": 1}}}, self.OPT)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.routes(), ["createSinglePlayerCopy", "getDungeonTreasureReward", "getDungeonTreasureDrop",
                                         "getDungeonTreasureReward", "getDungeonTreasureReward", "finishSingleCopy"])
        self.assertEqual(conn.bodies("createSinglePlayerCopy")[0]["costGem"], 0)
        self.assertEqual([b["i"] for b in conn.bodies("getDungeonTreasureReward")], [0, 0, 1])
        self.assertNotIn("getCard", conn.routes())

    def test_chest_goes_with_settlement_when_connection_can_mix(self):
        """2026-12-22 真机验证过：宝箱和结算一起发；地面掉落仍逐个领。"""
        conn, mixed = self.conn(), []
        conn.request_mixed = lambda items: mixed.append([q.rsplit(".", 1)[1] for q, _ in items]) or [conn.request(*i) for i in items]
        r = run("wanxiang_tree", conn, {"dungeonTreasure": {"1400600": {"remainCnt": 1}}}, self.OPT)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(mixed, [["getDungeonTreasureReward", "getDungeonTreasureReward", "finishSingleCopy"]])
        self.assertEqual(conn.routes(), ["createSinglePlayerCopy", "getDungeonTreasureReward", "getDungeonTreasureDrop",
                                         "getDungeonTreasureReward", "getDungeonTreasureReward", "finishSingleCopy"])

    def test_shared_count_used_up_or_unknown(self):
        conn = self.conn()
        self.assertEqual(run("wanxiang_tree", conn, {"dungeonTreasure": {"1400600": {"remainCnt": 0}}}, self.OPT).status, "skipped")
        self.assertEqual(run("wanxiang_tree", conn, {}, self.OPT).status, "blocked")
        self.assertEqual(run("wanxiang_tree", conn, {"dungeonTreasure": {}}, {"levels": [300113], "times": 1}).status, "skipped")
        self.assertEqual(conn.sent, [])

    def test_chest_failure_does_not_settle(self):
        def handler(route, body):
            if route == dungeon.R_CREATE:
                return {"rnd": 7}
            if route == dungeon.R_TREASURE_DROP:
                return "宝箱异常"
        conn = Fake(handler)
        r = run("wanxiang_tree", conn, {"dungeonTreasure": {"1400600": {"remainCnt": 1}}}, self.OPT)
        self.assertEqual(r.status, "blocked")
        self.assertNotIn("finishSingleCopy", conn.routes())


if __name__ == "__main__":
    unittest.main()
