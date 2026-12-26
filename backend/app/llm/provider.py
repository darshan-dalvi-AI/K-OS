"""LLM abstraction. One interface, four backends:

  mock      — deterministic extractive engine, zero dependencies (default dev)
  ollama    — local models (Llama 3, Qwen, Phi-3) via Ollama
  openai    — GPT family
  anthropic — Claude family

The mock engine is genuinely grounded: it extracts and ranks sentences from the
retrieved context, so RAG demos show real citations without any model running."""
import logging
import re
import threading
import time

from app.core.config import settings
from app.core.deployment import public_url

log = logging.getLogger("eaios.llm")
TOKEN = re.compile(r"[a-z0-9]+")

# Opening words of the mock engine's "no model configured" reply. Exported so a
# caller can recognise a non-answer and score its confidence accordingly,
# rather than each agent hard-coding a guess at how confident it feels.
NO_MODEL_PREFIX = "This instance is running the built-in mock engine"
# Opening words when a model IS configured but the provider refused the call.
# The mock notice ("add a cloud API key in Settings") was shown here too, which
# sent an admin looking for a missing key when the real problem was a revoked
# one.
PROVIDER_DOWN_PREFIX = "The AI model is not answering right now"

_OUTAGE_REASON = {
    "credential_rejected": "the AI provider rejected this server's API key. An admin needs to create a new key "
                           "with the provider and replace OPENAI_API_KEY in the server's environment",
    "out_of_credits": "the AI provider account has run out of credits. An admin needs to top it up",
    "model_unavailable": "the configured model is not available. An admin can pick another in Settings > AI Model",
    "rate_limited": "the AI provider is limiting requests. Try again in a minute",
}


def outage_notice(kind: str) -> str:
    reason = _OUTAGE_REASON.get(kind, "the AI provider returned an error. Try again shortly")
    return (f"{PROVIDER_DOWN_PREFIX}: {reason}.\n\n"
            "Search, documents, tables and dashboards keep working, and questions about your "
            "documents are answered from the matching passages.")


class MockLLM:
    name = "mock"

    def complete(self, system: str, prompt: str) -> str:
        context, question = _split_prompt(prompt)
        if "EMAIL" in system.upper():
            return self._email(question, context)
        if "REPORT" in system.upper():
            return self._report(question, context)
        if context:
            return self._grounded_answer(question, context)
        # Deliberately does NOT quote the prompt back. It used to open with
        # 'Here is my take on "<first 120 chars>"', which meant that whenever
        # the prompt failed to parse, the *retrieved document text* was echoed
        # verbatim into the answer — mid-sentence, and confusingly attributed
        # to the assistant. Retrieved context is the user's private material;
        # a fallback message is not the place to reproduce it.
        return (
            f"{NO_MODEL_PREFIX}, so it cannot compose a free-form "
            "answer to that. Connect Ollama or add a cloud API key in Settings to enable full "
            "generative answers.\n\n"
            "Working now without any model: questions answered from uploaded documents, "
            "natural-language SQL, analytics, and report generation."
        )

    def _grounded_answer(self, question: str, context: str) -> str:
        query_terms = set(TOKEN.findall(question.lower()))
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", context) if len(s.strip()) > 30]
        scored = sorted(
            sentences,
            key=lambda s: len(query_terms & set(TOKEN.findall(s.lower()))),
            reverse=True,
        )
        best = [s for s in scored[:4] if query_terms & set(TOKEN.findall(s.lower()))]
        if not best:
            return "The knowledge base does not contain a confident answer to that question. Try rephrasing, or upload the relevant document."
        return "Based on the indexed enterprise documents: " + " ".join(best)

    def _email(self, request: str, context: str) -> str:
        return (
            f"Subject: Regarding {request[:60].rstrip('.')}\n\n"
            "Hi [Name],\n\n"
            f"I hope you're doing well. I'm writing regarding {request.rstrip('.')}. "
            + (f"For context: {context[:220].strip()}… " if context else "")
            + "Please let me know if you need any further details, and I'd be happy to set up a quick call.\n\n"
            "Best regards,\n[Your name]"
        )

    def _report(self, request: str, context: str) -> str:
        body = context[:600].strip() or "No indexed material matched this topic yet — upload source documents to enrich this report."
        return (
            f"# Report: {request[:80]}\n\n"
            f"## Executive Summary\n{body}\n\n"
            "## Key Findings\nThe findings above are extracted verbatim from indexed enterprise sources; "
            "confidence scores and citations accompany each retrieval.\n\n"
            "## Recommended Next Steps\nReview the cited source documents and connect a full LLM provider "
            "for narrative synthesis."
        )


