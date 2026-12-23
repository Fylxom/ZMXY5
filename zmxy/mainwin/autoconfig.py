"""周常页顶部：自动配置、按养成周留次数、上届奖励的领取状态。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QVBoxLayout

from .. import core
from ..tasks import last_rewards
from ..widgets import TEXT, WARN, RButton, Switch, hbox, hint, label, notice, set_fg
from .parts import FoldNote
from .rules import store_auto, weekly_items, weekly_plan, weekly_reads
from .running import read_error


def reserve_note(names: str, week: int, keep: int, live: Any) -> str:
    from .. import state
    if keep >= state.RESERVE_CAP and live is None:  # 表里这一周已经结束，线上换没换版本不知道（没读到 / 还没读）：先留着，不说“未更新”
        return f"无法确认线上版本，{names}先留着"
    if keep >= state.RESERVE_CAP:  # 到了开始那天但游戏还没更新：次数加上了也先别用
        return f"版本未更新，{names}请等待更新后使用"
    return f"{state.GROWTH_WEEKS[week - 1]}养成周快到了，今天要留{names}"


def short_reward(text: str) -> str:
    """上届奖励的摘要缩短到半行放得下：两项一样 → “都已领取”（都没读过 → “还没读取”）；不一样 → “竞技场 已领 · 斗宠 未领”。"""
    parts = [part.split(" ", 1) for part in text.split(" · ")]
    if len(parts) > 1 and all(len(p) == 2 for p in parts) and len({p[1] for p in parts}) == 1:
        return "还没读取" if parts[0][1] == "未读取" else "都" + parts[0][1]
    for long, short in (("已领取", "已领"), ("未领取", "未领"), ("未读取", "未读")):
        text = text.replace(long, short)
    return text


AUTO_NOTE = ("自动配置：登录看看每个任务还剩几次，填进次数框\n"
             "自动配置并执行：填好次数，再把打开了开关的做一遍；定时也只做打开的\n"
             "按养成周留次数：养成周前 4 天起每天多留一天的次数，那天正好攒满。要留的任务名字变红\n"
             "\n"
             "· 上古蛮荒留给装备宝石周，镇妖塔留给幻兽法宝周，十绝阵、世界Boss留给翅膀光环周\n"
             "· 只做一个：点一下它，再点页签右边的“只执行”\n"
             "· 右上角的“执行”不做周常")


class AutoConfigMixin:
    def _build_auto_bar(self, page: QVBoxLayout) -> None:
        """两个按钮、留次数的开关和说明；结果写在下面一行，多长都完整显示，没有就不占位置。"""
        bar = hbox(margins=(0, 0, 12, 0))
        self.exec_btns["weekly:auto"] = RButton("自动配置", self.auto_config, "plain", height=24, size=9, width=72)
        bar.addWidget(self.exec_btns["weekly:auto"])
        bar.addSpacing(8)
        self.exec_btns["weekly:auto_run"] = RButton("自动配置并执行", self.auto_config_run, "plain", height=24, size=9, width=108)
        bar.addWidget(self.exec_btns["weekly:auto_run"])
        bar.addSpacing(8)
        bar.addWidget(hint(AUTO_NOTE))
        bar.addStretch(1)
        bar.addWidget(label("按养成周留次数", 9))
        bar.addSpacing(6)
        self.reserve_var = Switch(bool((self.store.data.get("ui") or {}).get("reserve", True)), self._toggle_reserve)
        bar.addWidget(self.reserve_var)
        page.addLayout(bar)
        page.addSpacing(8)
        self.auto_status = FoldNote(self.folds["weekly"])
        page.addWidget(self.auto_status)
        page.addSpacing(2)

    def _toggle_reserve(self) -> None:
        self._save_ui()
        self.refresh_reserve()

    def refresh_reserve(self) -> None:
        """开关开着、且现在在某个养成周开始前的留次数期内，对应任务的名字变红（按服务器时钟看数据表里的养成周档期），开关旁边写说明。"""
        from .. import online, servertime, state
        now = servertime.now()
        live = online.known_growth_week(now)
        week, keep = (state.growth_reserve(now, live=live) if self.reserve_var.get() else None) or (None, 0)
        self.red_tasks = {t for t in self.reserve_ids if self.specs[t].reserve == week}
        for tid in self.reserve_ids:
            if tid != self.picked_task:
                set_fg(self.task_labels[tid], WARN if tid in self.red_tasks else TEXT)
        names = "、".join(f"{self.specs[t].title} {keep * self.specs[t].reserve_gain} 次" for t in self.reserve_ids if t in self.red_tasks)  # 每天涨得多的留得也多
        self.auto_status.put(reserve_note(names, week, keep, live) if names else "")

    def auto_config(self, run: bool = False) -> bool:
        """“自动配置”：登录当前存档，只读地查出每个周常任务现在拥有的最大次数，填进次数框。返回是否开始读了。
        run：读完接着执行（“自动配置并执行”）；按（账号, 存档）记，普通“自动配置”会清掉这个存档原来的标记。"""
        target = self._read_target()
        if target is None:
            return False
        acc, slot, account = target
        self._run_after_auto = [(a, s) for a, s in self._run_after_auto if not (a is acc and s == slot)]
        if run:
            self._run_after_auto.append((acc, slot))
        account = replace(account, peers=self._peers_ready())  # 徒弟奖励次数要登录徒弟的账号读
        self.auto_status.put("正在登录并读取各任务的剩余次数…")
        specs = weekly_reads(self.specs)  # 时光之舟看板也一起刷新
        reserve = self.reserve_var.get()

        def work() -> None:
            with core.Door(acc.get("username", "")) as door:
                try:
                    value = core.read_auto(account, specs, reserve, door=door)
                except Exception as exc:
                    value = read_error(exc)
                else:
                    if run:
                        door.leave()  # 马上要执行：登录留给它接着用
            self.events.put(("auto", (acc, slot, value)))

        self._spawn(work, {acc.get("username", "")})
        return True

    def _reward_state(self) -> dict:
        """当前存档的上届奖励状态 {text, pending}：自动配置读到的领取状态 + 本周执行过的结果（领到/无奖励）；都没有 = 空（周常奖励每周一换）。"""
        if self.current is None:
            return {}
        prof = self.store.save_view(self._acc(), self.slot).get("profile", {})
        week = last_rewards.week_key()
        read, out = prof.get(last_rewards.ID), prof.get(last_rewards.OUT_KEY)
        states = read.get("states") if isinstance(read, dict) and read.get("week") == week else None
        out = out if isinstance(out, dict) and out.get("week") == week else None
        if not states and not out:
            return {}
        text, pending = last_rewards.describe(states or {}, out)
        return {"text": text, "pending": pending}

    def refresh_reward(self) -> None:
        self.reward_lbl.setText(short_reward(self._reward_state().get("text") or "竞技场 未读取 · 斗宠 未读取"))

    def auto_config_run(self) -> None:
        """“自动配置并执行”：先自动配置，再执行次数大于 0 的周常、限时抢购和没领的上届奖励。"""
        self.auto_config(run=True)  # 没选账号、账号正在执行等原因没有开始读：不记标记

    def _not_run(self, acc: dict, slot: int) -> None:
        """“自动配置并执行”读完了，但用户已经不在那个存档上：不执行，状态栏和日志都说清楚。"""
        name = self.store.slot_name(self.store.label(acc), slot)
        text = "读完了次数，但你已经切走，没有执行周常；回到这个存档再点一次"
        note = self.auto_status.text()
        self.auto_status.put((note + "；" if note else "") + f"{name} {text}")
        self._add_log(name, "自动配置并执行", "info", text)

    def _run_weekly_all(self, tries: int = 0, target: tuple[dict, int] | None = None) -> None:
        """target：发起“自动配置并执行”的（账号, 存档）；等的时候用户换了存档就不执行。"""
        if target is not None and not (self.current is not None and self._acc() is target[0] and self.slot == target[1]):
            self._not_run(*target)
            return
        if self._busy():  # 读取线程刚结束，等它真正退出
            if tries < 250:
                QTimer.singleShot(20, lambda: self._run_weekly_all(tries + 1, target))
            return
        acc, slot = self._acc(), self.slot
        counts = {tid: field.get() for tid, field in self.count_vars.items()}
        try:  # 规则和控制接口、周常定时、手机执行器同一份（rules.weekly_plan / weekly_items）；按钮按次数框定做不做
            plan = weekly_plan(self.store, acc, [slot], self.specs, self.wide, self._cookie_saver)
            # 读不到上届奖励状态也试着领；限时抢购没有次数框，由任务自身按库存、账号限购和余额判断。
            accounts, _idle = weekly_items(plan, {slot: {}}, counts, self._reward_state().get("pending"))
        except Exception as exc:
            notice(self, "账号配置错误", str(exc))
            return
        missing = plan.missing[slot]  # 打开了、该选的没选：不做（规则 1）
        if missing:
            note = self.auto_status.text()
            self.auto_status.put((note + "；" if note else "") + f"没选，不做：{'、'.join(self.specs[t].title for t in missing)}")
        if not accounts:
            note = self.auto_status.text() if missing else ""
            self.auto_status.put((note + "；" if note else "") + "没有需要执行的周常任务（只做打开了开关的）")
            return
        self._begin(self._with_peers(accounts), True, False)

    def _on_auto(self, data: tuple) -> None:  # “自动配置”的结果：dict = {任务 id: 次数/None/错误说明/状态}，str = 登录错误
        acc, slot, value = data
        go = any(a is acc and s == slot for a, s in self._run_after_auto)  # 只认这一次读取对应的（账号, 存档）
        self._run_after_auto = [(a, s) for a, s in self._run_after_auto if not (a is acc and s == slot)]
        if not isinstance(value, dict):
            self.auto_status.put(f"自动配置失败：{value}" + ("，没有执行周常" if go else ""))
            return
        here = self.current is not None and self._acc() is acc and self.slot == slot
        skipped = self._store_auto(acc, slot, value, here)
        if skipped:  # 填了什么直接看次数框，这里只说没读到的
            note = self.auto_status.text()
            self.auto_status.put((note + "；" if note else "") + f"没读到未改：{'、'.join(skipped)}")
        if go and here:
            QTimer.singleShot(0, lambda: self._run_weekly_all(target=(acc, slot)))
        elif go:  # 读完时已经换到别的存档：不执行，也不悄悄丢掉
            self._not_run(acc, slot)

    def _on_auto_store(self, data: tuple) -> None:
        """全局“周常”定时读到的次数：和手动“自动配置”一样存进这个存档（正看着它就填进次数框），不另外执行。"""
        acc, slot, value = data
        here = self.current is not None and self._acc() is acc and self.slot == slot
        self._store_auto(acc, slot, value, here)

    def _store_auto(self, acc: dict, slot: int, value: dict, here: bool) -> list[str]:
        """自动配置的结果存进存档（正看着它就填进次数框）。返回没读到的任务名。"""
        skipped = store_auto(self.store, acc, slot, value, self.specs, self.wide)  # 和手机上“做周常”同一份（rules）
        self.store.save()
        if here:  # 自动配置得 0 也填 0，不留空
            self._load_counts(acc, self.store.save_view(acc, slot))
            self.refresh_boat()
            self.refresh_reward()
        self.refresh_reserve()
        return skipped
