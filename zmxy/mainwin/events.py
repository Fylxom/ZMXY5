"""主线程轮询：工作线程放进 events 队列的事件按 `_on_<事件名>` 分发，顺带看定时和线上版本。"""

from __future__ import annotations

import math
import queue
import threading
import time
from typing import Any

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from .. import appupdate, core, results, scriptsync, servertime, timerlog
from ..logtext import fold
from ..tasks import last_rewards, uid_lookup
from ..taskdef import STATUS_LABEL
from ..widgets import dialog_open, notice
from .rules import TITLE, Job, shown_name

CODE_AT_START = appupdate.source_state()  # 载入界面时的代码：之后变了 = 程序跑的是旧代码
CODE_EVERY = 60  # 秒：隔多久看一次代码改过没有
CODE_QUIET = 600  # 秒：这么久没再变才算改完
WAKE_GAP = 0.03  # 秒：刚取完事件，隔这么久再叫醒主线程，这段时间放进来的一起取


class EventQueue(QObject, queue.Queue):
    """工作线程放事件、主线程取（_pump）的队列。放进来就叫醒主线程马上取，不用等 100 毫秒的定时器下一次响。

    叫醒要合并：日志页开着时每取一次就重画一次（约 5 毫秒），几个账号同时刷日志、每条都单独醒，主线程就一直在画。
    所以叫了还没取的不再叫，刚取完的隔 WAKE_GAP 再取。"""

    _rang = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.win: Any = None  # 叫醒哪个窗口；换数据表重建窗口后指到新的（take_over）
        self._ringing = False  # 叫了还没取
        self._rest_until = 0.0  # 刚取完：到这个时刻（time.monotonic）再取
        self._rang.connect(self._answer, Qt.ConnectionType.QueuedConnection)  # 自己转给窗口，不直接连窗口：叫了还没取时换了窗口，也由新窗口取

    def put(self, item: Any, block: bool = True, timeout: float | None = None) -> None:
        super().put(item, block, timeout)
        if not self._ringing:
            self._ringing = True
            self._rang.emit()

    def _answer(self) -> None:
        rest = self._rest_until - time.monotonic()
        if rest > 0:
            QTimer.singleShot(math.ceil(rest * 1000), self._answer)
            return
        self._ringing = False  # 先清再取：取的时候又放进来的会重新叫
        if self.win is not None and isValid(self.win) and self.win._timer.isActive():  # 定时器停了 = 这个窗口不收事件了
            self.win._pump()
            self._rest_until = time.monotonic() + WAKE_GAP


