"""次数保护（副本部分）：从进角快照算出一个关卡还剩几次**免费**挑战。

规则来自客户端：
* 普通（主线）关卡不限次数：``dailyCountMax=-1`` 且无消耗；
* 精英关卡每关独立：``dailyCountMax + VIP 额外次数 - dungeon[关卡].dailyCount``（服务器给的是绝对计数）；
* 噩梦关卡共用一个宝箱次数池：``dungeonTreasure[共享组].remainCnt``；
* 噩梦天树王（``type=12``）、镇妖塔（``countdownMode>0``）的次数在专项查询里，尚未支持，一律无法确认。

``left=None`` 表示**无法确认**，调用方必须阻止，不能当成 0 或"可以试试"。
购买次数的路由由 ``guard`` 拒绝，这里不涉及。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping

from . import data, state

_UNREADABLE = object()  # 响应里没有副本记录容器：不知道这关的情况（和“容器在、没有这关的记录”不同）


@dataclass(frozen=True)
class Quota:
    key: tuple | None   # 记账键（Session.spent 用）；不限次数时为 None
    left: float | None  # None = 无法确认
    why: str = ""       # left 为 None 时的原因


def share_id(mid: int) -> int | None:
    """噩梦类关卡的共享次数组；没有则 0，表值损坏则 None。"""
    row = data.row("Dungeon", mid) or {}
    grade = data.row("DungeonGrade", mid) or {}
    ids = []
    for source in (row, grade):
        raw = source.get("treasureShareId")
        if raw is None:
            continue
        value = state.num(raw)
        if value is None or value < 0:
            return None
        ids.append(value)
    return max(ids, default=0)


def _no_vip_bonus(row: Mapping[str, Any]) -> bool:
    return str(row.get("vipCountMax", "-1")).strip() == "-1"


def _member_ids(raw: Any) -> tuple[int, ...] | None:
    """``shareDailyDungeonId``（``a;b;c``）→ 排好序的成员编号；格式不对 → None。"""
    if not isinstance(raw, str) or not raw.strip():
        return None
    parsed = [state.num(part) for part in raw.split(";")]
    if any(n is None or n <= 0 for n in parsed):
        return None
    return tuple(sorted(set(parsed)))


def _group_head(mid: int) -> tuple[int, Mapping[str, Any]] | None:
    """(组类型, 同类型里编号最小的 DungeonHelper 记录)；这关不在表里或类型无效 → None。"""
    rows = sorted((r for r in data.table("DungeonHelper").values() if isinstance(r, Mapping)),
                  key=lambda r: state.num(r.get("id")) or 0)
    mine = next((r for r in rows if state.num(r.get("id")) == mid), None)
    kind = state.num(mine.get("type")) if mine else None
    if kind is None or kind <= 0:
        return None
    return kind, next(r for r in rows if state.num(r.get("type")) == kind)


@data.cached
def _helper_group(mid: int) -> tuple[int, tuple[int, ...], int] | None:
    """DungeonHelper 共享次数组：(组类型, 成员, 合计上限)。

    客户端（getDungeonHelperNumRemain）：上限取同类型**第一条**（编号最小）记录对应关卡的
    ``dailyCountMax``，再减去**所有成员** dailyCount 之和——不是各关上限取最大值。
    成员的 VIP 额外次数不一致、或用 challengeNumMax 的重置类型（resetType=1）这里不支持，返回 None 当作未知。
    """
    head = _group_head(mid)
    if head is None:
        return None
    kind, first = head
    members = _member_ids(first.get("shareDailyDungeonId"))
    first_id = state.num(first.get("id"))
    if not members or mid not in members or first_id is None or first_id <= 0 or state.num(first.get("resetType")) != 0:
        return None
    cap = state.num((data.row("Dungeon", first_id) or {}).get("dailyCountMax"))
    if not cap or cap <= 0 or not all(_no_vip_bonus(data.row("Dungeon", m) or {}) for m in members):
        return None
    return kind, members, cap


def _vip_bonus(row: Mapping[str, Any], info: Mapping[str, Any]) -> int | None:
    """``vipCountMax`` 形如 ``a;b;c``（按 VIP 等级取值），``-1`` 表示没有额外次数。"""
    if _no_vip_bonus(row):
        return 0
    levels = [state.num(p) for p in str(row.get("vipCountMax")).strip().split(";")]
    level = state.vip_level(info)
    if level is None or any(n is None for n in levels) or not 0 <= level < len(levels):
        return None
    return max(0, levels[level])


def _record(info: Mapping[str, Any], mid: int) -> Any:
    """服务器给的这关记录（原样）；容器在而没有记录 → None；没有容器 → ``_UNREADABLE``。"""
    raw = info.get("dungeon")
    if isinstance(raw, Mapping):
        return raw.get(str(mid))
    if isinstance(raw, list):
        return next((r for r in raw if isinstance(r, Mapping) and state.num(r.get("id")) == mid), None)
    return _UNREADABLE


def _daily_used(info: Mapping[str, Any], mid: int) -> int | None:
    row = _record(info, mid)
    if row is _UNREADABLE:
        return None
    if row is None:
        return 0     # 容器存在而没有这关的记录：客户端按从未挑战处理
    count = state.num(row.get("dailyCount")) if isinstance(row, Mapping) else None
    return count if count is not None and count >= 0 else None


def _unsupported(row: Mapping[str, Any]) -> str | None:
    """这两类表里也是 dailyCountMax=-1、无消耗，但次数在专项查询里，不能当成不限。"""
    raw_type, raw_countdown = row.get("type"), row.get("countdownMode")
    dungeon_type = 0 if raw_type is None else state.num(raw_type)
    if dungeon_type is None or dungeon_type < 0:
        return "关卡类型无效，无法确认次数规则"
    if dungeon_type == 12:
        return "噩梦天树王的次数来自 getDungeonWingId，尚未支持"
    countdown = 0 if raw_countdown is None else state.num(raw_countdown)
    if countdown is None or countdown < 0:
        return "关卡特殊次数类型无效，无法确认"
    if countdown > 0:
        return "镇妖塔的次数来自 demonTower.count，尚未支持"
    return None


def _treasure_quota(info: Mapping[str, Any], share: int) -> Quota:
    key = ("treasure", share)
    pool = info.get("dungeonTreasure")
    if not isinstance(pool, Mapping):
        return Quota(key, None, "进角响应没有共享宝箱次数（dungeonTreasure）")
    entry = pool.get(str(share))
    if entry is None:
        return Quota(key, 0)  # 客户端：没有该组记录即没有剩余次数
    left = state.num(entry.get("remainCnt")) if isinstance(entry, Mapping) else None
    if left is None or left < 0:
        return Quota(key, None, "共享宝箱次数 remainCnt 无效")
    return Quota(key, left)


def _helper_quota(info: Mapping[str, Any], members: tuple[int, ...], cap: int) -> Quota:
    # 记账键用成员列表：九宫的普通/精英/四象/七宝是不同的组类型，但共用同一份成员和次数
    key = ("helper", members)
    used = [_daily_used(info, m) for m in members]
    if any(n is None for n in used):
        return Quota(key, None, "服务器未返回共享次数组的已用次数（dailyCount）")
    return Quota(key, cap - sum(used))


def _own_quota(info: Mapping[str, Any], mid: int, row: Mapping[str, Any], cap: int) -> Quota:
    key = ("daily", mid)
    bonus, used = _vip_bonus(row, info), _daily_used(info, mid)
    if bonus is None:
        return Quota(key, None, "无法确认 VIP 额外次数")
    if used is None:
        return Quota(key, None, "服务器未返回今日已用次数（dailyCount）")
    return Quota(key, cap + bonus - used)


def of(info: Mapping[str, Any], mid: int) -> Quota:
    row = data.row("Dungeon", mid)
    if not isinstance(row, Mapping):
        return Quota(None, None, "关卡不在数据表中")
    if why := _unsupported(row):
        return Quota(None, None, why)
    share = share_id(mid)
    if share is None:
        return Quota(None, None, "共享宝箱次数组配置无效")
    if share > 0:
        return _treasure_quota(info, share)
    cap, cost = state.num(row.get("dailyCountMax")), state.num(row.get("consume_count"))
    if cap == -1 and cost is not None and cost <= 0:
        return Quota(None, math.inf)
    if cap is None or cap <= 0:
        return Quota(None, None, "无法确定每日次数规则")
    group = _helper_group(mid)
    if group is not None:
        return _helper_quota(info, group[1], group[2])
    if any(str(mid) in str(r.get("shareDailyDungeonId")).split(";") for r in data.table("DungeonHelper").values()):
        return Quota(("daily", mid), None, "该关卡属于共享次数组，但组规则无法确认")
    return _own_quota(info, mid, row, cap)


def _level_short(info: Mapping[str, Any], need: int) -> str | None:
    levels = [state.num(r.get("level")) for r in (info.get("p1"), info.get("p2")) if isinstance(r, Mapping)]
    levels = [n for n in levels if n is not None]
    if not levels:
        return "无法读取角色等级"
    return f"角色等级不足（需要 {need} 级）" if max(levels) < need else None


def _prev_missing(info: Mapping[str, Any], prev: list[int | None]) -> str | None:
    for n in prev:
        if n is None or n <= 0:
            return "前置关卡编号无法识别"
        rec = _record(info, n)
        if rec is _UNREADABLE:
            return "无法读取通关记录（dungeon）"
        passed = state.num(rec.get("passNum")) if isinstance(rec, Mapping) and rec else 0
        if passed is None:
            return f"前置关卡 {n} 的通关记录缺少 passNum"
        if passed < 1:
            from .dungeon_levels import display_name
            name = display_name((data.row("Dungeon", n) or {}).get("name", n))
            return f"前置关卡 {name}({n}) 未通关"
    return None


def locked(info: Mapping[str, Any], mid: int) -> str | None:
    """关卡还不能进的原因（客户端 getCanEnterLevel：角色等级 ≥ needLevel，prevId 每个前置关 passNum ≥ 1）。
    能进返回 None；读不到等级或通关记录也算不能进（不猜）。"""
    row = data.row("Dungeon", mid)
    if not isinstance(row, Mapping):
        return "关卡不在数据表中"
    need = state.num(row.get("needLevel"))
    if need is None or need < 0:
        return "无法读取关卡等级要求"
    if need > 0 and (why := _level_short(info, need)):
        return why
    prev = [state.num(x) for x in str(row.get("prevId", "-1")).split(";")]
    return None if prev[0] == -1 else _prev_missing(info, prev)
