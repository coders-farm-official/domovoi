"""Guards for somebody else's file: zip bombs, XML entities, sizes.

* :func:`parse_xml` — XML through expat with handlers that REFUSE a
  DOCTYPE, any entity declaration, an external entity reference and a
  notation (the same refusal ``domovoi/printing/escl.py`` uses; no new
  dependency). The refusal is in the parser, so it holds whatever the
  encoding: a UTF-16 document can't walk past a byte search. With no
  DOCTYPE there are no entities to expand and nothing to fetch, so a
  billion-laughs file or an ``<!ENTITY x SYSTEM "http://...">`` is refused
  before anything is read from it.
* :class:`SafeZip` — a .docx, .odt or .xlsx is a zip. Before any member
  is read: at most :data:`MAX_MEMBERS` entries, at most
  :data:`MAX_UNZIPPED` bytes inflated in all (the Android app's
  ``XlsxSheet.MAX_UNZIPPED``), no member that inflates more than
  :data:`MAX_RATIO` times its compressed size past
  :data:`RATIO_FLOOR`, and no encrypted member. A member is read through
  a bounded stream, so a size in the zip's own directory that lies is
  caught as it inflates (Python's zipfile stops at the declared size, and
  the bound stops it here too).
* The same checks guard Files → **Extract here** (1.6.0,
  web/backend/api/files_archive.py), with that feature's own
  :class:`Limits` (:data:`EXTRACT_LIMITS`, and the disk's free space) and
  two more: :meth:`SafeZip.member_path` refuses a member whose name climbs
  out of the folder (``..``, an absolute path, a drive letter, a NUL) and
  skips a link or a device; and a password zip (ZipCrypto, or WinZip AES
  through :mod:`domovoi.zip_aes`) is read only when the caller allows it
  and has the password. The strong-encryption scheme (PKWARE SES) is
  refused.

**Memory** (2026-12): the sizes above bound what a zip may CLAIM, not what
Python's zipfile holds while reading it.

* BZip2 and LZMA parts (and any method but Stored and Deflate) are refused
  (:data:`BOUNDED_METHODS`): zipfile (before the fix in later CPython
  patch releases, which not every install has) inflates a whole compressed
  block before it trims to the declared size, so a 277-byte zip took about
  437 MiB. No Office or OpenDocument file and no ordinary "compress to zip"
  uses them.
* A Deflate part read in pieces is bounded; read whole (``ZipFile.read``,
  as openpyxl does) it inflates everything before trimming. So before a
  library is handed a zip, :func:`check_for_library` inflates each part a
  piece at a time and refuses one that holds more than it declares, with a
  cap on each part, on all of them, and the ratio rule
  (:data:`LIBRARY_MAX_PART`, :data:`LIBRARY_MAX_UNZIPPED`).
"""

from __future__ import annotations

import bz2
import lzma
import stat
import struct
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Iterator
from xml.etree import ElementTree as ET

#: The largest file the chat reads (plan part 1: a safety net, not a page
#: limit). The upload route and the worker both hold to it.
MAX_FILE_BYTES = 100 * 1024 * 1024

MAX_MEMBERS = 5000
MAX_UNZIPPED = 200 * 1024 * 1024
#: The largest single XML part read (a 1,000-page .docx is ~20 MB).
MAX_MEMBER_BYTES = 64 * 1024 * 1024
#: Office XML compresses well (10-30 times is ordinary); a bomb is
#: hundreds to millions of times. Small members aren't asked.
MAX_RATIO = 200
RATIO_FLOOR = 1024 * 1024


@dataclass(frozen=True)
class Limits:
    max_members: int = MAX_MEMBERS
    max_unzipped: int = MAX_UNZIPPED
    max_ratio: int = MAX_RATIO
    ratio_floor: int = RATIO_FLOOR


def document_limits() -> Limits:
    """The documents' limits, read from this module's constants each time
    (a test may change one)."""
    return Limits(MAX_MEMBERS, MAX_UNZIPPED, MAX_RATIO, RATIO_FLOOR)


