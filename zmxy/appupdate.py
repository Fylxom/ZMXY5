"""程序自动更新：从 GitHub 公开发布仓库的 Releases 检查、下载新版 ZMXY5.exe，替换后重启。

发布仓库的 Releases 放打包好的程序；仓库里另有部分源码（不含登录、通讯、激活，不能单独运行）。每次发布一个 Release：
* tag = 程序版本（和打包时填的一样，如 ``V1.4``）；正文 = 更新说明（检测到新版时显示给用户）；
* 附件 ``ZMXY5.exe``、``ZMXY5.exe.sha256`` 和 ``ZMXY5.exe.sig``（打包时 tools/build.py 生成，下载后核对，对不上不替换）。
见 tools/publish.py。

只在打包后的程序里工作（源码运行没有程序版本）。替换的做法：Windows 不能覆盖正在运行的 exe，但能改名：
正在运行的 ``ZMXY5.exe`` 改名成 ``ZMXY5.exe.old``，新的改名成 ``ZMXY5.exe``；程序退出后再启动新的（``restart_after_exit``），
下次启动时删掉 ``.old``（``cleanup``）。下载到一半的是 ``.download``，不会被当成程序。

国内直连 GitHub 下载常常很慢或连不上：设置里可以选镜像（MIRRORS，在 GitHub 地址前面加镜像前缀）。
选了镜像时，查版本先直连 GitHub 接口（国内一般能连上），几秒没答或连不上就所有镜像一起问、谁先答用谁（不是每个镜像都转发接口，
2026-12 实测 ghfast.top 不转发、gh-proxy.com 转发）；下载程序走选中的镜像。

镜像是别人的服务器，它给的东西都可能是假的，所以（2026-12-23 起）：
* 直连接口拿到的附件校验值（digest）镜像改不了，下载的文件和它对得上就行；
* 没有这个值又走镜像下载的（接口也是镜像答的、或只读到了网页跳转），.sha256 也来自镜像，还要核对 ``.sig``：
  用只有开发机上有的私钥对“版本号 + 校验值”签的名（``signed``），镜像造不出来，也不能拿旧版本冒充新版本。没有或对不上就不更新，请用户换直连；
* 文件地址自己按版本号拼，不用镜像答复里的地址；版本号只认数字开头、没有斜杠之类的（``newer``）。
"""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

REPO = "Fylxom/ZMXY5"  # 发布仓库 "用户名/仓库名"（公开）；空 = 不检查更新。发出去以后别改名
EXE = "ZMXY5.exe"
API = "https://api.github.com/repos/{repo}/releases/latest"  # 最新正式版（跳过预览版和草稿）
RELEASES = "https://api.github.com/repos/{repo}/releases?per_page=20"  # 最近的发布（含预览版）
PAGE = "https://github.com/{repo}"
TIMEOUT = 20
CHECK_TIMEOUT = 8  # 选了镜像时查版本：每条线路最多等几秒
HEAD_START = 3  # 先只问直连，这么多秒没答就把镜像也问上
DIRECT_GRACE = 3  # 镜像说有新版、直连还没答：再等直连几秒（要它的校验值）
PROBE_TIMEOUT = 10  # 设置里“测试线路”每条线路等回应最多几秒
PROBE_BYTES = 1024 * 1024  # 测速下载程序文件的开头这么多
PROBE_READ = 5  # 测速最多下几秒
SLOW = 100 * 1024  # 下载速度低于这个（字节/秒）算慢：提示可以取消后换线路
DIRECT = "direct"
MAX_ANSWER = 8 << 20  # 接口的回答最多读这么多
MAX_EXE = 1 << 30  # 程序文件最多这么大（现在几十 MB）：镜像一直发个不停也不会把硬盘写满
MIRRORS = {  # 下载线路：值 → (显示文字, 加在 GitHub 地址前面的前缀)；镜像失效了就在这里换
    DIRECT: ("直连", ""),
    "ghfast": ("镜像 1", "https://ghfast.top/"),
    "ghproxy": ("镜像 2", "https://gh-proxy.com/"),
}


