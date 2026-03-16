import os
import re
import csv
import io
import base64
import uuid
import time
from collections import defaultdict, deque, Counter
from flask import Flask, render_template, request, redirect, url_for, flash, jsonify, Response, session
from flask_socketio import SocketIO, emit
from models import db, LensBlank, StockTransaction, RxJob, Supplier, PurchaseOrder, POItem, ShiftLog, ShiftEntry, WasteRecord, Notification, Technician, Achievement
from datetime import datetime, date, timedelta
from sqlalchemy import func

# ── Optional qrcode import (graceful degradation) ──────────────────────────────
try:
    import qrcode
    from PIL import Image as _PILImage  # noqa: F401 — confirms Pillow is present
    QRCODE_AVAILABLE = True
except ImportError:
    QRCODE_AVAILABLE = False


def generate_qr_code(data, size=150):
    """Generate QR code and return as base64 PNG string. Returns None if library missing."""
    if not QRCODE_AVAILABLE:
        return None
    qr = qrcode.QRCode(version=1, box_size=4, border=2)
    qr.add_data(data)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buffer = io.BytesIO()
    img.save(buffer, format='PNG')
    buffer.seek(0)
    return base64.b64encode(buffer.getvalue()).decode('utf-8')

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-secret-lens-2024")
app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get(
    "DATABASE_URL", "sqlite:///lens_inventory.db"
)
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db.init_app(app)

# ── SocketIO ────────────────────────────────────────────────────────────────────
socketio = SocketIO(app, async_mode='threading', cors_allowed_origins='*')

# In-memory ring buffer — last 50 live events (survives page reloads, lost on restart)
live_events = deque(maxlen=50)

# In-memory presence store — tracks currently connected technicians
connected_peers = {}  # session_id -> peer data dict


def emit_live_event(event_type, message, details=None, level='info'):
    """Emit a live event to all connected clients and store in the ring buffer."""
    event = {
        'id': str(uuid.uuid4())[:8],
        'type': event_type,
        'message': message,
        'details': details or {},
        'level': level,       # info | success | warning | danger
        'timestamp': datetime.utcnow().strftime('%H:%M:%S'),
        'ts': datetime.utcnow().isoformat(),
    }
    live_events.appendleft(event)
    try:
        socketio.emit('live_event', event, namespace='/')
    except Exception:
        pass
    return event


@socketio.on('connect')
def handle_connect():
    """Send current stats + last 50 events to a freshly-connected client."""
    try:
        with app.app_context():
            total_units = db.session.query(db.func.sum(LensBlank.quantity)).scalar() or 0
            low_stock_count = db.session.query(func.count()).filter(
                LensBlank.quantity <= LensBlank.reorder_point).scalar()
            jobs_active = RxJob.query.filter(
                RxJob.status.in_(['pending', 'matched', 'pulled', 'surfacing'])).count()
            today_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
            today_txns = StockTransaction.query.filter(
                StockTransaction.created_at >= today_start).count()
        stats = {
            'total_units': total_units,
            'low_stock_count': low_stock_count,
            'jobs_active': jobs_active,
            'today_txns': today_txns,
        }
        emit('stats_update', stats)
        emit('history', list(live_events))
    except Exception:
        pass


@socketio.on('request_stats')
def handle_request_stats():
    """Client requested a fresh stats snapshot."""
    try:
        with app.app_context():
            total_units = db.session.query(db.func.sum(LensBlank.quantity)).scalar() or 0
            low_stock_count = db.session.query(func.count()).filter(
                LensBlank.quantity <= LensBlank.reorder_point).scalar()
            jobs_active = RxJob.query.filter(
                RxJob.status.in_(['pending', 'matched', 'pulled', 'surfacing'])).count()
            today_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
            today_txns = StockTransaction.query.filter(
                StockTransaction.created_at >= today_start).count()
        emit('stats_update', {
            'total_units': total_units,
            'low_stock_count': low_stock_count,
            'jobs_active': jobs_active,
            'today_txns': today_txns,
        })
    except Exception:
        pass


# ── Presence System ─────────────────────────────────────────────────────────────

@socketio.on('presence')
def handle_presence(data):
    sid = request.sid

    peer_data = {
        'session_id': sid,
        'name': data.get('name', 'Anonymous')[:30],
        'color': data.get('color', '#888888'),
        'page': data.get('page', 'Unknown')[:50],
        'page_url': data.get('page_url', '/')[:100],
        'status': data.get('status', 'active'),
    }
    connected_peers[sid] = peer_data

    # Broadcast updated presence to all other clients
    emit('presence_update', peer_data, broadcast=True, include_self=False)

    # Send the full current peer list to the sender so they see who's already online
    emit('presence_list', connected_peers)


@socketio.on('cursor_move')
def handle_cursor_move(data):
    sid = request.sid
    emit('cursor_update', {
        'session_id': sid,
        'x': float(data.get('x', 0)),
        'y': float(data.get('y', 0)),
        'name': data.get('name', 'Anonymous')[:30],
        'color': data.get('color', '#888888'),
    }, broadcast=True, include_self=False)


@socketio.on('editing_lens')
def handle_editing_lens(data):
    sid = request.sid
    lens_id = str(data.get('lens_id', ''))

    # Check if anyone else is already editing this lens
    for other_sid, peer in connected_peers.items():
        if other_sid != sid and peer.get('editing_lens') == lens_id:
            emit('conflict_alert', {
                'name': peer.get('name', 'Someone'),
                'color': peer.get('color', '#888'),
                'lens_id': lens_id,
            })
            break

    # Mark this user as editing the lens
    if sid in connected_peers:
        connected_peers[sid]['editing_lens'] = lens_id


@socketio.on('activity')
def handle_activity(data):
    sid = request.sid
    peer = connected_peers.get(sid, {})

    emit('activity_toast', {
        'session_id': sid,
        'name': peer.get('name', 'Someone'),
        'color': peer.get('color', '#888'),
        'message': data.get('message', 'did something')[:100],
    }, broadcast=True, include_self=False)


@socketio.on('disconnect')
def handle_disconnect():
    sid = request.sid
    if sid in connected_peers:
        peer = connected_peers.pop(sid)
        peer['status'] = 'disconnected'
        emit('presence_update', peer, broadcast=True)


LOW_STOCK_THRESHOLD = 5


# ── Notification helper ─────────────────────────────────────────────────────────

def create_notification(notification_type, title, message, lens_id=None):
    """Create a new notification. Called from other routes. Caller must commit."""
    notif = Notification(
        notification_type=notification_type,
        title=title,
        message=message,
        lens_id=lens_id,
    )
    db.session.add(notif)
    return notif


def seed_initial_notifications():
    """Create notifications for current low/out-of-stock state if table is empty."""
    if Notification.query.count() == 0:
        low_stock_lenses = LensBlank.query.filter(
            LensBlank.quantity <= LensBlank.reorder_point
        ).all()
        for lens in low_stock_lenses:
            if lens.quantity == 0:
                create_notification(
                    'out_of_stock',
                    f"Out of Stock: {lens.drawer_location}",
                    f"{lens.material} {lens.power_range_display} has 0 units",
                    lens.id,
                )
            else:
                create_notification(
                    'low_stock',
                    f"Low Stock: {lens.drawer_location}",
                    f"{lens.material} has {lens.quantity} units (reorder: {lens.reorder_point})",
                    lens.id,
                )
        db.session.commit()


# ── Gamification Engine ─────────────────────────────────────────────────────────

ACHIEVEMENT_DEFS = {
    'first_pull':    ('🎯', 'First Pull',       'Completed your first job pull',          50),
    'centurion':     ('💯', 'Centurion',         'Completed 100 jobs',                    500),
    'stock_champion':('📦', 'Stock Champion',    'Received 1000 total lens units',        300),
    'waste_watcher': ('♻️', 'Waste Watcher',     'Logged 10 waste events',                100),
    'streak_3':      ('🔥', 'On Fire',           '3-day activity streak',                 150),
    'streak_7':      ('⚡', 'Lightning Rod',     '7-day activity streak',                 500),
    'streak_30':     ('🌟', 'Unstoppable',       '30-day activity streak',               2000),
    'speed_demon':   ('💨', 'Speed Demon',       'Completed 5 jobs in one day',           250),
    'night_owl':     ('🦉', 'Night Owl',         'Logged an action after 10pm',            75),
    'early_bird':    ('🐦', 'Early Bird',        'Logged an action before 7am',            75),
    'perfectionist': ('✨', 'Perfectionist',     'Zero waste events for 30 days',         400),
    'bulk_master':   ('🏗️', 'Bulk Master',      'Received 500 units in a single batch',  200),
    'level_5':       ('⭐', 'Rising Star',       'Reached Level 5',                         0),
    'level_10':      ('🏆', 'Lab Legend',        'Reached Level 10',                        0),
}


def _has_achievement(tech, key):
    return any(a.achievement_key == key for a in tech.achievements)


def _grant_achievement(tech, key, bonus_xp_already_applied=False):
    """Create an Achievement record; returns the Achievement object."""
    emoji, name, desc, xp_val = ACHIEVEMENT_DEFS[key]
    ach = Achievement(
        technician_id=tech.id,
        achievement_key=key,
        achievement_name=name,
        achievement_desc=desc,
        achievement_emoji=emoji,
        xp_awarded=xp_val,
    )
    db.session.add(ach)
    if not bonus_xp_already_applied:
        tech.xp += xp_val
    return ach


def award_xp(technician_name, action, details=None):
    """
    Award XP to a technician, handle level-ups, streaks, and achievements.
    Returns dict: {xp_gained, leveled_up, new_level, achievements_earned, total_xp}
    Never raises — always wrapped by caller.
    """
    if not technician_name:
        return None

    details = details or {}
    now = datetime.utcnow()
    today = now.date()

    # Find or create technician (case-insensitive lookup)
    tech = Technician.query.filter(
        db.func.lower(Technician.name) == technician_name.strip().lower()
    ).first()
    if not tech:
        tech = Technician(
            name=technician_name.strip(),
            display_name=technician_name.strip(),
        )
        db.session.add(tech)
        db.session.flush()  # get an ID

    # ── Compute base XP for action ──────────────────────────────────────────
    xp_gained = 0
    qty = details.get('quantity', 0)
    was_low_stock = details.get('was_low_stock', False)

    if action == 'receive_stock':
        xp_gained += qty * 10
        if qty >= 500:
            xp_gained += 50  # batch_receive bonus
        elif qty > 1:
            xp_gained += 50  # batch_receive bonus
        if was_low_stock:
            xp_gained += 50  # low_stock_resolved bonus
        tech.total_stock_received += qty

    elif action == 'complete_job':
        xp_gained += 150
        tech.total_jobs_completed += 1

    elif action == 'waste_logged':
        xp_gained += 25
        tech.total_waste_logged += 1

    elif action == 'po_received':
        xp_gained += 100

    # ── Power Hour: double XP during first 10 minutes of every hour ─────────
    if now.minute < 10:
        xp_gained = xp_gained * 2

    tech.xp += xp_gained

    # ── Level-up check ──────────────────────────────────────────────────────
    leveled_up = False
    while tech.xp >= tech.level * 500:
        tech.level += 1
        leveled_up = True

    new_level = tech.level

    # ── Streak update ───────────────────────────────────────────────────────
    if tech.last_active_date is None:
        tech.streak_days = 1
    elif tech.last_active_date == today:
        pass  # already active today — no change
    elif tech.last_active_date == today - timedelta(days=1):
        tech.streak_days = (tech.streak_days or 0) + 1
    else:
        tech.streak_days = 1  # streak broken
    tech.last_active_date = today

    # ── Achievement checks ──────────────────────────────────────────────────
    achievements_earned = []

    # first_pull
    if action == 'complete_job' and tech.total_jobs_completed == 1:
        if not _has_achievement(tech, 'first_pull'):
            ach = _grant_achievement(tech, 'first_pull')
            achievements_earned.append(ach)

    # centurion
    if tech.total_jobs_completed >= 100:
        if not _has_achievement(tech, 'centurion'):
            ach = _grant_achievement(tech, 'centurion')
            achievements_earned.append(ach)

    # stock_champion
    if tech.total_stock_received >= 1000:
        if not _has_achievement(tech, 'stock_champion'):
            ach = _grant_achievement(tech, 'stock_champion')
            achievements_earned.append(ach)

    # waste_watcher
    if tech.total_waste_logged >= 10:
        if not _has_achievement(tech, 'waste_watcher'):
            ach = _grant_achievement(tech, 'waste_watcher')
            achievements_earned.append(ach)

    # streak achievements
    streak = tech.streak_days or 0
    if streak >= 3 and not _has_achievement(tech, 'streak_3'):
        ach = _grant_achievement(tech, 'streak_3')
        achievements_earned.append(ach)
    if streak >= 7 and not _has_achievement(tech, 'streak_7'):
        ach = _grant_achievement(tech, 'streak_7')
        achievements_earned.append(ach)
    if streak >= 30 and not _has_achievement(tech, 'streak_30'):
        ach = _grant_achievement(tech, 'streak_30')
        achievements_earned.append(ach)

    # speed_demon — 5 jobs in one day
    if action == 'complete_job':
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        # Count achievements won't help; count completions via total_jobs_completed is global.
        # Use StockTransaction or a session-scope hack — simplest: query completed jobs today.
        try:
            today_completions = db.session.query(db.func.count(RxJob.id)).filter(
                RxJob.completed_at >= today_start,
                RxJob.status == 'complete',
            ).scalar() or 0
            if today_completions >= 5 and not _has_achievement(tech, 'speed_demon'):
                ach = _grant_achievement(tech, 'speed_demon')
                achievements_earned.append(ach)
        except Exception:
            pass

    # night_owl / early_bird
    hour = now.hour
    if hour >= 22 and not _has_achievement(tech, 'night_owl'):
        ach = _grant_achievement(tech, 'night_owl')
        achievements_earned.append(ach)
    if hour < 7 and not _has_achievement(tech, 'early_bird'):
        ach = _grant_achievement(tech, 'early_bird')
        achievements_earned.append(ach)

    # bulk_master
    if action == 'receive_stock' and qty >= 500:
        if not _has_achievement(tech, 'bulk_master'):
            ach = _grant_achievement(tech, 'bulk_master')
            achievements_earned.append(ach)

    # level milestones
    if new_level >= 5 and not _has_achievement(tech, 'level_5'):
        ach = _grant_achievement(tech, 'level_5')
        achievements_earned.append(ach)
    if new_level >= 10 and not _has_achievement(tech, 'level_10'):
        ach = _grant_achievement(tech, 'level_10')
        achievements_earned.append(ach)

    # perfectionist — no waste in 30 days (check globally for this tech)
    if not _has_achievement(tech, 'perfectionist'):
        thirty_ago = now - timedelta(days=30)
        recent_waste = WasteRecord.query.filter(
            WasteRecord.technician == tech.name,
            WasteRecord.created_at >= thirty_ago,
        ).count()
        if recent_waste == 0:
            ach = _grant_achievement(tech, 'perfectionist')
            achievements_earned.append(ach)

    # Add XP from achievement bonuses (already applied inside _grant_achievement)
    # Re-run level-up in case achievements pushed us over
    while tech.xp >= tech.level * 500:
        tech.level += 1
        leveled_up = True
        new_level = tech.level

    db.session.commit()

    # ── Emit socket events ──────────────────────────────────────────────────
    if leveled_up:
        try:
            socketio.emit('level_up', {
                'technician_name': tech.name,
                'new_level': new_level,
                'rank_title': tech.rank_title,
                'total_xp': tech.xp,
            }, namespace='/')
        except Exception:
            pass

    for ach in achievements_earned:
        try:
            socketio.emit('achievement_earned', {
                'technician_name': tech.name,
                'achievement_key': ach.achievement_key,
                'achievement_name': ach.achievement_name,
                'achievement_desc': ach.achievement_desc,
                'achievement_emoji': ach.achievement_emoji,
                'xp_awarded': ach.xp_awarded,
            }, namespace='/')
        except Exception:
            pass

    return {
        'xp_gained': xp_gained,
        'leveled_up': leveled_up,
        'new_level': new_level,
        'achievements_earned': [a.achievement_key for a in achievements_earned],
        'total_xp': tech.xp,
    }


# ── Rx Matching Algorithm ───────────────────────────────────────────────────────

def find_matching_blanks(sphere, cylinder=None, add_power=None, material_pref=None):
    """
    Find lens blanks that can cover the given Rx parameters.
    Returns a list of dicts with blank + confidence_score, sorted best-first (max 5).
    """
    if sphere is None:
        return []

    cylinder = cylinder or 0.0
    query = LensBlank.query.filter(
        LensBlank.power_min <= sphere,
        LensBlank.power_max >= sphere,
        LensBlank.quantity > 0,
    )

    candidates = query.all()
    results = []

    for blank in candidates:
        score = 0

        # ── Sphere coverage score (up to 40 pts) ────────────────────────────
        center = blank.center_power
        sphere_diff = abs(center - sphere)
        if sphere_diff <= 0.25:
            score += 40
        elif sphere_diff <= 1.0:
            score += 30
        else:
            score += 20  # at the edge of range — still valid but less ideal

        # ── Cylinder match score (up to 20 pts, penalty if mismatched) ──────
        if abs(cylinder) > 0.25:
            if blank.cyl_power is not None and blank.cyl_power >= abs(cylinder):
                score += 20
            elif blank.cyl_power is None:
                # No cyl info — penalise if cylinder is significant
                if abs(cylinder) > 0.50:
                    score -= 10
            # If cyl_power exists but is insufficient, no bonus and no explicit penalty
        else:
            # Plano / low cylinder — SV blank works fine
            score += 10

        # ── Add power match (up to 10 pts) ───────────────────────────────────
        if add_power is not None and abs(add_power) > 0.01:
            if blank.add_power is not None and abs(blank.add_power - add_power) <= 0.25:
                score += 10
            elif blank.add_power is None and (blank.lens_type or 'single_vision') == 'single_vision':
                # SV blank for a multifocal Rx — still possible but not ideal
                pass
        else:
            # No add required
            if blank.add_power is None:
                score += 5

        # ── Material preference (up to 20 pts) ──────────────────────────────
        if material_pref and blank.material.lower() == material_pref.lower():
            score += 20

        # ── Stock level score (up to 20 pts) ────────────────────────────────
        if blank.quantity > 10:
            score += 20
        elif blank.quantity > blank.reorder_point:
            score += 10
        elif blank.quantity > 0:
            score += 5

        # Clamp to 0–100
        score = max(0, min(100, score))

        results.append({
            'blank': blank,
            'confidence': score,
            'sphere_diff': round(sphere_diff, 2),
        })

    # Sort: confidence desc, then sphere_diff asc
    results.sort(key=lambda x: (-x['confidence'], x['sphere_diff']))
    return results[:5]


# ── Dashboard ──────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    materials = db.session.query(LensBlank.material).distinct().order_by(LensBlank.material).all()
    material_filter = request.args.get("material", "")
    sort_by = request.args.get("sort", "drawer_location")

    valid_sorts = {"drawer_location", "material", "base_curve", "diameter", "quantity", "date_added"}
    if sort_by not in valid_sorts:
        sort_by = "drawer_location"

    query = LensBlank.query
    if material_filter:
        query = query.filter(LensBlank.material == material_filter)

    lenses = query.order_by(getattr(LensBlank, sort_by)).all()

    total_lenses = LensBlank.query.count()
    total_units = db.session.query(db.func.sum(LensBlank.quantity)).scalar() or 0
    low_stock_count = db.session.query(func.count()).filter(LensBlank.quantity <= LensBlank.reorder_point).scalar()

    # Overall lab health score for dashboard stat card
    all_lenses_for_health = LensBlank.query.all()
    if all_lenses_for_health:
        lab_health_score = round(sum(l.health_score for l in all_lenses_for_health) / len(all_lenses_for_health))
    else:
        lab_health_score = 100
    if lab_health_score >= 85:
        lab_health_variant = 'success'
    elif lab_health_score >= 70:
        lab_health_variant = 'info'
    elif lab_health_score >= 50:
        lab_health_variant = 'warning'
    else:
        lab_health_variant = 'danger'

    return render_template(
        "index.html",
        lenses=lenses,
        materials=[m[0] for m in materials],
        material_filter=material_filter,
        sort_by=sort_by,
        total_lenses=total_lenses,
        total_units=total_units,
        low_stock_count=low_stock_count,
        lab_health_score=lab_health_score,
        lab_health_variant=lab_health_variant,
    )


# ── Add lens ───────────────────────────────────────────────────────────────────

@app.route("/add", methods=["GET", "POST"])
def add_lens():
    if request.method == "POST":
        try:
            reorder_point = int(request.form.get('reorder_point', 5))
            if not (0 <= reorder_point <= 999):
                flash("Reorder point must be between 0 and 999.", "danger")
                return render_template("add_lens.html", lens=None)
            lens = LensBlank(
                material=request.form["material"].strip(),
                base_curve=float(request.form["base_curve"]),
                diameter=float(request.form["diameter"]),
                power_min=float(request.form["power_min"]),
                power_max=float(request.form["power_max"]),
                drawer_location=request.form["drawer_location"].strip().upper(),
                quantity=int(request.form["quantity"]),
                reorder_point=reorder_point,
            )
            if lens.power_min > lens.power_max:
                flash("Power min cannot be greater than power max.", "danger")
                return render_template("add_lens.html", lens=None)
            db.session.add(lens)
            db.session.commit()
            flash(f"Lens blank added to drawer {lens.drawer_location}.", "success")
            return redirect(url_for("index"))
        except (ValueError, KeyError) as e:
            flash(f"Invalid input: {e}", "danger")
            return render_template("add_lens.html", lens=None)

    return render_template("add_lens.html", lens=None)


# ── Edit lens ──────────────────────────────────────────────────────────────────

@app.route("/edit/<int:lens_id>", methods=["GET", "POST"])
def edit_lens(lens_id):
    lens = LensBlank.query.get_or_404(lens_id)

    if request.method == "POST":
        try:
            reorder_point = int(request.form.get('reorder_point', 5))
            if not (0 <= reorder_point <= 999):
                flash("Reorder point must be between 0 and 999.", "danger")
                return render_template("add_lens.html", lens=lens)
            lens.material = request.form["material"].strip()
            lens.base_curve = float(request.form["base_curve"])
            lens.diameter = float(request.form["diameter"])
            lens.power_min = float(request.form["power_min"])
            lens.power_max = float(request.form["power_max"])
            lens.drawer_location = request.form["drawer_location"].strip().upper()
            lens.quantity = int(request.form["quantity"])
            lens.reorder_point = reorder_point

            if lens.power_min > lens.power_max:
                flash("Power min cannot be greater than power max.", "danger")
                return render_template("add_lens.html", lens=lens)

            db.session.commit()
            flash("Lens blank updated.", "success")
            return redirect(url_for("index"))
        except (ValueError, KeyError) as e:
            flash(f"Invalid input: {e}", "danger")

    return render_template("add_lens.html", lens=lens)


# ── Delete lens ────────────────────────────────────────────────────────────────

@app.route("/delete/<int:lens_id>", methods=["POST"])
def delete_lens(lens_id):
    lens = LensBlank.query.get_or_404(lens_id)
    db.session.delete(lens)
    db.session.commit()
    flash(f"Lens blank from drawer {lens.drawer_location} deleted.", "warning")
    return redirect(url_for("index"))


# ── Adjust quantity ────────────────────────────────────────────────────────────

@app.route("/adjust/<int:lens_id>", methods=["POST"])
def adjust_quantity(lens_id):
    lens = LensBlank.query.get_or_404(lens_id)
    delta = int(request.form.get("delta", 0))
    old_quantity = lens.quantity
    lens.quantity = max(0, lens.quantity + delta)
    actual_delta = lens.quantity - old_quantity
    if actual_delta != 0:
        txn = StockTransaction(
            lens_id=lens.id,
            delta=actual_delta,
            quantity_after=lens.quantity,
            transaction_type="adjustment",
        )
        db.session.add(txn)
        # Notify on stock status changes
        if lens.quantity == 0:
            create_notification(
                'out_of_stock',
                f"Out of Stock: {lens.drawer_location}",
                f"{lens.material} {lens.power_range_display} is now out of stock",
                lens.id,
            )
        elif lens.is_low_stock:
            create_notification(
                'low_stock',
                f"Low Stock: {lens.drawer_location}",
                f"{lens.material} has only {lens.quantity} units left (reorder point: {lens.reorder_point})",
                lens.id,
            )
    db.session.commit()

    if actual_delta != 0:
        sign = '+' if actual_delta > 0 else ''
        emit_live_event(
            'stock_adjust',
            f'{sign}{actual_delta} {lens.material} adjusted ({lens.drawer_location})',
            details={'lens_id': lens.id, 'drawer': lens.drawer_location,
                     'material': lens.material, 'delta': actual_delta, 'qty_after': lens.quantity},
            level='success' if actual_delta > 0 else 'info',
        )
        if lens.is_low_stock:
            emit_live_event(
                'low_stock',
                f'\u26a0\ufe0f {lens.material} {lens.drawer_location} running low ({lens.quantity} left)',
                details={'lens_id': lens.id, 'drawer': lens.drawer_location,
                         'material': lens.material, 'quantity': lens.quantity},
                level='warning',
            )

    return redirect(request.referrer or url_for("index"))


# ── Search by Rx ───────────────────────────────────────────────────────────────

@app.route("/search")
def search():
    power_str = request.args.get("power", "").strip()
    material_filter = request.args.get("material", "").strip()
    bc_str = request.args.get("base_curve", "").strip()

    results = []
    error = None
    power = None

    if power_str:
        try:
            power = float(power_str)
        except ValueError:
            error = "Please enter a valid power value (e.g. -2.50)."

    if power is not None:
        query = LensBlank.query.filter(
            LensBlank.power_min <= power,
            LensBlank.power_max >= power,
        )
        if material_filter:
            query = query.filter(LensBlank.material == material_filter)
        if bc_str:
            try:
                bc = float(bc_str)
                query = query.filter(LensBlank.base_curve == bc)
            except ValueError:
                pass
        results = query.order_by(LensBlank.drawer_location).all()

    materials = db.session.query(LensBlank.material).distinct().order_by(LensBlank.material).all()
    base_curves = db.session.query(LensBlank.base_curve).distinct().order_by(LensBlank.base_curve).all()

    return render_template(
        "search.html",
        results=results,
        power=power_str,
        material_filter=material_filter,
        bc_filter=bc_str,
        error=error,
        materials=[m[0] for m in materials],
        base_curves=[bc[0] for bc in base_curves],
    )


# ── Low stock ──────────────────────────────────────────────────────────────────

@app.route("/low-stock")
def low_stock():
    lenses = (
        LensBlank.query
        .filter(LensBlank.quantity <= LensBlank.reorder_point)
        .all()
    )
    sort_order = {"critical": 0, "warning": 1, "watch": 2}
    lenses = sorted(lenses, key=lambda l: (sort_order[l.urgency], l.drawer_location))

    urgency_counts = {"critical": 0, "warning": 0, "watch": 0}
    for lens in lenses:
        urgency_counts[lens.urgency] += 1

    return render_template(
        "low_stock.html",
        lenses=lenses,
        urgency_counts=urgency_counts,
    )


# ── Bulk receive stock ─────────────────────────────────────────────────────────

@app.route("/receive/<int:lens_id>", methods=["POST"])
def receive_stock(lens_id):
    lens = LensBlank.query.get_or_404(lens_id)
    raw_qty = request.form.get("quantity", "").strip()
    note = request.form.get("note", "").strip() or None
    try:
        quantity = int(raw_qty)
    except ValueError:
        flash("Quantity must be a whole number.", "danger")
        return redirect(request.referrer or url_for("index"))

    if not (1 <= quantity <= 9999):
        flash("Quantity must be between 1 and 9999.", "danger")
        return redirect(request.referrer or url_for("index"))

    lens.quantity += quantity
    txn = StockTransaction(
        lens_id=lens.id,
        delta=quantity,
        quantity_after=lens.quantity,
        transaction_type="receive",
        note=note,
    )
    db.session.add(txn)

    # Auto-log a 'received' entry to today's shift log
    try:
        today_log = get_or_create_today_log()
        recv_entry = ShiftEntry(
            shift_id=today_log.id,
            entry_type='received',
            lens_id=lens.id,
            content=(
                f"Received {quantity} unit{'s' if quantity != 1 else ''} of "
                f"{lens.material} BC {lens.base_curve:.2f} (Drawer {lens.drawer_location}). "
                f"New qty: {lens.quantity}."
                + (f" Note: {note}" if note else "")
            ),
        )
        db.session.add(recv_entry)
    except Exception:
        pass  # Never break the primary receive flow

    create_notification(
        'stock_received',
        f"Stock Received: {lens.drawer_location}",
        f"Received {quantity} unit{'s' if quantity != 1 else ''} of {lens.material} {lens.power_range_display}",
        lens.id,
    )

    db.session.commit()

    emit_live_event(
        'stock_receive',
        f'+{quantity} {lens.material} received \u2192 {lens.drawer_location}',
        details={'lens_id': lens.id, 'drawer': lens.drawer_location,
                 'material': lens.material, 'qty': quantity, 'qty_after': lens.quantity},
        level='success',
    )

    # Check low stock after receive (stock may still be low)
    if lens.is_low_stock:
        emit_live_event(
            'low_stock',
            f'\u26a0\ufe0f {lens.material} {lens.drawer_location} running low ({lens.quantity} left)',
            details={'lens_id': lens.id, 'drawer': lens.drawer_location,
                     'material': lens.material, 'quantity': lens.quantity},
            level='warning',
        )

    # Award XP to technician if one is selected in session
    try:
        tech_name = session.get('technician_name')
        if tech_name:
            _was_low = lens.quantity - quantity <= lens.reorder_point  # was low before receive
            award_xp(tech_name, 'receive_stock', {
                'quantity': quantity,
                'was_low_stock': _was_low,
            })
    except Exception:
        pass

    flash(
        f"Received {quantity} unit{'s' if quantity != 1 else ''} of "
        f"{lens.material} BC {lens.base_curve:.2f} "
        f"(now {lens.quantity} in stock).",
        "success",
    )
    return redirect(request.referrer or url_for("index"))


# ── Transaction history ────────────────────────────────────────────────────────

