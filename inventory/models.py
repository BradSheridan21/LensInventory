from flask_sqlalchemy import SQLAlchemy
from datetime import datetime, timedelta, date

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
    reorder_point = db.Column(db.Integer, nullable=False, default=5)
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    last_updated = db.Column(db.DateTime, nullable=True, onupdate=datetime.utcnow)

    # Rx / cylinder fields (nullable for backwards compatibility)
    cyl_power = db.Column(db.Float, nullable=True)          # max cyl this blank handles, e.g. -2.00
    add_power = db.Column(db.Float, nullable=True)          # add power for multifocals, None = SV
    lens_type = db.Column(db.String(20), default='single_vision')  # single_vision / bifocal / progressive
    coating = db.Column(db.String(50), nullable=True)       # AR, UV, photochromic, polarized
    tint = db.Column(db.String(30), nullable=True)

    # Supplier FK (nullable — existing records unaffected)
    supplier_id = db.Column(db.Integer, db.ForeignKey('suppliers.id'), nullable=True)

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
            "power_range_display": self.power_range_display,
            "drawer_location": self.drawer_location,
            "quantity": self.quantity,
            "reorder_point": self.reorder_point,
            "is_low_stock": self.is_low_stock,
            "urgency": self.urgency,
            "date_added": self.date_added.isoformat(),
            "cyl_power": self.cyl_power,
            "add_power": self.add_power,
            "lens_type": self.lens_type or "single_vision",
            "coating": self.coating,
            "tint": self.tint,
        }

    @property
    def is_low_stock(self):
        return self.quantity <= self.reorder_point

    @property
    def power_range_display(self):
        return f"{self.power_min:+.2f} to {self.power_max:+.2f}"

    @property
    def center_power(self):
        return (self.power_min + self.power_max) / 2.0

    @property
    def days_of_stock_remaining(self):
        cutoff = datetime.utcnow() - timedelta(days=30)
        total_consumed = db.session.query(
            db.func.sum(StockTransaction.delta)
        ).filter(
            StockTransaction.lens_id == self.id,
            StockTransaction.created_at >= cutoff,
            StockTransaction.delta < 0,
        ).scalar() or 0
        total_consumed = abs(total_consumed)
        daily_rate = total_consumed / 30
        if daily_rate > 0:
            return int(self.quantity / daily_rate)
        return None

    @property
    def urgency(self):
        days = self.days_of_stock_remaining
        if self.quantity == 0:
            return "critical"
        if days is not None and days <= 7:
            return "critical"
        if self.quantity <= self.reorder_point and (days is None or days <= 14):
            return "warning"
        return "watch"

    @property
    def health_score(self):
        """
        0-100 score combining: stock level, velocity, age, and predictability.
        100 = perfect health, 0 = critical failure
        """
        score = 100

        # Factor 1: Stock Level vs Reorder Point (40 points max)
        if self.quantity == 0:
            score -= 40
        elif self.quantity <= self.reorder_point:
            ratio = self.quantity / max(self.reorder_point, 1)
            score -= int((1 - ratio) * 30)

        # Factor 2: Days of Stock Remaining (35 points max)
        days = self.days_of_stock_remaining
        if days is not None:
            if days == 0:
                score -= 35
            elif days <= 3:
                score -= 30
            elif days <= 7:
                score -= 20
            elif days <= 14:
                score -= 10
            elif days <= 30:
                score -= 5
        else:
            # No usage data - neutral, slight penalty for unknown
            score -= 5

        # Factor 3: Last Activity (25 points max)
        # If no transactions in 60 days, might be dead stock
        sixty_days_ago = datetime.utcnow() - timedelta(days=60)
        recent_txn = StockTransaction.query.filter(
            StockTransaction.lens_id == self.id,
            StockTransaction.created_at >= sixty_days_ago
        ).first()
        if not recent_txn:
            score -= 15  # stale/dead stock

        return max(0, min(100, score))

    @property
    def health_grade(self):
        score = self.health_score
        if score >= 85:
            return ('A', 'success', 'green')
        if score >= 70:
            return ('B', 'info', 'blue')
        if score >= 50:
            return ('C', 'warning', 'yellow')
        if score >= 30:
            return ('D', 'orange', 'orange')
        return ('F', 'danger', 'red')


