"""services/move.py, between two real PostgreSQL servers.

This runs once, on the only copy of everybody's data, so it is tested for what
it must never do: lose or alter a value, switch over to an incomplete copy,
leave the old database locked after a failure, or overwrite the new one once
people are using it. Needs ``pip install pgserver``; skipped without it.
"""
import json
import os
import subprocess
import sys

import pytest

pytest.importorskip("pgserver")

SCRIPT = r'''
import http.server, json, os, subprocess, sys, tempfile, threading, pgserver

class Store(http.server.ThreadingHTTPServer):
    """Just enough of Supabase Storage."""
    def __init__(self):
        self.files, self.broken = {}, False
        super().__init__(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server_port}"

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def reply(self, code, body=b"{}"):
        self.send_response(code); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do(self):
        s = self.server; data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        path = self.path.split("/storage/v1/", 1)[1].split("/")
        if s.broken and self.command == "POST" and path[0] == "object" and path[1] != "list": return self.reply(507)
        if path[0] == "bucket": return self.reply(200)
        if path[1] == "list":
            names = sorted(n for b, n in s.files if b == path[2])
            q = json.loads(data); names = names[q["offset"]:q["offset"] + q["limit"]]
            return self.reply(200, json.dumps([{"name": n, "id": n, "metadata": {"size": len(s.files[path[2], n])}} for n in names]).encode())
        key = (path[1], "/".join(path[2:]))
        if self.command == "GET": return self.reply(200, s.files[key]) if key in s.files else self.reply(404)
        s.files[key] = data; self.reply(200)
    do_GET = do_POST = do_PUT = do

uri = lambda: pgserver.get_server(tempfile.mkdtemp()).get_uri().replace("postgresql://", "postgresql+psycopg://")
a, b = Store(), Store()
os.environ.update(DATABASE_URL=uri(), DATABASE_URL_US=uri(), SUPABASE_URL=a.url, SUPABASE_URL_US=b.url,
                  SUPABASE_SERVICE_KEY="old", SUPABASE_SERVICE_KEY_US="new", DATABASE_SET="")
from sqlalchemy import text
from app.core import config
from app.core.database import SessionLocal, engine, init_db
from app.services import move
out = {}

def sql(q, url="DATABASE_URL"):
    with move._connect(os.environ[url]) as c:
        cur = c.execute(q)
        return cur.fetchall() if cur.description else None

def app_can_write():
    """As the running app would: an ordinary connection with the login's own defaults."""
    import psycopg
    with psycopg.connect(os.environ["DATABASE_URL"].replace("+psycopg", "")) as c:
        try: c.execute("UPDATE organizations SET name = name"); return True
        except psycopg.errors.ReadOnlySqlTransaction: return False

def picks():
    s = config.Settings(DATABASE_SET="us"); move.choose(s)
    return "new" if s.DATABASE_URL == os.environ["DATABASE_URL_US"] and s.SUPABASE_URL == b.url and s.SUPABASE_SERVICE_KEY == "new" else \
           "old" if s.DATABASE_URL == os.environ["DATABASE_URL"] and s.SUPABASE_URL == a.url else "mixed"

def run(cmd):
    lines = []
    try: code = move.run(cmd, "us", lines.append)
    except Exception as e: code = f"{type(e).__name__}: {e}"
    return code, lines

init_db()
from app.models import Conversation, Message, Organization, User
with SessionLocal() as db:
    org = Organization(name="Kestrel – ₹ “quoted” \\ back\tslash\nline", slug="k"); db.add(org); db.flush()
    u = User(email="a@x.in", full_name="दर्शन \N{ROCKET}", hashed_password="h", role="admin", org_id=org.id); db.add(u); db.flush()
    c = Conversation(user_id=u.id, title="t", org_id=org.id); db.add(c); db.flush()
    db.add_all([Message(conversation_id=c.id, role="user", content=f"\\N row {i} ' \" \\. ", org_id=org.id,
                        citations=json.dumps([{"n": 0.1 + 0.2, "é": None}])) for i in range(1300)]); db.commit()
sql("CREATE TABLE dt_ab_1 (city text, qty bigint, price double precision, note text)")
sql(r"INSERT INTO dt_ab_1 VALUES ('Pune', 9007199254740993, 0.1::float8 + 0.2, NULL), ('', -1, 'NaN', '\N')")
sql("CREATE TABLE somebody_elses (x int)")
sql("CREATE TABLE dt_seq_1 (id serial PRIMARY KEY, v text)"); sql("INSERT INTO dt_seq_1 (v) VALUES ('a'), ('b')")
a.files.update({("documents", f"{i}.pdf"): os.urandom(2000 + i) for i in range(1003)}); a.files["backups", "k-os-1.json.gz"] = b"zz"

out["check"] = run("check"); out["before"] = picks()
out["rehearse"] = run("rehearse"); out["writable_after_rehearse"] = app_can_write(); out["still_old"] = picks()
# life goes on between the rehearsal and the move
sql("DELETE FROM messages WHERE content LIKE '%row 7 %'"); sql("UPDATE users SET full_name = 'Renamed'"); sql("DROP TABLE dt_seq_1")
a.files["documents", "late.txt"] = b"late"
b.broken = True
out["broken"] = run("finish"); out["writable_after_failure"] = app_can_write(); out["old_after_failure"] = picks()
b.broken = False
out["finish"] = run("finish"); out["writable_after_finish"] = app_can_write(); out["after"] = picks()
out["files_equal"] = a.files == b.files
out["float"] = sql("SELECT price::text, qty::text, note IS NULL FROM dt_ab_1 WHERE city = 'Pune'", "DATABASE_URL_US")
out["messages"] = sql("SELECT count(*) FROM messages", "DATABASE_URL_US")
out["name"] = sql("SELECT name FROM organizations", "DATABASE_URL_US")[0][0] == "Kestrel – ₹ “quoted” \\ back\tslash\nline"
out["dropped_rows"] = sql("SELECT count(*) FROM dt_seq_1", "DATABASE_URL_US")
out["again"] = run("finish")
# the whole app, started on the new home
env = {**os.environ, "DATABASE_SET": "us", "ENVIRONMENT": "development", "LLM_PROVIDER": "mock", "SCHEDULER_ENABLED": "0"}
r = subprocess.run([sys.executable, "-c", "from app.core.config import settings; from app.core.database import init_db, SessionLocal; init_db();"
    "from app.models import User; db = SessionLocal(); u = db.query(User).one(); u.full_name = 'Written on the new one'; db.commit(); print('OK', settings.SUPABASE_URL)"],
    env=env, capture_output=True, text=True)
out["app"] = r.stdout.strip().endswith("OK " + b.url) or r.stderr[-900:]
out["old_untouched"] = sql("SELECT full_name FROM users")
out["undo"] = run("undo"); out["writable_after_undo"] = app_can_write(); out["after_undo"] = picks()
os.environ["DATABASE_URL_US"] = "postgresql://nobody@127.0.0.1:1/x"
try: picks(); out["unreachable"] = "fell back"
except Exception as e: out["unreachable"] = "refused"
print("RESULT" + json.dumps(out))
'''


