"""灵宠采集：领取已完成的采集位（不加倍、不用点券），并按原配置重新派遣。

领取响应带 ``photoId`` 时输出获得的相片；每种材料（``Collect.photoId``）对应 6 张相片，集齐后在汇总里提示切换采集材料，
并带上 ``todo``：界面在这次执行的“结束”前另记一行“待处理”（照常重派，不暂停）。

被顶号打断（recheck）：重跑按重新登录的 ``collectData`` 判断每个采集位——领过的不会再领（reward 已不是 0），
派出去的显示仍在进行，不会再派。
"""

from __future__ import annotations

from typing import Any, Mapping

from .. import dungeon, state
from ..core import BLOCKED, SKIPPED, SUBMITTED, TaskContext, TaskResult, task
from ..logtext import fold, gained

ID = "pet_collection"
ROUTE_COLLECT = "scene.petHandler.collect"
ROUTE_REWARD = "scene.petHandler.getCollectReward"
SLOTS = 3


def _slots(value: Any) -> Mapping[str, Any] | None:
    data = state.find(value, "collectData", "collect_data", depth=8)
    return data if isinstance(data, Mapping) else None


def _slot(data: Mapping[str, Any] | None, pos: int) -> Mapping[str, Any] | None:
    rec = data.get(str(pos), data.get(pos)) if data else None
    return rec if isinstance(rec, Mapping) else None


def _album(*sources: Any) -> dict[str, Any]:
    """已拥有的相片：先取登录数据里的 petAlbum，再用领取响应里更新的 petAlbum 覆盖。键是相片 id（字符串），另有 ``reward`` 键不算相片。"""
    out: dict[str, Any] = {}
    for src in sources:
        got = state.find(src, "petAlbum", depth=8)
        if isinstance(got, Mapping):
            out.update({str(k): v for k, v in got.items() if str(k).isdigit()})
    return out


def _photo_ids(collect_id: int | None) -> list[str]:
    row = state.row("Collect", collect_id) if collect_id else None
    return [x for x in str((row or {}).get("photoId") or "").split(";") if x.isdigit()]


def _photo_name(photo_id: Any) -> str:
    return str((state.row("CollectPhoto", photo_id) or {}).get("name") or f"相片{photo_id}")