#: Files → Extract here: what the Files page copies at once (its 5,000-item
#: cap and 20 GB import cap); a ratio a real archive never reaches (a
#: zip of zeros does, and is refused).
EXTRACT_LIMITS = Limits(max_members=5000, max_unzipped=20 * 1024 ** 3, max_ratio=1000,
                        ratio_floor=RATIO_FLOOR)
#: A member path's longest segment and its whole length, in characters.
NAME_SEGMENT_MAX = 255
NAME_MAX = 1024


class Refused(Exception):
    """The file is refused; ``str()`` is a sentence for the person."""


class TooManyParts(Refused):
    """The zip's own end record claims more parts (or a bigger directory)
    than is read safely."""


class UnsupportedCompression(Refused):
    """A part is packed by a method that can't be read in bounded memory."""

    def __init__(self, what: str) -> None:
        super().__init__(f"That {what} is compressed in a way Domovoi doesn't open. "
                         "Save or zip it again with the normal compression setting.")


#: The methods zipfile inflates a bounded piece at a time.
BOUNDED_METHODS = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
#: A piece of a part, as :func:`check_for_library` reads and inflates it.
_PIECE = 64 * 1024


def bounded_method(zi: zipfile.ZipInfo) -> bool:
    """Whether member ``zi`` can be read in bounded memory. A WinZip AES
    member (:mod:`domovoi.zip_aes`) is judged by the method inside it."""
    method = zi.compress_type
    if zi.flag_bits & 0x1:
        from domovoi import zip_aes

        if method == zip_aes.AES_METHOD:
            try:
                info = zip_aes.aes_info(zi)
            except zip_aes.Damaged:
                return True          # unreadable: refused when it is read
            method = info[2] if info else method
    return method in BOUNDED_METHODS


def read_member(zf: zipfile.ZipFile, member: str | zipfile.ZipInfo, cap: int,
                what: str = "zip") -> bytes:
    """``member``'s bytes, read a piece at a time: never more than about
    ``cap`` in memory, whatever the zip claims. Raises :class:`Refused`
    for an unbounded method or a part over ``cap``; zipfile's own errors
    (a damaged or locked part) pass through."""
    zi = member if isinstance(member, zipfile.ZipInfo) else zf.getinfo(member)
    if not bounded_method(zi):
        raise UnsupportedCompression(what)
    out = bytearray()
    with zf.open(zi) as f:
        while True:
            piece = f.read(_PIECE)
            if not piece:
                return bytes(out)
            out += piece
            if len(out) > cap:
                raise Refused(f"Part of that {what} is too large to read.")


#: The most one part may declare when a library that reads parts whole is
#: handed the zip (about twice this in memory). openpyxl reads several
#: parts that way, and all but a few may be named anything, so the cap is
#: on every part. A sheet of a million cells is about half of it.
LIBRARY_MAX_PART = 128 * 1024 * 1024
#: The most all parts may declare then (the sheet editor's own limit).
LIBRARY_MAX_UNZIPPED = 256 * 1024 * 1024


def _data_start(f: "object", zi: zipfile.ZipInfo) -> int:
    """Where member ``zi``'s packed bytes start in the open file ``f``."""
    f.seek(zi.header_offset)                     # type: ignore[attr-defined]
    head = f.read(30)                            # type: ignore[attr-defined]
    if len(head) != 30 or head[:4] != b"PK\x03\x04":
        raise ValueError("no local header")
    name_len, extra_len = struct.unpack_from("<HH", head, 26)
    return zi.header_offset + 30 + name_len + extra_len


