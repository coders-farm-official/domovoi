from __future__ import annotations

import asyncio
import dataclasses
import logging
import re
import random
import time
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from domovoi import interim, off_answers
from domovoi.capabilities import (
    CAPABILITIES,
    STREAMING_SEARCH_PROVIDER,
)
from domovoi.clients.mpd import (
    MPDNotPlaying,
    MPDNotProvisioned,
    get_mpd_client_for,
    iter_mpd_clients,
    mpd_stream_url_for,
    prepare_library_track,
)
from domovoi.db.repositories import SessionRepository
from domovoi.handlers.base import FastPath, Handler, HandlerDisplay
from domovoi.handlers.music_choice import MUSIC_CHOICE_KIND, MusicChoiceMixin
from domovoi.handlers.music_misheard import (
    MISHEARD_KIND,
    UNHEARD_KIND,
    WHAT_TO_PLAY_KIND,
    MusicMisheardMixin,
    asked_for_anything,
    asks_to_shuffle_in_chat,
    grounded,
)
from domovoi.handlers.music_queue_voice import ROOM_SUFFIXABLE as _QUEUE_ROOM_PATTERNS
from domovoi.handlers.music_queue_voice import MusicQueueMixin
from domovoi.handlers.music_rooms import (
    GROUP_JOIN_RE,
    GROUP_LEAVE_RE,
    GROUP_PLACE_RE,
    GROUP_SHARE_RE,
    GROUP_WHICH_RE,
    ROOM_OR_TITLE_KIND,
    ROOM_PLAY_RE,
    STOP_HERE_RE,
    STOP_ONLY_RE,
    MusicRoomsMixin,
    control_room_patterns,
)
from domovoi.handlers.shared import phone_play
from domovoi import music_listens
from domovoi.handlers.shared.play_history import record_media_play
from domovoi.models import Context, Intent, Response
from domovoi.log_privacy import said
from domovoi import stream_watchdog
from domovoi.music_pause import note_paused_by_person

# Session-context keys for the external-streaming seam. A registered
# streaming-search provider's plays are stamped here so smart-skip can
# search for "another one like it" without core knowing any provider
# vocabulary. (Stage C3 re-homes provider-private state under the
# plugins namespace; these three stay core-owned because core writes
# and reads them.)
_LAST_PLAY_SOURCE_KEY = "last_play_source"
_LAST_STREAM_QUERY_KEY = "last_stream_query"
_LAST_STREAM_TITLE_KEY = "last_stream_title"

log = logging.getLogger(__name__)


def _stream_listener(ctx: Context):
    """Around a provider's stream: Up next follows it with the speaker's
    taste (None: an unrecognised voice, the household) when it ends
    (domovoi/up_next/rooms.py ``follow_stream``)."""
    from domovoi.up_next import rooms as up_next_rooms

    return up_next_rooms.listening_as(getattr(ctx, "person_id", None))


#: What the room hears when a play request's online search is slow. It
#: never names where the search goes.
STILL_LOOKING_TEXT = "Still looking…"


async def _still_looking_after(ctx: Context, handler: str, work: Any) -> Any:
    """Await ``work`` (a provider's search-and-play), saying
    :data:`STILL_LOOKING_TEXT` in the room as the turn's interim line when
    it isn't done in time (domovoi/interim.py: a voice turn only, never in
    the turn's first interim.INTERIM_AFTER_SEC, once per turn). The work
    carries on meanwhile and its result or error comes back as is."""
    return await interim.while_waiting(ctx, work, STILL_LOOKING_TEXT, handler=handler)


class _PlayerUnreachable(Exception):
    """The room's music player didn't answer a queue read (see
    ``MusicHandler._queue_place``): the skip says so without trying it
    again in another way."""


# A song asked for by words from its lyrics (lyric search, handlers/shared/
# lyric_search.py): "play the song that goes …", "put on that track where
# she sings …", and "what's the song that goes …" / "who sings the song
# with the words …". These come FIRST in the fast paths: the lyric may hold
# a " by " that _PLAY_ARTIST_RE would split, and "do i have the song that
# goes …" must reach music before the library handler's "do i have" (band
# 310). "a song that goes with rain" is a mood, not lyrics: "a" is
# deliberately not one of the articles; and "goes" is never a song's words
# when what follows is a mood or pairing ("the song that goes well with a
# rainy day", "... goes with dinner") or, said whole, a place in a list
# ("which song goes next on the playlist", "what song goes after this
# one"). Only said whole: a line may START with such a word ("the song that
# goes last night we ...", "... goes before the kettle sings ...").
_LYRIC_SONG = r"(?:song|one|track|tune)"
_LIST_PLACE = (
    r"(?: (?:on|in|of) (?:the|my|this|that|our|your) "
    r"(?:playlist|queue|list|album|record|mix|set|setlist|tape|cd|disc|side))"
)
_AFTER_THIS = r"(?: (?:after|before) (?:this|that|it)(?: one| song| track| tune)?)"
_PLACE_END = r"(?: please| now)?[?.!]*$"
_LYRIC_GOES = (
    r"goes"
    r"(?! (?:(?:well|best|good|great|nicely) )?with\b)"
    r"(?! (?:next|first|last)(?:" + _LIST_PLACE + r"|" + _AFTER_THIS + r")*" + _PLACE_END + r")"
    r"(?!" + _AFTER_THIS + _LIST_PLACE + r"?" + _PLACE_END + r")"
)
_LYRIC_INTRO = (
    r"(?:"
    r"(?:that|which) (?:" + _LYRIC_GOES + r"|says|sings|has the (?:lyrics?|words?|line))"
    r"|(?:where|in which) (?:he|she|they|it|you|someone|somebody) (?:sings?|says?|" + _LYRIC_GOES + r")"
    r"|with the (?:lyrics?|words?|line)"
    r"|with (?:lyrics|words)"
    r"|" + _LYRIC_GOES +
    r")"
    r"(?:,? (?:something |kind of |kinda )?like)?"
)
_LYRIC_TAIL = r"[,:]? ['\"\u201c\u2018]?(?P<lyrics>.+?)['\"\u201d\u2019]?"
# "cue up": how Whisper often writes a spoken "queue up".
_LYRIC_PLAY_VERB = (
    r"(?:play|put on|queue up|cue up|i want to hear|i wanna hear|let me hear|let's hear)(?: me)? "
)
_LYRIC_PLAY_RE = re.compile(
    r"^" + _LYRIC_PLAY_VERB + r"(?:the|that|this) " + _LYRIC_SONG + r" " + _LYRIC_INTRO + _LYRIC_TAIL + r"$"
)
# The same with the artist named: "play the song by the example band that
# goes …", "put on the example band song with the words …". After the two
# above, so a song's words are never read as an artist when they fit them.
_LYRIC_PLAY_BY_RE = re.compile(
    r"^" + _LYRIC_PLAY_VERB + r"(?:the|that) " + _LYRIC_SONG + r" by (?P<artist>.+?) "
    + _LYRIC_INTRO + _LYRIC_TAIL + r"$"
)
_LYRIC_PLAY_ARTISTS_RE = re.compile(
    r"^" + _LYRIC_PLAY_VERB + r"the (?P<artist>.+?) (?:song|track|tune) " + _LYRIC_INTRO + _LYRIC_TAIL + r"$"
)
_LYRIC_FIND_RE = re.compile(
    r"^(?:"
    r"(?:(?:what(?:'s| is| was)(?: the name of)?|which(?: is)?|name|find(?: me)?|look up|search for"
    r"|who sings|who sang|do you know|do i have|i'm looking for|i am looking for)"
    r" (?:the|that) " + _LYRIC_SONG + r" " + _LYRIC_INTRO + r")"
    r"|(?:what|which) " + _LYRIC_SONG + r" (?:" + _LYRIC_GOES + r"|says|has the (?:lyrics?|words?|line))"
    r"(?:,? (?:something |kind of |kinda )?like)?"
    r")" + _LYRIC_TAIL + r"$"
)

# What a lyric request says when it plays nothing (contract [V10]). Never
# the words themselves: Domovoi does not say, show or log a lyric back.
_LYRIC_OFF_LEAD = "Finding songs by their words is turned off."
_LYRIC_NONE_TEXT = {
    "disabled": off_answers.with_turn_on(_LYRIC_OFF_LEAD, off_answers.LYRICS_SEARCH),
    "no_lyrics": "I don't have the words to your songs yet.",
    "too_short": "Tell me a few more of the words and I'll look.",
    "too_common": "A lot of your songs have those words. Tell me a few more of them.",
}
_LYRIC_NOT_FOUND_TEXT = "I couldn't find a song in your library with those words."
# The last resort's reading of {"any": X}: X without one of these in front.
_LYRIC_CARRIERS = ("the song ", "song ", "the track ", "track ", "the one ")

_PLAY_ARTIST_RE = re.compile(r"^play (.+?) (?:by|from) (.+)$")
# The artist first, then the song: "play lil seeto, the song glitch
# again", "play holla cheese the song bff4l". Read as a title and an
# artist, so "the song" and the comma never reach a search, and a title
# holding " by " ("stand by me") is not split. Never "play the song …"
# itself, nor a line of lyrics ("… the song that goes", lyric search).
_PLAY_ARTIST_SONG_RE = re.compile(
    r"^play (?!the (?:song|track) )(.+?),? the (?:song|track) "
    r"(?:called |named )?(?!(?:that|where|which|who|about|with)\b)(.+)$"
)
# "Play me the song X": "me" names no artist.
_NOT_AN_ARTIST = frozenset({"me", "us", "for me", "for us"})
# Random / shuffle / "just play something." Anchored variants so a stray
# "play a song" doesn't fall through to _PLAY_ANY_RE and hit an external
# provider searching for the literal string "a song" (garbage; see the
# "play some lady gaga / play a song" friction circa 2026-05-07).
_PLAY_RANDOM_RE = re.compile(
    r"^(?:"
    # "play [me] <random-thing>" — each alternative is a complete tail
    # (the trailing $ anchor forbids extra words). Adding a phrase here
    # snatches it from the greedier _PLAY_ANY_RE which would otherwise
    # fuzzy-match and fall through to the external-provider cascade.
    r"play (?:me )?(?:"
        r"a song|some music|something|anything"
        r"|a random song|a random track|a random thing|a random one|a random tune"
        r"|random|random song|random track|random music|random thing|random one|random tune"
        r"|any song|any track|any music"
        r"|something random|anything random"
        r"|some random music|some random song|some random songs|some random tracks"
        # A generic word alone, with or without "a/some/the/any": "play
        # song" (STT dropped the "a" from the owner's "play a song", and
        # "song" went to the title search: "Did you mean SING, or
        # Songer?"), "play music", "play songs", "play some tunes".
        r"|(?:a |some |the |any )?(?:songs?|music|tracks?|tunes?)"
    r")"
    r"|shuffle(?: my (?:library|music))?"
    r"|surprise me"
    # "pick [me] <random-thing> [for me]" — natural alternative verb.
    r"|pick (?:me )?(?:something|anything|one|(?:a |any )?(?:song|track|tune))(?: for me)?"
    r")$"
)


# Titles the LLM tool router might pass as ``args["title"]`` when the
# user actually meant "just play something" — e.g. qwen2.5:14b turns
# "play something random" into a tool call with title="something
# random". Mirrors the regex alternatives above; kept as a set for
# O(1) lookup at dispatch time. Strings are lowercase.
_RANDOM_TITLE_ALIASES = frozenset({
    "something", "anything", "random",
    "a song", "some music",
    "a random song", "a random track", "a random thing",
    "a random one", "a random tune",
    "random song", "random track", "random music",
    "random thing", "random one", "random tune",
    "any song", "any track", "any music",
    "something random", "anything random",
    "some random music", "some random song",
    "some random songs", "some random tracks",
})
# The generic words alone (_GENERIC_PHRASES): never a fuzzy title search. A
# library track whose title is exactly one of the nouns ("Song", "Music",
# case and punctuation aside) is asked about instead: "Do you want the song
# called Music?" "Something" / "anything" keep shuffling as before, even
# with a track called "Something" (the most common request stays one step).
_GENERIC_NOUNS = ("song", "songs", "music", "track", "tracks", "tune", "tunes")
_GENERIC_PHRASES = frozenset(f"{d}{n}" for d in ("", "a ", "some ", "the ", "any ") for n in _GENERIC_NOUNS)
_RANDOM_TITLE_ALIASES = _RANDOM_TITLE_ALIASES | _GENERIC_PHRASES
#: The yes/no asked when a generic word is also a track's exact title.
GENERIC_OR_TITLE_KIND = "core.music_generic_or_title"
GENERIC_OR_TITLE_TTL_SEC = 60.0
_PLAY_ANY_RE = re.compile(r"^play (.+)$")

# Leading recency qualifier stripped before a podcast-title match, so
# "play the latest wait what" searches subscriptions for "wait what", not
# "the latest wait what". See _podcast_show_candidate.
_RECENCY_PREFIX_RE = re.compile(r"^(?:the )?(?:latest|newest|last)\s+")


def _podcast_show_candidate(query: dict) -> str:
    """The show name the podcast fallback should match for an ambiguous
    "play …" that missed the local library. Prefer the "from/by X" part
    (``artist``) — the entity in "play the latest from Wait What" — else the
    free text (``any``/``title``) with a leading recency word stripped, so
    the subscription-title LIKE match lands cleanly."""
    cand = (query.get("artist") or query.get("any") or query.get("title") or "").strip()
    return _RECENCY_PREFIX_RE.sub("", cand).strip()
