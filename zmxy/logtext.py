"""日志怎么写、怎么显示：一条结果 = 外面一句大白话 + 点开才看的内容。日志页、历史、定时记录、命令行、手机都用它。

任务的结果文字（``TaskResult.detail``）是几句话用“；”连起来的，``digest`` 把它拆成两层：
  外面：做了什么、几次；没做成的写原因；最后浅色列两三样得到的东西。
  里面：外面没写到的话、全部收获、补充说明、原文（带接口名、编号、报错的那几句），一个字都不丢，也不把外面写过的再写一遍。

写任务结果时照这几条，外面那句才统一：
  打副本写“打了 关卡×次数”（``fought``），得到的东西写“获得 名字×数量”（``gained``），几段会自动合并相加；
  逐场明细、对账数字这类排查才看的，前面加“详情：”（``fold``）；有好几条就一条一个（``folds``），点开一行一条；
  几十上百条的（一只只宠物、一场场战斗）按结果归总成几条，不逐个列；过程里已经写了的不用再写进结果；
  接口名、字段名、报错原文只写在（）里：外面显示时去掉，点开在“原文”里看。
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from typing import Iterable, Mapping

from .route_names import ROUTE_NAMES
from .taskdef import STATUS_LABEL

FOLD = "详情："
_FOUGHT, _GAINED, _LEFT = "打了 ", "获得 ", "按“不拾取”留在地上 "
PROBLEMS = ("blocked", "error", "uncertain", "paused", "todo")  # 要用户看一眼的状态：“有问题的”只列这些
NOTES = ("系统", "停止", "定时", "数据更新", "程序更新", "控制接口", "导出狗卡", "自动配置并执行")  # 程序自己的说明行，不是任务：只显示那句话

_OPEN, _CLOSE = "（「『【《“([{", "）」』】》”)]}"
_ITEM = re.compile(r"(.+?)×(\d[\d,]*)")
_ROUTE = re.compile(r"\b[a-z]\w*\.[a-z]\w*Handler\.\w+")
# 技术内容：a.b、camelCase、snake_case、x=1、XxxError、[WinError 1]、JSON、九位以上的编号
_TECH = re.compile(r"[A-Za-z]\w*\.[A-Za-z]|\b[a-z]+[A-Z]|[A-Za-z]\w*_\w|[A-Za-z]\w*\s?=|Error\b|\[[A-Za-z]+ ?-?\d+\]|[{}]|\d{9,}")
_WHY = re.compile(r"失败|拒|停|未|没|不|无法|断开|中断|超时|异常|出错|用完")
_AFTER_NAME = re.compile(r"(?=已|未|没|不|还|今日|今天|本周|挑战|暂|当前)|[：:\s]\s*")
ROOM = 38  # 外面那句大约多少个汉字；放不下的话点开看
DOT = "· "  # 点开后一长串里每一条的开头


@dataclass(frozen=True)
class Digest:
    brief: str = ""  # 外面那一句
    gains: str = ""  # 那句后面浅色的“得到了什么”，最多三样
    parts: tuple[tuple[str, str], ...] = ()  # 点开后的各段：(小标题, 文字)

    @property
    def line(self) -> str:
        return " · ".join(x for x in (self.brief, self.gains) if x)


# ---------------------------------------------------------------- 写结果用

def fold(text: str) -> str:
    """只在点开后显示的补充说明，和别的话一样用“；”接在后面。"""
    return FOLD + text.replace("；", "，") if text else ""


def folds(lines: Iterable[str]) -> str:
    """几条补充说明，点开后一行一条。"""
    return "；".join(fold(line) for line in lines if line)


def times(counts: Mapping[str, int] | Iterable[tuple[str, int]]) -> str:
    return "、".join(f"{name}×{n}" for name, n in (counts.items() if isinstance(counts, Mapping) else counts))


def fought(levels: str) -> str:
    return _FOUGHT + levels


def gained(items: str) -> str:
    return _GAINED + items


def left_behind(count: int) -> str:
    return f"{_LEFT}{count} 项"


# ---------------------------------------------------------------- 拆开

def clauses(text: str, marks: str = "；\n") -> list[str]:
    """按“；”和换行拆成一句一句；括号、引号里的不拆。括号没配对就不管括号。"""
    for nested in (True, False):
        out, depth, start = [], 0, 0
        for i, ch in enumerate(text):
            if nested and ch in _OPEN:
                depth += 1
            elif nested and ch in _CLOSE:
                depth = max(0, depth - 1)
            elif ch in marks and not depth:
                out.append(text[start:i])
                start = i + 1
        if not depth:
            break
    return [c for c in (c.strip() for c in [*out, text[start:]]) if c]


def _groups(text: str) -> list[tuple[int, int]]:
    """最外层的（）、() 各从哪到哪。"""
    out, depth, start = [], 0, 0
    for i, ch in enumerate(text):
        if ch in "（(":
            start = i if depth == 0 else start
            depth += 1
        elif ch in "）)" and depth:
            depth -= 1
            if depth == 0:
                out.append((start, i + 1))
    return out


_PLAIN = tuple((re.compile(a), b) for a, b in (  # 连接层的说法 → 大白话（那几句程序靠它认断线、被顶号，源头不能改，见 taskdef.KICK_WORDS）
    (r"服务器踢出了当前会话", "账号在别处登录，被挤下线"),
    (r"Pomelo 连接尚未完成握手|会话未连接|连接尚未建立", "和游戏断线了"),
    (r"TLS 连接(?:发送|读取)失败|服务器提前关闭了 TLS 连接", "和游戏断线了"),
    (r"TLS 握手失败 \S+?(?=；|，|$)|等待 Pomelo 握手响应超时|Pomelo 握手被服务器拒绝|无法连接 \S+:\d+", "连不上游戏服务器"),
    (r"等待 (\S+) 响应超时", r"“\1”没等到游戏回应"),
    (r"等待响应超时", "没等到游戏回应"),
))


def plain(text: str) -> str:
    """去掉技术内容：带接口名、字段名、编号、报错原文的（）整个去掉，剩下的接口名换成中文，断线的说法换成大白话。"""
    for a, b in reversed(_groups(text)):
        if _TECH.search(text[a:b]):
            text = text[:a] + text[b:]
    for pattern, said in _PLAIN:
        text = pattern.sub(said, text)
    return _ROUTE.sub(lambda m: ROUTE_NAMES.get(m[0], "一个请求"), text).strip(" ，")


def is_technical(text: str) -> bool:
    """去掉括号还是一堆接口名、JSON：排查用的过程记录，不放在外面。"""
    return bool(_TECH.search(plain(text)))


def _items(text: str) -> Counter[str]:
    out: Counter[str] = Counter()
    for piece in clauses(text, "、"):
        m = _ITEM.fullmatch(piece)
        out[m[1] if m else piece] += int(m[2].replace(",", "")) if m else 0  # 0 = 没有数量的说法（buff）
    return out


def _amount(n: int) -> str:
    return f"{n / 1e8:.1f}亿" if n >= 1e8 else f"{n / 1e4:.0f}万" if n >= 1e5 else f"{n:,}"


def _some(items: Counter[str], most: int, unit: str) -> str:
    """外面只列前几样：灵魂×508万、引魂墨×9 等 8 样。"""
    shown = [f"{name}×{_amount(n)}" if n else name for name, n in items.most_common(most)]
    return "、".join(shown) + (f" 等 {len(items)} {unit}" if len(items) > most else "")


def _all(items: Counter[str]) -> str:
    return "、".join(f"{name}×{n:,}" if n else name for name, n in items.most_common())


def _short(text: str) -> str:
    """一句里列了一长串：“购买 10 次：甲、乙、丙、丁” → “购买 10 次”，“领了 甲、乙、丙、丁、戊” → “领了 甲、乙 等 5 样”。"""
    head, colon, tail = text.partition("：")
    if colon and len(clauses(tail, "、")) > 3:
        return head
    names = clauses(text, "、")
    return f"{'、'.join(names[:2])} 等 {len(names)} 样" if len(names) > 4 else text


def _width(text: str) -> float:
    return sum(0.55 if ord(ch) < 256 else 1 for ch in text)


def _spread(text: str) -> list[str]:
    """点开后的一句：后面列了一长串的拆成一行一条，一样的合成 ×n；“名字×数量”那种短清单还是一行。"""
    head, colon, tail = text.partition("：")
    pieces = Counter(clauses(tail, "、"))
    if not colon or pieces.total() < 4 or _width(tail) <= ROOM or all(_ITEM.fullmatch(x) for x in pieces):
        return [text]
    return [f"{head}：", *(f"{DOT}{x}" + (f" ×{n}" if n > 1 else "") for x, n in pieces.items())]


def _pick(lines: list[str], problem: bool) -> list[int]:
    """外面放第几句：放得下就都放；放不下时头一句必放，没做成的再放上原因。"""
    must = {0}
    if problem:
        must.add(next((i for i, s in reversed(list(enumerate(lines))) if _WHY.search(s)), 0))
    room, chosen = ROOM - sum(_width(lines[i]) for i in must), set(must)
    for i, s in enumerate(lines):
        if i not in chosen:
            if (room := room - _width(s) - 1) < 0:
                break
            chosen.add(i)
    return sorted(chosen)


def unnamed(task: str, text: str) -> str:
    """开头又写了一遍任务名的去掉：任务名那一列已经有了。"""
    if task and text.startswith(task) and (m := _AFTER_NAME.match(text[len(task):])):
        return text[len(task) + m.end():]
    return text


@lru_cache(maxsize=4096)
def digest(task: str, status: str, detail: str) -> Digest:
    """一条结果拆成外面一句和里面几段。task = 界面上的任务名（结果开头重复写了任务名就去掉）。"""
    said: list[str] = []  # 要放在外面的话（完整的）
    notes: list[str] = []
    raw: list[str] = []
    fights: Counter[str] = Counter()
    gains: Counter[str] = Counter()
    left, fight_at = 0, 0
    for c in clauses(detail):
        if c.startswith(FOLD):
            notes.append(c[len(FOLD):].strip())
        elif c.startswith(_GAINED):
            gains.update(_items(c[len(_GAINED):]))
        elif c.startswith(_LEFT) and (m := re.search(r"\d+", c)):
            left += int(m[0])
        elif c.startswith(_FOUGHT) and "×" in c and all(_ITEM.fullmatch(x) for x in clauses(c[len(_FOUGHT):], "、")):
            fight_at = fight_at if fights else len(said)
            fights.update(_items(c[len(_FOUGHT):]))
        else:
            text = plain(c)
            if text != c:
                raw.append(c)
            text = unnamed(task, text)
            if text and text not in said:
                said.append(text)
    if not said and not fights and not gains and notes:  # 只有补充说明：那就是要说的话
        said.append(notes.pop(0))
    outside = [_short(s) for s in said]
    if fights:
        outside.insert(fight_at, _FOUGHT + _some(fights, 3, "关"))
        said.insert(fight_at, _FOUGHT + _all(fights))
    chosen = _pick(outside, status in PROBLEMS) if outside else []
    brief = "，".join(outside[i].rstrip("。") for i in chosen)
    if status == "skipped":
        brief = brief.removesuffix("，跳过")
    elif status == "progress" and is_technical(brief):
        brief, raw = "", raw or [detail]
    parts = []
    if rest := [line for i, s in enumerate(said) if i not in chosen or outside[i] != s for line in _spread(s)]:
        parts.append(("结果", "\n".join(rest)))
    few = _some(gains, 3, "样")
    if gains and few != _all(gains):
        parts.append(("获得", _all(gains)))
    if left:
        notes.append(f"{left_behind(left)}")
    if notes:
        parts.append(("说明", "\n".join(line for s in notes for line in _spread(s))))
    if raw:
        parts.append(("原文", "\n".join(raw)))
    return Digest(brief, few, tuple(parts))


# ---------------------------------------------------------------- 一行 = (时间, 账号, 任务, 状态, 详情)

Row = tuple[str, str, str, str, str]


def of(row: Row) -> Digest:
    return digest("" if row[2] in NOTES else row[2], row[3], row[4])


def word(row: Row) -> str:
    """句子前面的状态字：做完了、普通说明不写。"""
    return "" if row[3] in ("submitted", "info") else STATUS_LABEL.get(row[3], row[3])


def say(row: Row) -> str:
    """一行里外面显示的那句（命令行、手机）：22:00:01  大号 · 存档 1  福禄寿  已完成  打了 福星×1 · 灵魂×20,000"""
    stamp, acc, task, status, _detail = row
    head = (word(row),) if task in NOTES else (task, STATUS_LABEL.get(status, status))
    return "  ".join(x for x in (stamp, "" if acc == "—" else acc, *head, of(row).line) if x)


def fresh(parts: Iterable[tuple[str, str]], steps: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    """“过程”就列在下面：里面已经写了的话，“结果”“说明”不再重复一遍。"""
    told = "\n".join(" ".join(text.split()) for _stamp, text in steps)
    out = []
    for name, text in parts:
        lines = text.split("\n")
        if told and name in ("结果", "说明"):
            lines = [x for x in lines if len(s := x.removeprefix(DOT).rstrip("。")) < 4 or s not in told]
            lines = [x for x, after in zip(lines, [*lines[1:], ""]) if not x.endswith("：") or after.startswith(DOT)]  # 一长串全写过了：标题也不留
        if lines:
            out.append((name, "\n".join(lines)))
    return out


def process(steps: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    """过程 [(时间, 文字)] 写成一段，放在最后；没有就是空的。"""
    lines = [f"{stamp}  {' '.join(text.split())}" for stamp, text in steps]
    return [("过程", "\n".join(["", *lines]))] if lines else []


def unfold(parts: Iterable[tuple[str, str]]) -> list[str]:
    """点开后的各段写成几行字：说明：…"""
    out = []
    for name, text in parts:
        first, *more = text.split("\n")
        out += [f"{name}：{first}", *(f"  {line}" for line in more)]
    return out