class StockTransaction(db.Model):
    __tablename__ = "stock_transactions"

    id = db.Column(db.Integer, primary_key=True)
    lens_id = db.Column(db.Integer, db.ForeignKey("lens_blanks.id"), nullable=False)
    delta = db.Column(db.Integer, nullable=False)           # positive=added, negative=removed
    quantity_after = db.Column(db.Integer, nullable=False)  # snapshot of qty after this transaction
    transaction_type = db.Column(db.String(20), nullable=False)  # "receive", "adjustment", "manual", "job_pull"
    note = db.Column(db.String(200), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    lens = db.relationship(
        "LensBlank",
        backref=db.backref(
            "transactions",
            lazy="dynamic",
            order_by="StockTransaction.created_at.desc()",
        ),
    )

    def to_dict(self):
        return {
            "id": self.id,
            "lens_id": self.lens_id,
            "delta": self.delta,
            "quantity_after": self.quantity_after,
            "transaction_type": self.transaction_type,
            "note": self.note,
            "created_at": self.created_at.strftime("%Y-%m-%d %H:%M"),
        }


class RxJob(db.Model):
    __tablename__ = "rx_jobs"

    id = db.Column(db.Integer, primary_key=True)
    job_number = db.Column(db.String(20), unique=True, nullable=False)
    patient_name = db.Column(db.String(100), nullable=True)
    patient_ref = db.Column(db.String(50), nullable=True)

    # Right eye (OD)
    od_sphere = db.Column(db.Float, nullable=True)
    od_cylinder = db.Column(db.Float, nullable=True)
    od_axis = db.Column(db.Integer, nullable=True)
    od_add = db.Column(db.Float, nullable=True)

    # Left eye (OS)
    os_sphere = db.Column(db.Float, nullable=True)
    os_cylinder = db.Column(db.Float, nullable=True)
    os_axis = db.Column(db.Integer, nullable=True)
    os_add = db.Column(db.Float, nullable=True)

    # Frame info
    frame_pd = db.Column(db.Float, nullable=True)
    frame_size = db.Column(db.String(20), nullable=True)

    # Status workflow
    status = db.Column(db.String(20), default='pending')
    priority = db.Column(db.String(10), default='normal')

    # Matched blanks
    od_blank_id = db.Column(db.Integer, db.ForeignKey('lens_blanks.id'), nullable=True)
    os_blank_id = db.Column(db.Integer, db.ForeignKey('lens_blanks.id'), nullable=True)

    notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, onupdate=datetime.utcnow)
    completed_at = db.Column(db.DateTime, nullable=True)

    # Relationships
    od_blank = db.relationship('LensBlank', foreign_keys=[od_blank_id])
    os_blank = db.relationship('LensBlank', foreign_keys=[os_blank_id])

    @staticmethod
    def generate_job_number():
        """Format: JOB-YYYYMMDD-XXXX using sequential counter from DB."""
        today_prefix = f"JOB-{datetime.utcnow().strftime('%Y%m%d')}-"
        last = (
            RxJob.query
            .filter(RxJob.job_number.like(today_prefix + '%'))
            .order_by(RxJob.id.desc())
            .first()
        )
        if last:
            try:
                seq = int(last.job_number.split('-')[-1]) + 1
            except (ValueError, IndexError):
                seq = 1
        else:
            seq = 1
        return f"{today_prefix}{seq:04d}"

    @property
    def status_badge_class(self):
        return {
            'pending': 'warning',
            'matched': 'info',
            'pulled': 'primary',
            'surfacing': 'secondary',
            'complete': 'success',
            'on_hold': 'danger',
        }.get(self.status, 'secondary')

    @property
    def next_status(self):
        flow = {
            'pending': 'matched',
            'matched': 'pulled',
            'pulled': 'surfacing',
            'surfacing': 'complete',
        }
        return flow.get(self.status)

    @property
    def next_status_label(self):
        labels = {
            'pending': 'Mark Matched',
            'matched': 'Mark Pulled',
            'pulled': 'Mark Surfacing',
            'surfacing': 'Mark Complete',
        }
        return labels.get(self.status)

    def od_rx_display(self):
        parts = []
        if self.od_sphere is not None:
            parts.append(f"{self.od_sphere:+.2f}")
        if self.od_cylinder is not None:
            parts.append(f"{self.od_cylinder:+.2f}")
        if self.od_axis is not None:
            parts.append(f"x{self.od_axis:03d}")
        if self.od_add is not None:
            parts.append(f"Add {self.od_add:+.2f}")
        return "  ".join(parts) if parts else "—"

    def os_rx_display(self):
        parts = []
        if self.os_sphere is not None:
            parts.append(f"{self.os_sphere:+.2f}")
        if self.os_cylinder is not None:
            parts.append(f"{self.os_cylinder:+.2f}")
        if self.os_axis is not None:
            parts.append(f"x{self.os_axis:03d}")
        if self.os_add is not None:
            parts.append(f"Add {self.os_add:+.2f}")
        return "  ".join(parts) if parts else "—"


