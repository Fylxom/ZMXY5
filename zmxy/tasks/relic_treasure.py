"""遗迹寻宝（活动页）：领每日寻宝任务换藏宝图残页，用残页把寻宝图上的点一个个走完，全部通关后可选继续用残页寻宝。

对照客户端 ``modules/relicTreasure``（RelicTreasureProxy / RelicTreasureModule / RT*Mediator）和 MissonCompleteCmd：

* 档期：``Activity`` 里 ``posName`` 以 ``relicTreasure`` 结尾、当前在档期内的那一行（同 FunctionOpen ``relicTreasure``）。
* 状态：进角信息 ``relicTreasure = {curId, progress: {点 id: {win, rewardCnt}}}``。点（``RelicTreasure`` 表）解锁规则同
  ``updateBtn``：``prevId == 0``，或已有记录，或在某个有记录的点的 ``nextId`` 里。
* 每个点消耗 ``count`` 个藏宝图残页（``RelicTreasure.subType``）：
  - 普通点（事件 5～9）：``beginRelicTreasure {id}`` → ``endRelicTreasure {win:1}``（RTPropMediator 收到事件就直接结束）。
  - 答题（事件 2）：begin → ``endRelicTreasure {win}``。题目是客户端自己随机挑的，题库 ``answer`` 第 1 项是正确答案，
    点它发的就是 ``win:1``（RTGuessView）。
  - 战斗（事件 1 / 3 / 4，``RelicEvent.dungeonId``）：begin → ``createSinglePlayerCopy {mid, costGem:0, rnd}`` →
    （客户端打关卡）→ ``endRelicTreasure {win:1}``，不发 finishSingleCopy（MissonCompleteCmd 遇到遗迹关卡直接走这条）。
    不在本地打，建完副本直接交胜利。开始了的点用户点停止也先交完。
* 不等：请求之间不加间隔、不模仿真人耗时（用户 2026-12-04：没明确要求等的都不等）；只有服务器明确拒绝“请勿频繁请求”
  （= 没执行）时隔 ``BUSY_WAIT`` 秒重发，最多 ``RETRIES`` 次。
  - 一次性的点（``receiveNum`` 1）领过就算通关；普通点（-1）有记录就算走过。
* 顺序（用户 2026-12-15 定）：先沿主路一直走到最后一关（消耗最多的点，现为牛金牛 24），再按 id 顺序走支路、打支路尽头的
  精英（支路2 → 支路4 → 支路3）；残页不够下一个点就停，留着下次接着走，不拿去走别的点。
* 全部通关后（说明“全部通关后可任意选取普通寻宝点消耗残页进行寻宝”）：一律用剩下的残页在普通点继续寻宝（每次随机得一个道具），
  直到不够一次（用户 2026-12-05：都是用完残页，不要选择）。
* 每日寻宝任务（``RelicTask``，本期 activityId）：info.quest 里 status==2 的 ``commitQuest {qId}``（RelicTreasureMediator 直接 commit，
  不用接取）。任务条件（神兽森林、福星、精英、天树王）由别的任务去打，所以本任务排在后面（``last``），寻宝前后各领一遍。

被顶号打断（recheck + 见证）：
* 领任务、选下一个点都按重新登录读到的任务状态 / 寻宝进度 / 残页数来，领过的不会再领。
* 每个点 ``beginRelicTreasure`` 一开始就扣残页，之后客户端只能从头再开（再扣一次），服务器也不给“开了一半”的状态。
  所以开始前在断点里记下“开始前的残页数 + 1”（``W_PAGES``）和这个点（``W_POINT``），走完（或被明确拒绝）就撤掉。
  继续时先用重新登录读到的残页数对比（领任务之前）：
  - 没少 = 那次没开始，照常寻宝；
  - 正好少了这个点的消耗 = 已经开始了：一次性的点（精英、牛金牛，``receiveNum`` ≥ 1）服务器上还没通关的话，
    接着打（客户端也只能从头再开，要再扣一次残页；用户定的）；普通点（客户端有记录就算走过、之后的点照样解锁）按走过算，接着用剩下的残页；
  - 别的数（中途别处得到 / 用掉了残页）或读不到 = 判断不了，阻止，不寻宝。
"""

