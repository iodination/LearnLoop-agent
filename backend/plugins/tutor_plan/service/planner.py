"""步骤规划：拆步骤、调用 kb_search 关联知识点、覆盖自检。

空命中且作业开启对应开关时，可调用平台 Host API `web_search` 获取参考；
若同时开启知识库扩充，则通过 W1 公开工具 `kb_ingest_chunks` 写入知识库
（来源标注遵循 W1 联网来源约定），并用 `kb_lookup_items` 做幂等复用。
跨插件只通过 resolve_tool/Host API 调用，不直接访问其他插件的表。
"""

from core.host import get_setting, resolve_tool, web_search

from . import store
from .errors import TutorPlanError
from .rules import (
    MAX_PROVENANCE_LENGTH,
    _short,
    normalize_hits,
    normalize_web_results,
    requirement_coverage,
    select_actions,
    web_provenance,
)


def _load_assignment(assignment_id: str) -> dict:
    aid = str(assignment_id or "").strip()
    if not aid:
        raise TutorPlanError("TUTOR_PLAN_ASSIGNMENT_NOT_FOUND", "assignment_id 不能为空")
    tool = resolve_tool("tutor_parse_get_assignment")
    if tool is None:
        raise TutorPlanError("TUTOR_PLAN_ASSIGNMENT_NOT_FOUND", "作业解析插件未启用")
    try:
        result = tool.run(ctx=None, assignment_id=aid)
    except Exception as exc:  # noqa: BLE001
        raise TutorPlanError(
            "TUTOR_PLAN_ASSIGNMENT_NOT_FOUND", f"读取作业失败：{type(exc).__name__}: {exc}"
        ) from exc
    if result is None or not result.ok:
        code = getattr(result, "error_code", "") if result is not None else ""
        msg = getattr(result, "error", "") if result is not None else ""
        if code == "TUTOR_PARSE_ASSIGNMENT_NOT_FOUND":
            raise TutorPlanError("TUTOR_PLAN_ASSIGNMENT_NOT_FOUND", msg or f"作业 {aid} 不存在")
        raise TutorPlanError("TUTOR_PLAN_ASSIGNMENT_NOT_FOUND", f"{code}: {msg}".strip(": "))
    return result.data or {}


def _search_points(query: str, allow_empty_index: bool = False) -> list[dict]:
    tool = resolve_tool("kb_search")
    if tool is None:
        raise TutorPlanError("TUTOR_PLAN_KB_UNAVAILABLE", "kb_search 未注册（kb.search 未启用）")
    try:
        result = tool.run(ctx=None, query=query)
    except Exception as exc:  # noqa: BLE001
        raise TutorPlanError(
            "TUTOR_PLAN_KB_UNAVAILABLE", f"{type(exc).__name__}: {exc}"
        ) from exc
    if result is None or not result.ok:
        code = getattr(result, "error_code", "") if result is not None else ""
        msg = getattr(result, "error", "") if result is not None else ""
        # 知识库索引为空时，若作业开启了联网搜索，视为空命中走联网分支（可扩充后建立索引）
        if allow_empty_index and code == "KB_SEARCH_INDEX_EMPTY":
            return []
        raise TutorPlanError("TUTOR_PLAN_KB_UNAVAILABLE", f"{code}: {msg}".strip(": "))
    data = result.data or {}
    hits = data.get("hits") if isinstance(data, dict) else []
    return normalize_hits(hits)


def _search_points_optional(query: str):
    """入库后补查真实相似度；失败返回 None，不阻断扩充流程。"""
    tool = resolve_tool("kb_search")
    if tool is None:
        return None
    try:
        result = tool.run(ctx=None, query=query)
    except Exception:  # noqa: BLE001
        return None
    if result is None or not result.ok:
        return None
    data = result.data or {}
    hits = data.get("hits") if isinstance(data, dict) else []
    return normalize_hits(hits)


def _invoke_tool(tool, **kwargs):
    try:
        return tool.run(ctx=None, **kwargs), None
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


def _web_search_results(query: str, top_k: int) -> list[dict]:
    """调用平台联网搜索；失败转 TutorPlanError，由上层降级为 warning。"""
    try:
        data = web_search(query, top_k=top_k)
    except Exception as exc:  # noqa: BLE001
        code = getattr(exc, "code", "") or "WEB_SEARCH_FAILED"
        detail = getattr(exc, "detail", "") or str(exc)
        raise TutorPlanError(
            "TUTOR_PLAN_WEB_SEARCH_FAILED", f"{code}: {detail}".strip(": ")
        ) from exc
    results = (data or {}).get("results") if isinstance(data, dict) else None
    return normalize_web_results(results, top_k)


