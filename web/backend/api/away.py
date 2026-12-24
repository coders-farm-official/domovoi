"""Away chat on the dashboard's API: ``/api/away`` (1.5.0).

Away chat lets a household member's paired phone chat with its own house
from anywhere, over a Tor onion service of its own (``domovoi/away/``;
docs/SECURITY_PRIVACY.md, "Away chat"; docs/API_REFERENCE.md). Here:

The phone's setup, over the home network only
    ``POST /api/away/enroll``, ``DELETE /api/away/enroll`` and
    ``GET /api/away/status`` take the phone's identity exactly as the chat
    routes do: the device tier (``X-Device-Token`` or an admin Bearer) and
    the device KEY (``X-Domovoi-Device-Id`` + ``X-Domovoi-Device-Key``,
    V086); the device is the one its key resolves to, never an id the
    caller names. Enrolling and turning it off for itself are LAN-only: a
    caller whose address isn't private or loopback gets ``403 lan_only``.
    A guest, or a device marked a shared screen, gets ``409 guest``.

System → Chat from away (admins)
    ``GET /api/away/phones`` lists the phones that set it up,
    ``DELETE /api/away/phones/{device_id}`` removes one, and
    ``PUT /api/away/setting`` turns "Chat from away" on or off for the
    house (on by default; off removes the away onion).

The core's relay (not part of the API)
    ``POST /api/away/bridge``: the core hands each request a phone sent
    over the onion to the chat code here (``web/backend/away_bridge.py``).
    Loopback only, and only with the household token AND the core's
    bridge secret of this start (``domovoi/away/keys.py``).

Every change tells the core (``POST /v1/away/reconcile``), which rewrites
the listener's phone list (a removed phone is refused from its next
handshake) and Tor's keys (batched reloads). Nothing here is reachable
over the onion.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import text

from domovoi import admin_auth, chat_access, server_identity, web_hop
from domovoi.admin_auth import (
    require_admin_read,
    require_admin_security,
    require_device,
    require_device_after_setup,
)
from domovoi.away import keys as away_keys
from domovoi.away import store as away_store
from domovoi.away import wire
from web.backend.api.csrf_guard import require_requested_with
from web.backend.db import session_scope
from web.backend.domovoi_client import (
    auth_forward_headers,
    bridge_response,
    domovoi_url,
    get_admin,
    service_auth_headers,
)

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/away", tags=["away-chat"])

DEVICE = [Depends(require_device)]
ADMIN_READ = [Depends(require_admin_read)]
# Turning a remote surface on (or a phone off) is the security tier's:
# Bearer only, closed before setup.
ADMIN_WRITE = [Depends(require_requested_with), Depends(require_admin_security)]

PORT = 80
BRIDGE_HEADER = "X-Domovoi-Away-Bridge"
#: The onion's states for a phone (``state`` in enroll and status). A phone
#: treats one it doesn't know as ``starting``.
STATES = ("ready", "publishing", "starting")


def _refused(status: int, code: str, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": detail, "code": code})


def lan_caller(request: Request) -> bool:
    """Whether the caller is on the home network: a private, link-local or
    loopback address (the transport peer, or the forwarded client of a
    trusted proxy: ``admin_auth.request_source``)."""
    try:
        addr = ipaddress.ip_address(
            (web_hop.claimed_address(request) or admin_auth.request_source(request)).strip("[]"))
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return addr.is_private or addr.is_loopback or addr.is_link_local


async def _caller(request: Request, s: Any) -> tuple[str, str] | JSONResponse:
    """``(device_id, device_key_hash)`` of the calling phone, proven by its
    device key, or the refusal to answer with."""
    if await admin_auth.request_is_guest(request):
        return _refused(409, "guest", "away chat is for household members' phones")
    presented = chat_access.presented_device_key(request)
    found = await chat_access.device_for_key(s, presented)
    if found is None or presented is None:
        return _refused(401, "device_key_required",
                        "this phone can't prove which device it is (its device key is missing or out of "
                        "date): register it again at home")
    device_id, shared_screen = found
    if shared_screen:
        return _refused(409, "guest", "a shared screen is the household's, not a member's phone")
    return device_id, chat_access.device_key_hash(presented)


#: When the core didn't answer, it is asked again after these delays (s),
#: so a change never waits for the core's 30 s watch (retest 9, item 3a;
#: Security: the 5 s give-up left it to the watch).
TELL_CORE_RETRY_SEC: tuple[float, ...] = (2.0, 5.0, 10.0)
_RETRYING: dict[str, Any] = {"task": None}


async def _post_reconcile() -> bool:
    import httpx

    headers = await service_auth_headers()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.post(f"{domovoi_url().rstrip('/')}/v1/away/reconcile", headers=headers)
        return r.status_code == 200
    except Exception as e:  # noqa: BLE001 — asked again below, and the core's watch catches up
        log.info("away chat: the core wasn't told (%s)", type(e).__name__)
        return False


async def _tell_core_again() -> None:
    """Ask again on :data:`TELL_CORE_RETRY_SEC` until the core answers."""
    for delay in TELL_CORE_RETRY_SEC:
        await asyncio.sleep(delay)
        if await _post_reconcile():
            log.info("away chat: the core was told on a later try")
            return


async def tell_core(request: Request | None) -> bool:
    """Ask the core to apply the phones and the setting now. Best effort:
    False when it didn't answer, and then it is asked again in the
    background a few times (one retry run at a time; each asks for the
    newest state, since the core reads the database itself)."""
    if await _post_reconcile():
        return True
    running = _RETRYING["task"]
    if running is None or running.done():
        _RETRYING["task"] = asyncio.get_running_loop().create_task(_tell_core_again(),
                                                                   name="away-tell-core-again")
    return False


#: What the core last said about the hybrid protocol (``pq`` in
#: ``/v1/away/state``): only then are the signed documents v2 (PQ-HYBRID 5.3).
#: How long the first phone's enrolment waits for the house to say it speaks
#: DAC2 (or can't), R8M-HANDSHAKES-5.
PQ_FIRST_WAIT_SEC = 45.0

_CORE: dict[str, bool] = {"pq": False, "calls": False, "pq_pending": False, "pq_idle": False, "heard": False}


def _pq_unsettled() -> bool:
    """Whether this web process may not sign a v1 away document yet: the
    core hasn't answered it since it started (``heard``), or said the house
    can speak DAC2 but isn't ready (R8-DAC2-1). Until then it answers as for
    "starting": a phone never reads a house it hasn't heard from as one that
    "can't" (Security, R8-DAC2-1 web gap)."""
    return not _CORE["heard"] or _CORE["pq_pending"]


async def core_state(device_id: str) -> tuple[str | None, int | None]:
    """The core's word on the away onion for this phone, as ``(state,
    seconds_left)``: ``ready``, ``publishing`` (Tor has its key; the
    descriptor carrying it is probably still on its way), ``starting``, or
    None (not running); ``starting`` when it doesn't answer.
    ``seconds_left`` is the core's estimate of the publishing window left
    (an int, never negative), only while ``publishing``; else None."""
    import httpx

    headers = await service_auth_headers()
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            r = await client.get(f"{domovoi_url().rstrip('/')}/v1/away/state",
                                 params={"device": device_id}, headers=headers)
        if r.status_code == 200:
            said = r.json()
            _CORE["pq"] = said.get("pq") is True
            _CORE["calls"] = said.get("calls") is True
            # The house can speak DAC2 but isn't ready yet (R8-DAC2-1): no
            # v1 document is signed meanwhile, so a phone never reads a
            # house that is only starting as one that "can't".
            _CORE["pq_pending"] = said.get("pq_pending") is True and not _CORE["pq"]
            # Pending only because no listener runs yet (no phone is
            # enrolled): the first enrolment starts it (R8M-HANDSHAKES-5).
            _CORE["pq_idle"] = said.get("pq_idle") is True and _CORE["pq_pending"]
            _CORE["heard"] = True
            state = said.get("state")
            if state not in STATES:
                return None, None
            left = said.get("seconds_left")
            if state != "publishing" or not isinstance(left, int) or isinstance(left, bool):
                return state, None
            return state, max(0, left)
    except Exception as e:  # noqa: BLE001 — said as starting
        log.info("away chat: the core's state couldn't be read (%s)", type(e).__name__)
    return "starting", None


# ─── the phone's setup ───────────────────────────────────────────────────


class EnrollBody(BaseModel):
    # Plain strings, checked by hand: a validation echo must never carry a
    # key back out.
    tor_auth_pub: Any = None
    noise_pub: Any = None
    # Optional: the phone's nonce, echoed inside the signed document
    # (server_identity.away_doc) so an old signed answer can't be replayed
    # as this one. The health challenge's alphabet and cap.
    challenge: Any = None


def _identity() -> server_identity.ServerIdentity | None:
    """The house's server identity, the key the core made and proves on
    ``/api/health?challenge`` (both processes read the same
    ``<config dir>/server-identity.json``, as they do the away keys). Read
    fresh, never created here: a web process that can't read it signs
    nothing rather than sign with a key nobody pinned."""
    try:
        return server_identity.load_existing()
    except Exception as e:  # noqa: BLE001 — answered as "can't sign now"
        log.warning("away chat: the server identity couldn't be read (%s)", type(e).__name__)
        return None


def _bad_challenge(challenge: Any) -> bool:
    return challenge is not None and not (isinstance(challenge, str)
                                          and server_identity.valid_challenge(challenge))


def _signed(identity: server_identity.ServerIdentity, kind: str, device_id: str,
            keys: tuple[str, bytes], onion: str, house_noise_pub: str,
            challenge: str | None) -> dict[str, Any]:
    """The ``signed`` envelope over what the house holds for this phone
    (design note AWAY-ENROLL-SIGNING §3/§4): its keys as stored, the
    onion, the port, the house's away key, the protocol and now."""
    import time

    tor_auth_pub, noise_pub = keys
    # v2 (DAC2, the -v2 context) only while the core says the house speaks
    # it and its ML-DSA commitment exists; otherwise exactly 1.5.0's document.
    commitment = server_identity.pq_id_commitment(identity.path) if _CORE["pq"] else None
    doc = server_identity.away_doc(
        kind, device_id=device_id, noise_pub=away_keys.b64url(noise_pub), tor_auth_pub=tor_auth_pub,
        onion=onion, port=PORT, house_noise_pub=house_noise_pub,
        proto=wire.PROTO_PQ if commitment else wire.PROTO,
        issued_at=int(time.time()), challenge=challenge, pq_id_commitment=commitment,
        # "calls": 1 in the status document while the house carries calls
        # from away (CALLS.md 8.2); the enrolment document never says it.
        calls=kind == server_identity.AWAY_STATUS_KIND and _CORE["calls"])
    return identity.signed_away(doc)


