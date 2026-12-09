"""任务行上的选择：次数、模式、选存档、选择框，以及行上的摘要文字；世界Boss 选择框里的估伤。"""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import QWidget

from .. import core
from ..dog_pool_dialog import CodesDialog, DogExportDialog, DogPoolDialog, summary as dog_summary
from ..dialogs import ChoiceDialog, FestivalDialog, RefineDialog, SaveDialog, TargetDialog
from ..store import WEEKLY_WIDE
from ..tasks import arena, boss_raid, pet_catch, refine, special, target_preview, treasure_cave, union_boss
from ..tasks.events import dog_pool
from ..widgets import ACCENT, TEXT, WARN, notice, set_fg
from .running import read_error


FESTIVAL_PARTS = (("do_online", "在线任务"), ("do_compose", "炼丹炉"), ("do_items", "使用关卡道具"))


def festival_summary(opt: dict[str, Any]) -> str:
    selected = [name for key, name in FESTIVAL_PARTS if opt.get(key, True)]
    return selected[0] if len(selected) == 1 else f"{len(selected)} 项任务" if selected else "未选择"


def picks_summary(ch: core.Choices, opt: dict[str, Any], sv: dict) -> str:
    """只有附加选择行的任务（如幻兽喂养）：每行下拉选了谁就显示谁（去掉等级和阶数，它们会随喂养变）。"""
    parts = []
    for pk in ch.picks:
        value = opt.get(pk.key)
        if value in (None, "", ()):
            continue
        if pk.text or pk.number:
            shown = str(value)
        else:
            names = dict(pk.items(sv)) if pk.single else {}
            if value not in names:
                continue
            shown = names[value].partition("\t")[0]
        parts.append((f"{pk.label} " if len(ch.picks) > 1 else "") + shown)
    return " · ".join(parts) if parts else "未选择"


def items_summary(ch: core.Choices, opt: dict[str, Any], names: dict) -> str:
    """选了哪些项，再加次数和补货。"""
    picked = [v for v in opt.get(ch.option, ()) if v in names]
    if not picked:
        return "未选择"
    text = "、".join(names[v] for v in picked) if len(picked) <= 2 else f"{len(picked)} {ch.noun}"
    if ch.times:
        times = opt.get("times", ch.times_default)
        text += f" ×{times}" if times else " · 次数 0"
    sellers = opt.get("sellers")
    if sellers:
        text += f" · 补货({len(sellers)})"
    return text


def percent(v: float) -> str:
    return f"{v:.2f}%" if v < 10 else f"{v:.1f}%" if v < 100 else f"{v:.0f}%"


