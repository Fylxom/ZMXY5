"""定时项的一句话（timersay）：几点做、谁来做。定时页每行外面和命令行 timer list 都用它。"""

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from zmxy import globalcfg, servertime, timeplan, timersay
from zmxy.store import Store

SUNDAY = datetime(2026, 12, 20, 12)


class TimerSayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "settings.json")
        self.store.accounts[:] = [{"username": "a", "name": "大号", "saves": {}}, {"username": "b", "name": "小号", "saves": {}}]

    def when(self, item, **settings):
        cfg = globalcfg.section(self.store, item)
        cfg.pop("growth", None)
        cfg.update(settings)
        return timersay.when(self.store, item)

    def test_clock_items_say_the_time(self):
        self.assertEqual(self.when(globalcfg.DAILY, at="06:00"), ("每天 06:00", False))
        self.assertEqual(self.when(globalcfg.ANCIENT, at="12:00", growth=True), ("每天 12:00，按养成周留次数", False))
        self.assertEqual(self.when(globalcfg.WEEKLY, at="07:30", weekdays=[0, 3]), ("周一、周四 07:30", False))

    def test_weekly_without_days(self):
        """一天都没选 = 到点不做，要标出来；开着按养成周时头尾两天照做，不算有问题。"""
        self.assertEqual(self.when(globalcfg.WEEKLY, at="06:00", weekdays=[]), ("还没选星期", True))
        self.assertEqual(self.when(globalcfg.WEEKLY, at="06:00", weekdays=[], growth=True), ("养成周头尾两天 06:00，按养成周留次数", False))

    def test_session_items_say_when_they_really_start(self):
        """写真正开始的那一刻（开场 + 延后），不让人自己加。"""
        self.assertEqual(self.when("pvp_match", session="both", delay=5), ("每天 12:05、19:05", False))
        self.assertEqual(self.when("pvp_match", session="evening", delay=70), ("每天 20:10", False))
        noon = timeplan.Window(12 * 60, 15 * 60)
        with mock.patch.object(timeplan, "windows", side_effect=lambda tid, weekday, day=None: [noon] if weekday >= 5 else []):  # 只有周末开
            self.assertEqual(self.when("tongtian_hire", session="noon", delay=0), ("周六、周日 12:00", False))
        with mock.patch.object(timeplan, "windows", return_value=[]):
            self.assertEqual(self.when("tongtian_hire"), ("读不到开放时间", True))

    def test_world_boss_groups_days_with_the_same_hours(self):
        self.assertEqual(self.when(timeplan.WORLD, session="both", delay=5, weekdays=list(range(7))),
                         ("周一至周五 12:05、18:05；周六、周日 09:05", False))
        self.assertEqual(self.when(timeplan.WORLD, weekdays=[]), ("还没选星期", True))

    def test_cup_out_of_range_is_marked(self):
        text, bad = self.when(timeplan.CUP, at="09:00")
        self.assertTrue(bad and "超出范围" in text)
        text, bad = self.when(timeplan.CUP, at="20:00")
        self.assertTrue(not bad and text.endswith("20:00"))

    def test_union_uses_the_recorded_time(self):
        with mock.patch.object(servertime, "clock", return_value=SUNDAY.replace(day=19)):
            self.assertEqual(self.when(globalcfg.UNION, lead=3), ("周六开打前 3 分钟，时间进一次游戏后记下", False))
            globalcfg.entry(self.store, globalcfg.UNION, "a")["slots"] = [2]
            self.assertEqual(self.when(globalcfg.UNION, lead=3, seen={"a#2": "2026-12-19 19:00"}), ("12/19 19:00 开打前 3 分钟", False))
            self.assertEqual(self.when(globalcfg.UNION, lead=0), ("12/19 19:00 开打时", False))
            self.assertEqual(list(timersay.union_times(self.store)), ["12/19 19:00"])

    def test_who(self):
        who = lambda item: timersay.who(self.store, item)
        self.assertEqual(who(globalcfg.DAILY), "还没选存档")
        globalcfg.entry(self.store, globalcfg.DAILY, "a")["slots"] = [2, 3]
        self.assertEqual(who(globalcfg.DAILY), "大号 · 存档 2、3")
        globalcfg.entry(self.store, globalcfg.DAILY, "b")["slots"] = [1]
        self.assertEqual(who(globalcfg.DAILY), "3 个存档")
        globalcfg.entry(self.store, globalcfg.ALLIANCE, "a")["on"] = True  # 账号级：写页面上它自己选的那个存档
        self.store.wide_cfg("a", globalcfg.ALLIANCE)["record"] = 4
        self.assertEqual(who(globalcfg.ALLIANCE), "大号 · 存档 4")
        globalcfg.entry(self.store, globalcfg.ALLIANCE, "b")["on"] = True
        self.assertEqual(who(globalcfg.ALLIANCE), "2 个账号")

    def test_every_item_has_words(self):
        for item in globalcfg.ITEMS:
            self.assertTrue(timersay.when(self.store, item)[0], item)
        self.assertEqual(set(timersay.NOTES) - set(globalcfg.ITEMS), set())


if __name__ == "__main__":
    unittest.main()