def _signed_proto(signed: dict[str, Any]) -> int:
    """The ``proto`` inside a signed envelope's document (1, or 2 for a v2
    document), so the top-level answer can never disagree with it."""
    import json as _json

    doc = signed.get("doc")
    if isinstance(doc, str):
        doc = _json.loads(doc)
    if isinstance(doc, dict) and isinstance(doc.get("proto"), int):
        return int(doc["proto"])
    return wire.PROTO


@router.post(
    "/enroll",
    # The device tier without the pre-setup grace: no remote surface opens
    # on a house nobody has claimed (501 until an admin exists).
    dependencies=[Depends(require_device_after_setup)],
    responses={
        400: {"description": '{"code": "bad_key"}: a key has the wrong shape or length, or the two are the '
                             'same; {"code": "bad_challenge"}: the challenge has characters that can\'t be signed'},
        401: {"description": '{"code": "device_key_required"}, or the device tier\'s own answer'},
        403: {"description": '{"code": "lan_only"}: not called from the home network'},
        409: {"description": '{"code": "away_off" | "internet_off" | "guest"}'},
        503: {"description": '{"code": "starting"}: the house can speak DAC2 but is still starting, so '
                             'nothing was enrolled (a v1 answer would read as "can\'t"); or '
                             '{"code": "identity_unavailable"}: the server identity key can\'t be read, '
                             'so nothing was enrolled (the answer must be signed)'},
    },
)
async def enroll(body: EnrollBody, request: Request) -> Any:
    """Set away chat up for this phone, or replace both of its keys. The
    phone sends the public halves of two X25519 keys it made (Tor client
    authorization: 52 characters of upper-case base32; Noise static: 43
    characters of base64url); the answer is the away onion, its port, the
    house's away Noise key, the protocol number and whether the onion is
    ``ready``, still ``starting`` (the first phone's enrolment brings the
    away onion in, by a reload or Tor's start; later ones ride a batched
    reload) or ``publishing`` (Tor has the
    new key, and the onion's descriptor carrying it is on its way: about a
    minute; ``seconds_left`` then estimates how long, else null).

    ``signed`` (design note AWAY-ENROLL-SIGNING): the server identity
    key's signature over what the house now holds for this phone (its two
    keys as stored, the onion, port, house key, protocol, ``issued_at``,
    and the phone's ``challenge`` when it sent one). The app checks it
    against the identity it pinned before it keeps anything."""
    if not lan_caller(request):
        return _refused(403, "lan_only", "away chat is set up on the home network only")
    tor_raw = away_store.tor_auth_raw(body.tor_auth_pub) if isinstance(body.tor_auth_pub, str) else None
    noise = away_keys.unb64url(body.noise_pub, 32) if isinstance(body.noise_pub, str) else None
    if tor_raw is None or noise is None or tor_raw == noise or noise == bytes(32):
        return _refused(400, "bad_key", "a key has the wrong shape or length, or the two keys are the same")
    if not away_store.tor_auth_usable(tor_raw):
        # A small-order point would give Tor an all-zero secret for this
        # phone, so the away onion's descriptor could be read by anyone with
        # its address (Security, 2026-12-16).
        return _refused(400, "bad_key", "the phone's Tor key can't be used; make a new one")
    if _bad_challenge(body.challenge):
        return _refused(400, "bad_challenge", "the challenge is too long or has characters that can't be signed")
    # Before anything is stored: an answer the app can't verify is one it
    # refuses, and the house would be left holding keys nobody confirmed.
    identity = _identity()
    if identity is None:
        return _refused(503, "identity_unavailable",
                        "the house can't sign the answer right now; nothing was set up, try again")
    async with session_scope() as s:
        caller = await _caller(request, s)
        if isinstance(caller, JSONResponse):
            return caller
        device_id, key_hash = caller
        await core_state(device_id)  # refreshes what the core says about DAC2
        if _pq_unsettled() and not (_CORE["heard"] and _CORE["pq_idle"]):
            return _refused(503, "starting", "the house is still starting; nothing was set up, try again "
                                             "in a few minutes")
        first_pq_wait = _CORE["pq_idle"]
        state = await away_store.house_state(s)
        if state != "on":
            detail = ("an admin turned Chat from away off for the house" if state == "away_off"
                      else "the house's internet setting doesn't allow it")
            return _refused(409, state, detail)
        if await away_store.noise_taken(s, noise, device_id):
            return _refused(400, "bad_key", "that key is already in use")
        # The row as it was, put back exactly if the first-phone wait below
        # ends in a 503 ("nothing was set up"): its keys and its time, so an
        # enrolment that didn't count still doesn't (Security, round 8f).
        # Read under the same first_pq_wait the wait below runs under: a
        # refresh of _CORE in between must not leave the row unsaved.
        earlier = (await s.execute(text("SELECT * FROM away_phones WHERE device_id = :d"),
                                   {"d": device_id})).mappings().first() if first_pq_wait else None
        earlier = dict(earlier) if earlier is not None else None
        replaced = await away_store.enroll(s, device_id, key_hash, body.tor_auth_pub, noise)
        line = await away_store.note_enrolment(s, device_id, replaced)
        # Read back: the signature covers the keys as the house stored them.
        stored = await away_store.stored_keys(s, device_id, current=False)
    assert stored is not None  # written just above, in this transaction
    house_key = away_keys.noise_key(create=True)
    seed = away_keys.onion_seed(create=True)
    assert house_key is not None and seed is not None
    log.info("away chat: device %r %s", device_id,
             "set it up again (new keys)" if line["kind"] == "set_up_again" else "turned it on")
    await tell_core(request)
    state, left = await core_state(device_id)
    if first_pq_wait:
        # The first phone: the house starts speaking DAC2 only now (its
        # listener starts with this enrolment), so the answer waits, a
        # bounded time, for "ready" or an explicit "can't" and is signed
        # for what the house speaks. Neither: nothing is kept (R8M-HANDSHAKES-5).
        deadline = time.monotonic() + PQ_FIRST_WAIT_SEC
        while _pq_unsettled() and time.monotonic() < deadline:
            await asyncio.sleep(1.0)
            state, left = await core_state(device_id)
        if _pq_unsettled():
            async with session_scope() as s:
                if earlier is None:
                    await away_store.revoke(s, device_id)
                else:
                    cols = [c for c in earlier if c != "device_id"]
                    await s.execute(text(
                        "UPDATE away_phones SET " + ", ".join(f"{c} = :{c}" for c in cols) + " WHERE device_id = :device_id"),
                        earlier)
            await tell_core(request)
            return _refused(503, "starting", "the house is still starting; nothing was set up, try again "
                                             "in a few minutes")
    onion = away_keys.onion_address(seed)
    house_pub = away_keys.b64url(away_keys.noise_public(house_key))
    signed = _signed(identity, server_identity.AWAY_ENROLL_KIND, device_id, stored, onion, house_pub,
                     body.challenge)
    return {
        "onion": onion,
        "port": PORT,
        "house_noise_pub": house_pub,
        # The same protocol the signed document says (2 for a v2 document):
        # the phones require every top-level field to match it.
        "proto": _signed_proto(signed),
        "state": state if state in ("ready", "publishing") else "starting",
        "seconds_left": left if state == "publishing" else None,
        "signed": signed,
    }


