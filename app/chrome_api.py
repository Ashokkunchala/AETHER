"""HTTP + WebSocket surface for the AETHER Chrome bridge.

Endpoints (all HTTP routes require the standard AETHER API token):

 * ``GET  /api/chrome/status``      - bridge/engine status + action catalogue
 * ``POST /api/chrome/command``     - submit a command (may return approval_required)
 * ``POST /api/chrome/decision``    - approve/deny a pending MEDIUM+ command
 * ``POST /api/chrome/stop``        - engine-scoped emergency stop/resume
 * ``GET  /api/chrome/approvals``   - pending approval requests (no arguments)
 * ``WS   /api/chrome/bridge``      - native messaging host transport
     (Authorization header is validated before the handshake completes)

The WebSocket is the only path that reaches Chrome: the native host connects
outward to loopback, so nothing listens on a debugging port and the extension
never holds a token.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from aether.chrome_control import (
    ACTIONS,
    PROTOCOL_VERSION,
    ChromeEngine,
    ChromeError,
    get_engine,
)
from app.core.auth import require_api_token, token_auth

log = logging.getLogger('aether.chrome.api')

router = APIRouter(prefix='/api/chrome', tags=['chrome'])


# --------------------------------------------------------------------------
# HTTP request models
# --------------------------------------------------------------------------

class CommandBody(BaseModel):
    action: str = Field(min_length=1, max_length=64, examples=['list_tabs'])
    args: dict[str, Any] = Field(default_factory=dict)
    timeout_s: float | None = Field(default=None, ge=1, le=120)


class DecisionBody(BaseModel):
    pending_id: str = Field(min_length=1, max_length=64)
    approve: bool
    timeout_s: float | None = Field(default=None, ge=1, le=120)


class StopBody(BaseModel):
    enabled: bool


def _error_payload(exc: ChromeError) -> dict[str, Any]:
    return exc.as_dict()


# --------------------------------------------------------------------------
# HTTP endpoints
# --------------------------------------------------------------------------

@router.get('/status')
async def status(_=Depends(require_api_token)) -> dict[str, Any]:
    return get_engine().status()


@router.get('/approvals')
async def approvals(_=Depends(require_api_token)) -> dict[str, Any]:
    return {'status': 'ok', 'approvals': get_engine().list_approvals()}


@router.post('/command')
async def command(body: CommandBody, _=Depends(require_api_token)) -> dict[str, Any]:
    engine = get_engine()
    try:
        return await engine.submit(body.action, body.args, body.timeout_s)
    except ChromeError as exc:
        return _error_payload(exc)


@router.post('/decision')
async def decision(body: DecisionBody, _=Depends(require_api_token)) -> dict[str, Any]:
    engine = get_engine()
    try:
        return await engine.decide(body.pending_id, body.approve, body.timeout_s)
    except ChromeError as exc:
        return _error_payload(exc)


@router.post('/stop')
async def stop(body: StopBody, _=Depends(require_api_token)) -> dict[str, Any]:
    return get_engine().set_stopped(body.enabled)


# --------------------------------------------------------------------------
# WebSocket bridge (native messaging host transport)
# --------------------------------------------------------------------------

class _WsSession:
    """Adapter: ChromeBridge sessions only need `async send(dict)`."""

    def __init__(self, websocket: WebSocket):
        self._websocket = websocket

    async def send(self, message: dict[str, Any]) -> None:
        await self._websocket.send_json(message)


async def _route_ui_request(engine: ChromeEngine, kind: Any, payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ChromeError('INVALID_ARGS', 'payload must be a JSON object')
    if kind == 'command':
        return await engine.submit(payload.get('action'), payload.get('args'), payload.get('timeout_s'))
    if kind == 'decision':
        if not isinstance(payload.get('approve'), bool):
            raise ChromeError('INVALID_ARGS', 'approve must be a boolean')
        return await engine.decide(payload.get('pending_id'), payload.get('approve'), payload.get('timeout_s'))
    if kind == 'status':
        return engine.status()
    if kind == 'approvals':
        return {'status': 'ok', 'approvals': engine.list_approvals()}
    if kind == 'stop':
        if not isinstance(payload.get('enabled'), bool):
            raise ChromeError('INVALID_ARGS', 'enabled must be a boolean')
        return engine.set_stopped(payload['enabled'])
    raise ChromeError('INVALID_KIND', f'unknown ui request kind: {kind!r}')


async def _serve_ui_request(
    engine: ChromeEngine,
    session: _WsSession,
    request_id: Any,
    kind: Any,
    payload: Any,
) -> None:
    try:
        response = await _route_ui_request(engine, kind, payload)
    except ChromeError as exc:
        response = exc.as_dict()
    except Exception:
        log.exception('ui request %r failed', kind)
        response = {'status': 'error', 'error': {'code': 'INTERNAL', 'message': 'internal server error'}}
    if not isinstance(request_id, str) or not request_id:
        # The extension always sends `ui-<uuid>`; anything else cannot match a
        # pending panel request, so answer nothing rather than an orphan id.
        log.warning('dropping ui request %r with invalid id %r', kind, request_id)
        return
    try:
        await session.send({'type': 'ui_response', 'id': request_id, 'payload': response})
    except Exception:
        log.debug('ui response dropped: bridge gone')


async def _handle_bridge_message(
    engine: ChromeEngine,
    session: _WsSession,
    message: Any,
    tasks: set[asyncio.Task],
) -> None:
    if not isinstance(message, dict) or not isinstance(message.get('type'), str):
        log.debug('dropping malformed bridge frame')
        return
    message_type = message['type']
    if message_type == 'hello':
        log.info(
            'native host hello: host_version=%s protocol=%s',
            message.get('host_version'), message.get('protocol'),
        )
        return
    if message_type == 'result':
        if not engine.bridge.deliver(message):
            log.debug('result for unknown or completed command id')
        return
    if message_type == 'pong':
        return
    if message_type == 'ui_request':
        request_id = message.get('id')
        kind = message.get('kind')
        payload = message.get('payload')
        # Concurrent: a decision awaiting an execute result must not block
        # other frames (including the very result it waits for).
        task = asyncio.create_task(
            _serve_ui_request(engine, session, request_id, kind, payload)
        )
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return
    log.debug('dropping unknown bridge message type: %r', message_type)


@router.websocket('/bridge')
async def bridge(websocket: WebSocket) -> None:
    # Authenticate before accepting the handshake: a wrong/missing token
    # never reaches the application layer of the bridge.
    try:
        token_auth.validate_token(websocket.headers.get('authorization'))
    except HTTPException as exc:
        code = 4401 if exc.status_code in (401, 403) else 4403
        await websocket.close(code=code)
        return
    except Exception:
        await websocket.close(code=4403)
        return

    # Reject a second live bridge before completing the handshake (4409).
    engine = get_engine()
    if engine.bridge.connected:
        await websocket.close(code=4409)
        return

    await websocket.accept()
    session = _WsSession(websocket)
    if not engine.bridge.attach(session):
        await websocket.close(code=4409)
        return

    tasks: set[asyncio.Task] = set()
    try:
        await session.send({
            'type': 'welcome',
            'protocol': PROTOCOL_VERSION,
            'server': 'aether',
            'actions': sorted(ACTIONS),
        })
        while True:
            try:
                message = await websocket.receive_json()
            except WebSocketDisconnect:
                break
            except Exception:
                log.warning('dropping unparseable bridge frame')
                continue
            await _handle_bridge_message(engine, session, message, tasks)
    except WebSocketDisconnect:
        pass
    finally:
        for task in tasks:
            task.cancel()
        engine.bridge.detach(session)
