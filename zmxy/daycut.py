"""过 0 点保护：一次执行只用开始那天的次数。

游戏的每日次数在服务器 0 点（北京时间）重置。23:59 开始的执行如果一路做过 0 点，后面的挑战就用掉了第二天的次数。
所以执行开始时记下服务器日期（``Session.day``，同一登录账号的多个存档沿用第一个存档登录时的日期），过了 0 点：
* 还没开始的任务不再开始（``TaskSpec.overnight`` 的除外：刷益灵花这类不吃每日次数的长任务）；
* 正在做的任务在“开始新的一次”（建副本、挑战一次、开一次宝箱…）之前问一句 ``reason``，不再开新的。

进副本就扣次数的（精英等）0 点前进去不会扣第二天的（用户实测）；领宝箱才扣次数的（噩梦、万象古树、上古蛮荒）
没测过，0 点前 ``CHEST_MARGIN`` 秒内就不再开新的一场，免得进去在 0 点前、领宝箱在 0 点后。
其中噩梦可能更早就扣：2026-12-23 账号1 存档1 七星殿噩梦开了房、看了宝箱里有什么、一件没领，之后剩余次数也少了 1（只见到这一次）。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from .servertime import CN

CHEST_MARGIN = 5  # 领宝箱才扣次数的副本：服务器 0 点前多少秒内不再开新的一场（用户定：几秒就够）


def day_of(server: int | float | None) -> date | None:
    """服务器时间（秒）对应的北京日期。"""
    ok = isinstance(server, (int, float)) and not isinstance(server, bool)
    return datetime.fromtimestamp(server, CN).date() if ok else None


def reason(session: Any, margin: int = 0) -> str | None:
    """过了这次执行开始那天的 0 点（或离 0 点不到 margin 秒）就返回不再开始新一次的说明；否则 None。
    session 没记开始日期（测试的假会话、只读登录）或读不到服务器时间时不拦。"""
    day, now = getattr(session, "day", None), getattr(session, "now", None)
    if not isinstance(day, date) or day_of(now) is None:
        return None
    at = datetime.fromtimestamp(now, CN)
    if at.date() != day:
        return (f"已过 0 点（这次执行 {day:%m/%d} 开始），{day:%m/%d} 的次数到此为止，"
                f"不用 {at:%m/%d} 的次数；新一天的请重新执行")
    midnight = datetime.combine(day + timedelta(days=1), datetime.min.time(), CN)
    if margin and (midnight - at).total_seconds() <= margin:
        return (f"快到 0 点（服务器 {at:%H:%M:%S}），这类副本领宝箱时才扣次数，不再开新的一场，"
                f"免得扣到 {midnight:%m/%d} 的次数")
    return None
