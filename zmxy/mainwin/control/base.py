"""控制接口的底子：连接和口令、认命令、找账号 / 存档 / 任务、登录读取的命令等结果。"""

from __future__ import annotations

import json
import os
import secrets
import time
from typing import Any, Callable

from PySide6.QtCore import QTimer
from PySide6.QtNetwork import QHostAddress, QTcpServer, QTcpSocket
from PySide6.QtWidgets import QApplication

from ... import cli, core
from ...checks import is_slot
from ..parts import bring_front
from ..rules import task_on, wide_view
from ..running import read_error

MAX_LINE = 1 << 16
FIRST_WAIT = 120  # 秒：cli 在后台打开主程序后，等第一条命令
IDLE_KEEP = 60    # 秒：后台时最后一条命令做完后再留多久（接着发的命令不用重新打开）
TOKEN_WAIT = 10   # 秒：连上来这么久还没发对口令就断开（cli 一连上就发）；不然随便哪个程序连着不说话，后台的主程序就一直退不出

Handler = Callable[[dict[str, Any], QTcpSocket], dict[str, Any] | None]


class CtlError(Exception):
    """命令不对：回给客户端，不当成主程序出错。"""


def command(name: str) -> Callable[[Callable], Callable]:
    """这个方法就是命令 name：(参数, 连接) → 回的内容；返回 None = 流式，之后自己收尾（_ctl_end / _ctl_notify / _ctl_settle）。"""
    def mark(method: Callable) -> Callable:
        method.ctl_command = name  # type: ignore[attr-defined]
        return method
    return mark


