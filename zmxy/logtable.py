"""日志表（自绘，只画看得见的行）：一条一行，外面一句话；点一下在原位展开，再点收起。

一行里从左到右：几点、账号、任务、圆点、一句话（没做完的前面有状态字）、浅色的收获。拆成“外面”和“里面”在 logtext。
"""

from __future__ import annotations

import math
import time
from typing import Any, Callable, Iterable

from PySide6.QtCore import QEvent, QPoint, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPixmap, QRegion, QTextBlockFormat, QTextCharFormat, QTextCursor, QTextOption
from PySide6.QtWidgets import QAbstractScrollArea, QFrame, QTextEdit, QWidget

from . import core, logtext
from .logtext import NOTES, PROBLEMS, Row
from .taskdef import STATUS_LABEL
from .widgets import ACCENT, BG, CARD, CAUTION, RED, STATUS_COLOR, SUB, TEXT, PopupMenu, Steady, TextButton, Unroll, fit, font, measure, rounded, turning_arrow, vbox

DAY = "day"  # 历史里的日期行：("", "", "", DAY, "12月23日 今天")
PALE = "#8E8E93"  # 跳过的行：整行淡下去
LINK = "查看资料"  # 带着资料的行（UID 查询）右边的蓝字：点它重新打开资料窗口
WORD_COLOR = {"progress": ACCENT, "blocked": CAUTION, "paused": CAUTION, "todo": CAUTION, "error": RED, "uncertain": RED}


