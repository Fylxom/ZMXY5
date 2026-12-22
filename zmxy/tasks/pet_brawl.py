"""灵宠乱斗（定时页）：开始匹配后挂机，自动打到今日乱斗币拿满（``petBattleMoneyDayNum``，现为 20）就停。

开放时间读 ``OpenTime``（``PetBattleHelper.openTimeType`` + 星期），不在时段内不匹配。流程对照客户端 PetWarProxy / PetBrawlManager：

* ``petPvpHandler.matchStart {}`` → 服务器推 ``onPrepareCreateOnlineCopy``（房间号）→ 客户端加载完发一次
  ``waitingRoomHandler.changePlayerStatus {roomId, status:4}``（准备好）；
* 之后服务器按回合推 ``onPetPvpBtlChangeState``：``btlStage`` 0 = 摆阵（选择最低战力宠物），
  1 = 加载（每 2 秒发 ``petPvpRoomHandler.loadingEnd {roomId}`` 直到进战斗），2 = 战斗。
  战斗是双方客户端各自本地演算再报 ``setBtlResult {roomId, btlResult, hps}``；**这里不演算**：我方上阵宠物战力
  ≥ 对手 ``WIN_RATIO`` 倍就报赢（只看对手宝符：带了换汤不换药就按互换后的战力比；带了我菜你也菜不报赢）（对手客户端也会算出自己输），对手 ≥ 我方 WIN_RATIO 倍就报输，其余不上报、等服务器判（真机 12-01：一方不报服务器照样判胜负、不判平，但一局约 110 秒）。一方输 3 局或打满 5 局才结算。
  （2026-12-01 前一律报输：对手宠物弱得多时它的客户端报输、我们也报输，这局判平，白打。）
* ``onPetPVPFinish`` = 一场结束，里面有 ``addPetBtlM``（本场乱斗币）和刷新后的 ``everyDaySetting``，据此判断是否到上限。

出战宠物、宝符可以事先在游戏里配好；没配时服务器随机。匹配超时最多重试 ``MATCH_RETRY_MAX`` 次（不算场次）；其他服务器拒绝、整场超时仍停止。排队中停下会先取消匹配。
例外（真机 2026-10-09）：对手中途退出时，上报会被拒绝“战斗已完成”、没有结算推送、也不给乱斗币——这一场不算次数，重新开一局（一次执行最多补 ``REPLAY_MAX`` 局）。
结算 ``winType`` 2 = 战斗异常（游戏里显示“战斗异常”；真机 11-17：第 1 局双方都报输判平、后来对方逃跑，乱斗币+0）同样处理：重读币数，没涨就重开。
某一局双方都报输，服务器判这局平（``btlWin`` 里是 ``''``），一直如此；双方都报赢斗神大会证实会成战斗异常，所以报赢要差距够大。
每场都打完、中途不逃跑（用户 2026-12-01 定）。匹配时看对手整队像送分的、会拖满时间（``gifter``），
就在报“准备好”之前离开，下次发起匹配带上他（``blacklist``，服务器只认一个 UID）（真机 12-01：匹配结果后离开不禁赛、不记逃跑、对战记录里没有）。
v4811 起斗神大会每场也给乱斗币（真机 +3），和灵宠乱斗共用 ``addPetPvpM`` 与每日上限，所以开打时币数可能不是 5 的倍数。
被顶号打断（recheck）：匹配和对局不花东西，重跑开头重新读今日乱斗币，拿满就不再打。
"""

from __future__ import annotations

import random
import sys
import threading
import time
import traceback
from dataclasses import replace

from .. import data, dungeon, online, protocol as p, state
from . import match_start
from ..core import BLOCKED, SKIPPED, SUBMITTED, TaskContext, TaskResult, UncertainOutcome, task
from ..taskdef import is_kicked
from ..online import R_STATUS as R_READY

ID = "pet_brawl"
R_START = "scene.petPvpHandler.matchStart"
R_CANCEL = "scene.petPvpHandler.matchCancel"
R_LOADED = "room.petPvpRoomHandler.loadingEnd"
R_RESULT = "room.petPvpRoomHandler.setBtlResult"
R_SET_PET = "room.petPvpRoomHandler.setPetPvpWaitPet"  # 摆阵阶段换上阵宠物 {roomId, index}
R_INFO = "scene.petPvpHandler.getPetPVPInfo"  # 客户端打开灵宠乱斗界面时先发，服务器据此初始化
PREPARE, STAGE, FINISH = "onPrepareCreateOnlineCopy", "onPetPvpBtlChangeState", "onPetPVPFinish"
MATCH_RESULT, EXIT, ABNORMAL = "onPVPMatchResult", "onPetPvpBtlExit", "onCopyAbnormal"
ROBOT = "onPetPVPMatchRobot"  # v4850 起匹配会配到人机：推送（或 matchStart 响应）带 pvpRobot、copyId，客户端改走万兽秘境那套请求
ROUTES = (PREPARE, STAGE, FINISH, MATCH_RESULT, EXIT, ABNORMAL, ROBOT)
R_PVE_ENTER = "scene.petPvpHandler.enterPveWait"  # 人机局（和万兽秘境共用）：进场 {copyId}
R_PVE_START = "scene.petPvpHandler.startPveBattle"  # 每局开打 {}
R_PVE_END = "scene.petPvpHandler.endPveBattle"  # 每局上报 {btlResult, hps}；响应 finish 为真 = 整场结算
ROBOT_LAYER = -1        # PetBattleDungeonPve 里人机局那一行（id 1000“PVP人机”）的 layerId
# 排查“对手中途逃跑”有没有信号：客户端监听、可能跟房间进出有关的推送，收到只整条写日志、不处理（2026-11-17 加）
JOIN = "onPlayerJoinWaitingRoom"  # 和匹配结果同时到：room.players 带双方全部出战宠物 btlPets（含战力），这时还没进房
WATCH = ("onPlayerChangeStatus", "onPlayerLeaveWaitingRoom", JOIN, "onKickOutWaitingRoom", "onExitMap")
PET_BRAWL_DUNGEONS = {2000101, 2000201}  # v4760 LevelConfigVO.isPetBrawl()
KEY = "addPetPvpM"      # everyDaySetting：今日已得乱斗币
# 斗神大会结算也给乱斗币（客户端 GameOverView 斗神那段显示“乱斗币+addPetBtlM”），和乱斗共用这个每日上限：
# 真机 2026-12-15 账号1 存档2 先打了 3 场斗神，灵宠乱斗开打前这里已经是 12。所以乱斗开打前就可能离上限不远，甚至已满
MATCH_WAIT = 300.0      # 匹配最长等待（用户指定）
MATCH_RETRY_MAX = 2     # 每场匹配超时后最多重试次数（加上首次，最多匹配 3 次）
MATCH_TOTAL = 1200.0    # 一场（含 5 回合）最长时间
LOAD_DELAY = 4.0        # 模拟加载耗时：收到推送后这么久才上报
FIGHT_DELAY = 6.0       # 进入每一局后这么久上报结果（客户端打完还要等 2.6 秒）
WIN, LOSE = 5, 4
WAIT = 0  # round_result：这局不上报，等服务器判（不是服务器的 btlResult）        # setBtlResult.btlResult：5 赢 / 4 输 / 2 平
# 我方上阵宠物战力 ≥ 对手的这么多倍才报赢：差这么多，对手（真人客户端本地演算）也会算出自己输，两边一致；
# 双方都报输这一局判平（真机一直如此），白白多打一局。差得不够多不上报（12-01 起，原来报输），避免双方都报赢（斗神大会证实会变成战斗异常）
WIN_RATIO = 3.0
ACK_GAP = 2.0           # loadingEnd 间隔（客户端 setInterval 2000）
REPLAY_MAX = 3          # 对手中途退出、没给币的场不算次数，重新开一局；一次执行最多补这么多局
KICK_RETRY_MAX = 2      # 对局中被服务器踢下线：重新登录接着打，一次执行最多这么多次
KICK_WAIT = 30.0        # 被踢后等这么久再登录（立刻登录容易撞上服务器还在清理这一场）
ESCAPE_MAX = 20         # 一次执行最多开局前离开这么多次（真机 12-01：报准备好之前离开不禁赛；这个只防死循环）
LEAVE_WAIT = 3.0        # 开局前离开后等这么久重新登录（真机 12-01：3 秒重登 1.5 秒、马上能匹配）
GIFT_PETS = 3           # 出战宠物里至少这么多只弱宠（< DEFAULT_PET / WIN_RATIO）才算送分的；我们和对手都是才躲
DEFAULT_PET = 1258083   # 系统默认宠物的战力（没自己配的格子就是它，用户确认）


