"""羽毛页：先选翅膀，再点要洗的那一根，条件按翅膀 + 种类设；属性旁边的小锁点一下就存。"""

from __future__ import annotations

import html
import math
from copy import deepcopy
from typing import TYPE_CHECKING, Any, Callable

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QGridLayout, QVBoxLayout, QWidget

from ..tasks import refine
from ..widgets import ACCENT, CARD, SUB, TEXT, Chip, Field, Select, clear_layout, hbox, label, rounded, vbox
from .page import ReadPage

if TYPE_CHECKING:
    from . import RefineDialog

BAND_COLORS = ("#8E8E93", "#1FA83C", "#1E63FF", "#B000C8", "#C28F00", "#E0241B", "#F26A00")  # 白绿蓝紫黄红橙：照游戏里的颜色，调深到白底上看得清


def _paint(attr: str, value: Any) -> str:
    """按数值大小上色的一段字（颜色和游戏里一样分档）。"""
    n = refine.color_of(attr, value)
    return f'<span style="color:{BAND_COLORS[n] if n is not None else TEXT}">{html.escape(str(value))}</span>'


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
        rounded(p, QRectF(3.2, top, 9.6, 6.2))
        p.setBrush(QColor(CARD))  # 锁孔
        p.drawEllipse(QPointF(8, top + 3.1), 1.05, 1.05)


class _FeatherCard(QWidget):
    """翅膀上的一根羽毛：名字 + 现在的各条属性（按数值大小上色），每条属性旁边一个小锁（点锁 = 锁定 / 解锁这一条）；
    点格子选中（蓝框）= 洗这一根。照游戏洗炼界面里的羽毛格子。"""

    W, LINES = 108, 6  # 羽毛最多 6 条属性；每张一样高

    def __init__(self, title: str, lines: list[tuple[str, str, bool]], on_click: Callable[[], None], on_lock: Callable[[str], None]) -> None:
        """title 和 lines 里的字按 HTML 显示（要上色），名字先 html.escape。lines：每条 (属性, 上好色的字, 锁着没)。"""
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
        p.setBrush(QColor(CARD))
        rounded(p, QRectF(self.rect()).adjusted(1, 1, -1, -1), 14)


# ---- 羽毛：先选翅膀，再照游戏的洗炼界面把它上面的羽毛一根根列出来；条件按翅膀 + 种类存
KIND_H = 20 + 8 + (26 * 2 + 6) + 12 + (16 + 5 + 26 * 3 + 5 * 2 + 6)  # 提示 + 两排方块 + 三行数值


def _attrs_of(feather: dict[str, Any]) -> dict[str, Any]:
    attrs = feather.get("attrs")
    return attrs if isinstance(attrs, dict) else {}


def _default_target(kind: str, attr: str) -> str:
    """数值框的默认值：这种羽毛自己的品质色（赤乌 = 橙色）在这条属性上从几起；表对不上就 1（有这条就行）。"""
    top = refine.top_band(kind, attr)
    return str(top[1]) if top else "1"


class FeatherPage(ReadPage):
    PROFILE_KEY = "wings"
    NOTE = ("每天自动用完免费次数，不耗羽枝。\n"
            "\n"
            "· 点一根羽毛选中，只洗这一根；再选要哪几种属性，填至少洗到多少\n"
            "· 达标的属性自动锁上，没达标的也可以点小锁自己锁\n"
            "· 属性全锁上了还有免费次数，“自动洗练”变红提醒你")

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
        self.status.setText(f"读到 {len(wings)} 只镶了羽毛的翅膀" if wings else "读到的翅膀上都没有羽毛" if self._was_read() else "点“读取”看这个存档有哪些翅膀")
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
        title = f'<span style="color:{color}">{html.escape(dict(refine.feather_kinds())[kind])}</span>'
        locked = self._locked(wing, f)
        lines = [(a, f"{html.escape(name)}: {_paint(a, attrs[a])}", a in locked) for a, name in refine.ATTRS if attrs.get(a)]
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
        self.kind_title.setText(f'{html.escape(name)}<span style="color:{SUB}; font-weight:normal">　只洗选中的这一根</span>')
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
            fields[attr] = Field(str(saved.get(attr) or ""), width=56, height=26, on_change=self._sync_locks, digits=6, blank=_default_target(kind, attr))  # 改了目标：达没达标变了，小锁跟着变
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

    def edits(self) -> Any:
        self._keep_typed()
        wing = self._wing()
        return deepcopy([(w, k, attrs) for w, kinds in self.wing_saved.items() for k, attrs in kinds.items() if attrs]), wing and wing.get("id"), self.picked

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
