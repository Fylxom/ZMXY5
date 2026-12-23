"""第二次点开程序：交给已经开着的那个，它正忙着搭窗口也等一等。"""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

try:
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None
else:
    from zmxy.instance import Instance

SEND_SHOW = """
import pathlib, sys
from PySide6.QtCore import QCoreApplication
from zmxy.instance import Instance
app = QCoreApplication([])
sys.exit(0 if Instance(pathlib.Path(sys.argv[1])).send("show") else 1)
"""


@unittest.skipIf(QApplication is None, "未安装 PySide6")
class SecondClickTests(unittest.TestCase):
    def test_waits_for_a_window_still_being_built(self):
        """第一个程序正在搭窗口、两秒多没空理人：第二次点开要等它，不能弹“程序正在运行，请稍后重试”。"""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            path, received = Path(directory) / "settings.json", []
            first = Instance(path)
            sender = None
            try:
                self.assertTrue(first.acquire())
                first.listen(received.append)
                sender = subprocess.Popen([sys.executable, "-c", SEND_SHOW, str(path)], cwd=Path(__file__).parents[1])
                time.sleep(2.5)  # 主线程忙着，不转事件循环
                deadline = time.monotonic() + 15
                while sender.poll() is None and time.monotonic() < deadline:
                    app.processEvents()
                self.assertEqual((sender.poll(), received), (0, ["show"]))
            finally:
                if sender is not None:
                    sender.kill()
                    sender.wait()
                first.close()


if __name__ == "__main__":
    unittest.main()
