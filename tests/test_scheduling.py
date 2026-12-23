"""后台每日定时：离线执行、互斥、登记定义和无交互失败处理，不登记真实系统任务。"""

import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from xml.etree import ElementTree as ET

from tests.support import close_window
from zmxy import core, entry, scheduling, store, timeplan, timerlog

try:
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None
else:
    from zmxy import gui
    from zmxy.mainwin.rules import Job
    from zmxy.dialogs import ChoiceDialog
    from zmxy.instance import Instance
    from zmxy.mainwin import events, rules
    from zmxy.tasks import boss_raid, chapter_role, last_rewards
    from zmxy.widgets import Card


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = store.Store(Path(self.tmp.name) / "settings.json")
        self.store.accounts[:] = [{"username": "u", "saves": {"2": {}}}]

    def test_enabled_uses_timer_switch_without_requiring_task_selection(self):
        cfg = self.store.data["global"] = {}
        self.assertFalse(scheduling.enabled(self.store))
        cfg["world_boss"] = {"on": True, "session": "noon", "accounts": {"u": {"on": True}}, "done": {"day": "2026-10-12", "windows": [0]}}
        self.assertFalse(scheduling.enabled(self.store))  # 世界Boss没选星期
        cfg["world_boss"]["weekdays"] = [0]
        self.assertTrue(scheduling.enabled(self.store))
        cfg["world_boss"]["session"] = "midnight"
        self.assertFalse(scheduling.enabled(self.store))
        cfg["world_boss"].update(on=False, session="noon")
        self.assertFalse(scheduling.enabled(self.store))
        cfg["arena_apply"] = {"on": True, "accounts": {"u": {"slots": [2]}}}  # 报名类只要开关和存档
        self.assertTrue(scheduling.enabled(self.store))

    def test_targets_use_existing_login_accounts_only(self):
        self.store.data["global"] = {"tongtian_hire": {"on": True, "session": "noon", "accounts": {"gone": {"on": True}}}}
        self.assertFalse(scheduling.enabled(self.store))
        self.store.data["global"]["tongtian_hire"]["accounts"]["u"] = {"on": True}
        self.assertTrue(scheduling.enabled(self.store))

    def test_removed_tasks_and_malformed_containers_do_not_enable_background(self):
        self.store.data["global"] = {"removed_task": {"on": True, "session": "noon", "accounts": {"u": {"slots": [2]}}},
                                     "garden": {"on": True, "at": "20:30", "accounts": {"u": {"slots": [2]}}},
                                     "pvp_match": {"on": True, "session": "both", "accounts": [1]}}
        self.assertFalse(scheduling.enabled(self.store))  # 药园不在定时里
        self.store.data["global"]["pvp_match"]["accounts"] = {"u": {"slots": [2]}}
        self.assertTrue(scheduling.enabled(self.store))
        self.store.data["global"] = [1]
        self.assertFalse(scheduling.enabled(self.store))

    def test_xml_keeps_unicode_spaces_and_shell_characters_as_literal_arguments(self):
        command = [r'C:\中文目录 & tools\ZMXY5.exe', '--scheduled-run', 'a"b & c']
        root = ET.fromstring(scheduling.task_xml(command, Path(r'C:\中文目录 & tools'), datetime(2026, 10, 12, 23, 59, 55)))
        ns = {"t": scheduling.NS}
        text = lambda path: root.find(path, ns).text
        self.assertEqual(text("t:Actions/t:Exec/t:Command"), command[0])
        self.assertIn('a\\"b & c', text("t:Actions/t:Exec/t:Arguments"))
        self.assertEqual(text("t:Triggers/t:TimeTrigger/t:StartBoundary"), "2026-10-13T00:00:00")
        self.assertEqual(text("t:Principals/t:Principal/t:LogonType"), "InteractiveToken")
        self.assertEqual(text("t:Settings/t:MultipleInstancesPolicy"), "IgnoreNew")
        self.assertEqual(text("t:Settings/t:ExecutionTimeLimit"), "PT0S")
        self.assertEqual(text("t:Settings/t:WakeToRun"), "false")

    def test_packaged_command_uses_outer_exe_instead_of_unpacked_child(self):
        exe = Path(self.tmp.name) / "中文 ZMXY5.exe"
        exe.touch()
        with mock.patch.dict(scheduling.__dict__, {"__compiled__": object()}), mock.patch.object(sys, "argv", [str(exe)]), \
                mock.patch.object(sys, "executable", r"C:\Temp\unpacked\child.exe"):
            command, directory = scheduling.launch_command()
        self.assertEqual(command, [str(exe.resolve()), "--scheduled-run"])
        self.assertEqual(directory, exe.parent)

    def test_all_off_removes_only_own_named_task_without_needing_launcher(self):
        with mock.patch.object(scheduling, "register") as register, mock.patch.object(scheduling, "launch_command") as launcher:
            self.assertFalse(scheduling.sync(self.store))
        launcher.assert_not_called()
        register.assert_called_once_with(scheduling.task_name(self.store.path), None)

    def test_no_due_task_exits_without_loading_gui_or_claiming_timer(self):
        fake = mock.Mock()
        with mock.patch.object(sys, "argv", ["program", scheduling.FLAG]), mock.patch.object(store, "Store") as cls, \
                mock.patch.dict(sys.modules, {"zmxy.gui": types.SimpleNamespace(main=fake)}):
            self.enterContext(mock.patch.object(globalcfg_mod(), "due", return_value=[]))
            self.enterContext(mock.patch.object(globalcfg_mod(), "retries_due", return_value=[]))
            entry.main()
        fake.assert_not_called()
        cls.return_value.save.assert_not_called()

    def test_minute_check_does_not_import_what_only_running_or_registering_needs(self):
        """每分钟唤起一次：界面、联网、登记任务计划用的模块都不该跟着导入。"""
        code = "import sys, zmxy.entry, zmxy.globalcfg, zmxy.store; print(*sys.modules)"
        out = subprocess.run([sys.executable, "-B", "-c", code], cwd=Path(__file__).parents[1], capture_output=True, text=True, check=True).stdout.split()
        self.assertIn("zmxy.scheduling", out)
        self.assertEqual([m for m in ("PySide6", "ssl", "http.client", "subprocess", "xml.etree.ElementTree", "zmxy.session", "zmxy.protocol", "zmxy.core") if m in out], [])

    def test_due_preflight_passes_background_flag_without_saving_done(self):
        fake = mock.Mock()
        # _trace_crashes 会写真实设置目录的 crash_log.txt，测试里不能真跑
        with mock.patch.object(sys, "argv", ["program", scheduling.FLAG]), mock.patch.object(store, "Store") as cls, \
                mock.patch.object(entry, "_trace_crashes"), \
                mock.patch.dict(sys.modules, {"zmxy.gui": types.SimpleNamespace(main=fake)}):
            self.enterContext(mock.patch.object(globalcfg_mod(), "due", return_value=["pvp_match"]))
            entry.main()
        fake.assert_called_once_with(background=True)
        cls.return_value.save.assert_not_called()


