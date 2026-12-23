"""主线 / 精英 / 噩梦关卡的共用流程。

三类关卡走同一条协议，只在"次数从哪来"和"结算后拿什么宝箱"上不同：

    创建房间(→ 若有传送门 Boss 房，再创建 Boss 房) → 拾取地面掉落 → 结算
        噩梦：结算前先领共享宝箱掉落        精英 / 噩梦：结算后翻一张免费牌

不做本地战斗：结算只提交 win / rnd / star（与客户端退出战斗时一致，数值取中性值）；
调用方可以额外传入已由任务目标确定的 maxCombo / killMonsterCnt / useMagicWeaponCnt，
以及在房间创建后、结算前使用的副本内道具。
任何一步失败都**不重发**；房间已创建但没结算时停止，让用户进游戏核对。

关卡数据在 dungeon_levels，奖励统计在 dungeon_gains，翻牌在 dungeon_cards；别的模块都从这里取。
"""

from __future__ import annotations

import json
import random
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from . import bagroom, data, api, daycut, pickup, protocol as p, quota, state
from .core import BAG_FULL_HINT, BLOCKED, SKIPPED, SUBMITTED, TaskResult, UncertainOutcome, is_bag_full
from .taskdef import RECHECK
from .dungeon_cards import R_GET_CARD, R_TURN_CARD, turn_cards
from .dungeon_gains import Gains, find_num, gain_note, item_name  # noqa: F401  （别的任务经 dungeon 取用）
from .dungeon_levels import (  # noqa: F401  （别的任务经 dungeon 取用）
    ANCIENT, ELITE, HIDDEN, MAIN, NIGHTMARE, QUICK, SPECIAL, WANXIANG, Level, portal_boss_room, ancient_level, catalog,
    first_card_is_free, level, plain_level, quick_level, tower_route, wanxiang_level,
)
from .logtext import fought, left_behind

R_CREATE = "scene.copyHandler.createSinglePlayerCopy"
R_FINISH = "scene.copyHandler.finishSingleCopy"
R_USE_ITEM = api.R_USE_ITEM
R_PICKUP = "scene.copyHandler.syncDropInfo"
R_TREASURE_DROP = "scene.copyHandler.getDungeonTreasureDrop"
R_TREASURE_CLAIM = "scene.copyHandler.getDungeonTreasureReward"
R_SELECT_MONSTER = "scene.copyHandler.getSelectMonster"  # 神兽森林：本次随机出怪（读）
CLAIM_BATCH = 13  # 宝箱一次最多一起领几件（2026-12-22 真机验证过的件数，后面还跟着结算）
PICKUP_BATCH = 218  # 拾取一次最多一起发几条（2026-12-23 账号1 存档1 天墉城、天雷门 14 场验证过的最大值，全部成功、背包对上）；
# 一场常有两百来件，原来 24 件一批要来回 9 趟，每场多花约 0.8 秒
CONTROL_BATCH = 24  # 每批捡完要看宠物升没升级的（刷益灵花，pickup_control）：批太大会多领用不上的经验
_RND = ("rnd", "random", "serverRnd", "server_rnd")  # 创建响应里服务器随机数的字段名
BATTLE_STAT_FIELDS = ("maxCombo", "killMonsterCnt", "useMagicWeaponCnt")

_BASE = {R_CREATE, R_FINISH, R_PICKUP}
ROUTES = {  # 每类任务只声明自己会用的路由
    MAIN: frozenset(_BASE),
    HIDDEN: frozenset(_BASE),
    ELITE: frozenset(_BASE | {R_GET_CARD, R_TURN_CARD}),
    NIGHTMARE: frozenset(_BASE | {R_TREASURE_DROP, R_TREASURE_CLAIM, R_GET_CARD, R_TURN_CARD}),
    QUICK: frozenset(_BASE),
    SPECIAL: frozenset(_BASE),
    WANXIANG: frozenset({R_CREATE, R_FINISH, R_TREASURE_DROP, R_TREASURE_CLAIM}),  # 地面掉落也走宝箱领取，没有 syncDropInfo
    ANCIENT: frozenset({R_CREATE, R_FINISH, R_TREASURE_DROP, R_TREASURE_CLAIM}),    # 上古蛮荒：同万象古树，但创建不带 costGem
}
KIND_NAME = {MAIN: "主线", HIDDEN: "隐藏", ELITE: "精英", NIGHTMARE: "噩梦", QUICK: "快速养成", SPECIAL: "特殊副本", WANXIANG: "万象古树", ANCIENT: "上古蛮荒"}
MAX_TIMES = {MAIN: 999, HIDDEN: 99, ELITE: 99, NIGHTMARE: 99}  # 每关次数上限
DEFAULT_TIMES = 1

Request = Callable[..., Mapping[str, Any]]
Keep = Callable[[Mapping[str, Any]], bool]
Opened = tuple[int, Any]  # 已经发过创建的房间：(客户端随机数, 创建回复；被拒是 AllianceError 对象)


@dataclass
class Follow:
    """跟着结算一起发出去的：先发 ``sends`` 几条（灵宠试炼的过关、下一关开打），再开 ``room``（下一场的第一间；None = 没有下一场）。
    发出去后 ``replies`` 是 sends 各条的回复，``opened`` 是开好的房间；这一场没能一起发就都留空，调用方自己接着发。"""

    room: int | None = None
    sends: tuple[tuple[str, Mapping[str, Any]], ...] = ()
    replies: list[Any] = field(default_factory=list)
    opened: Opened | None = None


class Stop(Exception):
    """本关到此为止。settled=True 表示触发停止的那一次已经结算。"""

    def __init__(self, message: str, settled: bool = False, rejected: bool = False) -> None:
        super().__init__(message)
        self.settled = settled
        self.rejected = rejected  # 第一次请求就被服务器明确拒绝：没有消耗次数


def as3(value: int) -> int:
    """AS3 的 32 位有符号整数。"""
    return ((value + 0x80000000) & 0xFFFFFFFF) - 0x80000000


# ---------------------------------------------------------------- 地面掉落

_DROP_KEYS = ("drops", "dropItems", "drop_items", "dropList", "drop_list", "drop")
_INDEX_KEYS = ("index", "dropIndex", "drop_index", "DropIndex")
_WRAPPERS = ("body", "data", "result", "response", "message")


def ground_drops(response: Any, depth: int = 3) -> list[tuple[int, Mapping[str, Any]]]:
    """创建响应里的地面掉落，带原始数组位置（拾取校验用位置，不是 index）。"""
    if not isinstance(response, Mapping) or depth < 0:
        return []

    def is_drop(item: Any) -> bool:
        return isinstance(item, Mapping) and ("monsterId" in item or any(k in item for k in _INDEX_KEYS))

    for key in _DROP_KEYS:
        raw = response.get(key)
        if isinstance(raw, Mapping):
            raw = list(raw.values())
            if any(isinstance(d, Mapping) and "dropIndex" not in d for d in raw):
                raise Stop("掉落列表读不懂（缺少 dropIndex），没有捡")
        if isinstance(raw, list) and (found := [(i, d) for i, d in enumerate(raw) if is_drop(d)]):
            return found
    for key in _WRAPPERS:
        if found := ground_drops(response.get(key), depth - 1):
            return found
    return []


