"""自动洗练的选择：法宝 / 羽毛 / 阵法三页，存进 cfg["options"]["refine"]。

每页一个类：造界面，读写自己那块设置；collect(opt) 校验并填好要存的内容，不合格返回提示文字。校验宁可不洗，也不洗错。
"""

from __future__ import annotations

import math
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QGridLayout, QLabel, QStackedWidget, QVBoxLayout, QWidget

from .read_dialog import ReadDialog
from .tasks import refine
from .widgets import ACCENT, FILL, LINE, SUB, TEXT, Chip, Field, RButton, Segmented, Select, Switch, clear_layout, hbox, label, notice, vbox

PAGE_W = 672  # 三块一样宽（羽毛的条件表两半各 336）：切页签时窗口不左右跳
BAND_COLORS = ("#8E8E93", "#1FA83C", "#1E63FF", "#B000C8", "#C28F00", "#E0241B", "#F26A00")  # 白绿蓝紫黄红橙：照游戏里的颜色，调深到白底上看得清


def _paint(attr: str, value: Any) -> str:
    """按数值大小上色的一段字（颜色和游戏里一样分档）。"""
    n = refine.color_of(attr, value)
    return f'<span style="color:{BAND_COLORS[n] if n is not None else TEXT}">{value}</span>'


def _add_note(col: QVBoxLayout, *lines: str) -> None:
    """面板最下面的说明：一条细线隔开，每条一行（前面一个小圆点），太长自动折行。"""
    col.addSpacing(16)
    rule = QFrame()
    rule.setFixedHeight(1)
    rule.setStyleSheet(f"background:{LINE}; border:none;")
    col.addWidget(rule)
    col.addSpacing(10)
    for i, text in enumerate(lines):
        row = hbox()
        dot = label("·", 9, SUB)
        dot.setFixedWidth(12)
        dot.setAlignment(Qt.AlignTop | Qt.AlignHCenter)
        row.addWidget(dot)
        note = label(text, 9, SUB)
        note.setWordWrap(True)
        note.setFixedWidth(PAGE_W - 12)
        row.addWidget(note)
        if i:
            col.addSpacing(4)
        col.addLayout(row)


def _tag(text: str) -> QLabel:
    """法宝那几行左边的名字：一样宽，后面的开关 / 选项上下对齐。"""
    tag = label(text)
    tag.setFixedWidth(84)
    return tag


class _ReadPage:
    """法宝、羽毛两页都有的：“读取”按钮、状态字，内容来自存档 profile 里读到的一张表。"""

    PROFILE_KEY = ""

    def __init__(self, dlg: RefineDialog) -> None:
        self.dlg, self.cfg = dlg, dlg.cfg
        self.btn_load = RButton("读取", dlg.load, "side", height=26, size=9, width=60)
        self.status = label("", 9, SUB)

    def _profile_list(self) -> Any:
        return (self.cfg.get("profile") or {}).get(self.PROFILE_KEY)

    def _was_read(self) -> bool:
        return isinstance(self._profile_list(), list)


# ---- 法宝：先选一件，再用两个开关定筛选条件（免费洗炼成长值和祝福一起重洗，只能“洗到满足条件就停”）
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


