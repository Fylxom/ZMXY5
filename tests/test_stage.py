"""弹窗放在主窗口里面：打开关掉的动画、点外面就关、改过没保存先问、键盘只归弹窗、放不下能滚、主窗口没开着时自己当窗口。离屏运行。"""

import os
import unittest
from unittest import mock

from tests.support import press

try:
    from PySide6.QtCore import QEvent, QPointF, Qt, QTimer
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialog, QWidget
except ImportError:
    QApplication = None
else:
    from zmxy import widgets
    from zmxy.widgets import motion
    from zmxy.widgets.stage import DIM, EDGE, Stage


@unittest.skipIf(QApplication is None, "未安装 PySide6")
class StageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])
        widgets.apply_theme(cls.app)

    def setUp(self):
        self.top = QWidget()
        self.top.resize(800, 600)
        self.behind = widgets.Field("后面的框")
        widgets.vbox(self.top).addWidget(self.behind)
        self.top.show()
        self.behind.setFocus()
        self.addCleanup(self.top.deleteLater)
        self.addCleanup(self.top.close)
        self.addCleanup(lambda: self.assertEqual(Stage.open, []))

    def dialog(self, *lines, edits=None, **more):
        dlg = widgets.Dialog(self.top, "标题", **more)
        self.first, self.second = widgets.Field("一"), widgets.Field("二")
        for w in (self.first, self.second, *lines):
            dlg.body.addWidget(w)
        if edits:
            dlg.edits = edits
        return dlg

    def during(self, dlg, *steps):
        """真的打开（进事件循环），开着的时候一步步做 steps；没关掉就强行关，算失败。返回结果。"""
        failed, todo, closed = [], list(steps), []

        def step():
            if closed:
                return
            try:
                if not todo:
                    raise AssertionError("做完了还开着")
                todo.pop(0)()
            except Exception as exc:
                failed.append(repr(exc))
                dlg.reject()
                return
            QTimer.singleShot(0, step)  # 做完一步才排下一步：这一步里可能又开了弹窗

        QTimer.singleShot(0, step)
        got = dlg.exec()
        closed.append(True)
        self.app.processEvents()
        self.assertEqual(failed, [])
        return got

    def outside(self, x=3, y=3, double=False):
        """在弹窗外面点一下。"""
        stage = Stage.open[-1]
        press(stage, x, y, 0, double)
        spot = QPointF(x, y)
        self.app.sendEvent(stage, QMouseEvent(QEvent.MouseButtonRelease, spot, stage.mapToGlobal(spot), Qt.LeftButton, Qt.NoButton, Qt.NoModifier))

    # ---- 打开、关掉
    def test_opens_inside_the_window_and_gives_everything_back(self):
        dlg = self.dialog()
        seen = {}

        def look():
            stage = Stage.open[-1]
            self.assertFalse(dlg.isWindow())
            self.assertIs(dlg.window(), self.top)
            self.assertEqual(stage.geometry(), self.top.rect())
            self.assertEqual(dlg.geometry(), stage.spot)
            self.assertLessEqual(abs(dlg.geometry().center().x() - self.top.rect().center().x()), 1)
            self.assertTrue(widgets.dialog_open())
            pix = self.top.grab().toImage()
            seen["dark"], seen["face"] = pix.pixelColor(3, 590).lightness(), pix.pixelColor(dlg.geometry().center().x(), dlg.y() + 20).lightness()
            seen["corner"] = pix.pixelColor(dlg.x() + 1, dlg.y() + 1).lightness()  # 圆角外面露出后面，不是白的直角
            self.first.set("填了")
        self.assertEqual(self.during(dlg, look, dlg.accept), QDialog.Accepted)
        self.assertLess(seen["dark"], 220)
        self.assertGreater(seen["face"], 250)
        self.assertLess(seen["corner"], 220)
        self.assertEqual(self.first.get(), "填了")  # 关了以后还取得到填的内容
        self.assertIs(dlg.parentWidget(), self.top)
        self.assertFalse(dlg.isVisible())
        self.assertFalse(widgets.dialog_open())
        self.assertIs(self.top.focusWidget(), self.behind)
        self.assertEqual(self.during(dlg, dlg.reject), QDialog.Rejected)  # 同一个弹窗能再开

    def test_fades_and_grows_into_place(self):
        dlg = self.dialog()
        steps, dark, step = [], [], Stage._step
        plain = self.top.grab().toImage().pixelColor(3, 590).lightness()

        def spy(stage, now):
            step(stage, now)
            steps.append((stage.leaving, round(now, 3), stage.face is not None, stage.isHidden()))
            if stage.back is not None:
                dark.append((stage.back.toImage().pixelColor(3, 590).lightness(), round(now, 3), self.top.grab().toImage().pixelColor(3, 590).lightness()))
        with mock.patch.object(motion, "still", return_value=False), mock.patch.object(Stage, "_step", spy):
            dlg_done = []
            QTimer.singleShot(400, lambda: (dlg_done.append(dlg.geometry() == Stage.open[-1].spot), dlg.accept()))
            dlg.exec()
            self.assertFalse(widgets.dialog_open())  # 淡出时已经算关了，不挡着后面
            QTest.qWait(300)
        self.assertEqual(dlg_done, [True])
        opening, closing = ([s for s in steps if s[0] is leaving] for leaving in (False, True))
        for part, last in ((opening, 1.0), (closing, 0.0)):
            values = [s[1] for s in part]
            self.assertEqual(values, sorted(values, reverse=last == 0))
            self.assertGreater(len(set(values)), 3)
            self.assertEqual(values[-1], last)
            self.assertTrue(all(s[2] for s in part[:-1]))  # 播的是照片
        for photo, now, drawn in dark:  # 后面的照片是主窗口原来的样子（不是黑的、也没提前变暗），再按进度慢慢变暗
            self.assertEqual(photo, plain)
            self.assertAlmostEqual(drawn, plain * (1 - now * DIM / 255), delta=3)
        self.assertGreater(len(dark), 8)
        self.assertFalse(opening[-1][2])  # 到位了换上真的弹窗
        self.assertTrue(closing[-1][3])

    def test_closed_before_it_is_in_place(self):
        dlg = self.dialog()
        plain = self.top.grab().toImage().pixelColor(3, 590).lightness()
        entered, photos, enter, shoot = [], [], Stage.enter, Stage._shoot

        def spy(stage):
            shoot(stage)
            photos.append(stage.back.toImage().pixelColor(3, 590).lightness())
        with mock.patch.object(motion, "still", return_value=False), mock.patch.object(Stage, "_shoot", spy), \
                mock.patch.object(Stage, "enter", lambda stage: (entered.append(1), enter(stage))):
            QTimer.singleShot(60, dlg.reject)
            dlg.exec()
            QTest.qWait(300)
        self.assertEqual(entered, [1])  # 只“打开”一次
        self.assertEqual(photos, [plain, plain])  # 打开、关掉各拍一张，都不是黑的
        self.assertEqual(self.top.grab().toImage().pixelColor(3, 590).lightness(), plain)

    # ---- 点外面
    def test_click_outside_closes(self):
        dlg = self.dialog()
        self.assertEqual(self.during(dlg, self.outside), QDialog.Rejected)

    def test_second_half_of_a_double_click_does_not_close(self):
        dlg = self.dialog()
        self.during(dlg, lambda: self.outside(double=True), lambda: self.assertTrue(dlg.isVisible()), dlg.accept)

    def test_dialogs_that_would_lose_something_stay(self):
        dlg = self.dialog(light=False)
        self.during(dlg, self.outside, lambda: self.assertTrue(dlg.isVisible()), lambda: QTest.keyClick(dlg, Qt.Key_Escape))

    def test_unsaved_changes_ask_first(self):
        for answer, saves, closes in ((None, 0, False), (0, 0, True), (1, 1, True)):  # 继续改、不保存、保存
            with self.subTest(answer=answer):
                saved = []
                dlg = self.dialog(edits=lambda: self.first.get())
                dlg.on_return = lambda dlg=dlg: (saved.append(1), dlg.accept())
                with mock.patch("zmxy.widgets.dialog.ask_choice", return_value=answer) as ask:
                    steps = [lambda: self.first.set("改了"), self.outside]
                    if not closes:
                        steps += [lambda dlg=dlg: self.assertTrue(dlg.isVisible()), dlg.reject]  # “取消”按钮直接关，不问
                    self.during(dlg, *steps)
                ask.assert_called_once()
                self.assertEqual(len(saved), saves)
        dlg = self.dialog(edits=lambda: self.first.get())
        with mock.patch("zmxy.widgets.dialog.ask_choice") as ask:  # 没改过：直接关
            self.during(dlg, self.outside)
        ask.assert_not_called()

    def test_close_button(self):
        dlg = self.dialog()
        cross = next(w for w in dlg.findChildren(QWidget) if w.accessibleName() == "关闭")
        self.assertEqual(self.during(dlg, lambda: QTest.mouseClick(cross, Qt.LeftButton)), QDialog.Rejected)

    # ---- 键盘
    def test_keys_belong_to_the_dialog(self):
        dlg = self.dialog()
        entered = []
        dlg.on_return = lambda: entered.append(1)

        def tab():
            for _ in range(5):
                QTest.keyClick(self.top.focusWidget(), Qt.Key_Tab)
                self.assertTrue(dlg.isAncestorOf(self.top.focusWidget()))

        def no_focus():
            self.top.focusWidget().clearFocus()  # 点了空白处（FocusDrop）
            QTest.keyClick(self.top, Qt.Key_Return)
            QTest.keyClick(self.top, Qt.Key_Escape)
        self.during(dlg, tab, no_focus)
        self.assertEqual(entered, [1])
        self.assertEqual(self.behind.get(), "后面的框")

    def test_first_field_keeps_the_focus_asked_for(self):
        dlg = self.dialog()
        self.second.setFocus()
        self.during(dlg, lambda: self.assertIs(self.top.focusWidget(), self.second), dlg.accept)

    # ---- 弹窗上再开弹窗
    def test_dialog_on_a_dialog(self):
        dlg = self.dialog()

        def nested():
            QTimer.singleShot(0, lambda: (self.assertEqual(len(Stage.open), 2), self.outside()))
            self.assertFalse(widgets.ask_confirm(dlg, "确认", "确定吗？", "好", "取消"))
            self.assertEqual([s.dlg for s in Stage.open], [dlg])  # 只关最上面那个
            self.assertTrue(dlg.isVisible())
        self.during(dlg, nested, dlg.accept)

    # ---- 大小
    def test_too_small_window_scrolls_instead_of_cutting(self):
        big = QWidget()
        big.setFixedSize(300, 380)
        dlg = self.dialog(big)

        def small():
            whole = dlg.height()
            self.top.resize(500, 320)
            self.app.processEvents()
            self.assertLess(dlg.height(), whole)
            self.assertTrue(self.top.rect().adjusted(EDGE, EDGE, -EDGE, -EDGE).contains(dlg.geometry()))
            self.assertGreater(dlg._space.verticalScrollBar().maximum(), 0)
            self.top.resize(800, 700)
            self.app.processEvents()
            self.assertEqual(dlg.height(), whole)
            self.assertEqual(dlg._space.verticalScrollBar().maximum(), 0)
        self.during(dlg, small, dlg.accept)

    def test_title_stays_when_the_content_grows(self):
        more = QWidget()
        more.setFixedSize(200, 120)
        dlg = self.dialog(more)
        more.hide()

        def grow():
            at, high = dlg.y(), dlg.height()
            more.show()
            self.app.processEvents()
            self.assertGreater(dlg.height(), high)
            self.assertEqual(dlg.y(), at)
            self.assertEqual(dlg.geometry(), Stage.open[-1].spot)
        self.during(dlg, grow, dlg.accept)

    # ---- 主窗口没开着、要关了
    def test_own_window_when_there_is_nothing_to_sit_in(self):
        self.top.hide()
        for master in (None, self.top):
            with self.subTest(master=master):
                dlg = widgets.Dialog(master, "标题")
                dlg.body.addWidget(widgets.label("内容"))

                def look(dlg=dlg):
                    self.assertTrue(dlg.isWindow())
                    self.assertTrue(dlg.windowFlags() & Qt.FramelessWindowHint)
                    self.assertTrue(widgets.dialog_open())
                self.during(dlg, look, dlg.accept)
        self.assertFalse(widgets.dialog_open())

    def test_closing_the_window_cancels_open_dialogs(self):
        dlg = self.dialog()

        def nested():
            QTimer.singleShot(0, widgets.close_dialogs)
            self.assertFalse(widgets.ask_confirm(dlg, "确认", "确定吗？", "好", "取消"))
        self.assertEqual(self.during(dlg, nested), QDialog.Rejected)


if __name__ == "__main__":
    unittest.main()