class EventsMixin:
    def _pump(self) -> None:  # 主线程轮询：界面只能在主线程里动
        """事件处理里可能弹模态框（UID 资料、暂停提示、更新提示、确认开始……），弹着时 exec() 里的嵌套循环还会再调到这里
        （定时器和 EventQueue 都用 QueuedConnection 连的），所以别的事件（执行结束、日志、命令行在等的结果）照常处理。
        外层停在某一步的弹窗里时，里层跳过同一步（_pump_steps），免得同一个定时项被开两次；退出程序只在最外层做。"""
        self._pump_depth = getattr(self, "_pump_depth", 0) + 1
        try:
            self._pump_once()
        finally:
            self._pump_depth -= 1

    def _pump_step(self, name: str, fn, *args) -> None:
        steps: set[str] = self.__dict__.setdefault("_pump_steps", set())
        if name in steps:
            return
        steps.add(name)
        try:
            fn(*args)
        finally:
            steps.discard(name)

    def _pump_once(self) -> None:
        try:
            while True:
                kind, data = self.events.get_nowait()
                try:
                    getattr(self, f"_on_{kind}")(data)
                except Exception as exc:  # 一个事件出错不能耽误这一轮剩下的事件和后面的定时检查
                    self._event_failed(kind, data, exc)
        except queue.Empty:
            pass
        if self._checking:  # 窗口先出来了，游戏更新还没检查完：定时、线上版本这些都等它
            if self._busy_sig != self._busy_now():
                self._refresh_busy()
            self._pump_step("opening", self._check_step)
            return
        if time.monotonic() - self._timer_checked >= 5:  # 定时：几秒看一眼有没有到点的
            self._timer_checked = time.monotonic()
            self._pump_step("timers", lambda: (self._sync_schedule(), self._tick_timers()))
        if not self.background and time.monotonic() - self._version_checked >= 60:
            self._version_checked = time.monotonic()
            self._pump_step("version", self._check_version)
        if self._busy_sig != self._busy_now():  # 换了账号、执行开始/结束、护送开始等船：按钮跟着变
            self._refresh_busy()
        self._pump_step("table", self._table_restart_check)
        self._pump_step("code", self._code_restart_check)
        if (self._pump_depth == 1 and self.background and not self.jobs and not self.timer_queue and not self._schedule_busy
                and not self._global_checking and not self._ctl_holding() and not self._update_busy
                and not self._phone_busy() and not scriptsync.exporting()):  # 检查 / 下载更新、写手机包、导出反编译脚本的线程也等它做完
            QApplication.instance().quit()  # 后台这轮做完即退出，下次到点再由 Windows 唤起

    def _idle_for_restart(self) -> bool:
        """没有任何执行、排队、后台线程，也没有打开的弹窗 / 设置窗口：这时重开不会打断什么。"""
        return (not self.jobs and not self.timer_queue and not self.timed_names and not self.timed_inserted
                and not self._schedule_busy and not self._global_checking and not self._ctl_holding()
                and not self._update_busy and not self._phone_busy() and not self._version_reading and not scriptsync.exporting()
                and not dialog_open() and getattr(self, "settings_dlg", None) is None)

    def _table_restart_check(self) -> None:
        """游戏已更新、程序还在用旧表（version_changed 记在 _outdated）：开着“游戏更新后自动重启”就等空闲时重开一次。
        2026-11-27：主程序开了 4 天没重开，内存里是上一周的表，世界Boss没按养成周留次数。
        每个线上版本只重开一次（记在设置里）：重开后表还是没换上（下载失败）也不会一直重开。"""
        ahead = self._outdated
        if not ahead or self.background:
            return
        cfg = self._update_cfg()
        if not table_restart_due(cfg, ahead, self._idle_for_restart()):
            return
        cfg["table_restarted"] = ahead
        self.store.save()
        self._restart_now("数据更新", "游戏更新了，自动重启换上新数据")

    def _restart_now(self, title: str, text: str) -> None:
        self._add_log("—", title, "info", text)
        appupdate.restart_after_exit()
        QApplication.instance().setQuitOnLastWindowClosed(True)
        self.close()
        QApplication.instance().quit()

    def _code_restart_check(self) -> None:
        """源码运行：程序开着时代码改过，等改完（CODE_QUIET 秒没再变）、试过能载入、程序空闲，就自动重开用上新代码。
        2026-12-21：修“断线不重试”之前打开的程序一直没关，跑的还是旧代码，11 个号的联盟贡献没做（用户 2026-12-22 要求加）。"""
        now = time.monotonic()
        if self.background or now - self._code_checked < CODE_EVERY:
            return
        self._code_checked = now
        state = appupdate.source_state()
        if state == CODE_AT_START:
            self._code_seen = None
        elif state != self._code_seen:  # 刚改 / 还在改：从现在重新等
            self._code_seen, self._code_since, self._code_ok = state, now, None
        elif now - self._code_since < CODE_QUIET or self._code_testing:
            return
        elif self._code_ok is None:
            self._code_testing = True
            threading.Thread(target=lambda: self.events.put(("code_tested", (state, appupdate.source_loads()))), name="code-test", daemon=True).start()
        elif self._code_ok and self._idle_for_restart():
            self._restart_now("程序更新", "程序更新了，自动重启用上新版")

    def _on_code_tested(self, data: tuple[dict, bool]) -> None:
        state, ok = data
        self._code_testing = False
        if state != self._code_seen:  # 试的时候又改了：下次重新试
            return
        self._code_ok = ok
        self._code_checked = 0.0  # 空闲就马上重开，不用再等一轮
        self._add_log("—", "程序更新", "info" if ok else core.TODO, "程序更新了，空闲时会自动重启" if ok else
                      "程序代码改过，但现在打不开，先不重启；" + fold("可能还没改完，继续用打开时的代码，再改过后会重新试"))

    def _event_failed(self, kind: str, data: Any, exc: Exception) -> None:
        """处理一个事件出错：记进日志；命令行在等这个结果就回错误给它。"""
        try:
            self._add_log("—", "系统", "error", f"程序有一步出错了，别的照常（{kind}：{type(exc).__name__}: {exc}）")
        except Exception:
            pass
        self._ctl_event_failed(kind, data, exc)

    def _check_version(self) -> None:
        """线上版本的缓存过期了（一小时）就在后台重读一次；线上比本地新、那一版是第几个养成周还没读过，也去读一次。读完 ``version_changed``。"""
        from .. import online
        ahead = online.newer_online()
        if self._version_reading or (online.fresh() and (not ahead or ahead == self._week_tried)):
            return
        self._version_reading, self._week_tried = True, ahead

        def work() -> None:
            try:
                online.growth_week(int(servertime.now()))  # 读线上版本；和本地不是同一版时顺带把那一版的养成周读出来
            finally:
                self.events.put(("version", None))
        threading.Thread(target=work, name="version-check", daemon=True).start()

    def _on_version(self, _data: Any) -> None:
        self._version_reading = False
        self.version_changed()

    def version_changed(self) -> None:
        """线上版本刚读过（启动时、之后每小时）：靠它的显示重画一遍；游戏已经更新、程序还在用旧表就提醒重启（每个版本只提醒一次）。"""
        from .. import online, tablesync
        self.refresh_reserve()
        self.refresh_boat()
        ahead = online.newer_online()
        if ahead and ahead != self._outdated:
            self._outdated = ahead
            auto = self._update_cfg().get("table_restart", True) is not False
            self._add_log("—", "数据更新", core.TODO, f"游戏更新了（{tablesync.day_of(ahead)}），" + ("程序空闲时会自动重启换上新数据" if auto else "请重启程序换上新数据"))
            self.setWindowTitle(f"{TITLE} —— 游戏已更新，请重启程序")
            if not auto and not self.background and self.isVisible():
                notice(self, "游戏已更新", f"游戏已更新到 {tablesync.day_of(ahead)} 的版本，程序还在用旧的数据表。\n"
                       "养成周留次数、活动开放时间等都按数据表算，请关掉程序再打开。\n\n"
                       "也可以在“设置”里打开“游戏更新后自动重启”。")

    def _on_note(self, text: str) -> None:  # 窗口出来以后才有的数据更新消息（后台下载、新旧表对比）
        self._add_log("", "数据更新", "info", text)

    def _on_result(self, data: tuple[core.Account, core.TaskResult]) -> None:
        """一条结果（who：哪个执行项的）：按 who.key（登录名 + 存档）写回存档，显示名只用来写日志，执行中改了备注名也写对。"""
        who, r = data
        self._ctl_result(who, r)
        title, name = self._title(r.task), shown_name(who)
        target = self.store.target(who.key)
        timed = self._record_timed(who, r, title)
        if r.log:
            said = self.table.put(name, title, r.status, r.detail or "", paper=r.popup)
            if r.status != core.PROGRESS:  # 进度只在界面上显示：灵宠乱斗等每一步都带完整调试字段，落盘几天就上 MB
                self._keep_log(name, title, r.status, said)
                for job in self.jobs:
                    if job.stop is not None and who.key[0] in job.users:
                        job.ended[(who.key, r.task)] = (name, title, r.status)
        if r.todo and r.status != core.PROGRESS:  # 要用户自己处理的事：攒着，这次执行“结束”前再提醒（同一任务后来的结果盖掉先前的）
            self.todos[(who.key, r.task)] = (name, title, r.todo)
        if target is not None and results.save_result(self.store, target, r, self.specs):
            self.store.save()
            if r.profile:
                self._after_profile(r.profile)
        if r.task == last_rewards.ID and r.status != core.PROGRESS and target is not None:
            self.refresh_reward()
        if (r.task == uid_lookup.ID and r.status == core.SUBMITTED and r.popup
                and not timed and not self.background and self.isVisible()):
            self._show_uid_popup(r.popup)  # 放最后：弹窗开着时会停在这里，日志那一行要先写好

    def _record_timed(self, who: core.Account, r: core.TaskResult, title: str) -> bool:
        """定时开始（或插进别的执行）的结果另外记进定时记录。返回这条是不是定时的结果。"""
        key = who.key
        timed = key in self.timed_names or (key, r.task) in self.timed_inserted
        if key in self.timed_names and r.status != core.PROGRESS:
            self._joined_result(who, r)
            self._timed_failed(who, r)
        if timed and r.status != core.PROGRESS:
            self._timed_full(who, r)
        # 定时记录只写最终结果，进度不落盘；仅补充资料的结果（r.log 为假）也不重复写入
        if timed and r.log and r.status != core.PROGRESS:
            timerlog.write(shown_name(who), title, STATUS_LABEL.get(r.status, r.status), r.detail or "")
            self.timed_inserted.discard((key, r.task))
        return timed

    def _after_profile(self, profile: dict[str, Any]) -> None:
        """任务读到的信息存好以后刷新界面：摘要文字；活动做完了或档期变了，活动页重排。"""
        self.refresh_summaries()
        over = any(profile.get(key) for key in results.SAVE_END)
        if over or self._ended_ids() != self._limited_sig:  # 云梯走到终点：活动页换分块、开关重新读
            if self._ended_ids() != self._limited_sig:
                self._build_limited()
            self.on_select()

    def _on_cookie(self, data: tuple[dict[str, Any], str]) -> None:
        acc, cookie = data
        self.store.set_secret(acc, "cookie", cookie)
        self.store.save()

    def _on_captcha(self, data: tuple[bytes, dict[str, Any]]) -> None:
        QTimer.singleShot(0, lambda: self._show_captcha(*data))

    def _on_paused(self, data: tuple[dict[tuple, list[str]], list[tuple[tuple, str]]]) -> None:
        """断点按存档各记各的（键是 Account.key，见 core.pending）；后面的存档也没跑，记全部任务。
        被顶号时没等到结果的那一项标成结果未知（core.kicked_unsure）：点“继续”前先问用户。"""
        left_of, unsure = data
        alone = {pair for _acc, pairs in self.timed_left.values() for pair in pairs}  # 合并执行里没轮到的定时项会单独排队再做（_settle_joined），不进断点
        for key, left in left_of.items():
            target = self.store.target(key)
            left = [t for t in left if (key, t) not in alone]
            if target is not None and left:
                self.store.add_resume(*target, left)
        for key, tid in unsure:
            if (target := self.store.target(key)) is not None:
                self.store.mark_unsure(*target, tid)
        self.store.save()
        if not self.background:
            notice(self, "任务已暂停", "有账号已停止（背包已满，或被顶号 / 会话断开）。\n处理好后（清理背包 / 确认账号能正常登录），点右上角「继续」从断点接着执行。")

    def _on_fatal(self, data: str) -> None:
        text = f"程序出错，这次执行中断了（{data}）"
        self._add_log("—", "系统", "error", text)
        if self.timed_names:  # 分不清是哪次执行出的：有定时执行在跑就也记一条
            timerlog.write("—", "系统", STATUS_LABEL["error"], text)

    def _on_jobdone(self, job: Job) -> None:
        if job in self.jobs:
            self.jobs.remove(job)
        self._ctl_jobdone(job)
        if job.stop is not None:
            self._flush_todos(job)
            if core.stopping(job.stop):  # 中途停止：“停止”行在全部账号页也显示，写明是哪个账号
                self._add_log(self._owner(job.users), "停止", "info", job.summary())
            else:
                last = not any(j.stop is not None for j in self.jobs)  # 最后一个在执行的也结束了：“全部账号”页也显示
                self._add_log(self._owner(job.users), "系统", "info", job.summary(), everywhere=last)
        if job.timed:
            self.timed_names -= job.timed
            for key in job.timed:
                self.timed_items.pop(key, None)
            timerlog.write("、".join(sorted(set(self.store.key_name(k) for k in job.timed))), "定时", STATUS_LABEL["info"], job.summary())
            self._settle_joined(job)
        self._refresh_busy()
        if self.timer_queue:  # 排着队的下一个定时马上接着做（_pump_once 处理完这批事件就看），不等 5 秒一次的检查：中午一个账号连着七项，每项之间空等两三秒
            self._timer_checked = 0.0

    def _flush_todos(self, job: Job) -> None:
        """这次执行占着的账号攒下的待处理（键里的执行项 key 第一项就是登录名）。"""
        for key in [k for k in self.todos if k[0][0] in job.users]:
            name, title, text = self.todos.pop(key)
            self._add_log(name, title, core.TODO, text)
            if key[0] in job.timed:
                timerlog.write(name, title, STATUS_LABEL[core.TODO], text)


def table_restart_due(cfg: dict, ahead: str, idle: bool) -> bool:
    """要不要现在为新数据表重开：开关开着（默认开）、这个线上版本还没为它重开过、程序空闲。"""
    return cfg.get("table_restart", True) is not False and cfg.get("table_restarted") != ahead and idle
