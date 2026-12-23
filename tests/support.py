"""测试共用的假连接和帮手函数（各测试文件不再互相 import）。

* ``FakeConn``：按“路由 → 应答”的表回话，适合一问一答的任务；``run_daily`` 配它用。
* ``Fake``：按 handler(route, body) 回话，适合要看请求内容、有状态的任务；``run`` / ``run_dungeon`` 配它用。
"""

from datetime import datetime
from types import SimpleNamespace
from unittest import mock

from zmxy import data, dungeon, login, protocol as p, servertime, store
from zmxy.core import Session, TaskContext, load_tasks

CN = servertime.CN
# 联盟Boss整场最少打到目标的几成。节拍照真人的一阵高一阵低，低谷正好赶在快打完时会差几个百分点：
# 随机跑 4 万场，低于 97% 的 3 场，最差 95.65%（2026-12-23）
UNION_LEAST = 0.93


def ts(y, m, d, h=12):
    return int(datetime(y, m, d, h, tzinfo=CN).timestamp())


SATURDAY = ts(2026, 10, 3)  # 周六中午 12 点：斗神大会、灵宠乱斗、通天河在哪一版数据表里都开着；``run`` 默认就用它


def with_rows(**tables):
    """数据表里这几行换成给定的内容，其余照测试快照：``with_rows(Activity={2057: {...}})``；快照里没有这张表也行。

    活动档期、开放日、任务目标每周都换。用例要用到具体日期或数字就自己带上，换快照时才不用跟着改。
    """
    given = {name: {str(key): r for key, r in rows.items()} for name, rows in tables.items()}
    real_row, real_table = data.row, data.table

    def row(name, key):
        rows = given.get(name, {})
        if str(key) in rows:
            return rows[str(key)]
        try:
            return real_row(name, key)
        except data.DataError:
            if name in given:
                return None
            raise

    def table(name):
        if name not in given:
            return real_table(name)
        try:
            return {**real_table(name), **given[name]}
        except data.DataError:
            return given[name]
    return mock.patch.multiple(data, row=row, table=table)


def activity_row(start, end, **more):
    """Activity 表的一行：``activity_row("2026/10/1", "2026/10/11")`` = 1 日 0 点到 11 日最后一秒。"""
    start, end = f"{start}-00:00:00", f"{end}-23:59:59"
    return {"shelfTime": start, "showShelfTime": start, "underTime": end, "showUnderTime": end, **more}


# 9/28 那一版数据表的四个养成活动：第 3 周（灵宠宝石），到 10/8
GROWTH_WEEK_3 = {ident: activity_row("2026/6/1", end, id=ident, name=name + "养成") for ident, name, end in (
    (1951, "装备宝石", "2026/9/21"), (1965, "幻兽法宝", "2026/9/28"), (1969, "灵宠宝石", "2026/10/8"), (1971, "翅膀光环", "2026/9/14"))}


def all_unlocked():
    """整个测试文件都当关卡全解锁（解锁判断另有 test_unlock.py）：``setUpModule, tearDownModule = all_unlocked()``。"""
    patch = mock.patch("zmxy.quota.locked", return_value=None)
    return patch.start, patch.stop


class FakeConn:
    """responses: 路由 -> 响应 dict，或可调用 (body)->dict，或 Exception 实例（作为服务器拒绝）。"""

    def __init__(self, responses=None, exc=None):
        self.responses, self.exc, self.sent = responses or {}, exc, []

    def request(self, route, body):
        self.sent.append((route, body))
        if self.exc:
            raise self.exc
        r = self.responses.get(route, {})
        r = r(body) if callable(r) else r
        if isinstance(r, str):
            return {"code": 500, "msg": r}
        return {"code": 200, **r}

    def routes(self):
        return [r for r, _ in self.sent]

    def bodies(self, route):
        return [b for r, b in self.sent if r == route]


class Fake:
    """按路由脚本化应答的假连接。handler(route, body) 返回：
    带 code 的 dict = 原样作为应答；不带 code 的 dict = 成功应答（补 code 200）；str = 服务器拒绝；None = 默认应答；也可以直接抛异常。"""

    def __init__(self, handler=None):
        self.handler, self.sent, self.pushes = handler, [], []

    def request(self, route, body):
        self.sent.append((route, body))
        out = self.handler(route, body) if self.handler else None
        if isinstance(out, str):
            return {"code": 500, "error": out}
        if isinstance(out, dict) and "code" not in out:
            return {"code": 200, **out}
        if out is not None:
            return out
        return {"code": 200, "rnd": 7} if route == dungeon.R_CREATE else {"code": 200}

    def drain_pushes(self):
        out, self.pushes = self.pushes, []
        return out

    def routes(self):
        return [r.rsplit(".", 1)[1] for r, _ in self.sent]

    def bodies(self, name):
        return [b for r, b in self.sent if r.endswith(name)]


