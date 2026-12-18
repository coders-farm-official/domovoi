"""Handler registry — assembled by priority band, not by list position.

Dispatch order (design §4.2): ascending ``priority_band``; ties break
core-before-plugin, then plugin slug, then handler name — see
``base.registry_sort_key``. There is no hand-ordered list; each handler carries its own
``# band rationale:`` note next to ``priority_band``.

Condensed band map — core handlers occupy exactly the design §4.2 table:

    100 dismiss          brush-offs win before anything acts
    101 support_session  "end support session": the room ends an admin's shell
    105 help             "what can you do" / "help": whole closed questions
    106 help_desk        "how do I …" about Domovoi, from its own help; declines otherwise
    107 house_facts      whole privacy questions ("are you recording me") and
                         "can you X?" for the capability table, from real state
    110 voice_profile    "i'm Sarah" before any greedy capture
    120 wifi             "fix the wifi" wins over any future "fix"
    121 guest_wifi       "what's the wifi password", "print the wifi card": never
                         says it, offers the card; before printing's "print …"
    130 voice            device-control cluster near top
    140 reminder         before timer ("remind" collision)
    150 calculator       digit-anchored, well before media
    160 timer
    170 clock
    175 calendar         after clock ("what's tomorrow" is the date); before
                         library's "do i have X" ("anything on friday")
    177 cooking          "let's cook banana bread", "stop cooking"; its session's
                         "next"/"repeat"/"how much flour" are not fast paths (the
                         router asks it first, only while that room is cooking)
    178 lists            "add X to my to-do list", "what's on the shopping list";
                         every pattern ends on "list" (or "cross off ..."), so
                         playlists/queue/library are never poached; before
                         documents' "read me the X"
    180 repeat           clusters with double_check
    190 double_check     owns "verify"/"are you sure"
    200 dropin           immediately before intercom
    205 friend_houses    "tell <friend house> …", "any messages", "read my
                         messages"; "tell X" is declined unless X is a friend
                         house and never takes intercom's broadcast words
    210 intercom         before voice_notes ("tell the kitchen X")
    220 chat_mode
    222 printing         "print …", "scan this", ink and paper; after chat_mode,
                         before the Documents plan's documents (225)
    225 documents        "read me the lease", "take a letter to the landlord";
                         before voice_notes, whose "write …" took letters as notes
    230 voice_notes
    240 memory
    250 homelab
    260 news             before all greedy media
    270 spoken_audio     anchored media before playlist/music (its "... in the garage" room path first)
    280 (radio plugin)   before music so "play 97.5 fm" isn't poached
    290 playlist         before music's ^play catch-all
    295 music_alias      "when i say X i mean Y" names, before music's ^play
    300 music            greedy ^play catch-all (its "... in the garage" room paths first)
    305 media_search     "show me photos of …", "find the video where …": an asking
                         verb AND a photo/video word; leaves "… in my library"
                         to library
    310 library          "find X in my library" before greedier "find X"
    900 (media-provider plugin)  greedy ^find catch-all
    905 routines         a household routine's exact name or phrase ("goodnight",
                         "run goodnight"), or "run the X routine"; LAST, so any
                         command the house or a plugin has wins over a routine

Named ranges for plugins: 100-199 brush-off/identity (anchored only),
200-269 device control & comms, 270-349 anchored media, 350-899 general
plugin space (the default home), 900-999 greedy catch-alls (required for
any unanchored ``(.+)$`` fast path).
"""

from __future__ import annotations

from domovoi.handlers.base import (
    FastPath,
    Handler,
    HandlerDisplay,
    normalize_fast_paths,
    registry_sort_key,
)
from domovoi.handlers.calculator import CalculatorHandler
from domovoi.handlers.chat_mode import ChatModeHandler
from domovoi.handlers.clock import ClockHandler
from domovoi.handlers.cooking import CookingHandler
from domovoi.handlers.dismiss import DismissHandler
from domovoi.handlers.documents import DocumentsHandler
from domovoi.handlers.double_check import DoubleCheckHandler
from domovoi.handlers.dropin import DropInHandler
from domovoi.handlers.friend_houses import FriendHousesHandler
from domovoi.handlers.guest_wifi import GuestWifiHandler
from domovoi.handlers.help import HelpHandler
from domovoi.handlers.help_desk import HelpDeskHandler
from domovoi.handlers.homelab import HomelabHandler
from domovoi.handlers.house_facts import HouseFactsHandler
from domovoi.handlers.household_calendar import CalendarHandler
from domovoi.handlers.intercom import IntercomHandler
from domovoi.handlers.library import LibraryHandler
from domovoi.handlers.lists import ListsHandler
from domovoi.handlers.media_search import MediaSearchHandler
from domovoi.handlers.memory import MemoryHandler
from domovoi.handlers.music import MusicHandler
from domovoi.handlers.music_alias import MusicAliasHandler
from domovoi.handlers.news import NewsHandler
from domovoi.handlers.playlist import PlaylistHandler
from domovoi.handlers.printing import PrintingHandler
from domovoi.handlers.reminder import ReminderHandler
from domovoi.handlers.repeat import RepeatHandler
from domovoi.handlers.routines import RoutinesHandler
from domovoi.handlers.spoken_audio import SpokenAudioHandler
from domovoi.handlers.support_session import SupportSessionHandler
from domovoi.handlers.timer import TimerHandler
from domovoi.handlers.voice import VoiceHandler
from domovoi.handlers.voice_notes import VoiceNotesHandler
from domovoi.handlers.voice_profile import VoiceProfileHandler
from domovoi.handlers.wifi import WifiHandler

