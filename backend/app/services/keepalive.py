"""Keeping a free-tier host awake by talking to ourselves.

Render's free plan suspends a service after ~15 minutes with no *inbound*
traffic, and waking it takes 30-50 seconds. A visitor who clicks a link and
waits a minute concludes the thing is broken, which is an expensive way to be
free.

So the app requests its own public URL on a timer. The request leaves the
container, goes out to the internet, and comes back through the platform's
router as ordinary inbound traffic — which is what the idle timer actually
measures. Once the service is up it keeps itself up.

Two things this deliberately is not:

* **Not a health check.** Nothing depends on the result. If the ping fails the
  app carries on; the only cost is that the host may fall asleep, which is
  where it started.
* **Not a wake-up call.** It can only keep a running service running. If the
  service does go down, nothing here brings it back — an *external* pinger is
  the belt to this pair of braces, and the two are complementary rather than
  alternatives.

**It rests at night.** This used to run around the clock, and in December 2026
that took the site down for a week: the free plan gives a workspace 750
instance hours a month, shared by every free service in it, and suspends them
all when the hours run out. One service that never sleeps uses 744 of them. So
the ping only runs inside ``KEEPALIVE_HOURS``; outside it the service is allowed
to doze off, and the first visitor waits about a minute for it to wake.

Off unless ``KEEPALIVE_URL`` is set, so local development and self-hosted
installs never make surprise outbound requests.
"""
import logging
import re
from datetime import datetime, timezone

from app.core.config import settings

log = logging.getLogger("eaios.keepalive")

# Hosts that mean "this same container". Pinging one of these does travel a
# network stack, so it *looks* like it works — but it never leaves the machine,
# never reaches the platform's router, and so does nothing at all for the idle
# timer. Silently ineffective is the worst outcome for a feature like this, so
# it is refused loudly at startup instead.
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::1", "[::1]", "host.docker.internal"}


def _host_of(url: str) -> str:
    from urllib.parse import urlparse

    return (urlparse(url).hostname or "").lower()


def _own_public_url() -> str:
    """This service's own public address, as the platform reports it.

    Render sets RENDER_EXTERNAL_URL on every web service. Reading it means the
    keep-alive knows where to find itself without being told, which matters
    because being told is what went wrong: the configured URL named a service
    that had since been renamed and then suspended, and the pings kept landing
    there for hours while this one dozed off every fifteen minutes.
    """
    import os

    return (os.environ.get("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")


def target_url() -> str:
    """Where the ping should actually go.

    An explicit KEEPALIVE_URL wins, but only while it plausibly refers to this
    service. If the platform tells us our own hostname and the configured URL
    disagrees with it, the configured one is stale and pinging it does nothing
    for our idle timer — so we ping ourselves and complain in the log.
    """
    configured = settings.KEEPALIVE_URL.strip()
    own = _own_public_url()
    if configured and own and _host_of(configured) != _host_of(own):
        log.warning(
            "KEEPALIVE_URL points at %r but this service is %r — pinging that host "
            "does nothing for THIS one's idle timer, so using our own address "
            "instead. Update KEEPALIVE_URL to stop this warning.",
            _host_of(configured), _host_of(own))
        return f"{own}/api/health"
    if configured:
        return configured
    return f"{own}/api/health" if own else ""


def _window() -> tuple[int, int] | None:
    """KEEPALIVE_HOURS as (start, end) minutes after midnight.

    None means "no rest" (``always``). Raises ValueError when unreadable.
    """
    raw = settings.KEEPALIVE_HOURS.strip().lower()
    if raw in ("always", "24/7"):
        return None
    m = re.fullmatch(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})", raw)
    if not m:
        raise ValueError(raw)
    h1, m1, h2, m2 = map(int, m.groups())
    start, end = h1 * 60 + m1, h2 * 60 + m2
    if m1 > 59 or m2 > 59 or start >= 1440 or end > 1440 or start == end:
        raise ValueError(raw)
    return start, end


def hours_per_month() -> float:
    """Instance hours the window costs in a 31-day month."""
    window = _window()
    if window is None:
        return 24 * 31.0
    start, end = window
    return ((end - start) % 1440 or 1440) / 60 * 31


def within_active_hours(now: datetime | None = None) -> bool:
    """Is this a time of day the service should be held awake?"""
    window = _window()
    if window is None:
        return True
    from zoneinfo import ZoneInfo

    local = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(settings.KEEPALIVE_TIMEZONE))
    minute = local.hour * 60 + local.minute
    start, end = window
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end      # a window that crosses midnight


def resting() -> bool:
    """True when this host is trying to fall asleep.

    Open tabs hold it awake too — a WebSocket ping is inbound traffic — so the
    socket passes this on and unattended tabs let go until someone returns.
    Always False where the keep-alive is off: such a host has no hours to save.
    """
    try:
        return not within_active_hours() and enabled()
    except Exception:  # noqa: BLE001 — a bad setting must not break the socket
        return False


def configuration_problem() -> str:
    """Why the keep-alive will not run, in words. Empty when it is fine."""
    url = target_url()
    if not url:
        return ""                      # not configured is not a problem
    if not url.startswith(("http://", "https://")):
        return f"KEEPALIVE_URL must be a full http(s) URL, got {url!r}"
    if _host_of(url) in _LOCAL_HOSTS:
        return (f"KEEPALIVE_URL points at {_host_of(url)!r}, which never leaves this "
                "container — set it to the public address of this service instead")
    if settings.KEEPALIVE_INTERVAL_MINUTES >= 15:
        return (f"KEEPALIVE_INTERVAL_MINUTES is {settings.KEEPALIVE_INTERVAL_MINUTES}; "
                "free hosts idle out at about 15 minutes, so use something below that")
    try:
        within_active_hours()
    except ValueError:
        return (f"KEEPALIVE_HOURS is {settings.KEEPALIVE_HOURS!r}; write it like "
                "08:00-24:00, or 'always'")
    except Exception:  # noqa: BLE001 — ZoneInfoNotFoundError and friends
        return f"KEEPALIVE_TIMEZONE {settings.KEEPALIVE_TIMEZONE!r} is not a known time zone"
    return ""


def enabled() -> bool:
    """Should the loop run at all?"""
    return bool(target_url()) and not configuration_problem()


def ping_once() -> bool:
    """One request to our own public URL. Never raises; returns whether it landed.

    Synchronous on purpose — the caller runs it in a worker thread so a slow
    or hanging network call cannot block the event loop that is serving real
    requests.
    """
    url = target_url()
    if not url:
        return False
    try:
        import httpx

        # trust_env=False: a proxy set in the environment would send this
        # somewhere other than our own host, which defeats the entire point.
        with httpx.Client(timeout=20.0, trust_env=False, follow_redirects=True) as client:
            response = client.get(url, headers={"User-Agent": "k-os-keepalive/1"})
        ok = response.status_code < 500
        if not ok:
            log.warning("keep-alive ping returned %s", response.status_code)
        return ok
    except Exception as exc:   # noqa: BLE001 — a failed ping must never disturb the app
        log.warning("keep-alive ping failed: %s", exc)
        return False


def touch_database() -> bool:
    """One trivial query, so a free database tier never sees the project as
    idle and pauses it. Never raises."""
    try:
        from sqlalchemy import text

        from app.core.database import engine

        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("keep-alive database touch failed: %s", exc)
        return False
