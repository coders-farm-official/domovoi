"""CookingHandler — cooking mode in a room (1.6.0, plan item 6).

"Let's cook banana bread" (or "start cooking …", "help me cook …") finds
a saved recipe (Tools → Recipes, ``domovoi/recipes/store.py``) and reads
it one step at a time. While that session is going
(``domovoi/recipes/cooking.py``: one per room for a room's own turns, one
per chat for typed turns and a phone's own voice turns):

* "next" / "what's next" / "go on", "repeat" / "say that again" /
  "what step am I on", "go back" / "previous step", "start over",
  "step 3", "how many steps are left";
* "what are the ingredients", "how much flour" / "how many eggs" (read
  from the recipe's own lines, never worked out), "how many does it
  serve";
* "stop cooking" ends it.

A step that names a time ("bake for 25 minutes") ends with an offer:
"Should I set a 25 minute timer? Say yes or no." A yes sets an ordinary
timer through the timer handler (``handlers/timer.py``), labelled with the
recipe, in this room.

The follow-ups are NOT fast paths: "next", "repeat", "go back" belong to
music and the repeat handler at any other time. The router asks
:func:`session_fast_path` before its fast paths, and it answers only while
this room (or this chat) has a session, so outside one nothing is taken
from anybody. The starts and "stop cooking" are ordinary fast paths, each
anchored on the word "cook"/"cooking".

Never a made-up recipe: only saved ones are cooked; a name that matches
none is answered with the names that are saved. Typed chat behaves the
same as voice (its replies keep the chat's next message for the house:
``expect_followup``).

Band 177: after calendar (175), before lists (178). Nothing earlier takes
"let's cook …" or "… cooking".
"""

from __future__ import annotations

import logging
import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from domovoi import asking
from domovoi.confirmations import PENDING_CONFIRMATION_KEY, request_confirmation
from domovoi.handlers.base import FastPath, Handler, HandlerDisplay
from domovoi.models import Context, Intent, Response
from domovoi.recipes import cooking
from domovoi.recipes.parse import step_duration

log = logging.getLogger(__name__)

TIMER_KIND = "core.cooking_timer"

_LEAD = r"(?:(?:ok(?:ay)?|alright|all right|so|right|now|hey)[, ]+)?"
_PLEASE = r"(?:,? please)?"

START_RE = re.compile(
    rf"^{_LEAD}(?:"
    r"(?:let'?s|let us|lets) (?:start |go |get )?cook(?:ing)?"
    r"|(?:start|begin|get) cooking"
    r"|(?:help|walk|talk) (?:me|us) (?:cook|through cooking)"
    r"|(?:i|we) (?:want|wanna|would like|'d like) to cook"
    r"|cooking mode(?: for)?"
    rf")(?: (?:the|my|our|some|a|an))? (?P<name>.{{1,120}}?)(?: (?:recipe|with me|with us|together|now|tonight|today))?{_PLEASE}$"
)
START_BARE_RE = re.compile(
    rf"^{_LEAD}(?:let'?s cook|let'?s start cooking|start cooking|cooking mode|start cooking mode"
    rf"|(?:help|walk) me cook){_PLEASE}$"
)
STOP_RE = re.compile(
    rf"^{_LEAD}(?:(?:stop|end|finish|quit|cancel|exit|close|leave) (?:the )?(?:cooking|recipe)(?: mode)?"
    r"|(?:i'?m|we'?re|i am|we are) (?:all )?(?:done|finished) cooking"
    rf"|(?:that's it|done),? (?:stop|end) cooking){_PLEASE}$"
)

