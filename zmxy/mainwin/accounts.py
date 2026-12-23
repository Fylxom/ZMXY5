"""左侧账号栏：账号增删改、存档选择、切换账号时把设置读回界面，以及记住上次的选择。"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QScrollArea, QWidget

from ..checks import SLOTS, is_slot
from ..dialogs import AccountDialog
from ..store import login_key
from ..widgets import (SIDEBAR, SUB, AccountRow, Fill, PopupMenu, RButton, Segmented,
                       StatusPill, ask_confirm, clear_layout, hbox, label, notice, vbox)


class AccountsMixin:
    def _build_sidebar(self) -> QWidget:
        """从上到下：定时；账号列表（编辑、删除、重置在选中那一行的“⋯”里）；当前账号的存档；状态和设置。"""
        side = Fill(SIDEBAR)
        side.setFixedWidth(200)
        col = vbox(side, margins=(0, 16, 0, 12))
        self.nav = vbox(margins=(10, 0, 10, 0))  # “定时”那一行：选中的样子跟着 _render_accounts 变
        col.addLayout(self.nav)
        head = hbox(margins=(22, 16, 14, 4))
        head.addWidget(label("账号", 9, SUB))
        head.addStretch(1)
        head.addWidget(RButton("添加", self.add, "ghost", height=22, size=9, width=42))
        col.addLayout(head)
        area = QScrollArea()  # 账号多了可以滚
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        area.setFrameShape(area.Shape.NoFrame)
        inner = Fill(SIDEBAR)  # 滚动区自己会刷底色，这里直接画成侧栏的颜色
        area.setWidget(inner)
        self.acc_list = vbox(inner, spacing=2, margins=(10, 0, 10, 0))
        col.addWidget(area, 1)

        self.slot_box = QWidget()  # 定时页不属于哪个存档，整块收起
        foot = vbox(self.slot_box, spacing=5, margins=(12, 8, 12, 10))
        tag = label("存档", 9, SUB)
        tag.setContentsMargins(10, 0, 0, 0)
        foot.addWidget(tag)
        self.slot_segs = []
        for lo in (1, 5):  # 一行放不下，分两行：1-4 / 5-8；两条合起来是一个选择
            seg = Segmented([(str(i), str(i)) for i in range(lo, lo + 4)], "1", seg_width=43, height=28, size=10)
            seg.command = lambda s=seg: self._slot_clicked(s)
            self.slot_segs.append(seg)
            foot.addWidget(seg)
        col.addWidget(self.slot_box)
        foot = hbox(margins=(22, 0, 14, 0))
        self.pill = StatusPill()
        foot.addWidget(self.pill, 1)
        foot.addWidget(RButton("设置", self.open_settings, "ghost", height=24, size=9, width=42))  # 程序更新、数据文件夹（mainwin/settings.py）
        col.addLayout(foot)
        self.update_note = label("", 8, SUB)  # 正在下载新版本时的进度（settings.pill_note）
        self.update_note.setContentsMargins(22, 2, 0, 0)
        self.update_note.hide()
        col.addWidget(self.update_note)
        return side

    def _account_menu(self, i: int, at: QPoint) -> None:
        """账号行的“⋯”和右键：编辑、重置、删除。正在执行时重置、删除点不了。"""
        self.select(i)
        menu = PopupMenu(self)
        menu.add_command("编辑账号", self.edit)
        menu.add_command(f"重置存档 {self.slot} 的设置", self.reset_save)
        menu.add_command("重置全部存档的设置", self.reset_account)
        menu.add_separator()
        menu.add_command("删除账号", self.delete)
        if self._running():
            for row in (0, 1, 2, 4):
                menu.entryconfigure(row, "disabled")
        menu.popup(at)

    def _ui(self) -> dict[str, Any]:
        ui = self.store.data.get("ui")
        if not isinstance(ui, dict):
            ui = self.store.data["ui"] = {}
        return ui

    def _restore_ui(self) -> None:
        """记住的存档只有一份：acc_slots 就是设置里的 ui.slots 这个字典本身（改登录名、删账号时 Store 按登录名改它，界面跟着变）。"""
        ui = self._ui()
        if not isinstance(ui.get("slots"), dict):
            ui["slots"] = {}
        slots = ui["slots"]
        for key in [k for k, v in slots.items() if not is_slot(v)]:
            del slots[key]
        self.acc_slots = slots
        if ui.get("scope") in ("slot", "current", "all"):
            self.scope.set(ui["scope"])
        keys = [self._acc_key(a) for a in self.store.accounts]
        if ui.get("account") in keys:
            self.current = keys.index(ui["account"])

    def _save_ui(self) -> None:
        """左栏和几个开关的选择写进 ui：原地更新，ui 里别的键（记住的存档就是 acc_slots 本身）不动。"""
        acc = self._acc()
        ui = self._ui()
        ui.update(account=self._acc_key(acc) if acc else "", scope=self.scope.get(), reserve=self.reserve_var.get(),
                  remind=self.remind_var.get())
        ui["slots"] = self.acc_slots
        self.store.save()

    def refresh_accounts(self, select: int | None = None) -> None:
        if self.store.accounts:
            self.current = min(select if select is not None else (self.current or 0), len(self.store.accounts) - 1)
        else:
            self.current = None
        self.on_select()

    def _render_accounts(self) -> None:
        clear_layout(self.nav)
        self.nav.addWidget(AccountRow("定时", "", self.global_view, self.show_global, self.show_global))
        clear_layout(self.acc_list)
        for i, a in enumerate(self.store.accounts):
            self.acc_list.addWidget(AccountRow(self.store.label(a), f"存档 {self.acc_slots.get(self._acc_key(a), 1)}", i == self.current and not self.global_view,
                                               lambda i=i: self.select(i), self.edit, menu=lambda at, i=i: self._account_menu(i, at)))
        self.acc_list.addStretch(1)

    def _acc(self) -> dict[str, Any] | None:
        """当前选中的账号条目；没选 = None。"""
        return self.store.accounts[self.current] if self.current is not None else None

    def _require_account(self) -> bool:
        if self.current is None:
            notice(self, "提示", "请先添加并选择账号")
            return False
        return True

    def _other_saves(self) -> list[tuple[str, str]]:
        """徒弟选择：其他登录账号的 1-8 号存档（排除当前账号的所有存档）。"""
        mine = self._acc()
        return [(login_key(a.get("username", ""), n, "|"), f"{a.get('name') or a.get('username', '?')} · 存档 {n}")
                for a in self.store.accounts if mine is None or a.get("username") != mine.get("username")
                for n in SLOTS]

    def select(self, idx: int) -> None:
        if idx != self.current or self.global_view:
            self.current, self.global_view = idx, False
            self.on_select()

    @staticmethod
    def _acc_key(acc: dict[str, Any]) -> str:
        return acc.get("username") or acc.get("name", "")

    def _blank_account(self) -> dict[str, Any]:
        """新账号的默认内容（添加账号框、命令行 account add 共用）：存档 1 勾上默认勾选的普通任务。"""
        return self.store.new_account(s.id for s in self.specs.values() if s.default and not s.account_wide)

    def _peers_ready(self) -> Callable[[str, int], Any]:
        """按（登录名, 存档）找别的账号，给要同时登录别的号的任务用（Session.open_peer：师徒试炼的徒弟、狗卡轮转的各个号）。
        在主线程里只把各账号条目抄一份（执行途中改账号、删账号不影响这次）；工作线程真要登录哪个存档才解密哪个
        （要解密 3 次，全部账号的 1-8 号存档都先做好，12 个账号要 0.1 秒），账号配置坏了也到那时才报。
        只给登录信息：存档选项、账号级记录要读写设置，放到线程里做会和主线程存盘撞上。"""
        known: dict[str, tuple[dict[str, Any], Callable[[str], None]]] = {}
        for a in self.store.accounts:
            if user := a.get("username"):
                known.setdefault(user, (dict(a), self._cookie_saver(a)))  # 同一登录名只认第一个条目（同 Store.peer_resolver）

        def find(username: str, slot: int) -> Any:
            if username not in known or not 1 <= int(slot) <= 8:
                return None
            acc, on_cookie = known[username]
            return self.store.login_account(acc, on_cookie, int(slot))
        return find

    def reset_save(self) -> None:
        """把当前查看的存档的任务勾选、选项、不拾取恢复默认，读取到的角色信息也清掉（不影响账号级任务和其他存档）。"""
        if self.current is None or self.global_view or self._running():
            return
        acc = self._acc()
        if not ask_confirm(self, f"重置存档 {self.slot}", f"「{self.store.label(acc)}」存档 {self.slot} 的勾选和选项都恢复成默认，不能撤销。\n\n"
                                                 "只动这个程序里的设置，游戏里的存档不会动；别的存档也不受影响。", "重置", "取消", danger=True):
            return
        self.store.reset_save(acc, self.slot)
        self.store.save()
        self.on_select()

    def reset_account(self) -> None:
        """把当前账号的全部存档和账号级任务的设置恢复默认（登录信息、备注名不动）。"""
        if self.current is None or self.global_view or self._running():
            return
        acc = self._acc()
        if not ask_confirm(self, "重置全部存档", f"「{self.store.label(acc)}」1–8 号存档的设置全部恢复成默认，不能撤销。\n\n"
                                           "只动这个程序里的设置，游戏里的存档不会动；登录名、密码和备注名都留着。", "重置", "取消", danger=True):
            return
        self.store.reset_account(acc)
        self.store.save()
        self.on_select()

    def _slot_clicked(self, seg: Segmented) -> None:
        self._set_slot(int(seg.get()))
        self.on_slot()

    def _set_slot(self, n: int) -> None:
        self._slot = n
        for seg in self.slot_segs:
            seg.set(str(n))  # 不在这一条里的值 = 这一条没有选中的

    def on_slot(self) -> None:
        """点了存档选择：只记在当前账号上，其他账号的存档不变。"""
        if self.current is not None:
            self.acc_slots[self._acc_key(self._acc())] = self.slot
        self.on_select()

    def on_select(self) -> None:
        acc = self._acc()
        self._set_slot(self.acc_slots.get(self._acc_key(acc), 1) if acc else 1)  # 每个账号各记各的存档
        if self._ended_ids() != self._limited_sig:  # 换账号/存档后云梯是否已结束不同：活动页重分块
            self._build_limited()
        self._render_accounts()
        sv = self.store.save_view(acc, self.slot) if acc else {}
        chosen = set(sv.get("tasks", ()))
        for tid, var in self.task_vars.items():
            var.set(self._wide_cfg(acc, tid)["on"] if tid in self.wide and acc else tid in chosen)
        weekly = set(sv.get("weekly", ()))
        for tid, var in self.weekly_vars.items():
            var.set(tid in weekly)
        for key, chip in self.pickup_chips.items():
            chip.set(key in sv.get("no_pickup", ()))
        self._load_tidy(sv)
        if getattr(self, "reopen_var", None) is not None:  # 活动页“自动打开活动”按存档
            self.reopen_var.set(sv.get(self.store.REOPEN_ON) is True)
        self._load_pet_filter(sv)
        self._load_uid(sv)
        self._load_counts(acc, sv)
        self._load_modes(acc, sv)
        self.refresh_summaries()
        self.title_lbl.setText(acc.get("name", "?") if acc else "")
        self.subtitle.setText(f"存档 {self.slot}" if acc else "")
        self._apply_global_view()

    def _task_opts(self, acc: dict[str, Any] | None, sv: dict, tid: str) -> dict[str, Any]:
        """这个任务存着的选项：每个存档各记各的；账号级任务按登录账号记。"""
        cfg = self._wide_cfg(acc, tid) if acc and tid in self.wide else sv
        return cfg.get("options", {}).get(tid, {})

    def _load_counts(self, acc: dict[str, Any] | None, sv: dict) -> None:
        self._loading_counts = True
        for tid, cvar in self.count_vars.items():
            saved = self._task_opts(acc, sv, tid).get("times", self.specs[tid].times_default)
            cvar.set(str(saved or 0))  # 不执行就显示 0，不留空
        self._loading_counts = False

    def _load_modes(self, acc: dict[str, Any] | None, sv: dict) -> None:
        for tid, mvar in self.mode_vars.items():
            known = [v for v, _ in self.specs[tid].modes]
            saved = self._task_opts(acc, sv, tid).get("mode")
            mvar.set(saved if saved in known else self.specs[tid].default_mode)

    @property
    def slot(self) -> int:
        return self._slot

    def add(self) -> None:
        dlg = AccountDialog(self, self.store, self._blank_account())
        dlg.run()
        if dlg.saved:  # 对话框里查过了才加进账号列表（Store.write_account）
            self.store.save()
            self.refresh_accounts(len(self.store.accounts) - 1)

    def edit(self) -> None:
        if self.current is None or self.global_view:
            return
        if self._running():
            notice(self, "提示", "该账号正在执行任务，请等任务结束后再编辑账号资料")
            return
        dlg = AccountDialog(self, self.store, self.store.accounts[self.current])
        dlg.run()
        if dlg.saved:  # 改了登录名：设置（含左栏记住的存档 acc_slots）已在对话框里按登录名挪好（Store.rename_login）
            self.store.save()
            self.refresh_accounts(self.current)

    def delete(self) -> None:
        if self.current is None or self.global_view:
            return
        if self._running():
            notice(self, "提示", "该账号正在执行任务，请等任务结束后再删除")
            return
        if ask_confirm(self, "删除账号", f"从程序里删掉「{self.store.label(self._acc())}」？不能撤销。\n它的全部设置也一起删掉，以后再加回来要重新设置。游戏里的号不受影响。",
                       "删除", "取消", danger=True):
            self.store.delete_account(self.store.accounts[self.current])  # 这个登录名的设置一起清掉，再加回来是新的
            self.store.save()
            self.refresh_accounts()

    def _user(self) -> str:
        """当前选中账号的登录名。"""
        return self._acc().get("username", "") if self.current is not None and self.current < len(self.store.accounts) else ""

    def _wide_cfg(self, acc: dict[str, Any], tid: str) -> dict[str, Any]:
        return self.store.wide_cfg(acc.get("username", ""), tid, self.wide[tid])
