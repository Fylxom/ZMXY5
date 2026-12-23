"""查看和修改：状态、任务开关和选项、日志、定时、全局开关、存档设置、账号。"""

from __future__ import annotations

import json
import os
from typing import Any, Callable

from PySide6.QtNetwork import QTcpSocket

from ... import cli, core, globalcfg, logtext, timeplan, timerlog, timersay
from ...checks import is_slot, whole
from ..rules import apply_sets, has_weekly_switch
from .base import ControlBase, CtlError, command


class SettingsCommands(ControlBase):
    # ---- 查看
    @command("status")
    def _ctl_status(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        jobs = []
        for job in self.jobs:
            jobs.append({"accounts": self._owner(job.users), "kind": "只读" if job.stop is None else ("定时" if job.timed else "执行"),
                         "fighting": [self._title(t) for t in sorted(core.engaged(job.stop))] if job.stop is not None else []})
        queue = [{"account": self.store.label(a), "slot": s, "task": self._title(t)} for a, s, t in self.timer_queue]
        cur = {"account": self.store.label(self._acc()), "slot": self.slot} if self.current is not None else None
        return {"pid": os.getpid(), "background": self.background, "jobs": jobs, "timer_queue": queue,
                "resume": self.store.has_resume() or self._has_held(), "selected": cur}

    @command("accounts")
    def _ctl_accounts(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        rows = []
        for a in self.store.accounts:
            saves = sorted(int(k) for k in (a.get("saves") or {}) if str(k).isdigit())
            rows.append({"name": self.store.label(a), "saves": saves, "busy": self._busy(a.get("username", ""))})
        return {"accounts": rows}

    @command("tasks")
    def _ctl_tasks(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        acc, slot = self._ctl_acc(args), self._ctl_slot(args)
        return {"account": self.store.label(acc), "slot": slot, "tasks": [self._ctl_task_row(acc, slot, s) for s in self.specs.values()]}

    @command("get")
    def _ctl_get(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        acc, slot, spec = self._ctl_acc(args), self._ctl_slot(args), self._ctl_spec(args)
        return {**self._ctl_task_row(acc, slot, spec), "keys": cli.option_keys(spec)}

    @command("log")
    def _ctl_log(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        """最近 n 行；account 认账号（备注名或 4399 账号，和别的命令一样），task 按标题包含筛，bad = 只要有问题的；
        full = 每行再带上这一次执行的过程 [[时间, 文字]]；history = 读落盘的最近几天记录（关过程序也在，没有过程）。"""
        n, what = args.get("n", 30), str(args.get("task") or "")
        if not whole(n, 1):
            raise CtlError("条数要是正整数")
        who = self.store.label(self._ctl_acc(args)) if args.get("account") else ""

        def wanted(r: tuple) -> bool:  # “账号1”不能匹配到“账号10 · 存档 1”
            return ((not who or r[1] == who or r[1].startswith(who + " · ") or who in self.table.owners(r[1]))
                    and (not what or what in r[2]) and (not args.get("bad") or r[3] in logtext.PROBLEMS))
        if args.get("history"):
            return self._ctl_saved(self.log_page_path(), wanted, args, "还没有日志记录")
        picked = [i for i, r in enumerate(self.table.rows) if wanted(r)][-n:]
        out: dict[str, Any] = {"rows": [list(self.table.rows[i]) for i in picked]}
        if args.get("full"):
            out["trails"] = [self.table.steps(i) for i in picked]
        return out

    def _ctl_saved(self, file: Any, wanted: Callable[[tuple], bool], args: dict[str, Any], empty: str) -> dict[str, Any]:
        """落盘的记录：时间前面带上几月几日。"""
        rows = [[f"{day[5:]} {r[0]}".strip(), *r[1:]] for day, r in timerlog.rows(file) if wanted(r)][-args.get("n", 30):]
        return {"rows": rows, **({"trails": [[]] * len(rows)} if args.get("full") else {})} if rows else {"result": empty}

    @command("watch")
    def _ctl_watch_cmd(self, args: dict[str, Any], sock: QTcpSocket) -> None:
        self._ctl_watch.append(sock)
        self._ctl_send(sock, {"result": "开始推送日志，断开连接即停"})
        return None

    def _ctl_push(self, row: tuple) -> None:
        """日志新增一行：推给 watch 的客户端。"""
        for sock in list(self._ctl_watch):
            self._ctl_send(sock, {"row": list(row)})

    # ---- 任务的开关和选项
    @command("set")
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

    @command("switch")
    def _ctl_switch(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        acc, slot, spec, on = self._ctl_acc(args), self._ctl_slot(args), self._ctl_spec(args), args.get("on")
        if not isinstance(on, bool):
            raise CtlError("on 要是 true / false")
        if spec.id in self.wide:
            self._wide_cfg(acc, spec.id)["on"] = on
        else:
            sv, key = self.store.save_cfg(acc, slot), "weekly" if has_weekly_switch(spec) else "tasks"
            tasks = [t for t in sv.get(key, []) if t != spec.id]
            sv[key] = tasks + [spec.id] if on else tasks
        self._ctl_changed(acc)
        return {"result": f"{spec.title} 开关{'打开' if on else '关上'}了", **self._ctl_task_row(acc, slot, spec)}

    @command("saves")
    def _ctl_saves(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        """账号级任务在哪个存档执行：record（1-8）；通天河护送多一个 claim_record（领奖存档）；联盟贡献可以 multi=true + week=[周一…周日 7 个存档]。
        不写键 = 只看现在的。和“选存档”框同一份设置（cfg 的 record / claim_record / multi / week），先查完全部键再改。"""
        from ...store import WEEKLY_WIDE
        acc, spec = self._ctl_acc(args), self._ctl_spec(args)
        if spec.id not in self.wide:
            raise CtlError(f"{spec.title} 不是账号级任务：按存档执行，不用选存档")
        sets = args.get("set") or {}
        if not isinstance(sets, dict):
            raise CtlError("要写 键=值")
        allowed = {"record"} | ({"claim_record"} if spec.id == "tongtian_escort" else set()) | ({"multi", "week"} if spec.id in WEEKLY_WIDE else set())
        for k, v in sets.items():
            if k not in allowed:
                raise CtlError(f"{spec.title} 能写的：" + "、".join(sorted(allowed)))
            if k in ("record", "claim_record") and not is_slot(v):
                raise CtlError(f"{k} 是存档 1-8")
            if k == "multi" and not isinstance(v, bool):
                raise CtlError("multi 要是 true / false")
            if k == "week" and not (isinstance(v, list) and len(v) == 7 and all(is_slot(x) for x in v)):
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

    # ---- 定时
    @command("timer")
    def _ctl_timer(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        action = args.get("action", "list")
        if action == "list":
            return {"timers": [self._ctl_timer_row(item, settings=False) for item in globalcfg.ITEMS]}
        if action == "log":
            n = args.get("n", 30)
            if not whole(n, 1):
                raise CtlError("条数要是正整数")
            return self._ctl_saved(timerlog.path(), lambda r: not args.get("bad") or r[3] in logtext.PROBLEMS, args, "还没有定时执行的记录")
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
            raise CtlError(f"{globalcfg.TITLES[item]}还没选存档")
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
        """选 / 取消一个存档（定时页展开后点存档号）。账号级的选上 = 开着 + 执行存档改成这个存档。"""
        acc, slot, on = self._ctl_acc(args), self._ctl_slot(args), args.get("on")
        if not isinstance(on, bool):
            raise CtlError("要写 on 或 off")
        self._set_cell(item, acc, slot, on)
        self._ctl_timer_saved()
        self.refresh_summaries()
        return {"result": f"{globalcfg.TITLES[item]}：{self.store.label(acc)} 存档 {slot} {'选上' if on else '取消'}了", "timer": self._ctl_timer_row(item)}

    def _ctl_timer_row(self, item: str, settings: bool = True) -> dict[str, Any]:
        cfg = globalcfg.section(self.store, item)
        shown = {"settings": {k: cfg[k] for k in ("at", "weekdays", "growth", "session", "delay") if k in cfg}} if settings else {}
        return {"id": item, "title": globalcfg.TITLES.get(item, item), "on": cfg.get("on") is True, "when": timersay.when(self.store, item)[0], **shown,
                "targets": [{"account": self.store.label(a), "slots": s} for a, s in globalcfg.targets(self.store, item)]}

    def _ctl_timer_saved(self) -> None:
        self._global_changed()
        if getattr(self, "global_view", False):
            self._apply_global_view()

    # ---- 全局开关、存档设置
    PREFS = {"reserve": "按养成周留次数（周常页）", "remind": "时光之舟次数提醒", "jump": "执行后跳到日志",
             "update_auto": "启动时自动检查更新", "update_preview": "接收预览版", "table_restart": "游戏更新后自动重启"}
    UPDATE_PREFS = {"update_auto": ("auto", True), "update_preview": ("preview", False),
                    "table_restart": ("table_restart", True)}  # 存在设置的 update 里：键、没存过时的值

    @command("pref")
    def _ctl_pref(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        sets = args.get("set") or {}
        if not isinstance(sets, dict):
            raise CtlError("要写 键=值")
        switches = {"reserve": self.reserve_var, "remind": self.remind_var}
        if any(k not in self.PREFS or not isinstance(v, bool) for k, v in sets.items()):  # 先查完再改：错一个就一个都不改
            raise CtlError("能改的：" + "、".join(f"{k}（{t}）" for k, t in self.PREFS.items()) + "，值是 true / false")
        for k, v in sets.items():
            if k in switches:
                switches[k].set(v)
            elif k == "jump":
                self._ui()["jump"] = v
            else:
                self._update_cfg()[self.UPDATE_PREFS[k][0]] = v
        if sets:
            self._save_ui()
            self.refresh_reserve()
            self.refresh_boat()
        now = {**{k: switches[k].get() for k in switches}, "jump": self._ui().get("jump", True) is not False}
        for k, (key, default) in self.UPDATE_PREFS.items():
            now[k] = self._update_cfg().get(key, default) is True
        return {"result": "\n".join(f"{k} = {'开' if now[k] else '关'}  {t}" for k, t in self.PREFS.items())}

    @command("slotcfg")
    def _ctl_slotcfg(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        """按存档的：不拾取（no_pickup=[种类…]）、同物归库（tidy=true/false，tidy_every=每几个任务归一次，0 = 做完后一次）、
        活动页“自动打开活动”（reopen=true/false）。"""
        from ... import pickup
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
                if not whole(v, 0):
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
                self._auto_open(only=(acc, slot))
            self._ctl_changed(acc)
        sv = self.store.save_view(acc, slot)
        picked = [kinds[x] for x in sv.get("no_pickup", ()) if x in kinds]
        t = sv.get("tidy") if isinstance(sv.get("tidy"), dict) else {}
        return {"result": f"{self.store.label(acc)} · 存档 {slot}\n不拾取：{'、'.join(picked) or '无'}\n"
                          f"同物归库：{'开' if t.get('on') else '关'}（每 {t.get('every', 0)} 个任务一次，0 = 全部做完后）\n"
                          f"自动打开活动（活动页）：{'开' if sv.get(self.store.REOPEN_ON) is True else '关'}"}

    # ---- 账号
    @command("account")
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
