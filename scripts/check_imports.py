"""Imports every package the backend needs, one by one, and reports exactly which one fails.

Run with the virtual environment's Python. Prints one line per package; exit 0 only if all import.
(Kept as a file so PowerShell never has to pass Python code with quotes on the command line.)
"""
import importlib
import sys
import traceback
from importlib import metadata

# (import name, pip distribution name)
PACKAGES = [
    ("fastapi", "fastapi"), ("starlette", "starlette"), ("uvicorn", "uvicorn"), ("sqlalchemy", "SQLAlchemy"),
    ("alembic", "alembic"), ("pymysql", "PyMySQL"), ("pg8000", "pg8000"), ("cryptography", "cryptography"), ("bcrypt", "bcrypt"),
    ("jwt", "PyJWT"), ("multipart", "python-multipart"), ("pydantic", "pydantic"),
    ("pydantic_settings", "pydantic-settings"), ("anthropic", "anthropic"), ("PIL", "Pillow"),
    ("websockets", "websockets"), ("pytest", "pytest"), ("httpx", "httpx"),
]

print(f"Python {sys.version.split()[0]} at {sys.executable}")
failed = []
for module, dist in PACKAGES:
    try:
        version = metadata.version(dist)
    except metadata.PackageNotFoundError:
        version = "not installed"
    try:
        importlib.import_module(module)
        print(f"  ok    {module:<18} {version}")
    except Exception as e:  # noqa: BLE001
        failed.append(module)
        print(f"  FAIL  {module:<18} {version}: {type(e).__name__}: {e}")
        traceback.print_exc(limit=3, file=sys.stdout)

# The application itself must import too (catches version incompatibilities, not just missing packages).
if not failed:
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent / "backend"))
    try:
        import app.main  # noqa: F401
        print("  ok    app.main (backend application imports)")
    except Exception as e:  # noqa: BLE001
        failed.append("app.main")
        print(f"  FAIL  app.main: {type(e).__name__}: {e}")
        traceback.print_exc(limit=6, file=sys.stdout)

print("ALL IMPORTS OK" if not failed else "FAILED: " + ", ".join(failed))
sys.exit(0 if not failed else 1)
