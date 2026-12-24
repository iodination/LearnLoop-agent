from datetime import timedelta, timezone

from core.host import DomainError, db, get_setting, new_id, resolve_tool, utcnow
from sqlalchemy.exc import IntegrityError

from .models import ReviewItem


def timestamp(value):
    return value.replace(tzinfo=timezone.utc).isoformat() if value else None


def describe(row):
    return {
        "id": row.id, "item_id": row.item_id, "ease": row.ease,
        "interval_days": row.interval_days, "due_at": timestamp(row.due_at),
        "last_reviewed_at": timestamp(row.last_reviewed_at), "remembered": row.remembered,
        "lapses": row.lapses,
    }


def read_item(item_id):
    tool = resolve_tool("kb_store_get_item")
    if tool is None:
        raise DomainError("REVIEW_DB_FAILED", "知识库条目读取工具未就绪")
    result = tool.run(None, item_id=item_id)
    if result.ok:
        return result.data
    if result.error_code == "KB_STORE_NOT_FOUND":
        raise DomainError("REVIEW_ITEM_NOT_FOUND")
    raise DomainError("REVIEW_DB_FAILED", "无法读取知识条目")


def add(item_id):
    if not isinstance(item_id, str) or not item_id.strip():
        raise DomainError("BAD_PARAMS", "请选择知识条目")
    item = read_item(item_id.strip())
    key = item["id"]
    existing = ReviewItem.query.filter_by(item_id=key).first()
    if existing is None:
        existing = ReviewItem(id=new_id(), item_id=key, due_at=utcnow(),
                              interval_days=get_setting("review.interval_start", 1))
        db.session.add(existing)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            existing = ReviewItem.query.filter_by(item_id=key).first()
            if existing is None:
                raise
    return describe(existing)


def list_items(view="due", limit=200, offset=0):
    if view not in ("due", "all", "history"):
        raise DomainError("BAD_PARAMS", "view 须为 due、all 或 history")
    if type(limit) is not int or not 1 <= limit <= 200 or type(offset) is not int or offset < 0:
        raise DomainError("BAD_PARAMS", "limit 须在 1–200，offset 须为非负整数")
    query = ReviewItem.query
    if view == "due":
        now = utcnow()
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        reviewed_today = query.filter(ReviewItem.last_reviewed_at >= start).count()
        remaining = max(0, get_setting("review.daily_limit", 20) - reviewed_today)
        limit = min(limit, max(0, remaining - offset))
        query = query.filter(ReviewItem.due_at <= now)
    if view == "history":
        query = query.filter(ReviewItem.last_reviewed_at.is_not(None))
        query = query.order_by(ReviewItem.last_reviewed_at.desc(), ReviewItem.id)
    else:
        query = query.order_by(ReviewItem.due_at, ReviewItem.id)
    total = query.count()
    if view == "due":
        total = min(total, remaining)
    return {"items": [describe(row) for row in query.offset(offset).limit(limit)], "total": total}


def mark(review_item_id, remembered):
    if not isinstance(review_item_id, str) or type(remembered) is not bool:
        raise DomainError("BAD_PARAMS", "请指定复习项和布尔型 remembered")
    row = db.session.get(ReviewItem, review_item_id)
    if row is None:
        raise DomainError("REVIEW_ITEM_NOT_FOUND")
    now = utcnow()
    if row.due_at > now:
        return describe(row)
    ease = round(min(3.0, row.ease + 0.1) if remembered else max(1.3, row.ease - 0.2), 2)
    interval = get_setting("review.interval_start", 1)
    if remembered and row.last_reviewed_at is not None:
        interval = min(3650, max(row.interval_days + 1, round(row.interval_days * row.ease)))
    ReviewItem.query.filter_by(id=row.id, due_at=row.due_at).update({
        "ease": ease, "interval_days": interval, "due_at": now + timedelta(days=interval),
        "lapses": row.lapses + int(not remembered), "last_reviewed_at": now, "remembered": remembered,
    }, synchronize_session=False)
    db.session.commit()
    return describe(row)
