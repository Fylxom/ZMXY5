"""御灵连招伤害模拟：照客户端的伤害公式，算一套出招顺序打在一个固定 Boss 上的伤害。只算不联网，入口 ``tools/combo_sim.py``。

对照客户端 ``BattleModelManager.calDamage / calPhysicalDamage``、``DamageControl.onHurt``、``roles/Yy.as``、``yys/YyDogEntity.as`` 和
``Skill / Buff / Role / SecretSkill / Monster / Dungeon / EXP`` 表。

一下伤害 =（max(总攻击 − Boss 防御, 1) × 技能倍率 + 技能固定值）× 暴击 ×（1 − 抗性）× 易伤，其中

- 技能倍率 = ``skillDefault + skillAdd × min(等级 − 1, skillAddLevelMax)``；无双（``skillType`` 3）的等级用人物等级。
- 暴击率 =（暴击 + 秘籍加的）÷ Boss 那一级的 ``criticalMax`` − Boss 韧性 ÷ 我这一级的 ``toughnessMax``，夹在 0–1；
  暴击伤害多出的倍数 = 1 + 幸运 ÷ Boss 那一级的 ``luckyMax`` − Boss 守护 ÷ 我这一级的 ``guardianMax``，夹在 0–2。算的是期望，不掷骰子。
- 抗性按技能属性（``type``）取；负的抗性 r 直接多打 |r|%（联盟 Boss 九阶起挂着“王母祝福”，风、暗各降了一截）。
- 易伤 / 增伤合成一个数 d = 受伤增减 − 出伤增减：d < 0 时 ×(1 + |d|%)，d > 0 时 ×(1 − d ÷ (d + 100))。
- 真伤（烬夜 5 阶）：那一成几不吃防御、不吃抗性。

御灵自己的规矩：

- 带了幻夭魅魂 / 暗狐逐影 / 炎狐颂佑才有夭夭 / 烬夜 / 炎璃；三只狐**共用一条狐灵能量**（上限 50，带灵契 100）。
  能量到 0 / 20 / 50 / 70 / 90 是 1–5 阶；引导哪只狐出手，它就按当时的阶出招，再扣 5 / 15 / 40 / 55 / 70 点。
- 出招涨能量：伞曳流云、旋伞遁影、玉轮逐风、狐影天袭、天狐降世各 20，普攻 10，狐火萦身按等级 40–100。一只狐都没带时不涨。
- 夭夭出手给 Boss 挂易伤（10.5 秒）；烬夜 4 阶起挂标记（8 秒），狐影天袭、天狐降世打带标记的多 15%；炎璃给自己加攻击（3 阶起加暴击，5 阶加幸运），10 秒。
- 狐影天袭、天狐降世：每带一只狐多放它那一份。

**没法从表里读出来、只能估的两样**（真机对过以后改 ``HITS`` / ``CAST``）：

- 每招打中几下：一招有好几个判定框，各自最多打几下（框上的 ``atkMax``），打不打得到看站位。默认按技能表上这一招写的下数封顶
  （``Skill.atkMax``：天狐降世 9 下、狐影天袭 2 下加爆炸 2 下……）；``FULL`` 改成真就是每个框都打满（天狐降世 29 下），是贴脸的上限。
  拿 2026-10-10 那场联盟 Boss 对过（辞云见衡月 229 秒打了 4.58 亿，每秒 200 万）：封顶的算法站着不动每秒 340 万（战力涨到 201 万以后的面板），扣掉走位、倒地、缺蓝后是一个量级；
  打满的算法每秒 780 万，高得离谱，所以默认用封顶的。
- 每招出手占多久：动画长度在美术资源里。这里用表里“出手期间不能动”那一段（``type`` 5 的 ``shootTime``），没有就按最后一个判定框出现的那一帧再加 ``TAIL`` 帧。

这两样只影响总数，不大影响“哪套顺序更好”——顺序的差别主要来自能量和阶数，那些是照表算的。
"""

from __future__ import annotations

import heapq
import json
from dataclasses import dataclass, field
from itertools import count
from typing import Any, Callable, Iterable, Mapping

