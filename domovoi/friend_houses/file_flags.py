"""Program flags for files sent between friend houses (1.6.0, P3).

Design note 1.6.0/FRIEND-SHARES.md section 2.2, TRANSPORT.md 11 and the
security design read F7. One list, used by the sender's sheet and by the
receiver, whose check is the one that counts (it runs again on the
finished file, before it moves into Files).

A flag informs; it never blocks. Every flag but ``none`` keeps a share
from being accepted without asking (owner question 4).

=============  =====================================================
``program``    by name (:data:`PROGRAM_EXTS`), by content (MZ/PE,
               ELF, Mach-O thin and fat, ``#!`` at the start), an
               Office file with macros (an OOXML zip that holds
               ``vbaProject.bin``), or a zip that holds any of these
``locked``     a zip with a password: its parts can't be checked
``nested``     a zip inside a zip, or a zip that can't be read through:
               it can't be fully checked
``old_office`` ``.doc``, ``.xls``, ``.ppt``: they can hold macros and
               aren't zips, so there is nothing to look inside
=============  =====================================================

Zips are read through SafeZip (``domovoi.doc_extract.safe``): only their
directory and the first bytes of each part, never unpacked. A zip with a
BZip2, LZMA or other such part is at least ``nested`` ("can't be fully
checked"), and ``program`` when such a part starts like one
(``safe.read_head``).
"""

from __future__ import annotations

import zipfile
from pathlib import Path, PurePosixPath