# ── The session's own words (only while cooking: session_fast_path) ──────
NEXT_RE = re.compile(
    rf"^{_LEAD}(?:(?:done|got it|ready|and)[, ]+)?(?:next|next step|next one|(?:what'?s|what is) (?:the )?next(?: step)?"
    r"|go on|continue|keep going|(?:go|move|skip) (?:on )?to the next(?: step)?|move on|then what"
    rf"|what now|what do (?:i|we) do (?:next|now)|and then){_PLEASE}$"
)
REPEAT_RE = re.compile(
    rf"^{_LEAD}(?:repeat(?: (?:that|it|the step|this step|the last step|again))?"
    r"|say (?:that|it) again|(?:read|tell me) (?:that|the|this) step again|again"
    r"|what (?:was|is|'s) (?:that|the|this) step(?: again)?|what was that|come again|pardon"
    rf"|what step (?:am i|are we) on|where (?:am i|are we)|read (?:that|it) again){_PLEASE}$"
)
BACK_RE = re.compile(
    rf"^{_LEAD}(?:go back(?: (?:a|one) step)?|back|previous|previous step|back (?:a|one) step|step back"
    rf"|(?:go to |read )?the (?:previous|step before)(?: step)?|what was the (?:previous|step before)(?: step)?){_PLEASE}$"
)
FIRST_RE = re.compile(
    rf"^{_LEAD}(?:start over|start again|from the (?:top|beginning|start)|go (?:back )?to the (?:first step|beginning|start)"
    rf"|(?:read )?the first step){_PLEASE}$"
)
_STEP_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20,
}
STEP_N_RE = re.compile(
    rf"^{_LEAD}(?:(?:go|skip|jump) (?:back )?to |read (?:me )?)?step (?:number )?(?P<n>\d{{1,3}}|"
    + "|".join(_STEP_NUMBERS) + rf"){_PLEASE}$"
)
STEPS_LEFT_RE = re.compile(
    rf"^{_LEAD}how many (?:more )?steps(?: are)?(?: there| left| to go| in (?:it|this|the recipe))?{_PLEASE}$")
INGREDIENTS_RE = re.compile(
    rf"^{_LEAD}(?:what are the ingredients(?: again)?|what (?:were|are) the ingredients again"
    r"|(?:read|list|tell|give) (?:me |us )?(?:the |all the )?ingredients(?: again)?"
    r"|what do (?:i|we) need(?: for (?:it|this))?|what ingredients do (?:i|we) need"
    rf"|(?:the )?ingredients(?: list)?|what goes in (?:it|this|there)){_PLEASE}$"
)
SERVES_RE = re.compile(
    rf"^{_LEAD}(?:how many (?:people )?does (?:it|this|the recipe) (?:serve|feed|make)"
    rf"|how many servings(?: (?:is it|does it make|are there))?|how much does (?:it|this) make){_PLEASE}$"
)
HOW_MUCH_RE = re.compile(
    rf"^{_LEAD}how (?:much|many) (?P<what>[a-z][a-z' -]{{0,60}}?)"
    r"(?: (?:do|did|should|does) (?:i|we|it|the recipe) (?:need|use|add|put in|take|call for|want|have))?"
    rf"(?: again)?(?: (?:in|for) (?:it|this|the recipe|that))?{_PLEASE}$"
)
# "how much time is left on the timer", "how many minutes": the timer's, never ours.
_NOT_AN_INGREDIENT_RE = re.compile(
    r"\b(?:time|timers?|minutes?|seconds?|hours?|left|long|steps?|is|are|was|were|will|would|does|do|of)\b"
)
_STOP_WORDS = frozenset({"the", "a", "an", "of", "some", "my", "our", "do", "i", "we", "need", "use",
                         "it", "in", "for", "this", "that", "recipe", "and"})

NONE_SAVED = ("There are no recipes saved yet. Add one on the Recipes page under Tools, "
              "from a link or by typing it in.")
NOT_COOKING = "We're not cooking anything right now."
WHICH = "Which recipe should we cook? Say \"let's cook\", then its name."


def _join(names: list[str]) -> str:
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


_LINK_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)


