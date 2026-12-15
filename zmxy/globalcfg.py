"""定时（账号栏最上面的“定时”）：所有定时项对全部账号 / 存档统一设置。只管“什么时候做、哪些存档做”，
做什么、怎么做（勾选、选关、档位、次数）照各存档在日常 / 活动 / 周常页上的设置。
页面是一张表：上面每个定时项一行时间设置，下面一行一个存档、一列一个定时项打勾（rows）；只列出参加了定时的存档和手动加的行。

配置存在 ``store.data["global"][定时项]``：
  {"on", 时间设置, "done", "skip", "retry" / "check", "accounts": {登录名: {"slots": [1-8]}（按存档）或 {"on": bool}（账号级）}}
定时项分两类：
* 按时刻（CLOCK_ITEMS）：日常和活动、联盟贡献、上古蛮荒、周常。时间设置 = "at"（"HH:MM"）；上古蛮荒、周常另有 "growth"，周常另有 "weekdays"（周一 = 0）。
  当天过了时刻、今天还没到过点就到点（关机错过当天开机补做）；"done" = 日期。刚打开 / 改时间时已经过了的不补做（settle）。
  登录时网络失败：当天过 CLOCK_RETRY 分钟再试，按 “登录名#存档” 各记各的（"retry"），只重做失败的那个存档（存档空着 = 这个账号的账号级部分）。
  2026-11-16 00:15 联盟贡献 12 个号同时连不上 4399，原来按时刻的不重试，当天就没做。
* 按开放时段（timeplan.TIMER_IDS）：斗神大会、灵宠乱斗、通天河三项、世界Boss、斗宠擂台竞猜、两个报名。时间设置 = "session"、"delay"
  （世界Boss另有 "weekdays"），到点规则见 timeplan；"done" = {"day", "windows"}；登录时网络失败按 “登录名#存档” 各自约重试（"retry"）。
* 联盟Boss（unionplan.ID）：各存档按自己联盟的开打时间（执行任务进角时记下的），开打前 "lead" 分钟进场，见 unionplan。
账号级任务（联盟贡献、通天河、世界Boss）每个账号做一次，存档就是页面上它自己“选存档”选的：表里勾在哪个存档那一行，
界面就把页面上的选存档改成那个存档（只有一处设置），所以这里只存 {"on"}。
上古蛮荒单独定时（小号常常只做联盟贡献和它）：关卡用周常页选的，次数进角后现算（ancient 的 plan）；“周常”定时跳过它接管的存档（covers）。

周常开着“按养成周”：除了选的星期，养成周开始那天、最后一天也做。周常 / 上古蛮荒（只管装备宝石周）开着“按养成周”时，
新的养成周开始那天游戏还没更新（waiting_update）就先不做，CHECK_FROM（早上 8 点）以前不看，之后每 RETRY_MINUTES 分钟只读线上版本号再看，记在 "check"。
时间都是服务器时间（servertime.clock）。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Iterable

from . import servertime, state, timeplan, unionplan
from .store import Store, login_key, parse_clock, split_login

DAILY, ALLIANCE, ANCIENT, WEEKLY = "daily_run", "alliance", "ancient_wilderness", "weekly_run"
ANCIENT_WEEK = 1  # 上古蛮荒的次数留给装备宝石养成周（state.GROWTH_WEEKS 的序号）
WORLD_WEEK = 4  # 世界Boss的次数留给翅膀光环养成周（同 boss_raid.RESERVE_WEEK）
CLOCK_ITEMS = (DAILY, ALLIANCE, ANCIENT, WEEKLY)
GROWTH_ITEMS = (ANCIENT, WEEKLY, timeplan.WORLD)  # 有“按养成周”开关的（世界Boss按开放时段到点，不等更新：开始那天没更新这一场就不打）
UNION = unionplan.ID
ITEMS = (DAILY, ALLIANCE, ANCIENT, WEEKLY, timeplan.WORLD, UNION, "pvp_match", "pet_brawl", *timeplan.TONGTIAN, timeplan.CUP, *timeplan.APPLY_TASKS)  # 页面上的顺序
COLUMNS = (DAILY, WEEKLY, ALLIANCE, ANCIENT, *(i for i in ITEMS if i not in (DAILY, WEEKLY, ALLIANCE, ANCIENT)))  # “参加的存档”表的列：日常、周常挨着
WIDE_ITEMS = (ALLIANCE, timeplan.WORLD, *timeplan.TONGTIAN, timeplan.CUP)  # 账号级：只选账号
TITLES = {DAILY: "日常和活动", ALLIANCE: "联盟贡献", ANCIENT: "上古蛮荒", WEEKLY: "周常", "pvp_match": "斗神大会", "pet_brawl": "灵宠乱斗",
          timeplan.WORLD: "世界Boss", UNION: "联盟Boss", "tongtian_hire": "通天河·报名雇佣", "tongtian_escort": "通天河·护送经书",
          "tongtian_consult": "通天河·请教", timeplan.CUP: "斗宠擂台竞猜", "arena_apply": "竞技场报名", "pet_arena_apply": "斗宠大会报名"}
SHORT = {DAILY: "日常", ALLIANCE: "贡献", ANCIENT: "蛮荒", WEEKLY: "周常", "pvp_match": "斗神", "pet_brawl": "乱斗",
         timeplan.WORLD: "世界", UNION: "联盟", "tongtian_hire": "雇佣", "tongtian_escort": "护送", "tongtian_consult": "请教",
         timeplan.CUP: "竞猜", "arena_apply": "竞技", "pet_arena_apply": "斗宠"}  # 表头（鼠标停上去看全名）
DEFAULT_AT = {DAILY: "06:00", ALLIANCE: "00:20", ANCIENT: "12:00", WEEKLY: "06:00", timeplan.CUP: "20:00"}
AT_ITEMS = (*CLOCK_ITEMS, timeplan.CUP)  # 有“执行时间”的（竞猜按比赛日的时段到点，见 timeplan）
PREFIX = "global:"  # 定时队列里按时刻的定时项：global:daily_run 等；按开放时段的直接用任务 id
RETRY_MINUTES = 30
CLOCK_RETRY = (5, 15, 30, 60, 120)  # 按时刻的定时项登录时网络失败：过几分钟再试（第 1–5 次），不跨天
WIDE_SLOT = 0  # 定时队列里按时刻的定时项重试账号级部分时存档位写 0（第一次到点是 None = 整个账号）
CHECK_FROM = 8 * 60  # 养成周开始那天早上 8 点以后才去看游戏更新了没有


def queue_id(item: str) -> str:
    return PREFIX + item


def kind_of(tid: str) -> str | None:
    """定时队列里的 id 是按时刻的定时项 → 它是哪一个；不是 → None。"""
    item = tid[len(PREFIX):] if tid.startswith(PREFIX) else None
    return item if item in CLOCK_ITEMS else None


def section(store: Store, item: str) -> dict[str, Any]:
    root = store.data.get("global")
    if not isinstance(root, dict):
        root = store.data["global"] = {}
    cfg = root.get(item)
    if item == UNION and not isinstance(cfg, dict):
        cfg = root[item] = {"on": False, "lead": unionplan.DEFAULT_LEAD}
    if not isinstance(cfg, dict):
        cfg = root[item] = ({"on": False, "at": DEFAULT_AT[item]} if item in AT_ITEMS
                            else {"on": False, "session": timeplan.DEFAULT_SESSION, "delay": timeplan.DEFAULT_DELAY})
    if item in AT_ITEMS and "at" not in cfg:
        cfg["at"] = DEFAULT_AT[item]  # 竞猜以前按场次存（没有 at）：不补上定时永远不到点，界面却显示 20:00
    return cfg


def entry(store: Store, item: str, user: str) -> dict[str, Any]:
    """一个账号在这个定时项里的选择：账号级 {"on": bool}，其余 {"slots": [存档 1-8]}。"""
    cfg = section(store, item)
    if not isinstance(cfg.get("accounts"), dict):
        cfg["accounts"] = {}
    got = cfg["accounts"].get(user)
    wide = item in WIDE_ITEMS
    if not isinstance(got, dict) or (not wide and not isinstance(got.get("slots"), list)):
        got = cfg["accounts"][user] = {"on": False} if wide else {"slots": []}
    return got


def weekdays(cfg: Any) -> list[int]:
    raw = cfg.get("weekdays") if isinstance(cfg, dict) else None
    return sorted({d for d in raw if isinstance(d, int) and not isinstance(d, bool) and 0 <= d < 7}) if isinstance(raw, list) else []


def users(store: Store) -> Iterable[dict[str, Any]]:
    """每个登录账号的第一个条目（同一登录名只算一次）。"""
    seen: set[str] = set()
    for acc in store.accounts:
        user = acc.get("username") if isinstance(acc, dict) else None
        if isinstance(user, str) and user and user not in seen:
            seen.add(user)
            yield acc


def _slot(raw: Any) -> bool:
    return isinstance(raw, int) and not isinstance(raw, bool) and 1 <= raw <= 8


def targets(store: Store, item: str) -> list[tuple[dict[str, Any], list[int | None]]]:
    """选中的 [(账号条目, [存档])]；账号级的存档是 [None]（执行时用页面上它自己选的存档）。只读，不建默认值。"""
    root = store.data.get("global")
    cfg = root.get(item) if isinstance(root, dict) else None
    accounts = cfg.get("accounts") if isinstance(cfg, dict) else None
    if not isinstance(accounts, dict):
        return []
    out: list[tuple[dict[str, Any], list[int | None]]] = []
    for acc in users(store):
        got = accounts.get(acc["username"])
        if not isinstance(got, dict):
            continue
        if item in WIDE_ITEMS:
            slots: list[int | None] = [None] if got.get("on") is True else []
        else:
            raw = got.get("slots")
            slots = sorted({n for n in raw if _slot(n)}) if isinstance(raw, list) else []
        if slots:
            out.append((acc, slots))
    return out


def _cfg(store: Store, item: str) -> dict[str, Any] | None:
    root = store.data.get("global")
    cfg = root.get(item) if isinstance(root, dict) else None
    return cfg if isinstance(cfg, dict) else None


def armed(store: Store, item: str) -> bool:
    """开着、设置完整、有选中的账号 / 存档。"""
    cfg = _cfg(store, item)
    if cfg is None or cfg.get("on") is not True or not targets(store, item):
        return False
    if item in CLOCK_ITEMS:
        return parse_clock(cfg.get("at")) is not None and (item != WEEKLY or bool(weekdays(cfg)) or cfg.get("growth") is True)
    return item == UNION or timeplan.valid(item, cfg)


def enabled(store: Store) -> bool:
    """有没有开着、能执行的定时项（Windows 后台定时要不要留着）。"""
    return any(armed(store, item) for item in ITEMS)


def unpicked_items(store: Store) -> list[str]:
    """开关开着、但表里一个存档都没勾的定时项（名字）：后台定时没启用时告诉用户为什么。"""
    return [TITLES[i] for i in ITEMS if (_cfg(store, i) or {}).get("on") is True and not targets(store, i)]


# ---- 养成周（周常“按养成周”）
def growth_day(now: datetime) -> str | None:
    """今天是不是养成周开始那天（"start"）或最后一天（"end"），照本地数据表的四个养成活动下架时间算；说不清 = None。
    开始那天 = 上一周结束的第二天：表还没更新时是表里这一周结束的第二天，更新了是上一周结束的第二天。"""
    ends = state._growth_ends()
    if ends is None:
        return None
    latest, second = sorted(ends.values())[-1], sorted(ends.values())[-2]
    today = now.date()
    if today in {(latest + timedelta(seconds=1)).date(), (second + timedelta(seconds=1)).date()}:
        return "start"
    return "end" if today == latest.date() else None


def waiting_update(now: int | float | None, live: int | None, week: int | None = None) -> bool:
    """表里这一周已经结束、游戏还没更新到下一周（live = 线上的养成周，不知道 = None 也按没更新算）：新的养成周还没开始。
    week：只关心下一周是不是这一周（上古蛮荒只等装备宝石周）。"""
    found = state.growth_reserve(now, live=live)
    return found is not None and found[1] >= state.RESERVE_CAP and (week is None or found[0] == week)


def growth_week_of(item: str) -> int | None:
    return {ANCIENT: ANCIENT_WEEK, timeplan.WORLD: WORLD_WEEK}.get(item)


def _weekly_today(cfg: dict[str, Any], now: datetime) -> bool:
    if now.weekday() in weekdays(cfg):
        return True
    if cfg.get("growth") is not True:
        return False
    return growth_day(now) is not None or waiting_update(now.replace(tzinfo=servertime.CN).timestamp(), None)


# ---- 到点
def due(store: Store, now: datetime | None = None) -> list[str]:
    """现在到点的定时项，并记成这个时刻 / 时段已到点（调用方负责 save）。now：服务器时间。
    按时刻的：今天过了设定时间、今天还没到过点；或者今天约好的重看时间（check）到了。按开放时段的：见 timeplan.due。"""
    now = now or servertime.clock()
    today, minute = now.strftime("%Y-%m-%d"), now.hour * 60 + now.minute
    out = []
    for item in ITEMS:
        if not armed(store, item):
            continue
        cfg = section(store, item)
        if item == UNION:  # 各存档各自的开打时间：到点的键记在 "fire"，界面排队时取走（union_fire）
            keys = unionplan.due_keys(cfg, [retry_key(acc["username"], slot) for acc, slots in targets(store, item) for slot in slots], now)
            if keys:
                cfg["fire"] = sorted({*(k for k in cfg.get("fire") or () if isinstance(k, str)), *keys})
                out.append(item)
            continue
        if item not in CLOCK_ITEMS:
            if timeplan.due(item, cfg, now):
                out.append(item)
            continue
        check = cfg.get("check")
        if isinstance(check, dict) and check.get("day") == today and isinstance(check.get("at"), int) and minute >= check["at"]:
            cfg.pop("check")
            out.append(item)
            continue
        if item == WEEKLY and not _weekly_today(cfg, now):
            continue
        done = cfg.get("done")
        # 只有记的日期早于今天才算没做：服务器 / 本机时钟往回拨过了 0 点（今天 → 昨天），昨天那次不再做一遍
        if not (isinstance(done, str) and done >= today) and minute >= parse_clock(cfg.get("at")):
            cfg["done"] = today
            cfg.pop("check", None)
            cfg.pop("skip", None)
            cfg.pop("retry", None)
            out.append(item)
    return out


def clock_key(store: Store, item: str, now: datetime | None = None) -> tuple[Any, ...]:
    """定时项“今天会不会到点、什么时候到”：开关 / 勾选 / 时间 / 场次 / 开场后几分钟 / 星期改了以后和改前比，见 settle。
    第一项是 armed；按时刻的第三项是今天在不在选的星期里。"""
    now = now or servertime.clock()
    cfg = _cfg(store, item) or {}
    if item == UNION:
        return armed(store, item), cfg.get("lead")
    if item not in CLOCK_ITEMS:
        return armed(store, item), cfg.get("session"), cfg.get("delay"), tuple(timeplan.weekdays_of(cfg)), cfg.get("at")
    return armed(store, item), cfg.get("at"), item != WEEKLY or _weekly_today(cfg, now)


def settle(store: Store, item: str, now: datetime | None = None) -> None:
    """设置刚改到“今天会到点”（打开开关、改时间、勾上存档、加上今天的星期）：今天已经过了的时间不补做，下一次到点再做；
    时间还没到的照常今天做（调用方负责 save）。关机错过的补做不受影响：那时设置本来就是开着的。"""
    now = now or servertime.clock()
    cfg = section(store, item)
    at = parse_clock(cfg.get("at"))
    today = now.strftime("%Y-%m-%d")
    if cfg.get("done") == today and cfg.get("skip") != today:
        return  # 今天已经真做过了，不改成“跳过”
    if at is not None and now.hour * 60 + now.minute >= at:
        cfg["done"] = cfg["skip"] = today  # skip：今天是跳过，不是做过，见 retime
        cfg.pop("check", None)


def retime(store: Store, item: str, clock: str, now: datetime | None = None) -> None:
    """改执行时间（调用方负责 save，之后 settle）。今天已经真做过的：新时间从明天起，今天不再做一遍；
    今天只是跳过（刚打开时时间已过）或还没做的：清掉，新时间今天还没到就今天做。"""
    now = now or servertime.clock()
    cfg = section(store, item)
    today = now.strftime("%Y-%m-%d")
    if cfg.get("done") != today or cfg.get("skip") == today:
        cfg.pop("done", None)
        cfg.pop("skip", None)
    cfg.pop("check", None)
    cfg["at"] = clock


SETTING_KEYS = ("on", "at", "weekdays", "growth", "session", "delay", "lead")


def apply(store: Store, item: str, changes: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    """改定时页一行的设置（定时页的开关 / 时间框 / 星期 / 场次，和命令行 timer set 共用）：先全部查完，都对了才一起改。
    错了抛 ValueError（说明文字），什么都不改；返回实际写进去的值（时间统一成 "06:00"、星期排好去重）。
    连带的：开关、按养成周改了 → 清掉约好的重看（check）；开关改了 → 清掉约好的重试（retry）；时间改了 → retime（今天做过的从明天起）。
    “今天已经过了的不补做”（settle）由调用方存盘前比较前后的 clock_key 做（界面 _settle_clocks）。调用方负责 save。"""
    good: dict[str, Any] = {}
    for key, value in changes.items():
        if key == "on":
            if not isinstance(value, bool):
                raise ValueError("on 要是 true / false")
        elif key == "at":
            if item not in AT_ITEMS:
                raise ValueError(f"{TITLES[item]}按开放时段，没有执行时间（用 session / delay）")
            at = parse_clock(str(value))
            if at is None:
                raise ValueError("at 要写成 06:00 这样")
            value = f"{at // 60:02d}:{at % 60:02d}"
        elif key == "weekdays":
            if item not in (WEEKLY, timeplan.WORLD):
                raise ValueError(f"{TITLES[item]}不选星期")
            if not isinstance(value, list) or not all(isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 6 for d in value):
                raise ValueError("weekdays 要写成 [0,3]（0 = 周一 … 6 = 周日）")
            value = sorted(set(value))
        elif key == "growth":
            if item not in GROWTH_ITEMS or not isinstance(value, bool):
                raise ValueError("growth（按养成周）只有上古蛮荒、周常、世界Boss 有，值是 true / false")
        elif key == "session":
            if item not in timeplan.SESSION_TASKS or item == timeplan.CUP or value not in dict(timeplan.SESSIONS):
                raise ValueError("session 只有按开放时段的定时项有：" + " / ".join(f"{k}（{t}）" for k, t in timeplan.SESSIONS))
        elif key == "delay":
            if item not in timeplan.SESSION_TASKS or item == timeplan.CUP or not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= timeplan.MAX_DELAY:
                raise ValueError(f"delay（开场后几分钟）是 0-{timeplan.MAX_DELAY} 的整数，只有按开放时段的定时项有")
        elif key == "lead":
            if item != UNION or not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= unionplan.LEAD_MAX:
                raise ValueError(f"lead（开打前几分钟进场）是 0-{unionplan.LEAD_MAX} 的整数，只有联盟Boss有（开打前 10 分钟才能进场）")
        else:
            raise ValueError(f"定时项没有 {key}（有 {'、'.join(SETTING_KEYS)}）")
        good[key] = value
    cfg = section(store, item)
    for key, value in good.items():
        if key == "at" and item in CLOCK_ITEMS:
            if cfg.get("at") != value:
                retime(store, item, value, now or servertime.clock())
            continue
        cfg[key] = value
        if key in ("on", "growth"):
            cfg.pop("check", None)
        if key == "on":
            cfg.pop("retry", None)
    return good


def retries_due(store: Store, now: datetime | None = None) -> list[tuple[str, str]]:
    """约好的网络失败重试到了：[(定时项, "登录名#存档")]（调用方负责 save）。"""
    now = now or servertime.clock()
    out = []
    for item in ITEMS:
        if not armed(store, item):
            continue
        cfg = section(store, item)
        if item not in CLOCK_ITEMS:
            out += [(item, key) for key in timeplan.retries_due(item, cfg, now)]
            continue
        stamp, today = now.strftime("%Y-%m-%d %H:%M"), now.strftime("%Y-%m-%d")
        for key, r in cfg["retry"].items() if isinstance(cfg.get("retry"), dict) else ():
            if isinstance(r, dict) and r.get("day") == today and isinstance(r.get("at"), str) and stamp >= r["at"]:
                r["at"] = None  # 用掉这次（次数 n 留着，再失败接着往后数）
                out.append((item, key))
    return out


def schedule_retry(store: Store, item: str, key: str, now: datetime | None = None) -> str | None:
    """按时刻的定时项登录时网络失败：给这个键（登录名#存档）约下一次（调用方负责 save）。返回 "HH:MM"；次数用完或跨天 = None。"""
    now = now or servertime.clock()
    cfg = section(store, item)
    if not isinstance(cfg.get("retry"), dict):
        cfg["retry"] = {}
    today, old = now.strftime("%Y-%m-%d"), cfg["retry"].get(key)
    n = old.get("n", 0) if isinstance(old, dict) and old.get("day") == today else 0
    at = now + timedelta(minutes=CLOCK_RETRY[n]) if isinstance(n, int) and 0 <= n < len(CLOCK_RETRY) else None
    if at is None or at.date() != now.date():
        # 用完或今天来不及：留着记录（at 空着不会到点），不 pop，否则同一天再失败又从第 1 次算起
        cfg["retry"][key] = {"day": today, "n": len(CLOCK_RETRY), "at": None}
        return None
    cfg["retry"][key] = {"day": today, "n": n + 1, "at": at.strftime("%Y-%m-%d %H:%M")}
    return at.strftime("%H:%M")


