"""法宝页：先选一件，再用两个开关定成长值、祝福的筛选条件。"""

from __future__ import annotations

from copy import deepcopy
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QVBoxLayout, QWidget

from ..tasks import refine
from ..widgets import SUB, Chip, Field, Segmented, Select, Switch, hbox, label, vbox
from .page import ReadPage, row_tag

if TYPE_CHECKING:
    from . import RefineDialog

# 免费洗炼成长值和祝福一起重洗，所以只能“洗到满足条件就停”
FABAO_H = 28 + 10 + 20 + 4 + 20 + 14 + 28 + 14 + 28 + 10 + 30 + 10 + 30 + 6  # 选法宝、当前属性和范围、筛选条件：开关怎么拨窗口都一样高


def fabao_key(pick: Any) -> str | None:
    """进阶会改变阶数 id，以 entityId 作为选择和筛选配置的稳定键。"""
    if not isinstance(pick, dict) or pick.get("entity") is None:
        return None
    return str(pick.get("entity"))


def _ref(fabao: dict[str, Any]) -> dict[str, Any]:
    return {"entity": fabao.get("entity"), "id": fabao.get("id")}


def _same(fabao: dict[str, Any], pick: dict[str, Any]) -> bool:
    return str(fabao.get("entity")) == str(pick.get("entity"))


def _owner_of(fabao: dict[str, Any]) -> int | None:
    return refine.state.num(fabao.get("index"))


def _filters(saved: dict[str, Any]) -> dict[str, Any]:
    return {"growth_on": bool(saved.get("growth_on")), "growth": str(saved.get("growth") or ""),
            "wish_on": bool(saved.get("wish_on")), "wish_num": refine.state.num(saved.get("wish_num")) or 1,
            "wish": sorted({b for b in saved.get("wish") or () if b in dict(refine.BEASTS)})}


def _growth_ok(text: str) -> bool:
    try:
        return not text or float(text) > 0
    except ValueError:
        return False


