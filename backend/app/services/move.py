"""Move the whole deployment — database and stored files — to another Supabase.

The live database sat in Seoul while the server ran in the US, and a question
that needs sixty round trips spent ten seconds on the way there and back.

Settings for the new home go beside the old ones with a suffix::

    DATABASE_URL_US, SUPABASE_URL_US, SUPABASE_SERVICE_KEY_US, DATABASE_SET=us

Nothing changes until the copy is complete: at boot, ``choose()`` looks for the
mark that ``finish`` leaves in the new database and keeps the old one until it
is there. In the server's shell::

    python -m app.services.move check      can both be reached? what is there?
    python -m app.services.move rehearse   copy and compare; the site stays up
    python -m app.services.move finish     make the old one read-only, copy,
                                           compare, mark the new one ready
    python -m app.services.move undo       old one writable again, mark removed

After ``finish``, restart the service. The old database keeps everything and
stays read-only: a backup that cannot drift, and nothing can be written to the
wrong place. Rows travel through PostgreSQL's own COPY, so no value is ever
reinterpreted on the way, and both sides are compared by checksum afterwards.
"""
from __future__ import annotations

import hashlib
import logging
import os
import subprocess
import sys

log = logging.getLogger("k-os.move")

MARK = "kos_moved_in"


def _names(which: str) -> tuple[str, str, str]:
    end = f"_{which.upper()}" if which else ""
    return f"DATABASE_URL{end}", f"SUPABASE_URL{end}", f"SUPABASE_SERVICE_KEY{end}"


def _connect(url: str):
    import psycopg

    scheme, _, rest = url.strip().partition("://")
    if not scheme.startswith("postgres"):
        raise ValueError("Only PostgreSQL databases can be moved")
    conn = psycopg.connect(f"postgresql://{rest}", connect_timeout=15, prepare_threshold=None, autocommit=True)
    # The same text on both sides, whatever each server's defaults are; and a
    # login whose default is read-only (after ``finish``) can still be undone.
    conn.execute("SET TimeZone = 'UTC'; SET DateStyle = 'ISO'; SET statement_timeout = 0; "
                 "SET default_transaction_read_only = off")
    return conn


def choose(settings) -> None:
    """Point ``settings`` at DATABASE_SET's database once its copy is complete.

    Not being able to *ask* is an error, not a "no": falling back to the old
    database because of a network hiccup would split the data in two.
    """
    which = settings.DATABASE_SET.strip()
    if not which:
        return
    db, files, key = _names(which)
    url = os.environ.get(db, "").strip()
    if not url:
        raise RuntimeError(f"DATABASE_SET={which}, but {db} is not set")
    with _connect(url) as conn:
        ready = conn.execute("SELECT to_regclass(%s) IS NOT NULL", (f"public.{MARK}",)).fetchone()[0]
    if not ready:
        log.warning("DATABASE_SET=%s is waiting for its copy (python -m app.services.move); "
                    "still using the old database", which)
        return
    settings.DATABASE_URL = url
    settings.SUPABASE_URL = os.environ.get(files, "") or settings.SUPABASE_URL
    settings.SUPABASE_SERVICE_KEY = os.environ.get(key, "") or settings.SUPABASE_SERVICE_KEY
    log.info("Using database set '%s'", which)


# ── the database ─────────────────────────────────────────────────────────

def _tables(conn) -> dict[str, dict[str, str]]:
    """{table: {column: type}} for everything in the public schema."""
    found: dict[str, dict[str, str]] = {}
    for table, column, kind in conn.execute("""
            SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod)
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped AND a.attgenerated = ''
            WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') ORDER BY 1, a.attnum"""):
        if table != MARK:
            found.setdefault(table, {})[column] = kind
    return found


def _build_schema(which: str) -> None:
    """Create today's tables in the new database, with the app's own code."""
    env = {**os.environ, "DATABASE_URL": os.environ[_names(which)[0]], "DATABASE_SET": "", "ENVIRONMENT": "development"}
    done = subprocess.run([sys.executable, "-c", "from app.core.database import init_db; init_db()"],
                          env=env, capture_output=True, text=True, timeout=600)
    if done.returncode:
        raise RuntimeError("Could not create the tables: " + done.stderr.strip().splitlines()[-1][:300])


