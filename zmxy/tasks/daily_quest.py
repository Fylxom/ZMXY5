"""日常任务：接取精英关卡的日常任务（每天最多 5 个），打完领奖，并顺带补足今日万能强化石（4 个）。

规则：日常任务 = ``TaskType`` 里 label 2 的任务，``dungeonId`` 就是对应的精英关卡；状态 0 未接 / 1 进行中 / 2 可领 / 3 已领。
今日可接数 = min(5, VIP 的 ``dailyTaskAccNum``) - ``everyDaySetting.dailyQuestCnt``。

执行分两段（排序规则见 ``core.TaskSpec.prelude``）：
1. 前置步骤 ``accept``：在所有任务（含福禄寿）之前，接取“选关”里勾选的关卡的日常任务；
2. 本体 ``run``（位置不变）：刷新任务状态，只把勾选关卡中日常任务仍在进行中的关各打 1 次（从最新解锁的关往前；可领 / 已领不重打） → 重新进入角色后当场领取已完成的日常任务奖励
   （不留到所有任务做完以后，这一行直接出最终结果） → 今日万能强化石不到 4 个就把勾选的关照原顺序再打一遍，还不够再从第一关起往后补，每关合计至多 2 次。
今日已得数量以服务器 ``everyDaySetting.eliteSweep`` 为准，每次挑战后用响应里的最新值，响应没给时才用掉落里的万能强化石数量。
次数、免费翻牌的校验与精英关卡任务相同（``dungeon.run_level``）。对话框开关“只捡强化石”：地面掉落只拾取强化道具。
"""

from __future__ import annotations

from collections import Counter

from .. import dungeon, quest, state
from .. import protocol as p
from ..core import BLOCKED, SKIPPED, SUBMITTED, Choices, TaskContext, TaskResult, UncertainOutcome, is_bag_full, task
from ..logtext import fought, times
from .events import festival
from .rewards import dungeon_gate_open, dungeon_history, passed

ID = "daily_quest"
MAX_QUESTS = 5       # 每天最多接取几个
DAILY_LIMIT = 4      # 每天万能强化石目标
PER_LEVEL = 2        # 补强化石时每关最多打几次
STONE_ID = "101005001"  # 万能强化石
_LABEL = 2           # TaskType.label：日常任务
ACCEPTED, ACCEPT_FAILED = f"{ID}:accepted", f"{ID}:accept_failed"  # 前置步骤留给本体的 session.carry 键


def _tried_key(mid: int) -> str:
    """断点进度里“这关今天补强化石打了几次”的键（不是见证，不以 ?left 结尾）。"""
    return f"t{mid}"


def quest_of() -> dict[int, int]:
    """精英关卡 id → 对应的日常任务 id。"""
    out = {}
    for r in state.table_rows("TaskType"):
        mid, qid = state.num(r.get("dungeonId")), state.num(r.get("id"))
        if state.num(r.get("label")) == _LABEL and mid is not None and mid > 0 and qid is not None:
            out[mid] = qid
    return out


def unlocked(info) -> list[int] | None:
    """已解锁的精英关卡（按编号升序）：prevId 里每个前置关卡的通关记录 passNum > 0。读不到通关记录 → None。"""
    history = dungeon_history(info)
    if history is None:
        return None
    out = []
    for mid, _ in dungeon.catalog(dungeon.ELITE):
        prev = [state.num(x) for x in str((state.row("Dungeon", mid) or {}).get("prevId", "")).split(";")]
        if any(n is None or n <= 0 for n in prev):
            return None
        if all(passed(history, n) for n in prev):
            out.append(mid)
    return out


def can_accept(info, qid: int) -> bool:
    """客户端只展示已满足 TaskType.perDungeonId 通关条件的日常任务。"""
    return dungeon_gate_open(info, state.row("TaskType", qid))


def stones_today(info) -> int | None:
    daily = state.daily(info)
    if daily is None or "eliteSweep" not in daily:
        return None
    count = state.num(daily.get("eliteSweep"))
    return count if count is not None and count >= 0 else None


