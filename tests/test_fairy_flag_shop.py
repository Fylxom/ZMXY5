"""妖幡卷商店。全部离线。"""

import threading
import unittest
from unittest import mock

from tests.support import all_unlocked, Fake, run
from zmxy import state
from zmxy.core import load_tasks, Session, TaskContext, UncertainOutcome

setUpModule, tearDownModule = all_unlocked()  # 这里不关心关卡解锁

# 周限妖幡卷：2026-11 表里的 9 行（价格同原日限），只放代码会看的字段
WEEKLY_SCROLLS = {i: {"id": i, "name": f"{name}(周限)", "consume_type": "coin", "consume_subType": "fairyMoney",
                      "consume_count": str(price), "dayPurchaseMaxNum": -1, "weekPurchaseMaxNum": 35, "purchaseMaxNum": -1,
                      "underTime": "-1", "shelfTime": "-1"}
                  for i, name, price in zip(range(8022, 8031),
                                            ("瑶池妖幡卷一", "瑶池妖幡卷二", "瑶池妖幡卷三", "瑶池妖幡卷四", "神雷妖幡卷一",
                                             "神雷妖幡卷二", "神雷妖幡卷三", "神雷妖幡卷四", "北极妖幡卷一"),
                                            (40, 60, 90, 135, 200, 300, 450, 675, 1000))}


_shop_row = state.row


