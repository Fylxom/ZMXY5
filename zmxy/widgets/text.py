"""文字：标签、放不下就省略的摘要、可点的“选了什么 ›”、长说明的折行排版、悬停说明和小问号。"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QGuiApplication, QPainter, QPalette, QPen, QTextCharFormat, QTextLayout, QTextOption
from PySide6.QtWidgets import QLabel, QWidget

from .theme import ACCENT, FAINT, SUB, TEXT, fit, font, measure, set_fg
from .windows import hold, repaint_after_show, round_window


def label(text: str = "", size: int = 10, color: str = TEXT, bold: bool = False) -> QLabel:
    """只当纯文字显示。QLabel 默认会把像 HTML 的字当网页排版：对方昵称、联盟名、更新说明里写一句 <img src="//别人的电脑/x.png">，
    一显示就会去连那台电脑（Windows 会把登录凭据的哈希发过去）。真要上色的地方自己 setTextFormat(Qt.RichText)，插进去的字先 html.escape。"""
    w = QLabel()
    w.setTextFormat(Qt.PlainText)  # 要在放字以前设
    w.setText(text)
    w.setFont(font(size, bold))
    set_fg(w, color)
    return w


class ElideLabel(QLabel):
    """单行灰字摘要：位置够时和普通 QLabel 一样；被挤窄时末尾显示省略号（鼠标停上去看全文），不把右边的按钮挤出窗口。
    全文用自己画的说明浮层（和“说明”同一个），Qt 自带的 setToolTip 在这个窗口里不弹。"""

    def __init__(self, text: str = "") -> None:
        super().__init__()
        self.setTextFormat(Qt.PlainText)  # 原因见 label
        tip(self)
        self.setText(text)

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())

    def setText(self, text: str) -> None:
        super().setText(text)
        self._sync_tip()

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._sync_tip()

    def _sync_tip(self) -> None:
        cut = measure(self.font(), self.text()) > self.width()
        set_tip(self, self.text() if cut else "")

    def paintEvent(self, _event: Any) -> None:
        p = QPainter(self)
        p.setFont(self.font())
        p.setPen(self.palette().color(QPalette.WindowText))
        p.drawText(self.rect(), int(self.alignment()), fit(self.font(), self.text(), self.width()))


def elide_label(text: str = "", size: int = 10, color: str = TEXT, bold: bool = False) -> ElideLabel:
    w = ElideLabel(text)
    w.setFont(font(size, bold))
    set_fg(w, color)
    return w


class PickLabel(ElideLabel):
    """行上“选了什么 ›”：灰字就是入口，点一下打开选择，鼠标移上去变蓝。还没选的颜色更淡。"""

    ARROW = 12

    def __init__(self, command: Callable[[], None]) -> None:
        super().__init__("")
        self.command, self.hover = command, False
        self.setFont(font(9))
        self.setCursor(Qt.PointingHandCursor)

    def sizeHint(self) -> QSize:
        return QSize(measure(self.font(), self.text()) + self.ARROW + 1, 22)

    def minimumSizeHint(self) -> QSize:
        return QSize(self.ARROW, 22)

    def _sync_tip(self) -> None:
        set_tip(self, self.text() if measure(self.font(), self.text()) > self.width() - self.ARROW else "")

    def enterEvent(self, e: Any) -> None:
        self.hover = True
        self.update()

    def leaveEvent(self, e: Any) -> None:
        self.hover = False
        self.update()

    def mousePressEvent(self, e: Any) -> None:
        if e.button() == Qt.LeftButton:
            self.command()

    def paintEvent(self, _event: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h, room = self.width(), self.height(), self.width() - self.ARROW
        empty = self.text().startswith(("未选择", "未设置", "没填"))
        p.setFont(self.font())
        p.setPen(QColor(ACCENT if self.hover else FAINT if empty else SUB))
        p.drawText(QRectF(0, 0, room, h), Qt.AlignRight | Qt.AlignVCenter, fit(self.font(), self.text(), room))
        pen = QPen(QColor(ACCENT if self.hover else "#B4B4BA"), 1.4)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        x, y = w - 5.5, h / 2 + 0.5
        p.drawPolyline([QPointF(x, y - 3.5), QPointF(x + 3.5, y), QPointF(x, y + 3.5)])


# ---- 说明文字
class Flow:
    """一段说明文字的排版：按给定宽度折行、算出准确高度、画出来。说明浮层、弹窗里的说明、提示框都用它。

    折行交给 QTextLayout：逗号句号不会跑到行首，数字和英文不会从中间拆开。
    “词：”开头的一段把词加粗；“· ”开头的一段是一条，折行后对齐到圆点后面；空行 = 两段之间多空一点。"""

    LEAD, GAP, BLANK, INDENT = 3, 5, 7, 12  # 行距、段距、空行多出来的、圆点后面缩进

    def __init__(self, text: str, size: int = 10, terms: bool = True) -> None:
        self.size, self.width, self.height, self.used, self.count = size, 0, 0, 0, 0
        self.step = QFontMetrics(font(size)).height() + self.LEAD
        self.paras: list[tuple[QTextLayout | None, bool]] = []  # （排版, 是不是一条）；None = 空行
        self.tops: list[int] = []
        for para in text.split("\n"):
            dot = para.startswith("· ")
            para = para[2:] if dot else para.strip()
            self.paras.append((self._layout(para, terms) if para else None, dot))

    def _layout(self, para: str, terms: bool) -> QTextLayout:
        lay = QTextLayout(para, font(self.size))
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        lay.setTextOption(option)
        head = para.partition("：")[0] if terms and "：" in para else ""
        if 0 < len(head) <= 14 and not set(head) & set("，。；、（）“”"):
            part = QTextLayout.FormatRange()
            part.start, part.length = 0, len(head)
            form = QTextCharFormat()
            form.setFont(font(self.size, True))
            form.setForeground(QColor(TEXT))
            part.format = form
            lay.setFormats([part])
        return lay

    def lay(self, width: int) -> "Flow":
        self.width, self.used, self.count, y = int(width), 0, 0, 0
        self.tops = []
        for i, (lay, dot) in enumerate(self.paras):
            if lay is None:
                self.tops.append(y)
                y += self.BLANK
                continue
            if i and self.paras[i - 1][0] is not None:
                y += self.GAP
            self.tops.append(y)
            left = self.INDENT if dot else 0
            lay.beginLayout()
            n = 0
            while (line := lay.createLine()).isValid():
                line.setLineWidth(max(1, self.width - left))
                line.setPosition(QPointF(0, n * self.step))
                self.used = max(self.used, int(line.naturalTextWidth()) + 1 + left)
                n += 1
            lay.endLayout()
            y += n * self.step
            self.count += n
        self.height = max(0, y - self.LEAD)
        return self

    def snug(self, most: int) -> "Flow":
        """不超过 most 的前提下排得匀称：行数不变，宽度收到最窄，最后一行不会只剩一两个字。"""
        rows = self.lay(most).count
        low, high = 1, max(1, self.used)
        while low < high:
            mid = (low + high) // 2
            if self.lay(mid).count <= rows:
                high = mid
            else:
                low = mid + 1
        return self.lay(high)

    def draw(self, p: QPainter, x: float, y: float, color: str) -> None:
        for (lay, dot), top in zip(self.paras, self.tops):
            if lay is None:
                continue
            if dot:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(FAINT))
                p.drawEllipse(QRectF(x + 2, y + top + (self.step - self.LEAD) / 2 - 1.5, 4, 4))
            p.setPen(QColor(color))
            lay.draw(p, QPointF(x + (self.INDENT if dot else 0), y + top))


class NoteLabel(QLabel):
    """直接写在页面、弹窗里的说明文字：多长都完整显示，高度跟着宽度算准（QLabel 自带的折行在弹窗里会算矮，上下被切掉）。
    width：固定宽度（弹窗用）；不给就占满这一行、随窗口宽度重新折行。空文字不占位置。"""

    def __init__(self, text: str = "", size: int = 9, color: str = SUB, width: int | None = None, terms: bool = True) -> None:
        super().__init__()
        self.setTextFormat(Qt.PlainText)  # 原因见 label
        self.setFont(font(size))
        set_fg(self, color)
        self.size_, self.terms, self.flow = size, terms, Flow("", size)
        if width is not None:
            self.setFixedWidth(width)
        self.setText(text)

    def setText(self, text: str) -> None:
        super().setText(text)
        self.flow = Flow(text, self.size_, self.terms)
        self._lay()

    def _lay(self) -> None:
        self.flow.lay(self.width())
        self.setFixedHeight(self.flow.height if self.text() else 0)
        self.update()

    def minimumSizeHint(self) -> QSize:
        return QSize(0, self.flow.height)

    def sizeHint(self) -> QSize:
        return QSize(self.flow.used, self.flow.height)

    def resizeEvent(self, e: Any) -> None:
        super().resizeEvent(e)
        if self.flow.width != self.width():
            self._lay()

    def paintEvent(self, _e: Any) -> None:
        self.flow.draw(QPainter(self), 0, 0, self.palette().color(QPalette.WindowText).name())


# ---- 说明浮层
class _Tip(QObject):
    """鼠标停在控件上时在它下面浮出一段说明，移开就收起。"""

    def __init__(self, widget: QWidget, text: str) -> None:
        super().__init__(widget)
        self.widget, self.text, self.pop = widget, text, None
        widget.installEventFilter(self)

    def eventFilter(self, obj: QObject, e: QEvent) -> bool:
        if e.type() == QEvent.Enter:
            self.show()
        elif e.type() in (QEvent.Leave, QEvent.Hide, QEvent.MouseButtonPress):
            self.hide()
        return False

    def show(self) -> None:
        self.hide()
        if not self.text:
            return
        at = self.widget.mapToGlobal(QPoint(-14, self.widget.height() + 6))  # 文字和“说明”两个字左对齐
        screen = hold(QGuiApplication.screenAt(at) or QGuiApplication.primaryScreen()).availableGeometry()
        pop = self.pop = _TipPop(self.text, screen.height())
        if at.y() + pop.height() > screen.bottom():  # 下面放不下就放到上面；上面也放不下就贴着屏幕底边，整段都看得见
            above = self.widget.mapToGlobal(QPoint()).y() - pop.height() - 6
            at.setY(above if above >= screen.top() else max(screen.top() + 4, screen.bottom() - pop.height() - 4))
        pop.move(max(screen.left() + 4, min(at.x(), screen.right() - pop.width() - 4)), at.y())
        pop.show()

    def hide(self) -> None:
        if self.pop is not None:
            self.pop.close()
            self.pop.deleteLater()
            self.pop = None


class _TipPop(QWidget):
    """说明浮层：白底圆角（和下拉菜单一个样子）。先按好读的宽度折行，太高才加宽，整段都放得进屏幕。"""

    PADX, PADY, WIDTHS = 16, 13, (440, 560, 700, 860)

    def __init__(self, text: str, screen: int = 1000) -> None:
        """screen：屏幕能用的高度。"""
        super().__init__(None, Qt.ToolTip | Qt.FramelessWindowHint)
        repaint_after_show(self)
        self.flow = Flow(text)
        for width in self.WIDTHS:
            if self.flow.snug(width).height + 2 * self.PADY <= screen * 0.55:
                break
        self.setFixedSize(self.flow.width + 2 * self.PADX, self.flow.height + 2 * self.PADY)
        self.rounded = round_window(self, "#DCDCE2")

    def paintEvent(self, e: Any) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#FFFFFF"))
        if not self.rounded:  # 旧系统没有圆角：自己画细边
            p.setPen(QColor("#D8D8DE"))
            p.drawRect(0, 0, self.width() - 1, self.height() - 1)
        self.flow.draw(p, self.PADX, self.PADY, TEXT)


def tip(widget: QWidget, text: str = "") -> None:
    widget._tip = _Tip(widget, text)


def set_tip(widget: QWidget, text: str) -> None:
    widget._tip.text = text


class _Hint(QLabel):
    """一个小圆圈问号，鼠标移上去变蓝、浮出说明。text() 仍是“说明”。"""

    MARK = 14

    def __init__(self) -> None:
        super().__init__()
        self.setTextFormat(Qt.PlainText)
        self.setText("说明")
        self.setFont(font(9))
        self.hover = False
        self.setFixedSize(self.MARK, 18)
        self.setCursor(Qt.WhatsThisCursor)

    def enterEvent(self, e: Any) -> None:
        self.hover = True
        self.update()

    def leaveEvent(self, e: Any) -> None:
        self.hover = False
        self.update()

    def paintEvent(self, e: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        d, h = self.MARK, self.height()
        color = QColor(ACCENT if self.hover else "#B4B4BA")
        p.setPen(QPen(color, 1.1))
        p.setBrush(Qt.NoBrush)
        circle = QRectF(0.6, (h - d) / 2 + 0.6, d - 1.2, d - 1.2)
        p.drawEllipse(circle)
        p.setFont(font(7, True))
        p.drawText(circle, Qt.AlignCenter, "?")


def hint(text: str) -> QLabel:
    """小问号：长说明不占版面，鼠标停上去才显示。"""
    w = _Hint()
    tip(w, text)
    return w