UPDATE_KEY = int(  # 更新签名的公钥（RSA-3072，指数 65537）；私钥只在开发机上，见 tools/devkeys.py。换了它，已经发出去的程序就不认新签名
    "a917fa1abbb7ce480b670e91760135698ec65b8492e89e016502d2782b3bf7698d729b8723c39fa16acaaf809e798b758116c8567895547fbe7f3c8f28518b97"
    "1a73ba4a0b5851044bf6933426274213ec4f031f11ef1e4a3e517f6466f7208574c37ec2018c33bf2870a7b7204a004a07218b6a380f046ab61f35845e885c52"
    "2e5130036b9471f4dcf112de0d1ae52ce8732d2ee3e9bbddb199aa29d5a7c94683489846a0bb2b2119d3261fc07b37f680e91f326decc486f94f99117c6454fa"
    "286eff1833dd2888fe5afe70938fde6ee1dd042e4566c13315bc0dab8f544078070fd5b7e102dd5d65cd995a2929eaaabbe55b440674de612dc4bc72a9f05a53"
    "204d0366a53941d2918ca27af50b252e61bdba34b5253d80b6b8061058d563107820f4b6c6ce11ae6915c2abc405edfdddbf347f275ef459e0f6772d39e35cf9"
    "0fdea2f06e167984401d183f0d3462cf4afa3992035a17d8bd02eb8e0fcc3ecd222a3bbba2f3d48753fddbcc6961449eb17da0ddc8764c988ef96ddab5213847", 16)


class UpdateError(Exception):
    """检查、下载、替换失败：说明直接给用户看。"""


@dataclass(frozen=True)
class Release:
    tag: str
    notes: str
    exe_url: str
    sha_url: str
    size: int
    sha256: str = ""  # 直连 GitHub 接口拿到的附件校验值（小写十六进制）；没有、或接口是镜像答的 = 空，下载时读 .sha256 附件（走镜像还要核对签名）
    preview: bool = False  # 预览版（GitHub 上标了 prerelease）


def _digest(asset: dict) -> str:
    """附件的 "digest": "sha256:<64 位十六进制>" → 十六进制；没有或格式不对 = 空。"""
    kind, _, value = str(asset.get("digest") or "").partition(":")
    return value.lower() if kind == "sha256" and re.fullmatch(r"[0-9a-fA-F]{64}", value) else ""


def signed(tag: str, sha256: str, signature: str, key: int | None = None) -> bool:
    """signature（十六进制）是不是用更新私钥对“这个版本的程序文件校验值是 sha256”签的（RSA PKCS#1 v1.5 + SHA-256）。
    整段填充逐字节比，不去解析它：解析写松了就能伪造。"""
    key = key or UPDATE_KEY
    size = (key.bit_length() + 7) // 8
    if not re.fullmatch(rf"[0-9a-fA-F]{{{size * 2}}}", signature) or (value := int(signature, 16)) >= key:
        return False
    return pow(value, 65537, key).to_bytes(size, "big") == signing_block(tag, sha256, size)


def signing_block(tag: str, sha256: str, size: int) -> bytes:
    """要签的那一段：填充 + 算法标记 + 摘要。签名（tools/devkeys.py）和核对用同一个。"""
    digest = hashlib.sha256(f"ZMXY5-UPDATE-1|{tag}|{sha256.lower()}".encode("utf-8")).digest()
    tail = bytes.fromhex("3031300d060960864801650304020105000420") + digest  # SHA-256 的 DigestInfo
    return b"\x00\x01" + b"\xff" * (size - len(tail) - 3) + b"\x00" + tail


def _asset_url(tag: str, name: str) -> str:
    return PAGE.format(repo=REPO) + f"/releases/download/{tag}/{name}"


def page_url() -> str:
    """发布仓库的网页（设置里“打开”）。"""
    return PAGE.format(repo=REPO)


