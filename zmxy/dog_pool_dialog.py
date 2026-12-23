"""狗卡轮转的选择框（活动页“抽取狗卡”行上的“选择”）：哪些号参加、用哪个存档、哪个是集卡号；显示上一轮各号的进度。"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtGui import QGuiApplication, QTextOption
from PySide6.QtWidgets import QGridLayout, QPlainTextEdit, QWidget

from .store import Store
from .tasks.events import dog_pool
from .widgets import (SUB, WARN, Card, Check, Dialog, Field, NoteLabel, SlotRow, TextButton, ask_confirm, clear_layout, elide_label, font, hbox,
                      hint, label, measure, notice)

NOTE = ("参加的号一起登录，各自抽完再互相送卡，每个号都能拿到“当天首次赠送”多给的那次抽卡。\n"
        "\n"
        "集卡：别的号多出来的卡都送给它（它没激活过的种类留在原来的号）。\n"
        "每个账号只选一个存档，同一个账号的存档不能互送。\n"
        "只要有一个参加的存档打开了“抽取狗卡”，就全部一起做，一天一轮；单独点“只执行”会再做一轮。")


def progress(st: Any) -> str:
    """上一轮记下的进度：激活 n/总数、缺的种类、这一轮抽 / 送 / 收。"""
    if not isinstance(st, dict):
        return "还没做过"
    text = f"激活 {st.get('act', 0)}/{st.get('total', 0)}"
    missing = st.get("missing") or []
    if missing:
        text += " · 缺" + "、".join(missing) if len(missing) <= 3 else f" · 缺 {len(missing)} 种"
    return text + f" · 上次 抽{st.get('drawn', 0)} 送{st.get('gave', 0)} 收{st.get('got', 0)}"


def summary(store: Store) -> str:
    """行上的灰字：几个号参加、谁是集卡号。"""
    members = dog_pool.members_of(store.data.get("dog_pool"))
    if not members:
        return "只抽自己"
    names = {a.get("username"): store.label(a) for a in store.accounts}
    hub = [names.get(m["user"], m["user"]) for m in members if m["hub"]]
    return f"{len(members)} 个号" + (f" · 集卡：{hub[0]}" if hub else "")


class DogPoolDialog(Dialog):
    def __init__(self, master: QWidget, store: Store, export: Callable[[QWidget, str, int], None] | None = None) -> None:
        """export(这个框, 登录名, 存档)：点“导出”时调，打开集卡号的导出框。"""
        super().__init__(master, "抽取狗卡 · 多号轮转")
        self.store, self.saved, self._export = store, False, export
        head = hbox()
        head.addWidget(label("几个号一起抽，互相送卡", 9, SUB))
        head.addSpacing(6)
        head.addWidget(hint(NOTE))
        head.addStretch(1)
        self.body.addLayout(head)
        self.body.addSpacing(10)
        record, broken = dog_pool.peek_record()
        status = record.get("status") if isinstance(record.get("status"), dict) else {}
        old = {m["user"]: m for m in dog_pool.members_of(store.data.get("dog_pool"))}
        accounts = list({acc["username"]: acc for acc in reversed(store.accounts) if isinstance(acc.get("username"), str) and acc["username"]}.values())[::-1]
        wide = max([min(120, measure(font(10), store.label(acc)) + 14) for acc in accounts], default=0)
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(4)
        for col, text in enumerate(("用哪个存档参加", "集卡", "上一轮")):
            head = label(text, 9, SUB)
            head.setContentsMargins(0 if col else wide + 4, 0, 0, 0)
            grid.addWidget(head, 0, col)
        self.rows: list[dict[str, Any]] = []
        for n, acc in enumerate(accounts, 1):
            m = old.get(acc["username"])
            row: dict[str, Any] = {"user": acc["username"], "slot": m["slot"] if m else None, "status": status}
            row["pick"] = SlotRow(store.label(acc), wide, lambda slot, r=row: self._pick(r, slot))
            row["hub"] = Check(bool(m and m["hub"]), lambda r=row: self._flip_hub(r))
            row["state"] = elide_label("", 9, SUB)
            row["state"].setFixedWidth(250)
            for col, key in enumerate(("pick", "hub", "state")):
                grid.addWidget(row[key], n, col)
            self.rows.append(row)
            self._show(row)
        self.body.addLayout(grid)
        self.warn = label("", 9, WARN)
        self.body.addSpacing(8)
        self.body.addWidget(self.warn)
        codes, failed, unknown = (record.get(k) or [] for k in ("codes", "failed", "unknown"))
        parts = [broken] if broken else []
        parts += [f"有 {len(codes)} 个兑换码还没兑换完，下一轮先处理"] if codes else []
        parts += [f"{len(failed)} 个兑换码兑换失败"] if failed else []
        parts += [f"{len(unknown)} 次赠送 / 兑换结果不明，请到游戏里核对"] if unknown else []
        if parts:
            self.body.addSpacing(4)
            self.body.addWidget(label("；".join(parts) + ("（记在数据文件夹的 dog_pool.json）" if failed or unknown else ""), 9, WARN))
        self._check()
        row = self.buttons("完成", self.save)
        if export is not None:
            row.insertWidget(0, TextButton("导出狗卡", self.export, pad=0))
        self.on_return = self.save

    def edits(self) -> Any:
        return [(row["slot"], row["hub"].on) for row in self.rows]

    def export(self) -> None:
        hub = next((r for r in self.rows if r["hub"].on), None)
        if hub is None:
            notice(self, "提示", "先选一个集卡号")
            return
        if self._export is not None:
            self._export(self, hub["user"], hub["slot"])

    def _pick(self, row: dict[str, Any], slot: int) -> None:
        """点存档号：用这个存档参加（每个号只能用一个）；再点一下 = 不参加，集卡号也不当了。"""
        row["slot"] = None if row["slot"] == slot else slot
        if row["slot"] is None:
            row["hub"].set(False)
        self._show(row)
        self._check()

    def _flip_hub(self, row: dict[str, Any]) -> None:
        """集卡号只有一个，而且一定参加：还没选存档的用存档 1。"""
        on = not row["hub"].on
        for other in self.rows:
            other["hub"].set(on and other is row)
        if on and row["slot"] is None:
            row["slot"] = 1
        self._show(row)
        self._check()

    def _show(self, row: dict[str, Any]) -> None:
        slot = row["slot"]
        row["pick"].set({slot} if slot else set(), set())
        row["state"].setText(progress(row["status"].get(dog_pool.key_of(row["user"], slot))) if slot else "")

    def _check(self) -> None:
        joined = [r for r in self.rows if r["slot"]]
        text = ""
        if len(joined) == 1:
            text = "只有 1 个号参加：没有别的号可以互送，等于只抽自己"
        elif joined and not any(r["hub"].on for r in joined):
            text = "没选集卡号：多余的卡留在各号手里"
        self.warn.setText(text)
        self.warn.setVisible(bool(text))

    def save(self) -> None:
        members = [{"user": r["user"], "slot": r["slot"], "hub": r["hub"].on} for r in self.rows if r["slot"]]
        error = dog_pool.set_members(self.store.dog_pool(), members, {a.get("username"): self.store.label(a) for a in self.store.accounts})
        if error:  # 规则和命令行 dogpool set 是同一份（dog_pool.set_members）
            notice(self, "提示", error)
            return
        self.saved = True
        self.accept()


EXPORT_NOTE = ("每张卡生成一个兑换码，拿给别人在游戏里兑换。码一直有效，直到有人兑换。\n"
               "没激活的种类，游戏不让送。")


class DogExportDialog(Dialog):
    """导出集卡号的狗卡：先登录读各种卡的张数，填好每种导出几张，再生成兑换码。
    read(对话框)：后台读，读完调 show_rows；run(对话框, {种类: 张数})：后台导出，做完调 show_done。"""

    def __init__(self, master: QWidget, name: str, read: Callable[["DogExportDialog"], None],
                 run: Callable[["DogExportDialog", dict[str, int]], None]) -> None:
        super().__init__(master, f"导出狗卡 · {name}")
        self._read, self._run, self.busy, self.cancelled = read, run, False, False
        self.fields: dict[str, tuple[Field, int, str]] = {}
        head = hbox()
        head.addWidget(label("选种类和张数，生成兑换码", 9, SUB))
        head.addSpacing(6)
        head.addWidget(hint(EXPORT_NOTE))
        head.addStretch(1)
        self.body.addLayout(head)
        self.body.addSpacing(10)
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(14)
        self.grid.setVerticalSpacing(4)
        self.body.addLayout(self.grid)
        self.status = NoteLabel("正在登录读取…", width=300, terms=False)
        self.body.addSpacing(8)
        self.body.addWidget(self.status)
        row = self.buttons("导出", self.export, cancel="关闭")
        self.ok_btn = row.itemAt(row.count() - 1).widget()
        self.ok_btn.set_enabled(False)
        self.on_return = self.export
        self.busy = True
        self._read(self)

    def reject(self) -> None:
        self.cancelled = True  # 导出到一半关掉：做完手上这一张就停
        super().reject()

    def show_rows(self, rows: list[dict[str, Any]] | None, error: str = "") -> None:
        """读完：rows = export_rows 的结果；读失败 rows = None。"""
        self.busy = False
        clear_layout(self.grid)
        self.fields.clear()
        if rows is None:
            self.status.setText(f"读取失败：{error}")
            return
        for col, text in enumerate(("种类", "手里", "导出几张", "")):
            self.grid.addWidget(label(text, 9, SUB), 0, col)
        for n, r in enumerate(rows, 1):
            self.grid.addWidget(label(r["name"], 10), n, 0)
            self.grid.addWidget(label(f"{r['cards']} 张", 9, SUB), n, 1)
            if not r["active"]:
                self.grid.addWidget(label("没激活，不能导出", 9, SUB), n, 2)
                continue
            if r["ready"] <= 0:
                self.grid.addWidget(label("没有卡", 9, SUB), n, 2)
                continue
            field = Field("0", width=64, height=26, digits=4, blank="0", zero_off=True)
            self.fields[r["kind"]] = (field, r["ready"], r["name"])
            self.grid.addWidget(field, n, 2)
            self.grid.addWidget(TextButton("全部", lambda f=field, k=r["ready"]: f.set(str(k)), pad=0), n, 3)
        self.status.setText("" if self.fields else "没有能导出的卡（只有激活过、手里有卡的种类能导出）")
        self.status.setVisible(not self.fields)
        self.ok_btn.set_enabled(bool(self.fields))

    def _want(self) -> dict[str, int] | None:
        want = {}
        for kind, (field, ready, name) in self.fields.items():
            text = field.get().strip()
            n = int(text) if text.isdigit() else 0
            if n > ready:
                notice(self, "提示", f"{name}只有 {ready} 张")
                return None
            if n:
                want[kind] = n
        if not want:
            notice(self, "提示", "填一下每种导出几张")
            return None
        return want

    def export(self) -> None:
        if self.busy or not self.ok_btn.enabled or (want := self._want()) is None:
            return
        names = {k: v[2] for k, v in self.fields.items()}
        text = "、".join(f"{names[k]} {n} 张" for k, n in want.items())
        if not ask_confirm(self, "导出狗卡", f"生成 {text} 的兑换码？\n卡会从集卡号扣掉，码给别人兑换。", "导出", "取消"):
            return
        self.busy = True
        self.ok_btn.set_enabled(False)
        self.status.setText("正在登录导出…")
        self.status.setVisible(True)
        self._run(self, want)

    def show_done(self, codes: list[tuple[str, str]], error: str, rows: list[dict[str, Any]] | None, reread: str = "") -> None:
        """导出完：codes 已拿到的码（弹框显示、可复制）；error 停下的原因（做完 = ""）；rows 导出后重读的张数（读不到 = None，
        reread 写读不到的原因）。"""
        self.busy = False
        if rows is not None:
            self.show_rows(rows)
        parts = [f"导出了 {len(codes)} 个兑换码"] if codes else ["没有导出"]
        if error:
            parts.append(error)
        if reread:
            parts.append(reread)
        self.status.setText("；".join(parts))
        self.status.setVisible(True)
        if codes:
            CodesDialog(self, codes, error).run()


class CodesDialog(Dialog):
    """导出的兑换码：只读文本框（能选中复制），每行“卡名  兑换码”；“复制全部”连卡名，“只复制码”一行一个码。"""

    def __init__(self, master: QWidget | None, codes: list[tuple[str, str]], error: str = "") -> None:
        super().__init__(master, f"导出的兑换码（{len(codes)} 个）", light=False)
        self.codes = codes
        self.body.addWidget(NoteLabel("卡已经从集卡号扣掉了，关掉前先复制好。万一没复制，数据文件夹的 dog_pool.json 里也记着。", width=420, terms=False))
        if error:
            self.body.addSpacing(4)
            self.body.addWidget(label(f"中途停下：{error}", 9, WARN))
        self.body.addSpacing(8)
        self.text = QPlainTextEdit(chr(10).join(f"{name}{chr(9)}{code}" for name, code in codes))
        self.text.setReadOnly(True)
        self.text.setFont(font(10))
        self.text.setWordWrapMode(QTextOption.NoWrap)
        self.text.viewport().setAutoFillBackground(False)  # 底色由外面的卡片画
        card = Card(padx=8, pady=6)
        card.setFixedSize(420, min(360, 40 + 22 * len(codes)))
        card.box().addWidget(self.text)
        self.body.addWidget(card)
        self.tip = label("", 9, SUB)
        self.body.addSpacing(6)
        self.body.addWidget(self.tip)
        row = self.buttons("复制全部", lambda: self.copy(True), cancel="关闭", width=88)
        row.insertWidget(0, TextButton("只复制码", lambda: self.copy(False), pad=0))
        self.on_return = lambda: self.copy(True)

    def copy(self, with_name: bool) -> None:
        lines = [f"{name}{chr(9)}{code}" if with_name else code for name, code in self.codes]
        QGuiApplication.clipboard().setText(chr(10).join(lines))
        self.tip.setText(f"已复制 {len(lines)} 个" + ("（含卡名）" if with_name else ""))
