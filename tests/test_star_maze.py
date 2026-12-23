"""周常页的星斗幻境（三层地图）。全部离线。造梦迷宫在 test_maze_free.py。"""

import unittest
from unittest import mock

from zmxy import data, protocol as p
from zmxy.core import UncertainOutcome, load_tasks
from zmxy.tasks import star_maze
from tests.support import Fake, run


class MazeServer:
    """三章星斗幻境：每章两行（第 0 行三个节点都通向第 1 行唯一的 Boss 节点）；给了 rows 就是每行一个节点、一条直路。
    和真服务器一样按当前节点的事件认请求：事件没做完不能往下走，体力不够不让走，没通关不能进下一层。"""

    def __init__(self, strength=100, week=None, pos=None, chapter=1, rows=None):
        self.chapter, self.pos, self.status, self.passed = chapter, pos, 0, False
        self.strength = strength
        self.events = {(0, 0): [201, 1], (0, 1): [101, 5], (0, 2): [301, 0], (1, 0): [203, 2]}
        if rows:
            self.events = {(x, 0): ev for x, ev in enumerate(rows)}
        self.last = max(x for x, _ in self.events)
        self.surprise = {}          # 走到了才知道的事件，和查表猜的不一样
        self.week_in_pass = False   # 通关回复里带 everyWeekSetting（真服务器都带）
        self.entered = False
        self.week = week if week is not None else {"rewardMazeCnt": 0, "mazeReward": {"5270": 3}}
        self.resettable = True
        self.timing = None  # (createTime, serverTime) 毫秒；设了才在地图里带上

    def data(self):
        rows = [[self.events[k] for k in sorted(self.events) if k[0] == x] for x in range(self.last + 1)]
        body = {"map": [[[0] if x < self.last else [] for _ in row] for x, row in enumerate(rows)], "event": rows,
                "chapter": self.chapter, "chapterPassed": self.passed, "mazeItem": [{"id": 101, "count": self.strength}]}
        if self.timing:
            body["createTime"], body["serverTime"] = self.timing
        if self.pos:
            body["pos"] = {"x": self.pos[0], "y": self.pos[1], "event": self.here()}
            body["status"] = self.status
        return {"data": body}

    def here(self):
        event, param = self.events[self.pos]
        return self.surprise.get(self.pos) or event or data.row("MazeEventType", param)["type"]

    def __call__(self, route, body):
        name = route.rsplit(".", 1)[1]
        if name == "getMapData":
            return self.data()
        if name == "goto":
            x, y = body["x"], body["y"]
            if (self.pos is not None and (x != self.pos[0] + 1 or self.status != 1)) or (self.pos is None and x != 0) or self.strength < 5:
                return "不能去"
            self.pos, self.status, self.entered = (x, y), 0, False
            self.strength -= 5
            if self.here() == 401:
                self.status = 1
            return {"event": self.here(), "param": self.events[(x, y)][1],
                    "consume": [{"type": "mazeProp", "subType": 101, "count": 5}]}
        wants = {"selectOption": (101,), "enterDungeon": (201, 202, 203), "finishDungeon": (201, 202, 203), "getShopData": (301,),
                 "getRewardList": (501,), "chooseReward": (501,)}
        if name in wants and (self.status == 1 or self.here() not in wants[name]):
            return "事件不对"
        if name == "enterDungeon":
            self.entered = True
            return {}
        if name in ("selectOption", "finishDungeon", "chooseReward", "getShopData"):
            assert name != "finishDungeon" or self.entered
            self.status = 1
            if name == "finishDungeon" and self.pos[0] == self.last:
                self.passed = True
                return {"everyWeekSetting": self.week} if self.week_in_pass else {}
            return {}
        if name == "getRewardList":
            return {"rewardList": [{"id": 1}]}
        if name == "nextChapter":
            if not self.passed:
                return "还没通关"
            self.chapter, self.pos, self.status, self.passed = self.chapter + 1, None, 0, False
            return self.data()
        if name == "reset":
            if not self.resettable:
                return "冷却中"
            self.chapter, self.pos, self.status, self.passed = 1, None, 0, False
            return self.data()
        if name == "getFinishRewardFree":
            self.week["rewardMazeCnt"] += 1
            self.week["mazeReward"]["5270"] -= 1
            return {"give": [{"itemId": 101045121, "count": 1}]}