@router.delete("/enroll", dependencies=DEVICE)
async def unenroll(request: Request) -> Any:
    """Turn away chat off for this phone (or it is unpairing): its keys are
    revoked at once for the Noise check, and its Tor key goes in the next
    batched reload. Always ``{"ok": true}``, enrolled or not."""
    if not lan_caller(request):
        return _refused(403, "lan_only", "away chat is set up on the home network only")
    async with session_scope() as s:
        presented = chat_access.presented_device_key(request)
        found = await chat_access.device_for_key(s, presented)
        dropped = bool(found) and await away_store.revoke(s, found[0])
    if dropped:
        assert found is not None
        log.info("away chat: device %r turned it off", found[0])
        await tell_core(request)
    return {"ok": True}


@router.get(
    "/status",
    dependencies=DEVICE,
    responses={400: {"description": '{"code": "bad_challenge"}: the challenge has characters that can\'t be signed'}},
)
async def status(
    request: Request,
    challenge: str | None = Query(None, max_length=server_identity.CHALLENGE_MAX_LEN,
                                  description="the phone's nonce, echoed inside ``signed.doc``"),
) -> Any:
    """Why the away onion can or can't be reached, for the app at home
    (the onion itself never says): the house's state (``on``,
    ``away_off``, ``internet_off``), whether this phone is enrolled, and
    whether its onion is ``ready``, ``publishing`` or ``starting`` (null
    when it isn't enrolled or the house has it off). ``seconds_left``:
    while ``publishing``, about how many seconds are left (an int, never
    negative); null otherwise.

    ``signed``, only while this phone is enrolled (design note
    AWAY-ENROLL-SIGNING §4): the server identity key's signature over what
    the house holds for it NOW (kind ``away_status``), so the app catches
    keys that aren't its own and enrols again. With ``?challenge=`` the
    document carries it, so an old answer can't be replayed as this one."""
    if _bad_challenge(challenge):
        return _refused(400, "bad_challenge", "the challenge is too long or has characters that can't be signed")
    async with session_scope() as s:
        house = await away_store.house_state(s)
        found = await chat_access.device_for_key(s, chat_access.presented_device_key(request))
        stored = await away_store.stored_keys(s, found[0]) if found else None
        enrolled = stored is not None
    state: str | None = None
    left: int | None = None
    if enrolled and house == "on":
        assert found is not None
        state, left = await core_state(found[0])
        if state not in ("ready", "publishing"):
            await tell_core(request)  # nudge: a word that didn't arrive
            state = "starting"
    answer: dict[str, Any] = {"house": house, "enrolled": enrolled, "state": state,
                              "seconds_left": left if state == "publishing" else None}
    if enrolled:
        assert found is not None and stored is not None
        identity = _identity()
        house_key = away_keys.noise_key()
        seed = away_keys.onion_seed()
        # Enrolled means both were made at its enrolment; should either be
        # unreadable (or the identity), the answer goes unsigned, which the
        # app treats as "can't check": never a signature over a guess.
        if identity is not None and house_key is not None and seed is not None \
                and not _pq_unsettled():
            answer["signed"] = _signed(
                identity, server_identity.AWAY_STATUS_KIND, found[0], stored,
                away_keys.onion_address(seed), away_keys.b64url(away_keys.noise_public(house_key)),
                challenge)
    return answer


