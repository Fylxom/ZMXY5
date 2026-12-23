"""主窗口的分页规则和常量：哪个任务出现在哪一页、定时页列哪些任务；以及电脑和手机执行器（run.py）共用的执行规则：
哪些算日常、哪些有周常开关，怎么组执行项，“自动配置并执行”做哪些，命令行 键=值 怎么存。不 import Qt（手机包里要用）。"""

from __future__ import annotations

import json
import threading
import time
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterable, Mapping

from .. import core, logtext, results, timeplan
from ..checks import whole
from ..taskdef import unpicked
from ..tasks import fairy_flag_shop, last_rewards, limited_shop, pet_catch, speed_develop, star_seal, time_boat, time_boat_auto, uid_lookup


TITLE = "造梦西游5 日常助手"
ONCE = "每个账号做一次"  # 日常页：账号级任务（行上选用哪个存档）
GROUP_ORDER = ("日常", "副本", ONCE, "活动", "已结束")  # “活动/已结束”是活动页里按“识别”结果分的两块
WEEKLY = "周常"  # 单独一页：group="周常" 的任务出现在“周常”页，group="活动" 的在“活动”页，其余在“日常”页
LIMITED = "活动"
SAVE_END = results.SAVE_END  # 存档 profile 里的“这个存档做完了”标记 → 任务 id
ALWAYS_LISTED = ("double_drop", "online_welfare")  # 周期活动常驻活动页，不因识别时档期关闭而归入“已结束”
HIDDEN = ("garden", "pet_cultivation")  # 界面上不显示的：药园、刷益灵花（已弃用，用户 2026-12-23）
OPEN_HOURS = timeplan.DAILY + timeplan.TONGTIAN + timeplan.APPLY_TASKS  # 周常页“有开放时间”那一块（定时在定时页，规则见 timeplan）
WEEKLY_MODULES = (time_boat.ID, time_boat_auto.ID, pet_catch.ID, pet_catch.BUY_ID, star_seal.ID)  # 周常页里有自己的模块，不进通用任务表
WEEKLY_BOTTOM = (uid_lookup.ID,)  # 周常页最底下单独一块：和定时无关的查询
READERS = ("limited:read", "weekly:auto", "weekly:auto_run", "time_boat:read")  # exec_btns 里要自己登录的只读按钮：账号在执行时一律不能点


def shown_name(account: Any) -> str:
    """执行项在日志里显示的名字：账号级的名字（Store.wide_name）去掉“账号级”，和普通存档写法一样。
    按 account.wide 和存档只换掉名字末尾那一段：备注名里带“ · 账号级”字样也原样显示。只用来显示。"""
    tail = f" · 账号级 · 存档 {account.slot}"
    if account.wide and account.name.endswith(tail):
        return account.name[:-len(tail)] + f" · 存档 {account.slot}"
    return account.name


def weekly_auto_run_ids(weekly_run_ids: Iterable[str], counts: Mapping[str, str], reward_pending: bool) -> list[str]:
    """自动配置后要执行的周常：次数大于 0、待领取上届奖励，以及按自身库存/余额判断的限时抢购和妖幡卷（没选商品就跳过）、
    自己看领没领的养成福利。"""
    ids = []
    for tid in sorted(weekly_run_ids, key=core.display_rank):
        if tid == last_rewards.ID:
            if reward_pending:
                ids.append(tid)
        elif tid in (limited_shop.ID, fairy_flag_shop.ID, speed_develop.ID):  # 不设次数框；商店按库存、账号限购和灵魂余额决定购买量，福利看领没领
            ids.append(tid)
        elif tid in counts:
            text = counts[tid].strip()
            if text.isascii() and text.isdigit() and int(text) > 0:  # 次数 0 / 留空 = 不执行
                ids.append(tid)
    return ids


