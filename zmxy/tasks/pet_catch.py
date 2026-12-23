"""宠物捕捉（周常页，时光之舟下面）：进“御马监/御花园/阆风幽境/翠竹径”，用葫芦捕捉天马/灵花/白虎/熊猫。

同一卡片内另有独立诸星封印操作行（star_seal），关卡选择、次数与执行独立于宠物捕捉。

对照客户端 ``CatchPetCmd`` / ``E9003``：进副本后对可捕捉的宠物怪（Monster.canCatch=1）用葫芦，发一次
``scene.petHandler.capture {itemId, petId}``，响应 ``success==1`` 才算捕到，葫芦不管捕没捕到都扣。副本本身不限次数、无消耗，只消耗葫芦。

一间房只扔一次，按宠物栏空位数 - 1 组“开房 + 扔”一起发（用户 2026-12-23 定的，留一格防意外），不等上一间结算；不合格的和下一批一起放生；全部做完才把最后开着的那间
**按失败结算**（``win=0, star=0``，和主线的“不要通关”一样，通关次数 passNum 不增加）。2026-12-23 账号1 存档1 御马监真机：
每批 4、10、20 组都全部成功（没结算的房间不妨碍开下一间），葫芦、宠物、放生的数量重新登录后全部对上；约四成捕到。
原来一只要来回 5 次（673 只 351 秒），现在 20 组来回一次约 0.13 秒，38 组约 0.16 秒，80 组约 0.19 秒（后两个是存档6）。
同日存档6 宠物栏 13 只 + 出战 1 只、上限 petMaxNum = 39，故意扔 80 次：再捕到 25 只就满了，正好 39；
出战的不在 bag.pet 里（在 p1 / p2 的 equipments.pet），但照样占一格，客户端 PetHorseManager 数宠物时也算上；
满了以后本来能捕到的被拒“灵宠仓库已满,请先清理!”，不扣葫芦，没捕到的照扣。
同日存档6 用正式代码捕 150 只（每批 25 次）：用葫芦 285 个、全部放生，一次没被拒，连登录 2.8 秒，葫芦和宠物全部对上。
捕到合格停止时，同一批里排在后面的已经扔出去了，照样捕、照样筛。

道具读 ``PetCatch`` 表 ``catchPropId`` 的第一项（天马/灵花=木灵葫芦，白虎=灵金葫芦，熊猫=青篁葫芦），
不用火灵、紫金葫芦；一次捕捉只发一次，不自动重发。

筛选（只对天马、灵花）：``options["filters"][宠物编号]`` = ``{"stars": [1, 2], "s1": {...}, "s2": {...}, "release": .., "stop": ..}``（天马、灵花各一份），
捕到后按宠物实体（PetItemVo）的字段判断，留空 = 那一头不限：
``stars`` 开了哪一星就只收那一星、只用那一星的范围（都不开 = 不筛选）；``s1`` / ``s2`` 是 1 星 / 2 星各自的一组**范围**，宠物是几星就看哪一组：
生命 ``hp`` / 回血 ``rehp`` / 攻击 ``atk`` / 防御 ``def`` 资质、体质 ``tz``（``physical``）、根骨 ``gg``（``bone``）、潜力 ``ql``（``capacity``）、战力 ``fp``（``fightPower``）；
``hp`` = 下限、``hp_max`` = 上限，两头都含。各项会在哪个范围里波动见 ``ranges``（资质等读 Pet 表，战力按公式算）。
次数 = 捕到的只数（合不合格都算），一批里扔的不会多过还差的只数、葫芦数和宠物栏空位；背包满暂停时按宠物编号保存已捕只数、继续时扣除；
被顶号时按见证（背包里的葫芦数 + 这种宠物只数，见 ``settle_catch_witness``）自动判断那一批捕到几只；开了自动放生 / 捕到合格停止时还记下各只的 entityId，继续时先把多出来的按同一套标准筛（不合格放生、合格就停），见 ``_seen_prefix``；不合格的写明原因。``stop`` 为 True（默认关）时捕到第一只合格的就停。``release`` 为 True（默认关）时，不合格的放生
（``scene.petHandler.free {entityId, petId, petLevel: 1}``）；能不能放由 ``release_guard`` 决定，放不掉（被保护拦下 / 服务器拒绝）就停，不再捕。
有筛选条件但响应里读不到所需字段 → 停下，不猜，也不放生。

购买木灵葫芦是另一个任务 ``pet_gourd_buy``（宠物捕捉那一行上有自己的数量框和“执行”，和捕捉分开跑）：``options["pet_gourd_buy"]["buy"]`` = 0–``BUY_MAX``，留空 = 不买；
普通商店 ``Shop`` 表第 1 行，2000 灵魂一个，``scene.shopHandler.buy {shopId, count}``；单次最多 ``BATCH`` 个（真机上 10001 起被拒），超过就分批买，批与批之间不等（只有被拒“购买cd中”才等 ``GAP`` 秒重发），灵魂不够买满就只买得起的数量。
"""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any

