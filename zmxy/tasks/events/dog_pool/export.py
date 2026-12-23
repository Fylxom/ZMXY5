"""导出（2026-11-18 用户要求）：集卡号把选中种类的卡生成兑换码，弹出显示、复制给别人。"""

from __future__ import annotations

import time
import uuid
from typing import Any, Callable, Mapping

from .... import data, protocol as p, state
from ....checks import whole
from ....core import SKIPPED, TaskResult, UncertainOutcome
from . import records
from .member import Member, R_TO_CODE, Stopped
from .records import Bad, Book
from .rounds import day_of, ROUND_LOCK


def export_spec():
    """导出时会话只允许读狗卡数据和赠送（生成兑换码）。"""
    from ....taskdef import TaskSpec
    from ..double11_dog import R_DATA
    return TaskSpec("dog_export", "导出狗卡", run=lambda ctx: TaskResult("dog_export", SKIPPED, ""),
                    reads=frozenset({R_DATA}), writes=frozenset({R_TO_CODE}))


def export_member(session: Any, user: str, slot: int, label: str) -> Member:
    """导出用的集卡号（已登录的会话），读好了卡数和激活记录。"""
    from ..double11_dog import config
    cfg = config()
    present = state.num((state.row("Double11Common", 1) or {}).get("dailyPresentDrawNum")) or 0
    kinds = [r for r in state.table_rows("Double11Dog") if r.get("consume_subType") in cfg.keys]
    m = Member(session, user, slot, label, True, kinds, int(present), cfg.base, True)
    m.read()
    return m


def export_rows(m: Member) -> list[dict[str, Any]]:
    """各种卡：{kind, name, cards, active, ready}。ready = 能导出几张（没激活的种类服务器不让赠送）。"""
    return [{"kind": k, "name": m.names[k], "cards": m.cards.get(k, 0), "active": k in m.act,
             "ready": m.cards.get(k, 0) if k in m.act else 0} for k in m.ids]


def export_codes(m: Member, want: Mapping[str, int], *, book: Book | None = None,
                 stopped: Callable[[], bool] = lambda: False, now: Callable[[], Any] = lambda: None) -> tuple[list[tuple[str, str]], str]:
    """按 want（种类 → 张数）一张张赠送拿码。返回 (已拿到的 [(卡名, 兑换码)], 停下的原因，做完 = "")；码在界面里弹出显示、复制。
    每张：记意图（sending）→ 赠送 → 拿到码先记账本 exported（之后各号不把它当自己的码收回来）→ 核对扣卡。
    服务器明确拒绝：卡没扣，删掉这条意图，停下；结果不明：意图留在账本，下一轮转 unknown 提示核对。和轮转共用一把锁。"""
    from ..double11_dog import season
    book = book or Book(log_path=records.code_log())
    got: list[tuple[str, str]] = []
    today = day_of(now())

    def halt() -> None:
        if stopped():
            raise Stopped("已取消")
        if now() is not None and day_of(now()) != today:
            raise Stopped("跨过了零点")
        if now() is not None and not season(now()):
            raise Stopped("活动已经结束")

    if not ROUND_LOCK.acquire(blocking=False):
        return got, "狗卡轮转正在做，等它做完再导出"
    try:
        for kind, n in want.items():
            if kind not in m.ids or not whole(n, 1):
                continue
            name = m.names[kind]
            for _ in range(n):
                halt()
                m.read()
                if not m.spare(kind):
                    raise Bad(f"{name}已经没有能导出的了")
                eid = uuid.uuid4().hex
                book.add({"id": eid, "state": "sending", "from": m.key, "to": None, "kind": kind, "at": int(time.time()), "export": True})
                codes: list[str] = []

                def on_code(code: str, eid: str = eid, name: str = name) -> None:
                    codes.append(code)
                    book.note("导出", code, name, m.label, "")  # 先留底（写不进去不影响）
                    try:
                        book.move(eid, "exported", state="exported", code=code)
                    except Bad as exc:
                        # 没记上账：不放进可复制的码里，单独提示；账本里这条意图还是 sending，各号不会把这种卡的码收回去兑换（adopt_own_codes）
                        raise Bad(f"{name}的兑换码 {code} 已经生成、卡已扣，但没记进账本（{exc}）：先别发给别人、也别自己兑换，"
                                  f"到游戏里“我的兑换码”核对后再用") from exc
                    got.append((name, code))  # 记上账了才显示给用户

                try:
                    m.to_code(kind, on_code)
                except p.AllianceError as exc:
                    if codes:
                        raise Bad(f"{name}的码拿到了，核对卡数时出错（{exc}）")
                    book.move(eid, None)  # 服务器明确拒绝：卡没扣、没生成码
                    raise Bad(f"服务器不让导出{name}（{exc}）")
        return got, ""
    except Stopped as exc:
        return got, f"已停下：{exc}"
    except (Bad, UncertainOutcome, ValueError, data.DataError, p.AllianceError) as exc:
        return got, str(exc)
    finally:
        ROUND_LOCK.release()