def chosen(ctx: TaskContext) -> list[int]:
    """勾选的精英关卡（保持勾选顺序，去重，最多 5 个）。"""
    known = {mid for mid, _ in dungeon.catalog(dungeon.ELITE)}
    out: list[int] = []
    for raw in ctx.options.get("levels") or []:
        mid = state.num(raw)
        if mid in known and mid not in out:
            out.append(mid)
    return out[:MAX_QUESTS]


def accept_left(info) -> int | None:
    """今日还能接几个；读不到已接数量 → None。"""
    used = state.used(info, "dailyQuestCnt")
    if used is None:
        return None
    vip = state.vip_level(info)
    row = state.row("VIP", vip) if vip is not None else None
    cap = state.num((row or {}).get("dailyTaskAccNum"))
    if cap is None or cap < 0:
        return None
    return max(0, min(MAX_QUESTS, cap) - used)


def accept(ctx: TaskContext) -> TaskResult | None:
    """前置步骤：接取勾选关卡的日常任务。返回 TaskResult = 中止本任务；None = 继续（说明留在 session.carry）。"""
    carry = ctx.session.carry
    for key in (ID, ACCEPTED, ACCEPT_FAILED):
        carry.pop(key, None)
    quests = {mid: qid for mid in chosen(ctx) if (qid := quest_of().get(mid))}
    if not quests:
        return None
    status = quest.status(ctx.info)
    if status is None:
        return TaskResult(ID, BLOCKED, "服务器未返回任务列表，无法确认哪些日常任务已接取，未接取")
    fresh_all = [qid for qid in quests.values() if status.get(qid, quest.FRESH) == quest.FRESH]
    fresh = [qid for qid in fresh_all if can_accept(ctx.info, qid)]
    left = accept_left(ctx.info) if fresh else 0
    if left is None:
        return TaskResult(ID, BLOCKED, "读不到今天能接几个日常任务（VIP 等级、接取上限、everyDaySetting），没有接")
    asked = [] if ctx.stopped else fresh[:left]
    try:
        replies = ctx.session.request_many(quest.R_ACCEPT, [{"qId": qid} for qid in asked])  # 互不相干，一起接
    except UncertainOutcome as exc:
        raise UncertainOutcome(f"接取日常任务：{len(asked)} 个一起接，不知道接到了哪些；{exc}") from exc
    got = [qid for qid, r in zip(asked, replies) if not isinstance(r, Exception)]
    failed = [f"{qid}({r})" for qid, r in zip(asked, replies) if isinstance(r, Exception)]
    note = f"接了 {len(got)} 个日常任务"
    if len(quests) - len(fresh_all):
        note += f"，{len(quests) - len(fresh_all)} 个今天已接过"
    if len(fresh) > left:
        note += f"，{len(fresh) - left} 个超出今日可接数量"
    if len(fresh_all) - len(fresh):
        note += f"，{len(fresh_all) - len(fresh)} 个未确认已通关前置精英关卡，未尝试接取"
    if failed:
        note += f"，接取被拒绝：{'、'.join(failed)}"
    carry[ID] = note
    carry[ACCEPTED] = str(len(got))
    carry[ACCEPT_FAILED] = "1" if failed else "0"
    return None


