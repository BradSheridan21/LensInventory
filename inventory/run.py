"""Initialize the database, optionally seed it, then start the Flask dev server."""
import sys
from app import app, socketio, seed_initial_notifications
from models import db


def init_db():
    with app.app_context():
        db.create_all()
        print("Database tables created.")

        from sqlalchemy import text, inspect
        inspector = inspect(db.engine)

        # ── lens_blanks migrations ────────────────────────────────────────────
        lb_cols = [col['name'] for col in inspector.get_columns('lens_blanks')]

        if 'reorder_point' not in lb_cols:
            db.session.execute(text('ALTER TABLE lens_blanks ADD COLUMN reorder_point INTEGER NOT NULL DEFAULT 5'))
            db.session.commit()
            print("Migrated: added reorder_point column to lens_blanks.")

        if 'last_updated' not in lb_cols:
            db.session.execute(text('ALTER TABLE lens_blanks ADD COLUMN last_updated DATETIME'))
            db.session.commit()
            print("Migrated: added last_updated column to lens_blanks.")

        if 'cyl_power' not in lb_cols:
            db.session.execute(text('ALTER TABLE lens_blanks ADD COLUMN cyl_power FLOAT'))
            db.session.commit()
            print("Migrated: added cyl_power column to lens_blanks.")

        if 'add_power' not in lb_cols:
            db.session.execute(text('ALTER TABLE lens_blanks ADD COLUMN add_power FLOAT'))
            db.session.commit()
            print("Migrated: added add_power column to lens_blanks.")

        if 'lens_type' not in lb_cols:
            db.session.execute(text("ALTER TABLE lens_blanks ADD COLUMN lens_type VARCHAR(20) DEFAULT 'single_vision'"))
            db.session.commit()
            print("Migrated: added lens_type column to lens_blanks.")

        if 'coating' not in lb_cols:
            db.session.execute(text('ALTER TABLE lens_blanks ADD COLUMN coating VARCHAR(50)'))
            db.session.commit()
            print("Migrated: added coating column to lens_blanks.")

        if 'tint' not in lb_cols:
            db.session.execute(text('ALTER TABLE lens_blanks ADD COLUMN tint VARCHAR(30)'))
            db.session.commit()
            print("Migrated: added tint column to lens_blanks.")

        # ── rx_jobs table ─────────────────────────────────────────────────────
        existing_tables = inspector.get_table_names()
        if 'rx_jobs' not in existing_tables:
            # Table was created above by db.create_all(); just confirm
            print("rx_jobs table ready.")
        else:
            # Check for any missing columns on existing rx_jobs tables
            rj_cols = [col['name'] for col in inspector.get_columns('rx_jobs')]
            for col_def in [
                ('patient_name',  'VARCHAR(100)'),
                ('patient_ref',   'VARCHAR(50)'),
                ('od_sphere',     'FLOAT'),
                ('od_cylinder',   'FLOAT'),
                ('od_axis',       'INTEGER'),
                ('od_add',        'FLOAT'),
                ('os_sphere',     'FLOAT'),
                ('os_cylinder',   'FLOAT'),
                ('os_axis',       'INTEGER'),
                ('os_add',        'FLOAT'),
                ('frame_pd',      'FLOAT'),
                ('frame_size',    'VARCHAR(20)'),
                ('status',        "VARCHAR(20) DEFAULT 'pending'"),
                ('priority',      "VARCHAR(10) DEFAULT 'normal'"),
                ('od_blank_id',   'INTEGER'),
                ('os_blank_id',   'INTEGER'),
                ('notes',         'TEXT'),
                ('updated_at',    'DATETIME'),
                ('completed_at',  'DATETIME'),
            ]:
                col_name, col_type = col_def
                if col_name not in rj_cols:
                    try:
                        db.session.execute(
                            text(f'ALTER TABLE rx_jobs ADD COLUMN {col_name} {col_type}')
                        )
                        db.session.commit()
                        print(f"Migrated: added {col_name} column to rx_jobs.")
                    except Exception:
                        db.session.rollback()

        # ── shift_logs / shift_entries tables (new — db.create_all handles creation) ──
        if 'shift_logs' not in existing_tables:
            print("shift_logs table created by db.create_all().")
        if 'shift_entries' not in existing_tables:
            print("shift_entries table created by db.create_all().")

        # ── waste_records table (db.create_all handles creation) ──────────────
        if 'waste_records' not in existing_tables:
            print("waste_records table created by db.create_all().")

        # ── notifications table (db.create_all handles creation) ──────────────
        if 'notifications' not in existing_tables:
            print("notifications table created by db.create_all().")

        # ── procurement tables (db.create_all handles creation) ───────────────
        for tbl in ('suppliers', 'purchase_orders', 'po_items'):
            if tbl not in existing_tables:
                print(f"{tbl} table created by db.create_all().")

        # ── gamification tables (db.create_all handles creation) ──────────────
        for tbl in ('technicians', 'achievements'):
            if tbl not in existing_tables:
                print(f"{tbl} table created by db.create_all().")

        # ── lens_blanks.supplier_id (new FK column) ───────────────────────────
        # Re-inspect after create_all in case column was just added
        lb_cols_now = [col['name'] for col in inspector.get_columns('lens_blanks')]
        if 'supplier_id' not in lb_cols_now:
            try:
                db.session.execute(text('ALTER TABLE lens_blanks ADD COLUMN supplier_id INTEGER REFERENCES suppliers(id)'))
                db.session.commit()
                print("Migrated: added supplier_id column to lens_blanks.")
            except Exception as exc:
                db.session.rollback()
                print(f"Note: could not add supplier_id to lens_blanks: {exc}")

        # Seed initial notifications for any currently low/out-of-stock items
        seed_initial_notifications()
        print("Notification seed check complete.")


def seed_db():
    from seed_data import seed
    seed()


if __name__ == "__main__":
    init_db()

    if "--seed" in sys.argv or "--no-seed" not in sys.argv:
        seed_db()

    print("\nStarting Flask-SocketIO development server…")
    print("  http://127.0.0.1:5000/\n")
    socketio.run(app, debug=True, host="0.0.0.0", port=5000, allow_unsafe_werkzeug=True)