def _pickable(drop: Mapping[str, Any]) -> bool:
    """本地 buff 掉落不需要同步（type 为 buff / 50）；其余都交给服务器判断。"""
    kind = str(drop.get("type", drop.get("dropType", ""))).strip().lower()
    return kind not in {"buff", "增益"} and state.num(kind) != 50


FOREST = range(300101, 300113)  # 神兽森林 12 关：怪物随机出生，掉落只对实际出场的怪物有效


def _forest_groups(mid: int) -> list[Mapping[str, Any]]:
    """关卡的出生点配置（preloadMonsterRes 里 mRandom=1 的组）；有一组不合格就 Stop。"""
    try:
        groups = json.loads(str((data.row("Dungeon", mid) or {}).get("preloadMonsterRes")))
        for g in groups:
            ids, nums = g["mIds"], g["mNums"]
            if (g.get("mRandom") != 1 or state.num(g["birthId"]) is None or not ids or len(ids) != len(nums)
                    or any(state.num(v) is None or state.num(v) <= 0 for v in ids + nums)):
                raise ValueError
    except (ValueError, KeyError, TypeError) as exc:
        raise Stop("无法读取神兽森林出怪配置，没有捡") from exc
    return groups


def _forest_selection(response: Any, created: Mapping[str, Any], mid: int) -> Mapping[Any, Any]:
    """本关的 ``{怪物: [出生点…]}``：优先 getSelectMonster 的应答，没有才看创建响应。"""
    selection = response.get("selectMonster") if isinstance(response, Mapping) else None
    if not isinstance(selection, Mapping):
        selection = created.get("selectMonster")
    if isinstance(selection, Mapping):
        selection = selection.get(str(mid), selection.get(mid))
    if not isinstance(selection, Mapping):
        raise Stop("神兽森林没说这一关刷哪些怪（selectMonster），没法确认，没有捡")
    return selection


def _chosen_monster(group: Mapping[str, Any], candidates: Mapping[int, int], selection: Mapping[Any, Any]) -> int:
    """这个出生点选中的怪物，必须恰好一个。"""
    chosen = []
    for raw, birth in selection.items():
        if not isinstance(birth, list) or not birth:
            raise Stop("神兽森林的刷怪位置读不懂（selectMonster），没有捡")
        if state.num(birth[0]) != state.num(group["birthId"]):
            continue
        if state.num(raw) not in candidates:
            raise Stop("神兽森林选定怪物与配置不符，没有捡")
        chosen.append(state.num(raw))
    if len(chosen) != 1:
        raise Stop(f"神兽森林出生点 {group['birthId']} 未返回唯一选定怪物，没有捡")
    return chosen[0]


def _forest_positions(req: Request, created: Mapping[str, Any], mid: int) -> set[int] | None:
    """本次实际出场怪物对应的掉落位置（不改写原始序号）。无掉落返回 None；对不上就 Stop，不发拾取。

    出怪信息 ``selectMonster = {关卡: {怪物: [出生点…]}}`` 来自 ``getSelectMonster``；每个出生点（preloadMonsterRes
    里 mRandom=1 的组）必须恰好选中一个候选怪物，其 mNums 是该怪物的掉落条数；掉落的 ``index`` 是同种怪物的第几次死亡。
    """
    entries = ground_drops(created)
    if not entries:
        return None
    groups = _forest_groups(mid)
    selection = _forest_selection(req(R_SELECT_MONSTER, None), created, mid)
    counts: dict[int, int] = {}
    possible: set[int] = set()
    for g in groups:
        candidates = dict(zip(g["mIds"], g["mNums"], strict=True))
        possible.update(candidates)
        monster = _chosen_monster(g, candidates, selection)
        counts[monster] = counts.get(monster, 0) + candidates[monster]
    allowed = set()
    for position, drop in entries:
        monster, occurrence = state.num(drop.get("monsterId")), state.num(drop.get("index", 0))
        if monster not in possible or occurrence is None or occurrence < 0:
            raise Stop(f"神兽森林掉落位置 {position} 无法对应本关怪物，没有捡")
        if occurrence < counts.get(monster, 0):
            allowed.add(position)
    if not allowed:
        raise Stop("神兽森林掉落表没有本次选定怪物的掉落，没有捡")
    return allowed


def _drop_ident(position: int, drop: Mapping[str, Any]) -> int:
    if "dropIndex" not in drop:
        return position
    ident = state.num(drop["dropIndex"])
    if ident is None or not 0 <= ident <= 0x7FFFFFFF:
        raise Stop(f"掉落位置 {position} 的序号无效（dropIndex），没有捡")
    return ident


def _pickup_bodies(created: Mapping[str, Any], client: int, server: int, keep: Keep,
                   allowed: set[int] | None = None, prepare: Callable[[list], Any] | None = None) -> list[dict[str, int]]:
    """prepare：有状态的筛选器先看一眼这次要拾取的整组掉落。"""
    seed = as3(server) ^ as3(client)
    entries = [(position, drop) for position, drop in ground_drops(created) if allowed is None or position in allowed]
    if prepare is not None:
        prepare(entries)
    # 跳过的掉落不影响其余掉落的序号
    identities = [_drop_ident(position, drop) for position, drop in entries if _pickable(drop) and keep(drop)]
    if len(set(identities)) != len(identities):
        raise Stop("掉落列表含重复序号，没有捡")
    bodies = []
    for ident in identities:
        noise = random.randint(1, 10000)
        bodies.append({"index": as3(ident + noise) ^ seed, "key": noise ^ as3(client)})
    return bodies


# ---------------------------------------------------------------- 结算

def _finish_stats(stats: Mapping[str, Any] | None) -> dict[str, int]:
    out = {field: 0 for field in BATTLE_STAT_FIELDS}
    if stats is None:
        return out
    for field in BATTLE_STAT_FIELDS:
        if field not in stats:
            continue
        value = state.num(stats[field])
        if value is None or value < 0:
            raise ValueError(f"{field} 必须是非负整数")
        out[field] = value
    return out


def finish_body(client: int, server: int, score: int = 0, win: bool = True,
                 battle_stats: Mapping[str, Any] | None = None, star_info: int = 7) -> dict[str, Any]:
    return {
        "win": int(win),
        "rnd": as3(server) ^ as3(client),
        "star": 3 if win else 0,
        # 客户端 LevelRecordVO.hasStar 按位读取评分条件；不是拾取的 deletedItems。
        "starInfo": star_info if win else 0,
        "sceneBuffScore": score, **_finish_stats(battle_stats), "useBossCardCnt": 0,
    }


