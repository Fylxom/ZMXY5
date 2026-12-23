"""本机设置：账号、任务选择。密码/二级密码/Cookie 用 Windows DPAPI 加密落盘。

存档编号：界面显示 1-8，协议 record_index 为 0-7，只在 ``to_account`` 里换算一次。
账号条目 = 一个 4399 登录账号；各存档的任务勾选/选项/不拾取/角色信息分开存在 ``acc["saves"]["1".."8"]``。
"""

from __future__ import annotations

import base64
from copy import deepcopy
import json
import os
import re
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable

from . import servertime
from .checks import is_slot, whole

if TYPE_CHECKING:  # 登录、联网模块只有真要执行时才用到：每分钟一次的后台定时检查只读设置，不连带导入它们（见 entry.py）
    from . import protocol as p
    from .core import Account


def dpapi(data: bytes, *, protect: bool) -> bytes:
    """Windows DPAPI（license_store.dpapi，要 ctypes）：真要加解密时才导入。不是 Windows（手机上跑 zmxy.run）导入或调用会出错，unseal 当成解不开。"""
    from .license_store import dpapi as real
    return real(data, protect=protect)


# 游戏服务器按 IP 直连、使用自签名证书：不走证书链校验，用该域名作为 SNI，并固定证书指纹。
# 只作用于游戏 TLS 连接；4399 平台 HTTPS 仍走系统证书校验（见 auth4399.auth_openers）。
GAME_TLS_SERVER_NAME = "g2-zm5.4399zmxy.com"
# 游戏证书是 2017 年签发的自签名证书（已过期），无法用证书链校验，改为固定指纹。
GAME_TLS_PINS = ("3bb7714dd2bdc2ad55e6548aae8d401cb66e68d6c8e062f2693fc1f293a2d5c9",)

PREFIX = "dpapi:"
PLAIN = "plain:"  # 手机包（python -m zmxy.run export）：密码只做 base64，谁拿到文件谁就能看到
WEEKLY_WIDE = frozenset({"alliance"})  # 可以开“多存档”的账号级任务：每周几各用哪个存档（用户指定：联盟贡献）


def parse_clock(text: Any) -> int | None:
    """“时:分”（如 20:30，分钟写两位）→ 当天的第几分钟；写得不对 = None。"""
    m = re.fullmatch(r"(\d{1,2})[:：](\d{2})", str(text or "").strip())
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        return None
    return int(m[1]) * 60 + int(m[2])


def seal(text: str) -> str:
    if not text:
        return ""
    if os.name != "nt":  # 手机等非 Windows（python -m zmxy.run）：没有 DPAPI，只能编码存（手机包本来就是明文导出的）
        return PLAIN + base64.b64encode(text.encode()).decode()
    return PREFIX + base64.b64encode(dpapi(text.encode(), protect=True)).decode()


def unseal(text: str) -> str:
    """解不开（换了 Windows 用户）或不是密文时返回空串，**不**覆盖原值。"""
    if text.startswith(PLAIN):
        try:
            return base64.b64decode(text[len(PLAIN):]).decode()
        except ValueError:
            return ""
    if not text.startswith(PREFIX):
        return ""
    try:
        return dpapi(base64.b64decode(text[len(PREFIX):]), protect=False).decode()
    except (OSError, ValueError, ImportError, AttributeError, TypeError):  # 后三个：不是 Windows，没有 DPAPI
        return ""


def settings_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "Zmxy5Next" / "settings.json"


def to_client_config(mapping: dict[str, Any]) -> p.ClientConfig:
    """游戏连接的统一配置：自签名证书 + 域名 SNI + 证书指纹固定。"""
    from . import protocol as p
    return replace(
        p.ClientConfig.from_mapping({**mapping, "tls_verify": False, "tls_server_name": GAME_TLS_SERVER_NAME}),
        tls_pins=GAME_TLS_PINS,
    )


# ---- “登录名 + 存档”：设置里有四种写法（格式不改），拼和拆都走这一对函数
#   "#"：“登录名#存档”（定时重试、今天已做满、狗卡记录；存档空着 = 账号级部分）；"|"：“登录名|存档”（选的徒弟）；
#   "pair"：[登录名, 存档]（以前定时表手动加的行）；"dict"：{"user": 登录名, "slot": 存档, …}（排队的定时项、狗卡名单）。
def login_key(user: str, slot: int | None, form: str = "#") -> Any:
    if form == "pair":
        return [user, slot]
    if form == "dict":
        return {"user": user, "slot": slot}
    return f"{user}{form}{slot or ''}"


