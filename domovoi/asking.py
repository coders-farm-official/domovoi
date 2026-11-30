"""How the house asks a question it waits on (owner, 2026-11-29).

Piper has no rising inflection: a question comes out as flat as a
statement, so people didn't notice they were being asked ("Tell everyone a
joke? I'll say it in every room." sounded like an announcement). Every
prompt that waits for an answer is worded the same way:

1. the content first, the question last, so the last thing heard is the
   ask ("I'll say a joke in every room. Should I go ahead?");
2. the question in a clear question form: "Should I …", "Do you want …",
   "Which one …", "How long …", or a fact question ("Did I get that
   right?");
3. on a VOICE turn, an answer cue after it ("Say yes or no."). A typed turn
   (``ctx.trigger == "typed"``: the web chat, the phone's chat, away chat)
   gets the same words without the spoken cue.

:func:`ask` is the one place that adds the cue. The answers the house takes
are unchanged: "yes", "no", "the first one" still match.
domovoi/tests/test_confirm_question_wording.py enforces the wording.
"""

from __future__ import annotations

import re
from typing import Any

#: The cue after a yes/no question.
YES_NO = "Say yes or no."
#: After "How long should the timer be?": an example, never the question again.
HOW_LONG = "Say a time, like ten minutes."
#: After "What time should it go off?" / "When should I remind you?".
A_TIME = "Say a time, like seven thirty."

_ORDINALS = ("the first", "the second", "the third")


def typed(ctx: Any) -> bool:
    """Whether the turn was typed (no speech is played for it)."""
    return getattr(ctx, "trigger", None) == "typed"


def pick_cue(n: int) -> str:
    """The cue after a choice of ``n`` options the answer picks by its
    place ("the second one"); a single option is a yes/no."""
    if n <= 1:
        return YES_NO
    if n == 2:
        return "Say the first or the second."
    if n == 3:
        return "Say the first, the second, or the third."
    return "Say which one, like the first or the second."


def ask(ctx: Any, text: str, cue: str = YES_NO) -> str:
    """``text`` (the content, then the question) with ``cue`` after it on a
    voice turn; as it is on a typed one. ``ctx`` None counts as voice."""
    text = (text or "").strip()
    if not cue or (ctx is not None and typed(ctx)):
        return text
    return f"{text} {cue}"


# A yes/no question, as the last sentence of a reply: "Should I …?",
# "Do you want me to …?", "Did you mean X?", "Did I get that right?",
# "Is that right?", "Was that you?". A choice ("A or B") is not one.
_YES_NO_OPENER = re.compile(
    r"^(?:by the way, )?(?:should i|do you want me to|did you mean|did i|is that|was that)\b", re.I,
)
_SENTENCE = re.compile(r"[^.!?]+[.!?]")


def asks_yes_no(text: str) -> bool:
    """Whether ``text`` (a reply, with or without the spoken "Say yes or
    no.") ends in a yes/no question, for a chat's Yes and No buttons."""
    text = (text or "").strip()
    if text.endswith(YES_NO):
        text = text[: -len(YES_NO)].rstrip()
    if not text.endswith("?"):
        return False
    sentences = _SENTENCE.findall(text)
    last = sentences[-1].strip() if sentences else text
    if " or " in last.lower():
        return False
    return bool(_YES_NO_OPENER.match(last))


# ─── Reading the answer (owner, 2026-11-29) ───────────────────────────────
#
# Every yes/no prompt says "Say yes or no.", so people answer the way they
# talk: "yeah please", "go for it", "nah", "not now". This is the one word
# list the house reads a yes or a no by: the router's confirmation pre-empt
# (router._YES_RE / _NO_RE / _parse_yes_no are these), early_commit's whole
# answers, the music choice, the voice-ID replies and the detail questions
# (handlers/shared/ask_detail.py) all use it. Input is normalized
# (router.normalize_transcript: lowercase, no trailing punctuation).

#: Words that open a yes. "ok" / "okay" are a yes only as a whole answer
#: (below): "okay, set a timer" is a command, never a yes to whatever was
#: asked.
YES_WORDS = (
    "yes", "yeah", "yep", "yup", "sure", "correct", "right", "that's right", "exactly",
    "affirmative", "that is right", "that's correct", "confirmed", "go ahead", "do it",
    "sounds good", "please do", "go for it",
)
#: Words that open a no. "stop", "cancel" and "don't" are a no only as a
#: whole answer: "stop the music" is the music's.
NO_WORDS = (
    "no", "nope", "nah", "wrong", "incorrect", "that's wrong", "not quite", "not exactly",
    "never mind", "nevermind", "not now", "forget it", "forget about it", "don't bother",
)
_WHOLE_YES = ("ok", "okay")
_WHOLE_NO = ("stop", "cancel", "don't", "do not")
#: What may follow a whole-answer word and leave it whole.
_POLITE = r"(?:,? (?:please|thanks|thank you|then|it|that))?"


