"""Browser task planner: multi-step Chrome plans with verification and recovery.

A plan is an explicit list of steps (the AI agent, a voice command or a
website skill produces it). The planner executes steps in order through the
existing :class:`aether.chrome_control.ChromeEngine`, so every step keeps the
engine's validation, risk classification, approval gating, emergency stop and
audit trail. The planner adds three things on top:

* **Verification** - each step may declare a deterministic check
  (``url_contains``, ``title_contains``, ``element``, ``min_tabs``,
  ``max_tabs``) that must pass before the step counts as completed.
* **Recovery** - transient failures (timeout, content script not ready,
  verification mismatch while the page is still settling) get one bounded
  retry after a ``wait_ready`` re-sync. Nothing is retried forever and no
  failure is ever reported as success.
* **Approval pauses** - when a step needs user approval the plan stops
  cleanly, reports the ``pending_id`` and the remaining steps, and never
  auto-approves anything.

Plans are bounded (``MAX_PLAN_STEPS``) and never execute two steps in
parallel: browser state is sequential by nature.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from aether.chrome_control import ACTIONS, ChromeEngine, ChromeError, get_engine

log = logging.getLogger('aether.chrome.planner')

MAX_PLAN_STEPS = 20
MAX_RETRIES_PER_STEP = 1
RECOVERY_WAIT_S = 1.0
RECOVERABLE_ERROR_CODES = frozenset({
    'TIMEOUT',
    'CONTENT_UNAVAILABLE',
    'PAGE_INTERACTION_FAILED',
    'EXECUTION_FAILED',
})
ALLOWED_VERIFY_KEYS = frozenset({
    'url_contains',
    'title_contains',
    'element',
    'min_tabs',
    'max_tabs',
})

EventCallback = Callable[[dict[str, Any]], None]


class PlanError(Exception):
    """Invalid plan structure (before anything executes)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def validate_steps(steps: Any) -> list[dict[str, Any]]:
    """Validate plan structure. Returns normalised steps or raises PlanError."""
    if not isinstance(steps, list) or not steps:
        raise PlanError('INVALID_ARGS', 'steps must be a non-empty list')
    if len(steps) > MAX_PLAN_STEPS:
        raise PlanError(
            'INVALID_ARGS',
            f'plans are limited to {MAX_PLAN_STEPS} steps, got {len(steps)}',
        )
    normalised: list[dict[str, Any]] = []
    for index, raw in enumerate(steps, start=1):
        if not isinstance(raw, dict):
            raise PlanError('INVALID_ARGS', f'step {index} must be an object')
        unknown = sorted(set(raw) - {'action', 'args', 'verify'})
        if unknown:
            raise PlanError(
                'INVALID_ARGS',
                f'step {index} has unknown fields: {", ".join(unknown)}',
            )
        action = raw.get('action')
        if not isinstance(action, str) or action not in ACTIONS:
            raise PlanError(
                'INVALID_ACTION',
                f'step {index} has unknown action {action!r}',
            )
        args = raw.get('args', {})
        if not isinstance(args, dict):
            raise PlanError('INVALID_ARGS', f'step {index} args must be an object')
        verify = raw.get('verify')
        if verify is not None:
            if not isinstance(verify, dict) or not verify:
                raise PlanError(
                    'INVALID_ARGS',
                    f'step {index} verify must be a non-empty object',
                )
            unknown_verify = sorted(set(verify) - ALLOWED_VERIFY_KEYS)
            if unknown_verify:
                raise PlanError(
                    'INVALID_ARGS',
                    f'step {index} verify has unknown checks: {", ".join(unknown_verify)}',
                )
            for key, value in verify.items():
                if key in ('url_contains', 'title_contains', 'element'):
                    if not isinstance(value, str) or not value.strip():
                        raise PlanError(
                            'INVALID_ARGS',
                            f'step {index} verify.{key} must be a non-empty string',
                        )
                    if key == 'element' and len(value) > 300:
                        raise PlanError(
                            'INVALID_ARGS',
                            f'step {index} verify.element exceeds 300 characters',
                        )
                elif not isinstance(value, int) or isinstance(value, bool) or value < 0:
                    raise PlanError(
                        'INVALID_ARGS',
                        f'step {index} verify.{key} must be a non-negative integer',
                    )
        normalised.append({
            'action': action,
            'args': dict(args),
            'verify': dict(verify) if verify else None,
        })
    return normalised


