"""主窗口专用的小控件（通用控件在 widgets/）。"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QEvent, QObject, QRectF, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLineEdit, QVBoxLayout, QWidget

from ..widgets import ACCENT, BG, PICKED, SUB, Folds, Hoverable, NoteLabel, Reveal, Steady, hbox, hint, label, pill, rounded, turning_arrow, vbox


def bring_front(win: QWidget) -> None:
    win.showNormal()
    win.raise_()
    win.activateWindow()


def section_head(title: str, note: str = "") -> Any:
    """卡片上面的灰色小标题；长说明收进后面的小问号里。"""
    head = hbox(margins=(ROW_INSET + 4, 0, 4, 3))
    head.addWidget(label(title, 9, SUB))
    if note:
        head.addSpacing(6)
        head.addWidget(hint(note))
    head.addStretch(1)
    return head


ROW_HIGH = 29  # 任务行的高度：日常页在默认窗口大小下刚好不用上下滑
ROW_INSET = 8  # 行里的内容离底色边缘这么远；卡片自己再留 4，文字和小标题左对齐
PAD = (4, 3)  # 装任务行的卡片的内边距


def row_back(p: QPainter, spot: QRectF, picked: bool) -> None:
    """一行任务的底色：选中的淡蓝，鼠标停着的稍深一点。"""
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(PICKED if picked else "#EDEDF1"))
    rounded(p, spot)


class TaskRow(Hoverable):
    """任务行：点名字或空白处 = 选中这个任务（开关和按钮自己处理点击，不会传到这里）。选中的一行变淡蓝，鼠标停着的一行稍深一点。"""

    def __init__(self, on_click: Callable[[], None] | None = None) -> None:
        super().__init__()
        self.on_click, self.picked, self.steady = on_click, False, Steady()
        self.setFixedHeight(ROW_HIGH)

    def set_picked(self, on: bool) -> None:
        if on != self.picked:
            self.picked = on
            self.update()

    def mousePressEvent(self, e: Any) -> None:
        if self.on_click and e.button() == Qt.LeftButton and self.steady.real(e):
            self.on_click()

    def paintEvent(self, e: Any) -> None:
        if self.picked or self.hover and self.on_click:
            row_back(QPainter(self), QRectF(self.rect()), self.picked)


class Arrow(QWidget):
    """能展开的行右边的小箭头：收着 = ›，展开 = ⌄（和日志页一样）。"""

    def __init__(self) -> None:
        super().__init__()
        self.part = 0.0
        self.setFixedSize(12, 12)

    def turn(self, part: float) -> None:
        """展开了几成（0–1），箭头就转过去几成。"""
        self.part = part
        self.update()

    def paintEvent(self, e: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        turning_arrow(p, 6, 6, self.part, "#B4B4BA")


class FoldRow(QWidget):
    """点一下在原位展开的一行：外面一句话，细的设置在里面，展开时整块变白。外面的往 cells 放，里面的往 box 放。"""

    def __init__(self, on_click: Callable[[], None]) -> None:
        super().__init__()
        col = vbox(self)
        self.head, self.arrow = TaskRow(on_click), Arrow()
        self.head.setCursor(Qt.PointingHandCursor)
        self.cells: QHBoxLayout = hbox(self.head, margins=(ROW_INSET, 0, ROW_INSET, 0))
        col.addWidget(self.head)
        self.inner = QWidget()
        self.box: QVBoxLayout = vbox(self.inner, spacing=8, margins=(ROW_INSET, 5, ROW_INSET, 11))
        self.fold = Reveal(self.inner, moved=self._moved)  # 点了以后的收放交给这一页的 Folds
        col.addWidget(self.fold)

    def _moved(self, part: float) -> None:
        self.arrow.turn(part)
        self.update()

    def paintEvent(self, e: Any) -> None:
        if self.fold.part:
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setOpacity(self.fold.part)
            p.setBrush(QColor(BG))
            rounded(p, QRectF(self.rect()), 12)


class FoldNote(Reveal):
    """页面上的一段提示：没字时收起来不占地方；出来、换字、没了，下面的都平滑让位。"""

    def __init__(self, folds: Folds, color: str = SUB, margins: tuple[int, int, int, int] = (0, 0, 0, 0)) -> None:
        inner = QWidget()
        super().__init__(inner)
        self.folds, self.note = folds, NoteLabel("", 9, color, terms=False)
        vbox(inner, margins=margins).addWidget(self.note)

    def text(self) -> str:
        return self.note.text()

    def put(self, text: str, jump: bool = False) -> None:
        """换成这句话。jump：页面正在搭，直接到位。"""
        if text == self.text():
            return
        self.note.setText(text)
        if jump:
            self.set(bool(text))
        else:
            self.folds.turn({self: bool(text)})


class EnergyBar(QWidget):
    """时光能量条：实心一段 = 读到的能量；后面接着的浅色一段 = 预估多出来的。"""

    def __init__(self) -> None:
        super().__init__()
        self.part: float | None = None
        self.guess: float | None = None
        self.setFixedSize(150, 8)

    def set(self, part: float | None, guess: float | None = None) -> None:
        self.part, self.guess = part, guess
        self.update()

    def paintEvent(self, e: Any) -> None:
        p_ = QPainter(self)
        p_.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        p_.setPen(Qt.NoPen)
        p_.setBrush(QColor("#E3E3E8"))
        pill(p_, QRectF(0, 0, w, h))
        fills = ((self.guess, 90), (self.part, 255)) if self.guess and self.guess > (self.part or 0) else ((self.part, 255),)
        for part, alpha in fills:  # 先画浅色的预估（从头画到预估值），再把读到的实心一段盖在上面
            if part:
                color = QColor(ACCENT)
                color.setAlpha(alpha)
                p_.setBrush(color)
                pill(p_, QRectF(0, 0, max(h, int(w * min(1.0, part))), h))


class FocusDrop(QObject):
    """点了输入框以外的地方：Qt 默认不会让输入框失焦（自绘控件不抢焦点），这里把焦点收回。"""

    def eventFilter(self, obj: QObject, e: QEvent) -> bool:
        if e.type() == QEvent.MouseButtonPress:
            focus = QApplication.focusWidget()
            if isinstance(focus, QLineEdit) and obj is not focus and isinstance(obj, QWidget) and obj.window() is focus.window():
                focus.clearFocus()
        return False
