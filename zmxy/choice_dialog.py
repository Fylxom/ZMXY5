"""任务的选择对话框：由 core.Choices 生成，选择结果存进 acc["options"][spec.id]。"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QScrollArea, QVBoxLayout, QWidget

from . import core, pinyin
from .read_dialog import ReadDialog
from .widgets import (SUB, WARN, Chip, Field, RButton, Segmented, Select, Switch, clear_layout, font, hbox, label, measure, notice,
                      vbox)


NO_CLEAR_WARN = 10  # 每关次数到这么多还没开“不要通关”就红字提醒


def _number_text(saved: Any, integer: bool) -> str:
    """存着的数字写回输入框：整数框不带小数点；存的不是数字就原样显示，保存时校验会提示。"""
    if saved is None:
        return ""
    if integer:
        try:
            numeric = float(saved)
            if numeric.is_integer():
                return str(int(numeric))
        except (TypeError, ValueError, OverflowError):
            pass
    return str(saved)


def _parse_number(text: str, integer: bool) -> float | None:
    """填的不是数字按没填（保存时另有校验会提示）。"""
    value = text.strip()
    if not value or (integer and not (value.isascii() and value.isdigit())):
        return None
    try:
        parsed = float(value)
    except ValueError:
        return None
    return int(parsed) if integer else parsed


def _typed(text: str, integer: bool) -> Any:
    """保存时数字框里的值：读得懂就是数，读不懂的原样留着文字，交给 Choices.validate 报错（不悄悄当成没填）。"""
    parsed = _parse_number(text, integer)
    return text if text and parsed is None else parsed


class ChoiceDialog(ReadDialog):
    """多选对话框：搜索 + 可滚动方块网格。选择结果存进 acc["options"][spec.id]。"""

    CELL_W = 112 + 8  # 方块 + 间距

    def __init__(self, master: QWidget, spec: core.TaskSpec, login: dict[str, Any], slot: int, cfg: dict[str, Any] | None = None) -> None:
        ch = spec.choices
        assert ch is not None
        where = "" if cfg is not None else f"存档 {slot} · "
        action = "刷新" if spec.id == "tongtian_escort" else ch.button
        super().__init__(master, f"{spec.title} · {where}{action}", (22, 16, 22, 16), login, slot)
        acc = cfg if cfg is not None else master.store.save_cfg(login, slot)  # 该存档自己的设置（选项、角色信息）；账号级任务由调用方给（选项各存档通用）
        self.spec, self.ch, self.acc, self.saved = spec, ch, acc, False
        self.chip_h = 46 if ch.extra else 34  # 有附加按钮的（世界Boss 估伤）方块下面要多写一行小字
        self.cell_h = self.chip_h + 8
        saved = acc.get("options", {}).get(spec.id, {})
        self._saved = saved
        self.grid_on = ch.items is not None
        self._grid_pick_tokens: dict[str, tuple[str, Any]] = {}
        self._grid_pick_items: list[tuple[str, str]] = []
        for pk in ch.picks:
            if pk.in_grid:
                for value, name in pk.items(acc):
                    token = f"__pick__:{pk.key}:{value!r}"
                    self._grid_pick_tokens[token] = (pk.key, value)
                    self._grid_pick_items.append((token, f"{pk.label}·{name}"))
        self.items = self._visible_items() if self.grid_on else []
        self.picked = self._saved_picks(saved)
        self.shown: list[Any] = []
        self.chips: dict[Any, Chip] = {}
        self.pick_vars: dict[str, Callable[[], Any]] = {}
        self.num_vars: dict[str, tuple[Field, core.Pick]] = {}
        self._build_search_bar()
        self._build_grid()
        self._build_extras()
        self._build_footer(saved)
        if self.grid_on:
            self.layout_chips()

    def _visible_items(self) -> list[tuple[Any, str]]:
        gate = self.ch.available
        profile = self.acc.get("profile") or {}
        base = self.ch.toggle_items(self._toggle_state()) if self.ch.toggle_items else self.ch.items()
        return [(v, name) for v, name in base + self._grid_pick_items
                if gate is None or gate(self._grid_pick_tokens.get(v, (None, v))[1], profile)]

    def _toggle_state(self) -> dict[str, bool]:
        """各开关现在开没开；开关还没建好（构造途中）按存着的 / 默认值。"""
        if hasattr(self, "toggles"):
            return {k: sw.get() for k, sw in self.toggles.items()}
        defaults = dict(self.ch.toggle_defaults)
        return {k: bool(self._saved.get(k, defaults.get(k, False))) for k, _ in self.ch.toggles}

    def _alias(self, values: Any, known: set[Any]) -> set[Any]:
        """已选的值换到当前网格：在网格里的留着，不在的用 toggle_alias 换成对应的，换不了的丢掉。"""
        out = set()
        for v in values:
            if v not in known and self.ch.toggle_alias is not None:
                v = self.ch.toggle_alias(v)
            if v in known:
                out.add(v)
        return out

    def _saved_picks(self, saved: dict[str, Any]) -> set[Any]:
        known = {v for v, _ in self.items}
        picked = self._alias(saved.get(self.ch.option, ()), known)
        for token, (key, value) in self._grid_pick_tokens.items():
            old = saved.get(key, ())
            old = (old,) if isinstance(old, (str, int)) else old
            if value in (old or ()) and token in known:
                picked.add(token)
        if self.ch.limit and len(picked) > self.ch.limit:  # 存着的比现在允许的多（上限改小了）：清空，重新选
            return set()
        return picked

    # ---- 界面
    def _build_search_bar(self) -> None:
        """搜索框、全部/已选、正序/倒序、清空/全选；没有方块网格的对话框不显示这一行。"""
        if not self.grid_on:
            return
        self.query = Field(width=150, on_change=self.layout_chips)
        self.view = Segmented([("全部", "all"), ("已选", "picked")], "all", self.layout_chips, seg_width=48, height=28, size=9)
        self.order = Segmented([("正序", "asc"), ("倒序", "desc")], "asc", self.layout_chips, seg_width=48, height=28, size=9)
        bar = hbox()
        bar.addWidget(label("搜索", 9, SUB))
        bar.addSpacing(8)
        bar.addWidget(self.query)
        bar.addSpacing(10)
        bar.addWidget(self.view)
        bar.addSpacing(6)
        bar.addWidget(self.order)
        bar.addStretch(1)
        for text, cmd in (("全选", self.select_all), ("清空", self.clear)):
            if self.ch.limit and text == "全选":
                continue  # 单选时没有全选
            bar.addWidget(RButton(text, cmd, "ghost", height=28, size=9))
            bar.addSpacing(4)
        self.body.addLayout(bar)

    def _build_grid(self) -> None:
        """可滚动的方块网格（每个可选项一个 Chip）。"""
        ch = self.ch
        self.top_box = vbox()  # 搜索栏下面、材料网格上方的附加选择（如通天河的船只）
        self.body.addLayout(self.top_box)
        if not self.grid_on:
            return
        self.area = QScrollArea()
        self.area.setFrameShape(QFrame.NoFrame)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.area.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)  # 内容没超出时不显示滚动条（宽度已经留好）
        rows = max(1, -(-len(self.items) // ch.cols))
        self.area.setFixedSize(ch.cols * self.CELL_W + 6 + 8, min(380, rows * self.cell_h))  # 内容少时收缩，内容多时最多保留滚动区高度
        self.inner = QWidget()
        self.area.setWidget(self.inner)
        if ch.caption:
            self.body.addSpacing(12)
            self.body.addWidget(label(ch.caption, 9, SUB))
        self.body.addSpacing(5 if ch.caption else 12)
        self.body.addWidget(self.area)
        for value, name in self.items:
            self.chips[value] = self._chip(value, name)

    def _chip(self, value: Any, name: str) -> Chip:
        chip = Chip(name, value in self.picked, lambda v=value: self.toggle(v), height=self.chip_h)
        chip.setParent(self.inner)
        return chip

    def _build_extras(self) -> None:
        """网格下面：下拉/数字选择、超限提示、说明文字、“读取”按钮和读取状态。"""
        ch = self.ch
        self.under = label("", 9, SUB)  # 网格正下方的一行说明（annotate 写小字时一起给）
        self.under.hide()
        self.body.addWidget(self.under)
        self.pick_box = vbox()
        self.body.addLayout(self.pick_box)
        self.warn = label("", 9, WARN)  # 选项超限时的提示
        self.warn.hide()
        self.body.addWidget(self.warn)
        if ch.note:
            self.body.addSpacing(12)
            note = label(ch.note, 9, SUB)
            note.setWordWrap(True)
            note.setFixedWidth(480 if self.grid_on else 330)
            self.body.addWidget(note)
        self.status = label("", 9, SUB)
        self._fill_picks()
        if ch.load:
            self.body.addSpacing(14)
            bar = hbox()
            self.btn_load = RButton("读取", self.load, "side", height=26, size=9, width=60)
            bar.addWidget(self.btn_load)
            bar.addSpacing(10)
            bar.addWidget(self.status, 1)
            self.body.addLayout(bar)
        else:
            self.status.hide()
            self.body.addWidget(self.status)

    def _build_footer(self, saved: dict[str, Any]) -> None:
        """档位、附加按钮、次数框、开关，和最下面的已选数量 / 完成 / 取消。"""
        self._build_mode_row(saved)
        self._build_action_row()
        self._build_times_row(saved)
        self.count = label("", 10, SUB)
        done = self.buttons("完成", self.save, top=16)
        done.insertWidget(0, self.count)

    def _action_button(self, text: str, method: str) -> RButton:
        return RButton(text, lambda: getattr(self.app, method)(self), "side", height=26, size=9, width=60)

    def _build_mode_row(self, saved: dict[str, Any]) -> None:
        ch, modes = self.ch, self.spec.modes
        self.mode: Segmented | None = None
        if not (ch.mode_inside and modes) and not ch.extra:
            return
        self.body.addSpacing(14)
        row = hbox()
        if ch.mode_inside and modes:
            known = [v for v, _ in modes]
            start = saved.get("mode") if saved.get("mode") in known else self.spec.default_mode
            self.mode = Segmented([(text, value) for value, text in modes], start, seg_width=44, height=26, size=9)
            row.addWidget(label("档位", 9, SUB))
            row.addSpacing(10)
            row.addWidget(self.mode)
        row.addStretch(1)
        if ch.extra:
            row.addWidget(self._action_button(*ch.extra))
        self.body.addLayout(row)

    def _build_action_row(self) -> None:
        if not self.ch.actions:
            return
        self.body.addSpacing(10)
        row = hbox()
        for text, method in self.ch.actions:
            row.addWidget(self._action_button(text, method))
            row.addSpacing(6)
        row.addStretch(1)
        self.body.addLayout(row)

    def _times_label(self) -> str:
        return self.ch.times_label()

    def _build_times_row(self, saved: dict[str, Any]) -> None:
        ch = self.ch
        times = saved.get("times", ch.times_default)
        self.times = Field(str(times) if times else "", width=64, on_change=self._check_no_clear)
        defaults = dict(ch.toggle_defaults)
        self.toggles = {key: Switch(bool(saved.get(key, defaults.get(key, False))), self._toggled) for key, _ in ch.toggles}
        self.no_clear_warn = label("", 9, WARN)  # 每关次数多、没开“不要通关”：红字提醒
        if not ch.times and not ch.toggles:
            return
        self.body.addSpacing(14)
        row = hbox()
        if ch.times:
            row.addWidget(label(self._times_label(), 9, SUB))
            row.addSpacing(10)
            row.addWidget(self.times)
            if "no_clear" in self.toggles:
                row.addSpacing(8)
                row.addWidget(self.no_clear_warn)
        if not ch.toggles_left:
            row.addStretch(1)
        for key, text in ch.toggles:
            if ch.toggles_left:
                row.addWidget(self.toggles[key])
                row.addSpacing(10)
                row.addWidget(label(text))
                row.addSpacing(16)
            else:
                row.addSpacing(16)
                row.addWidget(label(text))
                row.addSpacing(10)
                row.addWidget(self.toggles[key])
        if ch.toggles_left:
            row.addStretch(1)
        self.body.addLayout(row)
        self._check_no_clear()

    def _toggled(self) -> None:
        self._check_no_clear()
        if self.ch.toggle_items is not None:
            self._regrid()

    def _regrid(self) -> None:
        """开关变了、网格内容跟着变（toggle_items）：重建方块，已选的换到新网格里对应的值。"""
        if not self.grid_on:
            return
        self.items = self._visible_items()
        self.picked = self._alias(self.picked, {v for v, _ in self.items})
        for chip in self.chips.values():
            chip.hide()  # 先 hide：刚建的方块还没真正显示就拆，会变成桌面上的独立小窗口（见 widgets.clear_layout）
            chip.setParent(None)
            chip.deleteLater()
        self.chips = {v: self._chip(v, name) for v, name in self.items}
        rows = max(1, -(-len(self.items) // self.ch.cols))
        self.area.setFixedHeight(min(380, rows * self.cell_h))
        self.layout_chips()

    def _check_no_clear(self) -> None:
        """有“不要通关”开关的（主线、隐藏）：每关次数 ≥ NO_CLEAR_WARN 而开关没开，次数框旁红字提醒。"""
        if not hasattr(self, "no_clear_warn"):  # 构造途中（开关还没建好）先不管，建好后补一次
            return
        sw = self.toggles.get("no_clear")
        text = self.times.get().strip()
        many = text.isascii() and text.isdigit() and int(text) >= NO_CLEAR_WARN
        self.no_clear_warn.setText("大量刷图时建议打开“不要通关”" if sw is not None and many and not sw.get() else "")

    # ---- 提示
    def annotate(self, notes: dict[int, str], status: str = "", under: str = "") -> None:
        """在各方块的名字下面写一行小字（没给的清掉），网格正下方写一行说明，状态那里写一句。"""
        for v, chip in self.chips.items():
            chip.note(notes.get(v, ""))
        self.under.setText(under)
        self.under.setVisible(bool(under))
        self._status(status)

    def _warn(self, text: str) -> None:
        self.warn.setText(text)
        self.warn.setVisible(bool(text))

    def _status(self, text: str) -> None:
        self.status.setText(text)
        self.status.setVisible(bool(text) or bool(self.ch.load))

    # ---- 方块网格
    def _refill_items(self) -> None:
        """“读取”之后角色信息变了：按新的 profile 重新过滤网格（已选的但被滤掉的丢弃）。"""
        if not self.grid_on or self.ch.available is None:
            return
        self.items = self._visible_items()
        self.picked &= {v for v, _ in self.items}
        for chip in self.chips.values():
            chip.hide()  # 先 hide：刚建的方块还没真正显示就拆，会变成桌面上的独立小窗口（见 widgets.clear_layout）
            chip.setParent(None)
            chip.deleteLater()
        self.chips = {v: self._chip(v, name) for v, name in self.items}
        self.layout_chips()

    def layout_chips(self) -> None:
        if not self.grid_on:
            return
        q, only = self.query.get(), self.view.get() == "picked"
        ordered = self.items if self.order.get() == "asc" else self.items[::-1]
        self.shown = [v for v, name in ordered if pinyin.matches(q, name, v) and (not only or v in self.picked)]
        for chip in self.chips.values():
            chip.hide()
        cols = self.ch.cols
        for i, v in enumerate(self.shown):
            self.chips[v].move((i % cols) * self.CELL_W, (i // cols) * self.cell_h)
            self.chips[v].show()
        self.inner.setFixedSize(cols * self.CELL_W, max(1, -(-len(self.shown) // cols) * self.cell_h))
        self.area.verticalScrollBar().setValue(0)
        self._count()

    def _count(self) -> None:
        self.count.setText(f"已选 {len(self.picked)} / {self.ch.limit or len(self.items)}" if self.grid_on and self.ch.limit != 1 else "")  # 单选时不显示"已选 n / 总数"

    def _apply(self, picked: set[int]) -> None:
        self.picked = picked
        for v, chip in self.chips.items():
            chip.set(v in picked)
        self._count()

    def toggle(self, v: int) -> None:
        if self.ch.limit == 1:  # 单选：点另一个就替换，再点已选的取消
            self._apply(set() if v in self.picked else {v})
        elif self.ch.limit and v not in self.picked and len(self.picked) >= self.ch.limit:
            self._apply(self.picked)  # 把方块恢复成未选
            self._status(f"最多选 {self.ch.limit} 个")
        else:
            self._apply(self.picked ^ {v})

    def select_all(self) -> None:
        self._apply(self.picked | set(self.shown))

    def clear(self) -> None:
        self._apply(self.picked - set(self.shown))

    # ---- 读取
    def _load_busy(self, busy: bool) -> None:
        self.btn_load.set_enabled(not busy)

    def _read_profile(self, info: Any) -> Any:
        return self.ch.load(info)

    def _loaded(self, value: Any) -> None:
        current = {key: v for key, get in self.pick_vars.items() if (v := get())}  # 保留当前已选（空的不覆盖已保存的）
        self.acc.setdefault("profile", {}).update(value)
        self.app.store.save()
        self._fill_picks(current)
        self._refill_items()
        counts = [len(pk.items(self.acc)) for pk in self.ch.picks]
        self._status("已读取：" + "，".join(f"{pk.label} {n} 项" for pk, n in zip(self.ch.picks, counts)))

    # ---- 附加选择
    def _fill_picks(self, current: dict[str, Any] | None = None) -> None:
        clear_layout(self.top_box)
        clear_layout(self.pick_box)
        self.pick_vars.clear()
        self.num_vars = {}
        for pk in self.ch.picks:
            if not pk.in_grid:
                self._build_pick(self.top_box if pk.top else self.pick_box, pk, current or {})

    def _build_pick(self, box: QVBoxLayout, pk: core.Pick, current: dict[str, Any]) -> None:
        """网格下面的一行附加选择：文字框、数字框、单选 = 下拉框，多选 = 方块。"""
        saved = current.get(pk.key, self.acc.get("options", {}).get(self.spec.id, {}).get(pk.key))
        if pk.text:
            self._text_pick(box, pk, saved)
        elif pk.number:
            self._number_pick(box, pk, saved)
        elif pk.single:
            self._single_pick(box, pk, saved)
        else:
            self._multi_pick(box, pk, saved)

    @staticmethod
    def _field_row(box: QVBoxLayout, pk: core.Pick, field: Field, hint: str = "") -> None:
        box.addSpacing(10)
        row = hbox()
        row.addWidget(label(pk.label))
        row.addSpacing(10)
        row.addWidget(field)
        if hint:
            row.addSpacing(10)
            row.addWidget(label(hint, 9, SUB))
        row.addStretch(1)
        box.addLayout(row)

    def _text_pick(self, box: QVBoxLayout, pk: core.Pick, saved: Any) -> None:
        field = Field("" if saved in (None, "") else str(saved), width=280)
        self.pick_vars[pk.key] = lambda: field.get().strip() or None
        self._field_row(box, pk, field)

    def _number_pick(self, box: QVBoxLayout, pk: core.Pick, saved: Any) -> None:
        field = Field(_number_text(saved, pk.integer), width=80)
        self.num_vars[pk.key] = (field, pk)
        self.pick_vars[pk.key] = lambda: _parse_number(field.get(), pk.integer)
        self._field_row(box, pk, field, f"{pk.number[0]:g}–{pk.number[1]:g}")

    def _single_pick(self, box: QVBoxLayout, pk: core.Pick, saved: Any) -> None:
        items = pk.items(self.acc)
        names = (["无"] if pk.blank else []) + [name for _, name in items]
        values = ([None] if pk.blank else []) + [v for v, _ in items]
        box.addSpacing(10)
        row = hbox()
        short = [k for k in self.ch.picks if k.single and measure(font(10), k.label) <= 110]
        if pk in short:  # 短标签：标签在左、控件在右，各行的控件左边对齐
            tag = label(pk.label)
            tag.setFixedSize(max(measure(font(10), k.label) for k in short) + 18, 32)
            row.addWidget(tag)
        else:
            box.addSpacing(4)
            box.addWidget(label(pk.label, 9, SUB))
            box.addSpacing(5)
        row.addWidget(self._single_widget(pk, names, values, saved))
        row.addStretch(1)
        box.addLayout(row)
        if not items:
            box.addSpacing(6)
            box.addWidget(label("还没有读取到列表：点下方“读取”", 9, SUB))

    def _single_widget(self, pk: core.Pick, names: list[str], values: list[Any], saved: Any) -> Select | Segmented:
        if not names:  # 还没读到列表、又不允许“无”：放一个空的下拉占位
            self.pick_vars[pk.key] = lambda: None
            return Select([], "", width=280)
        start = saved if saved in values else pk.default if pk.default in values else values[0]
        first = names[values.index(start)]
        if not pk.blank and 2 <= len(names) <= 8 and all(len(n) <= 2 for n in names):  # 几个很短的固定选项：直接点选
            widget: Select | Segmented = self._capped_segments(names, first)
        else:
            widget = Select(names, first, width=280)
        self.pick_vars[pk.key] = lambda: values[names.index(widget.get())] if widget.get() in names else None
        return widget

    def _capped_segments(self, names: list[str], first: str) -> Segmented:
        """点选的次数：几行加起来超了 pick_total 就退回原来的值。"""
        last = first

        def changed() -> None:
            nonlocal last
            if self._over_total():
                widget.set(last)
            else:
                last = widget.get()
                self._warn("")

        widget = Segmented([(n, n) for n in names], first, changed, seg_width=40, height=30)
        return widget

    def _over_total(self) -> bool:
        over = self.ch.over_total({key: get() for key, get in self.pick_vars.items()})
        if over:
            self._warn(over)
        return bool(over)

    def _multi_pick(self, box: QVBoxLayout, pk: core.Pick, saved: Any) -> None:
        items = pk.items(self.acc)
        box.addSpacing(14)
        box.addWidget(label(pk.label, 9, SUB))
        box.addSpacing(5)
        known = {x for x, _ in items}
        picked = {v for v in (saved or ()) if v in known}
        chips: dict[Any, Chip] = {}
        line = hbox(spacing=8 if pk.top else 6)  # 上方一行与网格同间距，方块才能上下对齐

        def flip(v: Any) -> None:
            picked.symmetric_difference_update({v})
            chips[v].set(v in picked)

        for v, name in items:
            chips[v] = Chip(name, v in picked, lambda v=v: flip(v), **({} if pk.top else {"width": 84, "height": 30}))
            line.addWidget(chips[v])
        line.addStretch(1)
        box.addLayout(line)
        self.pick_vars[pk.key] = lambda: [v for v, _ in items if v in picked]

    # ---- 保存
    def _grid_entry(self) -> dict[str, Any]:
        entry = {self.ch.option: [v for v, _ in self.items if v in self.picked and v not in self._grid_pick_tokens]}
        for pk in self.ch.picks:
            if pk.in_grid:
                entry[pk.key] = [value for token, (key, value) in self._grid_pick_tokens.items() if key == pk.key and token in self.picked]
        return entry

    def save(self) -> None:
        times = self.times.get().strip()
        saved_opts = self.acc.get("options", {}).get(self.spec.id, {})
        entry = self._grid_entry() if self.grid_on else {}
        if self.ch.times:
            entry["times"] = (int(times) if times.isascii() and times.isdigit() else times) if times else 0  # 0 = 留空 = 不执行
        elif "times" in saved_opts:  # 次数在任务行上的输入框里（周常页），别丢
            entry["times"] = saved_opts["times"]
        entry.update({key: sw.get() for key, sw in self.toggles.items()})
        entry.update({key: get() for key, get in self.pick_vars.items()})
        entry.update({key: _typed(field.get().strip(), pk.integer) for key, (field, pk) in self.num_vars.items()})
        error = self.ch.validate(entry, self.acc)  # 规则和命令行 set / run 是同一份（taskdef.Choices.validate）
        if error:
            if self.ch.over_total(entry):
                self._warn(error)
            else:
                notice(self, "提示", error)
            return
        for key in ("mode", "filters"):  # 行上点按选的模式、宠物捕捉的筛选不在对话框里，别丢
            if key in saved_opts:
                entry[key] = saved_opts[key]
        if self.mode is not None:
            entry["mode"] = self.mode.get()
        self.acc.setdefault("options", {})[self.spec.id] = entry
        self.saved = True
        self.accept()
