"""日常任务：前置步骤、勾选关卡、领奖、补万能强化石。全部离线。"""

import unittest
from unittest import mock

from tests.support import all_unlocked, Fake, new_session, run, Together, ts
from zmxy import core, dungeon, login, protocol as p, quest
from zmxy.core import load_tasks, TaskContext, UncertainOutcome

setUpModule, tearDownModule = all_unlocked()  # 这里不关心关卡解锁


class DailyQuestTests(unittest.TestCase):
    """日常任务：接取（前置步骤）→ 打勾选关卡 → 领奖 → 补万能强化石。用一个会记状态的假服务器。"""

    Q = {30040: 3001, 30050: 3002, 30060: 3003}  # 关卡 → 日常任务（TaskType label 2 的 dungeonId）

    class Server:
        def __init__(self, stones=0, per_attempt=0, vip=2, used=0, status=None, unlocked=True):
            from zmxy import data
            self.stones, self.per, self.vip, self.used = stones, per_attempt, vip, used
            self.status = dict(status or {})
            keys = data.table("Dungeon") if unlocked else {}
            self.dungeon = {k: {"id": int(k), "passNum": 1, "dailyCount": 0} for k in keys}
            self.last = None

        def info(self):
            return {"vip": {"level": self.vip}, "dungeon": self.dungeon,
                    "everyDaySetting": {"eliteSweep": self.stones, "dailyQuestCnt": self.used},
                    "quest": [{"id": q, "status": st} for q, st in self.status.items()]}

        def handler(self, route, body):
            if route == p.ROUTE_ENTER:
                return {"info": self.info()}
            if route.endswith("acceptQuest"):
                self.status[body["qId"]] = 1
                self.used += 1
            elif route.endswith("commitQuest"):
                self.status[body["qId"]] = 3
            elif route == dungeon.R_CREATE:
                self.last = body["mid"]
                return {"rnd": 7}
            elif route == dungeon.R_FINISH:
                self.stones += self.per
                qid = DailyQuestTests.Q.get(self.last)
                if self.status.get(qid) == 1:
                    self.status[qid] = 2
                return {"everyDaySetting": {"eliteSweep": self.stones}}

    def session(self, conn, info):
        s = new_session(conn, info, link=False)
        s.bind(load_tasks()["daily_quest"])
        return s

    def run_live(self, conn, info, options):
        """带着能重新进入角色的连接跑 run（打完勾选的关要 refresh 后领取）。"""
        s = new_session(conn, info, now=ts(2026, 10, 1))
        spec = load_tasks()["daily_quest"]
        s.bind(spec)
        return spec.run(TaskContext(s, options))

    def accept(self, server, levels, handler=None):
        conn = Fake(handler or server.handler)
        s = self.session(conn, server.info())
        return conn, s, load_tasks()["daily_quest"].prelude(TaskContext(s, {"levels": levels}))

    def test_prelude_accepts_chosen_quests_within_daily_allowance(self):
        server = self.Server(vip=3, used=3)  # VIP3 起每天 5 个，已接 3 个 → 只能再接 2 个
        conn, s, r = self.accept(server, [30040, 30050, 30060])
        self.assertIsNone(r)
        self.assertEqual([b["qId"] for b in conn.bodies("acceptQuest")], [3001, 3002])
        self.assertIn("接了 2 个日常任务", s.carry["daily_quest"])
        self.assertIn("超出今日可接数量", s.carry["daily_quest"])

    def test_prelude_skips_accepted_and_ignores_levels_without_quest(self):
        server = self.Server(status={3001: 1, 3002: 3})
        conn, s, r = self.accept(server, [30040, 30050, 30010])  # 30010 没有日常任务
        self.assertIsNone(r)
        self.assertEqual(conn.sent, [])
        self.assertIn("2 个今天已接过", s.carry["daily_quest"])

    def test_prelude_blocked_without_server_state_and_does_nothing_without_levels(self):
        info = self.Server().info()
        info.pop("quest")
        conn = Fake()
        s = self.session(conn, info)
        spec = load_tasks()["daily_quest"]
        self.assertEqual(spec.prelude(TaskContext(s, {"levels": [30040]})).status, "blocked")
        self.assertIsNone(spec.prelude(TaskContext(s, {})))
        self.assertEqual(conn.sent, [])

    def test_prelude_requires_vip_limit_before_accepting_but_not_when_all_are_already_accepted(self):
        server = self.Server()
        info = server.info()
        info.pop("vip")
        conn = Fake()
        s = self.session(conn, info)
        result = load_tasks()["daily_quest"].prelude(TaskContext(s, {"levels": [30040]}))
        self.assertEqual(result.status, "blocked")
        self.assertEqual(conn.bodies("acceptQuest"), [])

        info["quest"] = [{"id": qid, "status": 1} for qid in self.Q.values()]
        info.pop("everyDaySetting")
        s.info = info
        self.assertIsNone(load_tasks()["daily_quest"].prelude(TaskContext(s, {"levels": [30040]})))
        self.assertEqual(conn.bodies("acceptQuest"), [])

    def test_prelude_server_refusal_is_reported_not_fatal(self):
        server = self.Server()
        refuse = lambda route, body: "任务数量已达上限" if route.endswith("acceptQuest") else server.handler(route, body)
        _, s, r = self.accept(server, [30040], refuse)
        self.assertIsNone(r)
        self.assertIn("接取被拒绝", s.carry["daily_quest"])

    def test_prelude_timeout_is_uncertain(self):
        def boom(route, body):
            raise TimeoutError("t")
        with self.assertRaises(UncertainOutcome):
            self.accept(self.Server(), [30040], boom)

    def test_unlock_follows_prereqs(self):
        from zmxy.tasks import daily_quest as dq
        # 30010 需要主线第 1 关通关；30020 需要 30010 与主线第 2 关
        info = lambda passed: {"dungeon": {str(m): {"id": m, "passNum": 1} for m in passed}}
        self.assertEqual(dq.unlocked(info((1,))), [30010])
        self.assertEqual(dq.unlocked(info((1, 30010))), [30010])
        self.assertEqual(dq.unlocked(info((1, 2, 30010)))[:2], [30010, 30020])
        self.assertEqual(dq.unlocked(info(())), [])
        self.assertIsNone(dq.unlocked({}))

    def test_plays_each_chosen_level_once_then_claims(self):
        server = self.Server(stones=4, status={3001: 1, 3002: 1})
        conn = Fake(server.handler)
        r = self.run_live(conn, server.info(), {"levels": [30040, 30050]})
        self.assertIsNone(load_tasks()["daily_quest"].finale)  # 打完勾选的关当场领，不留到所有任务做完以后
        self.assertEqual([b["mid"] for b in conn.bodies("createSinglePlayerCopy")], [30050, 30040])  # 已有 4 个：不补
        self.assertEqual([b["qId"] for b in conn.bodies("commitQuest")], [3002, 3001])  # 按打的顺序领
        self.assertLess(conn.routes().index("finishSingleCopy"), conn.routes().index("commitQuest"))
        self.assertEqual((r.status, r.pending), ("submitted", False), r.detail)  # 这一行直接是最终结果
        self.assertIn("今天的强化石拿够了", r.detail)
        self.assertIn("领了 2 个日常任务", r.detail)
        self.assertEqual(server.status, {3001: 3, 3002: 3})

    def test_pushed_quest_finish_claims_without_rereading(self):
        """打完关服务器推 onQuestFinish（客户端 TaskManager.updateTask）：直接领，不再读状态；没推送才读。"""
        from types import SimpleNamespace
        for pushed, enters in ((True, 0), (False, 1)):
            with self.subTest(pushed=pushed):
                server = self.Server(stones=4, status={3001: 1})
                conn = Fake()

                def handler(route, body, server=server, conn=conn, pushed=pushed):
                    out = server.handler(route, body)
                    if route == dungeon.R_FINISH and pushed:
                        conn.pushes.append(SimpleNamespace(route="onQuestFinish", body={"id": 3001, "status": 2}))
                    return out
                conn.handler = handler
                r = self.run_live(conn, server.info(), {"levels": [30040]})
                self.assertEqual([b["qId"] for b in conn.bodies("commitQuest")], [3001], r.detail)
                self.assertEqual(conn.routes().count(p.ROUTE_ENTER.rsplit(".", 1)[1]), enters)

    def test_claims_before_filling_stones(self):
        server = self.Server(per_attempt=0, status={3001: 1})
        conn = Fake(server.handler)
        r = self.run_live(conn, server.info(), {"levels": [30040]})
        routes = conn.routes()
        self.assertEqual(routes.count("commitQuest"), 1)
        self.assertLess(routes.index("commitQuest"), len(routes) - 1 - routes[::-1].index("finishSingleCopy"))  # 领完才去补强化石
        self.assertIn("领了 1 个日常任务", r.detail)

    def test_completed_quests_and_full_stones_send_no_writes(self):
        server = self.Server(stones=4, used=2, status={3001: 3, 3002: 3})
        conn, s, prelude = self.accept(server, [30040, 30050])
        self.assertIsNone(prelude)
        s._link = login.Link(conn, s.config, [{"index": 0}], {"time": ts(2026, 10, 1)})
        r = load_tasks()["daily_quest"].run(TaskContext(s, {"levels": [30040, 30050]}))
        self.assertEqual(r.status, "skipped", r.detail)
        self.assertEqual([route for route, _ in conn.sent if route != p.ROUTE_ENTER], [])
        self.assertIn("2 个今天已接过", r.detail)
        self.assertIn("2 个日常任务已完成", r.detail)
        self.assertIn("4/4", r.detail)
        self.assertNotIn("已结算", r.detail)

    def test_ready_quests_only_claim_when_stones_full(self):
        server = self.Server(stones=4, status={3001: 2, 3002: 3})
        conn = Fake(server.handler)
        r = self.run_live(conn, server.info(), {"levels": [30040, 30050]})
        self.assertEqual(conn.bodies("createSinglePlayerCopy"), [])
        self.assertEqual(conn.bodies("commitQuest"), [{"qId": 3001}])
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertIn("今天的强化石拿够了", r.detail)
        self.assertNotIn("没有可用的精英免费次数", r.detail)

    def test_mixed_quest_states_only_play_unfinished_quests(self):
        server = self.Server(stones=4, status={3001: 3, 3002: 2, 3003: 1})
        conn = Fake(server.handler)
        r = self.run_live(conn, server.info(), {"levels": list(self.Q)})
        self.assertEqual([b["mid"] for b in conn.bodies("createSinglePlayerCopy")], [30060])
        self.assertEqual([b["qId"] for b in conn.bodies("commitQuest")], [3003, 3002])
        self.assertEqual(r.status, "submitted", r.detail)

    def test_progress_made_by_earlier_tasks_is_known_without_relogin(self):
        """同一次登录里前面的任务打完了这关、拿满了强化石：任务看推送、强化石看副本回复，不重登也不重打；没领的照领。"""
        from types import SimpleNamespace
        server = self.Server(stones=0, status={3001: 1})
        conn = Fake(server.handler)
        s = new_session(conn, server.info(), now=ts(2026, 10, 1))
        spec = load_tasks()["daily_quest"]
        s.bind(spec)
        server.last, server.per = 30040, 4
        conn.pending_pushes = lambda: list(conn.pushes)
        conn.pushes.append(SimpleNamespace(route="onQuestFinish", body=[{"id": 3001, "progress": 1, "status": 2}]))
        s.request(dungeon.R_FINISH, {})
        conn.sent.clear()
        r = spec.run(TaskContext(s, {"levels": [30040]}))
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.sent, [(quest.R_COMMIT, {"qId": 3001})])
        self.assertIn("4/4", r.detail)

    def test_relogins_when_the_accept_reply_did_not_show_the_quest(self):
        """接取成功、回复里却没带任务记录：本地看不出它在进行中，重读一次再打。"""
        for shown, enters in ((True, 0), (False, 1)):
            with self.subTest(shown=shown):
                server = self.Server(stones=4)

                def handler(route, body, server=server, shown=shown):
                    out = server.handler(route, body)
                    return {"quest": {"id": body["qId"], "status": 1}} if shown and route == quest.R_ACCEPT else out
                conn, s, prelude = self.accept(server, [30040], handler)
                self.assertIsNone(prelude)
                s._link = login.Link(conn, s.config, [{"index": 0}], {"time": ts(2026, 10, 1)})
                r = load_tasks()["daily_quest"].run(TaskContext(s, {"levels": [30040]}))
                routes = [route for route, _ in conn.sent]
                self.assertEqual(routes[:routes.index(dungeon.R_CREATE)].count(p.ROUTE_ENTER), enters, r.detail)
                self.assertEqual([b["qId"] for b in conn.bodies("commitQuest")], [3001])

    def test_repeating_finished_run_does_not_replay_or_reclaim(self):
        server = self.Server(stones=4, status={3001: 1, 3002: 1})
        conn = Fake(server.handler)
        options = {"levels": [30040, 30050]}
        first = self.run_live(conn, server.info(), options)
        self.assertEqual(first.status, "submitted", first.detail)
        conn.sent.clear()
        second = self.run_live(conn, server.info(), options)
        self.assertEqual(second.status, "skipped", second.detail)
        self.assertEqual([route for route, _ in conn.sent if route != p.ROUTE_ENTER], [])

    def test_completed_quests_only_fill_missing_stones(self):
        server = self.Server(stones=3, per_attempt=1, status={3001: 3, 3002: 3})
        conn = Fake(server.handler)
        r = self.run_live(conn, server.info(), {"levels": [30040, 30050]})
        self.assertEqual([b["mid"] for b in conn.bodies("createSinglePlayerCopy")], [30050])
        self.assertEqual(conn.bodies("commitQuest"), [])
        self.assertIn("4/4", r.detail)

    def test_unaccepted_quests_are_not_played_when_stones_full(self):
        server = self.Server(stones=4)
        refuse = lambda route, body: "任务数量已达上限" if route.endswith("acceptQuest") else server.handler(route, body)
        conn, s, prelude = self.accept(server, [30040], refuse)
        self.assertIsNone(prelude)
        conn.sent.clear()
        s._link = login.Link(conn, s.config, [{"index": 0}], {"time": ts(2026, 10, 1)})
        r = load_tasks()["daily_quest"].run(TaskContext(s, {"levels": [30040]}))
        self.assertEqual(r.status, "blocked", r.detail)  # 接取被拒要显式可见，不能算“已达目标”跳过
        self.assertEqual([route for route, _ in conn.sent if route != p.ROUTE_ENTER], [])
        self.assertIn("接取被拒绝", r.detail)

    def test_missing_refreshed_quest_list_blocks_without_writes(self):
        server = self.Server(stones=4, status={3001: 1})
        missing = server.info()
        missing.pop("quest")
        conn = Fake(lambda route, body: {"info": missing} if route == p.ROUTE_ENTER else server.handler(route, body))
        r = self.run_live(conn, missing, {"levels": [30040]})
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertEqual([route for route, _ in conn.sent if route != p.ROUTE_ENTER], [])

    def test_ready_quest_without_stone_count_only_claims(self):
        server = self.Server(stones=4, status={3001: 2})

        def handler(route, body):
            reply = server.handler(route, body)
            if route == p.ROUTE_ENTER:
                reply["info"]["everyDaySetting"].pop("eliteSweep")
            return reply

        conn = Fake(handler)
        r = self.run_live(conn, handler(p.ROUTE_ENTER, {})["info"], {"levels": [30040]})
        self.assertEqual(conn.bodies("createSinglePlayerCopy"), [])
        self.assertEqual(conn.bodies("commitQuest"), [{"qId": 3001}])
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertIn("没有补", r.detail)

    def test_completed_quests_without_stone_count_block_without_writes(self):
        server = self.Server(stones=4, status={3001: 3})
        missing = server.info()
        missing["everyDaySetting"].pop("eliteSweep")
        conn = Fake(lambda route, body: {"info": missing} if route == p.ROUTE_ENTER else server.handler(route, body))
        r = self.run_live(conn, missing, {"levels": [30040]})
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertEqual([route for route, _ in conn.sent if route != p.ROUTE_ENTER], [])

    def test_stopped_ready_quests_send_no_writes(self):
        from threading import Event
        stop = Event()
        stop.set()
        server = self.Server(stones=4, status={3001: 2})
        conn = Fake(server.handler)
        r = run("daily_quest", conn, server.info(), {"levels": [30040]}, stop=stop)
        self.assertEqual(r.status, "skipped", r.detail)
        self.assertIn("已被用户停止", r.detail)
        self.assertEqual([route for route, _ in conn.sent if route != p.ROUTE_ENTER], [])

    def test_claim_refused_is_blocked(self):
        server = self.Server(stones=4, status={3001: 1})
        refuse = lambda route, body: "背包空间不足" if route.endswith("commitQuest") else server.handler(route, body)
        r = self.run_live(Fake(refuse), server.info(), {"levels": [30040]})
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertIn("领取被拒绝", r.detail)

    def test_ready_quests_are_claimed_together(self):
        """几个日常任务的奖励一起领；一个被拒，别的照样领到。"""
        server = self.Server(stones=4, status={3001: 2, 3002: 2})
        conn = Together(server.handler)
        r = run("daily_quest", conn, server.info(), {"levels": [30040, 30050]})
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertIn("领了 2 个日常任务奖励", r.detail)
        self.assertEqual([[name for name, _ in batch] for batch in conn.batches], [["commitQuest"] * 2])

        server = self.Server(stones=4, status={3001: 2, 3002: 2})
        conn = Together(lambda route, body: "背包空间不足" if body == {"qId": 3001} else server.handler(route, body))
        r = run("daily_quest", conn, server.info(), {"levels": [30040, 30050]})
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertIn("领了 1 个日常任务奖励", r.detail)
        self.assertIn("领取被拒绝：3001", r.detail)

    def test_short_of_stones_replays_chosen_then_fills_from_first_level(self):
        server = self.Server(per_attempt=0, status={3001: 1, 3002: 1})  # 一直拿不到强化石
        conn = Fake(server.handler)
        r = run("daily_quest", conn, server.info(), {"levels": [30040, 30050]})
        self.assertFalse(r.pending)
        mids = [b["mid"] for b in conn.bodies("createSinglePlayerCopy")]
        # 勾选的各一遍（最新的先打）→ 勾选的照原顺序再一遍 → 从第一关往后补（勾选的两关已满 2 次，跳过）
        self.assertEqual(mids[:12], [30050, 30040, 30050, 30040, 30010, 30010, 30020, 30020, 30030, 30030, 30060, 30060])
        self.assertTrue(all(mids.count(m) <= 2 for m in set(mids)))

    def test_second_pass_not_needed_when_target_reached(self):
        server = self.Server(stones=2, per_attempt=1, status={3001: 1, 3002: 1})
        conn = Fake(server.handler)
        r = run("daily_quest", conn, server.info(), {"levels": [30040, 30050]})
        self.assertEqual([b["mid"] for b in conn.bodies("createSinglePlayerCopy")], [30050, 30040])  # 2→4
        self.assertIn("4/4", r.detail)

    def test_no_levels_chosen_only_fills_stones_from_first_level(self):
        server = self.Server(stones=3, per_attempt=1)
        conn = Fake(server.handler)
        r = run("daily_quest", conn, server.info(), {})
        self.assertEqual([b["mid"] for b in conn.bodies("createSinglePlayerCopy")], [30010])
        self.assertEqual(conn.bodies("commitQuest"), [])
        self.assertEqual(r.status, "submitted", r.detail)

    def test_target_met_or_unknown(self):
        server = self.Server(stones=4)
        conn = Fake(server.handler)
        self.assertEqual(run("daily_quest", conn, server.info()).status, "skipped")
        no_count = server.info()
        no_count.pop("everyDaySetting")
        conn = Fake(lambda route, body: {"info": no_count} if route == p.ROUTE_ENTER else None)
        self.assertEqual(run("daily_quest", conn, no_count).status, "blocked")
        conn2 = Fake(lambda route, body: {"info": {}} if route == p.ROUTE_ENTER else None)
        self.assertEqual(run("daily_quest", conn2, {}).status, "blocked")
        none_open = self.Server(unlocked=False)
        conn3 = Fake(none_open.handler)
        self.assertEqual(run("daily_quest", conn3, none_open.info()).status, "skipped")  # 一关都没通：没解锁精英
        for c in (conn, conn2, conn3):
            self.assertEqual([r for r, _ in c.sent if r != p.ROUTE_ENTER], [])

    def test_level_free_count_used_up_moves_on(self):
        server = self.Server(per_attempt=0)
        server.dungeon["30010"]["dailyCount"] = 2
        conn = Fake(server.handler)
        run("daily_quest", conn, server.info(), {})
        mids = [b["mid"] for b in conn.bodies("createSinglePlayerCopy")]
        self.assertNotIn(30010, mids)
        self.assertEqual(mids[0], 30020)

    def test_stones_only_flag_reaches_pickup(self):
        server = self.Server(stones=3)

        def handler(route, body):
            if route == dungeon.R_CREATE:
                return {"rnd": 7, "drops": [{"monsterId": 1, "type": 3, "num": 10}]}  # 灵魂，不是强化道具
            return server.handler(route, body)
        conn = Fake(handler)
        run("daily_quest", conn, server.info(), {"stones_only": True})
        self.assertNotIn("syncDropInfo", conn.routes())

    def test_commit_timeout_is_uncertain(self):
        server = self.Server(stones=4, status={3001: 1})

        def handler(route, body):
            if route.endswith("commitQuest"):
                raise TimeoutError("t")
            return server.handler(route, body)
        with self.assertRaises(UncertainOutcome):
            self.run_live(Fake(handler), server.info(), {"levels": [30040]})


