"""主窗口（PySide6，macOS 风格）的入口。界面只做三件事：编辑账号/勾选任务、启动后台线程、显示日志。业务逻辑全在 core/tasks。

控件和设计令牌在 widgets/，日志表在 logtable.py，对话框在 dialogs.py；主窗口按职责分在 mainwin/ 下，这里把它们拼成 App。
工作线程不碰界面：它们把事件放进 events 队列，主线程取出来（_pump，见 mainwin/events.py：放进来就叫醒它，另有定时器每 100 毫秒看一次）按 `_on_<事件名>` 分发。
"""

from __future__ import annotations

import os
import sys
import threading
from typing import Any, Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from . import cli, core, data, run_records, login, runner, tablesync, timerlog, timings
from .dialogs import ChoiceDialog
from .mainwin.accounts import AccountsMixin
from .mainwin.autoconfig import AutoConfigMixin
from .mainwin.boat import BoatMixin
from .mainwin.choices import ChoicesMixin
from .mainwin.events import EventQueue, EventsMixin
from .mainwin.globalpage import GlobalMixin
from .mainwin.limited import LimitedMixin
from .mainwin.logpage import LogPageMixin
from .mainwin.opening import OpeningMixin
from .mainwin.pages import PagesMixin, WeeklyCard
from .mainwin.parts import FocusDrop, FoldNote, FoldRow, TaskRow
from .mainwin.petcard import PetCardMixin
from .mainwin.uidcard import UidCardMixin
from .mainwin.rules import TITLE, Job
from .mainwin.control import ControlMixin
from .mainwin.running import RunningMixin
from .mainwin.phone import PhoneMixin
from .mainwin.settings import SettingsMixin
from .mainwin.timers import TimersMixin
from .store import Store
from .tasks import teacher_trial
from .taskdef import STATUS_LABEL
from .widgets import Chip, ClockField, Field, RButton, Segmented, Switch, apply_theme, close_dialogs, hbox, notice, repaint_after_show


FILL_AFTER = 50  # 毫秒：窗口显示后隔这么久再补任务说明，让第一帧先画出来