class OllamaLLM:
    name = "ollama"

    def __init__(self, model: str | None = None) -> None:
        self.model = model or settings.OLLAMA_MODEL

    def complete(self, system: str, prompt: str) -> str:
        import httpx

        r = httpx.post(
            f"{settings.OLLAMA_BASE_URL}/api/generate",
            json={"model": self.model, "system": system, "prompt": prompt, "stream": False,
                  "options": {"temperature": settings.TEMPERATURE}},
            timeout=120,
            trust_env=False,
        )
        r.raise_for_status()
        return r.json().get("response", "").strip()


class OpenAILLM:
    """OpenAI-compatible chat API. Works with any compatible endpoint via
    OPENAI_BASE_URL — e.g. **OpenRouter** (https://openrouter.ai/api/v1 — one
    key for GPT, Claude, Gemini, DeepSeek, Qwen, Llama, Phi…), Groq
    (https://api.groq.com/openai/v1), or a local vLLM/llama.cpp server."""

    def __init__(self) -> None:
        base = settings.OPENAI_BASE_URL.rstrip("/")
        self.base_url = base
        self.model = settings.OPENAI_MODEL
        if "openrouter.ai" in base:
            self.name = "openrouter"
        elif "groq.com" in base:
            self.name = "groq"
        elif "openai.com" in base:
            self.name = "openai"
        else:
            self.name = "openai-compatible"

    # The model that last answered, shared across instances so a provider
    # rebuilt by reset_llm() does not have to rediscover it.
    _preferred: str | None = None
    _preferred_since = 0.0
    _PRIMARY_RETRY_SECONDS = 600
    _lock = threading.Lock()

    def chain(self) -> list[str]:
        """Models to try, in order, deduplicated.

        The configured model goes first — but once a fallback has had to
        answer, it is tried first for ten minutes so that every request is not
        paying for a refusal before reaching the model that works. After that
        the primary gets another chance, so a temporary outage heals itself.
        """
        fallbacks = [m.strip() for m in settings.OPENAI_FALLBACK_MODELS.split(",") if m.strip()]
        if not fallbacks and self.name == "openrouter":
            # A deployment configured before fallbacks existed still deserves
            # to keep answering. One general model as a last resort.
            fallbacks = ["openai/gpt-4o-mini"]
        # A ":free" variant is the first thing a provider withdraws, and the
        # paid id of the same model is the closest substitute there is — same
        # weights, same behaviour. Observed: the free Llama 3.3 70B was refused
        # for months while the paid one answered in under half a second.
        derived = [self.model[: -len(":free")]] if self.model.endswith(":free") else []
        order = [self.model, *derived, *fallbacks]
        with OpenAILLM._lock:
            pref, since = OpenAILLM._preferred, OpenAILLM._preferred_since
        if pref and pref != self.model and pref in order \
                and time.time() - since < self._PRIMARY_RETRY_SECONDS:
            order = [pref, *[m for m in order if m != pref]]
        seen: set[str] = set()
        return [m for m in order if not (m in seen or seen.add(m))]

    def complete(self, system: str, prompt: str) -> str:
        """Answer with the first model in the chain that accepts the request."""
        last_exc: Exception | None = None
        for model in self.chain():
            try:
                text = self.complete_one(model, system, prompt)
            except Exception as exc:  # noqa: BLE001 — classified, then the next model is tried
                kind = classify_failure(exc)
                log.warning("model %s refused (%s) — trying the next", model, kind)
                last_exc = exc
                # Every model shares one key. A rejected credential will be
                # rejected for all of them; trying the rest only adds latency.
                if kind == "credential_rejected" and model != self.model:
                    break
                continue
            with OpenAILLM._lock:
                if model != self.model:
                    if OpenAILLM._preferred != model:
                        log.warning("answering with fallback model %s (primary %s refused)",
                                    model, self.model)
                    OpenAILLM._preferred, OpenAILLM._preferred_since = model, time.time()
                elif OpenAILLM._preferred is not None:
                    log.info("primary model %s is answering again", model)
                    OpenAILLM._preferred = None
            self.last_model = model
            return text
        assert last_exc is not None
        raise last_exc

    def complete_one(self, model: str, system: str, prompt: str) -> str:
        """One request to one model. No fallback — the Model Arena relies on that."""
        import httpx

        headers = {"Authorization": f"Bearer {settings.OPENAI_API_KEY}"}
        if self.name == "openrouter":  # attribution headers OpenRouter recommends
            headers["HTTP-Referer"] = public_url()
            headers["X-Title"] = "K-OS"
        r = httpx.post(
            f"{self.base_url}/chat/completions",
            headers=headers,
            json={
                "model": model,
                "temperature": settings.TEMPERATURE,
                # Without a ceiling a single request can generate — and bill
                # for — an unbounded response.
                "max_tokens": settings.LLM_MAX_TOKENS,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            },
            timeout=60,
        )
        r.raise_for_status()
        body = r.json()
        # OpenRouter can answer 200 with an error object instead of choices
        # when an upstream provider fails mid-request.
        if "choices" not in body or not body["choices"]:
            raise RuntimeError(f"no choices in response: {str(body.get('error', body))[:200]}")
        return (body["choices"][0]["message"].get("content") or "").strip()


