"""Google Workspace browser skills (Gmail, Calendar, Drive, Docs, Sheets,
Slides, Forms, Contacts, Keep, Photos, Meet, YouTube).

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

import re
from typing import Any
from urllib.parse import quote

from aether.browser_skills import SkillError, SkillSpec, _require_str

MAX_QUERY = 300

# Google file ids: letters, digits, dash and underscore. Never a path.
_FILE_ID = re.compile(r'^[A-Za-z0-9_-]{8,200}$')


def _require_file_id(params: dict[str, Any], key: str) -> str:
    value = _require_str(params, key, max_len=200)
    assert value is not None
    if not _FILE_ID.match(value):
        raise SkillError(
            'INVALID_PARAMS',
            f'parameter "{key}" must be a file id of 8-200 letters, digits, "-" or "_"',
        )
    return value


def _open_page(url: str, marker: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    """Create one tab, verify it landed on the expected site, optionally snapshot."""
    read_tabs = params.get('read_tabs', False)
    if not isinstance(read_tabs, bool):
        raise SkillError('INVALID_PARAMS', 'parameter "read_tabs" must be a boolean')
    steps = [
        {'action': 'create_tab', 'args': {'url': url, 'active': True}},
        {'action': 'get_page_info', 'verify': {'url_contains': marker}},
    ]
    if read_tabs:
        steps.append({'action': 'get_page_info'})
    return steps


def _open_drive(params: dict[str, Any]) -> list[dict[str, Any]]:
    return _open_page('https://drive.google.com/drive/u/0/my-drive', 'drive.google.com', params)


def _search_drive(params: dict[str, Any]) -> list[dict[str, Any]]:
    query = _require_str(params, 'query', max_len=MAX_QUERY)
    assert query is not None
    url = f'https://drive.google.com/drive/u/0/search?q={quote(query)}'
    return _open_page(url, 'drive.google.com', params)


def _open_doc(params: dict[str, Any]) -> list[dict[str, Any]]:
    doc_id = _require_file_id(params, 'document_id')
    return _open_page(f'https://docs.google.com/document/d/{doc_id}/edit', 'docs.google.com', params)


def _open_sheet(params: dict[str, Any]) -> list[dict[str, Any]]:
    sheet_id = _require_file_id(params, 'spreadsheet_id')
    return _open_page(f'https://docs.google.com/spreadsheets/d/{sheet_id}/edit', 'docs.google.com', params)


def _open_slides(params: dict[str, Any]) -> list[dict[str, Any]]:
    deck_id = _require_file_id(params, 'presentation_id')
    return _open_page(f'https://docs.google.com/presentation/d/{deck_id}/edit', 'docs.google.com', params)


def _open_form(params: dict[str, Any]) -> list[dict[str, Any]]:
    form_id = _require_file_id(params, 'form_id')
    return _open_page(f'https://docs.google.com/forms/d/{form_id}/edit', 'docs.google.com', params)


def _open_contacts(params: dict[str, Any]) -> list[dict[str, Any]]:
    return _open_page('https://contacts.google.com/', 'contacts.google.com', params)


def _open_keep(params: dict[str, Any]) -> list[dict[str, Any]]:
    return _open_page('https://keep.google.com/', 'keep.google.com', params)


def _open_photos(params: dict[str, Any]) -> list[dict[str, Any]]:
    return _open_page('https://photos.google.com/', 'photos.google.com', params)


def _open_meet(params: dict[str, Any]) -> list[dict[str, Any]]:
    return _open_page('https://meet.google.com/', 'meet.google.com', params)


def _open_youtube(params: dict[str, Any]) -> list[dict[str, Any]]:
    return _open_page('https://www.youtube.com/', 'youtube.com', params)


def _search_youtube(params: dict[str, Any]) -> list[dict[str, Any]]:
    query = _require_str(params, 'query', max_len=MAX_QUERY)
    assert query is not None
    url = f'https://www.youtube.com/results?search_query={quote(query)}'
    return _open_page(url, 'youtube.com', params)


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

    SkillSpec(
        name='drive.open',
        description='Open Google Drive (My Drive). Read-only.',
        category='google',
        url_patterns=(r'https?://drive\.google\.com/',),
        params={'read_tabs': 'Optional boolean: also snapshot the page after load (default false).'},
        builder=_open_drive,
        examples=('drive.open',),
    ),
    SkillSpec(
        name='drive.search',
        description='Search Google Drive for files matching a query. Read-only: never moves, shares or deletes a file.',
        category='google',
        url_patterns=(r'https?://drive\.google\.com/.*/search',),
        params={'query': 'Search text, 1-300 characters.'},
        builder=_search_drive,
        examples=('drive.search {"query": "resume pdf"}',),
    ),
    SkillSpec(
        name='docs.open',
        description='Open one Google Doc by its file id. Read-only; never edits the document.',
        category='google',
        url_patterns=(r'https?://docs\.google\.com/document/',),
        params={'document_id': 'Google Docs file id (letters, digits, - and _).'},
        builder=_open_doc,
    ),
    SkillSpec(
        name='sheets.open',
        description='Open one Google Sheet by its file id. Read-only; never edits a cell.',
        category='google',
        url_patterns=(r'https?://docs\.google\.com/spreadsheets/',),
        params={'spreadsheet_id': 'Google Sheets file id (letters, digits, - and _).'},
        builder=_open_sheet,
    ),
    SkillSpec(
        name='slides.open',
        description='Open one Google Slides deck by its file id. Read-only; never edits a slide.',
        category='google',
        url_patterns=(r'https?://docs\.google\.com/presentation/',),
        params={'presentation_id': 'Google Slides file id (letters, digits, - and _).'},
        builder=_open_slides,
    ),
    SkillSpec(
        name='forms.open',
        description='Open one Google Form editor by its file id. Read-only; never edits or sends a form.',
        category='google',
        url_patterns=(r'https?://docs\.google\.com/forms/',),
        params={'form_id': 'Google Forms file id (letters, digits, - and _).'},
        builder=_open_form,
    ),
    SkillSpec(
        name='contacts.open',
        description='Open Google Contacts. Read-only.',
        category='google',
        url_patterns=(r'https?://contacts\.google\.com/',),
        params={'read_tabs': 'Optional boolean: also snapshot the page after load (default false).'},
        builder=_open_contacts,
    ),
    SkillSpec(
        name='keep.open',
        description='Open Google Keep notes. Read-only.',
        category='google',
        url_patterns=(r'https?://keep\.google\.com/',),
        params={'read_tabs': 'Optional boolean: also snapshot the page after load (default false).'},
        builder=_open_keep,
    ),
    SkillSpec(
        name='photos.open',
        description='Open Google Photos. Read-only.',
        category='google',
        url_patterns=(r'https?://photos\.google\.com/',),
        params={'read_tabs': 'Optional boolean: also snapshot the page after load (default false).'},
        builder=_open_photos,
    ),
    SkillSpec(
        name='meet.open',
        description='Open Google Meet. Read-only: joins nothing and starts no call.',
        category='google',
        url_patterns=(r'https?://meet\.google\.com/',),
        params={'read_tabs': 'Optional boolean: also snapshot the page after load (default false).'},
        builder=_open_meet,
    ),
    SkillSpec(
        name='youtube.open',
        description='Open YouTube home in a new tab. Read-only.',
        category='google',
        url_patterns=(r'https?://(www\.)?youtube\.com/?$',),
        params={'read_tabs': 'Optional boolean: also snapshot the page after load (default false).'},
        builder=_open_youtube,
    ),
    SkillSpec(
        name='youtube.search',
        description='Open a YouTube search for a query. Read-only: never plays, likes or subscribes.',
        category='google',
        url_patterns=(r'https?://(www\.)?youtube\.com/results',),
        params={'query': 'Search text, 1-300 characters.'},
        builder=_search_youtube,
        examples=('youtube.search {"query": "kubernetes crashloopbackoff"}',),
    ),
]
