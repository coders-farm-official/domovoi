"""Named client devices — ``/api/devices``.

Every client already mints a stable per-install id for resume positions
(``browser-xxxx`` in localStorage, ``android-xxxx`` in DataStore). What it
never had was a NAME, which two features now need: the room queue's "added
by <device>" tag, and the admin blocklist that can take queue editing away
from a named device.

So a client introduces itself once per session: ``POST /register`` upserts
its row, seeding ``name`` from whatever the client can tell about itself
("Chrome on Windows", "Pixel 8") and refreshing ``last_seen_at``. The name
is editable afterwards — by the device itself, or by an admin from the
roster.

**Trust posture.** Registration and rename are DEVICE tier (REV-1): a valid
``X-Device-Token`` or an admin Bearer, with the pre-setup LAN grace kept so a
fresh install can introduce itself before an admin password exists. WITHIN
the household a device id is still SELF-ASSERTED: nothing stops one paired
client claiming another's id. That is why :mod:`web.backend.api.music_queue`
describes its blocklist as household policy rather than a security boundary,
and why renaming can't be used to escape a block (blocks match the id as well
as the name). What the credential changed is who gets as far as asserting an
id at all. Listing the roster is admin-gated, because it's an inventory of
who's on the network.

**Shared screens.** An admin can mark a device as a shared screen (the
kitchen tablet): ``PATCH /{device_id}/shared-screen`` at ADMIN tier, NOT the
device tier the rename takes, so a device cannot un-share itself through
this route. Every device answer carries ``shared_screen``, the device's own
registration included, which is how the dashboard knows to leave personal
content off Home and off its launchers. Presentational, and thin:

* what Home hides on a shared screen (calendar titles and locations, a
  reminder's text, problem rows) is readable with NO credential at all,
  and Home never masks a browser that can't register, a private window on
  the tablet itself included;
* the flag hangs off the SELF-ASSERTED device id above, kept in the
  browser's own storage: clearing it, or registering under a fresh id,
  gives an unmarked device — ``register`` upserts any valid id and never
  touches the flag;
* the tablet holds the household token, so it can read any device-tier
  page too.

Enforcement would take a restricted display pairing of its own (V014).

**Whose device this is** (``devices.owner_person_id``, V035; "claim a
person", Up next P1, owner decisions 2026-11-12). A phone or browser can
say "this is me" for a person on the People page (and in the apps): from
then on what it plays is that person's listening history, and later their
favourites. Because a claimed device may also CLEAR its person's listening
history (web/backend/api/music_listens.py), a claim is not free-for-all.
The rules (:func:`claim_decision`, the only place they live; also applied,
quietly, to the ``owner_person_id`` the Android app sends with its
registration):

* an ADMIN (Bearer, or a box before setup) may set or clear any device's
  person, except on a shared screen; that wipes the device's claim key
  (below) — except an admin's own browser saying "this is me", which gets
  one like any device;
* a SHARED SCREEN is nobody's: it cannot be claimed (409), by an admin
  either — unmark it first; marking a device shared drops its person and
  key;
* otherwise only the device ITSELF may change whose it is (the id in the
  path is the id the caller names itself by: the registration cookie,
  ``X-Device-Id``, ``X-Domovoi-Device-Id`` or ``?device_id=``), and:

  * claiming a person nobody has claimed yet, from nobody, is allowed;
  * claiming a person another device has already claimed needs an admin
    (403, which the dashboard answers with the sign-in prompt) — so a
    second phone of the same person takes an admin's yes once;
  * anything a CLAIMED device does about its claim — let go, switch to
    someone unclaimed, or claim the same person again (a new key) — acts
    as its person, so it must present its claim key (below); a claim from
    before keys (V035, or one an admin set) holds none, and may only say
    "this is me" again for the same person, which mints one;
  * changing ANOTHER device's person (claiming or releasing) needs an
    admin.

**The claim key** (review 2026-11-12). A device id is self-asserted, so a
claim alone can't prove a request comes from the claiming device. When the
device itself claims successfully (``PUT /{device_id}/person``, or a
registration that changes its person), the answer carries ``claim_key``
once — 32 random bytes, url-safe — and only its SHA-256 is stored
(``devices.claim_key_hash``, V051). Acting as the person — clearing their
listening history, switching or releasing the claim, later their
favourites — needs the key in ``X-Domovoi-Claim-Key``, compared in constant
time (an admin skips the check). A re-claim issues a new key; an admin
setting or clearing the person, marking the device shared, or the device
releasing its claim wipes it. A plain registration (an app start) never
touches it.

A guest (no household credential) never gets this far: the route is device
tier. Who can still act as a person: whoever holds that device's key
(it sits in the browser's storage or the app's), and anyone who claims a
person nobody has claimed yet, ten minutes later (music_listens.py) —
docs/SECURITY_PRIVACY.md, "Whose phone or browser this is".
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import text

from domovoi.admin_auth import (
    check_admin_request,
    require_admin_mutation,
    require_admin_read,
    require_device,
)
from domovoi import chat_access, house_id
from web.backend.db import session_scope

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/devices", tags=["devices"])

DEVICE = [Depends(require_device)]

# Device ids are minted by clients, so the server decides what shape it will
# store: a conservative slug charset keeps them safe to echo into toasts and
# log lines, and bounds the column.
_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{2,63}\Z")

# A name is displayed in the queue and matched by the blocklist. Collapse
# whitespace so " Kitchen  iPad " and "Kitchen iPad" can't become two
# different block targets.
_MAX_NAME = 60


class DeviceRegistration(BaseModel):
    device_id: str = Field(..., min_length=3, max_length=64)
    # Optional on purpose: a returning device keeps the name it (or an
    # admin) already set, so a client that sends its platform default on
    # every boot can't stomp a rename. Only the first registration seeds it.
    name: str | None = Field(default=None, max_length=_MAX_NAME)
    platform: str | None = Field(default=None, max_length=32)
    user_agent: str | None = Field(default=None, max_length=400)
    # "This phone belongs to" (V035): the person (people.id) the app's
    # Settings names. Whose listens, mixes, drafts and calendars a device's
    # are, and where a voice photo search's results may be sent. Only
    # applied when SENT (null clears it; leaving it
    # out keeps it): a browser, or an app from before, never touches it. An
    # id no person has is stored as nobody. Self-asserted like the rest of
    # the row.
    owner_person_id: int | None = Field(default=None, ge=1)
    # "I keep a device key" (private chats, 1.5.0): a client that stores
    # the key it is answered with (an app from 1.5.0 on, in its secure
    # storage; the dashboard, which gets it as an HttpOnly cookie) says so,
    # and only then is a key minted for a row that has none. An app from
    # before 1.5.0 never asks, so its row stays keyless until the updated
    # app registers: no key is minted that nobody keeps, and its chats come
    # back to it then, without pairing again.
    want_device_key: bool = False


class DeviceRename(BaseModel):
    name: str = Field(..., min_length=1, max_length=_MAX_NAME)


class DevicePerson(BaseModel):
    # The person this device is ("this is me"), or null: nobody in
    # particular (the household). Rules: claim_decision.
    person_id: int | None = Field(default=None, ge=1)


class DeviceSharedScreen(BaseModel):
    shared_screen: bool


class Device(BaseModel):
    device_id: str
    name: str
    platform: str | None = None
    user_agent: str | None = None
    first_seen_at: Any = None
    last_seen_at: Any = None
    # An admin marked this device a shared screen (V014): the dashboard's
    # Home page shows a shared-screen view on it. False on a database that
    # has not had V014 yet.
    shared_screen: bool = False
    # The person this device says it is (V035, claimed on the People page
    # or in the app), with their current name; null for nobody in
    # particular. What the browser player's "listening as" starts from.
    owner_person_id: int | None = None
    owner_person_name: str | None = None
    # When this device last said "this is me" itself (it holds a claim key
    # since then); null after an admin set its person, or for nobody.
    owner_claimed_at: Any = None
    # True while this device's sign-in is confirmed (V133): its person's new
    # chats are listed on it, and the ones it makes follow them. False for
    # an unconfirmed sign-in, nobody, a shared screen or a keyless device.
    chats_follow: bool = False
    # The claim key, ONLY in the answer to the claim that minted it: the
    # device keeps it and sends it as X-Domovoi-Claim-Key to act as its
    # person. The server keeps its SHA-256 alone and never shows it again.
    claim_key: str | None = None
    # The DEVICE key (V086, private chats), ONLY in the registration answer
    # that minted it: the first registration of a row that has none. The
    # app keeps it in its secure storage and sends it as
    # X-Domovoi-Device-Key; a browser gets it as the HttpOnly
    # domovoi-device-key cookie as well. Only its SHA-256 is stored, and a
    # row that has one is never given another.
    device_key: str | None = None
    # Whether the key this registration presented is this row's. False on
    # a row that has a key means the caller lost it: it should start over
    # under a new device id (its private chats stay, for the admins).
    # Null on a database without V086.
    device_key_ok: bool | None = None
    # A first device key that needs a yes (review round 7, R7-CHAT-1): the
    # row already has a person, or owns chats, so the household token alone
    # doesn't mint it. ``{reason: "person" | "chats", person_id,
    # person_name, approval: {available}, request: {id, status,
    # expires_at, match_code} | null}``; ``device_key`` and
    # ``device_key_ok`` are null then, and the client works keyless (shared
    # chats only) until one of the person's devices or an admin says yes
    # (``POST /api/devices/{device_id}/claim-requests`` with ``kind:
    # "device_key"``). Null otherwise.
    device_key_pending: dict[str, Any] | None = None
    # ``"full"`` in the answer to a change that took this device AWAY from
    # a person ("This is not me", or a switch): its former owner's private
    # chats and other personal things are hidden on it now, so the client
    # clears what it shows and reloads in full (CLAIM-APPROVAL.md,
    # "Unclaiming"). Null otherwise.
    refresh: str | None = None
    # True when this change ended an admin sign-in on the device (owner
    # decision 2026-11-30: not for the first claim of a device that was
    # nobody's): its phone admin grant is gone, and when the device made
    # the change itself, the admin session it presented. The client drops
    # its admin token and the reload window too. Null otherwise.
    admin_ended: bool | None = None


def _clean_name(raw: str | None) -> str | None:
    if raw is None:
        return None
    collapsed = " ".join(raw.split())
    return collapsed[:_MAX_NAME] or None


# ─── The id the server hands back to the browser ─────────────────────────────
#
# A cookie, set by the server on every registration, carrying nothing but the
# id the client just told us. It is NOT a credential: it confers no access, it
# is not checked for authenticity, and losing it only means the caller goes
# back to being anonymous. Its whole job is to make a browser CARRY ITS NAME on
# requests whose body does not mention it.
#
# That is what the per-device files block needed. Every ``/api/documents`` save
# takes ``device_id`` in the body as an optional field, no client sends it, and
# so a tablet an admin had blocked in Settings kept saving through that door by
# doing nothing at all. Requiring the field would 422 every Save in the
# dashboard and in the app. A cookie the SERVER sets asks the client for
# nothing: the dashboard already calls ``POST /api/devices/register`` on every
# load (web/static/index.html, in bootstrap()), and from then on the browser
# repeats the id on every request it makes, including the five documents saves.
#
# ``httponly`` because no page script has any reason to read it — the id is
# already in localStorage, where the client minted it. ``samesite=lax`` rather
# than the admin cookie's ``strict``: this value can only ever NARROW what a
# caller may do, so the failure to avoid is the cookie not arriving, and Lax
# arrives in every case Strict does plus the first navigation. No ``secure``,
# for the same reason the session cookie has none — v1 runs over plain LAN
# HTTP, and a Secure cookie would simply never be sent.
DEVICE_ID_COOKIE = "domovoi-device-id"

# Chrome caps cookie lifetime at 400 days; asking for more just gets trimmed.
DEVICE_ID_COOKIE_MAX_AGE_SEC = 400 * 86400


def valid_device_id(raw: str | None) -> str | None:
    """``raw`` if it is a well-formed device id, else ``None``.

    The non-raising twin of :func:`_validate_id`, for the callers that are
    READING an id out of a request (a cookie, a header, a query string)
    rather than being told one. A malformed value there means "this caller
    did not identify itself", never "400" — an old cookie must not be able
    to turn a legitimate save into an error.
    """
    if not raw:
        return None
    ident = raw.strip()
    return ident if _DEVICE_ID_RE.match(ident) else None


def _remember_device(response: Response, ident: str) -> None:
    """Hand the id back as :data:`DEVICE_ID_COOKIE` so the browser repeats
    it on requests that have nowhere to put it."""
    response.set_cookie(
        house_id.cookie_name(DEVICE_ID_COOKIE),
        ident,
        max_age=DEVICE_ID_COOKIE_MAX_AGE_SEC,
        httponly=True,
        samesite="lax",
        path="/",
    )


def _validate_id(device_id: str) -> str:
    ident = device_id.strip()
    if not _DEVICE_ID_RE.match(ident):
        raise HTTPException(
            status_code=400,
            detail=(
                "device_id must be 3–64 chars of letters, digits, dot, "
                "underscore, colon or hyphen"
            ),
        )
    return ident


def _owner_of(r: Any) -> int | None:
    return int(r[7]) if r is not None and len(r) > 7 and r[7] is not None else None


def _row_to_device(r: Any) -> Device:
    return Device(
        device_id=r[0], name=r[1], platform=r[2], user_agent=r[3],
        first_seen_at=r[4], last_seen_at=r[5], shared_screen=bool(r[6]),
        owner_person_id=int(r[7]) if len(r) > 7 and r[7] is not None else None,
        owner_person_name=r[8] if len(r) > 8 else None,
        owner_claimed_at=r[9] if len(r) > 9 else None,
        chats_follow=bool(r[10]) if len(r) > 10 else False,
    )


_BASE_COLUMNS = "device_id, name, platform, user_agent, first_seen_at, last_seen_at"

# Whether `devices` has V014's `shared_screen` column. Registration is on the
# path EVERY dashboard load takes, so a web process started against a
# database Flyway has not caught up with must keep registering devices, not
# 500 — the same tolerance repositories.py extends to V011. Only a positive
# answer is cached: once the migration lands, the next request sees the
# column without a restart.
_HAS_SHARED_SCREEN = False


async def _has_shared_screen(s: Any) -> bool:
    global _HAS_SHARED_SCREEN
    if not _HAS_SHARED_SCREEN:
        row = (
            await s.execute(
                text(
                    """
                    SELECT 1 FROM information_schema.columns
                    WHERE table_schema = current_schema()
                      AND table_name = 'devices'
                      AND column_name = 'shared_screen'
                    """
                )
            )
        ).first()
        _HAS_SHARED_SCREEN = row is not None
    return _HAS_SHARED_SCREEN


_HAS_OWNER = False


async def _has_owner(s: Any) -> bool:
    """Whether V035's ``owner_person_id`` is there (cached once it is)."""
    global _HAS_OWNER
    if not _HAS_OWNER:
        row = (
            await s.execute(
                text(
                    """
                    SELECT 1 FROM information_schema.columns
                    WHERE table_schema = current_schema()
                      AND table_name = 'devices'
                      AND column_name = 'owner_person_id'
                    """
                )
            )
        ).first()
        _HAS_OWNER = row is not None
    return _HAS_OWNER


