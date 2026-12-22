"""斗宠擂台竞猜（活动页）：每轮押竞猜人数比例最大的那个选手（用户 2026-12-15）。

对照客户端 v4850 ``modules/petWorldCup``（PetWorldCupProxy / PwcPKLayout.PetView / PwcManager）：

* 赛制：斗宠大会前 256 名分 16 个赛区（分区赛，``area`` 0），各赛区第一进总决赛（``area`` 1）。每个阶段 4 轮（``group`` 0～3：
  竞猜进 8 强 / 4 强 / 冠亚军争夺 / 冠军，Tips 893），每轮的选手是 ``data[group].users``（16 / 8 / 4 / 2 人，相邻两个是一场）。
* 配置：``getWorldCupConfig {}`` → ``data``（就是 PetWorldCupGroupHelper，带服务器当前的 ``area`` / ``group``）、
  ``petWorldCupData.guess``（已竞猜：``"area_group" → rid``，有这个键 = 这轮猜过了，PwcManager.canGuess）。
* 对阵：分区赛 ``getPetWorldCupAreaData {area: 0～15}``（客户端点赛区标签），总决赛 ``getPetWorldCupData {}``。
  选手 ``{rid, group: "赛区_轮", data: {name, pets, guessCnt}}``，``guessCnt`` 是竞猜人数。
* 竞猜：``guessChampion {rid}``（PetView.onClick：只有这一轮的选手能点，每轮只能猜一次），不花东西，猜对给擂台币和竞猜币。
* 时间（Tips 1262 / PwcManager.isApplyTime）：每轮“数据生成开始至 21 点”可以竞猜，即上一轮出结果、新一轮数据生成
  （``resultTime_group<轮>``，12 点）起到 ``jingcaiTime_group<轮>``（21 点）；第一轮的 resultTime 是占位的 2021 年。
  不在这段时间就不发。同一说明：14 点前布阵全员可见，19:30 布阵截止后阵容不能改，“此时竞猜结果更可预判”。
  定时的执行时间要在 12:00–20:59（timeplan.CUP_AT），范围外不执行；太早读到空对阵会当成没人猜跳过。

选人：每场两个人，竞猜人数比例 = 自己的人数 ÷ 这场两人合计；分区赛 16 个赛区一起比，取比例最大的；一样大取人数多的。
一场两人都没人猜的不算（没有比例）；全都没人猜 → 不竞猜，下次再看。
账号级（用户 2026-12-15）：一个登录账号押一次，用行上“选存档”选的存档。
被顶号打断（recheck）：重跑先读已竞猜记录，这轮猜过了就不再猜。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from ... import data, protocol as p, state
from ...core import BLOCKED, SKIPPED, SUBMITTED, TaskContext, TaskResult, task

ID = "pet_cup_guess"
R_CONFIG = "scene.petWorldCupHandler.getWorldCupConfig"
R_AREA = "scene.petWorldCupHandler.getPetWorldCupAreaData"
R_FINAL = "scene.petWorldCupHandler.getPetWorldCupData"
R_GUESS = "scene.petWorldCupHandler.guessChampion"
AREAS = 16  # 分区赛赛区数（PwcPkAreaView 标签 16 个）
SIZES = (16, 8, 4, 2)  # 每轮选手数；第 4 轮（冠军）不能猜
ROUNDS = ("进 8 强", "进 4 强", "进冠亚军争夺赛", "得冠军")
_CN = timezone(timedelta(hours=8))


def stamp(text: Any) -> int | None:
    """``2026/12/15-21:00:00`` → 时间戳（北京时间）。"""
    try:
        return int(datetime.strptime(str(text), "%Y/%m/%d-%H:%M:%S").replace(tzinfo=_CN).timestamp())
    except ValueError:
        return None


def is_open(now: int | None) -> bool:
    """活动页识别：本届（数据表里的 PetWorldCupGroupHelper）第一轮展示当天 0 点到最后一轮竞猜截止。"""
    try:
        rows = state.table_rows("PetWorldCupGroupHelper")
    except data.DataError:
        return False
    for row in rows:
        first = stamp(row.get("showTime_group0"))
        ends = [t for g in range(len(SIZES)) if (t := stamp(row.get(f"jingcaiTime_group{g}"))) is not None]
        if now is not None and first is not None and ends:
            start = datetime.fromtimestamp(first, _CN).replace(hour=0, minute=0, second=0)
            if start.timestamp() <= now <= max(ends):
                return True
    return False


def round_users(reply: Any, group: int) -> list[Mapping[str, Any]] | None:
    """这一轮的选手（按对阵顺序）；人数不齐或格式认不出 = None。"""
    rounds = reply.get("data") if isinstance(reply, Mapping) else None
    one = rounds[group] if isinstance(rounds, list) and group < len(rounds) else (
        rounds.get(str(group)) if isinstance(rounds, Mapping) else None)
    users = one.get("users") if isinstance(one, Mapping) else None
    if not isinstance(users, list) or len(users) != SIZES[group] or not all(isinstance(u, Mapping) for u in users):
        return None
    return users


def _count(user: Mapping[str, Any]) -> int | None:
    info = user.get("data")
    return state.num(info.get("guessCnt")) if isinstance(info, Mapping) else None


def favorites(users: list[Mapping[str, Any]], group: int) -> list[tuple[float, int, int, Mapping[str, Any]]] | None:
    """每场里能猜的选手：(比例, 人数, 这场合计, 选手)。人数读不出 = None。"""
    out = []
    for a, b in zip(users[::2], users[1::2]):
        ca, cb = _count(a), _count(b)
        if ca is None or cb is None:
            return None
        total = ca + cb
        if total <= 0:
            continue
        for user, n in ((a, ca), (b, cb)):
            parts = str(user.get("group") or "").split("_")
            if user.get("rid") and len(parts) == 2 and state.num(parts[1]) == group:
                out.append((n / total, n, total, user))
    return out


def name(user: Mapping[str, Any]) -> str:
    info = user.get("data")
    return str(info.get("name") or user.get("rid")) if isinstance(info, Mapping) else str(user.get("rid"))


@task(ID, "斗宠擂台竞猜", reads={R_CONFIG, R_AREA, R_FINAL}, writes={R_GUESS}, group="活动", window=is_open, recheck=True,
      account_wide=True)
def run(ctx: TaskContext) -> TaskResult:
    if ctx.now is None:
        return TaskResult(ID, BLOCKED, "缺少服务器时间，无法确认能不能竞猜，未发送请求")
    config = ctx.request(R_CONFIG, {})
    helper, cup = config.get("data"), config.get("petWorldCupData")
    area = state.num(helper.get("area")) if isinstance(helper, Mapping) else None
    group = state.num(helper.get("group")) if isinstance(helper, Mapping) else None
    guessed = cup.get("guess") if isinstance(cup, Mapping) else None
    if guessed is None and isinstance(cup, Mapping):
        guessed = {}
    if area not in (0, 1) or group is None or not isinstance(guessed, Mapping):
        return TaskResult(ID, BLOCKED, "服务器没有返回斗宠擂台的阶段、轮次或竞猜记录，未竞猜")
    stage = "分区赛" if area == 0 else "总决赛"
    if not 0 <= group < len(SIZES):
        return TaskResult(ID, SKIPPED, f"{stage}已到冠军战，没有可竞猜的轮次")
    if guessed.get(f"{area}_{group}"):
        return TaskResult(ID, SKIPPED, f"{stage}这一轮（竞猜{ROUNDS[group]}）已经猜过了")
    begin, end = stamp(helper.get(f"resultTime_group{group}")), stamp(helper.get(f"jingcaiTime_group{group}"))
    if begin is None or end is None:
        return TaskResult(ID, BLOCKED, f"{stage}这一轮的竞猜时间读不出，未竞猜")
    if not begin <= ctx.now <= end:
        when = datetime.fromtimestamp(begin if ctx.now < begin else end, _CN).strftime("%m-%d %H:%M")
        return TaskResult(ID, SKIPPED, f"{stage}这一轮（竞猜{ROUNDS[group]}）" + (f"{when} 才开始竞猜" if ctx.now < begin else f"竞猜已在 {when} 截止"))

    picks: list[tuple[float, int, int, Mapping[str, Any]]] = []
    boards = [(i, R_AREA, {"area": i}) for i in range(AREAS)] if area == 0 else [(0, R_FINAL, {})]
    for idx, route, body in boards:
        if ctx.stopped:
            return TaskResult(ID, SKIPPED, "用户停止，未竞猜")
        users = round_users(ctx.request(route, body), group)
        found = favorites(users, group) if users is not None else None
        if found is None:
            where = f"第 {idx + 1} 赛区" if area == 0 else "总决赛"
            return TaskResult(ID, BLOCKED, f"{where}的对阵或竞猜人数读不出，未竞猜")
        picks += [(r, n, t, {**u, "_area": idx}) for r, n, t, u in found]
    if not picks:
        return TaskResult(ID, SKIPPED, f"{stage}这一轮还没有人竞猜，没法按比例选，下次再看")
    ratio, count, total, best = max(picks, key=lambda x: (x[0], x[1], x[2]))
    where = f"第 {best['_area'] + 1} 赛区" if area == 0 else "总决赛"
    text = f"{stage}竞猜{ROUNDS[group]}：押 {where}「{name(best)}」（这场 {count}/{total} 人，{ratio:.0%}）"
    if ctx.stopped:
        return TaskResult(ID, SKIPPED, "用户停止，未竞猜")
    ctx.log(text)
    if area == 0:
        # 照手动的顺序：客户端只能先点开选手所在的赛区标签（getPetWorldCupAreaData）再点他竞猜。原来读完 16 个赛区直接猜，
        # 最后打开的是第 16 赛区：12-16～12-18 程序押的人都晋级了、服务器也记着竞猜，却一次奖励都没发；
        # 只有手动猜的 12-15 有（用户 2026-12-19）。疑服务器按最后打开的赛区记这次竞猜，所以猜前重开一次这个赛区
        users = round_users(ctx.request(R_AREA, {"area": best["_area"]}), group)
        if users is None or not any(u.get("rid") == best["rid"] for u in users):
            return TaskResult(ID, BLOCKED, f"{text}；重开{where}时对阵里没有这个人，未竞猜")
    try:
        reply = ctx.request(R_GUESS, {"rid": best["rid"]})
    except p.AllianceError as exc:
        return TaskResult(ID, BLOCKED, f"{text}；服务器拒绝：{exc}")
    ctx.log(f"斗宠擂台竞猜：服务器回复 {reply}")
    # 客户端 guessBack → PwcManager.updateGuess 就用这条回复里的 guess（"阶段_轮" → rid）当已竞猜记录：这里也拿它核对记上了没有
    mine = reply.get("guess") if isinstance(reply, Mapping) else None
    got = mine.get(f"{area}_{group}") if isinstance(mine, Mapping) else None
    if got != best["rid"]:
        why = "回复里没有这一轮的竞猜记录" if got is None else f"回复里记的竞猜对象是 {got}，不是这个人"
        return TaskResult(ID, BLOCKED, f"{text}；{why}，请登录游戏核对")
    return TaskResult(ID, SUBMITTED, text + "；服务器已记下")
