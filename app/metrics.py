"""Prometheus metrics for the local AI usage metering store.

Design rules:

- **No FastAPI or app imports.** This module only depends on
  ``prometheus_client``, so ``app.usage`` can update counters without pulling
  the web stack into the daemon/CLI processes.
- **Private registry.** Metrics live on a dedicated ``CollectorRegistry`` so
  they never collide with any other collectors in the same process and
  ``/metrics`` renders only what AETHER exports.
- **Best effort.** ``observe_usage``/``refresh_budget`` swallow errors; metric
  bookkeeping must never break a chat request.

Exported series (all prefixed ``aether_``):

=========================================  ==================================
``aether_usage_events_total``              Counter, labels: provider, source,
                                           estimated
``aether_usage_tokens_total``              Counter, labels: provider,
                                           direction (prompt|completion)
``aether_usage_cost_usd_total``            Counter, label: provider (estimated
                                           list-price USD only)
``aether_usage_budget_spent_today_usd``    Gauge, current UTC-day spend
``aether_usage_budget_limit_usd``          Gauge, daily limit (0 = disabled)
``aether_usage_budget_blocked``            Gauge, 1 when block mode is over
                                           budget else 0
=========================================  ==================================
"""
from __future__ import annotations

import logging
from typing import Any

from prometheus_client import CollectorRegistry, Counter, Gauge, generate_latest

logger = logging.getLogger("aether.metrics")

REGISTRY = CollectorRegistry(auto_describe=True)

USAGE_EVENTS_TOTAL = Counter(
    "aether_usage_events_total",
    "Metered AI usage events recorded in the local store.",
    ["provider", "source", "estimated"],
    registry=REGISTRY,
)

USAGE_TOKENS_TOTAL = Counter(
    "aether_usage_tokens_total",
    "AI tokens counted by the local metering store.",
    ["provider", "direction"],
    registry=REGISTRY,
)

USAGE_COST_USD_TOTAL = Counter(
    "aether_usage_cost_usd_total",
    "Estimated AI spend in USD (built-in list-price table, not provider billing).",
    ["provider"],
    registry=REGISTRY,
)

BUDGET_SPENT_USD = Gauge(
    "aether_usage_budget_spent_today_usd",
    "Estimated AI spend recorded for the current UTC day.",
    registry=REGISTRY,
)

BUDGET_LIMIT_USD = Gauge(
    "aether_usage_budget_limit_usd",
    "Configured daily AI budget in USD; 0 means enforcement is disabled.",
    registry=REGISTRY,
)

BUDGET_BLOCKED = Gauge(
    "aether_usage_budget_blocked",
    "1 when block mode is over the daily budget, otherwise 0.",
    registry=REGISTRY,
)


def observe_usage(
    provider: str,
    source: str | None,
    estimated: bool,
    prompt_tokens: int,
    completion_tokens: int,
    cost_usd: float | None,
) -> None:
    """Increment usage counters for one recorded event. Never raises."""
    try:
        provider_label = str(provider or "unknown")[:40]
        source_label = str(source or "unknown")[:40]
        USAGE_EVENTS_TOTAL.labels(
            provider=provider_label,
            source=source_label,
            estimated="true" if estimated else "false",
        ).inc()
        USAGE_TOKENS_TOTAL.labels(provider=provider_label, direction="prompt").inc(
            max(0, int(prompt_tokens))
        )
        USAGE_TOKENS_TOTAL.labels(provider=provider_label, direction="completion").inc(
            max(0, int(completion_tokens))
        )
        if cost_usd is not None:
            USAGE_COST_USD_TOTAL.labels(provider=provider_label).inc(float(cost_usd))
    except Exception:
        logger.debug("Usage metric update failed", exc_info=True)


def refresh_budget(status: dict[str, Any]) -> None:
    """Sync budget gauges from a ``budget_status()`` payload. Never raises."""
    try:
        BUDGET_SPENT_USD.set(float(status.get("spent_today_usd") or 0.0))
        BUDGET_LIMIT_USD.set(float(status.get("daily_limit_usd") or 0.0))
        BUDGET_BLOCKED.set(1.0 if status.get("blocked") else 0.0)
    except Exception:
        logger.debug("Budget gauge update failed", exc_info=True)


def render_metrics() -> bytes:
    """Render the Prometheus text exposition payload for this registry."""
    return generate_latest(REGISTRY)
