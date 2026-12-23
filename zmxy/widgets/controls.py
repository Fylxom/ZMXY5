"""能点能填的控件：按钮、开关、分段、输入框、勾选框、方块、侧栏和设置里的行。"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Callable

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QCursor, QPainter, QPen, QValidator
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLineEdit, QVBoxLayout, QWidget

from .theme import ACCENT, BG, CARD, CAUTION, CHOSEN, FAINT, GREEN, RED, SUB, TEXT, fit, font, frame, measure, pill, rounded
from .layout import hbox, vbox
from .motion import Glide
from .text import tip


# ---- 自绘控件
def cursor_on(w: QWidget) -> bool:
    """鼠标现在是不是在这个控件上（按实际位置算，不靠进入 / 离开事件）。"""
    return w.isVisible() and w.rect().contains(w.mapFromGlobal(QCursor.pos()))


class Steady:
    """点一下手抖成了两下：同一个地方、离上一下不到 SHAKE 毫秒的第二下不算。隔得再久一点是真的又点了一次（打开看一眼马上关掉），照算。"""

    SHAKE, NEAR = 200, 6

    def __init__(self) -> None:
        self.last, self.spot = -self.SHAKE, QPointF()

    def real(self, e: Any) -> bool:
        if 0 < e.timestamp() - self.last < self.SHAKE and (e.globalPosition() - self.spot).manhattanLength() <= self.NEAR:
            return False
        self.last, self.spot = e.timestamp(), e.globalPosition()
        return True


class Hoverable(QWidget):
    """鼠标移上去要变样的控件。"""

    def __init__(self) -> None:
        super().__init__()
        self.hover = False

    def enterEvent(self, e: Any) -> None:
        self.hover = True
        self.update()

    def leaveEvent(self, e: Any) -> None:
        self.hover = False
        self.update()

    def moveEvent(self, e: Any) -> None:
        """重画表格时新控件先摆在临时位置，正好在鼠标下就收到“进入”，排好位置后却收不到“离开”，一直是悬停色：挪动后按实际位置重算。"""
        super().moveEvent(e)
        if self.hover != cursor_on(self):
            self.hover = not self.hover
            self.update()


class Fill(QWidget):
    """纯色底的区域（侧栏）。"""

    def __init__(self, color: str) -> None:
        super().__init__()
        self.color = QColor(color)

    def paintEvent(self, e: Any) -> None:
        QPainter(self).fillRect(self.rect(), self.color)


class Card(QWidget):
    """圆角卡片。内容用 grid() / box() 得到的布局往里放。"""

    def __init__(self, padx: int = 16, pady: int = 4, fill: str = CARD) -> None:
        super().__init__()
        self.fill, self.pad = fill, (padx, pady, padx, pady)

    def grid(self) -> QGridLayout:
        lay = QGridLayout(self)
        lay.setContentsMargins(*self.pad)
        lay.setSpacing(0)
        return lay

    def box(self, horizontal: bool = False) -> QVBoxLayout | QHBoxLayout:
        return hbox(self, margins=self.pad) if horizontal else vbox(self, margins=self.pad)

    def paintEvent(self, e: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(self.fill))
        rounded(p, QRectF(self.rect()), 14)


class RButton(QWidget):
    """全圆角按钮（圆角 = 高度的一半）。"""

    KINDS = {  # kind: (normal, hover, pressed, fg)
        "primary": (ACCENT, "#0958D6", "#084CBA", "#FFFFFF"),
        "danger": (RED, "#CF2C23", "#B8251D", "#FFFFFF"),  # 确认删除、重置
        "plain": ("#EFEFF2", "#E6E6EA", "#DCDCE1", TEXT),
        "stop": ("#EFEFF2", "#E6E6EA", "#DCDCE1", RED),
        "side": ("#E9E9ED", "#E0E0E5", "#D6D6DC", TEXT),
        "ghost": (None, "#E9E9ED", "#DCDCE1", SUB),  # 平时没有底色
        "link": (None, "#E3ECFD", "#D2E0FB", ACCENT),  # 一行上的“执行”：平时只有蓝字，鼠标移上去才有底色
    }

    OFF = "#F4F4F6"  # 不能点的时候的底色

    def __init__(self, text: str, command: Callable[[], None], kind: str = "plain",
                 width: int | None = None, height: int = 30, size: int = 10) -> None:
        super().__init__()
        self.text, self.command, self.kind, self.enabled, self.state = text, command, kind, True, "normal"
        self.f, self._fixed = font(size), width
        self.setFixedSize(width or measure(self.f, text) + 28, height)
        self.setCursor(Qt.PointingHandCursor)

    def set_enabled(self, enabled: bool) -> None:
        if enabled != self.enabled:
            self.enabled = enabled
            self.setCursor(Qt.PointingHandCursor if enabled else Qt.ArrowCursor)
            self.update()

    def set_text(self, text: str, kind: str | None = None) -> None:
        self.text, self.kind = text, kind or self.kind
        if not self._fixed:
            self.setFixedWidth(measure(self.f, text) + 28)
        self.update()

    def _set(self, state: str) -> None:
        self.state = state
        self.update()

    def enterEvent(self, e: Any) -> None:
        self._set("hover")

    def leaveEvent(self, e: Any) -> None:
        self._set("normal")

    def moveEvent(self, e: Any) -> None:
        """同 Hoverable.moveEvent：挪动后按鼠标实际位置重算悬停。"""
        super().moveEvent(e)
        if self.state != "pressed" and (self.state == "hover") != cursor_on(self):
            self._set("hover" if self.state == "normal" else "normal")

    def mousePressEvent(self, e: Any) -> None:
        if e.button() == Qt.LeftButton:
            self._set("pressed")

    def mouseReleaseEvent(self, e: Any) -> None:
        if e.button() != Qt.LeftButton:
            return
        inside = self.rect().contains(e.position().toPoint())
        self._set("hover" if inside else "normal")
        if inside and self.enabled:
            self.command()

    def paintEvent(self, e: Any) -> None:
        normal, hover, pressed, fg = self.KINDS[self.kind]
        fill = {"normal": normal, "hover": hover, "pressed": pressed}[self.state] if self.enabled else None if normal is None else self.OFF
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if fill is not None:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(fill))
            pill(p, QRectF(self.rect()))
        p.setFont(self.f)
        p.setPen(QColor(fg if self.enabled else "#B4B4BA"))
        p.drawText(self.rect(), Qt.AlignCenter, self.text)


class Switch(QWidget):
    """开关。get() / set()；用户点了才调 command（set 不调）。"""

    def __init__(self, on: bool = False, command: Callable[[], None] | None = None) -> None:
        super().__init__()
        self.on, self.command, self.pos = bool(on), command, float(bool(on))
        self.setFixedSize(34, 20)
        self.setCursor(Qt.PointingHandCursor)
        self.glide = Glide(self, self.pos, self._step, 120)

    def get(self) -> bool:
        return self.on

    def set(self, on: bool) -> None:
        if bool(on) != self.on:  # 没变就不动：刚点完正在滑，页面跟着重新读一遍设置，不能把它打断
            self.on = bool(on)
            self.glide.to(float(self.on), jump=True)

    def _step(self, v: float) -> None:
        self.pos = v
        self.update()

    def mousePressEvent(self, e: Any) -> None:
        if e.button() != Qt.LeftButton:
            return
        self.on = not self.on
        self.glide.to(float(self.on))
        if self.command:
            self.command()

    def paintEvent(self, e: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        off, on = QColor("#DADADF"), QColor(GREEN)
        mix = QColor(*(round(off.getRgb()[i] + (on.getRgb()[i] - off.getRgb()[i]) * self.pos) for i in range(3)))
        p.setPen(Qt.NoPen)
        p.setBrush(mix)
        pill(p, QRectF(0, 0, 34, 20))
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QRectF(2 + 14 * self.pos, 2, 16, 16))


class Segmented(QWidget):
    """分段控件。options: [(显示文字, 值)]。get() / set()；用户点了才调 command。值不在选项里 = 这一条没有选中的。"""

    TRACK = "#EBEBEF"

    def __init__(self, options: list[tuple[str, str]], value: str = "", command: Callable[[], None] | None = None,
                 seg_width: int | None = None, height: int = 30, size: int = 10) -> None:
        super().__init__()
        self.options, self.value, self.command = options, value, command
        self.f, self.fixed_w, self.pad = font(size), seg_width, 2
        self.setFixedHeight(height)
        self.setCursor(Qt.PointingHandCursor)
        self._measure()
        self.x = self._spot()
        self.glide = Glide(self, self.x, self._step, 150)

    def _measure(self) -> None:
        self.seg_w = self.fixed_w or max(measure(self.f, t) for t, _ in self.options) + 24
        self.setFixedWidth(self.seg_w * len(self.options) + 2 * self.pad)

    def _index(self) -> int:
        return next((i for i, (_, v) in enumerate(self.options) if v == self.value), -1)

    def _spot(self) -> float:
        """白色滑块该停在哪。"""
        return float(max(0, self._index()) * self.seg_w)

    def _step(self, v: float) -> None:
        self.x = v
        self.update()

    def get(self) -> str:
        return self.value

    def set(self, value: str) -> None:
        self.value = value
        if self._spot() != self.glide.goal:  # 位置没变就不动：正在滑的接着滑完
            self.glide.to(self._spot(), jump=True)
        self.update()

    def set_options(self, options: list[tuple[str, str]]) -> None:
        """换一组选项（如日志页的账号列表随运行出现）。"""
        self.options = options
        self._measure()
        self.set(self.value)

    def mousePressEvent(self, e: Any) -> None:
        if e.button() != Qt.LeftButton:
            return
        i = min(max(int((e.position().x() - self.pad) // self.seg_w), 0), len(self.options) - 1)
        if self.options[i][1] != self.value:
            had = self._index() >= 0
            self.value = self.options[i][1]
            self.glide.to(self._spot(), jump=not had)
            self.update()
            if self.command:
                self.command()

    def paintEvent(self, e: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        h, pad = self.height(), self.pad
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(self.TRACK))
        pill(p, QRectF(0, 0, self.width(), h))
        if self._index() >= 0:
            p.setPen(QPen(QColor("#E2E2E6"), 1))
            p.setBrush(QColor("#FFFFFF"))
            pill(p, QRectF(pad + self.x + 0.5, pad + 0.5, self.seg_w - 1, h - 2 * pad - 1))
        p.setFont(self.f)
        for i, (text, value) in enumerate(self.options):
            p.setPen(QColor(TEXT if value == self.value else SUB))
            p.drawText(QRectF(pad + i * self.seg_w, 0, self.seg_w, h), Qt.AlignCenter, text)


class Numbers(QValidator):
    """数字框的规则，打字和粘贴都管：不是数字的进不去；超过上限马上变成上限；前面多余的 0 去掉；全角数字当半角。
    框里看到的就是存下的，不会出现“框里是 1abc，存的还是旧数”。"""

    def __init__(self, parent: QWidget, digits: int | None, most: float | None, point: bool) -> None:
        super().__init__(parent)
        self.digits, self.most, self.shape = digits, most, r"[0-9]*\.?[0-9]*" if point else r"[0-9]*"

    def tidy(self, text: str) -> str | None:
        """放进框里该是什么；None = 不是数字、位数太多，不让进。"""
        text = unicodedata.normalize("NFKC", text).strip()
        if not re.fullmatch(self.shape, text) or self.digits is not None and len(text) > self.digits:
            return None
        text = re.sub(r"^0+(?=[0-9])", "", text)
        over = self.most is not None and text.strip(".") and float(text) > self.most
        return f"{self.most:.10g}" if over else text

    def validate(self, text: str, at: int) -> Any:
        new = self.tidy(text)
        if new is None:
            return QValidator.State.Invalid, text, at
        return QValidator.State.Acceptable, new, max(0, len(new) - (len(text) - at))  # 光标后面还剩几个字不变


class Field(QLineEdit):
    """圆角输入框，聚焦时出现蓝色描边。on_change：内容变了就调（程序改的也调，和原来绑在变量上的行为一样）。"""

    def __init__(self, text: str = "", width: int = 300, height: int = 36, password: bool = False,
                 on_change: Callable[[], None] | None = None, max_len: int | None = None, digits: int | None = None,
                 most: float | None = None, point: bool = False, blank: str | None = None, zero_off: bool = False) -> None:
        """数字框（规则见 Numbers）给 digits 或 most：digits = 最多几位（UID、角色编号、没有固定上限的数），most = 最大填到几（次数、分钟）；
        point：可以带小数点。blank：清空后离开输入框自动填上的默认数；None = 可以空着。
        zero_off：这个框里 0 = 不做，0 显示成浅灰，和填了数的分得开。"""
        super().__init__()
        self.blank = blank
        self.rule = Numbers(self, digits, most, point) if digits is not None or most is not None else None
        if self.rule:
            self.setValidator(self.rule)
            self.setAttribute(Qt.WA_InputMethodEnabled, False)  # 不走输入法：开着中文输入法也直接打数字，拼音不会先冒在框里
        Field.set(self, text)
        self.setFixedSize(width, height)
        self.setFont(font(10))
        pad = 11 if width >= 60 else 6
        if width < 70:  # 次数、分钟、时间这些小框：数字居中
            self.setAlignment(Qt.AlignCenter)
        self._pad, self._zero_off, self._ink = pad, zero_off, ""
        self._paint_ink()
        if zero_off:
            self.textChanged.connect(lambda _t: self._paint_ink())
        self.setAttribute(Qt.WA_Hover)  # 鼠标移上、移开时重画（边框变深）
        if password:
            self.setEchoMode(QLineEdit.Password)
        if max_len:
            self.setMaxLength(max_len)
        if on_change:
            self.textChanged.connect(lambda _t: on_change())

    def get(self) -> str:
        return self.text()

    def set(self, text: str) -> None:
        if self.rule:
            tidy = self.rule.tidy(text)
            text = (self.blank or "") if tidy is None else tidy  # 设置里存着乱写的：当没填
        if text != self.text():
            self.setText(text)

    def _paint_ink(self) -> None:
        ink = FAINT if self._zero_off and self.text().strip() == "0" else TEXT
        if ink != self._ink:
            self._ink = ink
            self.setStyleSheet(f"QLineEdit {{ background: transparent; color: {ink}; border: none; padding: 0 {self._pad}px;"  # 框在 paintEvent 里画
                               f" placeholder-text-color: {FAINT}; selection-background-color: #B4D5FE; selection-color: {TEXT}; }}")

    def fill_blank(self) -> None:
        """空着就填上默认数。离开输入框时自动调；弹窗里按回车保存时输入框还没失焦，保存前要自己调一次。"""
        if self.blank is not None and not self.text().strip():
            self.set(self.blank)

    def focusOutEvent(self, e: Any) -> None:
        super().focusOutEvent(e)
        if e.reason() != Qt.PopupFocusReason:  # 右键菜单弹出来：还在这个框里操作（粘贴），先不填
            self.fill_blank()

    def paintEvent(self, e: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        frame(p, QRectF(self.rect()), self.hasFocus(), self.underMouse())
        p.end()
        super().paintEvent(e)


class ClockField(Field):
    """“时:分”输入框：一直是 00:00 的样子，敲数字从右边推进来（00:00 → 00:01 → 00:12 → 01:23 → 12:34），退格往回退一位。
    敲到一半不是个时间（如 00:78）照样显示，valid() 为假；这样离开输入框就回到上一个对的时间。
    on_leave：离开输入框时调（敲完再判断范围，敲到一半的 00:19 不算错）。"""

    def __init__(self, width: int = 64, height: int = 24, on_change: Callable[[], None] | None = None,
                 on_leave: Callable[[], None] | None = None) -> None:
        super().__init__("00:00", width, height, on_change=on_change)
        self.on_leave = on_leave
        self.setReadOnly(True)  # 不让 Qt 自己改字（粘贴、拖放、输入法），按键都在 keyPressEvent 里处理
        self.good = "00:00"

    def valid(self) -> bool:
        return int(self.text()[:2]) <= 23 and int(self.text()[3:]) <= 59

    def set(self, text: str) -> None:
        digits = "".join(c for c in str(text) if c.isdigit())[-4:].rjust(4, "0")
        super().set(f"{digits[:2]}:{digits[2:]}")
        if self.valid():
            self.good = self.text()

    def keyPressEvent(self, e: Any) -> None:
        digits = self.text().replace(":", "")
        if e.text().isdigit() and len(e.text()) == 1 and e.text().isascii():
            self.set(digits[1:] + e.text())
        elif e.key() in (Qt.Key_Backspace, Qt.Key_Delete):
            self.set("0" + digits[:3])
        else:
            e.ignore()  # Tab 等交给上层

    def focusOutEvent(self, e: Any) -> None:
        if not self.valid():
            self.set(self.good)
        super().focusOutEvent(e)
        if self.on_leave:
            self.on_leave()


class LinkRow(Hoverable):
    """设置卡片里整行可点的一行：左边名称，右边灰字和“›”；鼠标移上去整行变浅灰。"""

    def __init__(self, title: str, detail: str, on_click: Callable[[], None], height: int = 40) -> None:
        super().__init__()
        self.title, self.detail, self.on_click = title, detail, on_click
        self.setFixedHeight(height)
        self.setCursor(Qt.PointingHandCursor)

    def mousePressEvent(self, e: Any) -> None:
        if e.button() == Qt.LeftButton:
            self.on_click()

    def paintEvent(self, e: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        if self.hover:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#E8E8ED"))
            rounded(p, QRectF(0, 0, w, h), 10)
        p.setFont(font(10))
        p.setPen(QColor(TEXT))
        title_w = measure(font(10), self.title)
        p.drawText(QRectF(10, 0, w - 20, h), Qt.AlignLeft | Qt.AlignVCenter, self.title)
        p.setFont(font(12))
        p.setPen(QColor("#B0B0B6"))
        p.drawText(QRectF(0, 0, w - 10, h - 2), Qt.AlignRight | Qt.AlignVCenter, "›")
        room = w - 10 - 16 - 10 - title_w - 16
        p.setFont(font(9))
        p.setPen(QColor(SUB))
        p.drawText(QRectF(0, 0, w - 10 - 16, h), Qt.AlignRight | Qt.AlignVCenter, fit(font(9), self.detail, max(0, room)))


class TextButton(Hoverable):
    """只有文字的小按钮（蓝字，鼠标移上去变深）：放在一行里不抢眼的次要操作。"""

    def __init__(self, text: str, command: Callable[[], None], size: int = 9, height: int = 26, pad: int = 6) -> None:
        """pad：文字两边留多少（0 = 和上下行的文字左对齐）。"""
        super().__init__()
        self.text, self.command, self.enabled = text, command, True
        self.f, self.pad = font(size), pad
        self.setFixedSize(measure(self.f, text) + 2 * pad, height)
        self.setCursor(Qt.PointingHandCursor)

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)
        self.setCursor(Qt.PointingHandCursor if self.enabled else Qt.ArrowCursor)
        self.update()

    def set_text(self, text: str) -> None:
        self.text = text
        self.setFixedWidth(measure(self.f, text) + 2 * self.pad)
        self.update()

    def mousePressEvent(self, e: Any) -> None:
        if e.button() == Qt.LeftButton and self.enabled:
            self.command()

    def paintEvent(self, e: Any) -> None:
        p = QPainter(self)
        p.setFont(self.f)
        p.setPen(QColor("#C2C2C7" if not self.enabled else "#0958D6" if self.hover else ACCENT))
        p.drawText(self.rect(), Qt.AlignCenter, self.text)


class ProgressBar(QWidget):
    """细长的圆角进度条。set(0–1)；None = 不知道总量（只画底）。"""

    def __init__(self, height: int = 4) -> None:
        super().__init__()
        self.frac: float | None = 0.0
        self.setFixedHeight(height)

    def set(self, frac: float | None) -> None:
        self.frac = None if frac is None else max(0.0, min(1.0, frac))
        self.update()

    def paintEvent(self, e: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#E3E3E8"))
        pill(p, QRectF(self.rect()))
        if self.frac:
            p.setBrush(QColor(ACCENT))
            pill(p, QRectF(0, 0, max(self.height(), self.width() * self.frac), self.height()))


class AccountRow(Hoverable):
    """侧栏的一行：账号（右边灰字写存档）或“定时”。menu：选中的那一行最右边的“⋯”、右键点了弹菜单（编辑、删除、重置）。"""

    DOTS = 26

    def __init__(self, name: str, note: str, selected: bool, on_click: Callable[[], None], on_double: Callable[[], None],
                 menu: Callable[[QPoint], None] | None = None) -> None:
        super().__init__()
        self.name, self.note, self.selected, self.menu = name, note, selected, menu
        self.on_click, self.on_double = on_click, on_double
        self.setFixedHeight(34)
        self.setCursor(Qt.PointingHandCursor)

    def _dots(self) -> int:
        """“⋯”占的宽度：只有选中的那一行有。"""
        return self.DOTS if self.menu and self.selected else 0

    def mousePressEvent(self, e: Any) -> None:
        if self.menu and (e.button() == Qt.RightButton or self._dots() and e.position().x() > self.width() - self.DOTS):
            self.menu(e.globalPosition().toPoint())
        elif e.button() == Qt.LeftButton:
            self.on_click()

    def mouseDoubleClickEvent(self, e: Any) -> None:
        if e.button() == Qt.LeftButton and e.position().x() <= self.width() - self._dots():
            self.on_double()

    def paintEvent(self, e: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        if self.selected or self.hover:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#E4E4E9" if self.selected else "#ECECF0"))
            rounded(p, QRectF(0, 0, w, h), 10)
        right = w - (self._dots() or 12)
        if self._dots():
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(SUB))
            for i in (-1, 0, 1):
                p.drawEllipse(QPointF(w - self.DOTS / 2 + i * 4.5, h / 2), 1.3, 1.3)
        note_w = measure(font(9), self.note) if self.note else 0
        p.setFont(font(10))
        p.setPen(QColor(TEXT))
        p.drawText(QRectF(12, 0, right - 12, h), Qt.AlignLeft | Qt.AlignVCenter, fit(font(10), self.name, right - 12 - note_w - (8 if note_w else 0)))
        if self.note:
            p.setFont(font(9))
            p.setPen(QColor(SUB))
            p.drawText(QRectF(12, 0, right - 12, h), Qt.AlignRight | Qt.AlignVCenter, self.note)


class StatusPill(QWidget):
    """侧栏最下面的状态：一个圆点加几个字。"""

    def __init__(self) -> None:
        super().__init__()
        self.busy = False
        self.note = ""
        self.setFixedHeight(32)

    def set_note(self, text: str) -> None:
        """刚打开、还在检查游戏更新时代替“空闲”显示的话；空 = 照常。写在这里不会把上面的按钮挤动。"""
        if text != self.note:
            self.note = text
            self.update()

    def set_busy(self, busy: bool) -> None:
        if busy != self.busy:
            self.busy = busy
            self.update()

    def paintEvent(self, e: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        h = self.height()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#FF9F0A" if self.busy or self.note else GREEN))
        p.drawEllipse(QRectF(0, h / 2 - 4, 8, 8))
        p.setFont(font(9))
        p.setPen(QColor(SUB))
        room = self.width() - 15
        p.drawText(QRectF(15, 0, room, h), Qt.AlignLeft | Qt.AlignVCenter, fit(font(9), self.note or ("运行中" if self.busy else "空闲"), room))


class Chip(Hoverable):
    """可点选的圆角方块（选关用）。"""

    def __init__(self, text: str, on: bool, command: Callable[[], None], width: int = 112, height: int = 34, on_card: bool = False, size: int = 10) -> None:
        super().__init__()
        self.text, self.on, self.command, self.f = text, on, command, font(size)
        self.idle = BG if on_card else CARD  # 放在灰色卡片里时没选中用白底，不然和卡片分不出来
        self.sub = ""  # 名字下面的一行小字（世界Boss 的估伤）
        self.setFixedSize(width, height)
        self.setCursor(Qt.PointingHandCursor)

    def note(self, sub: str) -> None:
        self.sub = sub
        self.update()

    def set(self, on: bool) -> None:
        if on != self.on:
            self.on = on
            self.update()

    def mousePressEvent(self, e: Any) -> None:
        if e.button() == Qt.LeftButton:
            self.command()

    def paintEvent(self, e: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(CHOSEN if self.on else "#E9E9EE" if self.hover else self.idle))
        rounded(p, QRectF(0, 0, w, h))
        p.setFont(self.f)
        p.setPen(QColor(ACCENT if self.on else TEXT))
        if not self.sub:
            p.drawText(self.rect(), Qt.AlignCenter, fit(self.f, self.text, w - 8))
            return
        p.drawText(QRectF(0, 3, w, h / 2), Qt.AlignCenter, fit(self.f, self.text, w - 16))
        p.setFont(font(8))
        p.setPen(QColor(SUB))
        p.drawText(QRectF(0, h / 2 - 1, w, h / 2 - 3), Qt.AlignCenter, fit(font(8), self.sub, w - 8))


class Check(Hoverable):
    """单个勾选框：没勾 = 白底灰边，勾上 = 蓝底白勾。整个格子都能点，框画在正中间。"""

    def __init__(self, on: bool, command: Callable[[], None], width: int = 30, height: int = 24) -> None:
        super().__init__()
        self.on, self.command = on, command
        self.setFixedSize(width, height)
        self.setCursor(Qt.PointingHandCursor)

    def set(self, on: bool) -> None:
        if on != self.on:
            self.on = on
            self.update()

    def mousePressEvent(self, e: Any) -> None:
        if e.button() == Qt.LeftButton:
            self.command()

    def paintEvent(self, e: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        b = 16
        x, y = (self.width() - b) / 2 + 0.5, (self.height() - b) / 2 + 0.5
        box = QRectF(x, y, b - 1, b - 1)
        if not self.on:
            p.setPen(QPen(QColor(ACCENT if self.hover else "#B9B9C1"), 1.2))
            p.setBrush(QColor(BG))
            rounded(p, box)
            return
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(ACCENT).darker(110) if self.hover else QColor(ACCENT))
        rounded(p, box)
        pen = QPen(QColor("#FFFFFF"), 2)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.drawPolyline([QPointF(x + b * 0.25, y + b * 0.52), QPointF(x + b * 0.43, y + b * 0.70), QPointF(x + b * 0.75, y + b * 0.32)])


class SlotRow(QWidget):
    """一个账号的 8 个存档（定时页展开后选“谁来做”）：名字 + 1–8 八个小方块，点哪个选哪个。
    淡蓝 = 选了，淡橙 = 选了但做不了（原因写在下面）。一行是一个控件，自己画：12 个账号不用建一百个小方块。"""

    CELL, HIGH = 26, 24

    def __init__(self, name: str, name_wide: int, command: Callable[[int], None]) -> None:
        super().__init__()
        self.name, self.name_wide, self.command = name, name_wide, command
        self.on: set[int] = set()
        self.stuck: set[int] = set()
        self.hover: int | None = None
        self.setFixedSize(name_wide + 8 * self.CELL, self.HIGH)
        self.setMouseTracking(True)
        tip(self, name if measure(font(10), name) > name_wide - 8 else "")

    def set(self, on: set[int], stuck: set[int]) -> None:
        if (on, stuck) != (self.on, self.stuck):
            self.on, self.stuck = on, stuck
            self.update()

    def _at(self, x: float) -> int | None:
        n = int(x - self.name_wide) // self.CELL + 1
        return n if x >= self.name_wide and n <= 8 else None

    def _point(self, slot: int | None) -> None:
        if slot != self.hover:
            self.hover = slot
            self.setCursor(Qt.ArrowCursor if slot is None else Qt.PointingHandCursor)
            self.update()

    def mouseMoveEvent(self, e: Any) -> None:
        self._point(self._at(e.position().x()))

    def leaveEvent(self, e: Any) -> None:
        self._point(None)

    def mousePressEvent(self, e: Any) -> None:
        slot = self._at(e.position().x())
        if slot is not None and e.button() == Qt.LeftButton:
            self.command(slot)

    def paintEvent(self, e: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setFont(font(10))
        p.setPen(QColor(TEXT if self.on else SUB))
        p.drawText(QRectF(0, 0, self.name_wide - 8, self.HIGH), Qt.AlignVCenter, fit(font(10), self.name, self.name_wide - 8))
        p.setFont(font(9))
        for slot in range(1, 9):
            on, stuck = slot in self.on, slot in self.stuck
            box = QRectF(self.name_wide + (slot - 1) * self.CELL + 1.5, 1.5, self.CELL - 3, self.HIGH - 3)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#FCE7CC" if stuck else CHOSEN if on else "#E9E9EE" if slot == self.hover else CARD))
            rounded(p, box)
            p.setPen(QColor(CAUTION if stuck else ACCENT if on else SUB))
            p.drawText(box, Qt.AlignCenter, str(slot))
