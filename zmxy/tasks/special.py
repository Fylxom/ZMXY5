"""九宫玄塔 / 十殿阎罗 / 神兽森林（手打；扫荡见 forest_sweep.py）/ 天树王：DungeonHelper 共享次数组里的单人副本。

关卡全部来自 ``DungeonHelper`` 表的组类型（九宫 = 1/8/13/21，十殿阎罗 + 五毒炼狱 = 3，神兽森林 = 25，天树王 = 4）。
同一组共用每日免费次数（``quota.of``：上限 − 全部成员 dailyCount 之和），所以选很多关也只会打到次数用完；
读不到就不创建。选项与主线/精英相同：``levels`` + ``times``（每关最多几次，留空不执行，没有默认关卡）。

流程各不相同的只有房间：普通九宫玄塔要依次走完层内的传送门房间（``dungeon.tower_route``，最后一间结算），
天树王要先进入各自的 Boss 房（与主线一致），其余都是一间房：创建 → 拾取 → 结算，没有翻牌。

九宫玄塔“合并精英和普通”开关（options["merge"]，2026-11-19 用户要求）：选的是普通或精英的某一层，执行时
这一层的精英解锁了就打精英，没解锁就打普通。四象 / 七宝不受影响。
断点（暂停后继续）按层算次数：同层普通、精英已打的次数合起来扣（``merged_resume``），续跑时换了一关也不会多打。
被顶号打断：手打走 dungeon.run_counted 的见证（``{关卡}?left``），扫荡见 forest_sweep；合并模式下见证先按原关卡结算再合并（run_group）。
精英解锁 = 同层普通通关（``quota.locked``）+ 法宝够格（``weapon_short``，2026-11-20 真机：只看通关就去打精英 6 层，服务器回“法宝等级不足”）。
"""

from __future__ import annotations

from dataclasses import replace

from .. import api, data, dungeon, state
from . import level_pick
from ..core import BLOCKED, Choices, TaskContext, TaskResult, task

MAX_TIMES = 50
NINE_TOWER_NORMAL = 1  # DungeonHelper.type：普通九宫玄塔，要走传送门房间
NINE_TOWER_ELITE = 8  # DungeonHelper.type：精英九宫玄塔
MERGE = "merge"  # 九宫玄塔：合并精英和普通

# (任务 id, 标题, DungeonHelper 组类型, 是否带 Boss 房)
GROUPS = (
    ("nine_tower", "九宫玄塔", (1, 8, 13, 21), False),
    ("ten_yama", "十殿阎罗", (3,), False),
    ("forest", "神兽森林", (25,), False),
    ("tree_king", "天树王", (4,), True),
)


@data.cached
def members(types: tuple[int, ...]) -> tuple[int, ...]:
    return tuple(sorted(int(k) for k, r in data.table("DungeonHelper").items() if r.get("type") in types))


def level_of(types: tuple[int, ...], boss_room: bool, mid: int) -> dungeon.Level | None:
    if mid not in members(types):
        return None
    if (data.row("DungeonHelper", mid) or {}).get("type") == NINE_TOWER_NORMAL:
        route = dungeon.tower_route(mid)
        return dungeon.plain_level(mid, dungeon.SPECIAL, route) if route else None
    boss = dungeon.portal_boss_room(mid) if boss_room else None
    return dungeon.plain_level(mid, dungeon.SPECIAL, (mid, boss) if boss else None)


@data.cached
def tower_pairs() -> dict[int, tuple[int, int]]:
    """九宫玄塔同一层的 (普通, 精英)，普通和精英的关卡 id 都能查到。精英的前置关（Dungeon.prevId）就是同层普通。"""
    normal = set(members((NINE_TOWER_NORMAL,)))
    out: dict[int, tuple[int, int]] = {}
    for elite in members((NINE_TOWER_ELITE,)):
        prev = [state.num(x) for x in str((data.row("Dungeon", elite) or {}).get("prevId", "")).split(";")]
        if len(prev) == 1 and prev[0] in normal:
            out[prev[0]] = out[elite] = (prev[0], elite)
    return out


