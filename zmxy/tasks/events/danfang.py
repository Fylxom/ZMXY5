"""上古丹方（炼丹活动，活动页；2026-12 是 Activity 2092，12/10～1/4）。

对照客户端 v4850 ``modules/danFang``（DanFangProxy / DanFangModule / DanFangMediator）和 ``DanFangManager``：

* 配置：``StoveHelper[1]`` 给活动 id、四种材料 ``propId``（火焰花、回灵赤果、龙血芝、玄天青藤，顺序就是炼制时的顺序）、
  各级丹炉一次最多投入几个材料 ``inputPropMaxNum``、各级有几个丹方 ``danFangNum``。
* 丹方：``Stove`` 表每行一个丹方，``stoveLevel`` 是要几级丹炉，``propNum`` 按地心火（``fireLevel`` 0～5）分 6 段，
  每段是四种材料各放几个。放对了数量就炼成（得 ``successProp``），放错得药渣（``StoveHelper.failProp``）。
  所以配方直接从表里取，不用试。
* 状态：进角信息和 ``getStove`` 回复里的 ``stove = {fire, level, openStove{丹方 id: …}, openTime}``。地心火每 2 小时变一次，
  要重新 ``getStove`` 才是新的（活动说明：需重开活动界面），所以每次炼制前都读一次。``openStove`` 里有的 = 已炼成过。
* 炼制：``stoveRefine {items:[四种材料各几个]}``，服务器按数量和当前地心火认是哪个丹方。花点券请大师炼
  （``stoveRefine_ticket``）、花点券跳过丹炉升级（``stoveRefineCancelCD``）**这里从不发**。
* 升级：当前等级的丹方全部炼成后 ``stoveUpgrade {}``（不花东西），次日零点升好，升级期间（``openTime`` 没到）不能炼制。
* 材料不够：打开一个灵药材料包（``useItem``，火焰花、龙血芝、回灵赤果、玄天青藤各 30 个，副本掉落）。
* 任务：``StoveTask``（label 90，每个丹方炼成 1 次给一份奖励），info.quest 里 status==2 的直接 ``commitQuest``（DanRewardMediator）。
* 出售（用户 2026-12-15：背包里炼出来的丹全部卖掉）：``sellObject {count, type:"item", id}``（SellItemCmd，背包里右键出售），换灵魂。
  卖哪些只认 ``Stove.successProp``（15 种丹），而且 Prop 表里要写着来源上古丹方、能出售；药渣（``failProp``）不是丹，不卖。
  只卖背包（``bag.item``），不动仓库。

只炼还没炼成过的丹方：炼过的再炼只得丹药（拿去卖），不浪费材料。材料来自噩梦、九宫玄塔、天树王、十殿阎罗，所以排在后面（``last``）。
被顶号打断（recheck）：每一步之前都重读丹炉和背包，炼成的不会再炼，开过的材料包按背包数来。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ... import api, data, dungeon, localbag, protocol as p, quest, state
from ...core import BLOCKED, SKIPPED, SUBMITTED, TaskContext, TaskResult, UncertainOutcome, task
from ..rewards import record

ID = "danfang"
R_INFO = "scene.activityHandler.getStove"
R_MAKE = "scene.activityHandler.stoveRefine"
R_UPGRADE = "scene.activityHandler.stoveUpgrade"
R_SELL = "scene.itemHandler.sellObject"
BAG = 101097182  # 灵药材料包（DropSvr 8028“上古丹方-灵药包”）
MAX_STEPS = 60  # 一次执行最多炼几次，只防死循环（丹方一共 15 个）


def helper() -> Mapping[str, Any]:
    try:
        return state.row("StoveHelper", 1) or {}
    except data.DataError:
        return {}


def is_open(now: int | None) -> bool:
    return state.config_open(helper(), now)


def _list(text: Any, sep: str) -> list[str]:
    return [x for x in str(text or "").split(sep)] if text not in (None, "") else []


def recipes() -> dict[int, Mapping[str, Any]]:
    return {i: r for r in state.table_rows("Stove") if (i := state.num(r.get("id"))) is not None}


def recipe(row: Mapping[str, Any], fire: int) -> list[int] | None:
    """这个丹方在这个地心火下四种材料各放几个；表里对不上 = None。"""
    fires = [state.num(x) for x in _list(row.get("fireLevel"), ";")]
    parts = _list(row.get("propNum"), ";")
    if fire not in fires or len(parts) != len(fires):
        return None
    counts = [state.num(x) for x in parts[fires.index(fire)].split(",")]
    return counts if len(counts) == 4 and all(c is not None and c >= 0 for c in counts) else None


def by_level(text: Any, level: int) -> int | None:
    parts = _list(text, ";")
    return state.num(parts[level - 1]) if 1 <= level <= len(parts) else None


def _stove(value: Any) -> dict[str, Any] | None:
    """stove 段：火候、丹炉等级、已炼成的丹方、升级完成时间。缺一样 = None。"""
    if not isinstance(value, Mapping):
        return None
    fire, level = state.num(value.get("fire")), state.num(value.get("level"))
    made = value.get("openStove")
    if made is None:
        made = {}
    if fire is None or level is None or level < 1 or not isinstance(made, Mapping):
        return None
    return {"fire": fire, "level": level, "made": {i for k, v in made.items() if v and (i := state.num(k)) is not None},
            "until": state.num(value.get("openTime")) or 0}


def upgrading(stove: Mapping[str, Any], now: int) -> bool:
    until = stove["until"]
    if until > 10 ** 11:  # 毫秒
        until //= 1000
    return until > now


def todo(rows: Mapping[int, Mapping[str, Any]], stove: Mapping[str, Any]) -> list[int]:
    """当前丹炉等级能炼、还没炼成过的丹方，按 id。"""
    return sorted(i for i, r in rows.items() if i not in stove["made"] and (state.num(r.get("stoveLevel")) or 99) <= stove["level"])


def can_upgrade(rows: Mapping[int, Mapping[str, Any]], stove: Mapping[str, Any], cfg: Mapping[str, Any]) -> bool:
    """客户端 DanFangManager.canUpgrade：没到最高级，且这一级的丹方炼成数 == danFangNum。"""
    levels = [state.num(x) for x in _list(cfg.get("stoveLevel"), ";")]
    top, need = max((x for x in levels if x is not None), default=0), by_level(cfg.get("danFangNum"), stove["level"])
    have = sum(1 for i in stove["made"] if state.num((rows.get(i) or {}).get("stoveLevel")) == stove["level"])
    return stove["level"] < top and need is not None and have == need


def products() -> dict[int, str]:
    """炼出来的丹：Stove 表的成品，且 Prop 表里来源是上古丹方、能出售、名字是“…丹”（药渣等别的东西不算）。"""
    fail = state.num(helper().get("failProp"))
    out = {}
    for row in recipes().values():
        pid = state.num(row.get("successProp"))
        prop = (state.row("Prop", pid) if pid is not None else None) or {}
        name = str(prop.get("name") or "")
        if (pid is not None and pid != fail and state.num(prop.get("isSell")) == 1 and name.endswith("丹")
                and "上古丹方" in str(prop.get("describe") or "")):
            out[pid] = name
    return out


def ready_tasks(info: Mapping[str, Any], aid: int) -> dict[int, str] | None:
    status = quest.status(info)
    if status is None:
        return None
    return {int(r["id"]): str(r.get("name") or r["id"]) for r in state.table_rows("StoveTask")
            if state.num(r.get("activityId")) == aid and status.get(state.num(r.get("id"))) == quest.READY}


class _Run:
    def __init__(self, ctx: TaskContext, cfg: Mapping[str, Any], aid: int, props: list[int]) -> None:
        self.ctx, self.cfg, self.aid, self.props, self.rows = ctx, cfg, aid, props, recipes()
        self.names = {pid: str((state.row("Prop", pid) or {}).get("name") or pid) for pid in props}
        self.gains = dungeon.Gains()
        self.made: list[str] = []
        self.bags = 0
        self.upgraded = ""
        self.claimed: list[str] = []
        self.sold: list[str] = []
        self.refused: list[str] = []
        self.stop = ""  # 做不下去的原因（→ 没做完）
        self.no_quests = ""  # 读不到任务列表：不影响炼制，结果记没做完
        self.end = ""  # 正常停下的原因（材料不够、丹炉升级中、全部炼成）

    def read_stove(self) -> dict[str, Any]:
        reply = self.ctx.request(R_INFO, {})
        stove = _stove(reply.get("stove"))
        if stove is None:
            raise dungeon.Stop("服务器没有返回丹炉状态（地心火、丹炉等级、已炼成的丹方），未炼制")
        if isinstance(self.ctx.info, dict):
            self.ctx.info["stove"] = dict(reply["stove"])
        return stove

    def nothing_to_brew(self) -> bool:
        """丹炉在升级，或能炼的都炼成了、也不能升级。"""
        stove = self.read_stove()
        return upgrading(stove, self.ctx.now) or not (todo(self.rows, stove) or can_upgrade(self.rows, stove, self.cfg))

    def short(self, need: list[int]) -> dict[int, int] | None:
        """还差哪些材料、各差几个；背包读不出 = None。"""
        out = {}
        for pid, n in zip(self.props, need):
            have = state.bag_count(self.ctx.info, pid)
            if have is None:
                return None
            if have < n:
                out[pid] = n - have
        return out

    def open_bag(self) -> bool:
        """打开一个灵药材料包；没有包 = False。"""
        have = state.bag_count(self.ctx.info, BAG)
        if not have:
            return False
        reply = api.use_item(self.ctx.request, BAG)
        note = record(self.ctx, self.gains, reply)
        self.bags += 1
        self.ctx.log(f"打开灵药材料包{note}")
        ok = localbag.apply_lists(self.ctx.info, reply)
        if ok and localbag.spent(reply, BAG) == 0:  # 回复只给了材料：包自己扣掉
            ok = localbag.add_item(self.ctx.info, BAG, -1)
        if not ok:
            self.ctx.refresh()  # 回复没认全：重读背包
        return True

    def brew(self) -> None:
        ctx = self.ctx
        for _ in range(MAX_STEPS):
            if ctx.stopped or ctx.winding:
                self.stop = "用户停止"
                return
            stove = self.read_stove()  # 地心火会变：每次炼之前都重读
            if upgrading(stove, ctx.now):
                self.end = f"丹炉正在升到 {stove['level'] + 1} 级，次日零点升好后才能接着炼"
                return
            left = todo(self.rows, stove)
            if not left:
                if can_upgrade(self.rows, stove, self.cfg):
                    reply = ctx.request(R_UPGRADE, {})
                    record(ctx, self.gains, reply)
                    self.upgraded = f"丹炉 {stove['level']} 级的丹方全部炼成，已升级（次日零点升到 {stove['level'] + 1} 级）"
                    ctx.log(self.upgraded)
                else:
                    self.end = "能炼的丹方都已炼成"
                return
            ident = left[0]
            row = self.rows[ident]
            name = str(row.get("name") or ident)
            need = recipe(row, stove["fire"])
            limit = by_level(self.cfg.get("inputPropMaxNum"), stove["level"])
            if need is None or limit is None:
                self.stop = f"「{name}」在地心火 {stove['fire']} 下的配方或丹炉投料上限在表里读不出，未炼制"
                return
            if sum(need) > limit:
                self.stop = f"「{name}」配方要 {sum(need)} 个材料，超过 {stove['level']} 级丹炉上限 {limit}，表对不上，未炼制"
                return
            lack = self.short(need)
            if lack is None:
                self.stop = "读不到背包里的材料数，未炼制"
                return
            if lack:
                if self.open_bag():
                    lack = self.short(need)
                if lack is None:
                    self.stop = "读不到背包里的材料数，未炼制"
                    return
                if lack:
                    self.end = f"材料不够炼「{name}」（还差 " + "、".join(f"{self.names[k]} {v}" for k, v in lack.items()) + "），也没有灵药材料包了"
                    return
            ctx.log(f"炼制「{name}」：" + "、".join(f"{self.names[k]} ×{n}" for k, n in zip(self.props, need)))
            reply = ctx.request(R_MAKE, {"items": need})
            note = record(ctx, self.gains, reply)
            if isinstance(ctx.info, dict) and isinstance(reply.get("stove"), Mapping):
                ctx.info["stove"] = dict(reply["stove"])
            if not localbag.apply_lists(ctx.info, reply):
                ctx.refresh()
            got = {state.num(g.get("subType", g.get("id"))) for g in reply.get("give") or [] if isinstance(g, Mapping)}
            if not reply.get("success") or state.num(row.get("successProp")) not in got:
                # 放对数量却没炼成：配方和服务器对不上，再炼只会白白变药渣
                self.stop = f"按表里的配方炼「{name}」没有炼成{note}，配方和服务器对不上，停止炼制"
                return
            self.made.append(name)
            ctx.log(f"  炼成{note}")
        self.stop = f"已炼 {MAX_STEPS} 次，先停下"

    def claim(self) -> None:
        ready = ready_tasks(self.ctx.info, self.aid)
        if ready is None:
            self.no_quests = "服务器未返回任务列表，无法领取丹方奖励"
            return
        for qid, name in ready.items():
            if self.ctx.stopped or self.ctx.winding:
                return
            try:
                reply = quest.commit(self.ctx.request, qid)
            except p.AllianceError as exc:
                self.refused.append(f"{name}({exc})")
                continue
            note = record(self.ctx, self.gains, reply)
            self.claimed.append(name)
            self.ctx.log(f"领取丹方奖励「{name}」{note}")

    def sell(self) -> None:
        """背包里炼出来的丹全部卖掉。"""
        goods = products()
        if not goods:
            self.stop = self.stop or "数据表里认不出上古丹方炼出的丹，没有出售"
            return
        for pid, name in goods.items():
            if self.ctx.stopped or self.ctx.winding:
                return
            have = state.bag_count(self.ctx.info, pid)
            if have is None:
                self.stop = self.stop or "读不到背包，没有出售丹药"
                return
            if have <= 0:
                continue
            try:
                reply = self.ctx.request(R_SELL, {"count": have, "type": "item", "id": str(pid)})
            except p.AllianceError as exc:
                self.refused.append(f"出售{name}({exc})")
                continue
            note = record(self.ctx, self.gains, reply)
            localbag.add_item(self.ctx.info, pid, -have)
            self.sold.append(f"{name} ×{have}")
            self.ctx.log(f"出售「{name}」×{have}{note}")

    def summary(self) -> str:
        return "；".join(x for x in (
            f"炼成 {'、'.join(self.made)}" if self.made else "",
            f"打开灵药材料包 ×{self.bags}" if self.bags else "",
            self.upgraded,
            f"领了丹方奖励 {'、'.join(self.claimed)}" if self.claimed else "",
            f"卖了 {'、'.join(self.sold)}" if self.sold else "",
        ) if x) + dungeon.gain_note(self.gains)

    def result(self) -> TaskResult:
        did = bool(self.made or self.bags or self.upgraded or self.claimed or self.sold)
        text = "；".join(x for x in (self.summary(), self.end, self.stop, self.no_quests,
                                      f"领取被拒绝：{'、'.join(self.refused)}" if self.refused else "") if x)
        if self.stop == "用户停止" and not did:
            return TaskResult(ID, SKIPPED, "用户停止，未炼制")
        if self.stop or self.refused or self.no_quests:
            return TaskResult(ID, BLOCKED, text)
        return TaskResult(ID, SUBMITTED if did else SKIPPED, text)


@task(ID, "上古丹方", reads={R_INFO}, writes={R_MAKE, R_UPGRADE, R_SELL, api.R_USE_ITEM, quest.R_COMMIT}, group="活动", last=True,
      window=is_open, recheck=True)
def run(ctx: TaskContext) -> TaskResult:
    if ctx.now is None:
        return TaskResult(ID, BLOCKED, "缺少服务器时间，无法确认活动是否开放，没有执行")
    cfg = helper()
    aid = state.num(cfg.get("activityId"))
    props = [state.num(x) for x in _list(cfg.get("propId"), ",")]
    if aid is None or len(props) != 4 or None in props:
        return TaskResult(ID, BLOCKED, "StoveHelper 配置缺失（活动 id 或四种材料），没有执行")
    try:
        if not state.activity_open(aid, ctx.now):
            return TaskResult(ID, SKIPPED, "上古丹方未开放")
    except data.DataError:
        return TaskResult(ID, BLOCKED, "Activity 数据表不可读，无法确认活动是否开放，没有执行")
    job = _Run(ctx, cfg, aid, props)  # type: ignore[arg-type]
    try:
        if job.nothing_to_brew():  # 不用看材料；丹只有本任务会炼会卖，任务状态靠推送更新：登录时读的就够
            ctx.reread_if_sent(R_MAKE, R_SELL)
        else:
            ctx.refresh()  # 背包用最新的：材料是前面副本刚掉的
        job.claim()  # 上次炼成、还没领的奖励
        job.brew()
        if job.made and job.stop != "用户停止":
            ctx.refresh()
            job.claim()
        if job.stop != "用户停止":
            job.sell()
    except UncertainOutcome as exc:
        raise UncertainOutcome(f"{job.summary() or '尚未炼制'}；{exc}") from exc
    except dungeon.Stop as exc:
        job.stop = job.stop or str(exc)
    except p.AllianceError as exc:
        job.stop = job.stop or f"服务器拒绝：{exc}"
    return job.result()
