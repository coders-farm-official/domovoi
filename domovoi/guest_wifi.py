"""The guest Wi-Fi card (1.6.0, plan item 7).

An admin sets the guest network's name, its security and its password in
Settings → Household → Guest Wi-Fi (V096 ``guest_wifi``, one row). The
house shows the card on a screen and prints it: the network name and the
password in words, and a standard ``WIFI:`` QR code a phone camera joins
from.

**The password.** Sealed at rest (:mod:`domovoi.secret_box`), opened only
to draw the card. It is never logged, never spoken (voice offers to print
or show the card instead: domovoi/handlers/guest_wifi.py), and never in an
open read: the card is a household read (the household token or an admin
session), or a screen an admin chose "Show on this screen" on (a random
key that browser keeps; only its sha256 is stored, ``guest_wifi_screens``),
or a room's screen for :data:`ROOM_SHOW_SEC` after someone in that room
asked for it by voice.

**Who sees it where** (the choice made for 1.6.0):

* household members: on Home, behind "Show the card" (folded, so it isn't
  on the screen for anyone walking past);
* a shared screen or a guest's browser: only where an admin chose "Show on
  this screen", and then open;
* a room's screen (a phone or tablet in room mode, a video satellite's
  kiosk): for two minutes after "show" by voice in that room.

**The QR code** follows the de-facto ``WIFI:`` format (ZXing's): ``T:``
``WPA`` for every password network (WPA, WPA2 and WPA3 personal all join
from it; it is what phone cameras read most widely) or ``nopass``, ``S:``
the name, ``P:`` the password, ``H:true`` for a hidden network; ``\\``,
``;``, ``,``, ``:`` and ``"`` escaped with a backslash, and a value that
reads as hex quoted, so a scanner doesn't take it for hex.
"""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
import time
from typing import Any

from sqlalchemy import text

from domovoi import secret_box

log = logging.getLogger(__name__)

PURPOSE = "guest_wifi.password"
SECURITY = ("WPA", "WPA2", "WPA3", "nopass")
SECURITY_LABELS = {"WPA": "WPA", "WPA2": "WPA2", "WPA3": "WPA3", "nopass": "Open (no password)"}
SSID_MAX_BYTES = 32
PASSWORD_MIN = 8          # WPA personal: 8 to 63 characters
PASSWORD_MAX = 63
#: How long a card asked for by voice stays on a room's screen.
ROOM_SHOW_SEC = 120.0
SCREEN_LABEL_MAX = 80
MAX_SCREENS = 50


class Invalid(ValueError):
    """``str()`` is a sentence for the admin."""


# ─── the QR payload ─────────────────────────────────────────────────────


_ESCAPE = re.compile(r'([\\;,:"])')
_HEX = re.compile(r"^[0-9A-Fa-f]+\Z")


def escape(value: str) -> str:
    """One ``WIFI:`` field value: the special characters backslashed, and a
    hex-looking value quoted (it would otherwise read as hex bytes)."""
    out = _ESCAPE.sub(r"\\\1", value)
    if _HEX.match(value) and len(value) % 2 == 0:
        out = '"' + out + '"'
    return out


def qr_type(security: str) -> str:
    return "nopass" if security == "nopass" else "WPA"


def payload(ssid: str, password: str | None, security: str, hidden: bool = False) -> str:
    """The ``WIFI:`` text a phone camera joins from."""
    parts = ["WIFI:T:%s;" % qr_type(security), "S:%s;" % escape(ssid)]
    if security != "nopass":
        parts.append("P:%s;" % escape(password or ""))
    if hidden:
        parts.append("H:true;")
    return "".join(parts) + ";"


def qr_rows(text_: str) -> list[str]:
    """The QR code's modules, one string per row (``#`` dark, ``.`` light),
    with no quiet zone: every screen draws it from these (domovoi/qr.py,
    the setup code's encoder)."""
    from domovoi.qr import QrCode

    return QrCode.encode_text(text_).text().splitlines()


# ─── checking what the admin typed ──────────────────────────────────────


def _no_controls(s: str) -> bool:
    return not any(ord(ch) < 32 or ord(ch) == 127 for ch in s)


