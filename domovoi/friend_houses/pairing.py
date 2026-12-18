"""A friend request: one exchange on the inviting house's pairing address.

Friend Houses ("serverless messaging and friend system between households").
House B imported A's friend file; it now connects to A's **pairing onion**
(an open onion that exists only while A has unused friend files) and asks.

On the wire, after the ``DFP1`` preface, all of it inside Noise
``IKpsk2`` (A's session key from the file; psk = the file's invite secret)::

    B -> A  message 1   invite id (16) + commitment to B's house key and nB (32)
    A -> B  message 2   nA (32)                       [psk proven by A]
    B -> A  transport   nB (32) + the request         [psk proven by B]
    A -> B  transport   0x01 "received"

The request is B's signed address statement (its identity, session key and
main onion), a **reach key** for A (the private half of a Tor client key B
has already authorized, so A can answer on B's main onion when it accepts)
and the name B calls itself.

**The 6-digit code** (owner decision 14; 6 digits since pairing v2, in
1.5.0): both sides compute
``SHA-256("domovoi-fh-code-v3" ‖ h ‖ A ‖ B ‖ nA ‖ nB) mod 1,000,000``,
where h is the Noise handshake hash. B commits to **its house key and nB**
before it sees nA, and A sends nA before it sees nB, so someone who
swapped the file and sits between the two houses can't steer either code:
not by choosing a nonce, and not by generating house keys after seeing nA
(audit R6 FH-1: the first version committed to nB alone, and the house key
that arrives later could be ground to any code in under a second). A swap
survives a comparison with a 1-in-1,000,000 chance per run. A run broken
off after the nonces are out counts as a try on the file: the inviter
closes the file after :data:`ABANDONED_MAX` of them, and the asker stops
retrying on its own after one (finding 13).

**Versions.** This is pairing v2: preface ``DFP2``, its own Noise prologue
and code context, so its handshake hash and code can't be mixed with v1's
(4 digits, ``DFP1``). The version is also the friend file's signed version
byte (:mod:`domovoi.friend_houses.friend_file`), so a house asks only with
a v2 file and answers only v2. v1 isn't spoken at all, in either role:
there is nothing to fall back to, so nobody can talk a house into the
4-digit code. Friends made with v1 stay friends; pairing is only how they
met, and the session protocol (:mod:`domovoi.friend_houses.session`) is
unchanged.

Nothing in a request is trusted until the handshake proved the file's
secret, the statement's signature checks out, and the statement names the
very session key the handshake authenticated.
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets
import struct
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from domovoi.friend_houses import friend_file as ff
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import pq
from domovoi.friend_houses import session as fs
from domovoi.friend_houses.noise import TAGLEN, Handshake, NoiseError, Transport

PROTOCOL_VERSION = 2
PREFACE = b"DFP2"
PROLOGUE = b"domovoi-fh-pairing-v2"
CODE_CONTEXT = b"domovoi-fh-code-v3"
COMMIT_CONTEXT = b"domovoi-fh-code-commit-v3"
CODE_DIGITS = 6
TIMEOUT_SEC = 60.0

_MSG1_PAYLOAD = 16 + 32
_MSG1_SIZE = 32 + 32 + TAGLEN + _MSG1_PAYLOAD + TAGLEN
_MSG2_SIZE = 32 + 32 + TAGLEN
_REQUEST_FIXED = struct.Struct(f">32s{fid.STATEMENT_SIZE}s32sB")  # nB, statement, reach key, name length
_REQUEST_MAX = _REQUEST_FIXED.size + ff.NAME_MAX_BYTES + TAGLEN
# Pairing v3 (1.6.0, PQ-HYBRID 2.4): DFP3, hybrid. Message 1 adds the ML-KEM
# version byte and the asker's encapsulation key, message 2 the ciphertext;
# the transport runs on the combined keys (label "fh-pairing") and the code
# is computed over h_pq with its own context. The request carries a v2
# statement. The psk (the invite secret) is unchanged.
PREFACE_V3 = b"DFP3"
PROLOGUE_V3 = b"domovoi-fh-pairing-v3-pq"
CODE_CONTEXT_V4 = b"domovoi-fh-code-v4"
_MSG1_PAYLOAD_V3 = _MSG1_PAYLOAD + 1 + pq.EK_SIZE
_MSG1_SIZE_V3 = 32 + 32 + TAGLEN + _MSG1_PAYLOAD_V3 + TAGLEN
_MSG2_SIZE_V3 = 32 + 32 + pq.CT_SIZE + TAGLEN
_REQUEST_FIXED_V3 = struct.Struct(f">32s{fid.STATEMENT_V2_SIZE}s32sB")
_REQUEST_MAX_V3 = _REQUEST_FIXED_V3.size + ff.NAME_MAX_BYTES + TAGLEN
_RECEIVED = b"\x01"
# 1.6.0: the inviting house is at its friend limit. Sent in place of
# "received", only after the whole request checked out (so only someone
# holding the friend file learns it). A house before this version doesn't
# know the byte and treats it like any other refusal.
_FULL = b"\x02"


class PairingRefused(Exception):
    """The request didn't go through. Never says why to the other end.

    ``after_nonces`` is true when both nonces had already been exchanged:
    the code for that run could be worked out, so the run counts as a try
    on the friend file (see :data:`ABANDONED_MAX` and ``friending``)."""

    def __init__(self, *args: object, after_nonces: bool = False) -> None:
        super().__init__(*args)
        self.after_nonces = after_nonces


class PairingFull(PairingRefused):
    """The inviting house has as many friends as Domovoi supports."""


#: Runs on one friend file that the asker broke off after the inviter's
#: nonce was sent, before the file is closed. Each such run is one guess
#: at the code, so the file allows only this many.
ABANDONED_MAX = 3


def commitment(nonce: bytes, house_key: bytes) -> bytes:
    """What the asking house commits to before it sees the inviter's
    nonce: its nonce AND its identity, so neither can be chosen later."""
    return hashlib.sha256(COMMIT_CONTEXT + house_key + nonce).digest()


def code(handshake_hash: bytes, inviter_house: bytes, asker_house: bytes, n_inviter: bytes,
         n_asker: bytes, *, v3: bool = False) -> str:
    """The 6-digit code. Pairing v3 passes ``h_pq`` as the handshake hash
    and uses its own context, so v2 and v3 codes are kept apart."""
    digest = hashlib.sha256((CODE_CONTEXT_V4 if v3 else CODE_CONTEXT) + handshake_hash + inviter_house + asker_house
                            + n_inviter + n_asker).digest()
    return f"{int.from_bytes(digest, 'big') % 10 ** CODE_DIGITS:0{CODE_DIGITS}d}"


def is_code(value: object) -> bool:
    """A code this house's pairing makes: exactly :data:`CODE_DIGITS` digits."""
    return isinstance(value, str) and len(value) == CODE_DIGITS and value.isascii() and value.isdigit()