@mock.patch("time.sleep", lambda s: None)
@mock.patch.object(Session, "refresh", lambda s: s.info)  # 购买前重新进角：读回来和登录时一样
@mock.patch.object(state, "row", lambda table, key: WEEKLY_SCROLLS.get(state.num(key)) if table == "Shop" and state.num(key) in WEEKLY_SCROLLS else _shop_row(table, key))
class FairyFlagShopTests(unittest.TestCase):
    def info(self, money=1000000, **buy):
        return {"fairyMoney": money, "everyDaySetting": {},
                "everyWeekSetting": {"shopBuyCount": {str(k): {"buyCount": v} for k, v in buy.items()}}}

    def test_catalog_is_the_nine_weekly_scrolls(self):
        from zmxy.tasks import fairy_flag_shop as ff
        self.assertEqual([i for i, _ in ff.catalog()], list(range(8022, 8031)))
        self.assertEqual(ff.catalog()[0][1], "瑶池妖幡卷一")
        self.assertEqual(load_tasks()[ff.ID].group, "周常")

    def test_buys_remaining_up_to_weekly_limit(self):
        conn = Fake()
        r = run("fairy_flag_shop", conn, self.info(**{"8022": 30}), {"shop_ids": [8023, 8022]})
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.bodies("buy"), [{"shopId": 8022, "count": 5, "password": ""}, {"shopId": 8023, "count": 35, "password": ""}])

    def test_reads_again_only_when_something_is_left_to_buy(self):
        reads = []
        for have, want in ((35, 0), (30, 1)):
            reads.clear()
            with self.subTest(have=have), mock.patch.object(Session, "refresh", lambda s: reads.append(1) or s.info):
                r = run("fairy_flag_shop", Fake(), self.info(**{"8022": have}), {"shop_ids": [8022]})
                self.assertEqual((r.status, len(reads)), ("submitted" if want else "skipped", want), r.detail)

    def test_old_daily_selection_asks_to_reselect(self):
        conn = Fake()
        r = run("fairy_flag_shop", conn, self.info(), {"shop_ids": [0, 8001]})
        self.assertEqual(r.status, "blocked")
        self.assertIn("重新选择", r.detail)
        self.assertEqual(conn.sent, [])

    def test_blocks_when_unaffordable_unknown_or_unreviewed(self):
        conn = Fake()
        self.assertEqual(run("fairy_flag_shop", conn, self.info(money=10), {"shop_ids": [8022]}).status, "blocked")
        self.assertEqual(run("fairy_flag_shop", conn, {"fairyMoney": 999, "everyDaySetting": {}}, {"shop_ids": [8022]}).status, "blocked")  # 无 everyWeekSetting
        self.assertEqual(run("fairy_flag_shop", conn, {"everyWeekSetting": {}}, {"shop_ids": [8022]}).status, "blocked")  # 无余额
        self.assertEqual(run("fairy_flag_shop", conn, self.info(), {"shop_ids": [101]}).status, "blocked")
        self.assertEqual(run("fairy_flag_shop", conn, self.info(), {}).status, "skipped")
        self.assertEqual(run("fairy_flag_shop", conn, self.info(**{"8022": 35}), {"shop_ids": [8022]}).status, "skipped")
        self.assertEqual(conn.sent, [])

    def test_delisted_weekly_item_is_not_bought(self):
        from zmxy.tasks import fairy_flag_shop as ff
        self.assertIsNotNone(ff.good(8022))
        row = dict(WEEKLY_SCROLLS[8022], underTime="2026/12/1-23:59:59")
        with mock.patch.object(ff.state, "row", lambda table, key: row):
            self.assertIsNone(ff.good(8022))

    def test_cooldown_retries_other_errors_do_not(self):
        calls = []

        def cd(route, body):
            calls.append(1)
            return "购买CD中，请稍后再试" if len(calls) < 3 else None
        self.assertEqual(run("fairy_flag_shop", Fake(cd), self.info(), {"shop_ids": [8022]}).status, "submitted")
        self.assertEqual(len(calls), 3)
        conn = Fake(lambda r, b: "商品不存在")
        self.assertEqual(run("fairy_flag_shop", conn, self.info(), {"shop_ids": [8022]}).status, "blocked")
        self.assertEqual(len(conn.sent), 1)

    def test_timeout_is_uncertain(self):
        def boom(route, body):
            raise TimeoutError("t")
        with self.assertRaises(UncertainOutcome):
            run("fairy_flag_shop", Fake(boom), self.info(), {"shop_ids": [8022]})

    def waits(self, handler, stop=None):
        """买两件，返回 (结果, 连接, 等了哪些秒)。"""
        conn, waits = Fake(handler), []
        with mock.patch.object(TaskContext, "sleep", lambda ctx, s, background=True: waits.append(s) or not ctx.stopped):
            try:
                r = run("fairy_flag_shop", conn, self.info(), {"shop_ids": [8022, 8023]}, stop=stop)
            except UncertainOutcome as exc:
                r = exc
        return r, conn, [w for w in waits if w]

    def test_no_wait_between_items_only_after_cooldown(self):
        from zmxy.tasks import fairy_flag_shop as ff
        r, conn, waits = self.waits(None)
        self.assertEqual((r.status, len(conn.sent), waits), ("submitted", 2, []))
        replies = iter([None, "购买CD中，请稍后再试", None])
        r, conn, waits = self.waits(lambda route, body: next(replies))
        self.assertEqual((r.status, [b["shopId"] for b in conn.bodies("buy")], waits), ("submitted", [8022, 8023, 8023], [ff.GAP]))
        r, conn, waits = self.waits(lambda route, body: "购买CD中，请稍后再试")
        self.assertEqual((r.status, len(conn.sent), waits), ("blocked", ff.COOLDOWN_RETRIES + 1, [ff.GAP] * ff.COOLDOWN_RETRIES))

    def test_unknown_outcome_sends_once_and_stop_ends_the_wait(self):
        def boom(route, body):
            raise TimeoutError("购买CD中，请稍后再试")
        r, conn, waits = self.waits(boom)
        self.assertEqual((type(r), len(conn.sent), waits), (UncertainOutcome, 1, []))
        stop = threading.Event()
        r, conn, waits = self.waits(lambda route, body: stop.set() or "购买CD中，请稍后再试", stop)
        self.assertEqual((r.status, len(conn.sent)), ("skipped", 1))


if __name__ == "__main__":
    unittest.main()
