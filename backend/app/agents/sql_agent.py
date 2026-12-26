"""SQL Agent — natural language → validated, read-only SQL.

Defense in depth: single-statement check, SELECT-only allowlist, keyword
blocklist, forced LIMIT, and execution inside the request's own session."""
import logging
import re

from sqlalchemy import text

from app.core.config import settings
from app.agents.base import AgentResult, BaseAgent
from app.core.database import Base, disable_rls, engine, rls_enabled
from app.llm.provider import safe_complete
from app.schemas import SQLOut

FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|attach|pragma|grant|revoke|replace|vacuum)\b", re.I
)
log = logging.getLogger("eaios.sql")

MAX_ROWS = 50
MAX_SQL_RETRIES = 2  # reflection loop: error → LLM rewrite → retry

# ── multi-tenant isolation for raw SQL ───────────────────────────
# The ORM auto-filter (core.database) only scopes ORM select() statements;
# it CANNOT see raw text() SQL. So the SQL agent gets its own guard: every
# tenant table referenced is transparently rewritten into an org-scoped
# subquery, and anything the guard can't prove is isolated is rejected
# (fail-closed). Result: a user in one workspace can never read another's rows.
# Seed list, kept explicit so the intent is readable and greppable. The guard
# does NOT rely on it alone: tenant_tables() below unions this with every table
# the models declare with an org_id, so a table added later is scoped from the
# moment it exists rather than the moment someone remembers to edit this set.
TENANT_TABLES = {
    "users", "documents", "chunks", "conversations", "messages", "agent_runs",
    "memory_entries", "audit_logs", "entities", "entity_edges", "entity_mentions",
    "workflows", "workflow_runs", "data_tables", "graph_checkpoints",
    "custom_agents", "connectors", "saved_charts", "tasks", "usage_events",
    "projects", "project_files", "file_versions",
    "blobs", "commits", "commit_files",
}


def tenant_tables() -> set[str]:
    """Every table the guard must scope: the seed set above, plus anything the
    models carry an ``org_id`` on. Derived at call time so a newly added tenant
    table can never be silently unprotected."""
    try:
        from app import models  # noqa: F401 — ensures metadata is populated
        derived = {t.name for t in Base.metadata.tables.values() if "org_id" in t.columns}
    except Exception:  # noqa: BLE001 — fall back to the explicit set
        derived = set()
    return TENANT_TABLES | derived


SENSITIVE_DENY = {
    "organizations",                       # the tenant registry itself
    "password_resets", "workflow_hooks",   # credentials, even hashed
    # Personal by promise: a private note is "only you — not admins, not the
    # AI", and the SQL agent answers any colleague. Scores and preferences too.
    "notes", "quiz_attempts", "user_settings",
}
# Credential material. The agent answers ANY signed-in member, so before this
# an employee could ask for "users with their hashed_password" and receive every
# colleague's password hash for offline cracking. These columns are projected
# out of the scoped subquery and refused by name.
SECRET_COLUMNS = {
    "users": {"hashed_password", "verify_code_hash", "verify_expires_at", "verify_attempts", "token_epoch"},
}
_SECRET_NAMES = re.compile(
    r"\b(" + "|".join(sorted({c for cols in SECRET_COLUMNS.values() for c in cols})) + r")\b", re.I)


# Rows that belong to one PERSON, not to the workspace. The agent answers any
# member, so without this a colleague could read your chats, the assistant's
# memories about you, and every question you have asked (agent_runs.input).
# Everyone — admins included — sees only their own. Audit and usage records are
# workspace oversight: admins see all of them, everyone else only their own.
PERSONAL_SCOPE = {
    "conversations": "user_id = :me",
    "messages": "conversation_id IN (SELECT id FROM conversations WHERE user_id = :me AND org_id = :org)",
    "memory_entries": "user_id = :me",
    "agent_runs": "user_id = :me",
}
ADMIN_SCOPE = {
    "audit_logs": "user_id = :me",
    "usage_events": "user_id = :me",
}


def _safe_columns(table: str) -> str:
    """The column list for a scoped subquery: everything except secrets."""
    hidden = SECRET_COLUMNS.get(table.lower())
    if not hidden:
        return "*"
    t = Base.metadata.tables.get(table.lower())
    if t is None:
        return "*"
    return ", ".join(c.name for c in t.columns if c.name not in hidden)
