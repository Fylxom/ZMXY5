"""同物归库开着时，副本里要捡的背包放不下就先归库再捡。全部离线。"""

import itertools
import unittest
from unittest import mock

from tests.support import all_unlocked, new_session, Together, ts
from zmxy import bagroom, core, dungeon, login, protocol as p, state
from zmxy.core import TaskContext
from zmxy.session import Session
from zmxy.store import Store
from zmxy.taskdef import BAG_FULL_HINT
from zmxy.tasks import warehouse_sync

setUpModule, tearDownModule = all_unlocked()  # 这里不关心关卡解锁

GOODS, USES, CARDS = ([state.num(r["id"]) for r in state.table_rows("Prop") if state.num(r.get("isConsume")) == k][:60] for k in (0, 1, 2))
LEVEL = 401201  # 蝎之炼狱：1 间房，十殿共用 3 次


def bag(ids, goods=40, uses=40):
    return {"bag": {"itemBagMax": goods, "consumablesBagMax": uses, "item": {str(i): {"id": i, "count": 1} for i in ids}}}


def item(ident):
    return {"type": "item", "subType": str(ident), "count": 1}


class BagNewsTests(unittest.TestCase):
    def test_each_bag_counts_its_own_kinds(self):
        news, info = bagroom.BagNews(), bag(GOODS[:39] + USES[:40] + CARDS[:5])  # 材料剩 1 格，消耗品满了
        self.assertTrue(news.fits(info, [GOODS[0], GOODS[50], USES[3], CARDS[9]]))  # 已经有的叠在一起；卡片不占
        self.assertFalse(news.fits(info, [GOODS[50], GOODS[51]]))
        self.assertFalse(news.fits(info, [USES[50]]))
        self.assertTrue(news.fits(info, [GOODS[0]], spare=1))  # 翻牌要的那一格
        self.assertFalse(news.fits(info, [GOODS[50]], spare=1))

    def test_news_since_login(self):
        news, info = bagroom.BagNews(), bag(GOODS[:39])
        news.note({"give": [item(GOODS[0]), {"type": "coin", "subType": "exp", "count": 5}]})
        self.assertTrue(news.fits(info, [GOODS[50]]))
        news.note({"give": [item(GOODS[49])]})
        self.assertFalse(news.fits(info, [GOODS[50]]))
        news.note({"moved": [{"id": str(GOODS[0]), "count": 9, "isConsume": 0}]})
        self.assertTrue(news.fits(info, [GOODS[50]]))

    def test_unreadable_bag_is_left_to_the_server(self):
        for info in ({}, {"bag": {}}, {"bag": {"item": {}}}, {"halo": bag(GOODS[:40])}, {"bag": {**bag(GOODS[:40])["bag"], "itemBagMax": None}}):
            self.assertTrue(bagroom.BagNews().fits(info, [GOODS[50]]), info)

    def test_session_keeps_the_news_until_the_next_login(self):
        session = new_session(Together(lambda route, body: {"give": [item(GOODS[3])]}), bag([]))
        session.bind(core.load_tasks()["ten_yama"])
        session.request(dungeon.R_PICKUP, {})
        self.assertEqual(session.bag_news.held(session.info), {GOODS[3]})
        with mock.patch.object(login, "enter", lambda link: bag([])):
            session.refresh()
        self.assertEqual(session.bag_news.held(session.info), set())

    def test_nothing_to_move_is_not_asked_again_without_new_kinds(self):
        ctx = TaskContext(new_session(Together(), bag(GOODS[:40])), {}, tidy=mock.Mock(return_value=False))
        for _ in range(2):
            self.assertFalse(bagroom.make_room(ctx, [GOODS[50]]))
        self.assertEqual(ctx.tidy.call_count, 1)
        ctx.session.bag_news.note({"give": [item(GOODS[45])]})
        bagroom.make_room(ctx, [GOODS[50]])
        self.assertEqual(ctx.tidy.call_count, 2)


