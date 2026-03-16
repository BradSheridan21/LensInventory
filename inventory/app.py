import os
from flask import Flask, render_template, request, redirect, url_for, flash, jsonify
from models import db, LensBlank
from datetime import datetime

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-secret-lens-2024")
app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get(
    "DATABASE_URL", "sqlite:///lens_inventory.db"
)
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db.init_app(app)

LOW_STOCK_THRESHOLD = 5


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
    low_stock_count = LensBlank.query.filter(LensBlank.quantity <= LOW_STOCK_THRESHOLD).count()

    return render_template(
        "index.html",
        lenses=lenses,
        materials=[m[0] for m in materials],
        material_filter=material_filter,
        sort_by=sort_by,
        total_lenses=total_lenses,
        total_units=total_units,
        low_stock_count=low_stock_count,
    )


# ── Add lens ───────────────────────────────────────────────────────────────────

@app.route("/add", methods=["GET", "POST"])
def add_lens():
    if request.method == "POST":
        try:
            lens = LensBlank(
                material=request.form["material"].strip(),
                base_curve=float(request.form["base_curve"]),
                diameter=float(request.form["diameter"]),
                power_min=float(request.form["power_min"]),
                power_max=float(request.form["power_max"]),
                drawer_location=request.form["drawer_location"].strip().upper(),
                quantity=int(request.form["quantity"]),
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
            lens.material = request.form["material"].strip()
            lens.base_curve = float(request.form["base_curve"])
            lens.diameter = float(request.form["diameter"])
            lens.power_min = float(request.form["power_min"])
            lens.power_max = float(request.form["power_max"])
            lens.drawer_location = request.form["drawer_location"].strip().upper()
            lens.quantity = int(request.form["quantity"])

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
    lens.quantity = max(0, lens.quantity + delta)
    db.session.commit()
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
        .filter(LensBlank.quantity <= LOW_STOCK_THRESHOLD)
        .order_by(LensBlank.quantity, LensBlank.drawer_location)
        .all()
    )
    return render_template("low_stock.html", lenses=lenses, threshold=LOW_STOCK_THRESHOLD)


# ── JSON API ───────────────────────────────────────────────────────────────────

@app.route("/api/lenses")
def api_lenses():
    lenses = LensBlank.query.order_by(LensBlank.drawer_location).all()
    return jsonify([l.to_dict() for l in lenses])


@app.route("/api/lenses/<int:lens_id>")
def api_lens(lens_id):
    lens = LensBlank.query.get_or_404(lens_id)
    return jsonify(lens.to_dict())


if __name__ == "__main__":
    app.run(debug=True)
