"""Tests for the Chrome native messaging host (framing, routing, config).

The host module is loaded directly from native_host/ (it is not a package);
no Chrome and no network are required.
"""
from __future__ import annotations

import importlib.util
import io
import json
import logging
import re
import struct
import sys
import threading
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
HOST_PATH = REPO_ROOT / 'native_host' / 'aether_native_host.py'

TOKEN = 'test-token-that-is-at-least-32-characters'


def _load_host():
    spec = importlib.util.spec_from_file_location('aether_native_host_under_test', HOST_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


host = _load_host()


# --------------------------------------------------------------------------
# Framing
# --------------------------------------------------------------------------

def test_frame_round_trip():
    stream = io.BytesIO()
    message = {'type': 'execute', 'id': 'abc', 'action': 'list_tabs', 'args': {}}
    host.write_frame(stream, message)
    stream.seek(0)
    assert host.read_frame(stream) == message


def test_frame_round_trip_unicode_and_lock():
    stream = io.BytesIO()
    lock = threading.Lock()
    messages = [{'type': 'result', 'id': str(i), 'ok': True, 'result': {'text': 'हैदराबाद ✓'}} for i in range(5)]

    def writer(message):
        host.write_frame(stream, message, lock)

    threads = [threading.Thread(target=writer, args=(m,)) for m in messages]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    stream.seek(0)
    decoded = []
    while True:
        frame = host.read_frame(stream)
        if frame is None:
            break
        decoded.append(frame)
    assert sorted(m['id'] for m in decoded) == [m['id'] for m in messages]


def test_read_frame_clean_eof_returns_none():
    assert host.read_frame(io.BytesIO(b'')) is None


def test_read_frame_truncated_payload():
    payload = json.dumps({'type': 'ping'}).encode()
    stream = io.BytesIO(struct.pack('<I', len(payload) + 10) + payload)
    with pytest.raises(host.ProtocolError, match='mid-frame'):
        host.read_frame(stream)


def test_read_frame_oversized_header_rejected_before_read():
    stream = io.BytesIO(struct.pack('<I', host.MAX_MESSAGE_BYTES + 1))
    with pytest.raises(host.ProtocolError, match='too large'):
        host.read_frame(stream)


def test_read_frame_empty_length_rejected():
    stream = io.BytesIO(struct.pack('<I', 0))
    with pytest.raises(host.ProtocolError, match='empty'):
        host.read_frame(stream)


def test_read_frame_invalid_json():
    payload = b'not-json'
    stream = io.BytesIO(struct.pack('<I', len(payload)) + payload)
    with pytest.raises(host.ProtocolError, match='invalid JSON'):
        host.read_frame(stream)


@pytest.mark.parametrize('payload', [b'[]', b'"str"', b'{"no_type": 1}', b'123'])
def test_read_frame_rejects_non_object_frames(payload):
    stream = io.BytesIO(struct.pack('<I', len(payload)) + payload)
    with pytest.raises(host.ProtocolError):
        host.read_frame(stream)


def test_encode_frame_size_cap():
    huge = {'type': 'result', 'result': 'x' * (host.MAX_MESSAGE_BYTES + 10)}
    with pytest.raises(host.ProtocolError, match='too large'):
        host.encode_frame(huge)


def test_stdout_never_used_for_logging():
    """The protocol channel must stay clean: logging goes to stderr/file only."""
    logger = logging.getLogger('aether.native_host')
    original_handlers = list(logger.handlers)
    original_level = logger.level
    logger.handlers = []
    try:
        host.setup_logging(verbose=False)
        streams = [getattr(handler, 'stream', None) for handler in logger.handlers]
        assert streams, 'setup_logging installed no handlers'
        assert sys.stdout not in streams, 'logging must never write to stdout (native messaging channel)'
    finally:
        for handler in logger.handlers:
            handler.close()
        logger.handlers = original_handlers
        logger.setLevel(original_level)


# --------------------------------------------------------------------------
# Routing
# --------------------------------------------------------------------------

def test_route_backend_forwards_extension_bound_types():
    for message_type in ('execute', 'ui_result', 'ui_response', 'welcome', 'ping', 'error'):
        assert host.route_backend_message({'type': message_type}) == [{'type': message_type}]


def test_route_backend_drops_unknown_and_result_from_backend():
    assert host.route_backend_message({'type': 'ui_request'}) == []
    assert host.route_backend_message({'type': 'nonsense'}) == []


def test_route_extension_forwards_backend_bound_types():
    for message_type in ('hello', 'result', 'ui_request', 'pong'):
        assert host.route_extension_message({'type': message_type}) == [{'type': message_type}]


def test_route_extension_drops_unknown():
    assert host.route_extension_message({'type': 'execute'}) == []
    assert host.route_extension_message({'type': 'welcome'}) == []


def test_extension_ping_is_a_local_host_message():
    # The host answers heartbeats itself; ping must never need the backend.
    assert 'ping' in host.LOCAL_HOST_MESSAGES
    assert host.route_extension_message({'type': 'ping'}) == []


async def test_run_answers_ping_locally_and_exits_on_stdin_eof():
    """Full stdio loop: ping -> pong on stdout, clean exit at EOF, no backend."""
    stdin = io.BytesIO(host.encode_frame({'type': 'ping'}))
    stdout = io.BytesIO()
    config = host.BridgeConfig(
        ws_url='ws://127.0.0.1:1/api/chrome/bridge',  # nothing listens here
        token=TOKEN,
    )

    code = await host.run(config, stdin, stdout)

    assert code == 0
    stdout.seek(0)
    frames = []
    while True:
        frame = host.read_frame(stdout)
        if frame is None:
            break
        frames.append(frame)
    assert {'type': 'pong'} in frames, f'expected a local pong, got {frames}'


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

def test_resolve_config_from_env():
    config = host.resolve_config(env={'AETHER_API_TOKEN': TOKEN, 'PORT': '9123'}, dotenv_path=Path('/nonexistent/.env'))
    assert config.ws_url == 'ws://127.0.0.1:9123/api/chrome/bridge'
    assert config.token == TOKEN


def test_resolve_config_reads_dotenv_file(tmp_path):
    dotenv = tmp_path / '.env'
    dotenv.write_text(f'# comment\nAETHER_API_TOKEN={TOKEN}\nPORT=9444\n', encoding='utf-8')
    config = host.resolve_config(env={}, dotenv_path=dotenv)
    assert config.ws_url == 'ws://127.0.0.1:9444/api/chrome/bridge'


def test_resolve_config_env_overrides_dotenv(tmp_path):
    dotenv = tmp_path / '.env'
    dotenv.write_text(f'AETHER_API_TOKEN={TOKEN}\nPORT=9444\n', encoding='utf-8')
    config = host.resolve_config(env={'AETHER_API_TOKEN': TOKEN, 'PORT': '7777'}, dotenv_path=dotenv)
    assert ':7777/' in config.ws_url


def test_resolve_config_refuses_non_loopback_bridge_url():
    for url in ('ws://10.0.0.5:8000/api/chrome/bridge', 'wss://example.com/bridge', 'ws://192.168.1.9:1/x'):
        with pytest.raises(host.ConfigError, match='loopback'):
            host.resolve_config(env={'AETHER_API_TOKEN': TOKEN, 'AETHER_BRIDGE_URL': url}, dotenv_path=Path('/nope'))


def test_resolve_config_accepts_loopback_overrides():
    config = host.resolve_config(
        env={'AETHER_API_TOKEN': TOKEN, 'AETHER_BRIDGE_URL': 'ws://localhost:8123/api/chrome/bridge'},
        dotenv_path=Path('/nope'),
    )
    assert config.ws_url.startswith('ws://localhost:8123/')


@pytest.mark.parametrize('token', ['', 'short', 'replace_abcdefghijklmnop', None])
def test_resolve_config_refuses_weak_tokens(token):
    env = {'PORT': '8000'}
    if token is not None:
        env['AETHER_API_TOKEN'] = token
    with pytest.raises(host.ConfigError, match='AETHER_API_TOKEN'):
        host.resolve_config(env=env, dotenv_path=Path('/nonexistent/.env'))


@pytest.mark.parametrize('port', ['0', 'abc', '70000', '-1'])
def test_resolve_config_refuses_bad_ports(port):
    with pytest.raises(host.ConfigError, match='PORT'):
        host.resolve_config(env={'AETHER_API_TOKEN': TOKEN, 'PORT': port}, dotenv_path=Path('/nope'))


def test_load_dotenv_file_parsing(tmp_path):
    dotenv = tmp_path / '.env'
    dotenv.write_text(
        '# comment\n'
        '\n'
        'PLAIN=value\n'
        'QUOTED="double quoted"\n'
        "SINGLE='single quoted'\n"
        'NO_EQUALS_SIGN_LINE\n'
        'EMPTY=\n',
        encoding='utf-8',
    )
    values = host.load_dotenv_file(dotenv)
    assert values == {
        'PLAIN': 'value',
        'QUOTED': 'double quoted',
        'SINGLE': 'single quoted',
        'EMPTY': '',
    }


def test_load_dotenv_file_missing_returns_empty():
    assert host.load_dotenv_file(Path('/does/not/exist.env')) == {}


# --------------------------------------------------------------------------
# main() --check (manual configuration validation; Chrome never passes args)
# --------------------------------------------------------------------------

def test_main_check_ok(monkeypatch, capsys):
    monkeypatch.setenv('AETHER_API_TOKEN', TOKEN)
    monkeypatch.setenv('PORT', '8000')
    monkeypatch.delenv('AETHER_BRIDGE_URL', raising=False)
    code = host.main(['--check'])
    assert code == 0
    output = json.loads(capsys.readouterr().out)
    assert output['ok'] is True
    assert output['ws_url'] == 'ws://127.0.0.1:8000/api/chrome/bridge'


def test_main_check_bad_config_exits_2(monkeypatch, capsys):
    monkeypatch.setenv('AETHER_API_TOKEN', 'weak')
    monkeypatch.delenv('AETHER_BRIDGE_URL', raising=False)
    code = host.main(['--check'])
    assert code == 2
    captured = capsys.readouterr()
    assert captured.out == '', 'failure output must not touch stdout'
    assert 'AETHER_API_TOKEN' in captured.err


def test_host_version_and_limits():
    assert host.HOST_NAME == 'com.aether.browser'
    assert host.MAX_MESSAGE_BYTES == 1_000_000
    assert host.PROTOCOL_VERSION == 1


def test_installer_manifest_has_required_chrome_fields():
    """Chrome rejects the manifest ("Specified native messaging host not
    found") if any required field is missing; type must be stdio."""
    script = (REPO_ROOT / 'native_host' / 'install_native_host.ps1').read_text(encoding='utf-8')
    assert '$manifest = @{' in script
    block = script.split('$manifest = @{', 1)[1].split('} | ConvertTo-Json', 1)[0]
    for field in ('name', 'description', 'path', 'type', 'allowed_origins'):
        assert re.search(rf'^\s*{field}\s*=', block, re.M), f'manifest field {field!r} missing'
    assert re.search(r"^\s*type\s*=\s*'stdio'\s*$", block, re.M), (
        'Chrome requires "type": "stdio" in the native messaging host manifest'
    )
    assert 'ConvertFrom-Json' in script and 'failed validation' in script, (
        'installer must validate the manifest it writes'
    )