def weapon_level(info, original: int) -> int | None:
    """原型是 original 的法宝里（背包 + 两个角色装备着的），“阶数 × 10 + 等级”最高的那件（客户端 BagModelManager.getMagicweaponById）。
    一件都没有 = None。"""
    from .refine import fabao_items
    best = None
    for _worn, _index, item in fabao_items(info):
        row = state.row("Magicweapon", state.num(item.get("id"))) or {}
        if state.num(row.get("originalId")) != original:
            continue
        order, level = state.num(row.get("order")), state.num(item.get("level"))
        if order is None or level is None:
            continue
        best = max(best or 0, int(order) * 10 + int(level))
    return best


def weapon_short(info, mid: int) -> str | None:
    """这一关的法宝要求（DungeonHelper.magicweaponId / magicweaponLevel，客户端 NineTower2View）不够的原因；够了 / 没要求 = None。"""
    row = data.row("DungeonHelper", mid) or {}
    need_id, need = state.num(row.get("magicweaponId")), state.num(row.get("magicweaponLevel"))
    if need_id is None or need_id <= 0:
        return None
    name = str((state.row("Magicweapon", need_id) or {}).get("name") or need_id)
    have = weapon_level(info, int(need_id))
    if have is None:
        return f"没有法宝{name}"
    if need is not None and have < need:
        return f"法宝{name}等级不够（{have} < {int(need)}）"
    return None


def merged(ctx: TaskContext, mid: int) -> tuple[int, str]:
    """合并精英和普通：这一层精英解锁了打精英，没解锁打普通。返回 (打哪一关, 没打精英的原因 / "")。不是九宫玄塔普通 / 精英层的原样返回。"""
    pair = tower_pairs().get(mid)
    if pair is None:
        return mid, ""
    normal, elite = pair
    lv = level_of(GROUPS[0][2], False, elite)
    if lv is None:
        return normal, "精英关卡读不到"
    why = dungeon.lock_reason(ctx, lv) or weapon_short(ctx.info, elite)
    return (normal, why) if why else (elite, "")


def short_name(name: str) -> str:
    """选择框里的短名：普通九宫玄塔一层 → 普通·一层，精英九宫玄塔-第1层 → 精英·1层，四象宝塔-持国天王 → 四象·持国。"""
    if name.startswith("九宫玄塔"):
        floor = name.removeprefix("九宫玄塔").removesuffix("层")
        if len(floor) != 1 or floor not in "一二三四五六七八九":  # 数据表更新后出现认不出的层名：原样显示，别让界面崩
            return name
        return f"普通·{'一二三四五六七八九'.index(floor) + 1}层"
    for prefix, label in (("精英九宫玄塔-第", "精英·"), ("四象宝塔-", "四象·"), ("七宝玲珑塔-托塔天王·", "七宝·")):
        if name.startswith(prefix):
            return label + name.removeprefix(prefix).removesuffix("天王")
    return name


def merged_catalog() -> list[tuple[int, str]]:
    """九宫玄塔开了“合并精英和普通”：普通 / 精英合成一格“1层”（值 = 普通层的关卡 id），四象 / 七宝照旧。"""
    out = []
    for mid, name in catalog(GROUPS[0][2], False):
        pair = tower_pairs().get(mid)
        if pair is None:
            out.append((mid, name))
        elif mid == pair[0]:
            out.append((mid, name.removeprefix("普通·")))
    return out


def merged_alias(value):
    """精英层的值换成合并后那一格（普通层的 id）。"""
    pair = tower_pairs().get(state.num(value) or 0)
    return pair[0] if pair else value


def catalog(types: tuple[int, ...], boss_room: bool) -> list[tuple[int, str]]:
    levels = [lv for mid in members(types) if (lv := level_of(types, boss_room, mid))]
    return [(lv.mid, lv.name.removeprefix("天树王·") if boss_room else short_name(lv.name)) for lv in levels]