# ─── System → Chat from away ─────────────────────────────────────────────


@router.get(
    "/calls",
    dependencies=ADMIN_READ,
    responses={502: {"description": "the Domovoi server didn't answer"}},
)
async def calls_status(request: Request) -> Any:
    """Whether calls from away are on, and if not, why, in one sentence:
    ``{"on", "reason", "detail", "helper": {"running", "call_audio"}}``. The
    core knows (it runs the helper); the caller's own credentials go with the
    question, so it applies its admin tier too."""
    return bridge_response(*await get_admin("/v1/admin/away/calls", headers=auth_forward_headers(request)))


@router.get("/phones", dependencies=ADMIN_READ)
async def list_phones() -> dict[str, Any]:
    """The house setting and every phone that set away chat up: its name,
    platform, when it first did (``enrolled_at``), when it last enrolled
    or replaced its keys (``last_enrolled_at``), and whether it counts now
    (``current``: false once the device lost the key it enrolled with, or
    became a shared screen). ``log``: one line per enrolment and key
    replacement, newest first (``{at, device_id, name, kind}``, ``kind``
    ``enrolled`` or ``set_up_again``), so a surprise enrolment is seen.
    ``pq`` per phone: ``protected``, ``needs_update`` or null
    (``away_store.phone_pq``)."""
    async with session_scope() as s:
        on = await away_store.setting_on(s)
        house = await away_store.house_state(s)
        phones = await away_store.list_for_admin(s)
        lines = await away_store.enrolment_log(s)
    if phones:
        await core_state(phones[0]["device_id"])  # refreshes _CORE["pq"]: does the house speak DAC2 now
    house_pq = _CORE["heard"] and _CORE["pq"]
    for p in phones:
        p["pq"] = away_store.phone_pq(house_pq=house_pq, current=p["current"],
                                      pinned=p.pop("_pinned"), dac2=p.pop("_dac2"))
    return {"on": on, "house": house, "phones": phones, "log": lines}


