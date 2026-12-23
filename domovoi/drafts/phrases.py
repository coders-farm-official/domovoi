"""What in a chat message asks for a draft, for a revision of the chat's
draft, or to print it. A small phrase list with no model involved, shared
with the phone (``DraftPhrases.kt``; ``shared_cases.json`` holds both to the
same answers), like the action phrases.

* :func:`draft_request` — "write a cover letter for the warehouse job at
  Acme", "draft a letter to my landlord about the heater", "help me write
  my resume": a new draft of that kind. A question about writing one ("how
  do I write a cover letter?") is not a request.
* :func:`revision_request` — only asked in a chat that has a draft, and
  only when the message clearly means the draft (review round 1: "turn on
  the kitchen lights" or "add milk to my shopping list" must never rewrite
  a letter; better to miss a revision than to take over a request):

  - it names the draft as what to change ("make the letter shorter", "add
    my forklift licence to the resume", "the cover letter is too long");
  - or "it"/"this" is the object of an editing verb ("make it more formal",
    "rewrite it", "shorten this");
  - or, right after the reply that wrote the draft (``after_draft``), the
    whole message is an edit-only instruction ("shorter", "more formal",
    "it's too long", "mention my forklift licence", "tone it down"); a
    complaint only about the writing (too long, short, formal, casual,
    wordy, stiff), never the room or a thing ("it's too cold", "it's
    not working").

  A place or a destination ("in the bedroom", "in here", "to my shopping
  list", "to the calendar", "to dad") means it isn't a revision, whatever
  else it says (review round 2). "try again" right after a draft is the
  chat's own retry, not a revision; "another version" is one.

  Anything else routes as an ordinary message. The card's Revise box
  sends its text as a revision whatever it says (the send's
  ``revise_draft``), so a change the phrases miss is one box away.
* :func:`print_request` — "print it", "print the letter", "print a copy".

D5's guided flows (resume form, cover letter with the keyword check,
business letter) start drafts from chips and forms through
:func:`domovoi.drafts.prompts.first_draft` with fields; they don't need a
phrase here.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

_POLITE = re.compile(
    r"^(?:(?:ok|okay|now|and|also|great|thanks|thank you|please|hey domovoi|domovoi|so|then|right)[,.!]* )*"
    r"(?:(?:can|could|would|will) you (?:please )?|i(?:'d| would) like you to |i (?:want|need) you to |please )?"
    r"(?:please )?"
)
_QUESTION = re.compile(r"^(?:how|what|why|when|where|which|who|whom|whose|should|is|are|was|were|do|does|did|"
                       r"can i|could i|tips|any tips|advice)\b")
_DRAFT = re.compile(
    r"^(?:help me (?:with |to )?)?(?:(?:write|draft|compose|create|make|prepare|put together|type up|start|do|"
    r"redo|i need|i want|i(?:'d| would) like) )?(?:me |up )?(?:(?:a|an|my|the|our) )?(?:new )?(?P<what>[a-z' -]{0,40}?)"
    r"\b(?P<obj>resume|cv|cover letter|letter)\b(?P<rest>.*)$"
)
_VERB = re.compile(r"^(?:help me\b|write\b|draft\b|compose\b|create\b|make\b|prepare\b|put together\b|type up\b|"
                   r"start\b|do\b|redo\b|i need\b|i want\b|i(?:'d| would) like\b|(?:a|an|my|the|our|new) )")
_CHANGE_AFTER = re.compile(r"^ ?(?:shorter|longer|more|less|better|clearer|simpler|friendlier|nicer|sound|"
                           r"formal|informal|casual)\b")
_PERSONAL = re.compile(r"\b(?:personal|landlord|neighbou?rs?|school|teacher|friend|family|grandma|grandpa|"
                       r"grandmother|grandfather|mom|mum|dad|aunt|uncle)\b")
_NOT_A_DOCUMENT = re.compile(r"\b(?:email|e-mail|text message|text|song|poem|story|essay|newsletter|post|tweet)\b")
#: An editing verb, at the start of the message.
_EDIT_VERB = (r"(?:make|shorten|lengthen|rewrite|reword|rephrase|redo|revise|edit|tighten|simplify|condense|"
              r"trim|expand|polish|proofread|fix|change|update|add|remove|delete|cut|drop|mention|include|insert|"
              r"put|use|replace|swap|move|sign|address|tone|start|end|open|close|say|keep|turn|give|write)")
#: The draft, named.
_DRAFT_NOUN = r"(?:the|my|this|that|your|our) (?:draft|letter|cover letter|resume|cv|document)"
_NAMES_DRAFT = re.compile(r"^" + _EDIT_VERB + r"\b.*\b" + _DRAFT_NOUN + r"\b"
                          r"|^" + _DRAFT_NOUN + r" (?:is|was|sounds|reads|seems|feels)\b"
                          r"|^(?:shorten|lengthen|rewrite|reword|rephrase|redo|revise|edit|tighten|simplify|condense|"
                          r"trim|polish|proofread) " + _DRAFT_NOUN + r"\b")
#: How a draft can sound: the words "more/less …", "make it …" take
#: ("make it louder" is the music's, "make it warmer" the thermostat's,
#: never the letter's).
_STYLE = (r"(?:formal|informal|casual|friendly|friendlier|professional|polite|concise|detailed|direct|"
          r"confident|enthusiastic|personal|specific|upbeat|serious|simple|simpler|clear|clearer|"
          r"short|shorter|long|longer|brief|briefer|tight|tighter|persuasive|positive|firm|firmer|gentle|gentler|"
          r"modern|plain|punchy|human|wordy|stiff|verbose|repetitive|blunt)")
#: A place or a destination: the message is about the house, a list, the
#: calendar or a person, never the draft ("make it warm in the bedroom",
#: "add stamps for the letter to my shopping list", "mention it to dad").
_ELSEWHERE = re.compile(
    r"\b(?:in|on|to|into|onto|off|at) (?:the |my |our |your |this |that )?"
    r"(?:shopping list|grocery list|to-?do list|list|calendar|cart|basket|bedroom|bathroom|kitchen|living room|"
    r"dining room|office|garage|house|home|room|here|there|reminders?|notes?|playlist|queue|phone|fridge)\b"
    r"|\b(?:in|out) here\b|\bto (?:mom|mum|dad|grandma|grandpa|him|her|them)\b")
#: "it"/"this" as the object of an editing verb.
_EDITS_IT = re.compile(r"^(?:(?:shorten|lengthen|rewrite|reword|rephrase|redo|revise|edit|tighten|simplify|"
                       r"condense|trim|polish|proofread) (?:it|this)\b"
                       r"|make (?:it|this) (?:sound )?(?:a bit |a little |much |even )?(?:(?:more|less) )?" + _STYLE + r"\b"
                       r"|tone (?:it|this) (?:down|up)\b|sign (?:it|this) |address (?:it|this) to )")
#: What a complaint right after the draft may be about: the writing
#: ("it's too long"), never the room ("it's too cold", "too loud") or a
#: thing ("it's not working").
_WRITING_FAULT = r"(?:long|short|formal|informal|casual|wordy|stiff|blunt|verbose|repetitive|vague|generic)"
#: An edit-only instruction: the whole message, right after the draft turn.
_EDIT_ONLY = re.compile(
    r"^(?:(?:a bit |a little |much |even )?(?:shorter|longer|simpler|clearer|friendlier|nicer|tighter)"
    r"|(?:a bit |a little |much |even )?(?:more|less) " + _STYLE + r"(?: and (?:more|less) " + _STYLE + r")?"
    r"|(?:(?:it|that|this)(?:'s| is) )?(?:too|way too|a bit too|a little too|a bit|a little) " + _WRITING_FAULT +
    r"|tone it (?:down|up)|(?:shorten|tighten|simplify|condense|polish|proofread|reword|rephrase|rewrite|redo)"
    r"(?: it)?|(?:fix|check) the (?:typos|spelling|grammar)|another version|one more version"
    r"|mention (?!(?:it|this|him|her|them)\b|that$)[a-z0-9 ,.'-]+|sign it [a-z ,.'-]+|address it to [a-z ,.'-]+)$"
)
#: A polite ending ("shorter please", "more formal, thanks"); the polite
#: opening ("can you", "could you please", "i'd like you to") goes in
#: :func:`normalize`.
_POLITE_END = (" please", " thanks", " thank you")
_PRINT = re.compile(
    r"^print(?: (?:it|this|that|out|it out|this out|that out|a copy|me a copy|"
    r"(?:the|my) (?:draft|letter|resume|cv|cover letter|document)))?$"
)


def normalize(text: str) -> str:
    """Lowercase, accents and curly quotes plain, spaces collapsed, the end
    punctuation and the polite opening ("can you please …") dropped."""
    s = unicodedata.normalize("NFKD", text or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.replace("’", "'").replace("‘", "'").lower()
    s = " ".join(s.split())
    s = s.rstrip(" .!?")
    prev = None
    while prev != s:
        prev = s
        s = _POLITE.sub("", s, count=1).strip()
    return s


def _without_polite_end(s: str) -> str:
    """``s`` without the "please"s and "thanks" (a comma before or not) it
    ends in. A word at a time from the end: as one pattern anchored at the
    end it took quadratic time on a long message."""
    end = len(s)
    while True:
        word = next((w for w in _POLITE_END if s.endswith(w, 0, end)), None)
        if word is None:
            return s[:end]
        end -= len(word)
        if s.endswith(",", 0, end):
            end -= 1


@dataclass(frozen=True)
class DraftAsk:
    kind: str
    template: str
    #: What the draft is for, as the person put it ("for the warehouse job
    #: at Acme"), in their own capitals; "" when they didn't say.
    topic: str


def draft_request(text: str) -> DraftAsk | None:
    s = normalize(text)
    if not s or _QUESTION.match(s) or not _VERB.match(s):
        return None
    m = _DRAFT.match(s)
    if not m:
        return None
    what = m.group("what") or ""
    if _NOT_A_DOCUMENT.search(what):
        return None
    obj = m.group("obj")
    kind = "resume" if obj in ("resume", "cv") else ("cover_letter" if obj == "cover letter" else "letter")
    rest = m.group("rest") or ""
    if _CHANGE_AFTER.match(rest):
        # "make the letter shorter": a change to a letter, not a new one.
        return None
    template = {"resume": "resume-plain", "cover_letter": "letter-block"}.get(kind, "letter-block")
    if kind == "letter" and _PERSONAL.search(what + " " + rest):
        template = "letter-personal"
    return DraftAsk(kind=kind, template=template, topic=_topic(text, len(rest)))


def _topic(original: str, rest_len: int) -> str:
    """The tail after the document word, from the original text (its own
    capitals), trimmed to what reads as a title."""
    o = " ".join((original or "").split()).rstrip(" .!?")
    tail = o[len(o) - rest_len:].strip() if rest_len else ""
    tail = re.sub(r"^(?:,|that|which|please)\s*", "", tail, flags=re.I)
    if len(tail) > 60:
        cut = tail[:60].rsplit(" ", 1)[0]
        tail = cut if cut else tail[:60]
    return tail


def revision_request(text: str, after_draft: bool = False) -> bool:
    """Whether ``text`` asks to change the chat's draft; ``after_draft``:
    the message right before it was the reply that wrote (or revised) the
    draft."""
    s = _without_polite_end(normalize(text)).rstrip(" ,")
    if not s:
        return False
    if _ELSEWHERE.search(s):
        return False
    if _NAMES_DRAFT.match(s) or _EDITS_IT.match(s):
        return True
    return after_draft and bool(_EDIT_ONLY.match(s))


def print_request(text: str) -> bool:
    return bool(_PRINT.match(_without_polite_end(normalize(text))))


def title_for(kind_label: str, topic: str) -> str:
    """"Cover letter for the warehouse job at Acme", "Letter to my landlord";
    the kind alone when there's no topic."""
    t = (topic or "").strip()
    return f"{kind_label} {t}".strip()[:120] if t else kind_label
