"""一个账号一行的存档方块（定时页展开后选谁来做）：点哪个算哪个，选了 / 做不了各一种底色。离屏运行。"""

import os
import unittest

try:
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None
else:
    from zmxy import widgets

NAME = 80


@unittest.skipIf(QApplication is None, "未安装 PySide6")
class SlotRowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.clicks = []
        self.row = widgets.SlotRow("账号", NAME, self.clicks.append)
        self.addCleanup(self.row.deleteLater)

    def mouse(self, kind, x, button=Qt.NoButton):
        at = QPointF(x, 10)
        self.app.sendEvent(self.row, QMouseEvent(kind, at, at, button, button, Qt.NoModifier))

    def middle(self, slot):
        return NAME + (slot - 0.5) * self.row.CELL

    def test_click_gives_the_slot_under_the_mouse(self):
        for slot in (1, 8, 3):
            self.mouse(QEvent.MouseButtonPress, self.middle(slot), Qt.LeftButton)
        self.mouse(QEvent.MouseButtonPress, self.middle(2), Qt.RightButton)
        self.mouse(QEvent.MouseButtonPress, 10, Qt.LeftButton)  # 点名字不算
        self.assertEqual(self.clicks, [1, 8, 3])

    def test_hand_only_over_slots(self):
        self.mouse(QEvent.MouseMove, self.middle(4))
        self.assertEqual((self.row.hover, self.row.cursor().shape()), (4, Qt.PointingHandCursor))
        self.mouse(QEvent.MouseMove, 10)
        self.assertEqual((self.row.hover, self.row.cursor().shape()), (None, Qt.ArrowCursor))
        self.mouse(QEvent.MouseMove, self.middle(4))
        self.app.sendEvent(self.row, QEvent(QEvent.Leave))
        self.assertIsNone(self.row.hover)

    def test_colors_tell_picked_and_stuck_apart(self):
        self.row.set({2, 5}, {5})
        shot = self.row.grab().toImage()
        fill = lambda slot: shot.pixelColor(int(self.middle(slot) - self.row.CELL / 2) + 5, self.row.HIGH // 2).name().upper()
        self.assertEqual(fill(2), widgets.CHOSEN)
        self.assertEqual(fill(1), widgets.CARD)
        self.assertNotIn(fill(5), (widgets.CHOSEN, widgets.CARD))


if __name__ == "__main__":
    unittest.main()