def _prepare_rows(sources: list[dict]) -> list[dict]:
    rows = []
    for idx, src in enumerate(sources):
        material_ref, provenance = web_provenance(src["url"])
        text = f"{src['title']}\n{src['summary'] or src['snippet']}".strip()
        rows.append(
            {
                "rank": idx,
                "title": src["title"],
                "url": src["url"],
                "snippet": src["snippet"],
                "summary": src["summary"],
                "published_at": src["published_at"],
                "material_ref": material_ref,
                "provenance": provenance,
                "text": text,
                "kb_item_id": "",
                "status": "reference",
                "error": "",
            }
        )
    return rows


def _public_web_source(row: dict) -> dict:
    return {
        "title": row.get("title") or "",
        "url": row.get("url") or "",
        "snippet": row.get("snippet") or "",
        "summary": row.get("summary") or "",
        "published_at": row.get("published_at") or "",
        "provenance": row.get("provenance") or "",
        "kb_item_id": row.get("kb_item_id") or "",
        "status": row.get("status") or "reference",
        "error": row.get("error") or "",
    }


def _attach_web_sources(
    query: str,
    sources: list[dict],
    expand_enabled: bool,
    warnings: list[str],
) -> tuple[list[dict], list[dict]]:
    """处理空命中时联网搜索的结果。

    - 仅联网搜索（expand_enabled=False）：返回参考来源，不写知识库；
    - 开启知识库扩充：按 W1 联网来源约定写入（幂等），并返回已入库知识点。
    """
    rows = _prepare_rows(sources)
    if not expand_enabled:
        for row in rows:
            row["provenance"] = ""
            row["material_ref"] = ""
            row["status"] = "reference"
            row["kb_item_id"] = ""
        return rows, []

    valid = []
    for row in rows:
        if len(row["provenance"]) > MAX_PROVENANCE_LENGTH:
            row["status"] = "failed"
            row["error"] = "来源 URL 过长，provenance 超过 512 字符，未写入知识库"
            warnings.append(
                f"TUTOR_PLAN_KB_EXPAND_FAILED: 步骤「{_short(query, 24)}」来源 URL 过长，已跳过入库"
            )
        elif not row["text"].strip():
            row["status"] = "failed"
            row["error"] = "搜索结果缺少标题与摘要，未写入知识库"
            warnings.append(
                f"TUTOR_PLAN_KB_EXPAND_FAILED: 步骤「{_short(query, 24)}」有结果缺少可用文本，已跳过入库"
            )
        else:
            valid.append(row)

    lookup_tool = resolve_tool("kb_lookup_items")
    ingest_tool = resolve_tool("kb_ingest_chunks")
    if lookup_tool is None:
        warnings.append("TUTOR_PLAN_KB_EXPAND_FAILED: kb_lookup_items 未注册（无法复用已有条目）")
    if ingest_tool is None:
        warnings.append("TUTOR_PLAN_KB_EXPAND_FAILED: kb_ingest_chunks 未注册（无法扩充知识库）")

    existing: dict = {}
    if valid and lookup_tool is not None:
        res, err = _invoke_tool(lookup_tool, provenances=[r["provenance"] for r in valid])
        if err:
            warnings.append(f"TUTOR_PLAN_KB_EXPAND_FAILED: 查询已有条目失败：{err}")
        elif res is None or not res.ok:
            code = getattr(res, "error_code", "") if res is not None else ""
            msg = getattr(res, "error", "") if res is not None else ""
            warnings.append(f"TUTOR_PLAN_KB_EXPAND_FAILED: 查询已有条目失败：{code} {msg}".strip())
        else:
            for item in (res.data or {}).get("items") or []:
                if isinstance(item, dict) and item.get("provenance"):
                    existing[str(item["provenance"])] = item

    ingest_failed = False
    for row in valid:
        if row["provenance"] in existing:
            row["kb_item_id"] = str(existing[row["provenance"]].get("item_id") or "")
            row["status"] = "existing"
            continue
        if ingest_tool is None:
            row["status"] = "failed"
            row["error"] = "kb_ingest_chunks 未注册，无法扩充知识库"
            continue
        if ingest_failed:
            row["status"] = "failed"
            row["error"] = "前一条写入失败，已跳过后续写入"
            continue
        result, err = _invoke_tool(
            ingest_tool,
            material_ref=row["material_ref"],
            source_type="other",
            chunks=[{"text": row["text"], "provenance": row["provenance"]}],
        )
        if err or result is None or not result.ok:
            ingest_failed = True
            code = getattr(result, "error_code", "") if result is not None and not err else ""
            msg = getattr(result, "error", "") if result is not None and not err else err
            detail = f"{code}: {msg}".strip(": ") if (code or msg) else "入库失败"
            row["status"] = "failed"
            row["error"] = detail
            warnings.append(f"TUTOR_PLAN_KB_EXPAND_FAILED: {detail}")
            continue
        ids = (result.data or {}).get("item_ids") or []
        if ids:
            row["kb_item_id"] = str(ids[0])
        row["status"] = "indexed"

    # 写入返回 item_ids 为空（如幂等 skipped）时再查一次，拿到 item_id
    pending = [row for row in valid if row["status"] == "indexed" and not row["kb_item_id"]]
    if pending and lookup_tool is not None:
        res, err = _invoke_tool(lookup_tool, provenances=[r["provenance"] for r in pending])
        if not err and res is not None and res.ok:
            found = {
                str(item.get("provenance")): item
                for item in (res.data or {}).get("items") or []
                if isinstance(item, dict)
            }
            for row in pending:
                item = found.get(row["provenance"])
                if item and item.get("item_id"):
                    row["kb_item_id"] = str(item["item_id"])
                else:
                    row["status"] = "failed"
                    row["error"] = "写入后未能查询到知识条目"
        else:
            for row in pending:
                row["status"] = "failed"
                row["error"] = "写入后查询知识条目失败"
    elif pending:
        for row in pending:
            row["status"] = "failed"
            row["error"] = "写入后无法获取知识条目 id（kb_lookup_items 未注册）"

    points: list[dict] = []
    kb_rows = [row for row in valid if row["kb_item_id"]]
    if kb_rows:
        hits = _search_points_optional(query) or []
        score_map = {
            (str(h.get("item_id") or ""), str(h.get("provenance") or "")): float(
                h.get("score", 0.0) or 0.0
            )
            for h in hits
        }
        for row in kb_rows:
            score = score_map.get((row["kb_item_id"], row["provenance"]), 0.0)
            points.append(
                {
                    "item_id": row["kb_item_id"],
                    "provenance": row["provenance"],
                    "score": score,
                    "source_type": "other",
                    "source_ref": row["material_ref"],
                }
            )
    return rows, points


