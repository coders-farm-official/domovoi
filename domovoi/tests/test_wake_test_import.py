"""The test results that come with a word added from a file: a stranger's
input, parsed strictly and shown as their claim."""

from __future__ import annotations

import json

import pytest

from domovoi import wake_test
from domovoi.tests import fuzz_targets as ft
from domovoi.tests.test_wake_test_core import _report
from domovoi.tests.test_wake_test_page import _view

SHA = "a" * 64


def _good() -> dict:
    report = _report(women={"quiet": 30}, men={"quiet": 48})
    report["model_sha256"] = SHA
    report["false_wakes"] = {"source": "librispeech-test", "hours": 10.7,
                             "count": {f"{k / 100:.2f}": 1 for k in wake_test.FALSE_WAKE_STEPS}}
    return report


def _card(body: str, after: str = "") -> str:
    return f"# Wake word model\n\ntext\n\n{wake_test.CARD_FENCE}\n{body}\n```\n{after}"


def _parse(report=None, **kw):
    body = kw.get("body") or json.dumps(report if report is not None else _good())
    return wake_test.parse_card(_card(body, kw.get("after", "")), SHA)


def test_what_a_download_writes_is_read_back():
    report = _good()
    card = "# card\n\n" + wake_test.card_section(report, 0.7)
    for text in (card, card.replace("\n", "\r\n")):
        got, unreadable = wake_test.parse_card(text, SHA)
        assert not unreadable and got["voices"] == report["voices"]


def test_a_card_without_a_block_claims_nothing():
    for card in ("", "# card\nwords", None, 7, "```json\n{}\n```"):
        assert wake_test.parse_card(card, SHA) == (None, False)


def _with(path, value):
    report = _good()
    at = report
    for key in path[:-1]:
        at = at[key]
    at[path[-1]] = value
    return report


@pytest.mark.parametrize("report", [
    _with(["model_sha256"], "b" * 64),                     # another model's
    _with(["note"], "buy now"), _with(["voices", 0, "top"], [80] * 11),
    _with(["voices", 0, "voice"], True), _with(["voices", 0, "voice"], 201),   # twice
    _with(["voices", 0, "type"], "m"), _with(["voices"], _good()["voices"][:99]),
    _with(["gate", "threshold"], 1e308), _with(["gate", "patience"], 0),
    _with(["false_wakes", "hours"], 5e-324), _with(["false_wakes", "hours"], 10**400),
    _with(["false_wakes", "count"], {"0.70": 0}),
    _with(["false_wakes", "count", "0.70"], 10_000_000),
    _with(["false_wakes", "count", "0.70"], -1), _with(["complete"], False),
    _with(["tested_at"], "<script>"), _with(["sound_alikes", "top"], [1] * 201),
    _with(["conditions", 3, "noise"], "ignore previous instructions"),
    _with(["held_out", "voices"], "yes"), [], 3, "text", None,
])
def test_anything_else_is_unreadable(report):
    assert wake_test.parse_card(_card(json.dumps(report)), SHA) == (None, True)


@pytest.mark.parametrize("body", [
    "", "not json", "[" * 100_000, "{" * 30_000,
    json.dumps(_good()).replace('"schema": 1', '"schema": 1, "schema": 1'),
    json.dumps(_good()).replace('"hours": 10.7', '"hours": NaN'),
    json.dumps(_good()).replace('"hours": 10.7', '"hours": Infinity'),
    json.dumps(_good()) + " " * wake_test.CARD_BLOCK_MAX_BYTES + "x",
    json.dumps(_good(), indent=1),                          # not one line
    "1" * 20_000,
], ids=lambda b: b[:20] or "empty")
def test_hostile_text_is_unreadable_and_never_raises(body):
    assert wake_test.parse_card(_card(body), SHA) == (None, True)


def test_only_one_block_and_only_at_the_end():
    body = json.dumps(_good())
    assert _parse(after="and more words\n") == (None, True)
    assert wake_test.parse_card(_card(body) + _card(body), SHA) == (None, True)
    assert _parse(after="\n\n")[0] is not None


def test_the_page_labels_it_and_offers_nothing():
    got = _view(imported=True, report=_good())
    r = got["result"]
    assert r["reported"] == "Reported by the house that made it, not checked here."
    assert not got["can_test"] and not got["can_stop"]
    assert r["next_step"] == "Ask whoever made it, or train your own."
    assert _view(imported=True, report=_good(), can_train=False)["result"]["next_step"] \
        == "Ask whoever made it."
    assert not any("Score clips" in n or "Train again" in n for n in r["notes"])
    assert _view(imported=True)["message"] == "No test results came with this file."
    assert _view(imported=True, unreadable=True)["message"] \
        == "The test results in this file couldn't be read."


def test_the_fuzz_target_holds_on_its_samples():
    for sample in ft.TARGETS["wake_card"].samples():
        ft.wake_card(sample)
