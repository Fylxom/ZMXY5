"""只读游戏数据表。所有功能都从 ``basic/`` 读取，不得在别处另存副本
（唯一的例外：测试用的快照 ``tests/tables/``，由 ``tools/test_tables.py`` 生成，程序不读它）。

    from zmxy import data
    dungeon = data.table("Dungeon")      # {id字符串: 记录}
    row = data.row("Prop", 101045121)    # 单条记录，不存在返回 None

* 按**表名**查找（文件名去掉 ``0082_`` 这类编号前缀），换版本时编号变化不影响代码；
* 每张表只读一次盘、常驻内存（查表是热点，不再每次 stat 文件）；一版数据表目录里的文件不会改，换版本走 ``use()`` 清缓存；
* ``row`` / ``slim`` 只用几行时不解析整张表：先扫一遍记下每一行在文件里的位置（见 ``_Lines``），用到哪行解析哪行；
* 返回对象是共享缓存，**只读**，不要修改。运行时状态、账号数据不能放进来。
"""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Iterator, Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

BASE_ROOT = Path(__file__).resolve().parents[1] / "basic"

_NUM_PREFIX = re.compile(r"^\d+_")
VERSION_DIR = re.compile(r"^cg1_(\d{8})_(\d+)_extracted$")


def latest_root(base: Path = BASE_ROOT) -> Path:
    """``basic/`` 里最新一版数据表目录（cg1_<日期>_<序号>_extracted）；一个都没有时返回预期路径，读表时再报错。"""
    found = [(m.groups(), p) for p in (base.iterdir() if base.exists() else []) if p.is_dir() and (m := VERSION_DIR.match(p.name))]
    return max(found, key=lambda x: (x[0][0], int(x[0][1])))[1] if found else base / "cg1_unknown_extracted"


TABLE_ROOT = latest_root()


CLIENT_NAME = re.compile(r"^v(\d+)(\w*)\.swf$")  # v4740.swf；别的造梦页面出现过带字母后缀的（v5842a），也认


def client_key(name: str) -> tuple[int, str] | None:
    m = CLIENT_NAME.match(name)
    return (int(m.group(1)), m.group(2)) if m else None


def latest_client(base: Path = BASE_ROOT) -> Path:
    """``basic/`` 里版本号最大的主客户端 v<版本号>.swf；一个都没有时返回预期路径。"""
    found = [(key, p) for p in (base.iterdir() if base.exists() else []) if p.is_file() and (key := client_key(p.name))]
    return max(found)[1] if found else base / "v0.swf"


CLIENT_SWF = latest_client()


def use_client(path: Path) -> None:
    global CLIENT_SWF
    CLIENT_SWF = path


# 打包后的程序自动换了新一版数据表时：打包时带的那一版（代码验证过的）。读每张表时和它比结构，变了就报错（见 schema）。
# 源码运行 / 没换表时是 None，不比。
BASELINE_ROOT: Path | None = None
_checked: dict[str, str] = {}  # 表名 → 结构问题（空串 = 没问题）
_passed: dict[str, list[int]] = {}  # 比过没问题的表 → 当时文件的 [大小, 修改时间]；存进 PASSED，下次运行不用再比
PASSED = ".checked.json"  # 放在新表自己的目录里，删旧版时跟着一起没
_used: set[str] = set()  # 这次运行里用过的表（换表也不清）：下好新的一版时先比它们，见 check_ahead
_switching = threading.Lock()  # 换表和记比较结果不能同时做：后台刚比完旧的那一版，不能记到新换上的头上


def use(root: Path, baseline: Path | None = None) -> None:
    """切换到另一版数据表（启动时同步到新版后调用）；清掉按目录/文件缓存的内容。
    baseline：代码验证过的那一版；给了就在读每张表时比结构，不一致的表读取时报 DataError。"""
    global TABLE_ROOT, BASELINE_ROOT
    with _switching:
        TABLE_ROOT = root
        BASELINE_ROOT = baseline if baseline is not None and baseline != root else None
        _checked.clear()
        _passed.clear()
        _index.cache_clear()
        if BASELINE_ROOT is not None:
            _load_passed()
    _tables.clear()
    _lines.clear()
    for fn in _derived:
        fn.cache_clear()


