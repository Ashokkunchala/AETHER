"""Chat-side calendar proposal: refuses without a device identity, never writes."""

from __future__ import annotations

import asyncio

from aether.calendar_proposal import (
    NO_IDENTITY,
    chat_actor,
    propose_event,
    register_calendar_proposal,
)
from aether.tools.registry import Risk, ToolRegistry

START = "2026-12-14T16:00:00+05:30"
END = "2026-12-14T16:30:00+05:30"


class FakeActor:
    kind = "device"
    credential_hash = "hash"
    device_id = "phone"


def _ok_connected():
    return True


def test_without_a_device_identity_it_refuses_and_creates_nothing():
    calls = []

    def create(actor, payload):
        calls.append((actor, payload))
        return {"id": 1}

    result = propose_event("Standup", START, END, create=create, connected=_ok_connected)
    assert result["success"] is False
    assert result["error"] == NO_IDENTITY
    assert calls == []


def test_an_unset_context_variable_is_not_an_identity():
    assert chat_actor.get() is None
    result = propose_event("Standup", START, END, create=lambda *a: {"id": 1}, connected=_ok_connected)
    assert result["success"] is False


def test_bad_times_and_titles_are_refused_before_any_approval():
    calls = []

    def create(actor, payload):
        calls.append(payload)
        return {"id": 1}

    cases = [
        ({"title": "", "start": START, "end": END}, "title is required"),
        ({"title": "x" * 201, "start": START, "end": END}, "at most 200"),
        ({"title": "Standup", "start": "2026-12-14T16:00:00", "end": END}, "timezone offset"),
        ({"title": "Standup", "start": END, "end": START}, "end must be after start"),
        ({"title": "Standup", "start": START, "end": START}, "end must be after start"),
        ({"title": "Standup", "start": "not a time", "end": END}, "ISO 8601"),
    ]
    for kwargs, expected in cases:
        result = propose_event(actor=FakeActor(), create=create, connected=_ok_connected, **kwargs)
        assert result["success"] is False, kwargs
        assert expected in result["error"], (kwargs, result["error"])
    assert calls == []


def test_not_connected_is_refused_before_any_approval():
    calls = []

    def create(actor, payload):
        calls.append(payload)
        return {"id": 1}

    def disconnected():
        raise RuntimeError("google is not connected.")

    result = propose_event("Standup", START, END, actor=FakeActor(), create=create, connected=disconnected)
    assert result["success"] is False
    assert "not connected" in result["error"].lower()
    assert calls == []


def test_a_valid_event_becomes_a_bound_pending_approval_with_the_same_field_order():
    seen = {}

    def create(actor, payload):
        seen["actor"] = actor
        seen["payload"] = payload
        return {"id": 42, "expires_at": "2026-12-13T04:00:00+00:00"}

    result = propose_event(
        "  Design review ",
        START,
        END,
        location=" Meet ",
        description=" Bring the charter ",
        actor=FakeActor(),
        create=create,
        connected=_ok_connected,
    )
    assert result["success"] is True
    data = result["data"]
    assert data["approval_id"] == 42
    assert data["expires_at"] == "2026-12-13T04:00:00+00:00"
    assert list(data["event"]) == ["title", "start", "end", "location", "description", "calendar"]
    assert data["event"]["title"] == "Design review"
    assert data["event"]["location"] == "Meet"
    assert data["event"]["calendar"] == "primary"
    assert "not created" in data["notice"].lower() or "Pending, not created" in data["notice"]
    assert seen["actor"] is not None
    assert seen["payload"]["action"] == "create"
    assert seen["payload"]["start"] == START
    assert seen["payload"]["end"] == END
    assert seen["payload"]["title"] == "Design review"


def test_approval_failure_is_reported_and_claims_nothing():
    def create(actor, payload):
        raise RuntimeError("Approval credential was revoked or rotated.")

    result = propose_event("Standup", START, END, actor=FakeActor(), create=create, connected=_ok_connected)
    assert result["success"] is False
    assert "could not be created" in result["error"]


def test_the_tool_is_registered_and_cannot_write_by_itself():
    registry = ToolRegistry()
    register_calendar_proposal(registry)
    tool = registry.get("calendar_propose_event")
    assert tool is not None
    assert tool.risk == Risk.LOW
    assert "never an event" in tool.description.lower()


def test_the_async_handler_refuses_without_an_identity():
    from aether.calendar_proposal import _propose_event_tool

    result = asyncio.run(_propose_event_tool("Standup", START, END))
    assert result["success"] is False
    assert result["error"] == NO_IDENTITY