class MatchTimeout(dungeon.Stop):
    """仅未匹配到对手时的超时可重试；本地等满时先确认取消排队成功。"""

    def __init__(self, message: str, *, server_timeout: bool = False) -> None:
        super().__init__(message)
        self.server_timeout = server_timeout


class Escape(dungeon.Stop):
    """主动逃跑：断线、重新登录、接着匹配（_Day.escape）。uid：逃开的对手。"""

    def __init__(self, message: str, uid: str = "") -> None:
        super().__init__(message)
        self.uid = uid


def is_robot(cid) -> bool:
    """copyId 是不是灵宠乱斗的人机局（PetBattleDungeonPve 里 layerId -1 的那一行）。只进这一种：万兽秘境的关免费次数用完会扣点券。"""
    try:
        row = data.row("PetBattleDungeonPve", state.num(cid) if state.num(cid) is not None else "")
    except data.DataError:
        return False
    return isinstance(row, dict) and state.num(row.get("layerId")) == ROBOT_LAYER


def robot_match(ctx: TaskContext, msg) -> tuple[str, int | None]:
    """匹配到人机（客户端 v4850 PetBrawlManager.enterPveRobot → enterPveWait(copyId, pvpRobot)）：和万兽秘境一样
    enterPveWait {copyId} → 每局 startPveBattle / endPveBattle，人机没有对手客户端上报，**每局直接报输**
（用户 2026-12-16：原来报赢，人机局全胜胜率涨得不自然；报输不掉积分、乱斗币照给输的那份，见下面真机）；
    结算（finish）客户端当成 onPetPVPFinish 处理，里面有 addPetBtlM 和 everyDaySetting。返回同 one_match。
    真机 2026-12-15（账号1 存档2，13:29，每局故意报输连打 5 场）：5 场全是人机，都在 matchStart 的响应里直接给
    {'pvpRobot': 1, 'copyId': 1000, 'dungeonId': 2000201}（不等推送）；一场约 10 秒；人机局报输结算 winType 0、addScore 0
    （积分不掉），乱斗币照给输的那份（+5，到上限后 +0），failProtect 每场减 1。连败是不是配人机的条件没测出来（第 1 场就是人机）。"""
    from . import pet_brawl_pve as pve  # 万兽秘境的座位（hps 顺序）和每局等待，真机验证过报赢能结算
    cid = state.num(state.find(msg, "copyId", depth=2))
    if not is_robot(cid):
        raise dungeon.Stop(f"匹配到人机，但 copyId={cid} 不是数据表里的人机局，未进入：{str(msg)[:200]}")
    ctx.log(f"灵宠乱斗：匹配到人机（copyId {cid}），每局直接报输")
    ctx.engage(True)
    try:
        ctx.request(R_PVE_ENTER, {"copyId": cid})
        for n in range(1, pve.ROUND_MAX + 1):
            if not ctx.sleep(random.uniform(*pve.WAIT_DELAY), background=False) or ctx.stopped:
                raise dungeon.Stop("已被用户停止")
            start = ctx.request(R_PVE_START, {})
            session = state.num(state.find(start, "session", depth=2))
            if session is None or session <= 0:
                raise dungeon.Stop(f"人机第 {n} 局开打响应里没有 session，认不出座位，未上报：{str(start)[:200]}")
            if not ctx.sleep(random.uniform(*pve.FIGHT_DELAY), background=False) or ctx.stopped:
                raise dungeon.Stop("已被用户停止")
            body = {"btlResult": LOSE, "hps": pve.hps(session, round(random.uniform(*pve.HP_LEFT), 3))[::-1]}  # 自己 0，人机剩血
            reply = ctx.request(R_PVE_END, body)
            ctx.log(f"灵宠乱斗：人机第 {n} 局（session {session}）报输，响应 {str(reply)[:160]}")
            if state.find(reply, "finish", depth=2):
                win, add = state.num(state.find(reply, "winType", depth=2)), state.num(state.find(reply, "addPetBtlM", depth=2))
                if win != 0:  # 真机 2026-12-15 报输结算 winType 0
                    raise dungeon.Stop(f"人机局报输后结算不是输（winType={win}）：{str(reply)[:300]}")
                return f"人机局（报输）打了 {n} 回合，乱斗币+{add if add is not None else '?'}", state.used(reply, KEY)
        raise dungeon.Stop(f"人机局打满 {pve.ROUND_MAX} 局还没结算")
    finally:
        ctx.engage(False)


