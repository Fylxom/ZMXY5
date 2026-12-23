"""开始和停止执行：后台线程、各账号的忙闲、断点继续、验证码和 Cookie 的线程交接。"""

from __future__ import annotations

import threading
from dataclasses import replace
from typing import Any, Callable, Iterable

from .. import core, login, protocol as p
from ..dialogs import CaptchaDialog
from ..logtext import fold
from ..widgets import ask_choice, ask_confirm, notice
from .rules import READERS, Job, narrow_tasks, run_items, shown_name


SCOPE_NAMES = {"slot": "当前存档", "current": "当前账号", "all": "全部账号"}


def read_error(exc: Exception) -> str:
    """只读登录失败的说明：登录/网络错误翻译成用户能看懂的话。"""
    return login.explain(exc) if isinstance(exc, p.AllianceError) else f"{type(exc).__name__}: {exc}"


class RunningMixin:
    def _busy(self, user: str | None = None) -> bool:
        """这个登录账号（默认当前选中的）现在能不能登录：有执行在跑，或者刚打开、游戏更新还没检查完（表可能要换，见 opening）。"""
        return self._checking or self._running(user)

    def _busy_why(self, running: str) -> str:
        """因为 _busy 没做时给用户看的话。running：是因为有执行在跑时怎么说。"""
        return "正在检查游戏更新，几秒后再试" if self._checking else running

    def _running(self, user: str | None = None) -> bool:
        """这个登录账号（默认当前选中的）有没有执行在跑。别的账号在跑不算：各账号互不影响。"""
        user = self._user() if user is None else user
        return any(user in job.users for job in self.jobs)

    def _owner(self, users: Iterable[str]) -> str:
        """系统行的账号列：这次执行占着的账号（按账号列表顺序，“、”隔开），只看某个账号的日志时只出现在它自己那里。"""
        users = set(users)
        names = [self.store.label(a) for a in self.store.accounts if a.get("username", "") in users]
        return "、".join(dict.fromkeys(names)) or "—"

    def _can_task(self) -> bool:
        """当前账号能不能点任务的“执行”：没在跑，或者在跑的是可以插任务的执行（护送经书等船）。"""
        return not self._busy() or core.hosting(self._user()) is not None

    def _read_target(self) -> tuple[dict[str, Any], int, Any] | None:
        """只读按钮（自动配置、时光之舟“读取”）共同的开头：能读就返回（账号条目, 存档, 执行项）。"""
        if self._busy() or not self._require_account():
            return None
        acc, slot = self._acc(), self.slot
        try:
            return acc, slot, self.store.to_account(acc, self._cookie_saver(acc), slot)
        except Exception as exc:
            notice(self, "账号配置错误", str(exc))
            return None

    def _spawn(self, work: Callable[[], None], users: Iterable[str], stop: threading.Event | None = None, timed: frozenset[tuple] = frozenset()) -> None:
        """开一个后台线程跑 work，占着 users 这些登录账号直到它结束（结束时发 jobdone）。timed：见 Job.timed。"""
        job = Job(frozenset(users), stop, timed)
        self.timed_names |= timed

        def body() -> None:
            try:
                work()
            finally:  # 无论怎么结束都要通知主线程，否则按钮会一直灰着
                self.events.put(("jobdone", job))

        self.jobs.append(job)
        self._refresh_busy()
        threading.Thread(target=body, daemon=True).start()

    def _stop_or_resume(self) -> None:
        """停止只管当前选中账号所在的那次执行；别的账号各自在跑的不受影响。"""
        jobs = [job for job in self.jobs if self._user() in job.users and job.stop is not None]
        if jobs:
            live = [self.specs[t] for t in sorted({t for job in jobs for t in core.engaged(job.stop)}) if t in self.specs]
            if live:  # 正打着一场（世界Boss、联盟Boss、斗神大会、灵宠乱斗）：问打完这场再停还是立即停。还在匹配、等房间的不问，直接停
                self._ask_stop(jobs, live)
                return
            for job in jobs:
                self._add_log(self._owner(job.users), "停止", "info", "点了停止")
                job.stop.set()
            self._hold_after_stop(jobs)
        elif not self._busy() and (self.store.has_resume() or self._has_held()):
            self.resume()

    def _hold_after_stop(self, jobs: list[Job]) -> None:
        """同一时刻到点的几个定时排着队：停下这一个，后面的先放着，不然要一个个点停止（用户 2026-12-08）。点“继续”再做。"""
        users = frozenset(u for job in jobs for u in job.users)
        if names := self._hold_queued(users):
            self._add_log(self._owner(users), "停止", "info", "排着队的定时先不做，点「继续」再做；" + fold("、".join(names)))

    def _ask_stop(self, jobs: list[Job], live: list[core.TaskSpec]) -> None:
        names = "、".join(s.title for s in live)
        notes = "\n".join(f"· {s.title}：{s.force_warning}" for s in live if s.force_warning)
        answer = ask_choice(
            self, "停止", f"「{names}」正打着一场。\n\n打完这场再停：这一场照常打完、结算，然后停下，后面的任务不再做。\n"
            f"立即停止：马上中断。" + (f"\n{notes}" if notes else ""), (("立即停止", "stop"), ("打完这场再停", "primary")), "取消")
        if answer is None:
            return
        for job in jobs:
            if job not in self.jobs:  # 弹窗期间任务可能已经自己结束
                continue
            if answer == 1:
                self._add_log(self._owner(job.users), "停止", "info", "点了停止：打完这场再停")
                core.stop_after(job.stop)
            elif any(t in self.specs and self.specs[t].long_running for t in core.engaged(job.stop)):
                self._add_log(self._owner(job.users), "停止", "info", "点了停止：立即停止")  # 斗神大会、灵宠乱斗一场要等几分钟才响应普通停止：强制断开
                core.force_stop(job.stop)
            else:
                job.stop.set()
        self._hold_after_stop([job for job in jobs if job in self.jobs])

    def _sync_stop_btn(self, busy: bool = False) -> None:
        """运行中 = 停止；空闲且有断点（或停止时放着的定时）= 继续；否则停止（灰）。"""
        if not busy and (self.store.has_resume() or self._has_held()):
            self.btn_stop.set_text("继续", "primary")
            self.btn_stop.set_enabled(not self._checking)
        else:
            self.btn_stop.set_text("停止", "stop")
            self.btn_stop.set_enabled(busy)

    def resume(self) -> None:
        """从各存档的断点接着做。"""
        if self.jobs:  # 断点是全部账号一起接着做的：有账号还在跑就先等它
            notice(self, "提示", "还有账号在执行，结束后再点「继续」")
            return
        if unsure := self.store.unsure_items():
            names = "\n".join(f"  {self.store.slot_name(self.store.label(acc), slot)}「{self.specs[t].title if t in self.specs else t}」"
                              for acc, slot, t in unsure)
            redo = ask_confirm(self, "先核对结果未知的任务",
                               f"被顶号时这几项的最后一步没等到结果，接着做可能会再做一遍：\n{names}\n\n"
                               "请先在游戏里看一眼。确实没做成就一起继续；已经做成了（或拿不准）就跳过它们，其余照常继续。",
                               "没做成，一起继续", "跳过它们")
            if not redo:
                for acc, slot, t in unsure:
                    self.store.drop_resume(acc, slot, t)
                self.store.save()
        try:
            accounts = self.store.resume_accounts(self.wide, self._cookie_saver)
        except Exception as exc:
            notice(self, "账号配置错误", str(exc))
            return
        accounts = self._with_peers(accounts)
        self.store.clear_resumes()  # 再次暂停时会重新记下
        self.store.save()
        if accounts:
            self._launch(accounts, "接着上次没做完的：")
        self._resume_held()
        self._sync_stop_btn(bool(self.jobs))

    def _resume_held(self) -> None:
        """停止时放着的定时接回队列；断点那次执行占着账号的，等它做完再轮到。"""
        if names := self._release_held():
            self._timed_note("定时", "info", "接着做上次停止时放着的定时；" + fold("、".join(names)))
            self._tick_timers()

    def _jump_to_log(self, stay: bool = False) -> None:
        """开始执行（或把任务插进正在进行的执行）自动切到日志；时光之舟只兑换时留在周常页（stay），兑换并挑战照常跳。设置窗口里可以关，没存过 = 开。"""
        if not stay and self._ui().get("jump", True) is not False:
            self.page.set("log")
            self._show_page()

    def _launch(self, accounts: list, label_: str, stay: bool = False, timed: frozenset[tuple] = frozenset()) -> None:
        stop = threading.Event()  # 每次执行各有各的停止标志
        users = {a.config.username for a in accounts}
        first = not any(job.stop is not None for job in self.jobs)  # 之前没有账号在执行：“全部账号”页也显示这次开始
        self._add_log(self._owner(users), "系统", "info", f"{label_}开始执行，共 {sum(len(a.tasks) for a in accounts)} 项", everywhere=first)
        self._jump_to_log(stay)
        self._spawn(lambda: self._work(accounts, stop), users, stop, timed)

    def _with_peers(self, accounts: list) -> list:
        """执行项带上按（登录名, 存档）找别的账号的函数（_peers_ready，在主线程里调）。不挑任务，每一项都带：执行途中插进来的任务用的是那次执行的。"""
        if not accounts:
            return []
        peers = self._peers_ready()
        return [replace(a, peers=peers) for a in accounts]

    def start(self, only: str | None = None, here: bool = False, what: str = "", stay: bool = False, tasks: list[str] | None = None) -> None:
        """only：只执行这一个任务（忽略勾选状态）；None = 执行已勾选的全部任务。
        单个任务（only）只对当前账号的当前存档或账号级目标存档，不看范围；here：其他情况也只对当前账号；what：确认框里的说明；tasks：只执行这几个任务（普通任务按当前存档，账号级任务按目标存档，不看勾选，不弹确认）。
        正在执行的账号不再另开一次：它在跑的是可以插任务的执行（护送经书等船）就把任务插进去，否则跳过；其他账号照常开始。"""
        picked = self._picked_accounts(all_scope=self.scope.get() == "all" and not here and not only)
        if not picked:
            notice(self, "提示", "请先添加并选择账号")
            return
        specific = bool(only or tasks)  # 单个/指定任务：忽略勾选
        if not specific:
            self._auto_open()
        try:
            accounts = run_items(self.store, picked, self._save_accounts(picked, specific), self.specs, self.wide, self._cookie_saver,
                                 only, tasks)  # “其他”账号级任务先于各存档日常任务（和手机执行器同一份规则）
        except Exception as exc:
            notice(self, "账号配置错误", str(exc))
            return
        accounts = self._with_peers(accounts)
        if not accounts:
            notice(self, "提示", "所选账号没有勾选任务")
            return
        if (what or not specific) and not self._confirm_start(what):  # 单个任务只对当前账号的当前存档，不再确认
            return
        self._begin(accounts, specific, stay)

    def _picked_accounts(self, all_scope: bool) -> list[dict[str, Any]]:
        if all_scope:
            return list(self.store.accounts)
        return [self._acc()] if self.current is not None else []

    def _begin(self, accounts: list, specific: bool, stay: bool) -> None:
        """空闲的账号开始执行；在跑的账号插任务或跳过。"""
        fresh = [a for a in accounts if not self._busy(a.config.username)]
        refused, inserted = self._insert_busy([a for a in accounts if a not in fresh])
        if refused and specific and not fresh:  # 点的是单个任务却没做成：弹出来说明原因
            notice(self, "提示", "\n".join(refused))
        if not fresh:
            if inserted:
                self._jump_to_log(stay)
            return
        self.store.clear_resumes()  # 重新执行 = 作废旧断点
        self.store.save()
        self._launch(fresh, "", stay)

    def _save_accounts(self, picked: list[dict[str, Any]], one_save: bool) -> list:
        """各存档的执行项。one_save：单个/指定任务，只要当前查看的存档（忽略勾选）。"""
        if one_save:
            return [self.store.to_account(a, self._cookie_saver(a), self.slot) for a in picked]
        if self.scope.get() == "slot":  # 当前存档：只跑正在查看的这个存档的勾选
            return [x for a in picked for x in self.store.run_accounts(a, self._cookie_saver(a), [self.slot])]
        return [x for a in picked for x in self.store.run_accounts(a, self._cookie_saver(a))]  # 每个勾选了任务的存档各登录一次

    def _narrow_tasks(self, accounts: list, only: str | None, tasks: list[str] | None) -> list:
        """各存档的执行项只留这次要做的任务（规则在 rules.narrow_tasks，手机执行器也用）。"""
        return narrow_tasks(accounts, self.specs, self.wide, only, tasks)

    def _confirm_start(self, what: str) -> bool:
        if what:
            return ask_confirm(self, "确认兑换", f"{what}，继续？", "兑换", "取消")
        return ask_confirm(self, "确认执行", f"将对{SCOPE_NAMES[self.scope.get()]}执行，继续？", "执行", "取消")

    def _insert_busy(self, busy: list) -> tuple[list[str], bool]:
        """正在执行的账号：能插就插，不能插记下原因。返回（没做成的说明, 有没有插进去的）。"""
        refused, inserted = [], False
        for a in busy:
            name, titles = shown_name(a), "、".join(self._title(t) for t in a.tasks)
            why = core.inject(a) if core.hosting(a.config.username) is not None else "这个账号正在执行任务，结束后再试"
            if why is None:
                inserted = True
                self._add_log(name, "系统", "info", f"「{titles}」插进正在做的执行里一起做")
            else:
                refused.append(f"{name}：{why}")
                self._add_log(name, "系统", "info", f"「{titles}」没有执行：{why}")
        return refused, inserted

    def _ask_captcha(self, image: bytes) -> str | None:
        """在工作线程里调用：请主线程弹出验证码框，阻塞到用户回答（或超时放弃）。"""
        if self.background:
            return None  # 无人值守不弹验证码，也不等待五分钟或盲目重试
        box: dict[str, Any] = {"done": threading.Event(), "answer": None}
        self.events.put(("captcha", (image, box)))
        box["done"].wait(300)
        return box["answer"]

    def _show_captcha(self, image: bytes, box: dict[str, Any]) -> None:
        dialog = CaptchaDialog(self, image)
        dialog.run()
        box["answer"] = dialog.answer
        box["done"].set()

    def _cookie_saver(self, acc: dict[str, Any]) -> Callable[[str], None]:
        def save(cookie: str) -> None:  # 在工作线程里调用，只入队，真正写盘在主线程
            self.events.put(("cookie", (acc, cookie)))
        return save

    def _work(self, accounts: list, stop: threading.Event, door: core.Door | None = None) -> None:
        """door：刚读过次数的那次登录，接着用（周常定时）。同账号还有定时排着队，做完先不下线，下一项接着用。"""
        users = {a.config.username for a in accounts}
        try:
            results = core.run_batch(accounts, stop=stop, door=door,
                                     more=lambda: any(acc.get("username") in users for acc, _slot, _tid in self.timer_queue),
                                     emit=lambda who, r: self.events.put(("result", (who, r))))  # 结果带着执行项：主线程按 who.key 找回存档
            if any(r.status == core.PAUSED or core.kicked_unsure(r) for rs in results.values() for r in rs):
                unsure = [(key, r.task) for key, rs in results.items() for r in rs if core.kicked_unsure(r)]
                self.events.put(("paused", (core.pending(accounts, results), unsure)))
        except core.ForceStop:  # 强制停止的异常恰好落在任务之外：照常收尾
            pass
        except Exception as exc:
            self.events.put(("fatal", f"{type(exc).__name__}: {exc}"))

    def _busy_now(self) -> tuple:
        return self._user(), self._busy(), self._can_task(), bool(self.jobs)

    def _refresh_busy(self) -> None:
        """按当前选中账号的状态刷按钮：它在执行就变灰（别的账号在跑不管）；在跑的执行可以插任务时，“只执行”、兑换、查询照样能点。"""
        self._busy_sig = sig = self._busy_now()
        _user, busy, can, any_job = sig
        self.btn_run.set_enabled(not busy)
        self.btn_one.set_enabled(can and self.picked_task is not None)
        for key, btn in self.exec_btns.items():
            btn.set_enabled(not busy if key in READERS else can)
        self._sync_stop_btn(self._running())
        self.pill.set_busy(any_job)
