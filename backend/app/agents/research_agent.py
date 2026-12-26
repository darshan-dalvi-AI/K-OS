"""Research Agent — live web lookup with citations.

Sources, in order: the DuckDuckGo Instant Answer API, then Wikipedia's public
search API. On the live server DuckDuckGo stopped answering requests from
cloud hosting (an empty or non-JSON reply), so every research question ended
in "Live web search is unreachable" — while Wikipedia answers the same server
normally. Both are asked with an identifying User-Agent, which Wikipedia
requires. When a language model is available the findings are summarised in a
few sentences with numbered citations; otherwise the extracts are shown as
they are.
"""
import logging
from urllib.parse import quote

from app.agents.base import AgentResult, BaseAgent
from app.schemas import Citation

log = logging.getLogger("eaios.research")

UA = {"User-Agent": "K-OS research agent/1.0 (https://app--k-os--bysjfqj4xb8r.code.run; enterprise knowledge OS)"}
TIMEOUT = 10


def _duckduckgo(query: str) -> list[tuple[str, str, str]]:
    """[(title, url, text)] from the Instant Answer API; [] if it has nothing or fails."""
    import httpx

    try:
        r = httpx.get("https://api.duckduckgo.com/",
                      params={"q": query, "format": "json", "no_html": 1, "skip_disambig": 1},
                      headers=UA, timeout=TIMEOUT, follow_redirects=True)
        r.raise_for_status()
        data = r.json()
    except Exception as exc:  # noqa: BLE001 — blocked, rate limited or not JSON
        log.info("DuckDuckGo unavailable for research: %s", type(exc).__name__)
        return []
    found: list[tuple[str, str, str]] = []
    abstract = (data.get("AbstractText") or "").strip()
    if abstract:
        found.append((data.get("AbstractSource") or "Source", data.get("AbstractURL") or "", abstract))
    for topic in data.get("RelatedTopics", [])[:4]:
        if isinstance(topic, dict) and topic.get("Text"):
            found.append((topic["Text"][:60], topic.get("FirstURL") or "", topic["Text"]))
    return found


def _page_name(title: str) -> str:
    return quote(title.replace(" ", "_"), safe="")


def _wikipedia(query: str, limit: int = 3) -> list[tuple[str, str, str]]:
    """[(title, url, extract)] for the best Wikipedia matches; [] on failure."""
    import httpx

    try:
        r = httpx.get("https://en.wikipedia.org/w/api.php",
                      params={"action": "query", "list": "search", "srsearch": query, "srlimit": limit,
                              "format": "json", "utf8": 1},
                      headers=UA, timeout=TIMEOUT)
        r.raise_for_status()
        titles = [hit["title"] for hit in r.json().get("query", {}).get("search", [])]
    except Exception as exc:  # noqa: BLE001
        log.info("Wikipedia search unavailable for research: %s", type(exc).__name__)
        return []
    found: list[tuple[str, str, str]] = []
    for title in titles:
        try:
            # Encoded in full: a slash left in "ISO/IEC 27001" reads as another
            # path segment, and every page about an ISO/IEC standard was "not found".
            s = httpx.get("https://en.wikipedia.org/api/rest_v1/page/summary/" + _page_name(title),
                          headers=UA, timeout=TIMEOUT)
            s.raise_for_status()
            page = s.json()
        except Exception:  # noqa: BLE001 — skip one page, keep the rest
            continue
        extract = (page.get("extract") or "").strip()
        if extract:
            url = (page.get("content_urls", {}).get("desktop", {}) or {}).get("page") or \
                "https://en.wikipedia.org/wiki/" + _page_name(title)
            found.append((page.get("title") or title, url, extract))
    return found


def _summarise(task: str, findings: list[tuple[str, str, str]]) -> str | None:
    from app.llm.provider import NO_MODEL_PREFIX, PROVIDER_DOWN_PREFIX, get_llm, safe_complete

    if get_llm().name == "mock":
        return None          # the offline engine would only paraphrase the extracts back
    sources = "\n\n".join(f"[{i}] {title}: {text[:1200]}" for i, (title, _u, text) in enumerate(findings, 1))
    answer = safe_complete(
        "You are the Research Agent. Answer the question in 3-6 sentences using ONLY the numbered "
        "sources. Cite them inline like [1]. If the sources do not answer it, say so.",
        f"CONTEXT:\n{sources}\n\nQUESTION: {task}",
    ).strip()
    if not answer or answer.startswith((NO_MODEL_PREFIX, PROVIDER_DOWN_PREFIX)):
        return None
    return answer


class ResearchAgent(BaseAgent):
    id = "research"
    name = "Research Agent"
    description = "Performs live internet lookups, summarizes findings, and returns source citations."
    capabilities = ["Web search", "News lookup", "Source citations", "Fact verification"]

    def _run(self, task: str) -> AgentResult:
        findings = _duckduckgo(task) or _wikipedia(task)
        if not findings:
            return AgentResult(
                answer=f"I couldn't find anything on the web for “{task}” right now: the search services "
                       "did not answer or had no results. Try a more specific question, or ask again shortly.",
                confidence=15,
            )
        citations = [Citation(doc_id="web", title=title[:80], section=url, score=round(0.9 - 0.1 * i, 2))
                     for i, (title, url, _t) in enumerate(findings) if url]
        summary = None
        try:
            summary = _summarise(task, findings)
        except Exception:  # noqa: BLE001 — the raw findings still answer
            log.warning("research summary failed", exc_info=True)
        if summary:
            return AgentResult(answer=summary, citations=citations, confidence=75)
        parts = [f"[{i}] {title}: {text}" for i, (title, _u, text) in enumerate(findings, 1)]
        return AgentResult(answer="\n\n".join(parts), citations=citations, confidence=65)