def settle_fight(req: Request, client: int, server: int, score: int = 0, win: bool = True,
            battle_stats: Mapping[str, Any] | None = None, star_info: int = 7) -> None:
    try:
        req(R_FINISH, finish_body(client, server, score, win, battle_stats, star_info))
    except p.AllianceError as exc:
        raise Stop(f"结算未确认：{exc}；请先在游戏内核对副本状态") from exc


def _star_info(room: int) -> int:
    """与三星胜利结算对应的评分条件。传送门关以实际结算房间查表。"""
    grade = data.row("DungeonGrade", room) or {}
    return sum(bit for field, bit in (("star_complete", 1), ("star_time", 2), ("star_hpPercent", 4), ("star_hitCombo", 8))
               if isinstance(grade.get(field), (int, float)) and grade[field] > 0)


# ---------------------------------------------------------------- 宝箱领取

def _claim_each(req: Request, drops: list, keep: Keep, field: str) -> None:
    """按客户端顺序逐个用 getDungeonTreasureReward {i} 领取。field 是响应里的字段名，写进错误信息。"""
    for body in _claim_bodies(drops, keep, field):
        req(R_TREASURE_CLAIM, body)


def _claim_bodies(drops: list, keep: Keep, field: str) -> Iterator[dict[str, int]]:
    """要领的宝箱掉落，按客户端顺序，一件一条请求内容。"""
    for position, drop in enumerate(drops):
        if drop is None:
            continue
        if not isinstance(drop, Mapping):
            raise p.AllianceError(f"{field}[{position}] 不是掉落对象，没有领")
        if not _pickable(drop) or not keep(drop):
            continue
        index = state.num(drop["dropIndex"]) if "dropIndex" in drop else position
        if index is None or index < 0:
            raise p.AllianceError(f"第 {position} 个掉落的序号无效（{field}.dropIndex）")
        yield {"i": index}


def _claim_ground(req: Request, created: Mapping[str, Any], keep: Keep) -> None:
    """万象古树：创建响应里的 drops 数组走宝箱领取接口。"""
    drops = created.get("drops")
    if drops is None:
        return
    if not isinstance(drops, list):
        raise p.AllianceError("drops 字段不是掉落数组，没有领")
    _claim_each(req, drops, keep, "drops")


def _claim_treasure(req: Request, keep: Keep, chest: Mapping[str, Any] | None = None, required: bool = False,
                    claim: Callable[[list], None] | None = None) -> bool:
    """噩梦：结算前先把共享宝箱掉落领掉（给了 claim 就交给它领，否则逐个领）。返回是否有宝箱（决定要不要翻牌）。
    chest：已经和开房一起问到的宝箱；没有就现在问。
    required=True 时响应必须带 drop 数组。"""
    drops = (req(R_TREASURE_DROP, {}) if chest is None else chest).get("drop")
    if drops is None:
        if required:
            raise p.AllianceError("首领宝箱响应缺少 drop 数组，未猜测奖励或结算")
        return False
    if not isinstance(drops, list):
        raise p.AllianceError("drop 字段不是掉落数组，没有领")
    if claim is not None:
        claim(drops)
    else:
        _claim_each(req, drops, keep, "drop")
    return bool(drops)


# ---------------------------------------------------------------- 一次挑战

_PASS = "pass"  # Session.spent 的键 (_PASS, 结算房间)：本连接里确认胜利结算了几次（刷新快照时随 spent 一起清零）


def _wins(ctx, lv: Level, win: bool | None) -> bool:
    """这一场按胜利结算吗：主线/隐藏勾了“不要通关”按失败结算。"""
    return (not (lv.kind in (MAIN, HIDDEN) and ctx.options.get("no_clear"))) if win is None else bool(win)


def _rooms(ctx, lv: Level) -> tuple[int, ...]:
    return lv.rooms[:1] if lv.kind == MAIN and ctx.options.get("surface_only") else lv.rooms  # 只刷表层：不进传送门 Boss 房


def _passes(info: Mapping[str, Any], room: int) -> int | str:
    """服务器记的这个房间的通关次数 passNum；读不到 → 原因。"""
    rec = quota.record_of(info, room)
    if rec is quota.UNREADABLE:
        return "服务器未返回关卡记录（dungeon）"
    n = state.num(rec.get("passNum", 0)) if isinstance(rec, Mapping) else 0 if rec is None else None
    return n if n is not None and n >= 0 else f"房间 {room} 的通关次数读不懂（passNum）"


def _pass_key(lv: Level, room: int) -> str:
    return f"{lv.mid}@{room}{RECHECK}"


# 主线/隐藏的见证（{关卡}@{结算房间}?left = 开打前结算房间的 passNum + 1，即“这一场算了的话应该是几”）。
# 服务器的关卡记录（ctx.info["dungeon"][房间]）有 dailyCount、passNum 两个数，客户端 LevelRecordVO 照着本地加：
#   dailyCount：每创建一个房间 +1（CreateBattleCmd.dailyFight），失败结算也照样涨，主线/隐藏的这个数不按天清零；
#   passNum：只有胜利结算才 +1，加在结算房间和它 finishBId 指向的房间上（MissonCompleteCmd：Pass()）。
# 真机核对过（宠物潜能研究的进角快照，2026-10/11）：辞衡堂 79 失败结算 10 次 dailyCount +10、passNum 不变；
# 积雪泉 (30→1032 Boss 房) 胜利 4 次两间房 passNum 都 +4；七星殿隐藏 (80→1096) 1096 的 passNum = 打的次数。
# 所以只有“按胜利结算”的模式能比：passNum 涨了 = 那一场结算了（不会把“开了房没结算”当成打过）。
# “不要通关”按失败结算，passNum 不动，dailyCount 开房就涨、分不出结没结算 → 留“当打过”的见证（_done_key），
# 继续时那一场直接按已打次数 +1 算、不重打（用户 2026-12-08 定的）。
# 主线/隐藏不限次数、不扣任何东西（dailyCountMax=-1、consume_count≤0），判断错的后果只是比设置多/少打一场。
def _done_key(lv: Level) -> str:
    return f"{lv.mid}@done{RECHECK}"


def _pass_witness(ctx, lv: Level, win: bool | None) -> tuple[str, int] | None:
    if lv.kind not in (MAIN, HIDDEN):
        return None
    if not _wins(ctx, lv, win):
        return _done_key(lv), 1
    room = _rooms(ctx, lv)[-1]
    before = _passes(ctx.info, room)
    if isinstance(before, str):
        return None
    return _pass_key(lv, room), before + ctx.session.spent[_PASS, room] + 1