class Together(Fake):
    """还能把几条请求一起发的假连接；batches 记下每次一起发了哪些 [(路由最后一段, 请求体), …]。"""

    def __init__(self, handler=None):
        super().__init__(handler)
        self.batches = []

    def request_mixed(self, items):
        self.batches.append([(route.rsplit(".", 1)[1], body) for route, body in items])
        return [self.request(route, body) for route, body in items]

    def request_many(self, route, bodies):
        return self.request_mixed([(route, body) for body in bodies])


class Scripted(Fake):
    """poll_push 按脚本逐条吐推送；脚本用完后一直返回 None。"""

    def __init__(self, handler=None, script=()):
        super().__init__(handler)
        self.script = list(script)

    def poll_push(self, routes, timeout):
        while self.script:
            route, body = self.script.pop(0)
            if route in routes:
                return SimpleNamespace(route=route, body=body)
        return None

    def notify(self, route, body):
        self.sent.append((route, body))


def tick():
    """让 time.monotonic 每次走 40 秒：超时分支几次循环就到。"""
    t = [0.0]

    def now():
        t[0] += 40.0
        return t[0]
    return now


def fake_dpapi(data: bytes, protect: bool) -> bytes:
    """代替 store.dpapi：加密=前面加个 X，解密=去掉第一个字节（不碰 Windows 的 DPAPI）。"""
    return b"X" + data if protect else data[1:]


def new_session(conn, info, *, now=None, entry=None, records=None, username="u", uid=1, link=True, into=None):
    """接好假连接的 Session（不登录）。

    records 默认 [{"index": 0}]；entry 默认 {"time": now}，now 也没给就是 {}。
    link=False：只接连接和角色信息，不建 login.Link。into：在这个已有的 Session 上重新接（不新建）。
    """
    s = into or Session(p.ClientConfig(uid=uid, username=username))
    s._conn, s.info = conn, info
    if link:
        if entry is None:
            entry = {"time": now} if now is not None else {}
        s._link = login.Link(conn, s.config, [{"index": 0}] if records is None else records, entry)
    return s


def make(spec_id, conn, info=None, options=None):
    """不跑任务，只给出（任务定义, 接好假连接的 TaskContext）。"""
    s = new_session(conn, info or {}, link=False)
    spec = load_tasks()[spec_id]
    s.bind(spec)
    return spec, TaskContext(s, options or {})


def run(task_id, conn, info, options=None, now=SATURDAY, stop=None, tasks=(), all_options=None, session=None, log=None, account_profile=None,
        stage=False):
    """stage=True：只跑该任务的在线阶段（TaskSpec.stage）。"""
    s = new_session(conn, info, now=now, into=session)
    s.bind(load_tasks()[task_id])
    spec = load_tasks()[task_id]
    return (spec.stage if stage else spec.run)(TaskContext(s, options or {}, stop=stop, tasks=tuple(tasks), all_options=all_options or {},
                                                 account_profile=account_profile if account_profile is not None else {},
                                                 **({"log": log} if log else {})))


def run_daily(task_id, conn, info, options=None, now=1_000_000):
    s = new_session(conn, info, now=now, records=[])
    s.bind(load_tasks()[task_id])
    return load_tasks()[task_id].run(TaskContext(s, options or {}))


def day(**kw):
    return {"everyDaySetting": kw}


LEVEL = {"dungeon_main": 51, "dungeon_hidden": 1002, "dungeon_elite": 30600, "dungeon_nightmare": 40170}


def run_dungeon(task_id, conn, info, options=None, no_pickup=()):
    """options 里没写 levels 时补上该任务的测试关卡；产品里没有默认关卡。"""
    session = new_session(conn, info, link=False)
    spec = load_tasks()[task_id]
    session.bind(spec)
    options = ({"levels": [LEVEL[task_id]]} if task_id in LEVEL else {}) | (options or {})
    return spec.run(TaskContext(session, options, no_pickup=frozenset(no_pickup)))


def filled_store(path) -> store.Store:
    """旧登录名 old 在各处都有记录；gone 是删掉的账号留下的、恰好和新名字 new 重名。"""
    s = store.Store(path)
    s.accounts[:] = [{"username": "old", "name": "甲"}, {"username": "b", "name": "乙", "saves": {"1": {"options": {
        "teacher_trial_master": {"student": "old|3"}, "teacher_trial_student": {"student": "new|2"}}}}}]
    s.data.update({
        "wide": {"old": {"alliance": {"on": True, "record": 2}}, "new": {"alliance": {"on": False, "record": 7}}},
        "account_profiles": {"old": {"chrysanthemum": 1}},
        "global": {
            "daily_run": {"on": True, "at": "06:00", "accounts": {"old": {"slots": [1, 2]}, "b": {"slots": [1]}},
                          "retry": {"old#2": {"day": "2026-11-24", "n": 1}, "old#": {"n": 1}, "new#1": {"n": 2}, "b#1": {"n": 1}}},
            "pvp_match": {"on": True, "accounts": {"old": {"slots": [3]}},
                          "done": {"day": "2026-11-24", "windows": [0], "full": ["old#3", "b#1", "new#4"]}},
            "rows": [["old", 4], ["b", 2], ["new", 5]],
        },
        "timer_pending": [{"user": "old", "slot": 1, "tid": "arena_apply", "period": "x"}, {"user": "new", "slot": 2, "tid": "x", "period": "y"}],
        "dog_pool": {"members": [{"user": "new", "slot": 8, "hub": False}, {"user": "old", "slot": 2, "hub": True}, {"user": "b", "slot": 1, "hub": False}]},
        "ui": {"account": "old", "slots": {"old": 3, "b": 1}},
        "phone_export": {"accounts": ["old", "b"]},
    })
    return s


