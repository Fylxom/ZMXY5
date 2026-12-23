"""竞技场、斗宠大会：手打、冷却时穿插在别的任务之间。全部离线。"""

import threading
import unittest
from unittest import mock

from tests.support import all_unlocked, Fake, new_session, run, Together, ts
from zmxy import core, login, protocol as p
from zmxy.core import load_tasks, Session, TaskContext, UncertainOutcome
from zmxy.tasks import arena

setUpModule, tearDownModule = all_unlocked()  # 这里不关心关卡解锁


def arena_info(**extra):
    base = {"recommend": [{"rid": i, "name": f"n{i}", "entityId": f"e{i}"} for i in range(1, 9)],
            "jjcChallengeNum": "5;5;5;5;5;5;5", "sweepEnergy": 20,
            "arenaSetting": {"week": {}}, "petArenaSetting": {"week": {}}}
    return {**base, **extra}


SW = {"mode": "sweep"}


@mock.patch("time.sleep", lambda s: None)
class ArenaTests(unittest.TestCase):
    A = "scene.arenaHandler."
    P = "scene.petArenaHandler."

    def conn(self, info, sweep=None, details=None, prefix="scene.arenaHandler."):
        def handler(route, body):
            name = route[len(prefix):]
            if name in ("getArenaInfo",):
                return info() if callable(info) else info
            if name == "sweep" and sweep is not None:
                return sweep(body)
            if name in ("getArenaTargetInfo", "getArenaUserData"):
                return details or {"userData": {"name": "x", "entityId": "ex"}}
        return Fake(handler)

    def test_free_count_by_weekday_and_used(self):
        from zmxy.tasks import arena as ar
        sunday, monday = ts(2026, 10, 4), ts(2026, 10, 5)  # 2026-10-04 是周日
        resp = {"jjcChallengeNum": "10;5;5;5;5;10;10", "arenaSetting": {"week": {"0": 3, "1": 5}}}
        self.assertEqual(ar.free_left(ar.ARENA, resp, {}, sunday), 7)
        self.assertEqual(ar.free_left(ar.ARENA, resp, {}, monday), 0)
        self.assertIsNone(ar.free_left(ar.ARENA, {}, {}, sunday))  # 缺少周次数状态，不能假定今天用过 0 次
        self.assertEqual(ar.free_left(ar.ARENA, {}, {"arenaSetting": {"week": {}}}, sunday), 10)  # 正常空记录 = 已用 0 次
        self.assertIsNone(ar.free_left(ar.ARENA, {"arenaSetting": {"week": "bad"}}, {}, sunday))
        self.assertIsNone(ar.free_left(ar.ARENA, {"jjcChallengeNum": "x"}, {}, sunday))
        self.assertIsNone(ar.free_left(ar.ARENA, {}, {}, None))
        self.assertIsNone(ar.free_left(ar.ARENA, {"jjcChallengeNum": "-1;5;5;5;5;5;5"}, {}, sunday))

    def test_nonfinite_or_negative_power_is_unknown(self):
        from zmxy.tasks import arena as ar
        for value in (float("nan"), float("inf"), -1):
            self.assertIsNone(ar._power(value))

    def test_valid_empty_week_state_uses_client_default_for_both_arenas(self):
        from zmxy.tasks import arena as ar
        monday = ts(2026, 10, 5)
        for activity in (ar.ARENA, ar.PET_ARENA):
            with self.subTest(activity=activity.id):
                self.assertEqual(ar.free_left(activity, {"jjcChallengeNum": "5;5;5;5;5;5;5", "everyWeekSetting": {}}, {}, monday), 5)
                self.assertEqual(ar.free_left(activity, {"jjcChallengeNum": "5;5;5;5;5;5;5"}, {"everyWeekSetting": {}}, monday), 5)

    def test_omitted_response_record_preserves_used_count_from_entry(self):
        from zmxy.tasks import arena as ar
        monday = ts(2026, 10, 5)
        for activity in (ar.ARENA, ar.PET_ARENA):
            info = {"everyWeekSetting": {activity.setting: {"week": {"1": 4}}}}
            resp = {"jjcChallengeNum": "5;5;5;5;5;5;5", "everyWeekSetting": {}}
            self.assertEqual(ar.free_left(activity, resp, info, monday), 1)

    def test_sparse_week_array_uses_zero_only_for_absent_day(self):
        from zmxy.tasks import arena as ar
        monday = ts(2026, 10, 5)
        for week, expected in (([], 5), ([3], 5), ([3, 2], 3), ([3, "bad"], None)):
            resp = {"jjcChallengeNum": "5;5;5;5;5;5;5", "everyWeekSetting": {"arenaSetting": {"week": week}}}
            self.assertEqual(ar.free_left(ar.ARENA, resp, {}, monday), expected)

    def test_malformed_week_container_is_not_replaced_by_empty_default(self):
        from zmxy.tasks import arena as ar
        for value in (None, [], "bad"):
            resp = {"everyWeekSetting": value}
            self.assertIsNone(ar.free_left(ar.ARENA, resp, {"everyWeekSetting": {}}, ts(2026, 10, 5)))

    def test_fresh_week_record_overrides_entry_without_false_fallback(self):
        from zmxy.tasks import arena as ar
        monday = ts(2026, 10, 5)
        info = {"everyWeekSetting": {"arenaSetting": {"week": {"1": 0}}}}
        for setting in ({}, None, [], {"week": "bad"}):
            with self.subTest(setting=setting):
                self.assertIsNone(ar.free_left(ar.ARENA, {"everyWeekSetting": {"arenaSetting": setting}}, info, monday))
        self.assertEqual(ar.free_left(ar.ARENA, {"everyWeekSetting": {"arenaSetting": {"week": {"1": 5}}}}, info, monday), 0)

    def test_normal_empty_week_response_can_complete_free_challenges(self):
        for task_id, prefix in (("arena", self.A), ("pet_arena", self.P)):
            with self.subTest(task_id=task_id):
                response = arena_info(jjcChallengeNum="1;1;1;1;1;1;1", everyWeekSetting={})
                response.pop("arenaSetting")
                response.pop("petArenaSetting")
                conn = self.conn(response, sweep=lambda _: {}, prefix=prefix)
                result = run(task_id, conn, {}, SW)
                self.assertEqual(result.status, "submitted", result.detail)
                self.assertEqual(len(conn.bodies("sweep")), 1)

    def test_unknown_week_blocks_with_specific_reason_and_no_battle(self):
        response = arena_info()
        response.pop("arenaSetting")
        response.pop("petArenaSetting")
        conn = self.conn(response)
        result = run("arena", conn, {}, SW)
        self.assertEqual(result.status, "blocked", result.detail)
        self.assertIn("每周状态", result.detail)
        self.assertEqual(conn.routes(), ["getArenaInfo"])

    def test_sweeps_from_slot_8_down(self):
        conn = self.conn(arena_info(arenaSetting={"week": {}}), sweep=lambda b: {"sweepEnergy": 20})
        with mock.patch("zmxy.state.week_index", lambda now: 1):
            r = run("arena", conn, {}, SW)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.bodies("sweep"), [{"targetId": 8}] * 5)
        self.assertNotIn("beginArenaBattle", conn.routes())

    def test_unsweepable_target_moves_to_next_slot(self):
        def sweep(body):
            return "该对手不能扫荡" if body["targetId"] == 8 else {"sweepEnergy": 20}
        conn = self.conn(arena_info(jjcChallengeNum="1;1;1;1;1;1;1"), sweep=sweep)
        r = run("arena", conn, {}, SW)
        self.assertEqual(conn.bodies("sweep"), [{"targetId": 8}, {"targetId": 7}])
        self.assertEqual(r.status, "submitted")

    def test_unknown_sweep_error_stops_without_retry(self):
        conn = self.conn(arena_info(), sweep=lambda b: "服务器繁忙")
        r = run("arena", conn, {}, SW)
        self.assertEqual(r.status, "blocked")
        self.assertEqual(len(conn.bodies("sweep")), 1)

    def test_no_energy_falls_back_to_manual_slot_8(self):
        conn = self.conn(arena_info(sweepEnergy=0, jjcChallengeNum="2;2;2;2;2;2;2"))
        r = run("arena", conn, {}, SW)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.bodies("sweep"), [])
        self.assertEqual(conn.bodies("getArenaTargetInfo"), [{"targetId": 8}] * 2)
        self.assertEqual(conn.bodies("endArenaBattle"), [{"targetId": 8, "win": 1}] * 2)

    def test_arena_without_slot_8_does_not_fight(self):
        info = arena_info(sweepEnergy=0)
        info["recommend"] = info["recommend"][:3]
        conn = self.conn(info)
        self.assertEqual(run("arena", conn, {}, SW).status, "blocked")
        self.assertNotIn("beginArenaBattle", conn.routes())

    def test_manual_mode_fights_strongest(self):
        info = arena_info(jjcChallengeNum="2;2;2;2;2;2;2")
        for row in info["recommend"]:
            row["p1"] = {"fightPower": 100 * row["rid"] if row["rid"] != 5 else 9999}
        conn = self.conn(info)
        r = run("arena", conn, {}, {"mode": "manual"})
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.bodies("endArenaBattle"), [{"targetId": 5, "win": 1}] * 2)

    def test_manual_without_power_data_fights_slot_1(self):
        info = arena_info(jjcChallengeNum="1;1;1;1;1;1;1")
        info["recommend"] = info["recommend"][:3]
        conn = self.conn(info)
        self.assertEqual(run("arena", conn, {}, {"mode": "manual"}).status, "submitted")
        self.assertEqual(conn.bodies("endArenaBattle"), [{"targetId": 1, "win": 1}])

    def test_bottom_mode_fights_weakest(self):
        info = arena_info(jjcChallengeNum="2;2;2;2;2;2;2")
        for row in info["recommend"]:
            row["p1"] = {"fightPower": 100 * row["rid"] if row["rid"] != 3 else 1}
        conn = self.conn(info)
        r = run("arena", conn, {}, {"mode": "bottom"})
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.bodies("endArenaBattle"), [{"targetId": 3, "win": 1}] * 2)
        self.assertEqual(conn.bodies("sweep"), [])

    def test_bottom_without_power_data_fights_last_slot(self):
        info = arena_info(jjcChallengeNum="1;1;1;1;1;1;1")
        info["recommend"] = info["recommend"][:3]
        conn = self.conn(info)
        self.assertEqual(run("arena", conn, {}, {"mode": "bottom"}).status, "submitted")
        self.assertEqual(conn.bodies("endArenaBattle"), [{"targetId": 3, "win": 1}])

    def test_bottom_and_top_pick_by_pet_arena_power(self):
        from zmxy.tasks import arena
        recs = [{"totalScore": n, "battleScore": 0} for n in (50, 10, 90, 10)]  # 斗宠战力 = totalScore - battleScore
        self.assertEqual(arena.strongest(arena.PET_ARENA, recs), 3)
        self.assertEqual(arena.weakest(arena.PET_ARENA, recs), 4)  # 同战力取靠后的

    def test_target_mode_fights_given_rid_outside_recommend(self):
        for task_id, prefix, detail in (("arena", self.A, "getArenaTargetInfo"), ("pet_arena", self.P, "getArenaUserData")):
            with self.subTest(task_id=task_id):
                conn = self.conn(arena_info(jjcChallengeNum="2;2;2;2;2;2;2"), prefix=prefix,
                                 details={"userData": {"name": "老王", "entityId": "e"}})
                r = run(task_id, conn, {}, {"mode": "target", "target_uid": "1000000002", "target_role": "19"})
                self.assertEqual(r.status, "submitted", r.detail)
                self.assertEqual(conn.bodies(detail), [{"targetId": "1000000002_r19"}] * 2)
                self.assertEqual(conn.bodies("endArenaBattle"), [{"targetId": "1000000002_r19", "win": 1}] * 2)
                self.assertEqual(conn.bodies("sweep"), [])
                self.assertIn("指定对手 老王（1000000002_r19）", r.detail)

    def test_feats_per_battle_are_logged(self):
        info = arena_info(jjcChallengeNum="2;2;2;2;2;2;2", sweepEnergy=4,
                          self={"rid": "9_r0", "index": 0, "p1": {"fightPower": 2000}})
        for row in info["recommend"]:
            row.update(p1={"fightPower": 100 * row["rid"]}, totalScore=1000 * row["rid"])
        base = self.conn(info, sweep=lambda b: {"sweepEnergy": 0, "battleScore": 40})

        def handler(route, body):
            return {"battleScore": 41} if route.endswith("endArenaBattle") else base.handler(route, body)
        conn = Fake(handler)
        r = run("arena", conn, {}, SW)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertIn("功勋 +81；详情：扫荡：功勋 +40，战力 我 2,000 / 对手 800，对手战功 8,000；详情：手打：功勋 +41，战力 我 2,000 / 对手", r.detail)

    def test_target_unavailable_falls_back_to_top_and_is_not_green(self):
        info = arena_info(jjcChallengeNum="2;2;2;2;2;2;2")
        for row in info["recommend"]:
            row["p1"] = {"fightPower": 100 * row["rid"] if row["rid"] != 5 else 9999}
        base = self.conn(info)

        def handler(route, body):
            if route.endswith("getArenaTargetInfo") and body["targetId"] == "1000000003_r0":
                return "获取竞技场信息错误"
            return base.handler(route, body)
        conn = Fake(handler)
        r = run("arena", conn, {}, {"mode": "target", "target_uid": "1000000003", "target_role": "0"})
        self.assertEqual(r.status, "blocked", r.detail)  # 打满了也不显示绿色
        self.assertEqual(conn.bodies("getArenaTargetInfo")[0], {"targetId": "1000000003_r0"})  # 只试一次指定对手
        self.assertEqual(conn.bodies("endArenaBattle"), [{"targetId": 5, "win": 1}] * 2)  # 剩下的按榜首（战力最高的 5 号）
        self.assertIn("挑战 2/2 次", r.detail)
        self.assertRegex(r.detail, r"指定对手打不了（.*获取竞技场信息错误.*），剩下的改打榜首")
        self.assertIn("功勋 +?；", r.detail)  # 服务器没给功勋：不写成 +0
        self.assertNotIn("指定对手 x", r.detail)

    def target_info(self, used=None):
        """2 次免费；5 号战力最高（榜首）。used：可调用，返回服务器今天（星期 1）已用几次。"""
        def info():
            out = arena_info(jjcChallengeNum="2;2;2;2;2;2;2", arenaSetting={"week": {"1": used() if used else 0}})
            for row in out["recommend"]:
                row["p1"] = {"fightPower": 100 * row["rid"] if row["rid"] != 5 else 9999}
            return out
        return info

    TARGET_OPTS = {"mode": "target", "target_uid": "1000000003", "target_role": "0"}

    def test_target_end_rejected_stops_without_falling_back(self):
        """指定对手已开打、结算被拒：这一场可能已扣次数，停下，不改打榜首。"""
        base = self.conn(self.target_info())

        def handler(route, body):
            if route.endswith("endArenaBattle") and body["targetId"] == "1000000003_r0":
                return "结算失败"
            return base.handler(route, body)
        conn = Fake(handler)
        with mock.patch("zmxy.state.week_index", lambda now: 1):
            r = run("arena", conn, {}, self.TARGET_OPTS)
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertEqual(len(conn.bodies("beginArenaBattle")), 1)
        self.assertEqual(conn.bodies("endArenaBattle"), [{"targetId": "1000000003_r0", "win": 1}])
        self.assertIn("第 1 场已开始但结算被拒", r.detail)
        self.assertNotIn("改打榜首", r.detail)

    def test_target_begin_rejected_falls_back_after_the_gap_and_by_server_count(self):
        """指定对手开打被拒：改打榜首，但下一步（隔 10 秒）才打；重读的服务器次数显示被拒那次也扣了，就只打剩下的。"""
        for charged, tops in ((False, 2), (True, 1)):
            with self.subTest(charged=charged):
                begins = []
                base = self.conn(self.target_info(lambda: int(charged and len(begins) > 0)))

                def handler(route, body):
                    if route.endswith("beginArenaBattle"):
                        begins.append(body)
                        if len(begins) == 1:
                            return "不能挑战该对手"
                    return base.handler(route, body)
                conn, waits = Fake(handler), []
                with mock.patch("zmxy.state.week_index", lambda now: 1), \
                        mock.patch("time.sleep", lambda s: waits.append((len(begins), s))):
                    r = run("arena", conn, {}, self.TARGET_OPTS)
                self.assertEqual(r.status, "blocked", r.detail)
                self.assertEqual(len(begins), 1 + tops)
                self.assertEqual(conn.bodies("endArenaBattle"), [{"targetId": 5, "win": 1}] * tops)
                self.assertTrue(any(n == 1 and s > 9 for n, s in waits), waits)  # 被拒之后、打榜首之前隔了 10 秒
                self.assertIn(f"挑战 {tops}/{tops} 次", r.detail)
                self.assertIn("剩下的改打榜首", r.detail)

    def test_target_mode_without_target_or_self_blocks(self):
        for opts, info in (({"mode": "target"}, arena_info()),
                           ({"mode": "target", "target_uid": "12", "target_role": "x"}, arena_info()),
                           ({"mode": "target", "target_uid": "12", "target_role": "3"}, arena_info(self={"rid": "12_r3"}))):
            with self.subTest(opts=opts):
                conn = self.conn(info)
                self.assertEqual(run("arena", conn, {}, opts).status, "blocked")
                self.assertNotIn("beginArenaBattle", conn.routes())

    def test_target_rid_and_summary(self):
        from zmxy.tasks import arena as ar
        self.assertEqual(ar.target_rid({"target_uid": " 0123 ", "target_role": "0"}), "123_r0")
        self.assertIsNone(ar.target_rid({"target_uid": "0", "target_role": "1"}))
        self.assertIsNone(ar.target_rid({"target_uid": "5"}))
        self.assertEqual(ar.target_summary({"target_uid": "5", "target_role": 2}), "5")
        self.assertEqual(ar.target_summary({}), "没填对手")

    def test_modes_are_top_bottom_sweep(self):
        spec = load_tasks()["arena"]
        self.assertEqual(spec.modes, (("target", "指定"), ("manual", "榜首"), ("bottom", "榜尾"), ("sweep", "扫荡")))
        self.assertEqual(load_tasks()["pet_arena"].modes, spec.modes)
        self.assertEqual(spec.default_mode, "sweep")

    def test_pet_arena_registered_fights_slot_1_without_details(self):
        info = arena_info(jjcChallengeNum="1;1;1;1;1;1;1")
        info["recommend"] = info["recommend"][:3]
        info["self"] = {"rank": 5}
        conn = self.conn(info, prefix=self.P)
        r = run("pet_arena", conn, {}, SW)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.bodies("sweep"), [])
        self.assertEqual(conn.bodies("getArenaUserData"), [])  # 推荐里已有 name/entityId
        self.assertEqual(conn.bodies("endArenaBattle"), [{"targetId": 1, "win": 1}])

    def test_pet_arena_empty_list_after_refresh_stops_with_a_reason(self):
        reads = []

        def info():
            got = arena_info(jjcChallengeNum="2;2;2;2;2;2;2")
            got["recommend"] = got["recommend"][:3] if not reads else []  # 打完一场再读：对手列表空了
            got["self"] = {"rank": 5}  # 排名靠前不能扫荡，只能手打
            reads.append(1)
            return got

        conn = self.conn(info, prefix=self.P)
        r = run("pet_arena", conn, {}, SW)
        self.assertNotEqual(r.status, "error", r.detail)
        self.assertIn("没有返回对手列表", r.detail)
        self.assertEqual(conn.bodies("endArenaBattle"), [{"targetId": 1, "win": 1}])

    def test_missing_opponent_fields_do_not_begin(self):
        conn = self.conn(arena_info(sweepEnergy=0), details={"userData": {}})
        info = arena_info(sweepEnergy=0)
        info["recommend"] = [{"rid": i} for i in range(1, 9)]
        conn = self.conn(info, details={"userData": {}})
        self.assertEqual(run("arena", conn, {}, SW).status, "blocked")
        self.assertNotIn("beginArenaBattle", conn.routes())

    def together(self, info, task_id="arena", opts=None, refuse=None):
        """能一起发的连接：打完返回 (结果, 连接)。refuse(路由最后一段, 请求体) 返回文字 = 这一条被拒。"""
        base = self.conn(info, prefix=self.P if task_id == "pet_arena" else self.A)

        def handler(route, body):
            return (refuse(route.rsplit(".", 1)[1], body) if refuse else None) or base.handler(route, body)
        conn = Together(handler)
        return run(task_id, conn, {}, opts or {"mode": "manual"}), conn

    def test_look_begin_and_end_go_together_once_the_opponent_is_known(self):
        """第一次打的对手先单独查资料，再把开打和结算一起发；之后还是这个人，三条一起发。"""
        r, conn = self.together(arena_info(jjcChallengeNum="3;3;3;3;3;3;3"))
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertIn("挑战 3/3 次", r.detail)
        look, begin, end = ("getArenaTargetInfo", {"targetId": 1}), ("beginArenaBattle", {}), ("endArenaBattle", {"targetId": 1, "win": 1})
        self.assertEqual(conn.batches, [[begin, end], [look, begin, end], [look, begin, end]])
        self.assertEqual(conn.routes()[:4], ["getArenaInfo", "getArenaTargetInfo", "beginArenaBattle", "endArenaBattle"])
        self.assertEqual(conn.routes().count("getArenaInfo"), 3)  # 每场之前照样重读对手

    def test_pet_opponent_from_the_list_needs_no_look(self):
        r, conn = self.together(arena_info(jjcChallengeNum="2;2;2;2;2;2;2"), "pet_arena")
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.batches, [[("beginArenaBattle", {}), ("endArenaBattle", {"targetId": 1, "win": 1})]] * 2)

    def test_together_unknown_opponent_is_never_fought(self):
        """查不到资料的人（没报名）：开打没有跟着发出去，不会白扣一次。"""
        r, conn = self.together(self.target_info(), opts=self.TARGET_OPTS,
                                refuse=lambda name, body: "获取竞技场信息错误" if name == "getArenaTargetInfo" and body["targetId"] == "1000000003_r0" else None)
        self.assertIn("剩下的改打榜首", r.detail)
        self.assertEqual({b["targetId"] for b in conn.bodies("endArenaBattle")}, {5})

    def test_together_begin_refused_counts_nothing(self):
        r, conn = self.together(arena_info(), refuse=lambda name, body: "请勿频繁请求" if name in ("beginArenaBattle", "endArenaBattle") else None)
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertIn("手打失败", r.detail)
        self.assertIn("挑战 0/5 次", r.detail)
        self.assertEqual(len(conn.bodies("beginArenaBattle")), 1)

    def test_together_end_refused_stops(self):
        with mock.patch("zmxy.state.week_index", lambda now: 1):
            r, conn = self.together(self.target_info(), opts=self.TARGET_OPTS, refuse=lambda name, body: "结算失败" if name == "endArenaBattle" else None)
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertIn("第 1 场已开始但结算被拒", r.detail)
        self.assertEqual(len(conn.bodies("beginArenaBattle")), 1)

    def test_quota_unknown_or_used_up(self):
        conn = self.conn(arena_info(jjcChallengeNum="x"))
        self.assertEqual(run("arena", conn, {}, SW).status, "blocked")
        used = arena_info(arenaSetting={"week": {str(d): 99 for d in range(7)}})
        self.assertEqual(run("arena", self.conn(used), {}, SW).status, "skipped")
        self.assertEqual(self.conn(used).sent, [])

    def test_manual_mode_fights_slot_1_and_never_sweeps(self):
        conn = self.conn(arena_info(jjcChallengeNum="2;2;2;2;2;2;2"))
        r = run("arena", conn, {}, {"mode": "manual"})
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.bodies("sweep"), [])
        self.assertEqual(conn.bodies("endArenaBattle"), [{"targetId": 1, "win": 1}] * 2)

    def test_no_mode_defaults_to_sweep(self):
        conn = self.conn(arena_info())
        run("arena", conn, {}, {})
        self.assertEqual(conn.bodies("beginArenaBattle"), [])

    def test_arena_and_pet_alternate_when_both_selected(self):
        def handler(route, body):
            name = route.rsplit(".", 1)[1]
            if name == "getArenaInfo":
                return arena_info(jjcChallengeNum="2;2;2;2;2;2;2", sweepEnergy=0)
            if name in ("getArenaTargetInfo", "getArenaUserData"):
                return {"userData": {"name": "x", "entityId": "e"}}
        conn = Fake(handler)
        session = Session(p.ClientConfig(uid=1, username="u"))
        both = ("arena", "pet_arena")
        opts = {"arena": {"mode": "manual"}, "pet_arena": {"mode": "manual"}}
        r1 = run("arena", conn, {}, opts["arena"], tasks=both, all_options=opts, session=session)
        sent_after_arena = len(conn.sent)
        r2 = run("pet_arena", conn, {}, opts["pet_arena"], tasks=both, all_options=opts, session=session)
        self.assertEqual(len(conn.sent), sent_after_arena)  # 斗宠任务不再发包，只回报结果
        self.assertEqual((r1.task, r1.status, r2.task, r2.status), ("arena", "submitted", "pet_arena", "submitted"), (r1.detail, r2.detail))
        begins = [r.split(".")[1] for r, _ in conn.sent if r.endswith("beginArenaBattle")]
        self.assertEqual(begins, ["arenaHandler", "petArenaHandler", "arenaHandler", "petArenaHandler"])

    def test_sweeping_jobs_do_not_alternate(self):
        def handler(route, body):
            name = route.rsplit(".", 1)[1]
            if name == "getArenaInfo":
                return arena_info(jjcChallengeNum="2;2;2;2;2;2;2")
            if name == "sweep":
                return {"sweepEnergy": 20}
        conn = Fake(handler)
        session = Session(p.ClientConfig(uid=1, username="u"))
        both = ("arena", "pet_arena")
        opts = {"arena": SW, "pet_arena": SW}
        run("arena", conn, {}, SW, tasks=both, all_options=opts, session=session)
        sweeps = [r.split(".")[1] for r, _ in conn.sent if r.endswith(".sweep")]
        self.assertEqual(sweeps, ["arenaHandler"] * 2 + ["petArenaHandler"] * 2)

    def test_pair_degrades_when_one_side_has_no_count(self):
        def handler(route, body):
            name = route.rsplit(".", 1)[1]
            if name == "getArenaInfo":
                used = route.startswith(self.P)
                return arena_info(jjcChallengeNum="2;2;2;2;2;2;2", sweepEnergy=0,
                                  **({"petArenaSetting": {"week": {str(d): 9 for d in range(7)}}} if used else {}))
            if name == "getArenaTargetInfo":
                return {"userData": {"name": "x", "entityId": "e"}}
        conn = Fake(handler)
        opts = {"arena": {"mode": "manual"}, "pet_arena": {"mode": "manual"}}
        session = Session(p.ClientConfig(uid=1, username="u"))
        run("arena", conn, {}, opts["arena"], tasks=("arena", "pet_arena"), all_options=opts, session=session)
        r2 = run("pet_arena", conn, {}, opts["pet_arena"], tasks=("arena", "pet_arena"), all_options=opts, session=session)
        self.assertEqual(r2.status, "skipped")
        self.assertEqual(len(conn.bodies("endArenaBattle")), 2)

    def test_end_timeout_is_uncertain(self):
        def handler(route, body):
            if route.endswith("getArenaInfo"):
                return arena_info(sweepEnergy=0)
            if route.endswith("endArenaBattle"):
                raise TimeoutError("t")
            if route.endswith("getArenaTargetInfo"):
                return {"userData": {"name": "x", "entityId": "e"}}
        with self.assertRaises(UncertainOutcome):
            run("arena", Fake(handler), {}, SW)

    def test_stop_halts_before_next_sweep(self):
        stop = threading.Event()
        stop.set()
        conn = self.conn(arena_info(), sweep=lambda b: {"sweepEnergy": 20})
        run("arena", conn, {}, SW, stop=stop)
        self.assertEqual(conn.bodies("sweep"), [])

    def test_sweep_button_rule_follows_client(self):
        from zmxy.tasks import arena as ar
        me = {"index": 0, "p1": {"fightPower": 1000}, "p2": {"fightPower": 5000}}
        self.assertIs(ar.sweepable(ar.ARENA, me, {"p1": {"fightPower": 990}}), True)  # Challenge[1].sweepPower = 0.99
        self.assertIs(ar.sweepable(ar.ARENA, me, {"p1": {"fightPower": 991}}), False)
        self.assertIs(ar.sweepable(ar.ARENA, {**me, "index": 1}, {"index": 1, "p1": {"fightPower": 1}, "p2": {"fightPower": 4950}}), True)  # 双方都看出战的那个角色
        self.assertIsNone(ar.sweepable(ar.ARENA, me, {"rid": 1}))  # 读不到战力：不知道，让服务器判断
        self.assertIsNone(ar.sweepable(ar.ARENA, None, {"p1": {"fightPower": 1}}))
        pets = {"pets": [{"fightPower": 400}, {"fightPower": 300}, {"fightPower": 300}]}
        self.assertIs(ar.sweepable(ar.PET_ARENA, pets, {"totalScore": 900, "battleScore": 100}), True)  # Challenge[2].sweepPower = 0.8
        self.assertIs(ar.sweepable(ar.PET_ARENA, pets, {"totalScore": 901, "battleScore": 100}), False)
        self.assertIsNone(ar.sweepable(ar.PET_ARENA, {"pets": []}, {"totalScore": 1, "battleScore": 0}))

    def test_targets_out_of_sweep_range_are_never_requested(self):
        info = arena_info(jjcChallengeNum="2;2;2;2;2;2;2", self={"p1": {"fightPower": 1000}})
        for row in info["recommend"]:
            row["p1"] = {"fightPower": 500 if row["rid"] == 6 else 2000}
        conn = self.conn(info, sweep=lambda b: {"sweepEnergy": 20})
        r = run("arena", conn, {}, SW)
        self.assertEqual(conn.bodies("sweep"), [{"targetId": 6}] * 2)  # 8、7 号位战力超出范围：不拿去试
        self.assertEqual(r.status, "submitted", r.detail)

    def test_no_target_in_sweep_range_goes_manual_without_asking(self):
        info = arena_info(jjcChallengeNum="1;1;1;1;1;1;1", self={"p1": {"fightPower": 1000}})
        for row in info["recommend"]:
            row["p1"] = {"fightPower": 2000}
        conn = self.conn(info)
        r = run("arena", conn, {}, SW)
        self.assertEqual(conn.bodies("sweep"), [])
        self.assertEqual(conn.bodies("endArenaBattle"), [{"targetId": 8, "win": 1}])
        self.assertIn("手打 1：对手战力都超出扫荡范围", r.detail)

    def test_energy_running_out_switches_to_manual_cooldown(self):
        from zmxy.tasks import arena as ar
        conn = self.conn(arena_info(sweepEnergy=4, jjcChallengeNum="3;3;3;3;3;3;3"), sweep=lambda b: {})
        session = new_session(conn, {}, now=ts(2026, 10, 1))
        session.bind(load_tasks()["arena"])
        shown = []
        job = ar.Job(TaskContext(session, SW, report=shown.append), ar.ARENA, {"mode": "sweep"})
        job.begin()
        self.assertTrue(job.step())  # 扫一次，能量用完
        self.assertEqual((job.swept, job.can_sweep, job.ready_at() - job.last), (1, True, ar.SWEEP_GAP))
        self.assertTrue(job.step())  # 这一步只是改成手打，不发包
        self.assertEqual((len(conn.sent), job.can_sweep, job.ready_at() - job.last), (2, False, ar.CHALLENGE_GAP))
        self.assertTrue(job.step())
        self.assertFalse(job.step())
        self.assertEqual((job.swept, job.fought), (1, 2))
        self.assertIn("扫荡 1，手打 2：扫荡能量不足", job.result.detail)
        self.assertEqual([(r.status, r.detail) for r in shown[:-1]],  # 每做完一次就更新自己那一行，不落后一次
                         [("progress", f"竞技场 {n}/3") for n in (0, 1, 2)])
        self.assertIs(shown[-1], job.result)