class _FabaoPage(_ReadPage):
    PROFILE_KEY = "fabaos"

    def __init__(self, dlg: RefineDialog, col: QVBoxLayout, key: str, opt: dict[str, Any]) -> None:
        super().__init__(dlg)
        self.owner: int | None = None  # 现在列着哪个角色的法宝：0 = 1P，1 = 2P
        self.role_picks: dict[int, dict[str, Any]] = {}  # 切换 1P / 2P 时分别记住选中的法宝
        self.choices: dict[str, dict[str, Any]] = {}  # 下拉里的文字 → 法宝
        initial = self._restore(opt)
        self.wish = set(initial.get("wish") or ())
        self.wish_num = refine.state.num(initial.get("wish_num")) or 1
        box = QWidget()
        box.setFixedHeight(FABAO_H)
        rows = vbox(box)
        self._build_bar(rows)
        self._build_growth(rows, initial)
        self._build_wish(rows, initial)
        rows.addStretch(1)
        col.addWidget(box)
        _add_note(col, "免费洗炼把成长值和祝福一起重洗，洗出来直接覆盖，不能只洗一样、也不能保留原来的。",
                  "成长值和祝福筛选按每件法宝分别保存；祝福可多选候选，例如目标 3 个、候选 4 个时，候选中命中 3 个就停。",
                  "开着的条件都满足就不洗；有一项没满足就接着洗，已经满足的那一项也会一起被洗掉。",
                  "每天自动用完免费次数（VIP 4 起 1 次、5 起 2 次），不耗洗炼石；满足已开启的筛选条件后，自动洗练变红。")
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
        bar.addWidget(label("角色", 9, SUB))
        self.owner_select = Select(["1P", "2P"], "", width=76, height=28, command=self._pick_owner)
        bar.addWidget(self.owner_select)
        bar.addSpacing(6)
        bar.addWidget(label("法宝", 9, SUB))
        self.select = Select([], "", width=210, height=28, command=self._pick_fabao)  # 先选角色，再选该角色的法宝
        bar.addWidget(self.select)
        bar.addSpacing(10)
        bar.addWidget(self.status, 1)
        rows.addLayout(bar)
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
        line.addWidget(_tag("成长值筛选"))
        self.growth_on = Switch(bool(initial.get("growth_on")), self._show_filters)
        line.addWidget(self.growth_on)
        line.addSpacing(20)
        self.growth_row = QWidget()
        inner = hbox(self.growth_row)
        inner.addWidget(label("成长值 ≥"))
        inner.addSpacing(8)
        self.growth = Field(str(initial.get("growth") or ""), width=70, height=28)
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
        line.addWidget(_tag("祝福筛选"))
        self.wish_on = Switch(bool(initial.get("wish_on")), self._show_filters)
        line.addWidget(self.wish_on)
        line.addStretch(1)
        rows.addLayout(line)
        self.wish_box = QWidget()
        detail = vbox(self.wish_box)
        detail.addSpacing(10)
        num = hbox()
        num.addWidget(_tag("目标祝福数"))
        self.wish_nums = Segmented([("1", "1")], "1", self._pick_wish_num, seg_width=44)
        num.addWidget(self.wish_nums)
        num.addSpacing(10)
        num.addWidget(label("候选祝福中至少命中几个", 9, SUB))
        num.addStretch(1)
        detail.addLayout(num)
        detail.addSpacing(10)
        need = hbox()
        need.addWidget(_tag("候选祝福"))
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
        self.owner = owner
        self._pick_fabao()
        self.status.setText(self._owner_status(all_items))

    def _owner_status(self, items: list[dict[str, Any]]) -> str:
        total = len(items)
        counts = [sum(_owner_of(f) == i for f in items) for i in (0, 1)]
        unreadable = total - sum(counts)
        if not total:
            return "这个存档没有法宝" if self._was_read() else "还没读取：点“读取”看这个存档有哪些法宝"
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
            self.growth_hint.setText("当前成长值：未读取    可刷成长值范围：请选择法宝")
            self.wish_hint.setText("当前祝福：未读取    祝福数量上限：请选择法宝")
            return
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


class _Padlock(QWidget):
    """属性旁边的小锁，直脚挂锁。锁着：蓝色，锁梁两只脚都插在锁身里。没锁：灰色，锁梁原地不动，
    右脚从下往上缩回去、再让出拱顶的一小段，只剩左边一个钩（不往上抬、不歪、不甩到锁身外面）。
    点一下切换，开合就是右脚这样缩回 / 伸出的动画，颜色跟着渐变。"""

    OFF, OFF_HOVER = "#C4C4CA", "#98989F"
    LEG, R, HOOK, MS = 2.6, 2.8, 20.0, 190  # 锁脚露在锁身上面的长度；拱的半径；开着时拱再让出多少度；动画多长

    def __init__(self, locked: bool, on_click: Callable[[], None]) -> None:
        super().__init__()
        self.locked, self.on_click, self.hover = locked, on_click, False
        self.open = 0.0 if locked else 1.0  # 0 扣着 … 1 右脚完全缩回
        self.anim = QVariantAnimation(self)
        self.anim.setDuration(self.MS)
        self.anim.setEasingCurve(QEasingCurve.InOutCubic)
        self.anim.valueChanged.connect(self._step)
        self.setFixedSize(16, 17)
        self.setCursor(Qt.PointingHandCursor)

    def _step(self, v: Any) -> None:
        self.open = float(v)
        self.update()

    def set(self, locked: bool) -> None:
        if locked == self.locked:
            return
        self.locked = locked
        self.anim.stop()
        self.anim.setStartValue(self.open)  # 动到一半又点：从当前位置接着动
        self.anim.setEndValue(0.0 if locked else 1.0)
        self.anim.start()

    def enterEvent(self, e: Any) -> None:
        self.hover = True
        self.update()

    def leaveEvent(self, e: Any) -> None:
        self.hover = False
        self.update()

    def mousePressEvent(self, e: Any) -> None:
        if e.button() == Qt.LeftButton:  # 不往下传：点锁不算点羽毛
            self.on_click()

    def paintEvent(self, e: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        on, off, t = QColor(ACCENT), QColor(self.OFF_HOVER if self.hover else self.OFF), self.open
        color = QColor(*(round(a + (b - a) * t) for a, b in zip(on.getRgb()[:3], off.getRgb()[:3])))
        pen = QPen(color, 1.6)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        top, left, r = 9.2, 8 - self.R, self.R  # 锁身上沿；左脚的位置
        arc = math.radians(self.HOOK) * r
        cut = t * (self.LEG + arc)  # 右脚这一头一共缩回多长：先缩直的那段，缩完了再沿着拱往回让
        beam = QPainterPath(QPointF(left, top + 0.5))
        beam.lineTo(left, top - self.LEG)
        beam.arcTo(QRectF(left, top - self.LEG - r, 2 * r, 2 * r), 180, -180 + math.degrees(max(cut - self.LEG, 0.0) / r))
        if cut < self.LEG:
            beam.lineTo(left + 2 * r, top - cut)
        p.drawPath(beam)
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawRoundedRect(QRectF(3.2, top, 9.6, 6.2), 2.1, 2.1)
        p.setBrush(QColor(FILL))  # 锁孔
        p.drawEllipse(QPointF(8, top + 3.1), 1.05, 1.05)


class _FeatherCard(QWidget):
    """翅膀上的一根羽毛：名字 + 现在的各条属性（按数值大小上色），每条属性旁边一个小锁（点锁 = 锁定 / 解锁这一条）；
    点格子选中（蓝框）= 洗这一根。照游戏洗炼界面里的羽毛格子。"""

    W, LINES = 108, 6  # 羽毛最多 6 条属性；每张一样高

    def __init__(self, title: str, lines: list[tuple[str, str, bool]], on_click: Callable[[], None], on_lock: Callable[[str], None]) -> None:
        """lines：每条 (属性, 上好色的字, 锁着没)。"""
        super().__init__()
        self.on_click, self.selected = on_click, False
        self.padlocks: dict[str, _Padlock] = {}
        self.setFixedSize(self.W, 8 + 20 + self.LINES * 17 + 6)
        self.setCursor(Qt.PointingHandCursor)
        col = vbox(self, margins=(9, 6, 5, 6))
        head = label(title, 9, bold=True)
        head.setTextFormat(Qt.RichText)
        head.setFixedHeight(20)
        col.addWidget(head)
        for attr, text, locked in lines:
            line = hbox()
            row = label(text, 9)
            row.setTextFormat(Qt.RichText)
            row.setFixedHeight(17)
            line.addWidget(row, 1)
            self.padlocks[attr] = _Padlock(locked, lambda a=attr: on_lock(a))
            line.addWidget(self.padlocks[attr])
            col.addLayout(line)
        col.addStretch(1)

    def select(self, on: bool) -> None:
        self.selected = on
        self.update()

    def set_locks(self, locked: list[str]) -> None:
        for attr, lock in self.padlocks.items():
            lock.set(attr in locked)

    def mousePressEvent(self, e: Any) -> None:
        if e.button() == Qt.LeftButton:
            self.on_click()

    def paintEvent(self, e: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor(ACCENT), 2) if self.selected else Qt.NoPen)
        p.setBrush(QColor(FILL))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 10, 10)