# Tokens that may legally follow a table name (i.e. NOT an alias). Anything
# else after a table (an alias, or a comma-join) means we can't safely inject
# the org filter, so we refuse rather than risk a leak.
_SAFE_FOLLOWERS = {
    "", "where", "group", "order", "limit", "having", "union", "join",
    "inner", "left", "right", "full", "cross", "on", "offset",
}
# Matches FROM/JOIN and the table reference that follows. Deliberately broader
# than "keyword + space + name":
#   * ``\s*`` (not ``\s+``) so ``FROM"users"`` with no space is still seen —
#     otherwise the reference is invisible to the guard and passes UNSCOPED.
#   * group 3 captures a schema qualifier (``public.users``,
#     ``pg_catalog.pg_tables``). A regex cannot scope a qualified name, so the
#     guard rejects any it finds rather than letting it through unscoped.
# Both forms bypassed the previous ``\s+"?name"?`` pattern and leaked every
# other workspace's rows; see tests/test_sql_tenant_isolation.py.
_TABLE_REF = re.compile(
    r'\b(from|join)\b\s*("?[a-zA-Z_]\w*"?)(\s*\.\s*"?[a-zA-Z_]\w*"?)?', re.I)


# Worksheet and table names too general to identify anything on their own.
_GENERIC_TITLE = re.compile(r"^(?:(?:slide|sheet|table|page)[\s\d]*(?:table)?[\s\d]*|about|data|summary|notes?|overview|total|list)$")
_COUNT_WORDS = re.compile(
    r"\b(?:how many|number of|count(?: of)?|total|the|a|an|do|does|did|we|i|you|have|has|had|got|are|is|there|in|of|"
    r"our|my|all|rows?|records?|entries|items|table|sheet|file|please|currently|now|show|me|what|whats|give|and)\b")


def _plain_count(q: str, name: str) -> bool:
    """True for "how many X are there" - and false once the question carries
    anything a bare COUNT(*) would silently ignore ("... are overdue")."""
    if not re.search(r"\bhow many\b|\bcount\b|\bnumber of\b", q):
        return False
    rest = q.replace(name, " ").replace(name.replace("_", " "), " ")
    rest = re.sub(rf"\b{re.escape(name.rstrip('s'))}s?\b", " ", rest)
    return not re.search(r"[a-z0-9]", _COUNT_WORDS.sub(" ", rest))


# The asker's own id, as the model may write it. The value is always bound from
# the signed-in user, so the worst a wrong query can do is ask about the asker.
_ME = re.compile(r"(?<![:\w]):me\b")
_ME_QUOTED = re.compile(r"""(['"]):me\1""")
_ME_RULE = (
    "'I', 'me', 'my' and 'the current user' mean the person asking: write their user id as :me, unquoted, and "
    "never invent an id, name or email for them. Only when they ask for their own tasks, those are the ones WHERE "
    "owner_id = :me OR assignee_id = :me. "
)


def _extract_select(raw: str) -> str:
    """The SELECT in a model reply, with or without code fences or a lead-in."""
    fenced = re.search(r"```(?:\w+)?\s*(select\b.*?)```", raw, re.I | re.S)
    text_ = (fenced.group(1) if fenced else raw).strip().strip("`").strip()
    if text_.lower().startswith("sql"):
        text_ = text_[3:].strip()
    return _ME_QUOTED.sub(":me", text_) if text_.lower().startswith("select") else ""


class _GuardReject(Exception):
    """Raised when a query can't be guaranteed to stay inside one workspace."""

SYSTEM = (
    "You are the SQL Agent. Generate a single read-only SQL SELECT statement for the schema below. "
    "Text values must match the stored values exactly: copy names, codes and date formats from the "
    "'e.g.' examples (dates stored as text are compared as text in that same format, using LIKE 'YYYY-MM%' "
    "with the real year and month when the question names a month). "
    "Filter ONLY on what the question asks for: never add a date, status or other condition it does not "
    "mention. " + _ME_RULE +
    "Always SELECT the columns you GROUP BY, so each number has its label. "
    "Use LIKE with % for partial names. Return ONLY the SQL, no prose, no code fences."
)


