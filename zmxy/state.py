"""从角色信息（进角响应的 info / 各种响应）里读取状态的小工具。

读不到一律返回 None，由任务决定是否阻止——不要把 None 当成 0。
"""

from __future__ import annotations

from datetime import datetime, timedelta
import math
import re
from typing import Any, Mapping

from . import data, servertime

_INT_TEXT = re.compile(r"[+-]?[0-9]+")


def cn_time(timestamp: int | float) -> datetime:
    """服务器时间戳 → 不带时区的北京时间（表里的时间都是这样比的）。"""
    return datetime.fromtimestamp(timestamp, servertime.CN).replace(tzinfo=None)


def week_index(now: int | None) -> int:
    """星期序号，周日 = 0（客户端 / 配置表的星期都按这个）；没给服务器时间就用换算出的服务器时钟。"""
    here = datetime.fromtimestamp(now, servertime.CN) if now is not None else servertime.clock()
    return (here.weekday() + 1) % 7


def num(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, str) and not _INT_TEXT.fullmatch(v.strip()):  # int() 还认 "٧"、"1_0"：服务器只会给 ASCII 数字
        return None
    try:
        result = int(v)
    except (TypeError, ValueError, OverflowError):
        return None
    if not isinstance(v, str) and v != result:
        return None
    return result


def real(v: Any) -> float | None:
    """取小数：数字或数字字符串 → float；布尔、空、"None"、不是数字 → None（不像 num 那样要求整数）。"""
    if isinstance(v, bool) or v in (None, "", "None"):
        return None
    try:
        value = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None  # "nan" / "inf" 也是读不懂（洗练拿 nan 比较永远不成立）


def seconds(v: Any) -> int | None:
    """服务器时间戳统一成秒（毫秒值会被换算）。"""
    n = num(v)
    return n // 1000 if n is not None and n > 10_000_000_000 else n


def find(value: Any, *keys: str, depth: int = 4) -> Any:
    """按键名在嵌套的 dict/list 里找第一个非空值（个别响应会多包几层）。"""
    if depth < 0:
        return None
    if isinstance(value, Mapping):
        for k in keys:
            if value.get(k) not in (None, ""):
                return value[k]
        children = value.values()
    elif isinstance(value, list):
        children = value
    else:
        return None
    for child in children:
        if (found := find(child, *keys, depth=depth - 1)) is not None:
            return found
    return None


def section(info: Any, key: str) -> Mapping[str, Any] | None:
    """找名为 key 的子对象（dict）。"""
    found = find(info, key, depth=6)
    return found if isinstance(found, Mapping) else None


def _top_section(info: Any, key: str) -> Mapping[str, Any] | None:
    """顶层有这个键就只认它（是 null / 空串 = 读不懂），不去别处找同名的嵌套对象；顶层没有才往里找。"""
    if isinstance(info, Mapping) and key in info:
        value = info[key]
        return value if isinstance(value, Mapping) else None
    return section(info, key)


def daily(info: Any) -> Mapping[str, Any] | None:
    """everyDaySetting：今日已用次数等。整个对象缺失 → None。"""
    return _top_section(info, "everyDaySetting")


def weekly(info: Any) -> Mapping[str, Any] | None:
    return _top_section(info, "everyWeekSetting")


def used(info: Any, key: str) -> int | None:
    """everyDaySetting[key] 已用次数。对象存在但没有该键＝0（客户端同样默认 0）；值损坏或对象缺失 → None。"""
    d = daily(info)
    if d is None:
        return None
    n = num(d.get(key, 0))
    return n if n is not None and n >= 0 else None


def vip_level(info: Any) -> int | None:
    vip = section(info, "vip")
    return num(vip.get("level")) if vip else None


def by_vip(schedule: Any, level: int | None) -> int | None:
    """表里 "a;b;c" 形式按 VIP 等级取值（"-1" 表示全 0）；无法确认 → None。"""
    if level is None:
        return None
    if isinstance(schedule, (int, float)) and not isinstance(schedule, bool):
        n = num(schedule)
        return None if n is None else max(0, n)  # 数字 -1 和字符串 "-1" 一样当 0
    parts = [p.strip() for p in str(schedule).split(";")]
    if parts == ["-1"]:
        return 0
    vals = [num(x) for x in parts]
    if not vals or any(v is None for v in vals) or not 0 <= level < len(vals):
        return None
    return max(0, vals[level])


def spirit(info: Any) -> float | None:
    for scope in (info, *(info.get(k) for k in ("player", "user", "self") if isinstance(info, Mapping))):
        if isinstance(scope, Mapping) and "spirit" in scope:
            if isinstance(scope["spirit"], bool):
                return None
            try:
                value = float(scope["spirit"])
            except (TypeError, ValueError, OverflowError):
                return None
            return value if math.isfinite(value) and value >= 0 else None
    return None


