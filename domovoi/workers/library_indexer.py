"""Walks ``MUSIC_DIR`` and populates ``library_tracks`` for every audio
file found. Idempotent: re-runs use ``ON CONFLICT (file_path) DO
NOTHING`` so already-indexed files are cheap.

Why this exists: provider download pipelines write ``library_tracks`` rows for
every track it downloads, so anything added via "add to my library"
shows up. But files placed in ``MUSIC_DIR`` by hand (drag-and-drop,
rsync from another machine, an old collection moved over) only
appeared in MPD's index — the core's metadata view stayed
empty. That broke:

  * Random-play (``play a song`` / ``shuffle``) — picks from
    ``library_tracks``, so an unindexed library returns "your library
    is empty."
  * LibraryHandler's ``how many songs`` / ``what did I add today`` /
    ``do I have X`` queries — same DB lookup.
  * Add-to-library dedup (acquisition enqueue) — couldn't catch
    "manually-placed file already exists" cases.

Indexer fires from three places:

  * Domovoi startup (background task in lifespan) — first-boot
    sweep so manually-curated libraries Just Work after the first
    `python -m domovoi.main` cycle.
  * The voice "rescan my library" / "update the music library"
    command — pairs with the existing MPD ``update`` so both indexes
    stay in sync.
  * The ``/v1/admin/library/reindex`` admin endpoint — the
    dashboard's "Rescan library" button. Admin-gated since CORE-4,
    because it walks the whole tree and rescans every room's MPD.
  * The web upload handler, via ``index_paths`` — the BOUNDED variant,
    covering only the files that one request just wrote, so a
    device-tier upload does not have to reach an admin route to be
    indexed (F-A017).

After adding files, both ask every room's MPD to read the folders they
are in (``domovoi.mpd_library_sync``; F-V023): MPD's own folder watching
sees nothing on a Windows or network folder. In the web process there are
no rooms and that is a no-op; the upload asks the core instead.

Metadata strategy:

  1. ID3 / Vorbis / MP4 / ASF tags via ``domovoi.media_tags`` (title,
     artist, album, duration in seconds; since V050 also genre and year,
     by ``domovoi.library_genres``' rules, with the reader's
     ``TAGS_VERSION`` stamped on the row — rows already there get theirs
     from ``workers/library_tag_backfill.py``).
  2. If title or artist is empty, parse the filename. Reuses the core
     ``library_naming.parse_title_artist`` so the "Artist - Title.mp3"
     parsing rules are consistent across every ingest path (this
     indexer + provider plugins via ``sdk.library``). One exception
     (2026-11-13): "A - B" where B is an artist the library already has
     and A isn't is read "Title - Artist" (:func:`_fallback_filename_parse`;
     the library's artists are loaded once per sweep).
  3. Last-resort fall back: title = filename stem, artist = NULL.

Files are recorded under ``added_via='manual'`` so the audit trail
distinguishes hand-placed files from provider downloads (which stamp
``added_via='voice'``).

Never on the event loop, and never twice (2026-10-16 delta review B2):
the walk and every tag read run in worker threads (the read in
``domovoi.executors``' bounded ``tags`` pool), and a file whose path is
already in ``library_tracks`` is skipped BEFORE its tags are read. An
indexed row is never updated from the file (a changed file keeps its row,
as it always has), so its path is all "already indexed" means, and a boot
re-reads only the files that are new since the last one. (Before, every
boot read every file's tags on the loop just to find each row already
there, and one slow file could stall the core past its loop watchdog.)
"""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from typing import Any, Iterable

from sqlalchemy import text

from domovoi import disk_activity, executors
from domovoi.config import settings
from domovoi.db.session import session_scope
from domovoi.library_genres import TAGS_VERSION
from domovoi.library_naming import parse_title_artist as _parse_title_artist
from domovoi.library_naming import split_dashed, strip_trailing_modifier
from domovoi.mpd_library_sync import update_rooms_for

log = logging.getLogger(__name__)


# TAGS_VERSION (domovoi/library_genres.py): the version of what
# _read_tags reads, stamped on every row it wrote genre and year for.


