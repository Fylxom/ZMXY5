"""执行、继续、停止；执行的结果推给等着的客户端。"""

from __future__ import annotations

import secrets
import time
from copy import deepcopy
from typing import Any, Callable

from PySide6.QtNetwork import QTcpSocket

from ... import core
from ...checks import is_slot
from ..rules import Job, run_items, shown_name
from .base import ControlBase, CtlError, command


class RunningCommands(ControlBase):
    def _ctl_keep(self, acc: dict[str, Any], slot: int, tid: str) -> Callable[[], None]:
        """记下 _ctl_apply 要改的那一处（账号级任务 = 这个账号的这项设置，普通任务 = 这个存档的设置），返回放回原样的函数：
        run 最后执行不了（没有可执行的项、账号正忙又插不进去）时撤掉这次写的选项，不留在设置里。原地放回，别处拿着的字典照样有效。"""
        user, key = acc.get("username", ""), str(slot)
        wide = self.store.data.get("wide")
        mine = wide.get(user) if isinstance(wide, dict) else None
        old_wide = deepcopy(mine.get(tid)) if isinstance(mine, dict) and isinstance(mine.get(tid), dict) else None
        saves = acc.get("saves")
        old_save = deepcopy(saves.get(key)) if isinstance(saves, dict) and isinstance(saves.get(key), dict) else None

        def put_back(holder: Any, name: str, old: dict[str, Any] | None) -> None:
            if not isinstance(holder, dict):
                return
            if old is None:
                holder.pop(name, None)
            elif isinstance(holder.get(name), dict):
                holder[name].clear()
                holder[name].update(old)
            else:
                holder[name] = old

        def undo() -> None:
            if tid in self.wide:
                put_back((self.store.data.get("wide") or {}).get(user), tid, old_wide)
            else:
                put_back(acc.get("saves"), key, old_save)
        return undo

    @command("run")
    def _ctl_run(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any] | None:
        """先在内存里写上这次的选项、生成执行项，确认能执行（有可执行的项；账号正忙时插得进去）了才存盘；执行不了就撤掉这次写的选项。"""
        acc, slot, spec = self._ctl_acc(args), self._ctl_slot(args), self._ctl_spec(args)
        sets = args.get("set") or {}
        if not isinstance(sets, dict):
            raise CtlError("选项格式不对")
        undo = self._ctl_keep(acc, slot, spec.id)
        notes = self._ctl_apply(acc, slot, spec, sets)
        tid, user = spec.id, acc.get("username", "")
        try:
            if tid in self.wide:
                accounts = self.store.wide_accounts([acc], self.wide, self._cookie_saver, tid)
            else:
                accounts = self._narrow_tasks([self.store.to_account(acc, self._cookie_saver(acc), slot)], tid, None)
            accounts = self._with_peers([a for a in accounts if a.tasks])
            if not accounts:
                raise CtlError("没有可执行的项（选项没有存）")
            busy = self._busy(user)
            if busy:
                refused, inserted = self._insert_busy(accounts)
                if not inserted:
                    raise CtlError(("；".join(refused) or "这个账号正在执行任务，结束后再试") + "（选项没有存）")
        except Exception:
            undo()
            raise
        self._ctl_changed(acc)  # 能执行了：这次写的选项存下来
        where = shown_name(accounts[0])
        for note in notes:
            self._ctl_send(sock, {"note": note})
        if busy:
            started = f"{where} 正在执行，已把 {spec.label} 插进去"
        else:
            self.store.clear_resumes()
            self.store.save()
            self._launch(accounts, "命令行：", stay=True)
            started = f"开始：{where} · {spec.label}"
        return self._ctl_follow(args, sock, started, [] if busy else accounts, accounts if busy else [])

    @command("start")
    def _ctl_start(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any] | None:
        """和点“开始”一样执行勾选的任务（账号级在前），不弹确认框。account 空 = 全部账号；slots 空 = 各存档都做。"""
        names, slots = args.get("accounts") or [], args.get("slots") or None
        if not isinstance(names, list) or slots is not None and not (isinstance(slots, list) and all(is_slot(n) for n in slots)):
            raise CtlError("账号 / 存档格式不对")
        picked = [self._ctl_acc({"account": n}) for n in names] if names else list(self.store.accounts)
        self._auto_open()
        # 同一个号写了两次（或一次写备注名一次写 4399 账号）、存档写了两次：只做一遍
        once: dict[Any, Any] = {}
        for a in picked:
            once.setdefault(a.get("username", ""), a)
        picked = list(once.values())
        slots = list(dict.fromkeys(slots)) if slots is not None else None
        once = {}
        for x in (x for a in picked for x in self.store.run_accounts(a, self._cookie_saver(a), slots)):
            once.setdefault((x.config.username, x.config.record_index), x)  # 按登录账号 + 存档去重
        accounts = self._with_peers(run_items(self.store, picked, list(once.values()), self.specs, self.wide, self._cookie_saver,
                                              with_wide=slots is None))  # 写了存档就不做账号级（和手机 start 同一份规则）
        if not accounts:
            raise CtlError("所选账号没有勾选任务")
        fresh = [a for a in accounts if not self._busy(a.config.username)]
        refused, inserted = [], []
        for a in accounts:  # 一个个插：要知道哪几个插进去了，只等它们的结果
            if a not in fresh:
                why, ok = self._insert_busy([a])
                refused += why
                inserted += [a] if ok else []
        for why in refused:
            self._ctl_send(sock, {"note": why})
        if not fresh and not inserted:
            raise CtlError("这些账号都在执行，结束后再试")
        if fresh:
            self.store.clear_resumes()  # 重新执行 = 作废旧断点（和“开始”一样）
            self.store.save()
            self._launch(fresh, "命令行：", stay=True)
        started = "开始：" + "、".join(dict.fromkeys(shown_name(a) for a in fresh)) if fresh else "已插进正在执行的账号"
        return self._ctl_follow(args, sock, started, fresh, inserted)

    @command("resume")
    def _ctl_resume(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any] | None:
        """和点“继续”一样：从各存档的断点接着做（暂停 / 被踢 / 断线留下的）。
        断点里有结果未知的项（被顶号时没等到结果）：要 unsure=redo（用户核对过确实没做成）或 unsure=drop（做成了 / 拿不准，跳过它们）。"""
        if self.jobs:
            raise CtlError("还有账号在执行，结束后再继续（断点是全部账号一起接着做的）")
        if not self.store.has_resume():
            if self._has_held():  # 只有停止时放着的定时：接回队列
                names = self._release_held()
                self._tick_timers()
                return {"result": "接着做停止时放着的定时：" + "、".join(names)}
            self.store.data.pop(self.HELD, None)  # 放着的都过了那一场
            raise CtlError("没有断点")
        if unsure := self.store.unsure_items():
            how = args.get("unsure")
            if how not in ("redo", "drop"):
                names = "、".join(f"{self.store.slot_name(self.store.label(acc), slot)}「{self.specs[t].title if t in self.specs else t}」"
                                 for acc, slot, t in unsure)
                raise CtlError(f"断点里这几项结果未知（被顶号时没等到结果，接着做可能再做一遍）：{names}。"
                               "先让用户在游戏里看一眼：确实没做成加 --redo-unsure，做成了或拿不准加 --drop-unsure")
            if how == "drop":
                for acc, slot, t in unsure:
                    self.store.drop_resume(acc, slot, t)
                self.store.save()
                if not self.store.has_resume():
                    raise CtlError("已跳过结果未知的项，断点里没有别的要做了")
        accounts = self._with_peers(self.store.resume_accounts(self.wide, self._cookie_saver))
        self.store.clear_resumes()  # 再次暂停时会重新记下
        self.store.save()
        if not accounts:
            self._resume_held()
            raise CtlError("断点里没有要做的任务（已清掉）")
        self._launch(accounts, "命令行：接着上次没做完的，", stay=True)
        self._resume_held()  # 停止时放着的定时：排在断点这次后面
        started = "继续：" + "、".join(dict.fromkeys(shown_name(a) for a in accounts))
        return self._ctl_follow(args, sock, started, accounts)

    @command("stop")
    def _ctl_stop(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        acc = self._ctl_acc(args)
        jobs = [j for j in self.jobs if acc.get("username", "") in j.users and j.stop is not None]
        if not jobs:
            if any(acc.get("username", "") in j.users for j in self.jobs):
                return {"result": f"{self.store.label(acc)} 正在登录读取（自动配置、读取、识别、导出这类），中途停不了，读完会自己结束"}
            return {"result": f"{self.store.label(acc)} 没有在执行"}
        now, said = args.get("now") is True, []
        for job in jobs:
            live = [t for t in core.engaged(job.stop) if t in self.specs]
            if live and not now:
                core.stop_after(job.stop)
                said.append("正打着一场，打完这场再停")
            elif live and any(self.specs[t].long_running for t in live):
                core.force_stop(job.stop)
                said.append("立即停止（强制断开）")
            else:
                job.stop.set()
                said.append("已停止")
            self._add_log(self._owner(job.users), "停止", "info", "命令行停止：" + said[-1])
        if held := self._hold_queued(frozenset(u for job in jobs for u in job.users)):
            said.append("排队的定时也先不做（resume 接着做）：" + "、".join(held))
        return {"result": "；".join(dict.fromkeys(said))}

    # ---- 等着的客户端：结果推给它
    def _ctl_follow(self, args: dict[str, Any], sock: QTcpSocket | None, started: str, accounts: list, inserted: list = ()) -> dict[str, Any] | None:
        """开始执行了：参数里 wait=false 就只回一句“开始了”（返回它）；否则（返回 None）这几个执行项的结果一条条推给客户端。
        新开的（accounts）等占着的账号都做完；插进正在执行的（inserted）只等插进去的那几个任务出最终结果，不等那边整批做完（那边的执行先结束了也收尾）。"""
        rid = f"{time.strftime('%H%M%S')}-{secrets.token_hex(3)}"
        if args.get("wait", True) is False:
            return {"result": started, "run": rid}
        self._ctl_runs[rid] = {"sock": sock, "users": {a.config.username for a in accounts},
                               "keys": {a.key for a in [*accounts, *inserted]},  # 按执行项的 key 认结果，不看名字
                               "pending": {a.key: (a.config.username, set(a.tasks)) for a in inserted}}
        self._ctl_send(sock, {"result": started, "run": rid})
        return None

    def _ctl_settle(self, rid: str) -> None:
        """新开的都做完、插进去的任务都出结果了：收尾。"""
        run = self._ctl_runs.get(rid)
        if run is not None and not run["users"] and not run["pending"]:
            self._ctl_runs.pop(rid)
            self._ctl_end(run["sock"], {"result": "中途停止" if run.get("stopped") else "执行结束", "run": rid})

    def _ctl_result(self, who: core.Account, r: core.TaskResult) -> None:
        if r.popup:  # UID 查询的资料：存一份，uid 命令按页看
            self._ctl_keep_uid(r.popup)
        if not r.log:
            return
        for run in self._ctl_runs.values():
            if who.key in run["keys"]:
                self._ctl_send(run["sock"], {"account": shown_name(who), "task": self._title(r.task),
                                             "status": r.status, "detail": r.detail or ""})
                if r.popup:
                    self._ctl_send(run["sock"], {"note": "资料已存好：uid 看概要和页目录，uid 页名 看某一页"})
        for rid, run in list(self._ctl_runs.items()):
            got = run["pending"].get(who.key)
            if got is not None and r.status != core.PROGRESS and r.task in got[1]:  # 插进去的任务出了最终结果
                got[1].discard(r.task)
                if not got[1]:
                    del run["pending"][who.key]
                self._ctl_settle(rid)

    def _ctl_jobdone(self, job: Job) -> None:
        if job.stop is None:
            return
        for rid, run in list(self._ctl_runs.items()):
            pending = run["pending"]
            gone = [k for k, (user, _t) in pending.items() if user in job.users]
            if not run["users"] & job.users and not gone:
                continue
            run["users"] -= job.users
            for k in gone:  # 插进去的那边执行结束了：没做到的也不会再做
                del pending[k]
            run["stopped"] = run.get("stopped", False) or core.stopping(job.stop)
            self._ctl_settle(rid)
