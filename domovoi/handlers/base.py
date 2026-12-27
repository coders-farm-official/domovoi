"""Handler contract — the formalized ABC every voice handler implements.

Core and plugin handlers share this exact surface (design §4.3/§4.3.1):

* ``priority_band`` (required, no default) replaces position-in-list
  ordering. Dispatch order is ascending band; ties break core-first,
  then plugin slug, then handler name — fully deterministic and free
  of registration-order dependence. See ``registry_sort_key``.
* ``display`` carries the human-facing metadata (label / tone / icon)
  that the web dashboard filters and the Android tone map render from.
  ``Handler.name`` itself stays a STABLE IDENTIFIER — it is what lands
  in ``intents_log.matched_handler`` / ``conversation_log`` and must
  never be renamed for cosmetic reasons (design §12).
* ``fast_paths`` holds :class:`FastPath` entries. Bare
  ``(pattern, method)`` tuples are accepted as sugar and normalized at
  registration (``normalize_fast_paths``); ``FastPath`` also supports
  2-tuple unpacking so tuple-style iteration keeps working.
* ``FastPath.early_commit`` opts a path in to ending a satellite's
  capture early when a transcript taken at a pause fully matches it
  (default never; see the field's note).
* ``handle_confirmation`` is ON the ABC (no more duck-typing). Kinds
  are declared in ``confirmation_kinds`` and namespaced — ``core.<kind>``
  for core handlers, ``<slug>.<kind>`` for plugins — so two features can
  never write colliding payload shapes into the single per-session
  pending-confirmation slot (design §4.7).

Offline-gate asymmetry (design §4.3, dossier §2.1 audit M4): the router
auto-invokes ``fallback_offline`` for ``requires_network == "yes"``
handlers while offline. ``"degraded"`` handlers are
NOT auto-fallen-back wholesale; instead each FastPath declares
``offline_ok`` (default True for degraded handlers) and the router
auto-falls-back only an ``offline_ok=False`` fast path.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterator, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from domovoi.models import Context, Intent, Response

# A fast path answers the turn — or returns None to DECLINE it: the router
# then routes the turn on (tool model, Q&A) as if the path had not matched.
# For a pattern that cannot tell its own turns from others by their words
# alone ("what else is X called" is a music-names question only when X is
# in the library). plan_route() and early commit still see the match.
FastPathMethod = Callable[
    ["Handler", re.Match[str], Context, AsyncSession], Awaitable["Response | None"]
]
RequiresNetwork = Literal["no", "degraded", "yes"]

# What a phone turn hears when it asks for a satellite's own setting — its
# Wi-Fi, its voice (owner decisions 2026-10-08: "refuse politely").
SATELLITE_SETTING_TEXT = (
    "That's a setting on the room device, so I can't change it from a phone. "
    "Ask Domovoi in that room instead."
)


def satellite_setting_refusal(handler_name: str, ctx: Context) -> Response:
    """The reply to a phone turn that reached a satellite-only command."""
    return Response(
        own_lines=[SATELLITE_SETTING_TEXT],    # a fixed line naming the assistant
        text=SATELLITE_SETTING_TEXT,
        session_id=ctx.session_id,
        matched_handler=handler_name,
    )


@dataclass(frozen=True)
class HandlerDisplay:
    """Human-facing metadata for a handler (design §4.3).

    ``label`` names the handler in web filters / the Android manual;
    ``tone`` is the UI tone slug (neutral|media|device|info|comms);
    ``icon`` is an optional asset path (plugins point into their
    ``web/static/``; core handlers usually leave it None).
    """

    label: str
    tone: str = "neutral"
    icon: str | None = None


EarlyCommitTier = Literal["A", "B"]


@dataclass(frozen=True)
class FastPath:
    """One anchored-regex dispatch entry.

    ``offline_ok`` is only meaningful for ``requires_network="degraded"``
    handlers: ``None`` there means the default True (path works offline);
    ``False`` marks a path the router must auto-fallback while offline.
    For "no"/"yes" handlers it MUST stay ``None`` — contract-checked in
    test_registry (and at plugin install time, design §13.2).

    ``early_commit`` opts the path in to ending a satellite's capture early
    (``domovoi/early_commit.py``): when a transcript taken at a pause fully
    matches this path, the core may stop listening after a short hold
    instead of the satellite's whole silence timeout — and whatever the
    person says after that hold is lost. ``None`` (the default) never.
    ``"A"`` (short hold) is for closed phrases nothing extends ("pause the
    music", "what's playing"); ``"B"`` (longer hold) for phrases a pause
    can split — a duration, a number, a clock question that an "in Tokyo"
    can follow — and every one-word transcript is held as ``"B"``
    whatever its path says. Never on a path with an open slot (``play
    (.+)``). Core handlers only: a plugin's tier is ignored.
    ``domovoi/tests/test_early_commit.py`` checks every tier against a
    corpus of real commands for a shorter prefix that means something else.
    """

    pattern: re.Pattern[str]
    method: FastPathMethod
    offline_ok: bool | None = None
    early_commit: EarlyCommitTier | None = None
    # Overrides the handler's ``needs_ai`` for this one path: False for a
    # path that only reads ("is my picture ready?") on a handler that
    # makes things with a model; None (the default) inherits it.
    needs_ai: bool | None = None

    def __iter__(self) -> Iterator[Any]:
        # 2-tuple unpacking sugar: `for pattern, method in handler.fast_paths`.
        yield self.pattern
        yield self.method


def as_fast_path(entry: FastPath | tuple[re.Pattern[str], FastPathMethod]) -> FastPath:
    """Normalize a fast-path entry — bare (pattern, method) tuples are
    accepted as declaration sugar and become FastPath here."""
    if isinstance(entry, FastPath):
        return entry
    pattern, method = entry
    return FastPath(pattern=pattern, method=method)


def normalize_fast_paths(handler: "Handler") -> None:
    """Normalize ``handler.fast_paths`` in place at registration time."""
    handler.fast_paths = [as_fast_path(e) for e in handler.fast_paths]


_EXAMPLE_PHRASE_RE = re.compile(r"[Ee]xamples?:\s*(.+)$")


def _description_examples(tool_schema: dict[str, Any]) -> list[str]:
    """The quoted phrases of a trailing "Example: 'a', 'b'." clause in a
    tool description - how a plugin written before ``example_phrases``
    (the bundled radio plugin) still lists its phrases."""
    description = str((tool_schema or {}).get("description") or "")
    m = _EXAMPLE_PHRASE_RE.search(description)
    if not m:
        return []
    tail = m.group(1)
    quoted = re.findall(r"['\"]([^'\"]+)['\"]", tail)
    if quoted:
        return quoted
    return [tail.strip().rstrip(".")] if tail.strip() else []


def example_phrases_of(handler: "Handler") -> list[str]:
    """What to say to use ``handler``: its own ``example_phrases``, else
    the "Example: '...'" clause of its tool description."""
    own = getattr(handler, "example_phrases", None) or ()
    if own:
        return [str(p) for p in own]
    return _description_examples(getattr(handler, "tool_schema", None) or {})


def registry_sort_key(handler: "Handler") -> tuple[int, int, str, str]:
    """Deterministic dispatch order (design §4.2): ascending band;
    tie-break core handlers before plugin handlers, then plugin slug
    ascending, then handler name ascending."""
    slug = getattr(handler, "plugin_slug", None)
    return (
        handler.priority_band,
        0 if slug is None else 1,
        slug or "",
        handler.name,
    )


class Handler(ABC):
    name: str                                  # == tool_schema["name"]; stable identifier (§12)
    priority_band: int                         # REQUIRED, no default — design §4.2 band table
    tool_schema: dict[str, Any]
    fast_paths: list[FastPath]                 # (pattern, method) tuples accepted as sugar
    requires_network: RequiresNetwork = "no"
    # What is said aloud has wake phrases in use left out of it (router.route).
    # Opting out is for fixed text of the house's own, and is listed in
    # tests/test_wake_own_words.py. ``own_words``: not filtered at all (lines
    # that explain the wake word, a password that has to be exact).
    # ``says_own_name``: the assistant's name is left in, nothing else.
    own_words: bool = False
    says_own_name: bool = False
    display: HandlerDisplay                    # REQUIRED — web filters + Android tone map
    # Namespaced confirmation kinds this handler can resume: "core.<kind>"
    # for core handlers, "<slug>.<kind>" for plugin handlers. The mediated
    # pending API (domovoi.confirmations) validates at set time; the router
    # dispatches only declared kinds.
    confirmation_kinds: tuple[str, ...] = ()
    # The confirmation kinds whose reply may be FREE TEXT, not just yes/no —
    # "did you mean X?" answered "no, play Y" or with a bare name. Must be a
    # subset of ``confirmation_kinds`` (checked in test_registry). For a
    # parked choice the router hands EVERY next reply to
    # ``handle_choice_reply`` first (domovoi.confirmations.CHOICE_PARKED
    # keeps that free for sessions without one). Plugin handlers may declare
    # them too since SDK 1.10 (contract-checked: a subset of their
    # confirmation_kinds, with handle_choice_reply overridden; read the
    # reply with domovoi.sdk.choices.parse_choice_reply).
    choice_kinds: tuple[str, ...] = ()
    # False: nothing of this handler runs on a turn said during a live
    # drop-in (Context.in_call) — it answers "That has to wait until the
    # drop-in is over" instead, and a question it parked is dropped
    # (router.call_refusal). For the voice-profile flows: what the mic hears
    # in a call may hold the other room's voice from this room's speaker.
    works_in_call: bool = True
    # Plugin handlers get their slug stamped by the plugin loader (C3);
    # None marks a core handler (used by the registry tie-break).
    plugin_slug: str | None = None
    # Tool-call actions this core handler takes beyond its schema's
    # ``action`` enum. Any other action is declined before
    # execute_from_tool (router.tool_action_offered), so a made-up one
    # never becomes "I don't know how to <action> ...".
    tool_action_aliases: tuple[str, ...] = ()
    # Exposed to conversational chat mode (#8) as a Letta-callable tool via the
    # proxy-tool bridge? Default off; a handler opts in only when its action fits
    # an ORGANIC conversational moment (e.g. play a song) rather than a
    # transactional command. Requires execute_from_tool + a usable tool_schema.
    # See letta_tools.build_chat_tool_sources + the /v1/admin/chat-tool endpoint.
    chat_exposed: bool = False
    # Everything this handler does is about the satellite the turn came
    # from (its Wi-Fi link, say). A turn from a phone (Context.from_phone)
    # never reaches it: the router answers SATELLITE_SETTING_TEXT instead.
    satellite_only: bool = False
    # What a person can say to use this handler: the user manual's feature
    # table, Home's first-run hint and the "what can you do" answer (GET
    # /v1/handlers ``example_phrases``, :func:`example_phrases_of`). Kept
    # OUT of ``tool_schema`` on purpose: the routing model reads every word
    # of a tool description, and example text there pulled other turns
    # towards the tool (the router-bait fixes took it out). Each core
    # phrase lands on its handler (domovoi/tests/test_example_phrases.py).
    example_phrases: tuple[str, ...] = ()
    # Nothing this handler's fast paths do changes the house: it only reads
    # or says something (the clock, the calculator, help). A command at the
    # start of a capture cut off at its cap in a loud room
    # (domovoi/loud_room.py) is answered at once for such a handler; for
    # every other one (plugins included, unless they say so) the room asks
    # "Should I ...?" first, unless the command is phrased as a question.
    read_only: bool = False
    # What this handler does IS a model's work (a plugin that makes
    # pictures on its own engine, not through this box's Ollama): while
    # the household's AI switch is off (domovoi/ai_features.py) the router
    # answers its turns with ``ai_features.off_feature_line`` and its code
    # never runs. A fast path can say otherwise (``FastPath.needs_ai``).
    # Plugins declare it in the manifest too ([[handlers]] needs_ai).
    needs_ai: bool = False

    @abstractmethod
    async def execute(self, intent: Intent, ctx: Context, session: AsyncSession) -> Response:
        ...

    async def execute_from_tool(
        self, args: dict[str, Any], ctx: Context, session: AsyncSession
    ) -> Response | None:
        """Run a tool call the LLM router made. Return None to DECLINE it
        (the call was not about what this tool does after all): the router
        then answers the turn with the Q&A model."""
        raise NotImplementedError(
            f"{self.name} does not implement execute_from_tool (LLM tool-call routing)"
        )

    def offers_tool(self, transcript: str) -> bool:
        """Should this handler's ``tool_schema`` be offered to the LLM
        router for ``transcript`` (lowercased, punctuation- and
        filler-stripped, exactly as fast paths see it)?

        Default: always. Override ONLY to withhold the tool on utterances
        that provably cannot be this handler's — the tool model treats
        every schema it is shown as a candidate, and a small router on a
        CPU host will reach for the nearest one rather than answer with
        no tool. Withholding must be conservative: a wrongly withheld
        tool silently degrades a real command to the QA fallthrough, and
        no test will catch it without a live model. Keep the check to a
        cheap regex; it runs on every non-fast-path turn.
        """
        return True

    async def fallback_offline(
        self, intent: Intent, ctx: Context, session: AsyncSession
    ) -> Response:
        raise NotImplementedError(
            f"{self.name} declares requires_network={self.requires_network} "
            f"but does not implement fallback_offline()"
        )

    async def handle_confirmation(
        self,
        kind: str,
        data: dict[str, Any],
        affirmative: bool,
        ctx: Context,
        session: AsyncSession,
    ) -> Response:
        """Resume a parked yes/no flow. The router dispatches here by the
        pending payload's handler name; ``kind`` is guaranteed to be one of
        ``self.confirmation_kinds`` (the mediated pending API enforces it
        at set time, the router re-checks at dispatch)."""
        raise NotImplementedError(
            f"{self.name} declares no confirmation flow (confirmation_kinds="
            f"{self.confirmation_kinds!r}) but handle_confirmation was called "
            f"with kind={kind!r}"
        )

    async def handle_choice_reply(
        self,
        kind: str,
        data: dict[str, Any],
        transcript: str,
        ctx: Context,
        session: AsyncSession,
    ) -> Response | None:
        """Answer the reply to a parked CHOICE (``kind`` is one of
        ``self.choice_kinds``). ``data`` is the parked payload; the router
        has already cleared it from the session, so the handler may park a
        new one. ``transcript`` is the whole reply, normalized
        (``router.normalize_transcript``) but NOT filler-stripped — "no,
        play X" arrives whole. Return None when the reply is not about the
        choice: the router then routes it as an ordinary turn (the choice
        is dropped)."""
        raise NotImplementedError(
            f"{self.name} declares no choice flow (choice_kinds="
            f"{self.choice_kinds!r}) but handle_choice_reply was called "
            f"with kind={kind!r}"
        )
