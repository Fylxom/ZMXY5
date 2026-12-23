"""带“读取”按钮的对话框：后台登录读角色信息（不执行任务），读完写进设置、刷新界面。"""

from __future__ import annotations

import queue
import threading
from typing import Any

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget

from . import core, login as login_mod, protocol as p
from .widgets import Dialog


class ReadDialog(Dialog):
    """子类写四件事：_status 显示一句话，_load_busy 读取中禁用按钮，_read_profile 从角色信息算出要存的，_loaded 存好并刷新。"""

    def __init__(self, master: QWidget, title: str, margins: tuple[int, int, int, int], login: dict[str, Any], slot: int) -> None:
        super().__init__(master, title, margins)
        self.app, self.login, self.slot = master, login, slot
        self._results: queue.Queue = queue.Queue()

    def load(self) -> None:
        app = self.app
        if app._busy(self.login.get("username", "")):
            self._status(app._busy_why("任务正在运行，请等它结束后再读取"))
            return
        try:
            account = app.store.to_account(self.login, app._cookie_saver(self.login), self.slot)
        except Exception as exc:
            self._status(f"账号配置错误：{exc}")
            return
        self._load_busy(True)
        self._status("正在登录并读取…")

        def work() -> None:
            try:
                self._results.put(("ok", self._read_profile(core.read_info(account))))
            except Exception as exc:  # 登录/网络错误：翻译成用户能看懂的话
                self._results.put(("err", login_mod.explain(exc) if isinstance(exc, p.AllianceError) else f"{type(exc).__name__}: {exc}"))

        threading.Thread(target=work, daemon=True).start()
        QTimer.singleShot(150, self._poll_load)

    def _poll_load(self) -> None:
        if not self.isVisible():
            return
        try:
            kind, value = self._results.get_nowait()
        except queue.Empty:
            QTimer.singleShot(150, self._poll_load)
            return
        self._load_busy(False)
        if kind == "err":
            self._status(f"读取失败：{value}")
            return
        clean = self.edits() == self._start
        self._loaded(value)
        if clean:  # 读出来的不算用户改的：关掉时不问要不要保存
            self._start = self.edits()
