"""活动页：“识别”读服务器时间，把档期已过的活动单放在“已结束”里（全局的，与账号/存档无关）。

数据表换了新版以后，第一次执行任务时有存档进角成功，就用那次登录拿到的服务器时间顺带识别一次（不另外登录），
识别结果记下当时的数据表版本（``tables``），同一版表不再自动识别。
"""

from __future__ import annotations

import time
from typing import Any

from .. import core, data as tables, protocol as p, results, servertime
from ..checks import SLOTS
from ..tasks import chapter_role, limited, login_gift
from ..tasks.events import festival
from ..widgets import SUB, RButton, Switch, clear_layout, elide_label, hbox, hint, label, notice, set_fg
from .rules import ALWAYS_LISTED, SAVE_END
from .running import read_error


LIMITED_NOTE = ("识别结束活动：把已经过期的活动移到“已结束”，并关掉开关；又开放了的移回来。所有账号一起。\n"
                "自动打开活动：正在进行的活动，开关全部自动打开。你关掉的，这一次不会再打开；下次返场时会再打开。\n"
                "每个存档各设各的。")


def known_ids(value: Any) -> set[str]:
    """设置文件里的任务 id 列表：形状不对的当没有。"""
    return {tid for tid in value if isinstance(tid, str)} if isinstance(value, (list, tuple, set)) else set()


def ended_ids(specs: list[core.TaskSpec], now: int) -> list[str]:
    """按数据表里的档期，服务器时间 now 时已经结束的活动。"""
    return [sp.id for sp in specs if sp.window is not None and sp.id not in ALWAYS_LISTED and not sp.window(now)]


