"""玄女的考验（教师节答题）：只用每日免费次数、交满分、绝不发点券再答。全部离线。"""

import threading
import unittest
from unittest import mock

from zmxy import state
from zmxy.tasks.events import teacher_day
from zmxy.core import UncertainOutcome, load_tasks
from tests.support import FakeConn, day, run, ts

START = "scene.activityHandler.beginAnswerTeach"
END = "scene.activityHandler.endAnswerTeach"
# 真表 cg1_20261116_2 Teach[1]（测试快照里没有这张表）
CONFIG = {"activityId": 2032, "freeNum": 2, "totalTestNum": 10, "sucIntegral": 10, "scoreMax": 100,
          "itemId": 101022012, "testPointTicket": 100}
NOW = ts(2026, 9, 8)


class TeacherDayTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(teacher_day, "ANSWER_DELAY", (0.0, 0.0))
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_task(self, conn, info=None, config=CONFIG, activity_open=True, stop=None, log=None):
        info = day(teachFreeNum=0) if info is None else info
        with mock.patch.object(state, "row", side_effect=lambda table, key: config if table == "Teach" else None), \
             mock.patch.object(state, "activity_open", return_value=activity_open):
            return run("teacher_day", conn, info, now=NOW, stop=stop, log=log)

    def test_answers_each_free_attempt_with_full_score(self):
        conn = FakeConn({END: {"give": [{"type": "item", "subType": "101022012", "count": 15}]}})
        logs = []
        result = self.run_task(conn, log=logs.append)
        self.assertEqual(result.status, "submitted", result.detail)
        self.assertEqual(conn.routes(), [START, END, START, END])
        self.assertEqual(conn.bodies(END), [{"score": 100}, {"score": 100}])
        self.assertEqual(logs[0], "玄女的考验 0/2")
        self.assertIn("已答题 2 次", result.detail)

    def test_only_remaining_free_attempts(self):
        conn = FakeConn()
        result = self.run_task(conn, day(teachFreeNum=1))
        self.assertEqual(conn.routes(), [START, END])
        self.assertEqual(result.status, "submitted")

    def test_never_declares_or_uses_ticket_route(self):
        spec = load_tasks()["teacher_day"]
        self.assertEqual(spec.title, "玄女的考验")
        self.assertEqual(spec.group, "活动")
        self.assertEqual(spec.spends, frozenset())
        self.assertEqual(spec.writes, frozenset({START, END}))

    def test_used_up_skips_without_request(self):
        conn = FakeConn()
        result = self.run_task(conn, day(teachFreeNum=2))
        self.assertEqual(result.status, "skipped")
        self.assertEqual(conn.sent, [])

    def test_missing_daily_state_blocks_without_request(self):
        conn = FakeConn()
        result = self.run_task(conn, {})
        self.assertEqual(result.status, "blocked")
        self.assertEqual(conn.sent, [])

    def test_closed_activity_skips_without_request(self):
        conn = FakeConn()
        result = self.run_task(conn, activity_open=False)
        self.assertEqual(result.status, "skipped")
        self.assertEqual(conn.sent, [])

    def test_inconsistent_score_table_blocks_without_request(self):
        conn = FakeConn()
        result = self.run_task(conn, config={**CONFIG, "scoreMax": 120})
        self.assertEqual(result.status, "blocked")
        self.assertEqual(conn.sent, [])

    def test_rejection_stops_without_resend(self):
        ends = []
        conn = FakeConn({END: lambda body: ends.append(body) or ("拒绝" if len(ends) == 1 else {})})
        result = self.run_task(conn)
        self.assertEqual(result.status, "blocked", result.detail)
        self.assertEqual(conn.routes(), [START, END])

    def test_stop_after_first_attempt(self):
        stop = threading.Event()
        conn = FakeConn({END: lambda body: stop.set() or {}})
        result = self.run_task(conn, stop=stop)
        self.assertEqual(result.status, "blocked", result.detail)
        self.assertIn("已答题 1 次", result.detail)
        self.assertEqual(conn.routes(), [START, END])

    def test_stop_while_answering_still_hands_in(self):
        # 开始请求已发出后点停止：这次照样等完交卷（不白用免费次数），下一次不再开始
        stop = threading.Event()
        conn = FakeConn({START: lambda body: stop.set() or {}})
        with mock.patch.object(teacher_day, "ANSWER_DELAY", (0.05, 0.05)), mock.patch.object(teacher_day.time, "sleep") as slept:
            result = self.run_task(conn, stop=stop)
        self.assertEqual(conn.routes(), [START, END])
        self.assertEqual(conn.bodies(END), [{"score": 100}])
        self.assertTrue(slept.called)  # 停止后仍等到交卷时间
        self.assertEqual(result.status, "blocked", result.detail)
        self.assertIn("已答题 1 次", result.detail)
        self.assertIn("用户停止", result.detail)

    def test_disconnect_while_answering_hands_in_as_uncertain(self):
        conn = FakeConn()
        orig, tried = conn.request, []

        def request(route, body):
            tried.append(route)
            if route == END:
                raise TimeoutError("断线")
            return orig(route, body)

        conn.request = request
        with self.assertRaises(UncertainOutcome):
            self.run_task(conn)
        self.assertEqual(tried, [START, END])  # 交卷那次断线：结果未知，不重发

    def test_transport_failure_is_uncertain_and_not_resent(self):
        conn = FakeConn(exc=TimeoutError("t"))
        with self.assertRaises(UncertainOutcome):
            self.run_task(conn)
        self.assertEqual(conn.sent, [(START, {})])


if __name__ == "__main__":
    unittest.main()
