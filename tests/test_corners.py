"""圆角怎么画：四个角一样、贴满四边、矮框放得下；输入框点进去以后外圈大小和字的位置不变。离屏运行。"""

import os
import unittest

try:
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None
else:
    from zmxy import widgets


@unittest.skipIf(QApplication is None, "未安装 PySide6")
class CornerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def draw(self, w, h, paint):
        """画出来每个点有多实（0–255），一行一个列表。"""
        image = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.transparent)
        p = QPainter(image)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#000000"))
        paint(p, QRectF(0, 0, w, h))
        p.end()
        return [[image.pixelColor(x, y).alpha() for x in range(w)] for y in range(h)]

    def assertNear(self, one, two):
        """两张图一样（抗锯齿算出来的边差一两级不算）。"""
        self.assertLessEqual(max(abs(a - b) for x, y in zip(one, two) for a, b in zip(x, y)), 6)

    def test_four_corners_match_and_reach_the_edges(self):
        for w, h, r in ((300, 36, None), (44, 22, None), (300, 60, 14), (200, 20, 14), (15, 15, None)):  # 200×20 放不下 14 的角，自动缩小
            with self.subTest(w=w, h=h, r=r):
                dots = self.draw(w, h, lambda p, box: widgets.rounded(p, box, r))
                self.assertNear(dots, dots[::-1])
                self.assertNear(dots, [row[::-1] for row in dots])
                self.assertGreater(min(dots[0][w // 2], dots[h // 2][0]), 250)
                self.assertLess(dots[0][0], 30)

    def test_frame_keeps_its_outline_when_active(self):
        """蓝框比灰框粗，多出来的只往里长。"""
        def outline(active):
            dots = self.draw(300, 36, lambda p, box: widgets.frame(p, box, active, False))
            return [next(x for x, dot in enumerate(row) if dot > 127) for row in dots]
        self.assertLessEqual(max(abs(a - b) for a, b in zip(outline(True), outline(False))), 1)  # 弯的地方取整会差一个点

    def test_field_text_stays_put_when_focused(self):
        field = widgets.Field("123456")
        self.addCleanup(field.close)
        field.show()
        field.grab()  # 画过一次，Qt 才算好字的高低位置
        before = field.cursorRect().topLeft()
        field.setFocus()
        field.grab()
        self.assertEqual(field.cursorRect().topLeft(), before)


if __name__ == "__main__":
    unittest.main()