class LimitedMixin:
    def _ended_ids(self) -> set[str]:
        """已结束的限时任务：识别出的（全局，档期已过）+ 当前存档自己做完的（云梯、玄女战记、登录有礼、盛典满级；按存档）。"""
        saved = self.store.data.get("limited")
        ended = {t for t in saved.get("ended", ()) if t in self.specs and t not in ALWAYS_LISTED} if isinstance(saved, dict) else set()
        acc = self._acc()
        profile = self.store.save_view(acc, self.slot).get("profile", {}) if acc else {}
        ended.update(tid for tid in results.ended_here(profile) if tid in self.specs)
        return ended

    def _build_limited(self) -> None:
        page = self.page_lays["limited"]
        clear_layout(page)
        head = hbox(margins=(0, 0, 12, 8))
        self.exec_btns["limited:read"] = RButton("识别结束活动", self.limited_read, "plain", height=24, size=9, width=96)
        head.addWidget(self.exec_btns["limited:read"])
        head.addSpacing(8)
        head.addWidget(hint(LIMITED_NOTE))
        head.addSpacing(10)
        saved = self.store.data.get("limited")
        at = saved.get("at") if isinstance(saved, dict) else None
        self.limited_status = elide_label(time.strftime("%m-%d %H:%M 识别过", time.localtime(at)) if at else "还没识别过", 9, SUB)
        head.addWidget(self.limited_status, 1)
        head.addWidget(label("自动打开活动", 9))
        head.addSpacing(6)
        self.reopen_var = Switch(self.store.reopen_on(self._acc(), self.slot), self._reopen_toggled)  # 按存档，默认关
        head.addWidget(self.reopen_var)
        page.addLayout(head)
        ended = self._limited_sig = self._ended_ids()
        self._build_task_page(page, self.limited_specs, group_of=lambda sp: "已结束" if sp.id in ended else "活动")
        page.addStretch(1)
        for tid in ended:
            if tid in self.task_labels:
                set_fg(self.task_labels[tid], SUB)
        if self._busy_sig is not None:
            self._refresh_busy()  # 重建出来的按钮按当前账号的状态置灰

    def _tables_stale(self) -> bool:
        """数据表换过版本、还没按新表识别过。"""
        saved = self.store.data.get("limited")
        return not isinstance(saved, dict) or saved.get("tables") != tables.TABLE_ROOT.name

    def _on_clock(self, now: int) -> None:  # 执行任务时某个存档进角成功（工作线程发来的服务器时间）
        if not self._tables_stale() or getattr(self, "_clock_failed", None) == tables.TABLE_ROOT.name:
            return
        try:
            ended = ended_ids(self.limited_specs, now)
        except Exception as exc:  # 新表读不出档期：这一版不再自动试，手动“识别结束活动”会报具体原因
            self._clock_failed = tables.TABLE_ROOT.name
            self._add_log("—", "系统", "info", f"游戏数据更新了，但没认出哪些活动已结束（{read_error(exc)}）")
            return
        saved = self.store.data.get("limited")
        before = known_ids(saved.get("ended", ())) if isinstance(saved, dict) else set()
        before &= {sp.id for sp in self.limited_specs}
        titles = lambda ids: "、".join(sp.title for sp in self.limited_specs if sp.id in ids)  # noqa: E731
        changes = [f"{titles(set(ended) - before)} 已结束"] if set(ended) - before else []
        changes += [f"{titles(before - set(ended))} 重新开放"] if before - set(ended) else []
        self._add_log("—", "系统", "info", "游戏数据更新了，活动" + ("：" + "，".join(changes) if changes else "没有变化"))
        self._on_limited({"at": now, "ended": ended})

    def limited_read(self) -> None:
        """“识别结束活动”：登录读服务器时间，按活动档期判断哪些限时任务已经结束。
        当前存档不存在时依次换本账号的其他存档、其他账号（只要能拿到服务器时间就行，不执行任何任务）。"""
        if self._busy() or not self._require_account():
            return
        acc = self._acc()
        tries = [(acc, self.slot)]
        tries += [(acc, n) for n in SLOTS if n != self.slot]
        tries += [(a, self.acc_slots.get(self._acc_key(a), 1)) for i, a in enumerate(self.store.accounts)
                  if i != self.current and not self._busy(a.get("username", ""))]  # 正在执行的账号不能再登录一次
        try:
            first = self.store.to_account(acc, self._cookie_saver(acc), self.slot)
        except Exception as exc:
            notice(self, "账号配置错误", str(exc))
            return
        built = self._recognize_accounts(tries, first)
        self.limited_status.setText("正在登录并识别…")
        specs = list(self.limited_specs)

        def work() -> None:
            try:
                self._recognize(tries, first, specs, built)
            except Exception as exc:
                self.events.put(("limited", read_error(exc)))

        self._spawn(work, {a.get("username", "") for a, _n in tries})

    def _recognize_accounts(self, tries: list[tuple[dict[str, Any], int]], first: Any) -> list[Any]:
        """主线程：把要依次试的存档的执行项先生成好（生成时会改设置数据，不能放到工作线程）；生成失败的记下错误，试到它时再报。"""
        out: list[Any] = [first]
        for a, n in tries[1:]:
            try:
                out.append(self.store.to_account(a, self._cookie_saver(a), n))
            except Exception as exc:
                out.append(exc)
        return out

    def _recognize(self, tries: list[tuple[dict[str, Any], int]], first: Any, specs: list[core.TaskSpec],
                   built: list[Any] | None = None) -> None:
        """工作线程：依次试，读到服务器时间就发出结果。built：主线程生成好的执行项（_recognize_accounts）。
        没给（命令行 recognize 还没改过来）就照旧在这里生成。"""
        last: Exception | None = None
        for i, (a, n) in enumerate(tries):
            try:
                got = built[i] if built is not None else first if i == 0 else self.store.to_account(a, self._cookie_saver(a), n)
                if isinstance(got, Exception):
                    raise got
                info, now = core.read_clock(got)
            except p.AllianceError as exc:
                last = exc
                if isinstance(exc, p.ConfigError) and "没有存档" in str(exc):  # login.choose_record：换下一个存档/账号再试；其他错误（密码、网络）直接报
                    continue
                raise
            if now is None:
                raise RuntimeError("服务器没有返回时间")
            ended = ended_ids(specs, now)
            self.events.put(("save_end", (a, n, {
                limited.CLOUD_END: limited.cloud_end(info),
                chapter_role.END: chapter_role.chapter_end(info),
                login_gift.END: login_gift.login_gift_end(info, now),
                festival.END: festival.festival_end(info),
            })))  # 读到哪个存档就记哪个存档的进度
            self.events.put(("limited", {"at": now, "ended": ended}))
            return
        raise last or RuntimeError("没有可用的存档")

    def _on_limited(self, data: Any) -> None:  # 活动页“识别”的结果：dict = {at, ended}，str = 错误说明
        if isinstance(data, dict):
            self.store.data["limited"] = {**data, "tables": tables.TABLE_ROOT.name}  # 按哪一版数据表识别的
            self.store.switch_off(data.get("ended", ()))  # 档期已过的：开着的关掉（只在识别这一下，之后可以手动再打开）
            # 重新开放的移回“活动”块；开关默认不动（用户 2026-11-10），开了“自动打开活动”的存档才打开
            self._auto_open(data["at"], redraw=False)
            self.store.save()
            self._build_limited()
            self.on_select()  # 重建后的开关/模式/摘要要重新读存档
        else:
            self.limited_status.setText(f"识别失败：{data}")
        self._ctl_recognized(data)  # 命令行 recognize 可能在等

    def _on_save_end(self, data: tuple) -> None:  # 识别时读到的存档自己做完了哪些；None = 读不到，不改
        acc, slot, flags = data
        for key, flag in flags.items():
            if flag is not None:
                self.store.save_cfg(acc, slot).setdefault("profile", {})[key] = results.end_mark(key, flag)
                if flag:
                    self.store.switch_off([SAVE_END[key]], (acc, slot))  # 只关这个存档的开关，不锁定
        self.store.save()

    def _reopen_toggled(self) -> None:
        acc = self._acc()
        if acc is None:
            self.reopen_var.set(False)
            return
        self.store.set_reopen(acc, self.slot, self.reopen_var.get())
        self._auto_open(only=(acc, self.slot))
        self.store.save()

    def _auto_open(self, now: float | None = None, only: tuple[dict[str, Any], int] | None = None, redraw: bool = True) -> None:
        """开了“自动打开活动”的存档：把进行中的活动打开（规则见 results.auto_open）。打开开关时、每次执行勾选的任务之前、识别活动时调。
        now：服务器时间，不给就按学到的服务器时钟。redraw=False：调用方自己存盘、重画。"""
        opened = results.auto_open(self.store, self.limited_specs, int(servertime.now() if now is None else now), only)
        if not opened:
            return
        self._add_log("—", "系统", "info", "活动进行中，开关已自动打开：" + "、".join(self.specs[t].title for t in opened))
        saved = self.store.data.get("limited")
        if isinstance(saved, dict):  # 上次识别时还没开、现在开了的：移回“活动”块
            saved["ended"] = [t for t in saved.get("ended", ()) if t not in opened]
        if redraw:
            self.store.save()
            self._build_limited()
            self.on_select()