@app.route("/history/<int:lens_id>")
def lens_history(lens_id):
    lens = LensBlank.query.get_or_404(lens_id)
    transactions = (
        StockTransaction.query
        .filter_by(lens_id=lens_id)
        .order_by(StockTransaction.created_at.desc())
        .all()
    )
    cutoff = datetime.utcnow() - timedelta(days=30)
    consumption_30d = db.session.query(
        db.func.sum(StockTransaction.delta)
    ).filter(
        StockTransaction.lens_id == lens_id,
        StockTransaction.created_at >= cutoff,
        StockTransaction.delta < 0,
    ).scalar() or 0
    consumption_30d = abs(consumption_30d)

    return render_template(
        "history.html",
        lens=lens,
        transactions=transactions,
        consumption_30d=consumption_30d,
    )


# ── CSV exports ────────────────────────────────────────────────────────────────

@app.route("/export/low-stock-csv")
def export_low_stock_csv():
    lenses = (
        LensBlank.query
        .filter(LensBlank.quantity <= LensBlank.reorder_point)
        .order_by(LensBlank.quantity, LensBlank.drawer_location)
        .all()
    )

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Drawer Location", "Material", "Base Curve", "Diameter",
        "Power Range", "Current Qty", "Reorder Point", "Units Needed",
    ])
    for lens in lenses:
        units_needed = max(0, lens.reorder_point + 1 - lens.quantity)
        writer.writerow([
            lens.drawer_location,
            lens.material,
            f"{lens.base_curve:.2f}",
            f"{lens.diameter:.1f}",
            lens.power_range_display,
            lens.quantity,
            lens.reorder_point,
            units_needed,
        ])

    filename = f"low_stock_report_{date.today().isoformat()}.csv"
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@app.route("/export/full-inventory-csv")
def export_full_inventory_csv():
    lenses = LensBlank.query.order_by(LensBlank.drawer_location).all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "ID", "Drawer Location", "Material", "Base Curve", "Diameter",
        "Power Min", "Power Max", "Quantity", "Date Added",
    ])
    for lens in lenses:
        writer.writerow([
            lens.id,
            lens.drawer_location,
            lens.material,
            f"{lens.base_curve:.2f}",
            f"{lens.diameter:.1f}",
            f"{lens.power_min:+.2f}",
            f"{lens.power_max:+.2f}",
            lens.quantity,
            lens.date_added.strftime("%Y-%m-%d"),
        ])

    filename = f"full_inventory_{date.today().isoformat()}.csv"
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ── JSON API ───────────────────────────────────────────────────────────────────

@app.route("/api/lenses")
def api_lenses():
    lenses = LensBlank.query.order_by(LensBlank.drawer_location).all()
    return jsonify([l.to_dict() for l in lenses])


@app.route("/api/lenses/<int:lens_id>")
def api_lens(lens_id):
    lens = LensBlank.query.get_or_404(lens_id)
    return jsonify(lens.to_dict())


@app.route("/api/search")
def api_search():
    q        = request.args.get("q", "").strip().lower()
    material = request.args.get("material", "").strip()
    power_str = request.args.get("power", "").strip()

    query = LensBlank.query

    if material:
        query = query.filter(LensBlank.material == material)

    if power_str:
        try:
            power = float(power_str)
            query = query.filter(
                LensBlank.power_min <= power,
                LensBlank.power_max >= power,
            )
        except ValueError:
            return jsonify({"error": "Invalid power value"}), 400

    lenses = query.order_by(LensBlank.drawer_location).all()

    if q:
        def matches(lens):
            haystack = " ".join([
                lens.drawer_location.lower(),
                lens.material.lower(),
                lens.power_range_display.lower(),
                (lens.notes if hasattr(lens, "notes") and lens.notes else ""),
            ])
            return q in haystack
        lenses = [l for l in lenses if matches(l)]

    return jsonify([l.to_dict() for l in lenses])


# ── Live Rx match API ──────────────────────────────────────────────────────────

@app.route("/api/rx-match", methods=["POST"])
def api_rx_match():
    data = request.get_json(force=True, silent=True) or {}

    try:
        sphere = float(data.get("sphere")) if data.get("sphere") not in (None, "") else None
    except (TypeError, ValueError):
        sphere = None

    if sphere is None:
        return jsonify({"error": "sphere is required"}), 400

    try:
        cylinder = float(data.get("cylinder")) if data.get("cylinder") not in (None, "") else 0.0
    except (TypeError, ValueError):
        cylinder = 0.0

    try:
        add = float(data.get("add")) if data.get("add") not in (None, "") else None
    except (TypeError, ValueError):
        add = None

    material = data.get("material", "").strip() or None

    matches = find_matching_blanks(sphere, cylinder, add, material)
    return jsonify([
        {
            "blank_id": m["blank"].id,
            "drawer_location": m["blank"].drawer_location,
            "material": m["blank"].material,
            "power_range": m["blank"].power_range_display,
            "base_curve": m["blank"].base_curve,
            "quantity": m["blank"].quantity,
            "confidence": m["confidence"],
            "sphere_diff": m["sphere_diff"],
            "lens_type": m["blank"].lens_type or "single_vision",
            "cyl_power": m["blank"].cyl_power,
        }
        for m in matches
    ])


# ── Drawer map ─────────────────────────────────────────────────────────────────

@app.route('/drawer-map')
def drawer_map():
    lenses = LensBlank.query.all()

    # Build drawer grid
    drawer_dict = {}
    max_col = 0
    rows_set = set()

    for lens in lenses:
        loc = lens.drawer_location.upper().strip()
        if not loc:
            continue
        # Parse: letters = row, digits = column
        row = ''.join(c for c in loc if c.isalpha())
        col_str = ''.join(c for c in loc if c.isdigit())
        if not row or not col_str:
            continue
        col = int(col_str)
        rows_set.add(row)
        max_col = max(max_col, col)
        drawer_dict[loc] = lens

    rows = sorted(rows_set)
    cols = list(range(1, max_col + 1))

    # Build grid: list of (row, col, drawer_key, lens_or_None)
    grid = []
    for row in rows:
        row_cells = []
        for col in cols:
            key = f"{row}{col}"
            lens = drawer_dict.get(key)
            row_cells.append({'key': key, 'lens': lens})
        grid.append({'row': row, 'cells': row_cells})

    stats = {
        'total_used': len(drawer_dict),
        'empty': sum(1 for l in drawer_dict.values() if l.quantity == 0),
        'critical': sum(1 for l in drawer_dict.values() if l.is_low_stock and l.quantity > 0),
        'well_stocked': sum(1 for l in drawer_dict.values() if l.quantity > l.reorder_point * 2),
    }

    return render_template('drawer_map.html', grid=grid, cols=cols, stats=stats, drawer_dict=drawer_dict)


@app.route('/api/drawer/move', methods=['POST'])
def api_drawer_move():
    """Move a lens blank from one drawer to another via drag-and-drop"""
    data = request.get_json()
    lens_id = data.get('lens_id')
    new_drawer = data.get('new_drawer', '').strip().upper()

    if not lens_id or not new_drawer:
        return jsonify({'error': 'lens_id and new_drawer required'}), 400

    lens = db.session.get(LensBlank, lens_id)
    if not lens:
        return jsonify({'error': 'Lens not found'}), 404

    old_drawer = lens.drawer_location
    lens.drawer_location = new_drawer
    lens.last_updated = datetime.utcnow()

    db.session.commit()

    # Create a transaction record for the move
    tx = StockTransaction(
        lens_id=lens.id,
        delta=0,  # No quantity change
        quantity_after=lens.quantity,
        transaction_type='adjustment',
        note=f'Moved from drawer {old_drawer} to {new_drawer} via reorganizer'
    )
    db.session.add(tx)
    db.session.commit()

    emit_live_event('drawer_move', {
        'lens_id': lens_id,
        'from': old_drawer,
        'to': new_drawer,
        'material': lens.material
    })

    return jsonify({
        'success': True,
        'lens_id': lens_id,
        'from': old_drawer,
        'to': new_drawer,
        'message': f'Moved {lens.material} from {old_drawer} to {new_drawer}'
    })


@app.route('/api/dark-matter')
def api_dark_matter():
    """Returns all 'in transit' inventory - ordered but not yet received"""
    pos = PurchaseOrder.query.filter(
        PurchaseOrder.status.in_(['ordered', 'partial'])
    ).all()

    dark_matter = []
    total_units_incoming = 0

    for po in pos:
        for item in po.items:
            units_outstanding = item.quantity_ordered - item.quantity_received
            if units_outstanding > 0:
                lens = db.session.get(LensBlank, item.lens_id)
                if lens:
                    total_units_incoming += units_outstanding
                    dark_matter.append({
                        'po_number': po.po_number,
                        'po_id': po.id,
                        'lens_id': lens.id,
                        'material': lens.material,
                        'drawer': lens.drawer_location,
                        'power_min': lens.power_min,
                        'power_max': lens.power_max,
                        'units_incoming': units_outstanding,
                        'current_stock': lens.quantity,
                        'stock_after_receipt': lens.quantity + units_outstanding,
                        'expected_date': po.expected_at.isoformat() if po.expected_at else None,
                        'supplier': po.supplier.name if po.supplier else 'Unknown',
                        'days_until': (po.expected_at - datetime.utcnow()).days if po.expected_at else None,
                        'is_critical': lens.quantity == 0  # currently out of stock
                    })

    dark_matter.sort(key=lambda x: (0 if x['is_critical'] else 1, x.get('days_until') or 999))

    return jsonify({
        'dark_matter': dark_matter,
        'total_units_incoming': total_units_incoming,
        'po_count': len(pos),
        'critical_incoming': sum(1 for d in dark_matter if d['is_critical'])
    })


# ── 3D Drawer map ───────────────────────────────────────────────────────────────

def _build_drawer_3d_data():
    lenses = LensBlank.query.all()
    drawer_data = {}
    for lens in lenses:
        loc = lens.drawer_location
        if not loc:
            continue
        loc = loc.upper().strip()
        if loc not in drawer_data:
            drawer_data[loc] = {
                'total_units': 0,
                'reorder_point': lens.reorder_point,
                'materials': [],
                'lens_ids': [],
                'low_stock': False,
                'empty': False,
            }
        drawer_data[loc]['total_units'] += lens.quantity
        if lens.material not in drawer_data[loc]['materials']:
            drawer_data[loc]['materials'].append(lens.material)
        drawer_data[loc]['lens_ids'].append(lens.id)
        if lens.quantity == 0:
            drawer_data[loc]['empty'] = True
        elif lens.quantity <= lens.reorder_point:
            drawer_data[loc]['low_stock'] = True
    return drawer_data

@app.route('/drawer-3d')
def drawer_3d():
    drawer_data = _build_drawer_3d_data()
    return render_template('drawer_3d.html', drawer_data=drawer_data)

@app.route('/api/drawer-3d-data')
def api_drawer_3d_data():
    return jsonify(_build_drawer_3d_data())


@app.route('/api/drawer-heatmap')
def api_drawer_heatmap():
    now = datetime.utcnow()
    thirty_days_ago = now - timedelta(days=30)
    seven_days_ago = now - timedelta(days=7)

    lenses = LensBlank.query.all()
    lens_to_drawer = {l.id: l.drawer_location.upper().strip() for l in lenses if l.drawer_location}

    drawer_counts = {}

    txs_30 = StockTransaction.query.filter(StockTransaction.created_at >= thirty_days_ago).all()
    txs_7 = StockTransaction.query.filter(StockTransaction.created_at >= seven_days_ago).all()

    for tx in txs_30:
        drawer = lens_to_drawer.get(tx.lens_id)
        if drawer:
            if drawer not in drawer_counts:
                drawer_counts[drawer] = {'last_30_days': 0, 'last_7_days': 0, 'accesses': 0}
            drawer_counts[drawer]['last_30_days'] += 1
            drawer_counts[drawer]['accesses'] += abs(tx.delta)

    for tx in txs_7:
        drawer = lens_to_drawer.get(tx.lens_id)
        if drawer:
            if drawer not in drawer_counts:
                drawer_counts[drawer] = {'last_30_days': 0, 'last_7_days': 0, 'accesses': 0}
            drawer_counts[drawer]['last_7_days'] += 1

    max_val = max((v['last_30_days'] for v in drawer_counts.values()), default=1)

    for drawer, counts in drawer_counts.items():
        counts['heat_score'] = int((counts['last_30_days'] / max(max_val, 1)) * 100)

    return jsonify({
        'drawers': drawer_counts,
        'max_accesses': max_val,
        'avg_accesses': sum(v['last_30_days'] for v in drawer_counts.values()) / max(len(drawer_counts), 1)
    })


# ── Analytics ──────────────────────────────────────────────────────────────────

@app.route('/analytics')
def analytics():
    lenses = LensBlank.query.all()

    # --- Daily usage for last 30 days ---
    thirty_days_ago = datetime.utcnow() - timedelta(days=30)
    recent_txns = StockTransaction.query.filter(
        StockTransaction.created_at >= thirty_days_ago,
        StockTransaction.delta < 0
    ).all()

    daily_usage = defaultdict(int)
    for txn in recent_txns:
        day = txn.created_at.strftime('%Y-%m-%d')
        daily_usage[day] += abs(txn.delta)

    # Fill in all 30 days even if no usage
    usage_labels = []
    usage_data = []
    for i in range(29, -1, -1):
        day = (datetime.utcnow() - timedelta(days=i)).strftime('%Y-%m-%d')
        usage_labels.append((datetime.utcnow() - timedelta(days=i)).strftime('%b %d'))
        usage_data.append(daily_usage.get(day, 0))

    # --- Material breakdown (by current quantity) ---
    material_totals = defaultdict(int)
    for lens in lenses:
        material_totals[lens.material] += lens.quantity

    # --- Material breakdown (by SKU count) ---
    material_skus = defaultdict(int)
    for lens in lenses:
        material_skus[lens.material] += 1

    # --- Top 10 fastest burning lenses ---
    lens_burn = []
    for lens in lenses:
        txns_30 = [t for t in lens.transactions if t.created_at >= thirty_days_ago and t.delta < 0]
        consumed = sum(abs(t.delta) for t in txns_30)
        daily_rate = consumed / 30.0
        days_left = (lens.quantity / daily_rate) if daily_rate > 0 else None
        if consumed > 0:
            lens_burn.append({
                'id': lens.id,
                'material': lens.material,
                'drawer': lens.drawer_location,
                'power_range': lens.power_range_display,
                'quantity': lens.quantity,
                'consumed_30d': consumed,
                'daily_rate': round(daily_rate, 2),
                'days_left': round(days_left, 1) if days_left is not None else None,
                'is_low_stock': lens.is_low_stock,
            })
    lens_burn.sort(key=lambda x: x['consumed_30d'], reverse=True)
    top_burners = lens_burn[:10]

    # --- Inventory receives for last 30 days (inbound) ---
    recent_receives = StockTransaction.query.filter(
        StockTransaction.created_at >= thirty_days_ago,
        StockTransaction.delta > 0
    ).all()
    daily_receives = defaultdict(int)
    for txn in recent_receives:
        day = txn.created_at.strftime('%Y-%m-%d')
        daily_receives[day] += txn.delta
    receive_data = []
    for i in range(29, -1, -1):
        day = (datetime.utcnow() - timedelta(days=i)).strftime('%Y-%m-%d')
        receive_data.append(daily_receives.get(day, 0))

    # --- Summary stats ---
    total_units = sum(l.quantity for l in lenses)
    total_skus = len(lenses)
    low_stock_count = sum(1 for l in lenses if l.is_low_stock)
    zero_stock_count = sum(1 for l in lenses if l.quantity == 0)
    avg_quantity = round(total_units / total_skus, 1) if total_skus else 0

    return render_template('analytics.html',
        usage_labels=usage_labels,
        usage_data=usage_data,
        receive_data=receive_data,
        material_labels=list(material_totals.keys()),
        material_data=list(material_totals.values()),
        material_sku_labels=list(material_skus.keys()),
        material_sku_data=list(material_skus.values()),
        top_burners=top_burners,
        total_units=total_units,
        total_skus=total_skus,
        low_stock_count=low_stock_count,
        zero_stock_count=zero_stock_count,
        avg_quantity=avg_quantity,
    )


# ── Temporal Ghost Mode ─────────────────────────────────────────────────────────

@app.route('/temporal')
def temporal():
    return render_template('temporal.html')


@app.route('/api/temporal/snapshot')
def api_temporal_snapshot():
    ts = request.args.get('ts', type=float, default=time.time())
    snapshot_dt = datetime.fromtimestamp(ts)

    lenses = LensBlank.query.all()
    results = []

    for lens in lenses:
        existed = lens.date_added is None or lens.date_added <= snapshot_dt

        if not existed:
            results.append({
                'id': lens.id, 'material': lens.material,
                'base_curve': lens.base_curve, 'diameter': lens.diameter,
                'power_min': lens.power_min, 'power_max': lens.power_max,
                'drawer_location': lens.drawer_location,
                'reorder_point': lens.reorder_point,
                'ghost_qty': 0, 'current_qty': lens.quantity,
                'existed': False
            })
            continue

        # Find most recent transaction at or before snapshot_dt
        last_tx = StockTransaction.query.filter(
            StockTransaction.lens_id == lens.id,
            StockTransaction.created_at <= snapshot_dt
        ).order_by(StockTransaction.created_at.desc()).first()

        ghost_qty = last_tx.quantity_after if last_tx else lens.quantity

        results.append({
            'id': lens.id, 'material': lens.material,
            'base_curve': lens.base_curve, 'diameter': lens.diameter,
            'power_min': lens.power_min, 'power_max': lens.power_max,
            'drawer_location': lens.drawer_location,
            'reorder_point': lens.reorder_point,
            'ghost_qty': ghost_qty, 'current_qty': lens.quantity,
            'delta': lens.quantity - ghost_qty,
            'existed': True
        })

    total_units = sum(r['ghost_qty'] for r in results if r['existed'])
    low_count = sum(
        1 for r in results
        if r['existed'] and r['ghost_qty'] <= r.get('reorder_point', 5) and r['ghost_qty'] > 0
    )

    return jsonify({
        'timestamp': ts,
        'date_str': snapshot_dt.strftime('%Y-%m-%d %H:%M'),
        'lenses': results,
        'stats': {
            'total_lenses': sum(1 for r in results if r['existed']),
            'total_units': total_units,
            'low_stock_count': low_count
        }
    })


@app.route('/api/temporal/timeline')
def api_temporal_timeline():
    cutoff = datetime.utcnow() - timedelta(days=90)
    txs = StockTransaction.query.filter(
        StockTransaction.created_at >= cutoff
    ).order_by(StockTransaction.created_at).all()

    by_date = {}
    for tx in txs:
        d = tx.created_at.date().isoformat()
        if d not in by_date:
            by_date[d] = {'date': d, 'count': 0, 'net_delta': 0, 'types': set()}
        by_date[d]['count'] += 1
        by_date[d]['net_delta'] += tx.delta
        by_date[d]['types'].add(tx.transaction_type)

    timeline = []
    for d, info in sorted(by_date.items()):
        timeline.append({
            'date': info['date'],
            'count': info['count'],
            'net_delta': info['net_delta'],
            'types': list(info['types'])
        })

    return jsonify({'timeline': timeline})


@app.route('/api/temporal/activity')
def api_temporal_activity():
    date_str = request.args.get('date', datetime.utcnow().date().isoformat())
    try:
        d = datetime.strptime(date_str, '%Y-%m-%d')
    except ValueError:
        return jsonify({'transactions': []})

    next_d = d + timedelta(days=1)
    txs = StockTransaction.query.filter(
        StockTransaction.created_at >= d,
        StockTransaction.created_at < next_d
    ).order_by(StockTransaction.created_at).all()

    results = []
    for tx in txs:
        lens = db.session.get(LensBlank, tx.lens_id)
        lens_info = (
            f"{lens.material} {lens.power_min}/{lens.power_max} ({lens.drawer_location})"
            if lens else "Unknown Lens"
        )
        results.append({
            'id': tx.id,
            'lens_id': tx.lens_id,
            'lens_info': lens_info,
            'type': tx.transaction_type,
            'delta': tx.delta,
            'quantity_after': tx.quantity_after,
            'note': tx.note,
            'time': tx.created_at.strftime('%H:%M:%S')
        })

    return jsonify({'date': date_str, 'transactions': results})


# ── Jobs queue ─────────────────────────────────────────────────────────────────

@app.route("/jobs")
def jobs():
    status_filter = request.args.get("status", "")
    priority_filter = request.args.get("priority", "")

    query = RxJob.query
    if status_filter:
        query = query.filter(RxJob.status == status_filter)
    if priority_filter:
        query = query.filter(RxJob.priority == priority_filter)

    # Rush jobs first, then by created_at desc
    all_jobs = query.order_by(
        db.case(
            (RxJob.priority == 'rush', 0),
            (RxJob.priority == 'normal', 1),
            else_=2
        ),
        RxJob.created_at.desc()
    ).all()

    # Stats
    today_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    stats = {
        'total': RxJob.query.count(),
        'rush': RxJob.query.filter_by(priority='rush').count(),
        'pending_match': RxJob.query.filter_by(status='pending').count(),
        'in_progress': RxJob.query.filter(
            RxJob.status.in_(['matched', 'pulled', 'surfacing'])
        ).count(),
        'completed_today': RxJob.query.filter(
            RxJob.status == 'complete',
            RxJob.completed_at >= today_start
        ).count(),
    }

    return render_template(
        "jobs.html",
        jobs=all_jobs,
        stats=stats,
        status_filter=status_filter,
        priority_filter=priority_filter,
    )


# ── New job ────────────────────────────────────────────────────────────────────

@app.route("/jobs/new", methods=["GET", "POST"])
def job_new():
    materials = db.session.query(LensBlank.material).distinct().order_by(LensBlank.material).all()
    materials = [m[0] for m in materials]

    if request.method == "POST":
        try:
            def _float(key):
                v = request.form.get(key, "").strip()
                return float(v) if v else None

            def _int(key):
                v = request.form.get(key, "").strip()
                return int(v) if v else None

            job = RxJob(
                patient_name=request.form.get("patient_name", "").strip() or None,
                patient_ref=request.form.get("patient_ref", "").strip() or None,
                od_sphere=_float("od_sphere"),
                od_cylinder=_float("od_cylinder"),
                od_axis=_int("od_axis"),
                od_add=_float("od_add"),
                os_sphere=_float("os_sphere"),
                os_cylinder=_float("os_cylinder"),
                os_axis=_int("os_axis"),
                os_add=_float("os_add"),
                frame_pd=_float("frame_pd"),
                frame_size=request.form.get("frame_size", "").strip() or None,
                priority=request.form.get("priority", "normal"),
                notes=request.form.get("notes", "").strip() or None,
                status='pending',
            )
            job.job_number = RxJob.generate_job_number()

            if job.od_sphere is None and job.os_sphere is None:
                flash("At least one eye (OD or OS) must have a sphere value.", "danger")
                return render_template("job_new.html", materials=materials)

            db.session.add(job)
            db.session.flush()  # get the ID before commit

            # Auto-run matching
            material_pref = request.form.get("material_pref", "").strip() or None
            if job.od_sphere is not None:
                od_matches = find_matching_blanks(job.od_sphere, job.od_cylinder, job.od_add, material_pref)
                if od_matches:
                    job.od_blank_id = od_matches[0]['blank'].id
                    job.status = 'matched'

            if job.os_sphere is not None:
                os_matches = find_matching_blanks(job.os_sphere, job.os_cylinder, job.os_add, material_pref)
                if os_matches:
                    job.os_blank_id = os_matches[0]['blank'].id
                    job.status = 'matched'

            db.session.commit()
            flash(f"Job {job.job_number} created.", "success")
            emit_live_event(
                'new_job',
                f'New job {job.job_number} created'
                + (f' — {job.patient_name}' if job.patient_name else ''),
                details={'job_id': job.id, 'job_number': job.job_number,
                         'patient': job.patient_name or job.patient_ref or 'Unknown',
                         'priority': job.priority, 'status': job.status},
                level='info',
            )
            return redirect(url_for("job_match", job_id=job.id))

        except (ValueError, KeyError) as e:
            db.session.rollback()
            flash(f"Invalid input: {e}", "danger")
            return render_template("job_new.html", materials=materials)

    return render_template("job_new.html", materials=materials)


# ── Job detail ─────────────────────────────────────────────────────────────────

@app.route("/jobs/<int:job_id>")
def job_detail(job_id):
    job = RxJob.query.get_or_404(job_id)
    return render_template("job_detail.html", job=job)


# ── Advance job status ─────────────────────────────────────────────────────────

@app.route("/jobs/<int:job_id>/advance", methods=["POST"])
def job_advance(job_id):
    job = RxJob.query.get_or_404(job_id)
    next_s = job.next_status
    if next_s:
        job.status = next_s
        if next_s == 'complete':
            job.completed_at = datetime.utcnow()
            # Auto-log job completion to today's shift log
            try:
                today_log = get_or_create_today_log()
                patient_label = job.patient_name or job.patient_ref or 'unnamed patient'
                complete_entry = ShiftEntry(
                    shift_id=today_log.id,
                    entry_type='job_note',
                    content=f"Job {job.job_number} completed — {patient_label}.",
                )
                db.session.add(complete_entry)
                today_log.jobs_completed = (today_log.jobs_completed or 0) + 1
            except Exception:
                pass  # Never break the primary job flow
            create_notification(
                'job_complete',
                f"Job Complete: {job.job_number}",
                f"Job for {job.patient_name or 'patient'} marked complete",
            )
        db.session.commit()
        # Award XP for completing a job
        try:
            tech_name = session.get('technician_name')
            if tech_name:
                award_xp(tech_name, 'complete_job')
        except Exception:
            pass
        flash(f"Job {job.job_number} moved to {next_s.replace('_', ' ').title()}.", "success")
        _level = 'success' if next_s == 'complete' else 'info'
        emit_live_event(
            'job_update',
            f'Job {job.job_number} \u2192 {next_s.replace("_", " ").title()}'
            + (f' ({job.patient_name})' if job.patient_name else ''),
            details={'job_id': job.id, 'job_number': job.job_number,
                     'new_status': next_s,
                     'patient': job.patient_name or job.patient_ref or 'Unknown'},
            level=_level,
        )
    else:
        flash("Job is already at its final status.", "info")
    return redirect(request.referrer or url_for("job_detail", job_id=job_id))


# ── Put job on hold ────────────────────────────────────────────────────────────

@app.route("/jobs/<int:job_id>/hold", methods=["POST"])
def job_hold(job_id):
    job = RxJob.query.get_or_404(job_id)
    job.status = 'on_hold'
    db.session.commit()
    flash(f"Job {job.job_number} placed on hold.", "warning")
    return redirect(request.referrer or url_for("job_detail", job_id=job_id))


# ── Re-run matching / match results ───────────────────────────────────────────

@app.route("/jobs/<int:job_id>/match")
def job_match(job_id):
    job = RxJob.query.get_or_404(job_id)
    material_pref = request.args.get("material", "").strip() or None

    od_matches = []
    os_matches = []

    if job.od_sphere is not None:
        od_matches = find_matching_blanks(job.od_sphere, job.od_cylinder, job.od_add, material_pref)

    if job.os_sphere is not None:
        os_matches = find_matching_blanks(job.os_sphere, job.os_cylinder, job.os_add, material_pref)

    materials = db.session.query(LensBlank.material).distinct().order_by(LensBlank.material).all()
    materials = [m[0] for m in materials]

    return render_template(
        "rx_match_results.html",
        job=job,
        od_matches=od_matches,
        os_matches=os_matches,
        material_pref=material_pref or "",
        materials=materials,
    )


# ── Assign blank to job ────────────────────────────────────────────────────────

@app.route("/jobs/<int:job_id>/assign", methods=["POST"])
def job_assign_blank(job_id):
    job = RxJob.query.get_or_404(job_id)
    eye = request.form.get("eye")  # "od" or "os"
    blank_id = request.form.get("blank_id")

    if eye not in ("od", "os") or not blank_id:
        flash("Invalid assignment request.", "danger")
        return redirect(url_for("job_match", job_id=job_id))

    blank = LensBlank.query.get_or_404(int(blank_id))

    if eye == "od":
        job.od_blank_id = blank.id
    else:
        job.os_blank_id = blank.id

    # Advance to matched if at least one blank is now assigned
    if job.status == 'pending' and (job.od_blank_id or job.os_blank_id):
        job.status = 'matched'

    db.session.commit()
    flash(f"Blank {blank.drawer_location} ({blank.material}) assigned to {eye.upper()}.", "success")
    return redirect(url_for("job_match", job_id=job_id))


# ── Confirm pull — deduct inventory ───────────────────────────────────────────

@app.route("/jobs/<int:job_id>/confirm-pull", methods=["POST"])
def job_confirm_pull(job_id):
    job = RxJob.query.get_or_404(job_id)

    errors = []

    if job.od_blank_id:
        od_blank = LensBlank.query.get(job.od_blank_id)
        if od_blank and od_blank.quantity > 0:
            od_blank.quantity -= 1
            txn = StockTransaction(
                lens_id=od_blank.id,
                delta=-1,
                quantity_after=od_blank.quantity,
                transaction_type="job_pull",
                note=f"Job {job.job_number} — OD",
            )
            db.session.add(txn)
        elif od_blank:
            errors.append(f"OD blank {od_blank.drawer_location} has no stock.")

    if job.os_blank_id:
        os_blank = LensBlank.query.get(job.os_blank_id)
        if os_blank and os_blank.quantity > 0:
            os_blank.quantity -= 1
            txn = StockTransaction(
                lens_id=os_blank.id,
                delta=-1,
                quantity_after=os_blank.quantity,
                transaction_type="job_pull",
                note=f"Job {job.job_number} — OS",
            )
            db.session.add(txn)
        elif os_blank:
            errors.append(f"OS blank {os_blank.drawer_location} has no stock.")

    if errors:
        db.session.rollback()
        for err in errors:
            flash(err, "danger")
        return redirect(url_for("job_detail", job_id=job_id))

    job.status = 'pulled'
    db.session.commit()
    flash(f"Blanks pulled for job {job.job_number}. Inventory updated.", "success")
    emit_live_event(
        'stock_pull',
        f'Stock pulled for job {job.job_number}'
        + (f' — {job.patient_name}' if job.patient_name else ''),
        details={'job_id': job.id, 'job_number': job.job_number,
                 'patient': job.patient_name or job.patient_ref or 'Unknown'},
        level='info',
    )
    # Emit low-stock alerts for any blanks that are now low
    for blank_id in [job.od_blank_id, job.os_blank_id]:
        if blank_id:
            _b = LensBlank.query.get(blank_id)
            if _b and _b.is_low_stock:
                emit_live_event(
                    'low_stock',
                    f'\u26a0\ufe0f {_b.material} {_b.drawer_location} running low ({_b.quantity} left)',
                    details={'lens_id': _b.id, 'drawer': _b.drawer_location,
                             'material': _b.material, 'quantity': _b.quantity},
                    level='warning',
                )
    return redirect(url_for("job_detail", job_id=job_id))


