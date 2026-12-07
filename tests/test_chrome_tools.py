"""Phase 3 tests: Chrome tool registry integration and the browser task planner.

Everything runs against an in-memory scripted extension session - no Chrome,
no network, isolated security databases.
"""
from __future__ import annotations

import asyncio

import pytest

from aether import chrome_planner
from aether.chrome_control import ChromeBridge, ChromeEngine, action_catalogue
from aether.chrome_planner import MAX_PLAN_STEPS, PlanError, run_browser_plan, validate_steps
from aether.chrome_tools import register_chrome_tools
from aether.security import SecurityStore
from aether.tools.registry import Risk, ToolRegistry

CHROME_TOOLS = {
    'chrome_status',
    'chrome_command',
    'chrome_approve',
    'chrome_automation',
    'chrome_run_plan',
}


class ScriptedSession:
    """Answers execute frames from a per-action script.

    script maps action -> payload or list of payloads. A payload is either
    ``{'error': {...}}`` (failed result frame) or a plain result object.
    Lists are consumed in order; the last entry repeats.
    """

    def __init__(self, bridge: ChromeBridge, script: dict | None = None):
        self.bridge = bridge
        self.script = {k: list(v) if isinstance(v, list) else [v] for k, v in (script or {}).items()}
        self.sent: list[dict] = []

    async def send(self, message: dict) -> None:
        self.sent.append(message)
        if message.get('type') != 'execute':
            return
        action = message['action']
        queue = self.script.setdefault(action, [{}])
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, dict) and 'error' in item:
            self.bridge.deliver({
                'type': 'result', 'id': message['id'], 'ok': False, 'error': item['error'],
            })
            return
        payload = dict(item)
        payload.setdefault('echo_action', action)
        payload.setdefault('echo_args', message.get('args', {}))
        if action == 'close_tab':
            # Mirror the real dispatcher payload shape.
            payload.setdefault('closed_tab_id', (message.get('args') or {}).get('tab_id'))
        self.bridge.deliver({
            'type': 'result', 'id': message['id'], 'ok': True, 'result': payload,
        })


def make_engine(tmp_path, script=None):
    store = SecurityStore(tmp_path / 'security.db')
    bridge = ChromeBridge()
    engine = ChromeEngine(store=store, bridge=bridge)
    session = ScriptedSession(bridge, script)
    assert bridge.attach(session)
    engine._test_session = session  # noqa: SLF001 - test convenience handle
    return engine, session


@pytest.fixture
def engine(tmp_path, monkeypatch):
    from aether import chrome_control

    eng, _session = make_engine(tmp_path)
    monkeypatch.setattr(chrome_control, '_engine', eng)
    return eng


@pytest.fixture
def registry(tmp_path):
    reg = ToolRegistry()
    reg.security_store = SecurityStore(tmp_path / 'registry-security.db')
    register_chrome_tools(reg)
    return reg


def yes(_tool, _args):
    return asyncio.sleep(0, result=True)


def no(_tool, _args):
    return asyncio.sleep(0, result=False)


# --------------------------------------------------------------------------
# Registration
# --------------------------------------------------------------------------

def test_build_registry_includes_chrome_tools():
    from aether.tools.builtin_tools import build_registry

    reg = build_registry(force=True)
    assert CHROME_TOOLS <= set(reg.tools)
    for name in CHROME_TOOLS:
        assert reg.tools[name].category == 'chrome'
    assert reg.tools['chrome_status'].risk == Risk.SAFE
    assert reg.tools['chrome_command'].risk == Risk.LOW
    assert reg.tools['chrome_automation'].risk == Risk.LOW
    assert reg.tools['chrome_approve'].risk == Risk.MEDIUM
    assert reg.tools['chrome_run_plan'].risk == Risk.MEDIUM
    # Decisions on pending actions and plans always need a human yes.
    assert reg.tools['chrome_approve'].confirm_required
    assert reg.tools['chrome_approve'].never_auto_approve
    assert not reg.tools['chrome_approve'].allow_always
    assert reg.tools['chrome_run_plan'].confirm_required
    assert reg.tools['chrome_run_plan'].never_auto_approve
    # Schemas are valid Gemini-style declarations.
    schema_names = {schema['name'] for schema in reg.get_tool_schemas(categories=['chrome'])}
    assert CHROME_TOOLS <= schema_names
    for schema in reg.get_tool_schemas(categories=['chrome']):
        assert schema['parameters']['type'] == 'object'


