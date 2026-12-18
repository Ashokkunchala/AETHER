"""Tests for local AI usage metering, budget enforcement and the usage API."""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

TOKEN = "test-token-that-is-at-least-32-characters"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def _fresh_settings(monkeypatch, tmp_path):
    """Isolate settings + metering store for each test."""
    from app.core.auth import token_auth
    from app.core.config import get_settings

    monkeypatch.setenv("AETHER_API_TOKEN", TOKEN)
    monkeypatch.setenv("AETHER_DB_PATH", str(tmp_path / "aether.sqlite3"))
    monkeypatch.setenv("USAGE_METERING_ENABLED", "true")
    monkeypatch.setenv("USAGE_BUDGET_DAILY_USD", "0")
    monkeypatch.setenv("USAGE_BUDGET_MODE", "warn")
    get_settings.cache_clear()
    token_auth._init_device_table()
    yield
    get_settings.cache_clear()


def _client():
    from app.main_enhanced import app

    return TestClient(app)


# --------------------------------------------------------------------------- #
# Storage / aggregation
# --------------------------------------------------------------------------- #


def test_record_usage_persists_and_aggregates():
    from app.usage import record_usage, usage_summary

    event_id = record_usage(
        "gemini", "gemini-2.0-flash",
        prompt_tokens=1000, completion_tokens=500, source="chat",
    )
    assert event_id > 0

    summary = usage_summary(days=7)
    totals = summary["totals"]
    assert totals["requests"] == 1
    assert totals["prompt_tokens"] == 1000
    assert totals["completion_tokens"] == 500
    assert totals["total_tokens"] == 1500
    assert totals["unpriced_requests"] == 0
    # flash pricing: 1000/1M * 0.30 + 500/1M * 2.50 = 0.00155 USD
    assert totals["cost_usd"] == pytest.approx(0.00155, abs=1e-9)
    assert summary["by_source"][0]["source"] == "chat"
    assert summary["by_provider"][0]["provider"] == "gemini"
    assert summary["budget"]["metering_enabled"] is True


def test_unknown_model_costs_are_unpriced_not_invented():
    from app.usage import estimate_cost_usd, record_usage, usage_summary

    assert estimate_cost_usd("weird", "mystery-model-9000", 1000, 1000) is None
    record_usage("weird", "mystery-model-9000", prompt_tokens=10, completion_tokens=10)
    totals = usage_summary(days=7)["totals"]
    assert totals["unpriced_requests"] == 1
    assert totals["cost_usd"] == 0.0


def test_metering_disabled_records_nothing(monkeypatch):
    from app.core.config import get_settings
    from app.usage import record_usage, usage_summary

    monkeypatch.setenv("USAGE_METERING_ENABLED", "false")
    get_settings.cache_clear()
    assert record_usage("gemini", "gemini-2.0-flash", prompt_tokens=10, completion_tokens=10) == 0
    assert usage_summary(days=7)["totals"]["requests"] == 0


def test_recent_events_cursor_and_bound():
    from app.usage import recent_usage_events, record_usage

    for index in range(5):
        record_usage("groq", "llama-3.3-70b-versatile",
                     prompt_tokens=10 + index, completion_tokens=1, source="chat")

    newest = recent_usage_events(limit=3)
    assert len(newest) == 3
    assert newest[0]["id"] > newest[1]["id"] > newest[2]["id"]
    assert newest[0]["provider"] == "groq"
    assert "prompt" not in newest[0]  # never any prompt/completion text stored

    newer = recent_usage_events(after_id=newest[-1]["id"], limit=10)
    assert len(newer) == 2  # only the two events above the cursor
    assert all(event["id"] > newest[-1]["id"] for event in newer)
    # limit is clamped to 1-200, cursor floored at 0
    assert len(recent_usage_events(after_id=-5, limit=10_000)) == 5


# --------------------------------------------------------------------------- #
# Budget enforcement
# --------------------------------------------------------------------------- #


def _exceed_budget(monkeypatch, mode: str) -> None:
    from app.core.config import get_settings
    from app.usage import record_usage

    monkeypatch.setenv("USAGE_BUDGET_DAILY_USD", "0.01")
    monkeypatch.setenv("USAGE_BUDGET_MODE", mode)
    get_settings.cache_clear()
    # flash pricing: 1M prompt tokens -> 0.30 USD, well over the 0.01 limit.
    record_usage("gemini", "gemini-2.0-flash", prompt_tokens=1_000_000, completion_tokens=0)