def _copy(old, new) -> tuple[int, list[str]]:
    """Make ``new`` hold exactly what ``old`` holds. Returns (tables, notes)."""
    from psycopg import sql

    notes, plan = [], []
    here, there = _tables(old), _tables(new)
    with old.transaction(), new.transaction():
        old.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")   # one moment in time
        new.execute("SET LOCAL session_replication_role = replica")                 # any order, no triggers
        for table, columns in here.items():
            if table not in there:
                if not table.startswith("dt_"):      # tables made from people's spreadsheets
                    notes.append(f"{table}: not one of K-OS's tables, left behind")
                    continue
                new.execute(sql.SQL("CREATE TABLE {} ({})").format(
                    sql.Identifier("public", table),
                    sql.SQL(", ").join(sql.SQL("{} {}").format(sql.Identifier(c), sql.SQL(k)) for c, k in columns.items())))
                there[table] = columns
            gone = [c for c in columns if c not in there[table]]
            if gone:
                notes.append(f"{table}: old column(s) no longer used, left behind: {', '.join(gone)}")
            plan.append((table, [c for c in columns if c in there[table]]))
        # Anything a rehearsal put there that has since been deleted must go too.
        new.execute(sql.SQL("TRUNCATE {} CASCADE").format(
            sql.SQL(", ").join(sql.Identifier("public", t) for t in there)))
        for table, columns in plan:
            what = sql.SQL(", ").join(map(sql.Identifier, columns))
            where = sql.Identifier("public", table)
            with old.cursor() as a, new.cursor() as b, \
                    a.copy(sql.SQL("COPY (SELECT {} FROM {}) TO STDOUT").format(what, where)) as out, \
                    b.copy(sql.SQL("COPY {} ({}) FROM STDIN").format(where, what)) as into:
                for block in out:
                    into.write(block)
        for table, column, seq in new.execute("""
                SELECT c.relname, a.attname, pg_get_serial_sequence(format('public.%I', c.relname), a.attname)
                FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
                WHERE n.nspname = 'public' AND c.relkind = 'r'""").fetchall():
            if seq:
                new.execute(sql.SQL("SELECT setval({}, coalesce((SELECT max({}) FROM {}), 0) + 1, false)").format(
                    sql.Literal(seq), sql.Identifier(column), sql.Identifier("public", table)))
    return len(plan), notes


def _digests(conn, like: dict[str, list[str]]) -> dict[str, tuple[int, str]]:
    """(rows, checksum of every value) per table, computed by the server."""
    from psycopg import sql

    out = {}
    for table, columns in like.items():
        row = conn.execute(sql.SQL(
            "SELECT count(*), coalesce(md5(string_agg(h, '' ORDER BY h)), '') "
            "FROM (SELECT md5(ROW({})::text) AS h FROM {}) s").format(
                sql.SQL(", ").join(map(sql.Identifier, columns)), sql.Identifier("public", table))).fetchone()
        out[table] = (row[0], row[1])
    return out


def _compare(old, new) -> tuple[int, list[str]]:
    """(rows checked, tables that differ)."""
    here, there = _tables(old), _tables(new)
    shared = {t: [c for c in cols if c in there[t]] for t, cols in here.items() if t in there}
    a, b = _digests(old, shared), _digests(new, shared)
    return sum(n for n, _ in a.values()), [f"{t}: {a[t][0]} rows there, {b[t][0]} here" for t in shared if a[t] != b[t]]


# ── stored files ─────────────────────────────────────────────────────────

class _Files:
    def __init__(self, url: str, key: str):
        import httpx

        self.base = url.strip().rstrip("/") + "/storage/v1"
        self.http = httpx.Client(timeout=60, trust_env=False,
                                 headers={"Authorization": f"Bearer {key.strip()}", "apikey": key.strip()})

    def ensure(self, bucket: str) -> None:
        self.http.post(f"{self.base}/bucket", json={"id": bucket, "name": bucket, "public": False})
        r = self.http.put(f"{self.base}/bucket/{bucket}", json={"public": False})
        if r.status_code >= 300:
            raise RuntimeError(f"Could not create the private bucket '{bucket}': HTTP {r.status_code}")

    def names(self, bucket: str) -> dict[str, int]:
        found, page = {}, 0
        while True:
            r = self.http.post(f"{self.base}/object/list/{bucket}",
                               json={"prefix": "", "limit": 1000, "offset": page * 1000,
                                     "sortBy": {"column": "name", "order": "asc"}})
            if r.status_code >= 300:
                raise RuntimeError(f"Could not list the bucket '{bucket}': HTTP {r.status_code}")
            items = r.json()
            found.update({i["name"]: int((i.get("metadata") or {}).get("size") or 0) for i in items if i.get("id")})
            if len(items) < 1000:
                return found
            page += 1

    def get(self, bucket: str, name: str) -> bytes:
        r = self.http.get(f"{self.base}/object/{bucket}/{name}")
        if r.status_code != 200:
            raise RuntimeError(f"Could not read a file from '{bucket}': HTTP {r.status_code}")
        return r.content

    def put(self, bucket: str, name: str, data: bytes) -> None:
        r = self.http.post(f"{self.base}/object/{bucket}/{name}", content=data,
                           headers={"x-upsert": "true", "Content-Type": "application/octet-stream"})
        if r.status_code >= 300:
            raise RuntimeError(f"The new storage refused a file: HTTP {r.status_code}")


