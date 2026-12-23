"""任务结果写回本机设置（界面 mainwin/events.py 用）。"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from . import data, state
from .checks import whole
from .store import Store
from .taskdef import PAUSED, PROGRESS, TaskResult, TaskSpec, kicked_unsure
from .tasks import chapter_role, last_rewards, limited, login_gift, time_boat
from .tasks.events import festival

# 存档 profile 里的“这个存档做完了”标记 → 任务 id：结果里带上它，就关掉这个存档的开关
SAVE_END = {limited.CLOUD_END: limited.CLOUD_ID, chapter_role.END: chapter_role.ID, login_gift.END: login_gift.ID,
            festival.END: festival.ID}
# 上面这些活动每一季换一个 Activity 编号，写在各自配置表的第 1 行
SEASON_TABLE = {limited.CLOUD_ID: "CloudLadderHelp", chapter_role.ID: "ChapterRoleHelper",
                login_gift.ID: "LandingReward15Helper", festival.ID: "HolidayWelfareHelper"}


def _season(tid: str) -> tuple[int, str] | None:
    """这个活动现在是哪一季：(Activity 编号, 编号@上架时间)。表里读不到 = None。"""
    try:
        aid = state.num((state.row(SEASON_TABLE[tid], 1) or {}).get("activityId"))
        row = state.row("Activity", aid) if aid is not None else None
    except data.DataError:
        return None
    return (aid, f"{aid}@{row.get('showShelfTime') or row.get('shelfTime')}") if row else None


def end_mark(key: str, ended: Any) -> Any:
    """“做完了”标记存成哪一季做完的，换季后旧标记自己失效；读不到是哪一季就只存 True。"""
    now = _season(SAVE_END[key]) if ended is True else None
    return now[1] if now else ended


def _stale(mark: Any, tid: str) -> bool:
    """标记是以前某一季的（没写是哪一季的也算）。现在是哪一季读不到就不算过时。"""
    now = _season(tid)
    return bool(mark) and now is not None and mark != now[1]


def ended_here(profile: Mapping[str, Any]) -> set[str]:
    """这个存档这一季已经做完的活动。"""
    return {tid for key, tid in SAVE_END.items() if profile.get(key) and not _stale(profile[key], tid)}


def _is_open(spec: TaskSpec, now: int) -> bool:
    """活动现在开着没有。没有档期判断的：登录有礼看它自己的活动，其余（在线福利）一直算开着。读不到 = 没开。"""
    try:
        if spec.window is not None:
            return bool(spec.window(now))
        season = _season(spec.id) if spec.id in SEASON_TABLE else None
        return spec.id not in SEASON_TABLE or season is not None and state.activity_open(season[0], now)
    except (data.DataError, ValueError):
        return False


def _same_run(spec: TaskSpec, since: Any, now: int) -> bool:
    """从 since 到 now 活动一直开着 = 还是同一次；中间关过（按现在的数据表一天一天看）= 返场了。"""
    return whole(since) and all(_is_open(spec, at) for at in range(since, now, 86400))


def auto_open(store: Store, specs: Iterable[TaskSpec], now: int, only: tuple[dict[str, Any], int] | None = None) -> list[str]:
    """开了“自动打开活动”的存档：进行中的活动全部打开；同一次活动只打开一回，用户之后关掉就不再动，返场再打开（用户 2026-12-23）。
    这一季已经做完的不打开。账号级活动由它的执行存档决定。返回打开了哪些（去重）。"""
    saves = [only] if only else [(acc, int(n)) for acc in store.accounts for n in (acc.get("saves") or {})]
    saves = [where for where in saves if store.reopen_on(*where)]
    going = [spec for spec in specs if _is_open(spec, now)] if saves else []
    opened: set[str] = set()
    for acc, slot in saves:
        sv = store.save_cfg(acc, slot)
        seen = sv.get(store.AUTO_OPENED)
        seen = sv[store.AUTO_OPENED] = dict(seen) if isinstance(seen, dict) else {}
        done = ended_here(sv.get("profile") or {})
        for spec in going:
            wide = store.wide_cfg(acc.get("username", ""), spec.id, spec.default) if spec.account_wide else None
            if spec.id in done or wide is not None and store.wide_record(wide) != slot:
                continue
            if spec.id in seen and _same_run(spec, seen[spec.id], now):
                continue
            seen[spec.id] = int(now)
            if wide is not None:
                if not wide.get("on"):
                    wide["on"] = True
                    opened.add(spec.id)
            elif spec.id not in sv.get("tasks", ()):
                sv["tasks"] = [*sv.get("tasks", ()), spec.id]
                opened.add(spec.id)
    return sorted(opened)


def merge_reward_out(old: Any, incoming: Mapping[str, Any]) -> dict[str, Any]:
    """上届奖励的本周结果：同一周里和之前的合并；“之前已领取”不盖掉已知的领到 / 无奖励。"""
    old = old if isinstance(old, dict) and old.get("week") == incoming.get("week") else {}
    keep = (last_rewards.GOT, last_rewards.NONE)
    return {**old, **{key: value for key, value in incoming.items()
                      if not (value == last_rewards.CLAIMED and old.get(key) in keep)}}


def merge_profile(cfg: dict[str, Any], updates: Mapping[str, Any]) -> None:
    """任务读到的信息并进存档的 profile。时光之舟快照要先并进存着的本周依据，上届奖励按周合并，其余直接覆盖。"""
    profile = cfg.setdefault("profile", {})
    values = dict(updates)
    snapshot = values.get(time_boat.PROFILE_KEY)
    if isinstance(snapshot, dict):
        old = profile.get(time_boat.PROFILE_KEY)
        values[time_boat.PROFILE_KEY] = time_boat.merge_profile(snapshot, old if isinstance(old, dict) else None)
    outcome = values.pop(last_rewards.OUT_KEY, None)
    if isinstance(outcome, dict) and outcome:
        values[last_rewards.OUT_KEY] = merge_reward_out(profile.get(last_rewards.OUT_KEY), outcome)
    profile.update({key: end_mark(key, value) if key in SAVE_END else value for key, value in values.items()})


def save_result(store: Store, where: tuple[dict, int], result: TaskResult, registry: Mapping[str, TaskSpec]) -> bool:
    """一条结果写回它所属的存档（不存盘）：登录账号状态、一次性开关、暂停进度、任务读到的信息、做完了的活动开关。
    返回设置有没有变（界面据此决定要不要存盘、刷新）。"""
    entry, slot = where
    changed = False
    if result.account_profile:
        store.account_profile(str(entry.get("username", ""))).update(result.account_profile)
        changed = True
    spec = registry.get(result.task)
    choices = spec.choices if spec is not None else None
    if result.status != PROGRESS and choices is not None and choices.one_shot_toggles:
        changed = store.reset_one_shot_toggles(entry, slot, result.task, choices.one_shot_toggles,
                                               account_wide=bool(spec.account_wide)) or changed
    if (result.status == PAUSED or kicked_unsure(result)) and result.progress:  # 背包满等暂停、被顶号：记下各关已打（确认过）的次数
        store.add_progress(entry, slot, result.task, dict(result.progress))
        changed = True
    if result.profile:
        merge_profile(store.save_cfg(entry, slot), result.profile)
        ended = [tid for key, tid in SAVE_END.items() if result.profile.get(key)]
        if ended:
            store.switch_off(ended, where)  # 活动按存档完成：只关这个存档的开关，不锁定
        changed = True
    return changed
