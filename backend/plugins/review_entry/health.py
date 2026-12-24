from core.host import HealthItem, resolve_tool


def _check():
    required = ("review_due", "review_mark", "kb_search", "kb_store_get_item")
    missing = [name for name in required if resolve_tool(name) is None]
    if missing:
        return False, "缺少工具 " + "、".join(missing)
    if resolve_tool("tutor_expose_weakpoints") is None:
        return True, "复习调度可用，作业辅导依赖未就绪"
    return True, "复习调度与薄弱点工具已就绪"


ITEMS = [HealthItem(name="review_entry_ready", check=_check, order=66)]