class PreludeOrderTests(unittest.TestCase):
    class FakeSession:
        def __init__(self, *a, **k):
            self.carry = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def bind(self, spec):
            pass

    def run_registry(self, registry, tasks):
        acc = core.Account("a", p.ClientConfig(uid=1, username="u"), tasks)
        with mock.patch("zmxy.session.Session", self.FakeSession), mock.patch("zmxy.taskdef.load_tasks", return_value=registry):
            return core.run_account(acc)

    def test_prelude_runs_before_first_tasks_but_run_keeps_its_place(self):
        calls = []

        def spec(id, **kw):
            return core.TaskSpec(id, id, lambda ctx: calls.append(f"{id}.run") or core.TaskResult(id, "submitted"), **kw)
        registry = {"first": spec("first", first=True), "plain": spec("plain"), "last": spec("last", last=True),
                    "quest": spec("quest", prelude=lambda ctx: calls.append("quest.prelude"))}
        self.run_registry(registry, ("plain", "quest", "first", "last"))
        self.assertEqual(calls, ["quest.prelude", "first.run", "plain.run", "quest.run", "last.run"])

    def test_late_prelude_runs_after_other_preludes(self):
        calls = []

        def spec(id, **kw):
            return core.TaskSpec(id, id, lambda ctx: core.TaskResult(id, "submitted"), **kw)
        registry = {"arena": spec("arena", prelude=lambda ctx: calls.append("arena") , prelude_late=True),
                    "quest": spec("quest", prelude=lambda ctx: calls.append("quest")),
                    "limited": spec("limited", prelude=lambda ctx: calls.append("limited"))}
        self.run_registry(registry, ("arena", "quest", "limited"))
        self.assertEqual(calls, ["quest", "limited", "arena"])

    def test_finale_runs_after_normal_tasks_before_last_and_merges_into_one_row(self):
        calls = []
        emitted = []

        def spec(id, **kw):
            return core.TaskSpec(id, id, lambda ctx: calls.append(f"{id}.run") or core.TaskResult(id, "skipped", "打完"), **kw)
        registry = {"quest": spec("quest", finale=lambda ctx: calls.append("quest.finale") or core.TaskResult("quest", "submitted", "已领取")),
                    "plain": spec("plain"), "last": spec("last", last=True)}
        acc = core.Account("a", p.ClientConfig(uid=1, username="u"), ("quest", "plain", "last"))
        with mock.patch("zmxy.session.Session", self.FakeSession), mock.patch("zmxy.taskdef.load_tasks", return_value=registry):
            out = core.run_account(acc, emit=lambda n, r: emitted.append(r))
        self.assertEqual(calls, ["quest.run", "plain.run", "quest.finale", "last.run"])
        quest = [r for r in out if r.task == "quest"]
        self.assertEqual([(r.status, r.detail) for r in quest], [("submitted", "打完；已领取")])

    def test_prelude_result_aborts_that_task_only(self):
        ran = []
        quest = core.TaskSpec("quest", "quest", lambda ctx: ran.append("quest") or core.TaskResult("quest", "submitted"),
                              prelude=lambda ctx: core.TaskResult("quest", "blocked", "no"))
        other = core.TaskSpec("other", "other", lambda ctx: ran.append("other") or core.TaskResult("other", "submitted"))
        out = self.run_registry({"quest": quest, "other": other}, ("quest", "other"))
        self.assertEqual(ran, ["other"])
        self.assertEqual([(r.task, r.status) for r in out], [("quest", "blocked"), ("other", "submitted")])


if __name__ == "__main__":
    unittest.main()
