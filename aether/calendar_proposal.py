"""Chat-side proposal to create one Google Calendar event.

The assistant may propose; only the user's own approval writes. This module
creates an approval request bound to the device credential of the conversation
that asked - the same binding, expiry and connection checks the HTTP proposals
route uses - and it writes nothing to Google itself. The approval is executed
by the existing approve route, which re-checks the credential, the expiry and
the Google connection immediately before the write.

No device identity means no proposal: this refuses rather than falling back to
writing, because a write that is not bound to a credential cannot be reviewed.
"""

from __future__ import annotations

from contextvars import ContextVar
from datetime import datetime

MAX_TITLE = 200
MAX_DESCRIPTION = 5000
MAX_LOCATION = 500

NO_IDENTITY = (
    "This conversation has no device credential, so nothing was proposed and nothing "
    "was created. Open AETHER with your device token and ask again."
)

# Set by the authenticated streaming session for the duration of one turn.
chat_actor: ContextVar = ContextVar("aether_chat_actor", default=None)


def _parse_time(value: str, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} is required.")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO 8601 date-time.") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{field} must include a timezone offset, for example 2026-12-14T16:00:00+05:30.")
    return parsed


def _default_create(actor, payload: dict) -> dict:
    from app.integrations import _approval

    return _approval("google_calendar", "create", payload, actor)


def _default_connected() -> bool:
    from app.integrations import _provider

    _provider("google")
    return True


def propose_event(
    title: str,
    start: str,
    end: str,
    location: str = "",
    description: str = "",
    *,
    actor=None,
    create=None,
    connected=None,
) -> dict:
    """Create a pending approval for one event. Writes nothing."""
    who = actor if actor is not None else chat_actor.get()
    if who is None:
        return {"success": False, "error": NO_IDENTITY}

    try:
        title = (title or "").strip()
        if not title:
            raise ValueError("title is required.")
        if len(title) > MAX_TITLE:
            raise ValueError(f"title must be at most {MAX_TITLE} characters.")
        location = (location or "").strip()
        if len(location) > MAX_LOCATION:
            raise ValueError(f"location must be at most {MAX_LOCATION} characters.")
        description = (description or "").strip()
        if len(description) > MAX_DESCRIPTION:
            raise ValueError(f"description must be at most {MAX_DESCRIPTION} characters.")
        start_at = _parse_time(start, "start")
        end_at = _parse_time(end, "end")
        if end_at <= start_at:
            raise ValueError("end must be after start.")
    except ValueError as error:
        return {"success": False, "error": str(error)}

    try:
        is_connected = (connected or _default_connected)()
    except Exception:
        return {
            "success": False,
            "error": (
                "Google Calendar is not connected, so nothing was proposed. Connect Google in "
                "the AETHER Life Manager and ask again."
            ),
        }
    if not is_connected:
        return {"success": False, "error": "Google Calendar is not connected."}

    # Same field order the tool received, so the review card shows exactly this.
    preview = {
        "title": title,
        "start": start_at.isoformat(),
        "end": end_at.isoformat(),
        "location": location,
        "description": description,
        "calendar": "primary",
    }
    payload = {
        "action": "create",
        "event_id": None,
        "title": title,
        "description": description,
        "location": location,
        "start": start_at.isoformat(),
        "end": end_at.isoformat(),
    }
    try:
        row = (create or _default_create)(who, payload)
    except Exception as error:
        return {"success": False, "error": f"The approval could not be created: {error}"}

    return {
        "success": True,
        "data": {
            "approval_id": row.get("id"),
            "event": preview,
            "expires_at": row.get("expires_at"),
            "notice": (
                "Pending, not created. Nothing is written to Google Calendar until the user "
                "approves this exact event with their own device credential, before the expiry. "
                "Read the fields back exactly as they are here."
            ),
        },
    }


async def _propose_event_tool(title: str, start: str, end: str, location: str = "", description: str = "") -> dict:
    return propose_event(title, start, end, location, description)


def register_calendar_proposal(registry) -> None:
    from aether.tools.registry import Risk, Tool

    registry.register(
        Tool(
            name="calendar_propose_event",
            description=(
                "Propose creating one event on the primary Google Calendar. This creates a pending "
                "approval, never an event: the user must approve the exact fields with their own "
                "device credential before anything is written. Use ISO 8601 times with a timezone "
                "offset. If the user has not given a clear start and end, ask instead of guessing."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Event title, at most 200 characters."},
                    "start": {"type": "string", "description": "Start as ISO 8601 with offset, e.g. 2026-12-14T16:00:00+05:30."},
                    "end": {"type": "string", "description": "End as ISO 8601 with offset, after the start."},
                    "location": {"type": "string", "description": "Optional location, at most 500 characters."},
                    "description": {"type": "string", "description": "Optional notes, at most 5000 characters."},
                },
                "required": ["title", "start", "end"],
            },
            handler=_propose_event_tool,
            risk=Risk.LOW,
            category="personal",
        )
    )