def read_head(path: Path | str, zi: zipfile.ZipInfo, n: int = 8, *, end: int | None = None) -> bytes:
    """The first ``n`` bytes of an unlocked BZip2, LZMA or Zstandard member,
    for the friend-file check, which must see a program's first bytes in a
    part Domovoi won't otherwise read. The decompressor is asked for no more
    than ``n`` bytes (zipfile's own reader asks without a limit), and LZMA
    gets a small dictionary whatever the zip names: the first bytes need no
    history. ``end`` is where the next member starts: packed bytes that run
    past it are another member's too, and are not read. Raises on anything
    it can't read."""
    with open(path, "rb") as f:
        start = _data_start(f, zi)
        if end is not None and start + zi.compress_size > end:
            raise ValueError("this part overlaps another")
        f.seek(start)
        left = zi.compress_size
        if zi.compress_type == zipfile.ZIP_BZIP2:
            unpack = bz2.BZ2Decompressor()
        elif zi.compress_type == zipfile.ZIP_LZMA:
            head = f.read(9)          # version, properties size (5), properties
            if len(head) != 9 or head[2:4] != b"\x05\x00" or head[4] >= 225:
                raise ValueError("not an LZMA part")
            rest, lc = divmod(head[4], 9)
            pb, lp = divmod(rest, 5)
            left -= len(head)
            unpack = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[
                {"id": lzma.FILTER_LZMA1, "dict_size": 4096, "lc": lc, "lp": lp, "pb": pb}])
        elif zi.compress_type == 93:             # Zstandard: Python 3.14 reads it
            from compression import zstd

            unpack = zstd.ZstdDecompressor(
                options={zstd.DecompressionParameter.window_log_max: 23})
        else:
            raise NotImplementedError(f"compression type {zi.compress_type}")
        out = b""
        while len(out) < n and not unpack.eof:
            data = b""
            if unpack.needs_input:
                data = f.read(min(_PIECE, left)) if left > 0 else b""
                if not data:
                    break
                left -= len(data)
            got = unpack.decompress(data, n - len(out))
            out += got
            if not data and not got and not unpack.needs_input:
                break                # no progress: never spin
        return out


def _refuse_subset(_name: str, _system: str, _public: str, has_internal_subset: int) -> None:
    if has_internal_subset:
        raise _EntityRefused()


class _PartXml:
    """One part, fed to a refusing expat parser a piece at a time: a
    DOCTYPE or an entity declaration is refused whatever the part is called
    (openpyxl parses parts by where the workbook points, and its stdlib
    parser expands entities). A part that isn't XML is let through, but one
    that looks like XML and can't be parsed up to its root element is
    refused: a DTD could hide there from this parser and not from
    openpyxl's other one (lxml reads UTF-32; expat doesn't). Past the root
    element there can be no DTD."""

    def __init__(self, name: str, what: str) -> None:
        from xml.parsers import expat

        self.name, self.what = name.lower(), what
        self.head = b""
        self.rooted = self.dead = False
        self.parser = expat.ParserCreate()
        _harden(self.parser)
        if self.name.endswith(".svg"):
            # A picture's standard DOCTYPE names an outside file and declares
            # nothing: allowed. One with declarations of its own is not.
            self.parser.StartDoctypeDeclHandler = _refuse_subset
        self.parser.StartElementHandler = self._root

    def _root(self, *_args: object) -> None:
        self.rooted = True
        self.parser.StartElementHandler = None      # the rest parses in C

    def _looks_like_xml(self) -> bool:
        start = self.head.lstrip(b"\x00 \t\r\n\xef\xbb\xbf\xfe\xff")
        return (self.name.endswith((".xml", ".rels")) or not start or start.startswith(b"<")
                or self.head.startswith(b"\x4c\x6f\xa7\x94"))       # EBCDIC "<?xm"

    def feed(self, piece: bytes, final: bool = False) -> None:
        from xml.parsers import expat

        if len(self.head) < 1024:
            self.head += piece[:1024 - len(self.head)]
        if self.dead or not self.head:              # an empty part is nothing to read
            return
        try:
            self.parser.Parse(piece, final)
        except _EntityRefused as e:
            raise Refused(f"That {self.what} has XML entity declarations, which Domovoi doesn't read.") from e
        except (expat.ExpatError, ValueError, LookupError) as e:
            self.dead = True
            if not self.rooted and self._looks_like_xml():
                raise Refused(f"That {self.what} is damaged and couldn't be read.") from e


def _part_pieces(f: "object", zi: zipfile.ZipInfo, start: int, what: str) -> Iterator[bytes]:
    """Member ``zi`` as a reader would get it, a piece at a time; refused
    when its Deflate stream holds more than it declares."""
    damaged = Refused(f"That {what} is damaged and couldn't be read.")
    f.seek(start)                                    # type: ignore[attr-defined]
    inflate = zlib.decompressobj(-15) if zi.compress_type == zipfile.ZIP_DEFLATED else None
    left, out = zi.compress_size if inflate else min(zi.compress_size, zi.file_size), 0
    while left > 0 and not (inflate and inflate.eof):
        data = f.read(min(_PIECE, left))             # type: ignore[attr-defined]
        if not data:
            raise damaged
        left -= len(data)
        if inflate is None:
            yield data
            continue
        while True:
            piece = inflate.decompress(data, _PIECE)
            out += len(piece)
            if out > zi.file_size:
                raise Refused(f"A part of that {what} unpacks to more than it says.")
            yield piece
            data = inflate.unconsumed_tail
            if inflate.eof or (not data and len(piece) < _PIECE):
                break


