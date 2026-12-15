"""养成福利（周常 · 账号级）：每周领一次养成福利（客户端 ``modules/speedDevelop`` SDProxy）。

* 礼包编号：``SpeedDevelop[1].welfareId``；领取 ``scene.activityHandler.getActFreeGift {giftId, giftKey: "SpeedDevelop"}``，不花东西。
* 领没领：认证响应里账号级的 ``actFreeGifts.SpeedDevelop[welfareId]`` 为真即已领（ActivityManager.isGetFreeGiftSD）。
  记录在账号上、同账号各存档共用，所以是账号级任务：一个账号只在行上“选存档”选的那个存档领一次。
* 原来并在限时抢购里，用户 2026-12-15 要求独立出来。

被顶号打断（recheck）：重跑按重新登录的认证记录判断领没领，领过就不再发。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .. import data, dungeon, protocol as p, state
from ..core import BLOCKED, SKIPPED, SUBMITTED, TaskContext, TaskResult, UncertainOutcome, task

ID = "speed_develop_gift"
R_CLAIM = "scene.activityHandler.getActFreeGift"
_DONE_WORDS = ("已领取", "已经领取", "领取过")


def welfare_id() -> int | None:
    gift_id = state.num((state.row("SpeedDevelop", 1) or {}).get("welfareId"))
    return gift_id if gift_id and gift_id > 0 else None


def claimed(act_free_gifts: Any, gift_id: int) -> bool | None:
    """客户端 ActivityManager.isGetFreeGiftSD：SpeedDevelop[welfareId] 为真即已领。读不懂 → None。"""
    if not isinstance(act_free_gifts, Mapping):
        return None
    developed = act_free_gifts.get("SpeedDevelop")
    if developed in (None, ""):
        return False
    if not isinstance(developed, Mapping):
        return None
    if str(gift_id) not in developed and gift_id not in developed:
        return False
    value = developed.get(str(gift_id), developed.get(gift_id))
    if isinstance(value, bool):
        return value
    number = state.num(value)
    return None if number is None or number < 0 else number > 0


@task(ID, "养成福利", writes={R_CLAIM}, group="周常", account_wide=True, recheck=True)
def run(ctx: TaskContext) -> TaskResult:
    try:
        gift_id = welfare_id()
    except data.DataError as exc:
        return TaskResult(ID, BLOCKED, f"读取 SpeedDevelop 养成福利配置失败：{exc}")
    if gift_id is None:
        return TaskResult(ID, BLOCKED, "SpeedDevelop 养成福利编号缺失或无效，未领取")
    done = claimed(ctx.act_free_gifts, gift_id)
    if done is None:
        return TaskResult(ID, BLOCKED, "无法确认养成福利领取状态，未领取")
    if done:
        return TaskResult(ID, SKIPPED, "养成福利本周已领取")
    if ctx.stopped:
        return TaskResult(ID, SKIPPED, "已被用户停止，未领取养成福利")
    try:
        reply = ctx.request(R_CLAIM, {"giftId": gift_id, "giftKey": "SpeedDevelop"})
    except UncertainOutcome as exc:
        raise UncertainOutcome(f"养成福利领取结果未知；请登录游戏核对后再运行。{exc}") from exc
    except p.AllianceError as exc:
        if any(w in str(exc) for w in _DONE_WORDS):
            return TaskResult(ID, SKIPPED, "养成福利本周已领取")
        return TaskResult(ID, BLOCKED, f"养成福利领取失败：{exc}")
    gains = dungeon.Gains()
    gains.add(reply, ctx.session.drain_pushes())
    return TaskResult(ID, SUBMITTED, f"已领取养成福利{dungeon.gain_note(gains)}")
