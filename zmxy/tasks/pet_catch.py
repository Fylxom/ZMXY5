"""宠物捕捉（周常页，时光之舟下面）：进“御马监/御花园/阆风幽境/翠竹径”，用葫芦捕捉天马/灵花/白虎/熊猫。

同一卡片内另有独立诸星封印操作行（star_seal），关卡选择、次数与执行独立于宠物捕捉。

对照客户端 ``CatchPetCmd`` / ``E9003``：进副本后对可捕捉的宠物怪（Monster.canCatch=1）用葫芦，发一次
``scene.petHandler.capture {itemId, petId}``，响应 ``success==1`` 才算捕到（怪物消失）；没捕到怪物还在，可以再扔。
捕到（或葫芦用完）就结算副本，**按失败结算**（``win=0, star=0``，和主线的“不要通关”一样，通关次数 passNum 不增加）；捕捉结果未知或响应里的 ``success`` 无效时保留副本现场，不再发送后续请求。
副本本身不限次数、无消耗，只消耗葫芦。

道具读 ``PetCatch`` 表 ``catchPropId`` 的第一项（天马/灵花=木灵葫芦，白虎=灵金葫芦，熊猫=青篁葫芦），
不用火灵、紫金葫芦；一次捕捉只发一次，不自动重发。**按客户端脚本推出，没在真机上验证**，第一次跑请看日志。

筛选（只对天马、灵花）：``options["filters"][宠物编号]`` = ``{"stars": [1, 2], "s1": {...}, "s2": {...}, "release": .., "stop": ..}``（天马、灵花各一份），
捕到后按宠物实体（PetItemVo）的字段判断，留空 = 那一头不限：
``stars`` 开了哪一星就只收那一星、只用那一星的范围（都不开 = 不筛选）；``s1`` / ``s2`` 是 1 星 / 2 星各自的一组**范围**，宠物是几星就看哪一组：
生命 ``hp`` / 回血 ``rehp`` / 攻击 ``atk`` / 防御 ``def`` 资质、体质 ``tz``（``physical``）、根骨 ``gg``（``bone``）、潜力 ``ql``（``capacity``）、战力 ``fp``（``fightPower``）；
``hp`` = 下限、``hp_max`` = 上限，两头都含。各项会在哪个范围里波动见 ``ranges``（资质等读 Pet 表，战力按公式算）。
次数 = 捕到的只数（合不合格都算），背包满暂停时按宠物编号保存已捕只数、继续时扣除；
被顶号时按见证（背包里的葫芦数 + 这种宠物只数，见 ``settle_catch_witness``）自动判断那一扔捕没捕到；开了自动放生 / 捕到合格停止时还记下各只的 entityId，继续时先把多出来的那只按同一套标准筛（不合格放生、合格就停），见 ``_seen_prefix``；不合格的日志里写原因。``stop`` 为 True（默认关）时捕到第一只合格的就停。``release`` 为 True（默认关）时，不合格的在副本结算后放生
（``scene.petHandler.free {entityId, petId, petLevel: 1}``）；能不能放由 ``release_guard`` 决定，放不掉（被保护拦下 / 服务器拒绝）就停，不再捕。
有筛选条件但响应里读不到所需字段 → 停下，不猜，也不放生。

购买木灵葫芦是另一个任务 ``pet_gourd_buy``（宠物捕捉那一行上有自己的数量框和“执行”，和捕捉分开跑）：``options["pet_gourd_buy"]["buy"]`` = 0–``BUY_MAX``，留空 = 不买；
普通商店 ``Shop`` 表第 1 行，2000 灵魂一个，``scene.shopHandler.buy {shopId, count}``；单次最多 ``BATCH`` 个（真机上 10001 起被拒），超过就分批买，批与批之间隔 ``GAP`` 秒，灵魂不够买满就只买得起的数量。
"""

from __future__ import annotations

from collections.abc import Mapping

from .. import data, dungeon, api, state
from .. import protocol as p
from ..core import BLOCKED, PAUSED, SKIPPED, SUBMITTED, Choices, TaskContext, TaskResult, UncertainOutcome, task
from ..taskdef import RECHECK
from . import star_seal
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


