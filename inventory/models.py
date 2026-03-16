from flask_sqlalchemy import SQLAlchemy
from datetime import datetime

db = SQLAlchemy()


class LensBlank(db.Model):
    __tablename__ = "lens_blanks"

    id = db.Column(db.Integer, primary_key=True)
    material = db.Column(db.String(50), nullable=False)
    base_curve = db.Column(db.Float, nullable=False)
    diameter = db.Column(db.Float, nullable=False)
    power_min = db.Column(db.Float, nullable=False)
    power_max = db.Column(db.Float, nullable=False)
    drawer_location = db.Column(db.String(10), nullable=False)
    quantity = db.Column(db.Integer, nullable=False, default=0)
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return (
            f"<LensBlank {self.material} BC{self.base_curve} "
            f"D{self.diameter} ({self.power_min}/{self.power_max})>"
        )

    def to_dict(self):
        return {
            "id": self.id,
            "material": self.material,
            "base_curve": self.base_curve,
            "diameter": self.diameter,
            "power_min": self.power_min,
            "power_max": self.power_max,
            "drawer_location": self.drawer_location,
            "quantity": self.quantity,
            "date_added": self.date_added.isoformat(),
        }

    @property
    def is_low_stock(self):
        return self.quantity <= 5

    @property
    def power_range_display(self):
        return f"{self.power_min:+.2f} to {self.power_max:+.2f}"
