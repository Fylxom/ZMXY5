"""测试共用的假连接和帮手函数（各测试文件不再互相 import）。

* ``FakeConn``：按“路由 → 应答”的表回话，适合一问一答的任务；``run_daily`` 配它用。
* ``Fake``：按 handler(route, body) 回话，适合要看请求内容、有状态的任务；``run`` / ``run_dungeon`` 配它用。
"""

from datetime import datetime, timedelta, timezone

from zmxy import dungeon, login, protocol as p
from zmxy.core import Session, TaskContext, load_tasks

CN = timezone(timedelta(hours=8))


def ts(y, m, d, h=12):
    return int(datetime(y, m, d, h, tzinfo=CN).timestamp())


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


def run(task_id, conn, info, options=None, now=ts(2026, 10, 1), stop=None, tasks=(), all_options=None, session=None, log=None, account_profile=None,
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
        for sock in list(getattr(win, "_ctl_socks", ())):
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
