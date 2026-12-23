"""狗卡轮转的设置（哪些号参加）和记录：兑换码账本 dog_pool.json、源码运行时的留底文件。状态怎么变见本文件夹的 __init__.py。"""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from .... import servertime
from ....checks import is_slot
from ....store import login_key

TAB = chr(9)  # 兑换码记录一行里各列用制表符隔开（贴进表格就分好列）
_file_lock = threading.RLock()


class Bad(Exception):
    """服务器返回和预期对不上 / 账本出问题：停下这一轮，不重发。"""


def key_of(user: str, slot: int) -> str:
    return login_key(user, int(slot))


def set_members(pool: dict[str, Any], members: list[Mapping[str, Any]], names: Mapping[str, str] | None = None) -> str | None:
    """换参加名单（选择框“完成”、命令行 dogpool set 共用）：先全部查完，对了才写进 pool["members"]（调用方负责 save）。
    members：[{"user", "slot", "hub"}]，空 = 都不参加（各号只抽自己）；names：登录名 → 显示名（报错时用）。错了返回提示文字，什么都不改。"""
    rows, seen = [], set()
    for m in members:
        user, slot = m.get("user"), m.get("slot")
        if not isinstance(user, str) or not user or not is_slot(slot):
            return "参加的号要有账号和存档（1-8）"
        if user in seen:
            return f"{(names or {}).get(user, user)} 选了两次：同一个 4399 账号的存档不能互送，每个账号只选一个存档"
        seen.add(user)
        rows.append({"user": user, "slot": slot, "hub": m.get("hub") is True})
    if len(rows) == 1:
        return "至少选 2 个号才能互送；只抽自己的话一个都不用选"
    if sum(m["hub"] for m in rows) > 1:
        return "集卡号只能有一个"
    pool["members"] = rows
    return None


def members_of(pool: Any) -> list[dict[str, Any]]:
    """设置里的参加者 [{"user", "slot", "hub"}]；格式不对的丢掉，同一个账号只留第一个存档。集卡号（hub）最多一个。"""
    rows = pool.get("members") if isinstance(pool, Mapping) else None
    out, seen = [], set()
    for m in rows if isinstance(rows, list) else []:
        if not isinstance(m, Mapping):
            continue
        user, slot = m.get("user"), m.get("slot")
        if not isinstance(user, str) or not user or not is_slot(slot):
            continue
        if user in seen:
            continue
        seen.add(user)
        hub = m.get("hub") is True and not any(o["hub"] for o in out)
        out.append({"user": user, "slot": slot, "hub": hub})
    return out


def record_path() -> Path:
    from ....store import settings_path
    return settings_path().with_name("dog_pool.json")


def load_record(path: Path | None = None) -> dict[str, Any]:
    """读账本。文件不存在 = 空账本；读不了、格式坏了 → Bad（原文件不动，不能当成空账本再覆盖掉里面的兑换码）。"""
    target = path or record_path()
    try:
        got = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise Bad(f"狗卡账本 {target.name} 读不了或格式坏了（{exc}），先不送卡；文件原样保留") from exc
    if not isinstance(got, dict) or not all(isinstance(got.get(k, []), list) for k in ("codes", "failed", "unknown", "used", "exported")) \
            or not all(isinstance(e, dict) for e in got.get("codes", [])):
        raise Bad(f"狗卡账本 {target.name} 格式不对，先不送卡；文件原样保留")
    return got


def peek_record(path: Path | None = None) -> tuple[dict[str, Any], str]:
    """界面用：读不了时返回 ({}, 原因)，不抛。"""
    try:
        return load_record(path), ""
    except Bad as exc:
        return {}, str(exc)


def _save_record(record: Mapping[str, Any], path: Path | None = None) -> None:
    from ....store import write_file
    write_file(path or record_path(), json.dumps(record, ensure_ascii=False, indent=1))


