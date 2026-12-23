"""UID 资料：把 ``getOfflineUserInfo`` 的返回整理成给人看的“资料卡”（2026-11-14 重做，替换原 profile / fields）。

按游戏概念分页（概览、穿戴、技能、养成、相册、衣柜、背包、其他），每件东西一张卡片：名字（按品质着色）、右上角短标签、几行详情。
所有编号都查 cg1 表翻成名字（2026-11-14 用两个真实存档逐类核对过，全部对得上）；内部标识（entityId 等）不显示。
没认出来的字段不丢：放进“其他”页原样列出，方便以后补。

枚举来源（客户端）：品质 ``PropColor.TYPES``；联盟职位 ``LeagueJob``；宠物性别 1 雄 2 雌（``PHFacadeView``）；
宠物“capacity”= 潜力（``AHBPetView``）；``pMode`` 1 单人 2 双人（``RevivePlayerCmd``）；
``hideList`` = 对方在游戏“个人展示”里隐藏的页签序号（``PersonalShowModule`` 的页签顺序）。
本模块不联网、不落盘；查询在 tasks/uid_lookup.py，界面在 ui.py。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .. import data, servertime, state


ATTRS = {  # 属性字段 → 中文（顺序 = 显示顺序）
    "fightPower": "战力", "power": "战力", "hpMax": "生命", "mpMax": "魔法", "atk": "攻击", "phyDef": "防御",
    "hit": "命中", "dodge": "闪避", "critical": "暴击", "toughness": "韧性", "lucky": "幸运", "guardian": "守护",
    "reHP": "回血", "reMP": "回魔", "fireResist": "火抗", "waterResist": "水抗", "woodResist": "木抗",
    "soilResist": "土抗", "earthResist": "土抗", "lightResist": "光抗", "darkResist": "暗抗",
    "rayResist": "雷抗", "thunderResist": "雷抗",
}
QUALITY = ("普通", "优秀", "精良", "史诗", "传说", "神器", "上古", "圣器", "邪灵", "深渊")
QUALITY_COLOR = ("#8E8E93", "#2E9E3E", "#1E64E6", "#9B30C8", "#D49A00", "#E04040", "#F07800", "#E0399C", "#646464", "#96000C")
LEAGUE_JOBS = ("盟主", "副盟主", "护法", "精英", "成员", "见习成员")
SHOW_TABS = ("称号", "翅膀", "法宝", "幻兽", "灵宠", "器灵", "衣柜", "相册", "轮回试练", "妖王帖", "迷宫")
SLOT_NAMES = {
    "weapon": "武器", "armor": "衣服", "helmet": "头盔", "ornament": "饰品", "title": "称号", "amulet": "法宝",
    "wing": "翅膀", "fairy": "幻兽", "weaponSpirit": "器灵", "pet": "出战灵宠",
    "weapon_1": "新装备·武器", "armor_1": "新装备·衣服", "helmet_1": "新装备·头盔", "ornament_1": "新装备·饰品", "core": "灵核",
    "fashionWeapon": "时装武器", "fashionArmor": "时装衣服", "fashionHelmet": "时装头饰",
    "armet": "护盔", "armour": "护甲", "caliga": "战靴", "glove": "爪套", "petElf": "真灵",
    "wardRobeWeapon": "武器", "wardRobeArmor": "衣服", "wardRobeHelmet": "头盔", "wardRobeWing": "翅膀", "wardRobeTitle": "称号",
}
SLOT_ORDER = ("weapon", "armor", "helmet", "ornament", "weapon_1", "armor_1", "helmet_1", "ornament_1", "core",
              "fashionWeapon", "fashionArmor", "fashionHelmet",
              "title", "amulet", "wing", "fairy", "weaponSpirit", "pet")
KEYBOARD = {"skill1": "技能键 1", "skill2": "技能键 2", "skill3": "技能键 3", "skill4": "技能键 4", "skill5": "技能键 5",
            "skillXp": "无双", "SkillPassive": "被动", "Item1": "道具键 1", "Item2": "道具键 2"}
BAG_CAPS = {"itemBagMax": "道具", "equipBagMax": "装备", "consumablesBagMax": "消耗品", "fashionBagMax": "时装",
            "featherBagMax": "羽毛", "formationFlagBagMax": "阵眼", "runeBagMax": "灵符", "petElfBagMax": "真灵",
            "petMaxNum": "灵宠"}
STORE_CAPS = {"itemWarehouseMax": "道具", "consumablesWarehouseMax": "消耗品"}  # 仓库单独一页（背包下面）


# ---------------------------------------------------------------- 结构

@dataclass
class Item:
    name: str
    tag: str = ""  # 右上角短标签：×324 / Lv8 / 使用中
    lines: list[str] = field(default_factory=list)
    quality: int | None = None  # 品质序号（着色用）

    @property
    def color(self) -> str:
        q = self.quality
        return QUALITY_COLOR[q] if q is not None and 0 <= q < len(QUALITY_COLOR) else ""

    def text(self) -> str:
        head = self.name + (f"  {self.tag}" if self.tag else "")
        return "\n".join([head, *("  " + line for line in self.lines)])


@dataclass
class Group:
    title: str
    items: list[Item] = field(default_factory=list)
    note: str = ""
    compact: bool = False  # 只有名字和数量的（背包、丹药）：界面多列排


@dataclass
class Page:
    title: str
    groups: list[Group] = field(default_factory=list)

    def count(self) -> int:
        return sum(len(g.items) for g in self.groups)


@dataclass
class Sheet:
    uid: int
    name: str
    head: list[str]  # 标题下面的几行（角色、战力、联盟……）
    pages: list[Page]
    query: str = ""  # 查询说明（查的谁、服务器返回的谁、查询时间）
    raw: Mapping[str, Any] = field(default_factory=dict)

    def text(self) -> str:
        """复制用的纯文字。"""
        out = [self.name, *self.head, self.query, ""]
        for page in self.pages:
            out.append(f"════ {page.title} ════")
            for group in page.groups:
                out.append(f"【{group.title}】" + (f"（{group.note}）" if group.note else ""))
                out.extend(item.text() for item in group.items)
            out.append("")
        return "\n".join(line for line in out if line is not None).rstrip()


# ---------------------------------------------------------------- 小工具

num = state.real  # 取小数（读不到是 None）


def fmt(value: Any) -> str:
    """数字：整数加千分位，小数最多两位；不是数字原样。"""
    n = num(value)
    if n is None:
        return str(value)
    if n == int(n) or abs(n) >= 100:  # 大数的小数（面板属性 252,392.39）没意义
        return f"{round(n):,}"
    return f"{n:,.2f}".rstrip("0").rstrip(".")


def when(value: Any) -> str:
    """毫秒 / 秒时间戳 → 北京时间；-1 = 永久；0 / 空 = ""。"""
    n = num(value)
    if n is None or n == 0:
        return ""
    if n < 0:
        return "永久"
    stamp = n / 1000 if n > 1e11 else n
    try:
        return datetime.fromtimestamp(stamp, tz=servertime.CN).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return str(value)


@data.cached
def _names(table: str) -> Mapping[str, Any]:
    try:
        return data.slim(table, "name")
    except (data.DataError, OSError, ValueError):
        return {}


def row(table: str, key: Any) -> Mapping[str, Any]:
    try:
        r = data.row(table, key)
    except (data.DataError, OSError, ValueError):
        return {}
    return r if isinstance(r, Mapping) else {}


def name(key: Any, *tables: str, fallback: str = "") -> str:
    """按顺序查表取名字；都查不到 = fallback（没给就写“未知（编号）”）。"""
    raw = str(key)
    if raw.endswith(".0"):
        raw = raw[:-2]
    for table in tables:
        hit = _names(table).get(raw)
        if hit and hit.get("name"):
            return str(hit["name"])
    return fallback or f"未知（{raw}）"


def attrs(record: Mapping[str, Any], skip: tuple[str, ...] = ()) -> str:
    """记录里的属性，按 ATTRS 顺序：“生命 13,174 · 防御 239”。值为 0 的不写。"""
    seen, parts = set(), []
    for key, label in ATTRS.items():
        if key in record and key not in skip and label not in seen and num(record[key]):
            seen.add(label)
            parts.append(f"{label} {fmt(record[key])}")
    return " · ".join(parts)


def quality(value: Any) -> int | None:
    n = num(value)
    return int(n) if n is not None and 0 <= n < len(QUALITY) else None


def level_tag(record: Mapping[str, Any], key: str = "level", prefix: str = "Lv") -> str:
    n = num(record.get(key))
    return f"{prefix}{int(n)}" if n else ""


def _dict(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def with_level(text: str, level: Any) -> str:
    """名字后面加等级；名字里已经写了等级（“暴击提升Lv.8”）就不再加。"""
    return text if "Lv" in text or num(level) is None else f"{text} Lv{fmt(level)}"


def staged(rec: Mapping[str, Any], table: str, id_table: str, stage_key: str) -> str:
    """翅膀 / 幻兽：名字按阶查（Wing ``编号_阶``、Fairy ``编号_阶``），查不到用服务器给的名字，再不行查编号表（只有基础名）。"""
    rid, stage = rec.get("id"), num(rec.get(stage_key))
    if stage is not None:
        hit = _names(table).get(f"{rid}_{int(stage)}")
        if hit and hit.get("name"):
            return str(hit["name"])
    return str(rec.get("name") or "") or name(rid, id_table)


# ---------------------------------------------------------------- 各类东西

def gear(rec: Mapping[str, Any], slot: str = "") -> Item:
    """装备 / 时装 / 称号 / 法宝 / 翅膀 / 幻兽 / 器灵 / 灵宠：看 type（或装备栏位）分派。"""
    kind = str(rec.get("type") or slot or rec.get("part") or "").lower()
    if slot == "pet" or kind == "pet" or rec.get("petEXP") is not None:
        return pet(rec)
    if slot == "wing" or str(rec.get("id", "")).startswith("150") and "wingFacade" in rec:
        return wing(rec)
    if kind == "amulet":
        return amulet(rec)
    if kind == "fairy":
        return fairy(rec)
    tables = {"fashion": ("Fashion",), "title": ("Title",), "weaponspirit": ("WeaponSpirit",), "rune": ("Rune",),
              "feather": ("Feather",), "formationflag": ("FormationFlag",), "petelf": ("PetElf",)}.get(kind, ("Equipment", "Prop"))
    item = Item(name(rec.get("id"), *tables, fallback=str(rec.get("name") or "")), level_tag(rec), quality=quality(rec.get("quality")))
    lines = item.lines
    if kind == "fashion":
        if n := num(rec.get("baoZhuLv")):
            lines.append(f"宝珠 {int(n)} 级")
    if text := attrs(rec):
        lines.append(text)
    recast = [f"{ATTRS.get(k, k)} +{fmt(v.get('add'))}（{fmt(v.get('level'))} 级）" for k, v in _dict(rec.get("recast")).items() if isinstance(v, Mapping)]
    if recast:
        lines.append("洗练：" + "、".join(recast))
    skills = [with_level(name(s.get('skillId'), 'Skill'), s.get('level')) for s in _dict(rec.get("recastSkill")).values() if isinstance(s, Mapping)]
    if skills:
        lines.append("洗练技能：" + "、".join(skills))
    gems = [name(g, "Prop") for g in _dict(rec.get("inlay")).values() if not isinstance(g, Mapping) and num(g)]
    if gems:
        lines.append("镶嵌：" + "、".join(gems))
    souls = [name(g, "Prop") for g in _dict(rec.get("inlaySoul")).values() if not isinstance(g, Mapping) and num(g)]
    if souls:
        lines.append("镶魂：" + "、".join(souls))
    extra = []
    if n := num(_dict(rec.get("extract")).get("level")):
        extra.append(f"提炼 {int(n)} 级")
    if n := num(rec.get("injectLevel")):
        extra.append(f"注灵 {int(n)} 级")
    if extra:
        lines.append("、".join(extra))
    if kind == "rune" or kind == "formationflag":
        pass
    expire = when(rec.get("expiredTime"))
    if expire and expire != "永久":
        lines.append(f"到期：{expire}")
    return item


def amulet(rec: Mapping[str, Any]) -> Item:
    item = Item(name(rec.get("id"), "Magicweapon", fallback=str(rec.get("name") or "")), level_tag(rec), quality=quality(rec.get("quality")))
    if n := num(rec.get("growthRate")):
        item.lines.append(f"成长 {fmt(n)}")
    elements = rec.get("fiveElements")
    if isinstance(elements, list) and elements:
        item.lines.append("五行孔：" + "、".join(fmt(x) for x in elements))
    if text := attrs(rec):
        item.lines.append(text)
    for rune in _dict(rec.get("inlay")).values():
        if isinstance(rune, Mapping):
            item.lines.append(f"灵符：{name(rune.get('id'), 'Rune', fallback=str(rune.get('name') or ''))}（{attrs(rune)}）")
    return item


def wing(rec: Mapping[str, Any]) -> Item:
    item = Item(staged(rec, "Wing", "WingId", "level"), f"{fmt(rec.get('level'))} 阶" if num(rec.get("level")) else "")
    if num(rec.get("wingSkillId")):
        item.lines.append(f"翅膀技能：{name(rec.get('wingSkillId'), 'WingSkill', 'Skill')}")
    feathers = [f"{name(f.get('id'), 'Feather', fallback=str(f.get('name') or ''))}（战力 {fmt(f.get('power'))}）"
                for f in _dict(rec.get("inlay")).values() if isinstance(f, Mapping)]
    if feathers:
        item.lines.append(f"羽毛（{len(feathers)}/{fmt(rec.get('hole'))}）：" + "、".join(feathers))
    if num(rec.get("wingFacade")):
        item.lines.append(f"外观：{name(rec.get('wingFacade'), 'WingFacade')}")
    owned = [name(k, "WingFacade") for k in _dict(rec.get("facades"))]
    if len(owned) > 1:
        item.lines.append("已有外观：" + "、".join(owned))
    return item


def fairy(rec: Mapping[str, Any]) -> Item:
    item = Item(staged(rec, "Fairy", "FairyId", "step"), level_tag(rec), quality=quality(rec.get("quality")))
    extra = []
    if n := num(rec.get("step")):
        extra.append(f"{int(n)} 阶")
    if n := num(rec.get("haloLevel")):
        extra.append(f"光环 {int(n)} 级")
    if extra:
        item.lines.append("、".join(extra))
    if text := attrs(rec):
        item.lines.append(text)
    if train := attrs(_dict(rec.get("train"))):
        item.lines.append(f"培养：{train}")
    return item


def pet(rec: Mapping[str, Any]) -> Item:
    item = Item(name(rec.get("id"), "Pet", fallback=str(rec.get("name") or "")), level_tag(rec), quality=quality(rec.get("quality")))
    lines = item.lines
    if rec.get("nickName"):
        lines.append(f"昵称：{rec['nickName']}")
    basic = []
    if (sex := num(rec.get("sex"))) in (1, 2):
        basic.append("雄" if sex == 1 else "雌")
    if num(rec.get("character")):
        basic.append(f"性格 {name(rec.get('character'), 'PetCharacter')}")
    if num(rec.get("fightPower")):
        basic.append(f"战力 {fmt(rec.get('fightPower'))}")
    if basic:
        lines.append("、".join(basic))
    growth = []
    for key, label in (("physical", "体质"), ("bone", "根骨"), ("capacity", "潜力")):
        if num(rec.get(key)) is not None:
            stage = num(_dict(rec.get(f"{key}Progress")).get("level"))
            growth.append(f"{label} {fmt(rec.get(key))}" + (f"（培养 {int(stage)} 阶）" if stage else ""))
    if growth:
        lines.append(" · ".join(growth))
    quals = [f"{label} {fmt(rec.get(key))}" for key, label in (("hpQualification", "生命资质"), ("reHpQualification", "回血资质"),
                                                              ("atkQualification", "攻击资质"), ("defQualification", "防御资质")) if num(rec.get(key))]
    if quals:
        lines.append(" · ".join(quals))
    if text := attrs(rec, skip=("fightPower",)):
        lines.append(text)
    for group, label in (("pet", "技能"), ("passivity", "被动"), ("horse", "坐骑技能")):
        skills = _dict(_dict(rec.get("skill")).get(group))
        if skills:
            lines.append(f"{label}：" + "、".join(f"{name(k, 'PetSkill', 'Skill')} Lv{fmt(v)}" for k, v in skills.items()))
    for group, label in (("pet", "奥义"), ("horse", "坐骑奥义")):
        skills = _dict(_dict(rec.get("aoyiSkill")).get(group))
        if skills:
            lines.append(f"{label}：" + "、".join(f"{name(k, 'PetAoyiSkill', 'PetSkill', 'Skill')} Lv{fmt(v)}" for k, v in skills.items()))
    equips = [f"{SLOT_NAMES.get(k, k)} {name(e.get('id'), 'Equipment', 'PetElf', 'Prop', fallback=str(e.get('name') or ''))}"
              + (f" Lv{fmt(e.get('level'))}" if num(e.get("level")) else "")
              for k, e in _dict(rec.get("equipments")).items() if isinstance(e, Mapping)]
    if equips:
        lines.append("装备：" + "、".join(equips))
    if num(rec.get("facadeId")) and num(rec.get("facadeId")) > 0:
        lines.append(f"外观：{name(rec.get('facadeId'), 'PetFacade')}")
    return item


# ---------------------------------------------------------------- 各页

def _overview(u: Mapping[str, Any], hidden: list[str]) -> Page:
    page = Page("概览")
    info = Item("基本资料")
    league = str(u.get("leagueName") or "")
    job = num(u.get("leagueJob"))
    rows = [
        ("角色", role_name(u.get("charId"))), ("等级", fmt(u.get("level")) if num(u.get("level")) else ""),
        ("战力", fmt(u.get("fightPower")) if num(u.get("fightPower")) else ""),
        ("联盟", league + (f"（{LEAGUE_JOBS[int(job)]}）" if league and job is not None and 0 <= job < len(LEAGUE_JOBS) else "")),
        ("VIP", fmt(u.get("vipLevel")) if num(u.get("vipLevel")) else ""),
        ("游戏模式", {1: "单人", 2: "双人"}.get(int(num(u.get("pMode")) or 0), "")),
        ("被点赞", fmt(_dict(u.get("criticism")).get("like")) if _dict(u.get("criticism")) else ""),
        ("最近登录", when(u.get("loginTime"))), ("登录地点", str(u.get("loginIp") or "")),
    ]
    info.lines = [f"{k}：{v}" for k, v in rows if v]
    if hidden:
        info.lines.append("个人展示里隐藏了：" + "、".join(hidden))
    page.groups.append(Group("基本资料", [info]))
    stats = []
    if text := attrs(u, skip=("fightPower",)):
        stats.append(Item("角色自身属性", lines=[text]))
    if text := attrs(_dict(u.get("powerAttr"))):
        stats.append(Item("面板属性（含装备、养成等全部加成）", lines=[text]))
    if stats:
        page.groups.append(Group("属性", stats))
    return page


def role_name(char_id: Any) -> str:
    """charId → “小白龙（神·雷霆）”：基础角色名 + 形态名。"""
    r = row("Role", char_id)
    if not r:
        return "" if char_id in (None, "") else f"未知角色（{char_id}）"
    form = str(r.get("name") or "")
    base = ""
    try:
        base = next((str(x.get("name")) for x in data.table("Role").values()
                     if isinstance(x, Mapping) and x.get("roleType") == r.get("roleType") and x.get("roleGrade") == 0), "")
    except (data.DataError, OSError, ValueError):
        pass
    return form if not base or base == form else f"{base}（{form}）"


def _wear(u: Mapping[str, Any]) -> Page:
    page = Page("穿戴")
    slots = _dict(u.get("equipments"))
    worn = Group("身上")
    for slot in sorted((s for s in slots if isinstance(slots[s], Mapping)),
                       key=lambda s: SLOT_ORDER.index(s) if s in SLOT_ORDER else len(SLOT_ORDER)):
        item = gear(slots[slot], slot)
        item.tag = f"{SLOT_NAMES.get(slot, slot)}" + (f" · {item.tag}" if item.tag else "")
        worn.items.append(item)
    page.groups.append(worn)
    looks = Group("衣柜外观（正在用的）")
    for slot, value in slots.items():
        if not isinstance(value, Mapping) and num(value):
            looks.items.append(Item(name(value, "WardRobe", "Fashion", "Equipment", "WingFacade", "Title"), SLOT_NAMES.get(slot, slot)))
    if looks.items:
        page.groups.append(looks)
    return page


def _skills(u: Mapping[str, Any]) -> Page:
    page = Page("技能")
    secrets = _dict(u.get("secretSkill"))
    skills = Group("技能")
    for sid, lv in _dict(u.get("skill")).items():
        item = Item(name(sid, "Skill"), f"Lv{fmt(lv)}")
        for secret_id, rec in _dict(secrets.get(sid)).items():
            if isinstance(rec, Mapping):
                on = "（装备中）" if num(rec.get("equip")) == 1 else ""
                item.lines.append(f"秘技 {name(secret_id, 'SecretSkill')} Lv{fmt(rec.get('level'))}{on}")
        skills.items.append(item)
    for sid in secrets:  # 有秘技但技能列表里没有的
        if sid not in _dict(u.get("skill")):
            skills.items.append(Item(name(sid, "Skill"), "", [f"秘技 {name(k, 'SecretSkill')} Lv{fmt(_dict(v).get('level'))}"
                                                                for k, v in _dict(secrets[sid]).items()]))
    page.groups.append(skills)
    keys = Group("键位", compact=True)
    for key, value in _dict(u.get("keyboard")).items():
        if num(value):
            keys.items.append(Item(name(value, "Skill", "Prop", "MonsterCard"), KEYBOARD.get(key, key)))
    if keys.items:
        page.groups.append(keys)
    hearts = Group("心法")
    for hid, lv in _dict(u.get("heart")).items():
        r = row("Heart", hid)
        top = num(r.get("maxLevel"))
        hearts.items.append(Item(name(hid, "Heart"), f"Lv{fmt(lv)}" + (f"/{int(top)}" if top else ""),
                                 [str(r["describe"])] if r.get("describe") else []))
    if hearts.items:
        page.groups.append(hearts)
    other = []
    if num(u.get("wingSkill")):
        other.append(Item(name(u.get("wingSkill"), "WingSkill", "Skill"), "翅膀技能（当前）"))
    bz = _dict(u.get("baoZhu"))
    if bz:
        other.append(Item("宝珠", f"Lv{fmt(bz.get('lv'))}" if num(bz.get("lv")) else ""))
    if other:
        page.groups.append(Group("其他", other))
    return page


def _growth(u: Mapping[str, Any]) -> Page:
    page = Page("养成")
    med = Group("丹药", note="已服用的数量", compact=True)
    med.items = [Item(name(k, "Medical", "Prop"), f"×{fmt(v)}") for k, v in _dict(u.get("medical")).items()]
    if med.items:
        page.groups.append(med)
    halo = _dict(u.get("halo"))
    if halo:
        group = Group("光环", note="  ".join(x for x in (
            f"光环币 {fmt(halo.get('haloMoney'))}" if num(halo.get("haloMoney")) else "",
            f"奖励次数 {fmt(halo.get('haloRewardCnt'))}" if num(halo.get("haloRewardCnt")) else "") if x))
        for hid, rec in _dict(halo.get("bag")).items():
            rec = _dict(rec)
            item = Item(name(hid, "Halo"), "使用中" if str(halo.get("body")) == str(hid) else "")
            if text := attrs(rec):
                item.lines.append(text)
            lit = sum(1 for v in _dict(rec.get("train")).values() if num(v))
            if lit:
                item.lines.append(f"培养：已点亮 {lit} 个（{'、'.join(name(k, 'HaloTrain') for k in list(_dict(rec.get('train')))[:6])}"
                                  + (" 等" if lit > 6 else "") + "）")
            if num(rec.get("haloFacade")):
                item.lines.append(f"外观：{name(rec.get('haloFacade'), 'HaloFacade')}")
            owned = [name(k, "HaloFacade") for k in _dict(rec.get("facades"))]
            if len(owned) > 1:
                item.lines.append("已有外观：" + "、".join(owned))
            group.items.append(item)
        page.groups.append(group)
    flags = Group("阵法", note="按阵位排")
    for pos, rec in sorted(_dict(u.get("formation")).items(), key=lambda kv: (len(str(kv[0])), str(kv[0]))):
        if isinstance(rec, Mapping):
            flags.items.append(Item(name(rec.get("id"), "FormationFlag", fallback=str(rec.get("name") or "")), f"阵位 {pos}", [attrs(rec)] if attrs(rec) else []))
    if flags.items:
        page.groups.append(flags)
    badge = _dict(u.get("petBadge"))
    if badge:
        group = Group("灵宠徽章")
        for bid, rec in _dict(badge.get("badges")).items():
            expire = when(_dict(rec).get("expiredTime"))
            group.items.append(Item(name(bid, "PetBadge"), "使用中" if str(badge.get("curBadge")) == str(bid) else "",
                                    [f"到期：{expire}"] if expire else []))
        if group.items:
            page.groups.append(group)
    return page


def _album(u: Mapping[str, Any]) -> Page:
    page = Page("相册")
    album = _dict(u.get("petAlbum"))
    by_pet: dict[str, Item] = {}
    for photo, rec in album.items():
        if photo == "reward" or not isinstance(rec, Mapping):
            continue
        pet_name = name(rec.get("id"), "Pet", fallback=str(rec.get("name") or ""))
        item = by_pet.setdefault(pet_name, Item(pet_name))
        item.lines.append(f"{name(photo, 'CollectPhoto')} · Lv{fmt(rec.get('level'))} · {when(rec.get('time'))}")
    for item in by_pet.values():
        item.tag = f"{len(item.lines)} 张"
    if by_pet:
        page.groups.append(Group("灵宠相片", list(by_pet.values()), note=f"共 {sum(len(i.lines) for i in by_pet.values())} 张"))
    rewards = Group("集齐奖励（已领）", compact=True)
    for rid, stamp in _dict(album.get("reward")).items():
        r = row("CollectPhotoReward", rid)  # subType / count 可能是逗号分隔的几样
        ids, counts = str(r.get("subType") or "").split(","), str(r.get("count") or "").split(",")
        got = "、".join(name(i, "Prop") + (f"×{c}" if c else "") for i, c in zip(ids, counts + [""] * len(ids)) if i)
        rewards.items.append(Item(got or f"奖励 {rid}", when(stamp)))
    if rewards.items:
        page.groups.append(rewards)
    return page


def _wardrobe(u: Mapping[str, Any]) -> Page:
    page = Page("衣柜")
    groups: dict[str, Group] = {}
    for wid, rec in _dict(u.get("wardRobe")).items():
        rec = _dict(rec)
        part = SLOT_NAMES.get(str(rec.get("part")), str(rec.get("part") or "其他"))
        groups.setdefault(part, Group(part, compact=True)).items.append(
            Item(name(wid, "WardRobe", "Fashion", "Equipment", "WingFacade", "Title"), when(rec.get("time"))))
    page.groups = list(groups.values())
    return page


BAG_KINDS = (  # 背包里的分类：(字段, 标题, 怎么显示)
    ("item", "道具", "prop"), ("cardItem", "卡片道具", "prop"),
    ("equip", "装备", "gear"), ("fashion", "时装", "gear"), ("magicWeapon", "法宝", "gear"), ("title", "称号", "gear"),
    ("wing", "翅膀", "gear"), ("fairy", "幻兽", "gear"), ("weaponSpirit", "器灵", "gear"), ("pet", "灵宠", "gear"),
    ("feather", "羽毛", "gear"), ("rune", "灵符", "gear"), ("formationFlag", "阵眼", "gear"), ("petElf", "真灵", "gear"),
    ("card", "图鉴卡片", "card"), ("bossCard", "妖王帖", "boss"), ("petBtlFuLu", "乱斗符箓", "count"),
    ("petBtlTianFu", "乱斗天赋", "count"), ("emoji", "表情", "count"),
)
COUNT_TABLES = {"petBtlFuLu": ("PetBattleFuLu",), "petBtlTianFu": ("PetBattleFuLu",), "emoji": ("Emoji",)}


BAG_SPLIT = {0: "道具", 1: "消耗品", 2: "卡片"}  # 背包 item 按 Prop.isConsume 分（客户端 BagModelManager.addItemByObj）
STORE_SPLIT = {1: "消耗品"}  # 仓库只分两格：isConsume == 1 是消耗品，其余都是道具（WarehouseProxy）


def prop_items(rows: list[Mapping[str, Any]]) -> list[Item]:
    """道具：名字按品质着色；排序同游戏（BagVO.startSort）：品质高 → 低，同品质按编号小 → 大。查不到的放最后。"""
    out = []
    for r in rows:
        q = quality(row("Prop", r.get("id")).get("quality"))
        item = Item(name(r.get("id"), "Prop"), f"×{fmt(r.get('count'))}" if num(r.get("count")) else "", quality=q)
        out.append((q is None, -(q or 0), num(r.get("id")) or 0, item))
    return [x[-1] for x in sorted(out, key=lambda x: x[:3])]


def prop_groups(rows: list[Mapping[str, Any]], split: Mapping[int, str], default: str = "道具") -> list[Group]:
    """按 isConsume 分组（顺序：道具、消耗品、卡片），每组排好序。"""
    parts: dict[str, list] = {t: [] for t in (default, *split.values())}
    for r in rows:
        kind = num(row("Prop", r.get("id")).get("isConsume"))
        parts[split.get(int(kind), default) if kind is not None else default].append(r)
    return [Group(title, prop_items(part), note=f"{len(part)} 种", compact=True) for title, part in parts.items() if part]


def _store(u: Mapping[str, Any]) -> Page:
    page = Page("仓库")
    bag = _dict(u.get("bag"))
    caps = [f"{label} {fmt(bag[k])}" for k, label in STORE_CAPS.items() if num(bag.get(k))]
    if caps:
        page.groups.append(Group("容量", [Item("格子上限", lines=[" · ".join(caps)])]))
    rows = [r for r in _dict(bag.get("warehouseItem")).values() if isinstance(r, Mapping)]
    page.groups += prop_groups(rows, STORE_SPLIT)
    return page if rows else Page("仓库")  # 只有容量没有东西：不单独占一页


def _bag(u: Mapping[str, Any], leftovers: list[tuple[str, Any]]) -> Page:
    page = Page("背包")
    bag = _dict(u.get("bag"))
    caps = [f"{label} {fmt(bag[k])}" for k, label in BAG_CAPS.items() if num(bag.get(k))]
    if caps:
        page.groups.append(Group("容量", [Item("格子上限", lines=[" · ".join(caps)])]))
    known = set(BAG_CAPS) | set(STORE_CAPS) | {"warehouseItem"}
    for key, title, how in BAG_KINDS:
        known.add(key)
        rows = [r for r in _dict(bag.get(key)).values() if isinstance(r, Mapping)]
        if not rows:
            continue
        if how == "prop":
            page.groups += prop_groups(rows, BAG_SPLIT) if key == "item" else [Group(title, prop_items(rows), note=f"{len(rows)} 种", compact=True)]
            continue
        if how == "count":
            group = Group(title, compact=True)
            group.items = [Item(name(r.get("id"), *COUNT_TABLES.get(key, ("Prop",))), f"×{fmt(r.get('count'))}" if num(r.get("count")) else "") for r in rows]
        elif how == "card":
            group = Group(title, compact=True)
            group.items = [Item(name(r.get("id"), "Card"), level_tag(r)) for r in rows]
        elif how == "boss":
            group = Group(title, compact=True)
            group.items = [Item(name(r.get("monsterCardId"), "MonsterCard"), level_tag(r)) for r in rows]
        else:
            group = Group(title, compact=key in ("rune", "formationFlag", "feather", "petElf"))
            group.items = [gear(r) for r in rows]
            if group.compact:  # 紧凑排：属性收进一行
                for item in group.items:
                    item.lines = item.lines[:1]
        group.note = f"{len(group.items)} 种" if how == "count" else f"{len(group.items)} 个"
        page.groups.append(group)
    leftovers.extend((f"bag.{k}", v) for k, v in bag.items() if k not in known and v not in ({}, [], None))
    return page


HANDLED = {"uid", "entityId", "charId", "level", "name", "exp", "fightPower", "playerId", "rid", "leagueId", "leagueName",
           "leagueJob", "vipLevel", "pMode", "criticism", "loginTime", "loginIp", "hideList", "powerAttr",
           "showFashion", "showWing", "showHalo", "showTitle", "showWeaponSpirit",  # 外观显示开关：不显示
           "showNewEquip",  # 角色外观用新装备那一套（1）还是原来的（0），也是显示开关（UserVO.equipments_armor）
           "equipments", "skill", "secretSkill", "keyboard", "heart", "wingSkill", "baoZhu", "medical", "halo",
           "formation", "petBadge", "petAlbum", "wardRobe", "bag", *ATTRS}


def _other(leftovers: list[tuple[str, Any]]) -> Page | None:
    """没认出来的字段原样列出（不丢）。"""
    if not leftovers:
        return None
    group = Group("没认出来的字段", note="原样列出，方便以后补翻译")
    for key, value in leftovers:
        text = repr(value) if not isinstance(value, (Mapping, list)) else f"{type(value).__name__}，{len(value)} 项"
        group.items.append(Item(key, lines=[text[:300]]))
    return Page("其他", [group])


# ---------------------------------------------------------------- 入口

def resolve_returned_target(response: Mapping[str, Any]) -> dict[str, Any] | None:
    """服务器实际返回的是谁：``user.entityId`` = ``rid_c序号``。"""
    user = response.get("user")
    entity = user.get("entityId") if isinstance(user, Mapping) else None
    if not isinstance(entity, str):
        return None
    rid, marker, index = entity.partition("_c")
    if not marker or not rid or not index.isdigit():
        return None
    return {"rid": rid, "index": int(index), "entityId": entity}


def build(uid: int, response: Mapping[str, Any], queried_at: str = "", query: str = "") -> Sheet:
    u = _dict(response.get("user"))
    hidden = [SHOW_TABS[int(i)] for i in u.get("hideList") or () if num(i) is not None and 0 <= int(num(i)) < len(SHOW_TABS)]
    leftovers: list[tuple[str, Any]] = [(k, v) for k, v in u.items() if k not in HANDLED and v not in ({}, [], None, "")]
    leftovers += [(k, v) for k, v in response.items() if k not in ("user", "code")]
    pages = [_overview(u, hidden), _wear(u), _skills(u), _growth(u), _album(u), _wardrobe(u), _bag(u, leftovers), _store(u)]
    if other := _other(leftovers):
        pages.append(other)
    pages = [p for p in pages if p.count()]
    head = [x for x in (role_name(u.get("charId")), f"{fmt(u.get('level'))} 级" if num(u.get("level")) else "",
                        f"战力 {fmt(u.get('fightPower'))}" if num(u.get("fightPower")) else "",
                        f"联盟 {u.get('leagueName')}" if u.get("leagueName") else "") if x]
    when_text = ""
    if queried_at:
        try:
            when_text = datetime.fromisoformat(queried_at).astimezone(servertime.CN).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            when_text = queried_at
    q = "　".join(x for x in (f"UID {uid}", query, f"查询时间 {when_text}" if when_text else "") if x)
    return Sheet(uid, str(u.get("name") or f"UID {uid}"), [" · ".join(head)] if head else [], pages, q, response)
