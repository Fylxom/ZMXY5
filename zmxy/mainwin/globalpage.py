"""定时页：账号栏最上面的“定时”。所有定时项对全部账号 / 存档统一设置（规则见 globalcfg、timeplan），
只管什么时候做、哪些存档做；做什么、怎么做照各存档在日常 / 活动 / 周常页上的设置。

一个定时项一行：外面写几点做、谁来做（timersay），有做不了的直接标出来；点一下在原位展开，改时间、选存档、看说明。
一次只展开一项。这一页不属于哪个存档：进来时收起页签、执行范围和存档选择，点任何一个账号就回到原来的页面。
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QSizePolicy, QVBoxLayout, QWidget

from .. import globalcfg, online, servertime, state, timeplan, timersay, unionplan
from . import rules
from ..checks import SLOTS
from ..servertime import WEEKDAYS
from ..store import parse_clock
from ..widgets import (CAUTION, FAINT, SUB, Card, Chip, ClockField, Field, FlowLayout, NoteLabel, RButton, Segmented, SlotRow, Switch, TextButton,
                       clear_layout, elide_label, font, hbox, label, measure, set_fg, tip, vbox)
from .parts import FoldNote, FoldRow, section_head

NAME_WIDTH = 112  # 定时项名字的宽度；展开后左边的小标题也占这么宽，右边和外面那句话对齐
WHO_WIDTH = 170  # “谁来做”最宽多少，再长省略
PEOPLE_WIDTH = 110  # 选存档时账号名最宽多少
CLOCK_NOTE = ("到点自动做，不用开着这个程序，电脑开机并登录 Windows 就行。错过了，当天开机后补做。\n"
              "养成周开始那天游戏还没更新，就等更新了再做。")
OPEN_NOTE = ("开放时间里自动做；错过了，时段没结束就补做。\n"
             "中午、晚上都选了：中午做满了，晚上就不再登录。")
TIME_GROUPS = (  # 分两块：(标题, 说明, 定时项)
    ("定点", CLOCK_NOTE, globalcfg.CLOCK_ITEMS),
    ("有开放时间", OPEN_NOTE, tuple(k for k in globalcfg.ITEMS if k not in globalcfg.CLOCK_ITEMS)),
)
GROWTH_TIP = "快到养成周时少做几次，开始那天正好攒满"
GROWTH_TIPS = {globalcfg.WEEKLY: GROWTH_TIP + "；那一周的头尾两天不管星期都做"}


class GlobalMixin:
    # ---- 进出定时页
    def show_global(self) -> None:
        if not self.global_view:
            self.global_view = True
            self.on_select()

    def _apply_global_view(self) -> None:
        """on_select 最后调用：按 global_view 切换主区域。先切页再搭内容：搭的时候出错也不会停在别的页上。
        没有账号时页签、范围、执行、存档都没东西可管，一起收起，主区域换成“添加账号”（pages._build_empty）。"""
        on = self.global_view
        for w in (self.page, self.scope, self.btn_run, self.slot_box):
            w.setVisible(not on and self.current is not None)
        self.btn_stop.setVisible(on or self.current is not None)
        if on:
            self.title_lbl.setText("定时")
            self.subtitle.setText("全部账号共用")
            self._show_page()
            self._build_global()
        else:
            self._show_page()

    # ---- 页面
    def _build_global(self) -> None:
        page: QVBoxLayout = self.page_lays["global"]
        self.folds["global"].forget()
        clear_layout(page)
        top = hbox(margins=(12, 0, 4, 6))
        self.schedule_status = elide_label("", 9, SUB)
        self.schedule_status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        tip(self.schedule_status)  # 每次重建都是新的标签：先装上说明浮层，_show_schedule 才能改它的文字
        top.addWidget(self.schedule_status, 1)
        top.addWidget(RButton("记录", self.open_timer_log, "ghost", height=22, size=9, width=44))
        page.addLayout(top)
        self._show_schedule()
        self.timer_rows, self.timer_says, self.global_clocks = {}, {}, {}
        self.timer_people: list[tuple[dict[str, Any], SlotRow]] = []  # 展开的那一项里每个账号一行
        for title, note, items in TIME_GROUPS:
            page.addLayout(section_head(title, note))
            card = Card(4, 3)
            box = card.box()
            for item in items:
                box.addWidget(self._timer_row(item))
            page.addWidget(card)
            page.addSpacing(8)
        self.global_status = FoldNote(self.folds["global"], margins=(12, 0, 12, 4))
        page.addWidget(self.global_status)
        page.addWidget(self._clock_note())
        page.addStretch(1)
        self._loading_global = True
        if self.timer_open is not None:
            self._fill_timer(self.timer_open)
            self.timer_rows[self.timer_open].fold.set(True)
        self.refresh_global_status()
        self._loading_global = False

    def _clock_note(self) -> Any:
        if not servertime.known():
            text = "按本机时间；登录过一次游戏后改按服务器时间"
        else:
            off = round(servertime.offset())
            text = "按服务器时间" if off == 0 else f"按服务器时间，比本机{'快' if off > 0 else '慢'} {abs(off)} 秒"
        note = label(text, 9, FAINT)
        note.setContentsMargins(12, 0, 0, 0)
        return note

    # ---- 外面的一行
    def _timer_row(self, item: str) -> FoldRow:
        row = self.timer_rows[item] = FoldRow(lambda: self._fold_timer(item))
        name = label(globalcfg.TITLES[item])
        name.setFixedWidth(NAME_WIDTH)
        when, who = self.timer_says[item] = elide_label("", 9, SUB), elide_label("", 9, SUB)
        when.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)  # 窗口窄时先省略它，鼠标停上去看全文
        who.setMaximumWidth(WHO_WIDTH)
        row.cells.addWidget(name)
        row.cells.addWidget(when, 1)
        row.cells.addSpacing(10)
        row.cells.addWidget(who)
        row.cells.addSpacing(6)
        row.cells.addWidget(row.arrow)
        row.cells.addSpacing(10)
        row.cells.addWidget(RButton("执行", lambda: self.run_global(item), "link", height=22, size=9, width=40))
        row.cells.addSpacing(10)
        row.cells.addWidget(Switch(globalcfg.section(self.store, item).get("on") is True, lambda: self._toggle_global(item)))
        return row

    def _stuck(self, item: str) -> list[tuple[dict[str, Any], int, list[str]]]:
        """选了、但该选的没选，到点不做的存档：[(账号条目, 存档, 缺什么)]。"""
        return [(acc, slot, missing) for acc, slot in timersay.slots_of(self.store, item) if (missing := self.missing_picks(item, acc, slot))]

    def _show_timers(self) -> None:
        """重写每一行外面的话，和展开着的那一项里选了谁。每项都要看：上古蛮荒、联盟贡献归谁管变了，周常、日常做不做得了也跟着变（globalcfg.covers）。"""
        for item, (when, who) in self.timer_says.items():
            if globalcfg.section(self.store, item).get("on") is not True:  # 没打开的只留名字，页面清爽
                when.setText("")
                who.setText("")
                continue
            text, bad = timersay.when(self.store, item)
            when.setText(text)
            set_fg(when, CAUTION if bad else SUB)
            found, stuck = len(timersay.slots_of(self.store, item)), len(self._stuck(item))
            who.setText(timersay.who(self.store, item) + ((f"，{stuck} 个做不了" if found > 1 else "，做不了") if stuck else ""))
            set_fg(who, CAUTION if stuck or not found else SUB)
        if self.timer_open is not None:
            self._show_inside(self.timer_open)

    # ---- 展开
    def _fold_timer(self, item: str) -> None:
        """点了一行：展开它、收起别的；已经展开就收起。"""
        old, self.timer_open = self.timer_open, None
        goals = {} if old is None else {self.timer_rows[old].fold: False}
        if old != item:
            self._fill_timer(item)
            goals[self.timer_rows[item].fold] = True
        self.folds["global"].turn(goals, self.timer_rows[item])

    def _fill_timer(self, item: str) -> None:
        """把这一项展开后的内容搭好（还没放出来）。"""
        self.timer_open = item
        self.timer_people = []
        row, loading = self.timer_rows[item], self._loading_global
        self._loading_global = True
        clear_layout(row.box)  # 里面的控件每次展开现搭：别处改过的也是新的
        self._timer_inside(row.box, item)
        self._show_inside(item)
        self._loading_global = loading

    @staticmethod
    def _part(box: QVBoxLayout, title: str, body: QWidget) -> None:
        """展开后的一段：左边灰色小标题，右边内容。"""
        line = hbox()
        name = label(title, 9, SUB)
        name.setFixedSize(NAME_WIDTH, name.sizeHint().height() if isinstance(body, NoteLabel) else 22)  # 右边是几行字：和它的第一行齐
        line.addWidget(name, 0, Qt.AlignTop)
        line.addWidget(body, 1)
        box.addLayout(line)

    def _timer_inside(self, box: QVBoxLayout, item: str) -> None:
        cfg = globalcfg.section(self.store, item)
        if item in timeplan.SESSION_TASKS:
            self._part(box, "开放", self._words(timeplan.describe(item)))
        for title, widgets in self._time_parts(item, cfg):
            line = QWidget()
            flow = FlowLayout(line, hspace=8, vspace=4)
            for w in widgets:
                flow.addWidget(w)
            self._part(box, title, line)
        self.timer_stuck, self.timer_note = FoldNote(self.folds["global"], CAUTION), self._words(timersay.NOTES.get(item, ""))
        self._part(box, "存档", self._people(item))
        if self.timer_note.text():
            self._part(box, "说明", self.timer_note)

    @staticmethod
    def _words(text: str, color: str = SUB) -> NoteLabel:
        note = NoteLabel(text, 9, color, terms=False)
        note.setMinimumHeight(22 if text else 0)
        return note

    def _time_parts(self, item: str, cfg: dict[str, Any]) -> list[tuple[str, list[QWidget]]]:
        """能改的时间设置，一段一行：(小标题, 控件)。"""
        out: list[tuple[str, list[QWidget]]] = []
        if item in (globalcfg.WEEKLY, timeplan.WORLD):
            days = QWidget()
            row = hbox(days, spacing=3)
            for chip in self._day_chips(item, cfg):
                row.addWidget(chip)
            out.append(("星期", [days]))
        if item in globalcfg.AT_ITEMS:
            # 竞猜有范围：离开输入框才保存、判断（用户 2026-12-15）
            how = "on_leave" if item == timeplan.CUP else "on_change"
            clock = self.global_clocks[item] = ClockField(**{how: lambda: self._save_global_clock(item)})
            clock.set(str(cfg.get("at")) if parse_clock(cfg.get("at")) is not None else globalcfg.DEFAULT_AT[item])
            out.append(("时间", [clock]))
        elif item == globalcfg.UNION:
            out.append(("时间", [self._minutes("开打前", unionplan.lead_of(cfg), unionplan.DEFAULT_LEAD, unionplan.LEAD_MAX, lambda text: self._save_lead(item, text))]))
        elif item in timeplan.SESSION_TASKS:
            seg = Segmented([(text, key) for key, text in timeplan.SESSIONS], timeplan.session_of(cfg) or timeplan.DEFAULT_SESSION,
                            lambda: self._save_session(item, seg.get()), seg_width=38, height=22, size=9)
            out.append(("时间", [seg, self._minutes("开场后", timeplan.delay_of(cfg), timeplan.DEFAULT_DELAY, timeplan.MAX_DELAY, lambda text: self._save_delay(item, text))]))
        if item in globalcfg.GROWTH_ITEMS:
            switch, why = Switch(cfg.get("growth") is True, lambda: self._toggle_growth(item)), label(GROWTH_TIPS.get(item, GROWTH_TIP), 9, SUB)
            why.setFixedHeight(switch.height())
            out.append(("按养成周留次数", [switch, why]))
        return out

    @staticmethod
    def _minutes(before: str, value: int, default: int, most: int, save: Any) -> QWidget:
        """“开场后 [5] 分钟”。default：清空了自动填上的分钟数；most：最多填到几。"""
        box = QWidget()
        row = hbox(box, spacing=6)
        row.addWidget(label(before, 9, SUB))
        field = Field(str(value), width=34, height=22, on_change=lambda: save(field.get()), most=most, blank=str(default))
        row.addWidget(field)
        row.addWidget(label("分钟", 9, SUB))
        return box

    def _day_chips(self, item: str, cfg: dict[str, Any]) -> list[Chip]:
        picked = set(globalcfg.weekdays(cfg))
        chips = []
        for day, day_name in enumerate(WEEKDAYS):
            chip = Chip(day_name[1:], day in picked, lambda: None, width=26, height=22, size=9)
            chip.command = lambda c=chip, d=day: self._toggle_global_day(item, c, d)
            chips.append(chip)
        return chips

    # ---- 谁来做
    def _people(self, item: str) -> QWidget:
        """每个账号一行，点存档号选 / 取消；宽窗口一行放两个账号。下面是“全选”“清空”，和做不了的原因。"""
        box = QWidget()
        col = vbox(box, spacing=4)
        accounts = list(globalcfg.users(self.store))
        if not accounts:
            col.addWidget(self._words("还没有账号"))
            return box
        wide = min(PEOPLE_WIDTH, max(measure(font(10), self.store.label(a)) for a in accounts) + 12)
        many = QWidget()
        flow = FlowLayout(many, hspace=28, vspace=2)
        for acc in accounts:
            row = SlotRow(self.store.label(acc), wide, lambda slot, a=acc: self._toggle_cell(item, a, slot))
            self.timer_people.append((acc, row))
            flow.addWidget(row)
        col.addWidget(many)
        links = hbox(spacing=16)
        links.addWidget(TextButton("全选", lambda: self._pick_all(item, True), height=22, pad=0))
        links.addWidget(TextButton("清空", lambda: self._pick_all(item, False), height=22, pad=0))
        links.addWidget(label("全选用左边账号栏上写的存档" if item not in globalcfg.WIDE_ITEMS else "", 9, FAINT))
        links.addStretch(1)
        col.addLayout(links)
        col.addWidget(self.timer_stuck)
        return box

    def _show_inside(self, item: str) -> None:
        """展开着的那一项：每个账号选了哪些存档、哪些做不了和为什么；联盟Boss另写各存档记下的开打时间。"""
        stuck = self._stuck(item)
        for acc, row in self.timer_people:
            user = acc["username"]
            row.set({n for n in SLOTS if globalcfg.ticked(self.store, item, user, n)}, {n for a, n, _ in stuck if a["username"] == user})
        why: dict[str, dict[str, list[str]]] = {}  # 原因 → 账号 → 存档号
        for acc, slot, missing in stuck:
            why.setdefault("、".join(missing), {}).setdefault(self.store.label(acc), []).append(str(slot))
        if len(why) == 1:  # 是哪些存档上面已经标成橙色，不再念一遍；原因不一样才要写清各是谁
            said = f"{next(iter(why))}，橙色的到点不做"
        else:
            said = "\n".join(f"{text}，到点不做：" + "；".join(f"{name} 存档 {'、'.join(slots)}" for name, slots in whose.items()) for text, whose in why.items())
        self.timer_stuck.put(said, jump=self._loading_global)
        if item == globalcfg.UNION:
            times = [f"{when} 开打：{'、'.join(names)}" for when, names in timersay.union_times(self.store).items()]
            self.timer_note.setText("\n".join([*times, timersay.NOTES[item]]))

    def _set_cell(self, item: str, acc: dict[str, Any], slot: int, on: bool) -> None:
        """选 / 取消一个存档（不存盘、不重画）。账号级的选上 = 开着 + 页面上选存档改成这个存档。"""
        user = acc["username"]
        got = globalcfg.entry(self.store, item, user)
        if item in globalcfg.WIDE_ITEMS:
            if on:
                got["on"] = True
                page = self._wide_cfg(acc, item)  # 和页面上“选存档”是同一处设置
                page["record"], page["multi"] = slot, False  # 开着“多存档”时按星期换存档，这里选不出来：改成固定这一个
            elif globalcfg.ticked(self.store, item, user, slot):
                got["on"] = False
        else:
            got["slots"] = sorted(({n for n in got["slots"] if isinstance(n, int)} - {slot}) | ({slot} if on else set()))

    def _toggle_cell(self, item: str, acc: dict[str, Any], slot: int) -> None:
        self._set_cell(item, acc, slot, not globalcfg.ticked(self.store, item, acc["username"], slot))
        self._people_changed(item)

    def _pick_all(self, item: str, on: bool) -> None:
        """全选：还没选的账号都选上（按存档的用账号栏上写的那个存档，账号级的用它自己选的存档），已经选了的不动；清空：全部取消。"""
        for acc in globalcfg.users(self.store):
            user = acc["username"]
            mine = [n for n in SLOTS if globalcfg.ticked(self.store, item, user, n)]
            if not on:
                for slot in mine:
                    self._set_cell(item, acc, slot, False)
            elif not mine:
                wide = item in globalcfg.WIDE_ITEMS
                self._set_cell(item, acc, globalcfg.page_record(self.store, user, item) if wide else self.acc_slots.get(self._acc_key(acc), 1), True)
        self._people_changed(item)

    def _people_changed(self, item: str) -> None:
        self._global_changed()
        if item in globalcfg.WIDE_ITEMS:  # 页面上的选存档摘要也变了
            self.refresh_summaries()

    # ---- 保存
    def _global_changed(self) -> None:
        self._settle_clocks()
        self.store.save()
        self._schedule_applied = None  # 后台定时要不要登记可能变了
        self._sync_schedule()
        self.refresh_global_status()

    def remember_clocks(self) -> None:
        """记下各按时刻定时项现在“今天会不会到点”，改设置后和它比（启动时、每次改完）。"""
        now = servertime.clock()
        self._clock_keys = {item: globalcfg.clock_key(self.store, item, now) for item in globalcfg.ITEMS}

    def _settle_clocks(self) -> None:
        """改了设置让某项今天会到点：已经过了的时间 / 已经开场过的这一场不补做（之前一打开开关、改时间框里每敲一个数字都立刻做一遍）。
        按开放时段的：先撤掉今天跳过的场次，再按新设置看（改回“这一场还没到点”就照常做）；真做过的场次不再做。"""
        now = servertime.clock()
        old = getattr(self, "_clock_keys", {})
        for item in globalcfg.ITEMS:
            key = globalcfg.clock_key(self.store, item, now)
            if old.get(item) == key:
                continue
            if item in globalcfg.CLOCK_ITEMS:
                if key[0] and key[2]:
                    globalcfg.settle(self.store, item, now)
            else:
                cfg = globalcfg.section(self.store, item)
                timeplan.unskip(item, cfg, now)
                if key[0]:
                    timeplan.settle(item, cfg, now)
        self.remember_clocks()

    def _apply_global(self, item: str, changes: dict[str, Any], typed: bool = False) -> str | None:
        """改一行的设置：规则和连带动作（清重试 / 重看、改时间）都在 globalcfg.apply，命令行 timer set 也用它。写得不对先不存。
        typed：输入框改的（时间、场次、开场后几分钟），页面正在搭建时填进去的值不算改。"""
        if typed and self._loading_global:
            return
        try:
            globalcfg.apply(self.store, item, changes)
        except ValueError as exc:
            return str(exc)
        self._global_changed()
        return None

    def _save_global_clock(self, item: str) -> None:
        if self._loading_global or item not in self.global_clocks:  # 页面搭建时填时间也会回调，那时框还没登记
            return
        at = parse_clock(self.global_clocks[item].get())
        if at is not None and globalcfg.section(self.store, item).get("at") != f"{at // 60:02d}:{at % 60:02d}":  # 没改不重存
            self._apply_global(item, {"at": self.global_clocks[item].get()}, typed=True)  # 竞猜超出范围照存，外面那行写明不执行，不悄悄挪时间（用户 2026-12-15）

    def _save_session(self, item: str, value: str) -> None:
        self._apply_global(item, {"session": value}, typed=True)

    def _save_delay(self, item: str, raw: str) -> None:
        if raw:  # 正在改、暂时空着：先不存
            self._apply_global(item, {"delay": int(raw)}, typed=True)

    def _save_lead(self, item: str, raw: str) -> None:
        if raw:
            self._apply_global(item, {"lead": int(raw)}, typed=True)

    def _toggle_global(self, item: str) -> None:
        self._apply_global(item, {"on": globalcfg.section(self.store, item).get("on") is not True})
        if globalcfg.section(self.store, item).get("on") is True and not globalcfg.targets(self.store, item) and self.timer_open != item:
            self._fold_timer(item)  # 刚打开、还没选谁来做：直接展开让你选

    def _toggle_growth(self, item: str) -> None:
        self._apply_global(item, {"growth": globalcfg.section(self.store, item).get("growth") is not True})

    def _toggle_global_day(self, item: str, chip: Chip, day: int) -> None:
        chip.set(not chip.on)
        days = (set(globalcfg.weekdays(globalcfg.section(self.store, item))) - {day}) | ({day} if chip.on else set())
        self._apply_global(item, {"weekdays": sorted(days)})

    # ---- 状态和立即执行
    def refresh_global_status(self) -> None:
        """重写各行外面的话，和卡片下面的一行说明：按养成周时今天怎么做（不联网，用已经读过的线上版本）。"""
        if not self.global_view or self.global_status is None:
            return
        self._show_timers()
        parts = [text for item in globalcfg.GROWTH_ITEMS if (text := self._growth_text(item))]
        self.global_status.put("\n".join(parts), jump=self._loading_global)

    def _growth_text(self, item: str) -> str:
        cfg = globalcfg.section(self.store, item)
        if cfg.get("on") is not True or cfg.get("growth") is not True:
            return ""
        now = servertime.now()
        live = online.known_growth_week(now)
        week = globalcfg.growth_week_of(item)
        found = state.growth_reserve(now, live=live)
        day = globalcfg.growth_day(servertime.clock()) if item == globalcfg.WEEKLY else None
        title = globalcfg.TITLES[item]
        if globalcfg.waiting_update(now, live, week):
            text = (f"{title}：翅膀光环养成周今天开始，游戏更新前到点的场次不打，次数全部留着" if item == timeplan.WORLD else
                    f"{title}：新的养成周今天开始，游戏更新后再做（早上 8 点起每 30 分钟看一次），之前相关次数全部留着")
        elif found is not None and (week is None or found[0] == week) and (keep := self._keep_text(item, found)):
            text = f"{title}：{state.GROWTH_WEEKS[found[0] - 1]}养成周快开始了，今天留 {keep}，开始那天正好攒满"
        elif day == "start":
            text = f"{title}：今天养成周开始，不管选没选今天都做一次"
        elif day == "end":
            text = f"{title}：今天是养成周最后一天，不管选没选今天都做一次，把次数用完"
        else:
            return ""
        check = cfg.get("check")
        if isinstance(check, dict) and isinstance(check.get("at"), int):
            text += f"；下次查看 {check['at'] // 60:02d}:{check['at'] % 60:02d}"
        return text

    def _keep_text(self, item: str, found: tuple[int, int]) -> str:
        """今天留哪些任务的几次：“上古蛮荒 8 次、十绝阵 4 次”。周常列它做的、留给这一周的任务（世界Boss、
        单独开着定时的上古蛮荒各有一行，不重复写）；上古蛮荒 / 世界Boss 就是它自己。没有要留的 = 空串。"""
        week, days = found
        if item != globalcfg.WEEKLY:
            ids = [item]
        else:
            own = {timeplan.WORLD} | ({globalcfg.ANCIENT} if globalcfg.armed(self.store, globalcfg.ANCIENT) else set())
            ids = [s.id for s in self.specs.values() if s.group == rules.WEEKLY and s.reserve == week and s.id not in own]
        return "、".join(f"{self.specs[t].title} {days * self.specs[t].reserve_gain} 次"
                         for t in ids if t in self.specs and self.specs[t].reserve == week)

    def run_global(self, item: str) -> None:
        """每行的“执行”：不等时间，现在就对选了的存档做一遍（有开放时间的，不在时间里任务自己会说明后结束）。"""
        if not globalcfg.targets(self.store, item):
            from ..widgets import notice
            notice(self, "提示", f"{globalcfg.TITLES[item]}还没选存档，先点开它选")
            return
        self._queue_now(item)
