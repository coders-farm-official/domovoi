"""Files between friend houses: the pure parts (1.6.0, P3; FRIEND-SHARES 7,
"P3 (files)", Unit). No database, no network.

Pinned:

* program flags for each row of 2.2: MZ, ELF, Mach-O thin and fat, ``#!``,
  every extension (the F7 additions included), an Office file with macros,
  old-format .doc/.xls/.ppt "can't be checked", a zip holding a program, a
  zip in a zip, a locked zip; the worst of several wins;
* location out of JPEG, PNG and WebP sent as files, the picture data and
  the orientation untouched; the sheet's lines for what can't be cleaned;
* a received file's name cleaned, " (2)" on a clash;
* a folder's zip leaves out links, secret-shaped names and received files;
* an item list that doesn't fit one offer is refused with the sentence;
* the wire carries the new flag.
"""

from __future__ import annotations

import io
import os
import struct
import sys
import zipfile
from pathlib import Path

import pytest

from domovoi.friend_houses import file_flags as ff
from domovoi.friend_houses import location_strip as ls
from domovoi.friend_houses import share_files as sf
from domovoi.friend_houses import share_wire as sw

# ─── program flags (2.2, F7) ──────────────────────────────────────────────


@pytest.mark.parametrize("ext", sorted(ff.PROGRAM_EXTS))
def test_every_program_name_is_flagged(ext) -> None:
    assert ff.by_name(f"thing{ext}") == "program"
    assert ff.by_name(f"THING{ext.upper()}") == "program"


def test_the_f7_additions_are_on_the_list() -> None:
    for ext in (".hta", ".wsf", ".reg", ".url", ".desktop", ".pkg", ".dmg", ".iso", ".img", ".vhd", ".xll",
                ".dotm", ".xltm", ".potm", ".ppam", ".xlam", ".one"):
        assert ext in ff.PROGRAM_EXTS


@pytest.mark.parametrize("ext", [".doc", ".xls", ".ppt"])
def test_old_office_files_cant_be_checked(ext, tmp_path) -> None:
    p = tmp_path / f"old{ext}"
    p.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(64))
    assert ff.by_name(p.name) == "old_office"
    assert ff.of_file(p) == "old_office"
    assert ff.FLAG_TEXT["old_office"] == "Old Office file: can't be checked"


@pytest.mark.parametrize("head", [b"MZ\x90\x00", b"\x7fELF\x02", b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe",
                                  b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"#!/bin/sh\n"])
def test_programs_are_found_by_content_whatever_the_name(head, tmp_path) -> None:
    p = tmp_path / "holiday notes.txt"
    p.write_bytes(head + b"rest of it")
    assert ff.of_file(p) == "program"


def _zip(path: Path, members: dict[str, bytes], *, password: bytes | None = None) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    if password is not None:
        # Mark every member as encrypted (the flag bit is what SafeZip and
        # the flags read): enough for "locked", no real cipher needed.
        raw = bytearray(path.read_bytes())
        for sig in (b"PK\x03\x04", b"PK\x01\x02"):
            at = 0
            while (at := raw.find(sig, at)) >= 0:
                off = at + (6 if sig == b"PK\x03\x04" else 8)
                flags = struct.unpack_from("<H", raw, off)[0] | 0x1
                struct.pack_into("<H", raw, off, flags)
                at += 4
        path.write_bytes(bytes(raw))
    return path


def test_zips_are_read_through_without_unpacking(tmp_path) -> None:
    assert ff.of_file(_zip(tmp_path / "a.zip", {"notes.txt": b"hello"})) == "none"
    assert ff.of_file(_zip(tmp_path / "b.zip", {"dir/setup.exe": b"anything"})) == "program"
    assert ff.of_file(_zip(tmp_path / "c.zip", {"readme": b"MZ\x90\x00binary"})) == "program"
    assert ff.of_file(_zip(tmp_path / "d.zip", {"inner.zip": b"PK\x03\x04..."})) == "nested"
    assert ff.of_file(_zip(tmp_path / "e.zip", {"x.bin": b"PK\x03\x04 a zip by its bytes"})) == "nested"
    assert ff.of_file(_zip(tmp_path / "f.zip", {"secret.txt": b"hello"}, password=b"pw")) == "locked"
    assert ff.of_file(_zip(tmp_path / "g.zip", {"tool.exe": b"x"}, password=b"pw")) == "program"
    # A damaged zip can't be fully checked.
    (tmp_path / "h.zip").write_bytes(b"PK\x03\x04 not really a zip")
    assert ff.of_file(tmp_path / "h.zip") == "nested"


