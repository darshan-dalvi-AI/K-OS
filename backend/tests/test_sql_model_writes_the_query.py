"""The SQL agent must answer the question asked, not a shortcut for part of it.

Found on the live site: "From the ready invoices table, which clients have
status Overdue?" returned every row. Keyword shortcuts written for offline
mode ran before the model, always - so naming a table or document threw the
rest of the question away. "How many invoices in the register are overdue?"
counted all of them, and "Tell me about overdue invoices" returned a
worksheet called "About".
"""
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from _feature_helpers import signup
from app.agents.sql_agent import SQLAgent, _extract_select, _plain_count
from app.core.database import SessionLocal
from app.llm import provider
from app.main import app
from app.models import DataTable, User

CSV = "client,amount,status\nAcme,1200,Paid\nBeta,800,Overdue\nGamma,500,Overdue\n"


class _Model:
    name = "openai"
    model = "some/model"

    def __init__(self, reply):
        self.reply, self.asked = reply, []

    def complete(self, system, prompt):
        self.asked.append(prompt)
        return self.reply


@pytest.fixture()
def agent():
    book = Workbook()
    book.active.title = "About"
    for row in (["item", "detail"], ["Purpose", "Invoices"], ["Owner", "Finance"]):
        book.active.append(row)
    buf = BytesIO()
    book.save(buf)
    with TestClient(app) as c:
        _, h, j = signup(c)
        for name, body in (("Ready_Invoices.csv", CSV.encode()), ("Metrics.xlsx", buf.getvalue())):
            r = c.post("/api/documents/upload", headers=h, files={"file": (name, body, "application/octet-stream")})
            assert r.status_code == 201, r.text
    with SessionLocal() as db:
        db.info["org_id"] = j["org"]["id"]
        yield SQLAgent(db, db.get(User, j["user"]["id"]))


def _invoices(agent):
    return next(t.table_name for t in agent.db.query(DataTable).all() if "Invoices" in t.doc_title)


def test_the_model_is_asked_even_when_the_question_names_the_table(agent, monkeypatch):
    model = _Model(f"SELECT client FROM {_invoices(agent)} WHERE status = 'Overdue'")
    monkeypatch.setattr(provider, "get_llm", lambda: model)
    out = agent.answer("From the ready invoices table, which clients have status Overdue?")
    assert model.asked, "a shortcut answered instead of the model"
    assert sorted(r[0] for r in out.rows) == ["Beta", "Gamma"]


def test_a_count_with_a_condition_is_not_the_total(agent, monkeypatch):
    model = _Model(f"SELECT COUNT(*) AS n FROM {_invoices(agent)} WHERE status = 'Overdue'")
    monkeypatch.setattr(provider, "get_llm", lambda: model)
    assert agent.answer("How many of the ready invoices are overdue?").rows == [[2]]


def test_offline_shows_rows_rather_than_a_wrong_total(agent):
    assert agent.answer("How many ready invoices are there?").rows == [[3]]
    conditional = agent.answer("How many ready invoices are overdue?")
    assert "COUNT" not in conditional.sql and len(conditional.rows) == 3


def test_a_sheet_called_about_does_not_answer_every_question_with_about(agent):
    assert agent._data_table_heuristic("tell me about overdue payments") is None


def test_no_query_is_said_plainly(agent, monkeypatch):
    monkeypatch.setattr(provider, "get_llm", lambda: _Model("I cannot answer that from this schema."))
    out = agent.answer("What is the weather in Pune?")
    assert out.sql == "" and out.rows == [] and "couldn't turn that into" in out.warning
    assert "```" not in agent._run("What is the weather in Pune?").answer


@pytest.mark.parametrize("raw", [
    "SELECT a FROM t", "```sql\nSELECT a FROM t\n```", "sql\nSELECT a FROM t",
    "Here is the query:\n```sql\nSELECT a FROM t\n```\nIt lists a.",
])
def test_sql_is_found_in_any_reply_shape(raw):
    assert _extract_select(raw) == "SELECT a FROM t"


def test_plain_counts_are_recognised():
    assert _plain_count("how many documents do we have?", "documents")
    assert not _plain_count("how many documents failed to index?", "documents")
    assert not _plain_count("how many p1 tickets did users raise?", "users")


def test_the_instructions_hold_no_real_date_to_copy():
    """Live: "Tell me about overdue invoices" came back filtered to October
    2026 - the month used as an example in the prompt. One of the two overdue
    invoices was silently missing."""
    import re

    from app.agents.sql_agent import SYSTEM

    assert not re.search(r"\b20\d\d\b", SYSTEM)
    assert "Filter ONLY on what the question asks for" in SYSTEM