def open_panel(ctx: TaskContext) -> dict:
    """像客户端点开灵宠乱斗界面：getPetPVPInfo（服务器据此初始化；用户观察到客户端要点开灵宠乱斗，逃跑的 5 分钟冷却才开始算）。
    返回响应里的 pet；顺带把赛季里的逃跑字段写进日志（escape / escapeMax / escapeTime，查冷却从哪一刻算起）。失败抛 AllianceError。"""
    got = ctx.request(R_INFO, {})
    season = state.find(got, "petPvpSeason", depth=4)
    if isinstance(season, dict):
        fields = {k: v for k, v in season.items() if "escape" in k.lower() or k in ("total", "win", "failMax")}
        log = season.get("log")
        if isinstance(log, list):  # 对战记录（时间 胜负 对手名 … reportId 回放码）：看离开的那场有没有留下
            fields["log"] = f"{len(log)} 条，最后 {log[-3:]}"
        if fields:
            ctx.log(f"灵宠乱斗：赛季记录 {fields}")
    pet = state.find(got, "pet", depth=3)
    return pet if isinstance(pet, dict) else {}


class Fled(Exception):
    """这一场没正常打完、可能不给币，调用方重读乱斗币，没涨就重开（算进 REPLAY_MAX）。参数 =（打到第几回合，说明）。
    两种来源：上报时服务器说“战斗已完成”、没有结算推送（真机 10-09：对手中途退出）；
    结算 winType 2 = 战斗异常（真机 11-17：第 1 局双方都报输判平、对方逃跑，乱斗币+0）。"""


def helper() -> dict:
    return data.row("PetBattleHelper", 1) or {}


def cap_of() -> int | None:
    n = state.num(helper().get("petBattleMoneyDayNum"))
    return n if n and n > 0 else None


def open_now(now: int | None) -> bool | None:
    kind = state.num(helper().get("openTimeType"))
    if kind is None or now is None:
        return None
    row = data.row("OpenTime", kind + state.week_index(now)) or {}
    return state.in_windows(row.get("time"), now)


def cancel(ctx: TaskContext) -> None:
    try:
        reply = ctx.request(R_CANCEL, {})
        ctx.log(f"灵宠乱斗：取消匹配，响应 {str(reply)[:120]}")
    except (p.AllianceError, UncertainOutcome) as exc:
        ctx.log(f"灵宠乱斗：取消匹配失败（{exc}），不追究")


def watchdog(ctx: TaskContext, ident: int, beat: list[float], done: threading.Event) -> None:
    """调试用：循环 20 秒没走动（卡在某个调用里）就把工作线程的调用栈写进日志，看清卡在哪。"""
    while not done.wait(5.0):
        if time.monotonic() - beat[0] > 20.0:
            frame = sys._current_frames().get(ident)
            ctx.log("灵宠乱斗：疑似卡住，调用栈：" + " | ".join(
                f"{x.name}:{x.lineno}" for x in traceback.extract_stack(frame)[-6:]) if frame else "灵宠乱斗：疑似卡住（取不到调用栈）")
            beat[0] = time.monotonic()


def _is_me(player, uid: str) -> bool:
    return isinstance(player, dict) and str(player.get("uid", player.get("playerId"))) == uid


def seats(players, uid: str) -> str:
    """排查用：各座位是谁、上阵/手牌下标、各宠物剩余血量（推送里有的话）。"""
    out = []
    for pl in players if isinstance(players, list) else []:
        if not isinstance(pl, dict):
            continue
        pets = pl.get("btlPets") if isinstance(pl.get("btlPets"), list) else []
        hp = [x.get("hp") for x in pets if isinstance(x, dict) and "hp" in x]
        who = "我" if _is_me(pl, uid) else f"对手{pl.get('playerId', pl.get('uid'))}"
        out.append(f"{who} 上阵{pl.get('onBtl')} 手牌{pl.get('btlCards')} 加载{pl.get('loading')}" + (f" 血{hp}" if hp else ""))
    return "；".join(out) or "推送里没有座位"


def player_flags(players, uid: str) -> str:
    """排查用：每个座位除宠物明细外的简单字段（看对手逃跑时有没有在线 / 退出之类的标记）。"""
    out = []
    for pl in players if isinstance(players, list) else []:
        if isinstance(pl, dict):
            flat = {k: v for k, v in pl.items() if isinstance(v, (str, int, float, bool)) or v is None}
            out.append(("我" if _is_me(pl, uid) else "对手") + str(flat))
    return "；".join(out)


def choose_pet(players, uid: str) -> tuple[int | None, str]:
    """摆阵阶段选战力最低的上阵。返回（要换上的 btlPets 下标；不用换/不选为 None，原因）。
    可选的宠物 = 手牌 btlCards + 已上阵 onBtl（客户端 PetBrawlUI.showPet）；战力都相同就不选，交给系统随机。"""
    rows = players if isinstance(players, list) else []
    me = next((pl for pl in rows if _is_me(pl, uid)), None)
    if me is None:
        return None, "摆阵推送里找不到自己"
    pets = me.get("btlPets") if isinstance(me.get("btlPets"), list) else []
    on = [i for i in (me.get("onBtl") or []) if isinstance(i, int) and i >= 0]
    cards = [i for i in (me.get("btlCards") or []) if isinstance(i, int) and i >= 0 and i not in on]
    power = {}
    for i in on + cards:
        value = state.num(pets[i].get("fightPower")) if i < len(pets) and isinstance(pets[i], dict) else None
        if value is None:
            return None, f"宠物 {i} 读不到战力，交给系统"
        power[i] = value
    if len(set(power.values())) <= 1:
        return None, f"可选宠物战力相同（{sorted(power.values())}），交给系统随机"
    low = min(power.values())
    if on and power[on[0]] == low:
        return None, f"已上阵的宠物战力最低（{low}），不换"
    pick = next(i for i in cards if power[i] == low)
    return pick, f"换上战力最低的宠物 {pick}（战力 {low}，可选 {sorted(power.values())}）"


