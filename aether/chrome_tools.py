"""Chrome browser tools for the AETHER tool registry (Phase 3).

Exposes the Chrome command engine to the AI brain, voice layer and web chat
through the shared :class:`aether.tools.registry.ToolRegistry`:

* ``chrome_status``      - SAFE   bridge/engine status, approvals, catalogue
* ``chrome_command``     - LOW    one browser action (engine gates MEDIUM+)
* ``chrome_approve``     - MEDIUM explicit user decision on a pending action
* ``chrome_automation``  - LOW    pause/resume browser automation (emergency stop)
* ``chrome_run_plan``    - MEDIUM multi-step plan with verification + recovery

Every tool funnels through ``ChromeEngine`` - nothing here talks to Chrome
directly - so validation, risk classification, approvals, emergency stop and
audit logging stay in one place. MEDIUM+ browser actions (``fill_form``,
``select_option``, ``close_tab``, sensitive clicks) are gated by the engine's
own approval flow; ``chrome_approve`` is the registry-level decision point for
those pending actions and always requires an explicit confirmation.
"""

from __future__ import annotations

import logging
from typing import Any

from aether.chrome_client import (
    decide_action,
    fetch_approvals,
    fetch_status,
    set_automation,
    submit_action,
)
from aether.chrome_control import ACTIONS, ChromeError, action_catalogue
from aether.chrome_planner import run_browser_plan

log = logging.getLogger('aether.chrome.tools')


