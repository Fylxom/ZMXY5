"""三页共用的：行首的名字、“读取”按钮和状态字。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtWidgets import QLabel

from ..widgets import SUB, RButton, label

if TYPE_CHECKING:
    from . import RefineDialog


def row_tag(text: str) -> QLabel:
    """法宝那几行左边的名字：一样宽，后面的开关 / 选项上下对齐。"""
    tag = label(text)
    tag.setFixedWidth(84)
    return tag


class ReadPage:
    """法宝、羽毛两页都有的：“读取”按钮、状态字，内容来自存档 profile 里读到的一张表。"""

    PROFILE_KEY = ""

    def __init__(self, dlg: RefineDialog) -> None:
        self.dlg, self.cfg = dlg, dlg.cfg
        self.btn_load = RButton("读取", dlg.load, "side", height=26, size=9, width=60)
        self.status = label("", 9, SUB)

    def _profile_list(self) -> Any:
        return (self.cfg.get("profile") or {}).get(self.PROFILE_KEY)

    def _was_read(self) -> bool:
        return isinstance(self._profile_list(), list)