def _pipelines(ctx, lv: Level) -> bool:
    """这一关能不能把“最后一批拾取 + 开下一间 / 结算”一起发。

    地面掉落用 syncDropInfo 拾取、之后直接开下一间或结算的（主线、隐藏、精英、快速养成、特殊副本、灵宠试炼）：每间省一次来回。
    2026-11-08 存档6、7 用主线实测 800 次：服务器按发出顺序处理，拾取全部成功、背包增量和回复全部对上；其余几类发的是同样三条请求。
    神兽森林要先问本次出了什么怪，噩梦、万象古树、上古蛮荒结算前要先领宝箱，不走这条。"""
    session = ctx.session
    return (callable(getattr(session, "can_mix", None)) and session.can_mix() and lv.kind not in (NIGHTMARE, WANXIANG, ANCIENT)
            and not any(room in FOREST for room in _rooms(ctx, lv)))


def leave(ctx, opened: Opened | None, gains: Gains) -> None:
    """下一场已经开了但不打了：按失败结算退出来，同“不要通关”，通关次数不变。"""
    server = None if opened is None or isinstance(opened[1], Exception) else find_num(opened[1], _RND)
    if server is None:
        return
    try:
        gains.add(ctx.request(R_FINISH, finish_body(opened[0], server, win=False)), ctx.session.drain_pushes())
    except p.AllianceError as exc:
        ctx.log(f"下一场已经开了房间，退出没确认：{exc}")


