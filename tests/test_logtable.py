"""日志表的状态回写：离屏运行，不登录、不执行线上任务。"""

import os
import random
import unittest
from datetime import date
from unittest import mock

from zmxy import core, logtext
from tests.support import Fake, press, run

try:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ImportError:  # 命令行测试环境可以不安装界面依赖
    QApplication = LogTable = None
else:
    from zmxy.logtable import LogTable
    from zmxy.logview import LogView


@unittest.skipIf(LogTable is None, "未安装 PySide6，跳过日志界面测试")
class LogTableTests(unittest.TestCase):
    ACCOUNT = "账号1 · 存档 2"
    TASK = "福禄寿"

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.table = LogTable()
        self.addCleanup(self.table.close)

    def put(self, status, detail, account=None, task=None):
        self.table.put(account or self.ACCOUNT, task or self.TASK, status, detail)

    def execute_fulushou(self):
        with mock.patch("zmxy.quota.locked", return_value=None):
            result = run("fulushou", Fake(), {"vip": {"level": 0}, "dungeon": {}},
                         {"levels": [200101], "times": 1}, log=lambda text: self.put(core.PROGRESS, text))
        self.put(result.status, result.detail)
        return result

    def test_each_uid_row_reopens_its_own_sheet(self):
        """2026-12-23 用户要求：UID 资料窗口关掉后，从日志点对应那一行再打开。"""
        table, opened = self.table, []
        table.on_open = opened.append
        table.resize(900, 400)
        table.show()
        QApplication.processEvents()
        table.put("账号1", "UID资料查询", core.SUBMITTED, "UID 7 查询完成", paper="七")
        table.put("账号1", "UID资料查询", core.SUBMITTED, "UID 8 查询完成", paper="八")
        table.put("账号1", "签到", core.SUBMITTED, "完成")
        QApplication.processEvents()
        port, x = table.cv.viewport(), table._link_x() + 10
        for row in (1, 0, 2):
            QTest.mouseClick(port, Qt.LeftButton, pos=QPoint(x, table.rh * row + table.rh // 2))
        self.assertEqual(opened, ["八", "七"])
        self.assertEqual(table.sel, 2)  # 没有资料的行照旧是展开
        fresh = LogTable()
        self.addCleanup(fresh.close)
        fresh.adopt(table)
        self.assertEqual(fresh.papers, {0: "七", 1: "八"})
        table.clear()
        self.assertEqual(table.papers, {})

    def test_repeated_fulushou_results_finish_each_runs_row(self):
        first = self.execute_fulushou()
        first_log = list(self.table.trails[0])
        second = self.execute_fulushou()
        self.assertEqual((first.status, second.status), (core.SUBMITTED, core.SUBMITTED))
        self.assertEqual(first.detail, second.detail)
        self.assertEqual([row[3] for row in self.table.rows], [core.SUBMITTED, core.SUBMITTED])
        self.assertEqual(self.table.live, {})
        self.assertEqual(self.table.trails[0], first_log)
        for trail in self.table.trails:
            self.assertEqual([(status, text) for _, status, text in trail],
                             [(core.PROGRESS, "福星 0/1"), (core.PROGRESS, "福星 1/1"), (core.SUBMITTED, first.detail)])

    def test_previous_result_prefix_cannot_steal_current_final(self):
        self.put(core.SUBMITTED, "已结算 福星×1")
        self.put(core.PROGRESS, "福星 10/10")
        self.put(core.SUBMITTED, "已结算 福星×10")
        self.assertEqual([(row[3], row[4]) for row in self.table.rows],
                         [(core.SUBMITTED, "已结算 福星×1"), (core.SUBMITTED, "已结算 福星×10")])
        self.assertFalse(self.table.live)

    def test_repeated_failure_also_finishes_current_row(self):
        for _ in range(2):
            self.put(core.PROGRESS, "正在结算")
            self.put(core.BLOCKED, "结算未确认")
        self.assertEqual([row[3] for row in self.table.rows], [core.BLOCKED, core.BLOCKED])
        self.assertFalse(self.table.live)

    def test_finale_without_active_row_still_merges_and_keeps_only_new_trail_text(self):
        self.put(core.PROGRESS, "挑战 1/1")
        self.put(core.SUBMITTED, "已结算 1 次")
        self.put(core.SUBMITTED, "已结算 1 次；已领取奖励")
        self.assertEqual(len(self.table.rows), 1)
        self.assertEqual(self.table.rows[0][4], "已结算 1 次；已领取奖励")
        self.assertEqual(self.table.trails[0][-1][1:], (core.SUBMITTED, "已领取奖励"))
        self.assertFalse(self.table.live)

    def test_system_rows_only_show_under_their_own_accounts(self):
        t = self.table
        t.add(("22:00:00", "账号1", "系统", "info", "执行开始"), everywhere=True)  # 第一个开始
        t.add(("22:00:01", "账号9 · 存档 1", "主线关卡", "submitted", "完成"))
        t.add(("22:00:02", "账号9", "系统", "info", "执行开始"))  # 账号1还在跑时另开
        t.add(("22:00:03", "—", "系统", "error", "运行异常"))
        t.add(("22:00:04", "账号9", "系统", "info", "结束"))
        t.add(("22:00:05", "账号1", "停止", "info", "已中途停止，执行结束"))
        t.add(("22:00:06", "账号1", "系统", "info", "结束"), everywhere=True)  # 最后一个结束
        self.assertEqual(t.accounts, ["账号1", "账号9"])
        stamps = lambda: [t.rows[i][0][-2:] for i in t.view]
        t.set_filter("账号9")
        self.assertEqual(stamps(), ["01", "02", "03", "04"])
        t.set_filter("账号1")
        self.assertEqual(stamps(), ["00", "03", "05", "06"])
        t.set_filter(None)  # 全部账号：整体的开始、结束和中途停止显示，中间单个账号的开始、结束不显示
        self.assertEqual(stamps(), ["00", "01", "03", "05", "06"])

    def test_current_result_does_not_finish_another_accounts_row(self):
        other = "账号2 · 存档 2"
        self.execute_fulushou()
        self.put(core.PROGRESS, "福星 1/1", account=other)
        self.execute_fulushou()
        self.assertEqual([row[3] for row in self.table.rows], [core.SUBMITTED, core.PROGRESS, core.SUBMITTED])
        self.assertEqual(self.table.live, {(other, self.TASK): 1})

    def test_new_rows_follow_only_when_at_the_bottom(self):
        """停在最底部：新记录来了跟着滚，窗口变矮也还在底部。往上翻着看、选中一行在看：不拽回去；翻回底部、取消选中后接着跟。"""
        table, bar = self.table, self.table.cv.verticalScrollBar()
        add = lambda n=1: [table.add(("12:00:00", self.ACCOUNT, "任务", core.SUBMITTED, "已完成")) for _ in range(n)]
        table.resize(480, 300)
        table.show()
        add(40)
        self.app.processEvents()
        self.assertEqual(bar.value(), bar.maximum())
        table.resize(480, 200)
        self.app.processEvents()
        add()
        self.assertEqual(bar.value(), bar.maximum())
        bar.triggerAction(bar.SliderAction.SliderPageStepSub)  # 往上翻一页
        at = bar.value()
        add(3)
        self.assertEqual(bar.value(), at)
        bar.triggerAction(bar.SliderAction.SliderToMaximum)
        add()
        self.assertEqual(bar.value(), bar.maximum())
        table.select(38)
        self.app.processEvents()
        at = bar.value()
        add(3)
        self.assertEqual(bar.value(), at)
        table.select(None)
        self.assertEqual(bar.value(), bar.maximum())

    def test_repeated_pinned_task_finishes_and_leaves_bottom_group(self):
        for _ in range(2):
            self.put(core.PROGRESS, "竞技场 1/1", task="竞技场")
            self.put(core.SUBMITTED, "已完成 1 次", task="竞技场")
        self.assertEqual([row[3] for row in self.table.rows], [core.SUBMITTED, core.SUBMITTED])
        self.assertFalse(self.table.live)
        self.assertEqual(self.table.view, [0, 1])

    def sorted_afresh(self):
        """不看 _view，按规则把可见行整张重排一遍：没做完的固定行在最后（彼此按 PINNED 的顺序），其余按排序号。"""
        t = self.table
        pinned = {i: t.PINNED.index(task) for (_, task), i in t.live.items() if task in t.PINNED}
        return sorted((i for i in range(len(t.rows)) if t._shown(i)), key=lambda i: (i in pinned, pinned.get(i, 0), t.order[i]))

    def test_inserting_rows_keeps_the_same_order_as_sorting_afresh(self):
        accounts = ["账号1 · 存档 1", "账号1 · 存档 2", "账号2 · 存档 1", "账号3"]
        for seed in range(6):
            rnd = random.Random(seed)
            self.table.clear()
            self.table.set_filter(None)
            for step in range(300):
                kind = rnd.random()
                if kind < 0.03:
                    self.table.set_filter(rnd.choice([None, "账号1", "账号2", "账号3"]))
                elif kind < 0.15:
                    acc, task = rnd.choice([("账号1", "系统"), ("账号1、账号2", "系统"), ("—", "系统"), ("账号2", "停止"), ("", "数据更新")])
                    self.table.add(("12:00:00", acc, task, "info", "说明"), everywhere=rnd.random() < 0.3)
                else:  # 开始 / 进度 / 结束 / 收尾并入同一行都会碰到，固定任务占一半
                    self.put(rnd.choice([core.PROGRESS, core.PROGRESS, core.SUBMITTED, core.BLOCKED]), rnd.choice(["1/2", "完成", "完成；已领奖"]),
                             account=rnd.choice(accounts), task=rnd.choice([*self.table.PINNED, "福禄寿", "药园", "签到", "主线关卡"]))
                self.assertEqual(self.table._view, self.sorted_afresh(), f"seed {seed} 第 {step} 步")

    def test_new_rows_do_not_resort_while_a_pinned_task_runs(self):
        for task in self.table.PINNED:
            self.put(core.PROGRESS, "1/2", task=task)
        with mock.patch.object(self.table, "_rebuild_view") as rebuild:
            for n in range(20):
                self.put(core.SUBMITTED, "已完成", task=f"任务{n}")
        rebuild.assert_not_called()
        self.assertEqual(self.table.view, [*range(4, 24), 0, 1, 2, 3])

    def show(self, width=700, height=300):
        self.table.resize(width, height)
        self.table.show()
        self.app.processEvents()

    def outside(self, i=-1):
        """这一行外面写了什么：(状态字, 一句话, 收获)。"""
        i = i % len(self.table.rows)
        return (logtext.word(self.table.rows[i]), *self.table._message(i)[:2])

    def test_outside_is_one_sentence_and_the_rest_unfolds(self):
        self.show(1000)
        self.put(core.PROGRESS, "花果山 1/2")
        self.put(core.PROGRESS, "花果山 2/2")
        self.put(core.SUBMITTED, "打了 花果山×2；获得 灵魂×20000、强化石×3、经验×5000、宠物蛋×1；详情：第 2 场多用了 3 秒；（dungeonHandler.end code=500）")
        self.assertEqual(self.outside(), ("", "打了 花果山×2", "灵魂×20,000、经验×5,000、强化石×3 等 4 样"))
        self.table.select(0)
        self.app.processEvents()
        text = self.table.fold.toPlainText()
        self.assertTrue(self.table.fold.isVisible())
        for part in ("获得\t灵魂×20,000、经验×5,000、强化石×3、宠物蛋×1", "说明\t第 2 场多用了 3 秒", "dungeonHandler.end code=500", "花果山 1/2", "花果山 2/2"):
            self.assertIn(part, text)
        self.assertIn("花果山 1/2", self.table.full_text(0))
        self.table.select(None)
        self.assertFalse(self.table.fold.isVisible())
        self.assertEqual(self.table.tall, 0)

    def test_running_row_keeps_the_last_readable_progress_and_grows_while_open(self):
        self.show()
        self.put(core.PROGRESS, "第 3 局，领先")
        self.put(core.PROGRESS, '{"hp": 12, "roomId": 7}')
        self.assertEqual(self.outside(), ("进行中", "第 3 局，领先", ""))
        self.table.select(0)
        self.put(core.PROGRESS, "第 4 局，领先")
        self.assertEqual([line.split("\t")[-1] for line in self.table.fold.toPlainText().splitlines()], ["第 3 局，领先", '{"hp": 12, "roomId": 7}', "第 4 局，领先"])
        self.put(core.BLOCKED, "赢了 4 局；连接断开，剩下的没打")
        self.assertEqual(self.outside(), ("没做完", "赢了 4 局，连接断开，剩下的没打", ""))
        self.assertIn("过程\t", self.table.fold.toPlainText())

    def test_text_from_the_network_is_never_markup(self):
        self.show()
        self.put(core.BLOCKED, "对手 <b>某人</b> 打不过；详情：<img src=x> &amp; 原样")
        self.table.select(0)
        self.assertIn("<img src=x> &amp; 原样", self.table.fold.toPlainText())

    def test_unfolded_part_never_repeats_itself(self):
        """过程里写过的，“结果”不再写；过程开头的任务名去掉；过程就是外面那一句时没有可展开的。"""
        self.table.resize(900, 400)
        self.put(core.PROGRESS, "福禄寿：第 1 场赢了")
        self.put(core.PROGRESS, "第 2 场输了")
        self.put(core.SUBMITTED, "打了 福星×2；" + logtext.folds(["第 1 场赢了", "第 2 场输了", "少等了 3 秒"]))
        self.assertEqual(self.table._inside(0), ([("说明", "少等了 3 秒")], [(mock.ANY, "第 1 场赢了"), (mock.ANY, "第 2 场输了")]))
        self.assertEqual(self.table.full_text(0).count("第 1 场赢了"), 1)
        self.put(core.PROGRESS, "领了 1 份奖励", task="善法堂")
        self.put(core.SUBMITTED, "领了 1 份奖励", task="善法堂")
        self.assertEqual(self.table._inside(1), ([], []))

    def test_nothing_more_to_show_only_highlights(self):
        self.show()
        self.put(core.SUBMITTED, "领了 2 封邮件")
        self.table.select(0)
        self.assertEqual((self.table.sel, self.table.tall), (0, 0))
        self.table.resize(260, 300)  # 窗口窄了，外面放不下：展开里给全文
        self.app.processEvents()
        self.assertIn("领了 2 封邮件", self.table.fold.toPlainText())

    def test_opened_row_stays_visible_and_clicks_find_the_right_rows(self):
        self.show()
        for i in range(12):
            self.put(core.SUBMITTED, f"做完；详情：{'很长的说明 ' * 40}", task=f"任务{i}")
        self.table.select(11)
        self.app.processEvents()
        t, bar = self.table, self.table.cv.verticalScrollBar()
        top = t._top(11)
        self.assertGreater(t.tall, 0)
        self.assertGreaterEqual(top, bar.value())
        self.assertLessEqual(top + t.rh + t.tall, bar.value() + t.cv.viewport().height())
        t.select(2)
        bar.setValue(0)
        self.assertEqual(t._at(2 * t.rh + 5), (2, False))
        self.assertEqual(t._at(3 * t.rh + 5), (2, True))  # 点在展开的内容里：不收起
        self.assertEqual(t._at(3 * t.rh + t.tall + 5), (3, False))

    def test_quick_second_click_closes_but_a_shaky_one_does_not(self):
        """点开看一眼马上再点就收起；手抖成两下（不到 0.2 秒）只算一下。"""
        self.show()
        self.put(core.SUBMITTED, "做完；详情：多等了 3 秒")
        port, y = self.table.cv.viewport(), self.table.rh / 2
        press(port, 300, y, 1000)
        press(port, 300, y, 1120, double=True)
        self.assertEqual(self.table.sel, 0)
        press(port, 300, y, 1300, double=True)
        self.assertIsNone(self.table.sel)
        self.put(core.SUBMITTED, "做完；详情：多等了 5 秒", task="签到")
        press(port, 300, y, 2000)
        press(port, 300, y + self.table._top(1), 2100)  # 马上点了另一条：不是手抖
        self.assertEqual(self.table.sel, 1)

    def test_only_problems(self):
        self.put(core.SUBMITTED, "做完了", task="甲")
        self.put(core.BLOCKED, "背包满了", task="乙")
        self.put(core.PROGRESS, "1/2", task="丙")
        self.table.set_filter(None, bad=True)
        self.assertEqual([self.table.rows[i][2] for i in self.table.view], ["乙"])
        self.put(core.ERROR, "断线", task="丙")
        self.assertEqual([self.table.rows[i][2] for i in self.table.view], ["乙", "丙"])
        self.table.set_filter(None, bad=False)
        self.assertEqual(len(self.table.view), 3)

    def test_similar_opening_is_a_new_run_not_an_addition(self):
        self.put(core.SUBMITTED, "打了 福星×1")
        self.put(core.SUBMITTED, "打了 福星×10")
        self.assertEqual(len(self.table.rows), 2)

    def test_saved_rows_come_back_by_day(self):
        view = LogView(lambda: ["账号2", "账号1"], (), "没有", live=False)
        self.addCleanup(view.close)
        row = lambda acc, task, status=core.SUBMITTED: ("12:00:00", acc, task, status, "好了")
        found = [("2026-12-22", row("账号1", "签到")), ("2026-12-22", row("账号1", "系统", "info")), ("2026-12-23", row("账号2 · 存档 1", "签到", core.BLOCKED))]
        view.load(found, today=date(2026, 12, 23))
        shown = lambda: [view.table.rows[i][2] or view.table.rows[i][4] for i in view.table.view]
        self.assertEqual(shown(), ["12月22日 昨天", "签到", "系统", "12月23日 今天", "签到"])
        self.assertEqual(view.who.names, ["全部账号", "账号2", "账号1"])
        view.who.set("账号2")
        view._filter()
        view.load(found, today=date(2026, 12, 23))  # 刷新后还是只看它
        self.assertEqual(shown(), ["12月23日 今天", "签到"])


if __name__ == "__main__":
    unittest.main()
