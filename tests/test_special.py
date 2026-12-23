"""组队副本一组（九宫玄塔、十殿阎罗、神兽森林、天树王）。全部离线。"""

import threading
import unittest
from unittest import mock

from tests.support import all_unlocked, Fake, new_session, run, Together
from zmxy import daycut, dungeon, login, quota, state
from zmxy.core import TaskContext, UncertainOutcome
from zmxy.tasks import special

setUpModule, tearDownModule = all_unlocked()  # 这里不关心关卡解锁


class SpecialGroupTests(unittest.TestCase):
    def test_catalogs_match_old_page(self):
        from zmxy.tasks import special as sp
        sizes = {gid: len(sp.catalog(types, boss)) for gid, _, types, boss in sp.GROUPS}
        self.assertEqual(sizes, {"nine_tower": 25, "ten_yama": 15, "forest": 12, "tree_king": 3})

    def test_tower_routes_follow_client_scene_order(self):
        self.assertEqual(dungeon.tower_route(100011), (100011, 100012, 100014))          # 坎宫：2、3 号房是并行分支
        self.assertEqual(dungeon.tower_route(100021), (100021, 100022, 100023, 100024, 100025, 100029))
        self.assertEqual(dungeon.tower_route(100051), tuple(range(100051, 100060)))    # 七个中间房间互相都通：全走一遍，从小号走起
        self.assertEqual(dungeon.tower_route(100091), (100091, 100092, 100093, 100099))
        self.assertIsNone(dungeon.tower_route(100101))

    def test_shared_quota_across_variants(self):
        info = {"dungeon": {"100011": {"dailyCount": 1}, "100101": {"dailyCount": 1}, "100201": {"dailyCount": 1}}}
        a, b, c = (quota.of(info, m) for m in (100011, 100101, 100301))
        self.assertEqual((a.left, b.left, c.left), (0, 0, 0))   # 25 个关共用 3 次，已用 3
        self.assertEqual(a.key, b.key)                           # 同一份次数，记账键必须相同
        self.assertEqual(quota.of({"dungeon": {}}, 700301).left, 2)
        self.assertEqual(quota.of({"dungeon": {}}, 300107).left, 4)
        self.assertEqual(quota.of({"dungeon": {}}, 400101).left, 3)

    def test_helper_groups_with_same_members_have_same_cap(self):
        seen = {}
        for r in data_rows("DungeonHelper"):
            cap = (data_row("Dungeon", int(r["id"])) or {}).get("dailyCountMax")
            self.assertEqual(seen.setdefault(str(r["shareDailyDungeonId"]), cap), cap)

    def test_nine_tower_walks_all_rooms_and_settles_once(self):
        conn = Fake()
        r = run("nine_tower", conn, {"dungeon": {}}, {"levels": [100021], "times": 1})
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual([b["mid"] for b in conn.bodies("createSinglePlayerCopy")],
                         [100021, 100022, 100023, 100024, 100025, 100029])
        self.assertEqual(conn.routes().count("finishSingleCopy"), 1)

    def test_nine_tower_merge_elite_when_unlocked(self):
        """合并精英和普通：选普通或精英的某一层，精英解锁了打精英，没解锁打普通；开关关着照选的打。"""
        from zmxy.tasks import special as sp
        locked = {100102}  # 2 层精英没通关前置，3 层通关了
        # 法宝：照妖镜（3 层精英要）二阶 Lv7 = 27 够；清境拂尘（6 层要 17）一阶 Lv6 = 16 不够，装备着的也算
        info = {"dungeon": {}, "bag": {"amulet": [{"entityId": "m1", "id": 130040002, "level": 7}]},
                "p1": {"amulet": {"entityId": "m2", "id": 130080001, "level": 6}}}
        cases = [(100021, True, 100021), (100102, True, 100021), (100031, True, 100103), (100103, True, 100103),
                 (100031, False, 100031), (100201, True, 100201), (100061, True, 100061), (100106, True, 100061),
                 (100041, True, 100041)]  # 4 层：没有那件法宝，打普通
        with mock.patch("zmxy.quota.locked", lambda info, mid: "未通关" if mid in locked else None), \
                mock.patch.object(login, "enter", lambda link: info):
            for picked, merge, want in cases:
                conn = Fake()
                r = run("nine_tower", conn, info, {"levels": [picked], "times": 1, sp.MERGE: merge})
                self.assertEqual(r.status, "submitted", (picked, merge, r.detail))
                self.assertEqual(conn.bodies("createSinglePlayerCopy")[0]["mid"], want, (picked, merge))
        self.assertEqual(len(sp.tower_pairs()), 18)
        self.assertIn("等级不够（16 < 17）", sp.weapon_short(info, 100106))
        self.assertIn("没有法宝", sp.weapon_short(info, 100104))
        self.assertIsNone(sp.weapon_short(info, 100103))
        self.assertIsNone(sp.weapon_short(info, 100011))  # 普通层没有法宝要求
        merged = sp.merged_catalog()  # 开关开着时选择框里不分普通 / 精英：“1层”…“9层”，值是普通层
        self.assertEqual(len(merged), 16)
        self.assertEqual(merged[:2], [(100011, "1层"), (100021, "2层")])
        self.assertEqual((sp.merged_alias(100103), sp.merged_alias(100031), sp.merged_alias(100201)), (100031, 100031, 100201))

    def test_nine_tower_merge_resume_counts_by_floor(self):
        """合并精英和普通：暂停前这一层打的是普通 1 次，续跑时精英解锁了改打精英，已打的 1 次照样扣掉，不会一层多打。"""
        from zmxy.tasks import special as sp
        info = {"dungeon": {}, "bag": {"amulet": [{"entityId": "m1", "id": 130040002, "level": 7}]}}  # 3 层精英要的照妖镜够
        with mock.patch.object(login, "enter", lambda link: info):
            for resume, fights, progress in (({"100031": 1}, 2, {"100103": 3}), ({"100031": 1, "100103": 1}, 1, {"100103": 3}),
                                             ({"100031": 2, "100103": 1}, 0, None)):
                with self.subTest(resume=resume):
                    conn = Fake()
                    r = run("nine_tower", conn, info, {"levels": [100031], "times": 3, sp.MERGE: True, "resume_done": resume})
                    self.assertEqual(r.status, "submitted", r.detail)
                    self.assertEqual(conn.routes().count("finishSingleCopy"), fights)
                    self.assertTrue(all(b["mid"] == 100103 for b in conn.bodies("createSinglePlayerCopy")))
                    self.assertEqual(r.progress, progress)
        self.assertEqual(sp.merged_resume({"100031": 1, "100103": "1", "999": 2, "5": 0}, (100031, 100103), 100103),
                         {"999": 2, "100103": 2})
        self.assertEqual(sp.merged_resume(None, (100031, 100103), 100031), {})

    def test_tree_king_enters_boss_room(self):
        conn = Fake()
        run("tree_king", conn, {"dungeon": {}}, {"levels": [700201], "times": 1})
        self.assertEqual([b["mid"] for b in conn.bodies("createSinglePlayerCopy")], [700201, 700202])

    def test_stops_when_shared_count_used_up(self):
        conn = Fake()
        info = {"dungeon": {"300101": {"dailyCount": 4}}}
        r = run("forest", conn, info, {"levels": [300101, 300102], "times": 3, "mode": "manual"})
        self.assertEqual(r.status, "skipped")
        self.assertEqual(conn.sent, [])
        r = run("forest", conn, {"dungeon": {"300101": {"dailyCount": 3}}}, {"levels": [300101, 300102], "times": 3, "mode": "manual"})
        self.assertEqual(len(conn.bodies("createSinglePlayerCopy")), 1)   # 共用 4 次，已用 3，只剩 1 次

    def test_unknown_count_or_bad_level_or_no_choice(self):
        conn = Fake()
        self.assertEqual(run("ten_yama", conn, {}, {"levels": [400101], "times": 1}).status, "blocked")
        self.assertEqual(run("ten_yama", conn, {"dungeon": {}}, {"levels": [51], "times": 1}).status, "blocked")
        self.assertEqual(run("ten_yama", conn, {"dungeon": {}}, {}).status, "skipped")
        self.assertEqual(run("ten_yama", conn, {"dungeon": {}}, {"levels": [400101], "times": ""}).status, "skipped")
        self.assertEqual(conn.sent, [])

    def test_finish_timeout_is_uncertain(self):
        def boom(route, body):
            if route == dungeon.R_FINISH:
                raise TimeoutError("t")
        with self.assertRaises(UncertainOutcome):
            run("ten_yama", Fake(boom), {"dungeon": {}}, {"levels": [400101], "times": 1})

    def test_unknown_tower_floor_name_does_not_crash(self):
        self.assertEqual(special.short_name("九宫玄塔一层"), "普通·1层")
        self.assertEqual(special.short_name("九宫玄塔十层"), "九宫玄塔十层")