def check_for_library(path: Path | str, what: str = "document", *, xml: bool = True) -> None:
    """For a zip about to be read by code that calls ``ZipFile.read``
    (openpyxl): refuse a part packed by an unbounded method, parts whose
    compressed bytes overlap or aren't all in the file, and a Deflate part
    that inflates past its declared size; and, from the declared sizes, a
    part over :data:`LIBRARY_MAX_PART`, parts over
    :data:`LIBRARY_MAX_UNZIPPED` in all and the ratio rule; and any part with
    a DOCTYPE or an entity declaration (:class:`_PartXml`). Reads a piece at
    a time and keeps nothing; each byte of the file at most once.

    The XML pass is NOT bounded in memory (the parser keeps every open tag
    and every new name: 24 MiB of unclosed tags took 0.9 GiB), and neither
    is what a library builds from honest XML. A caller with ``xml=True``,
    and the library after it, runs in a memory-capped process; the web
    process passes ``xml=False`` (the zip checks alone)."""
    damaged = Refused(f"That {what} is damaged and couldn't be read.")
    precheck_zip(path, what)
    try:
        with zipfile.ZipFile(path) as z, open(path, "rb") as f:
            size = f.seek(0, 2)
            end = total = 0     # where the part before this one stopped
            for zi in sorted(z.infolist(), key=lambda i: i.header_offset):
                if not bounded_method(zi):
                    raise UnsupportedCompression(what)
                total += zi.file_size
                if zi.file_size > LIBRARY_MAX_PART or total > LIBRARY_MAX_UNZIPPED:
                    raise Refused(f"That {what} unpacks to more than Domovoi will open.")
                if zi.file_size > RATIO_FLOOR and zi.file_size > MAX_RATIO * max(zi.compress_size, 1):
                    raise Refused(f"That {what} looks like a zip bomb (a part inflates "
                                  f"{zi.file_size // max(zi.compress_size, 1):,} times), "
                                  "so Domovoi won't read it.")
                start = _data_start(f, zi)
                # Overlap: thousands of entries over one stream would be
                # inflated thousands of times.
                if zi.header_offset < end or start + zi.compress_size > size:
                    raise damaged
                end = start + zi.compress_size
                if zi.flag_bits & 0x1:
                    continue         # locked: no library here has the password
                parser = _PartXml(zi.filename, what) if xml else None
                for piece in _part_pieces(f, zi, start, what):
                    if parser:
                        parser.feed(piece)
                if parser:
                    parser.feed(b"", final=True)
    except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError, zlib.error) as e:
        raise damaged from e


class WrongPassword(Refused):
    """No password, or the wrong one, for a locked archive."""

    def __init__(self) -> None:
        super().__init__("That password doesn't open it.")


class _EntityRefused(Exception):
    pass


def _refuse(*_args: object) -> None:
    raise _EntityRefused()


def _harden(parser: "object") -> None:
    from xml.parsers import expat

    parser.StartDoctypeDeclHandler = _refuse          # type: ignore[attr-defined]
    parser.EntityDeclHandler = _refuse                # type: ignore[attr-defined]
    parser.UnparsedEntityDeclHandler = _refuse        # type: ignore[attr-defined]
    parser.ExternalEntityRefHandler = _refuse         # type: ignore[attr-defined]
    parser.NotationDeclHandler = _refuse              # type: ignore[attr-defined]
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)  # type: ignore[attr-defined]


