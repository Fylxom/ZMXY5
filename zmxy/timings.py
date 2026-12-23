"""每次登录、每个任务用了多久：记在设置文件旁边的 task_times.txt，只留最近三天。界面上不显示，提速时看哪里慢。

一行一步（前置步骤、本体、收尾各一行）：2026-12-24 12:01:24  账号1 · 存档 2  灵宠采集  [用时]  0.31 秒，来回 2 次
来回 = 等了服务器几次回复，几条一起发的算一次；一次来回约 0.1 秒。
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

from . import timerlog
from .context import Account
from .taskdef import load_tasks

NAME = "task_times.txt"

# 界面登记：登录好了、任务做完一步，在工作线程里收到 (执行项, 任务 id 或 "login", 秒, 来回次数, 登录次数)。
listener: Callable[[Account, str, float, int, int], None] | None = None


@contextmanager
def timed(account: Account, task: str, session: Any):
    """记下这一段用了多久；记不上不影响任务。"""
    tell = listener
    if tell is None:
        yield
        return
    def counts() -> tuple[int, int]:
        return getattr(session, "trips", 0), getattr(session, "logins", 0)  # 测试用的会话替身不一定有
    began, before = time.monotonic(), counts()
    try:
        yield
    finally:
        try:
            tell(account, task, time.monotonic() - began, *(now - then for now, then in zip(counts(), before)))
        except Exception:
            pass


def write(settings: Path, account: Account, task: str, seconds: float, trips: int, logins: int) -> None:
    spec = load_tasks().get(task)
    again = f"，中途重新登录 {logins} 次" if logins and task != "login" else ""
    timerlog.write(account.name, spec.title if spec else "登录" if task == "login" else task, "用时",
                   f"{seconds:.2f} 秒，来回 {trips} 次{again}", file=settings.with_name(NAME))
