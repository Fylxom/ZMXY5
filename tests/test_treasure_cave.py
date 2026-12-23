"""藏宝洞：挑战、打完顺带领仙魄（领取时间来源、缺失记录）。全部离线。"""

import unittest
from unittest import mock

from tests.support import all_unlocked, Fake, FakeConn, new_session, run
from zmxy import core, login, protocol as p
from zmxy.core import load_tasks, UncertainOutcome
from zmxy.tasks import treasure_cave as ff

setUpModule, tearDownModule = all_unlocked()  # 这里不关心关卡解锁


@mock.patch("zmxy.tasks.treasure_cave.claim_fairy", lambda ctx: core.TaskResult("treasure_cave", core.SKIPPED, "仙魄尚未满一小时可领"))
class TreasureCaveTests(unittest.TestCase):
    """挑战本身；打完顺带领仙魄见 TreasureCaveFairyTests、FairyClaimTests。"""
    RECS = {"recommend": [{"entityId": "a"}, {"entityId": "b"}, {"entityId": "c"}]}

    def conn(self):
        return Fake(lambda route, body: self.RECS if route.endswith("getRecommend") else None)

    def test_challenges_middle_card_until_cap(self):
        conn = self.conn()
        r = run("treasure_cave", conn, {"everyDaySetting": {"landformChallengeCnt": 3}})
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.bodies("beginBattle"), [{"entityId": "b"}] * 2)  # 上限 5，已用 3
        self.assertEqual(conn.bodies("endBattle"), [{"entityId": "b", "win": 1}] * 2)

    def test_used_up_or_unknown_sends_nothing(self):
        conn = self.conn()
        self.assertEqual(run("treasure_cave", conn, {"everyDaySetting": {"landformChallengeCnt": 5}}).status, "skipped")
        self.assertEqual(run("treasure_cave", conn, {}).status, "blocked")
        self.assertEqual(run("treasure_cave", conn, {"everyDaySetting": {"landformChallengeCnt": "x"}}).status, "blocked")
        self.assertEqual(conn.sent, [])

    def test_missing_recommendation_blocks_without_battle(self):
        conn = Fake(lambda route, body: {"recommend": [{"entityId": "a"}]} if route.endswith("getRecommend") else None)
        r = run("treasure_cave", conn, {"everyDaySetting": {}})
        self.assertEqual(r.status, "blocked")
        self.assertNotIn("beginBattle", conn.routes())

    def test_begin_rejected_is_not_retried(self):
        def handler(route, body):
            if route.endswith("getRecommend"):
                return self.RECS
            if route.endswith("beginBattle"):
                return "次数不足"
        conn = Fake(handler)
        r = run("treasure_cave", conn, {"everyDaySetting": {}})
        self.assertEqual(r.status, "blocked")
        self.assertEqual(conn.routes().count("beginBattle"), 1)
        self.assertNotIn("endBattle", conn.routes())

    def test_end_timeout_is_uncertain(self):
        def handler(route, body):
            if route.endswith("getRecommend"):
                return self.RECS
            if route.endswith("endBattle"):
                raise TimeoutError("t")
        with self.assertRaises(UncertainOutcome):
            run("treasure_cave", Fake(handler), {"everyDaySetting": {}})

    TARGET = {"mode": "target", "target_uid": "1000000001", "target_role": "3"}

    def target_conn(self, published):
        def handler(route, body):
            if route.endswith("getRecommend"):
                return self.RECS
            if route.endswith("getPublishLandform") and body.get("rid") == "1000000001_r3":
                return published
        return Fake(handler)

    def test_target_mode_fights_highest_star_cave(self):
        conn = self.target_conn({"data": [
            {"entityId": "1000000001_r3_1", "userdata": {"defensiveLevel": 6, "username": "测试玩家"}},
            {"entityId": "1000000001_r3_2", "userdata": {"defensiveLevel": 8, "username": "测试玩家"}}]})
        r = run("treasure_cave", conn, {"everyDaySetting": {"landformChallengeCnt": 3}}, self.TARGET)
        self.assertEqual(conn.bodies("beginBattle"), [{"entityId": "1000000001_r3_2"}] * 2)
        self.assertNotIn("getRecommend", conn.routes())
        self.assertIn("指定洞府 测试玩家（1000000001_r3）", r.detail)
        self.assertNotEqual(r.status, "blocked", r.detail)

    def mix(self, conn):
        mixed = []
        conn.request_mixed = lambda items: mixed.append([q.rsplit(".", 1)[1] for q, _ in items]) or [conn.request(*i) for i in items]
        return mixed

    def test_battle_goes_together_with_next_lookup(self):
        """2026-12-23 真机验证过：开打、结算、读下一场对手一起发；最后一场不多读。指定的先打一场，剩下的一起打，对手只查一次。"""
        target = self.target_conn({"data": [{"entityId": "x", "userdata": {"defensiveLevel": 1}}]})
        pair = ["beginBattle", "endBattle"]
        for conn, options, entity, batches in ((self.conn(), {}, "b", [pair + ["getRecommend"]] * 2 + [pair]), (target, self.TARGET, "x", [pair, pair * 2])):
            mixed = self.mix(conn)
            r = run("treasure_cave", conn, {"everyDaySetting": {"landformChallengeCnt": 2}}, options)
            self.assertNotEqual(r.status, "blocked", r.detail)
            self.assertEqual(mixed, batches)
            self.assertEqual(conn.bodies("beginBattle"), [{"entityId": entity}] * 3)
            self.assertIn("挑战 3 次", r.detail)
        self.assertEqual(target.routes().count("getPublishLandform"), 1)

    def together(self, used, bad):
        """指定的 5 场，服务器会数已用次数；bad(第几次开打, 哪一步) = 这一步被拒的说明。返回 (连接, 结果)。"""
        count = {"used": used, "begun": 0}

        def handler(route, body):
            step = route.rsplit(".", 1)[1]
            if step == "getPublishLandform":
                return {"data": [{"entityId": "x", "userdata": {"defensiveLevel": 1}}]}
            if step == "getRecommend":
                return self.RECS
            if step in ("beginBattle", "endBattle"):
                count["begun"] += step == "beginBattle"
                why = bad(count["begun"], step) if body["entityId"] == "x" else None
                count["used"] += step == "beginBattle" and not why
                return why
            if route == p.ROUTE_ENTER:
                return {"info": {"everyDaySetting": {"landformChallengeCnt": count["used"]}}}
        conn = Fake(handler)
        self.mix(conn)
        return conn, run("treasure_cave", conn, {"everyDaySetting": {"landformChallengeCnt": used}}, self.TARGET)

    def test_target_refused_midway_fights_the_rest_from_recommend(self):
        """一起打的 4 场里后 2 场开打被拒：重新登录看还剩几次，剩下的 2 次改打推荐，总共打成 5 场。"""
        conn, r = self.together(0, lambda n, step: "洞府已收回" if n > 3 else None)
        self.assertEqual([b["entityId"] for b in conn.bodies("beginBattle")], ["x"] * 5 + ["b"] * 2)
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertIn("挑战 5 次", r.detail)
        self.assertIn("洞府已收回", r.detail)

    def test_target_unsettled_midway_stops(self):
        """一起打的里面有一场结算被拒：别的照实计数，停下，不再改打推荐。"""
        conn, r = self.together(0, lambda n, step: "不行" if n == 3 and step == "endBattle" else None)
        self.assertEqual((r.status, len(conn.bodies("beginBattle"))), ("blocked", 5), r.detail)
        self.assertIn("挑战 4 次", r.detail)
        self.assertIn("第 3 场已开始但结算被拒", r.detail)
        self.assertNotIn("getRecommend", conn.routes())

    def test_rejected_battle_sent_together_is_not_resent(self):
        for bad, text in (("beginBattle", "第 1 次未完成"), ("endBattle", "已开始但结算被拒")):
            conn = Fake(lambda route, body, b=bad: self.RECS if route.endswith("getRecommend") else
                        "不行" if route.endswith(b) or b == "beginBattle" and route.endswith("endBattle") else None)
            self.mix(conn)
            r = run("treasure_cave", conn, {"everyDaySetting": {}})
            self.assertEqual((r.status, conn.routes().count("beginBattle"), conn.routes().count("endBattle")), ("blocked", 1, 1))
            self.assertIn(text, r.detail)

    def test_target_begin_rejected_together_falls_back_without_extra_battles(self):
        conn = self.target_conn({"data": [{"entityId": "x", "userdata": {"defensiveLevel": 1}}]})
        inner = conn.handler
        conn.handler = lambda route, body: "打不了" if body.get("entityId") == "x" else inner(route, body)
        self.mix(conn)
        r = run("treasure_cave", conn, {"everyDaySetting": {"landformChallengeCnt": 2}}, self.TARGET)
        self.assertEqual(r.status, "blocked")
        self.assertEqual([b["entityId"] for b in conn.bodies("beginBattle")], ["x", "b", "b"])  # 一共 3 次，被拒那次不退
        self.assertIn("剩下的改打推荐", r.detail)

    def test_target_not_published_falls_back_to_recommend_and_is_not_green(self):
        conn = self.target_conn({"data": []})
        r = run("treasure_cave", conn, {"everyDaySetting": {"landformChallengeCnt": 3}}, self.TARGET)
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertEqual(conn.bodies("beginBattle"), [{"entityId": "b"}] * 2)  # 剩下的按推荐中间那个
        self.assertIn("指定洞府打不了（对方没有发布洞府），剩下的改打推荐", r.detail)
        self.assertIn("挑战 2 次", r.detail)

    def target_refusing(self, step):
        """指定洞府已发布，但 step（beginBattle / endBattle）打对方的洞时被拒。"""
        published = {"data": [{"entityId": "1000000001_r3_1", "userdata": {"defensiveLevel": 6}}]}

        def handler(route, body):
            if route.endswith("getRecommend"):
                return self.RECS
            if route.endswith("getPublishLandform"):
                return published
            if route.endswith(step) and body["entityId"] == "1000000001_r3_1":
                return "该洞府不能挑战"
        return Fake(handler)

    def test_target_begin_rejected_falls_back_without_opening_extra_battles(self):
        """剩 3 次：打指定洞府开打被拒 → 改打推荐，但推荐只打剩下的 2 次（被拒的那次照样占着），总共开打 3 次，不是 4 次。"""
        conn = self.target_refusing("beginBattle")
        r = run("treasure_cave", conn, {"everyDaySetting": {"landformChallengeCnt": 2}}, self.TARGET)
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertEqual(conn.bodies("beginBattle"), [{"entityId": "1000000001_r3_1"}] + [{"entityId": "b"}] * 2)
        self.assertEqual(conn.bodies("endBattle"), [{"entityId": "b", "win": 1}] * 2)
        self.assertIn("挑战 2 次", r.detail)
        self.assertIn("剩下的改打推荐", r.detail)

    def test_target_end_rejected_stops_instead_of_falling_back(self):
        """指定洞府已开打、结算被拒：这一场可能已扣次数，停下，不再改打推荐开新战斗。"""
        conn = self.target_refusing("endBattle")
        r = run("treasure_cave", conn, {"everyDaySetting": {"landformChallengeCnt": 2}}, self.TARGET)
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertEqual(len(conn.bodies("beginBattle")), 1)
        self.assertEqual(len(conn.bodies("endBattle")), 1)
        self.assertNotIn("getRecommend", conn.routes())
        self.assertIn("第 1 场已开始但结算被拒", r.detail)
        self.assertNotIn("改打推荐", r.detail)

    def test_target_mode_without_target_blocks(self):
        conn = self.conn()
        r = run("treasure_cave", conn, {"everyDaySetting": {}}, {"mode": "target", "target_uid": "5"})
        self.assertEqual(r.status, "blocked")
        self.assertNotIn("beginBattle", conn.routes())

    def test_modes(self):
        spec = load_tasks()["treasure_cave"]
        self.assertEqual(spec.modes, (("target", "指定"), ("recommend", "推荐")))
        self.assertEqual(spec.default_mode, "recommend")


