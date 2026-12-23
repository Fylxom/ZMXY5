"""同物归库：隔几个任务做一次、做完怎么报、设置怎么存。全部离线。"""

import unittest
from unittest import mock

from zmxy import core, protocol as p
from zmxy.store import Store
from zmxy.tasks import warehouse_sync


class TidyScheduleTests(unittest.TestCase):
    class FakeSession:
        def __init__(self, *a, **k):
            self.carry = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def bind(self, spec):
            pass

    def run_with(self, tidy, n=5):
        calls = []
        registry = {f"t{i}": core.TaskSpec(f"t{i}", f"t{i}", lambda ctx, i=i: calls.append(f"t{i}") or core.TaskResult(f"t{i}", "submitted"))
                    for i in range(n)}
        fake = core.TaskSpec(warehouse_sync.ID, warehouse_sync.ID, lambda ctx: calls.append("tidy") or core.TaskResult(warehouse_sync.ID, "submitted"))
        acc = core.Account("a", p.ClientConfig(uid=1, username="u"), tuple(registry), tidy=tidy)
        with mock.patch("zmxy.session.Session", self.FakeSession), mock.patch("zmxy.taskdef.load_tasks", return_value=registry), \
                mock.patch.object(warehouse_sync, "SPEC", fake):
            core.run_account(acc)
        return calls

    def test_off(self):
        self.assertEqual(self.run_with(None), ["t0", "t1", "t2", "t3", "t4"])

    def test_zero_runs_once_at_end(self):
        self.assertEqual(self.run_with(0), ["t0", "t1", "t2", "t3", "t4", "tidy"])

    def test_every_n(self):
        self.assertEqual(self.run_with(2), ["t0", "t1", "tidy", "t2", "t3", "tidy", "t4"])
        self.assertEqual(self.run_with(1, 2), ["t0", "tidy", "t1", "tidy"])

    def test_can_run_alone(self):
        calls = []
        fake = core.TaskSpec(warehouse_sync.ID, warehouse_sync.ID, lambda ctx: calls.append("tidy") or core.TaskResult(warehouse_sync.ID, "submitted"))
        acc = core.Account("a", p.ClientConfig(uid=1, username="u"), (warehouse_sync.ID,))
        with mock.patch("zmxy.session.Session", self.FakeSession), mock.patch("zmxy.taskdef.load_tasks", return_value={}),                 mock.patch.object(warehouse_sync, "SPEC", fake):
            out = core.run_account(acc)
        self.assertEqual(calls, ["tidy"])
        self.assertEqual([r.status for r in out], ["submitted"])


class TidyRunTests(unittest.TestCase):
    class Ctx:
        def __init__(self, resp):
            self.resp = resp
            self.sent = None

        def request(self, route, body):
            self.sent = (route, body)
            return self.resp

    def test_nothing_moved(self):
        ctx = self.Ctx({"moved": []})
        r = warehouse_sync.run(ctx)
        self.assertEqual(ctx.sent, (warehouse_sync.ROUTE, {"operateType": 1}))
        self.assertEqual((r.status, r.detail), ("skipped", "没有能归库的道具"))

    def test_moved(self):
        r = warehouse_sync.run(self.Ctx({"moved": [{"id": 101026007, "count": 3}]}))
        self.assertEqual(r.status, "submitted")
        self.assertIn("×3", r.detail)


class TidyTwiceTests(unittest.TestCase):
    def test_second_login_does_not_repeat_the_first_result(self):
        """一个存档分两次登录做（先做任务，别的存档做完后再回来做在线任务），两次最后各归一次库：第二次没东西可归，不能把第一次的结果又报一遍。
        在线任务自己的结果照旧并进它先前那一行。"""
        from zmxy import runner
        from zmxy.core import Account
        step = lambda tid, text: lambda ctx: core.TaskResult(tid, core.SUBMITTED, text)
        specs = {"f": core.TaskSpec("f", "f", step("f", "做了"), last=True, stage=step("f", "在线领了")),
                 "w": core.TaskSpec("w", "w", step("w", "在线福利"), terminal=True, after_saves=lambda now: True)}
        moved = iter([[{"id": 101026007, "count": 3}], [], []])

        def session(config, *a, **k):
            fake = mock.MagicMock()
            fake.__enter__.return_value = fake
            fake.bag_full = False
            return fake
        accounts = [Account(f"存档{i}", p.ClientConfig(uid=1, username="u", record_index=i), tasks=("f", "w") if i == 1 else ("f",), tidy=0 if i == 1 else None)
                    for i in (1, 2)]
        told = []
        with mock.patch("zmxy.taskdef.load_tasks", return_value=specs), mock.patch("zmxy.session.Session", side_effect=session), \
                mock.patch.object(runner.TaskContext, "request", lambda *a, **k: {"moved": next(moved)}):
            out = core.run_batch(accounts, emit=lambda who, r: told.append((who.key, r.task, r.status, r.detail)))
        key = accounts[0].key
        tidied = [(s, d) for k, t, s, d in told if k == key and t == warehouse_sync.ID and s != core.PROGRESS]
        self.assertEqual([s for s, _ in tidied], [core.SUBMITTED, core.SKIPPED])
        self.assertEqual([r.status for r in out[key] if r.task == warehouse_sync.ID], [core.SUBMITTED, core.SKIPPED])
        self.assertEqual([r.detail for r in out[key] if r.task == "f"], ["做了；在线领了"])


class TidyStoreTests(unittest.TestCase):
    def test_mapping(self):
        from zmxy import dungeon
        self.assertEqual(dungeon.item_name(210010015), "灵生·天市符")  # 符文不在 Prop 表里
        self.assertIsNone(dungeon.item_name(1))
        f = Store.tidy_every
        self.assertIsNone(f({}))
        self.assertIsNone(f({"tidy": {"on": False, "every": 3}}))
        self.assertEqual(f({"tidy": {"on": True, "every": 3}}), 3)
        self.assertEqual(f({"tidy": {"on": True, "every": 0}}), 0)
        self.assertEqual(f({"tidy": {"on": True}}), 0)


if __name__ == "__main__":
    unittest.main()