class ConfirmedCaptureUnsettled(Exception):
    """捕捉已确认，但副本结算被服务器拒绝；保存捕捉数后暂停续跑。"""


def gourd_price() -> int | None:
    """商店里木灵葫芦的灵魂单价；表里对不上（不是灵魂标价 / 卖的不是木灵葫芦）返回 None。"""
    row = state.row("Shop", SHOP_ID)
    if (not row or row.get("consume_type") != "coin" or row.get("consume_subType") != "spirit"
            or row.get("sell_type") != "item" or state.num(row.get("sell_subType")) != GOURD_ID or state.num(row.get("sell_count")) != 1):
        return None
    price = state.num(row.get("consume_count"))
    return price if price and price > 0 else None


def _cooldown(exc: Exception) -> bool:
    text = str(exc).casefold().replace(" ", "")
    return "购买cd中" in text and "请稍后再试" in text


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
    bought, first = 0, True
    note = "" if total == want else f"（灵魂只够买 {total} 个）"
    while bought < total:
        count = min(BATCH, total - bought)
        for attempt in range(COOLDOWN_RETRIES + 1):
            if ctx.stopped or ctx.winding:
                return bought, f"已停止，买到木灵葫芦 {bought} 个"
            if not first and not ctx.sleep(GAP):
                return bought, f"购买间隔中断，买到木灵葫芦 {bought} 个"
            first = False
            if ctx.stopped or ctx.winding:
                return bought, f"已停止，买到木灵葫芦 {bought} 个"
            if base is not None:
                ctx.progress[W_BAG], ctx.progress[W_COUNT] = base + bought + 1, count
            try:
                api.buy_shop(ctx.request, SHOP_ID, count)
            except p.AllianceError as exc:  # 明确被拒 = 没买：见证作废（结果未知是 UncertainOutcome，不走这里，见证留着）
                ctx.progress.pop(W_BAG, None)
                ctx.progress.pop(W_COUNT, None)
                if _cooldown(exc) and attempt < COOLDOWN_RETRIES:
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
    """捕到的宠物合不合格：(True, "") / (False, 原因) / (None, 读不到什么，没法判断)。"""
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
            return False, f"{name} {value}<{least}"
        if most is not None and value > most:
            return False, f"{name} {value}>{most}"
    return True, ""


def catalog() -> list[tuple[int, str]]:
    return [(mid, t[0]) for mid in PETS if (t := target(mid))]


def species(mid: int) -> frozenset[int]:
    """这个副本捕到的宠物在背包里的编号：1 星 PetCatch.catchTargetId、2 星 UpQualityTargetId（捕捉时可能直接升 2 星）。"""
    t = target(mid)
    catch = data.row("PetCatch", t[1]) if t else None
    return frozenset(n for col in ("catchTargetId", "UpQualityTargetId") if (n := state.num((catch or {}).get(col))))


def pet_count(info, mid: int) -> int | None:
    """背包宠物栏（bag.pet）里这种宠物有几只；宠物栏缺失、有认不出编号的宠物 → None（不猜）。"""
    bag = info.get("bag") if isinstance(info, Mapping) else None
    pets = bag.get("pet") if isinstance(bag, Mapping) else None
    if isinstance(pets, Mapping):
        pets = list(pets.values())
    ids = species(mid)
    if not isinstance(pets, list) or not ids:
        return None
    total = 0
    for pet in pets:
        ident = state.num(pet.get("id")) if isinstance(pet, Mapping) else None
        if ident is None:
            return None
        total += ident in ids
    return total


# 捕捉见证（只在一次副本期间留着）：= 这一刻背包里该有的葫芦数 + 1 / 这种宠物只数 + 1（见证值必须是正整数）。
# 扔葫芦前记“扔之前”的数，服务器确认这一扔的结果后改成“扔之后”的数，副本结算完撤掉。
# 被顶号时见证留在断点里，重跑时 settle_catch_witness 拿重新登录读到的背包对比：
#   葫芦少 1、宠物多 1 = 那一扔捕到了（记一只）；葫芦少 1、宠物不变 = 扔了没捕到；都没变 = 没扔（或打断的是进副本 / 结算）。
# 客户端 CatchPetCmd：capture 应答 code 200 就 CMD_CONSUME_ITEM（葫芦不管捕没捕到都扣）+ CMD_GIVE_ITEM（捕到的宠物进背包），
# 所以“捕到几只”能从宠物栏数出来；任务的次数本来就是“捕到几只”，按这个算不会多捕。
def _witness_keys(mid: int) -> tuple[str, str]:
    return f"g{mid}{RECHECK}", f"p{mid}{RECHECK}"  # 开头带字母：dungeon.settle_rechecks 只认数字开头的关卡见证，不会误收


