"""三打白骨精的选步：棋盘模型 + 搜索（纯计算，不发请求）。

规则和搜索思路都取自用户之前真机用过的屏幕识别脚本（codex 旧备份 threehit/threehit.py，只取规则和思路、重写）：

- 横 / 竖连着三颗**同色同级**的球合成一颗高一级的球；三级球不再合成。
- 横排连着 4 颗以上时从左往右每三颗一组，剩下的不动；竖向只有 3 行，最多一组。
- 同一轮有多组时按“最下、最左”优先挑互不共用格子的组；升级后的球放在这一组最下、最左的那格，另两格空出。
- 空位**原地**补一级球（火 / 雷 / 风机会相同，没有下落）；补完再看有没有新的三连（连锁）。
- 收益按能量算：合成得 新球能量 - 三颗原球能量，补进来的球加它的能量。

两档（任务行上切换）：

- 求稳 ``STABLE``：这一步 = 确定合成 + 平均补球 + **按概率精确展开**的连锁期望；再在 27 种补完的棋盘上，
  各从前 3 个能合成的下一步里挑期望最高的（也含连锁期望），取平均。两步加起来最高的。
- 冲高分 ``HIGH``：把“这一步补球连锁 → 挑下一步 → 下一步补球连锁”整条路径模拟 54 遍，
  看其中前 10% 的好情况（第 90 百分位）；下一步也按自己 27 次补球的第 90 百分位挑。

坐标与服务器一致：格子编号 ``y * 9 + x``，y=0 是最下面一行，所以“最下、最左”就是编号最小。
球用 ``ThreeHitEnergy`` 的 id（11/12/13 火、21/22/23 风、31/32/33 雷），同色同级 = id 相同。
"""

from __future__ import annotations

import math
import random
from typing import Iterable, Sequence

ROWS, COLS = 3, 9
CELLS = ROWS * COLS
SWAPS = tuple((a, b) for a in range(CELLS) for b in range(a + 1, CELLS))
WINDOWS = tuple((y * COLS + x, y * COLS + x + 1, y * COLS + x + 2) for y in range(ROWS) for x in range(COLS - 2)) \
    + tuple((x, COLS + x, 2 * COLS + x) for x in range(COLS))
STABLE, HIGH = "stable", "high"
MODES = ((STABLE, "求稳"), (HIGH, "冲高分"))

WIDE = 18  # 先按“这一步 + 连锁期望”排的候选数
SHORTLIST = 12  # 再细算下一步的候选数
CHAIN_NODES = 6144  # 这一步连锁精确展开最多算多少个局面，超了的局面改抽样
NEXT_NODES = 48  # 下一步连锁展开的上限
TAIL_SAMPLES = 4  # 超上限的局面抽几次
LOOKAHEAD = 27  # 求稳：抽几种补完的棋盘看下一步
NEXT_PICK = 3  # 下一步比较前几个候选
PATHS = 54  # 冲高分：每个候选模拟几条完整路径
NEXT_PATHS = 27  # 冲高分：挑下一步时每个候选抽几次
QUANTILE = 0.9
CHAIN_ROUNDS = 20  # 一次连锁最多算几轮，防止死循环

Board = list  # 长度 27，元素是球 id 或 None（空位 / 刚补进来、颜色还没定的一级球）