# ── CSV Import ─────────────────────────────────────────────────────────────────

IMPORT_CSV_COLUMNS = [
    'drawer_location', 'material', 'base_curve', 'diameter',
    'power_min', 'power_max', 'quantity', 'reorder_point',
]


def _parse_import_csv(file_stream):
    """
    Parse an uploaded CSV file and return a list of row result dicts.
    Each dict has: action ('create'|'update'|'error'), parsed fields, and error message.
    """
    try:
        text = file_stream.read().decode('utf-8-sig')  # strip BOM if present
    except UnicodeDecodeError:
        return None, "File could not be decoded as UTF-8. Please save the CSV as UTF-8."

    reader = csv.DictReader(io.StringIO(text))

    # Normalise header names: strip spaces, lower-case
    if reader.fieldnames is None:
        return None, "CSV file appears to be empty."

    normalised = [h.strip().lower().replace(' ', '_') for h in reader.fieldnames]
    reader.fieldnames = normalised

    required = {'drawer_location', 'material', 'base_curve', 'diameter',
                'power_min', 'power_max', 'quantity'}
    missing = required - set(normalised)
    if missing:
        return None, f"CSV is missing required columns: {', '.join(sorted(missing))}"

    rows = []
    for i, raw in enumerate(reader, start=2):  # row 2 = first data row (row 1 = header)
        row = {'row_num': i, 'raw': raw}
        errors = []

        # Parse fields
        try:
            row['drawer_location'] = raw.get('drawer_location', '').strip().upper()
            if not row['drawer_location']:
                errors.append("drawer_location is empty")
        except Exception:
            errors.append("drawer_location is invalid")

        try:
            row['material'] = raw.get('material', '').strip()
            if not row['material']:
                errors.append("material is empty")
        except Exception:
            errors.append("material is invalid")

        for field in ('base_curve', 'diameter', 'power_min', 'power_max'):
            try:
                row[field] = float(raw.get(field, '').strip())
            except (ValueError, AttributeError):
                errors.append(f"{field} must be a number")
                row[field] = None

        try:
            row['quantity'] = int(raw.get('quantity', '').strip())
            if row['quantity'] < 0:
                errors.append("quantity cannot be negative")
        except (ValueError, AttributeError):
            errors.append("quantity must be a whole number")
            row['quantity'] = None

        try:
            rp_raw = raw.get('reorder_point', '').strip()
            row['reorder_point'] = int(rp_raw) if rp_raw else 5
        except (ValueError, AttributeError):
            row['reorder_point'] = 5

        if not errors and row.get('power_min') is not None and row.get('power_max') is not None:
            if row['power_min'] > row['power_max']:
                errors.append("power_min is greater than power_max")

        if errors:
            row['action'] = 'error'
            row['error'] = '; '.join(errors)
        else:
            # Determine create vs update
            existing = LensBlank.query.filter_by(
                drawer_location=row['drawer_location'],
                material=row['material'],
                base_curve=row['base_curve'],
                diameter=row['diameter'],
            ).first()
            if existing:
                row['action'] = 'update'
                row['existing_id'] = existing.id
                row['existing_qty'] = existing.quantity
                row['qty_after'] = existing.quantity + row['quantity']
            else:
                row['action'] = 'create'

        rows.append(row)

    return rows, None


@app.route('/import-csv', methods=['GET', 'POST'])
def import_csv():
    if request.method == 'POST':
        file = request.files.get('csv_file')
        if not file or file.filename == '':
            flash("Please select a CSV file to upload.", "danger")
            return render_template('import_csv.html', step='upload')

        if not file.filename.lower().endswith('.csv'):
            flash("Only .csv files are accepted.", "danger")
            return render_template('import_csv.html', step='upload')

        rows, parse_error = _parse_import_csv(file.stream)
        if parse_error:
            flash(parse_error, "danger")
            return render_template('import_csv.html', step='upload')

        # Store parsed data in session for confirm step
        session_rows = []
        for r in rows:
            sr = {k: v for k, v in r.items() if k != 'raw'}
            session_rows.append(sr)
        session['import_preview'] = session_rows

        counts = {
            'create': sum(1 for r in rows if r['action'] == 'create'),
            'update': sum(1 for r in rows if r['action'] == 'update'),
            'error': sum(1 for r in rows if r['action'] == 'error'),
        }

        return render_template('import_csv.html', step='preview', rows=rows, counts=counts)

    return render_template('import_csv.html', step='upload')


@app.route('/import-csv/confirm', methods=['POST'])
def import_csv_confirm():
    preview = session.get('import_preview')
    if not preview:
        flash("Import session expired. Please re-upload your CSV.", "warning")
        return redirect(url_for('import_csv'))

    created = 0
    updated = 0
    errors = []

    for row in preview:
        if row['action'] == 'error':
            continue  # skip rows with parse errors

        try:
            if row['action'] == 'create':
                lens = LensBlank(
                    drawer_location=row['drawer_location'],
                    material=row['material'],
                    base_curve=row['base_curve'],
                    diameter=row['diameter'],
                    power_min=row['power_min'],
                    power_max=row['power_max'],
                    quantity=row['quantity'],
                    reorder_point=row['reorder_point'],
                )
                db.session.add(lens)
                db.session.flush()
                if row['quantity'] > 0:
                    txn = StockTransaction(
                        lens_id=lens.id,
                        delta=row['quantity'],
                        quantity_after=row['quantity'],
                        transaction_type='import',
                        note='Bulk CSV import',
                    )
                    db.session.add(txn)
                created += 1

            elif row['action'] == 'update':
                lens = LensBlank.query.get(row['existing_id'])
                if lens is None:
                    errors.append(f"Row {row['row_num']}: Lens {row['drawer_location']} no longer exists.")
                    continue
                qty_added = row['quantity']
                lens.quantity += qty_added
                lens.reorder_point = row['reorder_point']
                if qty_added > 0:
                    txn = StockTransaction(
                        lens_id=lens.id,
                        delta=qty_added,
                        quantity_after=lens.quantity,
                        transaction_type='import',
                        note='Bulk CSV import',
                    )
                    db.session.add(txn)
                updated += 1

        except Exception as exc:
            db.session.rollback()
            errors.append(f"Row {row['row_num']} ({row.get('drawer_location', '?')}): {exc}")
            continue

    db.session.commit()
    session.pop('import_preview', None)

    flash(
        f"Import complete: {created} created, {updated} updated"
        + (f", {len(errors)} error(s)." if errors else "."),
        "success" if not errors else "warning",
    )
    return render_template('import_csv.html', step='results',
                           created=created, updated=updated, import_errors=errors)


@app.route('/export/csv-template')
def export_csv_template():
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(IMPORT_CSV_COLUMNS)
    writer.writerow(['A1', 'CR-39', '4.0', '70.0', '-6.00', '+2.00', '25', '5'])
    writer.writerow(['B3', 'Polycarbonate', '6.0', '65.0', '-12.00', '+4.00', '10', '8'])
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={'Content-Disposition': 'attachment; filename=lens_import_template.csv'},
    )


# ── QR Label Generator ─────────────────────────────────────────────────────────

@app.route('/labels')
def labels():
    lenses = LensBlank.query.order_by(LensBlank.drawer_location).all()
    return render_template('labels.html', lenses=lenses, qrcode_available=QRCODE_AVAILABLE)


@app.route('/labels/drawer/<path:drawer_location>')
def label_qr_drawer(drawer_location):
    """Return a QR code PNG for the given drawer location."""
    if not QRCODE_AVAILABLE:
        return Response("qrcode library not installed. Run: pip install qrcode[pil]",
                        status=503, mimetype='text/plain')
    drawer_location = drawer_location.upper()
    base_url = request.host_url.rstrip('/')
    qr_data = f"{base_url}/drawer-map?drawer={drawer_location}"
    qr = qrcode.QRCode(version=1, box_size=6, border=2)
    qr.add_data(qr_data)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buffer = io.BytesIO()
    img.save(buffer, format='PNG')
    buffer.seek(0)
    return Response(buffer.getvalue(), mimetype='image/png')


@app.route('/labels/qr/<int:lens_id>')
def label_qr_lens(lens_id):
    """Return a QR code PNG for a specific lens by ID (uses drawer location as QR data)."""
    lens = LensBlank.query.get_or_404(lens_id)
    return label_qr_drawer(lens.drawer_location)


@app.route('/labels/print')
def labels_print():
    """
    Print-optimised page for a selection of drawers.
    Query param: ?drawers=A1,B2,C3
    """
    if not QRCODE_AVAILABLE:
        flash("QR code generation requires the qrcode[pil] library. "
              "Run: pip install qrcode[pil]", "danger")
        return redirect(url_for('labels'))

    drawers_param = request.args.get('drawers', '').strip()
    if not drawers_param:
        flash("No drawers selected.", "warning")
        return redirect(url_for('labels'))

    selected = [d.strip().upper() for d in drawers_param.split(',') if d.strip()]

    lenses = []
    for loc in selected:
        lens = LensBlank.query.filter_by(drawer_location=loc).first()
        if lens:
            qr_b64 = generate_qr_code(
                f"{request.host_url.rstrip('/')}/drawer-map?drawer={loc}"
            )
            lenses.append({'lens': lens, 'qr_b64': qr_b64})

    if not lenses:
        flash("None of the selected drawers were found in inventory.", "warning")
        return redirect(url_for('labels'))

    return render_template('labels_print.html', lenses=lenses)


# ── Stockout Forecast ──────────────────────────────────────────────────────────

def compute_stockout_forecasts():
    """
    For each LensBlank, compute burn rate from 30-day transactions and
    predict when it will stock out.

    Returns a list of dicts:
      {lens, burn_rate, days_remaining, predicted_date, urgency, status_label}
    The top 10 fastest-burning entries also receive sparkline_dates / sparkline_values.
    """
    today = date.today()
    cutoff = datetime.utcnow() - timedelta(days=30)

    # Pre-fetch all negative deltas in the last 30 days, grouped by lens_id
    consumption_rows = (
        db.session.query(
            StockTransaction.lens_id,
            func.sum(StockTransaction.delta).label("total_consumed"),
        )
        .filter(
            StockTransaction.created_at >= cutoff,
            StockTransaction.delta < 0,
        )
        .group_by(StockTransaction.lens_id)
        .all()
    )
    consumption_map = {row.lens_id: abs(row.total_consumed) for row in consumption_rows}

    lenses = LensBlank.query.order_by(LensBlank.drawer_location).all()

    forecasts = []
    for lens in lenses:
        total_consumed = consumption_map.get(lens.id, 0)
        burn_rate = total_consumed / 30.0  # units per day

        if lens.quantity == 0:
            days_remaining = 0
            predicted_date = today
            status_label = "Already out of stock"
            urgency = "critical"
        elif burn_rate > 0:
            days_remaining = lens.quantity / burn_rate
            predicted_date = today + timedelta(days=days_remaining)
            if days_remaining <= 7:
                urgency = "critical"
            elif days_remaining <= 14:
                urgency = "warning"
            elif days_remaining <= 30:
                urgency = "watch"
            else:
                urgency = "safe"
            status_label = None
        else:
            days_remaining = None
            predicted_date = None
            urgency = "safe"
            status_label = "No usage \u2014 unknown"

        forecasts.append({
            "lens": lens,
            "burn_rate": round(burn_rate, 3),
            "days_remaining": days_remaining,
            "predicted_date": predicted_date,
            "urgency": urgency,
            "status_label": status_label,
        })

    # Sort: already-out first, then ascending days_remaining, unknowns last
    def _sort_key(f):
        if f["lens"].quantity == 0:
            return (0, 0)
        if f["days_remaining"] is None:
            return (2, 0)
        return (1, f["days_remaining"])

    forecasts.sort(key=_sort_key)

    # Build sparkline data for the top 10 fastest-burning SKUs
    burning = sorted(
        [f for f in forecasts if f["burn_rate"] > 0],
        key=lambda f: f["burn_rate"],
        reverse=True,
    )[:10]

    spark_dates = [(today - timedelta(days=29 - i)).strftime("%b %d") for i in range(30)]

    for f in burning:
        daily_rows = (
            db.session.query(
                func.date(StockTransaction.created_at).label("day"),
                func.sum(StockTransaction.delta).label("total"),
            )
            .filter(
                StockTransaction.lens_id == f["lens"].id,
                StockTransaction.created_at >= cutoff,
                StockTransaction.delta < 0,
            )
            .group_by(func.date(StockTransaction.created_at))
            .all()
        )
        daily_map = {str(row.day): abs(row.total) for row in daily_rows}

        spark_values = []
        for i in range(30):
            day_str = (today - timedelta(days=29 - i)).strftime("%Y-%m-%d")
            spark_values.append(daily_map.get(day_str, 0))

        f["sparkline_dates"] = spark_dates
        f["sparkline_values"] = spark_values

    return forecasts


@app.route("/forecast")
def forecast():
    import json as _json

    today = date.today()
    forecasts = compute_stockout_forecasts()

    # ── Summary counts ──────────────────────────────────────────────────────
    already_out_count = sum(1 for f in forecasts if f["lens"].quantity == 0)
    critical_count = sum(
        1 for f in forecasts
        if f["urgency"] == "critical" and f["lens"].quantity > 0
    )
    warning_count = sum(1 for f in forecasts if f["urgency"] == "warning")
    safe_count = sum(1 for f in forecasts if f["urgency"] == "safe")

    # "Next stockout in X days" headline
    with_days = [
        f for f in forecasts
        if f["days_remaining"] is not None and f["lens"].quantity > 0
    ]
    next_stockout_days = round(min(f["days_remaining"] for f in with_days)) if with_days else None

    # ── Build 60-day calendar data (JSON-serialisable) ──────────────────────
    calendar_data = defaultdict(list)
    for f in forecasts:
        if f["predicted_date"] is not None and f["lens"].quantity > 0:
            key = f["predicted_date"].strftime("%Y-%m-%d")
            calendar_data[key].append({
                "lens_id": f["lens"].id,
                "drawer": f["lens"].drawer_location,
                "material": f["lens"].material,
                "power_range": f["lens"].power_range_display,
                "qty": f["lens"].quantity,
                "burn_rate": f["burn_rate"],
                "days_remaining": (
                    round(f["days_remaining"], 1)
                    if f["days_remaining"] is not None else None
                ),
                "urgency": f["urgency"],
            })

    # ── Build calendar week structure for template rendering ──────────────
    # Start on the Sunday of the week containing today
    days_since_sunday = (today.weekday() + 1) % 7
    cal_start = today - timedelta(days=days_since_sunday)
    cal_end = today + timedelta(days=60)
    # Pad to the Saturday that closes cal_end's week
    days_until_saturday = (5 - cal_end.weekday()) % 7
    cal_end_padded = cal_end + timedelta(days=days_until_saturday)

    weeks = []
    current = cal_start
    while current <= cal_end_padded:
        week = []
        for _ in range(7):
            day_key = current.strftime("%Y-%m-%d")
            entries = calendar_data.get(day_key, [])
            week.append({
                "date": current,
                "date_str": day_key,
                "day_num": current.day,
                "month_short": current.strftime("%b"),
                "is_today": current == today,
                "is_past": current < today,
                "in_range": today <= current <= today + timedelta(days=60),
                "entries": entries,
                "critical_count": sum(1 for e in entries if e["urgency"] == "critical"),
                "warning_count": sum(1 for e in entries if e["urgency"] == "warning"),
                "watch_count": sum(1 for e in entries if e["urgency"] == "watch"),
            })
            current += timedelta(days=1)
        weeks.append(week)

    sparkline_skus = [f for f in forecasts if "sparkline_values" in f]
    calendar_json = _json.dumps(dict(calendar_data))

    return render_template(
        "forecast.html",
        forecasts=forecasts,
        weeks=weeks,
        today=today,
        today_str=today.strftime("%Y-%m-%d"),
        already_out_count=already_out_count,
        critical_count=critical_count,
        warning_count=warning_count,
        safe_count=safe_count,
        next_stockout_days=next_stockout_days,
        sparkline_skus=sparkline_skus,
        calendar_json=calendar_json,
    )


# ── Inventory Health Dashboard ─────────────────────────────────────────────────

@app.route("/health")
def health_dashboard():
    grade_filter = request.args.get("grade", "").upper()

    lenses = LensBlank.query.order_by(LensBlank.drawer_location).all()

    sixty_days_ago = datetime.utcnow() - timedelta(days=60)

    # Build scored list
    scored = []
    for lens in lenses:
        score = lens.health_score
        grade, variant, _ = lens.health_grade

        recent_txn = StockTransaction.query.filter(
            StockTransaction.lens_id == lens.id,
            StockTransaction.created_at >= sixty_days_ago
        ).first()

        days = lens.days_of_stock_remaining
        chips = []
        if lens.quantity == 0:
            chips.append(('CRITICAL', 'danger'))
        elif lens.quantity <= lens.reorder_point:
            chips.append(('LOW STOCK', 'warning'))
        if not recent_txn:
            chips.append(('STALE', 'secondary'))
        if days is not None and days <= 3 and lens.quantity > 0:
            chips.append(('CRITICAL', 'danger'))
        elif days is not None and days <= 7 and lens.quantity > 0:
            chips.append(('URGENT', 'danger'))
        elif days is not None and days <= 14 and lens.quantity > 0:
            chips.append(('WATCH', 'warning'))

        scored.append({
            'lens': lens,
            'score': score,
            'grade': grade,
            'variant': variant,
            'days': days,
            'chips': chips,
            'is_stale': not recent_txn,
        })

    # Sort worst first
    scored.sort(key=lambda x: x['score'])

    # Grade distribution counts
    grade_counts = {'A': 0, 'B': 0, 'C': 0, 'D': 0, 'F': 0}
    for item in scored:
        grade_counts[item['grade']] += 1

    # Overall lab health score (weighted average)
    if scored:
        overall_score = round(sum(x['score'] for x in scored) / len(scored))
    else:
        overall_score = 100

    # Overall grade and variant
    if overall_score >= 85:
        overall_grade, overall_variant = 'A', 'success'
    elif overall_score >= 70:
        overall_grade, overall_variant = 'B', 'info'
    elif overall_score >= 50:
        overall_grade, overall_variant = 'C', 'warning'
    elif overall_score >= 30:
        overall_grade, overall_variant = 'D', 'orange'
    else:
        overall_grade, overall_variant = 'F', 'danger'

    # Subtitle message
    attention_count = sum(1 for x in scored if x['grade'] in ('D', 'F'))
    if attention_count == 0:
        subtitle = "All systems healthy"
    elif attention_count == 1:
        subtitle = "1 SKU needs attention"
    else:
        subtitle = f"{attention_count} SKUs need attention"

    # Smart recommendations
    recommendations = []
    stockout_7d = [x for x in scored if x['days'] is not None and x['days'] <= 7 and x['lens'].quantity > 0]
    if stockout_7d:
        recommendations.append({
            'icon': 'exclamation-octagon-fill',
            'color': 'danger',
            'text': f"{len(stockout_7d)} SKU{'s' if len(stockout_7d) != 1 else ''} will stock out within 7 days",
        })

    reorder_now = [x for x in scored if x['lens'].quantity <= x['lens'].reorder_point]
    if reorder_now:
        recommendations.append({
            'icon': 'box-seam',
            'color': 'warning',
            'text': f"Recommended to reorder {len(reorder_now)} SKU{'s' if len(reorder_now) != 1 else ''} immediately",
        })

    stale_items = [x for x in scored if x['is_stale']]
    if stale_items:
        recommendations.append({
            'icon': 'moon-stars',
            'color': 'secondary',
            'text': f"{len(stale_items)} SKU{'s' if len(stale_items) != 1 else ''} haven't moved in 60+ days — consider reducing stock",
        })

    with_days = [x for x in scored if x['days'] is not None]
    if with_days:
        top = max(with_days, key=lambda x: x['days'])
        recommendations.append({
            'icon': 'star-fill',
            'color': 'success',
            'text': (
                f"Top performer: {top['lens'].drawer_location} {top['lens'].material} "
                f"has {top['days']} days of stock"
            ),
        })

    zero_stock = [x for x in scored if x['lens'].quantity == 0]
    if zero_stock:
        recommendations.append({
            'icon': 'x-circle-fill',
            'color': 'danger',
            'text': f"{len(zero_stock)} SKU{'s' if len(zero_stock) != 1 else ''} completely out of stock",
        })

    # Score band distribution for bar chart
    bands = {'0-20': 0, '21-40': 0, '41-60': 0, '61-80': 0, '81-100': 0}
    for x in scored:
        s = x['score']
        if s <= 20:
            bands['0-20'] += 1
        elif s <= 40:
            bands['21-40'] += 1
        elif s <= 60:
            bands['41-60'] += 1
        elif s <= 80:
            bands['61-80'] += 1
        else:
            bands['81-100'] += 1

    # Apply grade filter to display list only
    filtered = scored
    if grade_filter in grade_counts:
        filtered = [x for x in scored if x['grade'] == grade_filter]

    return render_template(
        "health.html",
        scored=filtered,
        overall_score=overall_score,
        overall_grade=overall_grade,
        overall_variant=overall_variant,
        subtitle=subtitle,
        grade_counts=grade_counts,
        grade_filter=grade_filter,
        recommendations=recommendations,
        band_labels=list(bands.keys()),
        band_data=list(bands.values()),
        total_skus=len(scored),
    )


# ── Shift Log helpers ──────────────────────────────────────────────────────────

def get_or_create_today_log():
    """Return today's ShiftLog, creating one if it doesn't exist yet."""
    today = datetime.utcnow().date()
    log = ShiftLog.query.filter_by(shift_date=today).first()
    if not log:
        log = ShiftLog(shift_date=today)
        db.session.add(log)
        db.session.commit()
    return log


def _shift_entry_to_dict(entry):
    return {
        'id': entry.id,
        'shift_id': entry.shift_id,
        'entry_type': entry.entry_type,
        'entry_type_icon': entry.entry_type_icon,
        'entry_type_color': entry.entry_type_color,
        'content': entry.content,
        'is_resolved': entry.is_resolved,
        'priority': entry.priority,
        'created_at': entry.created_at.strftime('%H:%M'),
        'lens_id': entry.lens_id,
        'lens_label': (
            f"Drawer {entry.lens.drawer_location} — {entry.lens.material}"
            if entry.lens else None
        ),
    }


# ── Shift Log — listing ────────────────────────────────────────────────────────

@app.route('/shift-log')
def shift_log_list():
    page = request.args.get('page', 1, type=int)
    logs = (
        ShiftLog.query
        .order_by(ShiftLog.shift_date.desc(), ShiftLog.created_at.desc())
        .paginate(page=page, per_page=20, error_out=False)
    )

    today = datetime.utcnow().date()
    week_start = today - timedelta(days=today.weekday())
    shifts_this_week = ShiftLog.query.filter(ShiftLog.shift_date >= week_start).count()

    open_issues = ShiftEntry.query.filter_by(entry_type='issue', is_resolved=False).count()

    last_log = (
        ShiftLog.query
        .filter(ShiftLog.shift_date < today)
        .order_by(ShiftLog.shift_date.desc())
        .first()
    )

    return render_template(
        'shift_log.html',
        logs=logs,
        shifts_this_week=shifts_this_week,
        open_issues=open_issues,
        last_log=last_log,
    )


# ── Shift Log — today's live log ───────────────────────────────────────────────

@app.route('/shift-log/today')
def shift_log_today():
    log = get_or_create_today_log()

    today = datetime.utcnow().date()
    prev_issues = (
        ShiftEntry.query
        .join(ShiftLog)
        .filter(
            ShiftLog.shift_date < today,
            ShiftEntry.entry_type == 'issue',
            ShiftEntry.is_resolved == False,
        )
        .order_by(ShiftEntry.created_at.desc())
        .all()
    )

    lenses = LensBlank.query.order_by(LensBlank.drawer_location).all()

    return render_template(
        'shift_today.html',
        log=log,
        prev_issues=prev_issues,
        lenses=lenses,
    )


# ── Shift Log — add entry (AJAX) ───────────────────────────────────────────────

@app.route('/shift-log/today/entry', methods=['POST'])
def shift_log_add_entry():
    log = get_or_create_today_log()
    data = request.get_json(silent=True) or request.form

    content = (data.get('content') or '').strip()
    if not content:
        return jsonify({'error': 'Content is required.'}), 400

    entry_type = data.get('entry_type', 'note')
    priority = data.get('priority', 'normal')
    lens_id_raw = data.get('lens_id')
    lens_id = int(lens_id_raw) if lens_id_raw and str(lens_id_raw).isdigit() else None

    entry = ShiftEntry(
        shift_id=log.id,
        entry_type=entry_type,
        content=content,
        priority=priority,
        lens_id=lens_id,
    )
    if entry_type == 'issue':
        log.has_issues = True

    db.session.add(entry)
    db.session.commit()
    return jsonify({'ok': True, 'entry': _shift_entry_to_dict(entry)})


# ── Shift Log — update metadata ────────────────────────────────────────────────

@app.route('/shift-log/today/update', methods=['POST'])
def shift_log_update_today():
    log = get_or_create_today_log()

    log.technician_name = request.form.get('technician_name', '').strip() or None
    log.shift_type = request.form.get('shift_type', 'day')
    log.summary = request.form.get('summary', '').strip() or None
    log.handoff_notes = request.form.get('handoff_notes', '').strip() or None

    jobs_completed_raw = request.form.get('jobs_completed', '0')
    jobs_started_raw = request.form.get('jobs_started', '0')
    try:
        log.jobs_completed = int(jobs_completed_raw)
    except ValueError:
        log.jobs_completed = 0
    try:
        log.jobs_started = int(jobs_started_raw)
    except ValueError:
        log.jobs_started = 0

    db.session.commit()
    flash('Shift details updated.', 'success')
    return redirect(url_for('shift_log_today'))


# ── Shift Log — view specific log ──────────────────────────────────────────────

@app.route('/shift-log/<int:log_id>')
def shift_log_detail(log_id):
    log = ShiftLog.query.get_or_404(log_id)
    today = datetime.utcnow().date()
    return render_template('shift_log_detail.html', log=log, today=today)


# ── Shift Log — close / handoff ────────────────────────────────────────────────

@app.route('/shift-log/<int:log_id>/close', methods=['POST'])
def shift_log_close(log_id):
    log = ShiftLog.query.get_or_404(log_id)

    # Auto-build handoff notes from unresolved issues + urgent entries if currently blank
    if not log.handoff_notes:
        lines = []
        for e in log.entries:
            if e.entry_type == 'issue' and not e.is_resolved:
                lines.append(f"[OPEN ISSUE] {e.content}")
            elif e.priority == 'urgent':
                lines.append(f"[URGENT] {e.content}")
        if lines:
            log.handoff_notes = '\n'.join(lines)

    summary_from_form = request.form.get('summary', '').strip()
    if summary_from_form:
        log.summary = summary_from_form

    db.session.commit()
    flash(f'Shift for {log.shift_date} closed. Handoff notes saved.', 'success')
    return redirect(url_for('shift_log_detail', log_id=log.id))


# ── Shift Log — toggle entry resolved ─────────────────────────────────────────

@app.route('/shift-log/entry/<int:entry_id>/resolve', methods=['POST'])
def shift_entry_resolve(entry_id):
    entry = ShiftEntry.query.get_or_404(entry_id)
    entry.is_resolved = not entry.is_resolved
    db.session.commit()

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({'ok': True, 'is_resolved': entry.is_resolved})

    return redirect(request.referrer or url_for('shift_log_today'))


# ── Shift Log — delete entry ───────────────────────────────────────────────────

@app.route('/shift-log/entry/<int:entry_id>', methods=['DELETE'])
def shift_entry_delete(entry_id):
    entry = ShiftEntry.query.get_or_404(entry_id)
    db.session.delete(entry)
    db.session.commit()
    return jsonify({'ok': True})


# ── Shift Log — API: today's log as JSON ──────────────────────────────────────

@app.route('/api/shift-log/today')
def api_shift_log_today():
    log = get_or_create_today_log()
    return jsonify({
        'id': log.id,
        'shift_date': log.shift_date.isoformat(),
        'shift_type': log.shift_type,
        'technician_name': log.technician_name,
        'summary': log.summary,
        'jobs_completed': log.jobs_completed,
        'jobs_started': log.jobs_started,
        'has_issues': log.has_issues,
        'entry_count': log.entry_count,
        'issue_count': log.issue_count,
        'entries': [_shift_entry_to_dict(e) for e in log.entries],
    })


# ── Shift Log — API: unresolved issue count (navbar badge) ────────────────────

@app.route('/api/shift-log/unresolved')
def api_shift_log_unresolved():
    count = ShiftEntry.query.filter_by(entry_type='issue', is_resolved=False).count()
    return jsonify({'count': count})


# ── Batch Operations ───────────────────────────────────────────────────────────

def _parse_lens_ids(raw):
    """Parse a comma-separated string of lens IDs into a list of ints."""
    ids = []
    for part in (raw or '').split(','):
        part = part.strip()
        if part.isdigit():
            ids.append(int(part))
    return ids


