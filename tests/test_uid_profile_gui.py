"""UID 资料弹窗（2026-11-14 重做）：离屏检查分类切换、搜索、分批显示和复制。"""

import os
import tempfile
import unittest
from pathlib import Path

from zmxy import data
from zmxy.uid import sheet as sh

try:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication, QLabel
except ImportError:
    QApplication = ui = None
else:
    from zmxy import widgets
    from zmxy.uid import ui


def sample(items=3):
    pid = next(iter(data.table("Prop")))
    sid = next(iter(data.table("Skill")))
    bag = {"item": {str(i): {"id": int(pid), "count": i + 1} for i in range(items)}}
    return sh.build(7, {"user": {"name": "对手", "level": 168, "skill": {sid: 8}, "bag": bag}}, "2026-11-14T12:00:00+08:00")


@unittest.skipIf(ui is None, "未安装 PySide6")
class UidProfileGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def open(self, data_sheet):
        dlg = ui.UidProfileDialog(None, data_sheet)
        dlg.show()
        self.app.processEvents()
        self.addCleanup(dlg.close)
        return dlg

    def test_tabs_follow_pages_with_counts(self):
        dlg = self.open(sample())
        self.assertEqual([c.text for c in dlg.tabs], ["概览  1", "技能  1", "背包  3"])

    def test_names_from_other_players_are_shown_as_typed(self):
        """昵称里写 HTML 图片：原样显示成字，不去读那个文件（读网络路径会把 Windows 登录凭据的哈希发出去）。"""
        with tempfile.TemporaryDirectory() as folder:
            picture = Path(folder) / "x.png"
            image = QImage(300, 200, QImage.Format_RGB32)
            image.fill(0)
            self.assertTrue(image.save(str(picture)))
            evil = f'<img src="{picture.as_posix()}">'
            for made in (widgets.label(evil), widgets.elide_label(evil)):
                self.assertLess(made.sizeHint().height(), 100)
                self.assertEqual(made.text(), evil)
        page = sample()
        page.name, page.head = evil, [evil]
        dlg = self.open(page)
        shown = [w for w in dlg.findChildren(QLabel) if w.text() == evil]
        self.assertEqual(len(shown), 2)
        self.assertEqual({w.textFormat() for w in dlg.findChildren(QLabel)}, {Qt.PlainText})
        row = ui.ItemRow(sh.Item(evil))
        self.addCleanup(row.deleteLater)
        self.assertNotIn("<img", row.findChildren(widgets.ElideLabel)[0].toolTip())

    def test_select_switches_page_and_keeps_size(self):
        dlg = self.open(sample())
        size = dlg.size()
        dlg.select(2)
        self.app.processEvents()
        self.assertEqual(dlg.page, 2)
        self.assertTrue(dlg.tabs[2].on and not dlg.tabs[0].on)
        self.assertEqual(len(dlg.area.findChildren(ui.ItemRow)), 3)
        self.assertEqual(dlg.size(), size)

    def test_search_spans_all_pages_and_clicking_tab_clears_it(self):
        dlg = self.open(sample())
        dlg.search.set("×2")
        dlg.refresh()
        self.assertEqual(len(dlg.area.findChildren(ui.ItemRow)), 1)
        dlg.search.set("找不到的东西")
        dlg.refresh()
        self.assertEqual(len(dlg.area.findChildren(ui.ItemRow)) + len(dlg.area.findChildren(ui.Card)), 0)
        dlg.select(1)
        self.assertEqual(dlg.search.get(), "")

    def test_rebuild_before_shown_leaves_no_stray_windows(self):
        """搜索没结果马上点分类：刚加进去、还没轮到显示的“没有找到”被拆掉时，不能变成桌面上的独立小窗口（用户 2026-12-15 报）。"""
        dlg = self.open(sample())
        before = {id(w) for w in QApplication.topLevelWidgets() if w.isVisible()}
        dlg.search.set("找不到的东西")
        dlg.refresh()
        dlg.select(1)  # 同一轮里重建，中间没处理事件
        self.app.processEvents()
        stray = [w for w in QApplication.topLevelWidgets() if w.isVisible() and id(w) not in before]
        self.assertEqual(stray, [])

    def test_big_group_shows_first_batch_then_rest(self):
        dlg = self.open(sample(ui.FIRST + 5))
        dlg.select(2)
        self.assertEqual(len(dlg.area.findChildren(ui.ItemRow)), ui.FIRST)
        more = next(b for b in dlg.area.findChildren(ui.RButton) if b.text.startswith("显示其余"))
        more.command()
        self.app.processEvents()
        self.assertEqual(len(dlg.area.findChildren(ui.ItemRow)), ui.FIRST + 5)

    def test_copy_all(self):
        s = sample()
        dlg = self.open(s)
        dlg.copy_all()
        self.assertEqual(QApplication.clipboard().text(), s.text())


if __name__ == "__main__":
    unittest.main()