def _gift_team(player) -> tuple[list[float], list[float]] | None:
    """看一方是不是在送分：（自配的宠物战力，其中的弱宠）；是送分的才返回，否则 None。
    出战 10 只 = 玩家自配的（0～5 只）+ 系统补的默认宠物（战力 DEFAULT_PET）；弱宠 = 不到默认宠物的 1/WIN_RATIO。
    至少 GIFT_PETS 只弱宠才算送分（用户定：带一两只弱宠可能是配宝符博弈，不算）。"""
    pets = player.get("btlPets") if isinstance(player, dict) and isinstance(player.get("btlPets"), list) else []
    team = [v for v in (state.num(x.get("fightPower")) for x in pets if isinstance(x, dict)) if v is not None and v > 0]
    own = [v for v in team if v != DEFAULT_PET]
    weak = [v for v in own if v * WIN_RATIO <= DEFAULT_PET]
    return (own, weak) if len(weak) >= GIFT_PETS else None


def gifter(players, uid: str) -> str | None:
    """开局前（匹配时 onPlayerJoinWaitingRoom 带双方全部出战宠物 btlPets 和战力）要不要躲开对手（用户 2026-12-01 定）：
    我们和对手都是送分的（_gift_team）才躲——双方都摆弱宠、谁都够不上 3 倍差，每局拖满约 110 秒。
    我们不是送分的就不管对手。是就返回说明，否则 None。"""
    rows = players if isinstance(players, list) else []
    me = next((pl for pl in rows if _is_me(pl, uid)), None)
    other = next((pl for pl in rows if isinstance(pl, dict) and not _is_me(pl, uid)), None)
    if me is None or other is None:
        return None
    ours, theirs = _gift_team(me), _gift_team(other)
    if ours is None or theirs is None:
        return None
    (own, low) = theirs
    return (f"我方自配 {len(ours[0])} 只里 {len(ours[1])} 只弱宠、对手自配 {len(own)} 只里 {len(low)} 只弱宠（最高 {max(low):g}，不到默认宠物 {DEFAULT_PET} 的 1/{WIN_RATIO:g}），"
            f"双方都在送分、每局会拖满时间")


def _on_power(player) -> float | None:
    """上阵宠物（btlPets[onBtl[0]]）的战力；读不到为 None。"""
    pets, on = player.get("btlPets"), player.get("onBtl")
    if not (isinstance(pets, list) and isinstance(on, list) and on and isinstance(on[0], int) and 0 <= on[0] < len(pets)):
        return None
    pet = pets[on[0]]
    return state.num(pet.get("fightPower")) if isinstance(pet, dict) else None


FULU_FIELDS = ("useFuLu", "petFuLu", "btlTianFu")  # 客户端开局按这三项给双方上宝符 / 天赋（PetBrawlManager.onPetPvpBtlChangeState）
COPY, SWAP = 3, 4  # PetBattleFuLu.effect_type：我菜你也菜（敌方属性变成和自己一样）/ 换汤不换药（双方属性互换）


def _fulus(player) -> list[tuple[int, str]] | None:
    """这位玩家开局带的宝符 / 天赋：[(effect_type, 名字)]。推送里一个宝符字段都没有（认不出带了什么）为 None。"""
    if not any(f in player for f in FULU_FIELDS):
        return None
    out = []
    for field in FULU_FIELDS:
        got = player.get(field)
        for fid in got if isinstance(got, list) else [got]:
            row = data.row("PetBattleFuLu", int(state.num(fid))) if state.num(fid) else None
            if isinstance(row, dict):
                out.append((state.num(row.get("effect_type")), str(row.get("name") or fid)))
    return out


def round_result(players, uid: str) -> tuple[int, list[float], str] | None:
    """这一局报什么：（btlResult，剩余血量比例，说明）。认不出自己和对手返回 None。
    血量顺序同推送里的 players（客户端 fightEnd 的 hps 就是这个顺序），输家 0、赢家 1。
    只看对手的宝符（程序不用宝符，用户定）：带了换汤不换药 → 开局双方属性互换，按互换后的战力比；
    带了我菜你也菜 → 双方属性一样，不报。我方战力 ≥ 对手 WIN_RATIO 倍报赢，对手 ≥ 我方 WIN_RATIO 倍报输，
    其余（含读不到战力、宝符）WAIT：不上报，等服务器判（用户 2026-12-01 定）。"""
    rows = players if isinstance(players, list) else []
    mine = [_is_me(pl, uid) for pl in rows]
    if len(rows) != 2 or mine.count(True) != 1:
        return None
    lose, win = [0.0 if m else 1.0 for m in mine], [1.0 if m else 0.0 for m in mine]
    me, other = (rows[0], rows[1]) if mine[0] else (rows[1], rows[0])
    ours, theirs = _on_power(me), _on_power(other)
    if ours is None or theirs is None:
        return WAIT, lose, f"读不到上阵宠物战力（我 {ours}，对手 {theirs}）"
    fulu = _fulus(other)
    if fulu is None:
        return WAIT, lose, f"我方战力 {ours:g}，对手 {theirs:g}，推送里看不出对手带了什么宝符"
    if any(e == COPY for e, _n in fulu):
        return WAIT, lose, f"我方战力 {ours:g}，对手 {theirs:g}，对手带了我菜你也菜（双方属性一样）"
    note = ""
    if any(e == SWAP for e, _n in fulu):  # 开局双方属性互换：对手原来的强宠属性到了我们这边
        ours, theirs = theirs, ours
        note = "对手带了换汤不换药，互换后"
    if theirs > 0 and ours >= theirs * WIN_RATIO:
        return WIN, win, f"{note}我方战力 {ours:g} ≥ 对手 {theirs:g} 的 {WIN_RATIO:g} 倍，按赢"
    if ours > 0 and theirs >= ours * WIN_RATIO:
        return LOSE, lose, f"{note}对手战力 {theirs:g} ≥ 我方 {ours:g} 的 {WIN_RATIO:g} 倍，按输"
    return WAIT, lose, f"{note}我方战力 {ours:g}，对手 {theirs:g}，差距不到 {WIN_RATIO:g} 倍"