from .. import api, data, dungeon, logtext, release_guard, state
from .. import protocol as p
from ..core import BLOCKED, PAUSED, SKIPPED, SUBMITTED, Choices, TaskContext, TaskResult, UncertainOutcome, task
from ..taskdef import RECHECK, is_buy_cooldown
from .pet_ranges import ALL_ROWS, STAR_ROWS, STARS, TALENT_ROWS, power, power_range, ranges, target  # noqa: F401  （界面和培养经这里取用）

ID = "pet_catch"
R_CAPTURE = api.R_PET_CAPTURE
R_FREE = api.R_PET_FREE  # 放生；发得出去的只有过得了 release_guard 的（1 级、没改名、没装备、1/2 星天马灵花、没培养、技能 1 级）
R_BUY = api.R_SHOP_BUY
MAX_TIMES = 1000000
BUY_MAX = 9999999  # 一次最多买几个木灵葫芦
BATCH = 9999  # 单次购买数量：真机试过，服务器上限是 10000 以内（10001、99999 都被拒：“商品不存在”），取 9999；超了拆成几批
SHOP_ID, GOURD_ID = 1, 101017001  # 普通商店里的木灵葫芦（Shop 表 id 1）、它的物品编号
GAP, COOLDOWN_RETRIES = 1.0, 3
PETS = (10001, 10002, 10003, 10004)  # 副本编号：御马监（天马）、御花园（灵花）、阆风幽境（白虎）、翠竹径（熊猫）
FILTERABLE = (10001, 10002)  # 只有天马、灵花能筛选
THROWS = 80  # 一次最多一起发几组“开房 + 扔”（真机验证过的最大值；平时先被宠物栏空位限制住）
NO_GOURDS = "葫芦用完了"


def gourd_price() -> int | None:
    """商店里木灵葫芦的灵魂单价；表里对不上（不是灵魂标价 / 卖的不是木灵葫芦）返回 None。"""
    row = state.row("Shop", SHOP_ID)
    if (not row or row.get("consume_type") != "coin" or row.get("consume_subType") != "spirit"
            or row.get("sell_type") != "item" or state.num(row.get("sell_subType")) != GOURD_ID or state.num(row.get("sell_count")) != 1):
        return None
    price = state.num(row.get("consume_count"))
    return price if price and price > 0 else None


W_BAG = f"{GOURD_ID}{RECHECK}"  # 见证：这一批发出前背包里的木灵葫芦数 + 1（见证值必须是正整数）
W_COUNT = f"batch{RECHECK}"  # 见证：这一批买几个


def settle_buy_witness(ctx: TaskContext, prior: Mapping[str, int]) -> int | str:
    """被顶号打断的那一批买没买成：按重新登录读到的背包葫芦数判断。返回确认过的累计数量；判断不了返回原因。
    背包 = 发出前 + 这一批 → 买成了；= 发出前 → 没买成；读不到或都对不上（期间别处用过 / 买过葫芦）→ 不猜。"""
    done = prior.get("n", 0)
    if W_BAG not in prior and W_COUNT not in prior:
        return done
    before, count = prior.get(W_BAG, 0) - 1, prior.get(W_COUNT, 0)
    now = state.bag_count(ctx.info, GOURD_ID)
    if before < 0 or count <= 0 or now is None:
        return "被顶号时那一批木灵葫芦买没买成确认不了（读不到背包里的葫芦数量或断点不完整），未继续购买"
    if now == before + count:
        ctx.log(f"被顶号时那一批 {count} 个木灵葫芦已到账，算买过")
        return done + count
    if now == before:
        ctx.log(f"被顶号时那一批 {count} 个木灵葫芦没到账，接着买")
        return done
    return (f"被顶号时那一批 {count} 个木灵葫芦买没买成确认不了（发出前背包 {before} 个，现在 {now} 个，"
            "期间可能在别处用过或买过），未继续购买；请登录游戏核对后再执行")


