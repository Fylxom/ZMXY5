"""本机控制接口：python -m zmxy.cli ↔ 主程序 mainwin/control/。全部离线（只连 127.0.0.1）。"""

import copy
import io
import json
import os
import queue
import re
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.support import close_window
from zmxy import core, cli, store, timerlog

try:
    from PySide6.QtWidgets import QApplication
except ImportError:  # pragma: no cover
    QApplication = None
else:
    from zmxy import gui


class ParseTests(unittest.TestCase):
    def test_values_are_json_when_possible(self):
        self.assertEqual(cli.parse_sets(["percent=8", "merge=true", "levels=[100011]", "name=李西城"]),
                         {"percent": 8, "merge": True, "levels": [100011], "name": "李西城"})
        with self.assertRaises(ValueError):
            cli.parse_sets(["percent"])

    def test_account_text_fields_are_sent_as_typed(self):
        """密码、备注名不能按 JSON 读：1e5 → 100000.0、1.50 → 1.5、true → True、null → 清空、带引号的被去引号。"""
        typed = ["password=1e5", "second_password=1.50", "name=true", "username=null"]
        with mock.patch.object(cli, "request", return_value=iter([{"result": "ok", "end": True}])) as req, mock.patch("sys.stdout"):
            cli.main(["account", "add", *typed])
        self.assertEqual(req.call_args.args[1]["set"], {"password": "1e5", "second_password": "1.50", "name": "true", "username": "null"})
        with mock.patch.object(cli, "request", return_value=iter([{"result": "ok", "end": True}])) as req, mock.patch("sys.stdout"):
            cli.main(["account", "edit", "账号1", 'password="ab"', "second_password="])
        self.assertEqual(req.call_args.args[1]["set"], {"password": '"ab"', "second_password": ""})
        self.assertEqual(cli.parse_sets(["times=3"]), {"times": 3})  # 别的命令照旧按 JSON 读

    def test_command_line_maps_to_requests(self):
        cases = [(["on", "账号1", "2", "联盟Boss"], "switch", {"account": "账号1", "slot": 2, "task": "联盟Boss", "on": True}),
                 (["run", "--no-wait", "账号1", "2", "union_boss", "percent=8"], "run",
                  {"account": "账号1", "slot": 2, "task": "union_boss", "set": {"percent": 8}, "wait": False}),
                 (["stop", "账号1", "--now"], "stop", {"account": "账号1", "now": True}),
                 (["timer", "run", "竞技场报名"], "timer", {"action": "run", "item": "竞技场报名"}),
                 (["start", "账号1", "--slot", "2"], "start", {"accounts": ["账号1"], "slots": [2], "wait": True}),
                 (["start"], "start", {"accounts": [], "slots": None, "wait": True}),
                 (["resume", "--no-wait"], "resume", {"wait": False}),
                 (["resume", "--drop-unsure"], "resume", {"unsure": "drop", "wait": True}),
                 (["weekly", "账号1", "2"], "auto", {"account": "账号1", "slot": 2, "run": True, "wait": True}),
                 (["boat", "账号1", "2", "--no-read"], "boat", {"account": "账号1", "slot": 2, "read": False}),
                 (["choices", "账号1", "2", "主线关卡", "--read"], "choices", {"account": "账号1", "slot": 2, "task": "主线关卡", "read": True}),
                 (["timer", "set", "周常", "at=07:30"], "timer", {"action": "set", "item": "周常", "set": {"at": "07:30"}}),
                 (["timer", "tick", "周常", "账号1", "2", "off"], "timer", {"action": "tick", "item": "周常", "account": "账号1", "slot": 2, "on": False}),
                 (["slot", "账号1", "2", "tidy=true"], "slotcfg", {"account": "账号1", "slot": 2, "set": {"tidy": True}}),
                 (["account", "reset", "账号1", "3", "--yes"], "account", {"action": "reset", "yes": True, "account": "账号1", "slot": 3}),
                 (["account", "add", "username=u2", "password=x"], "account", {"action": "add", "yes": False, "set": {"username": "u2", "password": "x"}}),
                 (["phone", "账号1"], "phone", {"accounts": ["账号1"]}),
                 (["phone", "--delete", "--yes"], "phone", {"action": "delete", "yes": True}),
                 (["update", "install", "--restart"], "update", {"action": "install", "restart": True}),
                 (["dogpool", "set", "账号1:2:hub", "账号2:1"], "dogpool", {"action": "set", "yes": False, "members": [
                     {"account": "账号1", "slot": 2, "hub": True}, {"account": "账号2", "slot": 1, "hub": False}]}),
                 (["dogpool", "export", "金狗=2", "--yes"], "dogpool", {"action": "export", "yes": True, "want": {"金狗": 2}}),
                 (["uid", "翅膀"], "uid", {"page": "翅膀"})]
        for argv, cmd, args in cases:
            with mock.patch.object(cli, "request", return_value=iter([{"result": "ok", "end": True}])) as req, \
                    mock.patch("sys.stdout"):
                self.assertEqual(cli.main(argv), 0)
            self.assertEqual(req.call_args.args, (cmd, args), argv)


    def test_every_command_is_documented(self):
        """新加的命令要写进 cli.py 开头的说明（就是 --help）和 skills/zmxy-cli/SKILL.md 的命令表；说明里也不能留着没有的命令。"""
        text = cli.__doc__.split("命令：", 1)[1]
        listed = {name for line in re.findall(r"^  (\w[\w|]*)", text, re.M) for name in line.split("|")}
        self.assertEqual(listed, {*cli.COMMANDS, "list"})
        skill = (Path(__file__).parents[1] / "skills/zmxy-cli/SKILL.md").read_text(encoding="utf-8")
        table = "\n".join(line for line in skill.splitlines() if line.startswith("| "))
        self.assertEqual([name for name in cli.COMMANDS if not re.search(rf"`{name}\b", table)], [])

    def test_bad_counts_and_unreadable_reply(self):
        """条数写错直接报错；主程序回的不是 JSON：回一条中文错误，不抛 Python 异常。"""
        for argv in (["timer", "log", "abc"], ["timer", "log", "0"], ["log", "0"]):
            with self.subTest(argv=argv), mock.patch.object(cli, "request") as req, mock.patch("sys.stderr"), self.assertRaises(SystemExit):
                cli.main(argv)
            req.assert_not_called()
        mine, theirs = socket.socketpair()
        theirs.sendall(b"not json\n")
        with mock.patch.object(cli, "connect", return_value=(mine, "t")):
            out = list(cli.request("status", {}, start=False, timeout=5))
        theirs.close()
        self.assertTrue(out[-1]["end"])
        self.assertIn("看不懂", out[-1]["error"])

    def test_raw_open_prints_json(self):
        with mock.patch.object(cli, "_connect", side_effect=cli.NotReachable("x")), mock.patch.object(cli, "running", return_value=False), \
                mock.patch.object(cli, "launch", return_value="已打开主程序窗口"), mock.patch("builtins.print") as said:
            self.assertEqual(cli.main(["--raw", "open"]), 0)
        self.assertEqual(json.loads(said.call_args.args[0]), {"result": "已打开主程序窗口", "end": True})


    def test_raw_output_has_no_control_characters(self):
        """昵称里藏的终端指令，--raw 也不能原样打出去；JSON 读回来还是原来的字。"""
        got = {"result": "昵\x9b31m称\x1b]0;x\x07\x7f", "end": True}
        with mock.patch.object(cli, "request", return_value=iter([got])), mock.patch("builtins.print") as said:
            self.assertEqual(cli.main(["--raw", "status"]), 0)
        line = said.call_args.args[0]
        self.assertNotRegex(line, r"[\x00-\x1f\x7f-\x9f]")
        self.assertEqual(json.loads(line), got)


class StartTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lock = Path(self.tmp.name) / "instance.lock"
        for target, value in (("zmxy.store.settings_path", Path(self.tmp.name) / "settings.json"),):
            patch = mock.patch(target, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(cli, "controller_path", return_value=Path(self.tmp.name) / "controller.json")
        patch.start()
        self.addCleanup(patch.stop)

    def test_running_follows_lock_pid(self):
        self.assertFalse(cli.running())
        self.lock.write_text(f"{os.getpid()}\npython\nhost\nx\n", encoding="utf-8")
        self.assertEqual(cli.running(), os.name == "nt")
        self.lock.write_text("999999999\npython\n", encoding="utf-8")
        self.assertFalse(cli.running())

    def test_names_cannot_send_commands_to_the_terminal(self):
        """昵称里藏的终端指令（这里是改剪贴板、改标题）打印前去掉；换行和制表符留着。"""
        name = "甲\x1b]52;c;ZXZpbA==\x07乙\x9b31m\r"
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            cli.human("uid", {"result": f"{name}\n\t第二行"})
            cli.human("accounts", {"accounts": [{"name": name, "saves": [1], "busy": False}]})
            cli.human("log", {"rows": [["10:00", name, name, "submitted", name]], "trails": [[["10:00", name]]]})
        self.assertEqual(set(re.findall(r"[\x00-\x1f\x7f-\x9f]", out.getvalue())), {"\n", "\t"})
        self.assertIn("甲]52;c;ZXZpbA==乙31m\n\t第二行", out.getvalue())

    def test_token_is_not_sent_to_whoever_took_over_the_port(self):
        """主程序崩溃后留下的端口可能已经是别的程序的：记的进程不在了就不连；正常退出时把文件删掉。"""
        with socket.create_server(("127.0.0.1", 0)) as other:
            port = other.getsockname()[1]
            cli.publish(port, "secret", 4294967292)  # 没有这个进程
            if os.name == "nt":
                with self.assertRaises(cli.NotReachable):
                    cli._connect()
            cli.publish(port, "secret", os.getpid())
            sock, token = cli._connect()
            sock.close()
            self.assertEqual(token, "secret")
            if os.name == "nt":
                info = json.loads(cli.controller_path().read_text(encoding="utf-8"))
                for changed in ({"born": info["born"] - 1}, {"pid": 4}):  # 进程号被后来的程序重用了 / 成了系统的
                    cli.controller_path().write_text(json.dumps({**info, **changed}), encoding="utf-8")
                    with self.assertRaises(cli.NotReachable):
                        cli._connect()
                cli.publish(port, "secret", os.getpid())
        cli.unpublish(os.getpid() + 1)  # 别的进程（重启后的新主程序）写的不删
        self.assertTrue(cli.controller_path().exists())
        cli.unpublish(os.getpid())
        self.assertFalse(cli.controller_path().exists())
        cli.unpublish(os.getpid())  # 已经没有了也不报错

    def test_launches_only_when_not_running(self):
        with mock.patch.object(cli, "running", return_value=False), mock.patch.object(cli, "launch", return_value="已自动打开") as launch, \
                mock.patch.object(cli, "_connect", side_effect=[cli.NotReachable("x"), ("sock", "t")]), mock.patch.object(cli.time, "sleep"):
            self.assertEqual(cli.connect(say=lambda s: None), ("sock", "t"))
        launch.assert_called_once()
        with mock.patch.object(cli, "running", return_value=False), mock.patch.object(cli, "launch") as launch, \
                mock.patch.object(cli, "_connect", side_effect=cli.NotReachable("x")):
            with self.assertRaises(cli.NotReachable):
                cli.connect(start=False)
        launch.assert_not_called()

    @unittest.skipIf(os.name != "nt", "只在 Windows 上打开")
    def test_launch_uses_wmi_background_by_default_window_on_request(self):
        with mock.patch("zmxy.tablesync.frozen", return_value=False), \
                mock.patch.object(cli.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            self.assertIn("后台打开", cli.launch())
            line = run.call_args.kwargs["env"]["ZR_LINE"]
            self.assertIn("Win32_Process", run.call_args.args[0][-1])
            self.assertIn("pythonw", line)
            self.assertTrue(line.endswith("-m zmxy.entry --control-run"), line)
            self.assertIn("窗口", cli.launch(window=True))
            line = run.call_args.kwargs["env"]["ZR_LINE"]  # 打开窗口也用 pythonw：不弹黑色命令行窗口
            self.assertIn("pythonw", line)
            self.assertTrue(line.endswith("-m zmxy.entry"), line)

    def test_exe_cli_argument_runs_the_client_not_the_gui(self):
        from zmxy import entry
        with mock.patch.object(entry.sys, "argv", ["ZMXY5.exe", "cli", "status", "--x"]), \
                mock.patch.object(cli, "main", return_value=0) as cli_main, mock.patch("zmxy.gui.main") as gui_main:
            with self.assertRaises(SystemExit) as done:
                entry.main()
        self.assertEqual(done.exception.code, 0)
        cli_main.assert_called_once_with(["status", "--x"])
        gui_main.assert_not_called()

    @unittest.skipIf(os.name != "nt", "只在 Windows 上打开")
    def test_frozen_launch_uses_outer_exe_for_both_modes(self):
        with mock.patch("zmxy.tablesync.frozen", return_value=True), \
                mock.patch("zmxy.scheduling.launch_command", return_value=([r"D:\app\ZMXY5.exe", "--scheduled-run"], Path(r"D:\app"))), \
                mock.patch.object(cli.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            cli.launch()
            self.assertEqual(run.call_args.kwargs["env"]["ZR_LINE"], r"D:\app\ZMXY5.exe --control-run")
            cli.launch(window=True)
            self.assertEqual(run.call_args.kwargs["env"]["ZR_LINE"], r"D:\app\ZMXY5.exe")

    def test_shipped_skill_uses_exe_and_has_no_local_details(self):
        import sys
        import zipfile
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
        import build
        from zmxy import phonepack
        with zipfile.ZipFile(build.ship_skill(Path(self.tmp.name))) as z:
            text = "".join(z.read(n).decode("utf-8") for n in z.namelist())
        self.assertIn("ZMXY5.exe cli run", text)
        self.assertNotIn("python -m zmxy", text)
        self.assertIsNone(phonepack.LEAKS.search(text))

    def test_control_run_skips_the_timer_gate(self):
        from zmxy import entry
        with mock.patch.object(entry.sys, "argv", ["x", entry.CONTROL]), mock.patch.object(entry, "_trace_crashes"), \
                mock.patch("zmxy.gui.main") as gui_main, mock.patch("zmxy.globalcfg.due") as due:
            entry.main()
        gui_main.assert_called_once_with(background=True)
        due.assert_not_called()


@unittest.skipIf(QApplication is None, "未安装 PySide6")
class ControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        from zmxy import phonepack
        for obj, name, value in ((cli, "controller_path", root / "controller.json"), (timerlog, "path", root / "timer_log.txt"),
                                 (phonepack, "downloads_dir", root)):  # 手机包默认位置也不碰真的“下载”
            patch = mock.patch.object(obj, name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)
        self.store = store.Store(root / "settings.json")
        self.store.accounts[:] = [{"username": "u1", "name": "账号1", "saves": {"2": {"tasks": [], "options": {}}}}]
        with mock.patch.object(gui, "Store", return_value=self.store):
            self.win = gui.App(background=True)
        self.win._timer.stop()
        self.win._start_control()
        self.addCleanup(close_window, self.win)
        self.addCleanup(lambda: self.app.setQuitOnLastWindowClosed(True))

    def pump(self, alive, limit=5.0):
        end = time.monotonic() + limit
        while alive() and time.monotonic() < end:
            self.app.processEvents()
            try:
                kind, data = self.win.events.get_nowait()
            except queue.Empty:
                time.sleep(0.001)
            else:
                getattr(self.win, f"_on_{kind}")(data)

    def call(self, cmd, args=None):
        out = []
        th = threading.Thread(target=lambda: out.extend(cli.request(cmd, args or {}, start=False, timeout=5)))
        th.start()
        self.pump(th.is_alive)
        th.join(1)
        self.assertTrue(out and out[-1].get("end"), out)
        return out

    def test_run_sets_options_runs_only_that_task_and_streams(self):
        ran = []

        def batch(accounts, *, emit, stop, **_):
            ran.extend(accounts)
            emit(accounts[0], core.TaskResult("union_boss", core.PROGRESS, "等待开战"))
            emit(accounts[0], core.TaskResult("union_boss", core.SUBMITTED, "已到目标 8%"))
            return {}

        with mock.patch.object(core, "run_batch", batch):
            out = self.call("run", {"account": "账号1", "slot": 2, "task": "联盟Boss", "set": {"percent": 8}})
        self.assertEqual(self.store.save_cfg(self.store.accounts[0], 2)["options"]["union_boss"], {"percent": 8})
        self.assertEqual([(a.name, a.tasks) for a in ran], [("账号1 · 存档 2", ("union_boss",))])
        self.assertIn("选项已存", out[0]["note"])
        self.assertTrue(any(o.get("detail") == "已到目标 8%" for o in out), out)
        self.assertEqual(out[-1]["result"], "执行结束")

    def test_start_runs_checked_tasks_like_start_button(self):
        self.store.save_cfg(self.store.accounts[0], 2)["tasks"] = ["fulushou", "mystery_shop"]
        self.store.save_cfg(self.store.accounts[0], 3)["tasks"] = []
        ran = []

        def batch(accounts, *, emit, stop, **_):
            ran.extend(accounts)
            return {}

        with mock.patch.object(core, "run_batch", batch):
            out = self.call("start", {"accounts": ["账号1"], "slots": [2]})
        self.assertEqual([(a.name, set(a.tasks)) for a in ran], [("账号1 · 存档 2", {"fulushou", "mystery_shop"})])
        self.assertEqual(out[-1]["result"], "执行结束")
        self.assertIn("勾选", self.call("start", {"accounts": ["账号1"], "slots": [3]})[-1]["error"])

    def test_settings_commands_and_switch_reach_store(self):
        out = self.call("switch", {"account": "账号1", "slot": 2, "task": "union_boss", "on": True})
        self.assertTrue(out[-1]["on"])
        self.assertIn("union_boss", self.store.save_view(self.store.accounts[0], 2)["weekly"])  # 周常页的开关
        self.call("set", {"account": "账号1", "slot": 2, "task": "union_boss", "set": {"percent": 5}})
        got = self.call("get", {"account": "u1", "slot": 2, "task": "联盟Boss"})[-1]
        self.assertEqual((got["on"], got["options"]), (True, {"percent": 5}))
        rows = {t["id"]: t for t in self.call("tasks", {"account": "账号1", "slot": 2})[-1]["tasks"]}
        self.assertTrue(rows["union_boss"]["on"])
        self.assertEqual(self.call("accounts")[-1]["accounts"], [{"name": "账号1", "saves": [2], "busy": False}])
        self.assertIn("jobs", self.call("status")[-1])
        self.assertTrue(self.call("timer")[-1]["timers"])

    def test_mode_is_stored_as_text_and_checked(self):
        self.call("set", {"account": "账号1", "slot": 2, "task": "cyclic_trial", "set": {"mode": 20}})
        self.assertEqual(self.store.save_view(self.store.accounts[0], 2)["options"]["cyclic_trial"], {"mode": "20"})
        self.assertIn("只能是", self.call("set", {"account": "账号1", "slot": 2, "task": "cyclic_trial", "set": {"mode": 99}})[-1]["error"])

    def test_errors_are_reported_not_raised(self):
        self.assertIn("找不到账号", self.call("get", {"account": "没这个号", "slot": 2, "task": "联盟Boss"})[-1]["error"])
        self.assertIn("找不到任务", self.call("get", {"account": "账号1", "slot": 2, "task": "没这个"})[-1]["error"])
        self.assertIn("存档", self.call("tasks", {"account": "账号1", "slot": 9})[-1]["error"])
        self.assertIn("没有这个命令", self.call("rm", {})[-1]["error"])

    def raw(self, line):
        port = json.loads(cli.controller_path().read_text(encoding="utf-8"))["port"]
        sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.addCleanup(sock.close)
        sock.sendall(line)
        return sock

    def read_line(self, sock):
        buf = b""
        sock.settimeout(0.01)
        end = time.monotonic() + 5
        while b"\n" not in buf and time.monotonic() < end:
            self.pump(lambda: False)
            self.app.processEvents()
            try:
                buf += sock.recv(65536)
            except socket.timeout:
                pass
        return json.loads(buf.split(b"\n")[0])

    def test_wrong_token_is_refused(self):
        sock = self.raw(b'{"token": "x", "cmd": "status"}\n')
        self.assertEqual(self.read_line(sock)["error"], "口令不对")
        sock = self.raw('{"token": "口令", "cmd": "status"}\n'.encode())  # 有中文的口令也要正常回，不能抛错后一直挂着
        self.assertEqual(self.read_line(sock)["error"], "口令不对")

    def test_silent_connection_is_dropped_but_a_known_one_stays(self):
        """连上来不说话的断开，不然后台打开的主程序一直退不出；发过口令、在等结果的不断。"""
        token = json.loads(cli.controller_path().read_text(encoding="utf-8"))["token"]
        with mock.patch("zmxy.mainwin.control.base.TOKEN_WAIT", 0.05):
            watching = self.raw(json.dumps({"token": token, "cmd": "watch"}).encode() + b"\n")
            self.assertIn("开始推送", self.read_line(watching)["result"])
            self.raw(b"")
            self.pump(lambda: len(self.win._ctl_socks) < 2)
            self.pump(lambda: len(self.win._ctl_socks) > 1)
        self.pump(lambda: True, 0.1)
        self.assertEqual(len(self.win._ctl_socks), 1)
        self.win._add_log("账号1 · 存档 2", "联盟Boss", "info", "还连着")
        self.assertEqual(self.read_line(watching)["row"][4], "还连着")

    def test_watch_pushes_new_log_rows_and_log_reads_back(self):
        token = json.loads(cli.controller_path().read_text(encoding="utf-8"))["token"]
        sock = self.raw(json.dumps({"token": token, "cmd": "watch"}).encode() + b"\n")
        self.assertIn("开始推送", self.read_line(sock)["result"])
        self.win._add_log("账号1 · 存档 2", "联盟Boss", "info", "测试一行")
        self.assertEqual(self.read_line(sock)["row"][4], "测试一行")
        rows = self.call("log", {"n": 5, "account": "账号1"})[-1]["rows"]
        self.assertEqual(rows[-1][4], "测试一行")

    def test_log_filters_by_task_and_returns_full_trail(self):
        self.win.table.put("账号1 · 存档 2", "灵宠乱斗", "progress", "第 1 局")
        self.win.table.put("账号1 · 存档 2", "灵宠乱斗", "submitted", "打了 1 场")
        self.win._add_log("账号1 · 存档 2", "联盟Boss", "info", "别的")
        got = self.call("log", {"n": 5, "task": "灵宠乱斗", "full": True})[-1]
        self.assertTrue(all(r[2] == "灵宠乱斗" for r in got["rows"]))
        self.assertEqual(len(got["trails"]), len(got["rows"]))
        self.assertEqual([text for _stamp, text in got["trails"][-1]], ["第 1 局"])
        self.assertNotIn("trails", self.call("log", {"n": 5})[-1])

    def test_log_rows_saved_to_disk_and_history_reads_back(self):
        self.win._add_log("账号1 · 存档 2", "联盟Boss", "blocked", "第 1 轮\n打了 3 下")
        self.win._add_log("账号10 · 存档 1", "签到", "submitted", "签到成功")
        page = self.win.log_page_path()
        self.assertEqual(page.parent, self.store.path.parent)  # 跟着设置文件走：测试不碰真的记录
        self.assertIn("第 1 轮；打了 3 下", page.read_text(encoding="utf-8"))
        self.win.table.clear()  # “清空”只清界面
        history = lambda **args: [r[2:] for r in self.call("log", {"n": 5, "history": True, **args})[-1].get("rows", ())]
        boss, sign = ["联盟Boss", "blocked", "第 1 轮；打了 3 下"], ["签到", "submitted", "签到成功"]
        self.assertEqual(history(), [boss, sign])
        self.assertEqual(history(account="账号1"), [boss])
        self.assertEqual(history(task="签到"), [sign])
        self.assertEqual(history(bad=True), [boss])
        self.assertEqual(self.call("log", {"n": 5, "history": True, "task": "没有这个"})[-1]["result"], "还没有日志记录")
        from zmxy.logtable import LogTable
        with mock.patch("zmxy.widgets.Dialog.run", autospec=True) as run:
            self.win.open_log_history()
        table = run.call_args.args[0].findChild(LogTable)
        self.assertEqual([table.rows[i][2] for i in table.view], ["", "联盟Boss", "签到"])  # 第一行是日期

    def test_task_results_reach_history_and_watch(self):
        """以前只有“执行开始”“结束”这些说明进历史和 watch，任务结果一条都没有。进度不落盘。"""
        token = json.loads(cli.controller_path().read_text(encoding="utf-8"))["token"]
        sock = self.raw(json.dumps({"token": token, "cmd": "watch"}).encode() + b"\n")
        self.read_line(sock)
        who = self.store.to_account(self.store.accounts[0], None, 2)
        self.win._on_result((who, core.TaskResult("dungeon_main", core.PROGRESS, "第 1 关")))
        for text, new in (("打了 花果山×1", "打了 花果山×1"), ("打了 花果山×1；领了宝箱", "领了宝箱")):
            self.win._on_result((who, core.TaskResult("dungeon_main", core.SUBMITTED, text)))
            self.assertEqual(self.read_line(sock)["row"][3:], ["submitted", new])
        rows = self.call("log", {"n": 9, "history": True})[-1]["rows"]
        self.assertEqual([r[4] for r in rows], ["打了 花果山×1", "领了宝箱"])  # 收尾的补充只记新增的一段

    def test_log_account_filter_is_exact(self):
        self.win._add_log("账号10 · 存档 1", "联盟Boss", "info", "别的号")
        self.win._add_log("账号1 · 存档 2", "联盟Boss", "info", "这个号")
        details = [r[4] for r in self.call("log", {"n": 50, "account": "账号1"})[-1]["rows"]]
        self.assertIn("这个号", details)
        self.assertNotIn("别的号", details)

    def test_background_instance_stays_while_control_is_in_use(self):
        self.win._timer_checked = time.monotonic()
        with mock.patch.object(self.win, "_tick_timers"), mock.patch.object(self.app, "quit") as quit_:
            self.win._pump()  # 刚打开：等第一条命令
            quit_.assert_not_called()
            self.call("status")
            self.win._ctl_until = 0.0  # 闲置够久了
            for line in (b"", b'{"token": "x", "cmd": "status"}\n'):  # 没发对口令的：连着、断开都不算在用
                sock = self.raw(line)
                self.pump(lambda: not self.win._ctl_socks)
                self.assertFalse(self.win._ctl_holding())
                sock.close()
                self.pump(lambda: bool(self.win._ctl_socks))
                self.assertFalse(self.win._ctl_holding())
            self.win._pump()
        quit_.assert_called_once_with()

    def test_open_shows_window_of_background_instance(self):
        with mock.patch("zmxy.mainwin.control.base.bring_front") as front, mock.patch.object(self.win, "_sync_schedule"):
            self.assertIn("显示", self.call("open")[-1]["result"])
        front.assert_called_once_with(self.win)
        self.assertFalse(self.win.background)
        self.app.setQuitOnLastWindowClosed(False)

    def test_resume_with_unsure_items_needs_explicit_choice(self):
        """断点里有结果未知（被顶号）的项：不说怎么办就不执行；drop 划掉它们、其余照做；redo 一起做。"""
        acc = self.store.accounts[0]
        for how, left in ((None, None), ("drop", ("dungeon_main",)), ("redo", ("garden", "dungeon_main"))):
            self.store.add_resume(acc, 2, ["garden", "dungeon_main"])
            self.store.mark_unsure(acc, 2, "garden")
            with mock.patch.object(self.win, "_launch") as launch:
                got = self.call("resume", {"wait": False} if how is None else {"wait": False, "unsure": how})[-1]
            if how is None:
                self.assertIn("--redo-unsure", got["error"])
                launch.assert_not_called()
                self.assertEqual(self.store.unsure_items(), [(acc, 2, "garden")])
            else:
                self.assertEqual(launch.call_args.args[0][0].tasks, left)
            self.store.clear_resumes()

    def test_resume_needs_a_breakpoint_and_no_running_job(self):
        self.assertEqual(self.call("resume")[-1]["error"], "没有断点")
        with mock.patch.object(self.store, "has_resume", return_value=True), \
                mock.patch.object(self.store, "resume_accounts", return_value=[]):
            self.assertIn("没有要做的任务", self.call("resume")[-1]["error"])

    def test_stop_sets_the_accounts_stop_flag(self):
        from zmxy.mainwin.rules import Job
        stop = threading.Event()
        self.win.jobs.append(Job(frozenset({"u1"}), stop))
        self.addCleanup(self.win.jobs.clear)
        self.assertEqual(self.call("stop", {"account": "账号1"})[-1]["result"], "已停止")
        self.assertTrue(stop.is_set())

    def test_weekly_switches_and_auto_config_then_run(self):
        """周常页的开关存在 weekly；weekly = “自动配置并执行”：读次数、存下、只做开着开关且次数大于 0 的。"""
        from zmxy.tasks import last_rewards
        acc = self.store.accounts[0]
        for tid in ("ten_jue", "star_maze", "limited_time_shop"):
            self.call("switch", {"account": "账号1", "slot": 2, "task": tid, "on": True})
        self.assertEqual(set(self.store.save_view(acc, 2)["weekly"]), {"ten_jue", "star_maze", "limited_time_shop"})
        read = {"ten_jue": 2, "star_maze": 0, last_rewards.ID: ("都已领取", False, {}, 1)}
        ran = []

        def batch(accounts, *, emit, stop, **_):
            ran.extend(accounts)
            return {}

        with mock.patch.object(core, "read_auto", return_value=read), mock.patch.object(core, "run_batch", batch):
            out = self.call("auto", {"account": "账号1", "slot": 2})  # 只自动配置
            self.assertIn("十绝阵 2", out[-1]["result"])
            self.assertEqual(ran, [])
            out = self.call("auto", {"account": "账号1", "slot": 2, "run": True})
        self.assertEqual(self.store.save_view(acc, 2)["options"]["ten_jue"]["times"], 2)
        self.assertEqual([set(a.tasks) for a in ran], [{"speed_develop_gift"}, {"ten_jue", "limited_time_shop"}])  # 星斗 0 次、上届奖励领过了：不做；账号级养成福利一直做
        self.assertEqual(out[-1]["result"], "执行结束")

    def test_boat_reads_then_shows_board(self):
        from zmxy.tasks import time_boat
        snap = {time_boat.PROFILE_KEY: {"energy": 40, "max": 100, "at": time.time(), "week": 0,
                                        "rows": {"3": {"cost": 10, "used": 0, "remain": 5, "fight": 0, "cap": 10}}}}
        with mock.patch.object(core, "read_info", return_value={}), mock.patch.object(time_boat, "profile", return_value=snap):
            out = self.call("boat", {"account": "账号1", "slot": 2, "read": True})
        self.assertIn("时光能量 40 / 100", out[-1]["result"])
        self.assertIn("levels=[3]", out[-1]["result"])
        self.assertIn("40 / 100", self.call("boat", {"account": "账号1", "slot": 2, "read": False})[-1]["result"])

    def test_recognize_reports_ended_events(self):
        def fake(tries, first, specs, built=None):
            self.assertEqual(tries[0][1], 2)
            self.assertEqual(len(built), len(tries))  # 登录信息在主线程先生成好了
            self.win.events.put(("limited", {"at": 1, "ended": []}))

        with mock.patch.object(self.win, "_recognize", fake):
            self.assertIn("已结束的活动：无", self.call("recognize", {"account": "账号1", "slot": 2})[-1]["result"])

    def test_choices_lists_values_and_names(self):
        got = self.call("choices", {"account": "账号1", "slot": 2, "task": "dungeon_main"})[-1]
        self.assertEqual(got["grid"]["key"], "levels")
        self.assertTrue(got["grid"]["items"] and all(len(x) == 2 for x in got["grid"]["items"]))
        self.assertIn("没有", self.call("choices", {"account": "账号1", "slot": 2, "task": "fulushou", "read": True})[-1]["error"])

    def test_timer_settings_and_cells(self):
        out = self.call("timer", {"action": "set", "item": "周常", "set": {"on": True, "at": "07:30", "weekdays": [1, 3], "growth": True}})[-1]
        cfg = self.store.data["global"]["weekly_run"]
        self.assertEqual((cfg["on"], cfg["at"], cfg["weekdays"], cfg["growth"]), (True, "07:30", [1, 3], True))
        self.assertTrue(out["timer"]["on"])
        self.assertEqual(out["timer"]["when"], "周二、周四 07:30，按养成周留次数")  # 和定时页外面写的一样
        self.assertIn("不选星期", self.call("timer", {"action": "set", "item": "日常和活动", "set": {"weekdays": [1]}})[-1]["error"])
        self.call("timer", {"action": "tick", "item": "周常", "account": "账号1", "slot": 2, "on": True})
        from zmxy import globalcfg
        self.assertTrue(globalcfg.ticked(self.store, "weekly_run", "u1", 2))
        self.call("timer", {"action": "tick", "item": "周常", "account": "账号1", "slot": 2, "on": False})
        self.assertFalse(globalcfg.ticked(self.store, "weekly_run", "u1", 2))
        self.assertIn("result", self.call("timer", {"action": "log"})[-1])

    def test_prefs_and_slot_settings(self):
        out = self.call("pref", {"set": {"reserve": False, "update_preview": True}})
        self.assertFalse(self.store.data["ui"]["reserve"])
        self.assertTrue(self.store.data["update"]["preview"])
        self.assertIn("table_restart = 开", out[-1]["result"])  # 没存过 = 开
        self.assertIn("jump = 开", out[-1]["result"])
        self.call("pref", {"set": {"jump": False}})
        self.assertIs(self.store.data["ui"]["jump"], False)
        self.call("pref", {"set": {"table_restart": False}})
        self.assertFalse(self.store.data["update"]["table_restart"])
        self.assertIn("能改的", self.call("pref", {"set": {"x": True}})[-1]["error"])
        out = self.call("slotcfg", {"account": "账号1", "slot": 2, "set": {"no_pickup": ["exp", "spirit"], "tidy": True, "tidy_every": 3}})
        sv = self.store.save_view(self.store.accounts[0], 2)
        self.assertEqual((sv["no_pickup"], sv["tidy"]), (["spirit", "exp"], {"on": True, "every": 3}))
        self.assertIn("每 3 个任务", out[-1]["result"])
        out = self.call("slotcfg", {"account": "账号1", "slot": 2, "set": {"reopen": True}})  # 自动打开活动：按存档
        self.assertEqual((self.store.reopen_on(self.store.accounts[0], 2), self.store.reopen_on(self.store.accounts[0], 3)), (True, False))
        self.assertIn("自动打开活动（活动页）：开", out[-1]["result"])
        self.assertIn("能改的", self.call("pref", {"set": {"reopen": True}})[-1]["error"])  # 不再是全局开关

    def test_account_add_edit_reset_delete(self):
        self.call("account", {"action": "add", "set": {"name": "小号", "username": "u2", "password": "pw"}})
        acc = self.store.accounts[1]
        self.assertEqual((acc["name"], self.store.get_secret(acc, "password")), ("小号", "pw"))
        self.assertIn("已经添加过", self.call("account", {"action": "add", "set": {"username": "u2"}})[-1]["error"])
        self.call("account", {"action": "edit", "account": "小号", "set": {"name": "二号", "second_password": "123"}})
        self.assertEqual((acc["name"], self.store.get_secret(acc, "second_password")), ("二号", "123"))
        self.assertIn("--yes", self.call("account", {"action": "delete", "account": "二号"})[-1]["error"])
        self.store.save_cfg(acc, 3)["tasks"] = ["fulushou"]
        self.call("account", {"action": "reset", "account": "二号", "slot": 3, "yes": True})
        self.assertNotEqual(self.store.save_view(acc, 3).get("tasks"), ["fulushou"])
        self.call("account", {"action": "delete", "account": "二号", "yes": True})
        self.assertEqual([a["username"] for a in self.store.accounts], ["u1"])

    def test_phone_export_writes_pack(self):
        from zmxy import phonepack
        target = Path(self.tmp.name) / "phone.zip"
        with mock.patch.object(phonepack, "pack_target", return_value=target), \
                mock.patch.object(phonepack, "write_pack", side_effect=lambda t, s: (t.write_bytes(b"z"), 1048576)[1]) as write:
            out = self.call("phone", {"accounts": ["账号1"]})
        self.assertIn("已导出 1 个账号", out[-1]["result"])
        self.assertEqual([a["name"] for a in write.call_args.args[1]["accounts"]], ["账号1"])

    def test_update_check_then_install_without_dialogs(self):
        from zmxy import appupdate
        rel = appupdate.Release("V9.9", "修了很多", "u", "s", 1)
        new = Path(self.tmp.name) / "ZMXY5.exe.new"
        with mock.patch.object(appupdate, "enabled", return_value=True), mock.patch.object(appupdate, "current_version", return_value="V1.1"), \
                mock.patch.object(appupdate, "check", return_value=rel), \
                mock.patch.object(appupdate, "download", side_effect=lambda r, progress, m, c: (progress(5, 10), progress(10, 10), new)[2]), \
                mock.patch.object(appupdate, "install") as install, mock.patch.object(appupdate, "restart_after_exit") as restart, \
                mock.patch("zmxy.mainwin.settings.notice") as popup, mock.patch("zmxy.mainwin.settings.ask_confirm") as confirm:
            out = self.call("update", {"action": "check"})
            self.assertIn("V9.9", out[-1]["result"])
            self.assertIn("修了很多", out[-1]["result"])
            out = self.call("update", {"action": "install"})
        install.assert_called_once_with(new)
        restart.assert_not_called()  # 没写 --restart：不重启
        popup.assert_not_called()
        confirm.assert_not_called()
        self.assertIn("已下载好", out[-1]["result"])
        self.assertTrue(any("已下载" in o.get("note", "") for o in out), out)
        with mock.patch.object(appupdate, "enabled", return_value=False):
            self.assertIn("源码运行", self.call("update", {"action": "check"})[-1]["error"])
        self.assertIn("直连", self.call("update", {"action": "mirror", "mirror": "ghfast"})[-1]["result"])
        self.assertEqual(self.store.data["update"]["mirror"], "ghfast")

    def test_dogpool_set_show_and_export_needs_yes(self):
        self.store.accounts.append({"username": "u2", "name": "账号2", "saves": {"1": {"tasks": []}}})
        self.assertIn("至少选 2 个", self.call("dogpool", {"action": "set", "members": [{"account": "账号1", "slot": 2}]})[-1]["error"])
        self.call("dogpool", {"action": "set", "members": [{"account": "账号1", "slot": 2, "hub": True}, {"account": "账号2", "slot": 1}]})
        self.assertEqual(self.store.data["dog_pool"]["members"], [{"user": "u1", "slot": 2, "hub": True}, {"user": "u2", "slot": 1, "hub": False}])
        self.assertIn("[集卡] 账号1 存档 2", self.call("dogpool", {})[-1]["result"])
        self.assertIn("--yes", self.call("dogpool", {"action": "export", "want": {"x": 1}})[-1]["error"])
        self.call("dogpool", {"action": "clear"})
        self.assertIn("只抽自己", self.call("dogpool", {})[-1]["result"])

    def test_uid_result_is_kept_and_read_by_page(self):
        from zmxy.uid.sheet import Group, Item, Page, Sheet
        sheet = Sheet(123, "对方", ["战力 100"], [Page("翅膀", [Group("穿着", [Item("凤翼", "Lv8", ["攻击 +5"])])]),
                                                  Page("法宝", [Group("全部", [Item("葫芦")])])], query="查询 123")
        settings = Path(self.tmp.name) / "settings.json"

        def batch(accounts, *, emit, stop, **_):
            emit(accounts[0], core.TaskResult("uid_lookup", core.SUBMITTED, "查到了", popup={"title": "UID资料查询 · 123", "sheet": sheet}))
            return {}

        with mock.patch("zmxy.store.settings_path", return_value=settings):
            self.assertIn("还没有查询过", self.call("uid", {})[-1]["error"])
            with mock.patch.object(core, "run_batch", batch):
                out = self.call("run", {"account": "账号1", "slot": 2, "task": "uid_lookup", "set": {"uid": 123}})
            self.assertTrue(any("资料已存好" in o.get("note", "") for o in out), out)
            self.assertIn("翅膀（1）", self.call("uid", {})[-1]["result"])
            text = self.call("uid", {"page": "翅膀"})[-1]["result"]
        self.assertIn("凤翼  Lv8", text)
        self.assertNotIn("葫芦", text)

    # ---- 审查修的问题（2026-11-24）
    def call_real(self, cmd, args=None):
        """和 call 一样，但事件走主程序自己的 _pump（看它出错时怎么收尾）。"""
        out = []
        th = threading.Thread(target=lambda: out.extend(cli.request(cmd, args or {}, start=False, timeout=5)))
        self.win._timer_checked = time.monotonic() + 1e6  # 不做定时检查
        th.start()
        end = time.monotonic() + 5
        while th.is_alive() and time.monotonic() < end:
            self.app.processEvents()
            self.win._pump()
            time.sleep(0.001)
        th.join(1)
        self.assertTrue(out and out[-1].get("end"), out)
        return out

    def test_bad_key_changes_nothing(self):
        """一条命令里有一个键不对：前面合法的也不能已经改进内存（定时 on=true 先改了，主程序几秒后就可能执行）。"""
        cfg = self.store.data.setdefault("global", {}).setdefault("weekly_run", {"on": False, "at": "06:00"})
        with mock.patch.object(self.win, "_ctl_timer_saved") as saved:
            self.assertIn("at 要写成", self.call("timer", {"action": "set", "item": "周常", "set": {"on": True, "at": "25:00"}})[-1]["error"])
            self.assertIn("没有 x", self.call("timer", {"action": "set", "item": "周常", "set": {"on": True, "weekdays": [1], "x": 1}})[-1]["error"])
        saved.assert_not_called()
        self.assertEqual(cfg, {"on": False, "at": "06:00"})
        self.store.data.setdefault("ui", {})["reserve"] = True
        self.win.reserve_var.set(True)
        self.assertIn("能改的", self.call("pref", {"set": {"reserve": False, "update_preview": "yes"}})[-1]["error"])
        self.assertTrue(self.win.reserve_var.get())
        self.assertNotIn("preview", self.store.data.get("update", {}))
        acc = self.store.accounts[0]
        before = copy.deepcopy(self.store.save_view(acc, 2))
        self.assertIn("tidy_every", self.call("slotcfg", {"account": "账号1", "slot": 2, "set": {"no_pickup": ["exp"], "tidy": True, "tidy_every": -1}})[-1]["error"])
        self.assertEqual(self.store.save_view(acc, 2), before)
        wcfg = self.store.wide_cfg("u1", "world_boss")  # 账号级 + 有档位：mode 写错不能先把执行存档改了
        self.assertIn("只能是", self.call("set", {"account": "账号1", "slot": 3, "task": "world_boss", "set": {"mode": "bad"}})[-1]["error"])
        self.assertEqual(wcfg["record"], 1)

    def test_wide_task_with_multi_slots_shows_and_reads_real_slot(self):
        """账号级任务开着“多存档”（按星期换）：显示 / 读取都用今天真正执行的存档；命令行指定存档 = 关掉多存档、固定这个（和定时页点存档号一样）。"""
        acc = self.store.accounts[0]
        wcfg = self.store.wide_cfg("u1", "tongtian_consult")
        wcfg.update(on=True, record=1, multi=True, week=[3] * 7)
        got = self.call("get", {"account": "账号1", "slot": 2, "task": "tongtian_consult"})[-1]
        self.assertEqual((got["record"], got["multi"]), (3, True))
        row = {t["id"]: t for t in self.call("tasks", {"account": "账号1", "slot": 2})[-1]["tasks"]}["tongtian_consult"]
        self.assertEqual(row["record"], 3)
        read = []
        with mock.patch.object(self.win, "_ctl_loader", return_value=lambda info: {"seen": 1}), \
                mock.patch.object(self.win, "_ctl_reader", side_effect=lambda a, slot: read.append(slot)), \
                mock.patch.object(core, "read_info", return_value={}):
            self.call("choices", {"account": "账号1", "slot": 2, "task": "tongtian_consult", "read": True})
        self.assertEqual(read, [3])
        self.assertEqual(self.store.save_view(acc, 3)["profile"], {"seen": 1})  # 存进今天执行的存档
        out = self.call("set", {"account": "账号1", "slot": 2, "task": "tongtian_consult", "set": {"upper_only": True}})[-1]
        self.assertIn("多存档", out["result"])
        self.assertEqual((wcfg["record"], wcfg["multi"]), (2, False))
        self.assertEqual((out["record"], out["multi"]), (2, False))

    def test_account_text_fields_are_stored_as_text(self):
        typed = cli.parse_sets(["username=u2", "password=1e5", "second_password=1.50"], cli.ACCOUNT_TEXT)
        self.call("account", {"action": "add", "set": typed})
        acc = self.store.accounts[1]
        self.assertEqual((self.store.get_secret(acc, "password"), self.store.get_secret(acc, "second_password")), ("1e5", "1.50"))
        out = self.call("account", {"action": "edit", "account": "u2", "set": {"password": 100000.0}})  # 直接发 JSON 的客户端：不是文字就不收
        self.assertIn("要写成文字", out[-1]["error"])
        self.assertEqual(self.store.get_secret(acc, "password"), "1e5")

    def test_finish_error_clears_wait_and_replies(self):
        """收尾（存结果）出错：客户端收到错误，等待项清掉，同一命令能再发；_pump 里一个事件出错不影响后面的。"""
        with mock.patch.object(core, "read_auto", return_value={"ten_jue": 2}), \
                mock.patch.object(self.win, "_store_auto", side_effect=RuntimeError("存不进去")):
            out = self.call_real("auto", {"account": "账号1", "slot": 2})
            self.assertIn("存不进去", out[-1]["error"])
            self.assertEqual(self.win._ctl_waits, {})
            self.pump(lambda: bool(self.win.jobs))  # 读取线程的 jobdone
            self.assertIn("存不进去", self.call_real("auto", {"account": "账号1", "slot": 2})[-1]["error"])  # 不是“还在进行”
            self.pump(lambda: bool(self.win.jobs))
        with mock.patch.object(core, "read_info", return_value={}), mock.patch("zmxy.tasks.time_boat.profile", return_value={"x": 1}), \
                mock.patch.object(self.win, "_store_profile", side_effect=RuntimeError("坏了")):
            self.assertIn("坏了", self.call_real("boat", {"account": "账号1", "slot": 2, "read": True})[-1]["error"])
        self.win.events.put(("no_such_event", None))
        self.win.events.put(("note", "后面的照样处理"))
        self.win._pump()
        self.assertTrue(any(r[4] == "后面的照样处理" for r in self.win.table.rows))
        self.assertTrue(any("no_such_event" in r[4] for r in self.win.table.rows))

    def test_install_error_after_download_replies_to_client(self):
        """下载好了、装的时候（_on_update_ready 处理到一半）出错：等着的命令行收到错误，等待项清掉（_ctl_update 登记了 event="update_ready"）。"""
        from zmxy import appupdate
        rel = appupdate.Release("V9.9", "修了很多", "u", "s", 1)
        new = Path(self.tmp.name) / "ZMXY5.exe.new"
        with mock.patch.object(appupdate, "enabled", return_value=True), mock.patch.object(appupdate, "current_version", return_value="V1.1"), \
                mock.patch.object(appupdate, "check", return_value=rel), mock.patch.object(appupdate, "download", return_value=new), \
                mock.patch.object(self.win, "_on_update_ready", side_effect=RuntimeError("装的时候坏了")):
            out = self.call_real("update", {"action": "install"})
        self.assertIn("装的时候坏了", out[-1]["error"])
        self.assertEqual(self.win._ctl_waits, {})

    def test_results_find_save_by_login_not_label(self):
        """执行到一半改了备注名、或者备注名里带“ · 账号级”：结果照样写回原来的存档，命令行照样收到进度（按登录名 + 存档认，不看显示名）。"""
        acc = self.store.accounts[0]
        for label in ("改过的名字", "甲 · 账号级"):
            with self.subTest(label=label):
                def batch(accounts, *, emit, stop, **_):
                    self.store.write_account(acc, {"name": label})  # 执行中改备注名
                    emit(accounts[0], core.TaskResult("uid_lookup", core.SUBMITTED, "查到了", profile={"seen": label}))
                    return {}

                with mock.patch.object(core, "run_batch", batch):
                    out = self.call("run", {"account": "u1", "slot": 2, "task": "uid_lookup", "set": {"uid": 123}})
                self.assertEqual(self.store.save_view(acc, 2)["profile"]["seen"], label)
                self.assertTrue(any(o.get("detail") == "查到了" for o in out), out)

    def test_client_gone_clears_its_wait(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        token = json.loads(cli.controller_path().read_text(encoding="utf-8"))["token"]
        with mock.patch.object(core, "read_info", side_effect=lambda account: (gate.wait(5), {})[1]), \
                mock.patch("zmxy.tasks.time_boat.profile", return_value={}):
            sock = self.raw(json.dumps({"token": token, "cmd": "boat", "args": {"account": "账号1", "slot": 2}}).encode() + b"\n")
            self.pump(lambda: not self.win._ctl_waits)
            self.assertIn(("boat", "u1", 2), self.win._ctl_waits)
            sock.close()
            self.pump(lambda: bool(self.win._ctl_waits))
            self.assertEqual(self.win._ctl_waits, {})
            gate.set()
            self.pump(lambda: bool(self.win.jobs))  # 读取照样做完，没人收就不回

    def test_start_runs_same_save_once(self):
        self.store.save_cfg(self.store.accounts[0], 2)["tasks"] = ["fulushou"]
        ran = []

        def batch(accounts, *, emit, stop, **_):
            ran.extend(accounts)
            return {}

        with mock.patch.object(core, "run_batch", batch):
            self.call("start", {"accounts": ["账号1", "u1", "账号1"], "slots": [2, 2]})
        self.assertEqual([a.name for a in ran], ["账号1 · 存档 2"])

    def test_read_only_commands_do_not_create_settings(self):
        acc = self.store.accounts[0]
        saves, wide = copy.deepcopy(acc["saves"]), copy.deepcopy(self.store.data.get("wide"))
        self.call("tasks", {"account": "账号1", "slot": 5})
        self.call("get", {"account": "账号1", "slot": 6, "task": "联盟贡献"})
        self.call("choices", {"account": "账号1", "slot": 7, "task": "dungeon_main"})
        self.call("choices", {"account": "账号1", "slot": 7, "task": "tongtian_escort"})
        self.call("slotcfg", {"account": "账号1", "slot": 8})
        self.assertEqual(acc["saves"], saves)
        self.assertNotIn("5", acc["saves"])
        self.assertEqual(self.store.data.get("wide"), wide)

    def test_phone_packs_moved_are_still_deleted(self):
        """换过导出位置：旧包认得出、删得掉；删要 --yes。"""
        from zmxy import phonepack
        root = Path(self.tmp.name)
        with mock.patch.object(phonepack, "write_pack", side_effect=lambda t, s: (t.write_bytes(b"z"), 1)[1]):
            self.call("phone", {"accounts": ["账号1"]})  # 默认（测试里“下载”= 临时文件夹）
            for th in self.win._phone_threads:
                th.join(2)
            other = root / "别处"
            other.mkdir()
            self.call("phone", {"accounts": ["账号1"], "dir": str(other)})
        for th in self.win._phone_threads:
            th.join(2)
        old, new = root / phonepack.PACK_NAME, other / phonepack.PACK_NAME
        self.assertTrue(old.exists() and new.exists())
        other_tmp = new.with_name(new.name + ".tmp")
        other_tmp.write_bytes(b"half")
        err = self.call("phone", {"action": "delete"})[-1]["error"]
        self.assertIn("--yes", err)
        self.assertIn(str(old), err)
        self.assertTrue(old.exists())
        self.assertIn("已删除", self.call("phone", {"action": "delete", "yes": True})[-1]["result"])
        self.assertFalse(old.exists() or new.exists() or other_tmp.exists())
        self.assertIn("没有", self.call("phone", {"action": "delete", "yes": True})[-1]["result"])

    def test_phone_failure_leaves_no_temp(self):
        from zmxy import phonepack
        target = Path(self.tmp.name) / phonepack.PACK_NAME

        def broken(t, s):
            t.with_name(t.name + ".tmp").write_bytes(b"half")  # 当成 write_pack 自己没来得及删
            raise OSError("磁盘满了")

        with mock.patch.object(phonepack, "write_pack", side_effect=broken):
            self.assertIn("磁盘满了", self.call("phone", {"accounts": ["账号1"]})[-1]["error"])
        self.assertFalse(target.with_name(target.name + ".tmp").exists())

    # ---- 规则只写一处（2026-11-24 重构）
    def test_set_and_run_use_the_dialog_rules(self):
        """set / run 和选择框同一份规则（TaskSpec.validate）：次数上限、数值范围、格子存在、最多选几个。错了什么都不存、不执行。"""
        acc = self.store.accounts[0]
        before = copy.deepcopy(self.store.save_view(acc, 2))
        levels = [v for v, _ in self.win.specs["dungeon_nightmare"].choices.items()][:2]
        for task, sets, word in (("dungeon_main", {"times": 1000}, "每关次数请填 0–999 的整数"),
                                 ("dungeon_main", {"levels": [987654321]}, "没有这个关"),
                                 ("dungeon_main", {"surface_only": "yes"}, "true / false"),
                                 ("dungeon_nightmare", {"levels": levels}, "最多选 1 个"),
                                 ("union_boss", {"percent": 95}, "请填 0.01–90 的数字")):
            self.assertIn(word, self.call("set", {"account": "账号1", "slot": 2, "task": task, "set": sets})[-1]["error"])
        with mock.patch.object(core, "run_batch") as batch:
            self.assertIn("请填 0.01–90", self.call("run", {"account": "账号1", "slot": 2, "task": "union_boss", "set": {"percent": 200}})[-1]["error"])
        batch.assert_not_called()
        self.assertEqual(self.store.save_view(acc, 2), before)
        main = [v for v, _ in self.win.specs["dungeon_main"].choices.items()][:1]
        self.assertNotIn("error", self.call("set", {"account": "账号1", "slot": 2, "task": "dungeon_main", "set": {"times": 999, "levels": main}})[-1])
        self.assertEqual(self.store.save_view(acc, 2)["options"]["dungeon_main"], {"times": 999, "levels": main})

    def test_inserted_run_ends_when_its_task_is_done(self):
        """账号正在执行时 run 插进去：插进去的任务出了最终结果就收尾，不等那边整批做完；进度行不算。"""
        acc = self.store.accounts[0]
        who = self.store.to_account(acc, lambda c: None, 2)

        def later():
            time.sleep(0.3)
            self.win.events.put(("result", (who, core.TaskResult("union_boss", core.PROGRESS, "等待开战"))))
            time.sleep(0.2)
            self.win.events.put(("result", (who, core.TaskResult("union_boss", core.SUBMITTED, "已到目标 8%"))))
        threading.Thread(target=later, daemon=True).start()
        with mock.patch.object(self.win, "_busy", return_value=True), mock.patch.object(self.win, "_insert_busy", return_value=([], True)):
            out = self.call("run", {"account": "账号1", "slot": 2, "task": "union_boss", "set": {"percent": 8}})
        self.assertIn("插进去", out[1]["result"] if "result" in out[1] else out[2]["result"])
        self.assertTrue(any(o.get("detail") == "已到目标 8%" for o in out), out)
        self.assertEqual(out[-1]["result"], "执行结束")
        self.assertEqual(self.win._ctl_runs, {})

    def test_stop_explains_read_only_job_and_bad_log_count(self):
        job = mock.Mock(users={"u1"}, stop=None)
        self.win.jobs.append(job)
        try:
            self.assertIn("中途停不了", self.call("stop", {"account": "账号1"})[-1]["result"])
        finally:
            self.win.jobs.remove(job)
        self.assertIn("正整数", self.call("log", {"n": 0})[-1]["error"])
        self.assertIn("正整数", self.call("timer", {"action": "log", "n": "x"})[-1]["error"])

    def test_saves_picks_record_claim_and_week(self):
        out = self.call("saves", {"account": "账号1", "task": "tongtian_escort", "set": {"record": 2, "claim_record": 3}})[-1]
        self.assertIn("执行存档：2", out["result"])
        self.assertIn("领奖存档：3", out["result"])
        cfg = self.store.wide_cfg("u1", "tongtian_escort")
        self.assertEqual((cfg["record"], cfg["claim_record"]), (2, 3))
        self.assertIn("能写的", self.call("saves", {"account": "账号1", "task": "tongtian_escort", "set": {"multi": True}})[-1]["error"])
        before = copy.deepcopy(self.store.data.get("wide", {}).get("u1", {}).get("alliance"))
        self.assertIn("week", self.call("saves", {"account": "账号1", "task": "alliance", "set": {"multi": True}})[-1]["error"])
        self.assertEqual(self.store.data.get("wide", {}).get("u1", {}).get("alliance"), before)  # 写错不建、不改
        out = self.call("saves", {"account": "账号1", "task": "alliance", "set": {"multi": True, "week": [1, 1, 2, 2, 3, 3, 1]}})[-1]
        self.assertIn("周一 1", out["result"])
        self.assertIn("不是账号级", self.call("saves", {"account": "账号1", "task": "union_boss"})[-1]["error"])

    def test_preview_reads_target_without_saving(self):
        from zmxy.tasks import target_preview
        before = copy.deepcopy(self.store.accounts)
        with mock.patch.object(core, "Session"), mock.patch.object(target_preview, "preview", return_value=("李西城 · 战力 1", 3)) as pv:
            out = self.call("preview", {"account": "账号1", "slot": 2, "task": "arena", "uid": 3922097053})
        self.assertEqual(pv.call_args.args[1:], ("arena", 3922097053, None))
        self.assertIn("李西城", out[-1]["result"])
        self.assertEqual(out[-1]["role"], 3)
        self.assertIn("target_role=3", out[-1]["note"])
        self.assertEqual(self.store.accounts, before)  # 不改选项
        self.assertIn("只有", self.call("preview", {"account": "账号1", "slot": 2, "task": "union_boss", "uid": 1})[-1]["error"])

    def test_guess_estimates_world_boss(self):
        from zmxy.tasks import boss_raid
        with mock.patch.object(core, "Session"), mock.patch.object(boss_raid, "estimate", return_value=(2870697.0, 1.5, [(1, 0.01, 0.02)], 168)):
            out = self.call("guess", {"account": "账号1"})
        self.assertIn("战力 2,870,697", out[-1]["result"])
        self.assertIn("低 ", out[-1]["result"])
        self.assertEqual(self.store.save_view(self.store.accounts[0], 1)["profile"][boss_raid.PROFILE_KEY], 168)

    def test_run_that_cannot_start_keeps_old_options(self):
        """run 先确认能执行再存选项：没有可执行的项、账号正忙又插不进去时，这次写的选项撤掉，原来的不变。"""
        acc = self.store.accounts[0]
        self.store.save_cfg(acc, 2)["options"]["union_boss"] = {"percent": 5}
        with mock.patch.object(self.win, "_with_peers", return_value=[]):
            self.assertIn("没有可执行的项", self.call("run", {"account": "账号1", "slot": 2, "task": "union_boss", "set": {"percent": 8}})[-1]["error"])
        self.assertEqual(self.store.save_view(acc, 2)["options"]["union_boss"], {"percent": 5})
        with mock.patch.object(self.win, "_busy", return_value=True), mock.patch.object(self.win, "_insert_busy", return_value=(["插不进去"], False)):
            out = self.call("run", {"account": "账号1", "slot": 2, "task": "union_boss", "set": {"percent": 8}})
        self.assertIn("插不进去", out[-1]["error"])
        self.assertFalse(any("选项已存" in o.get("note", "") for o in out), out)
        self.assertEqual(self.store.save_view(acc, 2)["options"]["union_boss"], {"percent": 5})
        wcfg = self.store.wide_cfg("u1", "tongtian_consult")  # 账号级：执行存档也不能被改掉
        with mock.patch.object(self.win, "_with_peers", return_value=[]):
            self.call("run", {"account": "账号1", "slot": 3, "task": "tongtian_consult"})
        self.assertEqual(self.store.wide_cfg("u1", "tongtian_consult"), {"on": False, "record": 1})
        self.assertIs(self.store.data["wide"]["u1"].get("tongtian_consult"), wcfg)
        self.assertNotIn("3", acc["saves"])

    def test_event_failure_finds_waiter_without_table(self):
        """事件处理出错：ctl_ 事件第一项就是等待项的键；界面原有的事件按登记时写的事件名找，别的不动。"""
        ended = []
        with mock.patch.object(self.win, "_ctl_end", side_effect=lambda sock, obj: ended.append((sock, obj))):
            self.win._ctl_wait(("recognize",), "识别", event="limited")
            self.win._ctl_wait(("boat", "u1", 2), "时光之舟")
            self.win._ctl_wait(("update",), "更新", event="update_ready")
            self.win._ctl_event_failed("boat", (self.store.accounts[0], 2, {}), RuntimeError("界面自己的读取"))
            self.assertEqual(ended, [])
            self.win._ctl_event_failed("limited", {"ended": []}, RuntimeError("坏了"))
            self.win._ctl_event_failed("ctl_boat", (("boat", "u1", 2), self.store.accounts[0], 2, {}), RuntimeError("坏了"))
            self.win._ctl_event_failed("update_ready", None, RuntimeError("坏了"))
        self.assertEqual([s for s, _ in ended], ["识别", "时光之舟", "更新"])
        self.assertTrue(all("坏了" in o["error"] for _, o in ended))
        self.assertEqual(self.win._ctl_waits, {})
        self.assertEqual(self.win._ctl_wait_on, {})

    def test_account_delete_clears_its_login_records(self):
        self.call("account", {"action": "add", "set": {"name": "小号", "username": "u2"}})
        self.call("timer", {"action": "tick", "item": "日常和活动", "account": "小号", "slot": 3, "on": True})
        self.call("dogpool", {"action": "set", "members": [{"account": "账号1", "slot": 2}, {"account": "小号", "slot": 1, "hub": True}]})
        self.store.wide_cfg("u2", "alliance")["on"] = True
        self.call("account", {"action": "delete", "account": "小号", "yes": True})
        self.assertNotIn("u2", json.dumps(self.store.data, ensure_ascii=False))
        self.call("account", {"action": "add", "set": {"username": "u2"}})  # 再加回来：是新的
        from zmxy import globalcfg
        self.assertFalse(globalcfg.ticked(self.store, "daily_run", "u2", 3))
        self.assertEqual(self.store.data["dog_pool"]["members"], [{"user": "u1", "slot": 2, "hub": False}])


if __name__ == "__main__":
    unittest.main()