class _Match:
    """一场对局进行中的状态：房间、打到第几局、到点要做的上报。one_match 的循环在“定时上报”和“处理推送”之间共用它。"""

    def __init__(self, ctx: TaskContext, uid: str, start: float) -> None:
        self.ctx, self.uid, self.start = ctx, uid, start
        self.connection_lost = False
        self.room, self.matched, self.rounds, self.last_push = "", False, 0, start
        self.ready_at = self.ack_at = self.report_at = None  # 到点要做的事：报准备好 / 报加载完成 / 报本局结果
        self.players, self.session = None, None
        self.stage, self.last_step = None, "匹配请求已响应，等待进房推送"
        self.idle = bool(ctx.options.get("idle"))  # 实测用：挂机，只报准备好/加载完成，不摆阵、不报每局结果，看服务器怎么判

    def report(self, now: float) -> None:
        """到点的上报，一次最多做一件。服务器拒绝时抛 AllianceError，由 one_match 处理。"""
        ctx, room = self.ctx, self.room
        if self.ready_at is not None and now >= self.ready_at:  # 客户端加载完发一次 status 4
            self.ready_at = None
            ctx.log("灵宠乱斗：发送“准备好”，等服务器响应…")
            self.last_step = "准备好请求待响应"
            reply = ctx.request(R_READY, {'roomId': room, 'status': 4})
            self.last_step = f"准备好已响应（code={reply.get('code')}），等待推送"
            ctx.log(f"灵宠乱斗：上报准备好，响应 {str(reply)[:120]}")
        elif self.ack_at is not None and now >= self.ack_at:  # 加载阶段每 2 秒报一次，直到进入战斗
            self.ack_at = now + ACK_GAP
            self.last_step = "加载完成请求待响应"
            reply = ctx.request(R_LOADED, {'roomId': room})
            self.last_step = f"加载完成已响应（code={reply.get('code')}），等待推送"
            ctx.log(f"灵宠乱斗：上报加载完成，响应 {str(reply)[:120]}")
        elif self.report_at is not None and now >= self.report_at:
            self.report_at = None
            if self.idle:
                ctx.log(f"灵宠乱斗：第 {self.session or self.rounds} 局，挂机模式不上报结果，等服务器判")
                self.last_step = f"第{self.session or self.rounds}局挂机未上报，等待推送"
                return
            decided = round_result(self.players, self.uid)
            if decided is None:
                raise dungeon.Stop("战斗推送里认不出自己和对手，未上报本局结果")
            result, hps, why = decided
            if result == WAIT:  # 用户 2026-12-01：差距大才报赢 / 报输；其他不报，等服务器判（真机：一方不报不会判平，约 110 秒一局）
                ctx.log(f"灵宠乱斗：第 {self.session or self.rounds} 局，{why}，不上报，等服务器判")
                self.last_step = f"第{self.session or self.rounds}局未上报，等待推送"
                return
            body = {"roomId": room, "btlResult": result, "hps": hps}
            ctx.log(f"灵宠乱斗：第 {self.session or self.rounds} 局，{why}，上报 {body}")
            self.last_step = f"第{self.session or self.rounds}局结果请求待响应"
            reply = ctx.request(R_RESULT, body)
            self.last_step = f"第{self.session or self.rounds}局结果已响应（code={reply.get('code')}），等待推送"
            ctx.log(f"灵宠乱斗：第 {self.session or self.rounds} 局上报响应 {str(reply)[:120]}")

    def on_push(self, route: str, b: dict, now: float) -> tuple[str, int | None] | None:
        """处理一条推送。对局结算了返回 one_match 的结果，否则 None。"""
        if route == MATCH_RESULT and state.num(b.get("code")) not in (None, 200):
            if not self.matched and "匹配超时" in str(b.get("error", "")):
                raise MatchTimeout(f"匹配失败：{b['error']}", server_timeout=True)
            raise dungeon.Stop(f"匹配失败：{b.get('error', '服务器拒绝')}")
        if route == JOIN and not self.matched:  # 和匹配结果同时到，带双方全部出战宠物；还没进房
            room = b.get("room") if isinstance(b.get("room"), dict) else {}
            players = room.get("players") if isinstance(room.get("players"), list) else []
            why = gifter(players, self.uid)
            other = next((pl for pl in players if isinstance(pl, dict) and not _is_me(pl, self.uid)), None)
            if why and other is not None:
                uid = str(other.get("uid") or other.get("playerId") or "")
                raise Escape(f"匹配到 {other.get('name') or ''}（UID {uid}）：{why}，开局前离开", uid)
            return None
        if route == ROBOT and not self.matched:
            self.matched = True  # 已经配上了：停下时不再发取消匹配
            return robot_match(self.ctx, b)
        if route == MATCH_RESULT:  # 匹配成功（对手 UID 在 targetUid；整队在同时到的 JOIN 推送里，上面已经看过）
            return None
        if route == PREPARE:
            dungeon_id = state.num(state.find(b, "dungeonId", depth=3))
            if dungeon_id not in PET_BRAWL_DUNGEONS:
                self.ctx.log(f"灵宠乱斗：忽略非灵宠乱斗的进房推送（dungeonId={dungeon_id}）")
                return None
            self.room = str(state.find(b, "roomId", depth=3) or self.room)
            if not self.room:
                raise dungeon.Stop("onPrepareCreateOnlineCopy 没有 roomId，无法继续")
            self.matched, self.ready_at = True, now + LOAD_DELAY
        elif route == STAGE:
            if not self.matched or not self.room:
                self.ctx.log("灵宠乱斗：忽略未对应到本场房间的阶段推送")
                return None
            self._on_stage(b, now)
        elif route in (ABNORMAL, EXIT):
            raise dungeon.Stop(f"对局中止（{route}：{b.get('error', '')}）")
        elif route == FINISH:
            return self._on_finish(b)
        return None

    def _on_finish(self, b: dict) -> tuple[str, int | None]:
        if not self.matched or not self.room:
            raise dungeon.Stop("尚未进入本场房间就收到结算，可能是上一场延迟推送；未计为本场完成，不自动重试")
        if state.num(b.get("code")) not in (None, 200):
            raise dungeon.Stop(f"结算带错误：{b.get('error', '')}")
        add = state.num(b.get("addPetBtlM"))
        notice = b.get("error")
        if (state.num(b.get("winType")) == 2 and notice in (None, "", "对方已逃跑")
                and isinstance(b.get("reportId"), str) and b["reportId"].strip()):
            # winType 2 = 战斗异常（游戏里显示“战斗异常”，斗神大会的 onPVPFinish 也是）；真机 11-17 乱斗币+0。交给调用方重读、没涨就重开
            why = f"战斗异常（{notice}）" if notice else "战斗异常"
            self.ctx.log(f"灵宠乱斗：结算为{why}，回执乱斗币+{add if add is not None else '?'}；重读今日币数")
            raise Fled(self.rounds, f"打了 {self.rounds} 回合，结算为{why}")
        if notice:
            # 客户端先结算/更新次数，再显示 error 提示；实测对方逃跑也可奖励10币。
            # 仅接受这一已知提示且有完整胜场回执；其他异常仍停止。
            if (notice != "对方已逃跑" or state.num(b.get("winType")) != 1
                    or not isinstance(b.get("reportId"), str) or not b["reportId"].strip()
                    or add is None or add < 0):
                raise dungeon.Stop(f"结算带错误：{notice}")
            self.ctx.log(f"灵宠乱斗：结算提示“{notice}”，回执乱斗币+{add}；将刷新今日币数核验")
            # 不用 got+add 推算，也不把带提示的旧计数当成刷新结果。
            # 返回 None 让调用方重新进角，只有确认增长后才开始下一场。
            return f"打了 {self.rounds} 回合，对方已逃跑，回执乱斗币+{add}", None
        total = state.used(b, KEY)
        return f"打了 {self.rounds} 回合，乱斗币+{add if add is not None else '?'}", total

    def _on_stage(self, b: dict, now: float) -> None:
        """阶段推送：0 摆阵（选战力最低的宠物）/ 1 加载（开始定时报加载完成）/ 2 进入战斗（定时上报本局结果）。"""
        ctx = self.ctx
        self.matched = True
        stage = state.num(b.get("btlStage"))
        self.stage = stage
        self.players = b.get("players") or self.players
        self.session = state.num(b.get("session")) or self.session
        self.ack_at = now + LOAD_DELAY if stage == 1 else None
        ctx.log(f"灵宠乱斗：阶段 {stage}，第 {self.session} 局，{seats(self.players, self.uid)}，倒计时 {b.get('time')}，已赢 {b.get('btlWin')}")
        ctx.log(f"灵宠乱斗：阶段推送其他字段 {({k: v for k, v in b.items() if k != 'players'})}；座位字段 {player_flags(self.players, self.uid)}")
        if stage == 0 and not self.idle:  # 送分玩法：每局摆阵都选战力最低的宠物
            pick, why_pick = choose_pet(self.players, self.uid)
            ctx.log(f"灵宠乱斗：第 {self.session or self.rounds + 1} 局摆阵：{why_pick}")
            if pick is not None:
                try:
                    self.last_step = f"第{self.session or self.rounds + 1}局换宠请求待响应（index={pick}）"
                    reply = ctx.request(R_SET_PET, {"roomId": self.room, "index": pick})
                    self.last_step = f"第{self.session or self.rounds + 1}局换宠已响应（index={pick}，code={reply.get('code')}），等待推送"
                    ctx.log(f"灵宠乱斗：{self.last_step}")
                except p.AllianceError as exc:
                    self.last_step = f"换宠被拒绝（{exc}），等待推送"
                    ctx.log(f"灵宠乱斗：换宠被拒绝（{exc}），交给系统")
        if stage == 2:
            self.rounds, self.report_at = self.rounds + 1, now + FIGHT_DELAY
            ctx.log(f"灵宠乱斗：进入第 {self.session or self.rounds} 局战斗")

    def wait(self, beat: list[float]) -> tuple[str, int | None]:
        """定时上报、处理推送，直到这一场结算。"""
        ctx, start = self.ctx, self.start
        while True:
            if ctx.stopped:
                raise dungeon.Stop("已被用户停止")
            ctx.engage(self.matched)  # 匹配到了才算正打着：还在匹配时点“停止”直接停
            now = beat[0] = time.monotonic()
            if not self.matched and now - start > MATCH_WAIT:
                raise MatchTimeout(f"匹配 {MATCH_WAIT:.0f} 秒没有结果")
            if now - start > MATCH_TOTAL:
                raise dungeon.Stop(f"一场超过 {MATCH_TOTAL / 60:.0f} 分钟还没结算，停止")
            try:
                self.report(now)
            except p.AllianceError as exc:
                self.ready_at = self.ack_at = self.report_at = None  # 服务器不再需要（客户端也是收到 500 就停）
                ctx.log(f"灵宠乱斗：上报被拒绝（{exc}）")
                if "已完成" in str(exc):  # 这场已经结束：不用再等结算推送，调用方重读今日乱斗币
                    raise Fled(self.rounds, f"对手中途退出（{self.rounds} 回合）") from exc
            try:
                got = ctx.poll_push(ROUTES + WATCH, 1.0)
            except p.AllianceError as exc:
                self.connection_lost = True
                phase = "对局中断" if self.matched else "匹配中断"
                raise dungeon.Stop(f"{phase}：{exc}；等待推送，房间{self.room or '未进房'}，第{self.session or 0}局，阶段{self.stage}；最后步骤：{self.last_step}") from exc
            if got is None:
                if now - self.last_push >= 30:
                    self.last_push = now
                    ctx.log(f"灵宠乱斗：{'对局中' if self.matched else '匹配中'}，等待服务器推送（开始后 {now - start:.0f} 秒）")
                continue
            route, body = got
            b = online.inner(body)
            self.last_push = now
            if route == JOIN:  # 匹配时双方全部出战宠物：看对手是不是送分的（on_push）；整条太长，只记各自战力
                rows = (b.get("room") or {}).get("players") if isinstance(b.get("room"), dict) else None
                ctx.log(f"灵宠乱斗：收到 {route}（开始后 {now - start:.0f} 秒）出战宠物战力 " + "；".join(
                    f"{'我' if _is_me(pl, self.uid) else pl.get('uid')} {[x.get('fightPower') for x in pl.get('btlPets') or [] if isinstance(x, dict)]}"
                    for pl in rows or [] if isinstance(pl, dict)))
                self.on_push(route, b, now)
                continue
            if route in WATCH:  # 只记录
                ctx.log(f"灵宠乱斗：收到 {route}（开始后 {now - start:.0f} 秒，第 {self.session or 0} 局，阶段 {self.stage}）{b}")
                continue
            # 结算推送整条写进日志（截断后看不到 winType 之外的字段，11-17 排查战斗异常时吃过亏）
            ctx.log(f"灵宠乱斗：收到 {route}（开始后 {now - start:.0f} 秒）{str(b) if route == FINISH else str(b)[:160]}")
            result = self.on_push(route, b, now)
            if result is not None:
                return result


