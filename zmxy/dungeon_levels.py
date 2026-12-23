"""关卡数据：哪些编号是可挑战的关卡、各走哪些房间。全部由数据表判定，不发请求。"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any, Mapping

from . import data, quota, state

MAIN, HIDDEN, ELITE, NIGHTMARE, QUICK, SPECIAL, WANXIANG, ANCIENT = "main", "hidden", "elite", "nightmare", "quick", "special", "wanxiang", "ancient"
KIND_OF_DIFFICULT = {0: MAIN, 1: ELITE, 2: NIGHTMARE}
_HIDDEN_WORDS = ("隐藏", "饰品")  # 隐藏关 / 饰品 Boss 的房间名标记
# 每类关卡链的第一关。表里 difficult=0 还混着上古蛮荒、北冥、善见城、宝舟渡口、善法堂、
# 测试关（甚至 997/998"点进来就封号"）等别的玩法，只有沿 nextId 走得到的才是真正的关卡。
CHAIN_START = {MAIN: 1, ELITE: 30010, NIGHTMARE: 40010}


@dataclass(frozen=True)
class Level:
    mid: int
    kind: str
    name: str
    rooms: tuple[int, ...]  # 依次创建的房间；最后一个房间负责结算
    score: int = 0          # 结算时提交的小游戏分数（sceneBuffScore），只有福禄寿用


def _is_hidden_room(row: Mapping[str, Any]) -> bool:
    return any(word in display_name(row.get("name")) for word in _HIDDEN_WORDS)


@data.cached
def _finished_by() -> dict[int | None, list[str]]:
    """各关由哪些房间结算：{finishBId: [房间编号]}，按表里的顺序。八十多个主线关各翻一遍整张表要 10 毫秒，先整理好。"""
    rooms: dict[int | None, list[str]] = {}
    for key, row in data.table("Dungeon").items():
        rooms.setdefault(state.num(row.get("finishBId")), []).append(key)
    return rooms


@data.cached
def _boss_route(mid: int) -> tuple[int, ...]:
    """主线传送门路线：沿 ``fromId`` 找到最终 ``finishBId`` 回到本关的房间。

    有些关卡会经过多个中间房（例如东极妙严宫的地宫），不能只检查 Boss 房是否
    直接挂在主线记录下。隐藏关和饰品房不属于主线路线。
    """
    table = data.table("Dungeon")
    for key in _finished_by().get(mid, ()):
        route: list[int] = []
        current = state.num(key)
        seen: set[int] = set()
        while current is not None and current != mid and current not in seen:
            seen.add(current)
            room = table.get(str(current))
            if not isinstance(room, Mapping) or _is_hidden_room(room):
                break
            route.append(current)
            parent = state.num(room.get("fromId"))
            if parent == mid:
                return tuple(reversed(route))
            if parent is None or parent <= 0:
                break
            current = parent
    return ()


@data.cached
def portal_boss_room(mid: int) -> int | None:
    """直接挂在本关下的传送门 Boss 房（特殊副本如天树王仍使用此入口）。"""
    for key, row in data.table("Dungeon").items():
        if state.num(row.get("fromId")) == mid and state.num(row.get("finishBId")) == mid and not _is_hidden_room(row):
            return state.num(key)
    return None


def _links(row: Mapping[str, Any]) -> set[int]:
    return {n for part in str(row.get("comefromId")).replace(",", ";").split(";") if (n := state.num(part.strip())) and n > 0}


@data.cached
def _chain(kind: str) -> frozenset[int]:
    table, found, mid = data.table("Dungeon"), set(), CHAIN_START[kind]
    while isinstance(mid, int) and mid > 0 and mid not in found and str(mid) in table:
        found.add(mid)
        mid = table[str(mid)].get("nextId")
    return frozenset(found)


@data.cached
def _hidden_route(mid: int) -> tuple[int, ...] | None:
    """隐藏关的房间路线：先进入所属主线关的房间（fromId），再沿 comefromId 一路走到
    finishBId 指回该主线关的房间，由最后一间结算。找不到完整路线就不是可选关卡。"""
    table = data.table("Dungeon")
    row = table.get(str(mid))
    parent = row.get("fromId") if row else None
    if parent not in _chain(MAIN) or not _is_hidden_room(row):
        return None
    if parent not in _links(row):
        return None
    if row.get("finishBId") == parent:
        return (parent, mid)

    def find(room: int, seen: frozenset[int]) -> tuple[int, ...] | None:
        for key, child in table.items():  # 表的顺序就是客户端声明的房间顺序
            child_id = int(key)
            if child_id in seen or room not in _links(child):
                continue
            if child.get("finishBId") == parent:
                return (child_id,)
            if (rest := find(child_id, seen | {child_id})) is not None:
                return (child_id, *rest)
        return None

    rest = find(mid, frozenset({parent, mid}))
    return None if rest is None else (parent, mid, *rest)


def _hidden_level(mid: int, row: Mapping[str, Any]) -> Level | None:
    """隐藏关：不限次数且没有任何消耗（分界廊饰品 BOSS 要 2000 灵魂，次数规则也不明，不支持）。"""
    route = _hidden_route(mid)
    cap, cost = row.get("dailyCountMax"), row.get("consume_count")
    if route is None or cap != -1 or not isinstance(cost, int) or cost > 0:
        return None
    table = data.table("Dungeon")
    return Level(mid, HIDDEN, display_name(table[str(table[str(mid)]["fromId"])]["name"]), route)  # 显示名用所属主线关的名字


def _shares(mid: int) -> bool:
    """有共享宝箱次数组。表值损坏（share_id 给 None）也算没有：这关不提供，不拿 None 去比大小。"""
    return (quota.share_id(mid) or 0) > 0


def _has_count_rule(kind: str, mid: int, row: Mapping[str, Any]) -> bool:
    cap = row.get("dailyCountMax")
    if kind == ELITE:
        return isinstance(cap, int) and cap > 0  # 每关独立的每日次数
    if kind == NIGHTMARE:
        return _shares(mid)                      # 共用宝箱次数池
    return cap == -1                             # 不限次数（排除测试关卡）


# 数据表里有的生僻字是用两个字拼出来的（游戏字体里没有这个字），显示时换成真正的一个字
SPLIT_CHARS = {"圭阝": "邽"}  # 上古蛮荒 1400110“邽山”，表里写作 圭(572D)+阝(961D)


def display_name(raw) -> str:
    name = str(raw)
    for split, char in SPLIT_CHARS.items():
        name = name.replace(split, char)
    return name


@data.cached
def level(mid: int) -> Level | None:
    """可直接挑战的主线/隐藏/精英/噩梦关卡；其他编号（房间、别的玩法…）返回 None。"""
    row = data.row("Dungeon", mid)
    if not isinstance(row, Mapping) or row.get("type") is not None:
        return None
    kind = KIND_OF_DIFFICULT.get(row.get("difficult"))
    if kind == MAIN and mid not in _chain(MAIN):
        return _hidden_level(mid, row)
    if kind is None or mid not in _chain(kind):
        return None
    if row.get("fromId") != -1 or row.get("finishBId") not in (0, -1) or not _has_count_rule(kind, mid, row):
        return None
    # 主线可能经由中间房进入传送门 Boss 房；精英的主记录本身就是 Boss 战，
    # 同名 "-BOSS" 记录掉落为空，不进；噩梦没有 Boss 房。
    route = _boss_route(mid) if kind == MAIN else ()
    return Level(mid, kind, display_name(row.get("name")), (mid, *route))


def _entry_row(mid: int, difficult: int) -> Mapping[str, Any] | None:
    """玩法入口关卡的记录：difficult 相符、不是别的专项类型。"""
    row = data.row("Dungeon", mid)
    if not isinstance(row, Mapping) or row.get("difficult") != difficult or row.get("type") is not None:
        return None
    return row


def plain_level(mid: int, kind: str, rooms: tuple[int, ...] | None = None, score: int = 0) -> Level | None:
    """活动 / 特殊副本（Dungeon.difficult=3，创建→拾取→结算，无翻牌）。rooms 默认只有本关一间。"""
    row = _entry_row(mid, 3)
    if row is None or row.get("fromId") != -1 or row.get("finishBId") != 0:
        return None
    return Level(mid, kind, display_name(row.get("name")), rooms or (mid,), score)


def wanxiang_level(mid: int) -> Level | None:
    """万象古树（丹熏山）：difficult=41，共享宝箱次数；单房间，击败妖王后领宝箱再结算。"""
    row = _entry_row(mid, 41)
    if row is None or row.get("fromId") != -1 or row.get("finishBId") != 0 or not _shares(mid):
        return None
    return Level(mid, WANXIANG, display_name(row.get("name")), (mid,))


def ancient_level(mid: int) -> Level | None:
    """上古蛮荒（difficult=3）：多人版 1400101–1400113 与单人版 1410101–1410113 都是 createSinglePlayerCopy 直接创建。
    共享宝箱次数，击败首领后领宝箱再结算，不翻牌，创建响应里的地面掉落不管（客户端也只领首领宝箱）。"""
    row = _entry_row(mid, 3)
    if row is None or mid // 100 not in (14001, 14101) or not 1 <= mid % 100 <= 13 or row.get("fromId") != -1 or not _shares(mid):
        return None
    return Level(mid, ANCIENT, display_name(row.get("name")), (mid,))


def quick_level(mid: int) -> Level | None:
    """快速养成的轮换 Boss。"""
    return plain_level(mid, QUICK)


@data.cached
def tower_route(start: int) -> tuple[int, ...] | None:
    """普通九宫玄塔一层的房间路线：起点 → 中间房间 → Boss 房（finishBId 指回起点，由它结算）。

    中间房间 = ``comefromId`` 含起点、没有 finishBId 的房间；它们之间可能是并行分支（坎宫的 2、3 号房），
    取能走到 Boss 房的最长路线，长度相同取房间号小的（与旧版一致）。找不到完整路线返回 None。
    """
    table = data.table("Dungeon")
    boss = next((int(k) for k, r in table.items() if r.get("finishBId") == start and int(k) != start), None)
    if boss is None:
        return None
    middle = [int(k) for k, r in table.items()
              if int(k) not in (start, boss) and start in _links(r) and r.get("finishBId") in (None, 0)]
    links = {room: _links(table[str(room)]) for room in sorted([*middle, boss])}  # 每间房的来路只解析一次（走路线时会反复问）
    routes: list[tuple[int, ...]] = []

    def walk(here: int, path: tuple[int, ...]) -> bool:
        """记下能走到 Boss 房的路线。每间房都走过了就返回 True、不再找：不会有更长的，又是从小号房间走起，同样长的里它就是要的那条
        （五层有七个中间房间，全部走法找完要 20 毫秒）。"""
        if here == boss:
            routes.append(path)
            return len(path) == len(links) + 1
        return any(walk(room, (*path, room)) for room, come in links.items() if here in come and room not in path)

    walk(start, (start,))
    return min(routes, key=lambda r: (-len(r), r)) if routes else None


def catalog(kind: str) -> list[tuple[int, str]]:
    """某类可选关卡 [(编号, 名称)]，按编号排序；重名的加编号区分。"""
    levels = [lv for mid in sorted(int(k) for k in data.table("Dungeon")) if (lv := level(mid)) and lv.kind == kind]
    names = Counter(lv.name for lv in levels)
    return [(lv.mid, lv.name if names[lv.name] == 1 else f"{lv.name} {lv.mid}") for lv in levels]


def first_card_is_free(mid: int) -> bool:
    """首张翻牌的点券和物品消耗都为 0（DungeonGrade 的第一项）。"""
    grade = data.row("DungeonGrade", mid) or {}

    def first(value: Any) -> int | None:
        return state.num(str(value).split(";")[0])

    return first(grade.get("treasurePointTicket")) == 0 and first(grade.get("treasureItemNum")) == 0
