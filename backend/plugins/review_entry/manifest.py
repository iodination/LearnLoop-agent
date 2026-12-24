MANIFEST = {
    "id": "review.entry",
    "version": "0.1.0",
    "title": "复习",
    "owner": "W5",
    "domain": "review",
    "group": "review",
    "requires": ['review.schedule', 'review.weakpoint'],
    "frontend": "review_entry",
    "frontend_entry": True,
    "order": 260,
    "entries": {
        "api": "api.py:bp",
        "health": "health.py:ITEMS",
    },
}