class ChoicesMixin:
    def _opts_cfg(self, tid: str) -> dict[str, Any]:
        """该任务的选项存哪：账号级任务（通天河）按登录账号存、各存档通用（读取到的角色信息仍取它执行的存档）；其余存当前查看的存档。"""
        acc = self._acc()
        if tid not in self.wide:
            return self.store.save_cfg(acc, self.slot)
        wcfg = self._wide_cfg(acc, tid)
        return {"options": wcfg.setdefault("options", {}), "profile": self.store.save_cfg(acc, self.store.wide_record(wcfg)).setdefault("profile", {})}  # 开着“多存档”：今天执行的那个

    def refresh_summaries(self) -> None:
        acc = self._acc() or {}
        sv = self.store.save_view(acc, self.slot) if acc else {}
        for tid, lbl in self.wide_labels.items():
            lbl.setText(self._wide_summary(tid, acc))
        self.refresh_boat()
        self.refresh_reward()  # 上届奖励的领取状态也是每个存档各自的
        self._refresh_refine(acc, sv)
        if hasattr(self, "dog_lbl"):
            self.dog_lbl.setText(dog_summary(self.store))
        for tid, lbl in self.summaries.items():
            lbl.setText(self._summary(tid, acc, sv))
        self.refresh_targets()

    def _wide_summary(self, tid: str, acc: dict[str, Any]) -> str:
        if not acc:
            return ""
        wc = self._wide_cfg(acc, tid)
        if tid == "tongtian_escort":
            return f"发{wc['record']}·领{wc.get('claim_record') or wc['record']}"
        return f"多存档 · 今天 {self.store.wide_record(wc)}" if wc.get("multi") else f"存档 {wc['record']}"

    def _refresh_refine(self, acc: dict[str, Any], sv: dict) -> None:
        idle = (sv.get("profile") or {}).get(refine.IDLE) if acc else ""  # 上次执行：法宝已达标，或其他块达标 / 全锁且还有免费次数
        self.refine_lbl.setText((refine.summary(sv.get("options", {}).get(refine.ID, {})) + (f"　{idle}达标或全锁，可换目标" if idle else "")) if acc else "")
        self.idle_red = {refine.ID} if idle else set()
        set_fg(self.task_labels[refine.ID], WARN if idle else ACCENT if self.picked_task == refine.ID else TEXT)

    def _summary(self, tid: str, acc: dict[str, Any], sv: dict) -> str:
        ch = self.specs[tid].choices
        opt = self._task_opts(acc, sv, tid)
        if tid == "festival":
            return festival_summary(opt)
        if tid == union_boss.ID:
            return union_boss.summary(opt)
        if ch.items is None:
            return picks_summary(ch, opt, sv)
        names = self._names.get(tid)
        if names is None:
            try:
                names = self._names[tid] = dict(ch.items())
            except Exception as exc:  # 选项来自数据表（会自动更新）：一张表对不上只影响这一行，别让整个界面起不来
                return f"选项读取失败：{type(exc).__name__}"
        if tid == "nine_tower" and opt.get(special.MERGE) is True:  # 合并精英和普通：格子是“1层”，解锁了精英就打精英
            text = items_summary(ch, opt, dict(special.merged_catalog())) + " · 合并精英"
        else:
            text = items_summary(ch, opt, names)
        if ch.mode_inside:  # 档位在选择框里选：行上只显示
            modes = dict(self.specs[tid].modes)
            mode = f"{modes.get(opt.get('mode'), modes[self.specs[tid].default_mode])}档"
            text = f"{mode} · {text}" if tid == boss_raid.WORLD_ID else f"{text} · {mode}"
        if tid == boss_raid.WORLD_ID and acc:
            text = f"存档 {self.store.wide_record(self._wide_cfg(acc, tid))} · {text}"
        return text

    def choose(self, spec: core.TaskSpec) -> None:
        if not self._require_account():
            return
        acc = self._acc()
        wide = spec.id in self.wide
        slot = self.store.wide_record(self._wide_cfg(acc, spec.id)) if wide else self.slot  # 开着“多存档”：今天执行的那个
        dialog = FestivalDialog if spec.id == "festival" else ChoiceDialog
        dlg = dialog(self, spec, acc, slot, self._opts_cfg(spec.id) if wide else None)
        dlg.run()
        if dlg.saved:
            self.store.save()
            self.refresh_summaries()
            if spec.id == pet_catch.ID:  # 换了宠物：筛选换成那种宠物自己的那一份
                self._load_pet_filter(self.store.save_view(acc, self.slot))

    def open_refine(self) -> None:
        if not self._require_account():
            return
        acc = self._acc()
        dlg = RefineDialog(self, acc, self.slot, self.store.save_cfg(acc, self.slot))
        dlg.run()
        self.store.save()  # 取消也存：读取到的翅膀清单记在存档 profile 里
        if dlg.saved:
            self.refresh_summaries()

    def open_dog_pool(self) -> None:
        dlg = DogPoolDialog(self, self.store, export=self.open_dog_export)
        dlg.run()
        if dlg.saved:
            self.store.save()
            self.refresh_summaries()

    def open_dog_export(self, parent: QWidget, user: str, slot: int) -> None:
        """轮转选择框里的“导出集卡号的狗卡”：读集卡号各种卡的张数，选好后生成兑换码写进文件。读和导出各登录一次，占着这个账号直到做完。"""
        acc = next((a for a in self.store.accounts if a.get("username") == user), None)
        if acc is None:
            notice(parent, "提示", "账号列表里没有这个集卡号")
            return
        if self._busy(user):
            notice(parent, "提示", "集卡号正在执行，等它结束再导出")
            return
        try:
            account = self.store.to_account(acc, self._cookie_saver(acc), slot)
        except Exception as exc:
            notice(parent, "提示", f"账号配置错误：{exc}")
            return
        name = self.store.slot_name(self.store.label(acc), slot)

        def login(dlg: DogExportDialog, job: Any) -> None:
            spec = dog_pool.export_spec()
            try:
                with core.login_lock(user), core.Session(account.config, on_cookie=account.on_cookie) as session:
                    session.bind(spec)
                    m = dog_pool.export_member(session, user, slot, name)
                    job(dlg, m, session)
            except Exception as exc:
                self.events.put(("dog_export", (dlg, "error", read_error(exc))))

        def read(dlg: DogExportDialog) -> None:
            self._spawn(lambda: login(dlg, lambda d, m, s: self.events.put(("dog_export", (d, "rows", dog_pool.export_rows(m))))), {user})

        def run(dlg: DogExportDialog, want: dict[str, int]) -> None:
            def job(d: DogExportDialog, m: Any, session: Any) -> None:
                codes, error = dog_pool.export_codes(m, want, stopped=lambda: d.cancelled, now=lambda: session.now)
                try:
                    m.read()
                    rows, reread = dog_pool.export_rows(m), ""
                except Exception as exc:  # 码已经拿到了：重读张数失败不算导出失败，但要说出来（表格里还是导出前的张数）
                    rows, reread = None, f"导出后重读张数失败（{read_error(exc)}），表格里还是导出前的张数，重新打开导出框再看"
                self.events.put(("dog_export", (d, "done", (codes, error, rows, reread))))
            self._spawn(lambda: login(dlg, job), {user})

        DogExportDialog(parent, name, read, run).run()

    def _on_dog_export(self, data: tuple) -> None:
        dlg, kind, value = data
        if kind == "done":
            codes, error, rows, reread = value
            if reread:
                self._add_log("", "导出狗卡", "info", reread)
            if dlg.isVisible():
                dlg.show_done(codes, error, rows, reread)
            elif codes:  # 导出框已经关了：码照样弹出来给用户复制
                CodesDialog(self, codes, error).run()
        elif dlg.isVisible():
            if kind == "rows":
                dlg.show_rows(value)
            elif dlg.fields:  # 导出时登录失败：表格留着
                dlg.show_done([], f"登录失败：{value}", None)
            else:
                dlg.show_rows(None, value)

    def save_count(self, spec: core.TaskSpec) -> None:
        """行上次数输入框：0–上限的整数存下来（0 和留空都是不执行），其他输入先不动。"""
        if self.current is None or self._loading_counts:
            return
        text = self.count_vars[spec.id].get().strip()
        times = (int(text) if text.isascii() and text.isdigit() else text) if text else 0
        if spec.validate({"times": times}, only={"times"}):  # 和命令行 set times=… 同一条规则（TaskSpec.validate）
            return
        cfg = self._opts_cfg(spec.id)
        cfg.setdefault("options", {}).setdefault(spec.id, {})["times"] = times
        self.store.save()

    def save_weekly(self) -> None:
        """周常页的开关：这个存档“自动配置并执行”和周常定时做哪些。"""
        if self.current is None:
            return
        self.store.save_cfg(self._acc(), self.slot)["weekly"] = [t for t, v in self.weekly_vars.items() if v.get()]
        self.store.save()

    def save_mode(self, spec: core.TaskSpec) -> None:
        if self.current is None:
            return
        cfg = self._opts_cfg(spec.id)
        cfg.setdefault("options", {}).setdefault(spec.id, {})["mode"] = self.mode_vars[spec.id].get()
        self.store.save()
        self.refresh_targets()

    def refresh_targets(self) -> None:
        """竞技场 / 斗宠：模式是“指定”才显示对手摘要和“对手”按钮。"""
        acc = self._acc() or {}
        sv = self.store.save_view(acc, self.slot) if acc else {}
        for tid, (box, lbl) in self.foe_rows.items():
            box.setVisible(tid in self.mode_vars and self.mode_vars[tid].get() == arena.TARGET)
            lbl.setText(arena.target_summary(self._task_opts(acc or None, sv, tid)))

    def choose_target(self, spec: core.TaskSpec) -> None:
        if not self._require_account():
            return
        cfg = self._opts_cfg(spec.id)
        opts = cfg.setdefault("options", {}).setdefault(spec.id, {})
        note = treasure_cave.TARGET_NOTE if spec.id == treasure_cave.ID else arena.TARGET_NOTE
        dlg = TargetDialog(self, spec.title, self.slot, opts, note,
                           preview=lambda d, uid, role, s=spec: self.preview_target(s, d, uid, role))
        dlg.run()
        if dlg.saved:
            opts.update(target_uid=dlg.uid, target_role=dlg.role)
            self.store.save()
            self.refresh_targets()

    def save_tasks(self) -> None:
        if self.current is None:
            return
        acc = self._acc()
        sv = self.store.save_cfg(acc, self.slot)
        sv["tasks"] = [t for t, v in self.task_vars.items() if v.get() and t not in self.wide]
        if left := [t for t in self.store._ended_off(sv) if t not in sv["tasks"]]:  # 手动打开过的就归用户管：之后再关也不自动打开
            sv[self.store.ENDED_OFF] = left
        else:
            sv.pop(self.store.ENDED_OFF, None)
        for tid in self.wide:  # 账号级任务按登录账号保存，同账号的各存档共用（用户明确要求）
            if tid in self.task_vars:  # 通天河三项没有开关，只能单独点执行
                self._wide_cfg(acc, tid)["on"] = self.task_vars[tid].get()
        self.store.save()

    def choose_save(self, spec: core.TaskSpec, parent: QWidget | None = None) -> None:
        if not self._require_account():
            return
        acc = self._acc()
        dlg = SaveDialog(parent or self, spec.title, self.store.label(acc), self._wide_cfg(acc, spec.id), claim=spec.id == "tongtian_escort", weekly=spec.id in WEEKLY_WIDE)
        dlg.run()
        if dlg.saved:
            self.store.save()
            self.on_select()  # 换了执行存档：次数框要读新存档的

    def toggle_pickup(self, key: str) -> None:
        if self.current is None:
            return
        chip = self.pickup_chips[key]
        chip.set(not chip.on)
        self.store.save_cfg(self._acc(), self.slot)["no_pickup"] = [k for k, c in self.pickup_chips.items() if c.on]
        self.store.save()

    def preview_target(self, spec: core.TaskSpec, dlg: TargetDialog, uid: int, role: int | None) -> None:
        """“选择”对话框里的“预览”：用当前存档登录，只读查填的这个人（target_preview），结果写回对话框。占着这个账号直到查完。"""
        acc = self._acc()
        if acc is None:
            dlg.show_preview("请先选择账号", done=True)
            return
        if self._busy():
            dlg.show_preview("这个账号正在执行，等它结束再预览", done=True)
            return
        try:
            account = self.store.to_account(acc, self._cookie_saver(acc), self.slot)
        except Exception as exc:
            dlg.show_preview(f"账号配置错误：{exc}", done=True)
            return

        def work() -> None:
            try:
                with core.login_lock(account.config.username), core.Session(account.config, on_cookie=account.on_cookie) as session:
                    session.bind(target_preview.SPEC)
                    text, found = target_preview.preview(session.request, spec.id, uid, role)
            except Exception as exc:
                text, found = f"预览失败：{read_error(exc)}", None
            self.events.put(("target_preview", (dlg, text, found)))

        self._spawn(work, {acc.get("username", "")})

    def _on_target_preview(self, data: tuple) -> None:
        dlg, text, found = data
        if dlg.isVisible():  # 对话框关了就不写
            dlg.show_preview(text, done=True, role=found)

    def boss_guess(self, dlg: ChoiceDialog) -> None:
        """世界Boss 选择框里的“估伤”：登录选定的存档，只读战力和装备，估低档 / 高档每分钟打掉每个祖巫百分之几，写在框里各祖巫的名字下面（不弹框、不进房间）。"""
        if self.current is None:
            return
        acc, tid = self._acc(), boss_raid.WORLD_ID
        wcfg = self._wide_cfg(acc, tid)
        if self._busy():
            dlg._status("这个账号正在执行，等它结束再估")
            return
        slot = self.store.wide_record(wcfg)  # 发起估伤时选的存档：结果只写回它（估的时候“选存档”换了也不记错）
        try:
            account = self.store.to_account(acc, self._cookie_saver(acc), slot)
        except Exception as exc:
            dlg._status(f"账号配置错误：{exc}")
            return
        self._guess_host = dlg
        dlg._status("正在登录估算…")
        spec = self.specs[tid]

        def work() -> None:
            try:
                with core.login_lock(account.config.username), core.Session(account.config, on_cookie=account.on_cookie) as session:
                    session.bind(spec)
                    self.events.put(("boss_guess", (acc, slot, boss_raid.estimate(session))))
            except Exception as exc:
                self.events.put(("boss_guess", (acc, slot, read_error(exc))))

        self._spawn(work, {acc.get("username", "")})

    def _on_boss_guess(self, data: tuple) -> None:  # “估伤”的结果：tuple = (战力, 装备倍数, [(祖巫 id, 低档, 高档)], 角色等级)，str = 错误说明
        acc, slot, value = data
        host, self._guess_host = self._guess_host if self._guess_host is not None and self._guess_host.isVisible() else None, None
        if isinstance(value, str):
            if host is not None:
                host._status(f"估伤失败：{value}")
            return
        power, gear, rows, level = value
        profile = self.store.save_cfg(acc, slot).setdefault("profile", {})  # 写回发起估伤的那个存档，不是框里现在选的
        changed = level is not None and profile.get(boss_raid.PROFILE_KEY) != level
        if changed:  # 顺手记下角色等级：等级不够的祖巫不显示（原来要点“读取”）
            profile[boss_raid.PROFILE_KEY] = level
            self.store.save()
        if host is None:  # 选择框已经关了
            return
        if host.slot != slot:  # 估的时候点了“选存档”换了存档：结果不是框里这个存档的
            host._status(f"估的是存档 {slot}（等级已记到存档 {slot}），现在选的是存档 {host.slot}，请重新估伤")
            return
        if changed:
            host._refill_items()
        host.annotate({boss: f"低 {percent(low)}  高 {percent(high)}" for boss, low, high in rows},
                      f"存档 {slot} 战力 {power:,.0f}，装备倍数 " + (f"{gear:.2f}" if gear else "读不到（按主线饰品、没有红莲算）"),
                      "低档 / 高档每分钟造成的伤害，占 Boss 血量的百分比")

    def choose_world_boss_save(self, dlg: ChoiceDialog) -> None:
        """世界Boss 选择框里的“选存档”：修改账号级目标存档后按新角色等级刷新可选祖巫。"""
        spec = self.specs[boss_raid.WORLD_ID]
        self.choose_save(spec, parent=dlg)
        if self.current is None:
            return
        acc = self._acc()
        cfg = self._wide_cfg(acc, spec.id)
        dlg.slot = self.store.wide_record(cfg)
        dlg.acc["profile"] = self.store.save_cfg(acc, dlg.slot).setdefault("profile", {})
        dlg._refill_items()