_derived: list[Any] = []


def cached(fn):
    """由数据表算出来的结果用它缓存（不限大小）；换数据表（``use``）时一并清空，不会留着旧表的结果。"""
    wrapped = lru_cache(maxsize=None)(fn)
    _derived.append(wrapped)
    return wrapped


class DataError(LookupError):
    pass


@lru_cache(maxsize=4)
def _index(root: str) -> dict[str, str]:
    found: dict[str, str] = {}
    with os.scandir(root) as entries:  # 是不是文件，列目录时系统已经一起给了，不用逐个再问（400 多个文件约 20 毫秒）
        for entry in entries:
            if entry.is_file():
                found[_NUM_PREFIX.sub("", os.path.splitext(entry.name)[0]).lower()] = entry.path
    return found


def path_of(name: str) -> Path:
    """表名 -> 文件路径。name 可带或不带扩展名，大小写不敏感。"""
    try:
        path = Path(_index(str(TABLE_ROOT))[_key(name)])
    except (KeyError, FileNotFoundError) as exc:
        raise DataError(f"数据表不存在：{name}（目录 {TABLE_ROOT}）") from exc
    _used.add(_key(name))
    return path


_tables: dict[tuple[Path, str], Any] = {}  # (数据表目录, 调用方给的表名) → 内容


def _key(name: str) -> str:
    return _NUM_PREFIX.sub("", Path(name).stem if "." in name else name).lower()


def _stamp(root: Path, key: str) -> list[int] | None:
    path = _index(str(root)).get(key)
    try:
        info = os.stat(path) if path else None
    except OSError:
        return None
    return [info.st_size, info.st_mtime_ns] if info else None


def _load_passed() -> None:
    """以前运行时比过、没问题的表直接算比过。2026-12-23 实测：不存的话，游戏更新后的一周里打包版每次打开都要把十几张表
    新旧两版整张读出来再比，建窗口从 0.2 秒变成 1.35 秒。只认同一个自带版本（路径里有构建时间）、同一套规则、文件没动过的。"""
    from . import schema
    try:
        saved = json.loads((TABLE_ROOT / PASSED).read_text(encoding="utf-8"))
        if saved["baseline"] == str(BASELINE_ROOT) and saved["rule"] == schema.RULE:
            _passed.update({key: stamp for key, stamp in saved["tables"].items() if stamp is not None and stamp == _stamp(TABLE_ROOT, key)})
            _checked.update(dict.fromkeys(_passed, ""))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):  # 没有、写坏了：照常比
        pass


def _save_passed(root: Path, baseline: Path | None, tables: dict[str, list[int]]) -> None:
    """只记没问题的：有问题的每次都重新比，免得一次误判一直挡着。"""
    from . import schema
    temp = root / f"{PASSED}.{os.getpid()}.tmp"
    try:
        temp.write_text(json.dumps({"baseline": str(baseline), "rule": schema.RULE, "tables": tables}), encoding="utf-8")
        temp.replace(root / PASSED)
    except OSError:  # 存不了只是下次再比一遍
        pass


def check_ahead(root: Path, baseline: Path) -> None:
    """（后台线程里）root 是新下好、还没换上的那一版：这次运行里用过的表先和 baseline 比好记下来，换上时就不用在界面线程里比
    （2026-12-23 实测 15 张：换表重建窗口 1.4 秒，窗口一直卡着；先比好是 0.3 秒）。有问题的不记，真用到时照常比、照常报错。
    只认参数给的两个目录，不看也不改现在用着的那一版的结果：比到一半界面换了表，两边都不会记错。"""
    passed: dict[str, list[int]] = {}
    for key in sorted(_used):
        if (stamp := _stamp(root, key)) is None:  # 新的一版没有这张表
            continue
        try:
            value = json.loads(Path(_index(str(root))[key]).read_text(encoding="utf-8"))
        except (OSError, ValueError):  # 读不出来的、不是 JSON 的：留给用到它的时候
            continue
        if not _compare(key, value, baseline):
            passed[key] = stamp
    if passed:
        _save_passed(root, baseline, passed)