class MixConn(Fake):
    """能把不同路由一起发；map_first = 服务器先处理了读地图那条（读到的是这一步做完以前的样子）。"""

    def __init__(self, handler, map_first=False):
        super().__init__(handler)
        self.mixed, self.map_first = [], map_first

    def request_mixed(self, items):
        self.mixed.append([route.rsplit(".", 1)[1] for route, _ in items])
        order = sorted(range(len(items)), key=lambda i: not items[i][0].endswith("getMapData")) if self.map_first else range(len(items))
        got = {}
        for i in order:
            try:
                got[i] = self.request(*items[i])
            except p.AllianceError as exc:
                got[i] = {"code": 500, "error": str(exc)}
        return [got[i] for i in range(len(items))]


class StarMazeTests(unittest.TestCase):
    def setUp(self):
        types = {str(k): {"id": k, "type": t} for k, t in ((10001, 101), (20002, 201), (30001, 301))}  # 和 12-21 那版表里的一样
        self.enterContext(mock.patch.dict(data._tables, {(data.TABLE_ROOT, "MazeEventType"): types}))

    def run_mixed(self, server, options=None, **kw):
        """返回 (连接, 结果, 开宝箱前重新登录了几次)。"""
        conn, info, reads = MixConn(server, **kw), {"everyWeekSetting": server.week}, []
        with mock.patch("zmxy.core.Session.refresh", lambda s: reads.append(1) or info):
            return conn, run("star_maze", conn, info, options), len(reads)

    def test_a_whole_floor_goes_together(self):
        """沿路的节点、最后读一次地图、进下一层一次发完；宝箱次数用通关回复里的，不重新登录。"""
        server = MazeServer()
        server.week_in_pass = True
        conn, r, reads = self.run_mixed(server)
        self.assertEqual(r.status, "submitted", r.detail)
        fight = ["goto", "enterDungeon", "finishDungeon"]
        self.assertEqual(conn.mixed, [fight * 2 + ["getMapData", "nextChapter"]] * 2 + [fight * 2 + ["getMapData"]])
        self.assertIn("共 6 步，战斗6", r.detail)
        self.assertEqual((conn.routes().count("getFinishRewardFree"), reads), (3, 0))

    def test_unclear_events_are_looked_up_and_chests_are_walked_alone(self):
        server = MazeServer(strength=500, rows=[[0, 20002], [0, 10001], [401, 40101], [0, 30001], [501, 601451], [201, 1], [203, 2]])
        conn, r, _ = self.run_mixed(server)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.mixed[0], ["goto", "enterDungeon", "finishDungeon", "goto", "selectOption", "goto", "goto", "getShopData", "getMapData"])
        self.assertEqual(conn.mixed[1], ["chooseReward", "getMapData"])  # 宝箱先看有没有可选奖励，单独走
        self.assertEqual(conn.mixed[2][-2:], ["getMapData", "nextChapter"])
        self.assertIn("第 1 轮三层通关；详情：共 21 步，战斗9、答题3、商店3、宝箱3、其他3", r.detail)

    def test_unreadable_event_table_walks_unclear_nodes_alone(self):
        real = data.row

        def broken(table, key):
            if table == "MazeEventType":
                raise data.DataError("结构变了")
            return real(table, key)
        server = MazeServer(rows=[[201, 1], [0, 20002], [203, 2]])
        server.surprise = {(1, 0): 201}
        with mock.patch.object(star_maze.data, "row", broken):
            conn, r, _ = self.run_mixed(server)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.mixed[:2], [["goto", "enterDungeon", "finishDungeon", "getMapData"], ["finishDungeon", "getMapData"]])

    def test_leap_is_cut_by_strength_and_by_verified_size(self):
        conn, r, _ = self.run_mixed(MazeServer(strength=14))
        self.assertEqual(conn.mixed[0].count("goto"), 2)
        self.assertIn("体力不足", r.detail)  # 剩 4 点，走不了第 3 步
        self.assertEqual(conn.routes().count("goto"), 2)
        conn, r, _ = self.run_mixed(MazeServer(strength=500, rows=[[201, 1]] * 15 + [[203, 2]]))
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertLessEqual(max(map(len, conn.mixed)), 27)
        self.assertEqual(conn.routes().count("goto"), 48)

    def test_refused_in_the_middle_goes_on_step_by_step_from_the_server_position(self):
        server = MazeServer(rows=[[201, 1], [0, 20002], [201, 3], [203, 2]])
        server.surprise = {(1, 0): 101}  # 查表以为是战斗，走到才知道是答题
        conn, r, _ = self.run_mixed(server)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertGreater(len(conn.mixed[0]), 10)
        self.assertEqual(conn.bodies("selectOption"), [{"index": 1}] * 3)  # 每层那个节点都只答一次
        self.assertTrue(all(len(m) == 2 for m in conn.mixed[1:]), conn.mixed)  # 之后不再一起发
        self.assertIn("共 12 步，战斗9、答题3", r.detail)

    def test_blank_first_node_is_not_a_candidate(self):
        for conn_type in (MixConn, Fake):
            server = MazeServer()
            server.events[(0, 0)] = [0, 0]
            conn, info = conn_type(server), {"everyWeekSetting": server.week}
            with mock.patch("zmxy.core.Session.refresh", lambda s, info=info: info):
                r = run("star_maze", conn, info)
            self.assertEqual(r.status, "submitted", r.detail)
            self.assertEqual([b for b in conn.bodies("goto") if b["x"] == 0], [{"x": 0, "y": 1}] * 3)

    def test_unreadable_map_after_a_leap_is_read_again(self):
        """地图那条先被处理了（读到的是走以前的样子）：再单独读一次，从服务器的位置接着走，一步不多走。"""
        conn, r, _ = self.run_mixed(MazeServer(), map_first=True)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual((conn.routes().count("goto"), conn.routes().count("nextChapter")), (6, 2))

    def test_last_request_of_a_node_brings_the_map_along(self):
        for map_first in (False, True):  # 读到的是旧样子就再单独读一次，走法、次数都不变
            server = MazeServer()
            conn, info = MixConn(server, map_first), {"everyWeekSetting": server.week}
            with mock.patch("zmxy.core.Session.refresh", lambda s, info=info: info), mock.patch.object(star_maze, "LEAP", 0):  # 一步一步走
                r = run("star_maze", conn, info)
            self.assertEqual(r.status, "submitted", r.detail)
            names = conn.routes()
            self.assertEqual((names.count("goto"), names.count("finishDungeon"), names.count("nextChapter"), names.count("reset")), (6, 6, 2, 1))
            self.assertEqual(conn.mixed, [["finishDungeon", "getMapData"]] * 6)
            self.assertEqual(names.count("getMapData"), 1 + 6 * (2 if map_first else 1))  # 开头 1 次 + 每个节点

    def run_it(self, server):
        conn = Fake(server)
        info = {"everyWeekSetting": server.week}
        with mock.patch("zmxy.core.Session.refresh", lambda s: info):
            return conn, run("star_maze", conn, info)

    def test_full_cycle_resets_and_opens_free_boxes(self):
        server = MazeServer()
        conn, r = self.run_it(server)
        self.assertEqual(r.status, "submitted", r.detail)
        names = conn.routes()
        self.assertEqual(names.count("goto"), 6)           # 3 章 × 2 步
        self.assertEqual(names.count("nextChapter"), 2)
        self.assertEqual(names.count("enterDungeon"), 6)   # 第 0 行取最小列号 = 战斗，Boss 也是战斗
        self.assertEqual(names.count("reset"), 1)
        self.assertEqual(names.count("getFinishRewardFree"), 3)
        self.assertEqual(conn.bodies("getFinishRewardFree")[0], {"type": 0, "rewardId": 5270})
        self.assertEqual(conn.bodies("finishDungeon")[0], {"win": 1, "time": 0})
        self.assertGreater(names.index("reset"), names.index("goto"))
        self.assertNotIn("getShopData", names)

    def test_strength_low_stops_without_goto_and_still_opens_boxes(self):
        server = MazeServer(strength=3)
        conn, r = self.run_it(server)
        self.assertEqual(r.status, "blocked")
        self.assertIn("体力不足", r.detail)
        self.assertNotIn("goto", conn.routes())
        self.assertEqual(conn.routes().count("getFinishRewardFree"), 3)

    def test_missing_strength_stops_without_goto(self):
        server = MazeServer()

        def handler(route, body):
            response = server(route, body)
            if route.endswith("getMapData"):
                response["data"].pop("mazeItem")
            return response

        conn = Fake(handler)
        info = {"everyWeekSetting": server.week}
        with mock.patch("zmxy.core.Session.refresh", lambda s: info):
            result = run("star_maze", conn, info)
        self.assertEqual(result.status, "blocked")
        self.assertIn("读不到星斗幻境体力", result.detail)
        self.assertNotIn("goto", conn.routes())

    def test_resumes_from_pending_node_event_first(self):
        server = MazeServer(pos=(0, 0))  # 停在战斗节点上，事件没做完
        conn, r = self.run_it(server)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.routes()[:4], ["getMapData", "enterDungeon", "finishDungeon", "getMapData"])
        self.assertEqual(conn.routes().count("goto"), 5)

    def test_resumes_from_a_pending_unclear_node(self):
        """停在“不明事件”节点上、事件没做完：地图上仍写着 0，要看 pos 里的真实事件。"""
        server = MazeServer(pos=(0, 0), rows=[[0, 10001], [203, 2]])
        conn, r = self.run_it(server)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.routes()[:3], ["getMapData", "selectOption", "getMapData"])

    def test_blank_times_does_nothing(self):
        conn = Fake(MazeServer())
        r = run("star_maze", conn, {}, {"times": ""})
        self.assertEqual(r.status, "skipped")
        self.assertEqual(conn.sent, [])

    def test_times_runs_that_many_rounds(self):
        server = MazeServer()
        conn = Fake(server)
        info = {"everyWeekSetting": server.week}
        with mock.patch("zmxy.core.Session.refresh", lambda s: info):
            r = run("star_maze", conn, info, {"times": 2})
        self.assertEqual(r.status, "submitted", r.detail)
        names = conn.routes()
        self.assertEqual(names.count("goto"), 12)   # 两轮 × 6 步
        self.assertEqual(names.count("reset"), 2)
        self.assertIn("第 2 轮三层通关", r.detail)

    def test_waits_for_reset_cooldown_before_resetting(self):
        server = MazeServer()
        server.timing = (1_000_000, 1_060_000)  # 冷却 180 秒，地图建了 60 秒 → 还要等 120 秒
        sleeps = []
        conn = Fake(server)
        info = {"everyWeekSetting": server.week}
        with mock.patch("zmxy.core.Session.refresh", lambda s: info),              mock.patch("zmxy.core.TaskContext.sleep", lambda self, sec, background=True: sleeps.append(sec) or True):
            r = run("star_maze", conn, info)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(len(sleeps), 1)
        self.assertTrue(115 < sleeps[0] <= 123, sleeps)
        self.assertEqual(conn.routes().count("reset"), 1)

    def test_no_wait_when_server_gives_no_timing(self):
        sleeps = []
        server = MazeServer()
        conn = Fake(server)
        info = {"everyWeekSetting": server.week}
        with mock.patch("zmxy.core.Session.refresh", lambda s: info),              mock.patch("zmxy.core.TaskContext.sleep", lambda self, sec, background=True: sleeps.append(sec) or True):
            run("star_maze", conn, info)
        self.assertEqual(sleeps, [])

    def test_boxes_limited_by_free_count_and_stock(self):
        conn, _ = self.run_it(MazeServer(week={"rewardMazeCnt": 2, "mazeReward": {"5270": 3}}))
        self.assertEqual(conn.routes().count("getFinishRewardFree"), 1)  # 本周只剩 1 次免费
        conn, _ = self.run_it(MazeServer(week={"rewardMazeCnt": 0, "mazeReward": {}}))
        self.assertEqual(conn.routes().count("getFinishRewardFree"), 0)

    def test_unknown_week_state_opens_nothing(self):
        conn = Fake(MazeServer())
        with mock.patch("zmxy.core.Session.refresh", lambda s: {}):
            r = run("star_maze", conn, {})
        self.assertNotIn("getFinishRewardFree", conn.routes())
        self.assertIn("读不到每周宝箱状态", r.detail)

    def test_reset_refused_is_not_fatal(self):
        server = MazeServer()
        server.resettable = False
        conn, r = self.run_it(server)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertIn("重置未成功", r.detail)

    def test_ticket_routes_unreachable_and_goto_timeout_uncertain(self):
        spec = load_tasks()["star_maze"]
        self.assertFalse(any("Ticket" in r or "buy" in r.lower() for r in spec.reads | spec.writes))
        base = MazeServer()

        def boom(route, body):
            if route.endswith("goto"):
                raise TimeoutError("t")
            return base(route, body)

        conn = Fake(boom)
        with self.assertRaises(UncertainOutcome):
            run("star_maze", conn, {})
        self.assertEqual(conn.routes().count("goto"), 1)


if __name__ == "__main__":
    unittest.main()