def check(ssid: Any, security: Any, password: Any, *, have_password: bool) -> tuple[str, str, str | None]:
    """``(ssid, security, password)`` as they are kept, or :class:`Invalid`.
    ``password`` None keeps the password already saved (``have_password``
    says whether there is one)."""
    if not isinstance(ssid, str) or not ssid.strip():
        raise Invalid("Type the network's name.")
    ssid = ssid.strip()
    if len(ssid.encode("utf-8")) > SSID_MAX_BYTES:
        raise Invalid("A network name is at most 32 letters long.")
    if not _no_controls(ssid):
        raise Invalid("The network name has a character a phone can't join with.")
    if security not in SECURITY:
        raise Invalid("Pick the network's security.")
    if security == "nopass":
        return ssid, security, None
    if password is None:
        if not have_password:
            raise Invalid("Type the network's password.")
        return ssid, security, None
    if not isinstance(password, str) or not password:
        raise Invalid("Type the network's password.")
    if not _no_controls(password):
        raise Invalid("The password has a character a phone can't join with.")
    if len(password) < PASSWORD_MIN or len(password) > PASSWORD_MAX:
        raise Invalid("A Wi-Fi password is 8 to 63 characters long.")
    return ssid, security, password


# ─── storage ────────────────────────────────────────────────────────────


async def _row(s: Any) -> Any:
    return (await s.execute(text(
        "SELECT ssid, security, hidden, password_sealed, updated_at FROM guest_wifi WHERE id = 1"))).first()


async def configured() -> bool:
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        return (await _row(s)) is not None


async def summary() -> dict[str, Any] | None:
    """What is set, without the password (the voice handler's question)."""
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        row = await _row(s)
    if row is None:
        return None
    return {"ssid": row[0], "security": row[1], "hidden": bool(row[2]), "has_password": row[3] is not None}


async def card() -> dict[str, Any] | None:
    """The whole card, password and QR included: for a caller already
    allowed to see it. None when no guest network is set."""
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        row = await _row(s)
    if row is None:
        return None
    ssid, security, hidden = row[0], row[1], bool(row[2])
    password = None
    if security != "nopass":
        try:
            password = secret_box.open_sealed(row[3], PURPOSE)
        except secret_box.SecretBoxError as e:
            # The key file went missing or changed (a restore without
            # ~/.domovoi): say so, never the value.
            log.warning("guest wifi: the saved password can't be opened (%s)", e)
            return {"ssid": ssid, "security": security, "security_label": SECURITY_LABELS[security],
                    "hidden": hidden, "password": None, "broken": True, "qr_text": None, "qr": None,
                    "updated_at": row[4].isoformat() if row[4] else None}
    qr_text = payload(ssid, password, security, hidden)
    return {
        "ssid": ssid, "security": security, "security_label": SECURITY_LABELS[security], "hidden": hidden,
        "password": password, "broken": False, "qr_text": qr_text, "qr": qr_rows(qr_text),
        "updated_at": row[4].isoformat() if row[4] else None,
    }


async def save(ssid: Any, security: Any, password: Any, hidden: Any = False) -> None:
    """Set the guest network (admin). ``password`` None keeps the saved one."""
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        row = await _row(s)
        have = row is not None and row[3] is not None
        ssid, security, password = check(ssid, security, password, have_password=have)
        if security == "nopass":
            sealed: bytes | None = None
            keep = False
        elif password is None:
            sealed, keep = None, True
        else:
            sealed, keep = secret_box.seal(password, PURPOSE), False
        await s.execute(text(
            "INSERT INTO guest_wifi (id, ssid, security, hidden, password_sealed, updated_at) "
            "VALUES (1, :ssid, :sec, :hidden, :sealed, now()) "
            "ON CONFLICT (id) DO UPDATE SET ssid = EXCLUDED.ssid, security = EXCLUDED.security, "
            "hidden = EXCLUDED.hidden, password_sealed = CASE WHEN :keep THEN guest_wifi.password_sealed "
            "ELSE EXCLUDED.password_sealed END, updated_at = now()"),
            {"ssid": ssid, "sec": security, "hidden": bool(hidden), "sealed": sealed, "keep": keep})
        await s.commit()


