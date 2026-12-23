"""界面排版：文字不被切掉、控件不出界、不互相压住；默认窗口下日常页一屏放得下；窗口拉窄了定时页的按钮都还在。全离线。"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.support import close_window, press

try:
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QFontDatabase
    from PySide6.QtWidgets import QApplication, QLabel, QScrollArea, QWidget
except ImportError:
    QApplication = None
else:
    from zmxy import globalcfg, gui, widgets
    from zmxy.dialogs import ChoiceDialog, RefineDialog
    from zmxy.mainwin import pages
    from zmxy.store import Store
    from zmxy.widgets import text as texts

FONTS = ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyhbd.ttc")


def cut_texts(root) -> list[str]:
    """看得见但没写全的文字：单行标签比字窄、说明文字比算好的高度矮。会自己省略的（ElideLabel）、小问号不算。"""
    out = []
    for lbl in root.findChildren(QLabel):
        text = lbl.text()
        if not text or not lbl.isVisibleTo(root) or isinstance(lbl, (widgets.ElideLabel, texts._Hint)) or "<" in text:
            continue
        if isinstance(lbl, widgets.NoteLabel):
            if lbl.height() < lbl.flow.height:
                out.append(text)
        elif not lbl.wordWrap() and widgets.measure(lbl.font(), text) > lbl.width() + 1:
            out.append(text)
    return out


def outside(root, kinds) -> list[str]:
    """看得见、但伸到 root 左右边界外面的控件。"""
    out = []
    for w in root.findChildren(QWidget):
        if not isinstance(w, kinds):
            continue
        x = w.mapTo(root, QPoint()).x()
        if w.isVisibleTo(root) and w.width() and (x < 0 or x + w.width() > root.width()):
            out.append(f"{type(w).__name__} {getattr(w, 'text', '')!r} {x}+{w.width()} > {root.width()}")
    return out


@unittest.skipIf(QApplication is None or not Path(FONTS[0]).exists(), "需要 PySide6 和微软雅黑")
class LayoutTests(unittest.TestCase):
    CONTROLS = ()

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])
        for path in FONTS:  # offscreen 不自动加载系统中文字体
            QFontDatabase.addApplicationFont(path)
        cls.CONTROLS = (widgets.RButton, widgets.Switch, widgets.Segmented, widgets.Field, widgets.Chip, widgets.SlotRow)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "settings.json")
        self.store.accounts[:] = [{"username": "u", "name": "名字比较长的账号"}, {"username": "v", "name": "乙"}]
        with mock.patch.object(gui, "Store", return_value=self.store):
            self.win = gui.App(background=True)
        self.win._timer.stop()
        self.addCleanup(lambda: self.app.setQuitOnLastWindowClosed(True))
        self.app.setQuitOnLastWindowClosed(False)
        self.addCleanup(close_window, self.win)
        self.win.current = 0
        self.win._set_slot(1)

    def show_at(self, wide, high):
        self.win.resize(wide, high)
        self.win.show()
        self.settle()

    def settle(self):
        for _ in range(4):
            self.app.processEvents()

    def pages(self):
        """逐页打开：(名字, 这一页的滚动区里的内容)。"""
        for key in ("tasks", "limited", "weekly"):
            self.win.global_view = False
            self.win.on_select()
            self.win.page.set(key)
            self.win._show_page()
            self.settle()
            yield key, self.area()
        self.win.show_global()
        self.settle()
        yield "global", self.area()

    def area(self) -> "QScrollArea":
        page = self.win.stack.currentWidget()
        return page if isinstance(page, QScrollArea) else page.findChild(QScrollArea)

    def test_pages_show_all_text_and_controls(self):
        for wide, high in ((1060, 810), (820, 620)):
            self.show_at(wide, high)
            for name, area in self.pages():
                with self.subTest(page=name, wide=wide):
                    self.assertLessEqual(area.widget().width(), area.viewport().width())  # 没有被撑宽，右边不会被切掉
                    self.assertEqual(outside(area.widget(), self.CONTROLS), [])
                    self.assertEqual(cut_texts(area.widget()), [])

    def test_without_accounts_only_offers_to_add_one(self):
        """还没有账号：主区域只有“添加账号”，点了没用的页签、执行、存档都收起；定时页照样能看；加了账号就都回来。"""
        accounts = list(self.store.accounts)
        self.store.accounts[:] = []
        self.show_at(1060, 810)
        self.win.refresh_accounts()
        self.settle()
        useless = (self.win.page, self.win.scope, self.win.btn_run, self.win.btn_stop, self.win.slot_box)
        self.assertIs(self.win.stack.currentWidget(), self.win.pages["empty"])
        self.assertFalse(any(w.isVisible() for w in useless))
        self.win.show_global()
        self.assertIs(self.win.stack.currentWidget(), self.win.pages["global"])
        self.win.global_view = False
        self.store.accounts[:] = accounts
        self.win.refresh_accounts(0)
        self.assertTrue(all(w.isVisible() for w in useless))
        self.assertIs(self.win.stack.currentWidget(), self.win.pages[self.win.page.get()])

    def test_daily_page_fits_the_default_window(self):
        self.show_at(1060, 810)
        name, area = next(self.pages())
        self.assertEqual((name, area.verticalScrollBar().maximum()), ("tasks", 0))

    def test_choice_dialogs_show_all_text(self):
        cfg = self.store.save_cfg(self.store.accounts[0], 1)
        for spec in self.win.specs.values():
            if not spec.choices or spec.id == "pet_cultivation":
                continue
            with self.subTest(task=spec.id):
                dlg = ChoiceDialog(self.win, spec, self.store.accounts[0], 1, cfg)
                self.addCleanup(dlg.deleteLater)
                dlg.show()
                self.settle()
                self.assertEqual(cut_texts(dlg), [])
                self.assertEqual(outside(dlg, self.CONTROLS), [])
                self.assertLessEqual(dlg.width(), 760)
                dlg.close()

    def test_search_bar_only_for_long_lists(self):
        for tid, shown in (("dungeon_main", True), ("ten_yama", False)):
            dlg = ChoiceDialog(self.win, self.win.specs[tid], self.store.accounts[0], 1, {"profile": {}, "options": {}})
            self.addCleanup(dlg.deleteLater)
            self.assertEqual(dlg.search.isVisibleTo(dlg), shown)
            dlg.close()

    def test_refine_dialog_is_short_until_a_fabao_is_known(self):
        """没读到法宝时没有条件可设：筛选藏起来、窗口矮；读到以后出现。"""
        def heights(profile):
            dlg = RefineDialog(self.win, self.store.accounts[0], 1, {"profile": profile, "options": {}})
            self.addCleanup(dlg.deleteLater)
            dlg.show()
            self.settle()
            page = dlg.pages["fabao"]
            got = page.filters.isVisibleTo(dlg), dlg.height()
            self.assertEqual(cut_texts(dlg.stack.currentWidget()), [])
            dlg.close()
            return got
        empty, tall = heights({}), heights({"fabaos": [{"entity": 1, "id": 130080001, "name": "清境拂尘", "worn": True, "index": 0, "growth": 40, "wish": []}]})
        self.assertEqual((empty[0], tall[0]), (False, True))
        self.assertLess(empty[1], tall[1])

    def test_weekly_tasks_are_picked_like_everywhere_else(self):
        """周常页的任务：点名字或空白处选中，页签右边出现“只执行”；宽窄都点得准；换到别的页先收起，回来还在。"""
        win = self.win
        for wide in (1060, 700):
            self.show_at(wide, 700)
            win.page.set("weekly")
            win._show_page()
            self.settle()
            for card in win.weekly_cards:
                for i, tid in enumerate(card.tids):
                    with self.subTest(wide=wide, tid=tid):
                        name, spot = win.task_labels[tid], card._spot(i)
                        self.assertTrue(spot.contains(name.geometry()))
                        for x, y in ((name.x() + 4, name.geometry().center().y()), (spot.right() - 2, spot.top() + 2)):  # 名字上、最右边的空白处
                            win.picked_task = None
                            press(card, x, y, card.steady.last + 1000)
                            self.assertEqual((win.picked_task, card.picked), (tid, i))
                            self.assertEqual((win.btn_one.isVisible(), win.btn_one.text), (True, f"只执行「{win._title(tid)}」"))
            self.assertEqual(sum(card.picked is not None for card in win.weekly_cards), 1)
        for key, shown in (("tasks", False), ("log", False), ("weekly", True)):
            win.page.set(key)
            win._show_page()
            self.assertEqual(win.btn_one.isVisible(), shown, key)

    def test_picking_a_foe_does_not_move_the_segments(self):
        """竞技场点“指定”，旁边多出打谁：正在点的那一排不从鼠标底下跳走。"""
        win = self.win
        self.show_at(1060, 810)
        for tid, (box, _name) in win.foe_rows.items():
            with self.subTest(tid):
                seg = win.mode_vars[tid]
                seg.set(next(value for _text, value in seg.options if value != "target"))
                win.refresh_targets()
                self.settle()
                at, shown = seg.geometry(), []
                for value in ("target", seg.options[-1][1]):
                    seg.set(value)
                    win.save_mode(win.specs[tid])
                    self.settle()
                    shown.append(box.isVisible())
                    self.assertEqual(seg.geometry(), at)
                self.assertEqual(shown, [True, False])

    def test_every_task_is_on_a_page_and_layout_has_no_stale_names(self):
        placed = pages.LAYOUT + pages.WEEKLY_LAYOUT + pages.OPEN_LAYOUT
        self.assertEqual(len(placed), len(set(placed)))
        self.assertEqual(set(placed) - set(self.win.specs), set())

    def test_unfolded_timer_item_keeps_every_control_apart(self):
        """定时页展开一项：窗口多窄控件都不出界、不叠在一起；下半截露在外面的自动滚上来，点的那一行不跳出窗口。"""
        for item in globalcfg.ITEMS:
            globalcfg.section(self.store, item)["on"] = True
        for wide in (820, 940, 1060):
            self.show_at(wide, 640)
            self.win.show_global()
            for item in globalcfg.ITEMS:
                with self.subTest(wide=wide, item=item):
                    self.win._fold_timer(item)
                    self.settle()
                    area, row = self.area(), self.win.timer_rows[item]
                    self.assertEqual(outside(area.widget(), self.CONTROLS), [])
                    boxes = [w.geometry() for w in row.inner.findChildren(widgets.SlotRow)]
                    self.assertEqual(len(boxes), len(self.store.accounts))
                    self.assertFalse(any(a.intersects(b) for i, a in enumerate(boxes) for b in boxes[i + 1:]))
                    top = row.mapTo(area.viewport(), QPoint()).y()
                    self.assertGreaterEqual(top, 0)
                    self.assertLessEqual(top + min(row.height(), area.viewport().height()), area.viewport().height())
            self.win._fold_timer(globalcfg.ITEMS[-1])


if __name__ == "__main__":
    unittest.main()
