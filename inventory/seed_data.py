"""Seed the database with ~50 realistic lens blanks."""
from app import app
from models import db, LensBlank
from datetime import datetime, timedelta
import random

SEED_LENSES = [
    # CR-39 — drawers A1–A4 (plano/low minus)
    dict(material="CR-39",      base_curve=6.00, diameter=70.0, power_min=-2.00, power_max=+2.00, drawer_location="A1", quantity=24),
    dict(material="CR-39",      base_curve=6.00, diameter=70.0, power_min=-4.00, power_max=-2.25, drawer_location="A2", quantity=18),
    dict(material="CR-39",      base_curve=4.00, diameter=65.0, power_min=-6.00, power_max=-4.25, drawer_location="A3", quantity=12),
    dict(material="CR-39",      base_curve=4.00, diameter=65.0, power_min=-8.00, power_max=-6.25, drawer_location="A4", quantity=8),
    dict(material="CR-39",      base_curve=8.00, diameter=70.0, power_min=+0.25, power_max=+3.00, drawer_location="A5", quantity=15),
    dict(material="CR-39",      base_curve=8.00, diameter=70.0, power_min=+3.25, power_max=+6.00, drawer_location="A6", quantity=10),

    # Polycarbonate — drawers B1–B4
    dict(material="Polycarbonate", base_curve=6.00, diameter=70.0, power_min=-2.00, power_max=+2.00, drawer_location="B1", quantity=20),
    dict(material="Polycarbonate", base_curve=6.00, diameter=70.0, power_min=-4.00, power_max=-2.25, drawer_location="B2", quantity=16),
    dict(material="Polycarbonate", base_curve=4.00, diameter=65.0, power_min=-6.00, power_max=-4.25, drawer_location="B3", quantity=9),
    dict(material="Polycarbonate", base_curve=4.00, diameter=65.0, power_min=-8.00, power_max=-6.25, drawer_location="B4", quantity=5),
    dict(material="Polycarbonate", base_curve=8.00, diameter=70.0, power_min=+0.25, power_max=+3.00, drawer_location="B5", quantity=14),
    dict(material="Polycarbonate", base_curve=8.00, diameter=70.0, power_min=+3.25, power_max=+6.00, drawer_location="B6", quantity=7),
    dict(material="Polycarbonate", base_curve=6.00, diameter=75.0, power_min=-2.00, power_max=+2.00, drawer_location="B7", quantity=11),
    dict(material="Polycarbonate", base_curve=4.25, diameter=65.0, power_min=-10.00, power_max=-8.25, drawer_location="B8", quantity=3),

    # Trivex — drawers C1–C4
    dict(material="Trivex",     base_curve=6.00, diameter=70.0, power_min=-2.00, power_max=+2.00, drawer_location="C1", quantity=18),
    dict(material="Trivex",     base_curve=6.00, diameter=70.0, power_min=-4.00, power_max=-2.25, drawer_location="C2", quantity=13),
    dict(material="Trivex",     base_curve=4.00, diameter=65.0, power_min=-6.00, power_max=-4.25, drawer_location="C3", quantity=6),
    dict(material="Trivex",     base_curve=4.00, diameter=65.0, power_min=-8.00, power_max=-6.25, drawer_location="C4", quantity=4),
    dict(material="Trivex",     base_curve=8.00, diameter=70.0, power_min=+0.25, power_max=+3.00, drawer_location="C5", quantity=10),
    dict(material="Trivex",     base_curve=8.00, diameter=70.0, power_min=+3.25, power_max=+6.00, drawer_location="C6", quantity=5),
    dict(material="Trivex",     base_curve=6.25, diameter=73.0, power_min=-2.00, power_max=+2.00, drawer_location="C7", quantity=8),

    # Hi-Index 1.60 — drawers D1–D4
    dict(material="Hi-Index 1.60", base_curve=6.00, diameter=70.0, power_min=-4.00, power_max=+2.00, drawer_location="D1", quantity=14),
    dict(material="Hi-Index 1.60", base_curve=4.00, diameter=65.0, power_min=-6.00, power_max=-4.25, drawer_location="D2", quantity=10),
    dict(material="Hi-Index 1.60", base_curve=3.00, diameter=65.0, power_min=-10.00, power_max=-6.25, drawer_location="D3", quantity=7),
    dict(material="Hi-Index 1.60", base_curve=8.00, diameter=70.0, power_min=+2.25, power_max=+6.00, drawer_location="D4", quantity=6),
    dict(material="Hi-Index 1.60", base_curve=2.00, diameter=60.0, power_min=-14.00, power_max=-10.25, drawer_location="D5", quantity=3),
    dict(material="Hi-Index 1.60", base_curve=8.50, diameter=72.0, power_min=+6.25, power_max=+10.00, drawer_location="D6", quantity=2),

    # Hi-Index 1.67 — drawers E1–E4
    dict(material="Hi-Index 1.67", base_curve=6.00, diameter=70.0, power_min=-4.00, power_max=+2.00, drawer_location="E1", quantity=12),
    dict(material="Hi-Index 1.67", base_curve=4.00, diameter=65.0, power_min=-8.00, power_max=-4.25, drawer_location="E2", quantity=8),
    dict(material="Hi-Index 1.67", base_curve=2.50, diameter=65.0, power_min=-14.00, power_max=-8.25, drawer_location="E3", quantity=5),
    dict(material="Hi-Index 1.67", base_curve=8.00, diameter=70.0, power_min=+2.25, power_max=+8.00, drawer_location="E4", quantity=4),
    dict(material="Hi-Index 1.67", base_curve=1.50, diameter=60.0, power_min=-20.00, power_max=-14.25, drawer_location="E5", quantity=2),

    # Hi-Index 1.74 — drawers A7–A8
    dict(material="Hi-Index 1.74", base_curve=4.00, diameter=65.0, power_min=-8.00, power_max=-4.00, drawer_location="A7", quantity=6),
    dict(material="Hi-Index 1.74", base_curve=2.00, diameter=60.0, power_min=-14.00, power_max=-8.25, drawer_location="A8", quantity=3),

    # CR-39 add-on SKUs (bifocal/misc base curves)
    dict(material="CR-39",      base_curve=5.25, diameter=70.0, power_min=-3.00, power_max=+1.00, drawer_location="A9",  quantity=9),
    dict(material="CR-39",      base_curve=7.50, diameter=72.0, power_min=+1.00, power_max=+4.00, drawer_location="A10", quantity=11),
    dict(material="CR-39",      base_curve=3.25, diameter=65.0, power_min=-7.00, power_max=-3.25, drawer_location="B9",  quantity=7),

    # Polycarbonate high-power
    dict(material="Polycarbonate", base_curve=3.00, diameter=65.0, power_min=-10.00, power_max=-8.25, drawer_location="B10", quantity=4),
    dict(material="Polycarbonate", base_curve=9.00, diameter=70.0, power_min=+6.25, power_max=+10.00, drawer_location="C8",  quantity=3),

    # Trivex high-power
    dict(material="Trivex",     base_curve=2.50, diameter=65.0, power_min=-12.00, power_max=-8.25, drawer_location="C9",  quantity=2),
    dict(material="Trivex",     base_curve=9.00, diameter=70.0, power_min=+6.25, power_max=+10.00, drawer_location="C10", quantity=1),

    # Mixed large-diameter (sports/wrap)
    dict(material="Polycarbonate", base_curve=8.75, diameter=80.0, power_min=-4.00, power_max=+2.00, drawer_location="D7", quantity=6),
    dict(material="Trivex",     base_curve=8.75, diameter=80.0, power_min=-4.00, power_max=+2.00, drawer_location="D8", quantity=4),

    # Near-zero / plano stock
    dict(material="CR-39",      base_curve=6.00, diameter=65.0, power_min= 0.00, power_max=+0.25, drawer_location="D9",  quantity=30),
    dict(material="Polycarbonate", base_curve=6.00, diameter=65.0, power_min=0.00, power_max=+0.25, drawer_location="D10", quantity=25),

    # Low-stock examples (for demo)
    dict(material="Hi-Index 1.74", base_curve=1.00, diameter=60.0, power_min=-20.00, power_max=-14.25, drawer_location="E6", quantity=1),
    dict(material="CR-39",      base_curve=9.50, diameter=72.0, power_min=+10.25, power_max=+14.00, drawer_location="E7", quantity=2),
    dict(material="Hi-Index 1.67", base_curve=0.50, diameter=60.0, power_min=-25.00, power_max=-20.25, drawer_location="E8", quantity=0),
]


def seed():
    with app.app_context():
        existing = LensBlank.query.count()
        if existing > 0:
            print(f"Database already has {existing} records. Skipping seed.")
            return

        base_date = datetime(2024, 1, 15)
        for i, data in enumerate(SEED_LENSES):
            data["date_added"] = base_date + timedelta(days=random.randint(0, 365))
            db.session.add(LensBlank(**data))

        db.session.commit()
        print(f"Seeded {len(SEED_LENSES)} lens blanks.")


if __name__ == "__main__":
    seed()