_HAS_CLAIM_KEYS = False


async def _has_claim_keys(s: Any) -> bool:
    """Whether V051's ``claim_key_hash`` / ``owner_claimed_at`` are there
    (cached once they are). Without them a device registers as before and
    no claim can be made (503)."""
    global _HAS_CLAIM_KEYS
    if not _HAS_CLAIM_KEYS:
        row = (
            await s.execute(
                text(
                    """
                    SELECT 1 FROM information_schema.columns
                    WHERE table_schema = current_schema()
                      AND table_name = 'devices'
                      AND column_name = 'claim_key_hash'
                    """
                )
            )
        ).first()
        _HAS_CLAIM_KEYS = row is not None
    return _HAS_CLAIM_KEYS


async def _columns(s: Any) -> str:
    """The select / RETURNING list for a :class:`Device`, ``shared_screen``
    last — read as FALSE until V014 is applied."""
    flag = "shared_screen" if await _has_shared_screen(s) else "FALSE AS shared_screen"
    owner = (
        "owner_person_id, "
        "(SELECT p.name FROM people p WHERE p.id = devices.owner_person_id) AS owner_person_name, "
        + ("owner_claimed_at" if await _has_claim_keys(s) else "NULL AS owner_claimed_at")
        if await _has_owner(s)
        else "NULL AS owner_person_id, NULL AS owner_person_name, NULL AS owner_claimed_at"
    )
    # CONFIRMED_SQL names the row ``d``; here it is the row's own columns
    # (a subquery in a RETURNING list would read the row as it was).
    follow = (
        f"COALESCE({chat_access.CONFIRMED_SQL.replace('d.', 'devices.')}, false) AS chats_follow"
        if await chat_access.has_follow_columns(s) else "FALSE AS chats_follow"
    )
    return f"{_BASE_COLUMNS}, {flag}, {owner}, {follow}"


