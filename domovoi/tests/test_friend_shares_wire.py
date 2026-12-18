"""Photos between friend houses, the pure parts (1.6.0, P2; design note
1.6.0/FRIEND-SHARES.md section 7, "Unit").

* the ``KIND_SHARE`` offer and state bodies: caps (500 items, the 63 KiB
  envelope), a name over 100 bytes, every field refused, the signing
  context (a share never passes as a message, nor a message as a share);
* the photo ids: stable per friend and setting, different per friend
  (security F4) and with resize on and off, never the original's hash;
* the photo preparation: only pixels and the date leave (checked with our
  own reader), orientation applied, the long side 2048 or the original,
  a HEIC refused, the receiver's rebuild from pixels (exact buffer, sane
  date only);
* shared albums one way: a non-origin add is refused, remove is final,
  leave from either side.
"""

from __future__ import annotations

import hashlib
import io
import os
import struct
import time
from datetime import datetime, timedelta, timezone

import pytest

from domovoi.friend_houses import envelope as fe
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import photo_decoder
from domovoi.friend_houses import photo_prep as pp
from domovoi.friend_houses import share_wire as sw
from domovoi.friend_houses import spaces as sp


def _offer(n: int = 2, **kw) -> sw.Offer:
    items = tuple(sw.Item(f"2026-08-14 15{i:02d}.jpg", "image/jpeg", 1000 + i, "none", os.urandom(16),
                          1_755_000_000 + i, 120) for i in range(n))
    base = dict(share_id=os.urandom(16), purpose="photos", handle=os.urandom(16), person="Sam",
                items=items, total=sum(i.size for i in items), hashlist=os.urandom(32))
    base.update(kw)
    return sw.Offer(**base)


# ─── the offer body ──────────────────────────────────────────────────────


def test_offer_round_trips() -> None:
    o = _offer(3, note="For the album", space_id=os.urandom(16), resized=False)
    assert sw.parse_offer(sw.encode_offer(o)) == o
    assert sw.parse_body(sw.encode_offer(o)) == o


def test_five_hundred_photos_fit_one_envelope_and_501_never() -> None:
    o = _offer(500)
    body = sw.encode_offer(o)
    assert len(body) <= sw.BODY_MAX
    assert len(sw.parse_offer(body).items) == 500
    with pytest.raises(sw.TooMany):
        sw.encode_offer(_offer(501))


def test_files_with_long_names_that_dont_fit_are_refused_with_too_many() -> None:
    items = tuple(sw.Item("n" * 94 + f"{i:03d}.b", "application/octet-stream", 1) for i in range(500))
    with pytest.raises(sw.TooMany):
        sw.encode_offer(sw.Offer(os.urandom(16), "files", os.urandom(16), "Sam", items, 500, os.urandom(32)))


def test_a_name_over_100_bytes_is_shortened_keeping_the_extension() -> None:
    name = sw.shorten_name("ё" * 80 + ".jpeg")
    assert len(name.encode()) <= 100 and name.endswith(".jpeg")
    assert sw.shorten_name("a‮b.txt") == "a b.txt"  # a bidi override is not kept
    with pytest.raises(ValueError):
        sw.encode_offer(_offer(1, items=(sw.Item("x" * 101, "image/jpeg", 1, photo_id=os.urandom(16)),),
                               total=1))


@pytest.mark.parametrize("cut", [0, 1, 2, 18, 40, 60])
def test_a_truncated_offer_is_refused(cut: int) -> None:
    body = sw.encode_offer(_offer(2))
    with pytest.raises(sw.BadShare):
        sw.parse_offer(body[:cut])


def _mutate(body: bytes, pos: int, value: bytes) -> bytes:
    return body[:pos] + value + body[pos + len(value):]


