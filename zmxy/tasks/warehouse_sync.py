"""同物归库：把背包里和仓库已有的同种道具合并存进仓库（仓库界面的“同物归库/同步”按钮，operateType=1）。

不是界面上的任务（不用 ``@task`` 注册，没有开关）：日常页底部的“同物归库”开关打开后，由 ``runner._AccountRun`` 在任务之间调用；
打副本时要捡的东西背包放不下，也先归一次（``runner._AccountRun.make_room``，什么时候归见 ``bagroom``）。
服务器返回 ``moved``（合并的道具 [{id, count}]），为空 = 没有相同道具。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping

from .. import dungeon, state
from ..core import SKIPPED, SUBMITTED, Session, TaskContext, TaskResult, TaskSpec

ID = "同物归库"
ROUTE = "scene.recordHandler.syncBagAndWarehouse"
BAG_TO_WAREHOUSE = 1  # operateType：1 = 背包合并至仓库，2 = 仓库合并至背包


def sync(link: TaskContext | Session) -> Counter:
    """归一次库，返回移进仓库的道具 {编号: 数量}。"""
    resp = link.request(ROUTE, {"operateType": BAG_TO_WAREHOUSE})
    rows = resp.get("moved") if isinstance(resp, Mapping) else None
    moved: Counter = Counter()
    for item in rows if isinstance(rows, list) else ():
        if isinstance(item, Mapping):
            moved[item.get("id")] += state.num(item.get("count")) or 0
    return moved


def told(moved: Mapping) -> str:
    parts = [f"{dungeon.item_name(i) or '没名字的道具' + str(i)}×{n}" for i, n in moved.items()]
    return f"归库 {len(parts)} 种道具：{'、'.join(parts)}"


def run(ctx: TaskContext) -> TaskResult:
    moved = sync(ctx)
    return TaskResult(ID, SUBMITTED, told(moved)) if moved else TaskResult(ID, SKIPPED, "没有能归库的道具")


SPEC = TaskSpec(ID, ID, run, writes=frozenset({ROUTE}))
