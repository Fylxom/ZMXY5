"""一轮：登录全部参加的号 → 处理上次没走完的兑换码 → 抽卡、激活 → 互相送卡，直到没有可做的。"""

from __future__ import annotations

import threading
import time
import uuid
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from .... import data, protocol as p, servertime, state
from ....core import BLOCKED, SKIPPED, SUBMITTED, TaskResult
from ....store import split_login
from . import records
from .member import each, grew_by_one, Member, raise_first, Stopped
from .plan import card_values, Gift, next_gift, takers_for
from .records import Bad, Book, key_of, load_record, members_of, update_record

R_MONEY = "scene.activityHandler.bisectDouble11Reward"
MAX_GIFTS = 200  # 一轮里最多送这么多次；到了上限算这一轮没做完，不记“今天做过”
ROUND_LOCK = threading.Lock()  # 一次只跑一轮（定时里几个参加的号同时开始时，只有第一个做）


class Round:
    """一轮的送卡、兑换和补账。"""

    def __init__(self, members: list[Member], log, book: Book, *, keep: bool = True, values: Mapping[str, float] | None = None,
                 days: int = 0, halt: Callable[[], None] = lambda: None) -> None:
        self.members, self.log, self.book, self.keep, self.values, self.days, self.halt = members, log, book, keep, values, days, halt
        self.notes: list[str] = []
        self.broken = threading.Event()  # 并行抽卡时有号出错（含结果未知）：别的号做完手上这张、核对完就停
        for m in members:
            m.halt = halt

    def _member(self, key: Any) -> Member | None:
        return next((m for m in self.members if m.key == key), None)

    def deliver(self, entry: dict[str, Any], to: Member, names: Mapping[str, str]) -> Member | None:
        """把一张已拿到的码交给 to 兑换。成功返回 to；服务器明确拒绝 → 记进 failed，程序自己送的码整轮停下（Bad），
        从游戏里“我的兑换码”收来的码（own）只返回 None 接着做（多半是早就兑换掉的旧码）。结果说不清的抛出去（账本里是 redeeming，下一轮比对卡数）。"""
        eid, code, kind = entry["id"], entry["code"], entry.get("kind")
        self.halt()
        to.read()
        before = dict(to.cards)
        self.book.set(eid, state="redeeming", to=to.key, before=before)
        try:
            got = to.redeem(code, kind if kind in to.ids else None, before)
        except p.AllianceError as exc:  # 服务器明确拒绝：码没用掉，留在 failed 里给用户看；意料之外，这一轮停下不再送
            self.book.move(eid, "failed", error=str(exc))
            self.book.note("兑换失败", code, names.get(kind, "?"), str(entry.get("from")), to.label, str(exc))
            if entry.get("own"):
                self.log(f"{to.label}：游戏里“我的兑换码”收来的一张{names.get(kind, '?')}兑换不了（{exc}），多半早就用过了，跳过")
                return None
            raise Bad(f"{to.label}：一张{names.get(kind, '?')}兑换失败（{exc}），这一轮先停下（码记在 dog_pool.json 的 failed）")
        self.book.move(eid, None)
        self.book.note("已兑换", code, names[got], str(entry.get("from")), to.label)
        return to

    def gift(self, g: Member, r: Member, kind: str) -> None:
        """送一张卡：记意图 → 赠送拿码（先存盘再核对）→ 兑换 → 收卡号激活新种类 → 送卡号首次赠送就补抽。"""
        self.halt()
        g.read()
        r.read()
        first = not g.gifted
        extra = g.extra
        eid = uuid.uuid4().hex
        # giver_before / giver_codes：送之前送卡号的卡数和“我的兑换码”，赠送结果不明时下一轮靠它们认定（settle_sending）
        entry = {"id": eid, "state": "sending", "from": g.key, "to": r.key, "kind": kind, "at": int(time.time()),
                 "giver_before": dict(g.cards), "giver_codes": [c for _, c in g.own_codes]}
        self.book.add(entry)

        def on_code(code: str) -> None:
            self.book.note("生成", code, g.names[kind], g.label, r.label)  # 先留底（不会失败），再进账本
            self.book.set(eid, state="made", code=code)
            entry.update(state="made", code=code)

        g.to_code(kind, on_code)
        got_by = self.deliver(entry, r, g.names)
        if got_by is not None:
            self.log(f"{g.label} 送 {got_by.label}：{g.names[kind]}")
            got_by.activate_new(self.log)
        if first:
            g.use_draws(self.log)
            if g.extra <= extra:
                self.log(f"{g.label}：今天首次赠送后服务器没有加抽卡次数")

    def adopt_own_codes(self) -> None:
        """各号“我的兑换码”里程序不认识的码（用户在游戏里手动点出来的）记进账本，接下来和上一轮留下的码一样先兑换：
        给集卡号，或激活过这种的号（卡不消耗，之后照常汇总回集卡号）。账本里已有的、失败 / 结果不明的不再收。"""
        rec = self.book.load()
        used = self.book.redeemed()
        for e in rec.get("codes") or []:  # 以前误收进来的、其实兑换过的码：直接拿掉
            if e.get("own") and e.get("state") == "made" and e.get("code") in used:
                self.book.move(e["id"], None)
        # exported：导出给别人的码（export_codes），等别人兑换，不收回来
        known = {e.get("code") for k in ("codes", "failed", "unknown", "exported") for e in rec.get(k) or [] if isinstance(e, Mapping)} | used
        # 导出时没记上码的（赠送结果不明、或拿到码后账本写不进去）：那张码可能已经给了别人。
        # 这个号这种卡的陌生码分不清哪张是它，一张都不收，交给用户核对（宁可不兑换，也不把给别人的码兑掉）
        lost = {(e.get("from"), e.get("kind")) for k in ("codes", "unknown") for e in rec.get(k) or []
                if isinstance(e, Mapping) and e.get("export") and not isinstance(e.get("code"), str)}
        for m in self.members:
            for kind, code in m.own_codes:
                if code in known:
                    continue
                if (m.key, kind) in lost:
                    known.add(code)
                    self.notes.append(f"{m.label}“我的兑换码”里有一张{m.names.get(kind, '?')}（{code}）可能是导出时没记上账的，没有收回兑换；请核对")
                    continue
                known.add(code)
                self.book.add({"id": uuid.uuid4().hex, "state": "made", "code": code, "from": m.key, "to": None, "kind": kind,
                               "at": int(time.time()), "own": True})
                self.book.note("收下游戏里的码", code, m.names.get(kind, "?"), m.label, "")
                self.log(f"{m.label}：“我的兑换码”里有一张{m.names.get(kind, '?')}还没兑换，先拿来用")

    def settle_sending(self) -> set[str]:
        """上次赠送请求发出去、没等到结果（sending，比如被顶号）：按送卡号现在的卡数和游戏里“我的兑换码”（codeLog）认定。
        送之前记下了送卡号的卡数 giver_before 和当时的码 giver_codes：
          * 这种卡正好少 1 张、别的种类一张没变，且“我的兑换码”里正好多出一张这种卡的新码 → 送成了，就是这张码（转 made，接着照常兑换）；
          * 卡数一张没变、也没有任何新码 → 服务器没收到，删掉这条（卡还在，之后照常再送）；
          * 其余说不清的留给下面转 unknown，提示用户核对，绝不重送。
        codeLog 有时还列着兑换掉的旧码（见模块说明），但旧码都在 giver_codes 里，不算新码。
        送卡号这一轮没登录：留到下次再认（返回这些条目的 id，下面不转 unknown）。没记 giver_before 的（导出、旧账本）照旧转 unknown。"""
        waiting: set[str] = set()
        rec = self.book.load()
        known = {e.get("code") for k in ("codes", "failed", "unknown", "exported") for e in rec.get(k) or [] if isinstance(e, Mapping)}
        known |= self.book.redeemed()
        for entry in self.book.entries():
            eid, kind, before = entry.get("id"), entry.get("kind"), entry.get("giver_before")
            if entry.get("state") != "sending" or not eid or entry.get("export") or not isinstance(before, dict):
                continue
            giver = self._member(entry.get("from"))
            if giver is None:
                waiting.add(eid)
                continue
            if kind not in giver.ids or not isinstance(entry.get("giver_codes"), list):
                continue
            old = set(entry["giver_codes"]) | known
            fresh = [(k, c) for k, c in giver.own_codes if c not in old]
            same = all(giver.cards.get(k, 0) == before.get(k, 0) for k in giver.ids if k != kind)
            if same and giver.cards.get(kind, 0) == before.get(kind, 0) - 1 and len(fresh) == 1 and fresh[0][0] == kind:
                code = fresh[0][1]
                self.book.set(eid, state="made", code=code)
                self.book.note("生成（上次确认）", code, giver.names[kind], giver.label, str(entry.get("to") or ""))
                self.log(f"{giver.label}：上次赠送的{giver.names[kind]}其实送成了，码在“我的兑换码”里，接着兑换")
                known.add(code)
            elif same and giver.cards.get(kind, 0) == before.get(kind, 0) and not fresh:
                self.book.move(eid, None)
                self.log(f"{giver.label}：上次赠送的{giver.names[kind]}服务器没收到（卡还在、没有新码），这条作废")
        return waiting

    def settle_left(self) -> None:
        """上一轮没走完的码：按状态处理，绝不重发说不清的。"""
        names = self.members[0].names if self.members else {}
        waiting = self.settle_sending()  # 先认赠送结果不明的，免得它的码被下面当成陌生码另收一份
        self.adopt_own_codes()
        for entry in self.book.entries():
            eid, st, code, kind = entry.get("id"), entry.get("state"), entry.get("code"), entry.get("kind")
            if not eid or eid in waiting:
                continue
            if st == "sending" or not isinstance(code, str):  # 赠送请求发出去了，不知道有没有生成码
                self.book.move(eid, "unknown", why="赠送结果不明")
                self.notes.append(f"上次 {entry.get('from')} 赠送一张{names.get(kind, '?')}结果不明，请到游戏里“我的兑换码”核对")
                continue
            if st == "redeeming":
                to = self._member(entry.get("to"))
                if to is None:
                    continue  # 收卡号这一轮没登录：下次再认
                to.read()
                before = entry.get("before") if isinstance(entry.get("before"), dict) else None
                if before is not None and grew_by_one(before, to.cards) == kind:
                    self.book.move(eid, None)
                    self.book.note("已兑换（上次确认）", code, names.get(kind, "?"), str(entry.get("from")), to.label)
                    continue
                if before is not None and to.cards == before:
                    self.book.set(eid, state="made")
                    st = "made"
                else:
                    self.book.move(eid, "unknown", why="兑换结果不明")
                    self.notes.append(f"上次 {to.label} 兑换一张{names.get(kind, '?')}结果不明，没有再兑换；请到游戏里核对")
                    continue
            target = self._member(entry.get("to")) if st == "made" else None
            if target is None:
                found = takers_for(kind, split_login(str(entry.get("from") or ""))[0], self.members) if kind in names else []
                target = found[0] if found else None
            if target is None:
                continue
            got_by = self.deliver(entry, target, names)
            if got_by is not None:
                self.log(f"{got_by.label}：兑换上次留下的码，得到{names.get(kind, '?')}")
                got_by.activate_new(self.log)

    def play(self) -> None:
        """抽卡、激活、送卡，直到没有可做的。到了 MAX_GIFTS 还有可做的 → Bad（这一轮不算做完）。"""
        raise_first(each(self.members, lambda m: m.read()))
        self.settle_left()
        def draws(m: Member) -> None:
            try:
                m.use_draws(self.log, self.broken)
            except BaseException:
                self.broken.set()  # 告诉别的号：做完手上这张就停
                raise

        raise_first(each(self.members, draws))  # 各号同时抽，有一个出错也等别的号抽完这一张、核对完再停

        def step() -> Gift | None:
            return next_gift(self.members, self.keep, self.values, self.days)

        for _ in range(MAX_GIFTS):
            nxt = step()
            if nxt is None:
                return
            self.gift(*nxt)
        if step() is not None:
            raise Bad(f"一轮送了 {MAX_GIFTS} 张还没送完，先停下，下次接着送")


