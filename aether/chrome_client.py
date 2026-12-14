"""Cross-process routing for Chrome commands (voice/CLI <-> backend).

The native messaging bridge is owned by **one** process: the FastAPI backend
(``app/chrome_api.py``) that the Chrome extension's native host connects to.
Voice (``aether_cli``/``AETHERUnified``) and other non-backend processes must
therefore reach Chrome through the authenticated loopback HTTP API instead of
the in-process :class:`~aether.chrome_control.ChromeEngine` singleton.

Routing rule used everywhere in this module:

* **local engine** when this process owns the bridge (it attached at least
  once - we ARE the backend), even while the extension is temporarily offline,
  so callers get an honest ``BRIDGE_OFFLINE`` instead of a transport error;
* otherwise **HTTP** to ``http://127.0.0.1:$PORT/api/chrome/...`` with
  ``Authorization: Bearer $AETHER_API_TOKEN`` (env > repo ``.env``);
* if neither works, raise an explicit :class:`ChromeError` - never fake
  success.

Only loopback backend URLs are accepted (same policy as the native host).
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

import httpx

from aether.chrome_control import ChromeError, get_engine

log = logging.getLogger('aether.chrome.client')

DEFAULT_PORT = 8000
#: Must exceed the engine's per-command timeout (30 s) so the backend gets a
#: chance to answer before the client gives up; otherwise long commands are
#: aborted client-side while they are still running.
REQUEST_TIMEOUT_S = 45.0

#: Actions a *voice* command may run directly. Everything here is SAFE/LOW in
#: the engine catalogue; page interaction (click/fill/select) and close_tab
#: are deliberately excluded - those go through the chat brain's
#: ``chrome_command`` with its approval flow.
VOICE_ALLOWED_ACTIONS = frozenset({
    'ping',
    'list_tabs',
    'get_active_tab',
    'create_tab',
    'activate_tab',
    'navigate',
    'go_back',
    'go_forward',
    'reload',
    'get_page_info',
    'find_elements',
    'scroll',
    'wait_ready',
    'read_tabs',
    'screenshot',
})


class ConfigError(ChromeError):
    def __init__(self, message: str):
        super().__init__('CONFIG', message)


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def load_dotenv_file(path: Path | None = None) -> dict[str, str]:
    """Minimal KEY=VALUE parser for the repo .env (no dependency on python-dotenv)."""
    target = path or (_repo_root() / '.env')
    values: dict[str, str] = {}
    try:
        raw = target.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return values
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, _, value = line.partition('=')
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            values[key] = value
    return values


def resolve_backend(
    env: dict[str, str] | None = None,
    dotenv_path: Path | None = None,
) -> tuple[str, str]:
    """Return ``(base_url, token)`` for the loopback backend.

    Resolution: process env > .env > defaults. Raises :class:`ConfigError`
    for a missing/placeholder token or a non-loopback override.
    """
    environ = dict(os.environ if env is None else env)
    file_values = load_dotenv_file(dotenv_path)

    def pick(name: str, default: str | None = None) -> str | None:
        return environ.get(name) or file_values.get(name) or default

    token = pick('AETHER_API_TOKEN')
    if not token or token.startswith('replace_') or len(token) < 32:
        raise ConfigError(
            'AETHER_API_TOKEN is missing or a placeholder; set a random token of '
            'at least 32 characters in .env'
        )
    port = pick('PORT', str(DEFAULT_PORT)) or str(DEFAULT_PORT)
    if not port.isdigit() or not 1 <= int(port) <= 65535:
        raise ConfigError(f'PORT must be 1-65535, got {port!r}')
    base = environ.get('AETHER_BACKEND_URL') or f'http://127.0.0.1:{port}'
    allowed = ('http://127.0.0.1:', 'http://localhost:', 'http://[::1]:')
    if not base.startswith(allowed):
        raise ConfigError(
            f'backend URL must be loopback (127.0.0.1/localhost), got {base.split("?", 1)[0]!r}'
        )
    return base.rstrip('/'), token


def _headers(token: str) -> dict[str, str]:
    return {'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'}


def _owns_bridge() -> bool:
    """True when THIS process is the bridge owner (the backend).

    The native-messaging bridge attaches to exactly one process. Once it has
    attached here, this process must answer locally even while the extension
    is temporarily offline - routing to our own HTTP API would either fail
    auth/config checks or hide a real BRIDGE_OFFLINE behind a transport error.
    """
    return get_engine().bridge.ever_attached


def _raise_for_transport(exc: Exception) -> ChromeError:
    if isinstance(exc, httpx.ConnectError):
        return ChromeError(
            'BACKEND_UNAVAILABLE',
            'AETHER backend is not running; start it with '
            '"uvicorn app.main_enhanced:app --port 8000" (voice/CLI browser '
            'commands are routed to the backend)',
        )
    if isinstance(exc, httpx.TimeoutException):
        return ChromeError('TIMEOUT', 'backend did not answer in time')
    return ChromeError('EXECUTION_FAILED', f'backend request failed: {exc}')


def _interpret(payload: Any) -> dict[str, Any]:
    """Normalise a backend JSON payload; raise for HTTP-level failures."""
    if not isinstance(payload, dict):
        raise ChromeError('EXECUTION_FAILED', 'backend returned a non-object response')
    if payload.get('status') == 'error':
        error = payload.get('error') if isinstance(payload.get('error'), dict) else {}
        raise ChromeError(
            str(error.get('code') or 'EXECUTION_FAILED'),
            str(error.get('message') or 'backend reported an error'),
        )
    return payload


# --------------------------------------------------------------------------
# Async API (used by the tool registry handlers / planner)
# --------------------------------------------------------------------------

async def http_request(method: str, path: str, json_body: dict | None = None) -> Any:
    base, token = resolve_backend()
    url = f'{base}{path}'
    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_S) as client:
            response = await client.request(
                method, url, json=json_body, headers=_headers(token),
            )
    except httpx.HTTPError as exc:
        raise _raise_for_transport(exc) from exc
    if response.status_code in (401, 403):
        raise ChromeError('AUTH_FAILED', 'backend rejected AETHER_API_TOKEN')
    if response.status_code == 503:
        raise ChromeError('CONFIG', 'backend has no valid AETHER_API_TOKEN configured')
    if response.status_code >= 400:
        raise ChromeError('EXECUTION_FAILED', f'backend returned HTTP {response.status_code}')
    try:
        return response.json()
    except ValueError as exc:
        raise ChromeError('EXECUTION_FAILED', 'backend returned invalid JSON') from exc


async def http_status() -> dict[str, Any]:
    return dict(await http_request('GET', '/api/chrome/status'))


async def http_approvals() -> list[dict[str, Any]]:
    payload = await http_request('GET', '/api/chrome/approvals')
    approvals = payload.get('approvals')
    return approvals if isinstance(approvals, list) else []


async def http_command(action: str, args: dict[str, Any], timeout_s: float | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {'action': action, 'args': args}
    if timeout_s is not None:
        body['timeout_s'] = timeout_s
    return _interpret(await http_request('POST', '/api/chrome/command', body))


async def http_decision(pending_id: str, approve: bool, timeout_s: float | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {'pending_id': pending_id, 'approve': approve}
    if timeout_s is not None:
        body['timeout_s'] = timeout_s
    return _interpret(await http_request('POST', '/api/chrome/decision', body))


async def http_stop(enabled: bool) -> dict[str, Any]:
    return dict(await http_request('POST', '/api/chrome/stop', {'enabled': enabled}))


async def submit_action(
    action: str,
    args: dict[str, Any] | None = None,
    timeout_s: float | None = None,
) -> dict[str, Any]:
    """Run one Chrome action: local engine when we own the bridge, else HTTP."""
    engine = get_engine()
    if _owns_bridge():
        return await engine.submit(action, args or {}, timeout_s)
    return await http_command(action, args or {}, timeout_s)


async def decide_action(pending_id: str, approve: bool, timeout_s: float | None = None) -> dict[str, Any]:
    engine = get_engine()
    if _owns_bridge():
        return await engine.decide(pending_id, approve, timeout_s)
    return await http_decision(pending_id, approve, timeout_s)


async def fetch_status() -> dict[str, Any]:
    engine = get_engine()
    if _owns_bridge():
        return dict(engine.status())
    return await http_status()


async def fetch_approvals() -> list[dict[str, Any]]:
    engine = get_engine()
    if _owns_bridge():
        return engine.list_approvals()
    return await http_approvals()


async def set_automation(enabled: bool) -> dict[str, Any]:
    engine = get_engine()
    if _owns_bridge():
        return dict(engine.set_stopped(enabled))
    return await http_stop(enabled)


# --------------------------------------------------------------------------
# Blocking API (voice tool handlers run in worker threads via to_thread)
# --------------------------------------------------------------------------

def http_status_sync() -> dict[str, Any]:
    base, token = resolve_backend()
    try:
        with httpx.Client(timeout=REQUEST_TIMEOUT_S) as client:
            response = client.get(f'{base}/api/chrome/status', headers=_headers(token))
    except httpx.HTTPError as exc:
        raise _raise_for_transport(exc) from exc
    if response.status_code in (401, 403):
        raise ChromeError('AUTH_FAILED', 'backend rejected AETHER_API_TOKEN')
    if response.status_code >= 400:
        raise ChromeError('EXECUTION_FAILED', f'backend returned HTTP {response.status_code}')
    try:
        return dict(response.json())
    except ValueError as exc:
        raise ChromeError('EXECUTION_FAILED', 'backend returned invalid JSON') from exc


def submit_action_sync(
    action: str,
    args: dict[str, Any] | None = None,
    timeout_s: float | None = None,
) -> dict[str, Any]:
    """Blocking ``submit_action`` for sync handlers (voice tools).

    Local path uses :meth:`ChromeEngine.submit_sync` (hops onto the bridge
    owner's event loop); remote path uses the sync HTTP client.
    """
    engine = get_engine()
    if _owns_bridge():
        return engine.submit_sync(action, args or {}, timeout_s)
    body: dict[str, Any] = {'action': action, 'args': args or {}}
    if timeout_s is not None:
        body['timeout_s'] = timeout_s
    base, token = resolve_backend()
    try:
        with httpx.Client(timeout=REQUEST_TIMEOUT_S) as client:
            response = client.post(
                f'{base}/api/chrome/command', json=body, headers=_headers(token),
            )
    except httpx.HTTPError as exc:
        raise _raise_for_transport(exc) from exc
    if response.status_code in (401, 403):
        raise ChromeError('AUTH_FAILED', 'backend rejected AETHER_API_TOKEN')
    if response.status_code >= 400:
        raise ChromeError('EXECUTION_FAILED', f'backend returned HTTP {response.status_code}')
    try:
        return _interpret(response.json())
    except ValueError as exc:
        raise ChromeError('EXECUTION_FAILED', 'backend returned invalid JSON') from exc


def fetch_status_sync() -> dict[str, Any]:
    engine = get_engine()
    if _owns_bridge():
        return dict(engine.status())
    return http_status_sync()


def fetch_approvals_sync() -> list[dict[str, Any]]:
    engine = get_engine()
    if _owns_bridge():
        return engine.list_approvals()
    base, token = resolve_backend()
    try:
        with httpx.Client(timeout=REQUEST_TIMEOUT_S) as client:
            response = client.get(f'{base}/api/chrome/approvals', headers=_headers(token))
    except httpx.HTTPError as exc:
        raise _raise_for_transport(exc) from exc
    if response.status_code in (401, 403):
        raise ChromeError('AUTH_FAILED', 'backend rejected AETHER_API_TOKEN')
    if response.status_code >= 400:
        raise ChromeError('EXECUTION_FAILED', f'backend returned HTTP {response.status_code}')
    try:
        payload = response.json()
    except ValueError as exc:
        raise ChromeError('EXECUTION_FAILED', 'backend returned invalid JSON') from exc
    approvals = payload.get('approvals') if isinstance(payload, dict) else None
    return approvals if isinstance(approvals, list) else []
