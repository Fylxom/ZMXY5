"""日志的一整块：上面筛选（账号、全部 / 有问题的）和几个按钮，下面是日志表。日志页、历史、定时记录长一个样。"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Callable, Iterable

from PySide6.QtWidgets import QWidget

from .logtable import DAY, LogTable
from .logtext import Row
from .widgets import RButton, Segmented, Select, hbox, vbox

ALL = "全部账号"  # 筛选下拉框里“不筛选”那一项


def day_text(day: str, today: date) -> str:
    """"2026-12-23" → “12月23日 今天”；认不出原样返回。"""
    try:
        d = date.fromisoformat(day)
    except ValueError:
        return day
    near = {today: " 今天", today - timedelta(days=1): " 昨天", today - timedelta(days=2): " 前天"}.get(d, "")
    return f"{d.month}月{d.day}日{near}"


class LogView(QWidget):
    def __init__(self, listed: Callable[[], list[str]], buttons: Iterable[tuple[str, Callable[[], None]]], empty: str, live: bool = True) -> None:
        """listed：账号列表的顺序（下拉框照它排，不按谁先出日志）。"""
        super().__init__()
        self.listed = listed
        self.table = LogTable(empty, live)
        # 账号多了一排按钮放不下（2026-11-21 用户反馈）：账号用下拉框
        self.who = Select([ALL], ALL, width=150, height=24, size=9, command=self._filter)
        self.kind = Segmented([("全部", ""), ("有问题的", "bad")], "", self._filter, height=24, size=9)
        col, head = vbox(self), hbox(spacing=8)
        head.addWidget(self.who)
        head.addWidget(self.kind)
        head.addStretch(1)
        for text, command in (*buttons, ("复制全部", self.table.copy_all)):
            head.addWidget(RButton(text, command, "ghost", height=24, size=9))
        col.addLayout(head)
        col.addSpacing(8)
        col.addWidget(self.table, 1)
        self.table.on_accounts = self._accounts_changed

    def _filter(self) -> None:
        self.table.set_filter(None if self.who.get() == ALL else self.who.get(), self.kind.get() == "bad")

    def _accounts_changed(self, names: list[str]) -> None:
        listed = self.listed()
        names = sorted(names, key=lambda n: listed.index(n) if n in listed else len(listed))
        if self.who.get() != ALL and self.who.get() not in names:
            self.who.set(ALL)
            self.table.set_filter(None)
        self.who.names = [ALL, *names]

    def load(self, found: Iterable[tuple[str, Row]], today: date | None = None) -> None:
        """换成落盘的记录 [(日期, 行)]，每天前面一行日期；选着的账号还在就接着只看它。"""
        keep, rows, last = self.who.get(), [], None
        for day, row in found:
            if day != last:
                rows.append(("", "", "", DAY, day_text(day, today or date.today())))
                last = day
            rows.append(row)
        self.table.fill(rows)
        if keep in self.who.names:
            self.who.set(keep)
        self._filter()