def play(members: list[Member], log, path: Path | None = None, log_path: Path | None = None, keep: bool = True,
         values: Mapping[str, float] | None = None, days: int = 0, halt: Callable[[], None] = lambda: None) -> list[str]:
    """抽卡、激活、送卡，直到没有可做的。返回要告诉用户的话。"""
    rnd = Round(members, log, Book(path, log_path), keep=keep, values=values, days=days, halt=halt)
    rnd.play()
    return rnd.notes


def claim(members: list[Member], log, halt: Callable[[], None] = lambda: None) -> list[str]:
    """领奖期：激活过、还没领的号各领一次瓜分的元宝。"""
    notes = []
    for m in members:
        halt()
        m.read()
        if not m.act or m.reward_time:
            continue
        m.session.request(R_MONEY, {})
        m.read()
        if not m.reward_time:
            raise Bad(f"{m.label}：领元宝后服务器没有记下领取时间")
        log(f"{m.label}：已领瓜分元宝（激活 {len(m.act)}/{len(m.ids)}）")
        notes.append(f"{m.label} 已领元宝")
    return notes


def days_left(now: Any) -> int:
    """今天以后抽卡期还剩几天（最后一天 = 0）。读不到结束时间按 0（最保守：不留卡、送去激活按整张卡算）。"""
    from ..double11_dog import config
    end = state.activity_end(state.row("Activity", config().start) or {}, None)
    if end is None or not now:
        return 0
    return max(0, (end.date() - datetime.fromtimestamp(now, servertime.CN).date()).days)