def test_every_field_is_refused_when_out_of_bounds() -> None:
    o = _offer(1, note="")
    body = sw.encode_offer(o)
    bad = [
        _mutate(body, 0, b"\x02"),                 # version
        _mutate(body, 1, b"\x09"),                 # type
        _mutate(body, 18, b"\x07"),                # purpose
    ]
    name_at = 35
    bad.append(_mutate(body, name_at, b"\x00"))    # empty person name
    person_end = name_at + 1 + body[name_at]
    flags_at = person_end + 2 + 16
    bad.append(_mutate(body, flags_at, b"\x80"))   # an unknown flag
    count_at = flags_at + 1 + 8 + 32
    bad.append(_mutate(body, count_at, struct.pack(">H", 0)))
    bad.append(_mutate(body, count_at, struct.pack(">H", 2)))  # more items than the bytes hold
    bad.append(body + b"\x00")                     # trailing bytes
    total_at = flags_at + 1
    bad.append(_mutate(body, total_at, struct.pack(">Q", o.total + 1)))
    for b in bad:
        with pytest.raises(sw.BadShare):
            sw.parse_offer(b)
    # A photo without its id.
    with pytest.raises(sw.BadShare):
        sw.parse_offer(body.replace(o.items[0].photo_id, sw.NO_ID))


def test_control_characters_in_text_are_refused_on_arrival() -> None:
    body = sw.encode_offer(_offer(1, person="Sam"))
    evil = body.replace(b"\x03Sam", b"\x03S\x07m")
    with pytest.raises(sw.BadShare):
        sw.parse_offer(evil)


def test_state_round_trips_and_only_an_accept_lists_held_items() -> None:
    sid = os.urandom(16)
    st = sw.State(sid, "accepted", 0, (0, 4, 499))
    assert sw.parse_state(sw.encode_state(st)) == st
    assert sw.parse_state(sw.encode_state(sw.State(sid, "declined", 9))) == sw.State(sid, "declined", 9)
    with pytest.raises(ValueError):
        sw.encode_state(sw.State(sid, "declined", 0, (1,)))
    raw = sw.encode_state(sw.State(sid, "cancelled"))
    for b in (raw[:-1], raw + b"\x00\x01", _mutate(raw, 18, b"\x63")):
        with pytest.raises(sw.BadShare):
            sw.parse_state(b)


def test_index_round_trips() -> None:
    entries = [(5, os.urandom(32)), (0, os.urandom(32))]
    raw = sw.index_bytes(entries)
    assert sw.parse_index(raw, 2) == entries
    with pytest.raises(sw.BadShare):
        sw.parse_index(raw[:-1], 2)


# ─── the envelope and its signing context ────────────────────────────────


def test_a_share_is_signed_under_its_own_context(tmp_path) -> None:
    a, b = fid.create(tmp_path / "a.json"), fid.create(tmp_path / "b.json")
    body = sw.encode_offer(_offer(2))
    env = fe.signed(a, kind=fe.KIND_SHARE, to=b.house_key, body=body, epoch=os.urandom(8), seq=1,
                    sent_at=int(time.time()))
    got = fe.parse(env.to_bytes(), sender=a.house_key, recipient=b.house_key)
    assert got.kind == fe.KIND_SHARE and got.body == body
    assert fe.peek(env.to_bytes()).kind == fe.KIND_SHARE
    # The same bytes re-labelled as a text message fail: the context differs.
    relabel = bytearray(env.to_bytes())
    relabel[1] = fe.KIND_TEXT
    with pytest.raises(fe.BadEnvelope):
        fe.parse(bytes(relabel), sender=a.house_key, recipient=b.house_key)
    # A share kind with a body that isn't a share is refused, signed or not.
    with pytest.raises(fe.BadEnvelope):
        fe.signed(a, kind=fe.KIND_SHARE, to=b.house_key, body=b"hello", epoch=os.urandom(8), seq=1, sent_at=1)


# ─── photo ids ───────────────────────────────────────────────────────────


def test_photo_ids_are_keyed_per_friend_and_setting(tmp_path) -> None:
    keys = fid.create(tmp_path / "k.json")
    f1, f2 = os.urandom(32), os.urandom(32)
    h = hashlib.sha256(b"the original").digest()
    one = keys.photo_id(f1, h, True)
    assert len(one) == 16 and one == keys.photo_id(f1, h, True)
    assert one != keys.photo_id(f1, h, False)
    assert one != keys.photo_id(f2, h, True)            # security F4
    assert one not in h and one != h[:16]
    other = fid.create(tmp_path / "o.json")
    assert other.photo_id(f1, h, True) != one           # keyed with the house secret
    assert keys.sender_handle(3) == keys.sender_handle(3) != keys.sender_handle(4)


# ─── preparing a photo ───────────────────────────────────────────────────