def test_register_chrome_tools_on_empty_registry():
    reg = ToolRegistry()
    register_chrome_tools(reg)
    assert set(reg.names(category='chrome')) == CHROME_TOOLS


# --------------------------------------------------------------------------
# chrome_status / chrome_command
# --------------------------------------------------------------------------

async def test_chrome_status_returns_catalogue_and_bridge_state(engine):
    from aether.chrome_tools import chrome_status

    out = await chrome_status()
    assert out['success'] is True
    assert out['status']['bridge_connected'] is True
    assert out['status']['stopped'] is False
    assert set(out['actions']) == set(action_catalogue())
    assert out['approvals'] == []


async def test_chrome_command_rejects_unknown_action(engine):
    from aether.chrome_tools import chrome_command

    out = await chrome_command('launch_rocket', {})
    assert out['success'] is False
    assert out['code'] == 'INVALID_ACTION'


async def test_chrome_command_rejects_non_object_args(engine):
    from aether.chrome_tools import chrome_command

    out = await chrome_command('list_tabs', ['not', 'a', 'dict'])
    assert out['success'] is False
    assert out['code'] == 'INVALID_ARGS'


async def test_chrome_command_executes_low_risk_action(engine):
    from aether.chrome_tools import chrome_command

    out = await chrome_command('list_tabs', {})
    assert out['success'] is True
    assert out['executed'] is True
    assert out['result']['echo_action'] == 'list_tabs'


async def test_chrome_command_medium_action_returns_pending_approval(engine):
    from aether.chrome_tools import chrome_command

    out = await chrome_command('close_tab', {'tab_id': 7})
    assert out['success'] is True
    assert out['executed'] is False
    assert out['status'] == 'approval_required'
    assert out['pending_id']
    assert out['risk'] == 'medium'
    # Nothing reached the extension yet.
    actions = [m['action'] for m in engine._test_session.sent if m['type'] == 'execute']  # noqa: SLF001
    assert 'close_tab' not in actions
    # It shows up in the approval listing without arguments.
    listing = engine.list_approvals()
    assert len(listing) == 1
    assert 'args' not in listing[0]


async def test_chrome_command_surfaces_bridge_offline(engine):
    from aether.chrome_tools import chrome_command

    engine.bridge.detach(engine._test_session)  # noqa: SLF001
    out = await chrome_command('list_tabs', {})
    assert out['success'] is False
    assert out['code'] == 'BRIDGE_OFFLINE'


# --------------------------------------------------------------------------
# chrome_approve (registry confirmation is the human decision)
# --------------------------------------------------------------------------

async def test_chrome_approve_round_trip_through_registry(registry, engine):
    pending = await engine.submit('close_tab', {'tab_id': 3})
    assert pending['status'] == 'approval_required'

    result = await registry.execute(
        'chrome_approve',
        {'pending_id': pending['pending_id'], 'approve': True},
        confirm=yes,
    )
    assert result.ok, result.error
    assert result.data['executed'] is True
    assert result.data['result']['closed_tab_id'] == 3
    # The exact close_tab reached the extension after approval.
    actions = [m['action'] for m in engine._test_session.sent if m['type'] == 'execute']  # noqa: SLF001
    assert 'close_tab' in actions


async def test_chrome_approve_denied_at_confirmation_keeps_pending(registry, engine):
    pending = await engine.submit('close_tab', {'tab_id': 3})

    result = await registry.execute(
        'chrome_approve',
        {'pending_id': pending['pending_id'], 'approve': True},
        confirm=no,
    )
    assert result.cancelled
    # The engine-side approval is untouched: still visible, still decidable.
    assert engine.list_approvals()[0]['pending_id'] == pending['pending_id']
    decided = await engine.decide(pending['pending_id'], approve=False)
    assert decided['status'] == 'denied'


