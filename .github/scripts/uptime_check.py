"""Wake the free host in the morning, keep it up, and say so when it breaks.

Run by .github/workflows/keepalive.yml. Exit 1 makes the run fail, and a failed
run is what makes GitHub send an email — so exit 1 is reserved for news. Three
things are deliberately NOT news:

* **Night.** Outside AWAKE_HOURS the site is meant to be asleep, and checking
  on it would wake it. Render gives a workspace 750 free instance hours a month
  and suspends every free service in it when they are gone.
* **A Render suspension.** Render emails about that itself, nothing here can
  lift it, and in December 2026 this job reported it again on every run.
* **An outage already reported.** One email per ALERT_EVERY_HOURS.

Standard library only: the runner needs nothing installed.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ALERT_EVERY_HOURS = 12
DEPLOY_GRACE = timedelta(hours=1)      # verify-deploy.yml covers the first half hour


def awake(now: datetime, hours: str, tz: str) -> bool:
    if hours.strip().lower() in ("always", "24/7"):
        return True
    start, end = (int(h) * 60 + int(m) for h, m in (p.split(":") for p in hours.split("-")))
    local = now.astimezone(ZoneInfo(tz))
    minute = local.hour * 60 + local.minute
    return start <= minute < end if start < end else minute >= start or minute < end


def fetch(url: str, timeout: int = 90, headers: dict | None = None) -> tuple[int, str]:
    req = urllib.request.Request(url, headers={"User-Agent": "k-os-uptime/1", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001 — unreachable is an answer, not a crash
        return 0, str(e)


def is_suspended(status: int, body: str) -> bool:
    return status == 503 and "service has been suspended" in " ".join(body.lower().split())


def judge(status: int, body: str, want: str = "", pushed_at: datetime | None = None,
          now: datetime | None = None) -> tuple[str, list[str]]:
    """("ok" | "suspended" | "alert", messages)."""
    if is_suspended(status, body):
        return "suspended", ["Render has suspended the site: this month's free hours are used up. "
                             "It comes back by itself on the 1st, or at once on a paid instance."]
    if status != 200:
        return "alert", [f"The site is DOWN (HTTP {status or 'no answer'})."]
    try:
        h = json.loads(body)
    except ValueError:
        return "alert", ["The site answered, but not with a health report."]
    if h.get("database") not in (None, "postgresql"):
        return "alert", [f"Serving from {h.get('database')!r}, not PostgreSQL — data will not survive a restart."]
    live = h.get("commit") or ""
    if live and want and live != want[:7] and pushed_at and (now or datetime.now(timezone.utc)) - pushed_at > DEPLOY_GRACE:
        # A push made while the service was suspended may never be deployed.
        return "alert", [f"The site is running old code ({live}, not {want[:7]}). "
                         "Render → k-os → Manual Deploy → Deploy latest commit."]
    notes = []
    llm = h.get("llm") or {}
    if llm.get("state") == "degraded":
        notes.append(f"AI model degraded: {llm.get('last_error')}")
    b = h.get("backups") or {}
    if b.get("enabled") and b.get("last_ok") is False:
        notes.append("The last database backup failed — see Admin → Settings.")
    return "ok", notes


def _api(path: str) -> dict:
    status, body = fetch(f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/{path}", 20,
                         {"Authorization": f"Bearer {os.environ.get('GH_TOKEN', '')}"})
    if status != 200:
        raise RuntimeError(f"GitHub API {status}")
    return json.loads(body)


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def already_told(now: datetime) -> bool:
    """Did this job fail — and so send an email — recently? If GitHub cannot
    say, assume not: a second email beats a missed outage."""
    try:
        runs = _api("actions/workflows/keepalive.yml/runs?status=failure&per_page=1")["workflow_runs"]
        return bool(runs) and now - _time(runs[0]["created_at"]) < timedelta(hours=ALERT_EVERY_HOURS)
    except Exception as e:  # noqa: BLE001
        print(f"could not read earlier runs: {e}")
        return False


def pushed_at(sha: str) -> datetime | None:
    try:
        return _time(_api(f"commits/{sha}")["commit"]["committer"]["date"])
    except Exception as e:  # noqa: BLE001
        print(f"could not read the commit date: {e}")
        return None


def main(now: datetime | None = None, tries: int = 3, pause: int = 20) -> int:
    now = now or datetime.now(timezone.utc)
    env = os.environ
    if env.get("GITHUB_EVENT_NAME") == "schedule" and not awake(now, env["AWAKE_HOURS"], env["AWAKE_TZ"]):
        print(f"Outside {env['AWAKE_HOURS']} {env['AWAKE_TZ']} — letting the site sleep.")
        return 0

    sha = env.get("GITHUB_SHA", "")
    pushed = pushed_at(sha) if sha else None
    verdict, messages = "alert", ["not checked"]
    for i in range(1, tries + 1):
        status, body = fetch(env["URL"])
        verdict, messages = judge(status, body, sha, pushed, now)
        print(f"attempt {i} → HTTP {status}: {verdict}")
        if verdict != "alert":
            break
        if i < tries:
            time.sleep(pause)
    if verdict == "ok":
        print(json.dumps(json.loads(body), indent=2))
    quiet = verdict != "alert" or already_told(now)
    for m in messages:
        print(f"::{'warning' if quiet else 'error'}::{m}")
    return 0 if quiet else 1


if __name__ == "__main__":
    sys.exit(main())
