"""精英 / 噩梦结算后的翻牌：免费翻一张；噩梦可选用钥匙再翻一张。"""

from __future__ import annotations

import json
from typing import Any, Callable, Mapping

from . import data, state
from .dungeon_gains import item_name
from .dungeon_levels import NIGHTMARE, Level

R_GET_CARD = "scene.copyHandler.getCard"
R_TURN_CARD = "scene.copyHandler.turnCard"
GEM_BOX_2 = 101098002  # 2级宝石盒
KEY_BOX_ODDS = (2, 3)  # 下一张翻到 2 级宝石盒的概率（盒子数 / 剩余牌数）不小于 2/3 才用钥匙翻牌


def _key_costs(mid: int) -> tuple[int, list[int]] | None:
    """(钥匙物品 id, 每张牌消耗的钥匙数)。表里没有钥匙价（只能花点券）或格式不对 → None。"""
    grade = data.row("DungeonGrade", mid) or {}
    key = state.num(grade.get("treasureItemId"))
    costs = [state.num(c) for c in str(grade.get("treasureItemNum")).split(";")]
    tickets = str(grade.get("treasurePointTicket")).split(";")
    if not key or key <= 0 or len(costs) < 2 or len(costs) != len(tickets) or None in costs:
        return None
    if costs[0] != 0 or any(c <= 0 for c in costs[1:]):
        return None
    return key, costs


def _box_count(cards: list[Mapping[str, Any]]) -> int:
    return sum(1 for c in cards if str(c.get("subType")) == str(GEM_BOX_2))


def _box_odds_high(cards: list[Mapping[str, Any]]) -> bool:
    """剩余牌里 2 级宝石盒的占比（按牌数）是否不小于 KEY_BOX_ODDS。"""
    return bool(cards) and _box_count(cards) * KEY_BOX_ODDS[1] >= len(cards) * KEY_BOX_ODDS[0]


def _card_name(card: Mapping[str, Any]) -> str:
    sub = str(card.get("subType"))
    return f"{item_name(sub) or sub}" + (f"×{card['count']}" if card.get("count") is not None else "")


def _cards(items: list) -> list[dict[str, Any]]:
    """getCard 应答里的四张牌 → [{"subType", "count"}]。服务器有两种给法：物品对象，或只给物品 id（客户端 GameOverView
    两种都读：``rewardItems[i].subType`` / ``getPropVoById(rewardItems[i])``）；只给 id 时不知道数量（count=None）。读不懂的那张丢掉。"""
    out = []
    for c in items:
        if isinstance(c, Mapping) and c.get("subType") not in (None, ""):
            out.append({"subType": str(c["subType"]), "count": c.get("count")})
        elif isinstance(c, (int, str)) and not isinstance(c, bool) and state.num(c) is not None:
            out.append({"subType": str(state.num(c)), "count": None})
    return out


def _take(left: list[dict[str, Any]], got: Mapping[str, Any]) -> dict[str, Any] | None:
    """剩余的牌里哪一张是刚翻到的（物品相同；牌带数量时数量也要相同）。"""
    return next((c for c in left if c["subType"] == str(got.get("subType")) and c["count"] in (None, got.get("count"))), None)


def _cards_after_free(cards: Mapping[str, Any], first: Mapping[str, Any], total: int,
                      note: Callable[[str], None]) -> list[dict[str, Any]] | None:
    """免费牌翻完后剩下的牌；读不懂应答就写明原因返回 None。"""
    items, give = cards.get("items"), first.get("give")
    if not isinstance(items, list) or not isinstance(give, list) or not give:
        note("读不懂四张牌或首张牌的应答，不用钥匙")
        return None
    left = _cards(items)
    got = give[0] if isinstance(give[0], Mapping) else {}
    taken = _take(left, got)
    if len(left) != total or taken is None:  # 对不上四张牌就不猜；把原始应答写出来，方便核对服务器到底给了什么
        raw = json.dumps({"items": items, "give": give}, ensure_ascii=False, default=str)[:300]
        note(f"四张牌读出 {len(left)} 张（应为 {total}）或对不上免费翻到的牌，不猜，不用钥匙；应答 {raw}")
        return None
    left.remove(taken)
    note(f"免费翻到 {_card_name({**taken, 'count': got.get('count')})}；剩余 {'、'.join(_card_name(c) for c in left)}")
    return left


def _turn_paid(ctx, req: Callable[..., Mapping[str, Any]], left: list[dict[str, Any]], key: int, stock: int, cost: int,
               note: Callable[[str], None]) -> None:
    """按概率和钥匙数决定翻不翻下一张。"""
    spent = ctx.session.spent
    odds = f"2 级宝石盒 {_box_count(left)}/{len(left)}（需要至少 {KEY_BOX_ODDS[0]}/{KEY_BOX_ODDS[1]}）"
    have = stock - spent[("card_key", key)]
    if ctx.stopped:
        return note("已被用户停止，不用钥匙")
    if not _box_odds_high(left):
        return note(f"{odds}，概率不够，不用钥匙")
    if have < cost:
        return note(f"{odds}，但钥匙不够（有 {have}，需要 {cost}），不翻")
    note(f"{odds}，用 {cost} 把钥匙再翻一张（钥匙 {have}）")
    spent[("card_key", key)] += cost  # 先占用：请求结果未知时不能当作没用过
    give = req(R_TURN_CARD).get("give")
    got = give[0] if isinstance(give, list) and give and isinstance(give[0], Mapping) else {}
    taken = _take(left, got)
    if taken is None:
        return note("钥匙翻牌的应答对不上剩余的牌（已扣钥匙，按已用处理）")
    note(f"钥匙翻到 {_card_name({**taken, 'count': got.get('count')})}")


def _turn_with_keys(ctx, req: Callable[..., Mapping[str, Any]], lv: Level, cards: Mapping[str, Any], first: Mapping[str, Any]) -> None:
    """免费牌翻完后，下一张翻到 2 级宝石盒的概率 ≥ 2/3 就用钥匙再翻一张（最多一张）。看不懂应答或钥匙不够就不翻。
    每个判断都写进日志，方便核对为什么翻 / 为什么没翻。"""

    def note(text: str) -> None:
        ctx.log(f"{lv.name} 翻牌：{text}")

    plan = _key_costs(lv.mid)
    if plan is None:
        return note("这一关的钥匙价格读不出来（表里没有钥匙价或格式不对），不用钥匙")
    key, costs = plan
    left = _cards_after_free(cards, first, len(costs), note)
    if left is None:
        return None
    stock = state.bag_count(ctx.info, key)
    if stock is None:
        return note("读不到背包里的钥匙数量，不用钥匙")
    return _turn_paid(ctx, req, left, key, stock, costs[1], note)


def turn_cards(ctx, req: Callable[..., Mapping[str, Any]], lv: Level, cards: Mapping[str, Any], first: Mapping[str, Any]) -> None:
    """免费的第一张已经翻完：cards 是 getCard 的应答（items 是四张牌的奖励），first 是翻第一张的应答。噩梦按设置决定要不要再用钥匙。"""
    if lv.kind == NIGHTMARE and ctx.options.get("key_gem_box"):
        _turn_with_keys(ctx, req, lv, cards, first)
