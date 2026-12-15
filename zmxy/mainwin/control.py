"""本机控制接口（照 Surge 的 External Controller，2026-11-22 用户要求：让 AI 一条命令就能查、改、执行，不用点界面）。

主程序开着时在 127.0.0.1 的随机端口监听，端口和口令写进设置文件夹的 ``controller.json``（``cli.controller_path()``）。客户端是 ``python -m zmxy.cli``。

协议：一行 JSON 请求 ``{"token": 口令, "cmd": 命令, "args": {...}}``；回一行或多行 JSON，最后一行带 ``"end": true``，
出错是 ``{"error": 说明, "end": true}``。``run`` 边执行边回进度，``watch`` 一直推日志直到客户端断开。
执行走主程序原来的路：消费保护、路由声明、同账号互斥都照旧。命令都在界面线程里处理。
"""

from __future__ import annotations

import json
import os
import secrets
import time
from copy import deepcopy
from dataclasses import replace
from typing import Any, Callable

from PySide6.QtNetwork import QHostAddress, QTcpServer, QTcpSocket
from PySide6.QtWidgets import QApplication

from .. import core, cli, globalcfg, timeplan
from ..widgets import STATUS_LABEL
from .parts import bring_front
from .rules import Job, apply_sets, has_weekly_switch, run_items, shown_name, task_on, weekly_items, weekly_plan, weekly_reads

MAX_LINE = 1 << 16
FIRST_WAIT = 120  # 秒：cli 在后台打开主程序后，等第一条命令
IDLE_KEEP = 60    # 秒：后台时最后一条命令做完后再留多久（接着发的命令不用重新打开）


class CtlError(Exception):
    """命令不对：回给客户端，不当成主程序出错。"""


