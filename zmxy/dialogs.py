"""对话框：账号、验证码、选存档、盛典；任务的选择和洗练在 choice_dialog.py、refine_dialog/，从这里拿。"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QGridLayout, QLabel, QVBoxLayout, QWidget

from . import core
from .checks import SLOTS
from .choice_dialog import ChoiceDialog
from .refine_dialog import RefineDialog
from .servertime import WEEKDAYS
from .store import Store
from .widgets import SUB, TEXT, Chip, Dialog, Field, NoteLabel, RButton, Segmented, Switch, hbox, label, notice, tip, vbox

__all__ = ["AccountDialog", "CaptchaDialog", "ChoiceDialog", "FestivalDialog", "RefineDialog", "SaveDialog", "TargetDialog"]


# ---- 账号对话框
class AccountDialog(Dialog):
    FIELDS = (("name", "备注名", False), ("username", "4399 账号", False),
              ("password", "密码", True), ("second_password", "二级密码", True))

    def __init__(self, master: QWidget, store: Store, acc: dict[str, Any]) -> None:
        super().__init__(master, "编辑账号" if acc.get("username") else "添加账号")
        self.store, self.acc, self.saved = store, acc, False
        self.vars: dict[str, Field] = {}
        for key, text, secret in self.FIELDS:
            self.body.addSpacing(10 if self.vars else 0)
            self.body.addWidget(label(text, 9, SUB))
            self.body.addSpacing(5)
            value = store.get_secret(acc, key) if secret else acc.get(key, "")
            self.vars[key] = Field(value or "", width=320, height=32, password=secret, max_len=6 if key == "second_password" else None)  # 二级密码最多 6 位
            self.body.addWidget(self.vars[key])
        self.buttons("保存", self.save, top=20)
        self.on_return = self.save

    def edits(self) -> Any:
        return [field.get() for field in self.vars.values()]

    def save(self) -> None:
        """查重、改登录名（按登录名记的设置都跟着走）、加密存都在 Store.write_account，和命令行 account add / edit 同一份；
        新账号写好才加进账号列表。"""
        error = self.store.write_account(self.acc, {key: self.vars[key].get() for key, _, _ in self.FIELDS})
        if error:
            notice(self, "提示", error)
            return
        self.saved = True
        self.accept()


class CaptchaDialog(Dialog):
    """4399 要求验证码时弹出：显示图片，输入答案。取消或关闭 = 放弃（answer 为 None）。"""

    def __init__(self, master: QWidget, image: bytes) -> None:
        super().__init__(master, "输入验证码", light=False)
        self.answer: str | None = None
        self.body.addWidget(label("4399 要求输入验证码", 9, SUB))
        self.body.addSpacing(8)
        pix = QPixmap()
        if pix.loadFromData(image):
            pic = QLabel()
            pic.setPixmap(pix)
            self.body.addWidget(pic)
        else:
            self.body.addWidget(label("验证码图片无法显示", 9, SUB))
        self.body.addSpacing(10)
        self.field = Field(width=200)
        self.body.addWidget(self.field)
        self.buttons("确定", self.ok)
        self.on_return = self.ok
        self.field.setFocus()

    def ok(self) -> None:
        text = self.field.get().strip()
        if text:
            self.answer = text
            self.accept()


class SaveDialog(Dialog):
    """账号级任务选存档：同一登录账号通用，与左边选中的存档无关。cfg["record"]：1-8。"""

    def __init__(self, master: QWidget, title: str, username: str, cfg: dict[str, Any], claim: bool = False, weekly: bool = False) -> None:
        super().__init__(master, f"{title} · 选存档")
        self.cfg, self.saved, self.claim, self.weekly = cfg, False, claim, weekly
        self.body.addWidget(label(f"「{username}」只做一次，用哪个存档去做", 9, SUB))
        self.body.addSpacing(10)
        slots = [(str(i), str(i)) for i in SLOTS]
        self.record = Segmented(slots, str(cfg.get("record") or 1), seg_width=35, size=9)
        self.claim_record = Segmented(slots, str(cfg.get("claim_record") or cfg.get("record") or 1), seg_width=35, size=9)
        for text, seg in (("发船存档", self.record), ("领奖存档", self.claim_record)) if claim else (("", self.record),):
            if text:
                self.body.addSpacing(8)
                self.body.addWidget(label(text))
                self.body.addSpacing(4)
            self.body.addWidget(seg)
        if weekly:
            self._build_week(slots)
        self.buttons("完成", self.save)
        self.on_return = self.save

    def _build_week(self, slots: list[tuple[str, str]]) -> None:
        """“多存档”开关：打开后单个存档那一条换成周一…周日各一条，每天各选一个存档。"""
        saved = self.cfg.get("week")
        saved = saved if isinstance(saved, list) and len(saved) == 7 else [self.cfg.get("record") or 1] * 7
        self.multi = Switch(bool(self.cfg.get("multi")), self._show_week)
        row = hbox()
        row.addWidget(label("每天用不同的存档"))
        row.addStretch(1)
        row.addWidget(self.multi)
        self.body.insertLayout(2, row)
        self.body.insertSpacing(3, 10)
        self.week_box = QWidget()
        col = vbox(self.week_box)
        self.week: list[Segmented] = []
        for day, record in zip(WEEKDAYS, saved):
            line = hbox(margins=(0, 3, 0, 3))
            line.addWidget(label(day))
            line.addSpacing(10)
            self.week.append(Segmented(slots, str(record), seg_width=35, size=9))
            line.addWidget(self.week[-1])
            line.addStretch(1)
            col.addLayout(line)
        self.body.addWidget(self.week_box)
        self._show_week()

    def edits(self) -> Any:
        return [seg.get() for seg in self.findChildren(Segmented)], self.weekly and self.multi.get()

    def _show_week(self) -> None:
        self.record.setVisible(not self.multi.get())
        self.week_box.setVisible(self.multi.get())

    def save(self) -> None:
        self.cfg["record"] = int(self.record.get())
        if self.weekly:
            self.cfg["multi"] = self.multi.get()
            self.cfg["week"] = [int(s.get()) for s in self.week]
        if self.claim:
            self.cfg["claim_record"] = int(self.claim_record.get())
        self.saved = True
        self.accept()


class FestivalDialog(Dialog):
    """盛典选择：三个任务各自开关，关闭时收起选项并保留选择。"""

    def __init__(self, master: QWidget, spec: core.TaskSpec, login: dict[str, Any], slot: int, cfg: dict[str, Any] | None = None) -> None:
        super().__init__(master, f"{spec.title} · 存档 {slot} · 选择")
        ch = spec.choices
        assert ch is not None and ch.items is not None
        self.acc = cfg if cfg is not None else master.store.save_cfg(login, slot)
        self.spec, self.saved = spec, False
        saved = self.acc.get("options", {}).get(spec.id, {})
        self.toggles: dict[str, Switch] = {}
        self.groups: dict[str, QWidget] = {}
        self.chips: dict[str, dict[Any, Chip]] = {}
        self.picked: dict[str, set[Any]] = {}
        self.items = {ch.option: ch.items(), **{pk.key: pk.items(self.acc) for pk in ch.picks}}
        defaults = dict(ch.toggle_defaults)
        sections = (
            ("do_online", "在线任务", None,
             "等满每日挑战要的在线时长，这段时间自动保持在线。"),
            ("do_compose", "炼丹炉", "compose",
             "从选中的里面挑一个材料够、已解锁的配方，合成一次。"),
            ("do_items", "使用关卡道具", ch.option,
             "在日常任务、主线、精英里最先打的那一场用；都没打开就去主线第一关用。"),
        )
        for index, (key, title, option, hint) in enumerate(sections):
            if index:
                self.body.addSpacing(18)
            row = hbox(spacing=8)
            row.addWidget(label(title))
            row.addStretch(1)
            self.toggles[key] = Switch(bool(saved.get(key, defaults.get(key, True))), self._show_sections)
            row.addWidget(self.toggles[key])
            self.body.addLayout(row)
            group = self.groups[key] = QWidget()
            box = vbox(group, spacing=8, margins=(0, 8, 0, 0))
            if option is not None:
                self._add_chips(box, option, saved.get(option) or ())
            box.addWidget(NoteLabel(hint, width=472))
            self.body.addWidget(group)
        self._show_sections()
        self.buttons("完成", self.save)
        self.on_return = self.save

    def _add_chips(self, box: QVBoxLayout, option: str, raw: Any) -> None:
        items = self.items[option]
        raw = (raw,) if isinstance(raw, (str, int)) else raw
        self.picked[option] = set(raw) & {value for value, _ in items}
        self.chips[option] = {}
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(8)
        columns = 4 if option == "compose" else 3
        for i, (value, name) in enumerate(items):
            chip = Chip(name, value in self.picked[option], lambda v=value: self._pick(option, v), width=112, height=34)
            self.chips[option][value] = chip
            grid.addWidget(chip, *divmod(i, columns))
        grid.setColumnStretch(columns, 1)
        box.addLayout(grid)

    def edits(self) -> Any:
        return {key: sw.get() for key, sw in self.toggles.items()}, {key: set(picked) for key, picked in self.picked.items()}

    def _show_sections(self) -> None:
        for key, group in self.groups.items():
            group.setVisible(self.toggles[key].get())

    def _pick(self, option: str, value: Any) -> None:
        self.picked[option].symmetric_difference_update({value})
        self.chips[option][value].set(value in self.picked[option])

    def save(self) -> None:
        entry = dict(self.acc.get("options", {}).get(self.spec.id, {}))
        entry.update({key: sw.get() for key, sw in self.toggles.items()})
        entry.update({key: [value for value, _ in items if value in self.picked[key]]
                      for key, items in self.items.items()})
        self.acc.setdefault("options", {})[self.spec.id] = entry
        self.saved = True
        self.accept()


class TargetDialog(Dialog):
    """竞技场 / 斗宠大会 / 藏宝洞“指定”模式的对手：对方 UID + 角色编号。saved 后看 uid、role。
    preview(对话框, uid, 角色编号)：点“预览”时调，后台只读查对方，查完调 show_preview 写结果。"""

    def __init__(self, master: QWidget, title: str, slot: int, opts: dict[str, Any], note: str,
                 preview: Callable[["TargetDialog", int, int | None], None] | None = None) -> None:
        super().__init__(master, f"{title} · 存档 {slot} · 指定对手")
        self.saved, self.uid, self.role = False, "", ""
        self._preview = preview
        row = hbox(spacing=8)
        self.uid_field = Field(str(opts.get("target_uid") or ""), width=170, height=30, digits=12)
        self.uid_field.setPlaceholderText("对方 UID")
        row.addWidget(self.uid_field)
        role = opts.get("target_role")
        self.role_field = Field("" if role is None else str(role), width=110, height=30, digits=4)
        self.role_field.setPlaceholderText("角色编号")
        row.addWidget(self.role_field)
        row.addStretch(1)
        self.preview_btn = RButton("预览", self.preview, "side", height=30, size=9, width=64)
        tip(self.preview_btn, "查一下这个人的名字、角色、战力，报没报名（洞府几星）。\n"
                              "要用当前存档登录：游戏里正登着这个账号的话会被顶下线。")
        row.addWidget(self.preview_btn)
        self.body.addLayout(row)
        self.body.addSpacing(12)
        self.result = NoteLabel("", 9, TEXT, width=380, terms=False)  # 预览结果：正常颜色，和下面的灰色说明分开
        self.body.addWidget(self.result)
        self.gap = QWidget()
        self.gap.setFixedHeight(10)
        self.gap.hide()
        self.body.addWidget(self.gap)
        self.body.addWidget(NoteLabel(note, width=380, terms=False))
        self.buttons("保存", self.save)
        self.on_return = self.save
        self.uid_field.setFocus()

    def edits(self) -> Any:
        return self.uid_field.get(), self.role_field.get()

    def _read(self, role_optional: bool = False) -> tuple[str, str] | None:
        """role_optional：预览时编号可以空着（查对方现在用的角色，查完自动填上）；返回的编号空着 = ""。"""
        uid, role = self.uid_field.get().strip(), self.role_field.get().strip()
        if not uid.isdigit() or int(uid) <= 0:
            notice(self, "提示", "请填写对方 UID")
            return None
        if not role.isdigit() and not (role_optional and not role):
            notice(self, "提示", "请填写角色编号（从 0 数起）；不知道的话先空着点“预览”")
            return None
        return str(int(uid)), str(int(role)) if role else ""

    def preview(self) -> None:
        if self._preview is None or not self.preview_btn.enabled or (got := self._read(role_optional=True)) is None:
            return
        self.preview_btn.set_enabled(False)
        self.show_preview("正在登录查询…" if got[1] else "没填角色编号：查对方现在用的角色…")
        self._preview(self, int(got[0]), int(got[1]) if got[1] else None)

    def show_preview(self, text: str, done: bool = False, role: int | None = None) -> None:
        """role：没填编号时服务器返回的角色编号，编号框还空着就填上。"""
        self.result.setText(text)
        self.gap.show()
        if role is not None and not self.role_field.get().strip():
            self.role_field.set(str(role))
        if done:
            self.preview_btn.set_enabled(True)

    def save(self) -> None:
        if (got := self._read()) is None:
            return
        self.uid, self.role = got
        self.saved = True
        self.accept()