# The room-less forms of music_rooms.CONTROL_ALIASES ("pause the song",
# "stop playing", "skip the song", "what song is playing") and their
# dropped-word forms are the same controls (1.6.0).
_PAUSE_RE = re.compile(r"^(?:pause|pause (?:the )?(?:music|song|track))$")
# A bare "play" after a pause is "carry on" (owner, 2026-11-15: "Domovoi,
# play" fell through to Q&A). Never "play music" / "play something", which
# the random paths own.
_RESUME_RE = re.compile(
    r"^(?:resume|resume the music|continue|continue the music|continue playing"
    r"|unpause|unpause the music|resume playing|resume music"
    r"|start the music again|play the music again)$"
)
# Bare "play" / "play again" resume too, but as their own path: inside the
# room-control pattern built from _RESUME_RE, "play in the garage" would
# steal a song called "In the Garage".
_PLAY_BARE_RE = re.compile(r"^(?:play|play again)$")
_STOP_RE = re.compile(
    r"^(?:stop|stop (?:the )?(?:music|song)|stop playing"
    r"|(?:turn|shut) off (?:the )?music|(?:turn|shut) (?:the )?music off)$"
)
# Includes "skip this / skip it / skip this one / skip this song / skip
# this track" — voice-natural ways of saying "next" without saying the
# word "next." Same dispatch as _NEXT.
_NEXT_RE = re.compile(
    r"^(?:"
    r"next|skip|next song|next track|next one"
    r"|skip (?:this|it|this one|this song|this track|song|track|the song|the track|that song)"
    r")$"
)
# "skip this" alone: the same skip, on the longer hold, because it also
# starts "skip this artist" (music_queue_voice.py). Its path comes before
# _NEXT_RE's, which still matches it.
_SKIP_THIS_RE = re.compile(r"^skip this$")
# "play next" / "play the next song" are a skip, never "play <X> next"
# (music_queue_voice.PLAY_NEXT_RE) nor a search for a song called "next".
# Its own path, never an early commit: "play the next" also starts "play
# the next episode".
_PLAY_NEXT_SKIP_RE = re.compile(r"^play (?:the )?next(?: song| track| one)?(?: please)?$")
_PREV_RE = re.compile(r"^(?:previous|back|previous song|previous track|go back)$")
# "Who is this?" with music on means the song (2026-11-17 live: the Q&A
# model answered a member room's "who is this?" with a made-up singer).
_NOW_PLAYING_RE = re.compile(
    r"^(?:what(?:'s| is) playing|what song is this|what is this song|who sang that|who sings this"
    r"|what song is playing"
    r"|who(?:'s| is) this|who(?:'s| is) singing|who(?:'s| is) this singing"
    r"|what am i listening to)$"
)
_VOLUME_SET_RE = re.compile(r"^(?:set (?:the )?volume to|volume) (\d{1,3})$")
# Volume is among the most-said things in the house, so it must stay on the
# fast path across the phrasings people actually use. The original patterns
# only accepted "volume up" / "louder" / "turn it up"; the very natural
# "turn the volume up" and "turn up the volume" missed and fell through to
# the LLM router — a few seconds instead of ~20 ms on a CPU host, on a
# command said many times a day. Still fully anchored (the router lowercases
# and strips trailing punctuation first), so nothing matches by accident.
_VOLUME_UP_RE = re.compile(
    r"^(?:volume up"
    r"|louder"
    r"|turn (?:it|(?:the )?(?:volume|music|sound)) up"
    r"|turn up (?:the )?(?:volume|music|sound))$"
)
_VOLUME_DOWN_RE = re.compile(
    r"^(?:volume down"
    r"|quieter|softer"
    r"|turn (?:it|(?:the )?(?:volume|music|sound)) down"
    r"|turn down (?:the )?(?:volume|music|sound))$"
)

# The same controls for a named room: "stop the music in the garage",
# "what's playing in the office", "turn it up in the den" (music_rooms.py).
# _CONTROL_HEAD_RE is the control alone, for telling the command from its
# place when the words split more than one way.
# _ROOM_FIRST_RE: the place said first — "in the garage, play some jazz".
# The queue's closed commands (music_queue_voice.py) take a room too:
# "what's next in the garage", "clear the queue in the office".
_ROOM_CONTROL_RE, _CONTROL_HEAD_RE, _ROOM_FIRST_RE = control_room_patterns([
    _PLAY_RANDOM_RE, _PAUSE_RE, _RESUME_RE, _STOP_RE, _NEXT_RE, _PREV_RE,
    _NOW_PLAYING_RE, _VOLUME_SET_RE, _VOLUME_UP_RE, _VOLUME_DOWN_RE,
    *_QUEUE_ROOM_PATTERNS,
])

# Volume is presented to the user as a 1-10 knob — people say "set it to 5",
# not "to 50%". Level 1 maps to 50% hardware (below that the line-level output
# is unusably quiet) and level 10 to 100%, evenly spaced. A spoken number
# outside 1-10 is clamped: "set it to 50" lands at max, "set it to 0" at the
# floor. Internally the satellite still works in hardware %, so the handler
# maps the level to a % to send, and maps the satellite's reported % back to
# the nearest level for relative "turn it up / down" notches.
_VOLUME_MIN_LEVEL = 1
_VOLUME_MAX_LEVEL = 10
_VOLUME_FLOOR_PCT = 50   # level 1
_VOLUME_TOP_PCT = 100    # level 10


def _clamp_level(level: int) -> int:
    return max(_VOLUME_MIN_LEVEL, min(_VOLUME_MAX_LEVEL, int(level)))


def level_to_percent(level: int) -> int:
    """1-10 knob level → hardware %, even steps from 50% (1) to 100% (10):
    1→50 2→56 3→61 4→67 5→72 6→78 7→83 8→89 9→94 10→100."""
    level = _clamp_level(level)
    span = _VOLUME_TOP_PCT - _VOLUME_FLOOR_PCT
    steps = _VOLUME_MAX_LEVEL - _VOLUME_MIN_LEVEL
    return round(_VOLUME_FLOOR_PCT + (level - _VOLUME_MIN_LEVEL) * span / steps)


def percent_to_level(percent: int) -> int:
    """Hardware % → nearest 1-10 knob level. Tolerant of amixer step
    quantization and manual mixer changes (snaps to the closest notch)."""
    span = _VOLUME_TOP_PCT - _VOLUME_FLOOR_PCT
    steps = _VOLUME_MAX_LEVEL - _VOLUME_MIN_LEVEL
    return _clamp_level(round((percent - _VOLUME_FLOOR_PCT) * steps / span) + _VOLUME_MIN_LEVEL)
# Manual library rescan. Needed on the Windows + Docker Desktop setup because
# inotify events from the host filesystem don't propagate through the bind
# mount, so MPD's auto_update doesn't fire when files are added by hand.
_RESCAN_RE = re.compile(
    r"^(?:rescan|update|refresh)(?: (?:my|the))? (?:music )?library$"
    r"|^scan for new (?:music|songs|tracks)$"
)


def _clean_capture(s: str) -> str:
    """Strip whitespace and trailing punctuation from a regex capture group.

    Whisper's transcripts often end with a period or other terminal
    punctuation (e.g. "Play Sunny Day by Akon."), and the greedy `.+`
    in the play patterns captures it. That extra char fails downstream
    substring searches against filenames that don't contain it.
    """
    return s.strip().rstrip(".,!?")


def _lyric_readings(query: dict, said: str | None = None) -> list[tuple[str, str | None]]:
    """The last resort's readings of a "play …" request as a lyric
    (contract [V21]), as (phrase, artist filter): ``{"any": X}`` → X
    without one leading "the song " / "song " / "the track " / "track " /
    "the one "; ``{"title": T, "artist": A}`` → the words as said (``said``,
    else "T by A") unfiltered, then T by the artist A; a title alone → T.
    An artist-only request has none."""
    free = str(query.get("any") or "").strip()
    title = str(query.get("title") or "").strip()
    artist = str(query.get("artist") or "").strip()
    if free:
        low = free.lower()
        for carrier in _LYRIC_CARRIERS:
            if low.startswith(carrier) and free[len(carrier):].strip():
                free = free[len(carrier):].strip()
                break
        return [(free, None)]
    if title and artist:
        whole = (said or "").strip() or f"{title} by {artist}"
        return [(whole, None), (title, artist)]
    if title:
        return [(title, None)]
    return []


# Lyric search's decisions, best first: a reading that plays beats one that
# asks, which beats one that finds nothing.
_LYRIC_RANK = {"play": 2, "ask": 1, "none": 0}
# Answers no other reading of the same words can change.
_LYRIC_FINAL_REASONS = frozenset({"disabled", "no_lyrics", "too_short"})


def _lyric_play_readings(phrase: str, artist: str | None = None) -> list[tuple[str, str | None]]:
    """The readings of an explicit "play the song that goes …" (lyric
    search's (words, artist filter) pairs, [Q34]), the earlier winning a
    tie:

    * the artist named in the request ("the song by X that goes …", "the X
      song that goes …") → the words with that artist, then the words alone
      (the "artist" may be another word — "the slow song that goes …");
    * words that end in " by X" ("… that goes <words> by X") → the words as
      said, then the words before " by " with the artist X (a lyric can hold
      a " by " of its own: "stand by the river door");
    * else the words as said."""
    words = phrase.strip()
    if artist and artist.strip():
        return [(words, artist.strip()), (words, None)]
    head, sep, tail = words.rpartition(" by ")
    if sep and head.strip() and tail.strip():
        return [(words, None), (head.strip(), tail.strip())]
    return [(words, None)]


def _artist_named_on(query: dict, song: dict) -> bool:
    """False only when ``query`` named an artist and ``song`` (an MPD song
    or a library row) is plainly by someone else — the substring searches
    find "ti" inside "Bryson Tiller". No artist named, or none tagged on
    the song, is no contradiction."""
    from domovoi.handlers.shared.spoken_names import names_performer

    named = str(query.get("artist") or "").strip()
    credit = song.get("artist")
    if isinstance(credit, (list, tuple)):
        credit = ", ".join(str(c) for c in credit)
    if not named or not credit:
        return True
    return names_performer(named, str(credit))


def _format_song(song: dict) -> str:
    title = song.get("title") or song.get("file", "this track").split("/")[-1]
    artist = song.get("artist")
    if artist:
        return f"{title} by {artist}"
    return title


