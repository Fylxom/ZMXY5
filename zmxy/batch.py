"""多个执行项一起做：不同登录账号并行，同一账号的几个存档排着做（账号级任务只做一次、顺延和放最后的任务怎么排），以及暂停后还剩哪些没做。

一个执行项怎么做见 runner.run_account。
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from datetime import datetime
from typing import Any, Callable, Iterable, Mapping

from . import runner, servertime, taskdef
from .activity import stopping
from .context import Account
from .door import Door
from .runner import SKIP_HALTED, SKIP_STOPPED, SKIP_UNFINISHED, SKIP_WOUND, Watch, combine
from .taskdef import (ERROR, FORCE_STOP_HINT, PAUSED, PROGRESS, SKIPPED, UNCERTAIN, ForceStop, TaskResult, TaskSpec, kicked_unsure, run_order)

_SKIP_REPEAT = "同一账号的另一个存档已执行，本存档不重复"
_SKIP_WAIT_STOPPED = "等待期间用户停止，本任务未执行"

# 排在后面的任务轮到时，同账号已经中断了的说明：{中断原因: (状态, 说明)}
_DEFERRED_HELD = {
    "paused": (PAUSED, "已顺延；同账号其他任务暂停，请点击“继续”后重试"),
    "uncertain": (SKIPPED, "同账号其他任务结果未知，本任务未执行；核对后再手动运行"),
    "stopped": (SKIPPED, "用户停止，本任务未执行"),
}
_LAST_HELD = {
    "paused": (PAUSED, "同账号其他存档任务暂停，在线任务未执行"),
    "uncertain": (SKIPPED, "同账号其他任务结果未知，在线任务未执行；核对后再手动运行"),
    "stopped": (SKIPPED, "用户停止，在线任务未执行"),
}
# 任务其实没执行（被停止、前面中断、同账号结果未知……）的跳过说明：手机执行的断点（run.py）看到它们不划掉那一项。
# 说明可能接在任务自己的说明后面（见 settle），所以按“包含”判断。
NOT_RUN = (SKIP_HALTED, SKIP_STOPPED, SKIP_WOUND, SKIP_UNFINISHED, _SKIP_WAIT_STOPPED,
           *(detail for _, detail in _DEFERRED_HELD.values()), *(detail for _, detail in _LAST_HELD.values()))


def _defer_deadline(spec: TaskSpec, now: datetime) -> datetime | None:
    """还没到点就返回该任务要等到的时刻（now、返回值都是服务器的北京时间，见 servertime.clock）。"""
    if spec.defer_until is None:
        return None
    hour, minute = spec.defer_until
    deadline = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return deadline if now < deadline else None


class _LoginBatch:
    """run_batch 里同一个登录账号的全部执行项，在一个线程里按顺序做完。

    无论调用方怎样组装列表，都从账号级任务所在的存档做起，一个存档做完再换下一个（见 _run_saves）；没到点的 defer_until 任务其他任务做完再等，
    after_saves 任务放到最后。"""

    def __init__(self, registry: Mapping[str, TaskSpec], stop: threading.Event | None,
                 emit: Callable[[Account, TaskResult], None], collect: Callable[..., list[TaskResult]], watch: Watch | None = None,
                 door: Door | None = None, more: Callable[[], bool] | None = None) -> None:
        self.registry, self.stop, self.emit, self.collect, self.watch, self.more = registry, stop, emit, collect, watch, more
        self.door = door or Door()
        self.halt: str | None = None  # 同账号后面的任务为什么不做了：paused / uncertain / stopped
        self.day: list = [None]  # 这次执行开始那天（第一个存档登录时的服务器日期），各存档共用

    def run(self, group: list[Account]) -> None:
        with self.door:
            self._run(group)
            if self.more is not None and self.halt is None and not stopping(self.stop) and self.more():
                self.door.leave()

    def _run(self, group: list[Account]) -> None:
        last: list[tuple[Account, str]] = []
        if len(group) > 1:
            at = int(servertime.now())
            group, last = self._take_out(group, lambda spec: spec.after_saves and spec.after_saves(at) and "等同一账号其他存档的任务完成后再等待在线时长")
            staged = [(acc, t) for acc in group for t in acc.tasks if getattr(self.registry.get(t), "stage", None)]
            later = {acc.key for acc, _ in staged}
            group = [replace(acc, stage="later") if acc.key in later else acc for acc in group]
            last = staged + last  # 同一存档的在线阶段和 after_saves 任务一次登录做完
        now = servertime.clock()

        def deferred_note(spec: TaskSpec) -> str | None:
            if _defer_deadline(spec, now) is None:
                return None
            hour, minute = spec.defer_until
            return f"任务已顺延至 {hour:02d}:{minute:02d}；其他任务继续执行"

        group, deferred = self._take_out(group, deferred_note)
        done = self._run_saves(group, last[0][0].slot if last else None)
        for acc, tid in deferred:
            self._run_deferred(acc, tid, done)
        rounds: dict[tuple, tuple[Account, list[str]]] = {}
        for acc, tid in last:
            rounds.setdefault(acc.key, (acc, []))[1].append(tid)
        for acc, tids in rounds.values():
            tids = [t for t in tids if not self._held(acc, t, _LAST_HELD)]
            if tids:
                self._finish(acc, self._attempt(replace(acc, tasks=tuple(tids), stage="only")), merge=True)

    def _take_out(self, group: list[Account], note: Callable[[TaskSpec], Any]) -> tuple[list[Account], list[tuple[Account, str]]]:
        """把 note 给出说明的任务从各执行项里拿出来（并显示说明）。返回 (剩下的执行项, 拿出来的任务)。"""
        kept: list[Account] = []
        taken: list[tuple[Account, str]] = []
        for acc in group:
            keep: list[str] = []
            for tid in acc.tasks:
                spec = self.registry.get(tid)
                why = note(spec) if spec is not None else None
                if why:
                    taken.append((acc, tid))
                    self.emit(acc, TaskResult(tid, PROGRESS, why))
                else:
                    keep.append(tid)
            if keep:
                kept.append(replace(acc, tasks=tuple(keep)))
        return kept, taken

    def _wide(self, acc: Account) -> list[str]:
        return [t for t in acc.tasks if t in self.registry and self.registry[t].account_wide]

    def _run_saves(self, group: list[Account], end: int | None = None) -> set[str]:
        """按顺序做各执行项；返回已经做过的账号级任务（同一个登录账号只做一次）。
        一个存档只登录一次（和客户端一样）：账号级的按原来的先后做，每个做完接着做同一个存档自己的任务，再换下一个存档；
        其余存档里，正留着登录的那个排最前，都做完后还要再登录的那个（end）排最后、不提前。"""
        wides = [acc for acc in group if acc.tasks and len(self._wide(acc)) == len(acc.tasks)]
        own = [acc for acc in group if acc not in wides]
        ordered: list[Account] = []
        for i, acc in enumerate(wides):
            ordered.append(acc)
            if all(later.slot != acc.slot for later in wides[i + 1:]) and (acc.slot != end or acc is wides[-1]):
                ordered += [a for a in own if a.slot == acc.slot]
        first = self.door.slot if not wides else None
        rest = [acc for acc in own if acc not in ordered]
        group = ordered + sorted(rest, key=lambda acc: 0 if acc.slot == first else 2 if acc.slot == end else 1)
        done: set[str] = set()
        for acc in group:
            if stopping(self.stop):
                self.halt = "stopped"
                break
            wide = self._wide(acc)
            repeated = [t for t in wide if t in done]
            done.update(wide)
            skipped = [TaskResult(t, SKIPPED, _SKIP_REPEAT) for t in repeated]
            for r in skipped:
                self.emit(acc, r)
            rest = replace(acc, tasks=tuple(t for t in acc.tasks if t not in repeated))
            self._finish(acc, skipped + self._attempt(rest))
            if self.halt:  # 暂停或结果未知：停止该登录账号后面的存档，其他账号不受影响
                break
        return done

    def _run_deferred(self, acc: Account, tid: str, done: set[str]) -> None:
        spec = self.registry[tid]
        if spec.account_wide:
            if tid in done:
                self._give(acc, tid, SKIPPED, _SKIP_REPEAT)
                return
            done.add(tid)
        if self._held(acc, tid, _DEFERRED_HELD):
            return
        if self._wait_for(spec):
            self._run_alone(acc, tid)
        else:
            self._give(acc, tid, SKIPPED, _SKIP_WAIT_STOPPED)

    def _wait_for(self, spec: TaskSpec) -> bool:
        """等到 defer_until 的时刻。返回 False = 等待中被停止。"""
        deadline = _defer_deadline(spec, servertime.clock())
        if deadline is not None:
            self.door.close()  # 要等很久：先下线，不占着登录
        while deadline is not None:
            remaining = (deadline - servertime.clock()).total_seconds()
            if remaining <= 0:
                break
            if self.stop is None:
                time.sleep(min(remaining, 1.0))
            elif self.stop.wait(min(remaining, 1.0)):
                return False
        return not stopping(self.stop)

    def _held(self, acc: Account, tid: str, notes: Mapping[str, tuple[str, str]]) -> bool:
        """同账号已经中断（或用户刚停止）：这个任务不做，记下原因。"""
        halt = self.halt or ("stopped" if stopping(self.stop) else None)
        if halt is None:
            return False
        self._give(acc, tid, *notes[halt])
        return True

    def _give(self, acc: Account, tid: str, status: str, detail: str) -> None:
        result = TaskResult(tid, status, detail)
        self.emit(acc, result)
        self.collect(acc.key, [result])

    def _run_alone(self, acc: Account, tid: str) -> None:
        self._finish(acc, self._attempt(replace(acc, tasks=(tid,))))

    def _attempt(self, acc: Account) -> list[TaskResult]:
        """执行一项；一个账号线程崩溃不能影响其他账号。"""
        try:
            return runner.run_account(acc, stop=self.stop, emit=self.emit, day=self.day, watch=self.watch, door=self.door)
        except ForceStop:  # 异步抛出时恰好不在某个任务里（登录中、任务之间）
            result = TaskResult("login", UNCERTAIN, FORCE_STOP_HINT)
        except Exception as exc:
            result = TaskResult("login", ERROR, f"{type(exc).__name__}: {exc}")
        self.emit(acc, result)
        return [result]

    def _finish(self, acc: Account, results: list[TaskResult], merge: bool = False) -> None:
        """merge：在线阶段那次登录里，在线阶段的结果并入这个存档先前同一任务那一行（界面也更新成合并后的）；
        那次登录里别的（同物归库、在线福利）是单独做的一次，各记各的——2026-12-23 12:03 同物归库没东西可归，却把前一次的结果又报了一遍。"""
        staged = {r.task for r in results if merge and getattr(self.registry.get(r.task), "stage", None) is not None}
        for r in self.collect(acc.key, results, staged):
            self.emit(acc, r)
        statuses = {r.status for r in results}
        if any(r.status == UNCERTAIN and not kicked_unsure(r) for r in results):
            self.halt = "uncertain"
        elif any(kicked_unsure(r) for r in results):
            self.halt = "paused"
        elif PAUSED in statuses:
            self.halt = "paused"


def run_batch(
    accounts: Iterable[Account],
    *,
    stop: threading.Event | None = None,
    emit: Callable[[Account, TaskResult], None] = lambda who, r: None,
    watch: Watch | None = None,
    door: Door | None = None,
    more: Callable[[], bool] | None = None,
) -> dict[tuple, list[TaskResult]]:
    """不同登录账号并行执行（每个登录账号一个线程）；同一登录账号的多个存档仍按顺序（同账号同时只能在线一个）。
    emit(执行项, 结果)、watch（见 Watch）会在多个线程里被调用，回调必须线程安全；结果按执行项区分（认 Account.key，不认显示名）。
    door：只有一个登录账号时，刚读过次数的登录接着用（见 read_auto）；用完由这里关掉。
    more：只有一个登录账号时，都做完后问一句：它是不是马上还有下一次执行（排着队的定时）；是就把登录留给那一次（Door.leave）。
    返回 Account.key → 这一项的结果。"""
    registry = taskdef.load_tasks()
    groups: dict[str, list[Account]] = {}
    for acc in accounts:
        groups.setdefault(acc.config.username, []).append(acc)
    out: dict[tuple, list[TaskResult]] = {}
    lock = threading.Lock()

    def collect(key: tuple, results: list[TaskResult], merge: Iterable[str] = ()) -> list[TaskResult]:
        """记下结果；merge 里的任务已有一行就并进去，返回并好的那些行。"""
        merged: list[TaskResult] = []
        with lock:
            rows = list(out.get(key, ()))
            for r in results:
                at = next((i for i in range(len(rows) - 1, -1, -1) if rows[i].task == r.task), None) if r.task in merge else None
                if at is None:
                    rows.append(r)
                else:
                    rows[at] = combine(rows[at], r)
                    merged.append(rows[at])
            out[key] = rows
        return merged

    if len(groups) != 1:
        if door is not None:
            door.close()  # 它拿着登录锁：别的线程要登录那个账号会一直等
        door = more = None

    def run_group(group: list[Account]) -> None:
        _LoginBatch(registry, stop, emit, collect, watch, door or Door(group[0].config.username), more).run(group)

    if len(groups) <= 1:
        for group in groups.values():
            run_group(group)
    else:
        threads = [threading.Thread(target=run_group, args=(g,), name=f"acct-{u}", daemon=True) for u, g in groups.items()]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    order = {acc.key: i for i, acc in enumerate(a for g in groups.values() for a in g)}
    return dict(sorted(out.items(), key=lambda kv: order.get(kv[0], 0)))


def task_order(account: Account) -> list[str]:
    """该存档任务的实际执行顺序（和 run_account 一致：first 最前、账号级优先、terminal 最后）。"""
    registry = taskdef.load_tasks()
    return [spec.id for spec in sorted((registry[t] for t in account.tasks if t in registry), key=run_order)]


def pending(accounts: Iterable[Account], results: Mapping[tuple, list[TaskResult]]) -> dict[tuple, list[str]]:
    """暂停后各存档还没做完的任务（含暂停的那个），按 Account.key 给出（results 也按它，见 run_batch）。没跑到的存档 = 它的全部任务；跑完的不返回。
    跑过但不是暂停收场的存档（做完了，或因“结果未知”/登录失败中断）不进断点：后者要用户先核对，不能点“继续”就接着跑。
    例外：被顶号时写请求结果未知（kicked_unsure）照暂停处理、留在断点里（带已确认的进度），由界面标成“结果未知”，继续前要用户核对。"""
    accounts = list(accounts)
    uncertain_users = {acc.config.username for acc in accounts
                       if any(r.status == UNCERTAIN and not kicked_unsure(r) for r in results.get(acc.key, ()))}
    out: dict[tuple, list[str]] = {}
    for acc in accounts:
        if acc.config.username in uncertain_users:
            continue  # 同账号尚未开始的存档也须先人工核对，不能由“继续”绕过结果未知
        got = results.get(acc.key)
        order = task_order(acc)
        if got is None:
            left = order
        elif not any(r.status == PAUSED or kicked_unsure(r) for r in got):
            continue
        else:  # 按实际完成状态判断；有收尾步骤不代表该任务仍未完成
            done = {r.task for r in got if r.status != PAUSED and not kicked_unsure(r) and not r.pending}
            left = [t for t in order if t not in done]
        if left:
            out[acc.key] = left
    return out