class _Round:
    """一次灵宠采集：到时间的采集位一起领，再一起原样重派，攒着备注和收获。"""

    def __init__(self, ctx: TaskContext, data: Mapping[str, Any], now: int) -> None:
        self.ctx, self.data, self.now = ctx, data, now
        self.notes: list[str] = []
        self.done = 0
        self.gains, self.claimed, self.photos = dungeon.Gains(), 0, 0  # 本次领取的材料、领取次数、获得的相片数
        self.album = _album(ctx.info)

    def full_notes(self) -> list[str]:
        out, seen = [], set()
        for pos in range(SLOTS):
            rec = _slot(self.data, pos)
            cid = state.num(rec.get("collectId")) if rec else None
            ids = _photo_ids(cid)
            if ids and cid not in seen and all(i in self.album for i in ids):
                seen.add(cid)
                name = (state.row("Collect", cid) or {}).get("name") or cid
                out.append(f"【{name}】的 {len(ids)} 张相片已集齐，请切换采集材料（采集位 {pos + 1}）")
        return out

    def summary(self) -> list[str]:
        """领取结果：领了几个采集位、获得 材料×数量、相片×N。一次都没领取就不写。"""
        if not self.claimed:
            return []
        out = [f"领了 {self.claimed} 个采集位", *([gained(self.gains.text())] if self.gains.items else [])]
        out.append(gained(f"相片×{self.photos}") if self.photos else fold("这次没得到相片"))
        return out

    def finish(self, extra: str = "") -> TaskResult:
        full = self.full_notes()
        self.notes.extend(full)
        text = "；".join(self.summary() + self.notes + ([extra] if extra else []))
        if self.ctx.stopped:  # 中途停止：领 / 派了一部分 = 受阻，一个没动 = 跳过
            status = BLOCKED if self.done or self.claimed else SKIPPED
        else:
            status = SUBMITTED if self.done else (BLOCKED if extra else SKIPPED)
        return TaskResult(ID, status, text or "当前没有可领取的采集位", todo="；".join(full))

    def due(self) -> tuple[list[tuple[int, int, str, int]], list[tuple[int, int, str, int]], str]:
        """看一遍各采集位。返回 (要先领取的, 领过了只要重派的, 必须停止的原因)；每一项是 (位置, 材料, 宠物, 档位)。"""
        ripe, idle = [], []
        for pos in range(SLOTS):
            rec = _slot(self.data, pos)
            if not rec:
                continue
            reward, cid, gear = state.num(rec.get("reward")), state.num(rec.get("collectId")), state.num(rec.get("gear"))
            pet, finish_at = str(rec.get("petEntityId") or ""), state.seconds(rec.get("finishTime"))
            if not cid or cid <= 0 or gear not in (0, 1, 2) or not pet or reward is None:
                return ripe, idle, f"采集位 {pos + 1} 数据不完整，已停止"
            if reward != 0:
                idle.append((pos, cid, pet, gear))
            elif finish_at is None:
                return ripe, idle, f"采集位 {pos + 1} 缺少结束时间，已停止"
            elif finish_at > self.now:
                self.notes.append(f"采集位 {pos + 1} 仍在进行")
            else:
                ripe.append((pos, cid, pet, gear))
        return ripe, idle, ""

    def claim(self, ripe: list[tuple[int, int, str, int]]) -> tuple[list[tuple[int, int, str, int]], str]:
        """领取；返回 (确认领到、可以重派的, 出的问题)。一个没领到不影响别的。"""
        ctx, good, why = self.ctx, [], ""
        replies = ctx.session.request_many(ROUTE_REWARD, [{"pos": pos, "double": 0, "must": 0} for pos, *_ in ripe])
        pushes = ctx.session.drain_pushes()
        self.gains.add([r for r in replies if not isinstance(r, Exception)], pushes)
        for item, resp in zip(ripe, replies):
            pos, cid = item[:2]
            if isinstance(resp, Exception):
                why = why or f"采集位 {pos + 1} 领取失败：{resp}"
                continue
            self.claimed += 1
            self.album.update(_album(resp))
            photo = state.num(resp.get("photoId")) if isinstance(resp, Mapping) else None
            if photo and photo > 0:
                self.album.setdefault(str(photo), True)
                ids = _photo_ids(cid)
                self.photos += 1
                ctx.log(f"采集位 {pos + 1} 获得相片「{_photo_name(photo)}」（本材料 {sum(i in self.album for i in ids)}/{len(ids) or 6}）")
            updated = _slots(resp) or _slots(pushes)
            after = _slot(updated, pos)
            if not after or state.num(after.get("reward")) == 0:
                why = why or f"采集位 {pos + 1} 领取响应未确认已领取，不重复领取或派遣"
                continue
            self.keep(pos, after)
            good.append(item)
        return good, why

    def keep(self, pos: int, rec: Mapping[str, Any]) -> None:
        self.data = {**{k: v for k, v in self.data.items() if str(k) != str(pos)}, str(pos): rec}

    def dispatch(self, items: list[tuple[int, int, str, int]]) -> str:
        """同一只宠物、同一档位重新派出去；返回出的问题。"""
        out = {str(o.get("petEntityId") or "") for q in range(SLOTS) if (o := _slot(self.data, q)) and state.num(o.get("reward")) == 0}
        going, why = [], ""
        for item in sorted(items):
            pos, _cid, pet, _gear = item
            if pet in out:
                self.done += 1
                self.notes.append(f"采集位 {pos + 1} 宠物被其他采集位占用，未重派")
                continue
            out.add(pet)
            going.append(item)
        replies = self.ctx.session.request_many(ROUTE_COLLECT, [{"collectId": cid, "entityId": pet, "gear": gear, "pos": pos}
                                                                for pos, cid, pet, gear in going])
        for (pos, _cid, pet, _gear), resp in zip(going, replies):
            if isinstance(resp, Exception):
                why = why or f"采集位 {pos + 1} 重派失败：{resp}"
                continue
            after = _slot(_slots(resp), pos)
            if not after or state.num(after.get("reward")) != 0 or str(after.get("petEntityId") or "") != pet:
                why = why or f"采集位 {pos + 1} 派遣响应未确认开始采集，已停止"
                continue
            self.keep(pos, after)
            self.done += 1
        return why

    def go(self) -> TaskResult:
        ripe, idle, broken = self.due()
        if self.ctx.stopped:
            return self.finish("已被用户停止")
        good, unclaimed = self.claim(ripe)
        if self.ctx.stopped:
            return self.finish("用户停止，未重派")
        undone = self.dispatch(good + idle)
        return self.finish("；".join(filter(None, (unclaimed, undone, broken))))


@task(ID, "灵宠采集", writes={ROUTE_COLLECT, ROUTE_REWARD}, recheck=True)
def run(ctx: TaskContext) -> TaskResult:
    data, now = _slots(ctx.info), ctx.now
    if data is None:
        return TaskResult(ID, BLOCKED, "读不到采集位（collectData），没有领取也没有派遣")
    if now is None:
        return TaskResult(ID, BLOCKED, "没有取得服务器时间，无法判断采集是否完成")
    return _Round(ctx, data, now).go()
