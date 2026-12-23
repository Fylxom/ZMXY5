"""一个参加的号：读状态、抽卡、激活、赠送、兑换。每一步写完都重读核对，对不上就停。"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Mapping

from .... import state
from ....core import UncertainOutcome
from .records import Bad, key_of

R_ACTIVE = "scene.activityHandler.activeDouble11Dog"
R_TO_CODE = "scene.activityHandler.double11Dog2Code"
R_TO_DOG = "scene.activityHandler.double11Code2Dog"


class Stopped(Exception):
    """用户停止、跨过零点或活动阶段变了：在交易边界停下（已发出的请求核对记账后才停）。"""


def each(items: list[Any], fn: Callable[[Any], Any]) -> list[Any]:
    """对每一项各开一个线程同时做 fn（各号的会话互不相干），等全部做完；返回各项的结果，出错的那项是异常对象。
    2026-11-21 用户要求狗卡轮转像联盟贡献一样并行：登录、读卡、抽卡各号同时做；送卡牵涉两个号和同一本账本，仍一张一张来。"""
    if len(items) <= 1:
        out: list[Any] = []
        for x in items:
            try:
                out.append(fn(x))
            except Exception as exc:
                out.append(exc)
        return out
    with ThreadPoolExecutor(max_workers=len(items), thread_name_prefix="dog") as pool:
        futures = [pool.submit(fn, x) for x in items]
        results = []
        for f in futures:
            try:
                results.append(f.result())
            except Exception as exc:
                results.append(exc)
        return results


def raise_first(results: list[Any]) -> None:
    """each 的结果里有出错的就抛出来：先抛对不上 / 结果不明的，最后才是“停下了”。"""
    errors = [r for r in results if isinstance(r, Exception)]
    if errors:
        raise next((e for e in errors if not isinstance(e, Stopped)), errors[0])


class Member:
    """一个参加的号（已登录的会话）。cards：各种卡的张数；act：已激活的种类；drawn / gave / got：这一轮的抽、送、收。"""

    def __init__(self, session: Any, user: str, slot: int, label: str, collect: bool, kinds: list[Mapping[str, Any]], present: int, base: int,
                 hub: bool = False) -> None:
        self.session, self.user, self.slot, self.label, self.collect, self.hub = session, user, slot, label, collect, hub
        self.ids = {r["consume_subType"]: r["id"] for r in kinds}
        self.names = {r["consume_subType"]: str(r.get("name") or r["consume_subType"]) for r in kinds}
        self.present, self.base = present, base
        self.cards: dict[str, int] = {}
        self.act: set[str] = set()
        self.reward_time = 0
        self.own_codes: list[tuple[str, str]] = []
        self.used = self.extra = 0
        self.drawn = self.gave = self.got = self.activated = 0
        self.halt: Callable[[], None] = lambda: None  # 每个新的写操作前调用（run_round 装上停止 / 跨日 / 阶段检查）

    @property
    def key(self) -> str:
        return key_of(self.user, self.slot)

    @property
    def gifted(self) -> bool:
        """今天送过卡了：每日首次赠送的那次抽卡已经加上，或者这一轮送过（服务器没加抽卡次数也不再当成“没送过”一直送）。"""
        return self.extra >= self.present or self.gave > 0

    def spare(self, kind: str) -> bool:
        return kind in self.act and self.cards.get(kind, 0) > 0

    def spares(self) -> list[str]:
        return [k for k in self.ids if self.spare(k)]

    def missing(self) -> list[str]:
        return [k for k in self.ids if k not in self.act]

    # 读
    def read(self) -> None:
        from ..double11_dog import R_DATA  # 读数据和抽卡的路由归 double11_dog
        reply = self.session.request(R_DATA, {})
        box = reply.get("data") if isinstance(reply, Mapping) else None
        if not isinstance(box, Mapping):
            raise Bad(f"{self.label}：服务器没有返回狗卡数据")
        cards = {k: state.num(box.get(k, 0)) for k in self.ids}
        if any(n is None or n < 0 for n in cards.values()):
            raise Bad(f"{self.label}：狗卡数量异常")
        pos = box.get("dogPos") or {}
        if not isinstance(pos, Mapping):
            raise Bad(f"{self.label}：激活记录格式变化")
        by_id = {str(i): k for k, i in self.ids.items()}
        self.cards = cards
        self.act = {by_id[str(i)] for i, on in pos.items() if on and str(i) in by_id}
        self.reward_time = state.num(box.get("getPoolRewardTime")) or 0
        self.own_codes = []  # 游戏里“我的兑换码”：这个号生成了、还没人兑换的码（兑换掉的服务器会拿掉）
        for row in box.get("codeLog") or []:  # 每条 [?, Double11Dog.id, 兑换码]
            if isinstance(row, (list, tuple)) and len(row) > 2 and str(row[1]) in by_id and isinstance(row[2], str) and row[2]:
                self.own_codes.append((by_id[str(row[1])], row[2]))

    def read_counts(self) -> None:
        info = self.session.refresh()
        used, extra = state.used(info, "double11LotteryCnt"), state.used(info, "addDouble11LotteryCnt")
        if used is None or extra is None or used > self.base + extra:
            raise Bad(f"{self.label}：每日抽卡次数缺失或异常")
        self.used, self.extra = used, extra

    @property
    def left(self) -> int:
        return max(0, self.base + self.extra - self.used)

    # 写：先 halt、重读，写完核对全部卡数和激活记录
    def _check(self, want: dict[str, int], act: set[str], what: str) -> None:
        self.read()
        if self.cards != want or self.act != act:
            raise Bad(f"{self.label}：{what}后狗卡数量或激活记录对不上")

    def draw(self) -> str:
        from ..double11_dog import R_DRAW, drawn_card
        self.halt()
        self.read()
        self.read_counts()
        if self.left <= 0:
            raise Bad(f"{self.label}：抽卡次数已经没了")
        before, act, used, extra = dict(self.cards), set(self.act), self.used, self.extra
        reply = self.session.request(R_DRAW, {})
        kind = drawn_card(reply, tuple(self.ids))
        self._check({**before, kind: before[kind] + 1}, act, "抽卡")
        self.read_counts()
        if self.used != used + 1 or self.extra != extra:
            raise Bad(f"{self.label}：抽卡后已抽次数没有正好 +1")
        self.drawn += 1
        return kind

    def activate(self, kind: str) -> None:
        self.halt()
        self.read()
        if kind in self.act or self.cards.get(kind, 0) <= 0:
            return
        before, act = dict(self.cards), set(self.act)
        self.session.request(R_ACTIVE, {"id": self.ids[kind], "type": 0})
        self._check({**before, kind: before[kind] - 1}, act | {kind}, f"激活{self.names[kind]}")
        self.activated += 1

    def to_code(self, kind: str, on_code: Callable[[str], None]) -> str:
        """赠送一张。拿到码先交给 on_code 存盘，再核对扣卡（核对断了码也已经记下）。调用前已 halt、重读。"""
        before, act = dict(self.cards), set(self.act)
        if not self.spare(kind):
            raise Bad(f"{self.label}：{self.names[kind]}没有可送的（没激活或没卡）")
        reply = self.session.request(R_TO_CODE, {"id": self.ids[kind], "type": 1})
        code = reply.get("cdkey") if isinstance(reply, Mapping) else None
        if not isinstance(code, str) or not code.strip():
            raise UncertainOutcome(f"{self.label}：赠送{self.names[kind]}没有拿到兑换码；请到游戏里“我的兑换码”核对")
        code = code.strip()
        on_code(code)
        self.gave += 1
        self._check({**before, kind: before[kind] - 1}, act, f"赠送{self.names[kind]}")
        return code

    def redeem(self, code: str, kind: str | None, before: Mapping[str, int]) -> str:
        """兑换一个码（调用前已 halt、重读，before = 兑换前的卡数）；返回兑换到的种类。核对：只有那一种 +1，其余全部不变。"""
        act = set(self.act)
        self.session.request(R_TO_DOG, {"cdkey": code})
        self.read()
        got = grew_by_one(before, self.cards)
        if self.act != act or got is None or (kind and got != kind):
            raise Bad(f"{self.label}：兑换后狗卡数量对不上")
        self.got += 1
        return got

    def use_draws(self, log, broken: threading.Event | None = None) -> None:
        """用掉剩余的抽卡次数，新种类激活。broken：并行抽卡时别的号出错了，做完手上这张、核对完就停（不再发新的抽卡 / 激活）。"""
        self.read_counts()
        while self.left > 0:
            _check_peers(broken)
            kind = self.draw()
            log(f"{self.label}：抽到{self.names[kind]}")
        self.activate_new(log, broken)

    def activate_new(self, log, broken: threading.Event | None = None) -> None:
        for kind in self.ids:
            if kind not in self.act and self.cards.get(kind, 0) > 0:
                _check_peers(broken)
                self.activate(kind)
                log(f"{self.label}：激活{self.names[kind]}（{len(self.act)}/{len(self.ids)}）")

    def status(self) -> dict[str, Any]:
        return {"label": self.label, "act": len(self.act), "total": len(self.ids),
                "missing": [self.names[k] for k in self.missing()],
                "cards": {self.names[k]: n for k, n in self.cards.items() if n},
                "drawn": self.drawn, "gave": self.gave, "got": self.got, "gifted": self.gifted}


def _check_peers(broken: threading.Event | None) -> None:
    if broken is not None and broken.is_set():
        raise Stopped("别的号抽卡出错")


def grew_by_one(before: Mapping[str, int], after: Mapping[str, int]) -> str | None:
    """after 比 before 正好只有一种 +1、其余全部一样 → 那一种；否则 None。"""
    diff = {k: after.get(k, 0) - before.get(k, 0) for k in set(before) | set(after)}
    grew = [k for k, d in diff.items() if d]
    return grew[0] if len(grew) == 1 and diff[grew[0]] == 1 else None