def classify_failure(exc: Exception) -> str:
    """Name what went wrong with a model call, in terms an operator can act on.

    The old error text said "the credential may be expired" for every refusal,
    which sent a diagnosis in the wrong direction for months: the key was
    fine, the model id behind it had been withdrawn.
    """
    try:
        import httpx
    except ImportError:  # pragma: no cover
        return "unknown"
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code in (401, 403):
            return "credential_rejected"
        if code == 402:
            return "out_of_credits"
        if code in (404, 400, 422):
            return "model_unavailable"
        if code in (408, 429):
            return "rate_limited"
        if code >= 500:
            return "provider_error"
        return f"http_{code}"
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.TransportError):
        return "unreachable"
    return "unknown"


# ── What the model layer is actually doing ───────────────────────────────
# Recorded from real calls, never from a probe. The platform's health check
# requests /api/health every few seconds; a probe there would spend credits
# and rate limit on nothing. A real call is the only honest evidence anyway.
_status_lock = threading.Lock()
_status: dict = {"state": "unknown", "model": None, "error": None, "at": None}


def record_call(ok: bool, model: str | None, error: str | None = None) -> None:
    with _status_lock:
        _status.update(state="ok" if ok else "degraded", model=model, error=None if ok else error,
                       at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))


def llm_status() -> dict:
    """For /api/health: configured vs. actually answering, and why not."""
    llm = get_llm()
    with _status_lock:
        snap = dict(_status)
    if llm.name == "mock":
        snap.update(state="mock", model=None)
    return {
        "provider": llm.name,
        "configured_model": getattr(llm, "model", None),
        "answering_model": snap["model"],
        "state": snap["state"],          # ok | degraded | unknown (no call yet) | mock
        "last_error": snap["error"],
        "last_call_at": snap["at"],
    }


class AnthropicLLM:
    name = "anthropic"

    def complete(self, system: str, prompt: str) -> str:
        import httpx

        r = httpx.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": settings.ANTHROPIC_API_KEY, "anthropic-version": "2023-06-01"},
            json={
                "model": settings.ANTHROPIC_MODEL,
                "max_tokens": settings.LLM_MAX_TOKENS,
                "temperature": settings.TEMPERATURE,
                "system": system,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=60,
        )
        r.raise_for_status()
        return r.json()["content"][0]["text"].strip()