def test_an_office_file_with_macros_is_a_program(tmp_path) -> None:
    doc = _zip(tmp_path / "letter.docx", {"[Content_Types].xml": b"<x/>", "word/vbaProject.bin": b"\x00\x01"})
    assert ff.of_file(doc) == "program"
    clean = _zip(tmp_path / "plain.docx", {"[Content_Types].xml": b"<x/>", "word/document.xml": b"<w/>"})
    assert ff.of_file(clean) == "none"


def test_the_worst_flag_wins_and_the_lines_say_each_once() -> None:
    assert ff.worst("none", "old_office", "nested") == "nested"
    assert ff.worst("locked", "program") == "program"
    assert ff.worst() == "none"
    assert ff.lines(["nested", "program", "program", "none"]) == [ff.FLAG_TEXT["program"], ff.FLAG_TEXT["nested"]]


def test_the_wire_carries_old_office() -> None:
    item = sw.Item("old.doc", "application/msword", 10, "old_office")
    o = sw.Offer(b"\x01" * 16, "files", b"\x02" * 16, "Ana", (item,), 10, b"\x03" * 32, "for you")
    back = sw.parse_offer(sw.encode_offer(o))
    assert back.items[0].flag == "old_office" and back.purpose == "files" and back.note == "for you"


# ─── location (owner question 13) ─────────────────────────────────────────


def _with_gps(fmt: str) -> bytes:
    from PIL import Image

    im = Image.new("RGB", (40, 30), (30, 140, 220))
    ex = Image.Exif()
    ex[0x0112] = 6          # orientation: must survive
    ex[0x010F] = "Cam"
    gps = ex.get_ifd(0x8825)
    gps[1], gps[2], gps[3], gps[4] = "N", (52.0, 22.0, 7.5), "E", (4.0, 53.0, 1.2)
    buf = io.BytesIO()
    im.save(buf, fmt, exif=ex.tobytes())
    data = buf.getvalue()
    if fmt == "JPEG":
        # An XMP block and an IPTC block that also name the place.
        xmp = b"http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta><photoshop:City>Delft</photoshop:City></x:xmpmeta>"
        iptc = b"Photoshop 3.0\x008BIM\x04\x04\x00\x00\x00\x00\x00\x09\x1c\x02\x5a\x00\x05Delft"
        seg = (b"\xff\xe1" + struct.pack(">H", len(xmp) + 2) + xmp
               + b"\xff\xed" + struct.pack(">H", len(iptc) + 2) + iptc)
        data = data[:2] + seg + data[2:]
    if fmt == "PNG":
        # A text chunk naming the place, before IEND.
        import zlib

        body = b"Location\x00Delft"
        chunk = struct.pack(">I", len(body)) + b"tEXt" + body + struct.pack(">I", zlib.crc32(b"tEXt" + body))
        data = data[:-12] + chunk + data[-12:]
    return data


@pytest.mark.parametrize("fmt,ext", [("JPEG", ".jpg"), ("PNG", ".png"), ("WEBP", ".webp")])
def test_location_goes_and_the_picture_stays(fmt, ext) -> None:
    from PIL import Image

    raw = _with_gps(fmt)
    assert dict(Image.open(io.BytesIO(raw)).getexif().get_ifd(0x8825))
    out = ls.strip(raw, f"photo{ext}")
    im = Image.open(io.BytesIO(out))
    ex = im.getexif()
    assert dict(ex.get_ifd(0x8825)) == {}
    assert ex.get(0x0112) == 6 and ex.get(0x010F) == "Cam"
    assert b"Delft" not in out
    before = Image.open(io.BytesIO(raw))
    assert before.convert("RGB").tobytes() == im.convert("RGB").tobytes()


def test_the_jpeg_picture_data_is_copied_byte_for_byte() -> None:
    raw = _with_gps("JPEG")
    out = ls.strip(raw, "a.jpg")
    sos = raw.index(b"\xff\xda")
    assert out.endswith(raw[sos:])


def test_what_cant_be_cleaned_says_so() -> None:
    assert ls.line_for("a.jpg", strip_on=True) == "Location removed"
    assert ls.line_for("a.jpg", strip_on=False) == "Keeps its location"
    for name in ("a.heic", "clip.mov", "raw.dng", "scan.tiff", "b.cr3"):
        assert ls.line_for(name, strip_on=True) == "Keeps its location"
    assert ls.line_for("notes.txt", strip_on=True) is None
    with pytest.raises(ls.CantClean):
        ls.strip(b"not a jpeg at all", "a.jpg")


