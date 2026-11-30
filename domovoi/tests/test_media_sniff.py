"""domovoi/media_sniff.py: what a room's player may be handed, by its first
bytes (round 7, R7-MEDIA-1). DB-free.

A room's player (MPD) hands a body to libavformat, which probes the bytes:
an HLS playlist, a DASH or IMF manifest, an SDP description or an ffconcat
script makes it open the URLs inside by itself, from the player's
container. The sniff passes only audio (and, for a file, video) starts and
refuses any probe window carrying a manifest or playlist marker.
"""

from __future__ import annotations

import random

import pytest

from domovoi import media_sniff as ms

FRAME = b"\xff\xfb\x90\x64" + bytes(413)          # MPEG-1 layer III, 128 kb/s, 44.1 kHz
MP3 = FRAME * 40
DASH = (b'<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" profiles="urn:mpeg:dash:profile:isoff-live:2011">'
        b"<BaseURL>http://192.168.1.1/</BaseURL></MPD>")

AUDIO = {
    "mp3": (MP3, "mp3"),
    "mp3_joined_mid_frame": (bytes(range(1, 250)) + MP3, "mp3"),
    "mp3_with_id3": (b"ID3\x04\x00\x00\x00\x00\x02\x00" + bytes(256) + MP3, "mp3"),
    "mp3_with_two_id3_tags": (b"ID3\x03\x00\x00\x00\x00\x00\x10" + bytes(16)
                              + b"ID3\x04\x00\x00\x00\x00\x00\x10" + bytes(16) + MP3, "mp3"),
    "adts": ((b"\xff\xf1\x50\x80\x02\x1f\xfc" + bytes(9)) * 200, "aac"),
    "flac": (b"fLaC\x00\x00\x00\x22" + bytes(2000), "flac"),
    "ogg": (b"OggS\x00\x02" + bytes(2000), "ogg"),
    "wav": (b"RIFF\x24\x08\x00\x00WAVEfmt " + bytes(2000), "wav"),
    "rf64": (b"RF64\xff\xff\xff\xffWAVEds64" + bytes(2000), "wav"),
    "m4a": (b"\x00\x00\x00\x20ftypM4A " + bytes(2000), "mp4"),
    "mov_moov_first": (b"\x00\x00\x10\x00moov" + bytes(2000), "mp4"),
    "webm": (b"\x1a\x45\xdf\xa3" + bytes(2000), "matroska"),
    "aiff": (b"FORM\x00\x00\x10\x00AIFF" + bytes(2000), "aiff"),
    "wma": (b"\x30\x26\xb2\x75\x8e\x66\xcf\x11" + bytes(2000), "asf"),
    "amr": (b"#!AMR\n" + bytes(2000), "amr"),
}


@pytest.mark.parametrize("name", sorted(AUDIO))
def test_audio_starts_pass(name) -> None:
    data, kind = AUDIO[name]
    assert ms.classify(data) == kind
    assert ms.manifest_marker(data) is None


NOT_AUDIO = {
    "dash": DASH,
    "dash_xml": b'<?xml version="1.0"?>\n' + DASH,
    "dash_after_comment": b"<!-- note -->\n" + DASH,
    "dash_with_bom": b"\xef\xbb\xbf" + DASH,
    "hls": b"#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:10,\nhttp://192.168.1.1/a.ts\n",
    "m3u_bare": b"http://192.168.1.1/a.mp3\n",
    "pls": b"[playlist]\nFile1=http://192.168.1.1/\n",
    "xspf": b'<playlist version="1" xmlns="http://xspf.org/ns/0/">',
    "asx": b'<ASX version="3.0"><Entry><Ref href="http://192.168.1.1/"/></Entry></ASX>',
    "smil": b'<smil><body><audio src="http://192.168.1.1/"/></body></smil>',
    "imf": b'<CompositionPlaylist xmlns="http://www.smpte-ra.org/schemas/2067-3/2016">',
    "sdp": b"v=0\no=- 0 0 IN IP4 192.168.1.20\nc=IN IP4 192.168.1.1\nm=audio 5004 RTP/AVP 0\n",
    "ffconcat": b"ffconcat version 1.0\nfile http://192.168.1.1/x\n",
    "html": b"<!doctype html><html><body>x</body></html>",
    "json": b'{"url": "http://192.168.1.1/"}',
    "mp3_header_then_manifest": FRAME[:4] + DASH + bytes(400),
    "id3_then_manifest": b"ID3\x04\x00\x00\x00\x00\x00\x10" + bytes(16) + DASH,
    "id3_padding_then_manifest": b"ID3\x04\x00\x00\x00\x00\x00\x10" + bytes(16) + bytes(64) + DASH,
    "manifest_after_a_nul_run": MP3[:417] + b"\x00" + b'#EXTM3U\n#EXT-X-STREAM-INF\n' + MP3,
    "mpeg_ts_as_audio": (b"\x47" + bytes(187)) * 4,
    "zeros": bytes(20000),
    "empty": b"",
    "broken_id3": b"ID3\x04\x00\x00\x80\x80\x80\x80" + MP3,
}


@pytest.mark.parametrize("name", sorted(NOT_AUDIO))
def test_manifests_playlists_pages_and_unknowns_are_refused(name) -> None:
    assert ms.classify(NOT_AUDIO[name]) is None