def _copy_files(old: _Files, new: _Files, buckets: list[str]) -> list[str]:
    report = []
    for bucket in buckets:
        new.ensure(bucket)
        have, want = new.names(bucket), old.names(bucket)
        sent = 0
        for name, size in want.items():
            if have.get(name) == size and size:
                continue
            data = old.get(bucket, name)
            new.put(bucket, name, data)
            if hashlib.sha256(new.get(bucket, name)).digest() != hashlib.sha256(data).digest():
                raise RuntimeError(f"A file in '{bucket}' arrived damaged; nothing has been switched")
            sent += 1
        missing = set(want) - set(new.names(bucket))
        if missing:
            raise RuntimeError(f"{len(missing)} file(s) missing from '{bucket}'; nothing has been switched")
        report.append(f"{bucket}: {len(want)} files ({sent} copied now)")
    return report


# ── commands ─────────────────────────────────────────────────────────────

def _freeze(old, on: bool) -> None:
    """Make the old database refuse (or accept) writes from every new session,
    and end the sessions that began before the change."""
    old.execute(f"ALTER ROLE CURRENT_USER {'SET default_transaction_read_only = on' if on else 'RESET default_transaction_read_only'}")
    old.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE usename = current_user AND datname = current_database() AND pid <> pg_backend_pid()")


def run(command: str, which: str, say=print) -> int:
    names, target = _names(""), _names(which)
    missing = [n for n in (*names, *target) if not os.environ.get(n, "").strip()]
    if missing:
        say("Not set: " + ", ".join(missing))
        return 2
    env = os.environ
    if env[names[0]].strip() == env[target[0]].strip() or env[names[1]].strip() == env[target[1]].strip():
        say("The old and the new settings are the same project.")
        return 2
    from app.core.config import settings

    with _connect(env[names[0]]) as old, _connect(env[target[0]]) as new:
        marked = new.execute("SELECT to_regclass(%s) IS NOT NULL", (f"public.{MARK}",)).fetchone()[0]
        if command == "undo":
            new.execute(f"DROP TABLE IF EXISTS public.{MARK}")
            _freeze(old, False)
            say("The old database accepts changes again. Restart the service to use it.")
            return 0
        if command == "check":
            say(f"old: {len(_tables(old))} tables | new: {len(_tables(new))} tables | moved: {'yes' if marked else 'no'}")
            for label, end in (("old", names), ("new", target)):
                files = _Files(env[end[1]], env[end[2]])
                r = files.http.get(f"{files.base}/bucket")
                say(f"{label} storage: {'ok' if r.status_code == 200 else f'refused the key (HTTP {r.status_code})'}")
            return 0
        if marked:
            # The new one may hold newer data than the old by now.
            say("Already moved; copying again would overwrite newer data. Use 'undo' first if you mean it.")
            return 2
        buckets = [settings.STORAGE_BUCKET, settings.BACKUP_BUCKET]
        _build_schema(which)
        if command == "finish":
            _freeze(old, True)
            say("old database is read-only now")
        try:
            tables, notes = _copy(old, new)
            rows, different = _compare(old, new)
            for note in notes:
                say("note: " + note)
            say(f"database: {tables} tables, {rows} rows")
            for line in _copy_files(_Files(env[names[1]], env[names[2]]), _Files(env[target[1]], env[target[2]]), buckets):
                say("files: " + line)
            if different and command == "rehearse":
                say("changed while copying (normal while the site is in use): " + "; ".join(different))
                return 0
            if different:
                raise RuntimeError("The copies differ: " + "; ".join(different))
        except BaseException:
            if command == "finish":
                _freeze(old, False)
                say("Something went wrong; the old database accepts changes again and nothing was switched.")
            raise
        say("every row and every value matches")
        if command == "finish":
            new.execute(f"CREATE TABLE public.{MARK} (at timestamptz NOT NULL DEFAULT now()); "
                        f"ALTER TABLE public.{MARK} ENABLE ROW LEVEL SECURITY; INSERT INTO public.{MARK} DEFAULT VALUES")
            say("READY — restart the service to switch over.")
    return 0


if __name__ == "__main__":
    logging.disable(logging.INFO)
    if len(sys.argv) < 2 or sys.argv[1] not in ("check", "rehearse", "finish", "undo"):
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(run(sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else os.environ.get("DATABASE_SET", "")) or "us"))
