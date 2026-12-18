"""Local AI usage/budget API plus the Prometheus ``/metrics`` scrape endpoint.

Endpoints:

- ``GET /api/usage/summary?days=7`` — aggregated tokens/cost by day, provider
  and source, plus the current budget state. Requires the API bearer token.
- ``GET /api/usage/budget`` — budget state only. Requires the API bearer token.
- ``GET /api/usage/events?after_id=0&limit=50`` — recent metering events
  (bounded 1-200; never contains prompts or completion text). Requires the API
  bearer token.
- ``GET /metrics`` — Prometheus text exposition of aggregate counters/gauges
  only. Unauthenticated like ``/health`` because the server binds to loopback
  (docker-compose publishes ``127.0.0.1:8000``); it exposes no prompts, raw
  events, tokens text, or host details.

This router deliberately has no slowapi decorators: ``main_enhanced`` owns the
shared ``Limiter`` and importing it here would be circular. ``/api/usage/*``
is still covered by the global ``ApiRateLimitMiddleware`` (``/api/`` prefix).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response

from app.core.auth import require_api_token
from app.metrics import refresh_budget, render_metrics
from app.usage import budget_status, recent_usage_events, usage_summary

router = APIRouter()

_EVENTS_NOTICE = (
    "Local metering events only: token counts marked estimated were not "
    "reported by the provider; costs are list-price estimates, not billing data."
)


@router.get("/api/usage/summary")
def usage_summary_endpoint(request: Request, days: int = 7, _=Depends(require_api_token)):
    """Aggregated usage over the last ``days`` UTC days (clamped to 1-90)."""
    return usage_summary(days)


@router.get("/api/usage/budget")
def usage_budget_endpoint(request: Request, _=Depends(require_api_token)):
    """Current daily-budget state (limit, spend, mode, blocked flag)."""
    status = budget_status()
    refresh_budget(status)
    return status


@router.get("/api/usage/events")
def usage_events_endpoint(
    request: Request,
    after_id: int = 0,
    limit: int = 50,
    _=Depends(require_api_token),
):
    """Most recent metering events after a cursor, newest first, bounded."""
    if after_id < 0 or not 1 <= limit <= 200:
        raise HTTPException(status_code=422, detail="Choose a nonnegative cursor and limit 1-200.")
    return {"events": recent_usage_events(after_id=after_id, limit=limit), "notice": _EVENTS_NOTICE}


@router.get("/metrics", include_in_schema=False)
def metrics():
    """Prometheus scrape payload: aggregate usage/budget series only."""
    refresh_budget(budget_status())
    return Response(
        content=render_metrics(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
        headers={"Cache-Control": "no-cache"},
    )