def parse_xml(data: bytes, what: str = "document") -> ET.Element:
    """``data`` as an element tree (namespaced tags as ``{uri}local``),
    refusing any DOCTYPE, entity or notation. Raises :class:`Refused`."""
    if len(data) > MAX_MEMBER_BYTES:
        raise Refused(f"Part of that {what} is too large to read.")
    from xml.parsers import expat

    builder = ET.TreeBuilder()
    parser = expat.ParserCreate(namespace_separator="}")

    def tag(name: str) -> str:
        return "{" + name if "}" in name else name

    def start(name: str, attrs: dict[str, str]) -> None:
        builder.start(tag(name), {tag(k): v for k, v in attrs.items()})

    parser.StartElementHandler = start
    parser.EndElementHandler = lambda name: builder.end(tag(name))
    parser.CharacterDataHandler = builder.data
    parser.buffer_text = True
    _harden(parser)
    try:
        parser.Parse(data, True)
        root = builder.close()
    except _EntityRefused as e:
        raise Refused(f"That {what} has XML entity declarations, which Domovoi doesn't read.") from e
    except (expat.ExpatError, ValueError, AssertionError) as e:
        raise Refused(f"That {what} is damaged and couldn't be read.") from e
    if root is None:
        raise Refused(f"That {what} is damaged and couldn't be read.")
    return root


def check_xml(data: bytes, what: str = "document") -> None:
    """Raise :class:`Refused` if ``data`` declares a DOCTYPE, an entity or a
    notation, or isn't XML. Streams through expat without building a tree
    (for parts another library will read: openpyxl's sheets)."""
    from xml.parsers import expat

    parser = expat.ParserCreate()
    _harden(parser)
    try:
        parser.Parse(data, True)
    except _EntityRefused as e:
        raise Refused(f"That {what} has XML entity declarations, which Domovoi doesn't read.") from e
    except (expat.ExpatError, ValueError) as e:
        raise Refused(f"That {what} is damaged and couldn't be read.") from e


_DECLS = (b"<!doctype", b"<!entity")


def _looks_like_xml(data: bytes) -> bool:
    head = data[:64].lstrip(b"\xef\xbb\xbf \t\r\n")
    return (head.startswith(b"<") or data[:2] in (b"\xff\xfe", b"\xfe\xff")
            or data[:2] in (b"<\x00", b"\x00<"))


def check_member(name: str, data: bytes, what: str = "document") -> None:
    """Refuse a zip member that declares a DOCTYPE or an entity, whatever
    its name or encoding (review round 1: a workbook part named ``.bin``
    that openpyxl parses anyway). XML-looking bytes go through the refusing
    parser; anything else is searched for the declarations in UTF-8 and
    UTF-16, so a part no extension names as XML can't carry one either."""
    if _looks_like_xml(data):
        check_xml(data, what)
        return
    low = data.lower()
    for d in _DECLS:
        if d in low or d.decode().encode("utf-16-le") in low or d.decode().encode("utf-16-be") in low:
            raise Refused(f"That {what} has XML entity declarations, which Domovoi doesn't read.")

#: The most bytes one central-directory entry is allowed on average: its
#: 46-byte header plus a name, extra field and comment (a name is at most
#: NAME_MAX characters; 1,024 leaves room for the rest).
CD_BYTES_PER_ENTRY = 1024


def precheck_zip(path: Path | str, what: str = "document", *, max_members: int | None = None) -> tuple[int, int]:
    """Read only the END of the file at ``path`` and return
    ``(entry_count, central_directory_size)``, refusing, BEFORE anything
    parses the directory, a zip that claims more than ``max_members``
    entries (default :data:`MAX_MEMBERS`), a directory over
    ``max_members * CD_BYTES_PER_ENTRY`` bytes, a directory the file can't
    hold, fewer bytes than its own entries need (46 each), or no readable
    end record. Python's zipfile reads the whole directory into memory, so
    a few bytes of forged count would otherwise cost gigabytes.

    The figures come from zipfile's own end-record reader (the classic end
    record, and a ZIP64 record and locator whenever they are present, with
    or without a marker in the classic record), so what is checked is what
    the parser will use (R8F-FILES-1a)."""
    cap = MAX_MEMBERS if max_members is None else max_members
    damaged = Refused(f"That {what} is damaged and couldn't be read.")
    reader = getattr(zipfile, "_EndRecData", None)
    if reader is None:  # a Python whose zipfile changed: refuse, never guess
        raise damaged
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            endrec = reader(f)
    except (OSError, struct.error, zipfile.BadZipFile) as e:
        raise damaged from e
    if endrec is None:
        raise damaged
    count = int(endrec[zipfile._ECD_ENTRIES_TOTAL])
    cd_size = int(endrec[zipfile._ECD_SIZE])
    if count > cap or cd_size > cap * CD_BYTES_PER_ENTRY:
        raise TooManyParts(f"That {what} has too many parts inside it to be read safely.")
    if cd_size > size or count * 46 > cd_size:
        raise damaged
    return count, cd_size


