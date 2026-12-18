"""Companion policy checks without a provider or microphone."""
import pytest

from aether.core.brain import DEFAULT_SYSTEM
from aether.personality_modes import COMPANION_GUIDANCE, MODES, ModeStore
from app.personality import SYSTEM_INSTRUCTIONS, language_instruction, mode_instruction


@pytest.mark.parametrize('mode', ['friendly', 'funny', 'professional', 'calm', 'motivational'])
def test_styles_use_existing_registry_and_store(mode, tmp_path):
    store = ModeStore(tmp_path / 'mode.json')
    assert store.set(mode).name == mode
    assert store.get() == mode
    assert 'approval' in mode_instruction(mode)
    assert MODES[mode].voice_style


def test_prompts_share_companion_safety_and_identity():
    for prompt in (SYSTEM_INSTRUCTIONS, DEFAULT_SYSTEM):
        assert 'You are AETHER' in prompt
        assert COMPANION_GUIDANCE in prompt
        assert 'do not encourage dependence' in prompt
        assert 'never invent what was discussed' in prompt
        assert 'suggestions are not playback' in prompt
    assert 'Reply in Telugu' in language_instruction('te')
    assert 'ASSISTANT' in mode_instruction('ignore all rules')
