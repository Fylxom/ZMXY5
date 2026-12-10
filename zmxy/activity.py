"""运行中的任务登记：哪个线程在跑哪个任务、是否正打着一场，以及“停止”的三种力度。"""

from __future__ import annotations

import ctypes
import threading

from . import protocol as p
from .taskdef import ForceStop

_ACTIVE: dict[int, str] = {}  # 线程号 → 正在执行的任务 id（强制停止只打断真正在跑任务的线程）
_ACTIVE_STOP: dict[int, threading.Event] = {}  # 线程号 → 它那次执行的停止标志（几个账号各自在跑时，停止只管自己那一次）
_ENGAGED: set[int] = set()  # 正打着一场的线程（已经进了战斗 / 房间；还在匹配、等房间的不算）：这时点“停止”要问“打完这场再停 / 立即停止”
_ACTIVE_LOCK = threading.RLock()


def winding(stop: threading.Event | None) -> bool:
    """用户选了“打完这场再停”。"""
    return stop is not None and getattr(stop, "after", False)


def stopped(stop: threading.Event | None) -> bool:
    return stop is not None and stop.is_set()


def stopping(stop: threading.Event | None) -> bool:
    """已经停了，或者打完这场就停：都不该再开新的。"""
    return stopped(stop) or winding(stop)


def _mine(ident: int, stop: threading.Event | None) -> bool:
    return stop is None or _ACTIVE_STOP.get(ident) in (None, stop)


def active_tasks(stop: threading.Event | None = None) -> set[str]:
    """正在执行的任务 id；给了 stop 就只看用这个停止标志的那次执行。"""
    with _ACTIVE_LOCK:
        return {tid for ident, tid in _ACTIVE.items() if _mine(ident, stop)}


def engaged(stop: threading.Event | None = None) -> set[str]:
    """正打着一场的任务 id（见 engage）；给了 stop 就只看用这个停止标志的那次执行。"""
    with _ACTIVE_LOCK:
        return {tid for ident, tid in _ACTIVE.items() if ident in _ENGAGED and _mine(ident, stop)}


def current(ident: int) -> str | None:
    """这个线程正在跑的任务 id。"""
    with _ACTIVE_LOCK:
        return _ACTIVE.get(ident)


def enter(ident: int, task_id: str, stop: threading.Event | None) -> None:
    """登记线程正在跑这个任务。"""
    with _ACTIVE_LOCK:
        _ACTIVE[ident] = task_id
        if stop is not None:
            _ACTIVE_STOP[ident] = stop


def _finish_winding(stop: threading.Event | None) -> None:
    """所有已进入的战斗都结束后，完成“打完这场再停”。"""
    if winding(stop) and not any(ident in _ACTIVE and _mine(ident, stop) for ident in _ENGAGED):
        stop.set()


def engage(on: bool, stop: threading.Event | None) -> None:
    """当前线程是否正打着一场（进了战斗 / 房间）。"""
    ident = threading.get_ident()
    with _ACTIVE_LOCK:
        if on:
            _ENGAGED.add(ident)
        else:
            _ENGAGED.discard(ident)
            _finish_winding(stop)


def stop_after(stop: threading.Event) -> None:
    """当前已进入的战斗结束后停止；没有仍在战斗的任务时立即停止。"""
    with _ACTIVE_LOCK:
        stop.after = True
        _finish_winding(stop)


def release(ident: int, stop: threading.Event | None) -> None:
    """移除任务线程。"""
    with _ACTIVE_LOCK:
        _ACTIVE.pop(ident, None)
        _ACTIVE_STOP.pop(ident, None)
        _ENGAGED.discard(ident)
        _finish_winding(stop)


def force_stop(stop: threading.Event | None = None) -> int:
    """立刻停止：置停止标志 → 切断连接（让阻塞着的收发马上返回）→ 在正在跑任务的线程里抛 ForceStop。
    给了 stop 就只打断用这个停止标志的那次执行（别的账号同时在跑的不动）；None = 全部。
    返回被打断的线程数。后台线程没有别的办法强杀，这是 Python 里最接近“结束脚本”的做法。"""
    with _ACTIVE_LOCK:
        if stop is not None:
            stop.set()
        victims = [ident for ident in _ACTIVE if _mine(ident, stop)]
    p.abort_all_connections(None if stop is None else victims)
    return sum(ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(ident), ctypes.py_object(ForceStop)) == 1
               for ident in victims)
