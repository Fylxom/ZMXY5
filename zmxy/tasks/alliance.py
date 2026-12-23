"""联盟贡献：灵魂贡献 devoteId=1，每日 1 次。贡献完顺带应战联盟Boss（用户 2026-12-15）。

联盟Boss应战（客户端 v4850 UnionBossProxy.apply / UnionBossModule / ToolTopEffect 红点）：``applyBossCopy {}``，不花东西
（花点券补齐人数的 ``applyBossCopyWithTicket`` 从不发）。能应战 = 盟主发起了挑战、在等人应战（进角信息 ``league.bossCopyStatus == -1``）
且这个角色本周还没应战（``everyWeekSetting.leagueBossCopyCnt == 0``），周日不行（客户端：九灵元圣还在疗伤）。
读不到这两个字段就不应战（结果里写明），不影响贡献。

被顶号打断（recheck）：继续时重新进角读今日贡献次数，被打断的那次算了就是“今日已完成”，不会再贡献一次。"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
import time

from .. import protocol as p, servertime, state
from ..core import BLOCKED, SKIPPED, SUBMITTED, TaskContext, TaskResult, task

ID = "alliance"
R_APPLY = "scene.leagueHandler.applyBossCopy"
READY_SECOND = 15 * 60 + 30  # 服务器 00:15 后再留 30 秒结算缓冲
SPARE = 10  # 灵魂有贡献一次的这么多倍才用登录时读的余额（前面的任务可能花过）
SETTLEMENT_WAIT = 30
SETTLEMENT_LIMIT = 5 * 60


def _settling(exc: p.AllianceError) -> bool:
    return "联盟数据处理中" in str(exc)


def _clock(now: int) -> tuple[datetime, str]:
    server, local = datetime.fromtimestamp(now, servertime.CN), datetime.now(servertime.CN)
    return server, f"服务器 {server:%H:%M:%S}，本地 {local:%H:%M:%S}，服务器－本地 {now - int(local.timestamp()):+d} 秒"


def _wait(ctx: TaskContext, seconds: float, detail: str) -> TaskResult | None:
    ctx.log(detail)
    if ctx.sleep(seconds) and not ctx.stopped and not ctx.winding:
        return None
    stopped = ctx.stopped or ctx.winding
    return TaskResult(ID, SKIPPED if stopped else BLOCKED,
                      "等待期间用户停止，未再次提交" if stopped else "等待期间连接中断，未再次提交")


def _league_and_count(ctx: TaskContext):
    league = state.league(ctx.info)
    if league is None or not state.league_id(league):
        return None, None
    devote = ctx.config.devote_id
    count = state.league_daily_count(league, devote)
    if count is not None:
        return league, count
    # 进角响应不带次数时，客户端会先刷新联盟详情；依次尝试几种请求体
    lid = state.league_id(league)
    for body in ({"leagueId": lid}, {"id": lid}, {}):
        try:
            refreshed = state.league(ctx.request(p.ROUTE_LEAGUE_INFO, body))
        except p.AllianceError as exc:
            if _settling(exc):
                raise  # 明确处于结算期时先等待，不连续换三种请求体查询
            continue
        if refreshed is None:
            continue
        count = state.league_daily_count(refreshed, devote)
        if count is not None:
            return refreshed, count
    return league, None


def _login_state_is_fresh(ctx: TaskContext) -> bool:
    """登录时读的还能不能用：今天结算完以后才登录的、灵魂宽裕。贡献次数和应战只有本任务会改，另由 reread_if_sent 看。"""
    now, spirit = ctx.now, state.spirit(ctx.info)
    return (now is not None and now - ctx.session.online_seconds >= _ready_at(now)
            and spirit is not None and spirit >= ctx.config.spirit_cost * SPARE)


def _ready_at(now: int) -> float:
    """now 那天的联盟结算什么时候算完（服务器时间，秒）。"""
    return _clock(now)[0].replace(hour=0, minute=0, second=0, microsecond=0).timestamp() + READY_SECOND


def _contribute(ctx: TaskContext, refreshed_day: datetime) -> TaskResult | None:
    cfg = ctx.config
    league, count = _league_and_count(ctx)
    now = ctx.now
    if now is None:
        return TaskResult(ID, BLOCKED, "服务器未返回时间，未提交")
    if datetime.fromtimestamp(now, servertime.CN).date() != refreshed_day.date():
        return None  # 查询期间跨了服务器午夜：重新取当天快照并等待结算
    if league is None:
        return TaskResult(ID, SKIPPED, "当前角色没有联盟")
    if count is None:
        return TaskResult(ID, BLOCKED, "服务器未返回今日贡献次数，未提交")  # 读不到不等于 0
    if count >= cfg.daily_limit:
        return TaskResult(ID, SKIPPED, f"今日已完成（{count}/{cfg.daily_limit}）")
    spirit = state.spirit(ctx.info)
    if spirit is None:
        return TaskResult(ID, BLOCKED, "服务器未返回灵魂余额，未提交")
    if spirit < cfg.spirit_cost:
        return TaskResult(ID, SKIPPED, f"灵魂不足（{spirit:g}/{cfg.spirit_cost}）")

    if ctx.stopped or ctx.winding:
        return TaskResult(ID, SKIPPED, "用户停止，未提交")
    resp = ctx.request(p.ROUTE_DEVOTE, {"devoteId": cfg.devote_id, "password": cfg.second_password})
    updated = resp.get("self")
    if isinstance(updated, dict) and isinstance(updated.get("league"), dict):
        updated = updated["league"]
    new_count = state.league_daily_count(updated, cfg.devote_id) if isinstance(updated, dict) else None
    if new_count is None:
        return TaskResult(ID, SUBMITTED, "已贡献")
    if new_count <= count:
        return TaskResult(ID, BLOCKED, "服务器返回成功但次数未增加，请核对")
    return TaskResult(ID, SUBMITTED, f"已贡献，今日 {new_count}/{cfg.daily_limit}")


def _boss_apply(ctx: TaskContext) -> tuple[str, bool]:
    """能应战联盟Boss就应战一次。返回 (结果说明，空 = 没什么可说的；有没有被拒绝)。"""
    league, weekly = state.league(ctx.info), state.weekly(ctx.info)
    if league is None or not state.league_id(league) or ctx.stopped or ctx.winding:
        return "", False
    status = state.num(league.get("bossCopyStatus"))
    applied = state.num(weekly.get("leagueBossCopyCnt", 0)) if isinstance(weekly, dict) else None
    if status is None or applied is None or applied < 0:
        return "联盟Boss：读不到应战状态，没有应战", False
    if status != -1 or applied > 0:
        return "", False  # 没发起挑战、已开打，或本周已应战
    now = ctx.now
    if now is None or datetime.fromtimestamp(now, servertime.CN).weekday() == 6:
        return "", False
    try:
        reply = ctx.request(R_APPLY, {})
    except p.AllianceError as exc:
        return f"联盟Boss应战被拒绝：{exc}", True
    week = reply.get("everyWeekSetting") if isinstance(reply, dict) else None
    if isinstance(week, dict) and isinstance(ctx.info, dict):
        ctx.info.setdefault("everyWeekSetting", {}).update(week)
    # 应战回复带整个联盟对象（客户端 applyBack → UnionManager.initMyUnion），里面有开打时间：顺带交给定时页的联盟Boss
    # （进角信息里没有这个时间；用户 2026-12-19 定在这时候看，不另发请求）
    from .. import unionplan
    start = unionplan.start_of(reply)
    unionplan.report(ctx.session.config.username, ctx.session.slot, start)
    ctx.log(f"联盟Boss已应战；开打时间 {start or '回复里没有'}")
    return "联盟Boss已应战", False


@task(ID, "联盟贡献", reads={p.ROUTE_LEAGUE_INFO}, writes={p.ROUTE_DEVOTE, R_APPLY}, account_wide=True,
      defer_until=(0, 15), recheck=True)
def run(ctx: TaskContext) -> TaskResult:
    if ctx.config.devote_id != 1:
        return TaskResult(ID, BLOCKED, "只做花灵魂的联盟贡献（devoteId=1）")
    deadline = None
    clock = ""
    first = True
    while True:
        if ctx.stopped or ctx.winding:
            return TaskResult(ID, SKIPPED, "用户停止，未提交")
        if deadline is not None and time.monotonic() >= deadline:
            return TaskResult(ID, BLOCKED, f"联盟数据持续处理中，已等待 5 分钟，本次未完成；{clock}")
        try:
            if first and _login_state_is_fresh(ctx):
                ctx.reread_if_sent(p.ROUTE_DEVOTE, R_APPLY)
            else:
                ctx.refresh()  # 等待及明确拒绝后重新读取今日次数、余额，不能沿用旧快照
            first = False
            now = ctx.now
            if now is None:
                return TaskResult(ID, BLOCKED, "服务器未返回时间，无法确认联盟结算已结束，未提交")
            server, clock = _clock(now)
            ready = _ready_at(now)
            if now < ready:
                interrupted = _wait(ctx, ready - now, f"{clock}；等待服务器 00:15:30 后再贡献")
                if interrupted is not None:
                    return interrupted
                continue
            ctx.log(f"联盟贡献时间核对：{clock}")
            result = _contribute(ctx, server)
            if result is None:
                continue
            note, refused = _boss_apply(ctx)
            if note:
                status = BLOCKED if refused else SUBMITTED if result.status == SKIPPED and note == "联盟Boss已应战" else result.status
                result = replace(result, status=status, detail=f"{result.detail}；{note}")
            return replace(result, detail=f"{result.detail}；{clock}")
        except p.AllianceError as exc:
            if not _settling(exc):
                raise
            # 写请求的传输异常是 UncertainOutcome，不会进入此分支；只处理服务器明确的结算拒绝。
            if deadline is None:
                deadline = time.monotonic() + SETTLEMENT_LIMIT
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                continue
            seconds = min(SETTLEMENT_WAIT, remaining)
            interrupted = _wait(ctx, seconds, f"联盟数据仍在结算，{seconds:g} 秒后刷新今日次数再判断；{clock}")
            if interrupted is not None:
                return interrupted
