"""Startup's schema work, against a real PostgreSQL.

The suite runs on SQLite, where all of this is skipped — which is how one
failing table could cancel the hardening of every other table on the live
database while the log said "hardened". Needs ``pip install pgserver`` (a
PostgreSQL in a wheel); skipped where that is missing.
"""
import json
import os
import subprocess
import sys

import pytest

pytest.importorskip("pgserver")

SCRIPT = r'''
import json, os, sys, tempfile, pgserver
db = pgserver.get_server(tempfile.mkdtemp())
os.environ["DATABASE_URL"] = db.get_uri().replace("postgresql://", "postgresql+psycopg2://")
from sqlalchemy import event, text
from app.core import database as d
n, out = [0], {}
event.listen(d.engine, "before_cursor_execute", lambda *a: n.__setitem__(0, n[0] + 1))

def count(fn):
    n[0] = 0
    fn()
    return n[0]

def boot():
    d._migrated_urls.clear()
    d.init_db()

def ask(sql):
    with d.engine.connect() as c:
        return c.execute(text(sql)).scalar()

def run(*sql):
    with d.engine.begin() as c:
        for s in sql:
            c.execute(text(s))

boot()
run("CREATE ROLE anon NOLOGIN", "CREATE ROLE authenticated NOLOGIN",
    "GRANT ALL ON ALL TABLES IN SCHEMA public TO anon, authenticated")
d.harden_public_schema(); d.setup_sql_agent_rls()
out["second_boot"] = [count(boot), count(d.harden_public_schema), count(d.setup_sql_agent_rls)]

# drift, plus a table that vanishes between being listed and being closed
run("ALTER TABLE tasks DROP COLUMN due_date", "ALTER TABLE users DROP CONSTRAINT ck_users_role",
    "GRANT SELECT ON users TO authenticated", "CREATE TABLE dt_new_1 (a int)", "GRANT SELECT ON dt_new_1 TO anon",
    "DROP POLICY eaios_agent_read ON tasks",
    "CREATE POLICY eaios_agent_read ON tasks FOR SELECT TO eaios_restricted USING (true)")
real, first = d._exposed_tables, [True]
def listed(conn, roles):
    names = real(conn, roles)
    return ["aaa_dropped_meanwhile"] + names if first and first.pop() else names
d._exposed_tables = listed
boot(); d.harden_public_schema(); out["rls"] = d.setup_sql_agent_rls()
out["due_date"] = ask("SELECT count(*) FROM information_schema.columns WHERE table_name='tasks' AND column_name='due_date'")
out["role_check"] = ask("SELECT count(*) FROM pg_constraint WHERE conname='ck_users_role'")
out["users_open"] = ask("SELECT has_table_privilege('authenticated','users','SELECT')")
out["new_open"] = ask("SELECT has_table_privilege('anon','dt_new_1','SELECT')")
out["tasks_policy"] = ask("SELECT qual FROM pg_policies WHERE tablename='tasks'")
print("RESULT" + json.dumps(out))
'''


@pytest.fixture(scope="module")
def result():
    env = {**os.environ, "PYTHONPATH": os.getcwd()}
    done = subprocess.run([sys.executable, "-c", SCRIPT], capture_output=True, text=True, timeout=120, env=env)
    line = next((x for x in done.stdout.splitlines() if x.startswith("RESULT")), None)
    assert line, done.stderr[-2000:]
    return json.loads(line[len("RESULT"):])


def test_an_ordinary_boot_is_a_few_dozen_queries(result):
    """Each one is an ocean crossing; it used to be about 600."""
    assert sum(result["second_boot"]) < 60, result["second_boot"]


def test_drift_is_repaired(result):
    assert result["due_date"] == 1 and result["role_check"] == 1


def test_one_vanished_table_does_not_leave_the_rest_open(result):
    assert result["users_open"] is False and result["new_open"] is False


def test_a_policy_that_lets_everyone_in_is_replaced(result):
    assert result["rls"] is True
    assert "current_setting" in result["tasks_policy"]