class SafeZip:
    """A zip checked before anything in it is read (see the module doc)."""

    def __init__(self, path: Path | str, what: str = "document", *, limits: Limits | None = None,
                 allow_encrypted: bool = False, any_method: bool = False) -> None:
        #: Open a zip that holds a BZip2 or LZMA part, to look at its
        #: directory. Such a part still can't be read.
        self.any_method = any_method
        self.what = what
        self.path = Path(path)
        self.limits = limits
        self.allow_encrypted = allow_encrypted
        #: Whether any member is password-locked (only with ``allow_encrypted``).
        self.encrypted = False
        #: A ZipCrypto password that has read a whole member (its CRC matched).
        self._proven: bytes | None = None
        #: The declared size of everything in it, inflated.
        self.total = 0
        precheck_zip(path, what, max_members=(limits or document_limits()).max_members)
        try:
            self.zf = zipfile.ZipFile(str(path))
        # NotImplementedError: a zip format version it doesn't read (found
        # by fuzzing, 2026-11, as was zlib.error below).
        except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError) as e:
            raise Refused(f"That {what} is damaged and couldn't be read.") from e
        try:
            self._check()
        except BaseException:
            self.zf.close()
            raise

    def _check(self) -> None:
        lim = self.limits or document_limits()
        infos = self.zf.infolist()
        if len(infos) > lim.max_members:
            raise Refused(f"That {self.what} has too many parts inside it to be read safely.")
        total = 0
        for zi in infos:
            if zi.flag_bits & 0x1:
                if not self.allow_encrypted:
                    raise Refused(f"That {self.what} is encrypted. Save a copy without a password, then attach that.")
                if zi.flag_bits & 0x40:
                    raise Refused(f"That {self.what} uses a kind of encryption Domovoi doesn't read.")
                self.encrypted = True
            if not self.any_method and not bounded_method(zi):
                raise UnsupportedCompression(self.what)
            total += zi.file_size
            if total > lim.max_unzipped:
                size = (f"{lim.max_unzipped // 2 ** 30} GB" if lim.max_unzipped >= 2 ** 30
                        else f"{lim.max_unzipped // 2 ** 20} MB")
                raise Refused(f"That {self.what} unpacks to more than {size}, so Domovoi won't read it.")
            if zi.file_size > lim.ratio_floor and zi.file_size > lim.max_ratio * max(zi.compress_size, 1):
                raise Refused(f"That {self.what} looks like a zip bomb (a part inflates "
                              f"{zi.file_size // max(zi.compress_size, 1):,} times), so Domovoi won't read it.")
        self.total = total

    def member_path(self, zi: zipfile.ZipInfo) -> PurePosixPath | None:
        """Where member ``zi`` goes, relative to the folder it is extracted
        into; None for a member to skip (a folder entry, a link, a device
        or pipe). A name that would land outside that folder refuses the
        whole archive: no archive made for people does that."""
        name = zi.filename
        if "\x00" in name or len(name) > NAME_MAX:
            raise Refused(f"That {self.what} has a part with a name Domovoi won't write.")
        mode = (zi.external_attr >> 16) & 0xFFFF
        if mode and (stat.S_ISLNK(mode) or stat.S_ISCHR(mode) or stat.S_ISBLK(mode) or stat.S_ISFIFO(mode)
                     or stat.S_ISSOCK(mode)):
            return None
        norm = name.replace("\\", "/")
        if norm.startswith("/") or (len(norm) >= 2 and norm[1] == ":") or norm.startswith("//"):
            raise Refused(f"That {self.what} tries to put files outside the folder it unpacks into, "
                          f"so Domovoi won't open it.")
        parts = [p for p in norm.split("/") if p not in ("", ".")]
        if any(p == ".." for p in parts):
            raise Refused(f"That {self.what} tries to put files outside the folder it unpacks into, "
                          f"so Domovoi won't open it.")
        if not parts or zi.is_dir() or norm.endswith("/"):
            return None
        if any(len(p) > NAME_SEGMENT_MAX for p in parts):
            raise Refused(f"That {self.what} has a part with a name Domovoi won't write.")
        return PurePosixPath(*parts)

    def stream(self, zi: zipfile.ZipInfo, password: str | None = None) -> Iterator[bytes]:
        """Member ``zi``'s bytes, a chunk at a time, through a bounded
        stream: never more than its declared size (a size that lies is
        :class:`Refused` as it inflates). A locked member needs
        ``password``; a wrong one raises :class:`WrongPassword`.

        ZipCrypto checks one byte of the password, so about 1 wrong one in
        256 gets past it and only fails as the garbage is inflated or at the
        CRC. Such a failure is therefore a wrong password, unless the same
        password has already read a whole member of this zip."""
        from domovoi import zip_aes

        if not bounded_method(zi):
            raise UnsupportedCompression(self.what)
        cap = zi.file_size
        if zi.flag_bits & 0x1:
            if not self.allow_encrypted:
                raise Refused(f"That {self.what} is encrypted.")
            if not password:
                raise WrongPassword()
            if zi.compress_type == zip_aes.AES_METHOD:
                try:
                    yield from zip_aes.iter_aes_member(self.path, zi, password, cap=cap)
                except zip_aes.WrongPassword as e:
                    raise WrongPassword() from e
                except (zip_aes.Damaged, OSError) as e:
                    raise Refused(f"That {self.what} is damaged and couldn't be read.") from e
                return
        pwd = password.encode("utf-8") if (password and zi.flag_bits & 0x1) else None
        out = 0

        def garbled() -> Refused:
            if pwd is not None and pwd != self._proven:
                return WrongPassword()
            return Refused(f"That {self.what} is damaged and couldn't be read.")

        try:
            with self.zf.open(zi, pwd=pwd) as f:
                while True:
                    chunk = f.read(zip_aes.CHUNK)
                    if not chunk:
                        break
                    out += len(chunk)
                    if out > cap:
                        raise Refused(f"A part of that {self.what} unpacks to more than it says.")
                    yield chunk
            # An empty member proves nothing: any password past the one-byte
            # check reads it.
            if pwd is not None and out:
                self._proven = pwd
        except RuntimeError as e:
            # zipfile: "Bad password for file" (ZipCrypto's one-byte check).
            if "password" in str(e).lower():
                raise WrongPassword() from e
            raise Refused(f"That {self.what} is damaged and couldn't be read.") from e
        except (zipfile.BadZipFile, zlib.error) as e:
            raise garbled() from e
        except (OSError, EOFError, ValueError, NotImplementedError) as e:
            # EOFError: the file is cut short, whatever the password.
            raise Refused(f"That {self.what} is damaged and couldn't be read.") from e

    def names(self) -> list[str]:
        return self.zf.namelist()

    def has(self, name: str) -> bool:
        try:
            self.zf.getinfo(name)
            return True
        except KeyError:
            return False

    def read(self, name: str, cap: int | None = None) -> bytes:
        """Member ``name``, inflated a piece at a time (:func:`read_member`)."""
        cap = MAX_MEMBER_BYTES if cap is None else cap
        try:
            return read_member(self.zf, name, cap, self.what)
        except KeyError as e:
            raise Refused(f"That {self.what} is missing a part it needs.") from e
        except (zipfile.BadZipFile, OSError, EOFError, ValueError, NotImplementedError, zlib.error) as e:
            raise Refused(f"That {self.what} is damaged and couldn't be read.") from e

    def xml(self, name: str) -> ET.Element:
        return parse_xml(self.read(name), self.what)

    def xml_members(self) -> Iterator[str]:
        for n in self.zf.namelist():
            if n.lower().endswith((".xml", ".rels")):
                yield n

    def close(self) -> None:
        self.zf.close()

    def __enter__(self) -> "SafeZip":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
