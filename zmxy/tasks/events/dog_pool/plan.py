"""送卡的先后：下一张谁送给谁、送哪种。只看各号的状态，不发请求；测试用假的 Member。"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from .... import state
from .member import Member


def covered(members: list[Member], take: tuple[Member, Member, str] | None = None) -> set[int]:
    """哪些号第二天有接力卡可接：它激活过的某一种是接力卡（至少 2 个号激活过、有号手里有多的）。返回号在 members 里的序号。
    take：假设先把这张送给没激活它的号（收的号激活掉，多余的少一张）。"""
    gone = take[2] if take else None
    act = [m.act | ({gone} if take and m is take[1] else set()) for m in members]
    relay = set()
    for kind in members[0].ids if members else ():
        spare = sum(m.cards.get(kind, 0) for m, a in zip(members, act) if kind in m.act) - (kind == gone)
        if spare > 0 and sum(kind in a for a in act) >= 2:
            relay.add(kind)
    return {i for i, a in enumerate(act) if a & relay}


def card_values() -> dict[str, float]:
    """每种卡的价值 = 1 / 抽中概率（Double11Common 的 probability 与 subType 一一对应）。对不上 = {}（不按价值限制）。
    价值 = 1/概率，所以某个号每抽一次、抽到某一种的期望价值都是 1。"""
    row = state.row("Double11Common", 1) or {}
    keys, weights = str(row.get("subType") or "").split(";"), [state.num(w) for w in str(row.get("probability") or "").split(";")]
    if len(keys) != len(weights) or any(not w or w <= 0 for w in weights):
        return {}
    total = sum(weights)
    return {k: total / w for k, w in zip(keys, weights)}


def future_draws(m: Any, days: int) -> int:
    """这个号到抽卡期结束还能抽几次（今天剩的 + 以后每天的免费次数；首次赠送多给的不算，保守）。"""
    return max(0, int(getattr(m, "left", 0) or 0)) + max(0, days) * int(getattr(m, "base", 1) or 1)


def activation_cost(kind: str, values: Mapping[str, float], draws: int) -> float:
    """把这种卡送给没激活它的号激活，集卡号最终少拿到的期望价值：只有收卡号到结束都抽不到这种时才真少一张。"""
    v = float(values.get(kind, 0.0))
    return v * (1.0 - 1.0 / v) ** draws if v > 1 else v


def worth_activation(g: Member, r: Member, kind: str, values: Mapping[str, float] | None, days: int) -> tuple[bool, float]:
    """g 把 kind 送给没激活它的非集卡号 r 激活值不值：(值不值, 成本)。好处 = g 多抽一次能送到集卡号的期望 = g 激活过的种类数。"""
    if not values:
        return True, 0.0
    cost = activation_cost(kind, values, future_draws(r, days))
    return cost < len(g.act), cost


Gift = tuple["Member", "Member", str]  # 下一张该送的卡：(送的号, 收的号, 种类)


def _givers(members: list[Member], kind: str, to: Member) -> list[Member]:
    """有这种多余的卡、能送给 to 的号；没送过的先送（顺带拿到它的那次抽卡）。两个号必须是不同的登录账号。"""
    found = [g for g in members if g.user != to.user and g.spare(kind)]
    return sorted(found, key=lambda g: (g.gifted, -g.cards.get(kind, 0)))


def _revive(members: list[Member]) -> Gift | None:
    """救活：今天还没送过、又没有卡可送的号，送它一张它已激活的，它就有可送的了。"""
    idle = [m for m in members if not m.gifted and not m.spares()]
    for r in idle:
        # 用能接着往下传的种类：还没送过卡的号里激活过它的越多越好（常见卡），稀有卡留给缺它的号激活
        for kind in sorted(r.act, key=lambda k: (-sum(k in m.act for m in idle), -sum(k in m.act for m in members),
                                                 -sum(g.cards.get(k, 0) for g in members))):
            if found := _givers(members, kind, r):  # 送的号没送过：这就是它今天的首次赠送；送过了：多余的卡本来也闲着
                return found[0], r, kind
    return None


def _first_gift(members: list[Member], blocked: Callable[[Member, Member, str], bool],
                values: Mapping[str, float] | None, days: int) -> Gift | None:
    """各号自己能送的（今天的首次赠送）：选花掉价值最少的送法。"""
    hub_wants = {k for c in members if c.collect for k in c.missing()}
    for g in members:
        if g.gifted or not g.spares():
            continue
        options = []
        for r in members:
            if r.user == g.user:
                continue
            for kind in g.spares():
                if kind in r.act:
                    cost = 0.0  # 接力：卡还在，换个号拿着
                elif kind in hub_wants:
                    continue  # 集卡号缺的：先接力让各号拿到加抽，最后再送集卡号激活（_to_hub），不给别的号激活
                elif blocked(g, r, kind):
                    continue
                elif r.collect:
                    cost = 0.0
                else:
                    ok, cost = worth_activation(g, r, kind, values, days)
                    if not ok:  # 集卡号最终少拿的比多抽一次换回来的还多：不送，留着
                        continue
                idle = not r.gifted and not r.spares()
                options.append((cost, not idle, kind in r.act, -g.cards[kind], kind, r))
        if options:
            best = min(options, key=lambda o: o[:4])
            return g, best[5], best[4]
    return None


def _to_hub(members: list[Member], blocked: Callable[[Member, Member, str], bool]) -> Gift | None:
    """集卡号缺的那几种：送它激活。"""
    for c in members:
        for kind in c.missing() if c.collect else ():
            if found := [g for g in _givers(members, kind, c) if not blocked(g, c, kind)]:
                return found[0], c, kind
    return None


def _gather(members: list[Member]) -> Gift | None:
    """汇总：各号多余的卡送到集卡号（只送它激活过的种类：卡还在，它以后也能送）。"""
    hub = next((m for m in members if getattr(m, "hub", False)), None)
    for g in members if hub is not None else ():
        for kind in g.spares() if g.user != hub.user else ():
            if kind in hub.act:
                return g, hub, kind
    return None


def next_gift(members: list[Member], keep: bool = False,
              values: Mapping[str, float] | None = None, days: int = 0) -> Gift | None:
    """下一张该送的卡；没有可做的 = None。
    顺序：救活 → 首次赠送 → 集卡号缺的 → 汇总。集卡号缺的那种卡先在已激活的号之间接力，各号拿到加抽，
    当天最后再送集卡号激活（首次赠送那一步不把它给别的号激活）；汇总放最后，前面几步都做完了才收。
    values：各种卡的价值（card_values）；首次赠送按“集卡号最终少拿多少”挑，送去激活值不值见 worth_activation。None = 不限制。
    keep：留接力卡过夜：送去激活会让某个号第二天没有接力卡可接的，不送（见 covered）。days：今天以后抽卡期还剩几天。"""
    def blocked(g: Member, r: Member, kind: str) -> bool:
        return keep and kind not in r.act and not covered(members) <= covered(members, (g, r, kind))

    return _revive(members) or _first_gift(members, blocked, values, days) or _to_hub(members, blocked) or _gather(members)


def takers_for(kind: str, giver_user: str | None, members: list[Member]) -> list[Member]:
    """上一轮的码原定的收卡号这一轮没登录：改给集卡号（缺这种就激活，激活过就收着），再其次激活过这种的号（卡不消耗）。
    都没有 = 等下一轮。"""
    hub = [m for m in members if m.collect and m.user != giver_user]
    return hub + [m for m in members if not m.collect and m.user != giver_user and kind in m.act]
