"""浮层：下拉框和它的菜单、右键菜单。"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget

from .theme import ACCENT, LINE, SUB, TEXT, fit, font, frame, measure, pill, rounded
from .windows import hold, repaint_after_show, round_window
from .text import label
from .controls import Hoverable


# ---- 浮层：下拉菜单、右键菜单
MENU_ROW = 5  # 菜单里选中那一行的圆角：外框是系统给的 8，里面缩进 5，圆角要比外框小才顺


class _Popup(QWidget):
    """白底浮层的共同部分：点别处 / Esc / 切走就收起（Qt 的 Popup 窗口自己管）。"""

    def __init__(self, parent: QWidget, w: int, h: int) -> None:
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint)
        repaint_after_show(self)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setMouseTracking(True)
        self.setFixedSize(w, h)
        self.rounded = round_window(self, "#DCDCE2")
        self.hover = -1

    def show_at(self, x: int, y: int, above: int | None = None) -> None:
        """放在 (x, y)；下面放不下时：above 给了就贴着它的上边向上弹，否则往上挪到放得下。"""
        screen = hold(QGuiApplication.screenAt(QPoint(x, y)) or QGuiApplication.primaryScreen())
        area = screen.availableGeometry()
        if y + self.height() + 2 > area.bottom():
            y = above - self.height() if above is not None else area.bottom() - self.height() - 4
        self.move(max(area.left(), min(x, area.right() - self.width() - 4)), max(area.top(), y))
        self.show()

    def _frame(self, p: QPainter) -> None:
        p.fillRect(self.rect(), QColor("#FFFFFF"))
        if not self.rounded:
            p.setPen(QColor("#D8D8DE"))
            p.drawRect(0, 0, self.width() - 1, self.height() - 1)

    def mouseMoveEvent(self, e: Any) -> None:
        i = self._row_at(e.position())
        if i != self.hover:
            self.hover = i
            self.update()

    def leaveEvent(self, e: Any) -> None:
        self.hover = -1
        self.update()


class _SelectMenu(_Popup):
    RH, PAD = 34, 5

    def __init__(self, owner: "Select") -> None:
        self.owner, self.names, self.cur = owner, owner.names, owner.value
        self.rows = min(len(self.names), 8)
        super().__init__(owner, max(owner.width(), 160), self.rows * self.RH + 2 * self.PAD)
        self.scrolls = len(self.names) > self.rows
        self.top = max(0, min(self.names.index(self.cur) - self.rows // 2, len(self.names) - self.rows)) if self.scrolls and self.cur in self.names else 0

    def _row_at(self, pos: QPointF) -> int:
        y = pos.y() - self.PAD
        i = int(y // self.RH) + self.top
        return i if 0 <= y < self.rows * self.RH and 0 <= i < len(self.names) else -1

    def wheelEvent(self, e: Any) -> None:
        if self.scrolls:
            self.top = max(0, min(self.top + (-1 if e.angleDelta().y() > 0 else 1), len(self.names) - self.rows))
            self.hover = self._row_at(e.position())
            self.update()

    def mousePressEvent(self, e: Any) -> None:
        if not self.rect().contains(e.position().toPoint()):  # 点在菜单外：收起
            self.close()
            return
        i = self._row_at(e.position())
        if i >= 0:
            self.close()
            self.owner._pick(self.names[i])

    def closeEvent(self, e: Any) -> None:
        self.owner._closed()
        super().closeEvent(e)

    def paintEvent(self, e: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        self._frame(p)
        w, h, rh, pad = self.width(), self.height(), self.RH, self.PAD
        f, small = font(10), font(9)
        right = w - (22 if self.scrolls else 16)  # 文字右边界（要滚动时给滚动条让位）
        for i, name in enumerate(self.names):
            top = pad + (i - self.top) * rh
            if not -rh < top < h:
                continue
            on = name == self.cur
            if on or i == self.hover:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#E3EDFF" if on and i == self.hover else "#EEF4FF" if on else "#F2F2F5"))
                rounded(p, QRectF(5, top + 1, w - 10 - (6 if self.scrolls else 0), rh - 2), MENU_ROW)
            main, _, sub = name.partition("\t")
            sub_w = measure(small, sub) + 12 if sub else 0
            if sub:
                p.setFont(small)
                p.setPen(QColor("#6F9BE8" if on else SUB))
                p.drawText(QRectF(16, top, right - 16, rh), Qt.AlignRight | Qt.AlignVCenter, sub)
            p.setFont(f)
            p.setPen(QColor(ACCENT if on else TEXT))
            p.drawText(QRectF(16, top, right - 16 - sub_w, rh), Qt.AlignLeft | Qt.AlignVCenter, fit(f, main, right - 16 - sub_w))
        if self.scrolls:  # 细滚动条：只是位置提示，滚轮滚动
            span = h - 2 * pad
            bar = max(24, span * self.rows // len(self.names))
            at = pad + (span - bar) * self.top // (len(self.names) - self.rows)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#C9C9CF"))
            pill(p, QRectF(w - 7, at, 3, bar))


class Select(Hoverable):
    """圆角下拉框：点开弹出菜单。get() 是选中的名字。名字里 \\t 后面的部分是灰色小字（菜单里靠右对齐）。"""

    def __init__(self, names: list[str], value: str, width: int = 260, height: int = 32, size: int = 10,
                 command: Callable[[], None] | None = None) -> None:
        super().__init__()
        self.names, self.value, self.command, self.f = names, value, command, font(size)
        self.pop = None
        self.setFixedSize(width, height)
        self.setCursor(Qt.PointingHandCursor)

    def get(self) -> str:
        return self.value

    def set(self, value: str) -> None:
        self.value = value
        self.update()

    def _pick(self, name: str) -> None:
        if name != self.value:
            self.value = name
            self.update()
            if self.command:
                self.command()

    def _closed(self) -> None:
        self.pop = None
        self.update()

    def mousePressEvent(self, e: Any) -> None:
        if e.button() != Qt.LeftButton or not self.names:
            return
        self.pop = _SelectMenu(self)
        at = self.mapToGlobal(QPoint(0, 0))
        self.pop.show_at(at.x(), at.y() + self.height() + 5, above=at.y() - 5)
        self.update()

    def paintEvent(self, e: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        small, opened = h < 30, self.pop is not None  # 行上的小号下拉：边距收紧；展开时：蓝色描边，箭头朝上
        frame(p, QRectF(self.rect()), opened, self.hover)
        left, right = (9 if small else 12), w - (24 if small else 40)
        main, _, sub = self.value.partition("\t")
        if sub and not small:
            p.setFont(font(9))
            p.setPen(QColor(SUB))
            p.drawText(QRectF(left, 0, right - left, h), Qt.AlignRight | Qt.AlignVCenter, sub)
            right -= measure(font(9), sub) + 10
        p.setFont(self.f)
        p.setPen(QColor(TEXT))
        p.drawText(QRectF(left, 0, right - left, h), Qt.AlignLeft | Qt.AlignVCenter, fit(self.f, main, right - left))
        x, y, d, s = w - (12 if small else 18), h / 2, (3 if small else 4), (-1 if opened else 1)  # 右侧的小箭头
        pen = QPen(QColor(ACCENT if opened else SUB), 1.5)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.drawPolyline([QPointF(x - d, y - s * d / 2), QPointF(x, y + s * d / 2), QPointF(x + d, y - s * d / 2)])


class _MenuPopup(_Popup):
    RH, GAP, PAD = 30, 9, 5

    def __init__(self, parent: QWidget, items: list[dict[str, Any] | None]) -> None:
        self.items, self.tops, h = items, [], self.PAD
        for it in items:
            self.tops.append(h)
            h += self.RH if it else self.GAP
        w = max(128, max((measure(font(9), it["label"]) for it in items if it), default=0) + 40)
        super().__init__(parent, w, h + self.PAD)

    def _row_at(self, pos: QPointF) -> int:
        for i, (it, top) in enumerate(zip(self.items, self.tops)):
            if it is not None and top <= pos.y() < top + self.RH:
                return i
        return -1

    def mousePressEvent(self, e: Any) -> None:
        i = self._row_at(e.position()) if self.rect().contains(e.position().toPoint()) else -1
        if i < 0:
            if not self.rect().contains(e.position().toPoint()):
                self.close()
            return
        if self.items[i]["state"] == "normal":
            self.close()
            self.items[i]["command"]()

    def paintEvent(self, e: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        self._frame(p)
        w = self.width()
        p.setFont(font(9))
        for i, (it, top) in enumerate(zip(self.items, self.tops)):
            if it is None:
                p.setPen(QColor(LINE))
                p.drawLine(12, top + self.GAP // 2, w - 12, top + self.GAP // 2)
                continue
            on = it["state"] == "normal"
            if on and i == self.hover:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#F2F2F5"))
                rounded(p, QRectF(5, top + 1, w - 10, self.RH - 2), MENU_ROW)
            p.setPen(QColor(TEXT if on else "#B8B8BD"))
            p.drawText(QRectF(16, top, w - 32, self.RH), Qt.AlignLeft | Qt.AlignVCenter, it["label"])


class PopupMenu:
    """自绘的右键菜单：白色圆角浮层，悬停高亮；点一项执行并收起，点别处 / Esc / 切走收起。序号把分隔线算在内。"""

    def __init__(self, master: QWidget) -> None:
        self.master = master
        self.items: list[dict[str, Any] | None] = []  # None = 分隔线

    def add_command(self, label: str, command: Callable[[], None]) -> None:
        self.items.append({"label": label, "command": command, "state": "normal"})

    def add_separator(self) -> None:
        self.items.append(None)

    def entryconfigure(self, index: int, state: str) -> None:
        self.items[index]["state"] = state

    def popup(self, pos: QPoint) -> None:
        _MenuPopup(self.master, self.items).show_at(pos.x(), pos.y())