def unmark(store: Store, item: str) -> None:
    """这一轮没做成（一直没联网）：按时刻的不算今天到过点，之后还会再到点（调用方负责 save）。"""
    if item in CLOCK_ITEMS:
        section(store, item).pop("done", None)
        section(store, item).pop("skip", None)


def schedule_check(store: Store, item: str, now: datetime | None = None) -> str | None:
    """约下一次看游戏更新（调用方负责 save）：8 点以前约在 8 点，之后过 RETRY_MINUTES 分钟。返回 "HH:MM"；约不上（跨天）→ None。"""
    now = now or servertime.clock()
    minute = now.hour * 60 + now.minute
    minute = CHECK_FROM if minute < CHECK_FROM else minute + RETRY_MINUTES
    if minute >= 24 * 60:
        section(store, item).pop("check", None)
        return None
    section(store, item)["check"] = {"day": now.strftime("%Y-%m-%d"), "at": minute}
    return f"{minute // 60:02d}:{minute % 60:02d}"


def retry_key(user: str, slot: int | None) -> str:
    return login_key(user, slot)


def union_fire(store: Store) -> list[str]:
    """联盟Boss刚到点的 “登录名#存档”（due 记下的），取走（调用方负责 save）。"""
    cfg = section(store, UNION)
    fire = cfg.pop("fire", None)
    return [k for k in fire if isinstance(k, str)] if isinstance(fire, list) else []