def test_staging_a_picture_writes_it_without_its_location(tmp_path, monkeypatch) -> None:
    from PIL import Image

    src = tmp_path / "a.jpg"
    src.write_bytes(_with_gps("JPEG"))
    (tmp_path / "out").mkdir()
    dest = tmp_path / "out" / "x-0.bin"
    monkeypatch.setattr(sf, "_floor", lambda p: 0)  # a test disk: no floor
    sf._stage_file(src, dest, strip_on=True)
    assert dict(Image.open(dest).getexif().get_ifd(0x8825)) == {}
    assert src.read_bytes() == _with_gps("JPEG")       # the original is untouched
    dest2 = tmp_path / "out" / "x-1.bin"
    sf._stage_file(src, dest2, strip_on=False)
    assert dest2.read_bytes() == src.read_bytes()
    # A promised clean that can't be kept: the item doesn't go (review item 6).
    fake = tmp_path / "fake.jpg"
    fake.write_bytes(b"\x89PNG\r\n\x1a\n not a jpeg")
    with pytest.raises(ls.CantClean):
        sf._stage_file(fake, tmp_path / "out" / "x-2.bin", strip_on=True)
    assert not (tmp_path / "out" / "x-2.bin").exists()
    assert not sf._cleans(fake, fake.stat().st_size)


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX modes")
def test_staged_files_are_readable_by_the_helpers_user_and_library_modes_never_change(tmp_path, monkeypatch) -> None:
    """Testing r19: the helper runs as a fixed user that isn't the core's.
    A staged file is 0644 whatever the core's umask (the unit's 0027 would
    leave 0640); a library file only the core may read is copied, never
    linked (a link would share its mode, and the library's mode is never
    changed)."""
    monkeypatch.setattr(sf, "_floor", lambda p: 0)
    (tmp_path / "out").mkdir()
    old = os.umask(0o027)
    try:
        private = tmp_path / "private.txt"
        private.write_bytes(b"only the core")
        os.chmod(private, 0o640)
        dest = tmp_path / "out" / "x-0.bin"
        sf._stage_file(private, dest, strip_on=False)
        assert os.stat(dest).st_ino != os.stat(private).st_ino      # a copy, not a link
        assert os.stat(dest).st_mode & 0o777 == 0o644
        assert os.stat(private).st_mode & 0o777 == 0o640            # untouched
        shared = tmp_path / "shared.txt"
        shared.write_bytes(b"everyone reads")
        os.chmod(shared, 0o644)
        dest2 = tmp_path / "out" / "x-1.bin"
        sf._stage_file(shared, dest2, strip_on=False)
        assert os.stat(dest2).st_ino == os.stat(shared).st_ino      # linked: no extra space
    finally:
        os.umask(old)


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX owners")
def test_a_part_the_helper_wrote_is_copied_in_not_moved(tmp_path, monkeypatch) -> None:
    """The helper's parts belong to its user: the core copies them into
    Documents (the copy is the core's, chmod works) and removes the part."""
    part = tmp_path / "p.part"
    part.write_bytes(b"data")
    dest = tmp_path / "d.txt"
    monkeypatch.setattr(os, "getuid", lambda: os.stat(part).st_uid + 1)
    sf._move_in(part, dest)
    assert dest.read_bytes() == b"data" and not part.exists()
    assert os.stat(dest).st_mode & 0o777 == 0o644



def test_a_jpeg_ends_at_its_main_picture() -> None:
    """Data after the main picture's end (a second picture of a
    multi-picture file, a motion photo's video, a gain map) doesn't go: it
    can carry its own location (review item 6)."""
    from PIL import Image

    main = _with_gps("JPEG")
    second = _with_gps("JPEG").replace(b"Cam", b"Two")
    raw = main + second + b"ftypmp4 motion photo video with Delft"
    out = ls.strip(raw, "a.jpg")
    assert out.endswith(b"\xff\xd9") and b"Two" not in out and b"Delft" not in out and b"ftyp" not in out
    assert Image.open(io.BytesIO(out)).convert("RGB").tobytes() == \
        Image.open(io.BytesIO(main)).convert("RGB").tobytes()


def test_a_progressive_jpeg_keeps_every_scan() -> None:
    from PIL import Image

    im = Image.radial_gradient("L").convert("RGB")
    buf = io.BytesIO()
    im.save(buf, "JPEG", progressive=True, exif=Image.Exif().tobytes())
    out = ls.strip(buf.getvalue() + b"trailer", "p.jpg")
    assert out == buf.getvalue()    # every scan and table, byte for byte; the trailer gone


# ─── names (2.4 step 2) ───────────────────────────────────────────────────


def test_a_received_name_is_cleaned_and_keeps_its_extension() -> None:
    n = sf.clean_name("../../etc/passwd")
    assert "/" not in n and not n.startswith(".") and n.endswith("passwd")
    cleaned = sf.clean_name("..\\evil/na‮me.txt")
    assert "/" not in cleaned and "\\" not in cleaned and "‮" not in cleaned and not cleaned.startswith(".")
    assert sf.clean_name("CON.txt").startswith("_")
    long = sf.clean_name("x" * 300 + ".pdf")
    assert len(long.encode()) <= 100 and long.endswith(".pdf")
    assert sf.clean_name("\u0000\u0001") == "File"


