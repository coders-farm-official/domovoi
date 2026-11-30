"""Words dictated for someone else: a message, an announcement, a note.

Owner, 2026-11-29, from his house's logs: "Send a message to Bassett
House. Update your stuff. No. Never mind. Never mind." was read back as a
message to send, lowercased and with a stray ". " in front; and "Send a
message to Bassett House asking them if they've updated yet." was read back
as "asking them if they've updated yet". Every handler that takes free text
to pass on or keep (Friend Houses messages, announcements and "tell X …",
list items, notes, reminders) runs it through here:

* :func:`cancels`: a cancel said inside the words takes the whole thing
  back, and nothing is sent, announced or kept;
* :func:`as_said`: the words in the casing (and with the closing ``?`` or
  ``!``) they were said or typed with, not the lowercased form the fast
  paths match;
* :func:`reported_speech`: "asking them if they've X" becomes "Have you
  X?", "telling them that X" becomes "X";
* :func:`to_second_person`: "they", "them", "their" said about the people
  a message is for become "you", "you", "your".

The cancel rule (:func:`cancels`)
---------------------------------

A cancel phrase takes the words back when either:

1. it is a clause of its own: between the start of the words, a stop
   (``.`` ``!`` ``?`` ``;`` ``:`` ``…``), a comma or a dash, and the next
   one or the end. "Update your stuff. No. Never mind." and "dinner's
   ready, cancel that" are taken back. The clause may open with a word of
   hesitation ("no", "oh", "actually", "wait", "sorry") and close with
   "then", "please" or "thanks": "No, never mind then."
2. a take-back phrase ("never mind", "nevermind", "forget it", "forget
   about it", "scratch that") ENDS the words, stop or not: "update your
   stuff never mind" (typed, or speech the engine didn't punctuate).

The phrases are "never mind" (and "nevermind", "never mind that"), "forget
it" ("forget that", "forget about it"), "scratch that", and "cancel" ("cancel
that", "cancel it"). "cancel" counts only as a clause of its own: "We have
to cancel." is a message, and so is "cancel the party". A phrase that runs
on into its clause is part of the message: "Never mind the mess, come on
in."

Everything said before a cancel goes with it, self-corrections included
("No. Darn it. Never mind."): the whole thing is taken back, so there is
nothing left to correct.
"""

from __future__ import annotations

import re

# ─── Taking it back ───────────────────────────────────────────────────────

#: A message (to a friend house, or "tell Sam …") taken back as it was said.
CANCELLED_SEND = "Okay, I won't send it."

#: A word of hesitation that may open a cancel's clause ("no, never mind").
_HESITATION = r"(?:(?:no|nope|nah|oh|ah|uh|um|ugh|hmm|actually|wait|sorry|ok|okay|well)[\s,]+)*"
#: Phrases that take back whatever came before, wherever they end the words.
_TAKE_BACK = r"(?:never ?mind(?: that)?|forget (?:it|that|about it)|scratch that)"
#: Every cancel phrase: the take-backs, and "cancel" as a clause of its own.
_CANCEL = rf"(?:{_TAKE_BACK}|cancel(?: (?:that|it|this))?)"
_CLOSER = r"(?:,?\s*(?:then|please|thanks|thank you))?"
#: Where a clause starts or ends: a stop, a comma, a dash (or the ends).
_BOUND = r"[.!?;:,…—–]|\s-"
_CANCEL_CLAUSE_RE = re.compile(
    rf"(?:\A|{_BOUND})\s*{_HESITATION}{_CANCEL}{_CLOSER}\s*(?={_BOUND}|\Z)", re.I,
)
_TAKE_BACK_END_RE = re.compile(rf"\b{_TAKE_BACK}{_CLOSER}[\s.!?…]*\Z", re.I)


def cancels(words: str | None) -> bool:
    """Whether ``words`` (a dictated body, any casing) take themselves back:
    see "The cancel rule" above."""
    t = " ".join((words or "").replace("’", "'").split())
    if not t:
        return False
    return bool(_CANCEL_CLAUSE_RE.search(t) or _TAKE_BACK_END_RE.search(t))