def one_match(ctx: TaskContext, uid: str, blacklist: str = "") -> tuple[str, int | None]:
    """打一场（挂机：远强于对手报赢、否则不报等服务器判，一方输满 3 局服务器就结算）。返回（说明，今日已得乱斗币；响应里没有为 None）。"""
    body = {"blacklist": blacklist} if blacklist else {}  # 斗神客户端带上一个对手（PvpMatchProxy.blacklist）；乱斗真机 12-01 带了服务器照收、不报错，避不避开没法确认
    reply = match_start.start(ctx, R_START, body)  # 逃跑禁赛抛 Banned：交给执行器过几分钟再重跑
    ctx.log(f"灵宠乱斗：已发起匹配，响应 {str(reply)[:160]}，等待服务器推送…")
    if isinstance(reply, dict) and reply.get("pvpRobot"):  # 客户端 startMatchpBack：响应里就带人机，直接进人机局
        return robot_match(ctx, reply)
    start = time.monotonic()
    beat, done = [start], threading.Event()
    threading.Thread(target=watchdog, args=(ctx, threading.get_ident(), beat, done), daemon=True).start()
    m = _Match(ctx, uid, start)
    try:
        return m.wait(beat)
    except MatchTimeout as exc:
        if not exc.server_timeout:  # 服务器明确超时已结束排队；本地超时要先确认取消，避免重复排队
            try:
                ctx.request(R_CANCEL, {})
            except p.AllianceError as cancel_error:
                raise dungeon.Stop(f"{exc}；取消匹配失败：{cancel_error}，不再重试") from cancel_error
        raise
    except dungeon.Stop:
        if not m.matched and not m.connection_lost:
            cancel(ctx)
        raise
    except p.AllianceError as exc:
        raise dungeon.Stop(f"对局中断：{exc}") from exc
    except UncertainOutcome as exc:
        if is_kicked(exc):  # 踢出包和请求撞在一起：这一场反正作废，按被踢处理（可以重新登录接着打）
            raise dungeon.Stop(f"对局中断：{exc}") from exc
        raise
    except (OSError, ValueError, KeyError, TypeError) as exc:  # 非协议类错误也写进日志，别悄悄死掉
        ctx.log(f"灵宠乱斗：意外错误 {type(exc).__name__}: {exc} @ {traceback.extract_tb(exc.__traceback__)[-1].lineno}")
        raise dungeon.Stop(f"意外错误：{exc}") from exc
    finally:
        ctx.engage(False)
        done.set()


