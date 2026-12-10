"""UID 资料弹窗（2026-11-14 重做）：左边分类，右边卡片；顶上名字、角色、战力；搜索跨全部分类。

内容全部来自 sheet.Sheet，这里只管摆：普通分组两列卡片（名字按品质着色、右上角标签、几行详情），
只有名字和数量的分组（背包、丹药）三列紧凑排。一组太多时先显示一部分，点“显示其余”再全摆出来。
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QGridLayout, QLabel, QWidget

from . import sheet as sh
from ..widgets import (SUB, TEXT, Card, Chip, Dialog, Field, RButton, clear_layout, elide_label, hbox, label,
                       scroll_page, vbox)

FIRST = 90  # 一组先摆这么多
WIDTH, HEIGHT = 820, 540
PADX = 12
CARD_W = (WIDTH - 14 - 10 - 8) // 2  # 去掉滚动条、右边距、两列间距
INNER = CARD_W - 2 * PADX


def _wrap(text: str, width: int, size: int = 9, color: str = SUB, bold: bool = False) -> QLabel:
    """会折行的文字：宽度定死、高度按折行算好（网格里的折行标签不定宽会被压扁）。可以选中复制。"""
    w = label(text, size, color, bold)
    w.setWordWrap(True)
    w.setTextInteractionFlags(Qt.TextSelectableByMouse)
    w.setContextMenuPolicy(Qt.NoContextMenu)
    w.setFixedWidth(width)
    w.setFixedHeight(w.heightForWidth(width))
    return w


def item_card(item: sh.Item) -> Card:
    card = Card(padx=PADX, pady=8, radius=10)
    card.setFixedWidth(CARD_W)
    col = card.box()
    col.setSpacing(3)
    top = hbox(spacing=8)
    tag = label(item.tag, 9, SUB) if item.tag else None
    room = INNER - (tag.sizeHint().width() + 8 if tag else 0)
    top.addWidget(_wrap(item.name, room, 10, item.color or TEXT, bold=True), 0, Qt.AlignTop)
    top.addStretch(1)
    if tag:
        top.addWidget(tag, 0, Qt.AlignTop)
    col.addLayout(top)
    for line in item.lines:
        col.addWidget(_wrap(line, INNER))
    return card


class ItemRow(QWidget):
    """紧凑一行：名字（太长省略，鼠标停留看全）+ 右边灰色标签。"""

    def __init__(self, item: sh.Item) -> None:
        super().__init__()
        box = hbox(self, spacing=6, margins=(8, 3, 8, 3))
        name = elide_label(item.name, 9, item.color or TEXT)
        name.setToolTip("\n".join([item.name, *item.lines]))
        box.addWidget(name, 1)
        if item.tag:
            box.addWidget(label(item.tag, 9, SUB))


class UidProfileDialog(Dialog):
    def __init__(self, master: QWidget | None, data: sh.Sheet, title: str = "UID资料查询") -> None:
        super().__init__(master, title, (18, 14, 18, 14))
        self.sheet = data
        self.page = 0
        head = hbox(spacing=10)
        names = vbox(spacing=2)
        names.addWidget(label(data.name, 14, bold=True))
        for line in data.head:
            names.addWidget(label(line, 10))
        if data.query:
            names.addWidget(label(data.query, 9, SUB))
        head.addLayout(names, 1)
        head.addWidget(RButton("复制全部", self.copy_all, "plain", width=88, height=30, size=9), 0, Qt.AlignTop)
        self.body.addLayout(head)
        self.body.addSpacing(10)
        main = hbox(spacing=14)
        nav = vbox(spacing=6)
        self.tabs: list[Chip] = []
        for i, page in enumerate(data.pages):
            chip = Chip(f"{page.title}  {page.count()}", i == 0, lambda i=i: self.select(i), width=118, height=34)
            self.tabs.append(chip)
            nav.addWidget(chip)
        nav.addStretch(1)
        main.addLayout(nav)
        right = vbox(spacing=8)
        later = QTimer(self, singleShot=True, interval=200, timeout=self.refresh)
        self.search = Field(width=WIDTH, height=32, on_change=later.start)
        self.search.setPlaceholderText("搜索名字或详情（全部分类）")
        self.search.setContextMenuPolicy(Qt.NoContextMenu)
        right.addWidget(self.search)
        self.area, self.content = scroll_page()
        self.content.setContentsMargins(0, 0, 10, 0)
        self.content.setSpacing(6)
        self.area.setFixedSize(WIDTH, HEIGHT)
        right.addWidget(self.area)
        main.addLayout(right)
        self.body.addLayout(main)
        self.body.addSpacing(10)
        bottom = hbox()
        bottom.addStretch(1)
        bottom.addWidget(RButton("关闭", self.accept, "primary", width=76))
        self.body.addLayout(bottom)
        self.refresh()

    def select(self, index: int) -> None:
        self.page = index
        for i, chip in enumerate(self.tabs):
            chip.set(i == index)
        if self.search.get():
            self.search.set("")  # 点分类 = 回到浏览
        self.refresh()

    def refresh(self) -> None:
        clear_layout(self.content)
        needle = self.search.get().strip().casefold()
        if needle:
            groups = [(f"{page.title} · {g.title}", g, [i for i in g.items if needle in i.text().casefold()])
                      for page in self.sheet.pages for g in page.groups]
            groups = [x for x in groups if x[2]]
            if not groups:
                self.content.addWidget(label("没有找到", 10, SUB))
        else:
            page = self.sheet.pages[self.page] if self.sheet.pages else sh.Page("")
            groups = [(g.title, g, g.items) for g in page.groups]
        for title, group, items in groups:
            self._group(title, group, items)
        self.content.addStretch(1)
        self.area.verticalScrollBar().setValue(0)

    def _group(self, title: str, group: sh.Group, items: list[sh.Item]) -> None:
        head = hbox(spacing=8, margins=(2, 8, 0, 2))
        head.addWidget(label(title, 10, bold=True))
        note = group.note or (f"{len(items)} 项" if len(items) > 6 else "")
        if note:
            head.addWidget(label(note, 9, SUB))
        head.addStretch(1)
        self.content.addLayout(head)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6 if not group.compact else 0)
        self.content.addLayout(grid)
        self._fill(grid, group, items, 0, min(len(items), FIRST))
        if len(items) > FIRST:
            more = RButton(f"显示其余 {len(items) - FIRST} 个", lambda: None, "side", height=26, size=9)
            more.command = lambda g=grid, b=more: (b.hide(), self._fill(g, group, items, FIRST, len(items)))
            self.content.addWidget(more, 0, Qt.AlignLeft)

    @staticmethod
    def _fill(grid: QGridLayout, group: sh.Group, items: list[sh.Item], start: int, end: int) -> None:
        cols = 3 if group.compact else 2
        for i in range(start, end):
            if group.compact:
                grid.addWidget(ItemRow(items[i]), i // cols, i % cols)
            else:  # 卡片按自己的高度，不被同一行更高的那张拉长
                grid.addWidget(item_card(items[i]), i // cols, i % cols, Qt.AlignTop)
        for c in range(cols):
            grid.setColumnStretch(c, 1)

    def copy_all(self) -> None:
        QGuiApplication.clipboard().setText(self.sheet.text())