class App(AccountsMixin, GlobalMixin, PagesMixin, LogPageMixin, LimitedMixin, AutoConfigMixin, TimersMixin, ChoicesMixin, BoatMixin, PetCardMixin, UidCardMixin,
          ControlMixin, RunningMixin, SettingsMixin, PhoneMixin, OpeningMixin, EventsMixin, QWidget):
    def __init__(self, *, background: bool = False, store: Store | None = None, quick: bool = False) -> None:
        """store：接着用已经读好的设置（换数据表重建窗口）。quick：任务说明这类文字先空着，窗口出来以后再 fill_texts。"""
        super().__init__()
        repaint_after_show(self)
        self.background = background
        self._system_timers = False  # main 开启；离屏构造窗口时不改系统任务
        self._schedule_busy = False
        self._schedule_applied: bool | None = None
        self.setWindowTitle(TITLE)
        self.resize(1060, 810)  # 日常页默认大小下刚好不用上下滑
        self.setMinimumSize(820, 520)
        self.store = Store() if store is None else store
        self._hold_texts = quick
        run_records.maintain_all(self.store.path.parent)
        self.specs = core.named_tasks()
        self._init_state()
        self._own_hooks()
        self.remember_clocks()  # 之后改定时设置时和它比
        self._build()
        self._restore_ui()
        self.refresh_accounts()
        self._focus_drop = FocusDrop(self)
        QApplication.instance().installEventFilter(self._focus_drop)
        self._sync_stop_btn()  # 上次暂停留下的断点：重启后也显示“继续”
        self._timer = QTimer(self)
        # 排队调用：事件处理里弹模态框时定时器照样触发，弹窗的嵌套循环里继续收事件（直连的话 Qt 不会在槽没返回时再触发同一个定时器，
        # 弹窗不关，执行结束、日志、命令行在等的结果全卡住）
        self._timer.timeout.connect(self._pump, Qt.ConnectionType.QueuedConnection)
        self._timer.start(100)
        self.events.win = self  # 窗口搭好了才让新事件叫醒它

    def _own_hooks(self) -> None:
        """别的模块要问界面的地方都指到这个窗口。"""
        teacher_trial.DIRECTORY = self._other_saves
        login.captcha_solver = self._ask_captcha
        runner.on_clock = lambda now: self.events.put(("clock", now))  # 执行任务进角成功：看要不要顺带识别结束的活动
        timings.listener = lambda *spent: timings.write(self.store.path, *spent)

    def _init_state(self) -> None:
        self.events = EventQueue()
        self._init_control()
        self.jobs: list[Job] = []  # 正在后台跑的执行；不同登录账号可以同时各有一个
        self._busy_sig: tuple | None = None  # 上次刷按钮时的（账号, 忙, 能插任务, 有执行）
        self.task_vars: dict[str, Switch] = {}
        self.task_labels: dict[str, QLabel] = {}
        self.task_rows: dict[str, TaskRow] = {}  # 日常、活动页上的任务行：选中的那一行整行变色
        self.wide_labels: dict[str, QLabel] = {}  # 账号级任务行上的“存档 n”摘要
        self.wide = {s.id: s.default for s in self.specs.values() if s.account_wide}
        self.picked_task: str | None = None  # 点选中的任务，供“只执行「X」”使用
        self.summaries: dict[str, QLabel] = {}
        self.count_vars: dict[str, Field] = {}  # 周常页行上的“次数”输入框
        self.weekly_vars: dict[str, Switch] = {}  # 周常页行上的开关：“自动配置并执行”和周常定时只做打开的（存在存档的 "weekly"）
        self.reserve_ids: list[str] = []  # 要留次数的任务（周常页）：留次数期内任务名变红
        self.red_tasks: set[str] = set()  # 现在任务名要显示成红色的任务
        self.idle_red: set[str] = set()  # 自动洗练：法宝已达标，或其他块达标 / 全锁且还有免费次数 → 任务名标红
        self.weekly_cards: list[WeeklyCard] = []  # 周常页上装任务的几块卡片：选中的那一项自己画底色
        self.exec_btns: dict[str, RButton] = {}  # 会登录的小按钮（自动配置、读取、兑换、查询…）：账号正忙时变灰
        self._loading_counts = False
        self._loading_tidy = False
        self._loading_pet = False
        self.pet_stars: dict[int, Switch] = {}  # 宠物捕捉筛选：星级开关
        self.pet_groups: dict[int, QWidget] = {}  # 各星级的范围框，开关开了才显示
        self.pet_fields: dict[str, Field] = {}  # 宠物捕捉筛选：数值框，键 s1.hp / s2.atk …
        self._run_after_auto: list[tuple[dict[str, Any], int]] = []  # “自动配置并执行”：这些（账号条目, 存档）读完后接着执行周常任务
        self.boat_says: dict[int, QLabel] = {}  # 时光之舟模块：目标 id → 名字后面的灰字
        self.boat_vars: dict[int, Field] = {}  # 时光之舟模块：每个目标自己的兑换次数
        self.boat_names: dict[int, QLabel] = {}  # 时光之舟模块：目标名（本周兑换次数该用了还没用完 = 红色）
        self.timed_left: dict[tuple[str, str], tuple[dict[str, Any], set[tuple[tuple, str]]]] = {}  # 合并执行里跟着别的一起做的定时项（登录名, 定时队列 id）→ (账号条目, 还没做的 {(执行项 key, 任务)})，见 timers._run_timed
        self.timed_items: dict[tuple, list[tuple[dict[str, Any], int | None, str]]] = {}  # 定时开始的执行项（Account.key）→ [(账号条目, 存档, 任务 id)]，合并执行时有几条：登录时网络失败要约重试
        self.schedule_status: QLabel | None = None  # 定时页顶上的后台登记状态（定时页每次进来重建）
        self._schedule_text, self._schedule_error = "后台定时尚未登记", False
        self.timer_queue: list[tuple[dict[str, Any], int | None, str]] = []  # 到点了还没开始的（账号正在执行，等它结束）
        self._timer_checked = 0.0
        self._global_checking = False  # 按养成周：有没有正在后台看游戏更新了没有（后台进程靠它判断这轮做完没有）
        self._growth_checking: set[str] = set()  # 正在看的定时项（周常 / 上古蛮荒）
        self._net_ok_until = 0.0  # 定时补做前确认过联网：到这个时刻（monotonic）以前不再查
        self._net_wait_since: float | None = None  # 开始等联网的时刻
        self._net_checked = -1e9
        self._net_checking = False
        self._net_noted = False  # 这一轮“还没联网”已经记过一条
        self.global_view = False  # 主区域正在显示定时页（账号栏最上面那一行）
        self.global_clocks: dict[str, ClockField] = {}  # 展开过的定时项的时间框
        self.timer_open: str | None = None  # 定时页现在展开着哪一项
        self.timer_rows: dict[str, FoldRow] = {}
        self.timer_says: dict[str, tuple[QLabel, QLabel]] = {}  # 定时项 → 外面那行的（什么时候, 谁来做）
        self.global_status: FoldNote | None = None
        self._loading_global = False
        self.todos: dict[tuple[tuple, str], tuple[str, str, str]] = {}  # (执行项的 Account.key, 任务 id) -> (显示名, 任务名, 待处理说明)：执行结束时在“执行完了”前各记一行
        self.timed_names: set[tuple] = set()  # 定时开始的执行里的执行项（Account.key）：它们的每条结果都记进定时记录（timerlog），执行结束时去掉
        self.timed_inserted: set[tuple[tuple, str]] = set()  # 定时插进别的执行里的（执行项的 Account.key, 任务 id）：只记这个任务，出了结果就去掉
        self._guess_host: ChoiceDialog | None = None  # 点了“估伤”、正在等结果的选择框
        self.mode_vars: dict[str, Segmented] = {}  # 行上点按选择的模式（扫荡/手打）
        self.foe_rows: dict[str, tuple[QWidget, QLabel]] = {}  # 竞技场 / 斗宠：选了“指定”才出现的（对手摘要 + “对手”按钮，摘要）
        self.pickup_chips: dict[str, Chip] = {}
        self._names: dict[str, dict[int, str]] = {}
        self.current: int | None = None
        self._slot = 1  # 当前账号正在查看/编辑的存档
        self.acc_slots: dict[str, int] = {}  # 账号 → 它自己选的存档（默认 1）
        self.limited_specs: list[core.TaskSpec] = []
        self._limited_sig: set[str] = set()
        self._version_checked = 0.0  # 上次看“线上版本要不要重读”的时刻（time.monotonic）
        self._version_reading = False  # 后台正在重读线上版本
        self._week_tried: str | None = None  # 已经去读过养成周的那个线上新版本（读不到也不每分钟重试，等缓存过期）
        self._outdated: str | None = None  # 已经提醒过“游戏已更新，请重启”的那个线上版本
        self._code_checked = 0.0  # 上次看代码改过没有的时刻（time.monotonic）
        self._code_seen: dict | None = None  # 看到的改过的代码（None = 没改过）
        self._code_since = 0.0  # 从什么时候起没再变
        self._code_ok: bool | None = None  # 这份代码能不能载入（None = 还没试完）
        self._code_testing = False
        self._update_busy = False  # 程序更新：正在检查或下载（mainwin/settings.py）
        self.settings_dlg: Any = None  # 打开着的设置窗口

    def _build(self) -> None:
        row = hbox(self)
        row.addWidget(self._build_sidebar())
        row.addWidget(self._build_main(), 1)

    def closeEvent(self, e: Any) -> None:
        close_dialogs()
        try:
            self._save_ui()
        finally:
            if self.timed_names or self.timed_inserted or self.timer_queue or self._schedule_busy:
                # 到点执行 / 登记还没结束时关窗口：做完再退出，保留排队项和落盘日志。
                self.background = True
                QApplication.instance().setQuitOnLastWindowClosed(False)
            e.accept()


