"""灵宠乱斗。全部离线。推送用脚本化的假连接。"""

import threading
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

from tests.support import run, Scripted, tick, with_rows
from zmxy import protocol as p, servertime
from zmxy.core import Session, stop_after
from zmxy.tasks import pet_brawl

OPEN = int(datetime(2026, 10, 3, 12, 30, tzinfo=servertime.CN).timestamp())   # 周六中午：两个玩法都开放

CLOSED = int(datetime(2026, 10, 3, 16, 0, tzinfo=servertime.CN).timestamp())


def setUpModule():  # 不联网：线上版本固定成和本地表一样（灵宠宝石周）
    from zmxy import online
    patcher = mock.patch.dict(online._current, {"cg": online.DEFAULT_CG, "live": True, "at": 1e12}, clear=True)
    patcher.start()
    other = mock.patch.object(Session, "record_id", new_callable=mock.PropertyMock, return_value="r1")
    other.start()
    unittest.addModuleCleanup(other.stop)
    unittest.addModuleCleanup(patcher.stop)
    no_download = mock.patch("zmxy.online.fetch_file", lambda url: None)  # 线上数据表包下载不到 → 走推算
    no_download.start()
    unittest.addModuleCleanup(no_download.stop)


class PetBrawlTests(unittest.TestCase):
    CAP = pet_brawl.cap_of()
    # v4831 表里这几个宝符的 effect_type
    FULU = {"270000032": {"name": "换汤不换药", "effect_type": 4}, "270000031": {"name": "我菜你也菜", "effect_type": 3},
            "270000034": {"name": "克制", "effect_type": 6}, "260000003": {"name": "天赋", "effect_type": 1}}
    # v4850 加的人机局那一行（layerId "-1"）和一个普通关
    PVE = {"1000": {"id": 1000, "name": "PVP人机", "layerId": "-1"}, "2200101": {"id": 2200101, "layerId": "1"}}

    def setUp(self):
        patch = with_rows(PetBattleFuLu=self.FULU, PetBattleDungeonPve=self.PVE)
        patch.start()
        self.addCleanup(patch.stop)

    def info(self, got=0):
        return {"uid": 7, "everyDaySetting": {"addPetPvpM": got}}

    def test_cap_comes_from_the_table(self):
        self.assertEqual(self.CAP, 20)

    def test_already_at_cap_skips(self):
        conn = Scripted()
        r = run("pet_brawl", conn, self.info(self.CAP), now=OPEN)
        self.assertEqual(r.status, "skipped")
        self.assertEqual(conn.sent, [])

    def test_coins_filled_earlier_in_same_login_are_reread_before_matching(self):
        """同一次登录前面的任务把乱斗币拿满了：开打前重读最新数据，不再多匹配一场。"""
        conn = Scripted()
        with mock.patch.object(Session, "live", new_callable=mock.PropertyMock, return_value=True), \
                mock.patch.object(Session, "refresh", return_value=self.info(self.CAP)) as refresh:
            r = run("pet_brawl", conn, self.info(0), now=OPEN)
        refresh.assert_called_once()
        self.assertEqual(r.status, "skipped", r.detail)
        self.assertEqual(conn.sent, [])

    def test_outside_open_hours_does_nothing(self):
        conn = Scripted()
        r = run("pet_brawl", conn, self.info(), now=CLOSED)
        self.assertEqual(r.status, "skipped")
        self.assertEqual(conn.sent, [])

    def test_afk_match_reports_ready_and_loading_then_stops_at_cap(self):
        conn = Scripted(script=[
            ("onPrepareCreateOnlineCopy", {"dungeonId": 2000101, "roomId": "0$1"}),
            ("onPetPvpBtlChangeState", {"btlStage": 0}),
            ("onPetPvpBtlChangeState", {"btlStage": 1}),
            ("onPetPvpBtlChangeState", {"btlStage": 2, "session": 1, "players": [{"uid": "9"}, {"uid": "7"}]}),
            ("onPetPVPFinish", {"addPetBtlM": 20, "everyDaySetting": {"addPetPvpM": self.CAP}})])
        with mock.patch("zmxy.tasks.pet_brawl.LOAD_DELAY", 0.0), mock.patch("zmxy.tasks.pet_brawl.FIGHT_DELAY", 0.0):
            r = run("pet_brawl", conn, self.info(), now=OPEN)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.bodies("matchStart"), [{}])
        self.assertEqual(conn.bodies("loadingEnd")[0], {"roomId": "0$1"})
        self.assertEqual(conn.bodies("changePlayerStatus"), [{"roomId": "0$1", "status": 4}])  # 准备好只报一次
        self.assertEqual(conn.bodies("setBtlResult"), [])  # 不是远强于对手：不上报，等服务器判（一方不报不会判平）
        order = [r.rsplit(".", 1)[-1] for r in conn.routes()]
        self.assertLess(order.index("changePlayerStatus"), order.index("loadingEnd"))
        self.assertEqual(conn.routes().count("matchStart"), 1)  # 到上限就不再开
        self.assertIn(f"{self.CAP}/{self.CAP}", r.detail)

    def test_legacy_times_are_ignored_and_coins_are_filled(self):
        for options in ({}, {"times": ""}, {"times": 0}, {"times": 1}, {"times": "bad"}):
            with self.subTest(options=options):
                with mock.patch.object(pet_brawl, "one_match", side_effect=[("本场 +5", 15), ("本场 +5", self.CAP)]) as match:
                    r = run("pet_brawl", Scripted(), self.info(10), options, now=OPEN)
                self.assertEqual(r.status, "submitted", r.detail)
                self.assertEqual(match.call_count, 2)
                self.assertIn("今日乱斗币 20/20", r.detail)

    def test_auto_can_take_more_than_the_old_ten_match_limit(self):
        with mock.patch.object(pet_brawl, "one_match", side_effect=[("本场 +1", total) for total in range(1, self.CAP + 1)]) as match:
            r = run("pet_brawl", Scripted(), self.info(), now=OPEN)
        self.assertEqual(match.call_count, 20)
        self.assertIn("打了 20 场，今日乱斗币 20/20", r.detail)

    def test_auto_stops_if_a_completed_match_gives_no_coins(self):
        with mock.patch.object(pet_brawl, "one_match", return_value=("本场 +0", 5)) as match:
            r = run("pet_brawl", Scripted(), self.info(5), now=OPEN)
        self.assertEqual(match.call_count, 1)
        self.assertIn("没有增加乱斗币", r.detail)
        self.assertEqual(r.status, "blocked")

    def test_escape_finish_with_reward_refreshes_and_continues_to_cap(self):
        finish = {"winType": 1, "reportId": "offline-report", "addPetBtlM": 10,
                  "error": "对方已逃跑", "everyDaySetting": {"addPetPvpM": 0}}
        conn = Scripted(script=[("onPrepareCreateOnlineCopy", {"dungeonId": 2000101, "roomId": "0$1"}),
                                ("onPetPVPFinish", finish), *self.WON])
        with mock.patch.object(Session, "refresh", return_value=self.info(10)) as refresh:
            result = run("pet_brawl", conn, self.info(), now=OPEN)
        self.assertEqual(result.status, "submitted", result.detail)
        self.assertIn("今日乱斗币 20/20", result.detail)
        self.assertIn("打了 2 场", result.detail)
        refresh.assert_called_once()
        self.assertEqual(len(conn.bodies("matchStart")), 2)

    def test_escape_finish_stops_at_cap_or_when_refresh_is_unknown_or_unchanged(self):
        finish = {"winType": 1, "reportId": "offline-report", "addPetBtlM": 10, "error": "对方已逃跑"}
        for snapshot, status in ((self.info(20), "submitted"), ({}, "blocked"), (self.info(), "blocked")):
            with self.subTest(snapshot=snapshot):
                conn = Scripted(script=[("onPrepareCreateOnlineCopy", {"dungeonId": 2000101, "roomId": "0$1"}),
                                        ("onPetPVPFinish", finish)])
                with mock.patch.object(Session, "refresh", return_value=snapshot):
                    result = run("pet_brawl", conn, self.info(), now=OPEN)
                self.assertEqual(result.status, status, result.detail)
                self.assertEqual(len(conn.bodies("matchStart")), 1)

    def test_escape_finish_refresh_failure_does_not_restart(self):
        conn = Scripted(script=[("onPrepareCreateOnlineCopy", {"dungeonId": 2000101, "roomId": "0$1"}),
                                ("onPetPVPFinish", {"winType": 1, "reportId": "offline-report", "addPetBtlM": 10,
                                                    "error": "对方已逃跑"})])
        with mock.patch.object(Session, "refresh", side_effect=p.AllianceError("offline disconnect")):
            result = run("pet_brawl", conn, self.info(), now=OPEN)
        self.assertEqual(result.status, "blocked")
        self.assertEqual(len(conn.bodies("matchStart")), 1)

    def test_other_or_incomplete_finish_errors_still_block(self):
        base = {"winType": 1, "reportId": "offline-report", "addPetBtlM": 10, "error": "对方已逃跑"}
        for changes in ({"error": "战斗异常"}, {"code": 500}, {"reportId": ""}, {"winType": 0},
                        {"addPetBtlM": None}, {"addPetBtlM": -1}):
            with self.subTest(changes=changes):
                conn = Scripted(script=[("onPrepareCreateOnlineCopy", {"dungeonId": 2000101, "roomId": "0$1"}),
                                        ("onPetPVPFinish", {**base, **changes})])
                with mock.patch.object(Session, "refresh") as refresh:
                    result = run("pet_brawl", conn, self.info(), now=OPEN)
                self.assertEqual(result.status, "blocked", result.detail)
                self.assertEqual(len(conn.bodies("matchStart")), 1)
                refresh.assert_not_called()

    def test_finish_before_current_room_is_not_counted_as_new_match(self):
        conn = Scripted(script=[("onPetPVPFinish", {"winType": 0, "addPetBtlM": 0,
                         "reportId": "old_match", "everyDaySetting": {"addPetPvpM": 0}})])
        result = run("pet_brawl", conn, self.info(), now=OPEN)
        self.assertEqual(result.status, "blocked", result.detail)
        self.assertIn("尚未进入本场房间", result.detail)
        self.assertNotIn("打了 1 场", result.detail)
        self.assertEqual(len(conn.bodies("matchStart")), 1)
        self.assertEqual(len(conn.bodies("matchCancel")), 1)
        self.assertFalse(conn.bodies("setBtlResult"))

    def test_finish_after_match_result_but_before_room_is_also_unowned(self):
        conn = Scripted(script=[("onPVPMatchResult", {"code": 200, "targetUid": "9"}),
                                ("onPetPVPFinish", {"addPetBtlM": 0})])
        result = run("pet_brawl", conn, self.info(), now=OPEN)
        self.assertEqual(result.status, "blocked")
        self.assertIn("尚未进入本场房间", result.detail)
        self.assertEqual(len(conn.bodies("matchStart")), 1)

    def kicked_run(self, polls, relogins):
        conn = Scripted()
        with (mock.patch.object(conn, "poll_push", side_effect=polls),
              mock.patch.object(pet_brawl, "LOAD_DELAY", 3600.0), mock.patch.object(pet_brawl, "KICK_WAIT", 0.0), mock.patch.object(pet_brawl, "LEAVE_WAIT", 0.0),
              mock.patch.object(Session, "refresh") as refresh,
              mock.patch.object(Session, "relogin", side_effect=relogins) as relogin):
            lines = []
            result = run("pet_brawl", conn, self.info(), now=OPEN, log=lines.append)
        refresh.assert_not_called()
        return conn, result, relogin, lines

    def test_kick_before_room_logs_back_in_and_continues(self):
        """被踢（真机 11-01 匹配后、10-30 / 11-08 第 2 局摆阵后）：不取消匹配，等一会儿重新登录，重读乱斗币接着打。"""
        error = p.AllianceError("服务器踢出了当前会话（服务器未提供踢出原因）")
        conn, result, relogin, lines = self.kicked_run([error], [self.info(self.CAP)])
        self.assertEqual(relogin.call_count, 1)
        self.assertEqual(result.status, "submitted", result.detail)
        self.assertIn(f"{self.CAP}/{self.CAP}", result.detail)
        self.assertTrue(any("匹配中断" in line and "重新登录" in line for line in lines))
        self.assertEqual(conn.sent, [(pet_brawl.R_INFO, {}), (pet_brawl.R_START, {}), (pet_brawl.R_INFO, {})])  # 断线后不发取消；重登后先点开灵宠乱斗

    def test_kick_after_room_retries_at_most_twice(self):
        prepare = SimpleNamespace(route=pet_brawl.PREPARE, body={"roomId": "room1", "dungeonId": 2000101})
        error = p.AllianceError("服务器踢出了当前会话（服务器未提供踢出原因）")
        conn, result, relogin, _lines = self.kicked_run([prepare, error] * 3, [self.info(5)] * 2)
        self.assertEqual(relogin.call_count, pet_brawl.KICK_RETRY_MAX)
        self.assertEqual(result.status, "blocked", result.detail)
        self.assertIn("对局中断", result.detail)
        self.assertIn("房间room1", result.detail)
        self.assertEqual(len(conn.bodies("matchStart")), 3)

    def test_relogin_failure_stops(self):
        error = p.AllianceError("服务器踢出了当前会话（服务器未提供踢出原因）")
        conn, result, relogin, _lines = self.kicked_run([error], p.AllianceError("连接游戏服务器失败"))
        self.assertEqual(result.status, "blocked", result.detail)
        self.assertIn("重新登录失败", result.detail)

    def escape_run(self, script, relogins, options=None):
        conn = Scripted(script=script)
        with (mock.patch.object(pet_brawl, "LOAD_DELAY", 3600.0), mock.patch.object(pet_brawl, "KICK_WAIT", 0.0), mock.patch.object(pet_brawl, "LEAVE_WAIT", 0.0),
              mock.patch.object(Session, "drop") as drop,
              mock.patch.object(Session, "relogin", side_effect=relogins) as relogin):
            lines = []
            result = run("pet_brawl", conn, self.info(), options, now=OPEN, log=lines.append)
        return conn, result, drop, relogin, lines

    def stage(self, n, btl_win, opponent="9"):
        players = self.duel(100, 120)
        players[1]["uid"], players[1]["name"] = opponent, "送分的"
        return ("onPetPvpBtlChangeState", {"btlStage": 0, "session": n, "btlWin": btl_win, "players": players})

    def test_open_panel_logs_escape_fields(self):
        conn = Scripted()
        lines = []
        with mock.patch.object(conn, "request", return_value={"petPvpSeason": {"escape": 3, "escapeMax": 3, "escapeTime": 1764567890123, "score": 5},
                                                              "pet": {"btlPet": [1]}}):
            ctx = SimpleNamespace(request=conn.request, log=lines.append)
            self.assertEqual(pet_brawl.open_panel(ctx), {"btlPet": [1]})
        self.assertEqual(len(lines), 1)
        self.assertIn("'escapeTime': 1764567890123", lines[0])
        self.assertNotIn("score", lines[0])

    def robot_run(self, script=(), start_reply=None, finish=None, stop=None):
        """人机局：每局 startPveBattle 回 session，endPveBattle 第 3 局给结算。"""
        ends = []
        finish = finish or {"finish": True, "winType": 0, "addPetBtlM": 10, "everyDaySetting": {"addPetPvpM": self.CAP}}

        def handler(route, body):
            if route == pet_brawl.R_START and start_reply is not None:
                return start_reply
            if route == pet_brawl.R_PVE_START:
                return {"session": len(ends) + 1}
            if route == pet_brawl.R_PVE_END:
                ends.append(body)
                if stop is not None:
                    stop.set()
                return finish if len(ends) == 3 else {"btlWin": ["7_r0"] * len(ends)}
            return None
        conn = Scripted(handler, script=script)
        return conn, run("pet_brawl", conn, self.info(), now=OPEN, stop=stop), ends

    def test_robot_push_plays_pve_rounds_and_reports_lose(self):
        """v4850：匹配到人机推 onPetPVPMatchRobot {copyId, pvpRobot}，走万兽秘境那套请求，每局直接报输（用户 2026-12-16），结算拿乱斗币。"""
        conn, result, ends = self.robot_run([("onPetPVPMatchRobot", {"copyId": 1000, "pvpRobot": {"name": "人机"}})])
        self.assertEqual(result.status, "submitted", result.detail)
        self.assertIn(f"{self.CAP}/{self.CAP}", result.detail)
        self.assertEqual(conn.bodies(pet_brawl.R_PVE_ENTER), [{"copyId": 1000}])
        self.assertEqual([b["btlResult"] for b in ends], [4, 4, 4])
        self.assertEqual([b["hps"][0] > 0 for b in ends], [False, True, False])  # session 单数自己在前、双数在后；自己剩 0
        self.assertNotIn(pet_brawl.R_CANCEL, conn.routes())

    def test_robot_in_match_reply_plays_at_once(self):
        """客户端 startMatchpBack：matchStart 的响应里就带 pvpRobot，直接进人机局。"""
        conn, result, _ends = self.robot_run(start_reply={"pvpRobot": 1, "copyId": 1000, "dungeonId": 2000201})  # 真机 12-15 的响应原样
        self.assertEqual(result.status, "submitted", result.detail)
        self.assertEqual(conn.bodies(pet_brawl.R_PVE_ENTER), [{"copyId": 1000}])

    def test_robot_rounds_do_not_wait(self):
        """真机 12-23：每局开打前、上报前不等也正常结算。"""
        slept = []
        with mock.patch("zmxy.core.TaskContext.sleep", lambda ctx, seconds, background=True: slept.append(seconds) or not ctx.stopped):
            _conn, result, ends = self.robot_run(start_reply={"pvpRobot": 1, "copyId": 1000, "dungeonId": 2000201})
        self.assertEqual((result.status, len(ends)), ("submitted", 3), result.detail)
        self.assertEqual(slept, [0, 0, 0])  # 每局只看一次有没有停止

    def test_robot_stops_between_rounds(self):
        """不等了也要能停：第 1 局报完点停止，不再开第 2 局。"""
        conn, result, ends = self.robot_run(start_reply={"pvpRobot": 1, "copyId": 1000, "dungeonId": 2000201}, stop=threading.Event())
        self.assertEqual(len(ends), 1)
        self.assertEqual(len(conn.bodies(pet_brawl.R_PVE_START)), 1)
        self.assertNotEqual(result.status, "submitted")
        self.assertIn("停止", result.detail)

    def test_robot_with_unknown_copy_is_not_entered(self):
        """copyId 不是数据表里的人机局（比如万兽秘境的关，免费次数用完会扣点券）：不进。"""
        conn, result, _ends = self.robot_run([("onPetPVPMatchRobot", {"copyId": 2200101, "pvpRobot": {}})])
        self.assertEqual(result.status, "blocked", result.detail)
        self.assertEqual(conn.bodies(pet_brawl.R_PVE_ENTER), [])

    def test_robot_settle_not_lose_stops(self):
        _conn, result, _ends = self.robot_run([("onPetPVPMatchRobot", {"copyId": 1000, "pvpRobot": {}})],
                                              finish={"finish": True, "winType": 1, "everyDaySetting": {"addPetPvpM": 5}})
        self.assertEqual(result.status, "blocked", result.detail)
        self.assertIn("不是输", result.detail)

    def test_idle_option_sends_no_pet_or_result(self):
        conn = Scripted(script=[("onPrepareCreateOnlineCopy", {"dungeonId": 2000101, "roomId": "0$1"}),
                                ("onPetPvpBtlChangeState", {"btlStage": 0, "session": 1, "btlWin": [], "players": self.duel(100, 120)}),
                                ("onPetPvpBtlChangeState", {"btlStage": 2, "session": 1, "btlWin": [], "players": self.duel(100, 120)}),
                                ("onPetPVPFinish", {"addPetBtlM": 20, "everyDaySetting": {"addPetPvpM": self.CAP}})])
        with mock.patch.object(pet_brawl, "FIGHT_DELAY", 0.0), mock.patch.object(pet_brawl, "LOAD_DELAY", 0.0):
            result = run("pet_brawl", conn, self.info(), now=OPEN, options={"idle": True})
        self.assertEqual(result.status, "submitted", result.detail)
        self.assertEqual(conn.bodies("setPetPvpWaitPet"), [])
        self.assertEqual(conn.bodies("setBtlResult"), [])

    def test_one_draw_does_not_escape(self):
        conn, result, drop, _relogin, _lines = self.escape_run(
            [("onPrepareCreateOnlineCopy", {"dungeonId": 2000101, "roomId": "0$1"}), self.stage(3, ["9_r1", ""]),
             ("onPetPVPFinish", {"addPetBtlM": 20, "everyDaySetting": {"addPetPvpM": self.CAP}})], [])
        self.assertEqual(result.status, "submitted", result.detail)
        drop.assert_not_called()

    def test_unlisted_opponent_at_match_result_plays_on(self):
        conn, result, drop, _relogin, _lines = self.escape_run(
            [("onPVPMatchResult", {"code": 200, "targetUid": 8, "battleType": 8}),
             ("onPrepareCreateOnlineCopy", {"dungeonId": 2000101, "roomId": "0$1"}), self.stage(3, ["9_r1", ""]),
             ("onPetPVPFinish", {"addPetBtlM": 20, "everyDaySetting": {"addPetPvpM": self.CAP}})], [])
        self.assertEqual(result.status, "submitted", result.detail)
        drop.assert_not_called()

    def test_escape_limit_per_run(self):
        room = {"room": {"players": [self.team("7", [1258083] * 5 + [3000] * 5), self.team("9", [1258083] * 7 + [1501, 2263, 3033])]}}
        conn = Scripted(script=[("onPlayerJoinWaitingRoom", room)] * (pet_brawl.ESCAPE_MAX + 1))
        with (mock.patch.object(pet_brawl, "KICK_WAIT", 0.0), mock.patch.object(pet_brawl, "LEAVE_WAIT", 0.0), mock.patch.object(Session, "drop") as drop,
              mock.patch.object(Session, "relogin", return_value=self.info(5))):
            result = run("pet_brawl", conn, self.info(), now=OPEN)
        self.assertEqual(drop.call_count, pet_brawl.ESCAPE_MAX)
        self.assertEqual(result.status, "blocked", result.detail)
        self.assertIn("不再离开", result.detail)

    @staticmethod
    def team(uid, powers):
        return {"uid": uid, "name": f"玩家{uid}", "btlPets": [{"fightPower": v} for v in powers]}

    def test_gifter_seen_in_waiting_room(self):
        """匹配时的 onPlayerJoinWaitingRoom 带双方 10 只出战宠物（自配 0～5 只 + 系统默认补齐）：双方都 ≥3 只弱宠才躲。"""
        D = pet_brawl.DEFAULT_PET
        mine = [D] * 5 + [3000, 2000, 4000, 1500, 2500]
        gift = [D] * 7 + [1501, 2263, 3033]
        self.assertIn("双方都在送分", pet_brawl.gifter([self.team("7", mine), self.team("9", gift)], "7"))
        self.assertIsNone(pet_brawl.gifter([self.team("7", mine), self.team("9", [D] * 8 + [1501, 2263])], "7"))  # 只 2 只弱宠：可能是配宝符博弈，不算
        self.assertIsNone(pet_brawl.gifter([self.team("7", [D] * 10), self.team("9", gift)], "7"))  # 我们没在送分：不管对手
        self.assertIsNone(pet_brawl.gifter([self.team("7", mine), self.team("9", [D] * 10)], "7"))  # 对手没自配
        self.assertIn("双方都在送分", pet_brawl.gifter([self.team("7", mine), self.team("9", [D] * 4 + [5e6, 4e6, 3e6, 1501, 2263, 900])], "7"))  # 3 只弱宠就算，带强宠也一样
        self.assertIsNone(pet_brawl.gifter([self.team("7", mine), self.team("9", [])], "7"))  # 读不到：不躲

    def test_gifter_in_waiting_room_leaves_before_room(self):
        room = {"room": {"players": [self.team("7", [1258083] * 5 + [3000] * 5), self.team("9", [1258083] * 7 + [1501, 2263, 3033])]}}
        conn, result, drop, _relogin, lines = self.escape_run(
            [("onPlayerJoinWaitingRoom", room), ("onPVPMatchResult", {"code": 200, "targetUid": 8, "battleType": 8}),
             ("onPrepareCreateOnlineCopy", {"dungeonId": 2000101, "roomId": "0$1"}), self.stage(3, ["8_r1", ""], opponent="8"),
             ("onPetPVPFinish", {"addPetBtlM": 20, "everyDaySetting": {"addPetPvpM": self.CAP}})], [self.info(0)])
        self.assertEqual(result.status, "submitted", result.detail)
        self.assertEqual(drop.call_count, 1)
        self.assertEqual(conn.bodies("matchStart"), [{}, {"blacklist": "9"}])
        self.assertTrue(any("双方都在送分" in line for line in lines))

    def test_disconnect_after_second_round_swap_logs_confirmed_step_without_retry(self):
        script = [("onPrepareCreateOnlineCopy", {"roomId": "room1", "dungeonId": 2000101}),
                  ("onPetPvpBtlChangeState", {"btlStage": 0, "session": 2,
                   "players": self.players([1065, 610460, 1258083], [1], [0, 2])})]
        conn = Scripted(script=script)
        poll = conn.poll_push

        def receive(routes, timeout):
            if not conn.script:
                raise p.AllianceError("服务器提前关闭了 TLS 连接")
            return poll(routes, timeout)

        lines = []
        with mock.patch.object(conn, "poll_push", side_effect=receive):
            result = run("pet_brawl", conn, self.info(), now=OPEN, log=lines.append)
        self.assertEqual(result.status, "blocked", result.detail)
        self.assertIn("第2局换宠已响应", result.detail)
        self.assertIn("阶段0", result.detail)
        self.assertTrue(any("换宠已响应" in line for line in lines))
        self.assertEqual(conn.bodies("setPetPvpWaitPet"), [{"roomId": "room1", "index": 0}])
        self.assertEqual(len(conn.bodies("matchStart")), 1)

    def test_players_reordering_in_second_round_does_not_reverse_win_hps(self):
        me, other = self.duel(300, 10)
        conn = Scripted(script=[
            ("onPrepareCreateOnlineCopy", {"roomId": "r", "dungeonId": 2000101}),
            ("onPetPvpBtlChangeState", {"btlStage": 2, "session": 1, "players": [me, other]}),
            ("onPetPvpBtlChangeState", {"btlStage": 0, "session": 2, "players": [other, me]}),
            ("onPetPvpBtlChangeState", {"btlStage": 2, "session": 2, "players": [other, me]}),
            ("onPetPVPFinish", {"addPetBtlM": 20, "everyDaySetting": {"addPetPvpM": 20}})])
        with mock.patch.object(pet_brawl, "FIGHT_DELAY", 0):
            result = run("pet_brawl", conn, self.info(), now=OPEN)
        self.assertEqual(result.status, "submitted", result.detail)
        self.assertEqual([b["hps"] for b in conn.bodies("setBtlResult")], [[1.0, 0.0], [0.0, 1.0]])

    def test_auto_respects_stop_after_current_match(self):
        for finish_current in (False, True):
            with self.subTest(finish_current=finish_current):
                stop = threading.Event()

                def match(ctx, uid, *_):
                    stop_after(stop) if finish_current else stop.set()
                    return "本场 +5", 5

                with mock.patch.object(pet_brawl, "one_match", side_effect=match) as match_call:
                    r = run("pet_brawl", Scripted(), self.info(), now=OPEN, stop=stop)
                self.assertEqual(match_call.call_count, 1)
                self.assertIn("停止", r.detail)

    def test_cap_reached_before_times_are_used_stops(self):
        conn = Scripted(script=[
            ("onPrepareCreateOnlineCopy", {"dungeonId": 2000101, "roomId": "0$1"}),
            ("onPetPvpBtlChangeState", {"btlStage": 0}),
            ("onPetPVPFinish", {"addPetBtlM": 20, "everyDaySetting": {"addPetPvpM": self.CAP}})])
        with mock.patch("zmxy.tasks.pet_brawl.LOAD_DELAY", 0.0):
            r = run("pet_brawl", conn, self.info(), {"times": 3}, now=OPEN)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.routes().count("matchStart"), 1)  # 满了就不再开第二场
        self.assertIn("今日乱斗币 20/20", r.detail)
        self.assertNotIn("剩余", r.detail)
        self.assertNotIn("次数不足", r.detail)  # 提示里不写“次数不足”（那是口头说法）

    @staticmethod
    def players(powers, on, cards):
        return [{"uid": "9", "btlPets": [{"fightPower": 1}] * 3},
                {"uid": "7", "btlPets": [{"fightPower": w} for w in powers], "onBtl": on, "btlCards": cards}]

    @staticmethod
    def duel(mine, theirs, me_first=True, their_fulu=None):
        me = {"uid": "7", "btlPets": [{"fightPower": 1}, {"fightPower": mine}], "onBtl": [1],
              "useFuLu": None, "btlTianFu": [260000003]}
        other = {"uid": "9", "btlPets": [{"fightPower": theirs}], "onBtl": [0], "useFuLu": their_fulu, "petFuLu": []}
        return [me, other] if me_first else [other, me]

    def test_opponent_attribute_fulu(self):
        """只看对手的宝符：换汤不换药（双方属性互换）按互换后的战力比；我菜你也菜（属性变成一样）按输。"""
        for fulu in (270000032, "270000032", [270000032]):
            with self.subTest(fulu=fulu):
                result, hps, why = pet_brawl.round_result(self.duel(100, 900, their_fulu=fulu), "7")  # 对手拿强的换我们弱的
                self.assertEqual((result, hps), (5, [1.0, 0.0]))
                self.assertIn("换汤不换药", why)
                self.assertEqual(pet_brawl.round_result(self.duel(900, 100, their_fulu=fulu), "7")[0], 4)  # 换完我们弱得多：报输
        self.assertEqual(pet_brawl.round_result(self.duel(100, 299, their_fulu=270000032), "7")[0], pet_brawl.WAIT)  # 换完差不到 3 倍：等服务器判
        self.assertEqual(pet_brawl.round_result(self.duel(900, 100, their_fulu=270000031), "7")[0], pet_brawl.WAIT)  # 我菜你也菜：等服务器判
        self.assertEqual(pet_brawl.round_result(self.duel(900, 100, their_fulu=270000034), "7")[0], 5)  # 克制：不改属性，照样报赢
        players = self.duel(100, 900)
        players[0]["useFuLu"] = 270000032  # 我方的宝符不看（程序不用宝符）
        self.assertEqual(pet_brawl.round_result(players, "7")[0], 4)  # 对手强得多：报输
        players = self.duel(900, 100)
        for f in ("useFuLu", "petFuLu"):
            del players[1][f]
        self.assertEqual(pet_brawl.round_result(players, "7")[0], pet_brawl.WAIT)  # 认不出对手带了什么宝符：不报，等服务器判

    def test_report_win_only_when_far_stronger(self):
        """差 3 倍以上：我们强报赢、对手强报输；差得不够多不报，等服务器判。"""
        self.assertEqual(pet_brawl.round_result(self.duel(300, 100), "7")[:2], (5, [1.0, 0.0]))
        self.assertEqual(pet_brawl.round_result(self.duel(300, 100, me_first=False), "7")[:2], (5, [0.0, 1.0]))
        self.assertEqual(pet_brawl.round_result(self.duel(299, 100), "7")[0], pet_brawl.WAIT)
        self.assertEqual(pet_brawl.round_result(self.duel(100, 299), "7")[0], pet_brawl.WAIT)
        self.assertEqual(pet_brawl.round_result(self.duel(100, 300), "7")[:2], (4, [0.0, 1.0]))
        self.assertEqual(pet_brawl.round_result(self.duel(100, 300, me_first=False), "7")[:2], (4, [1.0, 0.0]))

    def test_unreadable_power_waits_for_server(self):
        players = self.duel(300, 100)
        del players[1]["btlPets"][0]["fightPower"]
        self.assertEqual(pet_brawl.round_result(players, "7")[0], pet_brawl.WAIT)
        players = self.duel(300, 100)
        players[1]["onBtl"] = []
        self.assertEqual(pet_brawl.round_result(players, "7")[0], pet_brawl.WAIT)
        self.assertEqual(pet_brawl.round_result(self.duel(300, 0), "7")[0], pet_brawl.WAIT)  # 对手战力 0：认不准，等服务器判
        self.assertIsNone(pet_brawl.round_result([{"uid": "9"}, {"uid": "8"}], "7"))

    def test_far_stronger_round_is_reported_as_win_in_match(self):
        conn = Scripted(script=[
            ("onPrepareCreateOnlineCopy", {"dungeonId": 2000101, "roomId": "0$1"}),
            ("onPetPvpBtlChangeState", {"btlStage": 2, "session": 1, "players": self.duel(900, 100, me_first=False)}),
            ("onPetPVPFinish", {"addPetBtlM": 20, "everyDaySetting": {"addPetPvpM": self.CAP}})])
        with mock.patch("zmxy.tasks.pet_brawl.LOAD_DELAY", 0.0), mock.patch("zmxy.tasks.pet_brawl.FIGHT_DELAY", 0.0):
            r = run("pet_brawl", conn, self.info(), now=OPEN)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.bodies("setBtlResult"), [{"roomId": "0$1", "btlResult": 5, "hps": [0.0, 1.0]}])

    def test_choose_lowest_power_pet(self):
        pick, _ = pet_brawl.choose_pet(self.players([300, 100, 200], [0], [1, 2]), "7")
        self.assertEqual(pick, 1)  # 手牌里战力最低的换上去

    def test_lowest_already_on_field_is_kept(self):
        self.assertIsNone(pet_brawl.choose_pet(self.players([100, 300, 200], [0], [1, 2]), "7")[0])

    def test_equal_power_is_left_to_the_system(self):
        pick, why = pet_brawl.choose_pet(self.players([100, 100, 100], [0], [1, 2]), "7")
        self.assertIsNone(pick)
        self.assertIn("相同", why)

    def test_unreadable_power_is_left_to_the_system(self):
        players = self.players([100, 200, 300], [0], [1, 2])
        del players[1]["btlPets"][1]["fightPower"]
        self.assertIsNone(pet_brawl.choose_pet(players, "7")[0])

    def test_lowest_pet_swap_is_sent_during_placement(self):
        conn = Scripted(script=[
            ("onPrepareCreateOnlineCopy", {"dungeonId": 2000101, "roomId": "0$1"}),
            ("onPetPvpBtlChangeState", {"btlStage": 0, "session": 1, "players": self.players([300, 100, 200], [0], [1, 2])}),
            ("onPetPVPFinish", {"addPetBtlM": 20, "everyDaySetting": {"addPetPvpM": self.CAP}})])
        with mock.patch("zmxy.tasks.pet_brawl.LOAD_DELAY", 0.0):
            run("pet_brawl", conn, self.info(), {"times": 1}, now=OPEN)
        self.assertEqual(conn.bodies("setPetPvpWaitPet"), [{"roomId": "0$1", "index": 1}])

    def test_every_log_line_shows_todays_coins(self):
        conn = Scripted(script=[
            ("onPrepareCreateOnlineCopy", {"dungeonId": 2000101, "roomId": "0$1"}),
            ("onPetPvpBtlChangeState", {"btlStage": 0}),
            ("onPetPVPFinish", {"addPetBtlM": 2, "everyDaySetting": {"addPetPvpM": 5}}),
            ("onPVPMatchResult", {"code": 500, "error": "停"})])
        lines = []
        with mock.patch("zmxy.tasks.pet_brawl.LOAD_DELAY", 0.0):
            run("pet_brawl", conn, self.info(3), {"times": 2}, now=OPEN, log=lines.append)
        self.assertTrue(lines)
        self.assertTrue(all(x.startswith(("乱斗币 3/20｜", "乱斗币 5/20｜")) for x in lines), lines)
        self.assertTrue(lines[0].startswith("乱斗币 3/20｜"))
        self.assertTrue(lines[-1].startswith("乱斗币 5/20｜"))  # 打完一场后跟着更新

    FLED = [("onPrepareCreateOnlineCopy", {"dungeonId": 2000101, "roomId": "0$1"}),
            ("onPetPvpBtlChangeState", {"btlStage": 1})]  # 加载阶段报 loadingEnd 时被拒绝“战斗已完成”
    WON = [("onPrepareCreateOnlineCopy", {"dungeonId": 2000101, "roomId": "0$2"}),
           ("onPetPVPFinish", {"addPetBtlM": 20, "everyDaySetting": {"addPetPvpM": 20}})]

    def fled_run(self, script, times, after=0):
        """真机 2026-10-09：对手中途退出 → loadingEnd 被拒绝“战斗已完成”，没有结算推送；重读角色得到 after 个乱斗币。"""
        conn = Scripted(lambda route, body: "战斗已完成" if route.endswith("loadingEnd") and body["roomId"] == "0$1" else None, script)
        with mock.patch("zmxy.tasks.pet_brawl.LOAD_DELAY", 0.0), mock.patch.object(Session, "refresh", lambda s: self.info(after)):
            return conn, run("pet_brawl", conn, self.info(), {"times": times}, now=OPEN)

    def test_opponent_fleeing_without_coins_is_replayed(self):
        conn, r = self.fled_run(self.FLED + self.WON, 1)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.routes().count("matchStart"), 2)  # 跑掉的那场不算次数，重新开一局
        self.assertIn("打了 1 场，今日乱斗币 20/20", r.detail)
        self.assertIn("1 场对手中途退出", r.detail)

    def test_fled_match_that_paid_coins_counts(self):
        conn, r = self.fled_run(self.FLED, 1, after=self.CAP)
        self.assertEqual(conn.routes().count("matchStart"), 1)
        self.assertIn("打了 1 场，今日乱斗币 20/20", r.detail)
        self.assertNotIn("重开", r.detail)

    ABNORMAL = [("onPrepareCreateOnlineCopy", {"dungeonId": 2000101, "roomId": "0$1"}),
                ("onPetPVPFinish", {"winType": 2, "reportId": "petPvp-offline", "addScore": 0, "addPetBtlM": 0,
                                    "give": [], "error": "对方已逃跑"})]  # 真机 11-17：结算战斗异常（第 1 局双方报输判平、对方逃跑），乱斗币+0

    def test_abnormal_finish_without_coins_is_replayed(self):
        conn, r = self.fled_run(self.ABNORMAL + self.WON, 1)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.routes().count("matchStart"), 2)
        self.assertIn("打了 1 场，今日乱斗币 20/20", r.detail)
        self.assertIn("战斗异常没给币", r.detail)

    def test_abnormal_finish_that_paid_coins_counts(self):
        conn, r = self.fled_run(self.ABNORMAL, 1, after=self.CAP)
        self.assertEqual(conn.routes().count("matchStart"), 1)
        self.assertIn("打了 1 场，今日乱斗币 20/20", r.detail)

    def test_abnormal_finish_replays_are_limited(self):
        conn, r = self.fled_run(self.ABNORMAL * (pet_brawl.REPLAY_MAX + 2), 1)
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertEqual(conn.routes().count("matchStart"), pet_brawl.REPLAY_MAX + 1)
        self.assertIn("不再重开", r.detail)

    def test_replays_are_limited(self):
        conn, r = self.fled_run(self.FLED * (pet_brawl.REPLAY_MAX + 2), 1)
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertEqual(conn.routes().count("matchStart"), pet_brawl.REPLAY_MAX + 1)
        self.assertIn("不再重开", r.detail)

    def test_match_timeout_cancels(self):
        conn = Scripted()
        with mock.patch("time.monotonic", tick()):
            r = run("pet_brawl", conn, self.info(), now=OPEN)
        self.assertEqual(r.status, "blocked")
        self.assertEqual(conn.routes().count("matchStart"), 3)
        self.assertEqual(conn.routes().count("matchCancel"), 3)
        self.assertIn("已重试匹配 2 次，不再重试", r.detail)

    TIMEOUT = [("onPVPMatchResult", {"code": 500, "error": "匹配超时,请稍后重试"})]

    def test_server_match_timeout_retries_without_using_a_run(self):
        for failures in (1, 2):
            with self.subTest(failures=failures):
                conn = Scripted(script=self.TIMEOUT * failures + self.WON)
                lines = []
                r = run("pet_brawl", conn, self.info(), {"times": 1}, now=OPEN, log=lines.append)
                self.assertEqual(r.status, "submitted", r.detail)
                self.assertEqual(conn.routes().count("matchStart"), failures + 1)
                self.assertNotIn("matchCancel", conn.routes())  # 服务器已明确结束排队
                self.assertIn("打了 1 场，今日乱斗币 20/20", r.detail)
                self.assertEqual(sum("次重试" in line for line in lines), failures)
                self.assertTrue(all(line.startswith(("乱斗币 0/20｜", "乱斗币 20/20｜")) for line in lines))

    def test_server_match_timeout_stops_after_two_retries(self):
        conn = Scripted(script=self.TIMEOUT * 4)
        r = run("pet_brawl", conn, self.info(), {"times": 1}, now=OPEN)
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertEqual(conn.routes().count("matchStart"), 3)
        self.assertEqual(conn.script, self.TIMEOUT)  # 不会开始第 4 次匹配
        self.assertIn("已重试匹配 2 次，不再重试", r.detail)
        self.assertNotIn("setBtlResult", conn.routes())

    def test_match_retry_limit_resets_after_a_completed_match(self):
        first = self.WON[:1] + [("onPetPVPFinish", {"addPetBtlM": 5, "everyDaySetting": {"addPetPvpM": 5}})]
        second = [("onPrepareCreateOnlineCopy", {"dungeonId": 2000101, "roomId": "0$3"}),
                  ("onPetPVPFinish", {"addPetBtlM": 15, "everyDaySetting": {"addPetPvpM": self.CAP}})]
        conn = Scripted(script=self.TIMEOUT * 2 + first + self.TIMEOUT * 2 + second)
        r = run("pet_brawl", conn, self.info(), {"times": 2}, now=OPEN)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.routes().count("matchStart"), 6)
        self.assertIn("打了 2 场，今日乱斗币 20/20", r.detail)

    def test_local_match_timeout_cancels_before_retrying(self):
        conn = Scripted()

        def handler(route, body):
            if route == pet_brawl.R_START and conn.routes().count("matchStart") == 2:
                conn.script.extend(self.WON)

        conn.handler = handler
        with mock.patch("time.monotonic", tick()):
            r = run("pet_brawl", conn, self.info(), {"times": 1}, now=OPEN)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.routes()[:4], ["getPetPVPInfo", "matchStart", "matchCancel", "matchStart"])
        self.assertIn("打了 1 场", r.detail)

    def test_local_match_timeout_does_not_retry_if_cancel_fails(self):
        conn = Scripted(lambda route, body: "取消失败" if route == pet_brawl.R_CANCEL else None)
        with mock.patch("time.monotonic", tick()):
            r = run("pet_brawl", conn, self.info(), {"times": 1}, now=OPEN)
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertEqual(conn.routes().count("matchStart"), 1)
        self.assertIn("取消匹配失败", r.detail)

    def test_stop_during_match_timeout_prevents_retry(self):
        for finish_current in (False, True):
            with self.subTest(finish_current=finish_current):
                stop = threading.Event()
                conn = Scripted(script=self.TIMEOUT + self.WON)

                def log(message):
                    if "收到 onPVPMatchResult" in message:
                        stop_after(stop) if finish_current else stop.set()

                r = run("pet_brawl", conn, self.info(), {"times": 1}, now=OPEN, stop=stop, log=log)
                self.assertEqual(r.status, "blocked", r.detail)
                self.assertEqual(conn.routes().count("matchStart"), 1)
                self.assertIn("停止", r.detail)

    def test_match_timeout_after_entering_a_room_does_not_retry(self):
        conn = Scripted(script=self.WON[:1] + self.TIMEOUT + self.WON)
        r = run("pet_brawl", conn, self.info(), {"times": 1}, now=OPEN)
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertEqual(conn.routes().count("matchStart"), 1)
        self.assertIn("匹配失败", r.detail)

    def test_rejected_match_result_stops(self):
        conn = Scripted(script=[("onPVPMatchResult", {"code": 500, "error": "宠物不足"})])
        r = run("pet_brawl", conn, self.info(), now=OPEN)
        self.assertEqual(r.status, "blocked")
        self.assertIn("宠物不足", r.detail)
        self.assertEqual(conn.routes().count("matchStart"), 1)


if __name__ == "__main__":
    unittest.main()