def split_login(value: Any, form: str = "#") -> tuple[str, int | None]:
    """login_key 反过来：(登录名, 存档)；不是这种写法 → ("", None)，存档不是 1-8 → 存档 None。"""
    if form == "pair":
        user, slot = (value[0], value[1] if len(value) > 1 else None) if isinstance(value, list) and value else ("", None)
    elif form == "dict":
        user, slot = (value.get("user"), value.get("slot")) if isinstance(value, dict) else ("", None)
    elif isinstance(value, str) and form in value:
        user, _, raw = value.rpartition(form)
        slot = int(raw) if re.fullmatch(r"[1-8]", raw) else None
    else:
        user, slot = "", None
    return (user if isinstance(user, str) else ""), (slot if is_slot(slot) else None)


def _put_login(value: Any, new: str, form: str) -> Any:
    """把 value 里的登录名换成 new，存档和别的字段不动。"""
    if form == "user":
        return new
    if form == "pair":
        return [new, *value[1:]]
    if form == "dict":
        return {**value, "user": new}
    return new + form + value.rpartition(form)[2]


def _owner(value: Any, form: str) -> str:
    return (value if isinstance(value, str) else "") if form == "user" else split_login(value, form)[0]


# 按登录名记的表：改登录名（rename_login）、删账号（delete_account）都按这张清单走，新加按登录名记的设置要登记在这里。
# （说明, 位置, 登录名在哪, 写法）。位置里 "*" = 下面的每一项；登录名在 "keys" = 字典的键、"items" = 列表的元素、"value" = 这一格本身；
# 写法见 login_key（"user" = 只有登录名）。
LOGIN_TABLES: tuple[tuple[str, tuple[str, ...], str, str], ...] = (
    ("账号级任务设置", ("wide",), "keys", "user"),
    ("账号级状态", ("account_profiles",), "keys", "user"),
    ("定时项参加的账号", ("global", "*", "accounts"), "keys", "user"),
    ("定时重试", ("global", "*", "retry"), "keys", "#"),
    ("定时今天已做满", ("global", "*", "done", "full"), "items", "#"),
    ("以前定时表手动加的行", ("global", "rows"), "items", "pair"),  # 现在没有这张表了，但设置里还留着：不处理的话，只导出一个账号的手机包会带出别的登录名
    ("联盟Boss开打时间", ("global", "union_boss", "seen"), "keys", "#"),
    ("联盟Boss做过的场", ("global", "union_boss", "done"), "keys", "#"),
    ("联盟Boss到点等排队", ("global", "union_boss", "fire"), "items", "#"),
    ("排队没开始的定时项", ("timer_pending",), "items", "dict"),
    ("停止时放着的定时项", ("timer_held",), "items", "dict"),
    ("狗卡轮转名单", ("dog_pool", "members"), "items", "dict"),
    ("左栏记住的存档", ("ui", "slots"), "keys", "user"),
    ("左栏选中的账号", ("ui", "account"), "value", "user"),
    ("导出手机技能选过的账号", ("phone_export", "accounts"), "items", "user"),
    ("别的存档选的徒弟", ("accounts", "*", "saves", "*", "options", "*", "student"), "value", "|"),
    ("账号级任务选项里的徒弟", ("wide", "*", "*", "options", "*", "student"), "value", "|"),
)


def _spots(node: Any, path: tuple[str, ...]) -> Iterable[tuple[dict[str, Any], str]]:
    """位置 path 上的每一格：(所在的字典, 键)。没有的不建。"""
    head, rest = path[0], path[1:]
    if head == "*":
        kids = list(node.values()) if isinstance(node, dict) else list(node) if isinstance(node, list) else []
        for kid in kids:
            yield from _spots(kid, rest)
    elif isinstance(node, dict) and head in node:
        if rest:
            yield from _spots(node[head], rest)
        else:
            yield node, head