@router.delete("/phones/{device_id}", dependencies=ADMIN_WRITE)
async def remove_phone(device_id: str, request: Request) -> dict[str, Any]:
    """Remove one phone's away chat: the same as the phone turning it off."""
    if not 1 <= len(device_id) <= 64:
        raise HTTPException(status_code=404, detail="no such phone")
    async with session_scope() as s:
        dropped = await away_store.revoke(s, device_id)
    if not dropped:
        raise HTTPException(status_code=404, detail="no such phone")
    log.info("away chat: an admin removed device %r", device_id)
    await tell_core(request)
    return {"ok": True}


class SettingBody(BaseModel):
    on: bool = Field(..., description="Chat from away on (the default) or off for the house")


@router.put("/setting", dependencies=ADMIN_WRITE)
async def put_setting(body: SettingBody, request: Request) -> dict[str, Any]:
    """Turn "Chat from away" on or off for the house. Off removes the away
    onion (enrolled phones keep their keys and work again when it's back
    on); open connections are closed with ``BYE away_off``."""
    async with session_scope() as s:
        await away_store.set_setting(s, body.on)
        house = await away_store.house_state(s)
    log.info("away chat: an admin turned it %s", "on" if body.on else "off")
    await tell_core(request)
    return {"on": body.on, "house": house}