# ─── The words as said ────────────────────────────────────────────────────

_CLOSING_RE = re.compile(r"[.!?…]+(?=\s*\Z)")


def as_said(words: str, said: str | None) -> str:
    """``words`` (lowercase, from the normalized transcript) in the casing
    they have in ``said``, the turn's own words, with the ``.``, ``?`` or
    ``!`` that closed the turn when they end it (normalizing took it off);
    ``words`` as they are when they can't be found there."""
    if not said or not words:
        return words
    low = said.lower()
    if len(low) != len(said):
        return words
    at = low.rfind(words.lower())
    if at < 0:
        return words
    end = at + len(words)
    closing = _CLOSING_RE.match(said, end)
    return said[at:end] + (closing.group(0) if closing else "")


# ─── "They" said about the people the words are for ─────────────────────────

#: The listeners' own words for "them" in words meant for them.
SECOND_PERSON = {
    "their": "your", "theirs": "yours", "them": "you", "they": "you",
    "themselves": "yourselves", "they're": "you're", "they've": "you've",
    "they'll": "you'll", "they'd": "you'd",
    # Typed without the apostrophe.
    "theyre": "you're", "theyve": "you've", "theyll": "you'll",
}
THIRD_TO_SECOND_RE = re.compile(
    r"\b(?:themselves|theirs|their|them|they['’]re|they['’]ve|they['’]ll|they['’]d|theyre|theyve|theyll|they)\b",
    re.I,
)
_LED_BY_THEM_RE = re.compile(
    r"^(?:they['’]re|they['’]ve|they['’]ll|they['’]d|theyre|theyve|theyll|they|their)\b", re.I,
)


def _to_second(word: str) -> str:
    out = SECOND_PERSON[word.lower().replace("’", "'")]
    return out[:1].upper() + out[1:] if word[:1].isupper() else out


def to_second_person(words: str) -> str:
    """Every "they", "them", "their" in ``words`` as "you", "you", "your"
    ("wash their hands" → "wash your hands"), each keeping its capital."""
    return THIRD_TO_SECOND_RE.sub(lambda m: _to_second(m.group(0)), words)


def _capital(words: str) -> str:
    return words[:1].upper() + words[1:]


def addressed_to_them(words: str) -> str:
    """Words for someone that START with "they" or "their" are about them
    ("they should come down", "their ride is here"): every such pronoun
    becomes "you"/"your", first letter capital ("You should come down").
    Words that start any other way are left as they are: "the kids said
    they're tired" is about someone else, and so may its "they" be."""
    w = words.strip()
    if not _LED_BY_THEM_RE.match(w):
        return words
    return _capital(to_second_person(w))


# ─── Reported speech ──────────────────────────────────────────────────────

_TO_WHOM = r"(?:\s+(?:them|him|her|you|everyone|everybody|the house))?"
#: The question word a reported yes/no question opens with, by the verb
#: after its "they" ("asking if they've …" → "Have you …?").
_AUX = {
    "'ve": "Have", "ve": "Have", "have": "Have", "'re": "Are", "re": "Are", "are": "Are",
    "'ll": "Will", "ll": "Will", "will": "Will", "'d": "Would", "would": "Would", "had": "Had",
    "can": "Can", "could": "Could", "should": "Should", "were": "Were", "was": "Were",
    "do": "Do", "does": "Do", "did": "Did", "haven't": "Haven't", "aren't": "Aren't",
    "don't": "Don't", "didn't": "Didn't", "can't": "Can't", "won't": "Won't",
    "wouldn't": "Wouldn't", "couldn't": "Couldn't", "weren't": "Weren't", "shouldn't": "Shouldn't",
}
_AUX_WORDS = "|".join(re.escape(w) for w in sorted(
    (w for w in _AUX if w[0].isalpha() and w not in ("ve", "re", "ll")), key=len, reverse=True))