class _Attempt:
    """一次挑战各步骤共用的状态：创建房间 → 拾取 → （领宝箱）→ 结算 → （翻牌）。"""

    def __init__(self, ctx, lv: Level, gains: Gains, battle_stats: Mapping[str, Any] | None, collect: bool,
                 win: bool | None, keep_drop: Keep | None, pickup_control) -> None:
        self.ctx, self.lv, self.gains, self.session = ctx, lv, gains, ctx.session
        self.battle_stats, self.collect, self.keep_drop, self.pickup_control = battle_stats, collect, keep_drop, pickup_control
        self.stones_only = lv.kind == ELITE and bool(ctx.options.get("stones_only"))
        self.win = _wins(ctx, lv, win)
        self.rooms = _rooms(ctx, lv)
        self.star_info = _star_info(self.rooms[-1])
        self.client = self.server = 0
        self.wanted: set[int] = set()  # 正要捡（领）的有哪些道具，见 make_room
        self.settled = False
        self.ready: Opened | None = None   # 上一场结算时已经开好的第一间
        self.follow = Follow()             # 跟着结算一起发的
        self.chest: Any = None             # 和开房一起问到的首领宝箱（回复或被拒的异常）
        self.cards: list[Any] | None = None  # 和结算一起发的两条翻牌请求的回复
        self.pipelined = pickup_control is None and _pipelines(ctx, lv)  # 刷益灵花（pickup_control）要在进下一间前看拾取结果
        mixes = pickup_control is None and callable(getattr(self.session, "can_mix", None)) and self.session.can_mix()
        # 噩梦、万象古树、上古蛮荒：宝箱里的东西和结算一起发。2026-12-22 账号1 存档1 打两次七星殿噩梦对照：
        # 逐个发 2.1 秒，一起发 0.5 秒；13 件全部领到，回复里的物品和背包增量全部对上，次数各扣 1。
        # 精英、噩梦：初始化四张牌、翻第一张（免费）也跟着结算一起发。2026-12-23 账号1 存档1 七星殿精英验证过：
        # 60 件拾取 + 结算 + 两条翻牌一次发出，全部成功，背包全部对上（噩梦当天没有次数了，没有单独测）。
        # 噩梦、上古蛮荒：开房和看宝箱一起发。同日用万象古树验证过（发的是同样两条）：宝箱 9 件照常领到、对上，次数扣 1。
        # 万象古树自己不这样：它的地面掉落也按宝箱的序号领，要赶在看宝箱之前。
        # 万象古树同日各打 1 次对照：1.5 秒 → 0.3 秒，也全部对上（两次创建都没有地面掉落，地面掉落仍逐个领）。
        # 上古蛮荒 2026-12-23 邽山各打 1 次对照（宝箱 3 件、2 件）：也全部对上。
        self.chest_with_settle = mixes and lv.kind in (NIGHTMARE, WANXIANG, ANCIENT)
        self.chest_with_open = mixes and lv.kind in (NIGHTMARE, ANCIENT)
        self.cards_together = mixes and lv.kind in (NIGHTMARE, ELITE)

    def req(self, route: str, body: Mapping[str, Any] | None = None) -> Mapping[str, Any]:
        response = self.ctx.request(route, body)
        pushes = self.session.drain_pushes()
        self.gains.add(response, pushes)
        if self.pickup_control is not None and pushes:  # 开房、结算时顺带到的升级推送也要交给培养方
            self.pickup_control.after_batch((), pushes)
        return response

    def keep(self, drop: Mapping[str, Any]) -> bool:
        selected = self.keep_drop(drop) if self.keep_drop is not None else True
        ignored = (self.keep_drop is None and pickup.kind(drop) in self.ctx.no_pickup
                   and not (self.stones_only and pickup.is_stone(drop)))  # “只捡强化石”的强化石不受“物品”影响
        if not self.collect or not selected or (self.stones_only and not pickup.is_stone(drop)) or ignored:
            self.gains.left += 1
            return False
        if item := bagroom.item_of(drop):
            self.wanted.add(item)
        return True

    def make_room(self, last: bool) -> None:
        """要捡的已经挑好、还没发出去：同物归库开着、背包放不下就先归一次库。结算后还要翻牌的，材料背包多留一格。"""
        wanted, self.wanted = self.wanted, set()
        bagroom.make_room(self.ctx, wanted, spare=int(last and self.lv.kind in (NIGHTMARE, ELITE)))

    def settle(self) -> None:
        if self.settled:  # 已和最后一批拾取一起结算
            return
        settle_fight(self.req, self.client, self.server, self.lv.score, self.win, self.battle_stats, self.star_info)
        self.passed()

    def passed(self) -> None:
        """胜利结算已确认：结算房间的通关次数 passNum 在服务器上 +1，记进本连接的账（主线/隐藏见证要用“开打前的 passNum”）。"""
        spent = getattr(self.session, "spent", None)
        if self.win and spent is not None:
            spent[_PASS, self.rooms[-1]] += 1

    def stop_if_bag_full(self, exc: Exception) -> None:
        if is_bag_full(exc):  # 背包满：本次照常结算（不重打），然后停止
            self.settle()
            raise Stop(BAG_FULL_HINT, settled=True) from exc

    def create_body(self, room: int, client: int) -> dict[str, int]:
        return {"mid": room, **({"costGem": 0} if self.lv.kind == WANXIANG else {}), "rnd": client}

    def open_room(self, number: int, room: int) -> Mapping[str, Any]:
        client = random.randint(0, 9999)
        create = R_CREATE, self.create_body(room, client)
        if self.chest_with_open and number + 1 == len(self.rooms):
            created, self.chest = self.mixed([create, (R_TREASURE_DROP, {})])
            return self.entered(number, room, client, created)
        try:
            created = self.req(*create)
        except p.AllianceError as exc:
            created = exc
        return self.entered(number, room, client, created)

    def entered(self, number: int, room: int, client: int, created: Any) -> Mapping[str, Any]:
        """创建房间的回复：被拒就停；成功后这间成为当前房间（之后的拾取、结算用它的随机数）。"""
        self.client = client
        if isinstance(created, p.AllianceError):
            if number == 0:
                raise Stop(f"创建失败：{created}", rejected=True) from created
            raise Stop(f"进入房间 {room} 失败：{created}；未回退结算前一个房间") from created
        self.server = find_num(created, _RND)
        if self.server is None:
            raise Stop(f"房间 {room} 创建响应缺少 rnd，未结算")
        return created

    def use_items(self, items: tuple[int, ...]) -> None:
        for item_id in items:
            try:
                api.use_item(self.req, item_id)
            except p.AllianceError as exc:
                raise Stop(f"副本内使用道具 {item_id} 失败：{exc}；未结算，请先核对副本状态") from exc
            self.ctx.log(f"副本内使用道具 {item_id}")

    def pick_up(self, bodies: list[dict[str, int]]) -> None:
        control = self.pickup_control
        size = PICKUP_BATCH if control is None else CONTROL_BATCH
        for i in range(0, len(bodies), size):
            if control is not None and not control.before_batch():
                break
            results = self.session.request_many(R_PICKUP, bodies[i:i + size])
            pushes = self.session.drain_pushes()
            self.gains.add([r for r in results if not isinstance(r, Exception)], pushes)
            if failed := next((r for r in results if isinstance(r, Exception)), None):
                raise failed
            if control is not None:
                control.after_batch(results, pushes)

    def pick_up_then(self, bodies: list[dict[str, int]], then: list[tuple[str, Mapping[str, Any]]]) -> tuple[list[Any], Exception | None]:
        """拾取，最后一批和 then（开下一个房间，或结算）一起发。返回 (then 各条的结果, 第一条被拒的拾取或 None)。"""
        cut = len(bodies) - (len(bodies) % PICKUP_BATCH or min(len(bodies), PICKUP_BATCH))
        self.pick_up(bodies[:cut])
        results = self.session.request_mixed([(R_PICKUP, body) for body in bodies[cut:]] + then)
        self.gains.add([r for r in results if not isinstance(r, Exception)], self.session.drain_pushes())
        picks = results[:-len(then)]
        return results[-len(then):], next((r for r in picks if isinstance(r, Exception)), None)

    def walk_pipelined(self, items: tuple[int, ...]) -> None:
        created = self.open_room(0, self.rooms[0]) if self.ready is None else self.entered(0, self.rooms[0], *self.ready)
        for number, room in enumerate(self.rooms):
            try:
                self.use_items(items)
            except Stop as exc:
                self.stop_if_bag_full(exc)
                raise
            items = ()
            last = number + 1 == len(self.rooms)
            follow, client = self.follow if last else Follow(self.rooms[number + 1]), random.randint(0, 9999)
            then = list(follow.sends)
            if follow.room is not None:
                then.append((R_CREATE, self.create_body(follow.room, client)))
            try:
                bodies = _pickup_bodies(created, self.client, self.server, self.keep, None, getattr(self.keep_drop, "prepare", None))
                self.make_room(last)
                ending = self.ending(cards=True) if last else []
                sent, failed = self.pick_up_then(bodies, ending + then)
                result, more = sent[0], self.ended(sent, ending)
            except (Stop, p.AllianceError) as exc:  # 一起发之前就出错：下一条没发出去，同原来
                self.stop_if_bag_full(exc)
                raise Stop(f"房间 {room} 拾取未完成：{exc}；未结算，请先在游戏内核对副本状态") from exc
            if last:
                if follow.room is not None:
                    follow.opened = client, more.pop()
                follow.replies = more
                if isinstance(result, p.AllianceError):
                    raise Stop(f"结算未确认：{result}；请先在游戏内核对副本状态") from result
                self.settled = True
                self.passed()
                if failed is not None:
                    raise Stop(BAG_FULL_HINT if is_bag_full(failed) else f"房间 {room} 拾取未完成：{failed}；本次已结算",
                               settled=True) from failed
                return
            created = self.entered(number + 1, follow.room, client, result)
            if failed is not None:  # 下一间已经开了：背包满就按它结算，同原来“拾取失败后结算”
                self.stop_if_bag_full(failed)
                raise Stop(f"房间 {room} 拾取未完成：{failed}；未结算，请先在游戏内核对副本状态") from failed

    def collect_room(self, room: int, created: Mapping[str, Any]) -> None:
        if self.lv.kind == ANCIENT:  # 只领首领宝箱，创建响应里的地面掉落不管
            return
        if self.lv.kind == WANXIANG:  # 地面掉落按数组位置走宝箱领取接口
            _claim_ground(self.req, created, self.keep)
            return
        allowed = _forest_positions(self.req, created, room) if room in FOREST else None
        prepare = getattr(self.keep_drop, "prepare", None)
        bodies = _pickup_bodies(created, self.client, self.server, self.keep, allowed, prepare)
        self.make_room(room == self.rooms[-1])
        self.pick_up(bodies)

    def walk_rooms(self, items: tuple[int, ...]) -> None:
        if self.pipelined:
            self.walk_pipelined(items)
            return
        for number, room in enumerate(self.rooms):
            before_room = getattr(self.pickup_control, 'before_room', None)
            if number > 0 and callable(before_room) and not before_room():
                break
            created = self.open_room(number, room)
            try:
                self.use_items(items)
            except Stop as exc:  # 自己的说明已经写清楚了，不要再说成“拾取未完成”
                self.stop_if_bag_full(exc)
                raise
            items = ()
            try:
                self.collect_room(room, created)
            except (Stop, p.AllianceError) as exc:
                self.stop_if_bag_full(exc)
                raise Stop(f"房间 {room} 拾取未完成：{exc}；未结算，请先在游戏内核对副本状态") from exc

    def ending(self, cards: bool) -> list[tuple[str, Mapping[str, Any]]]:
        """结算，要翻牌的（cards）跟着翻免费的第一张。"""
        finish = R_FINISH, finish_body(self.client, self.server, self.lv.score, self.win, self.battle_stats, self.star_info)
        return [finish, *([(R_GET_CARD, {}), (R_TURN_CARD, {})] if cards and self.cards_together else [])]

    def ended(self, replies: list[Any], ending: list) -> list[Any]:
        """留下 ending 里翻牌的回复，返回排在它后面的那些。"""
        if len(ending) > 1:
            self.cards = replies[1:len(ending)]
        return replies[len(ending):]

    def mixed(self, items: list[tuple[str, Mapping[str, Any]]]) -> list[Any]:
        """几条请求一起发，成功的回复记进奖励。结果同 request_mixed：被拒的是 AllianceError 对象。"""
        results = self.session.request_mixed(items)
        self.gains.add([r for r in results if not isinstance(r, Exception)], self.session.drain_pushes())
        return results

    def claim_and_settle(self, drops: list) -> None:
        """领宝箱掉落，最后一批和结算（有宝箱的噩梦还有翻牌）一起发。"""
        bodies = [(R_TREASURE_CLAIM, body) for body in _claim_bodies(drops, self.keep, "drop")]  # 先全部看懂再发
        self.make_room(last=True)
        while len(bodies) > CLAIM_BATCH:
            if failed := next((r for r in self.mixed(bodies[:CLAIM_BATCH]) if isinstance(r, Exception)), None):
                raise failed
            bodies = bodies[CLAIM_BATCH:]
        ending = self.ending(cards=bool(drops))
        replies = self.mixed(bodies + ending)
        claims, settled = replies[:len(bodies)], replies[len(bodies)]
        self.ended(replies[len(bodies):], ending)
        if isinstance(settled, p.AllianceError):
            raise Stop(f"结算未确认：{settled}；请先在游戏内核对副本状态") from settled
        self.settled = True
        self.passed()
        if failed := next((r for r in claims if isinstance(r, Exception)), None):
            raise Stop(BAG_FULL_HINT if is_bag_full(failed) else f"领取共享宝箱失败：{failed}；本次已结算", settled=True) from failed

    def first_card(self) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
        """初始化四张牌并翻第一张（免费，已在开始前校验）；多半已经和结算一起发过了。"""
        if self.cards is None:
            return self.req(R_GET_CARD), self.req(R_TURN_CARD)
        if failed := next((r for r in self.cards if isinstance(r, Exception)), None):
            raise failed
        return self.cards[0], self.cards[1]

    def claim_chest(self) -> bool:
        """结算前领共享宝箱；返回结算后要不要翻牌。"""
        kind = self.lv.kind
        if kind not in (NIGHTMARE, WANXIANG, ANCIENT):
            return kind == ELITE
        try:
            if isinstance(self.chest, Exception):
                raise self.chest
            has_chest = _claim_treasure(self.req, self.keep, self.chest, required=kind == ANCIENT,
                                        claim=self.claim_and_settle if self.chest_with_settle else None)
        except p.AllianceError as exc:
            self.stop_if_bag_full(exc)
            raise Stop(f"领取共享宝箱失败：{exc}；未结算，请先在游戏内核对副本状态") from exc
        return has_chest and kind == NIGHTMARE  # 万象古树/上古蛮荒领完宝箱不翻牌

    def run(self, items: tuple[int, ...]) -> None:
        self.walk_rooms(items)
        has_chest = self.claim_chest()
        self.settle()
        if has_chest:
            try:
                turn_cards(self.ctx, self.req, self.lv, *self.first_card())
            except p.AllianceError as exc:
                raise Stop(f"本次已结算；翻牌失败：{exc}", settled=True) from exc


