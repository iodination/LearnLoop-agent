from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from core.host import get_task, list_tasks, list_turns, utcnow

DEFAULT_LIMIT = 200
MAX_LIMIT = 1000
TERMINAL_STATES = {"SUCCEEDED", "PARTIAL", "FAILED", "ABORTED"}


def _as_utc(value):
    when = datetime.fromisoformat(value)
    return when.astimezone(timezone.utc).replace(tzinfo=None) if when.tzinfo else when


def _mean(total, count):
    return round(total / count, 2) if count else 0


def aggregate(days, limit):
    # Host 的列表按创建时间降序。应用样本上限后再筛选时间窗口。
    now = utcnow()
    since = (now - timedelta(days=days)).replace(microsecond=0)
    by_state, by_type, failures = Counter(), Counter(), Counter()
    calls, failed_calls, tool_ms = Counter(), Counter(), defaultdict(int)
    recent = []
    duration_ms = 0
    durations = 0
    for row in list_tasks(limit=limit):
        created = row["created_at"]
        if not created or not since <= _as_utc(created) <= now:
            continue
        task = get_task(row["id"])
        if task is None:
            continue
        state, task_type = task["state"], task["type"]
        by_state[state] += 1
        by_type[task_type] += 1
        if len(recent) < 10:
            recent.append({"id": task["id"], "type": task_type, "state": state, "created_at": created})
        if state == "FAILED":
            failures[task.get("error_code") or "UNKNOWN"] += 1
        started, finished = task.get("started_at"), task.get("finished_at")
        if state in TERMINAL_STATES and started and finished:
            elapsed = _as_utc(finished) - _as_utc(started)
            if elapsed >= timedelta(0):
                duration_ms += elapsed.total_seconds() * 1000
                durations += 1
        for turn in list_turns(task["id"]):
            tool = turn["tool"]
            if not tool or turn["outcome"] == "skipped":
                continue
            calls[tool] += 1
            failed_calls[tool] += int(turn["outcome"] == "failed")
            tool_ms[tool] += max(0, turn["duration_ms"] or 0)
    completed = sum(by_state[state] for state in TERMINAL_STATES)
    return {
        "window_days": days,
        "tasks": {
            "total": by_state.total(), "by_state": dict(by_state), "by_type": dict(by_type),
            "success_rate": round(by_state["SUCCEEDED"] / completed, 4) if completed else 0,
            "avg_duration_ms": _mean(duration_ms, durations),
        },
        "failures": [{"code": code, "count": count} for code, count in sorted(
            failures.items(), key=lambda pair: (-pair[1], pair[0])
        )],
        "tools": [{"name": name, "calls": calls[name], "failed": failed_calls[name],
                   "avg_ms": _mean(tool_ms[name], calls[name])}
                  for name in sorted(calls, key=lambda name: (-calls[name], name))],
        "recent_tasks": recent,
    }
