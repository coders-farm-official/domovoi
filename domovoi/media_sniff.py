"""Is this audio (or video)? Decided by the first bytes, for whatever a
room's player is handed from outside (round 7, R7-MEDIA-1).

A room's player (MPD) picks its decoder by type, and its ffmpeg decoder
then probes the bytes: a body that reads as an HLS playlist, a DASH or IMF
manifest, an SDP description or an ffconcat script makes libavformat open
the URLs written in it, from the player's container, with no protocol
whitelist. So the relay and the podcast downloader pass on only bodies
that start like a media container or an audio stream, and refuse any body
whose probe window carries a manifest or playlist marker, whatever type it
was served as.

Two checks, both in front of the player, so they hold whatever its decoder
would do:

* an **allowlist** of starts (:func:`classify`): ID3 (and what follows the
  tags), an MPEG audio or ADTS sync word (at the start, or found in the
  first :data:`SYNC_SEARCH` bytes with the next frame where its header
  says), ``OggS``, ``fLaC``, ``RIFF``/``RF64`` WAVE, an MP4/QuickTime box,
  EBML, AIFF, CAF, ASF and a few more; for a video file also MPEG-TS,
  MPEG-PS, FLV and AVI;
* a **marker scan** (:func:`manifest_marker`) of the probe window, as
  libavformat's probes read it: the DASH, IMF and SDP probes search the
  buffer up to its first NUL byte, the HLS and ffconcat probes its start.
  The first NUL-free run (from the start and from after the ID3 tags) is
  searched for every manifest, playlist, XML and HTML marker; every other
  run of the window for the long ones, which random audio bytes don't
  spell.
"""

from __future__ import annotations

#: The bytes past any leading ID3 tags that are looked at: MPD's ffmpeg
#: decoder probes 16 KiB, libavformat skips ID3 tags that fit in it.
PROBE_WINDOW = 16 * 1024
#: The most read before deciding. libavformat never probes past 1 MiB
#: (``PROBE_BUF_MAX``), so ID3 tags longer than that hide nothing it would
#: read as a manifest.
MAX_HEAD = 1024 * 1024 + PROBE_WINDOW
#: How far into the body an MPEG or ADTS frame may first appear (a stream
#: joined mid-frame, a file with junk before its first frame).
SYNC_SEARCH = 8 * 1024
_MAX_ID3_TAGS = 8

# Looked for in the first NUL-free run (where the DASH, IMF and SDP probes
# look, and where an HLS playlist or ffconcat script must start).
_FIRST_RUN_MARKERS = (
    b"#extm3u", b"#ext-x-", b"#extinf", b"[playlist]", b"ffconcat",
    b"<?xml", b"<!doctype", b"<html", b"<head", b"<body", b"<mpd",
    b"<smil", b"<asx", b"<playlist", b"<compositionplaylist", b"<rss",
    b"<feed", b"<svg", b"c=in ip", b"dash:profile", b"3gpp:pss:profile:dash1", b"<script",
)
# Looked for in every NUL-free run of the window: long enough that random
# audio bytes don't spell them.
_ANY_RUN_MARKERS = (
    b"#extm3u", b"#ext-x-", b"[playlist]", b"ffconcat version", b"<?xml",
    b"<!doctype", b"<compositionplaylist", b"c=in ip",
    # Every profile string libavformat's DASH probe accepts (dashdec.c):
    # "dash:profile" covers the isoff-* ones; the 3GPP one doesn't contain it.
    b"dash:profile", b"3gpp:pss:profile:dash1", b"urn:mpeg:dash:schema:mpd",
)

