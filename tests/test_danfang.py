"""上古丹方：按表里的配方炼没炼成过的丹方，材料不够开一个灵药材料包，炼完一级升丹炉，领丹方奖励。全部离线。

用到的表自己带着（活动不开时表里可能没有），照 2026-12-14 版真表（cg1_20261214_1）抄。
"""

import unittest
from contextlib import ExitStack
from unittest import mock

from zmxy.core import Session, load_tasks
from zmxy.tasks.events import danfang as df
from tests.support import Fake, run, ts

NOW = ts(2026, 12, 15)
FIRE, CHIGUO, LONGXUE, QINGTENG = 101048101, 101048102, 101048103, 101048104
PROPS = (FIRE, CHIGUO, LONGXUE, QINGTENG)
HELPER = {"id": 1, "activityId": 2092, "propId": "101048101,101048102,101048103,101048104", "failProp": "101048105",
          "stoveLevel": "1;2;3;4", "danFangNum": "5;6;3;1", "inputPropMaxNum": "10;12;14;16",
          "mustTicket": "40;80;300;1000", "openTicket": "-1;300;300;300", "isOpenCD": 0}
STOVES = (  # (id, 名字, 丹炉等级, 成品, 各地心火的配方)
    (9001001, "明目丹方", 1, 101048106, "2,1,4,2;4,1,2,3;3,1,1,4;1,4,3,1;4,1,2,2;1,2,1,5"),
    (9001002, "镇毒丹方", 1, 101048107, "1,3,1,5;1,3,2,3;1,1,3,4;3,2,1,4;1,2,3,4;1,2,2,5"),
    (9001003, "回元丹方", 1, 101048108, "2,2,1,4;2,1,1,5;2,1,3,3;2,1,3,4;3,3,1,2;1,3,1,4"),
    (9001004, "增气丹方", 1, 101048109, "1,2,2,4;1,1,4,4;4,1,1,3;2,4,1,3;2,1,2,5;3,1,3,3"),
    (9001005, "安神丹方", 1, 101048110, "1,1,5,3;2,3,1,3;2,1,5,2;3,2,2,3;2,2,1,5;2,3,2,2"),
    (9001006, "培元丹方", 2, 101048111, "2,3,4,2;2,1,4,4;1,5,1,5;3,1,3,4;2,2,1,7;4,4,1,3"),
)
TABLES = {
    "Stove": [{"id": i, "name": n, "stoveLevel": lv, "successProp": sp, "propNum": pn, "fireLevel": "0;1;2;3;4;5"}
              for i, n, lv, sp, pn in STOVES],
    "StoveTask": [{"id": 901241 + k, "activityId": 2092, "name": n, "targetId": i, "label": 90}
                  for k, (i, n, *_r) in enumerate(STOVES)],
}
NAMES = {FIRE: "火焰花", CHIGUO: "回灵赤果", LONGXUE: "龙血芝", QINGTENG: "玄天青藤"}
DREG = 101048105  # 药渣：也是上古丹方来的、能卖，但不是丹
PILLS = {sp: n[:-1] for _i, n, _lv, sp, _pn in STOVES}  # 明目丹方 → 明目丹
SOURCE = "来源：上古丹方活动\n用途：出售换灵魂"
TASK_OF = {i: 901241 + k for k, (i, *_r) in enumerate(STOVES)}


def tables(open_=True):
    real_rows, real_row = df.state.table_rows, df.state.row

    def rows(name):
        return TABLES[name] if name in TABLES else real_rows(name)

    def row(name, ident):
        if name == "StoveHelper":
            return HELPER
        if name == "Prop" and int(ident) in NAMES:
            return {"id": int(ident), "name": NAMES[int(ident)]}
        if name == "Prop" and int(ident) in PILLS:
            return {"id": int(ident), "name": PILLS[int(ident)], "isSell": 1, "describe": SOURCE}
        if name == "Prop" and int(ident) == DREG:
            return {"id": DREG, "name": "药渣", "isSell": 1, "describe": SOURCE}
        return real_row(name, ident)

    stack = ExitStack()
    for name, fake in (("table_rows", rows), ("row", row), ("activity_open", lambda aid, now: open_ and int(aid) == 2092)):
        stack.enter_context(mock.patch.object(df.state, name, side_effect=fake))
    return stack