class ChainedRunTests(unittest.TestCase):
    """有次数的副本接着打：这一场的结算和下一场的开房一起发（2026-12-23 真机：天树王 2 场、蝎之炼狱 3 场）。"""

    LEVEL = 401201  # 蝎之炼狱：1 间房，十殿共用 3 次

    def go(self, times=3, used=0, refuse=None, stop=None):
        """refuse(路由最后一段, 这条之前发过几条同样的) 返回文字 = 这一条被拒。返回 (结果, 连接, 会话)。"""
        counts = {}

        def handler(route, body):
            name = route.rsplit(".", 1)[1]
            seen = counts[name] = counts.get(name, 0) + 1
            if why := refuse and refuse(name, seen - 1):
                return why
            if route == dungeon.R_CREATE:
                return {"rnd": 10 + seen, "drops": [{"monsterId": 1, "index": 0}]}
        conn = Together(handler)
        info = {"dungeon": {str(self.LEVEL): {"dailyCount": used}}}
        session = new_session(conn, info)
        r = run("ten_yama", conn, info, {"levels": [self.LEVEL], "times": times}, stop=stop, session=session)
        return r, conn, session

    def shape(self, conn):
        return [[name for name, _ in batch] for batch in conn.batches]

    LAST = ["syncDropInfo", "finishSingleCopy"]
    CHAINED = [*LAST, "createSinglePlayerCopy"]

    def test_settling_opens_the_next_while_free_runs_remain(self):
        for times, used, runs in ((3, 0, 3), (2, 0, 2), (5, 1, 2), (3, 2, 1)):  # 不超过设置的次数，也不超过剩余的次数
            with self.subTest(times=times, used=used):
                r, conn, session = self.go(times, used)
                self.assertEqual(r.status, "submitted", r.detail)
                self.assertEqual(self.shape(conn), [self.CHAINED] * (runs - 1) + [self.LAST])
                self.assertEqual(r.progress, {str(self.LEVEL): runs})
                self.assertEqual(session.spent[quota.of(session.info, self.LEVEL).key], runs)

    def test_bag_full_still_finishes_the_run_already_opened(self):
        """背包满时下一场已经扣了次数：不捡东西照常打完，再停。"""
        r, conn, _ = self.go(refuse=lambda name, n: "背包空间不足" if name == "syncDropInfo" else None)
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertIn("背包空间不足", r.detail)
        self.assertEqual(self.shape(conn), [self.CHAINED, ["finishSingleCopy"]])
        self.assertEqual([b["win"] for b in conn.bodies("finishSingleCopy")], [1, 1])
        self.assertEqual(r.progress, {str(self.LEVEL): 2})

    def test_refused_next_run_is_not_counted(self):
        r, conn, session = self.go(refuse=lambda name, n: "开不了" if name == "createSinglePlayerCopy" and n == 1 else None)
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertIn("创建失败", r.detail)
        self.assertEqual(r.progress, {str(self.LEVEL): 1})
        self.assertEqual(session.spent[quota.of(session.info, self.LEVEL).key], 1)

    def test_midnight_finishes_the_opened_run_and_opens_no_more(self):
        finished = []

        def passed(session, margin=0):
            return "已过 0 点" if finished else None
        with mock.patch.object(daycut, "reason", passed):
            r, conn, _ = self.go(refuse=lambda name, n: finished.append(1) if name == "finishSingleCopy" else None)
        self.assertIn("已过 0 点", r.detail)
        self.assertEqual(self.shape(conn), [self.CHAINED, self.LAST])
        self.assertEqual(r.progress, {str(self.LEVEL): 2})

    def test_stop_finishes_the_opened_run_and_opens_no_more(self):
        stop = threading.Event()
        r, conn, _ = self.go(refuse=lambda name, n: stop.set() if name == "finishSingleCopy" else None, stop=stop)
        self.assertIn("已被用户停止", r.detail)
        self.assertEqual(self.shape(conn), [self.CHAINED, self.LAST])

    def test_nightmare_and_elite_never_open_early(self):
        """噩梦开了房没领宝箱也可能已经扣次数，精英结算后还要翻牌：都不提前开下一场。"""
        ctx = TaskContext(new_session(Together(), {}), {})
        for kind, chained in ((dungeon.SPECIAL, True), (dungeon.QUICK, True), (dungeon.NIGHTMARE, False), (dungeon.ELITE, False),
                              (dungeon.WANXIANG, False), (dungeon.ANCIENT, False)):
            with self.subTest(kind=kind):
                self.assertEqual(dungeon._can_chain(ctx, dungeon.Level(51, kind, "x", (51,)), quota.Quota(("k",), 2)), chained)