# ── Procurement Models ─────────────────────────────────────────────────────────

class Supplier(db.Model):
    __tablename__ = 'suppliers'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    contact_name = db.Column(db.String(100), nullable=True)
    email = db.Column(db.String(100), nullable=True)
    phone = db.Column(db.String(30), nullable=True)
    website = db.Column(db.String(200), nullable=True)
    notes = db.Column(db.Text, nullable=True)
    avg_lead_days = db.Column(db.Integer, default=7)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Relationships
    lens_blanks = db.relationship('LensBlank', backref='supplier', lazy=True)
    purchase_orders = db.relationship('PurchaseOrder', backref='supplier', lazy=True)

    @property
    def active_po_count(self):
        return PurchaseOrder.query.filter_by(supplier_id=self.id, status='ordered').count()


class PurchaseOrder(db.Model):
    __tablename__ = 'purchase_orders'

    id = db.Column(db.Integer, primary_key=True)
    po_number = db.Column(db.String(30), unique=True, nullable=False)  # PO-20240115-0001
    supplier_id = db.Column(db.Integer, db.ForeignKey('suppliers.id'), nullable=False)
    status = db.Column(db.String(20), default='draft')  # draft, ordered, partial, received, cancelled
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    ordered_at = db.Column(db.DateTime, nullable=True)
    expected_at = db.Column(db.DateTime, nullable=True)
    received_at = db.Column(db.DateTime, nullable=True)
    notes = db.Column(db.Text, nullable=True)
    total_cost = db.Column(db.Float, nullable=True)

    items = db.relationship('POItem', backref='purchase_order', lazy=True, cascade='all,delete-orphan')

    @staticmethod
    def generate_po_number():
        """Format: PO-YYYYMMDD-XXXX using sequential counter from DB."""
        today_prefix = f"PO-{datetime.utcnow().strftime('%Y%m%d')}-"
        last = (
            PurchaseOrder.query
            .filter(PurchaseOrder.po_number.like(today_prefix + '%'))
            .order_by(PurchaseOrder.id.desc())
            .first()
        )
        if last:
            try:
                seq = int(last.po_number.split('-')[-1]) + 1
            except (ValueError, IndexError):
                seq = 1
        else:
            seq = 1
        return f"{today_prefix}{seq:04d}"

    @property
    def total_items(self):
        return sum(item.quantity_ordered for item in self.items)

    @property
    def status_badge(self):
        return {
            'draft': 'secondary',
            'ordered': 'primary',
            'partial': 'warning',
            'received': 'success',
            'cancelled': 'danger',
        }.get(self.status, 'secondary')


class POItem(db.Model):
    __tablename__ = 'po_items'

    id = db.Column(db.Integer, primary_key=True)
    po_id = db.Column(db.Integer, db.ForeignKey('purchase_orders.id'), nullable=False)
    lens_id = db.Column(db.Integer, db.ForeignKey('lens_blanks.id'), nullable=False)
    quantity_ordered = db.Column(db.Integer, nullable=False)
    quantity_received = db.Column(db.Integer, default=0)
    unit_cost = db.Column(db.Float, nullable=True)

    lens = db.relationship('LensBlank')

    @property
    def is_fully_received(self):
        return self.quantity_received >= self.quantity_ordered

    @property
    def line_total(self):
        if self.unit_cost:
            return self.unit_cost * self.quantity_ordered
        return None


# ── Shift Log Models ────────────────────────────────────────────────────────────

