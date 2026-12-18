"""RoutinesHandler: start a routine by voice or typed chat (1.6.0).

"Goodnight", "bedtime" (a routine's own phrase), "run goodnight", "start
the goodnight routine". The words come from the household's routines
(domovoi/routines/triggers.py): the two fast paths that name a routine are
compiled from that table and match whole utterances only, so nothing else
anyone says is ever taken. "run/start the X routine" with the word
"routine" is the one open path: it answers when there's no such routine,
instead of leaving the words to a model.

Band 905, the last band: every command the house already has (and every
plugin's, band 900 included) is tried first, so a routine can never shadow
one. The Routines page also refuses a phrase that is already a command.

Who may run one: the household, the same as pressing its button: anyone
in a room, and a typed chat from a household device. A guest's typed turn
(``Context.guest``, the chat hop's ``admin_auth.request_is_guest``) is
refused with a plain line. Making and changing routines is an admin's
(domovoi/routines/routes.py).

The routine runs inside the turn (domovoi/routines/runner.py); the reply
is what it had to say in this room (today's calendar, an announcement for
"the room I'm in") and a short line on how it went. Fully local.
"""

from __future__ import annotations

import re

from sqlalchemy.ext.asyncio import AsyncSession

from domovoi.handlers.base import FastPath, Handler, HandlerDisplay
from domovoi.models import Context, Intent, Response
from domovoi.routines import triggers

#: "run the X routine" / "start my X routine": the word "routine" makes it
#: a question about routines even when X isn't one.
_NAMED_RE = re.compile(r"^(?:run|start)\s+(?:the\s+|my\s+|our\s+)?(?P<name>.+?)\s+routine$")

NO_SUCH = "I don't have a routine called {name}. An admin can make one on the Routines page."
NOT_HERE = "Routines aren't available here."
#: A guest's typed "goodnight": the household runs routines.
GUEST_REFUSED = "Only the household can run routines, so I didn't run {name}."


class RoutinesHandler(Handler):
    name = "routines"
    # band rationale: the LAST core band (after the media-provider plugin's
    # greedy find at 900): a routine's words are the household's own, so
    # any command the house or a plugin already has wins over them. Every
    # path is anchored on a routine's exact name or phrase, or on the word
    # "routine", so nothing is poached from a later band.
    priority_band = 905
    display = HandlerDisplay(label="Routines", tone="device")
    example_phrases = ("start the goodnight routine", "run the bedtime routine")
    requires_network = "no"

    tool_schema = {
        "name": "routines",
        "description": (
            "Start one of the household's routines by its name. Takes the "
            "routine's name."
        ),
        "parameters": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    }

    def __init__(self) -> None:
        self.fast_paths: list[FastPath] = []
        self.rebuild_fast_paths()

    def rebuild_fast_paths(self) -> None:
        """Recompile the paths from the trigger table (in place: the router
        and the registry hold this list)."""
        self.fast_paths[:] = [
            FastPath(triggers.bare_pattern(), RoutinesHandler._from_phrase),
            FastPath(triggers.run_pattern(), RoutinesHandler._from_phrase),
            FastPath(_NAMED_RE, RoutinesHandler._from_named),
        ]

    def offers_tool(self, transcript: str) -> bool:
        # Never offered to the tool model: a routine starts on its exact
        # words only, so a model's guess never runs one.
        return False

    async def execute(self, intent: Intent, ctx: Context, session: AsyncSession) -> Response:
        entry = triggers.lookup(intent.transcript)
        if entry is None:
            return self._reply(ctx, NO_SUCH.format(name=intent.transcript.strip() or "that"))
        return await self._run(entry.routine_id, entry.name, ctx)

    async def execute_from_tool(self, args: dict, ctx: Context, session: AsyncSession) -> Response | None:
        return None

    async def _from_phrase(self, m: re.Match[str], ctx: Context, session: AsyncSession) -> Response | None:
        entry = triggers.lookup(m.group("routine"))
        if entry is None:
            return None
        return await self._run(entry.routine_id, entry.name, ctx)

    async def _from_named(self, m: re.Match[str], ctx: Context, session: AsyncSession) -> Response:
        said = m.group("name")
        entry = triggers.lookup(said)
        if entry is None:
            return self._reply(ctx, NO_SUCH.format(name=said))
        return await self._run(entry.routine_id, entry.name, ctx)

    def _reply(self, ctx: Context, text: str) -> Response:
        return Response(text=text, session_id=ctx.session_id, matched_handler=self.name)

    async def _run(self, routine_id: int, name: str, ctx: Context) -> Response:
        from domovoi.routines import runner, store

        routine = await store.get(routine_id)
        if routine is None or not routine.get("enabled"):
            return self._reply(ctx, NO_SUCH.format(name=name))
        if ctx.guest and ctx.trigger == "typed":
            # The chat's guest (no household credential): routines are the
            # household's to run, as Run now's device tier says. Voice in a
            # room is never a guest's (house_facts.voice_turn_is_guest).
            return self._reply(ctx, GUEST_REFUSED.format(name=routine["name"]))
        trigger = "typed" if ctx.trigger == "typed" else "voice"
        outcome = await runner.run(
            routine, app=ctx.app, trigger=trigger,
            origin_room=ctx.satellite_room_id if trigger == "voice" else None,
            online=ctx.online,
        )
        return self._reply(ctx, runner.spoken_summary(routine["name"], outcome))
