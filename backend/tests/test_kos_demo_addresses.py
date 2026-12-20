"""The published demo sign-ins use the product's name.

The README and start scripts showed admin@eaios.dev - the project's old
name. They now show admin@k-os.dev, which must sign in exactly as the
original address does (locally: the seeded account; publicly: a sandbox).
"""
from fastapi.testclient import TestClient

from app.main import app
from app.services import demo


def test_kos_address_signs_in_as_the_original_account():
    with TestClient(app) as c:
        old = c.post("/api/auth/login", json={"email": "admin@eaios.dev", "password": "admin12345"})
        new = c.post("/api/auth/login", json={"email": "admin@k-os.dev", "password": "admin12345"})
    assert old.status_code == 200, old.text
    assert new.status_code == 200, new.text
    assert new.json()["user"]["id"] == old.json()["user"]["id"]


def test_kos_addresses_open_a_sandbox_like_the_old_ones(monkeypatch):
    monkeypatch.setattr(demo.settings, "DEMO_SANDBOX", True)
    for addr in ("admin@k-os.dev", "manager@k-os.dev", "employee@k-os.dev", "hr@k-os.dev"):
        assert demo.is_demo_login(addr)
    assert demo._persona("hr@k-os.dev")[0] == "hr"
