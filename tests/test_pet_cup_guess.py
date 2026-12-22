"""斗宠擂台竞猜：每轮押竞猜人数比例最大的选手，时间外、猜过、没人猜都不发。全部离线。"""

import threading
import unittest

from zmxy.core import UncertainOutcome, load_tasks
from zmxy.tasks.events import pet_cup_guess as pc
from tests.support import Fake, run, ts

NOW = ts(2026, 12, 15, 15)
HELPER = {"area": 0, "group": 0, "resultTime_group0": "2021/1/1-12:00:00", "jingcaiTime_group0": "2026/12/15-21:00:00",
          "resultTime_group1": "2026/12/16-12:00:00", "jingcaiTime_group1": "2026/12/16-21:00:00"}


def users(counts, area=0, group=0):
    return [{"rid": f"r{area}_{i}", "group": f"{area}_{group}", "data": {"name": f"选手{area}-{i}", "guessCnt": c, "pets": []}}
            for i, c in enumerate(counts)]


def board(counts, area=0, group=0):
    rounds = [{"users": []} for _ in range(5)]
    rounds[group] = {"users": users(counts, area, group)}
    return {"area": area, "data": rounds, "group": group}


class World:
    def __init__(self, helper=None, guess=None, areas=None, final=None):
        self.helper = HELPER | (helper or {})
        self.guess = dict(guess or {})
        self.areas = areas or {}
        self.final = final
        self.conn = Fake(self.handle)

    def handle(self, route, body):
        if route == pc.R_CONFIG:
            return {"data": self.helper, "petWorldCupData": {"guess": self.guess}, "myRank": 3}
        if route == pc.R_AREA:
            return self.areas.get(body["area"], board([0] * 16, body["area"]))
        if route == pc.R_FINAL:
            return self.final
        if route == pc.R_GUESS:
            key = f"{self.helper['area']}_{self.helper['group']}"
            self.guess[key] = body["rid"]
            return {"guess": dict(self.guess), "guessCnt": 5}
        return None

    def go(self, now=NOW, stop=None):
        return run(pc.ID, self.conn, {}, {}, now=now, stop=stop)


