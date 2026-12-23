"""定时补做前看一眼网络通了没有：开机刚登录 Windows 时，Windows 唤起程序往往比网络连上更早，那时去登录必然失败。

通 = 和游戏网关直连做完一次 TLS 握手（只握手，不发数据），并且和 4399 登录服务器做完一次 HTTPS 握手（只握手，不发请求）。
游戏网关原来只建 TCP：2026-12-20 18:57 电脑醒来，TCP 和 4399 握手（可经代理）都通了就判“已连上”，
可连游戏服务器是直连 TLS，12 个账号全被 WinError 10054 断开，到 18:59 才稳。所以网关也照登录的走法做完 TLS 握手。
只看解析和 TCP 不够（2026-11-16、2026-11-20 开机两次：这台电脑开着代理软件，系统代理 127.0.0.1:7890，
开机时代理比网络先起来，解析和 TCP 都由它接住、马上成功，真登录时 HTTPS 握手被断开 SSLEOFError）。
握手走的路和登录一样：先直连，有系统代理再经代理试一次，任一条通就算通。在工作线程里调用，最多等几秒。
"""

from __future__ import annotations

import http.client
import os
import socket
import ssl
import urllib.parse
import urllib.request

from .config import DEFAULT_GATE_HOST, DEFAULT_GATE_PORT, DEFAULT_UID_URL

LOGIN_HOST = urllib.parse.urlsplit(DEFAULT_UID_URL).hostname or "cz.4399.com"


def ssl_context() -> ssl.SSLContext:
    if os.name == "nt":  # 和登录用同一套证书校验
        from .auth4399 import platform_ssl_context
        return platform_ssl_context()
    return ssl.create_default_context()


def _handshake(timeout: float) -> bool:
    """和 4399 登录服务器握手：直连，不行再经系统代理（CONNECT 隧道）。"""
    routes = [None]
    proxy = urllib.request.getproxies().get("https")
    if proxy:
        routes.append(urllib.parse.urlsplit(proxy if "://" in proxy else f"http://{proxy}"))
    for via in routes:
        try:
            if via is None:
                conn = http.client.HTTPSConnection(LOGIN_HOST, 443, timeout=timeout, context=ssl_context())
            else:
                conn = http.client.HTTPSConnection(via.hostname, via.port or 80, timeout=timeout, context=ssl_context())
                conn.set_tunnel(LOGIN_HOST, 443)
            try:
                conn.connect()  # TCP + TLS 握手，不发 HTTP 请求
                return True
            finally:
                conn.close()
        except (OSError, ssl.SSLError, http.client.HTTPException, ValueError):
            continue
    return False


def _game_tls(timeout: float) -> bool:
    """和游戏网关直连做 TLS 握手（游戏服务器是自签名证书，这里只看握不握得完，不校验；登录时才按指纹核对）。"""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    try:
        with socket.create_connection((DEFAULT_GATE_HOST, DEFAULT_GATE_PORT), timeout) as raw:
            with context.wrap_socket(raw, server_hostname=DEFAULT_GATE_HOST):
                return True
    except (OSError, ssl.SSLError):
        return False


def reachable(timeout: float = 4.0) -> bool:
    return _game_tls(timeout) and _handshake(timeout)