def bag_count(info: Any, item_id: int) -> int | None:
    """背包里某物品的总数；背包缺失 → None。"""
    bag = info.get("bag") if isinstance(info, Mapping) else None
    items = bag.get("item") if isinstance(bag, Mapping) else None
    if isinstance(items, Mapping):
        items = list(items.values())
    if not isinstance(items, list):
        return None
    total = 0
    for it in items:
        ident = next((it[k] for k in ("id", "itemId") if it.get(k) is not None), None) if isinstance(it, Mapping) else None
        if ident is not None and num(ident) == item_id:  # id 是 null 时看 itemId，别漏数
            n = num(it.get("count"))
            if n is None or n < 0:
                return None
            total += n
    return total


def row(table: str, key: Any) -> Mapping[str, Any] | None:
    r = data.row(table, key)
    return r if isinstance(r, Mapping) else None


def table(name: str) -> Mapping[str, Any]:
    t = data.table(name)
    return t if isinstance(t, Mapping) else {}


def table_rows(name: str) -> list[Mapping[str, Any]]:
    return [r for r in table(name).values() if isinstance(r, Mapping)]


def activity_end(r: Mapping[str, Any], end_time: Any) -> datetime | None:
    """表里的下架时间；传了 end_time（角色自己的结束时间）就用它。"""
    if end_time is None:
        return activity_time(r.get("showUnderTime") or r.get("underTime"))
    timestamp = seconds(end_time)
    return cn_time(timestamp) if timestamp is not None and timestamp > 0 else None


def activity_open(activity_id: Any, now: int | None, *, end_time: Any = None) -> bool:
    """Activity 表的上架时间至下架时间是否包含服务器时间 now（秒）。

    少数活动会按角色覆盖结束时间（例如 15 天签到的 summerLogin.endTime）；传入
    ``end_time`` 时仍使用表里的上架时间，只替换结束时间。无法确认 → False。
    """
    r = row("Activity", activity_id)
    if not r or now is None:
        return False
    start = activity_time(r.get("showShelfTime") or r.get("shelfTime"))
    end = activity_end(r, end_time)
    here = cn_time(now)
    return bool(start and end and start <= here <= end)


def config_open(config: Mapping[str, Any], now: int | None) -> bool:
    """活动自己的配置行（里面有 activityId）→ 现在开着没有。表里没有这个活动、读不到表 → False：活动页按未开放处理。"""
    aid = num(config.get("activityId"))
    try:
        return aid is not None and activity_open(aid, now)
    except data.DataError:
        return False


def activity_ended(activity_id: Any, now: int | None, *, end_time: Any = None) -> bool | None:
    """活动结束时间已过返回 True，尚未结束返回 False；读不到时间返回 None。"""
    r = row("Activity", activity_id)
    if not r or now is None:
        return None
    end = activity_end(r, end_time)
    return None if end is None else cn_time(now) > end


# 养成周：四周一轮——装备宝石 → 幻兽法宝 → 灵宠宝石 → 翅膀光环，随每周的游戏更新切换（一般周二早上，有时周三，
# 节假日会顺延：cg1_20260928 的表里灵宠宝石周到 10/8 周四才结束）。
# 数据表里这四个活动（Activity，名字 = 下面的名字 + “养成”，每期换 id）的下架时间：**正在进行的那个最晚**，
# 已经过去的三个都更早（20260928 表：翅膀 9/14、装备 9/21、幻兽 9/28、灵宠 10/8）。所以表本身就说明了
# “这份表对应的版本是第几周”，不需要写死日期锚点。线上版本比本地表新时再由 online.growth_week 往后推。
GROWTH_WEEKS = ("装备宝石", "幻兽法宝", "灵宠宝石", "翅膀光环")


