"""Database backups the operator controls.

The free Supabase tier keeps no backups you can download, and nothing else
did either: one bad migration or an accidental bulk delete and every
customer's data was simply gone. So K-OS backs itself up.

* **What** — every table the application owns, plus the ``dt_*`` tables
  extracted from uploaded spreadsheets: a gzipped JSON snapshot with column
  names, so it is readable by anything and does not depend on ``pg_dump``
  matching the server version. Short-lived credentials (password-reset codes)
  are deliberately left out.
* **Where** — a PRIVATE Supabase Storage bucket (``backups``), separate from
  uploaded documents. With storage not configured it falls back to a local
  folder, which suits development but does not survive a container rebuild.
* **When** — once every ``BACKUP_INTERVAL_HOURS`` (24) from the scheduler, and
  on demand from Admin. The newest ``BACKUP_KEEP`` are kept.
* **Restore** — ``python -m app.services.backup restore <file>`` into an EMPTY
  database (it refuses otherwise), e.g. a fresh Supabase project.

Streamed row by row to a temporary file, so a large database never has to fit
in the free tier's memory.
"""
from __future__ import annotations

import base64
import gzip
import json
import logging
import os
import tempfile
import threading
from datetime import date, datetime, timezone

import httpx
from sqlalchemy import Float, Integer, MetaData, Table, Column, Text, inspect, select

from app.core import deployment
from app.core.config import settings

log = logging.getLogger("eaios.backup")

FORMAT = "k-os-backup"
VERSION = 1
SKIP_TABLES = {"password_resets"}          # credentials; never worth restoring

_state: dict = {"last_at": None, "last_ok": None, "detail": "", "key": "", "size": 0, "count": 0, "ready": False}
_lock = threading.Lock()


# ── where backups live ───────────────────────────────────────────────────
def _remote() -> bool:
    return bool(settings.SUPABASE_URL and settings.SUPABASE_SERVICE_KEY)


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {settings.SUPABASE_SERVICE_KEY}", "apikey": settings.SUPABASE_SERVICE_KEY}


def _base() -> str:
    return settings.SUPABASE_URL.rstrip("/") + "/storage/v1"


def _local_dir() -> str:
    return os.path.join(settings.UPLOAD_DIR, "backups")


def ensure_bucket() -> None:
    """Create the backups bucket and force it private (idempotent)."""
    if not _remote():
        return
    body = {"id": settings.BACKUP_BUCKET, "name": settings.BACKUP_BUCKET, "public": False}
    try:
        httpx.post(f"{_base()}/bucket", headers={**_headers(), "Content-Type": "application/json"},
                   json=body, timeout=15, trust_env=False)
        httpx.put(f"{_base()}/bucket/{settings.BACKUP_BUCKET}",
                  headers={**_headers(), "Content-Type": "application/json"},
                  json={"public": False}, timeout=15, trust_env=False)
    except Exception as exc:  # noqa: BLE001
        log.warning("backup bucket check failed: %s", exc)


def list_backups() -> list[dict]:
    """Newest first: [{name, size, created_at}]."""
    if _remote():
        r = httpx.post(f"{_base()}/object/list/{settings.BACKUP_BUCKET}",
                       headers={**_headers(), "Content-Type": "application/json"},
                       json={"prefix": "", "limit": 1000, "sortBy": {"column": "name", "order": "desc"}},
                       timeout=20, trust_env=False)
        r.raise_for_status()
        out = [{"name": o["name"], "size": (o.get("metadata") or {}).get("size", 0),
                "created_at": o.get("created_at")} for o in r.json() if o.get("name", "").endswith(".json.gz")]
    else:
        d = _local_dir()
        names = sorted((n for n in os.listdir(d) if n.endswith(".json.gz")), reverse=True) if os.path.isdir(d) else []
        out = [{"name": n, "size": os.path.getsize(os.path.join(d, n)),
                "created_at": datetime.fromtimestamp(os.path.getmtime(os.path.join(d, n)), timezone.utc).isoformat()}
               for n in names]
    out.sort(key=lambda o: o["name"], reverse=True)
    return out


def _upload(path: str, name: str) -> None:
    if _remote():
        with open(path, "rb") as f:
            r = httpx.post(f"{_base()}/object/{settings.BACKUP_BUCKET}/{name}",
                           headers={**_headers(), "Content-Type": "application/gzip", "x-upsert": "true"},
                           content=f.read(), timeout=120, trust_env=False)
        r.raise_for_status()
    else:
        import shutil

        os.makedirs(_local_dir(), exist_ok=True)
        shutil.move(path, os.path.join(_local_dir(), name))   # temp dir may be another filesystem