# Extensions the tag reader (domovoi.media_tags) reads. We skip everything else to avoid
# pointless inserts of cover art / lyrics / random binaries that
# happen to live in MUSIC_DIR.
_AUDIO_EXTENSIONS = frozenset({
    ".mp3", ".m4a", ".mp4", ".flac", ".ogg", ".oga",
    ".opus", ".wav", ".wma", ".aac", ".alac",
})


#: Where each format keeps the genre: ID3 TCON, Vorbis / APE GENRE, MP4
#: ©gen (text) and gnre (an ID3v1 number plus one), ASF WM/Genre.
_GENRE_KEYS = ("TCON", "genre", "©gen", "WM/Genre", "Genre")
#: The original year first (a remaster's own date is not the song's era),
#: then the date: ID3v2.4 TDOR, ID3v2.3 TORY, the TXXX / Vorbis / APE /
#: MP4 freeform originaldate and originalyear taggers write, ASF
#: WM/OriginalReleaseYear; then TDRC, TYER, Vorbis DATE / YEAR, MP4 ©day,
#: ASF WM/Year.
_ORIGINAL_YEAR_KEYS = (
    "TDOR", "TORY", "TXXX:originalyear", "TXXX:ORIGINALYEAR", "TXXX:originaldate",
    "TXXX:ORIGINALDATE", "originaldate", "originalyear",
    "----:com.apple.iTunes:ORIGINALDATE", "----:com.apple.iTunes:originaldate",
    "----:com.apple.iTunes:ORIGINALYEAR", "WM/OriginalReleaseYear",
)
_YEAR_KEYS = ("TDRC", "TYER", "date", "year", "©day", "WM/Year", "Year")


def _text_values(tags: Any, *keys: str) -> list[str]:
    """Every value of ``keys``, in order, as text: an ID3 TXXX frame's
    texts, an MP4 freeform item's UTF-8 bytes, an ASF value's text; an MP4
    ``gnre`` number is never here (see :func:`_genre_values`)."""
    out: list[str] = []
    for key in keys:
        for value in tags.get(key):
            if value is None:
                continue
            texts = getattr(value, "text", None)
            if isinstance(texts, list):
                out.extend(str(t) for t in texts)
            elif isinstance(value, (bytes, bytearray)):
                out.append(bytes(value).decode("utf-8", "replace").rstrip("\x00"))
            else:
                out.append(str(value))
    return [t.strip() for t in out if t and t.strip()]


def _genre_values(tags: Any) -> list[str]:
    """The file's genre values as text; an MP4 ``gnre`` atom (a big-endian
    ID3v1 number plus one) becomes the number, which genre_keys reads."""
    values = _text_values(tags, *_GENRE_KEYS)
    for raw in tags.get("gnre"):
        n: int | None = None
        if isinstance(raw, (bytes, bytearray)) and 1 <= len(raw) <= 2:
            n = int.from_bytes(bytes(raw), "big")
        elif isinstance(raw, int) and not isinstance(raw, bool):
            n = raw
        if n is not None and n >= 1:
            values.append(str(n - 1))
    return values


def _year_of(tags: Any) -> int | None:
    from domovoi.library_genres import bounded, parse_year

    for keys in (_ORIGINAL_YEAR_KEYS, _YEAR_KEYS):
        for value in bounded(_text_values(tags, *keys)):
            year = parse_year(value)
            if year is not None:
                return year
    return None


def _no_nul(text: str | None) -> str | None:
    """A tag value without NUL characters, which Postgres refuses in text
    (one in a title would abort the whole sweep's transaction); None when
    nothing else is left."""
    if text is None:
        return None
    cleaned = text.replace("\x00", "").strip()
    return cleaned or None


# A lone UTF-16 surrogate (U+D800-U+DFFF): what Python's surrogateescape
# makes of a byte that isn't UTF-8 in a POSIX file name ("Ne\udc90Yo"). No
# database can store one (Postgres refuses it, so the row isn't written).
_SURROGATE_RE = re.compile("[\ud800-\udfff]")
# A C1 control character (U+0080-U+009F): never text. One in a tag means
# the tagger wrote UTF-8 or Windows-1252 bytes into a frame marked
# Latin-1 ("Neâ\x80\x90Yo" is "Ne‐Yo" in UTF-8, "Don\x92t" is "Don’t" in
# Windows-1252).
_C1_RE = re.compile("[\x80-\x9f]")
_REPLACEMENT = "�"


