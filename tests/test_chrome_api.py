"""HTTP + WebSocket API tests for the Chrome bridge (app.chrome_api).

Uses the shared TestClient pattern: token auth, a temporary SecurityStore and
an in-memory fake extension session - no Chrome and no production databases.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from aether.chrome_control import ChromeBridge, ChromeEngine, set_engine
from aether.security import SecurityStore
from app.main_enhanced import app

TOKEN = 'test-token-that-is-at-least-32-characters'
AUTH = {'Authorization': f'Bearer {TOKEN}'}

pytestmark = pytest.mark.usefixtures('manual_scheduler')


class AutoSession:
    """Fake extension session: immediately answers execute frames."""

    def __init__(self, bridge: ChromeBridge):
        self.bridge = bridge
        self.sent: list[dict] = []

    async def send(self, message: dict) -> None:
        self.sent.append(message)
        if message.get('type') == 'execute':
            self.bridge.deliver({
                'type': 'result',
                'id': message['id'],
                'ok': True,
                'result': {'echo_action': message['action'], 'echo_args': message['args']},
            })


@pytest.fixture(autouse=True)
def configured_engine(monkeypatch, tmp_path):
    from app.core.auth import TokenAuth
    from app.core.config import get_settings

    monkeypatch.setenv('AETHER_API_TOKEN', TOKEN)
    monkeypatch.setenv('AETHER_DB_PATH', str(tmp_path / 'aether.sqlite3'))
    get_settings.cache_clear()
    # Create the auth tables in the temporary database so invalid-token
    # attempts get a clean 401 instead of a missing-table error.
    TokenAuth()

    store = SecurityStore(tmp_path / 'security.db')
    engine = ChromeEngine(store=store, bridge=ChromeBridge())
    set_engine(engine)
    yield engine
    set_engine(None)
    get_settings.cache_clear()


@pytest.fixture
def engine(configured_engine):
    return configured_engine


@pytest.fixture
def connected_engine(engine):
    session = AutoSession(engine.bridge)
    assert engine.bridge.attach(session)
    engine.test_session = session
    return engine


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


# --------------------------------------------------------------------------
# Auth
# --------------------------------------------------------------------------

def test_status_requires_token(client):
    assert client.get('/api/chrome/status').status_code == 401
    assert client.get('/api/chrome/status', headers={'Authorization': 'Bearer wrong'}).status_code == 401


def test_command_requires_token(client):
    response = client.post('/api/chrome/command', json={'action': 'ping'})
    assert response.status_code == 401


def test_unconfigured_token_returns_503(monkeypatch, tmp_path):
    from app.core.config import get_settings

    monkeypatch.setenv('AETHER_API_TOKEN', 'replace_me')
    get_settings.cache_clear()
    try:
        with TestClient(app) as test_client:
            assert test_client.get('/api/chrome/status').status_code == 503
    finally:
        get_settings.cache_clear()


# --------------------------------------------------------------------------
# HTTP command surface
# --------------------------------------------------------------------------

def test_status_lists_bridge_and_actions(client, engine):
    response = client.get('/api/chrome/status', headers=AUTH)
    assert response.status_code == 200
    payload = response.json()
    assert payload['bridge_connected'] is False
    assert payload['stopped'] is False
    assert payload['protocol'] == 1
    assert 'close_tab' in payload['actions']
    assert payload['actions']['close_tab']['risk'] == 'medium'


def test_command_executes_through_attached_bridge(client, connected_engine):
    response = client.post(
        '/api/chrome/command', headers=AUTH, json={'action': 'list_tabs', 'args': {}},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload['status'] == 'ok'
    assert payload['result']['echo_action'] == 'list_tabs'
    assert connected_engine.test_session.sent[0]['type'] == 'execute'


def test_command_validation_error_is_structured(client, engine):
    response = client.post(
        '/api/chrome/command', headers=AUTH,
        json={'action': 'navigate', 'args': {'url': 'javascript:alert(1)'}},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload['status'] == 'error'
    assert payload['error']['code'] in ('UNSUPPORTED_URL', 'INVALID_URL')


def test_unknown_action_is_structured(client, engine):
    response = client.post('/api/chrome/command', headers=AUTH, json={'action': 'rm_rf'})
    payload = response.json()
    assert payload['error']['code'] == 'INVALID_ACTION'
    assert payload['status'] == 'error'


def test_bridge_offline_is_structured(client, engine):
    response = client.post('/api/chrome/command', headers=AUTH, json={'action': 'list_tabs'})
    payload = response.json()
    assert payload['error']['code'] == 'BRIDGE_OFFLINE'


def test_approval_round_trip_over_http(client, connected_engine):
    response = client.post(
        '/api/chrome/command', headers=AUTH,
        json={'action': 'close_tab', 'args': {'tab_id': 9}},
    )
    pending = response.json()
    assert pending['status'] == 'approval_required'
    assert pending['risk'] == 'medium'
    assert connected_engine.test_session.sent == []

    listing = client.get('/api/chrome/approvals', headers=AUTH).json()
    assert listing['status'] == 'ok'
    assert listing['approvals'][0]['action'] == 'close_tab'
    assert 'args' not in listing['approvals'][0]

    decision = client.post(
        '/api/chrome/decision', headers=AUTH,
        json={'pending_id': pending['pending_id'], 'approve': True},
    ).json()
    assert decision['status'] == 'ok'
    assert decision['result']['echo_args'] == {'tab_id': 9}


def test_denied_decision_over_http(client, connected_engine):
    pending = client.post(
        '/api/chrome/command', headers=AUTH,
        json={'action': 'close_tab', 'args': {'tab_id': 9}},
    ).json()
    decision = client.post(
        '/api/chrome/decision', headers=AUTH,
        json={'pending_id': pending['pending_id'], 'approve': False},
    ).json()
    assert decision == {'status': 'denied', 'action': 'close_tab'}
    assert connected_engine.test_session.sent == []


def test_decision_with_unknown_id(client, engine):
    decision = client.post(
        '/api/chrome/decision', headers=AUTH,
        json={'pending_id': 'nope', 'approve': True},
    ).json()
    assert decision['error']['code'] == 'APPROVAL_UNKNOWN'


def test_stop_and_resume_endpoints(client, connected_engine):
    stopped = client.post('/api/chrome/stop', headers=AUTH, json={'enabled': True}).json()
    assert stopped['stopped'] is True

    blocked = client.post('/api/chrome/command', headers=AUTH, json={'action': 'list_tabs'}).json()
    assert blocked['error']['code'] == 'STOPPED'

    resumed = client.post('/api/chrome/stop', headers=AUTH, json={'enabled': False}).json()
    assert resumed['stopped'] is False
    ok = client.post('/api/chrome/command', headers=AUTH, json={'action': 'list_tabs'}).json()
    assert ok['status'] == 'ok'


def test_body_validation_rejects_missing_action(client, engine):
    response = client.post('/api/chrome/command', headers=AUTH, json={})
    assert response.status_code == 422


# --------------------------------------------------------------------------
# WebSocket bridge (native host transport)
# --------------------------------------------------------------------------

def test_bridge_rejects_missing_token(client, engine):
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect('/api/chrome/bridge'):
            pass
    assert exc_info.value.code == 4401


def test_bridge_rejects_bad_token(client, engine):
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect(
            '/api/chrome/bridge', headers={'Authorization': 'Bearer nope'},
        ):
            pass
    assert exc_info.value.code == 4401


def test_bridge_welcome_and_ui_round_trip(client, engine):
    with client.websocket_connect('/api/chrome/bridge', headers=AUTH) as websocket:
        welcome = websocket.receive_json()
        assert welcome['type'] == 'welcome'
        assert welcome['protocol'] == 1
        assert 'list_tabs' in welcome['actions']
        assert engine.bridge.connected is True

        websocket.send_json({'type': 'hello', 'protocol': 1, 'host_version': 'test/0'})
        websocket.send_json({
            'type': 'ui_request',
            'id': 'ui-1',
            'kind': 'command',
            'payload': {'action': 'list_tabs', 'args': {}},
        })

        execute = websocket.receive_json()
        assert execute['type'] == 'execute'
        assert execute['action'] == 'list_tabs'
        assert execute['id']

        websocket.send_json({
            'type': 'result', 'id': execute['id'], 'ok': True,
            'result': {'tabs': [{'id': 1, 'title': 'AETHER'}]},
        })

        response = websocket.receive_json()
        assert response['type'] == 'ui_response'
        assert response['id'] == 'ui-1'
        assert response['payload']['status'] == 'ok'
        assert response['payload']['result']['tabs'][0]['title'] == 'AETHER'

    # Detached after disconnect.
    assert engine.bridge.connected is False
    status = client.get('/api/chrome/status', headers=AUTH).json()
    assert status['bridge_connected'] is False


def test_bridge_ui_status_and_stop_kinds(client, engine):
    with client.websocket_connect('/api/chrome/bridge', headers=AUTH) as websocket:
        websocket.receive_json()  # welcome

        websocket.send_json({'type': 'ui_request', 'id': 's1', 'kind': 'status', 'payload': {}})
        status_response = websocket.receive_json()
        assert status_response['id'] == 's1'
        assert status_response['payload']['bridge_connected'] is True

        websocket.send_json({'type': 'ui_request', 'id': 'x1', 'kind': 'stop', 'payload': {'enabled': True}})
        stop_response = websocket.receive_json()
        assert stop_response['payload']['stopped'] is True

        websocket.send_json({'type': 'ui_request', 'id': 'c1', 'kind': 'command', 'payload': {'action': 'ping'}})
        blocked = websocket.receive_json()
        assert blocked['id'] == 'c1'
        assert blocked['payload']['error']['code'] == 'STOPPED'

        websocket.send_json({'type': 'ui_request', 'id': 'x2', 'kind': 'stop', 'payload': {'enabled': False}})
        resumed = websocket.receive_json()
        assert resumed['payload']['stopped'] is False


def test_bridge_rejects_second_concurrent_session(client, engine):
    with client.websocket_connect('/api/chrome/bridge', headers=AUTH) as websocket:
        websocket.receive_json()  # welcome
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect('/api/chrome/bridge', headers=AUTH):
                pass
        assert exc_info.value.code == 4409


def test_bridge_routes_extension_error_results(client, engine):
    with client.websocket_connect('/api/chrome/bridge', headers=AUTH) as websocket:
        websocket.receive_json()  # welcome
        websocket.send_json({
            'type': 'ui_request', 'id': 'e1', 'kind': 'command',
            'payload': {'action': 'activate_tab', 'args': {'tab_id': 4}},
        })
        execute = websocket.receive_json()
        websocket.send_json({
            'type': 'result', 'id': execute['id'], 'ok': False,
            'error': {'code': 'NO_TAB', 'message': 'tab 4 does not exist'},
        })
        response = websocket.receive_json()
        assert response['id'] == 'e1'
        assert response['payload']['error']['code'] == 'NO_TAB'


def test_bridge_drops_malformed_frames_without_disconnecting(client, engine):
    with client.websocket_connect('/api/chrome/bridge', headers=AUTH) as websocket:
        websocket.receive_json()  # welcome
        websocket.send_json({'type': 'nonsense'})
        websocket.send_json({'type': 'ui_request', 'id': 'ok1', 'kind': 'status', 'payload': {}})
        response = websocket.receive_json()
        assert response['id'] == 'ok1'
        assert response['payload']['bridge_connected'] is True


def test_bridge_drops_ui_request_with_invalid_id(client, engine):
    """A non-string id cannot match a pending panel request; drop it loudly
    instead of answering with id=None (which would orphan the panel promise)."""
    with client.websocket_connect('/api/chrome/bridge', headers=AUTH) as websocket:
        websocket.receive_json()  # welcome
        websocket.send_json({'type': 'ui_request', 'id': 123, 'kind': 'status', 'payload': {}})
        websocket.send_json({'type': 'ui_request', 'id': 'ok2', 'kind': 'status', 'payload': {}})
        response = websocket.receive_json()
        # Only the valid id is answered; the invalid one produced no frame.
        assert response['id'] == 'ok2'
        assert response['payload']['bridge_connected'] is True
