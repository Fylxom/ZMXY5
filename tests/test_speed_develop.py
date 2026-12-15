"""养成福利（账号级周常）：按认证记录判断领没领，没领才领；读不懂不发。"""

import unittest
from unittest import mock

from zmxy import core
from zmxy.core import UncertainOutcome
from zmxy.tasks import speed_develop as sd
from tests.support import Fake, run, ts

NOW = ts(2026, 12, 15, 12)


class SpeedDevelopTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(sd.state, "row", return_value={"welfareId": 21})
        patch.start()
        self.addCleanup(patch.stop)

    def go(self, gifts, handler=None):
        conn = Fake(handler)
        with mock.patch.object(core.TaskContext, "act_free_gifts", new_callable=mock.PropertyMock, return_value=gifts):
            result = run(sd.ID, conn, {}, now=NOW)
        return conn, result

    def test_registered_as_account_wide_weekly(self):
        spec = core.load_tasks()[sd.ID]
        self.assertEqual((spec.title, spec.group, spec.account_wide), ("养成福利", "周常", True))
        self.assertEqual(spec.writes, frozenset({sd.R_CLAIM}))
        self.assertFalse(spec.spends)

    def test_claims_when_not_claimed(self):
        for gifts in ({}, {"SpeedDevelop": {}}, {"SpeedDevelop": {"21": 0}}):
            with self.subTest(gifts=gifts):
                conn, result = self.go(gifts)
                self.assertEqual(result.status, "submitted", result.detail)
                self.assertEqual(conn.bodies(sd.R_CLAIM), [{"giftId": 21, "giftKey": "SpeedDevelop"}])

    def test_already_claimed_sends_nothing(self):
        conn, result = self.go({"SpeedDevelop": {"21": 1}})
        self.assertEqual(result.status, "skipped", result.detail)
        self.assertIn("本周已领取", result.detail)
        self.assertFalse(conn.sent)

    def test_unreadable_record_blocks(self):
        for gifts in (None, {"SpeedDevelop": "x"}, {"SpeedDevelop": {"21": "bad"}}):
            with self.subTest(gifts=gifts):
                conn, result = self.go(gifts)
                self.assertEqual(result.status, "blocked", result.detail)
                self.assertFalse(conn.sent)

    def test_server_says_claimed_counts_as_done(self):
        _conn, result = self.go({}, lambda route, body: "本周已领取")
        self.assertEqual(result.status, "skipped", result.detail)

    def test_uncertain_claim_is_not_retried(self):
        def lost(route, body):
            raise TimeoutError("lost response")
        conn = Fake(lost)
        with mock.patch.object(core.TaskContext, "act_free_gifts", new_callable=mock.PropertyMock, return_value={}):
            with self.assertRaises(UncertainOutcome):
                run(sd.ID, conn, {}, now=NOW)
        self.assertEqual(len(conn.bodies(sd.R_CLAIM)), 1)


if __name__ == "__main__":
    unittest.main()