def main(*, background: bool = False) -> None:
    app = QApplication(sys.argv)
    apply_theme(app)
    app.setQuitOnLastWindowClosed(not background)
    from .instance import Instance
    from .store import settings_path
    instance = Instance(settings_path(), app)
    if not instance.acquire():
        if not instance.send("tick" if background else "show"):
            text = "程序已有实例正在启动或退出，请稍后重试；未启动第二份执行。"
            timerlog.write("—", "定时" if background else "系统", STATUS_LABEL["error"], text)
            if not background:
                notice(None, "程序正在运行", text)
        return
    pending: list[str] = []
    shown: list[App] = []

    def command(kind: str) -> None:
        if not shown:
            pending.append(kind)
            return
        win = shown[0]
        if kind == "show":
            win._bring_up()
        else:
            win._tick_timers()

    try:
        instance.listen(command)
        _main_window(app, background, shown, pending, command)
        if not shown:
            # 授权取消/失败时 _main_window 会提前返回；不要留下无窗口事件循环和实例锁。
            return
    except Exception as exc:
        from .store import StoreUnreadable
        if not background and isinstance(exc, StoreUnreadable):
            notice(None, "设置文件读不了", str(exc))
            return
        if not background:
            raise
        timerlog.write("—", "定时", STATUS_LABEL["error"], f"后台启动失败：{type(exc).__name__}: {exc}")
    finally:
        cli.unpublish(os.getpid())
        instance.close()


def _licensed(background: bool) -> bool:
    """授权有效才往下走；后台定时没有界面，只记一行日志。"""
    if not background:
        from . import license_ui
        return bool(license_ui.ensure_licensed())
    from . import license
    licensed = license.default()
    if licensed is None or licensed.check():
        return True
    timerlog.write("—", "定时", STATUS_LABEL["error"], "程序尚未激活或授权失效，请打开程序处理，未执行定时任务")
    return False


