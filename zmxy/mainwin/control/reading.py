"""要登录读的：自动配置、时光之舟、识别结束活动、选择框能选什么、对手预览、估伤；以及上次查到的 UID 资料。"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any, Callable

from PySide6.QtCore import QTimer
from PySide6.QtNetwork import QTcpSocket

from ... import cli, core
from ...checks import SLOTS, whole
from ..rules import weekly_items, weekly_plan, weekly_reads
from ..running import read_error
from .base import ControlBase, CtlError, command


class ReadingCommands(ControlBase):
    # ---- 周常页“自动配置”
    @command("auto")
    def _ctl_auto(self, args: dict[str, Any], sock: QTcpSocket) -> None:
        """周常页“自动配置”（run=True：“自动配置并执行”）：登录只读出各周常现有的次数，存进这个存档；run 再执行。"""
        acc, slot = self._ctl_acc(args), self._ctl_slot(args)
        account = replace(self._ctl_reader(acc, slot), peers=self._peers_ready())  # 徒弟奖励次数要登录徒弟的账号读
        specs = weekly_reads(self.specs)
        reserve, key = self.reserve_var.get(), ("auto", acc.get("username", ""))
        run, wait = args.get("run") is True, args.get("wait", True) is not False
        self._ctl_wait(key, sock)

        self._ctl_background("ctl_auto", key, acc.get("username", ""), lambda: core.read_auto(account, specs, reserve), acc, slot, run, wait)
        self._ctl_send(sock, {"note": f"{self.store.slot_name(self.store.label(acc), slot)}：登录读各周常现有的次数…"})
        return None

    def _on_ctl_auto(self, data: tuple) -> None:
        key, acc, slot, run, wait, value = data
        if not isinstance(value, dict):
            self._ctl_notify(key, {"error": f"自动配置失败：{value}"})
            return
        here = self.current is not None and self._acc() is acc and self.slot == slot
        skipped = self._store_auto(acc, slot, value, here)
        counts = [f"{self._title(t)} {n}" for t, n in value.items() if whole(n)]
        note = "读到的次数：" + ("、".join(counts) or "无") + (f"；没读到未改：{'、'.join(skipped)}" if skipped else "")
        if not run:
            self._ctl_notify(key, {"result": note})
            return
        self._ctl_send(self._ctl_waits.get(key), {"note": note})
        self._ctl_weekly_go(key, acc, slot, value, wait)

    def _ctl_weekly_go(self, key: tuple, acc: dict[str, Any], slot: int, value: dict, wait: bool, tries: int = 0) -> None:
        """“自动配置并执行”的执行那一半：和周常页一样，做开着开关、次数大于 0 的周常，两个商店，没领的上届奖励；该选的没选的不做。"""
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
        self._launch(accounts, "命令行：周常", stay=True)
        started = "开始：" + "、".join(self._title(t) for t in sorted({t for a in accounts for t in a.tasks}, key=core.display_rank))
        sock = self._ctl_waits.pop(key, None)
        said = self._ctl_follow({"wait": wait}, sock, started, accounts)
        if said is not None:
            self._ctl_end(sock, said)

    # ---- 时光之舟、识别结束活动
    @command("boat")
    def _ctl_boat(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any] | None:
        """时光之舟：read=True 先登录读一次（和“读取”按钮一样），再给看板。兑换用 run 账号 存档 time_boat levels=[目标] times=次数。"""
        from ...tasks import time_boat
        acc, slot = self._ctl_acc(args), self._ctl_slot(args)
        if args.get("read") is False:
            return {"result": time_boat.board_text(self.store.save_view(acc, slot))}
        account = self._ctl_reader(acc, slot)
        key = ("boat", acc.get("username", ""), slot)
        self._ctl_wait(key, sock)

        self._ctl_background("ctl_boat", key, acc.get("username", ""), lambda: time_boat.profile(core.read_info(account)), acc, slot)
        return None

    def _on_ctl_boat(self, data: tuple) -> None:
        """命令行 boat 的读取结果（事件带着等待项的键）：和“读取”按钮一样存好（boat._on_boat），再由 _ctl_boat_read 回给客户端。"""
        self._on_boat(data[1:])

    def _ctl_boat_read(self, acc: dict[str, Any], slot: int, value: Any) -> None:
        """时光之舟读取的结果回来了（boat._on_boat 调）：等着的客户端回看板。"""
        from ...tasks import time_boat
        key = ("boat", acc.get("username", ""), slot)
        if isinstance(value, dict):
            self._ctl_notify(key, {"result": time_boat.board_text(self.store.save_view(acc, slot))})
        else:
            self._ctl_notify(key, {"error": f"读取失败：{value}"})

    @command("recognize")
    def _ctl_recognize(self, args: dict[str, Any], sock: QTcpSocket) -> None:
        """活动页“识别结束活动”：登录读服务器时间，档期已过的限时任务关掉开关。从这个账号这个存档开始试。"""
        acc, slot = self._ctl_acc(args), self._ctl_slot(args)
        first = self._ctl_reader(acc, slot)
        tries = [(acc, slot)] + [(acc, n) for n in SLOTS if n != slot]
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
            self._ctl_notify(("recognize",), {"result": "已结束的活动：" + ("、".join(ended) or "无") + "（开着的已关掉；进行中的：开了“自动打开活动”的存档已打开，其余不动，按存档用 slot 账号 存档 reopen=true）"})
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

    @command("choices")
    def _ctl_choices(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any] | None:
        """选择框里能选的项（值 + 名字）、开关、附加行、现在选的。read=True：先登录读一次角色信息（选择框里的“读取”），再列。"""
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

        self._ctl_background("ctl_choices", key, acc.get("username", ""), lambda: loader(core.read_info(account)), acc, slot, spec)
        return None

    def _ctl_loader(self, spec: core.TaskSpec) -> Callable | None:
        if spec.id == "refine":  # 自动洗练有自己的选择框：读法宝和翅膀
            from ...tasks import refine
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
        out: dict[str, Any] = {"id": spec.id, "title": spec.label, "options": opts, "keys": cli.option_keys(spec)}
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
        toggles, items = ch.toggle_states(opts), ch.grid(opts)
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

    # ---- 指定对手的“预览”（竞技场 / 斗宠大会 / 藏宝洞的“选择”框）
    @command("preview")
    def _ctl_preview(self, args: dict[str, Any], sock: QTcpSocket) -> None:
        """用这个存档登录，只读查填的这个人：角色、战力、有没有报名 / 洞府星级（target_preview）。角色编号不写 = 查对方现在用的角色。不改设置。"""
        from ...tasks import target_preview
        acc, slot, spec = self._ctl_acc(args), self._ctl_slot(args), self._ctl_spec(args)
        if spec.id not in ("arena", "pet_arena", "treasure_cave"):
            raise CtlError("预览只有竞技场、斗宠大会、藏宝洞（选了“指定”的那三个）")
        uid, role = args.get("uid"), args.get("role")
        if not whole(uid, 1):
            raise CtlError("UID 要是正整数")
        if role is not None and not whole(role, 0):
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
    @command("guess")
    def _ctl_guess(self, args: dict[str, Any], sock: QTcpSocket) -> None:
        """世界Boss 选择框里的“估伤”：登录世界Boss 的执行存档，只读战力和装备，估低档 / 高档每分钟打掉每个祖巫百分之几。顺手记下角色等级。"""
        from ...tasks import boss_raid
        acc, tid = self._ctl_acc(args), boss_raid.WORLD_ID
        slot = self.store.wide_record(self._ctl_wide_view(acc, tid))
        account = self._ctl_reader(acc, slot)
        key = ("guess", acc.get("username", ""))
        self._ctl_wait(key, sock)
        spec = self.specs[tid]

        def estimate() -> Any:
            with core.login_lock(account.config.username), core.Session(account.config, on_cookie=account.on_cookie) as session:
                session.bind(spec)
                return boss_raid.estimate(session)

        self._ctl_background("ctl_guess", key, acc.get("username", ""), estimate, acc, slot)
        self._ctl_send(sock, {"note": f"{self.store.slot_name(self.store.label(acc), slot)}：登录估算…"})
        return None

    def _on_ctl_guess(self, data: tuple) -> None:
        from ...tasks import boss_raid
        from ..choices import percent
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
        from ...store import settings_path
        from ...uid.sheet import Sheet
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

    @command("uid")
    def _ctl_uid(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any]:
        """上一次 UID 查询的资料：不写页 = 概要和页目录；写页（标题里的字）= 这一页；all = 全部。"""
        from ...store import settings_path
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