@unittest.skipIf(QApplication is None, "未安装 PySide6")
class BackgroundTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = store.Store(Path(self.tmp.name) / "settings.json")
        self.store.accounts[:] = [{"username": "u", "name": "定时账号", "saves": {"2": {
            "tasks": [], "options": {"pvp_match": {"mode": "saved"}}}}}]
        self.store.data["global"] = {"pvp_match": {"on": True, "session": "both", "delay": 0, "accounts": {"u": {"slots": [2]}}}}
        allday = mock.patch.object(timeplan, "windows", return_value=[timeplan.Window(0, 25 * 60)])  # 全天开放：测试几点跑都在时段里
        allday.start()
        self.addCleanup(allday.stop)
        self.log = Path(self.tmp.name) / "timer_log.txt"
        patch = mock.patch.object(timerlog, "path", return_value=self.log)
        patch.start()
        self.addCleanup(patch.stop)
        with mock.patch.object(gui, "Store", return_value=self.store):
            self.win = gui.App(background=True)
        self.win._timer.stop()
        self.win._net_ok_until = float("inf")  # 网络当作已通；等联网的测试自己改回来
        self.addCleanup(close_window, self.win)
        self.addCleanup(lambda: self.app.setQuitOnLastWindowClosed(True))

    def drain(self):
        end = time.monotonic() + 3
        while time.monotonic() < end:
            try:
                kind, data = self.win.events.get(timeout=0.02)
            except queue.Empty:
                if not self.win.jobs and not self.win._schedule_busy:
                    return
            else:
                getattr(self.win, f"_on_{kind}")(data)
        self.fail("后台线程未按时结束")

    def test_one_stop_also_holds_queued_timers_until_resume(self):
        """同一时刻到点好几个定时：点一次停止，同账号排着队的也先放着，不再一个个点（用户 2026-12-08）；点“继续”接回队列。"""
        acc = self.store.accounts[0]
        job = SimpleNamespace(users=frozenset({"u"}), stop=threading.Event(), timed=frozenset())
        self.win.jobs.append(job)
        self.win.timer_queue = [(acc, 2, "pvp_match"), (acc, 3, "pvp_match")]
        with mock.patch.object(self.win, "_user", return_value="u"):
            self.win._stop_or_resume()
            self.assertTrue(job.stop.is_set())
            self.assertEqual(self.win.timer_queue, [])
            self.assertEqual(len(self.store.data[self.win.HELD]), 2)
            self.win.jobs.remove(job)
            self.assertTrue(self.win._has_held())
            with mock.patch.object(self.win, "_run_timed", return_value=False):
                self.win._stop_or_resume()  # 空闲时这个按钮是“继续”
        self.assertIn((acc, 2, "pvp_match"), self.win.timer_queue)
        self.assertIn((acc, 3, "pvp_match"), self.win.timer_queue)
        self.assertNotIn(self.win.HELD, self.store.data)

    def test_background_round_uses_saved_slot_and_options_logs_and_never_shows_window(self):
        accounts = []

        def execute(items, *, emit, stop, **_):
            accounts.extend(items)
            emit(items[0], core.TaskResult("pvp_match", core.PROGRESS, "正在执行"))
            emit(items[0], core.TaskResult("pvp_match", core.SUBMITTED, "离线完成"))
            return {items[0].key: [core.TaskResult("pvp_match", core.SUBMITTED)]}

        with mock.patch.object(core, "run_batch", side_effect=execute):
            self.win._tick_timers()
            self.drain()
            self.win._tick_timers()  # 同一分钟又被 Windows 触发，也不重跑
        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0].config.record_index, 1)
        self.assertEqual(accounts[0].tasks, ("pvp_match",))
        self.assertEqual(accounts[0].options["pvp_match"], {"mode": "saved"})
        self.assertFalse(self.win.isVisible())
        text = self.log.read_text(encoding="utf-8")
        self.assertIn("离线完成", text)
        self.assertIn("执行完了：做成 1 项", text)
        self.assertRegex(text, r"用了 \d+ 秒")
        self.assertEqual(globalcfg_mod().due(store.Store(self.store.path)), [])

    def test_time_spent_is_told_to_the_second(self):
        for seconds, said in ((0.2, "1 秒"), (45.4, "45 秒"), (59.6, "1 分"), (351, "5 分 51 秒"), (3723, "1 小时 2 分 3 秒")):
            with self.subTest(seconds), mock.patch("zmxy.mainwin.rules.time.monotonic", return_value=1000 + seconds):
                self.assertEqual(Job(frozenset(), began=1000).summary(), f"执行完了：用了 {said}")

    def test_recognizing_returning_limited_event_moves_it_up_but_leaves_switch_off(self):
        acc = self.store.accounts[0]
        self.store.save_cfg(acc, 2)["tasks"] = ["pet_elf", "cloud_ladder"]
        self.store.data["limited"] = {"at": 0, "ended": []}

        with mock.patch.object(self.win, "_build_limited"), mock.patch.object(self.win, "on_select"):
            self.win._on_limited({"at": 1, "ended": ["cloud_ladder"]})  # 结束：照旧关掉
            self.assertEqual(self.store.save_view(acc, 2)["tasks"], ["pet_elf"])
            self.assertIn("cloud_ladder", self.win._ended_ids())
            self.win._on_limited({"at": 2, "ended": []})  # 重新开放：移回上面，开关不开
        self.assertNotIn("cloud_ladder", self.win._ended_ids())
        self.assertEqual(self.store.save_view(acc, 2)["tasks"], ["pet_elf"])

    def test_reopen_switch_follows_selected_save(self):
        """活动页“自动打开活动”按存档：换存档时开关跟着变，点开关只改当前存档（用户 2026-12-15）。"""
        acc = self.store.accounts[0]
        self.win.current = 0
        self.win.acc_slots[self.win._acc_key(acc)] = 2
        self.win.on_select()
        self.win.reopen_var.set(True)
        self.win._reopen_toggled()
        self.assertTrue(self.store.reopen_on(acc, 2))
        self.assertFalse(self.store.reopen_on(acc, 3))
        self.win.acc_slots[self.win._acc_key(acc)] = 3
        self.win.on_select()
        self.assertFalse(self.win.reopen_var.get())
        self.win.acc_slots[self.win._acc_key(acc)] = 2
        self.win.on_select()
        self.assertTrue(self.win.reopen_var.get())

    def _activities(self, **windows):
        """活动页只留这几个活动，各自给定开放时段 [(起, 止), …]（天）。"""
        from zmxy.taskdef import TaskSpec
        day = 86400
        specs = [TaskSpec(id=tid, title=self.win.specs[tid].title, run=None, group="活动", account_wide=self.win.specs[tid].account_wide,
                          window=lambda now, spans=spans: any(a * day <= now < b * day for a, b in spans)) for tid, spans in windows.items()]
        for patch in (mock.patch.object(self.win, "limited_specs", specs), mock.patch.object(self.win, "_build_limited")):
            patch.start()
            self.addCleanup(patch.stop)

    def _on(self, slot):
        return sorted(self.store.save_view(self.store.accounts[0], slot).get("tasks", ()))

    def test_auto_open_opens_all_ongoing_once_per_run(self):
        """用户 2026-12-23：开着就打开全部进行中的活动；用户关掉的这一次不再开，返场再开。"""
        acc, day = self.store.accounts[0], 86400
        self._activities(cloud_ladder=[(10, 20), (40, 50)], danfang=[(15, 60)], hallowmas=[(1, 5)])
        self.store.save_cfg(acc, 2)["tasks"] = ["pet_elf"]
        self.store.save_cfg(acc, 3)["tasks"] = ["pet_elf"]  # 没开这个开关
        self.store.set_reopen(acc, 2, True)
        self.store.data["limited"] = {"at": 1, "ended": ["danfang"]}
        self.win._auto_open(12 * day)
        self.assertEqual((self._on(2), self._on(3)), (["cloud_ladder", "pet_elf"], ["pet_elf"]))
        self.store.save_cfg(acc, 2)["tasks"] = ["pet_elf"]  # 用户关掉
        self.win._auto_open(16 * day)  # 新开的打开，关掉的不动
        self.assertEqual(self._on(2), ["danfang", "pet_elf"])
        self.assertEqual(self.store.data["limited"]["ended"], [])
        self.win._auto_open(41 * day)  # 中间没识别到结束也算返场
        self.assertEqual(self._on(2), ["cloud_ladder", "danfang", "pet_elf"])

    def test_auto_open_toggle_opens_now_and_starts_over(self):
        acc = self.store.accounts[0]
        self._activities(cloud_ladder=[(0, 99999)])
        self.win.current = 0
        self.win.acc_slots[self.win._acc_key(acc)] = 2
        self.win.on_select()
        for _ in range(2):  # 关掉再打开这个开关 = 重新全部打开
            self.win.reopen_var.set(True)
            self.win._reopen_toggled()
            self.assertEqual(self._on(2), ["cloud_ladder"])
            self.assertTrue(self.win.task_vars["cloud_ladder"].get())
            self.win.task_vars["cloud_ladder"].set(False)
            self.win.save_tasks()
            self.win._auto_open()
            self.assertEqual(self._on(2), [])
            self.win.reopen_var.set(False)
            self.win._reopen_toggled()

    def test_auto_open_click_redraws_page(self):
        """真点开关：活动页在开关自己的回调里重画，不出错，新画的开关是开着的。"""
        acc = self.store.accounts[0]
        self.store.data["limited"] = {"at": 1, "ended": ["christmas"]}
        self.win.current = 0
        self.win.acc_slots[self.win._acc_key(acc)] = 2
        self.win.on_select()
        with mock.patch("zmxy.results._is_open", side_effect=lambda spec, now: spec.id == "christmas"):
            QTest.mouseClick(self.win.reopen_var, Qt.LeftButton)
            QApplication.processEvents()
        self.assertEqual(self._on(2), ["christmas"])
        self.assertTrue(self.win.reopen_var.get() and self.win.task_vars["christmas"].get())
        self.assertNotIn("christmas", self.win._ended_ids())

    def test_auto_open_account_wide_follows_its_save(self):
        acc = self.store.accounts[0]
        self._activities(pet_cup_guess=[(0, 99999)])
        cfg = self.store.wide_cfg(acc["username"], "pet_cup_guess")
        cfg.update(on=False, record=3)
        for slot in (2, 3):
            self.store.save_cfg(acc, slot)
        self.store.set_reopen(acc, 2, True)
        self.win._auto_open()
        self.assertFalse(cfg["on"])  # 存档 2 不是它的执行存档
        self.store.set_reopen(acc, 3, True)
        self.win._auto_open()
        self.assertTrue(cfg["on"])

    def test_auto_open_runs_before_start_and_daily_timer(self):
        acc = self.store.accounts[0]
        self.win.current = 0
        with mock.patch.object(self.win, "_auto_open") as go, mock.patch.object(self.win, "_begin"), \
             mock.patch.object(self.win, "_launch"), mock.patch.object(self.win, "_confirm_start", return_value=False), \
             mock.patch("zmxy.mainwin.running.notice"):
            self.win.start(only="pet_elf")
            go.assert_not_called()  # 只执行一个任务：不动开关
            self.win.start()
            self.assertEqual(go.call_count, 1)
            cfg = globalcfg_mod()
            with mock.patch.object(self.win, "_clock_slots", return_value=([2], False)):
                self.win._run_timed(acc, 2, cfg.PREFIX + cfg.DAILY)
            self.assertEqual(go.call_count, 2)

    def test_new_season_clears_old_end_mark(self):
        """2026-12-23 盛典换季：上一季的“做完了”不能让新一季继续显示“已结束”，自动打开也不能跳过它。"""
        from zmxy import results
        acc, key, tid = self.store.accounts[0], "festival_end", "festival"
        season = [(1, "1@old")]
        self._activities(festival=[(0, 99999)])
        self.win.current = 0
        self.win.acc_slots[self.win._acc_key(acc)] = 2
        self.store.save_cfg(acc, 2).update(tasks=[tid], profile={})
        self.store.set_reopen(acc, 2, True)
        self.store.data["limited"] = {"at": 1, "ended": []}
        self.win.on_select()
        with mock.patch.object(results, "_season", side_effect=lambda t: season[0] if t == tid else None):
            self.win._on_save_end((acc, 2, {key: True}))
            self.win._auto_open()
            self.assertEqual(self._on(2), [])  # 这一季做完了：不打开
            self.assertIn(tid, self.win._ended_ids())
            season[0] = (2, "2@new")
            self.assertNotIn(tid, self.win._ended_ids())
            self.win._auto_open()
        self.assertEqual(self._on(2), [tid])

    def test_first_login_after_table_update_recognizes_once(self):
        from zmxy import data, runner
        from zmxy.mainwin import limited as page
        self.store.data["limited"] = {"at": 1, "ended": [], "tables": "cg1_20000101_1_extracted"}
        self.assertTrue(self.win._tables_stale())
        self.win.events.queue.clear()
        runner._tell_clock(1_700_000_000)  # 工作线程里进角成功
        self.assertEqual(self.win.events.get_nowait(), ("clock", 1_700_000_000))
        with mock.patch.object(page, "ended_ids", return_value=["cloud_ladder"]) as judge, \
             mock.patch.object(self.win, "_build_limited"), mock.patch.object(self.win, "on_select"):
            self.win._on_clock(1_700_000_000)
            self.win._on_clock(1_700_000_100)  # 同一版表：不再识别
        judge.assert_called_once()
        saved = self.store.data["limited"]
        self.assertEqual((saved["at"], saved["ended"], saved["tables"]), (1_700_000_000, ["cloud_ladder"], data.TABLE_ROOT.name))
        self.assertFalse(self.win._tables_stale())

    def test_manual_recognition_also_records_table_version(self):
        from zmxy import data
        with mock.patch.object(self.win, "_build_limited"), mock.patch.object(self.win, "on_select"):
            self.win._on_limited({"at": 2, "ended": []})
        self.assertEqual(self.store.data["limited"]["tables"], data.TABLE_ROOT.name)

    def test_double11_dog_switch_saves_and_returns_after_recognition(self):
        tid = "double11_dog"
        self.win.current = 0
        self.win.acc_slots[self.win._acc_key(self.store.accounts[0])] = 2
        self.win.on_select()
        self.assertIn(tid, self.win.task_vars)
        self.assertIn(tid, [spec.id for spec in self.win.limited_specs])
        self.win.task_vars[tid].set(True)
        self.win.save_tasks()
        restored = store.Store(self.store.path)
        self.assertIn(tid, restored.save_view(restored.accounts[0], 2)["tasks"])
        self.win._on_limited({"at": 1, "ended": [tid]})
        self.assertFalse(self.win.task_vars[tid].get())
        self.win._on_limited({"at": 2, "ended": []})
        self.assertFalse(self.win.task_vars[tid].get())  # 返场不自动打开

    def test_save_event_end_closes_only_that_save_and_reset_leaves_switch_off(self):
        acc = self.store.accounts[0]
        key = chapter_role.END
        task_id = rules.SAVE_END[key]
        self.store.save_cfg(acc, 2).update(tasks=[task_id], profile={})
        self.store.save_cfg(acc, 3).update(tasks=[task_id], profile={})

        self.win._on_save_end((acc, 2, {key: True}))
        self.assertEqual(self.store.save_view(acc, 2)["tasks"], [])
        self.assertEqual(self.store.save_view(acc, 3)["tasks"], [task_id])

        self.win._on_save_end((acc, 2, {key: False}))  # 完成标记重置：开关不自动打开
        self.assertEqual(self.store.save_view(acc, 2)["tasks"], [])
        self.assertFalse(self.store.save_view(acc, 2)["profile"][key])

    def _picked(self):
        """定时页展开的那一项里：{(账号, 存档)}（选了的, 选了但做不了的）。"""
        rows = [(acc["username"], row) for acc, row in self.win.timer_people]
        return {(u, n) for u, row in rows for n in row.on}, {(u, n) for u, row in rows for n in row.stuck}

    def _says(self, item):
        """定时页一行外面写的（什么时候, 谁来做）。"""
        return tuple(w.text() for w in self.win.timer_says[item])

    def test_timer_page_builds_and_saves_settings(self):
        """定时页（账号栏最上面的“定时”）：一项一行，点开改时间、选存档，改了直接存进 store.data["global"]。"""
        from zmxy import globalcfg
        self.win.show_global()
        self.assertTrue(self.win.global_view)
        self.assertIs(self.win.stack.currentWidget(), self.win.pages["global"])
        self.assertEqual(list(self.win.timer_rows), list(globalcfg.ITEMS))
        self.assertFalse(any(row.fold.on for row in self.win.timer_rows.values()))
        globalcfg.section(self.win.store, "pet_cup_guess")["on"] = True
        self.win._fold_timer("pet_cup_guess")
        cup = self.win.global_clocks["pet_cup_guess"]
        cup.set("09:00")  # 敲的时候不判断、不存
        self.assertEqual(globalcfg.section(self.win.store, "pet_cup_guess")["at"], "20:00")
        cup.on_leave()  # 离开输入框：照存，外面那行写明不执行
        self.assertIn("设定时间超出范围，不执行", self._says("pet_cup_guess")[0])
        self.assertEqual(globalcfg.section(self.win.store, "pet_cup_guess")["at"], "09:00")
        cup.set("19:45")
        cup.on_leave()
        self.assertEqual(globalcfg.section(self.win.store, "pet_cup_guess")["at"], "19:45")
        self.assertTrue(self._says("pet_cup_guess")[0].endswith("19:45"))
        self.win._save_session("pet_brawl", "noon")
        self.win._save_delay("pet_brawl", "")  # 清空了还没填新的：不覆盖
        self.win._save_delay("pet_brawl", "12")
        cfg = globalcfg.section(store.Store(self.store.path), "pet_brawl")
        self.assertEqual((cfg["session"], cfg["delay"]), ("noon", 12))
        acc = self.store.accounts[0]
        self.win._fold_timer("world_boss")  # 一次只展开一项
        self.assertEqual([item for item, row in self.win.timer_rows.items() if row.fold.on], ["world_boss"])
        self.win._toggle_global_day("world_boss", mock.Mock(on=True), 2)
        self.win._toggle_cell("pet_brawl", acc, 4)
        self.win._toggle_cell("world_boss", acc, 6)  # 账号级：选存档 6 → 页面上的选存档也改成 6
        self.assertEqual(self._picked()[0], {("u", 6)})
        self.assertEqual(self.win._wide_cfg(acc, "world_boss")["record"], 6)
        self.win._toggle_cell("world_boss", acc, 4)  # 换到存档 4：存档 6 跟着取消
        self.assertEqual(self._picked()[0], {("u", 4)})
        saved = store.Store(self.store.path).data
        self.assertEqual(saved["global"]["pet_brawl"]["accounts"]["u"], {"slots": [4]})
        self.assertEqual(saved["global"]["world_boss"]["weekdays"], [2])
        self.assertIs(saved["global"]["world_boss"]["accounts"]["u"]["on"], True)
        self.assertEqual(saved["wide"]["u"]["world_boss"]["record"], 4)
        self.win._fold_timer("world_boss")  # 再点一下收起
        self.assertIsNone(self.win.timer_open)
        self.win.current = 0
        self.win.global_view = False
        self.win.on_select()
        self.assertIsNot(self.win.stack.currentWidget(), self.win.pages["global"])  # 点账号回到原来的页面

    def test_turning_on_an_item_nobody_does_unfolds_it(self):
        """刚打开、还没选存档：直接展开让人选；选过的打开不展开；没打开的外面只留名字。"""
        from zmxy import globalcfg
        self.store.data["global"] = {}
        self.win.show_global()
        self.assertEqual(self._says(globalcfg.DAILY), ("", ""))
        self.win._toggle_global(globalcfg.DAILY)
        self.assertEqual((self.win.timer_open, self._says(globalcfg.DAILY)), (globalcfg.DAILY, ("每天 06:00", "还没选存档")))
        globalcfg.entry(self.store, globalcfg.BOAT, "u")["slots"] = [2]
        self.win._toggle_global(globalcfg.BOAT)
        self.assertEqual((self.win.timer_open, self._says(globalcfg.BOAT)[1][:11]), (globalcfg.DAILY, "定时账号 · 存档 2"))
        self.win._toggle_global(globalcfg.BOAT)
        self.assertEqual(self._says(globalcfg.BOAT), ("", ""))

    def test_unpicked_not_done_and_marked(self):
        """规则 1：该选的没选就不做；定时页外面写做不了，展开后那个存档标橙色、下面写着缺什么。"""
        from zmxy import globalcfg
        acc = self.store.accounts[0]
        acc["saves"]["1"] = {"tasks": ["wish_pool", "fulushou"], "options": {}}
        self.assertEqual(self.win.missing_picks(globalcfg.DAILY, acc, 1), ["福禄寿没选关"])
        self.assertEqual(self.win.missing_picks(globalcfg.ANCIENT, acc, 1), ["上古蛮荒没选关"])
        self.assertEqual(self.win.missing_picks(globalcfg.WEEKLY, acc, 1), ["周常页一个任务都没打开"])
        acc["saves"]["1"]["weekly"] = ["star_maze", "demon_tower"]
        self.assertEqual(self.win.missing_picks(globalcfg.WEEKLY, acc, 1), ["镇妖塔没选层组"])  # 打开了却没选
        acc["saves"]["1"]["weekly"] = ["star_maze"]
        self.assertEqual(self.win.missing_picks(globalcfg.WEEKLY, acc, 1), [])
        accounts = self.win._daily_accounts(acc, [1])
        self.assertEqual([a.tasks for a in accounts], [("wish_pool",)])
        self.assertEqual(self.win._ancient_accounts(acc, [1]), [])
        globalcfg.section(self.win.store, globalcfg.DAILY).update(on=True, accounts={})
        self.win.show_global()
        self.win._fold_timer(globalcfg.DAILY)
        self.win._toggle_cell(globalcfg.DAILY, acc, 1)
        self.assertEqual(self._picked(), ({("u", 1)}, {("u", 1)}))
        self.assertTrue(self._says(globalcfg.DAILY)[1].endswith("，做不了"))
        self.assertEqual(self.win.timer_stuck.text(), "福禄寿没选关，橙色的到点不做")  # 上面已经标出是哪些，不再念一遍
        with mock.patch.object(self.win, "missing_picks", side_effect=lambda _item, _acc, slot: ["甲没选"] if slot == 1 else ["乙没选"]):
            for slot in (2, 3):
                self.win._toggle_cell(globalcfg.DAILY, acc, slot)
            self.assertEqual(self.win.timer_stuck.text(), "甲没选，到点不做：定时账号 存档 1\n乙没选，到点不做：定时账号 存档 2、3")
            for slot in (2, 3):
                self.win._toggle_cell(globalcfg.DAILY, acc, slot)
        acc["saves"]["1"]["options"]["fulushou"] = {"levels": [1]}
        self.assertEqual(self.win.missing_picks(globalcfg.DAILY, acc, 1), [])
        self.win.refresh_global_status()  # 回到定时页时重写
        self.assertEqual((self._picked()[1], self.win.timer_stuck.text(), self._says(globalcfg.DAILY)[1]), (set(), "", "定时账号 · 存档 1"))
        self.assertTrue(self.win._unpicked(acc, None, "world_boss"))  # 账号级：选项按登录账号存
        self.win._wide_cfg(acc, "world_boss").setdefault("options", {})["world_boss"] = {"levels": [1]}
        self.assertFalse(self.win._unpicked(acc, None, "world_boss"))

    def _three_saves(self):
        """两个账号三个设好的存档：u 的存档 1、2，v 的存档 1；定时项全开、一个存档都没选。"""
        from zmxy import globalcfg
        self.store.accounts[0]["saves"] = {"1": {"tasks": ["fulushou"], "weekly": ["ancient_wilderness"], "options": {}},
                                           "2": {"tasks": ["fulushou"], "weekly": ["star_maze"], "options": {"fulushou": {"levels": [1]}}}}
        self.store.accounts.append({"username": "v", "name": "第二个", "saves": {"1": {"tasks": [], "weekly": ["demon_tower"], "options": {}}}})
        self.store.data["global"] = {}
        for item in globalcfg.ITEMS:
            globalcfg.section(self.store, item)["on"] = True

    def test_pick_all_leaves_picked_accounts_alone(self):
        """全选：还没选的账号选上账号栏上写的那个存档（账号级的 = 它自己选的存档），已经选了的不动；清空全部取消。"""
        from zmxy import globalcfg
        self._three_saves()
        first, second = self.store.accounts
        self.win.acc_slots[self.win._acc_key(second)] = 3
        globalcfg.entry(self.store, globalcfg.DAILY, "u")["slots"] = [1, 2]
        self.win._wide_cfg(first, "world_boss")["record"] = 2
        self.win._wide_cfg(second, "world_boss").update(multi=True, week=[8] * 7)  # 按星期换存档的：改成固定这一个
        self.win.show_global()
        for item, want in ((globalcfg.DAILY, {("u", 1), ("u", 2), ("v", 3)}), ("world_boss", {("u", 2), ("v", 8)})):
            with self.subTest(item):
                self.win._fold_timer(item)
                self.win._pick_all(item, True)
                self.assertEqual(self._picked()[0], want)
                self.win._pick_all(item, False)
                self.assertEqual(self._picked()[0], set())
                self.assertEqual(globalcfg.targets(self.store, item), [])
        self.assertFalse(self.win._wide_cfg(second, "world_boss")["multi"])

    def test_ancient_timer_changes_what_weekly_still_has_to_do(self):
        """上古蛮荒归它自己的定时项管以后，周常那一行做不了的原因跟着变：不再是蛮荒没选关，而是没别的可做。"""
        from zmxy import globalcfg
        self._three_saves()
        acc = self.store.accounts[0]
        globalcfg.entry(self.store, globalcfg.WEEKLY, "u")["slots"] = [1]
        self.win.show_global()
        self.win._fold_timer(globalcfg.WEEKLY)
        self.assertIn("上古蛮荒没选关", self.win.timer_stuck.text())
        self.win._toggle_cell(globalcfg.ANCIENT, acc, 1)
        self.assertIn("周常页一个任务都没打开", self.win.timer_stuck.text())

    def test_entering_timer_page_again_shows_what_changed_elsewhere(self):
        """离开定时页以后在别处改了账号名、账号、存档、时间、该选的没选、开打时间、服务器时间差：再进来看到的都是新的，展开着的那项还展开着。"""
        from zmxy import globalcfg, servertime, unionplan
        from PySide6.QtWidgets import QLabel
        self._three_saves()
        acc = self.store.accounts[0]
        for item in (globalcfg.DAILY, globalcfg.UNION):
            globalcfg.entry(self.store, item, "u")["slots"] = [1]
        texts = lambda: [w.text() for w in self.win.pages["global"].findChildren(QLabel)]
        with mock.patch.object(servertime, "known", return_value=False):
            self.win.show_global()
        self.win._fold_timer(globalcfg.DAILY)
        self.assertIn("福禄寿没选关", self.win.timer_stuck.text())
        self.assertTrue(any("按本机时间；" in t for t in texts()))
        self.win.select(0)  # 离开定时页
        acc["name"] = "改了名"
        acc["saves"]["1"]["options"]["fulushou"] = {"levels": [1]}
        self.store.accounts.append({"username": "w", "name": "新来的", "saves": {}})
        globalcfg.entry(self.store, globalcfg.DAILY, "w")["slots"] = [3]
        globalcfg.section(self.store, globalcfg.DAILY)["at"] = "07:35"
        now = servertime.clock()
        with mock.patch.object(unionplan, "known", side_effect=lambda cfg, names, now: [(key, "2026-12-26 20:00") for key in names]), \
                mock.patch.object(servertime, "known", return_value=True), mock.patch.object(servertime, "offset", return_value=9.0), \
                mock.patch.object(servertime, "clock", return_value=now):
            self.win.show_global()
            self.assertEqual([row.name for _, row in self.win.timer_people], ["改了名", "第二个", "新来的"])
            self.assertEqual(self._picked(), ({("u", 1), ("w", 3)}, set()))
            self.assertEqual(self._says(globalcfg.DAILY), ("每天 07:35", "2 个存档"))
            self.assertEqual(self.win.global_clocks[globalcfg.DAILY].get(), "07:35")
            self.assertEqual(self._says(globalcfg.UNION)[0], "12/26 20:00 开打前 3 分钟")
            self.assertIn("按服务器时间，比本机快 9 秒", texts())
            self.win._fold_timer(globalcfg.UNION)
            self.assertIn("12/26 20:00 开打：改了名 · 存档 1", self.win.timer_note.text())

    def test_time_boat_runs_before_daily_and_only_logs_in_when_it_may_exchange(self):
        from zmxy import globalcfg, servertime, state
        acc = self.store.accounts[0]
        acc["saves"]["2"] = {"tasks": ["wish_pool"], "options": {"forest": {"levels": [300101]}, "time_boat": {"counts": {"2": 12}}}}
        self.assertEqual(self.win.missing_picks(globalcfg.BOAT, acc, 2), ["九宫玄塔没选关", "噩梦关卡没选关"])
        for item in (globalcfg.DAILY, globalcfg.BOAT):
            globalcfg.section(self.store, item)["on"] = True
            globalcfg.entry(self.store, item, "u")["slots"] = [2]
        at = lambda day: datetime(2026, 12, day, 12, tzinfo=servertime.CN).timestamp()
        with mock.patch.object(state, "growth_table_week", return_value=(3, datetime(2026, 12, 28, 23, 59, 59))), \
                mock.patch("zmxy.online.known_growth_week", return_value=None):
            with mock.patch.object(servertime, "now", return_value=at(23)):
                [item] = self.win._boat_accounts(acc, [2])
                self.assertEqual((item.tasks, item.options["forest"]), (("time_boat_auto",), {"levels": [300101]}))
        with mock.patch.object(state, "growth_table_week", return_value=(4, datetime(2027, 1, 4, 23, 59, 59))), \
                mock.patch("zmxy.online.known_growth_week", return_value=None), mock.patch.object(servertime, "now", return_value=at(30)):
            self.assertEqual(self.win._boat_accounts(acc, [2]), [])  # 翅膀光环周、噩梦没选关：不登录
        started = []
        with mock.patch.object(globalcfg, "due", return_value=[globalcfg.DAILY, globalcfg.BOAT]), \
                mock.patch.object(self.win, "_run_timed", side_effect=lambda a, s, tid: started.append(tid) or True):
            self.win._tick_timers()
        self.assertEqual(started, [globalcfg.queue_id(globalcfg.BOAT)])  # 同一账号一次一个：先时光之舟
        self.assertEqual([q[2] for q in self.win.timer_queue], [globalcfg.queue_id(globalcfg.DAILY)])

    def test_weekly_switches(self):
        """周常页每个任务一个开关（世界Boss有自己的定时，没有）；存在存档的 "weekly"，“自动配置并执行”只做打开的。"""
        self.assertIn("ten_jue", self.win.weekly_vars)
        self.assertNotIn(boss_raid.WORLD_ID, self.win.weekly_vars)
        self.win.current, self.win.global_view = 0, False
        self.win.on_select()
        self.win.weekly_vars["ten_jue"].set(True)
        self.win.save_weekly()
        self.assertEqual(self.store.save_view(self.store.accounts[0], self.win.slot)["weekly"], ["ten_jue"])
        for tid, field in self.win.count_vars.items():
            field.set("3" if tid in ("ten_jue", "star_maze") else "0")
        with mock.patch.object(self.win, "_begin") as begin:
            self.win._run_weekly_all()
        self.assertEqual([a.tasks for a in begin.call_args.args[0]], [("speed_develop_gift",), ("ten_jue",)])  # 星斗幻境有次数但没打开；账号级养成福利没有开关

    def test_world_boss_growth_plan(self):
        """世界Boss定时开着“按养成周”：执行项选项里带 plan=growth、去掉次数框的次数；关着就照次数框。"""
        from zmxy import globalcfg
        acc = self.store.accounts[0]
        self.win._wide_cfg(acc, "world_boss").setdefault("options", {})["world_boss"] = {"levels": [1], "times": 2}
        globalcfg.section(self.store, "world_boss")["growth"] = True
        with mock.patch.object(self.win, "_launch") as launch:
            self.win._run_timed(acc, None, "world_boss")
        [account] = launch.call_args.args[0]
        self.assertEqual(account.options["world_boss"], {"levels": [1], "plan": "growth"})
        globalcfg.section(self.store, "world_boss")["growth"] = False
        with mock.patch.object(self.win, "_launch") as launch:
            self.win._run_timed(acc, None, "world_boss")
        self.assertEqual(launch.call_args.args[0][0].options["world_boss"]["times"], 2)

    def test_run_now_is_logged_as_run_now_not_due(self):
        """“立即执行”（不看开关）开始时日志写“立即执行”；真到点的照旧写“到点”（2026-12-10：关开关时点到旁边的立即执行，以为是关开关触发的）。"""
        acc = self.store.accounts[0]
        self.win._wide_cfg(acc, "world_boss").setdefault("options", {})["world_boss"] = {"levels": [1], "times": 2}
        with mock.patch.object(self.win, "_item_due", return_value=[(acc, None, "world_boss")]), \
                mock.patch.object(self.win, "_tick_timers"):
            self.win._queue_now("world_boss")
        with mock.patch.object(self.win, "_launch"), mock.patch.object(timerlog, "write") as write:
            self.win._run_timed(acc, None, "world_boss")
            self.win._run_timed(acc, None, "world_boss")  # 下一次是到点排的
        self.assertIn("立即执行，开始做", write.call_args_list[0].args[3])
        self.assertIn("到点，开始做", write.call_args_list[1].args[3])

    def test_timer_page_opens_after_background_registered(self):
        """后台定时已登记（真实程序启动后的常态）再点“定时”：页面要真的切过去（11-09 用户截图：标题变了、下面还是日常页）。"""
        self.win.current = 0
        self.win._on_schedule((True, ""))
        self.win.show_global()
        self.assertIs(self.win.stack.currentWidget(), self.win.pages["global"])
        self.assertIn("后台定时已启用", self.win.schedule_status.text())
        self.win.global_view = False
        self.win.show_global()  # 再进一次（页面重建）也行
        self.assertIs(self.win.stack.currentWidget(), self.win.pages["global"])

    def test_open_hour_tasks_are_on_weekly_page(self):
        """有开放时间的任务回到周常页“有开放时间”那一块（手动执行在这里，定时在定时页）；世界Boss、联盟Boss在周常那一块。"""
        for tid in rules.OPEN_HOURS + (boss_raid.WORLD_ID, "union_boss"):
            self.assertTrue(self.win.pages["weekly"].isAncestorOf(self.win.task_labels[tid]), tid)
        self.assertNotIn("garden", self.win.task_labels)
        self.assertIn("uid_lookup", self.win.exec_btns)  # 周常页最底下
        self.assertNotIn("timed", self.win.pages)

    def test_uid_lookup_is_last_block_of_weekly_page(self):
        layout = self.win.page_lays["weekly"]
        card = self.win.task_labels["uid_lookup"]
        while card is not None and not isinstance(card, Card):
            card = card.parentWidget()
        widgets = [layout.itemAt(i).widget() for i in range(layout.count()) if layout.itemAt(i).widget() is not None]
        self.assertIs(widgets[-1], card)

    def test_uid_result_stays_in_the_log_after_its_window_closes(self):
        """2026-12-23 用户要求：资料窗口关掉后，从日志那一行再打开对应的。"""
        who = SimpleNamespace(key=("u", 2), name="账号1 · 存档 2", slot=2, wide=False)
        popups = [{"title": "UID 7", "text": "七"}, {"title": "UID 8", "text": "八"}]
        seen = []
        self.win.background = False
        with mock.patch.object(self.win, "isVisible", return_value=True), \
             mock.patch.object(self.win, "_show_uid_popup", side_effect=lambda popup: seen.append((popup, len(self.win.table.rows)))):
            before = len(self.win.table.rows)
            for n, popup in enumerate(popups):
                self.win._on_result((who, core.TaskResult("uid_lookup", core.SUBMITTED, f"UID {n} 查询完成", popup=popup)))
        self.assertEqual(seen, [(popups[0], before + 1), (popups[1], before + 2)])  # 弹窗开着时日志那一行已经写好
        self.assertEqual(list(self.win.table.papers.values()), popups)
        self.assertEqual(self.win.table.on_open, self.win._show_uid_popup)

    def test_network_failure_schedules_retry(self):
        from zmxy import globalcfg
        self._at(12, 0)  # 固定时间：23:55 以后跑，重试会跨天、按规则不约
        with mock.patch.object(self.win, "_launch") as launch:
            self.win._tick_timers()
        [item] = launch.call_args.args[0]
        self.assertEqual(list(self.win.timed_items), [item.key])
        self.win.timed_names.add(item.key)
        result = core.TaskResult("login", core.ERROR, "登录/进入角色失败：连接游戏服务器失败（网络）：timed out")
        self.win._on_result((item, result))
        retry = globalcfg.section(self.store, "pvp_match")["retry"]
        self.assertEqual(retry[globalcfg.retry_key("u", 2)]["n"], 1)
        self.assertIn("再试（第 1 次）", self.log.read_text(encoding="utf-8"))
        wrong = core.TaskResult("login", core.ERROR, "登录/进入角色失败：账号或密码有误：密码错误")
        self.win._on_result((item, wrong))
        self.assertEqual(retry[globalcfg.retry_key("u", 2)]["n"], 1)  # 密码错不重试

    def test_world_boss_is_weekly_task_with_auto_count(self):
        tid = boss_raid.WORLD_ID
        self.assertIn(tid, self.win.weekly_ids)
        self.assertIsNotNone(self.win.specs[tid].auto)
        self.assertIn(tid, self.win.count_vars)
        self.assertIn(tid, self.win.weekly_run_ids)
        self.assertNotIn(tid, rules.HIDDEN)
        self.assertNotIn(tid, self.win.mode_vars)
        self.assertNotIn(tid, self.win.wide_labels)
        def card_of(task):
            card = self.win.task_labels[task]
            while card is not None and not isinstance(card, Card):
                card = card.parentWidget()
            return card
        self.assertIsNotNone(card_of(tid))
        self.assertIs(card_of(tid), card_of("ten_jue"))  # 和十绝阵等周常任务在同一块，不在“有开放时间”那块

        acc = self.store.accounts[0]
        cfg = self.win._wide_cfg(acc, tid)
        boss, name = self.win.specs[tid].choices.items()[0]
        cfg.update(record=3, options={tid: {"levels": [boss], "mode": "high"}})
        self.win.current = 0
        self.win.refresh_summaries()
        self.assertEqual(self.win.summaries[tid].text(), f"存档 3 · 高档 · {name}")
        dlg = ChoiceDialog(self.win, self.win.specs[tid], acc, int(cfg["record"]), cfg)
        self.addCleanup(lambda: (dlg.close(), dlg.deleteLater()))
        self.assertIsNotNone(dlg.mode)

    def test_weekly_selected_world_boss_uses_its_configured_wide_save(self):
        acc = self.store.accounts[0]
        cfg = self.store.wide_cfg("u", boss_raid.WORLD_ID)
        cfg.update(record=5, options={boss_raid.WORLD_ID: {"levels": [960101], "times": 2, "mode": "mid"}})
        self.win.current, self.win._slot = 0, 2

        with mock.patch.object(self.win, "_launch") as launch:
            self.win.start(tasks=[boss_raid.WORLD_ID], here=True)

        accounts = launch.call_args.args[0]
        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0].config.record_index, 4)
        self.assertEqual(accounts[0].tasks, (boss_raid.WORLD_ID,))
        self.assertEqual(accounts[0].options[boss_raid.WORLD_ID]["times"], 2)
        del acc

    def test_wide_timer_uses_its_selected_slot_and_task_switch_is_independent(self):
        self.store.data["global"] = {"tongtian_hire": {"on": True, "session": "both", "delay": 0, "accounts": {"u": {"on": True}}}}
        self.store.data["wide"] = {"u": {"tongtian_hire": {"on": False, "record": 5, "options": {"tongtian_hire": {"kind": 2}}}}}
        with mock.patch.object(self.win, "_launch") as launch:
            self.win._tick_timers()
        account = launch.call_args.args[0][0]
        self.assertEqual(account.config.record_index, 4)
        self.assertEqual(account.tasks, ("tongtian_hire",))
        self.assertEqual(account.options["tongtian_hire"], {"kind": 2})

    def test_world_boss_one_shot_toggle_resets_only_after_final_result(self):
        acc = self.store.accounts[0]
        cfg = self.store.wide_cfg("u", "world_boss", self.win.wide["world_boss"])
        cfg.update(record=2, options={"world_boss": {"levels": [960101], "skip_gold": True, "mode": "mid"}})
        [item] = self.store.wide_accounts([acc], self.win.wide, self.win._cookie_saver, "world_boss")

        self.win._on_result((item, core.TaskResult("world_boss", core.PROGRESS, "检查中")))
        self.assertTrue(cfg["options"]["world_boss"]["skip_gold"])
        self.win._on_result((item, core.TaskResult("world_boss", core.SUBMITTED, "完成")))

        self.assertEqual(cfg["options"]["world_boss"], {
            "levels": [960101], "skip_gold": False, "mode": "mid",
        })
        persisted = store.Store(self.store.path)
        self.assertFalse(persisted.wide_options("u", ["world_boss"])["world_boss"]["skip_gold"])

    def test_results_and_pause_find_save_by_login_even_if_label_changes(self):
        """结果写回、断点按执行项的登录名 + 存档找：执行中改了备注名、备注名带“ · 账号级”都写对；日志显示名只去掉账号级那一段。"""
        acc = self.store.accounts[0]
        cfg = self.store.wide_cfg("u", "world_boss", self.win.wide["world_boss"])
        cfg.update(record=3, options={"world_boss": {"levels": [960101], "skip_gold": True, "mode": "mid"}})
        self.store.write_account(acc, {"name": "甲 · 账号级"})
        [wide] = self.store.wide_accounts([acc], self.win.wide, self.win._cookie_saver, "world_boss")
        plain = self.store.to_account(acc, None, 2)
        self.assertEqual((wide.key, plain.key), (("u", 3, True), ("u", 2, False)))
        self.assertEqual((rules.shown_name(wide), rules.shown_name(plain)), ("甲 · 账号级 · 存档 3", "甲 · 账号级 · 存档 2"))
        self.store.write_account(acc, {"name": "改过的名字"})  # 执行中改备注名
        with mock.patch.object(self.win.table, "put") as put:
            self.win._on_result((wide, core.TaskResult("world_boss", core.SUBMITTED, "完成")))
            self.win._on_result((plain, core.TaskResult("garden", core.SUBMITTED, "读到了", profile={"seen": 1})))
        self.assertFalse(cfg["options"]["world_boss"]["skip_gold"])  # 账号级的一次性开关照样关上
        self.assertEqual(self.store.save_view(acc, 2)["profile"]["seen"], 1)
        self.assertEqual([c.args[0] for c in put.call_args_list], ["甲 · 账号级 · 存档 3", "甲 · 账号级 · 存档 2"])  # 显示的是开始时的名字
        with mock.patch.object(events, "notice"):
            self.win._on_paused(({plain.key: ["garden"]}, []))
        self.assertEqual(self.store.save_view(acc, 2)["resume"], ["garden"])

    def test_kicked_unsure_is_marked_and_asked_before_resume(self):
        """被顶号时没等到结果的那一项：断点里标结果未知；点“继续”先问，选“跳过它们”就划掉它（连同进度），其余照常接着做。"""
        acc = self.store.accounts[0]
        plain = self.store.to_account(acc, None, 2)
        with mock.patch.object(events, "notice"):
            self.win._on_paused(({plain.key: ["garden", "dungeon_main"]}, [(plain.key, "garden")]))
        self.store.add_progress(acc, 2, "garden", {"n": 1})
        self.assertEqual(self.store.unsure_items(), [(acc, 2, "garden")])
        for redo, left in ((False, ("dungeon_main",)), (True, ("garden", "dungeon_main"))):
            with mock.patch("zmxy.mainwin.running.ask_confirm", return_value=redo) as ask,                     mock.patch.object(self.win, "_launch") as launch:
                self.win.resume()
            self.assertIn("存档 2", ask.call_args.args[2])
            [account] = launch.call_args.args[0]
            self.assertEqual(account.tasks, left)
            self.assertFalse(self.store.has_resume())
            self.win._on_paused(({plain.key: ["garden", "dungeon_main"]}, [(plain.key, "garden")]))

    def _arm_global(self, item):
        from zmxy import globalcfg, servertime
        self.store.data["global"] = {}
        globalcfg.section(self.store, item).update(on=True, at=servertime.clock().strftime("%H:%M"))
        return globalcfg

    def test_alliance_uses_page_slot(self):
        """联盟贡献定时只选账号，存档用页面“其他”里它自己选的。"""
        globalcfg = self._arm_global("alliance")
        self.store.data["wide"] = {"u": {"alliance": {"on": False, "record": 7}}}  # 页面开关不管，存档用它的
        globalcfg.entry(self.store, "alliance", "u")["on"] = True
        with mock.patch.object(self.win, "_launch") as launch:
            self.win._tick_timers()
            self.win._tick_timers()  # 同一分钟再看：不重跑
        self.assertEqual(launch.call_count, 1)
        [account] = launch.call_args.args[0]
        self.assertEqual((account.tasks, account.config.record_index), (("alliance",), 6))
        self.assertIn("定时「联盟贡献」", launch.call_args.args[1])

    def _clock(self, h, m):
        """可以往后拨的服务器时间：self.now。"""
        from zmxy import servertime
        self.now = datetime(2026, 11, 10, h, m)
        self.enterContext(mock.patch.object(servertime, "clock", side_effect=lambda *a: self.now))

    NET_FAIL = "登录/进入角色失败：连接 4399 平台失败（网络/证书）：平台 token 请求失败"

    def net_back(self):
        """登录因网络失败后，“联网了”的判断作废（重试前要先等网络通）；这里当作网络又通了。"""
        self.assertEqual(self.win._net_ok_until, 0.0)
        self.win._net_ok_until = float("inf")

    def test_clock_item_network_failure_retries_same_day(self):
        """2026-11-16 00:15 联盟贡献连不上 4399：原来按时刻的定时项不重试，当天就没做。现在过 5 分钟再试，再失败往后排。"""
        from datetime import timedelta
        self._clock(0, 15)
        globalcfg = self._arm_global("alliance")
        self.store.data["wide"] = {"u": {"alliance": {"on": False, "record": 7}}}
        globalcfg.entry(self.store, "alliance", "u")["on"] = True
        with mock.patch.object(self.win, "_launch") as launch:
            self.win._tick_timers()
            [item] = launch.call_args.args[0]
            self.win.timed_names.add(item.key)
            self.win._on_result((item, core.TaskResult("login", core.ERROR, self.NET_FAIL)))
            self.win.timed_names.discard(item.key)
            self.assertIn("00:20 再试（第 1 次）", self.log.read_text(encoding="utf-8"))
            self.now += timedelta(minutes=5)
            with mock.patch.object(self.win, "_net_ready", return_value=False):  # 网络还没恢复：到点了也先不登录
                self.win._tick_timers()
            self.assertEqual(launch.call_count, 1)
            self.assertTrue(self.win.timer_queue)
            self.win.timer_queue = []
            self.now -= timedelta(minutes=5)
            globalcfg.section(self.store, "alliance")["retry"][globalcfg.retry_key("u", None)]["at"] = "2026-11-10 00:20"
            self.net_back()
            self.now += timedelta(minutes=4)
            self.win._tick_timers()
            self.assertEqual(launch.call_count, 1)  # 还没到
            self.now += timedelta(minutes=1)
            self.win._tick_timers()
            self.assertEqual(launch.call_count, 2)
            [again] = launch.call_args.args[0]
            self.assertEqual((again.tasks, again.config.record_index), (("alliance",), 6))
            self.win.timed_names.add(again.key)
            self.win._on_result((again, core.TaskResult("login", core.ERROR, self.NET_FAIL)))
            self.assertIn("00:35 再试（第 2 次）", self.log.read_text(encoding="utf-8"))
            self.net_back()
            self.now += timedelta(minutes=30)
            self.win._tick_timers()
            self.win._tick_timers()  # 用掉了：同一次不重复
        self.assertEqual(launch.call_count, 3)

    def test_daily_retry_redoes_only_the_failed_save(self):
        """“日常和活动”：存档 3 登录连不上，重试只做存档 3，不再做账号级部分和别的存档。"""
        from datetime import timedelta
        self._clock(12, 0)
        globalcfg = self._arm_global(globalcfg_mod().DAILY)
        saves = self.store.accounts[0]["saves"]
        saves["1"] = {"tasks": ["wish_pool"]}
        saves["3"] = {"tasks": ["wish_pool", "growth_road"]}
        self.store.data["wide"] = {"u": {"vip_gift": {"on": True, "record": 2}}}
        globalcfg.entry(self.store, globalcfg.DAILY, "u")["slots"] = [1, 3]
        with mock.patch.object(self.win, "_launch") as launch:
            self.win._tick_timers()
            first = launch.call_args.args[0]
            self.assertEqual([a.config.record_index + 1 for a in first], [2, 1, 3])
            failed = next(a for a in first if a.config.record_index == 2)
            self.win.timed_names.update(a.key for a in first)
            self.win._on_result((failed, core.TaskResult("login", core.ERROR, self.NET_FAIL)))
            self.win.timed_names.clear()
            self.assertIn("存档 3", self.log.read_text(encoding="utf-8").splitlines()[-1])
            self.net_back()
            self.now += timedelta(minutes=5)
            self.win._tick_timers()
        self.assertEqual(launch.call_count, 2)
        self.assertEqual([(a.config.record_index + 1, a.tasks) for a in launch.call_args.args[0]], [(3, ("wish_pool", "growth_road"))])

    def test_daily_retry_of_account_level_part(self):
        from datetime import timedelta
        self._clock(12, 0)
        globalcfg = self._arm_global(globalcfg_mod().DAILY)
        self.store.accounts[0]["saves"]["1"] = {"tasks": ["wish_pool"]}
        self.store.data["wide"] = {"u": {"vip_gift": {"on": True, "record": 2}}}
        globalcfg.entry(self.store, globalcfg.DAILY, "u")["slots"] = [1]
        with mock.patch.object(self.win, "_launch") as launch:
            self.win._tick_timers()
            wide = next(a for a in launch.call_args.args[0] if a.tasks == ("vip_gift",))
            self.win.timed_names.add(wide.key)
            self.win._on_result((wide, core.TaskResult("login", core.ERROR, self.NET_FAIL)))
            self.win.timed_names.clear()
            self.net_back()
            self.now += timedelta(minutes=5)
            self.win._tick_timers()
        self.assertEqual([a.tasks for a in launch.call_args.args[0]], [("vip_gift",)])

    def test_clock_retry_does_not_cross_midnight(self):
        globalcfg = globalcfg_mod()
        self.store.data["global"] = {}
        self.assertEqual(globalcfg.schedule_retry(self.store, "alliance", "u#", datetime(2026, 11, 10, 23, 50)), "23:55")
        self.assertEqual(globalcfg.schedule_retry(self.store, "alliance", "u#", datetime(2026, 11, 10, 23, 55)), None)  # 第 2 次要 15 分钟，跨天
        self.assertIsNone(globalcfg.section(self.store, "alliance")["retry"]["u#"]["at"])  # 留着“今天不再约”的记录
        self.assertIsNone(globalcfg.schedule_retry(self.store, "alliance", "u#", datetime(2026, 11, 10, 23, 56)))
        times = [globalcfg.schedule_retry(self.store, "alliance", "u#", datetime(2026, 11, 11, 1, 0)) for _ in range(6)]
        self.assertEqual(times, ["01:05", "01:15", "01:30", "02:00", "03:00", None])  # 5 次用完

    def test_weekly_auto_config_network_failure_retries_that_save(self):
        from datetime import timedelta
        from zmxy import protocol
        self._clock(6, 0)
        globalcfg = self._arm_global(globalcfg_mod().WEEKLY)
        globalcfg.section(self.store, globalcfg.WEEKLY)["weekdays"] = list(range(7))
        globalcfg.entry(self.store, globalcfg.WEEKLY, "u")["slots"] = [2]
        with mock.patch.object(core, "read_auto", side_effect=protocol.AuthTransportError("平台 token 请求失败")), \
                mock.patch.object(self.win, "_work"):
            self.win._tick_timers()
            self.drain()
        retry = globalcfg.section(self.store, globalcfg.WEEKLY)["retry"]
        self.assertEqual(retry[globalcfg.retry_key("u", 2)]["n"], 1, self.log.read_text(encoding="utf-8"))
        self.net_back()
        self.now += timedelta(minutes=5)
        with mock.patch.object(core, "read_auto", return_value={}) as reader, mock.patch.object(self.win, "_work"):
            self.win._tick_timers()
            self.drain()
        self.assertEqual(reader.call_count, 1)

    def test_daily_runs_page_ticks_of_picked_saves(self):
        """“日常和活动”：选中的存档做它在日常 / 活动页勾选的；周常、有自己定时项的任务、联盟贡献定时接管的跳过；账号级任务每账号一次。"""
        globalcfg = self._arm_global(globalcfg_mod().DAILY)
        saves = self.store.accounts[0]["saves"]
        saves["1"] = {"tasks": ["fulushou", "pvp_match", "ancient_wilderness"], "options": {"fulushou": {"levels": [1]}}}
        saves["3"] = {"tasks": ["growth_road", "wish_pool", "fulushou"]}  # 福禄寿没选关：不做（规则 1）
        saves["4"] = {"tasks": ["mystery_shop"]}  # 没选
        self.store.data["wide"] = {"u": {"vip_gift": {"on": True, "record": 2}, "world_boss": {"on": True, "record": 2},
                                         "alliance": {"on": True, "record": 2}}}
        globalcfg.entry(self.store, globalcfg.DAILY, "u")["slots"] = [1, 3, 5]  # 5 没勾选任务
        globalcfg.section(self.store, "alliance").update(on=True, at="00:00")
        globalcfg.entry(self.store, "alliance", "u")["on"] = True  # 联盟贡献归它自己的定时
        with mock.patch.object(self.win, "_launch") as launch:
            self.win._tick_timers()
        [call] = launch.call_args_list  # 同时到点的合成一次；联盟贡献只做一遍
        self.assertEqual([(a.config.record_index + 1, a.tasks) for a in call.args[0]],
                         [(2, ("vip_gift", "alliance")), (1, ("fulushou",)), (3, ("growth_road", "wish_pool"))])
        self.assertEqual(self.win.timer_queue, [])

    # ---- 同时到点的合成一次执行
    def _arm_together(self):
        """日常和活动（存档 1、2）、联盟贡献（账号级，存档 2）、上古蛮荒（存档 2、3）同时到点。"""
        self._at(12, 0)
        globalcfg = self._arm_global(globalcfg_mod().DAILY)
        level = self.win.specs["ancient_wilderness"].choices.items()[0][0]
        saves = self.store.accounts[0]["saves"]
        saves["1"] = {"tasks": ["wish_pool"]}
        saves["2"] = {"tasks": ["wish_pool"], "options": {"ancient_wilderness": {"levels": [level], "times": 9}}}
        saves["3"] = {"options": {"ancient_wilderness": {"levels": [level]}}}
        self.store.data["wide"] = {"u": {"vip_gift": {"on": True, "record": 2}, "alliance": {"on": True, "record": 2}}}
        for item, slots in ((globalcfg.DAILY, [1, 2]), (globalcfg.ANCIENT, [2, 3])):
            globalcfg.section(self.store, item).update(on=True, at="00:00", growth=False)
            globalcfg.entry(self.store, item, "u")["slots"] = slots
        globalcfg.section(self.store, globalcfg.ALLIANCE).update(on=True, at="00:00")
        globalcfg.entry(self.store, globalcfg.ALLIANCE, "u")["on"] = True
        return globalcfg

    def _run_together(self, results, press_stop=False):
        """跑一次合并执行：results(执行项) → 它的结果（空 = 没轮到这一项）。返回这次的执行项。"""
        ran = []

        def execute(items, *, emit, stop, **_):
            ran.append(items)
            out = {item.key: got for item in items if (got := results(item))}
            for item in items:
                for r in out.get(item.key, ()):
                    emit(item, r)
            if press_stop:
                stop.set()
            return out
        with mock.patch.object(core, "run_batch", side_effect=execute):
            self.win._tick_timers()
            self.drain()
        [items] = ran
        return items

    @staticmethod
    def _all_done(item):
        return [core.TaskResult(t, core.SUBMITTED, "好了") for t in item.tasks]

    def test_timers_due_together_log_in_once_per_save(self):
        globalcfg = self._arm_together()
        items = self._run_together(self._all_done)
        self.assertEqual([(a.slot, a.wide, a.tasks) for a in items],
                         [(2, True, ("vip_gift", "alliance")), (1, False, ("wish_pool",)), (2, False, ("wish_pool", "ancient_wilderness")),
                          (3, False, ("ancient_wilderness",))])
        self.assertEqual(len({a.key for a in items}), len(items))
        self.assertEqual([(a.options["ancient_wilderness"].get("plan"), "times" in a.options["ancient_wilderness"]) for a in items[2:]],
                         [("all", False)] * 2)  # 上古蛮荒照定时的规矩：次数进角后现算
        self.assertEqual((self.win.timer_queue, self.win.timed_left, self.win.timed_items), ([], {}, {}))
        self.assertEqual(self.store.data[self.win.PENDING], [])
        text = self.log.read_text(encoding="utf-8")
        self.assertIn(f"「{self.win._title(globalcfg.queue_id(globalcfg.ANCIENT))}」到点，和「{self.win._title(globalcfg.queue_id(globalcfg.DAILY))}」一起做", text)

    def test_joined_timers_not_reached_run_alone_after_an_interruption(self):
        """存档 2 日常里被中断：后面没轮到的上古蛮荒单独排队再做，不混进日常的断点；已经做过的联盟贡献不再排。"""
        globalcfg = self._arm_together()

        def results(item):
            return self._all_done(item) if item.wide or item.slot == 1 else [core.TaskResult("wish_pool", core.PAUSED, "被顶号")] if item.slot == 2 else []
        self._run_together(results)
        tid = globalcfg.queue_id(globalcfg.ANCIENT)
        self.assertEqual([(s, t) for _a, s, t in self.win.timer_queue], [(2, tid), (3, tid)])
        self.assertEqual([(a.slot, a.tasks) for a in self.store.resume_accounts(self.win.wide, lambda acc: None)], [(2, ("wish_pool",))])
        items = self._run_together(self._all_done)  # 单独做：还是每个存档一次登录
        self.assertEqual([(a.slot, a.tasks) for a in items], [(2, ("ancient_wilderness",)), (3, ("ancient_wilderness",))])
        self.assertEqual(self.win.timer_queue, [])

    def test_stop_holds_the_joined_timers_not_reached(self):
        """点停止：没轮到的先放着，点“继续”再做。"""
        globalcfg = self._arm_together()
        self._run_together(lambda item: self._all_done(item) if item.wide else [core.TaskResult(t, core.SKIPPED, "已被用户停止") for t in item.tasks] if item.slot == 2 else [],
                           press_stop=True)
        self.assertEqual(self.win.timer_queue, [])
        self.assertTrue(self.win._has_held())
        self.win._release_held()
        tid = globalcfg.queue_id(globalcfg.ANCIENT)
        self.assertEqual([(s, t) for _a, s, t in self.win.timer_queue], [(2, tid), (3, tid)])

    def test_crash_keeps_the_joined_timers_not_reached(self):
        """合并执行做到一半程序没了：没做完的跟着做的那几项仍记在“排队没开始”里，重开后接着做。"""
        globalcfg = self._arm_together()
        with mock.patch.object(self.win, "_launch"):
            self.win._tick_timers()
        rows = store.Store(self.store.path).data[self.win.PENDING]
        self.assertEqual({(r["slot"], r["tid"]) for r in rows},
                         {(globalcfg.WIDE_SLOT, globalcfg.queue_id(globalcfg.ALLIANCE)), (2, globalcfg.queue_id(globalcfg.ANCIENT)), (3, globalcfg.queue_id(globalcfg.ANCIENT))})

    def test_joined_login_failure_retries_every_timer_of_that_save(self):
        globalcfg = self._arm_together()
        fail = core.TaskResult("login", core.ERROR, "登录/进入角色失败：连接游戏服务器失败（网络）：timed out")
        self._run_together(lambda item: [fail] if item.slot == 2 and not item.wide else self._all_done(item))
        key = globalcfg.retry_key("u", 2)
        self.assertEqual([(globalcfg.section(self.store, item).get("retry") or {}).get(key, {}).get("n") for item in (globalcfg.DAILY, globalcfg.ANCIENT)], [1, 1])
        self.assertEqual(self.win.timer_queue, [])  # 约了重试，不另外排队

    def test_weekly_reads_counts_then_runs(self):
        """“周常”：选中的星期到点，先自动配置（只读），再执行次数大于 0 的；读到的次数存回存档；世界Boss有自己的定时项，不在这里做。"""
        globalcfg = self._arm_global(globalcfg_mod().WEEKLY)
        globalcfg.section(self.store, globalcfg.WEEKLY)["weekdays"] = list(range(7))
        globalcfg.entry(self.store, globalcfg.WEEKLY, "u")["slots"] = [2]
        self.store.accounts[0]["saves"]["2"]["options"].update(demon_tower={"levels": [1]}, fairy_flag_shop={"shop_ids": [1]},
                                                                 ancient_wilderness={"levels": []})  # 上古蛮荒没选关：读到次数也不做
        self.store.accounts[0]["saves"]["2"]["weekly"] = ["ancient_wilderness", "demon_tower", "fairy_flag_shop", "star_maze"]  # 限时抢购没打开
        read = {"ancient_wilderness": 4, "demon_tower": 3, "star_maze": 0, last_rewards.ID: ("已领", False, {}, 1)}
        with mock.patch.object(core, "read_auto", return_value=read) as reader, mock.patch.object(self.win, "_work") as work:
            self.win._tick_timers()
            self.drain()
        reader.assert_called_once()
        self.assertNotIn(boss_raid.WORLD_ID, [s.id for s in reader.call_args.args[1]])
        self.assertFalse(reader.call_args.args[2])  # 没开按养成周：不留次数
        [accounts] = [c.args[0] for c in work.call_args_list]
        self.assertEqual([(a.config.record_index + 1, a.tasks) for a in accounts],
                         [(1, ("speed_develop_gift",)), (2, ("demon_tower", "fairy_flag_shop"))])  # 两个商店没有次数框，照手动规则每次都去；账号级养成福利在选的存档 1
        self.assertEqual(accounts[1].options["demon_tower"]["times"], 3)
        self.assertEqual(self.store.accounts[0]["saves"]["2"]["options"]["star_maze"]["times"], 0)

    def test_weekly_runs_on_the_login_that_read_the_counts(self):
        """读次数和执行共用登录：最先要执行的存档（账号级养成福利在存档 1）放到最后读，读完不下线接着做。"""
        globalcfg = self._arm_global(globalcfg_mod().WEEKLY)
        globalcfg.section(self.store, globalcfg.WEEKLY)["weekdays"] = list(range(7))
        globalcfg.entry(self.store, globalcfg.WEEKLY, "u")["slots"] = [1, 2]
        with mock.patch.object(core, "read_auto", return_value={}) as reader, mock.patch.object(self.win, "_work") as work:
            self.win._tick_timers()
            self.drain()
        self.assertEqual([c.args[0].slot for c in reader.call_args_list], [2, 1])
        [(accounts, _stop, door)] = [c.args for c in work.call_args_list]
        self.assertEqual(accounts[0].slot, 1)
        self.assertEqual({c.kwargs["door"] for c in reader.call_args_list}, {door})

    def _at(self, h, m):
        from zmxy import servertime
        self.enterContext(mock.patch.object(servertime, "clock", return_value=datetime(2026, 11, 10, h, m)))

    def _arm_weekly_growth(self):
        globalcfg = self._arm_global(globalcfg_mod().WEEKLY)
        cfg = globalcfg.section(self.store, globalcfg.WEEKLY)
        cfg.update(growth=True, weekdays=[1], at="00:00")
        globalcfg.entry(self.store, globalcfg.WEEKLY, "u")["slots"] = [2]
        return globalcfg

    def test_weekly_growth_before_8_does_not_check_yet(self):
        """按养成周：新的养成周照表开始了、游戏还没更新，8 点以前不去看线上版本，约到 8 点。"""
        from zmxy import online
        self._at(0, 15)
        globalcfg = self._arm_weekly_growth()
        with mock.patch.object(globalcfg, "waiting_update", return_value=True), \
                mock.patch.object(online, "growth_week") as week, mock.patch.object(self.win, "_spawn") as spawn:
            self.win._tick_timers()
        week.assert_not_called()
        spawn.assert_not_called()
        check = globalcfg.section(store.Store(self.store.path), globalcfg.WEEKLY)["check"]
        self.assertEqual(check["at"], 8 * 60)
        self.assertIn("08:00 起每 30 分钟看一次", self.log.read_text(encoding="utf-8"))

    def test_weekly_growth_waits_for_update_then_runs(self):
        from zmxy import netcheck, online
        self._at(10, 0)
        globalcfg = self._arm_weekly_growth()
        self.enterContext(mock.patch.object(netcheck, "reachable", return_value=True))
        with mock.patch.object(globalcfg, "waiting_update", return_value=True), mock.patch.object(online, "growth_week", return_value=4), \
                mock.patch.object(self.win, "_spawn") as spawn:
            self.win._tick_timers()
            self.drain_growth()
        spawn.assert_not_called()
        self.assertIn("check", globalcfg.section(store.Store(self.store.path), globalcfg.WEEKLY))  # 关掉程序后台也能接着看
        with mock.patch.object(globalcfg, "waiting_update", side_effect=[True, False]), mock.patch.object(online, "growth_week", return_value=1), \
                mock.patch.object(self.win, "_spawn") as spawn:
            globalcfg.section(self.store, globalcfg.WEEKLY)["check"]["at"] = 0  # 约好的时间到了
            self.win._tick_timers()
            self.drain_growth()
        spawn.assert_called_once()  # 更新了：周常照常开始

    def drain_growth(self):
        end = time.monotonic() + 3
        while time.monotonic() < end:
            try:
                kind, data = self.win.events.get(timeout=0.02)
            except queue.Empty:
                continue
            getattr(self.win, f"_on_{kind}")(data)
            if kind == "growth_check":
                return
        self.fail("没有等到更新检查的结果")

    def test_waits_for_network_before_catching_up(self):
        """开机刚登录还没联网：到点的先留着，不去登录；联网后再做。"""
        from zmxy import netcheck
        self.win._net_ok_until = 0.0
        with mock.patch.object(netcheck, "reachable", return_value=False), mock.patch.object(self.win, "_launch") as launch:
            self.win._tick_timers()
            self.drain_net()
        launch.assert_not_called()
        self.assertEqual(len(self.win.timer_queue), 1)
        self.assertIn("没联网", self.log.read_text(encoding="utf-8"))
        self.win._net_checked = -1e9  # 不等 15 秒
        with mock.patch.object(netcheck, "reachable", return_value=True), mock.patch.object(self.win, "_launch") as launch:
            self.win._tick_timers()
            self.drain_net()
        self.assertEqual(launch.call_args.args[0][0].tasks, ("pvp_match",))
        self.assertEqual(self.win.timer_queue, [])
        self.assertIn("网络已连上", self.log.read_text(encoding="utf-8"))

    def test_gives_up_after_long_offline(self):
        self.win._net_ok_until = 0.0
        self.win.timer_queue = [(self.store.accounts[0], 2, "garden")]
        self.win._net_wait_since = time.monotonic() - 3601
        with mock.patch.object(self.win, "_launch") as launch:
            self.win._tick_timers()
        launch.assert_not_called()
        self.assertEqual(self.win.timer_queue, [])
        self.assertIn("网络一直没连上", self.log.read_text(encoding="utf-8"))

    def test_sleep_does_not_count_as_waiting_for_network(self):
        """电脑睡了 3 小时醒来：等网络从醒来重新算，不当场放弃（2026-12-05 世界Boss就这样没做）。"""
        self.win._net_ok_until = 0.0
        self.win.timer_queue = [(self.store.accounts[0], 2, "garden")]
        self.win._net_wait_since = time.monotonic() - 3 * 3600
        self.win._net_seen = time.monotonic() - 3 * 3600 + 30  # 睡前最后一次看网络
        self.win._net_checked = time.monotonic()  # 不真去查
        with mock.patch.object(self.win, "_launch") as launch:
            self.win._tick_timers()
        launch.assert_not_called()
        self.assertIn((self.store.accounts[0], 2, "garden"), self.win.timer_queue)  # 还在等
        self.assertNotIn("网络一直没连上", self.log.read_text(encoding="utf-8") if self.log.exists() else "")

    def test_clock_item_retries_later_after_long_offline(self):
        globalcfg = self._arm_global("alliance")
        globalcfg.entry(self.store, "alliance", "u")["on"] = True
        self.win._net_ok_until = 0.0
        self.win._net_wait_since = time.monotonic() - 3601
        with mock.patch.object(self.win, "_launch") as launch:
            self.win._tick_timers()  # 到点、但网络等太久：放弃这一轮
        launch.assert_not_called()
        self.assertIn("之后再试", self.log.read_text(encoding="utf-8"))
        self.assertEqual(globalcfg.due(store.Store(self.store.path)), ["alliance"])  # 没算今天到过点

    def drain_net(self):
        end = time.monotonic() + 3
        while time.monotonic() < end:
            try:
                kind, data = self.win.events.get(timeout=0.02)
            except queue.Empty:
                continue
            getattr(self.win, f"_on_{kind}")(data)
            if kind == "net":
                return
        self.fail("没有等到联网检查的结果")

    def test_busy_account_waits_and_other_account_can_start(self):
        self.store.accounts.append({"username": "v", "name": "另一个账号", "saves": {"1": {}}})
        self.store.data["global"]["pvp_match"]["accounts"]["v"] = {"slots": [1]}
        with mock.patch.object(self.win, "_busy", side_effect=lambda user: user == "u"), \
                mock.patch.object(core, "hosting", return_value=None), mock.patch.object(self.win, "_launch") as launch:
            self.win._tick_timers()
        self.assertEqual(len(self.win.timer_queue), 1)
        self.assertEqual(launch.call_args.args[0][0].config.username, "v")
        with mock.patch.object(self.win, "_busy", return_value=False), mock.patch.object(self.win, "_launch") as launch:
            self.win._tick_timers()
        self.assertEqual(launch.call_args.args[0][0].config.username, "u")
        self.assertEqual(self.win.timer_queue, [])

    def reopen(self):
        """模拟程序闪退后重开：从设置文件读一份新的。"""
        fresh = store.Store(self.store.path)
        with mock.patch.object(gui, "Store", return_value=fresh):
            win = gui.App(background=True)
        win._timer.stop()
        win._net_ok_until = float("inf")
        self.addCleanup(close_window, win)
        return fresh, win

    def test_queued_timer_survives_crash_and_runs_after_restart(self):
        """2026-11-20：报名排在同账号的日常后面，程序闪退，队列丢了、这一届再也没报。现在排队的存进设置，重开后接着做。"""
        with mock.patch.object(self.win, "_busy", return_value=True), mock.patch.object(self.win, "_launch") as launch:
            self.win._tick_timers()
        launch.assert_not_called()
        self.assertEqual(len(self.win.timer_queue), 1)
        fresh, win = self.reopen()  # 闪退：内存里的队列没了，设置里“已到点”还记着
        self.assertEqual(globalcfg_mod().due(fresh), [])
        with mock.patch.object(win, "_launch") as launch:
            win._tick_timers()
        self.assertEqual(launch.call_args.args[0][0].tasks, ("pvp_match",))
        self.assertEqual(win.timer_queue, [])
        self.assertEqual(store.Store(self.store.path).data["timer_pending"], [])  # 开始了就从设置里去掉
        self.assertIn("接着做", self.log.read_text(encoding="utf-8"))

    def test_next_queued_timer_starts_as_soon_as_the_account_is_free(self):
        """同账号前一项一结束就接着做排队的，不等 5 秒一次的检查。"""
        job = Job(frozenset({self.store.accounts[0]["username"]}), None, frozenset())
        self.win.jobs.append(job)
        with mock.patch.object(self.win, "_launch") as launch:
            self.win._pump()  # 到点了，账号正忙：排队
            launch.assert_not_called()
            self.assertEqual(len(self.win.timer_queue), 1)
            self.win.events.put(("jobdone", job))
            self.win._pump()
        self.assertEqual(launch.call_args.args[0][0].tasks, ("pvp_match",))
        self.assertEqual(self.win.timer_queue, [])

    def test_pending_from_a_finished_period_is_dropped(self):
        with mock.patch.object(self.win, "_busy", return_value=True), mock.patch.object(self.win, "_launch"):
            self.win._tick_timers()
        saved = store.Store(self.store.path)
        saved.data["timer_pending"][0]["period"] = "2000-01-01#0"  # 那一场早过了
        saved.save()
        _fresh, win = self.reopen()
        with mock.patch.object(win, "_launch") as launch:
            win._tick_timers()
        launch.assert_not_called()
        self.assertEqual(win.timer_queue, [])

    def test_background_captcha_returns_immediately_and_pause_does_not_open_dialog(self):
        self.assertIsNone(self.win._ask_captcha(b"image"))
        self.assertTrue(self.win.events.empty())
        with mock.patch.object(events, "notice") as notice:
            self.win._on_paused(({}, []))
        notice.assert_not_called()

    def test_closing_window_keeps_queued_timer_alive(self):
        self.win.background = False
        self.win.timer_queue.append((self.store.accounts[0], 2, "garden"))
        self.win.show()
        self.win.close()
        self.assertTrue(self.win.background)
        self.assertFalse(self.win.isVisible())
        self.assertFalse(self.app.quitOnLastWindowClosed())

    def test_idle_background_instance_exits_after_queue_is_empty(self):
        self.win._timer_checked = time.monotonic()
        with mock.patch.object(self.win, "_tick_timers"), mock.patch.object(self.app, "quit") as quit_:
            self.win._pump()
        quit_.assert_called_once_with()

    def test_background_instance_waits_for_script_export_before_exiting(self):
        """2026-12-22：后台定时几秒就退出，导出被打断 5 次，新版脚本一直没有。"""
        from zmxy import scriptsync
        self.win._timer_checked = time.monotonic()
        with mock.patch.object(self.win, "_tick_timers"), mock.patch.object(self.app, "quit") as quit_, \
                mock.patch.object(scriptsync, "exporting", return_value=True) as exporting:
            self.win._pump()
            quit_.assert_not_called()
            exporting.return_value = False
            self.win._pump()
        quit_.assert_called_once_with()

    def test_modal_dialog_in_event_handler_does_not_block_later_events(self):
        """事件处理里弹模态框（如 UID 资料弹窗）时，后面的事件（执行结束等）照常处理；之前弹窗不关，命令行的 run 一直等不到结束。"""
        from PySide6.QtWidgets import QDialog
        seen, timeout = [], []
        dlg = QDialog(self.win)

        def first(_data):
            seen.append("first")
            QTimer.singleShot(3000, dlg, lambda: (timeout.append(True), dlg.reject()))  # 兜底：卡住了也别让测试挂死
            dlg.exec()

        def second(_data):
            seen.append("second")
            dlg.accept()  # 第二个事件在弹窗开着时处理到了：关掉弹窗

        self.win._on_probe1, self.win._on_probe2 = first, second
        self.win.events.put(("probe1", None))
        self.win.events.put(("probe2", None))
        self.win._timer_checked = time.monotonic()
        with mock.patch.object(self.win, "_tick_timers"), mock.patch.object(self.app, "quit"):
            self.win._timer.start(20)
            end = time.monotonic() + 5
            while "first" not in seen and time.monotonic() < end:
                self.app.processEvents()
            self.win._timer.stop()
        self.assertEqual(seen, ["first", "second"])
        self.assertEqual(timeout, [])

    def test_registration_failure_is_visible_and_is_not_claimed_as_enabled(self):
        self.win._system_timers = True
        with mock.patch.object(scheduling, "register", side_effect=OSError("拒绝访问")):
            self.win._sync_schedule()
            self.drain()
        self.win.show_global()  # 定时页顶上显示
        self.assertIn("登记失败", self.win.schedule_status.text())
        self.assertIn("关闭程序后无法执行", self.win.schedule_status.text())
        self.assertIn("拒绝访问", self.log.read_text(encoding="utf-8"))

    def test_background_still_requires_existing_license_without_activation_dialog(self):
        from zmxy import license, license_ui, tablesync
        with mock.patch.object(license, "default") as default, mock.patch.object(license_ui, "ensure_licensed") as ask, \
                mock.patch.object(tablesync, "sync_at_start") as sync:
            default.return_value.check.return_value = False
            gui._main_window(self.app, True, [], [], mock.Mock())
        ask.assert_not_called()
        sync.assert_not_called()
        self.assertIn("授权失效", self.log.read_text(encoding="utf-8"))


