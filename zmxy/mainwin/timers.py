"""定时的执行端：Windows 后台登记、到点排队、等联网、执行、网络失败重试，以及“日常和活动”“周常”两个定时项怎么组执行项。
设置和到点规则在 globalcfg / timeplan，页面在 globalpage。"""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from typing import Any

from .. import batch, core, globalcfg, netcheck, online, runner, scheduling, servertime, timeplan, timerlog, unionplan
from ..logtext import fold
from ..store import login_key, split_login
from ..taskdef import STATUS_LABEL, unpicked
from ..tasks import time_boat_auto
from ..widgets import SUB, WARN, set_fg, set_tip
from .rules import Job, WeeklyPlan, is_daily_task, weekly_items, weekly_on, weekly_plan, weekly_run_ids
from .running import read_error

NET_TRUST = 120  # 秒：确认联网后这么久内不再查
NET_RETRY = 15  # 秒：没联网时隔多久再看一次
NET_GIVE_UP = 60 * 60  # 秒：一直没联网，等这么久就放弃这一轮
NET_GAP = 300  # 秒：两次看网络隔了这么久 = 中间电脑睡着了，等网络从醒来重新算

Queued = tuple[dict[str, Any], "int | None", str]  # (账号条目, 存档（账号级 / 按时刻的定时项 = None）, 任务 id 或 global:定时项)
# 同账号同时排着的这几项合成一次执行，每个存档只登录一次（和客户端一样）；日常排最前。周常要先读次数、时光之舟要赶在日常前，各自单独做，接着用留着的登录（core.Door）
TOGETHER = tuple(globalcfg.queue_id(item) for item in (globalcfg.DAILY, globalcfg.ALLIANCE, globalcfg.ANCIENT))


def join_items(accounts: list[core.Account]) -> list[core.Account]:
    """同一个存档（同样是不是账号级）的几个执行项合成一项：任务接在一起，选项以后面的为准（上古蛮荒定时带着自己的次数计划）。"""
    out: dict[tuple, core.Account] = {}
    for a in accounts:
        have = out.get(a.key)
        out[a.key] = a if have is None else replace(have, tasks=tuple(dict.fromkeys(have.tasks + a.tasks)), options={**have.options, **a.options})
    return list(out.values())