FPS = 30            # 客户端一秒 30 帧，``shootFrame`` 按这个换成秒
TAIL = 8            # 没有“不能动”那一段的招：最后一个判定框出来以后再占几帧
MIN_CAST = 0.4      # 一招最少占这么久
XP_FULL = 10000
XP_LOCK = 15.0        # 放了无双以后这么多秒里怒气条在往下掉，打中不涨怒气（UserVO.doInAdvanceTime / UserVOBase.updateXP 的 isUsingWuShuan）     # 无双要的怒气（``Common.xpMax``）
MAX_SKILL = 37      # ``Common.maxSkillLevel``：狐出招时用的引导技能等级封顶
ATTACK = 1008010    # 普攻（瑶瑶只有一段）
FOX_ACTIONS = ("skill3", "skill8", "skill11")   # 幻夭魅魂 / 暗狐逐影 / 炎狐颂佑：带了才有对应的狐
ALL_FOX = ("skill12", "skillXp2")               # 狐影天袭 / 天狐降世：三只狐各出一份；打带标记的多 15%
RESIST = (None, "lightResist", "darkResist", "waterResist", "fireResist", "woodResist", "soilResist", "windResist", "rayResist")  # ``ResistType.Types``
FULL = False        # 真 = 每个判定框都打满（贴脸的上限）；假 = 一招里每个技能最多打技能表写的下数（``Skill.atkMax``）。见文件头
HITS: dict[int, float] = {}   # 技能 id → 命中打几折（真机数出来的下数 ÷ 这里算的下数）。没写的按判定框打满算（1）
CAST: dict[int, float] = {}   # 技能 id → 出手占多少秒。真机量过的写这里
PASSIVE_LINGQI = 1308210      # 灵契：狐能到 5 阶、能量上限 100
NORMAL = "普攻"


def _nums(text: Any) -> list[float]:
    return [float(x) for x in str(text).split(";") if x not in ("", "None")] if text is not None else []


def _at(values: list[float], level: int) -> float:
    """按等级取表里那一列（``cd``、``consumeMP`` 第 0 格是 0 级）；等级超出就取最后一格。"""
    return values[min(level, len(values) - 1)] if values else 0.0


def strikes(row: Mapping[str, Any]) -> list[tuple[float, int, int]]:
    """一个技能的判定框 → [(出手后第几秒, 伤害按哪个技能的倍率算, 最多打几下)]。

    同一个 ``attackedNumShareGroup`` 的框合起来只算一份；接着父框的（``attackedNumShareParent``）也并进父框那一份；
    框上写了 ``skillid`` 的（狐影天袭的爆炸）用那个技能的倍率。"""
    out: list[tuple[float, int, int]] = []
    seen: set[Any] = set()

    def walk(node: Mapping[str, Any], at: float, parent: Any) -> None:
        at += (node.get("shootFrame") or 0) / FPS
        key = parent
        if node.get("hasDamage") and node.get("atkMax"):
            if not (node.get("attackedNumShareParent") and parent is not None):
                key = ("g", node["attackedNumShareGroup"]) if node.get("attackedNumShareGroup") else object()
            if key not in seen:
                seen.add(key)
                out.append((at, int(node.get("skillid") or 0) or int(row["id"]), int(node["atkMax"])))
        if isinstance(node.get("next"), Mapping):
            walk(node["next"], at + float(node.get("shootTime") or 0), key)

    for top in (row.get("param") or {}).get("s") or []:
        walk(top, 0.0, None)
    return sorted(out)


def cast_seconds(row: Mapping[str, Any]) -> float:
    """这一招占多久（估的，见文件头）。"""
    if int(row["id"]) in CAST:
        return CAST[int(row["id"])]
    tops = (row.get("param") or {}).get("s") or []
    locks = [(n.get("shootFrame") or 0) / FPS + float(n.get("shootTime") or 0) for n in tops if n.get("type") == 5]
    last = max(((n.get("shootFrame") or 0) for n in tops if n.get("hasDamage") or n.get("type") == 14), default=0)
    return max(max(locks) if locks else (last + TAIL) / FPS, MIN_CAST)


@dataclass
class Boss:
    name: str
    level: int
    phy_def: float
    toughness: float
    guardian: float
    resist: dict[str, float] = field(default_factory=dict)   # 抗性名 → 值（负的 = 被降过）


@dataclass
class Me:
    level: int
    atk: float                # 最终面板的攻击、暴击、幸运
    critical: float
    lucky: float
    base_critical: float      # 没算装备的那一份：秘籍的“暴击 / 幸运提高”是在它上面乘
    base_lucky: float
    skills: dict[int, int]    # 技能 id → 等级
    bar: list[int]            # 带上场的技能（最多 5 个）
    passive: int
    ult: int
    cheats: set[int] = field(default_factory=set)   # 装着的秘籍 id
    mp_max: float = 0.0
    re_mp: float = 0.0


