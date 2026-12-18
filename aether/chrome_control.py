"""Chrome command engine: validation, risk classification, approvals, bridge.

The engine is the single enforcement point for every Chrome operation:

 * strict per-action argument validation (unknown fields rejected)
 * risk classification using the shared :class:`aether.tools.registry.Risk`
   enum: LOW-risk actions run immediately, MEDIUM+ actions require an explicit
   user approval recorded through :class:`aether.security.SecurityStore`
   (single-use, TTL-bound, scope-hashed - arguments are never stored)
 * emergency stop (engine-level and the global SecurityStore stop both block)
 * redacted audit rows (`chrome.<action>` + outcome only)
 * a bridge that carries execute/result frames to the extension over the
   native messaging WebSocket, with per-command correlation IDs and timeouts

Nothing here talks to Chrome directly; the transport is injected so tests can
drive the engine with an in-memory fake.
"""
from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import logging
import os
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aether.security import SecurityStore
from aether.tools.registry import Risk

log = logging.getLogger('aether.chrome')

PROTOCOL_VERSION = 1
DEFAULT_COMMAND_TIMEOUT_S = 30.0
APPROVAL_TTL_S = 120
MAX_TAB_ID = 10**9
MAX_URL_LENGTH = 2048
MAX_FIELDS = 10
MAX_FIELD_VALUE = 2000
MAX_SELECTOR_LENGTH = 300
MAX_TAB_IDS = 10
MAX_SCREENSHOT_BYTES = 4_000_000
AUDIT_TASK = 'browser-operation'


