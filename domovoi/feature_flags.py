"""The feature flags a phone app reads (``docs/API_REFERENCE.md`` 3.3).

A released app meets houses older and newer than itself, and the version
string can't tell them apart (a house built from main between releases says
the last release's number). So the server names what it can answer:
``api_features`` in ``GET /api/capabilities`` (web routes, parameters and
fields) and ``ready.features`` on the room socket (what the core does there).

**Adding a feature an app can see? Add its flag here, in the same change.**
``domovoi/tests/test_feature_flags.py`` fails for a new web route or query
parameter that no flag names, and for a flag whose route, parameter or code
is gone.

A flag means "this house's code answers this", never "it is switched on" or
"there is data". So no flag reads a setting, and none can tell a LAN device
how a household set up its house (Friend Houses on, internet "No", AI off).
Never remove or rename a flag while the feature exists: apps match on it.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass

#: ``where``: ``api`` (``GET /api/capabilities``) or ``room`` (``ready``).
API = "api"
ROOM = "room"


@dataclass(frozen=True)
class Flag:
    name: str
    about: str
    where: str = API
    #: ``"METHOD /path"`` web routes this flag promises.
    routes: tuple[str, ...] = ()
    #: ``("METHOD /path", "query parameter")``.
    params: tuple[tuple[str, str], ...] = ()
    #: ``(repo file, text in it)`` for fields that no route table shows.
    code: tuple[tuple[str, str], ...] = ()
    #: ``(module, attribute)`` that must exist for the flag to be listed: for
    #: an entry written before its feature reaches this branch.
    needs: tuple[str, str] | None = None
    #: A ``room`` name the core already lists itself (``CORE_FEATURES``):
    #: written down here, not added a second time.
    in_core: bool = False


_WEB = "web/backend/api/"
_FH = "domovoi/friend_houses/"

FLAGS: tuple[Flag, ...] = (
    Flag("claim_this_browser",
         "GET /api/admin/claim-requests rows carry `this_browser`, an asker's reads carry `expires_in` (seconds "
         "left), and a \"no\" from the asker of a device_key ask cancels it without blocking.",
         code=((_WEB + "claim_requests.py", '"this_browser"'),)),
    Flag("house_check_speech",
         "GET /api/house-check carries the speech watchdog's timeouts; the open "
         "health answer no longer does.",
         code=(("domovoi/house_check.py", '"speech": _speech_detail()'),)),
    Flag("voice_models_fit",
         "GET /api/models/slots carries `fit` (null unless the two voice models "
         "don't fit on the card together).",
         code=(("domovoi/model_slots_routes.py", 'out["fit"]'),)),
    # ── Sign-in from outside the home ───────────────────────────────
    Flag("outside_signin",
         "A caller from outside the home network must be paired or signed in; "
         "the refusal carries code outside_home.",
         code=(("domovoi/outside_gate.py", 'CODE = "outside_home"'),)),
    # ── Photos and people ───────────────────────────────────────────
    Flag("face_thumbs", "The server's own picture of one face.",
         routes=("GET /api/faces/face/{face_id}/thumb",)),
    Flag("timeline_sort", "Photos timeline takes sort=oldest.",
         params=(("GET /api/photos/timeline", "sort"),)),
    Flag("media_search_sort", "Photo and video search takes sort.",
         params=(("GET /api/media/search", "sort"),)),
    Flag("face_suggestions", "Same-person suggestions, merge undo and \"not the same\".",
         routes=("GET /api/faces/suggestions", "POST /api/faces/merge/undo",
                 "POST /api/faces/not-same")),
    Flag("small_pictures", "Small-picture progress (small_pictures) and its Pause.",
         routes=("POST /api/media-understanding/small-pictures",),
         code=((_WEB + "media_understanding.py", '"small_pictures"'),)),
    Flag("forget_warnings", "merged_warning and confirm_merged on forget, notice on delete.",
         code=((_WEB + "faces.py", '"merged_warning"'), (_WEB + "faces.py", '"confirm_merged"'),
               (_WEB + "people.py", '"notice"'))),
    # ── Rooms and announcements ─────────────────────────────────────
    Flag("held_announcements", "Announcements held for a call: after_call, held and their state.",
         routes=("GET /api/satellites/announcements/held",),
         code=(("domovoi/main.py", '"after_call"'), ("domovoi/main.py", '"held"'))),
    Flag("muted_refusal",
         "A drop-in or listen-in to a muted microphone is refused with code target_muted.",
         code=(("domovoi/mic_state.py", 'CODE = "target_muted"'),)),
    Flag("ringing_person", "Satellites say when a room is ringing someone's phone.",
         code=(("web/backend/schemas.py", "ringing_person"),)),
    Flag("admin_adds_self",
         "An ask to be someone's (claim or new_person) that carries a live admin Bearer is done at once.",
         code=((_WEB + "claim_requests.py", "async def _admin_link("),)),
    # ── Friend Houses (listed whether or not the household uses it) ─
    Flag("friend_limit_setting", "A settable friend limit and friend_full_words.",
         code=((_WEB + "friend_houses.py", "max_friends"),
               (_FH + "friending.py", '"friend_full_words"'))),
    Flag("friend_unconfirmed", "again and unconfirmed on friends and requests, finishing on a block.",
         code=((_FH + "friending.py", '"again"'), (_FH + "friending.py", '"unconfirmed"'),
               (_FH + "blocking.py", 'out["finishing"]'))),
    Flag("friend_block_by_house", "Block takes the friend's house key.",
         code=((_WEB + "friend_houses.py", "house: str | None"),)),
    # ── Settings and admin ──────────────────────────────────────────
    Flag("away_call_status", "Whether calls from away work, and why not.",
         routes=("GET /api/away/calls",)),
    Flag("freeze_details", "What made the server stop answering for a moment.",
         routes=("GET /api/health/freezes",)),
    Flag("held_off_dismiss", "Dismiss the note about a switch-off that isn't saved.",
         routes=("POST /api/config/held-off/dismiss",)),
    Flag("wake_word_test", "The wake-word test: a word's results, run it, stop it.",
         routes=("GET /api/wake-words/{wake_word_id}/test",
                 "POST /api/wake-words/{wake_word_id}/test",
                 "POST /api/wake-words/{wake_word_id}/test/stop",
                 "GET /api/wake-words/{wake_word_id}/test/samples/{name}/audio")),
    Flag("wake_word_import", "Import a wake word; wake words say imported.",
         routes=("POST /api/wake-words/import", "POST /api/wake-words/import/check"),
         code=(("web/backend/schemas.py", "imported: bool"),)),
    Flag("plugin_settings", "Settings saves take plugin.",
         code=(("web/backend/schemas.py", "plugin: str | None"),)),
    Flag("satellite_upgrade_all",
         "Upgrade every satellite that is behind the house, and after a house update.",
         routes=("GET /api/satellites/update-all",
                 "POST /api/satellites/update-all",
                 "POST /api/satellites/update-all/after-update")),
    Flag("satellite_upgrade_all_stop", "Stop an upgrade of every satellite before the next one.",
         routes=("POST /api/satellites/update-all/stop",)),
    Flag("satellite_problems", "A satellite's last problem and the earlier ones (admin).",
         routes=("GET /api/satellites/{satellite_id}/problems",)),
    Flag("admin_reset",
         "A forgotten admin password is reset from the dashboard with a code made on the server; "
         "paired devices read when it happened and dismiss the notice for themselves.",
         routes=("POST /api/auth/reset", "GET /api/auth/reset-notice",
                 "POST /api/auth/reset-notice/dismiss")),
    Flag("house_id", "Which house this is, asked openly before anything is sent.",
         routes=("GET /api/house",)),
    Flag("settings_problem", "Health says when the settings file couldn't be read.",
         code=(("web/backend/schemas.py", "settings_problem"),)),
    Flag("build_info", "The build's commit and channel.",
         routes=("GET /api/capabilities/build",)),
    Flag("chats_follow_person",
         "A signed-in person's new chats are listed on their other confirmed devices; threads carry "
         "follows, device rows chats_follow, chat.list and chat.history person_id.",
         code=(("domovoi/chat_access.py", "follow_person_id"),
               (_WEB + "devices.py", "chats_follow"),
               ("web/backend/away_bridge.py", 'off["person_id"]'))),
    # ── Models ──────────────────────────────────────────────────────
    Flag("model_server", "Which model server answers: read, test, save; model lists say kind; "
         "restricted and not_sent.",
         routes=("GET /api/models/endpoint", "POST /api/models/endpoint",
                 "POST /api/models/endpoint/test"),
         code=((_WEB + "models.py", '"kind"'), (_WEB + "media_understanding.py", '"not_sent"'))),
    Flag("model_consent", "confirm_internet_model on a model switch and a settings save.",
         code=((_WEB + "models.py", "confirm_internet_model"),
               ("web/backend/schemas.py", "confirm_internet_model"),
               ("domovoi/main.py", "model_agreement_withdraw"), ("domovoi/main.py", "server_note"),
               ("domovoi/main.py", "model_agreement_give"))),
    Flag("model_agreement_keys", "An agreement names the model and server its card showed.",
         code=(("domovoi/main.py", "model_agreement_give_keys"),
               (_WEB + "models.py", "model_agreement_keys"))),
    Flag("ai_engine_version", "GET /api/models/installed carries `ai_engine`: the Ollama release this "
         "Domovoi checked, whether the configured one is remote, and where an update of it stands.",
         code=((_WEB + "models.py", '"ai_engine"'),)),
    Flag("ai_engine_update", "An admin may start the AI engine's (Ollama's) update from the Models page.",
         routes=("POST /api/models/ai-engine/update",)),
    # ── Room socket (ready.features) ────────────────────────────────
    Flag("hang_up_while_opening",
         "A wake while a call is still opening is heard, and only \"hang up\" is acted on.",
         where=ROOM, needs=("domovoi.handlers.dropin", "is_hang_up")),
    Flag("problem_report", "A paired device may report its own red lights (problem_report).",
         where=ROOM, in_core=True, code=(("domovoi/streaming.py", 't == "problem_report"'),)),
    Flag("reply_beat",
         "An open response gets reply_beat frames (ready.reply_beat_sec) and always its response_end.",
         where=ROOM, code=(("domovoi/streaming.py", '"reply_beat_sec"'),)),
)


def present(flag: Flag) -> bool:
    if flag.needs is None:
        return True
    module, attribute = flag.needs
    return hasattr(importlib.import_module(module), attribute)


def _names(where: str, check: Callable[[Flag], bool] = present) -> list[str]:
    return [f.name for f in FLAGS if f.where == where and check(f)]


def api_features() -> list[str]:
    """``api_features`` of ``GET /api/capabilities``."""
    return _names(API)


def room_features() -> list[str]:
    """The registry's part of ``ready.features``."""
    return _names(ROOM, lambda f: present(f) and not f.in_core)