class ShiftLog(db.Model):
    __tablename__ = 'shift_logs'

    id = db.Column(db.Integer, primary_key=True)
    shift_date = db.Column(db.Date, nullable=False, default=lambda: datetime.utcnow().date())
    shift_type = db.Column(db.String(10), default='day')   # 'day', 'night', 'swing'
    technician_name = db.Column(db.String(50), nullable=True)

    # Summary fields
    summary = db.Column(db.Text, nullable=True)
    jobs_completed = db.Column(db.Integer, default=0)
    jobs_started = db.Column(db.Integer, default=0)

    # Status flags
    has_issues = db.Column(db.Boolean, default=False)
    handoff_notes = db.Column(db.Text, nullable=True)

    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, onupdate=datetime.utcnow)

    entries = db.relationship(
        'ShiftEntry',
        backref='shift_log',
        lazy=True,
        cascade='all, delete-orphan',
        order_by='ShiftEntry.created_at',
    )

    @property
    def entry_count(self):
        return len(self.entries)

    @property
    def issue_count(self):
        return sum(1 for e in self.entries if e.entry_type == 'issue')


class ShiftEntry(db.Model):
    __tablename__ = 'shift_entries'

    id = db.Column(db.Integer, primary_key=True)
    shift_id = db.Column(db.Integer, db.ForeignKey('shift_logs.id'), nullable=False)
    lens_id = db.Column(db.Integer, db.ForeignKey('lens_blanks.id'), nullable=True)

    entry_type = db.Column(db.String(20), default='note')
    # Types: 'note', 'issue', 'reorder', 'received', 'quality', 'equipment', 'job_note'

    content = db.Column(db.Text, nullable=False)
    is_resolved = db.Column(db.Boolean, default=False)
    priority = db.Column(db.String(10), default='normal')  # 'urgent', 'normal', 'low'

    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    lens = db.relationship('LensBlank', backref='shift_entries', lazy=True)

    @property
    def entry_type_icon(self):
        return {
            'note':      'bi-journal-text',
            'issue':     'bi-exclamation-triangle-fill',
            'reorder':   'bi-box-seam',
            'received':  'bi-check-circle-fill',
            'quality':   'bi-shield-exclamation',
            'equipment': 'bi-tools',
            'job_note':  'bi-clipboard2-check',
        }.get(self.entry_type, 'bi-dot')

    @property
    def entry_type_color(self):
        return {
            'note':      'secondary',
            'issue':     'danger',
            'reorder':   'warning',
            'received':  'success',
            'quality':   'warning',
            'equipment': 'info',
            'job_note':  'primary',
        }.get(self.entry_type, 'secondary')


# ── Notification Center ──────────────────────────────────────────────────────────

class Notification(db.Model):
    __tablename__ = 'notifications'

    id = db.Column(db.Integer, primary_key=True)

    notification_type = db.Column(db.String(30), nullable=False)
    # Types: 'low_stock', 'out_of_stock', 'job_complete', 'job_pull',
    #        'stock_received', 'waste_logged', 'po_received', 'forecast_alert'

    title = db.Column(db.String(100), nullable=False)
    message = db.Column(db.String(300), nullable=False)

    # Optional link to related lens
    lens_id = db.Column(db.Integer, db.ForeignKey('lens_blanks.id'), nullable=True)

    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    lens = db.relationship('LensBlank', backref='notifications', lazy=True)

    @property
    def type_icon(self):
        return {
            'low_stock':      'bi-exclamation-triangle-fill',
            'out_of_stock':   'bi-x-octagon-fill',
            'job_complete':   'bi-check-circle-fill',
            'job_pull':       'bi-box-arrow-up',
            'stock_received': 'bi-box-seam-fill',
            'waste_logged':   'bi-slash-circle-fill',
            'po_received':    'bi-truck',
            'forecast_alert': 'bi-calendar-x',
        }.get(self.notification_type, 'bi-bell-fill')

    @property
    def type_color(self):
        return {
            'low_stock':      'warning',
            'out_of_stock':   'danger',
            'job_complete':   'success',
            'job_pull':       'primary',
            'stock_received': 'success',
            'waste_logged':   'danger',
            'po_received':    'info',
            'forecast_alert': 'warning',
        }.get(self.notification_type, 'secondary')

    @property
    def time_ago(self):
        delta = datetime.utcnow() - self.created_at
        total_secs = int(delta.total_seconds())
        if total_secs < 60:
            return "just now"
        elif total_secs < 3600:
            return f"{total_secs // 60}m ago"
        elif total_secs < 86400:
            return f"{total_secs // 3600}h ago"
        else:
            return f"{delta.days}d ago"

    def to_dict(self):
        return {
            'id': self.id,
            'notification_type': self.notification_type,
            'title': self.title,
            'message': self.message,
            'lens_id': self.lens_id,
            'is_read': self.is_read,
            'created_at': self.created_at.isoformat(),
            'time_ago': self.time_ago,
            'type_icon': self.type_icon,
            'type_color': self.type_color,
            'link': f'/history/{self.lens_id}' if self.lens_id else '#',
        }


