"""善法堂。全部离线。"""

import unittest

from tests.support import day, FakeConn, run_daily as run
from zmxy.core import UncertainOutcome


class ShanfaTests(unittest.TestCase):
    def test_likes_top_of_rank(self):
        conn = FakeConn({"scene.rankHandler.getRank": {"rows": [{"id": "123_4_c0"}]}})
        r = run("shanfa_like", conn, day(criticiseTop1=0))
        self.assertEqual(r.status, "submitted")
        self.assertEqual(conn.bodies("scene.userHandler.criticiseTop1Like"), [{"uid": "123", "type": "role_8"}])

    def test_no_free_left_sends_nothing(self):
        conn = FakeConn()
        self.assertEqual(run("shanfa_like", conn, day(criticiseTop1=1)).status, "skipped")
        self.assertEqual(conn.sent, [])

    def test_unknown_count_blocks(self):
        self.assertEqual(run("shanfa_like", FakeConn(), {}).status, "blocked")

    def test_like_timeout_is_uncertain(self):
        conn = FakeConn({"scene.rankHandler.getRank": {"rows": [{"uid": 9}]}})
        orig = conn.request

        def request(route, body):
            if route.endswith("Like"):
                raise TimeoutError("t")
            return orig(route, body)

        conn.request = request
        with self.assertRaises(UncertainOutcome):
            run("shanfa_like", conn, day(criticiseTop1=0))


if __name__ == "__main__":
    unittest.main()