# ─── Whose device this is: the claim rules ───────────────────────────────


def caller_device(request: Request) -> str | None:
    """The id the caller names itself by: the registration cookie,
    ``X-Device-Id``, ``?device_id=`` (files.caller_device_id), then the
    ``X-Domovoi-Device-Id`` header the dashboard puts on every call.
    Self-asserted, like every device id."""
    # Inside the call: files imports music, which imports this module's
    # neighbours at import time.
    from web.backend.api import files as files_api

    return files_api.caller_device_id(request, None) or valid_device_id(
        request.headers.get("X-Domovoi-Device-Id")
    )


@dataclass
class CallerDevice:
    """The caller's own device row, as :func:`caller_device_row` found it.
    ``proof``:

    * ``"device_key"``: the request presented this device's key (V086);
    * ``"claim_key"``: a keyed device named by its id, with its claim key
      (an app from before 1.5.0, which never kept the device key);
    * ``"asserted"``: a device that holds no device key, named by its id,
      as before 1.5.0;
    * ``"unproven"``: a keyed device named by its id alone. Only a claim
      check looks at it (to say why it is refused); :attr:`trusted` is
      false, so nothing is done for it."""

    device_id: str
    owner_person_id: int | None
    shared_screen: bool
    owner_claimed_at: Any
    claim_key_hash: str | None
    proof: str

    @property
    def trusted(self) -> bool:
        return self.proof != "unproven"


async def caller_device_row(
    s: Any, request: Request, body_device_id: str | None = None,
) -> CallerDevice | None:
    """THE CALLER'S device, for every "my" read or write that acts for
    ``devices.owner_person_id`` (whose listens, mixes, drafts, faces, up
    next; and, from main, chat memory): design-notes PRIVATE-CHATS.md, "My
    surfaces".

    1. The device KEY the request presents (``X-Domovoi-Device-Key`` or
       the HttpOnly cookie; domovoi/chat_access.py): that device, proven.
    2. Otherwise the self-asserted id (body, ``X-Device-Id``,
       ``?device_id=``, the registration cookie, ``X-Domovoi-Device-Id``),
       but ONLY when that row holds no key (a device from before 1.5.0
       keeps working as it did), or presents its claim key (an app from
       before 1.5.0 whose row was given a key it didn't keep). A keyed row
       named by its id alone comes back ``"unproven"``: never trusted.

    None for no device at all, and on a database without the rows."""
    owner = "owner_person_id" if await _has_owner(s) else "NULL"
    claimed = "owner_claimed_at, claim_key_hash" if await _has_claim_keys(s) else "NULL, NULL"
    flag = "shared_screen" if await _has_shared_screen(s) else "FALSE"
    cols = f"device_id, {owner}, COALESCE({flag}, false), {claimed}"
    # The device key it presents, or the device a request the away bridge
    # built for a phone's turn names (chat_access.request_device).
    found = await chat_access.request_device(s, request)
    if found is not None:
        row = (await s.execute(text(f"SELECT {cols} FROM devices WHERE device_id = :d"),
                               {"d": found[0]})).first()
        return CallerDevice(row[0], row[1], bool(row[2]), row[3], row[4], "device_key") if row else None
    from web.backend.api import files as files_api

    asserted = files_api.caller_device_id(request, body_device_id) or caller_device(request)
    if not asserted:
        return None
    keyed = "device_key_hash IS NOT NULL" if await chat_access.has_device_keys(s) else "FALSE"
    row = (await s.execute(text(f"SELECT {cols}, {keyed} FROM devices WHERE device_id = :d"),
                           {"d": asserted})).first()
    if row is None:
        return None
    if not row[5]:
        proof = "asserted"
    elif claim_key_matches(row[4], presented_claim_key(request)):
        proof = "claim_key"
    else:
        proof = "unproven"
    return CallerDevice(row[0], row[1], bool(row[2]), row[3], row[4], proof)


def proves_claim(device: CallerDevice | None, request: Request) -> bool:
    """Whether this request proves it is the device that said "this is me"
    for its person. The device KEY with a self-made claim
    (``owner_claimed_at`` is set only by a claim that minted a claim key,
    and cleared when an admin changes the person) proves it; so does the
    claim key itself (``X-Domovoi-Claim-Key``), which apps from before
    1.5.0 send. The two say the same thing: the device key replaces the
    claim key, which stays accepted for those apps."""
    if device is None:
        return False
    if device.proof == "device_key" and device.owner_claimed_at is not None:
        return True
    return claim_key_matches(device.claim_key_hash, presented_claim_key(request))


async def caller_is_admin(request: Request) -> bool:
    """A live admin Bearer, or a box nobody has claimed yet (everything is
    the household's before setup). The dashboard cookie alone is not: it
    renders state and never authorizes a change."""
    return await check_admin_request(request) in ("ok", "pre-setup")


SHARED_SCREEN_CLAIM_DETAIL = (
    "this is a shared screen, so it is the whole household's and can't be "
    "anyone's. An admin can unmark it in Settings → Phones & browsers first."
)

SHARED_SCREEN_ADMIN_DETAIL = (
    "this is a shared screen, so it is the whole household's and can't be "
    "anyone's. Unmark it in Settings → Phones & browsers first."
)

#: The header a device proves its claim with (the key it was handed when it
#: said "this is me"). Never logged, never forwarded to the core.
CLAIM_KEY_HEADER = "X-Domovoi-Claim-Key"

RECLAIM_DETAIL = (
    "this phone or browser said it was {name}'s before claims had keys: "
    "say \"this is me\" again on {name}'s People page first"
)
WRONG_KEY_DETAIL = (
    "this phone or browser can't prove it is {name}'s (its claim key is "
    "missing or out of date). An admin can change it, or set it to nobody so "
    "it can say \"this is me\" again."
)


