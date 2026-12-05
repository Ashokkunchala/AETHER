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
    # MEDIUM+ must require confirmation through the shared registry semantics.
    for name, spec in ACTIONS.items():
        if spec.risk >= Risk.MEDIUM:
            assert name == 'close_tab', f'{name} should be classified carefully'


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
    assert 'args' not in entry and '42' not in str(entry)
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