def split_key(key: str) -> tuple[str, int | None]:
    return split_login(key)


def covers(store: Store, acc: dict[str, Any], tid: str, slot: int | None = None) -> bool:
    """这个任务归它自己的定时项管：联盟贡献定时开着的账号，“日常和活动”不再做联盟贡献；
    上古蛮荒定时勾了的存档，“周常”不再做上古蛮荒。"""
    if tid not in (ALLIANCE, ANCIENT) or not armed(store, tid):
        return False
    return any(a.get("username") == acc.get("username") and (tid == ALLIANCE or slot in slots) for a, slots in targets(store, tid))


# ---- 表的行（一行 = 一个存档）
def page_record(store: Store, user: str, tid: str) -> int:
    """账号级任务在页面上选的存档（只读，不建默认值）。"""
    wide = store.data.get("wide")
    cfg = wide.get(user, {}).get(tid) if isinstance(wide, dict) and isinstance(wide.get(user), dict) else None
    return Store.wide_record(cfg) if isinstance(cfg, dict) else 1


def _explicit_rows(store: Store) -> list[list[Any]]:
    root = store.data.get("global")
    if not isinstance(root, dict):
        root = store.data["global"] = {}
    rows = root.get("rows")
    if not isinstance(rows, list):
        rows = root["rows"] = []
    return rows


