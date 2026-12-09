"""玄女的考验（教师节答题，活动页；每年 8 月底～9 月底返场，2026 年是 Activity 2032，9/1–9/27）。

``Teach[1]`` 给活动 id、每日免费次数 ``freeNum``（2）、题数 ``totalTestNum``（10）、满分 ``scoreMax``（100）、
奖券 ``itemId`` 和分数档 ``perItem``（100 分 = 15 张奖券）。今日已用免费次数是 ``everyDaySetting.teachFreeNum``。

流程对照客户端 v4800 ``TeacherDayProxy`` / ``TDScoreMediator``：``beginAnswerTeach {}`` 开始 → 本地答题（限时 ``totalTime`` 90 秒，
每题对了 ``sucIntegral`` 10 分）→ ``endAnswerTeach {score}``。分数是客户端自己算的，这里直接交满分
（题库 ``TeachGuess`` 里有答案，等于全答对）。免费次数用完后客户端走 ``beginAnswerTeachWithTicket``（100 点券），**这里从不发**。

被顶号打断（recheck）：重跑时按重新登录读到的 ``teachFreeNum`` 重算剩余免费次数，被打断的那一次算了就少答一次；只发免费路由。
"""

from __future__ import annotations

import random
import time

from ... import data, dungeon, protocol as p, state
from ...core import BLOCKED, SKIPPED, SUBMITTED, TaskContext, TaskResult, task
from ..limited import attempt, free_attempts

ID = "teacher_day"
R_START = "scene.activityHandler.beginAnswerTeach"
R_END = "scene.activityHandler.endAnswerTeach"
ANSWER_DELAY = (3.0, 6.0)  # 开始后多久交卷（10 题限时 90 秒；用户 11-23 定：手答也就几秒）


def _config():
    try:
        return state.row("Teach", 1) or {}
    except data.DataError:  # 表里没有这个活动，活动页按未开放处理
        return {}


def _open(now: int) -> bool:
    activity_id = state.num(_config().get("activityId"))
    try:
        return activity_id is not None and state.activity_open(activity_id, now)
    except data.DataError:
        return False


def full_score(config) -> int | None:
    """满分：scoreMax，且必须等于 题数 × 每题分数（对不上就不交，免得交出客户端不可能算出来的分数）。"""
    top, count, each = (state.num(config.get(k)) for k in ("scoreMax", "totalTestNum", "sucIntegral"))
    return top if top and count and each and top == count * each else None


def _answer_wait(ctx: TaskContext, seconds: float) -> None:
    """开始以后等着交卷。用户点停止也等完：这次免费次数已经用掉，不交卷就白用、记 0 分（同三打白骨精开局后无论如何收尾）。
    断线就不等了：交卷请求会报结果未知，不重发。"""
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        if ctx.stopped:
            time.sleep(left)  # 停止后 ctx.sleep 会马上返回：干等到时间
            return
        if not ctx.sleep(left, background=False) and not ctx.stopped:
            return


@task(ID, "玄女的考验", writes={R_START, R_END}, group="活动", window=_open, recheck=True)
def run(ctx: TaskContext) -> TaskResult:
    if ctx.now is None:
        return TaskResult(ID, BLOCKED, "缺少服务器时间，无法确认活动是否开放，未发送请求")
    config = _config()
    activity_id = state.num(config.get("activityId"))
    if activity_id is None:
        return TaskResult(ID, BLOCKED, "Teach 配置没有给出活动 id，未发送请求")
    try:
        if not state.activity_open(activity_id, ctx.now):
            return TaskResult(ID, SKIPPED, "活动未开放")
    except data.DataError:
        return TaskResult(ID, BLOCKED, "Activity 数据表不可读，无法确认活动是否开放，未发送请求")
    score = full_score(config)
    if score is None:
        return TaskResult(ID, BLOCKED, "Teach 表的满分、题数、每题分数对不上，未发送请求")
    limit, refused = free_attempts(ctx, ID, "玄女的考验", state.num(config.get("freeNum")), "teachFreeNum")
    if refused:
        return refused

    ctx.log(f"玄女的考验 0/{limit}")
    gains, done, why = dungeon.Gains(), 0, None
    for _ in range(limit):
        if ctx.stopped:
            why = "用户停止"
            break
        try:
            # 开始请求一发出，这次免费次数就算用掉：不退回，也不重发。
            gains.add(attempt(ctx, ID, R_START, {}), ctx.session.drain_pushes())
            _answer_wait(ctx, random.uniform(*ANSWER_DELAY))  # 开始以后不理会停止：等完照常交卷，下一次才停
            gains.add(ctx.request(R_END, {"score": score}), ctx.session.drain_pushes())
        except p.AllianceError as exc:
            why = f"第 {done + 1} 次被服务器拒绝：{exc}"
            break
        done += 1
        ctx.log(f"玄女的考验 {done}/{limit}（{score} 分）")

    detail = f"已答题 {done} 次（每次 {score} 分）"
    if why == "用户停止" and not done:
        return TaskResult(ID, SKIPPED, "用户停止，未开始答题")
    if why:
        return TaskResult(ID, BLOCKED, f"{detail}；{why}{dungeon.gain_note(gains)}")
    return TaskResult(ID, SUBMITTED, detail + dungeon.gain_note(gains))
