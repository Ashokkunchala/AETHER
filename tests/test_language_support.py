"""Telugu/English-only language policy across every request path.

AETHER supports exactly ``auto``, ``en`` and ``te``. These tests pin the
normalizer, the prompt overlay, the pydantic chat schema and the HTTP
endpoint so a third language can never slip in.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.main import app
from app.personality import (
    SUPPORTED_LANGUAGES,
    UnsupportedLanguageError,
    language_instruction,
    normalize_language,
)
from app.schemas import ChatRequest

TOKEN = "test-token-that-is-at-least-32-characters"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def test_supported_languages_are_exactly_telugu_english_auto():
    assert SUPPORTED_LANGUAGES == ("auto", "en", "te")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, "auto"),
        ("", "auto"),
        ("   ", "auto"),
        ("auto", "auto"),
        ("en", "en"),
        ("te", "te"),
        ("EN", "en"),
        ("TE", "te"),
        (" te-IN ", "te"),
        ("en-IN", "en"),
        ("te-in", "te"),
        ("English", "en"),
        ("Telugu", "te"),
    ],
)
def test_normalize_language_accepts_supported_values(raw, expected):
    assert normalize_language(raw) == expected


@pytest.mark.parametrize("raw", ["hi", "fr", "es", "ja", "zh-CN", "hindi", "de"])
def test_normalize_language_rejects_everything_else(raw):
    with pytest.raises(UnsupportedLanguageError):
        normalize_language(raw)


def test_language_instruction_covers_only_en_te_and_auto():
    assert language_instruction("en") == "Reply in English."
    assert "Telugu" in language_instruction("te")
    assert "code-switching" in language_instruction("auto")


def test_language_instruction_refuses_unsupported_language():
    with pytest.raises(UnsupportedLanguageError):
        language_instruction("fr")


def test_chat_request_schema_rejects_unsupported_language():
    assert ChatRequest(message="hello", language="te").language == "te"
    with pytest.raises(ValidationError):
        ChatRequest(message="hello", language="hi")


@pytest.mark.parametrize("language", ["hi", "fr", "ja"])
def test_chat_endpoint_rejects_unsupported_language(monkeypatch, language):
    monkeypatch.setenv("AETHER_API_TOKEN", TOKEN)
    with TestClient(app) as client:
        response = client.post(
            "/api/chat",
            headers=AUTH,
            json={"message": "hello", "language": language},
        )
    assert response.status_code == 422


@pytest.mark.parametrize("language", ["auto", "en", "te"])
def test_chat_endpoint_accepts_supported_language(monkeypatch, language):
    """Validation passes; the request fails later only for missing provider config."""
    monkeypatch.setenv("AETHER_API_TOKEN", TOKEN)
    with TestClient(app) as client:
        response = client.post(
            "/api/chat",
            headers=AUTH,
            json={"message": "hello", "language": language},
        )
    assert response.status_code != 422


# ---------------------------------------------------------------------------
# CLI (--language and the interactive /lang command)
# ---------------------------------------------------------------------------
def test_cli_language_option_value_rejects_third_language():
    from typer.testing import CliRunner

    from aether_cli import app

    result = CliRunner().invoke(app, ["ask", "--language", "hi", "hello"])
    assert result.exit_code == 2
    assert "Unsupported language" in result.output


def test_cli_chat_language_option_rejects_third_language():
    from typer.testing import CliRunner

    from aether_cli import app

    result = CliRunner().invoke(app, ["chat", "--language", "fr", "hello"])
    assert result.exit_code == 2
    assert "Unsupported language" in result.output


def test_cli_language_prompt_only_for_explicit_choice():
    import typer

    from aether_cli import _language_option_value, _language_prompt

    assert _language_prompt("auto") is None
    assert _language_prompt("te") == language_instruction("te")
    assert _language_prompt("en") == language_instruction("en")
    assert _language_option_value("TE-IN") == "te"
    with pytest.raises(typer.BadParameter):
        _language_option_value("ja")


class _RecordingConsole:
    def __init__(self):
        self.lines: list[str] = []

    def print(self, text):
        self.lines.append(str(text))


def test_cli_lang_command_switches_between_telugu_and_english():
    from aether_cli import _apply_lang_command

    console = _RecordingConsole()
    assert _apply_lang_command("/lang te", "auto", console) == "te"
    assert _apply_lang_command("/lang", "te", console) == "te"
    assert _apply_lang_command("/lang en", "te", console) == "en"
    # Unsupported languages are refused and the previous choice is kept.
    assert _apply_lang_command("/lang hi", "en", console) == "en"
    assert any("Unsupported language" in line for line in console.lines)


def test_cli_language_option_accepts_supported_values():
    from typer.testing import CliRunner

    from aether_cli import app

    for value in ("auto", "en", "te"):
        result = CliRunner().invoke(app, ["ask", "--language", value, "--help"])
        assert result.exit_code == 0, result.output


# ---------------------------------------------------------------------------
# Speech locales (dictation, TTS, wake word) - "auto" must not mean English-only
# ---------------------------------------------------------------------------
def test_contains_telugu_only_for_telugu_script():
    from app.personality import contains_telugu

    assert contains_telugu("hello హి")
    assert contains_telugu("హెలో")
    assert not contains_telugu("")
    assert not contains_telugu(None)
    assert not contains_telugu("plain english")
    # Devanagari and Tamil are other languages: they must not pass as Telugu.
    assert not contains_telugu("नमस्ते")
    assert not contains_telugu("வணக்கம்")


def test_speech_locale_is_fixed_for_explicit_languages():
    from app.personality import speech_locale

    assert speech_locale("en") == "en-IN"
    assert speech_locale("te") == "te-IN"
    # An explicit choice ignores any Telugu text in the sample.
    assert speech_locale("en", "హి") == "en-IN"
    assert speech_locale("te", "hello") == "te-IN"


def test_speech_locale_auto_follows_telugu_sample():
    from app.personality import speech_locale

    assert speech_locale("auto") == "en-IN"
    assert speech_locale("auto", "") == "en-IN"
    assert speech_locale("auto", "plain english") == "en-IN"
    assert speech_locale("auto", "ok హి") == "te-IN"


def test_alternate_speech_locale_swaps_between_the_two():
    from app.personality import alternate_speech_locale

    assert alternate_speech_locale("en-IN") == "te-IN"
    assert alternate_speech_locale("te-IN") == "en-IN"
    assert alternate_speech_locale("") == "en-IN"


def test_speech_language_code_is_iso639_1_and_absent_for_auto():
    from app.personality import speech_language_code

    assert speech_language_code("en") == "en"
    assert speech_language_code("te") == "te"
    assert speech_language_code("auto") is None
    with pytest.raises(UnsupportedLanguageError):
        speech_language_code("hi")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("hey aether", False),
        ("AETHER", False),
        ("ఏథర్", True),
        ("ఏ థర్", True),
        ("ఏథెర్", True),
        ("ఏదర్", True),
        # Ordinary Telugu words that merely start with ఏ must not wake AETHER.
        ("ఏదైనా", False),
        ("ఏర్పాటు", False),
        ("నమస్తే", False),
        ("hello world", False),
    ],
)
def test_telugu_wake_word_matches_only_the_aether_form(text, expected):
    from app.personality import TELUGU_WAKE_WORD

    assert bool(TELUGU_WAKE_WORD.search(text)) is expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("hey aether", True),
        ("AETHER", True),
        ("okay hey ether", True),
        ("ethernet cable", False),
        ("the ether is vast", False),
        ("aethernet", False),
        ("ఏథర్", False),
    ],
)
def test_latin_wake_word_matches_only_the_aether_form(text, expected):
    from app.personality import LATIN_WAKE_WORD

    assert bool(LATIN_WAKE_WORD.search(text)) is expected


# ---------------------------------------------------------------------------
# Browser UI: the language select, dictation locale and wake word
# ---------------------------------------------------------------------------
def test_browser_ui_uses_the_shared_language_policy():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "static" / "index.html").read_text(
        encoding="utf-8"
    )
    # The wake word must follow the Language select instead of a hardcoded en-IN.
    assert 'rec.lang="en-IN"' not in source
    assert "rec.lang=wakeLocale()" in source
    assert "function wakeLocale()" in source
    # Dictation and TTS must both resolve "auto" from Telugu script.
    assert "function speechLocale()" in source
    assert "function ttsLocale(text)" in source
    assert "u.lang=ttsLocale(text);" in source
    # Still only three languages in the picker.
    for code in ('value="auto"', 'value="en"', 'value="te"'):
        assert code in source
    assert 'value="hi"' not in source
    assert 'value="fr"' not in source


def test_note_dictation_offers_only_english_and_telugu():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    js = (root / "app" / "static" / "note-dictation.js").read_text(encoding="utf-8")
    html = (root / "app" / "static" / "life-manager.html").read_text(encoding="utf-8")
    assert "const DICTATION_LANGUAGES = ['en-IN', 'te-IN']" in js
    assert "hi-IN" not in html
    assert "en-US" not in html


# ---------------------------------------------------------------------------
# Web fetch content negotiation
# ---------------------------------------------------------------------------
def test_web_fetch_accept_language_is_english_first():
    from aether.tools.net.web_tools import ACCEPT_LANGUAGE

    assert ACCEPT_LANGUAGE == "en-IN,en;q=0.9,te-IN;q=0.8"
    assert ACCEPT_LANGUAGE.split(",")[0] == "en-IN"


# ---------------------------------------------------------------------------
# Gemini Live speech synthesis language, with a degrade path
# ---------------------------------------------------------------------------
def test_speech_config_carries_language_code_only_for_explicit_choice():
    from app.live_voice import _speech_config

    assert "language_code" not in _speech_config("Charon", "auto")
    assert _speech_config("Charon", "en")["language_code"] == "en"
    assert _speech_config("Charon", "te")["language_code"] == "te"


def test_live_connect_config_parses_the_language_code():
    from google.genai import types

    from app.live_voice import _speech_config

    config = types.LiveConnectConfig(
        response_modalities=["AUDIO"], speech_config=_speech_config("Charon", "te")
    )
    assert config.speech_config is not None
    assert config.speech_config.language_code == "te"


class _FakeLiveCM:
    def __init__(self, accept_language_code: bool) -> None:
        self.accept_language_code = accept_language_code
        self.closed = False

    async def __aenter__(self):
        if not self.accept_language_code:
            raise ValueError("400 INVALID_ARGUMENT: unsupported language_code")
        return "SESSION"

    async def __aexit__(self, *exc_info):
        self.closed = True
        return False


class _FakeLive:
    def __init__(self) -> None:
        self.configs: list[dict] = []

    def connect(self, model: str, config: dict):
        has_code = "language_code" in (config.get("speech_config") or {})
        self.configs.append(config)
        return _FakeLiveCM(not has_code)


def _fake_client() -> object:
    client = type("Client", (), {})()
    client.aio = type("Aio", (), {})()
    client.aio.live = _FakeLive()
    return client


def test_open_live_session_degrades_when_language_code_is_rejected():
    import asyncio

    from app.live_voice import _open_live_session, _speech_config

    client = _fake_client()
    config = {"speech_config": _speech_config("Charon", "te")}
    session_cm = asyncio.run(_open_live_session(client, "model", config))

    assert len(client.aio.live.configs) == 2
    assert "language_code" in client.aio.live.configs[0]["speech_config"]
    assert "language_code" not in client.aio.live.configs[1]["speech_config"]

    async def enter():
        async with session_cm as session:
            return session

    assert asyncio.run(enter()) == "SESSION"


def test_open_live_session_single_attempt_for_auto_language():
    import asyncio

    from app.live_voice import _open_live_session, _speech_config

    client = _fake_client()
    config = {"speech_config": _speech_config("Charon", "auto")}
    asyncio.run(_open_live_session(client, "model", config))
    assert len(client.aio.live.configs) == 1