@dataclass
class Result:
    seconds: float
    total: float = 0.0
    by_skill: dict[str, float] = field(default_factory=dict)
    casts: dict[str, int] = field(default_factory=dict)
    mp: float = 0.0
    idle: float = 0.0           # 干等冷却的秒数
    mp_left: float | None = None   # 算蓝的时候：停手时还剩多少蓝
    cycles: list[dict[str, float]] = field(default_factory=list)   # 攒无双 → 放无双 → 等冷却，每转一圈记一笔
    log: list[str] = field(default_factory=list)

    @property
    def dps(self) -> float:
        return self.total / self.seconds if self.seconds else 0.0


class Tables:
    """要用的几张表。``rows`` 给什么就用什么（测试里塞手写的几行），没给就读 ``zmxy.data``。"""

    def __init__(self, skill: Mapping[str, Any] | None = None, buff: Mapping[str, Any] | None = None, role: Mapping[str, Any] | None = None,
                 secret: Mapping[str, Any] | None = None, exp: Mapping[str, Any] | None = None) -> None:
        from . import data
        self.skill = skill if skill is not None else data.table("Skill")
        self.buff = buff if buff is not None else data.table("Buff")
        self.role = role if role is not None else data.table("Role")
        self.secret = secret if secret is not None else data.table("SecretSkill")
        self.exp = exp if exp is not None else data.table("EXP")

    def cap(self, level: int, name: str) -> float:
        return float(self.exp[str(level)][name])

    def buff_value(self, group: int | str, level: int = 1) -> Mapping[str, Any] | None:
        """按等级取一档增益：id = 组号 × 100 + 等级；这一级没有就往下找到有的那一级。"""
        for lv in range(max(level, 1), 0, -1):
            row = self.buff.get(f"{group}{lv:02d}")
            if row:
                return row
        return None


def boss_of(dungeon_id: int | str) -> Boss:
    """副本 → 里面那只 Boss，连同副本给它挂的抗性增减（``custom.bossBuffIds``）。"""
    from . import data
    dungeon = data.row("Dungeon", dungeon_id)
    if not dungeon:
        raise LookupError(f"没有这个副本：{dungeon_id}")
    mob = data.row("Monster", str(dungeon["monsterID"]).split(";")[0])
    resist = {name: float(mob.get(name) or 0) for name in RESIST[1:]}
    custom = dungeon.get("custom")
    for bid in ((json.loads(custom) if isinstance(custom, str) else custom or {}).get("s") or {}).get("bossBuffIds") or []:
        row = data.row("Buff", bid) or {}
        if row.get("attributeT") in resist:
            resist[row["attributeT"]] += float(row.get("attributeV3") or 0)
    return Boss(mob["name"], int(mob["level"]), float(mob["phyDef"]), float(mob.get("toughness") or 0), float(mob.get("guardian") or 0), resist)


