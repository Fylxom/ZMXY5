"""神秘商店。全部离线。"""

import threading
import unittest

from tests.support import FakeConn, new_session, run_daily as run
from zmxy.core import load_tasks, TaskContext


class MysteryShopTests(unittest.TestCase):
    def test_missing_or_invalid_spirit_blocks_purchase(self):
        shelf = {"mysteryShop": {"stall": {"5": 105001}, "count": 4}}
        for value in (None, "broken", -1):
            with self.subTest(spirit=value):
                conn = FakeConn({"scene.shopHandler.getMysteryShop": shelf})
                result = run("mystery_shop", conn, {"vip": {"level": 0}, "spirit": value})
                self.assertEqual(result.status, "blocked")
                self.assertNotIn("scene.shopHandler.buyMysteryShop", conn.routes())

    def test_buys_highest_stage_until_quota(self):
        shelf = {"mysteryShop": {"stall": {"1": 101001, "5": 105001}, "count": 4}}
        conn = FakeConn({
            "scene.shopHandler.getMysteryShop": shelf,
            "scene.shopHandler.buyMysteryShop": {"spirit": 1, "mysteryShop": {"stall": {"1": 101001, "5": 105001}, "count": 5}},
        })
        r = run("mystery_shop", conn, {"vip": {"level": 0}, "spirit": 10 ** 7})  # VIP0 共 5 次，已用 4
        self.assertEqual(r.status, "submitted")
        self.assertEqual(conn.bodies("scene.shopHandler.buyMysteryShop"), [{"stallNum": 5}])

    def test_next_buy_uses_shelf_in_buy_reply(self):
        """购买回执带着新货架和次数就直接接着买；回执没带、次数对不上才重读，重读也读不到次数就停。"""
        get, buy = "scene.shopHandler.getMysteryShop", "scene.shopHandler.buyMysteryShop"

        def shop(count, stall):
            return {"mysteryShop": {"stall": stall, "count": count}}

        full = {"1": 101001, "5": 105001}
        for name, reply, shelves, status, reads, stages in (
                ("回执齐全", shop(4, {"1": 101001}), [shop(3, full)], "submitted", 1, [5, 1]),
                ("没带货架", {}, [shop(3, full), shop(4, {"1": 101001})], "submitted", 2, [5, 1]),
                ("次数没变", shop(3, full), [shop(3, full), shop(4, {"1": 101001})], "submitted", 2, [5, 1]),
                ("重读没有次数", {}, [shop(3, full), {}], "blocked", 2, [5])):
            with self.subTest(name):
                left, replies = list(shelves), [reply, shop(5, full)]
                conn = FakeConn({get: lambda body: left.pop(0), buy: lambda body: {"spirit": 10 ** 7, **replies.pop(0)}})
                r = run("mystery_shop", conn, {"vip": {"level": 0}, "spirit": 10 ** 7})  # VIP0 共 5 次，已用 3
                self.assertEqual((r.status, len(conn.bodies(get))), (status, reads), r.detail)
                self.assertEqual([b["stallNum"] for b in conn.bodies(buy)], stages)

    def test_stop_after_partial_buys_is_blocked_and_says_what_was_done(self):
        """中途停止（CLAUDE.md 规则 3）：买了一部分 = 受阻并写明买了几次；一次没买 = 跳过。"""
        shelf = {"mysteryShop": {"stall": {"5": 105001}, "count": 3}}
        stop = threading.Event()

        def buy(body):
            stop.set()  # 第一次买完用户点了停止
            return {"spirit": 10 ** 7, "mysteryShop": {"stall": {"5": 105001}, "count": 4}}

        conn = FakeConn({"scene.shopHandler.getMysteryShop": shelf, "scene.shopHandler.buyMysteryShop": buy})
        s = new_session(conn, {"vip": {"level": 0}, "spirit": 10 ** 7}, now=1_000_000, records=[])
        s.bind(load_tasks()["mystery_shop"])
        r = load_tasks()["mystery_shop"].run(TaskContext(s, {}, stop=stop))
        self.assertEqual((r.status, len(conn.bodies("scene.shopHandler.buyMysteryShop"))), ("blocked", 1))
        self.assertIn("买了 1 次", r.detail)
        self.assertIn("用户停止", r.detail)

    def test_kicked_mid_buy_resumes_by_server_count(self):
        """被顶号（recheck）：继续时按服务器的 count 重算——被打断那一笔算了就少买一次，没算就补上，不会多买。"""
        self.assertTrue(load_tasks()["mystery_shop"].recheck)
        for count, buys in ((4, 1), (5, 0)):  # VIP0 共 5 次
            conn = FakeConn({"scene.shopHandler.getMysteryShop": {"mysteryShop": {"stall": {"5": 105001}, "count": count}},
                             "scene.shopHandler.buyMysteryShop": {"spirit": 10 ** 7, "mysteryShop": {"stall": {"5": 105001}, "count": 5}}})
            run("mystery_shop", conn, {"vip": {"level": 0}, "spirit": 10 ** 7})
            self.assertEqual(len(conn.bodies("scene.shopHandler.buyMysteryShop")), buys)

    def test_unknown_count_blocks(self):
        conn = FakeConn({"scene.shopHandler.getMysteryShop": {"mysteryShop": {"stall": {"5": 105001}}}})
        self.assertEqual(run("mystery_shop", conn, {"vip": {"level": 0}, "spirit": 10 ** 7}).status, "blocked")
        self.assertNotIn("scene.shopHandler.buyMysteryShop", conn.routes())


if __name__ == "__main__":
    unittest.main()