class TreasureCaveFairyTests(unittest.TestCase):
    """藏宝洞打完顺带领仙魄：次数用完也领；领取被阻止时整体报阻止、挑战结果照写；挑战结果未知就不领。"""
    RECS = TreasureCaveTests.RECS

    def claim(self, status, detail="仙魄"):
        calls = []

        def fake(ctx):
            calls.append(ctx)
            return core.TaskResult("treasure_cave", status, detail)
        return calls, mock.patch("zmxy.tasks.treasure_cave.claim_fairy", fake)

    def test_claims_after_challenges(self):
        calls, patch = self.claim(core.SUBMITTED, "已领取 1 个藏宝洞的仙魄")
        conn = Fake(lambda route, body: self.RECS if route.endswith("getRecommend") else None)
        with patch:
            r = run("treasure_cave", conn, {"everyDaySetting": {"landformChallengeCnt": 4}})
        self.assertEqual((r.status, len(calls)), ("submitted", 1))
        self.assertIn("挑战 1 次", r.detail)
        self.assertIn("已领取 1 个藏宝洞的仙魄", r.detail)

    def test_used_up_still_claims(self):
        for claimed, expected in ((core.SUBMITTED, "submitted"), (core.SKIPPED, "skipped"), (core.BLOCKED, "blocked")):
            calls, patch = self.claim(claimed)
            with self.subTest(claimed=claimed), patch:
                r = run("treasure_cave", Fake(), {"everyDaySetting": {"landformChallengeCnt": 5}})
                self.assertEqual((r.status, len(calls)), (expected, 1))
                self.assertIn("免费次数已用完", r.detail)

    def test_unknown_count_blocks_but_still_claims(self):
        calls, patch = self.claim(core.SUBMITTED)
        with patch:
            r = run("treasure_cave", Fake(), {})
        self.assertEqual((r.status, len(calls)), ("blocked", 1))

    def test_uncertain_challenge_does_not_claim(self):
        def handler(route, body):
            if route.endswith("getRecommend"):
                return self.RECS
            if route.endswith("endBattle"):
                raise TimeoutError("t")
        calls, patch = self.claim(core.SUBMITTED)
        with patch, self.assertRaises(UncertainOutcome):
            run("treasure_cave", Fake(handler), {"everyDaySetting": {}})
        self.assertEqual(calls, [])

    def test_routes_moved_from_shop(self):
        from zmxy.tasks import fairy_flag_shop as ff, treasure_cave as tc
        specs = load_tasks()
        self.assertIn(tc.R_REWARD, specs[tc.ID].writes)
        self.assertIn(tc.R_PUBLISHED, specs[tc.ID].reads)
        self.assertFalse({tc.R_REWARD, tc.R_PUBLISHED} & (specs[ff.ID].reads | specs[ff.ID].writes))


