"""周常页的宠物卡片：宠物捕捉、诸星封印、买葫芦、筛选；已弃用的刷益灵花不显示。"""
import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.support import close_window
from zmxy import cli

try:
    from PySide6.QtWidgets import QApplication, QLabel
    from PySide6.QtGui import QFontDatabase
except ImportError:
    QApplication = None
else:
    from zmxy import gui
    from zmxy.store import Store


@unittest.skipIf(QApplication is None, '未安装PySide6')
class PetCardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        cls.app = QApplication.instance() or QApplication([])
        # offscreen不自动加载系统中文字体；按实际中文尺寸校验选择方块。
        for path in ('C:/Windows/Fonts/msyh.ttc', 'C:/Windows/Fonts/msyhbd.ttc'):
            if Path(path).exists():
                QFontDatabase.addApplicationFont(path)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name)/'settings.json')
        self.store.accounts[:] = [{'username': 'u', 'name': '离线测试', 'saves': {
            '1': {'tasks': [], 'options': {'pet_cultivation': {'harvest_times': 3, 'levels': [61]}}},
            '2': {'tasks': [], 'options': {'pet_cultivation': {'harvest_times': 5}}}}}]
        with mock.patch.object(gui, 'Store', return_value=self.store):
            self.win = gui.App(background=True)
        self.win._timer.stop()
        self.addCleanup(lambda: self.app.setQuitOnLastWindowClosed(True))
        self.app.setQuitOnLastWindowClosed(False)
        self.addCleanup(close_window, self.win)
        self.win.current = 0
        self.win._set_slot(1)

    def test_emptied_number_box_gets_its_default(self):
        """数字框清空后离开就填回默认数并存下来（用户 2026-12-23）；0 = 不做，显示浅灰。"""
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QFocusEvent
        from zmxy.tasks import pet_catch, time_boat
        from zmxy.widgets import FAINT, TEXT

        def leave(field, reason=Qt.MouseFocusReason):
            field.set('')
            QApplication.sendEvent(field, QFocusEvent(QEvent.FocusOut, reason))
            return field.get()
        options = lambda: self.store.save_view(self.store.accounts[0], 1)['options']
        for tid, field in self.win.count_vars.items():
            with self.subTest(tid):
                spec = self.win.specs[tid]
                self.assertEqual(field.get(), str(spec.times_default))  # 没填过的先显示初始值
                self.assertEqual(leave(field), '0' if tid == 'world_boss' else str(spec.times_default))
        self.assertEqual(options()['star_seal']['times'], 1)
        oid, boat = next(iter(self.win.boat_vars.items()))
        self.assertEqual(leave(boat), '1')
        boat.set('0')
        self.assertEqual(options()[time_boat.ID]['counts'][str(oid)], 0)
        self.win._load_boat_counts(self.store.save_view(self.store.accounts[0], 1))
        self.assertEqual(boat.get(), '0')
        self.assertIn(FAINT, boat.styleSheet().split('border')[0])
        boat.set('2')
        self.assertIn(TEXT, boat.styleSheet().split('border')[0])
        self.assertEqual(self.win.pet_buy.get(), '0')
        self.assertEqual(leave(self.win.pet_buy), '0')
        self.assertEqual(options()[pet_catch.BUY_ID]['buy'], '0')
        self.assertEqual(leave(self.win.tidy_every), '0')
        self.assertEqual(leave(boat, Qt.PopupFocusReason), '')  # 右键菜单：还在这个框里操作，不抢着填

    def test_number_boxes_take_only_numbers(self):
        """主窗口的数字框打不进、粘不进别的字，超过上限马上变成上限，框里看到的就是存下的（用户 2026-12-23：次数能填 1abc）。"""
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from zmxy import timeplan
        from zmxy.tasks import pet_catch, time_boat
        from zmxy.widgets import ClockField, Field

        def enter(field, text):
            field.set('')
            QTest.keyClicks(field, text)
            return field.get()
        options = lambda: self.store.save_view(self.store.accounts[0], 1)['options']
        fields = [f for f in self.win.findChildren(Field) if not isinstance(f, ClockField)]
        self.assertGreater(len(fields), 40)
        for field in fields:
            with self.subTest(field.blank, width=field.width()):
                self.assertEqual(enter(field, 'a1b-c.'), '1')
                self.assertFalse(field.testAttribute(Qt.WA_InputMethodEnabled))  # 开着中文输入法也不会先冒出拼音
        for tid, field in self.win.count_vars.items():
            with self.subTest(tid):
                most = self.win.specs[tid].times_max
                self.assertEqual(enter(field, '99999999'), str(most))
                self.assertEqual(self.win._opts_cfg(tid)['options'][tid]['times'], most)
        oid, boat = next(iter(self.win.boat_vars.items()))
        self.assertEqual(enter(boat, '7x'), '7')
        self.assertEqual(options()[time_boat.ID]['counts'][str(oid)], 7)
        for oid, boat in self.win.boat_vars.items():  # 每个目标最多填到它每周能换的次数
            most = time_boat.offer(oid)['weekly']
            self.assertEqual(enter(boat, '999'), str(most))
            self.assertEqual(options()[time_boat.ID]['counts'][str(oid)], most)
        self.assertEqual(enter(self.win.pet_buy, '1abc'), '1')
        self.assertEqual(options()[pet_catch.BUY_ID]['buy'], '1')
        saved = []
        box = self.win._minutes('开场后', 5, 5, timeplan.MAX_DELAY, saved.append)
        minutes = box.findChild(Field)
        self.assertEqual(enter(minutes, '130'), str(timeplan.MAX_DELAY))
        self.assertEqual(saved[-1], str(timeplan.MAX_DELAY))

    def test_number_box_rules(self):
        """粘贴、全角数字、前面多余的 0、小数点、光标位置，以及设置里存着乱写的。"""
        from PySide6.QtTest import QTest
        from zmxy.widgets import Field

        def paste(field, text):
            field.set('')
            field.insert(text)  # 粘贴、拖进来都走这里
            return field.get()
        times = Field('1', most=50, blank='1')
        for text, want in ((' 12 \n', '12'), ('１２', '12'), ('007', '7'), ('1abc', ''), ('1.5', ''), ('-3', ''), ('٣', ''), ('999', '50'), ('0', '0')):
            with self.subTest(text):
                self.assertEqual(paste(times, text), want)
        times.set('0')
        QTest.keyClicks(times, '3')
        self.assertEqual(times.get(), '3')
        times.setCursorPosition(0)
        QTest.keyClicks(times, '2')
        self.assertEqual((times.get(), times.cursorPosition()), ('23', 1))
        times.set('1abc')
        self.assertEqual(times.get(), '1')
        QTest.keyClicks(times, 'x')
        self.assertEqual(times.get(), '1')
        self.assertEqual(Field('1abc', digits=4).get(), '')
        percent = Field('', most=90.0, point=True)
        for text, want in (('2.5', '2.5'), ('0.5', '0.5'), ('90.1', '90'), ('1.2.3', ''), ('1e3', '')):
            with self.subTest(text):
                self.assertEqual(paste(percent, text), want)
        self.assertEqual(paste(Field('', digits=12), '1234567890123'), '')  # UID 太长：不截断成别人的号
        self.assertEqual(paste(Field(''), '1abc'), '1abc')  # 文字框不管

    def test_retired_harvest_is_not_shown(self):
        """刷益灵花下架（用户 2026-12-23）：界面上没有，周常不做，存过的选项不动；命令行里注明已弃用。"""
        spec = self.win.specs['pet_cultivation']
        self.assertEqual((spec.title, spec.label), ('刷益灵花', '刷益灵花（已弃用）'))
        self.assertNotIn(spec.id, self.win.exec_btns)
        self.assertNotIn(spec.id, self.win.weekly_run_ids)
        self.assertFalse([w for w in self.win.findChildren(QLabel) if '益灵花' in w.text()])
        self.assertEqual(self.store.save_view(self.store.accounts[0], 1)['options'][spec.id]['harvest_times'], 3)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli._list()
        self.assertEqual([x.split()[0] for x in out.getvalue().splitlines() if '已弃用' in x], [spec.id])

    def test_star_seal_is_independent_row_inside_pet_card(self):
        from zmxy.tasks import pet_catch
        self.assertEqual(len(pet_catch.catalog()), 4)
        self.assertNotIn('star_seal', self.win.weekly_run_ids)
        field = self.win.count_vars['star_seal']
        self.assertIs(field.parentWidget(), self.win.pet_buy.parentWidget())
        self.win.pick_task('star_seal')
        with mock.patch.object(self.win, 'start') as start:
            self.win.btn_one.command()
        start.assert_called_once_with(only='star_seal')
        field.set('7')
        cfg = self.store.save_view(self.store.accounts[0], 1)
        self.assertEqual(cfg['options']['star_seal']['times'], 7)
        self.assertNotEqual(cfg.get('options', {}).get('pet_catch', {}).get('times'), 7)

    def test_star_seal_choices_are_single_select_and_fit_chips(self):
        from zmxy.dialogs import ChoiceDialog
        from zmxy.widgets import font, measure
        spec = self.win.specs['star_seal']
        dialog = ChoiceDialog(self.win, spec, self.store.accounts[0], 1)
        self.addCleanup(dialog.close)
        self.assertEqual(len(dialog.items), 4)
        self.assertEqual(dialog.ch.limit, 1)
        for mid in (10011, 10012, 10013, 10014):
            chip = dialog.chips[mid]
            text = dict(dialog.items)[mid]
            self.assertLessEqual(measure(font(10), text), chip.width() - 16)
        dialog.toggle(10011)
        dialog.toggle(10013)
        self.assertEqual(dialog.picked, {10013})

    def test_filter_is_one_line_until_unfolded(self):
        """筛选平时只有一句话，点开才看到开关和范围框；改了开关那句话跟着变。"""
        from zmxy.tasks import pet_catch
        self.store.save_cfg(self.store.accounts[0], 1).setdefault('options', {})[pet_catch.ID] = {'levels': [next(iter(pet_catch.FILTERABLE))]}
        self.win._load_pet_filter(self.store.save_view(self.store.accounts[0], 1))
        fold = self.win.pet_box
        self.assertEqual((fold.isHidden(), fold.inner.isHidden(), self.win.pet_filter_says.text()), (False, True, '不筛'))
        fold.head.on_click()
        self.assertFalse(fold.inner.isHidden())
        for n in pet_catch.STARS:
            self.win.pet_stars[n].set(True)
        self.win.pet_stop.set(True)
        self.win._toggle_pet_star()
        self.assertEqual(self.win.pet_filter_says.text(), '只收 1 星、2 星，捕到合格就停')
        fold.head.on_click()
        self.assertTrue(fold.inner.isHidden())

    def test_pet_card_inputs_share_size_and_action_columns_align(self):
        counts = [self.win.pet_buy, self.win.count_vars['star_seal'], self.win.count_vars['pet_catch']]
        fields = [*counts, *self.win.pet_fields.values()]
        self.assertEqual({(f.width(), f.height()) for f in counts}, {(44, 22)})  # 次数框和周常页别的次数框一样大
        self.assertEqual({(f.width(), f.height()) for f in self.win.pet_fields.values()}, {(50, 22)})
        self.win.resize(820, 780)
        self.win.show()
        self.win.page.set('weekly')
        self.win._show_page()
        self.win.pet_box.show()
        self.win.pet_box.fold.set(True)
        for star in self.win.pet_stars.values():
            star.set(True)
        self.win._toggle_pet_star()
        self.app.processEvents()
        card = self.win.pet_buy.parentWidget()
        from PySide6.QtCore import QPoint
        positions = [f.mapTo(card, QPoint()).x() for f in fields[:3]]
        self.assertEqual(len(set(positions)), 1)
        for f in fields:
            pos = f.mapTo(card, QPoint())
            self.assertGreaterEqual(pos.x(), 0)
            self.assertLessEqual(pos.x()+f.width(), card.width())
