"""A house's Friend Houses keys, its signatures and its address statements.

Friend Houses ("serverless messaging and friend system between households")
identifies a house by its **house key** (Ed25519). Friends know the house by
that key; everything a house says about itself is signed with it.

Beside it sits the **session key** (X25519), the house's static key in the
Noise handshakes (:mod:`domovoi.friend_houses.noise`). It is a separate key,
never derived from the house key, and it is bound to the house key by the
signed **address statement**: "my session key is S and my onion address is
O, as of time T".

Where the keys live
-------------------
One JSON file, ``<config dir>/friend-houses/house-keys.json``, mode 0600,
written the same way as the server identity (domovoi/server_identity.py):
never world-readable, not even between create and chmod. The keys are
deliberately **not** in Postgres, so the database dump the update unit takes
before every update never holds them. The file is created only when an
admin turns Friend Houses on; a house that never does has no keys.

Losing this file means a new identity: every friend has to be friended
again. The dashboard says so plainly.

Signatures
----------
Every signature covers a **context string** first (threat-model finding 17),
so a signature made for one purpose can never be replayed as another. The
signed bytes are ``len(context) || context || body``.

Address statements count in unix seconds
----------------------------------------
Friends keep the newest statement they have seen and refuse older ones
(finding 4). The counter is the issue time in seconds, not a stored number,
so a house whose database was rolled back by a failed update still issues
statements newer than anything its friends hold (finding 16).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import struct
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from domovoi import crypto_backend
from domovoi.friend_houses.noise import public_bytes

log = logging.getLogger(__name__)

KEYS_SCHEMA = 1

# ─── signing contexts ─────────────────────────────────────────────────────
# One per use. Never reuse one for a second purpose; add a new string.
CTX_ADDRESS = b"domovoi-fh-address-v1"
# Address statement v2 (1.6.0, PQ-HYBRID 3): adds flags and the commitment
# to this house's ML-DSA-65 key. Its own context, so a v1 signature can
# never pass as a v2 statement (or the other way round).
CTX_ADDRESS_V2 = b"domovoi-fh-address-v2"
CTX_RETIRE = b"domovoi-fh-retire-v1"
CTX_FRIEND_FILE = b"domovoi-fh-friend-file-v1"
CTX_MESSAGE = b"domovoi-fh-message-v1"
# A share offer or its answer (1.6.0, FRIEND-SHARES 5.3): its own context,
# so a share can never pass as a message.
CTX_SHARE = b"domovoi-fh-share-v1"
# "This house removed you as a friend" (1.6.0, goodbye.py): its own context.
CTX_UNFRIEND = b"domovoi-fh-unfriend-v1"
# Not signing contexts: derivation labels for friend shares. The photo id
# key (a photo's id for one friend, FRIEND-SHARES 1.3, security F4) and the
# sender handle key (a person's handle, the same for every friend).
CTX_PHOTO_ID = b"domovoi-fh-photo-id-v1"
CTX_SENDER_HANDLE = b"domovoi-fh-sender-handle-v1"
# Not a signing context: the derivation label for invite secrets.
CTX_INVITE_SECRET = b"domovoi-fh-invite-secret-v1"
_CONTEXTS = frozenset({CTX_ADDRESS, CTX_ADDRESS_V2, CTX_RETIRE, CTX_FRIEND_FILE, CTX_MESSAGE, CTX_SHARE,
                       CTX_UNFRIEND})


def signed_bytes(context: bytes, body: bytes) -> bytes:
    """What a signature actually covers: the context, length-prefixed, then
    the body."""
    if context not in _CONTEXTS:
        raise ValueError(f"unknown signing context {context!r}")
    return bytes([len(context)]) + context + body


def verify(house_key: bytes, context: bytes, body: bytes, signature: bytes) -> bool:
    """Check a friend's signature. Never raises on hostile input."""
    if len(house_key) != 32 or len(signature) != 64:
        return False
    try:
        return crypto_backend.ed25519_verify(house_key, signed_bytes(context, body), signature)
    except Exception:  # noqa: BLE001 — any malformed input is just "no"
        return False


