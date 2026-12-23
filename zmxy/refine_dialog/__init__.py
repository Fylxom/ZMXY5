"""自动洗练的选择：法宝 / 羽毛 / 阵法三页，存进 cfg["options"]["refine"]。

每页一个文件：造界面，读写自己那块设置；collect(opt) 校验并填好要存的内容，不合格返回提示文字。校验宁可不洗，也不洗错。
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QStackedWidget, QVBoxLayout, QWidget

from ..read_dialog import ReadDialog
from ..tasks import refine
from ..widgets import Segmented, Switch, hbox, hint, label, notice, vbox
from .fabao import FabaoPage
from .feather import FeatherPage
from .formation import FormationPage

PAGE_W = 672  # 三块一样宽（羽毛的条件表两半各 336）：切页签时窗口不左右跳


class RefineDialog(ReadDialog):
    """自动洗练的选择：法宝 / 羽毛可设开关和筛选条件，每天自动用完免费次数；阵法按战力洗到全满，可选消耗魄心。存进 cfg["options"]["refine"]。
    羽毛先选翅膀，再照游戏的洗炼界面把它上面的羽毛一根根列出来、写出现在的数值（“读取”登录看，记在 cfg["profile"]["wings"]），条件按翅膀 + 种类设。"""

    def __init__(self, master: QWidget, login: dict[str, Any], slot: int, cfg: dict[str, Any]) -> None:
        super().__init__(master, f"自动洗练 · 存档 {slot} · 选择", (22, 16, 22, 16), login, slot)
        self.cfg, self.saved = cfg, False
        saved = cfg.get("options", {}).get(refine.ID, {})
        self.on: dict[str, Switch] = {}
        self.panels: dict[str, QWidget] = {}
        self.pages: dict[str, Any] = {}
        self.tabs = Segmented([(text, key) for key, text in refine.MODULES], refine.MODULES[0][0], self._show, seg_width=88)
        self.body.addWidget(self.tabs, 0, Qt.AlignHCenter)
        self.body.addSpacing(14)
        self.stack = QStackedWidget()  # 按三页里最高的一页预留空间，切页不再缩放、重新定位弹窗
        self.stack.setFixedWidth(PAGE_W)
        self.body.addWidget(self.stack)
        for key, _text in refine.MODULES:
            self._add_panel(key, saved.get(key) or {})
        self.buttons("完成", self.save, top=16)
        self.on_return = self.save
        self._show()

    def _add_panel(self, key: str, opt: dict[str, Any]) -> None:
        panel = self.panels[key] = QWidget()
        panel.setFixedWidth(PAGE_W)
        col = vbox(panel)
        col.setAlignment(Qt.AlignTop)
        page = {"fabao": FabaoPage, "feather": FeatherPage, "formation": FormationPage}[key]
        self._build_head(col, key, opt, page.NOTE)
        col.addSpacing(16)
        self.pages[key] = page(self, col, key, opt)
        col.addStretch(1)  # 较短的页把余量留在底部，控件和说明不被纵向拉散
        self.stack.addWidget(panel)

    def _build_head(self, col: QVBoxLayout, key: str, opt: dict[str, Any], note: str) -> None:
        head = hbox()
        head.addWidget(label("开启"))
        head.addSpacing(8)
        self.on[key] = Switch(bool(opt.get("on")))
        head.addWidget(self.on[key])
        head.addSpacing(10)
        head.addWidget(hint(note))
        head.addStretch(1)
        col.addLayout(head)

    @contextmanager
    def frozen(self) -> Iterator[None]:
        """这段时间不重画；嵌套时恢复成进来时的样子。"""
        was = self.updatesEnabled()
        self.setUpdatesEnabled(False)
        try:
            yield
        finally:
            self.setUpdatesEnabled(was)

    def _show(self) -> None:
        self.stack.setCurrentWidget(self.panels[self.tabs.get()])

    # ---- 读取：法宝、羽毛两页的“读取”是同一个，看有哪些法宝、翅膀上镶着哪几种羽毛
    def _status(self, text: str) -> None:
        self.pages["feather"].status.setText(text)
        self.pages["fabao"].status.setText(text)

    def _load_busy(self, busy: bool) -> None:
        self.pages["feather"].btn_load.set_enabled(not busy)
        self.pages["fabao"].btn_load.set_enabled(not busy)

    def _read_profile(self, info: Any) -> dict[str, Any]:
        return {**refine.feather_profile(info), **refine.fabao_profile(info)}

    def _loaded(self, value: dict[str, Any]) -> None:
        self.cfg.setdefault("profile", {}).update(value)
        self.app.store.save()
        self.pages["feather"].fill()
        self.pages["fabao"].fill()

    # ---- 保存
    def edits(self) -> Any:
        return {key: (self.on[key].get(), page.edits()) for key, page in self.pages.items()}

    def save(self) -> None:
        entry: dict[str, Any] = {}
        for key, _text in refine.MODULES:
            opt: dict[str, Any] = {"on": self.on[key].get()}
            error = self.pages[key].collect(opt)
            if error:
                self._bad(key, error)
                return
            entry[key] = opt
        self.cfg.setdefault("options", {})[refine.ID] = entry
        self.cfg.setdefault("profile", {}).pop(refine.IDLE, None)  # 改过设置了：达标提醒先撤掉，下次执行再看
        self.saved = True
        self.accept()

    def _bad(self, key: str, text: str) -> None:
        self.tabs.set(key)
        self._show()
        notice(self, "提示", text)