_V1_BITRATES = {
    3: (0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),   # layer I
    2: (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),      # layer II
    1: (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),       # layer III
}
_V2_BITRATES = {
    3: (0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    2: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
    1: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}
_SAMPLE_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def deinterleave_icy(data: bytes, metaint: int) -> bytes:
    """The audio of a stream sent with ICY title blocks every ``metaint``
    bytes, as the player's input strips them before its decoder probes."""
    if metaint <= 0:
        return data
    out = bytearray()
    pos = 0
    n = len(data)
    while pos < n:
        out += data[pos:pos + metaint]
        pos += metaint
        if pos >= n:
            break
        pos += 1 + data[pos] * 16
    return bytes(out)


def _id3_bounds(data: bytes) -> list[int] | None:
    """Where each leading ID3v2 tag ends, after a 0 for the start:
    ``[0]`` for none, ``[0, end1, end2]`` for two. None when a tag's header
    is cut off or broken (read more, or refuse), or when there are more
    than :data:`_MAX_ID3_TAGS` (refused: nothing real stacks that many)."""
    bounds = [0]
    pos = 0
    for _ in range(_MAX_ID3_TAGS + 1):
        head = data[pos:pos + 10]
        if len(head) < 3 or head[:3] != b"ID3":
            return bounds
        if len(bounds) > _MAX_ID3_TAGS:
            return None
        if len(head) < 10:
            return None
        size_bytes = head[6:10]
        if any(b & 0x80 for b in size_bytes) or head[3] == 0xFF or head[4] == 0xFF:
            return None
        size = 0
        for b in size_bytes:
            size = (size << 7) | b
        pos += 10 + size + (10 if head[5] & 0x10 else 0)
        bounds.append(pos)
    return None


def _id3_end(data: bytes) -> int | None:
    """Where the leading ID3v2 tags end (0 for none); None as for
    :func:`_id3_bounds`."""
    bounds = _id3_bounds(data)
    return bounds[-1] if bounds is not None else None


def wanted_bytes(data: bytes) -> int:
    """How many bytes :func:`classify` wants before it decides (capped at
    :data:`MAX_HEAD`): the ID3 tags plus :data:`PROBE_WINDOW`."""
    end = _id3_end(data)
    if end is None:
        end = len(data) + 10
    return min(MAX_HEAD, end + PROBE_WINDOW)


def _texty(start: bytes) -> bool:
    """Whether a run's start is printable text (a manifest or a web page),
    not audio bytes that happen to begin with ``<`` or ``#`` (a stream
    joined mid-frame does, one time in a hundred)."""
    return len(start) >= 2 and all(32 <= b < 127 or b in (9, 10, 13) for b in start)


def _runs(window: bytes) -> list[bytes]:
    return window.lower().split(b"\x00")


def manifest_marker(data: bytes) -> bytes | None:
    """The playlist or manifest marker found in ``data``'s probe window, or
    None (module docstring)."""
    bounds = _id3_bounds(data)
    end = bounds[-1] if bounds is not None else None
    # From EVERY tag boundary: libavformat skips only the first tag before
    # it probes, so a probe can start at a later tag's header, and a header
    # with no NUL byte runs straight into that tag's body.
    starts = sorted({min(b, len(data)) for b in (bounds or [0])})
    for s in starts:
        first = data[s:s + MAX_HEAD].split(b"\x00", 1)[0].lower()
        bare = first.lstrip(b"\xef\xbb\xbf \t\r\n")
        if bare[:1] in (b"<", b"#") and not bare.startswith(b"#!amr") and _texty(bare[:32]):
            return bare[:1]
        for m in _FIRST_RUN_MARKERS:
            if m in first:
                return m
    # The rest of the window from where the tags end: words inside ID3
    # frames (a comment, lyrics) are the tag's, never probed as a format.
    window_end = min(len(data), (end or 0) + PROBE_WINDOW, MAX_HEAD)
    for run in _runs(data[(end or 0):window_end]):
        for m in _ANY_RUN_MARKERS:
            if m in run:
                return m
    return None


def _mpeg_frame_len(h: bytes) -> int | None:
    """The length of the MPEG audio frame whose 4-byte header is ``h``, or
    None for a header that isn't one."""
    if len(h) < 4 or h[0] != 0xFF or (h[1] & 0xE0) != 0xE0:
        return None
    version = (h[1] >> 3) & 3          # 3 = MPEG-1, 2 = MPEG-2, 0 = MPEG-2.5
    layer = (h[1] >> 1) & 3            # 3 = I, 2 = II, 1 = III
    br_index = h[2] >> 4
    sr_index = (h[2] >> 2) & 3
    if version == 1 or layer == 0 or br_index in (0, 15) or sr_index == 3 or (h[3] & 3) == 2:
        return None
    table = _V1_BITRATES if version == 3 else _V2_BITRATES
    bitrate = table[layer][br_index] * 1000
    rate = _SAMPLE_RATES[version][sr_index]
    pad = (h[2] >> 1) & 1
    if layer == 3:
        return (12 * bitrate // rate + pad) * 4
    if layer == 1 and version != 3:
        return 72 * bitrate // rate + pad
    return 144 * bitrate // rate + pad


def _adts_frame_len(h: bytes) -> int | None:
    if len(h) < 7 or h[0] != 0xFF or (h[1] & 0xF6) != 0xF0:
        return None
    if ((h[2] >> 2) & 0xF) > 12:
        return None
    length = ((h[3] & 3) << 11) | (h[4] << 3) | (h[5] >> 5)
    return length if length >= 7 else None


def _sync_kind(body: bytes) -> str | None:
    """``mp3``/``aac`` for MPEG audio or ADTS frames: a header at the very
    start, or one in the first :data:`SYNC_SEARCH` bytes followed by
    another where its length says."""
    if _mpeg_frame_len(body[:4]):
        return "mp3"
    if _adts_frame_len(body[:7]):
        return "aac"
    limit = min(len(body), SYNC_SEARCH)
    at = body.find(b"\xff", 1)
    while 0 < at < limit:
        for kind, frame_len, size in (("mp3", _mpeg_frame_len, 4), ("aac", _adts_frame_len, 7)):
            n = frame_len(body[at:at + size])
            if n and frame_len(body[at + n:at + n + size]):
                return kind
        at = body.find(b"\xff", at + 1)
    return None


def _container_kind(body: bytes, video: bool) -> str | None:
    four = body[:4]
    if four == b"fLaC":
        return "flac"
    if four == b"OggS":
        return "ogg"
    if four in (b"RIFF", b"RF64", b"BW64") and body[8:12] == b"WAVE":
        return "wav"
    if body[4:8] in (b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"styp"):
        return "mp4"
    if four == b"\x1a\x45\xdf\xa3":
        return "matroska"
    if four == b"FORM" and body[8:12] in (b"AIFF", b"AIFC"):
        return "aiff"
    if four in (b"caff", b"MAC ", b"wvpk", b"MPCK", b"TTA1", b".snd") or body[:3] == b"MP+":
        return "audio"
    if body[:8] == b"\x30\x26\xb2\x75\x8e\x66\xcf\x11":
        return "asf"
    if body.startswith((b"#!AMR\n", b"#!AMR-WB\n")):
        return "amr"
    if body[:2] == b"\x0b\x77" or four == b"\x7f\xfe\x80\x01":
        return "ac3"
    if video:
        if four == b"RIFF" and body[8:12] == b"AVI ":
            return "avi"
        if body[:3] == b"FLV":
            return "flv"
        if four == b"\x00\x00\x01\xba":
            return "mpeg-ps"
        if len(body) >= 377 and body[0] == body[188] == body[376] == 0x47:
            return "mpeg-ts"
    return None


def classify(data: bytes, *, video: bool = False) -> str | None:
    """What ``data`` (a body's first bytes, at least :func:`wanted_bytes`
    of them unless the body is shorter) is, as a short name, or None when
    it must not reach a player: not a start on the allowlist, or a
    manifest or playlist marker in its probe window. ``video`` also admits
    video-only containers."""
    if not data or manifest_marker(data) is not None:
        return None
    end = _id3_end(data)
    if end is None:
        return None
    if end:
        if end >= len(data):
            # Tags longer than anything libavformat probes past: what
            # follows is only ever read as MPEG audio.
            return "mp3" if len(data) >= MAX_HEAD - PROBE_WINDOW else None
        body = data[end:]
        # ID3 padding past the declared size is common: skip NUL bytes.
        stripped = body.lstrip(b"\x00")
        if len(body) - len(stripped) <= SYNC_SEARCH:
            body = stripped
    else:
        body = data
    return _container_kind(body, video) or _sync_kind(body)


def check_file(path: object, *, video: bool = False) -> str | None:
    """:func:`classify` for a file on disk (its first bytes). None also for
    a file that can't be read."""
    try:
        with open(path, "rb") as fh:  # type: ignore[arg-type]
            data = fh.read(PROBE_WINDOW + 10)
            want = wanted_bytes(data)
            if want > len(data):
                data += fh.read(want - len(data))
    except OSError:
        return None
    return classify(data, video=video)
