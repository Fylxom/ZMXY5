"""设计令牌（颜色、字体）和画法：量字宽、截断、圆角方框、输入框的细边、两头全圆的长条。全程序的圆角都走这里。"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import QWidget


STATUS_COLOR = {
    "progress": "#0A64F0", "submitted": "#34C759", "skipped": "#AEAEB2",
    "blocked": "#FF9F0A", "error": "#FF3B30", "uncertain": "#FF3B30", "info": "#AEAEB2", "paused": "#FF9F0A", "todo": "#FF9F0A",
}

# ---- 设计令牌
FONT = "Microsoft YaHei UI"
BG = "#FFFFFF"
SIDEBAR = "#F5F5F7"
CARD = "#F5F5F7"
LINE = "#ECECEF"
FRAME = "#DFDFE5"  # 输入框、下拉框的细边：白底和浅灰卡片上都认得出是个框
CHOSEN = "#D6E5FD"  # 选中的方块
PICKED = "#E4EEFE"  # 选中的行、方块的底色
TEXT = "#1D1D1F"
SUB = "#77777D"
FAINT = "#A9A9AF"  # 还没选、还没填
ACCENT = "#0A64F0"
GREEN = "#34C759"
RED = "#E5352B"
WARN = "#D9534F"  # 提醒用的红色：留次数 / 次数提醒的任务名
CAUTION = "#C26A00"  # 有问题要你看一眼的字：没做完的结果、定时页里做不了的存档

# 整个程序共用的样式：只管滚动条和文本框这些 Qt 自带的部件，其余控件都是自己画的
QSS = f"""
QScrollArea, QPlainTextEdit, QTextEdit {{ border: none; background: transparent; }}
QPlainTextEdit, QTextEdit {{ color: {TEXT}; selection-background-color: #B4D5FE; selection-color: {TEXT}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: #D4D4DA; border-radius: 3px; margin: 0 0 0 4px; min-height: 24px; }}
QScrollBar::handle:vertical:hover, QScrollBar::handle:vertical:pressed {{ background: #B0B0B8; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
"""

_fonts: dict[tuple[int, bool], QFont] = {}


def font(size: int = 10, bold: bool = False) -> QFont:
    key = (size, bold)
    if key not in _fonts:
        f = QFont(FONT, size)
        f.setBold(bold)
        _fonts[key] = f
    return _fonts[key]


def measure(f: QFont, text: str) -> int:
    return QFontMetrics(f).horizontalAdvance(text)


def fit(f: QFont, text: str, room: int) -> str:
    """放不下就截断加省略号。"""
    return QFontMetrics(f).elidedText(text, Qt.ElideRight, max(1, int(room)))


# 一个圆角的走向（单位：半径；从直边上开始弯的地方画到另一条直边）：先慢慢弯、中间最弯、再慢慢放平，和苹果界面的圆角一样。
# 普通圆角是直边硬接一段圆弧，边越长越看得出接头。
_START = 1.52866
_BEND = (((1.08849, 0), (0.86841, 0), (0.63149, 0.07491)),
         ((0.37282, 0.16906), (0.16906, 0.37282), (0.07491, 0.63149)),
         ((0, 0.86841), (0, 1.08849), (0, 1.52866)))


def rounded(p: QPainter, box: QRectF, r: float | None = None) -> None:
    """画圆角方框（用 p 现在的画笔和底色）。全程序的圆角都走这里或 pill，不用样式表的 border-radius：那个的角是锯齿的。
    r 不写：按高度定，一样高的输入框、下拉框、方块圆得一样。矮框放不下这么大的角时自动缩小。"""
    w, h = box.width(), box.height()
    r = min(min(12, h * 0.32) if r is None else r, min(w, h) / 2 / _START)
    path = QPainterPath()
    for i, (x, y, along, down) in enumerate(((box.right(), box.top(), (-1, 0), (0, 1)), (box.right(), box.bottom(), (0, -1), (-1, 0)),
                                             (box.left(), box.bottom(), (1, 0), (0, -1)), (box.left(), box.top(), (0, 1), (1, 0)))):
        def at(a: float, b: float) -> QPointF:  # 沿着来的那条边退 a、沿着去的那条边进 b
            return QPointF(x + (along[0] * a + down[0] * b) * r, y + (along[1] * a + down[1] * b) * r)
        path.lineTo(at(_START, 0)) if i else path.moveTo(at(_START, 0))
        for one, two, end in _BEND:
            path.cubicTo(at(*one), at(*two), at(*end))
    path.closeSubpath()
    p.drawPath(path)


def frame(p: QPainter, box: QRectF, active: bool, hover: bool) -> None:
    """输入框和下拉框共用的白底细框：正在用 = 蓝色加粗，鼠标在上面 = 深一点。"""
    edge = 2 if active else 1
    p.setPen(QPen(QColor(ACCENT if active else "#C6C6CE" if hover else FRAME), edge))
    p.setBrush(QColor(BG))
    half = edge / 2
    rounded(p, box.adjusted(half, half, -half, -half), min(12, box.height() * 0.32) - half)  # 线画在正中，减半条线宽后外圈大小不变


def pill(p: QPainter, box: QRectF) -> None:
    """画两头全圆的长条：按钮、开关、进度条。"""
    r = min(box.width(), box.height()) / 2
    p.drawRoundedRect(box, r, r)


def set_fg(widget: QWidget, color: str) -> None:
    pal = widget.palette()
    pal.setColor(QPalette.WindowText, QColor(color))
    widget.setPalette(pal)


def apply_theme(app: Any) -> None:
    """启动时调用一次：字体、底色、文字颜色、滚动条样式。"""
    app.setFont(font(10))
    pal = app.palette()
    for role, color in ((QPalette.Window, BG), (QPalette.Base, BG), (QPalette.WindowText, TEXT), (QPalette.Text, TEXT)):
        pal.setColor(role, QColor(color))
    app.setPalette(pal)
    app.setStyleSheet(QSS)


def turning_arrow(p: QPainter, x: float, y: float, part: float, color: str) -> None:
    """能展开的行右边的小箭头，中心在 (x, y)：part = 展开了几成，0 = ›，1 = ⌄，中间就是转到一半。"""
    pen = QPen(QColor(color), 1.4)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.save()
    p.setPen(pen)
    p.translate(x, y)
    p.rotate(90 * part)
    p.drawPolyline([QPointF(-2, -4), QPointF(2, 0), QPointF(-2, 4)])
    p.restore()