def press(widget, x, y, at, double=False):
    """在控件的 (x, y) 按一下左键。at：这一下是第几毫秒；double：离上一下不到半秒，系统把它当双击送来。"""
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication
    spot = QPointF(x, y)
    e = QMouseEvent(QEvent.MouseButtonDblClick if double else QEvent.MouseButtonPress, spot, widget.mapToGlobal(spot), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    e.setTimestamp(at)
    QApplication.sendEvent(widget, e)


def close_window(win):
    """关掉测试里建的主窗口并真正销毁（用 addCleanup 登记）。

    只 close 不销毁时，窗口给整个 QApplication 装的事件过滤器（gui.App 里的 FocusDrop）一直留着，
    之后每个事件都要经过所有旧窗口，同一进程里越跑越慢。
    """
    from PySide6.QtCore import QCoreApplication, QEvent, QTimer
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    server = getattr(win, "_ctl_server", None)  # 本机控制接口（_start_control 开的才有）
    if server is not None:
        for sock in list(win._ctl_socks):
            sock.abort()
        server.close()
    for timer in win.findChildren(QTimer):
        timer.stop()
    drop = getattr(win, "_focus_drop", None)
    if drop is not None:
        app.removeEventFilter(drop)
    win.close()
    win.deleteLater()
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)  # 不在事件循环里：要自己把延迟删除做掉


def elite_info(used=0, vip=0):
    return {"vip": {"level": vip}, "dungeon": {"30600": {"id": 30600, "dailyCount": used}}}


TOWER_IDS = [100001, 100002, 100003, 100004, 100005]


def tower_state(layer=1, index=-1, count=1, best=3, ids=TOWER_IDS):
    return {"demonTower": {"cur": {"layer": layer, "index": index, "towerIds": list(ids)}, "count": count, "bestRecord": {"layer": best}}}


# 养成周表（GrowthWeek 的四行）：自动配置、时光之舟的留次数测试共用
GROWTH_ROWS = [{"name": n + "养成", "underTime": end} for n, end in (
    ("翅膀光环", "2026/9/14-23:59:59"), ("装备宝石", "2026/9/21-23:59:59"),
    ("幻兽法宝", "2026/9/28-23:59:59"), ("灵宠宝石", "2026/10/8-23:59:59"))]


def amf(value) -> bytes:
    """测试用的最小 AMF3 编码（不用引用表）。"""
    def u29(n):
        out = [n & 0x7F]
        while n := n >> 7:
            out.append(0x80 | (n & 0x7F))
        return bytes(reversed(out))

    def text(t):
        raw = t.encode()
        return u29(len(raw) << 1 | 1) + raw
    if value is None:
        return bytes([1])
    if isinstance(value, int):
        return bytes([4]) + u29(value)
    if isinstance(value, str):
        return bytes([6]) + text(value)
    if isinstance(value, bytes):
        return bytes([12]) + u29(len(value) << 1 | 1) + value
    return bytes([10, 11, 1]) + b"".join(text(k) + amf(v) for k, v in value.items()) + bytes([1])


def fz_blob(tables: dict) -> bytes:
    import lzma
    import zlib
    out = amf({"fn": len(tables)})
    for name, rows in tables.items():
        data = lzma.compress(amf(rows), lzma.FORMAT_ALONE)
        raw = zlib.compressobj(wbits=-15)
        out += amf(raw.compress(amf({"prefixName": name, "ver": 2, "data": data})) + raw.flush())
    return out


# 更新签名（appupdate.signed）测试用的一对钥匙，和真的无关
UPDATE_TEST_N = int(
    "9cd7113644c839e08eca7683e66d7d6a80d42da6a49fba3d034a7b34ca417e5d20c0ec255703fc9d60f9a78f23fb80bc8b7b2fd652634384bea9b45f31f5d9c5"
    "baaebb8b87d88a6aa819261e7e38f4c89cd3cb830c3abc3908e57d84e0477c49112a281995a47ca4d0d5d4f78582e4489025efe7addfcd898ab78cb81e0d599f", 16)
UPDATE_TEST_D = int(
    "9496a8c6da493b940493c9ce529b7e8b4d3c3777be555932fe902cc3a9ae7cd22bfaba7ef1be643091b4544ba75259f7c6c9515be2380aba938be1c7a2648208"
    "7757a46bc80c0084b3e056eedc99826a500810b924d2f6067a299b69cebd626e24bf59c8a21abd711ff01a53e8940980cb7e5fc2c0ee0143f74c227e9c9a9509", 16)
