"""造梦迷宫（日常页）：挑战别人上传的迷宫，只打能拿奖励的。

顺序：① 推荐榜（type 80）的迷宫，可能给元宝（同一迷宫只有一次奖励）；② 标准榜（90）/ 随机榜（110）里热度 ≥ 500
且通关率 < 10% 的迷宫，可能给迷宫币（客户端“迷宫说明”第 7 条）。迷宫币拿满每日上限（50）就整个结束；元宝满了只是不再打推荐榜那一类。

流程（客户端 FMRankView / FMProxy / FMGameView）：``userMazeHandler.getRank {page,type}`` 取榜 → ``getMazeData {uid,pos}`` 取地图
→ 校验房间传送门图（起点房间 1 能走到出口门 12000；入口门 11000 是客户端自己造的虚拟房间，不在服务器地图里）→
``beginChallenge {uid,pos}`` → ``endChallenge {type:"game pass", win:true, criticism:{0:0,1:0,2:0}}``
（客户端通关后的原样提交，三个评价没点选就是 0）。奖励只认响应里的 ``give``（``subType`` 为 ``yuanbao`` / ``freeMazeMoney``）。
``beginChallenge`` 之后任何失败都不重发结算。
被顶号打断（recheck）：挑战不花任何东西，重跑按重新登录的今日元宝 / 迷宫币已得数重算还能拿多少；
重打同一个迷宫也不会多给奖励（同一迷宫只有一次奖励）。
"""

from __future__ import annotations

import json
from typing import Any, Mapping

from .. import dungeon, protocol as p, state
from ..core import BLOCKED, SKIPPED, SUBMITTED, TaskContext, TaskResult, task

ID = "free_maze"
R_RANK = "scene.userMazeHandler.getRank"
R_DATA = "scene.userMazeHandler.getMazeData"
R_BEGIN = "scene.userMazeHandler.beginChallenge"
R_END = "scene.userMazeHandler.endChallenge"
RECOMMEND_RANK, STANDARD_RANK, RANDOM_RANK = 80, 90, 110
EXIT_DOOR = 12000
END_BODY = {"type": "game pass", "win": True, "criticism": {"0": 0, "1": 0, "2": 0}}
YUANBAO_MAX = 200  # FreeMazeCommon.yuanbaoDayMax：每日元宝上限（推荐榜上的迷宫数量有限，有就打，没有不强求）
COIN_MAX = 50  # FreeMazeCommon.freeMazeMoneyMax：每日迷宫币上限
HEAT_MIN = 500  # 迷宫说明：挑战的迷宫热度（挑战总数 inCnt）要达到 500
PASS_MAX = 0.10  # 通关率要小于 10%
COIN_EACH = 10  # 掉迷宫币时一个给这么多：只用来估一次打几个
MAX_PAGES = 4  # 每个榜最多翻几页
MAX_CHALLENGES = 30  # 一次执行最多打几个（掉落是概率的，不能无限打）
AHEAD = 6  # 地图一次读后面几个（每天一般打五六个就满了）
MAX_DRY = 6  # 连续这么多个都没掉奖励就停（多半是推荐榜已经打过、同一迷宫不再给奖励，或今日已满）


def _rows(value: Any, depth: int = 6) -> list[Mapping[str, Any]]:
    """榜单行：list 里的 dict，且至少有一行带 uid 和 pos（或 _id）。"""
    if depth < 0:
        return []
    if isinstance(value, list):
        rows = [r for r in value if isinstance(r, Mapping)]
        if any(state.num(r.get("uid")) is not None and (state.num(r.get("pos")) is not None or r.get("_id")) for r in rows):
            return rows
        children = value
    elif isinstance(value, Mapping):
        children = list(value.values())
    else:
        return []
    for child in children:
        if found := _rows(child, depth - 1):
            return found
    return []


def target(row: Mapping[str, Any]) -> tuple[int, int, str] | None:
    uid, pos = state.num(row.get("uid")), state.num(row.get("pos"))
    if pos is None and row.get("_id"):  # "uid_pos"
        parts = str(row["_id"]).split("_")
        if len(parts) >= 2:
            uid, pos = uid if uid is not None else state.num(parts[0]), state.num(parts[1])
    if uid is None or uid <= 0 or pos is None or pos < 0:
        return None
    return uid, pos, str(row.get("name") or f"迷宫 {uid}_{pos}")


