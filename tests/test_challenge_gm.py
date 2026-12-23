"""挑战 GM：只用免费次数、断点和未知结果。全部离线。"""

import unittest

from tests.support import activity_row, FakeConn, run, ts, with_rows
from zmxy import data, dungeon, protocol as p
from zmxy.core import load_tasks, UncertainOutcome
from zmxy.tasks import limited

CREATE, FINISH, PICKUP = dungeon.R_CREATE, dungeon.R_FINISH, dungeon.R_PICKUP


class ChallengeGmTests(unittest.TestCase):
    def setUp(self):
        # 每一期换一个活动编号和日期：档期一律当成 10/29 ~ 11/22，关卡、次数照表
        patcher = with_rows(Activity={data.row("Dungeon", 500112)["activityId"]: activity_row("2026/10/29", "2026/11/22")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def go(self, used_a=0, used_b=0, mode=None, fresh=None, now=ts(2026, 11, 3), override=None):
        current = {"p1": {"level": 168}, "dungeon": {"500112": {"dailyCount": used_a}, "500113": {"dailyCount": used_b}}}
        self.conn = FakeConn({p.ROUTE_ENTER: {"info": current if fresh is None else fresh, **({"time": now} if now is not None else {})},
                              CREATE: {"rnd": 7}, FINISH: {}, **(override or {})})
        return run(limited.CHALLENGE_GM_ID, self.conn, current, {"mode": mode} if mode else {}, now=now)

    def test_registered_separately_from_gm_spar(self):
        spec = load_tasks()[limited.CHALLENGE_GM_ID]
        self.assertEqual((spec.title, spec.group, spec.default_mode), ("挑战GM", "活动", "噩梦"))
        self.assertEqual(load_tasks()[limited.GM_ID].title, "GM切磋")

    def test_normal_and_nightmare_share_three_free_attempts(self):
        for mode, mid in ((None, 500113), ("普通", 500112)):
            result = self.go(used_a=1, mode=mode)
            self.assertEqual(result.status, "submitted", result.detail)
            self.assertEqual([b["mid"] for b in self.conn.bodies(CREATE)], [mid, mid])
            self.assertEqual(self.conn.routes()[0], p.ROUTE_ENTER)

    def test_free_quota_exhausted_does_not_pay(self):
        result = self.go(used_a=1, used_b=2)
        self.assertEqual(result.status, "skipped")
        self.assertEqual(self.conn.routes(), [p.ROUTE_ENTER])

    def test_all_three_free_attempts_and_refresh_failure_boundary(self):
        result = self.go()
        self.assertEqual(result.status, "submitted", result.detail)
        self.assertEqual(self.conn.routes().count(CREATE), 3)
        result = self.go(override={p.ROUTE_ENTER: {"code": 500, "error": "拒绝"}})
        self.assertEqual(result.status, "blocked")
        self.assertNotIn(CREATE, self.conn.routes())

    def test_refresh_overrides_old_quota_and_unknown_quota_blocks(self):
        for fresh, expected in (({"p1": {"level": 168}, "dungeon": {"500112": {"dailyCount": 3}}}, "skipped"), ({}, "blocked")):
            self.assertEqual(self.go(fresh=fresh).status, expected)
            self.assertNotIn(CREATE, self.conn.routes())

    def test_bad_mode_closed_activity_or_unknown_time_does_not_create(self):
        for args in ({"mode": "bad"}, {"now": ts(2026, 11, 25)}, {"now": None}):
            result = self.go(**args)
            self.assertIn(result.status, ("blocked", "skipped"))
            self.assertNotIn(CREATE, self.conn.routes())

    def test_unknown_settlement_never_retries(self):
        with self.assertRaises(UncertainOutcome):
            self.go(override={FINISH: TimeoutError("lost")})
        self.assertEqual(self.conn.routes().count(CREATE), 1)
        self.assertEqual(self.conn.routes().count(FINISH), 1)


if __name__ == "__main__":
    unittest.main()