def clean_tag_text(text: str | None) -> tuple[str | None, bool]:
    """A tag or file-name string as it may be stored: ``(text, bad)``.

    * Lone surrogates from surrogateescape are turned back into their
      bytes and decoded as UTF-8 (then Windows-1252); what still doesn't
      decode becomes U+FFFD.
    * Latin-1 text that is really UTF-8 ("Neâ\\x80\\x90Yo") is decoded as
      UTF-8 ("Ne‐Yo").
    * A remaining C1 control character is read as Windows-1252 ("\\x92" →
      "’") where that names a character, else becomes U+FFFD.

    ``bad`` is True when anything had to become U+FFFD: the text lost a
    character, and the row is listed as "bad encoding" by the re-match's
    dry run. Never returns a lone surrogate. Pure."""
    if text is None:
        return None, False
    s, bad = text, False
    if _SURROGATE_RE.search(s):
        try:
            raw = s.encode("utf-8", "surrogateescape")
        except UnicodeError:
            raw = None
        if raw is None:
            s, bad = _SURROGATE_RE.sub(_REPLACEMENT, s), True
        else:
            for codec in ("utf-8", "cp1252"):
                try:
                    s = raw.decode(codec)
                    break
                except UnicodeError:
                    continue
            else:
                s, bad = raw.decode("utf-8", "replace"), True
    if _C1_RE.search(s) or (s and max(s) <= "\xff" and any(ch >= "\x80" for ch in s)):
        try:
            fixed = s.encode("latin-1").decode("utf-8")
        except UnicodeError:
            fixed = None
        if fixed is not None and fixed != s and not _C1_RE.search(fixed):
            s = fixed
    if _C1_RE.search(s):
        out = []
        for ch in s:
            if "\x80" <= ch <= "\x9f":
                try:
                    out.append(bytes([ord(ch)]).decode("cp1252"))
                except UnicodeError:
                    out.append(_REPLACEMENT)
                    bad = True
            else:
                out.append(ch)
        s = "".join(out)
    return s, bad


#: What :func:`_read_tags` gives for a file with none of the V058 fields.
_NO_IDS: dict[str, Any] = {
    "mb_recording_id": None, "mb_release_id": None, "mb_release_group_id": None,
    "artist_credits": None, "file_playlists": None,
}


def _read_tags(path: Path) -> dict[str, Any]:
    """Pull title / artist / album / duration_sec / genre / genre_keys /
    year from a file's tags (genre and year since V050; the rules are
    ``domovoi.library_genres``).

    Returns a dict with whatever was present; missing keys map to None.
    Best-effort: a corrupt file or a format the reader doesn't know just
    yields an empty dict, the indexer falls through to filename
    parsing.

    Each container keeps its tags under its own names (ID3 frames,
    Vorbis fields, MP4 atoms, ASF attributes), so the same field has a
    different name per format: ``Tags.first`` tries a few common names
    per field, in priority order, and a name a format can't hold is just
    absent. A multi-valued field gives its first value (an ID3v2.4 frame
    with two artists gives the first; before 2026-10-15 it gave both
    joined by a NUL, which Postgres refuses).
    """
    from domovoi import media_tags

    try:
        f = media_tags.read(path)
    except Exception as e:
        log.debug("tag read failed for %s: %s", path, e)
        return {}
    if f is None:
        return {}

    out: dict[str, Any] = {"title": None, "artist": None, "album": None, "duration_sec": None,
                           "genre": None, "genre_keys": None, "year": None, **_NO_IDS}

    if f.duration is not None and f.duration > 0:
        out["duration_sec"] = int(f.duration)

    tags = f.tags
    if tags is None:
        return out

    bad = False

    def _text(*keys: str) -> str | None:
        nonlocal bad
        cleaned, lost = clean_tag_text(_no_nul(tags.first(*keys)))
        bad = bad or lost
        return cleaned

    out["title"] = _text("TIT2", "title", "©nam", "Title")
    # WMA keeps the artist in Author and the album in WM/AlbumTitle, and
    # MP4 the album artist in aART (read since 2026-10-15).
    out["artist"] = _text("TPE1", "artist", "©ART", "Artist", "Author", "albumartist",
                          "TPE2", "aART", "WM/AlbumArtist")
    out["album"] = _text("TALB", "album", "©alb", "Album", "WM/AlbumTitle")
    if bad:
        out["bad_encoding"] = True
        log.warning("library indexer: %s: a tag held text that couldn't be decoded "
                    "(kept with U+FFFD in its place)", path.name)
    # A file whose genre or date is malformed still gives its title.
    try:
        from domovoi.library_genres import display_genre, genre_keys

        values = _genre_values(tags)
        out["genre"] = display_genre(values)
        out["genre_keys"] = genre_keys(values) or None
        out["year"] = _year_of(tags)
    except Exception as e:  # noqa: BLE001 — best-effort, like the read itself
        log.debug("genre/year read failed for %s: %s", path, e)
    # The file's own MusicBrainz ids, every credited artist and the
    # playlists it names (TAGS_VERSION 2, V058; domovoi/library_file_ids.py).
    try:
        from domovoi.library_file_ids import read_ids

        out.update(read_ids(tags))
    except Exception as e:  # noqa: BLE001 — best-effort, like the read itself
        log.debug("id/credit read failed for %s: %s", path, e)
    return out


