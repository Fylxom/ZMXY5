"""每日定时的执行记录：落盘、只留最近三天。全部离线。"""

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from zmxy import timerlog


class TimerLogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = Path(self.tmp.name) / "sub" / "timer_log.txt"
        timerlog._pruned = {}

    def put(self, day, detail, hour=20):
        timerlog.write("号 · 存档 1", "联盟药园", "已执行", detail, datetime(2026, 10, day, hour, 30, 5), self.file)

    def test_one_line_per_record(self):
        self.put(8, "采摘 3\n浇灌 2")
        self.assertEqual(self.file.read_text(encoding="utf-8"), "2026-10-08 20:30:05  号 · 存档 1  联盟药园  [已执行]  采摘 3；浇灌 2\n")

    def test_folder_removed_while_running_is_made_again(self):
        self.put(8, "一")
        self.file.unlink()
        self.file.parent.rmdir()
        self.put(8, "二")
        self.put(8, "三")
        self.assertEqual([ln.split()[-1] for ln in self.file.read_text(encoding="utf-8").splitlines()], ["二", "三"])

    def test_unwritable_place_is_ignored(self):
        blocker = Path(self.tmp.name) / "sub"
        blocker.write_text("这里是个文件，建不了目录", encoding="utf-8")
        self.put(8, "一")
        self.assertEqual(blocker.read_text(encoding="utf-8"), "这里是个文件，建不了目录")

    def test_half_written_character_does_not_stop_the_log(self):
        """断电时最后一个字只写进去一半：照样清旧的、接着记、读得出来。原来每记一条都抛错，任务读到的信息也跟着存不上。"""
        self.file.parent.mkdir()
        self.file.write_bytes("2020-01-01 00:00:00  旧\n2026-10-08 20:00:00  账号".encode()[:-1])
        self.put(8, "一")
        text = timerlog.read(datetime(2026, 10, 8, 21), self.file)
        self.assertNotIn("旧", text)
        self.assertTrue(text.endswith("一\n"))

    def test_keeps_last_three_days(self):
        for day in (5, 6, 7, 8):
            self.put(day, f"d{day}")
        text = timerlog.read(datetime(2026, 10, 8, 21, 0), self.file)
        self.assertEqual([ln[:10] for ln in text.splitlines()], ["2026-10-06", "2026-10-07", "2026-10-08"])

    def test_read_prunes_even_without_new_writes(self):
        self.put(5, "old")
        self.assertEqual(timerlog.read(datetime(2026, 10, 9, 0, 0), self.file), "")

    def test_missing_file_reads_empty(self):
        self.assertEqual(timerlog.read(file=self.file), "")


if __name__ == "__main__":
    unittest.main()