def merged_resume(resume, pair: tuple[int, int], mid: int) -> dict:
    """合并精英和普通：断点按“层”算次数。同层普通、精英两个编号的已打次数加起来记到这次实际要打的 mid 上
    （暂停前打的是普通、续跑时精英解锁了改打精英，已打的次数照样扣掉，不会一层多打）。"""
    prior = {str(k): n for k, v in (resume or {}).items() if (n := state.num(v)) and n > 0}
    done = sum(prior.pop(str(x), 0) for x in pair)
    return prior | ({str(mid): done} if done else {})


def run_group(ctx: TaskContext, task_id: str, types: tuple[int, ...], boss_room: bool) -> TaskResult:
    merge = task_id == "nine_tower" and ctx.options.get(MERGE) is True
    if merge:  # 选项换成自己的副本：下面按实际要打的关卡改写断点次数，不动调用方的选项
        ctx = replace(ctx, options=dict(ctx.options))
        # 被顶号打断的那一场先按原关卡（普通 / 精英各自的次数）结算成已打次数，再交给 merged_resume 按层合并：
        # 否则打断时打的是普通、继续时精英解锁了改打精英，那一场会记在普通上、精英多打一场
        settled = dungeon.settle_rechecks(ctx, dungeon.resume_done(ctx))
        if isinstance(settled, str):
            return TaskResult(task_id, BLOCKED, settled)
        ctx.options["resume_done"] = settled

    def level_for(raw) -> dungeon.Level | None:
        mid = state.num(raw) or 0
        if merge and mid in tower_pairs():
            pair = tower_pairs()[mid]
            mid, why = merged(ctx, mid)
            ctx.log("合并精英和普通：" + (f"精英没解锁（{why}），打普通" if why else "精英已解锁，打精英"))
            ctx.options["resume_done"] = merged_resume(ctx.options.get("resume_done"), pair, mid)  # run_counted 随后按它扣已打次数
        return level_of(types, boss_room, mid)

    return level_pick.run_levels(ctx, task_id, MAX_TIMES, level_for, " 不是该任务的可挑战关卡，未执行任何关卡")


def register(group_id: str) -> None:
    """注册一个任务。注册顺序 = 界面顺序（神兽森林·扫荡、万象古树要排在天树王之前，所以天树王单独在 tree_king.py 注册）。"""
    task_id, title, types, boss_room = next(g for g in GROUPS if g[0] == group_id)
    toggles = ((MERGE, "合并精英和普通"),) if task_id == "nine_tower" else ()
    choices = Choices(lambda: catalog(types, boss_room), "关", times=True, times_max=MAX_TIMES, times_default=dungeon.DEFAULT_TIMES, limit=1,
                      toggles=toggles,
                      toggle_items=(lambda on: merged_catalog() if on.get(MERGE) else catalog(types, boss_room)) if toggles else None,
                      toggle_alias=merged_alias if toggles else None)
    forest = task_id == "forest"
    reads = {dungeon.R_SELECT_MONSTER} if forest else set()  # 神兽森林要先查本次出怪才能拾取
    writes = set(dungeon.ROUTES[dungeon.SPECIAL])
    if forest:  # 神兽森林有两种模式：扫荡（默认）/ 手打，行上点按选择
        from . import forest_sweep

        reads |= {api.R_POWER}
        writes |= {forest_sweep.R_SWEEP}

    @task(task_id, title, reads=reads, writes=writes, choices=choices,
          modes=(("manual", "手打"), ("sweep", "扫荡")) if forest else (), mode_default="sweep" if forest else "")
    def run(ctx: TaskContext) -> TaskResult:
        if forest and ctx.options.get("mode", "sweep") != "manual":
            return forest_sweep.run(ctx)
        return run_group(ctx, task_id, types, boss_room)


for _group_id in ("nine_tower", "ten_yama", "forest"):
    register(_group_id)
