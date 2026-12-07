"""A question the house waits on is heard as one (house rule, 2026-11-29).

Piper has no rising inflection: it reads "Delete the grocery list?" or
"Tell everyone a joke? I'll say it in every room." as flat statements, and
people didn't notice they were being asked. The rule for every prompt that
waits for an answer (domovoi/asking.py has it in full):

1. a clear question form: "Should I", "Do you want", a wh-question
   ("Which one should I play?") or a fact question ("Did I get that
   right?"). Not "Want me to …?" (elliptical: flat, it sounds like a
   remark) and not a permission question in other words ("Can I delete
   it?", "Is that okay?");
2. the content first, the question last: nothing after the question but an
   answer cue ("Say yes or no.");
3. on a voice turn, an answer cue after it, added by ``asking.ask``; a
   typed turn (``ctx.trigger == "typed"``) gets the question alone.

The prompts are built at run time, so this test reads the source of every
module that waits on an answer: it parks a question (``request_confirmation``
or ``confirmation_kinds``), keeps the mic open for one (``expect_followup``)
or declares ``choice_kinds``. They are found by scanning, so a new handler
or bundled plugin is covered without editing this file. Rules 1 and 2 are
checked on every string in them; rule 3 by every module that parks a
question using the cue (``asking.ask`` or a "Say …" cue of its own), and by
the helper's own tests below.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from types import SimpleNamespace

from domovoi import asking

REPO = Path(__file__).resolve().parents[2]

#: Where question-asking code lives: core and the bundled plugins.
_ROOTS = (REPO / "domovoi", REPO / "plugins")

#: A module that waits on an answer.
_WAITS = ("request_confirmation(", "confirmation_kinds = (", "expect_followup=True",
          "expect_followup = True", "choice_kinds = (")
#: A module that parks a question (its answer comes back through the router).
_PARKS = ("request_confirmation(", "confirmation_kinds = (")

CONFIRM_OPENERS = ("should i", "do you want")
# Questions whose answer is a name, a choice, an amount or a fact.
_WH = r"what|what's|which|who|who's|whose|where|when|how|why"
_FACT = r"is|are|was|were|did|do|does|has|have"
_ALLOWED_RE = re.compile(
    rf"^(?:{'|'.join(re.escape(o) for o in CONFIRM_OPENERS)})\b|^(?:{_WH}|{_FACT})\b",
    re.IGNORECASE,
)
# Asking leave to act in any words but the allowed ones, or elliptically.
_PERMISSION_RE = re.compile(
    r"^(?:can|could|may|shall|would) (?:i|you)\b|^is (?:that|it) (?:ok|okay|alright|all right)\b"
    r"|^want me to\b",
    re.IGNORECASE,
)
# Strings that are not spoken text: regular expressions and the like.
_NOT_SPOKEN_RE = re.compile(r"\(\?|\?\)|\\[a-z]|\[|\||^\^")
_WORDS_RE = re.compile(r"[A-Za-z]{2,} [A-Za-z]")
_PLACEHOLDER = "Alex"
# A question mark inside a quoted line ("say 'Good morning X, what's on
# today?' like you would at breakfast") is not the house's question.
_QUOTED_Q_RE = re.compile(r"\?[\"'”’]")

#: Modules that park a question but whose questions need no cue: every
#: question they park is an open one the wh-word already asks ("What
#: should I announce?"), or is answered by a "Say …" line of its own.
_NO_CUE_NEEDED: dict[str, str] = {
    "domovoi/handlers/dropin.py": "its question is said by domovoi/streaming.py (prompt_dropin), cue and all",
    "domovoi/handlers/voice_notes.py": (
        "its one question, 'What should I note down?', is open: the answer is the note itself, "
        "asked through ask_detail.ask (UTIL-09)"
    ),
    "domovoi/handlers/music.py": "its questions are asked by music_choice.py / music_rooms.py, cue and all",
    "domovoi/handlers/memory.py": (
        "the memory offer is asked by router.py (cue added there); its own question, "
        "'What should I forget? Say which thing, …', carries its cue"
    ),
}


def _modules(markers: tuple[str, ...]) -> list[Path]:
    out = []
    for root in _ROOTS:
        for p in sorted(root.rglob("*.py")):
            rel = p.relative_to(REPO).as_posix()
            if "/tests/" in rel or rel.startswith("domovoi/sdk/"):
                continue
            src = p.read_text(encoding="utf-8")
            if any(m in src for m in markers):
                out.append(p)
    return out


def _docstrings(tree: ast.AST) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                ids.add(id(body[0].value))
    return ids


def _text(node: ast.AST) -> str | None:
    """The literal text of a string node, placeholders filled in."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            str(v.value) if isinstance(v, ast.Constant) else _PLACEHOLDER for v in node.values
        )
    return None


