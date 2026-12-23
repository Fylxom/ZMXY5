"""弹窗背后的那一层：弹窗不另开系统窗口，就放在主窗口里面。背后变暗，弹窗淡入、放大到位，关掉时淡出；点弹窗以外的地方 = 关掉它。

好处：打开时没有系统标题栏和突然跳出来的一整块；安全软件也没有新窗口可拍（见 windows._Repainter）。
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap, QRegion
from PySide6.QtWidgets import QApplication, QWidget
from shiboken6 import isValid

from .motion import Glide
from .theme import rounded

EDGE = 16      # 弹窗离主窗口边缘至少这么远
RADIUS = 14    # 弹窗的圆角
DIM = 64       # 背后压暗多少（0–255）
SMALL = 0.96   # 从这么小放大到位
SPAN = 180     # 打开用多少毫秒；关掉快一点
HALO = 32      # 阴影散开多远
_CUT = HALO + 2 * RADIUS  # 阴影的角切这么大一块，剩下的边拉长


@lru_cache(4)
def _halo(scale: float) -> QPixmap:
    """一小块带圆角的阴影，四个角照原样用、四条边拉长，多大的弹窗都用它拼。scale：屏幕缩放。"""
    side = 2 * _CUT + 2
    img = QImage(round(side * scale), round(side * scale), QImage.Format_RGBA64_Premultiplied)  # 16 位：一圈圈叠得很淡，8 位会看出条纹
    img.setDevicePixelRatio(scale)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    for far in range(HALO, 0, -1):  # 从外往里一圈圈叠，越靠近弹窗越深
        p.setBrush(QColor.fromRgbF(0, 0, 0, 0.26 * (2 * (HALO - far) + 1) / HALO ** 2))
        inset = HALO - far
        rounded(p, QRectF(inset, inset, side - 2 * inset, side - 2 * inset), RADIUS + far)
    p.end()
    return QPixmap.fromImage(img)


def _shade(p: QPainter, box: QRect, scale: float) -> None:
    """在弹窗四周画阴影，往下偏一点。"""
    tile, cut, k = _halo(scale), _CUT, scale
    box = box.adjusted(-HALO, -HALO + 8, HALO, HALO + 8)
    xs = ((box.x(), cut, 0, cut), (box.x() + cut, box.width() - 2 * cut, cut, 2), (box.right() + 1 - cut, cut, cut + 2, cut))
    ys = ((box.y(), cut, 0, cut), (box.y() + cut, box.height() - 2 * cut, cut, 2), (box.bottom() + 1 - cut, cut, cut + 2, cut))
    for x, w, sx, sw in xs:
        for y, h, sy, sh in ys:
            if w > 0 and h > 0:  # 正中间也画：淡入时弹窗是半透明的，少了这块会看到一圈边
                p.drawPixmap(QRectF(x, y, w, h), tile, QRectF(sx * k, sy * k, sw * k, sh * k))


def photo(w: QWidget) -> QPixmap:
    """把控件现在的样子拍下来，圆角外面是透明的。"""
    scale = w.devicePixelRatioF()
    pix = QPixmap(round(w.width() * scale), round(w.height() * scale))
    pix.setDevicePixelRatio(scale)
    pix.fill(Qt.transparent)
    w.render(pix, QPoint(), QRegion(), QWidget.DrawChildren)
    return pix


class Stage(QWidget):
    """盖满主窗口的一层，弹窗是它的孩子。弹窗上再开弹窗就再盖一层。

    动画播的是照片：开头把主窗口和弹窗各拍一张，每一步只画两张图，页面再复杂也不卡；真的弹窗先放在看不见的地方，到位了再换上来。"""

    open: list["Stage"] = []  # 开着的，最后一个在最上面

    def __init__(self, top: QWidget, dlg: Any) -> None:
        self.master, self.before, self.want = dlg.parentWidget(), top.focusWidget(), dlg.focusWidget()
        super().__init__(top)
        self.dlg, self.spot, self.dim = dlg, QRect(), 0.0
        self.back: QPixmap | None = None  # 主窗口的照片
        self.face: QPixmap | None = None  # 弹窗的照片；None = 没在播动画
        self.ready = self.leaving = self.pressed = self.blank = False
        self.glide = Glide(self, 0.0, self._step, SPAN)
        self.setAttribute(Qt.WA_NoMousePropagation)
        self.setGeometry(top.rect())
        dlg.setParent(self, Qt.SubWindow)  # SubWindow：Tab 只在弹窗里面转，不跑到后面的页面上
        dlg.hide()  # 说明白是藏着的：不然这一层显示时会把它也带出来，算打开了两次
        top.installEventFilter(self)
        Stage.open.append(self)

    # ---- 打开、关掉
    def enter(self) -> None:
        """弹窗显示了（Dialog.showEvent 调）：摆好位置，开始播。"""
        self.place()
        (self.want or self.dlg).setFocus()
        if self.glide.seen():
            self._shoot()
        self.glide.to(1.0)

    def leave(self) -> None:
        """弹窗关了：先还给原来的上级（调用方还要从它身上取填的内容），再播淡出，这时已经不挡鼠标。"""
        Stage.open.remove(self)
        self.glide.stop()
        self.leaving = True
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        top = self.window()
        top.removeEventFilter(self)
        if self.glide.seen():
            self._shoot()
        self.dlg.go_back(self.master)
        now = top.focusWidget()
        if self.before is not None and isValid(self.before) and self.before.isVisible():
            self.before.setFocus()
        elif now is not None:
            now.clearFocus()  # 焦点所在的控件藏起来时，Qt 会自己挑下一个输入框
        self.glide.setDuration(SPAN * 2 // 3)
        self.glide.to(0.0)

    def _shoot(self) -> None:
        self.setAttribute(Qt.WA_OpaquePaintEvent, False)  # 还没到位就关：开着这个，后面的页面不会画，拍出来是黑的
        self.face = photo(self.dlg)
        self.dlg.move(-self.dlg.width() - 100, 0)
        self.blank = True  # 只拍后面的：这一下自己什么都不画。不能靠先藏再显示，弹窗会跟着又“打开”一次
        self.back = self.window().grab()
        self.blank = False
        self.setAttribute(Qt.WA_OpaquePaintEvent)  # 播的时候整块自己画，不用每一步都重画后面的页面

    def _step(self, now: float) -> None:
        self.dim = now
        if now == self.glide.goal:
            if self.leaving:
                self.hide()
                self.deleteLater()
                return
            self.ready, self.face, self.back = True, None, None
            self.setAttribute(Qt.WA_OpaquePaintEvent, False)
            self.dlg.move(self.spot.topLeft())
        self.update()

    # ---- 位置、画面
    def place(self, keep_top: bool = False) -> None:
        """左右居中，上下在三分之一处；keep_top：内容变多变少了，标题留在原位，只有下半截要出去了才往上挪。"""
        w, h = self.dlg.width(), self.dlg.height()
        y = self.spot.y() if keep_top else (self.height() - h) // 3
        self.spot = QRect((self.width() - w) // 2, max(EDGE, min(y, self.height() - h - EDGE)), w, h)
        if self.ready:
            self.dlg.move(self.spot.topLeft())
        self.update()

    def paintEvent(self, _e: Any) -> None:
        if self.blank:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        if self.back is not None:
            p.drawPixmap(0, 0, self.back)
        p.fillRect(self.rect(), QColor(0, 0, 0, round(DIM * self.dim)))
        if self.face is not None:
            grown, at = SMALL + (1 - SMALL) * self.dim, QRectF(self.spot).center()
            p.setOpacity(self.dim)
            p.translate(at)
            p.scale(grown, grown)
            p.translate(-at)
        _shade(p, self.spot, self.devicePixelRatioF())
        if self.face is not None:
            p.drawPixmap(self.spot.topLeft(), self.face)

    # ---- 鼠标、键盘
    def mousePressEvent(self, e: Any) -> None:
        self.pressed = self.ready and e.button() == Qt.LeftButton and not self.spot.contains(e.position().toPoint())

    def mouseDoubleClickEvent(self, e: Any) -> None:
        """双击按钮打开弹窗时，第二下落在这一层上：不算点外面。"""

    def mouseReleaseEvent(self, e: Any) -> None:
        hit, self.pressed = self.pressed and not self.spot.contains(e.position().toPoint()), False
        if hit:
            self.dlg.clicked_outside()

    def keyPressEvent(self, _e: Any) -> None:
        """弹窗用不着的键到这里为止：不往后面的页面传，也不会又被 eventFilter 转回弹窗。"""

    keyReleaseEvent = keyPressEvent

    def eventFilter(self, obj: QObject, e: QEvent) -> bool:
        if e.type() == QEvent.Resize:
            self.setGeometry(obj.rect())
            self.dlg.fit()
            self.place()
        elif e.type() in (QEvent.KeyPress, QEvent.KeyRelease) and Stage.open[-1:] == [self]:  # 没有输入框在用时，按键会送给主窗口：转给最上面的弹窗
            QApplication.sendEvent(self.dlg, e)
            return True
        return False


def dialog_open() -> bool:
    """有没有弹窗开着。"""
    return bool(Stage.open) or QApplication.activeModalWidget() is not None


def close_dialogs() -> None:
    """主窗口要关了：开着的弹窗都当作点了取消。"""
    for stage in reversed(Stage.open):
        stage.dlg.reject()