def test_ensure_budget_allows_blocks_with_retry_after(monkeypatch):
    from app.usage import ensure_budget_allows

    _exceed_budget(monkeypatch, "block")
    with pytest.raises(HTTPException) as excinfo:
        ensure_budget_allows()
    assert excinfo.value.status_code == 429
    assert "Retry-After" in excinfo.value.headers
    assert int(excinfo.value.headers["Retry-After"]) >= 60
    assert "00:00 UTC" in str(excinfo.value.detail)


def test_ensure_budget_allows_warn_mode_passes(monkeypatch):
    from app.usage import budget_status, ensure_budget_allows

    _exceed_budget(monkeypatch, "warn")
    status = budget_status()
    assert status["over_limit"] is True
    assert status["blocked"] is False
    ensure_budget_allows()  # warn mode must not raise


def test_ensure_budget_allows_off_mode_passes(monkeypatch):
    from app.core.config import get_settings
    from app.usage import ensure_budget_allows

    monkeypatch.setenv("USAGE_BUDGET_DAILY_USD", "0.01")
    monkeypatch.setenv("USAGE_BUDGET_MODE", "off")
    get_settings.cache_clear()
    ensure_budget_allows()  # no spend recorded and mode=off -> never blocks


# --------------------------------------------------------------------------- #
# HTTP API
# --------------------------------------------------------------------------- #


def test_usage_api_requires_bearer_token():
    with _client() as client:
        for path in ("/api/usage/summary", "/api/usage/budget", "/api/usage/events"):
            assert client.get(path).status_code == 401
            assert client.get(path, headers={"Authorization": "Bearer wrong-token"}).status_code == 401


def test_usage_api_summary_budget_and_events():
    from app.usage import record_usage

    record_usage("gemini", "gemini-2.0-flash",
                 prompt_tokens=1000, completion_tokens=500, source="chat")
    with _client() as client:
        summary = client.get("/api/usage/summary?days=7", headers=AUTH)
        budget = client.get("/api/usage/budget", headers=AUTH)
        events = client.get("/api/usage/events?limit=10", headers=AUTH)
        bad = client.get("/api/usage/events?limit=0", headers=AUTH)

    assert summary.status_code == 200
    body = summary.json()
    assert body["totals"]["requests"] == 1
    assert body["budget"]["metering_enabled"] is True
    assert "notice" in body

    assert budget.status_code == 200
    assert budget.json()["spent_today_usd"] == pytest.approx(0.00155, abs=1e-9)
    assert budget.json()["enabled"] is False  # default budget is 0 = disabled

    assert events.status_code == 200
    assert len(events.json()["events"]) == 1
    assert events.json()["events"][0]["source"] == "chat"

    assert bad.status_code == 422


def test_metrics_endpoint_exports_usage_series_without_auth():
    from app.usage import record_usage

    record_usage("groq", "llama-3.3-70b-versatile",
                 prompt_tokens=2000, completion_tokens=100, source="chat")
    with _client() as client:
        response = client.get("/metrics")  # no auth, like /health

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    text = response.text
    assert "aether_usage_events_total" in text
    assert 'provider="groq"' in text
    assert "aether_usage_tokens_total" in text
    assert "aether_usage_budget_spent_today_usd" in text
    assert "aether_usage_budget_blocked" in text
    # Aggregate series only: no raw event rows or host details.
    assert "created_at" not in text
    assert "prompt_tokens{" not in text


def test_chat_blocked_when_budget_exhausted(monkeypatch):
    _exceed_budget(monkeypatch, "block")
    with _client() as client:
        response = client.post(
            "/api/chat",
            headers=AUTH,
            json={"message": "hello", "history": []},
        )
    assert response.status_code == 429
    assert "Retry-After" in response.headers
    assert "budget" in response.json()["detail"].lower()