class ControlMixin:
    def _start_control(self) -> None:
        """打开接口（只在真正运行的主程序里开；测试里建的窗口不开，不碰设置文件夹）。"""
        from . import phone
        phone.clean_temps(self.store)  # 顺带：上次导出手机包时程序被关掉、留下的 .tmp（里面有明文密码）
        self._ctl_server = QTcpServer(self)
        if not self._ctl_server.listen(QHostAddress(QHostAddress.LocalHost), 0):
            self._add_log("", "控制接口", "error", f"打不开：{self._ctl_server.errorString()}")
            return
        self._ctl_token = secrets.token_hex(16)
        self._ctl_watch: list[QTcpSocket] = []
        self._ctl_runs: dict[str, dict[str, Any]] = {}  # 执行编号 → {sock, users, keys（执行项的 Account.key）}
        self._ctl_socks: set[QTcpSocket] = set()
        self._ctl_waits: dict[tuple, QTcpSocket] = {}  # 要登录读的命令（自动配置、读取、识别、导出）：结果回到主线程再回给它
        self._ctl_until = time.monotonic() + FIRST_WAIT
        self._ctl_server.newConnection.connect(self._ctl_accept)
        cli.publish(self._ctl_server.serverPort(), self._ctl_token, os.getpid())

    # ---- 连接
    def _ctl_accept(self) -> None:
        while self._ctl_server.hasPendingConnections():
            sock = self._ctl_server.nextPendingConnection()
            self._ctl_socks.add(sock)
            sock.readyRead.connect(lambda s=sock: self._ctl_read(s))
            sock.disconnected.connect(lambda s=sock: self._ctl_gone(s))

    def _ctl_holding(self) -> bool:
        """后台模式（cli 不开界面打开的）别急着退出：有客户端连着，或者刚用过。"""
        if not hasattr(self, "_ctl_socks"):
            return False
        return bool(self._ctl_socks) or time.monotonic() < self._ctl_until

    def _bring_up(self) -> None:
        """后台跑着的主程序显示出窗口（用户又双击打开、或 cli open），之后和正常打开的一样。"""
        self.background, self._system_timers = False, True
        QApplication.instance().setQuitOnLastWindowClosed(True)
        bring_front(self)
        self._sync_schedule()

    def _ctl_gone(self, sock: QTcpSocket) -> None:
        self._ctl_socks.discard(sock)
        self._ctl_until = max(self._ctl_until, time.monotonic() + IDLE_KEEP)
        if sock in self._ctl_watch:
            self._ctl_watch.remove(sock)
        for run in self._ctl_runs.values():
            if run["sock"] is sock:
                run["sock"] = None  # 客户端不等了：任务照样做完
        self._ctl_drop(sock)
        sock.deleteLater()

    def _ctl_drop(self, sock: QTcpSocket) -> None:
        """这个客户端占着的等待项清掉（断开了、或命令出错了）：不然同样的命令一直回“还在进行”。后台读取照样做完，结果没人收就不回。"""
        for key in [k for k, s in self._ctl_waits.items() if s is sock]:
            del self._ctl_waits[key]
            getattr(self, "_ctl_wait_on", {}).pop(key, None)

    def _ctl_read(self, sock: QTcpSocket) -> None:
        if not sock.canReadLine():
            if sock.bytesAvailable() > MAX_LINE:
                self._ctl_end(sock, {"error": "请求太长"})
            return
        raw = bytes(sock.readLine(MAX_LINE)).decode("utf-8", errors="replace")
        try:
            req = json.loads(raw)
            if not isinstance(req, dict):
                raise ValueError
        except ValueError:
            return self._ctl_end(sock, {"error": "请求不是 JSON"})
        if not secrets.compare_digest(str(req.get("token") or ""), self._ctl_token):
            return self._ctl_end(sock, {"error": "口令不对"})
        cmd, args = str(req.get("cmd") or ""), req.get("args") or {}
        handler: Callable[[dict[str, Any], QTcpSocket], dict[str, Any] | None] | None = self._ctl_commands().get(cmd)
        if handler is None or not isinstance(args, dict):
            return self._ctl_end(sock, {"error": f"没有这个命令：{cmd}（有 {'、'.join(self._ctl_commands())}）"})
        try:
            out = handler(args, sock)
        except CtlError as exc:
            out = {"error": str(exc)}
        except Exception as exc:  # 命令有问题不能拖垮主程序
            out = {"error": f"{type(exc).__name__}: {exc}"}
        if out is not None and "error" in out:  # 出错前可能已经登记了等待项
            self._ctl_drop(sock)
        if out is not None:  # None = 流式，之后自己收尾
            self._ctl_end(sock, out)

    def _ctl_send(self, sock: QTcpSocket | None, obj: dict[str, Any]) -> None:
        if sock is None:
            return
        try:
            if sock.state() == QTcpSocket.ConnectedState:
                sock.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
                sock.flush()
        except RuntimeError:  # 已经被删掉
            pass

    def _ctl_end(self, sock: QTcpSocket | None, obj: dict[str, Any]) -> None:
        self._ctl_send(sock, {**obj, "end": True})
        try:
            if sock is not None and sock.state() == QTcpSocket.ConnectedState:
                sock.disconnectFromHost()
        except RuntimeError:
            pass

    def _ctl_commands(self) -> dict[str, Callable]:
        return {"status": self._ctl_status, "accounts": self._ctl_accounts, "tasks": self._ctl_tasks, "get": self._ctl_get,
                "set": self._ctl_set, "switch": self._ctl_switch, "run": self._ctl_run, "start": self._ctl_start, "resume": self._ctl_resume, "stop": self._ctl_stop,
                "log": self._ctl_log, "watch": self._ctl_watch_cmd, "timer": self._ctl_timer, "open": self._ctl_open,
                "auto": self._ctl_auto, "boat": self._ctl_boat, "recognize": self._ctl_recognize, "choices": self._ctl_choices,
                "pref": self._ctl_pref, "slotcfg": self._ctl_slotcfg, "account": self._ctl_account, "phone": self._ctl_phone,
                "update": self._ctl_update, "dogpool": self._ctl_dogpool, "uid": self._ctl_uid,
                "saves": self._ctl_saves, "preview": self._ctl_preview, "guess": self._ctl_guess}

    def _ctl_open(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        self._bring_up()
        return {"result": "已显示主程序窗口"}

    # ---- 找目标
    def _ctl_acc(self, args: dict[str, Any]) -> dict[str, Any]:
        name = str(args.get("account") or "")
        acc = next((a for a in self.store.accounts if name in (self.store.label(a), a.get("username"))), None)
        if acc is None:
            raise CtlError(f"找不到账号 {name}（accounts 看全部）")
        return acc

    def _ctl_slot(self, args: dict[str, Any]) -> int:
        slot = args.get("slot")
        if not isinstance(slot, int) or isinstance(slot, bool) or not 1 <= slot <= 8:
            raise CtlError("存档要是 1-8")
        return slot

    def _ctl_spec(self, args: dict[str, Any]) -> core.TaskSpec:
        spec = cli.find_task(self.specs, str(args.get("task") or ""))
        if spec is None:
            raise CtlError(f"找不到任务 {args.get('task')}（tasks 账号 存档 看全部）")
        return spec

    def _ctl_wide_view(self, acc: dict[str, Any], tid: str) -> dict[str, Any]:
        """只读：账号级任务的设置；没存过就给默认的，不建（只是查看不能往设置里多写东西）。"""
        rows = self.store.data.get("wide")
        mine = rows.get(acc.get("username", "")) if isinstance(rows, dict) else None
        got = mine.get(tid) if isinstance(mine, dict) else None
        return got if isinstance(got, dict) else {"on": self.wide[tid], "record": 1}

    def _ctl_options_view(self, acc: dict[str, Any], slot: int, tid: str) -> dict[str, Any]:
        """只读：这个任务现在的选项（没有存档 / 没存过 = 空，不建）。"""
        cfg = self._ctl_wide_view(acc, tid) if tid in self.wide else self.store.save_view(acc, slot)
        opts = cfg.get("options") if isinstance(cfg.get("options"), dict) else {}
        return opts.get(tid, {})

    def _ctl_weekly(self, tid: str) -> bool:
        """周常页上带开关的任务：开关存在存档的 weekly 里（“自动配置并执行”和周常定时只做打开的），不在 tasks 里（规则同手机，见 rules）。"""
        return has_weekly_switch(self.specs.get(tid))

    def _ctl_on(self, acc: dict[str, Any], slot: int, tid: str) -> bool:
        return task_on(self.store, acc, slot, self.specs[tid])

    def _ctl_task_row(self, acc: dict[str, Any], slot: int, spec: core.TaskSpec) -> dict[str, Any]:
        row = {"id": spec.id, "title": spec.title, "group": spec.group, "on": self._ctl_on(acc, slot, spec.id),
               "wide": spec.id in self.wide, "options": self._ctl_options_view(acc, slot, spec.id)}
        if spec.id in self.wide:
            wcfg = self._ctl_wide_view(acc, spec.id)
            row["record"] = self.store.wide_record(wcfg)  # 开着“多存档”时是今天（服务器时间）真正执行的那个存档
            row["multi"] = bool(wcfg.get("multi"))
        return row

    def _ctl_changed(self, acc: dict[str, Any]) -> None:
        """改了设置：存盘，界面正显示这个账号就重读一遍（不然界面上的旧勾选下次存盘会把改动盖掉）。"""
        self.store.save()
        if self.current is not None and self._acc() is acc:
            self.on_select()
        self.refresh_summaries()

    # ---- 查看
    def _ctl_status(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        jobs = []
        for job in self.jobs:
            jobs.append({"accounts": self._owner(job.users), "kind": "只读" if job.stop is None else ("定时" if job.timed else "执行"),
                         "fighting": [self._title(t) for t in sorted(core.engaged(job.stop))] if job.stop is not None else []})
        queue = [{"account": self.store.label(a), "slot": s, "task": self._title(t)} for a, s, t in self.timer_queue]
        cur = {"account": self.store.label(self._acc()), "slot": self.slot} if self.current is not None else None
        return {"pid": os.getpid(), "background": self.background, "jobs": jobs, "timer_queue": queue,
                "resume": self.store.has_resume() or self._has_held(), "selected": cur}

    def _ctl_accounts(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        rows = []
        for a in self.store.accounts:
            saves = sorted(int(k) for k in (a.get("saves") or {}) if str(k).isdigit())
            rows.append({"name": self.store.label(a), "saves": saves, "busy": self._busy(a.get("username", ""))})
        return {"accounts": rows}

    def _ctl_tasks(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        acc, slot = self._ctl_acc(args), self._ctl_slot(args)
        return {"account": self.store.label(acc), "slot": slot, "tasks": [self._ctl_task_row(acc, slot, s) for s in self.specs.values()]}

    def _ctl_get(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        acc, slot, spec = self._ctl_acc(args), self._ctl_slot(args), self._ctl_spec(args)
        return {**self._ctl_task_row(acc, slot, spec), "keys": cli.option_keys(spec)}

    def _ctl_log(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        """最近 n 行；account 认账号（备注名或 4399 账号，和别的命令一样），task 按标题包含筛；
        full = 每行再带上界面“完整日志”里这一次执行的全部记录；history = 读落盘的最近几天记录（关过程序也在）。"""
        n, what = args.get("n", 30), str(args.get("task") or "")
        if not isinstance(n, int) or isinstance(n, bool) or n <= 0:
            raise CtlError("条数要是正整数")
        if args.get("history"):  # 落盘的日志页记录（含之前开的几次程序），界面上的“历史”
            from .. import timerlog
            lines = timerlog.read(file=self.log_page_path()).splitlines()
            return {"result": "\n".join(lines[-n:]) or "还没有日志记录"}
        who = self.store.label(self._ctl_acc(args)) if args.get("account") else ""

        def mine(owner: str) -> bool:  # “账号1”不能匹配到“账号10 · 存档 1”
            return not who or owner == who or owner.startswith(who + " · ")
        picked = [i for i, r in enumerate(self.table.rows) if mine(str(r[1])) and (not what or what in r[2])][-n:]
        out: dict[str, Any] = {"rows": [list(self.table.rows[i]) for i in picked]}
        if args.get("full"):
            out["trails"] = [self.table.full_log(i) for i in picked]
        return out

    def _ctl_watch_cmd(self, args: dict[str, Any], sock: QTcpSocket) -> None:
        self._ctl_watch.append(sock)
        self._ctl_send(sock, {"result": "开始推送日志，断开连接即停"})
        return None

    def _ctl_push(self, row: tuple) -> None:
        """日志新增一行：推给 watch 的客户端。"""
        for sock in list(getattr(self, "_ctl_watch", ())):
            self._ctl_send(sock, {"row": list(row)})

    # ---- 修改
    def _ctl_set(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        acc, slot, spec = self._ctl_acc(args), self._ctl_slot(args), self._ctl_spec(args)
        sets = args.get("set") or {}
        if not isinstance(sets, dict) or not sets:
            raise CtlError("要写 键=值")
        notes = self._ctl_apply(acc, slot, spec, sets)
        self._ctl_changed(acc)
        return {"result": "；".join(notes), **self._ctl_task_row(acc, slot, spec)}

    def _ctl_apply(self, acc: dict[str, Any], slot: int, spec: core.TaskSpec, sets: dict[str, Any]) -> list[str]:
        """只改内存，存盘由调用方做。和手机 python -m zmxy.run 同一份（rules.apply_sets：先查完全部写法再改，
        规则和选择框一样，见 TaskSpec.validate；账号级任务的执行存档改成这次写的存档）。"""
        try:
            return apply_sets(self.store, acc, slot, spec, sets)
        except ValueError as exc:
            raise CtlError(str(exc))

    def _ctl_switch(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        acc, slot, spec, on = self._ctl_acc(args), self._ctl_slot(args), self._ctl_spec(args), args.get("on")
        if not isinstance(on, bool):
            raise CtlError("on 要是 true / false")
        if spec.id in self.wide:
            self._wide_cfg(acc, spec.id)["on"] = on
        else:
            sv, key = self.store.save_cfg(acc, slot), "weekly" if self._ctl_weekly(spec.id) else "tasks"
            tasks = [t for t in sv.get(key, []) if t != spec.id]
            sv[key] = tasks + [spec.id] if on else tasks
        self._ctl_changed(acc)
        return {"result": f"{spec.title} 开关{'打开' if on else '关上'}了", **self._ctl_task_row(acc, slot, spec)}

    # ---- 执行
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
        wait = args.get("wait", True) is not False
        rid = f"{time.strftime('%H%M%S')}-{secrets.token_hex(3)}"
        for note in notes:
            self._ctl_send(sock, {"note": note})
        if busy:
            started = f"{where} 正在执行，已把 {spec.title} 插进去"
        else:
            self.store.clear_resumes()
            self.store.save()
            self._launch(accounts, "遥控·", stay=True)
            started = f"开始：{where} · {spec.title}"
        if not wait:
            return {"result": started, "run": rid}
        return self._ctl_follow(sock, rid, started, [] if busy else accounts, accounts if busy else [])

    def _ctl_follow(self, sock: QTcpSocket, rid: str, started: str, accounts: list, inserted: list = ()) -> None:
        """等着的客户端：这几个执行项的结果推给它。新开的（accounts）等占着的账号都做完；
        插进正在执行的（inserted）只等插进去的那几个任务出最终结果，不等那边整批做完（那边的执行先结束了也收尾）。"""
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

    def _ctl_start(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any] | None:
        """和点“开始”一样执行勾选的任务（账号级在前），不弹确认框。account 空 = 全部账号；slots 空 = 各存档都做。"""
        names, slots = args.get("accounts") or [], args.get("slots") or None
        if not isinstance(names, list) or slots is not None and not (isinstance(slots, list) and all(
                isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= 8 for n in slots)):
            raise CtlError("账号 / 存档格式不对")
        picked = [self._ctl_acc({"account": n}) for n in names] if names else list(self.store.accounts)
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
            self._launch(fresh, "遥控·", stay=True)
        started = "开始：" + "、".join(dict.fromkeys(shown_name(a) for a in fresh)) if fresh else "已插进正在执行的账号"
        rid = f"{time.strftime('%H%M%S')}-{secrets.token_hex(3)}"
        if args.get("wait", True) is False:
            return {"result": started, "run": rid}
        return self._ctl_follow(sock, rid, started, fresh, inserted)

    def _ctl_result(self, who: core.Account, r: core.TaskResult) -> None:
        if r.popup:  # UID 查询的资料：存一份，uid 命令按页看
            self._ctl_keep_uid(r.popup)
        if not r.log:
            return
        for run in getattr(self, "_ctl_runs", {}).values():
            if who.key in run["keys"]:
                self._ctl_send(run["sock"], {"account": shown_name(who), "task": self._title(r.task),
                                             "status": STATUS_LABEL.get(r.status, r.status), "detail": r.detail or ""})
                if r.popup:
                    self._ctl_send(run["sock"], {"note": "资料已存好：uid 看概要和页目录，uid 页名 看某一页"})
        for rid, run in list(getattr(self, "_ctl_runs", {}).items()):
            got = run.get("pending", {}).get(who.key)
            if got is not None and r.status != core.PROGRESS and r.task in got[1]:  # 插进去的任务出了最终结果
                got[1].discard(r.task)
                if not got[1]:
                    del run["pending"][who.key]
                self._ctl_settle(rid)

    def _ctl_jobdone(self, job: Job) -> None:
        runs = getattr(self, "_ctl_runs", {})
        if job.stop is None:
            return
        for rid, run in list(runs.items()):
            pending = run.setdefault("pending", {})
            gone = [k for k, (user, _t) in pending.items() if user in job.users]
            if not run["users"] & job.users and not gone:
                continue
            run["users"] -= job.users
            for k in gone:  # 插进去的那边执行结束了：没做到的也不会再做
                del pending[k]
            run["stopped"] = run.get("stopped", False) or core.stopping(job.stop)
            self._ctl_settle(rid)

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
        self._launch(accounts, "继续（从断点）", stay=True)
        self._resume_held()  # 停止时放着的定时：排在断点这次后面
        started = "继续：" + "、".join(dict.fromkeys(shown_name(a) for a in accounts))
        rid = f"{time.strftime('%H%M%S')}-{secrets.token_hex(3)}"
        if args.get("wait", True) is False:
            return {"result": started, "run": rid}
        return self._ctl_follow(sock, rid, started, accounts)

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
            self._add_log(self._owner(job.users), "停止", "info", "遥控停止：" + said[-1])
        if held := self._hold_queued(frozenset(u for job in jobs for u in job.users)):
            said.append("排队的定时也先不做（resume 接着做）：" + "、".join(held))
        return {"result": "；".join(dict.fromkeys(said))}

    # ---- 定时
    def _ctl_timer(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        action = args.get("action", "list")
        if action == "list":
            rows = []
            for item in globalcfg.ITEMS:
                cfg = globalcfg.section(self.store, item)
                rows.append({"id": item, "title": globalcfg.TITLES.get(item, item), "on": cfg.get("on") is True,
                             "targets": [{"account": self.store.label(a), "slots": s} for a, s in globalcfg.targets(self.store, item)]})
            return {"timers": rows}
        if action == "log":
            from .. import timerlog
            n = args.get("n", 30)
            if not isinstance(n, int) or isinstance(n, bool) or n <= 0:
                raise CtlError("条数要是正整数")
            lines = (timerlog.read() or "").splitlines()
            return {"result": "\n".join(lines[-n:]) or "还没有定时执行的记录"}
        if action not in ("run", "set", "tick"):
            raise CtlError("timer 只有 list / run / set / tick / log")
        name = str(args.get("item") or "")
        item = next((i for i in globalcfg.ITEMS if name in (i, globalcfg.TITLES.get(i))), None)
        if item is None:
            raise CtlError(f"找不到定时项 {name}（timer list 看全部）")
        if action == "set":
            return self._ctl_timer_set(item, args.get("set") or {})
        if action == "tick":
            return self._ctl_timer_tick(item, args)
        if not globalcfg.targets(self.store, item):
            raise CtlError(f"{globalcfg.TITLES[item]}还没有存档打勾")
        self._queue_now(item)
        return {"result": f"{globalcfg.TITLES[item]}：已排进定时队列（和“立即执行”一样），进度用 watch / log 看"}

    def _ctl_timer_set(self, item: str, sets: Any) -> dict[str, Any]:
        """定时页一行的设置：on / at（HH:MM）/ weekdays（0=周一…6=周日）/ growth / session（noon/evening/both）/ delay（分钟）。
        规则和连带动作和定时页是同一份（globalcfg.apply）：先查完全部键，错一个就一个都不改。"""
        if not isinstance(sets, dict) or not sets:
            raise CtlError("要写 键=值：" + "、".join(globalcfg.SETTING_KEYS))
        try:
            globalcfg.apply(self.store, item, sets)
        except ValueError as exc:
            raise CtlError(str(exc))
        said = [f"{key}={json.dumps(value, ensure_ascii=False)}" for key, value in sets.items()]
        self._ctl_timer_saved()
        note = timeplan.cup_note(globalcfg.section(self.store, item)) if item == timeplan.CUP else ""
        return {"result": f"{globalcfg.TITLES[item]}：" + "、".join(said) + (f"（{note}）" if note else ""), "timer": self._ctl_timer_row(item)}

    def _ctl_timer_tick(self, item: str, args: dict[str, Any]) -> dict[str, Any]:
        """“参加的存档”表里勾 / 取消一格（表里没有这一行就加上）。账号级的勾 = 开着 + 执行存档改成这一格的存档。"""
        acc, slot, on = self._ctl_acc(args), self._ctl_slot(args), args.get("on")
        if not isinstance(on, bool):
            raise CtlError("要写 on 或 off")
        globalcfg.add_row(self.store, acc["username"], slot)
        self._set_cell(item, acc, slot, on)
        self._ctl_timer_saved()
        self.refresh_summaries()
        return {"result": f"{globalcfg.TITLES[item]}：{self.store.label(acc)} 存档 {slot} {'勾上' if on else '取消'}了", "timer": self._ctl_timer_row(item)}

    def _ctl_timer_row(self, item: str) -> dict[str, Any]:
        cfg = globalcfg.section(self.store, item)
        return {"id": item, "title": globalcfg.TITLES.get(item, item), "on": cfg.get("on") is True,
                "settings": {k: cfg[k] for k in ("at", "weekdays", "growth", "session", "delay") if k in cfg},
                "targets": [{"account": self.store.label(a), "slots": s} for a, s in globalcfg.targets(self.store, item)]}

    def _ctl_timer_saved(self) -> None:
        self._global_changed()
        if getattr(self, "global_view", False):
            self._apply_global_view()

    # ---- 要登录读的（自动配置、时光之舟读取、识别、选择框读取）：后台线程读，结果回到主线程存好再回给客户端
    def _ctl_wait(self, key: tuple, sock: QTcpSocket, event: str | None = None) -> None:
        """登记等待项。结果事件的名字是 ctl_ 开头的，事件第一项就是这个键（自己带着），不用写 event；
        结果走界面原有的事件（识别结束活动的 limited、装更新的 update_ready）时写上事件名：处理出错时按它找到等着的客户端。"""
        if key in self._ctl_waits:
            raise CtlError("同样的读取还在进行，等它结束")
        self._ctl_waits[key] = sock
        if not hasattr(self, "_ctl_wait_on"):
            self._ctl_wait_on: dict[tuple, str] = {}
        self._ctl_wait_on.pop(key, None)
        if event is not None:
            self._ctl_wait_on[key] = event

    def _ctl_notify(self, key: tuple, obj: dict[str, Any]) -> bool:
        getattr(self, "_ctl_wait_on", {}).pop(key, None)
        sock = getattr(self, "_ctl_waits", {}).pop(key, None)
        if sock is None:
            return False
        self._ctl_end(sock, obj)
        return True

    def _on_ctl_done(self, data: tuple) -> None:
        key, obj = data
        self._ctl_notify(key, obj)

    def _ctl_event_failed(self, kind: str, data: Any, exc: Exception) -> None:
        """events 队列里一个事件处理到一半出错（_pump 调）：命令行在等它的结果就回错误、清掉等待项（不然同样的命令一直回“还在进行”，客户端一直挂着）。
        找等待项不靠对照表：ctl_ 开头的事件第一项就是键；别的事件看登记时写的事件名（_ctl_wait 的 event）。"""
        try:
            waits = getattr(self, "_ctl_waits", {})
            if kind.startswith("ctl_") and isinstance(data, tuple) and data and data[0] in waits:
                keys = [data[0]]
            else:
                keys = [k for k, ev in getattr(self, "_ctl_wait_on", {}).items() if ev == kind and k in waits]
            for key in keys:
                self._ctl_notify(key, {"error": f"主程序处理结果时出错：{type(exc).__name__}: {exc}"})
        except Exception:  # 数据不是想的样子：不再连累别的
            pass

    def _ctl_guard(self, key: tuple, fn: Callable, *args: Any) -> None:
        """不经 events 队列调的收尾（定时器里重试）：出错也回给等着的客户端。"""
        try:
            fn(*args)
        except Exception as exc:
            self._ctl_notify(key, {"error": f"主程序处理结果时出错：{type(exc).__name__}: {exc}"})

    def _ctl_reader(self, acc: dict[str, Any], slot: int) -> Any:
        if self._busy(acc.get("username", "")):
            raise CtlError(f"{self.store.label(acc)} 正在执行，结束后再读")
        try:
            return self.store.to_account(acc, self._cookie_saver(acc), slot)
        except Exception as exc:
            raise CtlError(f"账号配置错误：{exc}")

    def _ctl_auto(self, args: dict[str, Any], sock: QTcpSocket) -> None:
        """周常页“自动配置”（run=True：“自动配置并执行”）：登录只读出各周常现有的次数，存进这个存档；run 再执行。"""
        from .running import read_error
        acc, slot = self._ctl_acc(args), self._ctl_slot(args)
        account = replace(self._ctl_reader(acc, slot), peers=self._peers_ready())  # 徒弟账号的登录信息在主线程先生成好
        specs = weekly_reads(self.specs)
        reserve, key = self.reserve_var.get(), ("auto", acc.get("username", ""))
        run, wait = args.get("run") is True, args.get("wait", True) is not False
        self._ctl_wait(key, sock)

        def work() -> None:
            try:
                value = core.read_auto(account, specs, reserve)
            except Exception as exc:
                value = read_error(exc)
            self.events.put(("ctl_auto", (key, acc, slot, value, run, wait)))

        self._spawn(work, {acc.get("username", "")})
        self._ctl_send(sock, {"note": f"{self.store.slot_name(self.store.label(acc), slot)}：登录读各周常现有的次数…"})
        return None

    def _on_ctl_auto(self, data: tuple) -> None:
        key, acc, slot, value, run, wait = data
        if not isinstance(value, dict):
            self._ctl_notify(key, {"error": f"自动配置失败：{value}"})
            return
        here = self.current is not None and self._acc() is acc and self.slot == slot
        skipped = self._store_auto(acc, slot, value, here)
        counts = [f"{self._title(t)} {n}" for t, n in value.items() if isinstance(n, int) and not isinstance(n, bool)]
        note = "读到的次数：" + ("、".join(counts) or "无") + (f"；没读到未改：{'、'.join(skipped)}" if skipped else "")
        if not run:
            self._ctl_notify(key, {"result": note})
            return
        self._ctl_send(self._ctl_waits.get(key), {"note": note})
        self._ctl_weekly_go(key, acc, slot, value, wait)

    def _ctl_weekly_go(self, key: tuple, acc: dict[str, Any], slot: int, value: dict, wait: bool, tries: int = 0) -> None:
        """“自动配置并执行”的执行那一半：和周常页一样，做开着开关、次数大于 0 的周常，两个商店，没领的上届奖励；该选的没选的不做。"""
        from PySide6.QtCore import QTimer
        if self._busy(acc.get("username", "")):  # 读取线程刚结束，等它真正退出
            if tries < 50:
                QTimer.singleShot(200, lambda: self._ctl_guard(key, self._ctl_weekly_go, key, acc, slot, value, wait, tries + 1))
            else:
                self._ctl_notify(key, {"error": "读取线程一直没结束，没有开始执行"})
            return
        plan = weekly_plan(self.store, acc, [slot], self.specs, self.wide, self._cookie_saver)  # 规则和周常页、定时、手机同一份（rules）
        accounts, _idle = weekly_items(plan, {slot: value})
        if plan.missing[slot]:
            self._ctl_send(self._ctl_waits.get(key), {"note": "没选，不做：" + "、".join(self._title(t) for t in plan.missing[slot])})
        if not accounts:
            self._ctl_notify(key, {"result": "没有需要执行的周常任务（只做打开了开关、次数大于 0 的）"})
            return
        accounts = self._with_peers(accounts)
        self.store.clear_resumes()
        self.store.save()
        self._launch(accounts, "遥控·周常·", stay=True)
        started = "开始：" + "、".join(self._title(t) for t in sorted({t for a in accounts for t in a.tasks}, key=core.display_rank))
        sock = self._ctl_waits.pop(key, None)
        rid = f"{time.strftime('%H%M%S')}-{secrets.token_hex(3)}"
        if not wait:
            self._ctl_end(sock, {"result": started, "run": rid})
        else:
            self._ctl_follow(sock, rid, started, accounts)

    def _ctl_boat(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any] | None:
        """时光之舟：read=True 先登录读一次（和“读取”按钮一样），再给看板。兑换用 run 账号 存档 time_boat levels=[目标] times=次数。"""
        from ..tasks import time_boat
        from .running import read_error
        acc, slot = self._ctl_acc(args), self._ctl_slot(args)
        if args.get("read") is False:
            return {"result": time_boat.board_text(self.store.save_view(acc, slot))}
        account = self._ctl_reader(acc, slot)
        key = ("boat", acc.get("username", ""), slot)
        self._ctl_wait(key, sock)

        def work() -> None:
            try:
                self.events.put(("ctl_boat", (key, acc, slot, time_boat.profile(core.read_info(account)))))
            except Exception as exc:
                self.events.put(("ctl_boat", (key, acc, slot, read_error(exc))))

        self._spawn(work, {acc.get("username", "")})
        return None

    def _on_ctl_boat(self, data: tuple) -> None:
        """命令行 boat 的读取结果（事件带着等待项的键）：和“读取”按钮一样存好（boat._on_boat），再由 _ctl_boat_read 回给客户端。"""
        self._on_boat(data[1:])

    def _ctl_boat_read(self, acc: dict[str, Any], slot: int, value: Any) -> None:
        """时光之舟读取的结果回来了（boat._on_boat 调）：等着的客户端回看板。"""
        from ..tasks import time_boat
        key = ("boat", acc.get("username", ""), slot)
        if isinstance(value, dict):
            self._ctl_notify(key, {"result": time_boat.board_text(self.store.save_view(acc, slot))})
        else:
            self._ctl_notify(key, {"error": f"读取失败：{value}"})

    def _ctl_recognize(self, args: dict[str, Any], sock: QTcpSocket) -> None:
        """活动页“识别结束活动”：登录读服务器时间，档期已过的限时任务关掉开关。从这个账号这个存档开始试。"""
        from .running import read_error
        acc, slot = self._ctl_acc(args), self._ctl_slot(args)
        first = self._ctl_reader(acc, slot)
        tries = [(acc, slot)] + [(acc, n) for n in range(1, 9) if n != slot]
        tries += [(a, self.acc_slots.get(self._acc_key(a), 1)) for a in self.store.accounts
                  if a is not acc and not self._busy(a.get("username", ""))]
        built = self._recognize_accounts(tries, first)  # 主线程先生成好，工作线程不碰设置数据
        self._ctl_wait(("recognize",), sock, event="limited")  # 结果走活动页原有的 limited 事件
        specs = list(self.limited_specs)

        def work() -> None:
            try:
                self._recognize(tries, first, specs, built)
            except Exception as exc:
                self.events.put(("limited", read_error(exc)))

        self._spawn(work, {a.get("username", "") for a, _n in tries})
        return None

    def _ctl_recognized(self, data: Any) -> None:
        """limited._on_limited 调：识别的结果回给等着的客户端。"""
        if isinstance(data, dict):
            ended = [self._title(t) for t in data.get("ended", ())]
            self._ctl_notify(("recognize",), {"result": "已结束的活动：" + ("、".join(ended) or "无") + "（开着的已关掉；重新开放的：开了“重新开放自动打开”的存档已把当初关掉的打开，其余不动，按存档用 slot 账号 存档 reopen=true）"})
        else:
            self._ctl_notify(("recognize",), {"error": f"识别失败：{data}"})

    # ---- 选择框里能选什么
    def _ctl_cfg(self, acc: dict[str, Any], slot: int, tid: str, create: bool = False) -> dict[str, Any]:
        """和选择框用的同一份：普通任务 = 这个存档；账号级 = 账号的选项 + 它真正执行的存档（开着“多存档”= 今天那个）的 profile。
        create=False 只是查看：没有的不建（不往设置里多写空存档）；要存读到的东西才 create=True。"""
        if tid not in self.wide:
            return self.store.save_cfg(acc, slot) if create else self.store.save_view(acc, slot)
        if not create:
            wcfg = self._ctl_wide_view(acc, tid)
            return {"options": wcfg.get("options") or {}, "profile": self.store.save_view(acc, self.store.wide_record(wcfg)).get("profile") or {}}
        wcfg = self._wide_cfg(acc, tid)
        return {"options": wcfg.setdefault("options", {}), "profile": self.store.save_cfg(acc, self.store.wide_record(wcfg)).setdefault("profile", {})}

    def _ctl_choices(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any] | None:
        """选择框里能选的项（值 + 名字）、开关、附加行、现在选的。read=True：先登录读一次角色信息（选择框里的“读取”），再列。"""
        from .running import read_error
        acc, slot, spec = self._ctl_acc(args), self._ctl_slot(args), self._ctl_spec(args)
        loader = self._ctl_loader(spec)
        if args.get("read") is not True:
            return self._ctl_choice_list(acc, slot, spec)
        if loader is None:
            raise CtlError(f"{spec.title} 的选择框没有“读取”")
        record = self.store.wide_record(self._ctl_wide_view(acc, spec.id)) if spec.id in self.wide else slot  # 账号级：读它今天真正执行的存档
        account = self._ctl_reader(acc, record)
        key = ("choices", acc.get("username", ""), slot, spec.id)
        self._ctl_wait(key, sock)

        def work() -> None:
            try:
                got: Any = loader(core.read_info(account))
            except Exception as exc:
                got = read_error(exc)
            self.events.put(("ctl_choices", (key, acc, slot, spec, got)))

        self._spawn(work, {acc.get("username", "")})
        return None

    def _ctl_loader(self, spec: core.TaskSpec) -> Callable | None:
        if spec.id == "refine":  # 自动洗练有自己的选择框：读法宝和翅膀
            from ..tasks import refine
            return lambda info: {**refine.feather_profile(info), **refine.fabao_profile(info)}
        return spec.choices.load if spec.choices is not None else None

    def _on_ctl_choices(self, data: tuple) -> None:
        key, acc, slot, spec, got = data
        if not isinstance(got, dict):
            self._ctl_notify(key, {"error": f"读取失败：{got}"})
            return
        self._ctl_cfg(acc, slot, spec.id, create=True).setdefault("profile", {}).update(got)
        self.store.save()
        self.refresh_summaries()
        self._ctl_notify(key, {"note": "已读取角色信息", **self._ctl_choice_list(acc, slot, spec)})

    def _ctl_choice_list(self, acc: dict[str, Any], slot: int, spec: core.TaskSpec) -> dict[str, Any]:
        cfg = self._ctl_cfg(acc, slot, spec.id)
        opts = cfg.get("options", {}).get(spec.id, {})
        out: dict[str, Any] = {"id": spec.id, "title": spec.title, "options": opts, "keys": cli.option_keys(spec)}
        if spec.modes:
            out["modes"] = [[v, t] for v, t in spec.modes]
        ch = spec.choices
        if spec.id == "refine":
            prof = cfg.get("profile") or {}
            out["profile"] = {k: prof[k] for k in ("fabaos", "wings") if k in prof}
            if not out["profile"]:
                out["note"] = "还没读过法宝和翅膀：加 --read 先登录读一次"
            return out
        if ch is None:
            return out
        profile = cfg.get("profile") or {}
        toggles = {k: bool(opts.get(k, dict(ch.toggle_defaults).get(k, False))) for k, _ in ch.toggles}
        items = ch.toggle_items(toggles) if ch.toggle_items else ch.items() if ch.items else []
        if ch.available is not None:
            items = [(v, n) for v, n in items if ch.available(v, profile)]
        out["grid"] = {"key": ch.option, "noun": ch.noun, "limit": ch.limit, "times": ch.times, "items": [[v, n] for v, n in items]}
        out["toggles"] = [[k, text, toggles[k]] for k, text in ch.toggles]
        picks = []
        for pk in ch.picks:
            row: dict[str, Any] = {"key": pk.key, "label": pk.label, "single": pk.single}
            if pk.number is not None:
                row["number"] = list(pk.number)
            elif not pk.text:
                row["items"] = [[v, n] for v, n in pk.items(cfg)]
            picks.append(row)
        out["picks"] = picks
        if ch.load is not None and not profile:
            out["note"] = "这个选择框要先读角色信息：加 --read 先登录读一次"
        return out

    # ---- 全局开关、存档设置
    PREFS = {"reserve": "按养成周留次数（周常页）", "remind": "时光之舟次数提醒", "jump": "执行后跳到日志",
             "update_auto": "启动时自动检查更新", "update_preview": "接收预览版", "table_restart": "游戏更新后自动重启"}
    UPDATE_PREFS = {"update_auto": ("auto", True), "update_preview": ("preview", False),
                    "table_restart": ("table_restart", True)}  # 存在设置的 update 里：键、没存过时的值

    def _ctl_pref(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        sets = args.get("set") or {}
        if not isinstance(sets, dict):
            raise CtlError("要写 键=值")
        switches = {"reserve": self.reserve_var, "remind": self.remind_var, "jump": self.jump_var}
        if any(k not in self.PREFS or not isinstance(v, bool) for k, v in sets.items()):  # 先查完再改：错一个就一个都不改
            raise CtlError("能改的：" + "、".join(f"{k}（{t}）" for k, t in self.PREFS.items()) + "，值是 true / false")
        for k, v in sets.items():
            if k in switches:
                switches[k].set(v)
            else:
                self._update_cfg()[self.UPDATE_PREFS[k][0]] = v
        if sets:
            self._save_ui()
            self.refresh_reserve()
            self.refresh_boat()
        now = {k: switches[k].get() for k in switches}
        for k, (key, default) in self.UPDATE_PREFS.items():
            now[k] = self._update_cfg().get(key, default) is True
        return {"result": "\n".join(f"{k} = {'开' if now[k] else '关'}  {t}" for k, t in self.PREFS.items())}

    def _ctl_slotcfg(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        """按存档的：不拾取（no_pickup=[种类…]）、同物归库（tidy=true/false，tidy_every=每几个任务归一次，0 = 做完后一次）、
        活动页“重新开放自动打开”（reopen=true/false）。"""
        from .. import pickup
        acc, slot = self._ctl_acc(args), self._ctl_slot(args)
        sets = args.get("set") or {}
        if not isinstance(sets, dict):
            raise CtlError("要写 键=值")
        kinds = dict(pickup.OPTIONS)
        for k, v in sets.items():  # 先查完全部键再改：错一个就一个都不改
            if k == "no_pickup":
                if not isinstance(v, list) or not all(x in kinds for x in v):
                    raise CtlError("no_pickup 要写成 [\"spirit\",\"exp\"]，种类：" + "、".join(f"{k}（{t}）" for k, t in pickup.OPTIONS))
            elif k in ("tidy", "reopen"):
                if not isinstance(v, bool):
                    raise CtlError(f"{k} 要是 true / false")
            elif k == "tidy_every":
                if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                    raise CtlError("tidy_every 是 0 以上的整数（0 = 全部做完后归一次）")
            else:
                raise CtlError("能改的：no_pickup、tidy、tidy_every、reopen")
        if sets:  # 只是查看就不建这个存档的设置
            sv = self.store.save_cfg(acc, slot)
            tidy = dict(sv.get("tidy") if isinstance(sv.get("tidy"), dict) else {"on": False, "every": 0})
            if "no_pickup" in sets:
                sv["no_pickup"] = [x for x in kinds if x in sets["no_pickup"]]
            if "tidy" in sets:
                tidy["on"] = sets["tidy"]
            if "tidy_every" in sets:
                tidy["every"] = sets["tidy_every"]
            if "tidy" in sets or "tidy_every" in sets:
                sv["tidy"] = tidy
            if "reopen" in sets:
                self.store.set_reopen(acc, slot, sets["reopen"])
            self._ctl_changed(acc)
        sv = self.store.save_view(acc, slot)
        picked = [kinds[x] for x in sv.get("no_pickup", ()) if x in kinds]
        t = sv.get("tidy") if isinstance(sv.get("tidy"), dict) else {}
        return {"result": f"{self.store.label(acc)} · 存档 {slot}\n不拾取：{'、'.join(picked) or '无'}\n"
                          f"同物归库：{'开' if t.get('on') else '关'}（每 {t.get('every', 0)} 个任务一次，0 = 全部做完后）\n"
                          f"重新开放自动打开（活动页）：{'开' if sv.get(self.store.REOPEN_ON) is True else '关'}"}

    # ---- 账号
    def _ctl_account(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        action, sets = args.get("action"), args.get("set") or {}
        if action == "add":
            acc = self._blank_account()
            self._ctl_account_fields(acc, sets, new=True)  # 查过了才加进账号列表（Store.write_account）
            self.store.save()
            self.refresh_accounts(self.current if self.current is not None else 0)
            return {"result": f"已添加账号 {self.store.label(acc)}"}
        acc = self._ctl_acc(args)
        name = self.store.label(acc)
        if self._busy(acc.get("username", "")):
            raise CtlError(f"{name} 正在执行，结束后再改")
        if action == "edit":
            self._ctl_account_fields(acc, sets, new=False)
            self.store.save()
            self.refresh_accounts(self.current)
            return {"result": f"已改好 {self.store.label(acc)}：" + "、".join("密码" if "password" in k else k for k in sets)}
        if args.get("yes") is not True:
            raise CtlError("这个操作不能撤销：确认后加 --yes 再执行")
        if action == "delete":
            self.store.delete_account(acc)  # 这个登录名的记录一起清掉（Store.delete_account），之后再加回来是新的
            self.store.save()
            self.refresh_accounts()
            return {"result": f"已删除账号 {name}"}
        if action == "reset":
            slot = args.get("slot")
            if slot is None:
                self.store.reset_account(acc)
                what = "全部存档和账号级任务的设置"
            else:
                self.store.reset_save(acc, self._ctl_slot(args))
                what = f"存档 {slot} 的设置"
            self.store.save()
            self.on_select()
            return {"result": f"已把 {name} {what}重置为默认（登录信息和备注名不动）"}
        raise CtlError("account 只有 add / edit / delete / reset")

    def _ctl_account_fields(self, acc: dict[str, Any], sets: Any, new: bool) -> None:
        """命令行的写法在这里查（只能写这几个键、都要是文字）；查重、改登录名、加密存和“添加 / 编辑账号”框是同一份（Store.write_account）。
        name 备注名，username 4399 账号，password / second_password。new：acc 是还没加进列表的新账号，写好才加进去。"""
        fields = self.store.ACCOUNT_FIELDS
        if not isinstance(sets, dict) or any(k not in fields for k in sets) or (not new and not sets):
            raise CtlError("能写的：" + "、".join(fields))
        bad = [k for k, v in sets.items() if not isinstance(v, str)]  # 都是文字、原样存：不能按 JSON 读（1e5 → 100000.0、true → True、null → 清空）
        if bad:
            raise CtlError("、".join(bad) + " 要写成文字（命令行写的原样发送；清空就写 键=）")
        error = self.store.write_account(acc, sets)
        if error:
            raise CtlError(error)

    # ---- 导出手机技能
    def _ctl_phone(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any] | None:
        """设置里的“导出手机技能”：选中的账号（空 = 全部）打成 Open Minis 技能包。设置在主线程复制，写包放后台。
        action=delete（要 yes）：和“删除导出的包”一样，删掉导出过的全部包（换过位置的也删）。"""
        from .. import run
        from . import phone
        if self._phone_busy():
            raise CtlError("正在导出手机包，等它写完")
        if args.get("action") == "delete":
            there = phone.existing(self.store)
            if not there:
                return {"result": "没有导出过的包要删"}
            if args.get("yes") is not True:
                raise CtlError("要删的包：" + "、".join(map(str, there)) + "\n删了不能撤销：确认后加 --yes 再执行")
            gone, failed = phone.delete_packs(self.store)
            self.store.save()
            text = "已删除：" + ("、".join(map(str, gone)) or "无")
            if failed:
                raise CtlError(text + "\n删不掉（可能正被同步或打开）：" + "；".join(failed))
            return {"result": text}
        names = args.get("accounts") or []
        if not isinstance(names, list):
            raise CtlError("账号格式不对")
        picked = [self.store.label(self._ctl_acc({"account": n})) for n in names]
        try:
            settings, missing = run.pack_settings(self.store, picked)
        except ValueError as exc:
            raise CtlError(str(exc))
        folder = args.get("dir")
        if folder:
            from pathlib import Path
            if not Path(str(folder)).is_dir():
                raise CtlError(f"没有这个文件夹：{folder}")
            self.store.data.setdefault("phone_export", {})["dir"] = str(Path(str(folder)))
            self.store.save()
        target, key = run.pack_target(self.store), ("phone",)
        self._ctl_wait(key, sock)

        def reply(result: Any) -> tuple[str, Any]:
            if isinstance(result, str):
                return "ctl_done", (key, {"error": result})
            note = f"；这些账号解不开密码，手机上登录不了：{'、'.join(missing)}" if missing else ""
            return "ctl_done", (key, {"result": f"已导出 {len(settings['accounts'])} 个账号（{result / 1048576:.1f} MB）：{target}{note}\n"
                                                "包里有明文密码，只传给自己；传完删掉（phone --delete --yes）。"})

        self._phone_write(target, settings, reply)
        return None

    # ---- 程序更新（设置里的“检查更新”）：AI 先 check 看有没有新版、说明给用户，用户同意了再 install
    def _ctl_update(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any] | None:
        import threading
        from .. import appupdate
        action = args.get("action") or "check"
        cfg = self._update_cfg()
        if action == "mirror":
            want = args.get("mirror")
            if want is not None:
                if want not in appupdate.MIRRORS:
                    raise CtlError("下载线路只有：" + "、".join(f"{k}（{v[0]}）" for k, v in appupdate.MIRRORS.items()))
                cfg["mirror"] = want
                self.store.save()
            now = self._update_mirror()
            return {"result": "下载线路：" + "、".join(f"{'▶' if k == now else ' '}{k}（{v[0]}）" for k, v in appupdate.MIRRORS.items())}
        if action == "cancel":
            if getattr(self, "_update_cancel", None) is None:
                return {"result": "没有在下载"}
            self.cancel_update()
            return {"result": "正在取消下载"}
        if not appupdate.enabled():
            raise CtlError("源码运行没有自动更新（只有打包版能更新）")
        if action == "skip":
            release = getattr(self, "_ctl_release", None)
            if release is None:
                raise CtlError("先 update check 看到新版本再跳过")
            cfg["skip"] = release.tag
            self.store.save()
            return {"result": f"以后自动检查不再提醒 {release.tag}"}
        if action not in ("check", "install"):
            raise CtlError("update 只有 check / install / skip / mirror / cancel")
        if self._update_busy:
            raise CtlError("正在检查或下载更新，等它结束")
        if action == "install" and (self.jobs or self.timer_queue or self.timed_names):
            raise CtlError("有任务正在执行，等它结束后再更新")
        key = ("update",)
        self._ctl_wait(key, sock, event="update_ready")  # 下载好了、装的时候出错：_on_update_ready 处理到一半出错也回错误给它
        self._update_busy = True
        mirror, preview = self._update_mirror(), cfg.get("preview") is True

        def work() -> None:
            try:
                result: Any = appupdate.check(mirror, preview)
            except appupdate.UpdateError as exc:
                result = str(exc)
            except Exception as exc:
                result = f"检查失败：{type(exc).__name__}"
            self.events.put(("ctl_update", (key, action == "install", args.get("restart") is True, result)))

        threading.Thread(target=work, name="ctl-update-check", daemon=True).start()
        return None

    def _on_ctl_update(self, data: tuple) -> None:
        from .. import appupdate
        key, install, restart, result = data
        self._update_busy = False
        if isinstance(result, str):
            self._ctl_notify(key, {"error": result})
            return
        if result is None:
            self._ctl_release = None
            self._ctl_notify(key, {"result": f"已经是最新版本（{appupdate.current_version()}）"})
            return
        self._ctl_release = result
        self._update_status(f"发现新版本 {result.tag}" + ("（预览版）" if result.preview else ""))
        info = {"current": appupdate.current_version(), "tag": result.tag, "preview": result.preview, "notes": result.notes or ""}
        head = f"发现{'预览版' if result.preview else '新版本'} {result.tag}（现在是 {info['current']}）\n\n{info['notes'] or '（没有写更新说明）'}"
        if not install:
            self._ctl_notify(key, {"result": head + "\n\n要更新：update install（加 --restart 下载好后自动重启）", "release": info})
            return
        if self.jobs or self.timer_queue or self.timed_names:
            self._ctl_notify(key, {"error": "有任务正在执行，等它结束后再更新"})
            return
        self._ctl_send(self._ctl_waits.get(key), {"note": head})
        self._ctl_update_restart = restart
        self._ctl_update_step = 0
        self._download_update(result)  # 和设置里点“立即更新”同一条路：进度、取消、装好都走那边；结果在 _ctl_update_ready 回给客户端

    def _ctl_update_progress(self, done: int, total: int) -> None:
        """settings._on_update_progress 调：每下载 10% 回一行进度。"""
        if ("update",) not in getattr(self, "_ctl_waits", {}) or not total:
            return
        step = int(done * 10 / total)
        if step > getattr(self, "_ctl_update_step", 0):
            self._ctl_update_step = step
            self._ctl_send(self._ctl_waits[("update",)], {"note": f"已下载 {done / 1048576:.1f} / {total / 1048576:.1f} MB"})

    def _ctl_update_ready(self, release: Any, error: str | None) -> bool:
        """settings._on_update_ready 调：命令行在等就回结果，返回 True = 由这里处理（不弹框）。"""
        from .. import appupdate
        key = ("update",)
        if key not in getattr(self, "_ctl_waits", {}):
            return False
        if error is not None:
            self._ctl_notify(key, {"error": error})
            return True
        if self.jobs or self.timer_queue or self.timed_names or not getattr(self, "_ctl_update_restart", False):
            self._ctl_notify(key, {"result": f"{release.tag} 已下载好，下次打开程序就是新版本"
                                             + ("（有任务正在执行，没有重启）" if self.jobs or self.timer_queue or self.timed_names else "（用 open 后关掉重开，或下次再开）")})
            return True
        self._ctl_notify(key, {"result": f"{release.tag} 已下载好，正在重启程序"})
        appupdate.restart_after_exit()
        QApplication.instance().setQuitOnLastWindowClosed(True)
        self.close()
        QApplication.instance().quit()
        return True

    # ---- 狗卡多号轮转（活动页“抽取狗卡”的选择框）
    def _ctl_dogpool(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any] | None:
        from ..dog_pool_dialog import NOTE, progress
        from ..tasks.events import dog_pool
        action = args.get("action") or "show"
        if action == "set":
            rows = args.get("members") or []
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise CtlError("参加的号要写成 账号:存档[:hub] …")
            members = [{"user": self._ctl_acc(row).get("username", ""), "slot": self._ctl_slot(row), "hub": row.get("hub") is True} for row in rows]
            error = dog_pool.set_members(self.store.dog_pool(), members, {a.get("username"): self.store.label(a) for a in self.store.accounts})
            if error:  # 规则和选择框是同一份（dog_pool.set_members）
                raise CtlError(error + ("（只抽自己：dogpool clear）" if len(members) == 1 else ""))
            self.store.save()
            self.refresh_summaries()
        elif action == "clear":
            self.store.dog_pool()["members"] = []
            self.store.save()
            self.refresh_summaries()
        elif action in ("cards", "export"):
            return self._ctl_dog_hub(args, sock, action)
        elif action != "show":
            raise CtlError("dogpool 只有 show / set / clear / cards / export")
        record, broken = dog_pool.peek_record()
        status = record.get("status") if isinstance(record.get("status"), dict) else {}
        names = {a.get("username"): self.store.label(a) for a in self.store.accounts}
        members = dog_pool.members_of(self.store.data.get("dog_pool"))
        lines = [f"{'[集卡] ' if m['hub'] else ''}{names.get(m['user'], m['user'])} 存档 {m['slot']}：{progress(status.get(dog_pool.key_of(m['user'], m['slot'])))}"
                 for m in members] or ["没有号参加：各号只抽自己"]
        if len(members) > 1 and not any(m["hub"] for m in members):
            lines.append("没选集卡号：多余的卡留在各号手里")
        codes, failed, unknown = (record.get(k) or [] for k in ("codes", "failed", "unknown"))
        lines += [broken] if broken else []
        lines += [f"有 {len(codes)} 个兑换码还没兑换完，下一轮先处理"] if codes else []
        lines += [f"{len(failed)} 个兑换码兑换失败（记在 dog_pool.json）"] if failed else []
        lines += [f"{len(unknown)} 次赠送 / 兑换结果不明，请到游戏里核对"] if unknown else []
        return {"result": "\n".join(lines), "note": "规则：" + NOTE.replace("\n", "")} if action == "show" else {"result": "已保存\n" + "\n".join(lines)}

    def _ctl_dog_hub(self, args: dict[str, Any], sock: QTcpSocket, action: str) -> None:
        """集卡号：cards = 登录读各种卡几张、能导出几张；export = 按 {种类或卡名: 张数} 生成兑换码（卡会从集卡号扣掉，要 --yes）。"""
        from ..tasks.events import dog_pool
        from .running import read_error
        hub = next((m for m in dog_pool.members_of(self.store.data.get("dog_pool")) if m["hub"]), None)
        if hub is None:
            raise CtlError("还没选集卡号（dogpool set 账号:存档:hub …）")
        acc = next((a for a in self.store.accounts if a.get("username") == hub["user"]), None)
        if acc is None:
            raise CtlError("账号列表里没有这个集卡号")
        want = args.get("want") or {}
        if action == "export" and (not isinstance(want, dict) or not want or args.get("yes") is not True):
            raise CtlError("导出要写 种类或卡名=张数，确认后加 --yes（码给出去卡就从集卡号扣掉了）")
        user, slot = hub["user"], hub["slot"]
        account = self._ctl_reader(acc, slot)
        name = self.store.slot_name(self.store.label(acc), slot)
        key = ("dogpool", user)
        self._ctl_wait(key, sock)

        def show(rows: list) -> str:
            return "\n".join(f"{r['name']}（{r['kind']}）{r['cards']} 张" + ("" if r["active"] else "，没激活不能导出") for r in rows)

        def work() -> None:
            spec = dog_pool.export_spec()
            try:
                with core.login_lock(user), core.Session(account.config, on_cookie=account.on_cookie) as session:
                    session.bind(spec)
                    m = dog_pool.export_member(session, user, slot, name)
                    if action == "cards":
                        obj = {"result": f"{name} 的狗卡：\n" + show(dog_pool.export_rows(m))}
                    else:
                        by_name = {m.names[k]: k for k in m.ids}
                        plan = {by_name.get(k, k): v for k, v in want.items()}
                        bad = [k for k in plan if k not in m.ids or not isinstance(plan[k], int) or plan[k] <= 0]
                        if bad:
                            obj = {"error": "认不出的种类或张数不对：" + "、".join(map(str, bad))}
                        else:
                            codes, error = dog_pool.export_codes(m, plan, now=lambda: session.now)
                            text = "\n".join(f"{card}\t{code}" for card, code in codes) or "一个码都没拿到"
                            obj = {"result": f"兑换码（{len(codes)} 个，也记在账本里）：\n{text}" + (f"\n停下了：{error}" if error else ""),
                                   "codes": [list(c) for c in codes]}
            except Exception as exc:
                obj = {"error": f"登录失败：{read_error(exc)}"}
            self.events.put(("ctl_done", (key, obj)))

        self._spawn(work, {user})
        return None

    # ---- 账号级任务选存档（行上“选存档”）
    def _ctl_saves(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        """账号级任务在哪个存档执行：record（1-8）；通天河护送多一个 claim_record（领奖存档）；联盟贡献可以 multi=true + week=[周一…周日 7 个存档]。
        不写键 = 只看现在的。和“选存档”框同一份设置（cfg 的 record / claim_record / multi / week），先查完全部键再改。"""
        from ..store import WEEKLY_WIDE
        acc, spec = self._ctl_acc(args), self._ctl_spec(args)
        if spec.id not in self.wide:
            raise CtlError(f"{spec.title} 不是账号级任务：按存档执行，不用选存档")
        sets = args.get("set") or {}
        if not isinstance(sets, dict):
            raise CtlError("要写 键=值")
        allowed = {"record"} | ({"claim_record"} if spec.id == "tongtian_escort" else set()) | ({"multi", "week"} if spec.id in WEEKLY_WIDE else set())

        def slot_ok(v: Any) -> bool:
            return isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 8
        for k, v in sets.items():
            if k not in allowed:
                raise CtlError(f"{spec.title} 能写的：" + "、".join(sorted(allowed)))
            if k in ("record", "claim_record") and not slot_ok(v):
                raise CtlError(f"{k} 是存档 1-8")
            if k == "multi" and not isinstance(v, bool):
                raise CtlError("multi 要是 true / false")
            if k == "week" and not (isinstance(v, list) and len(v) == 7 and all(slot_ok(x) for x in v)):
                raise CtlError("week 要写 7 个存档（周一…周日），如 [1,1,2,2,3,3,1]")
        old = self._ctl_wide_view(acc, spec.id)
        if sets.get("multi") is True and "week" not in sets and not (isinstance(old.get("week"), list) and len(old["week"]) == 7):
            raise CtlError("打开多存档要同时写 week=[周一…周日 7 个存档]")
        if sets:
            self._wide_cfg(acc, spec.id).update(sets)
            self._ctl_changed(acc)
        cfg = self._ctl_wide_view(acc, spec.id)
        lines = [f"{spec.title}（{self.store.label(acc)}，账号级）"]
        if cfg.get("multi") and isinstance(cfg.get("week"), list) and len(cfg["week"]) == 7:
            lines.append("多存档：" + "、".join(f"周{d} {s}" for d, s in zip("一二三四五六日", cfg["week"])) + f"（今天 {self.store.wide_record(cfg)}）")
        else:
            lines.append(f"执行存档：{int(cfg.get('record') or 1)}")
        if spec.id == "tongtian_escort":
            lines.append(f"领奖存档：{int(cfg.get('claim_record') or cfg.get('record') or 1)}")
        return {"result": "\n".join(lines)}

    # ---- 指定对手的“预览”（竞技场 / 斗宠大会 / 藏宝洞的“选择”框）
    def _ctl_preview(self, args: dict[str, Any], sock: QTcpSocket) -> None:
        """用这个存档登录，只读查填的这个人：角色、战力、有没有报名 / 洞府星级（target_preview）。角色编号不写 = 查对方现在用的角色。不改设置。"""
        from ..tasks import target_preview
        from .running import read_error
        acc, slot, spec = self._ctl_acc(args), self._ctl_slot(args), self._ctl_spec(args)
        if spec.id not in ("arena", "pet_arena", "treasure_cave"):
            raise CtlError("预览只有竞技场、斗宠大会、藏宝洞（选了“指定”的那三个）")
        uid, role = args.get("uid"), args.get("role")
        if not isinstance(uid, int) or isinstance(uid, bool) or uid <= 0:
            raise CtlError("UID 要是正整数")
        if role is not None and (not isinstance(role, int) or isinstance(role, bool) or role < 0):
            raise CtlError("角色编号要是 0 或正整数")
        account = self._ctl_reader(acc, slot)
        key = ("preview", acc.get("username", ""))
        self._ctl_wait(key, sock)

        def work() -> None:
            try:
                with core.login_lock(account.config.username), core.Session(account.config, on_cookie=account.on_cookie) as session:
                    session.bind(target_preview.SPEC)
                    text, found = target_preview.preview(session.request, spec.id, uid, role)
                obj: dict[str, Any] = {"result": text, "role": found}
                if role is None and found is not None:
                    obj["note"] = f"要打这个人：set 账号 存档 {spec.id} mode=target target_uid={uid} target_role={found}"
            except Exception as exc:
                obj = {"error": f"预览失败：{read_error(exc)}"}
            self.events.put(("ctl_done", (key, obj)))

        self._spawn(work, {acc.get("username", "")})
        return None

    # ---- 世界Boss“估伤”
    def _ctl_guess(self, args: dict[str, Any], sock: QTcpSocket) -> None:
        """世界Boss 选择框里的“估伤”：登录世界Boss 的执行存档，只读战力和装备，估低档 / 高档每分钟打掉每个祖巫百分之几。顺手记下角色等级。"""
        from ..tasks import boss_raid
        from .running import read_error
        acc, tid = self._ctl_acc(args), boss_raid.WORLD_ID
        slot = self.store.wide_record(self._ctl_wide_view(acc, tid))
        account = self._ctl_reader(acc, slot)
        key = ("guess", acc.get("username", ""))
        self._ctl_wait(key, sock)
        spec = self.specs[tid]

        def work() -> None:
            try:
                with core.login_lock(account.config.username), core.Session(account.config, on_cookie=account.on_cookie) as session:
                    session.bind(spec)
                    value: Any = boss_raid.estimate(session)
            except Exception as exc:
                value = read_error(exc)
            self.events.put(("ctl_guess", (key, acc, slot, value)))

        self._spawn(work, {acc.get("username", "")})
        self._ctl_send(sock, {"note": f"{self.store.slot_name(self.store.label(acc), slot)}：登录估算…"})
        return None

    def _on_ctl_guess(self, data: tuple) -> None:
        from ..tasks import boss_raid
        from .choices import percent
        key, acc, slot, value = data
        if isinstance(value, str):
            self._ctl_notify(key, {"error": f"估伤失败：{value}"})
            return
        power, gear, rows, level = value
        profile = self.store.save_cfg(acc, slot).setdefault("profile", {})
        if level is not None and profile.get(boss_raid.PROFILE_KEY) != level:  # 和界面一样顺手记下角色等级
            profile[boss_raid.PROFILE_KEY] = level
            self.store.save()
        ch = self.specs[boss_raid.WORLD_ID].choices
        names = dict(ch.items()) if ch is not None and ch.items else {}
        lines = [f"存档 {slot} 战力 {power:,.0f}，装备倍数 " + (f"{gear:.2f}" if gear else "读不到（按主线饰品、没有红莲算）"),
                 "低档 / 高档每分钟造成的伤害，占 Boss 血量的百分比："]
        lines += [f"  {names.get(boss, boss)}：低 {percent(low)}  高 {percent(high)}" for boss, low, high in rows]
        self._ctl_notify(key, {"result": "\n".join(lines)})

    # ---- UID 资料（run … uid_lookup 查到的资料：界面上是弹窗，这里按页看）
    def _ctl_keep_uid(self, popup: Any) -> None:
        from ..store import settings_path
        from ..uid.sheet import Sheet
        sheet = popup.get("sheet") if isinstance(popup, dict) else None
        if not isinstance(sheet, Sheet):
            return
        pages = [{"title": p.title, "groups": [{"title": g.title, "note": g.note, "items": [i.text() for i in g.items]} for g in p.groups]}
                 for p in sheet.pages]
        data = {"title": str(popup.get("title") or ""), "name": sheet.name, "head": list(sheet.head), "query": sheet.query, "pages": pages}
        try:
            settings_path().with_name("uid_last.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    def _ctl_uid(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        """上一次 UID 查询的资料：不写页 = 概要和页目录；写页（标题里的字）= 这一页；all = 全部。"""
        from ..store import settings_path
        try:
            data = json.loads(settings_path().with_name("uid_last.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise CtlError("还没有查询过：先 run 账号 存档 uid_lookup uid=对方UID（选项见 options.md）")
        head = "\n".join([data.get("title", ""), data.get("name", ""), *data.get("head", []), data.get("query", "")]).strip()
        page = str(args.get("page") or "")
        pages = data.get("pages") or []

        def body(p: dict) -> str:
            out = [f"════ {p['title']} ════"]
            for g in p["groups"]:
                out.append(f"【{g['title']}】" + (f"（{g['note']}）" if g.get("note") else ""))
                out += g["items"]
            return "\n".join(out)

        if not page:
            index = "、".join(f"{p['title']}（{sum(len(g['items']) for g in p['groups'])}）" for p in pages)
            return {"result": head + "\n\n页：" + index + "\n看某一页：uid 页名；全部：uid all"}
        if page == "all":
            return {"result": head + "\n\n" + "\n\n".join(body(p) for p in pages)}
        found = [p for p in pages if page in p["title"]]
        if not found:
            raise CtlError("没有这一页，有：" + "、".join(p["title"] for p in pages))
        return {"result": "\n\n".join(body(p) for p in found)}