_llm = None
_tags_cache: list[str] | None = None


def reset_llm() -> None:
    """Drop the cached provider so the next call re-detects (hot model swap)."""
    global _llm
    _llm = None
_tags_checked_at = 0.0
TAGS_RETRY_SECONDS = 30  # unreachable Ollama is re-probed, so starting it later self-heals


def ollama_tags(force: bool = False) -> list[str]:
    """Models available on the local Ollama server ([] if unreachable).
    Successful probes are cached; empty results are retried every 30s."""
    global _tags_cache, _tags_checked_at
    stale = not _tags_cache and (time.time() - _tags_checked_at) > TAGS_RETRY_SECONDS
    if _tags_cache is None or force or stale:
        try:
            import httpx

            r = httpx.get(f"{settings.OLLAMA_BASE_URL}/api/tags", timeout=2.5, trust_env=False)
            r.raise_for_status()
            _tags_cache = [m["name"] for m in r.json().get("models", [])]
        except Exception:
            _tags_cache = []
        _tags_checked_at = time.time()
    return _tags_cache


_EMBED_PREFIXES = ("nomic-embed", "mxbai-embed", "bge-", "snowflake-arctic-embed", "all-minilm")
VISION_PREFIXES = ("llava", "moondream", "qwen2-vl", "qwen2.5vl", "qwen2.5-vl", "minicpm-v", "bakllava", "llama3.2-vision")


def _pick_chat_model(tags: list[str]) -> str | None:
    """Prefer the configured model; otherwise first non-embedding, non-vision model."""
    for t in tags:
        if t.split(":")[0] == settings.OLLAMA_MODEL.split(":")[0]:
            return t
    for t in tags:
        base = t.split(":")[0]
        if not base.startswith(_EMBED_PREFIXES) and not base.startswith(VISION_PREFIXES):
            return t
    return None


