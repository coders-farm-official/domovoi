"""Which turns a memory offer may ride on (uncertainty.is_remark)."""

from __future__ import annotations

import pytest

from domovoi.uncertainty import answer_says_unfulfilled, is_remark


@pytest.mark.parametrize("said", [
    "We had a lovely day at the beach.",
    "Oh, that's a nice song",
    "I just got back from work",
    "my sister is visiting this weekend",
    "The weather was lovely today.",
    "good morning domovoi",
    "you're funny",
])
def test_remarks(said: str) -> None:
    assert is_remark(said)


@pytest.mark.parametrize("said", [
    "Stay through Heaven's eyes",
    "Clay through heaven's eyes",
    "play some jazz",
    "stop",
    "set a timer for ten minutes",
    "turn on the lights",
    "tell me a joke",
    "what is a normal blood pressure",
    "I want to hear some jazz",
    "I'd like a timer",
    "that's not what I asked",
    "the kitchen lights off",
    "I said, play the other one",
    "German.",
    "",
])
def test_requests_commands_and_scraps(said: str) -> None:
    assert not is_remark(said)


@pytest.mark.parametrize("answer", [
    "Not a song I have.",
    "Sorry, I can't do that.",
    "I don’t have that in your library.",
    "I didn't catch that.",
    "Did you mean the other one?",
])
def test_replies_saying_it_did_not_happen(answer: str) -> None:
    assert answer_says_unfulfilled(answer)


def test_a_plain_reply_is_not_one() -> None:
    assert not answer_says_unfulfilled("That sounds like a lovely day.")
