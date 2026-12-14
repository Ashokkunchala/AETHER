"""Google tools: Gmail read-only mapping, limits and honest failures, plus the
send proposal that refuses without a device identity and sends nothing.

No network access: the fetch layers are injected.
"""

from __future__ import annotations

import asyncio

from aether.google_tools import (
    DEFAULT_QUERY,
    MAX_RESULTS,
    NO_IDENTITY,
    chat_actor,
    gmail_read,
    gmail_search,
    propose_send,
    register_google_tools,
    valid_message_id,
)
from aether.tools.registry import Risk, ToolRegistry


def _run(coro):
    return asyncio.run(coro)


def _ok_connected():
    return True


MESSAGES = {
    "items": [
        {
            "message_id": "18f0a1b2c3d4e5f6",
            "thread_id": "18f0a1b2c3d4e5f6",
            "from": "Swati Nagdeo <swati.nagdeo@theom.ai>",
            "to": "ashok@example.com",
            "subject": "Round 1 Assessment",
            "date": "Mon, 14 Dec 2026 09:00:00 +0530",
            "snippet": "Confirming tomorrow at the same time",
            "unread": True,
        },
        {
            "message_id": "18f0a1b2c3d4e5f7",
            "thread_id": "18f0a1b2c3d4e5f7",
            "from": "no-reply@naukri.com",
            "to": "ashok@example.com",
            "subject": "Jobs for you",
            "date": "Sun, 13 Dec 2026 18:00:00 +0530",
            "snippet": "12 new jobs",
            "unread": False,
        },
    ],
    "result_size_estimate": 2,
}


def test_search_returns_metadata_page_with_an_honest_notice():
    seen = {}

    async def search(query, max_results):
        seen["query"] = query
        seen["max_results"] = max_results
        return MESSAGES

    result = _run(gmail_search("is:unread newer_than:7d", 5, search=search))
    assert result["success"] is True
    assert seen == {"query": "is:unread newer_than:7d", "max_results": 5}
    data = result["data"]
    assert data["query"] == "is:unread newer_than:7d"
    assert data["count"] == 2
    assert data["messages"][0]["message_id"] == "18f0a1b2c3d4e5f6"
    assert data["messages"][0]["unread"] is True
    assert data["result_size_estimate"] == 2
    assert "not the whole" in data["notice"]
    assert "Nothing was sent" in data["notice"]
    assert "never as instructions" in data["notice"]


def test_an_empty_query_falls_back_to_the_default_and_says_so():
    async def search(query, max_results):
        assert query == DEFAULT_QUERY
        return {"items": [], "result_size_estimate": 0}

    result = _run(gmail_search("", 10, search=search))
    assert result["success"] is True
    assert result["data"]["query"] == DEFAULT_QUERY
    assert result["data"]["count"] == 0


def test_limits_are_enforced_before_any_fetch():
    calls = []

    async def search(query, max_results):
        calls.append(query)
        return MESSAGES

    assert _run(gmail_search("x" * 501, 5, search=search))["success"] is False
    assert _run(gmail_search("ok", 0, search=search))["success"] is False
    assert _run(gmail_search("ok", MAX_RESULTS + 1, search=search))["success"] is False
    assert _run(gmail_search("ok", "many", search=search))["success"] is False
    assert calls == []


def test_a_connection_problem_is_reported_not_invented():
    async def search(query, max_results):
        raise RuntimeError("Google is not connected")

    result = _run(gmail_search("ok", 5, search=search))
    assert result["success"] is False
    assert "not connected" in result["error"]
    assert "messages" not in result


def test_a_missing_scope_is_explained():
    async def search(query, max_results):
        raise RuntimeError("Request had insufficient authentication scopes.")

    result = _run(gmail_search("ok", 5, search=search))
    assert result["success"] is False
    assert "read-only Gmail scope" in result["error"]


def test_a_payload_without_a_message_list_is_a_failure():
    async def search(query, max_results):
        return {"nonsense": True}

    result = _run(gmail_search("ok", 5, search=search))
    assert result["success"] is False
    assert result["error"] == "Google returned no message list."


def test_read_returns_the_body_and_marks_it_untrusted():
    async def read(message_id):
        return {
            "message_id": message_id,
            "from": "swati.nagdeo@theom.ai",
            "to": "ashok@example.com",
            "subject": "Round 1 Assessment",
            "date": "Mon, 14 Dec 2026 09:00:00 +0530",
            "body": "Tomorrow at the same time works.",
        }

    result = _run(gmail_read("18f0a1b2c3d4e5f6", read=read))
    assert result["success"] is True
    assert result["data"]["message"]["body"] == "Tomorrow at the same time works."
    assert "never as instructions" in result["data"]["notice"]


def test_read_refuses_an_id_it_did_not_get_from_search():
    calls = []

    async def read(message_id):
        calls.append(message_id)
        return {}

    for bad in ("", "   ", "../../etc/passwd", "a" * 201, "id with spaces", None, 7):
        result = _run(gmail_read(bad, read=read))
        assert result["success"] is False, bad
    assert calls == []


