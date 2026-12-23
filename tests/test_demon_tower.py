"""镇妖塔。全部离线。"""

import unittest

from tests.support import Fake, new_session, run, Together, TOWER_IDS, tower_state
from zmxy.core import load_tasks, TaskContext, UncertainOutcome


class TowerServer:
    """一个最小的镇妖塔服务器：begin 第一层扣 1 次，end 推进 index。"""

    def __init__(self, count=1, layer=1, drops=True, fail=None):
        self.count, self.layer, self.index, self.drops, self.fail = count, layer, -1, drops, fail
        self.begun = False

    def __call__(self, route, body):
        name = route.rsplit(".", 1)[1]
        if self.fail == name:
            return "服务器拒绝"
        if name == "switchToLayer":
            if body["layer"]:
                self.layer = body["layer"]
            return tower_state(self.layer, self.index, self.count)
        if name == "beginChallenge":
            assert body == {"type": 0}
            if not self.begun:
                self.count, self.begun = self.count - 1, True
            return tower_state(self.layer, self.index, self.count)
        if name == "endChallenge":
            self.index += 1
            if self.index == 4:
                self.begun, self.index = False, -1
                self.index_after = 4
            return {**tower_state(self.layer, self.index if self.index >= 0 else 4, self.count),
                    **({"give": [{"itemId": 101045121, "count": 1, "dropIndex": self.index}]} if self.drops else {})}
        if name == "getReward":
            return {"give": [{"itemId": 101045121, "count": 1}]}


class DemonTowerTests(unittest.TestCase):
    OPT = {"levels": [1], "times": 1}

    def test_full_group(self):
        server = TowerServer()
        conn = Fake(server)
        r = run("demon_tower", conn, {}, self.OPT)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertIn("5 小层", r.detail)
        self.assertIn("×5", r.detail)  # 每层 1 个：结算的 give 和 getReward 的回执是同一份，不能算成 10
        self.assertEqual(conn.routes().count("beginChallenge"), 5)
        self.assertEqual(conn.routes().count("endChallenge"), 5)
        self.assertEqual(conn.routes().count("getReward"), 5)
        self.assertEqual(server.count, 0)
        # 小层之间不能再切层组：switchToLayer 只在开头和结尾各一次
        self.assertEqual(conn.routes().count("switchToLayer"), 2)

    def test_no_free_count_and_unselected(self):
        conn = Fake(TowerServer(count=0))
        self.assertEqual(run("demon_tower", conn, {}, self.OPT).status, "skipped")
        self.assertNotIn("beginChallenge", conn.routes())
        self.assertEqual(run("demon_tower", conn, {}, {"levels": [], "times": 1}).status, "skipped")
        self.assertEqual(run("demon_tower", conn, {}, {"levels": [999], "times": 1}).status, "blocked")

    def test_locked_layer_not_switched(self):
        conn = Fake(TowerServer())
        r = run("demon_tower", conn, {}, {"levels": [16], "times": 1})
        self.assertEqual(r.status, "blocked")
        self.assertEqual(conn.routes(), ["switchToLayer"])

    def test_unknown_count_blocks(self):
        conn = Fake(lambda route, body: {"demonTower": {"cur": {"layer": 1, "index": -1, "towerIds": TOWER_IDS}}})
        self.assertEqual(run("demon_tower", conn, {}, self.OPT).status, "blocked")
        self.assertNotIn("beginChallenge", conn.routes())

    def test_extra_count_consumed_stops(self):
        server = TowerServer(count=3)
        def handler(route, body):
            out = server(route, body)
            if route.endswith("beginChallenge") and server.index == 0:
                server.count -= 1  # 第二层又多扣一次
                out = tower_state(server.layer, server.index, server.count)
            return out
        conn = Fake(handler)
        r = run("demon_tower", conn, {}, self.OPT)
        self.assertEqual(r.status, "blocked")
        self.assertEqual(conn.routes().count("beginChallenge"), 2)

    def test_reward_without_give_stops(self):
        server = TowerServer()
        def handler(route, body):
            return {} if route.endswith("getReward") else server(route, body)
        conn = Fake(handler)
        r = run("demon_tower", conn, {}, self.OPT)
        self.assertEqual(r.status, "blocked")
        self.assertEqual(conn.routes().count("beginChallenge"), 1)  # 没有 give 发放记录，不继续下一层

    def test_drops_of_a_floor_are_claimed_together(self):
        """一层掉几样：一起领；有一样被拒，其余的照样领到，然后停下。"""
        server = TowerServer()

        def handler(route, body):
            out = server(route, body)
            if route.endswith("endChallenge"):
                out["give"] = [{"itemId": 101045121, "count": 1, "dropIndex": i} for i in range(3)]
            return "灵符背包已满" if route.endswith("getReward") and body == {"index": 1} else out
        conn = Together(handler)
        r = run("demon_tower", conn, {}, self.OPT)
        self.assertEqual(r.status, "blocked")
        self.assertIn("灵符背包已满", r.detail)
        self.assertEqual(conn.batches, [[("getReward", {"index": i}) for i in range(3)]])
        self.assertEqual(conn.routes().count("beginChallenge"), 1)

    def test_end_timeout_is_uncertain_and_never_resent(self):
        server = TowerServer()
        def handler(route, body):
            if route.endswith("endChallenge"):
                raise TimeoutError("t")
            return server(route, body)
        conn = Fake(handler)
        with self.assertRaises(UncertainOutcome):
            run("demon_tower", conn, {}, self.OPT)
        self.assertEqual(conn.routes().count("endChallenge"), 1)

    def test_bag_full_mid_group_counts_as_one_group_on_resume(self):
        """背包满停在第 2 组中途：次数已扣，这一组算已打；设置 5 次，继续时只再打 3 组。"""
        server, full = TowerServer(count=5), [True]
        def handler(route, body):
            if route.endswith("getReward") and full[0] and server.count == 3 and server.index == 1:
                return "灵符背包已满"
            return server(route, body)
        ctx_progress = {}
        def go(options):
            conn = Fake(handler)
            s = new_session(conn, {})
            s.bind(load_tasks()["demon_tower"])
            ctx = TaskContext(s, options)
            r = load_tasks()["demon_tower"].run(ctx)
            ctx_progress.clear(); ctx_progress.update(ctx.progress)
            return r, conn
        r, _ = go({"levels": [1], "times": 5})
        self.assertEqual(r.status, "blocked")
        self.assertIn("背包已满", r.detail)
        self.assertEqual(ctx_progress, {"1": 2})
        self.assertEqual(server.count, 3)
        full[0] = False
        server.begun, server.index = False, -1  # 重新登录后服务器从新的一组开始
        r, conn = go({"levels": [1], "times": 5, "resume_done": dict(ctx_progress)})
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertIn("打了 3 组", r.detail)
        self.assertEqual(server.count, 0)
        r, conn = go({"levels": [1], "times": 5, "resume_done": {"1": 5}})
        self.assertEqual((r.status, conn.sent), ("skipped", []))

    def test_only_free_type_zero(self):
        conn = Fake(TowerServer())
        run("demon_tower", conn, {}, self.OPT)
        self.assertTrue(all(b == {"type": 0} for b in conn.bodies("beginChallenge")))


if __name__ == "__main__":
    unittest.main()