from __future__ import annotations

import random
from collections.abc import Mapping
from typing import Any

from .. import dungeon, localbag, protocol as p, quest, state
from ..core import BLOCKED, SKIPPED, SUBMITTED, TaskContext, TaskResult, UncertainOutcome, task
from ..taskdef import RECHECK
from .rewards import record

ID = "relic_treasure"
W_PAGES, W_POINT = f"page{RECHECK}", "point"  # 断点见证：开始这个点之前的残页数 + 1（见证值必须是正整数）、这个点的 id
R_BEGIN = "scene.activityHandler.beginRelicTreasure"
R_END = "scene.activityHandler.endRelicTreasure"
POS = "relicTreasure"
GUESS, FIGHTS = 2, frozenset((1, 3, 4))  # RelicTreasure.eventId
BUSY, BUSY_WAIT, RETRIES = "频繁", 5.0, 3  # 被拒“请勿频繁请求”：没执行，隔几秒重发
MAX_STEPS = 200  # 一次执行最多寻宝几次，只防死循环


def send(ctx: TaskContext, route: str, body: dict) -> dict:
    """直接发；只有明确被拒“频繁”（没执行）才隔一会儿重发。"""
    for attempt in range(RETRIES + 1):
        try:
            return ctx.request(route, body)
        except p.AllianceError as exc:
            if BUSY not in str(exc) or attempt == RETRIES:
                raise
            ctx.log(f"  服务器拒绝：{exc}（没有执行），{BUSY_WAIT:g} 秒后重发")
            if not ctx.sleep(BUSY_WAIT, background=False) and not ctx.stopped:
                raise UncertainOutcome(f"等待重发时连接中断，{route} 没有发出，请登录游戏核对") from exc
    raise AssertionError("unreachable")


def activity_id(now: int | None) -> int | None:
    """当前档期内的遗迹寻宝活动 id。"""
    for row in state.table_rows("Activity"):
        aid = state.num(row.get("id"))
        if aid is not None and str(row.get("posName") or "").split(";")[-1] == POS and state.activity_open(aid, now):
            return aid
    return None


def is_open(now: int | None) -> bool:
    return activity_id(now) is not None


def points() -> dict[int, Mapping[str, Any]]:
    return {i: r for r in state.table_rows("RelicTreasure") if (i := state.num(r.get("id"))) is not None}


def item_id() -> int | None:
    return next((state.num(r.get("subType")) for r in points().values()), None)


def _progress(info: Mapping[str, Any]) -> dict[int, Mapping[str, Any]] | None:
    relic = state.section(info, "relicTreasure")
    raw = relic.get("progress") if isinstance(relic, Mapping) else None
    if raw is None and isinstance(relic, Mapping):
        raw = {}  # 一个点都没走过
    if not isinstance(raw, Mapping):
        return None
    return {i: (v if isinstance(v, Mapping) else {}) for k, v in raw.items() if (i := state.num(k)) is not None}


def _done(row: Mapping[str, Any], rec: Mapping[str, Any] | None) -> bool:
    if rec is None:
        return False
    limit = state.num(row.get("receiveNum"))
    return limit is None or limit < 0 or (state.num(rec.get("rewardCnt")) or 0) >= limit


def unlocked(rows: Mapping[int, Mapping[str, Any]], progress: Mapping[int, Any]) -> set[int]:
    """客户端 updateBtn 的解锁规则。"""
    out = {i for i, r in rows.items() if state.num(r.get("prevId")) == 0 or i in progress}
    for i in progress:
        out.update(n for part in str((rows.get(i) or {}).get("nextId") or "").split(";") if (n := state.num(part)) in rows)
    return out


