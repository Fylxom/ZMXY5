"""打开程序：窗口先用本地的数据表出来，游戏更新放到后台检查。

原来是检查完才出窗口：平时多等一秒多，网络慢时干等 8 秒（2026-12-22 20:02 那次 9 秒才出窗口），游戏更新那次更久。
代价是窗口可能先用着旧表，所以检查完以前一律算“忙”（``RunningMixin._busy``）：不登录、不开始任何任务，定时也先等着；
真有新表就换上，照原样重建窗口（gui._Opener.reopen）。后台定时、命令行唤起的没有窗口可看，仍旧先检查再开始。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

from PySide6.QtWidgets import QApplication

from .. import online, tablesync
from ..widgets import dialog_open

SWAP_WAIT = 60  # 秒：新表下好了、但开着弹窗不能重建窗口，最多等这么久；再等定时就耽误了，先用旧表，空闲时自动重启换上


class OpeningMixin:
    _checking = False  # 窗口已经出来、游戏更新还没检查完
    _checked_at: float | None = None  # 检查做完的时刻（time.monotonic）；None = 还在检查
    _hold_texts = False  # 任务说明这类要读很多张表的文字先空着，窗口画出来以后再补（fill_texts）

    def check_tables(self, note: Callable[[str], None], renew: Callable[[], None]) -> None:
        """后台看线上是哪一版，有新表就下好。note：记日志；renew：换上新表、重建窗口。"""
        self._checking, self._checked_at, self._renew = True, None, renew
        self._check_step()
        self._refresh_busy()

        def work() -> None:
            try:
                tablesync.sync_at_start(note, swap=False)
            finally:
                self.events.put(("tables_checked", None))
        threading.Thread(target=work, name="table-check", daemon=True).start()

    def _on_tables_checked(self, _data: Any) -> None:
        self._checked_at = time.monotonic()

    def _check_step(self) -> None:
        """还没检查完时每轮看一次（_pump_once）：做完了就放行，有新表先换上。"""
        if self._checked_at is None:
            self.pill.set_note("正在下载游戏更新…" if tablesync.downloading() else "正在检查游戏更新…")
        elif tablesync.newer_ready() is None:
            self.check_done()
        elif not dialog_open() and QApplication.activePopupWidget() is None and self.settings_dlg is None:
            self._renew()
        elif time.monotonic() - self._checked_at > SWAP_WAIT:
            self.check_done()

    def check_done(self) -> None:
        """检查完了（表已经是要用的那一版）：打开接口、登记定时、补做到点的，按钮恢复可点。"""
        self._checking, self._checked_at = False, None
        self.pill.set_note("")
        try:
            self._on_note(tablesync.describe())
        except Exception as exc:  # 只是一行说明
            self._on_note(f"没读出现在用的是哪一版游戏数据（{type(exc).__name__}: {exc}）")
        self._start_control()  # 本机控制接口（python -m zmxy.cli）
        self._system_timers = True
        self._sync_schedule()
        self.version_changed()  # 没跟上线上版本（下载失败、联网太慢）：提醒
        self._refresh_busy()
        self.startup_update_check()  # 程序有没有新版本（GitHub Releases，后台查，有就提示）
        self._tick_timers()

    def fill_texts(self) -> None:
        self._hold_texts = False
        self._sync_pet_filter()
        self.refresh_summaries()

    def take_over(self, old: Any) -> None:
        """换了数据表重建的窗口接着原来那个：位置、正在看的页、日志、排着队的定时都照旧。设置是同一份（App(store=)）。"""
        self.events = old.events  # 同一个队列：检查线程还拿着它
        self.timer_queue, self._manual_timers = old.timer_queue, getattr(old, "_manual_timers", set())
        self._checking, self._checked_at, self._renew = old._checking, old._checked_at, old._renew
        self.background = old.background  # 检查的时候窗口被关了、只等排队的定时做完：还是不显示
        self.table.adopt(old.table)
        self.setGeometry(old.normalGeometry())  # 最大化 / 最小化由 reopen 照抄窗口状态
        if old.global_view:
            self.show_global()
        else:
            self.page.set(old.page.get())
            self._show_page()
        self.events.win = self  # 新事件改为叫醒这个窗口；放在最后：前面出错时还是原来的窗口接着收

    def retire(self) -> None:
        """被新窗口接替了：不再收事件，收起来销毁。不走 close()，那会再存一遍界面设置、还可能让程序退出。"""
        self._timer.stop()
        QApplication.instance().removeEventFilter(self._focus_drop)
        self.hide()
        self.deleteLater()

    def keep_tables(self) -> None:
        """新表用不了（窗口搭不起来），继续用原来的：不为这一版自动重启，不然一重启就起不来了。"""
        self._own_hooks()
        if ahead := online.newer_online():
            self._update_cfg()["table_restarted"] = ahead
            self.store.save()
        self.check_done()
