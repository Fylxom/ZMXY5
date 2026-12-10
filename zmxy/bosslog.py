"""世界 Boss 同场玩家记录：每进一个房间存一个 JSON 文件（设置目录下的 ``world_boss_log/``），攒数据用来调伤害算法。记不上不影响执行。

文件名 = 时间_祖巫_房间_结果.json；排版成多行（短的对象 / 列表留在一行，``track`` 这类一串小列表一行放 8 个）。
一个文件 = 一个房间里的一场::

    {"time", "boss", "bossName", "room", "hpMax", "seconds", "outcome", "note",
     "listed": 房间列表里这个房间那一行原样, "rooms": 当时的整张房间列表原样, "joined": 进房应答原样（不含成员）,
     "me": {"uid", "power", "level", "highPower", "floor": 目标占比, "edge": 可超过战力高出},
     "bossHp": [[秒, 血量]…],                 # 血量推送，变了才记
     "finish": 结算推送原样,
     "sent": [[秒, 我这次报的伤害, 应答里 code 以外的字段（没有就不写）]…],   # 我每次上报
     "selfHit": [[秒, onWorldBossSelfHit 推送原样]…],                      # 服务器回给我自己的累计伤害，变了才记；和 sent 的累加对一对就知道有没有少记
     "plan": [[秒, 目标占比, 当时的打法说明]…],                             # 目标 / 打法每变一次记一笔
     "players": [{"uid", "me", "name", "power", "board": "high" / "low", "rank", "percent", "hit",
                  "joined": 第一次进房的秒, "left": 最后一次退房的秒 / null, "stays": [[进, 退 / null]…],   # 进了又退又进的人合成一份
                  "title": 称号, "spirit": 器灵, "ornament": 饰品,   # 从 info.userdata.equipments 里单拎出来的（title / weaponSpirit / ornament 原样），没戴 = null
                  "track": [[秒, 占比]…],      # 榜单推送里这个人的占比，变了才记
                  "every": [[秒, 累计占比, 这一段涨了多少]…],  # 每 EVERY 秒一笔（第 10、20、30…秒），最后不满一段的也补一笔
                  "info": 服务器给的角色资料原样（等级、属性都在里面，字段名没有真机核对过，所以不挑字段）,
                  "panel": {"t": 秒, "power": 战力, "attr": 最终面板 12 项},      # 对局中按 uid 查的（点开别人看到的那份）；没查到 = {}，没来得及查 = 没有这一项
                  "stock": {"战力", 萝卜、蓝瓶…各一个数}}…]}                      # 同一次查询里数的囤货（见 STOCK）；查不到背包就没有这一项

房间里推的资料（info）没有最终面板，只有每件东西各加多少；面板要另外查，而且要当场查——隔几个小时就有一成的人换了装备。
囤货（认辅助玩家用，规则在 ``tools/boss_table.judge``）也在这一次查询里当场数（用户 2026-10-10 定）：只从背包、仓库里数 ``STOCK`` 那几样，
登录地点、登录时间、背包里别的东西都不读不存。

只存伤害占比到 ``KEEP``（3%）的人和自己：打得少的人数据不准，也用不上。
“秒”都是进房后第几秒。uid 统一成整数（进房资料里是数字串，榜单里也是数字串），占比统一成小数（榜单里是 "34.75" 这样的字符串）。榜单只推每个榜的前 20 名，没上榜的人只有资料、没有占比。
“每 10 秒一笔”是在收到推送时补记的：推送隔几秒才来一次，所以记的是“到第 N 秒为止最后一次看到的占比”。
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from .store import settings_path
from . import run_records

EVERY = 10  # 每隔几秒给每个人记一笔累计占比
# 背包 + 仓库里只数这几样，一类记一个合计数；别的不看不存
STOCK = {"萝卜": (101014001,), "蟠桃": (101014002, 101014005, 101014006, 101014007, 101014008), "蓝瓶": (101014003,), "蓝壶": (101014004,),
         "七品回元露": (101009009,), "八品回元露": (101009010,),
         "还魂丹": (101001001,),   # 复活道具：开打时数一次、打完再数一次（Journal.recount），少了就是用了（用户 2026-10-10 的主意）
         "律令小怪材料": (101004026, 101002026, 101003026),   # 律令走廊、议秤塔、辞衡堂：流明布、星玉枝、天宿晶
         "七星小怪材料": (101004027, 101002027, 101003027),   # 七星殿：噬月纱、狼宿藤、贪曜晶
         "律令Boss材料": (101006076, 101006077, 101006078),   # 天柱帛、三公冠、巨门仪
         "七星殿材料礼包": (101098165,),
         "礼包开出材料": (101006079, 101006080, 101006081)}   # 天狼纱、吞天灵枢、狼徽
KEEP = 3.0  # 伤害占比到这么多（%）的人才查面板、才存进记录（用户 2026-10-10 定；和“同榜对手到 3% 才算”是同一条线）；自己总是存
SAVE_ENABLED = True  # 世界 Boss 房间明细默认落盘；写不进去不影响执行


def folder() -> Path:
    return settings_path().with_name("world_boss_log")


def gold(uid: Any, boss: int) -> None:
    """记下这个存档在这个祖巫身上出过传说阵眼。写不进去不影响打。"""
    path = folder().with_name("world_boss_gold.json")
    try:
        book = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        book[str(uid)] = sorted({int(v) for v in book.get(str(uid), [])} | {int(boss)})
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(book, ensure_ascii=False, indent=1), encoding="utf-8")
    except (OSError, ValueError, AttributeError, TypeError):
        pass


def stock(user: dict) -> dict[str, int]:
    """查的时候的战力（划战力段用）+ ``STOCK`` 每一类在背包和仓库里的合计。只碰 ``fightPower`` 和背包、仓库这两格。"""
    bag = user.get("bag") or {}
    count = lambda key: sum(int(((bag.get(part) or {}).get(str(key)) or {}).get("count") or 0) for part in ("item", "warehouseItem"))
    return {"战力": int(float(user.get("fightPower") or 0)), **{name: sum(count(k) for k in keys) for name, keys in STOCK.items()}}


def _num(value: Any) -> Any:
    """数字串 → 数（"1234567890" → 整数，"34.75" → 小数）；别的原样。"""
    if isinstance(value, str):
        for kind in (int, float):
            try:
                return kind(value)
            except ValueError:
                pass
    return value


def pretty(value: Any, pad: str = "") -> str:
    """排版成多行的 JSON：写成一行不超过 110 个字符的对象 / 列表留在一行；一串小列表（[秒, 占比] 这类）一行放 8 个。"""
    flat = json.dumps(value, ensure_ascii=False, default=str)
    if not isinstance(value, (dict, list)) or len(flat) <= 110:
        return flat
    inner = pad + "  "
    if isinstance(value, dict):
        rows = [f"{json.dumps(str(k), ensure_ascii=False)}: {pretty(v, inner)}" for k, v in value.items()]
    elif all(not isinstance(v, (dict, list)) for v in value):
        return flat
    elif all(isinstance(v, list) and all(not isinstance(x, (dict, list)) for x in v) for v in value):
        cells = [json.dumps(v, ensure_ascii=False, default=str) for v in value]
        rows = [", ".join(cells[i:i + 8]) for i in range(0, len(cells), 8)]
    else:
        rows = [pretty(v, inner) for v in value]
    return ("{" if isinstance(value, dict) else "[") + "\n" + ",\n".join(inner + r for r in rows) + "\n" + pad + ("}" if isinstance(value, dict) else "]")


class Journal:
    def __init__(self, start: float, **head: Any) -> None:
        self.start, self.head = start, head
        self.players: dict[Any, dict[str, Any]] = {}
        self.boss_hp: list[list[float]] = []
        self.finish: Any = None
        self.reports: list[list[Any]] = []
        self.mine: list[list[Any]] = []
        self.plans: list[list[Any]] = []
        self.last = start
        self.mark = float(EVERY)  # 下一笔“每 10 秒”记在进房后第几秒
        self.look_at = start      # 什么时候可以查下一个人的面板

    def _t(self, now: float) -> float:
        self.last = max(self.last, now)
        return round(now - self.start, 1)

    def _player(self, uid: Any) -> dict[str, Any]:
        uid = _num(uid)
        return self.players.setdefault(uid, {"uid": uid, "joined": None, "left": None, "track": []})

    def _share(self, who: Mapping[str, Any]) -> float | None:
        """这个人现在的累计占比（%）：有伤害数值就自己除（榜单上的占比只有两位小数），没有用榜单上的。"""
        try:
            if who.get("hit") and self.head.get("hpMax"):
                return round(float(who["hit"]) / float(self.head["hpMax"]) * 100, 4)
            return None if who.get("percent") is None else float(who["percent"])
        except (TypeError, ValueError):
            return None

    def _stamp(self, t: float) -> None:
        for who in self.players.values():
            share = self._share(who)
            if share is not None and who["left"] is None:
                rows = who.setdefault("every", [])
                rows.append([t, share, round(share - (rows[-1][1] if rows else 0.0), 4)])

    def _sample(self, t: float) -> None:
        """过了第 10、20、30…秒就给每个上榜的人记一笔。"""
        while t >= self.mark:
            self._stamp(self.mark)
            self.mark += EVERY

    def join(self, uid: Any, info: Mapping[str, Any], power: float | None, now: float) -> None:
        role = info.get("userdata") if isinstance(info, Mapping) else None
        worn = role.get("equipments") if isinstance(role, Mapping) else None
        worn = worn if isinstance(worn, Mapping) else {}
        self._player(uid).update(title=worn.get("title"), spirit=worn.get("weaponSpirit"), ornament=worn.get("ornament"))
        who, t = self._player(uid), self._t(now)
        stays = who.setdefault("stays", [])  # 进了又退又进的人合成一份：joined 是第一次进的，left 是最后一次退的（还在 = None），每一段进出都在 stays 里
        if not stays or stays[-1][1] is not None:
            stays.append([t, None])
        who.update(info=info, power=power, joined=stays[0][0], left=None)

    def unseen(self) -> Any:
        """下一个该查面板的人：有进房资料、占比到了 KEEP、还没查过的（自己不查）。没有 → None。"""
        me = _num((self.head.get("me") or {}).get("uid"))
        return next((uid for uid, who in self.players.items()
                     if uid != me and who.get("info") and "panel" not in who and (self._share(who) or 0.0) >= KEEP), None)

    def panel(self, uid: Any, user: Any, now: float) -> None:
        user = user if isinstance(user, Mapping) else {}
        self._player(uid)["panel"] = {"t": self._t(now), "power": _num(user.get("fightPower")), "attr": user["powerAttr"]} if user.get("powerAttr") else {}
        if isinstance(user.get("bag"), Mapping):
            self._player(uid)["stock"] = stock(user)

    def again(self) -> list:
        """打完要再数一次还魂丹的人：当场数过囤货、还没再数的。"""
        return [uid for uid, who in self.players.items() if "还魂丹" in (who.get("stock") or {}) and "after" not in who]

    def recount(self, uid: Any, user: Any, now: float) -> None:
        """打完再数的还魂丹：只存这一个数和是第几秒数的。不动 ``last``：这是打完以后的事，不能把这一场算长。"""
        if isinstance(user, Mapping) and isinstance(user.get("bag"), Mapping):
            self._player(uid)["after"] = {"t": round(now - self.start, 1), "还魂丹": stock(user)["还魂丹"]}

    def leave(self, uid: Any, now: float) -> None:
        who, t = self._player(uid), self._t(now)
        who["left"] = t
        if who.get("stays") and who["stays"][-1][1] is None:
            who["stays"][-1][1] = t

    def hp(self, hp: float, now: float) -> None:
        t = self._t(now)
        if not self.boss_hp or self.boss_hp[-1][1] != hp:
            self.boss_hp.append([t, hp])
        self._sample(t)

    def sent(self, hurt: float, reply: Any, now: float) -> None:
        extra = {k: v for k, v in reply.items() if k != "code"} if isinstance(reply, Mapping) else {}
        self.reports.append([self._t(now), hurt] + ([extra] if extra else []))

    def own(self, body: Mapping[str, Any], now: float) -> None:
        if not self.mine or self.mine[-1][1] != body:
            self.mine.append([self._t(now), dict(body)])

    def plan(self, target: float, why: str, now: float) -> None:
        self.plans.append([self._t(now), round(target, 2), why])

    def rank(self, body: Mapping[str, Any], now: float) -> None:
        """榜单推送 ``{type, high: [...], low: [...]}``：两个榜都记。"""
        t = self._t(now)
        for board in ("high", "low"):
            rows = body.get(board)
            for row in rows if isinstance(rows, list) else ():
                if not isinstance(row, Mapping) or row.get("uid") is None:
                    continue
                who = self._player(row["uid"])
                who.update(board=board, rank=row.get("rank"), percent=_num(row.get("percent")), hit=_num(row.get("hit")))
                if row.get("username") is not None:
                    who["name"] = str(row["username"])
                share = who["percent"]
                if share is not None and (not who["track"] or who["track"][-1][1] != share):
                    who["track"].append([t, share])
        self._sample(t)

    def save(self, outcome: str | None, note: str, me: Any = None, when: datetime | None = None) -> None:
        if not SAVE_ENABLED:
            return
        when = when or datetime.now()
        end = round(self.last - self.start, 1)
        self._sample(end)
        if end > self.mark - EVERY:  # 最后不满 10 秒的一段
            self._stamp(end)
        for uid, who in self.players.items():
            who["me"] = uid == _num(me)
        line = {"time": f"{when:%Y-%m-%d %H:%M:%S}", **self.head, "seconds": end,
                "outcome": outcome, "note": note, "bossHp": self.boss_hp, "finish": self.finish,
                "sent": self.reports, "selfHit": self.mine, "plan": self.plans,
                "players": [who for who in self.players.values() if who["me"] or (self._share(who) or 0.0) >= KEEP]}
        name = re.sub(r'[\\/:*?"<>|\s]+', "_", f"{when:%Y-%m-%d_%H%M%S}_{self.head.get('bossName', '')}_{self.head.get('room', '')}_{outcome or 'none'}")
        try:
            where = folder()
            where.mkdir(parents=True, exist_ok=True)
            file, n = where / f"{name}.json", 1
            while file.exists():  # 同一秒里同一个房间的第二场
                file, n = where / f"{name}_{n + 1}.json", n + 1
            file.write_text(pretty(line) + "\n", encoding="utf-8")
            if run_records.canonical('boss', where):
                run_records.maintain('boss', where)
        except (OSError, ValueError):
            pass
