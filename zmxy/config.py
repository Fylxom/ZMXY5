"""协议层的公共部分：错误类型、默认地址与路由常量、连接配置 ClientConfig。"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import os
from pathlib import Path
import zlib
from typing import Any, Mapping


GAME_ID = 100051601
DEFAULT_GAME_USER_AGENT = "4399.air.wd|4399.zm5.air"
DEFAULT_TIMEOUT = 15.0
DEFAULT_MAX_FRAME = 8 * 1024 * 1024
DEFAULT_AUTH_URL = "https://save.api.4399.com/?ac=user_auth"
DEFAULT_UID_URL = "https://cz.4399.com/get_role_info.php?ac=cuid&uname="
DEFAULT_LOGIN_URL = "https://ptlogin.4399.com/ptlogin/login.do?v=1"
DEFAULT_LOGIN_REFERER = "https://ptlogin.4399.com/ptlogin/loginFrame.do"
DEFAULT_LOGIN_PASS_CIPHER = "lzYW5qaXVqa"
DEFAULT_GATE_HOST = "82.157.236.253"
DEFAULT_GATE_PORT = 3010

ROUTE_QUERY_ENTRY = "gate.gateHandler.queryEntry"
ROUTE_AUTH = "connector.entryHandler.auth"
ROUTE_ENTER = "connector.entryHandler.entry"
ROUTE_LEAGUE_INFO = "league.leagueHandler.getLeagueInfo"
ROUTE_DEVOTE = "scene.leagueHandler.leagueDevote"




class AllianceError(RuntimeError):
    """A user-actionable configuration, transport, or protocol error."""


class ConfigError(AllianceError):
    """The local configuration is incomplete or invalid."""


class AuthTransportError(AllianceError):
    """A platform authentication request failed after bounded network retries."""


class AuthSessionError(AllianceError):
    """The platform rejected a browser session; password login may renew it."""


class ProtocolError(AllianceError):
    """A Pomelo package or message cannot be decoded safely."""


class PartialBatchError(AllianceError):
    """A pipelined request batch ended after some replies were confirmed.

    ``responses`` maps zero-based request positions to the raw replies that
    arrived. Missing positions have unknown server-side state: the request
    frames were already sent and must not be retried blindly.
    """

    def __init__(
        self,
        route: str,
        total: int,
        responses: Mapping[int, Any],
        cause: BaseException,
    ) -> None:
        self.route = route
        self.total = total
        self.responses = dict(responses)
        # Business layers may replace these raw replies with validated results
        # while preserving the transport's immutable receipt information.
        self.results: dict[int, Any] = dict(self.responses)
        self.cause = cause
        super().__init__(
            f"{route} 批量响应中断（已收到 {len(self.responses)}/{total} 条）：{cause}"
        )


def raw_deflate(data: bytes) -> bytes:
    """Encode the raw DEFLATE stream used by Flash ``ByteArray.compress``."""

    compressor = zlib.compressobj(wbits=-15)
    return compressor.compress(data) + compressor.flush()


MAX_INFLATED = 256 << 20  # 网络来的数据解压后的上限：真实的最大也就几十 MB


def inflate(data: bytes, wbits: int = zlib.MAX_WBITS, limit: int = MAX_INFLATED) -> bytes:
    """zlib.decompress，但解出来超过 limit 就停（zlib.error）：几 MB 的压缩数据能解出几 GB，把内存占满。
    wbits：-15 = 裸 deflate，31 = gzip，默认 = zlib。"""
    decoder = zlib.decompressobj(wbits)
    out = decoder.decompress(data, limit)
    if not decoder.eof:
        raise zlib.error("解压后超过上限" if len(out) >= limit else "压缩数据不完整")
    return out


def raw_inflate(data: bytes) -> bytes:
    """Decode the raw DEFLATE stream used by Flash ``ByteArray.uncompress``."""

    return inflate(data, -15)


def require_int(value: Any, name: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool):
        raise ConfigError(f"{name} 必须是整数")
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError(f"{name} 必须是整数") from exc
    if not isinstance(value, str) and value != result:
        raise ConfigError(f"{name} 必须是整数")
    if minimum is not None and result < minimum:
        raise ConfigError(f"{name} 不能小于 {minimum}")
    return result


def read_secret(
    data: Mapping[str, Any],
    key: str,
    *,
    env_key: str,
    default_env: str | None = None,
) -> str:
    """Read one secret without displaying it.

    A non-empty direct value wins for convenient local use.  Environment and
    file forms are preferred for scheduled Windows runs because they keep the
    secret out of the JSON template and command line.
    """

    direct = data.get(key)
    if direct is not None and str(direct).strip():
        return str(direct).strip()

    file_key = f"{key}_file"
    file_name = data.get(file_key)
    if file_name:
        path = Path(str(file_name)).expanduser()
        try:
            value = path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise ConfigError(f"无法读取 {file_key}：{path}") from exc
        if value:
            return value

    if env_key in data:
        env_name = data.get(env_key)
    else:
        env_name = default_env
    if env_name:
        value = os.environ.get(str(env_name), "").strip()
        if value:
            return value
    return ""


@dataclass(frozen=True)
class ClientConfig:
    uid: int = 0
    gate_host: str = DEFAULT_GATE_HOST
    gate_port: int = DEFAULT_GATE_PORT
    username: str = ""
    password: str = field(default="", repr=False)
    token: str = field(default="", repr=False)
    cookie: str = field(default="", repr=False)
    auth_url: str = DEFAULT_AUTH_URL
    uid_url: str = DEFAULT_UID_URL
    login_url: str = DEFAULT_LOGIN_URL
    login_referer: str = DEFAULT_LOGIN_REFERER
    game_id: int = GAME_ID
    record_index: int | None = None
    user_agent: str = ""
    auth_user_agent: str = DEFAULT_GAME_USER_AGENT
    timeout: float = DEFAULT_TIMEOUT
    tls_verify: bool = True
    tls_server_name: str = ""
    max_frame_size: int = DEFAULT_MAX_FRAME
    devote_id: int = 1
    spirit_cost: int = 1000
    daily_limit: int = 1
    second_password: str = field(default="", repr=False)
    tls_pins: tuple[str, ...] = ()  # 游戏证书 SHA-256（小写十六进制）；非空时只信任这些证书

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "ClientConfig":
        if not isinstance(data, Mapping):
            raise ConfigError("配置根节点必须是 JSON 对象")

        uid = require_int(data.get("uid", 0), "uid", minimum=0)
        gate_host = str(data.get("gate_host", DEFAULT_GATE_HOST)).strip()
        if not gate_host:
            raise ConfigError("请填写 gate_host（可使用 config.example.json 中的正式版地址）")
        gate_port = require_int(
            data.get("gate_port", DEFAULT_GATE_PORT), "gate_port", minimum=1
        )
        if gate_port > 65535:
            raise ConfigError("gate_port 超出范围")

        record_value = data.get("record_index")
        record_index = (
            None
            if record_value is None or str(record_value).strip() == ""
            else require_int(record_value, "record_index", minimum=0)
        )

        timeout_value = data.get("timeout", DEFAULT_TIMEOUT)
        try:
            timeout = float(timeout_value)
        except (TypeError, ValueError) as exc:
            raise ConfigError("timeout 必须是正数") from exc
        if not math.isfinite(timeout) or timeout <= 0:
            raise ConfigError("timeout 必须是正数")

        max_frame_size = require_int(
            data.get("max_frame_size", DEFAULT_MAX_FRAME),
            "max_frame_size",
            minimum=1024,
        )
        if max_frame_size > 64 * 1024 * 1024:
            raise ConfigError("max_frame_size 过大")

        tls_verify = data.get("tls_verify", True)
        if not isinstance(tls_verify, bool):
            raise ConfigError("tls_verify 必须是 true 或 false")

        config = cls(
            uid=uid,
            gate_host=gate_host,
            gate_port=gate_port,
            username=str(data.get("username", "")).strip(),
            password=read_secret(
                data,
                "password",
                env_key="password_env",
                default_env="ZM5_PASSWORD",
            ),
            token=read_secret(data, "token", env_key="token_env", default_env="ZM5_TOKEN"),
            cookie=read_secret(data, "cookie", env_key="cookie_env", default_env="ZM5_COOKIE"),
            auth_url=str(data.get("auth_url", DEFAULT_AUTH_URL)).strip(),
            uid_url=str(data.get("uid_url", DEFAULT_UID_URL)).strip(),
            login_url=str(data.get("login_url", DEFAULT_LOGIN_URL)).strip(),
            login_referer=str(data.get("login_referer", DEFAULT_LOGIN_REFERER)).strip(),
            game_id=require_int(data.get("game_id", GAME_ID), "game_id", minimum=1),
            record_index=record_index,
            user_agent=str(data.get("user_agent", "")),
            auth_user_agent=str(data.get("auth_user_agent", DEFAULT_GAME_USER_AGENT)),
            timeout=timeout,
            tls_verify=tls_verify,
            tls_server_name=str(data.get("tls_server_name", "")).strip(),
            max_frame_size=max_frame_size,
            devote_id=require_int(data.get("devote_id", 1), "devote_id", minimum=1),
            spirit_cost=require_int(
                data.get("spirit_cost", 1000), "spirit_cost", minimum=0
            ),
            daily_limit=require_int(
                data.get("daily_limit", 1), "daily_limit", minimum=1
            ),
            second_password=read_secret(
                data,
                "second_password",
                env_key="second_password_env",
                default_env=None,
            ),
        )
        if "\r" in config.cookie or "\n" in config.cookie:
            raise ConfigError("cookie 不能包含换行")
        if not config.token and not config.username:
            raise ConfigError("没有 token 时必须填写 username")
        if config.uid == 0 and not config.username:
            raise ConfigError("没有 uid 时必须填写 username，用于自动查询 UID")
        if not config.token and not config.auth_url:
            raise ConfigError("没有 token 时必须填写 auth_url")
        return config
