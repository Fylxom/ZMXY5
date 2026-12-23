"""命令行控制开着的主程序（照 surge-cli，2026-11-22 用户要求）：``python -m zmxy.cli <命令> ...``。

主程序那边的接口见 ``mainwin/control/``：127.0.0.1 随机端口，端口和口令在 ``controller_path()``。
主程序没开就在后台打开它（不弹窗口，做完闲置 1 分钟自己退出；和定时任务的后台运行一样只有一份，不会和界面抢账号），
等接口起来再发命令；``--no-start`` 不打开。``open`` 显示窗口（后台在跑就把它叫出来）。
默认输出给人看，``--raw`` 原样输出接口回的 JSON（一行一个）。

命令：
  status                          在执行什么、定时队列、断点
  accounts                        账号和存档
  tasks   账号 存档               全部任务：开关、选项
  get     账号 存档 任务          一个任务的开关、选项、可用选项键
  set     账号 存档 任务 键=值…   改选项（之后一直生效，和在选择框里改一样）
  on|off  账号 存档 任务          开 / 关任务开关
  run     账号 存档 任务 [键=值…] 先改选项，再像“只执行「某任务」”一样单独执行，边做边打出进度（--no-wait 开始就走）
  start   [账号…] [--slot N…]     和点“执行”一样执行勾选的任务（不写账号 = 全部账号；写了 --slot 只做这几个存档、不做账号级）
  resume                          和点“继续”一样，从断点接着做（--no-wait 开始就走）；
                                  断点里有结果未知的项要加 --redo-unsure（确实没做成）或 --drop-unsure（跳过它们）
  stop    账号 [--now]            停这个账号的执行（正打着一场默认打完再停，--now 立即）
  log     [条数] [--account 名] [--task 任务] [--bad] [--history] [--full]   最近的日志，一条一句；--bad 只看有问题的；
                                  --history 看最近几天的（关过程序也在）；--full 展开每条：全部收获、说明、报错原文、过程
  watch                           一直打出新日志（Ctrl+C 停）
  timer   list | run 定时项       定时页：列出 / 立即执行
  timer   set 定时项 键=值…       定时页一行的设置：on、at（06:00）、weekdays（[0,3]，0=周一）、growth、session、delay
  timer   tick 定时项 账号 存档 on|off   选 / 取消一个存档（定时页点开那一项里的存档号）
  timer   log [条数] [--bad] [--full]   定时记录
  auto    账号 存档               周常页“自动配置”：登录读各周常现有次数，填进次数
  weekly  账号 存档               周常页“自动配置并执行”（--no-wait 开始就走）
  boat    账号 存档 [--no-read]   时光之舟：登录读一次再看能量和各目标次数（兑换用 run … time_boat levels=[目标] times=次数）
  recognize 账号 存档             活动页“识别结束活动”
  choices 账号 存档 任务 [--read] 选择框里能选什么（值和名字）、开关、现在选的；--read 先登录读角色信息
  pref    [键=值…]                全局开关：reserve、remind、jump、update_auto、update_preview、table_restart
  slot    账号 存档 [键=值…]      按存档的设置：no_pickup（不拾取）、tidy、tidy_every（同物归库）、reopen（自动打开进行中的活动）
  account add 键=值… | edit 账号 键=值… | delete 账号 --yes | reset 账号 [存档] --yes
                                  键：name、username、password、second_password（值原样当文字，不按 JSON 读；清空写 键=）
  phone   [账号…] [--dir 文件夹]  导出手机技能（不写 = 全部账号；默认放“下载”，--dir 换位置并记住）
  phone   --delete --yes          删掉导出过的手机包（换过位置的也删；包里有明文密码）
  update  [check|install|skip|mirror 线路|cancel] [--restart]   程序更新：看有没有新版和说明 / 下载装好（--restart 装好后重启）
  dogpool [show|set 账号:存档[:hub]…|clear|cards|export 种类=张数… --yes]   狗卡多号轮转：看 / 设置参加的号 / 集卡号的卡 / 导出兑换码
  uid     [页名|all]              上一次 UID 查询的资料：概要和页目录 / 某一页 / 全部
  saves   账号 任务 [键=值…]      账号级任务选存档：record=存档；通天河护送 claim_record=领奖存档；联盟贡献 multi=true week=[周一…周日]
  preview 账号 存档 任务 UID [角色编号]   竞技场 / 斗宠大会 / 藏宝洞“指定”的预览：只读查对方角色、战力、报名 / 洞府星级
  guess   账号                    世界Boss“估伤”：登录它的执行存档，估每分钟打掉每个祖巫百分之几
  open                            显示主程序窗口（后台在跑就叫出来，没开就正常打开）
  list                            不连主程序：列出全部任务 id 和选项键
账号写备注名或 4399 账号，任务写 id 或标题；值能按 JSON 读就按 JSON（8、true、[100011]），否则当字符串。
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterator

from . import logtext
from .checks import is_slot


def controller_path() -> Path:
    """端口、口令、进程号：放在主程序设置文件夹里（用户不想多开文件夹，2026-11-22）。
    只有主程序写它（它在 Claude 桌面版的打包环境外运行，写的是真实位置）；客户端只读，读真实文件不受虚拟化影响。"""
    from .store import settings_path
    return settings_path().with_name("controller.json")


def publish(port: int, token: str, pid: int) -> None:
    """主程序这边：把端口和口令写出来（先写 .tmp 再改名，客户端不会读到一半）。born = 主程序的启动时刻：进程号会被别的程序重用，加上它才认得准。"""
    from .store import write_file
    born = (_process(pid) or (None,))[0]
    write_file(controller_path(), json.dumps({"port": port, "token": token, "pid": pid, "born": born}))


def unpublish(pid: int) -> None:
    """主程序退出时删掉自己写的那份：端口之后可能被别的程序占用，留着的话客户端会把口令和命令发给它。"""
    target = controller_path()
    try:
        if json.loads(target.read_text(encoding="utf-8")).get("pid") == pid:  # 重启时新进程可能已经写了它的
            target.unlink()
    except (OSError, ValueError, AttributeError):
        pass


# ---- 主程序开着没有 / 打开它
def _process(pid: Any) -> tuple[int, str] | None:
    """这个进程的（启动时刻, 程序文件名小写）；不在了、已经退出、是别的用户的（打不开）→ None。文件名读不到 = 空。"""
    if os.name != "nt" or not isinstance(pid, int) or not 0 < pid < 1 << 32:
        return None
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.OpenProcess.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
    handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    handle = ctypes.c_void_p(handle)
    try:
        code, times = ctypes.c_ulong(), [ctypes.c_uint64() for _ in range(4)]
        if not k32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:  # STILL_ACTIVE
            return None
        if not k32.GetProcessTimes(handle, *map(ctypes.byref, times)):
            return None
        buf, size = ctypes.create_unicode_buffer(1024), ctypes.c_ulong(1024)
        named = k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
        return times[0].value, Path(buf.value).name.lower() if named else ""
    finally:
        k32.CloseHandle(handle)


def _alive(pid: int) -> bool:
    """这个进程还在、而且是 Python / 打包的主程序（防进程号被别的程序重用）。读不到名字：按还在算，宁可不重复打开。"""
    found = _process(pid)
    return found is not None and (not found[1] or found[1].startswith(("python", "zmxy")))


def running() -> bool:
    """看设置目录 instance.lock 里记的进程（QLockFile：第一行是进程号）还在不在。"""
    from .store import settings_path
    try:
        pid = int(settings_path().with_name("instance.lock").read_text(encoding="utf-8", errors="ignore").splitlines()[0])
    except (OSError, ValueError, IndexError):
        return False
    return _alive(pid)


def launch(window: bool = False) -> str:
    """打开主程序。默认后台（--control-run：不弹窗口，接口闲下来就退出）；window = 正常界面。
    用 WMI 从 Claude 桌面版的打包环境外面启动：从里面启动的进程写 AppData 会被虚拟化，和用户平时打开的不是同一份设置。"""
    if os.name != "nt":
        return "不是 Windows，没法自动打开"
    from .entry import CONTROL
    from .scheduling import FLAG, launch_command
    from .winpath import powershell
    try:
        cmd, cwd = launch_command()  # 和定时任务后台运行同一个程序（源码 = pythonw，不弹黑色命令行窗口；打包 = 外层 exe）
    except OSError as exc:
        return f"打开主程序失败：{exc}"
    cmd = [CONTROL if x == FLAG else x for x in cmd] if not window else [x for x in cmd if x != FLAG]
    line = subprocess.list2cmdline(cmd)
    script = ("$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{CommandLine=$env:ZR_LINE; CurrentDirectory=$env:ZR_CWD};"
              " exit $r.ReturnValue")
    try:
        done = subprocess.run([powershell(), "-NoProfile", "-NonInteractive", "-Command", script], stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
                              env={**os.environ, "ZR_LINE": line, "ZR_CWD": str(cwd)}, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        return f"打开主程序失败：{exc}"
    if done.returncode != 0:
        return f"打开主程序失败（{done.returncode}）"
    return "已打开主程序窗口" if window else "主程序没开，已在后台打开（不弹窗口，做完自己退出；要看界面用 open）"


# ---- 连接
class NotReachable(Exception):
    pass


def _controller() -> dict[str, Any] | None:
    try:
        got = json.loads(controller_path().read_text(encoding="utf-8"))
        return got if isinstance(got, dict) and isinstance(got.get("port"), int) else None
    except (OSError, ValueError):
        return None


def _connect() -> tuple[socket.socket, str]:
    info = _controller()
    if info is None:
        raise NotReachable("没有接口信息")
    if os.name == "nt":  # 主程序上次崩溃没来得及删：那个端口现在可能是别的程序的，不把口令发过去
        found = _process(info.get("pid"))
        if found is None or (info.get("born") or found[0]) != found[0]:  # born 是空的 = 主程序当时没读到自己的启动时刻，只认进程号
            raise NotReachable("主程序已经退出")
    try:
        return socket.create_connection(("127.0.0.1", info["port"]), timeout=3), str(info.get("token") or "")
    except OSError as exc:
        raise NotReachable(str(exc)) from exc


def connect(start: bool = True, wait: float = 120, say=print) -> tuple[socket.socket, str]:
    """连上主程序的接口；没开就打开它，等接口起来。"""
    try:
        return _connect()
    except NotReachable:
        pass
    was_running = running()
    if not was_running:
        if not start:
            raise NotReachable("主程序没开（去掉 --no-start 会自动打开）")
        say(launch())
    end = time.monotonic() + (wait if not was_running else 15)
    while time.monotonic() < end:
        time.sleep(1)
        try:
            return _connect()
        except NotReachable:
            continue
    raise NotReachable("主程序开着但接口没响应：可能是没有控制接口的旧版本，关掉重开一次" if was_running
                       else f"等了 {wait:.0f} 秒主程序的接口还没起来")


def request(cmd: str, args: dict[str, Any], *, start: bool = True, timeout: float | None = 60, say=print) -> Iterator[dict[str, Any]]:
    """发一条命令，逐行给出回的 JSON，直到 end。timeout = 每行之间最多等几秒（None = 一直等）。"""
    sock, token = connect(start, say=say)
    with sock:
        sock.settimeout(timeout)
        sock.sendall((json.dumps({"token": token, "cmd": cmd, "args": args}, ensure_ascii=False) + "\n").encode("utf-8"))
        buf = b""
        while True:
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                yield {"error": f"{timeout:.0f} 秒没有回音（任务可能还在执行，用 status / log 看）", "end": True}
                return
            if not chunk:
                yield {"error": "主程序断开了连接", "end": True}
                return
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    obj = json.loads(line.decode("utf-8"))
                    if not isinstance(obj, dict):
                        raise ValueError
                except ValueError:
                    yield {"error": "主程序回的内容看不懂（不是 JSON）：" + line[:200].decode("utf-8", "replace"), "end": True}
                    return
                yield obj
                if obj.get("end"):
                    return


# ---- 选项
def parse_value(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text


ACCOUNT_TEXT = ("name", "username", "password", "second_password")  # account add / edit：都是文字，原样发送


def parse_sets(pairs: list[str], text: tuple[str, ...] = ()) -> dict[str, Any]:
    """键=值 → dict。text 里的键原样当文字（密码 1e5、1.50、true、null、带引号的都不能按 JSON 读）。"""
    out = {}
    for pair in pairs:
        key, eq, value = pair.partition("=")
        if not eq or not key.strip():
            raise ValueError(f"选项要写成 键=值：{pair}")
        key = key.strip()
        out[key] = value if key in text else parse_value(value.strip())
    return out


def find_task(specs: dict[str, Any], name: str) -> Any:
    if name in specs:
        return specs[name]
    found = [s for s in specs.values() if s.title == name]
    return found[0] if len(found) == 1 else None


def option_keys(spec: Any) -> list[str]:
    """这个任务选择框里会存的选项键（任务代码可能还读别的键）。"""
    keys = []
    ch = spec.choices
    if ch is not None:
        if ch.items is not None:
            keys.append(ch.option)
        if ch.times:
            keys.append("times")
        keys += [k for k, _ in ch.toggles]
        keys += [pk.key for pk in ch.picks]
    if spec.modes:
        keys.append("mode(" + "/".join(v for v, _ in spec.modes) + ")")
    if spec.times_max and "times" not in keys:
        keys.append("times")
    return keys


def _list() -> int:
    from .core import named_tasks
    for spec in named_tasks().values():
        keys = option_keys(spec)
        wide = "  [账号级]" if spec.account_wide else ""
        print(f"{spec.id:<22}{spec.label:<12}{spec.group}{wide}" + (f"  选项：{', '.join(keys)}" if keys else ""))
    return 0


# ---- 给人看
def _opts(o: Any) -> str:
    return json.dumps(o, ensure_ascii=False) if o else "-"


def _record(row: dict[str, Any]) -> str:
    """账号级任务的执行存档：开着“多存档”时是按星期换的，写明是今天的。"""
    return f"{row['record']}（多存档·今天）" if row.get("multi") else str(row["record"])


def shown(value: Any) -> Any:
    """打印到终端前去掉控制字符（换行、制表符留着）：昵称里可以藏终端指令，打印出来能改剪贴板、改窗口标题、盖掉前面的字。"""
    if isinstance(value, str):
        return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", value)
    if isinstance(value, dict):
        return {shown(k): shown(v) for k, v in value.items()}
    return [shown(v) for v in value] if isinstance(value, (list, tuple)) else value


def raw(obj: Any) -> str:
    """--raw 打印的一行 JSON：\x7f-\x9f 也是控制字符，json 不管它们，换成 \\u 写法（读回来还是原样）。"""
    return re.sub(r"[\x7f-\x9f]", lambda m: f"\\u{ord(m[0]):04x}", json.dumps(obj, ensure_ascii=False))


def human(cmd: str, obj: dict[str, Any]) -> None:
    """接口回的一条，打成给人看的几行。按回的内容里有什么字段来认，一条里可能有好几种。"""
    obj = shown(obj)
    if "error" in obj:
        print("出错：" + obj["error"])
        return
    for key in ("note", "result"):
        if key in obj:
            print(obj[key])
    if "status" in obj and "task" in obj:  # run 的进度
        row = (time.strftime("%H:%M:%S"), obj["account"], obj["task"], obj["status"], obj["detail"])
        if obj["status"] != "progress" or logtext.of(row).brief:  # 全是接口数据的进度不打印，--raw 里有
            print(logtext.say(row))
    if "row" in obj:  # watch
        print(logtext.say(tuple(obj["row"])))
    if cmd == "status" and "jobs" in obj:
        _human_status(obj)
    if isinstance(obj.get("accounts"), list):
        for a in obj["accounts"]:
            print(f"{a['name']}  存档 {','.join(map(str, a['saves'])) or '-'}" + ("  [执行中]" if a["busy"] else ""))
    if "tasks" in obj:
        _human_tasks(obj)
    if cmd in ("get", "set", "on", "off") and "id" in obj:
        _human_task(obj)
    if "rows" in obj:
        _human_rows(obj)
    if "grid" in obj or (cmd == "choices" and "id" in obj):
        _human_choices(obj)
    for t in [obj["timer"]] if "timer" in obj else obj.get("timers") or ():
        _human_timer(t)


def _human_status(obj: dict[str, Any]) -> None:
    print("在执行：" + ("无" if not obj["jobs"] else ""))
    for j in obj["jobs"]:
        print(f"  {j['accounts']}（{j['kind']}）" + (f" 正打着：{'、'.join(j['fighting'])}" if j["fighting"] else ""))
    print("定时排队：" + ("、".join(f"{q['account']}{'' if q['slot'] is None else ' · 存档 ' + str(q['slot'])}「{q['task']}」"
                                 for q in obj["timer_queue"]) or "无"))
    print("断点：" + ("有（可以继续）" if obj["resume"] else "无"))
    if obj.get("selected"):
        print(f"界面选中：{obj['selected']['account']} · 存档 {obj['selected']['slot']}")


def _human_tasks(obj: dict[str, Any]) -> None:
    print(f"{obj['account']} · 存档 {obj['slot']}")
    for t in obj["tasks"]:
        extra = f" 执行存档 {_record(t)}" if t.get("wide") else ""
        print(f"  [{'开' if t['on'] else '  '}] {t['id']:<22}{t['title']:<12}{t['group']}{extra}  {_opts(t['options'])}")


def _human_task(obj: dict[str, Any]) -> None:
    print(f"{obj['title']}（{obj['id']}）开关：{'开' if obj['on'] else '关'}" + (f"  账号级，执行存档 {_record(obj)}" if obj.get("wide") else ""))
    print("选项：" + _opts(obj["options"]))
    if obj.get("keys"):
        print("可用选项键：" + ", ".join(obj["keys"]))


def _human_rows(obj: dict[str, Any]) -> None:
    """日志行，一条一句；--full（带着 trails）时下面缩进跟着展开的各段和过程。"""
    for i, row in enumerate(obj["rows"]):
        print(logtext.say(tuple(row)))
        if "trails" in obj:
            for line in logtext.unfold([*logtext.fresh(logtext.of(tuple(row)).parts, obj["trails"][i]), *logtext.process(obj["trails"][i])]):
                print("    " + line)


def _human_timer(t: dict[str, Any]) -> None:
    who = "；".join(f"{x['account']}:{','.join('账号级' if s is None else str(s) for s in x['slots'])}" for x in t["targets"])
    print(f"  [{'开' if t['on'] else '  '}] {t['id']:<20}{t['title']:<10}{t['when']}  {who or '还没选存档'}" + (f"  {_opts(t['settings'])}" if t.get("settings") else ""))


def _human_choices(obj: dict[str, Any]) -> None:
    print(f"{obj['title']}（{obj['id']}）现在：{_opts(obj['options'])}")
    if obj.get("modes"):
        print("mode：" + " / ".join(f"{v}={t}" for v, t in obj["modes"]))
    grid = obj.get("grid")
    if grid:
        print(f"{grid['key']}（选{grid['noun']}" + (f"，最多 {grid['limit']} 个" if grid["limit"] else "") + ("，每项可填次数" if grid["times"] else "") + "）：")
        print("  " + "  ".join(f"{v}={n}" for v, n in grid["items"]) if grid["items"] else "  （没有可选的）")
    for k, text, on in obj.get("toggles") or ():
        print(f"开关 {k}（{text}）：{'开' if on else '关'}")
    for pk in obj.get("picks") or ():
        kind = f"数字 {pk['number'][0]:g}–{pk['number'][1]:g}" if "number" in pk else "单选" if pk["single"] else "多选"
        items = "  ".join(f"{v}={n}" for v, n in pk.get("items") or ())
        print(f"{pk['key']}（{pk['label']}，{kind}）" + (f"：{items}" if items else ""))
    if obj.get("profile"):
        print("读到的：" + _opts(obj["profile"]))


# ---- 命令：每条一个函数，参数怎么写（@command）、发给主程序什么、等多久都在这一处
QUICK, READING, FOREVER = 60.0, 300.0, None  # 每行之间最多等几秒：马上能答的 / 要登录读，一次可能一两分钟 / 等到任务做完
Call = tuple[str, dict[str, Any], float | None]  # 发给主程序的（接口命令, 参数, 等多久）；接口命令见 mainwin/control/ 里标了 @command 的


class Usage(ValueError):
    """命令写得不对：main 里照 argparse 的样子报出来。"""


def arg(*names: str, **how: Any) -> tuple[tuple[str, ...], dict[str, Any]]:
    return names, how


def flag(name: str, text: str | None = None) -> tuple[tuple[str, ...], dict[str, Any]]:
    return (name,), {"action": "store_true", "help": text}


def save_slot(text: str) -> int:
    try:
        slot = int(text)
    except ValueError:
        slot = 0
    if not is_slot(slot):
        raise argparse.ArgumentTypeError("存档是 1-8")
    return slot


ACCOUNT, SLOT, TASK, SETS = arg("account"), arg("slot", type=save_slot), arg("task"), arg("sets", nargs="*")
NO_WAIT = flag("--no-wait", "开始就走，不等结果")
FULL = flag("--full", "展开每条（和界面上点开一样）：全部收获、说明、报错原文、过程")
BAD = flag("--bad", "只看有问题的（没做完、出错、结果未知、已暂停、待处理）")
COMMANDS: dict[str, tuple[tuple[Any, ...], Callable[[argparse.Namespace], Call]]] = {}


def command(name: str, *arguments: Any) -> Callable[[Callable[[argparse.Namespace], Call]], Callable[[argparse.Namespace], Call]]:
    def add(send: Callable[[argparse.Namespace], Call]) -> Callable[[argparse.Namespace], Call]:
        COMMANDS[name] = arguments, send
        return send
    return add


def _where(a: argparse.Namespace) -> dict[str, Any]:
    """这条命令写了的 账号 / 存档 / 任务 / 键=值，照名字放进参数。"""
    out = {key: getattr(a, key) for key in ("account", "slot", "task") if hasattr(a, key)}
    if hasattr(a, "sets"):
        out["set"] = parse_sets(a.sets)
    return out


def _plain(a: argparse.Namespace) -> Call:
    return a.cmd, _where(a), QUICK


def _reading(a: argparse.Namespace) -> Call:
    return a.cmd, _where(a), READING


COMMANDS |= {  # 写了什么就照样发什么的
    "status": ((), _plain), "accounts": ((), _plain), "open": ((), _plain), "tasks": ((ACCOUNT, SLOT), _plain),
    "get": ((ACCOUNT, SLOT, TASK), _plain), "set": ((ACCOUNT, SLOT, TASK, SETS), _plain), "saves": ((ACCOUNT, TASK, SETS), _plain),
    "pref": ((SETS,), _plain), "auto": ((ACCOUNT, SLOT), _reading), "recognize": ((ACCOUNT, SLOT), _reading), "guess": ((ACCOUNT,), _reading),
}


@command("watch")
def _watch(a: argparse.Namespace) -> Call:
    return "watch", {}, FOREVER


@command("off", ACCOUNT, SLOT, TASK)
@command("on", ACCOUNT, SLOT, TASK)
def _switch(a: argparse.Namespace) -> Call:
    return "switch", {**_where(a), "on": a.cmd == "on"}, QUICK


@command("slot", ACCOUNT, SLOT, SETS)
def _slot(a: argparse.Namespace) -> Call:
    return "slotcfg", _where(a), QUICK


@command("run", ACCOUNT, SLOT, TASK, SETS, NO_WAIT)
def _run(a: argparse.Namespace) -> Call:
    return "run", {**_where(a), "wait": not a.no_wait}, QUICK if a.no_wait else FOREVER


@command("start", arg("accounts", nargs="*"), arg("--slot", type=save_slot, action="append", dest="slots"), NO_WAIT)
def _start(a: argparse.Namespace) -> Call:
    return "start", {"accounts": a.accounts, "slots": a.slots, "wait": not a.no_wait}, QUICK if a.no_wait else FOREVER


@command("resume", flag("--redo-unsure", "结果未知的项用户核对过确实没做成：一起接着做"),
         flag("--drop-unsure", "结果未知的项做成了或拿不准：跳过它们，其余接着做"), NO_WAIT)
def _resume(a: argparse.Namespace) -> Call:
    if a.redo_unsure and a.drop_unsure:
        raise Usage("--redo-unsure 和 --drop-unsure 只能写一个")
    unsure = {"unsure": "redo" if a.redo_unsure else "drop"} if a.redo_unsure or a.drop_unsure else {}
    return "resume", {**unsure, "wait": not a.no_wait}, QUICK if a.no_wait else FOREVER


@command("stop", ACCOUNT, flag("--now", "正打着一场也立即停"))
def _stop(a: argparse.Namespace) -> Call:
    return "stop", {"account": a.account, "now": a.now}, QUICK


@command("log", arg("n", nargs="?", type=int, default=30), arg("--account", default=""), arg("--task", default="", help="只看这个任务（标题里包含就算）"),
         FULL, BAD, flag("--history", "看落盘的最近几天记录（关过程序也在，界面上的“历史”）"))
def _log(a: argparse.Namespace) -> Call:
    if a.n <= 0:
        raise Usage("条数要是正整数")
    return "log", {"n": a.n, "account": a.account, "task": a.task, "full": a.full, "history": a.history, "bad": a.bad}, QUICK


@command("timer", arg("action", choices=("list", "run", "set", "tick", "log")), arg("rest", nargs="*"), FULL, BAD)
def _timer(a: argparse.Namespace) -> Call:
    args: dict[str, Any] = {"action": a.action}
    if a.action in ("run", "set", "tick"):
        if not a.rest:
            raise Usage(f"timer {a.action} 要写定时项")
        args["item"] = a.rest[0]
    if a.action == "set":
        args["set"] = parse_sets(a.rest[1:])
    elif a.action == "tick":
        if len(a.rest) != 4 or not a.rest[2].isdigit() or a.rest[3] not in ("on", "off"):
            raise Usage("用法：timer tick 定时项 账号 存档 on|off")
        args.update(account=a.rest[1], slot=int(a.rest[2]), on=a.rest[3] == "on")
    elif a.action == "log":
        if len(a.rest) > 1 or a.rest and not (a.rest[0].isdigit() and int(a.rest[0]) > 0):
            raise Usage("用法：timer log [条数]（正整数）")
        args.update(n=int(a.rest[0]) if a.rest else 30, bad=a.bad, full=a.full)
    return "timer", args, QUICK


@command("weekly", ACCOUNT, SLOT, NO_WAIT)
def _weekly(a: argparse.Namespace) -> Call:
    return "auto", {**_where(a), "run": True, "wait": not a.no_wait}, READING if a.no_wait else FOREVER


@command("boat", ACCOUNT, SLOT, flag("--no-read", "不登录，只看上次读到的"))
def _boat(a: argparse.Namespace) -> Call:
    return "boat", {**_where(a), "read": not a.no_read}, READING


@command("choices", ACCOUNT, SLOT, TASK, flag("--read"))
def _choices(a: argparse.Namespace) -> Call:
    return "choices", {**_where(a), "read": a.read}, READING


@command("preview", ACCOUNT, SLOT, TASK, arg("uid", type=int), arg("role", nargs="?", type=int))
def _preview(a: argparse.Namespace) -> Call:
    return "preview", {**_where(a), "uid": a.uid, "role": a.role}, READING


@command("account", arg("action", choices=("add", "edit", "delete", "reset")), arg("rest", nargs="*"), flag("--yes", "确认删除 / 重置"))
def _account(a: argparse.Namespace) -> Call:
    args, rest = {"action": a.action, "yes": a.yes}, list(a.rest)
    if a.action != "add":
        if not rest:
            raise Usage(f"account {a.action} 要写账号")
        args["account"] = rest.pop(0)
    if a.action == "reset" and rest:
        if not rest[0].isdigit():
            raise Usage("用法：account reset 账号 [存档] --yes")
        args["slot"] = int(rest.pop(0))
    if a.action in ("add", "edit"):
        args["set"] = parse_sets(rest, ACCOUNT_TEXT)
    elif rest:
        raise Usage("多写了：" + " ".join(rest))
    return "account", args, QUICK


@command("phone", arg("accounts", nargs="*"), arg("--dir", default="", help="导出到哪个文件夹（记住，下次也用）"),
         flag("--delete", "删掉导出过的包（不导出）"), flag("--yes", "确认删除"))
def _phone(a: argparse.Namespace) -> Call:
    if a.delete:
        if a.accounts or a.dir:
            raise Usage("phone --delete 不和账号、--dir 一起写")
        return "phone", {"action": "delete", "yes": a.yes}, READING
    return "phone", {"accounts": a.accounts, **({"dir": a.dir} if a.dir else {})}, READING


@command("update", arg("action", nargs="?", default="check", choices=("check", "install", "skip", "mirror", "cancel")), arg("mirror", nargs="?"),
         flag("--restart", "装好后重启程序"))
def _update(a: argparse.Namespace) -> Call:
    mirror = {"mirror": a.mirror} if a.action == "mirror" and a.mirror else {}
    return "update", {"action": a.action, "restart": a.restart, **mirror}, FOREVER if a.action == "install" else 120.0


@command("dogpool", arg("action", nargs="?", default="show", choices=("show", "set", "clear", "cards", "export")), arg("rest", nargs="*"),
         flag("--yes", "确认导出兑换码"))
def _dogpool(a: argparse.Namespace) -> Call:
    args: dict[str, Any] = {"action": a.action, "yes": a.yes}
    if a.action == "set":
        args["members"] = [_member(item) for item in a.rest]
    elif a.action == "export":
        args["want"] = parse_sets(a.rest)
    elif a.rest:
        raise Usage("多写了：" + " ".join(a.rest))
    return "dogpool", args, READING


def _member(item: str) -> dict[str, Any]:
    parts = item.split(":")
    if len(parts) not in (2, 3) or not parts[1].isdigit() or (len(parts) == 3 and parts[2] != "hub"):
        raise Usage(f"参加的号写成 账号:存档 或 账号:存档:hub（集卡号）：{item}")
    return {"account": parts[0], "slot": int(parts[1]), "hub": len(parts) == 3}


@command("uid", arg("page", nargs="?", default=""))
def _uid(a: argparse.Namespace) -> Call:
    return "uid", {"page": a.page}, QUICK


# ---- 入口
def _fix_output() -> None:
    """打包版是窗口程序（console-mode=attach）：从终端 / 管道运行时接上它的输出；什么都没接时 stdout 是 None，丢掉输出别崩。"""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = sys.stdout
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass


def _parser() -> argparse.ArgumentParser:
    from .tablesync import frozen
    ap = argparse.ArgumentParser(prog="ZMXY5.exe cli" if frozen() else "python -m zmxy.cli", description="控制开着的主程序（不用点界面）",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split("命令：", 1)[1])
    ap.add_argument("--raw", action="store_true", help="原样输出 JSON")
    ap.add_argument("--no-start", action="store_true", help="主程序没开也不自动打开")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    for name, (arguments, _send) in COMMANDS.items():
        p = sub.add_parser(name)
        for names, how in arguments:
            p.add_argument(*names, **how)
    return ap


def _open(as_json: bool) -> int | None:
    """open：主程序没开就正常打开它，返回退出码；已经开着 → None，再发命令叫它显示窗口。"""
    try:
        sock, _token = _connect()
        sock.close()
        return None
    except NotReachable:
        if running():
            return None
    text = launch(window=True)
    ok = text.startswith("已打开")
    print(raw({"result" if ok else "error": text, "end": True}) if as_json else text)
    return 0 if ok else 2


def main(argv: list[str] | None = None) -> int:
    _fix_output()
    ap = _parser()
    a = ap.parse_args(argv)
    if a.cmd == "list":
        return _list()
    if a.cmd == "open" and (code := _open(a.raw)) is not None:
        return code
    try:
        cmd, args, timeout = COMMANDS[a.cmd][1](a)
    except ValueError as exc:  # Usage，或者 键=值 写得不对
        ap.error(str(exc))
    say = (lambda s: print(raw({"note": s}))) if a.raw else print
    code = 0
    try:
        for obj in request(cmd, args, start=not a.no_start, timeout=timeout, say=say):
            if a.raw:
                print(raw(obj), flush=True)
            else:
                human(a.cmd, obj)
                sys.stdout.flush()
            if "error" in obj:
                code = 1
    except NotReachable as exc:
        print(raw({"error": str(exc)}) if a.raw else f"连不上主程序：{exc}")
        return 2
    except KeyboardInterrupt:
        return 130
    return code


if __name__ == "__main__":
    raise SystemExit(main())