def boss_path(rows: Mapping[int, Mapping[str, Any]]) -> set[int]:
    """最后一关（消耗最多的点，同价取 id 大的；现为主路噩梦·牛金牛）和通到它的整条路（顺着 prevId 往回找）。"""
    if not rows:
        return set()
    cur: int | None = max(rows, key=lambda i: (state.num(rows[i].get("count")) or 0, i))
    out: set[int] = set()
    while cur in rows and cur not in out:
        out.add(cur)
        cur = state.num(rows[cur].get("prevId"))
    return out


def next_point(rows: Mapping[int, Mapping[str, Any]], progress: Mapping[int, Any]) -> int | None:
    """下一个要走的点：已解锁、没通关的里面，先走通到最后一关那条路上的，其余按 id（支路依次走到精英）。全部通关 = None。"""
    todo = [i for i in unlocked(rows, progress) if not _done(rows[i], progress.get(i))]
    main = boss_path(rows)
    return min(todo, key=lambda i: (i not in main, i), default=None)


def all_cleared(rows: Mapping[int, Mapping[str, Any]], progress: Mapping[int, Any]) -> bool:
    return all(_done(r, progress.get(i)) for i, r in rows.items())


def _event(row: Mapping[str, Any]) -> int | None:
    parts = str(row.get("eventId") or "").split(";")
    return state.num(parts[0]) if len(parts) == 1 else None  # 多个事件 = 普通点（服务器随机）


def ready_tasks(info: Mapping[str, Any], aid: int) -> dict[int, str] | None:
    status = quest.status(info)
    if status is None:
        return None
    return {int(r["id"]): str(r.get("describe") or r.get("name") or r["id"]) for r in state.table_rows("RelicTask")
            if state.num(r.get("activityId")) == aid and status.get(state.num(r.get("id"))) == quest.READY}


