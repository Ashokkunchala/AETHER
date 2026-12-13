"""Read-only Google Calendar access for the assistant's tool loop.

Uses the Google connection the app already stores in ``app/integrations.py``:
the same encrypted token and the same refresh path, so there is one credential
and one disconnect control. Read-only by construction: this module lists events
and has no path that creates, changes or deletes one. Creating an event stays
behind the approval queue in the Life Manager, where the approval is bound to
the device credential that asked for it, and nothing here bypasses that.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

MAX_DAYS = 30
MAX_RESULTS = 50


async def _default_fetch(time_min: str, time_max: str, max_results: int) -> dict:
    from app.integrations import _google

    return await _google(
        "GET",
        "/calendar/v3/calendars/primary/events",
        params={
            "singleEvents": "true",
            "orderBy": "startTime",
            "timeMin": time_min,
            "timeMax": time_max,
            "maxResults": max_results,
        },
    )


def _compact(item: dict) -> dict:
    start = item.get("start") or {}
    end = item.get("end") or {}
    return {
        "event_id": item.get("id"),
        "title": item.get("summary") or "(no title)",
        "start": start.get("dateTime") or start.get("date"),
        "end": end.get("dateTime") or end.get("date"),
        "all_day": "date" in start,
        "location": item.get("location") or "",
        "status": item.get("status") or "",
    }


def _connection_hint(error: Exception) -> str:
    text = str(error)
    lowered = text.lower()
    if "not connected" in lowered:
        return (
            "Google Calendar is not connected yet. Connect Google in the AETHER Life Manager, "
            "then ask again."
        )
    if "google_oauth" in lowered or "configure google_oauth" in lowered:
        return (
            "Google OAuth is not configured on this machine (GOOGLE_OAUTH_CLIENT_ID, "
            "GOOGLE_OAUTH_CLIENT_SECRET, GOOGLE_OAUTH_REDIRECT_URI)."
        )
    if "reconnect" in lowered:
        return "Google needs reconnecting: open the Life Manager, disconnect Google and connect it again."
    return f"Google Calendar could not be read: {text}"


async def calendar_upcoming(
    days: int = 1,
    max_results: int = 20,
    *,
    now: datetime | None = None,
    fetch=None,
) -> dict:
    """List primary-calendar events between now and ``days`` from now."""
    try:
        days = int(days)
        max_results = int(max_results)
    except (TypeError, ValueError):
        return {"success": False, "error": "days and max_results must be whole numbers."}
    if not 1 <= days <= MAX_DAYS:
        return {"success": False, "error": f"days must be between 1 and {MAX_DAYS}."}
    if not 1 <= max_results <= MAX_RESULTS:
        return {"success": False, "error": f"max_results must be between 1 and {MAX_RESULTS}."}

    start = (now or datetime.now(UTC)).astimezone(UTC)
    end = start + timedelta(days=days)
    time_min = start.isoformat().replace("+00:00", "Z")
    time_max = end.isoformat().replace("+00:00", "Z")

    reader = fetch or _default_fetch
    try:
        payload = await reader(time_min, time_max, max_results)
    except Exception as error:  # honest failure, never invented events
        return {"success": False, "error": _connection_hint(error)}

    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return {"success": False, "error": "Google returned no event list."}

    events = [_compact(item) for item in items if isinstance(item, dict)]
    events = [event for event in events if event["status"] != "cancelled"]
    return {
        "success": True,
        "data": {
            "time_min": time_min,
            "time_max": time_max,
            "count": len(events),
            "events": events,
            "notice": (
                "Read-only listing from the primary Google Calendar. Times are Google's own "
                "ISO values, not converted to the laptop's timezone. No event was created, "
                "changed or deleted."
            ),
        },
    }


async def _calendar_upcoming_tool(days: int = 1, max_results: int = 20) -> dict:
    return await calendar_upcoming(days=days, max_results=max_results)


def register_calendar_tools(registry) -> None:
    from aether.tools.registry import Risk, Tool

    registry.register(
        Tool(
            name="calendar_upcoming",
            description=(
                "Read-only list of events on the primary Google Calendar from now until N days "
                "ahead. Use it when the user asks what is on their calendar, what is next, or "
                "whether they are free. It never creates, changes or deletes an event; a new "
                "event has to be proposed and approved in the Life Manager."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "days": {
                        "type": "integer",
                        "description": f"How many days ahead to look, 1 to {MAX_DAYS}. Default 1 (today and the next 24 hours).",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": f"Maximum events to return, 1 to {MAX_RESULTS}. Default 20.",
                    },
                },
                "required": [],
            },
            handler=_calendar_upcoming_tool,
            risk=Risk.SAFE,
            category="personal",
        )
    )
