"""The site must fit inside the hours the free plan gives it.

On 24 December 2026 Render suspended every free service in the workspace until
the 1st: 750 shared instance hours a month, and a keep-alive that held this one
awake around the clock. The uptime job then reported the suspension again and
again, by email, though nobody could act on it.
"""
import importlib.util
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.core.config import Settings, settings
from app.services import keepalive

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "keepalive.yml"
SCRIPT = ROOT / ".github" / "scripts" / "uptime_check.py"


def ist(hour, minute=0):
    return datetime(2027, 1, 5, hour, minute, tzinfo=timezone(timedelta(hours=5, minutes=30)))


@pytest.fixture(autouse=True)
def _window(monkeypatch):
    monkeypatch.setattr(settings, "KEEPALIVE_HOURS", "08:00-24:00")
    monkeypatch.setattr(settings, "KEEPALIVE_TIMEZONE", "Asia/Kolkata")
    monkeypatch.setattr(settings, "KEEPALIVE_URL", "https://k-os.onrender.com/api/health")
    monkeypatch.setattr(settings, "KEEPALIVE_INTERVAL_MINUTES", 10)
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)


# ── the app ──────────────────────────────────────────────────────────────

def test_the_default_window_leaves_room_in_the_budget(monkeypatch):
    monkeypatch.setattr(settings, "KEEPALIVE_HOURS", Settings.model_fields["KEEPALIVE_HOURS"].default)
    assert keepalive.hours_per_month() <= 520, (
        "750 hours are shared by every free service in the workspace; "
        "this one may not take more than about two thirds")


@pytest.mark.parametrize("at,awake", [
    (ist(7, 59), False), (ist(8), True), (ist(13), True), (ist(23, 59), True), (ist(0), False), (ist(3), False)])
def test_awake_by_day_asleep_by_night(at, awake):
    assert keepalive.within_active_hours(at) is awake


def test_a_window_may_cross_midnight(monkeypatch):
    monkeypatch.setattr(settings, "KEEPALIVE_HOURS", "18:00-02:00")
    assert keepalive.within_active_hours(ist(1)) and keepalive.within_active_hours(ist(19))
    assert not keepalive.within_active_hours(ist(12))
    assert keepalive.hours_per_month() == 8 * 31


def test_a_host_that_does_not_count_hours_can_stay_up(monkeypatch):
    monkeypatch.setattr(settings, "KEEPALIVE_HOURS", "always")
    assert keepalive.within_active_hours(ist(3))
    assert keepalive.enabled() and not keepalive.resting()


@pytest.mark.parametrize("bad", ["", "8 to 12", "08:00", "25:00-26:00", "08:00-08:00", "08:75-10:00"])
def test_unreadable_hours_are_refused_out_loud(monkeypatch, bad):
    monkeypatch.setattr(settings, "KEEPALIVE_HOURS", bad)
    assert "KEEPALIVE_HOURS" in keepalive.configuration_problem()
    assert keepalive.enabled() is False
    assert keepalive.resting() is False


def test_an_unknown_time_zone_is_refused_out_loud(monkeypatch):
    monkeypatch.setattr(settings, "KEEPALIVE_TIMEZONE", "Mars/Olympus")
    assert "KEEPALIVE_TIMEZONE" in keepalive.configuration_problem()


def _loop_once(monkeypatch, awake):
    import asyncio

    from app import main
    calls, naps = [], []

    async def nap(_seconds):
        naps.append(1)
        if len(naps) > 1:
            raise asyncio.CancelledError

    monkeypatch.setattr(main.asyncio, "sleep", nap)
    monkeypatch.setattr(keepalive, "within_active_hours", lambda now=None: awake)
    monkeypatch.setattr(keepalive, "ping_once", lambda: calls.append("ping"))
    monkeypatch.setattr(keepalive, "touch_database", lambda: calls.append("db"))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main._keepalive_loop())
    return calls


def test_the_loop_stops_pinging_at_night(monkeypatch):
    assert _loop_once(monkeypatch, awake=True) == ["ping", "db"]
    assert _loop_once(monkeypatch, awake=False) == ["db"]


def test_only_a_host_that_sleeps_asks_tabs_to_let_go(monkeypatch):
    monkeypatch.setattr(keepalive, "within_active_hours", lambda now=None: False)
    assert keepalive.resting() is True
    monkeypatch.setattr(settings, "KEEPALIVE_URL", "")      # self-hosted
    assert keepalive.resting() is False


# ── the GitHub job ───────────────────────────────────────────────────────

pytest_ci = pytest.mark.skipif(not SCRIPT.exists(), reason="not a full checkout")