async def test_chrome_approve_preview_identifies_pending_action(registry, engine):
    pending = await engine.submit('fill_form', {'tab_id': 1, 'fields': [{'selector': '#q', 'value': 'hi'}]})
    preview = registry.tools['chrome_approve'].confirmation_preview(
        pending_id=pending['pending_id'], approve=True,
    )
    assert preview['action'] == 'fill_form'
    assert preview['risk'] == 'medium'
    assert 'args' not in preview and 'fields' not in str(preview)


async def test_chrome_approve_unknown_pending_id(registry, engine):
    result = await registry.execute(
        'chrome_approve',
        {'pending_id': 'nope', 'approve': True},
        confirm=yes,
    )
    assert not result.ok
    # The confirmation preview fails first: an unknown id never reaches decide().
    assert 'no pending approval' in (result.error or '')


# --------------------------------------------------------------------------
# chrome_automation (emergency pause / resume)
# --------------------------------------------------------------------------

async def test_chrome_automation_pause_blocks_commands_and_resume_restores(engine):
    from aether.chrome_tools import chrome_automation, chrome_command

    paused = await chrome_automation(stop=True)
    assert paused['success'] is True and paused['stopped'] is True

    blocked = await chrome_command('list_tabs', {})
    assert blocked['success'] is False
    assert blocked['code'] == 'STOPPED'

    resumed = await chrome_automation(stop=False)
    assert resumed['success'] is True and resumed['stopped'] is False

    ok = await chrome_command('list_tabs', {})
    assert ok['success'] is True and ok['executed'] is True


async def test_chrome_automation_rejects_non_bool(engine):
    from aether.chrome_tools import chrome_automation

    out = await chrome_automation(stop='yes')
    assert out['success'] is False
    assert out['code'] == 'INVALID_ARGS'


# --------------------------------------------------------------------------
# Planner validation
# --------------------------------------------------------------------------

def test_validate_steps_accepts_well_formed_plan():
    steps = validate_steps([
        {'action': 'navigate', 'args': {'url': 'https://example.com'}},
        {'action': 'get_page_info', 'verify': {'url_contains': 'example.com'}},
        {'action': 'list_tabs', 'verify': {'min_tabs': 1}},
    ])
    assert len(steps) == 3
    assert steps[1]['verify'] == {'url_contains': 'example.com'}


@pytest.mark.parametrize('bad,code', [
    ([], 'INVALID_ARGS'),
    ('nope', 'INVALID_ARGS'),
    ([{'action': 'launch_rocket'}], 'INVALID_ACTION'),
    ([{'action': 'list_tabs', 'bogus': 1}], 'INVALID_ARGS'),
    ([{'action': 'list_tabs', 'args': 'x'}], 'INVALID_ARGS'),
    ([{'action': 'list_tabs', 'verify': {'nope': 1}}], 'INVALID_ARGS'),
    ([{'action': 'list_tabs', 'verify': {'url_contains': ''}}], 'INVALID_ARGS'),
    ([{'action': 'list_tabs', 'verify': {'min_tabs': -1}}], 'INVALID_ARGS'),
    ([{'action': 'list_tabs', 'verify': {'min_tabs': True}}], 'INVALID_ARGS'),
])
def test_validate_steps_rejects_malformed_plans(bad, code):
    with pytest.raises(PlanError) as exc:
        validate_steps(bad)
    assert exc.value.code == code


def test_validate_steps_enforces_step_cap():
    steps = [{'action': 'ping'}] * (MAX_PLAN_STEPS + 1)
    with pytest.raises(PlanError) as exc:
        validate_steps(steps)
    assert exc.value.code == 'INVALID_ARGS'


# --------------------------------------------------------------------------
# Planner execution
# --------------------------------------------------------------------------