NOW = 1800000000


class FairyClaimTests(unittest.TestCase):
    def claim(self, entry, history=True, rows=None):
        info = {'landformPublish': {'1': {'time': (NOW-7200)*1000}}} if history is True else (
            {} if history is None else {'landformPublish': history})
        conn = FakeConn({ff.R_PUBLISHED: {'data': rows if rows is not None else [{'id': 1, 'entityId': 'cave-1'}]},
                         ff.R_REWARD: {'give': [{'subType': 'fairyMoney', 'count': 10}]}})
        session = new_session(conn, info, entry=entry, records=[{'index': 0, '_id': 'record-1'}], username='offline')
        session.bind(core.load_tasks()[ff.ID])
        with mock.patch.object(session, 'refresh', return_value=info):
            result = ff.claim_fairy(core.TaskContext(session, {}))
        return result, conn

    def test_no_published_cave_does_not_read_state(self):
        info = {'landformPublish': {}}
        conn = FakeConn({ff.R_PUBLISHED: {'data': []}})
        session = new_session(conn, info, entry={'time': NOW}, records=[{'index': 0, '_id': 'record-1'}], username='offline')
        session.bind(core.load_tasks()[ff.ID])
        with mock.patch.object(session, 'refresh', side_effect=AssertionError('没洞不该读状态')):
            r = ff.claim_fairy(core.TaskContext(session, {}))
        self.assertEqual(r.status, core.SKIPPED, r.detail)

    def test_rereads_the_record_only_after_claiming_in_this_login(self):
        info = {'landformPublish': {'1': {'time': (NOW-7200)*1000}}}
        for claimed in (False, True):
            conn = FakeConn({ff.R_PUBLISHED: {'data': [{'id': 1, 'entityId': 'cave-1'}]},
                             ff.R_REWARD: {'give': [{'subType': 'fairyMoney', 'count': 10}]}})
            session = new_session(conn, info, entry={'time': NOW}, records=[{'index': 0, '_id': 'record-1'}], username='offline')
            session.bind(core.load_tasks()[ff.ID])
            if claimed:
                session._sent.add(ff.R_REWARD)
            with self.subTest(claimed=claimed), mock.patch.object(session, 'refresh', return_value=info) as refresh:
                r = ff.claim_fairy(core.TaskContext(session, {}))
                self.assertEqual((r.status, refresh.call_count), (core.SUBMITTED, int(claimed)), r.detail)

    def test_nested_server_time_is_accepted(self):
        r, conn = self.claim({'data': {'serverTime': NOW*1000}})
        self.assertEqual(r.status, core.SUBMITTED, r.detail)
        self.assertEqual(conn.bodies(ff.R_REWARD)[0]['entityId'], 'cave-1')

    def test_top_level_time_still_works(self):
        r, conn = self.claim({'time': NOW})
        self.assertEqual(r.status, core.SUBMITTED, r.detail)
        self.assertEqual(len(conn.bodies(ff.R_REWARD)), 1)

    def test_client_info_server_time_works_even_with_history_time_first(self):
        r, conn = self.claim({'info': {'landformPublish': {'9': {'time': 1000}},
                                      'serverTime': NOW*1000}})
        self.assertEqual(r.status, core.SUBMITTED, r.detail)
        self.assertEqual(len(conn.bodies(ff.R_REWARD)), 1)

    def test_invalid_client_server_time_never_uses_history_time(self):
        for value in (None, '', 'bad', 0, -1, True):
            with self.subTest(value=value):
                r, conn = self.claim({'info': {'serverTime': value,
                                              'landformPublish': {'9': {'time': NOW*1000}}}})
                self.assertEqual(r.status, core.BLOCKED, r.detail)
                self.assertNotIn(ff.R_REWARD, conn.routes())

    def test_verified_clock_advances_with_monotonic_elapsed(self):
        session = core.Session(p.ClientConfig(uid=1, username='offline'))
        session._link = login.Link(None, session.config, [], {'info': {'serverTime': NOW*1000}}, at=100)
        with mock.patch.object(ff.time, 'monotonic', return_value=3700):
            self.assertEqual(ff.server_clock(core.TaskContext(session, {})), NOW + 3600)

    def test_missing_history_reports_exact_field_and_never_claims(self):
        r, conn = self.claim({'time': NOW}, history=None)
        self.assertEqual(r.status, core.BLOCKED)
        self.assertIn('landformPublish', r.detail)
        self.assertNotIn(ff.R_REWARD, conn.routes())

    def test_missing_time_does_not_fall_back_to_local_clock(self):
        r, conn = self.claim({})
        self.assertEqual(r.status, core.BLOCKED)
        self.assertIn('服务器时间', r.detail)
        self.assertNotIn(ff.R_REWARD, conn.routes())

    def test_role_history_time_cannot_be_used_as_server_clock(self):
        r, conn = self.claim({'info': {'landformPublish': {'9': {'time': NOW*1000}}}})
        self.assertEqual(r.status, core.BLOCKED)
        self.assertIn('服务器时间', r.detail)
        self.assertNotIn(ff.R_REWARD, conn.routes())

    def test_recent_reward_resets_one_hour_wait(self):
        r, conn = self.claim({'time': NOW}, history={'1': {'time': (NOW-7200)*1000,
                                                                  'rewardTime': (NOW-10)*1000}})
        self.assertEqual(r.status, core.SKIPPED, r.detail)
        self.assertNotIn(ff.R_REWARD, conn.routes())

    def test_unknown_booth_history_is_not_treated_as_zero(self):
        r, conn = self.claim({'time': NOW}, history={})
        self.assertEqual(r.status, core.BLOCKED)
        self.assertNotIn(ff.R_REWARD, conn.routes())

    def test_exact_hour_boundary_can_claim(self):
        r, conn = self.claim({'time': NOW}, history={'1': {'time': (NOW-3600)*1000}})
        self.assertEqual(r.status, core.SUBMITTED, r.detail)

    def test_empty_published_list_does_not_need_history_or_claim(self):
        r, conn = self.claim({}, history=None, rows=[])
        self.assertEqual(r.status, core.SKIPPED)
        self.assertNotIn(ff.R_REWARD, conn.routes())


if __name__ == "__main__":
    unittest.main()