def _jpeg_with_everything(w: int = 3000, h: int = 2000) -> bytes:
    """A JPEG carrying GPS, a camera, a serial, a maker note, an embedded
    thumbnail that differs from the main image, XMP with a face name, an
    ICC profile, a comment, a rotation, and a date."""
    from PIL import Image, ImageCms

    img = Image.new("RGB", (w, h), (200, 30, 30))
    img.paste((0, 0, 255), (0, 0, w // 2, h // 4))       # a mark: where "up" is
    exif = Image.Exif()
    exif[0x010F] = "SecretCam"            # Make
    exif[0x0110] = "Model X"              # Model
    exif[0x0131] = "EditApp"              # Software
    exif[0x013B] = "Owner Person"         # Artist
    exif[0x0112] = 6                      # Orientation: rotate 90 CW
    sub = exif.get_ifd(0x8769)
    sub[36867] = "2026:08:14 15:32:47"
    sub[36881] = "+02:00"
    sub[0xA431] = "SERIAL-123"            # BodySerialNumber
    sub[0x927C] = b"MAKERNOTE-FACE-DATA"  # MakerNote
    gps = exif.get_ifd(0x8825)
    gps[1] = "N"
    gps[2] = (51.0, 30.0, 0.0)
    buf = io.BytesIO()
    srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    img.save(buf, "JPEG", exif=exif.tobytes(), icc_profile=srgb, comment=b"Birthday at Grandma's",
             xmp=b"<x:xmpmeta><mwg-rs:Name>Grandma</mwg-rs:Name><photoshop:City>Springfield"
                 b"</photoshop:City></x:xmpmeta>")
    return buf.getvalue()


def _what_is_inside(data: bytes) -> dict:
    """Our own reader, not the writer's word: every JPEG segment's marker."""
    assert data[:2] == b"\xff\xd8"
    pos, segs = 2, []
    while pos < len(data):
        if data[pos] != 0xFF:
            break
        marker = data[pos + 1]
        if marker == 0xDA:
            break
        length = struct.unpack(">H", data[pos + 2:pos + 4])[0]
        segs.append((marker, data[pos + 4:pos + 2 + length]))
        pos += 2 + length
    return {"segments": segs}


def test_only_pixels_and_the_date_leave_the_house() -> None:
    from PIL import Image

    prepared = pp.prepare(io.BytesIO(_jpeg_with_everything()), resize=True)
    data = prepared.data
    for secret in (b"SecretCam", b"Model X", b"SERIAL", b"MAKERNOTE", b"Owner Person", b"EditApp",
                   b"Grandma", b"Springfield", b"xmpmeta", b"ICC_PROFILE", b"Birthday"):
        assert secret not in data, secret
    markers = [m for m, _ in _what_is_inside(data)["segments"]]
    # APP0 (JFIF) and APP1 (EXIF) at most, plus the tables: no APP2 (ICC),
    # no XMP, no COM.
    assert 0xFE not in markers and 0xE2 not in markers
    exif_segs = [body for m, body in _what_is_inside(data)["segments"] if m == 0xE1]
    assert len(exif_segs) <= 1 and all(b.startswith(b"Exif\x00\x00") for b in exif_segs)
    with Image.open(io.BytesIO(data)) as im:
        exif = im.getexif()
        assert set(exif) <= {0x8769}                      # only the pointer to the Exif IFD
        sub = exif.get_ifd(0x8769)
        assert set(sub) == {36867, 36881}
        assert sub[36867] == "2026:08:14 13:32:00"        # to the minute, in UTC (R8M-FRIEND-8)
        assert sub[36881] == "+00:00"                     # never the zone the camera was in
        assert exif.get_ifd(0x8825) == {}                 # no GPS
        # Orientation applied: 3000x2000 rotated 90 is 2000x3000, then the long side 2048.
        assert im.size == (1365, 2048) or im.size == (1366, 2048)
        assert "icc_profile" not in im.info
    assert prepared.taken and prepared.offset_min == 0
    assert pp.date_name(prepared.taken, prepared.offset_min, "jpg") == "2026-08-14 1332.jpg"


def test_full_size_keeps_the_resolution_and_a_small_photo_isnt_scaled_up() -> None:
    from PIL import Image

    full = pp.prepare(io.BytesIO(_jpeg_with_everything(2600, 1000)), resize=False)
    with Image.open(io.BytesIO(full.data)) as im:
        assert im.size == (1000, 2600)
    small = pp.prepare(io.BytesIO(_jpeg_with_everything(400, 300)), resize=True)
    assert (small.width, small.height) == (300, 400)


def test_a_png_with_transparency_stays_png_with_no_text() -> None:
    from PIL import Image, PngImagePlugin

    img = Image.new("RGBA", (50, 40), (0, 0, 0, 0))
    meta = PngImagePlugin.PngInfo()
    meta.add_text("Comment", "Grandma's house")
    buf = io.BytesIO()
    img.save(buf, "PNG", pnginfo=meta)
    out = pp.prepare(io.BytesIO(buf.getvalue()), resize=True)
    assert out.ext == "png" and b"Grandma" not in out.data and out.taken == 0


def test_a_heic_or_a_broken_file_is_refused(tmp_path) -> None:
    heic = tmp_path / "IMG_1.HEIC"
    heic.write_bytes(b"\x00\x00\x00\x18ftypheic")
    with pytest.raises(pp.PhotoRefused):
        pp.prepare(heic, resize=True)
    with pytest.raises(pp.PhotoRefused):
        pp.prepare(io.BytesIO(b"not an image"), resize=True)


def test_the_receiver_rebuilds_from_an_exact_pixel_buffer() -> None:
    from PIL import Image

    px = bytes([10, 20, 30]) * (4 * 3)
    taken = int(datetime(2020, 5, 1, 9, 30, tzinfo=timezone(timedelta(hours=-5))).timestamp())
    data, mime, ext = pp.encode_pixels(4, 3, 3, px, full=True, taken=taken, offset_min=-300)
    assert mime == "image/jpeg" and ext == "jpg"
    with Image.open(io.BytesIO(data)) as im:
        assert im.size == (4, 3)
        assert im.getexif().get_ifd(0x8769)[36867] == "2020:05:01 09:30:00"
    with pytest.raises(ValueError):
        pp.encode_pixels(4, 3, 3, px + b"\x00", full=True)
    with pytest.raises(ValueError):
        pp.encode_pixels(4, 3, 2, px, full=True)
    # A date in the future or before 1900 is not written.
    future = int(time.time()) + 10 * 86400
    data, _, _ = pp.encode_pixels(4, 3, 3, px, full=False, taken=future)
    with Image.open(io.BytesIO(data)) as im:
        assert 36867 not in im.getexif().get_ifd(0x8769)
    assert not pp.sane_date(int(datetime(1899, 12, 31, tzinfo=timezone.utc).timestamp()))


def test_hashlist_digest_matches_for_bytes_and_a_file(tmp_path) -> None:
    data = os.urandom(pp.CHUNK * 2 + 5)
    f = tmp_path / "x"
    f.write_bytes(data)
    chunks = b"".join(hashlib.sha256(data[i:i + pp.CHUNK]).digest() for i in range(0, len(data), pp.CHUNK))
    assert pp.hashlist_digest(data) == pp.hashlist_digest(path=f) == hashlib.sha256(chunks).digest()
    assert pp.hashlist_digest(b"") == hashlib.sha256(hashlib.sha256(b"").digest()).digest()


# ─── shared albums, one way ──────────────────────────────────────────────


def test_album_batches_round_trip_and_skip_list_ops() -> None:
    pid = os.urandom(16)
    batch = sp.Batch(os.urandom(16), sp.KIND_ALBUM, (
        sp.Op("share", 1, value="Summer"), sp.Op("add", 2, pid, "1755000000"),
        sp.Op("title", 3, value="Summer 2026"), sp.Op("remove", 4, pid), sp.Op("leave", 5)))
    got, skipped = sp.parse_batch(sp.encode_batch(batch))
    assert skipped == 0 and [o.op for o in got.ops] == ["share", "add", "title", "remove", "leave"]
    odd = sp.Batch(batch.space_id, sp.KIND_ALBUM, (sp.Op("done", 2, pid, "true"), sp.Op("add", 3, pid, "x1")))
    got, skipped = sp.parse_batch(sp.encode_batch(odd))
    assert skipped == 2 and got.ops == ()
    # A list never takes an album's title.
    lst = sp.Batch(batch.space_id, sp.KIND_LIST, (sp.Op("title", 2, value="Nope"),))
    assert sp.parse_batch(sp.encode_batch(lst))[1] == 1


def test_only_the_origin_changes_an_album_and_remove_is_final() -> None:
    origin, friend = os.urandom(32), os.urandom(32)
    album = sp.Album(origin)
    pid = os.urandom(16)
    assert sp.album_merge(album, sp.Op("share", 1, value="Trip"), origin)
    assert sp.album_merge(album, sp.Op("add", 2, pid, "0"), origin)
    with pytest.raises(sp.NotOrigin):
        sp.album_merge(album, sp.Op("add", 3, os.urandom(16)), friend)
    with pytest.raises(sp.NotOrigin):
        sp.album_merge(album, sp.Op("remove", 3, pid), friend)
    assert sp.album_merge(album, sp.Op("remove", 4, pid), origin)
    assert not sp.album_merge(album, sp.Op("add", 9, pid, "0"), origin)   # no resurrection
    assert album.photos[pid].removed
    assert sp.album_merge(album, sp.Op("title", 5, value="Trip 2"), origin) and album.title == "Trip 2"
    assert not sp.album_merge(album, sp.Op("title", 4, value="Old"), origin)
    assert sp.album_merge(album, sp.Op("leave", 6), friend) and album.left    # either side leaves
    assert not sp.album_merge(album, sp.Op("add", 7, os.urandom(16)), origin)


# ─── the containers (security F3 and F5) ─────────────────────────────────


def _mounts(args: list[str]) -> list[str]:
    return [args[i + 1] for i, a in enumerate(args) if a in ("-v", "--volume", "--mount")]


def test_the_helper_reads_the_outbox_read_only_and_writes_only_the_inbox(tmp_path) -> None:
    """F3: a prepared photo (and in P3 a hard link to a household file) in
    the outbox can't be changed through the helper: its mount is read-only,
    and the inbox is the only folder it can write."""
    from domovoi.friend_houses import direct_runtime as drt

    out, inn = tmp_path / "out", tmp_path / "in"
    args = drt.run_args(image_id="sha256:" + "a" * 64, outbox=out, inbox=inn, port=6372)
    mounts = _mounts(args)
    assert f"{out}:{drt.OUTBOX_MOUNT}:ro" in mounts
    writable = [m for m in mounts if not m.endswith(":ro")]
    assert writable == [f"{inn}:{drt.INBOX_MOUNT}"]
    assert "--read-only" in args and "ALL" in args[args.index("--cap-drop") + 1:args.index("--cap-drop") + 2]


def test_the_friend_photos_decoder_runs_shut() -> None:
    """F5: no network, read-only, no capabilities, no new privileges, a
    memory cap, no mounts at all; its slot names are the ones the container
    guard expects."""
    from domovoi.container_guard.expected import photos_decoder_expectations

    args = photo_decoder.run_args("sha256:" + "b" * 64, photo_decoder.slot_name(0))
    assert args[args.index("--network") + 1] == "none"
    assert "--read-only" in args and args[args.index("--cap-drop") + 1] == "ALL"
    assert "no-new-privileges" in args and args[args.index("--memory") + 1] == photo_decoder.MEMORY
    assert args[args.index("--memory-swap") + 1] == photo_decoder.MEMORY
    assert not _mounts(args) and "--privileged" not in args
    expected = {e.name for e in photos_decoder_expectations(image_id="sha256:" + "b" * 64)}
    assert {photo_decoder.slot_name(i) for i in range(2)} == expected


async def test_the_decoder_answer_is_checked_before_anything_is_encoded(monkeypatch) -> None:
    async def lying(data: bytes):
        return 2, 2, 3, b"\x00" * 11      # one byte short

    monkeypatch.setattr(photo_decoder, "DECODER", lying)
    with pytest.raises(photo_decoder.PhotoRejected):
        await photo_decoder.decode(b"x")

    async def huge(data: bytes):
        return 10_000, 5_000, 3, b""      # past the 40 MP cap, whatever the buffer

    monkeypatch.setattr(photo_decoder, "DECODER", huge)
    with pytest.raises(photo_decoder.PhotoRejected):
        await photo_decoder.decode(b"x")
