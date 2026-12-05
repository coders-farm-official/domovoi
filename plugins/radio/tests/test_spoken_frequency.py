"""RAD-13 (F-V018): "tune the radio to ninety point five" was answered "I
don't have an FM station called the radio to ninety point five." The
radio lead-in is not the station's name, and a frequency said in words is
tuned as a frequency. No DB."""

from __future__ import annotations

import pytest

from domovoi.models import Context

from domovoi_plugin_radio.handlers.radio import (
    _STREAM_RE,
    _TUNE_RE,
    RadioHandler,
    spoken_fm_frequency,
)


@pytest.mark.parametrize("said, mhz", [
    ("ninety point five", 90.5),
    ("ninety five point one", 95.1),
    ("ninety-five point one", 95.1),
    ("one oh one point one", 101.1),
    ("one zero one point one", 101.1),
    ("one o one point one", 101.1),
    ("a hundred and one point one", 101.1),
    ("one hundred point three", 100.3),
    ("eighty seven point nine", 87.9),
    ("one oh seven point nine fm", 107.9),
    ("ninety point oh", 90.0),
    ("ninety point 5", 90.5),
    ("90.5", 90.5),
    ("90.5 fm", 90.5),
    ("101.1 megahertz", 101.1),
    ("one oh one fm", 101.0),
    ("ninety five f m", 95.0),
    ("to ninety point five", 90.5),
])
def test_a_spoken_frequency_is_read(said, mhz) -> None:
    assert spoken_fm_frequency(said) == mhz


@pytest.mark.parametrize("said", [
    "kexp", "hot 97", "ninety", "the river", "radio paradise", "97", "",
    "seventy point one",            # below the FM band
    "one oh nine point one",        # above it
    "ninety point five five",       # one tenth only
    "ninety point five point one",
    "one hundred and eight",        # a whole number needs "fm"
])
def test_anything_else_is_not_a_frequency(said) -> None:
    assert spoken_fm_frequency(said) is None


class _Recorder(RadioHandler):
    def __init__(self) -> None:  # no SDK needed: both lookups are stubbed
        self.calls: list[tuple] = []

    async def _stream_by_frequency(self, freq, ctx, session):
        self.calls.append(("freq", freq))
        return "freq"

    async def _stream_by_name(self, query, ctx, session, **kw):
        self.calls.append(("name", query))
        return "name"

    def _reply(self, ctx, text_):
        self.calls.append(("reply", text_))
        return text_


CTX = Context(room_id="kitchen", online=True)


@pytest.mark.parametrize("said, call", [
    ("tune the radio to ninety point five", ("freq", 90.5)),
    ("tune to ninety five point one", ("freq", 95.1)),
    ("tune in to one oh one point one", ("freq", 101.1)),
    ("tune the radio to kexp", ("name", "kexp")),
    ("tune my radio to the river", ("name", "the river")),
    ("tune radio to wkar", ("name", "wkar")),
    ("tune to radio paradise", ("name", "radio paradise")),
    ("tune to kexp", ("name", "kexp")),
    ("tune the radio", ("reply", "Which station?")),
])
async def test_tune_reads_the_radio_lead_in_and_frequencies(said, call) -> None:
    h = _Recorder()
    await h._tune_from_match(_TUNE_RE.match(said), CTX, None)
    assert h.calls == [call]


async def test_stream_and_the_tool_take_a_spoken_frequency_too() -> None:
    h = _Recorder()
    await h._stream_from_match(_STREAM_RE.match("stream ninety point five"), CTX, None)
    await h.execute_from_tool({"action": "play", "query": "one oh one point one"}, CTX, None)
    await h.execute_from_tool({"action": "play", "query": "kexp"}, CTX, None)
    assert h.calls == [("freq", 90.5), ("freq", 101.1), ("name", "kexp")]
