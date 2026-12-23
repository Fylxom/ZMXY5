"""超值月卡。全部离线。"""

import unittest

from tests.support import FakeConn, run_daily as run


class MonthCardTests(unittest.TestCase):
    ROUTE = "scene.activityHandler.getMonthCardReward"

    def test_claims_with_active_card(self):
        conn = FakeConn({self.ROUTE: {}})
        r = run("month_card", conn, {"monthCard": {"3": {"expiredTime": 2_000_000_000_000}}}, now=1_000_000)
        self.assertEqual(r.status, "submitted")
        self.assertEqual(conn.bodies(self.ROUTE), [{}])

    def test_expired_or_missing_card_sends_nothing(self):
        for info in ({"monthCard": {"3": {"expiredTime": 5}}}, {"monthCard": {}}):
            conn = FakeConn()
            r = run("month_card", conn, info, now=1_000_000)
            self.assertEqual(r.status, "skipped")
            self.assertEqual(conn.sent, [])

    def test_unknown_time_expiry_or_history_blocks_claim(self):
        valid = {"expiredTime": 2_000_000_000_000}
        cases = [({}, 1_000_000), ({"monthCard": {"3": valid}}, None)]
        cases += [({"monthCard": {"3": {"expiredTime": expiry}}}, 1_000_000)
                  for expiry in (None, "broken", -1)]
        cases += [({"monthCard": {"3": {**valid, "history": history}}}, 1_000_000)
                  for history in (None, [], "broken")]
        cases += [({"monthCard": {"3": valid, "4": malformed}}, 1_000_000)
                  for malformed in (None, [], "broken")]
        for info, now in cases:
            with self.subTest(info=info, now=now):
                conn = FakeConn()
                result = run("month_card", conn, info, now=now)
                self.assertEqual((result.status, conn.sent), ("blocked", []))

    def test_already_claimed_today_is_skipped(self):
        conn = FakeConn()
        card = {"expiredTime": 2_000_000_000_000, "history": {"1970/1/12": 1}}  # now=1_000_000 秒 = 1970/1/12
        r = run("month_card", conn, {"monthCard": {"3": card}}, now=1_000_000)
        self.assertEqual(r.status, "skipped")
        self.assertEqual(conn.sent, [])


if __name__ == "__main__":
    unittest.main()
