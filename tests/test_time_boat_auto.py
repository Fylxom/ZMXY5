"""时光之舟（定时）：哪天换、换几次、能量让给谁。全部离线。"""

import unittest
from datetime import date, datetime
from types import SimpleNamespace
from unittest import mock

from tests.support import Fake, new_session
from zmxy import login, servertime, state
from zmxy.core import TaskContext, TaskResult, load_tasks
from zmxy.tasks import double_drop, time_boat, time_boat_auto as auto

load_tasks()
END = date(2026, 12, 28)  # 灵宠宝石周 12/22（周二）–12/28（周一）
FOREST_WEEK, NINE_WEEK = (3, END, False), (2, date(2026, 12, 21), False)
ALL = {3: ("both", 9), 2: ("both", 12), 4: ("weekend", 6)}


def stamp(*d):
    return datetime(2026, *d, tzinfo=servertime.CN).timestamp()


def simulate(start, cal, want, energy, days, prefer="growth", crystals=0):
    """每天按 plan 换，过一天加 2 点；周一清次数。返回 {日期: {目标: 次数}}。"""
    out, used, day = {}, {}, start
    for _ in range(days):
        if day.weekday() == 0:
            used = {}
        while day > cal[1]:
            cal = (cal[0] % 4 + 1, cal[1] + 7 * auto._DAY, False)
        got = auto.plan(day, auto.spans(day, cal, want, used), prefer, energy, crystals, 2, 12)
        for oid, n in got.items():
            energy, crystals = auto._spend(energy, crystals, n * {4: 3}.get(oid, 1))
            used[oid] = used.get(oid, 0) + n
        assert energy >= 0 and crystals >= 0
        if got:
            out[day.day] = got
        day, energy = day + auto._DAY, min(12, energy + 2)
    return out


def total(days, oid):
    return sum(d.get(oid, 0) for d in days.values())