# 开了自动放生 / 捕到合格停止（用户 2026-12-08 定的）：进副本前还记下宠物栏里这种宠物各只的 entityId（键 s{副本}:{entityId}?left = 1），
# 继续时宠物栏里多出来的那只就是被顶号时捕到、还没筛过的：按同一套标准筛，不合格就放生，合格且开了“捕到合格停止”就停。
def _seen_prefix(mid: int) -> str:
    return f"s{mid}:"


def entity_ids(info, mid: int) -> set[str] | None:
    """宠物栏里这种宠物的 entityId；宠物栏读不到、有这种宠物没有 entityId → None（不猜）。"""
    bag = info.get("bag") if isinstance(info, Mapping) else None
    pets = bag.get("pet") if isinstance(bag, Mapping) else None
    if isinstance(pets, Mapping):
        pets = list(pets.values())
    ids = species(mid)
    if not isinstance(pets, list) or not ids:
        return None
    out = set()
    for pet in pets:
        if isinstance(pet, Mapping) and state.num(pet.get("id")) in ids:
            eid = pet.get("entityId")
            if not isinstance(eid, str) or not eid:
                return None
            out.add(eid)
    return out


def _pet_by_entity(info, eid: str) -> dict | None:
    bag = info.get("bag") if isinstance(info, Mapping) else None
    pets = bag.get("pet") if isinstance(bag, Mapping) else None
    for pet in (pets.values() if isinstance(pets, Mapping) else pets if isinstance(pets, list) else ()):
        if isinstance(pet, dict) and pet.get("entityId") == eid:
            return pet
    return None


def _mark(ctx: TaskContext, mid: int, gourds: int, owned: int | None) -> None:
    if owned is not None:
        wg, wp = _witness_keys(mid)
        ctx.progress[wg], ctx.progress[wp] = gourds + 1, owned + 1


def _unmark(ctx: TaskContext, mid: int) -> None:
    for key in [k for k in ctx.progress if k in _witness_keys(mid) or k.startswith(_seen_prefix(mid))]:
        ctx.progress.pop(key, None)


def _mark_seen(ctx: TaskContext, mid: int, seen: set[str] | None) -> None:
    if seen is not None:
        ctx.progress.update({f"{_seen_prefix(mid)}{eid}{RECHECK}": 1 for eid in seen})


def _unscreened(ctx: TaskContext, mid: int, name: str, prior: Mapping[str, int]) -> dict | None | str:
    """进副本前记下的 entityId 之外、宠物栏里多出来的那只（被顶号时捕到、还没筛过）。没记 / 没多 → None；
    少了（期间放生过）、多了不止一只、读不到 → 原因。"""
    head = _seen_prefix(mid)
    seen = {k[len(head): -len(RECHECK)] for k in prior if k.startswith(head) and k.endswith(RECHECK)}
    if not seen and not any(k.startswith(head) for k in prior):
        return None
    now = entity_ids(ctx.info, mid)
    if now is None:
        return f"被顶号时捕到的{name}找不出是哪一只（读不到宠物栏），没法筛选，未继续捕捉"
    new = now - seen
    if not seen <= now or len(new) > 1:
        return f"被顶号时捕到的{name}找不出是哪一只（宠物栏和进副本前对不上，期间可能在别处捕过或放生过），未继续捕捉；请登录游戏核对"
    if not new:
        return None
    pet = _pet_by_entity(ctx.info, next(iter(new)))
    return pet if pet is not None else f"被顶号时捕到的{name}读不到宠物信息，没法筛选，未继续捕捉"