@dataclass(eq=False)
class Job:
    """一次在后台线程里的执行（任务或只读登录）。各登录账号各跑各的：按钮只在它占着的账号上变灰。"""
    users: frozenset[str]                 # 占着的登录账号
    stop: threading.Event | None = None   # 任务执行的停止标志；None = 只读登录（识别、自动配置、读取）
    timed: frozenset[tuple] = frozenset()  # 每日定时开始的执行：它的执行项（Account.key），结果另外记进定时记录
    began: float = field(default_factory=time.monotonic)
    ended: dict[tuple, tuple[str, str, str]] = field(default_factory=dict)  # (执行项的 Account.key, 任务 id) → (显示名, 任务名, 最终状态)

    def summary(self) -> str:
        """结束时日志里的一句：做成几项、哪几项没做完、用了多久。"""
        head = "已停止" if self.stop is not None and core.stopping(self.stop) else "执行完了"
        n = Counter("bad" if status in logtext.PROBLEMS else "skipped" if status == core.SKIPPED else "ok" for _, _, status in self.ended.values())
        minutes, seconds = divmod(max(1, round(time.monotonic() - self.began)), 60)
        spent = " ".join(f"{x} {unit}" for x, unit in ((minutes // 60, "小时"), (minutes % 60, "分"), (seconds, "秒")) if x)
        said = [f"{word} {n[key]} 项" for key, word in (("ok", "做成"), ("skipped", "跳过"), ("bad", "有问题")) if n[key]]
        bad = "、".join(f"{name}「{title}」" for name, title, status in self.ended.values() if status in logtext.PROBLEMS)
        return f"{head}：{'，'.join([*said, f'用了 {spent}'])}" + (f"；{logtext.fold('有问题的：' + bad)}" if bad else "")


# ---- 哪些算日常、哪些有周常开关（电脑界面、控制接口、定时、手机执行器都看这里）
def is_daily_task(spec: Any) -> bool:
    """“开始”和“日常和活动”定时做的（只看分组：周常不在内；账号级的另外按账号级的规矩做）。"""
    return spec is not None and spec.group != WEEKLY


def is_weekly_run(spec: Any) -> bool:
    """周常页通用任务表里的任务（“自动配置并执行”考虑的）：有自己模块的、有开放时间的、查询和隐藏的不算。"""
    return spec.group == WEEKLY and spec.id not in WEEKLY_MODULES + WEEKLY_BOTTOM + HIDDEN + OPEN_HOURS


def weekly_run_ids(specs: Mapping[str, Any]) -> list[str]:
    return [sp.id for sp in specs.values() if is_weekly_run(sp)]


def has_weekly_switch(spec: Any) -> bool:
    """周常页行上有开关的任务：开关存在存档的 "weekly" 里（不在 "tasks"），“自动配置并执行”和周常定时只做打开的。
    账号级的（世界Boss有自己的定时）没有开关，算一直开着。"""
    return spec is not None and is_weekly_run(spec) and not spec.account_wide


def wide_view(store: Any, acc: Mapping[str, Any], spec: Any) -> dict[str, Any]:
    """只读：账号级任务的设置（开关、执行存档、选项）；没存过就给默认的，不往设置里建东西。"""
    rows = store.data.get("wide")
    mine = rows.get(acc.get("username", "")) if isinstance(rows, dict) else None
    got = mine.get(spec.id) if isinstance(mine, dict) else None
    return got if isinstance(got, dict) else {"on": spec.default, "record": 1}


def task_on(store: Any, acc: Mapping[str, Any], slot: int, spec: Any) -> bool:
    """这个任务的开关开没开：账号级看账号上的，周常页带开关的看存档的 "weekly"，其余看存档的 "tasks"。只读。"""
    if spec.account_wide:
        return bool(wide_view(store, acc, spec).get("on"))
    return spec.id in (store.save_view(acc, slot).get("weekly" if has_weekly_switch(spec) else "tasks") or ())


def weekly_on(sv: Mapping[str, Any], wide: Iterable[str]) -> set[str]:
    """这个存档周常页上打开了开关的任务（账号级的没有开关，算打开）。"""
    return set(sv.get("weekly", ())) | set(wide)


def task_options(store: Any, acc: dict[str, Any], slot: int, tid: str, wide: Mapping[str, bool]) -> dict[str, Any]:
    """这个任务存着的选项：账号级的按登录账号存，其余按存档存。"""
    cfg = store.wide_cfg(acc.get("username", ""), tid, wide[tid]) if tid in wide else store.save_view(acc, slot)
    return cfg.get("options", {}).get(tid, {})


# ---- 命令行 键=值（电脑 cli run / set 和手机 python -m zmxy.run 账号 存档 任务 键=值 一样）：永久存进设置
def apply_sets(store: Any, acc: dict[str, Any], slot: int, spec: Any, sets: Mapping[str, Any], move_record: bool = True) -> list[str]:
    """先查完全部写法再改（查到一半报错时不能已经改了一部分）：写法不对 → ValueError，什么都不改。返回给人看的说明（调用方存盘）。
    规则和选择框、行上的次数框是同一份（TaskSpec.validate：档位、次数上限、数值范围、格子存在……），只查这次写的键。
    账号级任务：move_record 时执行存档改成这次写的存档（开着“多存档”就关掉，固定这一个）。"""
    unknown = [k for k in sets if k not in spec.option_names]
    if unknown:  # 写错名字不默默存下（存了任务也不读，等于没设）
        known = "、".join(sorted(spec.option_names)) or "没有可以设的选项"
        raise ValueError(f"{spec.title} 没有这个选项：{'、'.join(unknown)}（能设的：{known}）")
    if spec.modes and "mode" in sets:  # 档位都是文字（轮回试炼 "13"/"15"/"20"）：mode=20 会被当成数字，界面就对不上
        sets = {**sets, "mode": str(sets["mode"])}
    error = spec.validate({**_saved_options(store, acc, slot, spec), **sets}, store.save_view(acc, slot), only=set(sets))
    if error:
        raise ValueError(error)
    notes = []
    if spec.account_wide:
        cfg = store.wide_cfg(acc.get("username", ""), spec.id, spec.default)
        if move_record and cfg.get("multi"):  # 和定时页选存档一样：开着“多存档”时按星期换存档，改成固定这一个
            notes.append(f"{spec.title} 是账号级任务：关掉“多存档”（今天是存档 {store.wide_record(cfg)}），执行存档固定为 {slot}")
            cfg["record"], cfg["multi"] = slot, False
        elif move_record and int(cfg.get("record") or 1) != slot:
            notes.append(f"{spec.title} 是账号级任务：执行存档从 {cfg.get('record', 1)} 改成 {slot}")
            cfg["record"] = slot
    else:
        cfg = store.save_cfg(acc, slot)
    if sets:
        cfg.setdefault("options", {}).setdefault(spec.id, {}).update(deepcopy(dict(sets)))
        notes.append("选项已存：" + "、".join(f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in sets.items()))
    return notes


def _saved_options(store: Any, acc: dict[str, Any], slot: int, spec: Any) -> dict[str, Any]:
    """只读：这个任务现在存着的选项（账号级按登录账号，普通按存档）；没有不建。"""
    if spec.account_wide:
        wide = store.data.get("wide")
        mine = wide.get(acc.get("username", "")) if isinstance(wide, dict) else None
        cfg = mine.get(spec.id) if isinstance(mine, dict) else None
    else:
        cfg = store.save_view(acc, slot)
    opts = cfg.get("options") if isinstance(cfg, dict) else None
    got = opts.get(spec.id) if isinstance(opts, dict) else None
    return got if isinstance(got, dict) else {}


# ---- 组执行项（电脑“开始”/单个任务/指定任务、控制接口、定时、手机执行器共用）
MANUAL_MARKED = frozenset({"double11_dog"})  # 单独执行时在选项里带上 manual=True 的任务（狗卡轮转：今天做过也再做一轮）


def merged_wide(store: Any, picked: list[dict[str, Any]], wide: Mapping[str, bool], saver: Callable, tasks: Iterable[str]) -> list:
    """指定的账号级任务（各按自己选的存档）：落在同一个存档上的并成一次登录。"""
    merged = {}
    for tid in tasks:
        if tid not in wide:
            continue
        for item in store.wide_accounts(picked, wide, saver, only=tid):
            key = (item.config.username, item.config.record_index)
            previous = merged.get(key)
            merged[key] = item if previous is None else replace(
                previous,
                tasks=tuple(dict.fromkeys((*previous.tasks, *item.tasks))),
                options={**previous.options, **item.options},
            )
    return list(merged.values())


def narrow_tasks(accounts: list, specs: Mapping[str, Any], wide: Iterable[str], only: str | None = None,
                 tasks: Iterable[str] | None = None) -> list:
    """各存档的执行项只留这次要做的任务。only：单个任务；tasks：指定的几个；都没有 = 勾选的日常（去掉账号级和周常）。"""
    wide = set(wide)
    if tasks:
        regular_tasks = tuple(t for t in tasks if t not in wide)
        return [replace(a, tasks=regular_tasks) for a in accounts]  # 账号级周常走其选定存档，普通周常按当前存档及归库设置执行
    if only:  # 单个任务：账号级任务只走 wide（用它自己选的存档），普通任务对每个选中存档执行
        if only in wide:
            return []
        marked = only in MANUAL_MARKED  # 这些任务要知道是用户单独点的“执行”（定时只勾它一项时任务集合也一样，分不出来）
        return [replace(a, tasks=(only,), tidy=None,  # 单个任务不归库
                        options={**a.options, only: {**a.options.get(only, {}), "manual": True}} if marked else a.options) for a in accounts]
    return [replace(a, tasks=tuple(t for t in a.tasks if t not in wide and is_daily_task(specs.get(t)))) for a in accounts]


def run_items(store: Any, picked: list[dict[str, Any]], narrow: list, specs: Mapping[str, Any], wide: Mapping[str, bool], saver: Callable,
              only: str | None = None, tasks: list[str] | None = None, with_wide: bool = True) -> list:
    """要执行的执行项：账号级在前（tasks：指定的，落在同一存档的合成一次登录；only：只这一个；都没有：开着的），
    再是 narrow（各存档的执行项）里这次要做的任务，没任务的去掉。with_wide=False：不做账号级（只写了存档时）。"""
    front = (merged_wide(store, picked, wide, saver, tasks) if tasks else store.wide_accounts(picked, wide, saver, only)) if with_wide else []
    return [a for a in front if a.tasks] + [a for a in narrow_tasks(narrow, specs, wide, only, tasks) if a.tasks]


# ---- 周常“自动配置并执行”（周常页按钮、控制接口 auto run=true、“周常”定时、手机 weekly 共用）
@dataclass(frozen=True)
class WeeklyPlan:
    """一个账号“自动配置并执行”要的设置（主线程里备好，工作线程只读）。"""
    bases: Mapping[int, Any]              # 存档 → 这个存档的执行项（选项照设置）
    wides: list                           # 账号级周常的执行项（按它自己选的存档，落在同一存档的合成一次登录）
    reads: tuple                          # 自动配置要读的任务（时光之舟看板顺便刷新）
    run_ids: tuple[str, ...]              # 要考虑的任务
    wide: frozenset[str]                  # 其中的账号级任务
    skip: Mapping[int, frozenset[str]]    # 存档 → 不做的：开关没开的、该选的没选的、归别的定时项管的
    missing: Mapping[int, list[str]]      # 存档 → 打开了却该选的没选的（给人看）


def weekly_reads(specs: Mapping[str, Any], run_ids: Iterable[str] | None = None) -> list:
    """自动配置要登录读的任务：要考虑的任务里带 auto 的，加上时光之舟（看板顺便刷新）。"""
    ids = weekly_run_ids(specs) if run_ids is None else run_ids
    return [specs[t] for t in ids if specs[t].auto] + [specs[time_boat.ID]]


def weekly_plan(store: Any, acc: dict[str, Any], slots: Iterable[int], specs: Mapping[str, Any], wide: Mapping[str, bool], saver: Callable,
                run_ids: Iterable[str] | None = None, covered: Callable[[str, int], bool] | None = None, peers: Any = None) -> WeeklyPlan:
    """主线程里调。run_ids：要考虑的任务（缺省 = 周常页通用任务表；定时去掉有自己定时项的）；
    covered(任务, 存档)：归别的定时项管、这里不做的（上古蛮荒定时选了的存档）；peers：给执行项带上（师徒试炼要登录另一个账号）。"""
    run_ids = tuple(weekly_run_ids(specs) if run_ids is None else run_ids)
    bases, skip, missing = {}, {}, {}
    for slot in slots:
        on = weekly_on(store.save_view(acc, slot), wide)
        out = {t for t in run_ids if covered is not None and covered(t, slot)}
        missing[slot] = [t for t in run_ids if t in on and t not in out
                         and unpicked(specs[t], task_options(store, acc, slot, t, wide))]
        skip[slot] = frozenset(t for t in run_ids if t not in on) | out | frozenset(missing[slot])
        bases[slot] = store.to_account(acc, saver(acc), slot)
    wides = merged_wide(store, [acc], wide, saver, [t for t in run_ids if t in wide])
    if peers is not None:
        bases = {s: replace(b, peers=peers) for s, b in bases.items()}
        wides = [replace(w, peers=peers) for w in wides]
    return WeeklyPlan(bases, wides, tuple(weekly_reads(specs, run_ids)), run_ids, frozenset(t for t in run_ids if t in wide), skip, missing)


def weekly_ids(plan: WeeklyPlan, slot: int, value: Mapping[str, Any], counts: Mapping[str, str] | None = None,
               pending: bool | None = None) -> tuple[list[str], dict[str, int]]:
    """一个存档自动配置读到的 → (要执行的任务, 各任务次数)，跳过 plan.skip 里的。
    counts：周常页按钮用次数框里的文字定做不做（次数照设置里存的，次数框一改就存了），这时不另给次数；
    pending：上届奖励还有没有没领的（按钮看存档里记的状态）；None = 看 value 里读到的。"""
    times = {t: n for t, n in value.items() if whole(n)}
    if pending is None:
        state = value.get(last_rewards.ID)
        pending = state[1] if isinstance(state, tuple) and len(state) > 1 else None
    texts = {t: str(n) for t, n in times.items()} if counts is None else counts
    ids = weekly_auto_run_ids(plan.run_ids, texts, pending is not False)
    return [t for t in ids if t not in plan.skip.get(slot, ())], times if counts is None else {}


def _with_times(options: Mapping[str, Any], tids: Iterable[str], times: Mapping[str, int | None]) -> dict[str, Any]:
    out = deepcopy(dict(options))
    for t in tids:
        if times.get(t) is not None:
            out.setdefault(t, {})["times"] = times[t]
    return out


def weekly_items(plan: WeeklyPlan, values: Mapping[int, Mapping[str, Any]], counts: Mapping[str, str] | None = None,
                 pending: bool | None = None) -> tuple[list, list[int]]:
    """各存档自动配置读到的（values：存档 → 读到的；没读到的存档不在里面）→ (要执行的执行项, 没有要做的存档)。
    开着开关、次数大于 0 的周常、两个商店、没领的上届奖励；账号级周常一个账号只做一次，次数用第一个读到它的存档的。
    counts、pending：见 weekly_ids（周常页按钮）。"""
    runs, wide_times, idle = [], {}, []
    for slot, base in plan.bases.items():
        if slot not in values:
            continue
        ids, times = weekly_ids(plan, slot, values[slot], counts, pending)
        if not ids:
            idle.append(slot)
        for t in ids:
            if t in plan.wide:
                wide_times.setdefault(t, times.get(t))
        regular = [t for t in ids if t not in plan.wide]
        if regular:
            runs.append(replace(base, tasks=tuple(regular), options=_with_times(base.options, regular, times)))
    wides = []
    for item in plan.wides:
        tasks = tuple(t for t in item.tasks if t in wide_times)
        if tasks:
            wides.append(replace(item, tasks=tasks, options=_with_times(item.options, tasks, wide_times)))
    return wides + runs, idle


def store_auto(store: Any, acc: dict[str, Any], slot: int, value: Mapping[str, Any], specs: Mapping[str, Any], wide: Mapping[str, Any]) -> list[str]:
    """自动配置读到的存进设置：次数进选项（账号级的存在账号上），时光之舟快照、上届奖励领取状态进存档 profile。返回没读到的任务名。不存盘。"""
    skipped = []
    for tid, n in value.items():
        if isinstance(n, tuple):
            if tid == time_boat.ID:  # 看板快照：和“读取”一样
                results.merge_profile(store.save_cfg(acc, slot), n[1])
            elif tid == last_rewards.ID:  # (文字, 是否还有没领的, 各入口的领取状态, 周序号)
                store.save_cfg(acc, slot).setdefault("profile", {})[last_rewards.ID] = {"states": n[2], "week": n[3]}
        elif not isinstance(n, int):
            skipped.append(specs[tid].title)
        else:
            cfg = store.wide_cfg(acc.get("username", ""), tid, wide[tid]) if tid in wide else store.save_cfg(acc, slot)
            cfg.setdefault("options", {}).setdefault(tid, {})["times"] = n
    return skipped
