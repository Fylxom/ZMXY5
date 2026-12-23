"""许愿池。全部离线。"""

import unittest
from unittest import mock

from tests.support import FakeConn, run_daily as run
from zmxy.core import Session


class WishPoolTests(unittest.TestCase):
    def test_not_enough_spirit_sends_no_wish(self):
        conn = FakeConn({"scene.activityHandler.getWishPoolInfo": {"curKey": "k", "cur": []}})
        r = run("wish_pool", conn, {"everyWeekSetting": {"wish": {"k": {"pos": {}}}}, "spirit": 0})
        self.assertEqual(r.status, "blocked")
        self.assertNotIn("scene.activityHandler.wish", conn.routes())

    def test_missing_cur_key_blocks(self):
        conn = FakeConn()
        self.assertEqual(run("wish_pool", conn, {}).status, "blocked")
        self.assertEqual(conn.routes(), ["scene.activityHandler.getWishPoolInfo"])

    def wish(self, reject=None, final=10):
        """一个池已许 2 次、还能许 8 次，一起许；回执照真机：次数直接跳到这一批的最后。返回 (结果, 连接, 每批几条)。"""
        from zmxy.tasks import wish_pool as w
        sizes, calls = [], []

        def reply(body):
            calls.append(body)
            return "许愿失败" if len(calls) == reject else {"everyWeekSetting": {"wish": {"k": {"pos": {"4": final}}}}}
        conn = FakeConn({w.ROUTE_INFO: {"curKey": "k"}, w.ROUTE_WISH: reply})
        conn.request_many = lambda route, bodies: sizes.append(len(bodies)) or [conn.request(route, b) for b in bodies]
        pool = {"wish_id": 7, "pos": 4, "pool": "无量池", "reward": "仙玉土", "base_reward": "", "limit": 10, "costs": [2 ** i for i in range(10)]}
        info = {"everyWeekSetting": {"wish": {"k": {"pos": {"4": 2}}}}, "spirit": 10 ** 6}
        with mock.patch.object(Session, "refresh", lambda s: s.info), mock.patch.object(w, "options", lambda resp, i: ([pool], "")):
            return run("wish_pool", conn, info), conn, sizes

    def test_pool_is_wished_in_one_batch_and_only_final_count_is_checked(self):
        r, conn, sizes = self.wish()
        self.assertEqual((r.status, sizes), ("submitted", [8]), r.detail)
        self.assertEqual(conn.bodies("scene.activityHandler.wish"), [{"wishId": 7}] * 8)
        self.assertIn("许愿 8 次，花灵魂 1,020", r.detail)

    def test_wish_rejected_or_count_mismatch_blocks_without_resending(self):
        r, conn, sizes = self.wish(reject=8)
        self.assertEqual((r.status, sizes), ("blocked", [8]))
        self.assertIn("许愿 7 次，灵魂 508", r.detail)
        r, conn, sizes = self.wish(final=9)
        self.assertEqual((r.status, sizes), ("blocked", [8]))
        self.assertIn("没有确认从 2 变为 10", r.detail)

    def test_priority_order(self):
        from zmxy.tasks import wish_pool as w

        a = {"pos": 3, "reward": "紫金葫芦", "base_reward": ""}
        b = {"pos": 3, "reward": "未知奖励", "base_reward": ""}
        self.assertLess(w.priority(a), w.priority(b))


if __name__ == "__main__":
    unittest.main()
