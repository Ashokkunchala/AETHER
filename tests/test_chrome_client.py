"""Cross-process Chrome command routing (aether.chrome_client).

The native bridge is owned by one process (the backend). These tests pin the
routing rule: bridge owner -> local engine (honest BRIDGE_OFFLINE while the
extension is away), everyone else -> loopback HTTP. No Chrome, no network.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from aether import chrome_client
from aether.chrome_control import (
    ACTIONS,
    DEFAULT_COMMAND_TIMEOUT_S,
    ChromeBridge,
    ChromeEngine,
    ChromeError,
    Risk,
    set_engine,
)
from aether.security import SecurityStore

TOKEN = 'test-token-that-is-at-least-32-characters'


class ScriptedSession:
    """Answers execute frames immediately (same shape as the real bridge)."""

    def __init__(self, bridge: ChromeBridge):
        self.bridge = bridge
        self.sent: list[dict] = []

    async def send(self, message: dict) -> None:
        self.sent.append(message)
        if message.get('type') == 'execute':
            self.bridge.deliver({
                'type': 'result', 'id': message['id'], 'ok': True,
                'result': {'echo_action': message['action']},
            })


@pytest.fixture
def local_engine(tmp_path, monkeypatch):
    """An engine whose bridge attached once in this process (we ARE backend)."""
    store = SecurityStore(tmp_path / 'security.db')
    bridge = ChromeBridge()
    engine = ChromeEngine(store=store, bridge=bridge)
    session = ScriptedSession(bridge)
    assert bridge.attach(session)
    monkeypatch.setattr('aether.chrome_control._engine', engine)
    yield engine
    set_engine(None)


@pytest.fixture
def foreign_engine(tmp_path, monkeypatch):
    """An engine that never attached (a voice/CLI process's local singleton)."""
    store = SecurityStore(tmp_path / 'security.db')
    engine = ChromeEngine(store=store, bridge=ChromeBridge())
    monkeypatch.setattr('aether.chrome_control._engine', engine)
    yield engine
    set_engine(None)


# --------------------------------------------------------------------------
# Routing rule
# --------------------------------------------------------------------------

async def test_bridge_owner_runs_locally_even_while_extension_is_away(local_engine):
    local_engine.bridge.detach(local_engine.bridge._session)  # noqa: SLF001
    with pytest.raises(ChromeError) as exc:
        await chrome_client.submit_action('list_tabs', {})
    # Honest engine error, never a self-HTTP round trip.
    assert exc.value.code == 'BRIDGE_OFFLINE'


async def test_bridge_owner_status_stays_local_while_extension_is_away(local_engine):
    local_engine.bridge.detach(local_engine.bridge._session)  # noqa: SLF001
    status = await chrome_client.fetch_status()
    assert status['bridge_connected'] is False
    assert status['stopped'] is False


async def test_non_owner_routes_to_http(foreign_engine, monkeypatch):
    calls: list[tuple] = []

    async def fake_http_command(action, args, timeout_s=None):
        calls.append((action, args, timeout_s))
        return {'status': 'ok', 'result': {'via': 'http'}}

    monkeypatch.setattr(chrome_client, 'http_command', fake_http_command)
    out = await chrome_client.submit_action('list_tabs', {'limit': 3})
    assert out['result']['via'] == 'http'
    assert calls == [('list_tabs', {'limit': 3}, None)]


async def test_non_owner_status_routes_to_http(foreign_engine, monkeypatch):
    async def fake_http_status():
        return {'bridge_connected': True, 'stopped': False}

    monkeypatch.setattr(chrome_client, 'http_status', fake_http_status)
    status = await chrome_client.fetch_status()
    assert status['bridge_connected'] is True


async def test_bridge_owner_runs_sync_locally(local_engine):
    # submit_sync hops onto the bridge owner's loop; voice handlers call it
    # from worker threads, so exercise it the same way (asyncio.to_thread).
    local_engine.bridge.owner_loop = asyncio.get_running_loop()
    out = await asyncio.to_thread(chrome_client.submit_action_sync, 'list_tabs', {})
    assert out['result']['echo_action'] == 'list_tabs'


async def test_submit_sync_refuses_when_called_on_the_owner_loop(local_engine):
    local_engine.bridge.owner_loop = asyncio.get_running_loop()
    with pytest.raises(ChromeError) as exc:
        chrome_client.submit_action_sync('list_tabs', {})
    assert exc.value.code == 'INVALID_CALL'


def test_non_owner_sync_status_routes_to_http(foreign_engine, monkeypatch):
    def fake_status_sync():
        return {'bridge_connected': False, 'stopped': True}

    monkeypatch.setattr(chrome_client, 'http_status_sync', fake_status_sync)
    status = chrome_client.fetch_status_sync()
    assert status['stopped'] is True


# --------------------------------------------------------------------------
# Backend resolution (loopback-only, strong token)
# --------------------------------------------------------------------------

def test_resolve_backend_from_env():
    base, token = chrome_client.resolve_backend(
        env={'AETHER_API_TOKEN': TOKEN, 'PORT': '9123'},
        dotenv_path=Path('/nonexistent/.env'),
    )
    assert base == 'http://127.0.0.1:9123'
    assert token == TOKEN


def test_resolve_backend_refuses_non_loopback():
    for url in ('http://10.0.0.5:8000', 'https://example.com', 'http://192.168.1.9:1'):
        with pytest.raises(chrome_client.ConfigError, match='loopback'):
            chrome_client.resolve_backend(
                env={'AETHER_API_TOKEN': TOKEN, 'AETHER_BACKEND_URL': url},
                dotenv_path=Path('/nonexistent/.env'),
            )


@pytest.mark.parametrize('token', ['', 'short', 'replace_abcdefghijklmnop'])
def test_resolve_backend_refuses_weak_tokens(token):
    with pytest.raises(chrome_client.ConfigError, match='AETHER_API_TOKEN'):
        chrome_client.resolve_backend(
            env={'AETHER_API_TOKEN': token, 'PORT': '8000'},
            dotenv_path=Path('/nonexistent/.env'),
        )


@pytest.mark.parametrize('port', ['0', 'abc', '70000', '-1'])
def test_resolve_backend_refuses_bad_ports(port):
    with pytest.raises(chrome_client.ConfigError, match='PORT'):
        chrome_client.resolve_backend(
            env={'AETHER_API_TOKEN': TOKEN, 'PORT': port},
            dotenv_path=Path('/nonexistent/.env'),
        )


# --------------------------------------------------------------------------
# Voice allowlist and timeouts
# --------------------------------------------------------------------------

def test_voice_allowlist_is_read_only():
    from aether.chrome_client import VOICE_ALLOWED_ACTIONS

    # Page interaction and tab destruction never come from voice.
    for forbidden in ('click', 'fill_form', 'select_option', 'close_tab'):
        assert forbidden not in VOICE_ALLOWED_ACTIONS
    # Everything allowed exists in the catalogue and is SAFE/LOW.
    for action in VOICE_ALLOWED_ACTIONS:
        assert action in ACTIONS, f'{action} missing from ACTIONS'
        assert ACTIONS[action].risk in (Risk.SAFE, Risk.LOW)


def test_request_timeout_outlives_engine_command_timeout():
    # The HTTP client must not abort while the backend is still waiting on
    # the extension (engine default 30 s).
    assert chrome_client.REQUEST_TIMEOUT_S > DEFAULT_COMMAND_TIMEOUT_S


def test_error_payloads_never_fake_success():
    with pytest.raises(ChromeError) as exc:
        chrome_client._interpret({'status': 'error', 'error': {'code': 'STOPPED', 'message': 'paused'}})  # noqa: SLF001
    assert exc.value.code == 'STOPPED'
    with pytest.raises(ChromeError, match='non-object'):
        chrome_client._interpret(['not', 'a', 'dict'])  # noqa: SLF001
