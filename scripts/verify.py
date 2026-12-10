"""Checks the RUNNING server from the outside (real HTTP, real WebSocket, real database).

Usage: python scripts/verify.py [base_url]     (default http://127.0.0.1:8000)
Writes logs/verify-report.txt and exits 0 only if every check passed.
"""
import asyncio
import json
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
results = []


def check(name, ok, detail=""):
    results.append((ok, name, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" - {detail}" if detail else ""))


def get(path, **headers):
    req = urllib.request.Request(BASE + path, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read(), r.headers, r.geturl()
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers, path
    except (urllib.error.URLError, OSError) as e:  # server not reachable: report, don't crash
        return 0, str(e).encode(), {}, path


def main():
    print(f"Checking {BASE}")
    s, body, _, _ = get("/api/health")
    check("Backend responds and database connection works (/api/health)", s == 200 and b'"ok"' in body, f"HTTP {s}")

    s, body, _, _ = get("/admin")
    html = body.decode("utf-8", "replace")
    check("Admin page served (/admin)", s == 200 and 'id="root"' in html, f"HTTP {s}")
    assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', html)
    bad = [a for a in assets if get(a)[0] != 200]
    check("React frontend files load (JS + CSS)", bool(assets) and not bad, f"{len(assets)} files" + (f", missing {bad}" if bad else ""))

    s, body, _, _ = get("/display")
    check("TV display page served (/display)", s == 200 and 'id="root"' in body.decode("utf-8", "replace"), f"HTTP {s}")

    s, body, _, _ = get("/user")
    check("Public user dashboard served without login (/user)", s == 200 and 'id="root"' in body.decode("utf-8", "replace"), f"HTTP {s}")

    s, body, _, url = get("/docs")
    check("API documentation (/docs -> /api/docs)", s == 200 and b"swagger" in body.lower(), f"HTTP {s}")

    s, body, _, _ = get("/api/openapi.json")
    try:
        paths = len(json.loads(body)["paths"])
    except Exception:  # noqa: BLE001
        paths = 0
    check("OpenAPI schema", s == 200 and paths > 10, f"{paths} endpoints")

    s, body, _, _ = get("/api/public/display")
    try:
        feed = json.loads(body)
        n = len(feed["complaints"])
        check("TV data feed (/api/public/display)", s == 200 and "version" in feed, f"{n} published complaint(s)")
    except Exception as e:  # noqa: BLE001
        check("TV data feed (/api/public/display)", False, str(e))

    s, body, _, _ = get("/api/admin/stats", **{"X-Requested-With": "XMLHttpRequest"})
    check("Admin API is protected without login", s == 401, f"HTTP {s}")

    try:
        import websockets

        async def ws_check():
            uri = BASE.replace("http", "ws", 1) + "/ws/display"
            async with websockets.connect(uri, open_timeout=10) as ws:
                return json.loads(await asyncio.wait_for(ws.recv(), 10)).get("type")
        t = asyncio.run(ws_check())
        check("Live updates WebSocket (/ws/display)", t == "hello", f"first message: {t}")
    except Exception as e:  # noqa: BLE001
        check("Live updates WebSocket (/ws/display)", False, f"{type(e).__name__}: {e}")

    failed = [r for r in results if not r[0]]
    lines = [f"Verification of {BASE} at {datetime.now():%Y-%m-%d %H:%M:%S}", ""]
    lines += [f"[{'PASS' if ok else 'FAIL'}] {n}" + (f" - {d}" if d else "") for ok, n, d in results]
    lines += ["", f"{len(results) - len(failed)} of {len(results)} checks passed"]
    (ROOT / "logs").mkdir(exist_ok=True)
    (ROOT / "logs" / "verify-report.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"  {len(results) - len(failed)} of {len(results)} checks passed")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
