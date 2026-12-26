"""A deploy must be visible at once, also through the short Cloudflare address.

/sw.js is how an installed app learns there is a new version. It was sent
without a caching rule, so Cloudflare kept its own copy for up to two hours.
"""
import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]

CHECK = """
from fastapi.testclient import TestClient
from app.main import app
c = TestClient(app)
for path in ("/", "/sw.js", "/manifest.webmanifest", "/k-os-icon.svg", "/privacy.html"):
    r = c.get(path)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache", (path, r.status_code, r.headers.get("cache-control"))
r = c.get("/assets/app-abc123.js")
assert "immutable" in r.headers["cache-control"]
"""


def test_only_files_whose_name_changes_are_kept(tmp_path):
    (tmp_path / "assets").mkdir()
    for name in ("index.html", "sw.js", "manifest.webmanifest", "k-os-icon.svg", "privacy.html", "assets/app-abc123.js"):
        (tmp_path / name).write_text("x")
    env = {**os.environ, "FRONTEND_DIST": str(tmp_path), "DATABASE_URL": f"sqlite:///{tmp_path}/t.db"}
    r = subprocess.run([sys.executable, "-c", CHECK], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-800:]