#: Artist credits that name nobody ("Unknown Artist"), by alias_key: never
#: evidence that one side of a file name is an artist.
_NOT_AN_ARTIST_KEYS = frozenset({"unknownartist", "variousartists", "unknown", "va"})
#: A trailing "(...)" on a file name that is upload decoration, not part of
#: the song's title ("(Official Video)", "[HD]", "(Lyrics)").
_DECORATION_RE = re.compile(
    r"official|video|audio|lyrics?|visuali[sz]er|\bhd\b|\bhq\b|\b4k\b", re.I,
)


def artist_keys(credit: str | None) -> set[str]:
    """The keys an artist credit is known by: the whole credit's and each
    performer's (``spoken_names.alias_key`` over ``split_credit``, the same
    keys the library's name tables use), without the ones naming nobody."""
    from domovoi.handlers.shared.spoken_names import alias_key, split_credit

    raw = (credit or "").strip()
    if not raw:
        return set()
    keys = {alias_key(raw), *(alias_key(p) for p in split_credit(raw))}
    return {k for k in keys if k and k not in _NOT_AN_ARTIST_KEYS}


def known_artist_keys_of(credits: Iterable[str | None]) -> frozenset[str]:
    """Pure: every :func:`artist_keys` of ``credits``."""
    out: set[str] = set()
    for credit in credits:
        out |= artist_keys(credit)
    return frozenset(out)


async def known_artist_keys(session: Any) -> frozenset[str] | None:
    """The keys of every artist already in the library (one query; the
    keys are worked out in a worker thread), for reading an untagged
    file's name the right way round. Loaded once per sweep, and only when
    the sweep has a new file to read. None when there are none or the read
    fails: the file name is then read as "Artist - Title", as before."""
    try:
        result = await session.execute(text(
            "SELECT DISTINCT artist FROM library_tracks "
            "WHERE artist IS NOT NULL AND artist <> ''"
        ))
        credits = [r[0] for r in result]
        keys = await asyncio.to_thread(known_artist_keys_of, credits)
    except Exception as e:  # noqa: BLE001 — a nicety; the old reading still works
        log.debug("library indexer: couldn't load the library's artists: %s", e)
        return None
    return keys or None


def _fallback_filename_parse(
    path: Path, known_artists: frozenset[str] | None = None,
) -> tuple[str | None, str | None]:
    """When tags are missing, parse "Artist - Title.mp3" via the same
    helper every ingest path uses. Returns (artist, title); either may
    be None if the filename doesn't fit the pattern.

    ``known_artists`` (:func:`known_artist_keys`): when the part AFTER the
    dash names an artist the library already has (the whole credit, or one
    performer of an "X & Y" / "feat." credit) and the part before it
    doesn't, the name is "Title - Artist" and is read that way round. A
    trailing "(...)" that isn't upload decoration stays on the title: "I
    against I - Massive Attack & Mos Def (Blade II version)" is the title
    "I against I (Blade II version)" by "Massive Attack & Mos Def". Pure.
    """
    if known_artists:
        parts = split_dashed(path.stem)
        if parts is not None:
            first, rest = parts
            second, modifier = strip_trailing_modifier(rest)
            if (
                first and second
                and artist_keys(second) & known_artists
                and not artist_keys(first) & known_artists
            ):
                title = first
                if modifier and not _DECORATION_RE.search(modifier):
                    title = f"{first} {modifier}"
                return second, title
    artist, title = _parse_title_artist(path.stem)
    if title is None:
        # No "Artist - Title" structure. Use the bare stem as title;
        # leave artist None and let the user fix it later via tags.
        return None, path.stem.strip() or None
    return artist, title