def _alt(words: tuple[str, ...]) -> str:
    return "|".join(re.escape(w).replace(r"\ ", " ") for w in sorted(words, key=len, reverse=True))


#: A reply that starts with a yes / a no (router._YES_RE / router._NO_RE).
YES_RE = re.compile(rf"^(?:(?:{_alt(YES_WORDS)})\b|(?:{_alt(_WHOLE_YES)}){_POLITE}\Z)")
NO_RE = re.compile(rf"^(?:(?:{_alt(NO_WORDS)})\b|(?:{_alt(_WHOLE_NO)}){_POLITE}\Z)")
#: The whole reply is the answer, a thank-you at most after it
#: (early_commit commits these early; a detail question re-asks on a yes).
COMPLETE_YES_RE = re.compile(
    rf"^(?:{_alt(YES_WORDS + _WHOLE_YES)})(?:,? (?:{_alt(YES_WORDS + _WHOLE_YES)}))?"
    r"(?:,? (?:please|thanks|thank you))?\Z"
)
COMPLETE_NO_RE = re.compile(
    rf"^(?:{_alt(NO_WORDS + _WHOLE_NO)})(?:,? (?:please|thanks|thank you|that|it))?\Z"
)
COMPLETE_ANSWER_RE = re.compile(
    rf"^(?:(?:{_alt(YES_WORDS + _WHOLE_YES)})(?:,? (?:please|thanks|thank you))?"
    rf"|(?:{_alt(NO_WORDS + _WHOLE_NO)})(?:,? (?:please|thanks|thank you))?)\Z"
)
#: Words that take a yes back: "yeah, no", "yes, no wait" are a no
#: (the room check's rule, handlers/voice_profile.py, reads these too).
#: ("not" and "actually" are left to the room check's own reading, which
#: adds them: "sure, why not" and "yes, actually" are a yes.)
TAKE_BACK_WORDS = frozenset(
    "no nope nah wasn't wasnt isn't isnt wait don't".split()
)
_WORD_RE = re.compile(r"[a-z']+")


def parse_yes_no(transcript: str) -> bool | None:
    """True for a yes, False for a no, None for neither. A yes whose own
    words take it back ("yeah, no", "yes, no wait") is a no."""
    t = (transcript or "").strip()
    m = YES_RE.match(t)
    if m:
        rest = set(_WORD_RE.findall(t[m.end():]))
        return not (rest & TAKE_BACK_WORDS)
    if NO_RE.match(t):
        return False
    return None


#: Said when an answer still matches nothing: the question is dropped.
DIDNT_CATCH = "Sorry, I didn't catch that."
_LEAD_IN_RE = re.compile(r"^(?:by the way|okay|ok|also|and|so|got it|sure|thanks),\s*", re.I)


def reask_line(asked: str | None, cue: str = YES_NO) -> str:
    """The question asked once more after an answer that matched nothing:
    "Sorry, I didn't catch that. Should I send it? Say yes or no." —
    ``asked`` is what was said last (its last question and the cue after
    it are kept); without one, the cue alone."""
    text = (asked or "").strip()
    at = text.rfind("?")
    if at < 0:
        return f"{DIDNT_CATCH} {cue}"
    head = text[: at + 1]
    start = max(head.rfind(". ", 0, at), head.rfind("! ", 0, at), head.rfind("? ", 0, at))
    question = _LEAD_IN_RE.sub("", head[start + 2 if start >= 0 else 0:].strip())
    question = question[:1].upper() + question[1:]
    tail = text[at + 1:].strip()
    if not tail.startswith("Say "):
        # Typed, or an open question ("What should I announce?"): the
        # yes/no cue only after a yes/no question.
        tail = cue if asks_yes_no(question) else ""
    return f"{DIDNT_CATCH} {question} {tail}".strip()


__all__ = [
    "A_TIME", "COMPLETE_ANSWER_RE", "COMPLETE_NO_RE", "COMPLETE_YES_RE", "DIDNT_CATCH", "HOW_LONG", "NO_RE",
    "NO_WORDS", "TAKE_BACK_WORDS", "YES_NO", "YES_RE", "YES_WORDS", "ask", "asks_yes_no",
    "parse_yes_no", "pick_cue", "reask_line", "typed",
]
