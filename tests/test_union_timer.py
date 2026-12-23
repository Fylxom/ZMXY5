"""联盟Boss定时（用户 2026-12-15）：各存档按进角时记下的开打时间，开打前几分钟（最多 10）进场。全部离线。"""

import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from zmxy import globalcfg, runner, unionplan
from zmxy.store import Store
from tests.support import ts

START = ts(2026, 12, 19, 19)  # 周六 19:00 开打
INFO = {"league": {"leagueId": 7, "bossCopyBeginTime": START * 1000}}


def at(h, m=0, d=19):
    return datetime(2026, 12, d, h, m)


class UnionPlanTests(unittest.TestCase):
    def test_start_read_from_login_league(self):
        self.assertEqual(unionplan.start_of(INFO), "2026-12-19 19:00")
        for info in ({"league": {"leagueId": 7, "bossCopyBeginTime": -1}}, {"league": {"leagueId": 7}}, {},
                     {"league": {"leagueId": 7, "bossCopyBeginTime": "abc"}}, None):
            with self.subTest(info=info):
                self.assertIsNone(unionplan.start_of(info))  # 这周没约 / 没加联盟 / 读不懂：不记

    def test_due_from_lead_minutes_before_until_shortly_after_start(self):
        cfg = {"lead": 3}
        unionplan.remember(cfg, "u#2", "2026-12-19 19:00")
        self.assertEqual(unionplan.due_keys(cfg, ["u#2"], at(18, 56)), [])
        self.assertEqual(unionplan.due_keys(cfg, ["u#2"], at(18, 57)), ["u#2"])
        self.assertEqual(unionplan.due_keys(cfg, ["u#2"], at(18, 58)), [])  # 这一场做过了
        cfg2 = {"lead": 3, "seen": {"u#2": "2026-12-19 19:00"}}
        self.assertEqual(unionplan.due_keys(cfg2, ["u#2"], at(19, 59)), ["u#2"])  # 关机错过开头：开打后 1 小时内进去看
        cfg3 = {"lead": 3, "seen": {"u#2": "2026-12-19 19:00"}}
        self.assertEqual(unionplan.due_keys(cfg3, ["u#2"], at(20, 0)), [])  # 太晚了不进
        self.assertEqual(unionplan.due_keys(cfg, ["u#3"], at(18, 57)), [])  # 没记下时间的存档不做
        unionplan.remember(cfg, "u#2", "2026-12-26 20:00")  # 下一周记下新时间：照常到点
        self.assertEqual(unionplan.due_keys(cfg, ["u#2"], at(19, 56, d=26)), [])
        self.assertEqual(unionplan.due_keys(cfg, ["u#2"], at(19, 57, d=26)), ["u#2"])

    def test_lead_is_capped_at_ten_minutes(self):
        self.assertEqual(unionplan.lead_of({"lead": 10}), 10)
        self.assertEqual(unionplan.lead_of({"lead": 0}), 0)
        for bad in (11, -1, True, "3", None):
            self.assertEqual(unionplan.lead_of({"lead": bad}), unionplan.DEFAULT_LEAD)

    def test_unseen_start_keeps_old_record(self):
        cfg = {}
        self.assertTrue(unionplan.remember(cfg, "u#2", "2026-12-19 19:00"))
        self.assertFalse(unionplan.remember(cfg, "u#2", None))
        self.assertFalse(unionplan.remember(cfg, "u#2", "2026-12-19 19:00"))
        self.assertEqual(cfg["seen"], {"u#2": "2026-12-19 19:00"})


class UnionTimerItemTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "settings.json")
        self.store.accounts[:] = [{"username": "u", "name": "账号", "saves": {}}, {"username": "v", "name": "账号2", "saves": {}}]

    def test_listed_per_save_with_lead_setting(self):
        self.assertIn(globalcfg.UNION, globalcfg.ITEMS)
        self.assertNotIn(globalcfg.UNION, globalcfg.WIDE_ITEMS)  # 按存档勾：各存档各自的联盟
        self.assertEqual(globalcfg.TITLES[globalcfg.UNION], "联盟Boss")
        self.assertEqual(globalcfg.section(self.store, globalcfg.UNION)["lead"], unionplan.DEFAULT_LEAD)
        globalcfg.apply(self.store, globalcfg.UNION, {"lead": 10})
        self.assertEqual(globalcfg.section(self.store, globalcfg.UNION)["lead"], 10)
        for bad in ({"lead": 11}, {"lead": -1}, {"lead": "3"}, {"delay": 3}, {"at": "19:00"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                globalcfg.apply(self.store, globalcfg.UNION, bad)
        with self.assertRaises(ValueError):
            globalcfg.apply(self.store, "pvp_match", {"lead": 3})

    def test_due_fires_only_ticked_saves_whose_start_is_near(self):
        cfg = globalcfg.section(self.store, globalcfg.UNION)
        cfg.update({"on": True, "lead": 5, "accounts": {"u": {"slots": [1, 2]}, "v": {"slots": [1]}},
                    "seen": {"u#1": "2026-12-19 19:00", "u#2": "2026-12-19 20:00", "v#1": "2026-12-19 19:00", "u#3": "2026-12-19 19:00"}})
        self.assertTrue(globalcfg.armed(self.store, globalcfg.UNION))
        self.assertEqual(globalcfg.due(self.store, at(18, 54)), [])
        self.assertEqual(globalcfg.due(self.store, at(18, 55)), [globalcfg.UNION])
        self.assertEqual(globalcfg.union_fire(self.store), ["u#1", "v#1"])  # u#2 还没到、u#3 没勾
        self.assertEqual(globalcfg.union_fire(self.store), [])  # 取走了
        self.assertEqual(globalcfg.due(self.store, at(18, 56)), [])
        self.assertEqual(globalcfg.due(self.store, at(19, 55)), [globalcfg.UNION])
        self.assertEqual(globalcfg.union_fire(self.store), ["u#2"])

    def test_off_or_nothing_ticked_never_due(self):
        cfg = globalcfg.section(self.store, globalcfg.UNION)
        cfg.update({"on": False, "accounts": {"u": {"slots": [1]}}, "seen": {"u#1": "2026-12-19 19:00"}})
        self.assertEqual(globalcfg.due(self.store, at(18, 58)), [])
        cfg.update({"on": True, "accounts": {}})
        self.assertFalse(globalcfg.armed(self.store, globalcfg.UNION))


class RunnerHookTests(unittest.TestCase):
    def test_sign_in_reports_save_and_start(self):
        got = []
        acc = mock.Mock(slot=2)
        acc.config.username = "u"
        with mock.patch.object(runner, "on_union", lambda *a: got.append(a)):
            runner._tell_union(acc, INFO)
            runner._tell_union(acc, {})
        self.assertEqual(got, [("u", 2, "2026-12-19 19:00"), ("u", 2, None)])

    def test_boss_apply_reply_gives_start(self):
        """进角信息里没有开打时间（真机 12-19：seen 一直空）：联盟贡献顺带应战时，从应战回复的联盟对象里取（用户 2026-12-19），不另发请求。"""
        from tests.support import FakeConn, new_session
        from zmxy.core import TaskContext, load_tasks
        from zmxy.tasks import alliance
        for reply, want in (({"league": {"leagueId": 7, "bossCopyBeginTime": START * 1000}, "everyWeekSetting": {"leagueBossCopyCnt": 1}},
                             [("u", 1, "2026-12-19 19:00")]), ({}, [])):
            with self.subTest(reply=reply):
                got = []
                conn = FakeConn({alliance.R_APPLY: reply})
                info = {"league": {"leagueId": 7, "bossCopyStatus": -1}, "everyWeekSetting": {"leagueBossCopyCnt": 0}}
                session = new_session(conn, info, now=ts(2026, 12, 17))
                session.bind(load_tasks()[alliance.ID])
                with mock.patch.object(runner, "on_union", lambda *a: got.append(a)):
                    self.assertEqual(alliance._boss_apply(TaskContext(session)), ("联盟Boss已应战", False))
                self.assertEqual(got, want)
                self.assertEqual(conn.routes(), [alliance.R_APPLY])

    def test_listener_error_never_breaks_task(self):
        acc = mock.Mock(slot=2)
        acc.config.username = "u"
        with mock.patch.object(runner, "on_union", mock.Mock(side_effect=RuntimeError)):
            runner._tell_union(acc, INFO)


try:
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None
else:
    from zmxy import gui, timerlog


@unittest.skipIf(QApplication is None, "未安装 PySide6")
class UnionTimerGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from tests.support import close_window
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "settings.json")
        self.store.accounts[:] = [{"username": "u", "name": "定时账号", "saves": {"2": {"tasks": [], "options": {"union_boss": {"percent": 5}}}}}]
        self.store.data["global"] = {globalcfg.UNION: {"on": True, "lead": 3, "accounts": {"u": {"slots": [2]}}}}
        self.enterContext(mock.patch.object(timerlog, "path", return_value=Path(tmp.name) / "timer_log.txt"))
        with mock.patch.object(gui, "Store", return_value=self.store):
            self.win = gui.App(background=True)
        self.win._timer.stop()
        self.win._net_ok_until = float("inf")
        self.addCleanup(close_window, self.win)
        self.addCleanup(lambda: self.app.setQuitOnLastWindowClosed(True))

    def test_seen_start_is_saved_and_queues_that_save_at_lead(self):
        self.win._on_union(("u", 2, "2026-12-19 19:00"))
        self.assertEqual(globalcfg.section(self.store, globalcfg.UNION)["seen"], {"u#2": "2026-12-19 19:00"})
        ran = []
        with mock.patch.object(self.win, "_run_timed", side_effect=lambda acc, slot, tid: ran.append((slot, tid)) or True), \
                mock.patch.object(globalcfg.servertime, "clock", return_value=at(18, 56)):
            self.win._tick_timers()
        self.assertEqual(ran, [])
        with mock.patch.object(self.win, "_run_timed", side_effect=lambda acc, slot, tid: ran.append((slot, tid)) or True), \
                mock.patch.object(globalcfg.servertime, "clock", return_value=at(18, 57)):
            self.win._tick_timers()
        self.assertEqual(ran, [(2, globalcfg.UNION)])

    def test_run_now_queues_ticked_saves_without_waiting_for_start(self):
        """定时页“立即执行”：不管到没到开打时间、记没记下开打时间，打了勾的存档都做（12-19 点了什么都不发生）。"""
        ran = []
        with mock.patch.object(self.win, "_run_timed", side_effect=lambda acc, slot, tid: ran.append((slot, tid)) or True),                 mock.patch.object(globalcfg.servertime, "clock", return_value=at(12, 0)):
            self.win.run_global(globalcfg.UNION)
        self.assertEqual(ran, [(2, globalcfg.UNION)])

    def test_union_boss_goes_before_other_queued_timers(self):
        """同一账号还有别的定时排着：联盟Boss先做。"""
        self.win._on_union(("u", 2, "2026-12-19 19:00"))
        self.win.timer_queue.append((self.store.accounts[0], 2, "pvp_match"))
        ran = []
        with mock.patch.object(self.win, "_run_timed", side_effect=lambda acc, slot, tid: ran.append(tid) or True), \
                mock.patch.object(globalcfg.servertime, "clock", return_value=at(18, 57)):
            self.win._tick_timers()
        self.assertEqual(ran, [globalcfg.UNION])  # 同账号一次一项：pvp_match 留着等
        self.assertEqual([q[2] for q in self.win.timer_queue], ["pvp_match"])

    def test_timer_page_row_shows_lead_and_known_start(self):
        globalcfg.section(self.store, globalcfg.UNION)["seen"] = {"u#2": "2026-12-19 19:00"}
        with mock.patch.object(globalcfg.servertime, "clock", return_value=at(12)):
            self.win.show_global()
            self.assertIn("12/19 19:00", self.win.timer_says[globalcfg.UNION][0].text())
        self.win._save_lead(globalcfg.UNION, "8")
        self.assertEqual(globalcfg.section(self.store, globalcfg.UNION)["lead"], 8)
        self.win._save_lead(globalcfg.UNION, "12")  # 超过 10 不存
        self.assertEqual(globalcfg.section(self.store, globalcfg.UNION)["lead"], 8)


if __name__ == "__main__":
    unittest.main()