@pytest.fixture(scope="module")
def r():
    env = {**os.environ, "PYTHONPATH": os.getcwd()}
    done = subprocess.run([sys.executable, "-c", SCRIPT], capture_output=True, text=True, timeout=240, env=env)
    line = next((x for x in done.stdout.splitlines() if x.startswith("RESULT")), None)
    assert line, done.stdout[-1500:] + done.stderr[-3000:]
    return json.loads(line[len("RESULT"):])


def test_a_rehearsal_changes_nothing_for_the_site(r):
    assert r["check"][0] == 0 and r["rehearse"][0] == 0, (r["check"], r["rehearse"])
    assert "every row and every value matches" in r["rehearse"][1]
    assert r["writable_after_rehearse"] is True and r["before"] == r["still_old"] == "old"


def test_tables_that_are_not_ours_are_reported_not_lost_silently(r):
    assert any("somebody_elses" in line for line in r["rehearse"][1])


def test_a_failure_halfway_leaves_everything_as_it_was(r):
    assert "RuntimeError" in str(r["broken"][0])
    assert r["writable_after_failure"] is True and r["old_after_failure"] == "old"


def test_the_move_is_exact(r):
    assert r["finish"][0] == 0 and "every row and every value matches" in r["finish"][1], r["finish"]
    assert r["float"] == [["0.30000000000000004", "9007199254740993", True]]
    assert r["messages"] == [[1299]] and r["name"] is True and r["files_equal"] is True
    assert r["dropped_rows"] == [[0]], "rows deleted since the rehearsal must not come back"


def test_afterwards_only_the_new_database_is_written_to(r):
    assert r["after"] == "new" and r["writable_after_finish"] is False
    assert r["app"] is True, r["app"]
    assert r["old_untouched"] == [["Renamed"]]


def test_a_finished_move_cannot_be_repeated_over_newer_data(r):
    assert r["again"][0] == 2


def test_it_can_be_undone(r):
    assert r["undo"][0] == 0 and r["writable_after_undo"] is True and r["after_undo"] == "old"


def test_an_unreachable_database_never_means_use_the_old_one(r):
    assert r["unreachable"] == "refused"