class _Day:
    """今天这轮乱斗：一场一场打到币数拿满，攒着每场说明和停止原因。"""

    def __init__(self, ctx: TaskContext, uid: str, got: int, cap: int, coins: list) -> None:
        self.ctx, self.uid, self.got, self.cap, self.coins = ctx, uid, got, cap, coins
        self.notes: list[str] = []
        self.why, self.incomplete = None, False
        self.replays = 0  # 对手中途退出、没给币而重开的局数
        self.match_retries = 0  # 当前这一场的匹配超时重试次数，匹配成功后重置
        self.kicks = 0  # 被服务器踢下线后重新登录的次数
        self.escapes = 0  # 主动逃跑的场数
        self.fled_uid = ""  # 上一个开局前离开的送分号：发起匹配带上它（blacklist），免得马上又配到

    def rejoin(self, why: str) -> bool:
        """对局中被踢下线（真机 10-30、11-08 都在后面一场第 2 局摆阵后，原因见 `git show e29b500:docs/LESSONS.md`）：这一场作废，
        等 KICK_WAIT 秒重新登录，按新的进角信息重读乱斗币，接着匹配。服务器多半记一次逃跑，攒到 3 次的禁赛由 match_start 处理。"""
        self.kicks += 1
        self.ctx.log(f"灵宠乱斗：{why}；这一场作废，{KICK_WAIT:.0f} 秒后重新登录接着打（第 {self.kicks}/{KICK_RETRY_MAX} 次）")
        return self._back(why)

    def escape(self, why: str) -> bool:
        """开局前（报准备好之前）离开：断开连接，等 LEAVE_WAIT 秒重新登录，接着匹配。真机 12-01：不禁赛、不记逃跑、对战记录里没有。
        万一被禁赛，match_start 抛 Banned，执行器过会儿再跑。"""
        if self.escapes >= ESCAPE_MAX:
            return self.stop(f"{why}；这次已经离开 {self.escapes} 次，不再离开，停下")
        self.escapes += 1
        self.ctx.session.drop()
        self.ctx.log(f"灵宠乱斗：{why}；已断线，{LEAVE_WAIT:.0f} 秒后重新登录接着匹配（这次第 {self.escapes}/{ESCAPE_MAX} 次离开）")
        return self._back(why, LEAVE_WAIT)

    def _back(self, why: str, wait: float | None = None) -> bool:
        """连接已断：等 KICK_WAIT 秒重新登录，按新的进角信息重读乱斗币。"""
        ctx = self.ctx
        if not ctx._rest(KICK_WAIT if wait is None else wait) or ctx.stopped:  # 连接已断，不能用 ctx.sleep（它看到断线就立刻返回）：干等
            return self.stop("已被用户停止", incomplete=False)
        if ctx.stopped:
            return self.stop("已被用户停止", incomplete=False)
        try:
            info = ctx.session.relogin()
        except Exception as exc:  # 登录失败：停下，不再试
            return self.stop(f"{why}；重新登录失败：{exc}")
        total = state.used(info, KEY)
        if total is None:
            return self.stop(f"{why}；重新登录后读不到今日乱斗币，不再继续")
        self.got = total
        self.coins[0] = total
        ctx.log(f"灵宠乱斗：已重新登录，今日乱斗币 {total}/{self.cap}")
        try:  # 重新点开灵宠乱斗再匹配（逃跑冷却可能要点开才开始算）
            open_panel(ctx)
        except p.AllianceError as exc:
            ctx.log(f"灵宠乱斗：重新登录后打开灵宠乱斗失败（{exc}），照样去匹配")
        return True

    def stop(self, why: str, incomplete: bool = True) -> bool:
        self.why, self.incomplete = why, incomplete
        return False

    def play(self) -> bool:
        """打一场，返回要不要接着打。"""
        ctx = self.ctx
        if ctx.stopped or ctx.winding:
            return self.stop("已被用户停止" if ctx.stopped else "已按要求打完这一场后停止", incomplete=False)
        fled = None
        try:
            note, total = one_match(ctx, self.uid, self.fled_uid)
        except MatchTimeout as exc:
            if ctx.stopped or ctx.winding:
                return True  # 回到开头处理停止，不再发起匹配
            if self.match_retries >= MATCH_RETRY_MAX:
                return self.stop(f"{exc}；已重试匹配 {self.match_retries} 次，不再重试")
            self.match_retries += 1
            ctx.log(f"灵宠乱斗：{exc}，重新匹配（第 {self.match_retries}/{MATCH_RETRY_MAX} 次重试）")
            return True
        except Fled as exc:
            fled, note, total = exc, exc.args[1], None
        except Escape as exc:
            if ctx.stopped or ctx.winding:  # 要停了：不再登录回来，任务结束时连接自然断开（同样算逃跑）
                return self.stop(f"{exc}；" + ("已被用户停止" if ctx.stopped else "已按要求停止"), incomplete=False)
            self.fled_uid = exc.uid or self.fled_uid
            return self.escape(str(exc))
        except dungeon.Stop as stop:
            if is_kicked(str(stop)) and self.kicks < KICK_RETRY_MAX and not (ctx.stopped or ctx.winding):
                return self.rejoin(str(stop))
            return self.stop(str(stop), incomplete=str(stop) != "已被用户停止")
        self.match_retries = 0
        if total is None:  # 结算里没带刷新后的次数：重读角色信息
            try:
                total = state.used(ctx.refresh(), KEY)
            except p.AllianceError:
                total = None
        if fled and total is not None and total <= self.got:  # 对手跑了、这一场没给币：不算次数，重新开一局
            if self.replays >= REPLAY_MAX:
                return self.stop(f"对手中途退出或战斗异常、没给币的已经重开 {self.replays} 局，不再重开")
            self.replays += 1
            ctx.log(f"灵宠乱斗：{note}，这一场没给乱斗币，不算次数，重新开一局（第 {self.replays} 次重开）")
            return True
        self.notes.append(note)
        self.coins[0] = total if total is not None else "?"
        ctx.log(f"灵宠乱斗第 {len(self.notes)} 场：{note}")
        if total is None:
            return self.stop("读不到刷新后的今日乱斗币，不再继续")
        gained, self.got = total > self.got, total
        if self.got >= self.cap:
            return False
        if not gained:
            return self.stop("这一场没有增加乱斗币（可能被判弃权），不再继续；请对照游戏里的结算")
        return True


