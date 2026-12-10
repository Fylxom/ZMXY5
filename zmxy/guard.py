"""消费保护：点券 / 元宝 / 宝券 / 付费次数的集中拒绝闸门。

``check(route, body, reviewed)`` 返回拒绝原因（str）或 None（放行）。
``Session.request`` 在**任何**发包前调用它，且与任务的 reads/writes 声明相互独立：
任务声明写错了，这里仍然兜底。原则是**宁可误拦，不可漏放**。

放行规则
--------
1. 路由名含 ticket/yuanbao/baoquan/点券/元宝/宝券 -> 一律拒绝；
2. 请求体任意深度出现点券/元宝/宝券的货币字段或标记 -> 拒绝；
3. 路由名含 buy/lottery/wish/draw/refresh 等"购买类"词 -> 必须由任务显式
   ``spends=`` 登记为"已审核，仅消耗灵魂/物品等非点券元宝宝券资源"，否则拒绝。
   （"不是点券"不等于"免费"，每个登记的路由仍需在任务内自行校验次数与花费。）
4. 用 ``free_then_paid`` 登记过的路由：免费次数用完后**同一个请求**会直接扣点券（服务器不另给付费路由，
   上面几条认不出来）。``free_left`` 按登录信息核对还有免费次数、减去本连接已经发过的，读不出或已用完就拒绝。
   由 ``Session._check`` 调用，和任务自己的次数判断互相独立（任务算错、循环多发一次也拦得住）。
   路由由所属任务模块登记（路由字面量只能有一个出处），现有：灵宠试炼重置（400 点券）、三打白骨精再挑战（200 点券）。

另一道同层的闸门是放生保护 ``release_guard.py``（宠物放生的七项条件），同样由 ``Session._check`` 调用。

货币字段的判定：键名含货币词，且值不是明确的"零/假/空"
（0、0.0、"0"、False、"no"、None、空容器）。非零数值、非空字符串、
非空对象一律视为付费意图。三种货币使用同一套字段判定，只是词表不同。
"""

from __future__ import annotations

from typing import Any, Callable, Iterable, Mapping

_STRIP = str.maketrans("", "", "_- ")

TICKET_WORDS = ("ticket", "点券", "点卷")
YUANBAO_WORDS = ("yuanbao", "元宝")
# 客户端 ItemType.MONEY_BAOQUAN = "baoquan"。
BAOQUAN_WORDS = ("baoquan", "宝券")
TICKET_VALUES = frozenset(TICKET_WORDS)
YUANBAO_VALUES = frozenset(YUANBAO_WORDS)
BAOQUAN_VALUES = frozenset(BAOQUAN_WORDS)
# 这些键的值若是货币名，说明本次请求要用该货币支付
CURRENCY_KEYS = frozenset({
    "currency", "currencytype", "consumetype", "consumesubtype", "paymenttype",
    "paymentcurrency", "paytype", "costtype", "costcurrency", "moneytype",
    "cointype", "subtype", "spendtype",
})
# 宝石花费字段：游戏里 gem 即点券
GEM_COST_KEYS = frozenset({"costgem", "gemcost"})
# 词表取自 basic/ 实际出现的购买/抽取/充值相关命名
PURCHASE_WORDS = ("buy", "purchase", "lottery", "wish", "draw", "refresh", "charge")
_OFF_TEXT = frozenset({"", "0", "false", "no", "off", "none", "null"})


def _norm(value: Any) -> str:
    return str(value).translate(_STRIP).lower()


