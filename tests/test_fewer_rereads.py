"""任务开头不多登录一次：要用的状态只有本任务会改、灵魂和空位又宽裕时，直接用登录时读的（ctx.reread_if_sent）。全部离线。"""

import unittest
from types import SimpleNamespace
from unittest import mock

from tests.support import FakeConn, day, new_session
from zmxy import dungeon, quest
from zmxy.core import Session, TaskContext, load_tasks
from zmxy.tasks import fairy_feed, monster_card, wish_pool


class RereadTests(unittest.TestCase):
    def setUp(self):
        self.fresh, self.reads = None, 0  # fresh：重读读到的新状态（None = 和登录时一样）

        def refresh(session):
            self.reads += 1
            session._sent.clear()
            if self.fresh is not None:
                session.info = self.fresh
            return session.info
        self.enterContext(mock.patch.object(Session, "refresh", refresh))

    def run_on(self, session, tid, options=None):
        spec = load_tasks()[tid]
        session.bind(spec)
        return spec.run(TaskContext(session, options or {}))

    # -- 妖王帖
    def cards(self, size=100, used=0):
        return {"vip": {"level": 0}, "bag": {"itemBagMax": size, "item": []}, **day(monsterCardLottery={"freeNum_1": used})}

    def test_cards_use_the_login_snapshot_when_the_bag_has_plenty_of_room(self):
        conn = FakeConn()
        s = new_session(conn, self.cards(), now=0)
        self.assertEqual((self.run_on(s, "monster_card").status, self.reads), ("submitted", 0))
        self.fresh = self.cards(used=1)
        self.assertEqual((self.run_on(s, "monster_card").status, self.reads), ("skipped", 1))  # 同一连接里再点一次：招过了，必须重读
        self.assertEqual(conn.routes(), [monster_card.ROUTE])

    def test_cards_reread_when_the_bag_may_be_full(self):
        s = new_session(FakeConn(), self.cards(size=monster_card.SPARE_SLOTS - 1), now=0)
        self.run_on(s, "monster_card")
        self.assertEqual(self.reads, 1)

    # -- 幻兽喂养
    FEED = {"fairy_p1": "f1"}

    def fairy(self, spirit=10 ** 9, level=5, role=100, used=0):
        return {"vip": {"level": 0}, "spirit": spirit, **day(feedDayNum_0=used),
                "p1": {"level": role, "equipments": {"fairy": {"entityId": "f1", "id": 190070001, "step": 1, "level": level}}}}

    def feeder(self, info):
        return new_session(FakeConn({fairy_feed.ROUTE: lambda b: {"fairy": {"entityId": "f1", "level": b["feedId"], "exp": 0}, "addExp": 10}}), info, now=0)

    def test_feed_uses_the_login_snapshot_then_rereads_after_feeding(self):
        s = self.feeder(self.fairy())
        self.assertEqual((self.run_on(s, "fairy_feed", self.FEED).status, self.reads), ("submitted", 0))
        sent = len(s._conn.sent)
        self.fresh = self.fairy(used=99)
        self.assertEqual((self.run_on(s, "fairy_feed", self.FEED).status, self.reads), ("skipped", 1))
        self.assertEqual(len(s._conn.sent), sent)

    def test_feed_rereads_when_spirit_is_tight_or_role_may_have_levelled(self):
        for info in (self.fairy(spirit=1000), self.fairy(level=98), self.fairy(level=100)):
            self.reads = 0
            self.run_on(self.feeder(info), "fairy_feed", self.FEED)
            self.assertEqual(self.reads, 1)

    # -- 许愿池
    POOL = {"wish_id": 7, "pos": 4, "pool": "无量池", "reward": "仙玉土", "base_reward": "", "limit": 10, "costs": [100] * 10}

    def wish(self, spirit, reward=False):
        conn = FakeConn({wish_pool.ROUTE_INFO: {"curKey": "k"},
                         wish_pool.ROUTE_WISH: {"everyWeekSetting": {"wish": {"k": {"pos": {"4": 10}}}}}})
        s = new_session(conn, {"everyWeekSetting": {"wish": {"k": {"pos": {"4": 0}}}}, "spirit": spirit}, now=0)
        with mock.patch.object(wish_pool, "options", lambda resp, i: ([self.POOL], "")), \
                mock.patch.object(wish_pool, "prior_reward_ready", lambda resp, i: reward):
            return self.run_on(s, "wish_pool"), conn

    def test_wish_uses_the_login_snapshot_even_after_claiming_last_reward(self):
        r, conn = self.wish(10 ** 6, reward=True)
        self.assertEqual((r.status, self.reads), ("submitted", 0), r.detail)
        self.assertEqual(conn.routes(), [wish_pool.ROUTE_INFO, wish_pool.ROUTE_REWARD] + [wish_pool.ROUTE_WISH] * 10)

    def test_wish_checks_the_latest_balance_when_tight(self):
        """登录时够、前面的任务花掉了一些：重读后不够，一次都不许；登录时不够、后来赚到了：照许。"""
        self.fresh = {"spirit": 999}
        r, conn = self.wish(2000)
        self.assertEqual((r.status, self.reads), ("blocked", 1))
        self.assertNotIn(wish_pool.ROUTE_WISH, conn.routes())
        self.fresh = {"spirit": 1000}
        r, _ = self.wish(0)
        self.assertEqual(r.status, "submitted", r.detail)


