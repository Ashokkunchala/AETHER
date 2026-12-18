"""Voice + typed-fallback browser commands (Phase 5).

Covers the voice tool declarations (browser_status / browser_action) and the
AETHERUnified typed-command browser router. Chrome is never launched: every
chrome_client entry point is stubbed at the module boundary.
"""
from __future__ import annotations

import os
import sys

import pytest

# pyautogui reads $DISPLAY at import time, and aether.core.aether_unified pulls
# it in. On a headless runner that raises KeyError during collection and fails
# the whole run, so skip this module there instead of pretending it can run.
if sys.platform.startswith("linux") and not (
    os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
):
    pytest.skip(
        "needs a display: pyautogui reads $DISPLAY at import time",
        allow_module_level=True,
    )

from aether.chrome_control import ChromeError
from aether.core.aether_unified import AETHERUnified
from aether.core.agent import voice_tools

BROWSER_VOICE_TOOLS = {'browser_status', 'browser_action'}


# --------------------------------------------------------------------------
# Declarations / handler parity
# --------------------------------------------------------------------------

def test_browser_voice_tools_declared_and_handled():
    names = {tool['name'] for tool in voice_tools.TOOL_DECLARATIONS}
    assert BROWSER_VOICE_TOOLS <= names
    assert BROWSER_VOICE_TOOLS <= set(voice_tools._HANDLERS)  # noqa: SLF001


def test_browser_action_declaration_is_documented():
    decl = next(t for t in voice_tools.TOOL_DECLARATIONS if t['name'] == 'browser_action')
    assert 'action' in decl['parameters']['properties']
    assert decl['parameters']['required'] == ['action']
    # The model must be told about the approval boundary up front.
    assert 'approval' in decl['description'].lower()


def test_browser_action_declaration_distinguishes_listing_from_reading_tabs():
    decl = next(t for t in voice_tools.TOOL_DECLARATIONS if t['name'] == 'browser_action')
    description = decl['description']
    assert 'LIST open tabs' in description
    assert "action='list_tabs'" in description
    assert "action='read_tabs'" in description
    action_help = decl['parameters']['properties']['action']['description']
    assert 'list_tabs' in action_help and 'read_tabs' in action_help


# --------------------------------------------------------------------------
# browser_status
# --------------------------------------------------------------------------

def test_browser_status_reports_connected_bridge(monkeypatch):
    monkeypatch.setattr(
        'aether.chrome_client.fetch_status_sync',
        lambda: {'bridge_connected': True, 'stopped': False, 'pending_approvals': 2},
    )
    out = voice_tools._HANDLERS['browser_status'](None, {})  # noqa: SLF001
    assert out['success'] is True
    assert out['bridge_connected'] is True
    assert out['pending_approvals'] == 2
    assert 'connected' in out['message'].lower()


def test_browser_status_reports_disconnected_bridge(monkeypatch):
    monkeypatch.setattr(
        'aether.chrome_client.fetch_status_sync',
        lambda: {'bridge_connected': False, 'stopped': False, 'pending_approvals': 0},
    )
    out = voice_tools._HANDLERS['browser_status'](None, {})  # noqa: SLF001
    assert out['success'] is True
    assert out['bridge_connected'] is False
    assert 'NOT connected' in out['message']


def test_browser_status_surfaces_engine_error(monkeypatch):
    def boom():
        raise ChromeError('CONFIG', 'token missing')

    monkeypatch.setattr('aether.chrome_client.fetch_status_sync', boom)
    out = voice_tools._HANDLERS['browser_status'](None, {})  # noqa: SLF001
    assert out['success'] is False
    assert 'CONFIG' in out['error']


# --------------------------------------------------------------------------
# browser_action (voice allowlist)
# --------------------------------------------------------------------------

@pytest.mark.parametrize('action', ['click', 'fill_form', 'select_option', 'close_tab'])
def test_browser_action_refuses_page_interaction_from_voice(action, monkeypatch):
    def must_not_run(*_args, **_kwargs):
        pytest.fail('voice must never dispatch a page-interaction action')

    monkeypatch.setattr('aether.chrome_client.submit_action_sync', must_not_run)
    out = voice_tools._HANDLERS['browser_action'](None, {'action': action})  # noqa: SLF001
    assert out['success'] is False
    assert 'not allowed from voice' in out['error']


def test_browser_action_requires_action_argument():
    out = voice_tools._HANDLERS['browser_action'](None, {})  # noqa: SLF001
    assert out['success'] is False
    assert 'action is required' in out['error']


def test_browser_action_rejects_non_dict_args():
    out = voice_tools._HANDLERS['browser_action'](None, {'action': 'list_tabs', 'args': 'x'})  # noqa: SLF001
    assert out['success'] is False
    assert 'args must be an object' in out['error']


