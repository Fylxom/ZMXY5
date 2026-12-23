"""工作线程放进队列的事件：马上叫醒主线程来取，不等 100 毫秒的定时器。离屏运行，全部离线。"""

import os
import sys
import threading
import time
import unittest
from unittest import mock

try:
    from PySide6.QtCore import QObject, Qt, QTimer
    from PySide6.QtWidgets import QApplication, QDialog
    from shiboken6 import delete
except ImportError:
    QApplication, QObject = None, object
else:
    from zmxy.mainwin import events


class Win(QObject):
    """只有收事件那几样的窗口：定时器开着但一分钟才响一次，收到的都是被叫醒取的。"""

    def __init__(self, queue):
        super().__init__()
        self.events, self.got, self.pumps = queue, [], 0
        self._timer = QTimer(self)
        self._timer.start(60_000)

    def _pump(self):
        self.pumps += 1
        while not self.events.empty():
            self.handle(self.events.get_nowait())

    def handle(self, item):
        self.got.append((item, threading.current_thread() is threading.main_thread()))


@unittest.skipIf(QApplication is None, "未安装 PySide6")
class EventQueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.queue = events.EventQueue()
        self.win = self.queue.win = Win(self.queue)
        self.errors = []  # 槽里抛的异常 PySide 只打印，不会让测试失败：自己收着
        hook = mock.patch.object(sys, "excepthook", lambda *exc: self.errors.append(exc))
        hook.start()
        self.addCleanup(hook.stop)
        self.addCleanup(lambda: self.assertEqual(self.errors, []))

    def put(self, *items):
        """在工作线程里放。"""
        worker = threading.Thread(target=lambda: [self.queue.put(item) for item in items])
        worker.start()
        worker.join()

    def spin(self, until, limit=5.0):
        end = time.monotonic() + limit
        while not until() and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.001)
        self.assertTrue(until(), "等不到")

    def test_event_from_a_worker_is_taken_on_the_main_thread_without_the_timer(self):
        self.put("甲")
        self.assertEqual(self.win.got, [])  # 只是叫一声，不在工作线程里取
        self.spin(lambda: self.win.got)
        self.assertEqual(self.win.got, [("甲", True)])

    def test_a_burst_wakes_once_and_the_next_burst_waits_out_the_gap(self):
        rung = []
        self.queue._rang.connect(lambda: rung.append(1), Qt.ConnectionType.DirectConnection)
        self.put(*range(300))
        self.assertEqual(len(rung), 1)
        self.app.processEvents()
        self.assertEqual((len(self.win.got), self.win.pumps), (300, 1))
        with mock.patch.object(events.time, "monotonic", return_value=self.queue._rest_until - 0.02):  # 刚取完：先不取
            for item in range(50):
                self.put(item)
                self.app.processEvents()
            self.assertEqual(self.win.pumps, 1)
        self.spin(lambda: len(self.win.got) == 350)
        self.assertEqual(self.win.pumps, 2)

    def test_event_put_while_taking_is_not_missed(self):
        self.win.handle = lambda item: (self.win.got.append(item), item < 3 and self.put(item + 1))
        self.put(0)
        self.spin(lambda: self.win.got == [0, 1, 2, 3])

    def test_dialog_in_a_handler_does_not_hold_back_later_events(self):
        dlg = QDialog()
        self.addCleanup(dlg.deleteLater)
        late = QTimer(dlg, singleShot=True, interval=3000)  # 兜底：卡住了也别让测试挂死
        late.timeout.connect(dlg.reject)

        def handle(item):
            self.win.got.append(item)
            if item == "弹窗":
                QTimer.singleShot(0, lambda: self.put("执行结束"))
                late.start()
                dlg.exec()
            else:
                dlg.accept()  # 弹窗开着时收到了

        self.win.handle = handle
        self.put("弹窗")
        self.spin(lambda: self.win.got)
        self.assertEqual(self.win.got, ["弹窗", "执行结束"])
        self.assertEqual(dlg.result(), QDialog.Accepted)

    def test_new_window_gets_what_was_called_for_the_old_one(self):
        old, self.win = self.win, Win(self.queue)
        self.put("换窗口前放的")
        self.queue.win = self.win
        delete(old)
        self.put("换窗口后放的")
        self.spin(lambda: len(self.win.got) == 2)
        self.assertEqual((old.pumps, old.got), (0, []))

    def test_destroyed_or_stopped_window_is_left_alone(self):
        self.win._timer.stop()  # 停了定时器 = 不收事件了
        self.put("停了")
        self.app.processEvents()
        self.assertEqual(self.win.pumps, 0)
        delete(self.win)
        self.put("销毁了")
        self.app.processEvents()
        self.assertEqual(self.win.pumps, 0)
        self.assertEqual([self.queue.get_nowait(), self.queue.get_nowait()], ["停了", "销毁了"])

    def test_works_as_a_plain_queue_before_any_window(self):
        queue = events.EventQueue()
        queue.put("甲")
        queue.put_nowait("乙")
        self.app.processEvents()
        self.assertEqual([queue.get(timeout=0.02), queue.get_nowait(), queue.empty()], ["甲", "乙", True])


if __name__ == "__main__":
    unittest.main()
