"""联盟贡献。全部离线。"""

import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from tests.support import FakeConn, ts
from zmxy import core, protocol as p, state
from zmxy.core import load_tasks, Session, TaskContext, UncertainOutcome
from zmxy.tasks import alliance


class AllianceTests(unittest.TestCase):
    def info(self, count, spirit=5000):
        return {"spirit": spirit, "league": {"leagueId": 7, "leagueDevote": {"1": count}}}

    def context(self, info=None, now=ts(2026, 10, 24), responses=None):
        clock = SimpleNamespace(server=now, elapsed=0)

        class ServerSession(Session):
            @property
            def now(self):
                return int(clock.server) if clock.server is not None else None

        session = ServerSession(p.ClientConfig(uid=1, username="u"))
        conn = FakeConn(responses or {p.ROUTE_DEVOTE: {"self": self.info(1)["league"]}})
        session._conn, session.info = conn, self.info(0) if info is None else info
        session.bind(load_tasks()["alliance"])
        ctx = TaskContext(session, log=mock.Mock())
        ctx.refresh = mock.Mock(side_effect=lambda: session.info)

        def sleep(seconds):
            clock.elapsed += seconds
            if clock.server is not None:
                clock.server += seconds
            return True

        ctx.sleep = mock.Mock(side_effect=sleep)
        patch = mock.patch.object(alliance, "time", SimpleNamespace(monotonic=lambda: clock.elapsed))
        patch.start()
        self.addCleanup(patch.stop)
        return ctx, conn, clock

    def test_missing_count_blocks_instead_of_assuming_zero(self):
        ctx, conn, _clock = self.context({"league": {"leagueId": 7}})
        with mock.patch.object(state, "league", return_value={"leagueId": 7}), \
                mock.patch.object(state, "league_daily_count", return_value=None):
            self.assertEqual(alliance.run(ctx).status, "blocked")
        self.assertNotIn(p.ROUTE_DEVOTE, conn.routes())

    def test_server_clock_controls_midnight_wait_and_refreshes_yesterdays_count(self):
        ctx, conn, clock = self.context(self.info(1), now=ts(2026, 10, 24, 0) + 14 * 60 + 59)

        def refresh():
            ctx.session.info = self.info(0 if clock.elapsed else 1)
            return ctx.info

        ctx.refresh.side_effect = refresh
        result = alliance.run(ctx)
        self.assertEqual(result.status, core.SUBMITTED)
        ctx.sleep.assert_called_once_with(31)
        self.assertEqual(ctx.refresh.call_count, 2)
        self.assertEqual(len(conn.bodies(p.ROUTE_DEVOTE)), 1)
        self.assertIn("服务器 00:15:30", result.detail)
        self.assertIn("本地", result.detail)
        self.assertIn("服务器－本地", result.detail)

    def test_missing_server_time_does_not_use_local_time_or_submit(self):
        ctx, conn, _clock = self.context(now=None)
        result = alliance.run(ctx)
        self.assertEqual(result.status, core.BLOCKED)
        self.assertIn("服务器未返回时间", result.detail)
        self.assertEqual(conn.sent, [])

    def test_server_ready_boundary_and_normal_day_do_not_wait(self):
        for now in (ts(2026, 10, 24, 0) + 15 * 60 + 30, ts(2026, 10, 24)):
            with self.subTest(now=now):
                ctx, conn, _clock = self.context(now=now)
                self.assertEqual(alliance.run(ctx).status, core.SUBMITTED)
                ctx.sleep.assert_not_called()
                ctx.refresh.assert_called_once()
                self.assertEqual(conn.bodies(p.ROUTE_DEVOTE), [{"devoteId": 1, "password": ""}])

    def test_refreshed_completed_state_prevents_submit(self):
        ctx, conn, _clock = self.context()

        def refresh():
            ctx.session.info = self.info(1)
            return ctx.info

        ctx.refresh.side_effect = refresh
        self.assertEqual(alliance.run(ctx).status, core.SKIPPED)
        self.assertEqual(conn.sent, [])

    def test_login_state_is_used_only_when_it_is_todays_and_spirit_is_plenty(self):
        """刚登录、灵魂宽裕：不再重新登录看一遍；今天贡献过、灵魂不宽裕、登录时联盟还没结算完：照旧重读。"""
        early = ts(2026, 10, 24, 0) + 15 * 60 + 40
        for spirit, online, sent, now, reads in ((50_000, 5, (), None, 0), (50_000, 5, (p.ROUTE_DEVOTE,), None, 1),
                                                 (5_000, 5, (), None, 1), (50_000, 60, (), early, 1), (50_000, 5, (), early, 0)):
            with self.subTest(spirit=spirit, online=online, sent=sent, now=now):
                ctx, conn, _clock = self.context(self.info(0, spirit), **({"now": now} if now else {}))
                ctx.session._sent.update(sent)
                with mock.patch.object(Session, "online_seconds", online):
                    self.assertEqual(alliance.run(ctx).status, core.SUBMITTED)
                self.assertEqual(ctx.refresh.call_count, reads)
                self.assertEqual(len(conn.bodies(p.ROUTE_DEVOTE)), 1)

    def test_explicit_settlement_refusal_waits_then_refreshes_and_submits(self):
        replies = iter(({"code": 500, "error": "联盟数据处理中，请在0点15分后再操作"},
                        {"self": self.info(1)["league"]}))
        ctx, conn, _clock = self.context(responses={p.ROUTE_DEVOTE: lambda body: next(replies)})
        self.assertEqual(alliance.run(ctx).status, core.SUBMITTED)
        self.assertEqual(ctx.refresh.call_count, 2)
        self.assertEqual(len(conn.bodies(p.ROUTE_DEVOTE)), 2)
        ctx.sleep.assert_called_once_with(30)

    def test_settlement_wait_does_not_replay_after_fresh_state_is_completed(self):
        ctx, conn, clock = self.context(responses={p.ROUTE_DEVOTE: {"code": 500, "error": "联盟数据处理中"}})

        def refresh():
            ctx.session.info = self.info(1 if clock.elapsed else 0)
            return ctx.info

        ctx.refresh.side_effect = refresh
        self.assertEqual(alliance.run(ctx).status, core.SKIPPED)
        self.assertEqual(len(conn.bodies(p.ROUTE_DEVOTE)), 1)
        ctx.sleep.assert_called_once_with(30)

    def test_league_read_settlement_refusal_waits_instead_of_trying_three_bodies(self):
        ctx, conn, clock = self.context({"spirit": 5000, "league": {"leagueId": 7}}, responses={
            p.ROUTE_LEAGUE_INFO: {"code": 500, "error": "联盟数据处理中"},
            p.ROUTE_DEVOTE: {"self": self.info(1)["league"]},
        })

        def refresh():
            if clock.elapsed:
                ctx.session.info = self.info(0)
            return ctx.info

        ctx.refresh.side_effect = refresh
        self.assertEqual(alliance.run(ctx).status, core.SUBMITTED)
        self.assertEqual(len(conn.bodies(p.ROUTE_LEAGUE_INFO)), 1)
        self.assertEqual(len(conn.bodies(p.ROUTE_DEVOTE)), 1)
        ctx.sleep.assert_called_once_with(30)

    def test_permanent_settlement_refusal_stops_after_five_minutes(self):
        ctx, conn, clock = self.context(responses={p.ROUTE_DEVOTE: {"code": 500, "error": "联盟数据处理中"}})
        result = alliance.run(ctx)
        self.assertEqual(result.status, core.BLOCKED)
        self.assertIn("5 分钟", result.detail)
        self.assertEqual(clock.elapsed, 300)
        self.assertEqual(len(conn.bodies(p.ROUTE_DEVOTE)), 10)

    def test_user_stop_or_connection_loss_while_waiting_never_resubmits(self):
        for user_stop in (False, True):
            with self.subTest(user_stop=user_stop):
                ctx, conn, _clock = self.context(responses={p.ROUTE_DEVOTE: {"code": 500, "error": "联盟数据处理中"}})
                ctx.stop = threading.Event()

                def stop_wait(seconds):
                    if user_stop:
                        ctx.stop.set()
                    return False

                ctx.sleep.side_effect = stop_wait
                result = alliance.run(ctx)
                self.assertEqual(result.status, core.SKIPPED if user_stop else core.BLOCKED)
                self.assertEqual(len(conn.bodies(p.ROUTE_DEVOTE)), 1)
                ctx.refresh.assert_called_once()

    def test_other_server_errors_and_write_timeouts_are_never_retried(self):
        ctx, conn, _clock = self.context(responses={p.ROUTE_DEVOTE: {"code": 500, "error": "其他服务器错误"}})
        with self.assertRaises(p.AllianceError):
            alliance.run(ctx)
        ctx.sleep.assert_not_called()
        self.assertEqual(len(conn.bodies(p.ROUTE_DEVOTE)), 1)

        ctx, conn, _clock = self.context()
        conn.exc = p.AllianceError("等待响应超时")
        with self.assertRaises(UncertainOutcome):
            alliance.run(ctx)
        ctx.sleep.assert_not_called()
        self.assertEqual(len(conn.bodies(p.ROUTE_DEVOTE)), 1)

    def test_success_without_count_or_unchanged_count_is_not_retried(self):
        for reply, expected in (({}, core.SUBMITTED), ({"self": self.info(0)["league"]}, core.BLOCKED)):
            with self.subTest(reply=reply):
                ctx, conn, _clock = self.context(responses={p.ROUTE_DEVOTE: reply})
                self.assertEqual(alliance.run(ctx).status, expected)
                self.assertEqual(len(conn.bodies(p.ROUTE_DEVOTE)), 1)
                ctx.sleep.assert_not_called()

    def test_server_day_change_during_league_read_requires_new_snapshot(self):
        ctx, conn, clock = self.context({"spirit": 5000, "league": {"leagueId": 7}}, now=ts(2026, 10, 23, 23) + 3599)

        def league_read(body):
            clock.server += 1
            return {"league": self.info(0)["league"]}

        conn.responses[p.ROUTE_LEAGUE_INFO] = league_read

        def refresh():
            if ctx.refresh.call_count > 1:
                ctx.session.info = self.info(0)
            return ctx.info

        ctx.refresh.side_effect = refresh
        self.assertEqual(alliance.run(ctx).status, core.SUBMITTED)
        ctx.sleep.assert_called_once_with(15 * 60 + 30)
        self.assertEqual(ctx.refresh.call_count, 3)
        self.assertEqual(len(conn.bodies(p.ROUTE_DEVOTE)), 1)

    def boss_info(self, count=0, status=-1, applied=0):
        info = self.info(count)
        info["league"]["bossCopyStatus"] = status
        info["everyWeekSetting"] = {} if applied is None else {"leagueBossCopyCnt": applied}
        return info

    def test_applies_union_boss_after_contribution_when_open(self):
        ctx, conn, _clock = self.context(self.boss_info(), responses={
            p.ROUTE_DEVOTE: {"self": self.info(1)["league"]}, alliance.R_APPLY: {"everyWeekSetting": {"leagueBossCopyCnt": 1}}})
        result = alliance.run(ctx)
        self.assertEqual(result.status, core.SUBMITTED, result.detail)
        self.assertEqual(conn.routes(), [p.ROUTE_DEVOTE, alliance.R_APPLY])
        self.assertEqual(conn.bodies(alliance.R_APPLY), [{}])
        self.assertIn("联盟Boss已应战", result.detail)
        self.assertNotIn("Ticket", "".join(load_tasks()["alliance"].writes))  # 点券补齐人数不发

    def test_applies_even_if_contribution_already_done(self):
        ctx, conn, _clock = self.context(self.boss_info(count=1, applied=None))  # 本周记录里没有这个键 = 0（客户端同样）
        result = alliance.run(ctx)
        self.assertEqual(result.status, core.SUBMITTED, result.detail)
        self.assertEqual(conn.routes(), [alliance.R_APPLY])

    def test_no_apply_when_not_open_already_applied_or_sunday(self):
        for kw, now in (({"applied": 1}, ts(2026, 10, 24)), ({"status": 0}, ts(2026, 10, 24)),
                        ({"status": 1}, ts(2026, 10, 24)), ({}, ts(2026, 10, 25))):  # 10/25 是周日
            with self.subTest(kw=kw, now=now):
                ctx, conn, _clock = self.context(self.boss_info(**kw), now=now)
                result = alliance.run(ctx)
                self.assertEqual(result.status, core.SUBMITTED)
                self.assertNotIn(alliance.R_APPLY, conn.routes())
                self.assertNotIn("联盟Boss", result.detail)

    def test_unreadable_boss_state_does_not_apply(self):
        ctx, conn, _clock = self.context(self.boss_info(status=None))
        ctx.session.info["league"].pop("bossCopyStatus")
        result = alliance.run(ctx)
        self.assertEqual(result.status, core.SUBMITTED)  # 贡献照常
        self.assertNotIn(alliance.R_APPLY, conn.routes())
        self.assertIn("读不到应战状态", result.detail)

    def test_apply_refused_is_blocked_and_not_retried(self):
        ctx, conn, _clock = self.context(self.boss_info(), responses={
            p.ROUTE_DEVOTE: {"self": self.info(1)["league"]}, alliance.R_APPLY: {"code": 500, "error": "人数已满"}})
        result = alliance.run(ctx)
        self.assertEqual(result.status, core.BLOCKED)
        self.assertEqual(conn.routes().count(alliance.R_APPLY), 1)
        self.assertIn("已贡献", result.detail)
        self.assertIn("人数已满", result.detail)

    def test_negative_or_fractional_contribution_count_is_unknown(self):
        for count in (-1, 1.5):
            with self.subTest(count=count):
                self.assertIsNone(state.league_daily_count(
                    {"leagueId": 7, "leagueDevote": {"1": count}}, 1
                ))

    def test_non_finite_or_negative_spirit_is_unknown(self):
        for spirit in (-1, float("nan"), float("inf")):
            with self.subTest(spirit=spirit):
                self.assertIsNone(state.spirit({"spirit": spirit}))


if __name__ == "__main__":
    unittest.main()
