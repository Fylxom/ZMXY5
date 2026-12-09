"""三打白骨精（活动页；消除小游戏，隔两三个月返场一次，2026 年最近一次是 Activity 2017，8/18–9/13，已过）。

``ThreeHitHelper[1]`` 给活动 id、每日免费次数 ``challengeNum``（1）、步数 ``round``（20）、限时 ``time``（81 秒）、
Boss 总血 ``bossHpMax``、领奖血线 ``killHp``（累计伤害 2700 / 5400 / 8100 各领一档白骨）。
登录信息顶层的 ``eliminateAct``：``count`` 今日已挑战次数、``totalHit`` 累计伤害、``reward[i]==1`` 第 i 档已领。

棋盘 3 行 × 9 列，**服务器算棋盘**（客户端 v4800 ``ThreeHitMediator`` / ``ThreeHitModule``）：
``startEliminate {}`` → 响应 ``ballPool[y][x]``（y=0 是最下面一行）→ 每步 ``useBallEliminate {oldPos:{x,y}, newPos:{x,y}}``
交换任意两颗球，响应 ``log`` 逐条给出合成（``merge`` 的格子变成升级后的球，``new`` 两格补新球，都带 ``v``）；
响应里带 ``eliminateAct`` 就是这一轮结束了（伤害 = 本轮能量 ``score``）。时间到客户端发
``useBallEliminate {oldPos:{}, newPos:{}, timeEnd:1}`` 收尾。之后 ``getEliminateReward {index}`` 领血线奖励。

**点券保护**：免费次数用完后客户端再挑战发的也是 ``startEliminate``（花 200 点券，只是多一个确认框），
路由本身分不出免不免费。所以只在确认 ``eliminateAct.count`` < 免费次数时才发；登录信息里没有 ``eliminateAct`` 就不发。

**被顶号（recheck）**：重跑重新登录，按新读到的 ``eliminateAct.count`` 重算还剩几次免费、按 ``totalHit`` / ``reward`` 重算要领哪档。
客户端 ``ThreeHitModule.startGame`` 一收到开局响应就把 count 记成 1（不等打完），即服务器在开局时就算掉这次免费；
被打断的那一轮开局算了数，重跑读到 count 已满就不再开（也开不了：guard.free_then_paid 按同一个数拦）；没算数就照常免费开。
没有“接着打上一盘”的接口，被打断那盘的分服务器记多少算多少，最多少领一档，不会多花、多领。

选步见 ``three_hit_solver``（规则来自用户之前真机用过的屏幕识别脚本）。棋盘始终以服务器回的为准；
每步还拿服务器 ``log`` 第一轮的合成位置和模型预测对照，结果写进任务结果，供真机核对规则。
"""

from __future__ import annotations

import random
import time
from typing import Any

from ... import data, dungeon, guard, protocol as p, state
from ...core import BLOCKED, SKIPPED, SUBMITTED, TaskContext, TaskResult, task
from ..limited import attempt
from . import three_hit_solver as solver

ID = "three_hit"
R_START = "scene.activityHandler.startEliminate"
R_MOVE = "scene.activityHandler.useBallEliminate"
R_REWARD = "scene.activityHandler.getEliminateReward"
ROWS, COLS = solver.ROWS, solver.COLS
STEP_DELAY = (1.0, 2.0)  # 每步至少隔多久（含算步的时间；客户端有交换 / 合成动画）
TIME_MARGIN = 8  # 离限时还剩这么多秒就收尾，免得服务器那边先超时


def _config() -> dict:
    try:
        return dict(state.row("ThreeHitHelper", 1) or {})
    except data.DataError:  # 表里没有这个活动，活动页按未开放处理
        return {}


def free_plays(info, body) -> int | None:
    """给消费保护（guard.free_then_paid）的读法：今天还剩几次免费挑战；读不出 = None。"""
    free = state.num(_config().get("challengeNum"))
    act = state.section(info, "eliminateAct")
    used = state.num(act.get("count", 0)) if act is not None else None
    if free is None or free < 0 or used is None or used < 0:
        return None
    return free - used


guard.free_then_paid(R_START, free_plays)


def _open(now: int) -> bool:
    activity_id = state.num(_config().get("activityId"))
    try:
        return activity_id is not None and state.activity_open(activity_id, now)
    except data.DataError:
        return False


def _energy() -> dict[int, tuple[int, int]]:
    """能量球 id → (能量, 升级后的 id；-1 = 最高级不能再合)。"""
    out = {}
    try:
        rows = state.table_rows("ThreeHitEnergy")
    except data.DataError:
        return {}
    for r in rows:
        key, score, up = (state.num(r.get(k)) for k in ("id", "score", "advanceTarget"))
        if key is not None and score is not None and up is not None:
            out[key] = (score, up)
    return out