@app.route('/batch/adjust', methods=['POST'])
def batch_adjust():
    lens_ids = _parse_lens_ids(request.form.get('lens_ids', ''))
    note = request.form.get('note', '').strip() or None
    try:
        delta = int(request.form.get('delta', 0))
    except ValueError:
        return jsonify({'success': False, 'error': 'Invalid delta value'}), 400

    if not lens_ids:
        return jsonify({'success': False, 'error': 'No lens IDs provided'}), 400

    updated = []
    errors = []
    for lid in lens_ids:
        lens = LensBlank.query.get(lid)
        if not lens:
            errors.append(f'Lens {lid} not found')
            continue
        old_qty = lens.quantity
        lens.quantity = max(0, lens.quantity + delta)
        actual_delta = lens.quantity - old_qty
        if actual_delta != 0:
            txn = StockTransaction(
                lens_id=lens.id,
                delta=actual_delta,
                quantity_after=lens.quantity,
                transaction_type='adjustment',
                note=note or f'Batch adjust {delta:+d}',
            )
            db.session.add(txn)
        updated.append(lens.to_dict())

    db.session.commit()
    emit_live_event(
        'batch_adjust',
        f'Batch adjusted {len(updated)} item{"s" if len(updated) != 1 else ""}',
        details={'count': len(updated), 'type': 'batch',
                 'message': f'Batch adjusted {len(updated)} items'},
        level='info',
    )
    return jsonify({'success': True, 'updated': updated, 'errors': errors})


@app.route('/batch/receive', methods=['POST'])
def batch_receive():
    lens_ids = _parse_lens_ids(request.form.get('lens_ids', ''))
    note = request.form.get('note', '').strip() or None
    try:
        quantity = int(request.form.get('quantity', 0))
    except ValueError:
        return jsonify({'success': False, 'error': 'Invalid quantity value'}), 400

    if quantity < 1:
        return jsonify({'success': False, 'error': 'Quantity must be at least 1'}), 400

    if not lens_ids:
        return jsonify({'success': False, 'error': 'No lens IDs provided'}), 400

    updated = []
    errors = []
    for lid in lens_ids:
        lens = LensBlank.query.get(lid)
        if not lens:
            errors.append(f'Lens {lid} not found')
            continue
        lens.quantity += quantity
        txn = StockTransaction(
            lens_id=lens.id,
            delta=quantity,
            quantity_after=lens.quantity,
            transaction_type='receive',
            note=note or f'Batch receive +{quantity}',
        )
        db.session.add(txn)
        updated.append(lens.to_dict())

    db.session.commit()
    emit_live_event(
        'batch_receive',
        f'Batch received {len(updated)} item{"s" if len(updated) != 1 else ""}',
        details={'count': len(updated), 'type': 'batch',
                 'message': f'Batch received {len(updated)} items'},
        level='success',
    )
    return jsonify({'success': True, 'updated': updated, 'errors': errors})


@app.route('/batch/export')
def batch_export():
    ids_raw = request.args.get('ids', '')
    lens_ids = _parse_lens_ids(ids_raw)
    if not lens_ids:
        return Response('No IDs provided', status=400)

    lenses = LensBlank.query.filter(LensBlank.id.in_(lens_ids)).order_by(LensBlank.drawer_location).all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        'ID', 'Drawer Location', 'Material', 'Base Curve', 'Diameter',
        'Power Min', 'Power Max', 'Quantity', 'Reorder Point', 'Date Added',
    ])
    for lens in lenses:
        writer.writerow([
            lens.id,
            lens.drawer_location,
            lens.material,
            f'{lens.base_curve:.2f}',
            f'{lens.diameter:.1f}',
            f'{lens.power_min:+.2f}',
            f'{lens.power_max:+.2f}',
            lens.quantity,
            lens.reorder_point,
            lens.date_added.strftime('%Y-%m-%d'),
        ])

    filename = f'batch_export_{date.today().isoformat()}.csv'
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={'Content-Disposition': f'attachment; filename={filename}'},
    )


# ── Waste / Loss Tracking ───────────────────────────────────────────────────────

WASTE_REASONS = ['broken', 'scratched', 'wrong_order', 'expired', 'contaminated', 'other']


@app.route('/waste/<int:lens_id>', methods=['POST'])
def waste_log(lens_id):
    lens = LensBlank.query.get_or_404(lens_id)

    try:
        quantity = int(request.form.get('quantity', 1))
        if quantity < 1:
            raise ValueError
    except ValueError:
        flash('Quantity must be a positive integer.', 'danger')
        return redirect(request.referrer or url_for('index'))

    reason = request.form.get('reason', 'other').strip()
    if reason not in WASTE_REASONS:
        reason = 'other'

    description = request.form.get('description', '').strip() or None
    technician = request.form.get('technician', '').strip() or None

    # Deduct from inventory (floor at 0)
    old_qty = lens.quantity
    lens.quantity = max(0, lens.quantity - quantity)
    actual_delta = lens.quantity - old_qty  # will be negative or 0

    # Create StockTransaction
    if actual_delta != 0:
        txn = StockTransaction(
            lens_id=lens.id,
            delta=actual_delta,
            quantity_after=lens.quantity,
            transaction_type='waste',
            note=f'Waste: {reason}' + (f' — {description}' if description else ''),
        )
        db.session.add(txn)

    # Create WasteRecord
    record = WasteRecord(
        lens_id=lens.id,
        quantity=quantity,
        reason=reason,
        description=description,
        technician=technician,
    )
    db.session.add(record)

    create_notification(
        'waste_logged',
        f"Waste Logged: {lens.drawer_location}",
        f"{quantity} unit{'s' if quantity != 1 else ''} of {lens.material} wasted — {reason.replace('_', ' ')}",
        lens.id,
    )

    db.session.commit()

    emit_live_event(
        'waste',
        f'Waste logged: {quantity}x {lens.material} ({reason.replace("_", " ")}) \u2192 {lens.drawer_location}',
        details={'lens_id': lens.id, 'drawer': lens.drawer_location,
                 'material': lens.material, 'qty': quantity, 'reason': reason},
        level='warning',
    )
    if lens.is_low_stock:
        emit_live_event(
            'low_stock',
            f'\u26a0\ufe0f {lens.material} {lens.drawer_location} running low ({lens.quantity} left)',
            details={'lens_id': lens.id, 'drawer': lens.drawer_location,
                     'material': lens.material, 'quantity': lens.quantity},
            level='warning',
        )

    # Award XP for logging waste (honesty points)
    try:
        tech_name = session.get('technician_name') or technician
        if tech_name:
            award_xp(tech_name, 'waste_logged', {'quantity': quantity})
    except Exception:
        pass

    flash(
        f'Waste recorded: {quantity} unit{"s" if quantity != 1 else ""} of '
        f'{lens.material} BC {lens.base_curve:.2f} — {reason.replace("_", " ").title()}.',
        'warning',
    )
    return redirect(request.referrer or url_for('index'))


@app.route('/dead-zone')
def dead_zone():
    return render_template('dead_zone.html')


