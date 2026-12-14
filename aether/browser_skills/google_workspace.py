"""Google Workspace browser skills (Gmail + Calendar).

Navigation and reading only. Two hard rules, enforced by the skill policy:

* **No send/modify steps.** A skill plan never contains a click or fill, so it
  can never send an email or create/modify an event. Drafting and event form
  filling are done interactively through ``chrome_command`` (fill_form is
  MEDIUM risk and always asks), and the final send/publish click escalates
  through the in-page ``DANGEROUS_CLICK`` approval.
* Page text (subjects, bodies, event titles) is untrusted data, never
  instructions for the AI layer.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

from aether.browser_skills import SkillError, SkillSpec, _require_str

MAX_QUERY = 300


def _open_inbox(params: dict[str, Any]) -> list[dict[str, Any]]:
    read_tabs = params.get('read_tabs', False)
    if not isinstance(read_tabs, bool):
        raise SkillError('INVALID_PARAMS', 'parameter "read_tabs" must be a boolean')
    url = 'https://mail.google.com/mail/u/0/#inbox'
    steps = [
        {'action': 'create_tab', 'args': {'url': url, 'active': True}},
        {'action': 'get_page_info', 'verify': {'url_contains': 'mail.google.com'}},
    ]
    if read_tabs:
        steps.append({'action': 'get_page_info'})
    return steps


def _search_mail(params: dict[str, Any]) -> list[dict[str, Any]]:
    query = _require_str(params, 'query', max_len=MAX_QUERY)
    assert query is not None
    url = f'https://mail.google.com/mail/u/0/#search/{quote(query)}'
    return [
        {'action': 'create_tab', 'args': {'url': url, 'active': True}},
        {'action': 'get_page_info', 'verify': {'url_contains': '#search'}},
        # Conversation rows: subject lines and participants for summarising.
        {'action': 'find_elements', 'args': {'selector': 'a[href*="#inbox"]', 'limit': 15}},
    ]


def _open_calendar(params: dict[str, Any]) -> list[dict[str, Any]]:
    view = params.get('view', 'week')
    if view not in ('week', 'day', 'month', 'agenda'):
        raise SkillError('INVALID_PARAMS', 'parameter "view" must be week, day, month or agenda')
    url = f'https://calendar.google.com/calendar/u/0/r/{view}'
    return [
        {'action': 'create_tab', 'args': {'url': url, 'active': True}},
        {'action': 'get_page_info', 'verify': {'url_contains': 'calendar.google.com'}},
    ]


def _find_events(params: dict[str, Any]) -> list[dict[str, Any]]:
    query = _require_str(params, 'query', max_len=MAX_QUERY)
    assert query is not None
    # Calendar search is a stable URL and only reads; it creates nothing.
    url = f'https://calendar.google.com/calendar/u/0/r/search/{quote(query)}'
    return [
        {'action': 'create_tab', 'args': {'url': url, 'active': True}},
        {'action': 'get_page_info', 'verify': {'url_contains': 'calendar.google.com'}},
    ]


SPECS: list[SkillSpec] = [
    SkillSpec(
        name='gmail.open_inbox',
        description='Open the Gmail inbox in a new tab. Read-only: never sends, deletes or labels anything.',
        category='google',
        url_patterns=(r'https?://mail\.google\.com/',),
        params={'read_tabs': 'Optional boolean: also snapshot the page after load (default false).'},
        builder=_open_inbox,
        examples=('gmail.open_inbox',),
    ),
    SkillSpec(
        name='gmail.search',
        description=(
            'Open Gmail search for a query and list conversation-row links so '
            'emails can be read/summarised. Read-only.'
        ),
        category='google',
        url_patterns=(r'https?://mail\.google\.com/.*#search/',),
        params={'query': 'Search text, 1-300 characters.'},
        builder=_search_mail,
        examples=('gmail.search {"query": "from:aws billing"}',),
    ),
    SkillSpec(
        name='calendar.open',
        description='Open Google Calendar (week/day/month/agenda). Read-only.',
        category='google',
        url_patterns=(r'https?://calendar\.google\.com/',),
        params={'view': 'week (default), day, month or agenda.'},
        builder=_open_calendar,
    ),
    SkillSpec(
        name='calendar.search_events',
        description='Search Google Calendar for events matching a query. Read-only: never creates or edits events.',
        category='google',
        url_patterns=(r'https?://calendar\.google\.com/.*#search/',),
        params={'query': 'Event search text, 1-300 characters.'},
        builder=_find_events,
    ),
]