def fingerprint(house_key: bytes) -> str:
    """``SHA256:<base64>``: the same style as the server identity's."""
    digest = hashlib.sha256(house_key).digest()
    return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")


# ─── onion addresses ──────────────────────────────────────────────────────

_ONION_VERSION = b"\x03"


def onion_address(onion_key: bytes) -> str:
    """The v3 ``.onion`` address for a 32-byte onion service public key."""
    if len(onion_key) != 32:
        raise ValueError("an onion key is 32 bytes")
    checksum = hashlib.sha3_256(b".onion checksum" + onion_key + _ONION_VERSION).digest()[:2]
    raw = onion_key + checksum + _ONION_VERSION
    return base64.b32encode(raw).decode("ascii").lower() + ".onion"


_P = 2**255 - 19
_D = -121665 * pow(121666, _P - 2, _P) % _P


def valid_onion_key(onion_key: bytes) -> bool:
    """Whether 32 bytes are an Ed25519 public key's encoding (the point
    decodes), which every v3 onion service key is. A friend's address is
    its own claim: a made-up one must never reach a Tor key file
    (R8M-FRIEND, the lane's open question)."""
    if not isinstance(onion_key, (bytes, bytearray)) or len(onion_key) != 32:
        return False
    y = int.from_bytes(onion_key, "little") & ((1 << 255) - 1)
    if y >= _P:
        return False
    u, v = (y * y - 1) % _P, (_D * y * y + 1) % _P
    if v == 0:
        return False
    x2 = u * pow(v, _P - 2, _P) % _P
    if x2 == 0:
        return not onion_key[31] & 0x80
    return pow(x2, (_P - 1) // 2, _P) == 1


def parse_onion(address: str) -> bytes | None:
    """The onion key inside a v3 address, or None if it isn't a valid one."""
    if not isinstance(address, str):
        return None
    text = address.strip().lower()
    if text.endswith(".onion"):
        text = text[: -len(".onion")]
    if len(text) != 56:
        return None
    try:
        raw = base64.b32decode(text.upper())
    except (ValueError, TypeError):
        return None
    key, checksum, version = raw[:32], raw[32:34], raw[34:]
    if version != _ONION_VERSION:
        return None
    expected = hashlib.sha3_256(b".onion checksum" + key + version).digest()[:2]
    return key if secrets.compare_digest(checksum, expected) else None


# ─── address statements ───────────────────────────────────────────────────

_STATEMENT = struct.Struct(">B32s32s32sQ")  # version, house, session, onion, issued_at
STATEMENT_VERSION = 1
STATEMENT_SIZE = _STATEMENT.size + 64
# v2 (1.6.0): ... issued_at, flags u8, pq_commit[32]. 202 bytes signed.
_STATEMENT_V2 = struct.Struct(">B32s32s32sQB32s")
STATEMENT_V2 = 2
STATEMENT_V2_SIZE = _STATEMENT_V2.size + 64
#: v2 flags bit 0: this house speaks DFH2 (the hybrid session handshake).
FLAG_HYBRID = 0x01
_KNOWN_FLAGS = FLAG_HYBRID


@dataclass(frozen=True)
class AddressStatement:
    """A signed address statement: v1 (169 bytes) or v2 (202 bytes, with
    ``flags`` and ``pq_commit``, the SHA-256 of the house's ML-DSA-65
    public key). Which one is decided by the size, then the version byte,
    then the signature under that version's own context."""

    house_key: bytes
    session_key: bytes
    onion_key: bytes
    issued_at: int
    signature: bytes
    version: int = STATEMENT_VERSION
    flags: int = 0
    pq_commit: bytes = b""

    @property
    def onion(self) -> str:
        return onion_address(self.onion_key)

    @property
    def hybrid(self) -> bool:
        """A v2 statement that says this house speaks DFH2."""
        return self.version >= STATEMENT_V2 and bool(self.flags & FLAG_HYBRID)

    def body(self) -> bytes:
        if self.version == STATEMENT_V2:
            return _STATEMENT_V2.pack(STATEMENT_V2, self.house_key, self.session_key, self.onion_key,
                                      self.issued_at, self.flags, self.pq_commit)
        return _STATEMENT.pack(
            STATEMENT_VERSION, self.house_key, self.session_key, self.onion_key, self.issued_at
        )

    def to_bytes(self) -> bytes:
        return self.body() + self.signature

    @classmethod
    def parse(cls, data: bytes) -> AddressStatement | None:
        """A verified statement, or None. Checks size, version and signature
        before anything is trusted."""
        if not isinstance(data, (bytes, bytearray)):
            return None
        if len(data) == STATEMENT_V2_SIZE:
            body, signature = bytes(data[: _STATEMENT_V2.size]), bytes(data[_STATEMENT_V2.size:])
            version, house, session, onion, issued_at, flags, commit = _STATEMENT_V2.unpack(body)
            if version != STATEMENT_V2 or flags & ~_KNOWN_FLAGS:
                return None
            if not verify(house, CTX_ADDRESS_V2, body, signature):
                return None
            return cls(house, session, onion, issued_at, signature, STATEMENT_V2, flags, commit)
        if len(data) != STATEMENT_SIZE:
            return None
        body, signature = bytes(data[: _STATEMENT.size]), bytes(data[_STATEMENT.size:])
        version, house, session, onion, issued_at = _STATEMENT.unpack(body)
        if version != STATEMENT_VERSION:
            return None
        if not verify(house, CTX_ADDRESS, body, signature):
            return None
        return cls(house, session, onion, issued_at, signature)

    def supersedes(self, other: AddressStatement | None, *, dialled: bytes | None = None) -> bool:
        """Whether a friend holding ``other`` should take this one instead:
        newer, or of the same issue time naming another address when it
        answered a call on an address it doesn't name (``dialled``: a house
        signs its hidden addresses' statements together; presence.saw)."""
        if other is None:
            return True
        return self.house_key == other.house_key and (
            self.issued_at > other.issued_at
            or (self.issued_at == other.issued_at and self.onion_key != other.onion_key
                and dialled is not None and self.onion_key != dialled))


# ─── the key file ─────────────────────────────────────────────────────────


MLDSA_SEED_SIZE = 32


def mldsa_public(seed: bytes) -> bytes:
    """The ML-DSA-65 public key (1,952 bytes) for a 32-byte seed."""
    from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey

    return MLDSA65PrivateKey.from_seed_bytes(seed).public_key().public_bytes_raw()


def pq_commitment(mldsa_public_key: bytes) -> bytes:
    """What address statement v2 carries: ``SHA-256(mldsa_pub)``."""
    return hashlib.sha256(mldsa_public_key).digest()


@dataclass(frozen=True)
class HouseKeys:
    house_seed: bytes
    session_private: bytes
    path: Path | None = None
    # The house's ML-DSA-65 seed (1.6.0, PQ-HYBRID 3 "commit now, sign
    # later"): only its commitment is ever sent; nothing signs with it yet.
    mldsa_seed: bytes | None = None

    @property
    def pq_commit(self) -> bytes | None:
        if self.mldsa_seed is None:
            return None
        return pq_commitment(mldsa_public(self.mldsa_seed))

    @property
    def house_key(self) -> bytes:
        return crypto_backend.ed25519_public_key(self.house_seed)

    @property
    def session(self) -> X25519PrivateKey:
        return X25519PrivateKey.from_private_bytes(self.session_private)

    @property
    def session_key(self) -> bytes:
        return public_bytes(self.session)

    @property
    def fingerprint(self) -> str:
        return fingerprint(self.house_key)

    def sign(self, context: bytes, body: bytes) -> bytes:
        return crypto_backend.ed25519_sign(self.house_seed, signed_bytes(context, body))

    def invite_secret(self, invite_id: bytes) -> bytes:
        """The secret in the friend file for ``invite_id``. Derived, never
        stored: a database dump holds no invite secret, and a friend file
        stops working as soon as its invite row is gone."""
        import hmac

        if len(invite_id) != 16:
            raise ValueError("an invite id is 16 bytes")
        return hmac.new(self.house_seed, CTX_INVITE_SECRET + invite_id, hashlib.sha256).digest()

    def photo_id(self, friend_house: bytes, original_sha256: bytes, resized: bool) -> bytes:
        """A photo's 16-byte id for one friend (FRIEND-SHARES 1.3): stable
        for the same original and setting, so a photo in two albums or sent
        twice is recognised; keyed with this house's secret and the friend
        (security F4), so it never reveals the original's hash and two
        friends can't compare ids to learn they got the same photo."""
        if len(friend_house) != 32 or len(original_sha256) != 32:
            raise ValueError("a house key and a SHA-256 are 32 bytes")
        key = hmac.new(self.house_seed, CTX_PHOTO_ID, hashlib.sha256).digest()
        msg = friend_house + original_sha256 + (b"\x01" if resized else b"\x00")
        return hmac.new(key, msg, hashlib.sha256).digest()[:16]

    def sender_handle(self, person_id: int) -> bytes:
        """A person's 16-byte handle in share offers: stable across
        renames, meaningless outside this house."""
        key = hmac.new(self.house_seed, CTX_SENDER_HANDLE, hashlib.sha256).digest()
        return hmac.new(key, b"person:%d" % int(person_id), hashlib.sha256).digest()[:16]

    @property
    def plugin_house_id_key(self) -> bytes:
        """``K`` for :func:`plugin_house_id`: HKDF-SHA256 of the signing seed
        with its own label (L16), so the id is keyed apart from the seed
        that signs and keys invite secrets."""
        return plugin_house_id_key(self.house_seed)

    def plugin_house_id(self, slug: str, friend_house_key: bytes) -> str:
        """The id plugin ``slug`` knows ``friend_house_key`` by (SDK 1.19,
        :func:`plugin_house_id`). Derived, never stored, never on the wire."""
        return plugin_house_id(self.plugin_house_id_key, slug, friend_house_key)

    def address_statement(self, onion_key: bytes, issued_at: int) -> AddressStatement:
        draft = AddressStatement(self.house_key, self.session_key, onion_key, issued_at, b"")
        return AddressStatement(
            draft.house_key, draft.session_key, onion_key, issued_at,
            self.sign(CTX_ADDRESS, draft.body()),
        )

    def address_statement_v2(self, onion_key: bytes, issued_at: int, *,
                             flags: int = FLAG_HYBRID) -> AddressStatement:
        """Statement v2 with this house's ML-DSA commitment. Raises
        ValueError when the house has no ML-DSA key (it then sends v1 only)."""
        commit = self.pq_commit
        if commit is None:
            raise ValueError("this house has no ML-DSA key")
        draft = AddressStatement(self.house_key, self.session_key, onion_key, issued_at, b"",
                                 STATEMENT_V2, flags, commit)
        return AddressStatement(draft.house_key, draft.session_key, onion_key, issued_at,
                                self.sign(CTX_ADDRESS_V2, draft.body()), STATEMENT_V2, flags, commit)


_PLUGIN_HOUSE_ID = b"fh-plugin-house-id"
_PLUGIN_HOUSE_ID_KEY_INFO = b"domovoi fh plugin house-id key"


def plugin_house_id_key(house_seed: bytes) -> bytes:
    """``K = HKDF-SHA256(signing seed, info "domovoi fh plugin house-id
    key")``, 32 bytes, no salt (design note §4, L16)."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    if len(house_seed) < 32:
        raise ValueError("a house seed is at least 32 bytes")
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                info=_PLUGIN_HOUSE_ID_KEY_INFO).derive(bytes(house_seed))


def plugin_house_id(house_secret: bytes, slug: str, friend_house_key: bytes) -> str:
    """The id plugin ``slug`` knows a friend house by (SDK 1.19): hex of the
    first 16 bytes of ``HMAC-SHA256(K, "fh-plugin-house-id" || 0x00 ||
    len(slug) || slug || friend house key)``, ``K`` being
    :func:`plugin_house_id_key` of the signing seed (never the seed
    itself). Two plugins get unrelated ids for one friend, so they can't
    compare notes about this house's friends; the id never goes on the wire
    or into a decoder."""
    import hmac

    raw = slug.encode("ascii") if isinstance(slug, str) and slug.isascii() else b""
    if not raw or len(raw) > 255:
        raise ValueError("a plugin slug")
    if len(friend_house_key) != 32:
        raise ValueError("a house key is 32 bytes")
    if len(house_secret) < 32:
        raise ValueError("a house secret is at least 32 bytes")
    msg = _PLUGIN_HOUSE_ID + b"\x00" + bytes([len(raw)]) + raw + bytes(friend_house_key)
    return hmac.new(bytes(house_secret), msg, hashlib.sha256).digest()[:16].hex()


def keys_path() -> Path:
    from domovoi.admin_auth import CONFIG_DIR

    return CONFIG_DIR / "friend-houses" / "house-keys.json"


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(value: object, size: int) -> bytes | None:
    if not isinstance(value, str):
        return None
    try:
        raw = base64.b64decode(value, validate=True)
    except ValueError:
        return None
    return raw if len(raw) == size else None


def load(path: Path | None = None) -> HouseKeys | None:
    """This house's keys, or None when Friend Houses was never turned on (or
    the file is unreadable: a broken file is reported, never replaced)."""
    target = keys_path() if path is None else path
    try:
        doc = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        log.error("Friend Houses keys at %s can't be read (%s); not replacing them", target, e)
        return None
    if not isinstance(doc, dict) or doc.get("schema") != KEYS_SCHEMA:
        log.error("Friend Houses keys at %s are not a schema-%d file", target, KEYS_SCHEMA)
        return None
    seed = _unb64(doc.get("house_seed"), 32)
    session = _unb64(doc.get("session_private"), 32)
    if seed is None or session is None:
        log.error("Friend Houses keys at %s are damaged", target)
        return None
    mldsa = None
    if doc.get("mldsa65_seed") is not None:
        mldsa = _unb64(doc.get("mldsa65_seed"), MLDSA_SEED_SIZE)
        if mldsa is None:
            log.error("Friend Houses keys at %s have a damaged ML-DSA key; ignoring it", target)
    return HouseKeys(seed, session, target, mldsa)


LISTENER_KEYS_SCHEMA = 2  # a different schema number from the house keys: never read as them


@dataclass(frozen=True)
class ListenerKeys:
    """What the listener's container is given (R8M-STRANGER-4): this house's
    session key (the handshake) and its public house key (who a message is
    for), and nothing that signs. A friend file's secret is derived by core
    and handed over one invite at a time (``invites.json``), so the
    container never holds the Ed25519 seed or the ML-DSA seed."""

    session_private: bytes
    house_key: bytes

    @property
    def session(self) -> X25519PrivateKey:
        return X25519PrivateKey.from_private_bytes(self.session_private)

    @property
    def session_key(self) -> bytes:
        return public_bytes(self.session)


def write_listener_keys(keys: HouseKeys, path: Path | None = None) -> Path:
    """Write the reduced key file the listener container mounts (atomic,
    0600), beside the house keys. Rewritten at every listener start."""
    target = path if path is not None else keys_path().with_name("listener-keys.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    doc = {"schema": LISTENER_KEYS_SCHEMA, "session_private": _b64(keys.session_private),
           "house_key": _b64(keys.house_key)}
    tmp = target.with_name(f".{target.name}.{secrets.token_hex(8)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    try:
        try:
            os.write(fd, (json.dumps(doc, indent=2) + "\n").encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return target


def load_listener(path: Path) -> ListenerKeys | None:
    """The listener's keys from the reduced file, or None (a full house-key
    file is refused: the container is never meant to hold one)."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        log.error("the listener's keys at %s can't be read (%s)", path, e)
        return None
    if not isinstance(doc, dict) or doc.get("schema") != LISTENER_KEYS_SCHEMA:
        log.error("the listener's keys at %s are not a schema-%d file", path, LISTENER_KEYS_SCHEMA)
        return None
    session = _unb64(doc.get("session_private"), 32)
    house = _unb64(doc.get("house_key"), 32)
    if session is None or house is None:
        log.error("the listener's keys at %s are damaged", path)
        return None
    return ListenerKeys(session, house)


