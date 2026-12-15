"""遗迹寻宝：领寻宝任务、按解锁顺序走寻宝图、战斗点建副本后按胜利结束、通关后继续寻宝。全部离线。

测试用的数据表快照（9 月版）里还没有遗迹寻宝的表，这里照 2026-11-30 版真表抄一份配置换进去。
"""

import unittest
from contextlib import ExitStack
from unittest import mock

from zmxy.core import Session, TaskContext, load_tasks
from zmxy.tasks import relic_treasure as rt
from tests.support import Fake, run, ts

NOW = ts(2026, 12, 4)  # 活动 2087：11/25～12/20
PAGE = 101048055  # 藏宝图残页
FOREST, FUXING = 860048, 860045  # 本期寻宝任务（各给 3 个残页）
POINTS = (  # 真表 RelicTreasure（2026-11-30 版）：(id, prevId, nextId, count, eventId, receiveNum, name)
    (101, 0, "102", 8, "5;6;7;8;9", -1, "主路1"),
    (102, 101, "103;221", 8, "5;6;7;8;9", -1, "主路2"),
    (103, 102, "104", 8, "5;6;7;8;9", -1, "主路3"),
    (104, 103, "105;241", 8, "5;6;7;8;9", -1, "主路4"),
    (105, 104, "106", 8, "5;6;7;8;9", -1, "主路5"),
    (106, 105, "107", 8, "5;6;7;8;9", -1, "主路6"),
    (107, 106, "108;271", 8, "5;6;7;8;9", -1, "主路7"),
    (108, 107, "109", 8, "5;6;7;8;9", -1, "主路8"),
    (109, 108, "110", 8, "5;6;7;8;9", -1, "主路9"),
    (110, 109, "111", 8, "5;6;7;8;9", -1, "主路10"),
    (111, 110, "112", 8, "5;6;7;8;9", -1, "主路11"),
    (112, 111, "-1", 24, "4", 1, "主路噩梦"),
    (241, 104, "242", 8, "5;6;7;8;9", -1, "支路4"),
    (242, 241, "-1", 16, "2", 1, "支路4精英"),
    (271, 107, "272", 8, "5;6;7;8;9", -1, "支路31"),
    (272, 271, "-1", 16, "3", 1, "支路32精英"),
    (221, 102, "222", 8, "5;6;7;8;9", -1, "支路2"),
    (222, 221, "-1", 16, "1", 1, "支路2精英"),
)
TABLES = {
    "RelicTreasure": [{"id": i, "prevId": pv, "nextId": nx, "count": c, "eventId": ev, "receiveNum": rn, "name": nm,
                       "type": "item", "subType": PAGE} for i, pv, nx, c, ev, rn, nm in POINTS],
    "RelicTask": [{"id": FOREST, "activityId": 2087, "describe": "通关神兽森林1次"},
                  {"id": FUXING, "activityId": 2087, "describe": "挑战福星1次"},
                  {"id": 860001, "activityId": 2033, "describe": "往期任务"}],
    "Activity": [{"id": 2087, "posName": "0;0;relicTreasure"}, {"id": 2033, "posName": "0;0;relicTreasure"}],
}
EVENTS = {1: {"dungeonId": 1700101, "name": "解密北斗七星"}, 3: {"dungeonId": 1700102, "name": "真真假假"},
          4: {"dungeonId": 1700103, "name": "挑战牛金牛（锁属性）"}}


def tables():
    """把遗迹寻宝的几张表换成上面这份；档期：2087 = 11/25～12/20。"""
    real_rows, real_row = rt.state.table_rows, rt.state.row

    def rows(name):
        return TABLES[name] if name in TABLES else real_rows(name)

    def row(name, ident):
        return EVENTS.get(int(ident)) if name == "RelicEvent" else real_row(name, ident)

    def is_open(aid, now):
        return int(aid) == 2087 and ts(2026, 11, 26) <= (now or 0) <= ts(2026, 12, 20)

    stack = ExitStack()
    for name, fake in (("table_rows", rows), ("row", row), ("activity_open", is_open)):
        stack.enter_context(mock.patch.object(rt.state, name, side_effect=fake))
    return stack


