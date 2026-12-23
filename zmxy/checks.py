"""看外面来的值（设置文件、命令参数、界面填的）对不对的小判断。只管类型和范围；发请求前的核对在 guard.py，不用这里的。"""

from __future__ import annotations

from typing import Any

SLOTS = range(1, 9)  # 每个账号的 8 个存档


def whole(value: Any, low: int | None = None, high: int | None = None) -> bool:
    """是整数（true / false 不算），并且在 low–high 之间（含两头；None = 不限）。"""
    return isinstance(value, int) and not isinstance(value, bool) and (low is None or value >= low) and (high is None or value <= high)


def is_slot(value: Any) -> bool:
    return whole(value) and value in SLOTS
