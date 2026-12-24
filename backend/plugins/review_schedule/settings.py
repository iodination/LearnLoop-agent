from core.host import SettingsContribution, SettingsGroup

SETTINGS = SettingsContribution(
    group=SettingsGroup(key="review", label="复习", order=830),
    fields={
        "review.daily_limit": {"type": int, "min": 1, "max": 200, "label": "每日复习上限"},
        "review.interval_start": {"type": int, "min": 1, "max": 3650, "label": "首次复习间隔（天）"},
    },
    defaults={"review.daily_limit": 20, "review.interval_start": 1},
)