class PlanTests(unittest.TestCase):
    def test_full_energy_covers_both_forest_rounds_and_nightmare_waits(self):
        got = simulate(date(2026, 12, 22), FOREST_WEEK, ALL, 12, 7)
        self.assertEqual(got, {22: {2: 12}, 28: {2: 12}})  # 周末能量都留给更新前那轮，噩梦不换

    def test_first_only_leaves_the_last_round(self):
        got = simulate(date(2026, 12, 22), FOREST_WEEK, {2: ("first", 12)}, 12, 7)
        self.assertEqual(got, {22: {2: 12}})

    def test_nine_both_rounds_costs_forest(self):
        first = simulate(date(2026, 12, 15), NINE_WEEK, {**ALL, 3: ("first", 9), 4: ("weekend", 0)}, 12, 14)
        both = simulate(date(2026, 12, 15), NINE_WEEK, {**ALL, 4: ("weekend", 0)}, 12, 14)
        self.assertEqual((total(first, 3), total(first, 2)), (9, 24))
        self.assertEqual((total(both, 3), total(both, 2)), (18, 17))

    def test_growth_first_never_loses_to_nightmare(self):
        for week, end in ((1, 21), (2, 21), (3, 21), (4, 21)):
            cal = (week, date(2026, 12, end), False)
            alone = simulate(date(2026, 12, 15), cal, {k: v for k, v in ALL.items() if k != 4}, 12, 14)
            mixed = simulate(date(2026, 12, 15), cal, ALL, 12, 14)
            self.assertEqual([total(alone, o) for o in (2, 3)], [total(mixed, o) for o in (2, 3)], week)
        gem = simulate(date(2026, 12, 15), (1, date(2026, 12, 21), False), ALL, 12, 7)
        self.assertEqual(total(gem, 4), 3)  # 装备宝石周：下周九宫要 9 点，周末只有 3 次的余量

    def test_nightmare_first(self):
        got = simulate(date(2026, 12, 22), FOREST_WEEK, ALL, 12, 6, prefer="nightmare")
        self.assertEqual(total(got, 4), 5)  # 周五满 12 点，加周六周日各 2 点 = 5 次
        self.assertEqual(got[22], {2: 7})   # 周二花 7 点，周末三天照样够 5 次噩梦；多花 1 点就只剩 4 次
        self.assertEqual([d for d in got if 4 in got[d]], [25, 26, 27])

    def test_crystals_only_on_the_last_day_and_kept_for_the_preferred(self):
        week = auto.spans(date(2026, 12, 26), FOREST_WEEK, {2: ("both", 12)}, {})
        self.assertEqual(auto.plan(date(2026, 12, 26), week, "growth", 3, 50, 2, 12), {2: 3})
        self.assertEqual(auto.plan(date(2026, 12, 27), auto.spans(date(2026, 12, 27), FOREST_WEEK, {2: ("both", 12)}, {}), "growth", 3, 50, 2, 12), {2: 12})
        both = auto.spans(date(2026, 12, 27), FOREST_WEEK, ALL, {2: 12})
        self.assertEqual(auto.plan(date(2026, 12, 27), both, "growth", 10, 0, 2, 12), {})
        self.assertEqual(auto.plan(date(2026, 12, 27), both, "growth", 10, 6, 2, 12), {4: 2})  # 用掉 6 个水晶的量，周一神兽照样 12 次

    def test_nothing_after_the_activity_ended_or_when_already_used(self):
        self.assertEqual(auto.spans(date(2026, 12, 29), (3, END, True), {2: ("both", 12)}, {})["growth"][0:1], [])
        held = auto.spans(date(2026, 12, 15), (1, date(2026, 12, 14), True), ALL, {})["growth"]
        self.assertFalse([s for s in held if s.on(date(2026, 12, 15))])  # 九宫周没更新：不换，但当成明天开始给它留能量
        self.assertEqual((held[0].offer, held[0].first), (3, date(2026, 12, 16)))
        used = auto.spans(date(2026, 12, 28), FOREST_WEEK, {2: ("both", 12)}, {2: 12})["growth"]
        self.assertFalse([s for s in used if s.on(date(2026, 12, 28))])

    def test_late_update_moves_the_last_round(self):
        late = (3, date(2026, 12, 31), False)  # 顺延到周四才结束：周一到周四都是更新前那轮
        days = [d for d in range(22, 32) if any(s.on(date(2026, 12, d)) for s in auto.spans(date(2026, 12, d), late, {2: ("first", 12)}, {})["growth"])]
        self.assertEqual(days, [22, 23, 24, 25, 26, 27])

    def test_nightmare_any_day_still_yields_to_growth(self):
        want = {**ALL, 4: ("any", 6)}
        self.assertEqual(simulate(date(2026, 12, 23), (4, date(2027, 1, 4), False), {4: ("any", 6)}, 12, 1), {23: {4: 4}})
        for week in (1, 2, 3, 4):
            cal = (week, date(2026, 12, 21), False)
            alone = simulate(date(2026, 12, 15), cal, {k: v for k, v in ALL.items() if k != 4}, 12, 14)
            mixed = simulate(date(2026, 12, 15), cal, want, 12, 14)
            self.assertEqual([total(alone, o) for o in (2, 3)], [total(mixed, o) for o in (2, 3)], week)
        self.assertEqual(simulate(date(2026, 12, 22), FOREST_WEEK, want, 12, 1, prefer="nightmare"), {22: {4: 4}})

    def test_spare_only_spends_what_would_overflow(self):
        # 装备宝石周的周二，能量是满的：平时换掉会浪费的，九宫、神兽、周末噩梦都不比只在周末换少
        more = 0
        for prefer in ("growth", "nightmare"):
            for week in (1, 2, 3, 4):
                for energy in (0, 5, 12):
                    for crystals in (0, 300):  # 300 = 用不完；不够用时保证的是四周合计不少，不是每周
                        cal = (week, date(2026, 12, 21), False)
                        a = simulate(date(2026, 12, 15), cal, ALL, energy, 14, prefer, crystals)
                        b = simulate(date(2026, 12, 15), cal, {**ALL, 4: ("spare", 6)}, energy, 14, prefer, crystals)
                        weekend = [sum(n.get(4, 0) for d, n in x.items() if date(2026, 12, d).weekday() >= 4) for x in (a, b)]
                        with self.subTest(prefer=prefer, week=week, energy=energy, crystals=crystals):
                            self.assertEqual([total(a, o) for o in (2, 3)], [total(b, o) for o in (2, 3)])
                            self.assertEqual(*weekend)
                        more += total(b, 4) - total(a, 4)
        self.assertGreater(more, 0)

    def test_spare_leaves_room_for_the_weekend(self):
        gem = (4, date(2027, 1, 4), False)
        full = simulate(date(2026, 12, 21), gem, {4: ("spare", 6)}, 12, 7)
        self.assertEqual(sum(n[4] for d, n in full.items() if d < 25), 1)   # 不换会一直满着：只花 1 次，周末照样 5 次
        self.assertEqual(sum(n[4] for d, n in full.items() if d >= 25), 5)
        self.assertEqual(simulate(date(2026, 12, 24), gem, {4: ("spare", 6)}, 4, 1), {})  # 不会溢出：留着

    def test_nightmare_days_match_the_weekly_double_drop(self):
        self.assertEqual(double_drop.weekdays(state.row("Activity", double_drop.ONLINE_ACTIVITY)), {5, 6, 0})  # 表里周日 = 0


