"""宠物捕捉：周常页里的独立模块（捕捉、诸星封印、买葫芦、筛选）。"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from .. import core
from ..tasks import pet_catch, star_seal
from ..widgets import SUB, Field, FlowLayout, PickLabel, Reveal, Switch, ask_confirm, elide_label, hbox, hint, label, vbox
from .pages import COUNT_WIDTH
from .parts import FoldRow, section_head


RANGE_WIDTH = 50  # 筛选范围的输入框：最多 4 位数
HIGH = 22
PET_NOTE = ("宠物捕捉：次数是最多捕到几只，合不合格都算；宠物栏空位越多，一次扔得越多、越快\n"
            "诸星封印：次数是打几场，用已有的诸星挑战券\n"
            "购买葫芦：用灵魂买木灵葫芦")
FILTER_NOTE = ("只收打开的那一星，每一项都在范围里才合格；空着就是不限。两个都不开就是不筛。\n"
               "捕到合格就停：和它同一次扔出去的照样捕、照样筛。\n"
               "放生不合格的：只放刚捕到、没培养过的，放了不能撤销。")


class PetCardMixin:
    def _build_pet_catch(self, page: QVBoxLayout) -> None:
        """三项操作（和上面各块一样一行两个），下面是筛选。"""
        page.addLayout(section_head("宠物", PET_NOTE))
        self.pet_buy = self._pet_count("0", pet_catch.BUY_MAX, self.save_pet_buy)
        items = {tid: self._pet_task_item(self.specs[tid]) for tid in (pet_catch.ID, star_seal.ID)}
        items[pet_catch.BUY_ID] = self._pet_item(self._name_label(pet_catch.BUY_ID, "购买葫芦"), QWidget(), self.pet_buy)
        page.addWidget(self._weekly_card(items, self._build_pet_filter()))
        page.addSpacing(8)
        self._sync_pet_filter()

    @staticmethod
    def _pet_count(text: str, most: int, on_change: Any) -> Field:
        """text：默认数，清空了也填回它；most：最多填到几。"""
        return Field(text, width=COUNT_WIDTH, height=HIGH, on_change=on_change, most=most, blank=text, zero_off=True)

    @staticmethod
    def _pet_item(title: QWidget, middle: QWidget, field: Field) -> dict[str, QWidget]:
        """一项操作的各格控件，由 WeeklyCard 摆位置。"""
        return {"name": title, "middle": middle, "times": label("×", 9, SUB), "count": field}

    def _pet_task_item(self, spec: core.TaskSpec) -> dict[str, QWidget]:
        summary = self.summaries[spec.id] = PickLabel(lambda: self.choose(spec))  # 放不下省略，鼠标停上去看全文
        summary.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.count_vars[spec.id] = self._pet_count(str(spec.times_default), spec.times_max, lambda: self.save_count(spec))
        return self._pet_item(self._name_label(spec.id, spec.title), summary, self.count_vars[spec.id])

    @staticmethod
    def _pet_switch(text: str, switch: Switch) -> QWidget:
        """一个带文字的开关，整个一起折行。"""
        item = QWidget()
        row = hbox(item, spacing=6)
        row.addWidget(label(text, 9))
        row.addWidget(switch)
        return item

    def _build_pet_filter(self) -> FoldRow:
        """筛选：外面一句话写收哪些，点开再改。"""
        fold = self.pet_box = FoldRow(lambda: self.folds["weekly"].turn({fold.fold: not fold.fold.on}, fold))
        self.pet_filter_name = label("筛选")
        fold.cells.addWidget(self.pet_filter_name)
        fold.cells.addSpacing(6)
        fold.cells.addWidget(hint(FILTER_NOTE))
        fold.cells.addSpacing(12)
        self.pet_filter_says = elide_label("", 9, SUB)
        self.pet_filter_says.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        fold.cells.addWidget(self.pet_filter_says, 1)
        fold.cells.addSpacing(6)
        fold.cells.addWidget(fold.arrow)
        switches = QWidget()
        flow = FlowLayout(switches, hspace=18, vspace=4)
        for n in pet_catch.STARS:  # 收哪一星：开关并在这一行，开了的那一星下面显示范围
            self.pet_stars[n] = Switch(False, self._toggle_pet_star)
            flow.addWidget(self._pet_switch(f"{n} 星", self.pet_stars[n]))
        self.pet_stop = Switch(False, self.save_pet_filter)
        flow.addWidget(self._pet_switch("捕到合格就停", self.pet_stop))
        self.pet_release = Switch(False, self._toggle_pet_release)
        flow.addWidget(self._pet_switch("放生不合格的", self.pet_release))
        fold.box.addWidget(switches)
        ranges = QWidget()  # 两星并排，窗口窄了自动折到下面
        flow = FlowLayout(ranges, hspace=30, vspace=10)
        for n in pet_catch.STARS:  # 开了的那一星才显示
            group = self.pet_groups[n] = QWidget()
            col = vbox(group, spacing=6)
            col.addWidget(label(f"{n} 星", 9, SUB))
            col.addLayout(self._pet_range_grid(n))
            flow.addWidget(group)
        self.pet_ranges = Reveal(ranges)
        fold.box.addWidget(self.pet_ranges)
        return fold

    def _pet_range_grid(self, star: int) -> QGridLayout:
        """一星的范围：资质两行、天赋两行，每行两项，每项“下限 ~ 上限”。"""
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(6)
        r = 0
        for cells in (pet_catch.STAR_ROWS, pet_catch.TALENT_ROWS):  # 资质、天赋
            for index, (k, _field, text) in enumerate(cells):
                grid.addLayout(self._pet_range(star, k, text.replace("资质", "")), r + index // 2, index % 2)
            r += (len(cells) + 1) // 2
        return grid

    def _pet_range(self, star: int, k: str, text: str) -> QHBoxLayout:
        pair = hbox(spacing=4)
        cap = label(text, 9)
        cap.setFixedWidth(30)
        pair.addWidget(cap)
        for part in (f"s{star}.{k}", f"s{star}.{k}_max"):  # 下限 ~ 上限，灰字见 _sync_pet_filter
            field = self.pet_fields[part] = Field("", width=RANGE_WIDTH, height=HIGH, on_change=self.save_pet_filter, digits=6)  # 不按现在的上限拦：游戏以后提高了，会把好宠物当不合格
            pair.addWidget(field)
            if not part.endswith("_max"):
                pair.addWidget(label("~", 9, SUB))
        return pair

    def _picked_pet(self) -> int | None:
        if self.current is None:
            return None
        picked = self.store.save_view(self._acc(), self.slot).get("options", {}).get(pet_catch.ID, {}).get("levels") or []
        return picked[0] if picked else None

    def _sync_pet_filter(self) -> None:
        """选的是天马/灵花才显示筛选。"""
        picked = self._picked_pet()
        on = picked in pet_catch.FILTERABLE
        self.pet_box.setVisible(on)
        if on:
            self.pet_filter_name.setText(f"筛选{dict(pet_catch.catalog()).get(picked, '')}" if not self._hold_texts else "筛选")
            self.pet_filter_says.setText(self._pet_filter_words())
        try:
            spans = pet_catch.ranges(picked) if on and not self._hold_texts else {}
        except Exception:  # 数据表对不上：只是没有灰字提示
            spans = {}
        self.pet_ranges.set(self._show_pet_groups())
        for star in pet_catch.STARS:  # 天马和灵花的范围不一样，换了宠物灰字跟着换
            for k, _field, _name in pet_catch.ALL_ROWS:
                lo, hi = spans.get(star, {}).get(k, ("", ""))
                self.pet_fields[f"s{star}.{k}"].setPlaceholderText(str(lo))
                self.pet_fields[f"s{star}.{k}_max"].setPlaceholderText(str(hi))

    def _pet_filter_words(self) -> str:
        """筛选外面那句：“只收 1 星、2 星，捕到合格就停”；星级一个都没开 = 不筛。"""
        stars = [f"{n} 星" for n, sw in self.pet_stars.items() if sw.get()]
        if not stars:
            return "不筛"
        return "，".join(["只收 " + "、".join(stars), *(["捕到合格就停"] if self.pet_stop.get() else []), *(["放生不合格的"] if self.pet_release.get() else [])])

    def _pet_filter_value(self) -> dict[str, Any]:
        flt: dict[str, Any] = {"stars": [n for n, sw in self.pet_stars.items() if sw.get()], "release": self.pet_release.get(), "stop": self.pet_stop.get()}
        for key, field in self.pet_fields.items():
            star, _, name = key.rpartition(".")
            flt.setdefault(star, {})[name] = field.get().strip()
        return flt

    def _show_pet_groups(self) -> bool:
        """开了的那一星才有范围框；返回有没有开着的。"""
        on = {n for n, sw in self.pet_stars.items() if sw.get()}
        for n, group in self.pet_groups.items() if on else ():  # 全关了：最后那一块先留着，跟着一起收起来
            group.setVisible(n in on)
        return bool(on)

    def _toggle_pet_star(self) -> None:
        self.folds["weekly"].turn({self.pet_ranges: self._show_pet_groups()}, self.pet_ranges)
        self.save_pet_filter()

    def _toggle_pet_release(self) -> None:
        """打开自动放生前先确认一次（放生不能撤销）；点了“不开”就拨回去。"""
        if self.pet_release.get() and not ask_confirm(self, "放生不合格的", "打开后，不合格的天马、灵花一捕到就会马上放生，不能撤销。\n确定要打开吗？", "打开", "不开", danger=True):
            self.pet_release.set(False)
        self.save_pet_filter()

    def save_pet_filter(self) -> None:
        if self.current is None or self._loading_pet:
            return
        picked = self._picked_pet()
        if picked not in pet_catch.FILTERABLE:
            return
        self.pet_filter_says.setText(self._pet_filter_words())
        cfg = self.store.save_cfg(self._acc(), self.slot)
        opts = cfg.setdefault("options", {}).setdefault(pet_catch.ID, {})
        opts.setdefault("filters", {})[str(picked)] = self._pet_filter_value()  # 筛选按存档、按宠物各记各的（天马一份、灵花一份）
        self.store.save()

    def save_pet_buy(self) -> None:
        if self.current is None or self._loading_pet:
            return
        cfg = self.store.save_cfg(self._acc(), self.slot)
        cfg.setdefault("options", {}).setdefault(pet_catch.BUY_ID, {})["buy"] = self.pet_buy.get().strip()
        self.store.save()

    def _load_pet_filter(self, sv: dict) -> None:
        opts = sv.get("options", {}).get(pet_catch.ID, {})
        picked = (opts.get("levels") or [None])[0]
        filters = opts.get("filters")
        flt = filters.get(str(picked)) if isinstance(filters, dict) else None  # 选的是哪种宠物就显示哪一份
        flt = flt if isinstance(flt, dict) else {}
        self._loading_pet = True
        self.pet_buy.set(str(sv.get("options", {}).get(pet_catch.BUY_ID, {}).get("buy") or 0))
        wanted = pet_catch.stars_wanted(flt)
        self.pet_release.set(flt.get("release") is True)  # 没存过 = 关
        self.pet_stop.set(flt.get("stop") is True)
        for n, sw in self.pet_stars.items():
            sw.set(n in wanted)
        for key, field in self.pet_fields.items():
            star, _, name = key.rpartition(".")
            value = flt.get(star)
            field.set(str(value.get(name, "")) if isinstance(value, dict) else "")
        self._loading_pet = False
        self._sync_pet_filter()
