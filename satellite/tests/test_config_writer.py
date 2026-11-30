"""Comment-preserving TOML merge used when the dashboard pushes config
edits to a satellite."""

from __future__ import annotations

import tomllib

import pytest

from satellite.config_writer import apply_changes

_SRC = """\
[wake]
# Detection threshold (0-1). Lower = more sensitive.
threshold = 0.5

[barge_in]
enabled = true
# require_wake_word = false
min_speech_ms = 250
"""


def test_replaces_in_place_and_preserves_comments() -> None:
    out = apply_changes(_SRC, {"wake.threshold": 0.7})
    assert "threshold = 0.7" in out
    assert "Lower = more sensitive" in out          # comment kept
    assert tomllib.loads(out)["wake"]["threshold"] == 0.7


def test_uncomments_a_commented_key() -> None:
    out = apply_changes(_SRC, {"barge_in.require_wake_word": True})
    assert tomllib.loads(out)["barge_in"]["require_wake_word"] is True
    # The other keys in the section are untouched.
    assert tomllib.loads(out)["barge_in"]["min_speech_ms"] == 250


def test_adds_missing_section_and_key() -> None:
    out = apply_changes(_SRC, {"leds.brightness": 200})
    d = tomllib.loads(out)
    assert d["leds"]["brightness"] == 200
    assert d["wake"]["threshold"] == 0.5            # untouched


def test_adds_missing_key_to_existing_section() -> None:
    out = apply_changes(_SRC, {"wake.wake_word": "hey_domovoi"})
    assert tomllib.loads(out)["wake"]["wake_word"] == "hey_domovoi"


def test_value_types_round_trip() -> None:
    out = apply_changes(
        _SRC,
        {
            "barge_in.enabled": False,
            "wake.threshold": 0.65,
            "barge_in.min_speech_ms": 500,
            "audio.input_device": "reSpeaker XVF3800",
        },
    )
    d = tomllib.loads(out)
    assert d["barge_in"]["enabled"] is False
    assert d["wake"]["threshold"] == 0.65
    assert d["barge_in"]["min_speech_ms"] == 500
    assert d["audio"]["input_device"] == "reSpeaker XVF3800"


def test_multiple_edits_still_parse() -> None:
    out = apply_changes(_SRC, {"wake.threshold": 0.8, "barge_in.enabled": False})
    # No exception == valid TOML.
    assert tomllib.loads(out)


# ─── round 7 (R7-SATROOT-3): lines are "\n" lines, nothing else ──────────

def test_lines_split_on_newline_only() -> None:
    """U+2028 inside a value is one line of the file, not two, so an edit
    of another key keeps it whole and an edit of its own key replaces it."""
    src = '[audio]\ninput_device = "a b = 1"\n[wake]\nthreshold = 0.5\n'
    other = apply_changes(src, {"wake.threshold": 0.6})
    assert other == src.replace("0.5", "0.6")
    own = apply_changes(src, {"audio.input_device": "mic"})
    assert own == '[audio]\ninput_device = "mic"\n[wake]\nthreshold = 0.5\n'


def test_the_shape_of_the_file_is_kept() -> None:
    assert apply_changes("", {"wake.threshold": 0.5}) == "\n[wake]\nthreshold = 0.5\n"
    assert apply_changes("[wake]\nthreshold = 0.1", {"wake.threshold": 0.5}) == "[wake]\nthreshold = 0.5\n"
    assert apply_changes("[wake]\n\nthreshold = 0.1\n\nx = 1\n", {"wake.threshold": 0.5}) == \
        "[wake]\n\nthreshold = 0.5\n\nx = 1\n"
    # A file with CRLF line ends still finds its sections and keys.
    crlf = apply_changes("[wake]\r\nthreshold = 0.1\r\n", {"wake.threshold": 0.5})
    assert tomllib.loads(crlf)["wake"]["threshold"] == 0.5


@pytest.mark.parametrize("ch", ["\n", "\r", "\x0b", "\x0c", "\x00", "\x1f", "\x7f", "\x85", "\x9f",
                                " ", " "])
def test_a_value_may_carry_no_line_breaking_character(ch) -> None:
    with pytest.raises(ValueError, match="line-breaking"):
        apply_changes(_SRC, {"audio.input_device": f"mic{ch}x"})