def test_chat_passes_source_label_to_provider(monkeypatch):
    from app.core.config import get_settings
    from app.main_enhanced import app

    captured: dict = {}

    def fake_complete(*args, **kwargs):
        captured.update(kwargs)
        return "gemini/fake-model", "reply"

    monkeypatch.setattr("app.main_enhanced.complete_chat", fake_complete)
    monkeypatch.setattr(
        "app.main_enhanced.configured_provider_order", lambda _settings: ["gemini"]
    )
    get_settings.cache_clear()

    with TestClient(app) as client:
        response = client.post(
            "/api/chat",
            headers=AUTH,
            json={"message": "hello", "history": []},
        )
    assert response.status_code == 200
    assert response.json()["reply"] == "reply"
    assert captured.get("source") == "chat"


def test_coach_endpoints_pass_source_labels(monkeypatch):
    from app.main_enhanced import app

    captured: list[str] = []

    def fake_complete(*args, **kwargs):
        captured.append(kwargs.get("source"))
        return "gemini/fake-model", "advice"

    monkeypatch.setattr("app.main_enhanced.complete_chat", fake_complete)
    monkeypatch.setattr(
        "app.main_enhanced.configured_provider_order", lambda _settings: ["gemini"]
    )

    with TestClient(app) as client:
        workout = client.post(
            "/api/coach/workout",
            headers=AUTH,
            json={"goal": "get fit", "fitness_level": "beginner", "days_per_week": 3},
        )
        nutrition = client.post(
            "/api/coach/nutrition",
            headers=AUTH,
            json={"goal": "eat better"},
        )
    assert workout.status_code == 200
    assert nutrition.status_code == 200
    assert captured == ["coach_workout", "coach_nutrition"]


# --------------------------------------------------------------------------- #
# Storage hardening / budget messages
# --------------------------------------------------------------------------- #


def test_budget_block_reason_reports_spent_and_limit(monkeypatch):
    from app.usage import budget_block_reason

    _exceed_budget(monkeypatch, "block")
    reason = budget_block_reason()
    assert reason is not None
    assert "Daily AI budget reached" in reason
    assert "0.30 USD spent of 0.01 USD" in reason
    assert "00:00 UTC" in reason
    # Regression: the message used to print the limit twice.
    assert reason.count("0.01 USD") == 1


def test_budget_block_reason_none_in_warn_mode(monkeypatch):
    from app.usage import budget_block_reason

    _exceed_budget(monkeypatch, "warn")
    assert budget_block_reason() is None


def test_estimate_cost_clamps_negative_tokens():
    from app.usage import estimate_cost_usd

    assert estimate_cost_usd("gemini", "gemini-2.0-flash", -1000, -500) == 0.0


def test_record_usage_clamps_negative_tokens_and_rejects_garbage():
    from app.usage import recent_usage_events, record_usage

    event_id = record_usage(
        "gemini", "gemini-2.0-flash", prompt_tokens=-100, completion_tokens=-5, source="chat"
    )
    assert event_id > 0
    event = recent_usage_events(limit=1)[0]
    assert event["prompt_tokens"] == 0
    assert event["completion_tokens"] == 0
    assert event["total_tokens"] == 0
    assert event["cost_usd"] == 0.0
    # Non-numeric token counts fail the write cleanly instead of raising.
    assert record_usage("gemini", "gemini-2.0-flash", prompt_tokens="oops") == 0


def test_metering_storage_failures_never_raise(monkeypatch):
    import sqlite3

    from app.core.config import get_settings
    from app.usage import daily_spend_usd, recent_usage_events, record_usage, usage_summary

    def broken_connect():
        raise sqlite3.OperationalError("disk unavailable")

    monkeypatch.setattr("app.usage._connect", broken_connect)
    get_settings.cache_clear()
    assert record_usage("gemini", "gemini-2.0-flash", prompt_tokens=10, completion_tokens=5) == 0
    assert daily_spend_usd() == 0.0
    assert recent_usage_events() == []
    assert usage_summary(days=7)["totals"]["requests"] == 0

    def unexpected_connect():
        raise RuntimeError("unexpected storage error")

    monkeypatch.setattr("app.usage._connect", unexpected_connect)
    assert record_usage("gemini", "gemini-2.0-flash", prompt_tokens=10) == 0