class MusicHandler(
    MusicRoomsMixin, MusicQueueMixin, MusicMisheardMixin, MusicChoiceMixin, Handler,
):
    says_own_name = True        # its fixed lines say the name
    name = "music"
    # band rationale: greedy "^play (.+)$" catch-all — after every anchored media band
    #   (spoken_audio 270, radio plugin 280, playlist 290).
    priority_band = 300
    # "Did you mean …?" (music_choice.py), and "the song, or that in the
    # garage?" (music_rooms.py). Only the first takes a free-text reply.
    confirmation_kinds = (
        MUSIC_CHOICE_KIND, ROOM_OR_TITLE_KIND, GENERIC_OR_TITLE_KIND,
        MISHEARD_KIND, UNHEARD_KIND, WHAT_TO_PLAY_KIND,
        # "Should I try another version?" (domovoi/stream_watchdog.py).
        stream_watchdog.RETRY_KIND,
    )
    choice_kinds = (MUSIC_CHOICE_KIND, WHAT_TO_PLAY_KIND)
    display = HandlerDisplay(label="Music", tone="media")
    example_phrases = (
        "play some jazz",
        "pause the music",
        "play some music in the garage",
        "what's playing",
    )
    chat_exposed = True  # organic media tool in chat mode (#8)
    requires_network = "no"

    tool_schema = {
        "name": "music",
        "description": "Control local music playback: play (by title, artist, or words from the song's lyrics), pause, stop, skip, volume, and what's-playing.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "play", "pause", "resume", "stop", "next", "previous",
                        "now_playing", "volume_set", "volume_up", "volume_down",
                        "rescan_library",
                    ],
                },
                "title": {"type": "string", "description": "Song title or free-text query"},
                "artist": {"type": "string"},
                # The description is the one the tool-router A/B kept: the
                # contract's longer wording sent qwen3:8b's "my email alias
                # is …" to music_alias (scripts/eval_routing.py, 2026-10-05).
                "lyrics": {
                    "type": "string",
                    "description": "Words remembered from the song's lyrics, instead of its name",
                },
                "volume": {
                    "type": "integer", "minimum": 1, "maximum": 10,
                    "description": "Volume level on a 1-10 knob (1≈50%, 10=max). Numbers above 10 clamp to 10.",
                },
                "room": {
                    "type": "string",
                    "description": "Only when the person names a room, e.g. 'garage' or 'everywhere'",
                },
            },
            "required": ["action"],
        },
    }

    def __init__(self) -> None:
        self.fast_paths = [
            # Lyric search FIRST (see _LYRIC_PLAY_RE): a lyric may hold a
            # " by " that _PLAY_ARTIST_RE would split. Open slots: never an
            # early commit.
            FastPath(_LYRIC_PLAY_RE, MusicHandler._lyrics_play_from_match),
            FastPath(_LYRIC_FIND_RE, MusicHandler._lyrics_find_from_match),
            FastPath(_LYRIC_PLAY_BY_RE, MusicHandler._lyrics_play_by_from_match),
            FastPath(_LYRIC_PLAY_ARTISTS_RE, MusicHandler._lyrics_play_by_from_match),
            # A command that ends with a place: "play jazz in the garage",
            # "stop the music in the office" (music_rooms.py) — before the
            # "by" split and the catch-all, which would search for "jazz in
            # the garage". A place that isn't one ("the boys in the band")
            # runs the paths below unchanged. Open slots: never early.
            # Groups (rooms sharing one queue, music_rooms.py): "share this
            # with the garage", "play this in the office too", "join the
            # kitchen", "leave the group", "which rooms are playing this" —
            # closed phrasings, before the place paths would read "the
            # office too" as a room.
            FastPath(GROUP_SHARE_RE, MusicHandler._group_share_from_match),
            FastPath(GROUP_JOIN_RE, MusicHandler._group_join_from_match),
            FastPath(GROUP_LEAVE_RE, MusicHandler._group_leave_from_match),
            FastPath(GROUP_WHICH_RE, MusicHandler._group_which_from_match),
            # "Stop here" / "stop the music in the office only": that room
            # alone (it leaves its group); a bare "stop" stops the group.
            # Closed phrasings, before the place paths would read "here
            # only" or "the office only" as a room.
            FastPath(STOP_HERE_RE, MusicHandler._stop_here_from_match),
            FastPath(STOP_ONLY_RE, MusicHandler._stop_only_from_match),
            FastPath(ROOM_PLAY_RE, MusicHandler._room_play_from_match),
            FastPath(_ROOM_CONTROL_RE, MusicHandler._room_control_from_match),
            FastPath(_ROOM_FIRST_RE, MusicHandler._room_first_from_match),
            # A named group said with no "in": "play jazz upstairs". Matches
            # only when the house has a group of that name.
            FastPath(GROUP_PLACE_RE, MusicHandler._room_group_from_match),
            # The room's queue and Up next (music_queue_voice.py, plan §7):
            # before the "by" split and the catch-all, so "play jazz next"
            # isn't a search for "jazz next", nor "play something like
            # this" one for "something like this".
            *self.queue_fast_paths(),
            FastPath(_PLAY_ARTIST_SONG_RE, MusicHandler._play_artist_song_from_match),
            FastPath(_PLAY_ARTIST_RE, MusicHandler._play_artist_from_match),
            # Random/shuffle BEFORE _PLAY_ANY_RE so "play a song" hits the
            # local-library random pick rather than falling through to
            # an external search for the literal string "a song."
            FastPath(_PLAY_RANDOM_RE, MusicHandler._play_random_from_match, early_commit="B"),
            # early_commit (FastPath): the transport and volume phrases are
            # closed ("A"); "go back" also starts "go back a chapter", and a
            # volume number or a random pick can be split by a pause ("B").
            # The one-word forms ("stop", "next", "resume") are held as "B".
            FastPath(_PAUSE_RE, MusicHandler._pause_from_match, early_commit="A"),
            FastPath(_RESUME_RE, MusicHandler._resume_from_match, early_commit="A"),
            FastPath(_PLAY_BARE_RE, MusicHandler._resume_from_match, early_commit="A"),
            FastPath(_STOP_RE, MusicHandler._stop_from_match, early_commit="A"),
            FastPath(_SKIP_THIS_RE, MusicHandler._next_from_match, early_commit="B"),
            FastPath(_NEXT_RE, MusicHandler._next_from_match, early_commit="A"),
            FastPath(_PLAY_NEXT_SKIP_RE, MusicHandler._next_from_match),
            FastPath(_PREV_RE, MusicHandler._prev_from_match, early_commit="B"),
            FastPath(_NOW_PLAYING_RE, MusicHandler._now_playing_from_match, early_commit="A"),
            FastPath(_VOLUME_SET_RE, MusicHandler._volume_set_from_match, early_commit="B"),
            FastPath(_VOLUME_UP_RE, MusicHandler._volume_up_from_match, early_commit="A"),
            FastPath(_VOLUME_DOWN_RE, MusicHandler._volume_down_from_match, early_commit="A"),
            FastPath(_RESCAN_RE, MusicHandler._rescan_from_match),
            # Keep _PLAY_ANY_RE last — it's the greediest pattern and must only
            # match when no more specific play-X-by-Y pattern matched above.
            FastPath(_PLAY_ANY_RE, MusicHandler._play_any_from_match),
        ]

    async def execute(self, intent: Intent, ctx: Context, session: AsyncSession) -> Response:
        return Response(
            text="I didn't catch a music command.",
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    async def execute_from_tool(self, args: dict, ctx: Context, session: AsyncSession) -> Response | None:
        if isinstance(args.get("room"), str) and args["room"].strip():
            # "Play jazz in the garage" as the model read it (music_rooms.py).
            return await self.room_tool_call(args, ctx, session)
        action = args.get("action")
        title = args.get("title")
        artist = args.get("artist")
        volume = args.get("volume")
        if action == "play":
            # Words from the song's lyrics win over a title or an artist:
            # the person described the song by its words ("the one about
            # paper boats sailing down the hall").
            lyrics = args.get("lyrics")
            if isinstance(lyrics, str) and lyrics.strip():
                return await self._play_lyrics(lyrics.strip(), ctx, session, mode="explicit")
            # The tool router fills whatever it could pull from the
            # utterance: a title, an artist, both, or (for "play
            # something") neither. Honor each combination — the earlier
            # bug collapsed EVERY title-less play to a random track, so
            # "play the latest TI song" (which the router routes as
            # artist="TI", no title) threw the artist away and shuffled the
            # library instead of playing any T.I.
            title_clean = (title or "").strip().lower()
            artist_clean = (artist or "").strip()
            if artist_clean.lower() in _RANDOM_TITLE_ALIASES:
                artist_clean = ""
            # The turn's own words: what the model filled in is held to them.
            heard = (ctx.said or "").strip()
            # A shuffle only when nothing in particular was asked for
            # ("surprise me", "put on some music"); else ask what was meant.
            if not artist_clean and (not title_clean or title_clean in _RANDOM_TITLE_ALIASES):
                if (
                    heard
                    and not asked_for_anything(heard, await self._room_names(session, ctx))
                    and not (ctx.trigger == "chat" and asks_to_shuffle_in_chat(heard))
                ):
                    return await self.ask_what_to_play(heard, ctx, session)
            elif heard and ctx.trigger != "chat":
                # (Chat mode's names may come from earlier in the chat.)
                named = [v for v in (title_clean, artist_clean)
                         if v and v not in _RANDOM_TITLE_ALIASES]
                if not any(grounded(v, heard) for v in named):
                    query = {"title": str(title).strip(), "artist": artist_clean} if (
                        title and artist_clean
                    ) else ({"any": str(title).strip()} if title else {"artist": artist_clean})
                    return await self.ask_unheard(query, ctx, session)
            # Explicit "play something / anything / a random song" → shuffle
            # the local library rather than search for that literal string.
            if title_clean in _RANDOM_TITLE_ALIASES:
                if artist_clean:
                    return await self._play({"artist": artist_clean}, ctx, session)
                return await self._vague_play(title_clean, ctx, session)
            if title and artist_clean:
                return await self._play({"title": title, "artist": artist_clean}, ctx, session)
            if title:
                return await self._play({"any": title}, ctx, session)
            if artist_clean:
                # Artist only ("play some Adele", "play the new TI song"):
                # search by artist locally, then fall through to the cascade —
                # never silently substitute a random track.
                return await self._play({"artist": artist_clean}, ctx, session)
            # Nothing usable at all → treat as "surprise me."
            return await self._play_random(ctx, session)
        if action == "pause":
            return await self._simple_ack("pause", ctx)
        if action == "resume":
            return await self._simple_ack("resume", ctx)
        if action == "stop":
            return await self._simple_ack("stop", ctx)
        if action == "next":
            # The same skip as the spoken "next" / "skip" fast path: a room
            # playing a queue goes on to the queue's next song (see
            # _smart_skip). This used to be MPD's bare next, so a "next" the
            # tool model routed ended a single-song play where the fast
            # path's "next" picked another track.
            return await self._smart_skip(ctx, session)
        if action == "previous":
            return await self._simple_ack("previous", ctx)
        if action == "now_playing":
            return await self._now_playing(ctx)
        if action == "volume_set" and volume is not None:
            return await self._volume_set(int(volume), ctx)
        if action == "volume_up":
            return await self._volume_bump(+1, ctx)
        if action == "volume_down":
            return await self._volume_bump(-1, ctx)
        if action == "rescan_library":
            return await self._rescan_library(ctx)
        # Not an action this tool has (or none at all): declined, so the
        # Q&A model answers the turn. Never "I don't know how to <action>
        # ..." — with an empty action that was a garbled sentence (LLM-01).
        return None

    async def _room_names(self, session: AsyncSession, ctx: Context) -> list[str]:
        """The rooms' names, so "put on some music in the den" names no song."""
        from domovoi.handlers.shared import house_names

        names = list(house_names._NAMES.get("room_names") or [])
        return [*names, *(house_names._NAMES.get("rooms") or {}), ctx.room_id or ""]

    # ─── Fast-path adapters ─────────────────────────────────────────────
    async def _lyrics_play_from_match(self, m, ctx, session):
        return await self._play_lyrics(_clean_capture(m.group("lyrics")), ctx, session, mode="explicit")

    async def _lyrics_find_from_match(self, m, ctx, session):
        return await self._play_lyrics(_clean_capture(m.group("lyrics")), ctx, session, mode="identify")

    async def _lyrics_play_by_from_match(self, m, ctx, session):
        return await self._play_lyrics(
            _clean_capture(m.group("lyrics")), ctx, session, mode="explicit",
            artist=_clean_capture(m.group("artist")),
        )

    async def _play_artist_from_match(self, m, ctx, session):
        # ``said``: the words after "play", whole — the last resort reads
        # "play stand by the river door" as a lyric before the split.
        return await self._play(
            {"title": _clean_capture(m.group(1)), "artist": _clean_capture(m.group(2))},
            ctx,
            session,
            said=_clean_capture(m.group(0)[len("play "):]),
        )

    async def _play_artist_song_from_match(self, m, ctx, session):
        artist, title = _clean_capture(m.group(1)), _clean_capture(m.group(2))
        if artist.lower() in _NOT_AN_ARTIST:
            return await self._play({"any": title}, ctx, session)
        return await self._play(
            {"title": title, "artist": artist},
            ctx,
            session,
            said=_clean_capture(m.group(0)[len("play "):]),
        )

    async def _play_any_from_match(self, m, ctx, session):
        return await self._play({"any": _clean_capture(m.group(1))}, ctx, session)

    async def _play_random_from_match(self, m, ctx, session):
        phrase = re.sub(r"^play (?:me )?", "", m.group(0).strip().lower())
        return await self._vague_play(phrase, ctx, session)

    # ── "play song", "play music": play something (never a title search) ──
    async def _vague_play(self, phrase: str, ctx: Context, session: AsyncSession) -> Response:
        """A request that names no song: shuffle the library, as "play
        something" does. A generic word alone ("song", "music") that is
        ALSO a track's exact title is asked about first (never fuzzy:
        "song" no longer offers "SING" or "Songer")."""
        key = " ".join(re.sub(r"[^\w\s]", " ", (phrase or "").lower()).split())
        if key in _GENERIC_PHRASES:
            track = await self._exact_title(key.split()[-1], session)
            if track is not None:
                return await self._ask_generic_or_title(track, key.split()[-1], ctx, session)
        return await self._play_random(ctx, session)

    async def _exact_title(self, noun: str, session: AsyncSession) -> dict[str, Any] | None:
        """A library track titled exactly ``noun`` (case and punctuation
        aside), or None."""
        try:
            row = (await session.execute(text(
                "SELECT id, title, artist FROM library_tracks "
                "WHERE btrim(regexp_replace(lower(title), '[^[:alnum:]]+', ' ', 'g')) = :t "
                "ORDER BY id LIMIT 1"), {"t": noun})).first()
        except Exception as e:  # noqa: BLE001 - no question then; shuffle as before
            log.info("music: the exact-title check failed (%s)", type(e).__name__)
            return None
        if row is None:
            return None
        return {"id": int(row[0]), "title": str(row[1] or ""), "artist": row[2]}

    async def _ask_generic_or_title(
        self, track: dict[str, Any], noun: str, ctx: Context, session: AsyncSession,
    ) -> Response:
        import time

        from domovoi.confirmations import request_confirmation
        from domovoi.handlers.shared.library_match import EntityRef

        what = "some music" if noun == "music" else "something"
        # A question, with what a no does (domovoi/asking.py).
        prompt = f"Do you want the song called {track['title']}? Say yes for that song, or no for {what}."
        ref = EntityRef(type="track", key=str(track["id"]), label=track["title"],
                        artist_label=track.get("artist") or None)
        try:
            await request_confirmation(
                session, ctx.session_id, kind=GENERIC_OR_TITLE_KIND, handler=self.name,
                data={"ref": ref.to_dict(), "expires_at": time.time() + GENERIC_OR_TITLE_TTL_SEC},
                prompt=prompt,
            )
        except Exception as e:  # noqa: BLE001 - no question then; shuffle as before
            log.warning("music: couldn't park the song-or-shuffle question: %s", e)
            return await self._play_random(ctx, session)
        return Response(text=prompt, session_id=ctx.session_id, matched_handler=self.name,
                        expect_followup=True)

    async def _answer_generic_or_title(
        self, data: dict[str, Any], affirmative: bool, ctx: Context, session: AsyncSession,
    ) -> Response:
        import time

        from domovoi.handlers.shared import library_match
        from domovoi.handlers.shared.library_match import EntityRef

        try:
            expired = time.time() > float(data.get("expires_at"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            expired = True
        if not affirmative:
            return await self._play_random(ctx, session)
        if expired:
            # A late "yes" meant the song: say so rather than shuffle.
            return Response(text="I've lost track of that one. What would you like to hear?",
                            session_id=ctx.session_id, matched_handler=self.name)
        ref = EntityRef.from_dict(data.get("ref"))
        cand = await library_match.candidate_from_ref(session, ref) if ref is not None else None
        if cand is None:
            return await self._play_random(ctx, session)
        return await self.play_candidate(cand, ctx, session)

    async def handle_confirmation(self, kind, data, affirmative, ctx, session):
        if kind == stream_watchdog.RETRY_KIND:
            return await self._answer_stream_retry(data, affirmative, ctx, session)
        if kind == GENERIC_OR_TITLE_KIND:
            return await self._answer_generic_or_title(data, affirmative, ctx, session)
        return await super().handle_confirmation(kind, data, affirmative, ctx, session)

    async def _pause_from_match(self, m, ctx, session):
        return await self._simple_ack("pause", ctx)

    async def _resume_from_match(self, m, ctx, session):
        return await self._simple_ack("resume", ctx)

    async def _stop_from_match(self, m, ctx, session):
        # A bare "stop" while a timer or an alarm is going off in this room
        # silences that first, as the room display's stop button does
        # (1.4.0); the next "stop" stops the music. Only the bare word said
        # in a room: "stop the music" (the dashboard's Stop sends it too)
        # always means the music, and with nothing ringing "stop" is the
        # music's as before. A test's stand-in session is not asked.
        if (
            m.group(0) == "stop"
            and ctx.satellite_room_id is not None
            and isinstance(session, AsyncSession)
        ):
            from domovoi.room_display import stop_ringing_by_voice

            if await stop_ringing_by_voice(session, ctx.satellite_room_id, ctx.app) is not None:
                return Response(text="Okay.", session_id=ctx.session_id, matched_handler=self.name)
        return await self._simple_ack("stop", ctx)

    async def _next_from_match(self, m, ctx, session):
        return await self._smart_skip(ctx, session)

    async def _prev_from_match(self, m, ctx, session):
        return await self._simple_ack("previous", ctx)

    async def _now_playing_from_match(self, m, ctx, session):
        return await self._now_playing(ctx)

    async def _volume_set_from_match(self, m, ctx, session):
        return await self._volume_set(int(m.group(1)), ctx)

    async def _volume_up_from_match(self, m, ctx, session):
        return await self._volume_bump(+1, ctx)

    async def _volume_down_from_match(self, m, ctx, session):
        return await self._volume_bump(-1, ctx)

    async def _rescan_from_match(self, m, ctx, session):
        return await self._rescan_library(ctx)

    # ─── Core actions ───────────────────────────────────────────────────
    async def _play(
        self,
        query: dict,
        ctx: Context,
        session: AsyncSession,
        *,
        allow_choice: bool = True,
        avoid: tuple = (),
        said: str | None = None,
    ) -> Response:
        # The spoken-name resolver first (domovoi/handlers/shared/
        # library_match.py): the library matched by how names SOUND, so
        # "play suicide boys" finds $uicideboy$. A sure match plays by exact
        # file path; a middle-band one may ask "did you mean …?" (the
        # did-you-mean dialog, when present); anything else — or the
        # resolver switched off — runs today's search below, unchanged.
        # Every "play X" funnels here: the fast paths, the tool router,
        # chat mode and the dashboard's play box. ``avoid`` holds library
        # entities (EntityRefs) the person has just turned down ("no, I
        # said subtract" after "did you mean SBTRKT?"): a resolver answer
        # that is one of them goes on to today's search instead.
        #
        # When MPD's searches find nothing too, the words are tried as a
        # LYRIC before the podcast / streaming cascade (people often say a
        # line thinking it is the title): see _lyrics_last_resort. ``said``
        # is the request as said ("x by y"), for the "play x by y" fast
        # path; the query dict never gains a key (MPD searches every key).
        from domovoi.handlers.shared import library_match

        res = await library_match.resolve_request(session, query)
        if avoid and res.best is not None and res.best.ref in avoid:
            res = library_match.Resolution.none("declined", heard=res.heard)
        if res.decision == "play" and res.best is not None:
            return await self.play_candidate(res.best, ctx, session, heard=res.heard)
        if res.decision == "ask" and allow_choice:
            ask = getattr(self, "ask_did_you_mean", None)
            if ask is not None:
                reply = await ask(res, query, ctx, session)
                if reply is not None:
                    return reply
        # The song is in the library, but only by someone else ("let em know
        # by T.I." where the library has Bryson Tiller's): never played
        # silently (owner, 2026-11-11). It is a song the library doesn't
        # have — it streams, or the other version is offered.
        other = res.best if res.reason == "other_artist" else None
        if other is not None and ctx.from_phone:
            q_display = " by ".join(v for v in (query.get("title"), query.get("artist")) if v)
            return self._reply(ctx, f"I couldn't find {q_display} in your library.")
        if other is not None:
            q_display = " by ".join(v for v in (query.get("title"), query.get("artist")) if v)
            return await self._stream_or_not_in_library(
                query, q_display, ctx, session, allow_choice=allow_choice, avoid=avoid, other=other,
            )
        if ctx.from_phone:
            return await self._play_search_on_phone(
                query, ctx, session, allow_choice=allow_choice, avoid=avoid, said=said,
            )
        mpd = get_mpd_client_for(ctx.room_id)
        try:
            song = await mpd.prepare_search(query)
        except Exception as e:
            log.warning("MPD play failed: %s", e)
            return self._unreachable(ctx)
        q_display = " by ".join(v for v in (query.get("title"), query.get("artist")) if v) or query.get("any", "")
        if not song:
            # Tag-based search missed. Many libraries (especially manually
            # added MP3s and provider downloads without rich metadata) have
            # empty ID3 tags but informative filenames like
            # "Akon - Sunny Day.mp3". Try a filename substring search before
            # falling through to the cascade — searches case-insensitive with
            # all title/artist/any words ANDed against the file path.
            substrings = [
                v for k, v in query.items()
                if k in ("title", "artist", "any") and v
            ]
            if substrings:
                try:
                    song = await mpd.prepare_filename(*substrings)
                except Exception as e:
                    log.warning("MPD filename search failed: %s", e)
        if song and not _artist_named_on(query, song):
            # MPD matches words inside words: "ti" finds Bryson TIller. A hit
            # by an artist the request did not name is no hit (it sits
            # paused in the queue until something replaces it; nothing plays).
            log.info("music: search hit is by another artist; treated as a miss")
            song = None
        if not song:
            # Nothing by that name, nor a file called that: the words may be
            # a line of a song (lyric search's last resort). A play or a
            # "did you mean …?" ends the turn; anything else goes on below.
            lyric_reply = await self._lyrics_last_resort(
                query, ctx, session, allow_choice=allow_choice, avoid=avoid, said=said,
            )
            if lyric_reply is not None:
                return lyric_reply
        if not song:
            # Local library missed (tags + filename). Cascade for an
            # ambiguous "play …": subscribed podcast → streaming provider →
            # graceful absence / generic. A show the user actually subscribed
            # to is a stronger signal than an external hit, so it goes first;
            # a registered streaming-search provider still covers real
            # artists they don't own. Only when EVERY source misses do we
            # give a generic "couldn't find anything" — the podcast-specific
            # "no subscribed podcast" error is reserved for when the user
            # explicitly asked for a podcast (SpokenAudio's own fast paths).
            from domovoi.handlers.spoken_audio import SpokenAudioHandler

            show = _podcast_show_candidate(query)
            if show:
                try:
                    pod_response = await SpokenAudioHandler().try_play_latest(
                        ctx, session, show
                    )
                except Exception as e:
                    log.warning("podcast fallback failed for %r: %s", show, e)
                    pod_response = None
                if pod_response is not None:
                    return pod_response
            return await self._stream_or_not_in_library(
                query, q_display, ctx, session, allow_choice=allow_choice, avoid=avoid,
            )
        if ctx.session_id:
            try:
                repo = SessionRepository(session)
                await repo.set_context_key(ctx.session_id, "last_played_track", song)
                # Tag the most recent referent as local so a follow-up
                # "add it to my library" gets a "that's already in your
                # library" response instead of accidentally enqueuing
                # whatever external stream was last surfaced.
                await repo.set_context_key(ctx.session_id, "last_play_source", "local")
            except Exception as e:
                log.warning("couldn't save last_played_track: %s", e)
        await record_media_play(
            session,
            room_id=ctx.room_id,
            source="library",
            title=song.get("title"),
            artist=song.get("artist"),
        )
        return Response(
            text=f"Playing {_format_song(song)}.",
            session_id=ctx.session_id,
            matched_handler=self.name,
            data={"song": song},
            music_action="start",
            replaced_queue=True,
            music_stream_url=mpd_stream_url_for(ctx.room_id),
        )

    # ─── Playing what the spoken-name resolver found ────────────────────
    #: Most tracks one "play <artist>" queues (a random sample of them).
    ARTIST_QUEUE_CAP = 500
    # Heard words said back as they were said: plain words only.
    _PLAIN_WORDS_RE = re.compile(r"^[a-z]+(?: [a-z]+)*$", re.I)

    @classmethod
    def _resolved_names(cls, candidate: Any, heard: str) -> tuple[str, str]:
        """(how to say the entity, how to say the artist the request
        named — "" when it named none). An exact match said in plain words
        is echoed in the household's own words, title-cased; anything else
        uses ``candidate.speak``. A "<X> by <Y>" match echoes both.

        Never echoed: a household (or MusicBrainz) name that is ALSO the
        name of something else in the library. Someone taught "ashen lark"
        to mean another band; "Playing Ashen Lark" would hide that the
        real Ashen Lark is not what plays, so the reply says the target's
        own name ("Playing Quillfeather Duo")."""
        from domovoi.handlers.shared import library_match
        from domovoi.handlers.shared.spoken_names import speakable

        heard = " ".join((heard or "").split())
        echo = (
            candidate.score >= 1.0
            and candidate.via in ("exact", "alias", "musicbrainz", "by_split")
            and bool(cls._PLAIN_WORDS_RE.match(heard))
        )
        if candidate.via in ("alias", "musicbrainz") and library_match.is_library_name(heard):
            return speakable(candidate.ref.label), ""

        def title_case(words: str) -> str:
            return " ".join(w[:1].upper() + w[1:] for w in words.split())

        if candidate.via == "by_split" and " by " in heard:
            said, _, artist = heard.rpartition(" by ")
            if echo:
                return title_case(said), title_case(artist)
            return candidate.speak, ""
        if echo:
            return title_case(heard), ""
        return candidate.speak, ""

    @staticmethod
    def _row_for_song(song: dict, rows: list, uris: list) -> Any:
        """The library row MPD queued first (MPD may have refused the first
        path, or found the rows itself)."""
        from domovoi.handlers.shared.library_match import library_path_for_mpd_file

        file_ = str(song.get("file") or "")
        for uri, row in zip(uris, rows):
            if uri and uri == file_:
                return row
        if file_:
            host = library_path_for_mpd_file(file_)
            for row in rows:
                if row.file_path == host:
                    return row
        return rows[0]

    async def play_candidate(
        self,
        candidate: Any,
        ctx: Context,
        session: AsyncSession,
        *,
        heard: str = "",
        lyrics_note: bool = False,
    ) -> Response:
        """Play a ``library_match.Candidate`` in the room, by exact file path.

        An artist (or a whole multi-artist credit) queues ALL its tracks,
        shuffled (at most ``ARTIST_QUEUE_CAP``); an album its tracks in file
        order; a title or a track the one song. A queue of two songs or more
        is what "next" / "previous" then follow (``_smart_skip`` →
        ``_skip_in_queue``): they stay with the artist, and the queue ends
        after its last song. Called by ``_play`` on a sure match and by the
        did-you-mean dialog when the household confirms one.

        ``heard`` is the request as the resolver read it: on an exact match
        said in plain words the reply echoes them ("play suicide boys" →
        "Playing Suicide Boys, shuffled."), otherwise it says the name the
        way the household spells it out loud (``Candidate.speak``).

        ``lyrics_note``: the song was found by words from its lyrics when the
        request named nothing (lyric search's last resort), and the reply
        says so — "Playing X by Y, the song with those words." — so a
        person who meant a title they don't have hears why this plays.

        On a phone (the chat mic) the rows go to the phone to play
        (``phone_play``), with the same reply."""
        from domovoi.handlers.shared import library_match

        ref = candidate.ref
        rows = (
            await library_match.rows_by_id(session, candidate.track_ids)
            if candidate.track_ids
            else await library_match.tracks_for(session, ref)
        )
        if ref.type in ("artist", "credit"):
            rows = list(rows)
            random.shuffle(rows)
            rows = rows[: self.ARTIST_QUEUE_CAP]
        elif ref.type in ("title", "track"):
            rows = rows[:1]
        name, said_artist = self._resolved_names(candidate, heard)
        missing = (
            f"I found {name}, but the music player couldn't find the files. "
            "Try 'rescan my library'."
        )
        if not rows:
            return self._reply(ctx, missing)
        if ctx.from_phone:
            # The phone plays the rows itself: no room's player, no MPD paths.
            return await self._play_rows_on_phone(
                rows, candidate, name, said_artist, ctx, session, lyrics_note=lyrics_note,
            )
        mpd = get_mpd_client_for(ctx.room_id)
        uris = [library_match.mpd_file_for_library_path(r.file_path) for r in rows]
        try:
            if all(uris):
                queued = await mpd.prepare_files([u for u in uris if u])
            else:
                # A row outside music_dir has no MPD path of its own: let MPD's
                # own search find every row of this play instead.
                queued = await mpd.prepare_tracks([
                    {"title": r.title or "", "artist": r.artist or "", "file_path": r.file_path}
                    for r in rows
                ])
        except MPDNotProvisioned:
            raise
        except Exception as e:
            log.warning("MPD play of %s %r failed: %s", ref.type, ref.label, e)
            return self._unreachable(ctx)
        if not queued:
            return self._reply(ctx, missing)
        first = dict(queued[0])
        row = self._row_for_song(first, rows, uris)
        n = len(queued)
        if ctx.session_id:
            try:
                repo = SessionRepository(session)
                await repo.set_context_key(ctx.session_id, "last_played_track", first)
                await repo.set_context_key(ctx.session_id, _LAST_PLAY_SOURCE_KEY, "local")
                # A new play replaces any external-stream skip state, as a
                # random play does.
                await self._clear_stream_state(repo, ctx.session_id)
            except Exception as e:
                log.warning("couldn't save last_played_track: %s", e)
        await record_media_play(
            session,
            room_id=ctx.room_id,
            source="library",
            title=row.title or first.get("title"),
            artist=row.artist or first.get("artist"),
            library_track_id=row.id,
        )
        # Up next (plan §5): a song starts a library session seeded by it;
        # an artist or an album stays the queue it is, with a continue
        # session armed for when it is nearly over.
        if ref.type in ("title", "track") or n <= 1:
            await self._start_room_up_next(ctx, mpd, track_id=int(row.id))
        else:
            await self._start_room_up_next(
                ctx, mpd, track_id=int(row.id), whole_list=True,
                context={"kind": "ids", "track_ids": [int(r.id) for r in rows][:500],
                         "name": name},
            )
        text_ = self._candidate_text(
            ref, n, row.title or first.get("title"), name, said_artist, lyrics_note=lyrics_note,
        )
        resolved = candidate.to_dict()
        resolved["queued"] = n
        return Response(
            text=text_,
            session_id=ctx.session_id,
            matched_handler=self.name,
            data={"song": first, "resolved": resolved},
            music_action="start",
            replaced_queue=True,
            music_stream_url=mpd_stream_url_for(ctx.room_id),
        )

    async def _start_room_up_next(
        self, ctx: Context, mpd: Any, *, track_id: int, context: dict | None = None,
        whole_list: bool = False,
    ) -> None:
        """Start the room's Up next after a voice play replaced its queue
        (domovoi/up_next/rooms.py): the mix is for the person who spoke
        (None: an unrecognised voice, the household). Best-effort: a play
        never fails for it."""
        if ctx.from_phone or not ctx.room_id:
            return
        try:
            from domovoi.up_next import rooms as up_next_rooms

            await up_next_rooms.start_from_request(
                ctx.room_id, track_id=track_id, context=context,
                person_id=getattr(ctx, "person_id", None), autoplay=None,  # the household's
                client=mpd, whole_list=whole_list,
            )
        except Exception as e:  # noqa: BLE001 — the music plays without it
            log.warning("up next: %s's session didn't start: %s", ctx.room_id, e)

    @staticmethod
    def _candidate_text(
        ref: Any, n: int, first_title: str | None, name: str, said_artist: str,
        *, lyrics_note: bool = False,
    ) -> str:
        """What a play of a resolved entity says: "Playing X, shuffled.",
        "Playing the album X by Y.", "Playing X by Y." — the same in a room
        and on a phone."""
        from domovoi.handlers.shared import library_match
        from domovoi.handlers.shared.spoken_names import speakable

        if ref.type in ("artist", "credit"):
            if n > 1:
                return f"Playing {name}, shuffled."
            return f"Playing {speakable(first_title or 'a song')} by {name}."
        by = said_artist or (
            library_match.speak_label("artist", ref.artist_label) if ref.artist_label else ""
        )
        if ref.type == "album":
            return f"Playing the album {name}" + (f" by {by}" if by else "") + "."
        text_ = f"Playing {name} by {by}." if by else f"Playing {name}."
        if lyrics_note:
            text_ = text_[:-1] + ", the song with those words."
        return text_

    # ─── Playing on a phone (the chat mic) ──────────────────────────────
    async def _remember_phone_play(
        self, ctx: Context, session: AsyncSession, row: Any,
    ) -> None:
        """What a room's play records, for a phone's: the session's last
        track (for "add it to my library" and "what's this") and one
        media_plays row under the phone's own room id. Nothing for a client
        with no player of its own (``ctx.no_player``, the dashboard's typed
        chat): nothing will play there."""
        if ctx.no_player:
            return
        get = row.get if isinstance(row, dict) else (lambda k, d=None: getattr(row, k, d))
        song = {"title": get("title"), "artist": get("artist"), "file": get("file_path")}
        if ctx.session_id:
            try:
                repo = SessionRepository(session)
                await repo.set_context_key(ctx.session_id, "last_played_track", song)
                await repo.set_context_key(ctx.session_id, _LAST_PLAY_SOURCE_KEY, "local")
                await self._clear_stream_state(repo, ctx.session_id)
            except Exception as e:
                log.warning("couldn't save last_played_track: %s", e)
        await record_media_play(
            session,
            room_id=ctx.room_id,
            source="library",
            title=get("title"),
            artist=get("artist"),
            library_track_id=get("id"),
        )

    async def _play_rows_on_phone(
        self,
        rows: list,
        candidate: Any,
        name: str,
        said_artist: str,
        ctx: Context,
        session: AsyncSession,
        *,
        lyrics_note: bool = False,
    ) -> Response:
        rows = list(rows)[: phone_play.PHONE_QUEUE_CAP]
        first = rows[0]
        await self._remember_phone_play(ctx, session, first)
        text_ = self._candidate_text(
            candidate.ref, len(rows), first.title, name, said_artist, lyrics_note=lyrics_note,
        )
        resolved = candidate.to_dict()
        resolved["queued"] = len(rows)
        return phone_play.play_on_phone(
            self.name, ctx, text_, [phone_play.track_item(r) for r in rows],
            data={"song": {"title": first.title, "artist": first.artist}, "resolved": resolved},
        )

    async def _not_in_library(
        self,
        query: dict,
        q_display: str,
        why: str,
        ctx: Context,
        session: AsyncSession,
        *,
        allow_choice: bool,
        avoid: tuple,
        other: Any = None,
    ) -> Response:
        """The reply when nothing the room can play has that name (owner,
        2026-11-05). ``why``: ``"no_provider"`` (nothing installed that can
        look songs up), ``"offline"`` (it is installed, but the box is
        offline) or ``"not_found"`` (it looked and found nothing). A request
        that named a song AND an artist the library has offers that artist
        as a yes/no — "I don't have DTMF. Should I shuffle Bad Bunny
        instead?" — parked as the did-you-mean question, so "yes" shuffles
        the artist and "no" ends it. The reply never mentions plugins or
        providers by name. Everything else: "I couldn't find anything
        called X." (or, offline with a provider, that it can't look it up).

        ``other``: the same song by another artist (a ``Candidate``; the
        resolver's "other_artist" answer), offered instead of the artist
        (owner, 2026-11-11): "I don't have Let Em Know by T.I. I have one
        by Bryson Tiller. Should I play that instead?" — "yes" plays that one."""
        title = str(query.get("title") or "").strip()
        artist = str(query.get("artist") or "").strip()
        if other is not None and other.ref not in avoid:
            from domovoi.handlers.shared.spoken_names import speakable

            song = f"{other.speak or speakable(other.ref.label)} by {artist}"
            by = await self._artist_speak(other.ref.artist_label, session)
            if why == "offline":
                statement = f"I don't have {song}, and I can't look it up while Domovoi is offline."
            elif why == "not_found":
                statement = f"I couldn't find {song} anywhere."
            else:
                statement = f"I don't have {song}."
            have = f"I have one by {by}." if by else "I have another version."
            if allow_choice:
                reply = await self.offer_instead(
                    other, f"{statement} {have} Should I play that instead?",
                    heard=f"{title} by {artist}", query=query, ctx=ctx, session=session,
                )
                if reply is not None:
                    return reply
            return self._reply(ctx, f"{statement} {have}")
        offer = None
        if title and artist:
            offer = await self._artist_to_offer(artist, session, avoid=avoid)
        if offer is not None:
            name = await self._choice_phrase(offer, session)
            if why == "offline":
                statement = f"I don't have {title}, and I can't look it up while Domovoi is offline."
                question = f"Should I play {name} instead?"
            elif why == "not_found":
                statement = f"I couldn't find {title} anywhere."
                question = f"Should I shuffle {name} instead?"
            else:
                statement = f"I don't have {title}."
                question = f"Should I shuffle {name} instead?"
            if allow_choice:
                reply = await self.offer_instead(
                    offer, f"{statement} {question}", heard=f"{title} by {artist}",
                    query=query, ctx=ctx, session=session,
                )
                if reply is not None:
                    return reply
            # Nobody can answer a question here (the dashboard's play box,
            # a chat-mode tool call), or the same offer was just turned down.
            return self._reply(ctx, statement)
        if why == "offline":
            return self._reply(
                ctx, f"I don't have {q_display}, and I can't look it up while Domovoi is offline."
            )
        # The words as heard, quoted, and where it looked (2026-11-28: "play
        # should be here" — speech-to-text lost the "you" — must say plainly
        # that the library has no such song, never play something else).
        if why == "not_found":
            return self._reply(ctx, f'I couldn\'t find "{q_display}" in the library or online.')
        return self._reply(ctx, f'I couldn\'t find "{q_display}" in the library.')

    async def _stream_or_not_in_library(
        self,
        query: dict,
        q_display: str,
        ctx: Context,
        session: AsyncSession,
        *,
        allow_choice: bool,
        avoid: tuple,
        other: Any = None,
    ) -> Response:
        """External streaming fallback — the capability seam (design
        §10.2). Present and online ⇒ the provider resolves a fresh stream
        URL and starts playback itself (owner, 2026-11-05: a song you don't
        have just streams; "add it to my library" afterwards downloads it).
        Absent, offline, or nothing found ⇒ :meth:`_not_in_library` says
        so, offering the named artist when the library has them (or
        ``other``, the same song by someone else). Keeps the chain (play X
        streams externally; later "play X" hits the local file once the
        user said "add it")."""
        kw = {"allow_choice": allow_choice, "avoid": avoid, "other": other}
        provider = CAPABILITIES.resolve(STREAMING_SEARCH_PROVIDER) if q_display else None
        if provider is None:
            return await self._not_in_library(query, q_display, "no_provider", ctx, session, **kw)
        if not ctx.online:
            return await self._not_in_library(query, q_display, "offline", ctx, session, **kw)
        stream_response: Response | None = None
        try:
            with _stream_listener(ctx):
                # A plugin's slow search: "Still looking…" in the room
                # after a few seconds, never naming the source.
                stream_response = await _still_looking_after(
                    ctx, self.name, provider.stream(ctx.room_id, query=q_display),
                )
        except Exception as e:
            # The request itself is left out of the line (privacy).
            log.warning(
                "streaming provider %r failed for a play request: %s",
                getattr(provider, "slug", "?"), e,
            )
        if stream_response is not None:
            # Tag the matched_handler so logs make the path visible, and
            # stamp the stream seam keys so smart-skip can find "another
            # one like it" later.
            stream_response.matched_handler = self.name
            await self._stamp_stream_play(ctx, session, provider, q_display, stream_response)
            return stream_response
        return await self._not_in_library(query, q_display, "not_found", ctx, session, **kw)

    @staticmethod
    async def _artist_to_offer(artist: str, session: AsyncSession, *, avoid: tuple) -> Any:
        """The library artist (a ``library_match.Candidate``) a request's
        artist words name — sure or did-you-mean close — or None."""
        from domovoi.handlers.shared import library_match

        res = await library_match.resolve_request(
            session, {"artist": artist}, kinds=frozenset({"artist", "credit"}),
        )
        best = res.best
        if res.decision not in ("play", "ask") or best is None:
            return None
        if best.ref.type not in ("artist", "credit") or best.ref in avoid:
            return None
        return best

    async def _play_search_on_phone(
        self,
        query: dict,
        ctx: Context,
        session: AsyncSession,
        *,
        allow_choice: bool,
        avoid: tuple,
        said: str | None,
    ) -> Response:
        """``_play``'s search half for a phone: the library's own table
        stands in for a room's MPD search, then the lyric last resort, then
        a subscribed podcast of that name (which plays on the phone too). A
        streaming provider plays through a room's player, so a phone that
        found nothing by then is told so plainly."""
        rows = [r for r in await phone_play.search_library(session, query) if _artist_named_on(query, r)]
        if rows:
            row = rows[0]
            await self._remember_phone_play(ctx, session, row)
            return phone_play.play_on_phone(
                self.name, ctx, f"Playing {_format_song(row)}.", [phone_play.track_item(row)],
                data={"song": {"title": row.get("title"), "artist": row.get("artist")}},
            )
        lyric_reply = await self._lyrics_last_resort(
            query, ctx, session, allow_choice=allow_choice, avoid=avoid, said=said,
        )
        if lyric_reply is not None:
            return lyric_reply
        show = _podcast_show_candidate(query)
        if show:
            from domovoi.handlers.spoken_audio import SpokenAudioHandler

            try:
                pod_response = await SpokenAudioHandler().try_play_latest(ctx, session, show)
            except Exception as e:
                log.warning("podcast fallback failed for %r: %s", show, e)
                pod_response = None
            if pod_response is not None:
                return pod_response
        q_display = " by ".join(v for v in (query.get("title"), query.get("artist")) if v) or query.get("any", "")
        return Response(
            text=(
                f"I couldn't find {q_display} in your library."
                if q_display else "I couldn't find that in your library."
            ),
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    # ─── A song asked for by words from its lyrics ─────────────────────
    async def _play_lyrics(
        self,
        phrase: str,
        ctx: Context,
        session: AsyncSession,
        *,
        mode: str,
        artist: str | None = None,
    ) -> Response:
        """ "play the song that goes …" (``mode="explicit"``) and "what's the
        song that goes …" (``"identify"``), from the fast paths and the tool
        router's ``lyrics``: lyric search (``library_match.resolve_lyrics``),
        then play it, ask "did you mean …?", name it, or say why not
        (contract [V10]). The words are never said back.

        An explicit request is read the ways :func:`_lyric_play_readings`
        lists — the artist it named ("the song by X that goes …", "the X
        song that goes …", "… that goes <words> by X") as the [Q34] filter —
        and the best answer wins. When it finds nothing in the library and
        the box is online with a streaming provider installed, the provider
        is asked for "song that goes <words>", as "play <anything>" always
        was before lyric search existed ([V10], amended 2026-10-06)."""
        from domovoi.handlers.shared import library_match

        readings = _lyric_play_readings(phrase, artist) if mode == "explicit" else [(phrase, None)]
        res = None
        for words, by in readings:
            kw = {"artist": by} if by else {}
            got = await library_match.resolve_lyrics(session, words, mode=mode, **kw)  # type: ignore[arg-type]
            # The better decision wins; a tie goes to the earlier reading.
            if res is None or _LYRIC_RANK.get(got.decision, 0) > _LYRIC_RANK.get(res.decision, 0):
                res = got
            if res.decision == "play" or res.reason in _LYRIC_FINAL_REASONS:
                break
        assert res is not None
        if res.decision == "none" or res.best is None:
            if res.reason not in ("disabled", "error"):
                guessed = await self._lyrics_from_guess(
                    phrase, artist, readings, ctx, session, mode=mode,
                )
                if guessed is not None:
                    return guessed
            if mode == "explicit" and res.reason not in ("too_short", "too_common"):
                streamed = await self._stream_lyric_request(phrase, artist, ctx, session)
                if streamed is not None:
                    return streamed
            if res.reason == "disabled":
                # Where to turn it on: the steps for a proven admin (words only).
                return self._reply(ctx, off_answers.with_turn_on(
                    _LYRIC_OFF_LEAD, off_answers.LYRICS_SEARCH, admin=ctx.proven_admin))
            return self._reply(ctx, _LYRIC_NONE_TEXT.get(res.reason, _LYRIC_NOT_FOUND_TEXT))
        if mode == "identify":
            return await self.tell_lyric_match(res, phrase, ctx, session)
        if res.decision == "play":
            return await self.play_candidate(res.best, ctx, session, heard="")
        ask = getattr(self, "ask_did_you_mean", None)
        if ask is not None:
            reply = await ask(res, {"lyrics": phrase}, ctx, session)
            if reply is not None:
                return reply
        # Nobody can answer a question here (the dashboard's play box, a
        # chat-mode tool call), or it was turned down a moment ago.
        return self._reply(ctx, _LYRIC_NOT_FOUND_TEXT)

    # ─── A guess, when the library's lyrics have nothing ───────────────
    async def _lyrics_from_guess(
        self,
        phrase: str,
        artist: str | None,
        readings: list[tuple[str, str | None]],
        ctx: Context,
        session: AsyncSession,
        *,
        mode: str,
    ) -> Response | None:
        """The house's own model guesses the song (``lyric_guess``), and
        each guess is tried against the library and, where allowed, checked
        against LRCLIB's lyrics. A verified song in the library plays
        (identify: is named); a verified one that isn't is asked about
        ("Did you mean …?") or named; a library song LRCLIB could not be
        asked about is only asked about. None: nothing to say, and the
        request goes on as before. The words are never said back, and
        neither they nor the guesses are logged."""
        from domovoi import ai_features
        from domovoi.handlers.shared import library_match, lyric_guess

        if not ai_features.enabled() or not lyric_guess.enough_words(phrase):
            return None
        verified, absent, unchecked = await _still_looking_after(
            ctx, self.name, self._find_guessed(phrase, artist, readings, ctx, session),
        )
        if verified is not None:
            if mode == "explicit":
                return await self.play_candidate(verified, ctx, session, heard="")
            res = library_match.Resolution("play", (verified,), heard=phrase, reason="lyric_guess")
            return await self.tell_lyric_match(res, phrase, ctx, session)
        if absent is not None:
            return await self._offer_absent_song(absent, ctx, session, mode=mode)
        if not unchecked:
            return None
        res = library_match.Resolution(
            "ask", tuple(unchecked), heard=phrase, reason="lyric_guess",
        )
        if mode == "identify":
            return await self.tell_lyric_match(res, phrase, ctx, session)
        return await self.ask_did_you_mean(res, {"lyrics": phrase}, ctx, session)

    async def _find_guessed(
        self,
        phrase: str,
        artist: str | None,
        readings: list[tuple[str, str | None]],
        ctx: Context,
        session: AsyncSession,
    ) -> tuple[Any, Any, list]:
        """(a verified library ``Candidate``, a verified ``SongGuess`` the
        library lacks, the library candidates LRCLIB couldn't be asked
        about). The time limit is on the model and on LRCLIB, never on a
        database call (a cancelled one would break the turn's session)."""
        from domovoi.handlers.shared import lyric_guess

        deadline = time.monotonic() + lyric_guess.TOTAL_TIMEOUT_SEC
        guesses = await lyric_guess.guess_songs(phrase, artist=artist)
        found = [(g, await self._guess_in_library(g, session)) for g in guesses]
        absent = None
        unchecked: list = []
        # The library's songs first: the earlier one of them ends the search.
        for guess, cand in sorted(found, key=lambda pair: pair[1] is None):
            check = lyric_guess.Check("unchecked")
            left = deadline - time.monotonic()
            # Asked each time: the answer may change while the turn waits.
            if left > 0 and lyric_guess.lrclib_allowed(online=ctx.online):
                phrases = [
                    words for words, by in readings
                    if not by or lyric_guess.artist_matches(by, guess.artist)
                ]
                try:
                    check = await asyncio.wait_for(
                        lyric_guess.check_guess(phrases, guess), left,
                    )
                except TimeoutError:
                    log.info("lyric guess: LRCLIB was too slow")
            if check.result == "match":
                if cand is not None:
                    return cand, None, []
                absent = absent or check.song
            elif check.result == "unchecked" and cand is not None:
                unchecked.append(cand)
        return None, absent, unchecked

    @staticmethod
    async def _guess_in_library(guess: Any, session: AsyncSession) -> Any:
        """The library song (a ``Candidate``, ``via="lyric_guess"``) a guess
        names — that title by that artist — or None."""
        from domovoi.handlers.shared import library_match
        from domovoi.handlers.shared.spoken_names import speakable, split_credit

        query = {"title": guess.title, "artist": guess.artist}
        res = await library_match.resolve_request(session, query, quiet=True)
        best = res.best
        if res.decision == "play" and best is not None and best.ref.type in ("title", "track"):
            return dataclasses.replace(best, via="lyric_guess")
        if res.reason != "disabled":
            return None
        # The spoken-name matching is switched off: the library's own table.
        try:
            async with session.begin_nested():
                rows = await phone_play.search_library(session, query, limit=10)
        except Exception as e:  # noqa: BLE001
            log.warning("lyric guess: library search failed (%s)", type(e).__name__)
            return None
        row = next((r for r in rows if _artist_named_on(query, r)), None)
        if row is None:
            return None
        title = row.get("title") or guess.title
        parts = split_credit(row.get("artist"))
        return library_match.Candidate(
            ref=library_match.EntityRef(
                type="track", key=str(row["id"]), label=title,
                artist_label=parts[0] if parts else None,
            ),
            score=1.0, via="lyric_guess", speak=speakable(title), track_ids=(row["id"],),
        )

    async def _offer_absent_song(
        self, song: Any, ctx: Context, session: AsyncSession, *, mode: str,
    ) -> Response:
        """A verified song the library lacks. "Did you mean …?" only where a
        yes can play it (a streaming provider, online, a room, someone who
        can answer); otherwise it is named, and said to be missing."""
        from domovoi.config import settings
        from domovoi.handlers.shared.spoken_names import speakable

        playable = (
            mode == "explicit" and ctx.online and not ctx.from_phone and ctx.answerable
            and ctx.session_id is not None and settings.music_choice_enabled
            and CAPABILITIES.resolve(STREAMING_SEARCH_PROVIDER) is not None
        )
        if playable:
            return await self.ask_unheard(
                {"title": song.title, "artist": song.artist}, ctx, session,
            )
        return self._reply(
            ctx,
            f"Those words are from {speakable(song.title)} by {speakable(song.artist)}, "
            "but that song isn't in your library.",
        )

    async def _lyrics_last_resort(
        self,
        query: dict,
        ctx: Context,
        session: AsyncSession,
        *,
        allow_choice: bool,
        avoid: tuple,
        said: str | None,
    ) -> Response | None:
        """ "play <words>" that named nothing — not the spoken-name resolver,
        not MPD's tag or file-name search — tried as a lyric (contract
        [V20]–[V25]). It plays only an EXACT phrase of six words or more
        ("Playing X by Y, the song with those words."); a near one may ask
        "did you mean …?"; anything else is None and the cascade goes on
        (podcast, streaming provider, "I couldn't find …") exactly as
        before. An artist-only request is never a lyric."""
        from domovoi.config import settings

        if not settings.lyrics_search_enabled:
            return None
        readings = _lyric_readings(query, said)
        if not readings:
            return None
        from domovoi.handlers.shared import library_match

        best = None
        for phrase, artist in readings:
            res = await library_match.resolve_lyrics(
                session, phrase, mode="fallback", artist=artist, avoid=avoid,
            )
            # The better decision wins; a tie goes to the first reading.
            if best is None or _LYRIC_RANK.get(res.decision, 0) > _LYRIC_RANK.get(best.decision, 0):
                best = res
            if best.decision == "play":
                break
        if best is None or best.best is None:
            return None
        if best.decision == "play":
            return await self.play_candidate(best.best, ctx, session, heard="", lyrics_note=True)
        if best.decision == "ask" and allow_choice:
            ask = getattr(self, "ask_did_you_mean", None)
            if ask is not None:
                return await ask(best, query, ctx, session)
        return None

    async def _stream_lyric_request(
        self, phrase: str, artist: str | None, ctx: Context, session: AsyncSession
    ) -> Response | None:
        """An explicit lyric request the library has no song for, handed to
        an installed streaming-search provider while the box is online —
        what "play the song that goes …" did before lyric search existed
        (it was a plain "play <anything>"). None when there is no provider,
        the box is offline, or the provider has nothing: the caller then
        says it found nothing. Never logs the words."""
        if not ctx.online or ctx.from_phone:
            # A provider plays through a room's player, which a phone has not.
            return None
        provider = CAPABILITIES.resolve(STREAMING_SEARCH_PROVIDER)
        if provider is None:
            return None
        query = f"song that goes {phrase}" + (f" by {artist}" if artist else "")
        try:
            with _stream_listener(ctx):
                response = await provider.stream(ctx.room_id, query=query)
        except Exception as e:
            log.warning("streaming provider %r failed for a lyric request (%s)",
                        getattr(provider, "slug", "?"), type(e).__name__)
            return None
        if response is None:
            return None
        response.matched_handler = self.name
        await self._stamp_stream_play(ctx, session, provider, query, response)
        return response

    async def _play_random(
        self, ctx: Context, session: AsyncSession, *, up_next: bool = True,
    ) -> Response:
        """Pick a random track from ``library_tracks`` and play via MPD.

        In a room it starts the room's Up next (``library`` mode, seeded by
        the song; ``up_next=False`` for the skip cascade).

        Used by "play a song / play something / shuffle / surprise me."
        Bypasses the external-provider fallthrough — random play that
        searches an external service for the literal string would be
        useless garbage; the user's intent is "something I already
        have, surprise me."

        Empty library returns a friendly nudge to use the add-to-library
        flow rather than crashing or playing silence.
        """
        row = (
            await session.execute(
                text(
                    "SELECT id, title, artist, file_path FROM library_tracks "
                    "ORDER BY RANDOM() LIMIT 1"
                )
            )
        ).first()
        if row is None:
            return Response(
                text=(
                    "Your library is empty. Try adding something with "
                    "'add X to my library' first."
                ),
                session_id=ctx.session_id,
                matched_handler=self.name,
            )
        if ctx.from_phone:
            picked = dict(row._mapping)
            await self._remember_phone_play(ctx, session, picked)
            return phone_play.play_on_phone(
                self.name, ctx, f"Playing {_format_song(picked)}.", [phone_play.track_item(picked)],
                data={"song": {"title": picked.get("title"), "artist": picked.get("artist")}},
            )
        mpd = get_mpd_client_for(ctx.room_id)
        # The row's exact file first, then the three-stage search (tag →
        # filename substrings → basename) only when the player refuses
        # that path: see domovoi.clients.mpd.prepare_library_track. The
        # exact path is what plays a row whose title metadata enrichment
        # rewrote, or whose file name carries a bracketed video id.
        # Up to three picks, not one: a room's player can lag the library
        # (a file its database hasn't indexed yet), and one miss shouldn't
        # fail "play something" (owner's 1.3.0 device check, basement).
        try:
            song: dict[str, Any] | None = None
            tried = [row.id]
            for attempt in range(3):
                if attempt:
                    nxt = (
                        await session.execute(
                            text(
                                "SELECT id, title, artist, file_path FROM library_tracks "
                                "WHERE NOT (id = ANY(:tried)) ORDER BY RANDOM() LIMIT 1"
                            ),
                            {"tried": tried},
                        )
                    ).first()
                    if nxt is None:
                        break
                    row = nxt
                    tried.append(row.id)
                song = await prepare_library_track(
                    mpd, title=row.title, artist=row.artist, file_path=row.file_path,
                )
                if song:
                    break
        except Exception as e:
            log.warning("MPD random play failed: %s", e)
            return self._unreachable(ctx)
        if not song:
            return Response(
                text=(
                    f"I picked {row.title or 'a track'} but the music "
                    "player couldn't find it. Try 'rescan my library'."
                ),
                session_id=ctx.session_id,
                matched_handler=self.name,
            )
        if ctx.session_id:
            try:
                repo = SessionRepository(session)
                await repo.set_context_key(ctx.session_id, "last_played_track", song)
                await repo.set_context_key(ctx.session_id, "last_play_source", "local")
                # Random play resets any stale external-stream state —
                # "next" after random should mean MPD's next, not skip-
                # through-an-old-search-from-an-hour-ago.
                await self._clear_stream_state(repo, ctx.session_id)
            except Exception as e:
                log.warning("couldn't save last_played_track: %s", e)
        await record_media_play(
            session,
            room_id=ctx.room_id,
            source="library",
            title=song.get("title") or row.title,
            artist=song.get("artist") or row.artist,
            library_track_id=row.id,
        )
        if up_next:
            await self._start_room_up_next(ctx, mpd, track_id=int(row.id))
        return Response(
            text=f"Playing {_format_song(song)}.",
            session_id=ctx.session_id,
            matched_handler=self.name,
            data={"song": song},
            music_action="start",
            replaced_queue=True,
            music_stream_url=mpd_stream_url_for(ctx.room_id),
        )

    async def _smart_skip(self, ctx: Context, session: AsyncSession) -> Response:
        """"next" / "skip this / it / this one / this song / this track",
        spoken or tapped: the voice fast path, the tool model's "next", and
        the dashboard's and the app's skip (``/v1/admin/music/skip``).

        **A room whose MPD queue holds two songs or more follows that
        queue** (``_skip_in_queue``): MPD's own next, and after the last
        song the queue is over. Such a queue was built by someone — a cast
        from the app or the dashboard (play-tracks), songs added to the
        room's queue — and "next" means its next song. Before 2026-10-01
        every skip of a library track took the "local library" branch
        below and swapped a cast queue for ONE random library track
        (office, ft run: Long Road, queue of 4 → Damp Steps, queue of 1).

        **The smart skip is for a room whose queue holds one song (or
        none)**, which is how every other start leaves it — a spoken
        "play X" or "play something", a play-track click, a provider's
        stream. (A playlist in a room is its whole queue since
        2026-11-12, so its "next" is the queue's.) MPD's next would just end the music there, so:

        * **An external stream from a registered streaming-search
          provider is active** (``last_play_source`` matches the
          provider's slug) — search the same query again via the
          capability seam and stream the first result that isn't
          ``likely_same`` as the current title.
        * **Local library track is playing (not in a playlist)** —
          pick another random library track. Detected via session
          context (``last_play_source == "local"``) or by
          MPD-currentsong-file inspection when the admin/web path
          has no session_id.
        * **Anything else** (unknown source) — fall through
          to ``mpd.next()`` via ``_simple_ack``.

        **A room whose music player can't be reached is told so at once**
        (``_PlayerUnreachable`` from the queue read): every branch below
        needs that player too, and each would wait out another connection
        timeout first. Before this, a skip on a frozen MPD took three
        timeouts from the dashboard (~15 s) and two by voice (~10.5 s)
        before it said the same "I couldn't reach the music player.".

        **From a phone** it is the phone player's own next.
        """
        if ctx.from_phone:
            return phone_play.phone_transport(self.name, ctx, "next")
        # The listening history: the song playing now ends as a skip
        # (domovoi/music_listens.py; the listen logger reads the stamp).
        music_listens.note_skip(ctx.room_id)
        try:
            place = await self._queue_place(ctx.room_id)
        except _PlayerUnreachable as e:
            log.warning("smart_skip: the room's music player didn't answer: %s", e)
            return self._unreachable(ctx)
        if place is not None and place[1] > 1:
            return await self._skip_in_queue(ctx, *place)

        if ctx.session_id:
            try:
                ctx_data = await SessionRepository(session).get_context(ctx.session_id) or {}
            except Exception as e:
                log.warning("smart_skip: couldn't read session context: %s", e)
                ctx_data = {}
            source = ctx_data.get(_LAST_PLAY_SOURCE_KEY)
            provider = CAPABILITIES.resolve(STREAMING_SEARCH_PROVIDER)
            if (
                provider is not None
                and source
                and source == getattr(provider, "slug", None)
            ):
                stream_skip = await self._skip_via_provider(
                    provider, ctx_data, ctx, session
                )
                if stream_skip is not None:
                    return stream_skip
        else:
            source = None

        local_play = source == "local"
        if not local_play:
            try:
                mpd_inspect = get_mpd_client_for(ctx.room_id)
                current = (await mpd_inspect.current_song()) or {}
                file_ = current.get("file") or ""
                if file_ and not file_.startswith("http"):
                    local_play = True
            except Exception as e:
                log.debug("smart_skip: MPD inspect failed: %s", e)

        if local_play:
            # The one-song cascade starts no Up next of its own (plan §5:
            # with Autoplay off, or no session, "next" is what it was).
            return await self._play_random(ctx, session, up_next=False)
        return await self._simple_ack("next", ctx)

    async def _queue_place(self, room_id: str | None) -> tuple[int, int] | None:
        """Where the room's MPD is in its queue: (position of the song it
        is on, how many songs the queue holds). None when the queue is
        empty, none of it is current (a stopped room), its current song
        can't be read, or no room has a player yet (``MPDNotProvisioned``:
        the smart skip goes on and the router answers it, as before).

        Raises ``_PlayerUnreachable`` when the queue read itself fails: the
        client answers a refused ``playlistinfo`` with an empty list, so a
        raise here is the connection — refused, or a frozen daemon that
        never sends its hello (the MPD client gives up after 5 s)."""
        try:
            mpd = get_mpd_client_for(room_id)
        except MPDNotProvisioned:
            return None
        try:
            queue = await mpd.queue_list()
        except Exception as e:  # noqa: BLE001 — any failure to connect
            raise _PlayerUnreachable(str(e)) from e
        if not queue:
            return None
        try:
            current = (await mpd.current_song()) or {}
        except Exception as e:  # noqa: BLE001 — the smart skip still decides
            log.debug("smart_skip: couldn't read the room's current song: %s", e)
            return None
        # By songid first: MPD's currentsong and playlistinfo both carry it.
        cur_id = current.get("id", current.get("Id"))
        if cur_id is not None:
            for i, entry in enumerate(queue):
                if str(entry.get("id")) == str(cur_id):
                    return i, len(queue)
        raw = current.get("pos", current.get("Pos"))
        try:
            pos = int(raw)
        except (TypeError, ValueError):
            return None
        return (pos, len(queue)) if 0 <= pos < len(queue) else None

    async def _skip_in_queue(self, ctx: Context, pos: int, length: int) -> Response:
        """Skip within the queue the room is playing: MPD's own next. After
        the queue's last song that ends it — MPD stops — and the room's
        player is told to stop too (``music_action="stop"``), as a spoken
        "stop" would: the queue someone built is over, and nothing replaces
        it with a song they didn't pick."""
        mpd = get_mpd_client_for(ctx.room_id)
        try:
            await mpd.next()
        except MPDNotPlaying:
            return self._not_playing(ctx)
        except Exception as e:
            log.warning("MPD next (queue) failed: %s", e)
            return self._unreachable(ctx)
        # MPD plays the song it moved to, paused or not, so a person's
        # pause no longer describes the room.
        note_paused_by_person(ctx.app, ctx.room_id, False)
        if pos >= length - 1:
            return Response(
                text="That was the last song in the queue.",
                session_id=ctx.session_id,
                matched_handler=self.name,
                music_action="stop",
                # Phones listening along hear "ended", not "stopped": the
                # queue is over (domovoi/music_listeners.py).
                data={"queue_ended": True},
            )
        return Response(
            text="Next track.",
            session_id=ctx.session_id,
            matched_handler=self.name,
            data={"queue_pos": pos + 1, "queue_length": length},
        )

    def _unreachable(self, ctx: Context) -> Response:
        """The room's music player didn't answer. Said to the room as it
        always was; ``failure`` lets the dashboard's and the app's
        controls report it (main.admin_music_action)."""
        return Response(
            text="I couldn't reach the music player.",
            session_id=ctx.session_id,
            matched_handler=self.name,
            failure="unreachable",
        )

    def _not_playing(self, ctx: Context) -> Response:
        """The player answered and refused: nothing is playing (MPD ACK 55)."""
        return Response(
            text="Nothing is playing right now.",
            session_id=ctx.session_id,
            matched_handler=self.name,
            failure="not_playing",
        )

    def _reply(self, ctx: Context, text_: str) -> Response:
        return Response(
            text=text_,
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    async def _stamp_stream_play(
        self,
        ctx: Context,
        session: AsyncSession,
        provider: Any,
        query: str,
        response: Response,
    ) -> None:
        """Record an external-provider play in session context so a later
        "skip this" can run the provider-search skip. Best-effort — a
        session-context hiccup never fails the play."""
        if ctx.app is not None and ctx.room_id:
            from domovoi import music_groups

            stream_watchdog.set_query(
                ctx.app, music_groups.host_of(ctx.room_id) or ctx.room_id, query,
            )
        if not ctx.session_id:
            return
        try:
            repo = SessionRepository(session)
            await repo.set_context_key(
                ctx.session_id, _LAST_PLAY_SOURCE_KEY, getattr(provider, "slug", None)
            )
            await repo.set_context_key(ctx.session_id, _LAST_STREAM_QUERY_KEY, query)
            title = None
            if isinstance(response.data, dict):
                title = response.data.get("title")
            await repo.set_context_key(ctx.session_id, _LAST_STREAM_TITLE_KEY, title)
        except Exception as e:
            log.warning("couldn't stamp stream play state: %s", e)

    async def _answer_stream_retry(
        self, data: dict, affirmative: bool, ctx: Context, session: AsyncSession,
    ) -> Response:
        """The answer to "Should I try another version?" about a stream
        that never played (domovoi/stream_watchdog.py): another upload of
        the same song, never one already tried."""
        def reply(text: str) -> Response:
            return Response(text=text, session_id=ctx.session_id, matched_handler=self.name)

        if not affirmative:
            return reply("Okay.")
        player = str(data.get("player") or ctx.room_id or "")
        if float(data.get("expires_at") or 0) < time.time():
            return reply("That was a while ago. Just ask for the song again.")
        provider = CAPABILITIES.resolve(STREAMING_SEARCH_PROVIDER)
        title = str(data.get("title") or "")
        query = str(data.get("query") or title)
        if provider is None or not query or not player or not ctx.online:
            return reply("I can't search for another version right now.")
        tried = [str(t) for t in data.get("tried") or []]
        retry = stream_watchdog.Retry(
            attempt=int(data.get("attempt") or 0) + 1, tried=tried,
            query=query, title=title,
        )
        try:
            candidates = await provider.search(query, limit=10)
        except Exception as e:  # noqa: BLE001
            log.warning("stream retry: provider search failed (%s)", type(e).__name__)
            return reply("I can't search for another version right now.")
        fresh = [
            c for c in candidates or []
            if not {str(c.id), str(c.source_url)} & set(tried)
            and provider.likely_same(c.title, title)
        ]
        for candidate in fresh[:3]:
            try:
                with _stream_listener(ctx), stream_watchdog.retrying(retry):
                    response = await provider.stream(player, candidate)
            except Exception as e:  # noqa: BLE001
                log.warning("stream retry: provider stream failed (%s)", type(e).__name__)
                response = None
            if response is None or response.music_action != "start":
                # This one is spent too.
                retry.tried.extend([str(candidate.id), str(candidate.source_url)])
                continue
            response.matched_handler = self.name
            response.session_id = ctx.session_id
            await self._stamp_stream_play(ctx, session, provider, query, response)
            if player != ctx.room_id and ctx.app is not None:
                # Asked here, plays there: that room's satellite gets the start.
                from domovoi.room_music import deliver_later

                deliver_later(
                    ctx.app, player, music_action="start",
                    stream_url=response.music_stream_url,
                )
                response.music_action = None
            return response
        return reply("I couldn't find another version of that one.")

    async def _clear_stream_state(
        self, repo: SessionRepository, session_id
    ) -> None:
        """Reset the external-stream seam keys — used when a local/playlist
        play takes over so a later "next" doesn't skip through a stale
        external search from an hour ago."""
        await repo.set_context_key(session_id, _LAST_STREAM_QUERY_KEY, None)
        await repo.set_context_key(session_id, _LAST_STREAM_TITLE_KEY, None)

    async def _skip_via_provider(
        self,
        provider: Any,
        ctx_data: dict,
        ctx: Context,
        session: AsyncSession,
    ) -> Response | None:
        """Skip within an external provider stream via the capability seam
        (design §10.2): re-run the stored query through ``provider.search``,
        drop candidates ``likely_same`` as the current title, stream the
        first fresh one. Polite exhaustion message when nothing fresh
        remains; ``None`` (fall through to the other skip branches) when
        there's no stored query or the provider search fails."""
        query = (ctx_data.get(_LAST_STREAM_QUERY_KEY) or "").strip()
        current_title = ctx_data.get(_LAST_STREAM_TITLE_KEY) or ""
        if not query:
            return None
        try:
            candidates = await provider.search(query, limit=10)
        except Exception as e:
            log.warning("smart_skip: provider search failed for %r: %s", said(query), e)
            return None
        seen_current = False
        for candidate in candidates or []:
            title = getattr(candidate, "title", "") or ""
            if current_title and provider.likely_same(title, current_title):
                seen_current = True
                continue
            if not current_title and not seen_current:
                # No stored title to dedup against — treat the first
                # result as "what's already playing" and take the next.
                seen_current = True
                continue
            try:
                with _stream_listener(ctx):
                    response = await provider.stream(ctx.room_id, candidate)
            except Exception as e:
                log.warning("smart_skip: provider stream failed: %s", e)
                continue
            if response is None:
                continue
            response.matched_handler = self.name
            if ctx.session_id:
                try:
                    await SessionRepository(session).set_context_key(
                        ctx.session_id, _LAST_STREAM_TITLE_KEY, title
                    )
                except Exception as e:
                    log.warning("couldn't update stream skip state: %s", e)
            return response
        # Exhausted — no more different-titled results.
        return Response(
            text=(
                f"I've run out of fresh {query} results. That "
                "was the last one I had. Do you want to try a different search?"
            ),
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    async def _rescan_library(self, ctx: Context) -> Response:
        """Trigger every per-room MPD to rescan the music directory AND
        re-index ``library_tracks`` from disk.

        Two indexes need refreshing whenever files appear in MUSIC_DIR
        outside the provider download path:

          * Each MPD daemon's tag DB (per-room — they have separate
            DB files), via the ``update`` command. Needed because
            inotify events from the Windows host don't propagate
            through Docker Desktop's bind mount.
          * The core's ``library_tracks`` table, via
            `library_indexer.index_music_dir`. Needed for random
            play, "how many songs do I have", and add-to-library
            dedup.

        Both fan out from this one voice command so the user only
        needs to learn one phrase to refresh after dropping files in.
        """
        from domovoi.workers.library_indexer import index_music_dir

        any_mpd_ok = False
        for room_id, mpd in iter_mpd_clients():
            try:
                await mpd.update_library()
                any_mpd_ok = True
            except Exception as e:
                log.warning("MPD update_library failed for room=%s: %s", room_id, e)

        try:
            counts = await index_music_dir()
        except Exception as e:
            log.warning("library_tracks indexer failed during rescan: %s", e)
            counts = None

        if not any_mpd_ok and counts is None:
            return Response(
                text="I couldn't reach the music player or index the library.",
                session_id=ctx.session_id,
                matched_handler=self.name,
            )

        # Past-tense, with actual numbers — both the indexer and the
        # MPD update have already finished by the time we get here
        # (sync awaits above), so reporting in present tense leaves
        # the user wondering whether anything happened.
        if counts is None:
            text_resp = "Rescan complete — couldn't index the library this time."
        else:
            scanned = counts.get("scanned", 0)
            inserted = counts.get("inserted", 0)
            if inserted > 0:
                text_resp = (
                    f"Rescan complete — found {scanned} tracks, "
                    f"{inserted} new since last scan."
                )
            else:
                text_resp = (
                    f"Rescan complete — your library has {scanned} "
                    f"tracks and nothing's changed since last scan."
                )
        return Response(
            text=text_resp,
            session_id=ctx.session_id,
            matched_handler=self.name,
        )

    async def _simple_ack(self, action: str, ctx: Context) -> Response:
        if ctx.from_phone:
            return phone_play.phone_transport(self.name, ctx, action)
        if action == "stop":
            # A room in a group stops with its group, as it pauses with it
            # (owner, 2026-11-15); "stop here" is _stop_here.
            grouped = await self._stop_group(ctx)
            if grouped is not None:
                return grouped
        resend = self._resend_url(action, ctx)
        mpd = get_mpd_client_for(ctx.room_id)
        try:
            if action == "pause":
                await mpd.pause()
                text = "Paused."
            elif action == "resume" and resend is not None:
                # The room's satellite said its music isn't playing: MPD's
                # state says nothing about the room then, and resuming it
                # alone changes nothing there. The music_start below makes
                # the satellite join the stream again; its music_ready
                # resumes MPD (domovoi/streaming.py, 2026-11-22).
                text = "Resuming."
            elif action == "resume":
                await mpd.resume()
                text = "Resuming."
            elif action == "stop":
                await mpd.stop()
                text = "Stopped."
            elif action == "next":
                await mpd.next()
                text = "Next track."
            elif action == "previous":
                await mpd.previous()
                text = "Previous track."
            else:
                text = f"Done: {action}."
        except MPDNotPlaying:
            # The daemon answered — it refused because the queue is idle
            # (MPD ACK 55). Saying "I couldn't reach the music player"
            # here blamed the player for a stopped room and sent whoever
            # was debugging after a connection that was never broken
            # (F-V021). Same wording the now-playing path already uses.
            return self._not_playing(ctx)
        except Exception as e:
            log.warning("MPD %s failed: %s", action, e)
            # Said to the room as before; marked, so a pause the dashboard
            # or the app asked for is reported as not done rather than as
            # an HTTP 200 both clients read as "paused" (2026-10-01).
            return self._unreachable(ctx)
        # A person's pause holds until a person resumes, stops or starts
        # something: the music_ready handshake that follows every
        # music_start (a turn's auto-resume, an announcement's restart)
        # leaves this room's MPD paused meanwhile (domovoi/music_pause.py).
        # Next and previous count as a start: MPD plays the song it moves
        # to whether it was paused or not, so the hold would otherwise keep
        # a playing room paused after the next voice turn.
        if action == "pause":
            note_paused_by_person(ctx.app, ctx.room_id, True)
        elif action in ("resume", "stop", "next", "previous"):
            note_paused_by_person(ctx.app, ctx.room_id, False)
        # "stop" tears down the Pi's music subprocess; pause/resume keep the
        # HTTP stream open (MPD just stops sending audio frames during pause)
        # so no Pi-side state change needed.
        music_action: str | None = "stop" if action == "stop" else None
        if resend is not None:
            return Response(
                text=text,
                session_id=ctx.session_id,
                matched_handler=self.name,
                music_action="start",
                music_stream_url=resend,
            )
        return Response(
            text=text,
            session_id=ctx.session_id,
            matched_handler=self.name,
            music_action=music_action,
        )

    @staticmethod
    def _resend_url(action: str, ctx: Context) -> str | None:
        """For a "play"/"resume": the room's stream when its satellite
        reported its music not playing (`satellite_music_silent`), so the
        reply sends music_start again even though MPD may say "playing".
        None otherwise — the plain resume, as before."""
        if action != "resume" or ctx.app is None:
            return None
        from domovoi.streaming import satellite_music_silent

        if not satellite_music_silent(ctx.app, ctx.room_id):
            return None
        resumable = getattr(ctx.app.state, "resumable_music", None) or {}
        return resumable.get(ctx.room_id)

    async def _stop_group(self, ctx: Context) -> Response | None:
        """ "Stop" in a room that shares a queue (a group, "everywhere"
        included): every room of it stops, as a pause pauses every room of
        it (owner, 2026-11-15, reversing "stop is per room" of 2026-11-14;
        domovoi/music_groups.py). The shared queue ends — as it does when
        its host's player stops by itself (``music_groups.upkeep``) and on
        "stop everywhere" —; the host's player keeps its queue, stopped. A
        named group stays: "play X upstairs" starts it again. None when
        the room shares nothing (an ordinary stop)."""
        from domovoi import music_groups
        from domovoi.clients.mpd import own_mpd_client
        from domovoi.handlers.shared.rooms import say_rooms_by_id
        from domovoi.room_music import deliver_later

        sh = music_groups.share_of(ctx.room_id)
        if sh is None or ctx.app is None:
            return None
        rooms, host, everywhere = list(sh.rooms), sh.host, sh.everywhere
        await music_groups.end(ctx.app, sh.id, silence_members=False)
        try:
            await own_mpd_client(host).stop()
        except MPDNotPlaying:
            pass
        except Exception as e:  # noqa: BLE001 — the rooms still go quiet
            log.warning("MPD stop failed for group host room=%s: %s", host, e)
        resumable = getattr(getattr(ctx.app, "state", None), "resumable_music", None)
        for room in rooms:
            note_paused_by_person(ctx.app, room, False)
            if room == ctx.room_id:
                continue  # this room's stop is the reply's music_action
            if resumable is not None:
                resumable.pop(room, None)
            deliver_later(ctx.app, room, music_action="stop")
        return Response(
            text="Stopped everywhere." if everywhere else f"Stopped in {say_rooms_by_id(rooms)}.",
            session_id=ctx.session_id,
            matched_handler=self.name,
            music_action="stop",
            data={"stopped_group": sh.id, "rooms": rooms},
        )

    async def _stop_here(self, ctx: Context) -> Response:
        """ "Stop here", "stop the music in here", "only stop this room":
        this room alone stops — it leaves its group, the others play on. A
        room in no group: an ordinary stop."""
        if ctx.from_phone:
            return phone_play.phone_transport(self.name, ctx, "stop")
        left = await self._leave_group(ctx)
        if left is not None:
            return left
        return await self._simple_ack("stop", ctx)

    async def _leave_group(self, ctx: Context) -> Response | None:
        """ "Stop here" or "leave the group" in a room that shares a queue
        (a group): only this room stops — it leaves the group, the others
        play on (domovoi/music_groups.py). None when the room shares
        nothing (an ordinary stop)."""
        from domovoi import music_groups
        from domovoi.handlers.shared.rooms import say_rooms_by_id

        if music_groups.share_of(ctx.room_id) is None:
            return None
        left = await music_groups.leave(ctx.app, ctx.room_id)  # type: ignore[arg-type]
        if left is None:
            return None
        note_paused_by_person(ctx.app, ctx.room_id, False)
        others = [r for r in left.share.rooms if r != ctx.room_id]
        where = say_rooms_by_id(others)
        text = "Stopped."
        if where and not ctx.asked_from_room:
            text = f"Stopped here. The music plays on in {where}."
        return Response(
            text=text,
            session_id=ctx.session_id,
            matched_handler=self.name,
            music_action="stop",
            data={"left_group": left.share.id},
        )

    async def _now_playing(self, ctx: Context) -> Response:
        if ctx.from_phone:
            return phone_play.phone_now_playing(self.name, ctx)
        mpd = get_mpd_client_for(ctx.room_id)
        try:
            song = await mpd.current_song()
        except Exception as e:
            log.warning("MPD current_song failed: %s", e)
            return self._unreachable(ctx)
        if not song:
            return Response(
                text="Nothing is playing right now.",
                session_id=ctx.session_id,
                matched_handler=self.name,
            )
        try:
            state = await mpd.state()
        except Exception as e:  # noqa: BLE001 — the song alone still answers
            log.debug("MPD state failed: %s", e)
            state = None
        if state == "stop":
            # MPD keeps its current song after a stop (RAD-06: "what's
            # playing" after "stop" said "This is Hearth FM by HRTH."). A
            # paused song is still the one playing, and says so as before.
            return Response(
                text=f"Nothing is playing right now. The last thing was {_format_song(song)}.",
                session_id=ctx.session_id,
                matched_handler=self.name,
                data={"song": song, "state": "stop"},
                history_text=phone_play.NOW_PLAYING_STAND_IN,
                outside_text=True,
            )
        # Tags and station titles are outside words (R7-FH-1).
        return Response(
            text=f"This is {_format_song(song)}.",
            session_id=ctx.session_id,
            matched_handler=self.name,
            data={"song": song},
            history_text=phone_play.NOW_PLAYING_STAND_IN,
            outside_text=True,
        )

    # ── Volume ─────────────────────────────────────────────────────────
    # User-facing volume is a 1-10 knob (see level_to_percent above). It
    # maps to the satellite's HARDWARE output gain — the single point both
    # TTS and music flow through — so one command controls Domovoi's voice
    # AND the music. The handler puts the target *percent* in
    # ``Response.satellite_volume``; the streaming layer sends a
    # ``set_volume`` frame to the Pi before the spoken confirmation. MPD's
    # own volume is pinned to 100% so music isn't attenuated twice
    # (hardware × MPD). The satellite reports its real % back via
    # ``volume_status`` (Context.satellite_volume); relative "turn it up /
    # down" notches convert that to the nearest level and step by one.

    async def _pin_mpd_full(self, ctx: Context) -> None:
        """Best-effort: keep MPD at 100% so the satellite's hardware mixer
        is the sole volume control (no double attenuation of music)."""
        try:
            await get_mpd_client_for(ctx.room_id).set_volume(100)
        except Exception as e:
            log.debug("MPD pin-to-100 failed (non-fatal): %s", e)

    async def _volume_set(self, number: int, ctx: Context) -> Response:
        # `number` is a spoken 1-10 knob value: below 1 floors at 1 (50%),
        # above 10 caps at 10 (100%).
        if ctx.from_phone:
            return phone_play.phone_volume_set(self.name, ctx, number)
        level = _clamp_level(number)
        await self._pin_mpd_full(ctx)
        return Response(
            text=f"Volume set to {level}.",
            session_id=ctx.session_id,
            matched_handler=self.name,
            satellite_volume=level_to_percent(level),
        )

    async def _volume_bump(self, delta_levels: int, ctx: Context) -> Response:
        # Step one notch on the 1-10 scale from the satellite's real level
        # (default to 10 if it hasn't reported its % yet). "Turn it down"
        # bottoms out at level 1 (50%) — never quieter.
        if ctx.from_phone:
            return phone_play.phone_volume_bump(self.name, ctx, delta_levels)
        current_level = (
            percent_to_level(ctx.satellite_volume)
            if ctx.satellite_volume is not None
            else _VOLUME_MAX_LEVEL
        )
        new_level = _clamp_level(current_level + delta_levels)
        await self._pin_mpd_full(ctx)
        verb = "up" if delta_levels > 0 else "down"
        return Response(
            text=f"Volume {verb} to {new_level}.",
            session_id=ctx.session_id,
            matched_handler=self.name,
            satellite_volume=level_to_percent(new_level),
        )
