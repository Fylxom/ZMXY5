"""服务器时钟：每次进角记下“服务器时间 − 本机时间”，没连着服务器的时候（定时到点、界面显示、等联盟结算）用它把本机时钟换成服务器时间。

差值存在设置旁边的 server_clock.json：Windows 每分钟唤起的后台进程也读得到。从没登录过 = 差值按 0（就是本机时间）。
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")  # 下标 = datetime.weekday()
CN = timezone(timedelta(hours=8))
_lock = threading.Lock()
_offset: float | None = None
_known = False  # 学到过（这次登录的或上次存的）；False = 还在按本机时间
path_override: Path | None = None  # 测试用


def _file() -> Path:
    if path_override is not None:
        return path_override
    from .store import settings_path
    return settings_path().with_name("server_clock.json")


def learn(server: int | float) -> None:
    """进角时调用：server = 服务器现在的时间（秒）。差值变了 1 秒以上才写盘。"""
    global _offset, _known
    off = float(server) - time.time()
    with _lock:
        changed = _offset is None or not _known or abs(off - _offset) >= 1
        _offset, _known = off, True
    if changed:
        try:
            _file().parent.mkdir(parents=True, exist_ok=True)
            _file().write_text(json.dumps({"offset": round(off, 1)}), encoding="utf-8")
        except OSError:
            pass  # 写不进去只是下次启动要重新学，不影响这次


def offset() -> float:
    """服务器 − 本机（秒）；这次运行还没学到就读上次存的，都没有 = 0。"""
    global _offset, _known
    with _lock:
        if _offset is None:
            try:
                value = json.loads(_file().read_text(encoding="utf-8")).get("offset")
                _known = isinstance(value, (int, float)) and not isinstance(value, bool)
                _offset = float(value) if _known else 0.0
            except (OSError, ValueError, AttributeError):
                _offset = 0.0
        return _offset


def known() -> bool:
    """有没有学到过服务器时钟；没有 = 现在其实是本机时间。"""
    offset()
    return _known


def now() -> float:
    """服务器现在的时间戳（秒）。"""
    return time.time() + offset()


def clock(at: float | None = None) -> datetime:
    """服务器现在的北京时间（不带时区）；at = 服务器时间戳，不给就是现在。"""
    return datetime.fromtimestamp(now() if at is None else at, CN).replace(tzinfo=None)


def reset() -> None:
    """测试用：忘掉学到的差值。"""
    global _offset, _known
    with _lock:
        _offset, _known = None, False
