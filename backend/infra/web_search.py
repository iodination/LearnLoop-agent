"""联网搜索：平台统一出口（DeepSeek Search API）。

插件只能通过 Host API（`core.host.web_search` / `web_search_available`）使用，
不得自建 HTTP 客户端；密钥不出本模块。

接口来源：DeepSeek「网页搜索与抓取」接口
  POST {base}/v1/tools/search
  请求：{"query": str, "count": int}
  响应：{"results": [{title, url, snippet, summary, date, ...}]}
  鉴权：Bearer <DeepSeek API Key>（复用平台 MKAP_LLM_API_KEY）

配置（平台设置组 search）：
  search.provider     off | deepseek   默认 off，需显式开启
  search.base_url     留空则由 model.llm_base_url 推导
  search.max_results  结果数上限（1–50，默认 8）
  search.timeout_ms   单次请求超时（毫秒，默认 15000）

错误归一化：
  WEB_SEARCH_UNAVAILABLE (capability) 未开启 / 无密钥 / 服务地址缺失 / 401、402、403
  WEB_SEARCH_FAILED      (internal)   网络异常、超时、5xx/429 重试后仍失败、响应解析失败
  BAD_PARAMS             (input)      query 为空或上游 400

重试策略：与 DeepSeek 文档一致，仅对 408/429/5xx 重试一次；其余 4xx 不重试。
"""

import logging
import time

import requests

from config import secrets
from config.settings import load_settings
from core.errors import DomainError
from core import net_guard

log = logging.getLogger(__name__)

_ALLOWED_PROVIDERS = ("off", "deepseek")
_RETRY_STATUS = {408, 429, 500, 502, 503, 504}
_MAX_COUNT = 50
_DEFAULT_MAX_RESULTS = 8
_DEFAULT_TIMEOUT_MS = 15000


def _config() -> dict:
    settings = load_settings()
    search = settings.get("search") or {}
    model = settings.get("model") or {}

    provider = str(search.get("provider") or "off").strip().lower()
    base_url = str(search.get("base_url") or "").strip() or str(model.get("llm_base_url") or "").strip()
    try:
        max_results = int(search.get("max_results") or _DEFAULT_MAX_RESULTS)
    except (TypeError, ValueError):
        max_results = _DEFAULT_MAX_RESULTS
    try:
        timeout_ms = int(search.get("timeout_ms") or _DEFAULT_TIMEOUT_MS)
    except (TypeError, ValueError):
        timeout_ms = _DEFAULT_TIMEOUT_MS

    return {
        "provider": provider,
        "base_url": base_url,
        "max_results": max(1, min(max_results, _MAX_COUNT)),
        "timeout_ms": max(1000, timeout_ms),
    }


def _endpoint(base_url: str) -> str:
    """由服务地址推导搜索端点。

    兼容两种写法：
      https://api.deepseek.com/v1  -> https://api.deepseek.com/v1/tools/search
      https://api.deepseek.com     -> https://api.deepseek.com/v1/tools/search
    """
    base = base_url.rstrip("/")
    if base.endswith("/v1"):
        return base + "/tools/search"
    return base + "/v1/tools/search"


def web_search_available() -> bool:
    """联网搜索是否可用（已显式开启、已配置密钥与服务地址）。"""
    cfg = _config()
    if cfg["provider"] not in _ALLOWED_PROVIDERS or cfg["provider"] == "off":
        return False
    if not cfg["base_url"]:
        return False
    if net_guard.provider_base_url_problem(cfg["base_url"]):
        return False
    return bool(secrets.llm_api_key())


def _error_detail(resp) -> str:
    try:
        data = resp.json()
        err = data.get("error") or {}
        return str(err.get("message") or data)[:200]
    except Exception:  # noqa: BLE001
        return (getattr(resp, "text", "") or "")[:200]


