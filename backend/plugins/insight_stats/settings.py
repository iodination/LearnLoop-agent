from core.host import SettingsContribution, SettingsGroup

SETTINGS = SettingsContribution(
    group=SettingsGroup(key="insight", label="学习看板", order=840),
    fields={
        "insight.window_days": {"type": int, "min": 1, "max": 90, "label": "默认统计天数"},
    },
    defaults={"insight.window_days": 7},
)