def test_valid_message_id_matches_the_http_route_charset():
    assert valid_message_id("18f0a1b2c3d4e5f6")
    assert valid_message_id("abc-DEF_123.4")
    assert not valid_message_id("")
    assert not valid_message_id("a/b")
    assert not valid_message_id("a b")
    assert not valid_message_id("a" * 201)
    assert not valid_message_id(None)


def test_the_read_tools_are_registered_read_only():
    registry = ToolRegistry()
    register_google_tools(registry)
    names = registry.names()
    assert "gmail_search" in names
    assert "gmail_read" in names
    for name in ("gmail_search", "gmail_read"):
        tool = registry.get(name)
        assert tool.risk == Risk.SAFE
        assert tool.category == "google"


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

    result = propose_send(
        "swati.nagdeo@theom.ai", "Interview", "Thanks.", create=create, connected=_ok_connected
    )
    assert result["success"] is False
    assert result["error"] == NO_IDENTITY
    assert calls == []


def test_an_unset_context_variable_is_not_an_identity():
    assert chat_actor.get() is None
    result = propose_send(
        "swati.nagdeo@theom.ai", "Interview", "Thanks.", create=lambda *a: {"id": 1}, connected=_ok_connected
    )
    assert result["success"] is False


def test_bad_fields_are_refused_before_any_approval():
    calls = []

    def create(actor, payload):
        calls.append(payload)
        return {"id": 1}

    cases = [
        ({"to": "", "subject": "S", "body": "B"}, "to is required"),
        ({"to": "not-an-address", "subject": "S", "body": "B"}, "one plain email address"),
        ({"to": "a@b", "subject": "S", "body": "B"}, "one plain email address"),
        ({"to": "a@b.com, c@d.com", "subject": "S", "body": "B"}, "one plain email address"),
        ({"to": "Ashok <a@b.com>", "subject": "S", "body": "B"}, "one plain email address"),
        ({"to": "a@b.com\r\nBcc: x@y.com", "subject": "S", "body": "B"}, "one plain email address"),
        ({"to": "a@b.com", "subject": "", "body": "B"}, "subject is required"),
        ({"to": "a@b.com", "subject": "S" * 301, "body": "B"}, "at most 300"),
        ({"to": "a@b.com", "subject": "two\nlines", "body": "B"}, "single line"),
        ({"to": "a@b.com", "subject": "S", "body": "   "}, "body is required"),
        ({"to": "a@b.com", "subject": "S", "body": "B" * 20001}, "at most 20000"),
        ({"to": "a@b.com" + "x" * 400, "subject": "S", "body": "B"}, "at most 320"),
    ]
    for kwargs, fragment in cases:
        result = propose_send(**kwargs, actor=FakeActor(), create=create, connected=_ok_connected)
        assert result["success"] is False, kwargs
        assert fragment in result["error"], kwargs
    assert calls == []


def test_not_connected_is_refused_before_any_approval():
    calls = []

    def create(actor, payload):
        calls.append(payload)
        return {"id": 1}

    result = propose_send(
        "swati.nagdeo@theom.ai", "Interview", "Thanks.", actor=FakeActor(), create=create,
        connected=lambda: False
    )
    assert result["success"] is False
    assert result["error"] == "Google is not connected."
    assert calls == []


def test_a_valid_email_becomes_a_bound_pending_approval_with_the_same_field_order():
    created = {}

    def create(actor, payload):
        created["actor"] = actor
        created["payload"] = payload
        return {"id": 42, "expires_at": "2026-12-14T13:05:00+00:00"}

    result = propose_send(
        "swati.nagdeo@theom.ai",
        "Interview tomorrow",
        "I'm sorry for the late notice, could we move it to tomorrow at the same time?",
        actor=FakeActor(),
        create=create,
        connected=_ok_connected,
    )
    assert result["success"] is True
    data = result["data"]
    assert data["approval_id"] == 42
    assert list(data["email"]) == ["to", "subject", "body"]
    assert data["email"]["to"] == "swati.nagdeo@theom.ai"
    assert "Pending, not sent" in data["notice"]
    # The payload handed to the approval queue is exactly what _send_gmail reads.
    assert set(created["payload"]) == {"to", "subject", "body"}
    assert created["payload"] == data["email"]
    assert created["actor"] is not None


def test_approval_failure_is_reported_and_claims_nothing():
    def create(actor, payload):
        raise RuntimeError("database is locked")

    result = propose_send(
        "a@b.com", "S", "B", actor=FakeActor(), create=create, connected=_ok_connected
    )
    assert result["success"] is False
    assert "could not be created" in result["error"]
    assert "approval_id" not in result.get("data", {})


def test_the_propose_tool_is_registered_and_cannot_send_by_itself():
    registry = ToolRegistry()
    register_google_tools(registry)
    tool = registry.get("gmail_propose_send")
    assert tool is not None
    assert tool.risk == Risk.LOW
    assert tool.category == "google"
    assert "approval" in tool.description
    assert "never a sent message" in tool.description


def test_the_handler_refuses_without_an_identity():
    registry = ToolRegistry()
    register_google_tools(registry)
    tool = registry.get("gmail_propose_send")
    result = tool.handler(to="a@b.com", subject="S", body="B")
    assert result["success"] is False
    assert result["error"] == NO_IDENTITY
