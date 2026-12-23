"""排版：横排、竖排、放不下就折行、可滚动的一页、拆掉布局里的东西。"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLayout, QScrollArea, QVBoxLayout, QWidget

from .theme import fit
from .text import hint


class FlowLayout(QLayout):
    """从左往右排，一行放不下就折到下一行；每个控件按自己的宽度，不和别的行对齐，右边不留硬凑出来的空白。"""

    def __init__(self, parent: QWidget | None = None, hspace: int = 24, vspace: int = 4) -> None:
        super().__init__(parent)
        self.setContentsMargins(0, 0, 0, 0)
        self.items: list[Any] = []
        self.hspace, self.vspace = hspace, vspace

    def addItem(self, item: Any) -> None:
        self.items.append(item)

    def count(self) -> int:
        return len(self.items)

    def itemAt(self, i: int) -> Any:
        return self.items[i] if 0 <= i < len(self.items) else None

    def takeAt(self, i: int) -> Any:
        return self.items.pop(i) if 0 <= i < len(self.items) else None

    def expandingDirections(self) -> Qt.Orientations:
        return Qt.Orientations(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._place(QRectF(0, 0, width, 0).toRect(), False)

    def setGeometry(self, rect: Any) -> None:
        super().setGeometry(rect)
        self._place(rect, True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self.items:
            size = size.expandedTo(item.minimumSize())
        return size

    def _place(self, rect: Any, apply: bool) -> int:
        x, y, line = rect.x(), rect.y(), 0
        for item in self.items:
            if item.widget() is not None and item.widget().isHidden():
                continue  # 藏起来的不占位置
            hint = item.sizeHint()
            if x > rect.x() and x + hint.width() > rect.right() + 1:
                x, y, line = rect.x(), y + line + self.vspace, 0
            if apply:
                item.setGeometry(QRectF(x, y, hint.width(), hint.height()).toRect())
            x += hint.width() + self.hspace
            line = max(line, hint.height())
        return y + line - rect.y()


def hbox(parent: QWidget | None = None, spacing: int = 0, margins: tuple[int, int, int, int] = (0, 0, 0, 0)) -> QHBoxLayout:
    lay = QHBoxLayout(parent) if parent is not None else QHBoxLayout()
    lay.setContentsMargins(*margins)
    lay.setSpacing(spacing)
    return lay


def vbox(parent: QWidget | None = None, spacing: int = 0, margins: tuple[int, int, int, int] = (0, 0, 0, 0)) -> QVBoxLayout:
    lay = QVBoxLayout(parent) if parent is not None else QVBoxLayout()
    lay.setContentsMargins(*margins)
    lay.setSpacing(spacing)
    return lay


def scroll_page() -> tuple[QScrollArea, QVBoxLayout]:
    """一页内容：比窗口高就滚动，不把行压扁。返回（滚动区, 往里加东西的竖排布局）。"""
    area = QScrollArea()
    area.setFrameShape(QFrame.NoFrame)
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    inner = QWidget()
    area.setWidget(inner)
    inner.setAutoFillBackground(False)  # 滚动区会让里面自己刷底色：关掉，透出页面的底色
    return area, vbox(inner)


def steady_width(area: QScrollArea, lay: QVBoxLayout, gutter: int = 10) -> None:
    """滚动条出现时占右边的空位，不挤内容：各页的卡片一样宽。gutter = 滚动条的宽度。"""
    def fit(_low: int, high: int) -> None:
        m = lay.contentsMargins()
        lay.setContentsMargins(m.left(), m.top(), 0 if high else gutter, m.bottom())

    area.verticalScrollBar().rangeChanged.connect(fit)
    fit(0, 0)


def clear_layout(lay: QLayout) -> None:
    """把布局里的东西全部拆掉（控件销毁，子布局递归）。

    先 hide 再拆：控件刚加进显示着的布局时，Qt 排了一个“稍后显示”；还没轮到就 setParent(None)，
    它会被当成独立窗口显示出来（桌面上冒出没有边框的小窗口，比如 UID 资料的“没有找到”）。"""
    while lay.count():
        item = lay.takeAt(0)
        w = item.widget()
        if w is not None:
            w.hide()
            w.setParent(None)
            w.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())