class ControlBase:
    def _init_control(self) -> None:
        """界面搭起来时先备好空的：接口没开（测试里建的窗口）时，别处来报结果也有地方查。"""
        self._ctl_watch: list[QTcpSocket] = []
        self._ctl_runs: dict[str, dict[str, Any]] = {}  # 执行编号 → {sock, users, keys（执行项的 Account.key）, pending}，见 _ctl_follow
        self._ctl_socks: set[QTcpSocket] = set()
        self._ctl_waits: dict[tuple, QTcpSocket] = {}  # 要登录读的命令（自动配置、读取、识别、导出）：结果回到主线程再回给它
        self._ctl_wait_on: dict[tuple, str] = {}  # 其中结果走界面原有事件的：键 → 事件名，见 _ctl_wait
        self._ctl_until = 0.0  # 后台模式至少留到这个时刻（monotonic）
        self._ctl_release: Any = None  # update check 看到的新版本
        self._ctl_update_restart, self._ctl_update_step = False, 0  # 装好后要不要重启、下载进度报到第几个 10%

    def _start_control(self) -> None:
        """打开接口（只在真正运行的主程序里开；测试里建的窗口不开，不碰设置文件夹）。"""
        from .. import phone
        phone.clean_temps(self.store)  # 顺带：上次导出手机包时程序被关掉、留下的 .tmp（里面有明文密码）
        self._ctl_server = QTcpServer(self)
        if not self._ctl_server.listen(QHostAddress(QHostAddress.LocalHost), 0):
            self._add_log("", "控制接口", "error", f"命令行接口没打开，不影响别的（{self._ctl_server.errorString()}）")
            return
        self._ctl_token = secrets.token_hex(16)
        self._ctl_until = time.monotonic() + FIRST_WAIT
        self._ctl_server.newConnection.connect(self._ctl_accept)
        cli.publish(self._ctl_server.serverPort(), self._ctl_token, os.getpid())

    # ---- 连接
    def _ctl_accept(self) -> None:
        while self._ctl_server.hasPendingConnections():
            sock = self._ctl_server.nextPendingConnection()
            self._ctl_socks.add(sock)
            sock.setReadBufferSize(MAX_LINE + 1)
            QTimer.singleShot(int(TOKEN_WAIT * 1000), sock, lambda s=sock: None if s.property("known") else s.abort())
            sock.readyRead.connect(lambda s=sock: self._ctl_read(s))
            sock.disconnected.connect(lambda s=sock: self._ctl_gone(s))

    def _ctl_holding(self) -> bool:
        """后台模式（cli 不开界面打开的）别急着退出：有客户端连着，或者刚用过。没发对口令的连接不算，不然反复连一下就能让它一直退不出。"""
        return any(s.property("known") for s in self._ctl_socks) or time.monotonic() < self._ctl_until

    def _bring_up(self) -> None:
        """后台跑着的主程序显示出窗口（用户又双击打开、或 cli open），之后和正常打开的一样。"""
        self.background, self._system_timers = False, True
        QApplication.instance().setQuitOnLastWindowClosed(True)
        bring_front(self)
        self._sync_schedule()

    @command("open")
    def _ctl_open(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        self._bring_up()
        return {"result": "已显示主程序窗口"}

    def _ctl_gone(self, sock: QTcpSocket) -> None:
        self._ctl_socks.discard(sock)
        if sock.property("known"):
            self._ctl_until = max(self._ctl_until, time.monotonic() + IDLE_KEEP)
        if sock in self._ctl_watch:
            self._ctl_watch.remove(sock)
        for run in self._ctl_runs.values():
            if run["sock"] is sock:
                run["sock"] = None  # 客户端不等了：任务照样做完
        self._ctl_drop(sock)
        sock.deleteLater()

    def _ctl_drop(self, sock: QTcpSocket) -> None:
        """这个客户端占着的等待项清掉（断开了、或命令出错了）：不然同样的命令一直回“还在进行”。后台读取照样做完，结果没人收就不回。"""
        for key in [k for k, s in self._ctl_waits.items() if s is sock]:
            del self._ctl_waits[key]
            self._ctl_wait_on.pop(key, None)

    def _ctl_read(self, sock: QTcpSocket) -> None:
        if not sock.canReadLine():
            if sock.bytesAvailable() > MAX_LINE:
                self._ctl_end(sock, {"error": "请求太长"})
            return
        raw = bytes(sock.readLine(MAX_LINE)).decode("utf-8", errors="replace")
        try:
            req = json.loads(raw)
            if not isinstance(req, dict):
                raise ValueError
        except ValueError:
            return self._ctl_end(sock, {"error": "请求不是 JSON"})
        if not secrets.compare_digest(str(req.get("token") or "").encode("utf-8", "replace"), self._ctl_token.encode()):  # 按字节比：有中文的字符串它不收，会抛错
            return self._ctl_end(sock, {"error": "口令不对"})
        sock.setProperty("known", True)
        cmd, args = str(req.get("cmd") or ""), req.get("args") or {}
        commands = self._ctl_commands()
        if cmd not in commands or not isinstance(args, dict):
            return self._ctl_end(sock, {"error": f"没有这个命令：{cmd}（有 {'、'.join(commands)}）"})
        try:
            out = commands[cmd](args, sock)
        except CtlError as exc:
            out = {"error": str(exc)}
        except Exception as exc:  # 命令有问题不能拖垮主程序
            out = {"error": f"{type(exc).__name__}: {exc}"}
        if out is not None and "error" in out:  # 出错前可能已经登记了等待项
            self._ctl_drop(sock)
        if out is not None:  # None = 流式，之后自己收尾
            self._ctl_end(sock, out)

    def _ctl_send(self, sock: QTcpSocket | None, obj: dict[str, Any]) -> None:
        if sock is None:
            return
        try:
            if sock.state() == QTcpSocket.ConnectedState:
                sock.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
                sock.flush()
        except RuntimeError:  # 已经被删掉
            pass

    def _ctl_end(self, sock: QTcpSocket | None, obj: dict[str, Any]) -> None:
        self._ctl_send(sock, {**obj, "end": True})
        try:
            if sock is not None and sock.state() == QTcpSocket.ConnectedState:
                sock.disconnectFromHost()
        except RuntimeError:
            pass

    def _ctl_commands(self) -> dict[str, Handler]:
        """命令名 → 处理它的方法（标了 @command 的）。"""
        return {method.ctl_command: getattr(self, name) for part in type(self).__mro__ if part.__module__.startswith(__package__)
                for name, method in vars(part).items() if hasattr(method, "ctl_command")}

    # ---- 找目标
    def _ctl_acc(self, args: dict[str, Any]) -> dict[str, Any]:
        name = str(args.get("account") or "")
        acc = next((a for a in self.store.accounts if name in (self.store.label(a), a.get("username"))), None)
        if acc is None:
            raise CtlError(f"找不到账号 {name}（accounts 看全部）")
        return acc

    def _ctl_slot(self, args: dict[str, Any]) -> int:
        slot = args.get("slot")
        if not is_slot(slot):
            raise CtlError("存档要是 1-8")
        return slot

    def _ctl_spec(self, args: dict[str, Any]) -> core.TaskSpec:
        spec = cli.find_task(self.specs, str(args.get("task") or ""))
        if spec is None:
            raise CtlError(f"找不到任务 {args.get('task')}（tasks 账号 存档 看全部）")
        return spec

    def _ctl_wide_view(self, acc: dict[str, Any], tid: str) -> dict[str, Any]:
        return wide_view(self.store, acc, self.specs[tid])

    def _ctl_task_row(self, acc: dict[str, Any], slot: int, spec: core.TaskSpec) -> dict[str, Any]:
        """一个任务的开关、选项；账号级的加上执行存档。只读：没有的不建（只是查看不能往设置里多写东西）。"""
        wide = spec.id in self.wide
        cfg = self._ctl_wide_view(acc, spec.id) if wide else self.store.save_view(acc, slot)
        options = cfg.get("options") if isinstance(cfg.get("options"), dict) else {}
        row = {"id": spec.id, "title": spec.label, "group": spec.group, "on": task_on(self.store, acc, slot, spec),
               "wide": wide, "options": options.get(spec.id, {})}
        if wide:
            row["record"] = self.store.wide_record(cfg)  # 开着“多存档”时是今天（服务器时间）真正执行的那个存档
            row["multi"] = bool(cfg.get("multi"))
        return row

    def _ctl_changed(self, acc: dict[str, Any]) -> None:
        """改了设置：存盘，界面正显示这个账号就重读一遍（不然界面上的旧勾选下次存盘会把改动盖掉）。"""
        self.store.save()
        if self.current is not None and self._acc() is acc:
            self.on_select()
        self.refresh_summaries()

    # ---- 要登录读的命令：后台线程读，结果回到主线程存好再回给客户端
    def _ctl_wait(self, key: tuple, sock: QTcpSocket, event: str | None = None) -> None:
        """登记等待项。结果事件的名字是 ctl_ 开头的，事件第一项就是这个键（自己带着），不用写 event；
        结果走界面原有的事件（识别结束活动的 limited、装更新的 update_ready）时写上事件名：处理出错时按它找到等着的客户端。"""
        if key in self._ctl_waits:
            raise CtlError("同样的读取还在进行，等它结束")
        self._ctl_waits[key] = sock
        self._ctl_wait_on.pop(key, None)
        if event is not None:
            self._ctl_wait_on[key] = event

    def _ctl_notify(self, key: tuple, obj: dict[str, Any]) -> bool:
        self._ctl_wait_on.pop(key, None)
        sock = self._ctl_waits.pop(key, None)
        if sock is None:
            return False
        self._ctl_end(sock, obj)
        return True

    def _on_ctl_done(self, data: tuple) -> None:
        key, obj = data
        self._ctl_notify(key, obj)

    def _ctl_event_failed(self, kind: str, data: Any, exc: Exception) -> None:
        """events 队列里一个事件处理到一半出错（_pump 调）：命令行在等它的结果就回错误、清掉等待项（不然同样的命令一直回“还在进行”，客户端一直挂着）。
        找等待项不靠对照表：ctl_ 开头的事件第一项就是键；别的事件看登记时写的事件名（_ctl_wait 的 event）。"""
        try:
            if kind.startswith("ctl_") and isinstance(data, tuple) and data and data[0] in self._ctl_waits:
                keys = [data[0]]
            else:
                keys = [k for k, ev in self._ctl_wait_on.items() if ev == kind and k in self._ctl_waits]
            for key in keys:
                self._ctl_notify(key, {"error": f"主程序处理结果时出错：{type(exc).__name__}: {exc}"})
        except Exception:  # 数据不是想的样子：不再连累别的
            pass

    def _ctl_guard(self, key: tuple, fn: Callable, *args: Any) -> None:
        """不经 events 队列调的收尾（定时器里重试）：出错也回给等着的客户端。"""
        try:
            fn(*args)
        except Exception as exc:
            self._ctl_notify(key, {"error": f"主程序处理结果时出错：{type(exc).__name__}: {exc}"})

    def _ctl_reader(self, acc: dict[str, Any], slot: int) -> Any:
        if self._busy(acc.get("username", "")):
            raise CtlError(f"{self.store.label(acc)} 正在执行，结束后再读")
        try:
            return self.store.to_account(acc, self._cookie_saver(acc), slot)
        except Exception as exc:
            raise CtlError(f"账号配置错误：{exc}")

    def _ctl_background(self, event: str, key: tuple, user: str, read: Callable[[], Any], *extra: Any) -> None:
        """后台线程里登录读（read），占着账号 user；读完往 events 发 (event, (key, *extra, 读到的))，出错时读到的是说明文字。"""
        def work() -> None:
            try:
                got = read()
            except Exception as exc:
                got = read_error(exc)
            self.events.put((event, (key, *extra, got)))
        self._spawn(work, {user})