# One instance per core handler. Order here is IRRELEVANT — the registry
# sorts on (priority_band, core-first, plugin slug, name).
_CORE_HANDLERS: list[Handler] = [
    CalculatorHandler(),
    CalendarHandler(),
    ChatModeHandler(),
    ClockHandler(),
    CookingHandler(),
    DismissHandler(),
    DocumentsHandler(),
    DoubleCheckHandler(),
    DropInHandler(),
    FriendHousesHandler(),
    GuestWifiHandler(),
    HelpHandler(),
    HelpDeskHandler(),
    HomelabHandler(),
    HouseFactsHandler(),
    IntercomHandler(),
    LibraryHandler(),
    ListsHandler(),
    MediaSearchHandler(),
    MemoryHandler(),
    MusicHandler(),
    MusicAliasHandler(),
    NewsHandler(),
    PlaylistHandler(),
    PrintingHandler(),
    ReminderHandler(),
    RepeatHandler(),
    RoutinesHandler(),
    SpokenAudioHandler(),
    SupportSessionHandler(),
    TimerHandler(),
    VoiceHandler(),
    VoiceNotesHandler(),
    VoiceProfileHandler(),
    WifiHandler(),
]

# The live registry. The list OBJECT is stable (router holds a reference);
# mutations go through register_handler / unregister_handler, which keep
# it band-sorted and the name index in sync. The plugin loader (C3) uses
# the same two calls for hot enable/disable.
HANDLERS: list[Handler] = []
HANDLER_BY_NAME: dict[str, Handler] = {}


def register_handler(handler: Handler) -> None:
    """Insert a handler into the band-sorted registry (idempotent on name:
    re-registering a name replaces the old instance)."""
    normalize_fast_paths(handler)
    existing = HANDLER_BY_NAME.get(handler.name)
    if existing is not None:
        HANDLERS.remove(existing)
    HANDLERS.append(handler)
    HANDLERS.sort(key=registry_sort_key)
    HANDLER_BY_NAME[handler.name] = handler


def unregister_handler(handler: Handler | str) -> None:
    name = handler if isinstance(handler, str) else handler.name
    existing = HANDLER_BY_NAME.pop(name, None)
    if existing is not None:
        HANDLERS.remove(existing)


for _h in _CORE_HANDLERS:
    register_handler(_h)
del _h

__all__ = [
    "CalculatorHandler",
    "CalendarHandler",
    "ChatModeHandler",
    "ClockHandler",
    "CookingHandler",
    "DismissHandler",
    "DocumentsHandler",
    "DoubleCheckHandler",
    "DropInHandler",
    "FastPath",
    "GuestWifiHandler",
    "Handler",
    "HandlerDisplay",
    "HANDLERS",
    "HANDLER_BY_NAME",
    "HelpHandler",
    "HelpDeskHandler",
    "HomelabHandler",
    "HouseFactsHandler",
    "IntercomHandler",
    "LibraryHandler",
    "ListsHandler",
    "MediaSearchHandler",
    "MemoryHandler",
    "MusicAliasHandler",
    "MusicHandler",
    "NewsHandler",
    "PlaylistHandler",
    "PrintingHandler",
    "register_handler",
    "ReminderHandler",
    "RepeatHandler",
    "RoutinesHandler",
    "SpokenAudioHandler",
    "SupportSessionHandler",
    "TimerHandler",
    "unregister_handler",
    "VoiceHandler",
    "VoiceNotesHandler",
    "VoiceProfileHandler",
    "WifiHandler",
]
