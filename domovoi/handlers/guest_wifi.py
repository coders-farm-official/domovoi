"""GuestWifiHandler — "what's the Wi-Fi password?" (1.6.0, plan item 7).

The house NEVER says the guest Wi-Fi password, by voice or in typed chat:
anyone in the room would hear it, and a chat keeps it. It offers the card
instead (domovoi/guest_wifi.py), with only the ways that work here:

* both a printer and a screen: "I don't give out the Wi-Fi password.
  Should I print the guest Wi-Fi card, or show it on a screen? Say print,
  show, or no.";
* one of them: "Should I print the guest Wi-Fi card?" / "Should I show the
  guest Wi-Fi card on the screen here?", yes or no;
* neither: where the card is (the dashboard's Home page).

"A screen" is the room's own screen for a room's turn (a phone or tablet
in room mode, a video satellite's kiosk: domovoi/room_media.py), where the
card then stays for two minutes; for a typed turn or a phone's voice turn
it is that device, and "show" says where the card is on it (Home, under
Guest Wi-Fi). Printing confirms first, as every voice print does.

"Print the Wi-Fi card" and "show the Wi-Fi card" ask the same way, each
for its own option. Nothing here reads the password: the card is drawn by
the printing worker or by the screen.

Band 121: right after the satellite's own Wi-Fi handler (120), whose
anchored questions ("how's the wifi", "fix the wifi") never mention a
password, a card, a guest network or joining it; before printing (222),
whose "print …" would otherwise take "print the wifi card" as a document.
"""

from __future__ import annotations

import logging
import re

from sqlalchemy.ext.asyncio import AsyncSession

from domovoi import asking
from domovoi.confirmations import request_confirmation
from domovoi.handlers.base import FastPath, Handler, HandlerDisplay
from domovoi.models import Context, Intent, Response

log = logging.getLogger(__name__)

OFFER = "core.guest_wifi_offer"          # choice: print / show / no
PRINT = "core.guest_wifi_print"          # yes / no
SHOW = "core.guest_wifi_show"            # yes / no

_WIFI = r"(?:the |your |our |this house's |the house's |the guest |our guest |your guest |guest )?wi[- ]?fi"
_GIVE = (r"(?:what(?:'s| is| was)|tell (?:me|us)|give (?:me|us)|say|read(?: me| us)?(?: out)?|share"
         r"|send (?:me|us)|spell(?: out)?|do you know|(?:can|could|may) (?:i|we) (?:have|get)|i need"
         r"|(?:can|could|would|will) you (?:tell|give|send|read) (?:me|us))")
_SECRET = r"(?:password|pass ?word|pass ?code|key|code|login|details|info(?:rmation)?|name|network(?: name)?)"

# "How do I get on the wifi" is a request to get on it (the offer), not a
# question for the manual: help_desk (band 106) leaves exactly this sentence
# to us through HOWTO_JOIN (INT-27). "How do I set up the guest wifi" stays
# the manual's.
HOWTO_JOIN = (rf"how (?:do|can|could) (?:i|we|my guests?|guests) (?:get on|join|connect to|log ?in to|get onto)"
              rf" {_WIFI}(?: network)?(?:,? please)?$")
ASK_RE = re.compile(
    rf"^(?:{_GIVE} )?(?:{_WIFI} {_SECRET}|(?:the )?{_SECRET} (?:for|to|of|on) {_WIFI}(?: network)?"
    rf"|(?:the )?guest (?:network|wi[- ]?fi)(?: {_SECRET})?)(?:,? please)?$"
    rf"|^{HOWTO_JOIN}"
)
_CARD = r"(?:a |the |our |your )?(?:guest )?wi[- ]?fi (?:card|password|details|qr(?: code)?|code)"
PRINT_RE = re.compile(rf"^print (?:out )?(?:me |us )?{_CARD}(?:,? please)?$")
SHOW_RE = re.compile(
    rf"^(?:show|display|put up|bring up) (?:me |us )?{_CARD}(?: on (?:the |this |a )?screen)?(?:,? please)?$")

_PRINT_WORDS = re.compile(r"\b(?:print|printed|printer|paper|print it|print one)\b")
_SHOW_WORDS = re.compile(r"\b(?:show|display|screen|put it up|show it|show me)\b")