def day_of(now: Any) -> str | None:
    return datetime.fromtimestamp(now, servertime.CN).strftime("%Y-%m-%d") if now else None


def _sign_in(ctx, members_cfg: list[dict[str, Any]], labels: Mapping[str, str], stack: ExitStack,
             halt: Callable[[], None]) -> tuple[list[tuple[dict[str, Any], str, Any]], list[str]]:
    """同时登录参加的别的号（本号就用现在这个会话）：[(名单里的那一行, 显示名, 会话)] 和没登录上的说明。退出时由 stack 断开。"""
    me = key_of(ctx.config.username, ctx.config.record_index + 1)
    peers = [m for m in members_cfg if key_of(m["user"], m["slot"]) != me]
    halt()
    lend = getattr(ctx.session, "lend", None)
    if peers and callable(lend):
        lend()  # 别的号正等着登录本号：先让它一次（几个线程同时登录时不能各自让，会把本会话断开好几次）

    def enter(m: Mapping[str, Any]) -> tuple[Any, Any]:
        cm = ctx.open_peer(m["user"], m["slot"], lend=False)
        return cm, cm.__enter__()

    if peers:
        ctx.log(f"狗卡轮转：同时登录 {len(peers)} 个号")
    entered = dict(zip((key_of(m["user"], m["slot"]) for m in peers), each(peers, enter)))
    for got in entered.values():  # 先把登录上的都登记好退出，后面出什么错都会断开
        if not isinstance(got, Exception):
            stack.push(got[0].__exit__)
    halt()
    here, skipped = [], []
    for m in members_cfg:
        key = key_of(m["user"], m["slot"])
        label = labels.get(key, key)
        if key == me:
            session = ctx.session
        elif isinstance(entered[key], Exception):  # 登录失败（密码、网络、等太久）：这个号这一轮不做，其余照常
            skipped.append(f"{label}（{entered[key]}）")
            continue
        else:
            session = entered[key][1]
        here.append((m, label, session))
    return here, skipped


