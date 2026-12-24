"""本机 API 访问保护（SEC-01）。

默认服务只监听 127.0.0.1，但浏览器仍可能被恶意网页利用做跨站请求（CSRF），
或通过 DNS rebinding 访问本机服务。这里加三层校验：

1. **Host 白名单**：只接受回环主机名 / 配置的 server.host / 环境变量
   `MKAP_ALLOWED_HOSTS` 中列出的主机（阻止 DNS rebinding）。
2. **进程会话 Cookie**：`POST /api/auth/session` 下发 HttpOnly + SameSite=Strict
   的随机令牌（进程重启即失效）；除 `/api/health` 外的所有 `/api/*` 请求必须携带。
3. **CSRF 校验**：非安全方法必须带自定义请求头 `X-MKAP-Client: web`（跨站表单无法设置，
   跨源 fetch 会触发 CORS 预检且本服务不放行），且 Origin（若有）必须是同源或本机
   Vite 开发地址，或 `MKAP_ALLOWED_ORIGINS` 中列出的来源。

说明：对同机同用户的本机进程而言，本机回环服务没有可信的操作系统身份边界；本模块
防御的是浏览器跨站/DNS rebinding 以及无会话的其他机器客户端。测试夹具设置
`TESTING=True` 时跳过校验（pytest 直接使用 test_client）。
"""

from __future__ import annotations

import hmac
import os
import secrets
from urllib.parse import urlsplit

from flask import Blueprint, current_app, jsonify, request

from config.settings import load_settings

bp = Blueprint("auth", __name__, url_prefix="/api/auth")

COOKIE_NAME = "mkap_session"
CLIENT_HEADER = "X-MKAP-Client"
CLIENT_VALUE = "web"
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_PUBLIC_PATHS = {"/api/auth/session", "/api/health"}
_DEV_ORIGINS = {
    "http://127.0.0.1:5173", "http://localhost:5173", "http://[::1]:5173",
}
# 每进程随机令牌：服务重启后旧 Cookie 自动失效，前端会收到 401 并重新建立会话。
_TOKEN = secrets.token_urlsafe(32)


def _fail(code: str, error: str, status: int):
    return jsonify({"success": False, "code": code, "error": error}), status


def _env_set(name: str) -> set[str]:
    return {part.strip().lower() for part in str(os.getenv(name) or "").split(",") if part.strip()}


def _allowed_hostnames() -> set[str]:
    allowed = {"127.0.0.1", "localhost", "::1"}
    try:
        host = str((load_settings().get("server") or {}).get("host") or "").strip().lower()
    except Exception:  # noqa: BLE001
        host = ""
    if host and host not in {"0.0.0.0", "::", "*"}:
        allowed.add(host.strip("[]"))
    allowed |= _env_set("MKAP_ALLOWED_HOSTS")
    return allowed


def _request_hostname() -> str:
    try:
        return str(urlsplit("//" + (request.host or "")).hostname or "").lower()
    except ValueError:
        return ""


def _host_ok() -> bool:
    return _request_hostname() in _allowed_hostnames()


def _allowed_origins() -> set[str]:
    return _DEV_ORIGINS | _env_set("MKAP_ALLOWED_ORIGINS")


def _origin_ok() -> bool:
    origin = str(request.headers.get("Origin") or "").strip()
    if not origin:
        return True
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    normalized = f"{parsed.scheme}://{parsed.netloc}".lower()
    if normalized in _allowed_origins():
        return True
    # 同源（生产环境由 Flask/反代同址托管前端，或同地址直连）
    return parsed.netloc.lower() == str(request.host or "").lower()


def _cookie_ok() -> bool:
    value = str(request.cookies.get(COOKIE_NAME) or "")
    return bool(value) and hmac.compare_digest(value, _TOKEN)


@bp.post("/session")
def create_session():
    """建立本机会话：下发 HttpOnly + SameSite=Strict 的随机 Cookie。"""
    if not _origin_ok():
        return _fail("ORIGIN_NOT_ALLOWED", "请求来源不被允许", 403)
    resp = jsonify({"success": True, "data": {"ok": True}})
    resp.set_cookie(
        COOKIE_NAME, _TOKEN, httponly=True, samesite="Strict", path="/",
        secure=request.is_secure,
    )
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _guard():
    # pytest 夹具在 create_app 后设置 TESTING=True；生产启动不会置位。
    if current_app.config.get("TESTING"):
        return None
    path = request.path or ""
    if not path.startswith("/api"):
        return None
    if not _host_ok():
        return _fail("HOST_NOT_ALLOWED", "请求的 Host 不在允许列表内，已拒绝", 403)
    if path in _PUBLIC_PATHS:
        return None
    if not _cookie_ok():
        return _fail("UNAUTHORIZED", "未授权：需要先建立本机会话（POST /api/auth/session）", 401)
    if request.method not in _SAFE_METHODS:
        if request.headers.get(CLIENT_HEADER) != CLIENT_VALUE:
            return _fail("CSRF_REQUIRED", f"缺少本机客户端标识请求头 {CLIENT_HEADER}", 403)
        if not _origin_ok():
            return _fail("ORIGIN_NOT_ALLOWED", "请求来源不被允许", 403)
    return None


def install(app) -> None:
    """注册全局请求守卫（每个 app 安装一次）。"""
    app.before_request(_guard)


__all__ = ["bp", "install", "COOKIE_NAME", "CLIENT_HEADER", "CLIENT_VALUE"]