def _retarget(data: dict[str, Any], old: str, new: str | None) -> None:
    """按 LOGIN_TABLES 改 old 的记录：new = None 删掉；否则换成 new，new 下原来就有的（删掉的账号留下的）先清掉。
    字典、列表原地改（界面上的 acc_slots 就是 ui.slots 这个字典本身）。"""
    gone = {old} if new is None else {new}
    for _what, path, where, form in LOGIN_TABLES:
        for parent, key in list(_spots(data, path)):
            rows = parent[key]
            if where == "value":
                owner = _owner(rows, form)
                if owner in gone:
                    parent.pop(key)
                elif owner == old:
                    parent[key] = _put_login(rows, new, form)
            elif where == "keys" and isinstance(rows, dict):
                kept = {(_put_login(k, new, form) if _owner(k, form) == old else k): v for k, v in rows.items() if _owner(k, form) not in gone}
                rows.clear()
                rows.update(kept)
            elif where == "items" and isinstance(rows, list):
                rows[:] = [_put_login(r, new, form) if _owner(r, form) == old else r for r in rows if _owner(r, form) not in gone]


def write_file(target: Path, text: str) -> None:
    """先写临时文件、确实写进硬盘，再换上：写到一半断电，旧文件还是好的。
    别的程序正读着 target 时 Windows 不让换（PermissionError：杀毒、备份、每分钟唤起的定时进程），稍等再换，见 swap_in。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    swap_in(tmp, target)


def swap_in(tmp: Path, target: Path) -> None:
    """tmp 换成 target；target 正被短暂占用就等一下再试，一直占着才报错。"""
    for delay in (.02, .05, .1, .2, .4):
        try:
            return os.replace(tmp, target)
        except PermissionError:
            time.sleep(delay)
    os.replace(tmp, target)


def keep_only(data: dict[str, Any], users: set[str]) -> None:
    """设置 data 里按登录名记的（LOGIN_TABLES）只留 users 的，原地改；账号条目本身由调用方处理。"""
    for _what, path, where, form in LOGIN_TABLES:
        for parent, key in list(_spots(data, path)):
            rows = parent[key]
            if where == "value":
                if _owner(rows, form) not in {"", *users}:  # "" = 没选
                    parent.pop(key)
            elif where == "keys" and isinstance(rows, dict):
                parent[key] = {k: v for k, v in rows.items() if _owner(k, form) in users}
            elif where == "items" and isinstance(rows, list):
                parent[key] = [r for r in rows if _owner(r, form) in users]


class StoreUnreadable(OSError):
    """设置文件在、但读不了（被杀毒 / 备份软件独占等）。不能当成没有设置接着用：下次保存会用空设置盖掉全部账号。"""


class Store:
    READ_TRIES = 5  # 设置文件被别的程序短暂占用时多读几次（每次隔 0.2 秒），还不行才报错

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or settings_path()
        self.data: dict[str, Any] = {"accounts": []}
        self.load()

    def load(self) -> None:
        for attempt in range(self.READ_TRIES):
            try:
                raw = self.path.read_bytes()
                break
            except FileNotFoundError:
                return  # 第一次用：没有设置
            except OSError as exc:
                if attempt == self.READ_TRIES - 1:
                    raise StoreUnreadable(f"设置文件读不了（{exc}），可能正被杀毒或备份软件占用。"
                                          f"为了不把账号设置盖掉，这次没有打开；稍后再试。文件：{self.path}") from exc
                time.sleep(0.2)
        try:
            loaded = json.loads(raw.decode("utf-8"))
        except ValueError:
            loaded = None
        if isinstance(loaded, dict) and isinstance(loaded.get("accounts"), list):
            self.data = loaded
        elif raw.strip():  # 文件在但读不懂：下一次保存会用空设置盖掉它，先留一份，账号和密文还能找回来
            try:
                self.path.with_suffix(".bad").write_bytes(raw)
            except OSError:
                pass

    def save(self) -> None:
        write_file(self.path, json.dumps(self.data, ensure_ascii=False, indent=2))

    @property
    def accounts(self) -> list[dict[str, Any]]:
        return self.data["accounts"]

    def set_secret(self, acc: dict[str, Any], field: str, plain: str) -> None:
        acc[field] = seal(plain)

    def get_secret(self, acc: dict[str, Any], field: str) -> str:
        return unseal(str(acc.get(field, "")))

    # ---- 存档：同一登录账号的各存档设置互不共用（账号级任务除外，见下）
    @staticmethod
    def save_cfg(acc: dict[str, Any], slot: int) -> dict[str, Any]:
        """该存档的设置 {"tasks", "options", "no_pickup", "profile"}；没有就建一份空的。"""
        return acc.setdefault("saves", {}).setdefault(str(slot), {})

    @staticmethod
    def save_view(acc: dict[str, Any], slot: int) -> dict[str, Any]:
        """只读取：没有就返回空字典，不创建。"""
        return (acc.get("saves") or {}).get(str(slot)) or {}

    @staticmethod
    def reset_save(acc: dict[str, Any], slot: int) -> None:
        """该存档的勾选、选项、不拾取、断点回到默认，读取到的角色信息（profile：羽毛、时光之舟、幻兽等）也清掉（用户要求）。账号级任务设置不动。"""
        Store.save_view(acc, slot).clear()

    def reset_account(self, acc: dict[str, Any]) -> None:
        """整个账号回到默认：它的每个存档（同 reset_save，读取到的角色信息也清掉）+ 账号级任务的设置（开关、执行存档、选项）。登录信息和备注名不动。"""
        for key in list(acc.get("saves") or {}):
            self.reset_save(acc, int(key))
        (self.data.get("wide") or {}).pop(acc.get("username", ""), None)
        profiles = self.data.get("account_profiles")
        if isinstance(profiles, dict):
            profiles.pop(acc.get("username", ""), None)

    def rename_login(self, old: str, new: str) -> None:
        """改了账号的 4399 登录名：按登录名记的设置（LOGIN_TABLES 里的每张表）全部挪到新名字上，账号条目自己的 username 也改掉（调用方负责 save）。
        新名字已经是别的账号的 → ValueError，什么都不改。新名字下原来就有的（删掉的账号留下的）清掉，不挂到这个账号上
        （别的存档选的徒弟指着它的也清掉，不变成这个账号）。账号条目里旧账号的登录 Cookie 清掉。"""
        if not old or not new or old == new:
            return
        if any(a.get("username") == new for a in self.accounts):
            raise ValueError(f"账号 {new} 已经添加过了")
        for acc in self.accounts:
            if acc.get("username") == old:
                acc["username"] = new
                acc.pop("cookie", None)  # 旧账号的登录 Cookie：留着下次登录会带上别人的登录状态
        _retarget(self.data, old, new)

    def delete_account(self, acc: dict[str, Any]) -> None:
        """删掉这个账号条目（调用方负责 save）。同一登录名没有别的条目了，就按 LOGIN_TABLES 把这个登录名的记录全部清掉
        （账号级任务、定时、狗卡名单、记住的存档、别人选它当徒弟……）：之后再加回同一个 4399 账号是新的，旧设置不会“复活”。"""
        del self.accounts[next(i for i, a in enumerate(self.accounts) if a is acc)]
        user = acc.get("username")
        if isinstance(user, str) and user and not any(a.get("username") == user for a in self.accounts):
            _retarget(self.data, user, None)

    # ---- 账号资料：“添加 / 编辑账号”框和命令行 account add / edit 共用
    ACCOUNT_FIELDS = ("name", "username", "password", "second_password")
    SECRET_FIELDS = ("password", "second_password")

    @staticmethod
    def new_account(default_tasks: Iterable[str]) -> dict[str, Any]:
        """新账号的默认内容（还没加进列表，write_account 时才加）：存档 1 勾上默认任务（default_tasks：默认勾上的普通任务）。"""
        return {"saves": {"1": {"tasks": list(default_tasks)}}}

    def write_account(self, acc: dict[str, Any], sets: dict[str, str]) -> str | None:
        """先全部查完再写：sets 是要改的资料（name 备注名、username 4399 账号、password / second_password 明文，加密存），没写的不动。
        错了返回提示文字、什么都不改；对了写进 acc（改了登录名：按登录名记的设置跟着走，见 rename_login），
        acc 还不在账号列表里就加到最后（调用方负责 save）。
        执行项的结果、断点、读取到的角色信息按 4399 账号 + 存档找回（不看备注名）；账号级任务的设置也按 4399 账号存：重了就会写到别的账号上。
        备注名不能重：日志的账号列、命令行按备注名找账号都靠它分开。"""
        username = str(sets.get("username", acc.get("username", "")) or "").strip()
        if not username:
            return "请填写 4399 账号"
        others = [a for a in self.accounts if a is not acc]
        if any(a.get("username") == username for a in others):
            return f"账号 {username} 已经添加过了"
        name = str(sets.get("name", acc.get("name", "")) or "").strip() or username
        if any(self.label(a) == name for a in others):
            return f"备注名“{name}”和别的账号重复了，请换一个"
        if len(str(sets.get("second_password") or "")) > 6:
            return "二级密码最多 6 位"
        old = acc.get("username")
        if old and old != username:
            self.rename_login(old, username)
        acc["username"], acc["name"] = username, name
        for key in self.SECRET_FIELDS:
            if key in sets:
                self.set_secret(acc, key, str(sets[key] or ""))
        if not any(a is acc for a in self.accounts):
            self.accounts.append(acc)
        return None

    def account_profile(self, username: str) -> dict[str, Any]:
        """登录账号级状态；同一账号的多个存档共用，存档重置不会清掉。"""
        profiles = self.data.setdefault("account_profiles", {})
        if not isinstance(profiles, dict):
            profiles = self.data["account_profiles"] = {}
        profile = profiles.setdefault(username, {})
        if not isinstance(profile, dict):
            profile = profiles[username] = {}
        return profile

    @staticmethod
    def active_slots(acc: dict[str, Any]) -> list[int]:
        """勾选了任务的存档编号（升序）。"""
        return sorted(int(k) for k, v in (acc.get("saves") or {}).items() if v.get("tasks"))

    # ---- 断点：暂停（如背包满）时，每个存档各记自己还没做完的任务；点“继续”只跑这些
    @staticmethod
    def label(acc: dict[str, Any]) -> str:
        """界面和日志里显示的账号名：备注名，没有才退回 4399 账号。"""
        return acc.get("name") or acc.get("username", "?")

    @staticmethod
    def slot_name(label: str, slot: int) -> str:
        """普通执行项的名字（日志里的账号列）：只用来显示，找回是哪个存档靠 Account.key（见 target）。"""
        return f"{label} · 存档 {slot}"

    @staticmethod
    def wide_name(label: str, record: int) -> str:
        return f"{label} · 账号级 · 存档 {record}"

    def _saves_of(self, only: tuple[dict[str, Any], int] | None) -> list[Any]:
        return [self.save_view(*only)] if only else [sv for acc in self.accounts for sv in (acc.get("saves") or {}).values()]

    def switch_off(self, task_ids: Iterable[str], only: tuple[dict[str, Any], int] | None = None) -> None:
        """把这些任务的开关关掉（活动页：活动已结束）；只改这一次，不锁定。
        默认所有账号、所有存档；only=(账号, 存档) 只关这一个存档（云梯走到终点是按存档算的）。"""
        off = set(task_ids)
        for sv in self._saves_of(only):
            if isinstance(sv, dict) and off.intersection(sv.get("tasks", ())):
                sv["tasks"] = [t for t in sv["tasks"] if t not in off]

    REOPEN_ON = "limited_reopen"  # 存档里：活动页“自动打开活动”开关（默认关；按存档，用户 2026-12-15）
    AUTO_OPENED = "auto_opened"  # 存档里：{活动 id: 自动打开时的服务器时间}，同一次活动只自动打开一回（results.auto_open）

    def reopen_on(self, acc: dict[str, Any] | None, slot: int) -> bool:
        return acc is not None and self.save_view(acc, slot).get(self.REOPEN_ON) is True

    def set_reopen(self, acc: dict[str, Any], slot: int, on: bool) -> None:
        sv = self.save_cfg(acc, slot)
        if on:
            sv[self.REOPEN_ON] = True
        else:
            sv.pop(self.REOPEN_ON, None)
            sv.pop(self.AUTO_OPENED, None)  # 再打开这个开关 = 重新来过，进行中的全部打开

    # 存档里断点用的键：没做完的任务、已打完的次数、结果未知要先核对的任务（只有手机执行会标，见 run.py）。
    # 断点里不另记选项：执行用的选项（命令行 键=值、时光之舟兑换等）都已存进设置，接着做照设置里的。
    RESUME_UNSURE = "resume_unsure"
    RESUME_KEYS = ("resume", "resume_done", RESUME_UNSURE)

    def target(self, key: tuple[str, int, bool]) -> tuple[dict[str, Any], int] | None:
        """执行项的 Account.key（登录名, 存档, 是否账号级）→ (账号条目, 存档)：结果写回、断点都靠它找回是哪个存档
        （账号级的写回它执行的那个存档，和普通的一样）。按登录名找，不看备注名：执行中改了备注名照样写对。找不到 = None。"""
        user, slot = key[0], key[1]
        if not is_slot(slot):
            return None
        acc = next((a for a in self.accounts if a.get("username") == user), None)
        return None if acc is None else (acc, slot)

    def key_name(self, key: tuple[str, int, bool]) -> str:
        """Account.key 给人看的名字：现在的备注名 · 存档 n（账号已删 = 登录名）。只用来显示。"""
        found = self.target(key)
        return self.slot_name(self.label(found[0]) if found else str(key[0]), key[1])

    def add_resume(self, acc: dict[str, Any], slot: int, tasks: list[str]) -> None:
        cfg = self.save_cfg(acc, slot)
        cfg["resume"] = list(dict.fromkeys([*cfg.get("resume", ()), *tasks]))

    def add_progress(self, acc: dict[str, Any], slot: int, task: str, progress: dict[str, int]) -> None:
        self.save_cfg(acc, slot).setdefault("resume_done", {})[task] = dict(progress)

    def drop_resume(self, acc: dict[str, Any], slot: int, task: str) -> bool:
        """把这一项从断点划掉（连同它的已完成次数、结果未知）；断点空了就整个清掉。返回有没有改。"""
        sv = self.save_view(acc, slot)
        if task not in sv.get("resume", ()):
            return False
        sv["resume"] = [t for t in sv["resume"] if t != task]
        (sv.get("resume_done") or {}).pop(task, None)
        if task in sv.get(self.RESUME_UNSURE, ()):
            sv[self.RESUME_UNSURE] = [t for t in sv[self.RESUME_UNSURE] if t != task]
        if not sv["resume"]:
            for key in self.RESUME_KEYS:
                sv.pop(key, None)
        return True

    def mark_unsure(self, acc: dict[str, Any], slot: int, task: str) -> bool:
        """断点里的这一项标成结果未知：接着做之前要用户在游戏里核对、明确确认（不在断点里的不标：接着做本来就不会重做它）。返回有没有改。"""
        sv = self.save_view(acc, slot)
        if task not in sv.get("resume", ()) or task in sv.get(self.RESUME_UNSURE, ()):
            return False
        sv.setdefault(self.RESUME_UNSURE, []).append(task)
        return True

    def unsure_items(self, username: str | None = None) -> list[tuple[dict[str, Any], int, str]]:
        """断点里标了结果未知的项 [(账号条目, 存档, 任务)]；username：只要这个登录账号的。"""
        out = []
        for acc in self.accounts:
            if username is not None and acc.get("username") != username:
                continue
            for key, sv in sorted((acc.get("saves") or {}).items(), key=lambda kv: int(kv[0])):
                left = sv.get("resume") or ()
                out += [(acc, int(key), t) for t in sv.get(self.RESUME_UNSURE) or () if t in left]
        return out

    def clear_resumes(self, users: Iterable[str] | None = None) -> None:
        """清掉断点。users：只清这几个登录账号的（手机执行：别的账号断点里的“结果未知”得留着，清掉了接着做会重发）；
        None = 全部账号（电脑上每次开始都这样，用户定的）。"""
        users = None if users is None else set(users)
        for acc in self.accounts:
            if users is not None and acc.get("username") not in users:
                continue
            for sv in (acc.get("saves") or {}).values():
                for key in self.RESUME_KEYS:
                    sv.pop(key, None)

    def has_resume(self) -> bool:
        return any(sv.get("resume") for acc in self.accounts for sv in (acc.get("saves") or {}).values())

    def resume_accounts(self, wide: dict[str, bool],
                        saver: Callable[[dict[str, Any]], Callable[[str], None]]) -> list[Account]:
        """按各存档的断点生成执行项（账号级任务排在普通存档任务之前）。"""
        normal: list[Account] = []
        wide_items: list[Account] = []
        for acc in self.accounts:
            for key, sv in sorted((acc.get("saves") or {}).items(), key=lambda kv: int(kv[0])):
                left = sv.get("resume") or []
                if not left:
                    continue
                base = self.to_account(acc, saver(acc), int(key))
                if plain := [t for t in left if t not in wide]:
                    normal.append(replace(base, tasks=tuple(plain), options=self._resumed(base.options, plain, sv)))
                if account_wide := [t for t in left if t in wide]:
                    options = self._resumed(self.wide_options(acc.get("username", ""), account_wide), account_wide, sv)
                    wide_items.append(replace(base, name=self.wide_name(self.label(acc), int(key)), tasks=tuple(account_wide),
                                              options=options, tidy=None, wide=True))
        return wide_items + normal

    @staticmethod
    def _resumed(options: dict[str, Any], tids: list[str], sv: dict[str, Any]) -> dict[str, Any]:
        """断点里这些任务的选项：设置里存的，带上暂停前已打完的次数（resume_done：继续时从设置的次数里扣掉）。"""
        done_of = sv.get("resume_done") or {}
        out = dict(options)
        for tid in tids:
            if done := done_of.get(tid):
                out[tid] = {**out.get(tid, {}), "resume_done": done}
        return out

    def run_accounts(self, acc: dict[str, Any], on_cookie: Callable[[str], None] | None = None,
                     slots: list[int] | None = None) -> list[Account]:
        """每个要执行的存档生成一个执行项（slots 缺省 = 勾选了任务的存档）。"""
        return [self.to_account(acc, on_cookie, slot) for slot in (self.active_slots(acc) if slots is None else slots)]

    # ---- 账号级任务（联盟贡献、VIP 礼包、师徒授课/学艺）：按登录账号保存，同账号各存档共用（用户明确要求），存档独立选择
    def wide_cfg(self, username: str, task_id: str, default_on: bool = False) -> dict[str, Any]:
        """{"on": 是否执行, "record": 存档 1-8}（多存档另有 "multi"、"week"，见 wide_record）。没有就按默认值建一份。"""
        return self.data.setdefault("wide", {}).setdefault(username, {}).setdefault(
            task_id, {"on": default_on, "record": 1})

    @staticmethod
    def wide_record(cfg: dict[str, Any], weekday: int | None = None) -> int:
        """账号级任务今天在哪个存档执行：开了“多存档”就按星期几取 ``cfg["week"]``（周一…周日各一个 1-8），否则 ``cfg["record"]``。
        weekday：0 = 周一；缺省 = 服务器时间的今天。"""
        week = cfg.get("week")
        if cfg.get("multi") and isinstance(week, list) and len(week) == 7:
            day = servertime.clock().weekday() if weekday is None else weekday
            if is_slot(week[day]):
                return week[day]
        return int(cfg.get("record") or 1)

    def wide_options(self, username: str, tids: list[str] | tuple[str, ...]) -> dict[str, Any]:
        """账号级任务的选项：存在登录账号上，各存档通用。"""
        out: dict[str, Any] = {}
        for t in tids:
            cfg = self.wide_cfg(username, t)
            o = dict(cfg.get("options", {}).get(t, {}))
            if cfg.get("claim_record"):  # 护送经书的领奖存档
                o["claim_record"] = cfg["claim_record"]
            if o:
                out[t] = o
        return deepcopy(out)

    def reset_one_shot_toggles(self, acc: dict[str, Any], slot: int, task_id: str,
                               keys: Iterable[str], *, account_wide: bool = False) -> bool:
        """把任务本次执行用过的一次性开关重置为关闭；返回设置是否有变化。"""
        if account_wide:
            wide = self.data.get("wide")
            user_cfg = wide.get(str(acc.get("username", ""))) if isinstance(wide, dict) else None
            cfg = user_cfg.get(task_id) if isinstance(user_cfg, dict) else None
        else:
            cfg = self.save_view(acc, slot)
        options = cfg.get("options") if isinstance(cfg, dict) else None
        task_options = options.get(task_id) if isinstance(options, dict) else None
        if not isinstance(task_options, dict):
            return False
        changed = False
        for key in keys:
            if task_options.get(key):
                task_options[key] = False
                changed = True
        return changed

    def wide_accounts(self, entries: list[dict[str, Any]], wide: dict[str, bool],
                      saver: Callable[[dict[str, Any]], Callable[[str], None]], only: str | None = None) -> list[Account]:
        """从 entries 涉及的每个登录账号生成账号级任务的执行项：同一登录账号 + 同一存档的任务合成一项。
        only：只做这一个任务（忽略开关）。"""
        out: list[Account] = []
        done: set[str] = set()
        for acc in entries:
            user = acc.get("username", "")
            if user in done:
                continue
            done.add(user)
            by_record: dict[Any, list[str]] = {}
            for tid, default_on in wide.items():
                cfg = self.wide_cfg(user, tid, default_on)
                if tid == only or (only is None and cfg["on"]):
                    by_record.setdefault(self.wide_record(cfg), []).append(tid)
            for record, tids in by_record.items():
                base = self.to_account(acc, saver(acc), int(record))
                out.append(replace(base, name=self.wide_name(self.label(acc), int(record)), tasks=tuple(tids), options=self.wide_options(user, tids),
                                   tidy=None, wide=True))
        return out

    def peer_resolver(self, saver: Callable[[dict[str, Any]], Callable[[str], None]]) -> Callable[[str, int], Account | None]:
        """按（登录名, 存档）找账号：师徒试炼要同时登录师傅和徒弟两个账号。saver(账号条目) 给出保存 Cookie 的回调。"""
        def find(username: str, slot: int) -> Account | None:
            for acc in self.accounts:
                if acc.get("username") == username and 1 <= int(slot) <= 8:
                    return self.to_account(acc, saver(acc), int(slot))
            return None
        return find

    @staticmethod
    def tidy_every(sv: dict[str, Any]) -> int | None:
        """存档的同物归库设置 {"on", "every"} → Account.tidy（关 = None）。"""
        cfg = sv.get("tidy")
        if not isinstance(cfg, dict) or not cfg.get("on"):
            return None
        every = cfg.get("every", 0)
        return every if whole(every, 0) else 0

    def dog_pool(self) -> dict[str, Any]:
        """狗卡轮转的设置（全局，不分存档）：{"members": [{"user", "slot", "hub"}]}。"""
        got = self.data.get("dog_pool")
        if not isinstance(got, dict):
            got = self.data["dog_pool"] = {"members": []}
        if not isinstance(got.get("members"), list):
            got["members"] = []
        return got

    def _with_dog_pool(self, options: dict[str, Any]) -> dict[str, Any]:
        """把狗卡轮转的全局设置和各参加存档的名字带进任务选项（任务在哪个存档上跑都要知道全部参加的号）。"""
        pool = self.data.get("dog_pool")
        if isinstance(pool, dict) and pool.get("members"):
            names = {}
            for m in pool["members"]:
                acc = next((a for a in self.accounts if isinstance(m, dict) and a.get("username") == m.get("user")), None)
                if acc is not None and isinstance(m.get("slot"), int):
                    names[login_key(m["user"], m["slot"])] = self.slot_name(self.label(acc), m["slot"])
            options.setdefault("double11_dog", {}).update(pool=deepcopy(pool), labels=names)
        return options

    def login_account(self, acc: dict[str, Any], on_cookie: Callable[[str], None] | None = None, slot: int = 1) -> Account:
        """只带登录信息的执行项（没有任务和选项）：只读 acc 自己的几个字段，不碰设置里别的东西，工作线程里也能调。"""
        from .core import Account
        mapping = {
            "username": acc.get("username", ""),
            "password": self.get_secret(acc, "password"),
            "second_password": self.get_secret(acc, "second_password"),
            "cookie": self.get_secret(acc, "cookie"),
            "record_index": int(slot) - 1,
        }
        return Account(name=self.slot_name(self.label(acc), slot), config=to_client_config(mapping), on_cookie=on_cookie)

    def to_account(self, acc: dict[str, Any], on_cookie: Callable[[str], None] | None = None, slot: int = 1) -> Account:
        """某个存档的执行项。slot：界面 1-8。"""
        sv = self.save_view(acc, slot)
        return replace(
            self.login_account(acc, on_cookie, slot),
            tasks=tuple(sv.get("tasks", ())),
            options=self._with_dog_pool(deepcopy(sv.get("options", {}))),
            no_pickup=frozenset(sv.get("no_pickup", ())),
            tidy=self.tidy_every(sv),
            tidy_full=self.tidy_every(sv) is not None,
            account_profile=self.account_profile(str(acc.get("username", ""))),
        )
