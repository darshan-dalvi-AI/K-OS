"""The public privacy policy makes promises. These are the ones code can break.

The old text said the site's database "resets periodically" long after real
companies' data was being kept. A policy nobody checks goes stale silently.
"""
import inspect
import re
from pathlib import Path

import pytest

from app.core.config import Settings
from app.models import Connector
from app.services import connectors

PUBLIC = Path(__file__).resolve().parents[2] / "frontend" / "public"
pytestmark = pytest.mark.skipif(not PUBLIC.is_dir(), reason="frontend not checked out")


def _text(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", (PUBLIC / name).read_text(encoding="utf-8")))


def test_how_long_things_are_kept():
    page = _text("privacy.html")
    assert "newest seven are kept" in page and Settings.model_fields["BACKUP_KEEP"].default == 7
    assert "Backups are made daily" in page and Settings.model_fields["BACKUP_INTERVAL_HOURS"].default == 24
    assert "about two hours" in page and Settings.model_fields["DEMO_TTL_MINUTES"].default == 120


def test_what_is_read_from_google():
    page = _text("privacy.html")
    for fetch in (connectors._fetch_google_drive, connectors._fetch_gmail):
        assert inspect.signature(fetch).parameters["limit"].default == 15
    assert page.count("up to 15") == 2
    assert '"format": "metadata"' in inspect.getsource(connectors._fetch_gmail), "the policy says previews, not whole emails"
    assert "does not store the access key" in page
    assert not [c.name for c in Connector.__table__.columns if "token" in c.name or "secret" in c.name]
    assert "Limited Use" in page


def test_the_site_links_to_both_pages_and_they_need_no_script():
    landing = (PUBLIC.parent / "src" / "os" / "LandingPage.tsx").read_text(encoding="utf-8")
    for name in ("privacy.html", "terms.html"):
        assert f'href="/{name}"' in landing
        assert "<script" not in (PUBLIC / name).read_text(encoding="utf-8")
        assert f'href="/{name}"' in (PUBLIC.parent / "index.html").read_text(encoding="utf-8"), "readable without JavaScript"
    assert "resets periodically" not in landing


def test_google_can_confirm_who_owns_the_site():
    """Google re-checks this file. Without it the sign-in page stops saying K-OS."""
    from app.core.headers import CSP

    proof = list(PUBLIC.glob("google*.html"))
    assert proof and all(f.read_text().strip() == f"google-site-verification: {f.name}" for f in proof)
    assert "https://accounts.google.com/gsi/style" in CSP.split("style-src")[1].split(";")[0]