class FabaoPage(ReadPage):
    PROFILE_KEY = "fabaos"
    NOTE = ("每天自动用完免费次数（VIP 4 起 1 次、5 起 2 次），不耗洗炼石。\n"
            "\n"
            "· 成长值和祝福是一起重洗的，洗出来直接覆盖，不能只洗一样\n"
            "· 打开的条件全都满足就不再洗，“自动洗练”变红提醒你；有一项没满足就接着洗，满足的那一项也会一起洗掉\n"
            "· 祝福可以多选几个：目标 3 个、选了 4 个，洗到其中 3 个就停\n"
            "· 每件法宝的条件分开记")

    def __init__(self, dlg: RefineDialog, col: QVBoxLayout, key: str, opt: dict[str, Any]) -> None:
        super().__init__(dlg)
        self.owner: int | None = None  # 现在列着哪个角色的法宝：0 = 1P，1 = 2P
        self.role_picks: dict[int, dict[str, Any]] = {}  # 切换 1P / 2P 时分别记住选中的法宝
        self.choices: dict[str, dict[str, Any]] = {}  # 下拉里的文字 → 法宝
        initial = self._restore(opt)
        self.wish = set(initial.get("wish") or ())
        self.wish_num = refine.state.num(initial.get("wish_num")) or 1
        self.box = QWidget()
        rows = vbox(self.box)
        self._build_bar(rows)
        self.filters = QWidget()  # 选了法宝才显示：条件是按件记的，没有法宝就没东西可设
        inner = vbox(self.filters)
        self._build_hints(inner)
        self._build_growth(inner, initial)
        self._build_wish(inner, initial)
        rows.addWidget(self.filters)
        rows.addStretch(1)
        col.addWidget(self.box)
        self.fill()

    def _restore(self, opt: dict[str, Any]) -> dict[str, Any]:
        """读出存着的选择和各件法宝的筛选条件，返回打开时显示的那份条件。"""
        self.pick: dict[str, Any] = dict(opt["pick"]) if isinstance(opt.get("pick"), dict) else {}  # 要洗的那一件 {"entity", "id"}
        self.settings: dict[str, dict[str, Any]] = {}  # entityId → 这一件的筛选条件
        self.setting_picks: dict[str, dict[str, Any]] = {}  # entityId → {"entity", "id"}，存盘时和条件写在一起
        for saved in opt.get("per_pick") or ():
            key = fabao_key(saved)
            if key:
                self.settings[key] = _filters(saved)
                self.setting_picks[key] = _ref(saved)
        picked = fabao_key(self.pick)
        self.active = picked if picked in self.settings else None  # 现在界面上显示的是哪一件的条件
        return self.settings.get(picked) or _filters({})

    def _build_bar(self, rows: QVBoxLayout) -> None:
        bar = hbox()
        bar.addWidget(self.btn_load)
        bar.addSpacing(10)
        self.picker = QWidget()  # 读到法宝才显示
        pick = hbox(self.picker, spacing=8)
        self.owner_select = Select(["1P", "2P"], "", width=76, height=28, command=self._pick_owner)
        pick.addWidget(self.owner_select)
        self.select = Select([], "", width=210, height=28, command=self._pick_fabao)  # 先选角色，再选该角色的法宝
        pick.addWidget(self.select)
        bar.addWidget(self.picker)
        bar.addSpacing(10)
        bar.addWidget(self.status, 1)
        rows.addLayout(bar)

    def _build_hints(self, rows: QVBoxLayout) -> None:
        """选中那一件现在的成长值、祝福，和能刷到的范围。"""
        rows.addSpacing(10)
        self.growth_hint = label("", 9, SUB)
        self.growth_hint.setFixedHeight(20)
        rows.addWidget(self.growth_hint)
        rows.addSpacing(4)
        self.wish_hint = label("", 9, SUB)
        self.wish_hint.setFixedHeight(20)
        rows.addWidget(self.wish_hint)
        rows.addSpacing(14)

    def _build_growth(self, rows: QVBoxLayout, initial: dict[str, Any]) -> None:
        line = hbox()
        line.addStrut(28)
        line.addWidget(row_tag("成长值筛选"))
        self.growth_on = Switch(bool(initial.get("growth_on")), self._show_filters)
        line.addWidget(self.growth_on)
        line.addSpacing(20)
        self.growth_row = QWidget()
        inner = hbox(self.growth_row)
        inner.addWidget(label("成长值 ≥"))
        inner.addSpacing(8)
        self.growth = Field(str(initial.get("growth") or ""), width=70, height=28, digits=8, point=True)
        self.growth.setAlignment(Qt.AlignCenter)
        inner.addWidget(self.growth)
        inner.addStretch(1)
        line.addWidget(self.growth_row)
        line.addStretch(1)
        rows.addLayout(line)
        rows.addSpacing(14)

    def _build_wish(self, rows: QVBoxLayout, initial: dict[str, Any]) -> None:
        line = hbox()
        line.addStrut(28)
        line.addWidget(row_tag("祝福筛选"))
        self.wish_on = Switch(bool(initial.get("wish_on")), self._show_filters)
        line.addWidget(self.wish_on)
        line.addStretch(1)
        rows.addLayout(line)
        self.wish_box = QWidget()
        detail = vbox(self.wish_box)
        detail.addSpacing(10)
        num = hbox()
        num.addWidget(row_tag("目标祝福数"))
        self.wish_nums = Segmented([("1", "1")], "1", self._pick_wish_num, seg_width=44)
        num.addWidget(self.wish_nums)
        num.addSpacing(10)
        num.addWidget(label("候选祝福中至少命中几个", 9, SUB))
        num.addStretch(1)
        detail.addLayout(num)
        detail.addSpacing(10)
        need = hbox()
        need.addWidget(row_tag("候选祝福"))
        self.wish_chips: dict[int, Chip] = {}
        for b, name in refine.BEASTS:
            self.wish_chips[b] = Chip(name, b in self.wish, lambda b=b: self._flip_wish(b), width=70, height=30)
            need.addWidget(self.wish_chips[b])
            need.addSpacing(6)
        need.addSpacing(4)
        self.wish_count = label("", 9, SUB)
        need.addWidget(self.wish_count)
        need.addStretch(1)
        detail.addLayout(need)
        rows.addWidget(self.wish_box)

    def _fabaos(self) -> list[dict[str, Any]]:
        """读到的这个存档的法宝（表里认得的）。"""
        have = self._profile_list()
        return [f for f in have if isinstance(f, dict) and refine.fabao_caps(f.get("id"))] if isinstance(have, list) else []

    def _fabao(self) -> dict[str, Any] | None:
        """下拉里选中的那件法宝。"""
        return self.choices.get(self.select.get())

    @staticmethod
    def _label(f: dict[str, Any]) -> str:
        row = refine.state.row("Magicweapon", f.get("id")) or {}
        order = refine.state.num(row.get("order"))
        tier = f"{order}阶" if order else "阶数未读取"
        return f"{f.get('name') or f.get('id')}\t{tier} · {'装备' if f.get('worn') else '背包'}"

    def _numbered(self, items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """下拉里的文字 → 法宝；同角色同名多件加序号。"""
        bases = [self._label(f) for f in items]
        counts: dict[str, int] = {}
        out = {}
        for f, base in zip(items, bases):
            counts[base] = counts.get(base, 0) + 1
            main, _, sub = base.partition("\t")
            out[f"{main} ({counts[base]})\t{sub}" if bases.count(base) > 1 else base] = f
        return out

    def fill(self) -> None:
        """打开 / 读取之后：按 1P / 2P 列出法宝，并优先恢复原来选中的实体。"""
        items = self._fabaos()
        current = self._fabao()
        if current:
            self.role_picks[self.owner] = _ref(current)
        self.role_picks = {owner: pick for owner, pick in self.role_picks.items()
                           if any(_owner_of(f) == owner and _same(f, pick) for f in items)}
        for f in items:
            owner = _owner_of(f)
            if owner in (0, 1) and _same(f, self.pick):
                self.role_picks[owner] = _ref(f)
        owners = sorted({_owner_of(f) for f in items} & {0, 1})
        picked = next((f for f in items if _same(f, self.pick)), None)
        owner = _owner_of(picked) if picked else self.owner
        if owner not in (0, 1):
            owner = owners[0] if owners else 0
        self.owner_select.set(f"{owner + 1}P")
        self.choices = {}  # 不让旧角色下拉里的同名法宝被认作当前角色的选择
        self._pick_owner()

    def _pick_owner(self) -> None:
        """角色下拉改变后，显示该角色的法宝并恢复其上次选中的实体。"""
        old = self._fabao()
        if old:
            self.role_picks[self.owner] = _ref(old)
        owner = self.owner_select.names.index(self.owner_select.get())
        all_items = self._fabaos()
        items = [f for f in all_items if _owner_of(f) == owner]
        self.choices = self._numbered(items)
        pick = self.role_picks.get(owner, {})
        selected = next((f for f in items if _same(f, pick)), next(iter(items), None))
        self.select.names = list(self.choices)
        self.select.set(next((text for text, f in self.choices.items() if f is selected), ""))
        self.select.setVisible(bool(items))
        self.picker.setVisible(bool(all_items))
        self.owner = owner
        self._pick_fabao()
        self.status.setText(self._owner_status(all_items))

    def _owner_status(self, items: list[dict[str, Any]]) -> str:
        total = len(items)
        counts = [sum(_owner_of(f) == i for f in items) for i in (0, 1)]
        unreadable = total - sum(counts)
        if not total:
            return "这个存档没有法宝" if self._was_read() else "点“读取”看这个存档有哪些法宝"
        if unreadable == total:
            return f"读到 {total} 件法宝，但未识别所属角色"
        owner = self.owner
        if counts[owner]:
            status = f"当前 {owner + 1}P {counts[owner]} 件 · 本存档共 {total} 件"
        else:
            other = 1 - owner
            status = f"{owner + 1}P 暂无法宝 · {other + 1}P {counts[other]} 件"
        return status + (f" · 未识别 {unreadable} 件" if unreadable else "")

    def _pick_fabao(self) -> None:
        """换了法宝：当前成长、祝福和可刷范围常驻显示，筛选的祝福数量上限跟着换。"""
        f = self._fabao()
        self._stash()
        if f:
            self._switch_to(f)
        elif self._was_read():
            self.active = None
            self._apply_filters({"wish_num": 1})
            self._enable_filters(False)
        else:
            self._enable_filters(bool(self.active))
        caps = refine.fabao_caps(f.get("id")) if f else None
        most = caps[2] if caps else len(refine.BEASTS)
        self.wish_num = min(max(self.wish_num, 1), most)
        self.wish_nums.set_options([(str(n), str(n)) for n in range(1, most + 1)])
        self.wish_nums.set(str(self.wish_num))
        self._show_hints(f, caps, most)
        self._trim_wish()
        self._show_filters()

    def _switch_to(self, f: dict[str, Any]) -> None:
        """界面换成这一件的筛选条件；没设过的显示空条件。"""
        key = fabao_key(f)
        if key and key != self.active:
            self._apply_filters(self.settings.get(key) or {"wish_num": 1})
        if key:
            self.active = key
            self.setting_picks[key] = _ref(f)
        self.pick = _ref(f)
        self._enable_filters(True)

    def _show_hints(self, f: dict[str, Any] | None, caps: tuple[float, float, int] | None, most: int) -> None:
        if not (f and caps):
            self.growth_hint.hide()
            self.wish_hint.hide()
            return
        self.growth_hint.show()
        self.wish_hint.show()
        now = f.get("growth")
        growth = f"{now:g}" if isinstance(now, (int, float)) else "未读取"
        beasts = f.get("wish")
        wish = (('、'.join(n for b, n in refine.BEASTS if b in beasts) or "无")
                if isinstance(beasts, list) and all(b in dict(refine.BEASTS) for b in beasts) else "未读取")
        self.growth_hint.setText(f"当前成长值：{growth}    可刷成长值范围：{caps[0]:g} ~ {caps[1]:g}")
        self.wish_hint.setText(f"当前祝福：{wish}    最多可刷 {most} 个祝福")

    def _read_filters(self) -> dict[str, Any]:
        return {"growth_on": self.growth_on.get(), "growth": self.growth.get().strip(),
                "wish_on": self.wish_on.get(), "wish_num": self.wish_num, "wish": sorted(self.wish)}

    def _stash(self) -> None:
        if self.active:
            self.settings[self.active] = self._read_filters()

    def _apply_filters(self, saved: dict[str, Any]) -> None:
        state = _filters(saved)
        self.growth_on.set(state["growth_on"])
        self.growth.set(state["growth"])
        self.wish_on.set(state["wish_on"])
        self.wish_num = state["wish_num"]
        self.wish = set(state["wish"])

    def _enable_filters(self, enabled: bool) -> None:
        for widget in (self.growth_on, self.growth, self.wish_on, self.wish_nums, *self.wish_chips.values()):
            widget.setEnabled(enabled)

    def _show_filters(self) -> None:
        shown = bool(self._fabao() or self.active)
        self.filters.setVisible(shown)
        self.box.setFixedHeight(FABAO_H if shown else 28)
        self.growth_row.setVisible(self.growth_on.get())
        self.wish_box.setVisible(self.wish_on.get())

    def _pick_wish_num(self) -> None:
        self.wish_num = int(self.wish_nums.get())
        self._trim_wish()

    def _trim_wish(self) -> None:
        """候选祝福可以多于目标数；目标数表示候选中至少要命中几个。"""
        self.wish.intersection_update(dict(refine.BEASTS))
        for b, chip in self.wish_chips.items():
            chip.set(b in self.wish)
        self.wish_count.setText(f"候选 {len(self.wish)} 个；目标命中 {self.wish_num} 个")

    def _flip_wish(self, b: int) -> None:
        self.wish.symmetric_difference_update({b})
        self._trim_wish()

    def _caps(self, f: dict[str, Any] | None) -> tuple[float, float, int] | None:
        caps = refine.fabao_caps(f.get("id")) if f else None
        if caps is None and self.active:
            caps = refine.fabao_caps((self.setting_picks.get(self.active) or {}).get("id"))
        return caps

    def _saved_filters(self) -> list[dict[str, Any]]:
        return [{**self.setting_picks[key], **settings} for key, settings in self.settings.items() if self.setting_picks.get(key)]

    def edits(self) -> Any:
        self._stash()
        return deepcopy((self.pick, self.settings, self._read_filters()))

    def collect(self, opt: dict[str, Any]) -> str | None:
        f = self._fabao()
        settings = self._read_filters()
        self._stash()
        growth = settings["growth"]
        if not _growth_ok(growth):
            return "成长值请填大于 0 的数字"
        opt["per_pick"] = self._saved_filters()
        opt["pick"] = _ref(f) if f else self.pick  # 还没读到法宝：留着原来存的
        if opt["on"] and not f:
            return "法宝开着，请先“读取”，再选要洗的那一件"
        growth_on, wish_on = settings["growth_on"], settings["wish_on"]
        if opt["on"] and not growth_on and not wish_on:
            return "法宝开着，请至少打开成长值筛选或祝福筛选"
        name, caps = f.get("name") if f else "所选法宝", self._caps(f)
        return (self._growth_error(growth, name, caps) if growth_on else None) or (self._wish_error(settings, name, caps) if wish_on else None)

    @staticmethod
    def _growth_error(growth: str, name: Any, caps: tuple[float, float, int] | None) -> str | None:
        if not growth:
            return "成长值筛选开着，请填成长值至少洗到多少"
        if caps and float(growth) > caps[1]:
            return f"{name}的成长值最高 {caps[1]:g}，填 {growth} 洗不到"
        return None

    @staticmethod
    def _wish_error(settings: dict[str, Any], name: Any, caps: tuple[float, float, int] | None) -> str | None:
        wish_num = settings["wish_num"]
        wish = {b for b in settings["wish"] if b in dict(refine.BEASTS)}
        if not wish:
            return "祝福筛选开着，请先选择需要的候选祝福，再点完成"
        if len(wish) < wish_num:
            return f"祝福筛选的目标是命中 {wish_num} 个，请至少选择 {wish_num} 个候选祝福，再点完成"
        if caps and wish_num > caps[2]:
            return f"{name}最多可刷 {caps[2]} 个祝福，目标不能超过这个数量"
        return None
