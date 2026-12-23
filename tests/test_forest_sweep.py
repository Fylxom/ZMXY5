"""神兽森林扫荡。全部离线。"""

import unittest
from unittest import mock

from tests.support import all_unlocked, Fake, run
from zmxy import state
from zmxy.core import UncertainOutcome

setUpModule, tearDownModule = all_unlocked()  # 这里不关心关卡解锁


@mock.patch("time.sleep", lambda s: None)
class ForestSweepTests(unittest.TestCase):
    OPT = {"levels": [300101], "times": 2}

    def info(self, **kw):
        base = {"power": 20000, "sweepEnergy": 40, "dungeon": {"300101": {"id": 300101, "passNum": 2, "dailyCount": 0}}}
        return {**base, **kw}

    def sweep_conn(self, energy=40):
        state = {"n": 2, "energy": energy}

        def handler(route, body):
            if route.endswith("sweep"):
                state["n"] += 1
                state["energy"] -= 10
                return {"sweepEnergy": state["energy"], "dungeon": {"300101": {"id": 300101, "passNum": state["n"]}}}
        return Fake(handler)

    def test_sweeps_with_updated_pass_num(self):
        conn = self.sweep_conn()
        r = run("forest", conn, self.info(), self.OPT)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.bodies("sweep"), [{"mid": 300101, "type": 0, "passNum": 2}, {"mid": 300101, "type": 0, "passNum": 3}])
        self.assertNotIn("getPower", conn.routes())  # 登录快照战力已够，不再查询

    def test_pass_num_updates_when_response_dungeon_is_the_single_record(self):
        """真实响应里 dungeon 就是这一关的记录（不是 {关卡id: 记录}）；认不出来 passNum 就不变，第二次请求和第一次一模一样 → 服务器回“重复请求”。"""
        n = {"v": 2}

        def handler(route, body):
            if route.endswith("sweep"):
                n["v"] += 1
                return {"dungeon": {"id": 300101, "dailyCount": 1, "passNum": n["v"]}}
        conn = Fake(handler)
        run("forest", conn, self.info(), self.OPT)
        self.assertEqual([b["passNum"] for b in conn.bodies("sweep")], [2, 3])

    def test_unverified_conditions_send_nothing(self):
        for info in (self.info(dungeon={"300101": {"id": 300101, "passNum": 0, "dailyCount": 0}}),   # 没通关
                     self.info(power=100),                                                           # 战力不够（getPower 也没给）
                     {k: v for k, v in self.info().items() if k != "sweepEnergy"},                   # 读不到能量
                     self.info(dungeon={})):                                                         # 没有该关记录
            conn = self.sweep_conn()
            r = run("forest", conn, info, self.OPT)
            self.assertIn(r.status, ("blocked", "skipped"))
            self.assertEqual(conn.bodies("sweep"), [])

    def test_power_read_from_server_when_snapshot_short(self):
        conn = Fake(lambda route, body: {"p1": 30000, "p2": 100} if route.endswith("getPower") else None)
        r = run("forest", conn, self.info(power=100), {"levels": [300101], "times": 1})
        self.assertEqual(len(conn.bodies("sweep")), 1, r.detail)

    def test_energy_runs_out_and_shared_count(self):
        conn = self.sweep_conn(energy=10)
        run("forest", conn, self.info(sweepEnergy=10), self.OPT)
        self.assertEqual(len(conn.bodies("sweep")), 1)
        conn = self.sweep_conn()
        used = self.info(dungeon={"300101": {"id": 300101, "passNum": 2, "dailyCount": 4}})  # 神兽森林共用 4 次，已用完
        self.assertEqual(run("forest", conn, used, self.OPT).status, "skipped")
        self.assertEqual(conn.bodies("sweep"), [])

    def test_rejection_stops_and_timeout_is_uncertain(self):
        conn = Fake(lambda route, body: "不能速通" if route.endswith("sweep") else None)
        r = run("forest", conn, self.info(), self.OPT)
        self.assertEqual(r.status, "blocked")
        self.assertEqual(len(conn.bodies("sweep")), 1)

        def boom(route, body):
            if route.endswith("sweep"):
                raise TimeoutError("t")
        with self.assertRaises(UncertainOutcome):
            run("forest", Fake(boom), self.info(), self.OPT)


if __name__ == "__main__":
    unittest.main()
