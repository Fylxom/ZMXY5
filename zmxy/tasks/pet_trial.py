"""灵宠试炼：自动打完服务器当前周天里还没通关的关（和旧版一样固定一遍，没有次数设置）。

进度全部来自服务器 ``petDungeonSetting``（当前周天 ``layerId`` + ``dungeonHistory`` 里今日已通关的关）；
关卡表是 ``PetChallengDungeon`` / ``PetChallengeLayer``。每关：``beginChallengeDungeon {petDungeonId}`` →
创建副本（真正的战斗 mid 是表里的 dungeonId，不是 petDungeonId）→ 拾取 → 结算 → ``endChallengeDugeon {win:1}``，
确认这一关已记为通关才继续下一关：照客户端（PetTowerManager.updatePetDungeonSetting）看结算回复里带的新 petDungeonSetting，
回复里没有或看不出通关，才重新登录读一次（每次约 1 秒，原来每关都读，一遍 12 秒里大半花在这上面）。
连接能一起发时，结算后面跟着发过关、下一关的开打和开房：2026-12-23 账号1 存档1 打了一遍 6 关，每关 0.50 秒 → 0.18 秒，
奖励和重新登录读到的通关记录全部对上。万一这一关没确认通关，已经开了的下一关按失败退出来，不往下打。
6 关全通后只用**免费**重置（``resetNumber - everyDaySetting.petDungeonResetCnt``）；次数读不到或已用完就停，
绝不发会花 400 点券的重置。没有任何界面选项：周天取服务器当前周天，次数固定 1 遍。
被顶号打断（recheck）：重跑按重新登录的 ``dungeonHistory`` 只打没记通关的关；重置前按最新的登录信息核对免费次数，
消费保护（free_then_paid）也拦着付费重置，所以被打断的重置生效了不会再重置一次。关卡本身不花东西。
"""

from __future__ import annotations

from collections.abc import Callable
from itertools import zip_longest

from .. import dungeon, guard, protocol as p, state
from ..core import BLOCKED, SKIPPED, SUBMITTED, TaskContext, TaskResult, UncertainOutcome, task

ID = "pet_trial"
R_BEGIN = "scene.petHandler.beginChallengeDungeon"
R_END = "scene.petHandler.endChallengeDugeon"  # 服务器路由名就是这样拼的
R_RESET = "scene.petHandler.resetPetChallengeDungeon"
TIMES = 1  # 一遍：当前周天剩下的关；6 关今日已全通时用一次免费重置再打一遍（旧版固定 1）


def progress(info) -> tuple[int, list[dict], set[int]] | str:
    """(当前周天, 该周天 6 关的表记录, 今日已通关的 petDungeonId)；读不到返回原因。"""
    setting = state.section(info, "petDungeonSetting")
    layer_id = state.num(setting.get("layerId")) if setting else None
    history = setting.get("dungeonHistory") if setting else None
    if layer_id is None or layer_id <= 0 or history is None:
        return "读不到现在是第几周天、打到哪一关（petDungeonSetting）"
    layer = state.row("PetChallengeLayer", layer_id)
    start, end = (state.num(layer.get(k)) for k in ("startId", "passId")) if layer else (None, None)
    configs = [state.row("PetChallengDungeon", i) for i in range(start, end + 1)] if start is not None and end is not None else []
    if len(configs) != 6 or any(c is None or state.num(c.get("layerId")) != layer_id or (state.num(c.get("dungeonId")) or 0) <= 0 for c in configs):
        return f"本地没有灵宠试炼第 {layer_id} 周天完整的 6 关配置"
    rows = history.items() if isinstance(history, dict) else [(r.get("id"), r) for r in history if isinstance(r, dict)]
    done = set()
    for key, child in rows:
        count = state.num(next((child[k] for k in ("dailyCnt", "dailyCount", "count") if isinstance(child, dict) and k in child), child))
        if (i := state.num(key)) and i > 0 and count and count > 0:
            done.add(i)
    return layer_id, [dict(c) for c in configs], done


def free_resets(info, body) -> int | None:
    """给消费保护（guard.free_then_paid）的读法：今天还剩几次免费重置；读不出、或请求的不是当前周天的起点 = None。"""
    got = progress(info)
    if isinstance(got, str):
        return None
    layer = state.row("PetChallengeLayer", got[0]) or {}
    cap, used = state.num(layer.get("resetNumber")), state.used(info, "petDungeonResetCnt")
    if cap is None or cap < 0 or used is None or used < 0:
        return None
    if not isinstance(body, dict) or state.num(body.get("petDungeonId")) != state.num(layer.get("startId")):
        return None
    return cap - used


