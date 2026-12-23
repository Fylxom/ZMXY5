"""要同时登录别的号的任务（师徒试炼的徒弟、狗卡轮转的各个号）按（登录名, 存档）找得到账号：
从哪里开始执行都带着，用到哪个才解密哪个，工作线程里找不动设置。全离线，账号都是假的。"""

import json
import os
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from tests.support import close_window
from zmxy import core, store
from zmxy.config import ConfigError

try:
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None
else:
    from zmxy import gui

TRIAL, STUDENT = "teacher_trial", "teacher_trial_student"


@unittest.skipIf(QApplication is None, "需要 PySide6")
class PeersTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = s = store.Store(Path(self.tmp.name) / "settings.json")
        picked = {"student": "u2|3", "times": 2}
        s.accounts[:] = [
            {"username": "u1", "name": "甲", "saves": {"1": {"tasks": ["double11_dog"], "weekly": [TRIAL, STUDENT],
                                                            "options": {TRIAL: dict(picked), STUDENT: dict(picked)}}}},
            {"username": "u2", "name": "乙"}, {"username": "u3", "name": "丙"}]
        for acc in s.accounts:
            s.set_secret(acc, "password", "pw-" + acc["username"])
            s.set_secret(acc, "cookie", "ck-" + acc["username"])
        s.data["dog_pool"] = {"members": [{"user": u, "slot": n, "hub": n == 1} for n, u in enumerate(("u1", "u2", "u3"), 1)]}
        self.win = gui.App(background=True, store=s)
        self.win._timer.stop()
        self.addCleanup(close_window, self.win)
        self.addCleanup(lambda: self.app.setQuitOnLastWindowClosed(True))
        self.a, self.b, self.c = s.accounts
        self.win.current, self.win.global_view = 0, False
        self.win.acc_slots["u1"] = 1
        self.win.on_select()
        self.works, self.launched = [], []  # 不开线程、不登录：记下要做的事和要执行的执行项
        for name, keep in (("_spawn", lambda work, *rest: self.works.append(work)), ("_launch", lambda accounts, *a, **k: self.launched.extend(accounts)),
                           ("_ctl_send", None), ("_ctl_end", None), ("_add_log", None)):
            self.enterContext(mock.patch.object(self.win, name, side_effect=keep))
        for name in ("running", "autoconfig"):  # 弹框会一直等人点：不该弹的弹了就直接失败
            self.enterContext(mock.patch(f"zmxy.mainwin.{name}.notice", side_effect=lambda *a: self.fail(f"弹框：{a[1:]}")))

    def find(self, account, user, slot):
        """像任务那样在工作线程里找；找的时候不动设置（主线程可能正在存盘）。"""
        before, out = json.dumps(self.store.data, sort_keys=True), []
        thread = threading.Thread(target=lambda: out.append(account.peers(user, slot)))
        thread.start()
        thread.join(5)
        self.assertEqual(json.dumps(self.store.data, sort_keys=True), before)
        return out[0]

    def check(self, account):
        """这个执行项找得到徒弟（乙的存档 3）和狗卡轮转的各个号，登录信息是对的。"""
        for user, slot in (("u2", 3), ("u1", 1), ("u2", 2), ("u3", 3)):
            config = self.find(account, user, slot).config
            self.assertEqual((config.username, config.record_index, config.password, config.cookie), (user, slot - 1, "pw-" + user, "ck-" + user))

    def read(self, *args, **_):
        """登录读次数的那一步（core.read_auto）换成假的：记下它拿到的执行项。"""
        self.launched.append(args[0])
        return {TRIAL: 2, STUDENT: 2}

    def weekly_timer(self):
        self.win._run_weekly_timed(self.a, [1])
        with mock.patch.object(self.win, "_work", side_effect=lambda accounts, *_: self.launched.extend(accounts)):
            self.works.pop()()

    def test_every_way_to_start_finds_the_other_accounts(self):
        win, line = self.win, {"account": "甲", "slot": 1, "wait": False}

        def resume(go):
            self.store.save_cfg(self.a, 1)["resume"] = [TRIAL, STUDENT]
            go()

        ways = {
            "点执行": (lambda: win.start(only=STUDENT), {STUDENT}),
            "点开始": (lambda: win.start(), {"double11_dog"}),
            "自动配置": (lambda: (win.auto_config(), self.works.pop()()), None),
            "自动配置并执行": (lambda: win._run_weekly_all(), {TRIAL, STUDENT}),
            "继续断点": (lambda: resume(win.resume), {TRIAL, STUDENT}),
            "单项定时": (lambda: win._run_timed(self.a, 1, TRIAL), {TRIAL}),
            "周常定时": (self.weekly_timer, {TRIAL, STUDENT}),
            "命令行 run": (lambda: win._ctl_run({**line, "task": STUDENT}, None), {STUDENT}),
            "命令行 start": (lambda: win._ctl_start({"accounts": ["甲"], "wait": False}, None), {"double11_dog"}),
            "命令行 resume": (lambda: resume(lambda: win._ctl_resume({"wait": False}, None)), {TRIAL, STUDENT}),
            "命令行 auto": (lambda: (win._ctl_auto(line, None), self.works.pop()()), None),
            "命令行 weekly": (lambda: win._ctl_weekly_go(("auto", "u1"), self.a, 1, {TRIAL: 2, STUDENT: 2}, False), {TRIAL, STUDENT}),
        }
        with mock.patch.object(core, "read_auto", side_effect=self.read), mock.patch("zmxy.mainwin.running.ask_confirm", return_value=True), \
                mock.patch("zmxy.mainwin.timers.timerlog"):
            for name, (go, tasks) in ways.items():
                with self.subTest(name):
                    self.launched.clear()
                    go()
                    self.assertTrue(self.launched)
                    if tasks is not None:
                        self.assertLessEqual(tasks, {t for a in self.launched for t in a.tasks})
                    for account in self.launched:
                        self.check(account)

    def test_other_accounts_are_not_decrypted_until_needed(self):
        """要执行的只有甲：别的账号一个都不解密、不建账号级记录；真去找乙才解密乙的。"""
        def owners():
            return {a["username"] for a in self.store.accounts for call in unseal.call_args_list if call.args[0] and call.args[0] in a.values()}

        self.store.data.pop("account_profiles", None)
        with mock.patch.object(store, "unseal", side_effect=store.unseal) as unseal:
            self.win.start(only="union_boss")
            self.assertEqual(unseal.call_count, 3)  # 密码、二级密码、Cookie
            self.assertEqual(owners(), {"u1"})
            self.assertEqual(set(self.store.data["account_profiles"]), {"u1"})
            unseal.reset_mock()
            self.assertEqual(self.find(self.launched[0], "u2", 3).config.password, "pw-u2")
            self.assertEqual(owners(), {"u2"})

    def test_task_inserted_into_a_running_one_finds_the_student(self):
        """执行途中插进来的师徒试炼：用的是正在进行的那次执行的 peers（那次执行本身没有师徒试炼）。"""
        seen = []

        def host(ctx):
            ctx.wait(1)
            return core.TaskResult("host", core.SUBMITTED)

        def idle(ctx, seconds, background=True):
            if core.hosting("u1") is not None and not seen:
                self.win.start(only=STUDENT)  # 宿主任务空等着（如等船）时用户点了“执行”：账号正忙，插进去
            return True

        def trial(ctx):
            with ctx.open_peer("u2", 3) as other:
                seen.append((other.config.username, other.config.record_index, other.config.password))
            return core.TaskResult(STUDENT, core.SUBMITTED)

        def connect(session, reuse=None):
            session._conn = mock.MagicMock()

        specs = {"host": core.TaskSpec("host", "host", host, hosts=True), STUDENT: core.TaskSpec(STUDENT, STUDENT, trial)}
        [running] = self.win._with_peers([replace(self.store.to_account(self.a, None, 1), tasks=("host",))])
        with mock.patch("zmxy.taskdef.load_tasks", return_value=specs), mock.patch.object(core.Session, "_connect", connect), \
                mock.patch("zmxy.core.TaskContext.sleep", idle), \
                mock.patch.object(self.win, "_busy", return_value=True):
            results = core.run_account(running)
        self.assertEqual([(r.task, r.status) for r in results], [(STUDENT, core.SUBMITTED), ("host", core.SUBMITTED)])
        self.assertEqual(seen, [("u2", 2, "pw-u2")])

    def test_broken_account_fails_only_when_logged_into(self):
        self.store.set_secret(self.c, "cookie", "a\nb")  # 坏了的 Cookie：换成登录配置时报错
        self.win.start(only=STUDENT)
        [account] = self.launched
        self.assertEqual(account.peers("u2", 3).config.username, "u2")
        with self.assertRaises(ConfigError):
            account.peers("u3", 1)

    def test_run_keeps_the_accounts_it_started_with(self):
        """执行途中改密码、删账号不影响这次；登录后的新 Cookie 记到设置里原来那个账号上。"""
        find = self.win._peers_ready()
        self.store.set_secret(self.b, "password", "changed")
        self.store.delete_account(self.c)
        self.assertEqual(find("u2", 3).config.password, "pw-u2")
        self.assertEqual(find("u3", 1).config.password, "pw-u3")
        while not self.win.events.empty():
            self.win.events.get_nowait()
        find("u2", 3).on_cookie("new")
        kind, (acc, cookie) = self.win.events.get_nowait()
        self.assertEqual((kind, cookie), ("cookie", "new"))
        self.assertIs(acc, self.b)

    def test_unknown_or_repeated_login(self):
        self.store.accounts.append({"username": "u2", "name": "重复"})
        find = self.win._peers_ready()
        self.assertEqual(find("u2", 8).name, "乙 · 存档 8")  # 同一登录名只认第一个条目
        for user, slot in (("nobody", 1), ("", 1), ("u2", 0), ("u2", 9)):
            self.assertIsNone(find(user, slot))


if __name__ == "__main__":
    unittest.main()
