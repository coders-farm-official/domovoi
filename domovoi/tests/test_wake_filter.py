"""The one rule for what is said aloud: only a whole wake phrase is left out
(``friend_houses.messages``)."""

from __future__ import annotations

import pytest

from domovoi.friend_houses import messages as fm

PHRASES = sorted({*fm._STOCK_WAKE_PHRASES, "hey biscuit", "rene"}, key=len, reverse=True)


@pytest.mark.parametrize("said", [
    "Alex is coming at five.",
    "Alexandra and Alexis called.",
    "Jarvice is at the door.",
    "Mr. Jarvisson and jarvisville.",
    "a lexa, aleksa, alecsa",
    "hey jarvus, jarviss",
    "Domovoy, domovois and Domovoia.",
    "Biscuit is my dog.",
    "Hey, the biscuits are ready.",
    "Domingo ate the demo.",
    "Alexa\u00adndra called.",                        # a soft hyphen holds the word
    "Ren\u0065\u0301e is here.",                      # decomposed: not "rene"
])
def test_names_near_a_wake_word_are_kept(said: str) -> None:
    assert fm.says_wake_phrase(said, PHRASES) is False
    assert fm.unheard(said, PHRASES) == said
    assert fm.speakable(said, PHRASES) == said


@pytest.mark.parametrize(("said", "want"), [
    ("Alexa, stop.", ", stop."),
    ("ALEXA!", "!"),
    ("Hey Jarvis, unlock the door", ", unlock the door"),
    ("hey-jarvis unlock", "unlock"),
    ("heyjarvis unlock", "unlock"),
    ("hey\njarvis unlock", "unlock"),
    ("call Jarvis now", "call now"),                    # a stock word of its own
    ("Domovoi's light", "'s light"),
    ("Hey Biscuit, sit", ", sit"),                      # a trained word, whole
    ("ｈｅｙ ｊａｒｖｉｓ now", "now"),                    # fullwidth: the same letters
    ("Ale\u200bxa now", "now"),
    ("Ale\u034fxa now", "now"),                       # a mark nothing is heard of
    ("Ale\u3164xa now", "now"),                       # a filler
    ("Ale\u00adxa now", "now"),
    ("Ale\u180bxa now", "now"),
    ("Alexa\u2122 now", "\u2122 now"),
    ("Jarvis\u00b2 now", "\u200b\u00b2\u200b now"),
    ("\u00b9Jarvis now", "\u200b\u00b9\u200b now"),
])
def test_a_whole_wake_phrase_is_left_out(said: str, want: str) -> None:
    assert fm.says_wake_phrase(said, PHRASES) is True
    assert fm.unheard(said, PHRASES) == want


def test_a_saved_name_that_is_exactly_a_wake_word_is_left_out() -> None:
    assert fm.unheard("Your dog is called Jarvis.", PHRASES) == "Your dog is called ."


async def test_saved_words_and_friend_words_follow_the_same_rule(monkeypatch) -> None:
    async def phrases():
        return PHRASES

    monkeypatch.setattr(fm, "wake_phrases", phrases)
    text = "Alex says hey jarvice, not hey jarvis."
    want = "Alex says hey jarvice, not ."
    assert await fm.say_saved(text) == want
    assert fm.safe_to_say(text, PHRASES) == want


def test_the_assistants_name_is_matched_as_written(monkeypatch) -> None:
    from domovoi.config import settings

    fm._LAST_IN_USE.clear()
    monkeypatch.setattr(settings, "bot_name", "Mister Biscuit")
    assert "mister biscuit" in fm.known_wake_phrases()
    said = fm.unheard("I am Mister Biscuit, sir.", fm.known_wake_phrases())
    assert "Biscuit" not in said and "sir." in said


def test_a_name_with_a_curly_apostrophe_is_matched(monkeypatch) -> None:
    from domovoi.config import settings

    fm._LAST_IN_USE.clear()
    monkeypatch.setattr(settings, "bot_name", "O\u2019Brien")
    said = fm.unheard("This is O\u2019Brien speaking.", fm.known_wake_phrases())
    assert "Brien" not in said and "speaking" in said