def settle_catch_witness(ctx: TaskContext, prior: Mapping[str, int]) -> tuple[dict[str, int], dict[int, dict]] | str:
    """断点里被顶号打断的那一次副本：按重新登录读到的葫芦数和宠物只数判断那一扔捕没捕到。
    返回 (去掉见证、补好只数的进度, {副本: 被顶号时捕到、还没筛过的那只})；读不到或对不上（期间在别处捕过 / 买过 / 放生过）→ 返回原因，不猜。"""
    mine = {key for mid in PETS for key in _witness_keys(mid)}
    out = {k: n for k, n in prior.items() if k not in mine and not any(k.startswith(_seen_prefix(mid)) for mid in PETS)}
    pending: dict[int, dict] = {}
    for mid in PETS:
        wg, wp = _witness_keys(mid)
        if wg not in prior and wp not in prior:
            continue
        found = _unscreened(ctx, mid, target(mid)[0] if target(mid) else str(mid), prior)
        if isinstance(found, str):
            return found
        if found is not None:
            pending[mid] = found
        t = target(mid)
        name = t[0] if t else str(mid)
        before_g, before_p = prior.get(wg, 0) - 1, prior.get(wp, 0) - 1
        counts = [state.bag_count(ctx.info, item) for item in (t[2] if t else ())]
        now_g = None if not counts or None in counts else sum(counts)
        now_p = pet_count(ctx.info, mid)
        if before_g < 0 or before_p < 0 or now_g is None or now_p is None:
            return f"被顶号时那一次{name}捕没捕到确认不了（读不到背包里的葫芦或宠物数量，或断点不完整），未继续捕捉"
        if (now_g, now_p) == (before_g - 1, before_p + 1):
            out[str(mid)] = out.get(str(mid), 0) + 1
            ctx.log(f"被顶号时那一次捕到了{name}（葫芦 {before_g} → {now_g}，{name} {before_p} → {now_p} 只），记一只")
        elif now_p == before_p and now_g in (before_g, before_g - 1):
            ctx.log(f"被顶号时那一次没捕到{name}（葫芦 {before_g} → {now_g}，{name}仍是 {now_p} 只），接着捕")
        else:
            return (f"被顶号时那一次{name}捕没捕到确认不了（葫芦 {before_g} → {now_g}，{name} {before_p} → {now_p} 只，"
                    "期间可能在别处捕过、买过或放生过），未继续捕捉；请登录游戏核对后再执行")
    return out, pending


def _settle_room(req, client: int, server: int, caught: bool, name: str, count: int) -> None:
    """按失败结算，不增加 passNum。已确认捕到时，结算的异常要带上这一点：继续运行不能重抓一只。"""
    try:
        dungeon._settle(req, client, server, win=False)
    except UncertainOutcome as exc:
        if caught:
            raise UncertainOutcome(f"已确认捕到 {name}（累计 {count} 只），但副本结算结果未知：{exc}") from exc
        raise
    except dungeon.Stop as exc:
        if caught:
            raise ConfirmedCaptureUnsettled(f"已确认捕到 {name}（累计 {count} 只），但副本结算未确认：{exc}") from exc
        raise


def catch_once(ctx: TaskContext, mid: int, name: str, pet_id: int, left: dict[int, int], gains: dungeon.Gains, notes: list[str],
               captured_before: int, flt, verdicts: list, owned: int | None = None,
               seen: set[str] | None = None) -> tuple[bool, str | None]:
    """进一次副本捕捉。返回 (是否捕到, 停止原因)；停止原因为 None 表示可以继续下一次。
    flt：筛选条件（None = 不筛）；捕到时把 (check 的结果…, 宠物实体) 追加进 verdicts。
    owned：背包里这种宠物现在几只（None = 不留见证，被顶号照旧问用户）；见证规则见 ``_witness_keys`` 上的说明。"""
    if ctx.stopped:
        return False, "已被用户停止"
    try:
        _mark_seen(ctx, mid, seen)  # 开了自动放生 / 捕到合格停止才有（见 _seen_prefix）
        result = _catch_room(ctx, mid, name, pet_id, left, gains, notes, captured_before, flt, verdicts, owned)
    except UncertainOutcome:
        raise  # 见证留在 ctx.progress 里，随断点保存
    except BaseException:
        _unmark(ctx, mid)
        raise
    _unmark(ctx, mid)
    return result