def play(ctx, lv: Level, gains: Gains, battle_stats: Mapping[str, Any] | None = None,
         collect: bool = True, battle_items: Iterable[int] | None = None,
         win: bool | None = None, keep_drop: Keep | None = None, pickup_control=None,
         ready: Opened | None = None, follow: Follow | None = None) -> None:
    """做完一次挑战：创建 → 拾取 → 结算（别的任务也用它）。失败抛 Stop；成功返回即表示已结算。

    ``follow``：跟着结算一起发的（见 Follow）；一起开好的下一场，打下一场时当 ``ready`` 传回来。"""
    attempt = _Attempt(ctx, lv, gains, battle_stats, collect, win, keep_drop, pickup_control)
    attempt.ready, attempt.follow = ready, follow or attempt.follow
    attempt.run(tuple(battle_items or ()))


# ---------------------------------------------------------------- 一个关卡 / 一类任务

def lock_reason(ctx, lv: Level) -> str | None:
    why = quota.locked(ctx.info, lv.mid)
    if why:
        # 手里的通关记录是登录（或上次刷新）时的：前置关可能就是刚才打通的（新号从第一关一路打上去）。重新进入角色再判一次
        try:
            why = quota.locked(ctx.refresh(), lv.mid)
        except p.AllianceError:
            pass
    return why


def can_follow(ctx, lv: Level) -> bool:
    """现在能不能让下一场的开房跟着这一场的结算一起发（只看连接和有没有要停，次数、券够不够由调用方看）。
    竞技场、斗宠要在两场之间穿插着打时（后台步骤）不一起发：那些请求只能插在没开着房间的时候。"""
    return not ctx.stopped and _pipelines(ctx, lv) and getattr(ctx.session, "background", None) is None


def _can_chain(ctx, lv: Level, q) -> bool:
    """这一场的结算能不能和下一场开房一起发（这一场的次数已经占用）。
    * 主线 / 隐藏：不限次数、不扣东西，多开的房间没有代价。2026-12-23 账号1 存档1 用天墉城（1 间）、天雷门（2 间）各接着打 7 次：
      全部成功，两间房的通关次数各 +7，奖励和背包全部对上。
    * 特殊副本、快速养成：开房就扣次数，所以要还有剩余次数、没过 0 点。同日天树王接着打 2 场、蝎之炼狱 3 场：全部成功，
      服务器剩余次数都正好到 0，奖励和背包全部对上（快速养成发的是同样的请求，没有单独测）。
    * 噩梦不行：同日七星殿第二场跟着第一场开好、宝箱还没领，次数就已经扣了（见 daycut），中途停下会白扣一次。
    最多只能先开一场，不能一次开好几间再回头捡：服务器只认最后开的那间。同日天墉城一次开 2 间，第一间 206 件全部被拒“无效的领取奖励”，
    第二间 207 件全部到手；捡东西要用开房回复里的随机数，所以每间至少等一次回复。"""
    free = lv.kind in (MAIN, HIDDEN) and q.key is None
    counted = (lv.kind in (SPECIAL, QUICK) and q.key is not None and q.left - ctx.session.spent[q.key] > 0
               and daycut.reason(ctx.session) is None)
    return (free or counted) and can_follow(ctx, lv)


def close_opened(ctx, lv: Level, gains: Gains, opened: Opened | None, counted: bool) -> int:
    """背包满要停了，下一场却已经跟着一起开了。返回又打完了几场。
    不限次数的按失败结算退出来；有次数的已经扣了一次，不捡东西照常打完，免得连结算奖励和通关都没有。"""
    if opened is None or isinstance(opened[1], Exception):
        return 0
    if not counted:
        leave(ctx, opened, gains)
        return 0
    try:
        play(ctx, lv, gains, collect=False, ready=opened)
    except Stop as stop:
        ctx.log(f"{lv.name} 下一场已经开了，没打完：{stop}")
        return int(stop.settled)
    return 1