@mock.patch("time.sleep", lambda s: None)
class ArenaInterleaveTests(unittest.TestCase):
    """竞技场/斗宠手打的冷却穿插在其他任务的请求之间（完整 run_account 流程）。"""

    class LoginSession(Session):
        conn = None

        def __enter__(self):
            self._conn, self.info = self.conn, {}
            self._link = login.Link(self.conn, self.config, [{"index": 0}], {"time": ts(2026, 10, 1)})
            return self

        def __exit__(self, *exc):
            self._conn = self._link = None

    def flow(self, tasks, opts, other_requests=4, jjc="3;3;3;3;3;3;3", gaps=True, after=None, stop=None, account_profile=None):
        def handler(route, body):
            name = route.rsplit(".", 1)[1]
            if name == "getArenaInfo":
                return arena_info(jjcChallengeNum=jjc, sweepEnergy=0)
            if name in ("getArenaTargetInfo", "getArenaUserData"):
                return {"userData": {"name": "x", "entityId": "e"}}
        conn = Fake(handler)
        order = []

        def other(ctx):
            for _ in range(other_requests):
                ctx.request("x.y", {})
                order.append(len([r for r, _ in conn.sent if r.endswith("endArenaBattle")]))
            if after:
                after()
            return core.TaskResult("other", "submitted", "ok")
        registry = {**load_tasks(), "other": core.TaskSpec("other", "other", other, reads=frozenset({"x.y"}))}

        class S(self.LoginSession):
            pass
        S.conn = conn
        acc = core.Account("a", p.ClientConfig(uid=1, username="u"), tasks, options=opts, account_profile=account_profile or {})
        patches = [mock.patch("zmxy.session.Session", S), mock.patch("zmxy.taskdef.load_tasks", return_value=registry)]
        if gaps:  # 去掉冷却，只看穿插顺序
            patches += [mock.patch("zmxy.tasks.arena.CHALLENGE_GAP", 0.0)]
        for pt in patches:
            pt.start()
            self.addCleanup(pt.stop)
        emitted = []
        out = core.run_account(acc, stop=stop, emit=lambda n, r: emitted.append(r))
        self.emitted = emitted
        return conn, out, order

    def test_fights_happen_between_other_tasks_requests(self):
        conn, out, order = self.flow(("other", "arena"), {"arena": {"mode": "manual"}})
        self.assertEqual(len(conn.bodies("endArenaBattle")), 3)
        self.assertTrue(any(n > 0 for n in order[:-1]), order)  # 其他任务还没发完请求时就已经打过了
        rows = [r for r in out if r.task == "arena"]
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0].status, "submitted")
        self.assertIn("挑战 3/3", rows[0].detail)

    def test_placeholder_row_is_shown_as_progress_and_replaced_by_final_result(self):
        conn, out, order = self.flow(("other", "arena"), {"arena": {"mode": "manual"}})
        rows = [r for r in self.emitted if r.task == "arena"]
        statuses = [r.status for r in rows]
        self.assertEqual(set(statuses), {"progress", "submitted"}, statuses)  # 占位不再显示成“跳过”
        first = statuses.index("submitted")
        self.assertEqual(set(statuses[first:]), {"submitted"}, statuses)  # 显示成已完成后不再退回“进行中”
        self.assertIn("挑战 3/3", rows[first].detail)
        last_other = max(i for i, r in enumerate(self.emitted) if r.task == "other")
        self.assertLess(self.emitted.index(rows[first]), last_other)  # 打满当场显示已完成，不等其他任务做完
        self.assertEqual((rows[-1].status, "手打穿插" in rows[-1].detail), ("submitted", False))  # 最终结果整个替换占位文字
        self.assertEqual(sum(r.task == "arena" and r.status == "submitted" for r in self.emitted), 1)
        self.assertFalse(any(r.pending for r in out))

    def test_progress_row_is_updated_after_each_fight(self):
        self.flow(("other", "arena"), {"arena": {"mode": "manual"}})
        shown = [r.detail for r in self.emitted if r.task == "arena" and r.status == "progress"]
        steps = [d for i, d in enumerate(shown) if i == 0 or d != shown[i - 1]]  # 本体的占位行会把当前进度再写一遍
        self.assertEqual(steps, ["竞技场 0/3", "竞技场 1/3", "竞技场 2/3"])  # 打完一次就更新，不落后一次

    def test_finished_arena_keeps_its_result_when_stopped_afterwards(self):
        stop = threading.Event()
        for tasks in (("arena", "other"), ("other", "arena")):  # 停止时竞技场的本体已经给过占位行 / 还没轮到
            stop.clear()
            conn, out, order = self.flow(tasks, {"arena": {"mode": "manual"}}, after=stop.set, stop=stop)
            self.assertEqual(order[-1], 3)  # 停止前已经穿插着打满
            rows = [(r.status, r.detail) for r in out if r.task == "arena"]
            self.assertEqual([st for st, _ in rows], ["submitted"], (tasks, rows))
            self.assertIn("挑战 3/3", rows[0][1])
            last = [r for r in self.emitted if r.task == "arena"][-1]
            self.assertEqual(last.status, "submitted", tasks)  # 界面上也不会退回“跳过 / 未执行完”
            self.assertEqual(sum(r.task == "arena" and r.status == "submitted" for r in self.emitted), 1)

    def test_unfinished_arena_is_settled_as_not_done_when_stopped(self):
        stop = threading.Event()
        conn, out, order = self.flow(("arena", "other"), {"arena": {"mode": "manual"}}, other_requests=1, gaps=False, after=stop.set, stop=stop)
        rows = [(r.status, r.detail) for r in out if r.task == "arena"]
        self.assertEqual([st for st, _ in rows], ["skipped"], rows)
        self.assertIn("未执行完", rows[0][1])

    def test_cooldown_is_respected_and_finale_drains_the_rest(self):
        conn, out, order = self.flow(("other", "arena"), {"arena": {"mode": "manual"}}, other_requests=6, gaps=False)
        self.assertEqual(max(order), 1)  # 冷却 10 秒没到：别的任务发请求期间最多打一次
        self.assertEqual(len(conn.bodies("endArenaBattle")), 3)  # 剩下的在收尾里打完
        self.assertEqual([r.status for r in out if r.task == "arena"], ["submitted"])
        self.assertEqual(sum(r.task == "arena" and r.status == "submitted" for r in self.emitted), 1)

    def test_arena_and_pet_interleave_independently(self):
        opts = {"arena": {"mode": "manual"}, "pet_arena": {"mode": "manual"}}
        conn, out, order = self.flow(("arena", "other", "pet_arena"), opts, jjc="2;2;2;2;2;2;2")
        begins = [r.split(".")[1] for r, _ in conn.sent if r.endswith("beginArenaBattle")]
        self.assertEqual(sorted(begins), ["arenaHandler"] * 2 + ["petArenaHandler"] * 2)
        self.assertEqual({r.task: r.status for r in out}, {"arena": "submitted", "pet_arena": "submitted", "other": "submitted"})
        for task_id in ("arena", "pet_arena"):
            self.assertEqual(sum(r.task == task_id and r.status == "submitted" for r in self.emitted), 1)

    def test_both_arena_finals_are_emitted_once_with_saved_account_profile(self):
        opts = {"arena": {"mode": "manual"}, "pet_arena": {"mode": "manual"}}
        conn, out, _ = self.flow(("arena", "other", "pet_arena"), opts,
                                 jjc="5;5;5;5;5;5;5", account_profile={"saved_marker": True})
        for task_id, handler in (("arena", "arenaHandler"), ("pet_arena", "petArenaHandler")):
            self.assertEqual(sum(route == f"scene.{handler}.endArenaBattle" for route, _ in conn.sent), 5)
            finals = [r for r in self.emitted if r.task == task_id and r.status == "submitted"]
            self.assertEqual(len(finals), 1, finals)

    def test_used_up_arena_is_reported_by_prelude_and_never_pumped(self):
        conn, out, order = self.flow(("other", "arena"), {"arena": {"mode": "manual"}}, jjc="0;0;0;0;0;0;0")
        self.assertEqual(conn.bodies("beginArenaBattle"), [])
        self.assertEqual([(r.task, r.status) for r in out if r.task == "arena"], [("arena", "skipped")])


class ArenaBagFullTests(unittest.TestCase):
    def test_bag_full_while_interleaved_is_not_charged_to_host_task(self):
        """竞技场穿插在别的任务里打时碰到背包满：记在竞技场自己的结果里，宿主任务的 bag_full 原样还回去。"""
        sched = arena.Scheduler.__new__(arena.Scheduler)
        sched.session = mock.Mock(bag_full=False)
        job = mock.Mock(live=True, ready_at=lambda: 0.0)
        job.ctx.winding = job.ctx.stopped = False
        sched.jobs = {"arena": job}

        def step(j):
            sched.session.bag_full = True

        with mock.patch.object(sched, "run_step", side_effect=step):
            sched.tick()
        self.assertFalse(sched.session.bag_full)


if __name__ == "__main__":
    unittest.main()
