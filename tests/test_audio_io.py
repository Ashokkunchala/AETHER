"""AudioIO device helpers: the voice path must start without AttributeError.

Regression for the Windows status screen reporting
`'AudioIO' object has no attribute '_device_name'` (VOICE ERR).

Runs with the real sounddevice when PortAudio is available (CI), otherwise
injects a stand-in module so the logic is still exercised (bare sandboxes).
"""

import sys
import types

import pytest

try:  # pragma: no cover - environment-dependent
    import sounddevice as sd  # noqa: F401
except Exception:  # noqa: BLE001 - no PortAudio in bare sandboxes
    sd = types.ModuleType("sounddevice")

    def _unconfigured(*args, **kwargs):
        raise OSError("no PortAudio in this environment")

    sd.InputStream = _unconfigured
    sd.OutputStream = _unconfigured
    sd.query_devices = _unconfigured
    sd.play = _unconfigured
    sd.wait = _unconfigured
    sd.default = types.SimpleNamespace(device=None)
    sys.modules["sounddevice"] = sd

from aether.core.audio import audio_io  # noqa: E402
from aether.core.audio.audio_io import AudioIO  # noqa: E402


class _FakeStream:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.started = False

    def start(self):
        self.started = True

    def stop(self):
        pass

    def close(self):
        pass


_FAKE_DEVICES = [
    {"name": "USB Microphone", "max_input_channels": 2, "max_output_channels": 0},
    {"name": "Speakers", "max_input_channels": 0, "max_output_channels": 2},
]


def _fake_query(device=None):
    if device is None:
        return _FAKE_DEVICES
    return _FAKE_DEVICES[device]


@pytest.fixture
def patched_sd(monkeypatch):
    monkeypatch.setattr(audio_io.sd, "InputStream", _FakeStream)
    monkeypatch.setattr(audio_io.sd, "query_devices", _fake_query)
    return audio_io.sd


def test_start_input_success_names_device(patched_sd):
    audio = AudioIO(input_device=0)
    audio.start_input()
    assert audio.is_recording
    audio.stop_input()
    assert not audio.is_recording


def test_start_input_failure_lists_devices(patched_sd):
    def _boom(**kwargs):
        raise OSError("PortAudio: invalid device")

    patched_sd.InputStream = _boom
    audio = AudioIO(input_device=99)
    with pytest.raises(RuntimeError) as err:
        audio.start_input()
    assert "microphone unavailable" in str(err.value)
    assert "USB Microphone" in str(err.value)


def test_device_name_helpers(patched_sd):
    audio = AudioIO()
    assert audio._device_name(None) is None
    assert audio._device_name(0) == "USB Microphone"
    assert "0: USB Microphone" in audio._input_device_names()
    assert "Speakers" not in audio._input_device_names()


def test_helpers_survive_query_failures(patched_sd):
    def _boom(device=None):
        raise OSError("no audio host")

    patched_sd.query_devices = _boom
    audio = AudioIO()
    assert audio._device_name(3) == "3"
    assert audio._input_device_names().startswith("unknown")