def _id3_with_comment(text: bytes) -> bytes:
    """An ID3v2.4 tag holding one COMM frame (UTF-8) whose text is ``text``."""
    def syncsafe(n: int) -> bytes:
        return bytes([(n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F])

    body = b"\x03" + b"eng" + b"\x00" + text
    frame = b"COMM" + syncsafe(len(body)) + b"\x00\x00" + body
    return b"ID3\x04\x00\x00" + syncsafe(len(frame)) + frame


@pytest.mark.parametrize("words", [
    b'<?xml version="1.0"?><note>liner notes</note>',
    b"#EXTM3U and dash:profile and ffconcat version 1.0 in a lyric",
])
def test_words_inside_the_tags_never_refuse_a_real_file(words) -> None:
    """Review of bb215d42: a comment or lyrics frame is the tag's text,
    never probed as a format (libavformat skips the tag before probing)."""
    data = _id3_with_comment(words) + MP3
    assert ms.manifest_marker(data) is None
    assert ms.classify(data) == "mp3"


def test_a_manifest_right_after_the_tags_is_still_refused() -> None:
    data = _id3_with_comment(b"a harmless comment") + DASH + MP3
    assert ms.classify(data) is None
    hidden = _id3_with_comment(b"x") + FRAME[:4] + DASH + MP3
    assert ms.classify(hidden) is None


def _syncsafe(n: int) -> bytes:
    return bytes([(n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F])


GPP = b'<MPD profiles="urn:3GPP:PSS:profile:DASH1"><BaseURL>http://192.168.1.1/</BaseURL></MPD>'


def test_a_manifest_inside_a_second_tag_with_no_nul_in_its_header_is_refused() -> None:
    """Security delta on bb215d42: libavformat skips only the FIRST tag,
    so its probe starts at the second tag's header; with no NUL byte there
    (revision and flags set, every size byte non-zero) the first run goes
    straight into that tag's body, where a 3GPP DASH manifest waits."""
    first = b"ID3\x04\x00\x00" + _syncsafe(16) + bytes(16)
    size = (1 << 21) + (1 << 14) + (1 << 7) + 1      # every size byte non-zero
    assert all(_syncsafe(size))
    second = b"ID3\x04\x01\x01" + _syncsafe(size) + GPP + b" " * 64
    data = first + second + MP3
    assert ms.classify(data) is None
    assert ms.manifest_marker(data) is not None
    # The same with a tag body libavformat would never see past (no NUL in
    # the header is what makes it a probe start): still refused when the
    # whole head is read.
    assert ms.classify(data + bytes(ms.MAX_HEAD)) is None


def test_the_3gpp_dash_profile_is_refused_anywhere_in_the_window() -> None:
    data = MP3[:417] + b"\x00" + GPP + b"\x00" + MP3
    assert ms.manifest_marker(data) == b"3gpp:pss:profile:dash1"
    assert ms.classify(data) is None


def test_more_than_eight_tags_are_refused() -> None:
    tag = b"ID3\x04\x00\x00" + _syncsafe(4) + bytes(4)
    assert ms.classify(tag * 8 + MP3) == "mp3"
    assert ms.classify(tag * 9 + MP3) is None
    assert ms.classify(tag * 9 + DASH) is None


def test_video_containers_only_for_a_file() -> None:
    ts = (b"\x47" + bytes(187)) * 4
    avi = b"RIFF\x00\x10\x00\x00AVI LIST" + bytes(2000)
    for data, kind in ((ts, "mpeg-ts"), (avi, "avi"), (b"FLV\x01\x05" + bytes(2000), "flv")):
        assert ms.classify(data) is None
        assert ms.classify(data, video=True) == kind


def test_icy_title_blocks_are_taken_out_before_the_sniff() -> None:
    meta = bytes([1]) + b"StreamTitle='';\x00"
    sent = MP3[:16] + meta + MP3[16:32] + bytes([0]) + MP3[32:48]
    assert ms.deinterleave_icy(sent, 16) == MP3[:48]
    hidden = DASH[:16] + meta + DASH[16:32] + bytes([0]) + DASH[32:48]
    assert ms.classify(ms.deinterleave_icy(hidden, 16)) is None


def test_a_stream_joined_anywhere_is_not_refused() -> None:
    """A radio stream starts wherever the station's buffer was, mid-frame:
    the sync search finds the next frame and its follower. Random frame
    bodies (compressed audio) never trip the marker scan."""
    rng = random.Random(7)
    stream = b"".join(b"\xff\xfb\x90\x64" + bytes(rng.getrandbits(8) for _ in range(413))
                      for _ in range(80))
    refused = [off for off in (rng.randrange(0, 417 * 40) for _ in range(500))
               if ms.classify(stream[off:off + ms.PROBE_WINDOW + 10]) is None]
    assert refused == []


def test_how_much_is_read_before_deciding() -> None:
    assert ms.wanted_bytes(MP3) == ms.PROBE_WINDOW
    tag = b"ID3\x04\x00\x00\x00\x00\x7f\x7f"        # a 16 KiB tag
    assert ms.wanted_bytes(tag) == 10 + 16383 + ms.PROBE_WINDOW
    huge = b"ID3\x04\x00\x00\x7f\x7f\x7f\x7f"       # past what libavformat ever probes
    assert ms.wanted_bytes(huge) == ms.MAX_HEAD


def test_tags_longer_than_any_probe_read_as_mp3() -> None:
    huge = b"ID3\x04\x00\x00\x7f\x7f\x7f\x7f" + bytes(ms.MAX_HEAD)
    assert ms.classify(huge) == "mp3"
    assert ms.classify(huge[:4096]) is None          # not read far enough yet


def test_check_file_reads_the_start_of_a_file(tmp_path) -> None:
    good = tmp_path / "ep.m4a"
    good.write_bytes(AUDIO["m4a"][0])
    bad = tmp_path / "ep2.m4a"
    bad.write_bytes(DASH)
    assert ms.check_file(good) == "mp4"
    assert ms.check_file(bad) is None
    assert ms.check_file(tmp_path / "missing.mp3") is None
