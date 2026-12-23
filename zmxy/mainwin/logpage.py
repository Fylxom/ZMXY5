"""日志页、历史和定时记录窗口、UID 查询结果弹窗。"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable, Mapping

from PySide6.QtCore import QSize
from PySide6.QtWidgets import QPlainTextEdit

from .. import timerlog
from ..logview import LogView
from ..taskdef import STATUS_LABEL
from ..widgets import Dialog, font, vbox


class LogPageMixin:
    def _build_log_page(self) -> None:
        self.log_view = LogView(self._listed_names, (("历史", self.open_log_history), ("清空", lambda: self.table.clear())), "还没有日志")
        self.table = self.log_view.table
        self.table.on_open = self._show_uid_popup
        vbox(self.pages["log"], margins=(0, 0, 10, 0)).addWidget(self.log_view, 1)

    def _listed_names(self) -> list[str]:
        return [self.store.label(a) for a in self.store.accounts]

    def _add_log(self, acc: str, task: str, status: str, detail: str, everywhere: bool = False) -> None:
        self.table.add((time.strftime("%H:%M:%S"), acc, task, status, detail), everywhere)
        self._keep_log(acc, task, status, detail)

    def _keep_log(self, acc: str, task: str, status: str, detail: str) -> None:
        """日志页新的一条：推给 python -m zmxy.cli watch，再落盘一份——关了程序日志页就空了，“历史”里还能看；“清空”只清界面不删文件。"""
        self._ctl_push((time.strftime("%H:%M:%S"), acc, task, status, detail))
        timerlog.write(acc, task, STATUS_LABEL.get(status, status), detail or "", file=self.log_page_path())

    def log_page_path(self) -> Path:
        return timerlog.page_path(getattr(self.store, "path", None))

    def open_log_history(self) -> None:
        """“历史”：最近几天日志页的全部记录（含之前开的几次程序）。"""
        self._open_saved("日志历史", self.log_page_path, "还没有日志记录")

    def open_timer_log(self) -> None:
        """定时页的“记录”：最近几天定时执行的全部记录。"""
        self._open_saved("定时记录", timerlog.path, "还没有定时执行的记录")

    def _open_saved(self, title: str, path: Callable[[], Path], empty: str) -> None:
        """看落盘的记录，主窗口多大就尽量铺多大。"""
        dlg = Dialog(self, f"{title} · 最近 {timerlog.KEEP_DAYS} 天", (16, 14, 10, 12))
        logs = LogView(self._listed_names, (("刷新", lambda: logs.load(timerlog.rows(path()))),), empty, live=False)
        logs.setFixedSize(dlg.most().boundedTo(QSize(1100, 900)) - QSize(26, 18))  # 减掉四周的留白
        logs.load(timerlog.rows(path()))
        dlg.body.addWidget(logs)
        dlg.run()

    def _show_uid_popup(self, popup: Mapping[str, Any]) -> None:
        """UID 资料弹窗：刚查完时自动弹出；关掉后点日志那一行的“查看资料”再打开。"""
        from ..uid.ui import UidProfileDialog

        from ..uid.sheet import Sheet

        data = popup.get("sheet")
        title = str(popup.get("title") or "UID资料查询结果")
        if isinstance(data, Sheet):
            UidProfileDialog(self, data, title).run()
            return
        text = popup.get("text")
        if not isinstance(text, str) or not text:
            return
        dlg = Dialog(self, title)
        view = QPlainTextEdit(text)
        view.setReadOnly(True)
        view.setFont(font(9))
        view.setFixedSize(900, 540)
        dlg.body.addWidget(view)
        dlg.run()