def _say(text: str) -> str:
    """A reply as speech. Text out of a web page can hold links (R8-RECIPES-2):
    ``[text](address)`` is reduced to its text by the speech cleaner, and a
    bare address becomes "a link", so the typed chat (which turns addresses
    into live links) never shows one in the house's own voice."""
    from domovoi.speech_sanitize import sanitize_for_speech

    return _LINK_RE.sub("a link", sanitize_for_speech(text))


def _singular(w: str) -> str:
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith("oes") and len(w) > 4:
        return w[:-2]
    if w.endswith("s") and not w.endswith("ss") and len(w) > 3:
        return w[:-1]
    return w


def _words(s: str) -> list[str]:
    return [_singular(w) for w in re.findall(r"[a-z]+", s.lower()) if w not in _STOP_WORDS]


def ingredient_lines(ingredients: list[str], what: str) -> list[str]:
    """The ingredient lines that name ``what`` ("flour" → "2 cups flour"):
    lines holding every word first, else any of them."""
    want = _words(what)
    if not want:
        return []
    lines = [(line, set(_words(line))) for line in ingredients]
    every = [line for line, ws in lines if all(w in ws for w in want)]
    if every:
        return every
    return [line for line, ws in lines if any(w in ws for w in want)]


class CookingHandler(Handler):
    name = "cooking"
    # band rationale: after calendar (175), before lists (178). Every path
    # is anchored on "cook"/"cooking"; the session's own words ("next",
    # "repeat") are not fast paths at all (session_fast_path).
    priority_band = 177
    display = HandlerDisplay(label="Cooking", tone="info")
    example_phrases = ("let's cook banana bread", "start cooking pancakes", "stop cooking")
    requires_network = "no"
    confirmation_kinds = (TIMER_KIND,)
    # A reply that isn't yes or no ("how much flour?") is the session's own
    # question, never "Sorry, I didn't catch that."
    asks_again_itself = True

    tool_schema = {
        "name": "cooking",
        "description": "Read a saved recipe step by step.",
        "parameters": {"type": "object", "properties": {"recipe": {"type": "string"}}, "required": []},
    }

    def __init__(self) -> None:
        self.fast_paths = [
            FastPath(STOP_RE, CookingHandler._stop_from_match),
            FastPath(START_BARE_RE, CookingHandler._which_from_match),
            FastPath(START_RE, CookingHandler._start_from_match),
        ]
        # Tried by the router only while a session is going (see the module note).
        self.session_paths = [
            # "I'm done cooking" is ours with or without a session: the
            # self-introduction (voice_profile, band 110) refuses "done …"
            # as a name, so outside one the fast path above answers
            # NOT_COOKING.
            FastPath(STOP_RE, CookingHandler._stop_from_match),
            FastPath(NEXT_RE, CookingHandler._next),
            FastPath(REPEAT_RE, CookingHandler._repeat),
            FastPath(BACK_RE, CookingHandler._back),
            FastPath(FIRST_RE, CookingHandler._first),
            FastPath(STEP_N_RE, CookingHandler._step_n),
            FastPath(STEPS_LEFT_RE, CookingHandler._steps_left),
            FastPath(INGREDIENTS_RE, CookingHandler._ingredients),
            FastPath(SERVES_RE, CookingHandler._serves),
            FastPath(HOW_MUCH_RE, CookingHandler._how_much),
        ]

    def offers_tool(self, transcript: str) -> bool:
        # Never offered to the tool model: cooking starts on its own words,
        # and the session's follow-ups never reach the model.
        return False

    # ─── plumbing ────────────────────────────────────────────────────────

    @staticmethod
    def room_turn(ctx: Context) -> bool:
        return bool(ctx.room_id) and not ctx.from_phone and not asking.typed(ctx)

    @classmethod
    def key(cls, ctx: Context) -> str | None:
        return cooking.key_for(room_id=ctx.room_id, session_id=ctx.session_id, room_turn=cls.room_turn(ctx))

    def _reply(self, ctx: Context, text: str, *, ask: bool = False, in_session: bool = False) -> Response:
        # A typed chat keeps its next message for the house while cooking.
        follow = ask or (in_session and asking.typed(ctx))
        return Response(text=text, session_id=ctx.session_id, matched_handler=self.name,
                        expect_followup=follow)

    async def _clear_my_question(self, ctx: Context, session: AsyncSession) -> None:
        """Drop an unanswered timer offer from an earlier step."""
        if ctx.session_id is None or not isinstance(session, AsyncSession):
            return
        from domovoi.db.repositories import SessionRepository

        try:
            repo = SessionRepository(session)
            pending = (await repo.get_context(ctx.session_id) or {}).get(PENDING_CONFIRMATION_KEY)
            if isinstance(pending, dict) and pending.get("kind") == TIMER_KIND:
                await repo.set_context_key(ctx.session_id, PENDING_CONFIRMATION_KEY, None)
        except Exception as e:  # noqa: BLE001 — a stale offer is harmless
            log.debug("cooking: couldn't clear the timer offer: %s", type(e).__name__)

    async def _read_step(self, ctx: Context, session: AsyncSession, sess: cooking.CookingSession, *,
                         lead: str = "") -> Response:
        step = sess.step
        if step is None:
            return self._reply(ctx, f"{lead}{sess.title} has no steps.".strip(), in_session=True)
        n, total = sess.index + 1, len(sess.steps)
        section = step.get("section")
        prev = sess.steps[sess.index - 1].get("section") if sess.index > 0 else None
        head = f"Step {n} of {total}"
        if section and section != prev:
            head += f", {section}"
        text = f"{lead}{head}: {step['text']}"
        if not text.rstrip().endswith((".", "!", "?")):
            text = text.rstrip() + "."
        if n == total:
            text += " That's the last step."
        secs = step_duration(step["text"])
        if secs and ctx.session_id is not None and ctx.answerable:
            from domovoi.handlers.timer import duration_adjective

            question = f"Should I set a {duration_adjective(secs)} timer?"
            await request_confirmation(session, ctx.session_id, kind=TIMER_KIND, handler=self.name,
                                       data={"seconds": secs, "label": sess.title[:60]}, prompt=question)
            return self._reply(ctx, _say(asking.ask(ctx, f"{text} {question}", asking.YES_NO)), ask=True,
                               in_session=True)
        await self._clear_my_question(ctx, session)
        return self._reply(ctx, _say(text), in_session=True)

    def _session(self, ctx: Context) -> cooking.CookingSession | None:
        return cooking.get(self.key(ctx))

    # ─── starting and stopping ───────────────────────────────────────────

    async def _which_from_match(self, m, ctx: Context, session: AsyncSession) -> Response:
        names = await self._saved_names()
        if not names:
            return self._reply(ctx, NONE_SAVED)
        return self._reply(ctx, f"You have {_join(names)}. {WHICH}")

    @staticmethod
    async def _saved_names(limit: int = 5) -> list[str]:
        from domovoi.db.session import session_scope
        from domovoi.recipes import store

        async with session_scope() as s:
            rows, _ = await store.list_recipes(s, limit=limit)
        return [r["title"] for r in rows]

    async def _start_from_match(self, m, ctx: Context, session: AsyncSession) -> Response:
        return await self.start(ctx, session, m.group("name"))

    async def start(self, ctx: Context, session: AsyncSession, said_name: str) -> Response:
        from domovoi.db.session import session_scope
        from domovoi.recipes import store

        key = self.key(ctx)
        if key is None:
            return self._reply(ctx, "I can only cook along in a room or a chat.")
        async with session_scope() as s:
            found = await store.find_by_name(s, said_name)
        if not found:
            names = await self._saved_names()
            if not names:
                return self._reply(ctx, NONE_SAVED)
            return self._reply(ctx, _say(
                f"I don't have a recipe called {said_name.strip()}. You have {_join(names)}. {WHICH}"))
        exact = [r for r in found if r.get("title") and store.name_key(r["title"]) == store.name_key(said_name)]
        titles = list(dict.fromkeys(r["title"] for r in found))
        if not exact and len(titles) > 1:
            return self._reply(ctx, _say(f"I have {_join(titles[:4])}. {WHICH}"))
        recipe = (exact or found)[0]
        if not recipe.get("steps"):
            return self._reply(ctx, _say(f"{recipe['title']} has no steps saved. Add them on the Recipes page."))
        sess = cooking.start(key, recipe, room_id=ctx.satellite_room_id if self.room_turn(ctx) else None,
                             app=ctx.app)
        n_ing = len(sess.ingredients)
        lead = f"Let's cook {sess.title}. "
        if n_ing:
            lead += f"It has {n_ing} ingredient{'s' if n_ing != 1 else ''}; ask \"what are the ingredients\" any time. "
        lead += "Say \"next\" for each step. "
        return await self._read_step(ctx, session, sess, lead=lead)

    async def _stop_from_match(self, m, ctx: Context, session: AsyncSession) -> Response:
        sess = cooking.end(self.key(ctx), app=ctx.app)
        if sess is None:
            return self._reply(ctx, NOT_COOKING)
        await self._clear_my_question(ctx, session)
        return self._reply(ctx, _say(f"OK, I've stopped cooking {sess.title}. Enjoy!"))

    # ─── the session's follow-ups ────────────────────────────────────────

    async def _next(self, m, ctx: Context, session: AsyncSession) -> Response | None:
        sess = self._session(ctx)
        if sess is None:
            return None
        if sess.index + 1 >= len(sess.steps):
            cooking.touch(sess)
            return self._reply(ctx, _say(
                f"That was the last step of {sess.title}. Say \"stop cooking\" when you're done, "
                "or \"go back\" to hear a step again."), in_session=True)
        sess.index += 1
        cooking.touch(sess, app=ctx.app, moved=True)
        return await self._read_step(ctx, session, sess)

    async def _repeat(self, m, ctx: Context, session: AsyncSession) -> Response | None:
        sess = self._session(ctx)
        if sess is None:
            return None
        cooking.touch(sess)
        return await self._read_step(ctx, session, sess)

    async def _back(self, m, ctx: Context, session: AsyncSession) -> Response | None:
        sess = self._session(ctx)
        if sess is None:
            return None
        if sess.index == 0:
            cooking.touch(sess)
            return await self._read_step(ctx, session, sess, lead="This is the first step. ")
        sess.index -= 1
        cooking.touch(sess, app=ctx.app, moved=True)
        return await self._read_step(ctx, session, sess)

    async def _first(self, m, ctx: Context, session: AsyncSession) -> Response | None:
        sess = self._session(ctx)
        if sess is None:
            return None
        sess.index = 0
        cooking.touch(sess, app=ctx.app, moved=True)
        return await self._read_step(ctx, session, sess)

    async def _step_n(self, m, ctx: Context, session: AsyncSession) -> Response | None:
        sess = self._session(ctx)
        if sess is None:
            return None
        raw = m.group("n")
        n = int(raw) if raw.isdigit() else _STEP_NUMBERS.get(raw, 0)
        if not 1 <= n <= len(sess.steps):
            cooking.touch(sess)
            return self._reply(ctx, f"{sess.title} has {len(sess.steps)} steps.", in_session=True)
        sess.index = n - 1
        cooking.touch(sess, app=ctx.app, moved=True)
        return await self._read_step(ctx, session, sess)

    async def _steps_left(self, m, ctx: Context, session: AsyncSession) -> Response | None:
        sess = self._session(ctx)
        if sess is None:
            return None
        cooking.touch(sess)
        total, left = len(sess.steps), len(sess.steps) - sess.index - 1
        if left <= 0:
            text = f"This is the last of {total} steps."
        else:
            text = f"You're on step {sess.index + 1} of {total}: {left} more to go."
        return self._reply(ctx, text, in_session=True)

    async def _ingredients(self, m, ctx: Context, session: AsyncSession) -> Response | None:
        sess = self._session(ctx)
        if sess is None:
            return None
        cooking.touch(sess)
        if not sess.ingredients:
            return self._reply(ctx, _say(f"{sess.title} has no ingredients saved."), in_session=True)
        n = len(sess.ingredients)
        text = f"{sess.title} needs {n} ingredient{'s' if n != 1 else ''}: " + "; ".join(sess.ingredients) + "."
        return self._reply(ctx, _say(text), in_session=True)

    async def _serves(self, m, ctx: Context, session: AsyncSession) -> Response | None:
        sess = self._session(ctx)
        if sess is None:
            return None
        cooking.touch(sess)
        from domovoi.db.session import session_scope
        from domovoi.recipes import store

        async with session_scope() as s:
            row = await store.get_recipe(s, sess.recipe_id)
        servings = (row or {}).get("servings")
        if not servings:
            return self._reply(ctx, _say(f"{sess.title} doesn't say how many it serves."), in_session=True)
        return self._reply(ctx, _say(f"{sess.title} makes {servings}."), in_session=True)

    async def _how_much(self, m, ctx: Context, session: AsyncSession) -> Response | None:
        sess = self._session(ctx)
        if sess is None:
            return None
        what = m.group("what").strip()
        cooking.touch(sess)
        lines = ingredient_lines(sess.ingredients, what)
        if not lines:
            return self._reply(ctx, _say(f"{sess.title} doesn't list {what}."), in_session=True)
        return self._reply(ctx, _say("; ".join(lines[:4]) + "."), in_session=True)

    # ─── the rest of the Handler contract ────────────────────────────────

    async def execute(self, intent: Intent, ctx: Context, session: AsyncSession) -> Response:
        return self._reply(ctx, WHICH)

    async def execute_from_tool(self, args: dict, ctx: Context, session: AsyncSession) -> Response | None:
        return None

    async def handle_confirmation(self, kind: str, data: dict, affirmative: bool, ctx: Context,
                                  session: AsyncSession) -> Response:
        in_session = cooking.get(self.key(ctx)) is not None
        if kind != TIMER_KIND or not affirmative:
            return self._reply(ctx, "OK.", in_session=in_session)
        from domovoi.handlers import HANDLER_BY_NAME

        try:
            secs = int(data.get("seconds") or 0)
        except (TypeError, ValueError):
            secs = 0
        timer = HANDLER_BY_NAME.get("timer")
        if secs <= 0 or timer is None:
            return self._reply(ctx, "OK.", in_session=in_session)
        label = str(data.get("label") or "").strip()[:60] or None
        out = await timer._create(duration_sec=secs, label=label, ctx=ctx, session=session)
        return self._reply(ctx, out.text, in_session=in_session)


def session_fast_path(transcript: str, ctx: Context) -> tuple[Handler, FastPath, re.Match[str]] | None:
    """The cooking session's own path for ``transcript`` ("next", "how much
    flour"), or None: always None when this room (or chat) isn't cooking,
    so every other turn routes exactly as it would without cooking mode.
    Called by the router before its fast paths, on the same text."""
    key = CookingHandler.key(ctx)
    if not cooking.active(key):
        return None
    from domovoi.handlers import HANDLER_BY_NAME

    handler: Any = HANDLER_BY_NAME.get("cooking")
    if handler is None:
        return None
    for fp in handler.session_paths:
        m = fp.pattern.match(transcript)
        if m is None:
            continue
        if fp.pattern is HOW_MUCH_RE and _NOT_AN_INGREDIENT_RE.search(m.group("what")):
            return None
        return handler, fp, m
    return None