class LocalQuestTests(unittest.TestCase):
    """任务进度照客户端只靠推送更新：一条都不能漏记，不然任务会为看一眼进度重登，或者漏领。"""

    class Conn(FakeConn):
        """能一起发、有推送缓冲的假连接：每条请求推一条任务完成。"""

        def __init__(self):
            super().__init__({quest.R_COMMIT: lambda b: {"quest": {"id": b["qId"], "status": 3}},
                              dungeon.R_FINISH: {"everyDaySetting": {"eliteSweep": 2, "other": 9}}})
            self.pushes = []

        def request_many(self, route, bodies):
            return [self.request(route, b) for b in bodies]

        def request_mixed(self, items):
            return [self.request(route, b) for route, b in items]

        def finish(self, qid):
            self.pushes.append(SimpleNamespace(route="onQuestFinish", body=[{"id": qid, "status": 2}]))

        def pending_pushes(self):
            return list(self.pushes)

        def push_count(self):
            return len(self.pushes)

        def drop_pushes_after(self, count):
            del self.pushes[count:]

        def drain_pushes(self):
            out, self.pushes = self.pushes, []
            return out

    def setUp(self):
        self.conn = self.Conn()
        self.s = new_session(self.conn, {"quest": [{"id": q, "status": 1} for q in (1, 2, 3)],
                                         "everyDaySetting": {"eliteSweep": 0, "other": 1}}, now=0)
        self.s.bind(load_tasks()["daily_quest"])

    def status(self):
        return quest.status(self.s.info)

    def test_batches_note_pushes_and_replies(self):
        self.conn.finish(1)
        self.s.request_many(quest.R_COMMIT, [{"qId": 2}])
        self.assertEqual(self.status(), {1: 2, 2: 3, 3: 1})
        self.conn.finish(3)
        self.s.request_mixed([(dungeon.R_FINISH, {}), (quest.R_COMMIT, {"qId": 1})])
        self.assertEqual(self.status(), {1: 3, 2: 3, 3: 2})
        self.assertEqual(self.s.info["everyDaySetting"], {"eliteSweep": 2, "other": 1})  # 只并强化石，别的次数不动

    def test_requests_sent_together_count_as_one_round_trip(self):
        self.s.request(quest.R_COMMIT, {"qId": 1})
        self.s.request_many(quest.R_COMMIT, [{"qId": 2}, {"qId": 3}])
        self.s.request_mixed([(dungeon.R_FINISH, {}), (quest.R_COMMIT, {"qId": 1})])
        self.assertEqual(self.s.trips, 3)

    def test_pushes_dropped_or_routed_are_noted_first(self):
        self.s.hook("arena", lambda: self.conn.finish(1))
        self.s.pump()  # 穿插的竞技场：它的推送要丢掉，但任务进度得留下
        self.assertEqual((self.conn.pushes, self.status()[1]), ([], 2))
        self.conn.finish(2)
        self.s.drain_routed()
        self.assertEqual(self.status()[2], 2)


if __name__ == "__main__":
    unittest.main()
