"""时光之舟（定时）：定时页“时光之舟”到点做的，自己算今天每个目标换几次，换来的马上打掉（time_boat 的“兑换并挑战”）。

每个存档在周常页时光之舟下面的“定时”里选（本任务自己的选项）；每周最多换几次 = 周常页那一行的次数框（time_boat 的 counts，没存过 = 1）。
单独做成一个任务，不给 time_boat 注入 plan：断点接着做用的是设置里存的选项，注入的会丢，那样会照上次手动兑换的目标和次数去换。

什么时候能换（一段 = Span，时间都是北京时间）：
* 九宫 = 幻兽法宝周，神兽 = 灵宠宝石周。兑换次数周一重置、养成周一般周二更新到下周一 24:00，所以一个养成周能换两轮：
  第一轮 = 更新后到周日，更新前那轮 = 活动结束那天所在的自然周。结束时间读数据表，不写死周二（节假日会顺延）；
  过了结束时间、游戏还没更新也不换（活动 0 点就结束了）。
* 噩梦 = 周五到周日：Activity 230 这三天每天能领一次 +100% 掉宝率，领了 90 分钟有效，所以先领再打，排在别的目标前面。
  选“有能量就换”（any）= 哪天都换，领不到掉宝率也照打。
  选“溢出时平时也换”（spare）= 周一到周四只花反正会浪费的能量：花了以后，往后四周九宫、神兽、周末噩梦的次数和剩下的水晶都不少才换（_outcome）。
  不能平时先换好、留到周末再打：噩梦挑战次数上限就是每天送的 2 次（DungeonTreasureShare 1400200），换了当天不打，0 点就白送了。

能量不够分（上限 12，每天 +2；九宫 9、神兽 12、噩梦 18 点一轮）：优先的先换；另一方只用“花了也不会让优先的以后少换”的能量（_total 往后推四周）。
时光水晶（选项 crystal）：只在一段的最后一天补，之前等每天恢复的能量。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from .. import dungeon, online, quest, servertime, state
from ..core import BLOCKED, REGISTRY, SKIPPED, SUBMITTED, TaskContext, TaskResult, is_bag_full, task
from ..taskdef import Choices, Pick, unpicked
from . import double_drop, time_boat

ID = "time_boat_auto"
NINE, FOREST, NIGHTMARE = 3, 2, 4  # TimeEnergy 的 id
KEYS = {NINE: "nine", FOREST: "forest", NIGHTMARE: "nightmare"}
DEFAULTS = {"nine": "first", "forest": "both", "nightmare": "spare", "prefer": "growth"}  # 九宫周后面紧跟神兽周，九宫两轮都换会让神兽少换约 7 次
GROWTH_MODES = [("off", "不换"), ("first", "只换第一轮"), ("both", "两轮都换（含更新前）")]
NIGHTMARE_MODES = [("off", "不换"), ("weekend", "周五到周日换"), ("spare", "周五到周日换，能量要溢出时平时也换"), ("any", "有能量就换")]
PREFERS = [("growth", "九宫、神兽"), ("nightmare", "噩梦")]
WEEKS = 4  # 往后推几周：养成周四周一轮
DROP_DAY = 4  # 周五（weekday）起到周日有双倍掉宝率
CLOSE = 10 * 60  # 秒：一段最后一天离 0 点不到这么久就不再换（换了来不及打完）
_DAY = timedelta(days=1)


@dataclass
class Span:
    """能换某个目标的一段日子（含首尾，不跨自然周）和还要换几次。"""
    offer: int
    first: date
    last: date
    need: int
    cost: int

    def on(self, day: date) -> bool:
        return self.first <= day <= self.last and self.need > 0


def option(opts, key: str):
    return opts.get(key) or DEFAULTS[key]


def count(opts, oid: int) -> int:
    """每周最多换几次：周常页次数框里的（没存过 = 1，留空 = 0），不超过游戏的每周上限。"""
    n = state.num(((opts.get(time_boat.ID) or {}).get("counts") or {}).get(str(oid), 1)) or 0
    target = time_boat.offer(oid)
    return max(0, min(n, target["weekly"])) if target else 0


def missing(opts) -> list[str]:
    """选了要换、但到点不会换的原因（定时页那一格标橙色；执行时也写进结果）。opts = 这个存档全部任务的选项。"""
    mine = opts.get(ID) or {}
    picked = [oid for oid, key in KEYS.items() if option(mine, key) != "off"]
    if not picked:
        return ["时光之舟“定时”里都选了不换"]
    out = []
    for oid in picked:
        spec = REGISTRY[time_boat.FIGHT[oid]]
        if unpicked(spec, opts.get(spec.id)):
            out.append(f"{spec.title}没选关")
        elif not count(opts, oid):
            out.append(f"{time_boat.OFFERS[oid]}兑换次数没填")
    return out


def wanted(opts) -> dict[int, tuple[str, int]]:
    """要换的目标 {id: (怎么换, 每周最多几次)}：没选关、次数没填的不算，也不给它留能量。"""
    mine, out = opts.get(ID) or {}, {}
    for oid, key in KEYS.items():
        spec, n = REGISTRY[time_boat.FIGHT[oid]], count(opts, oid)
        if (mode := option(mine, key)) != "off" and n and not unpicked(spec, opts.get(spec.id)):
            out[oid] = (mode, n)
    return out


def calendar(now: float, live: int | None) -> tuple[int, date, bool] | None:
    """(养成周 1-4, 这一周最后一天, 过没过)；说不清 = None。过了 = 活动结束了、游戏还没更新。"""
    found = state.growth_table_week()
    if live is not None and (found is None or found[0] != live):  # 程序开着跨过更新：本地表还是上一周的，用线上那一版自己的表
        theirs = online.current_table_week()
        found = theirs if theirs is not None and theirs[0] == live else None
    if found is None:
        return None
    return found[0], found[1].date(), datetime.fromtimestamp(now, servertime.CN).replace(tzinfo=None) > found[1]


def spans(today: date, cal: tuple[int, date, bool], want: dict[int, tuple[str, int]], used: dict[int, int]) -> dict[str, list[Span]]:
    """从今天起四周内能换的各段，分成 growth（九宫、神兽）和 nightmare 两组，
    spare = 这周一到周四只花溢出能量的噩梦（和周末那段共用每周次数）。以后的养成周按每周二更新估，只用来留能量。"""
    out: dict[str, list[Span]] = {"growth": [], "nightmare": [], "spare": []}
    this_monday = today - today.weekday() * _DAY

    def add(group: str, oid: int, first: date, last: date) -> None:
        need = want[oid][1] - (used.get(oid, 0) if first - first.weekday() * _DAY == this_monday else 0)
        if first <= last and last >= today and need > 0:
            out[group].append(Span(oid, first, last, need, time_boat.offer(oid)["cost"]))

    week, end, over = cal
    if over:
        end = today  # 还没更新：当成明天更新来留能量
    for k in range(WEEKS):
        oid = time_boat.GROWTH_OFFER.get((week - 1 + k) % len(state.GROWTH_WEEKS) + 1)
        if oid not in want or (over and k == 0):
            continue
        first, last = (today if k == 0 else end + (7 * (k - 1) + 1) * _DAY), end + 7 * k * _DAY
        while first <= last:
            sunday = first + (6 - first.weekday()) * _DAY
            if sunday < last or want[oid][0] == "both":  # 结束那天所在的自然周 = 更新前那轮
                add("growth", oid, first, min(sunday, last))
            first = sunday + _DAY
    if NIGHTMARE in want:
        mode = want[NIGHTMARE][0]
        for k in range(WEEKS):
            monday = this_monday + 7 * k * _DAY
            add("nightmare", NIGHTMARE, max(today, monday + (0 if mode == "any" else DROP_DAY) * _DAY), monday + 6 * _DAY)
        if mode == "spare":
            add("spare", NIGHTMARE, today, this_monday + (DROP_DAY - 1) * _DAY)
    return out


def _spend(energy: int, crystals: int, cost: int) -> tuple[int, int]:
    """花掉 cost 点：先用能量，不够的用水晶。"""
    short = max(0, cost - energy)
    return max(0, energy - cost), crystals - short


def _most(span: Span, day: date, energy: int, crystals: int) -> int:
    return min(span.need, (energy + (crystals if day == span.last else 0)) // span.cost)


def _total(group: list[Span], today: date, energy: int, crystals: int, regen: int, top: int) -> int:
    """明天起只换这一组，照现在剩的能量和水晶一共能换几次。"""
    left, done = [replace(s) for s in group], 0
    for k in range(1, 7 * WEEKS):
        day = today + k * _DAY
        energy = max(energy, min(top, energy + regen))
        for s in left:
            if s.on(day):
                n = _most(s, day, energy, crystals)
                energy, crystals = _spend(energy, crystals, n * s.cost)
                s.need -= n
                done += n
    return done


def _outcome(groups: dict[str, list[Span]], today: date, prefer: str, energy: int, crystals: int, regen: int, top: int) -> tuple[int, int, int]:
    """明天起每天照 plan 换（不算 spare），往后几周 (九宫和神兽次数, 噩梦次数, 剩下的水晶)。"""
    left = {name: [replace(s) for s in groups[name]] for name in ("growth", "nightmare")}
    done = dict.fromkeys(left, 0)
    for k in range(1, 7 * WEEKS):
        day = today + k * _DAY
        energy = max(energy, min(top, energy + regen))
        got = plan(day, left, prefer, energy, crystals, regen, top)
        for name, group in left.items():
            for s in group:
                if s.on(day) and (n := got.get(s.offer)):
                    energy, crystals = _spend(energy, crystals, n * s.cost)
                    s.need -= n
                    done[name] += n
    return done["growth"], done["nightmare"], crystals


def _overflow(span: Span, after: dict[str, list[Span]], today: date, prefer: str, energy: int, crystals: int, regen: int, top: int) -> int:
    """平时的噩梦今天能换几次：换了以后别的目标、周末的噩梦都不会少换，也不会多用水晶。"""
    n = min(span.need, energy // span.cost)  # 不用水晶
    if not n:
        return 0
    best = _outcome(after, today, prefer, energy, crystals, regen, top)
    week = today + (6 - today.weekday()) * _DAY
    while n:
        rest = {**after, "nightmare": [replace(s, need=s.need - n) if s.last <= week else s for s in after["nightmare"]]}  # 每周次数共用
        if all(a >= b for a, b in zip(_outcome(rest, today, prefer, energy - n * span.cost, crystals, regen, top), best)):
            break
        n -= 1
    return n


def plan(today: date, groups: dict[str, list[Span]], prefer: str, energy: int, crystals: int, regen: int, top: int) -> dict[int, int]:
    """今天各目标换几次 {id: 次数}。优先的一组有多少换多少；另一组换了会让优先的以后少换就少换几次；spare 最后算。"""
    out: dict[int, int] = {}
    after: dict[str, list[Span]] = {}  # 今天换完以后还要换的
    ahead: list[Span] | None = None
    for name in (prefer, "nightmare" if prefer == "growth" else "growth"):
        group = [replace(s) for s in groups[name]]
        for s in group:
            if not s.on(today):
                continue
            n = _most(s, today, energy, crystals)
            if ahead is not None:
                best = _total(ahead, today, energy, crystals, regen, top)
                while n and _total(ahead, today, *_spend(energy, crystals, n * s.cost), regen, top) < best:
                    n -= 1
            if n:
                energy, crystals = _spend(energy, crystals, n * s.cost)
                s.need -= n
                out[s.offer] = out.get(s.offer, 0) + n
        ahead = after[name] = group
    for s in groups.get("spare", ()):
        if s.on(today) and (n := _overflow(s, after, today, prefer, energy, crystals, regen, top)):
            out[s.offer] = n
    return out


def idle(opts, now: float, live: int | None) -> str:
    """不用登录就知道今天没有能换的目标：返回说明；可能有、或说不清 = ""。live：不联网知道的线上养成周。"""
    cal = calendar(now, live)
    if cal is None or (cal[2] and live is None):
        return ""
    today = datetime.fromtimestamp(now, servertime.CN).date()
    if any(s.on(today) for group in spans(today, cal, wanted(opts), {}).values() for s in group):
        return ""
    return "今天没有要换的目标（九宫、神兽只在对应养成周，噩梦没到选的日子）"


def summary(opts) -> str:
    """周常页时光之舟下面“定时兑换”那一行的摘要：只写换哪些、哪几天换；换几次就是上面各行的次数框，没填的写出来。"""
    mine, parts = opts.get(ID) or {}, []
    for oid, key in KEYS.items():
        mode = option(mine, key)
        if mode != "off":
            word = {"first": "第一轮", "both": "两轮", "weekend": "周五到周日", "spare": "周五到周日和溢出时", "any": "有能量就换"}.get(mode, mode)
            parts.append(f"{time_boat.OFFERS[oid][:2]}{word}" + ("" if count(opts, oid) else "（没填次数）"))
    return " · ".join(parts) or "都不换"


def _pick(key: str, text: str, items: list[tuple[str, str]]) -> Pick:
    return Pick(key, text, lambda _acc: items, default=DEFAULTS[key], blank=False)


CHOICES = Choices(None, picks=(_pick("nine", "九宫玄塔", GROWTH_MODES), _pick("forest", "神兽森林", GROWTH_MODES),
                               _pick("nightmare", "噩梦副本", NIGHTMARE_MODES), _pick("prefer", "能量优先给", PREFERS)),
                  toggles=(("crystal", "能量不够时用时光水晶补"),),
                  note="定时页选了这个存档才会做，每周换几次看周常页的次数框。\n"
                       "九宫周后面就是神兽周，九宫两轮都换，神兽会少换约 7 次。\n"
                       "噩梦在周五到周日会先领双倍掉宝率再打；平时打没有双倍。\n"
                       "能量要溢出时平时也换：只花反正会浪费的能量，不影响九宫、神兽和周末的噩梦。\n"
                       "能量不够时用时光水晶补：只在每轮最后一天补，之前先等每天恢复的能量。")


@task(ID, "时光之舟（定时）", spends={time_boat.R_COPY, time_boat.R_TREASURE}, group="周常", needs=(), choices=CHOICES, recheck=True,
      reads=time_boat.READS, writes=time_boat.WRITES | {double_drop.ROUTE_HOLIDAY, quest.R_COMMIT})
def run(ctx: TaskContext) -> TaskResult:
    wrote = time_boat.Wrote()
    return time_boat.with_board(ctx, replace(_run(ctx, wrote), task=ID), wrote)


def _today_plan(ctx: TaskContext, want: dict[int, tuple[str, int]], mine) -> tuple[dict[int, int], set[int], bool] | TaskResult:
    """读服务器上的能量和本周已换次数，算今天换几次。返回 (各目标次数, 今天是一段最后一天的目标, 要不要用水晶)。"""
    info = ctx.info
    if ctx.now is None:
        return TaskResult(ID, BLOCKED, "缺少服务器时间，未兑换")
    cal = calendar(ctx.now, online.growth_week(ctx.now))
    if cal is None:
        return TaskResult(ID, BLOCKED, "读不到现在是哪个养成周、什么时候结束，未兑换")
    energy, top = time_boat.energy_of(info), time_boat.common_num("timeEnergyMax")
    regen = time_boat.common_num("timeEnergyRePoint") or time_boat.REGEN
    if energy is None or energy < 0 or not top:
        return TaskResult(ID, BLOCKED, "服务器没有返回有效的时光能量余额，未兑换")
    used = {oid: time_boat.weekly_used(info, oid) for oid in want}
    if None in used.values():
        return TaskResult(ID, BLOCKED, "读不到本周已兑换次数（everyWeekSetting.timeEnergy），未兑换")
    crystals = 0
    if mine.get("crystal") is True:
        crystals = state.bag_count(info, time_boat.CRYSTAL)
        if crystals is None:
            return TaskResult(ID, BLOCKED, "读不到背包里的时光水晶数量，未兑换")
    today = datetime.fromtimestamp(ctx.now, servertime.CN).date()
    groups = spans(today, cal, want, used)
    todo = plan(today, groups, option(mine, "prefer"), energy, crystals, regen, top)
    closing = {s.offer for group in groups.values() for s in group if s.on(today) and s.last == today}
    cost = sum(n * time_boat.offer(oid)["cost"] for oid, n in todo.items())
    return todo, closing, cost > energy


def _claim_drop(ctx: TaskContext, wrote: time_boat.Wrote) -> str | None:
    """打噩梦前先领今天的双倍掉宝率。领不到返回原因（没有加成就不换噩梦，选了“有能量就换”的照打）；已领过照打（多半是“日常”先领了，不知道还剩几分钟）。"""
    result = REGISTRY[double_drop.ID].run(replace(ctx, options={}, progress={}))
    wrote.anything = wrote.anything or result.status == SUBMITTED
    ctx.log(f"双倍掉宝：{result.detail}")
    return f"双倍掉宝率没领到（{result.detail}）" if result.status == BLOCKED else None


def _run(ctx: TaskContext, wrote: time_boat.Wrote) -> TaskResult:
    opts = {**ctx.all_options, ID: ctx.options}
    want, lacking = wanted(opts), missing(opts)
    if not want:
        return TaskResult(ID, SKIPPED, "、".join(lacking))
    got = _today_plan(ctx, want, ctx.options)
    if isinstance(got, TaskResult):
        return got
    todo, closing, crystal = got
    # 断点里 todo{id} = 那个目标换过、没打完就停了：按服务器重算后不用再换，也要先把换来的打掉
    left = {oid for oid in want if dungeon.resume_done(ctx).get(f"todo{oid}")}
    ctx.progress.update({f"todo{oid}": 1 for oid in left})
    said, blocked = [], False
    for oid in (NIGHTMARE, NINE, FOREST):  # 噩梦先打：掉宝率加成只有 90 分钟
        if oid not in left and not todo.get(oid):
            continue
        if ctx.stopped:
            said.append("已被用户停止")
            blocked = True
            break
        if oid == NIGHTMARE and datetime.fromtimestamp(ctx.now, servertime.CN).weekday() >= DROP_DAY and (why := _claim_drop(ctx, wrote)):
            if want[oid][0] != "any":
                said.append(f"{why}，噩梦不换")
                blocked = True
                continue
            said.append(f"{why}，噩梦照打")
        ctx.progress[f"todo{oid}"] = 1
        ctx.progress.pop("n", None)
        now = servertime.now()
        midnight = datetime.fromtimestamp(now, servertime.CN).replace(hour=0, minute=0, second=0, microsecond=0) + _DAY
        result = time_boat.fight_rounds(replace(ctx, options={"levels": [oid], "crystal": crystal}), todo.get(oid, 0), wrote,
                                        until=midnight.timestamp() - CLOSE if oid in closing else None, leftover=True)
        said.append(result.detail)
        if result.status == BLOCKED:
            blocked = True
            if ctx.stopped or is_bag_full(result.detail):
                break
            continue
        ctx.progress.pop(f"todo{oid}", None)
    if lacking:
        said.append(f"没换：{'、'.join(lacking)}")
    if blocked:
        return TaskResult(ID, BLOCKED if wrote.anything else SKIPPED if ctx.stopped else BLOCKED, "；".join(said))
    if not wrote.anything:
        return TaskResult(ID, SKIPPED, "；".join(["今天没有能换的（不是换的日子、本周次数已换完，或能量不够 / 要留给优先的目标）", *said]) if not todo else "；".join(said))
    return TaskResult(ID, SUBMITTED, "；".join(said))