def _web_max_results() -> int:
    try:
        value = int(get_setting("tutor.web_max_results", 3) or 3)
    except (TypeError, ValueError):
        value = 3
    return max(1, min(10, value))


def plan_steps(assignment_id: str) -> dict:
    assignment = _load_assignment(assignment_id)
    aid = str(assignment.get("id") or assignment_id or "").strip()
    parsed = assignment.get("parsed") or {}
    if not parsed.get("is_current"):
        raise TutorPlanError(
            "TUTOR_PLAN_REPARSE_REQUIRED",
            "该作业由旧版解析器生成且缺少可重放的原文，请重新提交作业要求后再拆解步骤",
        )
    try:
        max_steps = int(get_setting("tutor.max_steps", 10) or 10)
    except (TypeError, ValueError):
        max_steps = 10
    actions = select_actions(assignment, max_steps)
    web_enabled = bool(assignment.get("web_search_enabled"))
    expand_enabled = web_enabled and bool(assignment.get("kb_expand_enabled"))
    web_max = _web_max_results()

    warnings: list[str] = []
    if len(actions) > max(1, min(50, max_steps)):
        warnings.append(
            f"核心要求共 {len(actions)} 项，超过细化预算 {max_steps}；"
            "为保证要求不被截断，已全部保留为核心步骤"
        )
    steps: list[dict] = []
    web_rows: list[dict] = []
    for seq, action in enumerate(actions, start=1):
        points = _search_points(action, allow_empty_index=web_enabled)
        web_sources: list[dict] = []
        if not points and web_enabled:
            try:
                results = _web_search_results(action, web_max)
            except TutorPlanError as exc:
                warnings.append(f"步骤 {seq}：{exc.code} {exc.detail}")
                results = []
            except Exception as exc:  # noqa: BLE001
                warnings.append(
                    f"步骤 {seq}：TUTOR_PLAN_WEB_SEARCH_FAILED {type(exc).__name__}: {exc}"
                )
                results = []
            if results:
                rows, web_points = _attach_web_sources(action, results, expand_enabled, warnings)
                points = web_points
                web_sources = [_public_web_source(row) for row in rows]
                for row in rows:
                    web_rows.append({**row, "step_seq": seq, "query": action})
        covered = bool(points) or bool(web_sources)
        steps.append(
            {
                "seq": seq,
                "action": action,
                "deliverable": f"完成「{_short(action, 60)}」的书面结果",
                "status": "pending",
                "knowledge_points": points,
                "covered": covered,
                "web_sources": web_sources,
            }
        )

    store.replace_steps(aid, steps)
    store.replace_web_sources(aid, web_rows)
    public_steps = [
        {
            "seq": s["seq"],
            "action": s["action"],
            "deliverable": s["deliverable"],
            "knowledge_points": s["knowledge_points"],
            "covered": s["covered"],
            "web_sources": s["web_sources"],
        }
        for s in steps
    ]
    missing = [s["seq"] for s in steps if not s["covered"]]
    completeness = requirement_coverage(assignment, steps)
    return {
        "steps": public_steps,
        # 兼容字段：表示每个步骤是否检索到知识出处，不代表作业要求完成度。
        "coverage": {
            "covered": len(steps) - len(missing),
            "total": len(steps),
            "missing": missing,
        },
        # 新增：核心任务要求是否全部被步骤承接（不使用检索命中数充当分母）。
        "requirement_coverage": completeness,
        "warnings": warnings,
    }
