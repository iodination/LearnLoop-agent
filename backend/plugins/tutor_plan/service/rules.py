"""tutor.plan 纯规则函数（不依赖数据库/插件模型，便于单元测试复用）。"""

import hashlib

MAX_PROVENANCE_LENGTH = 512


def _short(text, limit: int = 64) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    return value[: max(1, limit - 1)] + "…"


def parsed_deliverables(assignment: dict) -> list[dict]:
    """返回当前解析结果中的有效任务要求；旧数据按 items 兼容归一化。"""
    parsed = (assignment or {}).get("parsed") or {}
    records = parsed.get("requirements") if isinstance(parsed, dict) else None
    out: list[dict] = []
    if isinstance(records, list) and records:
        for idx, record in enumerate(records, 1):
            if not isinstance(record, dict):
                continue
            if str(record.get("kind") or "deliverable") != "deliverable":
                continue
            text = str(record.get("text") or "").strip()
            if not text:
                continue
            out.append({
                "id": str(record.get("id") or f"R{idx}"),
                "text": text,
                "kind": "deliverable",
            })
        if out:
            return out
    items = [str(x).strip() for x in ((parsed or {}).get("items") or []) if str(x).strip()]
    if not items:
        constraints = [
            str(x).strip() for x in ((parsed or {}).get("constraints") or []) if str(x).strip()
        ]
        items = constraints
    if not items:
        title = str((assignment or {}).get("title") or "").strip()
        items = [title or "完成作业要求"]
    return [{"id": f"R{i}", "text": text, "kind": "deliverable"} for i, text in enumerate(items, 1)]


def select_actions(assignment: dict, max_steps: int | None = None) -> list[str]:
    """列出全部核心要求，绝不因 max_steps 截断。

    max_steps 仅保留为“可选细化步骤”的预算参数；当前每个核心要求至少对应一个步骤，
    因此核心步骤数可以等于或超过该预算。截断核心要求会让覆盖自检变成虚假的满分。
    """
    del max_steps
    return [r["text"] for r in parsed_deliverables(assignment)]


def requirement_coverage(assignment: dict, steps: list[dict]) -> dict:
    """计划完整性：核心任务要求是否都有对应步骤（与“检索到知识出处”无关）。"""
    parsed = (assignment or {}).get("parsed") or {}
    stale = parsed.get("is_current") is False
    deliverables = parsed_deliverables(assignment)
    mapped: list[dict] = []
    missing: list[str] = []
    accepted = {record["text"] for record in deliverables}
    unexpected = [
        int((step or {}).get("seq") or 0)
        for step in (steps or [])
        if str((step or {}).get("action") or "").strip() not in accepted
    ]
    for record in deliverables:
        seqs = [
            int((step or {}).get("seq") or 0)
            for step in (steps or [])
            if str((step or {}).get("action") or "").strip() == record["text"]
        ]
        if seqs:
            mapped.append({
                "id": record["id"], "text": record["text"], "kind": "deliverable",
                "step_seqs": seqs,
            })
        else:
            missing.append(record["id"])
    return {
        "complete": bool(deliverables) and not missing and not unexpected and not stale,
        "stale": stale,
        "covered": len(mapped),
        "total": len(deliverables),
        "missing": missing,
        "items": mapped,
        "unexpected_steps": unexpected,
        "truncated": False,
    }


def normalize_hits(hits) -> list[dict]:
    """把 kb_search 的 hits 规整为契约 knowledge_points。

    原有字段 {item_id, provenance, score} 保持不变；W1 返回的来源字段
    （source_type / source_ref）作为可选字段保留，用于界面来源标注。
    """
    points: list[dict] = []
    for hit in hits or []:
        if not isinstance(hit, dict):
            continue
        item_id = str(hit.get("item_id") or "").strip()
        provenance = str(hit.get("provenance") or "").strip()
        if not item_id or not provenance:
            continue
        try:
            score = float(hit.get("score", 0.0) or 0.0)
        except (TypeError, ValueError):
            score = 0.0
        point = {"item_id": item_id, "provenance": provenance, "score": score}
        source_type = str(hit.get("source_type") or "").strip()
        source_ref = str(hit.get("source_ref") or "").strip()
        if source_type:
            point["source_type"] = source_type
        if source_ref:
            point["source_ref"] = source_ref
        points.append(point)
    points.sort(key=lambda p: p["score"], reverse=True)
    return points


def web_provenance(url: str) -> tuple[str, str]:
    """W1 联网来源约定：material_ref = web-<URL SHA-256 前16位>；provenance = <ref>#url=<URL>。"""
    text = str(url or "").strip()
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    material_ref = f"web-{digest}"
    return material_ref, f"{material_ref}#url={text}"


def normalize_web_results(results, limit: int) -> list[dict]:
    """规整 web_search 结果：只保留 http(s)、按 URL 去重、取前 limit 条。"""
    out: list[dict] = []
    seen: set = set()
    try:
        cap = max(1, min(10, int(limit)))
    except (TypeError, ValueError):
        cap = 3
    for item in results or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not (url.startswith("http://") or url.startswith("https://")):
            continue
        if url in seen:
            continue
        seen.add(url)
        title = str(item.get("title") or "").strip() or url
        snippet = str(item.get("snippet") or "").strip()
        summary = str(item.get("summary") or "").strip()
        out.append(
            {
                "title": title,
                "url": url,
                "snippet": snippet,
                "summary": summary,
                "published_at": str(item.get("published_at") or item.get("date") or "").strip(),
            }
        )
        if len(out) >= cap:
            break
    return out
