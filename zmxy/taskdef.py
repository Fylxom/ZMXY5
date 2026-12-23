"""任务的定义：结果类型、异常、@task 注册表和显示 / 执行顺序。

每个任务是一个独立函数，用 ``@task`` 注册，并**声明**自己会用到的路由：
``reads``（只读）与 ``writes``（会改变游戏状态）。发包时按声明检查，见 session.py。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping

from . import protocol as p
from .checks import whole

if TYPE_CHECKING:
    from .context import TaskContext

# ---------------------------------------------------------------- 结果类型

SUBMITTED, SKIPPED, BLOCKED, ERROR, UNCERTAIN = (
    "submitted", "skipped", "blocked", "error", "uncertain",
)
PAUSED = "paused"  # 需要用户处理后继续（如背包满）：停掉本次所有任务，断点保存，点“继续”从这里接着跑
FORCE_STOP_HINT = "已强制停止（用户确认）：正在进行的操作结果未知，请登录游戏核对"
BAG_FULL_HINT = "背包空间不足，已停止所有任务，请清理背包后点「继续」"
BAG_FULL_WORDS = ("背包空间不足", "背包不足", "背包已满", "背包满", "背包容量不足", "物品栏已满", "道具栏已满",
                  "背包格子")  # “请预留1个材料背包格子”：2026-12-23 账号1 存档1 噩梦翻牌真机见到
KICK_WORDS = ("服务器踢出了当前会话", "Pomelo 连接尚未完成握手")  # 被顶号后：先收到踢出包，之后再发请求就是“尚未完成握手”
PROGRESS = "progress"  # 仅用于 emit 的实时进度，不是任务的最终结果，不会出现在 run_account 的返回值里
TODO = "todo"  # 待处理：要用户自己去做的事（如换采集材料）。只是日志里的提醒行，不是任务结果，不暂停、不影响后面的任务（见 TaskResult.todo）
STATUS_LABEL = {  # 状态的中文名：电脑界面（日志、定时记录、控制接口）和手机执行器（run.py）共用
    "progress": "进行中", "submitted": "已完成", "skipped": "跳过",
    "blocked": "没做完", "error": "出错", "uncertain": "结果未知", "info": "信息", "paused": "已暂停", "todo": "待处理",
}


def is_bag_full(text: object) -> bool:
    return any(w in str(text) for w in BAG_FULL_WORDS)


def is_kicked(text: object) -> bool:
    return any(w in str(text) for w in KICK_WORDS)


def is_buy_cooldown(exc: object) -> bool:
    """商店说“购买 CD 中，请稍后再试”：等几秒再买就行，没有买成。"""
    text = str(exc).casefold().replace(" ", "")
    return "购买cd中" in text and "请稍后再试" in text


RECHECK = "?left"  # 断点进度里的“见证”键后缀：{关卡 id}?left = 开这一场之前服务器还剩几次（见 dungeon.run_level）
WITNESS = "n" + RECHECK  # 不分关卡的任务用的见证：开这一次（场）之前服务器还剩几次
KICK_RECHECK_HINT = "被顶号时这一场有没有算数，点「继续」后按服务器上的剩余次数自动判断（少了 = 算数，不重打；没少 = 重打）"


def has_recheck(progress: Mapping[str, Any] | None) -> bool:
    """断点进度里有没有“见证”：有 = 被打断的那一步，接着做时任务自己能按服务器次数判断要不要重做。"""
    return bool(progress) and any(str(k).endswith(RECHECK) for k in progress)


KICK_UNSURE_HINT = "被顶号时这一步的请求已经发出、没等到结果：点「继续」前先在游戏里看一眼这个任务做没做成；同账号其他任务照常接着做"


def kicked_unsure(r: "TaskResult") -> bool:
    """被顶号时写请求结果未知：同账号照暂停处理（进断点），只有这一个任务在继续前要用户核对（store.RESUME_UNSURE）。"""
    return r.status == UNCERTAIN and KICK_UNSURE_HINT in r.detail


@dataclass(frozen=True)
class TaskResult:
    task: str
    status: str
    detail: str = ""
    profile: Mapping[str, Any] | None = None  # 要写回账号设置的信息（如幻兽列表，供界面选择），不影响状态判断
    progress: Mapping[str, int] | None = None  # 副本任务各关已结算次数 {关卡 id: 次数}（含断点前的）；暂停时存进断点，继续时扣掉
    pending: bool = False  # 任务还有后续：运行中显示“进行中”；中断收束后仍保留标记供断点判断
    todo: str = ""  # 要用户自己处理的事：界面在这次执行的“结束”前另记一行“待处理”，不影响状态判断
    account_profile: Mapping[str, Any] | None = None  # 要写回登录账号设置的信息（与存档 profile 分开）
    popup: Mapping[str, Any] | None = None  # 只在前台界面显示的结果弹窗数据，不写入设置或日志文件
    log: bool = True  # 事件层：仅补充已显示结果的资料时为 False，仍处理保存但不再新增日志
    retry_in: float | None = None  # 过这么多秒再重跑本任务（逃跑禁赛等）：执行器先做后面的任务，到时间再回来；配合 pending=True
    day_done: bool = False  # 这个存档今天的次数已经做满（按游戏每日上限）：定时“都做”时后面的场次不再登录


class UncertainOutcome(RuntimeError):
    """写请求可能已到达服务器但结果未知；调用方必须停止并让用户核对。

    故意不继承 AllianceError：任务里的 ``except AllianceError`` 不能把它当成普通失败吞掉。
    """


KICK_INTERLEAVED_HINT = "被顶号时正穿插着做别的任务，这个任务自己的请求还没发出：点「继续」接着做"


class InterleavedKick(UncertainOutcome):
    """穿插步骤（竞技场/斗宠手打、护送经书领奖发船，挂在 ``Session.hook`` 上）里被顶号。
    穿插的任务自己能按服务器状态重新判断，已经用 ctx.report 记成暂停；穿插点在当时那个任务的请求发出之前（``Session.pump``），
    那个任务自己没有结果未知的请求，执行器照暂停处理（和被顶号后下一个请求“尚未完成握手”一样）。
    owners：穿插的任务 id；异常落在它们自己的步骤里（收尾等船时穿插点触发）时，照它们自己的 recheck 处理。"""

    def __init__(self, message: str, owners: Iterable[str]) -> None:
        super().__init__(message)
        self.owners = frozenset(owners)


class GuardViolation(p.AllianceError):
    """任务试图发送未声明的路由，或违反消费保护。"""


class ForceStop(BaseException):
    """用户确认的“强制停止”：像结束脚本一样立刻打断正在运行的任务。

    继承 BaseException：任务里的 ``except Exception`` / ``except AllianceError`` 吞不掉它；
    由 ``force_stop`` 在运行任务的线程里异步抛出。"""

# ---------------------------------------------------------------- 任务注册

@dataclass(frozen=True)
class Pick:
    """对话框里的一行附加选择。

    items 按账号（设置里的 dict）生成 [(值, 显示名)]；single=True 是下拉单选，
    否则是方块多选；top=True 放在材料网格上方；in_grid=True 时并入主网格。
    text=True 时使用自由文本输入框；integer=True 只对 number 输入框生效，
    用于要求非负整数的协议参数。
    """

    key: str                                                  # 结果存进 options[任务 id][key]
    label: str
    items: Callable[[Mapping[str, Any]], list[tuple[Any, str]]]
    single: bool = True
    top: bool = False
    default: Any = None                                       # 单选没存过时选中的值（None = “无”）
    blank: bool = True                                        # 单选下拉里是否有“无”这一项
    number: tuple[float, float] | None = None                 # 不为 None：这一行是数字输入框（下限, 上限），留空 = 不设；items 不用
    in_grid: bool = False                                     # 多选并入主网格；仍按 key 单独保存，适合把同一配置块的选项合在一起
    text: bool = False                                        # 自由文本输入框；items 仅为保持 Pick 的统一接口
    integer: bool = False                                     # number 输入框只接受整数

    def bad_number(self, value: Any) -> str | None:
        """数字输入框里填的不对 → 提示文字；没填、不是数字输入框 = None。"""
        if self.number is None or _blank(value):
            return None
        low, high = self.number
        good = whole(value) if self.integer else isinstance(value, (int, float)) and not isinstance(value, bool)
        return None if good and low <= value <= high else f"{self.label}请填 {low:g}–{high:g} 的{'整数' if self.integer else '数字'}，或留空"

    def bad_item(self, value: Any, cfg: Mapping[str, Any]) -> str | None:
        """下拉 / 方块里选了没有的项 → 提示文字；没选、不是选择行 = None。cfg：这个存档的设置。"""
        if self.number is not None or self.text or _blank(value):
            return None
        values = [x for x, _ in self.items(cfg)]
        if not values:  # 列表还不知道（没读过角色信息；手机上没有界面给的徒弟目录）：说不清对不对，不拦
            return None
        if self.single and not self.in_grid:
            return None if value in values else f"{self.label}没有这一项：{value}（choices 看能选的）"
        bad = [x for x in (value if isinstance(value, list) else [value]) if x not in values]
        return f"{self.label}没有这些：{'、'.join(map(str, bad))}（choices 看能选的）" if bad else None


@dataclass(frozen=True)
class Choices:
    """任务可选的项目（如关卡）。GUI 据此自动生成"选择"对话框，选择结果存进账号的 options[任务 id]。"""

    items: Callable[[], list[tuple[int, str]]] | None  # [(值, 显示名)]，按显示顺序；None = 没有网格，只有 picks
    noun: str = "关"
    times: bool = False                          # 是否有"每项次数"输入框
    times_max: int = 99                          # 次数上限
    times_default: int = 1                       # 输入框的初始值；留空 = 不执行
    option: str = "levels"                       # 选择结果在 options 里的键
    toggles: tuple[tuple[str, str], ...] = ()    # 对话框里的开关 [(options 里的键, 文字)]
    toggle_defaults: tuple[tuple[str, bool], ...] = ()  # 未保存过时的开关默认值 [(options 里的键, 默认值)]
    picks: tuple[Pick, ...] = ()                 # 网格下面的附加选择行
    load: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None  # 对话框“读取”按钮：登录后由角色信息算出要存进账号 profile 的内容
    cols: int = 5                                # 网格每行几个方块
    caption: str = ""                            # 网格上方的小标题
    limit: int = 0                               # 最多选几个；1 = 单选（点另一个会替换），0 = 不限
    note: str = ""                               # 附加选择行下面的说明（如推荐值）；“某个开关的文字：……”开头的一行写到那个开关下面
    pick_total: int = 0                          # 数字型单选行的总和上限（0 = 不限）
    mode_inside: bool = False                    # 任务的 modes 不放在行上，放进对话框里选（世界Boss 的低 / 中 / 高）
    extra: tuple[str, str] = ()                  # 对话框里多一个按钮：(文字, 主窗口上的方法名)，点了调 方法(对话框)
    actions: tuple[tuple[str, str], ...] = ()     # 选择框里的附加操作按钮（可多个）
    available: Callable[[int, Mapping[str, Any]], bool] | None = None  # (值, 存档 profile) → 网格里是否显示该项；profile 里没有所需信息时由函数自己决定（通常放行）
    button: str = "选择"                         # 任务行上打开选择框的按钮文字
    one_shot_toggles: tuple[str, ...] = ()          # 本次执行后自动关闭的开关键（必须属于 toggles）
    toggle_items: Callable[[Mapping[str, bool]], list[tuple[Any, str]]] | None = None  # 网格内容随开关变：{开关键: 开没开} → [(值, 显示名)]（代替 items）
    toggle_alias: Callable[[Any], Any] | None = None  # 开关变了以后已选的值不在新网格里：换成新网格里对应的值（九宫玄塔精英层 → 合并后的那一层）

    def times_label(self) -> str:
        return "次数" if self.items is None else f"每{self.noun}次数"

    def toggle_states(self, opt: Mapping[str, Any]) -> dict[str, bool]:
        """各开关现在开没开：没存过用默认值。"""
        defaults = dict(self.toggle_defaults)
        return {k: bool(opt.get(k, defaults.get(k, False))) for k, _ in self.toggles}

    def grid(self, opt: Mapping[str, Any]) -> list[tuple[Any, str]]:
        """网格现在有哪些格子：网格随开关变的，按 opt 里的开关。"""
        if self.toggle_items is not None:
            return self.toggle_items(self.toggle_states(opt))
        return self.items() if self.items is not None else []

    def over_total(self, opt: Mapping[str, Any]) -> str | None:
        """数字型单选行加起来超了 pick_total：返回提示文字（选择框里点选时也用它挡）。没填的行按它的默认值算。"""
        if not self.pick_total:
            return None
        total = sum(v for pk in self.picks if not pk.in_grid and whole(v := opt.get(pk.key, pk.default)))
        return f"三条船合计最多 {self.pick_total} 次" if total > self.pick_total else None

    def validate(self, opt: Mapping[str, Any], cfg: Mapping[str, Any], only: set[str] | None = None) -> str | None:
        """选项对不对：选择框点“完成”和命令行 set / run 共用这一份规则。错了返回提示文字，对了 None；不改 opt。
        cfg：这个存档的设置（附加选择的可选项、网格的 available 要看里面的 profile）。
        only：只查这些键（命令行只改几个键：存着的别的键不重查）；None = 全部查。"""
        def asked(key: str) -> bool:
            return only is None or key in only

        if self.times and asked("times") and not _times_ok(opt.get("times"), self.times_max):
            return f"{self.times_label()}请填 0–{self.times_max} 的整数（0 = 不执行）"
        picks = [pk for pk in self.picks if asked(pk.key)]
        for pk in picks:
            if why := pk.bad_number(opt.get(pk.key)):
                return why
        if picks and (over := self.over_total(opt)):
            return over
        for key, text in self.toggles:
            if asked(key) and key in opt and not isinstance(opt[key], bool):
                return f"{text}（{key}）要是 true / false"
        for pk in picks:
            if why := pk.bad_item(opt.get(pk.key), cfg):
                return why
        has_grid = self.items is not None or self.toggle_items is not None
        return self._bad_grid(opt, cfg) if has_grid and asked(self.option) and self.option in opt else None

    def _bad_grid(self, opt: Mapping[str, Any], cfg: Mapping[str, Any]) -> str | None:
        """网格里选的对不对。"""
        picked = opt[self.option]
        if not isinstance(picked, list):
            return f"{self.option} 要写成 [值, …]"
        profile = cfg.get("profile") or {}
        known = {v for v, _ in self.grid(opt)}
        bad = [v for v in picked if v not in known or (self.available is not None and not self.available(v, profile))]
        if bad:
            return f"没有这个{self.noun}：{'、'.join(map(str, bad))}"
        return f"最多选 {self.limit} 个" if self.limit and len(picked) > self.limit else None


def _blank(value: Any) -> bool:
    return value is None or value == ""


def _times_ok(value: Any, high: int) -> bool:
    """次数：0–上限的整数，留空也行（= 不执行）。"""
    return _blank(value) or (whole(value) and 0 <= value <= high)


@dataclass(frozen=True)
class TaskSpec:
    id: str
    title: str  # 跟着游戏换名字的（见 title_now）这里写没读到时用的
    run: Callable[["TaskContext"], TaskResult]
    reads: frozenset[str] = frozenset()
    writes: frozenset[str] = frozenset()
    spends: frozenset[str] = frozenset()  # 已审核的购买类路由（仅耗灵魂/物品，见 guard.py）
    group: str = "日常"
    default: bool = False
    choices: Choices | None = None
    first: bool = False  # 排在本次所有普通任务之前执行（如福禄寿）
    last: bool = False  # 排在本次所有普通任务之后执行（成长之路、限时任务：要等其他任务把进度做完）
    terminal: bool = False  # 任务排序里的最后一项之后执行；用于需等完整在线时长的收尾任务
    prelude: Callable[["TaskContext"], "TaskResult | None"] | None = None  # 前置步骤：在本次所有任务（含 first 任务）之前先执行；返回 TaskResult = 中止该任务（记录该结果，不再执行 run）
    account_wide: bool = False  # 一个登录账号只需做一次（与存档无关）：同账号的多个存档只在其中一个执行
    modes: tuple[tuple[str, str], ...] = ()  # 行上点按切换的模式 [(值, 文字)]，按显示顺序；存进 options[任务 id]["mode"]
    mode_default: str = ""  # 没存过时的模式；留空 = 第一项
    mode_note: str = ""  # 鼠标停在行上档位切换上时显示的说明
    finale: Callable[["TaskContext"], "TaskResult | None"] | None = None  # 收尾步骤（领取奖励）：本次所有普通任务做完后执行，早于 last 任务；返回的结果并入该任务已有的那一行
    times_max: int = 0  # >0：周常页该任务行上有“次数”输入框（存进 options[任务 id]["times"]，留空 = 不执行），值为上限
    times_default: int = 1  # 次数输入框没存过时的初始值；任务自己读 options 时也用同一个默认
    times_blank: int | None = None  # 清空次数框后自动填上的数；None = times_default。只管清空，不影响没存过的
    prelude_late: bool = False  # 前置步骤排在其他任务的前置步骤之后（竞技场/斗宠：要等接取日常/限时任务做完）
    window: Callable[[int], bool] | None = None  # 活动页的“识别”：服务器时间（秒）→ 活动是否还在档期内；None = 没有档期（一直显示在活动区）
    title_now: Callable[[], str] | None = None  # 名字每一季不一样的活动：从数据表读现在叫什么，见 named_tasks
    overnight: bool = False  # 不吃每日次数（刷益灵花、只读查询）：执行跨过 0 点也照常开始，见 daycut
    long_running: bool = False  # 一场要打几分钟的长线任务：运行中点“停止”要弹窗确认，确认后强制停止（见 force_stop）
    force_warning: str = ""  # 强制停止确认框里补充的后果说明
    hosts: bool = False  # 执行中会长时间等待（护送经书等船）：等的时候同一存档的其他任务可以插进来执行（见 inject）
    reserve: int = 0  # >0：这个任务的次数要留给第几个养成周（state.GROWTH_WEEKS 的序号 1–4）；该周开始前 4 天内界面上任务名变红，自动配置少填当天要留的次数（state.growth_reserve）
    reserve_gain: int = 1  # 留次数的任务每天涨几次（上限 = 5 天的量）：上古蛮荒每天 2 次、最多 10 次，要留的次数跟着翻倍
    auto: Callable[["TaskContext"], int | tuple | None] | None = None  # 周常页“自动配置”：登录后只读地算出这个存档现在拥有的最大次数；None = 读不到，不改输入框；返回元组 = 状态说明，原样交给界面（不是次数）
    defer_until: tuple[int, int] | None = None  # 服务器时间（servertime.clock）早于该时刻时，运行器先执行其他任务，到点后再执行
    after_saves: Callable[[int], bool] | None = None  # 服务器时间（秒）→ 今天要不要这样做：有同账号多个存档时，等它们各自的其他任务都结束后再登录一次执行（长在线等待）
    stage: Callable[["TaskContext"], "TaskResult | None"] | None = None  # 在线阶段（等在线时长再领奖）：本存档其他任务都做完、terminal 任务之前执行；同账号多个存档时，等所有存档的其他任务做完再重新登录做（和 after_saves 任务同一次登录）。结果并入该任务那一行
    needs: tuple[tuple[str, ...], ...] | None = None  # 必须选了才做的选项：每组里至少一个键不为空；None = 有网格就是网格那一项（见 unpicked）
    retired: bool = False  # 已弃用：界面上不显示，命令行里还能执行，名字后面注明（见 label）
    recheck: bool = False  # 被顶号打断后重跑能自己按服务器状态判断（开头重读次数 / 状态，被打断的那一步做成了就不会再做）：结果未知照暂停进断点，继续时不问用户
    keys: frozenset[str] = frozenset()  # 选择框 / 档位 / 次数框以外，任务代码自己读、用户可以设的选项名（指定对手的 target_uid……）；见 option_names

    @property
    def label(self) -> str:
        """命令行里显示的名字。"""
        return self.title + ("（已弃用）" if self.retired else "")

    def __post_init__(self) -> None:
        for name in ("reads", "writes", "spends", "keys"):
            object.__setattr__(self, name, frozenset(getattr(self, name)))
        object.__setattr__(self, "modes", tuple(self.modes))
        when = self.defer_until
        if when is not None and (not isinstance(when, tuple) or len(when) != 2 or any(type(v) is not int for v in when)
                                 or not 0 <= when[0] <= 23 or not 0 <= when[1] <= 59):
            raise ValueError(f"任务 {self.id} 的 defer_until 必须是有效的 (时, 分)")

    @property
    def option_names(self) -> frozenset[str]:
        """用户能设的全部选项名（2026-11-27 用户要求：命令行 set / run 写错名字直接报错，不默默存下）：
        选择框（网格、次数、开关、附加行）+ 档位 mode + 行上次数 times + keys。
        程序执行时自己注入的（resume_done、定时的 plan、狗卡轮转的 pool / labels / manual）不算，不让手动写。"""
        names = set(self.keys)
        ch = self.choices
        if ch is not None:
            if ch.items is not None:
                names.add(ch.option)
            if ch.times:
                names.add("times")
            names |= {k for k, _ in ch.toggles}
            names |= {pk.key for pk in ch.picks}
        if self.modes:
            names.add("mode")
        if self.times_max:
            names.add("times")
        return frozenset(names)

    @property
    def default_mode(self) -> str:
        return self.mode_default or (self.modes[0][0] if self.modes else "")

    def validate(self, opt: Mapping[str, Any], cfg: Mapping[str, Any] | None = None, only: set[str] | None = None) -> str | None:
        """这个任务的选项对不对（档位、周常页行上的次数、选择框里的各项，见 Choices.validate）：错了返回提示文字，对了 None。
        选择框和命令行 set / run 都用它，周常页行上的次数框直接按 times_max 拦；only、cfg 同 Choices.validate。"""
        def asked(key: str) -> bool:
            return only is None or key in only

        if self.modes and asked("mode") and "mode" in opt and opt["mode"] not in {v for v, _ in self.modes}:
            return f"{self.title} 的 mode 只能是 " + " / ".join(v for v, _ in self.modes)
        if self.times_max and asked("times") and not _times_ok(opt.get("times"), self.times_max):
            return f"次数请填 0–{self.times_max} 的整数（0 = 不执行）"
        return self.choices.validate(opt, cfg or {}, only) if self.choices is not None else None


def unpicked(spec: TaskSpec, opt: Mapping[str, Any] | None) -> bool:
    """该选的没选（关卡、祖巫、船只、徒弟……）：定时和“自动配置并执行”不做这个任务（任务自己也会因为没选跳过）。"""
    needs = spec.needs
    if needs is None:
        needs = ((spec.choices.option,),) if spec.choices is not None and spec.choices.items is not None else ()
    opt = opt or {}
    return any(all(opt.get(key) in (None, "", (), []) for key in group) for group in needs)


REGISTRY: dict[str, TaskSpec] = {}


def task(id: str, title: str, **options: Any):
    """注册任务；options 是 TaskSpec 的字段。"""
    def deco(fn: Callable[["TaskContext"], TaskResult]):
        if id in REGISTRY:
            raise ValueError(f"重复的任务 id: {id}")
        REGISTRY[id] = TaskSpec(id=id, title=title, run=fn, **options)
        return fn

    return deco


# 界面显示顺序（先到后，两列按行读）：没选项的在上，有选项的在下；执行以此为基准，再应用 first / account_wide / last / terminal 优先级
DISPLAY_ORDER = (
    "pet_elf", "monster_card",              # 没有任何选项的在上面：3 字
    "wish_pool", "treasure_cave",
    "free_maze", "pet_collection",          # 4 字
    "pet_trial", "pet_brawl_pve",
    "mystery_shop", "fairy_trial",
    "black_market",
    "growth_road", "quick_develop",         # 有选项的在下面：先是行上切换
    "arena", "pet_arena",
    "fulushou", "forest",
    "tree_king",                            # 选择 + 次数
    "wanxiang_tree",
    "nine_tower",
    "daily_quest", "ten_yama",              # 选择旁边没有摘要文字的放最后
    "fairy_feed", "union_warehouse",
    "refine",
    "dungeon_main", "dungeon_hidden",
    "dungeon_elite", "dungeon_nightmare",
    "teacher_trial", "teacher_trial_student",  # 周常页（两列按行读）：师徒成对
    "ten_jue", "demon_tower",
    "star_maze", "ancient_wilderness",
    "last_rewards", "tree_king_nightmare",
    "pet_brawl", "pvp_match", "pet_catch", "pet_cultivation", "garden",
    "union_boss", "world_boss", "uid_lookup",
    "time_boat", "time_boat_auto", "limited_time_shop", "speed_develop_gift", "fairy_flag_shop", "tongtian_consult",
    "tongtian_hire", "tongtian_escort",
    "shanfa_like", "alliance",              # 其他
    "teacher_teach", "teacher_learn",
    "month_card", "vip_gift",
    "group_signin",
    "double_drop", "online_welfare", "festival", "hallowmas", "double11_dog", "limited_quest", "login_gift",  # 活动页
    "cloud_ladder", "game_high_jump", "teacher_day", "three_hit", "mid_autumn_bobing",
    "golden_autumn", "cyclic_trial", "dragon_treasure", "relic_treasure", "danfang", "pet_cup_guess",
    "chapter_role",
    "bull_demon", "magic_dragon", "gm_spar",
)


_RANK = {task_id: i for i, task_id in enumerate(DISPLAY_ORDER)}


def display_rank(task_id: str) -> int:
    return _RANK.get(task_id, len(DISPLAY_ORDER))


def run_order(spec: TaskSpec) -> tuple[bool, bool, bool, bool, int]:
    """执行顺序：first 最前，其次账号级任务；last 靠后，terminal 在所选任务的最后。"""
    return not spec.first, spec.terminal, not spec.account_wide, spec.last, display_rank(spec.id)


def load_tasks() -> dict[str, TaskSpec]:
    """导入 tasks 包，触发各任务文件里的 @task 注册。"""
    from . import tasks  # noqa: F401

    return REGISTRY


def named_tasks() -> dict[str, TaskSpec]:
    """load_tasks，再把名字跟着游戏换的任务换成这一季的名字。界面、手机、命令行打开时（数据表已经选好）调一次。"""
    for tid, spec in list(load_tasks().items()):
        if spec.title_now is not None and (title := spec.title_now()) != spec.title:
            REGISTRY[tid] = replace(spec, title=title)
    return REGISTRY

