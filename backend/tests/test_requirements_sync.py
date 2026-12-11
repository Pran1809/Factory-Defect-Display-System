"""The root requirements.txt (read by Vercel, which cannot follow "-r" includes) must list exactly the same
packages, versions and extras as backend/requirements.txt (used on this PC)."""
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[2]


def parse(path: Path) -> dict:
    found = {}
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.split(" #")[0].strip()
        if not line or line.startswith("#"):
            continue
        assert not line.startswith("-"), f"{path.name}:{n}: options and includes are not allowed here: {line}"
        req = Requirement(line)
        key = canonicalize_name(req.name)
        assert key not in found, f"{path.name}:{n}: {req.name} is listed twice"
        found[key] = (str(req.specifier), tuple(sorted(req.extras)), str(req.marker or ""))
    return found


def test_root_requirements_match_backend_requirements():
    root, backend = parse(ROOT / "requirements.txt"), parse(ROOT / "backend" / "requirements.txt")
    assert root, "requirements.txt is empty"
    assert root == backend, {k: (root.get(k), backend.get(k)) for k in set(root) | set(backend)
                             if root.get(k) != backend.get(k)}
