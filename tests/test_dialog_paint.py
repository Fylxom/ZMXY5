"""弹窗画得全不全：打开后补画几遍、被别的窗口盖掉能回来、重建内容时不闪；世界Boss、洗练两个对话框的选择。离屏运行，全部离线。"""

# 独立窗口显示后的整窗补画（系统会把背后的画面写进刚显示的窗口，见 windows._Repainter），以及几个弹窗的重建回归。

import os
import unittest
from types import SimpleNamespace
from unittest import mock

from tests.support import press

try:
    from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt
    from PySide6.QtGui import QColor, QPalette, QRegion
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialog, QLabel, QWidget
    from shiboken6 import isValid
except ImportError:
    QApplication = None
else:
    from zmxy import core, widgets
    from zmxy.dialogs import ChoiceDialog, FestivalDialog, RefineDialog, SaveDialog, TargetDialog
    from zmxy.refine_dialog.fabao import fabao_key
    from zmxy.widgets import windows


if QApplication is not None:
    class FullPaints(QObject):
        """数一个窗口整窗画了几遍。"""

        def __init__(self, win):
            super().__init__(win)
            self.count = 0
            win.installEventFilter(self)

        def eventFilter(self, obj, e):
            if e.type() == QEvent.Paint and e.region() == QRegion(obj.rect()):
                self.count += 1
            return False

    class Strays(QObject):
        """记下不是弹窗、却自己成了独立窗口显示出来的控件（还没放进窗口就 setVisible(True) / show()）。"""

        def __init__(self, app):
            super().__init__(app)
            self.seen = []
            app.installEventFilter(self)

        def eventFilter(self, obj, e):
            if e.type() == QEvent.Show and isinstance(obj, QWidget) and obj.isWindow() and not isinstance(obj, QDialog):
                self.seen.append((type(obj).__name__, [w.text() for w in obj.findChildren(QLabel)][:3]))
            return False


