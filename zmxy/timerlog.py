"""每日定时的执行记录：一条一行的文本文件（和设置文件放在一起），只留最近三天，排查问题用。

到点没人看着，日志页的记录关了程序就没了，所以定时执行的每一条结果另外落盘。记不上不影响执行。
手动执行的最终结果（不含进度）另记在 run_log.txt（``run_path``），格式和保留天数相同，事后核对“程序到底做了什么”用。
日志页滚动的每一行（含进度）另记在 log_page.txt（``page_path``），关了程序也能在日志页“历史”里翻。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from .store import settings_path

KEEP_DAYS = 3  # 今天 + 前两天
_pruned: dict[Path, str] = {}  # 各记录文件上次清理旧记录是哪一天：一天只清一次


def path() -> Path:
    return settings_path().with_name("timer_log.txt")


def run_path() -> Path:
    return settings_path().with_name("run_log.txt")


def page_path(settings: Path | None = None) -> Path:
    """日志页的落盘记录：跟着当前用的设置文件走（测试用临时设置时也就落在临时目录）。"""
    return (settings or settings_path()).with_name("log_page.txt")


def _prune(now: datetime, file: Path) -> None:
    """删掉三天以前的行（每行以 年-月-日 开头，按字符串比就是按日期比）。"""
    first = (now - timedelta(days=KEEP_DAYS - 1)).strftime("%Y-%m-%d")
    lines = file.read_text(encoding="utf-8").splitlines()
    kept = [ln for ln in lines if ln[:10] >= first and ln[:2] == "20"]
    if len(kept) != len(lines):
        file.write_text("".join(ln + "\n" for ln in kept), encoding="utf-8")


def write(account: str, task: str, status: str, detail: str, now: datetime | None = None, file: Path | None = None) -> None:
    """记一条：时间、账号、任务、[状态]、详情（详情里的换行压成空格）。"""
    now, file = now or datetime.now(), file or path()
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        if _pruned.get(file) != (today := now.strftime("%Y-%m-%d")) and file.exists():
            _prune(now, file)
        _pruned[file] = today
        with file.open("a", encoding="utf-8") as f:
            f.write(f"{now:%Y-%m-%d %H:%M:%S}  {account}  {task}  [{status}]  {' '.join(detail.split())}\n")
    except OSError:
        pass


def read(now: datetime | None = None, file: Path | None = None) -> str:
    """最近三天的记录，最早的在前；没有 = 空串。"""
    now, file = now or datetime.now(), file or path()
    try:
        if file.exists():
            _prune(now, file)
            return file.read_text(encoding="utf-8")
    except OSError:
        pass
    return ""