class RunTests(unittest.TestCase):
    """神兽周的周一：每周 12 次、挑战上限 4，日常的 4 次还没打。"""

    def setUp(self):
        self.now, self.energy, self.week, self.used, self.fail, self.order = stamp(12, 28, 12), 12, {}, 0, None, []

    def info(self):
        return {"energy": self.energy, "everyWeekSetting": {"timeEnergy": dict(self.week)},
                "dungeon": {"300101": {"id": 300101, "dailyCount": self.used}} if self.used else {},
                "dungeonTreasure": {"1400200": {"remainCnt": 0}}}

    def handler(self, route, body):
        if route.endswith("copyBuyCountByEnergy"):
            self.used, self.energy = self.used - 1, self.energy - 1
            self.week["2"] = self.week.get("2", 0) + 1
            return {"dungeon": {"id": body["dungeonId"], "dailyCount": self.used}}
        if route.endswith("buyDungeonTreasureCnt"):
            self.energy -= 3
            self.week["4"] = self.week.get("4", 0) + 1
            return {"everyWeekSetting": {"timeEnergy": dict(self.week)}}

    def go(self, options=None, others=None, end=datetime(2026, 12, 28, 23, 59, 59), **extra):
        conn = Fake(self.handler)
        s = new_session(conn, self.info())
        s.bind(load_tasks()[auto.ID])

        def forest(ctx):
            self.order.append("forest")
            if self.fail:
                return TaskResult("forest", "blocked", self.fail)
            self.used = 4
            return TaskResult("forest", "submitted", "神兽已打")

        def drop(ctx):
            self.order.append("drop")
            return TaskResult(double_drop.ID, self.drop, "掉宝")
        every = {"forest": {"levels": [300101]}, "dungeon_nightmare": {"levels": [1]}, "time_boat": {"counts": {"2": 12, "4": 6}, "levels": [3], "times": 9},
                 **(others or {})}
        ctx = TaskContext(s, {**(options or {}), **extra}, all_options=every)
        specs = {"forest": SimpleNamespace(id="forest", title="神兽森林", run=forest, needs=(("levels",),), choices=None),
                 double_drop.ID: SimpleNamespace(run=drop)}
        with (mock.patch.dict(auto.REGISTRY, specs), mock.patch.object(login, "enter", lambda link: self.info()),
              mock.patch.object(type(ctx), "now", property(lambda _: self.now)), mock.patch("zmxy.servertime.now", lambda: self.now),
              mock.patch("zmxy.online.growth_week", return_value=3), mock.patch.object(state, "growth_table_week", return_value=(3, end))):
            return auto._run(ctx, time_boat.Wrote()), conn, ctx

    drop = "submitted"

    def test_exchanges_all_and_fights_ignoring_the_manual_choice(self):
        r, conn, ctx = self.go()
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual((self.week, self.energy, self.used), ({"2": 12}, 0, 4))
        self.assertNotIn("drop", self.order)  # 今天没有噩梦：不领掉宝率
        self.assertNotIn("todo2", ctx.progress)

    def test_too_close_to_midnight_does_not_exchange(self):
        self.now, self.used = stamp(12, 28, 23, 52), 4
        r, conn, _ = self.go()
        self.assertEqual(conn.bodies("copyBuyCountByEnergy"), [])
        self.assertIn("0 点", r.detail)
        self.assertEqual(r.status, "skipped")

    def test_resume_fights_what_was_exchanged(self):
        self.week, self.energy, self.used = {"2": 12}, 0, 1  # 换满了、还剩 3 次没打
        r, conn, _ = self.go(resume_done={"todo2": 1})
        self.assertEqual((r.status, self.used, conn.bodies("copyBuyCountByEnergy")), ("submitted", 4, []))

    def test_bag_full_keeps_the_mark(self):
        self.fail = "背包已满"
        r, _, ctx = self.go()
        self.assertEqual((r.status, ctx.progress.get("todo2")), ("blocked", 1))

    def test_nightmare_needs_the_drop_buff_first(self):
        self.now, self.drop, self.used = stamp(12, 25, 12), "blocked", 4
        r, conn, _ = self.go({"forest": "off", "prefer": "nightmare"})
        self.assertEqual((r.status, self.order, conn.sent), ("blocked", ["drop"], []))
        self.assertIn("掉宝率没领到", r.detail)

    def test_nightmare_any_fights_without_the_buff(self):
        with mock.patch.object(time_boat, "fight_rounds", return_value=TaskResult("x", "submitted", "噩梦已打")) as fight:
            for day, order in ((23, []), (25, ["drop"])):  # 周三不领；周五领不到也照打
                self.now, self.drop, self.order = stamp(12, day, 12), "blocked", []
                r, _, _ = self.go({"forest": "off", "prefer": "nightmare", "nightmare": "any"})
                self.assertEqual((fight.call_args.args[1], self.order), (4, order), r.detail)

    def test_unreadable_state_blocks_without_requests(self):
        for broken in ({"energy": None}, {"week": None}):
            with self.subTest(broken):
                self.setUp()
                self.energy = broken.get("energy", 12)
                if "week" in broken:
                    real = self.info
                    with mock.patch.object(self, "info", lambda: {**real(), "everyWeekSetting": {}}):
                        r, conn, _ = self.go()
                else:
                    r, conn, _ = self.go()
                self.assertEqual((r.status, conn.sent), ("blocked", []), r.detail)
        with mock.patch("zmxy.state.bag_count", return_value=None):
            self.energy = 12
            r, conn, _ = self.go({"crystal": True})
        self.assertEqual((r.status, conn.sent), ("blocked", []))


