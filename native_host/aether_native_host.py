#!/usr/bin/env python3
"""AETHER Chrome native messaging host.

Bridges Chrome's native messaging stdio protocol (4-byte little-endian length
prefix + UTF-8 JSON, max 1 MB per frame) to the local AETHER backend over an
authenticated WebSocket. Chrome starts this process when the AETHER extension
calls chrome.runtime.connectNative("com.aether.browser").

Security model:
 * stdout carries protocol frames only - all logging goes to stderr and a
   rotating file under ~/.aether/logs/. Nothing else may ever touch stdout.
 * the backend connection is loopback-only (127.0.0.1/localhost) and requires
   the AETHER API token from the environment or the repository .env file;
   non-loopback bridge URLs are refused so the token never leaves the machine.
 * logs contain message types and sizes only - never tokens, arguments,
   page content or results.

Exit codes: 0 normal (stdin EOF / clean shutdown), 2 configuration error,
3 unexpected failure.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import logging.handlers
import os
import struct
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import websockets

HOST_NAME = 'com.aether.browser'
HOST_VERSION = '0.1.0'
PROTOCOL_VERSION = 1
MAX_MESSAGE_BYTES = 1_000_000  # Chrome's native messaging hard limit
RECONNECT_MIN_S = 0.5
RECONNECT_MAX_S = 15.0
STDOUT_QUEUE_MAX = 256
WS_QUEUE_MAX = 256

# Sentinel written to the stdout queue to stop the writer task on shutdown.
EOF = object()

log = logging.getLogger('aether.native_host')


class ProtocolError(Exception):
    """Framing violation, oversized frame or malformed payload."""


class ConfigError(Exception):
    """Missing or unsafe bridge configuration."""


# --------------------------------------------------------------------------
# Framing (Chrome native messaging)
# --------------------------------------------------------------------------

def _read_exact(stream: Any, count: int) -> bytes | None:
    """Read exactly `count` bytes; None only when EOF starts on a boundary."""
    chunks: list[bytes] = []
    remaining = count
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            if not chunks:
                return None
            raise ProtocolError('stream ended mid-frame')
        chunks.append(chunk)
        remaining -= len(chunk)
    return b''.join(chunks)


def read_frame(stream: Any) -> dict[str, Any] | None:
    """Read one length-prefixed JSON frame. Returns None on clean EOF."""
    header = _read_exact(stream, 4)
    if header is None:
        return None
    (length,) = struct.unpack('<I', header)
    if length == 0:
        raise ProtocolError('empty frame')
    if length > MAX_MESSAGE_BYTES:
        raise ProtocolError(f'frame too large: {length} bytes (max {MAX_MESSAGE_BYTES})')
    payload = _read_exact(stream, length)
    if payload is None:
        raise ProtocolError('stream ended mid-frame')
    try:
        message = json.loads(payload.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError(f'invalid JSON payload: {exc}') from exc
    if not isinstance(message, dict) or not isinstance(message.get('type'), str):
        raise ProtocolError('frame must be a JSON object with a string "type"')
    return message


def encode_frame(message: dict[str, Any]) -> bytes:
    """Serialise one outbound frame (length prefix + UTF-8 JSON)."""
    payload = json.dumps(message, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    if len(payload) > MAX_MESSAGE_BYTES:
        raise ProtocolError(f'outbound frame too large: {len(payload)} bytes')
    return struct.pack('<I', len(payload)) + payload


def write_frame(stream: Any, message: dict[str, Any], lock: threading.Lock | None = None) -> None:
    """Write one frame and flush. Thread-safe when given a lock."""
    data = encode_frame(message)
    if lock is None:
        stream.write(data)
        stream.flush()
        return
    with lock:
        stream.write(data)
        stream.flush()


# --------------------------------------------------------------------------
# Routing (validated pass-through; unknown types are dropped)
# --------------------------------------------------------------------------

# Backend -> extension.
FORWARD_TO_EXTENSION = frozenset({'execute', 'ui_result', 'ui_response', 'welcome', 'ping', 'error'})
# Extension -> backend.
FORWARD_TO_BACKEND = frozenset({'hello', 'result', 'ui_request', 'pong'})
# Extension liveness heartbeats are answered by the host itself; they never
# need a backend round trip (the backend does not track extension pings).
LOCAL_HOST_MESSAGES = frozenset({'ping'})


def route_backend_message(message: dict[str, Any]) -> list[dict[str, Any]]:
    """Frames from the backend that must reach the extension."""
    message_type = message.get('type')
    if message_type in FORWARD_TO_EXTENSION:
        return [message]
    log.debug('dropping unknown backend message type: %r', message_type)
    return []


def route_extension_message(message: dict[str, Any]) -> list[dict[str, Any]]:
    """Frames from the extension that must reach the backend."""
    message_type = message.get('type')
    if message_type in FORWARD_TO_BACKEND:
        return [message]
    log.debug('dropping unknown extension message type: %r', message_type)
    return []


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class BridgeConfig:
    ws_url: str
    token: str


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def load_dotenv_file(path: Path) -> dict[str, str]:
    """Minimal .env reader (key=value, # comments, optional quotes)."""
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding='utf-8')
    except OSError:
        return values
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, _, value = line.partition('=')
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def resolve_config(
    env: dict[str, str] | None = None,
    dotenv_path: Path | None = None,
) -> BridgeConfig:
    """Build the bridge config from env > .env > defaults; loopback enforced."""
    environ = dict(os.environ if env is None else env)
    file_values = load_dotenv_file(dotenv_path or (repo_root() / '.env'))

    def pick(name: str, default: str | None = None) -> str | None:
        return environ.get(name) or file_values.get(name) or default

    token = pick('AETHER_API_TOKEN')
    if not token or token.startswith('replace_') or len(token) < 32:
        raise ConfigError(
            'AETHER_API_TOKEN is missing or a placeholder; set a random token of at '
            'least 32 characters in .env (see .env comments for generation help)'
        )
    port = pick('PORT', '8000') or '8000'
    if not port.isdigit() or not 1 <= int(port) <= 65535:
        raise ConfigError(f'PORT must be 1-65535, got {port!r}')
    ws_url = environ.get('AETHER_BRIDGE_URL') or f'ws://127.0.0.1:{port}/api/chrome/bridge'
    allowed_prefixes = ('ws://127.0.0.1:', 'ws://localhost:', 'ws://[::1]:')
    if not ws_url.startswith(allowed_prefixes):
        raise ConfigError(
            f'bridge URL must be loopback (127.0.0.1/localhost), got {ws_url.split("?", 1)[0]!r}'
        )
    return BridgeConfig(ws_url=ws_url, token=token)


