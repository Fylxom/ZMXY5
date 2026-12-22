"""轻量启动入口：Windows 每分钟触发时，没有到点任务就退出，不加载界面或联网。"""

from __future__ import annotations

import sys

from .scheduling import FLAG

CONTROL = "--control-run"  # python -m zmxy.cli 打开的：后台不弹窗口，接口闲下来就退出（mainwin/control.py）


_crash_file = None  # faulthandler 要一直拿着这个文件，不能被回收


def _trace_crashes() -> None:
    """Python 自己崩溃（窗口直接没了、不报错）时，把各线程正在执行的那几行追加进设置目录的 crash_log.txt。
    2026-11-20 22:25、11-21 16:44 两次 python314.DLL 0xc0000005 闪退，没有任何现场，加这个查原因。"""
    global _crash_file
    import faulthandler
    from datetime import datetime
    from .store import settings_path
    try:
        target = settings_path().with_name("crash_log.txt")
        target.parent.mkdir(parents=True, exist_ok=True)
        _crash_file = target.open("a", encoding="utf-8")
        _crash_file.write(f"\n==== {datetime.now():%Y-%m-%d %H:%M:%S} 启动 {' '.join(sys.argv[1:])}\n")
        _crash_file.flush()
        faulthandler.enable(_crash_file, all_threads=True)
        if sys.stderr is None:  # pythonw 打开（没有黑色命令行窗口）：报错没地方显示，一起记进这个文件
            sys.stderr = _crash_file
    except OSError:
        pass  # 写不了就算了，不影响运行


def main() -> None:
    if sys.argv[1:2] == ["cli"]:  # ZMXY5.exe cli <命令>：打包版的控制命令行（源码运行用 python -m zmxy.cli）
        from .cli import main as cli_main
        raise SystemExit(cli_main(sys.argv[2:]))
    background =FLAG in sys.argv[1:] or CONTROL in sys.argv[1:]
    if FLAG in sys.argv[1:]:
        from . import globalcfg
        from .store import Store, StoreUnreadable
        try:
            store = Store()
        except StoreUnreadable:
            return  # 设置文件正被占用：这一分钟不看，下一分钟再唤起时再读（不能当成没有设置）
        if not globalcfg.due(store) and not globalcfg.retries_due(store):  # 只看，不保存 done；由取得实例锁的执行端领取这次定时
            return
    _trace_crashes()  # 后台每分钟唤起、没到点就退出的不记；真要打开界面执行才记
    from .gui import main as gui_main
    gui_main(background=background)


if __name__ == "__main__":
    main()