def test_a_clash_gets_a_number(tmp_path) -> None:
    a = sf.reserve(tmp_path, "report.pdf")
    b = sf.reserve(tmp_path, "report.pdf")
    c = sf.reserve(tmp_path, "README")
    d = sf.reserve(tmp_path, "README")
    assert (a.name, b.name, c.name, d.name) == ("report.pdf", "report (2).pdf", "README", "README (2)")
    if sys.platform != "win32":
        assert not os.stat(a).st_mode & 0o111


# ─── a folder's zip (2.1) ─────────────────────────────────────────────────


def test_a_folders_zip_leaves_out_links_secrets_and_received_files(tmp_path, monkeypatch) -> None:
    from web.backend.api import files_security

    monkeypatch.setattr(files_security, "CONFIG_DIR", tmp_path / "cfg")
    root = tmp_path / "lib"
    folder = root / "Trip"
    (folder / "sub").mkdir(parents=True)
    (folder / "a.txt").write_text("a")
    (folder / "sub" / "b.txt").write_text("b")
    (folder / ".env").write_text("SECRET=1")
    (folder / "id_rsa").write_text("key")
    (folder / ".ssh").mkdir()
    (folder / ".ssh" / "config").write_text("x")
    (folder / "from friend.txt").write_text("theirs")
    try:
        os.symlink(tmp_path, folder / "link")
    except (OSError, NotImplementedError):
        pass
    members, secrets_n, received_n = sf._walk_folder(folder, root.resolve(), {"trip/from friend.txt"}, "Trip")
    names = sorted(a for _p, a in members)
    assert names == ["Trip/a.txt", "Trip/sub/b.txt"]
    assert secrets_n == 3 and received_n == 1


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need extra rights on Windows")
def test_a_folders_zip_never_follows_a_link_made_after_the_listing(tmp_path, monkeypatch) -> None:
    """A member swapped for a link between the listing and the write is
    left out, never followed (review item 9)."""
    monkeypatch.setattr(sf, "_floor", lambda p: 0)
    folder = tmp_path / "Trip"
    folder.mkdir()
    (folder / "a.txt").write_text("a")
    (folder / "b.txt").write_text("b")
    secret = tmp_path / "secret.txt"
    secret.write_text("the house's own secret")
    members = [(folder / "a.txt", "Trip/a.txt"), (folder / "b.txt", "Trip/b.txt")]
    (folder / "b.txt").unlink()
    os.symlink(secret, folder / "b.txt")
    dest = tmp_path / "out.bin"
    assert sf._stage_folder(members, dest, 2, folder.resolve()) == 1
    with zipfile.ZipFile(dest) as z:
        assert z.namelist() == ["Trip/a.txt"]


def test_an_item_list_that_doesnt_fit_one_offer_is_refused() -> None:
    lib = type("L", (), {"public_id": "core:documents", "id": "core:documents"})()
    many = sf.Picked([sf.Pick(lib, f"f{i}", Path(f"f{i}"), False, "n" * 100 + f"{i}"[:0], 1) for i in range(500)])
    with pytest.raises(Exception) as e:
        sf._fits(many, "")
    assert str(e.value) == sf.TOO_MANY
    few = sf.Picked([sf.Pick(lib, "a", Path("a"), False, "a.txt", 1)])
    sf._fits(few, "a note")


@pytest.mark.parametrize("name", ["a.jfif", "a.JPE", "a.mpo", "holiday", "photo.dat"])
def test_jpeg_family_and_unnamed_jpegs_are_cleaned_and_labelled(name, tmp_path) -> None:
    from PIL import Image

    raw = _with_gps("JPEG")
    assert ls.line_for(name, strip_on=True, head=raw[:16]) == "Location removed"
    assert ls.line_for(name, strip_on=False, head=raw[:16]) == "Keeps its location"
    out = ls.strip(raw, name)
    assert dict(Image.open(io.BytesIO(out)).getexif().get_ifd(0x8825)) == {}
    assert b"Delft" not in out
    f = tmp_path / name
    f.write_bytes(raw)
    assert sf._head(f) == raw[:16]
    assert sf._cleans(f, len(raw))
    assert sf._any_picture([(f, name)])


def test_formats_that_keep_location_say_so_by_name_and_by_content(tmp_path) -> None:
    for name in ("a.hif", "a.jxl", "a.jp2"):
        assert ls.line_for(name, strip_on=True) == "Keeps its location"
    heif = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 8
    assert ls.line_for("pic", strip_on=True, head=heif[:16]) == "Keeps its location"
    assert ls.line_for("notes.txt", strip_on=True, head=b"just some words") is None
    with pytest.raises(ls.CantClean):
        ls.strip(heif, "pic")
    t = tmp_path / "notes.txt"
    t.write_bytes(b"just some words")
    assert not sf._any_picture([(t, "notes.txt")])
