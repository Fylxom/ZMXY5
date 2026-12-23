"""任务行上的摘要文字：什么都没选时不读数据表，文字和读了表时一样；选了的照样显示名字。全离线，假账号。"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.support import close_window
from zmxy import data, store

try:
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None
else:
    from zmxy import gui

NOTHING = {"festival": "3 项任务", "union_boss": "未设置目标伤害", "world_boss": "存档 3 · 中档 · 未选择"}  # 没存过选项时；其余任务都是“未选择”
NONE_PICKED = (  # 存过选项、但一项都没选
    ("nine_tower", {"levels": [], "times": 2}, "未选择"),
    ("nine_tower", {"merge": True}, "未选择 · 合并精英"),
    ("nine_tower", {"merge": True, "levels": [], "times": 2}, "未选择 · 合并精英"),
    ("nine_tower", {"merge": False, "levels": []}, "未选择"),
    ("world_boss", {"mode": "low"}, "存档 3 · 低档 · 未选择"),
    ("world_boss", {"mode": "high", "levels": []}, "存档 3 · 高档 · 未选择"),
    ("world_boss", {"mode": "不认识"}, "存档 3 · 中档 · 未选择"),
    ("dungeon_main", {"levels": [], "times": 5, "sellers": [1]}, "未选择"),
    ("tongtian_consult", {"materials": []}, "未选择"),
)
PICKED = (
    ("nine_tower", {"levels": [100011]}, "普通·1层 ×1"),
    ("nine_tower", {"merge": True, "levels": [100011], "times": 2}, "1层 ×2 · 合并精英"),
    ("nine_tower", {"merge": True, "levels": [99999999]}, "未选择 · 合并精英"),
    ("world_boss", {"levels": [960101], "mode": "low"}, "存档 3 · 低档 · 极·金之祖巫"),
    ("world_boss", {"levels": [960101, 960201, 960301]}, "存档 3 · 中档 · 3 祖巫"),
    ("world_boss", {"levels": [99999999]}, "存档 3 · 中档 · 未选择"),
    ("dungeon_main", {"levels": [1, 2], "times": 3}, "碧玉径、邀月廊 ×3"),
    ("dungeon_main", {"levels": [1, 2, 3, 4], "times": 0}, "4 关 · 次数 0"),
    ("dungeon_main", {"levels": [1], "sellers": [1, 2]}, "碧玉径 ×1 · 补货(2)"),
    ("dungeon_main", {"levels": [99999999, 1]}, "碧玉径 ×1"),       # 已经不在表里的不算
    ("dungeon_main", {"levels": [99999999, 88888888]}, "未选择"),    # 选过的全都不在表里了
    ("tongtian_consult", {"materials": [101042001, 101042002]}, "土灵参、火灵参"),
    ("pet_catch", {"levels": [10001]}, "天马"),
    ("daily_quest", {"levels": [30010]}, "碧玉径"),
)


@unittest.skipIf(QApplication is None, "需要 PySide6")
class SummaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = store.Store(Path(self.tmp.name) / "settings.json")
        self.store.accounts.append({**self.store.new_account(()), "username": "甲", "name": "甲"})
        self.win = gui.App(background=True, store=self.store)
        self.win._timer.stop()
        self.addCleanup(close_window, self.win)
        self.addCleanup(lambda: self.app.setQuitOnLastWindowClosed(True))
        self.win._wide_cfg(self.store.accounts[0], "world_boss")["record"] = 3

    def text(self, tid, opt):
        acc = self.store.accounts[0]
        cfg = self.win._wide_cfg(acc, tid) if tid in self.win.wide else self.store.save_cfg(acc, 1)
        cfg.setdefault("options", {})[tid] = opt
        return self.win._summary(tid, acc, self.store.save_view(acc, 1))

    def test_nothing_picked_reads_no_tables(self):
        self.win._names.clear()
        data.use(data.TABLE_ROOT)  # 缓存全清掉：谁要读表，这时一定得打开文件
        with mock.patch.object(data, "path_of", side_effect=AssertionError("什么都没选，不该读数据表")):
            for tid in self.win.summaries:
                with self.subTest(task=tid):
                    self.assertEqual(self.text(tid, {}), NOTHING.get(tid, "未选择"))
            for tid, opt, want in NONE_PICKED:
                with self.subTest(task=tid, opt=opt):
                    self.assertEqual(self.text(tid, opt), want)

    def test_picked_ones_show_their_names(self):
        for tid, opt, want in PICKED:
            with self.subTest(task=tid, opt=opt):
                self.assertEqual(self.text(tid, opt), want)

    def test_unreadable_table_only_shows_when_something_is_picked(self):
        self.win._names.clear()
        data.use(data.TABLE_ROOT)
        with mock.patch.object(data, "path_of", side_effect=data.DataError("表坏了")):
            self.assertEqual(self.text("dungeon_main", {"levels": [1]}), "选项读取失败：DataError")
            self.assertEqual(self.text("dungeon_main", {}), "未选择")


if __name__ == "__main__":
    unittest.main()