def test_browser_action_runs_allowlisted_action(monkeypatch):
    seen = {}

    def fake_submit(action, args, timeout_s=None):
        seen['action'] = action
        seen['args'] = args
        return {'status': 'ok', 'action': action, 'result': {'tabs': [{'id': 1}]}}

    monkeypatch.setattr('aether.chrome_client.submit_action_sync', fake_submit)
    out = voice_tools._HANDLERS['browser_action'](  # noqa: SLF001
        None, {'action': 'list_tabs', 'args': {}},
    )
    assert out['success'] is True
    assert out['status'] == 'ok'
    assert seen['action'] == 'list_tabs'


def test_browser_action_surfaces_approval_requirement(monkeypatch):
    monkeypatch.setattr(
        'aether.chrome_client.submit_action_sync',
        lambda *a, **k: {'status': 'approval_required', 'pending_id': 'p-1', 'action': 'create_tab'},
    )
    out = voice_tools._HANDLERS['browser_action'](None, {'action': 'create_tab'})  # noqa: SLF001
    assert out['success'] is True
    assert out['needs_approval'] is True
    assert 'side panel' in out['message'].lower()


def test_browser_action_surfaces_engine_error(monkeypatch):
    def boom(*_a, **_k):
        raise ChromeError('BRIDGE_OFFLINE', 'extension not connected')

    monkeypatch.setattr('aether.chrome_client.submit_action_sync', boom)
    out = voice_tools._HANDLERS['browser_action'](None, {'action': 'list_tabs'})  # noqa: SLF001
    assert out['success'] is False
    assert 'BRIDGE_OFFLINE' in out['error']


# --------------------------------------------------------------------------
# Typed-fallback router (_process_browser_command)
# --------------------------------------------------------------------------

async def _route(cmd: str, monkeypatch, *, submit=None, status=None, approvals=None, stop=None):
    """Run the router with chrome_client stubbed; return (response, calls)."""
    calls: list[tuple] = []

    async def fake_submit(action, args=None, timeout_s=None):
        calls.append(('submit', action, args))
        if submit is not None:
            result = submit(action, args)
            if isinstance(result, Exception):
                raise result
            return result
        return {'status': 'ok', 'result': {}}

    async def fake_status():
        calls.append(('status',))
        return status or {'bridge_connected': True, 'stopped': False}

    async def fake_approvals():
        calls.append(('approvals',))
        return approvals or []

    async def fake_stop(enabled):
        calls.append(('stop', enabled))
        return stop or {'stopped': enabled}

    monkeypatch.setattr('aether.chrome_client.submit_action', fake_submit)
    monkeypatch.setattr('aether.chrome_client.fetch_status', fake_status)
    monkeypatch.setattr('aether.chrome_client.fetch_approvals', fake_approvals)
    monkeypatch.setattr('aether.chrome_client.set_automation', fake_stop)
    response = await AETHERUnified._process_browser_command(None, cmd.lower(), cmd)  # noqa: SLF001
    return response, calls


async def test_router_pauses_browser_automation(monkeypatch):
    response, calls = await _route('stop browser', monkeypatch)
    assert response['response'] == 'Browser automation paused'
    assert calls == [('stop', True)]


async def test_router_resumes_browser_automation(monkeypatch):
    response, calls = await _route('resume browser', monkeypatch)
    assert response['response'] == 'Browser automation resumed'
    assert calls == [('stop', False)]


async def test_router_reads_status_and_approvals(monkeypatch):
    response, calls = await _route(
        'browser status', monkeypatch,
        status={'bridge_connected': True, 'stopped': True},
        approvals=[{'pending_id': 'p-1'}],
    )
    assert response['result']['stopped'] is True
    assert len(response['result']['pending_approvals']) == 1
    assert 'PAUSED' in response['response']
    assert calls == [('status',), ('approvals',)]


async def test_router_lists_tabs(monkeypatch):
    response, calls = await _route(
        'list tabs', monkeypatch,
        submit=lambda a, k: {'status': 'ok', 'result': {'tabs': [
            {'id': 1, 'title': 'One'}, {'id': 2, 'title': 'Two'},
        ]}},
    )
    assert response['result']['count'] == 2
    assert calls == [('submit', 'list_tabs', {})]


async def test_router_opens_multiple_urls(monkeypatch):
    response, calls = await _route(
        'open https://a.example/ and https://b.example/page', monkeypatch,
        submit=lambda a, k: {'status': 'ok', 'result': {'tab': {'id': 7}}},
    )
    assert response['result']['success'] is True
    assert len(response['result']['opened']) == 2
    assert [c[1] for c in calls] == ['create_tab', 'create_tab']
    assert calls[0][2]['url'] == 'https://a.example/'