def claim_key_hash(key: str) -> str:
    """What is stored of a claim key: its SHA-256, hex."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def presented_claim_key(request: Request) -> str | None:
    raw = (request.headers.get(CLAIM_KEY_HEADER) or "").strip()
    return raw[:200] or None


def claim_key_matches(stored_hash: str | None, presented: str | None) -> bool:
    """Constant-time: does the presented key hash to the stored one?"""
    if not stored_hash or not presented:
        return False
    return hmac.compare_digest(stored_hash, claim_key_hash(presented))


#: The person is another device's already (claim approval, 1.5.0): the
#: words keep "already claimed by another phone or browser", which apps
#: from before recognise.
CLAIMED_ELSEWHERE_DETAIL = (
    "{name} is already claimed by another phone or browser. To add this one too, an admin "
    "can do it on the dashboard under People, or sign in as admin on this phone."
)
#: A row whose claim predates claim keys, named by its id alone, saying
#: "this is me" again for the same person (review round 7, R7-CHAT-1): it
#: can't prove it is that device, so it needs a yes first.
RECLAIM_APPROVAL_DETAIL = (
    "this phone or browser said it was {name}'s before claims had keys, and it can't prove "
    "it is that device yet. Ask {name}'s devices or an admin to confirm it, then say "
    "\"this is me\" again."
)


@dataclass
class ClaimDecision:
    """What :func:`claim_decision` decided: ``refusal`` ``(status, detail)``
    or None, with ``code`` for the refusals the clients branch on
    (``claimed_elsewhere``, ``claim_needs_approval``); on a yes, ``mint``
    (hand the device a new claim key) or not (the stored key is wiped)."""

    refusal: tuple[int, str] | None
    mint: bool = False
    code: str | None = None
    person_name: str | None = None


async def claim_decision(
    s: Any, device_id: str, person_id: int | None, *, admin: bool, caller: str | None,
    key: str | None, key_proven: bool = False,
) -> ClaimDecision:
    """Whether ``caller`` may set ``device_id``'s person to ``person_id``
    (None = release). The rules are the module docstring's; this is the
    only place they live.

    Locks the device row and the person row (FOR UPDATE), so a claim and an
    admin marking the device shared, or two devices claiming one person,
    take turns instead of both passing their checks."""
    shared_col = "shared_screen" if await _has_shared_screen(s) else "FALSE"
    row = (
        await s.execute(
            text(
                f"SELECT owner_person_id, {shared_col}, claim_key_hash "
                "FROM devices WHERE device_id = :id FOR UPDATE"
            ),
            {"id": device_id},
        )
    ).first()
    if row is None:
        return ClaimDecision((404, f"device {device_id!r} hasn't registered yet"))
    current = int(row[0]) if row[0] is not None else None
    stored = row[2]
    if row[1] and person_id is not None:
        return ClaimDecision((409, SHARED_SCREEN_CLAIM_DETAIL))
    name = None
    if person_id is not None:
        found = (
            await s.execute(
                text("SELECT name FROM people WHERE id = :p FOR UPDATE"), {"p": person_id},
            )
        ).first()
        if found is None:
            return ClaimDecision((404, f"person {person_id} not found"))
        name = found[0]
    self_claim = caller == device_id and person_id is not None
    if admin:
        # An admin on its own browser saying "this is me" gets a key like
        # anyone; an admin setting or clearing a device's person wipes it.
        return ClaimDecision(None, mint=self_claim)
    if caller != device_id:
        return ClaimDecision((403, "only that phone or browser itself, or an admin, can change whose it is"))
    if current is not None:
        # Acting as the person it is now: releasing, switching, or claiming
        # them again (a new key) needs the key it holds.
        cur_name = (
            await s.execute(text("SELECT name FROM people WHERE id = :p"), {"p": current})
        ).scalar_one_or_none() or "that person"
        if not stored:
            # A claim from before keys (or one an admin set): saying "this
            # is me" again for the same person is how it gets one, and only
            # from the device proven by its device key. A self-asserted id
            # alone is refused (R7-CHAT-1): its first device key, and so
            # this, goes through an approval (claim_requests.py).
            if person_id != current:
                return ClaimDecision((403, RECLAIM_DETAIL.format(name=cur_name)))
            if not key_proven:
                return ClaimDecision((403, RECLAIM_APPROVAL_DETAIL.format(name=cur_name)),
                                     code="claim_needs_approval", person_name=cur_name)
        elif not (key_proven or claim_key_matches(stored, key)):
            # The device key (V086) proves it as well as the claim key:
            # ``key_proven`` is the caller presenting THIS device's key.
            return ClaimDecision((403, WRONG_KEY_DETAIL.format(name=cur_name)))
    if person_id is None:
        return ClaimDecision(None, mint=False)
    if person_id != current:
        others = (
            await s.execute(
                text(
                    "SELECT COUNT(*) FROM devices "
                    "WHERE owner_person_id = :p AND device_id <> :id"
                ),
                {"p": person_id, "id": device_id},
            )
        ).scalar_one()
        if others:
            return ClaimDecision((403, CLAIMED_ELSEWHERE_DETAIL.format(name=name)),
                                 code="claimed_elsewhere", person_name=name)
    return ClaimDecision(None, mint=True)


async def _is_kids_room_parent(s: Any, person_id: int) -> bool:
    """Whether this person is a parent of any kids' room (no table: no)."""
    from domovoi import kids_room

    if not await kids_room.has_tables(s):
        return False
    return bool((await s.execute(
        text("SELECT 1 FROM kids_room_parents WHERE person_id = :p LIMIT 1"), {"p": person_id},
    )).first())


async def _confirms_chats(
    s: Any, device_id: str, person_id: int, *, live_admin: bool, approver: str | None,
) -> bool:
    """Whether a claim of ``person_id`` by ``device_id`` may be CONFIRMED,
    so that chats follow onto it (V133). The one rule; any of:

    * nothing to disclose: no other device is linked to the person, and no
      following chat of theirs was made on another device;
    * the yes came from ``approver``, a device of that person that is itself
      confirmed now;
    * ``live_admin`` (a live admin sign-in: NEVER the pre-setup grace, which
      after a --reset-admin is the whole LAN) and the person has no other
      confirmed device.

    While the house has no admin yet, only ``approver`` confirms:
    everyone counts as an admin for the claim rules then, so anyone on the
    LAN could first unlink a person's devices.

    Never for a device that holds no device key or is a shared screen. The
    caller holds the person row (``claim_decision`` / ``_collect``), so two
    claims take turns."""
    args = {"p": person_id, "d": device_id}
    keyed = (await s.execute(
        text("SELECT 1 FROM devices WHERE device_id = :d AND device_key_hash IS NOT NULL "
             "AND NOT COALESCE(shared_screen, false)"), args,
    )).first()
    if keyed is None:
        return False
    if approver and approver != device_id:
        said_yes = (await s.execute(
            text(f"SELECT 1 FROM devices d WHERE d.device_id = :a AND d.owner_person_id = :p "
                 f"AND {chat_access.CONFIRMED_SQL}"), {"a": approver, "p": person_id},
        )).first()
        if said_yes is not None:
            return True
    from domovoi import admin_auth

    if not await admin_auth.has_admin_auth(s):
        return False
    linked = (await s.execute(
        text("SELECT 1 FROM devices WHERE owner_person_id = :p AND device_id <> :d LIMIT 1"), args,
    )).first()
    elsewhere = (await s.execute(
        text("SELECT 1 FROM chat_threads WHERE follow_person_id = :p "
             "AND owner_device_id IS DISTINCT FROM :d LIMIT 1"), args,
    )).first()
    if linked is None and elsewhere is None:
        return True
    if live_admin:
        confirmed = (await s.execute(
            text(f"SELECT 1 FROM devices d WHERE d.owner_person_id = :p AND d.device_id <> :d "
                 f"AND {chat_access.CONFIRMED_SQL} LIMIT 1"), args,
        )).first()
        return confirmed is None
    return False


async def apply_claim(
    s: Any, device_id: str, person_id: int | None, decision: ClaimDecision, *, stamp: bool = False,
    live_admin: bool = False, approver: str | None = None,
) -> str | None:
    """Write a decided claim. Returns the new claim key when one was minted
    (shown to the device once; only its hash is kept), else None and the
    stored hash is wiped. Never on a shared screen (``AND NOT
    shared_screen``: the mark won the race).

    ``owner_claimed_at`` stays empty only for a link an admin made (that is
    how kids_room.TRUSTED_CLAIM_SQL reads it). ``stamp`` sets it anyway:
    the callers pass it while the house has no admin, so a link made then
    never reads as an admin's, even after that person becomes a kids'
    room parent (R8F-KIDS-1a).

    Also decides whether the sign-in is CONFIRMED for following chats
    (``devices.chats_person_id``, :func:`_confirms_chats`): ``live_admin``
    a live admin sign-in made this link, ``approver`` the device whose yes
    it was. A device already confirmed for this same person stays so; any
    other change clears it."""
    follow = await chat_access.has_follow_columns(s)
    was = None
    if follow:
        was = (await s.execute(
            text("SELECT owner_person_id, chats_person_id FROM devices WHERE device_id = :id FOR UPDATE"),
            {"id": device_id},
        )).first()
    key = secrets.token_urlsafe(32) if decision.mint else None
    shared_guard = " AND NOT shared_screen" if await _has_shared_screen(s) else ""
    result = await s.execute(
        text(
            "UPDATE devices SET owner_person_id = (SELECT id FROM people WHERE id = :o), "
            "claim_key_hash = :h, "
            "owner_claimed_at = CASE WHEN :minted OR :stamp THEN now() ELSE NULL END "
            "WHERE device_id = :id"
            + (shared_guard if person_id is not None else "")
        ),
        {"o": person_id, "id": device_id, "h": claim_key_hash(key) if key else None,
         "minted": key is not None, "stamp": bool(stamp and person_id is not None)},
    )
    if not (result.rowcount or 0):
        # Marked a shared screen between the decision and the write.
        raise HTTPException(status_code=409, detail=SHARED_SCREEN_CLAIM_DETAIL)
    if follow:
        kept = bool(was is not None and person_id is not None
                    and was[0] == person_id and was[1] == person_id)
        confirmed = person_id is not None and (kept or await _confirms_chats(
            s, device_id, person_id, live_admin=live_admin, approver=approver))
        await s.execute(
            text("UPDATE devices SET chats_person_id = CAST(:c AS BIGINT) WHERE device_id = :id"),
            {"c": person_id if confirmed else None, "id": device_id},
        )
    return key