def _catch_room(ctx: TaskContext, mid: int, name: str, pet_id: int, left: dict[int, int], gains: dungeon.Gains, notes: list[str],
                captured_before: int, flt, verdicts: list, owned: int | None) -> tuple[bool, str | None]:
    session = ctx.session
    _mark(ctx, mid, sum(left.values()), owned)

    def req(route: str, body=None):
        response = ctx.request(route, body)
        pushes = session.drain_pushes()
        gains.add(response, pushes)
        if route == R_CAPTURE and dungeon._find(response, ("success",)) == 1:
            notes.append(describe(response, pushes))
            if flt is not None:
                pet = entity(response, pushes)
                verdicts.append((*check(pet, flt), pet) if pet is not None else (None, "响应里找不到宠物信息", None))
        return response

    client = dungeon.random.randint(0, 9999)
    try:
        created = req(dungeon.R_CREATE, {"mid": mid, "rnd": client})
    except p.AllianceError as exc:
        return False, f"创建失败：{exc}"
    server = dungeon._find(created, ("rnd", "random", "serverRnd", "server_rnd"))
    if server is None:
        return False, "创建响应缺少 rnd，未结算"
    caught, why = False, None
    settle_room = True
    try:
        while not caught:
            item = next((i for i, n in left.items() if n > 0), None)
            if item is None:
                why = "葫芦用完了"
                break
            if ctx.stopped:
                why = "已被用户停止"
                break
            left[item] -= 1  # 先占用：请求后无论结果都当作用掉，不自动退回
            try:
                response = api.capture_pet(req, item, pet_id)
            except UncertainOutcome:
                settle_room = False  # 捕捉可能已成功；保留副本供用户核对，不再发后续请求
                raise
            except p.AllianceError as exc:
                why = f"捕捉被拒绝：{exc}"
                break
            flag = dungeon._find(response, ("success",))
            if flag not in (0, 1):
                settle_room = False  # 响应不能证明成功或失败；保留现场，也不继续消耗葫芦
                why = "捕捉响应里的 success 缺失或无效，无法确认结果"
                break
            caught = flag == 1
            if caught:
                # 捕获成功已由服务器确认；即使随后失败结算中断，继续运行也不能重抓一只。
                ctx.progress[str(mid)] = captured_before + 1
            _mark(ctx, mid, sum(left.values()), None if owned is None else owned + caught)  # 这一扔有结果了：见证改成扔之后的数
    finally:
        if settle_room:
            _settle_room(req, client, server, caught, name, captured_before + 1)
    return caught, why


def release(ctx: TaskContext, pet: dict) -> str | None:
    """放生一只筛选不合格的宠物（副本结算之后发）。返回没放成的原因，放掉了 = None。放生保护拒绝、服务器拒绝都只是没放成。"""
    if ctx.stopped:
        return "已被用户停止，未放生"
    try:
        api.free_pet(ctx.request, pet.get("entityId"), pet.get("id"), 1)
    except p.AllianceError as exc:
        return str(exc)
    return None


class _Tally:
    """一种宠物这次执行的战果。done 含暂停前已捕到的只数，got 是合格的。"""

    def __init__(self, done: int) -> None:
        self.done, self.got, self.rejected, self.freed = done, 0, 0, 0
        self.details: list[str] = []

    def summary(self, name: str, filtered: bool) -> str:
        kept = self.rejected - self.freed
        fate = "没放生" if not self.freed else "已放生" if not kept else f"放生 {self.freed} 只，{kept} 只没放生"
        head = f"{name}×{self.done}" + (f"，合格 {self.got} 只" if filtered else "") + (f"，不合格 {self.rejected} 只（{fate}）" if self.rejected else "")
        return head + (f"（{'、'.join(self.details)}）" if self.details else "")


def _reject(ctx: TaskContext, tally: _Tally, ok: bool | None, reason: str, pet, notes: list[str], free: bool) -> tuple[str, str | None]:
    """处理没过筛选的一只，返回 (日志说明, 停止原因)。"""
    note = f"{notes[0] if notes else ''} 不合格：{reason}".strip()
    if ok is None:  # 读不到字段：不猜，停下来看日志核对（也不放生）
        return note, f"捕到了但无法筛选（{reason}），已停止"
    tally.rejected += 1
    if not free:
        return note, None
    failed = release(ctx, pet)  # 副本已结算；放不放得掉由放生保护说了算
    if failed is None:
        tally.freed += 1
        return note + "，已放生", None
    return note + f"，没放生（{failed}）", "不合格的宠物没放生成功，已停止"  # 放不掉就别再捕了，免得不合格的越攒越多