def _delete(name: str) -> None:
    if _remote():
        httpx.request("DELETE", f"{_base()}/object/{settings.BACKUP_BUCKET}",
                      headers={**_headers(), "Content-Type": "application/json"},
                      json={"prefixes": [name]}, timeout=20, trust_env=False)
    else:
        try:
            os.remove(os.path.join(_local_dir(), name))
        except OSError:
            pass


def download(name: str) -> bytes:
    if "/" in name or not name.endswith(".json.gz"):
        raise ValueError("bad backup name")
    if _remote():
        r = httpx.get(f"{_base()}/object/{settings.BACKUP_BUCKET}/{name}", headers=_headers(),
                      timeout=120, trust_env=False)
        r.raise_for_status()
        return r.content
    with open(os.path.join(_local_dir(), name), "rb") as f:
        return f.read()


# ── snapshot / restore ───────────────────────────────────────────────────
def _encode(v):
    if isinstance(v, datetime):
        return {"$dt": v.isoformat()}
    if isinstance(v, date):
        return {"$date": v.isoformat()}
    if isinstance(v, (bytes, bytearray, memoryview)):
        return {"$b64": base64.b64encode(bytes(v)).decode()}
    return v


def _decode(v):
    if isinstance(v, dict):
        if "$dt" in v:
            return datetime.fromisoformat(v["$dt"])
        if "$date" in v:
            return date.fromisoformat(v["$date"])
        if "$b64" in v:
            return base64.b64decode(v["$b64"])
    return v


def _tables(engine) -> list[Table]:
    from app import models  # noqa: F401 — populate metadata
    from app.core.database import Base

    tables = [t for t in Base.metadata.sorted_tables if t.name not in SKIP_TABLES]
    extracted = sorted(n for n in inspect(engine).get_table_names() if n.startswith("dt_"))
    md = MetaData()
    for name in extracted:
        try:
            tables.append(Table(name, md, autoload_with=engine))
        except Exception as exc:  # noqa: BLE001
            log.warning("backup: could not read %s: %s", name, exc)
    return tables


def write_snapshot(engine, out_path: str) -> dict:
    """Stream every table into a gzipped JSON file. Returns row counts."""
    counts: dict[str, int] = {}
    with gzip.open(out_path, "wt", encoding="utf-8") as f, engine.connect() as conn:
        f.write(json.dumps({"format": FORMAT, "version": VERSION,
                            "created_at": datetime.now(timezone.utc).isoformat(),
                            "commit": deployment.commit(),
                            "dialect": engine.dialect.name})[:-1])
        f.write(', "tables": [')
        for ti, table in enumerate(_tables(engine)):
            cols = [c.name for c in table.columns]
            types = {c.name: str(c.type) for c in table.columns} if table.name.startswith("dt_") else None
            f.write(("," if ti else "") + json.dumps({"name": table.name, "columns": cols, "types": types})[:-1])
            f.write(', "rows": [')
            n = 0
            result = conn.execution_options(yield_per=500).execute(select(table))
            for row in result:
                f.write(("," if n else "") + json.dumps([_encode(v) for v in row], default=str))
                n += 1
            f.write("]}")
            counts[table.name] = n
        f.write("]}")
    return counts


def _restore_type(t: str):
    t = (t or "").upper()
    if "INT" in t:
        return Integer
    if any(k in t for k in ("FLOAT", "REAL", "DOUBLE", "NUMERIC", "DECIMAL")):
        return Float
    return Text


def restore(engine, path: str, force: bool = False) -> dict:
    """Load a snapshot into an EMPTY database. Returns row counts."""
    from app.core.database import Base, init_db

    with gzip.open(path, "rt", encoding="utf-8") as f:
        data = json.load(f)
    if data.get("format") != FORMAT:
        raise ValueError("Not a K-OS backup file")
    init_db()
    with engine.connect() as conn:
        from app.models import User
        if conn.execute(select(User.id).limit(1)).first() and not force:
            raise RuntimeError("Target database already has users — restore only into an empty database.")
    counts: dict[str, int] = {}
    known = {t.name: t for t in Base.metadata.sorted_tables}
    md = MetaData()
    with engine.begin() as conn:
        for t in data["tables"]:
            name = t["name"]
            table = known.get(name)
            if table is None:
                if not name.startswith("dt_"):
                    continue
                table = Table(name, md, *[Column(c, _restore_type((t.get("types") or {}).get(c, "")))
                                          for c in t["columns"]])
                table.create(conn, checkfirst=True)
            cols = [c for c in t["columns"] if c in table.c]
            batch = []
            for row in t["rows"]:
                rec = dict(zip(t["columns"], (_decode(v) for v in row)))
                batch.append({c: rec[c] for c in cols})
                if len(batch) >= 500:
                    conn.execute(table.insert(), batch)
                    batch = []
            if batch:
                conn.execute(table.insert(), batch)
            counts[name] = len(t["rows"])
    return counts


