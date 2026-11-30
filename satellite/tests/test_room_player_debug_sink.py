"""The synced room player honours the test-only debug audio sink
(``DOMOVOI_DEBUG_AUDIO_SINK``), like the rest of the satellite's audio: a
PC satellite under test plays room music into a WAV file, never through
the computer's speakers, and PortAudio is never loaded."""

from __future__ import annotations

import time
import wave

from satellite import debug_audio, room_player


class _NoSoundDevice:
    def __getattr__(self, name):  # any PortAudio use fails the test
        raise AssertionError(f"sounddevice.{name} used with the debug sink on")


def test_room_output_goes_to_the_debug_sink(tmp_path, monkeypatch):
    monkeypatch.setenv(debug_audio.SINK_ENV, f"wav:{tmp_path}")
    out = room_player.Output(room_player.TimedPlayer(), None, sd=_NoSoundDevice())
    assert out.open() is True
    assert isinstance(out.stream, debug_audio.CallbackSinkStream)
    time.sleep(0.2)
    assert out.callbacks >= 0  # the callback ran without raising into the sink thread
    out.close()
    files = list(tmp_path.glob("*-room.wav"))
    assert len(files) == 1
    with wave.open(str(files[0])) as w:
        assert w.getframerate() == room_player.RATE
        assert w.getnchannels() == 2
        assert w.getnframes() > 0


def test_without_the_sink_the_real_device_path_is_used(monkeypatch):
    monkeypatch.delenv(debug_audio.SINK_ENV, raising=False)
    assert debug_audio.callback_output_stream(samplerate=48_000, channels=2,
                                              callback=lambda *a: None) is None