@dataclass(frozen=True)
class Probe:
    ok: bool               # 通不通
    seconds: float         # 收到回应用了几秒
    speed: float | None    # 下载速度（字节/秒）；没测到（还没有发布、不通）= None
    note: str = ""         # 还没有发布 / HTTP 403 / 超时……


def probe(mirror: str) -> Probe:
    """测一条线路：经这条线路下载最新发布的程序文件开头一段（PROBE_BYTES，最多 PROBE_READ 秒），和真正更新走同一条下载路。
    GitHub 回 404（还没有发布）也算通：请求已经到了 GitHub，只是没有文件可测速度。"""
    url = _prefix(mirror) + PAGE.format(repo=REPO) + f"/releases/latest/download/{EXE}"
    request = urllib.request.Request(url, headers={"User-Agent": "ZMXY5-updater", "Range": f"bytes=0-{PROBE_BYTES - 1}"})
    start = time.monotonic()
    try:
        with _opener()(request, timeout=PROBE_TIMEOUT) as response:
            first = time.monotonic()
            got, stop = 0, first + PROBE_READ
            while got < PROBE_BYTES and time.monotonic() < stop and (chunk := _read(response, 64 * 1024)):
                got += len(chunk)
            spent = time.monotonic() - first
        return Probe(True, first - start, got / spent if got and spent > 0 else None)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return Probe(True, time.monotonic() - start, None, "还没有发布")
        return Probe(False, time.monotonic() - start, None, f"HTTP {exc.code}")
    except Exception as exc:
        timeout = isinstance(exc, TimeoutError) or "timed out" in str(exc)
        return Probe(False, time.monotonic() - start, None, "超时" if timeout else type(exc).__name__)


def _read(response, size: int) -> bytes:
    """有多少先拿多少（read1），慢的时候也能及时报进度、及时响应取消；没有 read1 的退回 read。"""
    return response.read1(size) if hasattr(response, "read1") else response.read(size)


def speed_text(bps: float) -> str:
    return f"{bps / 1048576:.1f} MB/秒" if bps >= 1048576 else f"{bps / 1024:.0f} KB/秒"


def _prefix(mirror: str) -> str:
    return MIRRORS.get(mirror, MIRRORS[DIRECT])[1]


def current_version() -> str | None:
    """打包时写进去的程序版本（如 V1.3）；源码运行 = None。"""
    try:
        from . import _build_info
    except ImportError:
        return None
    return getattr(_build_info, "APP_VERSION", None) or None


def enabled() -> bool:
    return bool(REPO) and current_version() is not None


def exe_path() -> Path:
    """正在运行的程序文件（Nuitka 单文件版的 argv[0] 是用户双击的那个 exe）。"""
    return Path(sys.argv[0]).resolve()


TAG = re.compile(r"[vV]?([0-9]+(?:\.[0-9]+)*)(-beta([0-9]*))?", re.IGNORECASE)  # 能发布的版本号：V1.5、V1.5.1、V1.5-beta、V1.5-beta2


def is_beta(tag: str) -> bool:
    m = TAG.fullmatch(tag)
    return m is not None and m.group(2) is not None


def version_key(tag: str) -> tuple:
    """比新旧用：V1.4 < V1.5-beta（= beta1）< V1.5-beta2 < V1.5-beta10 < V1.5 < V1.5.1；不是这种写法 = ()。
    V1.4 和更早的程序不看 beta（V1.5-beta2 当成 V1.5），从它们更新上来没问题；装上带这段的版本以后才分得出 beta1、beta2 和正式版。"""
    m = TAG.fullmatch(tag or "")
    if m is None:
        return ()
    return tuple(int(n) for n in m.group(1).split(".")), (1, 0) if m.group(2) is None else (0, int(m.group(3) or 1))


def newer(tag: str, current: str | None) -> bool:
    """tag 可能是镜像给的，会拼进地址和界面：只认 TAG 那样的。"""
    return bool(version_key(tag)) and current is not None and version_key(tag) > version_key(current)


