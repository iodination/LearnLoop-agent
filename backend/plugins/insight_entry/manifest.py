MANIFEST = {
    "id": "insight.entry",
    "version": "0.1.0",
    "title": "学习看板",
    "owner": "W6",
    "domain": "insight",
    "group": "insight",
    "order": 280,
    "frontend": "insight_entry",
    "frontend_entry": True,
    "requires": ["insight.stats"],
    "entries": {"api": "api.py:bp", "health": "health.py:ITEMS"},
}