_END = r"[\s.!?…]*\Z"
_ASK_IF_RE = re.compile(
    rf"^(?:asking|ask){_TO_WHOM},?\s+(?:if|whether)\s+(?:they|you)"
    rf"(?:(?P<contr>['’](?:ve|re|ll|d)|(?:ve|re|ll)\b)|\s+(?P<aux>{_AUX_WORDS})\b)?"
    rf"\s+(?P<rest>\S.*?){_END}",
    re.I | re.S,
)
#: "asking if they got …": a past tense said as the question's own verb
#: ("Did you get …?"), so it never reads "Do you got …?".
_PAST_TO_BASE = {
    "got": "get", "went": "go", "saw": "see", "came": "come", "left": "leave", "heard": "hear",
    "made": "make", "found": "find", "took": "take", "ate": "eat", "sent": "send", "said": "say",
    "bought": "buy", "brought": "bring", "forgot": "forget", "knew": "know", "thought": "think",
}
#: A regular past tense ("updated", "finished"): "Have you updated …?".
_REGULAR_PAST_RE = re.compile(r"^(?!(?:\w*eed|used)\b)[a-z]{2,}ed\b", re.I)


def _plain_question(rest: str) -> str:
    """"asking if they X" with no helping verb: "Do you X?", or for a past
    tense, "Have you updated …?" / "Did you get …?"."""
    first, _, after = rest.partition(" ")
    base = _PAST_TO_BASE.get(first.lower())
    if base is not None:
        return f"Did you {' '.join(filter(None, (base, after)))}?"
    if _REGULAR_PAST_RE.match(first):
        return f"Have you {rest}?"
    return f"Do you {rest}?"


_ASK_TO_RE = re.compile(rf"^(?:asking|ask){_TO_WHOM},?\s+to\s+(?P<rest>\S.*?){_END}", re.I | re.S)
# "tell" alone only with who it is for: "tell me when you're home" is a
# message of its own.
_TELLING_RE = re.compile(
    r"^(?:telling(?:\s+(?:them|him|her|you|everyone|everybody|the house))?"
    r"|tell\s+(?:them|him|her|everyone|everybody))(?:,?\s+that\b)?[\s,:]+(?P<rest>\S.*)\Z",
    re.I | re.S,
)
_SAYING_RE = re.compile(r"^(?:saying|to say|and say)(?:,?\s+that\b)?[\s,:]+(?P<rest>\S.*)\Z", re.I | re.S)


def reported_speech(words: str, *, addressed: bool = False) -> str:
    """``words`` as the message they report, said to its listeners:

    * "asking (them) if/whether they've X" → "Have you X?" (and "they're",
      "they'll", "they can", "they did" … the same way);
    * "asking (them) if they X" → "Do you X?" (a past tense: "if they
      finished" → "Have you finished?", "if they got" → "Did you get?");
    * "asking (them) to X" → "Can you X?";
    * "telling (them) (that) X" → "X";
    * "saying (that) X", "to say (that) X" → "X".

    In a question or a "telling", the listeners' "they"/"them"/"their" are
    "you"/"you"/"your" ("asking if they've updated their phone" → "Have
    you updated your phone?"). ``addressed``: the words are for someone
    (a friend house, "tell everyone …", "tell Sam …", not "announce …"),
    so words that start with "they" or "their" are about them as well
    (:func:`addressed_to_them`). A question whose subject isn't "they" or
    "you" ("asking if the party is still on") is left as said.
    """
    w = (words or "").strip()
    if not w:
        return w
    m = _ASK_IF_RE.match(w)
    if m:
        verb = (m.group("contr") or m.group("aux") or "").lower().replace("’", "'")
        rest = to_second_person(m.group("rest").strip())
        if not verb:
            return _plain_question(rest)
        return f"{_AUX[verb]} you {rest}?"
    m = _ASK_TO_RE.match(w)
    if m:
        return f"Can you {to_second_person(m.group('rest').strip())}?"
    m = _TELLING_RE.match(w)
    if m:
        return _capital(addressed_to_them(m.group("rest").strip()))
    m = _SAYING_RE.match(w)
    if m:
        w = m.group("rest").strip()
    return addressed_to_them(w) if addressed else w


__all__ = [
    "CANCELLED_SEND", "SECOND_PERSON", "THIRD_TO_SECOND_RE", "addressed_to_them", "as_said", "cancels",
    "reported_speech", "to_second_person",
]