def _opener(*extra: Any) -> Callable:
    """走系统代理、用 Windows 证书库（和登录 4399 一样），国内有代理时也能连 GitHub。extra：再加的处理器（如不跟跳转）。"""
    handlers: list = [urllib.request.ProxyHandler(urllib.request.getproxies()), *extra]
    if os.name == "nt":
        from .auth4399 import platform_ssl_context
        handlers.append(urllib.request.HTTPSHandler(context=platform_ssl_context()))
    return urllib.request.build_opener(*handlers).open


def _get(url: str, accept: str = "application/octet-stream", mirror: str = DIRECT, timeout: float = TIMEOUT):
    """mirror：走哪条线路（MIRRORS 的键）。"""
    request = urllib.request.Request(_prefix(mirror) + url, headers={"User-Agent": "ZMXY5-updater", "Accept": accept})
    try:
        return _opener()(request, timeout=timeout)
    except Exception as exc:
        if mirror not in MIRRORS or mirror == DIRECT:
            raise UpdateError(f"连不上 GitHub（{type(exc).__name__}）；在国内可以在设置里把下载线路换成镜像再试") from exc
        raise UpdateError(f"连不上{MIRRORS[mirror][0]}（{type(exc).__name__}），可以换一条线路再试") from exc


def check(mirror: str = DIRECT, preview: bool = False) -> Release | None:
    """读发布仓库的最新 Release：比现在的新 → Release，不新 → None。选了镜像时几条线路一起问（见 _race）。
    preview：也看预览版（GitHub 上标了 prerelease 的发布）——读最近的发布列表，取版本号最大的（不看草稿）；
    不开只看正式版（latest 接口本来就跳过预览版）。"""
    if not REPO:
        raise UpdateError("还没有设置更新地址")
    if mirror not in MIRRORS or mirror == DIRECT:
        line, found = DIRECT, _newest(DIRECT, preview, TIMEOUT)
    else:
        try:
            line, found = _race(preview, mirror)
        except UpdateError:
            return _latest_by_redirect(mirror)  # 接口直连、镜像都不行（镜像共用的接口额度常被用光）：退回读网页跳转，只能查正式版
    return None if found is None else _release(found, line)


def _newest(line: str, preview: bool, timeout: float) -> dict | None:
    """经一条线路读 GitHub 接口：比现在新的那次发布（接口原文）；没有更新的 = None；连不上、读不懂 = UpdateError。"""
    api = (RELEASES if preview else API).format(repo=REPO)
    with _get(api, "application/vnd.github+json", line, timeout) as response:
        try:
            info = json.loads(response.read(MAX_ANSWER).decode("utf-8"))
        except ValueError as exc:
            raise UpdateError("GitHub 返回的内容读不懂") from exc
    if preview:
        if not isinstance(info, list):
            raise UpdateError("GitHub 返回的发布列表读不懂")
        found = [r for r in info if isinstance(r, dict) and not r.get("draft") and version_key(str(r.get("tag_name") or ""))]
        if not found:
            return None
        info = max(found, key=lambda r: version_key(str(r.get("tag_name"))))
    elif not isinstance(info, dict):
        raise UpdateError("GitHub 返回的内容读不懂")
    return info if newer(str(info.get("tag_name") or ""), current_version()) else None


def _release(info: dict, line: str) -> Release:
    """line：这份接口原文是哪条线路答的。镜像答的，里面的校验值和地址都不能信。"""
    tag = str(info.get("tag_name") or "")
    assets = {a.get("name"): a for a in info.get("assets") or [] if isinstance(a, dict)}
    exe, sha = assets.get(EXE), assets.get(EXE + ".sha256")
    if not exe or not sha:
        raise UpdateError(f"新版本 {tag} 的发布里缺少 {EXE} 或 {EXE}.sha256，暂时不能自动更新")
    size = exe.get("size")
    return Release(tag, str(info.get("body") or "").strip(), _asset_url(tag, EXE), _asset_url(tag, EXE + ".sha256"),
                   size if isinstance(size, int) else 0, _digest(exe) if line == DIRECT else "", bool(info.get("prerelease")))