class PetCupGuessTests(unittest.TestCase):
    def test_registered_on_activity_page(self):
        spec = load_tasks()[pc.ID]
        self.assertEqual((spec.title, spec.group, spec.spends), ("斗宠擂台竞猜", "活动", frozenset()))
        self.assertEqual(spec.writes, frozenset({pc.R_GUESS}))
        self.assertTrue(spec.recheck and spec.account_wide)

    def test_picks_highest_share_across_all_areas(self):
        a3 = [0] * 16
        a3[4], a3[5] = 90, 10   # 90%
        a7 = [0] * 16
        a7[0], a7[1] = 300, 100  # 75%：人更多但比例小
        a9 = [0] * 16
        a9[2], a9[3] = 0, 9      # 100%
        w = World(areas={3: board(a3, 3), 7: board(a7, 7), 9: board(a9, 9)})
        result = w.go()
        self.assertEqual(result.status, "submitted", result.detail)
        self.assertEqual(w.conn.bodies("getPetWorldCupAreaData"), [{"area": i} for i in range(16)] + [{"area": 9}])  # 最后重开押的那个赛区
        self.assertEqual(w.conn.bodies("guessChampion"), [{"rid": "r9_3"}])
        self.assertIn("第 10 赛区「选手9-3」", result.detail)
        self.assertIn("9/9 人，100%", result.detail)

    def test_same_share_prefers_more_guesses(self):
        a1 = [0] * 16
        a1[0], a1[1] = 8, 2
        a2 = [0] * 16
        a2[8], a2[9] = 80, 20
        w = World(areas={1: board(a1, 1), 2: board(a2, 2)})
        w.go()
        self.assertEqual(w.conn.bodies("guessChampion"), [{"rid": "r2_8"}])  # 都是 80%：押人数多的

    def test_final_uses_final_board(self):
        counts = [5, 1, 2, 2, 0, 0, 3, 3]
        w = World(helper={"area": 1, "group": 1}, final=board(counts, 0, 1))
        result = w.go(now=ts(2026, 12, 16, 13))
        self.assertEqual(result.status, "submitted", result.detail)
        self.assertEqual(w.conn.routes(), ["getWorldCupConfig", "getPetWorldCupData", "guessChampion"])
        self.assertEqual(w.conn.bodies("guessChampion"), [{"rid": "r0_0"}])
        self.assertIn("总决赛竞猜进 4 强", result.detail)

    def test_already_guessed_this_round_skips(self):
        w = World(guess={"0_0": "rX"})
        result = w.go()
        self.assertEqual(result.status, "skipped")
        self.assertEqual(w.conn.routes(), ["getWorldCupConfig"])

    def test_outside_guess_time_skips_without_guess(self):
        for now, word in ((ts(2026, 12, 15, 22), "截止"),):
            w = World()
            result = w.go(now=now)
            self.assertEqual(result.status, "skipped")
            self.assertIn(word, result.detail)
            self.assertEqual(w.conn.bodies("guessChampion"), [])
        w = World(helper={"group": 1})
        result = w.go(now=ts(2026, 12, 16, 10))  # 第二轮 12 点出上一轮结果后才能猜
        self.assertIn("才开始竞猜", result.detail)
        self.assertEqual(w.conn.bodies("guessChampion"), [])

    def test_nobody_guessed_yet_skips(self):
        w = World()
        result = w.go()
        self.assertEqual(result.status, "skipped")
        self.assertIn("还没有人竞猜", result.detail)
        self.assertEqual(w.conn.bodies("guessChampion"), [])

    def test_champion_round_has_no_guess(self):
        w = World(helper={"group": 4})
        self.assertEqual(w.go().status, "skipped")
        self.assertEqual(w.conn.routes(), ["getWorldCupConfig"])

    def test_unreadable_board_blocks_without_guess(self):
        w = World(areas={5: {"data": [{"users": users([1] * 15)}]}})
        result = w.go()
        self.assertEqual(result.status, "blocked")
        self.assertIn("第 6 赛区", result.detail)
        self.assertEqual(w.conn.bodies("guessChampion"), [])

    def test_missing_config_blocks(self):
        w = World()
        w.conn.handler = lambda route, body: {} if route == pc.R_CONFIG else None
        self.assertEqual(w.go().status, "blocked")
        self.assertEqual(w.conn.bodies("guessChampion"), [])

    def test_guess_timeout_is_uncertain_and_not_resent(self):
        a = [0] * 16
        a[0] = 3
        w = World(areas={0: board(a)})
        orig = w.handle

        def handle(route, body):
            if route == pc.R_GUESS:
                raise TimeoutError("断线")
            return orig(route, body)

        w.conn.handler = handle
        with self.assertRaises(UncertainOutcome):
            w.go()
        self.assertEqual(len(w.conn.bodies("guessChampion")), 1)

    def test_reply_without_this_round_recorded_blocks(self):
        """服务器回复里的已竞猜记录没有这一轮（或记的是别人）：不算猜成，也不重发。"""
        for reply in ({}, {"guess": {}}, {"guess": {"0_0": "rX"}}):
            with self.subTest(reply=reply):
                w = World(areas={9: board([9, 1] + [0] * 14, 9)})
                real = w.handle
                w.conn.handler = lambda route, body, real=real, reply=reply: reply if route == pc.R_GUESS else real(route, body)
                r = w.go()
                self.assertEqual(r.status, "blocked", r.detail)
                self.assertEqual(len(w.conn.bodies("guessChampion")), 1)

    def test_reopens_chosen_area_right_before_guess(self):
        """和手动一样：竞猜前最后打开的是被押选手的赛区（真机 12-16～12-18 最后开着第 16 赛区去猜别的赛区，都没给奖励）。"""
        w = World(areas={9: board([9, 1] + [0] * 14, 9)})
        w.go()
        routes = w.conn.routes()
        self.assertEqual(routes[-2:], ["getPetWorldCupAreaData", "guessChampion"])
        self.assertEqual(w.conn.bodies("getPetWorldCupAreaData")[-1], {"area": 9})

    def test_stop_before_guess(self):
        stop = threading.Event()
        stop.set()
        w = World()
        self.assertEqual(w.go(stop=stop).status, "skipped")
        self.assertEqual(w.conn.bodies("guessChampion"), [])

    def test_window_from_table(self):
        row = {"showTime_group0": "2026/12/15-14:00:00", "jingcaiTime_group3": "2026/12/18-21:00:00"}
        from unittest import mock
        with mock.patch.object(pc.state, "table_rows", return_value=[row]):
            self.assertTrue(pc.is_open(ts(2026, 12, 15, 1)))
            self.assertTrue(pc.is_open(ts(2026, 12, 18, 20)))
            self.assertFalse(pc.is_open(ts(2026, 12, 18, 22)))
            self.assertFalse(pc.is_open(ts(2026, 12, 14, 23)))


CUP_ROW = {"stopTime_group0": "2026/12/15-19:30:00", "jingcaiTime_group0": "2026/12/15-21:00:00",
           "stopTime_group1": "2026/12/16-19:30:00", "jingcaiTime_group1": "2026/12/16-21:00:00",
           "stopTime_group2": "2026/12/17-19:30:00", "jingcaiTime_group2": "2026/12/17-21:00:00",
           "stopTime_group3": "2026/12/18-19:30:00", "jingcaiTime_group3": "2026/12/18-21:00:00",
           "stopTime_group4": "2026/12/19-12:00:00", "jingcaiTime_group4": "2026/12/19-12:00:00",
           "resultTime_group0": "2021/1/1-12:00:00", "resultTime_group1": "2026/12/16-12:00:00",  # 真表（cg1_20261214_1）
           "resultTime_group2": "2026/12/17-12:00:00", "resultTime_group3": "2026/12/18-12:00:00",
           "resultTime_group4": "2026/12/19-12:00:00"}