def data_rows(name):
    return state.table_rows(name)


def data_row(name, key):
    return state.row(name, key)


class ForestPickupTests(unittest.TestCase):
    DROPS = [{"monsterId": m, "index": 0, "type": 3, "num": 1} for m in (700101, 700102, 700103)]

    def conn(self, selection):
        def handler(route, body):
            if route == dungeon.R_CREATE:
                return {"rnd": 7, "drops": self.DROPS}
            if route == dungeon.R_SELECT_MONSTER:
                return selection
        return Fake(handler)

    def test_only_spawned_monster_drops_are_picked(self):
        conn = self.conn({"selectMonster": {"300101": {"700102": [100]}}})
        r = run("forest", conn, {"dungeon": {}}, {"levels": [300101], "times": 1, "mode": "manual"})
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(len(conn.bodies("syncDropInfo")), 1)  # 3 条掉落里只有 700102 出场
        self.assertEqual(conn.routes().count("finishSingleCopy"), 1)

    def test_missing_selection_stops_before_pickup_and_settle(self):
        conn = self.conn({})
        r = run("forest", conn, {"dungeon": {}}, {"levels": [300101], "times": 1, "mode": "manual"})
        self.assertEqual(r.status, "blocked")
        self.assertNotIn("syncDropInfo", conn.routes())
        self.assertNotIn("finishSingleCopy", conn.routes())

    def test_ambiguous_selection_stops(self):
        conn = self.conn({"selectMonster": {"300101": {"700101": [100], "700102": [100]}}})
        self.assertEqual(run("forest", conn, {"dungeon": {}}, {"levels": [300101], "times": 1, "mode": "manual"}).status, "blocked")
        self.assertNotIn("syncDropInfo", conn.routes())


if __name__ == "__main__":
    unittest.main()