def test_usage_summary_clamps_days_on_empty_store():
    from app.usage import usage_summary

    one_day = usage_summary(days=0)
    assert one_day["days"] == 1
    assert one_day["window_start"] == one_day["window_end"]
    assert one_day["totals"]["requests"] == 0
    assert one_day["by_day"] == []
    assert one_day["by_provider"] == []
    assert one_day["by_source"] == []
    assert one_day["budget"]["enabled"] is False
    assert usage_summary(days=500)["days"] == 90


# --------------------------------------------------------------------------- #
# Local brain (CLI / daemon) metering and budget gate
# --------------------------------------------------------------------------- #


class _FakeGeminiPart:
    def __init__(self, text: str, thought: bool = False):
        self.text = text
        self.thought = thought
        self.function_call = None


class _FakeGeminiChunk:
    def __init__(self, text: str, usage: tuple[int, int] | None = None, thought: bool = False):
        part = _FakeGeminiPart(text, thought=thought)
        content = type("_Content", (), {"parts": [part]})()
        self.candidates = [type("_Candidate", (), {"content": content})()]
        if usage is not None:
            self.usage_metadata = type(
                "_Usage",
                (),
                {"prompt_token_count": usage[0], "candidates_token_count": usage[1]},
            )()


class _FakeGeminiStream:
    def __init__(self, chunks):
        self._items = iter(chunks)

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return next(self._items)
        except StopIteration:
            raise StopAsyncIteration from None


class _FakeGeminiClient:
    def __init__(self, chunks):
        stream = _FakeGeminiStream(chunks)
        models = type(
            "_Models",
            (),
            {"generate_content_stream": staticmethod(lambda **kwargs: _awaitable(stream))},
        )()
        self.aio = type("_Aio", (), {"models": models})()


async def _awaitable(value):
    return value


def _brain_with_usage_env(monkeypatch, *, providers=("GEMINI_API_KEY",)):
    from aether.core import brain as brain_module
    from aether.core.brain import AETHERBrain

    monkeypatch.setattr(brain_module, "load_env", lambda: None)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    if "GEMINI_API_KEY" not in providers:
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    for name in providers:
        monkeypatch.setenv(name, "test-key-for-metering")
    monkeypatch.setenv("AETHER_AI_PROVIDER", "auto")
    return AETHERBrain(api_key="test-key-for-metering" if "GEMINI_API_KEY" in providers else "")


def test_brain_ask_refuses_when_daily_budget_exhausted(monkeypatch):
    import asyncio

    _exceed_budget(monkeypatch, "block")
    brain = _brain_with_usage_env(monkeypatch)

    async def collect():
        return [event async for event in brain.ask("hi")]

    events = asyncio.run(collect())
    assert len(events) == 1
    assert events[0]["type"] == "error"
    assert "Daily AI budget reached" in events[0]["error"]
    assert brain.history == []


def test_brain_records_gemini_usage_with_provider_counts(monkeypatch):
    import asyncio

    from app.usage import recent_usage_events

    brain = _brain_with_usage_env(monkeypatch)
    client = _FakeGeminiClient(
        [_FakeGeminiChunk("hello "), _FakeGeminiChunk("world", usage=(120, 30))]
    )
    monkeypatch.setattr(brain, "_client_or_raise", lambda: client)

    async def fake_candidates():
        return ["fake-gemini-model"]

    monkeypatch.setattr(brain, "model_candidates_async", fake_candidates)

    async def collect():
        return [event async for event in brain.ask("hi")]

    events = asyncio.run(collect())
    assert events[-1]["type"] == "done"
    assert events[-1]["text"] == "hello world"

    recorded = recent_usage_events(limit=5)
    assert len(recorded) == 1
    event = recorded[0]
    assert event["provider"] == "gemini"
    assert event["model"] == "fake-gemini-model"
    assert event["prompt_tokens"] == 120
    assert event["completion_tokens"] == 30
    assert event["source"] == "brain"
    assert event["estimated"] is False


