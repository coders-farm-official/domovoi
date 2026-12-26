"""Handler-contract checks, generalized (design §13.2).

These are the same checks the plugin loader runs at install/enable/boot
time; here they run over the live core registry so a core regression
fails in CI exactly like a bad plugin fails at install. No DB needed.
"""

from __future__ import annotations

import inspect
import random
import re

from domovoi.handlers import HANDLER_BY_NAME, HANDLERS
from domovoi.handlers.base import (
    FastPath,
    Handler,
    HandlerDisplay,
    registry_sort_key,
)

# The design §4.2 band table for core handlers — EXACT values. A drifted
# band is a silent-misrouting hazard (dossier §7 invariant 6), so this is
# pinned as data, not derived.
CORE_BANDS = {
    "dismiss": 100,
    "support_session": 101,
    "help": 105,
    "help_desk": 106,
    "house_facts": 107,
    "voice_profile": 110,
    "wifi": 120,
    "guest_wifi": 121,
    "voice": 130,
    "reminder": 140,
    "calculator": 150,
    "timer": 160,
    "clock": 170,
    "calendar": 175,
    # 1.6.0: "let's cook banana bread", "stop cooking".
    "cooking": 177,
    "lists": 178,
    "repeat": 180,
    "double_check": 190,
    "dropin": 200,
    "friend_houses": 205,
    "intercom": 210,
    "chat_mode": 220,
    "printing": 222,
    "documents": 225,
    "voice_notes": 230,
    "memory": 240,
    "homelab": 250,
    "news": 260,
    "spoken_audio": 270,
    # 280 reserved: the bundled radio plugin declares it (before music so
    # "play 97.5 fm" isn't poached).
    "playlist": 290,
    "music_alias": 295,
    "music": 300,
    "media_search": 305,
    "library": 310,
    # 900 reserved: a media-provider plugin's greedy `^find (.+)$` catch-all.
    # Routines (1.6.0): a routine's exact words, after everything else.
    "routines": 905,
}

VALID_TONES = {"neutral", "media", "device", "info", "comms"}


def test_registry_covers_exactly_the_core_band_table() -> None:
    assert {h.name for h in HANDLERS} == set(CORE_BANDS), (
        "core registry does not match the design §4.2 handler set"
    )
    for h in HANDLERS:
        assert h.priority_band == CORE_BANDS[h.name], (
            f"{h.name}: band {h.priority_band} != design table "
            f"{CORE_BANDS[h.name]}"
        )


def test_registry_is_band_sorted_and_indexed() -> None:
    assert HANDLERS == sorted(HANDLERS, key=registry_sort_key)
    bands = [h.priority_band for h in HANDLERS]
    assert bands == sorted(bands)
    assert HANDLER_BY_NAME == {h.name: h for h in HANDLERS}


def test_registry_order_is_registration_order_independent() -> None:
    """Shuffle-determinism (design §13.3): whatever order handlers get
    registered in, the sort key reproduces the exact same dispatch
    order — no position-in-list dependence survives."""
    for seed in (1, 7, 42):
        shuffled = list(HANDLERS)
        random.Random(seed).shuffle(shuffled)
        assert sorted(shuffled, key=registry_sort_key) == HANDLERS


def test_every_networked_handler_overrides_fallback_offline() -> None:
    base_method = Handler.fallback_offline
    for handler in HANDLERS:
        if handler.requires_network == "no":
            continue
        own_method = type(handler).fallback_offline
        assert own_method is not base_method, (
            f"{handler.name} declares requires_network={handler.requires_network!r} "
            f"but does not override fallback_offline(). Local-first contract violated."
        )


def test_handlers_have_required_attributes() -> None:
    for h in HANDLERS:
        assert isinstance(h.name, str) and h.name
        assert isinstance(h.tool_schema, dict) and h.tool_schema
        assert isinstance(h.fast_paths, list)
        assert h.requires_network in ("no", "degraded", "yes")
        assert inspect.iscoroutinefunction(h.execute)
        assert isinstance(h.priority_band, int)
        assert h.plugin_slug is None  # core registry — no plugin handlers yet


def test_tool_schema_name_matches_handler_name() -> None:
    # §13.2 check 1: name == tool_schema["name"] — the qwen tool router
    # and the chat proxy tools both key on it.
    for h in HANDLERS:
        assert h.tool_schema.get("name") == h.name, (
            f"{h.name}: tool_schema name is {h.tool_schema.get('name')!r}"
        )


def test_every_handler_declares_display_metadata() -> None:
    for h in HANDLERS:
        assert isinstance(h.display, HandlerDisplay), f"{h.name}: no display"
        assert h.display.label.strip(), f"{h.name}: empty display label"
        assert h.display.tone in VALID_TONES, (
            f"{h.name}: tone {h.display.tone!r} not in {sorted(VALID_TONES)}"
        )