def _gate(ctx: TaskContext) -> tuple[int, int, int] | TaskResult:
    """开打前必须读准的状态：(上限, 今日已得, uid)；读不到或不用打返回 TaskResult。"""
    cap = cap_of()
    try:  # 同一次登录前面的任务（如斗神大会）可能已把乱斗币拿满：开打前重读最新数据，不用登录快照
        info = ctx.refresh() if ctx.session.live else ctx.info
    except p.AllianceError as exc:
        return TaskResult(ID, BLOCKED, f"读取最新乱斗币失败：{exc}，未匹配")
    got = state.used(info, KEY)
    uid = state.num(info.get("uid"))
    if uid is None or uid <= 0:
        return TaskResult(ID, BLOCKED, "进角响应缺少角色 uid，未匹配")
    if cap is None:
        return TaskResult(ID, BLOCKED, "读不到每日乱斗币上限（PetBattleHelper.petBattleMoneyDayNum），未匹配")
    if got is None:
        return TaskResult(ID, BLOCKED, f"读不到今日已得乱斗币（everyDaySetting.{KEY}），未匹配")
    if got >= cap:
        return TaskResult(ID, SKIPPED, f"今日乱斗币已达上限 {got}/{cap}", day_done=True)
    opened = open_now(ctx.now)
    if opened is None:
        return TaskResult(ID, BLOCKED, "读不到服务器时间或开放时间表，未匹配")
    if not opened:
        return TaskResult(ID, SKIPPED, "不在灵宠乱斗开放时间（12:00-14:00、20:00-22:00）")
    return cap, got, uid


@task(ID, "灵宠乱斗", keys={"idle"}, reads={R_INFO}, writes={R_START, R_CANCEL, R_READY, R_LOADED, R_RESULT, R_SET_PET, R_PVE_ENTER, R_PVE_START, R_PVE_END}, group="周常", long_running=True, recheck=True,
      force_warning="正在进行的这一场不会结算，服务器可能把它当成中途退出。")
def run(ctx: TaskContext) -> TaskResult:
    gate = _gate(ctx)
    if isinstance(gate, TaskResult):
        return gate
    cap, got, uid = gate
    coins = [got]  # 每条日志前面都带上今日乱斗币，打完一场就更新
    ctx = replace(ctx, log=lambda message, log=ctx.log: log(f"乱斗币 {coins[0]}/{cap}｜{message}"))
    try:  # 先像客户端打开界面那样取一次信息（上阵宠物没选时服务器随机，不拦）
        pet = open_panel(ctx)
    except p.AllianceError as exc:
        return TaskResult(ID, BLOCKED, f"读取灵宠乱斗信息失败：{exc}，未匹配")
    team = pet.get("btlPet") if isinstance(pet, dict) else None
    ctx.log(f"灵宠乱斗：上阵宠物 {len(team) if isinstance(team, list) else '?'} 只")
    day = _Day(ctx, str(uid), got, cap, coins)
    try:
        while day.got < cap and day.play():
            pass
    except UncertainOutcome as exc:
        raise UncertainOutcome(f"已打 {len(day.notes)} 场；{exc}") from exc
    except match_start.Banned as ban:  # 逃跑禁赛：先做后面的任务，过几分钟再来（重跑时重读乱斗币）
        return ban.result(ID, f"已打 {len(day.notes)} 场，今日乱斗币 {day.got}/{cap}" if day.notes else "")
    notes, why = day.notes, day.why
    note = f"打了 {len(notes)} 场，今日乱斗币 {day.got}/{cap}" + (f"（另有 {day.replays} 场对手中途退出或战斗异常没给币，已重开）" if day.replays else "")
    full = day.got >= cap
    if why:
        return TaskResult(ID, SUBMITTED if notes and not day.incomplete else BLOCKED, f"{note}；{why}" if notes else why, day_done=full)
    return TaskResult(ID, SUBMITTED, note, day_done=full)
