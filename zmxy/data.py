"""只读游戏数据表。所有功能都从 ``basic/`` 读取，不得在别处另存副本
（唯一的例外：测试用的快照 ``tests/tables/``，由 ``tools/test_tables.py`` 生成，程序不读它）。

    from zmxy import data
    dungeon = data.table("Dungeon")      # {id字符串: 记录}
    row = data.row("Prop", 101045121)    # 单条记录，不存在返回 None

* 按**表名**查找（文件名去掉 ``0082_`` 这类编号前缀），换版本时编号变化不影响代码；
* 每张表只读一次盘、常驻内存（查表是热点，不再每次 stat 文件）；一版数据表目录里的文件不会改，换版本走 ``use()`` 清缓存；
* 返回对象是共享缓存，**只读**，不要修改。运行时状态、账号数据不能放进来。
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

BASE_ROOT = Path(__file__).resolve().parents[1] / "basic"

_NUM_PREFIX = re.compile(r"^\d+_")
_VERSION_DIR = re.compile(r"^cg1_(\d{8})_(\d+)_extracted$")


def latest_root(base: Path = BASE_ROOT) -> Path:
    """``basic/`` 里最新一版数据表目录（cg1_<日期>_<序号>_extracted）；一个都没有时返回预期路径，读表时再报错。"""
    found = [(m.groups(), p) for p in (base.iterdir() if base.exists() else []) if p.is_dir() and (m := _VERSION_DIR.match(p.name))]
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


def use(root: Path, baseline: Path | None = None) -> None:
    """切换到另一版数据表（启动时同步到新版后调用）；清掉按目录/文件缓存的内容。
    baseline：代码验证过的那一版；给了就在读每张表时比结构，不一致的表读取时报 DataError。"""
    global TABLE_ROOT, BASELINE_ROOT
    TABLE_ROOT = root
    BASELINE_ROOT = baseline if baseline is not None and baseline != root else None
    _checked.clear()
    _index.cache_clear()
    _tables.clear()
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
def _index(root: str) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for path in Path(root).iterdir():
        if path.is_file():
            found[_NUM_PREFIX.sub("", path.stem).lower()] = path
    return found


def path_of(name: str) -> Path:
    """表名 -> 文件路径。name 可带或不带扩展名，大小写不敏感。"""
    try:
        return _index(str(TABLE_ROOT))[_key(name)]
    except (KeyError, FileNotFoundError) as exc:
        raise DataError(f"数据表不存在：{name}（目录 {TABLE_ROOT}）") from exc


_tables: dict[tuple[Path, str], Any] = {}  # (数据表目录, 调用方给的表名) → 内容


def _key(name: str) -> str:
    return _NUM_PREFIX.sub("", Path(name).stem if "." in name else name).lower()


def _verify(name: str, value: Any) -> None:
    """新一版的这张表和打包时那一版结构不一致 → DataError（每张表只比一次）。打包时没有这张表（新增的）不比。"""
    key = _key(name)
    if key not in _checked:
        problems: list[str] = []
        try:
            old_path = _index(str(BASELINE_ROOT)).get(key)
            if old_path is not None:
                from . import schema
                problems = schema.breaking(name, json.loads(old_path.read_text(encoding="utf-8")), value)
        except (OSError, ValueError) as exc:
            problems = [f"打包时的 {name} 读不出来（{exc}）"]
        _checked[key] = "；".join(problems[:5])
    if _checked[key]:
        raise DataError(f"数据表 {name} 的结构和程序打包时不一样（{_checked[key]}），用到它的功能已停止，请更新程序")


def table(name: str) -> Any:
    slot = (TABLE_ROOT, name)
    try:
        value = _tables[slot]
    except KeyError:
        value = _tables[slot] = json.loads(path_of(name).read_text(encoding="utf-8"))
    if BASELINE_ROOT is not None:
        _verify(name, value)
    return value


def row(name: str, key: int | str) -> Any | None:
    data = table(name)
    return data.get(str(key)) if isinstance(data, dict) else None


@cached
def slim(name: str, *fields: str) -> dict[str, dict[str, Any]]:
    """大表只留几列：{id: {字段: 值}}（行里没有的字段不带）。整表读完就丢，不常驻内存——
    Skill 有 40MB、Monster 10MB，而用到的只是名字这样的一两列。结构保护和 ``table`` 一样做。"""
    full = _tables.get((TABLE_ROOT, name))
    if full is None:
        full = json.loads(path_of(name).read_text(encoding="utf-8"))
    if BASELINE_ROOT is not None:
        _verify(name, full)
    if not isinstance(full, dict):
        return {}
    return {key: {f: r[f] for f in fields if f in r} for key, r in full.items() if isinstance(r, dict)}