class World:
    """假服务器：残页数、各点进度、任务状态。"""

    def __init__(self, pages=0, progress=None, quests=None, refuse=None, real=False):
        self.pages, self.progress, self.quests, self.refuse = pages, dict(progress or {}), dict(quests or {}), refuse
        self.current = None
        self.conn = Fake(self.handle)
        self.waits = []
        self.real = real  # 回复照真实格式（consume / give / quest / relicTreasure），任务可以不读状态
        self.reads = 0

    def relic(self):
        return {"curId": self.current or 0, "progress": {str(k): dict(v) for k, v in self.progress.items()}}

    def info(self):
        if self.real:
            items = {str(PAGE): {"id": str(PAGE), "count": self.pages}} if self.pages else {}
            return {"bag": {"item": items}, "quest": {str(q): {"id": q, "status": s} for q, s in self.quests.items()},
                    "relicTreasure": self.relic()}
        return {"bag": {"item": [{"id": PAGE, "count": self.pages}] if self.pages else []},
                "quest": [{"id": q, "status": s} for q, s in self.quests.items()],
                "relicTreasure": self.relic()}

    def handle(self, route, body):
        if route == rt.R_BEGIN:
            if self.refuse == body["id"]:
                return "条件不足"
            cost = int(rt.points()[body["id"]]["count"])
            self.pages -= cost
            self.current = body["id"]
            return {"eventId": 6, **({"consume": [{"type": "item", "subType": PAGE, "count": cost}]} if self.real else {})}
        if route == rt.R_END:
            old = self.progress.get(self.current, {})
            self.progress[self.current] = {"win": body["win"], "rewardCnt": old.get("rewardCnt", 0) + 1}
            if self.real:
                return {"eventId": 6, "give": [{"type": "item", "subType": "101003001", "count": 1}], "relicTreasure": self.relic()}
            return {"give": [{"id": 101003001, "count": 1}]}
        if route.endswith("commitQuest"):
            self.quests[body["qId"]] = 3
            self.pages += 3
            if self.real:
                return {"give": [{"type": "item", "subType": str(PAGE), "count": 3, "index": 0, "isConsume": 0}],
                        "quest": {"id": body["qId"], "taskClass": 86, "status": 3, "progress": {"1": 1}}, "newQuest": []}
        return None

    def read(self, session):
        self.reads += 1
        session.info = self.info()
        return session.info

    def go(self, stop=None, sleep=None):
        sleeper = sleep or (lambda ctx, seconds, background=True: self.waits.append(seconds) or True)
        with mock.patch.object(Session, "refresh", lambda s: self.read(s)):
            with mock.patch.object(TaskContext, "sleep", sleeper):
                return run(rt.ID, self.conn, self.info(), {}, now=NOW, stop=stop)


class RelicTreasureTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(tables())

    def test_registered_with_row_modes_and_window(self):
        spec = load_tasks()[rt.ID]
        self.assertEqual((spec.group, spec.modes, spec.keys), ("活动", (), frozenset()))  # 没有选项：一律用完残页
        self.assertTrue(spec.last)
        self.assertEqual(rt.activity_id(NOW), 2087)
        self.assertIsNone(rt.activity_id(ts(2026, 12, 25)))
        self.assertEqual(rt.item_id(), PAGE)

    def test_unlock_rules_follow_client(self):
        rows = rt.points()
        self.assertEqual(rt.unlocked(rows, {}), {101})
        self.assertEqual(rt.unlocked(rows, {101: {}, 102: {}}), {101, 102, 103, 221})
        # 用户 12-15 定：先沿主路走到牛金牛，再按 id 走支路打精英
        self.assertEqual(rt.boss_path(rows), set(range(101, 113)))
        self.assertEqual(rt.next_point(rows, {101: {}, 102: {}}), 103)
        walked, beaten = {}, []
        for _ in rows:
            ident = rt.next_point(rows, walked)
            beaten.append(ident)
            walked[ident] = {"win": 1, "rewardCnt": 1}
        self.assertEqual(beaten, [*range(101, 113), 221, 222, 241, 242, 271, 272])
        done = {i: {"win": 1, "rewardCnt": 1} for i in rows}
        self.assertIsNone(rt.next_point(rows, done))
        self.assertTrue(rt.all_cleared(rows, done))
        self.assertFalse(rt.all_cleared(rows, {**done, 222: {"win": 0, "rewardCnt": 0}}))  # 精英输了不算通关

    def test_claims_tasks_then_walks_points_until_pages_run_out(self):
        w = World(pages=21, quests={FOREST: 2, FUXING: 1})
        r = w.go()
        self.assertEqual(w.conn.bodies("commitQuest"), [{"qId": FOREST}])
        self.assertEqual([b["id"] for b in w.conn.bodies("beginRelicTreasure")], [101, 102, 103])  # 21 + 3 = 24 → 三个 8
        self.assertEqual(w.conn.bodies("endRelicTreasure"), [{"win": 1}] * 3)
        self.assertNotIn("createSinglePlayerCopy", w.conn.routes())
        self.assertEqual(w.pages, 0)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertIn("主路1、主路2、主路3", r.detail)

    def test_real_replies_walk_points_with_one_read(self):
        w = World(pages=21, quests={FOREST: 2, FUXING: 1}, real=True)
        r = w.go()
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual([b["id"] for b in w.conn.bodies("beginRelicTreasure")], [101, 102, 103])
        self.assertEqual(w.conn.bodies("commitQuest"), [{"qId": FOREST}])  # 收尾那次领取看本地状态，不重领
        self.assertEqual(w.pages, 0)
        # 开头读一次；残页用完时本地记的不够，再读一次确认（奖励可能走推送没记上）
        self.assertEqual(w.reads, 2)

    def test_reply_without_page_cost_falls_back_to_reading(self):
        w = World(pages=24, real=True)
        real = w.handle

        def handle(route, body):
            reply = real(route, body)
            if route == rt.R_BEGIN:
                reply.pop("consume")  # 回复里没扣残页：本地对不上，下一步读状态
            return reply
        w.conn.handler = handle
        r = w.go()
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual([b["id"] for b in w.conn.bodies("beginRelicTreasure")], [101, 102, 103])
        self.assertEqual(w.reads, 4)  # 开头一次 + 每走一个点一次

    def test_unknown_reward_type_falls_back_to_reading(self):
        w = World(pages=8, real=True)
        real = w.handle

        def handle(route, body):
            reply = real(route, body)
            if route == rt.R_END:
                reply["give"] = [{"type": "equip", "subType": 1, "count": 1}]
            return reply
        w.conn.handler = handle
        r = w.go()
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(w.reads, 2)

    def test_fight_point_creates_copy_waits_then_wins(self):
        rows = rt.points()
        progress = {i: {"win": 1, "rewardCnt": 1} for i in rows if i not in (222, 242, 272)}
        w = World(pages=16, progress=progress)
        r = w.go()
        self.assertEqual(w.conn.routes(), ["beginRelicTreasure", "createSinglePlayerCopy", "endRelicTreasure"])
        self.assertEqual(w.conn.bodies("createSinglePlayerCopy")[0]["mid"], 1700101)  # 支路2精英：解密北斗七星
        self.assertEqual(w.conn.bodies("createSinglePlayerCopy")[0]["costGem"], 0)
        self.assertEqual(w.waits, [])  # 不等：建完副本直接交
        self.assertEqual(r.status, "submitted", r.detail)

    def test_boss_first_and_pages_kept_for_it(self):
        """主路走完先打牛金牛（24 个残页）；残页不够就停，不拿去打支路精英（16 个）。"""
        progress = {i: {} for i in range(101, 112)}
        short = World(pages=16, progress=progress)
        r = short.go()
        self.assertEqual(short.conn.bodies("beginRelicTreasure"), [])
        self.assertEqual(short.pages, 16)
        self.assertEqual(r.status, "skipped", r.detail)
        w = World(pages=24, progress=progress)
        w.go()
        self.assertEqual(w.conn.bodies("beginRelicTreasure"), [{"id": 112}])
        self.assertEqual(w.conn.bodies("createSinglePlayerCopy")[0]["mid"], 1700103)  # 挑战牛金牛

    def test_guess_point_waits_and_answers_without_copy(self):
        rows = rt.points()
        progress = {i: {"win": 1, "rewardCnt": 1} for i in rows if i not in (242, 272)}
        w = World(pages=16, progress=progress)
        w.go()
        self.assertEqual(w.conn.routes(), ["beginRelicTreasure", "endRelicTreasure"])
        self.assertEqual(w.conn.bodies("beginRelicTreasure"), [{"id": 242}])
        self.assertEqual(w.waits, [])

    def test_after_all_cleared_spends_remaining_pages(self):
        done = {i: {"win": 1, "rewardCnt": 1} for i in rt.points()}
        w = World(pages=20, progress=done)
        r = w.go()
        self.assertEqual(len(w.conn.bodies("beginRelicTreasure")), 2)
        self.assertEqual(w.pages, 4)
        self.assertIn("通关后继续寻宝 ×2", r.detail)

    def test_busy_refusal_is_retried_after_a_short_wait(self):
        w = World(pages=8)
        real, calls = w.handle, []

        def handle(route, body):
            if route == rt.R_BEGIN and not calls:
                calls.append(1)
                return "请勿频繁请求"
            return real(route, body)
        w.conn.handler = handle
        r = w.go()
        self.assertEqual([b["id"] for b in w.conn.bodies("beginRelicTreasure")], [101, 101])
        self.assertEqual(w.waits, [rt.BUSY_WAIT])
        self.assertEqual(r.status, "submitted", r.detail)

    def test_refused_begin_blocks(self):
        w = World(pages=8, refuse=101)
        r = w.go()
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertIn("主路1", r.detail)

    def test_missing_progress_does_not_hunt(self):
        w = World(pages=8)
        w.info = lambda: {"bag": {"item": [{"id": PAGE, "count": 8}]}, "quest": []}
        r = w.go()
        self.assertEqual(w.conn.bodies("beginRelicTreasure"), [])
        self.assertEqual(r.status, "blocked", r.detail)


if __name__ == "__main__":
    unittest.main()