class Sim:
    """一个人 + 一只 Boss。``run`` 每次从头打一遍，互不影响。"""

    def __init__(self, me: Me, boss: Boss, tables: Tables | None = None) -> None:
        self.me, self.boss, self.t = me, boss, tables or Tables()
        t = self.t
        role = t.role[str(self._role_id())]
        custom = role.get("custom")
        self.power_rule = (json.loads(custom) if isinstance(custom, str) else custom)["s"]
        self.power_max = self.power_rule["powerMax"][1 if me.passive == PASSIVE_LINGQI else 0]
        self.rows = {sid: t.skill[str(sid)] for sid in [*me.bar, me.ult, ATTACK] if str(sid) in t.skill}
        self.names = {NORMAL: ATTACK, **{self.rows[s]["name"]: s for s in [*me.bar, me.ult] if s in self.rows}}
        self.action = {sid: row.get("actionName") for sid, row in self.rows.items()}
        # 带了哪只狐：引导技能的动作名 → (狐的 id, 引导技能 id)
        self.foxes = {act: (int(mid), sid) for act, mid in self.power_rule["midTakeBySKill"] for sid in me.bar if self.action.get(sid) == act}
        self.crit_cap, self.lucky_cap = t.cap(boss.level, "criticalMax"), t.cap(boss.level, "luckyMax")
        self.tough_cap, self.guard_cap = t.cap(me.level, "toughnessMax"), t.cap(me.level, "guardianMax")
        self.my_crit_cap, self.my_lucky_cap = t.cap(me.level, "criticalMax"), t.cap(me.level, "luckyMax")
        self._read_cheats()

    def _role_id(self) -> int:
        """哪个角色带着这套技能（御灵 2028 / 神·御灵 2098）：技能列表里有狐影天袭的是神·御灵。"""
        return next((int(rid) for rid in ("2098", "2028", "2018", "2008")
                     if rid in self.t.role and all(str(s) in str(self.t.role[rid].get("skills")).split(";") for s in self.me.bar)), 2098)

    def _read_cheats(self) -> None:
        """装着的秘籍 → 每个技能的暴击 / 幸运加成、伤害倍数、多出的真伤、多涨的能量。"""
        self.cheat_attr: dict[int, dict[str, float]] = {}   # 技能 id → {"critical": 0.02, "lucky": 0.042}
        self.ratio: dict[int, float] = {}                   # 生效的技能 id → 伤害多百分之几
        self.more_real: dict[int, float] = {}               # 生效的技能 id → 真伤比例多多少
        self.more_power: dict[int, int] = {}                # 技能 id → 出招多涨的能量
        self.fox_buff: dict[int, list[int]] = {}            # 狐的技能 id → 秘籍多挂的增益组（炎狐颂佑·攻 / ·暴）
        for cid in self.me.cheats:
            row = self.t.secret.get(str(cid))
            if not row:
                continue
            bind = int(row.get("bindSkillId") or 0)
            if row.get("skillAttrT"):
                attrs = self.cheat_attr.setdefault(bind, {})
                attrs[row["skillAttrT"]] = attrs.get(row["skillAttrT"], 0.0) + float(row.get("skillAttrV") or 0)
            custom = row.get("custom")
            extra = ((json.loads(custom) if isinstance(custom, str) and custom else custom or {}).get("s") or {})
            if extra.get("releaseAddPowerNum"):
                self.more_power[bind] = self.more_power.get(bind, 0) + int(extra["releaseAddPowerNum"])
            for sid in extra.get("summonMonsterSkills") or []:
                if extra.get("realDamagePercent"):
                    self.more_real[int(sid)] = self.more_real.get(int(sid), 0.0) + float(extra["realDamagePercent"])
                for group in extra.get("buffToMyCamp") or []:
                    self.fox_buff.setdefault(int(sid), []).append(int(group))
            for group in extra.get("buffIds") or []:
                buff = self.t.buff_value(group)
                if buff and buff.get("type") == 72:   # “伤害增加”：只对 validSkills 里的技能
                    for sid in _nums(buff.get("validSkills")):
                        self.ratio[int(sid)] = self.ratio.get(int(sid), 0.0) + float(buff.get("attributeV1") or 0)

    # ---- 一下伤害 ----

    def hit(self, cfg: int, level: int, owner: int, *, atk_up: float = 0.0, crit_up: float = 0.0, lucky_up: float = 0.0,
            weak: float = 0.0, marked: bool = False) -> float:
        """``cfg`` 这个技能打中一下的期望伤害。``level`` = 它按哪一级算；``owner`` = 玩家按的是哪个技能（秘籍、标记按它认）。"""
        me, boss, row = self.me, self.boss, self.t.skill[str(cfg)]
        steps = (me.level if row.get("skillType") == 3 else level) - 1
        if (row.get("skillAddLevelMax") or 0) > 0 or row.get("skillType") == 3:
            steps = min(steps, row.get("skillAddLevelMax") or 0)
        mult = float(row.get("skillDefault") or 0) + float(row.get("skillAdd") or 0) * max(steps, 0) or 1.0
        adds = _nums(row.get("skillCountAdd"))
        flat = adds[min(max(level, 1), len(adds)) - 1] if adds else 0.0
        attrs = self.cheat_attr.get(owner, {})
        crit = (me.critical + crit_up + (me.base_critical + self.my_crit_cap * 2) * attrs.get("critical", 0.0)) / self.crit_cap - boss.toughness / self.tough_cap
        lucky = me.lucky + lucky_up + (me.base_lucky + self.my_lucky_cap * 2) * attrs.get("lucky", 0.0)
        more = 1 + lucky / self.lucky_cap - boss.guardian / self.guard_cap
        crit_gain = 1 + min(max(crit, 0.0), 1.0) * min(max(more, 0.0), 2.0)
        res = boss.resist.get(RESIST[row.get("type") or 0] or "", 0.0)
        res = res / (res + 100) if res > 0 else res / 100
        d = weak - (15.0 if marked and self.action.get(owner) in ALL_FOX else 0.0)   # 受伤增减 − 出伤增减
        rate = 1 - (d / (d + 100) if d > 0 else d / 100)
        gain = crit_gain * (1 + self.ratio.get(cfg, 0.0))
        real = float(row.get("realDamagePercent") or 0)
        real = real + self.more_real.get(cfg, 0.0) if real else 0.0
        atk = me.atk + atk_up
        normal = (max(atk - boss.phy_def, 1) * mult + flat) * gain * (1 - res) * (1 - real) * rate
        pure = real * (atk * mult + flat) * gain * float(row.get("realDamageRatio") or 1) * max(rate, 1.0)
        return normal + pure

    # ---- 打一遍 ----

    def tier(self, power: float) -> int:
        return sum(1 for need in self.power_rule["power"]["max"] if power >= need)

    def run(self, plan: Iterable[str], seconds: float = 60.0, *, priority: bool = False, fill: bool = True, xp: float = 0.0,
            log: bool = False, mana: bool = False, cycle: bool = False, keep: bool = False, once: bool = False) -> Result:
        """``plan`` = 技能名的顺序。``priority`` 为假：照顺序一招接一招循环，下一招还在冷却就先普攻（``fill`` 为假就干等），无双怒气不够就跳过；
        为真：每次出手都从头找第一个放得出来的，都放不出来就普攻。

        ``mana``：算蓝——满蓝开打，每秒回 ``re_mp``，剩的蓝不够放带上场里最费蓝的那个技能就停手（“一轮”），``seconds`` 只当封顶用。
        ``keep``（配 ``mana`` 用）：蓝不够也不停手，一直打满 ``seconds``——放不起的技能不放，拿普攻顶着等回蓝。大家打一样久，比搭配才公平。
        ``once``：放出第一个无双就收（在途的伤害落完），``res.seconds`` = 无双出手那一刻——只看“从 0 攒满一次”这一段用。
        ``cycle``：三段循环——①攒无双：照 ``plan`` 的先后有什么放什么（都在冷却就普攻）；②无双能量（怒气）满 100% 就放无双，和狐灵能量无关；
        ③等冷却：只普攻，等 ``plan`` 里的技能全部转好再回到 ①。``plan`` 里不用写无双。"""
        order = [self.names[name] for name in plan]
        if not order:
            raise ValueError("连招是空的")
        return _Run(self, seconds, xp, log, mana, keep).play(order, priority, fill, cycle, once)


