"""妖王帖：只用普通招募（id=1）的免费次数，受每日上限与背包空位限制；不用招募券。

被顶号打断（recheck）：重跑时已重新登录，按服务器的 ``freeNum_1`` / ``limit_1`` 重算还能招几次，被打断的那次算了就少招一次。"""

from __future__ import annotations

from .. import dungeon, protocol as p, state
from ..core import BAG_FULL_HINT, BLOCKED, PAUSED, SKIPPED, SUBMITTED, TaskContext, TaskResult, task

ID = "monster_card"
ROUTE = "scene.monsterCardHandler.lottery"
MAX_RUNS = 50
SPARE_SLOTS = 60  # 登录时的空位有这么多，就不为核对空位重新登录（前面的任务占不掉这么多格；真满了服务器会拒绝）


def _empty_slots(info) -> int | None:
    """普通物品栏空位：isConsume!=1 的已知物品按 id 合并占格。"""
    bag = info.get("bag") if isinstance(info, dict) else None
    items = bag.get("item") if isinstance(bag, dict) else None
    size = state.num(bag.get("itemBagMax")) if isinstance(bag, dict) else None
    if isinstance(items, dict):
        items = list(items.values())
    if not isinstance(items, list) or size is None or size < 0:
        return None
    ids = set()
    for it in items:
        iid = state.num(it.get("id", it.get("itemId"))) if isinstance(it, dict) else None
        prop = state.row("Prop", iid) if iid else None
        if not prop:
            return None
        is_consume = state.num(prop.get("isConsume"))
        if is_consume is None:
            return None
        if is_consume != 1:
            ids.add(iid)
    return max(0, size - len(ids))


@task(ID, "妖王帖", writes={ROUTE}, spends={ROUTE}, recheck=True)
def run(ctx: TaskContext) -> TaskResult:
    row = state.row("MonsterCardLottery", 1)
    if not row or row.get("consume_type") != "item":
        return TaskResult(ID, BLOCKED, "招募配置缺失或消耗类型未确认，没有执行")
    try:
        info = ctx.reread_if_sent(ROUTE) if (_empty_slots(ctx.info) or 0) >= SPARE_SLOTS else ctx.refresh()  # 招募次数只有本任务会改
    except p.AllianceError as exc:
        return TaskResult(ID, BLOCKED, f"刷新妖王帖状态失败：{exc}，没有执行")
    free = state.by_vip(row.get("vipFreeNum"), state.vip_level(info))
    cap, per_bag = state.num(row.get("monsterCardLotteryDayNum")), state.num(row.get("bagLimit"))
    daily = state.daily(info)
    if free is None or not cap or not per_bag or per_bag <= 0 or daily is None:
        return TaskResult(ID, BLOCKED, "无法确认免费招募次数或每日上限，没有执行")
    raw = daily.get("monsterCardLottery")
    if raw is not None and not isinstance(raw, dict):
        return TaskResult(ID, BLOCKED, "妖王帖每日计数格式异常，没有执行")
    st = raw if isinstance(raw, dict) else {}  # 客户端默认空对象，空对象里的两个计数默认 0
    free_used, day_used = state.num(st.get("freeNum_1", 0)), state.num(st.get("limit_1", 0))
    if free_used is None or free_used < 0 or day_used is None or day_used < 0:
        return TaskResult(ID, BLOCKED, "无法确认妖王帖已用次数，没有执行")
    free_left = max(0, free - free_used)
    day_left = max(0, cap - day_used)
    slots = _empty_slots(info)
    if slots is None:
        return TaskResult(ID, BLOCKED, "背包数据不完整，无法确认空位，没有执行")
    runs = min(MAX_RUNS, free_left, day_left, slots // per_bag)
    if runs <= 0:
        if slots < per_bag and free_left > 0 and day_left > 0:  # 还有次数却因背包没空位招不了
            return TaskResult(ID, PAUSED, BAG_FULL_HINT + "（招募需要空位，没有执行）")
        why = "背包空间不足" if slots < per_bag else "今日次数已用完" if day_left <= 0 else "免费招募次数已用完"
        return TaskResult(ID, SKIPPED, f"{why}，没有执行（不使用招募券）")
    if ctx.stopped:
        return TaskResult(ID, SKIPPED, "用户停止，未开始招募")
    replies = ctx.session.request_many(ROUTE, [{"id": 1}] * runs)  # 次数、空位上面都算好了，几次一起发
    good = [r for r in replies if not isinstance(r, Exception)]
    gains = dungeon.Gains()
    gains.add(good, ctx.session.drain_pushes())
    why = next((str(r) for r in replies if isinstance(r, Exception)), "")
    if not good:
        return TaskResult(ID, BLOCKED, f"招募失败：{why}")
    return TaskResult(ID, SUBMITTED, f"招募 {len(good)}/{runs} 次{f'，其余被拒：{why}' if why else ''}{dungeon.gain_note(gains)}")
