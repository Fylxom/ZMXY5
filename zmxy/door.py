"""一个登录账号的登录：拿着登录锁进角、用完下线；接连几项共用一次登录（Door），和只登录读一下的 read_*。"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Any, Iterable, Mapping

from . import protocol as p, session as sessions, state
from .context import Account, TaskContext
from .session import login_lock, wanted
from .taskdef import TaskSpec
from .timings import timed

LINGER = 5.0  # Door.leave：留给同账号下一次执行的登录最多留几秒，没人接就下线
_LEFT: dict[str, tuple] = {}  # 登录名 → Door.leave 留下的登录（同 Door._kept）
_LEFT_GUARD = threading.Lock()


def _take_left(user: str, only: tuple | None = None) -> tuple | None:
    """拿走留着的登录，拿到的人负责下线。only：只要这一份。"""
    with _LEFT_GUARD:
        return _LEFT.pop(user, None) if only is None or _LEFT.get(user) is only else None


@contextmanager
def signed_in(account: Account):
    """拿着这个登录账号的锁登录进角，用完就下线。"""
    with Door(account.config.username) as door, door.signed_in(account) as session:
        yield session


class Door:
    """同一个登录账号接连做几项时用的登录：上一项做完先不下线，下一项还是这个存档就接着用，省一次登录（约 1 秒）；换存档才下线重登。
    留着的时候一直拿着登录锁，所以用完必须 close（或用 with）；别的账号正等着登录它（师徒试炼）就不留。
    同一个任务再做一遍（重试、连点两次“立即执行”）不接着用：手里的次数是上一遍之前读的，要重新登录读新的。
    user：开头先接过上一次执行留给这个账号的登录（见 leave）。"""

    def __init__(self, user: str | None = None) -> None:
        self._kept: tuple[Any, Any, threading.Lock, tuple] | None = None  # (会话对象, 进角后的会话, 登录锁, (登录名, 存档), 这次登录做过的任务)
        if user is not None:
            self._kept = _take_left(user)

    def __enter__(self) -> "Door":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @contextmanager
    def signed_in(self, account: Account, tasks: Iterable[str] = ()):
        """tasks：登录后要做的任务。"""
        user, who = account.config.username, (account.config.username, account.config.record_index)
        if self._kept is not None and self._kept[3] == who and self._kept[4].isdisjoint(tasks) and self._alive():
            self._kept[1].hand_over()
        else:
            self.close()
            lock = login_lock(user)
            lock.acquire()
            try:
                raw = sessions.Session(account.config, on_cookie=account.on_cookie)
                with timed(account, "login", raw):
                    self._kept = (raw, raw.__enter__(), lock, who, set())
            except BaseException:
                lock.release()
                raise
        self._kept[4].update(tasks)
        try:
            yield self._kept[1]
        except BaseException:
            self.close()
            raise
        if wanted(user) or not self._alive():
            self.close()

    def _alive(self) -> bool:
        session = self._kept[1]
        return getattr(session, "live", False) is True and session.idle(0.01) is not False  # idle：收一下，对面已经断开的才看得出来（0 秒来不及读）

    @property
    def slot(self) -> int | None:
        """现在留着哪个存档的登录（界面编号 1-8）；没留 = None。"""
        return None if self._kept is None else self._kept[3][1] + 1

    def leave(self) -> None:
        """先不下线，留给同一账号马上要开始的下一次执行（排着队的定时）；LINGER 秒没人接就下线放锁。"""
        kept = self._kept
        if kept is None:
            return
        self._kept, user = None, kept[3][0]
        with _LEFT_GUARD:
            _LEFT[user] = kept = tuple([*kept])  # 换一份新的：上次留的定时器认不得它
        timer = threading.Timer(LINGER, lambda: self._sign_out(_take_left(user, kept)))
        timer.daemon = True
        timer.start()

    def close(self) -> None:
        kept, self._kept = self._kept, None
        self._sign_out(kept)

    @staticmethod
    def _sign_out(kept: tuple | None) -> None:
        if kept is None:
            return
        raw, _session, lock, *_ = kept
        try:
            raw.__exit__(None, None, None)
        finally:
            lock.release()


def read_info(account: Account) -> Mapping[str, Any]:
    """登录并返回角色信息（只读，不执行任何任务）。供界面的“读取”按钮使用。"""
    with signed_in(account) as session:
        return session.info


def read_auto(account: Account, specs: Iterable[TaskSpec], reserve: bool = False, door: Door | None = None) -> dict[str, int | None | str | tuple]:
    """登录一次，对每个带 ``auto`` 的任务只读地算出这个存档现在的最大次数。door：读完接着要执行的，登录留给执行用。
    reserve：按养成周留次数（该留的任务填“拥有的次数 - 今天要留的次数”）。返回 {任务 id: 次数}；某个任务读不到 = None，它的错误说明 = str。结果夹在 0–times_max 之间。"""
    out: dict[str, int | None | str] = {}
    with (door.signed_in(account) if door else signed_in(account)) as session:
        session.peers, session.owns_login = account.peers, True  # 师徒试炼·徒弟的次数在徒弟那个账号上，要另外登录去读
        keep = None  # (养成周序号, 今天要留几次)
        if reserve:
            from . import online
            keep = state.growth_reserve(session.now, live=online.growth_week(session.now))  # 线上还没更新到那一周就一直留着
        for spec in specs:
            if spec.auto is None:
                continue
            session.bind(spec)
            try:
                n = spec.auto(TaskContext(session, account.options.get(spec.id, {})))
            except p.AllianceError as exc:
                out[spec.id] = str(exc)
                continue
            if isinstance(n, tuple):  # 不是次数的状态说明（如上届奖励的领取情况）：原样交给界面
                out[spec.id] = n
                continue
            if n is not None and reserve and spec.reserve and keep and keep[0] == spec.reserve:
                n = 0 if keep[1] >= state.RESERVE_CAP else int(n) - keep[1] * spec.reserve_gain  # 留次数：拥有的次数里留下 keep[1] 天的量攒到养成周；等更新的那天全留
            out[spec.id] = None if n is None else max(0, min(int(n), spec.times_max))
    return out


def read_clock(account: Account) -> tuple[Mapping[str, Any], int | None]:
    """登录并返回（角色信息，服务器时间秒）。只读；供活动页的“识别”按钮使用。"""
    with signed_in(account) as session:
        return session.info, session.now