class TimersMixin:
    # ---- Windows 后台登记
    def _sync_schedule(self) -> None:
        """系统登记在后台做；只在启动或总开关状态变化时同步，不阻塞界面。"""
        if not self._system_timers or self._schedule_busy:
            return
        active = scheduling.enabled(self.store)
        if self._schedule_applied == active:
            return
        self._schedule_busy = True
        path = self.store.path  # 只传是否开启和设置路径，不让工作线程读主线程正在编辑的配置

        def work() -> None:
            error = ""
            try:
                command, directory = scheduling.launch_command() if active else ([], path.parent)
                scheduling.register(scheduling.task_name(path), scheduling.task_xml(command, directory) if active else None)
            except Exception as exc:
                error = str(exc)
            self.events.put(("schedule", (active, error)))
        threading.Thread(target=work, name="daily-schedule", daemon=True).start()

    def _on_schedule(self, data: tuple[bool, str]) -> None:
        active, error = data
        self._schedule_busy, self._schedule_applied = False, active
        self._schedule_text = (f"后台定时登记失败，关闭程序后无法执行：{error}" if error else
                               "后台定时已启用，关闭程序后仍会执行" if active else self._idle_reason())
        self._schedule_error = bool(error)
        self._show_schedule()
        if error:
            self._timed_note("—", "error", self._schedule_text)
        elif active != scheduling.enabled(self.store):  # 登记期间又改了开关 / 勾选：那次同步被跳过了，补一次
            self._sync_schedule()

    def _idle_reason(self) -> str:
        names = globalcfg.unpicked_items(self.store)
        if names:
            return f"后台定时未启用：{'、'.join(names)} 开着，但还没选存档"
        return "后台定时未启用：没有开着的定时项"

    def _show_schedule(self) -> None:
        if self.schedule_status is None:
            return
        self.schedule_status.setText(self._schedule_text)
        set_fg(self.schedule_status, WARN if self._schedule_error else SUB)
        if self._schedule_applied and not self._schedule_error:
            command, _directory = scheduling.launch_command()
            set_tip(self.schedule_status, f"运行路径：{command[0]}\n移动程序后重新打开一次以更新登记。")
        else:
            set_tip(self.schedule_status, "")

    # ---- 记录
    def _timed_note(self, name: str, status: str, detail: str) -> None:
        """定时自己的说明（到点、排队、没执行）：日志页和定时记录各记一条。"""
        self._add_log(name, "定时", status, detail)
        timerlog.write(name, "定时", STATUS_LABEL.get(status, status), detail)

    def _on_timed_note(self, data: tuple[str, str, str]) -> None:
        self._timed_note(*data)

    # ---- 到点
    PENDING = "timer_pending"  # store.data 里：到点了、还在排队没开始的定时项（程序重开后接着做）
    HELD = "timer_held"  # store.data 里：用户点停止时还在排队的定时项，点“继续”再接着做（见 _hold_queued）

    def _period(self, tid: str) -> str | None:
        """排队的这一项属于哪一场：按开放时段的 = 现在所在时段的日期（报名 = 这一届报名期开始那天）；按时刻的 = 今天。不在时段里 = None。"""
        clock = servertime.clock()
        if tid in timeplan.TIMER_IDS:
            here = timeplan.current(tid, globalcfg.section(self.store, tid), clock)
            return None if here is None else f"{here[0]}#{here[1]}"
        return clock.strftime("%Y-%m-%d")

    def _save_pending(self) -> None:
        """把排队的存进设置。2026-11-20 22:20 开机：报名和日常同时到点、先记成“做过了”，报名排在账号1 的日常后面，
        22:25 程序闪退，队列只在内存里、跟着没了，这一届竞技场 / 斗宠就再也没报名。"""
        rows = self._queue_rows(self.timer_queue + self._left_queue(self.timed_left))  # 合并执行里还没轮到的也算没开始
        if self.store.data.get(self.PENDING, []) != rows:
            self.store.data[self.PENDING] = rows
            self.store.save()

    def _queue_rows(self, queued: list[Queued]) -> list[dict[str, Any]]:
        rows = [{**login_key(acc.get("username", ""), slot, "dict"), "tid": tid, "period": self._period(tid)} for acc, slot, tid in queued]
        return [r for r in rows if r["period"] is not None]

    def _hold_queued(self, users: set[str] | frozenset[str]) -> list[str]:
        """用户点了停止：这些登录账号排着队、还没开始的定时项一起先放着（不然这次停下、下一个定时马上又开始，要点好几次停止）。
        点“继续”时接回队列（_release_held）；过了这一场的到时候丢掉。返回放着的说明。"""
        held = [q for q in self.timer_queue if q[0].get("username", "") in users]
        if not held:
            return []
        self.timer_queue = [q for q in self.timer_queue if q not in held]
        rows = self.store.data.get(self.HELD)
        self.store.data[self.HELD] = (rows if isinstance(rows, list) else []) + self._queue_rows(held)
        self._save_pending()
        self.store.save()
        return [f"{self.store.label(acc)}「{self._title(tid)}」" for acc, _slot, tid in held]

    def _has_held(self) -> bool:
        rows = self.store.data.get(self.HELD)
        return isinstance(rows, list) and any(isinstance(r, dict) and self._period(r.get("tid")) == r.get("period")
                                              for r in rows if isinstance(r.get("tid"), str))

    def _release_held(self) -> list[str]:
        """点“继续”：停止时放着的定时项接回队列（还在同一场里的才要）。返回接回的说明。"""
        rows = self.store.data.pop(self.HELD, None)
        if rows is None:
            return []
        self.store.save()
        names = self._requeue(rows)
        self._save_pending()
        return names

    def _restore_pending(self) -> None:
        """启动后第一次看定时：把上次没开始的接回队列（还在同一场里的才要；账号被删了、过了这一场的丢掉）。"""
        self._pending_restored = True
        runner.on_union = lambda user, slot, start: self.events.put(("union", (user, slot, start)))  # 进角时顺带记下联盟Boss开打时间
        names = self._requeue(self.store.data.get(self.PENDING))
        if names:
            self._timed_note("定时", "info", "接着做上次关程序时还在排队的定时；" + fold("、".join(names)))

    def _on_union(self, data: tuple[str, int, str | None]) -> None:
        """执行任务时某个存档进角：记下它看到的联盟Boss开打时间（定时页“联盟Boss”按它到点，见 unionplan）。"""
        user, slot, start = data
        if unionplan.remember(globalcfg.section(self.store, globalcfg.UNION), globalcfg.retry_key(user, slot), start):
            self.store.save()
            if getattr(self, "global_view", False):
                self.refresh_global_status()

    def _requeue(self, rows: Any) -> list[str]:
        if not isinstance(rows, list):
            return []
        names = []
        for r in rows:
            if not isinstance(r, dict) or not isinstance(r.get("tid"), str):
                continue
            user = split_login(r, "dict")[0]
            acc = next((a for a in self.store.accounts if a.get("username") == user), None) if user else None
            slot = r.get("slot")  # 不用 split_login 的存档：这里还有 None（整个账号）和 WIDE_SLOT（0，只做账号级部分），不只是 1-8
            if acc is None or (slot is not None and not isinstance(slot, int)) or self._period(r["tid"]) != r.get("period"):
                continue
            if any(q[0] is acc and q[1] == slot and q[2] == r["tid"] for q in self.timer_queue):
                continue
            self.timer_queue.append((acc, slot, r["tid"]))
            names.append(f"{self.store.label(acc)}「{self._title(r['tid'])}」")
        return names

    def _tick_timers(self) -> None:
        """看一眼有没有到点的定时项：一个登录账号一次只开始一个，账号正在执行的留在队列里等它结束。
        排队的随时存进设置（_save_pending），程序重开后接着做。"""
        if self._checking:  # 刚打开、游戏更新还没检查完：检查完会马上再来看
            return
        if not getattr(self, "_pending_restored", False):
            self._restore_pending()
        items = globalcfg.due(self.store)
        retries = globalcfg.retries_due(self.store)
        if items or retries:
            self.store.save()  # 记下已到点：重开程序不会再做一遍
        due: list[Queued] = []
        for item in items:
            if (item in globalcfg.GROWTH_ITEMS and item in globalcfg.CLOCK_ITEMS and globalcfg.section(self.store, item).get("growth") is True
                    and self._growth_wait(item)):
                continue
            due += self._item_due(item)
        for item, key in retries:
            due += self._retry_due(item, key)
        for acc, _slot, tid in due:
            if self._busy(acc.get("username", "")):
                self._timed_note(self.store.label(acc), "info", f"「{self._title(tid)}」到点了，等这个账号做完手上的再做")
        self.timer_queue += due
        if self.timer_queue and not self._net_ready():
            self._save_pending()
            return  # 开机刚登录时网络常常还没连上：等联网再登录，不然必然失败、当天也不会再做
        # 联盟Boss有时限：和别的定时一起排着时先做（用户 2026-12-15）；时光之舟排在日常前面：噩梦要用刚领的 90 分钟双倍掉宝率
        first = (globalcfg.UNION, globalcfg.queue_id(globalcfg.BOAT))
        self.timer_queue.sort(key=lambda q: first.index(q[2]) if q[2] in first else len(first))
        waiting, started, joined = [], set(), []
        for queued in self.timer_queue:
            user = queued[0].get("username", "")
            if not any(a is queued[0] for a in self.store.accounts) or any(q is queued for q in joined):  # 等的时候账号被删了 / 已经合进前面那次执行
                continue
            lead, *also = self._together(queued)
            if user in started or not (self._run_timed(*lead, also) if also else self._run_timed(*lead)):
                waiting.append(queued)
            else:
                started.add(user)
                joined += [lead, *also]
        self.timer_queue = waiting
        self._save_pending()

    def _together(self, queued: Queued) -> list[Queued]:
        """和 queued 一起做的（含它自己），打头的排最前：同账号此刻排着的 TOGETHER 那几项。账号在忙时不合并（要插进正在进行的执行的只能一项）。"""
        acc, _slot, tid = queued
        if tid not in TOGETHER or self._busy(acc.get("username", "")):
            return [queued]
        return sorted((q for q in self.timer_queue if q[0] is acc and q[2] in TOGETHER), key=lambda q: TOGETHER.index(q[2]))

    # ---- 合并执行：打头的那项以外，记着哪些还没轮到
    @staticmethod
    def _left_queue(left: dict[tuple[str, str], tuple[dict[str, Any], set[tuple[tuple, str]]]]) -> list[Queued]:
        """还没轮到的 → 单独排队时的写法（按存档；账号级 = WIDE_SLOT）。"""
        return [(acc, slot, tid) for (_user, tid), (acc, pairs) in left.items()
                for slot in sorted({globalcfg.WIDE_SLOT if key[2] else key[1] for key, _task in pairs})]

    def _joined_result(self, who: core.Account, r: core.TaskResult) -> None:
        """一个任务有了结果：不再算没轮到。没执行就跳过的（停止、前面中断）还算；登录都没登上的整个存档算过了（重试另外约，见 _timed_failed）。"""
        for _acc, pairs in self.timed_left.values():
            if r.task == "login":
                pairs -= {p for p in pairs if p[0] == who.key}
            elif not any(n in (r.detail or "") for n in batch.NOT_RUN):
                pairs.discard((who.key, r.task))

    def _settle_joined(self, job: Job) -> None:
        """合并执行结束了还没轮到的：用户点了停止的先放着，点“继续”再做；别的原因中断的单独排队再做——和原来分开执行时一样。"""
        left = {k: self.timed_left.pop(k) for k in list(self.timed_left) if k[0] in job.users}
        if not left:
            return
        rest = self._left_queue(left)
        self.timer_queue += rest
        if rest and job.stop is not None and core.stopping(job.stop):
            names = self._hold_queued(job.users)
            self._add_log(self._owner(job.users), "停止", "info", "没轮到的定时先不做，点「继续」再做；" + fold("、".join(dict.fromkeys(names))))
        self._save_pending()

    def _item_due(self, item: str, manual: bool = False) -> list[Queued]:
        """一个定时项到点：按时刻的每个账号排一项（同账号的几个存档在一次执行里依次做）；按开放时段的每个存档排一项（账号级每账号一项）。
        manual：“立即执行”，联盟Boss不看各存档到没到开打时间，打了勾的都排（任务进场自己看这一场在不在）。"""
        if item in globalcfg.CLOCK_ITEMS:
            return [(acc, None, globalcfg.queue_id(item)) for acc, _slots in globalcfg.targets(self.store, item)]
        if item == globalcfg.UNION:  # 各存档各自的开打时间：只排到点的那几个
            # “立即执行”原来也走这里：没到开打时间的存档一个都排不上，点了什么都不发生，日志也没有（用户 2026-12-19）
            fire = None if manual else set(globalcfg.union_fire(self.store))
            return [(acc, slot, item) for acc, slots in globalcfg.targets(self.store, item) for slot in slots
                    if fire is None or globalcfg.retry_key(acc.get("username", ""), slot) in fire]
        full = timeplan.full(globalcfg.section(self.store, item), servertime.clock().strftime("%Y-%m-%d"))
        out, skipped = [], []
        for acc, slots in globalcfg.targets(self.store, item):
            for slot in slots:
                if globalcfg.retry_key(acc.get("username", ""), slot) in full:
                    skipped.append(self.store.label(acc) + ("" if slot is None else f" · 存档 {slot}"))
                else:
                    out.append((acc, slot, item))
        if skipped:  # “都做”：前一场已经做满的存档，这一场不登录
            self._timed_note("、".join(skipped), "info", f"「{self._title(item)}」今天前一场已经做满，这一场不登录")
        return out

    def _retry_due(self, item: str, key: str) -> list[Queued]:
        user, slot = globalcfg.split_key(key)
        if item in globalcfg.CLOCK_ITEMS:  # 只重做失败的那个存档；存档空着 = 账号级部分（WIDE_SLOT）
            return [(acc, globalcfg.WIDE_SLOT if slot is None else slot, globalcfg.queue_id(item)) for acc, slots in globalcfg.targets(self.store, item)
                    if acc.get("username") == user and (slot is None or slot in slots)]
        return [(acc, slot, item) for acc, slots in globalcfg.targets(self.store, item)
                if acc.get("username") == user and slot in slots]

    def _net_ready(self) -> bool:
        """网络通了没有（不阻塞界面）：最近确认过就算通；否则在后台查，查到之前先不开始。等太久就放弃这一轮。"""
        now = time.monotonic()
        if now < self._net_ok_until:
            return True
        # 电脑睡眠 / 休眠期间不算等网络（monotonic 会把睡着的时间也算进去，醒来一看就“等了 60 分钟”）：
        # 隔了很久才又来看，就从现在重新算（2026-12-05：9:13 休眠到 12:03，醒来当场放弃了世界Boss）
        if self._net_wait_since is not None and now - getattr(self, "_net_seen", now) > NET_GAP:
            self._net_wait_since = now
        self._net_seen = now
        if self._net_wait_since is None:
            self._net_wait_since = now
        elif now - self._net_wait_since > NET_GIVE_UP:
            today = servertime.clock()
            for acc, _slot, tid in self.timer_queue:
                item = globalcfg.kind_of(tid)
                if item is not None:  # 按时刻的当天做完就行：不算到过点，之后再试
                    globalcfg.unmark(self.store, item)
                else:  # 按时段的：这一场没跑成，记成“跳过”不算做过（世界Boss中午场没做，晚上场照做）
                    timeplan.gave_up(tid, globalcfg.section(self.store, tid), today)
                self._timed_note(self.store.label(acc), "error", f"「{self._title(tid)}」等了 {NET_GIVE_UP // 60} 分钟网络一直没连上，"
                                 + ("这次先不做，之后再试" if item else "这次不做了"))
            self.store.save()
            self.timer_queue, self._net_wait_since, self._net_noted = [], None, False
            self._save_pending()
            return False
        if not self._net_checking and now - self._net_checked >= NET_RETRY:
            self._net_checking, self._net_checked = True, now
            threading.Thread(target=lambda: self.events.put(("net", netcheck.reachable())), name="net-check", daemon=True).start()
        return False

    def _on_net(self, ok: bool) -> None:
        self._net_checking = False
        if not ok:
            if not self._net_noted:
                self._net_noted = True
                self._timed_note("—", "info", "定时到点了，但没联网，联网后补做；" + fold(f"每 {NET_RETRY} 秒看一次"))
            return
        self._net_ok_until = time.monotonic() + NET_TRUST
        if self._net_noted:
            self._timed_note("—", "info", "网络已连上，开始补做")
        self._net_wait_since, self._net_noted = None, False
        self._tick_timers()

    def _timed_full(self, who: core.Account, r: core.TaskResult) -> None:
        """按开放时段的定时任务回报“今天已做满”：记下这个存档，这一天后面的场次不再登录（timeplan.mark_full）。"""
        queued = self.timed_items.get(who.key)
        if not queued or not r.day_done or r.status == core.PROGRESS or r.task not in timeplan.SESSION_TASKS:
            return
        acc, slot, _tid = queued[-1]
        if r.task in globalcfg.WIDE_ITEMS:
            slot = None  # 账号级：表里按账号记
        timeplan.mark_full(globalcfg.section(self.store, r.task), servertime.clock().strftime("%Y-%m-%d"),
                           globalcfg.retry_key(acc.get("username", ""), slot))
        self.store.save()

    def _timed_failed(self, who: core.Account, r: core.TaskResult) -> None:
        """定时登录时网络失败：给这个存档约好下一次，记进定时记录。按开放时段的在同一时段里重试（timeplan.schedule_retry）；
        按时刻的当天重试（globalcfg.schedule_retry），只重做这一个存档 / 账号级部分。"""
        queued = self.timed_items.get(who.key)
        if not queued or r.task != "login" or r.status != core.ERROR or not timeplan.network_failure(r.detail or ""):
            return
        # 刚确认的“联网了”不可信（2026-11-16 00:15 电脑没联网，网络检测却过了：解析和连网关都没报错，登录 4399 时 SSLEOF）：
        # 作废它，下次登录（包括下面约的重试）先等网络真的通了；一直不通就照 _net_ready 的规矩等，按时刻的会再到点
        self._net_ok_until = 0.0
        for q in queued:
            self._retry_later(*q)

    def _retry_later(self, acc: dict[str, Any], slot: int | None, tid: str) -> None:
        item = globalcfg.kind_of(tid)
        if tid not in timeplan.TIMER_IDS and item is None:
            return
        cfg = globalcfg.section(self.store, item or tid)
        key = globalcfg.retry_key(acc.get("username", ""), slot)  # 按时刻的账号级部分 slot = WIDE_SLOT（0）→ 键里存档空着
        if item is not None:
            at = globalcfg.schedule_retry(self.store, item, key, servertime.clock())
        else:
            at = timeplan.schedule_retry(tid, cfg, key, servertime.clock())
        self.store.save()
        n = ((cfg.get("retry") or {}).get(key) or {}).get("n")
        where = self.store.label(acc) + (f" · 存档 {slot}" if item is not None and slot else "")
        self._timed_note(where, "info", f"「{self._title(tid)}」连不上服务器，" +
                         (f"{at} 再试（第 {n} 次）" if at else "这次不做了；" + fold("重试次数用完了，或者" + ("今天" if item else "这个时段") + "来不及了")))

    def _on_timed_net(self, data: tuple[core.Account, str]) -> None:
        """周常定时的自动配置（只读登录）连不上：和执行时登录失败一样约重试。"""
        who, detail = data
        self._timed_failed(who, core.TaskResult("login", core.ERROR, detail))

    def _note_items(self, acc: dict[str, Any], accounts: list, tid: str) -> None:
        """按时刻的定时项：记下执行项（Account.key）→ (账号条目, 存档 / 账号级 = WIDE_SLOT, 定时队列 id)，登录时网络失败只重做这一项。
        是不是账号级看执行项的 wide，不看名字。"""
        for a in accounts:
            self.timed_items.setdefault(a.key, []).append((acc, globalcfg.WIDE_SLOT if a.wide else a.slot, tid))

    # ---- 按养成周（周常、上古蛮荒）：新的养成周开始那天等游戏更新
    def _growth_wait(self, item: str) -> bool:
        """新的养成周照表该开始了、游戏还没更新：先不做。8 点以前不看（约到 8 点），之后在后台读线上版本再定。返回 True = 这次先不排。"""
        clock, title = servertime.clock(), globalcfg.TITLES[item]
        if not globalcfg.waiting_update(servertime.now(), None, globalcfg.growth_week_of(item)):
            return False
        if clock.hour * 60 + clock.minute < globalcfg.CHECK_FROM:
            at = globalcfg.schedule_check(self.store, item, clock)
            self.store.save()
            self._timed_note("定时", "info", f"「{title}」等游戏更新，{at} 起每 {globalcfg.RETRY_MINUTES} 分钟看一次；" + fold("新的养成周今天开始，游戏一般早上更新"))
            return True
        self._check_growth(item)
        return True

    def _check_growth(self, item: str) -> None:
        """后台重读线上版本，看游戏更新到新的养成周没有。"""
        if item in self._growth_checking:
            return
        self._growth_checking.add(item)
        self._global_checking = True

        def work() -> None:
            waiting = True
            try:
                give_up = time.monotonic() + NET_GIVE_UP
                while not netcheck.reachable() and time.monotonic() < give_up:  # 开机刚登录还没联网：等联网再读线上版本
                    time.sleep(NET_RETRY)
                online.expire()  # 等更新时每次都要读新的，不用一小时内的缓存
                now = int(servertime.now())
                waiting = globalcfg.waiting_update(now, online.growth_week(now), globalcfg.growth_week_of(item))
            finally:
                self.events.put(("growth_check", (item, waiting)))
        threading.Thread(target=work, name="growth-check", daemon=True).start()

    def _on_growth_check(self, data: tuple[str, bool]) -> None:
        item, waiting = data
        self._growth_checking.discard(item)
        self._global_checking = bool(self._growth_checking)
        if waiting:
            at = globalcfg.schedule_check(self.store, item)
            self.store.save()
            self._timed_note("定时", "info", f"「{globalcfg.TITLES[item]}」等游戏更新，" + (f"{at} 再看一次" if at else "今天不再看了") + "；" + fold("新的养成周今天开始，游戏还没更新"))
            self.refresh_global_status()
            return
        self.timer_queue += self._item_due(item)
        self._tick_timers()

    # ---- 执行
    def _queue_now(self, item: str) -> None:
        """“立即执行”（定时页按钮、命令行 timer run）：不管开关和时间，现在就排进队列。
        记下是手动的，开始时日志写“立即执行”而不是“到点”（2026-12-10：关开关时点到旁边的立即执行，日志写“到点”，以为是关开关触发的）。"""
        due = self._item_due(item, manual=True)
        self._manual_timers = getattr(self, "_manual_timers", set()) | {(acc.get("username", ""), tid) for acc, _slot, tid in due}
        self.timer_queue += due
        self._tick_timers()

    def _start_word(self, user: str, tid: str) -> str:
        """开始执行时日志里的说法：手动排的 = “立即执行”（用掉这个记号），到点排的 = “到点”。"""
        manual = getattr(self, "_manual_timers", set())
        if (user, tid) in manual:
            manual.discard((user, tid))
            return "立即执行"
        return "到点"

    def _clock_slots(self, acc: dict[str, Any], slot: int | None, item: str) -> tuple[list[int], bool] | None:
        """按时刻的定时项这次做哪些存档、做不做账号级部分；不用做了 = None。存档用定时里选的。"""
        found = next((slots for a, slots in globalcfg.targets(self.store, item) if a.get("username") == acc.get("username", "")), None)
        if found is None:  # 等的时候被关掉了
            return None
        if slot is None:
            return found, True
        if slot == globalcfg.WIDE_SLOT:  # 重试 / 没轮到的单独做：只做账号级部分，或只做这一个存档
            return [], True
        return ([slot], False) if slot in found else None

    def _clock_accounts(self, acc: dict[str, Any], slot: int | None, tid: str) -> list:
        """按时刻的定时项（周常除外）这次的执行项，任务和选项用页面上的；没有要做的 = 空，为什么已经记了一条。"""
        name, title, item = self.store.label(acc), self._title(tid), globalcfg.kind_of(tid)
        picked = self._clock_slots(acc, slot, item)
        if picked is None:
            return []
        if item == globalcfg.DAILY:
            self._auto_open()
        try:
            accounts = (self._daily_accounts(acc, *picked) if item == globalcfg.DAILY
                        else self._ancient_accounts(acc, picked[0]) if item == globalcfg.ANCIENT
                        else self._boat_accounts(acc, picked[0]) if item == globalcfg.BOAT
                        else self.store.wide_accounts([acc], self.wide, self._cookie_saver, globalcfg.ALLIANCE))
        except Exception as exc:
            self._timed_note(name, "error", f"「{title}」没有执行：{exc}")
            return []
        if not accounts and item != globalcfg.BOAT:  # 时光之舟每个存档为什么不做已经各记了一条
            self._timed_note(name, "info", f"「{title}」选中的存档都没有勾选任务，没有执行")
        return accounts

    def _run_timed(self, acc: dict[str, Any], slot: int | None, tid: str, also: "list[Queued] | tuple" = ()) -> bool:
        """到点执行一项，不弹任何框。返回 False = 账号正在执行，下次再试。also：同账号一起做的另外几项（见 _together）。"""
        name, title, user = self.store.label(acc), self._title(tid), acc.get("username", "")
        item = globalcfg.kind_of(tid)
        parts: list[tuple[str, list]] = []  # 按时刻的：[(定时队列 id, 它的执行项)]
        try:
            if item == globalcfg.WEEKLY:  # 周常重做时先自动配置（只读次数），做过的不会再做；账号级部分失败就整个账号再来
                picked = self._clock_slots(acc, slot or None, item)
                return picked is None or self._run_weekly_timed(acc, picked[0])
            if item is not None:
                parts = [(q[2], got) for q in ((acc, slot, tid), *also) if (got := self._clock_accounts(*q))]
                if not parts:
                    return True
                accounts = join_items([a for _tid, got in parts for a in got])
            elif slot is None:  # 账号级任务：用它自己在页面上选的存档
                if self._unpicked(acc, None, tid):
                    self._timed_note(name, "info", f"「{title}」该选的没选（{self._pick_word(tid)}），没有执行")
                    return True
                accounts = self.store.wide_accounts([acc], self.wide, self._cookie_saver, tid)
                if tid == timeplan.WORLD and globalcfg.section(self.store, tid).get("growth") is True:  # 按养成周：不看次数框，进角后现算
                    accounts = [replace(a, options={**a.options, tid: {**{k: v for k, v in a.options.get(tid, {}).items() if k != "times"},
                                                                       "plan": "growth"}}) for a in accounts]
            else:
                accounts = [replace(self.store.to_account(acc, self._cookie_saver(acc), slot), tasks=(tid,), tidy=None)]
        except Exception as exc:
            self._timed_note(name, "error", f"「{title}」没有执行：{exc}")
            return True
        accounts = self._with_peers(accounts)
        if self._busy(user):  # 在跑的是可以插任务的执行（护送经书等船）就插进去
            if len(accounts) != 1 or core.hosting(user) is None or core.inject(accounts[0]) is not None:
                return False
            self.timed_inserted.add((accounts[0].key, tid))
            self.timed_items.setdefault(accounts[0].key, []).append((acc, slot, tid))  # 结果回来时要知道是哪个存档（做满了没有）
            self._timed_note(name, "info", f"「{title}」{self._start_word(user, tid)}，插进正在做的执行里一起做")
            return True
        if item is None:  # 登录时网络失败要知道是哪个定时，好约重试
            self.timed_items.update({a.key: [(acc, slot, tid)] for a in accounts})
        for i, (part, got) in enumerate(parts or [(tid, [])]):
            self._note_items(acc, got, part)
            if i:
                self.timed_left[(user, part)] = (acc, {(a.key, t) for a in got for t in a.tasks})
            timerlog.write(name, "定时", STATUS_LABEL["info"], f"「{self._title(part)}」{self._start_word(user, part)}，" + (f"和「{self._title(parts[0][0])}」一起做" if i else "开始做"))
        titles = "".join(f"「{self._title(part)}」" for part, _got in parts) or f"「{title}」"
        self._launch(accounts, f"定时{titles}：", stay=True, timed=frozenset(a.key for a in accounts))  # 不抢页面：留在用户正在看的那一页
        return True

    def _daily_accounts(self, acc: dict[str, Any], slots: list[int], wide: bool = True) -> list:
        """“日常和活动”：和对这个账号点“执行”一样（账号级任务先做、每账号一次，各存档做日常 / 活动页的勾选），只是存档换成定时里选的。
        跳过周常、有自己定时项的任务（斗神、通天河等），联盟贡献归“联盟贡献”定时管的也跳过。wide=False：不做账号级部分（重试某个存档时）。"""
        saver = self._cookie_saver(acc)
        out = []
        for item in self.store.wide_accounts([acc], self.wide, self._cookie_saver) if wide else ():
            tasks = tuple(t for t in item.tasks if self._daily_keep(acc, t) and not self._unpicked(acc, None, t))
            if tasks:
                out.append(replace(item, tasks=tasks))
        for slot in slots:
            missing = self.missing_picks(globalcfg.DAILY, acc, slot)
            if missing:
                self._timed_note(self.store.slot_name(self.store.label(acc), slot), "info", f"「日常和活动」该选的没选，不做：{'、'.join(missing)}")
            base = self.store.to_account(acc, saver, slot)
            tasks = tuple(t for t in base.tasks if t not in self.wide and self._daily_keep(acc, t) and not self._unpicked(acc, slot, t))
            if tasks:
                out.append(replace(base, tasks=tasks))
        return out

    def _daily_keep(self, acc: dict[str, Any], t: str) -> bool:
        """“日常和活动”管的任务：不是周常（rules.is_daily_task，和“开始”同一条）、没有自己的定时项，联盟贡献没归“联盟贡献”定时管。"""
        return is_daily_task(self.specs.get(t)) and t not in timeplan.TIMER_IDS and not globalcfg.covers(self.store, acc, t)

    # ---- 该选的没选（规则 1）：定时不做这些任务，定时页在那一行标出来
    def _unpicked(self, acc: dict[str, Any], slot: int | None, tid: str) -> bool:
        """slot = None：账号级任务（选项按登录账号存）。"""
        spec = self.specs.get(tid)
        return spec is not None and unpicked(spec, self._task_opts(acc, self.store.save_view(acc, slot or 1), tid))

    def _weekly_on(self, acc: dict[str, Any], slot: int) -> set[str]:
        """这个存档周常页上打开了开关的任务（账号级的没有开关，算打开）。"""
        return weekly_on(self.store.save_view(acc, slot), self.wide)

    def _pick_word(self, tid: str) -> str:
        ch = self.specs[tid].choices
        return f"{self.specs[tid].title}没选{ch.noun}" if ch is not None and ch.items is not None and ch.noun else f"{self.specs[tid].title}没选"

    def missing_picks(self, item: str, acc: dict[str, Any], slot: int) -> list[str]:
        """这个存档参加这个定时项、到点却不做的：该选的没选的任务名；周常一个开关都没开也算。"""
        if item == globalcfg.WEEKLY:
            on = [t for t in self.weekly_run_ids if t not in self.wide and t not in timeplan.TIMER_IDS and t in self._weekly_on(acc, slot)
                  and not globalcfg.covers(self.store, acc, t, slot)]
            if not on:
                return ["周常页一个任务都没打开"]
            return [self._pick_word(t) for t in on if self._unpicked(acc, slot, t)]
        if item == globalcfg.DAILY:
            sv = self.store.save_view(acc, slot)
            tids = [t for t in sv.get("tasks", ()) if t in self.specs and t not in self.wide and self._daily_keep(acc, t)]
        elif item == globalcfg.BOAT:
            return time_boat_auto.missing(self.store.save_view(acc, slot).get("options") or {})
        elif item == globalcfg.ANCIENT or (item in globalcfg.WIDE_ITEMS and item in timeplan.TIMER_IDS):
            tids = [item]
        else:
            return []
        wide = item in self.wide
        return [self._pick_word(t) for t in tids if self._unpicked(acc, None if wide else slot, t)]

    def _ancient_accounts(self, acc: dict[str, Any], slots: list[int]) -> list:
        """“上古蛮荒”：选中的存档只做上古蛮荒，关卡用周常页上选的，次数进角后现算（plan：有几次打几次 / 按养成周留）。"""
        saver = self._cookie_saver(acc)
        plan = "growth" if globalcfg.section(self.store, globalcfg.ANCIENT).get("growth") is True else "all"
        out = []
        for slot in slots:
            if self._unpicked(acc, slot, globalcfg.ANCIENT):
                self._timed_note(self.store.slot_name(self.store.label(acc), slot), "info", "「上古蛮荒」周常页上没选关卡，这个存档不做")
                continue
            base = self.store.to_account(acc, saver, slot)
            options = {**base.options.get(globalcfg.ANCIENT, {}), "plan": plan}
            options.pop("times", None)  # 次数现算，不用页面上的
            out.append(replace(base, tasks=(globalcfg.ANCIENT,), options={globalcfg.ANCIENT: options}, tidy=None))
        return out

    def _boat_accounts(self, acc: dict[str, Any], slots: list[int]) -> list:
        """“时光之舟”：选中的存档只做 time_boat_auto（换几次任务登录后自己算）；不登录就知道今天没有能换的，不登录。"""
        saver, now, out = self._cookie_saver(acc), servertime.now(), []
        for slot in slots:
            opts = self.store.save_view(acc, slot).get("options") or {}
            why = "、".join(time_boat_auto.missing(opts)) if not time_boat_auto.wanted(opts) else time_boat_auto.idle(opts, now, online.known_growth_week(now))
            if why:
                self._timed_note(self.store.slot_name(self.store.label(acc), slot), "info", f"「时光之舟」{why}，不登录")
                continue
            out.append(replace(self.store.to_account(acc, saver, slot), tasks=(globalcfg.BOAT,), tidy=None))
        return out

    def _run_weekly_timed(self, acc: dict[str, Any], slots: list[int]) -> bool:
        """“周常”到点：选中的存档依次做“自动配置并执行”（先只读次数，再执行次数大于 0 的周常、两个商店、没领的上届奖励）；
        有自己定时项的（世界Boss、通天河等）跳过。返回 False = 账号正在执行，等它结束。"""
        name, user = self.store.label(acc), acc.get("username", "")
        if self._busy(user):
            return False
        # 规则和周常页“自动配置并执行”、控制接口、手机执行器同一份（rules.weekly_plan / weekly_items）；
        # 这里去掉有自己定时项的，上古蛮荒归“上古蛮荒”定时管的存档不做它
        plan = weekly_plan(self.store, acc, slots, self.specs, self.wide, self._cookie_saver,
                           run_ids=[t for t in weekly_run_ids(self.specs) if t not in timeplan.TIMER_IDS],
                           covered=lambda t, slot: globalcfg.covers(self.store, acc, t, slot), peers=self._peers_ready())
        growth = globalcfg.section(self.store, globalcfg.WEEKLY).get("growth") is True
        stop = threading.Event()
        bases = list(plan.bases.values())
        names = frozenset([a.key for a in bases] + [a.key for a in plan.wides])
        self._note_items(acc, bases + plan.wides, globalcfg.queue_id(globalcfg.WEEKLY))
        self._add_log(name, "系统", "info", "定时「周常」：开始执行，先自动配置", everywhere=not any(job.stop is not None for job in self.jobs))
        word = self._start_word(user, globalcfg.queue_id(globalcfg.WEEKLY))
        timerlog.write(name, "定时", STATUS_LABEL["info"], f"「周常」{word}，先自动配置再执行")
        self._jump_to_log(stay=True)
        self._spawn(lambda: self._weekly_work(plan, acc, growth, stop), {user}, stop, names)
        return True

    def _weekly_work(self, plan: WeeklyPlan, acc: dict[str, Any], reserve: bool, stop: threading.Event) -> None:
        """工作线程：每个存档先自动配置（只读），再一起执行。读到的次数交给主线程存（auto_store）。
        最后读的那个存档不下线，执行时接着用；所以最先要执行的存档（账号级任务的）放到最后读。"""
        with core.Door(acc.get("username", "")) as door:
            self._weekly_read_run(plan, acc, reserve, stop, door)

    def _weekly_read_run(self, plan: WeeklyPlan, acc: dict[str, Any], reserve: bool, stop: threading.Event, door: core.Door) -> None:
        values = {}
        first = plan.wides[0].slot if plan.wides else None
        for slot, base in sorted(plan.bases.items(), key=lambda kv: 0 if kv[0] == door.slot else 2 if kv[0] == first else 1):
            if stop.is_set():
                return
            try:
                values[slot] = core.read_auto(base, plan.reads, reserve, door=door)
            except Exception as exc:
                why = read_error(exc)
                self.events.put(("timed_note", (base.name, "error", f"「周常」自动配置失败，这个存档不执行：{why}")))
                if timeplan.network_failure("登录/进入角色失败：" + why):  # 连不上：和执行时登录失败一样约重试
                    self.events.put(("timed_net", (base, "登录/进入角色失败：" + why)))
                continue
            self.events.put(("auto_store", (acc, slot, values[slot])))
        accounts, idle = weekly_items(plan, values)
        for slot in idle:
            self.events.put(("timed_note", (plan.bases[slot].name, "info", "「周常」没有需要执行的任务")))
        if accounts and not stop.is_set():
            self._work(accounts, stop, door)