class SQLAgent(BaseAgent):
    id = "sql"
    name = "SQL Agent"
    description = "Converts natural language into safe, read-only SQL and executes it against the platform database."
    capabilities = ["NL → SQL generation", "Read-only guardrails", "Schema explanation", "Result tables"]

    # ── public API (used by /agents/sql route) ───────────────────
    def answer(self, question: str) -> SQLOut:
        """Generate → validate → execute, with a self-correcting reflection
        loop: execution errors are fed back to the LLM (traceback included)
        so it can rewrite the query — up to MAX_SQL_RETRIES times — before
        the user ever sees a failure."""
        sql = self._generate(question)
        if not sql:
            return SQLOut(sql="", explanation="No query was run.",
                          warning="I couldn't turn that into a database query. Name the table or column you "
                                  "mean, or ask the Document Agent if the answer is in a document.")
        last_error = ""
        for attempt in range(1 + MAX_SQL_RETRIES):
            problem = self._validate(sql)
            if problem:
                return SQLOut(sql=sql, explanation="Query rejected by safety guardrails.", warning=problem)

            try:
                scoped, params = self._tenant_scope(sql)
            except _GuardReject as rej:
                return SQLOut(sql=sql, explanation="Query rejected by workspace isolation.", warning=str(rej))

            try:
                columns, rows = self._run_query(scoped, params)
                if not rows and attempt == 0:
                    retry = self._retry_empty(question, sql)
                    if retry is not None:
                        return retry
                corrected = f" Self-corrected after {attempt} failed attempt(s)." if attempt else ""
                return SQLOut(
                    sql=sql,
                    explanation=f"Returned {len(rows)} row(s) across {len(columns)} column(s). "
                                f"Read-only guardrails enforced (SELECT-only, LIMIT {MAX_ROWS}).{corrected}",
                    columns=columns,
                    rows=rows,
                )
            except Exception as exc:  # noqa: BLE001
                self.db.rollback()  # a failed execute leaves the session in a dead transaction
                last_error = str(exc)[:300]
                fixed = self._reflect(question, sql, last_error)
                if not fixed or fixed == sql:
                    break
                sql = fixed

        # The raw database error can expose schema details, so the caller sees
        # a generic note while the full text stays in the server log.
        from app.core import errors
        safe = errors.redact(last_error)[:180] if settings.SQL_SHOW_DB_ERRORS else \
            "The query could not be executed. Try rephrasing the question."
        log.warning("sql agent failed after retries: %s", errors.redact(last_error)[:400])
        return SQLOut(sql=sql, explanation="Execution failed (after self-correction attempts).", warning=safe)

    def _run_query(self, scoped: str, params: dict) -> tuple[list, list]:
        """Execute the guard-scoped query and return (columns, rows).

        On Postgres the query runs *as* ``eaios_restricted`` inside its own
        transaction, with ``eaios.org_id`` set to the caller's workspace, so
        Row-Level Security filters every row to that workspace — a second, non-
        bypassable enforcement of the isolation the regex guard also applies.
        A separate connection keeps the role switch off the request session; the
        read-only transaction is discarded, resetting the role. If RLS isn't
        available (SQLite, or setup failed) it falls back to the request session,
        where the guard is still the control.
        """
        org_id = self.db.info.get("org_id")
        if rls_enabled() and org_id:
            with engine.connect() as conn:
                trans = conn.begin()
                try:
                    conn.execute(text("SET LOCAL ROLE eaios_restricted"))
                except Exception as exc:  # noqa: BLE001 — the role is unusable here, not the query
                    trans.rollback()
                    disable_rls(str(exc))
                else:
                    try:
                        conn.execute(text("SELECT set_config('eaios.org_id', :o, true)"),
                                     {"o": str(org_id)})
                        result = conn.execute(text(scoped), params)
                        columns = list(result.keys())
                        rows = [[_cell(v) for v in row] for row in result.fetchmany(MAX_ROWS)]
                        return columns, rows
                    finally:
                        trans.rollback()      # read-only: discarding it also resets the role
        result = self.db.execute(text(scoped), params)
        return list(result.keys()), [[_cell(v) for v in row] for row in result.fetchmany(MAX_ROWS)]

    def _retry_empty(self, question: str, sql: str) -> SQLOut | None:
        """A query that runs but finds nothing usually filtered on a value
        written differently from the data ('Orion Motors' for 'Orion Motors
        Ltd.', 'Oct 2026' for '2026-10-08'). Ask once for a rewrite against
        the example values; keep it only if it validates, stays in the
        workspace and actually returns rows. Otherwise the honest empty result
        stands. No-op on the mock provider."""
        from app.llm.provider import get_llm

        if get_llm().name == "mock":
            return None
        try:
            raw = safe_complete(
                "You are the SQL Agent's self-check. Your query ran but returned no rows. If a filter value "
                "does not match how the data is stored (see the 'e.g.' examples), rewrite the query. " + _ME_RULE +
                "Return ONLY one read-only SELECT statement — no prose, no fences.",
                f"SCHEMA:\n{schema_description(self.db)}\n\nQUESTION: {question}\n\n"
                f"QUERY THAT RETURNED 0 ROWS:\n{sql}\n\nRewritten SQL:",
            )
            fixed = _extract_select(raw)
            if not fixed or fixed == sql or self._validate(fixed):
                return None
            scoped, params = self._tenant_scope(fixed)
            columns, rows = self._run_query(scoped, params)
        except Exception:  # noqa: BLE001 — the first (empty) answer is still valid
            self.db.rollback()
            return None
        if not rows:
            return None
        return SQLOut(
            sql=fixed,
            explanation=f"Returned {len(rows)} row(s) across {len(columns)} column(s). "
                        f"Read-only guardrails enforced (SELECT-only, LIMIT {MAX_ROWS}). "
                        "Re-checked the filter values after the first query found nothing.",
            columns=columns,
            rows=rows,
        )

    def _reflect(self, question: str, failed_sql: str, error: str) -> str | None:
        """Reflection loop: ask the LLM to repair its own query. No-op on mock."""
        from app.llm.provider import get_llm

        if get_llm().name == "mock":
            return None
        try:
            raw = safe_complete(
                "You are the SQL Agent's self-correction step. The SQL you wrote failed. "
                "Fix it. " + _ME_RULE + "Return ONLY the corrected single read-only SELECT statement — no prose, no fences.",
                f"SCHEMA:\n{schema_description(self.db)}\n\nQUESTION: {question}\n\n"
                f"FAILED SQL:\n{failed_sql}\n\nDATABASE ERROR:\n{error}\n\nCorrected SQL:",
            )
            return _extract_select(raw) or None
        except Exception:  # noqa: BLE001
            return None

    def _run(self, task: str) -> AgentResult:
        out = self.answer(task)
        if out.warning and not out.sql:
            return AgentResult(answer=out.warning, confidence=20)
        if out.warning:
            return AgentResult(answer=f"SQL blocked or failed: {out.warning}\n\n```sql\n{out.sql}\n```", confidence=30)
        preview = "\n".join(" | ".join(str(v) for v in row) for row in out.rows[:8])
        answer = (
            f"I generated and executed this query:\n\n```sql\n{out.sql}\n```\n\n"
            f"{out.explanation}\n\n{' | '.join(out.columns)}\n{preview}"
        )
        return AgentResult(answer=answer, confidence=85)

    # ── generation ───────────────────────────────────────────────
    def _generate(self, question: str) -> str:
        """The model writes the query. The keyword shortcuts below are for when
        there is no model to ask.

        They used to run first, always. Any question that named a table or
        document was answered by a template that ignored the rest of it: "How
        many invoices in the invoices register are overdue?" counted every
        invoice, and "Tell me about overdue invoices" returned a worksheet
        called "About". Confident, well-formatted and wrong."""
        from app.llm.provider import get_llm

        q = question.lower()
        if get_llm().name != "mock":
            raw = safe_complete(SYSTEM, f"SCHEMA:\n{schema_description(self.db)}\n\nQUESTION: {question}")
            # No query (the model declined, or the provider is down) and no
            # shortcut either: "" makes answer() say so, instead of running
            # an unrelated query and presenting it as the answer.
            return _extract_select(raw) or self._data_table_heuristic(q) or self._heuristic(q) or ""
        return (self._data_table_heuristic(q) or self._heuristic(q)
                or "SELECT doc_type, COUNT(*) AS total FROM documents GROUP BY doc_type")

    def _data_table_heuristic(self, q: str) -> str | None:
        """Offline only: a question that names an uploaded table or document
        gets that table. A count is returned only for a plain "how many rows";
        with any condition in the question the rows are shown instead, because
        an unfiltered total would be a wrong answer rather than a partial one."""
        from app.models import DataTable

        try:
            for dt in self.db.query(DataTable).order_by(DataTable.created_at.desc()).limit(50):
                for name in (dt.table_name.lower(), dt.doc_title.lower(), dt.title.lower()):
                    if not name or _GENERIC_TITLE.match(name) or not re.search(rf"(?<!\w){re.escape(name)}(?!\w)", q):
                        continue
                    if _plain_count(q, name):
                        return f'SELECT COUNT(*) AS total FROM "{dt.table_name}"'
                    return f'SELECT * FROM "{dt.table_name}" LIMIT 20'
        except Exception:  # noqa: BLE001 — heuristic only
            return None
        return None

    def _heuristic(self, q: str) -> str | None:
        """Offline only: templates for the most common analytical asks."""
        table = next((t for t in ("users", "documents", "conversations", "messages", "agent_runs", "audit_logs") if t.rstrip("s") in q or t in q), None)
        if table and _plain_count(q, table):
            return f"SELECT COUNT(*) AS total FROM {table}"
        if table == "documents" and ("type" in q or "by" in q):
            return "SELECT doc_type, COUNT(*) AS total FROM documents GROUP BY doc_type ORDER BY total DESC"
        if table == "users" and "role" in q:
            return "SELECT role, COUNT(*) AS total FROM users GROUP BY role"
        if table == "agent_runs":
            return "SELECT agent, COUNT(*) AS runs, AVG(duration_ms) AS avg_ms FROM agent_runs GROUP BY agent ORDER BY runs DESC"
        if ("recent" in q or "latest" in q or "last" in q) and table:
            return f"SELECT * FROM {table} ORDER BY created_at DESC LIMIT 10"
        if table:
            return f"SELECT * FROM {table} LIMIT 20"
        return None

    # ── multi-tenant isolation ───────────────────────────────────
    def _tenant_scope(self, sql: str):
        """Rewrite raw SQL so it can only touch the caller's own workspace.

        Returns (sql, params). When no org context is active (system/single-
        tenant paths) the query is returned unchanged. Otherwise every tenant
        table is replaced by ``(SELECT * FROM t WHERE org_id = :org) AS t`` and
        anything that can't be safely scoped is rejected via ``_GuardReject``."""
        org_id = self.db.info.get("org_id")
        me = {"me": self.user.id} if _ME.search(sql) else {}
        if not org_id:
            return sql, me

        scoped_tables = tenant_tables()

        # dt_* tables the caller legitimately owns (this query is ORM-scoped,
        # so it already only returns THIS workspace's extracted tables).
        allowed_dt = set()
        try:
            from app.models import DataTable
            allowed_dt = {name for (name,) in self.db.query(DataTable.table_name).all()}
        except Exception:  # noqa: BLE001
            pass

        # Collect edits by position, then apply right-to-left so offsets stay
        # valid and injected text is never re-scanned (handles self-joins).
        edits = []
        for m in _TABLE_REF.finditer(sql):
            # A schema-qualified reference (public.users, pg_catalog.pg_tables)
            # cannot be scoped by rewriting the bare name, so refuse it. The app's
            # own queries never qualify — schema_description() lists bare names —
            # so this rejects only evasion, never legitimate use.
            if m.group(3):
                raise _GuardReject(
                    "Schema-qualified table names aren't allowed in workspace-scoped queries.")
            table = m.group(2).strip('"')
            tl = table.lower()
            if tl in SENSITIVE_DENY:
                raise _GuardReject(f"The '{table}' table isn't available in workspace-scoped queries.")
            if tl.startswith("dt_"):
                if table not in allowed_dt:
                    raise _GuardReject(f"Table '{table}' isn't in your workspace.")
                continue  # owned extracted table — safe as-is
            if tl not in scoped_tables:
                continue  # non-tenant / unknown table — nothing to scope
            # Refuse if an alias or comma-join follows (can't inject safely).
            rest = sql[m.end():].lstrip()
            nxt = re.match(r'([),;]|\w+)', rest)
            follower = (nxt.group(1) if nxt else "").lower()
            if follower == ",":
                raise _GuardReject("Comma joins aren't supported for workspace-scoped queries — use explicit JOIN.")
            if follower not in _SAFE_FOLLOWERS and follower not in (")", ";"):
                raise _GuardReject("Query is too complex to guarantee workspace isolation — please simplify (avoid table aliases).")
            where = "org_id = :org"
            extra = PERSONAL_SCOPE.get(tl) or (ADMIN_SCOPE.get(tl) if getattr(self.user, "role", "") != "admin" else None)
            if extra:
                where += f" AND {extra}"
            edits.append((m.start(), m.end(),
                          f"{m.group(1)} (SELECT {_safe_columns(tl)} FROM {table} WHERE {where}) AS {table}"))

        out = sql
        for start, end, repl in reversed(edits):
            out = out[:start] + repl + out[end:]
        if not edits:
            return out, me
        params = {"org": org_id}
        if ":me" in out:
            params["me"] = self.user.id
        return out, params

    # ── safety ───────────────────────────────────────────────────
    def _validate(self, sql: str) -> str:
        stripped = sql.strip().rstrip(";")
        if ";" in stripped:
            return "Multiple statements are not allowed."
        if not stripped.lower().startswith("select"):
            return "Only SELECT statements are permitted."
        if FORBIDDEN.search(stripped):
            return "Statement contains a forbidden keyword."
        if "--" in stripped or "/*" in stripped:
            return "Comments are not allowed."
        if _SECRET_NAMES.search(stripped):
            return "Password and verification data can't be queried."
        return ""


