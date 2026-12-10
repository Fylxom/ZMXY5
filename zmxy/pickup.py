"""拾取过滤：哪些地面掉落留在地上（不发拾取请求）。全部由数据表判定。

* 不拾取（按存档）：``kind`` 把掉落归到 OPTIONS 之一：前四类认得出的归各自那类，其余全归“物品”（other）。
* 只捡强化石（精英关卡的选项）：``is_stone``。
"""

from __future__ import annotations

from typing import Any, Mapping

from . import data

OTHER = "other"
OPTIONS = (("spirit", "灵魂"), ("exp", "经验"), ("pet_exp", "宠物经验"), ("potion", "萝卜/蓝瓶"), (OTHER, "物品"))  # (键, 界面文字)

_BY_SUBTYPE = {("coin", "spirit"): "spirit", ("coin", "exp"): "exp", ("petattr", "petexp"): "pet_exp"}
_POTION = 1014  # Prop.propType：萝卜、蓝瓶、蓝壶、各种蟠桃
_STONE = "强化道具"  # Prop.nameType（背包分类）：万能强化石、各色强化石、晶石、灵纹妖玉。不能看名字：宝石也常以"石"结尾
_ID_KEYS = ("subType", "itemId", "propId")


def _props(drop: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """掉落里的道具编号对应的 Prop 记录。"""
    rows = (data.row("Prop", drop[key]) for key in _ID_KEYS if str(drop.get(key)).isdigit())
    return [row for row in rows if row]


def kind(drop: Mapping[str, Any]) -> str:
    """掉落属于 OPTIONS 里的哪一类：不是前四类的都算“物品”（OTHER）。"""
    type_, sub = drop.get("type", drop.get("dropType")), drop.get("subType")
    row = data.row("ObjectType", type_) if str(type_).isdigit() else None  # 数字 type 是 ObjectType 的编号
    if row:
        type_, sub = row.get("type"), row.get("subType")
    type_ = str(type_).lower()
    if type_ == "item":
        return "potion" if any(prop.get("propType") == _POTION for prop in _props(drop)) else OTHER
    return _BY_SUBTYPE.get((type_, str(sub).lower()), OTHER)


def is_stone(drop: Mapping[str, Any]) -> bool:
    return any(prop.get("nameType") == _STONE for prop in _props(drop))
