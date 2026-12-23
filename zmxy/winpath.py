"""Windows 自带程序的完整路径。

只写名字（"powershell.exe"）时，Windows 先在当前文件夹里找，再去系统文件夹；打包版常放在“下载”或桌面，双击打开时当前文件夹就是那里，
别的网页往里面塞一个同名程序就会被我们当成系统程序运行（2026-12-23 用改了名的无害程序试过，确实会运行）。所以一律写完整路径。
"""

from __future__ import annotations

import ctypes
import os
from pathlib import Path


def windows_dir() -> Path:
    """Windows 文件夹。问系统要，不看环境变量。"""
    buf = ctypes.create_unicode_buffer(260)
    if not 0 < ctypes.WinDLL("kernel32").GetSystemWindowsDirectoryW(buf, len(buf)) < len(buf):
        raise OSError("读不到 Windows 文件夹的位置")
    return Path(buf.value)


def powershell() -> str:
    return os.fspath(windows_dir() / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")


def icacls() -> str:
    return os.fspath(windows_dir() / "System32" / "icacls.exe")


def explorer() -> str:
    return os.fspath(windows_dir() / "explorer.exe")
