"""Local AI usage metering, cost estimation and daily budget enforcement.

Design rules:

- **Best effort.** Every public helper swallows storage failures so chat never
  breaks because the metering store is unavailable.
- **No billing claims.** Costs come from a built-in approximate list-price
  table (USD per 1M tokens). Unknown models are stored with a NULL cost and
  reported as ``unpriced_requests`` instead of being invented a price.
- **UTC days.** The daily budget is evaluated against spend recorded on the
  current UTC date, so it resets predictably at 00:00 UTC.
- **No FastAPI import at module level** — ``aether.core.brain`` imports this
  module lazily and must not drag the web stack into the daemon.

Settings (see ``app/core/config.py`` / ``.env.example``):

===========================  ==================================================
``USAGE_METERING_ENABLED``   ``false`` disables recording (read endpoints stay).
``USAGE_BUDGET_DAILY_USD``   Daily USD budget; ``0`` disables enforcement.
``USAGE_BUDGET_MODE``        ``off`` | ``warn`` (log only) | ``block`` (429).
``USAGE_RETENTION_DAYS``     Events older than this are pruned (1-3650).
===========================  ==================================================
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Sequence
from contextlib import closing
from datetime import UTC, datetime, timedelta
from typing import Any

from app.metrics import observe_usage

logger = logging.getLogger("aether.usage")

# Approximate public list prices in USD per 1,000,000 tokens.
# First case-insensitive substring match wins, so specific names come first.
# These are estimates for local budgeting, never billing data.
_PRICING_TABLE: tuple[tuple[str, float, float], ...] = (
    ("flash-lite", 0.10, 0.40),        # Gemini Flash-Lite class
    ("flash", 0.30, 2.50),             # Gemini Flash class
    ("gpt-4o-mini", 0.15, 0.60),
    ("gpt-4.1-mini", 0.40, 1.60),
    ("gpt-4.1", 2.00, 8.00),
    ("gpt-4o", 2.50, 10.00),
    ("o3-mini", 1.10, 4.40),
    ("llama-3.3-70b", 0.59, 0.79),     # Groq Llama 3.3 70B
    ("llama-3.1-8b", 0.05, 0.08),
    ("llama3-70b", 0.59, 0.79),        # Groq legacy Llama 3 70B
)

_lock = threading.Lock()
_last_prune = 0.0
_PRUNE_INTERVAL_SECONDS = 3600.0
_TABLE = (
    "CREATE TABLE IF NOT EXISTS usage_events ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT,"
    "created_at TEXT NOT NULL,"
    "day TEXT NOT NULL,"
    "provider TEXT NOT NULL,"
    "model TEXT NOT NULL,"
    "source TEXT,"
    "prompt_tokens INTEGER NOT NULL DEFAULT 0,"
    "completion_tokens INTEGER NOT NULL DEFAULT 0,"
    "total_tokens INTEGER NOT NULL DEFAULT 0,"
    "cost_usd REAL,"
    "estimated INTEGER NOT NULL DEFAULT 0)"
)
_INDEX = "CREATE INDEX IF NOT EXISTS idx_usage_events_day ON usage_events(day)"


def _connect() -> sqlite3.Connection:
    from pathlib import Path

    from app.core.config import get_settings

    path = Path(get_settings().aether_db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5)
    conn.execute("PRAGMA busy_timeout=2000")
    conn.execute(_TABLE)
    conn.execute(_INDEX)
    return conn


def estimate_tokens(text: str) -> int:
    """Rough token estimate (~4 characters per token) for unpriced streams."""
    if not text:
        return 0
    return max(1, len(text) // 4)


def gemini_token_counts(payload: Any) -> tuple[int, int] | None:
    """Read ``(prompt, completion)`` from a google-genai usage metadata object.

    Duck-typed on purpose: works for ``GenerateContentResponse.usage_metadata``
    and for stream chunks that carry the same attribute. Returns ``None`` when
    the provider did not report usage.
    """
    meta = getattr(payload, "usage_metadata", None)
    if meta is None:
        return None
    prompt = getattr(meta, "prompt_token_count", None)
    if not isinstance(prompt, int):
        return None
    completion = getattr(meta, "candidates_token_count", None)
    if not isinstance(completion, int):
        completion = 0
    return prompt, completion


def openai_token_counts(payload: Any) -> tuple[int, int] | None:
    """Read ``(prompt, completion)`` from an OpenAI-compatible ``usage`` dict."""
    if not isinstance(payload, dict):
        return None
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return None
    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    if not isinstance(prompt, int):
        return None
    if not isinstance(completion, int):
        completion = 0
    return prompt, completion


def estimate_cost_usd(provider: str, model: str, prompt_tokens: int, completion_tokens: int) -> float | None:
    """Estimated cost in USD, or ``None`` when the model is not priceable."""
    prompt_tokens = max(0, int(prompt_tokens))
    completion_tokens = max(0, int(completion_tokens))
    haystack = f"{provider} {model}".lower()
    for needle, input_price, output_price in _PRICING_TABLE:
        if needle in haystack:
            cost = (prompt_tokens / 1_000_000) * input_price + (completion_tokens / 1_000_000) * output_price
            return round(cost, 6)
    return None


def record_usage(
    provider: str,
    model: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    source: str | None = None,
    estimated: bool = False,
) -> int:
    """Persist one metering event. Returns the row id, or ``0`` on failure."""
    try:
        from app.core.config import get_settings

        settings = get_settings()
        if not settings.usage_metering_enabled:
            return 0
        provider = str(provider or "unknown")[:40]
        model = str(model or "unknown")[:100]
        source = str(source)[:40] if source else None
        prompt_tokens = max(0, int(prompt_tokens))
        completion_tokens = max(0, int(completion_tokens))
        cost = estimate_cost_usd(provider, model, prompt_tokens, completion_tokens)
        now = datetime.now(UTC)
        with _lock:
            try:
                with closing(_connect()) as db:
                    cursor = db.execute(
                        "INSERT INTO usage_events"
                        "(created_at, day, provider, model, source, prompt_tokens,"
                        " completion_tokens, total_tokens, cost_usd, estimated)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            now.isoformat(timespec="seconds"),
                            now.date().isoformat(),
                            provider,
                            model,
                            source,
                            prompt_tokens,
                            completion_tokens,
                            prompt_tokens + completion_tokens,
                            cost,
                            1 if estimated else 0,
                        ),
                    )
                    event_id = int(cursor.lastrowid)
                    db.commit()
                    # Retention pruning is housekeeping: a prune failure must
                    # not turn an already-committed event into a failed write.
                    try:
                        _prune_locked(db, settings.usage_retention_days)
                    except (OSError, sqlite3.Error, ValueError):
                        logger.debug("Usage retention prune failed", exc_info=True)
            except (OSError, sqlite3.Error, ValueError):
                logger.debug("Usage event could not be stored", exc_info=True)
                return 0
        observe_usage(
            provider=provider,
            source=source,
            estimated=estimated,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_usd=cost,
        )
        return event_id
    except Exception:
        # Metering is best effort: chat and tool turns must never fail because
        # the usage store or its settings are unavailable.
        logger.debug("Usage metering failed", exc_info=True)
        return 0


def _prune_locked(db: sqlite3.Connection, retention_days: int) -> None:
    """Drop events older than the retention window, at most once an hour."""
    global _last_prune
    now = time.monotonic()
    if now - _last_prune < _PRUNE_INTERVAL_SECONDS:
        return
    _last_prune = now
    cutoff = (datetime.now(UTC) - timedelta(days=max(1, int(retention_days)))).date().isoformat()
    db.execute("DELETE FROM usage_events WHERE day < ?", (cutoff,))
    db.commit()


def daily_spend_usd(day: str | None = None) -> float:
    """Recorded spend for a UTC day (``YYYY-MM-DD``, default today)."""
    day = day or datetime.now(UTC).date().isoformat()
    try:
        with closing(_connect()) as db:
            row = db.execute(
                "SELECT COALESCE(SUM(cost_usd), 0) FROM usage_events WHERE day = ?",
                (day,),
            ).fetchone()
        return float(row[0] or 0.0)
    except (OSError, sqlite3.Error, ValueError):
        logger.debug("Daily spend could not be read", exc_info=True)
        return 0.0


def budget_status() -> dict[str, Any]:
    """Current budget state; ``blocked`` is only true in ``block`` mode."""
    from app.core.config import get_settings

    settings = get_settings()
    try:
        limit = float(settings.usage_budget_daily_usd or 0.0)
    except (TypeError, ValueError):
        limit = 0.0
    mode = settings.usage_budget_mode
    spent = daily_spend_usd()
    over_limit = limit > 0 and spent >= limit
    status: dict[str, Any] = {
        "mode": mode,
        "enabled": limit > 0,
        "daily_limit_usd": round(limit, 6) if limit > 0 else None,
        "spent_today_usd": round(spent, 6),
        "remaining_usd": round(max(0.0, limit - spent), 6) if limit > 0 else None,
        "percent_used": round(100.0 * spent / limit, 1) if limit > 0 else None,
        "over_limit": over_limit,
        "blocked": bool(over_limit and mode == "block"),
        "metering_enabled": settings.usage_metering_enabled,
        "resets_at": "00:00 UTC",
        "notice": (
            "Local estimate from a built-in list-price table; not provider billing data."
        ),
    }
    return status


def budget_block_reason() -> str | None:
    """Human-readable block reason when ``block`` mode is over budget."""
    status = budget_status()
    if not status["blocked"]:
        return None
    return (
        f"Daily AI budget reached ({status['spent_today_usd']:.2f} USD spent of "
        f"{status['daily_limit_usd']:.2f} USD). The budget resets at 00:00 UTC. "
        "Raise USAGE_BUDGET_DAILY_USD or set USAGE_BUDGET_MODE=warn to continue."
    )


def ensure_budget_allows() -> None:
    """Raise ``HTTPException(429)`` when the daily budget blocks new AI calls."""
    status = budget_status()
    if status["blocked"]:
        from fastapi import HTTPException

        retry_after = _seconds_until_utc_midnight()
        raise HTTPException(
            status_code=429,
            detail=(
                f"Daily AI budget reached ({status['spent_today_usd']:.2f} USD of "
                f"{status['daily_limit_usd']:.2f} USD). Resets at 00:00 UTC."
            ),
            headers={"Retry-After": str(retry_after)},
        )
    if status["over_limit"] and status["mode"] == "warn":
        logger.warning(
            "AI spend %.4f USD is at or over the %.2f USD daily budget (warn mode)",
            status["spent_today_usd"],
            status["daily_limit_usd"],
        )


def _seconds_until_utc_midnight() -> int:
    now = datetime.now(UTC)
    tomorrow = now + timedelta(days=1)
    midnight = tomorrow.replace(hour=0, minute=0, second=0, microsecond=0)
    return max(60, int((midnight - now).total_seconds()))


def recent_usage_events(after_id: int = 0, limit: int = 50) -> list[dict[str, Any]]:
    """Newest-first metering events with ``id > after_id``, bounded to 1-200.

    Events never carry prompt or completion text - only token counts, cost
    estimates and labels - so this is safe to serve to the local UI.
    """
    limit = max(1, min(200, int(limit)))
    after_id = max(0, int(after_id))
    try:
        with closing(_connect()) as db:
            rows = db.execute(
                "SELECT id, created_at, day, provider, model, source, prompt_tokens,"
                " completion_tokens, total_tokens, cost_usd, estimated"
                " FROM usage_events WHERE id > ? ORDER BY id DESC LIMIT ?",
                (after_id, limit),
            ).fetchall()
    except (OSError, sqlite3.Error, ValueError):
        logger.debug("Usage events could not be read", exc_info=True)
        return []
    return [
        {
            "id": row[0],
            "created_at": row[1],
            "day": row[2],
            "provider": row[3],
            "model": row[4],
            "source": row[5],
            "prompt_tokens": row[6],
            "completion_tokens": row[7],
            "total_tokens": row[8],
            "cost_usd": row[9],
            "estimated": bool(row[10]),
        }
        for row in rows
    ]


def usage_summary(days: int = 7) -> dict[str, Any]:
    """Aggregated token/cost usage for the last ``days`` UTC days."""
    days = max(1, min(90, int(days)))
    today = datetime.now(UTC).date()
    start = (today - timedelta(days=days - 1)).isoformat()

    def _empty_totals() -> dict[str, Any]:
        return {
            "requests": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "cost_usd": 0.0,
            "estimated_events": 0,
            "unpriced_requests": 0,
        }

    totals = _empty_totals()
    by_day: dict[str, dict[str, Any]] = {}
    by_provider: dict[str, dict[str, Any]] = {}
    by_source: dict[str, dict[str, Any]] = {}
    try:
        with closing(_connect()) as db:
            rows = db.execute(
                "SELECT day, provider, source, prompt_tokens, completion_tokens,"
                " total_tokens, cost_usd, estimated FROM usage_events WHERE day >= ?"
                " ORDER BY day ASC, id ASC",
                (start,),
            ).fetchall()
    except (OSError, sqlite3.Error, ValueError):
        logger.debug("Usage summary could not be read", exc_info=True)
        rows = []

    def _fold(bucket: dict[str, Any], row: Sequence[Any]) -> None:
        bucket["requests"] += 1
        bucket["prompt_tokens"] += row[3] or 0
        bucket["completion_tokens"] += row[4] or 0
        bucket["total_tokens"] += row[5] or 0
        if row[6] is None:
            bucket["unpriced_requests"] += 1
        else:
            bucket["cost_usd"] = round(bucket["cost_usd"] + float(row[6]), 6)
        if row[7]:
            bucket["estimated_events"] += 1

    for row in rows:
        _fold(totals, row)
        _fold(by_day.setdefault(row[0], _empty_totals()), row)
        _fold(by_provider.setdefault(row[1], _empty_totals()), row)
        _fold(by_source.setdefault(row[2] or "unknown", _empty_totals()), row)

    return {
        "days": days,
        "window_start": start,
        "window_end": today.isoformat(),
        "totals": totals,
        "by_day": [{"day": day, **data} for day, data in sorted(by_day.items())],
        "by_provider": [
            {"provider": provider, **data} for provider, data in sorted(by_provider.items())
        ],
        "by_source": [
            {"source": source, **data} for source, data in sorted(by_source.items())
        ],
        "budget": budget_status(),
        "notice": (
            "Local metering store. Costs are estimates from a built-in list-price "
            "table; token counts marked estimated were not reported by the provider. "
            "This is not provider billing data."
        ),
    }