class SettingTests(unittest.TestCase):
    def test_missing_and_summary(self):
        opts = {"forest": {"levels": [1]}, "time_boat": {"counts": {"2": 12, "4": 0}}, "dungeon_nightmare": {"levels": [1]}}
        self.assertEqual(auto.missing(opts), ["九宫玄塔没选关", "噩梦副本兑换次数没填"])
        self.assertEqual(auto.wanted(opts), {2: ("both", 12)})
        self.assertEqual(auto.summary(opts), "九宫第一轮 · 神兽两轮 · 噩梦周五到周日和溢出时（没填次数）")
        off = {auto.ID: {"nine": "off", "forest": "off", "nightmare": "off"}}
        self.assertEqual((auto.summary(off), len(auto.missing(off))), ("都不换", 1))

    def test_idle_only_when_sure(self):
        opts = {"forest": {"levels": [1]}, "dungeon_nightmare": {"levels": [1]}, "time_boat": {"counts": {"2": 12, "4": 6}}}
        with mock.patch.object(state, "growth_table_week", return_value=(1, datetime(2026, 12, 21, 23, 59, 59))):
            weekend = {**opts, auto.ID: {"nightmare": "weekend"}}
            self.assertTrue(auto.idle(weekend, stamp(12, 16, 12), None))    # 装备宝石周的周三
            self.assertEqual(auto.idle(opts, stamp(12, 16, 12), None), "")  # 可能溢出：登录才知道能量
            self.assertEqual(auto.idle(opts, stamp(12, 18, 12), None), "")  # 周五有噩梦
            self.assertEqual(auto.idle(opts, stamp(12, 23, 12), None), "")  # 表过期了、线上不知道：登录再看


if __name__ == "__main__":
    unittest.main()
