"""诸星封印（宠物捕捉入口内）：消耗已有诸星挑战券通关取材料，不投葫芦、不买券。

被顶号打断：每开一场前在断点里记见证 ``{关卡}?left`` = 进场前背包里的诸星挑战券数；继续时重新登录读到的券少了 =
已经付了券的场次，记成打过不重打（不再多花券）；没少 = 重打；读不到券数就不打。

券数按登录时的减去用掉的算，不再每场之前重新登录一次；券还够时下一场的开房跟着这一场的结算一起发，和别的特殊副本一样。
2026-12-23 账号1 存档1 真机：天马苑连打 3 场（每场 1 张）、清风廊连打 2 场（每场 2 张），一次没被拒，连登录各约 1 秒；
重新登录后券少了 3、4 张，材料 +9、+6，通关次数 +3、+2，全部对上。
"""

from collections.abc import Mapping

from .. import data, dungeon, protocol as p, quota, state
from ..core import BLOCKED, PAUSED, SKIPPED, SUBMITTED, Choices, TaskContext, TaskResult, UncertainOutcome, task
from ..taskdef import RECHECK

ID = "star_seal"
MAX_TIMES = 1000000
MIDS = (10011, 10012, 10013, 10014)
PASS_ID = 101041001  # Prop：诸星挑战券


def config(mid: int) -> tuple[dungeon.Level, int, Mapping] | str:
    """(关卡, 每场券数, 活动行)；表里的入口或消耗类型变了就返回停止原因。"""
    row = data.row("Dungeon", mid) or {}
    aid = state.num(row.get("activityId"))
    activity = (data.row("Activity", aid) or {}) if aid else {}
    cost = state.num(row.get("consume_count"))
    lv = dungeon.plain_level(mid, dungeon.SPECIAL) if mid in MIDS else None
    if (lv is None or row.get("dailyCountMax") != 0 or row.get("consume_type") != "item"
            or state.num(row.get("consume_subType")) != PASS_ID or (cost or 0) <= 0
            or not 101 <= (aid or 0) <= 120 or str(activity.get("dungeonId")) != str(mid)):
        return "诸星封印关卡或挑战券消耗配置不符，未创建副本"
    return lv, cost, activity


def catalog() -> list[tuple[int, str]]:
    return [(mid, f"{cfg[0].name}·{cfg[1]}券") for mid in MIDS if not isinstance(cfg := config(mid), str)]


def _star_total(info: Mapping) -> int | None:
    """客户端 getAllLevelTotalStar：只累加 Dungeon.getStar>0 的关卡。"""
    records = info.get("dungeon")
    if isinstance(records, Mapping):
        entries = records.items()
    elif isinstance(records, list):
        entries = ((None, r) for r in records)
    else:
        return None
    total = 0
    for key, record in entries:
        if not isinstance(record, Mapping):
            return None
        if (state.num((data.row("Dungeon", state.num(record.get("id", key))) or {}).get("getStar")) or 0) > 0:
            stars = state.num(record.get("star"))
            if stars is None or not 0 <= stars <= 3:
                return None
            total += stars
    return total


def _owned(ctx: TaskContext) -> int | float | None:
    """现在还有几张券：登录时的减去之后用掉的。"""
    count = state.bag_count(ctx.info, PASS_ID)
    return None if count is None else count - ctx.session.spent[PASS_ID]


def _refused_now(ctx: TaskContext, mid: int, cost: int, activity: Mapping) -> str | None:
    """不能进场的原因。手里的角色信息说不行时重新登录读一次再看：券、星数可能是登录之后才得的。"""
    if _refused(ctx, mid, cost, activity) is None:
        return None
    try:
        ctx.refresh()
    except p.AllianceError as exc:
        return f"刷新挑战券数量失败：{exc}；未创建副本"
    return _refused(ctx, mid, cost, activity)


def _refused(ctx: TaskContext, mid: int, cost: int, activity: Mapping) -> str | None:
    """核对进场条件，返回不能进场的原因。"""
    info = ctx.info
    if ctx.now is None:
        return "缺少服务器时间，无法确认诸星封印是否开放"
    if not state.activity_open(activity.get("id"), ctx.now):
        return "诸星封印活动未开放"
    required, stars = state.num(activity.get("star")), _star_total(info)
    if required is None or required < 0 or stars is None or stars < required:
        return f"星数门槛未满足或无法确认（需要 {required}，当前 {stars}）"
    if locked := quota.locked(info, mid):
        return f"关卡未解锁：{locked}"
    owned = _owned(ctx)
    if owned is None:
        return "读不到诸星挑战券数量，未创建副本"
    if owned < cost:
        return f"诸星挑战券不足（剩余 {owned:g}，每次需要 {cost}），未创建副本"
    return None


