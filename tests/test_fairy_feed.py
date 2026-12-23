"""幻兽喂养。全部离线。"""

import unittest
from unittest import mock

from tests.support import day, FakeConn, run_daily as run
from zmxy import data
from zmxy.core import load_tasks, Session


@mock.patch.object(Session, "refresh", lambda s: s.info)  # 选了幻兽才重新进角：读回来和登录时一样
class FairyFeedTests(unittest.TestCase):
    OPT = {"fairy_p1": "f1"}

    def info(self, used=0, level=5, spirit=10 ** 6, role=10):
        return {"vip": {"level": 0}, "spirit": spirit, **day(feedDayNum_0=used),
                "p1": {"level": role, "equipments": {"fairy": {"entityId": "f1", "id": 190070001, "step": 1, "level": level}}}}

    def test_feeds_selected_fairy_until_free_count_used(self):
        def up(body):
            return {"fairy": {"entityId": "f1", "level": body["feedId"] + 1, "exp": 0}}

        conn = FakeConn({"scene.fairyHandler.upgrade": up})
        r = run("fairy_feed", conn, self.info(), self.OPT, now=0)
        self.assertEqual(r.status, "submitted")
        self.assertTrue(1 <= len(conn.sent) <= 10 + 3)
        self.assertEqual(conn.sent[1][1]["feedId"], 6)  # 按响应里的新等级继续
        self.assertEqual(conn.sent[0][1], {"entityId": "f1", "feedId": 5, "index": 0})

    def feed(self, exp, level=94, crit=(), reject=None, broken=None, spirit=10 ** 9, add=10):
        """照真机规则应答的服务器，收一起发的请求；一起发的中途升了级就直接判失败。返回 (结果, 每次一起发几条)。"""
        test, state, sizes = self, {"exp": exp, "level": level, "n": 0}, []
        need = data.row("FairyExp", level)["fairyExp"]

        class Conn(FakeConn):
            def request_many(self, route, bodies):
                sizes.append(len(bodies))
                return [self.request(route, b) for b in bodies]

        def up(body):
            test.assertEqual(body["feedId"], state["level"], "升级后还在用旧等级喂")
            state["n"] += 1
            if state["n"] == reject:
                return "喂养失败了"
            got = 100 if state["n"] in crit else add
            state["exp"] += got
            if state["exp"] >= need and state["level"] == level:
                state["exp"], state["level"] = state["exp"] - need, level + 1
            return {"addExp": got, "fairy": {"entityId": "别的" if state["n"] == broken else "f1", "level": state["level"], "exp": state["exp"]}}

        conn = Conn({"scene.fairyHandler.upgrade": up})
        return run("fairy_feed", conn, self.info(level=level, spirit=spirit, role=164), self.OPT, now=0), sizes

    def test_feeds_together_when_no_level_up_is_possible(self):
        r, sizes = self.feed(0)
        self.assertEqual((r.status, sum(sizes), sizes[0]), ("submitted", 10, 1), r.detail)  # 第一次单独喂，看回执里的经验
        self.assertEqual(sizes, [1, 9])
        self.assertIn("喂到 94 级（10 次）", r.detail)

    def test_never_feeds_across_a_level_even_if_every_feed_crits(self):
        need = data.row("FairyExp", 94)["fairyExp"]
        for gap in (15, 95, 110, 215, 450, 900):
            for crit in ((), range(1, 11)):
                r, sizes = self.feed(need - gap, crit=crit)
                self.assertEqual((r.status, sum(sizes)), ("submitted", 10), r.detail)

    def test_feeds_one_by_one_when_gain_is_not_what_the_table_says(self):
        self.assertEqual(self.feed(0, add=101)[1], [1] * 10)

    def test_batch_stays_within_spirit(self):
        cost = data.row("FairyFeed", 94)["consume_count"]
        r, sizes = self.feed(0, spirit=cost * 4 + 1)
        self.assertEqual(sizes, [1, 3])
        self.assertIn("灵魂不足", r.detail)

    def test_rejected_or_unconfirmed_feed_in_a_batch_stops_and_counts_the_rest(self):
        for kw, text in (({"reject": 4}, "喂养失败"), ({"broken": 4}, "结果未确认")):
            r, sizes = self.feed(0, **kw)
            self.assertEqual((r.status, sizes), ("blocked", [1, 9]))
            self.assertIn(text, r.detail)
            self.assertIn("（9 次）", r.detail)

    def test_no_selection_reads_list_and_sends_nothing(self):
        conn = FakeConn()
        r = run("fairy_feed", conn, self.info())
        self.assertEqual((r.status, conn.sent), ("skipped", []))
        self.assertEqual([f["entityId"] for f in r.profile["fairy_feed_owned"]], ["f1"])
        self.assertEqual(r.profile["fairy_feed_owned"][0]["index"], 0)

    def test_selected_fairy_must_still_exist(self):
        conn = FakeConn()
        r = run("fairy_feed", conn, self.info(), {"fairy_p1": "gone"})
        self.assertEqual((r.status, conn.sent), ("blocked", []))

    def test_no_spirit_balance_blocks(self):
        info = self.info()
        del info["spirit"]
        conn = FakeConn()
        self.assertEqual(run("fairy_feed", conn, info, self.OPT).status, "blocked")
        self.assertEqual(conn.sent, [])

    def test_at_role_level_not_fed(self):
        conn = FakeConn()
        run("fairy_feed", conn, self.info(level=10, role=10), self.OPT)
        self.assertEqual(conn.sent, [])

    def test_missing_daily_object_blocks(self):
        info = self.info()
        del info["everyDaySetting"]
        conn = FakeConn()
        self.assertEqual(run("fairy_feed", conn, info, self.OPT).status, "blocked")
        self.assertEqual(conn.sent, [])

    def test_dialog_items_come_from_saved_profile(self):
        pk = load_tasks()["fairy_feed"].choices.picks
        acc = {"profile": {"fairy_feed_owned": [{"entityId": "a", "name": "x", "step": 2, "level": 9, "index": 0},
                                                 {"entityId": "b", "name": "y", "step": 1, "level": 3, "index": 1}]}}
        self.assertEqual([v for v, _ in pk[0].items(acc)], ["a"])
        self.assertEqual([v for v, _ in pk[1].items(acc)], ["b"])
        self.assertEqual(pk[0].items({}), [])


if __name__ == "__main__":
    unittest.main()
