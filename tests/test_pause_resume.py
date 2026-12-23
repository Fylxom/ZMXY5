"""暂停后“继续”：哪些存档、哪些任务接着做，次序怎么排。全部离线。"""

import unittest
import tempfile
from pathlib import Path
from unittest import mock

from zmxy import runner as runner_module
from zmxy import core, protocol as p
from zmxy.core import Account, TaskResult
from zmxy.store import Store


class PendingTests(unittest.TestCase):
    def test_pending_lists_paused_and_unrun_tasks_per_save(self):
        a = Account("a · 存档 1", p.ClientConfig(username="a"), ("dungeon_main", "dungeon_hidden", "dungeon_elite"))
        b = Account("b · 存档 1", p.ClientConfig(username="b"), ("dungeon_main",))
        c = Account("c · 存档 1", p.ClientConfig(username="c"), ("dungeon_main",))
        results = {a.key: [TaskResult("dungeon_main", "submitted"), TaskResult("dungeon_hidden", core.PAUSED)],
                   }
        got = core.pending([a, b, c], results)
        self.assertEqual(got, {a.key: ["dungeon_hidden", "dungeon_elite"], b.key: ["dungeon_main"], c.key: ["dungeon_main"]})

    def test_saves_halted_for_other_reasons_are_not_resumed(self):
        a = Account("a · 存档 1", p.ClientConfig(username="a"), ("dungeon_main", "dungeon_hidden"))
        b = Account("b · 存档 1", p.ClientConfig(username="b"), ("dungeon_main", "dungeon_hidden"))   # 结果未知：后面的任务没跑
        c = Account("c · 存档 1", p.ClientConfig(username="c"), ("dungeon_main",))                    # 登录失败：一个都没跑
        results = {a.key: [TaskResult("dungeon_main", core.PAUSED)],
                   b.key: [TaskResult("dungeon_main", core.UNCERTAIN)],
                   c.key: [TaskResult("login", core.ERROR)]}
        self.assertEqual(core.pending([a, b, c], results), {a.key: ["dungeon_main", "dungeon_hidden"]})

    def test_kicked_unsure_stays_in_breakpoint_and_does_not_block_account(self):
        """被顶号时写请求没等到结果：那一项和后面没做的都进断点（界面标结果未知，继续前问），同账号别的存档也照暂停接着做；
        一般的结果未知照旧整个账号不进断点。"""
        hint = core.TaskResult("dungeon_main", core.UNCERTAIN, "请求结果未知（服务器踢出了当前会话）；" + runner_module.KICK_UNSURE_HINT)
        a = Account("a · 存档 1", p.ClientConfig(username="a"), ("dungeon_main", "dungeon_hidden"))
        a2 = Account("a · 存档 2", p.ClientConfig(username="a", record_index=1), ("dungeon_main",))
        got = core.pending([a, a2], {a.key: [hint]})
        self.assertEqual(got, {a.key: ["dungeon_main", "dungeon_hidden"], a2.key: ["dungeon_main"]})
        plain = core.TaskResult("dungeon_main", core.UNCERTAIN, "请求结果未知（等待响应超时）")
        self.assertEqual(core.pending([a, a2], {a.key: [plain]}), {})
        self.assertEqual(core.pending([a, a2], {a.key: [hint, plain]}), {})  # 同时有一般的结果未知：照旧要用户先核对

    def test_kicked_unsure_holds_later_saves_as_paused(self):
        """run_batch：被顶号的结果未知让同账号后面的存档按暂停顺延（不是“结果未知、核对后手动运行”）。"""
        calls = []

        def kicked(ctx):
            calls.append(ctx.session)
            raise core.UncertainOutcome("scene.x.buy 请求结果未知（服务器踢出了当前会话）")

        specs = {"a": core.TaskSpec("a", "a", kicked)}
        fake = mock.MagicMock()
        fake.__enter__.return_value = fake
        a = Account("a · 存档 1", p.ClientConfig(username="a"), ("a",))
        a2 = Account("a · 存档 2", p.ClientConfig(username="a", record_index=1), ("a",))
        with mock.patch("zmxy.taskdef.load_tasks", return_value=specs), mock.patch("zmxy.session.Session", return_value=fake):
            out = core.run_batch([a, a2])
            left = core.pending([a, a2], out)
        self.assertEqual(len(calls), 1)  # 存档 2 没登录
        self.assertTrue(core.kicked_unsure(out[a.key][0]))
        self.assertEqual(left, {a.key: ["a"], a2.key: ["a"]})

    def test_finished_save_has_no_breakpoint(self):
        a = Account("a · 存档 1", p.ClientConfig(username="a"), ("dungeon_main",))
        self.assertEqual(core.pending([a], {a.key: [TaskResult("dungeon_main", "submitted")]}), {})

    def test_completed_arena_tasks_are_not_requeued_on_later_pause(self):
        a = Account("a", p.ClientConfig(username="a"), ("arena", "pet_arena", "dungeon_main"))
        results = {a.key: [TaskResult("arena", core.SUBMITTED, "已挑战5/5次"),
                            TaskResult("pet_arena", core.SUBMITTED, "已挑战5/5次"),
                            TaskResult("dungeon_main", core.PAUSED)]}
        self.assertEqual(core.pending([a], results), {a.key: ["dungeon_main"]})

    def test_skipped_or_blocked_arena_final_results_are_not_retried(self):
        a = Account("a", p.ClientConfig(username="a"), ("arena", "pet_arena", "dungeon_main"))
        results = {a.key: [TaskResult("arena", core.SKIPPED, "免费次数已用完"),
                            TaskResult("pet_arena", core.BLOCKED, "没有可挑战目标"),
                            TaskResult("dungeon_main", core.PAUSED)]}
        self.assertEqual(core.pending([a], results), {a.key: ["dungeon_main"]})

    def test_unfinished_interleaved_job_survives_settle_and_resumes(self):
        for tid in ("arena", "pet_arena", "tongtian_escort"):
            with self.subTest(tid=tid):
                a = Account("a", p.ClientConfig(username="a"), (tid, "dungeon_main"))
                runner = runner_module._AccountRun(a, None, lambda *args: None)
                runner.chosen = a.tasks
                runner.results = [TaskResult(tid, core.SKIPPED, "进行中", progress={"1": 2}, pending=True),
                                  TaskResult("dungeon_main", core.PAUSED)]
                runner.settle()
                self.assertTrue(runner.results[0].pending)
                self.assertEqual(runner.results[0].progress, {"1": 2})
                self.assertEqual(set(core.pending([a], {a.key: runner.results})[a.key]), set(a.tasks))

    def test_reported_arena_completion_replaces_placeholder_before_breakpoint(self):
        a = Account("a", p.ClientConfig(username="a"), ("arena", "pet_arena", "dungeon_main"))
        runner = runner_module._AccountRun(a, None, lambda *args: None)
        runner.chosen = a.tasks
        runner.results = [TaskResult("arena", core.SKIPPED, pending=True),
                          TaskResult("dungeon_main", core.PAUSED)]
        for tid in ("arena", "pet_arena"):
            runner.show(a, TaskResult(tid, core.SUBMITTED, "已挑战5/5次"), True)
        runner.settle()
        self.assertEqual(core.pending([a], {a.key: runner.results}), {a.key: ["dungeon_main"]})

    def test_saved_resume_round_does_not_execute_completed_arena_jobs(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "settings.json")
            acc = {"username": "a", "saves": {"1": {"tasks": ["arena", "pet_arena", "dungeon_main"]}}}
            store.accounts.append(acc)
            a = Account(store.slot_name("a", 1), p.ClientConfig(username="a"), tuple(acc["saves"]["1"]["tasks"]))
            runner = runner_module._AccountRun(a, None, lambda *args: None)
            runner.chosen = a.tasks
            runner.results = [TaskResult(t, core.SUBMITTED) for t in ("arena", "pet_arena")]
            runner.results.append(TaskResult("dungeon_main", core.PAUSED))
            runner.settle()
            store.add_resume(acc, 1, core.pending([a], {a.key: runner.results})[a.key])
            store.save()
            restored = Store(store.path)
            with mock.patch.object(restored, "to_account", return_value=a):
                resumed = restored.resume_accounts({}, lambda acc: None)
            self.assertEqual([x.tasks for x in resumed], [("dungeon_main",)])

    def test_completed_escort_is_not_requeued_either(self):
        a = Account("a", p.ClientConfig(username="a"), ("tongtian_escort", "dungeon_main"))
        results = {a.key: [TaskResult("tongtian_escort", core.SUBMITTED), TaskResult("dungeon_main", core.PAUSED)]}
        self.assertEqual(core.pending([a], results), {a.key: ["dungeon_main"]})


