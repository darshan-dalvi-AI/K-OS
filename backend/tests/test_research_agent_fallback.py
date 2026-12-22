"""The Research Agent must still answer when DuckDuckGo refuses the server.

Found on the live site: every research question answered "Live web search is
unreachable from this environment" - DuckDuckGo's Instant Answer API no longer
answers requests from cloud hosting, while Wikipedia answers the same server.
"""
from types import SimpleNamespace

import httpx

from app.agents import research_agent
from app.agents.research_agent import ResearchAgent
from app.core.database import SessionLocal


class _Resp:
    def __init__(self, status, payload=None):
        self.status_code = status
        self._payload = payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("x", request=httpx.Request("GET", "https://x"), response=httpx.Response(self.status_code))

    def json(self):
        if self._payload is None:
            raise ValueError("not JSON")
        return self._payload


def _web(ddg_works: bool, wiki_works: bool):
    def get(url, params=None, headers=None, **_k):
        assert headers and "User-Agent" in headers, "Wikipedia refuses requests without a User-Agent"
        if "duckduckgo" in url:
            return _Resp(202) if not ddg_works else _Resp(200, {"AbstractText": "From DDG.", "AbstractURL": "https://ddg.example", "AbstractSource": "DDG"})
        if not wiki_works:
            return _Resp(503)
        if "w/api.php" in url:
            return _Resp(200, {"query": {"search": [{"title": "PostgreSQL"}]}})
        return _Resp(200, {"title": "PostgreSQL", "extract": "PostgreSQL is a free and open-source relational database.",
                           "content_urls": {"desktop": {"page": "https://en.wikipedia.org/wiki/PostgreSQL"}}})
    return get


def _agent():
    return ResearchAgent(SessionLocal(), SimpleNamespace(id="u", org_id=None, role="admin"))


def test_falls_back_to_wikipedia_when_duckduckgo_refuses(monkeypatch):
    monkeypatch.setattr(httpx, "get", _web(ddg_works=False, wiki_works=True))
    out = _agent()._run("What is PostgreSQL?")
    assert "relational database" in out.answer
    assert any("wikipedia.org/wiki/PostgreSQL" in c.section for c in out.citations)
    assert "unreachable" not in out.answer


def test_uses_duckduckgo_when_it_answers(monkeypatch):
    monkeypatch.setattr(httpx, "get", _web(ddg_works=True, wiki_works=True))
    out = _agent()._run("anything")
    assert "From DDG." in out.answer


def test_says_so_plainly_when_nothing_answers(monkeypatch):
    monkeypatch.setattr(httpx, "get", _web(ddg_works=False, wiki_works=False))
    out = _agent()._run("What is PostgreSQL?")
    assert out.confidence <= 20 and "couldn't find" in out.answer


def test_a_title_with_a_slash_is_requested_as_one_page(monkeypatch):
    """Live: "What is ISO 27001?" found nothing. Every match is titled
    "ISO/IEC ...", and the raw slash made Wikipedia look for another page."""
    asked = []

    def get(url, params=None, headers=None, **_k):
        if "duckduckgo" in url:
            return _Resp(202)
        if "w/api.php" in url:
            return _Resp(200, {"query": {"search": [{"title": "ISO/IEC 27001"}]}})
        asked.append(url)
        return _Resp(200, {"title": "ISO/IEC 27001", "extract": "An information security standard."})

    monkeypatch.setattr(httpx, "get", get)
    out = _agent()._run("What is ISO 27001?")
    assert asked == ["https://en.wikipedia.org/api/rest_v1/page/summary/ISO%2FIEC_27001"]
    assert "information security standard" in out.answer