def _amount(value: Any) -> float | None:
    """数值化；布尔与无法解析的返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return float(value)
        except OverflowError:
            return None
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _is_off(value: Any) -> bool:
    """值是否明确表示"没有花费"。无法确定时返回 False（即视为有花费）。"""
    if value is None:
        return True
    if isinstance(value, bool):
        return not value
    n = _amount(value)
    if n is not None:
        return n == 0
    if isinstance(value, (Mapping, list, tuple, set, frozenset)):
        return not value
    return _norm(value) in _OFF_TEXT


def _uses(value: Any, words: tuple[str, ...], markers: frozenset[str], *,
          gem_is_cost: bool = False, under_currency_key: bool = False) -> bool:
    if isinstance(value, Mapping):
        for raw_key, child in value.items():
            key = _norm(raw_key)
            if gem_is_cost and key in GEM_COST_KEYS and not _is_off(child):
                return True
            if any(w in key for w in words) and not _is_off(child):
                return True
            if _uses(child, words, markers, gem_is_cost=gem_is_cost,
                     under_currency_key=under_currency_key or key in CURRENCY_KEYS):
                return True
        return False
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_uses(c, words, markers, gem_is_cost=gem_is_cost,
                         under_currency_key=under_currency_key) for c in value)
    if isinstance(value, str):
        return under_currency_key and _norm(value) in markers
    return False


def uses_ticket(value: Any) -> bool:
    # 和元宝、宝券一样：点券标记出现在任何字段的取值里都拦（不只货币类键名下）
    return _uses(value, TICKET_WORDS, TICKET_VALUES, gem_is_cost=True) or _has_value(value, TICKET_VALUES)


def uses_yuanbao(value: Any) -> bool:
    # 元宝标记不挑字段：任何位置出现 "yuanbao"/"元宝" 字样的取值都拦
    return _uses(value, YUANBAO_WORDS, frozenset()) or _has_value(value, YUANBAO_VALUES)


def uses_baoquan(value: Any) -> bool:
    # 与元宝一致，货币标记在任意字段/容器出现都拦截。
    return _uses(value, BAOQUAN_WORDS, frozenset()) or _has_value(value, BAOQUAN_VALUES)


def _has_value(value: Any, markers: frozenset[str]) -> bool:
    if isinstance(value, Mapping):
        return any(_has_value(c, markers) for c in value.values())
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_has_value(c, markers) for c in value)
    return isinstance(value, str) and _norm(value) in markers


# 免费次数用完后同一路由直接扣点券的（规则 4）：路由 → 读法 (登录信息, 请求体) -> 今天还剩几次免费（读不出 = None）
FREE_THEN_PAID: dict[str, Callable[[Mapping[str, Any], Any], "int | None"]] = {}


def free_then_paid(route: str, reader: Callable[[Mapping[str, Any], Any], "int | None"]) -> None:
    """任务模块登记规则 4 的路由和它的免费次数读法。"""
    FREE_THEN_PAID[route] = reader


def free_left(route: str, info: Mapping[str, Any], body: Any, sent: int) -> str | None:
    """规则 4：sent = 本连接上一次读登录信息以后已经发过几次这个路由（发出去结果未知的也算用掉）。返回拒绝原因或 None。"""
    reader = FREE_THEN_PAID.get(route)
    if reader is None:
        return None
    try:
        left = reader(info, body)
    except Exception:  # 读法自己出错也按读不出处理
        left = None
    if not isinstance(left, int) or isinstance(left, bool):
        return f"点券拦截：确认不了今天还有没有免费次数（用完后同一请求会扣点券）：{route}"
    if left - sent <= 0:
        return f"点券拦截：今天的免费次数已用完，再发会扣点券：{route}"
    return None


def check(route: str, body: Any, reviewed: Iterable[str] = ()) -> str | None:
    name = _norm(route)
    if any(w in name for w in TICKET_WORDS):
        return f"点券拦截：付费路由已禁止：{route}"
    if any(w in name for w in YUANBAO_WORDS):
        return f"元宝拦截：付费路由已禁止：{route}"
    if any(w in name for w in BAOQUAN_WORDS):
        return f"宝券拦截：付费路由已禁止：{route}"
    if uses_ticket(body):
        return f"点券拦截：请求参数声明使用点券：{route}"
    if uses_yuanbao(body):
        return f"元宝拦截：请求参数声明使用元宝：{route}"
    if uses_baoquan(body):
        return f"宝券拦截：请求参数声明使用宝券：{route}"
    if any(w in name for w in PURCHASE_WORDS) and route not in frozenset(reviewed):
        return f"付费拦截：未审核的购买/抽取路由已禁止：{route}"
    return None
