"""拼音搜索：用 Windows 自带的 ICU（icu.dll，Win10 1903+）把汉字转拼音，无第三方依赖，也不存拼音文件。

ICU 不可用（非 Windows / 老系统）时只剩名称和编号搜索，不报错。
ICU 对每个字只给一个读音；游戏地名里常用另一个读音的字在 ``ALT`` 里补上，保证两种读法都搜得到。
"""

from __future__ import annotations

import ctypes
import itertools
import threading
from functools import lru_cache

# 字 -> 额外读音（ICU 的默认读音另外保留）
ALT = {"重": ("chong",), "长": ("chang", "zhang")}
_MAX_VARIANTS = 64  # 多音字组合上限
_loading = threading.Lock()


@lru_cache(maxsize=1)
def _load():
    try:
        lib = ctypes.WinDLL("icu.dll")
        lib.utrans_openU.restype = ctypes.c_void_p
        lib.utrans_transUChars.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.c_int, ctypes.c_int,
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
        status = ctypes.c_int(0)
        handle = lib.utrans_openU("Han-Latin; Latin-ASCII", -1, 0, None, 0, None, ctypes.byref(status))
        return (lib, handle) if handle and status.value <= 0 else None
    except (OSError, AttributeError):
        return None


def _icu():
    """(icu.dll, 转换器)，不可用 = None。只加载一次：后台正在加载就等它（lru_cache 自己不管这个，两个线程同时来会各加载一份）。"""
    with _loading:
        return _load()


def preload() -> None:
    """在后台先加载好：第一次加载要一百毫秒，放到敲第一个字时会卡一下。加载时放开 GIL，不卡界面。
    后台只加载、不转换：同一个转换器不能两个线程同时用，转换只在界面线程做。"""
    if not _load.cache_info().currsize:
        threading.Thread(target=_icu, name="pinyin-load", daemon=True).start()


@lru_cache(maxsize=None)
def _readings(char: str) -> tuple[str, ...]:
    """一个字的所有读音（小写、无声调）；不是汉字或 ICU 不可用时就是它自己。"""
    found = [char.lower()]
    icu = _icu()
    if icu and "一" <= char <= "鿿":
        lib, handle = icu
        buf = ctypes.create_unicode_buffer(char, 64)
        length, limit, status = ctypes.c_int(1), ctypes.c_int(1), ctypes.c_int(0)
        lib.utrans_transUChars(handle, buf, ctypes.byref(length), 64, 0, ctypes.byref(limit), ctypes.byref(status))
        text = buf.value.strip().lower()
        if status.value <= 0 and text.isascii() and text.isalpha():
            found = [text]
    return tuple(dict.fromkeys([*found, *ALT.get(char, ())]))


@lru_cache(maxsize=None)
def keys(text: str) -> frozenset[str]:
    """名称的全拼和首字母（含多音字的各种组合）。"""
    options = list(itertools.islice(itertools.product(*(_readings(c) for c in text)), _MAX_VARIANTS))
    return frozenset(["".join(o) for o in options] + ["".join(r[0] for r in o) for o in options])


def matches(query: str, name: str, ident: int | str = "") -> bool:
    """query 是名称、编号、全拼或首字母的子串即命中；空查询命中所有。"""
    q = "".join(query.split()).lower()
    return not q or q in name.lower() or q in str(ident) or any(q in k for k in keys(name))