def test_fast_paths_are_normalized_and_compiled() -> None:
    for h in HANDLERS:
        for fp in h.fast_paths:
            assert isinstance(fp, FastPath), (
                f"{h.name}: fast path {fp!r} was not normalized to FastPath"
            )
            # A compiled regex, or (core only) documents' claiming pattern:
            # a regex whose match also asks the cached title index whether
            # the turn is a document's (handlers/documents.py, D7 review),
            # or Friend Houses' friend-led one (the friend names it last read),
            # or the intercom's "tell <a name the house knows> …", or the
            # drop-in's "call <a name>" (1.6.0 calls).
            assert isinstance(fp.pattern, re.Pattern) or (
                h.plugin_slug is None
                and type(fp.pattern).__name__ in (
                    "_CallPattern", "_DirectStart", "_ClaimingPattern", "GroupPlacePattern", "_FriendLed", "_KnownTarget",
                    "_RoomNamed", "_TimeInARoom")
                and isinstance(fp.pattern.pattern, str)
            ), (h.name, fp.pattern)
            assert callable(fp.method)
            # FastPath keeps 2-tuple unpacking sugar for tuple-style iteration.
            pattern, method = fp
            assert pattern is fp.pattern and method is fp.method


def test_fast_path_methods_are_unbound() -> None:
    """The router invokes ``fp.method(handler, m, ctx, session)``. A bound
    method receives the handler as ``m`` and every matching turn 500s —
    that was F-V002 (memory handler dead on the live Beelink). DB-free on
    purpose so it can never skip."""
    for h in HANDLERS:
        for fp in h.fast_paths:
            assert not inspect.ismethod(fp.method), (
                f"{h.name}: fast path {fp.pattern.pattern!r} is a bound "
                f"method; declare {type(h).__name__}.{fp.method.__name__}"
            )


def test_offline_ok_only_meaningful_on_degraded_handlers() -> None:
    # §4.3: offline_ok defaults True for degraded handlers and MUST be
    # unset (None) everywhere else.
    for h in HANDLERS:
        for fp in h.fast_paths:
            if h.requires_network == "degraded":
                assert fp.offline_ok in (None, True, False)
            else:
                assert fp.offline_ok is None, (
                    f"{h.name} (requires_network={h.requires_network!r}) "
                    f"declares offline_ok={fp.offline_ok!r} on {fp.pattern.pattern!r}"
                )


def test_confirmation_kinds_are_core_namespaced() -> None:
    # §4.3: kinds are namespaced — "core.<kind>" for core handlers.
    for h in HANDLERS:
        for kind in h.confirmation_kinds:
            assert kind.startswith("core."), (
                f"{h.name}: confirmation kind {kind!r} is not namespaced"
            )
        if h.confirmation_kinds:
            own = type(h).handle_confirmation
            assert own is not Handler.handle_confirmation, (
                f"{h.name} declares confirmation_kinds but does not "
                f"override handle_confirmation"
            )


def test_choice_kinds_are_confirmation_kinds_with_a_reply_handler() -> None:
    # Handler.choice_kinds: kinds whose reply may be free text. Each must be
    # a declared confirmation kind (the mediated API parks only those), the
    # handler must answer handle_choice_reply. Plugin handlers may declare
    # them too since SDK 1.9 (contracts.py checks the same two rules at load).
    for h in HANDLERS:
        assert set(h.choice_kinds) <= set(h.confirmation_kinds), (
            f"{h.name}: choice_kinds {h.choice_kinds!r} not all in "
            f"confirmation_kinds {h.confirmation_kinds!r}"
        )
        if h.choice_kinds:
            assert type(h).handle_choice_reply is not Handler.handle_choice_reply, (
                f"{h.name} declares choice_kinds but does not override "
                f"handle_choice_reply"
            )
    core_choices = {
        h.name: set(h.choice_kinds) for h in HANDLERS
        if h.choice_kinds and getattr(h, "plugin_slug", None) is None
    }
    assert core_choices == {
        "music": {"core.music_choice", "core.music_what_to_play"},
        "dropin": {"core.call_which"},
        "music_alias": {"core.alias_target"},
        "voice_profile": {
            "core.phone_voice_add", "core.room_voice_add", "core.forget_me",
            "core.self_intro", "core.name_sound_alike", "core.room_check",
            "core.room_learn_offer",
        },
        "printing": {"core.print_pick", "core.print_printer", "core.printer_pick", "core.scan_more"},
        "lists": {"core.lists_add_which", "core.lists_name_what"},
        "voice_notes": {"core.note_what"},
        "friend_houses": {"core.friend_houses_body"},
        "documents": {
            "core.doc_pick", "core.doc_length", "core.doc_more", "core.doc_paused",
            "core.letter_author", "core.letter_dictation",
        },
        "memory": {"core.forget_what"},
        # 1.6.0: "Should I print the guest Wi-Fi card, or show it on a screen?"
        "guest_wifi": {"core.guest_wifi_offer"},
        # N20: "announce that" with nothing to point at: "What should I announce?"
        "intercom": {"core.intercom_what"},
        # M2: "How long should it be?" / "What time should it go off?" (ask_detail).
        "timer": {"core.timer_how_long"},
        # 1.6.0: "remember to call mom" … "Should I remind you at a time?"
        "reminder": {"core.alarm_what_time", "core.reminder_what_when", "core.remind_at_offer"},
    }