def schema_description(db=None) -> str:
    lines = []
    for table in Base.metadata.sorted_tables:
        if table.name in SENSITIVE_DENY:
            continue
        hidden = SECRET_COLUMNS.get(table.name, set())
        cols = ", ".join(f"{c.name} {c.type}" for c in table.columns if c.name not in hidden)
        lines.append(f"{table.name}({cols})")

    # structured tables extracted from uploaded documents (advanced parsing):
    # physical dt_* tables the LLM can target directly
    if db is not None:
        try:
            import json

            from app.models import DataTable

            for dt in db.query(DataTable).order_by(DataTable.created_at.desc()).limit(25):
                spec = json.loads(dt.columns or "[]")
                cols = ", ".join(f"{c['name']} {c['type']}" for c in spec)
                lines.append(f"{dt.table_name}({cols})  -- '{dt.title}' extracted from document '{dt.doc_title}'")
                examples = _column_examples(db, dt.table_name, spec)
                if examples:
                    lines.append(f"    e.g. {examples}")
        except Exception:  # noqa: BLE001 — schema listing must never fail
            pass
    return "\n".join(lines)


_DT_NAME = re.compile(r"^dt_[a-z0-9_]{1,60}$")


def _column_examples(db, table_name: str, spec: list[dict]) -> str:
    """Up to three real values per text column of an extracted table.

    Without them the model guesses how values are written and filters on
    'Orion Motors' when the data says 'Orion Motors Ltd.', or on 'Oct 2026'
    when dates are stored as '2026-10-08' — the query runs, finds nothing,
    and the answer is wrong. The table is one of this workspace's own (the
    DataTable listing is tenant-scoped), so sampling it reveals nothing new.
    """
    if not _DT_NAME.match(table_name or ""):
        return ""
    text_cols = [c["name"] for c in spec if str(c.get("type", "")).upper() not in ("INTEGER", "REAL", "NUMERIC")]
    if not text_cols:
        return ""
    try:
        with db.begin_nested():
            result = db.execute(text(f'SELECT * FROM "{table_name}" LIMIT 40'))
            names = list(result.keys())
            rows = result.fetchall()
    except Exception:  # noqa: BLE001 — examples are a hint, never a failure
        return ""
    parts = []
    for col in text_cols[:12]:
        if col not in names:
            continue
        i = names.index(col)
        seen: list[str] = []
        for row in rows:
            v = row[i]
            if v is None or v == "":
                continue
            v = str(v)[:40].replace("'", "''")
            if v not in seen:
                seen.append(v)
            if len(seen) == 3:
                break
        if seen:
            parts.append(f"{col}: " + " | ".join(f"'{v}'" for v in seen))
    return "; ".join(parts)


def _cell(v):
    return v if isinstance(v, (int, float, bool)) or v is None else str(v)
