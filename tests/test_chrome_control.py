"""Unit tests for the Chrome command engine (validation, risk, approvals, bridge).

Everything runs against an in-memory fake extension session - no Chrome, no
network, no production security database.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from aether.chrome_control import (
    ACTIONS,
    APPROVAL_TTL_S,
    ChromeBridge,
    ChromeEngine,
    ChromeError,
    action_catalogue,
)
from aether.security import SecurityStore
from aether.tools.registry import Risk

REPO_ROOT = Path(__file__).resolve().parent.parent


class FakeExtensionSession:
    """Stands in for the native-host WebSocket: answers execute frames."""

    def __init__(self, bridge: ChromeBridge, *, result=None, error=None, silent=False):
        self.bridge = bridge
        self.result = result if result is not None else {}
        self.error = error
        self.silent = silent
        self.sent: list[dict] = []

    async def send(self, message: dict) -> None:
        self.sent.append(message)
        if message.get('type') != 'execute' or self.silent:
            return
        if self.error is not None:
            self.bridge.deliver({'type': 'result', 'id': message['id'], 'ok': False, 'error': self.error})
        else:
            payload = dict(self.result)
            payload.setdefault('echo_action', message['action'])
            payload.setdefault('echo_args', message['args'])
            self.bridge.deliver({'type': 'result', 'id': message['id'], 'ok': True, 'result': payload})


@pytest.fixture
def engine(tmp_path):
    store = SecurityStore(tmp_path / 'security.db')
    bridge = ChromeBridge()
    eng = ChromeEngine(store=store, bridge=bridge)
    session = FakeExtensionSession(bridge)
    assert bridge.attach(session)
    eng._test_session = session  # noqa: SLF001 - test convenience handle
    return eng


def audit_outcomes(engine, tool):
    with engine.store.connect() as db:
        rows = db.execute(
            'SELECT outcome FROM execution_audit WHERE tool=? ORDER BY id', (tool,)
        ).fetchall()
    return [row[0] for row in rows]


# --------------------------------------------------------------------------
# Catalogue / parity
# --------------------------------------------------------------------------

def test_catalogue_lists_every_action_with_risk():
    catalogue = action_catalogue()
    assert set(catalogue) == set(ACTIONS)
    assert catalogue['close_tab']['risk'] == 'medium'
    assert catalogue['list_tabs']['risk'] == 'low'
    assert catalogue['ping']['risk'] == 'safe'
    assert catalogue['click']['risk'] == 'low'
    assert catalogue['fill_form']['risk'] == 'medium'
    assert catalogue['select_option']['risk'] == 'medium'
    # MEDIUM+ must require confirmation through the shared registry semantics.
    for name, spec in ACTIONS.items():
        if spec.risk >= Risk.MEDIUM:
            assert name in ('close_tab', 'fill_form', 'select_option'), (
                f'{name} should be classified carefully'
            )


def test_dispatcher_action_parity_with_extension():
    """Engine ACTIONS must exactly match the extension dispatcher handlers."""
    source = (REPO_ROOT / 'chrome_extension' / 'dispatcher.js').read_text(encoding='utf-8')
    match = re.search(r'const ACTION_HANDLERS = \{(.*?)\n\};', source, re.S)
    assert match, 'ACTION_HANDLERS block not found in dispatcher.js'
    # Handlers are declared as `  async name(args) {` method shorthand.
    js_actions = set(re.findall(r'^  (?:async )?(\w+)\(', match.group(1), re.M))
    assert js_actions == set(ACTIONS), (
        f'engine-only: {sorted(set(ACTIONS) - js_actions)}; '
        f'dispatcher-only: {sorted(js_actions - set(ACTIONS))}'
    )


def test_manifest_declares_pinned_key_and_bridge_files():
    import json

    manifest = json.loads((REPO_ROOT / 'chrome_extension' / 'manifest.json').read_text(encoding='utf-8'))
    assert manifest['manifest_version'] == 3
    assert len(manifest['key']) > 100  # pinned ID so allowed_origins can be exact
    assert manifest['background']['service_worker'] == 'background.js'
    assert 'nativeMessaging' in manifest['permissions']  # required by chrome.runtime.connectNative
    assert 'scripting' in manifest['permissions']  # on-demand content.js injection for existing tabs
    assert set(manifest['permissions']) <= {'tabs', 'storage', 'sidePanel', 'nativeMessaging', 'scripting'}
    assert manifest['side_panel']['default_path'] == 'sidepanel.html'
    for icon in ('icons/icon16.png', 'icons/icon48.png', 'icons/icon128.png'):
        assert (REPO_ROOT / 'chrome_extension' / icon).is_file()


# --------------------------------------------------------------------------
# LOW-risk execution
# --------------------------------------------------------------------------

async def test_low_risk_command_executes_through_bridge(engine):
    result = await engine.submit('list_tabs', {})
    assert result['status'] == 'ok'
    assert result['action'] == 'list_tabs'
    assert result['result']['echo_action'] == 'list_tabs'
    assert engine._test_session.sent[0]['type'] == 'execute'  # noqa: SLF001
    assert audit_outcomes(engine, 'chrome.list_tabs') == ['started', 'completed']


async def test_ping_is_safe_and_needs_no_bridge_wait(engine):
    result = await engine.submit('ping', None)
    assert result == {'status': 'ok', 'action': 'ping', 'result': {'echo_action': 'ping', 'echo_args': {}}}


async def test_create_tab_normalises_url(engine):
    result = await engine.submit('create_tab', {'url': 'HTTPS://Example.com/path', 'active': False})
    assert result['status'] == 'ok'
    # The engine validates but does not rewrite; the extension normalises via URL().
    assert result['result']['echo_args'] == {'url': 'HTTPS://Example.com/path', 'active': False}


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

async def test_unknown_action_rejected(engine):
    with pytest.raises(ChromeError) as exc:
        await engine.submit('format_disk', {})
    assert exc.value.code == 'INVALID_ACTION'
    assert 'close_tab' in exc.value.message  # lists allowed actions


async def test_unknown_field_rejected(engine):
    with pytest.raises(ChromeError) as exc:
        await engine.submit('list_tabs', {'tab_id': 1})
    assert exc.value.code == 'INVALID_ARGS'
    assert 'unknown fields' in exc.value.message


@pytest.mark.parametrize('url', [
    'javascript:alert(1)',
    'data:text/html,<h1>x</h1>',
    'file:///C:/secret.txt',
    'ftp://example.com/x',
    'https://user:pass@example.com/',
    'https:///nohost',
    'example.com',          # must be absolute
    '',
])
async def test_unsafe_urls_rejected(engine, url):
    with pytest.raises(ChromeError) as exc:
        await engine.submit('navigate', {'url': url})
    assert exc.value.code in ('INVALID_URL', 'UNSUPPORTED_URL', 'INVALID_ARGS')


async def test_tab_id_type_checked(engine):
    with pytest.raises(ChromeError) as exc:
        await engine.submit('activate_tab', {'tab_id': 'all'})
    assert exc.value.code == 'INVALID_ARGS'
    with pytest.raises(ChromeError):
        await engine.submit('activate_tab', {'tab_id': -1})
    with pytest.raises(ChromeError):
        await engine.submit('activate_tab', {'tab_id': True})  # bool is not a tab id


async def test_timeout_s_bounds(engine):
    with pytest.raises(ChromeError) as exc:
        await engine.submit('list_tabs', {}, timeout_s=0.5)
    assert exc.value.code == 'INVALID_ARGS'


# --------------------------------------------------------------------------
# Approvals (MEDIUM+)
# --------------------------------------------------------------------------

async def test_medium_risk_requires_approval_then_executes(engine):
    response = await engine.submit('close_tab', {'tab_id': 7})
    assert response['status'] == 'approval_required'
    assert response['risk'] == 'medium'
    assert response['expires_in_s'] == APPROVAL_TTL_S
    # Nothing reached the extension before approval.
    assert [m for m in engine._test_session.sent if m['type'] == 'execute'] == []  # noqa: SLF001
    assert 'approval_required' in audit_outcomes(engine, 'chrome.close_tab')

    result = await engine.decide(response['pending_id'], approve=True)
    assert result['status'] == 'ok'
    assert result['result']['echo_args'] == {'tab_id': 7}
    assert audit_outcomes(engine, 'chrome.close_tab') == [
        'approval_required', 'started', 'completed',
    ]


async def test_denied_approval_never_executes(engine):
    response = await engine.submit('close_tab', {'tab_id': 7})
    result = await engine.decide(response['pending_id'], approve=False)
    assert result == {'status': 'denied', 'action': 'close_tab'}
    assert engine._test_session.sent == []  # noqa: SLF001
    assert audit_outcomes(engine, 'chrome.close_tab') == ['approval_required', 'denied']


async def test_approval_is_single_use(engine):
    response = await engine.submit('close_tab', {'tab_id': 3})
    await engine.decide(response['pending_id'], approve=True)
    with pytest.raises(ChromeError) as exc:
        await engine.decide(response['pending_id'], approve=True)
    assert exc.value.code == 'APPROVAL_UNKNOWN'


async def test_unknown_pending_id_rejected(engine):
    with pytest.raises(ChromeError) as exc:
        await engine.decide('does-not-exist', approve=True)
    assert exc.value.code == 'APPROVAL_UNKNOWN'


async def test_approvals_listing_hides_arguments(engine):
    await engine.submit('close_tab', {'tab_id': 42})
    listing = engine.list_approvals()
    assert len(listing) == 1
    entry = listing[0]
    assert entry['action'] == 'close_tab'
    assert 'args' not in entry and 'tab_id' not in str(entry)
    assert set(entry) == {'pending_id', 'action', 'risk', 'age_s'}


# --------------------------------------------------------------------------
# Stop / offline / failure paths
# --------------------------------------------------------------------------

async def test_engine_stop_blocks_new_commands_and_fails_pending(engine):
    silent = FakeExtensionSession(engine.bridge, silent=True)
    engine.bridge.detach(engine._test_session)  # noqa: SLF001
    engine.bridge.attach(silent)

    in_flight = asyncio.create_task(engine.submit('list_tabs', {}, timeout_s=30))
    await asyncio.sleep(0.05)
    status = engine.set_stopped(True)
    assert status['stopped'] is True and status['engine_stopped'] is True

    with pytest.raises(ChromeError) as exc:
        await in_flight
    assert exc.value.code == 'STOPPED'

    with pytest.raises(ChromeError) as exc:
        await engine.submit('list_tabs', {})
    assert exc.value.code == 'STOPPED'

    # Resume restores service; swap the silent session for a responsive one.
    engine.set_stopped(False)
    engine.bridge.detach(silent)
    engine.bridge.attach(FakeExtensionSession(engine.bridge))
    result = await engine.submit('list_tabs', {})
    assert result['status'] == 'ok'


async def test_global_security_stop_blocks_engine(engine):
    engine.store.set_stop(True)
    try:
        with pytest.raises(ChromeError) as exc:
            await engine.submit('list_tabs', {})
        assert exc.value.code == 'STOPPED'
        assert engine.status()['global_stop'] is True
    finally:
        engine.store.set_stop(False)


async def test_bridge_offline_error():
    import os
    import tempfile

    fd, path = tempfile.mkstemp(suffix='.db')
    os.close(fd)
    os.unlink(path)
    engine = ChromeEngine(store=SecurityStore(path), bridge=ChromeBridge())
    with pytest.raises(ChromeError) as exc:
        await engine.submit('list_tabs', {})
    assert exc.value.code == 'BRIDGE_OFFLINE'


async def test_extension_error_is_propagated(engine):
    engine.bridge.detach(engine._test_session)  # noqa: SLF001
    failing = FakeExtensionSession(engine.bridge, error={'code': 'NO_TAB', 'message': 'tab 5 does not exist'})
    engine.bridge.attach(failing)
    with pytest.raises(ChromeError) as exc:
        await engine.submit('activate_tab', {'tab_id': 5})
    assert exc.value.code == 'NO_TAB'
    assert 'does not exist' in exc.value.message
    assert audit_outcomes(engine, 'chrome.activate_tab') == ['started', 'failed:NO_TAB']


async def test_silent_extension_times_out(engine):
    engine.bridge.detach(engine._test_session)  # noqa: SLF001
    engine.bridge.attach(FakeExtensionSession(engine.bridge, silent=True))
    with pytest.raises(ChromeError) as exc:
        await engine.submit('list_tabs', {}, timeout_s=1)
    assert exc.value.code == 'TIMEOUT'


async def test_status_shape(engine):
    status = engine.status()
    assert status['bridge_connected'] is True
    assert status['stopped'] is False
    assert status['protocol'] == 1
    assert set(status['actions']) == set(ACTIONS)
    assert status['actions']['close_tab'] == {
        'risk': 'medium',
        'summary': 'Close a tab (requires approval).',
    }


async def test_detach_fails_pending_commands(engine):
    silent = FakeExtensionSession(engine.bridge, silent=True)
    engine.bridge.detach(engine._test_session)  # noqa: SLF001
    engine.bridge.attach(silent)
    in_flight = asyncio.create_task(engine.submit('list_tabs', {}, timeout_s=30))
    await asyncio.sleep(0.05)
    engine.bridge.detach(silent)
    with pytest.raises(ChromeError) as exc:
        await in_flight
    assert exc.value.code == 'BRIDGE_OFFLINE'


# --------------------------------------------------------------------------
# Phase 2: DOM interaction actions
# --------------------------------------------------------------------------

def _swap_session(engine, **kwargs):
    """Replace the fixture session with a purpose-built fake."""
    engine.bridge.detach(engine._test_session)  # noqa: SLF001
    session = FakeExtensionSession(engine.bridge, **kwargs)
    engine.bridge.attach(session)
    engine._test_session = session  # noqa: SLF001
    return session


async def test_new_interactions_dispatch_through_bridge(engine):
    for action, args in (
        ('find_elements', {'selector': 'form', 'limit': 5}),
        ('scroll', {'direction': 'down', 'amount': 400}),
        ('wait_ready', {'timeout_ms': 2000}),
        ('read_tabs', {}),
    ):
        result = await engine.submit(action, args)
        assert result['status'] == 'ok', action
        assert result['result']['echo_args'] == args, action
        assert audit_outcomes(engine, f'chrome.{action}') == ['started', 'completed']


async def test_fill_form_and_select_option_require_approval(engine):
    fill = await engine.submit('fill_form', {'fields': [{'selector': '#q', 'value': 'hello'}]})
    assert fill['status'] == 'approval_required'
    assert fill['risk'] == 'medium'
    select = await engine.submit('select_option', {'selector': '#region', 'value': 'us-east-1'})
    assert select['status'] == 'approval_required'
    # Nothing executed before the decisions.
    assert [m for m in engine._test_session.sent if m['type'] == 'execute'] == []  # noqa: SLF001

    fill_result = await engine.decide(fill['pending_id'], approve=True)
    assert fill_result['status'] == 'ok'
    assert fill_result['result']['echo_args'] == {
        'fields': [{'selector': '#q', 'value': 'hello'}],
    }
    select_result = await engine.decide(select['pending_id'], approve=True)
    assert select_result['status'] == 'ok'
    assert select_result['result']['echo_args'] == {'selector': '#region', 'value': 'us-east-1'}


async def test_benign_click_executes_without_approval(engine):
    result = await engine.submit('click', {'selector': 'button.save'})
    assert result['status'] == 'ok'
    assert audit_outcomes(engine, 'chrome.click') == ['started', 'completed']


async def test_dangerous_click_escalates_then_executes_after_approval(engine):
    session = _swap_session(
        engine,
        result={'needs_approval': True, 'matched': 'delete', 'label': 'Delete account'},
    )
    response = await engine.submit('click', {'selector': 'button.delete'})
    assert response['status'] == 'approval_required'
    assert response['reason'] == 'delete'
    assert response['label'] == 'Delete account'
    executes = [m for m in session.sent if m['type'] == 'execute']
    assert len(executes) == 1
    # Pre-approval the extension must NOT receive the approved flag.
    assert executes[0]['args'] == {'selector': 'button.delete'}

    # After approval the same click is re-dispatched with approved=true.
    session.result = {'clicked': True, 'label': 'Delete account', 'url': 'https://example.com/'}
    result = await engine.decide(response['pending_id'], approve=True)
    assert result['status'] == 'ok'
    executes = [m for m in session.sent if m['type'] == 'execute']
    assert len(executes) == 2
    assert executes[1]['args'] == {'selector': 'button.delete', 'approved': True}
    assert audit_outcomes(engine, 'chrome.click') == [
        'started', 'approval_required', 'started', 'completed',
    ]


async def test_dangerous_click_denied_never_reaches_the_page(engine):
    session = _swap_session(
        engine,
        result={'needs_approval': True, 'matched': 'pay', 'label': 'Pay now'},
    )
    response = await engine.submit('click', {'selector': 'button.pay'})
    assert response['status'] == 'approval_required'
    decision = await engine.decide(response['pending_id'], approve=False)
    assert decision == {'status': 'denied', 'action': 'click'}
    assert len([m for m in session.sent if m['type'] == 'execute']) == 1  # the inspection only
    assert audit_outcomes(engine, 'chrome.click') == ['started', 'approval_required', 'denied']


async def test_client_cannot_preapprove_a_click(engine):
    with pytest.raises(ChromeError) as exc:
        await engine.submit('click', {'selector': 'button', 'approved': True})
    assert exc.value.code == 'INVALID_ARGS'
    assert 'approved' in exc.value.message


@pytest.mark.parametrize('action,args', [
    ('click', {}),                                    # neither uid nor selector
    ('click', {'uid': 1, 'selector': 'a'}),           # both
    ('click', {'uid': 'one'}),                        # bad uid type
    ('fill_form', {'fields': []}),                    # empty
    ('fill_form', {'fields': [{'uid': 1, 'value': 'x'}] * 11}),  # over cap
    ('fill_form', {'fields': [{'selector': '#a', 'value': 'x' * 2001}]}),  # value too long
    ('fill_form', {'fields': [{'selector': '#a'}]}),  # missing value
    ('select_option', {'selector': '#a'}),            # missing value
    ('select_option', {'selector': '#a', 'value': ''}),  # empty value
    ('scroll', {'direction': 'north'}),               # bad direction
    ('scroll', {'direction': 'down', 'amount': 0}),   # bad amount
    ('wait_ready', {'timeout_ms': 100}),              # too short
    ('wait_ready', {'timeout_ms': 99999}),            # too long
    ('read_tabs', {'tab_ids': list(range(11))}),      # over cap
    ('read_tabs', {'tab_ids': ['all']}),              # bad id type
    ('find_elements', {'limit': 0}),                  # bad limit
    ('find_elements', {'selector': 'x' * 301}),       # selector too long
    ('screenshot', {'quality': 0.95}),                # quality out of range
    ('screenshot', {'max_width': 100}),               # width out of range
    ('screenshot', {'foo': 1}),                       # unknown field
])
async def test_phase2_argument_validation(engine, action, args):
    with pytest.raises(ChromeError) as exc:
        await engine.submit(action, args)
    assert exc.value.code == 'INVALID_ARGS'


async def test_screenshot_persists_file_and_strips_payload(engine, monkeypatch):
    import base64

    out_dir = Path(engine.store.path).parent / 'shots'
    monkeypatch.setenv('AETHER_SCREENSHOT_OUTPUT', str(out_dir))
    image_bytes = b'\x89PNG\r\n\x1a\n fake-pixel-data'
    payload = base64.b64encode(image_bytes).decode('ascii')
    _swap_session(
        engine,
        result={'mime': 'image/png', 'width': 4, 'height': 2, 'data_b64': payload},
    )

    result = await engine.submit('screenshot', {})
    assert result['status'] == 'ok'
    saved = result['result']
    assert 'data_b64' not in saved
    assert saved['bytes'] == len(image_bytes)
    assert saved['mime'] == 'image/png'
    path = Path(saved['path'])
    assert path.is_file()
    assert path.read_bytes() == image_bytes
    assert path.parent == out_dir.resolve()
    assert path.suffix == '.png'
    assert audit_outcomes(engine, 'chrome.screenshot') == ['started', 'completed']


async def test_screenshot_rejects_invalid_and_oversized_payloads(engine):
    import base64

    _swap_session(engine, result={'mime': 'image/png', 'data_b64': '!!!not-base64!!!'})
    with pytest.raises(ChromeError) as exc:
        await engine.submit('screenshot', {})
    assert exc.value.code == 'EXECUTION_FAILED'

    _swap_session(
        engine,
        result={'mime': 'image/png', 'data_b64': base64.b64encode(b'x' * 4_000_001).decode()},
    )
    with pytest.raises(ChromeError) as exc:
        await engine.submit('screenshot', {})
    assert exc.value.code == 'EXECUTION_FAILED'


# --------------------------------------------------------------------------
# Phase 2: content-script parity with aether/profile_browser.py
# --------------------------------------------------------------------------

def test_content_script_shares_sensitive_field_pattern():
    from aether.profile_browser import FORBIDDEN_NAME, TEXT_TYPES

    source = (REPO_ROOT / 'chrome_extension' / 'content.js').read_text(encoding='utf-8')
    match = re.search(r'const FORBIDDEN_NAME =\s*/(.+)/i;', source)
    assert match, 'FORBIDDEN_NAME regex not found in content.js'
    # Python carries (?i) inline; JS uses the /i flag - the body must match.
    assert match.group(1) == FORBIDDEN_NAME.pattern.removeprefix('(?i)')

    types_match = re.search(r'const TEXT_INPUT_TYPES = \[([^\]]+)\];', source)
    assert types_match, 'TEXT_INPUT_TYPES not found in content.js'
    js_types = {piece.strip().strip('\'"') for piece in types_match.group(1).split(',')}
    assert js_types == TEXT_TYPES
