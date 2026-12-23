"""上古蛮荒。全部离线。"""

import unittest

from tests.support import all_unlocked, Fake, run
from zmxy import dungeon

setUpModule, tearDownModule = all_unlocked()  # 这里不关心关卡解锁


class AncientTests(unittest.TestCase):
    OPT = {"levels": [1400101], "times": 2}
    INFO = {"dungeonTreasure": {"1400100": {"remainCnt": 1}}}

    def conn(self, drop=None):
        def handler(route, body):
            if route == dungeon.R_CREATE:
                return {"rnd": 7, "drops": [{"monsterId": 1, "type": 3}]}  # 地面掉落不管
            if route == dungeon.R_TREASURE_DROP:
                return {"drop": [{"id": 1}]} if drop is None else drop
        return Fake(handler)

    def test_flow_and_shared_count(self):
        conn = self.conn()
        r = run("ancient_wilderness", conn, self.INFO, self.OPT)
        self.assertEqual(r.status, "submitted", r.detail)  # 次数 1，只打一次
        self.assertEqual(conn.routes(), ["createSinglePlayerCopy", "getDungeonTreasureDrop",
                                         "getDungeonTreasureReward", "finishSingleCopy"])
        self.assertEqual(conn.bodies("createSinglePlayerCopy")[0]["mid"], 1400101)  # 多人版
        self.assertNotIn("costGem", conn.bodies("createSinglePlayerCopy")[0])
        self.assertNotIn("getCard", conn.routes())

    def test_chest_goes_with_settlement_when_connection_can_mix(self):
        """2026-12-23 真机验证过：开房和看宝箱一起发，宝箱和结算一起发；没有 drop 数组时不领也不结算。"""
        for drop, sent in ((None, [["getDungeonTreasureReward", "finishSingleCopy"]]), ({}, [])):
            conn, mixed = self.conn(drop), []
            conn.request_mixed = lambda items, c=conn, m=mixed: m.append([q.rsplit(".", 1)[1] for q, _ in items]) or [c.request(*i) for i in items]
            r = run("ancient_wilderness", conn, self.INFO, self.OPT)
            self.assertEqual((r.status, mixed), ("submitted" if sent else "blocked", [["createSinglePlayerCopy", "getDungeonTreasureDrop"], *sent]), r.detail)
            self.assertEqual(conn.routes().count("finishSingleCopy"), len(sent))

    def test_unknown_count_blocks_and_used_up_skips(self):
        conn = self.conn()
        self.assertEqual(run("ancient_wilderness", conn, {}, self.OPT).status, "blocked")
        self.assertEqual(run("ancient_wilderness", conn, {"dungeonTreasure": {"1400100": {"remainCnt": 0}}}, self.OPT).status, "skipped")
        self.assertEqual(conn.sent, [])

    def test_bad_level_and_missing_chest_array(self):
        conn = self.conn()
        self.assertEqual(run("ancient_wilderness", conn, self.INFO, {"levels": [490], "times": 1}).status, "blocked")
        self.assertEqual(run("ancient_wilderness", conn, self.INFO, {"levels": [1410101], "times": 1}).status, "blocked")  # 不提供单人版
        self.assertEqual(conn.sent, [])
        conn = self.conn(drop={})  # 宝箱响应没有 drop 数组：不结算
        self.assertEqual(run("ancient_wilderness", conn, self.INFO, self.OPT).status, "blocked")
        self.assertNotIn("finishSingleCopy", conn.routes())


if __name__ == "__main__":
    unittest.main()