async def end_admin_on_owner_change(
    s: Any, device_id: str, before: int | None, after: int | None, request: Request | None,
    *, caller_is_device: bool,
) -> bool:
    """Owner decision 2026-11-30: a change of whose a device is ends an
    admin sign-in ON that device ("This is not me", a switch, an admin
    re-linking it), but not the first claim of a device that was nobody's.
    Revokes the device's phone admin grant (V074; the sessions it minted
    go with it), every admin session signed in on it (V090's
    ``admin_sessions.device_id``) and, when the request comes from that
    device itself, the admin session it presents (its Bearer, or the
    browser cookie's) even if that one names no device.
    Returns whether this change ends admin there.

    A device that was nobody's taking a person (owner decision, review of
    3eaa34a6 finding 4) keeps its earlier private chats: the ones it made
    while it was nobody's become that person's (``owner_person_id`` NULL
    → the person), so a first "this is me" hides nothing."""
    if before is None and after is not None:
        await adopt_ownerless_chats(s, device_id, after)
        return False
    if before is None or before == after:
        return False
    try:
        async with s.begin_nested():
            await s.execute(text("DELETE FROM admin_phone_grants WHERE device_id = :d"), {"d": device_id})
    except Exception as e:  # noqa: BLE001 — a database before V074
        log.info("device %s: no phone admin grant to drop (%s)", device_id, type(e).__name__)
    from domovoi import admin_auth

    # Every admin session signed in on this device (V090), wherever its tabs
    # are: a closed tab's cookie is dead on its next request.
    await admin_auth.revoke_device_sessions(s, device_id)
    if caller_is_device and request is not None:
        bearer = admin_auth.bearer_token(request)
        token_hash = admin_auth.token_sha256(bearer) if bearer else await admin_auth.cookie_session_hash(
            s, admin_auth.cookie_token(request))
        if token_hash:
            await admin_auth.revoke_session(s, token_hash)
    log.info("device %s: its person changed; admin sign-in on it ended", device_id)
    return True


async def id_only_owns_chats(s: Any, device_id: str, owner_person_id: int | None) -> bool:
    """Whether a KEYLESS row named by its id alone may not act as the
    caller on a claim: it is nobody's and owns private chats (V086 gave a
    1.4.x chat to the device that wrote its first message). Its id alone
    would let anyone with the household token claim it (its ownerless chats
    become that person's, :func:`adopt_ownerless_chats`) and release it,
    hiding them from it (round 7 final, R7F-CLAIMS-1 keyless case). It is
    then treated like a keyed row named without its key: the claim is an
    admin's, or the device's own once a yes gave it its key (its first key
    needs one for the same reason, ``first_key_needs_approval`` "chats"),
    and the chats are adopted when that claim lands. A keyless row with no
    chats, or one that already has a person (acting as them needs its claim
    key), is unchanged."""
    if owner_person_id is not None:
        return False
    from web.backend.api import claim_requests as cr

    return await cr.first_key_needs_approval(s, device_id, owner_person_id=None) == "chats"


async def adopt_ownerless_chats(s: Any, device_id: str, person_id: int) -> int:
    """The device's private chats made while it was nobody's become
    ``person_id``'s (V090's ``chat_threads.owner_person_id``). Returns how
    many."""
    if not await chat_access.has_thread_person(s):
        return 0
    n = (await s.execute(
        text("UPDATE chat_threads SET owner_person_id = :p WHERE owner_device_id = :d AND owner_person_id IS NULL"),
        {"p": person_id, "d": device_id},
    )).rowcount
    if n:
        log.info("device %s: %d chat(s) made while it was nobody's are its person's now", device_id, n)
    return int(n or 0)


async def owner_changed_event(request: Request | None, device_id: str, owner_person_id: int | None) -> None:
    """``device_owner_changed`` ``{device_id, owner_person_id}`` (ids only)
    to every household socket: every open screen of that device compares
    it with what it holds and reloads when its person went away."""
    broadcaster = getattr(request.app.state, "broadcaster", None) if request is not None else None
    if broadcaster is None:
        return
    try:
        await broadcaster.broadcast("device_owner_changed",
                                    {"device_id": device_id, "owner_person_id": owner_person_id})
    except Exception as e:  # noqa: BLE001 — a socket problem never fails the claim
        log.debug("device_owner_changed not sent: %s", e)


async def _read_device(s: Any, device_id: str) -> Any:
    columns = await _columns(s)
    return (
        await s.execute(
            text(f"SELECT {columns} FROM devices WHERE device_id = :id"), {"id": device_id}
        )
    ).first()


@router.post("/register", response_model=Device, dependencies=DEVICE)
async def register_device(
    payload: DeviceRegistration, response: Response, request: Request,
) -> Device:
    """Upsert this client's row and bump ``last_seen_at``.

    Idempotent and cheap — clients call it on every boot. ``name`` is only
    applied when the row is NEW (``COALESCE`` on the existing value), so a
    client that always sends its platform default never overwrites a name a
    person chose.
    """
    ident = _validate_id(payload.device_id)
    name = _clean_name(payload.name)
    async with session_scope() as s:
        columns = await _columns(s)
        row = await s.execute(
            text(
                f"""
                INSERT INTO devices (device_id, name, platform, user_agent)
                VALUES (:id, :name, :platform, :ua)
                ON CONFLICT (device_id) DO UPDATE
                SET last_seen_at = now(),
                    platform   = COALESCE(EXCLUDED.platform, devices.platform),
                    user_agent = COALESCE(EXCLUDED.user_agent, devices.user_agent)
                RETURNING {columns}
                """
            ),
            {
                "id": ident,
                # Last-resort label so the column's NOT NULL holds even when a
                # client sends nothing it can introspect.
                "name": name or ident,
                "platform": payload.platform,
                "ua": payload.user_agent,
            },
        )
        result = row.first()
        # The cookies this answer sets are named for this house.
        await house_id.get_or_create(s)
        minted: str | None = None
        owner_change: tuple[int | None, int | None] | None = None
        # The device key first: a registration presenting it proves an
        # existing claim as the claim key does (claim_decision key_proven).
        device_key, device_key_ok, key_pending = await _device_key(
            s, ident, request, want=payload.want_device_key,
        )
        # A good key that came as a cookie is set again at every
        # registration: a browser keeps a cookie 400 days at most, so a key
        # set once would be gone a year and a month later ("lost its key").
        # One that came only under the old, unnamed cookie gets this house's
        # name this way; the old one stays: it may be another house's by now.
        reissue = _cookie_device_key(request) if device_key is None and device_key_ok is True else None
        if (
            "owner_person_id" in payload.model_fields_set
            and await _has_claim_keys(s)
            and _owner_of(result) != payload.owner_person_id
            # A keyed row is changed only by a registration presenting its
            # device key (round 7 final R7F-CLAIMS-1): ``False`` is a keyed
            # row named by its id alone. ``None``: the row has no key; one
            # that is nobody's and owns private chats is changed the same
            # way, never by its id alone (:func:`id_only_owns_chats`).
            and device_key_ok is not False
            and not (device_key_ok is None and await id_only_owns_chats(s, ident, _owner_of(result)))
        ):
            # "This phone belongs to" from the app's registration, when it
            # CHANGES whose the phone is: the same rules as PUT
            # /{device_id}/person, with the registering device as the caller
            # and the claim key it presents. A plain registration (the same
            # person, or none sent) never touches the claim or its key. A
            # change the rules refuse is NOT an error here (the app registers
            # on every start): the row keeps the person it had, and the
            # answer says which that is.
            owner = payload.owner_person_id
            decision = await claim_decision(
                s, ident, owner, admin=await caller_is_admin(request), caller=ident,
                key=presented_claim_key(request), key_proven=device_key_ok is True and device_key is None,
            )
            if decision.refusal is None:
                before = _owner_of(result)
                try:
                    state = await check_admin_request(request)
                    minted = await apply_claim(
                        s, ident, owner, decision, stamp=state == "pre-setup",
                        live_admin=state == "ok")
                except HTTPException as e:
                    log.info("device %s: owner from its registration lost a race: %s", ident, e.detail)
                result = await _read_device(s, ident)
                if _owner_of(result) != before:
                    owner_change = (before, _owner_of(result))
                    await end_admin_on_owner_change(s, ident, before, _owner_of(result), request,
                                                    caller_is_device=True)
            else:
                log.info("device %s: owner %s from its registration not applied: %s",
                         ident, owner, decision.refusal[1])
    if result is None:  # pragma: no cover — RETURNING always yields on upsert
        raise HTTPException(status_code=500, detail="upsert returned no row")
    # From here the browser carries its own name on every request, including
    # the ones whose body has no field for it. See DEVICE_ID_COOKIE.
    _remember_device(response, ident)
    if device_key is not None or reissue is not None:
        _remember_device_key(response, device_key or reissue)
    out = _row_to_device(result)
    out.claim_key = minted
    out.device_key = device_key
    out.device_key_ok = device_key_ok
    out.device_key_pending = key_pending
    if owner_change is not None:
        await owner_changed_event(request, ident, owner_change[1])
        if owner_change[0] is not None:
            out.refresh = "full"
            out.admin_ended = True
    return out