@dataclass(frozen=True)
class Request:
    """A friend request as the inviting house received it."""

    invite_id: bytes
    statement: fid.AddressStatement
    reach_private: bytes
    name: str
    code: str
    version: int = 2  # the pairing it came over: 2 (DFP2) or 3 (DFP3, hybrid)

    @property
    def house_key(self) -> bytes:
        return self.statement.house_key


async def _send(writer: asyncio.StreamWriter, data: bytes) -> None:
    writer.write(fs.frame(data))
    await writer.drain()


async def ask(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    file: ff.FriendFile,
    keys: fid.HouseKeys,
    statement: fid.AddressStatement,
    reach_private: bytes,
    name: str,
) -> str:
    """House B's side, over a stream already connected to A's pairing onion.
    Returns the 6-digit code. Raises :class:`PairingRefused`.

    The friend file's signed version decides the pairing: a v3 file is
    asked with DFP3 only (hybrid, ``statement`` must be v2), a v2 file with
    DFP2. Nothing falls back."""
    v3 = file.version >= ff.VERSION_PQ
    if v3 and statement.version != fid.STATEMENT_V2:
        raise PairingRefused("this house can't ask with a v3 friend file now")
    hs = Handshake("IKpsk2", initiator=True, prologue=PROLOGUE_V3 if v3 else PROLOGUE,
                   static=keys.session, remote_static=file.session_key, psk=file.invite_secret)
    n_asker = secrets.token_bytes(32)
    after_nonces = False
    try:
        first = file.invite_id + commitment(n_asker, keys.house_key)
        private = ek = None
        if v3:
            try:
                private, ek = pq.generate()
            except pq.PQUnavailable as exc:
                raise PairingRefused("this house can't do ML-KEM now") from exc
            first += bytes([pq.PQ_VERSION]) + ek
        writer.write((PREFACE_V3 if v3 else PREFACE) + fs.frame(hs.write_message(first)))
        await writer.drain()
        msg2 = await fs.read_frame(reader, max_size=_MSG2_SIZE_V3 if v3 else _MSG2_SIZE,
                                   timeout=TIMEOUT_SEC)
        second = hs.read_message(msg2)
        if len(second) != (32 + pq.CT_SIZE if v3 else 32):
            raise PairingRefused("bad answer")
        n_inviter = second[:32]
        after_nonces = True
        if v3:
            ct = second[32:]
            try:
                ss = pq.decapsulate(private, ct)
            except pq.PQRefused as exc:
                raise PairingRefused("bad answer", after_nonces=True) from exc
            transport = hs.hybrid_transport(ss, ek, ct, pq.LABEL_PAIRING)
            fixed = _REQUEST_FIXED_V3
        else:
            transport = hs.transport()
            fixed = _REQUEST_FIXED
        name_bytes = ff.clean_name(name).encode("utf-8")
        request = fixed.pack(n_asker, statement.to_bytes(), reach_private, len(name_bytes)) + name_bytes
        await _send(writer, transport.encrypt(request))
        reply = await fs.read_frame(reader, max_size=1 + TAGLEN, timeout=TIMEOUT_SEC)
        answer_byte = transport.decrypt(reply)
        if answer_byte == _FULL:
            writer.close()
            raise PairingFull("the other house has the most friends it can have")
        if answer_byte != _RECEIVED:
            raise PairingRefused("not received", after_nonces=True)
    except (NoiseError, fs.SessionRefused, ConnectionError) as exc:
        writer.close()  # don't leave the other end waiting for a request
        raise PairingRefused("the other house didn't take the request",
                             after_nonces=after_nonces) from exc
    return code(transport.handshake_hash, file.house_key, keys.house_key, n_inviter, n_asker,
                v3=v3)