def caption_image(path: str) -> str:
    """Caption an image with a local vision model (LLaVA / Qwen-VL / moondream) if one is pulled."""
    try:
        vm = next((t for t in ollama_tags() if t.split(":")[0].startswith(VISION_PREFIXES)), None)
        if not vm:
            return ""
        import base64

        import httpx

        with open(path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode()
        r = httpx.post(
            f"{settings.OLLAMA_BASE_URL}/api/generate",
            json={
                "model": vm,
                "prompt": "Describe this image for a searchable enterprise document index. Include any chart values, table contents, or text you can read.",
                "images": [b64],
                "stream": False,
            },
            timeout=180,
            trust_env=False,
        )
        r.raise_for_status()
        return r.json().get("response", "").strip()
    except Exception:  # noqa: BLE001
        return ""


def get_llm():
    global _llm
    # Self-heal: if we fell back to mock in auto mode, upgrade as soon as Ollama appears.
    if _llm is not None and _llm.name == "mock" and settings.LLM_PROVIDER.lower() == "auto":
        model = _pick_chat_model(ollama_tags())
        if model:
            _llm = OllamaLLM(model)
            log.info("LLM provider upgraded: ollama (%s)", model)
    if _llm is None:
        provider = settings.LLM_PROVIDER.lower()
        if provider in ("auto", "ollama"):
            model = _pick_chat_model(ollama_tags())
            if model:
                _llm = OllamaLLM(model)
            elif provider == "ollama":
                log.warning("LLM_PROVIDER=ollama but no Ollama models found — using mock")
        if _llm is None and provider in ("auto", "openai") and settings.OPENAI_API_KEY:
            _llm = OpenAILLM()
        if _llm is None and provider in ("auto", "anthropic") and settings.ANTHROPIC_API_KEY:
            _llm = AnthropicLLM()
        if _llm is None:
            _llm = MockLLM()
        log.info("LLM provider: %s (%s)", _llm.name, getattr(_llm, "model", "n/a"))
    return _llm


import contextvars

# Per-request degradation flag. The agents fan out across a ThreadPoolExecutor
# (agents/graph.py), so a plain thread-local set inside a worker would never be
# seen by the request thread. The box below is a one-element list held in a
# ContextVar: the request resets it, the executor copies the *same* list object
# into each worker's context (agents/graph copies the context per branch), and a
# worker that falls back mutates that shared object — which the request thread
# then reads. One honest "did the real model answer?" signal, aggregated across
# every branch.
_degraded_box: contextvars.ContextVar[list[bool] | None] = contextvars.ContextVar(
    "llm_degraded_box", default=None)


def reset_llm_degraded() -> None:
    _degraded_box.set([False])


def llm_degraded() -> bool:
    box = _degraded_box.get()
    return bool(box and box[0])


def _mark_degraded() -> None:
    box = _degraded_box.get()
    if box is not None:
        box[0] = True


def safe_complete(system: str, prompt: str) -> str:
    """Never let a provider outage break the request path — degrade to mock."""
    llm = get_llm()
    if llm.name == "mock":
        return llm.complete(system, prompt)
    try:
        text = llm.complete(system, prompt)
    except Exception as exc:  # noqa: BLE001
        kind = classify_failure(exc)
        log.warning("LLM call failed (%s: %s) — falling back to mock", kind, exc)
        record_call(False, None, kind)
        _mark_degraded()
        fallback = MockLLM().complete(system, prompt)
        return outage_notice(kind) if fallback.startswith(NO_MODEL_PREFIX) else fallback
    record_call(True, getattr(llm, "last_model", None) or getattr(llm, "model", None))
    return text


def complete_with(model: str, system: str, prompt: str) -> str:
    """One-off completion against a SPECIFIC model id (Model Arena).

    Uses the active OpenAI-compatible endpoint/key with a temporary model
    override; on the mock provider returns a deterministic per-model variant
    so comparisons stay demoable offline. Raises on provider errors — the
    caller reports them per-model instead of masking with mock text."""
    active = get_llm()
    if active.name == "mock" or not settings.OPENAI_API_KEY:
        base = MockLLM().complete(system, prompt)
        return f"[{model}] {base}"
    # complete_one, not complete: the Arena compares the model you named, so a
    # refusal must be reported as a refusal — silently answering with a
    # fallback would put the wrong model's words under the right model's name.
    return OpenAILLM().complete_one(model, system, prompt)


# Every label an agent uses to introduce the actual ask. Longest first, so
# "USER REQUEST:" is matched before the "REQUEST:" inside it.
_ASK_LABELS = ("USER REQUEST:", "QUESTION:", "REQUEST:", "TASK:", "INSTRUCTION:", "MINUTES:")


def _split_prompt(prompt: str) -> tuple[str, str]:
    """Split a RAG prompt into its retrieved context and the actual ask.

    This used to recognise ``QUESTION:`` alone. Two agents do not use that word
    — the coding agent writes ``REQUEST:`` and custom agents write
    ``USER REQUEST:`` — so for those the split silently failed, the whole
    prompt (CONTEXT block included) was treated as the question, and the mock
    engine answered as though nothing had been retrieved. Observed in
    production: a contract question came back as the words "Here is my take on"
    followed by a verbatim service-credit clause from the retrieved document.

    Any new agent that introduces its own label should add it to _ASK_LABELS —
    but a label that is missed no longer leaks the prompt, because the caller
    never echoes it.
    """
    if "CONTEXT:" not in prompt:
        return "", prompt

    after_context = prompt.split("CONTEXT:", 1)[1]
    # Find whichever ask-label appears first in the remainder.
    cut, label = None, None
    for candidate in _ASK_LABELS:
        pos = after_context.find(candidate)
        if pos != -1 and (cut is None or pos < cut):
            cut, label = pos, candidate

    if cut is None:
        # A context block with no recognisable ask. Treat it all as context
        # rather than as a question — answering from it is the safe reading.
        return after_context.strip(), ""

    return after_context[:cut].strip(), after_context[cut + len(label):].strip()