# ─── the core's relay ────────────────────────────────────────────────────


async def require_bridge(request: Request) -> None:
    """The away bridge route's own gate, on top of the device tier: a
    loopback caller presenting the core's bridge secret of this start."""
    peer = request.client.host if request.client else ""
    try:
        loopback = ipaddress.ip_address(peer).is_loopback
    except ValueError:
        loopback = False
    if not loopback or not away_keys.bridge_matches(request.headers.get(BRIDGE_HEADER.lower())):
        raise HTTPException(status_code=401, detail="not the core's away bridge")


class BridgeBody(BaseModel):
    device_id: str = Field(..., min_length=1, max_length=64)
    noise_pub: str = Field(..., min_length=64, max_length=64)
    request: dict[str, Any]
    picture: str = Field("", max_length=1_500_000)


@router.post("/bridge", include_in_schema=False,
             dependencies=[Depends(require_device), Depends(require_bridge)])
async def bridge(body: BridgeBody) -> StreamingResponse:
    """One phone request, through the home chat code; one JSON line per
    message back (``{"k": "resp"|"event"|"err"|"bye", "b": {...}, "end":
    bool}``). The reply goes on (and is stored) if this stream is cut."""
    from web.backend import away_bridge

    stream = away_bridge.handle(body.device_id, body.noise_pub, body.request, body.picture)
    return StreamingResponse(stream, media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
