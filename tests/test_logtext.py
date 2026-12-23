"""日志一条结果拆成“外面一句 + 点开的几段”：外面干净，里面一个字不丢。"""

import unittest

from zmxy import core, logtext
from zmxy.logtext import digest


class DigestTests(unittest.TestCase):
    def test_fights_and_gains_from_several_parts_add_up(self):
        d = digest("主线关卡", core.SUBMITTED, "打了 花果山×2；获得 灵魂×80000、强化石×2；打了 花果山×1、水帘洞×1；获得 灵魂×70000、灵玉×1、宠物蛋×1")
        self.assertEqual(d.brief, "打了 花果山×3、水帘洞×1")
        self.assertEqual(d.gains, "灵魂×15万、强化石×2、灵玉×1 等 4 样")
        self.assertEqual(d.parts, (("获得", "灵魂×150,000、强化石×2、灵玉×1、宠物蛋×1"),))

    def test_all_shown_outside_leaves_nothing_to_unfold(self):
        self.assertEqual(digest("福禄寿", core.SUBMITTED, "打了 福星×1；获得 灵魂×20000").parts, ())

    def test_technical_words_go_inside(self):
        d = digest("联盟仓库", core.BLOCKED, "兑换次数读不到，没有兑换（exchangeNum=None）；area.unionHandler.getInfo 失败")
        self.assertNotRegex(d.brief, r"exchangeNum|unionHandler")
        self.assertIn("兑换次数读不到，没有兑换", d.brief)
        raw = dict(d.parts)["原文"]
        self.assertIn("exchangeNum=None", raw)
        self.assertIn("area.unionHandler.getInfo", raw)

    def test_plain_brackets_stay_outside(self):
        self.assertEqual(digest("定时", core.PROGRESS, "00:20 再试（第 1 次）").brief, "00:20 再试（第 1 次）")

    def test_extra_notes_are_folded_but_a_lone_note_is_shown(self):
        d = digest("GM切磋", core.SUBMITTED, "打了 GM切磋×1；" + logtext.fold("第 1 场多等了 3 秒；第 2 场正常"))
        self.assertEqual((d.brief, d.parts), ("打了 GM切磋×1", (("说明", "第 1 场多等了 3 秒，第 2 场正常"),)))
        self.assertEqual(digest("x", core.SUBMITTED, logtext.fold("只有这一句")).brief, "只有这一句")

    def test_long_result_keeps_the_first_sentence_and_the_reason(self):
        d = digest("商店", core.BLOCKED, "买了 3 件；" + "；".join(f"货架第 {i} 格没有要的东西所以看过就算" for i in range(6)) + "；灵魂读不到，后面的没买")
        self.assertTrue(d.brief.startswith("买了 3 件"))
        self.assertTrue(d.brief.endswith("灵魂读不到，后面的没买"))
        inside = dict(d.parts)["结果"].split("\n")
        self.assertEqual(len(inside), 5)
        self.assertNotIn("买了 3 件", inside)  # 外面已经写了的，点开不再写一遍

    def test_long_lists_unfold_one_per_line(self):
        """一长串明细点开后一行一条，一样的合成一条；“名字×数量”的短清单还是一行。"""
        d = digest("限时抢购", core.SUBMITTED, "买了 4 种：" + "、".join(f"第{i}种商品×2（{i}0000 灵魂）" for i in range(1, 5)))
        self.assertEqual(d.brief, "买了 4 种")
        self.assertEqual(dict(d.parts)["结果"].split("\n"), ["买了 4 种：", *(f"· 第{i}种商品×2（{i}0000 灵魂）" for i in range(1, 5))])
        d = digest("试炼", core.SUBMITTED, "打完了；详情：每一场：" + "、".join(["赢了，用了十秒钟左右"] * 5 + ["输了，用了二十秒钟左右"]))
        self.assertEqual(dict(d.parts)["说明"].split("\n"), ["每一场：", "· 赢了，用了十秒钟左右 ×5", "· 输了，用了二十秒钟左右"])

    def test_folds_are_one_line_each(self):
        d = digest("x", core.SUBMITTED, "买了 1 件；" + logtext.folds(["甲不是灵魂标价", "", "乙卖完了"]))
        self.assertEqual(d.parts, (("说明", "甲不是灵魂标价\n乙卖完了"),))

    def test_what_the_steps_already_say_is_not_repeated(self):
        parts = (("结果", "每一场：\n· 第 1 场赢了\n· 第 2 场输了\n今天次数用完了"), ("获得", "灵魂×5"), ("说明", "第 2 场输了"))
        steps = [("22:00:01", "第 1 场赢了"), ("22:00:09", "第 2 场输了，剩 0 次")]
        self.assertEqual(logtext.fresh(parts, steps), [("结果", "今天次数用完了"), ("获得", "灵魂×5")])
        self.assertEqual(logtext.fresh(parts, []), list(parts))

    def test_task_name_and_skip_are_not_repeated(self):
        self.assertEqual(digest("签到", core.SUBMITTED, "签到：领了 1 天").brief, "领了 1 天")
        self.assertEqual(digest("采集", core.SKIPPED, "今天已经采集过，跳过").brief, "今天已经采集过")

    def test_raw_progress_is_not_shown_outside(self):
        self.assertEqual(digest("灵宠乱斗", core.PROGRESS, '{"roomId": 3, "hp": 12}').brief, "")

    def test_lost_connection_is_said_in_plain_words(self):
        d = digest("竞技场", core.PAUSED, "服务器踢出了当前会话：{'reason': 'kick'}")
        self.assertIn("被挤下线", d.brief)

    def test_nothing_is_lost(self):
        """每一小句都能在外面或点开的某一段里找到（数量相加的除外）。"""
        text = "领了 2 封邮件；仓库满了，剩 3 封没领（mailHandler.recv code=501）；详情：最早的一封还有 2 天过期；按“不拾取”留在地上 4 项"
        d = digest("邮件", core.BLOCKED, text)
        everything = d.line + "\n".join(body for _name, body in d.parts)
        for piece in ("领了 2 封邮件", "仓库满了，剩 3 封没领", "mailHandler.recv code=501", "最早的一封还有 2 天过期", "留在地上 4 项"):
            self.assertIn(piece, everything)

    def test_command_line_says_the_same_sentence(self):
        row = ("22:00:01", "账号1 · 存档 1", "福禄寿", core.SUBMITTED, "打了 福星×1；获得 灵魂×20000")
        self.assertEqual(logtext.say(row), "22:00:01  账号1 · 存档 1  福禄寿  已完成  打了 福星×1 · 灵魂×20,000")
        self.assertEqual(logtext.say(("22:00:02", "—", "系统", "info", "开始执行，共 3 项")), "22:00:02  开始执行，共 3 项")


if __name__ == "__main__":
    unittest.main()
