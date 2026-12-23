"""独立窗口的通病都在这里治：刚显示时多画几遍、屏幕对象留着不放、系统圆角、摆在主窗口上方。"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QEvent, QObject, QPoint, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QWidget


_screens: set[Any] = set()


def hold(screen: Any) -> Any:
    """取到的屏幕对象一直留着不放。不留的话每取一次 PySide 就新建、用完再销毁一个包装；两次点按钮开弹窗时堆损坏闪退
    （2026-10-09、10-11），转储里都停在这一步（`git show e29b500:docs/LESSONS.md`）。留着以后再取就只是查到同一个。"""
    if screen is not None:
        _screens.add(screen)
    return screen


# ---- 窗口刚显示时的补画
class _Repainter(QObject):
    """窗口刚显示、切回来的头几秒里，把整个窗口多画几遍（一遍几毫秒，画完就停）。

    治的是“弹窗打开后里面是背后的画面，只有鼠标碰过的控件是好的”。2026-12-22 查实的原因：安全软件的弹窗拦截会给每个新窗口拍照
    （火绒 PopBlkEng.dll：GetDCEx + BitBlt(CAPTUREBLT)，约半秒扫一轮），拍的那一刻窗口要是还没画完第一遍，Windows 就把当时屏幕上的样子
    （打开动画的半路：缩小、半透明的弹窗叠在背后的画面上）写进这个窗口，盖掉刚画好的内容，而且不发重画消息。
    出事那次火绒存下的快照里弹窗就已经是坏的；照它的拍法在独立窗口上能造出来：显示后 3 毫秒内开始拍 16 次坏 9 次，8 毫秒以后开始拍 32 次没坏过
    （所以平时少见，刚打开程序、第一遍画得慢时才容易碰上）。关掉打开动画、改成分层窗口、只在显示那一刻补画，都挡不住。
    写坏的时候程序收不到任何通知；读自己窗口的画面来比，用的是同一种拍法，会再惹出同样的事，所以只能过一会儿再画。
    """

    AT = (40, 100, 180, 300, 500, 800, 1200, 2000, 3000)  # 显示后第几毫秒画；拍照多在半秒内，电脑忙时会拖得更久

    def __init__(self, win: QWidget) -> None:
        super().__init__(win)
        self.step = 0
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._paint)
        win.installEventFilter(self)

    def eventFilter(self, obj: QObject, e: QEvent) -> bool:
        if e.type() in (QEvent.Show, QEvent.WindowActivate, QEvent.WindowStateChange) and obj.isWindow():  # 放在主窗口里面的弹窗不是新窗口，没人拍
            self.step = 0
            self.timer.start(self.AT[0])
        elif e.type() == QEvent.Hide:
            self.timer.stop()
        return False

    def _paint(self) -> None:
        self.parent().update()  # 界面正在重建（禁止刷新）时不起作用，恢复刷新时 Qt 自己会整窗画
        self.step += 1
        if self.step < len(self.AT):
            self.timer.start(self.AT[self.step] - self.AT[self.step - 1])


def repaint_after_show(win: QWidget) -> None:
    """每个独立窗口（主窗口、弹窗、日志窗口、菜单、说明浮层）建好时都要调一次。"""
    _Repainter(win)


def round_window(win: QWidget, border: str) -> bool:
    """让无边框弹窗用系统的圆角、细描边和阴影（Windows 11）；旧系统不支持时返回 False，调用方自己画直角边框。"""
    try:
        import ctypes
        hwnd = int(win.winId())
        c = QColor(border)
        attr = ctypes.windll.dwmapi.DwmSetWindowAttribute
        ok = attr(hwnd, 33, ctypes.byref(ctypes.c_int(2)), 4) == 0  # DWMWA_WINDOW_CORNER_PREFERENCE = DWMWCP_ROUND
        attr(hwnd, 34, ctypes.byref(ctypes.c_int(c.blue() << 16 | c.green() << 8 | c.red())), 4)  # DWMWA_BORDER_COLOR
        return ok
    except Exception:
        return False


# ---- 提示框
def keep_inside(win: QWidget, x: int, y: int) -> None:
    """把窗口放到 (x, y)；放不下就往上、往左挪，整个留在屏幕里（标题和下面的按钮都看得见）。"""
    master = win.parentWidget()
    screen = hold((master.window() if master is not None else win).screen() or win.screen()).availableGeometry()
    x = max(screen.left() + 8, min(x, screen.right() - win.width() - 8))
    y = max(screen.top() + 8, min(y, screen.bottom() - win.height() - 8))
    win.move(x, y)


def center_on(win: QWidget, master: QWidget | None) -> None:
    """放在主窗口上方三分之一处（显示之前就算好位置）。"""
    win.adjustSize()
    if master is not None:
        top = master.window()
        at = top.mapToGlobal(QPoint(0, 0))
        keep_inside(win, at.x() + (top.width() - win.width()) // 2, at.y() + (top.height() - win.height()) // 3)
