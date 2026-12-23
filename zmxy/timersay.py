"""定时项的一句话：什么时候做、谁来做，和展开后的说明。定时页每行外面写它，命令行 timer list 也用。不碰界面，不联网。"""

from __future__ import annotations

from typing import Any

from . import globalcfg, servertime, timeplan, unionplan
from .store import Store

ONCE = "一个账号只做一次，选哪个存档就用哪个。"
NOTES = {  # 展开后的“说明”
    globalcfg.DAILY: "和右上角的“执行”一样，做存档在日常页、活动页打开的任务。",
    globalcfg.ALLIANCE: ONCE,
    globalcfg.ANCIENT: "有几次打几次，关卡用周常页选的。",
    globalcfg.WEEKLY: "做一遍周常页的“自动配置并执行”。次数最多攒 5 天，隔太久会浪费。",
    globalcfg.BOAT: "该换的换好，马上打掉。双倍掉宝率只有 90 分钟，时间别比日常晚。",
    globalcfg.UNION: "每个联盟的时间不一样，选了的存档进一次游戏就会记下。盟主之后又改了时间，这一场就会错过。",
    timeplan.WORLD: ONCE + "关卡和档位用周常页选的。",
    "tongtian_hire": ONCE,
    "tongtian_escort": ONCE + "一条船 15 分钟，时段里能发几条发几条。",
    "tongtian_consult": ONCE,
    timeplan.CUP: ONCE + "时间要在 12:00–20:59 之间，越晚押的人越多。",
    **dict.fromkeys(timeplan.APPLY_TASKS, "报名期里开着电脑就自动报，不用填时间。"),
}


def _days(days: Any) -> str:
    return "每天" if len(days) == 7 else timeplan.days_text(list(days))


def when(store: Store, item: str) -> tuple[str, bool]:
    """(什么时候做, 是不是这样设着做不了)。时间写真正开始的那一刻，不写“开场后几分钟”。"""
    cfg = globalcfg.section(store, item)
    if item == globalcfg.UNION:
        return _union(store, cfg)
    if item in timeplan.APPLY_TASKS:
        return timeplan.describe(item), False
    if item == timeplan.CUP:
        note = timeplan.cup_note(cfg)
        return (f"{cfg.get('at')} {note}", True) if note else (f"{timeplan.cup_span()} {cfg.get('at')}", False)
    growth = item in globalcfg.GROWTH_ITEMS and cfg.get("growth") is True
    if item in globalcfg.CLOCK_ITEMS:
        days = globalcfg.weekdays(cfg) if item == globalcfg.WEEKLY else range(7)
        if not days and not growth:
            return "还没选星期", True
        text = f"{_days(days) if days else '养成周头尾两天'} {cfg.get('at')}"
    else:
        days = timeplan.weekdays_of(cfg) if item == timeplan.WORLD else range(7)
        if not days:
            return "还没选星期", True
        groups: dict[str, list[int]] = {}
        for day in days:
            if times := timeplan.starts(item, cfg, day):
                groups.setdefault("、".join(times), []).append(day)
        if not groups:
            return "读不到开放时间", True
        text = "；".join(f"{_days(same)} {times}" for times, same in groups.items())
    return text + ("，按养成周留次数" if growth else ""), False


def union_times(store: Store) -> dict[str, list[str]]:
    """联盟Boss：记下的开打时间 → 哪些存档，如 {"12/26 20:00": ["大号 · 存档 2"]}；一个都没记下 = {}。"""
    names = {globalcfg.retry_key(acc["username"], slot): store.slot_name(store.label(acc), slot)
             for acc, slots in globalcfg.targets(store, globalcfg.UNION) for slot in slots}
    out: dict[str, list[str]] = {}
    for key, start in unionplan.known(globalcfg.section(store, globalcfg.UNION), names, servertime.clock()):
        out.setdefault(start[5:].replace("-", "/"), []).append(names[key])
    return out


def _union(store: Store, cfg: dict[str, Any]) -> tuple[str, bool]:
    found = union_times(store)
    lead = unionplan.lead_of(cfg)
    early = f"开打前 {lead} 分钟" if lead else "开打时"
    return (f"{'、'.join(found)} {early}" if found else f"周六{early}，时间进一次游戏后记下"), False


def slots_of(store: Store, item: str) -> list[tuple[dict[str, Any], int]]:
    """参加的 [(账号条目, 存档)]；账号级的存档是页面上它自己选的那个。"""
    return [(acc, globalcfg.page_record(store, acc["username"], item) if slot is None else slot)
            for acc, slots in globalcfg.targets(store, item) for slot in slots]


def who(store: Store, item: str) -> str:
    """谁来做：一个账号写名字和存档，多了写几个；没选 = “还没选存档”。"""
    found = slots_of(store, item)
    if not found:
        return "还没选存档"
    if len({acc["username"] for acc, _ in found}) == 1:
        return f"{store.label(found[0][0])} · 存档 {'、'.join(str(slot) for _, slot in found)}"
    return f"{len(found)} 个{'账号' if item in globalcfg.WIDE_ITEMS else '存档'}"