def _emit(on_event: EventCallback | None, event: dict[str, Any]) -> None:
    if on_event is None:
        return
    try:
        on_event(event)
    except Exception:  # noqa: BLE001 - progress reporting must never break a plan
        log.debug('plan event callback failed', exc_info=True)


async def _verify_step(
    engine: ChromeEngine,
    verify: dict[str, Any],
    step_response: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Run the deterministic checks for one step. Returns (passed, detail).

    When the step itself already produced the data we need (``get_page_info``
    for url/title checks, ``list_tabs`` for tab-count checks) that response is
    reused instead of issuing an extra browser command.
    """
    step_result = (step_response or {}).get('result') or {}
    if 'url_contains' in verify or 'title_contains' in verify:
        page = step_result.get('page') if isinstance(step_result, dict) else None
        if not isinstance(page, dict):
            response = await engine.submit('get_page_info', {})
            page = ((response.get('result') or {}).get('page')) or {}
        if 'url_contains' in verify:
            url = str(page.get('url') or '')
            needle = str(verify['url_contains'])
            if needle.lower() not in url.lower():
                return False, f'current url "{url[:200]}" does not contain "{needle}"'
        if 'title_contains' in verify:
            title = str(page.get('title') or '')
            needle = str(verify['title_contains'])
            if needle.lower() not in title.lower():
                return False, f'current title "{title[:200]}" does not contain "{needle}"'
    if 'element' in verify:
        response = await engine.submit(
            'find_elements',
            {'selector': verify['element'], 'limit': 5},
        )
        count = int((response.get('result') or {}).get('count') or 0)
        if count < 1:
            return False, f'no visible element matches selector "{verify["element"]}"'
    if 'min_tabs' in verify or 'max_tabs' in verify:
        tabs = step_result.get('tabs') if isinstance(step_result, dict) else None
        if not isinstance(tabs, list):
            response = await engine.submit('list_tabs', {})
            tabs = (response.get('result') or {}).get('tabs') or []
        if 'min_tabs' in verify and len(tabs) < int(verify['min_tabs']):
            return False, f'expected at least {verify["min_tabs"]} tabs, found {len(tabs)}'
        if 'max_tabs' in verify and len(tabs) > int(verify['max_tabs']):
            return False, f'expected at most {verify["max_tabs"]} tabs, found {len(tabs)}'
    return True, ''


async def _execute_step(
    engine: ChromeEngine,
    step: dict[str, Any],
    *,
    max_retries: int,
    on_event: EventCallback | None,
    index: int,
) -> dict[str, Any]:
    """Execute one step with bounded retry/recovery. Never raises ChromeError."""
    attempts = 0
    last_error: ChromeError | None = None
    verify_detail = ''
    while attempts <= max_retries:
        attempts += 1
        try:
            response = await engine.submit(step['action'], step['args'])
        except ChromeError as exc:
            last_error = exc
            recoverable = exc.code in RECOVERABLE_ERROR_CODES and attempts <= max_retries
            _emit(on_event, {
                'type': 'step_error',
                'index': index,
                'action': step['action'],
                'code': exc.code,
                'attempt': attempts,
                'retrying': recoverable,
            })
            if not recoverable:
                return {
                    'index': index,
                    'action': step['action'],
                    'ok': False,
                    'attempts': attempts,
                    'error': {'code': exc.code, 'message': exc.message},
                }
            await asyncio.sleep(RECOVERY_WAIT_S)
            # Re-sync the page before retrying: most transient failures are
            # "content script not ready yet" or "navigation still running".
            try:
                await engine.submit('wait_ready', {})
            except ChromeError:
                log.debug('wait_ready during recovery failed', exc_info=True)
            continue

        if response.get('status') == 'approval_required':
            return {
                'index': index,
                'action': step['action'],
                'ok': False,
                'attempts': attempts,
                'approval_required': True,
                'approval': response,
            }

        if step['verify']:
            passed, verify_detail = await _verify_step(engine, step['verify'], response)
            if not passed:
                recoverable = attempts <= max_retries
                _emit(on_event, {
                    'type': 'step_verify_failed',
                    'index': index,
                    'action': step['action'],
                    'detail': verify_detail,
                    'attempt': attempts,
                    'retrying': recoverable,
                })
                if not recoverable:
                    return {
                        'index': index,
                        'action': step['action'],
                        'ok': False,
                        'attempts': attempts,
                        'result': response.get('result'),
                        'error': {
                            'code': 'VERIFY_FAILED',
                            'message': verify_detail,
                        },
                    }
                await asyncio.sleep(RECOVERY_WAIT_S)
                try:
                    await engine.submit('wait_ready', {})
                except ChromeError:
                    log.debug('wait_ready during verify recovery failed', exc_info=True)
                continue

        return {
            'index': index,
            'action': step['action'],
            'ok': True,
            'attempts': attempts,
            'result': response.get('result'),
            'verified': bool(step['verify']),
        }
    # Unreachable in practice; kept so the contract is explicit.
    return {
        'index': index,
        'action': step['action'],
        'ok': False,
        'attempts': attempts,
        'error': {
            'code': last_error.code if last_error else 'EXECUTION_FAILED',
            'message': last_error.message if last_error else 'retries exhausted',
        },
    }


async def run_browser_plan(
    steps: Any,
    *,
    engine: ChromeEngine | None = None,
    max_retries: int = MAX_RETRIES_PER_STEP,
    on_event: EventCallback | None = None,
) -> dict[str, Any]:
    """Execute a browser plan sequentially with verification and recovery.

    Returns a report dict with ``success``, ``status`` (``completed``,
    ``failed``, ``approval_required``, ``stopped``, ``invalid``), per-step
    results and, when relevant, the pending approval and remaining steps.
    """
    try:
        normalised = validate_steps(steps)
    except PlanError as exc:
        return {
            'success': False,
            'status': 'invalid',
            'error': {'code': exc.code, 'message': exc.message},
            'steps_total': 0,
            'steps_completed': 0,
            'report': [],
        }

    eng = engine if engine is not None else get_engine()
    if not isinstance(max_retries, int) or isinstance(max_retries, bool) or not 0 <= max_retries <= 3:
        return {
            'success': False,
            'status': 'invalid',
            'error': {
                'code': 'INVALID_ARGS',
                'message': 'max_retries must be an integer between 0 and 3',
            },
            'steps_total': 0,
            'steps_completed': 0,
            'report': [],
        }

    _emit(on_event, {'type': 'plan_start', 'steps': len(normalised)})
    report: list[dict[str, Any]] = []

    for index, step in enumerate(normalised, start=1):
        status = eng.status()
        if status.get('stopped'):
            _emit(on_event, {'type': 'plan_stopped', 'index': index})
            return {
                'success': False,
                'status': 'stopped',
                'error': {
                    'code': 'STOPPED',
                    'message': 'browser automation stopped before this step',
                },
                'steps_total': len(normalised),
                'steps_completed': len(report),
                'report': report,
                'remaining_steps': normalised[index - 1:],
            }

        _emit(on_event, {'type': 'step_start', 'index': index, 'action': step['action']})
        outcome = await _execute_step(
            eng, step, max_retries=max_retries, on_event=on_event, index=index,
        )
        report.append(outcome)

        if outcome.get('approval_required'):
            _emit(on_event, {
                'type': 'plan_approval',
                'index': index,
                'action': step['action'],
                'pending_id': outcome['approval'].get('pending_id'),
            })
            return {
                'success': False,
                'status': 'approval_required',
                'approval': outcome['approval'],
                'paused_at_step': index,
                'steps_total': len(normalised),
                'steps_completed': len([r for r in report if r.get('ok')]),
                'report': report,
                'remaining_steps': normalised[index:],
                'note': (
                    'plan paused: approve or deny the pending action, then '
                    're-submit the remaining steps'
                ),
            }

        if not outcome.get('ok'):
            _emit(on_event, {
                'type': 'plan_failed',
                'index': index,
                'action': step['action'],
                'error': outcome.get('error'),
            })
            return {
                'success': False,
                'status': 'failed',
                'failed_step': outcome,
                'steps_total': len(normalised),
                'steps_completed': len([r for r in report if r.get('ok')]),
                'report': report,
                'remaining_steps': normalised[index:],
            }

        _emit(on_event, {'type': 'step_ok', 'index': index, 'action': step['action']})

    _emit(on_event, {'type': 'plan_done', 'status': 'completed'})
    return {
        'success': True,
        'status': 'completed',
        'steps_total': len(normalised),
        'steps_completed': len(report),
        'report': report,
    }