def _catch_kind(ctx: TaskContext, mid: int, name: str, pet_id: int, times: int, left: dict[int, int], done: int, use,
                gains: dungeon.Gains, parts: list[str], unscreened: dict | None = None) -> str | None:
    """捕一种宠物，直到次数够了或该停。战果写进 parts，返回停止原因。
    unscreened：被顶号时捕到、还没筛过的那只（settle_catch_witness 找出来的，已算在 done 里）：先按同一套标准筛它。"""
    free = use is not None and use.get("release") is True  # 自动放生不合格的：默认关，筛选里的开关
    first = use is not None and use.get("stop") is True  # 捕到合格停止：默认关，筛选里的开关
    tally, stop = _Tally(done), None
    # 背包里这种宠物几只：开头读一次，之后按确认捕到 / 放生的只数推算。
    # 开了自动放生 / 捕到合格停止时还要记下各只的 entityId（seen），被顶号后才认得出哪只是新捕的、还没筛过；读不到就不留见证（照旧问用户）
    owned = pet_count(ctx.info, mid)
    seen = entity_ids(ctx.info, mid) if free or first else None
    if (free or first) and seen is None:
        owned = None
    if unscreened is not None and use is not None:  # seen / owned 是重新登录读的，已经含这只
        ok, reason = check(unscreened, use)
        head = "被顶号时捕到的那只"
        if ok is True:
            tally.got += 1
            tally.details.append(f"{head} 合格：{detail(unscreened)}")
        else:
            freed = tally.freed
            note, halt = _reject(ctx, tally, ok, reason, unscreened, [head], free)
            tally.details.append(note)
            if tally.freed > freed:  # 放掉了：宠物栏里没有它了
                owned = None if owned is None else owned - 1
                if seen is not None:
                    seen.discard(unscreened.get("entityId"))
            if halt:
                parts.append(tally.summary(name, True))
                return f"{name}：{halt}"
        ctx.log(f"{name}：{tally.details[-1]}")
        if first and tally.got:
            ctx.log(f"{name}：捕到合格的了，停止")
            parts.append(tally.summary(name, True))
            return None
    while tally.done < times:
        if ctx.stopped:
            stop = f"{name}：已被用户停止"
            break
        notes: list[str] = []
        verdicts: list[tuple[bool | None, str]] = []
        caught, why = catch_once(ctx, mid, name, pet_id, left, gains, notes, tally.done, use, verdicts, owned, seen)
        ok, reason, pet = verdicts[0] if verdicts else (True, "", None)
        tally.done += caught
        owned = None if owned is None else owned + caught
        if caught and seen is not None:
            eid = pet.get("entityId") if isinstance(pet, dict) else None
            if isinstance(eid, str) and eid:
                seen.add(eid)
            else:  # 认不出新捕的是哪一只：之后不留见证，被顶号照旧问用户
                seen = owned = None
        if caught:
            ctx.progress[str(mid)] = tally.done  # 只记服务器明确确认捕到的宠物
        if caught and use is not None and ok is not True:
            caught = False
            freed = tally.freed
            note, halt = _reject(ctx, tally, ok, reason, pet, notes, free)
            if tally.freed > freed:  # 放掉了：宠物栏里没有它了
                owned = None if owned is None else owned - 1
                if seen is not None:
                    seen.discard(pet.get("entityId"))
            why = why or halt
            notes = [note]
        elif caught and use is not None and isinstance(pet, dict):
            notes = [f"{notes[0] if notes else ''} 合格：{detail(pet)}".strip()]
        tally.got += caught
        tally.details.extend(notes)
        ctx.log(f"{name} 捕到 {tally.done}/{times}" + (f"，合格 {tally.got}" if use is not None else "") + (f"（{notes[0]}）" if notes else ""))
        if why:
            stop = f"{name}：{why}"
            break
        if first and tally.got:
            ctx.log(f"{name}：捕到合格的了，停止")
            break
    if tally.done or tally.details:
        parts.append(tally.summary(name, use is not None))
    return stop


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


