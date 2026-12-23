"""衔接动画：展开收起时点的那一行不跳、每一步都连得上，动到一半又点也接得住；开关滑到一半不被打断；弹窗变高变矮标题栏不动。全离线。"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.support import close_window

try:
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication, QWidget
except ImportError:
    QApplication = None
else:
    from zmxy import core, globalcfg, gui, widgets
    from zmxy.logtable import LogTable
    from zmxy.store import Store
    from zmxy.widgets import motion

STEP = 10  # 每隔多少毫秒看一次


@unittest.skipIf(QApplication is None, "未安装 PySide6")
class MotionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        patch = mock.patch.object(motion, "still", return_value=False)  # 离屏也真的播
        patch.start()
        self.addCleanup(patch.stop)

    def settle(self):
        for _ in range(4):
            self.app.processEvents()

    def play(self, glide, look, start=0, end=motion.SPAN):
        """一格一格走（不等真的时间），返回每一格 look() 看到的。"""
        glide.pause()
        seen = []
        for ms in range(start, end + 1, STEP):
            glide.setCurrentTime(ms)
            seen.append(look())
        return seen

    def assertSmooth(self, seen, most):
        """一直往一个方向走，没有一格跳得特别远。"""
        moves = [b - a for a, b in zip(seen, seen[1:])]
        self.assertLessEqual(max(map(abs, moves), default=0), most, seen)
        self.assertFalse(min(moves) < -1 and max(moves) > 1, seen)

    def window(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = Store(Path(tmp.name) / "settings.json")
        store.accounts[:] = [{"username": f"u{i}", "name": f"账号{i}"} for i in range(6)]
        with mock.patch.object(gui, "Store", return_value=store):
            win = gui.App(background=True)
        win._timer.stop()
        self.addCleanup(lambda: self.app.setQuitOnLastWindowClosed(True))
        self.app.setQuitOnLastWindowClosed(False)
        self.addCleanup(close_window, win)
        win.current = 0
        win._set_slot(1)
        win.resize(900, 640)
        win.show()
        self.settle()
        return win

    def test_timer_rows_unfold_without_jumping(self):
        win = self.window()
        win.show_global()
        self.settle()
        port, glide = win.pages["global"].viewport(), win.folds["global"].unroll.glide
        items = list(globalcfg.ITEMS)
        for old, item in ((None, items[0]), (items[0], items[3]), (items[3], items[-1]), (items[-1], items[1]), (items[1], items[1])):
            with self.subTest(old=old, item=item):
                row = win.timer_rows[item]
                top = lambda: row.mapTo(port, QPoint()).y()
                before = (top(), row.height())
                win._fold_timer(item)
                self.assertEqual((top(), row.height()), before)  # 刚点下去，画面和原来一样
                seen = self.play(glide, lambda: (top(), row.height(), row.fold.part))
                self.assertSmooth([y for y, _h, _p in seen], 80)
                self.assertSmooth([h for _y, h, _p in seen], 80)
                self.assertSmooth([p * 100 for *_x, p in seen], 40)
                y, high, _part = seen[-1]
                self.settle()
                self.assertEqual((top(), row.height()), (y, high))  # 走完以后不再动一下
                self.assertGreaterEqual(y, 0)
                self.assertLessEqual(y + high, port.height())
                self.assertEqual([k for k, r in win.timer_rows.items() if not r.inner.isHidden()], [] if old == item else [item])

    def test_clicking_again_halfway_goes_on_from_there(self):
        win = self.window()
        win.show_global()
        self.settle()
        glide = win.folds["global"].unroll.glide
        first, second = (win.timer_rows[item] for item in list(globalcfg.ITEMS)[:2])
        win._fold_timer(list(globalcfg.ITEMS)[0])
        self.play(glide, lambda: None, end=60)
        half = first.height()
        win._fold_timer(list(globalcfg.ITEMS)[1])  # 第一项放到一半就点第二项
        self.assertEqual(first.height(), half)
        self.assertSmooth(self.play(glide, first.height), 80)
        self.assertEqual((first.height(), first.inner.isHidden(), second.inner.isHidden()), (first.head.height(), True, False))

    def test_scrolling_by_hand_is_not_fought(self):
        win = self.window()
        win.show_global()
        item = globalcfg.ITEMS[0]
        win._fold_timer(item)
        win.folds["global"].unroll.glide.finish()
        self.settle()
        bar, glide = win.pages["global"].verticalScrollBar(), win.folds["global"].unroll.glide
        self.assertGreater(bar.maximum(), 40)
        win._fold_timer(globalcfg.ITEMS[1])
        self.play(glide, lambda: None, end=50)
        bar.setValue(bar.maximum() // 2)
        at = bar.value()
        self.assertTrue(all(y <= at for y in self.play(glide, bar.value, start=60)))
        self.assertIsNone(win.folds["global"].unroll.top)

    def test_log_rows_unfold_without_jumping(self):
        table = LogTable()
        self.addCleanup(table.close)
        table.resize(700, 300)
        table.show()
        for i in range(14):
            table.put("账号1", f"任务{i}", core.SUBMITTED, "做完；详情：" + "；".join(f"第 {n} 条说明写得比较长" for n in range(5)))
        self.settle()
        bar, glide = table.cv.verticalScrollBar(), table.unroll.glide
        bar.setValue(0)
        table.following = False
        top = lambda i: table._row_top(i) - bar.value()
        for old, i in ((None, 2), (2, 7), (7, 5), (5, 5), (None, 3), (3, 3)):
            with self.subTest(old=old, i=i):
                before = top(i)
                table.select(None if old == i else i)
                self.assertEqual(top(i), before)
                seen = self.play(glide, lambda: (top(i), table.tall, table._top(len(table.view))))
                for n in range(3):
                    self.assertSmooth([x[n] for x in seen], 80)
                self.settle()
                self.assertEqual((top(i), table.tall, table.shut), (*seen[-1][:2], {}))
                self.assertGreaterEqual(top(i), 0)
                self.assertLessEqual(top(i) + table.rh + table.tall, table.cv.viewport().height())
        bar.setValue(0)
        table.select(3)
        self.play(glide, lambda: None, end=50)
        half = table.tall
        table.select(4)  # 放到一半就点下一条，再点回来
        self.assertEqual(table._gaps(), {3: half})
        self.play(glide, lambda: None, end=20)
        left = table._gaps()[3]
        table.select(3)
        self.assertEqual(table.tall, left)
        self.play(glide, lambda: None)
        self.assertEqual(table.tall, table.full)

    def test_closing_a_log_row_at_the_bottom_slides_back_to_the_bottom(self):
        """停在最底部看着新日志，点开最后几条再收起：平滑回到最底部，接着跟新日志。"""
        table = LogTable()
        self.addCleanup(table.close)
        table.resize(700, 300)
        table.show()
        for i in range(14):
            table.put("账号1", f"任务{i}", core.SUBMITTED, "做完；详情：多等了 3 秒；少打了 1 场")
        self.settle()
        bar, glide = table.cv.verticalScrollBar(), table.unroll.glide
        table.select(12)
        self.play(glide, lambda: None)
        table.select(None)
        self.assertSmooth(self.play(glide, bar.value), 60)
        self.assertEqual((bar.value(), table.following), (bar.maximum(), True))

    def test_changing_the_list_ends_the_motion_at_once(self):
        table = LogTable()
        self.addCleanup(table.close)
        table.resize(700, 300)
        table.show()
        for i in range(4):
            table.put("账号1", f"任务{i}", core.SUBMITTED, "做完；详情：多等了 3 秒")
        self.settle()
        for change in (lambda: table.set_filter("账号1"), table.clear):
            table.select(1)
            table.select(2)
            change()
            self.assertEqual((table.shut, table.t, table.tall), ({}, 1.0, table.full))

    def test_switches_finish_sliding_when_the_page_reloads(self):
        """点了开关，页面跟着把设置重新读一遍：正在滑的不能一下跳到头。"""
        box = QWidget()
        self.addCleanup(box.close)
        lay = widgets.hbox(box)
        switch, seg = widgets.Switch(), widgets.Segmented([("甲", "a"), ("乙", "b")], "a")
        lay.addWidget(switch)
        lay.addWidget(seg)
        box.show()
        for w, act in ((switch, lambda: (setattr(switch, "on", True), switch.glide.to(1.0))), (seg, lambda: (setattr(seg, "value", "b"), seg.glide.to(seg._spot())))):
            act()
            w.glide.pause()
            w.glide.setCurrentTime(40)
            half = w.glide.now
            self.assertTrue(0 < half < w.glide.goal)
            w.set(w.get())
            self.assertEqual(w.glide.now, half)
        seg.set("a")  # 真的换了：直接到位
        self.assertEqual((seg.x, switch.glide.goal), (0.0, 1.0))

    def test_dialog_title_stays_when_the_content_grows(self):
        dlg = widgets.Dialog(None, "标题")
        self.addCleanup(dlg.close)
        more = QWidget()
        more.setFixedSize(200, 120)
        dlg.body.addWidget(widgets.label("内容"))
        dlg.body.addWidget(more)
        more.hide()
        dlg.show()
        dlg.move(60, 80)
        self.settle()
        for on in (True, False):
            high = dlg.height()
            more.setVisible(on)
            self.settle()
            self.assertNotEqual(dlg.height(), high)
            self.assertEqual(dlg.y(), 80)


if __name__ == "__main__":
    unittest.main()
