"""Comment-preserving surgical merge of edits into a satellite
``config.toml``.

The web dashboard's per-satellite Settings tab sends a flat dict of
``{"section.key": value}`` edits. ``tomllib`` can read TOML but not write
it, and a ``tomli_w`` round-trip would discard every comment in the
hand-documented config. So we edit the file as text: for each
``section.key`` we rewrite (or uncomment, or append) just that one line,
leaving every other line — comments, blank lines, unedited keys — exactly
as it was.

Pure and dependency-free so it can be unit-tested without the rest of the
satellite client.
"""

from __future__ import annotations

import re

_SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*\Z")
#: A key this module edits: ``section.key``, lower-case ASCII, nothing
#: around it. Anything else is refused: a key with a space in it matched
#: the line of a different key (``"satellite.server_fingerprint "`` rewrote
#: the pin), which is how a set_config frame re-pinned a satellite.
_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}\.[a-z][a-z0-9_]{0,40}\Z")


def _key_line_re(key: str) -> re.Pattern[str]:
    # Matches `key =` or a commented `# key =` at line start (any indent),
    # capturing the indent so we can preserve it when rewriting.
    return re.compile(r"^(\s*)#?\s*" + re.escape(key) + r"\s*=")


#: Characters some reader takes as the end of a line: every C0 control
#: (LF, CR, VT, FF and NUL among them), DEL, the C1 controls (U+0085 NEL
#: among them) and the Unicode line and paragraph separators. Python's
#: ``str.splitlines`` breaks on U+0085, U+2028 and U+2029 as well as on
#: ``\n``, so a value holding one was written as one line and read back as
#: several, and a second edit of the same key left the rest standing as
#: keys of their own (security review round 7, R7-SATROOT-3).
_LINE_BREAKING = re.compile("[\x00-\x1f\x7f-\x9f  ]")


def line_breaking_character(text: str) -> str | None:
    """The first character in ``text`` that may not be in a config value
    (:data:`_LINE_BREAKING`), as ``U+XXXX``, or None."""
    m = _LINE_BREAKING.search(text)
    return None if m is None else f"U+{ord(m.group()):04X}"


def _format_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    s = str(value)
    bad = line_breaking_character(s)
    if bad is not None:
        raise ValueError(f"a config value may not carry control or line-breaking characters ({bad})")
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def apply_changes(toml_text: str, changes: dict[str, object]) -> str:
    """Return ``toml_text`` with ``changes`` ({"section.key": value})
    applied. An existing (or commented-out) ``key`` line in its section is
    rewritten in place; a missing key is appended to its section; a missing
    section is appended at the end. Everything else is preserved verbatim."""
    by_section: dict[str, dict[str, object]] = {}
    for dotted, val in changes.items():
        if not isinstance(dotted, str) or not _KEY_RE.fullmatch(dotted):
            raise ValueError(f"not a section.key this file can be edited by: {dotted!r}")
        section, _, key = dotted.partition(".")
        by_section.setdefault(section, {})[key] = val

    # Split into a leading preamble block (name=None) + one block per
    # [section], each block carrying its own lines (header included).
    # On "\n" only, never str.splitlines: that also breaks on U+0085,
    # U+2028 and U+2029, which TOML keeps inside a string, so one line of
    # the file would become several here (R7-SATROOT-3). A "\r" before the
    # "\n" stays on its line (the section and key patterns allow it).
    body = toml_text[:-1] if toml_text.endswith("\n") else toml_text
    blocks: list[dict] = [{"name": None, "lines": []}]
    for line in (body.split("\n") if body else []):
        m = _SECTION_RE.match(line)
        if m:
            blocks.append({"name": m.group(1).strip(), "lines": [line]})
        else:
            blocks[-1]["lines"].append(line)

    for section, kv in by_section.items():
        block = next((b for b in blocks if b["name"] == section), None)
        if block is None:
            # Blank line before a brand-new section header for readability.
            block = {"name": section, "lines": ["", f"[{section}]"]}
            blocks.append(block)
        for key, val in kv.items():
            kre = _key_line_re(key)
            for i, line in enumerate(block["lines"]):
                m = kre.match(line)
                if m:
                    block["lines"][i] = f"{m.group(1)}{key} = {_format_value(val)}"
                    break
            else:
                block["lines"].append(f"{key} = {_format_value(val)}")

    out: list[str] = []
    for b in blocks:
        out.extend(b["lines"])
    text = "\n".join(out)
    return text + "\n" if not text.endswith("\n") else text
