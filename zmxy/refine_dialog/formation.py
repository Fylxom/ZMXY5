"""阵法页：开关和每次最多花多少魄心。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QVBoxLayout

from ..widgets import Field, Switch, hbox, label
from .page import row_tag

if TYPE_CHECKING:
    from . import RefineDialog


class FormationPage:
    """阵法：身上的精魄和阵眼一起洗，目标全满，按战力提升挑着洗（refine.run_formation）。可选消耗魄心，填这次最多花多少。"""

    NOTE = ("把身上装着的精魄和阵眼往满属性洗，洗出来战力更高才换上。不用魄晶、魄玉，不碰点券。\n"
            "\n"
            "· 每次挑最能涨战力的那一件洗，快满的属性先锁上\n"
            "· 先用免费次数（VIP 7 起精魄、阵眼各 1 次）；开了“消耗魄心”再接着花魄心，花到你填的数就停")

    def __init__(self, dlg: RefineDialog, col: QVBoxLayout, key: str, opt: dict[str, Any]) -> None:
        self.dlg, self.key = dlg, key
        row = hbox()
        row.addWidget(row_tag("消耗魄心"))
        self.heart = Switch(bool(opt.get("heart")))
        row.addWidget(self.heart)
        row.addSpacing(24)
        row.addWidget(label("每次执行最多花"))
        row.addSpacing(8)
        self.cap = Field(str(opt.get("heart_max") or ""), width=90, height=28, digits=7)
        self.cap.setAlignment(Qt.AlignCenter)
        row.addWidget(self.cap)
        row.addSpacing(6)
        row.addWidget(label("魄心"))
        row.addStretch(1)
        col.addLayout(row)

    def edits(self) -> Any:
        return self.heart.get(), self.cap.get()

    def collect(self, opt: dict[str, Any]) -> str | None:
        cap = self.cap.get().strip()
        opt["heart"] = self.heart.get()
        if cap and not (cap.isascii() and cap.isdigit() and int(cap) > 0):
            return "阵法每次最多花的魄心请填正整数，或留空"
        opt["heart_max"] = int(cap) if cap else 0
        if opt["heart"] and not cap:
            return "阵法开了“消耗魄心”，请填每次执行最多花多少魄心"
        return None