def _unverified(name: str) -> bool:
    """这张表得整张读：要和打包时那一版比结构，还没比过，或者比出了问题（要照样报错）。"""
    return BASELINE_ROOT is not None and _checked.get(_key(name)) != ""


def _compare(name: str, value: Any, baseline: Path | None) -> str:
    """新一版的这张表（value）和 baseline 那一版比结构，返回问题；空串 = 没问题。打包时没有这张表（新增的）不比。"""
    problems: list[str] = []
    try:
        old_path = _index(str(baseline)).get(_key(name))
        if old_path is not None:
            from . import schema
            problems = schema.breaking(name, json.loads(Path(old_path).read_text(encoding="utf-8")), value)
    except (OSError, ValueError) as exc:
        problems = [f"打包时的 {name} 读不出来（{exc}）"]
    return "；".join(problems[:5])


def _verify(name: str, value: Any, versions: tuple[Path, Path | None]) -> None:
    """新一版的这张表和打包时那一版结构不一致 → DataError（每张表只比一次）。
    versions：读 value 之前的 (TABLE_ROOT, BASELINE_ROOT)。"""
    key = _key(name)
    if (found := _checked.get(key)) is None:
        found = _compare(name, value, versions[1])
        with _switching:
            if versions == (TABLE_ROOT, BASELINE_ROOT):
                _checked[key] = found
                if not found and (stamp := _stamp(TABLE_ROOT, key)) is not None:
                    _passed[key] = stamp
                    _save_passed(TABLE_ROOT, BASELINE_ROOT, _passed)
    if found:
        raise DataError(f"数据表 {name} 的结构和程序打包时不一样（{found}），用到它的功能已停止，请更新程序")


def table(name: str) -> Any:
    versions = (TABLE_ROOT, BASELINE_ROOT)
    slot = (TABLE_ROOT, name)
    try:
        value = _tables[slot]
    except KeyError:
        value = _tables[slot] = json.loads(path_of(name).read_text(encoding="utf-8"))
    if versions[1] is not None:
        _verify(name, value, versions)
    return value


def compact_text(value: Any) -> str:
    """打包版的表：不缩进（省一半磁盘），但顶层每条各占一行，``_Lines`` 靠换行就能找到每条的位置。"""
    def dump(v: Any) -> str:
        return json.dumps(v, ensure_ascii=False, separators=(",", ":"))
    if not isinstance(value, dict) or not value or not all(isinstance(r, dict) for r in value.values()):
        return dump(value)
    return "{\n" + ",\n".join(f"{dump(str(key))}:{dump(r)}" for key, r in value.items()) + "\n}"


class _Lines:
    """一张表每一行（顶层的 "编号": {...}）在文件里的起止位置，单行用到时才解析。10MB 的 Monster 整张解析要 140 毫秒，扫位置约 18 毫秒。

    认两种写法：``indent=2`` 的（源码运行），和 ``compact_text`` 每条一行的（打包版）。JSON 字符串里不会有真换行，
    所以恰好缩进两格的行（或每一行）一定是顶层的行首 / 行尾，不会认错。
    别的写法（整张挤在一行、行不是对象、键里有转义）``open`` 返回 None，由调用方照旧解析整张表。"""

    _LAYOUTS = tuple((re.compile(start), re.compile(head), re.compile(tail), mark) for start, head, tail, mark in (
        (rb'\{\r?\n  "', rb'\n  "([^"\\\r\n]*)": \{', rb"\n  \}", b'\n  "'),
        (rb'\{\r?\n"', rb'\n"([^"\\\r\n]*)":\{', rb"\}(?=,?\r?\n)", b'\n"')))

    def __init__(self, path: Path, spans: dict[str, tuple[int, int]]) -> None:
        self.path, self.spans = path, spans
        self.got: dict[str, Any] = {}  # row 解析过的行

    @classmethod
    def open(cls, path: Path) -> _Lines | None:
        with path.open("rb") as f:
            start = f.read(8)
            layout = next((x for x in cls._LAYOUTS if x[0].match(start)), None)
            if layout is None:
                return None
            f.seek(0)
            raw = f.read()
        if not raw.rstrip().endswith(b"\n}"):
            return None
        _start, head, tail, mark = layout
        heads = [(m[1], m.end() - 1) for m in head.finditer(raw)]
        tails = [m.end() for m in tail.finditer(raw)]
        if len(heads) != len(tails) or raw.count(mark) != len(heads):  # 有的行不是 {...}
            return None
        spans = {key.decode("utf-8"): (start, end) for (key, start), end in zip(heads, tails)}
        if len(spans) != len(heads) or any(start >= end for start, end in spans.values()):
            return None
        return cls(path, spans)

    def read(self, key: str) -> dict[str, Any]:
        start, end = self.spans[key]
        with self.path.open("rb") as f:
            f.seek(start)
            return json.loads(f.read(end - start).decode("utf-8"))


