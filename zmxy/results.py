"""任务结果写回本机设置（界面 mainwin/events.py 用）。"""

from __future__ import annotations

from typing import Any, Mapping

from .store import Store
from .taskdef import PAUSED, PROGRESS, TaskResult, TaskSpec, kicked_unsure
from .tasks import chapter_role, last_rewards, limited, login_gift, time_boat
from .tasks.events import festival

# 存档 profile 里的“这个存档做完了”标记 → 任务 id：结果里带上它，就关掉这个存档的开关
SAVE_END = {limited.CLOUD_END: limited.CLOUD_ID, chapter_role.END: chapter_role.ID, login_gift.END: login_gift.ID,
            festival.END: festival.ID}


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
    profile.update(values)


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
        reopened = [tid for key, tid in SAVE_END.items() if result.profile.get(key) is False]
        if reopened and store.reopen_on():  # 新一期又能做了：活动页开了“重新开放自动打开”就把当初关掉的打开
            store.switch_on_reopened(reopened, where)
        changed = True
    return changed
