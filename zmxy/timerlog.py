"""日志落盘：一条一行的文本文件（和设置文件放在一起），只留最近三天。记不上不影响执行。

timer_log.txt（``path``）：定时执行的结果，定时页“记录”里看。
log_page.txt（``page_path``）：日志页的每一行（任务只记结果，不记进度），关了程序也能在日志页“历史”里翻。
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path

from .logtext import Row
from .store import settings_path
from .taskdef import STATUS_LABEL

KEEP_DAYS = 3  # 今天 + 前两天
_pruned: dict[Path, str] = {}  # 各记录文件上次清理旧记录是哪一天：一天只清一次


def path() -> Path:
    return settings_path().with_name("timer_log.txt")


def page_path(settings: Path | None = None) -> Path:
    """日志页的落盘记录：跟着当前用的设置文件走（测试用临时设置时也就落在临时目录）。"""
    return (settings or settings_path()).with_name("log_page.txt")


def _prune(now: datetime, file: Path) -> None:
    """删掉三天以前的行（每行以 年-月-日 开头，按字符串比就是按日期比）。"""
    first = (now - timedelta(days=KEEP_DAYS - 1)).strftime("%Y-%m-%d")
    lines = file.read_text(encoding="utf-8", errors="replace").splitlines()  # 断电写坏半个字也照样读，不然以后每条都记不上、还连累任务结果
    kept = [ln for ln in lines if ln[:10] >= first and ln[:2] == "20"]
    if len(kept) != len(lines):
        file.write_text("".join(ln + "\n" for ln in kept), encoding="utf-8")


def write(account: str, task: str, status: str, detail: str, now: datetime | None = None, file: Path | None = None) -> None:
    """记一条：时间、账号、任务、[状态]、详情（详情里的换行写成“；”，读回来还分得开）。"""
    now, file = now or datetime.now(), file or path()
    try:
        if _pruned.get(file) != (today := now.strftime("%Y-%m-%d")) and file.exists():
            _prune(now, file)
        _pruned[file] = today
        try:
            f = file.open("a", encoding="utf-8")
        except FileNotFoundError:  # 目录还没有（第一次记）：建好再试；平时不用每条都去建一遍
            file.parent.mkdir(parents=True, exist_ok=True)
            f = file.open("a", encoding="utf-8")
        with f:
            said = "；".join(filter(None, (" ".join(line.split()) for line in detail.splitlines())))
            f.write(f"{now:%Y-%m-%d %H:%M:%S}  {account}  {task}  [{status}]  {said}\n")
    except OSError:
        pass


def read(now: datetime | None = None, file: Path | None = None) -> str:
    """最近三天的记录，最早的在前；没有 = 空串。"""
    now, file = now or datetime.now(), file or path()
    try:
        if file.exists():
            _prune(now, file)
            return file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        pass
    return ""


_LINE = re.compile(r"(\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d)  (.*?)  (.*?)  \[(.*?)\]  (.*)")
_KEY = {name: key for key, name in STATUS_LABEL.items()}


def rows(file: Path | None = None, now: datetime | None = None) -> list[tuple[str, Row]]:
    """最近三天的记录拆回日志表的行：[(日期, 行)]，最早的在前。认不出的行原样当一句说明。"""
    out: list[tuple[str, Row]] = []
    for line in read(now, file).splitlines():
        if m := _LINE.fullmatch(line):
            day, stamp, acc, task, status, detail = m.groups()
            out.append((day, (stamp, acc, task, _KEY.get(status, status), detail)))
        else:
            out.append((line[:10], ("", "", "系统", "info", line[10:].strip())))
    return out