class CupTimerTests(unittest.TestCase):
    """定时：账号级；比赛日到了填的执行时间就做（早于开放等开放），不是比赛日不到点。"""

    def setUp(self):
        from unittest import mock
        self.enterContext(mock.patch.object(pc.state, "table_rows", side_effect=lambda name: [CUP_ROW] if name == "PetWorldCupGroupHelper" else []))

    def at(self, d, h, m=0):
        from datetime import datetime
        return datetime(2026, 12, d, h, m)

    def test_listed_as_its_own_timer_item(self):
        from zmxy import globalcfg, timeplan
        self.assertIn(timeplan.CUP, globalcfg.ITEMS)
        self.assertIn(timeplan.CUP, timeplan.TIMER_IDS)  # “日常和活动”定时不再顺带做它
        self.assertIn(timeplan.CUP, globalcfg.WIDE_ITEMS)  # 账号级：表里一个账号一格
        self.assertEqual(globalcfg.TITLES[timeplan.CUP], "斗宠擂台竞猜")

    def test_windows_only_on_match_days(self):
        from zmxy import timeplan
        days = timeplan.cup_days()
        self.assertEqual(sorted(d.day for d in days), [15, 16, 17, 18])  # 冠军那天（12:00 同时截止）不算
        self.assertEqual(timeplan.describe(timeplan.CUP), "12/15–12/18，12:00–21:00")
        self.assertEqual(days[min(days)].text(), "00:00–21:00")  # 第一轮开赛就能猜
        self.assertEqual(days[max(days)].text(), "12:00–21:00")  # 之后上一轮 12 点出结果
        self.assertIsNone(timeplan.closed(timeplan.CUP, ts(2026, 12, 16, 20)))
        self.assertIsNotNone(timeplan.closed(timeplan.CUP, ts(2026, 12, 19, 20)))

    def test_due_at_set_time_once_per_day(self):
        from zmxy import timeplan
        cfg = {"at": "15:30"}
        self.assertFalse(timeplan.due(timeplan.CUP, cfg, self.at(16, 15, 29)))
        self.assertTrue(timeplan.due(timeplan.CUP, cfg, self.at(16, 15, 30)))
        self.assertFalse(timeplan.due(timeplan.CUP, cfg, self.at(16, 18)))  # 这天做过了
        self.assertTrue(timeplan.due(timeplan.CUP, cfg, self.at(17, 20)))  # 关机错过，时段里开机补做
        self.assertFalse(timeplan.due(timeplan.CUP, cfg, self.at(18, 21)))  # 截止了不再开始
        self.assertFalse(timeplan.due(timeplan.CUP, cfg, self.at(19, 20)))  # 不是比赛日
        self.assertFalse(timeplan.due(timeplan.CUP, cfg, self.at(22, 20)))  # 下周同一天也不做

    def test_set_time_is_never_moved(self):
        from zmxy import timeplan
        self.assertFalse(timeplan.due(timeplan.CUP, {"at": "20:59"}, self.at(16, 20, 58)))
        self.assertTrue(timeplan.due(timeplan.CUP, {"at": "20:59"}, self.at(16, 20, 59)))  # 截止前不留余量，照填的时间做
        for bad in ({"at": "08:00"}, {"at": "23:00"}, {"at": "21:00"}, {"session": "evening"}):  # 范围外 / 没填：不到点，不挪
            with self.subTest(bad=bad):
                self.assertFalse(timeplan.valid(timeplan.CUP, bad))
                self.assertFalse(timeplan.due(timeplan.CUP, dict(bad), self.at(16, 20)))

    def test_timer_set_accepts_time_only(self):
        from zmxy import globalcfg, timeplan
        import tempfile
        from pathlib import Path
        from zmxy.store import Store
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = Store(Path(tmp.name) / "settings.json")
        self.assertEqual(globalcfg.section(store, timeplan.CUP)["at"], "20:00")
        store.data["global"][timeplan.CUP] = {"on": True, "session": "evening", "delay": 5}  # 改版前存的
        self.assertTrue(timeplan.valid(timeplan.CUP, globalcfg.section(store, timeplan.CUP)))
        for ok in ("12:00", "20:59", "19:45"):
            globalcfg.apply(store, timeplan.CUP, {"at": ok})
            self.assertEqual(globalcfg.section(store, timeplan.CUP)["at"], ok)
            self.assertEqual(timeplan.cup_note(globalcfg.section(store, timeplan.CUP)), "")
        for out in ("11:59", "9:05", "21:00"):  # 超出范围：照存不挪，说明不执行
            globalcfg.apply(store, timeplan.CUP, {"at": out})
            self.assertEqual(timeplan.cup_note(globalcfg.section(store, timeplan.CUP)), "设定时间超出范围，不执行")
            self.assertFalse(timeplan.valid(timeplan.CUP, globalcfg.section(store, timeplan.CUP)))
        for bad in ({"delay": 5}, {"session": "noon"}, {"at": "25:00"}):
            with self.assertRaises(ValueError):
                globalcfg.apply(store, timeplan.CUP, bad)


if __name__ == "__main__":
    unittest.main()