def test_declared_confirmation_kinds_cover_known_flows() -> None:
    # The core confirmation vocabulary — a park site for an undeclared
    # kind now raises in domovoi.confirmations.request_confirmation, so
    # this doubles as documentation of the live set.
    expected = {
        "voice_profile": {
            "core.self_intro", "core.third_party_intro_confirm", "core.phone_voice_add",
            "core.room_voice_add", "core.forget_me", "core.name_sound_alike", "core.room_check",
            "core.room_learn_offer",
        },
        "double_check": {"core.self_doubt_offer", "core.prefs_offer"},
        "memory": {"core.pending_memory_offer", "core.forget_what"},
        "music": {"core.music_choice", "core.music_room_or_title",
                  "core.music_generic_or_title", "core.music_misheard", "core.music_unheard",
                  "core.music_what_to_play", "core.stream_retry"},
        "playlist": {"core.playlist_choice", "core.playlist_add_choice"},
        "news": {"core.news_fetch", "core.news_fetch_topics", "core.news_read_article"},
        "dropin": {"core.dropin_invite", "core.call_which"},
        "house_facts": {"core.house_check_details"},
        "friend_houses": {"core.friend_houses_send", "core.friend_houses_body"},
        "music_alias": {"core.alias_replace", "core.alias_target"},
        "voice": {"core.voice_download"},
        "printing": {
            "core.print_confirm", "core.print_pick", "core.print_printer", "core.printer_add",
            "core.printer_pick", "core.scan_ready", "core.scan_more", "core.scan_read", "core.scan_read_all",
                "core.print_test",
        },
        "lists": {"core.lists_create", "core.lists_clear", "core.lists_delete", "core.lists_add_which",
                  "core.lists_name_what"},
        "voice_notes": {"core.note_what"},
        "documents": {
            "core.doc_pick", "core.doc_length", "core.doc_more", "core.doc_paused",
            "core.letter_author", "core.letter_dictation",
        },
        "media_search": {"core.media_send"},
        "guest_wifi": {"core.guest_wifi_offer", "core.guest_wifi_print", "core.guest_wifi_show"},
        # N20: "What should I announce?", and typed chat's read-back of the reply.
        "intercom": {"core.intercom_what", "core.intercom_confirm", "core.intercom_tale"},
        "timer": {"core.timer_how_long"},
        # 1.6.0: "remember to call mom" … "Should I remind you at a time?"
        "reminder": {"core.alarm_what_time", "core.reminder_what_when", "core.remind_at_offer"},
        # 1.6.0: a cooking step's "Should I set a 25 minute timer?"
        "cooking": {"core.cooking_timer"},
    }
    for name, kinds in expected.items():
        assert set(HANDLER_BY_NAME[name].confirmation_kinds) == kinds
    for h in HANDLERS:
        if h.name not in expected:
            assert h.confirmation_kinds == (), (
                f"{h.name} grew confirmation_kinds — add it to this table"
            )


def test_greedy_catchall_stays_in_the_last_core_media_band() -> None:
    """The mechanical "prove you don't poach `play X`" rule (§4.2): the
    only unanchored single-capture catch-all core owns is music's
    ``^play (.+)$``, and every handler in a LATER band must not declare
    one that could shadow an earlier anchored phrase. (Plugins get the
    band ≥ 900 rule at install time; core's equivalent is this pin.)"""
    music = HANDLER_BY_NAME["music"]
    greedy = [fp.pattern.pattern for fp in music.fast_paths if fp.pattern.pattern == r"^play (.+)$"]
    assert greedy, "music lost its ^play (.+)$ catch-all"
    # Everything banded after music must be anchored beyond a bare verb.
    for h in HANDLERS:
        if h.priority_band <= music.priority_band:
            continue
        for fp in h.fast_paths:
            assert fp.pattern.pattern != r"^play (.+)$"