async def test_router_searches_google(monkeypatch):
    response, calls = await _route(
        'search for AWS EKS documentation', monkeypatch,
        submit=lambda a, k: {'status': 'ok', 'result': {'tab': {'id': 3}}},
    )
    # The router lowercases the typed command before matching.
    assert 'aws eks documentation' in response['response'].lower()
    action, args = calls[0][1], calls[0][2]
    assert action == 'create_tab'
    assert args['url'].startswith('https://www.google.com/search?q=')
    assert 'aws+eks' in args['url'].lower()


async def test_router_reads_current_page(monkeypatch):
    response, calls = await _route(
        'summarize this page', monkeypatch,
        submit=lambda a, k: {'status': 'ok', 'result': {'page': {
            'title': 'AETHER Docs', 'url': 'https://docs.example/', 'text_excerpt': 'hello',
        }}},
    )
    assert 'AETHER Docs' in response['response']
    assert response['result']['text_excerpt'] == 'hello'
    assert calls[0][1] == 'get_page_info'


async def test_router_navigation_verbs(monkeypatch):
    for phrase, action in (
        ('go back', 'go_back'),
        ('go forward', 'go_forward'),
        ('refresh the page', 'reload'),
    ):
        response, calls = await _route(phrase, monkeypatch)
        assert response['result']['success'] is True
        assert calls == [('submit', action, {})]


async def test_router_takes_screenshot(monkeypatch):
    response, calls = await _route(
        'take a screenshot', monkeypatch,
        submit=lambda a, k: {'status': 'ok', 'result': {'path': 'C:/shots/page.jpg'}},
    )
    assert 'C:/shots/page.jpg' in response['response']
    assert calls[0][1] == 'screenshot'


async def test_router_returns_none_for_non_browser_command(monkeypatch):
    response, calls = await _route('tell me a joke', monkeypatch)
    assert response is None
    assert calls == []


async def test_router_guides_on_unmapped_browser_command(monkeypatch):
    response, calls = await _route('translate this page to french', monkeypatch)
    assert response is not None
    assert response['result']['code'] == 'UNMAPPED_BROWSER_COMMAND'
    assert response['result']['success'] is False
    assert calls == []


async def test_router_surfaces_engine_errors(monkeypatch):
    response, _ = await _route(
        'list tabs', monkeypatch,
        submit=lambda a, k: ChromeError('BRIDGE_OFFLINE', 'extension not connected'),
    )
    assert response['result']['success'] is False
    assert response['result']['code'] == 'BRIDGE_OFFLINE'


# --------------------------------------------------------------------------
# process_command routing gate
# --------------------------------------------------------------------------

class _FakeLaptop:
    def __init__(self):
        self.opened: list[str] = []

    def open_app(self, app):
        self.opened.append(app)
        return {'success': True}

    def get_volume(self):
        return {'success': True, 'volume': 50}

    def set_volume(self, level):
        return {'success': True, 'volume': level}

    def set_mute(self, muted):
        return {'success': True}


def _bare_unified() -> AETHERUnified:
    unified = AETHERUnified.__new__(AETHERUnified)
    unified.laptop = _FakeLaptop()
    unified.android = type('Android', (), {'devices': []})()
    return unified


async def test_open_chrome_still_launches_the_app(monkeypatch):
    """'open chrome' must keep launching Chrome, not become a browser command."""
    unified = _bare_unified()

    async def must_not_route(_self, *_a, **_k):
        pytest.fail('open chrome must not be routed to the browser bridge')

    monkeypatch.setattr(AETHERUnified, '_process_browser_command', must_not_route)
    out = await unified.process_command('open chrome')
    assert unified.laptop.opened == ['chrome']
    assert 'Opening chrome' in out['response']


async def test_browser_command_is_routed_to_browser_bridge(monkeypatch):
    unified = _bare_unified()
    routed: list[str] = []

    async def fake_route(_self, cmd_lower, command):
        routed.append(command)
        return {'response': 'routed', 'result': {'success': True}}

    monkeypatch.setattr(AETHERUnified, '_process_browser_command', fake_route)
    out = await unified.process_command('list tabs in my browser')
    assert routed == ['list tabs in my browser']
    assert out['response'] == 'routed'


async def test_system_exclusive_commands_are_never_browser_routed(monkeypatch):
    unified = _bare_unified()

    async def must_not_route(_self, *_a, **_k):
        pytest.fail('system commands must not be routed to the browser bridge')

    monkeypatch.setattr(AETHERUnified, '_process_browser_command', must_not_route)
    out = await unified.process_command('volume up')
    assert 'Volume increased' in out['response']
    assert unified.laptop.opened == []
