"""奖励展示：从响应里统计获得了什么，只用于汇报，不参与任何判断。"""

from __future__ import annotations

from collections import Counter
from typing import Any, Mapping

from . import data, state

_AMOUNTS = ("spirit", "exp", "petEXP")
# 资源字段名 → 汇报用中文名：先看这里的人工指定，再查 ObjectType 表（subType → describe），最后查 Prop。键与服务器字段拼写完全一致
RESOURCE_NAMES = {
    # ObjectType 里 duelPoint 和 activePoint 都叫“活跃度”。查客户端脚本：activePoint 是成长之路的活跃度（同时累加到每日、每周两个计数）；
    # duelPoint 是阵营对抗活动（萌哥/教主热度）的个人活跃度，不分日周，奖励里常和 activePoint 成对发放；
    # 该活动 2026/9/13 已下架（用户说以后还会返场），期间成长奖励配置里的 duelPoint 照常由服务器发放
    "duelPoint": "阵营活跃度",
    "holidayMoney": "盛典积分",  # ObjectType 里是“清禾积分”，当前活动按用户说法
    "101037001": "扫荡水晶",  # Prop 表里叫“速通水晶”
    # 免费学艺给的是“学以致用”buff（BuffScene 401001~401004 对应 Lv.1~Lv.4）
    "401001": "学以致用Lv.1", "401002": "学以致用Lv.2", "401003": "学以致用Lv.3", "401004": "学以致用Lv.4",
}
BUFF_IDS = {"401001", "401002", "401003", "401004"}  # RESOURCE_NAMES 里属于 buff 的编号（学以致用）
_ID_KEYS = ("itemId", "propId", "goodsId", "subType", "entityId")
_COUNT_KEYS = ("count", "num", "number")


def _find(value: Any, keys: tuple[str, ...]) -> int | None:
    if isinstance(value, Mapping):
        for key in keys:
            if key in value and (n := state.num(value[key])) is not None:
                return n
        children = value.values()
    elif isinstance(value, list):
        children = value
    else:
        return None
    for child in children:
        if (n := _find(child, keys)) is not None:
            return n
    return None


def _walk_give(value: Any, out: Counter) -> None:
    if isinstance(value, list):
        for child in value:
            _walk_give(child, out)
    elif isinstance(value, Mapping):
        ident = next((value[k] for k in _ID_KEYS if value.get(k) not in (None, "")), None)
        amount = next((state.num(value[k]) for k in _COUNT_KEYS if state.num(value.get(k)) is not None), None)
        counted = ident is not None and amount is not None and amount > 0
        if counted:
            out[str(ident)] += amount
        for key in _AMOUNTS:
            if (n := state.num(value.get(key))) and n > 0:
                out[key] += n
        if counted:
            return  # 一件物品记一次：不再往它里面找（嵌套同一物品会算两遍）
        for child in value.values():
            if isinstance(child, (list, Mapping)):
                _walk_give(child, out)


def _gives(value: Any, out: Counter) -> None:
    """只认服务器响应里的 ``give`` 字段（待拾取的 drops 不算奖励）。"""
    if isinstance(value, list):
        for child in value:
            _gives(child, out)
    elif isinstance(value, Mapping):
        for key, child in value.items():
            if key == "give":
                _walk_give(child, out)
            elif isinstance(child, (list, Mapping)):
                _gives(child, out)


@data.cached
def _kind_names() -> dict[str, str]:
    """ObjectType 表：subType → describe（重名取表里第一个）。"""
    out: dict[str, str] = {}
    for kind in data.table("ObjectType").values():
        if isinstance(kind, Mapping) and isinstance(kind.get("subType"), str) and kind.get("describe"):
            out.setdefault(kind["subType"], str(kind["describe"]))
    return out


def _report_name(ident: str) -> tuple[str, bool]:
    """（汇报名, 是不是 buff）：buff 没有数量的说法，不写 ×N。"""
    if ident in RESOURCE_NAMES:
        return RESOURCE_NAMES[ident], ident in BUFF_IDS
    if ident in _kind_names():
        return _kind_names()[ident], False
    for table in ("Prop", "Rune", "BuffScene"):  # 在线福利、节日手动领取给的是 buff 编号，名字随活动换，所以查表不写死
        row = data.row(table, ident) if ident.isdigit() else None
        if isinstance(row, Mapping) and row.get("name"):
            return str(row["name"]), table == "BuffScene"
    return ident, False


class Gains:
    def __init__(self) -> None:
        self.items: Counter = Counter()
        self.left = 0  # 按"不拾取" / "只捡强化石"设置留在地上的掉落数
        self.elite_sweep: int | None = None  # 服务器最近一次给出的 everyDaySetting.eliteSweep（今日已得万能强化石）

    def add(self, response: Any, pushes: list[Any]) -> None:
        got: Counter = Counter()
        _gives(response, got)
        if not got:  # 响应没有 give 时才看推送，避免同一奖励算两遍
            _gives(pushes, got)
        self.items.update(got)
        count = _find(response, ("eliteSweep",))
        if count is None:
            count = _find(pushes, ("eliteSweep",))
        if count is not None and count >= 0:
            self.elite_sweep = count

    def text(self, limit: int = 8) -> str:
        shown = []
        for k, v in self.items.most_common(limit):
            label, buff = _report_name(k)
            shown.append(label if buff else f"{label}×{v}")
        more = len(self.items) - limit
        return "、".join(shown) + (f" 等{len(self.items)}项" if more > 0 else "")


def item_name(ident: Any) -> str | None:
    """物品 / 符文编号 → 名字；表里都没有 → None。"""
    if not str(ident).isdigit():
        return None
    for table in ("Prop", "Rune"):
        row = data.row(table, ident)
        if isinstance(row, Mapping) and row.get("name"):
            return str(row["name"])
    return None


def gain_note(gains: Gains) -> str:
    """汇报用：有奖励时返回 "；获得 …"，否则空串。"""
    return f"；获得 {gains.text()}" if gains.items else ""
