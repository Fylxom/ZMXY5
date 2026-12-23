"""会话记的状态：重新登录后剩余次数不扣两遍、服务器时间往前走、等待时保持连接。全部离线。"""

import socket
import threading
import time
import unittest
from unittest import mock

from tests.support import all_unlocked, elite_info, Fake, new_session
from zmxy import dungeon, protocol as p
from zmxy.core import load_tasks, TaskContext

setUpModule, tearDownModule = all_unlocked()  # 这里不关心关卡解锁


def session_with(conn, info=None, entry=None):
    return new_session(conn, info or {}, entry=entry or {})


class SpentAfterRefreshTests(unittest.TestCase):
    """剩余次数 = 快照 - spent。刷新后的快照已含本连接用掉的，spent 不清掉就会扣两遍。"""

    def test_refresh_clears_spent(self):
        s = session_with(Fake(lambda route, body: {"code": 200, "info": {}} if route == p.ROUTE_ENTER else None))
        s.spent[("daily", 30600)] += 1
        s.refresh()
        self.assertEqual(sum(s.spent.values()), 0)

    def test_second_free_elite_run_survives_a_refresh(self):
        used = [0]

        def server(route, body):
            if route == p.ROUTE_ENTER:
                return {"code": 200, "info": elite_info(used[0])}
            if route == dungeon.R_CREATE:
                used[0] += 1
            return None

        conn = Fake(server)
        s = session_with(conn, elite_info(0))
        spec = load_tasks()["dungeon_elite"]
        s.bind(spec)
        options = {"levels": [30600], "times": 1}
        self.assertEqual(spec.run(TaskContext(s, options)).status, "submitted")
        s.refresh()  # 服务器记了 1 次；精英每关每天 2 次，还剩 1 次
        again = spec.run(TaskContext(s, options))
        self.assertEqual(again.status, "submitted", again.detail)
        self.assertEqual(spec.run(TaskContext(s, options)).status, "skipped")  # 不刷新：本连接记着已用完
        self.assertEqual(conn.routes().count("createSinglePlayerCopy"), 2)


class KeepAliveSleepTests(unittest.TestCase):
    def live(self):
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        conn = p.PomeloConnection("x", 1, transport=a)
        conn._connected = True
        return session_with(conn), b

    def test_heartbeat_is_answered_while_sleeping(self):
        s, peer = self.live()
        s._conn.heartbeat_seconds = 0.1  # 用短协商间隔验证等待中的延时回复
        peer.send(p.PackageCodec.encode(3))
        began = time.monotonic()
        self.assertTrue(TaskContext(s, {}).sleep(0.3))
        self.assertGreaterEqual(time.monotonic() - began, 0.25)
        peer.settimeout(1)
        self.assertEqual(peer.recv(16), p.PackageCodec.encode(3))
        self.assertTrue(s.live)

    def test_stop_wakes_the_sleep(self):
        s, _ = self.live()
        stop = threading.Event()
        threading.Timer(0.1, stop.set).start()
        began = time.monotonic()
        self.assertFalse(TaskContext(s, {}, stop=stop).sleep(30))
        self.assertLess(time.monotonic() - began, 3)

    def test_dead_connection_interrupts_wait_without_raising(self):
        s, peer = self.live()
        peer.close()
        began = time.monotonic()
        self.assertFalse(TaskContext(s, {}).sleep(30))
        self.assertFalse(s.live)
        self.assertTrue(s.idle_error)
        self.assertLess(time.monotonic() - began, 3)

    def test_fake_connection_keeps_the_plain_sleep(self):
        s = session_with(Fake())
        self.assertFalse(s.live)
        with mock.patch("time.sleep") as plain:
            self.assertTrue(TaskContext(s, {}).sleep(900))
        plain.assert_called_once_with(900)


class ServerClockTests(unittest.TestCase):
    def test_now_moves_on_after_entering(self):
        s = session_with(Fake(), entry={"time": 1_700_000_000})
        self.assertEqual(s.now, 1_700_000_000)
        s._link.at = time.monotonic() - 100
        self.assertIn(s.now, (1_700_000_100, 1_700_000_101))

    def test_no_server_time_stays_none(self):
        self.assertIsNone(session_with(Fake()).now)


if __name__ == "__main__":
    unittest.main()
