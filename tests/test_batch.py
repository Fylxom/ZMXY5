"""多个账号、存档一起执行（runner.run_batch）：账号级任务只做一次、不同账号同时跑。全部离线。"""

import threading
import unittest
from unittest import mock

from zmxy import core, protocol as p


class AccountWideTests(unittest.TestCase):
    def setUp(self):  # 固定在中午：00:00–00:15 跑时联盟贡献会真的顺延到 00:15，测试就卡住了
        from datetime import datetime
        from zmxy import servertime
        patch = mock.patch.object(servertime, "clock", return_value=datetime(2026, 11, 9, 12, 0))
        patch.start()
        self.addCleanup(patch.stop)

    def test_account_wide_items_run_before_save_tasks(self):
        ran = []
        acc = lambda name, user, tasks: core.Account(name, p.ClientConfig(uid=1, username=user), tasks)
        with mock.patch("zmxy.runner.run_account", side_effect=lambda a, **k: ran.append((a.name, a.tasks)) or []):
            core.run_batch([acc("a1 · 存档 1", "u", ("pet_elf",)),
                            acc("a1 · 账号级 · 存档 2", "u", ("alliance",))])
        self.assertEqual(ran, [("a1 · 账号级 · 存档 2", ("alliance",)), ("a1 · 存档 1", ("pet_elf",))])

    def test_other_save_of_same_login_skips_account_wide_tasks(self):
        ran = []
        acc = lambda name, user, tasks: core.Account(name, p.ClientConfig(uid=1, username=user, record_index=int(name[1:] or 1) - 1), tasks)
        a2 = acc("a2", "u", ("alliance", "pet_elf"))
        with mock.patch("zmxy.runner.run_account", side_effect=lambda a, **k: ran.append((a.name, a.tasks)) or []):
            out = core.run_batch([acc("a1", "u", ("alliance", "pet_elf")), a2, acc("b", "v", ("alliance",))])
        self.assertEqual([x for x in ran if x[0] != "b"], [("a1", ("alliance", "pet_elf")), ("a2", ("pet_elf",))])
        self.assertIn(("b", ("alliance",)), ran)
        self.assertEqual([r.status for r in out[a2.key]], ["skipped"])  # 结果按执行项的 key

    def test_different_logins_run_in_parallel_same_login_in_order(self):
        barrier = threading.Barrier(2, timeout=5)  # 两个不同账号必须同时在跑才能通过
        order = []
        acc = lambda name, user: core.Account(name, p.ClientConfig(uid=1, username=user, record_index=int(name[1:]) - 1), ("pet_elf",))
        accounts = [acc("a1", "u"), acc("a2", "u"), acc("b1", "v")]
        def fake(a, **k):
            if a.name in ("a1", "b1"):
                barrier.wait()
            order.append(a.name)
            return []
        with mock.patch("zmxy.runner.run_account", side_effect=fake):
            out = core.run_batch(accounts)
        self.assertLess(order.index("a1"), order.index("a2"))
        self.assertEqual(list(out), [a.key for a in accounts])

    def test_pause_only_stops_same_login(self):
        acc = lambda name, user: core.Account(name, p.ClientConfig(uid=1, username=user), ("pet_elf",))
        ran = []
        def fake(a, **k):
            ran.append(a.name)
            return [core.TaskResult("t", core.PAUSED, "x")] if a.name == "a1" else []
        with mock.patch("zmxy.runner.run_account", side_effect=fake):
            core.run_batch([acc("a1", "u"), acc("a2", "u"), acc("b1", "v")])
        self.assertEqual(sorted(ran), ["a1", "b1"])


if __name__ == "__main__":
    unittest.main()