def test_brain_estimates_gemini_usage_when_provider_omits_counts(monkeypatch):
    import asyncio

    from app.usage import recent_usage_events

    brain = _brain_with_usage_env(monkeypatch)
    client = _FakeGeminiClient([_FakeGeminiChunk("abcdefgh")])
    monkeypatch.setattr(brain, "_client_or_raise", lambda: client)

    async def fake_candidates():
        return ["fake-gemini-model"]

    monkeypatch.setattr(brain, "model_candidates_async", fake_candidates)

    async def collect():
        return [event async for event in brain.ask("hi")]

    events = asyncio.run(collect())
    assert events[-1]["type"] == "done"
    assert events[-1]["text"] == "abcdefgh"

    event = recent_usage_events(limit=1)[0]
    assert event["provider"] == "gemini"
    assert event["source"] == "brain"
    assert event["estimated"] is True
    assert event["completion_tokens"] == 2  # 8 chars // 4
    assert event["prompt_tokens"] > 0


def test_brain_records_openai_usage_estimated_without_provider_usage(monkeypatch):
    import asyncio

    import httpx

    from app.usage import recent_usage_events

    brain = _brain_with_usage_env(monkeypatch, providers=("GROQ_API_KEY",))
    monkeypatch.setenv("GROQ_MODEL", "llama-test-model")
    monkeypatch.setenv("AETHER_AI_PROVIDER", "groq")

    sse_lines = [
        'data: {"choices":[{"delta":{"content":"hello "}}]}',
        'data: {"choices":[{"delta":{"content":"world"}}]}',
        "data: [DONE]",
    ]

    class FakeStreamResponse:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc_info):
            return False

        async def aiter_lines(self):
            for line in sse_lines:
                yield line

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc_info):
            return False

        def stream(self, *args, **kwargs):
            return FakeStreamResponse()

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    async def collect():
        return [event async for event in brain.ask("hi")]

    events = asyncio.run(collect())
    assert events[-1]["type"] == "done"
    assert events[-1]["text"] == "hello world"

    event = recent_usage_events(limit=1)[0]
    assert event["provider"] == "groq"
    assert event["model"] == "llama-test-model"
    assert event["source"] == "brain"
    assert event["estimated"] is True
    assert event["completion_tokens"] == 2  # len("hello world") // 4
    assert event["prompt_tokens"] > 0


# --------------------------------------------------------------------------- #
# Gmail summarization: budget gate + source label
# --------------------------------------------------------------------------- #


def _configure_gemini_env(monkeypatch) -> None:
    from app.core.config import get_settings

    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setenv("AETHER_AI_PROVIDER", "gemini")
    get_settings.cache_clear()


def test_gmail_summarize_blocked_when_budget_exhausted(monkeypatch):
    _configure_gemini_env(monkeypatch)
    _exceed_budget(monkeypatch, "block")
    called = {"google": False}

    async def fake_google(*args, **kwargs):
        called["google"] = True
        return {"messages": []}

    monkeypatch.setattr("app.integrations._google", fake_google)

    with _client() as client:
        response = client.post(
            "/api/integrations/gmail/summarize",
            headers=AUTH,
            json={"query": "is:unread", "max_results": 1},
        )
    assert response.status_code == 429
    assert "Retry-After" in response.headers
    assert called["google"] is False


def test_gmail_summarize_passes_source_label(monkeypatch):
    _configure_gemini_env(monkeypatch)
    captured: dict = {}

    async def fake_google(method, path, **kwargs):
        if path.endswith("/messages"):
            return {"messages": [{"id": "m1"}]}
        return {
            "snippet": "hello from sender",
            "payload": {
                "headers": [
                    {"name": "From", "value": "sender@example.com"},
                    {"name": "Subject", "value": "Subject line"},
                    {"name": "Date", "value": "Mon, 1 Jan 2026"},
                ],
                "mimeType": "text/plain",
                "body": {"data": ""},
            },
        }

    def fake_complete(*args, **kwargs):
        captured["source"] = kwargs.get("source")
        return "gemini/fake-model", "summary text"

    monkeypatch.setattr("app.integrations._google", fake_google)
    monkeypatch.setattr("app.ai_providers.complete_chat", fake_complete)

    with _client() as client:
        response = client.post(
            "/api/integrations/gmail/summarize",
            headers=AUTH,
            json={"query": "is:unread", "max_results": 1},
        )
    assert response.status_code == 200
    assert response.json() == {"summary": "summary text", "messages": 1}
    assert captured.get("source") == "gmail_summarize"