if __name__ == "__main__":
    unittest.main()


class OrderTests(unittest.TestCase):
    def test_task_order_keeps_first_last_terminal_with_account_wide_priority(self):
        a = Account("a", None, ("pet_elf", "shanfa_like", "double_drop", "growth_road", "online_welfare"))
        self.assertEqual(core.task_order(a), ["double_drop", "shanfa_like", "pet_elf", "growth_road", "online_welfare"])

    def test_growth_road_and_limited_quest_run_last_daily_quest_claims_in_run(self):
        a = Account("a", None, ("growth_road", "daily_quest", "limited_quest", "dungeon_main", "pet_elf"))
        order = core.task_order(a)
        self.assertEqual(set(order[-2:]), {"growth_road", "limited_quest"})
        self.assertEqual(order, sorted(order[:-2], key=core.display_rank) + order[-2:])
        self.assertIsNone(core.load_tasks()["daily_quest"].finale)  # 打完勾选的关当场领，不等别的任务


class SettleKeepsPauseTests(unittest.TestCase):
    def test_placeholder_result_that_paused_stays_paused(self):
        """任务回“稍后再来”的占位结果、同一步又碰上背包满：结果是暂停，收尾不能把它定成跳过。"""
        fake = mock.MagicMock()
        fake.__enter__.return_value = fake

        def later(ctx):
            ctx.session.bag_full = True
            return TaskResult("a", core.SUBMITTED, "禁赛中，稍后再来", pending=True, retry_in=60)

        specs = {"a": core.TaskSpec("a", "a", later), "b": core.TaskSpec("b", "b", lambda c: TaskResult("b", core.SUBMITTED))}
        with mock.patch("zmxy.taskdef.load_tasks", return_value=specs), mock.patch("zmxy.session.Session", return_value=fake):
            res = core.run_account(Account("n", p.ClientConfig(uid=1, username="u"), tasks=("a", "b")))
        self.assertEqual([(r.task, r.status, r.pending) for r in res], [("a", core.PAUSED, False)])


if __name__ == "__main__":
    unittest.main()