def _cookie_device_key(request: Request) -> str | None:
    """The device key this request presented as a cookie (a browser), else
    None (an app sends its key in a header)."""
    if (request.headers.get(chat_access.DEVICE_KEY_HEADER) or "").strip():
        return None
    return chat_access.presented_device_key(request)


#: What was last logged per device for a key that didn't match, so a browser
#: that registers every two minutes says it once. Bounded: ids come from
#: outside.
_LOST_LOGGED: dict[str, str] = {}
_LOST_LOGGED_MAX = 256


def _log_lost_key(ident: str, request: Request, waiting_ask: bool) -> None:
    """Why a keyed row's registration comes back "lost", for the next time
    someone asks. Says what was sent, never any of its value."""
    if (request.headers.get(chat_access.DEVICE_KEY_HEADER) or "").strip():
        what = "a wrong key in the header"
    elif chat_access.presented_device_key(request) is None:
        what = "no key cookie"
    elif waiting_ask:
        what = "the key cookie of an ask still waiting for a yes"
    else:
        what = "a wrong key cookie"
    has_id = house_id.read_cookie(request.cookies, DEVICE_ID_COOKIE) is not None
    what += " (with its device-id cookie)" if has_id else " (and no device-id cookie)"
    if _LOST_LOGGED.get(ident) == what:
        return
    if len(_LOST_LOGGED) >= _LOST_LOGGED_MAX:
        _LOST_LOGGED.clear()
    _LOST_LOGGED[ident] = what
    log.info("device %s: its key was not presented: it sent %s", ident, what)


async def _device_key(
    s: Any, ident: str, request: Request, *, want: bool = True,
) -> tuple[str | None, bool | None, dict[str, Any] | None]:
    """Mint ``ident``'s device key when its row has none and the client
    keeps one (``want``; PRIVATE-CHATS §2.1), else check the one
    presented. Returns ``(new key or None, presented key matches, pending
    approval or None)``; ``(None, None, None)`` without V086, or for a
    keyless row whose client didn't ask. A repeat registration with the
    stored key changes nothing. The mint is one conditional UPDATE, so two
    first registrations racing mint one key, and only the winner is
    answered with it.

    **The first key needs a yes** (review round 7, R7-CHAT-1) when the row
    already has a person (``owner_person_id``) or owns chats
    (``chat_threads.owner_device_id``: migrated ones included, even when
    this registration is what inserted the row): the household token
    alone would hand anyone who knows the id that device's private chats
    and its person. Minted here only for a registration that presents the
    row's claim key (``X-Domovoi-Claim-Key``: a 1.4.x phone kept it) or
    comes from an admin; otherwise nothing is minted, ``device_key_ok`` is
    null (the client carries on keyless, never starts over) and the third
    value says why and how to ask (:func:`claim_requests.key_pending`).
    A fresh id with no person and no chats gets its key at once."""
    if not await chat_access.has_device_keys(s):
        return None, None, None
    claims = await _has_claim_keys(s)
    claim_cols = "claim_key_hash, owner_claimed_at" if claims else "NULL, NULL"
    owner_col = "owner_person_id" if await _has_owner(s) else "NULL"
    row = (
        await s.execute(
            text(f"SELECT device_key_hash, {claim_cols}, {owner_col} FROM devices WHERE device_id = :id"),
            {"id": ident},
        )
    ).first()
    stored = row[0] if row is not None else None
    from web.backend.api import claim_requests as cr

    if stored:
        if chat_access.key_matches(stored, chat_access.presented_device_key(request)):
            # The key is alive (V090): replacing it is then an admin's
            # (claim_requests.py, review of 3eaa34a6 finding 1).
            await chat_access.note_key_used(s, ident, force=True)
            _LOST_LOGGED.pop(ident, None)   # a later loss is news again
            return None, True, None
        # The row has a key this caller didn't present: lost (a reinstall,
        # cleared storage), or another caller under its id. Recoverable,
        # never "start over": the answer says how to get a new key under
        # the SAME id (an approval, or an admin), so its chats stay its own.
        pending = await cr.key_pending(s, ident, request, "lost", row[3])
        _log_lost_key(ident, request, (pending.get("request") or {}).get("status") == "pending")
        return None, False, pending
    if not want:
        return None, None, None
    if row is not None:
        reason = await cr.first_key_needs_approval(s, ident, owner_person_id=row[3])
        if reason is not None:
            if claim_key_matches(row[1], presented_claim_key(request)):
                log.info("device %s: first device key for a row with %s: its claim key came", ident, reason)
            elif await check_admin_request(request) == "ok":
                # A live admin Bearer only: never the pre-setup grace, which
                # after a --reset-admin would hand the key to the whole LAN.
                log.info("device %s: first device key for a row with %s: an admin registered it", ident, reason)
            else:
                log.info("device %s: first device key not minted: the row has %s; it needs a yes", ident, reason)
                return None, None, await cr.key_pending(s, ident, request, reason, row[3])
    key = secrets.token_urlsafe(32)
    # A key minted now is in use now (V090's device_key_used_at).
    used = ", device_key_used_at = now()" if await chat_access.has_key_used(s) else ""
    used += await _clear_confirmed(s)
    won = (
        await s.execute(
            text(
                f"UPDATE devices SET device_key_hash = :h, device_key_at = now(){used} "
                "WHERE device_id = :id AND device_key_hash IS NULL"
            ),
            {"h": chat_access.device_key_hash(key), "id": ident},
        )
    ).rowcount
    if not won:
        return None, False, None
    log.info("device %s: device key minted", ident)
    return key, True, None


async def _clear_confirmed(s: Any) -> str:
    """The SET fragment that ends a sign-in's confirmation (V133)."""
    return ", chats_person_id = NULL" if await chat_access.has_follow_columns(s) else ""


async def place_device_key(
    s: Any, device_id: str, key_hash: str, prior_hash: str | None, owner_person_id: int | None,
) -> bool:
    """Make ``key_hash`` the row's device key, if the row still holds
    ``prior_hash`` (None: no key) and is still ``owner_person_id``'s (None:
    nobody's). A key placed now is in use now (its mint). Shared by an
    admin's yes to a ``device_key`` ask and :func:`admin_browser_key`. A new
    key ends the sign-in's confirmation (V133): whoever holds it now is not
    known to be the person who was confirmed."""
    cleared = await _clear_confirmed(s)
    return bool((await s.execute(
        text(
            f"UPDATE devices SET device_key_hash = :h, device_key_at = now(), device_key_used_at = now(){cleared} "
            "WHERE device_id = :d AND device_key_hash IS NOT DISTINCT FROM CAST(:prior AS TEXT) "
            "AND owner_person_id IS NOT DISTINCT FROM CAST(:p AS INT)"
        ),
        {"h": key_hash, "d": device_id, "prior": prior_hash, "p": owner_person_id},
    )).rowcount)