# ── Waste / Loss Tracking ────────────────────────────────────────────────────────

class WasteRecord(db.Model):
    __tablename__ = 'waste_records'

    id = db.Column(db.Integer, primary_key=True)
    lens_id = db.Column(db.Integer, db.ForeignKey('lens_blanks.id'), nullable=False)
    quantity = db.Column(db.Integer, nullable=False, default=1)
    reason = db.Column(db.String(30), nullable=False)
    # reasons: 'broken', 'scratched', 'wrong_order', 'expired', 'contaminated', 'other'
    description = db.Column(db.String(200), nullable=True)
    technician = db.Column(db.String(50), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    lens = db.relationship('LensBlank', backref='waste_records')

    @property
    def reason_icon(self):
        return {
            'broken':      'bi-x-circle-fill',
            'scratched':   'bi-slash-circle',
            'wrong_order': 'bi-arrow-left-right',
            'expired':     'bi-clock-history',
            'contaminated':'bi-exclamation-octagon',
            'other':       'bi-question-circle',
        }.get(self.reason, 'bi-dash-circle')

    @property
    def reason_color(self):
        return {
            'broken':      'danger',
            'scratched':   'warning',
            'wrong_order': 'info',
            'expired':     'secondary',
            'contaminated':'danger',
            'other':       'secondary',
        }.get(self.reason, 'secondary')


# ── Gamification Models ──────────────────────────────────────────────────────────

class Technician(db.Model):
    __tablename__ = 'technicians'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50), unique=True, nullable=False)
    display_name = db.Column(db.String(50))
    avatar_emoji = db.Column(db.String(10), default='🧑‍🔬')
    xp = db.Column(db.Integer, default=0)
    level = db.Column(db.Integer, default=1)
    streak_days = db.Column(db.Integer, default=0)
    last_active_date = db.Column(db.Date)
    total_jobs_completed = db.Column(db.Integer, default=0)
    total_stock_received = db.Column(db.Integer, default=0)
    total_waste_logged = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    @property
    def xp_for_next_level(self):
        return self.level * 500

    @property
    def xp_progress_pct(self):
        xp_in_level = self.xp - sum(i * 500 for i in range(1, self.level))
        return min(100, int((xp_in_level / self.xp_for_next_level) * 100))

    @property
    def rank_title(self):
        titles = {
            1: 'Apprentice',
            2: 'Technician',
            3: 'Senior Tech',
            4: 'Lab Specialist',
            5: 'Expert',
            6: 'Master Optician',
            7: 'Lab Legend',
            8: 'Grand Master',
            9: 'Lab Deity',
            10: 'THE OPTIC',
        }
        return titles.get(min(self.level, 10), 'THE OPTIC')

    def to_dict(self):
        return {
            'id': self.id,
            'name': self.name,
            'display_name': self.display_name or self.name,
            'avatar_emoji': self.avatar_emoji or '🧑‍🔬',
            'xp': self.xp,
            'level': self.level,
            'xp_for_next_level': self.xp_for_next_level,
            'xp_progress_pct': self.xp_progress_pct,
            'rank_title': self.rank_title,
            'streak_days': self.streak_days,
            'total_jobs_completed': self.total_jobs_completed,
            'total_stock_received': self.total_stock_received,
            'total_waste_logged': self.total_waste_logged,
            'achievements': [a.to_dict() for a in self.achievements],
        }


class Achievement(db.Model):
    __tablename__ = 'achievements'

    id = db.Column(db.Integer, primary_key=True)
    technician_id = db.Column(db.Integer, db.ForeignKey('technicians.id'))
    achievement_key = db.Column(db.String(50))
    achievement_name = db.Column(db.String(100))
    achievement_desc = db.Column(db.String(200))
    achievement_emoji = db.Column(db.String(10))
    xp_awarded = db.Column(db.Integer, default=0)
    earned_at = db.Column(db.DateTime, default=datetime.utcnow)

    technician = db.relationship('Technician', backref='achievements')

    def to_dict(self):
        return {
            'id': self.id,
            'achievement_key': self.achievement_key,
            'achievement_name': self.achievement_name,
            'achievement_desc': self.achievement_desc,
            'achievement_emoji': self.achievement_emoji,
            'xp_awarded': self.xp_awarded,
            'earned_at': self.earned_at.isoformat(),
        }
