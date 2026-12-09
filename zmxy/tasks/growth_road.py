"""成长之路：领取已完成的成长任务，再领取日/周活跃度奖励。

规则取自 Liveness / LivenessReward 表：
* 成长任务：info.quest 里 status==2（完成未领）的任务 → commitQuest {qId}
  另外 status==1 但 progress 已达 targetNum 的也试领一次（2026-11-27：万兽秘境 990033 程序打完、重进角色后
  一直没被领到，用户手动能领；客户端只认 status==2，猜服务器晚一点才改状态）。这类被拒只记下，不中断
* 活跃度奖励：livenessType 0 看 everyDaySetting、1 看 everyWeekSetting 的 activePoint，
  达到 activePoint 且 livenessReward 里没有该 id → getReward {rewardId}
领完任务后的活跃度照客户端 GrowthProxy.commitBack 在本地加上各任务的 activePoint，不重读（每次读状态要断开重登约 1 秒）；
本地记不上、或按本地算的活跃度领奖被拒，才读一次服务器的重新算。

被顶号打断（recheck）：重跑先刷新，只领服务器上还没领的任务和活跃奖励，领过的不会再领。
"""

from __future__ import annotations

from typing import Any, Mapping

from .. import data, dungeon, protocol as p, quest, state
from ..core import BLOCKED, SKIPPED, SUBMITTED, TaskContext, TaskResult, task

ID = "growth_road"
ROUTE_REWARD = "scene.livenessHandler.getReward"

_SETTINGS = {0: "everyDaySetting", 1: "everyWeekSetting"}


def _progress(info: Mapping[str, Any]) -> dict[int, Any]:
    records = state.find(info, "quest")
    if isinstance(records, Mapping):
        records = list(records.values())
    out = {}
    for r in records if isinstance(records, list) else ():
        if isinstance(r, Mapping) and isinstance(r.get("progress"), Mapping):
            qid = state.num(r.get("id", r.get("qId")))
            if qid is not None:
                out[qid] = r["progress"]
    return out


def _reached(row: Mapping[str, Any], progress: Mapping[str, Any] | None) -> bool:
    """进度达标：和客户端 GrowthActiveView 一样只看 targetId / targetNum 的第一项。"""
    if not isinstance(progress, Mapping):
        return False
    key = str(row.get("targetId") or "0").split(";")[0]
    need = state.num(str(row.get("targetNum") or "").split(";")[0])
    have = state.num(progress.get(key, progress.get(state.num(key))))
    return need is not None and have is not None and have >= need


def _ready_quests(info: Mapping[str, Any]) -> tuple[list[int], list[int]] | None:
    """（完成未领的、进行中但进度已达标的）成长任务 id，各按表里的 order；服务器没给 quest → None。"""
    status = quest.status(info)
    if status is None:
        return None
    table, progress = data.table("Liveness"), _progress(info)
    ready, reached = [], []
    for k, r in sorted(table.items(), key=lambda kv: (state.num(kv[1].get("order")) or 0, state.num(kv[1]["id"]))):
        qid = state.num(k)
        if status.get(qid) == quest.READY:
            ready.append(qid)
        elif status.get(qid) == quest.DOING and _reached(r, progress.get(qid)):
            reached.append(qid)
    return ready, reached


def _claimable_rewards(info: Mapping[str, Any]) -> list[int] | None:
    """已达标且未领取的活跃度奖励 id；读不到活跃度/领取记录 → None（不猜）。"""
    settings = {}
    for kind, key in _SETTINGS.items():
        s = state.find(info, key)
        if not isinstance(s, Mapping) or state.num(s.get("activePoint")) is None:
            return None
        settings[kind] = s
    out = []
    for k, row in data.table("LivenessReward").items():
        s = settings.get(state.num(row.get("livenessType")))
        if s is None:
            continue
        got = s.get("livenessReward") or {}
        claimed = {state.num(x) for x in got} if isinstance(got, (Mapping, list, tuple, set)) else set()
        rid = state.num(k)
        if rid not in claimed and state.num(s["activePoint"]) >= (state.num(row.get("activePoint")) or 10**9):
            out.append(rid)
    return sorted(out)