def _strings(tree: ast.AST):
    skip = _docstrings(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            skip.update(id(v) for v in node.values)
    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        t = _text(node)
        if t is not None:
            yield node.lineno, t


def _spoken(text: str) -> str:
    return text.replace("%s", _PLACEHOLDER).replace("%d", "2").strip()


def _final_sentence(text: str) -> str:
    """The last question of ``text`` (ending in "?"), without its lead-in."""
    text = _spoken(text)
    body = text[:-1]
    cut = max(body.rfind(". "), body.rfind("! "), body.rfind("? "))
    last = (body[cut + 2:] if cut >= 0 else body).strip()
    # "By the way, was that you, Alex?": the lead-in is not the question.
    last = re.sub(r"^(?:by the way|okay|ok|also|and|so|got it|sure|thanks),\s*", "", last, flags=re.I)
    # "{statement} {have} Should I …?": placeholders that are whole
    # sentences of their own.
    last = re.sub(rf"^(?:{_PLACEHOLDER}\s+)+(?=[A-Z])", "", last)
    return last.strip(" \"'—-")


def allowed(last: str) -> bool:
    return bool(_ALLOWED_RE.match(last)) and not _PERMISSION_RE.match(last)


def after_question(text: str) -> str:
    """What follows the text's last question mark ("" when it ends on it)."""
    text = _QUOTED_Q_RE.sub("", _spoken(text))
    at = text.rfind("?")
    return text[at + 1:].strip() if at >= 0 else ""


def question_last(text: str) -> bool:
    """Nothing after the question but an answer cue ("Say …")."""
    rest = after_question(text)
    return not rest or rest.startswith(("Say ", _PLACEHOLDER))


def offending_questions() -> list[str]:
    bad = []
    for path in _modules(_WAITS):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = path.relative_to(REPO).as_posix()
        for line, text in _strings(tree):
            t = text.strip()
            if "?" not in t or _NOT_SPOKEN_RE.search(t) or not _WORDS_RE.search(t):
                continue
            if t.endswith("?") and not allowed(_final_sentence(t)):
                bad.append(f"{rel}:{line}: {t!r} (not a clear question)")
            elif not question_last(t):
                bad.append(f"{rel}:{line}: {t!r} (the question isn't last)")
    return bad


def modules_without_cue() -> list[str]:
    bad = []
    for path in _modules(_PARKS):
        rel = path.relative_to(REPO).as_posix()
        if rel in _NO_CUE_NEEDED or rel == "domovoi/confirmations.py":
            continue
        src = path.read_text(encoding="utf-8")
        if re.search(r"\basking\.(?:ask\(|YES_NO|HOW_LONG|A_TIME)", src) or "Say yes" in src:
            continue
        bad.append(rel)
    return bad


def test_waiting_questions_are_clear_and_last():
    bad = offending_questions()
    assert not bad, (
        "A question the house waits on is either not a clear question (a "
        "declarative with '?', 'Want me to …?', or asking leave in other "
        "words) or not the last thing said. Piper reads it flat, so the ask "
        "must be its own final sentence: 'Should I …', 'Do you want …', a "
        "wh-question or a fact question, with only an answer cue ('Say yes "
        "or no.') after it (domovoi/asking.py):\n" + "\n".join(bad)
    )


def test_every_module_that_parks_a_question_adds_the_voice_cue():
    bad = modules_without_cue()
    assert not bad, (
        "These modules park a question but never add a voice answer cue. Pass "
        "the prompt through domovoi.asking.ask(ctx, text, cue) (voice adds "
        "'Say yes or no.', typed keeps the question alone), or list the "
        "module in _NO_CUE_NEEDED with the reason:\n" + "\n".join(bad)
    )


def test_the_scan_finds_the_question_modules():
    # Guards against the scan silently finding nothing.
    waits = {p.name for p in _modules(_WAITS)}
    assert {"lists.py", "printing.py", "router.py", "friend_houses.py", "radio.py", "intercom.py",
            "timer.py", "voice_profile.py", "music_choice.py", "news.py", "documents.py"} <= waits
    parks = {p.name for p in _modules(_PARKS)}
    assert {"intercom.py", "music_rooms.py", "radio.py", "ask_detail.py"} <= parks


def test_rule_examples():
    for s in ("That deletes the grocery list. Should I delete it?",
              "Do you want the full article?",
              "Do you want me to read it?",
              "By the way, was that you, Alex?",
              "Your message to Alex says: hi there. Should I send it?",
              "I'll say a joke in every room. Should I go ahead?",
              "Here's the announcement: I'm on my way. Should I send it to every room?",
              "Which one?"):
        assert allowed(_final_sentence(s)), s
    for s in ("Delete the grocery list?", "Print it?", "Can I delete it?",
              "The kitchen wants to drop in. Is that okay?",
              "I'd need the internet — want me to check?",
              "Want me to send the steps to your phone?",
              "Tell everyone a joke?",
              'Announce "I\'m on my way" to every room?'):
        assert not allowed(_final_sentence(s)), s
    for s in ("Should I go ahead? Say yes or no.", "Which document? Say read me and its name.",
              "Thanks — one more: say 'Good morning Alex, what's on today?' like you would."):
        assert question_last(s), s
    for s in ("Tell everyone a joke? I'll say it in every room.",
              "Did you mean Sam? I already know someone called Sam.",
              "Want me to learn your voice better here? It takes about a minute."):
        assert not question_last(s), s


# ─── domovoi/asking.py ─────────────────────────────────────────────────────

_VOICE = SimpleNamespace(trigger="wake_word")
_TYPED = SimpleNamespace(trigger="typed")


def test_voice_hears_the_cue_typed_does_not():
    q = "I'll say a joke in every room. Should I go ahead?"
    assert asking.ask(_VOICE, q) == q + " Say yes or no."
    assert asking.ask(SimpleNamespace(trigger="followup"), q).endswith("Say yes or no.")
    assert asking.ask(None, q).endswith("Say yes or no.")
    assert asking.ask(_TYPED, q) == q
    assert asking.ask(_VOICE, "How long should the timer be?", asking.HOW_LONG).endswith("Say a time, like ten minutes.")
    assert asking.ask(_VOICE, q, "") == q


def test_pick_cues():
    assert asking.pick_cue(1) == asking.YES_NO
    assert asking.pick_cue(2) == "Say the first or the second."
    assert asking.pick_cue(3) == "Say the first, the second, or the third."
    assert asking.pick_cue(5).startswith("Say which one")


def test_asks_yes_no():
    for s in ("Should I delete your grocery list?", "Should I delete your grocery list? Say yes or no.",
              "That's 2 pages. Should I print it?", "Did you mean Glass Harbor?",
              "Nice to meet you, Jo. That's J, O. Did I get that right?",
              "Answer. By the way, was that you, Sam?"):
        assert asking.asks_yes_no(s), s
    for s in ("Did you mean Glass Harbor, or Velvet Kites?", "What should I announce?",
              "Which one should I print? Say the first or the second.", "Okay.",
              "Do you want the whole thing, or just the start?"):
        assert not asking.asks_yes_no(s), s


def test_a_yes_no_reply_row_carries_yes_no_for_the_chat_buttons():
    """The web chat shows Yes / No under a reply whose stats say yes_no
    (web/static/chat.jsx); an open question gets no buttons."""
    import time

    from domovoi import phone_voice
    from domovoi.models import Response

    def stats(text: str, followup: bool = True) -> dict:
        return phone_voice._turn_stats({}, time.perf_counter(), "action",
                                       Response(text=text, expect_followup=followup), None)

    assert stats("I'll say a joke in every room. Should I go ahead?")["yes_no"] is True
    assert stats("Should I delete your camping list? Say yes or no.")["yes_no"] is True
    assert "yes_no" not in stats("What should I announce?")
    assert "yes_no" not in stats("Should I delete your camping list?", followup=False)


if __name__ == "__main__":
    print("\n".join(offending_questions() + modules_without_cue()))


def test_an_answer_cue_never_asks_again() -> None:
    """A cue follows a question that already asks: it says how to answer,
    never the question again ("How long should the timer be? Say how
    long?" was heard on a live satellite). Every cue is a plain sentence;
    the open questions' cues give an example."""
    import ast

    cues = [asking.YES_NO, asking.HOW_LONG, asking.A_TIME, *(asking.pick_cue(n) for n in range(1, 5))]
    for root in (REPO / "domovoi" / "handlers", REPO / "domovoi"):
        for path in root.glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "ask" and len(node.args) == 3
                        and isinstance(node.args[2], ast.Constant) and isinstance(node.args[2].value, str)):
                    cues.append(node.args[2].value)
    for cue in cues:
        assert cue.endswith(".") and "?" not in cue, cue
        if cue.lower().startswith(("say how", "say what", "say which", "say when")):
            assert ", like " in cue, cue   # restates the question unless it gives an example
    assert "like" in asking.HOW_LONG and "like" in asking.A_TIME