def _post_with_retry(url: str, payload: dict, headers: dict, timeout: float, attempts: int = 2):
    last_error = ""

    for attempt in range(attempts):
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=timeout)
        except requests.RequestException as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt + 1 < attempts:
                time.sleep(0.5)
                continue
            raise DomainError("WEB_SEARCH_FAILED", f"搜索请求失败：{last_error}") from exc

        if resp.status_code == 200:
            return resp

        if resp.status_code in _RETRY_STATUS and attempt + 1 < attempts:
            time.sleep(0.5)
            continue

        detail = _error_detail(resp)
        if resp.status_code == 400:
            raise DomainError("BAD_PARAMS", f"搜索请求不合法：{detail}")
        if resp.status_code in (401, 402, 403):
            raise DomainError(
                "WEB_SEARCH_UNAVAILABLE",
                f"搜索服务不可用（HTTP {resp.status_code}）：{detail}",
            )
        raise DomainError(
            "WEB_SEARCH_FAILED",
            f"搜索服务错误（HTTP {resp.status_code}）：{detail}",
        )

    raise DomainError("WEB_SEARCH_FAILED", f"搜索失败：{last_error}")


def _normalize(raw_results) -> list:
    """结果归一化：只保留 http(s) 链接、按 url 去重、输出统一字段。"""
    out: list = []
    seen: set = set()

    for item in raw_results or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not (url.startswith("http://") or url.startswith("https://")):
            continue
        if url in seen:
            continue
        seen.add(url)
        out.append({
            "title": str(item.get("title") or ""),
            "url": url,
            "snippet": str(item.get("snippet") or item.get("summary") or ""),
            "summary": str(item.get("summary") or ""),
            "published_at": item.get("date") or None,
        })
    return out


def web_search(query: str, top_k: int | None = None) -> dict:
    """按 query 联网搜索，返回 {"results": [{title, url, snippet, summary, published_at}]}。

    失败抛 DomainError（WEB_SEARCH_UNAVAILABLE / WEB_SEARCH_FAILED / BAD_PARAMS）。
    空结果是合法结果：返回 {"results": []}。
    """
    text = str(query or "").strip()
    if not text:
        raise DomainError("BAD_PARAMS", "query 不能为空")

    cfg = _config()
    if cfg["provider"] not in _ALLOWED_PROVIDERS or cfg["provider"] == "off":
        raise DomainError(
            "WEB_SEARCH_UNAVAILABLE",
            "联网搜索未开启：在设置页「联网搜索」将 search.provider 设为 deepseek",
        )
    key = secrets.llm_api_key()
    if not key:
        raise DomainError(
            "WEB_SEARCH_UNAVAILABLE",
            "未配置 DEEPSEEK_API_KEY（或 MKAP_LLM_API_KEY），无法调用 DeepSeek 搜索接口",
        )
    if not cfg["base_url"]:
        raise DomainError(
            "WEB_SEARCH_UNAVAILABLE",
            "未配置服务地址：设置 model.llm_base_url 或 search.base_url",
        )
    # SEC-02：搜索地址同样会携带 MKAP_LLM_API_KEY，只允许白名单内的 https 主机。
    problem = net_guard.provider_base_url_problem(cfg["base_url"])
    if problem:
        raise DomainError("WEB_SEARCH_UNAVAILABLE", f"搜索服务地址不被允许：{problem}")

    try:
        requested = int(top_k) if top_k is not None else cfg["max_results"]
    except (TypeError, ValueError):
        requested = cfg["max_results"]
    count = max(1, min(requested, cfg["max_results"], _MAX_COUNT))

    payload = {"query": text, "count": count}
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    timeout = cfg["timeout_ms"] / 1000.0

    resp = _post_with_retry(_endpoint(cfg["base_url"]), payload, headers, timeout)

    try:
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise DomainError("WEB_SEARCH_FAILED", f"搜索响应不是合法 JSON：{exc}") from exc

    if not isinstance(data, dict):
        raise DomainError("WEB_SEARCH_FAILED", "搜索响应结构非法")
    if data.get("error"):
        raise DomainError("WEB_SEARCH_FAILED", f"搜索服务返回错误：{str(data.get('error'))[:200]}")

    results = _normalize(data.get("results"))
    log.info("web_search %r -> %d results", text[:40], len(results))
    return {"results": results}
