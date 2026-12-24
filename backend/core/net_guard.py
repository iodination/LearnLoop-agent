"""出站地址安全校验（SSRF / 密钥外泄的第一道闸）。

两类场景：

1. **平台模型/搜索服务地址**（SEC-02）：会携带 `MKAP_LLM_API_KEY`，必须是 https 且
   主机名在白名单内（默认只有 `api.deepseek.com`；可用环境变量
   `MKAP_LLM_ALLOWED_HOSTS` 追加逗号分隔的主机名）。不再允许把密钥发往任意地址。
2. **用户提交的下载链接**（SEC-03，视频知识化）：只允许公网 http(s) 地址，拒绝
   本机/内网/链路本地/保留地址、带用户名密码的 URL 以及明显的内网主机名。

DNS 解析采用"尽力而为"策略：解析成功则检查所有 A/AAAA 结果，发现内网地址即拒绝；
解析失败（离线环境、测试桩域名）不在这里判死，交给实际连接失败处理。
`MKAP_ALLOW_PRIVATE_ENDPOINTS=1` 可显式放开内网限制（自建/内网模型或内网视频源）。
"""

from __future__ import annotations

import ipaddress
import os
import socket
from urllib.parse import urlsplit

DEFAULT_MODEL_HOSTS = frozenset({"api.deepseek.com"})
_BLOCKED_SUFFIXES = (
    ".localhost", ".local", ".internal", ".intranet", ".lan", ".home.arpa",
)


def _env_flag(name: str) -> bool:
    return str(os.getenv(name) or "").strip().lower() in {"1", "true", "yes", "on"}


def allow_private_endpoints() -> bool:
    return _env_flag("MKAP_ALLOW_PRIVATE_ENDPOINTS")


def allowed_model_hosts() -> frozenset[str]:
    extra = {
        part.strip().lower()
        for part in str(os.getenv("MKAP_LLM_ALLOWED_HOSTS") or "").split(",")
        if part.strip()
    }
    return DEFAULT_MODEL_HOSTS | extra


def _blocked_ip(ip) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
        or ip.is_reserved or ip.is_unspecified
        or getattr(ip, "is_site_local", False)
    )


def host_problem(host: str, *, allow_private: bool | None = None) -> str | None:
    """判断主机名/IP 字面量是否指向本机或内网。返回问题描述或 None。"""
    allow = allow_private_endpoints() if allow_private is None else allow_private
    text = str(host or "").strip().lower().rstrip(".")
    if not text:
        return "缺少主机名"
    text = text.strip("[]")
    try:
        literal = ipaddress.ip_address(text.split("%")[0])
    except ValueError:
        literal = None
    if literal is not None:
        if not allow and _blocked_ip(literal):
            return f"不允许访问本机/内网或保留地址 {text}"
        return None
    if allow:
        return None
    if text == "localhost" or text.endswith(_BLOCKED_SUFFIXES) or "." not in text:
        return f"不允许访问本机或内网主机名 {text}"
    try:
        infos = socket.getaddrinfo(text, None)
    except OSError:
        # 无法解析：不在这里判死（测试/离线环境），由实际连接失败兜底。
        return None
    for info in infos:
        address = str(info[4][0]).split("%")[0]
        try:
            resolved = ipaddress.ip_address(address)
        except ValueError:
            continue
        if _blocked_ip(resolved):
            return f"主机 {text} 解析到本机/内网或保留地址 {address}，已拒绝"
    return None


def _split(url: str):
    raw = str(url or "").strip()
    if not raw:
        return None, "地址不能为空"
    try:
        parts = urlsplit(raw)
    except ValueError:
        return None, "地址格式不正确"
    if not parts.hostname:
        return None, "地址缺少主机名"
    if parts.username is not None or parts.password is not None:
        return None, "地址不得包含用户名或密码"
    try:
        parts.port
    except ValueError:
        return None, "地址端口不合法"
    return parts, None


def outbound_url_problem(url: str) -> str | None:
    """用户提交的 http(s) 下载链接校验；通过返回 None。"""
    parts, problem = _split(url)
    if problem:
        return problem
    if parts.scheme.lower() not in ("http", "https"):
        return "只允许 http:// 或 https:// 链接"
    return host_problem(parts.hostname or "")


def provider_base_url_problem(url: str) -> str | None:
    """模型/搜索服务地址校验（会携带 API Key，必须 https + 白名单主机）。"""
    parts, problem = _split(url)
    if problem:
        return problem
    if parts.scheme.lower() != "https":
        return "服务地址必须使用 https://"
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if host not in allowed_model_hosts():
        return (
            f"服务主机 {host} 不在允许的模型服务白名单中（默认仅 api.deepseek.com；"
            "如需自建/第三方服务，请设置环境变量 MKAP_LLM_ALLOWED_HOSTS）"
        )
    return host_problem(host)


__all__ = [
    "DEFAULT_MODEL_HOSTS", "allow_private_endpoints", "allowed_model_hosts",
    "host_problem", "outbound_url_problem", "provider_base_url_problem",
]