@pytest.fixture
def uptime(monkeypatch):
    spec = importlib.util.spec_from_file_location("uptime_check", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for k, v in {"URL": "https://x/api/health", "AWAKE_HOURS": "08:00-24:00", "AWAKE_TZ": "Asia/Kolkata",
                 "GITHUB_EVENT_NAME": "schedule", "GITHUB_REPOSITORY": "o/r"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("GITHUB_SHA", raising=False)
    return mod


# Byte for byte what Render served on 26 December 2026.
SUSPENDED = ("<title>Service Suspended</title>\n</head>\n<body>\n"
             "This service has been suspended.\n</body>\n</html>\n")
GOOD = json.dumps({"status": "ok", "database": "postgresql", "commit": "abc1234"})


@pytest_ci
def test_both_keep_alives_use_the_same_hours():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert re.search(r'AWAKE_HOURS: "(.+)"', text)[1] == Settings.model_fields["KEEPALIVE_HOURS"].default
    assert re.search(r"AWAKE_TZ: (\S+)", text)[1] == Settings.model_fields["KEEPALIVE_TIMEZONE"].default
    render = (ROOT / "render.yaml").read_text(encoding="utf-8")
    assert re.search(r'KEEPALIVE_HOURS\s+value: "(.+)"', render)[1] == Settings.model_fields["KEEPALIVE_HOURS"].default


@pytest_ci
def test_the_cron_lines_cover_the_window_and_nothing_else(uptime):
    """The cron is written in UTC and the window in IST; check they agree."""
    def field(spec, top):
        out = set()
        for part in spec.split(","):
            rng, _, step = part.partition("/")
            lo, hi = (0, top) if rng == "*" else map(int, (rng.split("-") * 2)[:2])
            out |= set(range(lo, hi + 1, int(step or 1)))
        return out

    fires = set()
    for minute, hour in re.findall(r'cron: "(\S+) (\S+) \* \* \*"', WORKFLOW.read_text(encoding="utf-8")):
        fires |= {h * 60 + m for h in field(hour, 23) for m in field(minute, 59)}
    midnight = datetime(2027, 1, 5, tzinfo=timezone.utc)
    want = {m for m in range(0, 1440, 10) if uptime.awake(midnight + timedelta(minutes=m), "08:00-24:00", "Asia/Kolkata")}
    assert fires == want


@pytest_ci
def test_a_suspension_is_not_an_alert(uptime, monkeypatch, capsys):
    monkeypatch.setattr(uptime, "fetch", lambda url, *a, **k: (503, SUSPENDED))
    assert uptime.main(ist(12)) == 0
    assert "suspended" in capsys.readouterr().out


@pytest_ci
def test_night_is_left_alone(uptime, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("checking a sleeping site wakes it")
    monkeypatch.setattr(uptime, "fetch", boom)
    assert uptime.main(ist(3)) == 0


@pytest_ci
def test_a_real_outage_is_reported_once(uptime, monkeypatch):
    monkeypatch.setattr(uptime, "fetch", lambda url, *a, **k: (502, "bad gateway"))
    monkeypatch.setattr(uptime, "_api", lambda path: {"workflow_runs": []})
    assert uptime.main(ist(12), pause=0) == 1
    monkeypatch.setattr(uptime, "_api", lambda path: {"workflow_runs": [
        {"created_at": ist(11).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}]})
    assert uptime.main(ist(12), pause=0) == 0
    monkeypatch.setattr(uptime, "_api", lambda path: {"workflow_runs": [
        {"created_at": "2027-01-01T00:00:00Z"}]})
    assert uptime.main(ist(12), pause=0) == 1


@pytest_ci
def test_if_github_cannot_say_the_outage_is_still_reported(uptime, monkeypatch):
    def down(path):
        raise RuntimeError("GitHub API 500")
    monkeypatch.setattr(uptime, "fetch", lambda url, *a, **k: (0, "timed out"))
    monkeypatch.setattr(uptime, "_api", down)
    assert uptime.main(ist(12), pause=0) == 1


@pytest_ci
def test_health_verdicts(uptime):
    now, old = ist(12), ist(9)
    assert uptime.judge(200, GOOD, "abc1234ff", old, now) == ("ok", [])
    assert uptime.judge(200, GOOD, "fff9999ff", ist(11, 45), now)[0] == "ok"      # still deploying
    verdict, notes = uptime.judge(200, GOOD, "fff9999ff", old, now)
    assert verdict == "alert" and "Manual Deploy" in notes[0]
    assert uptime.judge(200, json.dumps({"database": "sqlite"}))[0] == "alert"
    assert uptime.judge(200, "<html>starting</html>")[0] == "alert"
    # An ordinary 503 is an outage, not a suspension.
    assert uptime.judge(503, '{"detail":"busy"}')[0] == "alert"


@pytest_ci
def test_verify_deploy_does_not_blame_the_push_for_a_suspension():
    text = (ROOT / ".github" / "workflows" / "verify-deploy.yml").read_text(encoding="utf-8")
    needle = re.search(r'grep -qi "(.+?)"', text)[1]
    assert needle.lower() in SUSPENDED.lower()