NOT_SET = ("The guest Wi-Fi isn't set up yet. An admin can add it in Settings, Household, Guest Wi-Fi.")
WONT_SAY = "I don't give out the Wi-Fi password."
ON_HOME = "The guest Wi-Fi card is on the Home page, under Guest Wi-Fi."


class GuestWifiHandler(Handler):
    own_words = True            # a password said with a word missing is wrong
    name = "guest_wifi"
    # band rationale: after wifi (120, the satellite's own link, never a
    # password) and before printing (222): "print the wifi card" is ours.
    priority_band = 121
    display = HandlerDisplay(label="Guest Wi-Fi", tone="device")
    requires_network = "no"
    confirmation_kinds = (OFFER, PRINT, SHOW)
    choice_kinds = (OFFER,)
    example_phrases = ("what's the wifi password", "print the wifi card")

    tool_schema = {
        "name": "guest_wifi",
        "description": (
            "The home's guest Wi-Fi: when someone asks for the Wi-Fi password or how to join the "
            "Wi-Fi, offer to print or show the guest Wi-Fi card. Never says the password."
        ),
        "parameters": {
            "type": "object",
            "properties": {"action": {"type": "string", "enum": ["offer", "print", "show"]}},
            "required": [],
        },
    }

    def __init__(self) -> None:
        self.fast_paths = [
            FastPath(PRINT_RE, GuestWifiHandler._print_from_match),
            FastPath(SHOW_RE, GuestWifiHandler._show_from_match),
            FastPath(ASK_RE, GuestWifiHandler._offer_from_match),
        ]

    # ─── plumbing ────────────────────────────────────────────────────────

    def _reply(self, ctx: Context, text: str, *, ask: bool = False) -> Response:
        return Response(text=text, session_id=ctx.session_id, matched_handler=self.name, expect_followup=ask)

    async def _ask(self, ctx: Context, session: AsyncSession, kind: str, text: str, cue: str) -> Response:
        if ctx.session_id is None or not ctx.answerable:
            return self._reply(ctx, ON_HOME)
        await request_confirmation(session, ctx.session_id, kind=kind, handler=self.name, data={}, prompt=text)
        return self._reply(ctx, asking.ask(ctx, text, cue), ask=True)

    @staticmethod
    def _room_turn(ctx: Context) -> bool:
        """A room's own turn (not typed, not a phone): its screen is the room's."""
        return bool(ctx.room_id) and not ctx.from_phone and not asking.typed(ctx)

    @classmethod
    def _can_show(cls, ctx: Context) -> bool:
        if not cls._room_turn(ctx):
            return True      # the device itself: the card is on its Home page
        if ctx.app is None:
            return False
        from domovoi import room_media

        try:
            return room_media.has_screen(ctx.app, ctx.room_id)
        except Exception:  # noqa: BLE001 — no registry: no screen
            return False

    @staticmethod
    async def _can_print(ctx: Context) -> bool:
        from domovoi.printing import devices

        try:
            row = await devices.pick_printer(None, ctx.satellite_room_id)
            devices.ipp_printer(row)
            return True
        except devices.AmbiguousPrinter:
            return True
        except devices.DeviceError:
            return False
        except Exception as e:  # noqa: BLE001 — no printing: don't offer it
            log.debug("guest_wifi: printer check failed: %s", type(e).__name__)
            return False

    @staticmethod
    async def _set_up() -> bool:
        from domovoi import guest_wifi

        try:
            return await guest_wifi.configured()
        except Exception as e:  # noqa: BLE001 — say it isn't set rather than fail the turn
            log.warning("guest_wifi: couldn't read the setting: %s", type(e).__name__)
            return False

    # ─── the answers ─────────────────────────────────────────────────────

    async def _offer(self, ctx: Context, session: AsyncSession) -> Response:
        if not await self._set_up():
            return self._reply(ctx, NOT_SET)
        can_print, can_show = await self._can_print(ctx), self._can_show(ctx)
        if can_print and can_show:
            return await self._ask(ctx, session, OFFER,
                                   f"{WONT_SAY} Should I print the guest Wi-Fi card, or show it on a screen?",
                                   "Say print, show, or no.")
        if can_print:
            return await self._ask(ctx, session, PRINT, f"{WONT_SAY} Should I print the guest Wi-Fi card?",
                                   asking.YES_NO)
        if can_show:
            return await self._ask(ctx, session, SHOW,
                                   f"{WONT_SAY} Should I show the guest Wi-Fi card on the screen here?",
                                   asking.YES_NO)
        return self._reply(ctx, f"{WONT_SAY} {ON_HOME}")

    async def _print(self, ctx: Context) -> Response:
        from domovoi.printing import jobs

        room = ctx.satellite_room_id
        label = ("%s (voice)" % room.replace("_", " ").replace("-", " ")) if room else (
            "a phone (voice)" if ctx.from_phone else "chat" if asking.typed(ctx) else "voice")
        who = jobs.Who(label=label, device_key="room:%s" % (room or "phone"), source="voice", room_id=room,
                       speaker=str(ctx.person_id) if ctx.person_id else None)
        try:
            await jobs.wifi_card(None, who)
        except jobs.PrintRefused as e:
            from domovoi.speech_sanitize import sanitize_for_speech

            return self._reply(ctx, sanitize_for_speech(str(e)))
        return self._reply(ctx, "Printing the guest Wi-Fi card.")

    def _show(self, ctx: Context) -> Response:
        if not self._room_turn(ctx):
            return self._reply(ctx, ON_HOME + " Press Show the card.")
        if ctx.app is None or not self._can_show(ctx):
            return self._reply(ctx, "There's no screen in this room. " + ON_HOME)
        from domovoi import guest_wifi

        guest_wifi.show_in_room(ctx.app, ctx.room_id)
        return self._reply(ctx, "It's on the screen for the next two minutes.")

    # ─── fast paths ──────────────────────────────────────────────────────

    async def _offer_from_match(self, m, ctx, session):
        return await self._offer(ctx, session)

    async def _print_from_match(self, m, ctx, session):
        if not await self._set_up():
            return self._reply(ctx, NOT_SET)
        if not await self._can_print(ctx):
            return self._reply(ctx, "There's no printer set up. " + ON_HOME)
        # Every voice print confirms first (the printing rule).
        return await self._ask(ctx, session, PRINT, "Should I print the guest Wi-Fi card?", asking.YES_NO)

    async def _show_from_match(self, m, ctx, session):
        if not await self._set_up():
            return self._reply(ctx, NOT_SET)
        if not self._can_show(ctx):
            return await self._offer(ctx, session)      # no screen here: what does work
        return self._show(ctx)

    async def execute(self, intent: Intent, ctx: Context, session: AsyncSession) -> Response:
        return await self._offer(ctx, session)

    async def execute_from_tool(self, args: dict, ctx: Context, session: AsyncSession) -> Response | None:
        action = args.get("action") or "offer"
        if action == "print":
            return await self._print_from_match(None, ctx, session)
        if action == "show":
            return await self._show_from_match(None, ctx, session)
        return await self._offer(ctx, session)

    # ─── answers to the questions ────────────────────────────────────────

    async def handle_confirmation(self, kind: str, data: dict, affirmative: bool, ctx: Context,
                                  session: AsyncSession) -> Response:
        if not affirmative:
            return self._reply(ctx, "OK.")
        if kind == PRINT:
            return await self._print(ctx)
        if kind == SHOW:
            return self._show(ctx)
        # OFFER answered "yes": which one is still open.
        return await self._ask(ctx, session, OFFER, "Should I print it, or show it on a screen?",
                               "Say print or show.")

    async def handle_choice_reply(self, kind: str, data: dict, transcript: str, ctx: Context,
                                  session: AsyncSession) -> Response | None:
        t = (transcript or "").lower().strip()
        if kind != OFFER:
            return None
        if asking.parse_yes_no(t) is False or re.match(r"^(?:neither|none|nothing)\b", t):
            return self._reply(ctx, "OK.")
        wants_print, wants_show = bool(_PRINT_WORDS.search(t)), bool(_SHOW_WORDS.search(t))
        if wants_print and not wants_show:
            return await self._print(ctx)
        if wants_show and not wants_print:
            return self._show(ctx)
        if wants_print and wants_show:
            out = await self._print(ctx)
            shown = self._show(ctx)
            return self._reply(ctx, f"{out.text} {shown.text}")
        if asking.parse_yes_no(t) is True:
            return await self._ask(ctx, session, OFFER, "Should I print it, or show it on a screen?",
                                   "Say print or show.")
        return None