class _Run:
    """``Sim.run`` 的一遍：时钟、冷却、增益、两种能量，和还没落地的伤害（按落地时刻排队）。"""

    def __init__(self, sim: Sim, seconds: float, xp: float, log: bool, mana: bool, keep: bool) -> None:
        self.sim, self.me, self.t = sim, sim.me, sim.t
        self.seconds, self.log, self.mana, self.keep = seconds, log, mana, keep
        self.res = Result(seconds)
        self.now = 0.0
        self.power = 0.0                # 狐灵能量
        self.xp = xp                    # 无双能量（怒气）
        self.xp_got: dict[tuple[int, int], float] = {}   # (第几次出手, 涨怒气按哪个技能算) → 这次出手已经涨了多少
        self.xp_lock = -1.0             # 到哪一秒为止不涨怒气
        self.mp = self.me.mp_max if mana else None
        self.limit = seconds            # 落地晚于这一刻的伤害不算
        self.ready: dict[int, float] = {}
        self.buffs: dict[str, tuple[float, float, float]] = {}   # 名字 → (哪一秒起, 到哪一秒, 数值)
        self.events: list[tuple[float, int, Callable[[float], None]]] = []
        self.tick, self.cast_no = count(), count()
        self.step = 0
        self.phase, self.mark = "build", {"start": 0.0, "from": 0.0}   # cycle 用：现在是哪一段、这一圈从哪一秒 / 多少伤害起算

    def on(self, name: str, at: float) -> float:
        start, end, value = self.buffs.get(name, (0.0, -1.0, 0.0))
        return value if start <= at < end else 0.0

    def later(self, at: float, fn: Callable[[float], None]) -> None:
        heapq.heappush(self.events, (at, next(self.tick), fn))

    def flush(self, until: float) -> None:
        while self.events and self.events[0][0] <= until:
            at, _, fn = heapq.heappop(self.events)
            fn(at)

    def cost(self, sid: int) -> float:
        return _at(_nums(self.sim.rows[sid].get("consumeMP")), self.me.skills.get(sid, 1))

    # ---- 出手 ----

    def damage(self, label: str, row: Mapping[str, Any], level: int, owner: int, start: float, cast: int,
               buff_on_hit: Callable[[float], None] | None = None) -> None:
        """一招的各个判定框排上队，到点落地。"""
        used: dict[int, int] = {}
        for at, cfg, hits in strikes(row):
            src = self.t.skill[str(cfg)]
            if not float(src.get("skillDefault") or 0):   # 倍率是 0 的框只是放特效 / 挂增益的
                continue
            if not FULL:   # 一招里同一个技能的各个框加起来，不超过技能表写的下数
                hits = min(hits, max(int(src.get("atkMax") or hits) - used.get(cfg, 0), 0))
                used[cfg] = used.get(cfg, 0) + hits
            hits = hits * HITS.get(cfg, 1.0)
            if not hits:
                continue

            def land(when: float, cfg=cfg, hits=hits, src=src) -> None:
                if when > self.limit:
                    return
                on = self.on
                one = self.sim.hit(cfg, level, owner, atk_up=on("atk", when), crit_up=on("critical", when), lucky_up=on("lucky", when),
                                   weak=on("weak", when), marked=on("mark", when) > 0)
                self.res.total += one * hits
                self.res.by_skill[label] = self.res.by_skill.get(label, 0.0) + one * hits
                key = (cast, int(src.get("addXpBySkillId") or cfg))
                room = float(src.get("addXPMax") or 0) - self.xp_got.get(key, 0.0)
                gain = max(min(float(src.get("addXP") or 0) * hits, room), 0.0) if when >= self.xp_lock else 0.0
                self.xp_got[key] = self.xp_got.get(key, 0.0) + gain
                self.xp = min(self.xp + gain, XP_FULL)
                if buff_on_hit:
                    buff_on_hit(when)
            self.later(start + at, land)

    def fox_out(self, act: str, level: int, owner: int, start: float, cast: int, label: str) -> None:
        """引导一只狐出手：按现在的阶出招、扣能量、挂它的增益。"""
        t, rule = self.t, self.sim.power_rule
        mid, _ = self.sim.foxes[act]
        stage = self.sim.tier(self.power)
        cost = next(costs for fox, costs in rule["power"]["sub"] if fox == mid)
        self.power = max(self.power + cost[stage - 1], 0)
        level = min(level, MAX_SKILL)
        first, *rest = [int(s) for s in str(t.role[str(mid)]["skills"]).split(";")]

        def at_stage(base: int) -> Mapping[str, Any]:
            row = t.skill[str(base)]
            subs = [int(s) for s in _nums(row.get("subSkillID"))]
            return t.skill[str(subs[min(stage - 2, len(subs) - 1)])] if stage > 1 and subs else row

        row = at_stage(first)
        groups = [int(g) for n in (row.get("param") or {}).get("s") or [] for key in ("myBuff", "buffTo2Ids") for g in _nums(n.get(key))]
        groups += [int(g) for g in _nums(row.get("buffId"))] + self.sim.fox_buff.get(int(row["id"]), [])

        def hang(when: float) -> None:
            buffs = self.buffs
            for group in groups:
                buff = t.buff_value(group, level if t.buff.get(f"{group}02") else 1)
                if not buff:
                    continue
                kind = buff.get("attributeT")
                name = {"atk": "atk", "critical": "critical", "lucky": "lucky", "dmgRate": "weak"}.get(kind) or ("mark" if group == 990072 else None)
                if not name:
                    continue
                value = float(buff.get("attributeV3") or 0) if name != "mark" else 1.0
                buffs[name + str(group)] = (when, when + float(buff.get("totalTime") or 0), value)
                total = sum(v for k, (s, e, v) in buffs.items() if k.startswith(name) and k != name and s <= when < e)
                buffs[name] = (when, max(e for k, (s, e, v) in buffs.items() if k.startswith(name) and k != name), total)

        if any(float(t.skill[str(c)].get("skillDefault") or 0) for _, c, _ in strikes(row)):
            hung: list[bool] = []

            def first_hit(when: float) -> None:   # 打中第一下才挂增益，只挂一回
                if not hung:
                    hung.append(True)
                    hang(when)
            self.damage(label, row, level, owner, start, cast, first_hit)
        else:
            self.later(start + next(((n.get("shootFrame") or 0) / FPS for n in (row.get("param") or {}).get("s") or [] if n.get("type") == 14), 0.0), hang)
        for base in rest:   # 烬夜冲完接砸地
            self.damage(label, at_stage(base), level, owner, start + cast_seconds(row), cast)
        if self.log:
            self.res.log.append(f"{start:6.2f}s  {label}（{t.role[str(mid)]['name']}{stage}阶），狐灵能量剩 {self.power:.0f}，无双能量 {self.xp / XP_FULL * 100:.0f}")

    def cast(self, sid: int) -> None:
        me, t, sim, res, now = self.me, self.t, self.sim, self.res, self.now
        row, level, act = sim.rows[sid], me.skills.get(sid, 1), sim.action.get(sid)
        name, no = (NORMAL if sid == ATTACK else row["name"]), next(self.cast_no)
        self.ready[sid] = now + _at(_nums(row.get("cd")), level)
        res.mp += _at(_nums(row.get("consumeMP")), level)
        if self.mp is not None:   # 出手这段时间里回的蓝一起算
            self.mp = min(self.mp - _at(_nums(row.get("consumeMP")), level) + me.re_mp * cast_seconds(row), me.mp_max)
        res.casts[name] = res.casts.get(name, 0) + 1
        if sid == me.ult:
            self.xp = 0.0
            self.xp_lock = now + XP_LOCK
        gain = (row.get("releaseAddPowerNum") or 0) + sim.more_power.get(sid, 0)
        custom = row.get("custom")
        by_level = ((json.loads(custom) if isinstance(custom, str) and custom else custom or {}).get("s") or {}).get("releaseAddPowerNums")
        if by_level:
            gain = by_level[min(level, len(by_level) - 1)]
        if sim.foxes:
            self.power = min(self.power + gain, sim.power_max)
        if self.log and act not in FOX_ACTIONS:
            res.log.append(f"{now:6.2f}s  {name}，狐灵能量 {self.power:.0f}，无双能量 {self.xp / XP_FULL * 100:.0f}")
        if act in FOX_ACTIONS:
            self.fox_out(act, level, sid, now, no, name)
        else:
            self.damage(name, row, level, sid, now, no)
        if act in ALL_FOX:   # 狐影天袭 / 天狐降世：带了哪只狐就多它那一份（夭夭那份按幻夭魅魂的等级）
            subs = [int(s) for s in _nums(row.get("subSkillID"))]
            for i, fox_act in enumerate(FOX_ACTIONS):
                if fox_act in sim.foxes and i < len(subs):
                    own = min(me.skills.get(sim.foxes[fox_act][1], 1), MAX_SKILL) if fox_act == "skill3" and act == "skill12" else level
                    self.damage(name, t.skill[str(subs[i])], own, sid, now, no)
        # 旋伞遁影、玉轮逐风落地留一把伞：不带青绡的被动只停半秒，打一下
        stay = [int(s) for s in _nums(row.get("subSkillID"))] if act in ("skill2", "skill4") else []
        if stay and str(stay[0]) in t.skill:
            self.later(now + cast_seconds(row), lambda when, s=stay[0]: self.umbrella(name, s, level, sid, when))
        self.now += cast_seconds(row)

    def umbrella(self, label: str, cfg: int, level: int, owner: int, when: float) -> None:
        if when <= self.limit:
            on = self.on
            one = self.sim.hit(cfg, level, owner, atk_up=on("atk", when), crit_up=on("critical", when), lucky_up=on("lucky", when), weak=on("weak", when))
            self.res.total += one
            self.res.by_skill[label] = self.res.by_skill.get(label, 0.0) + one

    def can(self, sid: int) -> bool:
        if self.keep and self.mp is not None and self.mp < self.cost(sid):
            return False
        return self.ready.get(sid, 0.0) <= self.now + 1e-9 and (sid != self.me.ult or self.xp >= XP_FULL)

    # ---- 一遍打下来 ----

    def play(self, order: list[int], priority: bool, fill: bool, cycle: bool, once: bool) -> Result:
        me, res, seconds = self.me, self.res, self.seconds
        need = max((self.cost(s) for s in me.bar if s in self.sim.rows), default=0.0)
        guard = 0
        while self.now < seconds and (guard := guard + 1) < 100000:
            self.flush(self.now)
            if once and res.casts.get(self.sim.rows[me.ult]["name"] if me.ult in self.sim.rows else "", 0):
                self.limit = self.now + 5
                res.seconds = self.ready[me.ult] - _at(_nums(self.sim.rows[me.ult].get("cd")), me.skills.get(me.ult, 1))
                break
            if self.mp is not None and self.mp < need and not self.keep:   # 蓝不够放最费蓝的那个了：这一轮到此为止，已经出手的打完
                self.limit = self.now + 3
                break
            if cycle:
                self.cycle_turn(order)
            else:
                self.plan_turn(order, priority, fill)
        if (self.mana or cycle) and not (once and self.now < seconds):
            res.seconds = min(self.now, seconds)
            if cycle and res.total > self.mark["from"]:
                res.cycles.append({"start": self.mark["start"], "ult": self.mark.get("ult", -1.0), "end": res.seconds, "damage": -1.0,
                                   "mp": self.mp if self.mp is not None else 0.0})
        self.flush(self.limit)
        if res.cycles and res.cycles[-1]["damage"] < 0:   # 没打完的最后一圈：在途的伤害落完再记
            res.cycles[-1]["damage"] = res.total - self.mark["from"]
        res.mp_left = self.mp
        return res

    def cycle_turn(self, order: list[int]) -> None:
        """三段循环里的一次出手（见 ``Sim.run`` 的 ``cycle``）。"""
        me, now = self.me, self.now
        skills = [s for s in order if s != me.ult]
        if self.phase == "rest" and all(self.ready.get(s, 0.0) <= now + 1e-9 for s in skills):
            self.res.cycles.append({"start": self.mark["start"], "ult": self.mark.get("ult", now), "end": now, "damage": self.res.total - self.mark["from"],
                                    "mp": self.mp if self.mp is not None else 0.0})
            self.phase, self.mark = "build", {"start": now, "from": self.res.total}
        if self.phase == "build" and me.ult and self.xp >= XP_FULL:
            self.mark["ult"] = now
            self.cast(me.ult)
            self.phase = "rest"
            if self.log:
                self.res.log.append(f"{self.now:6.2f}s  —— 无双放完，只普攻等冷却 ——")
            return
        self.cast(next((s for s in skills if self.can(s)), ATTACK) if self.phase == "build" else ATTACK)

    def plan_turn(self, order: list[int], priority: bool, fill: bool) -> None:
        """照顺序 / 按优先的一次出手；放不出来就普攻或干等。"""
        me, now = self.me, self.now
        if priority:
            pick = next((sid for sid in order if self.can(sid)), None)
        else:
            want = order[self.step % len(order)]
            if want == me.ult and self.xp < XP_FULL:
                self.step += 1
                return
            pick = want if self.can(want) else None
            self.step += pick is not None
        if pick is None:
            wait = min((self.ready.get(s, 0.0) for s in (order if priority else [want]) if s != me.ult or self.xp >= XP_FULL), default=now + MIN_CAST) - now
            broke = self.keep and self.mp is not None and not priority and self.mp < self.cost(want)
            if broke or (fill and (priority or wait >= cast_seconds(self.sim.rows[ATTACK]) / 2)):   # 蓝不够放下一招：普攻等回蓝
                pick = ATTACK
            else:
                self.res.idle += max(wait, 1 / FPS)
                self.now += max(wait, 1 / FPS)
                return
        self.cast(pick)


def me_from(user: Mapping[str, Any], panel: Mapping[str, Any]) -> Me:
    """服务器给的角色资料（``userdata``）+ 最终面板（``powerAttr``）→ ``Me``。"""
    keys = user.get("keyboard") or {}
    cheats = {int(cid) for group in (user.get("secretSkill") or {}).values() for cid, one in group.items() if one.get("equip")}
    return Me(level=int(user["level"]), atk=float(panel["atk"]), critical=float(panel["critical"]), lucky=float(panel["lucky"]),
              base_critical=float(user.get("critical") or 0), base_lucky=float(user.get("lucky") or 0),
              skills={int(k): int(v) for k, v in (user.get("skill") or {}).items()},
              bar=[int(keys[k]) for k in ("skill1", "skill2", "skill3", "skill4", "skill5") if keys.get(k)],
              passive=int(keys.get("SkillPassive") or 0), ult=int(keys.get("skillXp") or 0), cheats=cheats,
              mp_max=float(panel.get("mpMax") or 0), re_mp=float(panel.get("reMP") or 0))
