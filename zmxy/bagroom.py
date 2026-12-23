"""同物归库开着时，副本里要捡的东西背包放不下，就先归一次库再捡（归库见 tasks/warehouse_sync）。

开房、看宝箱的回复里就写着这一场掉什么，和背包的空位一比就知道放不放得下，不用等服务器说满了。
2026-12-23 账号1 存档1 真机（材料背包 205/205 满着）：
* 开着房间也能归库：背包没有的材料先被拒“道具背包空间不足”，不出房间归库（移走 2 种），同一件再捡就成功，照常结算；
* 归库夹在“结算”和“下一场开房”中间一起发也行（天墉城接着打 4 场，拾取、通关次数、背包全部对上）。
归库只移走仓库里已经有的种类，所以不一定腾得出地方；腾不出来就照原来的办法，捡到满了再停。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from . import state

CAPS = ("itemBagMax", "consumablesBagMax")  # 按 Prop.isConsume 分：0 材料、1 消耗品；2 卡片另有地方放，不占这两个背包


def _bag(info: Any) -> Mapping[str, Any]:
    bag = info.get("bag") if isinstance(info, Mapping) else None
    return bag if isinstance(bag, Mapping) else {}


def _kind(ident: int) -> int | None:
    return state.num((state.row("Prop", ident) or {}).get("isConsume"))


class BagNews:
    """登录（或刷新）之后背包里道具种类的变化，挂在 Session.bag_news 上。"""

    def __init__(self) -> None:
        self.kinds: dict[int, bool] = {}  # {编号: 现在在不在背包里}
        self.tidied: set[int] = set()  # 上次归库之后背包里还有的：没有新种类进来就不再归（归了也没东西可移）

    def clear(self) -> None:
        self.kinds.clear()
        self.tidied = set()

    def note(self, reply: Any) -> None:
        """记下回复 / 推送里新得到的（give）、归库移走的（moved）。"""
        if not isinstance(reply, Mapping):
            return
        for key, field, there in (("moved", "id", False), ("give", "subType", True)):
            rows = reply.get(key)
            for row in rows if isinstance(rows, list) else ():
                if isinstance(row, Mapping) and row.get("type", "item") == "item" and (ident := state.num(row.get(field))):
                    self.kinds[ident] = there

    def held(self, info: Any) -> set[int] | None:
        """背包里现在有哪些道具；登录信息里没有背包 → None。用掉的看不出来，所以只会多算，不会少算。"""
        rows = _bag(info).get("item")
        if not isinstance(rows, (Mapping, list)):
            return None
        ids = {state.num(row.get("id")) for row in (rows.values() if isinstance(rows, Mapping) else rows) if isinstance(row, Mapping)}
        return {i for i in ids if i and self.kinds.get(i, True)} | {i for i, there in self.kinds.items() if there}

    def fits(self, info: Any, ids: Iterable[int], spare: int = 0) -> bool:
        """再得到这些道具放得下吗（同一种只占一格），材料背包另外留 spare 格。读不准就当放得下：真满了服务器会拒绝。"""
        held, caps = self.held(info), [state.num(_bag(info).get(k)) for k in CAPS]
        if held is None or None in caps:
            return True
        new = [_kind(i) for i in set(ids) - held]
        have = [_kind(i) for i in held]
        return all(not (want := new.count(kind) + (spare if kind == 0 else 0)) or have.count(kind) + want <= cap for kind, cap in enumerate(caps))


def item_of(drop: Mapping[str, Any]) -> int | None:
    """这件掉落是哪种道具；灵魂、经验这些不占背包的 → None。"""
    return state.num(drop.get("subType")) if drop.get("type") == "item" else None


def make_room(ctx: Any, ids: Iterable[int] = (), spare: int = 0, full: bool = False) -> bool:
    """要捡的 ids 放不下就归一次库；full：服务器已经说满了，直接归。返回有没有东西移进仓库。
    ctx.tidy 是 None（同物归库没开）时什么也不做。"""
    tidy = getattr(ctx, "tidy", None)
    if tidy is None:
        return False
    news = ctx.session.bag_news
    if not full and (news.fits(ctx.info, ids, spare) or not (news.held(ctx.info) or set()) - news.tidied):
        return False
    moved = tidy()
    news.tidied = news.held(ctx.info) or set()
    if moved:
        ctx.session.bag_full = False  # 已经腾出地方：不用再停下来等用户清背包
    return moved
