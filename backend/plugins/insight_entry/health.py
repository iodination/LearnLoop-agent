from core.host import HealthItem, resolve_tool


def _check():
    if resolve_tool("insight_stats") is None:
        return False, "学习统计工具未就绪"
    return True, "学习统计工具已就绪"


ITEMS = [HealthItem(name="insight_entry_ready", check=_check, order=68)]