# ---- 羽毛：先选翅膀，再照游戏的洗炼界面把它上面的羽毛一根根列出来；条件按翅膀 + 种类存
KIND_H = 20 + 8 + (26 * 2 + 6) + 12 + (16 + 5 + 26 * 3 + 5 * 2 + 6)  # 提示 + 两排方块 + 三行数值


def _attrs_of(feather: dict[str, Any]) -> dict[str, Any]:
    attrs = feather.get("attrs")
    return attrs if isinstance(attrs, dict) else {}


def _default_target(kind: str, attr: str) -> str:
    """数值框的默认值：这种羽毛自己的品质色（赤乌 = 橙色）在这条属性上从几起；表对不上就 1（有这条就行）。"""
    top = refine.top_band(kind, attr)
    return str(top[1]) if top else "1"


class _FeatherPage(_ReadPage):
    PROFILE_KEY = "wings"

    def __init__(self, dlg: RefineDialog, col: QVBoxLayout, key: str, opt: dict[str, Any]) -> None:
        super().__init__(dlg)
        wings = opt.get("wings") if isinstance(opt.get("wings"), dict) else {}
        self.wing_saved: dict[str, dict[str, dict[str, Any]]] = {  # 翅膀 → 种类 → {属性: 填的数}；没读到的翅膀原样留着
            str(w): {str(k): dict((v or {}).get("attrs") or {}) for k, v in ((cfg or {}).get("kinds") or {}).items()} for w, cfg in wings.items()}
        locks = opt.get("locks") if isinstance(opt.get("locks"), dict) else {}
        self.locks: dict[str, dict[str, dict[str, Any]]] = {  # 翅膀 → 孔位 → {"id": 羽毛编号, "attrs": [锁着的属性]}；点一下就存
            str(w): {str(pos): {"id": v.get("id"), "attrs": list(v.get("attrs") or ())} for pos, v in (slots or {}).items() if isinstance(v, dict)}
            for w, slots in locks.items()}
        self.pick: dict[str, Any] = dict(opt["pick"]) if isinstance(opt.get("pick"), dict) else {}  # 要洗的那一根 {"wing", "pos", "id"}；点“完成”才存
        self.fields: dict[str, Field] = {}  # 现在显示着的那张条件表
        self.shown: tuple[str, str] | None = None  # 它是哪只翅膀、哪种羽毛的
        self.cards: list[_FeatherCard] = []
        self.picked = 0  # 选中的是这只翅膀上的第几根
        bar = hbox()
        bar.addWidget(self.btn_load)
        bar.addSpacing(10)
        self.wing_pick = Select([], "", width=230, height=28, command=self._pick_wing)  # 没读到翅膀时藏起来
        bar.addWidget(self.wing_pick)
        bar.addSpacing(10)
        bar.addWidget(self.status, 1)
        col.addLayout(bar)
        self.card_gap = QWidget()
        self.card_gap.setFixedHeight(10)
        col.addWidget(self.card_gap)
        self.card_row = hbox(spacing=6)
        col.addLayout(self.card_row)
        self.kind_title = label("", 10, bold=True)
        self.kind_title.setTextFormat(Qt.RichText)
        self.kind_title.setContentsMargins(0, 14, 0, 6)
        col.addWidget(self.kind_title)
        self.kind_box = QWidget()  # 高度固定成放得下“提示 + 两排属性方块 + 三行数值”：换羽毛时窗口大小不变，不闪
        self.kind_box.setFixedHeight(KIND_H)
        self.kind_host = vbox(self.kind_box)
        col.addWidget(self.kind_box)
        _add_note(col, "点一根羽毛选中（蓝框），只洗这一根；再点选要的属性，填至少洗到多少。",
                  "每次洗之前先读当前属性，达标的自动锁上（小锁会跟着锁上）；没达标的可以点小锁手动锁定。",
                  "每天自动用完免费次数，不耗羽枝；属性全锁上了还有免费次数，任务名变红。")
        self.fill()

    def _wings(self) -> list[dict[str, Any]]:
        """读到的这个存档的翅膀（上面有羽毛的）。"""
        have, kinds = self._profile_list(), dict(refine.feather_kinds())
        out = []
        for w in have if isinstance(have, list) else ():
            feathers = [f for f in (w.get("feathers") or ()) if isinstance(f, dict) and str(f.get("id")) in kinds] if isinstance(w, dict) else []
            if feathers:
                out.append({**w, "feathers": feathers})
        return out

    @staticmethod
    def _wing_label(w: dict[str, Any]) -> str:
        return f"{w.get('name') or w.get('id')}\t{'装备' if w.get('worn') else '背包'} · {len(w['feathers'])} 根"

    def _wing(self) -> dict[str, Any] | None:
        """下拉里选中的那只翅膀。"""
        return next((w for w in self._wings() if self._wing_label(w) == self.wing_pick.get()), None)

    def fill(self) -> None:
        """打开 / 读取之后：下拉里换成读到的翅膀；停在要洗的那一根所在的那只，没有就看第一只。"""
        wings = self._wings()
        keep = self._wing() or {"id": self.pick.get("wing")}
        self.wing_pick.names = [self._wing_label(w) for w in wings]
        same = next((w for w in wings if w.get("id") == keep.get("id")), wings[0] if wings else None)
        self.wing_pick.set(self._wing_label(same) if same else "")
        self.wing_pick.setVisible(bool(wings))
        self.status.setText(f"读到 {len(wings)} 只镶了羽毛的翅膀" if wings else "读到的翅膀上都没有羽毛" if self._was_read() else "还没读取：点“读取”看这个存档有哪些翅膀")
        self._pick_wing()

    def _pick_wing(self) -> None:
        """换了翅膀：重建上面的羽毛格子。"""
        self._keep_typed()
        with self.dlg.frozen():  # 拆掉重建的中间过程不画出来
            clear_layout(self.card_row)
            self.cards, wing = [], self._wing()
            for i, f in enumerate(wing["feathers"] if wing else ()):
                self.cards.append(self._card(i, str(wing.get("id")), f))
                self.card_row.addWidget(self.cards[-1])
            self.card_row.addStretch(1)
            self.card_gap.setVisible(bool(wing))
            self.kind_title.setVisible(bool(wing))
            self.kind_box.setVisible(bool(wing))
            self._pick(self._saved_index(wing))

    def _card(self, index: int, wing: str, f: dict[str, Any]) -> _FeatherCard:
        kind, attrs = str(f["id"]), _attrs_of(f)
        color = BAND_COLORS[dict(refine.feather_qualities())[kind]]
        title = f'<span style="color:{color}">{dict(refine.feather_kinds())[kind]}</span>'
        locked = self._locked(wing, f)
        lines = [(a, f"{name}: {_paint(a, attrs[a])}", a in locked) for a, name in refine.ATTRS if attrs.get(a)]
        return _FeatherCard(title, lines[:_FeatherCard.LINES], lambda: self._pick(index), lambda a: self._toggle_lock(index, a))

    def _saved_index(self, wing: dict[str, Any] | None) -> int:
        """存着要洗的那一根在这只上：接着选它（孔里换了别的种类就不算）。"""
        if not wing or str(wing.get("id")) != str(self.pick.get("wing")):
            return 0
        want = str(self.pick.get("pos")), str(self.pick.get("id"))
        return next((i for i, f in enumerate(wing["feathers"]) if (str(f.get("pos")), str(f["id"])) == want), 0)

    def _keep_typed(self) -> None:
        if self.shown:
            wing, kind = self.shown
            self.wing_saved[wing][kind].update({a: f.get().strip() for a, f in self.fields.items()})  # 没选满时没有数值框：选了哪几种、之前填的数都留着

    def _pick(self, index: int) -> None:
        """选中这只翅膀上的第几根：格子描蓝框，下面换成它那一种的条件表，“当前”一列写它现在的数值。"""
        self._keep_typed()
        with self.dlg.frozen():
            self._rebuild_kind(index)

    def _rebuild_kind(self, index: int) -> None:
        clear_layout(self.kind_host)
        self.fields, self.shown, self.picked = {}, None, index
        wing = self._wing()
        for i, card in enumerate(self.cards):
            card.select(i == index)
        if not wing or index >= len(wing["feathers"]):
            return
        f = wing["feathers"][index]
        w, kind = str(wing.get("id")), str(f["id"])
        saved, slots = self.wing_saved.setdefault(w, {}).setdefault(kind, {}), refine.feather_slots(kind)
        name = dict(refine.feather_kinds())[kind]
        self.kind_title.setText(f'{name}<span style="color:{SUB}; font-weight:normal">　只洗选中的这一根</span>')
        tip = label(f"{name}有 {slots} 条属性：点选要的 {slots} 种，选满了才列出来填数值（已选 {len(saved)}/{slots}）", 9, SUB)
        tip.setFixedHeight(20)
        self.kind_host.addWidget(tip)
        self.kind_host.addSpacing(8)
        chips = QGridLayout()  # 12 种属性两排
        chips.setContentsMargins(0, 0, 0, 0)
        chips.setSpacing(6)
        for i, (attr, text) in enumerate(refine.ATTRS):
            chips.addWidget(Chip(text, attr in saved, lambda a=attr: self._toggle_attr(a), width=70, height=26), *divmod(i, 6))
        chips.setColumnStretch(6, 1)
        self.kind_host.addLayout(chips)
        self.shown = (w, kind)
        if len(saved) == slots:  # 选满词条数才列
            self.kind_host.addSpacing(12)
            box, self.fields = self._value_grid(kind, saved, _attrs_of(f))
            self.kind_host.addWidget(box)
        self.kind_host.addStretch(1)
        self._sync_locks()

    def _value_grid(self, kind: str, saved: dict[str, Any], attrs: dict[str, Any]) -> tuple[QWidget, dict[str, Field]]:
        """选中的那几种属性各一行，分左右两半；每条：名字、选中那根现在的数值（上色）、“至少”数值框、
        这种羽毛这一条的 最低 ~ 它自己的品质色从几起 ~ 最高（各按自己的颜色写）。每一栏定宽、居中，上下对齐。"""
        box, fields = QWidget(), {}
        grid = QGridLayout(box)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(0)
        grid.setVerticalSpacing(5)
        rows = [(a, name) for a, name in refine.ATTRS if a in saved]
        half = -(-len(rows) // 2)
        quality = dict(refine.feather_qualities()).get(kind, 0)
        # 一半里的各栏：(表头, 宽)；名字、当前、数值框、最低、~、品质色起、~、最高，最后一栏是两半之间的空
        cols = (("", 40), ("当前", 48), ("", 6), ("至少洗到", 56), ("", 10), ("最低", 40), ("~", 12), (f"{refine.COLORS[quality]}色起", 44), ("~", 12), ("最高", 40), ("", 28))
        n = len(cols)

        def cell(text: str, r: int, col: int, size: int = 9, color: str = SUB, bold: bool = False) -> None:
            lbl = label(text, size, color, bold)
            lbl.setTextFormat(Qt.RichText)
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setFixedWidth(cols[col % n][1])
            grid.addWidget(lbl, r, col)

        for c in range(2 if len(rows) > 1 else 1):
            for j, (text, width) in enumerate(cols):
                grid.setColumnMinimumWidth(c * n + j, width)
                if text:
                    cell(text, 0, c * n + j)
        grid.setRowMinimumHeight(0, 16)
        for i, (attr, name) in enumerate(rows):
            c, r = divmod(i, half)
            at, band, top = c * n, refine.bands(kind, attr), refine.top_band(kind, attr)
            tag = label(name)
            tag.setFixedWidth(cols[0][1])
            grid.addWidget(tag, r + 1, at)
            cell(_paint(attr, attrs[attr]) if attrs.get(attr) else "—", r + 1, at + 1, 10, SUB, True)
            fields[attr] = Field(str(saved.get(attr) or ""), width=56, height=26, on_change=self._sync_locks)  # 改了目标：达没达标变了，小锁跟着变
            fields[attr].setAlignment(Qt.AlignCenter)
            grid.addWidget(fields[attr], r + 1, at + 3)
            if band:  # 最低 ~ 品质色从几起 ~ 最高，三个数各占一栏，~ 上下对齐
                for j, v in ((5, band[0]), (7, top[1] if top else band[1]), (9, band[1])):
                    cell(_paint(attr, v), r + 1, at + j)
                for j in (6, 8):
                    cell("~", r + 1, at + j)
            else:
                cell("读不到", r + 1, at + 7)
        grid.setColumnStretch(2 * n, 1)
        box.setFixedHeight(16 + 5 + half * 26 + max(half - 1, 0) * 5 + 6)
        return box, fields

    def _locked(self, wing: str, feather: dict[str, Any]) -> list[str]:
        """这一根现在锁着的属性（孔里换了别的种类的羽毛就不算）。"""
        slot = self.locks.get(wing, {}).get(str(feather.get("pos")))
        have = _attrs_of(feather)
        return [a for a in slot["attrs"] if have.get(a)] if slot and str(slot.get("id")) == str(feather.get("id")) else []

    def _auto_locked(self, wing: str, feather: dict[str, Any]) -> list[str]:
        """洗的时候会自动锁上的属性：这一根上已经达标的（和任务一样算：选满了条数才洗；数值框空着按默认值）。"""
        kind = str(feather["id"])
        want = dict(self.wing_saved.get(wing, {}).get(kind) or {})
        if self.shown == (wing, kind):  # 正显示着它的条件表：按框里现在填的算
            want.update({a: f.get().strip() for a, f in self.fields.items()})
        if not want or len(want) != refine.feather_slots(kind):
            return []
        have, out = _attrs_of(feather), []
        for attr, typed in want.items():
            try:
                least, value = float(typed or _default_target(kind, attr)), float(have.get(attr) or 0)
            except (TypeError, ValueError):
                continue
            if 0 < least <= value:
                out.append(attr)
        return out

    def _sync_locks(self) -> None:
        """各根羽毛的小锁照现在的样子摆：手动锁的 + 已达标、洗的时候会自动锁上的（每一根都这样摆，不只是选中的那根：选哪根都不影响别的根的锁）。"""
        wing = self._wing()
        for i, card in enumerate(self.cards if wing else ()):
            f, w = wing["feathers"][i], str(wing.get("id"))
            card.set_locks(self._locked(w, f) + self._auto_locked(w, f))

    def _toggle_lock(self, index: int, attr: str) -> None:
        """点了第几根羽毛某条属性旁边的小锁：锁定 / 解锁，立即存盘（不等“完成”，点“取消”也留着）。不能全锁：最多锁 条数 − 1。"""
        wing = self._wing()
        f = wing["feathers"][index]
        w = str(wing.get("id"))
        locked, have = self._locked(w, f), _attrs_of(f)
        most = max(sum(1 for a in have if have.get(a)) - 1, 0)
        if attr not in locked and attr in self._auto_locked(w, f):
            self.status.setText("这条已经达标，洗的时候自动锁定；想让它接着洗，把它的目标改高")
            return
        if attr not in locked and len(locked) >= most:
            self.status.setText("不能把一根羽毛的属性全锁上：先解锁一条")
            return
        locked = [a for a in locked if a != attr] if attr in locked else [*locked, attr]
        self.locks.setdefault(w, {})[str(f.get("pos"))] = {"id": f.get("id"), "attrs": locked}
        self.cfg.setdefault("options", {}).setdefault(refine.ID, {}).setdefault("feather", {})["locks"] = self.locks
        self.dlg.app.store.save()
        self._sync_locks()  # 只换这几把锁的样子，别的不重建
        self.status.setText(f"已保存：这一根锁了 {len(locked)} 条（最多 {most}）")

    def _toggle_attr(self, attr: str) -> None:
        """点选 / 取消一种要的属性；最多选这种羽毛的词条数那么多。"""
        self._keep_typed()
        wing, kind = self.shown
        saved, slots = self.wing_saved[wing][kind], refine.feather_slots(kind)
        if attr in saved:
            del saved[attr]
        elif len(saved) < slots:
            saved[attr] = _default_target(kind, attr)  # 一选上就填好默认值，不留空
        self.shown = None  # 已经存过了，别让 _pick 再拿旧的框覆盖一遍
        self._pick(self.picked)
        if attr not in saved and len(saved) >= slots:
            self.status.setText(f"这种羽毛只有 {slots} 条属性，最多选 {slots} 种；要换先取消一种")

    @staticmethod
    def _kind_error(kinds: dict[str, dict[str, Any]], kind: str, what: str) -> str | None:
        """校验一种羽毛的条件；清空了没填数的写回默认值（品质色起）。what：提示里怎么称呼它。"""
        attrs, slots = kinds[kind], refine.feather_slots(kind)
        if attrs and len(attrs) != slots:
            return f"{what}要选满 {slots} 种属性（现在 {len(attrs)} 种）；不洗这种就全部取消"
        attrs = kinds[kind] = {a: v or _default_target(kind, a) for a, v in attrs.items()}
        for attr, v in attrs.items():
            band, field = refine.bands(kind, attr), f"{what}的{refine.ATTR_NAMES.get(attr, attr)}"
            if not (v.isascii() and v.isdigit() and int(v) >= 1):
                return f"{field}请填正整数（有这条就行填 1；留空 = 默认的品质色起）"
            if band and int(v) > band[1]:
                return f"{field}最高 {band[1]}，填 {v} 洗不到"
        return None

    def _go_to_kind(self, wing: str, kind: str) -> None:
        """跳到出错的那只翅膀、那种羽毛。"""
        for w in self._wings():
            if str(w.get("id")) == wing:
                self.wing_pick.set(self._wing_label(w))
                self._pick_wing()
                self._pick(next((i for i, f in enumerate(w["feathers"]) if str(f["id"]) == kind), 0))

    def collect(self, opt: dict[str, Any]) -> str | None:
        self._keep_typed()
        names, wing_names = dict(refine.feather_kinds()), {str(w.get("id")): str(w.get("name") or w.get("id")) for w in self._wings()}
        wings: dict[str, Any] = {}
        for w, kinds in self.wing_saved.items():
            for k in kinds:
                error = self._kind_error(kinds, k, f"{wing_names.get(w, w)}上{names.get(k, k)}")
                if error:
                    self._go_to_kind(w, k)
                    return error
                if kinds[k]:
                    wings.setdefault(w, {"kinds": {}})["kinds"][k] = {"attrs": kinds[k]}
        opt["wings"], opt["locks"] = wings, self.locks
        wing = self._wing()
        opt["pick"] = self.pick  # 还没读到翅膀：留着原来存的
        if wing and self.picked < len(wing["feathers"]):  # 选中（蓝框）的那一根 = 要洗的那一根
            f = wing["feathers"][self.picked]
            wid, k = str(wing.get("id")), str(f["id"])
            opt["pick"] = {"wing": wing.get("id"), "pos": f.get("pos"), "id": f.get("id")}
            if opt["on"] and k not in wings.get(wid, {}).get("kinds", {}):
                return f"选中的{names.get(k, k)}还没选要洗的属性"
        elif opt["on"]:
            return "羽毛开着，请先“读取”，再点选要洗的那一根并给它选要的属性"
        return None


class _AttrPage:
    """阵法（暂未开放，refine.UNAVAILABLE 去掉就用这一页）：12 条属性各填一个百分数。"""

    COLS = 6  # 属性一行放几个

    def __init__(self, dlg: RefineDialog, col: QVBoxLayout, key: str, opt: dict[str, Any]) -> None:
        self.dlg, self.key = dlg, key
        self.text = dict(refine.MODULES)[key]
        box, self.attrs = self._attr_grid(opt.get("attrs") or {})
        col.addWidget(box)
        _add_note(col, "洗阵眼里装着的精魄。要哪条属性就填 1–100：这条至少洗到上限的百分之几（有这条就行填 1），留空 = 不要这条。每种精魄只看它出得了的那几条。",
                  "达标的条数更多才替换，要的都达标为止。自动锁定：达标的那几条锁上再洗。",
                  "只用今天的免费洗炼次数（VIP 7 起每天 1 次），不耗魄心。达标后免费次数还有剩，任务名会变红。")

    def _attr_grid(self, saved: dict[str, Any]) -> tuple[QWidget, dict[str, Field]]:
        box, fields = QWidget(), {}
        grid = QGridLayout(box)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(10)
        for i, (attr, name) in enumerate(refine.ATTRS):
            r, c = divmod(i, self.COLS)
            grid.addWidget(label(name), r, c * 3)
            fields[attr] = Field(str(saved.get(attr) or ""), width=46, height=28)
            fields[attr].setAlignment(Qt.AlignCenter)
            grid.addWidget(fields[attr], r, c * 3 + 1)
            unit = label("%", 9, SUB)
            unit.setFixedWidth(22)
            grid.addWidget(unit, r, c * 3 + 2)
        grid.setColumnStretch(self.COLS * 3, 1)
        return box, fields

    def collect(self, opt: dict[str, Any]) -> str | None:
        attrs = {a: f.get().strip() for a, f in self.attrs.items() if f.get().strip()}
        if not all(v.isascii() and v.isdigit() and 1 <= int(v) <= 100 for v in attrs.values()):
            return f"{self.text}的属性请填 1–100 的整数，或留空"
        opt["attrs"], opt["lock"] = attrs, self.dlg.locks[self.key].get()
        if opt["on"] and not attrs:
            return f"{self.text}开着，请至少填一条要洗的属性"
        return None


class RefineDialog(ReadDialog):
    """自动洗练的选择：法宝 / 羽毛可设开关和筛选条件，每天自动用完免费次数；阵法暂未开放，保留旧配置。存进 cfg["options"]["refine"]。
    羽毛先选翅膀，再照游戏的洗炼界面把它上面的羽毛一根根列出来、写出现在的数值（“读取”登录看，记在 cfg["profile"]["wings"]），条件按翅膀 + 种类设。"""

    def __init__(self, master: QWidget, login: dict[str, Any], slot: int, cfg: dict[str, Any]) -> None:
        super().__init__(master, f"自动洗练 · 存档 {slot} · 选择", (22, 16, 22, 16), login, slot)
        self.cfg, self.saved = cfg, False
        saved = cfg.get("options", {}).get(refine.ID, {})
        self.on: dict[str, Switch] = {}
        self.times: dict[str, Field] = {}
        self.locks: dict[str, Switch] = {}
        self.panels: dict[str, QWidget] = {}
        self.pages: dict[str, Any] = {}
        self.tabs = Segmented([(text, key) for key, text in refine.MODULES], refine.MODULES[0][0], self._show, seg_width=88)
        self.body.addWidget(self.tabs, 0, Qt.AlignHCenter)
        self.body.addSpacing(14)
        self.stack = QStackedWidget()  # 按三页里最高的一页预留空间，切页不再缩放、重新定位弹窗
        self.stack.setFixedWidth(PAGE_W)
        self.body.addWidget(self.stack)
        for key, _text in refine.MODULES:
            self._add_panel(key, saved.get(key) or {})
        self.buttons("完成", self.save, top=16)
        self.on_return = self.save
        self._show()

    def _add_panel(self, key: str, opt: dict[str, Any]) -> None:
        panel = self.panels[key] = QWidget()
        panel.setFixedWidth(PAGE_W)
        col = vbox(panel)
        if key in refine.UNAVAILABLE:
            panel.setMinimumHeight(180)
            col.addWidget(label("暂未开放", 12, SUB), 1, Qt.AlignCenter)
        else:
            col.setAlignment(Qt.AlignTop)
            self._build_head(col, key, opt)
            col.addSpacing(16)
            page = {"fabao": _FabaoPage, "feather": _FeatherPage}.get(key, _AttrPage)
            self.pages[key] = page(self, col, key, opt)
            col.addStretch(1)  # 较短的页把余量留在底部，控件和说明不被纵向拉散
        self.stack.addWidget(panel)

    def _build_head(self, col: QVBoxLayout, key: str, opt: dict[str, Any]) -> None:
        head = hbox()
        head.addWidget(label("开启"))
        head.addSpacing(8)
        self.on[key] = Switch(bool(opt.get("on")))
        head.addWidget(self.on[key])
        if key not in refine.UNCAPPED:  # 法宝、羽毛没有次数框：每天自动用完免费次数
            head.addSpacing(24)
            head.addWidget(label("最多洗"))
            head.addSpacing(8)
            self.times[key] = Field(str(opt.get("times") or ""), width=70, height=28)
            head.addWidget(self.times[key])
            head.addSpacing(6)
            head.addWidget(label("次"))
            head.addSpacing(8)
            head.addWidget(label("测试用上限，实际到免费次数用完为止", 9, SUB))
        head.addStretch(1)
        if key == "formation":  # 自动锁定：和开关、次数排在同一行的右边（羽毛达标的一律锁上，没有这个开关）
            head.addWidget(label("自动锁定已达标的属性"))
            head.addSpacing(8)
            self.locks[key] = Switch(bool(opt.get("lock", True)))
            head.addWidget(self.locks[key])
        col.addLayout(head)

    @contextmanager
    def frozen(self) -> Iterator[None]:
        """这段时间不重画；嵌套时恢复成进来时的样子。"""
        was = self.updatesEnabled()
        self.setUpdatesEnabled(False)
        try:
            yield
        finally:
            self.setUpdatesEnabled(was)

    def _show(self) -> None:
        self.stack.setCurrentWidget(self.panels[self.tabs.get()])

    # ---- 读取：法宝、羽毛两页的“读取”是同一个，看有哪些法宝、翅膀上镶着哪几种羽毛
    def _status(self, text: str) -> None:
        self.pages["feather"].status.setText(text)
        self.pages["fabao"].status.setText(text)

    def _load_busy(self, busy: bool) -> None:
        self.pages["feather"].btn_load.set_enabled(not busy)
        self.pages["fabao"].btn_load.set_enabled(not busy)

    def _read_profile(self, info: Any) -> dict[str, Any]:
        return {**refine.feather_profile(info), **refine.fabao_profile(info)}

    def _loaded(self, value: dict[str, Any]) -> None:
        self.cfg.setdefault("profile", {}).update(value)
        self.app.store.save()
        self.pages["feather"].fill()
        self.pages["fabao"].fill()

    # ---- 保存
    def _times_error(self, key: str, text: str, opt: dict[str, Any]) -> str | None:
        times = self.times[key].get().strip()
        if times and not (times.isascii() and times.isdigit() and 1 <= int(times) <= refine.TIMES_MAX):
            return f"{text}的次数请填 1–{refine.TIMES_MAX} 的整数，或留空"
        opt["times"] = int(times) if times else 0
        if opt["on"] and not times:
            return f"{text}开着，请填最多洗几次"
        return None

    def save(self) -> None:
        entry: dict[str, Any] = {}
        for key, text in refine.MODULES:
            if key in refine.UNAVAILABLE:
                entry[key] = dict(self.cfg.get("options", {}).get(refine.ID, {}).get(key) or {})  # 保留旧设置，暂不执行
                continue
            opt: dict[str, Any] = {"on": self.on[key].get()}
            error = (self._times_error(key, text, opt) if key in self.times else None) or self.pages[key].collect(opt)
            if error:
                self._bad(key, error)
                return
            entry[key] = opt
        self.cfg.setdefault("options", {})[refine.ID] = entry
        self.cfg.setdefault("profile", {}).pop(refine.IDLE, None)  # 改过设置了：达标提醒先撤掉，下次执行再看
        self.saved = True
        self.accept()

    def _bad(self, key: str, text: str) -> None:
        self.tabs.set(key)
        self._show()
        notice(self, "提示", text)
