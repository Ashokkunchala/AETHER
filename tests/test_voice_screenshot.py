from __future__ import annotations

import pathlib
import time

import pytest

from aether.core.agent import voice_tools


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(pathlib.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("AETHER_SECURITY_DB", str(tmp_path / "security.db"))
    (tmp_path / "Desktop").mkdir()
    voice_tools._SHOT_TOKENS.clear()
    return tmp_path


def _fake_capture(calls):
    def capture(scope, path, *args, **kwargs):
        calls.append((scope, path))
        return {"success": True, "path": path}

    return capture


def test_preview_requires_confirmation_and_captures_nothing(home, monkeypatch):
    calls = []
    monkeypatch.setattr(
        "aether.control.screenshot_request.capture_requested_screenshot", _fake_capture(calls)
    )
    out = voice_tools._screenshot(None, {})
    assert out["success"] and out["needs_confirmation"]
    assert out["scope"] == "full_screen"
    assert out["path"].startswith(str(home / "Desktop"))
    assert out["confirmation_token"]
    assert calls == []
    assert not pathlib.Path(out["path"]).exists()


def test_valid_token_captures_once(home, monkeypatch):
    calls = []
    monkeypatch.setattr(
        "aether.control.screenshot_request.capture_requested_screenshot", _fake_capture(calls)
    )
    pre = voice_tools._screenshot(None, {})
    out = voice_tools._screenshot(None, {"confirmation_token": pre["confirmation_token"]})
    assert out["success"] and out["path"] == pre["path"]
    assert calls == [("full_screen", pre["path"])]
    assert voice_tools._screenshot(None, {"confirmation_token": pre["confirmation_token"]})["success"] is False


def test_wrong_token_is_refused(home, monkeypatch):
    monkeypatch.setattr(
        "aether.control.screenshot_request.capture_requested_screenshot",
        lambda *args, **kwargs: pytest.fail("capture must not run"),
    )
    voice_tools._screenshot(None, {})
    assert voice_tools._screenshot(None, {"confirmation_token": "nope"})["success"] is False


def test_expired_token_is_refused(home, monkeypatch):
    pre = voice_tools._screenshot(None, {})
    real = time.monotonic()
    monkeypatch.setattr(
        voice_tools.time, "monotonic", lambda: real + voice_tools.SHOT_TOKEN_TTL + 1
    )
    assert voice_tools._screenshot(None, {"confirmation_token": pre["confirmation_token"]})["success"] is False


def test_emergency_stop_blocks_capture(home):
    from aether.security import SecurityStore

    SecurityStore().set_stop(True)
    pre = voice_tools._screenshot(None, {})
    out = voice_tools._screenshot(None, {"confirmation_token": pre["confirmation_token"]})
    assert out["success"] is False and "Emergency stop" in out["error"]


def test_voice_tool_descriptions_point_email_and_screenshot_at_the_right_flows():
    decls = {tool["name"]: tool for tool in voice_tools.TOOL_DECLARATIONS}
    assert "mail.google.com" in decls["browser_action"]["description"]
    assert "open_app" in decls["browser_action"]["description"]
    assert "browser_action" in decls["open_app"]["description"]
    assert "browser_action" in decls["list_emails"]["description"]
    assert "confirmation_token" in decls["take_screenshot"]["description"]
    assert "local" in decls["take_screenshot"]["description"].lower()