def recipe(ident, fire):
    pn = next(r["propNum"] for r in TABLES["Stove"] if r["id"] == ident)
    return [int(x) for x in pn.split(";")[fire].split(",")]


class World:
    """假服务器：丹炉（地心火、等级、已炼成）、背包、任务状态。"""

    def __init__(self, items=None, made=(), level=1, fire=0, bags=0, quests=None, until=0, fires=None):
        self.items = {pid: 0 for pid in PROPS} | dict(items or {})
        self.items[df.BAG] = bags
        self.made, self.level, self.fire, self.until = set(made), level, fire, until
        self.fires = list(fires or [])  # 每次 getStove 换成的地心火（模拟 2 小时一变）
        self.quests = dict(quests if quests is not None else {q: 1 for q in TASK_OF.values()})
        self.conn = Fake(self.handle)

    def stove(self):
        return {"fire": self.fire, "level": self.level, "openStove": {str(i): 1 for i in self.made},
                "openTime": self.until, "id": 2092}

    def info(self):
        return {"bag": {"item": {str(k): {"id": k, "count": v} for k, v in self.items.items() if v}},
                "quest": {str(q): {"id": q, "status": s} for q, s in self.quests.items()}, "stove": self.stove()}

    def handle(self, route, body):
        if route == df.R_INFO:
            if self.fires:
                self.fire = self.fires.pop(0)
            return {"stove": self.stove()}
        if route == df.R_MAKE:
            items = body["items"]
            for pid, n in zip(PROPS, items):
                assert self.items[pid] >= n, "材料不够还发了炼制"
                self.items[pid] -= n
            consume = [{"type": "item", "subType": pid, "count": n} for pid, n in zip(PROPS, items) if n]
            hit = next((i for i, _n, lv, _sp, _pn in STOVES if lv <= self.level and recipe(i, self.fire) == items), None)
            if hit is None:
                return {"success": False, "stove": self.stove(), "consume": consume,
                        "give": [{"type": "item", "subType": 101048105, "count": 1}]}
            self.made.add(hit)
            self.items[next(sp for i, _n, _lv, sp, _pn in STOVES if i == hit)] = self.items.get(
                next(sp for i, _n, _lv, sp, _pn in STOVES if i == hit), 0) + 1
            if self.quests.get(TASK_OF[hit]) == 1:
                self.quests[TASK_OF[hit]] = 2
            prop = next(sp for i, _n, _lv, sp, _pn in STOVES if i == hit)
            return {"success": True, "stove": self.stove(), "consume": consume,
                    "give": [{"type": "item", "subType": prop, "count": 1}]}
        if route.endswith("useItem"):
            self.items[df.BAG] -= 1
            for pid in PROPS:
                self.items[pid] += 30
            return {"consume": [{"type": "item", "subType": df.BAG, "count": 1}],
                    "give": [{"type": "item", "subType": pid, "count": 30} for pid in PROPS]}
        if route == df.R_UPGRADE:
            self.until = NOW + 3600
            return {"stove": self.stove()}
        if route.endswith("sellObject"):
            pid = int(body["id"])
            assert self.items.get(pid, 0) >= body["count"], "卖的比背包里多"
            self.items[pid] -= body["count"]
            return {"id": body["id"], "count": body["count"], "type": "item",
                    "give": [{"type": "coin", "subType": "spirit", "count": 600 * body["count"]}]}
        if route.endswith("commitQuest"):
            self.quests[body["qId"]] = 3
            return {"quest": {"id": body["qId"], "status": 3}, "give": []}
        return None

    def go(self, stop=None):
        self.reads = 0

        def read(session):
            self.reads += 1
            session.info = self.info()
            return session.info

        with mock.patch.object(Session, "refresh", read):
            return run(df.ID, self.conn, self.info(), {}, now=NOW, stop=stop)


ENOUGH = {pid: 50 for pid in PROPS}


class DanFangTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(tables())

    def test_registered_on_activity_page_without_ticket_routes(self):
        spec = load_tasks()[df.ID]
        self.assertEqual((spec.title, spec.group), ("上古丹方", "活动"))
        self.assertTrue(spec.last and spec.recheck)
        self.assertEqual(spec.spends, frozenset())
        self.assertFalse(any("ticket" in r.lower() or "CancelCD" in r for r in spec.writes | spec.reads))
        self.assertTrue(df.is_open(NOW))

    def test_makes_each_unmade_recipe_with_table_amounts_then_claims(self):
        w = World(ENOUGH, fire=2)
        result = w.go()
        self.assertEqual(result.status, "submitted", result.detail)
        self.assertEqual(w.conn.bodies("stoveRefine"), [{"items": recipe(i, 2)} for i in (9001001, 9001002, 9001003, 9001004, 9001005)])
        self.assertEqual(w.made, {9001001, 9001002, 9001003, 9001004, 9001005})  # 2 级的培元丹方没炼
        self.assertEqual(sorted(q for q, s in w.quests.items() if s == 3), [TASK_OF[i] for i in sorted(w.made)])
        self.assertIn("炼成 明目丹方", result.detail)
        self.assertEqual(w.conn.bodies("stoveUpgrade"), [{}])  # 1 级 5 个都炼成：升丹炉
        self.assertIn("已升级", result.detail)

    def test_sells_only_pills_after_brewing(self):
        pills = {101048106: 3, 101048111: 2}
        w = World(ENOUGH | pills | {DREG: 4, 101048121: 5}, made=(9001001, 9001002, 9001003, 9001004), fire=0)
        result = w.go()
        self.assertEqual(result.status, "submitted", result.detail)
        routes = w.conn.routes()
        self.assertLess(max(i for i, r in enumerate(routes) if r in ("stoveRefine", "commitQuest", "stoveUpgrade")),
                        min(i for i, r in enumerate(routes) if r == "sellObject"))  # 炼完、领完奖励才卖
        sold = {int(b["id"]): b["count"] for b in w.conn.bodies("sellObject")}
        self.assertEqual(sold, {101048106: 3, 101048111: 2, 101048110: 1})  # 本次炼成的安神丹也卖
        self.assertTrue(all(b["type"] == "item" for b in w.conn.bodies("sellObject")))
        self.assertEqual((w.items[DREG], w.items[101048121]), (4, 5))  # 药渣、别的活动道具不动
        self.assertIn("卖了", result.detail)

    def test_sells_even_when_nothing_to_brew(self):
        w = World({101048111: 1}, made=tuple(i for i, *_r in STOVES), level=4)
        result = w.go()
        self.assertEqual(w.conn.bodies("stoveRefine"), [])
        self.assertEqual([(b["id"], b["count"], b["type"]) for b in w.conn.bodies("sellObject")], [("101048111", 1, "item")])
        self.assertEqual(result.status, "submitted", result.detail)

    def test_never_sells_when_products_unrecognized(self):
        w = World(ENOUGH | {101048106: 2}, made=(9001001, 9001002, 9001003, 9001004, 9001005))
        real_row = df.state.row.side_effect
        df.state.row.side_effect = lambda n, i: {"name": "明目丹"} if n == "Prop" and int(i) in PILLS else real_row(n, i)
        result = w.go()
        self.assertEqual(w.conn.bodies("sellObject"), [])
        self.assertEqual(result.status, "blocked", result.detail)

    def test_skips_already_made_recipes(self):
        w = World(ENOUGH, made=(9001001, 9001002, 9001003, 9001004), fire=0)
        w.go()
        self.assertEqual(w.conn.bodies("stoveRefine"), [{"items": recipe(9001005, 0)}])

    def test_does_not_relogin_when_there_is_nothing_to_brew(self):
        """能炼的都炼成了、或丹炉在升级：不重登，没领的奖励照领、剩的丹照卖；有要炼的才重读背包。"""
        every = tuple(r["id"] for r in TABLES["Stove"])
        for extra, reads in (({"made": every, "level": max(lv for _i, _n, lv, _sp, _pn in STOVES)}, 0), ({"until": NOW + 600}, 0), ({}, 1)):
            with self.subTest(extra=extra):
                w = World({101048106: 1}, quests={q: 2 for q in TASK_OF.values()}, **extra)
                result = w.go()
                self.assertEqual(w.reads, reads, result.detail)
                self.assertEqual(len(w.conn.bodies("commitQuest")), len(TASK_OF))
                self.assertEqual([b["id"] for b in w.conn.bodies("sellObject")], ["101048106"])

    def test_rereads_fire_before_each_refine(self):
        w = World(ENOUGH, made=(9001001, 9001002, 9001003), fires=[0, 1, 4, 4])  # 第一次只是看有没有要炼的
        w.go()
        self.assertEqual(w.conn.bodies("stoveRefine"), [{"items": recipe(9001004, 1)}, {"items": recipe(9001005, 4)}])

    def test_short_materials_opens_one_bag(self):
        w = World({FIRE: 1}, made=(9001001, 9001002, 9001003, 9001004), bags=2)
        result = w.go()
        self.assertEqual(result.status, "submitted", result.detail)
        self.assertEqual(w.conn.routes().count("useItem"), 1)
        self.assertEqual([(b["id"], b["count"]) for b in w.conn.bodies("useItem")], [(str(df.BAG), 1)])
        self.assertEqual(w.items[df.BAG], 1)
        self.assertIn("打开灵药材料包 ×1", result.detail)

    def test_no_material_no_bag_stops_without_refine(self):
        w = World({FIRE: 10})
        result = w.go()
        self.assertEqual(result.status, "skipped", result.detail)
        self.assertEqual(w.conn.bodies("stoveRefine"), [])
        self.assertIn("材料不够炼「明目丹方」", result.detail)
        self.assertIn("回灵赤果 1", result.detail)

    def test_upgrading_stove_does_not_refine(self):
        w = World(ENOUGH, until=(NOW + 600) * 1000)  # 毫秒也认
        result = w.go()
        self.assertEqual(result.status, "skipped", result.detail)
        self.assertEqual(w.conn.bodies("stoveRefine"), [])
        self.assertIn("丹炉正在升到 2 级", result.detail)

    def test_level_two_makes_level_two_recipe(self):
        w = World(ENOUGH, made=(9001001, 9001002, 9001003, 9001004, 9001005), level=2, fire=3)
        w.go()
        self.assertEqual(w.conn.bodies("stoveRefine"), [{"items": recipe(9001006, 3)}])
        self.assertEqual(w.conn.bodies("stoveUpgrade"), [])  # 2 级要 6 个丹方，测试表只有 1 个

    def test_failed_refine_blocks_and_stops(self):
        w = World(ENOUGH)
        w.fires = [0, 0]
        orig = w.handle
        w.conn.handler = lambda route, body: ({"success": False, "give": [{"type": "item", "subType": 101048105, "count": 1}],
                                               "stove": w.stove()} if route == df.R_MAKE else orig(route, body))
        result = w.go()
        self.assertEqual(result.status, "blocked", result.detail)
        self.assertEqual(len(w.conn.bodies("stoveRefine")), 1)
        self.assertIn("配方和服务器对不上", result.detail)

    def test_missing_stove_blocks_without_refine(self):
        w = World(ENOUGH)
        orig = w.handle
        w.conn.handler = lambda route, body: {} if route == df.R_INFO else orig(route, body)
        result = w.go()
        self.assertEqual(result.status, "blocked", result.detail)
        self.assertEqual(w.conn.bodies("stoveRefine"), [])

    def test_unreadable_bag_blocks_without_refine(self):
        w = World(ENOUGH)
        w.info = lambda: {"quest": {}, "stove": w.stove()}
        result = w.go()
        self.assertEqual(result.status, "blocked", result.detail)
        self.assertEqual(w.conn.bodies("stoveRefine"), [])

    def test_closed_activity_skips_without_request(self):
        self.enterContext(tables(open_=False))
        w = World(ENOUGH)
        result = w.go()
        self.assertEqual(result.status, "skipped")
        self.assertEqual(w.conn.sent, [])


if __name__ == "__main__":
    unittest.main()