Answers = queue.SimpleQueue  # 里面是 (线路, 答案或异常)，谁先答谁在前


def _ask(lines: list[str], ask: Callable[[str], Any], answers: Answers) -> None:
    """每条线路开一个后台线程去问。用不上的那几条不用管：有超时，问完自己结束。"""
    def work(line: str) -> None:
        try:
            got = ask(line)
        except Exception as exc:
            got = exc
        answers.put((line, got))
    for line in lines:
        threading.Thread(target=work, args=(line,), name="update-ask", daemon=True).start()


def _next(answers: Answers, until: float) -> tuple[str, Any] | None:
    """下一条回答；等到 until（time.monotonic）还没有 = None。"""
    try:
        return answers.get(timeout=max(0.0, until - time.monotonic()))
    except queue.Empty:
        return None


def _settle(answers: Answers, lines: Iterable[str], until: float, mirror: str) -> tuple[str, Any] | None:
    """等 lines 的回答，挑一个：(线路, 答案)，答案 None = 没有新版；谁都没答 = None。
    直连答了就用它的。镜像的回答可能是旧缓存、也可能是瞎编的（谎报没有新版，或报一个不存在的高版本）：先收着，
    等直连和用户选的那个镜像（mirror），最多再等 DIRECT_GRACE 秒。说有新版的比说没有的优先；都说有，用户选的那个优先——
    别的镜像搅不了局，选的那个乱报，用户换一个镜像就好。"""
    waiting, best = set(lines), None
    while waiting and not (best and best[1] is not None and not waiting & {DIRECT, mirror}) and (hit := _next(answers, until)):
        waiting.discard(hit[0])
        if isinstance(hit[1], Exception):
            continue
        if hit[0] == DIRECT:
            return hit
        until = min(until, time.monotonic() + DIRECT_GRACE)
        if best is None or (hit[1] is not None, hit[0] == mirror) > (best[1] is not None, best[0] == mirror):
            best = hit
    return best