class _Run:
    """日常任务本体的一次执行：记着今日强化石数量、每关打了几次、已结算的关卡。"""

    def __init__(self, ctx: TaskContext, opened: list[int], count: int | None, quests: dict[int, int], note: str,
                 accepted: int = 0, accept_failed: bool = False, fresh: bool = True) -> None:
        self.ctx, self.opened, self.count, self.quests = ctx, opened, count, quests
        self.accepted = accepted
        self.accept_failed = accept_failed
        self.gains, self.tried, self.started = dungeon.Gains(), dict.fromkeys(opened, 0), 0
        # 补强化石“每关至多 2 次”是程序自己数的（服务器只记精英次数和今日强化石）：每次开打前先记进断点（t{关卡}，先占用），
        # 被顶号 / 背包满后接着做时从断点接着数，被打断的那一场也算一次（宁可少打，不让一关超过 2 次）
        done_before = dungeon.resume_done(ctx)
        self.prior = {mid: done_before.get(_tried_key(mid), 0) for mid in opened}
        self.fresh = fresh  # ctx.info 的背包是不是刚读的（开头重读过；领了日常奖励后就不是了）
        self.festival_stats, self.festival_items, festival_issue = festival.dungeon_bonuses(ctx, ID)
        self.parts: list[str] = []
        self.notes = [note] if note else []
        if festival_issue:
            self.notes.append(f"盛典关卡道具未执行：{festival_issue}")
        self.claimed, self.got, self.refused = "", 0, False  # 领取日常任务奖励的说明、领到几个、有没有被拒绝

    def result(self, status: str, why: str = "") -> TaskResult:
        head = [f"万能强化石 {self.count}/{DAILY_LIMIT}"] if self.count is not None else []
        settled = [fought(times(Counter(self.parts)))] if self.parts else []
        text = "；".join(x for x in (*settled, *head, self.claimed, why, *self.notes) if x)
        if self.refused or self.accept_failed:
            status = BLOCKED
        elif status == SKIPPED and (self.got or self.accepted):  # 副本没打成，但已有确认的接取或领奖
            status = SUBMITTED
        return TaskResult(ID, status, text)

    def commit_ready(self, ready: list[int], rewards: dungeon.Gains, failed: list[str]) -> bool:
        """奖励一起领（成长之路同一条请求，2026-12-23 账号1 存档1 实测过 3 项一起领）；返回 False = 用户停止，没有领。"""
        ctx = self.ctx
        if ctx.stopped:
            return False
        if not ready:
            return True
        self.fresh = False  # 奖励会进背包：之后要记关卡道具见证得先重新读
        try:
            replies = ctx.session.request_many(quest.R_COMMIT, [{"qId": qid} for qid in ready])
        except UncertainOutcome as exc:
            raise UncertainOutcome(f"{len(ready)} 个日常任务奖励一起领，不知道领到了哪些；{exc}") from exc
        good = [r for r in replies if not isinstance(r, Exception)]
        rewards.add(good, ctx.session.drain_pushes())
        self.got += len(good)
        failed += [f"{qid}({r})" for qid, r in zip(ready, replies) if isinstance(r, Exception)]
        return True

    def claim(self, expect: list[int]) -> None:
        """勾选的关打完就领已完成（状态 2）的日常任务奖励。expect：这次打过、应该已完成的任务。
        照客户端（TaskManager.updateTask）用服务器推送的任务记录判断，不重读；推送里没看到它们都完成，才读一次状态
        （顺带刷新今日强化石数量）。"""
        ctx = self.ctx
        ctx.session.drain_ready_pushes(quest.PUSHES)  # 已到的任务推送并进本地（不等）
        info = ctx.info
        status = quest.status(info)
        if status is None or any(status.get(q) not in (quest.READY, quest.DONE) for q in expect):
            try:
                info = ctx.refresh()
            except p.AllianceError as exc:
                self.notes.append(f"{exc}，未刷新强化石数量，未领取日常任务奖励")
                self.refused = True
                return
            fresh = stones_today(info)
            if fresh is not None:
                self.count = max(self.count or 0, fresh)
            status = quest.status(info)
        if status is None:
            self.claimed = "服务器未返回任务列表，无法确认日常任务状态，未领取奖励"
            self.refused = True
            return
        ready = [q for q in self.quests.values() if status.get(q) == quest.READY]
        rewards, failed = dungeon.Gains(), []
        tried = self.commit_ready(ready, rewards, failed)
        waiting = sum(1 for q in self.quests.values() if status.get(q) == quest.DOING)
        self.claimed = f"领了 {self.got} 个日常任务奖励{dungeon.gain_note(rewards)}"
        self.claimed += f"，{waiting} 个未完成" if waiting else ""
        self.claimed += f"，领取被拒绝：{'、'.join(failed)}" if failed else ""
        if ready and not tried:
            self.claimed += f"，用户停止，尚有 {len(ready)} 个奖励未领取"
        self.refused = bool(failed)

    def attempt(self, mid: int) -> tuple[int, str | None]:
        """打一次。返回 (已结算次数, 停止原因)。"""
        ctx, gains = self.ctx, self.gains
        if ctx.stopped:
            return 0, "已被用户停止"
        lv = dungeon.level(mid)
        if self.festival_items and not self.fresh:  # 关卡道具的见证要用刚读的背包数量
            try:
                ctx.refresh()
                self.fresh = True
            except p.AllianceError as exc:
                self.festival_items = []
                self.notes.append(f"盛典关卡道具未执行：刷新背包失败（{exc}）")
        before = gains.items[STONE_ID]
        played = self.prior[mid] + self.tried[mid]
        ctx.progress[_tried_key(mid)] = played + 1
        done, stop = dungeon.run_level(ctx, lv, 1, gains, battle_stats=self.festival_stats,
                                       battle_items=self.festival_items)
        ctx.progress[_tried_key(mid)] = played + done  # 有了结果：改成实际结算的次数（没开打的不算）
        if done:
            self.festival_stats, self.festival_items = {}, []  # 盛典目标只算在第一场
            self.tried[mid] += 1
            self.started += 1
            self.parts.append(lv.name)
            if self.count is not None:
                self.count = max(self.count, gains.elite_sweep or 0, min(DAILY_LIMIT, self.count + gains.items[STONE_ID] - before))
            elif gains.elite_sweep is not None:
                self.count = gains.elite_sweep
        elif not stop:  # 本关免费次数已用完
            self.tried[mid] = PER_LEVEL
        return done, f"{lv.name}：{stop}" if stop else None

    def finish(self, stop: str | None = None) -> TaskResult:
        if stop and stop.endswith("已被用户停止"):
            return self.result(SUBMITTED if self.started or self.got or self.accepted else SKIPPED, "已被用户停止")
        if stop:
            return self.result(BLOCKED, f"停在 {stop}")
        if not self.started and not self.got:
            if self.count is not None and self.count >= DAILY_LIMIT:
                return self.result(SKIPPED, "今天的强化石拿够了")
            return self.result(SKIPPED, "没有可用的精英免费次数")
        if self.count is None:
            return self.result(SUBMITTED, "读不到今天得了几个万能强化石（everyDaySetting.eliteSweep），没有补")
        return self.result(SUBMITTED, "今天的强化石拿够了" if self.count >= DAILY_LIMIT else "免费次数已用完")

    def top_up(self, mids: list[int]) -> TaskResult:
        """不够 4 个：勾选的关照原顺序再打一遍，还不够就从第一关起往后补；每关合计至多 2 次。"""
        for mid in (*mids, *self.opened):
            while self.count < DAILY_LIMIT and self.prior[mid] + self.tried[mid] < PER_LEVEL:
                done, stop = self.attempt(mid)
                if stop:
                    return self.finish(stop)
                if not done:
                    break
        return self.finish()

    def play(self, mids: list[int], pending: list[int], ready: list[int]) -> TaskResult:
        """先打已接取且尚未完成的日常任务（最新的先打），当场领奖，再补强化石。"""
        ctx = self.ctx
        if ctx.stopped:
            return self.finish("已被用户停止")
        stop = None
        for mid in pending:
            _, stop = self.attempt(mid)
            if stop:
                break
        # 中途停在某一关：前面打完的照领；用户停止 / 背包满不领
        if (pending or ready) and not (stop and (ctx.stopped or is_bag_full(stop))):
            self.claim([self.quests[m] for m in pending if self.tried[m]])
        if ctx.session.bag_full:
            return self.finish("背包已满，停止后续副本操作")
        if self.refused:
            return self.finish("日常任务领奖状态未确认，停止后续副本操作")
        if ctx.stopped:
            return self.finish("已被用户停止")
        if stop:
            return self.finish(stop)
        return self.finish() if self.count is None else self.top_up(mids)