class Rules:
    """由 ThreeHitEnergy 表建出的规则：能量、升级目标、一级球。"""

    def __init__(self, energy: dict[int, tuple[int, int]]):
        self.score = {k: s for k, (s, _) in energy.items()}
        self.up = {k: u for k, (_, u) in energy.items() if u in energy}
        ups = {u for _, u in energy.values()}
        self.base = sorted(k for k in energy if k not in ups)  # 不是任何球升级来的 = 一级球
        self.base_set = frozenset(self.base)
        self.refill_mean = sum(self.score[k] for k in self.base) / len(self.base) if self.base else 0.0

    def groups(self, cells: Sequence) -> list[tuple[int, int, int]]:
        """这一轮要合成的组（已按最下、最左挑好，互不共用格子）。"""
        found = []
        up = self.up
        for y in range(ROWS):
            row = y * COLS
            x = 0
            while x < COLS:
                v = cells[row + x]
                start = x
                x += 1
                if v is None or v not in up:
                    continue
                while x < COLS and cells[row + x] == v:
                    x += 1
                for k in range((x - start) // 3):
                    s = row + start + 3 * k
                    found.append((s, s + 1, s + 2))
        for x in range(COLS):
            v = cells[x]
            if v is not None and v in up and cells[COLS + x] == v and cells[2 * COLS + x] == v:
                found.append((x, COLS + x, 2 * COLS + x))
        if len(found) < 2:
            return found
        found.sort(key=min)
        picked, used = [], set()
        for g in found:
            if used.isdisjoint(g):
                picked.append(g)
                used.update(g)
        return picked

    def resolve(self, cells: Board) -> tuple[float, int]:
        """原地做完不用补球就能发生的合成；返回 (能量收益, 合成次数)。空位留着。"""
        gain, merges = 0.0, 0
        score, up = self.score, self.up
        for _ in range(CHAIN_ROUNDS):
            picked = self.groups(cells)
            if not picked:
                break
            for g in picked:
                anchor = g[0]
                v = cells[anchor]
                new = up[v]
                gain += score[new] - 3 * score[v]
                for c in g:
                    cells[c] = None
                cells[anchor] = new
                merges += 1
        return gain, merges

    def chain(self, cells: Board, rng: random.Random, *, paid: bool = False) -> float:
        """原地补球并做完连锁；返回补球和后续合成的能量收益。paid=True：现有空位的补球能量已经另算过，第一次补不计。"""
        gain = 0.0
        score, base = self.score, self.base
        for n in range(CHAIN_ROUNDS):
            empty = [i for i, v in enumerate(cells) if v is None]
            if not empty:
                break
            for i in empty:
                v = rng.choice(base)
                cells[i] = v
                if not (paid and n == 0):
                    gain += score[v]
            g, merges = self.resolve(cells)
            gain += g
            if not merges:
                break
        return gain

    def immediate(self, cells: Sequence, a: int, b: int) -> tuple[float, Board, int] | None:
        """交换 a、b 后：(确定的合成收益 + 空位的平均补球能量, 合成后棋盘, 合成次数)；两颗一样或有空位 → None。"""
        va, vb = cells[a], cells[b]
        if va is None or vb is None or va == vb:
            return None
        after = list(cells)
        after[a], after[b] = vb, va
        gain, merges = self.resolve(after)
        return gain + after.count(None) * self.refill_mean, after, merges

    def merge_swaps(self, cells: Sequence) -> Iterable[tuple[int, int]]:
        """能合成的交换。棋盘稳定时新三连只能是“窗口里两颗一样、从窗口外换进第三颗”，只列这些。"""
        if self.groups(cells):
            return SWAPS
        where: dict[int, list[int]] = {}
        for i, v in enumerate(cells):
            if v in self.up:
                where.setdefault(v, []).append(i)
        out = set()
        for i, j, k in WINDOWS:
            a, b, c = cells[i], cells[j], cells[k]
            if a == b != c:
                odd, v = k, a
            elif a == c != b:
                odd, v = j, a
            elif b == c != a:
                odd, v = i, b
            else:
                continue
            for d in where.get(v, ()):
                if d not in (i, j, k):
                    out.add((min(odd, d), max(odd, d)))
        return sorted(out)

    def expect(self, cells: Sequence, limit: int, rng: random.Random) -> float:
        """cells 里的 None = 刚补进来、颜色还没定的一级球（能量已另算）。返回之后连锁的期望收益。

        只有某颗没定的球会影响三连时，才按火 / 雷 / 风各 1/3 分开算；同一局面只算一次。
        展开超过 limit 个局面后，剩下的局面改成抽几次取平均。
        """
        memo: dict[tuple, float] = {}
        nodes = 0
        up, base, base_set, mean = self.up, self.base, self.base_set, self.refill_mean

        def visit(state: tuple) -> float:
            nonlocal nodes
            hit = memo.get(state)
            if hit is not None:
                return hit
            if nodes >= limit:
                value = sum(self.chain(list(state), rng, paid=True) for _ in range(TAIL_SAMPLES)) / TAIL_SAMPLES
            else:
                nodes += 1
                value = branch(state)
            memo[state] = value
            return value

        def branch(state: tuple) -> float:
            open_count: dict[int, int] = {}
            known = False
            for w in WINDOWS:
                a, b, c = state[w[0]], state[w[1]], state[w[2]]
                if a is not None and b is not None and c is not None:
                    known = known or (a == b == c and a in up)
                    continue
                vals = [v for v in (a, b, c) if v is not None]
                if vals and (vals[0] not in base_set or any(v != vals[0] for v in vals)):
                    continue
                for p in w:
                    if state[p] is None:
                        open_count[p] = open_count.get(p, 0) + 1
            if open_count:
                p = max(open_count, key=open_count.get)
                s = list(state)
                total = 0.0
                for v in base:
                    s[p] = v
                    total += visit(tuple(s))
                return total / len(base)
            if not known:
                return 0.0
            board = list(state)
            before = board.count(None)
            g, _ = self.resolve(board)
            return g + (board.count(None) - before) * mean + visit(tuple(board))

        return visit(tuple(cells))


def _quantile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def _next_options(rules: Rules, cells: Sequence) -> list[tuple[float, Board]]:
    """下一步能合成的交换，按“确定合成 + 平均补球”取前几名：[(分, 合成后棋盘)]。"""
    opts = []
    for a, b in rules.merge_swaps(cells):
        r = rules.immediate(cells, a, b)
        if r is not None and r[2]:
            opts.append((r[0], r[1]))
    opts.sort(key=lambda t: -t[0])
    return opts[:NEXT_PICK]


def _stable_value(rules: Rules, after: Board, current: float, steps_left: int, seeds: list[int]) -> float:
    if steps_left <= 1:
        return current
    total = 0.0
    for seed in seeds:
        rng = random.Random(seed)
        board = list(after)
        rules.chain(board, rng)
        total += max((q + rules.expect(nxt, NEXT_NODES, rng) for q, nxt in _next_options(rules, board)), default=0.0)
    return current + total / len(seeds)


def _high_value(rules: Rules, after: Board, merged: float, steps_left: int, seeds: list[int], inner: list[int]) -> float:
    paths = []
    for seed in seeds:
        rng = random.Random(seed)
        board = list(after)
        g = merged + rules.chain(board, rng)
        if steps_left > 1:
            best, pick = None, None
            for q, nxt in _next_options(rules, board):
                det = q - nxt.count(None) * rules.refill_mean
                v = det + _quantile([rules.chain(list(nxt), random.Random(s)) for s in inner], QUANTILE)
                if best is None or v > best:
                    best, pick = v, (det, nxt)
            if pick is not None:
                # 挑下一步用的是 inner 那组补球；真正走的这条路径接着用自己的补球，免得挑中幸运样本
                g += pick[0] + rules.chain(list(pick[1]), rng)
        paths.append(g)
    return _quantile(paths, QUANTILE)


def choose(rules: Rules, cells: Sequence, steps_left: int, rng: random.Random | None = None,
           mode: str = STABLE) -> tuple[int, int] | None:
    """挑这一步交换哪两格；整盘都一样 → None。各候选用同一组随机种子，比较更公平。"""
    rng = rng or random.Random()
    scored = []
    for a, b in SWAPS:
        r = rules.immediate(cells, a, b)
        if r is not None:
            scored.append((r[0], rng.random(), a, b, r[1]))
    if not scored:
        return None
    scored.sort(key=lambda t: (-t[0], t[1]))  # 同分按随机先后，免得每次都换同一对
    chain_rng = random.Random(rng.randrange(1 << 30))
    wide = []
    for quick, tie, a, b, after in scored[:WIDE]:
        wide.append((quick + rules.expect(after, CHAIN_NODES, chain_rng), tie, a, b, after, quick))
    wide.sort(key=lambda t: (-t[0], t[1]))
    seeds = [rng.randrange(1 << 30) for _ in range(PATHS if mode == HIGH else LOOKAHEAD)]
    inner = [rng.randrange(1 << 30) for _ in range(NEXT_PATHS)]
    best, pick = None, None
    for current, _, a, b, after, quick in wide[:SHORTLIST]:
        if mode == HIGH:
            value = _high_value(rules, after, quick - after.count(None) * rules.refill_mean, steps_left, seeds, inner)
        else:
            value = _stable_value(rules, after, current, steps_left, seeds)
        if best is None or value > best:
            best, pick = value, (a, b)
    return pick


def predicted_first_merges(rules: Rules, cells: Sequence, a: int, b: int) -> list[int]:
    """交换后第一轮会在哪些格子出升级球（用来和服务器回的 log 对照规则）。"""
    after = list(cells)
    after[a], after[b] = after[b], after[a]
    return sorted(g[0] for g in rules.groups(after))


def flatten(board: Iterable[Sequence[int]]) -> Board:
    return [v for row in board for v in row]