def run_level(ctx, lv: Level, times: int, gains: Gains,
              battle_stats: Mapping[str, Any] | None = None, collect: bool = True,
              battle_items: Iterable[int] | None = None,
              win: bool | None = None, keep_drop: Keep | None = None,
              on_done: Callable[[int], None] | None = None, recheck: bool = False) -> tuple[int, str | None]:
    """返回 (已结算次数, 停止原因)。停止原因为 None 表示正常结束（含次数用完）。

    ``battle_stats`` / ``battle_items`` 只注入本次调用的第一次实际副本；多次挑战由
    上层循环时，调用方再决定是否把它们传给下一关。``win=False`` 可保留副本结算但不增加主线通关记录；
    ``keep_drop`` 可额外指定要拾取的掉落。``on_done(本关已结算次数)``：每结算一次就调用（记断点进度）。
    同物归库开着时（ctx.tidy）：要捡的放不下就先归库再捡（_Attempt.make_room）；还是被服务器说满了，归库腾出了地方就接着打，不停下来。
    ``recheck``：每开一场前在 ctx.progress 记下“见证”（{关卡}?left = 服务器还剩几次），这一场有了结果就删掉。
    被顶号打断时见证留在断点里，接着做时 settle_rechecks 按重新登录读到的次数判断那一场算没算（不管哪一步扣次数）。
    主线/隐藏不限次数，见证改记结算房间的通关次数（见 _pass_witness）。
    """
    if why := lock_reason(ctx, lv):
        return 0, f"关卡未解锁（{why}），未创建"
    q = quota.of(ctx.info, lv.mid)
    if q.left is None:
        return 0, f"无法确认免费次数（{q.why}），未创建"
    if lv.kind in (ELITE, NIGHTMARE) and not first_card_is_free(lv.mid):
        return 0, "首张翻牌不是免费的，未创建（避免消耗点券/物品）"
    spent = ctx.session.spent
    done = 0
    ready: Opened | None = None
    stats, items = battle_stats, tuple(battle_items or ())
    ctx.log(f"{lv.name} 0/{times}")
    counted = q.key is not None
    while done < times:
        if ready is None:  # 跟着上一场开好的，次数已经占用：停止、过 0 点都打完再说
            if ctx.stopped:
                return done, "已被用户停止"
            if counted:
                if q.left - spent[q.key] <= 0:
                    break
                margin = daycut.CHEST_MARGIN if lv.kind in (NIGHTMARE, WANXIANG, ANCIENT) else 0  # 领宝箱才扣次数：0 点前留一点余量
                if why := daycut.reason(ctx.session, margin):
                    return done, why
                spent[q.key] += 1  # 先占用：创建后任何失败都可能已消耗服务器次数，不自动退回
        if counted:
            witness = q.left - spent[q.key] + 1  # 开这一场之前还剩几次
            # 带盛典关卡道具（stats / items）的这一场照样留见证（用户 2026-12-08 定的：道具价值很低，按这一场算没算继续；
            # 判成“没算、重打”时道具可能再用一次，可以接受）
            if (recheck and isinstance(getattr(ctx, "progress", None), dict)
                    and witness == int(witness) and witness > 0):
                ctx.progress[f"{lv.mid}{RECHECK}"] = int(witness)
        elif recheck and isinstance(getattr(ctx, "progress", None), dict):
            if mark := _pass_witness(ctx, lv, win):
                ctx.progress[mark[0]] = mark[1]
        follow = Follow(lv.rooms[0] if done + 1 < times and _can_chain(ctx, lv, q) else None)
        if counted and follow.room is not None:
            spent[q.key] += 1  # 下一场也先占用
        try:
            play(ctx, lv, gains, stats, collect, items, win, keep_drop, ready=ready, follow=follow)
        except Stop as stop:
            _drop_witness(ctx, lv)
            if counted:
                spent[q.key] -= stop.rejected + (follow.room is not None and follow.opened is None)  # 被拒的、没发出去的下一场：没扣次数
            if stop.settled:
                done += 1
                if on_done:
                    on_done(done)
                if is_bag_full(str(stop)) and bagroom.make_room(ctx, full=True):
                    gains.short += 1
                    ready, stats, items = follow.opened, None, ()
                    ctx.log(f"{lv.name} {done}/{times}：背包满了，归库后接着打")
                    continue
                if more := close_opened(ctx, lv, gains, follow.opened, counted):
                    done += more
                    if on_done:
                        on_done(done)
            return done, str(stop)
        _drop_witness(ctx, lv)
        ready = follow.opened
        stats, items = None, ()
        done += 1
        if on_done:
            on_done(done)
        ctx.log(f"{lv.name} {done}/{times}")
    return done, None


def _drop_witness(ctx, lv: Level) -> None:
    progress = getattr(ctx, "progress", None)
    if isinstance(progress, dict):
        for key in [k for k in progress if k == f"{lv.mid}{RECHECK}" or k.startswith(f"{lv.mid}@")]:
            progress.pop(key)


def settle_rechecks(ctx, prior: Mapping[str, int]) -> dict[str, int] | str:
    """断点里被顶号打断的那一场（见证 {关卡}?left = 开打前还剩几次）：按这次登录读到的剩余次数判断算没算。
    少了 = 那一场已经扣了次数，计入已完成（不重打）；没少 = 没算上，重打。读不出次数 → 返回原因（不猜，不打）。
    主线/隐藏的见证 {关卡}@{结算房间}?left 比的是通关次数（_pass_witness）。返回去掉见证、补好次数的 prior。"""
    is_level = lambda k: k.endswith(RECHECK) and state.num(k[: -len(RECHECK)]) is not None  # noqa: E731  别的见证（"n?left" 等）不归这里管
    is_pass = lambda k: k.endswith(RECHECK) and len(parts := k[: -len(RECHECK)].split("@")) == 2 and all(state.num(x) for x in parts)  # noqa: E731
    is_done = lambda k: k.endswith(f"@done{RECHECK}") and state.num(k[: -len(f"@done{RECHECK}")]) is not None  # noqa: E731
    out = {k: n for k, n in prior.items() if not (is_level(k) or is_pass(k) or is_done(k))}
    for key, expected in prior.items():
        if is_done(key):  # “不要通关”那一场：看不出结没结算，按已打次数 +1 算（用户定的），不重打
            mid = state.num(key[: -len(f"@done{RECHECK}")])
            out[str(mid)] = out.get(str(mid), 0) + 1
            ctx.log("被顶号时那一场（不要通关）看不出结没结算，按已打过算，不重打")
            continue
        if is_pass(key):
            mid, room = (state.num(x) for x in key[: -len(RECHECK)].split("@"))
            now = _passes(ctx.info, room)
            if isinstance(now, str):
                return f"被顶号时那一场（关卡 {mid}）结算没结算确认不了（{now}），未继续"
            if now == expected:
                out[str(mid)] = out.get(str(mid), 0) + 1
                ctx.log(f"被顶号时那一场已经结算（通关次数 {expected - 1} → {now}），记成打过，不重打")
            elif now == expected - 1:
                ctx.log(f"被顶号时那一场没有结算（通关次数仍是 {now}），重打")
            else:
                return f"被顶号时那一场（关卡 {mid}）的通关次数对不上（开打前 {expected - 1}，现在 {now}），确认不了，未继续"
    for key, before in prior.items():
        if not is_level(key):
            continue
        mid = state.num(key[: -len(RECHECK)])
        q = quota.of(ctx.info, mid)
        if q.left is None:
            return f"被顶号时那一场（关卡 {mid}）算没算确认不了（{q.why}），未继续"
        if q.left < before:
            out[str(mid)] = out.get(str(mid), 0) + 1
            ctx.log(f"被顶号时那一场已经算数（剩余 {before} → {q.left:g}），记成打过，不重打")
        else:
            ctx.log(f"被顶号时那一场没有算数（剩余仍是 {q.left:g}），重打")
    return out