def _latest(ctx: TaskContext, accepted: int) -> tuple[object, bool]:
    """任务开头用的角色信息，和它是不是刚重新读的。照客户端用本地的：接取的回复、onQuestFinish 推送、副本回复里的
    今日强化石会话都并进 ctx.info 了，不为看一眼进度重新登录。本地看不出刚接的任务在进行中，或缺任务列表 / 通关记录 / 强化石数量，才重读。
    通关记录和背包不跟着变：本次刚解锁的关下次再算；关卡道具要用背包时另外重读（fresh=False）。"""
    ctx.session.drain_ready_pushes(quest.PUSHES)  # 已到的任务推送并进本地（不等）
    info = ctx.info
    status = quest.status(info)
    known = sum(1 for m in chosen(ctx) if (status or {}).get(quest_of().get(m), quest.FRESH) != quest.FRESH)
    if status is None or known < accepted or stones_today(info) is None or not unlocked(info):
        return ctx.refresh(), True
    return info, False


# recheck：被顶号后重跑，每一步都先重新读服务器——接取看任务状态（已接的不是“未接”）和今日已接数 dailyQuestCnt；
# 打副本看任务状态（已完成的不重打）、今日强化石 eliteSweep、精英免费次数 dailyCount；领奖看任务状态（已领的不重领）。
# 被打断的那一场精英如果开了房没结算，次数可能已扣、任务和强化石没涨：重跑会再用一次免费次数去完成同一个目标，
# 不会超出服务器给的免费次数，也不会为已经拿到的东西再打。带盛典关卡道具的那一场照样按次数判断（道具价值低，用户定的）。
@task(ID, "日常任务", writes=dungeon.ROUTES[dungeon.ELITE] | {dungeon.R_USE_ITEM, quest.R_ACCEPT, quest.R_COMMIT}, prelude=accept, needs=(),  # 没选关也照打精英拿强化石
      recheck=True,
      choices=Choices(lambda: dungeon.catalog(dungeon.ELITE), "关", toggles=(("stones_only", "只捡强化石"),), limit=MAX_QUESTS))
