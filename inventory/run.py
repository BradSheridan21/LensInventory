"""Initialize the database, optionally seed it, then start the Flask dev server."""
import sys
from app import app
from models import db


def init_db():
    with app.app_context():
        db.create_all()
        print("Database tables created.")


def seed_db():
    from seed_data import seed
    seed()


if __name__ == "__main__":
    init_db()

    if "--seed" in sys.argv or "--no-seed" not in sys.argv:
        seed_db()

    print("\nStarting Flask development server…")
    print("  http://127.0.0.1:5000/\n")
    app.run(debug=True, host="0.0.0.0", port=5000)