def activity_time(text: Any) -> datetime | None:
    for fmt in ("%Y/%m/%d-%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(str(text), fmt)
        except ValueError:
            pass
    return None


_local_ends: tuple[list[Any], dict[int, datetime] | None] = ([], None)  # (本地 Activity 表的行, 算出来的结果)


def growth_ends(rows: Any = None) -> dict[int, datetime] | None:
    """四个养成活动各自在表里的下架时间 {第几周: 时间}；凑不齐四个、或最晚的不唯一（说不清是哪一周）→ None。
    rows 不给 = 本地表：每次刷新界面、每个留次数的任务都要问，行没变就只算一次；换了表就重算。"""
    global _local_ends
    if rows is not None:
        return _ends_in(rows)
    here = table_rows("Activity")
    known, ends = _local_ends
    if known != here:  # 同一张表的行是同一批对象，比起来很快
        ends = _ends_in(here)
        _local_ends = (here, ends)
    return None if ends is None else dict(ends)


def _ends_in(rows: Any) -> dict[int, datetime] | None:
    ends: dict[int, datetime] = {}
    for r in rows:
        if not isinstance(r, Mapping):
            continue
        name = str(r.get("name") or "")
        if name.endswith("养成") and name[:-2] in GROWTH_WEEKS:
            end = activity_time(r.get("underTime"))
            week = GROWTH_WEEKS.index(name[:-2]) + 1
            if end and (week not in ends or end > ends[week]):
                ends[week] = end
    if len(ends) != len(GROWTH_WEEKS):
        return None
    latest = sorted(ends.values())
    return None if latest[-1] == latest[-2] else ends


def growth_table_week(rows: Any = None) -> tuple[int, datetime] | None:
    """一份 Activity 表对应的养成周：（第几周 1–4，这一周在表里的结束时间，北京时间）。认不出来 → None。
    rows 不给就用本地数据表；给的是线上版本解出来的 Activity 行。"""
    ends = growth_ends(rows)
    if ends is None:
        return None
    week = max(ends, key=ends.get)
    return week, ends[week]


def growth_now(now: int | float | None, rows: Any = None, live: int | None = None) -> int | None:
    """现在是第几个养成周（1–4）；说不清 → None。线上的（live，online.growth_week）知道就以它为准；
    不知道就看表：还没过表里这一周的结束时间才算。"""
    if live is not None:
        return live
    found = growth_table_week(rows)
    if found is None or now is None:
        return None
    return found[0] if cn_time(now) <= found[1] else None


def growth_second_week(now: int | float | None, rows: Any = None, live: int | None = None) -> int | None:
    """现在是不是某个养成周的“第二周”：是 → 第几周 1–4；不是或说不清 → None。
    养成周一般跨两个自然周（周二更新 → 下周二）；每周一重置的次数（时光之舟的兑换次数）在这一周的
    **周一到活动结束**这几天是新的，要趁养成周还开着用掉。这一周的开始 = 表里上一周结束的第二天，
    “第二周” = 开始之后的第一个周一起。过了表里的结束时间：线上确认还是这一周（更新顺延）才算。
    live = 线上现在的养成周（online.growth_week，不知道就不给）：已经不是表里这一周 = 游戏更新过了，不算。"""
    ends = growth_ends(rows)
    if ends is None or now is None:
        return None
    week = max(ends, key=ends.get)
    if live is not None and live != week:
        return None
    here = cn_time(now)
    if here > ends[week] and live is None:
        return None
    start = (sorted(ends.values())[-2] + timedelta(seconds=1)).date()
    return week if here.date() >= start + timedelta(days=7 - start.weekday()) else None


RESERVE_CAP = 5  # 留次数：这类次数每天攒 1 次、最多攒 5 次，要在养成周第一天攒满，所以开始前 4 天起每天多留 1 次（每天涨得更多的任务按 TaskSpec.reserve_gain 翻倍：上古蛮荒每天 2 次、最多 10 次）


def growth_reserve(now: int | float | None, rows: Any = None, live: int | None = None) -> tuple[int, int] | None:
    """现在是不是某个养成周开始前的留次数期：是 →（即将开始的那一周 1–4，今天要留下几次）；不是或说不清 → None。
    下一周的开始 = 表里当前这一周结束的第二天；离开始还有 d 天（1–4）就留 RESERVE_CAP - d 次（前 4 天留 1 次……前 1 天留 4 次，
    这样开始那天正好攒满）。**到了开始那天也还要留**：游戏一般不是 0 点更新，更新前次数虽然已经加上了，养成周还没开始，
    所以过了表里的结束时间仍然留 RESERVE_CAP 次（= 全部留着），直到游戏更新。
    live = 线上现在的养成周（online.growth_week，不知道就不给）：已经不是表里这一周 = 游戏更新过了，不用留。
    本地表落后线上（主程序开着没重开，内存里还是旧表）时改用线上那一版自己的表算结束时间：2026-11-27 主程序 11-23 打开，
    内存里是第 2 周（11-23 结束）的表，线上已是第 3 周，原来直接判成“更新过了不用留”，世界Boss没给翅膀光环周留次数。"""
    found = growth_table_week(rows)
    if rows is None and live is not None and found is not None and live != found[0]:
        from . import online  # online 导入了 state，只能用到时再导入
        theirs = online.current_table_week()
        found = theirs if theirs is not None and theirs[0] == live else found
    if found is None or now is None:
        return None
    week, end = found
    if live is not None and live != week:
        return None
    days = ((end + timedelta(seconds=1)).date() - cn_time(now).date()).days
    if days >= RESERVE_CAP:
        return None
    return week % len(GROWTH_WEEKS) + 1, RESERVE_CAP - max(days, 0)


def growth_keep(now: int | float | None, live: int | None, week: int, gain: int = 1) -> int | None:
    """定时“按养成周”：这个任务今天要留下几次（0 = 有几次打几次）；None = 它那一周开始那天游戏还没更新，一次都不打。
    week：次数留给哪一周（GROWTH_WEEKS 的序号）；gain：每天恢复几次。别的养成周的留次数期、周内和平时都全打。"""
    found = growth_reserve(now, live=live)
    if found is None or found[0] != week:
        return 0
    return None if found[1] >= RESERVE_CAP else found[1] * gain


def _clock(text: str) -> tuple[int, ...]:
    """"12:30:00" → (时的秒数, 分的秒数, 秒)。不是“时:分:秒”三段（如缺秒的 "12:30"）抛 ValueError：
    少一段时各段会错位，宁可读不懂也不能算错开放时间。"""
    parts = text.strip().split(":")
    if len(parts) != 3:
        raise ValueError(text)
    h, m, s = (int(x) for x in parts)
    if not (0 <= h <= 24 and 0 <= m < 60 and 0 <= s < 60):
        raise ValueError(text)
    return h * 3600, m * 60, s


def in_windows(text: Any, now: int | None) -> bool | None:
    """“12:00:00-14:00:00;20:00:00-22:00:00” 这种每日开放时段（北京时间）是否包含服务器时间 now。读不懂或没有时间 → None。"""
    if now is None:
        return None
    here = datetime.fromtimestamp(now, servertime.CN)
    minute = here.hour * 3600 + here.minute * 60 + here.second
    spans = []
    for part in str(text or "").split(";"):
        try:
            a, b = part.split("-")
            spans.append(_clock(a) + _clock(b))
        except ValueError:
            return None
    return any(sum(s[:3]) <= minute <= sum(s[3:]) for s in spans)


# ---------------------------------------------------------------- 联盟（进角响应 / getLeagueInfo）

def _count(value: Any) -> int | None:
    count = num(value)
    return count if count is not None and count >= 0 else None


def _devote_count(league_devote: Any, devote_id: int) -> int | None:
    if isinstance(league_devote, Mapping):
        for key in (devote_id, str(devote_id)):
            if key in league_devote:
                value = league_devote[key]
                if isinstance(value, Mapping):
                    value = value.get("count", value.get("num", value.get("value")))
                return _count(value)
        # UnionDevoteView.as 用 hasOwnProperty(vo.id) 判断，没有就不从每日上限里扣：服务器给了这张表、
        # 但里面没有这个贡献 id = 今天用了 0 次；整个 leagueDevote 字段缺失仍然是“不知道”（下面返回 None）。
        return 0
    if isinstance(league_devote, list):
        for value in league_devote:
            if isinstance(value, Mapping) and str(value.get("id", value.get("devoteId"))) == str(devote_id):
                return _count(value.get("count", value.get("num", value.get("value"))))  # 记录在、次数缺：读不懂（和字典形式一致）
    return None


def league(response: Any) -> Mapping[str, Any] | None:
    """在进角响应 / getLeagueInfo 的各种形状里找联盟对象（带 leagueDevote 的优先，其次带 leagueId 的）。"""

    if not isinstance(response, Mapping):
        return None
    fallback: Mapping[str, Any] | None = None
    visited: set[int] = set()

    def visit(value: Any, depth: int) -> Mapping[str, Any] | None:
        nonlocal fallback
        if not isinstance(value, Mapping) or depth < 0 or id(value) in visited:
            return None
        visited.add(id(value))
        has_devote = "leagueDevote" in value or "league_devote" in value
        has_id = "leagueId" in value or "league_id" in value
        if has_devote:
            return value
        if has_id and fallback is None:
            fallback = value
        preferred = ("league", "self", "data", "result", "payload", "info")
        children = [value[key] for key in preferred if key in value]
        children.extend(child for key, child in value.items() if key not in preferred)
        for child in children:
            found = visit(child, depth - 1)
            if found is not None:
                return found
        return None

    return visit(response, 5) or fallback


def league_id(league: Mapping[str, Any]) -> Any:
    return league.get("leagueId", league.get("league_id"))


def league_daily_count(league: Mapping[str, Any], devote_id: int) -> int | None:
    return _devote_count(
        league.get("leagueDevote", league.get("league_devote")), devote_id
    )