async def admin_browser_key(s: Any, device_id: str, request: Request) -> str | None:
    """A device key for a browser that a signed-in admin, on that browser,
    is making someone's, when it can't prove itself yet (no key, or its
    cookie is gone or was overwritten). Nothing an admin can't already do:
    registering with the Bearer mints a first key, and an admin's yes to a
    ``device_key`` ask replaces a lost one.

    The CALLER must have checked a live admin Bearer. Returns the new key,
    or None when nothing was placed: the request names another device than
    ``device_id``, or presents another device's key; the row isn't a
    browser (an app that wouldn't keep the key), is somebody's already, or
    a shared screen; or it presents the row's key already."""
    if caller_device(request) != device_id or not await chat_access.has_device_keys(s):
        return None
    presented = chat_access.presented_device_key(request)
    holder = await chat_access.device_for_key(s, presented)
    if holder is not None and holder[0] != device_id:
        return None
    shared = "shared_screen" if await _has_shared_screen(s) else "FALSE"
    row = (await s.execute(
        text(
            f"SELECT device_key_hash, owner_person_id, platform, COALESCE({shared}, false) "
            "FROM devices WHERE device_id = :d FOR UPDATE"
        ),
        {"d": device_id},
    )).first()
    if row is None or row[1] is not None or row[3] or str(row[2] or "").strip().lower() != "browser":
        return None
    if row[0] and chat_access.key_matches(row[0], presented):
        return None
    key = secrets.token_urlsafe(32)
    if not await place_device_key(s, device_id, chat_access.device_key_hash(key), row[0], None):
        return None
    log.info("device %s: an admin on that browser gave it its %s device key", device_id,
             "replacement" if row[0] else "first")
    return key


def _remember_device_key(response: Response, key: str) -> None:
    """The browser's copy of its device key: HttpOnly (no page script ever
    reads it) and SameSite=Strict (a page on another site can't make the
    browser present it). It rides on every same-origin request, <img> and
    WebSocket upgrades included. No ``secure``: v1 runs over LAN HTTP."""
    response.set_cookie(
        house_id.cookie_name(chat_access.DEVICE_KEY_COOKIE),
        key,
        max_age=DEVICE_ID_COOKIE_MAX_AGE_SEC,
        httponly=True,
        samesite="strict",
        path="/",
    )


@router.patch("/{device_id}", response_model=Device, dependencies=DEVICE)
async def rename_device(device_id: str, payload: DeviceRename) -> Device:
    """Rename a device. Device tier, like registration — and harmless for
    the blocklist, which matches ids too."""
    ident = _validate_id(device_id)
    name = _clean_name(payload.name)
    if not name:
        raise HTTPException(status_code=400, detail="name can't be blank")
    async with session_scope() as s:
        columns = await _columns(s)
        row = await s.execute(
            text(
                f"""
                UPDATE devices
                SET name = :name, last_seen_at = now()
                WHERE device_id = :id
                RETURNING {columns}
                """
            ),
            {"id": ident, "name": name},
        )
        result = row.first()
    if result is None:
        raise HTTPException(
            status_code=404,
            detail=f"device {ident!r} hasn't registered yet",
        )
    return _row_to_device(result)


#: The device names itself but doesn't present the device key its row holds
#: (owner, 2026-12-03: a phone on an older app read "only that phone or
#: browser itself, or an admin, can change whose it is" about itself).
DEVICE_KEY_MISSING = "device_key_missing"
_KEY_MISSING_APP = (
    "This app didn't send the key that proves it's this phone, so the house can't change whose it is. "
    "Update the Domovoi app and try again. If it's up to date, an admin can confirm this phone."
)
_KEY_MISSING_BROWSER = (
    "This browser didn't send the key that proves it's this browser (its site data may have been "
    "cleared), so the house can't change whose it is. An admin can confirm it."
)


async def _own_key_missing(s: Any, ident: str, me: Any, request: Request) -> dict[str, Any] | None:
    """The refusal for a device that names ITSELF without the device key its
    row holds (``proof == "unproven"``), or None. claim_decision refuses it
    anyway (it is not the caller: round 7 final R7F-CLAIMS-1) with "only
    that phone or browser itself, or an admin", which read, on the phone
    itself, as if it were someone else's. The same refusal, saying why:
    an app too old to send its key (``update_app``: the app should say
    "Update the Domovoi app"), or a browser whose key cookie is gone.
    ``code`` is new; apps that don't know it show ``detail`` as it is.
    An admin is never refused here."""
    if me is None or me.device_id != ident or me.proof != "unproven":
        return None
    if await caller_is_admin(request):
        return None
    platform = (await s.execute(
        text("SELECT platform FROM devices WHERE device_id = :d"), {"d": ident},
    )).scalar_one_or_none()
    app = str(platform or "").strip().lower() in ("android", "ios")
    return {
        "detail": _KEY_MISSING_APP if app else _KEY_MISSING_BROWSER,
        "code": DEVICE_KEY_MISSING,
        "update_app": app,
    }


@router.put(
    "/{device_id}/person", response_model=Device, dependencies=DEVICE,
    responses={403: {"description": (
        'refused; a person another device holds is {"detail", "code": "claimed_elsewhere", '
        '"approval": {"available"}} (ask their devices: /api/devices/{device_id}/claim-requests); '
        'a keyed device naming itself without its device key is {"detail", "code": "device_key_missing", '
        '"update_app"} (an app too old to send it, or a browser whose key cookie is gone)'
    )}},
)
async def set_device_person(device_id: str, payload: DevicePerson, request: Request, response: Response) -> Any:
    """"This is me": set the person this phone or browser is, or
    ``person_id: null`` for nobody in particular. Device tier, with the
    claim rules on top (:func:`claim_decision`, the module docstring): the
    device itself may claim a person nobody has claimed yet and release its
    own claim; anything else is an admin's. 403 names what an admin can do
    (the dashboard answers it with the sign-in prompt and sends it again),
    409 a shared screen, 404 an unknown device or person, 503 a database
    without V035."""
    ident = _validate_id(device_id)
    async with session_scope() as s:
        if not await _has_claim_keys(s):
            raise HTTPException(
                status_code=503,
                detail="this database has no devices.claim_key_hash column yet — run the migrations (V051)",
            )
        # The caller's own device by its device key (an id only for a device
        # from before 1.5.0): caller_device_row.
        me = await caller_device_row(s, request)
        missing = await _own_key_missing(s, ident, me, request)
        if missing is not None:
            return JSONResponse(status_code=403, content=missing)
        # A signed-in admin saying "this is me" on a browser that can't
        # prove itself yet: it gets its device key with the claim, so what
        # is theirs shows on it (admin_browser_key).
        admin_key: str | None = None
        # A signed-in admin saying whose it is, or that it is nobody's (an
        # admin write: it restarts the sign-in's idle hour).
        naming = await check_admin_request(request, activity=True) == "ok"
        if naming and payload.person_id is not None:
            await house_id.get_or_create(s)
            admin_key = await admin_browser_key(s, ident, request)
        decision = await claim_decision(
            s, ident, payload.person_id,
            # A keyed device named by its id alone is NOT the caller (round 7
            # final R7F-CLAIMS-1): a nobody's row asks no key, so its id alone
            # would let any household device claim it (adopting its ownerless
            # private chats) and release it again. It gets "only that phone
            # or browser itself, or an admin". A keyless row (a 1.4.x app)
            # named by its id still is, as before 1.5.0.
            # The same for a keyless row that is nobody's and owns private
            # chats (id_only_owns_chats): its claim needs a yes first.
            admin=admin_key is not None or await caller_is_admin(request),
            caller=ident if admin_key is not None else (
                    me.device_id if me is not None and me.proof != "unproven"
                    and not (me.proof == "asserted"
                             and await id_only_owns_chats(s, me.device_id, me.owner_person_id))
                    else None),
            key=presented_claim_key(request),
            key_proven=me is not None and me.device_id == ident and me.proof == "device_key",
        )
        if decision.refusal is not None:
            if decision.code == "claimed_elsewhere":
                # Claim approval (CLAIM-APPROVAL.md §2.1): whether this
                # device may ask the person's devices instead of an admin.
                from web.backend.api import claim_requests as cr

                available = await cr.approval_available(
                    s, int(payload.person_id), ident,
                    asker_proven=me is not None and me.device_id == ident and me.proof == "device_key",
                )
                return JSONResponse(status_code=403, content={
                    "detail": decision.refusal[1], "code": "claimed_elsewhere",
                    "approval": {"available": available},
                })
            if decision.code == "claim_needs_approval":
                return JSONResponse(status_code=403, content={
                    "detail": decision.refusal[1], "code": "claim_needs_approval",
                })
            detail = decision.refusal[1]
            if naming and detail == SHARED_SCREEN_CLAIM_DETAIL:
                detail = SHARED_SCREEN_ADMIN_DETAIL
            raise HTTPException(status_code=decision.refusal[0], detail=detail)
        if payload.person_id is not None and not decision.mint:
            # A link with no claim time reads as "set by an admin" (it counts
            # for a kids' room parent, kids_room.TRUSTED_CLAIM_SQL). Before
            # setup there is no admin, so nobody can make one (R8-KIDS-1).
            if await check_admin_request(request) == "pre-setup" and await _is_kids_room_parent(
                s, payload.person_id
            ):
                raise HTTPException(
                    status_code=403,
                    detail="this person is a parent of a kids' room, so only an admin can link a "
                           "device to them. Finish the first-run admin setup first.",
                )
        before = _owner_of(await _read_device(s, ident))
        minted = await apply_claim(
            s, ident, payload.person_id, decision,
            stamp=await check_admin_request(request) == "pre-setup", live_admin=naming)
        result = await _read_device(s, ident)
        after = _owner_of(result)
        ended = await end_admin_on_owner_change(
            s, ident, before, after, request, caller_is_device=me is not None and me.device_id == ident,
        )
        cancelled: list[tuple[str, dict[str, Any]]] = []
        if naming:
            from web.backend.api import claim_requests as cr

            # An ask approved earlier and not yet read must not undo this.
            cancelled = await cr.cancel_pending(s, ident, keys=admin_key is not None)
        if admin_key is not None:
            # The same history row "add me" leaves (who linked it, and how
            # it reads for a kids' room: kids_room.TRUSTED_CLAIM_SQL).
            await cr.record_link(s, ident, payload.person_id, "claim", None,
                                 result._mapping["name"], result._mapping["platform"], by_admin=True)
    if admin_key is not None:
        _remember_device_key(response, admin_key)
    if naming:
        await cr._send(request, cancelled)
    if result is None:  # pragma: no cover — claim_decision found the row
        raise HTTPException(status_code=404, detail=f"device {ident!r} hasn't registered yet")
    out = _row_to_device(result)
    out.claim_key = minted
    if before != after:
        # Whose the device is decides which private chats and personal
        # things it shows (chat_access.is_mine): every open screen of it
        # reads again. Ids only, never a name.
        await owner_changed_event(request, ident, after)
    if before is not None and before != after:
        out.refresh = "full"
    if ended:
        out.admin_ended = True
        if me is not None and me.device_id == ident:
            # This browser's admin sign-in ends with it: its cookie too.
            response.delete_cookie(admin_auth_cookie(), path="/")
    return out