# ── the job ─────────────────────────────────────────────────────────────
def run_backup() -> dict:
    """Take a backup now, store it, prune old ones. Never raises."""
    from app.core.database import engine

    if not _lock.acquire(blocking=False):
        return {"ok": False, "detail": "A backup is already running."}
    tmp = None
    try:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        name = f"k-os-{stamp}.json.gz"
        fd, tmp = tempfile.mkstemp(suffix=".json.gz")
        os.close(fd)
        counts = write_snapshot(engine, tmp)
        size = os.path.getsize(tmp)
        _upload(tmp, name)
        pruned = 0
        try:
            for old in list_backups()[max(1, settings.BACKUP_KEEP):]:
                _delete(old["name"])
                pruned += 1
        except Exception as exc:  # noqa: BLE001 — pruning is housekeeping
            log.warning("backup prune failed: %s", exc)
        rows = sum(counts.values())
        _state.update(last_at=datetime.now(timezone.utc).isoformat(), last_ok=True, key=name, size=size,
                      detail=f"{rows} rows in {len(counts)} tables, {size // 1024} KB")
        try:
            _state["count"] = len(list_backups())
        except Exception:  # noqa: BLE001
            pass
        log.info("backup %s stored (%s); pruned %d", name, _state["detail"], pruned)
        return {"ok": True, "name": name, "size": size, "rows": rows, "tables": len(counts), "pruned": pruned}
    except Exception as exc:  # noqa: BLE001 — a failed backup must never disturb the app
        detail = f"{type(exc).__name__}: {str(exc)[:200]}"
        _state.update(last_at=datetime.now(timezone.utc).isoformat(), last_ok=False, detail=detail)
        log.error("backup failed: %s", detail)
        return {"ok": False, "detail": detail}
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
        _lock.release()


def init_state() -> None:
    """Learn when the newest stored backup was taken, so a redeploy does not
    trigger a fresh backup every time and health reports the truth."""
    if not settings.BACKUP_ENABLED:
        return
    try:
        ensure_bucket()
        items = list_backups()
        _state["count"] = len(items)
        if items and _state["last_at"] is None:
            stamp = items[0]["name"][len("k-os-"):-len(".json.gz")]
            _state["last_at"] = datetime.strptime(stamp, "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc).isoformat()
            _state["last_ok"] = True
            _state["key"] = items[0]["name"]
    except Exception as exc:  # noqa: BLE001
        log.warning("could not list backups: %s", exc)
    finally:
        _state["ready"] = True


def due() -> bool:
    # Not before init_state has looked at what is already stored — otherwise
    # every redeploy would take a fresh backup within a minute of booting.
    if not settings.BACKUP_ENABLED or not _state["ready"]:
        return False
    last = _state["last_at"]
    if last is None:
        return True
    age = datetime.now(timezone.utc) - datetime.fromisoformat(last)
    hours = settings.BACKUP_INTERVAL_HOURS if _state["last_ok"] else 1   # retry a failure hourly
    return age.total_seconds() >= hours * 3600


def status() -> dict:
    return {"enabled": bool(settings.BACKUP_ENABLED), "remote": _remote(), "last_at": _state["last_at"],
            "last_ok": _state["last_ok"], "detail": _state["detail"], "count": _state["count"]}


# ── CLI ─────────────────────────────────────────────────────────────────
def _cli(argv: list[str]) -> int:
    from app.core.database import engine

    if len(argv) >= 2 and argv[0] == "create":
        counts = write_snapshot(engine, argv[1])
        print(f"wrote {argv[1]}: {sum(counts.values())} rows in {len(counts)} tables")
        return 0
    if len(argv) >= 2 and argv[0] == "restore":
        counts = restore(engine, argv[1], force="--force" in argv)
        print(f"restored {sum(counts.values())} rows into {len(counts)} tables")
        return 0
    print("usage: python -m app.services.backup create <out.json.gz> | restore <file.json.gz> [--force]")
    return 2


if __name__ == "__main__":  # pragma: no cover
    import sys

    raise SystemExit(_cli(sys.argv[1:]))