def _round_text(members: list[Member], reward: bool) -> str:
    """结果里的第一句：这一轮几个号、抽了送了几张、集卡号集到哪了。"""
    if reward:
        return f"{len(members)} 个号领瓜分元宝"
    text = f"{len(members)} 个号：抽 {sum(m.drawn for m in members)} 张，送 {sum(m.gave for m in members)} 张"
    for m in members:
        if m.collect:
            lack = m.missing()
            text += f"；{m.label} {len(m.act)}/{len(m.ids)}" + (f" 缺{'、'.join(m.names[k] for k in lack)}" if lack else " 已集齐")
    return text


def run_round(ctx, pool: Mapping[str, Any], labels: Mapping[str, str], *, reward: bool, manual: bool = False) -> TaskResult:
    """在当前存档上做一整轮：同时登录全部参加的号。manual：用户单独点了这一行的“执行”（今天做过也再做一轮）。"""
    from ..double11_dog import ID, config, opened, reward_open
    members_cfg = members_of(pool)
    me = key_of(ctx.config.username, ctx.config.record_index + 1)
    if me not in {key_of(m["user"], m["slot"]) for m in members_cfg}:
        return TaskResult(ID, SKIPPED, "这个存档没参加狗卡轮转")
    if not ROUND_LOCK.acquire(blocking=False):
        return TaskResult(ID, SKIPPED, "另一个号正在做狗卡轮转")
    log, members, notes, status, complete = ctx.log, [], [], BLOCKED, False
    today = day_of(ctx.now)
    try:
        if today is None:
            return TaskResult(ID, BLOCKED, "读不到服务器时间，不做狗卡轮转")
        try:
            record = load_record()
        except Bad as exc:
            return TaskResult(ID, BLOCKED, str(exc))
        if not manual and record.get("done") == today:  # 拿到锁以后再看：前一个号刚做完的也算
            return TaskResult(ID, SKIPPED, "今天狗卡轮转已经做过一轮（单独点“执行”可以再做一轮）")
        phase = reward_open if reward else opened

        def halt() -> None:
            if ctx.stopped or ctx.winding:
                raise Stopped("用户停止")
            if day_of(ctx.now) != today:
                raise Stopped("跨过了零点")
            if not phase(ctx.now):
                raise Stopped("活动阶段变了")

        try:
            cfg = config()
            row = state.row("Double11Common", 1) or {}
            present = state.num(row.get("dailyPresentDrawNum"))
            if present is None or present < 0:
                raise Bad("缺少每日赠送加抽次数（dailyPresentDrawNum）")
            kinds = [r for r in state.table_rows("Double11Dog") if r.get("consume_subType") in cfg.keys]
            with ExitStack() as stack:
                here, skipped = _sign_in(ctx, members_cfg, labels, stack, halt)
                uids: dict[int, str] = {}
                for m, label, session in here:
                    uid = state.num((session.info or {}).get("uid")) if isinstance(session.info, Mapping) else None
                    if uid is not None and uid in uids:  # 两个登录名其实是同一个账号：不能互送
                        raise Bad(f"{label} 和 {uids[uid]} 是同一个账号")
                    if uid is not None:
                        uids[uid] = label
                    members.append(Member(session, m["user"], m["slot"], label, m["hub"], kinds, present, cfg.base, m["hub"]))
                if skipped:
                    notes.append("这一轮没登录上：" + "、".join(skipped))
                log(f"狗卡轮转：{len(members)} 个号已登录")
                if reward:
                    notes += claim(members, log, halt)
                else:
                    days = days_left(ctx.now)
                    notes += play(members, log, log_path=records.code_log(), keep=days > 0, values=card_values(), days=days, halt=halt)
                halt()  # 做完时还是同一天、同一阶段，才算今天这一轮做完
            status, complete = SUBMITTED, not skipped
        except Stopped as exc:
            notes.append(f"已停下：{exc}（已发出的请求都核对记账了，下次接着做）")
            status = SKIPPED
        except (Bad, ValueError, data.DataError, p.AllianceError) as exc:
            notes.append(f"已停止：{exc}；没走完的兑换码已经记下，下一轮先处理（记在 dog_pool.json）")
        finally:
            stats = {m.key: m.status() for m in members}
            try:  # 完成日期和各号进度在释放锁之前写（不会被别的轮次盖掉）
                update_record(lambda rec: rec.update(status={**rec.get("status", {}), **stats}, at=int(time.time()),
                                                     **({"done": today} if complete else {})))
            except Bad as exc:
                notes.append(str(exc))
                status = BLOCKED
    finally:
        ROUND_LOCK.release()
    return TaskResult(ID, status, "；".join([_round_text(members, reward), *notes]))