def read_times(ctx, task_id: str, limit: int, default: Any = 1) -> int | TaskResult:
    """任务的“次数”选项：留空 = 0（调用方按不执行处理）；不是 0–limit 的整数 → BLOCKED 结果，调用方原样返回。"""
    raw = ctx.options.get("times", default)
    times = 0 if raw in (None, "") else state.num(raw)
    if times is None or not 0 <= times <= limit:
        return TaskResult(task_id, BLOCKED, f"次数必须在 1–{limit} 之间（0 = 不执行）")
    return times


def _picked_levels(task_id: str, kind: str, raw_levels: Iterable[Any]) -> list[Level] | TaskResult:
    """勾选的关卡（去重）；有一个不是这类的可挑战关卡就整个任务 BLOCKED。"""
    levels: dict[int, Level] = {}
    for raw in raw_levels:
        mid = state.num(raw)
        lv = level(mid) if mid is not None else None
        if lv is None or lv.kind != kind:
            return TaskResult(task_id, BLOCKED, f"{raw} 不是可直接挑战的{KIND_NAME[kind]}关卡，未执行任何关卡")
        levels.setdefault(lv.mid, lv)
    if kind in (MAIN, ELITE):  # 从第一关往后打，不按勾选顺序（后一关要前一关通关才解锁；编号顺序 = nextId 顺序）
        return sorted(levels.values(), key=lambda lv: lv.mid)
    return list(levels.values())


def run_kind(ctx, task_id: str, kind: str,
             battle_stats: Mapping[str, Any] | None = None,
             battle_items: Iterable[int] | None = None):
    """三个任务共用的入口。options: levels=[关卡id…]，times=每关几次。

    没选关卡、或次数留空/为 0 → 不执行（skipped）。精英/噩梦的次数还受免费次数限制，用完即止。
    精英另有 stones_only=True：地面掉落只捡强化石，其余留在地上（翻牌照常）。
    """
    raw_levels = ctx.options.get("levels") or []
    times = read_times(ctx, task_id, MAX_TIMES[kind], DEFAULT_TIMES)
    if isinstance(times, TaskResult):
        return times
    if not raw_levels:
        return TaskResult(task_id, SKIPPED, "没有选择关卡")
    if times == 0:
        return TaskResult(task_id, SKIPPED, "每关次数是 0，不执行")
    levels = _picked_levels(task_id, kind, raw_levels)
    if isinstance(levels, TaskResult):
        return levels
    return run_counted(ctx, task_id, levels, times, battle_stats=battle_stats, battle_items=battle_items)


def resume_done(ctx) -> dict[str, int]:
    """暂停（背包满等）前已经完成的次数 {键: 次数}；没有断点就是空。键由各任务自定（关卡 id / 层组 / "n"）。"""
    return {str(k): n for k, v in (ctx.options.get("resume_done") or {}).items() if (n := state.num(v)) and n > 0}


def run_counted(ctx, task_id: str, levels: list[Level], times: int,
                battle_stats: Mapping[str, Any] | None = None,
                battle_items: Iterable[int] | None = None):
    """每关 times 次，扣掉断点里已完成的次数后打 levels。"""
    prior = settle_rechecks(ctx, resume_done(ctx))
    if isinstance(prior, str):
        return TaskResult(task_id, BLOCKED, prior)
    todo = [lv for lv in levels if times - prior.get(str(lv.mid), 0) > 0]
    if not todo:
        return TaskResult(task_id, SUBMITTED, "暂停前已经打完设置的次数")
    return run_levels(ctx, task_id, todo, lambda lv: times - prior.get(str(lv.mid), 0), prior,
                      battle_stats=battle_stats, battle_items=battle_items)


def _level_summary(parts: list[str], gains: Gains) -> str:
    summary = (fought("、".join(parts)) if parts else "") + gain_note(gains)
    return f"{summary}；{left_behind(gains.left)}" if gains.left and summary else summary


def run_levels(ctx, task_id: str, levels: list[Level], times_of: Callable[[Level], int],
               prior: Mapping[str, int] | None = None,
               battle_stats: Mapping[str, Any] | None = None,
               battle_items: Iterable[int] | None = None):
    """依次打 levels，每关最多 times_of(关卡) 次（还受免费次数限制）；汇总成 TaskResult。
    prior 不为 None 时，结果的 progress 记下各关累计已结算次数（含 prior），供暂停后继续。
    盛典副本参数只交给第一场实际创建的副本，不随多关卡循环重复传递。"""
    gains, parts, stop = Gains(), [], None
    progress = dict(prior) if prior is not None else None
    pending_stats = battle_stats
    pending_items = tuple(battle_items or ())
    live = getattr(ctx, "progress", None) if prior is not None else None  # 每结算一次就记进 ctx.progress：程序被杀掉时断点也是最新的次数
    if live is not None:
        live.update(prior)
    try:
        for lv in levels:
            base = progress.get(str(lv.mid), 0) if progress is not None else 0
            note = (lambda n, key=str(lv.mid), base=base: live.__setitem__(key, base + n)) if live is not None else None
            done, stop = run_level(ctx, lv, times_of(lv), gains,
                                   battle_stats=pending_stats, battle_items=pending_items, on_done=note, recheck=True)
            if done or stop:
                pending_stats, pending_items = None, ()
            if done:
                parts.append(f"{lv.name}×{done}")
                if progress is not None:
                    progress[str(lv.mid)] = progress.get(str(lv.mid), 0) + done
            if stop:
                stop = f"{lv.name}：{stop}"
                break
    except UncertainOutcome as exc:
        raise UncertainOutcome((fought("、".join(parts)) + "；" if parts else "") + str(exc)) from exc
    summary = _level_summary(parts, gains)
    if stop:
        return TaskResult(task_id, BLOCKED, f"{summary + '；' if summary else ''}停在 {stop}", progress=progress)
    if not parts:
        return TaskResult(task_id, SKIPPED, "没有可用的免费次数")
    return TaskResult(task_id, SUBMITTED, summary, progress=progress)