def pays_coin(row: Mapping[str, Any]) -> bool:
    """榜单行里的热度和通关率满足迷宫币条件；行里没有挑战数据 = 不确定 = 不打。"""
    inn, out = state.num(row.get("inCnt")), state.num(row.get("outCnt"))
    if inn is None or inn < HEAT_MIN or out is None or out < 0:
        return False
    return out / inn < PASS_MAX


def route_ok(raw: Any) -> str | None:
    """地图可通关返回 None，否则是原因。"""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return "地图 data 不是有效 JSON"
    if not isinstance(raw, Mapping):
        return "地图 data 不是房间对象"
    rooms = {}
    for key, room in raw.items():
        room_id = state.num(room.get("roomId", key)) if isinstance(room, Mapping) else None
        if room_id and room_id > 0:
            rooms[room_id] = room
    if 1 not in rooms:
        return "地图缺少起始房间 1"
    graph: dict[int, set[int]] = {r: set() for r in rooms}
    exits: set[int] = set()
    for room_id, room in rooms.items():
        doors = room.get("door")
        for door in (doors.values() if isinstance(doors, Mapping) else doors if isinstance(doors, list) else []):
            dest = state.num(door.get("id")) if isinstance(door, Mapping) else None
            if dest == EXIT_DOOR:
                exits.add(room_id)
            elif dest in rooms:
                graph[room_id].add(dest)
    reached, pending = {1}, [1]
    while pending:
        for nxt in graph[pending.pop()] - reached:
            reached.add(nxt)
            pending.append(nxt)
    if not exits:
        return "地图没有出口门"
    return None if reached & exits else "起点房间无法到达出口"


def _label(maze: tuple[int, int, str]) -> str:
    uid, pos, name = maze
    return f"{name}({uid}_{pos})"


def _boards(ctx: TaskContext, *wants: tuple[int, int]) -> list[list[Mapping[str, Any]]]:
    """几个榜的行，顺序同 wants（(榜, 页数)）。所有页一起发（getRank 只是查榜，多读几页没有影响），
    每个榜照样从第 1 页往后收，遇到空页或被拒的页就到此为止（读不到就当空榜，不算错误）。
    连接断了、被顶号会抛 AllianceError：一起发时分不清断在哪一页，不能说成“榜里没有”。"""
    replies = iter(ctx.read_many([(R_RANK, {"page": page, "type": rank}) for rank, pages in wants for page in range(1, pages + 1)]))
    out: list[list[Mapping[str, Any]]] = []
    for _, pages in wants:
        board: list[Mapping[str, Any]] = []
        for reply in [next(replies) for _ in range(pages)]:
            rows = [] if isinstance(reply, p.AllianceError) else _rows(reply)
            if not rows:
                break
            board += rows
        out.append(board)
    return out


def _left_after(cap: int, reported: int | None, left: int, gained: int) -> int:
    """结算后还能拿多少：服务器报了今日已得数就以它为准（客户端也是这样更新的），否则按掉落累减。"""
    if reported is not None and reported >= 0:
        return max(0, cap - reported)
    return max(0, left - gained)


class Gave:
    """今日还能拿多少元宝 / 迷宫币（登录信息里的已得数 - 本次已得）。"""

    def __init__(self, info: Any) -> None:
        yuanbao = state.used(info, "userMazeYuanbao")
        coin = state.used(info, "userMazeMoney")
        self.valid = yuanbao is not None and coin is not None
        self.yuanbao = max(0, YUANBAO_MAX - yuanbao) if yuanbao is not None else 0
        self.coin = max(0, COIN_MAX - coin) if coin is not None else 0

    def take(self, gains: dungeon.Gains, response: Any) -> None:
        yuanbao, coin = (state.num(state.find(response, k, depth=6)) for k in ("userMazeYuanbao", "userMazeMoney"))
        self.yuanbao = _left_after(YUANBAO_MAX, yuanbao, self.yuanbao, int(gains.items.get("yuanbao", 0)))
        self.coin = _left_after(COIN_MAX, coin, self.coin, int(gains.items.get("freeMazeMoney", 0)))


def _candidates(ctx: TaskContext, me: int, left: Gave) -> list[tuple[int, int, str]]:
    """按优先级排好的目标：推荐榜（元宝没满时）在前，其后是满足迷宫币条件的（迷宫币没满时）。"""
    seen: set[tuple[int, int]] = set()
    ordered: list[tuple[int, int, str]] = []

    def add(rows: list[Mapping[str, Any]], keep) -> None:
        for row in rows:
            t = target(row)
            if t and t[0] != me and (t[0], t[1]) not in seen and keep(row):
                seen.add((t[0], t[1]))
                ordered.append(t)

    coin_boards = ((STANDARD_RANK, MAX_PAGES), (RANDOM_RANK, 1)) if left.coin else ()
    recommended, *others = _boards(ctx, (RECOMMEND_RANK, MAX_PAGES), *coin_boards)
    if left.yuanbao:
        add(recommended, lambda row: True)
    if left.coin:
        add(recommended, pays_coin)
        for board in others:
            add(board, pays_coin)
    return ordered