@unittest.skipIf(QApplication is None, "未安装 PySide6")
class DialogPaintTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])
        widgets.apply_theme(cls.app)

    def setUp(self):
        self.parent = QWidget()
        self.parent.resize(700, 500)
        self.parent.show()
        self.addCleanup(self.parent.deleteLater)
        self.addCleanup(self.parent.close)
        self.dlg = widgets.Dialog(self.parent, "绘制测试")
        self.dlg.body.addWidget(widgets.label("测试弹窗"))
        self.chip = widgets.Chip("测试选项", False, lambda: None)
        self.dlg.body.addWidget(self.chip)
        self.addCleanup(self.dlg.deleteLater)
        self.addCleanup(self.dlg.close)
        self.real_at = windows._Repainter.AT
        quick = mock.patch.object(windows._Repainter, "AT", (10, 25, 45, 70))  # 正式的要画 3 秒，测试里缩短
        quick.start()
        self.addCleanup(quick.stop)

    def drain(self):
        for _ in range(3):
            self.app.processEvents()

    def settle(self):
        """等补画全部做完（只等到它停，不按固定时间算，电脑忙时也稳）。"""
        repainter = self.dlg.findChild(windows._Repainter)
        for _ in range(500):
            if not repainter.timer.isActive():
                break
            QTest.qWait(10)
        self.assertFalse(repainter.timer.isActive())
        self.drain()
        return repainter

    def show_settled(self):
        """显示弹窗并等补画做完，返回之后开始数的计数器。"""
        self.dlg.show()
        self.settle()
        return FullPaints(self.dlg)

    def test_fabao_selection_key_survives_advance(self):
        old = fabao_key({"entity": "weapon-1", "id": 130080001})
        advanced = fabao_key({"entity": "weapon-1", "id": 130080005})
        self.assertEqual(old, advanced)

    def test_dialog_owns_opaque_white_background_even_with_colored_parent(self):
        palette = self.parent.palette()
        palette.setColor(QPalette.Window, QColor("#ff00ff"))
        self.parent.setPalette(palette)
        self.dlg.show()
        self.drain()
        self.assertEqual(self.dlg.grab().toImage().pixelColor(2, 2).name(), widgets.BG.lower())
        self.assertFalse(self.dlg.testAttribute(Qt.WA_TranslucentBackground))

    def test_whole_window_is_repainted_several_times_after_show_then_stops(self):
        paints = FullPaints(self.dlg)
        self.dlg.show()
        self.assertEqual(self.settle().step, 4)
        self.assertGreaterEqual(paints.count, 3)  # 电脑忙时相邻两遍可能并成一遍
        done = paints.count
        QTest.qWait(100)
        self.assertEqual(paints.count, done)  # 画完就停，不一直画

    def test_schedule_covers_the_popup_scan_and_slow_machines(self):
        at = self.real_at
        self.assertLessEqual(at[0], 50)  # 头一遍要快，免得看见错乱的画面
        self.assertGreaterEqual(at[-1], 2000)  # 火绒约半秒扫一轮；电脑忙时拍照本身会拖
        self.assertEqual(list(at), sorted(set(at)))

    def test_coming_back_to_the_window_repaints_again(self):
        for kind in (QEvent.WindowActivate, QEvent.WindowStateChange):
            paints = self.show_settled()
            self.app.sendEvent(self.dlg, QEvent(kind))
            self.assertEqual(self.settle().step, 4)
            self.assertGreaterEqual(paints.count, 3, kind)

    def test_content_overwritten_by_system_without_notice_comes_back(self):
        """真窗口（QT_QPA_PLATFORM=windows）才测得了：显示后用 GDI 把画面涂坏，Qt 不知道，补画要把它盖回来。"""
        if self.app.platformName() != "windows":
            self.skipTest("离屏模式没有系统窗口")
        import ctypes
        from ctypes import wintypes
        user32, gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
        user32.GetDC.argtypes, user32.GetDC.restype = [wintypes.HWND], wintypes.HDC
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        user32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
        gdi32.CreateSolidBrush.argtypes, gdi32.CreateSolidBrush.restype = [wintypes.DWORD], wintypes.HBRUSH
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        with mock.patch.object(windows._Repainter, "AT", (400, 500)):
            self.dlg.show()
            QTest.qWait(250)  # 等系统的打开动画过去，不然读到的是动画半路的画面
            screen, hwnd = widgets.hold(self.dlg.screen()), int(self.dlg.winId())
            before = screen.grabWindow(hwnd).toImage()
            dc, brush = user32.GetDC(hwnd), gdi32.CreateSolidBrush(0x00FF00FF)
            user32.FillRect(dc, ctypes.byref(wintypes.RECT(0, 0, before.width(), before.height())), brush)
            user32.ReleaseDC(hwnd, dc)
            gdi32.DeleteObject(brush)
            self.assertEqual(screen.grabWindow(hwnd).toImage().pixelColor(4, 4).name(), "#ff00ff")
            QTest.qWait(400)
            self.assertEqual(screen.grabWindow(hwnd).toImage(), before)

    def test_rebuilding_dialog_is_painted_once_updates_resume(self):
        paints = self.show_settled()
        self.dlg.setUpdatesEnabled(False)
        self.app.sendEvent(self.dlg, QEvent(QEvent.WindowActivate))
        self.settle()
        self.assertEqual(paints.count, 0)
        self.dlg.setUpdatesEnabled(True)
        self.drain()
        self.assertIn(paints.count, (1, 2))  # 里面套了几层时 Qt 自己会画两遍，内容一样，看不出来

    def test_closed_or_deleted_window_stops_repainting(self):
        self.dlg.show()
        self.dlg.close()
        paints = FullPaints(self.dlg)
        self.assertFalse(self.dlg.findChild(windows._Repainter).timer.isActive())
        QTest.qWait(100)
        self.assertEqual(paints.count, 0)
        gone = widgets.Dialog(None, "马上删掉")
        gone.show()
        gone.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        QTest.qWait(150)
        self.assertFalse(isValid(gone))

    def test_hover_only_repaints_the_control(self):
        paints = self.show_settled()
        self.app.sendEvent(self.chip, QEvent(QEvent.Enter))
        self.drain()
        self.assertEqual(paints.count, 0)

    def test_world_boss_choice_search_selection_and_reopen(self):
        spec = core.load_tasks()["world_boss"]
        self.assertIn(("选存档", "choose_world_boss_save"), spec.choices.actions)
        cfg = {"profile": {}, "options": {}}
        self.parent.store = SimpleNamespace(save=lambda: None)
        for _ in range(3):
            dlg = ChoiceDialog(self.parent, spec, {}, 1, cfg)
            dlg.show()
            self.drain()
            save_button = next(b for b in dlg.findChildren(widgets.RButton) if b.text == "选存档")
            self.assertEqual(save_button.geometry().center().y(), dlg.mode.geometry().center().y())  # 和档位同一行，不重叠
            self.assertGreater(save_button.x(), dlg.mode.geometry().right())
            self.assertTrue(dlg.items)
            value, name = dlg.items[0]
            dlg.toggle(value)
            dlg.query.setText(name)
            self.drain()
            self.assertIn(value, dlg.shown)
            self.assertEqual(dlg.grab().toImage().pixelColor(2, 2).name(), widgets.BG.lower())
            dlg.save()
            self.assertTrue(dlg.saved)
            self.assertIn(value, cfg["options"][spec.id][spec.choices.option])
            dlg.deleteLater()
            # 每次重开都取消刚才的选择，让下轮仍覆盖点选和保存。
            cfg["options"][spec.id][spec.choices.option] = []

    def test_opening_dialogs_flashes_no_other_window(self):
        """打开弹窗、拨里面的开关时，屏幕左上角不能闪过别的小窗口（用户 2026-12-23：搜索栏还没放进窗口就先显示了）。"""
        specs = core.load_tasks()
        opens = {tid: lambda s=s: (FestivalDialog if s.id == "festival" else ChoiceDialog)(self.parent, s, {}, 1, {}) for tid, s in specs.items() if s.choices}
        opens["选存档"] = lambda: SaveDialog(self.parent, "世界Boss", "u", {"multi": True}, claim=True, weekly=True)
        opens["指定对手"] = lambda: TargetDialog(self.parent, "竞技场", 1, {}, "说明")
        opens["洗练"] = lambda: RefineDialog(self.parent, {}, 1, {"options": {"refine": {k: {"on": True} for k in ("fabao", "feather", "formation")}}})
        strays = Strays(self.app)
        self.addCleanup(self.app.removeEventFilter, strays)
        for name, make in opens.items():
            with self.subTest(name):
                strays.seen.clear()
                dlg = make()
                dlg.show()
                for _ in range(2):  # 每个开关拨过去再拨回来
                    for sw in dlg.findChildren(widgets.Switch):
                        press(sw, sw.width() / 2, sw.height() / 2, 0)
                    self.app.processEvents()
                self.assertEqual(strays.seen, [])
                dlg.close()
                dlg.deleteLater()

    def test_refine_rebuild_failure_restores_updates(self):
        dlg = RefineDialog(self.parent, {}, 1, {})
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        with mock.patch.object(dlg.pages["feather"], "_wing", side_effect=RuntimeError("重建失败")):
            with self.assertRaises(RuntimeError):
                dlg.pages["feather"]._pick_wing()
        self.assertTrue(dlg.updatesEnabled())

    def test_refine_formation_heart_needs_cap(self):
        """阵法：开了“消耗魄心”必须填每次最多花多少；填了才存。"""
        cfg = {}
        dlg = RefineDialog(self.parent, {}, 1, cfg)
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        page = dlg.pages["formation"]
        dlg.on["formation"].set(True)
        page.heart.set(True)
        with mock.patch("zmxy.refine_dialog.notice") as said:
            dlg.save()
        self.assertIn("最多花多少魄心", said.call_args.args[2])
        page.cap.set("3000")
        dlg.save()
        self.assertEqual(cfg["options"]["refine"]["formation"], {"on": True, "heart": True, "heart_max": 3000})

    def test_refine_nested_rebuild_preserves_outer_update_pause(self):
        dlg = RefineDialog(self.parent, {}, 1, {})
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        dlg.setUpdatesEnabled(False)
        dlg.pages["feather"]._pick_wing()
        self.assertFalse(dlg.updatesEnabled())
        dlg.setUpdatesEnabled(True)


if __name__ == "__main__":
    unittest.main()
