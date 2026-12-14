"""The chat approval card: what it shows, and what it refuses to show.

The card is the only place a Gmail send can be approved from the conversation,
so what it renders has to match the exact payload the approve route executes.
The describer is plain data (``app/static/approvals.js``) and is exercised here
directly with Node, plus a wiring check that the page actually loads it.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DESCRIBER = ROOT / 'app/static/approvals.js'
PAGE = ROOT / 'app/static/index.html'

CALENDAR_ITEM = {
    'id': 7,
    'provider': 'google_calendar',
    'action': 'create',
    'expires_at': '2026-12-14T13:05:00+00:00',
    'payload': {
        'title': 'Standup',
        'start': '2026-12-14T16:00:00+05:30',
        'end': '2026-12-14T16:30:00+05:30',
        'location': '',
        'description': '',
    },
}

EMAIL_ITEM = {
    'id': 9,
    'provider': 'gmail',
    'action': 'send',
    'expires_at': '2026-12-14T13:05:00+00:00',
    'payload': {
        'to': 'swati.nagdeo@theom.ai',
        'subject': 'Interview tomorrow',
        'body': 'I am sorry for the late notice.\nCould we move it to tomorrow?',
    },
}


def describe(items):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node required for the approval card tests')
    program = (
        "const fs=require('node:fs'),vm=require('node:vm');"
        "const ctx={window:{}};vm.runInNewContext(fs.readFileSync(process.argv[1],'utf8'),ctx);"
        "const items=JSON.parse(process.argv[2]);"
        "process.stdout.write(JSON.stringify(items.map(ctx.window.AETHERApprovals.describeApproval)));"
    )
    result = subprocess.run(
        [node, '-e', program, str(DESCRIBER), json.dumps(items)],
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def test_a_gmail_send_shows_the_exact_recipient_subject_and_body():
    view = describe([EMAIL_ITEM])[0]
    assert view['kind'] == 'email'
    assert [row[0] for row in view['rows']] == ['To', 'Subject', 'Body']
    assert view['rows'][0][1] == 'swati.nagdeo@theom.ai'
    assert view['rows'][1][1] == 'Interview tomorrow'
    assert view['rows'][2][1] == EMAIL_ITEM['payload']['body']
    assert view['approveLabel'] == 'Approve and send'
    assert 'Nothing is sent' in view['head']
    assert 'sent from Gmail' in view['approvedMessage']


def test_a_calendar_create_still_renders_as_before():
    view = describe([CALENDAR_ITEM])[0]
    assert view['kind'] == 'calendar'
    assert [row[0] for row in view['rows']] == [
        'Title', 'Start', 'End', 'Location', 'Description', 'Calendar'
    ]
    assert view['rows'][3][1] == '(none)'
    assert view['approveLabel'] == 'Approve and create'
    assert 'Nothing is created' in view['head']


def test_approvals_it_cannot_describe_are_left_out_of_the_card():
    items = [
        {'id': 1, 'provider': 'whatsapp', 'action': 'send', 'payload': {'to': '+91', 'body': 'x'}},
        {'id': 2, 'provider': 'google_calendar', 'action': 'delete', 'payload': {'event_id': 'e'}},
        {'id': 3, 'provider': 'gmail', 'action': 'delete', 'payload': {}},
        {'id': 4, 'provider': 'google_calendar', 'action': 'create', 'payload': {'title': 'Kept'}},
        {'id': 5, 'provider': 'gmail', 'action': 'send', 'payload': {'to': 'a@b.com', 'subject': 's', 'body': 'b'}},
        None,
        {},
    ]
    views = describe(items)
    assert views[0] is None
    assert views[1] is None
    assert views[2] is None
    assert views[3] is not None
    assert views[4] is not None
    assert views[5] is None
    assert views[6] is None


def test_the_page_loads_the_describer_before_it_renders_cards():
    html = PAGE.read_text()
    tag = '<script src="/static/approvals.js"></script>'
    assert tag in html
    # A tag after the page script would leave the first render with no cards.
    assert html.index(tag) < html.index('window.AETHERApprovals')
    assert 'AETHERApprovals.describeApproval' in html
    assert 'Approve and send' not in html  # labels live in approvals.js only


def test_the_describer_is_a_static_file_the_page_can_serve():
    assert DESCRIBER.is_file()
    source = DESCRIBER.read_text()
    assert 'gmail' in source and 'google_calendar' in source