def _resolve_metadata_for(
    path: Path, known_artists: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Best-effort metadata pulled from tags first, filename fallback
    second. Always returns a dict with at least ``title`` populated
    (worst case: the bare filename stem). Blocking: the indexer runs it in
    the ``tags`` pool (:func:`read_metadata`). ``known_artists``: see
    :func:`_fallback_filename_parse`."""
    tags = _read_tags(path)
    title = tags.get("title")
    artist = tags.get("artist")
    bad = bool(tags.get("bad_encoding"))
    if not title or not artist:
        fn_artist, fn_title = _fallback_filename_parse(path, known_artists)
        # A POSIX file name that isn't UTF-8 reaches Python with lone
        # surrogates (surrogateescape): never stored as they are.
        fn_artist, lost_a = clean_tag_text(fn_artist)
        fn_title, lost_t = clean_tag_text(fn_title)
        if (not title and lost_t) or (not artist and lost_a):
            bad = True
        title = title or fn_title
        artist = artist or fn_artist
    if not title:
        title, lost = clean_tag_text(path.stem)
        bad = bad or lost
    return {
        "title": title,
        "artist": artist,
        "bad_encoding": bad,
        "album": tags.get("album"),
        "duration_sec": tags.get("duration_sec"),
        "genre": tags.get("genre"),
        "genre_keys": tags.get("genre_keys"),
        "year": tags.get("year"),
        **{k: tags.get(k) for k in _NO_IDS},
    }


async def read_metadata(
    path: Path, known_artists: frozenset[str] | None = None,
) -> dict[str, Any]:
    """:func:`_resolve_metadata_for`, in the ``tags`` pool: off the event
    loop, two files at a time at most."""
    if known_artists:
        return await executors.run("tags", _resolve_metadata_for, path, known_artists)
    return await executors.run("tags", _resolve_metadata_for, path)


async def _is_indexed(session: Any, path: Path) -> bool:
    row = (await session.execute(
        text("SELECT 1 FROM library_tracks WHERE file_path = :fp"), {"fp": str(path)},
    )).first()
    return row is not None


async def _indexed_paths(session: Any) -> set[str]:
    """Every ``file_path`` already in the library, in one query (a sweep
    checks each file it finds against it before reading any tags)."""
    rows = await session.execute(text("SELECT file_path FROM library_tracks"))
    return {r[0] for r in rows}


async def _insert_track(
    session: Any, path: Path, *, known_new: bool = False,
    known_artists: frozenset[str] | None = None,
) -> bool:
    """INSERT one audio file into ``library_tracks``; no-op when its
    ``file_path`` is already there, which is checked BEFORE the file's
    tags are read (``known_new``: the caller just checked). Returns True
    when a row was really added (so callers can tell inserted from
    skipped). ``known_artists``: :func:`known_artist_keys`, loaded once by
    the caller.

    Split out of :func:`index_music_dir` so the bounded post-write path
    (:func:`index_paths`) writes rows exactly the way the full sweep
    does — same metadata resolution, same idempotent INSERT, same
    ``added_via='manual'`` audit stamp.

    INSERT ... SELECT WHERE NOT EXISTS, rather than INSERT ... ON
    CONFLICT DO NOTHING.

    Both no-op on duplicate file_path, but the ON CONFLICT form
    pre-allocates ``nextval('library_tracks_id_seq')`` BEFORE the
    conflict check fires and Postgres doesn't roll the sequence back —
    so every boot's re-scan of a 767-track library burns 767 sequence
    values for zero actual inserts. After a few restarts,
    library_tracks.id values skip into the thousands while the real row
    count barely moves.

    The SELECT/WHERE-NOT-EXISTS form only calls ``nextval()`` when the
    SELECT yields a row, so the sequence advances exactly once per real
    insert. Still uses rowcount to distinguish actual insert vs. no-op
    (a row another writer added between the check and the insert).
    """
    if not known_new and await _is_indexed(session, path):
        return False
    meta = await read_metadata(path, known_artists)
    result = await session.execute(
        text(
            """
            INSERT INTO library_tracks
              (file_path, title, artist, album, duration_sec, added_via,
               genre, genre_keys, genre_source, year, year_source, tags_version,
               musicbrainz_recording_id, musicbrainz_release_id,
               musicbrainz_release_group_id, artist_credits, file_playlists,
               enriched_at, enrich_outcome)
            SELECT :fp, :t, :a, :al, :d, 'manual',
                   :g, CAST(:gk AS text[]),
                   CASE WHEN CAST(:gk AS text[]) IS NULL THEN NULL ELSE 'tag' END,
                   CAST(:y AS smallint),
                   CASE WHEN CAST(:y AS smallint) IS NULL THEN NULL ELSE 'tag' END, :tv,
                   CAST(:mb AS text), CAST(:mbr AS text), CAST(:mbg AS text),
                   CAST(:ac AS text[]), CAST(:fpl AS text[]),
                   -- A file that names its own recording is identified: it
                   -- is never fingerprinted (outcome 'file', V058).
                   CASE WHEN CAST(:mb AS text) IS NULL THEN NULL ELSE NOW() END,
                   CASE WHEN CAST(:mb AS text) IS NULL THEN NULL ELSE 'file' END
            WHERE NOT EXISTS (
              SELECT 1 FROM library_tracks WHERE file_path = :fp
            )
            """
        ),
        {
            "fp": str(path),
            "t": meta["title"],
            "a": meta["artist"],
            "al": meta["album"],
            "d": meta["duration_sec"],
            "g": meta.get("genre"),
            "gk": meta.get("genre_keys"),
            "y": meta.get("year"),
            "tv": TAGS_VERSION,
            "mb": meta.get("mb_recording_id"),
            "mbr": meta.get("mb_release_id"),
            "mbg": meta.get("mb_release_group_id"),
            "ac": meta.get("artist_credits"),
            "fpl": meta.get("file_playlists"),
        },
    )
    return (result.rowcount or 0) > 0


def _under_music_dir(path: Path) -> Path | None:
    """``path`` resolved, if it really is a file inside MUSIC_DIR with an
    audio extension — otherwise None.

    :func:`index_paths` is reached from an upload handler, so its
    argument is caller-derived and gets checked here rather than
    trusted: a name that resolves outside MUSIC_DIR (``..``, a symlink,
    an absolute path from somewhere else) indexes nothing.
    """
    music_dir = Path(settings.music_dir).expanduser()
    try:
        root = music_dir.resolve(strict=False)
        resolved = Path(path).expanduser().resolve(strict=False)
        resolved.relative_to(root)
    except (OSError, ValueError):
        return None
    if resolved.suffix.lower() not in _AUDIO_EXTENSIONS:
        return None
    from domovoi.library_trash import TRASH_DIR_NAME

    if TRASH_DIR_NAME in resolved.relative_to(root).parts:
        return None  # a copy the duplicates finder moved out of the library
    if not resolved.is_file():
        return None
    return resolved


async def index_paths(paths: Iterable[Path | str]) -> dict[str, int]:
    """Index exactly ``paths`` into ``library_tracks`` — the BOUNDED
    counterpart of :func:`index_music_dir`. Same counts dict.

    Why this exists (F-A017). Uploading into the library is an ordinary
    household action on the device tier, but the post-write index it
    depends on used to be the core's ``/v1/admin/library/reindex``,
    which CORE-4 moved to the admin tier — rightly, because it walks the
    whole tree and rescans every room's MPD. The upload then wrote its
    files and indexed nothing: a phone's upload reported success and the
    track never appeared.

    The gate is not the problem; the hop was. A post-write index is an
    implicit consequence of a write the caller was already allowed to
    make, and the work is bounded by what that one request wrote — so it
    runs in-process here, and the admin gate on the user-triggered
    library-wide sweep stays exactly where CORE-4 put it.

    Paths that are not audio files, are not files at all, or resolve
    outside MUSIC_DIR are counted as errors and indexed not at all.
    """
    wanted: list[Path] = []
    errors = 0
    for raw in paths:
        resolved = await asyncio.to_thread(_under_music_dir, Path(raw))
        if resolved is None:
            errors += 1
            log.warning("library indexer: refusing to index %s", raw)
            continue
        wanted.append(resolved)
    if wanted:
        wanted = await _not_received(wanted, Path(settings.music_dir))

    inserted = skipped = 0
    added: list[Path] = []
    if wanted:
        async with session_scope() as session:
            known_artists = await known_artist_keys(session)
            for path in wanted:
                try:
                    if await _insert_track(session, path, known_artists=known_artists):
                        inserted += 1
                        added.append(path)
                    else:
                        skipped += 1
                except Exception as e:
                    errors += 1
                    log.warning("library indexer: failed on %s: %s", path, e)

            if inserted > 0:
                # Same commit-coupled NOTIFY the full sweep fires, so the
                # dashboard's Library / Stats views refetch the moment
                # the uploaded rows land.
                await session.execute(
                    text("SELECT pg_notify('library_changed', :payload)"),
                    {"payload": f"inserted={inserted}"},
                )

            await session.commit()

    log.info(
        "library indexer: indexed %d path(s) — inserted=%d skipped=%d errors=%d",
        len(wanted), inserted, skipped, errors,
    )
    if added:
        await update_rooms_for(added, reason="library indexer")
    return {
        "scanned": len(wanted),
        "inserted": inserted,
        "skipped": skipped,
        "errors": errors,
    }


async def _sweep_cover_versions(found: list[Path], skip: set[str]) -> int:
    """Compare each already-indexed file's cover signature
    (:func:`domovoi.library_cover_version.cover_signature`: stats of the
    file and its album-folder image, never a tag read) with the one stored,
    move ``cover_rev`` where it changed (one NOTIFY for all) and record
    first readings silently. Its own transaction, after the walk's: it
    never touches the walk's inserts, and a failure here costs nothing but
    the cover check. ``skip``: files this walk just inserted (their first
    reading comes next walk). Returns how many tracks moved."""
    from domovoi import library_cover_version as cover_version

    async with session_scope() as session:
        known_rows = {
            r[1]: (int(r[0]), r[2]) for r in await session.execute(
                text("SELECT id, file_path, cover_sig FROM library_tracks"))
        }
        paths = [p for p in found if str(p) in known_rows and str(p) not in skip]
        if not paths:
            return 0
        sigs = await asyncio.to_thread(cover_version.cover_signatures, paths)
        first: dict[int, str | None] = {}
        changed: dict[int, str | None] = {}
        for path_str, sig in sigs.items():
            if sig is None:
                continue
            track_id, stored = known_rows[path_str]
            if stored is None:
                first[track_id] = sig
            elif stored != sig:
                changed[track_id] = sig
        # Rows whose art didn't change are not written at all.
        await cover_version.record_signatures(session, first)
        moved = await cover_version.bump(session, changed, changed)
        await session.commit()
    if moved:
        log.info("library indexer: cover art changed on %d track(s)", moved)
    return moved


def _audio_files(music_dir: Path) -> list[Path]:
    """Every audio file under ``music_dir`` (blocking: a worker thread),
    except what is in Domovoi's trash folder (``domovoi/library_trash.py``)."""
    from domovoi.library_trash import TRASH_DIR_NAME

    return [p for p in music_dir.rglob("*")
            if p.suffix.lower() in _AUDIO_EXTENSIONS and TRASH_DIR_NAME not in p.parts
            and p.is_file()]


async def _not_received(paths: list[Path], music_dir: Path) -> list[Path]:
    """``paths`` without the files received from a friend house whose
    bytes are the friend's (FRIEND-SHARES 2.4 step 3, security F2): their
    tags are never read here. One made one's own copy of is indexed like
    any other. When the marks can't be read, nothing is indexed."""
    from domovoi.friend_houses import received_files

    raw = await received_files.raw_rels_now("core:music")
    if raw is None:
        return []
    if not raw:
        return paths

    def _unmarked() -> list[Path]:     # resolves every path: a worker thread
        root = music_dir.expanduser().resolve(strict=False)
        out = []
        for p in paths:
            try:
                rel = Path(p).resolve(strict=False).relative_to(root).as_posix()
            except ValueError:
                rel = None
            if rel is None or received_files.key(rel) not in raw:
                out.append(p)
        return out

    return await asyncio.to_thread(_unmarked)


@disk_activity.noted("music library scan")
async def index_music_dir() -> dict[str, int]:
    """Walk ``MUSIC_DIR`` and INSERT ... ON CONFLICT DO NOTHING into
    library_tracks for every audio file. Returns counts:
    ``{"scanned": N, "inserted": M, "skipped": S, "errors": E}``.

    ``scanned`` = total audio files visited.
    ``inserted`` = rows actually added (new files).
    ``skipped`` = rows already present (file_path collision).
    ``errors`` = files that raised — count is logged, but failures
    are non-fatal so a single corrupt MP3 doesn't stop the sweep.
    """
    music_dir = Path(settings.music_dir).expanduser()
    if not await asyncio.to_thread(music_dir.is_dir):
        log.warning(
            "library indexer: MUSIC_DIR=%s does not exist or is not a "
            "directory; skipping",
            music_dir,
        )
        return {"scanned": 0, "inserted": 0, "skipped": 0, "errors": 0}

    log.info("library indexer: walking %s", music_dir)
    scanned = inserted = skipped = errors = 0
    added: list[Path] = []
    found = await _not_received(await asyncio.to_thread(_audio_files, music_dir), music_dir)

    async with session_scope() as session:
        known = await _indexed_paths(session)
        # The library's artists, for reading untagged file names the right
        # way round: one query, and only once there is a new file to read.
        known_artists: frozenset[str] | None = None
        artists_loaded = False
        for path in found:
            scanned += 1
            if str(path) in known:
                skipped += 1        # already indexed: its tags are not read again
                continue
            if not artists_loaded:
                artists_loaded = True
                known_artists = await known_artist_keys(session)
            try:
                if await _insert_track(session, path, known_new=True, known_artists=known_artists):
                    inserted += 1
                    added.append(path)
                else:
                    skipped += 1
            except Exception as e:
                errors += 1
                log.warning("library indexer: failed on %s: %s", path, e)

        if inserted > 0:
            # Wake the web dashboard's LISTEN task so the Library / Stats
            # views refetch the moment new rows land — the web "Upload"
            # flow and the voice "rescan my library" path both lean on
            # this for a hands-free refresh. Same in-transaction
            # pg_notify pattern the downloads / calendar / radio mutation
            # sites use; the web poll loop is the ~1.5 s fallback if the
            # NOTIFY is ever missed. Only fire when something actually
            # changed (skip the no-op re-scans every boot does).
            await session.execute(
                text("SELECT pg_notify('library_changed', :payload)"),
                {"payload": f"inserted={inserted}"},
            )

        await session.commit()

    log.info(
        "library indexer: scanned=%d inserted=%d skipped=%d errors=%d",
        scanned, inserted, skipped, errors,
    )
    # Art that changed since the last walk (V059): the file itself
    # (re-tagged, a new embedded picture) or its album-folder image. Stats
    # only, each folder listed once, never a tag read; a first reading is
    # recorded without counting as a change.
    try:
        await _sweep_cover_versions(found, {str(p) for p in added})
    except Exception as e:  # noqa: BLE001 — covers wait for the next walk
        log.warning("library indexer: couldn't check cover art versions: %s", e)
    if added:
        # Each room's MPD plays from its own database, which a Windows or
        # network music folder never tells about new files (F-V023).
        await update_rooms_for(added, reason="library indexer")
    # Playlists the files name (.m3u files, PLAYLIST tags; V058): synced on
    # every walk, so a rescan picks up a changed playlist file.
    try:
        from domovoi.library_playlists_import import sync_file_playlists

        await sync_file_playlists()
    except Exception as e:  # noqa: BLE001 — the playlists wait for the next walk
        log.warning("library indexer: couldn't sync playlists from files: %s", e)
    if scanned:
        # A big read just filled the file cache: hand it back now rather
        # than within two minutes (Memory use, domovoi/smart_memory.py).
        from domovoi import smart_memory

        smart_memory.ring_cache_trim("library scan")
    return {"scanned": scanned, "inserted": inserted, "skipped": skipped, "errors": errors}