def _add_points(info: Mapping[str, Any], row: Mapping[str, Any]) -> bool:
    """领了一项成长任务：日、周活跃度各加上它的 activePoint（客户端 GrowthProxy.commitBack），不重读。记不上返回 False。"""
    points = state.num(row.get("activePoint"))
    found = [state.find(info, key) for key in _SETTINGS.values()]
    if points is None or not all(isinstance(s, dict) and state.num(s.get("activePoint")) is not None for s in found):
        return False
    for s in found:
        s["activePoint"] = state.num(s["activePoint"]) + points
    return True


@task(ID, "成长之路", writes={quest.R_COMMIT, ROUTE_REWARD}, last=True, recheck=True)
def run(ctx: TaskContext) -> TaskResult:
    got_quests = got_rewards = 0
    gains = dungeon.Gains()
    local = True  # 活跃度全按客户端 GrowthProxy.commitBack 记在本地（领一项加表里的 activePoint）
    refused: list[str] = []  # 进度达标但状态还是进行中、服务器不让领的

    def note() -> str:
        return f"；进度已够但服务器未让领：{'、'.join(refused)}" if refused else ""

    def done(why: str) -> TaskResult:
        return TaskResult(ID, BLOCKED,
                          f"已领取成长任务 {got_quests} 项、活跃奖励 {got_rewards} 项；{why}{note()}{dungeon.gain_note(gains)}")

    def stopped() -> TaskResult:
        status = SUBMITTED if got_quests or got_rewards else SKIPPED
        return TaskResult(ID, status,
                          f"已停止；已领取成长任务 {got_quests} 项、活跃奖励 {got_rewards} 项{dungeon.gain_note(gains)}")

    if ctx.stopped:
        return stopped()
    info = ctx.refresh()  # 前面的任务会改变进度，不能用登录时的快照
    found = _ready_quests(info)
    if found is None:
        return TaskResult(ID, BLOCKED, "服务器没有返回成长任务状态，未领取")
    ready, reached = found
    table = data.table("Liveness")
    for qid in ready + reached:
        if ctx.stopped:
            return stopped()
        try:
            gains.add(quest.commit(ctx.request, qid), ctx.session.drain_pushes())
        except p.AllianceError as exc:
            if qid in ready:
                return done(f"任务 {qid} 领取失败：{exc}")
            row = table.get(str(qid)) or table.get(qid) or {}
            refused.append(f"{row.get('name') or qid}（{exc}）")
            ctx.log(f"成长之路：{qid} 状态是进行中、进度已够，试领被拒：{exc}")
            continue
        got_quests += 1
        local = local and _add_points(info, table.get(str(qid)) or table.get(qid) or {})
    if got_quests and not local:  # 本地记不上（表里没活跃度、快照里没这两项）：读服务器的
        if ctx.stopped:
            return stopped()
        try:
            info = ctx.refresh()
        except p.AllianceError as exc:
            return done(f"{exc}，未领取活跃奖励")
    if ctx.stopped:
        return stopped()
    rewards = _claimable_rewards(info)
    if rewards is None:
        return done("服务器没有返回活跃度或领取记录，未领取活跃奖励")
    while rewards:
        rid = rewards.pop(0)
        if ctx.stopped:
            return stopped()
        try:
            gains.add(ctx.request(ROUTE_REWARD, {"rewardId": rid}), ctx.session.drain_pushes())
        except p.AllianceError as exc:
            if not (got_quests and local):
                return done(f"奖励 {rid} 领取失败：{exc}")
            # 本地算的活跃度可能比服务器多：读一次服务器的，按它重新算还能领哪些
            ctx.log(f"成长之路：奖励 {rid} 被拒（{exc}），读一次状态核对活跃度")
            local = False
            try:
                rewards = _claimable_rewards(ctx.refresh())
            except p.AllianceError as err:
                return done(f"奖励 {rid} 领取失败：{exc}；核对活跃度失败：{err}")
            if rewards is None:
                return done("服务器没有返回活跃度或领取记录，未领取活跃奖励")
            continue
        got_rewards += 1
    if not got_quests and not got_rewards:
        return TaskResult(ID, SKIPPED, f"当前没有可领取的成长任务或活跃奖励{note()}")
    return TaskResult(ID, SUBMITTED, f"成长任务 {got_quests} 项，活跃奖励 {got_rewards} 项{note()}{dungeon.gain_note(gains)}")
