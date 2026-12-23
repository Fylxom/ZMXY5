"""快速养成、万能强化石。全部离线。"""

import unittest
from unittest import mock

from tests.support import all_unlocked, Fake, run, ts
from zmxy import dungeon, quota, state
from zmxy.core import UncertainOutcome

setUpModule, tearDownModule = all_unlocked()  # 这里不关心关卡解锁


class QuickDevelopTests(unittest.TestCase):
    OPT = {"mode": "噩梦"}

    def run_week(self, conn, info, options=None, *, week=1, stale=False, now=ts(2026, 10, 1)):
        ahead = "cg1_20261021_1" if stale else None
        with mock.patch("zmxy.tasks.quick_develop.online.newer_online", return_value=ahead), \
             mock.patch("zmxy.tasks.quick_develop.online.growth_week", return_value=week):
            return run("quick_develop", conn, info, options or self.OPT, now=now)

    def test_shared_group_quota(self):
        self.assertEqual(quota.of({"dungeon": {}}, 500124).left, 1)
        # 500123 与 500124 共用一次；500128/500129 是另一组
        used = {"dungeon": {"500123": {"dailyCount": 1}}}
        self.assertEqual(quota.of(used, 500124).left, 0)
        self.assertEqual(quota.of(used, 500129).left, 1)
        self.assertIsNone(quota.of({}, 500124).left)  # 没有副本记录容器：不知道

    def test_runs_both_open_bosses_of_chosen_difficulty(self):
        conn = Fake()
        r = self.run_week(conn, {"dungeon": {}})
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual([b["mid"] for b in conn.bodies("createSinglePlayerCopy")], [500124, 500129])
        self.assertEqual(conn.routes().count("finishSingleCopy"), 2)

    def test_normal_difficulty_uses_first_of_each_pair(self):
        conn = Fake()
        self.run_week(conn, {"dungeon": {}}, {"mode": "普通"})
        self.assertEqual([b["mid"] for b in conn.bodies("createSinglePlayerCopy")], [500123, 500128])

    def test_used_group_is_skipped_other_still_runs(self):
        conn = Fake()
        self.run_week(conn, {"dungeon": {"500123": {"dailyCount": 1}}})
        self.assertEqual([b["mid"] for b in conn.bodies("createSinglePlayerCopy")], [500129])

    def test_all_used_or_unknown_creates_nothing(self):
        conn = Fake()
        both = {"dungeon": {"500123": {"dailyCount": 1}, "500128": {"dailyCount": 1}}}
        self.assertEqual(self.run_week(conn, both).status, "skipped")
        self.assertEqual(self.run_week(conn, {}, week=1).status, "blocked")
        self.assertEqual(self.run_week(conn, {"dungeon": {}}, week=None, stale=True).status, "blocked")
        self.assertEqual(conn.sent, [])

    def test_current_data_uses_weekly_activity_tables_without_needing_online_week_lookup(self):
        conn = Fake()
        with mock.patch("zmxy.tasks.quick_develop.online.newer_online", return_value=None), \
             mock.patch("zmxy.tasks.quick_develop.online.growth_week", side_effect=AssertionError("current tables are authoritative")):
            result = run("quick_develop", conn, {"dungeon": {}}, self.OPT, now=ts(2026, 10, 1))
        self.assertEqual(result.status, "submitted", result.detail)
        self.assertEqual([b["mid"] for b in conn.bodies("createSinglePlayerCopy")], [500124, 500129])

    def test_all_four_growth_weeks_use_fixed_pairs_only_as_stale_data_fallback(self):
        expected = {
            1: [500115, 500138],
            2: [500117, 500119],
            3: [500124, 500129],
            4: [500126, 500122],
        }
        for week, mids in expected.items():
            with self.subTest(week=week):
                conn = Fake()
                row = state.row

                def no_weekly_config(table, key):
                    if table in ("SpeedDevelop", "Activity"):
                        raise AssertionError(f"unexpected weekly table lookup: {table}")
                    return row(table, key)

                with mock.patch("zmxy.tasks.quick_develop.state.row", side_effect=no_weekly_config), \
                     mock.patch("zmxy.tasks.quick_develop.state.activity_open", side_effect=AssertionError("unexpected activity lookup")):
                    result = self.run_week(conn, {"dungeon": {}}, week=week, stale=True)
                self.assertIn("备用配置", result.detail)
                self.assertEqual([b["mid"] for b in conn.bodies("createSinglePlayerCopy")], mids)

    def test_unset_difficulty_defaults_to_nightmare(self):
        a, b = Fake(), Fake()
        self.run_week(a, {"dungeon": {}}, {})
        self.run_week(b, {"dungeon": {}})
        self.assertTrue(a.bodies("createSinglePlayerCopy"))
        self.assertEqual([x["mid"] for x in a.bodies("createSinglePlayerCopy")], [x["mid"] for x in b.bodies("createSinglePlayerCopy")])

    def test_invalid_difficulty_or_unknown_growth_week(self):
        conn = Fake()
        self.assertEqual(run("quick_develop", conn, {"dungeon": {}}, {"mode": "地狱"}).status, "blocked")
        self.assertEqual(self.run_week(conn, {"dungeon": {}}, week=None, stale=True, now=ts(2027, 1, 1)).status, "blocked")
        self.assertEqual(self.run_week(conn, {"dungeon": {}}, now=ts(2027, 1, 1)).status, "skipped")
        self.assertEqual(conn.sent, [])

    def test_timeout_is_uncertain(self):
        def boom(route, body):
            if route == dungeon.R_FINISH:
                raise TimeoutError("t")
        with self.assertRaises(UncertainOutcome):
            self.run_week(Fake(boom), {"dungeon": {}})


if __name__ == "__main__":
    unittest.main()