def board_of(pool: Any, known: dict) -> list | None:
    """``ballPool[y][x]`` → 按格子编号排的一维棋盘；形状不对或有表里没有的球 → None。"""
    if not isinstance(pool, list) or len(pool) != ROWS:
        return None
    cells = []
    for row in pool:
        if not isinstance(row, list) or len(row) != COLS:
            return None
        for v in row:
            n = state.num(v)
            if n is None or n not in known:
                return None
            cells.append(n)
    return cells


def apply_log(cells: list, log: Any, known: dict) -> list[int] | None:
    """把服务器回的合成记录写进棋盘，返回第一轮合成的格子编号；格式不对 → None（棋盘不再可信）。"""
    if log in (None, []):
        return []
    if not isinstance(log, list):
        return None
    first = None
    for entry in log:
        if not isinstance(entry, dict):
            return None
        merged = []
        for kind in ("merge", "new"):
            for cell in entry.get(kind) or []:
                x, y, v = (state.num(cell.get(k)) if isinstance(cell, dict) else None for k in ("x", "y", "v"))
                if x is None or y is None or v not in known or not (0 <= x < COLS and 0 <= y < ROWS):
                    return None
                cells[y * COLS + x] = v
                if kind == "merge":
                    merged.append(y * COLS + x)
        if first is None:
            first = sorted(merged)
    return first or []