# --------------------------------------------------------------------------
# Logging (stderr + rotating file; NEVER stdout)
# --------------------------------------------------------------------------

def setup_logging(verbose: bool = False) -> None:
    logger = logging.getLogger('aether.native_host')
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    if logger.handlers:
        return
    formatter = logging.Formatter('%(asctime)s %(levelname)s %(name)s: %(message)s')
    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setFormatter(formatter)
    logger.addHandler(stderr_handler)
    try:
        log_dir = Path.home() / '.aether' / 'logs'
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            log_dir / 'native-host.log', maxBytes=512_000, backupCount=1, encoding='utf-8'
        )
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    except OSError:
        logger.warning('file logging unavailable; stderr only')


# --------------------------------------------------------------------------
# Main bridge loop
# --------------------------------------------------------------------------

def _put_bounded(queue_: asyncio.Queue, item: Any) -> None:
    try:
        queue_.put_nowait(item)
    except asyncio.QueueFull:
        log.warning('queue full (max %s); dropping message', queue_.maxsize)


async def run(config: BridgeConfig, stdin_stream: Any, stdout_stream: Any) -> int:
    """Bridge stdio <-> backend WebSocket until stdin closes (Chrome gone)."""
    loop = asyncio.get_running_loop()
    to_ws: asyncio.Queue = asyncio.Queue(maxsize=WS_QUEUE_MAX)          # extension -> backend
    to_stdout: asyncio.Queue = asyncio.Queue(maxsize=STDOUT_QUEUE_MAX)  # backend -> extension
    stdin_closed = asyncio.Event()
    stdout_lock = threading.Lock()

    def stdin_worker() -> None:
        """Blocking stdin reader; runs in a daemon thread."""
        try:
            while True:
                message = read_frame(stdin_stream)
                if message is None:
                    break
                if message.get('type') in LOCAL_HOST_MESSAGES:
                    # Extension heartbeat: answer here, no backend round trip.
                    loop.call_soon_threadsafe(_put_bounded, to_stdout, {'type': 'pong'})
                    continue
                loop.call_soon_threadsafe(_put_bounded, to_ws, message)
        except ProtocolError as exc:
            log.warning('protocol error on stdin: %s', exc)
        except (OSError, ValueError) as exc:
            log.info('stdin read stopped: %s', exc)
        finally:
            log.info('stdin closed; shutting down')
            loop.call_soon_threadsafe(stdin_closed.set)

    threading.Thread(target=stdin_worker, name='native-stdin', daemon=True).start()

    async def stdout_writer() -> None:
        while True:
            message = await to_stdout.get()
            if message is EOF:
                return
            try:
                await loop.run_in_executor(None, write_frame, stdout_stream, message, stdout_lock)
            except (OSError, ValueError) as exc:
                log.warning('stdout write failed: %s', exc)
                return

    writer_task = asyncio.create_task(stdout_writer(), name='native-stdout')

    backoff = RECONNECT_MIN_S
    while not stdin_closed.is_set():
        try:
            async with websockets.connect(
                config.ws_url,
                additional_headers={'Authorization': f'Bearer {config.token}'},
                open_timeout=5,
                ping_interval=20,
                ping_timeout=20,
                max_size=2_000_000,
            ) as ws:
                log.info('bridge connected to backend at %s', config.ws_url)
                backoff = RECONNECT_MIN_S
                await ws.send(json.dumps({
                    'type': 'hello',
                    'protocol': PROTOCOL_VERSION,
                    'host_version': f'{HOST_NAME}/{HOST_VERSION}',
                }, separators=(',', ':')))

                recv_task: asyncio.Task | None = asyncio.create_task(ws.recv())
                get_task: asyncio.Task | None = None
                try:
                    while not stdin_closed.is_set():
                        if get_task is None:
                            get_task = asyncio.create_task(to_ws.get())
                        close_task = asyncio.create_task(stdin_closed.wait())
                        done, _ = await asyncio.wait(
                            {task for task in (recv_task, get_task, close_task) if task},
                            return_when=asyncio.FIRST_COMPLETED,
                            timeout=0.5,
                        )
                        close_task.cancel()
                        if close_task in done:
                            break

                        if get_task in done:
                            message = get_task.result()
                            get_task = None
                            for frame in route_extension_message(message):
                                await ws.send(json.dumps(frame, separators=(',', ':')))

                        if recv_task in done:
                            raw = recv_task.result()  # raises ConnectionClosed on drop
                            recv_task = asyncio.create_task(ws.recv())
                            try:
                                message = json.loads(raw)
                            except (TypeError, json.JSONDecodeError):
                                log.warning('dropping non-JSON backend frame (%s bytes)', len(raw or b''))
                                continue
                            if isinstance(message, dict):
                                for frame in route_backend_message(message):
                                    _put_bounded(to_stdout, frame)
                finally:
                    for task in (recv_task, get_task):
                        if task is not None and not task.done():
                            task.cancel()
                    log.info('backend bridge disconnected')
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # connection refused, auth failure, protocol drop
            log.warning('bridge connection failed (%s); retrying in %.1fs', exc, backoff)
            try:
                await asyncio.wait_for(stdin_closed.wait(), timeout=backoff)
            except TimeoutError:
                pass
            backoff = min(backoff * 2, RECONNECT_MAX_S)

    # Graceful shutdown: flush anything still queued to the extension, then stop.
    deadline = time.monotonic() + 0.75
    while time.monotonic() < deadline and not to_stdout.empty():
        try:
            message = await asyncio.wait_for(
                to_stdout.get(), timeout=max(0.05, deadline - time.monotonic())
            )
        except TimeoutError:
            break
        if message is EOF:
            break
        try:
            await loop.run_in_executor(None, write_frame, stdout_stream, message, stdout_lock)
        except (OSError, ValueError):
            break
    _put_bounded(to_stdout, EOF)
    try:
        await asyncio.wait_for(writer_task, timeout=2)
    except TimeoutError:
        writer_task.cancel()
    log.info('host exited cleanly')
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog='aether-native-host',
        description='AETHER Chrome native messaging host (stdio <-> backend bridge)',
    )
    parser.add_argument(
        '--check', action='store_true',
        help='validate configuration and exit (writes JSON to stdout; not used by Chrome)',
    )
    parser.add_argument('-v', '--verbose', action='store_true', help='debug logging')
    args = parser.parse_args(argv)

    setup_logging(args.verbose)
    try:
        config = resolve_config()
    except ConfigError as exc:
        log.error('configuration error: %s', exc)
        return 2

    if args.check:
        # Only ever run manually - Chrome never passes arguments.
        print(json.dumps({'ok': True, 'ws_url': config.ws_url, 'host_version': HOST_VERSION}))
        return 0

    try:
        return asyncio.run(run(config, sys.stdin.buffer, sys.stdout.buffer))
    except KeyboardInterrupt:
        return 0
    except Exception:
        log.exception('unexpected host failure')
        return 3


if __name__ == '__main__':
    sys.exit(main())