SEND_SHOW = """
import pathlib, sys
from PySide6.QtCore import QCoreApplication
from zmxy.instance import Instance
app = QCoreApplication([])
sys.exit(0 if Instance(pathlib.Path(sys.argv[1])).send("show") else 1)
"""


@unittest.skipIf(QApplication is None, "未安装 PySide6")
class InstanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def test_second_instance_cannot_take_lock_and_can_notify_first(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            first, second = Instance(path), Instance(path)
            received = []
            try:
                self.assertTrue(first.acquire())
                first.listen(received.append)
                self.assertFalse(second.acquire())
                # send 要等第一实例处理完才返回，而第一实例要在这里转事件循环：和真实场景一样放到另一个进程发
                self.app.processEvents()  # 先清掉前面界面测试留下的事件：第一轮要跑一两秒，send 只等对方 1 秒
                sender = subprocess.Popen([sys.executable, "-c", SEND_SHOW, str(path)], cwd=Path(__file__).parents[1])
                deadline = time.monotonic() + 15
                while sender.poll() is None and time.monotonic() < deadline:
                    self.app.processEvents()
                sender.kill()
                self.assertEqual(sender.wait(), 0)
                self.assertEqual(received, ["show"])
                first.close()
                self.assertTrue(second.acquire())
            finally:
                first.close()
                second.close()


if __name__ == "__main__":
    unittest.main()


def globalcfg_mod():
    from zmxy import globalcfg
    return globalcfg