def run(ctx: TaskContext) -> TaskResult:
    carry = ctx.session.carry
    note = carry.pop(ID, "")
    accepted = max(0, state.num(carry.pop(ACCEPTED, "0")) or 0)
    accept_failed = carry.pop(ACCEPT_FAILED, "0") == "1"

    def early(status: str, detail: str) -> TaskResult:
        if accept_failed:
            status = BLOCKED
        return TaskResult(ID, status, f"{note}；{detail}" if note else detail)

    try:
        info, fresh = _latest(ctx, accepted)
    except p.AllianceError as exc:
        return early(BLOCKED, f"刷新角色状态失败，未开始日常副本或领奖：{exc}")
    opened = unlocked(info)
    if opened is None:
        return early(BLOCKED, "服务器未返回副本通关记录，无法确认已解锁的精英关卡，未创建副本")
    if not opened:
        return early(SKIPPED, "尚未解锁精英副本")
    count = stones_today(info)
    picked = chosen(ctx)
    mids = [m for m in reversed(opened) if m in picked]  # 勾选的关从最新解锁的往前打，不按勾选顺序
    quests = {m: q for m in mids if (q := quest_of().get(m))}
    status = quest.status(info)
    if quests and status is None:
        return early(BLOCKED, "服务器未返回任务列表，无法确认哪些日常任务未完成，未创建副本")
    status = status or {}
    pending = [m for m, q in quests.items() if status.get(q) == quest.DOING]
    ready = [q for q in quests.values() if status.get(q) == quest.READY]
    if not pending and not ready and count is None:
        return early(BLOCKED, "读不到今天得了几个万能强化石（everyDaySetting.eliteSweep），未创建副本")
    if not mids and count >= DAILY_LIMIT:
        return early(SKIPPED, f"今日已获得 {count}/{DAILY_LIMIT} 个万能强化石，已达上限")

    job = _Run(ctx, opened, count, quests, note, accepted, accept_failed, fresh)
    completed = sum(status.get(q) in (quest.READY, quest.DONE) for q in quests.values())
    if completed:
        job.notes.append(f"{completed} 个日常任务已完成")
    try:
        return job.play(mids, pending, ready)
    except UncertainOutcome as exc:
        raise UncertainOutcome(f"{job.result(SUBMITTED).detail}；{exc}") from exc
