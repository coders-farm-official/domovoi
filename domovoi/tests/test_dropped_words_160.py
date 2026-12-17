"""Dropped small words (1.6.0): STT drops "a", "the", "my", "for", "to",
"an", and a command that routed with them must route without them.

Each fix makes the small word optional inside its own closed, anchored
pattern; nothing strips words globally, and no open-slot capture is
normalized. Every dropped form is tested with its full form and the
neighbours that must keep routing as before.
"""

from __future__ import annotations

import pytest

from domovoi.router import plan_route


def _plan(said: str) -> str | None:
    p = plan_route(said)
    return p.handler.name if p else None


@pytest.mark.parametrize(("said", "handler"), [
    # 1. music: a vague play, and "pick"
    ("play music", "music"), ("play songs", "music"), ("play tunes", "music"),
    ("play some tunes", "music"), ("play me some music", "music"),
    ("pick song", "music"), ("pick me a track", "music"), ("pick a song", "music"),
    # 2. timer
    ("set timer for 5 minutes", "timer"), ("set timer 5 minutes", "timer"),
    ("start a timer for 5 minutes", "timer"), ("make a timer for 5 minutes", "timer"),
    ("set the timer for 5 minutes", "timer"), ("timer 5 minutes", "timer"),
    ("set a timer for 5 minutes", "timer"), ("timer for ten minutes", "timer"),
    # 3. transport without a room
    ("skip the song", "music"), ("pause the song", "music"), ("stop playing", "music"),
    ("turn off the music", "music"), ("turn the music off", "music"),
    ("what song is playing", "music"), ("skip song", "music"), ("next one", "music"),
    ("pause song", "music"), ("resume music", "music"),
    ("pause", "music"), ("stop the music", "music"), ("next song", "music"),
    # 4. volume
    ("turn volume up", "music"), ("turn up volume", "music"), ("turn music down", "music"),
    ("turn sound up", "music"), ("turn the volume up", "music"), ("turn it down", "music"),
    # 5. playlists
    ("play favorites", "playlist"), ("shuffle favorites", "playlist"),
    ("play my favorites", "playlist"), ("add this song to my workout playlist", "playlist"),
    ("add this track to workout playlist", "playlist"), ("add this to my workout playlist", "playlist"),
    # 6. reminders
    ("remind me call mom in 10 minutes", "reminder"), ("remind me call mom tomorrow at 9", "reminder"),
    ("remind me to call mom in 10 minutes", "reminder"), ("remind me in 10 minutes", "reminder"),
    # 7. calendar
    ("what's on calendar today", "calendar"), ("what's on my calendar today", "calendar"),
    ("what's next on calendar", "calendar"), ("what's next on my calendar", "calendar"),
    ("check calendar for friday", "calendar"),
    # 8. intercom
    ("make announcement", "intercom"), ("make an announcement", "intercom"),
    ("i have announcement", "intercom"), ("make announcement that dinner is ready", "intercom"),
])
def test_dropped_and_full_forms_route(said: str, handler: str) -> None:
    assert _plan(said) == handler


@pytest.mark.parametrize(("said", "handler"), [
    # Titles with the small words still search, never a control.
    ("play the weeknd", "music"), ("play take me to church", "music"),
    ("play music sounds better with you", "music"),
    # A "pick" that names something is not random.
    ("pick songs about rain", None),
    # A reminder with no connector never starts like a statement or a time.
    ("remind me later", None), ("remind me tomorrow", "reminder"),
    ("what's next", "music"),
])
def test_neighbours_keep_their_route(said: str, handler: str | None) -> None:
    assert _plan(said) == handler


def test_the_random_pick_is_not_a_title_search() -> None:
    from domovoi.handlers.music import _PLAY_ANY_RE, _PLAY_RANDOM_RE

    for said in ("pick song", "pick me a track", "play tunes"):
        assert _PLAY_RANDOM_RE.match(said)
    assert not _PLAY_RANDOM_RE.match("play the weeknd") and _PLAY_ANY_RE.match("play the weeknd")


def test_the_reminder_task_is_kept_whole() -> None:
    from domovoi.handlers import reminder as r

    m = r._CREATE_RE.match("remind me call mom in 10 minutes")
    assert m and m.group("message") == "call mom" and m.group("duration") == "10 minutes"
    m = r._CREATE_TASK_AT_RE.match("remind me call mom tomorrow at 9")
    assert m and m.group("message") == "call mom" and m.groupdict().get("connector") is None
    m = r._CREATE_TASK_AT_RE.match("remind me about the dentist on friday at 9")
    assert m and m.group("connector") == "about" and m.group("message") == "the dentist"
    # No connector, and the next word is not an action: not this grammar.
    for said in ("remind me in 10 minutes", "remind me the dentist in 10 minutes",
                 "remind me it in 10 minutes", "remind me that in 10 minutes",
                 "remind me tomorrow at 9", "remind me later in 10 minutes"):
        assert not r._CREATE_RE.match(said), said
        assert not r._CREATE_TASK_AT_RE.match(said), said
    # "remind me in 10 minutes" is still the duration-first grammar.
    m = r._CREATE_IN_RE.match("remind me in 10 minutes")
    assert m and m.group("duration") == "10 minutes" and m.group("message") is None


def test_the_timer_duration_and_label_are_kept() -> None:
    from domovoi.handlers import timer as t

    for said in ("set timer for 5 minutes", "start a timer 5 minutes", "timer 5 minutes",
                 "set the timer for 5 minutes"):
        m = t._CREATE_RE.match(said)
        assert m and m.group("duration") == "5 minutes", said
    m = t._CREATE_RE.match("set timer for 5 minutes for pasta")
    assert m and m.group("label") == "pasta"
    assert not t._CREATE_RE.match("set timer")
    assert not t._CREATE_RE.match("timer")


def test_the_playlist_name_is_kept() -> None:
    from domovoi.handlers import playlist as p

    for said in ("add this song to my workout playlist", "add this track to workout playlist",
                 "add this to the workout playlist", "add it to my workout playlist"):
        m = p._ADD_TO_PLAYLIST_RE.match(said)
        assert m and m.group(1) == "workout", said


@pytest.mark.parametrize("said", ["what is calendar", "what's schedule", "what is diary",
                                  "what is agenda", "what's calendar like"])
def test_what_is_a_word_is_not_a_calendar_read(said: str) -> None:
    """Security's note on 4880c660a: a bare "what is calendar" asks what
    the word means; only "my/the/our calendar" reads it out."""
    from domovoi.handlers.household_calendar import _WHATS_ON_PATTERNS

    assert _plan(said) != "calendar"
    assert not any(p.match(said) for p in _WHATS_ON_PATTERNS)


@pytest.mark.parametrize("said", ["what's my calendar", "what is the schedule today",
                                  "what's our agenda like", "what's on calendar today"])
def test_the_calendar_read_outs_still_route(said: str) -> None:
    assert _plan(said) == "calendar"