guard.free_then_paid(R_RESET, free_resets)


class _Trial:
    """一次灵宠试炼：攒着通关数、收获和免费重置的状态，任何一步停下都用 ``result`` 出结果。"""

    def __init__(self, ctx: TaskContext) -> None:
        self.ctx = ctx
        self.stages, self.gains, self.label = 0, dungeon.Gains(), ""
        self.reset_submitted = self.reset_confirmed = False
        self.ready: tuple[object, dungeon.Opened] | None = None  # 跟着上一关一起开好的下一关：(开打的回复, 开好的房间)

    def result(self, status: str, why: str = "") -> TaskResult:
        text = f"{self.label}通关 {self.stages} 关" if self.label else f"通关 {self.stages} 关"
        if self.reset_submitted:
            text += "；用了今天的免费重置" if self.reset_confirmed else "；免费重置请求已发送，结果未确认"
        text += dungeon.gain_note(self.gains)
        if status == SKIPPED and self.reset_submitted:
            status = SUBMITTED
        return TaskResult(ID, status if self.stages or self.reset_submitted or status != SUBMITTED else SKIPPED,
                          f"{text}；{why}" if why else text)

    def confirmed(self, reply, done: Callable[[tuple], bool]) -> tuple[int, list[dict], set[int]] | str:
        """结算 / 重置后的进度：回复里带着、并且看得出这一步做成了就用它；否则重新登录读服务器的（读失败抛 AllianceError）。"""
        got = progress(reply)
        if not isinstance(got, str) and done(got):
            return got
        self.leave_next()
        return progress(self.ctx.refresh())

    def leave_next(self) -> None:
        """下一关已经一起开了但先不打：退出来。"""
        if self.ready is not None:
            opened, self.ready = self.ready[1], None
            dungeon.leave(self.ctx, opened, self.gains)

    def free_reset(self, layer_id: int) -> list[dict] | TaskResult:
        """6 关全通：只用免费重置回到起点。返回重置后要打的关；不能重置返回 TaskResult。"""
        ctx = self.ctx
        layer = state.row("PetChallengeLayer", layer_id)
        # EveryDaySetting.petDungeonResetCnt 默认 0，setData 仅覆盖已返回的键。
        # 容器缺失或显式值损坏仍为未知，不允许进入可能扣点券的重置分支。
        used = state.used(ctx.info, "petDungeonResetCnt")
        cap = state.num(layer.get("resetNumber"))
        if used is None or used < 0 or cap is None or cap < 0:
            return self.result(BLOCKED, "6 关已全通，但无法确认免费重置次数，未重置（避免花 400 点券）")
        if cap - used <= 0:
            return self.result(SUBMITTED if self.stages else SKIPPED, "6 关已全通，今日免费重置已用完")
        # 重置次数和通关记录只有本任务会改：这次登录里打过、重置过就重新读，没有就用登录时读的（消费保护 free_then_paid 另外再核一遍）。
        try:
            fresh = progress(ctx.reread_if_sent(R_BEGIN, R_END, R_RESET))
        except p.AllianceError as exc:
            return self.result(BLOCKED, f"免费重置前刷新失败：{exc}，未重置")
        if (isinstance(fresh, str) or fresh[0] != layer_id
                or any(c["id"] not in fresh[2] for c in fresh[1])):
            return self.result(BLOCKED, "免费重置前周天或通关记录发生变化，未重置")
        used = state.used(ctx.info, "petDungeonResetCnt")
        if used is None:
            return self.result(BLOCKED, "免费重置前无法确认最新次数，未重置（避免花 400 点券）")
        if used >= cap:
            return self.result(SKIPPED, "6 关已全通，今日免费重置已用完")
        if ctx.stopped:
            return self.result(BLOCKED if self.stages else SKIPPED, "用户停止，未重置")
        try:
            reply = ctx.request(R_RESET, {"petDungeonId": state.num(layer.get("startId"))})
        except p.AllianceError as exc:
            return self.result(BLOCKED, f"免费重置失败：{exc}，未继续挑战")
        self.reset_submitted = True
        try:
            after = self.confirmed(reply, lambda got: got[0] == layer_id and not got[2])
        except p.AllianceError as exc:
            return self.result(BLOCKED, f"免费重置请求已发送，但刷新角色状态失败：{exc}，未继续挑战")
        if isinstance(after, str) or all(c["id"] in after[2] for c in after[1]):
            return self.result(BLOCKED, "重置后没有确认回到起点，未继续挑战")
        self.reset_confirmed = True
        return [c for c in after[1] if c["id"] not in after[2]]

    def fight(self, config: dict, name: str, upcoming: dict | None) -> tuple[object, dungeon.Stop | None]:
        """打一关、报过关；upcoming（下一关）能一起开就一起开，记在 ready。返回 (过关的回复, 已经结算但要停下的原因)。"""
        ctx, end = self.ctx, (R_END, {"win": 1})
        begun, opened = self.ready or (None, None)
        if isinstance(begun, Exception):
            raise begun
        if opened is None:
            ctx.request(R_BEGIN, {"petDungeonId": config["id"]})
        self.ready, stop = None, None
        follow = (dungeon.Follow(sends=(end,)) if upcoming is None else
                  dungeon.Follow(upcoming["dungeonId"], (end, (R_BEGIN, {"petDungeonId": upcoming["id"]}))))
        try:
            dungeon.play(ctx, dungeon.Level(config["dungeonId"], "pet", name, (config["dungeonId"],)), self.gains, ready=opened, follow=follow)
        except dungeon.Stop as exc:
            if not (exc.settled and follow.replies):
                raise
            stop = exc  # 背包满，但结算和过关已经一起发了：照样看这一关过没过
        if not follow.replies:
            reply = ctx.request(*end)
            self.gains.add(reply, ctx.session.drain_pushes())
            return reply, stop
        if follow.opened is not None:
            self.ready = follow.replies[1], follow.opened
        if isinstance(follow.replies[0], Exception):
            raise follow.replies[0]
        return follow.replies[0], stop

    def clear(self, config: dict, upcoming: dict | None = None) -> TaskResult | None:
        """打一关并确认记为通关；打不下去返回 TaskResult。"""
        ctx = self.ctx
        name, pet_id = config.get("name") or f"第 {config['id']} 关", config["id"]
        ctx.log(f"灵宠试炼 第 {TIMES}/{TIMES} 遍 · {name}")
        if ctx.stopped or getattr(ctx.session, "background", None) is not None:
            upcoming = None  # 要停了；或者竞技场、斗宠要在两关之间穿插着打：不提前开下一关
        try:
            reply, stop = self.fight(config, name, upcoming)
            after = self.confirmed(reply, lambda got: pet_id in got[2])
        except (dungeon.Stop, p.AllianceError) as exc:
            self.leave_next()
            return self.result(BLOCKED, f"{name} 未完成：{exc}；未继续下一关")
        if isinstance(after, str) or pet_id not in after[2]:
            return self.result(BLOCKED, f"{name} 结算后没有确认通关，未继续下一关")
        self.stages += 1
        if stop is not None:
            self.leave_next()
            return self.result(BLOCKED, f"{name} 已通关；{stop}")
        return None

    def play(self) -> TaskResult:
        now = progress(self.ctx.info)
        if isinstance(now, str):
            return self.result(BLOCKED, f"{now}，没有挑战")
        layer_id, configs, done = now
        self.label = f"第 {layer_id} 周天"
        pending = [c for c in configs if c["id"] not in done]
        if not pending:
            pending = self.free_reset(layer_id)
            if isinstance(pending, TaskResult):
                return pending
        for config, upcoming in zip_longest(pending, pending[1:]):
            if self.ctx.stopped and self.ready is None:  # 下一关已经开了就打完再停
                return self.result(BLOCKED if self.stages or self.reset_submitted else SKIPPED, "已被用户停止")
            if stop := self.clear(config, upcoming):
                return stop
        return self.result(SUBMITTED)


@task(ID, "灵宠试炼", writes={R_BEGIN, R_END, R_RESET} | dungeon.ROUTES[dungeon.QUICK], recheck=True)
def run(ctx: TaskContext) -> TaskResult:
    trial = _Trial(ctx)
    try:
        return trial.play()
    except UncertainOutcome as exc:
        prefix = f"灵宠试炼已通关 {trial.stages} 关"
        if trial.reset_submitted:
            prefix += "；免费重置请求已发送，结果未确认"
        raise UncertainOutcome(f"{prefix}；{exc}") from exc