def update_record(change: Callable[[dict[str, Any]], Any], path: Path | None = None) -> dict[str, Any]:
    """读-改-写账本。写不进去 → Bad（调用方要停下，不能当成记上了）。"""
    with _file_lock:
        record = load_record(path)
        change(record)
        try:
            _save_record(record, path)
        except OSError as exc:
            raise Bad(f"狗卡账本写不进去（{exc}）") from exc
        return record


def code_log() -> Path | None:
    """源码运行时的兑换码留底文件；打包后的程序 = None。"""
    from ....tablesync import frozen
    return None if frozen() else Path(__file__).resolve().parents[4] / "狗卡" / "兑换码记录.txt"


def note_code(event: str, code: str, kind_name: str, giver: str, taker: str, error: str = "", path: Path | None = None) -> None:
    """追加一行：时间  事件  种类  送的号 → 收的号  兑换码（失败另带原因）。写不进去不影响送卡（账本才是依据）。"""
    target = path or code_log()
    if target is None:
        return
    line = TAB.join([datetime.now(servertime.CN).strftime("%Y-%m-%d %H:%M:%S"), event, kind_name, f"{giver} → {taker}", code] + ([error] if error else []))
    try:
        with _file_lock:
            target.parent.mkdir(parents=True, exist_ok=True)
            new = not target.exists()
            with target.open("a", encoding="utf-8") as fp:
                if new:
                    fp.write(TAB.join(["时间", "事件", "卡", "送的号 → 收的号", "兑换码", "失败原因"]) + chr(10))
                fp.write(line + chr(10))
    except OSError:
        pass


class Book:
    """一轮里用的账本：path（测试换成临时文件）、log_path（兑换码留底）。每张码的状态见模块说明。"""

    def __init__(self, path: Path | None = None, log_path: Path | None = None) -> None:
        self.path, self.log_path = path, log_path

    def load(self) -> dict[str, Any]:
        return load_record(self.path)

    def entries(self) -> list[dict[str, Any]]:
        return [dict(e) for e in self.load().get("codes", [])]

    def add(self, entry: dict[str, Any]) -> None:
        update_record(lambda rec: rec.setdefault("codes", []).append(entry), self.path)

    def set(self, eid: str, **fields: Any) -> None:
        def change(rec: dict[str, Any]) -> None:
            for e in rec.get("codes", []):
                if e.get("id") == eid:
                    e.update(fields)
        update_record(change, self.path)

    def move(self, eid: str, to: str | None, **fields: Any) -> None:
        """从 codes 拿掉；to = "failed" / "unknown" 时连同 fields 移过去，None = 走完了（兑换成功）：只把码记进 used。"""
        def change(rec: dict[str, Any]) -> None:
            keep = []
            for e in rec.get("codes", []):
                if e.get("id") == eid:
                    if to:
                        rec.setdefault(to, []).append({**e, **fields})
                    elif isinstance(e.get("code"), str) and e["code"] not in rec.get("used", []):
                        rec.setdefault("used", []).append(e["code"])  # 游戏里“我的兑换码”还会列着它：记下来，下次不当成新码收
                else:
                    keep.append(e)
            rec["codes"] = keep
        update_record(change, self.path)

    def note(self, *args: Any, **kw: Any) -> None:
        note_code(*args, path=self.log_path, **kw)

    def redeemed(self) -> set[str]:
        """兑换成功过的码：账本的 used，加上留底文件里“已兑换”的（源码运行时才有）。"""
        rec = self.load()
        codes = {c for c in rec.get("used", []) if isinstance(c, str)}
        target = self.log_path if self.log_path is not None else code_log()
        try:
            lines = target.read_text(encoding="utf-8").splitlines() if target is not None and target.exists() else []
        except OSError:
            lines = []
        for line in lines:
            cols = line.split(TAB)
            if len(cols) >= 5 and cols[1].startswith("已兑换"):
                codes.add(cols[4])
        return codes