@mock.patch("time.sleep", lambda s: None)
class DungeonTests(unittest.TestCase):
    """十殿打 3 场：材料背包 40 格，已经占了 used 格；每场掉一种材料（new：背包里没有的）。"""

    class LoginSession(Session):
        conn = first = None

        def __enter__(self):
            self._conn, self.info = self.conn, self.first
            self._link = login.Link(self.conn, self.config, [{"index": 0}], {"time": ts(2026, 12, 23)})
            return self

        def __exit__(self, *exc):
            self._conn = self._link = None

    def go(self, used, on=True, new=True, movable=True, refuse=0, no_pickup=()):
        """refuse：前几次拾取被拒（背包满）。movable：归库移得走东西。返回 (十殿的结果, 归库的结果们, 连接)。"""
        drops, picks, floor, got = iter(GOODS[50:] if new else GOODS[1:]), itertools.count(), [], []

        def handler(route, body):
            if route == dungeon.R_CREATE:
                floor[:] = [next(drops)]
                return {"rnd": 7, "drops": [{**item(floor[0]), "monsterId": 1, "index": 0}]}
            if route == dungeon.R_PICKUP:
                if next(picks) < refuse:
                    return "道具背包空间不足"
                got.append(floor[0])
                return {"give": [item(floor[0])]}
            if route == warehouse_sync.ROUTE:
                moved, got[:] = [{"id": str(i), "count": 1} for i in (got or GOODS[:1])], []
                return {"moved": moved if movable else []}
        conn = Together(handler)

        class S(self.LoginSession):
            pass
        S.conn, S.first = conn, {"dungeon": {}, **bag(GOODS[:used])}
        acc = core.Account("a", p.ClientConfig(uid=1, username="u"), ("ten_yama",), options={"ten_yama": {"levels": [LEVEL], "times": 3}},
                           tidy_full=on, no_pickup=frozenset(no_pickup))
        with mock.patch("zmxy.session.Session", S):
            out = core.run_account(acc)
        return next(r for r in out if r.task == "ten_yama"), [r for r in out if r.task == warehouse_sync.ID], conn

    def order(self, conn):
        short = {"createSinglePlayerCopy": "开", "syncDropInfo": "捡", "finishSingleCopy": "结", "syncBagAndWarehouse": "归"}
        return "".join(short[name] for name in conn.routes())

    def test_drops_that_fit_are_just_picked(self):
        for kw in ({"used": 37}, {"used": 40, "new": False}, {"used": 40, "no_pickup": ["other"]}):  # 有空位；满了但掉的都是已有的；设置了不捡
            with self.subTest(kw):
                r, tidied, conn = self.go(**kw)
                self.assertEqual((r.status, tidied), ("submitted", []), r.detail)
                self.assertNotIn("归", self.order(conn))

    def test_drops_that_do_not_fit_are_tidied_for_before_picking(self):
        """满了：每场开了房、捡之前先归库，什么都不丢，下一场照常提前开。"""
        r, tidied, conn = self.go(40)
        self.assertEqual((r.status, self.order(conn)), ("submitted", "开归捡结开归捡结开归捡结"), r.detail)
        self.assertNotIn("没捡全", r.detail)
        self.assertEqual([t.status for t in tidied], ["submitted"])  # 几次合成一行
        self.assertIn("打副本时背包放不下了，归库 3 种道具", tidied[0].detail)

    def test_full_bag_the_count_missed_is_tidied_and_the_rest_is_fought(self):
        """算着放得下、服务器却说满了：归库，接着打已经开好的下一场，不暂停。"""
        r, tidied, conn = self.go(10, refuse=1)
        self.assertEqual((r.status, self.order(conn)), ("submitted", "开捡结开归捡结开捡结"), r.detail)
        self.assertIn("1 场背包满了没捡全，归库后接着打的", r.detail)
        self.assertEqual(len(tidied), 1)

    def test_full_bag_pauses_when_tidying_frees_nothing_or_is_off(self):
        for kw in ({"movable": False}, {"on": False}):
            with self.subTest(kw):
                r, tidied, conn = self.go(40, refuse=1, **kw)
                self.assertEqual((r.status, tidied), ("paused", []), r.detail)
                self.assertIn(BAG_FULL_HINT, r.detail)
                self.assertEqual("归" in self.order(conn), "movable" in kw)

    def test_refused_tidying_does_not_stop_the_dungeon(self):
        with mock.patch.object(warehouse_sync, "sync", side_effect=p.AllianceError("现在不能归库")):
            r, tidied, conn = self.go(40)
        self.assertEqual((r.status, self.order(conn), tidied), ("submitted", "开捡结开捡结开捡结", []), r.detail)

    def test_chest_makes_room_for_the_card_too(self):
        """噩梦：领宝箱之前就把翻牌要的那一格也算上。"""
        def handler(route, body):
            return {"drop": [item(GOODS[0])]} if route == dungeon.R_TREASURE_DROP else None
        for used, asked in ((39, 0), (40, 1)):
            with self.subTest(used=used):
                session = new_session(Together(handler), bag(GOODS[:used]))
                session.bind(core.load_tasks()["dungeon_nightmare"])
                tidy = mock.Mock(return_value=True)
                dungeon.play(TaskContext(session, {}, tidy=tidy), dungeon.level(40170), dungeon.Gains())
                self.assertEqual(tidy.call_count, asked)


class SettingTests(unittest.TestCase):
    def test_switch_alone_turns_it_on(self):
        """跟着同物归库的开关走；单独执行一个任务、定时只清掉 tidy，这个不清。"""
        store = Store.__new__(Store)
        for on in (True, False):
            with mock.patch.object(Store, "save_view", lambda self, acc, slot, on=on: {"tidy": {"on": on, "every": 0}}), \
                    mock.patch.object(Store, "login_account", lambda self, *a: core.Account("a", p.ClientConfig(uid=1, username="u"))), \
                    mock.patch.object(Store, "_with_dog_pool", lambda self, options: options), \
                    mock.patch.object(Store, "account_profile", lambda self, user: {}):
                self.assertEqual(store.to_account({}).tidy_full, on)


if __name__ == "__main__":
    unittest.main()
