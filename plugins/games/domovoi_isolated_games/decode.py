"""Decode one mail from a friend house's games hub.

Runs in core's decode-only container, once per mail (SDK 1.19 §3
``[isolated]``). Turns the bytes into a JSON value or raises to refuse
them. Core then checks the answer against the schema the hub registered
(``domovoi_plugin_games.link.contract.SCHEMA``), so this only has to make
the bytes into JSON safely: a size cap before and after decompression, no
NaN/Infinity, an object with a known version and type.

Wire format: one prefix byte, then the body.
  b"j" + UTF-8 JSON
  b"z" + zlib-compressed UTF-8 JSON
Must match ``contract.encode``.
"""

from __future__ import annotations

import json
import zlib

MAX_JSON = 64 * 1024          # core refuses bigger answers anyway
VERSIONS = (1,)
TYPES = frozenset({
    "hello", "invite", "invite_cancel", "join", "decline", "leave",
    "room", "act", "view", "error", "resync", "bye",
    "seed_commit", "seed_reveal", "deal_proof",
})


def _no_constants(name: str):
    raise ValueError(f"{name} is not JSON")


def main(payload: bytes, meta: dict):
    if not isinstance(payload, (bytes, bytearray)) or len(payload) < 3:
        raise ValueError("empty mail")
    kind, body = payload[:1], bytes(payload[1:])
    if kind == b"z":
        d = zlib.decompressobj()
        body = d.decompress(body, MAX_JSON + 1)
        if len(body) > MAX_JSON or d.unconsumed_tail:
            raise ValueError("mail too large once decompressed")
        if not d.eof:
            raise ValueError("truncated mail")
    elif kind != b"j":
        raise ValueError("unknown mail format")
    if len(body) > MAX_JSON:
        raise ValueError("mail too large")
    value = json.loads(body.decode("utf-8"), parse_constant=_no_constants)
    if not isinstance(value, dict):
        raise ValueError("mail is not an object")
    if value.get("v") not in VERSIONS or isinstance(value.get("v"), bool):
        raise ValueError("unsupported contract version")
    if value.get("t") not in TYPES:
        raise ValueError("unknown message type")
    return value