async def test_plan_reports_invalid_structure_without_running(engine):
    report = await run_browser_plan([{'action': 'launch_rocket'}], engine=engine)
    assert report['success'] is False
    assert report['status'] == 'invalid'
    assert report['error']['code'] == 'INVALID_ACTION'
    assert engine._test_session.sent == []  # noqa: SLF001


async def test_plan_happy_path_with_verification(tmp_path, monkeypatch):
    monkeypatch.setattr(chrome_planner, 'RECOVERY_WAIT_S', 0)
    script = {
        'navigate': {'tab_id': 1, 'tab': {'id': 1}},
        'get_page_info': {'tab_id': 1, 'page': {'title': 'AETHER Docs', 'url': 'https://docs.example.com/guide'}},
        'list_tabs': {'tabs': [{'id': 1}, {'id': 2}]},
    }
    engine, session = make_engine(tmp_path, script)
    events: list[dict] = []

    report = await run_browser_plan([
        {'action': 'navigate', 'args': {'url': 'https://docs.example.com/guide'}},
        {'action': 'get_page_info', 'verify': {'url_contains': 'docs.example.com', 'title_contains': 'AETHER'}},
        {'action': 'list_tabs', 'verify': {'min_tabs': 2, 'max_tabs': 5}},
    ], engine=engine, on_event=events.append)

    assert report['success'] is True
    assert report['status'] == 'completed'
    assert report['steps_completed'] == 3
    assert [step['ok'] for step in report['report']] == [True, True, True]
    assert [bool(step.get('verified')) for step in report['report']] == [False, True, True]
    assert [e['type'] for e in events] == [
        'plan_start', 'step_start', 'step_ok',
        'step_start', 'step_ok',
        'step_start', 'step_ok',
        'plan_done',
    ]
    executed = [m['action'] for m in session.sent if m['type'] == 'execute']
    assert executed == ['navigate', 'get_page_info', 'list_tabs']


async def test_plan_pauses_on_engine_approval_then_resumes_after_decide(tmp_path, monkeypatch):
    monkeypatch.setattr(chrome_planner, 'RECOVERY_WAIT_S', 0)
    engine, session = make_engine(tmp_path, {'list_tabs': {'tabs': [{'id': 1}]}})

    report = await run_browser_plan([
        {'action': 'list_tabs'},
        {'action': 'close_tab', 'args': {'tab_id': 9}},
        {'action': 'ping'},
    ], engine=engine)

    assert report['success'] is False
    assert report['status'] == 'approval_required'
    assert report['paused_at_step'] == 2
    assert report['approval']['pending_id']
    assert report['steps_completed'] == 1
    assert [s['action'] for s in report['remaining_steps']] == ['ping']

    # User approves: the paused close_tab runs now; only 'ping' remains for a re-run.
    decided = await engine.decide(report['approval']['pending_id'], approve=True)
    assert decided['result']['closed_tab_id'] == 9
    executed = [m['action'] for m in session.sent if m['type'] == 'execute']
    assert 'close_tab' in executed and 'ping' not in executed

    resumed = await run_browser_plan(report['remaining_steps'], engine=engine)
    assert resumed['success'] is True and resumed['status'] == 'completed'


async def test_plan_fails_on_non_recoverable_error(tmp_path, monkeypatch):
    monkeypatch.setattr(chrome_planner, 'RECOVERY_WAIT_S', 0)
    engine, session = make_engine(tmp_path, {
        'list_tabs': {'tabs': [{'id': 1}]},
        'activate_tab': {'error': {'code': 'NO_TAB', 'message': 'tab 42 does not exist'}},
    })

    report = await run_browser_plan([
        {'action': 'list_tabs'},
        {'action': 'activate_tab', 'args': {'tab_id': 42}},
        {'action': 'ping'},
    ], engine=engine)

    assert report['success'] is False
    assert report['status'] == 'failed'
    assert report['failed_step']['error']['code'] == 'NO_TAB'
    assert report['steps_completed'] == 1
    assert [s['action'] for s in report['remaining_steps']] == ['ping']
    # NO_TAB is not retried.
    activate_calls = [m for m in session.sent if m.get('action') == 'activate_tab']
    assert len(activate_calls) == 1