def _race(preview: bool, mirror: str) -> tuple[str, dict | None]:
    """选了镜像时查版本，返回（谁答的, 接口原文）：先只问直连，HEAD_START 秒没答（或连不上）就所有镜像一起问，直连接着等，用谁的见 _settle。
    以前是一条等到超时再问下一条，网络差时要等一分多钟。"""
    def ask(line: str) -> dict | None:
        found = _newest(line, preview, CHECK_TIMEOUT)
        if found is not None and line != DIRECT:
            _release(found, line)  # 镜像说有新版、却缺文件：当它没答，用别的线路的（直连说缺就是真缺，check 里照实报）
        return found
    answers, mirrors = Answers(), [k for k in MIRRORS if k != DIRECT]
    _ask([DIRECT], ask, answers)
    first = _next(answers, time.monotonic() + HEAD_START)
    if first is not None and not isinstance(first[1], Exception):
        return first
    _ask(mirrors, ask, answers)
    waiting = {*mirrors, *(() if first else (DIRECT,))}
    best = _settle(answers, waiting, time.monotonic() + CHECK_TIMEOUT, mirror)
    if best is None:
        raise UpdateError("直连 GitHub 和所有镜像都读不到接口")
    return best


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟着跳转：跳转本身就是要的答案（Location 里有版本号）。"""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _redirect_tag(mirror: str) -> str:
    """经一条线路打开 github.com/<仓库>/releases/latest，它会跳到 .../releases/tag/<版本>：返回最新正式版的版本号，还没有正式版 = 空。"""
    request = urllib.request.Request(_prefix(mirror) + PAGE.format(repo=REPO) + "/releases/latest", headers={"User-Agent": "ZMXY5-updater"})
    try:
        with _opener(_NoRedirect())(request, timeout=CHECK_TIMEOUT):
            raise UpdateError("没有跳转")  # 镜像没把跳转原样转过来
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return ""  # 还没有发布
        where = (exc.headers.get("Location") or "") if 300 <= exc.code < 400 else ""
        if "#" in where:  # 2026-12-23 实测 gh-proxy.com 跳到它自己的首页（/#https://github.com/...）：不是答案
            raise
        if where.rstrip("/").endswith("/releases"):
            return ""  # 还没有正式版：GitHub 跳到发布列表页
        found = re.search(r"/releases/tag/([^/?]+)$", where)
        if not found:
            raise
        return urllib.parse.unquote(found.group(1))


def _latest_by_redirect(mirror: str) -> Release | None:
    """备用查法：直连和所有镜像一起读网页跳转，用谁的见 _settle（网页不占接口的次数额度，接口用不了时直连网页也可能是通的）。
    读不到更新说明和 GitHub 的校验值：下载后用 .sha256 附件核对，走镜像的还要核对签名。"""
    empty: list[str] = []

    def ask(line: str) -> str | None:
        tag = _redirect_tag(line)
        if not tag:  # 也可能只是这条线路打不开这一页：当它没答，别的线路读到了版本号就用别的
            empty.append(line)
            raise UpdateError("没有读到版本号")
        return tag if newer(tag, current_version()) else None
    answers = Answers()
    _ask(list(MIRRORS), ask, answers)
    best = _settle(answers, MIRRORS, time.monotonic() + CHECK_TIMEOUT, mirror)
    if best is None and not empty:
        raise UpdateError("直连 GitHub 和所有镜像都查不到新版本，请稍后再试")
    if best is None or best[1] is None:
        return None
    return Release(best[1], "（这次是用备用方式查到的，读不到更新说明，可以在设置里点“GitHub 发布仓库”查看）",
                   _asset_url(best[1], EXE), _asset_url(best[1], EXE + ".sha256"), 0)


def download(release: Release, progress: Callable[[int, int], None] | None = None, mirror: str = DIRECT,
             cancel: threading.Event | None = None) -> Path:
    """下载新版到程序旁边的 ``ZMXY5.exe.new``，核对 SHA-256（没有直连给的校验值又走镜像的，先核对签名）。mirror：走哪条线路；cancel 设上 = 用户取消。返回下载好的文件。"""
    mirror = mirror if mirror in MIRRORS else DIRECT
    target = exe_path()
    part, new = target.with_name(EXE + ".download"), target.with_name(EXE + ".new")
    want = [release.sha256] if release.sha256 else None  # 有 GitHub 接口给的校验值就用它，镜像改不了
    if want is None:
        with _get(release.sha_url, mirror=mirror) as response:
            want = response.read(4096).decode("utf-8", "replace").split()
    if not want or not re.fullmatch(r"[0-9a-fA-F]{64}", want[0]):
        raise UpdateError("校验文件格式不对，没有更新")
    if not release.sha256 and mirror != DIRECT:
        with _get(release.exe_url + ".sig", mirror=mirror) as response:
            signature = response.read(4096).decode("ascii", "replace").strip()
        if not signed(release.tag, want[0], signature):
            raise UpdateError(f"{MIRRORS[mirror][0]}给的文件没有通过签名核对，可能不是原版，没有更新；请在设置里把下载线路换成直连或别的镜像再试")
    digest = hashlib.sha256()
    done = 0
    try:
        with _get(release.exe_url, mirror=mirror) as response, open(part, "wb") as out:
            total = int(response.headers.get("Content-Length") or release.size or 0)
            while chunk := _read(response, 64 * 1024):
                if cancel is not None and cancel.is_set():
                    raise UpdateError("已取消下载")
                out.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if done > MAX_EXE:
                    raise UpdateError("下载的文件大得不正常，没有更新")
                if progress:
                    progress(done, total)
    except PermissionError as exc:
        raise UpdateError(f"程序所在的文件夹不能写入（{target.parent}），请把程序放到桌面或其他普通文件夹再更新") from exc
    except UpdateError:
        part.unlink(missing_ok=True)
        raise
    except Exception as exc:
        part.unlink(missing_ok=True)
        raise UpdateError(f"下载中断（{type(exc).__name__}），请再试一次") from exc
    if digest.hexdigest().lower() != want[0].lower():
        part.unlink(missing_ok=True)
        raise UpdateError("下载的文件和发布的校验值对不上，没有更新，请再试一次")
    new.unlink(missing_ok=True)
    part.replace(new)
    return new


def install(new: Path) -> None:
    """把下载好的换成正式程序：正在运行的改名成 .old，新的改名成 ZMXY5.exe。出错就换回去。"""
    target = exe_path()
    old = target.with_name(EXE + ".old")
    try:
        old.unlink(missing_ok=True)
    except OSError:
        pass  # 上次的旧程序还在被占用：换个名字放
    if old.exists():
        old = target.with_name(f"{EXE}.{os.getpid()}.old")
    try:
        target.replace(old)
    except OSError as exc:
        raise UpdateError(f"程序文件改不了名（{type(exc).__name__}），没有更新") from exc
    try:
        new.replace(target)
    except OSError as exc:
        old.replace(target)  # 换回去
        raise UpdateError(f"新程序放不进去（{type(exc).__name__}），已恢复原来的程序") from exc


def relaunch_command() -> tuple[list[str], str]:
    """重开本程序用的命令行和工作目录：打包版 = 那个 exe；源码运行 = 照这次的命令行（python -m zmxy.entry）。
    去掉后台参数：后台唤起、后来被用户叫出窗口的，照原样重开会因为没到点马上退出，窗口就没了。"""
    from .entry import CONTROL
    from .scheduling import FLAG
    if current_version() is not None:
        target = exe_path()
        return [str(target)], str(target.parent)
    return [sys.executable, *(a for a in sys.orig_argv[1:] if a not in (FLAG, CONTROL))], os.getcwd()


def source_state() -> dict[str, tuple[int, int]]:
    """源码运行：zmxy/ 下每个 .py 的（修改时间, 大小），用来看程序开着时代码改过没有。打包版 = 空。"""
    if current_version() is not None:
        return {}
    out, folders = {}, [(str(Path(__file__).resolve().parent), "")]  # 主线程每分钟看一次：用目录项自带的时间和大小，不逐个文件再问一遍系统
    while folders:
        folder, prefix = folders.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        folders.append((entry.path, f"{prefix}{entry.name}/"))
                    elif entry.name.endswith(".py"):
                        info = entry.stat()
                        out[prefix + entry.name] = (info.st_mtime_ns, info.st_size)
        except OSError:  # 这个目录正在被替换：下次再看
            continue
    return out


def source_loads() -> bool:
    """现在的代码能不能正常载入（另开一个进程试，不开窗口、不登录）：改到一半的代码不能拿来重启，不然程序就起不来了。"""
    try:
        return subprocess.run([sys.executable, "-B", "-c", "from zmxy import core, gui; core.load_tasks()"],
                              cwd=Path(__file__).resolve().parents[1], timeout=120, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def restart_after_exit() -> None:
    """本程序退出（释放单实例锁）以后，再启动一个。"""
    command, cwd = relaunch_command()

    def launch() -> None:
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(command, cwd=cwd, creationflags=flags, close_fds=True)
    atexit.register(launch)


def cleanup() -> None:
    """启动时删掉上次更新留下的旧程序、没下完的文件（删不掉就下次再删）。"""
    if current_version() is None:
        return
    folder = exe_path().parent
    for pattern in (EXE + ".old", EXE + ".*.old", EXE + ".download"):
        for path in folder.glob(pattern):
            try:
                path.unlink()
            except OSError:
                pass
