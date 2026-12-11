"""Reset the administrator account to the default login.

Usage (run by RESET-ADMIN-PASSWORD.bat with the project's Python):
  python scripts/reset_admin.py   -> admin / admin123; a new password must be set at the next sign-in

Only the administrator row is changed. Complaints, photos and translations are not touched.
Open sessions of that administrator are signed out.
"""
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import func, select  # noqa: E402

from app.db import SessionLocal  # noqa: E402
from app.models import Administrator  # noqa: E402
from app.security import find_admin, hash_password, verify_password  # noqa: E402

USERNAME, PASSWORD = "admin", "admin123"


def main() -> int:
    with SessionLocal() as db:
        admin = find_admin(db, USERNAME)  # any capitalisation, so no second 'Admin' account is ever created
        action = "reset"
        if admin is None:
            admin = Administrator(username=USERNAME, password_hash="", token_version=1)
            db.add(admin)
            action = "created"
        admin.password_hash = hash_password(PASSWORD)
        admin.must_change_password = True  # admin123 is public knowledge: never leave it in use
        admin.is_active = True
        admin.token_version = (admin.token_version or 0) + 1  # signs out existing sessions
        db.commit()
        db.refresh(admin)
        ok = verify_password(PASSWORD, admin.password_hash)
        others = db.execute(select(Administrator.username).where(func.lower(Administrator.username) != USERNAME.lower())).scalars().all()

    msg = (f"{datetime.now():%Y-%m-%d %H:%M:%S} administrator '{USERNAME}' {action}; "
           f"password check {'OK' if ok else 'FAILED'}; forced change at next sign-in: yes")
    print(msg)
    if others:
        print(f"Other administrator accounts (unchanged): {', '.join(others)}")
    (ROOT / "logs").mkdir(exist_ok=True)
    with open(ROOT / "logs" / "reset-admin.log", "a", encoding="utf-8") as f:
        f.write(msg + "\n")
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001
        msg = f"{datetime.now():%Y-%m-%d %H:%M:%S} reset FAILED: {type(e).__name__}: {e}"
        print(msg)
        (ROOT / "logs").mkdir(exist_ok=True)
        with open(ROOT / "logs" / "reset-admin.log", "a", encoding="utf-8") as f:
            f.write(msg + "\n")
        sys.exit(1)