@task(ID, "诸星封印", writes=dungeon.ROUTES[dungeon.SPECIAL], group="周常",
      times_max=MAX_TIMES, times_default=1,
      choices=Choices(catalog, "关卡", cols=4, limit=1,
                      caption="打哪一关，用已有的诸星挑战券"))
def run_task(ctx: TaskContext) -> TaskResult:
    times = dungeon.read_times(ctx, ID, MAX_TIMES, 1)
    if isinstance(times, TaskResult):
        return times
    picked = ctx.options.get("levels") or []
    if not picked:
        return TaskResult(ID, SKIPPED, "没有选择诸星封印关卡")
    if len(picked) != 1 or state.num(picked[0]) not in MIDS:
        return TaskResult(ID, BLOCKED, "诸星封印只能选择一个挑战券关卡，未执行")
    return run(ctx, ID, state.num(picked[0]), times)


def run(ctx: TaskContext, task_id: str, mid: int, times: int) -> TaskResult:
    if times == 0:
        return TaskResult(task_id, SKIPPED, "次数是 0，不执行")
    prior = dungeon.resume_done(ctx)
    witness = f"{mid}{RECHECK}"
    before = prior.pop(witness, None)
    if before is not None:  # 被顶号打断的那一场：按重新登录读到的券数判断付没付券
        owned, cfg = state.bag_count(ctx.info, PASS_ID), config(mid)
        if owned is None or isinstance(cfg, str):
            return TaskResult(task_id, BLOCKED, "被顶号时那一场付没付券确认不了（读不到诸星挑战券数量或每场要几张），未继续")
        paid = -((owned - before) // cfg[1]) if owned < before else 0  # 下一场跟着结算一起开的，可能付了两场
        prior[str(mid)] = prior.get(str(mid), 0) + paid
        ctx.log(f"被顶号时付了 {paid} 场的券（{before} → {owned} 张），记成打过，不重打" if paid else f"被顶号时那一场没有付券（仍是 {owned} 张），重打")
    ctx.progress.update({k: n for k, n in prior.items() if n})
    done = prior.get(str(mid), 0)
    if done >= times:
        return TaskResult(task_id, SUBMITTED, "暂停前已经完成设置的诸星封印挑战次数")
    gains, why, used, name = dungeon.Gains(), None, 0, str(mid)
    spent = ctx.session.spent  # 登录以后用掉的券记在这里（重新登录会清零）
    ready = None  # 跟着上一场结算开好的下一场，券已经付了：停止也打完再说
    while done < times and not why:
        if ready is None and (ctx.stopped or ctx.winding):
            return TaskResult(task_id, PAUSED, f"{name} 已完成 {done}/{times} 次；已停止并保存进度",
                              progress=dict(ctx.progress))
        cfg = config(mid)  # 每场重读：周更换表后入口或消耗可能变
        if isinstance(cfg, str):
            why = cfg
            break
        lv, cost, activity = cfg
        name = lv.name
        if ready is None:
            if why := _refused_now(ctx, mid, cost, activity):
                break
            spent[PASS_ID] += cost
        ctx.log(f"诸星封印·{name} {done}/{times}；本次使用诸星挑战券 {cost} 张")
        ctx.progress[witness] = int(_owned(ctx)) + cost  # 见证：这一场付券之前的券数
        follow = dungeon.Follow(lv.rooms[0] if done + 1 < times and not ctx.winding and dungeon.can_follow(ctx, lv)
                                and _refused(ctx, mid, cost, activity) is None else None)
        spent[PASS_ID] += cost * (follow.room is not None)
        settled = paid = 1
        try:
            dungeon.play(ctx, lv, gains, win=True, ready=ready, follow=follow)
        except UncertainOutcome as exc:
            raise UncertainOutcome(f"{name} 打了 {done}/{times} 次；{exc}") from exc
        except dungeon.Stop as exc:  # 进场后的异常不重试；跟着开好的下一场已经付了券，不捡东西打完它
            settled, paid, why = int(exc.settled), int(not exc.rejected), str(exc)
            if follow.opened is not None and not isinstance(follow.opened[1], Exception):
                paid += 1
                settled += dungeon.close_opened(ctx, lv, gains, follow.opened, counted=True) if exc.settled else 0
            spent[PASS_ID] -= cost * (1 + (follow.room is not None) - paid)  # 被拒的、没发出去的下一场没扣券
        ctx.progress.pop(witness, None)
        ready = follow.opened
        used += cost * paid
        if settled:
            done += settled
            ctx.progress[str(mid)] = done
    detail = f"{name} 打了 {done}/{times} 次，用掉挑战券 {used} 张{dungeon.gain_note(gains)}"
    if why:
        return TaskResult(task_id, BLOCKED, f"{detail}；{why}", progress=dict(ctx.progress))
    return TaskResult(task_id, SUBMITTED, detail, progress=dict(ctx.progress))
