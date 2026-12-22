"""联盟Boss定时（定时页“联盟Boss”一行）：各存档按自己联盟的开打时间，开打前几分钟进场。

规则照客户端 v4850：开打固定周六（UnionBossProxy.fightWeek），几点由盟主在 8–22 点里选（UnBossSetTimeView）；
开打前 10 分钟起能进场、但还不能打（UnionBossModule 调试窗口：可进时间 = bossCopyBeginTime − 600000 毫秒）。
所以“开打前几分钟”最多填 LEAD_MAX = 10（用户 2026-12-15）。

各联盟开打时间不一样，不登录不知道：每次执行任务进角时（runner.on_union），记下这个存档的开打时间
（联盟对象的 bossCopyBeginTime，毫秒；客户端 MyUnionVo 从同一个联盟对象读它）。进角信息里的联盟对象不带这个字段
（客户端只在打开联盟面板时 getLeagueInfo 拿到，UnionProxy → UnionManager.initMyUnion）：原来只看进角信息，
一次都没记下过，定时从没到点、“立即执行”也没反应（用户 2026-12-19）。用户定：联盟贡献顺带应战联盟Boss时看——
应战回复带整个联盟对象（客户端 applyBack → initMyUnion），从里面取（alliance._boss_apply，不另发请求）。
所以只有程序应战过的存档能记下；手动应战的、应战以后盟主又改时间的赶不上（“立即执行”不受影响）。没有（-1 = 这周没约）就不记，
已经记下的旧时间不删：过了就不会再到点。字段是照客户端推断的，**未真机验证**。
盟主在记下以后又改了时间、或这个存档这周没进过游戏，定时会错过这一场（用户 2026-12-15 选的“程序自己记”，知道这个限制）。

设置存在 globalcfg.section(store, "union_boss")：
  {"on", "lead": 开打前几分钟, "accounts": {登录名: {"slots": [...]}}, "seen": {键: 开打时间}, "done": {键: 开打时间}, "fire": [键]}
  键 = “登录名#存档”，时间 = "YYYY-MM-DD HH:MM"（服务器时间）。"fire" = 刚到点、等界面排队的键（globalcfg.due 记，timers 取走）。
到点：开打前 lead 分钟起、开打后 LATE 分钟以前，这一场（开打时间）还没做过。关机错过了开头，开机还在这段里就补做：
进场后由任务自己看这一场还在不在（union_boss：结束时间已过、或 Boss 已被打死就跳过，不上报）。
同一时刻还有别的定时排着队时，联盟Boss排在最前面（timers._tick_timers），因为它有时限（用户 2026-12-15）。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Iterable, Mapping

ID = "union_boss"
LEAD_MAX = 10      # 开打前 10 分钟才能进场
DEFAULT_LEAD = 3
LATE = 60          # 开打后这么多分钟内还算到点，进去看还在不在（用户 2026-12-15；实测 2026-10-10 Boss 229 秒就被打死，晚了多半跳过）
_FMT = "%Y-%m-%d %H:%M"


def start_of(info: Any) -> str | None:
    """进角信息里这个存档联盟的开打时间（"YYYY-MM-DD HH:MM"，服务器时间）；没加联盟、这周没约或读不懂 = None。"""
    from . import servertime, state
    league = state.league(info)
    raw = league.get("bossCopyBeginTime") if isinstance(league, Mapping) else None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw <= 0:
        return None
    try:
        return servertime.clock(raw / 1000).strftime(_FMT)
    except (OverflowError, OSError, ValueError):
        return None


def report(username: str, slot: int | None, start: str | None) -> None:
    """任务里读到的开打时间交给界面记下（和进角时同一个登记 runner.on_union）；没登记 / 出错都不影响任务。"""
    from . import runner
    listener = runner.on_union
    if listener is None or not slot or start is None:
        return
    try:
        listener(username, slot, start)
    except Exception:
        pass


def lead_of(cfg: Mapping[str, Any]) -> int:
    value = cfg.get("lead")
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= LEAD_MAX else DEFAULT_LEAD


def _table(cfg: dict[str, Any], key: str) -> dict[str, Any]:
    if not isinstance(cfg.get(key), dict):
        cfg[key] = {}
    return cfg[key]


def remember(cfg: dict[str, Any], key: str, start: str | None) -> bool:
    """记下这个存档看到的开打时间；变了返回 True（调用方负责 save）。看不到（None）不动原来记的。"""
    if start is None or _table(cfg, "seen").get(key) == start:
        return False
    cfg["seen"][key] = start
    return True


def _start(raw: Any) -> datetime | None:
    try:
        return datetime.strptime(str(raw), _FMT)
    except ValueError:
        return None


def due_keys(cfg: dict[str, Any], keys: Iterable[str], now: datetime) -> list[str]:
    """keys（定时页勾了的存档）里现在该进场的，并记成这一场做过了（调用方负责 save）。"""
    seen, done, lead, out = _table(cfg, "seen"), _table(cfg, "done"), lead_of(cfg), []
    for key in keys:
        start = _start(seen.get(key))
        if start is None or done.get(key) == seen[key]:
            continue
        if start - timedelta(minutes=lead) <= now < start + timedelta(minutes=LATE):
            done[key] = seen[key]
            out.append(key)
    return out


def known(cfg: Mapping[str, Any], keys: Iterable[str], now: datetime) -> list[tuple[str, str]]:
    """勾了的存档里记着还没过的开打时间：[(键, 开打时间)]，按时间排（定时页说明用）。"""
    seen = cfg.get("seen") if isinstance(cfg.get("seen"), dict) else {}
    out = []
    for key in keys:
        start = _start(seen.get(key))
        if start is not None and now < start + timedelta(minutes=LATE):
            out.append((key, seen[key]))
    return sorted(out, key=lambda kv: kv[1])