async def test_plan_retries_recoverable_timeout_once(tmp_path, monkeypatch):
    monkeypatch.setattr(chrome_planner, 'RECOVERY_WAIT_S', 0)
    engine, session = make_engine(tmp_path, {
        'get_page_info': [
            {'error': {'code': 'TIMEOUT', 'message': 'content script did not answer'}},
            {'tab_id': 1, 'page': {'title': 'Ok', 'url': 'https://example.com/'}},
        ],
    })

    report = await run_browser_plan([{'action': 'get_page_info'}], engine=engine)

    assert report['success'] is True
    assert report['status'] == 'completed'
    step = report['report'][0]
    assert step['attempts'] == 2
    calls = [m for m in session.sent if m.get('action') == 'get_page_info']
    assert len(calls) == 2
    # Recovery re-synced with wait_ready in between.
    assert any(m.get('action') == 'wait_ready' for m in session.sent)


async def test_plan_verify_failure_after_retries_reports_verify_failed(tmp_path, monkeypatch):
    monkeypatch.setattr(chrome_planner, 'RECOVERY_WAIT_S', 0)
    engine, _ = make_engine(tmp_path, {
        'get_page_info': {'tab_id': 1, 'page': {'title': 'Wrong', 'url': 'https://other.example.com/'}},
    })

    report = await run_browser_plan([
        {'action': 'get_page_info', 'verify': {'url_contains': 'expected.example.com'}},
    ], engine=engine)

    assert report['success'] is False
    assert report['status'] == 'failed'
    step = report['failed_step']
    assert step['error']['code'] == 'VERIFY_FAILED'
    assert 'expected.example.com' in step['error']['message']
    assert step['attempts'] == 2  # one bounded retry


async def test_plan_aborts_when_engine_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(chrome_planner, 'RECOVERY_WAIT_S', 0)
    engine, session = make_engine(tmp_path, {'list_tabs': {'tabs': []}})
    engine.set_stopped(True)

    report = await run_browser_plan([{'action': 'list_tabs'}, {'action': 'ping'}], engine=engine)

    assert report['success'] is False
    assert report['status'] == 'stopped'
    assert report['steps_completed'] == 0
    assert [s['action'] for s in report['remaining_steps']] == ['list_tabs', 'ping']
    assert session.sent == []


async def test_plan_rejects_bad_max_retries(tmp_path):
    engine, _ = make_engine(tmp_path)
    report = await run_browser_plan([{'action': 'ping'}], engine=engine, max_retries=99)
    assert report['status'] == 'invalid'
    assert report['error']['code'] == 'INVALID_ARGS'


# --------------------------------------------------------------------------
# chrome_run_plan through the registry (confirmation gate)
# --------------------------------------------------------------------------

async def test_chrome_run_plan_through_registry_asks_confirmation(registry, engine):
    steps = [{'action': 'list_tabs'}]
    preview = registry.tools['chrome_run_plan'].confirmation_preview(steps=steps)
    assert preview['step_count'] == 1
    assert preview['steps'][0]['action'] == 'list_tabs'

    declined = await registry.execute('chrome_run_plan', {'steps': steps}, confirm=no)
    assert declined.cancelled
    assert engine._test_session.sent == []  # noqa: SLF001 - nothing ran

    allowed = await registry.execute('chrome_run_plan', {'steps': steps}, confirm=yes)
    assert allowed.ok, allowed.error
    # _normalise strips the top-level 'success' key into ToolResult.ok
    assert allowed.data['status'] == 'completed'
    assert allowed.data['steps_completed'] == 1


async def test_chrome_run_plan_preview_rejects_malformed_plan(registry):
    preview = registry.tools['chrome_run_plan'].confirmation_preview(steps=[{'action': 'launch'}])
    assert preview['success'] is False
    assert 'INVALID_ACTION' in preview['error']