def _closed(shown: Any) -> str | None:
    """读地图的回复（被拒的是 AllianceError 对象）能不能打：能打返回 None，否则是原因。"""
    if isinstance(shown, Exception):
        return f"读取地图失败：{shown}"
    maze = shown.get("data")
    if not isinstance(maze, Mapping):
        return "服务器没有返回地图数据"
    why = route_ok(maze.get("data"))
    return why and f"{why}，未挑战"


def challenge(ctx: TaskContext, mazes: list[tuple[int, int, str]]) -> list[tuple[Any, Any]]:
    """这几个迷宫的开打、结算一起发，返回每个的 (开打, 结算) 应答，被拒的是 AllianceError 对象。

    2026-12-23 账号1 存档1 实测：4 个一起发 0.12 秒（逐个打每个 0.2 秒），每次结算回的都是自己那个迷宫。
    当时当天的迷宫币已经领满，没看到一起发时怎么给币；够没够只看服务器报的今日已得数，少给了会接着打。
    """
    replies = ctx.session.request_mixed([item for uid, pos, _ in mazes for item in ((R_BEGIN, {"uid": uid, "pos": pos}), (R_END, END_BODY))])
    return list(zip(replies[::2], replies[1::2]))


@task(ID, "造梦迷宫", reads={R_RANK, R_DATA}, writes={R_BEGIN, R_END}, recheck=True)
def run(ctx: TaskContext) -> TaskResult:
    me = state.num(ctx.info.get("uid"))
    if me is None:
        return TaskResult(ID, BLOCKED, "无法确认当前角色 UID，未选择目标")
    left = Gave(ctx.info)
    if not left.valid:
        return TaskResult(ID, BLOCKED, "无法确认今日迷宫奖励计数，未挑战")
    if not left.coin:
        return TaskResult(ID, SKIPPED, "今日迷宫币已达上限")
    targets = _candidates(ctx, me, left)
    if not targets:
        return TaskResult(ID, SKIPPED, "榜里没有能拿奖励的他人迷宫，不强求")
    total, notes, skipped = dungeon.Gains(), [], 0
    done = dry = at = 0
    maps: list[Any] = []  # 和 targets 对齐：已经读回来的地图
    while left.coin and not notes and not ctx.stopped:  # 迷宫币拿满 50 就停，不再为元宝继续打
        want = min(-(-left.coin // COIN_EACH), MAX_CHALLENGES - done, MAX_DRY - dry)
        mazes: list[tuple[int, int, str]] = []
        while len(mazes) < want and at < len(targets):
            if at == len(maps):
                try:
                    maps += ctx.read_many([(R_DATA, {"uid": uid, "pos": pos}) for uid, pos, _ in targets[at:at + AHEAD]])
                except p.AllianceError as exc:
                    notes.append(str(exc))
                    break
            if why := _closed(maps[at]):
                skipped += 1
                ctx.log(f"造梦迷宫 跳过：{_label(targets[at])} {why}")
            else:
                mazes.append(targets[at])
            at += 1
        if not mazes or notes:
            break
        for maze, (begun, ended) in zip(mazes, challenge(ctx, mazes)):
            if isinstance(begun, Exception):
                skipped += 1
                ctx.log(f"造梦迷宫 跳过：{_label(maze)} 开始失败：{begun}")
                continue
            if isinstance(ended, Exception):
                notes.append(f"已开始挑战 {_label(maze)}，结算失败：{ended}；不重发结算")
                continue
            gains = dungeon.Gains()
            gains.add(ended, [])
            done += 1
            dry = 0 if gains.items else dry + 1
            total.items.update(gains.items)
            left.take(gains, ended)
            ctx.log(f"造梦迷宫 {done}：{_label(maze)}" + (dungeon.gain_note(gains) or "（没掉奖励）"))
    if not done:
        return TaskResult(ID, BLOCKED, notes[0] if notes else f"没有挑战成功（跳过 {skipped} 个）")
    head = f"挑战 {done} 个" + (f"，跳过 {skipped} 个" if skipped else "")
    return TaskResult(ID, SUBMITTED, "；".join([head + (dungeon.gain_note(total) or "；没有掉落奖励"), *notes]))
