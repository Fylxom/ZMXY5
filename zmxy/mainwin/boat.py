"""时光之舟：周常页里的独立模块（能量、兑换、读取）。"""

from __future__ import annotations

import time
from typing import Any

from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from .. import core, results
from ..tasks import time_boat, time_boat_auto
from ..widgets import SUB, TEXT, WARN, Card, Field, PickLabel, RButton, Switch, ask_confirm, elide_label, hbox, label, notice, set_fg
from .pages import COUNT_WIDTH, WEEKLY_HIGH
from .parts import EnergyBar, section_head
from .running import read_error


BOAT_NOTE = ("兑换并挑战：换一批打一批，按日常页上那个任务的设置打\n"
             "次数提醒：这周该换、还没换完的，名字变红\n"
             "预估：按上次读取后过了几天估的，兑换时以游戏里的为准")
NAME_WIDTH = 80  # 名字那一列，和上面各块一样宽


def boat_words(cost: int, remain: str, fight: str) -> str:
    """一个兑换目标的灰字：“每次 1 点 · 本周还能换 4 次 · 还有 2 次没打”；没读到的（—）不写，不当成 0。"""
    parts = [f"每次 {cost} 点"]
    if remain != "—":
        parts.append(f"本周还能换 {remain} 次" if remain != "0" else "本周换完了")
    left = fight.partition("/")[0]
    if left not in ("—", "0"):
        parts.append(f"还有 {left} 次没打")
    return " · ".join(parts)


