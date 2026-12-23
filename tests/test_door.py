"""同一个登录账号接连做几项：同一个存档的接着用上一次登录，不断线重登（door.Door）。全部离线。"""

import socket
import threading
import unittest
from unittest import mock

from tests.support import Fake, new_session

from zmxy import batch as batches, core, door as doors, protocol as p, runner, servertime, timings


class Logins:
    """代替 session.Session：记下每次登录 / 下线。"""

    def __init__(self):
        self.log, self.sessions = [], []

    def __call__(self, config, **_):
        fake = mock.MagicMock()
        fake.live, fake.dropped, fake.now, fake.info, fake.tag = True, False, None, {}, config.record_index + 1
        fake.__enter__.side_effect = lambda: (self.log.append(("上线", fake.tag)), fake)[1]
        fake.__exit__.side_effect = lambda *_: self.log.append(("下线", fake.tag)) and None
        self.sessions.append(fake)
        return fake

    @property
    def order(self):
        return [slot for what, slot in self.log if what == "上线"]


def item(slot, *tasks, user="door-user"):
    return core.Account(f"{user}{slot}", p.ClientConfig(uid=1, username=user, record_index=slot - 1), tasks=tasks)


class DoorTests(unittest.TestCase):
    def setUp(self):
        self.logins, self.calls, self.end_open = Logins(), [], True
        self.specs = {t: core.TaskSpec(t, t, self.step(t), **kw) for t, kw in
                      {"a": {}, "b": {}, "wide": {"account_wide": True}, "wide2": {"account_wide": True},
                       "end": {"terminal": True, "after_saves": lambda now: self.end_open}}.items()}
        self.enterContext(mock.patch("zmxy.taskdef.load_tasks", return_value=self.specs))
        self.enterContext(mock.patch("zmxy.session.Session", self.logins))

    def step(self, name):
        def fn(ctx):
            self.calls.append((ctx.session.tag, name))
            return self.during(name, ctx) or core.TaskResult(name, core.SUBMITTED, name)
        return fn

    def during(self, name, ctx):
        """各测试按需换掉：任务做到一半发生的事。"""

    def settled(self, user="door-user"):
        """做完以后：每次上线都有下线，登录锁也放开了。"""
        self.assertEqual(len(self.logins.log), 2 * len(self.logins.sessions))
        self.assertFalse(core.login_lock(user).locked())

    def test_items_of_the_same_save_share_one_login(self):
        core.run_batch([item(2, "wide"), item(2, "a")])
        self.assertEqual(self.calls, [(2, "wide"), (2, "a")])
        self.assertEqual(self.logins.log, [("上线", 2), ("下线", 2)])
        self.logins.sessions[0].hand_over.assert_called_once_with()
        self.settled()

    def test_saves_are_ordered_so_that_the_same_save_comes_together(self):
        """账号级的先做、顺序不变；它落在哪个存档，那个存档接着做；最后还要登录的存档排到最后。"""
        core.run_batch([item(2, "wide"), item(6, "wide2"), item(1, "a"), item(2, "a", "end"), item(6, "a"), item(7, "a")])
        self.assertEqual(self.calls, [(2, "wide"), (6, "wide2"), (6, "a"), (1, "a"), (7, "a"), (2, "a"), (2, "end")])
        self.assertEqual(self.logins.order, [2, 6, 1, 7, 2])
        self.settled()

    def test_closed_end_task_does_not_cost_another_login(self):
        """放最后的任务（在线福利）今天没开放：在它那个存档自己的登录里做，不等别的存档做完再登录一次。"""
        self.end_open = False
        core.run_batch([item(2, "a", "end"), item(6, "a")])
        self.assertEqual(self.calls, [(2, "a"), (2, "end"), (6, "a")])
        self.assertEqual(self.logins.order, [2, 6])
        self.settled()

    def test_each_save_signs_in_once_even_with_account_wide_tasks_on_two_saves(self):
        """账号级任务分在两个存档上：做完一个存档的（连同它自己的任务）再换下一个，不回头再登录。"""
        core.run_batch([item(2, "wide"), item(8, "wide2"), item(1, "a"), item(2, "a"), item(6, "a"), item(8, "a")])
        self.assertEqual(self.calls, [(2, "wide"), (2, "a"), (8, "wide2"), (8, "a"), (1, "a"), (6, "a")])
        self.assertEqual(self.logins.order, [2, 8, 1, 6])
        self.settled()

    def test_every_login_and_task_is_timed(self):
        """每次登录、每个任务记一笔用时；记的时候出错不影响任务。"""
        seen = []

        def note(account, task, seconds, trips, logins):
            seen.append((account.slot, task, trips, logins, seconds >= 0))
            raise OSError("磁盘满了")
        self.during = lambda name, ctx: setattr(ctx.session, "trips", ctx.session.trips + 3)
        make = self.logins.__call__

        def session(config, **kw):
            fake = make(config, **kw)
            fake.trips = fake.logins = 0
            return fake
        with mock.patch("zmxy.session.Session", session), mock.patch.object(timings, "listener", note):
            [rows] = core.run_batch([item(2, "a", "b")]).values()
        self.assertEqual([r.status for r in rows], ["submitted"] * 2)
        self.assertEqual(seen, [(2, "login", 0, 0, True), (2, "a", 3, 0, True), (2, "b", 3, 0, True)])

    def test_only_one_save_is_online_at_a_time(self):
        core.run_batch([item(1, "a"), item(2, "a")])
        self.assertEqual(self.logins.log, [("上线", 1), ("下线", 1), ("上线", 2), ("下线", 2)])

    def test_a_dead_connection_is_not_reused(self):
        self.during = lambda name, ctx: setattr(ctx.session, "live", False)
        core.run_batch([item(2, "wide"), item(2, "a")])
        self.assertEqual(self.logins.order, [2, 2])
        self.settled()

    def test_login_is_given_up_when_another_account_waits_for_it(self):
        with mock.patch.object(doors, "wanted", return_value=True):
            core.run_batch([item(2, "wide"), item(2, "a")])
        self.assertEqual(self.logins.order, [2, 2])
        self.settled()

    def test_uncertain_result_stops_and_signs_out(self):
        self.during = lambda name, ctx: core.TaskResult(name, core.UNCERTAIN, "没等到结果")
        core.run_batch([item(2, "wide"), item(2, "a")])
        self.assertEqual(self.calls, [(2, "wide")])
        self.settled()

    def test_crash_outside_a_task_signs_out(self):
        with mock.patch.object(runner._AccountRun, "bodies", side_effect=RuntimeError("坏了")):
            core.run_batch([item(2, "a"), item(2, "b")])
        self.assertEqual(self.logins.order, [2, 2])
        self.settled()

    def test_failed_login_releases_the_lock(self):
        with mock.patch("zmxy.session.Session", side_effect=p.AllianceError("登录失败")):
            [rows] = core.run_batch([item(2, "a")]).values()
        self.assertIn("登录失败", rows[0].detail)
        self.assertFalse(core.login_lock("door-user").locked())

    def test_waiting_for_the_clock_signs_out_first(self):
        """没到点的任务要等很久：等之前先下线，不占着登录。"""
        door = core.Door()
        batch = batches._LoginBatch(self.specs, None, lambda *_: None, lambda *_: [], door=door)
        with door.signed_in(item(2, "a")):
            pass
        self.assertEqual(door.slot, 2)
        now = servertime.clock()
        with mock.patch.object(batches, "_defer_deadline", return_value=now):
            batch._wait_for(self.specs["a"])
        self.assertIsNone(door.slot)
        self.settled()

    def test_login_used_for_reading_counts_runs_the_tasks_too(self):
        with core.Door() as door:
            core.read_auto(item(1), [], door=door)
            core.read_auto(item(2), [], door=door)
            core.run_batch([item(1, "a"), item(2, "a")], door=door)
        self.assertEqual(self.calls, [(2, "a"), (1, "a")])
        self.assertEqual(self.logins.order, [1, 2, 1])
        self.settled()

    def test_kept_login_does_not_block_a_batch_of_several_accounts(self):
        """留着的登录拿着锁：几个账号各开一个线程时先放开，不然那个账号的线程会一直等。"""
        with core.Door() as door:
            core.read_auto(item(1), [], door=door)
            core.run_batch([item(1, "a"), item(1, "a", user="door-other")], door=door)
        self.assertEqual(len(self.calls), 2)
        self.settled()
        self.settled("door-other")


    def test_login_is_left_for_the_next_run_of_the_same_account(self):
        """定时一项接一项：前一次执行做完，还有排队的就不下线，下一次执行从那个存档接着做。"""
        core.run_batch([item(1, "a"), item(2, "a")], more=lambda: True)
        self.assertTrue(core.login_lock("door-user").locked())
        core.run_batch([item(1, "b"), item(2, "b")], more=lambda: False)
        self.assertEqual(self.calls, [(1, "a"), (2, "a"), (2, "b"), (1, "b")])
        self.assertEqual(self.logins.order, [1, 2, 1])
        self.settled()

    def test_doing_the_same_task_again_signs_in_again(self):
        """同一个任务再做一遍：登录时读的次数是上一遍之前的，照着做会重复发请求。"""
        core.run_batch([item(1, "a", "b")], more=lambda: True)
        core.run_batch([item(1, "a")], more=lambda: True)
        self.assertEqual(self.logins.order, [1, 1])
        core.run_batch([item(1, "b")])  # 新的这次登录还没做过它
        self.assertEqual(self.logins.order, [1, 1])
        self.settled()

    def test_a_login_that_ran_an_inserted_task_is_not_kept(self):
        self.specs["host"] = core.TaskSpec("host", "host", self.step("host"), hosts=True)
        self.during = lambda name, ctx: core.inject(item(1, "b")) and None if name == "host" else None
        core.run_batch([item(1, "host"), item(1, "a")])
        self.assertEqual(self.calls, [(1, "host"), (1, "b"), (1, "a")])
        self.assertEqual(self.logins.order, [1, 1])
        self.settled()

    def test_login_nobody_picks_up_signs_out_by_itself(self):
        with mock.patch.object(doors, "LINGER", 0.01):
            core.run_batch([item(1, "a")], more=lambda: True)
        lock = core.login_lock("door-user")
        self.assertTrue(lock.acquire(timeout=5))
        lock.release()
        self.settled()

    def test_an_old_timer_does_not_sign_out_a_login_left_again(self):
        with mock.patch.object(doors.threading, "Timer") as timer:
            core.run_batch([item(1, "a")], more=lambda: True)
            core.run_batch([item(1, "b")], more=lambda: True)
        first, second = (c.args[1] for c in timer.call_args_list)
        first()
        self.assertEqual(self.logins.log, [("上线", 1)])
        second()
        self.settled()

    def test_reading_picks_up_the_left_login(self):
        """留着的时候用户点了“读取”：直接接过来用，不会等着登录锁。"""
        core.run_batch([item(1, "a")], more=lambda: True)
        core.read_info(item(1))
        self.assertEqual(self.logins.order, [1])
        self.settled()

    def test_nothing_is_left_after_a_halt_or_a_stop(self):
        self.during = lambda name, ctx: core.TaskResult(name, core.PAUSED, "背包满")
        core.run_batch([item(1, "a")], more=lambda: True)
        self.settled()
        self.during = lambda name, ctx: ctx.stop.set()
        core.run_batch([item(1, "a")], stop=threading.Event(), more=lambda: True)
        self.settled()

    def test_a_login_the_server_closed_is_not_reused(self):
        core.run_batch([item(1, "a")], more=lambda: True)
        self.logins.sessions[0].idle.return_value = False
        core.run_batch([item(1, "b")])
        self.assertEqual(self.logins.order, [1, 1])
        self.settled()


class HandOverTests(unittest.TestCase):
    def test_a_connection_closed_by_the_server_is_noticed_before_reuse(self):
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        conn = p.PomeloConnection("x", 1, transport=a)
        conn._connected = True
        door = core.Door()
        door._kept = (None, new_session(conn, {}), None, ("u", 0), set())
        self.assertTrue(door._alive())
        b.close()
        self.assertFalse(door._alive())

    def test_leftovers_are_cleared_but_used_counts_stay(self):
        conn = Fake()
        conn.pushes = [mock.Mock(route="onX", body={"旧": 1})]
        s = new_session(conn, {"spirit": 5})
        s.carry["a"], s._hooks["a"], s.bag_full, s.spent["k"] = "字条", lambda: None, True, 2
        s.hand_over()
        self.assertEqual((s.carry, s._hooks, s.bag_full, s.drain_pushes()), ({}, {}, False, []))
        self.assertEqual((s.spent["k"], s.info), (2, {"spirit": 5}))  # 角色信息没重读，已用次数得留着


if __name__ == "__main__":
    unittest.main()
