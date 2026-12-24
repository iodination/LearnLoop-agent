from core.host import db


class ReviewItem(db.Model):
    __tablename__ = "plg_review_item"

    id = db.Column(db.String(26), primary_key=True)
    item_id = db.Column(db.String(26), unique=True, nullable=False)
    ease = db.Column(db.Float, nullable=False, default=2.5)
    interval_days = db.Column(db.Integer, nullable=False)
    due_at = db.Column(db.DateTime, nullable=False, index=True)
    lapses = db.Column(db.Integer, nullable=False, default=0)
    last_reviewed_at = db.Column(db.DateTime, index=True)
    remembered = db.Column(db.Boolean)


MODELS = [ReviewItem]