class ChromeError(Exception):
    """Engine failure with a stable machine-readable code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message

    def as_dict(self) -> dict[str, Any]:
        return {'status': 'error', 'error': {'code': self.code, 'message': self.message}}


# --------------------------------------------------------------------------
# Argument validation (strict: unknown fields are rejected)
# --------------------------------------------------------------------------

def _expect_object(args: Any) -> dict[str, Any]:
    if not isinstance(args, dict):
        raise ChromeError('INVALID_ARGS', 'args must be a JSON object')
    return args


def _reject_unknown(args: dict[str, Any], allowed: frozenset[str]) -> None:
    unknown = sorted(set(args) - allowed)
    if unknown:
        raise ChromeError('INVALID_ARGS', f'unknown fields: {", ".join(unknown)}')


def _validate_http_url(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ChromeError('INVALID_ARGS', 'url must be a non-empty string')
    url = value.strip()
    if len(url) > MAX_URL_LENGTH:
        raise ChromeError('INVALID_ARGS', f'url exceeds {MAX_URL_LENGTH} characters')
    if '://' not in url:
        raise ChromeError('INVALID_URL', f'not a valid absolute URL: {url[:80]}')
    scheme, _, rest = url.partition('://')
    if scheme.lower() not in ('http', 'https'):
        raise ChromeError('UNSUPPORTED_URL', f'only http/https URLs are allowed, got "{scheme}:"')
    if not rest or rest.startswith('/'):
        raise ChromeError('INVALID_URL', 'URL host is missing')
    if '@' in url.split('://', 1)[1].split('/', 1)[0]:
        raise ChromeError('INVALID_URL', 'URLs with embedded credentials are not allowed')
    return url


def _validate_tab_id(value: Any, *, required: bool) -> int | None:
    if value is None:
        if required:
            raise ChromeError('INVALID_ARGS', 'tab_id is required')
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0 or value > MAX_TAB_ID:
        raise ChromeError('INVALID_ARGS', 'tab_id must be a non-negative integer')
    return value


def _validate_bool(value: Any, key: str) -> bool | None:
    if value is None:
        return None
    if not isinstance(value, bool):
        raise ChromeError('INVALID_ARGS', f'{key} must be a boolean')
    return value


# Action validators: args -> normalised args (ChromeError on bad input).

def _v_noop(args: Any) -> dict[str, Any]:
    _reject_unknown(_expect_object(args), frozenset())
    return {}


def _v_create_tab(args: Any) -> dict[str, Any]:
    parsed = _expect_object(args)
    _reject_unknown(parsed, frozenset({'url', 'active'}))
    if 'url' not in parsed:
        raise ChromeError('INVALID_ARGS', 'url is required')
    out = {'url': _validate_http_url(parsed['url'])}
    active = _validate_bool(parsed.get('active'), 'active')
    if active is not None:
        out['active'] = active
    return out


def _v_tab_id_required(args: Any) -> dict[str, Any]:
    parsed = _expect_object(args)
    _reject_unknown(parsed, frozenset({'tab_id'}))
    return {'tab_id': _validate_tab_id(parsed.get('tab_id'), required=True)}


def _v_navigate(args: Any) -> dict[str, Any]:
    parsed = _expect_object(args)
    _reject_unknown(parsed, frozenset({'url', 'tab_id'}))
    if 'url' not in parsed:
        raise ChromeError('INVALID_ARGS', 'url is required')
    out: dict[str, Any] = {'url': _validate_http_url(parsed['url'])}
    tab_id = _validate_tab_id(parsed.get('tab_id'), required=False)
    if tab_id is not None:
        out['tab_id'] = tab_id
    return out


def _v_tab_id_optional(args: Any) -> dict[str, Any]:
    parsed = _expect_object(args)
    _reject_unknown(parsed, frozenset({'tab_id'}))
    tab_id = _validate_tab_id(parsed.get('tab_id'), required=False)
    return {'tab_id': tab_id} if tab_id is not None else {}


def _v_reload(args: Any) -> dict[str, Any]:
    parsed = _expect_object(args)
    _reject_unknown(parsed, frozenset({'tab_id', 'bypass_cache'}))
    out: dict[str, Any] = {}
    tab_id = _validate_tab_id(parsed.get('tab_id'), required=False)
    if tab_id is not None:
        out['tab_id'] = tab_id
    bypass = _validate_bool(parsed.get('bypass_cache'), 'bypass_cache')
    if bypass is not None:
        out['bypass_cache'] = bypass
    return out


def _validate_target(args: dict[str, Any], out: dict[str, Any]) -> None:
    """Exactly one of uid / selector (the element identity pair)."""
    uid = args.get('uid')
    selector = args.get('selector')
    if (uid is None) == (selector is None):
        raise ChromeError('INVALID_ARGS', 'exactly one of uid or selector is required')
    if uid is not None:
        if not isinstance(uid, int) or isinstance(uid, bool) or uid < 0 or uid > MAX_TAB_ID:
            raise ChromeError('INVALID_ARGS', 'uid must be a non-negative integer')
        out['uid'] = uid
    else:
        if not isinstance(selector, str) or not selector.strip() or len(selector) > MAX_SELECTOR_LENGTH:
            raise ChromeError('INVALID_ARGS', f'selector must be a non-empty string up to {MAX_SELECTOR_LENGTH} characters')
        out['selector'] = selector.strip()


def _v_click(args: Any) -> dict[str, Any]:
    parsed = _expect_object(args)
    # NOTE: 'approved' is deliberately not accepted from clients - only the
    # engine adds it after a recorded approval (prevents bypassing the danger
    # check by sending approved=true directly).
    _reject_unknown(parsed, frozenset({'tab_id', 'uid', 'selector'}))
    out: dict[str, Any] = {}
    tab_id = _validate_tab_id(parsed.get('tab_id'), required=False)
    if tab_id is not None:
        out['tab_id'] = tab_id
    _validate_target(parsed, out)
    return out


def _v_fill(args: Any) -> dict[str, Any]:
    parsed = _expect_object(args)
    _reject_unknown(parsed, frozenset({'tab_id', 'fields'}))
    out: dict[str, Any] = {}
    tab_id = _validate_tab_id(parsed.get('tab_id'), required=False)
    if tab_id is not None:
        out['tab_id'] = tab_id
    fields = parsed.get('fields')
    if not isinstance(fields, list) or not 1 <= len(fields) <= MAX_FIELDS:
        raise ChromeError('INVALID_ARGS', f'fields must be an array of 1-{MAX_FIELDS} entries')
    normalised: list[dict[str, Any]] = []
    for index, entry in enumerate(fields):
        if not isinstance(entry, dict):
            raise ChromeError('INVALID_ARGS', f'fields[{index}] must be an object')
        _reject_unknown(entry, frozenset({'uid', 'selector', 'value'}))
        value = entry.get('value')
        if not isinstance(value, str) or len(value) > MAX_FIELD_VALUE:
            raise ChromeError(
                'INVALID_ARGS',
                f'fields[{index}].value must be a string up to {MAX_FIELD_VALUE} characters',
            )
        field_out: dict[str, Any] = {'value': value}
        _validate_target(entry, field_out)
        normalised.append(field_out)
    out['fields'] = normalised
    return out


def _v_select(args: Any) -> dict[str, Any]:
    parsed = _expect_object(args)
    _reject_unknown(parsed, frozenset({'tab_id', 'uid', 'selector', 'value'}))
    out: dict[str, Any] = {}
    tab_id = _validate_tab_id(parsed.get('tab_id'), required=False)
    if tab_id is not None:
        out['tab_id'] = tab_id
    _validate_target(parsed, out)
    value = parsed.get('value')
    if not isinstance(value, str) or not value.strip() or len(value) > 200:
        raise ChromeError('INVALID_ARGS', 'value must be a non-empty string up to 200 characters')
    out['value'] = value
    return out


def _v_scroll(args: Any) -> dict[str, Any]:
    parsed = _expect_object(args)
    _reject_unknown(parsed, frozenset({'tab_id', 'direction', 'amount'}))
    out: dict[str, Any] = {}
    tab_id = _validate_tab_id(parsed.get('tab_id'), required=False)
    if tab_id is not None:
        out['tab_id'] = tab_id
    direction = parsed.get('direction')
    if direction not in ('down', 'up', 'left', 'right'):
        raise ChromeError('INVALID_ARGS', 'direction must be down, up, left or right')
    out['direction'] = direction
    amount = parsed.get('amount')
    if amount is not None:
        if not isinstance(amount, int) or isinstance(amount, bool) or not 1 <= amount <= 20000:
            raise ChromeError('INVALID_ARGS', 'amount must be an integer between 1 and 20000')
        out['amount'] = amount
    return out


def _v_wait_ready(args: Any) -> dict[str, Any]:
    parsed = _expect_object(args)
    _reject_unknown(parsed, frozenset({'tab_id', 'timeout_ms'}))
    out: dict[str, Any] = {}
    tab_id = _validate_tab_id(parsed.get('tab_id'), required=False)
    if tab_id is not None:
        out['tab_id'] = tab_id
    timeout_ms = parsed.get('timeout_ms')
    if timeout_ms is not None:
        if not isinstance(timeout_ms, int) or isinstance(timeout_ms, bool) or not 500 <= timeout_ms <= 15000:
            raise ChromeError('INVALID_ARGS', 'timeout_ms must be an integer between 500 and 15000')
        out['timeout_ms'] = timeout_ms
    return out


def _v_read_tabs(args: Any) -> dict[str, Any]:
    parsed = _expect_object(args)
    _reject_unknown(parsed, frozenset({'tab_ids'}))
    tab_ids = parsed.get('tab_ids')
    if tab_ids is None:
        return {}
    if not isinstance(tab_ids, list) or not 1 <= len(tab_ids) <= MAX_TAB_IDS:
        raise ChromeError('INVALID_ARGS', f'tab_ids must be an array of 1-{MAX_TAB_IDS} tab ids')
    normalised: list[int] = []
    for value in tab_ids:
        tab_id = _validate_tab_id(value, required=True)
        if tab_id not in normalised:
            normalised.append(tab_id)
    return {'tab_ids': normalised}


def _v_find_elements(args: Any) -> dict[str, Any]:
    parsed = _expect_object(args)
    _reject_unknown(parsed, frozenset({'tab_id', 'selector', 'limit'}))
    out: dict[str, Any] = {}
    tab_id = _validate_tab_id(parsed.get('tab_id'), required=False)
    if tab_id is not None:
        out['tab_id'] = tab_id
    selector = parsed.get('selector')
    if selector is not None:
        if not isinstance(selector, str) or not selector.strip() or len(selector) > MAX_SELECTOR_LENGTH:
            raise ChromeError(
                'INVALID_ARGS',
                f'selector must be a non-empty string up to {MAX_SELECTOR_LENGTH} characters',
            )
        out['selector'] = selector.strip()
    limit = parsed.get('limit')
    if limit is not None:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 50:
            raise ChromeError('INVALID_ARGS', 'limit must be an integer between 1 and 50')
        out['limit'] = limit
    return out


def _v_screenshot(args: Any) -> dict[str, Any]:
    parsed = _expect_object(args)
    _reject_unknown(parsed, frozenset({'tab_id', 'quality', 'max_width'}))
    out: dict[str, Any] = {}
    tab_id = _validate_tab_id(parsed.get('tab_id'), required=False)
    if tab_id is not None:
        out['tab_id'] = tab_id
    quality = parsed.get('quality')
    if quality is not None:
        if not isinstance(quality, (int, float)) or isinstance(quality, bool) or not 0.3 <= quality <= 0.9:
            raise ChromeError('INVALID_ARGS', 'quality must be a number between 0.3 and 0.9')
        out['quality'] = float(quality)
    max_width = parsed.get('max_width')
    if max_width is not None:
        if not isinstance(max_width, int) or isinstance(max_width, bool) or not 320 <= max_width <= 1920:
            raise ChromeError('INVALID_ARGS', 'max_width must be an integer between 320 and 1920')
        out['max_width'] = max_width
    return out


# --------------------------------------------------------------------------
# Action catalogue
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class ActionSpec:
    name: str
    risk: Risk
    summary: str
    validate: Callable[[Any], dict[str, Any]]


ACTIONS: dict[str, ActionSpec] = {
    spec.name: spec
    for spec in (
        ActionSpec('ping', Risk.SAFE, 'Liveness check of the extension bridge.', _v_noop),
        ActionSpec('list_tabs', Risk.LOW, 'List all open tabs (id, url, title, window; works on chrome:// tabs too).', _v_noop),
        ActionSpec('get_active_tab', Risk.LOW, 'Read the active tab of the focused window.', _v_noop),
        ActionSpec('create_tab', Risk.LOW, 'Open a new http/https tab.', _v_create_tab),
        ActionSpec('activate_tab', Risk.LOW, 'Focus an existing tab by id.', _v_tab_id_required),
        ActionSpec('navigate', Risk.LOW, 'Navigate a tab to an http/https URL.', _v_navigate),
        ActionSpec('go_back', Risk.LOW, 'History back in a tab.', _v_tab_id_optional),
        ActionSpec('go_forward', Risk.LOW, 'History forward in a tab.', _v_tab_id_optional),
        ActionSpec('reload', Risk.LOW, 'Reload a tab (optional cache bypass).', _v_reload),
        ActionSpec('get_page_info', Risk.LOW, 'Read a bounded text/DOM summary of a page.', _v_tab_id_optional),
        ActionSpec('find_elements', Risk.LOW, 'List visible interactive elements (uid, role, text).', _v_find_elements),
        # Dangerous targets (buy/pay/delete/send...) escalate to an approval
        # after inspection; benign clicks stay LOW.
        ActionSpec('click', Risk.LOW, 'Click an element by uid/selector (sensitive targets need approval).', _v_click),
        ActionSpec('scroll', Risk.LOW, 'Scroll the page in a direction.', _v_scroll),
        ActionSpec('wait_ready', Risk.LOW, 'Wait until the page reaches a ready state.', _v_wait_ready),
        ActionSpec('read_tabs', Risk.LOW, 'Read page text/DOM from up to 10 tabs (http/https pages only; use list_tabs for tab titles/URLs).', _v_read_tabs),
        ActionSpec('screenshot', Risk.LOW, 'Capture the active tab viewport to a local file.', _v_screenshot),
        # Typing into pages and changing selections are MEDIUM (explicit approval).
        ActionSpec('fill_form', Risk.MEDIUM, 'Type into safe text fields (requires approval).', _v_fill),
        ActionSpec('select_option', Risk.MEDIUM, 'Choose a dropdown option (requires approval).', _v_select),
        # Closing a tab can lose unsaved page state -> explicit approval.
        ActionSpec('close_tab', Risk.MEDIUM, 'Close a tab (requires approval).', _v_tab_id_required),
    )
}


def action_catalogue() -> dict[str, dict[str, Any]]:
    """Status-safe description of every action (used by /api/chrome/status)."""
    return {
        name: {'risk': spec.risk.name.lower(), 'summary': spec.summary}
        for name, spec in sorted(ACTIONS.items())
    }


# --------------------------------------------------------------------------
# Bridge transport (extension <-> engine correlation)
# --------------------------------------------------------------------------

class ChromeBridge:
    """Correlates execute/result frames with the connected extension session.

    The session is anything with ``async def send(dict) -> None`` (the
    WebSocket route provides one); tests attach an in-memory fake.
    """

    def __init__(self) -> None:
        self._session: Any | None = None
        self._pending: dict[str, asyncio.Future] = {}
        self.connected_at: float | None = None
        self.last_result_at: float | None = None
        #: Event loop the session was attached on (the bridge owner's loop).
        #: Used by ChromeEngine.submit_sync to hop onto it from worker threads.
        self.owner_loop: asyncio.AbstractEventLoop | None = None
        #: True once a session has been attached in THIS process. The bridge
        #: is owned by exactly one process (the backend); a process where this
        #: flag is set is the backend itself and must never route commands to
        #: itself over HTTP - it reports BRIDGE_OFFLINE locally instead.
        self.ever_attached = False

    @property
    def connected(self) -> bool:
        return self._session is not None

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    def attach(self, session: Any) -> bool:
        """Register the extension session; False if another session is live."""
        if self._session is not None and self._session is not session:
            return False
        self._session = session
        self.connected_at = time.time()
        self.ever_attached = True
        try:
            self.owner_loop = asyncio.get_running_loop()
        except RuntimeError:
            pass  # sync attach: keep any previously known owner loop
        log.info('chrome bridge attached')
        return True

    def detach(self, session: Any) -> None:
        if self._session is not session:
            return
        self._session = None
        self.connected_at = None
        self.owner_loop = None
        log.info('chrome bridge detached')
        self.fail_all(ChromeError('BRIDGE_OFFLINE', 'Chrome bridge disconnected'))

    def fail_all(self, error: ChromeError) -> None:
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(error)
        self._pending.clear()

    async def execute(self, action: str, args: dict[str, Any], timeout_s: float) -> Any:
        session = self._session
        if session is None:
            raise ChromeError(
                'BRIDGE_OFFLINE',
                'Chrome extension is not connected; load the AETHER extension and keep Chrome running',
            )
        command_id = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        self._pending[command_id] = future
        try:
            await session.send({
                'type': 'execute',
                'id': command_id,
                'action': action,
                'args': args,
            })
            try:
                result = await asyncio.wait_for(future, timeout=timeout_s)
            except TimeoutError as exc:
                raise ChromeError('TIMEOUT', f'{action} timed out after {timeout_s:g}s') from exc
            self.last_result_at = time.time()
            return result
        finally:
            self._pending.pop(command_id, None)

    def deliver(self, message: dict[str, Any]) -> bool:
        """Resolve a pending command from a backend/extension result frame."""
        command_id = message.get('id')
        future = self._pending.get(command_id) if isinstance(command_id, str) else None
        if future is None or future.done():
            return False
        if message.get('ok') is True:
            future.set_result(message.get('result'))
        else:
            error = message.get('error') if isinstance(message.get('error'), dict) else {}
            future.set_exception(ChromeError(
                str(error.get('code') or 'EXECUTION_FAILED'),
                str(error.get('message') or 'extension reported an unknown failure'),
            ))
        return True


# --------------------------------------------------------------------------
# Engine
# --------------------------------------------------------------------------

@dataclass
class PendingApproval:
    key: str
    tool: str
    action: str
    args: dict[str, Any]
    task: str
    created: float = field(default_factory=time.time)


class ChromeEngine:
    """Validates, approves, dispatches and audits Chrome commands."""

    def __init__(self, store: SecurityStore | None = None, bridge: ChromeBridge | None = None):
        self.store = store or SecurityStore()
        self.bridge = bridge or ChromeBridge()
        self.stopped = False
        self._pending_approvals: dict[str, PendingApproval] = {}

    # -- status ------------------------------------------------------------

    def _is_stopped(self) -> bool:
        return self.stopped or self.store.stopped()

    def status(self) -> dict[str, Any]:
        self._purge_expired_approvals()
        return {
            'bridge_connected': self.bridge.connected,
            'stopped': self._is_stopped(),
            'engine_stopped': self.stopped,
            'global_stop': self.store.stopped(),
            'pending_approvals': len(self._pending_approvals),
            'pending_commands': self.bridge.pending_count,
            'protocol': PROTOCOL_VERSION,
            'actions': action_catalogue(),
        }

    def list_approvals(self) -> list[dict[str, Any]]:
        self._purge_expired_approvals()
        return [
            {
                'pending_id': pending_id,
                'action': pending.action,
                'risk': ACTIONS[pending.action].risk.name.lower(),
                'age_s': round(time.time() - pending.created, 1),
            }
            for pending_id, pending in sorted(self._pending_approvals.items())
        ]

    def set_stopped(self, enabled: bool) -> dict[str, Any]:
        """Engine-scoped emergency stop for browser automation only."""
        if enabled and not self.stopped:
            self.stopped = True
            self.bridge.fail_all(ChromeError('STOPPED', 'browser automation stopped by user'))
            self.store.audit('chrome.engine', 'stopped')
            log.warning('chrome engine stopped')
        elif not enabled and self.stopped:
            self.stopped = False
            self.store.audit('chrome.engine', 'resumed')
            log.info('chrome engine resumed')
        return self.status()

    # -- submission --------------------------------------------------------

    def submit_sync(
        self,
        action: Any,
        args: Any,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """Blocking submit for sync callers (voice tools run in worker threads).

        Schedules :meth:`submit` on the bridge owner's event loop and waits
        for it, so WebSocket sends and futures always stay on the loop that
        owns them. Raises ChromeError when no owner loop is available.
        """
        if not self.bridge.connected:
            raise ChromeError(
                'BRIDGE_OFFLINE',
                'Chrome extension is not connected; load the AETHER extension and keep Chrome running',
            )
        loop = self.bridge.owner_loop
        if loop is None or loop.is_closed():
            raise ChromeError(
                'BRIDGE_OFFLINE',
                'browser bridge event loop is not available in this process',
            )
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            raise ChromeError(
                'INVALID_CALL',
                'submit_sync was called on the engine loop; await submit() instead',
            )
        wait_s = (float(timeout_s) if timeout_s is not None else DEFAULT_COMMAND_TIMEOUT_S) + 10.0
        future = asyncio.run_coroutine_threadsafe(
            self.submit(action, args if args is not None else {}, timeout_s),
            loop,
        )
        try:
            return future.result(timeout=wait_s)
        except concurrent.futures.TimeoutError as exc:
            future.cancel()
            raise ChromeError('TIMEOUT', 'synchronous browser command timed out') from exc

    async def submit(
        self,
        action: Any,
        args: Any,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        if not isinstance(action, str) or not action:
            raise ChromeError('INVALID_ACTION', 'action must be a non-empty string')
        spec = ACTIONS.get(action)
        if spec is None:
            raise ChromeError(
                'INVALID_ACTION',
                f'unknown action "{action}"; allowed: {", ".join(sorted(ACTIONS))}',
            )
        normalised = spec.validate(args if args is not None else {})

        if self._is_stopped():
            raise ChromeError('STOPPED', 'browser automation is stopped (use resume to continue)')

        if spec.risk >= Risk.MEDIUM:
            return self._request_approval(spec, normalised)

        return await self._dispatch(spec, normalised, timeout_s)

    async def decide(
        self,
        pending_id: Any,
        approve: bool,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        if not isinstance(pending_id, str) or not pending_id:
            raise ChromeError('INVALID_ARGS', 'pending_id must be a non-empty string')
        if not isinstance(approve, bool):
            raise ChromeError('INVALID_ARGS', 'approve must be a boolean')
        pending = self._pending_approvals.pop(pending_id, None)
        if pending is None:
            raise ChromeError('APPROVAL_UNKNOWN', 'unknown or already handled approval request')
        try:
            self.store.decide(pending.key, approve)
        except ValueError as exc:
            raise ChromeError('APPROVAL_EXPIRED', str(exc)) from exc
        if not approve:
            self.store.audit(pending.tool, 'denied')
            return {'status': 'denied', 'action': pending.action}
        try:
            self.store.consume(pending.key, pending.tool, pending.args, pending.task)
        except ValueError as exc:
            raise ChromeError('APPROVAL_INVALID', str(exc)) from exc
        if self._is_stopped():
            raise ChromeError('STOPPED', 'browser automation is stopped')
        spec = ACTIONS[pending.action]
        bridge_args: dict[str, Any] = pending.args
        if pending.action == 'click':
            # The danger check ran during inspection; the recorded approval now
            # authorises the exact same click (scope hash covers original args).
            bridge_args = {**pending.args, 'approved': True}
        return await self._dispatch(spec, bridge_args, timeout_s)

    # -- internals ---------------------------------------------------------

    def _request_approval(
        self,
        spec: ActionSpec,
        args: dict[str, Any],
        *,
        reason: str | None = None,
        label: str | None = None,
    ) -> dict[str, Any]:
        tool = f'chrome.{spec.name}'
        key = self.store.request(tool, args, task=AUDIT_TASK, ttl=APPROVAL_TTL_S)
        pending_id = uuid.uuid4().hex
        self._pending_approvals[pending_id] = PendingApproval(
            key=key, tool=tool, action=spec.name, args=args, task=AUDIT_TASK,
        )
        self.store.audit(tool, 'approval_required')
        payload: dict[str, Any] = {
            'status': 'approval_required',
            'pending_id': pending_id,
            'action': spec.name,
            'risk': spec.risk.name.lower(),
            'expires_in_s': APPROVAL_TTL_S,
        }
        if reason is not None:
            payload['reason'] = reason
        if label is not None:
            payload['label'] = label
        return payload

    def _purge_expired_approvals(self) -> None:
        stale = [
            pending_id
            for pending_id, pending in self._pending_approvals.items()
            if time.time() - pending.created > APPROVAL_TTL_S + 30
        ]
        for pending_id in stale:
            self._pending_approvals.pop(pending_id, None)

    async def _dispatch(
        self,
        spec: ActionSpec,
        args: dict[str, Any],
        timeout_s: float | None,
    ) -> dict[str, Any]:
        tool = f'chrome.{spec.name}'
        timeout = DEFAULT_COMMAND_TIMEOUT_S if timeout_s is None else float(timeout_s)
        if not 1 <= timeout <= 120:
            raise ChromeError('INVALID_ARGS', 'timeout_s must be between 1 and 120 seconds')
        if self._is_stopped():
            raise ChromeError('STOPPED', 'browser automation is stopped')
        self.store.audit(tool, 'started')
        try:
            result = await self.bridge.execute(spec.name, args, timeout)
        except ChromeError as exc:
            self.store.audit(tool, f'failed:{exc.code}')
            raise
        except Exception as exc:  # unexpected transport failure
            self.store.audit(tool, 'failed:INTERNAL')
            log.exception('unexpected bridge failure for %s', tool)
            raise ChromeError('EXECUTION_FAILED', f'unexpected failure: {exc}') from exc

        # Mid-flight escalation: the content script flagged a sensitive target
        # (delete/buy/send...). Do NOT report completion - raise a real approval
        # scoped to the original args; decide() re-dispatches with approved=true.
        if spec.name == 'click' and isinstance(result, dict) and result.get('needs_approval') is True:
            return self._request_approval(
                spec,
                args,
                reason=str(result.get('matched') or 'sensitive target')[:160],
                label=str(result.get('label') or '')[:160],
            )

        if spec.name == 'screenshot':
            result = self._persist_screenshot(result)

        self.store.audit(tool, 'completed')
        return {'status': 'ok', 'action': spec.name, 'result': result}

    def _persist_screenshot(self, result: Any) -> dict[str, Any]:
        """Decode screenshot payload, write it to disk, return metadata only."""
        if not isinstance(result, dict) or not isinstance(result.get('data_b64'), str):
            raise ChromeError('EXECUTION_FAILED', 'screenshot result is missing image data')
        try:
            data = base64.b64decode(result['data_b64'], validate=True)
        except (ValueError, TypeError) as exc:
            raise ChromeError('EXECUTION_FAILED', 'screenshot data is not valid base64') from exc
        if not data:
            raise ChromeError('EXECUTION_FAILED', 'screenshot data is empty')
        if len(data) > MAX_SCREENSHOT_BYTES:
            raise ChromeError(
                'EXECUTION_FAILED',
                f'screenshot exceeds the {MAX_SCREENSHOT_BYTES} byte limit',
            )
        out_dir = Path(
            os.environ.get('AETHER_SCREENSHOT_OUTPUT')
            or (Path.home() / '.aether' / 'browser-screenshots')
        )
        out_dir.mkdir(parents=True, exist_ok=True)
        ext = 'jpg' if result.get('mime') == 'image/jpeg' else 'png'
        name = f"screenshot-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}.{ext}"
        path = out_dir / name
        path.write_bytes(data)
        if os.name == 'posix':
            path.chmod(0o600)
        return {
            'path': str(path.resolve()),
            'mime': result.get('mime'),
            'width': result.get('width'),
            'height': result.get('height'),
            'bytes': len(data),
        }


# --------------------------------------------------------------------------
# Process-wide singleton (shared by the HTTP routes and the WebSocket bridge)
# --------------------------------------------------------------------------

_engine: ChromeEngine | None = None


def get_engine() -> ChromeEngine:
    global _engine
    if _engine is None:
        _engine = ChromeEngine()
    return _engine


def set_engine(engine: ChromeEngine | None) -> None:
    """Test hook: install (or reset to default on None) the process engine."""
    global _engine
    _engine = engine