ROW_READS = 32  # 同一张表单独读过这么多行还要新的：多半在逐行遍历，改成整张解析，免得一行一行开文件
_lines: dict[tuple[Path, str], _Lines | None] = {}  # (数据表目录, 调用方给的表名) → 行位置；None = 这张表只能整张解析


def row(name: str, key: int | str) -> Any | None:
    slot, key = (TABLE_ROOT, name), str(key)
    if slot not in _tables and not _unverified(name):  # 要和打包时比结构的，必须整张读
        try:
            lines = _lines[slot]
        except KeyError:
            lines = _lines[slot] = _Lines.open(path_of(name))
        if lines is not None:
            if key in lines.got:
                return lines.got[key]
            if key not in lines.spans:
                return None
            if len(lines.got) < ROW_READS:
                return lines.got.setdefault(key, lines.read(key))
    data = table(name)
    _lines.pop(slot, None)
    return data.get(key) if isinstance(data, dict) else None


class _Slim(Mapping):
    """``slim`` 的结果：按编号取时只解析那一行；要遍历内容时才解析整张。"""

    def __init__(self, lines: _Lines, fields: tuple[str, ...]) -> None:
        self._lines, self._fields = lines, fields
        self._rows: dict[str, dict[str, Any]] = {}
        self._full = False

    def __getitem__(self, key: str) -> dict[str, Any]:
        if key not in self._rows:
            self._rows[key] = _pick(self._lines.read(key), self._fields)
        return self._rows[key]

    def __contains__(self, key: object) -> bool:
        return key in self._lines.spans

    def __iter__(self) -> Iterator[str]:
        return iter(self._lines.spans)

    def __len__(self) -> int:
        return len(self._lines.spans)

    def _all(self) -> dict[str, dict[str, Any]]:
        if not self._full:
            whole = json.loads(self._lines.path.read_text(encoding="utf-8"))
            self._rows, self._full = {key: _pick(r, self._fields) for key, r in whole.items()}, True
        return self._rows

    def items(self):
        return self._all().items()

    def values(self):
        return self._all().values()


def _pick(r: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {f: r[f] for f in fields if f in r}


def slim(name: str, *fields: str) -> Mapping[str, dict[str, Any]]:
    """大表只留几列：{id: {字段: 值}}（行里没有的字段不带）。整表不常驻内存——
    Skill 有 40MB、Monster 10MB，而用到的只是名字这样的一两列。结构保护和 ``table`` 一样做。"""
    return _slim(TABLE_ROOT, BASELINE_ROOT, name, fields)


@cached
def _slim(root: Path, baseline: Path | None, name: str, fields: tuple[str, ...]) -> Mapping[str, dict[str, Any]]:
    full = _tables.get((root, name))
    if full is None:
        path = path_of(name)
        if not _unverified(name) and (lines := _Lines.open(path)) is not None:
            return _Slim(lines, fields)
        full = json.loads(path.read_text(encoding="utf-8"))
    if baseline is not None:
        _verify(name, full, (root, baseline))
    if not isinstance(full, dict):
        return {}
    return {key: _pick(r, fields) for key, r in full.items() if isinstance(r, dict)}
