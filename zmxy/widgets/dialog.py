"""弹窗：对话框的共同外壳、提示、确认、几选一。"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPalette, QPen
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLayout, QScrollArea, QSizePolicy, QWidget

from .theme import BG, SUB, TEXT, font, measure, rounded
from .windows import center_on, hold, keep_inside, repaint_after_show, round_window
from .layout import hbox, vbox
from .text import Flow, NoteLabel, elide_label
from .controls import Hoverable, RButton
from .stage import EDGE, RADIUS, Stage


HEAD = 42  # 标题那一行的高度


class _Cross(Hoverable):
    """右上角的关闭按钮：浅灰圆底，中间一个叉。"""

    def __init__(self, command: Callable[[], None]) -> None:
        super().__init__()
        self.command = command
        self.setFixedSize(24, 24)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName("关闭")

    def mouseReleaseEvent(self, e: Any) -> None:
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.command()

    def mousePressEvent(self, _e: Any) -> None:
        """收下这一下，松开才会送到这里。"""

    def paintEvent(self, _e: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#E0E0E5" if self.hover else "#EFEFF2"))
        p.drawEllipse(self.rect())
        p.setPen(QPen(QColor(TEXT if self.hover else SUB), 1.5, Qt.SolidLine, Qt.RoundCap))
        for a, b in ((8.4, 15.6), (15.6, 8.4)):
            p.drawLine(QPointF(a, 8.4), QPointF(b, 15.6))


class _Head(QWidget):
    """弹窗最上面：左边标题，右边关闭。弹窗自己是一个窗口时，按住这一行能拖。"""

    def __init__(self, dlg: "Dialog", title: str, left: int) -> None:
        super().__init__()
        self.dlg = dlg
        self.setFixedHeight(HEAD)
        row = hbox(self, spacing=12, margins=(left, 14, 14, 4))
        row.addWidget(elide_label(title, 11, bold=True), 1)
        row.addWidget(_Cross(dlg.dismiss))

    def mousePressEvent(self, e: Any) -> None:
        if e.button() == Qt.LeftButton and self.dlg.isWindow():
            self.dlg.windowHandle().startSystemMove()


class _Box(QWidget):
    """装内容的那块：它变大变小，弹窗当场跟着变。"""

    def __init__(self, dlg: "Dialog") -> None:
        super().__init__()
        self.dlg = dlg

    def resizeEvent(self, e: Any) -> None:
        super().resizeEvent(e)
        self.dlg.fit()


class _Room(QScrollArea):
    """内容平时有多大就占多大；主窗口缩得太小放不下时，只露出放得下的那么多，里面能滚。"""

    def __init__(self, box: QWidget, most: Callable[[], QSize]) -> None:
        super().__init__()
        self.most = most
        self.setFrameShape(QFrame.NoFrame)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setWidget(box)
        box.setAutoFillBackground(False)  # 滚动区会让里面自己刷底色：关掉，圆角才透得出来
        self.viewport().setAutoFillBackground(False)

    def sizeHint(self) -> QSize:
        want, most = self.widget().layout().totalSizeHint(), self.most()
        bar = self.verticalScrollBar().sizeHint().width()
        wide, tall = want.width() > most.width(), want.height() > most.height()
        return QSize(want.width() + bar * tall, want.height() + bar * wide).boundedTo(most)

    minimumSizeHint = sizeHint


class Dialog(QDialog):
    """弹窗：自己画标题和关闭按钮，不用系统的标题栏。子类把内容放进 self.body。

    平时放在主窗口里面（见 stage.Stage），点外面就关；主窗口没开着（还没激活、最小化了）时自己当一个窗口。
    light=False：点外面不关，关掉会丢东西的才这样（验证码、兑换码）。"""

    def __init__(self, master: QWidget | None, title: str, margins: tuple[int, int, int, int] = (24, 18, 24, 18), light: bool = True) -> None:
        super().__init__(master, Qt.Dialog | Qt.FramelessWindowHint)
        repaint_after_show(self)
        self._own, self._light, self._framed = self.windowFlags(), light, True
        self._stage: Stage | None = None
        self._start: Any = None  # 打开时的内容，见 edits
        pal = self.palette()
        pal.setColor(QPalette.Window, QColor(BG))
        self.setPalette(pal)
        self.setAutoFillBackground(True)
        self.setWindowTitle(title)
        whole = vbox(self)
        whole.setSizeConstraint(QLayout.SetFixedSize)
        whole.addWidget(_Head(self, title, margins[0]))
        box = _Box(self)
        self.body = vbox(box, margins=(margins[0], max(0, margins[1] - 8), *margins[2:]))
        self.body.setSizeConstraint(QLayout.SetFixedSize)
        self._space = _Room(box, self.most)
        whole.addWidget(self._space)
        self.on_return: Callable[[], None] | None = None

    # ---- 打开
    def _host(self) -> QWidget | None:
        """放进哪个窗口里；没有合适的 = None，自己当一个窗口。"""
        master = self.parentWidget()
        top = master.window() if master is not None else None
        return top if top is not None and top.isVisible() and not top.isMinimized() and not isinstance(top, QDialog) else None

    def most(self) -> QSize:
        """内容最多能有多大（不含标题那一行）。"""
        host = self._host()
        room = host.size() if host is not None else hold(self.screen()).availableSize()
        return QSize(room.width() - 2 * EDGE, room.height() - 2 * EDGE - HEAD)

    def fit(self) -> None:
        """按现在的内容当场定好大小。"""
        self.body.activate()
        self._space.updateGeometry()
        self.layout().activate()

    def exec(self) -> int:
        self._start = self.edits()
        top = self._host()
        if top is None:
            self.fit()
            center_on(self, self.parentWidget())
            return super().exec()
        self._stage = Stage(top, self)
        self.setAutoFillBackground(False)  # 底色和圆角在 paintEvent 里画
        self.fit()
        self._stage.show()
        try:
            return super().exec()
        finally:
            self._stage.leave()

    def run(self) -> None:
        self.exec()

    def go_back(self, master: QWidget | None) -> None:
        """从主窗口里拿出来（Stage.leave 调），还是原来那个上级的弹窗，藏着。"""
        self._stage = None
        self.setParent(master, self._own)
        self.setAutoFillBackground(True)

    def showEvent(self, e: Any) -> None:
        super().showEvent(e)
        if self._stage is not None:
            self._stage.enter()
        elif not e.spontaneous():
            self._framed = round_window(self, "#DCDCE2")

    # ---- 关掉
    def edits(self) -> Any:
        """要点“完成”才存的内容。关掉时和打开时不一样，就先问要不要保存；没有这种内容的弹窗不用管。"""
        return None

    def dismiss(self) -> None:
        """点了右上角的叉、弹窗外面，或者按了 Esc。“取消”按钮不走这里，直接关。"""
        picked = 0 if self.edits() == self._start else ask_choice(
            self, "还没保存", "改过的内容要保存吗？", (("不保存", "plain"), ("保存", "primary")), "继续改")
        if picked == 0:
            self.reject()
        elif picked == 1 and self.on_return:
            self.on_return()

    def clicked_outside(self) -> None:
        if self._light:
            self.dismiss()

    def keyPressEvent(self, e: Any) -> None:
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            if self.on_return:
                self.on_return()
        elif e.key() == Qt.Key_Escape:
            self.dismiss()
        else:
            super().keyPressEvent(e)

    # ---- 大小、画面
    def resizeEvent(self, e: Any) -> None:
        """内容变多变少（选了翅膀、切了页签）窗口大小跟着变：标题留在原来的位置，只有下半截要掉到外面了才往上挪。"""
        super().resizeEvent(e)
        if self._stage is not None:
            self._stage.place(keep_top=True)
        elif self.isVisible() and e.oldSize().isValid():
            keep_inside(self, self.x() - (self.width() - e.oldSize().width()) // 2, self.y())

    def paintEvent(self, _e: Any) -> None:
        p = QPainter(self)
        if self._stage is not None:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(BG))
            rounded(p, QRectF(self.rect()), RADIUS)
        elif not self._framed:  # 旧系统不给圆角和细边：自己画一条直角边
            p.setPen(QColor("#D8D8DE"))
            p.drawRect(0, 0, self.width() - 1, self.height() - 1)

    def buttons(self, ok: str, on_ok: Callable[[], None], cancel: str | None = "取消", top: int = 18, width: int = 76) -> QHBoxLayout:
        """最下面一行：右边确认，左边取消。返回这一行的布局（左边还能再放东西）。"""
        self.body.addSpacing(top)
        row = hbox()
        row.addStretch(1)
        if cancel is not None:
            row.addWidget(RButton(cancel, self.reject, "plain", width=width))
            row.addSpacing(8)
        row.addWidget(RButton(ok, on_ok, "primary", width=width))
        self.body.addLayout(row)
        return row


def _message(master: QWidget | None, title: str, text: str) -> Dialog:
    """提示框的共同部分：一段文字，按钮由调用方往下放。"""
    dlg = Dialog(master, title, (24, 20, 24, 18))
    dlg.body.addWidget(NoteLabel(text, 10, TEXT, width=max(240, Flow(text, 10, False).snug(400).width), terms=False))
    dlg.body.addSpacing(18)
    return dlg


def _ask(master: QWidget | None, title: str, text: str, ok: str, cancel: str | None, kind: str = "primary") -> bool:
    """自绘的提示框：右边确认，左边取消（cancel=None 就只有一个按钮）。点确认返回 True，取消或关闭返回 False。"""
    dlg = _message(master, title, text)
    row = hbox()
    row.addStretch(1)
    if cancel is not None:
        row.addWidget(RButton(cancel, dlg.reject, "plain", width=84))
        row.addSpacing(10)
    else:
        dlg.on_return = dlg.accept  # 只有一个按钮时回车就是它；要确认的不绑回车，免得手快按掉
    row.addWidget(RButton(ok, dlg.accept, kind, width=84))
    dlg.body.addLayout(row)
    return dlg.exec() == QDialog.Accepted


def ask_choice(master: QWidget | None, title: str, text: str, options: tuple[tuple[str, str], ...], cancel: str) -> int | None:
    """几个按钮的选择框：最左边取消，后面按 options 的 (文字, 样式) 排。返回点的是第几个（从 0 起）；取消或关闭返回 None。"""
    dlg = _message(master, title, text)
    row = hbox()
    row.addStretch(1)
    row.addWidget(RButton(cancel, dlg.reject, "plain", width=72))
    for i, (text, kind) in enumerate(options):
        row.addSpacing(10)
        row.addWidget(RButton(text, lambda i=i: dlg.done(CHOICE_BASE + i), kind, width=max(84, measure(font(10), text) + 28)))
    dlg.body.addLayout(row)
    code = dlg.exec()
    return code - CHOICE_BASE if code >= CHOICE_BASE else None


CHOICE_BASE = 10  # ask_choice 的返回码从这里起（0 / 1 是 Qt 自己的取消 / 确认）


def ask_confirm(master: QWidget | None, title: str, text: str, ok: str, cancel: str, danger: bool = False) -> bool:
    """两个按钮的确认框：左边取消，右边确认。点确认返回 True，取消或关闭返回 False。danger：删除、重置这类，确认按钮是红色。"""
    return _ask(master, title, text, ok, cancel, "danger" if danger else "primary")


def notice(master: QWidget | None, title: str, text: str, ok: str = "好") -> None:
    """只有一个按钮的提示框（提示、警告、出错都用它）。"""
    _ask(master, title, text, ok, None)