def _err(message: str, code: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {'success': False, 'error': message}
    if code:
        payload['code'] = code
    return payload


async def chrome_status() -> dict[str, Any]:
    """Current bridge/engine status, pending approvals and action catalogue.

    Talks to the local engine when this process owns the bridge, otherwise to
    the backend HTTP API (voice/CLI processes).
    """
    try:
        status = await fetch_status()
        approvals = await fetch_approvals()
    except ChromeError as exc:
        return _err(f'{exc.code}: {exc.message}', exc.code)
    return {
        'success': True,
        'status': status,
        'approvals': approvals,
        'actions': action_catalogue(),
    }


async def chrome_command(
    action: str | None = None,
    args: dict[str, Any] | None = None,
    timeout_s: float | None = None,
) -> dict[str, Any]:
    """Execute one Chrome action through the approval-aware engine."""
    if not isinstance(action, str) or not action:
        return _err('action must be a non-empty string (see chrome_status for the catalogue)', 'INVALID_ARGS')
    if action not in ACTIONS:
        return _err(
            f'unknown action {action!r}; allowed: {", ".join(sorted(ACTIONS))}',
            'INVALID_ACTION',
        )
    if args is not None and not isinstance(args, dict):
        return _err('args must be an object', 'INVALID_ARGS')
    try:
        response = await submit_action(action, args or {}, timeout_s)
    except ChromeError as exc:
        return _err(f'{exc.code}: {exc.message}', exc.code)
    if response.get('status') == 'approval_required':
        # Not executed yet: hand the decision to the user (side panel banner
        # or chrome_approve). Never treat a pending approval as success.
        return {
            'success': True,
            'executed': False,
            'status': 'approval_required',
            'pending_id': response.get('pending_id'),
            'action': response.get('action', action),
            'risk': response.get('risk'),
            'expires_in_s': response.get('expires_in_s'),
            'reason': response.get('reason'),
            'note': 'action awaits explicit user approval; nothing has run yet',
        }
    return {
        'success': True,
        'executed': True,
        'status': response.get('status', 'ok'),
        'action': response.get('action', action),
        'result': response.get('result'),
    }


async def chrome_approve(pending_id: str | None = None, approve: bool = True) -> dict[str, Any]:
    """Approve or deny a pending high-attention browser action."""
    if not isinstance(pending_id, str) or not pending_id:
        return _err('pending_id must be a non-empty string (see chrome_status.approvals)', 'INVALID_ARGS')
    if not isinstance(approve, bool):
        return _err('approve must be a boolean', 'INVALID_ARGS')
    try:
        response = await decide_action(pending_id, approve)
    except ChromeError as exc:
        return _err(f'{exc.code}: {exc.message}', exc.code)
    if response.get('status') == 'denied':
        return {'success': True, 'executed': False, 'status': 'denied', 'action': response.get('action')}
    return {
        'success': True,
        'executed': True,
        'status': response.get('status', 'ok'),
        'action': response.get('action'),
        'result': response.get('result'),
    }


async def chrome_automation(stop: bool = True) -> dict[str, Any]:
    """Pause (stop=True) or resume browser automation for this engine."""
    if not isinstance(stop, bool):
        return _err('stop must be a boolean', 'INVALID_ARGS')
    try:
        status = await set_automation(stop)
    except ChromeError as exc:
        return _err(f'{exc.code}: {exc.message}', exc.code)
    return {
        'success': True,
        'stopped': bool(status.get('stopped', stop)),
        'status': {k: v for k, v in status.items() if k != 'actions'},
        'note': 'browser automation paused' if stop else 'browser automation resumed',
    }


def _plan_preview(steps: Any = None) -> dict[str, Any]:
    """Confirmation preview: show the user exactly what will run."""
    from aether.chrome_planner import PlanError, validate_steps

    try:
        normalised = validate_steps(steps)
    except PlanError as exc:
        return {'success': False, 'error': f'{exc.code}: {exc.message}'}
    risks = sorted({ACTIONS[s['action']].risk.name.lower() for s in normalised})
    return {
        'steps': [
            {
                'i': i,
                'action': s['action'],
                'args': s['args'],
                'verify': s['verify'],
                'risk': ACTIONS[s['action']].risk.name.lower(),
            }
            for i, s in enumerate(normalised, start=1)
        ],
        'step_count': len(normalised),
        'risks': risks,
        'warning': 'steps run sequentially in your Chrome; MEDIUM+ actions still ask again individually',
    }


def _approval_preview(pending_id: str | None = None, approve: bool = True) -> dict[str, Any]:
    """Confirmation preview for chrome_approve: identify the pending action."""
    from aether.chrome_client import fetch_approvals_sync

    try:
        approvals = fetch_approvals_sync()
    except ChromeError as exc:
        return {'success': False, 'error': f'{exc.code}: {exc.message}'}
    match = next((a for a in approvals if a.get('pending_id') == pending_id), None)
    if match is None:
        return {
            'success': False,
            'error': 'no pending approval with that id (it may have expired or been handled)',
        }
    return {
        'pending_id': pending_id,
        'action': match.get('action'),
        'risk': match.get('risk'),
        'age_s': match.get('age_s'),
        'decision': 'approve and run this action' if approve else 'deny this action',
        'note': 'arguments are never shown or stored; the approval scope is a hash',
    }


class _RemoteEngineAdapter:
    """Duck-typed engine for the planner when Chrome is owned by the backend.

    Presents the small surface ``run_browser_plan`` uses (``submit`` and
    ``status``) on top of the loopback HTTP API, so multi-step plans work from
    voice/CLI processes too.
    """

    async def submit(self, action: str, args: dict[str, Any], timeout_s: float | None = None) -> dict[str, Any]:
        return await submit_action(action, args, timeout_s)

    def status(self) -> dict[str, Any]:
        from aether.chrome_client import fetch_status_sync

        try:
            return fetch_status_sync()
        except ChromeError as exc:
            # Surface the outage as a non-stopped status; the first step's
            # submit will fail with the same explicit code.
            log.warning('remote status unavailable: %s', exc.code)
            return {'stopped': False, 'bridge_connected': False, 'offline': exc.code}


def _plan_engine():
    """Local engine when this process owns the bridge, else the HTTP adapter."""
    from aether.chrome_control import get_engine

    engine = get_engine()
    if engine.bridge.ever_attached or engine.bridge.connected:
        return engine
    return _RemoteEngineAdapter()


async def chrome_run_plan(steps: Any = None, max_retries: int = 1) -> dict[str, Any]:
    """Run a multi-step browser plan with per-step verification and recovery."""
    try:
        report = await run_browser_plan(steps, engine=_plan_engine(), max_retries=max_retries)
    except Exception as exc:  # noqa: BLE001 - planner failures must surface honestly
        log.exception('chrome_run_plan crashed')
        return _err(f'plan execution failed: {exc}', 'EXECUTION_FAILED')
    return report


def register_chrome_tools(registry) -> None:
    """Register the Chrome browser tools into a ToolRegistry."""
    from aether.tools.registry import Risk, Tool

    registry.register(Tool(
        name='chrome_status',
        description=(
            'Read-only Chrome bridge status: connection state, emergency-stop '
            'state, pending approvals and the full browser action catalogue '
            'with risk levels. Use before issuing browser commands.'
        ),
        parameters={
            'type': 'object',
            'properties': {},
            'additionalProperties': False,
        },
        handler=chrome_status,
        risk=Risk.SAFE,
        category='chrome',
    ))

    registry.register(Tool(
        name='chrome_command',
        description=(
            'Execute one Google Chrome browser action (open/switch/read tabs, '
            'navigate, back/forward/reload, read page, find elements, click, '
            'fill form, select, scroll, wait, screenshot, close tab). Use '
            'action list_tabs for tab metadata (id, title, URL; works on '
            'chrome:// tabs) and get_page_info/read_tabs for page text '
            '(http/https pages only). Args must match the action schema from '
            'chrome_status. Medium-risk actions return status=approval_required '
            'with a pending_id - nothing runs until the user approves via '
            'chrome_approve or the side panel.'
        ),
        parameters={
            'type': 'object',
            'properties': {
                'action': {
                    'type': 'string',
                    'description': 'Action name exactly as listed by chrome_status.actions.',
                },
                'args': {
                    'type': 'object',
                    'description': 'Action arguments, e.g. {"url": "https://..."} for navigate.',
                },
                'timeout_s': {
                    'type': 'number',
                    'description': 'Optional per-command timeout in seconds (1-120, default 30).',
                },
            },
            'required': ['action'],
            'additionalProperties': False,
        },
        handler=chrome_command,
        risk=Risk.LOW,
        category='chrome',
    ))

    registry.register(Tool(
        name='chrome_approve',
        description=(
            'Approve or deny a pending Chrome action that requires explicit '
            'user consent (pending_id comes from chrome_command or the side '
            'panel). Always asks the user to confirm before running.'
        ),
        parameters={
            'type': 'object',
            'properties': {
                'pending_id': {
                    'type': 'string',
                    'description': 'Pending approval id returned by chrome_command.',
                },
                'approve': {
                    'type': 'boolean',
                    'description': 'true to approve and run the action, false to deny it (default true).',
                },
            },
            'required': ['pending_id'],
            'additionalProperties': False,
        },
        handler=chrome_approve,
        risk=Risk.MEDIUM,
        category='chrome',
        requires_confirmation=True,
        never_auto_approve=True,
        allow_always=False,
        confirmation_preview=_approval_preview,
    ))

    registry.register(Tool(
        name='chrome_automation',
        description=(
            'Emergency pause/resume of ALL Chrome browser automation. stop=true '
            'halts any running or queued browser action immediately; stop=false '
            'resumes. Desktop and other AETHER functions are unaffected.'
        ),
        parameters={
            'type': 'object',
            'properties': {
                'stop': {
                    'type': 'boolean',
                    'description': 'true to pause browser automation (default), false to resume.',
                },
            },
            'additionalProperties': False,
        },
        handler=chrome_automation,
        risk=Risk.LOW,
        category='chrome',
    ))

    registry.register(Tool(
        name='chrome_run_plan',
        description=(
            'Run a multi-step Google Chrome plan sequentially with per-step '
            'verification and one bounded recovery retry. Each step is '
            '{action, args, verify?}; verify supports url_contains, '
            'title_contains, element (CSS selector), min_tabs, max_tabs. The '
            'plan pauses with status=approval_required when a step needs user '
            'consent, and never auto-approves anything. Max 20 steps.'
        ),
        parameters={
            'type': 'object',
            'properties': {
                'steps': {
                    'type': 'array',
                    'description': 'Ordered plan steps (1-20).',
                    'items': {
                        'type': 'object',
                        'properties': {
                            'action': {'type': 'string', 'description': 'Chrome action name.'},
                            'args': {'type': 'object', 'description': 'Action arguments.'},
                            'verify': {
                                'type': 'object',
                                'description': 'Optional deterministic checks after the step.',
                            },
                        },
                        'required': ['action'],
                        'additionalProperties': False,
                    },
                },
                'max_retries': {
                    'type': 'integer',
                    'description': 'Bounded recovery retries per step (0-3, default 1).',
                },
            },
            'required': ['steps'],
            'additionalProperties': False,
        },
        handler=chrome_run_plan,
        risk=Risk.MEDIUM,
        category='chrome',
        requires_confirmation=True,
        never_auto_approve=True,
        allow_always=False,
        confirmation_preview=_plan_preview,
    ))
