"""The cover-art writer never loses a tag's frames (R7-MEDIA2-3, -4, -5).

Before 1.5.0 the writer's ID3 walk stopped silently at the first frame id
it didn't know (an old tagger's "TCP\\0" or "COM " inside a v2.3 tag, a v2.4
tag whose sizes it read the wrong way, a damaged frame) and rebuilt the tag
from the frames it had read: every later frame (title, artist, lyrics,
ReplayGain, chapters) was gone from the household's file. Now such a file
is skipped byte for byte, every write is read back frame by frame, Undo can
put the whole original tag back, a write that raises never stalls the
queue, a fetched cover is decoded before it is embedded, and a read-only
check lists the files the old fault may have stripped.

The MP3s are built here: a minimal ID3v2 tag plus a silent MPEG stream.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import struct
from pathlib import Path

import pytest
from sqlalchemy import text

from domovoi import cover_art_writer as cw
from domovoi.config import settings
from domovoi.tests import media_writer as mw
from domovoi.tests.conftest import requires_db

MBID = "6f0e7c58-6a49-4e0c-8a4e-6b1d2f9f8f11"
REL = "11111111-1111-1111-1111-111111111111"


# ─── building files ──────────────────────────────────────────────────────


def _syncsafe(n: int) -> bytes:
    return bytes(((n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F))


def frame(fid: bytes, body: bytes, *, version: int = 3, plain: bool = False, flags: int = 0) -> bytes:
    """One raw ID3v2.3/2.4 frame; ``plain`` writes a v2.4 size as a plain
    integer, as iTunes did."""
    size = struct.pack(">I", len(body)) if version == 3 or plain else _syncsafe(len(body))
    return fid + size + struct.pack(">H", flags) + body


def txt(s: str) -> bytes:
    return b"\x03" + s.encode("utf-8")


def apic(data: bytes, ptype: int = 3, desc: bytes = b"") -> bytes:
    return b"\x00image/jpeg\x00" + bytes([ptype]) + desc + b"\x00" + data


def tag(frames: list[bytes], *, version: int = 3, padding: int = 64) -> bytes:
    data = b"".join(frames) + b"\x00" * padding
    return b"ID3" + bytes((version, 0, 0)) + _syncsafe(len(data)) + data


def mp3(path: Path, frames: list[bytes], **kw) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(tag(frames, **kw) + mw.silent_mp3())
    return path


def jpeg(w: int = 300, h: int = 300, colour: str = "red") -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (w, h), colour).save(buf, "JPEG")
    return buf.getvalue()


def png(w: int = 300, h: int = 300) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (w, h), "blue").save(buf, "PNG")
    return buf.getvalue()


# Different sizes: the writer counts a picture of the same length and
# dimensions as the same cover (``same_picture``).
OLD = jpeg(320, 320, colour="green")
NEW = jpeg(colour="red")


def rich_frames(version: int) -> list[bytes]:
    """A tag as a real library has them: names, lyrics, ReplayGain, a
    comment, a chapter, private data, a front and a back cover."""
    v = version
    return [
        frame(b"TIT2", txt("Song"), version=v),
        frame(b"TPE1", txt("Artist"), version=v),
        frame(b"APIC", apic(OLD, 3, b"mine"), version=v),
        frame(b"TALB", txt("Album"), version=v),
        frame(b"USLT", b"\x03eng\x00" + b"la la la\n" * 40, version=v),
        frame(b"TXXX", b"\x03REPLAYGAIN_TRACK_GAIN\x00-6.20 dB", version=v),
        frame(b"COMM", b"\x03eng\x00a comment", version=v),
        frame(b"CHAP", b"ch1\x00" + struct.pack(">IIII", 0, 1000, 0xFFFFFFFF, 0xFFFFFFFF), version=v),
        frame(b"PRIV", b"owner\x00" + bytes(range(256)), version=v),
        frame(b"APIC", apic(b"\xff\xd8\xffBACK", 4, b"back"), version=v),
        frame(b"TRCK", txt("3/12"), version=v),
    ]


def snap_path(tmp_path: Path, name: str = "7-0123456789abcdef.json") -> Path:
    return tmp_path / "cover_art" / "originals" / name


def non_picture(path: Path) -> list[tuple[str, int, bytes]]:
    parsed = cw._parse(path, "id3")
    return [(f.fid, f.flags, f.body) for f in parsed.frames if f.fid != "APIC"]


def frames_of(path: Path) -> list[tuple[str, int, bytes]]:
    return [(f.fid, f.flags, f.body) for f in cw._parse(path, "id3").frames]


# ─── 1. A tag the walk can't read to its end is skipped, untouched ───────


@pytest.mark.parametrize("odd", [b"TCP\x00", b"TS2\x00", b"COM ", b"TT2 "])
def test_an_old_three_letter_id_mid_tag_is_skipped_byte_identical(tmp_path, odd) -> None:
    p = mp3(tmp_path / "a.mp3", [
        frame(b"TIT2", txt("Song")), frame(odd, txt("1")),
        frame(b"TPE1", txt("Artist")), frame(b"USLT", b"\x03eng\x00words"),
    ])
    before = p.read_bytes()
    with pytest.raises(cw.CoverWriteSkipped, match="tag is damaged"):
        cw.write_front_cover(p, NEW, snapshot_path=snap_path(tmp_path))
    assert p.read_bytes() == before
    assert not snap_path(tmp_path).exists()             # nothing written anywhere
    assert [x.name for x in tmp_path.iterdir() if x.name.endswith(".domovoi-tmp")] == []


def test_an_odd_id_before_the_title_and_artist_is_skipped_byte_identical(tmp_path) -> None:
    p = mp3(tmp_path / "a.mp3", [
        frame(b"TCP\x00", txt("1")), frame(b"TIT2", txt("Song")), frame(b"TPE1", txt("Artist")),
    ])
    before = p.read_bytes()
    with pytest.raises(cw.CoverWriteSkipped, match="tag is damaged"):
        cw.write_front_cover(p, NEW, snapshot_path=snap_path(tmp_path))
    assert p.read_bytes() == before


@pytest.mark.parametrize("junk", [
    b"\x01\x02\x03\x04garbage that is no frame at all" + b"\x00" * 8,
    b"\x00" * 20 + b"stray bytes in the padding",
    b"tit2" + struct.pack(">I", 2) + b"\x00\x00" + b"\x03x",       # lower case: no frame id
])
def test_garbage_mid_tag_is_skipped(tmp_path, junk) -> None:
    p = tmp_path / "a.mp3"
    data = frame(b"TIT2", txt("Song")) + junk + frame(b"TPE1", txt("Artist"))
    p.write_bytes(b"ID3\x03\x00\x00" + _syncsafe(len(data)) + data + mw.silent_mp3())
    before = p.read_bytes()
    with pytest.raises(cw.CoverWriteSkipped, match="tag is damaged"):
        cw.write_front_cover(p, NEW, snapshot_path=snap_path(tmp_path))
    assert p.read_bytes() == before


def test_a_frame_running_past_the_tag_is_skipped(tmp_path) -> None:
    p = tmp_path / "a.mp3"
    data = frame(b"TIT2", txt("Song")) + b"TPE1" + struct.pack(">I", 5000) + b"\x00\x00" + b"\x03A"
    p.write_bytes(b"ID3\x03\x00\x00" + _syncsafe(len(data)) + data + mw.silent_mp3())
    before = p.read_bytes()
    with pytest.raises(cw.CoverWriteSkipped):
        cw.write_front_cover(p, NEW, snapshot_path=snap_path(tmp_path))
    assert p.read_bytes() == before


def test_an_extended_header_flag_on_a_tiny_tag_is_skipped_not_an_error(tmp_path) -> None:
    # R7-MEDIA2-4's struct.error: the flag says an extended header, the tag
    # holds two bytes.
    p = tmp_path / "a.mp3"
    p.write_bytes(b"ID3\x03\x00\x40" + _syncsafe(2) + b"\x00\x00" + mw.silent_mp3())
    before = p.read_bytes()
    with pytest.raises(cw.CoverWriteSkipped):
        cw.write_front_cover(p, NEW, snapshot_path=snap_path(tmp_path))
    assert p.read_bytes() == before


# ─── 2. A tag that reads cleanly keeps every frame ───────────────────────


@pytest.mark.parametrize("version", [3, 4])
def test_every_non_picture_frame_is_byte_identical_after_the_write(tmp_path, version) -> None:
    p = mp3(tmp_path / "a.mp3", rich_frames(version), version=version)
    before = non_picture(p)
    all_before = frames_of(p)
    res = cw.write_front_cover(p, NEW, snapshot_path=snap_path(tmp_path))
    assert res.had_art and cw.current_cover(p) == NEW
    assert non_picture(p) == before
    after = frames_of(p)
    # Every frame of the original but the replaced front cover, in order,
    # behind the new one; the back cover is kept.
    assert after[0][0] == "APIC" and after[1:] == [f for f in all_before if b"mine" not in f[2][:40]]
    from domovoi import media_tags

    f = media_tags.read(p)
    assert (f.tags.first("TIT2"), f.tags.first("TPE1"), f.tags.first("TALB")) == ("Song", "Artist", "Album")


def test_a_v24_tag_with_plain_sizes_that_walks_cleanly_is_written_intact(tmp_path) -> None:
    # 256- and 384-byte frames: as syncsafe, "00 00 01 00" reads 128 and
    # mis-steps; as plain integers the walk lands on every frame.
    lyrics = b"\x03eng\x00" + b"x" * 251
    note = b"\x03eng\x00" + b"y" * 379
    frames = [frame(b"TIT2", txt("Song"), version=4, plain=True),
              frame(b"USLT", lyrics, version=4, plain=True),
              frame(b"COMM", note, version=4, plain=True),
              frame(b"TPE1", txt("Artist"), version=4, plain=True)]
    assert len(lyrics) == 256 and len(note) == 384
    p = mp3(tmp_path / "a.mp3", frames, version=4)
    assert cw._walk_strict(p.read_bytes(), 7, 10, len(tag(frames, version=4))) is None
    before = non_picture(p)
    assert [f[0] for f in before] == ["TIT2", "USLT", "COMM", "TPE1"]
    cw.write_front_cover(p, NEW, snapshot_path=snap_path(tmp_path))
    assert non_picture(p) == before and cw.current_cover(p) == NEW


def test_a_v24_tag_that_reads_neither_way_is_skipped(tmp_path) -> None:
    good = frame(b"TIT2", txt("Song"), version=4)
    bad = b"TPE1" + b"\x00\x00\x00\x50" + b"\x00\x00" + b"\x03A"   # 80 bytes promised, 2 there
    data = good + bad + b"TALB" + b"\x00" * 6
    p = tmp_path / "a.mp3"
    p.write_bytes(b"ID3\x04\x00\x00" + _syncsafe(len(data)) + data + mw.silent_mp3())
    before = p.read_bytes()
    with pytest.raises(cw.CoverWriteSkipped):
        cw.write_front_cover(p, NEW, snapshot_path=snap_path(tmp_path))
    assert p.read_bytes() == before


def _swallow_tag(swallower: bytes) -> bytes:
    """The review's reproduction (2026-11-30): a syncsafe v2.4 tag with a
    frame of 128 bytes or more, an old "TCP\\0" id, the names after it and
    4 KB of padding. Read with plain sizes, the big frame's step lands in
    the padding, "cleanly", having swallowed every frame between."""
    return tag([frame(b"TIT2", txt("Song"), version=4), swallower,
                frame(b"TCP\x00", txt("1"), version=4), frame(b"TPE1", txt("Artist"), version=4),
                frame(b"TALB", txt("Album"), version=4), frame(b"TRCK", txt("3"), version=4)],
               version=4, padding=4096)


@pytest.mark.parametrize("swallower", [
    frame(b"USLT", b"\x03eng\x00" + b"la la la\n" * 166, version=4),       # 1.5 KB of lyrics
    frame(b"APIC", apic(b"\xff\xd8\xff" + b"\x11" * 200, 4), version=4),   # a small picture
], ids=["lyrics", "small-picture"])
def test_a_syncsafe_tag_the_plain_reading_would_swallow_is_skipped(tmp_path, swallower) -> None:
    data = _swallow_tag(swallower)
    end = len(data)
    assert cw._walk_strict(data, 8, 10, end) is not None          # plain sizes walk it "cleanly"
    assert len(cw._walk_strict(data, 8, 10, end)) == 2            # ... as two frames
    p = tmp_path / "a.mp3"
    p.write_bytes(data + mw.silent_mp3())
    before = p.read_bytes()
    with pytest.raises(cw.CoverWriteSkipped, match="tag is damaged"):
        cw.write_front_cover(p, NEW, snapshot_path=snap_path(tmp_path))
    assert p.read_bytes() == before


def test_the_reader_does_not_take_the_swallowing_reading(tmp_path) -> None:
    from domovoi import media_tags

    p = tmp_path / "a.mp3"
    p.write_bytes(_swallow_tag(frame(b"USLT", b"\x03eng\x00" + b"la la la\n" * 166, version=4))
                  + mw.silent_mp3())
    f = media_tags.read(p)
    assert (f.tags.first("TIT2"), f.tags.first("TPE1"), f.tags.first("TALB")) == ("Song", "Artist", "Album")


@pytest.mark.parametrize("size", [256, 383, 512, 639])
def test_the_reader_reads_an_itunes_tag_without_a_high_bit_size(tmp_path, size) -> None:
    # Plain sizes, one frame of 256-383 or 512-639 bytes, no size byte with
    # its high bit set: the syncsafe walk stops inside that frame, the
    # plain one walks the tag, and the reader takes it (the writer skips it).
    from domovoi import media_tags

    lyrics = b"\x03eng\x00" + b"x" * (size - 5)
    assert len(lyrics) == size and not any(b & 0x80 for b in struct.pack(">I", size))
    frames = [frame(b"TIT2", txt("Song"), version=4, plain=True),
              frame(b"USLT", lyrics, version=4, plain=True),
              frame(b"TPE1", txt("Artist"), version=4, plain=True),
              frame(b"TALB", txt("Album"), version=4, plain=True)]
    p = mp3(tmp_path / "a.mp3", frames, version=4)
    f = media_tags.read(p)
    assert (f.tags.first("TIT2"), f.tags.first("TPE1"), f.tags.first("TALB")) == ("Song", "Artist", "Album")
    before = p.read_bytes()
    with pytest.raises(cw.CoverWriteSkipped, match="tag is damaged"):
        cw.write_front_cover(p, NEW, snapshot_path=snap_path(tmp_path))
    assert p.read_bytes() == before


def test_plain_sizes_without_proof_are_skipped(tmp_path) -> None:
    # 256 and 300 bytes as plain integers: no size byte has its high bit
    # set, so nothing proves the sizes aren't syncsafe.
    frames = [frame(b"TIT2", txt("Song"), version=4, plain=True),
              frame(b"USLT", b"\x03eng\x00" + b"x" * 251, version=4, plain=True),
              frame(b"COMM", b"\x03eng\x00" + b"y" * 295, version=4, plain=True),
              frame(b"TPE1", txt("Artist"), version=4, plain=True)]
    p = mp3(tmp_path / "a.mp3", frames, version=4)
    before = p.read_bytes()
    with pytest.raises(cw.CoverWriteSkipped, match="tag is damaged"):
        cw.write_front_cover(p, NEW, snapshot_path=snap_path(tmp_path))
    assert p.read_bytes() == before


def test_a_plain_tag_with_chapters_is_skipped(tmp_path) -> None:
    # Plain sizes with proof (a 200-byte frame: 00 00 00 C8) would be
    # rewritten as syncsafe, but a chapter's inner frames keep their plain
    # sizes, so a reader would read them wrongly: skipped instead.
    inner = frame(b"TIT2", txt("Chapter one " + "c" * 190), version=4, plain=True)
    chap = b"ch1\x00" + struct.pack(">IIII", 0, 1000, 0xFFFFFFFF, 0xFFFFFFFF) + inner
    frames = [frame(b"TIT2", txt("Song " + "s" * 195), version=4, plain=True),
              frame(b"CHAP", chap, version=4, plain=True),
              frame(b"TPE1", txt("Artist"), version=4, plain=True)]
    p = mp3(tmp_path / "a.mp3", frames, version=4)
    data = p.read_bytes()
    end = 10 + cw._syncsafe(data[6:10])
    plain = cw._walk_strict(data, 8, 10, end)
    assert plain is not None and cw._high_bit_size(data, 10, plain)
    with pytest.raises(cw.CoverWriteSkipped, match="tag is damaged"):
        cw.write_front_cover(p, NEW, snapshot_path=snap_path(tmp_path))
    assert p.read_bytes() == data
    # Without the chapter the same tag is written.
    q = mp3(tmp_path / "b.mp3", [frames[0], frames[2]], version=4)
    cw.write_front_cover(q, NEW, snapshot_path=snap_path(tmp_path, "8-0123456789abcdef.json"))
    assert cw.current_cover(q) == NEW


def test_names_that_read_differently_after_the_write_refuse_it(tmp_path, monkeypatch) -> None:
    p = mp3(tmp_path / "a.mp3", rich_frames(3))
    before = p.read_bytes()
    real = cw._names
    calls = []

    def second_differs(f):
        calls.append(f)
        got = real(f)
        return got if len(calls) == 1 else (got[0], None, got[2])   # the copy "lost" its artist

    monkeypatch.setattr(cw, "_names", second_differs)
    with pytest.raises(cw.CoverWriteSkipped, match="names read differently"):
        cw.write_front_cover(p, NEW, snapshot_path=snap_path(tmp_path))
    assert p.read_bytes() == before


def test_names_that_differ_in_place_put_the_original_back(tmp_path, monkeypatch) -> None:
    p = mp3(tmp_path / "a.mp3", rich_frames(3))
    before = p.read_bytes()
    real = cw._names
    calls = []

    def fourth_differs(f):          # before, copy | before, in place
        calls.append(f)
        got = real(f)
        return got if len(calls) < 4 else ("other", got[1], got[2])

    monkeypatch.setattr(cw, "_names", fourth_differs)
    with pytest.raises(cw.CoverWriteSkipped, match="original tag was put back"):
        cw.write_front_cover(p, NEW, snapshot_path=snap_path(tmp_path))
    assert p.read_bytes() == before


def test_a_check_in_place_that_cannot_read_still_counts_the_write(tmp_path, monkeypatch) -> None:
    from domovoi.workers import library_cover_art as w

    monkeypatch.setattr(settings, "cover_art_dir", str(tmp_path / "cover_art"))
    monkeypatch.setattr(settings, "library_cover_art_mode", "replace")
    p = mp3(tmp_path / "music" / "a.mp3", rich_frames(3))
    real = cw._check_frames
    calls = []

    def second_cannot_read(target, kind, frames):
        calls.append(target)
        if len(calls) == 2:
            raise PermissionError(13, "the file is locked")
        return real(target, kind, frames)

    monkeypatch.setattr(cw, "_check_frames", second_cannot_read)
    out = w.apply_cover(1, str(p), NEW, "image/jpeg")
    assert out["state"] == "written" and cw.current_cover(p) == NEW


def test_a_plain_tag_syncsafe_would_cut_short_is_skipped(tmp_path) -> None:
    # The last frame (PRIV, 332 bytes as a plain integer) ends in 128+
    # zero bytes: read as syncsafe it is 204 bytes and the rest looks like
    # padding. Both readings walk the tag, differently: skipped.
    priv = b"owner\x00" + b"\x01" * 198 + b"\x00" * 128
    assert len(priv) == 332
    frames = [frame(b"TIT2", txt("Song"), version=4, plain=True),
              frame(b"PRIV", priv, version=4, plain=True)]
    data = tag(frames, version=4, padding=0)
    assert cw._walk_strict(data, 7, 10, len(data)) is not None
    assert cw._walk_strict(data, 8, 10, len(data)) is not None
    p = tmp_path / "a.mp3"
    p.write_bytes(data + mw.silent_mp3())
    before = p.read_bytes()
    with pytest.raises(cw.CoverWriteSkipped, match="tag is damaged"):
        cw.write_front_cover(p, NEW, snapshot_path=snap_path(tmp_path))
    assert p.read_bytes() == before


def test_a_tag_size_with_a_high_bit_is_skipped(tmp_path) -> None:
    p = tmp_path / "a.mp3"
    data = frame(b"TIT2", txt("Song")) + b"\x00" * 16
    p.write_bytes(b"ID3\x03\x00\x00" + bytes((0, 0, 0x80, len(data))) + data + mw.silent_mp3())
    before = p.read_bytes()
    with pytest.raises(cw.CoverWriteSkipped, match="tag is damaged"):
        cw.write_front_cover(p, NEW, snapshot_path=snap_path(tmp_path))
    assert p.read_bytes() == before


@pytest.mark.parametrize("cover", [jpeg(), jpeg(1200, 1200, "white")], ids=["2kb", "solid-1200"])
def test_domovois_own_v24_tag_reads_one_way_only(tmp_path, cover) -> None:
    # A small cover's plain reading could land in Domovoi's padding: the
    # padding is chosen so it doesn't.
    p = mp3(tmp_path / "a.mp3", [frame(b"TIT2", txt("Song"), version=4),
                                 frame(b"TPE1", txt("Artist"), version=4)], version=4)
    cw.write_front_cover(p, cover, snapshot_path=snap_path(tmp_path))
    data = p.read_bytes()
    end = 10 + cw._syncsafe(data[6:10])
    safe = cw._walk_strict(data, 7, 10, end)
    plain = cw._walk_strict(data, 8, 10, end)
    assert safe is not None and (plain is None or cw._keys(plain) == cw._keys(safe))


# ─── 3. The read-back ────────────────────────────────────────────────────


def test_a_copy_missing_a_frame_never_replaces_the_file(tmp_path, monkeypatch) -> None:
    p = mp3(tmp_path / "a.mp3", rich_frames(3))
    before = p.read_bytes()
    real = cw._head_bytes

    def drop_last(parsed, frames):        # what the old walk did to the tag
        return real(parsed, frames[:-1])

    monkeypatch.setattr(cw, "_head_bytes", drop_last)
    with pytest.raises(cw.CoverWriteSkipped, match="didn't keep the file's tags"):
        cw.write_front_cover(p, NEW, snapshot_path=snap_path(tmp_path))
    assert p.read_bytes() == before


def test_a_refused_read_back_in_place_puts_the_original_back(tmp_path, monkeypatch) -> None:
    p = mp3(tmp_path / "a.mp3", rich_frames(3))
    before = p.read_bytes()
    real = cw._check_frames
    calls = []

    def second_fails(target, kind, frames):
        calls.append(target)
        if len(calls) == 2:               # the check of the file in place
            raise cw.CoverWriteSkipped("the written copy didn't keep the file's tags")
        return real(target, kind, frames)

    monkeypatch.setattr(cw, "_check_frames", second_fails)
    with pytest.raises(cw.CoverWriteSkipped, match="original tag was put back"):
        cw.write_front_cover(p, NEW, snapshot_path=snap_path(tmp_path))
    assert calls[1] == p and p.read_bytes() == before


# ─── 4. Undo puts the whole original tag back ────────────────────────────


@pytest.mark.parametrize("version", [3, 4])
def test_a_full_tag_undo_restores_every_frame(tmp_path, version) -> None:
    p = mp3(tmp_path / "a.mp3", rich_frames(version), version=version)
    before = p.read_bytes()
    snap = snap_path(tmp_path)
    cw.write_front_cover(p, NEW, snapshot_path=snap)
    assert cw.tag_snapshot_path(snap).read_bytes() == before[:len(before) - len(mw.silent_mp3())]
    cw.write_front_cover(p, jpeg(340, 340, colour="yellow"), snapshot_path=snap)    # a later write keeps it
    assert cw.original_tag(snap) is not None
    cw.undo(p, snap)
    assert p.read_bytes() == before                       # every frame, padding and all
    assert json.loads(snap.read_text())["undone"] is True


def test_a_bare_mp3_undo_gives_back_the_same_bytes(tmp_path) -> None:
    p = tmp_path / "b.mp3"
    p.write_bytes(mw.silent_mp3(30))
    before = p.read_bytes()
    snap = snap_path(tmp_path)
    assert cw.write_front_cover(p, NEW, snapshot_path=snap).created_tag
    cw.undo(p, snap)
    assert p.read_bytes() == before


def test_undo_after_someone_edited_the_tag_keeps_their_edit(tmp_path) -> None:
    p = mp3(tmp_path / "a.mp3", rich_frames(3))
    snap = snap_path(tmp_path)
    cw.write_front_cover(p, NEW, snapshot_path=snap)
    # A tagger adds a frame after Domovoi's write.
    parsed = cw._parse(p, "id3")
    edited = [*parsed.frames, cw._Frame("TCOM", 0, txt("Composer"))]
    audio = p.read_bytes()[parsed.head_len:]
    p.write_bytes(cw._id3_bytes(parsed, edited) + audio)
    cw.undo(p, snap)
    ids = [f[0] for f in frames_of(p)]
    assert "TCOM" in ids                                   # the edit stays
    assert cw.current_cover(p) == OLD                      # the pictures are back
    assert non_picture(p)[-1] == ("TCOM", 0, txt("Composer"))


def test_an_old_snapshot_without_the_tag_still_undoes_the_pictures(tmp_path) -> None:
    p = mp3(tmp_path / "a.mp3", rich_frames(3))
    snap = snap_path(tmp_path)
    cw.write_front_cover(p, NEW, snapshot_path=snap)
    data = json.loads(snap.read_text())       # as a 1.3.0 write left it
    for k in ("original_tag_sha256", "written_tag_sha256"):
        data.pop(k)
    snap.write_text(json.dumps(data))
    cw.tag_snapshot_path(snap).unlink()
    cw.undo(p, snap)
    assert cw.current_cover(p) == OLD


def test_a_write_after_an_undo_starts_a_fresh_snapshot(tmp_path) -> None:
    p = mp3(tmp_path / "a.mp3", rich_frames(3))
    before = p.read_bytes()
    snap = snap_path(tmp_path)
    cw.write_front_cover(p, NEW, snapshot_path=snap)
    cw.undo(p, snap)
    cw.write_front_cover(p, NEW, snapshot_path=snap)
    assert "undone" not in json.loads(snap.read_text())
    cw.undo(p, snap)
    assert p.read_bytes() == before


# ─── 5. A fetched cover is decoded first ─────────────────────────────────


def test_a_real_cover_passes_the_image_check() -> None:
    assert cw.check_cover_image(jpeg()) == "image/jpeg"
    assert cw.check_cover_image(png()) == "image/png"


@pytest.mark.parametrize("bad", [
    b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"n" * 500,      # a JPEG marker and nothing behind it
    b"\x89PNG\r\n\x1a\n" + b"p" * 200,
    b"GIF89a" + b"\x00" * 100,
    jpeg()[:600],                                          # cut short
    jpeg(40, 40),                                          # too small to be a cover
    jpeg(5000, 120),                                       # a side past the limit
], ids=["marker-only", "png-signature-only", "gif", "cut-short", "too-small", "too-wide"])
def test_a_bad_image_is_refused(bad) -> None:
    with pytest.raises(cw.CoverWriteSkipped):
        cw.check_cover_image(bad)


def test_an_oversized_image_is_refused(monkeypatch) -> None:
    monkeypatch.setattr(cw, "MAX_IMAGE_BYTES", 1000)
    with pytest.raises(cw.CoverWriteSkipped, match="too large"):
        cw.check_cover_image(jpeg())


@pytest.mark.asyncio
async def test_the_worker_skips_an_answer_that_does_not_decode(monkeypatch) -> None:
    from domovoi import egress, net_safety
    from domovoi.workers import library_cover_art as w

    answers = iter([
        ("raise", None),
        (200, b"\xff\xd8\xff" + b"\x00" * 5000),            # a marker, then junk
        (200, jpeg()),
    ])

    class R:
        def __init__(self, code, content):
            self.status_code, self.content = code, content

    async def fetch(url, **kw):
        code, content = next(answers)
        if code == "raise":
            raise net_safety.ResponseTooLarge(url, kw["max_bytes"])
        return R(code, content)

    monkeypatch.setattr(settings, "library_cover_art_enabled", True)
    monkeypatch.setattr(w, "_probe_online", lambda: True)
    monkeypatch.setattr(w, "REQUEST_INTERVAL_SEC", 0)
    monkeypatch.setattr("domovoi.net_safety.fetch_bytes", fetch)
    with egress.override_policy("always"):
        got = await w.fetch_front(REL, "22222222-2222-2222-2222-222222222222")
    assert got is not None and got[1] == "image/jpeg" and got[2] == "release-group"
    assert w.MAX_IMAGE_BYTES == 2 * 1024 * 1024


# ─── 6. An exception never stalls the queue ──────────────────────────────


def test_apply_cover_records_an_unplanned_error(tmp_path, monkeypatch) -> None:
    from domovoi.workers import library_cover_art as w

    monkeypatch.setattr(settings, "cover_art_dir", str(tmp_path / "cover_art"))
    monkeypatch.setattr(settings, "library_cover_art_mode", "replace")
    p = mp3(tmp_path / "music" / "a.mp3", [frame(b"TIT2", txt("Song"))])

    def boom(*a, **k):
        raise struct.error("unpack requires a buffer of 4 bytes")

    monkeypatch.setattr(cw, "write_front_cover", boom)
    out = w.apply_cover(1, str(p), NEW, "image/jpeg")
    assert out["state"] == "skipped" and out["note"].startswith(w.FAILED_NOTE)


async def _run(sql: str, params: dict | None = None):
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        res = await s.execute(text(sql), params or {})
        try:
            rows = res.all()
        except Exception:  # noqa: BLE001 — not a SELECT
            rows = None
        await s.commit()
        return rows


def run(sql: str, params: dict | None = None):
    return asyncio.run(_run(sql, params))


@requires_db
async def test_a_write_that_raises_does_not_stall_the_queue(db_session, tmp_path, monkeypatch) -> None:
    from domovoi import egress
    from domovoi.workers import library_cover_art as w

    music = tmp_path / "music"
    bad = mp3(music / "a.mp3", [frame(b"TIT2", txt("A"))])
    good = mp3(music / "b.mp3", [frame(b"TIT2", txt("B"))])
    await db_session.execute(text(
        "INSERT INTO library_tracks (file_path, title, musicbrainz_recording_id, musicbrainz_release_id, "
        "enrich_outcome) VALUES (:a, 'A', :m, :r, 'matched'), (:b, 'B', :m, :r, 'matched')"),
        {"a": str(bad), "b": str(good), "m": MBID, "r": REL})
    await db_session.commit()
    monkeypatch.setattr(settings, "library_cover_art_enabled", True)
    monkeypatch.setattr(settings, "cover_art_dir", str(tmp_path / "cover_art"))
    monkeypatch.setattr(w, "_probe_online", lambda: True)
    asked: list[str] = []

    async def fetch(release, group):
        asked.append(release)
        return NEW, "image/jpeg", "release", release

    monkeypatch.setattr(w, "fetch_front", fetch)
    real = w.apply_cover

    def apply(track_id, file_path, image, mime):
        if file_path == str(bad):
            raise ValueError("a tag the reader chokes on")
        return real(track_id, file_path, image, mime)

    monkeypatch.setattr(w, "apply_cover", apply)

    async def no_rooms(*a, **k):
        return None

    monkeypatch.setattr("domovoi.mpd_library_sync.update_rooms_for", no_rooms)
    worker = w.LibraryCoverArt()
    with egress.override_policy("always"):
        got = await worker.tick()
        assert got["skipped"] == 1 and got["written"] == 1
        await worker.tick()                                  # the end of the queue
        assert (await worker.tick())["asked"] == 0           # not asked again on the next tick
    assert len(asked) == 2
    rows = dict((await db_session.execute(text(
        "SELECT t.title, c.state || ':' || coalesce(c.note, '') FROM library_cover_art c "
        "JOIN library_tracks t ON t.id = c.track_id"))).all())
    assert rows["A"].startswith(f"skipped:{w.FAILED_NOTE}") and rows["B"].startswith("written")
    assert cw.current_cover(good) == NEW and cw.current_cover(bad) is None
    # After the back-off it is asked once more.
    await db_session.execute(text(
        "UPDATE library_cover_art SET checked_at = now() - interval '8 days' "
        "WHERE note LIKE 'the write failed%'"))
    await db_session.commit()
    with egress.override_policy("always"):
        assert (await worker.tick())["asked"] == 1


# ─── 7. The read-only check ──────────────────────────────────────────────


def _path_hash(file_path: str) -> str:
    return hashlib.sha256(file_path.encode("utf-8")).hexdigest()[:16]


@requires_db
async def test_the_check_lists_a_file_whose_title_was_stripped(db_session, tmp_path, monkeypatch) -> None:
    from domovoi import cover_art_check

    monkeypatch.setattr(settings, "cover_art_dir", str(tmp_path / "cover_art"))
    music = tmp_path / "music"
    # What the old writer left: its cover, and only the frames before the
    # id it stopped at.
    stripped = mp3(music / "Artist" / "Album" / "01.mp3",
                   [frame(b"APIC", apic(NEW)), frame(b"TPE1", txt("Artist"))])
    intact = mp3(music / "Artist" / "Album" / "02.mp3",
                 [frame(b"APIC", apic(NEW)), frame(b"TIT2", txt("Two")), frame(b"TPE1", txt("Artist")),
                  frame(b"TALB", txt("Album")), frame(b"TDRC", txt("1999")), frame(b"TCON", txt("Rock"))])
    by_snapshot = mp3(music / "Other" / "03.mp3", [frame(b"APIC", apic(NEW))])
    untouched = mp3(music / "Other" / "04.mp3", [frame(b"TPE1", txt("X"))])
    no_year = mp3(music / "Other" / "05.mp3", [frame(b"APIC", apic(NEW)), frame(b"TIT2", txt("Five")),
                                               frame(b"TPE1", txt("Artist"))])
    ids = []
    for p, title, album, year, ysrc in (
            (stripped, "One", "Album", None, None), (intact, "Two", "Album", 1999, "tag"),
            (by_snapshot, "Three", None, None, None), (untouched, "Four", None, None, None),
            (no_year, "Five", None, 2001, "tag")):
        ids.append(int((await db_session.execute(text(
            "INSERT INTO library_tracks (file_path, title, artist, album, year, year_source) "
            "VALUES (:p, :t, 'Artist', :al, :y, :ys) RETURNING id"),
            {"p": str(p), "t": title, "al": album, "y": year, "ys": ysrc})).scalar()))
    # A year song recognition found (not the file's) is never expected in the tag.
    await db_session.execute(text(
        "UPDATE library_tracks SET year = 1980, year_source = 'musicbrainz' WHERE id = :i"), {"i": ids[0]})
    originals = tmp_path / "cover_art" / "originals"
    originals.mkdir(parents=True)
    snap1 = originals / f"{ids[0]}-{_path_hash(str(stripped))}.json"
    snap1.write_text(json.dumps({"format": "id3", "frames": []}))
    (originals / f"{ids[2]}-{_path_hash(str(by_snapshot))}.json").write_text("{}")
    await db_session.execute(text(
        "INSERT INTO library_cover_art (track_id, state, snapshot_path, written_at) VALUES "
        "(:a, 'written', :s, now()), (:b, 'written', NULL, now()), (:e, 'written', NULL, now())"),
        {"a": ids[0], "s": str(snap1), "b": ids[1], "e": ids[4]})
    await db_session.commit()
    before = {p: p.read_bytes() for p in (stripped, intact, by_snapshot, untouched, no_year)}

    rows = await cover_art_check.load_rows(db_session)
    assert sorted(r.track_id for r in rows) == sorted([ids[0], ids[1], ids[2], ids[4]])
    doc = cover_art_check.check(rows, music_root=music.resolve())
    assert doc["checked"] == 4 and doc["suspects"] == 3
    got = {it["path"]: it for it in doc["items"]}
    one = got["Artist/Album/01.mp3"]
    assert one["missing"] == ["title", "album"] and one["library"] == {"title": "One", "album": "Album"}
    assert one["picture_snapshot"] is True and one["original_tag"] is False and one["lost_frames"] == []
    three = got["Other/03.mp3"]
    assert three["missing"] == ["title", "artist"]           # the library has no album for it
    assert got["Other/05.mp3"]["missing"] == ["year"]          # read from the tag once, gone now
    assert {f["folder"]: f["count"] for f in doc["folders"]} == {"Other": 2, "Artist/Album": 1}
    # It changed nothing.
    assert {p: p.read_bytes() for p in before} == before


def test_the_check_finds_frames_lost_since_a_kept_original_tag(tmp_path, monkeypatch) -> None:
    from domovoi import cover_art_check

    p = mp3(tmp_path / "music" / "a.mp3", rich_frames(3))
    snap = snap_path(tmp_path)
    cw.write_front_cover(p, NEW, snapshot_path=snap)
    row = cover_art_check.Row(1, str(p), "Song", "Artist", "Album", "written", str(snap))
    assert cover_art_check.check([row])["suspects"] == 0
    # Something else later drops the lyrics and the ReplayGain frame.
    parsed = cw._parse(p, "id3")
    kept = [f for f in parsed.frames if f.fid not in ("USLT", "TXXX")]
    audio = p.read_bytes()[parsed.head_len:]
    p.write_bytes(cw._id3_bytes(parsed, kept) + audio)
    doc = cover_art_check.check([row])
    assert doc["suspects"] == 1
    it = doc["items"][0]
    assert it["missing"] == [] and sorted(it["lost_frames"]) == ["TXXX", "USLT"]
    assert it["original_tag"] is True


def _client():
    from fastapi.testclient import TestClient

    from web.backend.main import app

    return TestClient(app, headers={"X-Requested-With": "domovoi-tests"})


@requires_db
def test_the_dashboard_check_runs_as_one_background_job(tmp_path, monkeypatch) -> None:
    import time

    from domovoi import admin_auth
    from web.backend.api import library_tools
    from web.backend.main import app

    monkeypatch.setattr(settings, "music_dir", str(tmp_path / "music"))
    monkeypatch.setattr(settings, "cover_art_dir", str(tmp_path / "cover_art"))
    monkeypatch.setattr(library_tools, "_check_job", library_tools._CheckJob())
    run("TRUNCATE library_tracks RESTART IDENTITY CASCADE")
    p = mp3(tmp_path / "music" / "A" / "a.mp3", [frame(b"APIC", apic(NEW)), frame(b"TALB", txt("Al"))])
    t = int(run("INSERT INTO library_tracks (file_path, title, artist, album) "
                "VALUES (:p, 'Song', 'Band', 'Al') RETURNING id", {"p": str(p)})[0][0])
    run("INSERT INTO library_cover_art (track_id, state, written_at) VALUES (:t, 'written', now())", {"t": t})
    gate = __import__("threading").Event()
    real = library_tools.cover_art_check.check

    def slow_check(rows, **kw):
        gate.wait(10)
        return real(rows, **kw)

    monkeypatch.setattr(library_tools.cover_art_check, "check", slow_check)
    app.dependency_overrides[admin_auth.require_admin_read] = lambda: None
    app.dependency_overrides[admin_auth.require_admin_mutation] = lambda: None
    try:
        with _client() as c:
            assert c.get("/api/music/library-tools/cover-art/check").json()["state"] == "idle"
            first = c.post("/api/music/library-tools/cover-art/check").json()
            assert first["state"] == "running"
            second = c.post("/api/music/library-tools/cover-art/check").json()
            assert second["state"] == "running" and second["started_at"] == first["started_at"]
            gate.set()
            for _ in range(100):
                d = c.get("/api/music/library-tools/cover-art/check").json()
                if d["state"] != "running":
                    break
                time.sleep(0.05)
    finally:
        gate.set()
        app.dependency_overrides.pop(admin_auth.require_admin_read, None)
        app.dependency_overrides.pop(admin_auth.require_admin_mutation, None)
    assert d["state"] == "done" and d["done"] == d["total"] == 1
    r = d["result"]
    assert r["suspects"] == 1 and r["items"][0]["path"] == "A/a.mp3"
    assert r["items"][0]["missing"] == ["title", "artist"]
    assert r["items"][0]["library"] == {"title": "Song", "artist": "Band"}


def test_the_check_routes_are_admin_only() -> None:
    from web.backend.api import library_tools
    from domovoi.admin_auth import require_admin_mutation, require_admin_read

    routes = {next(iter(r.methods)): r for r in library_tools.router.routes
              if r.path.endswith("/cover-art/check")}
    assert set(routes) == {"GET", "POST"}
    assert any(d.call is require_admin_read for d in routes["GET"].dependant.dependencies)
    assert any(d.call is require_admin_mutation for d in routes["POST"].dependant.dependencies)


def test_the_cli_prints_the_suspects(monkeypatch, capsys) -> None:
    from domovoi import cover_art_check

    doc = {"checked": 2, "suspects": 1, "missing_files": 0, "unreadable": 0,
           "folders": [{"folder": "A", "count": 1}], "truncated": False,
           "items": [{"track_id": 1, "path": "/home/alex/Music/A/a.mp3", "folder": "A",
                      "missing": ["title"], "lost_frames": ["USLT"], "problem": None,
                      "library": {"title": "Song"},
                      "state": "written", "picture_snapshot": True, "original_tag": False}]}

    async def fake(**kw):
        return doc

    monkeypatch.setattr(cover_art_check, "run_check", fake)
    assert cover_art_check._main([]) == 0
    out = capsys.readouterr().out
    assert "1 show a loss" in out and "/home/alex/Music/A/a.mp3" in out and "'Song'" in out
    assert "picture snapshot only" in out and "USLT" in out and "can't be detected" in out
    assert cover_art_check._main(["--json"]) == 0
    assert json.loads(capsys.readouterr().out)["suspects"] == 1


# ─── 8. Housekeeping ─────────────────────────────────────────────────────


def test_a_stale_copy_beside_a_file_is_swept_by_the_next_write(tmp_path) -> None:
    import os
    import time

    p = mp3(tmp_path / "a.mp3", [frame(b"TIT2", txt("Song"))])
    old = tmp_path / ".a.mp3.x1y2.domovoi-tmp"
    fresh = tmp_path / ".b.mp3.z3.domovoi-tmp"
    other = tmp_path / "keep.domovoi-tmp"          # not one of Domovoi's names
    for f in (old, fresh, other):
        f.write_bytes(b"partial")
    day_ago = time.time() - 2 * 24 * 3600
    os.utime(old, (day_ago, day_ago))
    os.utime(other, (day_ago, day_ago))
    cw.write_front_cover(p, NEW, snapshot_path=snap_path(tmp_path))
    assert not old.exists() and fresh.exists() and other.exists()


def test_the_picture_is_recorded_as_written_only_after_the_write(tmp_path, monkeypatch) -> None:
    p = mp3(tmp_path / "a.mp3", [frame(b"TIT2", txt("Song"))])
    snap = snap_path(tmp_path)

    def refuse(*a, **k):
        raise cw.CoverWriteSkipped("the written copy's audio differs; the file was left as it was")

    monkeypatch.setattr(cw, "_replace_head", refuse)
    with pytest.raises(cw.CoverWriteSkipped):
        cw.write_front_cover(p, NEW, snapshot_path=snap)
    data = json.loads(snap.read_text())
    assert "written_sha256" not in data and data["pending_sha256"] == hashlib.sha256(NEW).hexdigest()
    monkeypatch.undo()
    cw.write_front_cover(p, NEW, snapshot_path=snap)
    data = json.loads(snap.read_text())
    assert data["written_sha256"] == hashlib.sha256(NEW).hexdigest() and "pending_sha256" not in data
