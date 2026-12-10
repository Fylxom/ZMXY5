"""照游戏客户端，用写请求回复里的 ``consume`` / ``give`` 改进角快照里的背包道具和货币，省掉一次读状态。

客户端 ConsumeItemCmd / GiveItemCmd 就是这样一路改本地数据的，中途不重读。每个函数返回 False = 回复和预期对不上
（类型认不出、数量会变负、背包读不准），调用方改用 ``ctx.refresh()`` 重新读。
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from . import state


def _rows(info, warehouse=False):
    bag = info.get('bag') if isinstance(info, Mapping) else None
    rows = bag.get('warehouseItem' if warehouse else 'item') if isinstance(bag, Mapping) else None
    return rows if isinstance(rows, dict) else None


def add_item(info, item_id, delta, *, warehouse=False) -> bool:
    """背包/仓库某物品加减 delta；数量会变成负数或读不准就返回 False。"""
    rows, item_id = _rows(info, warehouse), state.num(item_id)
    if rows is None or item_id is None or type(delta) is not int:
        return False
    key = next((k for k, row in rows.items() if isinstance(row, Mapping) and state.num(row.get('id')) == item_id), None)
    if key is None:
        if delta < 0:
            return False
        if delta:
            rows[str(item_id)] = {'id': item_id, 'count': delta, 'type': 'item'}
        return True
    count = state.num(rows[key].get('count'))
    if count is None or count + delta < 0:
        return False
    if count + delta == 0:
        rows.pop(key)
    else:
        rows[key]['count'] = count + delta
    return True


def apply_lists(info, reply, other: Callable[[int, Mapping[str, Any]], bool | None] | None = None) -> bool:
    """consume 扣、give 加。认道具（item）和货币（coin，进角信息顶层同名字段）；
    别的类型交给 ``other(符号, 行)``，它返回 None 或没给 ``other`` 就算认不出，返回 False。"""
    if not isinstance(reply, Mapping):
        return False
    for sign, key in ((-1, 'consume'), (1, 'give')):
        rows = reply.get(key) or []
        if not isinstance(rows, list):
            return False
        for row in rows:
            if not isinstance(row, Mapping):
                return False
            kind, count = row.get('type'), state.num(row.get('count'))
            if kind in ('item', 'coin') and (count is None or count < 0):
                return False
            if kind == 'item':
                ok = add_item(info, row.get('subType'), sign * count)
            elif kind == 'coin':
                field = row.get('subType')
                value = state.num(info.get(field)) if isinstance(field, str) else None
                ok = value is not None and value + sign * count >= 0
                if ok:
                    info[field] = value + sign * count
            else:
                ok = other(sign, row) if other else None
            if not ok:
                return False
    return True


def spent(reply, item_id) -> int:
    """回复的 consume 里扣了多少个这个道具。"""
    rows = reply.get('consume') if isinstance(reply, Mapping) else None
    return sum(state.num(r.get('count')) or 0 for r in rows or [] if isinstance(r, Mapping)
               and r.get('type') == 'item' and state.num(r.get('subType')) == item_id)
