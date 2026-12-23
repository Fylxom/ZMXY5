"""黑市。全部离线。"""

import unittest

from tests.support import day, FakeConn, run_daily as run
from zmxy.core import load_tasks


class BlackMarketTests(unittest.TestCase):
    def shelf(self, item="201001", sold=0):  # 201001：灵魂标价（见 BlackMarket 表）；值是已售数量，非 0 客户端就不给买
        return {"blackMarket": {"data": {item: sold}}}

    def test_buys_first_spirit_item_and_refreshes_free_times(self):
        conn = FakeConn({
            "scene.shopHandler.getBlackMarket": self.shelf(),
            "scene.shopHandler.buyBlackMarket": {"spirit": 60000},
            "scene.shopHandler.freeForceRefreshBlackMarket": self.shelf(),
        })
        r = run("black_market", conn, {"vip": {"level": 6}, "spirit": 100000, **day(freeblackMarketNum=0)})
        self.assertEqual(r.status, "submitted")
        self.assertEqual(conn.bodies("scene.shopHandler.buyBlackMarket")[0], {"shopId": 201001})
        self.assertEqual(len(conn.bodies("scene.shopHandler.freeForceRefreshBlackMarket")), 2)  # VIP6 免费 2 次

    def test_sold_item_is_not_bought(self):
        conn = FakeConn({"scene.shopHandler.getBlackMarket": self.shelf(sold=1)})
        r = run("black_market", conn, {"vip": {"level": 0}, "spirit": 10 ** 9, **day()})
        self.assertNotIn("scene.shopHandler.buyBlackMarket", conn.routes())
        self.assertIn("已售出", r.detail)

    def test_ticket_priced_item_is_never_bought(self):
        conn = FakeConn({"scene.shopHandler.getBlackMarket": self.shelf("203008")})
        r = run("black_market", conn, {"vip": {"level": 0}, "spirit": 10 ** 9, **day()})
        self.assertNotIn("scene.shopHandler.buyBlackMarket", conn.routes())
        self.assertNotEqual(r.status, "submitted")

    def test_paid_refresh_route_is_unreachable(self):
        _, ctx_task = None, load_tasks()["black_market"]
        self.assertNotIn("scene.shopHandler.forceRefreshBlackMarket", ctx_task.reads | ctx_task.writes)


if __name__ == "__main__":
    unittest.main()