async def answer(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    keys: fid.HouseKeys | fid.ListenerKeys,
    invite_open: Callable[[bytes], Awaitable[bool]],
    invite_secret: Callable[[bytes], bytes] | None = None,
    nonce_sent: Callable[[bytes], None] | None = None,
    hybrid: bool = False,
    invite_version: Callable[[bytes], int] | None = None,
    full: Callable[[], bool] | None = None,
) -> Request:
    """House A's side, on its pairing listener. ``invite_open(id)`` says
    whether that invite is unused and unexpired. ``nonce_sent(id)`` is
    called once this side's nonce has gone out: from then on a run that
    doesn't finish counts against the invite. Raises
    :class:`PairingRefused` for anything else, without a word to the caller.

    ``hybrid``: this house passed the ML-KEM start-up check (core and
    listener), so DFP3 is answered. ``invite_version(id)`` is the friend
    file version that invite handed out (2 when not given): a v3 invite is
    answered only on DFP3, a v2 one only on DFP2."""
    try:
        preface = await asyncio.wait_for(reader.readexactly(len(PREFACE)), TIMEOUT_SEC)
    except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError) as exc:
        raise PairingRefused("no preface") from exc
    v3 = hybrid and preface == PREFACE_V3
    if preface != PREFACE and not v3:
        raise PairingRefused("unknown protocol")  # v1 (DFP1) included: never answered
    try:
        msg1 = await fs.read_frame(reader, max_size=_MSG1_SIZE_V3 if v3 else _MSG1_SIZE,
                                   timeout=TIMEOUT_SEC)
        hs = Handshake("IKpsk2", initiator=False, prologue=PROLOGUE_V3 if v3 else PROLOGUE,
                       static=keys.session)
        first = hs.read_message(msg1)
        if len(first) != (_MSG1_PAYLOAD_V3 if v3 else _MSG1_PAYLOAD):
            raise PairingRefused("bad first message")
        invite_id, commit = first[:16], first[16:48]
        wanted = invite_version(invite_id) if invite_version is not None else ff.VERSION
        if wanted != (ff.VERSION_PQ if v3 else ff.VERSION):
            raise PairingRefused("no such invite")  # the file's version picks the pairing
        if not await invite_open(invite_id):
            raise PairingRefused("no such invite")
        hs.provide_psk(invite_secret(invite_id) if invite_secret is not None else keys.invite_secret(invite_id))
        n_inviter = secrets.token_bytes(32)
        second = n_inviter
        if v3:
            if first[48] != pq.PQ_VERSION:
                raise PairingRefused("bad first message")
            ek = first[49:]
            try:
                ss, ct = pq.encapsulate(ek)  # FIPS 203's key check first (L2)
            except pq.PQRefused as exc:
                raise PairingRefused("handshake failed") from exc
            second += ct
        await _send(writer, hs.write_message(second))
        if nonce_sent is not None:
            nonce_sent(invite_id)
        transport: Transport = (hs.hybrid_transport(ss, ek, ct, pq.LABEL_PAIRING) if v3
                                else hs.transport())
        sealed = await fs.read_frame(reader, max_size=_REQUEST_MAX_V3 if v3 else _REQUEST_MAX,
                                     timeout=TIMEOUT_SEC)
        request = transport.decrypt(sealed)  # fails unless the caller held the file
    except (NoiseError, fs.SessionRefused, ConnectionError) as exc:
        raise PairingRefused("handshake failed") from exc
    fixed = _REQUEST_FIXED_V3 if v3 else _REQUEST_FIXED
    if len(request) < fixed.size:
        raise PairingRefused("request too short")
    n_asker, raw_statement, reach_private, name_len = fixed.unpack(request[: fixed.size])
    if len(request) != fixed.size + name_len or name_len > ff.NAME_MAX_BYTES:
        raise PairingRefused("request has the wrong size")
    statement = fid.AddressStatement.parse(raw_statement)
    if statement is None or not secrets.compare_digest(statement.session_key, hs.remote_static or b""):
        raise PairingRefused("statement doesn't match the caller")
    if not secrets.compare_digest(commitment(n_asker, statement.house_key), commit):
        raise PairingRefused("commitment doesn't match")  # a house key chosen after nA
    if secrets.compare_digest(statement.house_key, keys.house_key):
        raise PairingRefused("a house can't befriend itself")
    try:
        name = ff.clean_name(request[fixed.size:].decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise PairingRefused("bad name") from exc
    if full is not None and full():
        try:
            await _send(writer, transport.encrypt(_FULL))
        except (NoiseError, ConnectionError) as exc:
            raise PairingRefused("stream ended") from exc
        raise PairingFull("at the friend limit")
    try:
        await _send(writer, transport.encrypt(_RECEIVED))
    except (NoiseError, ConnectionError) as exc:
        raise PairingRefused("stream ended") from exc
    return Request(invite_id, statement, reach_private, name,
                   code(transport.handshake_hash, keys.house_key, statement.house_key,
                        n_inviter, n_asker, v3=v3), 3 if v3 else 2)
