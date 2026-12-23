"""师徒授课、学艺。全部离线。"""

import unittest

from tests.support import day, FakeConn, run_daily as run
from zmxy.core import UncertainOutcome


class TeacherTests(unittest.TestCase):
    INFO = day(giveLessonCnt=0, personFreeLearnNum=0)

    def test_teach_sends_when_apprentice_and_quota(self):
        conn = FakeConn({"scene.apprenticeshipHandler.getApprenticeshipData": {"my": {"userdata": {"1": {}}}}})
        r = run("teacher_teach", conn, self.INFO)
        self.assertEqual(r.status, "submitted")
        self.assertIn("scene.apprenticeshipHandler.giveLessons", conn.routes())

    def test_teach_used_up_or_no_apprentice_sends_nothing(self):
        info = day(giveLessonCnt=1)
        conn = FakeConn({"scene.apprenticeshipHandler.getApprenticeshipData": {"my": {"userdata": {"1": {}}}}})
        self.assertEqual(run("teacher_teach", conn, info).status, "skipped")
        conn = FakeConn({"scene.apprenticeshipHandler.getApprenticeshipData": {"my": {"userdata": {}}}})
        self.assertEqual(run("teacher_teach", conn, self.INFO).status, "skipped")
        self.assertNotIn("scene.apprenticeshipHandler.giveLessons", conn.routes())

    def test_teach_unknown_daily_state_blocks(self):
        conn = FakeConn({"scene.apprenticeshipHandler.getApprenticeshipData": {"my": {"userdata": {"1": {}}}}})
        self.assertEqual(run("teacher_teach", conn, {}).status, "blocked")
        self.assertNotIn("scene.apprenticeshipHandler.giveLessons", conn.routes())

    def test_learn_picks_tier_by_total_liking(self):
        master = {"master": {"apprentice": {"1": {"liking": 300}, "2": {"liking": 300}}}}  # 600 > 499 -> 第 2 档
        conn = FakeConn({"scene.apprenticeshipHandler.getApprenticeshipData": master})
        r = run("teacher_learn", conn, self.INFO)
        self.assertEqual(r.status, "submitted")
        self.assertEqual(conn.bodies("scene.apprenticeshipHandler.getBuffer"), [{"type": 0, "id": 2}])

    def test_learn_no_master_skips_and_used_up_skips(self):
        conn = FakeConn({"scene.apprenticeshipHandler.getApprenticeshipData": {}})
        self.assertEqual(run("teacher_learn", conn, self.INFO).status, "skipped")
        conn = FakeConn({"scene.apprenticeshipHandler.getApprenticeshipData": {"master": {"apprentice": {"1": {"liking": 1}}}}})
        self.assertEqual(run("teacher_learn", conn, day(personFreeLearnNum=1)).status, "skipped")
        self.assertNotIn("scene.apprenticeshipHandler.getBuffer", conn.routes())

    def test_learn_bad_liking_blocks(self):
        conn = FakeConn({"scene.apprenticeshipHandler.getApprenticeshipData": {"master": {"apprentice": {"1": {"liking": "x"}}}}})
        self.assertEqual(run("teacher_learn", conn, self.INFO).status, "blocked")

    def test_write_timeout_is_uncertain(self):
        conn = FakeConn({"scene.apprenticeshipHandler.getApprenticeshipData": {"my": {"userdata": {"1": {}}}}})
        orig = conn.request

        def req(route, body):
            if route.endswith("giveLessons"):
                raise TimeoutError("t")
            return orig(route, body)
        conn.request = req
        with self.assertRaises(UncertainOutcome):
            run("teacher_teach", conn, self.INFO)


if __name__ == "__main__":
    unittest.main()
