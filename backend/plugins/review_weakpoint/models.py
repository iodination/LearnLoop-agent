from core.host import db


class Weakpoint(db.Model):
    __tablename__ = "plg_review_weakpoint"

    id = db.Column(db.String(26), primary_key=True)
    topic = db.Column(db.Text, nullable=False)
    severity = db.Column(db.Float, nullable=False)
    source = db.Column(db.String(40), nullable=False)
    ref = db.Column(db.Text, nullable=False)
    card_id = db.Column(db.String(26))
    updated_at = db.Column(db.String(40), nullable=False)


MODELS = [Weakpoint]
