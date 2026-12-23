"""主区域的骨架和任务行：工具栏、页签、按分组排的任务表、日常页最下面执行时顺带怎么做（同物归库、不拾取）。"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QCursor, QPainter
from PySide6.QtWidgets import QGridLayout, QLabel, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget

from .. import core, pickup, timeplan
from ..tasks.events import double11_dog
from ..tasks import arena, boss_raid, last_rewards, refine, warehouse_sync
from ..widgets import (ACCENT, SUB, TEXT, WARN, Card, Chip, Field, Folds, PickLabel, RButton, Segmented, Steady, Switch, elide_label, font, hbox, hint, label, measure, scroll_page, set_fg, steady_width, tip, vbox)
from .parts import PAD, ROW_INSET, TaskRow, row_back, section_head
from .rules import GROUP_ORDER, LIMITED, ONCE, WEEKLY, has_weekly_switch, is_weekly_run


SHORT_TITLES = {"teacher_trial": "师徒·师傅", "teacher_trial_student": "师徒·徒弟", "pet_arena_apply": "斗宠报名",
                "arena_apply": "竞技场报名", "uid_lookup": "UID查询"}  # 周常页上写短一点的任务名（日志里照旧用全名）
TAB_GROUPS = ("日常", "活动")  # 和页签同名的组：卡片上面不再写一遍
GROUP_NOTES = {  # 组名旁边“说明”里的文字
    "已结束": "活动已经过期，或者这个存档已经做完了，开关自动关掉了。还想做可以再打开。",
}
OPEN_NOTE = "点一下选中，再点页签右边的“只执行”，现在就做；到点自动做在左边的“定时”里设。"
TIDY_NOTE = ("背包里的道具，仓库里也有同一种的，就放进仓库。\n"
             "每做完几个任务放一次；填 0 就是全部做完后放一次。单独执行一个任务时，做完不放。\n"
             "打副本时，要捡的东西背包放不下，会先放一次再捡。")
PICKUP_NOTE = "选中的种类掉在地上不捡，只管副本里的掉落。\n“物品”是前四种以外的所有东西。"
SCOPE_NOTE = ("当前存档：只做现在选中的存档\n"
              "当前账号：这个账号里勾了任务的存档，一个接一个做\n"
              "全部账号：所有账号同时做")
# 页面上的摆放顺序（两列按行读，左右成对）：没选项的在上，行上切换的在中间，要点开选的在下（见 row_kind）；同一种里按这里。
# 只管显示，执行先后另见 core.run_order。没写进来的（新任务）排在同一种的最后。
LAYOUT = (
    "pet_elf", "wish_pool", "mystery_shop", "black_market", "pet_collection", "pet_trial", "pet_brawl_pve", "fairy_trial",
    "free_maze", "growth_road", "monster_card", "treasure_cave",
    "arena", "pet_arena", "quick_develop", "forest",
    "nine_tower", "wanxiang_tree", "ten_yama", "daily_quest", "fulushou", "tree_king", "fairy_feed", "union_warehouse", "refine",
    "double_drop", "online_welfare", "login_gift", "limited_quest", "cloud_ladder", "dragon_treasure", "relic_treasure", "danfang",  # 活动页
    "teacher_day", "chapter_role", "hallowmas", "mid_autumn_bobing", "game_high_jump", "golden_autumn",
    "three_hit", "cyclic_trial", "bull_demon", "magic_dragon", "xing_tian", "christmas", "gm_spar", "challenge_gm",
    "festival", "double11_dog", "pet_cup_guess",
)
WEEKLY_LAYOUT = (  # 周常那一块：师徒 / 要选关卡的 / 只有次数的 / 商店 / 两个Boss
    "teacher_trial", "teacher_trial_student", "demon_tower", "ancient_wilderness", "ten_jue", "star_maze",
    "tree_king_nightmare", "limited_time_shop", "fairy_flag_shop", "last_rewards", "union_boss", "world_boss", "speed_develop_gift")
OPEN_LAYOUT = timeplan.DAILY + timeplan.APPLY_TASKS + timeplan.TONGTIAN  # “有开放时间”那一块的顺序，任务同 rules.OPEN_HOURS
WEEKLY_HIGH = 29  # 周常页一行的高度
COUNT_WIDTH = 44  # 次数框


def row_kind(spec: core.TaskSpec) -> int:
    """这一行右边有什么：0 只有开关，1 行上切换，2 点开去选。"""
    if spec.modes and not (spec.choices and spec.choices.mode_inside):
        return 1
    return 2 if spec.choices or spec.account_wide or spec.id in (refine.ID, double11_dog.ID) else 0


def layout_key(spec: core.TaskSpec, order: tuple[str, ...]) -> tuple[int, int]:
    """在摆放顺序里的位置；没写进去的排最后，彼此按执行顺序。"""
    return order.index(spec.id) if spec.id in order else len(order), core.display_rank(spec.id)


def two_columns(card: Card) -> QGridLayout:
    """卡片里两列等宽的网格。"""
    grid = card.grid()
    grid.setHorizontalSpacing(12)
    for c in range(2):
        grid.setColumnStretch(c, 1)
    return grid


class WeeklyCard(Card):
    """周常页的一块任务：卡片够宽（TWO_UP 以上）时一行放两个，窄了一行一个；改窗口大小时重新摆。
    每个任务的列：名字 | 选了什么（靠右） | × | 次数 | 开关；左右两半一样宽。below：接在任务下面的内容。
    各列要上下对齐，一个任务就不是单独的控件：点名字或空白处选中、选中和悬停的底色由卡片自己算在哪一个上。"""

    TWO_UP = 620  # 卡片宽度（像素）：够这么宽才放两列
    GAP = 24  # 两半之间的空隙
    STEP = 6  # 右半从第几列开始：前面是左半的 5 列和两半之间的空隙
    NAME = 80  # 名字那一列至少这么宽：各块的左右两半就一样宽，上下对得齐
    COLS = ("name", "middle", "times", "count", "switch")

    def __init__(self, items: dict[str, dict[str, QWidget]], on_pick: Callable[[str], None], below: QWidget | None = None) -> None:
        super().__init__(*PAD)
        self.tids, self.items, self.on_pick = list(items), list(items.values()), on_pick
        self.two, self.rows, self.picked, self.over, self.steady = None, 0, None, None, Steady()
        self.setAttribute(Qt.WA_Hover)  # 鼠标在里面的控件上时也收得到位置
        box = self.box()
        self.lay = QGridLayout()
        self.lay.setContentsMargins(ROW_INSET, 0, ROW_INSET, 0)
        self.lay.setHorizontalSpacing(8)
        self.lay.setVerticalSpacing(0)
        box.addLayout(self.lay)
        if below is not None:
            box.addWidget(below)
        self._place(True)

    def resizeEvent(self, e: Any) -> None:
        super().resizeEvent(e)
        two = self.width() >= self.TWO_UP
        if two != self.two:
            self._place(two)

    def _place(self, two: bool) -> None:
        g, step = self.lay, self.STEP
        while g.count():
            g.takeAt(0)  # 只拿出来，控件还在卡片上，下面重新放
        for row in range(self.rows):
            g.setRowMinimumHeight(row, 0)
        for side in range(2):
            g.setColumnMinimumWidth(side * step, self.NAME if two or not side else 0)
            g.setColumnStretch(side * step + 1, 1 if two or not side else 0)
        g.setColumnMinimumWidth(step - 1, self.GAP - 2 * g.horizontalSpacing() if two else 0)
        few = 2 * sum("count" in cells for cells in self.items) < len(self.items)
        for i, cells in enumerate(self.items):
            row, side = divmod(i, 2) if two else (i, 0)
            for c, key in enumerate(self.COLS):
                if key in cells:  # 这一块多半没有次数框：没有的那几行，选了什么一直排到开关旁边
                    g.addWidget(cells[key], row, side * step + c, 1, 3 if key == "middle" and few and "count" not in cells else 1)
        self.rows = -(-len(self.items) // 2) if two else len(self.items)
        for row in range(self.rows):
            g.setRowMinimumHeight(row, WEEKLY_HIGH)
        self.two = two
        for key in ("times", "count", "switch"):  # 只有一半有次数框时，另一半也留一样宽：左右两半对得齐
            wide = max([min(cells[key].sizeHint().width(), cells[key].maximumWidth()) for cells in self.items if key in cells], default=0)
            for side in range(2):
                g.setColumnMinimumWidth(side * step + self.COLS.index(key), wide if two or not side else 0)

    # ---- 选中和悬停
    def _spot(self, i: int) -> QRectF:
        """第 i 个任务占的那一条（左右和日常页的任务行一样，比字多出一点）。"""
        row, side = divmod(i, 2) if self.two else (i, 0)
        first, last = (self.lay.cellRect(row, side * self.STEP + c) for c in (0, len(self.COLS) - 1))
        return QRectF(first.united(last).adjusted(-ROW_INSET, 0, ROW_INSET, 0))

    def _at(self, pos: Any) -> int | None:
        return next((i for i in range(len(self.items)) if self._spot(i).contains(pos)), None)

    def pick(self, tid: str | None) -> None:
        """现在选中的是哪个任务（可能不在这一块）。"""
        self.picked = self.tids.index(tid) if tid in self.tids else None
        self.update()

    def _point(self, i: int | None) -> None:
        if i != self.over:
            self.over = i
            self.update()

    def event(self, e: Any) -> bool:
        if e.type() in (QEvent.HoverEnter, QEvent.HoverMove):
            self._point(self._at(e.position()))
        elif e.type() == QEvent.HoverLeave:
            self._point(None)
        return super().event(e)

    def moveEvent(self, e: Any) -> None:
        """页面在鼠标底下滚动：悬停的换成现在对着的那一个。"""
        super().moveEvent(e)
        if self.over is not None:
            self._point(self._at(QPointF(self.mapFromGlobal(QCursor.pos()))))

    def mousePressEvent(self, e: Any) -> None:
        i = self._at(e.position())
        if i is not None and e.button() == Qt.LeftButton and self.steady.real(e):
            self.on_pick(self.tids[i])

    def paintEvent(self, e: Any) -> None:
        super().paintEvent(e)
        p = QPainter(self)
        for i in {self.over, self.picked} - {None}:
            row_back(p, self._spot(i), i == self.picked)


class PagesMixin:
    def _build_main(self) -> QWidget:
        main = QWidget()
        col = vbox(main, margins=(20, 14, 10, 10))  # 右边 20，其中 10 留给滚动条
        col.addLayout(self._build_toolbar())
        col.addSpacing(10)
        col.addLayout(self._build_pages())
        col.addSpacing(12)
        col.addWidget(self.stack, 1)
        tasks = self.page_lays["tasks"]
        # 任务（按分组并排）：活动、周常各单开一页，其余在日常页
        self._build_task_page(tasks, [sp for sp in self.specs.values() if sp.group not in (WEEKLY, LIMITED)])
        self._build_tidy_bar(tasks)
        self.limited_specs = [sp for sp in self.specs.values() if sp.group == LIMITED]
        self._build_limited()
        self._build_weekly_page(self.page_lays["weekly"])
        for key in ("tasks", "weekly"):
            self.page_lays[key].addStretch(1)
        self.refresh_reserve()
        self._build_log_page()
        self._show_page()
        return main

    def _build_weekly_page(self, page: QVBoxLayout) -> None:
        """周常页：一行两个任务，各块上下对齐。时光之舟、宠物捕捉是自己的模块；UID 查询放最底下。"""
        specs = [sp for sp in self.specs.values() if is_weekly_run(sp)]  # 和“自动配置并执行”、手机执行器同一条（rules）
        specs.sort(key=lambda sp: layout_key(sp, WEEKLY_LAYOUT))
        self.weekly_ids = [sp.id for sp in specs if sp.times_max]
        self.weekly_run_ids = [sp.id for sp in specs]
        self._build_auto_bar(page)
        page.addWidget(self._weekly_card({sp.id: self._weekly_item(sp, True) for sp in specs}))
        page.addSpacing(8)
        page.addLayout(section_head("有开放时间", OPEN_NOTE))  # 不写开放时间（用户 2026-11-10：大家都知道）
        page.addWidget(self._weekly_card({tid: self._weekly_item(self.specs[tid], False) for tid in OPEN_LAYOUT}))
        page.addSpacing(8)
        self._build_boat(page)
        self._build_pet_catch(page)
        self._build_uid_card(page)  # 和定时无关，放最底下

    def _weekly_card(self, items: dict[str, dict[str, QWidget]], below: QWidget | None = None) -> WeeklyCard:
        card = WeeklyCard(items, self.pick_task, below)
        self.weekly_cards.append(card)
        return card

    def _weekly_item(self, spec: core.TaskSpec, switch: bool) -> dict[str, QWidget]:
        """一个任务的各格控件（{列名: 控件}），由 WeeklyCard 摆位置。"""
        cells: dict[str, QWidget] = {"name": self._name_label(spec.id, SHORT_TITLES.get(spec.id, spec.title))}
        if spec.reserve and spec.id not in self.reserve_ids:  # 留次数的任务：养成周开始前几天名字变红
            self.reserve_ids.append(spec.id)
        middle = QWidget()
        middle.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)  # 窄了省略摘要，不挤按钮
        mid = hbox(middle, spacing=10)
        if spec.modes and not (spec.choices and spec.choices.mode_inside):
            self.mode_vars[spec.id] = Segmented([(text, value) for value, text in spec.modes], spec.default_mode,
                                                lambda s=spec: self.save_mode(s), seg_width=36, height=22, size=9)
            if spec.mode_note:
                tip(self.mode_vars[spec.id], spec.mode_note)
            mid.addStretch(1)
            mid.addWidget(self.mode_vars[spec.id])
        if spec.choices:
            self.summaries[spec.id] = PickLabel(lambda s=spec: self.choose(s))
            mid.addWidget(self.summaries[spec.id], 1)
        if spec.account_wide and spec.id != boss_raid.WORLD_ID:  # 世界Boss的存档并入选择摘要，入口在选择框内
            self.wide_labels[spec.id] = PickLabel(lambda s=spec: self.choose_save(s))
            mid.addWidget(self.wide_labels[spec.id], 0 if mid.count() else 1)
        if spec.id == last_rewards.ID:  # 自动配置读到的领取状态
            self.reward_lbl = elide_label("还没读取", 9, SUB)
            self.reward_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            mid.addWidget(self.reward_lbl, 1)
        cells["middle"] = middle
        if spec.times_max:
            self.count_vars[spec.id] = Field(str(spec.times_default), width=COUNT_WIDTH, height=22, on_change=lambda s=spec: self.save_count(s), most=spec.times_max, blank=str(spec.times_default if spec.times_blank is None else spec.times_blank), zero_off=True)
            cells.update(times=label("×", 9, SUB), count=self.count_vars[spec.id])
        if switch and has_weekly_switch(spec):  # 世界Boss有自己的定时，没有开关（规则在 rules，控制接口、手机执行器也看它）
            self.weekly_vars[spec.id] = cells["switch"] = Switch(False, self.save_weekly)
        return cells

    def _build_toolbar(self) -> Any:
        """最上面一行：账号标题、正在设置哪个存档、范围（当前存档/当前账号/全部账号）、执行、停止。"""
        top = hbox()
        self.title_lbl = label("", 13, bold=True)
        top.addWidget(self.title_lbl)
        top.addSpacing(8)
        self.subtitle = elide_label("", 9, SUB)
        self.subtitle.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)  # 窗口窄时先省略这段灰字
        self.subtitle.setContentsMargins(0, 3, 0, 0)
        top.addWidget(self.subtitle, 1)
        top.addSpacing(10)
        self.scope = Segmented([("当前存档", "slot"), ("当前账号", "current"), ("全部账号", "all")], "current", seg_width=76)
        tip(self.scope, SCOPE_NOTE)
        top.addWidget(self.scope)
        top.addSpacing(12)
        self.btn_run = RButton("执行", self.start, "primary", width=68)
        top.addWidget(self.btn_run)
        top.addSpacing(8)
        self.btn_stop = RButton("停止", self._stop_or_resume, "stop", width=60)
        self.btn_stop.set_enabled(False)
        tip(self.btn_stop, "停止：只停现在选中的账号\n继续：从上次停下的地方接着做；重新点“执行”就从头做")
        top.addWidget(self.btn_stop)
        top.addSpacing(10)
        return top

    def _build_pages(self) -> Any:
        """页面切换条（日常 / 活动 / 周常 / 日志）和叠在一起的各页（另有定时页、还没有账号时的那一页）。"""
        bar = hbox()
        self.page = Segmented([("日常", "tasks"), ("活动", "limited"), ("周常", "weekly"), ("日志", "log")], "tasks", self._show_page, seg_width=88)
        bar.addWidget(self.page)
        bar.addSpacing(12)
        self.btn_one = RButton("", self._run_picked, "link")  # 点了任务名才出现：只做选中的这一个
        self.btn_one.set_enabled(False)
        bar.addWidget(self.btn_one)
        bar.addStretch(1)
        self.stack = QStackedWidget()
        self.pages: dict[str, QWidget] = {}
        self.page_lays: dict[str, QVBoxLayout] = {}
        self.folds: dict[str, Folds] = {}  # 各页展开收起的动画
        for key in ("tasks", "limited", "weekly", "global"):  # global：账号栏最上面的“定时”，不在页签里
            self.pages[key], self.page_lays[key] = scroll_page()
            self.page_lays[key].setContentsMargins(0, 0, 0, 4)
            steady_width(self.pages[key], self.page_lays[key])
            self.folds[key] = Folds(self.pages[key])
            self.stack.addWidget(self.pages[key])
        for key, page in (("log", QWidget()), ("empty", self._build_empty())):
            self.pages[key] = page
            self.stack.addWidget(page)
        return bar

    def _build_empty(self) -> QWidget:
        """还没有账号时的主区域：一句话和“添加账号”，不摆一堆点了没用的开关。"""
        page = QWidget()
        col = vbox(page, spacing=8)
        col.addStretch(2)
        col.addWidget(label("还没有账号", 14, bold=True), 0, Qt.AlignHCenter)
        col.addWidget(label("添加 4399 账号后，在这里选每天做什么", 10, SUB), 0, Qt.AlignHCenter)
        col.addSpacing(10)
        col.addWidget(RButton("添加账号", self.add, "primary", width=110, height=34), 0, Qt.AlignHCenter)
        col.addStretch(3)
        return page

    def _build_pickup_bar(self) -> QWidget:
        """不拾取（按存档）：选中的掉落种类留在地上。"""
        roww = TaskRow()
        row = hbox(roww, spacing=6, margins=(ROW_INSET, 0, ROW_INSET, 0))
        row.addWidget(label("不拾取"))
        row.addWidget(hint(PICKUP_NOTE))
        row.addStretch(1)
        for key, text in pickup.OPTIONS:
            chip = self.pickup_chips[key] = Chip(text, False, lambda k=key: self.toggle_pickup(k), width=78, height=22, on_card=True)
            row.addWidget(chip)
        return roww

    def _task_grid(self, page: QVBoxLayout, title: str, note: str = "") -> QGridLayout:
        """一块任务：灰色小标题（和页签同名的不写） + 圆角卡片；返回卡片里两列等宽的网格。"""
        if title:
            page.addLayout(section_head(title, note))
        card = Card(*PAD)
        grid = two_columns(card)
        page.addWidget(card)
        page.addSpacing(8)
        return grid

    def _name_label(self, tid: str, title: str, clickable: bool = True) -> QLabel:
        name = self.task_labels[tid] = label(title)
        if clickable:
            name.setCursor(Qt.PointingHandCursor)
            name.setMinimumWidth(measure(font(10, True), title))  # 选中时变粗，旁边的不跟着挪
            self._mark_name(tid)
        return name

    def _mark_name(self, tid: str) -> None:
        """选中的任务名变蓝变粗。"""
        on = tid == self.picked_task
        set_fg(self.task_labels[tid], self._name_color(tid, on))
        self.task_labels[tid].setFont(font(10, on))

    def _build_task_page(self, page: QVBoxLayout, specs_in: list[core.TaskSpec], group_of: Callable | None = None) -> None:
        """group_of：自定义分块（活动页用）。"""
        groups: dict[str, list[core.TaskSpec]] = {}
        for spec in specs_in:  # 要选存档的账号级任务单开一块
            groups.setdefault(group_of(spec) if group_of else ONCE if spec.account_wide else spec.group, []).append(spec)
        for found in groups.values():
            found.sort(key=lambda sp: (row_kind(sp), *layout_key(sp, LAYOUT)))
        for g in sorted(groups, key=lambda g: GROUP_ORDER.index(g) if g in GROUP_ORDER else len(GROUP_ORDER)):
            grid = self._task_grid(page, "" if g in TAB_GROUPS else g, GROUP_NOTES.get(g, ""))  # 每组占满一行，组内任务排两列
            for j, spec in enumerate(groups[g]):
                grid.addWidget(self._task_row(spec), j // 2, j % 2)

    def _task_row(self, spec: core.TaskSpec) -> TaskRow:
        roww = self.task_rows[spec.id] = TaskRow(lambda t=spec.id: self.pick_task(t))  # 点任务名/空白处选中，开关和按钮不受影响
        roww.set_picked(spec.id == self.picked_task)  # 活动页会重新搭
        row = hbox(roww, margins=(ROW_INSET, 0, ROW_INSET, 0))
        row.addWidget(self._name_label(spec.id, spec.title))
        row.addSpacing(8)
        row.addStretch(1)
        if spec.reserve and spec.id not in self.reserve_ids:  # 留次数的任务：养成周开始前几天名字变红
            self.reserve_ids.append(spec.id)
        if spec.modes and not (spec.choices and spec.choices.mode_inside):  # 选择框内配置的档位不在任务行重复显示
            seg = self.mode_vars[spec.id] = Segmented([(text, value) for value, text in spec.modes], spec.default_mode,
                                                      lambda s=spec: self.save_mode(s), seg_width=38, height=22, size=9)
            if spec.mode_note:
                tip(seg, spec.mode_note)
            if any(v == arena.TARGET for v, _ in spec.modes):  # 选了“指定”才出现打谁；放在分段左边，出来时正在点的分段不挪地方
                box = QWidget()
                self.foe_rows[spec.id] = (box, self._row_picker(hbox(box), lambda s=spec: self.choose_target(s)))
                box.setVisible(False)
                tip(box)  # 停上去看完整的对手（refresh_targets）
                row.addWidget(box)
            row.addWidget(seg)
            row.addSpacing(10)
        if spec.choices:
            self.summaries[spec.id] = self._row_picker(row, lambda s=spec: self.choose(s))
        if spec.id == refine.ID:  # 自动洗练：点“选择”进去分法宝 / 羽毛 / 阵法三块
            self.refine_lbl = self._row_picker(row, self.open_refine)
        if spec.id == double11_dog.ID:  # 狗卡多号轮转：选哪些号参加、谁集卡（全局设置，不分存档）
            self.dog_lbl = self._row_picker(row, self.open_dog_pool)
        if spec.account_wide and spec.id != boss_raid.WORLD_ID:  # 世界Boss的存档并入选择摘要，入口在选择框内
            self.wide_labels[spec.id] = self._row_picker(row, lambda s=spec: self.choose_save(s))
        self.task_vars[spec.id] = Switch(False, self.save_tasks)
        row.addWidget(self.task_vars[spec.id])
        return roww

    def _row_picker(self, row: Any, command: Callable[[], None]) -> QLabel:
        """行上“选了什么 ›”：点它打开选择。窗口窄时末尾省略。"""
        summary = PickLabel(command)
        row.addWidget(summary)
        row.addSpacing(10)
        return summary

    def _build_tidy_bar(self, page: QVBoxLayout) -> None:
        """日常页最下面：不是任务，是执行时顺带怎么做。"""
        card = Card(*PAD)
        rows = card.box()
        roww = self.task_rows[warehouse_sync.ID] = TaskRow(lambda: self.pick_task(warehouse_sync.ID))  # 和任务行一样：点名字选中，再点页签右边的“只执行”单独做一次
        right = hbox(roww, margins=(ROW_INSET, 0, ROW_INSET, 0))
        right.addWidget(self._name_label(warehouse_sync.ID, warehouse_sync.ID))
        right.addSpacing(6)
        right.addWidget(hint(TIDY_NOTE))
        right.addStretch(1)
        self.tidy_box = QWidget()  # 开了才显示，在名字和开关之间
        box = hbox(self.tidy_box, spacing=5, margins=(0, 0, 12, 0))
        box.addWidget(label("每", 9, SUB))
        self.tidy_every = Field("0", width=38, height=22, on_change=self.save_tidy, most=999, blank="0")
        box.addWidget(self.tidy_every)
        box.addWidget(label("个任务一次", 9, SUB))
        right.addWidget(self.tidy_box)
        self.tidy_on = Switch(False, self._tidy_toggled)
        right.addWidget(self.tidy_on)
        rows.addWidget(roww)
        rows.addWidget(self._build_pickup_bar())
        page.addWidget(card)
        self._tidy_toggled(save=False)

    def _tidy_toggled(self, save: bool = True) -> None:
        self.tidy_box.setVisible(self.tidy_on.get())
        if save:
            self.save_tidy()

    def save_tidy(self) -> None:
        """开关 + 间隔存进当前存档（每个存档各自的）。"""
        if self.current is None or self._loading_tidy:
            return
        self.store.save_cfg(self._acc(), self.slot)["tidy"] = {"on": self.tidy_on.get(), "every": int(self.tidy_every.get() or 0)}
        self.store.save()

    def _load_tidy(self, sv: dict) -> None:
        cfg = sv.get("tidy") if isinstance(sv.get("tidy"), dict) else {}
        self._loading_tidy = True
        self.tidy_on.set(bool(cfg.get("on")))
        self.tidy_every.set(str(cfg.get("every", 0)))
        self._loading_tidy = False
        self._tidy_toggled(save=False)

    def _show_page(self) -> None:
        self.stack.setCurrentWidget(self.pages["global" if self.global_view else "empty" if self.current is None else self.page.get()])
        self._show_pick()

    def pick_task(self, tid: str) -> None:
        self.picked_task = None if self.picked_task == tid else tid  # 再点一次取消
        for t in self.task_labels:
            self._mark_name(t)
        for t, row in self.task_rows.items():
            row.set_picked(t == self.picked_task)
        for card in self.weekly_cards:
            card.pick(self.picked_task)
        self._show_pick()

    def _show_pick(self) -> None:
        """页签右边的“只执行「某任务」”：选中的任务就在这一页才有；换到别的页先收起，换回来还在。"""
        tid = self.picked_task
        if tid is not None:
            self.btn_one.set_text(f"只执行「{self._title(tid)}」")
        self.btn_one.setVisible(tid is not None and self.stack.currentWidget().isAncestorOf(self.task_labels[tid]))
        self.btn_one.set_enabled(tid is not None and self._can_task())

    def _name_color(self, tid: str, picked: bool) -> str:
        if tid == refine.ID and tid in self.idle_red:
            return WARN
        if picked:
            return ACCENT
        if tid in self.red_tasks | self.idle_red:
            return WARN
        return SUB if tid in self._limited_sig else TEXT

    def _title(self, tid: str) -> str:
        from .. import globalcfg
        if kind := globalcfg.kind_of(tid):
            return globalcfg.TITLES[kind]
        return self.specs[tid].title if tid in self.specs else "登录" if tid == "login" else tid  # 登录、同物归库不在任务表里

    def _run_picked(self) -> None:
        if self.picked_task:
            self.start(only=self.picked_task)