def ticked(store: Store, item: str, user: str, slot: int) -> bool:
    """表里这一格勾没勾：按存档的看选中的存档；账号级的看开没开、页面上选的是不是这个存档。"""
    root = store.data.get("global")
    cfg = root.get(item) if isinstance(root, dict) else None
    got = (cfg.get("accounts") or {}).get(user) if isinstance(cfg, dict) and isinstance(cfg.get("accounts"), dict) else None
    if not isinstance(got, dict):
        return False
    if item in WIDE_ITEMS:
        return got.get("on") is True and page_record(store, user, item) == slot
    return isinstance(got.get("slots"), list) and slot in got["slots"]


def rows(store: Store) -> list[tuple[dict[str, Any], int]]:
    """表里列出的存档 [(账号条目, 存档)]：手动加的行 + 勾了任何一项的存档；按账号顺序、存档号排。"""
    keys: set[tuple[str, int]] = set()
    for row in _explicit_rows(store):
        if isinstance(row, list) and len(row) == 2 and isinstance(row[0], str) and _slot(row[1]):
            keys.add((row[0], row[1]))
    for item in ITEMS:
        for acc, slots in targets(store, item):
            for slot in slots:
                keys.add((acc["username"], page_record(store, acc["username"], item) if slot is None else slot))
    out = []
    for acc in users(store):
        out += [(acc, slot) for slot in range(1, 9) if (acc["username"], slot) in keys]
    return out


def add_row(store: Store, user: str, slot: int) -> None:
    explicit = _explicit_rows(store)
    if [user, slot] not in explicit:
        explicit.append([user, slot])


def remove_row(store: Store, user: str, slot: int) -> None:
    """去掉一行：这一行的勾全部取消（账号级的只在勾在这一行时取消），手动加的记录也删掉。"""
    explicit = _explicit_rows(store)
    while [user, slot] in explicit:
        explicit.remove([user, slot])
    for item in ITEMS:
        if ticked(store, item, user, slot):
            got = entry(store, item, user)
            if item in WIDE_ITEMS:
                got["on"] = False
            else:
                got["slots"] = [n for n in got["slots"] if n != slot]
