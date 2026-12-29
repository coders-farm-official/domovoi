"""The test results inside a download's MODEL_CARD.md."""

from __future__ import annotations

import io
import json
import zipfile

from domovoi import wake_import, wake_test
from domovoi import wake_model_card as card
from domovoi.tests.test_wake_model_export import _plant, _row, dirs  # noqa: F401
from domovoi.tests.test_wake_test_core import _report


def _md(slug: str = "domovoi") -> str:
    data = card.build_bundle(_row(slug, synthetic=True, trained_clips=0))
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        # The same five files a house from before this knows (four without
        # a companion).
        assert len(zf.namelist()) <= 5
        return zf.read(f"{slug}/MODEL_CARD.md").decode()


def _tested(models, false_wakes=None) -> dict:
    report = _report(women={"quiet": 39}, men={"quiet": 48})
    report["model_sha256"] = card.model_sha256("domovoi")
    report["false_wakes"] = false_wakes
    assert card.record_test("domovoi", report)
    return report


def test_an_untested_word_s_card_says_nothing_about_a_test(dirs):  # noqa: F811
    _plant(*dirs, "domovoi", recordings=False)
    md = _md()
    assert "Test results" not in md and wake_test.CARD_FENCE not in md
    assert "False wakes per hour: not recorded" in md


def test_the_results_travel_at_the_end_of_the_card(dirs):  # noqa: F811
    models, clips = dirs
    _plant(models, clips, "domovoi", recordings=False)
    report = _tested(models, {"source": "librispeech-test", "hours": 10.7,
                              "count": {"0.80": 2}})
    md = _md()
    assert "| Women's voices it woke for, quiet room | 39 of 50 |" in md
    assert "2 in 10.7 hours" in md and "TV and music are not covered" in md
    assert md.count(wake_test.CARD_FENCE) == 1 and md.endswith("```\n")
    block = md.split(wake_test.CARD_FENCE + "\n", 1)[1].rsplit("\n```", 1)[0]
    assert len(block.encode()) <= wake_test.CARD_BLOCK_MAX_BYTES
    # The day it was tested, not the time.
    assert wake_test.parse_report(json.loads(block)) == {
        **report, "tested_at": report["tested_at"][:10]}
    assert "False wakes per hour: not recorded" not in md
    assert "nearest measured" not in md and "earlier spelling" not in md
    assert len(md.encode()) < wake_import.MAX_DOC_BYTES


def test_what_was_not_measured_is_said(dirs):  # noqa: F811
    models, clips = dirs
    _plant(models, clips, "domovoi", recordings=False)
    report = _report()
    report["model_sha256"] = card.model_sha256("domovoi")
    report["held_out"]["voices"] = False
    card.note_respelled("domovoi", "a private nickname")
    assert card.record_test("domovoi", report)
    md = _md()
    assert "| False wakes, people reading aloud | not tested |" in md
    assert "partly heard in training" in md and "earlier spelling" in md
    assert "nickname" not in md


def test_another_model_s_results_never_travel(dirs):  # noqa: F811
    models, clips = dirs
    _plant(models, clips, "domovoi", recordings=False)
    _tested(models)
    (models / "domovoi.onnx").write_bytes(b"a retrained model")
    assert wake_test.CARD_FENCE not in _md()
