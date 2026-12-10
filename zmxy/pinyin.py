"""拼音搜索：用 Windows 自带的 ICU（icu.dll，Win10 1903+）把汉字转拼音，无第三方依赖，也不存拼音文件。

ICU 不可用（非 Windows / 老系统）时只剩名称和编号搜索，不报错。
ICU 对每个字只给一个读音；游戏地名里常用另一个读音的字在 ``ALT`` 里补上，保证两种读法都搜得到。
"""

from __future__ import annotations

import ctypes
import itertools
from functools import lru_cache

# 字 -> 额外读音（ICU 的默认读音另外保留）
ALT = {"重": ("chong",), "长": ("chang", "zhang")}
_MAX_VARIANTS = 64  # 多音字组合上限


@lru_cache(maxsize=1)
def _icu():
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