class _Opener:
    """开窗口、换窗口：先用本地的数据表开出来；换了数据表就照原样重建一个，新表用不了就退回去。
    ``shown`` 是现在这个窗口（空 = 还没开），main 里收命令的也看它。"""

    def __init__(self, background: bool, shown: list[App]) -> None:
        self.background, self.shown = background, shown
        self.notes: list[str] = []  # 窗口出来以前的说明先攒着
        self.gate = threading.Lock()

    def note(self, text: str) -> None:
        """记一行说明。同步线程、后台的对比线程都会调：窗口出来以后交给界面线程记进日志。
        不往终端写：Windows 终端暂停 / 选中文字时 WriteConsoleW 可能一直阻塞。"""
        with self.gate:
            if self.shown:
                self.shown[0].events.put(("note", text))
            else:
                self.notes.append(text)

    def show_first(self, win: App) -> None:
        with self.gate:
            self.shown.append(win)
            for text in self.notes:
                win._add_log("", "数据更新", "info", text)

    def use_bundled(self, exc: data.DataError) -> None:
        """新表结构变了、连界面都搭不起来：退回程序自带的那一版。源码运行没有自带的，照常报错。"""
        if data.BASELINE_ROOT is None:
            raise exc
        self.note(f"新数据表不能用，已退回程序自带的版本：{exc}")
        tablesync.use_bundled()

    def build(self, **how: Any) -> App:
        try:
            return App(background=self.background, **how)
        except data.DataError as exc:
            self.use_bundled(exc)
            return App(background=self.background, **how)

    def reopen(self, change: Callable[[], None]) -> bool:
        """换一版数据表，照原样重建窗口。新表用不了就换回来，原来的窗口留着。"""
        old, root, baseline = self.shown[0], data.TABLE_ROOT, data.BASELINE_ROOT
        old._save_ui()
        try:
            change()
            win = self.build(store=old.store)
            win.take_over(old)
        except Exception as exc:
            data.use(root, baseline)
            self.note(f"新数据表用不了，先用原来的：{type(exc).__name__}: {exc}")
            return False
        with self.gate:
            self.shown[0] = win
        if old.isVisible():  # 最小化着的还是最小化；用户正在用别的程序就不抢到前面来
            win.setWindowState(old.windowState() & ~Qt.WindowActive)
            win.setAttribute(Qt.WA_ShowWithoutActivating, not old.isActiveWindow())
            win.show()
        old.retire()
        return True

    def renew(self) -> None:
        """后台查到了新的数据表：换上。"""
        if self.reopen(lambda: tablesync.switch(self.note)):
            self.shown[0].check_done()
        else:
            self.shown[0].keep_tables()

    def fill(self) -> None:
        """窗口显示以后补任务说明；这时才发现表不能用，也退回自带的重建。"""
        try:
            self.shown[0].fill_texts()
        except data.DataError as exc:
            if data.BASELINE_ROOT is None:
                raise
            failed = exc
            self.reopen(lambda: self.use_bundled(failed))


def _main_window(app: QApplication, background: bool, shown: list[App], pending: list[str], command: Callable[[str], None]) -> None:
    if not _licensed(background):
        return
    opener = _Opener(background, shown)
    # 源码运行：数据表、主客户端更新到线上当前版本；打包后的程序：只把新数据表下载到用户数据目录。失败沿用本地
    if background:
        tablesync.sync_at_start(opener.note)  # 只等有限的时间：连不上时用本地的表
    else:
        tablesync.use_downloaded(opener.note)  # 先用本地最新的表把窗口开出来，更新放后台检查（mainwin/opening.py）
    win = opener.build(quick=not background)
    if background:
        try:
            opener.note(tablesync.describe())
        except Exception as exc:  # 只是一行说明，不能因为它开不了窗口
            opener.note(f"没读出现在用的是哪一版游戏数据（{type(exc).__name__}: {exc}）")
    opener.show_first(win)
    if background:
        win._start_control()  # 本机控制接口（python -m zmxy.cli）
    else:
        win.check_tables(opener.note, opener.renew)
        win.show()
        later = QTimer(singleShot=True, interval=FILL_AFTER)  # 归这个函数：事件循环一结束就跟着取消，不会对着已经关掉的窗口补字
        later.timeout.connect(opener.fill)
        later.start()
    for kind in pending:
        command(kind)
    win._tick_timers()
    app.exec()


if __name__ == "__main__":
    from .entry import main as entry_main
    entry_main()