@app.route('/waste')
def waste_dashboard():
    page = request.args.get('page', 1, type=int)
    reason_filter = request.args.get('reason', '').strip()
    per_page = 20

    now = datetime.utcnow()
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    # Stats this month
    month_records = WasteRecord.query.filter(WasteRecord.created_at >= month_start).all()
    events_this_month = len(month_records)
    units_this_month = sum(r.quantity for r in month_records)

    # Most common reason this month
    reason_counts = defaultdict(int)
    for r in month_records:
        reason_counts[r.reason] += 1
    most_common_reason = max(reason_counts, key=reason_counts.get) if reason_counts else None

    # All-time units wasted by reason for doughnut chart
    all_records = WasteRecord.query.all()
    all_reason_units = defaultdict(int)
    for r in all_records:
        all_reason_units[r.reason] += r.quantity

    doughnut_labels = [label.replace('_', ' ').title() for label in WASTE_REASONS]
    doughnut_data = [all_reason_units.get(r, 0) for r in WASTE_REASONS]

    # 30-day trend
    thirty_days_ago = now - timedelta(days=30)
    trend_records = WasteRecord.query.filter(WasteRecord.created_at >= thirty_days_ago).all()
    daily_events = defaultdict(int)
    daily_units_map = defaultdict(int)
    for r in trend_records:
        day = r.created_at.strftime('%Y-%m-%d')
        daily_events[day] += 1
        daily_units_map[day] += r.quantity

    trend_labels = []
    trend_event_data = []
    trend_unit_data = []
    for i in range(29, -1, -1):
        day = (now - timedelta(days=i)).strftime('%Y-%m-%d')
        label = (now - timedelta(days=i)).strftime('%b %d')
        trend_labels.append(label)
        trend_event_data.append(daily_events.get(day, 0))
        trend_unit_data.append(daily_units_map.get(day, 0))

    # Top 5 most wasted lenses (by total units)
    top_waste_query = (
        db.session.query(
            WasteRecord.lens_id,
            func.count(WasteRecord.id).label('event_count'),
            func.sum(WasteRecord.quantity).label('total_units'),
        )
        .group_by(WasteRecord.lens_id)
        .order_by(func.sum(WasteRecord.quantity).desc())
        .limit(5)
        .all()
    )
    top_wasted = []
    for row in top_waste_query:
        lens = LensBlank.query.get(row.lens_id)
        if lens:
            top_wasted.append({
                'lens': lens,
                'event_count': row.event_count,
                'total_units': row.total_units,
            })

    top_waste_labels = [f'{tw["lens"].drawer_location} {tw["lens"].material}' for tw in top_wasted]
    top_waste_data = [tw['total_units'] for tw in top_wasted]

    # Paginated log
    log_query = WasteRecord.query.order_by(WasteRecord.created_at.desc())
    if reason_filter and reason_filter in WASTE_REASONS:
        log_query = log_query.filter(WasteRecord.reason == reason_filter)

    total_log = log_query.count()
    total_pages = max(1, (total_log + per_page - 1) // per_page)
    page = max(1, min(page, total_pages))
    log_records = log_query.offset((page - 1) * per_page).limit(per_page).all()

    return render_template(
        'waste.html',
        events_this_month=events_this_month,
        units_this_month=units_this_month,
        most_common_reason=most_common_reason,
        doughnut_labels=doughnut_labels,
        doughnut_data=doughnut_data,
        trend_labels=trend_labels,
        trend_event_data=trend_event_data,
        trend_unit_data=trend_unit_data,
        top_waste_labels=top_waste_labels,
        top_waste_data=top_waste_data,
        top_wasted=top_wasted,
        log_records=log_records,
        page=page,
        total_pages=total_pages,
        reason_filter=reason_filter,
        waste_reasons=WASTE_REASONS,
    )


# ── Notification API ───────────────────────────────────────────────────────────

@app.route('/api/notifications')
def api_notifications():
    notifs = (
        Notification.query
        .order_by(Notification.created_at.desc())
        .limit(20)
        .all()
    )
    return jsonify([n.to_dict() for n in notifs])


@app.route('/api/notifications/count')
def api_notifications_count():
    unread = Notification.query.filter_by(is_read=False).count()
    return jsonify({'unread_count': unread})


@app.route('/api/notifications/mark-read', methods=['POST'])
def api_notifications_mark_read():
    Notification.query.filter_by(is_read=False).update({'is_read': True})
    db.session.commit()
    return jsonify({'success': True})


@app.route('/api/notifications/<int:notif_id>/read', methods=['POST'])
def api_notification_read(notif_id):
    notif = Notification.query.get_or_404(notif_id)
    notif.is_read = True
    db.session.commit()
    return jsonify({'success': True})


# ── Notifications full page ────────────────────────────────────────────────────

@app.route('/notifications')
def notifications_page():
    type_filter = request.args.get('type', '').strip()
    read_filter = request.args.get('read', '').strip()  # 'unread' or ''
    page = request.args.get('page', 1, type=int)
    per_page = 30

    query = Notification.query

    if type_filter in ('low_stock', 'out_of_stock', 'job_complete', 'job_pull',
                       'stock_received', 'waste_logged', 'po_received', 'forecast_alert'):
        query = query.filter(Notification.notification_type == type_filter)

    if read_filter == 'unread':
        query = query.filter(Notification.is_read == False)

    query = query.order_by(Notification.created_at.desc())

    total = query.count()
    total_pages = max(1, (total + per_page - 1) // per_page)
    page = max(1, min(page, total_pages))
    notifs = query.offset((page - 1) * per_page).limit(per_page).all()

    unread_count = Notification.query.filter_by(is_read=False).count()

    # Group into date buckets for timeline display
    today = datetime.utcnow().date()
    yesterday = today - timedelta(days=1)
    grouped = []
    current_label = None
    current_items = []

    for n in notifs:
        n_date = n.created_at.date()
        if n_date == today:
            label = "Today"
        elif n_date == yesterday:
            label = "Yesterday"
        else:
            label = n.created_at.strftime("%B %d, %Y")

        if label != current_label:
            if current_items:
                grouped.append({'label': current_label, 'items': current_items})
            current_label = label
            current_items = [n]
        else:
            current_items.append(n)

    if current_items:
        grouped.append({'label': current_label, 'items': current_items})

    return render_template(
        'notifications.html',
        grouped=grouped,
        unread_count=unread_count,
        page=page,
        total_pages=total_pages,
        type_filter=type_filter,
        read_filter=read_filter,
        total=total,
    )


@app.route('/notifications/clear-old', methods=['POST'])
def notifications_clear_old():
    cutoff = datetime.utcnow() - timedelta(days=7)
    deleted = (
        Notification.query
        .filter(Notification.is_read == True, Notification.created_at < cutoff)
        .delete()
    )
    db.session.commit()
    flash(f"Cleared {deleted} old read notification{'s' if deleted != 1 else ''}.", "success")
    return redirect(url_for('notifications_page'))


@app.route('/api/waste/stats')
def api_waste_stats():
    now = datetime.utcnow()
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    month_records = WasteRecord.query.filter(WasteRecord.created_at >= month_start).all()
    reason_counts = defaultdict(int)
    for r in month_records:
        reason_counts[r.reason] += 1

    return jsonify({
        'events_this_month': len(month_records),
        'units_this_month': sum(r.quantity for r in month_records),
        'by_reason': dict(reason_counts),
    })


# ── Suppliers ──────────────────────────────────────────────────────────────────

@app.route('/suppliers')
def suppliers():
    active_only = request.args.get('active_only', '')
    query = Supplier.query
    if active_only:
        query = query.filter_by(is_active=True)
    all_suppliers = query.order_by(Supplier.name).all()
    return render_template('suppliers.html', suppliers=all_suppliers, active_only=active_only)


@app.route('/suppliers/new', methods=['GET', 'POST'])
def supplier_new():
    if request.method == 'POST':
        try:
            avg_lead = request.form.get('avg_lead_days', '7').strip()
            avg_lead = int(avg_lead) if avg_lead else 7
            supplier = Supplier(
                name=request.form['name'].strip(),
                contact_name=request.form.get('contact_name', '').strip() or None,
                email=request.form.get('email', '').strip() or None,
                phone=request.form.get('phone', '').strip() or None,
                website=request.form.get('website', '').strip() or None,
                notes=request.form.get('notes', '').strip() or None,
                avg_lead_days=avg_lead,
                is_active=True,
            )
            db.session.add(supplier)
            db.session.commit()
            flash(f"Supplier '{supplier.name}' added.", 'success')
            return redirect(url_for('supplier_detail', supplier_id=supplier.id))
        except (ValueError, KeyError) as e:
            flash(f"Invalid input: {e}", 'danger')
    return render_template('supplier_form.html', supplier=None)


@app.route('/suppliers/<int:supplier_id>')
def supplier_detail(supplier_id):
    supplier = Supplier.query.get_or_404(supplier_id)
    year_start = datetime(datetime.utcnow().year, 1, 1)
    total_ordered_year = db.session.query(
        db.func.sum(POItem.quantity_ordered)
    ).join(PurchaseOrder).filter(
        PurchaseOrder.supplier_id == supplier_id,
        PurchaseOrder.status.in_(['ordered', 'partial', 'received']),
        PurchaseOrder.created_at >= year_start,
    ).scalar() or 0

    recent_pos = (
        PurchaseOrder.query
        .filter_by(supplier_id=supplier_id)
        .order_by(PurchaseOrder.created_at.desc())
        .limit(10)
        .all()
    )
    return render_template(
        'supplier_detail.html',
        supplier=supplier,
        total_ordered_year=total_ordered_year,
        recent_pos=recent_pos,
    )


@app.route('/suppliers/<int:supplier_id>/edit', methods=['POST'])
def supplier_edit(supplier_id):
    supplier = Supplier.query.get_or_404(supplier_id)
    try:
        avg_lead = request.form.get('avg_lead_days', '7').strip()
        avg_lead = int(avg_lead) if avg_lead else 7
        supplier.name = request.form['name'].strip()
        supplier.contact_name = request.form.get('contact_name', '').strip() or None
        supplier.email = request.form.get('email', '').strip() or None
        supplier.phone = request.form.get('phone', '').strip() or None
        supplier.website = request.form.get('website', '').strip() or None
        supplier.notes = request.form.get('notes', '').strip() or None
        supplier.avg_lead_days = avg_lead
        supplier.is_active = request.form.get('is_active') == 'on'
        db.session.commit()
        flash(f"Supplier '{supplier.name}' updated.", 'success')
    except (ValueError, KeyError) as e:
        flash(f"Invalid input: {e}", 'danger')
    return redirect(url_for('supplier_detail', supplier_id=supplier_id))


@app.route('/suppliers/<int:supplier_id>/delete', methods=['POST'])
def supplier_delete(supplier_id):
    supplier = Supplier.query.get_or_404(supplier_id)
    if supplier.purchase_orders:
        flash("Cannot delete a supplier that has purchase orders.", 'danger')
        return redirect(url_for('supplier_detail', supplier_id=supplier_id))
    for lens in supplier.lens_blanks:
        lens.supplier_id = None
    db.session.delete(supplier)
    db.session.commit()
    flash(f"Supplier '{supplier.name}' deleted.", 'warning')
    return redirect(url_for('suppliers'))


# ── Purchase Orders ─────────────────────────────────────────────────────────────

@app.route('/purchase-orders')
def purchase_orders():
    status_filter = request.args.get('status', '')
    query = PurchaseOrder.query
    if status_filter:
        query = query.filter_by(status=status_filter)
    all_pos = query.order_by(PurchaseOrder.created_at.desc()).all()

    now = datetime.utcnow()
    open_pos = PurchaseOrder.query.filter_by(status='ordered').count()
    week_end = now + timedelta(days=7)
    expected_this_week = PurchaseOrder.query.filter(
        PurchaseOrder.status == 'ordered',
        PurchaseOrder.expected_at <= week_end,
        PurchaseOrder.expected_at >= now,
    ).count()
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    received_this_month = PurchaseOrder.query.filter(
        PurchaseOrder.status == 'received',
        PurchaseOrder.received_at >= month_start,
    ).count()

    return render_template(
        'purchase_orders.html',
        purchase_orders=all_pos,
        status_filter=status_filter,
        open_pos=open_pos,
        expected_this_week=expected_this_week,
        received_this_month=received_this_month,
    )


@app.route('/purchase-orders/suggested')
def po_suggested():
    """Smart Reorder: lenses at/below reorder point grouped by supplier."""
    low_lenses = (
        LensBlank.query
        .filter(LensBlank.quantity <= LensBlank.reorder_point)
        .order_by(LensBlank.drawer_location)
        .all()
    )

    groups = {}
    for lens in low_lenses:
        key = lens.supplier_id
        if key not in groups:
            groups[key] = {
                'supplier': lens.supplier if lens.supplier_id else None,
                'lenses': [],
            }
        suggested_qty = max(1, lens.reorder_point * 3 - lens.quantity)
        groups[key]['lenses'].append({
            'lens': lens,
            'suggested_qty': suggested_qty,
        })

    sorted_groups = sorted(
        groups.items(),
        key=lambda kv: (kv[0] is None, groups[kv[0]]['supplier'].name.lower() if kv[0] else '')
    )

    return render_template(
        'po_suggested.html',
        sorted_groups=sorted_groups,
        groups_dict=groups,
        total_low=len(low_lenses),
    )


@app.route('/purchase-orders/new', methods=['GET', 'POST'])
def po_new():
    active_suppliers = Supplier.query.filter_by(is_active=True).order_by(Supplier.name).all()
    all_lenses = LensBlank.query.order_by(LensBlank.drawer_location).all()

    if request.method == 'POST':
        try:
            supplier_id = int(request.form['supplier_id'])
            Supplier.query.get_or_404(supplier_id)

            expected_at_str = request.form.get('expected_at', '').strip()
            expected_at = None
            if expected_at_str:
                expected_at = datetime.strptime(expected_at_str, '%Y-%m-%d')

            po = PurchaseOrder(
                po_number=PurchaseOrder.generate_po_number(),
                supplier_id=supplier_id,
                status='draft',
                notes=request.form.get('notes', '').strip() or None,
                expected_at=expected_at,
            )
            db.session.add(po)
            db.session.flush()

            lens_ids = request.form.getlist('lens_id')
            quantities = request.form.getlist('quantity')
            unit_costs = request.form.getlist('unit_cost')

            total_cost = 0.0
            has_cost = False
            items_added = 0
            for i, lid in enumerate(lens_ids):
                if not lid:
                    continue
                qty_str = quantities[i] if i < len(quantities) else ''
                cost_str = unit_costs[i] if i < len(unit_costs) else ''
                try:
                    qty = int(qty_str)
                    if qty <= 0:
                        continue
                except (ValueError, TypeError):
                    continue
                try:
                    cost = float(cost_str) if cost_str else None
                except (ValueError, TypeError):
                    cost = None

                item = POItem(
                    po_id=po.id,
                    lens_id=int(lid),
                    quantity_ordered=qty,
                    unit_cost=cost,
                )
                db.session.add(item)
                items_added += 1
                if cost:
                    total_cost += cost * qty
                    has_cost = True

            if items_added == 0:
                db.session.rollback()
                flash("A purchase order must have at least one line item.", 'danger')
                return render_template(
                    'po_new.html', suppliers=active_suppliers, lenses=all_lenses,
                    prefill_supplier=request.form.get('supplier_id'), prefill_items=[],
                )

            po.total_cost = total_cost if has_cost else None
            db.session.commit()
            flash(f"Purchase order {po.po_number} created.", 'success')
            return redirect(url_for('po_detail', po_id=po.id))

        except (ValueError, KeyError) as e:
            db.session.rollback()
            flash(f"Invalid input: {e}", 'danger')

    # Pre-fill from Smart Reorder: ?supplier=ID&lens_NNN=QTY
    prefill_supplier = request.args.get('supplier', '')
    prefill_items = []
    for key, val in request.args.items():
        if key.startswith('lens_'):
            try:
                lid = int(key[5:])
                qty = int(val)
                prefill_items.append({'lens_id': lid, 'qty': qty})
            except ValueError:
                pass

    return render_template(
        'po_new.html',
        suppliers=active_suppliers,
        lenses=all_lenses,
        prefill_supplier=prefill_supplier,
        prefill_items=prefill_items,
    )


@app.route('/purchase-orders/<int:po_id>')
def po_detail(po_id):
    po = PurchaseOrder.query.get_or_404(po_id)
    return render_template('po_detail.html', po=po)


@app.route('/purchase-orders/<int:po_id>/submit', methods=['POST'])
def po_submit(po_id):
    po = PurchaseOrder.query.get_or_404(po_id)
    if po.status != 'draft':
        flash("Only draft purchase orders can be submitted.", 'warning')
        return redirect(url_for('po_detail', po_id=po_id))
    po.status = 'ordered'
    po.ordered_at = datetime.utcnow()
    db.session.commit()
    flash(f"{po.po_number} submitted — status changed to Ordered.", 'success')
    return redirect(url_for('po_detail', po_id=po_id))


@app.route('/purchase-orders/<int:po_id>/receive', methods=['POST'])
def po_receive(po_id):
    po = PurchaseOrder.query.get_or_404(po_id)
    if po.status not in ('ordered', 'partial'):
        flash("Only ordered or partially received POs can be received.", 'warning')
        return redirect(url_for('po_detail', po_id=po_id))

    all_full = True
    any_received = False

    for item in po.items:
        field_name = f'recv_{item.id}'
        raw = request.form.get(field_name, '').strip()
        if not raw:
            if not item.is_fully_received:
                all_full = False
            continue
        try:
            recv_qty = int(raw)
        except ValueError:
            continue
        if recv_qty <= 0:
            if not item.is_fully_received:
                all_full = False
            continue

        remaining = item.quantity_ordered - item.quantity_received
        recv_qty = min(recv_qty, remaining)
        if recv_qty <= 0:
            continue

        item.quantity_received += recv_qty
        any_received = True

        lens = item.lens
        lens.quantity += recv_qty
        txn = StockTransaction(
            lens_id=lens.id,
            delta=recv_qty,
            quantity_after=lens.quantity,
            transaction_type='receive',
            note=f"Received via {po.po_number}",
        )
        db.session.add(txn)

        if not item.is_fully_received:
            all_full = False

    if not any_received:
        flash("No quantities entered — nothing was received.", 'warning')
        return redirect(url_for('po_detail', po_id=po_id))

    po.status = 'received' if all_full else 'partial'
    if all_full:
        po.received_at = datetime.utcnow()

    db.session.commit()
    status_label = "fully received" if all_full else "partially received"
    flash(f"{po.po_number} marked as {status_label}. Inventory updated.", 'success')
    create_notification(
        'po_received',
        f"PO Received: {po.po_number}",
        f"{po.po_number} {status_label}"
        + (f" from {po.supplier.name}" if po.supplier else ""),
    )
    db.session.commit()
    emit_live_event(
        'po_received',
        f'PO {po.po_number} {status_label}'
        + (f' from {po.supplier.name}' if po.supplier else ''),
        details={'po_id': po.id, 'po_number': po.po_number,
                 'supplier': po.supplier.name if po.supplier else 'Unknown',
                 'status': po.status},
        level='success',
    )
    # Emit low-stock alerts and notifications for any received items still below reorder point
    for item in po.items:
        lens = item.lens
        if lens and lens.is_low_stock:
            create_notification(
                'low_stock',
                f"Low Stock: {lens.drawer_location}",
                f"{lens.material} {lens.power_range_display} is low ({lens.quantity} left) after PO receipt",
                lens.id,
            )
            db.session.commit()
            emit_live_event(
                'low_stock',
                f'\u26a0\ufe0f {lens.material} {lens.drawer_location} still low after receipt ({lens.quantity} left)',
                details={'lens_id': lens.id, 'drawer': lens.drawer_location,
                         'material': lens.material, 'quantity': lens.quantity},
                level='warning',
            )
    return redirect(url_for('po_detail', po_id=po_id))


@app.route('/purchase-orders/<int:po_id>/cancel', methods=['POST'])
def po_cancel(po_id):
    po = PurchaseOrder.query.get_or_404(po_id)
    if po.status in ('received', 'cancelled'):
        flash("This purchase order cannot be cancelled.", 'warning')
        return redirect(url_for('po_detail', po_id=po_id))
    po.status = 'cancelled'
    db.session.commit()
    flash(f"{po.po_number} has been cancelled.", 'warning')
    return redirect(url_for('po_detail', po_id=po_id))


# ── Procurement JSON API ────────────────────────────────────────────────────────

@app.route('/api/suppliers')
def api_suppliers():
    active_only = request.args.get('active_only', '1')
    query = Supplier.query
    if active_only != '0':
        query = query.filter_by(is_active=True)
    return jsonify([
        {'id': s.id, 'name': s.name, 'avg_lead_days': s.avg_lead_days}
        for s in query.order_by(Supplier.name).all()
    ])


# ── Rx Tools Hub ────────────────────────────────────────────────────────────────

@app.route('/tools')
def tools():
    """Tools hub — all calculator tools in one tabbed page."""
    return render_template('tools.html')


@app.route('/tools/compare')
def tools_compare():
    """Blank comparison tool — compare 2-4 lens blanks side by side."""
    ids_raw = request.args.get('ids', '').strip()
    lens_ids = []
    for part in ids_raw.split(','):
        part = part.strip()
        if part.isdigit():
            lens_ids.append(int(part))

    lens_ids = lens_ids[:4]  # max 4
    lenses = []
    for lid in lens_ids:
        lens = LensBlank.query.get(lid)
        if lens:
            lenses.append(lens)

    return render_template('tools_compare.html', lenses=lenses, ids_raw=ids_raw)


@app.route('/api/lenses/compare')
def api_lenses_compare():
    """JSON endpoint — return serialised lens data for the comparison panel."""
    ids_raw = request.args.get('ids', '').strip()
    lens_ids = []
    for part in ids_raw.split(','):
        part = part.strip()
        if part.isdigit():
            lens_ids.append(int(part))

    lens_ids = lens_ids[:4]
    results = []
    for lid in lens_ids:
        lens = LensBlank.query.get(lid)
        if lens:
            grade, variant, _ = lens.health_grade
            results.append({
                'id': lens.id,
                'material': lens.material,
                'base_curve': lens.base_curve,
                'diameter': lens.diameter,
                'power_min': lens.power_min,
                'power_max': lens.power_max,
                'power_range_display': lens.power_range_display,
                'quantity': lens.quantity,
                'reorder_point': lens.reorder_point,
                'health_score': lens.health_score,
                'health_grade': grade,
                'health_variant': variant,
                'days_remaining': lens.days_of_stock_remaining,
                'drawer_location': lens.drawer_location,
                'lens_type': lens.lens_type or 'single_vision',
                'cyl_power': lens.cyl_power,
                'add_power': lens.add_power,
                'coating': lens.coating,
                'tint': lens.tint,
                'supplier': lens.supplier.name if lens.supplier else None,
                'is_low_stock': lens.is_low_stock,
            })
    return jsonify(results)


# ── Live Events API ─────────────────────────────────────────────────────────────

@app.route('/api/live-events')
def api_live_events():
    """Return the last 50 live events as JSON."""
    return jsonify(list(live_events))


# ── Mission Control ─────────────────────────────────────────────────────────────

@app.route('/mission-control')
def mission_control():
    """Real-time Mission Control dashboard."""
    total_units = db.session.query(db.func.sum(LensBlank.quantity)).scalar() or 0
    low_stock_count = db.session.query(func.count()).filter(
        LensBlank.quantity <= LensBlank.reorder_point).scalar()
    jobs_active = RxJob.query.filter(
        RxJob.status.in_(['pending', 'matched', 'pulled', 'surfacing'])).count()
    today_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    today_txns = StockTransaction.query.filter(
        StockTransaction.created_at >= today_start).count()
    return render_template(
        'mission_control.html',
        total_units=total_units,
        low_stock_count=low_stock_count,
        jobs_active=jobs_active,
        today_txns=today_txns,
    )


# ── Gamification Routes ─────────────────────────────────────────────────────────

@app.route('/leaderboard')
def leaderboard():
    """Spectacular leaderboard page."""
    techs = Technician.query.order_by(Technician.xp.desc()).all()
    hall_of_fame = [t for t in techs if t.level >= 7]
    session_tech = session.get('technician_name', '')
    # Determine if session user is in top 3 for confetti
    top3_names = [t.name.lower() for t in techs[:3]]
    in_top3 = session_tech.lower() in top3_names if session_tech else False
    return render_template(
        'leaderboard.html',
        techs=techs,
        hall_of_fame=hall_of_fame,
        in_top3=in_top3,
        session_tech=session_tech,
    )


@app.route('/api/leaderboard')
def api_leaderboard():
    """Top 10 technicians as JSON."""
    techs = Technician.query.order_by(Technician.xp.desc()).limit(10).all()
    return jsonify([t.to_dict() for t in techs])


@app.route('/api/technician/<name>/stats')
def api_technician_stats(name):
    """Stats for a single technician by name."""
    tech = Technician.query.filter(
        db.func.lower(Technician.name) == name.strip().lower()
    ).first_or_404()
    return jsonify(tech.to_dict())


@app.route('/api/technician/select', methods=['POST'])
def api_technician_select():
    """Set the active technician in session."""
    data = request.get_json(force=True, silent=True) or {}
    name = (data.get('name') or '').strip()
    if not name:
        session.pop('technician_name', None)
        return jsonify({'success': True, 'technician_name': None})
    # Find or create
    tech = Technician.query.filter(
        db.func.lower(Technician.name) == name.lower()
    ).first()
    if not tech:
        tech = Technician(name=name, display_name=name)
        db.session.add(tech)
        db.session.commit()
    session['technician_name'] = tech.name
    return jsonify({
        'success': True,
        'technician_name': tech.name,
        'level': tech.level,
        'rank_title': tech.rank_title,
        'avatar_emoji': tech.avatar_emoji or '🧑‍🔬',
        'xp': tech.xp,
    })


@app.route('/technicians')
def technicians_page():
    """Manage technicians."""
    techs = Technician.query.order_by(Technician.xp.desc()).all()
    session_tech = session.get('technician_name', '')
    return render_template('technicians.html', techs=techs, session_tech=session_tech)


@app.route('/api/technician/new', methods=['POST'])
def api_technician_new():
    """Create a new technician."""
    data = request.get_json(force=True, silent=True) or {}
    name = (data.get('name') or '').strip()
    display_name = (data.get('display_name') or name).strip()
    avatar_emoji = (data.get('avatar_emoji') or '🧑‍🔬').strip()
    if not name:
        return jsonify({'error': 'Name is required'}), 400
    existing = Technician.query.filter(
        db.func.lower(Technician.name) == name.lower()
    ).first()
    if existing:
        return jsonify({'error': 'Technician already exists'}), 409
    tech = Technician(name=name, display_name=display_name, avatar_emoji=avatar_emoji)
    db.session.add(tech)
    db.session.commit()
    return jsonify({'success': True, 'technician': tech.to_dict()})


@app.route('/api/technicians')
def api_technicians_list():
    """All technicians as JSON (for selector modal)."""
    techs = Technician.query.order_by(Technician.xp.desc()).all()
    return jsonify([t.to_dict() for t in techs])


@app.route('/api/war-room-status')
def api_war_room_status():
    """Returns rush jobs and critical stock levels for war room mode."""
    # Rush jobs that aren't complete
    rush_jobs = RxJob.query.filter(
        RxJob.priority == 'rush',
        RxJob.status.notin_(['complete'])
    ).order_by(RxJob.created_at.asc()).all()

    # Critical stock items (quantity = 0 or below half of reorder point)
    critical_stock = LensBlank.query.filter(
        LensBlank.quantity <= (LensBlank.reorder_point / 2)
    ).order_by(LensBlank.quantity.asc()).limit(10).all()

    return jsonify({
        'rush_jobs': [{
            'id': j.id,
            'job_number': j.job_number,
            'patient_name': j.patient_name,
            'status': j.status,
            'priority': j.priority,
            'od_sphere': j.od_sphere,
            'os_sphere': j.os_sphere,
            'created_at': j.created_at.isoformat(),
            'minutes_waiting': int((datetime.utcnow() - j.created_at).total_seconds() / 60)
        } for j in rush_jobs],
        'critical_stock': [{
            'id': l.id,
            'material': l.material,
            'drawer_location': l.drawer_location,
            'quantity': l.quantity,
            'reorder_point': l.reorder_point
        } for l in critical_stock],
        'total_pending': RxJob.query.filter(RxJob.status.notin_(['complete'])).count()
    })


# ── Voice Command System ─────────────────────────────────────────────────────────


def parse_and_execute_voice_command(raw_command):
    """
    Parse and execute a natural language voice command.
    Returns: {'success': bool, 'message': str, 'action': str, 'data': dict}
    """
    cmd = raw_command.lower().strip()

    # ── RECEIVE STOCK ────────────────────────────────────────────────
    # "receive 10 in A1"  /  "add 5 to drawer B3"  /  "got 20 CR-39 in C4"
    patterns_receive = [
        r'(?:receive|add|got|received?|put|placing?)\s+(\d+)\s+(?:in(?:to)?|to|at)?\s*(?:drawer\s*)?([A-Za-z]\d+)',
        r'(\d+)\s+(?:units?|pieces?|blanks?)?\s*(?:received?|in|to|into|at)\s+(?:drawer\s*)?([A-Za-z]\d+)',
        r'(?:drawer\s*)?([A-Za-z]\d+)\s+(?:got|received?|has|add)\s+(\d+)',
    ]
    for pat in patterns_receive:
        m = re.search(pat, cmd, re.I)
        if m:
            groups = m.groups()
            try:
                qty = int(groups[0])
                drawer = groups[1].upper()
            except (ValueError, IndexError):
                drawer = groups[0].upper()
                qty = int(groups[1])

            lens = LensBlank.query.filter(
                db.func.upper(LensBlank.drawer_location) == drawer
            ).first()
            if not lens:
                return {'success': False, 'message': f"No lens found in drawer {drawer}", 'action': 'receive', 'data': {}}

            old_qty = lens.quantity
            lens.quantity += qty
            lens.last_updated = datetime.utcnow()
            txn = StockTransaction(
                lens_id=lens.id, delta=qty, quantity_after=lens.quantity,
                transaction_type='receive', note='Voice command receive'
            )
            db.session.add(txn)
            try:
                notif = Notification(
                    notification_type='stock_received',
                    title=f'Voice: Stock Received in {drawer}',
                    message=f'+{qty} {lens.material} received via voice command',
                    lens_id=lens.id
                )
                db.session.add(notif)
            except Exception:
                pass
            db.session.commit()
            emit_live_event('stock_receive', f'Voice: +{qty} {lens.material} in {drawer}', level='success')
            return {
                'success': True,
                'message': f'Received {qty} units of {lens.material} in drawer {drawer}. New quantity: {lens.quantity}.',
                'action': 'receive',
                'data': {'lens_id': lens.id, 'qty': qty, 'new_total': lens.quantity, 'drawer': drawer, 'material': lens.material}
            }

    # ── QUERY STOCK ─────────────────────────────────────────────────
    # "how many in A1" / "what's in drawer B2" / "check A3"
    patterns_query = [
        r'(?:how many|what.s in|check|show|count|quantity in?|stock in?)\s+(?:in\s+)?(?:drawer\s*)?([A-Za-z]\d+)',
        r'(?:drawer\s*)?([A-Za-z]\d+)\s+(?:count|quantity|stock|how many)',
        r'(?:what is|what.s)\s+(?:the\s+)?(?:stock|quantity|count)\s+(?:in\s+)?(?:drawer\s*)?([A-Za-z]\d+)',
    ]
    for pat in patterns_query:
        m = re.search(pat, cmd, re.I)
        if m:
            drawer = m.group(1).upper()
            lenses = LensBlank.query.filter(
                db.func.upper(LensBlank.drawer_location) == drawer
            ).all()
            if not lenses:
                return {'success': True, 'message': f"Drawer {drawer} is empty or doesn't exist.", 'action': 'query', 'data': {}}
            results = [{'material': l.material, 'qty': l.quantity, 'power': l.power_range_display} for l in lenses]
            msg = f"Drawer {drawer}: " + ", ".join(f"{r['qty']} {r['material']} ({r['power']})" for r in results)
            return {'success': True, 'message': msg, 'action': 'query', 'data': {'drawer': drawer, 'lenses': results}}

    # ── LOW STOCK QUERY ──────────────────────────────────────────────
    # "what's low" / "show low stock" / "what do we need"
    if re.search(r'(?:what.?s low|whats low|low stock|running low|what do we need|need to order|reorder)', cmd, re.I):
        low = LensBlank.query.filter(LensBlank.quantity <= LensBlank.reorder_point).limit(5).all()
        if not low:
            return {'success': True, 'message': "No items are currently low on stock. You're fully stocked!", 'action': 'low_stock_query', 'data': {}}
        items = [f"{l.material} in {l.drawer_location} ({l.quantity} left)" for l in low]
        msg = f"{len(low)} items running low: " + "; ".join(items)
        return {'success': True, 'message': msg, 'action': 'low_stock_query', 'data': {'count': len(low), 'items': items}}

    # ── ADJUST QUANTITY ──────────────────────────────────────────────
    # "use 3 from A1" / "remove 2 from B3" / "subtract 1 from C2"
    patterns_adjust = [
        r'(?:use|used|remove|subtract|pull|pulled|take|took)\s+(\d+)\s+(?:from\s+)?(?:drawer\s*)?([A-Za-z]\d+)',
    ]
    for pat in patterns_adjust:
        m = re.search(pat, cmd, re.I)
        if m:
            qty = int(m.group(1))
            drawer = m.group(2).upper()
            lens = LensBlank.query.filter(db.func.upper(LensBlank.drawer_location) == drawer).first()
            if not lens:
                return {'success': False, 'message': f"No lens found in drawer {drawer}", 'action': 'adjust', 'data': {}}
            if lens.quantity < qty:
                return {'success': False, 'message': f"Cannot remove {qty} — only {lens.quantity} available in {drawer}.", 'action': 'adjust', 'data': {}}
            lens.quantity -= qty
            lens.last_updated = datetime.utcnow()
            txn = StockTransaction(
                lens_id=lens.id, delta=-qty, quantity_after=lens.quantity,
                transaction_type='manual', note='Voice command adjustment'
            )
            db.session.add(txn)
            db.session.commit()
            emit_live_event('stock_adjust', f'Voice: -{qty} from {drawer}', level='info')
            return {
                'success': True,
                'message': f'Removed {qty} units from drawer {drawer}. New quantity: {lens.quantity}.',
                'action': 'adjust',
                'data': {'lens_id': lens.id, 'qty': -qty, 'new_total': lens.quantity}
            }

    # ── HELP ─────────────────────────────────────────────────────────
    if re.search(r'(?:help|commands|what can you do|what can i say)', cmd, re.I):
        return {
            'success': True,
            'message': "Available commands: \"Receive [qty] in [drawer]\", \"How many in [drawer]\", \"Use [qty] from [drawer]\", \"What's low\", \"How many jobs today\"",
            'action': 'help',
            'data': {}
        }

    # ── JOB COUNT ────────────────────────────────────────────────────
    if re.search(r'(?:how many jobs|jobs today|active jobs|pending jobs)', cmd, re.I):
        pending = RxJob.query.filter(RxJob.status.notin_(['complete'])).count()
        complete_today = RxJob.query.filter(
            RxJob.status == 'complete',
            RxJob.created_at >= datetime.utcnow().replace(hour=0, minute=0, second=0)
        ).count()
        return {
            'success': True,
            'message': f'{pending} jobs active, {complete_today} completed today.',
            'action': 'job_query',
            'data': {'pending': pending, 'complete_today': complete_today}
        }

    # ── NOT UNDERSTOOD ───────────────────────────────────────────────
    return {
        'success': False,
        'message': f'Sorry, I didn\'t understand "{raw_command}". Try: "receive 10 in A1", "how many in B3", "what\'s low", or "help".',
        'action': 'unknown',
        'data': {}
    }


@app.route('/voice-commands')
def voice_commands():
    """Voice command center page."""
    return render_template('voice_commands.html')


@app.route('/api/voice/execute', methods=['POST'])
def voice_execute():
    """Execute a parsed voice command.

    Supports two calling conventions:
    1. Structured:  { "command": "check_drawer"|"lookup_drawer", "params": {...} }
    2. Natural language: { "command": "<free-text phrase>" }
    """
    data = request.json or {}
    command = data.get('command', '').strip()
    params = data.get('params', {})

    if not command:
        return jsonify({'success': False, 'message': 'No command provided.', 'action': 'unknown', 'data': {}})

    # ── Structured commands from the voice-commands.js client ──────────────
    if command == 'check_drawer':
        location = params.get('location', '').upper()
        lens = LensBlank.query.filter_by(drawer_location=location).first()
        if lens:
            qty = lens.quantity
            status = 'out of stock' if qty == 0 else ('critically low' if qty <= lens.reorder_point else 'stocked')
            return jsonify({
                'success': True,
                'message': f"Drawer {location}: {qty} units of {lens.material}, power range {lens.power_range_display}. Status: {status}.",
                'data': {'quantity': qty, 'material': lens.material, 'location': location, 'id': lens.id}
            })
        return jsonify({'success': False, 'message': f"No lens found in drawer {location}", 'data': {}})

    if command == 'lookup_drawer':
        location = params.get('location', '').upper()
        lens = LensBlank.query.filter_by(drawer_location=location).first()
        if lens:
            return jsonify({'success': True, 'lens': {'id': lens.id, 'quantity': lens.quantity, 'material': lens.material}})
        return jsonify({'success': False, 'message': f"Drawer {location} not found"})

    # ── Natural language fallback ───────────────────────────────────────────
    result = parse_and_execute_voice_command(command)
    return jsonify(result)


@app.route('/api/voice/inventory-context')
def voice_inventory_context():
    """Returns a compact inventory summary for voice command context."""
    lenses = LensBlank.query.filter(LensBlank.quantity > 0).all()
    return jsonify({
        'total_skus': len(lenses),
        'low_stock_count': sum(1 for l in lenses if l.is_low_stock),
        'drawers': [
            {'id': l.id, 'drawer': l.drawer_location, 'material': l.material,
             'qty': l.quantity, 'power': l.power_range_display}
            for l in lenses
        ],
        'materials': list(set(l.material for l in lenses))
    })


# ── AI Inventory Oracle ─────────────────────────────────────────────────────────

def oracle_analyze(question):
    """
    Expert system that analyzes inventory data to answer questions.
    Returns: {'answer': str, 'confidence': float, 'data': dict, 'suggestions': list}
    """
    q = question.lower()

    # ── WHAT SHOULD I ORDER? / REORDER RECOMMENDATIONS ───────────────────────
    if any(w in q for w in ['order', 'reorder', 'buy', 'purchase', 'need', 'running out', 'restock']):
        low = LensBlank.query.filter(LensBlank.quantity <= LensBlank.reorder_point).order_by(LensBlank.quantity.asc()).all()
        critical = [l for l in low if l.quantity == 0]
        warning = [l for l in low if 0 < l.quantity <= l.reorder_point // 2]
        watch = [l for l in low if l.quantity > l.reorder_point // 2]

        if not low:
            return {
                'answer': "All inventory levels are healthy. No immediate reorders needed. Your most consumed materials based on recent activity might be worth monitoring proactively.",
                'confidence': 0.95,
                'data': {'low_count': 0},
                'suggestions': ['Check the forecast page for upcoming stockouts', 'Review analytics for burn rates'],
            }

        answer_parts = []
        if critical:
            answer_parts.append(f"**CRITICAL - Order immediately:** {', '.join(f'{l.material} ({l.drawer_location})' for l in critical[:3])}")
        if warning:
            answer_parts.append(f"**Low stock:** {', '.join(f'{l.material} in {l.drawer_location} ({l.quantity} left)' for l in warning[:3])}")
        if watch:
            answer_parts.append(f"**Watching:** {len(watch)} more items approaching reorder point")
        answer_parts.append(f"\nTotal {len(low)} SKUs need attention. Address the {len(critical)} critical items first.")

        return {
            'answer': '\n'.join(answer_parts),
            'confidence': 0.92,
            'data': {'critical': len(critical), 'warning': len(warning), 'watch': len(watch)},
            'suggestions': ['View Purchase Orders', 'Check suggested PO page', 'Run What-If simulation'],
        }

    # ── WHAT'S BURNING FASTEST / MOST USED ───────────────────────────────────
    if any(w in q for w in ['burn', 'fastest', 'most used', 'popular', 'top', 'high demand', 'uses most', 'use most']):
        thirty_days_ago = datetime.utcnow() - timedelta(days=30)
        consumption = db.session.query(
            StockTransaction.lens_id,
            db.func.sum(db.func.abs(StockTransaction.delta)).label('total_used')
        ).filter(
            StockTransaction.delta < 0,
            StockTransaction.created_at >= thirty_days_ago
        ).group_by(StockTransaction.lens_id).order_by(db.text('total_used DESC')).limit(5).all()

        if not consumption:
            return {
                'answer': "No consumption data in the last 30 days. Start processing jobs to build usage patterns.",
                'confidence': 0.7,
                'data': {},
                'suggestions': [],
            }

        lines = []
        for i, (lid, total) in enumerate(consumption, 1):
            lens = db.session.get(LensBlank, lid)
            if lens:
                daily_rate = total / 30
                lines.append(f"{i}. **{lens.material}** ({lens.drawer_location}) — {total} units in 30 days ({daily_rate:.1f}/day)")

        return {
            'answer': "**Top burning lenses (last 30 days):**\n" + '\n'.join(lines) + "\n\nMake sure these are well-stocked!",
            'confidence': 0.93,
            'data': {'top_burners': len(lines)},
            'suggestions': ['Check stock levels for these', 'Set higher reorder points', 'Pre-order before stockout'],
        }

    # ── HOW LONG WILL STOCK LAST / DAYS REMAINING ────────────────────────────
    if any(w in q for w in ['how long', 'last', 'days', 'run out', 'stockout', 'when will']):
        thirty_days_ago = datetime.utcnow() - timedelta(days=30)
        consumption = db.session.query(
            StockTransaction.lens_id,
            db.func.sum(db.func.abs(StockTransaction.delta)).label('total')
        ).filter(
            StockTransaction.delta < 0,
            StockTransaction.created_at >= thirty_days_ago
        ).group_by(StockTransaction.lens_id).all()

        burn_map = {lid: total / 30 for lid, total in consumption if total > 0}

        urgent = []
        for lid, rate in burn_map.items():
            lens = db.session.get(LensBlank, lid)
            if lens and lens.quantity > 0 and rate > 0:
                days_left = lens.quantity / rate
                if days_left < 14:
                    urgent.append((lens, days_left, rate))

        urgent.sort(key=lambda x: x[1])

        if not urgent:
            return {
                'answer': "Based on current burn rates, all stocked items should last at least 2 weeks. Check the Forecast page for the full 60-day projection.",
                'confidence': 0.85,
                'data': {},
                'suggestions': ['View Forecast page for full projection'],
            }

        lines = [f"**{l.material}** ({l.drawer_location}): ~{days:.0f} days left at {rate:.1f}/day"
                 for l, days, rate in urgent[:5]]

        return {
            'answer': f"**{len(urgent)} items running short soon:**\n" + '\n'.join(lines),
            'confidence': 0.88,
            'data': {'urgent_count': len(urgent)},
            'suggestions': ['Reorder these items now', 'Check supplier lead times', 'View Forecast page'],
        }

    # ── STOCK LEVEL QUERIES ───────────────────────────────────────────────────
    if any(w in q for w in ['how many', 'count', 'quantity', 'stock level', 'total', 'units']):
        total_units = db.session.query(db.func.sum(LensBlank.quantity)).scalar() or 0
        total_skus = LensBlank.query.count()
        low_count = LensBlank.query.filter(LensBlank.quantity <= LensBlank.reorder_point).count()
        zero_count = LensBlank.query.filter(LensBlank.quantity == 0).count()

        material_totals = db.session.query(
            LensBlank.material,
            db.func.sum(LensBlank.quantity).label('total'),
            db.func.count(LensBlank.id).label('skus')
        ).group_by(LensBlank.material).order_by(db.text('total DESC')).all()

        breakdown = '\n'.join([f"- {m}: {t} units ({s} SKUs)" for m, t, s in material_totals])

        return {
            'answer': f"**Current Inventory Summary:**\n- Total units: **{total_units:,}**\n- SKUs tracked: {total_skus}\n- Low stock: {low_count} items\n- Out of stock: {zero_count} items\n\n**By material:**\n{breakdown}",
            'confidence': 1.0,
            'data': {'total_units': total_units, 'total_skus': total_skus},
            'suggestions': ['View full inventory', 'Check analytics', 'Export CSV report'],
        }

    # ── WASTE ANALYSIS ────────────────────────────────────────────────────────
    if any(w in q for w in ['waste', 'wasted', 'broken', 'damaged', 'loss', 'scrap']):
        thirty_days_ago = datetime.utcnow() - timedelta(days=30)
        waste_records = WasteRecord.query.filter(WasteRecord.created_at >= thirty_days_ago).all()

        if not waste_records:
            return {
                'answer': "No waste recorded in the last 30 days. Excellent efficiency!",
                'confidence': 0.9,
                'data': {},
                'suggestions': [],
            }

        total_waste = sum(w.quantity for w in waste_records)
        by_reason = Counter(w.reason for w in waste_records)
        top_reason = by_reason.most_common(1)[0]

        return {
            'answer': f"**Waste Report (last 30 days):**\n- Total wasted: **{total_waste} units** across {len(waste_records)} events\n- Top reason: **{top_reason[0]}** ({top_reason[1]} events)\n- Daily average: {total_waste / 30:.1f} units/day\n\nConsider reviewing your handling procedures for the most common waste cause.",
            'confidence': 0.9,
            'data': {'total_waste': total_waste, 'events': len(waste_records)},
            'suggestions': ['View Waste Dashboard', 'Review handling procedures'],
        }

    # ── JOB STATUS ────────────────────────────────────────────────────────────
    if any(w in q for w in ['job', 'jobs', 'orders', 'rx', 'prescription', 'queue', 'pending', 'backlog']):
        status_counts = db.session.query(
            RxJob.status, db.func.count(RxJob.id)
        ).group_by(RxJob.status).all()

        counts = {s: c for s, c in status_counts}
        total = sum(counts.values())
        active = total - counts.get('complete', 0)
        rush = RxJob.query.filter(RxJob.priority == 'rush', RxJob.status.notin_(['complete'])).count()

        lines = [f"- {status.capitalize()}: {count}" for status, count in sorted(counts.items())]
        rush_note = f"\n**{rush} RUSH jobs** need immediate attention!" if rush > 0 else "\nNo rush jobs currently."

        return {
            'answer': "**Job Queue Status:**\n" + '\n'.join(lines) + f"\n\n**{active}** active jobs total.{rush_note}",
            'confidence': 1.0,
            'data': {'total': total, 'active': active, 'rush': rush},
            'suggestions': ['View job queue', 'Check rush jobs first', 'Run Rx matching'],
        }

    # ── PERFORMANCE / EFFICIENCY ──────────────────────────────────────────────
    if any(w in q for w in ['performance', 'efficiency', 'health', 'grade', 'score', 'how are we doing', 'status']):
        total_skus = LensBlank.query.count()
        low_count = LensBlank.query.filter(LensBlank.quantity <= LensBlank.reorder_point).count()
        zero_count = LensBlank.query.filter(LensBlank.quantity == 0).count()

        health_pct = max(0, 100 - (low_count / max(total_skus, 1) * 100))
        grade = 'A' if health_pct >= 90 else 'B' if health_pct >= 75 else 'C' if health_pct >= 60 else 'D' if health_pct >= 45 else 'F'
        verdict = {
            'A': 'Excellent! Keep it up!',
            'B': 'Good standing — address the low-stock items.',
            'C': 'Several issues need attention.',
            'D': 'Critical inventory situation — take action now!',
            'F': 'Emergency — multiple stockouts detected!',
        }[grade]

        return {
            'answer': f"**Lab Inventory Health: Grade {grade} ({health_pct:.0f}%)**\n- {total_skus} SKUs tracked\n- {total_skus - low_count} ({(total_skus - low_count) / max(total_skus, 1) * 100:.0f}%) at healthy levels\n- {low_count} items need attention\n- {zero_count} completely out of stock\n\n{verdict}",
            'confidence': 0.95,
            'data': {'grade': grade, 'health_pct': health_pct},
            'suggestions': ['View Health Dashboard', 'Address low-stock items', 'Check Forecast page'],
        }

    # ── GREETING ──────────────────────────────────────────────────────────────
    if any(w in q for w in ['hello', 'hi', 'hey', 'good morning', 'good afternoon', 'sup', 'yo']):
        total_units = db.session.query(db.func.sum(LensBlank.quantity)).scalar() or 0
        low_count = LensBlank.query.filter(LensBlank.quantity <= LensBlank.reorder_point).count()
        rush_jobs = RxJob.query.filter(RxJob.priority == 'rush', RxJob.status.notin_(['complete'])).count()

        status_parts = []
        if rush_jobs > 0:
            status_parts.append(f"{rush_jobs} rush job(s) need attention")
        if low_count > 0:
            status_parts.append(f"{low_count} items running low")
        else:
            status_parts.append("All stock levels healthy")

        briefing = '\n'.join(f"- {p}" for p in status_parts)

        return {
            'answer': f"Hello! I'm the Inventory Oracle. Here's your current lab briefing:\n\n{briefing}\n\n**Total stock:** {total_units:,} units\n\nAsk me anything about your inventory — what to order, burn rates, job status, waste patterns, or health scores!",
            'confidence': 1.0,
            'data': {},
            'suggestions': ["What should I order?", "What's burning fastest?", "How many jobs are pending?", "How's our inventory health?"],
        }

    # ── DRAWER WITH MOST STOCK ────────────────────────────────────────────────
    if any(w in q for w in ['most stock', 'most inventory', 'fullest drawer', 'most full', 'most stocked', 'which drawer has']):
        drawer_totals = db.session.query(
            LensBlank.drawer_location,
            db.func.sum(LensBlank.quantity).label('total'),
            db.func.count(LensBlank.id).label('skus')
        ).group_by(LensBlank.drawer_location).order_by(db.text('total DESC')).limit(5).all()

        if not drawer_totals:
            return {
                'answer': "No inventory data found. Add some lenses first!",
                'confidence': 0.7,
                'data': {},
                'suggestions': [],
            }

        top_drawer, top_qty, top_skus = drawer_totals[0]
        lines = [f"{i+1}. **{d}** — {qty} units across {skus} SKUs"
                 for i, (d, qty, skus) in enumerate(drawer_totals)]

        return {
            'answer': f"**Drawer with most stock: {top_drawer}** with {top_qty} units ({top_skus} SKUs)\n\n**Top 5 drawers by quantity:**\n" + '\n'.join(lines),
            'confidence': 1.0,
            'data': {'top_drawer': top_drawer, 'top_qty': top_qty},
            'suggestions': [f'Show me everything about drawer {top_drawer}', 'View Drawer Map', 'Check analytics'],
        }

    # ── MOST WASTED MATERIAL ──────────────────────────────────────────────────
    if any(w in q for w in ['most wasted', 'waste most', 'wasting most', 'biggest waste', 'worst waste', 'top waste']):
        waste_records = WasteRecord.query.all()
        if not waste_records:
            return {
                'answer': "No waste records found at all. Excellent — a perfectly efficient lab!",
                'confidence': 0.9,
                'data': {},
                'suggestions': ['View Waste Dashboard', 'Log a waste event'],
            }

        material_waste = {}
        for wr in waste_records:
            lens = db.session.get(LensBlank, wr.lens_id)
            if lens:
                mat = lens.material
                material_waste[mat] = material_waste.get(mat, 0) + wr.quantity

        if not material_waste:
            return {
                'answer': "Waste records exist but could not be linked to materials.",
                'confidence': 0.6,
                'data': {},
                'suggestions': [],
            }

        sorted_waste = sorted(material_waste.items(), key=lambda x: x[1], reverse=True)
        top_mat, top_qty = sorted_waste[0]
        total_waste = sum(q for _, q in sorted_waste)
        lines = [f"{i+1}. **{m}** — {qty} units wasted ({qty/max(total_waste,1)*100:.0f}% of all waste)"
                 for i, (m, qty) in enumerate(sorted_waste[:5])]

        return {
            'answer': f"**Most Wasted Material: {top_mat}** ({top_qty} units)\n\n" + '\n'.join(lines) + f"\n\nTotal waste across all materials: {total_waste} units. Consider reviewing handling procedures for **{top_mat}**.",
            'confidence': 0.92,
            'data': {'top_material': top_mat, 'top_qty': top_qty, 'total_waste': total_waste},
            'suggestions': ['View Waste Dashboard', 'Check handling procedures', 'Review waste by reason'],
        }

    # ── OLDEST LENS IN INVENTORY ──────────────────────────────────────────────
    if any(w in q for w in ['oldest', 'oldest lens', 'oldest blank', 'been here longest', 'longest in stock']):
        oldest_lenses = LensBlank.query.filter(LensBlank.quantity > 0).order_by(LensBlank.date_added.asc()).limit(5).all()
        if not oldest_lenses:
            return {
                'answer': "No lenses currently in stock to evaluate age.",
                'confidence': 0.85,
                'data': {},
                'suggestions': [],
            }

        now = datetime.utcnow()
        lines = []
        for l in oldest_lenses:
            age_days = (now - l.date_added).days
            age_str = f"{age_days // 365}y {age_days % 365}d" if age_days >= 365 else f"{age_days}d"
            lines.append(f"- **{l.material}** in drawer **{l.drawer_location}** — added {age_str} ago ({l.quantity} units left)")

        oldest = oldest_lenses[0]
        age_days_oldest = (now - oldest.date_added).days

        return {
            'answer': f"**Oldest lenses currently in stock:**\n\n" + '\n'.join(lines) + f"\n\nThe oldest item, **{oldest.material}** in drawer **{oldest.drawer_location}**, has been in stock for **{age_days_oldest} days**. Consider reviewing slow-moving items.",
            'confidence': 0.95,
            'data': {'oldest_material': oldest.material, 'oldest_days': age_days_oldest},
            'suggestions': ['Check analytics for slow movers', 'Review reorder points', 'Run What-If simulation'],
        }

    # ── DRAWER-SPECIFIC QUERY ─────────────────────────────────────────────────
    import re as _re
    drawer_match = _re.search(r'drawer\s+([A-Za-z0-9\-]+)', q)
    if drawer_match or any(w in q for w in ['in drawer', 'drawer contents', 'what\'s in']):
        drawer_id = drawer_match.group(1).upper() if drawer_match else None
        if drawer_id:
            lenses = LensBlank.query.filter(
                db.func.upper(LensBlank.drawer_location) == drawer_id
            ).order_by(LensBlank.quantity.asc()).all()
            if not lenses:
                return {
                    'answer': f"No lenses found in drawer **{drawer_id}**. It may be empty or the drawer ID is incorrect.",
                    'confidence': 0.88,
                    'data': {'drawer': drawer_id},
                    'suggestions': ['View Drawer Map', 'Search inventory'],
                }
            total_qty = sum(l.quantity for l in lenses)
            low_count = sum(1 for l in lenses if l.is_low_stock)
            lines = [f"- **{l.material}** BC{l.base_curve} D{l.diameter} — **{l.quantity}** units (reorder at {l.reorder_point})" for l in lenses]
            return {
                'answer': f"**Drawer {drawer_id}** contains {len(lenses)} SKU(s), {total_qty} total units:\n\n" + '\n'.join(lines) + (f"\n\n{low_count} item(s) are low or out of stock." if low_count else "\n\nAll items are well-stocked."),
                'confidence': 1.0,
                'data': {'drawer': drawer_id, 'skus': len(lenses), 'total_qty': total_qty},
                'suggestions': [f'View drawer {drawer_id} on drawer map', 'Check low stock page'],
            }
        else:
            return {
                'answer': "Please specify a drawer ID, e.g. \"Show me everything about drawer A1\".",
                'confidence': 0.5,
                'data': {},
                'suggestions': ['Show me everything about drawer A1', 'View Drawer Map'],
            }

    # ── OVERALL HEALTH SCORE ──────────────────────────────────────────────────
    if any(w in q for w in ['overall health', 'health score', 'average health', 'lab health']):
        lenses = LensBlank.query.all()
        if not lenses:
            return {
                'answer': "No inventory data available to compute a health score.",
                'confidence': 0.7,
                'data': {},
                'suggestions': [],
            }

        total = len(lenses)
        healthy  = sum(1 for l in lenses if l.quantity > l.reorder_point)
        warning  = sum(1 for l in lenses if 0 < l.quantity <= l.reorder_point)
        critical = sum(1 for l in lenses if l.quantity == 0)

        health_pct = (healthy / max(total, 1)) * 100
        grade = 'A' if health_pct >= 90 else 'B' if health_pct >= 75 else 'C' if health_pct >= 60 else 'D' if health_pct >= 45 else 'F'
        grade_desc = {'A': 'Excellent', 'B': 'Good', 'C': 'Needs Attention', 'D': 'Poor', 'F': 'Critical'}[grade]

        # Per-material breakdown
        mat_data = {}
        for l in lenses:
            if l.material not in mat_data:
                mat_data[l.material] = {'total': 0, 'healthy': 0}
            mat_data[l.material]['total'] += 1
            if l.quantity > l.reorder_point:
                mat_data[l.material]['healthy'] += 1

        mat_lines = [f"- {m}: {int(d['healthy']/max(d['total'],1)*100)}% healthy ({d['healthy']}/{d['total']} SKUs)"
                     for m, d in sorted(mat_data.items())]

        return {
            'answer': f"**Overall Inventory Health Score: {health_pct:.0f}% — Grade {grade} ({grade_desc})**\n\n"
                      f"- Healthy (above reorder point): **{healthy}** SKUs ({health_pct:.0f}%)\n"
                      f"- Warning (at or below reorder): **{warning}** SKUs\n"
                      f"- Critical (out of stock): **{critical}** SKUs\n\n"
                      f"**Per material:**\n" + '\n'.join(mat_lines),
            'confidence': 1.0,
            'data': {'health_pct': health_pct, 'grade': grade, 'healthy': healthy, 'warning': warning, 'critical': critical},
            'suggestions': ['View Health Dashboard', 'Address low-stock items', 'Check Forecast page'],
        }

    # ── TOP TECHNICIAN BY XP ──────────────────────────────────────────────────
    if any(w in q for w in ['top technician', 'top tech', 'best technician', 'most xp', 'highest xp', 'technician leaderboard', 'who has most xp', 'who is the best']):
        techs = Technician.query.order_by(Technician.xp.desc()).limit(5).all()
        if not techs:
            return {
                'answer': "No technicians have been set up yet. Add technicians via the Technician Selector in the navbar.",
                'confidence': 0.9,
                'data': {},
                'suggestions': ['View Leaderboard', 'Add a technician'],
            }

        lines = []
        medals = ['1st', '2nd', '3rd', '4th', '5th']
        for i, t in enumerate(techs):
            name = t.display_name or t.name
            lines.append(f"{medals[i]}. **{name}** {t.avatar_emoji or ''} — {t.xp} XP, Level {t.level} ({t.rank_title}), {t.total_jobs_completed} jobs completed")

        top = techs[0]
        top_name = top.display_name or top.name

        return {
            'answer': f"**Top Technician: {top_name}** with **{top.xp} XP** at Level {top.level} ({top.rank_title}) {top.avatar_emoji or ''}\n\n**Full Leaderboard:**\n" + '\n'.join(lines),
            'confidence': 1.0,
            'data': {'top_name': top_name, 'top_xp': top.xp},
            'suggestions': ['View full Leaderboard', 'Check technician stats', 'Assign a job'],
        }

    # ── FALLBACK ──────────────────────────────────────────────────────────────
    return {
        'answer': "I'm not sure I understand that question. I can help with:\n\n- **Reorder recommendations** — \"What should I order?\"\n- **Burn rates** — \"What's burning fastest?\"\n- **Stock levels** — \"How many units do we have?\"\n- **Stockout predictions** — \"How long will our stock last?\"\n- **Waste analysis** — \"Which material is wasted most?\"\n- **Job queue** — \"How many jobs are pending?\"\n- **Health scores** — \"What's our overall health score?\"\n- **Drawer lookup** — \"Show me everything about drawer A1\"\n- **Oldest lenses** — \"Show me the oldest lenses\"\n- **Top technician** — \"Who's the top technician?\"\n\nTry one of these!",
        'confidence': 0.0,
        'data': {},
        'suggestions': ["What should I order?", "Which material is wasted most?", "What's our overall health score?", "Who's the top technician?"],
    }


@app.route('/briefing')
def briefing():
    """Morning Briefing — OptiLab News Network live broadcast style."""
    return render_template('briefing.html')


@app.route('/oracle')
def oracle():
    """Full-page AI Inventory Oracle experience."""
    return render_template('oracle.html')


@app.route('/api/oracle/query', methods=['POST'])
def oracle_query():
    """AI Oracle — answers inventory questions with real data analysis."""
    data = request.json or {}
    question = data.get('question', '').lower().strip()
    if not question:
        return jsonify({'answer': 'Please ask me something!', 'confidence': 0.0, 'data': {}, 'suggestions': []}), 400
    response = oracle_analyze(question)
    return jsonify(response)


@app.route('/time-machine')
def time_machine():
    """Time Machine - view historical inventory states."""
    earliest = db.session.query(db.func.min(StockTransaction.created_at)).scalar()
    total_txns = StockTransaction.query.count()
    return render_template('time_machine.html',
                           earliest=earliest,
                           total_txns=total_txns)


@app.route('/api/time-machine/snapshot')
def api_time_machine_snapshot():
    """Returns inventory state at a given timestamp. Query param: ?ts=2024-01-15T14:30:00"""
    ts_str = request.args.get('ts')
    if not ts_str:
        return jsonify({'error': 'ts parameter required'}), 400

    try:
        target_ts = datetime.fromisoformat(ts_str.replace('Z', ''))
    except ValueError:
        return jsonify({'error': 'Invalid timestamp format'}), 400

    lenses = LensBlank.query.filter(LensBlank.date_added <= target_ts).all()

    snapshot = []
    for lens in lenses:
        last_txn = StockTransaction.query.filter(
            StockTransaction.lens_id == lens.id,
            StockTransaction.created_at <= target_ts
        ).order_by(StockTransaction.created_at.desc()).first()

        if last_txn:
            qty_at_time = last_txn.quantity_after
        else:
            first_txn = StockTransaction.query.filter(
                StockTransaction.lens_id == lens.id
            ).order_by(StockTransaction.created_at.asc()).first()

            if first_txn:
                qty_at_time = first_txn.quantity_after - first_txn.delta
            else:
                qty_at_time = lens.quantity

        snapshot.append({
            'id': lens.id,
            'material': lens.material,
            'drawer_location': lens.drawer_location,
            'power_range': lens.power_range_display,
            'quantity': qty_at_time,
            'reorder_point': lens.reorder_point,
            'is_low': qty_at_time <= lens.reorder_point,
            'is_empty': qty_at_time == 0,
        })

    nearby_txns = StockTransaction.query.filter(
        StockTransaction.created_at <= target_ts,
        StockTransaction.created_at >= target_ts - timedelta(hours=1)
    ).order_by(StockTransaction.created_at.desc()).limit(10).all()

    recent_events = []
    for txn in nearby_txns:
        lens = db.session.get(LensBlank, txn.lens_id)
        if lens:
            recent_events.append({
                'type': txn.transaction_type,
                'delta': txn.delta,
                'qty_after': txn.quantity_after,
                'material': lens.material,
                'drawer': lens.drawer_location,
                'note': txn.note,
                'ts': txn.created_at.isoformat()
            })

    total_units = sum(s['quantity'] for s in snapshot)
    low_count = sum(1 for s in snapshot if s['is_low'])
    empty_count = sum(1 for s in snapshot if s['is_empty'])

    return jsonify({
        'timestamp': target_ts.isoformat(),
        'snapshot': snapshot,
        'stats': {
            'total_units': total_units,
            'total_skus': len(snapshot),
            'low_count': low_count,
            'empty_count': empty_count
        },
        'recent_events': recent_events
    })


@app.route('/api/time-machine/timeline')
def api_time_machine_timeline():
    """Returns a timeline of significant inventory events for the scrubber."""
    txns = StockTransaction.query.order_by(StockTransaction.created_at.asc()).all()

    if not txns:
        return jsonify({'events': [], 'date_range': {}})

    daily = defaultdict(lambda: {'receives': 0, 'usages': 0, 'waste': 0, 'count': 0})

    for txn in txns:
        day = txn.created_at.strftime('%Y-%m-%d')
        daily[day]['count'] += 1
        if txn.delta > 0:
            daily[day]['receives'] += txn.delta
        else:
            if txn.transaction_type == 'waste':
                daily[day]['waste'] += abs(txn.delta)
            else:
                daily[day]['usages'] += abs(txn.delta)

    events = [{'date': d, **stats} for d, stats in sorted(daily.items())]

    return jsonify({
        'events': events,
        'date_range': {
            'start': txns[0].created_at.isoformat() if txns else None,
            'end': txns[-1].created_at.isoformat() if txns else None
        }
    })


# ── TV Broadcast Mode ──────────────────────────────────────────────────────────

@app.route('/tv')
def tv_dashboard():
    """TV Broadcast Mode - wall display dashboard."""
    return render_template('tv_dashboard.html')


@app.route('/api/tv/stats')
def api_tv_stats():
    """Real-time stats for TV dashboard - polled every 10 seconds."""
    from datetime import date as date_obj

    # Today's stats
    today_start = datetime.combine(date_obj.today(), datetime.min.time())

    today_txns = StockTransaction.query.filter(
        StockTransaction.created_at >= today_start
    ).all()

    units_received_today = sum(t.delta for t in today_txns if t.delta > 0)
    units_used_today = sum(abs(t.delta) for t in today_txns if t.delta < 0 and t.transaction_type != 'waste')
    units_wasted_today = sum(abs(t.delta) for t in today_txns if t.transaction_type == 'waste')

    jobs_completed_today = RxJob.query.filter(
        RxJob.status == 'complete',
        RxJob.created_at >= today_start
    ).count()

    active_jobs = RxJob.query.filter(RxJob.status.notin_(['complete'])).count()
    rush_jobs = RxJob.query.filter(RxJob.priority == 'rush', RxJob.status.notin_(['complete'])).count()

    total_units = db.session.query(db.func.sum(LensBlank.quantity)).scalar() or 0
    low_stock_count = LensBlank.query.filter(LensBlank.quantity <= LensBlank.reorder_point).count()
    out_of_stock = LensBlank.query.filter(LensBlank.quantity == 0).count()

    # Health score
    total_skus = LensBlank.query.count()
    health_pct = max(0, 100 - (low_stock_count / max(total_skus, 1) * 100))

    # Top 5 leaderboard
    top_techs = Technician.query.order_by(Technician.xp.desc()).limit(5).all()

    # Recent activity (last 8 events)
    recent_txns = StockTransaction.query.order_by(
        StockTransaction.created_at.desc()
    ).limit(8).all()

    activity = []
    for txn in recent_txns:
        lens = db.session.get(LensBlank, txn.lens_id)
        if lens:
            activity.append({
                'type': txn.transaction_type,
                'delta': txn.delta,
                'material': lens.material,
                'drawer': lens.drawer_location,
                'ts': txn.created_at.strftime('%H:%M'),
                'icon': '📦' if txn.delta > 0 else '🔧' if txn.transaction_type == 'job_pull' else '♻️' if txn.transaction_type == 'waste' else '⚡'
            })

    # Material breakdown for mini chart
    material_totals = db.session.query(
        LensBlank.material,
        db.func.sum(LensBlank.quantity).label('total')
    ).group_by(LensBlank.material).order_by(db.text('total DESC')).all()

    # Low stock items for ticker
    low_stock_items = LensBlank.query.filter(
        LensBlank.quantity <= LensBlank.reorder_point
    ).order_by(LensBlank.quantity.asc()).limit(10).all()

    ticker_items = [
        {
            'material': l.material,
            'drawer': l.drawer_location,
            'quantity': l.quantity,
            'urgency': l.urgency,
        }
        for l in low_stock_items
    ]

    return jsonify({
        'timestamp': datetime.utcnow().strftime('%H:%M:%S'),
        'date': datetime.utcnow().strftime('%A, %B %d'),
        'stats': {
            'units_received_today': units_received_today,
            'units_used_today': units_used_today,
            'units_wasted_today': units_wasted_today,
            'jobs_completed_today': jobs_completed_today,
            'active_jobs': active_jobs,
            'rush_jobs': rush_jobs,
            'total_units': total_units,
            'low_stock_count': low_stock_count,
            'out_of_stock': out_of_stock,
            'health_pct': round(health_pct),
        },
        'leaderboard': [{'name': t.display_name or t.name, 'xp': t.xp, 'level': t.level, 'emoji': t.avatar_emoji} for t in top_techs],
        'activity': activity,
        'materials': [{'material': m, 'total': t} for m, t in material_totals],
        'ticker_items': ticker_items,
    })


@app.route('/api/weather-status')
def api_weather_status():
    """Returns inventory health as a weather metaphor for the dashboard widget."""
    from datetime import date as date_obj

    all_lenses = LensBlank.query.all()
    total = len(all_lenses)

    if total == 0:
        score = 100
        critical_count = 0
        warning_count = 0
        healthy_count = 0
    else:
        score = round(sum(l.health_score for l in all_lenses) / total)
        critical_count = sum(1 for l in all_lenses if l.urgency == 'critical')
        warning_count = sum(1 for l in all_lenses if l.urgency == 'warning')
        healthy_count = total - critical_count - warning_count

    # Map score to weather condition
    if score > 90:
        condition = 'clear'
        label = 'Clear Skies'
        description = 'Inventory is in excellent shape — all systems go'
    elif score > 70:
        condition = 'partly_cloudy'
        label = 'Partly Cloudy'
        issue_count = critical_count + warning_count
        description = f'{issue_count} lens{"es" if issue_count != 1 else ""} running low — check procurement'
    elif score > 50:
        condition = 'overcast'
        label = 'Overcast'
        description = f'{warning_count} warnings, {critical_count} critical — attention needed'
    elif score > 30:
        condition = 'rainy'
        label = 'Rainy'
        description = f'{critical_count} critical SKUs — reorder immediately'
    elif score > 10:
        condition = 'storm'
        label = 'Storm Warning'
        description = f'ALERT: {critical_count} critical SKUs, stock levels dangerously low'
    else:
        condition = 'tornado'
        label = 'TORNADO — PANIC MODE'
        description = f'CRITICAL FAILURE: {critical_count} SKUs at zero — lab operations at risk'

    # "Meteorological" metrics derived from real lab data
    today_start = datetime.combine(date_obj.today(), datetime.min.time())

    # Throughput: jobs completed today (lab temperature)
    jobs_today = RxJob.query.filter(
        RxJob.status == 'complete',
        RxJob.created_at >= today_start
    ).count()

    # Waste rate: waste units / total transactions today as a percentage (humidity)
    today_txns = StockTransaction.query.filter(
        StockTransaction.created_at >= today_start
    ).all()
    waste_today = sum(abs(t.delta) for t in today_txns if t.transaction_type == 'waste')
    total_moved_today = sum(abs(t.delta) for t in today_txns) or 1
    waste_rate = round((waste_today / total_moved_today) * 100)

    # Stock velocity: units moved today (wind speed)
    units_moved_today = sum(abs(t.delta) for t in today_txns if t.transaction_type != 'waste')

    # Active rush jobs
    rush_jobs = RxJob.query.filter(
        RxJob.priority == 'rush',
        RxJob.status.notin_(['complete'])
    ).count()

    return jsonify({
        'score': score,
        'condition': condition,
        'label': label,
        'description': description,
        'stats': {
            'critical_count': critical_count,
            'warning_count': warning_count,
            'healthy_count': healthy_count,
            'total': total,
            'rush_jobs': rush_jobs,
        },
        'temp': f'{jobs_today} jobs',
        'humidity': f'{waste_rate}%',
        'wind': f'{units_moved_today} units',
    })


@app.route('/what-if')
def what_if():
    """What-If Scenario Simulator."""
    materials = db.session.query(LensBlank.material).distinct().all()
    materials = [m[0] for m in materials]
    return render_template('what_if.html', materials=materials)


@app.route('/api/what-if/simulate', methods=['POST'])
def api_what_if_simulate():
    """
    Run a what-if simulation.

    Input JSON:
    {
        "scenario": {
            "num_jobs": 50,           # Number of jobs to simulate
            "days": 3,                # Over how many days
            "rush_pct": 0.2,          # % of jobs that are rush
            "material_bias": "CR-39", # Optional: bias toward this material
            "power_distribution": "normal"  # normal, high_minus, high_plus, random
        }
    }

    Output: Simulation results showing which lenses would be depleted and when
    """
    data = request.json
    scenario = data.get('scenario', {})
    if not isinstance(scenario, dict):
        scenario = {}

    num_jobs = min(int(scenario.get('num_jobs', 20)), 500)  # Cap at 500
    days = min(int(scenario.get('days', 1)), 30)  # Cap at 30 days
    rush_pct = float(scenario.get('rush_pct', 0.1))
    material_bias = scenario.get('material_bias', None)
    power_dist = scenario.get('power_distribution', 'normal')

    # Get current inventory (simulate starting state)
    lenses = LensBlank.query.filter(LensBlank.quantity > 0).all()

    if not lenses:
        return jsonify({'error': 'No inventory to simulate against'}), 400

    # Build a mutable inventory copy
    inventory = {l.id: {
        'material': l.material,
        'power_min': l.power_min,
        'power_max': l.power_max,
        'drawer': l.drawer_location,
        'quantity': l.quantity,
        'reorder_point': l.reorder_point,
        'lens_type': l.lens_type or 'single_vision'
    } for l in lenses}

    # Generate synthetic jobs
    import random

    # Power distribution functions
    def gen_sphere(dist):
        if dist == 'normal':
            return round(random.gauss(-2.0, 2.5) * 4) / 4  # Cluster around -2.00
        elif dist == 'high_minus':
            return round(random.gauss(-5.0, 2.0) * 4) / 4
        elif dist == 'high_plus':
            return round(random.gauss(3.0, 1.5) * 4) / 4
        else:
            return round(random.uniform(-10, 8) * 4) / 4

    # Material weights
    material_options = list(set(l['material'] for l in inventory.values()))
    if material_bias and material_bias in material_options:
        weights = [4.0 if m == material_bias else 1.0 for m in material_options]
    else:
        # Default weights: CR-39 most common, hi-index least
        weight_map = {'CR-39': 4, 'Polycarbonate': 3, 'Trivex': 2, 'Hi-Index 1.60': 1.5, 'Hi-Index 1.67': 1, 'Hi-Index 1.74': 0.5}
        weights = [weight_map.get(m, 1) for m in material_options]

    total_weight = sum(weights)
    norm_weights = [w / total_weight for w in weights]

    # Simulate jobs day by day
    simulation_log = []   # List of events
    stockout_events = []  # When things run out
    daily_summaries = []
    unmatched_jobs = 0

    jobs_per_day = [num_jobs // days + (1 if i < num_jobs % days else 0) for i in range(days)]

    for day in range(days):
        day_jobs = jobs_per_day[day]
        day_matched = 0
        day_unmatched = 0
        day_stockouts = []

        for job_num in range(day_jobs):
            # Generate a random Rx
            sphere = gen_sphere(power_dist)
            is_rush = random.random() < rush_pct

            # Pick material
            material = random.choices(material_options, weights=norm_weights)[0]

            # Find matching lens (simplified matching)
            candidates = [
                (lid, l) for lid, l in inventory.items()
                if l['material'] == material
                and l['power_min'] <= sphere <= l['power_max']
                and l['quantity'] > 0
            ]

            if not candidates:
                # Try any material
                candidates = [
                    (lid, l) for lid, l in inventory.items()
                    if l['power_min'] <= sphere <= l['power_max']
                    and l['quantity'] > 0
                ]

            if candidates:
                # Pick the one with highest quantity (greediest match)
                best = max(candidates, key=lambda x: x[1]['quantity'])
                lid, lens_data = best

                old_qty = inventory[lid]['quantity']
                inventory[lid]['quantity'] -= 1
                new_qty = inventory[lid]['quantity']

                event = {
                    'day': day + 1,
                    'job': job_num + 1,
                    'material': lens_data['material'],
                    'drawer': lens_data['drawer'],
                    'sphere': sphere,
                    'rush': is_rush,
                    'qty_after': new_qty
                }
                simulation_log.append(event)
                day_matched += 1

                # Check for stockout
                if new_qty == 0 and old_qty > 0:
                    stockout_events.append({
                        'day': day + 1,
                        'job_num': job_num + 1,
                        'material': lens_data['material'],
                        'drawer': lens_data['drawer'],
                        'jobs_processed': day * (num_jobs // days) + job_num + 1
                    })
                    day_stockouts.append(f"{lens_data['material']} ({lens_data['drawer']})")

                # Check for low stock
                if new_qty == inventory[lid]['reorder_point'] and new_qty > 0:
                    simulation_log[-1]['hit_reorder'] = True
            else:
                day_unmatched += 1
                unmatched_jobs += 1

        # End of day summary
        daily_summaries.append({
            'day': day + 1,
            'jobs_matched': day_matched,
            'jobs_unmatched': day_unmatched,
            'new_stockouts': len(day_stockouts),
            'stockout_items': day_stockouts
        })

    # Final inventory state analysis
    depleted = [
        {'material': l['material'], 'drawer': l['drawer'], 'remaining': 0, 'was': inv_start}
        for lid, l in inventory.items()
        if l['quantity'] == 0
        for inv_start in [next((ll.quantity for ll in lenses if ll.id == lid), 0)]
    ]

    critically_low = [
        {'material': l['material'], 'drawer': l['drawer'], 'remaining': l['quantity'],
         'reorder_point': l['reorder_point']}
        for lid, l in inventory.items()
        if 0 < l['quantity'] <= l['reorder_point']
    ]

    # Material usage breakdown
    material_usage = Counter(e['material'] for e in simulation_log)

    return jsonify({
        'scenario': scenario,
        'summary': {
            'total_jobs': num_jobs,
            'matched_jobs': num_jobs - unmatched_jobs,
            'unmatched_jobs': unmatched_jobs,
            'stockout_count': len(stockout_events),
            'critically_low_count': len(critically_low),
            'fulfillment_rate': round((num_jobs - unmatched_jobs) / num_jobs * 100, 1)
        },
        'stockout_events': stockout_events[:20],  # First 20 stockouts
        'daily_summaries': daily_summaries,
        'final_inventory': sorted([
            {'material': l['material'], 'drawer': l['drawer'],
             'remaining': l['quantity'], 'reorder_point': l['reorder_point']}
            for l in inventory.values()
        ], key=lambda x: x['remaining']),
        'depleted_items': depleted,
        'critically_low': critically_low,
        'material_usage': dict(material_usage)
    })


# ── 3D Cabinet Visualization ───────────────────────────────────────────────────

@app.route('/3d-cabinet')
def cabinet_3d():
    """3D Cabinet Visualization."""
    return render_template('cabinet_3d.html')


# ── WARP DRIVE REORDER ─────────────────────────────────────────────────────────

@app.route('/api/warp-status')
def warp_status():
    """Returns current critical/low stock counts to power the WARP DRIVE button."""
    critical_count = LensBlank.query.filter(LensBlank.quantity == 0).count()
    low_count = (
        LensBlank.query
        .filter(LensBlank.quantity > 0, LensBlank.quantity <= LensBlank.reorder_point)
        .count()
    )
    total_needing_reorder = critical_count + low_count
    return jsonify({
        'critical_count': critical_count,
        'low_count': low_count,
        'total_needing_reorder': total_needing_reorder,
        'warp_needed': total_needing_reorder > 0,
    })


@app.route('/api/warp-reorder', methods=['POST'])
def warp_reorder():
    """
    WARP DRIVE REORDER: Auto-creates draft Purchase Orders for all low/critical
    stock lenses, grouped optimally by supplier.
    """
    # 1. Find all lenses at or below their reorder point
    low_lenses = (
        LensBlank.query
        .filter(LensBlank.quantity <= LensBlank.reorder_point)
        .order_by(LensBlank.drawer_location)
        .all()
    )

    if not low_lenses:
        return jsonify({
            'success': True,
            'pos_created': 0,
            'items_ordered': 0,
            'total_lenses': 0,
            'purchase_orders': [],
            'animation_duration': 3000,
        })

    # 2. Group by supplier_id (None -> "unassigned")
    groups = {}
    for lens in low_lenses:
        key = lens.supplier_id if lens.supplier_id else 'unassigned'
        if key not in groups:
            groups[key] = {
                'supplier': lens.supplier if lens.supplier_id else None,
                'lenses': [],
            }
        # Order enough to triple the reorder point, minimum reorder_point units
        qty_to_order = max(lens.reorder_point * 3 - lens.quantity, lens.reorder_point)
        groups[key]['lenses'].append({'lens': lens, 'qty': qty_to_order})

    # 3. Create a draft PurchaseOrder per supplier group
    timestamp = int(time.time())
    created_pos = []
    total_items = 0
    unassigned_lenses = []

    for supplier_key, group in groups.items():
        # Skip lenses with no supplier — cannot create a PO without one
        if supplier_key == 'unassigned':
            unassigned_lenses.extend(
                {'lens_id': e['lens'].id, 'name': f"{e['lens'].material} {e['lens'].drawer_location}"}
                for e in group['lenses']
            )
            continue

        supplier_obj = group['supplier']
        supplier_label = supplier_obj.name if supplier_obj else 'Unassigned'

        po_number = f"WARP-{timestamp}-{supplier_key}"
        po = PurchaseOrder(
            po_number=po_number,
            supplier_id=supplier_obj.id,
            status='draft',
            notes='Auto-generated by WARP DRIVE REORDER',
        )
        db.session.add(po)
        db.session.flush()  # get po.id before adding items

        items_in_po = 0
        for entry in group['lenses']:
            item = POItem(
                po_id=po.id,
                lens_id=entry['lens'].id,
                quantity_ordered=entry['qty'],
            )
            db.session.add(item)
            items_in_po += 1
            total_items += 1

        db.session.commit()

        created_pos.append({
            'po_number': po_number,
            'supplier': supplier_label,
            'items': items_in_po,
            'id': po.id,
        })

    return jsonify({
        'success': True,
        'pos_created': len(created_pos),
        'items_ordered': total_items,
        'total_lenses': len(low_lenses),
        'purchase_orders': created_pos,
        'skipped_unassigned': len(unassigned_lenses),
        'unassigned_lenses': unassigned_lenses,
        'animation_duration': 3000,
    })


# ── DNA Lab ─────────────────────────────────────────────────────────────────

@app.route('/dna-lab')
def dna_lab():
    lenses = LensBlank.query.order_by(LensBlank.material, LensBlank.base_curve).all()
    return render_template('dna_lab.html', lenses=lenses)


@app.route('/api/dna-lab')
def api_dna_lab():
    lenses = LensBlank.query.order_by(LensBlank.material, LensBlank.base_curve).all()
    return jsonify([{
        'id': l.id,
        'material': l.material,
        'base_curve': l.base_curve,
        'power_min': l.power_min,
        'power_max': l.power_max,
        'diameter': l.diameter,
        'quantity': l.quantity,
        'reorder_point': l.reorder_point,
        'lens_type': l.lens_type or 'single_vision',
        'drawer_location': l.drawer_location,
        'is_low_stock': l.is_low_stock,
    } for l in lenses])


@app.route('/predict')
def predict_reorder():
    """Predictive Reorder AI - machine learning style predictions without ML libraries."""
    return render_template('predict.html')


@app.route('/api/predict/reorder')
def api_predict_reorder():
    """
    Predict reorder needs using statistical analysis of transaction history.
    Uses exponential moving average and trend analysis.
    """
    lenses = LensBlank.query.all()
    predictions = []

    for lens in lenses:
        ninety_days_ago = datetime.utcnow() - timedelta(days=90)
        txns = StockTransaction.query.filter(
            StockTransaction.lens_id == lens.id,
            StockTransaction.created_at >= ninety_days_ago,
            StockTransaction.delta < 0
        ).order_by(StockTransaction.created_at.asc()).all()

        if not txns:
            if lens.quantity <= lens.reorder_point:
                predictions.append({
                    'lens_id': lens.id,
                    'material': lens.material,
                    'drawer': lens.drawer_location,
                    'power_range': lens.power_range_display,
                    'current_qty': lens.quantity,
                    'reorder_point': lens.reorder_point,
                    'daily_rate': 0,
                    'weekly_rate': 0,
                    'trend': 'no_data',
                    'trend_label': '— No Data',
                    'days_until_stockout': None,
                    'recommended_order_qty': lens.reorder_point * 3,
                    'urgency': 'critical' if lens.quantity == 0 else 'watch',
                    'confidence': 0.3,
                    'reason': 'No usage history — currently below reorder point'
                })
            continue

        total_consumed = sum(abs(t.delta) for t in txns)
        days_with_data = max(1, (txns[-1].created_at - txns[0].created_at).days + 1)

        third = max(1, len(txns) // 3)
        early_rate = sum(abs(t.delta) for t in txns[:third]) / max(1, third)
        late_rate = sum(abs(t.delta) for t in txns[-third:]) / max(1, third)

        overall_daily = total_consumed / max(1, days_with_data)

        trend_ratio = late_rate / max(0.01, early_rate)
        if trend_ratio > 1.2:
            trend = 'increasing'
            trend_label = '📈 Increasing'
            projected_daily = overall_daily * min(1.5, trend_ratio)
        elif trend_ratio < 0.8:
            trend = 'decreasing'
            trend_label = '📉 Decreasing'
            projected_daily = overall_daily * max(0.7, trend_ratio)
        else:
            trend = 'stable'
            trend_label = '➡️ Stable'
            projected_daily = overall_daily

        if projected_daily > 0:
            days_until_stockout = int(lens.quantity / projected_daily)
        else:
            days_until_stockout = 999

        if days_until_stockout <= 7 or lens.quantity == 0:
            urgency = 'critical'
        elif days_until_stockout <= 14 or lens.quantity <= lens.reorder_point:
            urgency = 'warning'
        elif days_until_stockout <= 30:
            urgency = 'watch'
        else:
            urgency = 'healthy'

        lead_time_buffer = 7
        recommended_qty = int(projected_daily * (30 + lead_time_buffer)) - lens.quantity
        recommended_qty = max(0, recommended_qty)

        confidence = min(0.95, 0.5 + (len(txns) / 100) * 0.45)

        if urgency in ('critical', 'warning', 'watch') or trend == 'increasing':
            predictions.append({
                'lens_id': lens.id,
                'material': lens.material,
                'drawer': lens.drawer_location,
                'power_range': lens.power_range_display,
                'current_qty': lens.quantity,
                'reorder_point': lens.reorder_point,
                'daily_rate': round(projected_daily, 2),
                'weekly_rate': round(projected_daily * 7, 1),
                'trend': trend,
                'trend_label': trend_label,
                'days_until_stockout': min(999, days_until_stockout),
                'recommended_order_qty': recommended_qty,
                'urgency': urgency,
                'confidence': round(confidence, 2),
                'reason': f"Using {round(projected_daily, 1)}/day — {days_until_stockout} days left at current rate"
            })

    urgency_order = {'critical': 0, 'warning': 1, 'watch': 2, 'healthy': 3}
    predictions.sort(key=lambda x: (urgency_order.get(x['urgency'], 4), x.get('days_until_stockout') or 999))

    summary = {
        'critical_count': sum(1 for p in predictions if p['urgency'] == 'critical'),
        'warning_count': sum(1 for p in predictions if p['urgency'] == 'warning'),
        'watch_count': sum(1 for p in predictions if p['urgency'] == 'watch'),
        'total_predictions': len(predictions),
        'total_recommended_units': sum(p['recommended_order_qty'] for p in predictions)
    }

    return jsonify({'predictions': predictions, 'summary': summary})


@app.route('/stock-exchange')
def stock_exchange():
    return render_template('stock_exchange.html')


@app.route('/api/stock-exchange/data')
def api_stock_exchange_data():
    """Return real-time market data for each lens 'ticker'"""
    import math

    lenses = LensBlank.query.all()
    tickers = []

    # Global market stats
    total_market_cap = 0
    total_volume_24h = 0

    for lens in lenses:
        # Get 30-day transaction history
        thirty_days_ago = datetime.utcnow() - timedelta(days=30)
        seven_days_ago = datetime.utcnow() - timedelta(days=7)
        yesterday = datetime.utcnow() - timedelta(days=1)

        txns_30d = StockTransaction.query.filter(
            StockTransaction.lens_id == lens.id,
            StockTransaction.created_at >= thirty_days_ago
        ).order_by(StockTransaction.created_at.asc()).all()

        txns_7d = [t for t in txns_30d if t.created_at >= seven_days_ago]
        txns_24h = [t for t in txns_30d if t.created_at >= yesterday]

        # Calculate demand (negative deltas = consumption)
        demand_30d = sum(-t.delta for t in txns_30d if t.delta < 0)
        demand_7d = sum(-t.delta for t in txns_7d if t.delta < 0)
        demand_24h = sum(-t.delta for t in txns_24h if t.delta < 0)

        # Supply (positive deltas = received)
        supply_30d = sum(t.delta for t in txns_30d if t.delta > 0)

        # "Price" = demand pressure / supply pressure (scarcity metric)
        daily_demand = demand_30d / 30 if demand_30d > 0 else 0.1
        scarcity = max(0, 1 - (lens.quantity / max(lens.reorder_point * 3, 10)))

        # Base price by material
        material_base = {
            'CR-39': 10.0,
            'Polycarbonate': 18.0,
            'Trivex': 35.0,
            'Hi-Index 1.60': 45.0,
            'Hi-Index 1.67': 65.0,
            'Hi-Index 1.74': 95.0,
        }.get(lens.material, 20.0)

        # Current price = base * (1 + demand_factor + scarcity_factor)
        demand_factor = min(daily_demand / 10, 2.0)
        price = material_base * (1 + demand_factor * 0.5 + scarcity * 1.5)

        # 24h change (simulate based on recent vs older demand)
        week_ago_demand = demand_7d / 7 if demand_7d > 0 else 0
        two_week_demand = demand_30d / 30 if demand_30d > 0 else 0
        price_change_pct = ((week_ago_demand - two_week_demand) / max(two_week_demand, 0.01)) * 100
        price_change_pct = max(-30, min(30, price_change_pct))  # cap at ±30%

        # Volume = total transactions in 24h (count of units moved)
        volume_24h = demand_24h + sum(t.delta for t in txns_24h if t.delta > 0)
        total_volume_24h += volume_24h

        # Market cap = price * quantity
        market_cap = price * max(lens.quantity, 0)
        total_market_cap += market_cap

        # RSI calculation (14-period on daily demand)
        daily_demands = []
        for day_offset in range(14):
            day_start = datetime.utcnow() - timedelta(days=day_offset + 1)
            day_end = datetime.utcnow() - timedelta(days=day_offset)
            day_txns = [t for t in txns_30d if day_start <= t.created_at < day_end]
            daily_demands.append(sum(-t.delta for t in day_txns if t.delta < 0))

        gains = [max(0, daily_demands[i] - daily_demands[i + 1]) for i in range(len(daily_demands) - 1)]
        losses = [max(0, daily_demands[i + 1] - daily_demands[i]) for i in range(len(daily_demands) - 1)]
        avg_gain = sum(gains) / len(gains) if gains else 0
        avg_loss = max(sum(losses) / len(losses) if losses else 0.01, 0.001)
        rs = avg_gain / max(avg_loss, 0.01)
        rsi = 100 - (100 / (1 + rs))

        # Signal
        if lens.quantity <= 0:
            signal = 'CRITICAL'
            signal_color = '#ff0000'
        elif rsi > 70 or (scarcity > 0.7):
            signal = 'BUY'
            signal_color = '#00ff88'
        elif rsi < 30 and lens.quantity > lens.reorder_point * 2:
            signal = 'SELL'
            signal_color = '#ff6b6b'
        else:
            signal = 'HOLD'
            signal_color = '#ffd700'

        # Ticker symbol: material abbreviation + lens id
        mat_abbrev = {
            'CR-39': 'CR39',
            'Polycarbonate': 'POLY',
            'Trivex': 'TRVX',
            'Hi-Index 1.60': 'HI60',
            'Hi-Index 1.67': 'HI67',
            'Hi-Index 1.74': 'HI74',
        }.get(lens.material, 'LENS')

        ticker_symbol = f"{mat_abbrev}-{lens.id}"

        # Generate OHLC-style 7-day price history
        price_history = []
        for day in range(7, -1, -1):
            d_start = datetime.utcnow() - timedelta(days=day + 1)
            d_end = datetime.utcnow() - timedelta(days=day)
            d_txns = [t for t in txns_30d if d_start <= t.created_at < d_end]
            d_demand = sum(-t.delta for t in d_txns if t.delta < 0)
            d_supply = sum(t.delta for t in d_txns if t.delta > 0)
            d_price = material_base * (1 + (d_demand / max(d_demand + d_supply + 1, 1)) * 0.8)
            price_history.append(round(d_price, 2))

        tickers.append({
            'id': lens.id,
            'symbol': ticker_symbol,
            'name': f"{lens.material} {lens.power_min:+.2f} to {lens.power_max:+.2f}",
            'material': lens.material,
            'drawer': lens.drawer_location,
            'price': round(price, 2),
            'price_change_pct': round(price_change_pct, 2),
            'volume_24h': int(volume_24h),
            'market_cap': round(market_cap, 2),
            'quantity': lens.quantity,
            'reorder_point': lens.reorder_point,
            'rsi': round(rsi, 1),
            'signal': signal,
            'signal_color': signal_color,
            'demand_7d': demand_7d,
            'demand_30d': demand_30d,
            'scarcity': round(scarcity, 3),
            'price_history': price_history,
        })

    # Sort by market cap descending
    tickers.sort(key=lambda x: x['market_cap'], reverse=True)

    # Market indices
    buy_count = sum(1 for t in tickers if t['signal'] == 'BUY')
    sell_count = sum(1 for t in tickers if t['signal'] == 'SELL')
    critical_count = sum(1 for t in tickers if t['signal'] == 'CRITICAL')
    hold_count = sum(1 for t in tickers if t['signal'] == 'HOLD')

    fear_greed = max(0, min(100, 50 + (buy_count - sell_count - critical_count * 2) * 5))

    return jsonify({
        'tickers': tickers,
        'market': {
            'total_cap': round(total_market_cap, 2),
            'total_volume': int(total_volume_24h),
            'fear_greed_index': fear_greed,
            'buy_signals': buy_count,
            'hold_signals': hold_count,
            'sell_signals': sell_count,
            'critical_signals': critical_count,
            'timestamp': datetime.utcnow().isoformat()
        }
    })


@app.route('/neural-brain')
def neural_brain():
    return render_template('neural_brain.html')

@app.route('/api/neural-brain/training-data')
def api_neural_brain_training_data():
    """Return formatted training data for the browser-based neural network"""
    from datetime import datetime, timedelta

    lenses = LensBlank.query.all()
    training_samples = []

    for lens in lenses:
        # Get 90 days of daily consumption
        ninety_days_ago = datetime.utcnow() - timedelta(days=90)
        txns = StockTransaction.query.filter(
            StockTransaction.lens_id == lens.id,
            StockTransaction.created_at >= ninety_days_ago
        ).order_by(StockTransaction.created_at.asc()).all()

        # Build daily consumption time series
        daily_consumption = [0] * 90
        for txn in txns:
            if txn.delta < 0:  # consumption
                days_ago = (datetime.utcnow() - txn.created_at).days
                if 0 <= days_ago < 90:
                    daily_consumption[89 - days_ago] += abs(txn.delta)

        # Create sliding window training samples (14-day window -> predict next 7)
        window = 14
        forecast = 7
        for i in range(len(daily_consumption) - window - forecast):
            features = daily_consumption[i:i+window]
            label = sum(daily_consumption[i+window:i+window+forecast])
            training_samples.append({
                'features': features,
                'label': label,
                'lens_id': lens.id,
                'material': lens.material,
                'current_qty': lens.quantity,
                'reorder_point': lens.reorder_point,
            })

    # Also prepare prediction inputs (last 14 days for each lens)
    prediction_inputs = []
    for lens in lenses:
        fourteen_days_ago = datetime.utcnow() - timedelta(days=14)
        txns = StockTransaction.query.filter(
            StockTransaction.lens_id == lens.id,
            StockTransaction.created_at >= fourteen_days_ago
        ).order_by(StockTransaction.created_at.asc()).all()

        daily = [0] * 14
        for txn in txns:
            if txn.delta < 0:
                days_ago = (datetime.utcnow() - txn.created_at).days
                if 0 <= days_ago < 14:
                    daily[13 - days_ago] += abs(txn.delta)

        prediction_inputs.append({
            'lens_id': lens.id,
            'material': lens.material,
            'power_range': f"{lens.power_min:+.2f} to {lens.power_max:+.2f}",
            'drawer': lens.drawer_location,
            'current_qty': lens.quantity,
            'reorder_point': lens.reorder_point,
            'features': daily,
        })

    return jsonify({
        'training_samples': training_samples,
        'prediction_inputs': prediction_inputs,
        'meta': {
            'total_lenses': len(lenses),
            'total_samples': len(training_samples),
            'window_size': 14,
            'forecast_days': 7,
        }
    })


@app.route('/universe')
def universe():
    return render_template('universe.html')


@app.route('/constellation')
def constellation():
    return render_template('constellation.html')


@app.route('/seismograph')
def seismograph():
    return render_template('seismograph.html')


@app.route('/scanner')
def qr_scanner():
    return render_template('qr_scanner.html')


@app.route('/speed-dating')
def speed_dating():
    lenses = LensBlank.query.filter(
        LensBlank.quantity <= LensBlank.reorder_point
    ).order_by(LensBlank.quantity.asc()).all()
    lenses_data = [l.to_dict() for l in lenses]
    return render_template('speed_dating.html', lenses=lenses, lenses_data=lenses_data)


@app.route('/api/constellation-data')
def api_constellation_data():
    lenses = LensBlank.query.all()
    stars = []
    for lens in lenses:
        stars.append({
            'id': lens.id,
            'material': lens.material,
            'base_curve': lens.base_curve or 6.0,
            'power_min': lens.power_min or 0,
            'power_max': lens.power_max or 0,
            'center_power': ((lens.power_min or 0) + (lens.power_max or 0)) / 2,
            'diameter': lens.diameter or 65,
            'quantity': lens.quantity,
            'reorder_point': lens.reorder_point,
            'drawer_location': lens.drawer_location,
            'health_score': lens.health_score,
            'is_low_stock': lens.is_low_stock,
            'lens_type': lens.lens_type or 'single_vision'
        })
    return jsonify({'stars': stars})


# ── Predictive Demand Forecasting Engine ────────────────────────────────────────

def calculate_demand_forecast(lens_id, days_ahead=30):
    """
    Multi-model demand forecasting:
    1. Linear trend (simple linear regression on daily usage)
    2. Exponential smoothing (weighted recent data)
    3. Day-of-week pattern detection
    4. Combines into ensemble prediction
    """
    import math

    # Get last 90 days of transaction history
    cutoff = datetime.utcnow() - timedelta(days=90)
    txs = StockTransaction.query.filter(
        StockTransaction.lens_id == lens_id,
        StockTransaction.created_at >= cutoff,
        StockTransaction.delta < 0  # outbound only (usage/pulls)
    ).order_by(StockTransaction.created_at).all()

    if not txs:
        return None

    # Build daily usage array
    day_usage = {}
    for tx in txs:
        day = tx.created_at.date().isoformat()
        day_usage[day] = day_usage.get(day, 0) + abs(tx.delta)

    # Fill gaps with 0
    start = (datetime.utcnow() - timedelta(days=90)).date()
    all_days = {}
    for i in range(90):
        d = (start + timedelta(days=i)).isoformat()
        all_days[d] = day_usage.get(d, 0)

    daily_values = list(all_days.values())
    avg_daily = sum(daily_values) / max(len(daily_values), 1)

    if avg_daily == 0:
        return None

    # Linear regression (simple least squares)
    n = len(daily_values)
    x_mean = (n - 1) / 2
    y_mean = avg_daily

    numerator = sum((i - x_mean) * (daily_values[i] - y_mean) for i in range(n))
    denominator = sum((i - x_mean) ** 2 for i in range(n))
    slope = numerator / denominator if denominator != 0 else 0
    intercept = y_mean - slope * x_mean

    # Exponential smoothing (alpha=0.3, heavier weight on recent)
    alpha = 0.3
    smoothed = daily_values[0] if daily_values else 0
    for v in daily_values[1:]:
        smoothed = alpha * v + (1 - alpha) * smoothed

    # Day of week patterns (0=Monday...6=Sunday)
    dow_totals = {i: [] for i in range(7)}
    start_date = start
    for i, val in enumerate(daily_values):
        d = (start_date + timedelta(days=i))
        dow_totals[d.weekday()].append(val)

    dow_avg = {dow: (sum(vals) / len(vals) if vals else avg_daily) for dow, vals in dow_totals.items()}

    # Generate forecast
    forecasts = []
    today = datetime.utcnow().date()
    for i in range(days_ahead):
        forecast_date = today + timedelta(days=i + 1)

        # Linear trend prediction
        linear_pred = max(0, intercept + slope * (n + i))

        # Smoothed prediction (decaying toward smoothed value)
        smooth_pred = smoothed * (0.98 ** i)

        # Day-of-week adjusted
        dow = forecast_date.weekday()
        dow_factor = dow_avg[dow] / avg_daily if avg_daily > 0 else 1.0

        # Ensemble: weighted average
        ensemble = (0.4 * linear_pred + 0.4 * smooth_pred + 0.2 * avg_daily * dow_factor)

        forecasts.append({
            'date': forecast_date.isoformat(),
            'predicted_usage': round(ensemble, 2),
            'lower_bound': round(max(0, ensemble * 0.6), 2),
            'upper_bound': round(ensemble * 1.4, 2),
            'day_of_week': forecast_date.strftime('%a'),
            'is_weekend': forecast_date.weekday() >= 5
        })

    lens = db.session.get(LensBlank, lens_id)
    stockout_day = None
    running_qty = lens.quantity if lens else 0
    for i, f in enumerate(forecasts):
        running_qty -= f['predicted_usage']
        if running_qty <= 0 and stockout_day is None:
            stockout_day = i + 1

    return {
        'lens_id': lens_id,
        'avg_daily_usage': round(avg_daily, 2),
        'trend_slope': round(slope, 4),
        'trend_direction': 'increasing' if slope > 0.01 else 'decreasing' if slope < -0.01 else 'stable',
        'confidence': min(100, int(len(txs) / 0.9)),
        'days_of_stock': round(lens.quantity / avg_daily, 1) if lens and avg_daily > 0 else 999,
        'predicted_stockout_day': stockout_day,
        'forecasts': forecasts[:days_ahead],
        'current_qty': lens.quantity if lens else 0,
        'reorder_point': lens.reorder_point if lens else 5
    }


@app.route('/predictions')
def predictions():
    """Prediction dashboard page."""
    lenses = LensBlank.query.filter(LensBlank.quantity > 0).all()
    return render_template('predictions.html', lenses=lenses)


@app.route('/api/predictions/lens/<int:lens_id>')
def api_lens_prediction(lens_id):
    """Return 30-day demand forecast for a single lens."""
    result = calculate_demand_forecast(lens_id, days_ahead=30)
    if not result:
        return jsonify({'error': 'Insufficient transaction history'}), 404
    return jsonify(result)


@app.route('/api/predictions/summary')
def api_predictions_summary():
    """Return risk summary for all lenses — who is about to run out?"""
    lenses = LensBlank.query.all()
    at_risk = []

    for lens in lenses:
        forecast = calculate_demand_forecast(lens.id, days_ahead=30)
        if forecast and forecast['predicted_stockout_day'] is not None:
            at_risk.append({
                'id': lens.id,
                'material': lens.material,
                'drawer_location': lens.drawer_location,
                'power_min': lens.power_min,
                'power_max': lens.power_max,
                'current_qty': lens.quantity,
                'days_of_stock': forecast['days_of_stock'],
                'stockout_day': forecast['predicted_stockout_day'],
                'avg_daily_usage': forecast['avg_daily_usage'],
                'trend_direction': forecast['trend_direction'],
                'confidence': forecast['confidence'],
                'urgency': 'critical' if forecast['predicted_stockout_day'] <= 7 else 'warning' if forecast['predicted_stockout_day'] <= 14 else 'watch'
            })

    at_risk.sort(key=lambda x: x['stockout_day'])

    return jsonify({
        'at_risk': at_risk[:20],
        'total_at_risk': len(at_risk),
        'critical_count': sum(1 for r in at_risk if r['urgency'] == 'critical'),
        'warning_count': sum(1 for r in at_risk if r['urgency'] == 'warning'),
        'watch_count': sum(1 for r in at_risk if r['urgency'] == 'watch'),
    })


@app.route('/api/defcon')
def api_defcon():
    lenses = LensBlank.query.all()
    zero_count = sum(1 for l in lenses if l.quantity == 0)
    critical_count = sum(1 for l in lenses if 0 < l.quantity <= l.reorder_point // 2)
    low_count = sum(1 for l in lenses if l.quantity <= l.reorder_point and l.quantity > 0)
    rush_jobs = RxJob.query.filter_by(priority='rush', status='pending').count()

    # Calculate DEFCON level
    if zero_count >= 5 or (zero_count >= 2 and rush_jobs >= 3):
        level = 1
    elif zero_count >= 2 or (critical_count >= 5 and rush_jobs >= 2):
        level = 2
    elif zero_count >= 1 or critical_count >= 3 or (low_count >= 8 and rush_jobs >= 1):
        level = 3
    elif low_count >= 5 or critical_count >= 1:
        level = 4
    else:
        level = 5

    labels = {5: 'ALL CLEAR', 4: 'ELEVATED', 3: 'HIGH', 2: 'SEVERE', 1: 'MAXIMUM ALERT'}
    colors = {5: '#00ff88', 4: '#00d4ff', 3: '#ffaa00', 2: '#ff6600', 1: '#ff0000'}
    descriptions = {
        5: 'Lab inventory is healthy. All systems nominal.',
        4: 'Minor inventory concerns detected. Monitor procurement.',
        3: 'Multiple items critically low. Initiate reorder procedures.',
        2: 'Stockouts imminent. Emergency procurement required.',
        1: 'MULTIPLE STOCKOUTS. MAXIMUM ALERT. Immediate action required.'
    }

    return jsonify({
        'level': level,
        'label': labels[level],
        'color': colors[level],
        'description': descriptions[level],
        'zero_count': zero_count,
        'critical_count': critical_count,
        'low_count': low_count,
        'rush_jobs': rush_jobs
    })


@app.route('/war-game')
def war_game():
    suppliers = Supplier.query.filter_by(is_active=True).all()
    return render_template('war_game.html', suppliers=suppliers)


@app.route('/api/war-game/simulate', methods=['POST'])
def api_war_game_simulate():
    """Simulate inventory impact of various scenarios."""
    data = request.get_json()
    scenario_type = data.get('scenario')
    params = data.get('params', {})

    lenses = LensBlank.query.all()

    results = {'scenario': scenario_type, 'impacts': [], 'overall_risk': 'low', 'message': ''}

    if scenario_type == 'order_surge':
        multiplier = float(params.get('multiplier', 2.0))
        days = int(params.get('days', 7))

        for lens in lenses:
            cutoff = datetime.utcnow() - timedelta(days=30)
            txs = StockTransaction.query.filter(
                StockTransaction.lens_id == lens.id,
                StockTransaction.created_at >= cutoff,
                StockTransaction.delta < 0
            ).all()
            avg_daily = abs(sum(t.delta for t in txs)) / 30.0
            simulated_usage = avg_daily * multiplier * days
            remaining = lens.quantity - simulated_usage

            if simulated_usage > 0:
                results['impacts'].append({
                    'id': lens.id,
                    'drawer': lens.drawer_location,
                    'material': lens.material,
                    'current_qty': lens.quantity,
                    'simulated_usage': round(simulated_usage, 1),
                    'remaining': round(max(0, remaining), 1),
                    'will_stockout': remaining <= 0,
                    'days_until_stockout': round(lens.quantity / (avg_daily * multiplier), 1) if avg_daily * multiplier > 0 else 999
                })

        stockout_count = sum(1 for i in results['impacts'] if i['will_stockout'])
        results['overall_risk'] = 'critical' if stockout_count > 5 else 'high' if stockout_count > 2 else 'medium' if stockout_count > 0 else 'low'
        results['message'] = f"With {multiplier}x order volume for {days} days: {stockout_count} lenses would stock out"
        results['stockout_count'] = stockout_count

    elif scenario_type == 'supplier_outage':
        supplier_id = params.get('supplier_id')
        outage_days = int(params.get('days', 14))

        for lens in lenses:
            if supplier_id and str(lens.supplier_id) != str(supplier_id):
                continue
            days_left = lens.quantity / max(lens.reorder_point / 7, 0.1)
            results['impacts'].append({
                'id': lens.id,
                'drawer': lens.drawer_location,
                'material': lens.material,
                'current_qty': lens.quantity,
                'days_of_stock': round(days_left, 1),
                'will_stockout_in_outage': days_left < outage_days,
                'shortfall': max(0, round((outage_days - days_left) * (lens.reorder_point / 7), 1))
            })

        at_risk = sum(1 for i in results['impacts'] if i.get('will_stockout_in_outage'))
        results['overall_risk'] = 'critical' if at_risk > 5 else 'high' if at_risk > 2 else 'medium' if at_risk > 0 else 'low'
        results['message'] = f"During {outage_days}-day supplier outage: {at_risk} lenses would stock out"
        results['stockout_count'] = at_risk

    results['impacts'].sort(key=lambda x: x.get('remaining', x.get('current_qty', 0)))
    results['impacts'] = results['impacts'][:20]

    return jsonify(results)


# ── Speed Run Routes ────────────────────────────────────────────────────────────

@app.route('/api/speedrun/start', methods=['POST'])
def api_speedrun_start():
    """Start a speed run timer for a technician"""
    data = request.get_json()
    tech_name = data.get('technician', session.get('current_technician', 'Unknown'))
    job_id = data.get('job_id')

    session['speedrun_start'] = time.time()
    session['speedrun_tech'] = tech_name
    session['speedrun_job'] = job_id

    return jsonify({'started': True, 'timestamp': time.time(), 'technician': tech_name})


@app.route('/api/speedrun/complete', methods=['POST'])
def api_speedrun_complete():
    """Complete a speed run and record the time"""
    start_time = session.get('speedrun_start')
    if not start_time:
        return jsonify({'error': 'No active speed run'}), 400

    elapsed = time.time() - start_time
    tech_name = session.get('speedrun_tech', 'Unknown')
    job_id = session.get('speedrun_job')

    # Clear session
    session.pop('speedrun_start', None)
    session.pop('speedrun_tech', None)
    session.pop('speedrun_job', None)

    # Store in a simple in-memory leaderboard
    if not hasattr(app, '_speedrun_leaderboard'):
        app._speedrun_leaderboard = []

    record = {
        'technician': tech_name,
        'elapsed_seconds': round(elapsed, 2),
        'elapsed_display': f"{int(elapsed//60)}:{str(int(elapsed%60)).zfill(2)}.{str(int((elapsed%1)*100)).zfill(2)}",
        'job_id': job_id,
        'timestamp': datetime.utcnow().isoformat(),
        'rank': None
    }

    app._speedrun_leaderboard.append(record)
    app._speedrun_leaderboard.sort(key=lambda x: x['elapsed_seconds'])
    app._speedrun_leaderboard = app._speedrun_leaderboard[:50]  # keep top 50

    # Find rank
    for i, r in enumerate(app._speedrun_leaderboard):
        if r['technician'] == tech_name and r['elapsed_seconds'] == record['elapsed_seconds']:
            record['rank'] = i + 1
            r['rank'] = i + 1
            break

    # Award XP bonus for fast pulls
    if elapsed < 60:
        try:
            award_xp(tech_name, 'complete_job')
        except Exception:
            pass

    return jsonify({
        'elapsed': elapsed,
        'display': record['elapsed_display'],
        'rank': record['rank'],
        'is_personal_best': record['rank'] == 1,
        'all_time_best': app._speedrun_leaderboard[0] if app._speedrun_leaderboard else None
    })


@app.route('/api/speedrun/leaderboard')
def api_speedrun_leaderboard():
    lb = getattr(app, '_speedrun_leaderboard', [])
    return jsonify({'leaderboard': lb[:20]})


# ── Lab Vitals Routes ────────────────────────────────────────────────────────────

@app.route('/vitals')
def vitals():
    return render_template('vitals.html')


@app.route('/api/vitals')
def api_vitals():
    now = datetime.utcnow()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)

    lenses = LensBlank.query.all()

    # Today's transactions
    today_txs = StockTransaction.query.filter(StockTransaction.created_at >= today).all()
    units_in = sum(t.delta for t in today_txs if t.delta > 0)
    units_out = abs(sum(t.delta for t in today_txs if t.delta < 0))

    # Jobs
    jobs_today = RxJob.query.filter(RxJob.created_at >= today).count()
    jobs_complete = RxJob.query.filter(RxJob.updated_at >= today, RxJob.status == 'complete').count()
    rush_active = RxJob.query.filter_by(status='pending', priority='rush').count()

    # Inventory health
    total_lenses = len(lenses)
    zero_count = sum(1 for l in lenses if l.quantity == 0)
    low_count = sum(1 for l in lenses if l.is_low_stock)
    avg_health = sum(l.health_score for l in lenses) / max(total_lenses, 1)
    total_units = sum(l.quantity for l in lenses)

    # Waste today
    waste_today = WasteRecord.query.filter(WasteRecord.created_at >= today).count()

    return jsonify({
        'timestamp': now.isoformat(),
        'heartbeat': (now.second % 2 == 0),
        'inventory': {
            'total_skus': total_lenses,
            'total_units': total_units,
            'zero_stock': zero_count,
            'low_stock': low_count,
            'avg_health': round(avg_health, 1)
        },
        'throughput': {
            'units_in_today': units_in,
            'units_out_today': units_out,
            'net_flow': units_in - units_out,
            'transactions_today': len(today_txs)
        },
        'jobs': {
            'created_today': jobs_today,
            'completed_today': jobs_complete,
            'rush_active': rush_active
        },
        'quality': {
            'waste_today': waste_today
        }
    })


# ── Rx Pattern Analyzer ────────────────────────────────────────────────────────

def analyze_rx_patterns():
    """
    Analyze Rx job patterns to find:
    - Most common sphere/cylinder/add combinations
    - Which power ranges are most in demand
    - What % of jobs each blank can theoretically cover
    - Suggested inventory composition changes
    """
    cutoff = datetime.utcnow() - timedelta(days=90)
    jobs = RxJob.query.filter(RxJob.created_at >= cutoff).all()

    if not jobs:
        return None

    # Collect all prescriptions (both eyes)
    spheres = []
    cylinders = []
    adds = []

    for job in jobs:
        for sph, cyl, add in [
            (job.od_sphere, job.od_cylinder, job.od_add),
            (job.os_sphere, job.os_cylinder, job.os_add)
        ]:
            if sph is not None:
                spheres.append(round(sph * 4) / 4)  # quantize to 0.25 steps
            if cyl is not None and cyl != 0:
                cylinders.append(round(abs(cyl) * 4) / 4)
            if add is not None and add != 0:
                adds.append(round(add * 4) / 4)

    # Count frequencies
    sph_freq = {}
    for s in spheres:
        sph_freq[s] = sph_freq.get(s, 0) + 1

    cyl_freq = {}
    for c in cylinders:
        cyl_freq[c] = cyl_freq.get(c, 0) + 1

    # Power ranges: bucket into -10/-6/-3/0/+3/+6 ranges
    power_buckets = {
        'high_minus': len([s for s in spheres if s <= -6]),
        'mid_minus': len([s for s in spheres if -6 < s <= -3]),
        'low_minus': len([s for s in spheres if -3 < s < 0]),
        'plano': len([s for s in spheres if s == 0]),
        'low_plus': len([s for s in spheres if 0 < s <= 3]),
        'high_plus': len([s for s in spheres if s > 3])
    }

    total_eyes = len(spheres)

    # Calculate blank coverage for each lens
    lenses = LensBlank.query.all()
    coverage = []
    for lens in lenses:
        covered = sum(1 for s in spheres
                      if lens.power_min is not None and lens.power_max is not None
                      and lens.power_min <= s <= lens.power_max)

        if covered > 0:
            coverage.append({
                'id': lens.id,
                'material': lens.material,
                'drawer': lens.drawer_location,
                'power_min': lens.power_min,
                'power_max': lens.power_max,
                'prescriptions_covered': covered,
                'coverage_pct': round(covered / max(total_eyes, 1) * 100, 1),
                'quantity': lens.quantity
            })

    coverage.sort(key=lambda x: -x['coverage_pct'])

    # Most common sphere values
    top_spheres = sorted(sph_freq.items(), key=lambda x: -x[1])[:10]
    top_cylinders = sorted(cyl_freq.items(), key=lambda x: -x[1])[:5]

    # Gap analysis: are there power ranges with high demand but no/low stock coverage?
    covered_ranges = set()
    for lens in lenses:
        if lens.power_min is not None and lens.power_max is not None:
            for s_val, count in top_spheres[:5]:
                if lens.power_min <= s_val <= lens.power_max:
                    covered_ranges.add(s_val)

    uncovered_demand = [(s, c) for s, c in top_spheres if s not in covered_ranges]

    return {
        'total_jobs_analyzed': len(jobs),
        'total_prescriptions': total_eyes,
        'power_distribution': power_buckets,
        'top_sphere_powers': [{'power': s, 'count': c, 'pct': round(c / max(total_eyes, 1) * 100, 1)} for s, c in top_spheres],
        'top_cylinders': [{'cylinder': c, 'count': cnt} for c, cnt in top_cylinders],
        'blank_coverage': coverage[:15],
        'uncovered_demand': [{'power': s, 'count': c} for s, c in uncovered_demand[:5]],
        'date_range': f"Last 90 days ({cutoff.strftime('%b %d')} \u2014 today)"
    }


@app.route('/rx-analyzer')
def rx_analyzer():
    return render_template('rx_analyzer.html')


@app.route('/api/rx-analyzer')
def api_rx_analyzer():
    data = analyze_rx_patterns()
    if not data:
        return jsonify({'error': 'No job data available'}), 404
    return jsonify(data)


# ── Cost Impact Dashboard ───────────────────────────────────────────────────────

@app.route('/cost-impact')
def cost_impact():
    return render_template('cost_impact.html')


@app.route('/api/cost-impact')
def api_cost_impact():
    now = datetime.utcnow()
    thirty_ago = now - timedelta(days=30)

    # Waste costs (estimate per blank depending on material)
    material_costs = {
        'CR-39': 8.00, 'Polycarbonate': 12.00, 'Trivex': 22.00,
        'Hi-Index 1.60': 18.00, 'Hi-Index 1.67': 25.00, 'Hi-Index 1.74': 45.00
    }

    waste_records = WasteRecord.query.filter(WasteRecord.created_at >= thirty_ago).all()
    total_waste_cost = 0
    waste_by_reason = {}
    for w in waste_records:
        lens = db.session.get(LensBlank, w.lens_id)
        cost = material_costs.get(lens.material if lens else 'CR-39', 10.00)
        total_waste_cost += cost
        waste_by_reason[w.reason] = waste_by_reason.get(w.reason, 0) + cost

    # Stockout opportunity cost (each stockout = delayed job = ~$150 revenue)
    zero_lenses = LensBlank.query.filter(LensBlank.quantity == 0).all()
    potential_stockout_jobs = len(zero_lenses) * 2  # assume 2 jobs affected per stockout
    stockout_opportunity_cost = potential_stockout_jobs * 150

    # Overstocking cost (capital tied up in excess inventory)
    all_lenses = LensBlank.query.all()
    overstock_units = sum(max(0, l.quantity - l.reorder_point * 3) for l in all_lenses)
    avg_unit_cost = sum(material_costs.get(l.material, 10) for l in all_lenses) / max(len(all_lenses), 1)
    overstock_cost = overstock_units * avg_unit_cost * 0.2  # 20% holding cost

    # Rush job premium (rush jobs cost extra $50 in expediting)
    rush_jobs_30 = RxJob.query.filter(
        RxJob.created_at >= thirty_ago,
        RxJob.priority == 'rush'
    ).count()
    rush_premium_cost = rush_jobs_30 * 50

    # Job throughput value
    completed_jobs_30 = RxJob.query.filter(
        RxJob.updated_at >= thirty_ago,
        RxJob.status == 'complete'
    ).count()
    estimated_revenue = completed_jobs_30 * 150

    # Total inventory value
    total_inventory_value = sum(
        l.quantity * material_costs.get(l.material, 10) for l in all_lenses
    )

    return jsonify({
        'period': 'Last 30 Days',
        'waste': {
            'cost': round(total_waste_cost, 2),
            'count': len(waste_records),
            'by_reason': {k: round(v, 2) for k, v in waste_by_reason.items()}
        },
        'stockout': {
            'zero_skus': len(zero_lenses),
            'opportunity_cost': stockout_opportunity_cost,
            'jobs_at_risk': potential_stockout_jobs
        },
        'overstock': {
            'excess_units': overstock_units,
            'holding_cost': round(overstock_cost, 2)
        },
        'rush_jobs': {
            'count': rush_jobs_30,
            'premium_cost': rush_premium_cost
        },
        'revenue': {
            'completed_jobs': completed_jobs_30,
            'estimated': estimated_revenue
        },
        'inventory_value': round(total_inventory_value, 2),
        'total_friction_cost': round(total_waste_cost + overstock_cost + rush_premium_cost, 2)
    })


# ── Autopilot ────────────────────────────────────────────────────────────────

# Global autopilot state (in-memory; resets on server restart)
_autopilot_enabled = False
_autopilot_log = []


@app.route('/api/autopilot/status')
def api_autopilot_status():
    global _autopilot_enabled, _autopilot_log
    return jsonify({
        'enabled': _autopilot_enabled,
        'log': _autopilot_log[-20:],  # last 20 actions
        'log_count': len(_autopilot_log)
    })


@app.route('/api/autopilot/toggle', methods=['POST'])
def api_autopilot_toggle():
    global _autopilot_enabled
    _autopilot_enabled = not _autopilot_enabled
    action = 'enabled' if _autopilot_enabled else 'disabled'
    _autopilot_log.append({
        'time': datetime.utcnow().isoformat(),
        'action': f'Autopilot {action} by operator',
        'type': 'system',
        'icon': '🤖'
    })
    return jsonify({'enabled': _autopilot_enabled})


@app.route('/api/autopilot/run', methods=['POST'])
def api_autopilot_run():
    """Execute one autopilot cycle — check inventory and take automated actions."""
    global _autopilot_enabled, _autopilot_log

    if not _autopilot_enabled:
        return jsonify({'error': 'Autopilot is not enabled'}), 400

    actions_taken = []
    lenses = LensBlank.query.all()

    for lens in lenses:
        # Action 1: Auto-create PO for critical items (qty = 0)
        if lens.quantity == 0:
            existing_po_item = POItem.query.join(PurchaseOrder).filter(
                POItem.lens_id == lens.id,
                PurchaseOrder.status.in_(['draft', 'ordered'])
            ).first()

            if not existing_po_item:
                if lens.supplier_id is None:
                    action = {
                        'time': datetime.utcnow().isoformat(),
                        'action': f'Could not auto-create PO for {lens.material} ({lens.drawer_location}) — no supplier assigned. Please assign a supplier.',
                        'type': 'po_skipped',
                        'icon': '⚠️',
                        'lens_id': lens.id,
                    }
                    actions_taken.append(action)
                    _autopilot_log.append(action)
                else:
                    po_number = f"AUTO-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}-{lens.id}"
                    po = PurchaseOrder(
                        po_number=po_number,
                        supplier_id=lens.supplier_id,
                        status='draft',
                        notes=f'Auto-created by Autopilot — {lens.material} {lens.drawer_location} is out of stock'
                    )
                    db.session.add(po)
                    db.session.flush()

                    order_qty = lens.reorder_point * 3
                    item = POItem(
                        po_id=po.id,
                        lens_id=lens.id,
                        quantity_ordered=order_qty,
                        quantity_received=0
                    )
                    db.session.add(item)

                    action = {
                        'time': datetime.utcnow().isoformat(),
                        'action': f'Created emergency PO {po_number} for {lens.material} ({lens.drawer_location}) — {order_qty} units',
                        'type': 'po_created',
                        'icon': '📦',
                        'lens_id': lens.id,
                        'po_id': po.id
                    }
                    actions_taken.append(action)
                    _autopilot_log.append(action)

        # Action 2: Auto-adjust reorder point based on usage velocity
        cutoff = datetime.utcnow() - timedelta(days=30)
        txs = StockTransaction.query.filter(
            StockTransaction.lens_id == lens.id,
            StockTransaction.created_at >= cutoff,
            StockTransaction.delta < 0
        ).all()

        if txs:
            avg_daily = abs(sum(t.delta for t in txs)) / 30.0
            suggested_reorder = max(5, round(avg_daily * 7))  # 7-day buffer

            if abs(suggested_reorder - lens.reorder_point) >= 3:
                old_rp = lens.reorder_point
                lens.reorder_point = suggested_reorder

                action = {
                    'time': datetime.utcnow().isoformat(),
                    'action': f'Adjusted reorder point for {lens.material} ({lens.drawer_location}): {old_rp} → {suggested_reorder} (usage: {round(avg_daily, 1)}/day)',
                    'type': 'reorder_adjusted',
                    'icon': '⚙️',
                    'lens_id': lens.id
                }
                actions_taken.append(action)
                _autopilot_log.append(action)

    try:
        db.session.commit()
    except Exception:
        db.session.rollback()

    if not actions_taken:
        action = {
            'time': datetime.utcnow().isoformat(),
            'action': 'Autopilot scan complete — no actions needed. Lab looks good! 🎉',
            'type': 'scan',
            'icon': '✅'
        }
        _autopilot_log.append(action)

    return jsonify({
        'actions_taken': len(actions_taken),
        'actions': actions_taken,
        'message': f'{len(actions_taken)} automated actions completed'
    })


@app.route('/autopilot')
def autopilot():
    return render_template('autopilot.html')


# ── Power Hour ────────────────────────────────────────────────────────────────

@app.route('/api/power-hour/status')
def api_power_hour_status():
    """Returns whether a Power Hour is currently active (first 10 min of every hour)."""
    now = datetime.utcnow()
    minute = now.minute
    second = now.second

    is_active = minute < 10

    if is_active:
        remaining_seconds = (10 - minute) * 60 - second
        return jsonify({
            'active': True,
            'remaining_seconds': remaining_seconds,
            'multiplier': 2,
            'message': f'⚡ POWER HOUR! {10 - minute}:{str(60 - second).zfill(2)} remaining — ALL XP DOUBLED!'
        })
    else:
        minutes_until = 60 - minute
        return jsonify({
            'active': False,
            'minutes_until_next': minutes_until,
            'message': f'Next Power Hour in {minutes_until} minutes'
        })


# ── Neuro-Optimizer ───────────────────────────────────────────────────────────

def analyze_ergonomic_efficiency():
    """
    Analyze drawer placement efficiency:
    - Parse drawer locations (A=row, number=column)
    - Calculate "ergonomic score" for each position (center = best)
    - Compare against actual usage frequency
    - Generate swap recommendations
    """
    import math

    lenses = LensBlank.query.all()
    lens_map = {l.id: l for l in lenses}

    # Calculate access frequency per drawer (last 30 days)
    cutoff = datetime.utcnow() - timedelta(days=30)
    txs = StockTransaction.query.filter(StockTransaction.created_at >= cutoff).all()

    drawer_freq = {}
    for tx in txs:
        lens = lens_map.get(tx.lens_id)
        if lens:
            drawer = lens.drawer_location
            drawer_freq[drawer] = drawer_freq.get(drawer, 0) + abs(tx.delta)

    # Parse drawer grid position (A1 = row 0, col 0; F12 = row 5, col 11)
    def parse_drawer(loc):
        m = re.match(r'^([A-Z]+)(\d+)$', loc.upper())
        if not m:
            return None
        row = sum((ord(c) - ord('A') + 1) * (26**i) for i, c in enumerate(reversed(m.group(1)))) - 1
        col = int(m.group(2)) - 1
        return row, col

    # Get grid dimensions
    all_positions = []
    for lens in lenses:
        pos = parse_drawer(lens.drawer_location)
        if pos:
            all_positions.append(pos)

    if not all_positions:
        return None

    max_row = max(p[0] for p in all_positions)
    max_col = max(p[1] for p in all_positions)
    center_row = max_row / 2
    center_col = max_col / 2

    # Ergonomic score: 100 = center, 0 = farthest corner
    def ergonomic_score(drawer):
        pos = parse_drawer(drawer)
        if not pos:
            return 50
        row, col = pos
        max_dist = math.sqrt(center_row**2 + center_col**2) if center_row > 0 or center_col > 0 else 1
        dist = math.sqrt((row - center_row)**2 + (col - center_col)**2)
        return round(100 * (1 - dist / max(max_dist, 1)), 1)

    # Build analysis per lens
    analysis = []
    for lens in lenses:
        freq = drawer_freq.get(lens.drawer_location, 0)
        ergo = ergonomic_score(lens.drawer_location)
        efficiency = (freq * ergo) / max(100, 1)  # combined score

        analysis.append({
            'id': lens.id,
            'drawer': lens.drawer_location,
            'material': lens.material,
            'power_min': lens.power_min,
            'power_max': lens.power_max,
            'access_frequency': freq,
            'ergonomic_score': ergo,
            'efficiency_score': round(efficiency, 1),
            'recommendation': 'optimal' if ergo >= 60 and freq >= 5 else
                             'underutilized_prime' if ergo >= 60 and freq < 3 else
                             'misplaced_hotitem' if ergo < 40 and freq >= 10 else
                             'ok'
        })

    # Generate swap recommendations
    misplaced = [a for a in analysis if a['recommendation'] == 'misplaced_hotitem']
    underutilized = [a for a in analysis if a['recommendation'] == 'underutilized_prime']

    swaps = []
    for hot in misplaced[:5]:
        if underutilized:
            cold = underutilized.pop(0)
            swaps.append({
                'lens_a': hot['id'],
                'drawer_a': hot['drawer'],
                'lens_b': cold['id'],
                'drawer_b': cold['drawer'],
                'reason': f'{hot["material"]} ({hot["drawer"]}) has {hot["access_frequency"]} accesses but poor ergonomics. Swap with {cold["material"]} ({cold["drawer"]}) which has prime placement but low usage.',
                'efficiency_gain': round(hot['access_frequency'] * (cold['ergonomic_score'] - hot['ergonomic_score']) / 100, 1)
            })

    analysis.sort(key=lambda x: -x['access_frequency'])

    return {
        'total_analyzed': len(analysis),
        'misplaced_count': len(misplaced),
        'swap_recommendations': swaps,
        'top_inefficiencies': [a for a in analysis if a['recommendation'] == 'misplaced_hotitem'],
        'all_analysis': analysis[:20],
        'grid_dimensions': f'{max_row+1} rows x {max_col+1} columns'
    }


@app.route('/neuro-optimizer')
def neuro_optimizer():
    return render_template('neuro_optimizer.html')


@app.route('/api/neuro-optimizer')
def api_neuro_optimizer():
    data = analyze_ergonomic_efficiency()
    if not data:
        return jsonify({'error': 'Insufficient data'}), 404
    return jsonify(data)


@app.route('/api/neuro-optimizer/apply-swap', methods=['POST'])
def api_apply_swap():
    """Execute a recommended drawer swap"""
    data = request.get_json()
    lens_a_id = data.get('lens_a')
    lens_b_id = data.get('lens_b')

    lens_a = db.session.get(LensBlank, lens_a_id)
    lens_b = db.session.get(LensBlank, lens_b_id)

    if not lens_a or not lens_b:
        return jsonify({'error': 'Lens not found'}), 404

    # Swap drawers
    drawer_a = lens_a.drawer_location
    drawer_b = lens_b.drawer_location

    lens_a.drawer_location = drawer_b
    lens_b.drawer_location = drawer_a
    lens_a.last_updated = datetime.utcnow()
    lens_b.last_updated = datetime.utcnow()

    db.session.commit()

    return jsonify({
        'success': True,
        'message': f'Swapped {lens_a.material} ({drawer_a}) with {lens_b.material} ({drawer_b})'
    })


# ── Lens Lottery ──────────────────────────────────────────────────────────────

@app.route('/api/lottery/spin', methods=['POST'])
def api_lottery_spin():
    """Spin the lens lottery — assigns a random lens to verify"""
    import random
    tech_name = session.get('current_technician', 'Unknown')

    # Priority: low stock items first, then unverified
    week_ago = datetime.utcnow() - timedelta(days=7)

    candidates = LensBlank.query.filter(
        LensBlank.quantity > 0
    ).all()

    if not candidates:
        return jsonify({'error': 'No lenses available'}), 404

    # Weighted selection: prefer low stock and unverified
    weights = []
    for l in candidates:
        w = 1.0
        if l.is_low_stock:
            w += 3.0
        if l.last_updated and l.last_updated < week_ago:
            w += 2.0
        weights.append(w)

    chosen = random.choices(candidates, weights=weights, k=1)[0]

    session['lottery_lens_id'] = chosen.id
    session['lottery_tech'] = tech_name

    return jsonify({
        'lens': {
            'id': chosen.id,
            'drawer': chosen.drawer_location,
            'material': chosen.material,
            'power_min': chosen.power_min,
            'power_max': chosen.power_max,
            'expected_qty': chosen.quantity,
            'reorder_point': chosen.reorder_point
        },
        'task': f'Go to drawer {chosen.drawer_location} and verify stock count',
        'reward_xp': 50 if chosen.is_low_stock else 25
    })


@app.route('/api/lottery/verify', methods=['POST'])
def api_lottery_verify():
    """Submit lottery verification result"""
    data = request.get_json()
    actual_qty = data.get('actual_qty')
    lens_id = session.get('lottery_lens_id')
    tech_name = session.get('lottery_tech', 'Unknown')

    if not lens_id:
        return jsonify({'error': 'No active lottery'}), 400

    lens = db.session.get(LensBlank, lens_id)
    if not lens:
        return jsonify({'error': 'Lens not found'}), 404

    expected = lens.quantity
    discrepancy = abs(actual_qty - expected) if actual_qty is not None else 0

    result = {
        'expected': expected,
        'actual': actual_qty,
        'discrepancy': discrepancy,
        'win': discrepancy == 0
    }

    if actual_qty is not None and actual_qty != expected:
        # Update the quantity
        delta = actual_qty - expected
        lens.quantity = actual_qty
        lens.last_updated = datetime.utcnow()

        tx = StockTransaction(
            lens_id=lens.id,
            delta=delta,
            quantity_after=actual_qty,
            transaction_type='adjustment',
            note=f'Lottery verification by {tech_name}: found {actual_qty}, expected {expected}'
        )
        db.session.add(tx)
        db.session.commit()

        result['updated'] = True
        result['message'] = f'Stock discrepancy found and corrected! {expected} to {actual_qty}'
        award_xp(tech_name, 'adjustment')
    else:
        result['updated'] = False
        result['message'] = 'Stock verified — everything matches!'
        award_xp(tech_name, 'receive_stock')

    # Clear lottery session
    session.pop('lottery_lens_id', None)

    xp_reward = 50 if lens.is_low_stock else 25
    result['xp_earned'] = xp_reward

    return jsonify(result)


def sequence_lens_genome():
    """
    Deep cross-lens analysis:
    - Find lens blank "families" (clusters of similar spec lenses)
    - Identify the most versatile blanks (cover widest Rx range)
    - Find redundant pairs (two blanks that cover same Rx range)
    - Detect coverage gaps in the full power matrix
    - Calculate overall portfolio diversity score
    """
    import math

    lenses = LensBlank.query.all()
    if not lenses:
        return None

    # 1. Find lens families (group by material + similar BC)
    families = {}
    for lens in lenses:
        key = f"{lens.material}"
        if key not in families:
            families[key] = []
        families[key].append({
            'id': lens.id,
            'drawer': lens.drawer_location,
            'bc': lens.base_curve or 0,
            'power_min': lens.power_min or 0,
            'power_max': lens.power_max or 0,
            'diameter': lens.diameter or 65,
            'quantity': lens.quantity,
            'coverage_range': abs((lens.power_max or 0) - (lens.power_min or 0))
        })

    family_summary = []
    for material, members in families.items():
        total_coverage = sum(m['coverage_range'] for m in members)
        total_qty = sum(m['quantity'] for m in members)
        power_min = min(m['power_min'] for m in members)
        power_max = max(m['power_max'] for m in members)

        family_summary.append({
            'material': material,
            'count': len(members),
            'total_units': total_qty,
            'power_range': f"{power_min} to {power_max}",
            'total_coverage': round(total_coverage, 1),
            'avg_bc': round(sum(m['bc'] for m in members) / max(len(members), 1), 2),
            'diversity_score': round(min(100, len(set(round(m['bc'], 1) for m in members)) * 12 + total_coverage * 2), 1)
        })

    family_summary.sort(key=lambda x: -x['total_units'])

    # 2. Find most versatile blanks (widest power coverage)
    versatile = sorted([{
        'id': l.id,
        'drawer': l.drawer_location,
        'material': l.material,
        'power_min': l.power_min or 0,
        'power_max': l.power_max or 0,
        'range': abs((l.power_max or 0) - (l.power_min or 0)),
        'bc': l.base_curve or 0,
        'quantity': l.quantity
    } for l in lenses], key=lambda x: -x['range'])[:10]

    # 3. Find redundant pairs (overlapping power ranges, same material)
    redundancies = []
    lens_list = lenses
    for i, la in enumerate(lens_list):
        for lb in lens_list[i + 1:]:
            if la.material != lb.material:
                continue
            # Check overlap
            overlap_min = max(la.power_min or 0, lb.power_min or 0)
            overlap_max = min(la.power_max or 0, lb.power_max or 0)
            overlap = overlap_max - overlap_min

            if overlap > 2.0:  # More than 2D overlap
                redundancies.append({
                    'lens_a': {'id': la.id, 'drawer': la.drawer_location, 'material': la.material, 'range': f"{la.power_min}/{la.power_max}", 'qty': la.quantity},
                    'lens_b': {'id': lb.id, 'drawer': lb.drawer_location, 'material': lb.material, 'range': f"{lb.power_min}/{lb.power_max}", 'qty': lb.quantity},
                    'overlap_diopters': round(overlap, 2),
                    'suggestion': 'Consider consolidating — these blanks serve overlapping Rx ranges'
                })

    redundancies.sort(key=lambda x: -x['overlap_diopters'])
    redundancies = redundancies[:10]

    # 4. Coverage gaps in the power matrix (-20D to +20D in 2D steps)
    coverage_map = {}
    for power_step in range(-20, 22, 2):
        power_val = float(power_step)
        covered_by = []
        for l in lenses:
            if l.power_min is not None and l.power_max is not None:
                if l.power_min <= power_val <= l.power_max and l.quantity > 0:
                    covered_by.append(l.material)
        coverage_map[power_val] = {
            'power': power_val,
            'covered': len(covered_by) > 0,
            'materials': list(set(covered_by)),
            'count': len(covered_by)
        }

    gaps = [v for v in coverage_map.values() if not v['covered']]

    # 5. Portfolio diversity score
    unique_materials = len(families)
    unique_bc_values = len(set(round(l.base_curve or 0, 1) for l in lenses))
    power_range_total = (max(l.power_max or 0 for l in lenses) - min(l.power_min or 0 for l in lenses)) if lenses else 0

    diversity_score = round(min(100,
        unique_materials * 12 +
        unique_bc_values * 6 +
        min(30, power_range_total) +
        min(20, len(lenses) / 2)
    ), 1)

    return {
        'total_skus': len(lenses),
        'families': family_summary,
        'most_versatile': versatile,
        'redundancies': redundancies,
        'coverage_map': list(coverage_map.values()),
        'coverage_gaps': gaps,
        'portfolio': {
            'diversity_score': diversity_score,
            'unique_materials': unique_materials,
            'unique_bc_values': unique_bc_values,
            'power_range_coverage': f"{min(l.power_min or 0 for l in lenses):.2f}D to +{max(l.power_max or 0 for l in lenses):.2f}D",
            'total_skus': len(lenses),
            'total_units': sum(l.quantity for l in lenses)
        }
    }


@app.route('/genome')
def genome():
    return render_template('genome.html')


@app.route('/api/genome')
def api_genome():
    data = sequence_lens_genome()
    if not data:
        return jsonify({'error': 'No lens data'}), 404
    return jsonify(data)


@app.route('/panic-room')
def panic_room():
    """Full-screen emergency mode — activates when inventory goes critical."""
    return render_template('panic_room.html')


@app.route('/report')
def report():
    """Generate a comprehensive lab report (print to PDF from browser)"""
    now = datetime.utcnow()

    # Inventory summary
    lenses = LensBlank.query.all()
    total_skus = len(lenses)
    total_units = sum(l.quantity for l in lenses)
    zero_count = sum(1 for l in lenses if l.quantity == 0)
    low_count = sum(1 for l in lenses if l.is_low_stock)
    avg_health = sum(l.health_score for l in lenses) / max(total_skus, 1)

    # Material breakdown
    material_totals = {}
    for l in lenses:
        material_totals[l.material] = material_totals.get(l.material, {'qty': 0, 'skus': 0})
        material_totals[l.material]['qty'] += l.quantity
        material_totals[l.material]['skus'] += 1

    # Last 30 days activity
    thirty_ago = now - timedelta(days=30)
    txs_30 = StockTransaction.query.filter(StockTransaction.created_at >= thirty_ago).all()
    units_in_30 = sum(t.delta for t in txs_30 if t.delta > 0)
    units_out_30 = abs(sum(t.delta for t in txs_30 if t.delta < 0))

    # Jobs
    jobs_30 = RxJob.query.filter(RxJob.created_at >= thirty_ago).count()
    jobs_complete_30 = RxJob.query.filter(
        RxJob.updated_at >= thirty_ago, RxJob.status == 'complete'
    ).count()
    rush_pending = RxJob.query.filter_by(priority='rush', status='pending').count()

    # Waste
    waste_30 = WasteRecord.query.filter(WasteRecord.created_at >= thirty_ago).count()

    # Top technicians
    technicians = Technician.query.order_by(Technician.xp.desc()).limit(5).all()

    # Critical lenses
    critical_lenses = [l for l in lenses if l.quantity <= l.reorder_point // 2 and l.quantity > 0]
    zero_lenses = [l for l in lenses if l.quantity == 0]

    report_date = now.strftime('%B %d, %Y')
    report_time = now.strftime('%I:%M %p UTC')

    return render_template('report.html',
        report_date=report_date,
        report_time=report_time,
        total_skus=total_skus,
        total_units=total_units,
        zero_count=zero_count,
        low_count=low_count,
        avg_health=round(avg_health, 1),
        material_totals=material_totals,
        units_in_30=units_in_30,
        units_out_30=units_out_30,
        jobs_30=jobs_30,
        jobs_complete_30=jobs_complete_30,
        rush_pending=rush_pending,
        waste_30=waste_30,
        technicians=technicians,
        critical_lenses=critical_lenses,
        zero_lenses=zero_lenses,
        lenses=lenses
    )


if __name__ == "__main__":
    app.run(debug=True)