def add_mldsa(keys: HouseKeys) -> HouseKeys:
    """Give a house that has none its ML-DSA-65 key (PQ-HYBRID 3): the key
    file is rewritten with the new entry beside the others (atomically, 0600
    from the first byte, the old entries unchanged). Never replaces one that
    is there. The caller decides whether a new key is allowed at all
    (a house that lost the key its friends pinned must not quietly make one)."""
    if keys.mldsa_seed is not None:
        return keys
    target = keys.path if keys.path is not None else keys_path()
    doc = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or doc.get("schema") != KEYS_SCHEMA:
        raise ValueError("not a schema-1 key file")
    if doc.get("mldsa65_seed") is not None:
        raise ValueError("the key file already has an ML-DSA key")
    seed = secrets.token_bytes(MLDSA_SEED_SIZE)
    doc["mldsa65_seed"] = _b64(seed)
    doc["pq_commit"] = _b64(pq_commitment(mldsa_public(seed)))
    body = (json.dumps(doc, indent=2) + "\n").encode("utf-8")
    tmp = target.with_name(target.name + f".new-{secrets.token_hex(4)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, body)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, target)
    log.info("made this house's ML-DSA-65 key (its commitment goes in address statement v2)")
    return HouseKeys(keys.house_seed, keys.session_private, target, seed)


def create(path: Path | None = None) -> HouseKeys:
    """Make this house's keys. Refuses if a file is already there, readable
    or not: replacing it would silently end every friendship."""
    target = keys_path() if path is None else path
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(target.parent, 0o700)
    except OSError:  # pragma: no cover — Windows dev boxes
        pass
    keys = HouseKeys(secrets.token_bytes(32), X25519PrivateKey.generate().private_bytes_raw(), target,
                     secrets.token_bytes(MLDSA_SEED_SIZE))
    doc = {
        "schema": KEYS_SCHEMA,
        "house_seed": _b64(keys.house_seed),
        "session_private": _b64(keys.session_private),
        "house_key": _b64(keys.house_key),
        "fingerprint": keys.fingerprint,
    }
    try:  # 1.6.0: the ML-DSA-65 key from the start (PQ-HYBRID 3)
        assert keys.mldsa_seed is not None
        doc["mldsa65_seed"] = _b64(keys.mldsa_seed)
        doc["pq_commit"] = _b64(pq_commitment(mldsa_public(keys.mldsa_seed)))
    except Exception as e:  # noqa: BLE001 — an install without ML-DSA stays classical
        log.warning("no ML-DSA key could be made (%s); this house stays classical", type(e).__name__)
        keys = HouseKeys(keys.house_seed, keys.session_private, target)
    body = json.dumps(doc, indent=2) + "\n"
    # O_EXCL: never overwrite. 0600 from the first byte.
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, body.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    log.info("made this house's Friend Houses keys %s at %s", keys.fingerprint, target)
    return keys


# ─── restore epoch (finding 16) ───────────────────────────────────────────

EPOCH_BYTES = 8


def resolve_epoch(
    db_epoch: bytes | None, db_marker: str | None, file_marker: str | None
) -> tuple[bytes, str, bool]:
    """Decide this run's sending epoch.

    The database and a small file beside the keys each hold the same random
    marker. When they differ, the database was rolled back (a failed update
    restores its dump without anyone asking) or restored from elsewhere, so
    it may have forgotten messages this house already sent. Then a new epoch
    starts and sequence numbers restart at 1: friends treat a new epoch as a
    fresh run instead of refusing everything as replays.

    Returns ``(epoch, marker, changed)``. When ``changed`` is true the caller
    writes the new epoch and marker to the database and the marker file, in
    that order.
    """
    if db_epoch is not None and len(db_epoch) == EPOCH_BYTES and db_marker and db_marker == file_marker:
        return db_epoch, db_marker, False
    return secrets.token_bytes(EPOCH_BYTES), secrets.token_hex(16), True