class _Run:
    def __init__(self, ctx: TaskContext, aid: int, item: int) -> None:
        self.ctx, self.aid, self.item, self.rows = ctx, aid, item, points()
        self.gains = dungeon.Gains()
        self.cleared: list[str] = []  # 本次走过 / 通关的点
        self.extra = 0  # 全部通关后继续寻宝的次数
        self.claimed: list[str] = []
        self.refused: list[str] = []
        self.stop = ""
        self.local = False  # ctx.info 已按回复改到和服务器一致，可以不读状态直接用
        self.read = False  # ctx.info 是刚读的（之后没靠回复改过）
        self.resumed = ""  # 继续时对被顶号那个点的判断（写进结果）
        self.counted = False  # 被顶号那个点已扣残页、按走过算（这个任务做过事）

    @property
    def halted(self) -> bool:
        return self.ctx.stopped or self.ctx.winding

    def fresh(self) -> Mapping[str, Any]:
        """最新状态：回复都记进本地了就直接用 ctx.info，否则读一次（断开再登录，约 1.2 秒）。"""
        if not self.local:
            self.ctx.refresh()
            self.local = self.read = True
        return self.ctx.info

    def note(self, ok: bool) -> None:
        self.read = False
        if not ok:
            self.local = False

    def settle(self, info: Mapping[str, Any], prior: Mapping[str, int]) -> None:
        """继续时判断被顶号那个点开没开始（见模块说明）。判断不了就设 stop。要在领任务之前调用：领任务会得到残页。"""
        before, ident = prior.get(W_PAGES), prior.get(W_POINT)
        if before is None:
            return
        row = self.rows.get(ident) if ident is not None else None
        if row is None:
            self.stop = "断点里记的寻宝点不在寻宝图里，被顶号时那一次算没算确认不了，未寻宝"
            return
        name, cost = str(row.get("name") or ident), state.num(row.get("count")) or 0
        have, progress = state.bag_count(info, self.item), _progress(info)
        if have is None or progress is None:
            self.stop = f"读不到残页或寻宝进度，被顶号时「{name}」算没算确认不了，未寻宝"
            return
        if have == before - 1:
            self.resumed = f"被顶号时「{name}」没有开始（残页仍是 {have}）"
        elif cost > 0 and have == before - 1 - cost:
            limit = state.num(row.get("receiveNum"))
            if limit is not None and limit > 0 and not _done(row, progress.get(ident)):
                # 用户 2026-12-08 定的：没通关就接着打（客户端也只能从头再开，要再扣一次残页）
                self.resumed = f"被顶号时「{name}」已经扣了 {cost} 个残页但没有通关，接着打（要再扣残页）"
                self.ctx.log(self.resumed)
                return
            self.resumed, self.counted = f"被顶号时「{name}」已经扣了 {cost} 个残页，按走过算，不重走", True
        else:
            self.stop = f"被顶号时「{name}」算没算确认不了（残页 {before - 1} → {have}，这个点要 {cost} 个），未寻宝"
            return
        self.ctx.log(self.resumed)

    def claim(self, info: Mapping[str, Any]) -> None:
        ready = ready_tasks(info, self.aid)
        if ready is None:
            self.stop = "服务器未返回任务列表，无法领取寻宝任务"
            return
        for qid, name in ready.items():
            if self.halted:
                return
            try:
                reply = quest.commit(self.ctx.request, qid)
            except p.AllianceError as exc:
                self.refused.append(f"{name}({exc})")
                continue
            # 任务新状态由会话并进 info.quest（quest.absorb_reply）；回复里没有就读一次，免得再领一遍
            done = state.num((reply.get("quest") or {}).get("status")) if isinstance(reply.get("quest"), Mapping) else None
            self.note(done == quest.DONE and localbag.apply_lists(self.ctx.info, reply))
            note = record(self.ctx, self.gains, reply)
            self.claimed.append(name)
            self.ctx.log(f"领取寻宝任务「{name}」{note}")

    def unmark(self) -> None:
        self.ctx.progress.pop(W_PAGES, None)
        self.ctx.progress.pop(W_POINT, None)

    def visit(self, ident: int) -> None:
        ctx, row = self.ctx, self.rows[ident]
        event, name = _event(row), str(row.get("name") or ident)
        ctx.log(f"寻宝「{name}」（消耗残页 ×{row.get('count')}）")
        mid = None
        if event in FIGHTS:  # 开始前先查好配置：开始了就要交完
            mid = state.num((state.row("RelicEvent", event) or {}).get("dungeonId"))
            if mid is None or mid <= 0:
                raise dungeon.Stop(f"RelicEvent {event} 没有关卡配置")
        self.local = False  # 中途被拒或断开时不能信本地
        begin = send(ctx, R_BEGIN, {"id": ident})
        record(ctx, self.gains, begin)
        if mid is not None:
            record(ctx, self.gains, send(ctx, dungeon.R_CREATE, {"mid": mid, "costGem": 0, "rnd": random.randint(0, 9999)}))
        end = send(ctx, R_END, {"win": 1})
        note = record(ctx, self.gains, end)
        ctx.log(f"  完成{note or '，没有奖励'}")
        self.cleared.append(name)
        self.local, self.read = self.absorb(row, begin, end), False
        if not self.local:
            ctx.log("  回复没认全（残页消耗或奖励对不上），下一步读一次状态")

    def absorb(self, row: Mapping[str, Any], begin: Mapping[str, Any], end: Mapping[str, Any]) -> bool:
        """照客户端 RelicTreasureProxy：begin / end 回复按 consume / give 记道具，end 里的 relicTreasure 整份替换本地进度。
        扣的残页对不上这个点的消耗、或回复里有认不出的东西，就返回 False，下一步读一次状态。"""
        info, relic = self.ctx.info, end.get("relicTreasure")
        cost = state.num(row.get("count")) or 0
        if (not isinstance(info, dict) or "relicTreasure" not in info or not isinstance(relic, Mapping)
                or localbag.spent(begin, self.item) + localbag.spent(end, self.item) != cost):
            return False
        if not (localbag.apply_lists(info, begin) and localbag.apply_lists(info, end)):
            return False
        info["relicTreasure"] = dict(relic)
        return True

    def explore(self) -> None:
        ctx = self.ctx
        for _ in range(MAX_STEPS):
            if self.halted:
                self.stop = "已被用户停止"
                return
            info = self.fresh()  # 回复都记进本地了就不读
            progress, have = _progress(info), state.bag_count(info, self.item)
            if progress is None or have is None:
                self.stop = "服务器未返回寻宝进度或背包，未寻宝"
                return
            target = next_point(self.rows, progress)
            if target is None:
                cur = state.num((state.section(info, "relicTreasure") or {}).get("curId"))
                normal = [i for i, r in self.rows.items() if _event(r) is None]
                target = cur if cur in normal else min(normal, default=None)
                if target is None:
                    self.stop = "寻宝图里没有普通寻宝点"
                    return
            cost = state.num(self.rows[target].get("count")) or 0
            if have < cost and not self.read:
                self.local = False  # 本地记的残页不够：奖励可能走推送没记上，读一次再定
                continue
            if have < cost:
                ctx.log(f"藏宝图残页 ×{have}，不够「{self.rows[target].get('name')}」要的 {cost} 个，寻宝结束")
                return
            first = target not in progress or not _done(self.rows[target], progress.get(target))
            if not self.read and (state.num(self.rows[target].get("receiveNum")) or 0) > 0:
                self.local = False  # 一次性的点：见证用刚读的残页数，免得本地记的数有偏差时继续后判断错
                continue
            ctx.progress[W_PAGES], ctx.progress[W_POINT] = have + 1, target
            try:
                self.visit(target)
            except UncertainOutcome:
                raise  # 结果未知（被顶号等）：见证留着，继续时按残页数判断
            except p.AllianceError as exc:
                self.unmark()
                self.stop = f"寻宝「{self.rows[target].get('name')}」被拒绝（{exc}），请登录游戏看看这个点是不是停在一半"
                return
            except BaseException:
                self.unmark()
                raise
            self.unmark()
            if not first:
                self.extra += 1
        self.stop = f"已寻宝 {MAX_STEPS} 次，先停下"

    def summary(self) -> str:
        first = self.cleared[: len(self.cleared) - self.extra]  # 继续寻宝都在全部通关以后，排在最后
        return "；".join(x for x in (
            self.resumed,
            f"已领取寻宝任务：{'、'.join(self.claimed)}" if self.claimed else "",
            f"寻宝 {'、'.join(first)}" if first else "",
            f"通关后继续寻宝 ×{self.extra}" if self.extra else "",
        ) if x) + dungeon.gain_note(self.gains)

    def result(self) -> TaskResult:
        did = bool(self.cleared or self.claimed or self.counted)
        text = "；".join(x for x in (self.summary(), self.stop,
                                      f"领取被拒绝：{'、'.join(self.refused)}" if self.refused else "") if x)
        stopped = self.stop.startswith("已被用户停止")
        if self.refused or (self.stop and not stopped):
            return TaskResult(ID, BLOCKED, text)
        return TaskResult(ID, SUBMITTED if did else SKIPPED, text or "没有可领的寻宝任务，残页也不够寻宝")


@task(ID, "遗迹寻宝", writes={R_BEGIN, R_END, dungeon.R_CREATE, quest.R_COMMIT}, group="活动", last=True, window=is_open,
      recheck=True)
def run(ctx: TaskContext) -> TaskResult:
    aid, item = activity_id(ctx.now), item_id()
    if aid is None:
        return TaskResult(ID, SKIPPED, "遗迹寻宝未开放")
    if item is None:
        return TaskResult(ID, BLOCKED, "RelicTreasure 配置缺失，未寻宝")
    job = _Run(ctx, aid, item)
    try:
        job.settle(job.fresh(), dungeon.resume_done(ctx))  # 被顶号后继续：先判断那个点开没开始（领任务前，领任务会得到残页）
        if not job.stop:
            job.claim(job.fresh())
            if not job.stop:
                job.explore()
            if not job.halted and not job.stop.startswith("服务器"):
                job.claim(job.fresh())
    except UncertainOutcome as exc:
        raise UncertainOutcome(f"{job.summary() or '尚未寻宝'}；{exc}") from exc
    except dungeon.Stop as exc:
        job.stop = job.stop or str(exc)
    except p.AllianceError as exc:
        job.stop = job.stop or f"刷新角色状态失败：{exc}"
    return job.result()