#: TRANSPORT 11, FRIEND-SHARES 2.2 and the F7 additions.
PROGRAM_EXTS: frozenset[str] = frozenset({
    ".exe", ".dll", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".jar", ".apk", ".msi", ".lnk", ".scr",
    ".com", ".sh", ".app", ".docm", ".xlsm", ".pptm",
    # security design read F7
    ".hta", ".wsf", ".reg", ".url", ".desktop", ".pkg", ".dmg", ".iso", ".img", ".vhd", ".xll",
    ".dotm", ".xltm", ".potm", ".ppam", ".xlam", ".one",
})
#: Old-format Office files: can hold macros, aren't zips (F7).
OLD_OFFICE_EXTS: frozenset[str] = frozenset({".doc", ".xls", ".ppt"})
#: Names a zip is read as (a zip by its first bytes is read too).
ZIP_EXTS: frozenset[str] = frozenset({".zip", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"})

FLAGS: tuple[str, ...] = ("none", "old_office", "nested", "locked", "program")
#: Worse first when two flags meet (a folder's zip, a zip of several files).
_RANK = {f: i for i, f in enumerate(FLAGS)}

#: What the sheet, the offer card, Files and the arrival notice say.
FLAG_TEXT: dict[str, str] = {
    "program": "Program: only open it if you expected it",
    "locked": "Locked zip: can't be checked",
    "nested": "Can't be fully checked: only open it if you expected it",
    "old_office": "Old Office file: can't be checked",
}

_HEAD = 8
#: The most parts of one zip whose first bytes are decompressed with BZip2,
#: LZMA or Zstandard: each costs a whole block (about 10 ms), and such a zip
#: is "can't be fully checked" whatever they hold.
_MAX_HEADS = 256
_MAGIC_PROGRAM = (
    b"MZ",                     # Windows (MZ/PE)
    b"\x7fELF",                # Linux
    b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe",   # Mach-O 32-bit, both byte orders
    b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe",   # Mach-O 64-bit
    b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca",   # Mach-O fat (and Java classes)
    b"#!",                     # a script
)
_ZIP_MAGIC = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")


def worst(*flags: str) -> str:
    """The worse of some flags (``none`` when there are none)."""
    out = "none"
    for f in flags:
        if f in _RANK and _RANK[f] > _RANK[out]:
            out = f
    return out


def by_name(name: str) -> str:
    """The flag a name alone gives (the sender's sheet, an offer's items)."""
    ext = PurePosixPath(str(name).replace("\\", "/")).suffix.lower()
    if ext in PROGRAM_EXTS:
        return "program"
    if ext in OLD_OFFICE_EXTS:
        return "old_office"
    return "none"


def by_head(head: bytes) -> str:
    """The flag a file's first bytes give."""
    return "program" if head.startswith(_MAGIC_PROGRAM) else "none"


def _is_zip(name: str, head: bytes) -> bool:
    return head.startswith(_ZIP_MAGIC) or PurePosixPath(name).suffix.lower() in ZIP_EXTS


def _zip_flag(path: Path) -> str:
    from domovoi.doc_extract import safe

    try:
        # any_method: every part's NAME is still judged when one part is
        # BZip2 or LZMA, so it can't hide a program's name.
        with safe.SafeZip(path, "zip", limits=safe.EXTRACT_LIMITS, allow_encrypted=True,
                          any_method=True) as z:
            flag = "locked" if z.encrypted else "none"
            # Where each member ends: at the next one's start.
            starts = sorted({zi.header_offset for zi in z.zf.infolist()})
            ends = dict(zip(starts, starts[1:] + [path.stat().st_size]))
            read: set[int] = set()
            heads = 0
            for zi in z.zf.infolist():
                if zi.is_dir():
                    continue
                name = zi.filename.replace("\\", "/")
                base = name.rsplit("/", 1)[-1]
                ext = PurePosixPath(base).suffix.lower()
                if base.lower() == "vbaproject.bin":
                    return "program"            # an Office file with macros
                if ext in PROGRAM_EXTS:
                    return "program"
                if ext in OLD_OFFICE_EXTS:
                    flag = worst(flag, "old_office")
                if ext == ".zip":
                    flag = worst(flag, "nested")
                if zi.flag_bits & 0x1 or zi.file_size < 2:
                    continue                    # locked: its bytes can't be read
                # Each byte of the file is read for one member only: entries
                # that share bytes, or run into the next, can't be checked.
                if zi.header_offset in read or zi.compress_size > ends[zi.header_offset] - zi.header_offset:
                    flag = worst(flag, "nested")
                    continue
                read.add(zi.header_offset)
                try:
                    # Only the first bytes are inflated (never the whole part).
                    if safe.bounded_method(zi):
                        with z.zf.open(zi) as part:
                            head = part.read(_HEAD)
                    else:
                        # Never fully checked; still a program if it starts as one.
                        flag = worst(flag, "nested")
                        if heads >= _MAX_HEADS:
                            continue
                        heads += 1
                        head = safe.read_head(path, zi, _HEAD, end=ends[zi.header_offset])
                except Exception:  # noqa: BLE001 - zlib, bz2, lzma and zstd each raise their own
                    flag = worst(flag, "nested")
                    continue
                if by_head(head) == "program":
                    return "program"
                if head.startswith(_ZIP_MAGIC):
                    flag = worst(flag, "nested")
            return flag
    except safe.Refused:
        return "nested"                         # can't be read through: can't be fully checked
    except (OSError, zipfile.BadZipFile, ValueError, NotImplementedError):
        return "nested"


def of_file(path: Path, name: str | None = None) -> str:
    """The receiver's check of a finished file (sync: a worker thread): by
    its name, its first bytes and, for a zip, its parts."""
    name = name or path.name
    flag = by_name(name)
    if flag == "program":
        return flag
    try:
        with open(path, "rb") as f:
            head = f.read(_HEAD)
    except OSError:
        return flag
    flag = worst(flag, by_head(head))
    if flag != "program" and _is_zip(name, head):
        flag = worst(flag, _zip_flag(path))
    return flag


def lines(flags: list[str]) -> list[str]:
    """The flag lines a sheet shows, once each, worst first."""
    seen = []
    for f in sorted(set(flags), key=lambda x: -_RANK.get(x, 0)):
        if f in FLAG_TEXT:
            seen.append(FLAG_TEXT[f])
    return seen