def _pos(i: int) -> dict:
    return {"x": i % COLS, "y": i // COLS}


def _claim(ctx: TaskContext, config: dict, act: dict, gains) -> tuple[list[int], str | None]:
    """领已达到血线、还没领的档；返回 (领到的档号, 被拒原因)。"""
    lines = [state.num(v) for v in str(config.get("killHp") or "").split(";") if v.strip()]
    hit = state.num(act.get("totalHit")) or 0
    got = act.get("reward") if isinstance(act.get("reward"), list) else []
    claimed = []
    for i, line in enumerate(lines):
        if line is None or hit < line or (i < len(got) and state.num(got[i]) == 1):
            continue
        try:
            gains.add(ctx.request(R_REWARD, {"index": i}), ctx.session.drain_pushes())
        except p.AllianceError as exc:
            return claimed, f"第 {i + 1} 档血线奖励被服务器拒绝：{exc}"
        claimed.append(i + 1)
    return claimed, None


class Round:
    """一轮的结果：结束时的响应、走了几步、中途问题、收尾被拒的原因、规则核对（一致步数 / 核对步数）。"""

    def __init__(self):
        self.end: dict | None = None
        self.steps = 0
        self.why: str | None = None
        self.refused: str | None = None
        self.agree = self.checked = 0


def _play(ctx: TaskContext, config: dict, energy: dict, gains, mode: str) -> Round:
    """打一轮。开始请求发出后无论如何都要收尾（服务器结束 / 发 timeEnd）。"""
    out = Round()
    rules = solver.Rules(energy)
    steps_max = state.num(config.get("round")) or 20
    limit = (state.num(config.get("time")) or 81) - TIME_MARGIN
    began = time.monotonic()
    resp = attempt(ctx, ID, R_START, {})
    gains.add(resp, ctx.session.drain_pushes())
    cells = board_of(resp.get("ballPool") if isinstance(resp, dict) else None, energy)
    if cells is None:
        out.why = "开局没收到可用的棋盘"
    while out.why is None and out.steps < steps_max:
        if ctx.stopped:
            out.why = "用户停止"
            break
        thinking = time.monotonic()
        pair = solver.choose(rules, cells, steps_max - out.steps, mode=mode)
        if pair is None:
            out.why = "棋盘上没有能换的球"
            break
        wait = random.uniform(*STEP_DELAY) - (time.monotonic() - thinking)
        if wait > 0 and not ctx.sleep(wait, background=False):
            out.why = "用户停止" if ctx.stopped else "等待中连接断开"
            break  # 这一步不发，直接收尾
        if time.monotonic() - began > limit:
            break  # 快到限时：照时间到收尾，不算问题
        a, b = pair
        expect = solver.predicted_first_merges(rules, cells, a, b)
        try:
            resp = ctx.request(R_MOVE, {"oldPos": _pos(a), "newPos": _pos(b)})
        except p.AllianceError as exc:
            out.why = f"第 {out.steps + 1} 步被服务器拒绝：{exc}"
            break
        gains.add(resp, ctx.session.drain_pushes())
        out.steps += 1
        resp = resp if isinstance(resp, dict) else {}
        if isinstance(resp.get("eliminateAct"), dict):
            out.end = resp
            return out
        cells[a], cells[b] = cells[b], cells[a]
        fresh = board_of(resp.get("ballPool"), energy)
        first = apply_log(cells, resp.get("log"), energy)
        if fresh is not None:
            cells = fresh
        elif first is None:
            out.why = "服务器回的合成记录看不懂"
            break
        if first:  # 服务器 log 第一条没有 merge（或没有 log）：没法和预测对照，不计入核对
            out.checked += 1
            if first == expect:
                out.agree += 1
            else:
                ctx.log(f"三打白骨精 第 {out.steps} 步合成位置和规则预测不一样：预测 {expect}，服务器 {first}")
    # 步数走完服务器没结束、或中途出问题：照客户端时间到的做法收尾，这一轮的分照算
    try:
        resp = ctx.request(R_MOVE, {"oldPos": {}, "newPos": {}, "timeEnd": 1})
    except p.AllianceError as exc:  # 明确拒绝（多半服务器已先超时结束本轮）：不重发，交给 run 刷新后照常领奖；结果未知照旧抛出
        out.refused = str(exc)
        return out
    gains.add(resp, ctx.session.drain_pushes())
    out.end = resp if isinstance(resp, dict) else None
    return out


MODE_NOTE = "求稳：平均分最高；冲高分：平均差不多，但更容易打出 800 以上（冲单局排行榜用）"


@task(ID, "三打白骨精", writes={R_START, R_MOVE, R_REWARD}, group="活动", window=_open,
      modes=solver.MODES, mode_default=solver.STABLE, mode_note=MODE_NOTE, recheck=True)
def run(ctx: TaskContext) -> TaskResult:
    if ctx.now is None:
        return TaskResult(ID, BLOCKED, "缺少服务器时间，无法确认活动是否开放，未发送请求")
    config = _config()
    activity_id = state.num(config.get("activityId"))
    if activity_id is None:
        return TaskResult(ID, BLOCKED, "ThreeHitHelper 配置没有给出活动 id，未发送请求")
    try:
        if not state.activity_open(activity_id, ctx.now):
            return TaskResult(ID, SKIPPED, "活动未开放")
    except data.DataError:
        return TaskResult(ID, BLOCKED, "Activity 数据表不可读，无法确认活动是否开放，未发送请求")
    free = state.num(config.get("challengeNum"))
    if free is None or not 1 <= free <= 5:
        return TaskResult(ID, BLOCKED, "数据表没有给出三打白骨精的每日免费次数，未发送请求")
    act = state.section(ctx.info, "eliminateAct")
    used = state.num(act.get("count", 0)) if act is not None else None
    if used is None or used < 0:
        # 再挑战和免费挑战是同一个请求，不确定今天用没用过就不发，免得花掉 200 点券
        return TaskResult(ID, BLOCKED, "登录信息里没有 eliminateAct.count，确认不了今天的免费次数，未发送请求（再挑战要花点券）")
    energy = _energy()
    if not solver.Rules(energy).base:
        return TaskResult(ID, BLOCKED, "ThreeHitEnergy 数据表不可读，未发送请求")

    mode = ctx.options.get("mode") or solver.STABLE
    if mode not in dict(solver.MODES):
        return TaskResult(ID, BLOCKED, f"不认识的选步档位 {mode!r}，未发送请求")
    gains, notes, why = dungeon.Gains(), [], None
    left = free - used - ctx.session.spent[(ID,)]
    for n in range(max(left, 0)):
        if ctx.stopped:
            why = "用户停止"
            break
        ctx.log(f"三打白骨精 第 {n + 1} 轮开始")
        played = _play(ctx, config, energy, gains, mode)
        end = played.end or {}
        if isinstance(end.get("eliminateAct"), dict):
            act = end["eliminateAct"]
        score = state.num(end.get("score"))
        note = f"第 {n + 1} 轮（{dict(solver.MODES)[mode]}）{played.steps} 步，伤害 {score if score is not None else '未知'}"
        if played.checked:
            note += f"（合成规则核对 {played.agree}/{played.checked} 步一致）"
        if played.refused:
            # 收尾被拒没拿到 eliminateAct：重读角色拿最新累计伤害再领奖；读不到就按登录时的领（只会少领，不会领错）
            note += f"；收尾“时间到”被服务器拒绝（{played.refused}），多半服务器已先结束本轮"
            try:
                fresh = state.section(ctx.refresh(), "eliminateAct")
            except p.AllianceError as exc:
                fresh = None
                note += f"；刷新角色失败（{exc}），按登录时的累计伤害领奖"
            if isinstance(fresh, dict):
                act = fresh
        notes.append(note)
        ctx.log(f"三打白骨精 {note}，累计伤害 {state.num(act.get('totalHit')) or 0}")
        if played.why:
            why = played.why
            break
    if left <= 0:
        notes.append(f"今日免费次数已用完（{min(used, free)}/{free}）")

    claimed, refused = _claim(ctx, config, act, gains) if why != "用户停止" else ([], None)
    if claimed:
        notes.append("领血线奖励第 " + "、".join(map(str, claimed)) + " 档")
    why = why or refused
    detail = "；".join(notes) + dungeon.gain_note(gains)
    if why:
        return TaskResult(ID, BLOCKED, f"{detail}；{why}")
    if left <= 0 and not claimed:
        return TaskResult(ID, SKIPPED, detail)
    return TaskResult(ID, SUBMITTED, detail)
