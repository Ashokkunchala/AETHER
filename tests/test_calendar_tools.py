"""Read-only Google Calendar tool: mapping, limits and honest failures.

No network access: the fetch layer is injected.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from aether.calendar_tools import calendar_upcoming, register_calendar_tools
from aether.tools.registry import Risk, ToolRegistry

NOW = datetime(2026, 12, 13, 3, 0, tzinfo=UTC)

EVENTS = {
    "items": [
        {
            "id": "evt-1",
            "summary": "Standup",
            "start": {"dateTime": "2026-12-13T09:30:00+05:30"},
            "end": {"dateTime": "2026-12-13T09:45:00+05:30"},
            "location": "Meet",
            "status": "confirmed",
        },
        {
            "id": "evt-2",
            "summary": "Ashok birthday",
            "start": {"date": "2026-06-04"},
            "end": {"date": "2026-06-05"},
            "status": "confirmed",
        },
        {"id": "evt-3", "summary": "Cancelled thing", "start": {"dateTime": "2026-12-13T12:00:00+05:30"}, "end": {"dateTime": "2026-12-13T13:00:00+05:30"}, "status": "cancelled"},
    ]
}


def _run(coro):
    return asyncio.run(coro)


def test_events_are_compacted_and_cancelled_ones_dropped():
    async def fetch(time_min, time_max, max_results):
        assert time_min == "2026-12-13T03:00:00Z"
        assert time_max == "2026-12-14T03:00:00Z"
        assert max_results == 20
        return EVENTS

    result = _run(calendar_upcoming(days=1, now=NOW, fetch=fetch))
    assert result["success"] is True
    data = result["data"]
    assert data["count"] == 2
    assert data["events"][0] == {
        "event_id": "evt-1",
        "title": "Standup",
        "start": "2026-12-13T09:30:00+05:30",
        "end": "2026-12-13T09:45:00+05:30",
        "all_day": False,
        "location": "Meet",
        "status": "confirmed",
    }
    assert data["events"][1]["all_day"] is True
    assert data["events"][1]["start"] == "2026-06-04"
    assert "No event was created" in data["notice"]


def test_day_and_result_limits_are_refused_not_clamped():
    async def fetch(*_args, **_kwargs):
        raise AssertionError("fetch must not run for an invalid request")

    for days, results, expected in ((0, 20, "days"), (31, 20, "days"), (1, 0, "max_results"), (1, 51, "max_results")):
        result = _run(calendar_upcoming(days=days, max_results=results, now=NOW, fetch=fetch))
        assert result["success"] is False
        assert expected in result["error"]


def test_not_connected_is_reported_as_a_connection_problem():
    async def fetch(*_args, **_kwargs):
        raise RuntimeError("google is not connected.")

    result = _run(calendar_upcoming(now=NOW, fetch=fetch))
    assert result["success"] is False
    assert "not connected" in result["error"].lower()
    assert "Life Manager" in result["error"]


def test_google_failure_is_reported_not_invented():
    async def fetch(*_args, **_kwargs):
        raise RuntimeError("Google API request failed (403).")

    result = _run(calendar_upcoming(now=NOW, fetch=fetch))
    assert result["success"] is False
    assert "403" in result["error"]
    assert "data" not in result


def test_empty_calendar_is_success_with_no_events():
    async def fetch(*_args, **_kwargs):
        return {"items": []}

    result = _run(calendar_upcoming(now=NOW, fetch=fetch))
    assert result["success"] is True
    assert result["data"]["count"] == 0
    assert result["data"]["events"] == []


def test_tool_is_registered_read_only_and_needs_no_confirmation():
    registry = ToolRegistry()
    register_calendar_tools(registry)
    tool = registry.get("calendar_upcoming")
    assert tool is not None
    assert tool.risk == Risk.SAFE
    assert tool.requires_confirmation is False
    assert "never creates" in tool.description.lower()
