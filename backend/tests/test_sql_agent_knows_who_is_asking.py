""""How many tasks do I have?" is about the person asking.

Found on the live site: the model had no way to say who that is, so it wrote
WHERE email = 'current_user_email' and counted nobody's tasks. It now writes
:me, which is always bound to the signed-in user and to nobody else.
"""
import pytest
from fastapi.testclient import TestClient

from _feature_helpers import signup
from app.agents.sql_agent import SQLAgent, _extract_select
from app.core.database import SessionLocal
from app.llm import provider
from app.main import app
from app.models import Task, User

MINE = "SELECT status, COUNT(*) AS n FROM tasks WHERE owner_id = :me OR assignee_id = :me GROUP BY status ORDER BY status"


class _Model:
    name = "openai"
    model = "some/model"

    def __init__(self, *replies):
        self.replies, self.systems = list(replies), []

    def complete(self, system, prompt):
        self.systems.append(system)
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]


@pytest.fixture()
def agent():
    with TestClient(app) as c:
        _, h, j = signup(c)
        for title, status in (("first", "todo"), ("second", "todo"), ("third", "done")):
            assert c.post("/api/tasks", headers=h, json={"title": title, "status": status}).status_code == 201
    with SessionLocal() as db:
        me, org = j["user"]["id"], j["org"]["id"]
        db.info["org_id"] = org
        other = User(email=f"colleague-{me}@x.io", full_name="Colleague", hashed_password="x", org_id=org)
        db.add(other)
        db.commit()
        db.add_all([Task(title="theirs", status="todo", owner_id=other.id, org_id=org),
                    Task(title="given to me", status="doing", owner_id=other.id, assignee_id=me, org_id=org)])
        db.commit()
        yield SQLAgent(db, db.get(User, me))


def test_my_tasks_are_mine_and_not_a_colleagues(agent, monkeypatch):
    monkeypatch.setattr(provider, "get_llm", lambda: _Model(MINE))
    out = agent.answer("How many tasks do I have by status?")
    assert not out.warning
    assert out.rows == [["doing", 1], ["done", 1], ["todo", 2]]


def test_a_quoted_me_still_means_the_asker(agent, monkeypatch):
    assert _extract_select("SELECT id FROM t WHERE a = ':me'") == "SELECT id FROM t WHERE a = :me"
    monkeypatch.setattr(provider, "get_llm", lambda: _Model("SELECT COUNT(*) AS n FROM tasks WHERE owner_id = ':me'"))
    assert agent.answer("How many tasks did I create?").rows == [[3]]


def test_a_failed_query_is_told_about_me_when_it_is_rewritten(agent, monkeypatch):
    model = _Model("SELECT COUNT(*) AS n FROM tasks WHERE nobody = :user_id", "SELECT COUNT(*) AS n FROM tasks WHERE owner_id = ':me'")
    monkeypatch.setattr(provider, "get_llm", lambda: model)
    assert agent.answer("How many tasks did I create?").rows == [[3]]
    assert all(":me" in s for s in model.systems)


def test_without_a_workspace_me_is_still_bound(agent):
    agent.db.info.pop("org_id")
    assert agent._tenant_scope("SELECT 1 WHERE 'x' = :me")[1] == {"me": agent.user.id}


def test_the_router_knows_whose_tasks_go_where():
    from app.agents.orchestrator import ROUTER_SYSTEM

    memory = next(x for x in ROUTER_SYSTEM.splitlines() if x.startswith("- memory"))
    sql = next(x for x in ROUTER_SYSTEM.splitlines() if x.startswith("- sql"))
    assert "my tasks" in sql and "never for their tasks" in memory