class _Body(QAbstractScrollArea):
    """表格的行区：滚动条用 Qt 的（内容没超出时自己藏起来），画和点击都交给 LogTable。"""

    def __init__(self, table: "LogTable") -> None:
        super().__init__()
        self.table, self.steady = table, Steady()
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.ClickFocus)  # 拿到焦点后 Ctrl+C 才会送到这里
        self.viewport().setMouseTracking(True)
        bar = self.verticalScrollBar()
        bar.setSingleStep(table.rh // 2)
        bar.actionTriggered.connect(lambda _: setattr(table, "following", bar.sliderPosition() >= bar.maximum()))  # 拖滚动条、翻页键（这时 value 还没变）
        bar.valueChanged.connect(lambda _: table._place_fold())

    def resizeEvent(self, e: Any) -> None:
        self.table._refill()  # 宽度变了，外面放得下多少也变
        self.table._resize()
        self.table._follow()

    def paintEvent(self, e: Any) -> None:
        self.table._paint(QPainter(self.viewport()))

    def wheelEvent(self, e: Any) -> None:
        bar = self.verticalScrollBar()
        bar.setValue(bar.value() + (-1 if e.angleDelta().y() > 0 else 1) * self.table.rh)
        self.table.following = bar.value() >= bar.maximum()

    def mousePressEvent(self, e: Any) -> None:
        if e.button() == Qt.LeftButton:
            if self.steady.real(e):
                self.table._click(e.position().y(), e.position().x())
        elif e.button() == Qt.RightButton:
            self.table._popup(e.position().y(), e.globalPosition().toPoint())

    def mouseDoubleClickEvent(self, e: Any) -> None:
        """半秒里点第二下，Qt 当成双击送到这里：和单击一样算（之前直接丢掉，打开后马上关关不掉）。"""
        self.mousePressEvent(e)

    def mouseMoveEvent(self, e: Any) -> None:
        self.table._point(self.table._at(e.position().y())[0])
        over = self.table._link_at(e.position().x(), e.position().y()) is not None
        self.viewport().setCursor(Qt.PointingHandCursor if over else Qt.ArrowCursor)

    def viewportEvent(self, e: Any) -> bool:
        if e.type() == QEvent.Leave:
            self.table._point(None)
        return super().viewportEvent(e)

    def keyPressEvent(self, e: Any) -> None:
        if e.key() == Qt.Key_C and e.modifiers() & Qt.ControlModifier:
            self.table.copy_row()
        else:
            super().keyPressEvent(e)


class _Fold(QTextEdit):
    """展开的一行下面的内容：左边灰色小标题，右边文字。可以划选、Ctrl+C 复制；太长时自己滚动。只放纯文字，不认 HTML。"""

    NAME, STAMP = 52, 66  # 小标题、过程里几点几分各占多宽
    STEPS = 500  # 过程最多显示最近这么多条，更早的点“复制”拿得到

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        self.setAcceptRichText(False)
        self.setFrameShape(QFrame.NoFrame)
        self.setFont(font(10))
        self.document().setDocumentMargin(0)
        self.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.count = 0  # 已经写了几条过程
        self.laid = (0, -1, 0)  # 上次排成多宽、那时的内容版本、排出来多高
        menu = PopupMenu(self)
        menu.add_command("复制", self.copy)
        menu.add_command("全选", self.selectAll)
        self.customContextMenuRequested.connect(lambda pos: menu.popup(self.mapToGlobal(pos)))

    def _block(self, name: str, text: str, stamp: str = "") -> None:
        cur = QTextCursor(self.document())
        cur.movePosition(QTextCursor.End)
        left = self.NAME + (self.STAMP if stamp else 0)
        shape = QTextBlockFormat()
        shape.setLeftMargin(left)
        shape.setTextIndent(-left)  # 折行的文字和第一行对齐
        shape.setTabPositions([QTextOption.Tab(x, QTextOption.LeftTab) for x in (self.NAME, left)])
        shape.setTopMargin(7 if name and not self.document().isEmpty() else 2)
        if self.document().isEmpty():
            cur.setBlockFormat(shape)
        else:
            cur.insertBlock(shape)

        def write(said: str, color: str, size: int) -> None:
            look = QTextCharFormat()
            look.setFont(font(size))
            look.setForeground(QColor(color))
            cur.insertText(said, look)
        write(name + "\t", SUB, 9)
        if stamp:
            write(stamp + "\t", SUB, 9)
        write(text, TEXT, 10)

    def fill(self, parts: Iterable[tuple[str, str]], steps: list[tuple[str, str]]) -> None:
        self.clear()
        self.laid = (0, -1, 0)
        for name, text in parts:
            for n, line in enumerate(text.split("\n")):
                self._block("" if n else name, line)
        self.count = 0
        if early := len(steps) - self.STEPS:
            if early > 0:
                self._block("过程", f"前面还有 {early} 条，点“复制”可以拿到全部")
                self.count = early
        for step in steps[self.count:]:
            self.step(step, first=self.count == 0)

    def step(self, step: tuple[str, str], first: bool = False) -> None:
        self._block("过程" if first else "", " ".join(step[1].split()), step[0])
        self.count += 1

    def tall(self, width: int, most: int) -> int:
        """排成这么宽要多高。只在内容或宽度变了时重排（几百条过程排一次要几十毫秒）；已经超过 most 的，后面再加几条也不用重算。"""
        now = (width, self.document().revision())
        if self.laid[:2] != now and not (self.laid[0] == width and self.laid[2] >= most and self.count):
            self.document().setTextWidth(width)
            self.laid = (*now, math.ceil(self.document().size().height()))
        return self.laid[2]


class _Hole(QWidget):
    """展开的内容露出来的那一块：里面照全高排好，收放途中下半截被裁掉。"""

    def __init__(self, table: "LogTable") -> None:
        super().__init__(table.cv.viewport())
        self.table = table
        self.hide()

    def enterEvent(self, e: Any) -> None:
        self.table._point(self.table.sel)


class LogTable(QWidget):
    """日志表。行 = (时间, 账号, 任务, 状态key, 详情)。live=False：看落盘的历史，系统行不分账号全显示。"""

    MOST = {1: 190, 2: 170}  # 账号、任务两列按最长的名字变宽（_widen），最宽到多少，再长就省略
    PINNED = ("竞技场", "斗宠大会", "日常任务", "限时任务")  # 没做完（进行中）时始终排在表格最底部，彼此按这个顺序；做完后落在当时的最后一行

    def __init__(self, empty: str = "还没有日志", live: bool = True) -> None:
        super().__init__()
        self.empty, self.is_live = empty, live
        self.rows: list[Row] = []
        self.done: dict[tuple[str, str], tuple[int, str]] = {}  # (账号, 任务) -> 最终结果那一行的（下标, 详情）；收尾的结果并入同一行
        self.live: dict[tuple[str, str], int] = {}  # (账号, 任务) -> 进行中那一行的下标
        self.trails: list[list[tuple[str, str, str]]] = []  # 与 rows 平行：这一行（任务的这一次执行）的全部 (时间, 状态, 详情)，不被原地更新覆盖
        self.said: dict[int, str] = {}  # 进行中的行最近一句看得懂的进度：后来的进度全是技术内容时接着显示它
        self.papers: dict[int, Any] = {}  # 带着资料的行：下标 -> 资料，点“查看资料”交给 on_open；关了程序就没有了
        self.on_open: Callable[[Any], None] | None = None
        self.order: list[int] = []  # 与 rows 平行的排序号（越大越靠后）；固定在底部的行做完时重新取号
        self.sel: int | None = None  # 展开的那一行（rows 里的绝对下标）
        self.hover: int | None = None
        self.filter: str | None = None  # 只看某个账号（系统行始终显示，数据更新除外）；None = 全部
        self.bad = False  # 只看有问题的
        self._view: list[int] = []  # 当前可见行（rows 的下标），见 view
        self._stale = False  # 可见行要重排（下次用到 view 时才排，一批消息只排一次）
        self._next = 0  # 下一个排序号
        self.following = True  # 停在最底部：来了新记录跟着滚。用户往上翻了就不跟，翻回底部再跟
        self.on_accounts: Callable[[list[str]], None] | None = None  # 出现新账号名时通知筛选框
        self.accounts: list[str] = []
        self.everywhere: set[int] = set()  # 属于部分账号、但“全部账号”页也要显示的系统行（rows 下标）：第一个账号开始、最后一个结束
        self.rh = 34
        self.f = font(10)
        self.widths = [50, 40, 60]
        self.xs: list[int] = []
        self._place_cols()
        self.cv = _Body(self)
        self.tall = 0  # 展开的那一行下面多出来的高度（正在动的时候是现在露出来的）
        self.full = 0  # 全放开有多高
        self.t = 1.0  # 这次展开 / 收起走到几成
        self.low = 0  # 从多高开始放的（正在收的时候又点开：接着现在的高度）
        self.shut: dict[int, tuple[int, float, QPixmap]] = {}  # 正在收的行 → (开始收时多高, 那时露出几成, 内容的截图)；真控件已经给新展开的那一行用了
        self.hole = _Hole(self)
        self.fold = _Fold(self.hole)
        self.copy_btn = TextButton("复制", self.copy_row)
        self.copy_btn.setParent(self.hole)
        self.unroll = Unroll(self.cv, self._lay, self.shut.clear)
        vbox(self).addWidget(self.cv, 1)
        self.menu = PopupMenu(self)
        self.menu.add_command("复制这一条", self.copy_row)
        self.menu.add_separator()
        self.menu.add_command("复制全部", self.copy_all)

    def _place_cols(self) -> None:
        self.xs = [12 + sum(self.widths[:i]) for i in range(4)]

    def _widen(self, row: Row) -> None:
        """账号、任务两列放得下最长的名字：只变宽不变窄，看着不会来回跳（换筛选时重新量）。"""
        for col, text in ((1, self.shown_name(row[1])), (2, "" if row[2] in NOTES else row[2])):
            need = min(self.MOST[col], measure(self.f, text) + 20)
            if text and need > self.widths[col] and not (col == 1 and self.JOIN in text):
                self.widths[col] = need
                self._place_cols()

    # ---- 一行里写什么
    def _digest(self, i: int) -> logtext.Digest:
        d = logtext.of(self.rows[i])
        return d if d.brief or self.rows[i][3] != core.PROGRESS else logtext.Digest(self.said.get(i, ""))

    def _message(self, i: int) -> tuple[str, str, bool, bool]:
        """(一句话, 收获) 按现在的宽度省略后的样子，和这两段是不是没显示全。"""
        d, word = self._digest(i), logtext.word(self.rows[i])
        room = self.cv.viewport().width() - 34 - self._text_x(i) - (measure(self.f, word) + 8 if word else 0)
        room -= measure(self.f, LINK) + 14 if i in self.papers else 0
        brief = " ".join(d.brief.split())
        shown = fit(self.f, brief, room)
        left = room - measure(self.f, shown) - 14
        gains = fit(self.f, d.gains, left) if shown == brief and left > 70 else ""
        return shown, gains, shown != brief, gains != d.gains

    def _text_x(self, i: int) -> int:
        """那句话（圆点后面）从哪里开始。说明行没有任务名、没事的也没有圆点。"""
        acc, task, status = self.rows[i][1:4]
        if task in NOTES:
            return self.xs[2 if self.shown_name(acc) else 1] + (15 if status in PROBLEMS else 0)
        return self.xs[3] + 15

    def steps(self, i: int) -> list[tuple[str, str]]:
        return [(stamp, logtext.unnamed(self.rows[i][2], text)) for stamp, status, text in self.trails[i] if status == core.PROGRESS]

    def _inside(self, i: int) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        """展开后的内容：(各段, 过程)。外面写全的、过程里写了的不再重复；都没有 = 没有更多可看的。"""
        steps, (_brief, _gains, brief_cut, gains_cut) = self.steps(i), self._message(i)
        d, going = self._digest(i), self.rows[i][3] == core.PROGRESS
        if going:
            return [], steps if len(steps) > 1 or brief_cut or not d.brief else []
        inside = dict(d.parts)
        first = "说明" if self.rows[i][2] in NOTES else "结果"
        if brief_cut:
            inside = {first: "\n".join(filter(None, (d.brief, inside.get(first)))), **{k: v for k, v in inside.items() if k != first}}
        if gains_cut and "获得" not in inside:
            inside = {k: v for k, v in (("结果", inside.get("结果")), ("获得", d.gains), *inside.items()) if v}
        parts = logtext.fresh(inside.items(), steps)
        if not parts and not brief_cut and all(" ".join(text.split()) in d.brief for _stamp, text in steps):
            return [], []
        return parts, steps

    # ---- 复制
    def _line(self, row: Row) -> str:
        stamp, acc, task, status, detail = row
        return detail if status == DAY else "\t".join((stamp, self.shown_name(acc), task, STATUS_LABEL.get(status, status), " ".join(detail.split())))

    @staticmethod
    def _copy(text: str) -> None:
        if text:
            QGuiApplication.clipboard().setText(text)

    def full_text(self, i: int) -> str:
        """这一条的全部内容：外面那句、展开的各段、过程，每条过程一行。"""
        parts, steps = () if self.rows[i][3] == core.PROGRESS else self._digest(i).parts, self.steps(i)
        return "\n".join([logtext.say(self.rows[i]), *logtext.unfold([*logtext.fresh(parts, steps), *logtext.process(steps)])])

    def copy_row(self) -> None:
        if self.sel is not None:
            self._copy(self.full_text(self.sel))

    def copy_all(self) -> None:
        self._copy("\n".join(self._line(self.rows[i]) for i in self.view))

    def _popup(self, y: float, at: Any) -> None:  # 右键：先展开指针下的行，再弹菜单
        self.cv.setFocus()
        i, _ = self._at(y)
        if i is not None and i != self.sel:
            self.select(i)
        self.menu.entryconfigure(0, "normal" if i is not None else "disabled")
        self.menu.entryconfigure(2, "normal" if self.view else "disabled")
        self.menu.popup(at)

    # ---- 展开的一行
    def _refill(self) -> None:
        """按现在的宽度和内容重写展开的部分。进行中的行只在后面接上新的过程。"""
        if self.sel is None:
            return
        parts, steps = self._inside(self.sel)
        going = self.rows[self.sel][3] == core.PROGRESS
        bar = self.fold.verticalScrollBar()
        bottom = bar.value() >= bar.maximum() - 2
        if going and 0 < self.fold.count <= len(steps):
            for step in steps[self.fold.count:]:
                self.fold.step(step)
        else:
            self.fold.resize(self._fold_box()[1], self.fold.height())  # 先定好宽度再写，不然按窄的排一遍又重排
            self.fold.fill(parts, steps)
        self._resize()
        bar.setValue(bar.maximum() if going and bottom else bar.value() if going else 0)

    def _fold_box(self) -> tuple[int, int]:
        """展开的文字从哪开始、多宽（右边留给“复制”）。"""
        return self.xs[1], max(60, self.cv.viewport().width() - self.xs[1] - 62)

    def _place_fold(self) -> None:
        on = self.sel is not None and self.tall > 0
        if on:
            x, width = self._fold_box()
            w = self.cv.viewport().width()
            self.hole.setGeometry(0, self._row_top(self.sel) + self.rh - self.cv.verticalScrollBar().value(), w, self.tall)
            self.fold.setGeometry(x, 2, width, max(self.full, self.tall) - 14)
            self.copy_btn.move(w - self.copy_btn.width() - 10, 0)
        self.hole.setVisible(on)

    def _gaps(self) -> dict[int, int]:
        """第几个可见行 → 它下面多出来多高：展开的一行，和正在收的。从上到下。"""
        view = self.view
        found = {view.index(i): round(high * (1 - self.t)) for i, (high, _part, _pic) in self.shut.items() if i in view}
        if self.tall:
            found[view.index(self.sel)] = self.tall
        return dict(sorted(found.items()))

    def _top(self, pos: int) -> int:
        """第 pos 个可见行的上边。"""
        return pos * self.rh + sum(high for at, high in self._gaps().items() if at < pos)

    def _row_top(self, i: int) -> int:
        return self._top(self.view.index(i))

    # ---- 画
    def _resize(self) -> None:
        """滚动范围跟上行数（新增行后要先设好，才能滚到底）。"""
        bar, h = self.cv.verticalScrollBar(), self.cv.viewport().height()
        view, most = self.view, max(120, h - self.rh - 40)
        here = self.sel is not None and self.sel in view
        self.full = min(self.fold.tall(self._fold_box()[1], most), most) + 14 if here and not self.fold.document().isEmpty() else 0
        self.tall = round(self.low + (self.full - self.low) * self.t) if here else 0
        bar.setPageStep(h)
        bar.setRange(0, max(0, self._top(len(view)) - h))
        self._place_fold()

    def _bottom(self) -> None:
        bar = self.cv.verticalScrollBar()
        bar.setValue(bar.maximum())
        self.following = True

    def _follow(self) -> None:
        """跟到最底部。用户往上翻着看、或展开了一行在看时不动。"""
        if self.following and self.sel is None:
            self._bottom()

    def redraw(self) -> None:
        """排一次重画：一批进度消息、连续滚动都只画一次（Qt 自己合并），而且只画看得见的那几行。"""
        self._resize()
        self.cv.viewport().update()

    def _lay(self, t: float) -> None:
        """收放走到几成（0–1）。"""
        self.t = t
        self.redraw()

    def _paint(self, p: QPainter) -> None:
        port = self.cv.viewport()
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(port.rect(), QColor(BG))
        p.setFont(self.f)
        view, scroll, w, h, rh, gaps = self.view, self.cv.verticalScrollBar().value(), port.width(), port.height(), self.rh, self._gaps()
        if not view:
            p.setPen(QColor("#B8B8BD"))
            p.drawText(port.rect(), Qt.AlignCenter, "没有有问题的记录" if self.bad and self.rows else self.empty)
            return
        for pos in range(max(0, (scroll - sum(gaps.values())) // rh), min(len(view), (scroll + h) // rh + 1)):
            y, extra = pos * rh + sum(high for at, high in gaps.items() if at < pos) - scroll, gaps.get(pos, 0)
            if y + rh + extra > 0 and y < h:
                self._draw_row(p, y, view[pos], w, extra)

    def _draw_row(self, p: QPainter, y: int, i: int, w: int, extra: int) -> None:
        """extra：下面展开的部分现在露出多高（字由 _Fold 自己画；正在收的画截图，越收越淡）。"""
        stamp, acc, task, status, detail = self.rows[i]
        rh, xs, note, pale = self.rh, self.xs, task in NOTES, status == "skipped"

        def text(x: int, room: int, s: str, color: str) -> None:
            p.setPen(QColor(color))
            p.drawText(QRectF(x, y, max(1, room), rh), Qt.AlignLeft | Qt.AlignVCenter, fit(self.f, s, room))
        if status == DAY:
            p.setFont(font(9))
            text(xs[0], w, detail, SUB)
            p.setFont(self.f)
            return
        part = self._part(i)
        for on, color, deep in ((i == self.hover, "#FAFAFB", 1.0), (i == self.sel or i in self.shut, CARD, 1.0 if i == self.sel else part)):
            if on:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(color))
                p.setOpacity(deep)
                rounded(p, QRectF(0, y + 1, w, rh - 2 + extra), 10)
        if i in self.shut and extra:
            p.save()
            p.setClipRect(0, y + rh, w, extra)
            p.drawPixmap(0, y + rh, self.shut[i][2])
            p.restore()
        p.setOpacity(1.0)
        main = PALE if pale else SUB if note else TEXT
        text(xs[0], xs[1] - xs[0], stamp[:5], PALE if pale else SUB)
        text(xs[1], xs[2] - xs[1] - 10, self.shown_name(acc), main)
        if not note:
            text(xs[2], xs[3] - xs[2] - 10, task, main)
        x = self._text_x(i)
        if not note or status in PROBLEMS:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(STATUS_COLOR.get(status, SUB)))
            p.drawEllipse(QRectF(x - 15, y + rh / 2 - 4, 8, 8))
        word = logtext.word(self.rows[i])
        brief, gains, *_cut = self._message(i)
        if word:
            text(x, w, word, WORD_COLOR.get(status, PALE))
            x += measure(self.f, word) + 8
        text(x, w, brief, main if status not in PROBLEMS else TEXT)
        if gains:
            text(x + measure(self.f, brief) + 14 if brief else x, w, gains, PALE if pale else SUB)
        if i in self.papers:
            text(self._link_x(), w, LINK, ACCENT)
        if any(self._inside(i)):  # 点开还有内容才画箭头
            turning_arrow(p, w - 17, y + rh / 2, part, SUB if i == self.sel else "#C2C2C7")

    def _part(self, i: int) -> float:
        """这一行展开了几成。"""
        if i == self.sel:
            return self.tall / self.full if self.full else self.t
        return self.shut[i][1] * (1 - self.t) if i in self.shut else 0.0

    def _at(self, y: float) -> tuple[int | None, bool]:
        """行区里的纵坐标 -> (rows 下标, 是不是点在展开的内容里)；空白处、日期行 = None。"""
        y += self.cv.verticalScrollBar().value()
        view = self.view
        for at, high in self._gaps().items():
            top = (at + 1) * self.rh
            if y < top:
                break
            if y < top + high:
                return view[at], True
            y -= high
        pos = int(y // self.rh)
        i = view[pos] if 0 <= pos < len(view) else None
        return (None, False) if i is None or self.rows[i][3] == DAY else (i, False)

    def _point(self, i: int | None) -> None:
        if i != self.hover:
            self.hover = i
            self.cv.viewport().update()

    def _link_x(self) -> int:
        """“查看资料”从哪里开始（右边留给小箭头）。"""
        return self.cv.viewport().width() - 34 - measure(self.f, LINK)

    def _link_at(self, x: float, y: float) -> int | None:
        """指针是不是在某一行的“查看资料”上：是就返回那一行。"""
        i, inside = self._at(y)
        return i if i in self.papers and not inside and 0 <= x - self._link_x() + 6 <= measure(self.f, LINK) + 12 else None

    def _click(self, y: float, x: float = 0) -> None:
        link = self._link_at(x, y)
        if link is not None:
            if self.on_open:
                self.on_open(self.papers[link])
            return
        i, inside = self._at(y)
        if not inside:
            self.select(i if i != self.sel else None)

    def select(self, i: int | None) -> None:
        """展开这一行（一次只展开一行）；None = 收起。上一条收、这一条放一起动，点的那一行不从鼠标底下跳走，下半截露在外面就往上滚到看得全。"""
        row = i if i is not None else self.sel
        moves = i != self.sel and row in self.view  # 换筛选后重新展开的、已经不在表里的：直接到位
        shut = {j: (round(high * (1 - self.t)), part * (1 - self.t), pic) for j, (high, part, pic) in self.shut.items() if self.t < 1} if moves else {}
        if moves and self.tall:
            shut[self.sel] = (self.tall, self._part(self.sel), self._picture())
        self.unroll.glide.stop()
        self.low, self.t = shut.pop(i)[0] if i in shut else 0, 0.0 if moves else 1.0
        self.shut.clear()
        self.shut.update(shut)
        self.sel = i
        self.fold.clear()
        self.fold.count = 0
        self._refill()
        self.redraw()
        if moves:
            self.unroll.run(lambda: self._row_top(row), lambda: self.rh + self.tall, bottom=i is None and self.following)
        else:
            self._follow()

    def _picture(self) -> QPixmap:
        """展开的内容现在的样子（底色透明）。"""
        ratio = self.hole.devicePixelRatioF()
        pic = QPixmap(round(self.hole.width() * ratio), round(self.hole.height() * ratio))
        pic.setDevicePixelRatio(ratio)
        pic.fill(Qt.transparent)
        self.hole.render(pic, QPoint(), QRegion(), QWidget.DrawChildren)
        return pic

    SEP = " · "  # 账号名 · 存档 n

    @classmethod
    def base(cls, acc: str) -> str:  # 日志里的名字 -> 账号（去掉存档部分）
        return acc.split(cls.SEP)[0]

    JOIN = "、"  # 系统行（执行开始、结束）属于几个账号时：账号1、账号9

    @classmethod
    def owners(cls, acc: str) -> list[str]:  # 这一行属于哪些账号；“—”、空 = 不属于哪个账号
        return [] if acc in ("", "—") else cls.base(acc).split(cls.JOIN)

    def shown_name(self, acc: str) -> str:
        """账号列写什么：只看单个账号时只写“存档 n”，整个账号的（系统行）不写。"""
        if acc == "—" or self.filter is None or self.filter not in self.owners(acc):
            return "" if acc == "—" else acc
        return acc.split(self.SEP, 1)[1] if self.base(acc) == self.filter and self.SEP in acc else ""

    def _shown(self, i: int) -> bool:
        row = self.rows[i]
        if row[3] == DAY:
            return True
        if self.bad and row[3] not in PROBLEMS:
            return False
        if row[2] == "数据更新":
            return self.filter is None
        if self.filter is None:  # 全部账号：中途某个账号自己的开始、结束不显示（到它的账号下看），整体的第一个开始、最后一个结束显示
            return not self.is_live or row[2] != "系统" or not self.owners(row[1]) or i in self.everywhere
        return row[1] in ("", "—") or self.filter in self.owners(row[1])

    def _pinned(self) -> dict[int, int]:  # 没做完的固定行：下标 -> 固定行内的先后
        return {i: self.PINNED.index(key[1]) for key, i in self.live.items() if key[1] in self.PINNED}

    @property
    def view(self) -> list[int]:
        """可见行按（是否没做完的固定行，排序号）排：竞技场/斗宠没做完时在最底部。"""
        if self._stale:
            self._stale = False
            pinned = self._pinned()
            view = sorted((i for i in range(len(self.rows)) if self._shown(i)), key=lambda i: (i in pinned, pinned.get(i, 0), self.order[i]))
            self._view = [i for i, after in zip(view, [*view[1:], None])  # 这一天一条都没有：日期行也不要
                          if self.rows[i][3] != DAY or after is not None and self.rows[after][3] != DAY]
        return self._view

    def _rebuild_view(self) -> None:
        self.unroll.glide.finish()  # 行的位置要变：正在收放的先到位
        self._stale = True

    def set_filter(self, acc: str | None, bad: bool | None = None) -> None:
        """只看哪个账号（None = 全部）、是不是只看有问题的（None = 不变）。"""
        self.filter = acc
        self.bad = self.bad if bad is None else bad
        self._rebuild_view()
        self.widths[1:] = [40, 60]
        self._place_cols()
        for i in self.view:
            self._widen(self.rows[i])
        self.select(self.sel if self.sel in self.view else None)
        self._bottom()

    def add(self, row: Row, everywhere: bool = False) -> None:
        """everywhere：属于部分账号的系统行在“全部账号”页也显示。"""
        self._append(row, everywhere)
        i = len(self.rows) - 1
        if not self._stale and self._shown(i):  # 新行排序号最大，只会落在末尾那几个固定行前面（自己也是固定行：排在比它靠后的那几项前面），不用整张重排
            pinned = self._pinned()
            rank = pinned.get(i, -1)
            self._view.insert(len(self._view) - sum(r > rank and self._shown(j) for j, r in pinned.items()), i)
        self.redraw()
        self._follow()

    def _append(self, row: Row, everywhere: bool = False) -> None:
        new = [n for n in self.owners(row[1]) if n not in self.accounts]
        if new:
            self.accounts.extend(new)
            if self.on_accounts:
                self.on_accounts(self.accounts)
        self.rows.append(row)
        self._widen(row)
        if everywhere:
            self.everywhere.add(len(self.rows) - 1)
        self.trails.append([])
        self.order.append(self._next)
        self._next += 1

    def fill(self, rows: Iterable[Row]) -> None:
        """换成这些行（历史）：一次排好、只画一次。"""
        self.clear()
        for row in rows:
            self._append(row)
        self._rebuild_view()
        self.redraw()
        self._bottom()

    def adopt(self, old: "LogTable") -> None:
        """接过另一张表的全部记录（换数据表重建窗口时）。"""
        for i, row in enumerate(old.rows):
            self.add(row, i in old.everywhere)
            self.trails[-1] = old.trails[i]
            if i in old.papers:
                self.papers[len(self.rows) - 1] = old.papers[i]

    def put(self, acc: str, task: str, status: str, detail: str, paper: Any = None) -> str:
        """写入一条记录。同一账号的同一任务只占一行：进行中的行原地更新，结束时原地变成最终结果。返回这次新增的那段话。
        paper：这一条带着的资料，行上多一个“查看资料”。"""
        row = (time.strftime("%H:%M:%S"), acc, task, status, detail)
        key = (acc, task)
        done = self.done.get(key)
        merged = self._merges(key, status, detail)
        shown = detail[len(done[1]):].lstrip("；") if merged else detail  # 收尾并入同一行：只记新增的一段
        i = done[0] if merged else (self.live.pop(key, None) if status != core.PROGRESS else self.live.get(key))
        fresh = i is None or i >= len(self.rows)  # 这个任务新的一次执行：另起一行，过程也另起一份
        if fresh:
            if status == core.PROGRESS:
                self.live[key] = len(self.rows)
            else:
                self.done[key] = (len(self.rows), detail)
            self.add(row)
            i = len(self.rows) - 1
        if paper is not None:
            self.papers[i] = paper
        trail = self.trails[i]
        if not trail or trail[-1][1:] != (status, shown):
            trail.append((row[0], status, shown))
        if status == core.PROGRESS:
            self.said[i] = logtext.of(row).brief or self.said.get(i, "")
        else:
            self.said.pop(i, None)
        if not fresh:
            self._update_row(i, key, row)
        return shown

    def _merges(self, key: tuple[str, str], status: str, detail: str) -> bool:
        """没有进行中行时，仅把“原话；新的一段”视为收尾补充；完全相同、或只是开头碰巧一样的是再次执行，必须另起一行。"""
        done = self.done.get(key)
        return (status != core.PROGRESS and key not in self.live and done is not None
                and done[0] < len(self.rows) and bool(done[1]) and detail.startswith(done[1] + "；"))

    def _update_row(self, i: int, key: tuple[str, str], row: Row) -> None:
        status, detail = row[3], row[4]
        if status != core.PROGRESS:
            self.done[key] = (i, detail)
        self.rows[i] = row
        if key[1] in self.PINNED:  # 做完了：落在当前最后一行，不跳回它最初的位置
            self.order[i] = self._next
            self._next += 1
            if status != core.PROGRESS or sum(k[1] == key[1] for k in self.live) > 1:  # 只是更新进度：位置不变，不用重排（几个账号同时在做同一项时，刚更新的排后面）
                self._rebuild_view()
        if self.bad:  # 只看有问题的：这一行变没变成有问题的
            self._rebuild_view()
        if self.sel == i:
            self._refill()
        self.redraw()

    def clear(self) -> None:
        self.unroll.glide.finish()
        for kept in (self.rows, self.order, self._view, self.live, self.done, self.said, self.everywhere, self.trails, self.accounts, self.papers):
            kept.clear()
        self._stale, self._next, self.hover = False, 0, None
        self.following = True
        if self.on_accounts:
            self.on_accounts(self.accounts)
        self.select(None)