def _with_summary(parts: list[str], text: str) -> str:
    return "捕到 " + "、".join(parts) + "；" + text if parts else text


@task(ID, "宠物捕捉", keys={"filters"}, writes={dungeon.R_CREATE, dungeon.R_FINISH, R_CAPTURE, R_FREE}, group="周常", times_max=MAX_TIMES, times_default=1,
      choices=Choices(catalog, "宠物", cols=4, limit=1,
                      caption="选要捕捉的宠物；行上的次数 = 最多捕到几只（合不合格都算）"))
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
        return TaskResult(ID, SKIPPED, "次数留空，不执行")
    settled = settle_catch_witness(ctx, dungeon.resume_done(ctx))  # 被顶号打断的那一扔：按背包里的葫芦和宠物数判断
    if isinstance(settled, str):
        return TaskResult(ID, BLOCKED, settled)
    prior, unscreened = settled
    ctx.progress.update(prior)
    if not unscreened and all(prior.get(str(mid), 0) >= times for mid, *_rest in targets):
        return TaskResult(ID, SUBMITTED, "暂停前已经捕到设置的次数")
    filters = ctx.options.get("filters")  # 筛选按宠物各记各的：{"10001": {...}, "10002": {...}}
    filters = filters if isinstance(filters, dict) else {}
    gains, parts, stop = dungeon.Gains(), [], None
    try:
        for mid, name, pet_id, items in targets:
            if ctx.stopped:
                stop = "已被用户停止"
                break
            flt = filters.get(str(mid))
            use = flt if mid in FILTERABLE and active(flt) else None  # 白虎、熊猫不筛
            left = {}
            for item in items:
                n = state.bag_count(ctx.info, item)
                if n is None:
                    return TaskResult(ID, BLOCKED, _with_summary(parts, f"读不到背包里的葫芦数量，{name}未执行"))
                left[item] = n
            done = prior.get(str(mid), 0)
            pending = unscreened.get(mid) if use is not None else None
            if pending is None and done >= times:
                parts.append(f"{name}×{done}（暂停前已完成）")
                continue
            if pending is None and not any(left.values()):
                ctx.log(f"{name}：没有葫芦，跳过")
                continue
            stop = _catch_kind(ctx, mid, name, pet_id, times, left, done, use, gains, parts, pending)
            if stop and not stop.endswith("葫芦用完了"):
                break
            stop = None  # 葫芦用完只影响这种宠物，下一种用的是别的葫芦
    except ConfirmedCaptureUnsettled as exc:
        return TaskResult(ID, PAUSED, _with_summary(parts, f"{exc}；已保存捕捉计数，请先核对并处理当前副本，再点「继续」"),
                          progress=dict(ctx.progress))
    except dungeon.Stop as exc:
        stop = str(exc)
    except UncertainOutcome as exc:
        raise UncertainOutcome(f"{'，'.join(parts) or '尚未捕到'}；{exc}") from exc
    if ctx.stopped:
        return TaskResult(ID, PAUSED, _with_summary(parts, "已被用户停止；捕捉进度已保存"), progress=dict(ctx.progress))
    if stop:
        return TaskResult(ID, BLOCKED, _with_summary(parts, f"停止于 {stop}"))
    return TaskResult(ID, SUBMITTED if parts else SKIPPED, "捕到 " + "、".join(parts) if parts else "没有捕到（葫芦不足）")


BUY_ID = "pet_gourd_buy"


@task(BUY_ID, "购买木灵葫芦", keys={"buy"}, writes={R_BUY}, spends={R_BUY}, group="周常")
def run_buy(ctx: TaskContext) -> TaskResult:
    raw = ctx.options.get("buy")
    want = 0 if raw in (None, "") else state.num(raw)
    if want is None or not 0 <= want <= BUY_MAX:
        return TaskResult(BUY_ID, BLOCKED, f"数量必须在 0–{BUY_MAX} 之间（留空不买），未执行")
    if want == 0:
        return TaskResult(BUY_ID, SKIPPED, "数量留空，不购买")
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