def buy_gourds(ctx: TaskContext, want: int, prior: int = 0) -> tuple[int, str]:
    """分批买木灵葫芦，返回 (确认买到几个, 日志说明)。灵魂不够就只买得起的；失败 / 被停止就带着已买到的数量结束，不重试（冷却中的等 1 秒再试）。
    每批确认后把累计数量（含 prior = 暂停前已买的）记进 ctx.progress["n"]，被顶号暂停时存进断点，继续时扣掉。
    每批发出前在 ctx.progress 记见证（W_BAG / W_COUNT），这一批有了结果就删掉；被顶号时见证留在断点里，
    继续时 settle_buy_witness 按背包里的葫芦数判断那一批算没算。背包读不到就不记见证（结果未知照旧问用户）。"""
    base = state.bag_count(ctx.info, GOURD_ID)  # 开头读一次，之后按已确认的批数推算，不依赖会话有没有把回复记进背包
    price = gourd_price()
    if price is None:
        return 0, "商店里的木灵葫芦对不上，未购买"
    balance = state.spirit(ctx.info)
    if balance is None:
        return 0, "读不到灵魂余额，未购买"
    afford = int(balance // price)
    total = min(want, afford)
    if total <= 0:
        return 0, f"灵魂不足（当前 {int(balance)}，一个 {price}），未购买"
    bought = 0
    note = "" if total == want else f"（灵魂只够买 {total} 个）"
    while bought < total:
        count = min(BATCH, total - bought)
        for attempt in range(COOLDOWN_RETRIES + 1):
            if ctx.stopped or ctx.winding:
                return bought, f"已停止，买到木灵葫芦 {bought} 个"
            if not ctx.sleep(GAP if attempt else 0):  # 0 = 不等，只看有没有停止 / 断线
                return bought, f"购买前中断，买到木灵葫芦 {bought} 个"
            if ctx.stopped or ctx.winding:
                return bought, f"已停止，买到木灵葫芦 {bought} 个"
            if base is not None:
                ctx.progress[W_BAG], ctx.progress[W_COUNT] = base + bought + 1, count
            try:
                api.buy_shop(ctx.request, SHOP_ID, count)
            except p.AllianceError as exc:  # 明确被拒 = 没买：见证作废（结果未知是 UncertainOutcome，不走这里，见证留着）
                ctx.progress.pop(W_BAG, None)
                ctx.progress.pop(W_COUNT, None)
                if is_buy_cooldown(exc) and attempt < COOLDOWN_RETRIES:
                    continue
                return bought, f"购买 {count} 个失败：{exc}；已买到木灵葫芦 {bought} 个{note}"
            ctx.progress.pop(W_BAG, None)
            ctx.progress.pop(W_COUNT, None)
            bought += count
            ctx.progress["n"] = prior + bought
            ctx.log(f"购买木灵葫芦 {bought}/{total}")
            break
    return bought, f"买到木灵葫芦 {bought} 个（灵魂 {bought * price}）{note}"


SEX = {1: "雄", 2: "雌"}  # PetItemVo.sex：1 = 雄（Pet.sexProbability 第一项）、2 = 雌（用 resource_female）
ID_KEYS = ("itemId", "petId", "id", "configId", "classType")


def _pets(value, out: list, depth: int = 0) -> None:
    """响应/推送里所有带 sex 的字典（捕到的宠物实体）。"""
    if depth > 6:
        return
    if isinstance(value, dict):
        if "sex" in value:
            out.append(value)
        for v in value.values():
            _pets(v, out, depth + 1)
    elif isinstance(value, list):
        for v in value:
            _pets(v, out, depth + 1)


def entity(response, pushes) -> dict | None:
    """捕到的宠物实体（响应里找，找不到再找推送）。"""
    found: list = []
    _pets(response, found)
    if not found:
        _pets(pushes, found)
    return found[0] if found else None


def star_of(pet: dict) -> int | None:
    """星数（Pet.quality，实体里有 quality/star 就以实体为准）。"""
    stars = state.num(pet.get("quality", pet.get("star")))
    if stars is None:
        for key in ID_KEYS:
            row = data.row("Pet", pet.get(key)) if state.num(pet.get(key)) else None
            if row:
                return state.num(row.get("quality"))
    return stars


def describe(response, pushes) -> str:
    """捕到的宠物：雌雄 + 星数。认不出就把响应原样写进日志，方便核对字段。"""
    pet = entity(response, pushes)
    if pet is None:
        return "响应里找不到宠物信息：" + str(response)[:300]
    sex = SEX.get(state.num(pet.get("sex")), f"性别{pet.get('sex')}")
    stars = star_of(pet)
    return f"{sex} {stars}星" if stars is not None else f"{sex} 星数未知"


def detail(pet) -> str:
    """合格的那只写进日志的明细：战力、四项资质、体质根骨潜力、潜能（名字 + 等级）。读不到的写 ?。"""
    def val(field):
        n = state.num(pet.get(field))
        return "?" if n is None else str(n)

    quals = "/".join(f"{name.replace('资质', '')} {val(field)}" for _k, field, name in STAR_ROWS)
    gifts = "/".join(f"{name} {val(field)}" for _k, field, name in TALENT_ROWS if field != "fightPower")
    skill = pet.get("skill")
    raw = skill.get("passivity") if isinstance(skill, dict) else None
    perks = []
    for sid, level in (raw.items() if isinstance(raw, dict) else ()):
        row = data.row("PetSkill", state.num(sid)) or {}
        perks.append(f"{row.get('name') or sid} {level}级")
    return f"战力 {val('fightPower')}，资质 {quals}，{gifts}，潜能 {'、'.join(perks) or ('无' if isinstance(raw, dict) else '?')}"


def _limit(value) -> int | None:
    text = str(value if value is not None else "").strip()
    return int(text) if text.isascii() and text.isdigit() else None


def limits(flt, star: int | None) -> list[tuple[str, str, int | None, int | None]]:
    """这只宠物要满足的范围 [(名称, 实体字段, 下限, 上限)]（None = 那一头不限）：只看它那一星的那一组
    （四项资质、体质、根骨、潜力、战力，``hp`` 下限 / ``hp_max`` 上限），而且那一星的开关要开着（``stars`` 里有）；
    没开的星级填过什么都不算，不是 1 星 / 2 星的没有条件。"""
    flt = flt if isinstance(flt, dict) else {}
    out = []
    row = flt.get(f"s{star}") if star in stars_wanted(flt) else None
    row = row if isinstance(row, dict) else {}
    for key, field, name in ALL_ROWS:
        lo, hi = _limit(row.get(key)), _limit(row.get(f"{key}_max"))
        if lo is not None or hi is not None:
            out.append((f"{star}星{name}", field, lo, hi))
    return out


def stars_wanted(flt) -> tuple[int, ...]:
    raw = flt.get("stars") if isinstance(flt, dict) else None
    return tuple(sorted({n for x in raw or () if (n := state.num(x)) in STARS}))


def active(flt) -> bool:
    """有没有在筛选：开了哪一星的开关就只收那一星（再按那一星的范围挑），两个都没开 = 不筛选。"""
    return bool(stars_wanted(flt))


def check(pet: dict, flt) -> tuple[bool | None, str]:
    """捕到的宠物合不合格：(True, "") / (False, 原因) / (None, 读不到什么，没法判断)。
    原因里不写这一只的数值：一次捕几百只，日志要按原因归总成几条。"""
    star = star_of(pet)
    wanted = stars_wanted(flt)
    if wanted:
        if star is None:
            return None, "读不到星数"
        if star not in wanted:
            return False, f"{star}星不在所选星级里"
    for name, field, least, most in limits(flt, star):
        value = state.num(pet.get(field))
        if value is None:
            return None, f"读不到{name}"
        if least is not None and value < least:
            return False, f"{name}低于 {least}"
        if most is not None and value > most:
            return False, f"{name}高于 {most}"
    return True, ""


def catalog() -> list[tuple[int, str]]:
    return [(mid, t[0]) for mid in PETS if (t := target(mid))]


def species(mid: int) -> frozenset[int]:
    """这个副本捕到的宠物在背包里的编号：1 星 PetCatch.catchTargetId、2 星 UpQualityTargetId（捕捉时可能直接升 2 星）。"""
    t = target(mid)
    catch = data.row("PetCatch", t[1]) if t else None
    return frozenset(n for col in ("catchTargetId", "UpQualityTargetId") if (n := state.num((catch or {}).get(col))))


def _herd(info) -> list | None:
    """宠物栏（bag.pet）里的全部宠物；读不到 → None。"""
    bag = info.get("bag") if isinstance(info, Mapping) else None
    pets = bag.get("pet") if isinstance(bag, Mapping) else None
    return list(pets.values()) if isinstance(pets, Mapping) else pets if isinstance(pets, list) else None


def _space(info) -> int | None:
    """宠物栏还放得下几只（出战的也占格子）；读不到 → None。"""
    pets, most = _herd(info), state.num((info.get("bag") or {}).get("petMaxNum")) if isinstance(info, Mapping) else None
    if pets is None or most is None:
        return None
    gears = [role.get("equipments") for role in (info.get("p1"), info.get("p2")) if isinstance(role, Mapping)]
    return most - len(pets) - sum(bool(gear.get("pet")) for gear in gears if isinstance(gear, Mapping))


def pet_count(info, mid: int) -> int | None:
    """背包宠物栏（bag.pet）里这种宠物有几只；宠物栏缺失、有认不出编号的宠物 → None（不猜）。"""
    pets, ids = _herd(info), species(mid)
    if pets is None or not ids:
        return None
    total = 0
    for pet in pets:
        ident = state.num(pet.get("id")) if isinstance(pet, Mapping) else None
        if ident is None:
            return None
        total += ident in ids
    return total


# 捕捉见证（只在一批请求等回复的时候留着）：发出之前背包里的葫芦数 g、这种宠物只数 p、这一批扔几次 n，都 + 1（见证值必须是正整数）。
# 被顶号时见证留在断点里，重跑时 settle_catch_witness 拿重新登录读到的背包对比：葫芦少几个 = 扔了几次，宠物多几只 = 捕到几只。
# 客户端 CatchPetCmd：capture 应答 code 200 就 CMD_CONSUME_ITEM（葫芦不管捕没捕到都扣）+ CMD_GIVE_ITEM（捕到的宠物进背包），
# 所以“捕到几只”能从宠物栏数出来；任务的次数本来就是“捕到几只”，按这个算不会多捕。
def _witness_keys(mid: int) -> tuple[str, str, str]:
    return f"g{mid}{RECHECK}", f"p{mid}{RECHECK}", f"n{mid}{RECHECK}"  # 开头带字母：dungeon.settle_rechecks 只认数字开头的关卡见证，不会误收


# 开了自动放生 / 捕到合格停止（用户 2026-12-08 定的）：还记下宠物栏里这种宠物各只的 entityId（键 s{副本}:{entityId}?left，1 = 留着的，
# 2 = 正和这一批一起放生的；编号空着的那个键只表示“记过”）。继续时宠物栏里多出来的就是被顶号时捕到、还没筛过的：
# 按同一套标准筛，不合格就放生，合格且开了“捕到合格停止”就停；该放生还没放掉的也再筛一遍。
def _seen_prefix(mid: int) -> str:
    return f"s{mid}:"


def entity_ids(info, mid: int) -> set[str] | None:
    """宠物栏里这种宠物的 entityId；宠物栏读不到、有这种宠物没有 entityId → None（不猜）。"""
    pets, ids = _herd(info), species(mid)
    if pets is None or not ids:
        return None
    out = set()
    for pet in pets:
        if isinstance(pet, Mapping) and state.num(pet.get("id")) in ids:
            eid = pet.get("entityId")
            if not isinstance(eid, str) or not eid:
                return None
            out.add(eid)
    return out


def _unmark(ctx: TaskContext, mid: int) -> None:
    for key in [k for k in ctx.progress if k in _witness_keys(mid) or k.startswith(_seen_prefix(mid))]:
        ctx.progress.pop(key, None)


def _unscreened(info, mid: int, prior: Mapping[str, int]) -> tuple[int, list[dict]] | None:
    """记过 entityId 的那一批：(新捕到几只, 还要筛的宠物)。读不到宠物栏、原来的少了（期间在别处放生过）→ None。"""
    head = _seen_prefix(mid)
    marks = {k[len(head): -len(RECHECK)]: n for k, n in prior.items() if k.startswith(head) and k.endswith(RECHECK)}
    now = entity_ids(info, mid)
    if now is None or any(n == 1 and eid and eid not in now for eid, n in marks.items()):
        return None
    left = [pet for pet in _herd(info) or () if isinstance(pet, dict) and pet.get("entityId") in now and marks.get(pet["entityId"]) != 1]
    return sum(pet["entityId"] not in marks for pet in left), left


def settle_catch_witness(ctx: TaskContext, prior: Mapping[str, int]) -> tuple[dict[str, int], dict[int, list[dict]]] | str:
    """断点里被顶号打断的那一批：按重新登录读到的葫芦数和宠物只数判断捕到几只。
    返回 (去掉见证、补好只数的进度, {副本: 被顶号时捕到、还没筛过的宠物})；读不到或对不上（期间在别处捕过 / 买过 / 放生过）→ 返回原因，不猜。"""
    mine = {key for mid in PETS for key in _witness_keys(mid)}
    out = {k: n for k, n in prior.items() if k not in mine and not any(k.startswith(_seen_prefix(mid)) for mid in PETS)}
    pending: dict[int, list[dict]] = {}
    for mid in PETS:
        if not any(key in prior for key in _witness_keys(mid)):
            continue
        t = target(mid)
        name = t[0] if t else str(mid)
        gourds, owned, thrown = (prior.get(key, 0) - 1 for key in _witness_keys(mid))
        now_g, now_p = state.bag_count(ctx.info, t[2][0]) if t else None, pet_count(ctx.info, mid)
        if min(gourds, owned, thrown) < 0 or now_g is None or now_p is None:
            return f"被顶号时那一批{name}捕到几只确认不了（读不到背包里的葫芦或宠物数量，或断点不完整），未继续捕捉"
        caught = now_p - owned
        if any(k.startswith(_seen_prefix(mid)) for k in prior):
            found = _unscreened(ctx.info, mid, prior)
            if found is None:
                return f"被顶号时捕到的{name}找不出是哪几只（宠物栏读不到，或和那时对不上，期间可能在别处捕过或放生过），未继续捕捉；请登录游戏核对"
            caught, pending[mid] = found
        if not 0 <= caught <= gourds - now_g <= thrown:
            return (f"被顶号时那一批{name}捕到几只确认不了（葫芦 {gourds} → {now_g}，{name} {owned} → {now_p} 只，"
                    "期间可能在别处捕过、买过或放生过），未继续捕捉；请登录游戏核对后再执行")
        if caught:
            out[str(mid)] = out.get(str(mid), 0) + caught
        ctx.log(f"被顶号时那一批扔了 {gourds - now_g} 次，捕到{name} {caught} 只，接着捕")
    return out, pending


class _Hunt:
    """捕一种宠物：一批一批地扔，边捕边筛，直到次数够了或该停。done 含暂停前已捕到的只数，got 是合格的。"""

    def __init__(self, ctx: TaskContext, mid: int, spec: tuple, gourds: int, times: int, done: int, use) -> None:
        self.ctx, self.mid, (self.name, self.pet_id, (self.item, *_)) = ctx, mid, spec
        self.gourds, self.times, self.done, self.use = gourds, times, done, use
        self.got = self.rejected = self.freed = 0
        self.good: list[str] = []  # 合格的，一只一条明细
        self.kinds: Counter[str] = Counter()  # 不筛选时捕到的：雄 1星、雌 2星……各几只
        self.why: Counter[str] = Counter()  # 不合格的原因各几只
        self.trouble: list[str] = []  # 没法筛选、没放生的
        self.halt: str | None = None
        self.discard: list[dict] = []  # 不合格、等着和下一批一起放生的
        self.room: tuple[int, int] | None = None  # 最后开着的那间房（客户端、服务器随机数）
        self.free = use is not None and use.get("release") is True  # 自动放生不合格的：默认关，筛选里的开关
        self.first = use is not None and use.get("stop") is True  # 捕到合格停止：默认关，筛选里的开关
        self.size = THROWS if ctx.session.can_mix() else 1
        # 宠物栏开头读一次，之后按确认捕到 / 放生的推算。owned = 这种宠物几只，seen = 各只的 entityId（被顶号后才认得出哪些是新捕的）；
        # 读不到就不留见证，被顶号照旧问用户
        self.space = _space(ctx.info)
        self.seen = entity_ids(ctx.info, mid) if self.free or self.first else None
        self.owned = None if (self.free or self.first) and self.seen is None else pet_count(ctx.info, mid)

    def stop(self, why: str) -> None:
        self.halt = self.halt or why

    def summary(self) -> str:
        kept = self.rejected - self.freed
        fate = "没放生" if not self.freed else "已放生" if not kept else f"放生 {self.freed} 只，{kept} 只没放生"
        return (f"{self.name}×{self.done}" + (f"，合格 {self.got} 只" if self.use is not None else "")
                + (f"，不合格 {self.rejected} 只（{fate}）" if self.rejected else ""))

    def notes(self) -> list[str]:
        """点开才看的：合格的一只一条，不合格的按原因归总，不筛选的按雌雄和星数归总。"""
        return [*self.trouble, *(f"合格的 {x}" for x in self.good), *(f"{n} 只不合格：{why}" for why, n in self.why.most_common()),
                f"捕到的是 {logtext.times(self.kinds.most_common())}" if self.kinds else ""]

    def run(self, unscreened: Iterable[dict] = ()) -> str | None:
        """返回停止原因；None = 正常做完。unscreened：被顶号时捕到、还没筛过的（已算在 done 里），先按同一套标准筛。"""
        for pet in unscreened:
            self.screen(pet, "被顶号时捕到的那只")
        while self.halt is None and self.done < self.times and not (self.first and self.got):
            if self.ctx.stopped:
                self.stop("已被用户停止")
            elif self.gourds <= 0:
                self.stop(NO_GOURDS)
            else:
                self.throw()
        if self.first and self.got:
            self.ctx.log(f"{self.name}：捕到合格的了，停止")
        self.leave()
        return self.halt and f"{self.name}：{self.halt}"

    def throw(self) -> None:
        """一批：放生上一批不合格的，再每次开一间房扔一个葫芦。"""
        space = 1 if self.space is None else self.space + len(self.discard) - 1  # 留一格防意外；满了照样扔一次，由服务器说放不下
        size = max(1, min(self.size, self.times - self.done, self.gourds, space))
        clients = [random.randint(0, 9999) for _ in range(size)]
        replies = self.send([x for client in clients for x in ((dungeon.R_CREATE, {"mid": self.mid, "rnd": client}),
                                                               (R_CAPTURE, {"itemId": self.item, "petId": self.pet_id}))], size)
        self.gourds -= size
        before, good, kinds = self.done, len(self.good), self.kinds.copy()
        for client, created, reply in zip(clients, replies[::2], replies[1::2]):
            self.entered(client, created)
            self.landed(reply)
        if self.done > before:
            self.ctx.progress[str(self.mid)] = self.done  # 只记服务器明确确认捕到的宠物
            told = [x.partition("，资质")[0] for x in self.good[good:]] or [logtext.times((self.kinds - kinds).most_common())]
            self.ctx.log(f"{self.name} 捕到 {self.done}/{self.times}" + (f"，合格 {self.got}" if self.use is not None else "")
                         + (f"（{'、'.join(told)}）" if any(told) else ""))

    def send(self, items: list[tuple[str, Mapping[str, Any]]], throws: int) -> list[Any]:
        """放生等着的几只，连同 items 一起发；返回 items 的回复。结果未知时见证留在 ctx.progress 里，随断点保存。"""
        leaving, self.discard = self.discard, []
        self.mark(throws, {pet["entityId"] for pet in leaving})
        frees = [(R_FREE, _free_body(pet)) for pet in leaving]
        try:
            replies = self.ctx.request_mixed(frees + items)
        except UncertainOutcome:
            raise
        except BaseException:
            _unmark(self.ctx, self.mid)
            raise
        _unmark(self.ctx, self.mid)
        self.ctx.session.drain_pushes()
        for pet, reply in zip(leaving, replies):
            if isinstance(reply, Exception):
                self.not_freed(str(reply))
                continue
            self.freed += 1
            self.count(-1)
            if self.seen is not None:
                self.seen.discard(pet["entityId"])
        return replies[len(frees):]

    def mark(self, throws: int, leaving: set[str]) -> None:
        if self.owned is None:
            return
        self.ctx.progress.update({key: n + 1 for key, n in zip(_witness_keys(self.mid), (self.gourds, self.owned, throws))})
        if self.seen is not None:
            self.ctx.progress.update({f"{_seen_prefix(self.mid)}{eid}{RECHECK}": 1 + (eid in leaving) for eid in ("", *self.seen)})

    def count(self, change: int) -> None:
        """宠物栏里多（少）了一只。"""
        self.owned = None if self.owned is None else self.owned + change
        self.space = None if self.space is None else self.space - change

    def entered(self, client: int, created: Any) -> None:
        if isinstance(created, Exception):
            return self.stop(f"创建失败：{created}")
        server = dungeon.find_num(created, ("rnd", "random", "serverRnd", "server_rnd"))
        if server is None:
            return self.stop("创建响应缺少 rnd，未结算")
        self.room = client, server

    def landed(self, reply: Any) -> None:
        """一次捕捉的回复。"""
        if isinstance(reply, Exception):
            return self.stop(f"捕捉被拒绝：{reply}")
        flag = dungeon.find_num(reply, ("success",))
        if flag not in (0, 1):
            return self.stop("捕捉响应里的 success 缺失或无效，无法确认结果")
        if not flag:
            return
        self.done += 1
        self.count(1)
        pet = entity(reply, ())
        if self.seen is not None:
            eid = pet.get("entityId") if pet else None
            if isinstance(eid, str) and eid:
                self.seen.add(eid)
            else:  # 认不出新捕的是哪一只：之后不留见证，被顶号照旧问用户
                self.seen = self.owned = None
        self.screen(pet, describe(reply, ()))

    def screen(self, pet: dict | None, note: str) -> None:
        """筛一只捕到的：合格留下；不合格记原因，开了自动放生就等下一批一起放。能不能放由放生保护说了算。"""
        if self.use is None:
            self.kinds[note] += 1
            return
        ok, reason = (None, "响应里找不到宠物信息") if pet is None else check(pet, self.use)
        if ok is None:  # 读不到字段：不猜，停下来看日志核对（也不放生）
            self.trouble.append(f"{note} 没法筛选：{reason}")
            return self.stop(f"捕到了但无法筛选（{reason}），已停止")
        if ok:
            self.got += 1
            return self.good.append(f"{note}，{detail(pet)}")
        self.rejected += 1
        self.why[reason] += 1
        if not self.free:
            return
        if why := release_guard.check(R_FREE, _free_body(pet), self.ctx.session.pet_entity):
            return self.not_freed(why)
        self.discard.append(pet)

    def not_freed(self, why: str) -> None:
        """放不掉就别再捕了，免得不合格的越攒越多。"""
        self.trouble.append(f"没放生：{why}")
        self.stop("不合格的宠物没放生成功，已停止")

    def leave(self) -> None:
        """做完了：放生剩下的，把最后开着的那间按失败结算，通关次数不变。"""
        items = [(dungeon.R_FINISH, dungeon.finish_body(*self.room, win=False))] if self.room else []
        if (items or self.discard) and (refused := [x for x in self.send(items, 0) if isinstance(x, Exception)]):
            self.ctx.log(f"{self.name}：最后一间副本没结算（{refused[0]}），不影响已捕到的")


def _free_body(pet: Mapping[str, Any]) -> dict[str, Any]:
    return api.free_pet_body(pet.get("entityId"), pet.get("id"), 1)


def _targets(picked) -> list | TaskResult:
    """选中的宠物去重成 [(副本, 宠物名, petId, 葫芦)]；有认不出的返回 TaskResult。"""
    targets = []
    for raw in picked:
        mid = state.num(raw)
        t = target(mid) if mid in PETS else None
        if t is None:
            return TaskResult(ID, BLOCKED, f"{raw} 不是可捕捉的宠物，未执行")
        if all(x[0] != mid for x in targets):
            targets.append((mid, *t))
    return targets


def _told(parts: list[str], notes: list[str], text: str = "") -> str:
    """结果：捕到什么、停在哪；点开再看的一条一行。"""
    return "；".join(filter(None, ("捕到 " + "、".join(parts) if parts else "", text, logtext.folds(notes))))


@task(ID, "宠物捕捉", keys={"filters"}, writes={dungeon.R_CREATE, dungeon.R_FINISH, R_CAPTURE, R_FREE}, group="周常", times_max=MAX_TIMES, times_default=1,
      choices=Choices(catalog, "宠物", cols=4, limit=1,
                      caption="捕哪一种"))
def run(ctx: TaskContext) -> TaskResult:
    times = dungeon.read_times(ctx, ID, MAX_TIMES, 1)
    if isinstance(times, TaskResult):
        return times
    picked = ctx.options.get("levels") or []
    if not picked:
        return TaskResult(ID, SKIPPED, "没有选择宠物")
    targets = _targets(picked)
    if isinstance(targets, TaskResult):
        return targets
    if times == 0:
        return TaskResult(ID, SKIPPED, "次数是 0，不执行")
    settled = settle_catch_witness(ctx, dungeon.resume_done(ctx))  # 被顶号打断的那一批：按背包里的葫芦和宠物数判断
    if isinstance(settled, str):
        return TaskResult(ID, BLOCKED, settled)
    prior, unscreened = settled
    ctx.progress.update(prior)
    if not any(unscreened.values()) and all(prior.get(str(mid), 0) >= times for mid, *_rest in targets):
        return TaskResult(ID, SUBMITTED, "暂停前已经捕到设置的次数")
    filters = ctx.options.get("filters")  # 筛选按宠物各记各的：{"10001": {...}, "10002": {...}}
    filters = filters if isinstance(filters, dict) else {}
    parts, notes, stop = [], [], None
    for mid, *spec in targets:
        if ctx.stopped:
            stop = "已被用户停止"
            break
        name, _pet_id, (item, *_) = spec
        flt = filters.get(str(mid))
        use = flt if mid in FILTERABLE and active(flt) else None  # 白虎、熊猫不筛
        gourds = state.bag_count(ctx.info, item)
        if gourds is None:
            return TaskResult(ID, BLOCKED, _told(parts, notes, f"读不到背包里的葫芦数量，{name}未执行"))
        done = prior.get(str(mid), 0)
        pending = unscreened.get(mid, []) if use is not None else []
        if not pending and done >= times:
            parts.append(f"{name}×{done}（暂停前已完成）")
            continue
        if not pending and gourds <= 0:
            ctx.log(f"{name}：没有葫芦，跳过")
            continue
        hunt = _Hunt(ctx, mid, tuple(spec), gourds, times, done, use)
        try:
            stop = hunt.run(pending)
        except UncertainOutcome as exc:
            raise UncertainOutcome(_told([*parts, hunt.summary()], [*notes, *hunt.notes()], str(exc))) from exc
        if hunt.done or hunt.trouble:
            parts.append(hunt.summary())
            notes += hunt.notes()
        if stop and hunt.halt != NO_GOURDS:
            break
        stop = None  # 葫芦用完只影响这种宠物，下一种用的是别的葫芦
    if ctx.stopped:
        return TaskResult(ID, PAUSED, _told(parts, notes, "已被用户停止；捕捉进度已保存"), progress=dict(ctx.progress))
    if stop:
        return TaskResult(ID, BLOCKED, _told(parts, notes, f"停在 {stop}"))
    return TaskResult(ID, SUBMITTED if parts else SKIPPED, _told(parts, notes) if parts else "没有捕到（葫芦不足）")


BUY_ID = "pet_gourd_buy"


@task(BUY_ID, "购买木灵葫芦", keys={"buy"}, writes={R_BUY}, spends={R_BUY}, group="周常")
def run_buy(ctx: TaskContext) -> TaskResult:
    raw = ctx.options.get("buy")
    want = 0 if raw in (None, "") else state.num(raw)
    if want is None or not 0 <= want <= BUY_MAX:
        return TaskResult(BUY_ID, BLOCKED, f"数量必须在 0–{BUY_MAX} 之间（0 = 不买），未执行")
    if want == 0:
        return TaskResult(BUY_ID, SKIPPED, "数量是 0，不购买")
    prior = settle_buy_witness(ctx, dungeon.resume_done(ctx))  # 被顶号暂停前已买到的：从设置的数量里扣掉
    if isinstance(prior, str):
        return TaskResult(BUY_ID, BLOCKED, prior)
    ctx.progress["n"] = prior
    if want <= prior:
        return TaskResult(BUY_ID, SUBMITTED, f"暂停前已经买够（{prior} 个）")
    bought, note = buy_gourds(ctx, want - prior, prior)
    if ctx.stopped or ctx.winding or note.startswith("购买间隔中断"):
        return TaskResult(BUY_ID, PAUSED, f"{note}；已保存购买进度", progress=dict(ctx.progress))
    return TaskResult(BUY_ID, SUBMITTED if bought else BLOCKED if "失败" in note else SKIPPED, note)