class BoatMixin:
    def _build_boat(self, page: QVBoxLayout) -> None:
        """顶部时光能量 + “读取”，每个兑换目标一行，最后是定时换哪些。"""
        page.addLayout(section_head("时光之舟", BOAT_NOTE))
        card = Card(padx=12, pady=3)
        col = card.box()
        col.addLayout(self._boat_top())
        self._boat_rows(col)
        col.addLayout(self._boat_auto())
        page.addWidget(card)
        page.addSpacing(8)

    def _boat_top(self) -> QHBoxLayout:
        top = hbox()
        name = label("时光能量")
        name.setFixedSize(NAME_WIDTH + 8, WEEKLY_HIGH)
        top.addWidget(name)
        self.boat_bar = EnergyBar()
        top.addWidget(self.boat_bar)
        top.addSpacing(10)
        self.boat_energy = label("")
        top.addWidget(self.boat_energy)
        top.addSpacing(12)
        self.exec_btns["time_boat:read"] = RButton("读取", self.boat_read, "link", height=22, size=9, width=40)
        top.addWidget(self.exec_btns["time_boat:read"])
        top.addSpacing(10)
        self.boat_status = elide_label("", 9, SUB)  # 窄了省略，不把整页撑宽
        top.addWidget(self.boat_status, 1)
        top.addSpacing(10)
        top.addWidget(label("次数提醒", 9))
        top.addSpacing(6)
        self.remind_var = Switch(bool((self.store.data.get("ui") or {}).get("remind", True)), self._toggle_remind)
        top.addWidget(self.remind_var)
        return top

    def _boat_rows(self, box: QVBoxLayout) -> None:
        """每个兑换目标一行：名字、灰字（花多少、还能换几次、还剩几次没打）、次数框（最多填到每周能换的次数，读 TimeEnergy 表）、两个按钮，和上面各块的行一样靠右。"""
        for oid, name, _cost, _remain, _fight in time_boat.board({})["rows"]:
            line = QWidget()
            line.setFixedHeight(WEEKLY_HIGH)
            row = hbox(line, spacing=8)
            self.boat_names[oid] = label(name)
            self.boat_names[oid].setFixedWidth(NAME_WIDTH)
            row.addWidget(self.boat_names[oid])
            self.boat_says[oid] = elide_label("", 9, SUB)
            row.addWidget(self.boat_says[oid], 1)
            row.addWidget(label("×", 9, SUB))
            self.boat_vars[oid] = Field("1", width=COUNT_WIDTH, height=22, on_change=lambda o=oid: self.save_boat_count(o), most=time_boat.offer(oid)["weekly"], blank="1", zero_off=True)
            row.addWidget(self.boat_vars[oid])
            for key, text, wide, fight in ((f"time_boat:{oid}", "兑换", 40, False), (f"time_boat:{oid}:fight", "兑换并挑战", 78, True)):
                self.exec_btns[key] = RButton(text, lambda o=oid, n=name, f=fight: self.boat_exchange(o, n, f), "link", height=22, size=9, width=wide)
                row.addWidget(self.exec_btns[key])
            box.addWidget(line)

    def _boat_auto(self) -> QHBoxLayout:
        """定时页“时光之舟”到点时这个存档换哪些：点摘要去选。"""
        row = hbox()
        name = label("定时兑换")
        name.setFixedSize(NAME_WIDTH + 8, WEEKLY_HIGH)
        row.addWidget(name)
        self.boat_auto = PickLabel(lambda: self.choose(self.specs[time_boat_auto.ID]))
        row.addWidget(self.boat_auto, 1)
        return row

    def _show_boat_auto(self, sv: dict) -> None:
        self.boat_auto.setText(time_boat_auto.summary(sv.get("options") or {}) if self.current is not None else "")

    def _toggle_remind(self) -> None:
        self._save_ui()
        self.refresh_boat()

    def refresh_boat(self) -> None:
        """按当前账号/存档的快照（上次读取或兑换时存的）重画时光之舟模块。"""
        acc = self._acc()
        sv = self.store.save_view(acc, self.slot) if acc else {}
        data = time_boat.board(sv)
        self._show_boat_energy(data, sv)
        self.boat_status.setText(time.strftime("%m-%d %H:%M 读取", time.localtime(data["at"])) if data["at"] else "还没读取" if acc else "")
        for oid, _name, cost, remain, fight in data["rows"]:
            self.boat_says[oid].setText(boat_words(cost, remain, fight))
        from .. import online, servertime
        due = time_boat.urgent(sv, servertime.now(), online.known_growth_week(servertime.now())) if acc and self.remind_var.get() else set()
        for oid, lbl in self.boat_names.items():  # “次数提醒”开着：本周兑换次数该用了还没用完的目标名变红
            set_fg(lbl, WARN if oid in due else TEXT)
        self._load_boat_counts(sv)
        self._show_boat_auto(sv)

    def _show_boat_energy(self, data: dict[str, Any], sv: dict) -> None:
        now, top = data["energy"], data["max"]
        known = now is not None and bool(top)
        from .. import servertime
        guess = time_boat.estimate(sv, servertime.now()) if known else None  # 读取之后过了几天：按每天补充的点数估一个现在的值
        self.boat_bar.set(now / top if known and now > 0 else None, guess / top if guess else None)
        self.boat_energy.setText((f"{now} / {top}" + (f"（预估 {guess}）" if guess is not None and guess != now else "")) if known else "")

    def _load_boat_counts(self, sv: dict) -> None:
        counts = sv.get("options", {}).get(time_boat.ID, {}).get("counts", {})
        self._loading_counts = True
        for oid, var in self.boat_vars.items():
            var.set(str(counts.get(str(oid), 1) or 0))
        self._loading_counts = False

    def _boat_count(self, oid: int) -> int:
        """次数框里的数；正在改、暂时空着 = 0。"""
        return int(self.boat_vars[oid].get() or 0)

    def save_boat_count(self, oid: int) -> None:
        if self.current is None or self._loading_counts:
            return
        cfg = self.store.save_cfg(self._acc(), self.slot)
        cfg.setdefault("options", {}).setdefault(time_boat.ID, {}).setdefault("counts", {})[str(oid)] = self._boat_count(oid)
        self.store.save()
        self._show_boat_auto(cfg)  # 定时每周最多换几次也看这个框

    def boat_exchange(self, oid: int, name: str, fight: bool = False) -> None:
        """某一行的“兑换”：只对当前账号的当前存档，用这一行的次数兑换这一个目标。
        fight = “兑换并挑战”：换一批打一批（对应任务按它自己在日常页的设置打），直到兑换够这一行的次数。"""
        if not self._require_account():
            return
        n = self._boat_count(oid)
        if not n:
            notice(self, "提示", f"请先在「{name}」这一行填兑换次数（1–{time_boat.offer(oid)['weekly']}）")
            return
        cfg = self.store.save_cfg(self._acc(), self.slot)
        crystal = self._ask_crystal(cfg, oid, name, n)
        if crystal is None:
            return
        cfg.setdefault("options", {}).setdefault(time_boat.ID, {}).update(levels=[oid], times=n, crystal=crystal, fight=fight)
        self.store.save()
        tail = f"，并按「{self._title(time_boat.FIGHT[oid])}」的设置把兑换来的次数打掉" if fight else ""
        self.start(only=time_boat.ID, here=True, stay=not fight,  # 只兑换留在周常页，兑换并挑战跳到日志；用水晶时已在上面的确认框里确认过，不再弹第二个
                   what="" if crystal else f"时光之舟：用时光能量兑换「{name}」挑战次数 ×{n}{tail}")

    def _ask_crystal(self, cfg: dict[str, Any], oid: int, name: str, n: int) -> bool | None:
        """按上次读取的快照看能量够不够（任务里仍以服务器实时数据为准）。够 = False；不够就问要不要用时光水晶：用 = True，取消 = None。"""
        snap = time_boat.board(cfg)
        row = next((r for r in snap["rows"] if r[0] == oid), None)
        if row is None or snap["energy"] is None:
            return False
        remain = int(row[3]) if row[3].isdigit() else n
        need, have = min(n, remain) * row[2], int(snap["energy"])
        if have >= need:
            return False
        if ask_confirm(self, "时光能量不足",
                       f"「{name}」兑换 ×{min(n, remain)} 需要 {need} 点时光能量，当前只有 {have} 点。\n\n"
                       f"是否使用时光水晶补足缺少的 {need - have} 点？", "兑换", "取消"):
            return True
        return None

    def boat_read(self) -> None:
        """“读取”：登录当前存档，只读角色信息，更新时光能量和各目标的次数（不兑换）。"""
        target = self._read_target()
        if target is None:
            return
        acc, slot, account = target
        self.boat_status.setText("正在登录并读取…")

        def work() -> None:
            try:
                self.events.put(("boat", (acc, slot, time_boat.profile(core.read_info(account)))))
            except Exception as exc:
                self.events.put(("boat", (acc, slot, read_error(exc))))

        self._spawn(work, {acc.get("username", "")})

    def _on_boat(self, data: tuple) -> None:  # 时光之舟“读取”的结果：dict = 快照，str = 错误说明
        acc, slot, value = data
        if isinstance(value, dict):
            self._store_profile(self.store.save_cfg(acc, slot), value)
            self.store.save()
        self.refresh_boat()
        if not isinstance(value, dict):
            self.boat_status.setText(f"读取失败：{value}")
        self._ctl_boat_read(acc, slot, value)  # 命令行 boat 可能在等

    def _store_profile(self, cfg: dict[str, Any], updates: dict[str, Any]) -> None:
        """先把存着的本周依据并进新读到的，再换掉显示用的快照。"""
        results.merge_profile(cfg, updates)