def admin_auth_cookie() -> str:
    from domovoi import admin_auth

    return admin_auth.COOKIE_NAME


@router.patch(
    "/{device_id}/shared-screen",
    response_model=Device,
    # ADMIN tier, not the device tier the rename above takes: the tablet
    # holds the household token, and a flag it could clear itself would
    # hide nothing from anybody standing at it.
    dependencies=[Depends(require_admin_mutation)],
)
async def set_shared_screen(device_id: str, payload: DeviceSharedScreen, request: Request) -> Device:
    """Mark a device as a shared screen, or back to a personal one. Leaves
    ``last_seen_at`` alone: this is an admin's action, not the device being
    seen."""
    ident = _validate_id(device_id)
    async with session_scope() as s:
        if not await _has_shared_screen(s):
            raise HTTPException(
                status_code=503,
                detail=(
                    "this database has no devices.shared_screen column yet — "
                    "run the migrations (V014) to mark shared screens"
                ),
            )
        columns = await _columns(s)
        before = _owner_of(await _read_device(s, ident))
        # A shared screen is nobody's: marking one drops the person it was
        # claimed for (claim_decision keeps it that way).
        owner_reset = (
            ", owner_person_id = CASE WHEN :shared THEN NULL ELSE owner_person_id END"
            + (", claim_key_hash = CASE WHEN :shared THEN NULL ELSE claim_key_hash END"
               ", owner_claimed_at = CASE WHEN :shared THEN NULL ELSE owner_claimed_at END"
               if await _has_claim_keys(s) else "")
            if await _has_owner(s) else ""
        )
        if await chat_access.has_follow_columns(s):
            owner_reset += ", chats_person_id = CASE WHEN :shared THEN NULL ELSE chats_person_id END"
        row = await s.execute(
            text(
                f"""
                UPDATE devices
                SET shared_screen = :shared{owner_reset}
                WHERE device_id = :id
                RETURNING {columns}
                """
            ),
            {"id": ident, "shared": payload.shared_screen},
        )
        result = row.first()
        # A shared screen is the household's, never a member's phone: it
        # can't chat from away, so marking one removes its away keys
        # (domovoi/away/store.py; the core is told below).
        dropped_away = bool(result is not None and payload.shared_screen
                            and await _drop_away(s, ident))
        # Its person dropped: the same as any change of whose it is.
        owner_dropped = result is not None and before is not None and _owner_of(result) is None
        if owner_dropped:
            await end_admin_on_owner_change(s, ident, before, None, None, caller_is_device=False)
    if result is None:
        raise HTTPException(
            status_code=404,
            detail=f"device {ident!r} hasn't registered yet",
        )
    if dropped_away:
        from web.backend.api import away as away_api

        await away_api.tell_core(None)
    if owner_dropped:
        await owner_changed_event(request, ident, None)
    return _row_to_device(result)


async def _drop_away(s: Any, device_id: str) -> bool:
    """Forget a device's away chat keys (V087), when the table is there."""
    from domovoi.away import store as away_store

    try:
        async with s.begin_nested():
            return await away_store.revoke(s, device_id)
    except Exception as e:  # noqa: BLE001 — a database before V087
        log.info("device %s: no away keys to drop (%s)", device_id, type(e).__name__)
        return False


@router.get("", response_model=list[Device], dependencies=[Depends(require_admin_read)])
async def list_devices(limit: int = 200) -> list[Device]:
    """The device roster, most-recently-seen first. Admin-gated: it's an
    inventory of what's on the network. Feeds the blocklist editor, so an
    admin picks a device from a list instead of typing an id."""
    async with session_scope() as s:
        columns = await _columns(s)
        rows = await s.execute(
            text(
                f"""
                SELECT {columns} FROM devices
                ORDER BY last_seen_at DESC
                LIMIT :limit
                """
            ),
            {"limit": max(1, min(limit, 500))},
        )
        return [_row_to_device(r) for r in rows.all()]


@router.get("/android-app")
async def android_app_for_household_phones() -> dict[str, Any]:
    """Settings → Phones & browsers → "get the Domovoi app": the server's join page
    without a room code (``join_url``, ``<core>/join``, for the card's QR
    code and link) and what that page will offer, from the core's public
    ``GET /v1/android-app`` (``release`` null before the first release;
    ``ready`` once the server holds a checked copy of every APK).

    Open, like the page it points at: a phone that has not joined the
    household yet opens it. ``join_url`` is null with ``join_problem``
    when this server's address is not one a phone on the home network can
    reach (a box that found no LAN address)."""
    from satellite import enrolment

    from web.backend.api.satellites import _advertised_core_http
    from web.backend.domovoi_client import get_admin

    join_url: str | None = None
    problem: str | None = None
    try:
        core, _ = enrolment.normalize_core(_advertised_core_http())
        join_url = core + enrolment.JOIN_PATH
    except enrolment.EnrolmentError as e:
        problem = str(e)
    # The core's public view, so deliberately no credential: an open route
    # forwards none (headers={} says so to the every-hop-forwards guard,
    # domovoi/tests/test_web_proxy_credentials.py).
    status, app = await get_admin("/v1/android-app", headers={})
    if status != 200 or not isinstance(app, dict):
        app = {"release": None, "apks": [], "ready": False, "unreachable": True}
    return {"join_url": join_url, "join_problem": problem, **app}
