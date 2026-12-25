"""The satellite's own red lights (satellite/problem_ring.py): a small
record on the card, sent only to a house that asks."""

from __future__ import annotations

import json

from satellite import problem_ring
from satellite.tests._client_import import import_client


def test_only_a_time_and_a_listed_code_are_kept(tmp_path):
    path = tmp_path / "problems.json"
    problem_ring.add(path, "no_reply", now=100)
    problem_ring.add(path, "something else", now=101)
    [entry] = json.loads(path.read_text())
    assert sorted(entry) == ["at", "code", "id"] and entry["code"] == "no_reply"


def test_the_ring_is_small_and_a_loop_is_one_entry(tmp_path):
    path = tmp_path / "problems.json"
    for n in range(100):
        problem_ring.add(path, "no_microphone", now=1000 + n)
    assert len(problem_ring.pending(path)) == 1
    for n in range(50):
        problem_ring.add(path, "no_reply", now=n * 100)
    got = problem_ring.pending(path)
    assert len(got) == problem_ring.KEEP and got[-1]["at"] == 4900


def test_only_what_the_house_says_it_has_is_removed(tmp_path):
    path = tmp_path / "problems.json"
    problem_ring.add(path, "no_reply", now=100)
    problem_ring.add(path, "too_loud", now=200)
    first, second = problem_ring.pending(path)
    problem_ring.remove(path, "all")
    problem_ring.remove(path, [first["id"], 12, "x"])
    assert problem_ring.pending(path) == [second]


def test_a_damaged_file_is_nothing_and_never_raises(tmp_path):
    path = tmp_path / "problems.json"
    path.write_text("{not json")
    assert problem_ring.pending(path) == []
    problem_ring.add(path, "no_reply", now=5)
    assert len(problem_ring.pending(path)) == 1


def test_a_report_stays_on_the_card_until_the_house_answers():
    client = import_client()
    sat = client.Satellite.__new__(client.Satellite)
    sent: list[dict] = []

    def emit(payload):
        sent.append(payload)
        return True  # queued, not known to have arrived

    sat._emit_text = emit
    sat._core_features = frozenset({"health"})
    client._note_problem(sat, "unreachable_at_wake")
    assert sent == [], "an older house is sent nothing"
    sat._core_features = frozenset({"problem_report"})
    sat._send_problems()
    sat._send_problems()
    assert [p["type"] for p in sent] == ["problem_report"] * 2
    assert sent[0]["events"] == sent[1]["events"]
    sat._handle_text_frame({"type": "problem_ack",
                            "ids": [e["id"] for e in sent[0]["events"]]})
    sat._send_problems()
    assert len(sent) == 2