async def clear() -> None:
    """Forget the guest network, and every screen showing it."""
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        await s.execute(text("DELETE FROM guest_wifi"))
        await s.execute(text("DELETE FROM guest_wifi_screens"))
        await s.commit()
    _ROOMS.clear()


# ─── screens an admin chose ─────────────────────────────────────────────


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{32,64}\Z")


async def add_screen(label: str) -> dict[str, Any]:
    """A new screen key (shown once, kept by that browser)."""
    from domovoi.db.session import session_scope

    label = " ".join(str(label or "").split())[:SCREEN_LABEL_MAX] or "A screen"
    key = secrets.token_urlsafe(32)
    async with session_scope() as s:
        n = (await s.execute(text("SELECT count(*) FROM guest_wifi_screens"))).scalar_one()
        if n >= MAX_SCREENS:
            raise Invalid("That's as many screens as can show the card. Stop showing it on one first.")
        sid = (await s.execute(text(
            "INSERT INTO guest_wifi_screens (key_hash, label) VALUES (:h, :l) RETURNING id"),
            {"h": _hash(key), "l": label})).scalar_one()
        await s.commit()
    return {"id": int(sid), "label": label, "key": key}


async def list_screens() -> list[dict[str, Any]]:
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        rows = (await s.execute(text(
            "SELECT id, label, created_at, last_seen_at FROM guest_wifi_screens ORDER BY id"))).all()
    return [{"id": int(r[0]), "label": r[1], "created_at": r[2].isoformat() if r[2] else None,
             "last_seen_at": r[3].isoformat() if r[3] else None} for r in rows]


async def remove_screen(screen_id: int) -> bool:
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        n = (await s.execute(text("DELETE FROM guest_wifi_screens WHERE id = :i"), {"i": screen_id})).rowcount
        await s.commit()
    return bool(n)


async def screen_allowed(key: str | None) -> bool:
    """Whether ``key`` is a screen an admin chose (and note it was seen)."""
    if not key or not _KEY_RE.match(key):
        return False
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        n = (await s.execute(text(
            "UPDATE guest_wifi_screens SET last_seen_at = now() WHERE key_hash = :h"),
            {"h": _hash(key)})).rowcount
        await s.commit()
    return bool(n)


# ─── a room's screen, after "show" by voice ─────────────────────────────

#: room id -> when the card comes off its screen (monotonic). In this
#: process only: a restart takes the card off every screen.
_ROOMS: dict[str, float] = {}


def show_in_room(app: Any, room_id: str, *, clock: Any = time.monotonic) -> None:
    _ROOMS[room_id] = clock() + ROOM_SHOW_SEC
    _poke(app, room_id)


def hide_in_room(app: Any, room_id: str) -> None:
    if _ROOMS.pop(room_id, None) is not None:
        _poke(app, room_id)


def shown_in_room(room_id: str, *, clock: Any = time.monotonic) -> float | None:
    """Seconds the card has left on ``room_id``'s screen, or None."""
    until = _ROOMS.get(room_id)
    if until is None:
        return None
    left = until - clock()
    if left <= 0:
        _ROOMS.pop(room_id, None)
        return None
    return left


def _poke(app: Any, room_id: str) -> None:
    from domovoi import room_media

    for sess in room_media.room_displays(app, room_id):
        feed = getattr(sess, "room_display", None)
        if feed is not None:
            try:
                feed.poke()
            except Exception:  # noqa: BLE001 — the next frame carries it anyway
                pass


async def frame_part(room_id: str) -> dict[str, Any] | None:
    """The ``room_display`` frame's ``guest_wifi`` part (domovoi/room_display.py):
    the card while it is shown in the room, else None."""
    left = shown_in_room(room_id)
    if left is None:
        return None
    c = await card()
    if c is None or c.get("broken"):
        return None
    return {"ssid": c["ssid"], "password": c["password"], "security": c["security"],
            "security_label": c["security_label"], "qr_text": c["qr_text"], "qr": c["qr"],
            "expires_in_ms": int(left * 1000)}
