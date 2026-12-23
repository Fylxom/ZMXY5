"""衔接动画：展开收起、开关和分段的滑动、页面跟着滚，快慢一样，动到一半又点就从当前的样子接着动。

没人看得见时（窗口没显示、离屏的测试和截图）一步到位。
"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QCoreApplication, QEasingCurve, QEvent, QPoint, QRect, QSize, Qt, QVariantAnimation
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QAbstractScrollArea, QLayout, QScrollArea, QWidget

SPAN = 200  # 展开收起用多少毫秒


def still() -> bool:
    """离屏运行：没有人看，不播动画。"""
    return QGuiApplication.platformName() == "offscreen"


class Glide(QVariantAnimation):
    """一个会平滑走到新值的数，每走一步调一次 step(现在的值)。走到一半又要去别处，从当前位置接着走。"""

    def __init__(self, owner: QWidget, value: float, step: Callable[[float], None], span: int = SPAN) -> None:
        super().__init__(owner, duration=span, easingCurve=QEasingCurve.OutCubic, startValue=0.0, endValue=1.0)
        self.owner, self.now, self.start_at, self.goal, self.step = owner, value, value, value, step
        self.valueChanged.connect(self._move)

    def seen(self) -> bool:
        return self.owner.isVisible() and not still()

    def to(self, goal: float, jump: bool = False) -> None:
        self.stop()
        self.start_at, self.goal = self.now, goal
        if jump or goal == self.now or not self.seen():
            self._move(1.0)
        else:
            self.start()

    def finish(self) -> None:
        """正在动的话，马上到终点。"""
        if self.state() != QVariantAnimation.Stopped:
            self.to(self.goal, jump=True)

    def _move(self, t: float) -> None:
        self.now = self.goal if t >= 1 else self.start_at + (self.goal - self.start_at) * t
        self.step(self.now)


class Unroll:
    """一行展开 / 收起时，高度一点点变，页面同时跟着滚：点的那一行从原来的位置平滑走到新位置，不会突然被顶上去。

    lay(t)：摆成走到 t 的样子（0 = 点下去的时候，1 = 最后），要当场排好；done()：走完了。"""

    def __init__(self, area: QAbstractScrollArea, lay: Callable[[float], None], done: Callable[[], None] = lambda: None) -> None:
        self.bar, self.port, self.lay, self.done = area.verticalScrollBar(), area.viewport(), lay, done
        self.top: Callable[[], int] | None = None
        self.ends = (0, 0)  # 那一行离窗口上沿多远：开始时、最后
        self.put = 0  # 上一步把滚动条放在哪
        self.glide = Glide(area, 1.0, self._step)

    def run(self, top: Callable[[], int] | None = None, high: Callable[[], int] = lambda: 0, bottom: bool = False) -> None:
        """top()：点的那一行现在在内容里的高度，不给就不管滚动；high()：它连展开的部分多高；bottom：最后停在最底部。
        最后停在哪：尽量留在原来的高度；下半截露在窗口外就往上滚到看得全，太高就从它的头看起。"""
        self.glide.stop()
        self.top = top
        if top is not None:
            start = top() - self.bar.value()
            self.lay(1.0)
            at = top()
            self.bar.setValue(self.bar.maximum() if bottom else min(at, max(at - start, at + high() - self.port.height())))
            self.ends = (start, at - self.bar.value())
        self.put = self.bar.value()
        if self.glide.seen():
            self._step(0.0)
        self.glide.now = 0.0
        self.glide.to(1.0)

    def running(self) -> bool:
        return self.glide.state() != QVariantAnimation.Stopped

    def _step(self, t: float) -> None:
        if self.bar.value() != self.put:  # 用户自己在滚：不跟他抢
            self.top = None
        self.lay(t)
        if self.top is not None:
            start, end = self.ends
            self.bar.setValue(self.top() - round(start + (end - start) * t))
        self.put = self.bar.value()
        if t >= 1:
            self.done()


class _Clip(QLayout):
    """只装一个控件：它按原样排好，这里只占 Reveal.high 那么高，多出来的被裁掉。"""

    def __init__(self, box: "Reveal") -> None:
        super().__init__(box)
        self.setContentsMargins(0, 0, 0, 0)
        self.box, self.item = box, None

    def addItem(self, item: Any) -> None:
        self.item = item

    def count(self) -> int:
        return int(self.item is not None)

    def itemAt(self, i: int) -> Any:
        return self.item if i == 0 else None

    def takeAt(self, i: int) -> Any:
        item, self.item = self.itemAt(i), None
        return item

    def expandingDirections(self) -> Qt.Orientations:
        return Qt.Orientations(0)

    def hasHeightForWidth(self) -> bool:
        return self.item is not None and self.item.hasHeightForWidth()

    def full(self, width: int) -> int:
        """里面的东西排成这么宽，全露出来多高。"""
        if self.item is None or self.item.isEmpty():
            return 0
        return self.item.heightForWidth(width) if self.item.hasHeightForWidth() else self.item.sizeHint().height()

    def heightForWidth(self, width: int) -> int:
        return self.full(width) if self.box.high is None else self.box.high

    def _cut(self, size: QSize) -> QSize:
        return size if self.box.high is None else QSize(size.width(), self.box.high)

    def sizeHint(self) -> QSize:
        return self._cut(self.item.sizeHint() if self.item is not None else QSize())

    def minimumSize(self) -> QSize:
        return self._cut(self.item.minimumSize() if self.item is not None else QSize())

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        if self.item is not None:
            self.item.setGeometry(rect if self.box.high is None else QRect(rect.topLeft(), QSize(rect.width(), self.full(rect.width()))))


class Reveal(QWidget):
    """能收能放的一块。收着时里面的藏起来、不占地方；收放途中里面照原样排好，只是下半截被裁掉，字不会跟着挤。

    set() 直接到位；要动画就交给这一页的 Folds。moved(露出几成)：外面的箭头、底色跟着变。"""

    def __init__(self, inner: QWidget, on: bool = False, moved: Callable[[float], None] = lambda part: None) -> None:
        super().__init__()
        self.inner, self.moved = inner, moved
        self.high: int | None = None  # 现在占多高；None = 全露出来，里面多高就多高
        self.clip = _Clip(self)
        self.clip.addWidget(inner)
        self.set(on)

    def set(self, on: bool) -> None:
        self.on, self.part, self.begin = on, float(on), (0, float(on))
        self._cut(None if on else 0)

    def settled(self) -> bool:
        return self.high is None if self.on else self.high == 0

    def mark(self, on: bool) -> None:
        """要收 / 要放：记下现在的样子，从这里开始动。"""
        self.begin = (self.height() if self.high is None else self.high, self.part)
        self.on = on

    def show_at(self, t: float) -> None:
        """从 mark 时的样子走到 t（0–1）。"""
        high, part = self.begin
        self.part = part + (self.on - part) * t
        if self.on:
            self.inner.setVisible(True)  # 藏着的时候量不出多高
        self._cut((None if self.on else 0) if t >= 1 else round(high + ((self.clip.full(self.width()) if self.on else 0) - high) * t))

    def _cut(self, high: int | None) -> None:
        self.high = high
        self.inner.setVisible(self.on or high != 0)
        self.clip.invalidate()
        self.updateGeometry()
        self.moved(self.part)


class Folds:
    """一页里所有能收放的块（Reveal）：同一次点击引起的收和放一条动画一起走，页面跟着滚（见 Unroll）。"""

    def __init__(self, area: QScrollArea) -> None:
        self.area, self.moving, self.deep = area, [], 0
        self.unroll = Unroll(area, self._lay)

    def turn(self, goals: dict[Reveal, bool], row: QWidget | None = None) -> None:
        """收 / 放这几块（已经放开、里面多了少了东西的也写 True）。row：点的那一行，不从鼠标底下跳走；不给就只收放，不管滚动。"""
        top, high = (self.unroll.top, lambda: 0) if row is None else (lambda: row.mapTo(self.area.widget(), QPoint()).y(), lambda: row.height() + 8)
        if row is None and not self.unroll.running():
            top = None
        self.moving = [*goals, *(r for r in self.moving if r not in goals and not r.settled())]
        self.deep = 2 + max(self._levels(r) for r in self.moving)
        for r in self.moving:
            r.mark(goals.get(r, r.on))
        self.unroll.run(top, high)

    def _levels(self, w: QWidget) -> int:
        """这个控件外面套了几层才到这一页。"""
        n = 0
        while w is not None and w is not self.area:
            w, n = w.parentWidget(), n + 1
        return n

    def forget(self) -> None:
        """这一页要拆掉重建：正在动的都不管了。"""
        self.unroll.glide.stop()
        self.moving = []

    def _lay(self, t: float) -> None:
        for r in self.moving:
            r.show_at(t)
        for _ in range(self.deep):  # 当场排好，不等下一轮：不然滚动条按旧的高度算，会抖。每次只往外排一层
            QCoreApplication.sendPostedEvents(None, QEvent.LayoutRequest.value)
