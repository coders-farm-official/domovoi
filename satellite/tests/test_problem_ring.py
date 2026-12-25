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
    assert json.loads(path.read_text()) == [{"at": 100, "code": "no_reply"}]


def test_the_ring_is_small_and_a_loop_is_one_entry(tmp_path):
    path = tmp_path / "problems.json"
    for n in range(100):
        problem_ring.add(path, "no_microphone", now=1000 + n)
    assert len(problem_ring.take(path)) == 1
    for n in range(50):
        problem_ring.add(path, "no_reply", now=n * 100)
    got = problem_ring.take(path)
    assert len(got) == problem_ring.KEEP and got[-1]["at"] == 4900
    assert problem_ring.take(path) == []


def test_a_damaged_file_is_nothing_and_never_raises(tmp_path):
    path = tmp_path / "problems.json"
    path.write_text("{not json")
    assert problem_ring.take(path) == []
    problem_ring.add(path, "no_reply", now=5)
    assert len(problem_ring.take(path)) == 1


def test_an_older_house_is_sent_nothing_and_it_is_kept_for_a_newer_one():
    client = import_client()
    sat = client.Satellite.__new__(client.Satellite)
    sent: list[dict] = []
    up = [False]

    def emit(payload):
        if up[0]:
            sent.append(payload)
        return up[0]

    sat._emit_text = emit
    sat._core_features = frozenset({"health"})
    up[0] = True
    client._note_problem(sat, "unreachable_at_wake")
    assert sent == []
    sat._core_features = frozenset({"problem_report"})
    up[0] = False
    sat._send_problems()
    up[0] = True
    sat._send_problems()
    assert [p["type"] for p in sent] == ["problem_report"]
    assert [e["code"] for e in sent[0]["events"]] == ["unreachable_at_wake"]
    sat._send_problems()
    assert len(sent) == 1
