"""The core's own cryptographic identity, and the things it signs.

A satellite has to be able to tell *this* household's server from anything
else that answers on port 6370. Until this module there was nothing to tell
them apart with: a device swept its subnet, kept the first host whose
``/v1/health`` looked like Domovoi, wrote that address down and never
questioned it again, and every later code download was checked against a
manifest the same host had served — integrity, not authenticity.

So the install gets a long-lived Ed25519 key pair, generated the first time
it is needed and kept at ``~/.domovoi/server-identity.json`` (0600) — the
private half, which is why a satellite running on the same box keeps its
public record of which server it belongs to under a different name. Its
**fingerprint** — ``SHA256:<base64 of sha256(public key)>``, the shape ssh
prints — is the short string a person can read off the dashboard and
compare, and the exact string that is baked into a prepared satellite image.

What the key signs:

* a **challenge** on ``/v1/health``. The caller sends a nonce it just made
  up; the answer carries the public key and a signature over that nonce, so
  a recording of an earlier answer proves nothing. A caller that also says
  which address it dialed (``?addr=host:port``) gets a signature over the
  nonce AND that address — and only if the address is one of this box's
  own, so a host that merely relays the question to the real core cannot
  pass the answer off as its own. The bare-nonce form is still answered,
  for satellites running code from before the binding existed.
* the **file-channel manifests** — code, plugin payloads, sounds and wake
  models. Each channel offers a ``manifest.sig`` endpoint whose body is a
  signed envelope carrying the manifest it signed, so a satellite can check
  the authenticity of the file list before it downloads a single byte. The
  envelope carries two signatures: the original one over the channel and
  the list (``signature``, what satellites in the field verify today) and
  one over the list PLUS its ``issued_at`` and a per-channel monotonic
  ``serial`` (``signature_v2``), which is what lets a device refuse an
  older, genuinely signed list served to it again. The plain ``manifest``
  endpoint keeps serving the old unsigned shape for devices that predate
  all of this.

Backend: ``cryptography``, through :mod:`domovoi.crypto_backend`. The
server never signs with the pure-Python code in :mod:`domovoi._ed25519`;
without ``cryptography`` no key is made and nothing is signed.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from domovoi import crypto_backend

log = logging.getLogger(__name__)

ALGORITHM = "ed25519"
FINGERPRINT_PREFIX = "SHA256:"
IDENTITY_SCHEMA = 1

# Domain separators. Every signature this key makes is over a string that
# starts with one of these, so a signature minted for one purpose can never
# be replayed as a signature for another.
HEALTH_CONTEXT = b"domovoi-health-v1"
MANIFEST_CONTEXT = b"domovoi-manifest-v1"
# The freshness-carrying manifest signature. A different separator from the
# v1 one, so neither signature can stand in for the other.
MANIFEST_CONTEXT_V2 = b"domovoi-manifest-v2"
# Support-session control frames (1.5.0, domovoi/support_sessions.py): the
# open, each input frame and the per-connection allow state. Its own
# separator, so no health answer or manifest signature can stand in for one
# and a support signature can never pass as either of those.
SUPPORT_CONTEXT = b"domovoi-support-v1"
# What a satellite signs about a support session carries this direction
# label after the context (satellite/server_identity.py holds the same), so
# a frame signed one way can never pass as one signed the other way.
SUPPORT_FROM_SATELLITE = b"satellite-to-server"
# Away chat (1.5.0, design note AWAY-ENROLL-SIGNING): what the house holds
# for a phone, signed so the app can check it before keeping anything. The
# enrolment answer and the at-home status re-check each have their own
# separator, so neither can stand in for the other, nor for anything above.
AWAY_ENROLL_CONTEXT = b"domovoi-away-enroll-v1"
AWAY_STATUS_CONTEXT = b"domovoi-away-status-v1"
AWAY_ENROLL_KIND = "away_enroll"
AWAY_STATUS_KIND = "away_status"
# 1.6.0 (design note PQ-HYBRID 5.3): a document that says the house speaks
# DAC2 (``"pq": 1``) and carries ``pq_id_commitment`` is signed under its
# own -v2 context, so stripping those fields from a v2 document breaks the
# signature, and a v1 document (which can't carry them) can't be replayed
# as one.
AWAY_ENROLL_CONTEXT_V2 = b"domovoi-away-enroll-v2"
AWAY_STATUS_CONTEXT_V2 = b"domovoi-away-status-v2"
# The satellite card zip (WIN-6): the house signs the list of the files in
# it, and the card helper refuses a zip that isn't signed by the Domovoi on
# this PC (windows/tray/CardZip.cs holds the same context).
CARD_ZIP_CONTEXT = b"domovoi-card-zip-v1"
#: Beside the server identity: the house's ML-DSA-65 key bound to it
#: ("commit now, sign later"); only its SHA-256 is ever sent.
PQ_IDENTITY_NAME = "server-identity-pq.json"

CODE_CHANNEL = "satellite-code"
PLUGIN_CHANNEL = "satellite-plugins"
SOUNDS_CHANNEL = "satellite-sounds"
WAKE_MODELS_CHANNEL = "satellite-wake-models"

_CHALLENGE_BYTES = 16
CHALLENGE_MAX_LEN = 128
# The address a satellite says it dialed: ``host:port``, an IPv6 literal in
# brackets. Longer than any name plus a port can be.
ADDR_MAX_LEN = 300

# What a challenge and a dialed address may be made of. LOAD-BEARING, not
# tidiness: the bound health message is ``<context>\n<nonce>\n<addr>`` and
# the unbound one is ``<context>\n<nonce>``. If a nonce could carry a
# newline, a caller could ask for an UNBOUND signature over ``C\nA`` and
# present it as a BOUND answer for nonce ``C`` and address ``A`` — which is
# exactly the relay the binding exists to stop. Neither field may contain
# whitespace or anything outside a URL-safe alphabet. Genuine satellites
# send hex nonces and ``host:port``; anything else is refused unsigned.
_CHALLENGE_RE = re.compile(rf"^[A-Za-z0-9._~-]{{1,{CHALLENGE_MAX_LEN}}}\Z")
_ADDR_RE = re.compile(rf"^[A-Za-z0-9.:\[\]_~%-]{{1,{ADDR_MAX_LEN}}}\Z")

# Where the per-channel manifest serials live: beside the key, so a test
# that points the key at a tmp dir gets its serials there too.
MANIFEST_SERIALS_NAME = "manifest-serials.json"


# ─── backend ──────────────────────────────────────────────────────────────
# The arithmetic is domovoi.crypto_backend's: ``cryptography`` signs and
# verifies, and signing never falls back to the pure-Python code.

def _backend() -> str:
    """Which implementation does the arithmetic here: ``"cryptography"``,
    or ``"pure"`` on a broken install (then nothing is signed)."""
    return crypto_backend.backend()


def public_key_for(seed: bytes) -> bytes:
    return crypto_backend.ed25519_public_key(seed)


def sign(seed: bytes, message: bytes) -> bytes:
    return crypto_backend.ed25519_sign(seed, message)


def verify(public: bytes, message: bytes, signature: bytes) -> bool:
    """Whether ``signature`` is ``public``'s signature over ``message``.
    Never raises — a bad key, a bad signature and a wrong signature are one
    answer."""
    return crypto_backend.ed25519_verify(public, message, signature)


# ─── encoding ─────────────────────────────────────────────────────────────

def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def unb64(value: str) -> bytes | None:
    """Decode a base64 field from an untrusted document, or None."""
    if not isinstance(value, str) or len(value) > 256:
        return None
    try:
        return base64.b64decode(value, validate=True)
    except Exception:      # noqa: BLE001 — any malformed input is just "no"
        return None


def fingerprint_for(public: bytes) -> str:
    """``SHA256:<base64 of sha256(public key)>`` — the ssh-style string a
    person compares by eye and an image bakes in."""
    digest = hashlib.sha256(public).digest()
    return FINGERPRINT_PREFIX + base64.b64encode(digest).decode("ascii").rstrip("=")


def canonical_json(doc: Any) -> bytes:
    """One byte string per document, whatever produced it: sorted keys, no
    incidental whitespace, UTF-8. Both ends of a signature compute this, so
    neither depends on how the other's JSON encoder felt about spacing."""
    return json.dumps(
        doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def health_message(challenge: str, addr: str | None = None,
                   pairing_proof: int | None = None) -> bytes:
    """The bytes signed in a ``/v1/health`` challenge answer. The satellite
    builds this string too; they must agree byte for byte.

    With ``addr`` — the ``host:port`` the caller dialed — the address is
    bound into the message, so the signature proves not only "the key
    holder saw this nonce" but "the key holder agreed it is reachable at
    that address". See :data:`_CHALLENGE_RE` for why neither part may
    carry a newline.

    With ``pairing_proof`` as well (only for a challenge that asks,
    :data:`PAIRING_PROOF_CHALLENGE_PREFIX`, and only bound to an address) a
    last line ``pairing_proof=N`` says which approval exchange this server
    speaks, 0 for none: a host in the middle that strips the answer's
    ``pairing_proof`` field breaks the signature instead of passing this
    server off as an older one. No address can contain ``=`` or a newline,
    so the three shapes never collide."""
    message = HEALTH_CONTEXT + b"\n" + challenge.encode("utf-8")
    if addr is not None:
        message += b"\n" + addr.encode("utf-8")
        if pairing_proof is not None:
            message += b"\npairing_proof=" + str(int(pairing_proof)).encode("ascii")
    return message


def manifest_message(channel: str, manifest: Any) -> bytes:
    """The bytes signed for a file-channel manifest (the v1 signature)."""
    return (
        MANIFEST_CONTEXT + b"\n" + channel.encode("utf-8") + b"\n"
        + canonical_json(manifest)
    )


def manifest_message_v2(
    channel: str, manifest: Any, issued_at: int, serial: int
) -> bytes:
    """The bytes signed for a file-channel manifest WITH its freshness.

    One canonical document carries the channel, the list, when it was
    issued and its serial, so none of the four can be swapped under the
    signature. The satellite tree and the root helper on a satellite build
    the identical bytes."""
    signed = {
        "channel": channel,
        "issued_at": int(issued_at),
        "manifest": manifest,
        "serial": int(serial),
    }
    return MANIFEST_CONTEXT_V2 + b"\n" + canonical_json(signed)


def support_message(doc: Any) -> bytes:
    """The bytes signed for a support-session control frame: the context,
    then the canonical document (its ``kind``, the satellite's id, the
    connection's nonce, the issue time and the frame's own fields). The
    satellite (satellite/server_identity.py) builds the identical bytes."""
    return SUPPORT_CONTEXT + b"\n" + canonical_json(doc)


def support_reply_message(doc: Any) -> bytes:
    """The bytes a satellite signs, with its own support key, for a frame
    it sends about a support session: the context, the direction label,
    then the canonical document."""
    return SUPPORT_CONTEXT + b"\n" + SUPPORT_FROM_SATELLITE + b"\n" + canonical_json(doc)


def card_zip_message(manifest: bytes) -> bytes:
    """The bytes signed for a satellite card zip: the context, a newline,
    then the manifest file's own bytes, so the card helper verifies what it
    read without writing JSON the same way first."""
    return CARD_ZIP_CONTEXT + b"\n" + manifest


def away_message(doc: Any) -> bytes:
    """The bytes signed for an away chat document: the context its
    ``kind`` names (:data:`AWAY_ENROLL_CONTEXT` for ``away_enroll``,
    :data:`AWAY_STATUS_CONTEXT` for ``away_status``), a newline, then the
    canonical document. Both phone apps build the identical bytes
    (``domovoi/tests/data/away_enroll_vector.json`` pins them)."""
    kind = doc.get("kind") if isinstance(doc, dict) else None
    v2 = isinstance(doc, dict) and ("pq" in doc or "pq_id_commitment" in doc)
    if kind == AWAY_ENROLL_KIND:
        context = AWAY_ENROLL_CONTEXT_V2 if v2 else AWAY_ENROLL_CONTEXT
    elif kind == AWAY_STATUS_KIND:
        context = AWAY_STATUS_CONTEXT_V2 if v2 else AWAY_STATUS_CONTEXT
    else:
        raise ValueError("an away document's kind is away_enroll or away_status")
    return context + b"\n" + canonical_json(doc)


def away_doc(kind: str, *, device_id: str, noise_pub: str, tor_auth_pub: str, onion: str,
             port: int, house_noise_pub: str, proto: int, issued_at: int,
             challenge: str | None = None, pq_id_commitment: str | None = None,
             calls: bool = False) -> dict[str, Any]:
    """An away chat document (design note AWAY-ENROLL-SIGNING §3/§4): the
    phone's two keys as the house stored them (``noise_pub`` unpadded
    base64url, ``tor_auth_pub`` upper-case base32 without padding), the
    onion, its port, the house's away Noise key, the protocol number and
    the issue time, all ASCII strings or JSON integers. ``challenge`` (the
    phone's nonce, when it sent one) is carried only when given, so a
    document without one is byte for byte the contract's."""
    if kind not in (AWAY_ENROLL_KIND, AWAY_STATUS_KIND):
        raise ValueError("an away document's kind is away_enroll or away_status")
    doc: dict[str, Any] = {
        "kind": kind,
        "device_id": device_id,
        "noise_pub": noise_pub,
        "tor_auth_pub": tor_auth_pub,
        "onion": onion,
        "port": int(port),
        "house_noise_pub": house_noise_pub,
        "proto": int(proto),
        "issued_at": int(issued_at),
    }
    if challenge is not None:
        doc["challenge"] = challenge
    if pq_id_commitment is not None:
        # The house speaks DAC2 (v2 document, -v2 context): the phone pins
        # that, and the commitment (sticky from first sight, H2).
        doc["pq"] = 1
        doc["pq_id_commitment"] = pq_id_commitment
    if calls:
        # Calls from away (1.6.0, CALLS.md 8.2): this house carries them
        # now (the switches on, the helper running with its codec).
        doc["calls"] = 1
    return doc


def pq_identity_path(identity_file: Path | None = None) -> Path:
    base = identity_file if identity_file is not None else identity_path()
    return base.parent / PQ_IDENTITY_NAME


def pq_id_commitment(identity_file: Path | None = None) -> str | None:
    """``base64(SHA-256(mldsa65_pub))`` of the key beside the server
    identity, or None when there is none (never made here: see
    :func:`ensure_pq_identity`)."""
    try:
        doc = json.loads(pq_identity_path(identity_file).read_text(encoding="utf-8"))
        raw = base64.b64decode(doc["pq_id_commitment"], validate=True)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return b64(raw) if len(raw) == 32 else None


def ensure_pq_identity(*, allowed: bool, identity_file: Path | None = None) -> str | None:
    """The house's ML-DSA-65 key bound to its server identity (PQ-HYBRID
    3): made once, 0600, never replaced. With ``allowed`` False (phones
    already pinned a commitment) a missing key is NOT made again: the
    caller warns instead. Returns the commitment, or None."""
    import os
    import secrets as _secrets

    have = pq_id_commitment(identity_file)
    if have is not None or not allowed:
        return have
    from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey

    seed = _secrets.token_bytes(32)
    pub = MLDSA65PrivateKey.from_seed_bytes(seed).public_key().public_bytes_raw()
    commit = b64(hashlib.sha256(pub).digest())
    body = json.dumps({"schema": 1, "algorithm": "ml-dsa-65", "seed": b64(seed),
                       "pq_id_commitment": commit}, indent=2) + "\n"
    path = pq_identity_path(identity_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, body.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    log.info("made the house's ML-DSA-65 key bound to its server identity")
    return commit


def manifest_digest(manifest: Any) -> str:
    """sha256 of the canonical manifest — the key the serial store is kept
    by, so an unchanged list keeps its serial."""
    return hashlib.sha256(canonical_json(manifest)).hexdigest()


#: A satellite whose challenge starts with this asks for the approval-proof
#: advert to be SIGNED (satellite/server_identity.py says why it rides in
#: the challenge rather than in a query flag of its own).
PAIRING_PROOF_CHALLENGE_PREFIX = "pairing-proof."


def new_challenge() -> str:
    return secrets.token_hex(_CHALLENGE_BYTES)


def asks_for_pairing_proof(challenge: object) -> bool:
    return isinstance(challenge, str) and challenge.startswith(PAIRING_PROOF_CHALLENGE_PREFIX)


def valid_challenge(challenge: object) -> bool:
    """Whether a challenge may be signed at all: non-empty, bounded, and
    made only of URL-safe characters (no whitespace, no newline)."""
    return isinstance(challenge, str) and bool(_CHALLENGE_RE.match(challenge))


def valid_addr(addr: object) -> bool:
    """Whether a dialed-address string may be bound into a signature."""
    return isinstance(addr, str) and bool(_ADDR_RE.match(addr))


# ─── is a dialed address one of ours? ─────────────────────────────────────

def split_host_port(addr: str) -> tuple[str, int | None]:
    """``host:port`` / ``[v6]:port`` / bare host → (host lower-cased, port).
    An IPv6 literal comes back without its brackets."""
    text = addr.strip().lower()
    port: int | None = None
    if text.startswith("["):
        end = text.find("]")
        if end == -1:
            return "", None
        host, rest = text[1:end], text[end + 1:]
        if rest.startswith(":") and rest[1:].isdigit():
            port = int(rest[1:])
        elif rest:
            return "", None
        return host, port
    if text.count(":") == 1:
        host, _, tail = text.partition(":")
        if tail.isdigit():
            return host, int(tail)
        return "", None
    return text, None      # a bare name, or an unbracketed IPv6 literal


def _can_bind(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Whether this host owns ``ip``: a datagram socket can only be bound to
    an address of one of its own interfaces. Nothing is sent. This covers
    every interface — Wi-Fi, Ethernet, a Docker bridge — without having to
    enumerate them, and it is a kernel answer rather than a resolver's."""
    family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
    try:
        s = socket.socket(family, socket.SOCK_DGRAM)
    except OSError:
        return False
    try:
        s.bind((str(ip), 0))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _configured_host_entries() -> list[tuple[str, int | None]]:
    """``TRUSTED_HOSTS`` as (host, port) pairs. Resolved at call time so a
    test can set the setting; imported lazily so this module stays
    importable without the settings machinery."""
    try:
        from domovoi.transport_guard import configured_hosts
    except Exception:      # noqa: BLE001 — no settings here: nothing configured
        return []
    out: list[tuple[str, int | None]] = []
    for entry in configured_hosts():
        host, port = split_host_port(entry)
        if host:
            out.append((host, port))
    return out


_WILDCARD_WARNED: set[str] = set()


def _lan_name_report_addresses() -> list[str]:
    """The LAN addresses in the host's network-name report — the
    root-owned file the machine hosting this core writes when the core
    itself is not the one on the home network (DomovoiHost on Windows,
    whose core runs in a private WSL distro; a Mac host adds its own file
    to ``domovoi.lan_name.service.REPORT_FILES``). Already checked there:
    believed only while root owns it, every address a usable LAN one."""
    from domovoi.lan_name import service

    report = service.read_report()
    return list(report[1].get("addresses") or []) if report else []


#: Where "addresses the host vouches for" come from: functions returning IP
#: literals that reach THIS core although no interface here owns them —
#: the host's own LAN address when the core runs inside a VM or a NAT'd
#: distro behind a port-forward. Each source must be something only the
#: host (root) can write: an address in here is one the core will sign
#: its identity proof for. A host integration appends its source; a source
#: that fails is skipped.
#:
#: An entry is an IP literal (``192.168.1.30``), which vouches for that
#: address at the port the core itself listens on — a forward that keeps
#: the port, like the Windows host's — or ``ip:port`` (``[v6]:port``),
#: which vouches for exactly that port, for a forward that changes it.
VOUCHED_ADDRESS_SOURCES: list[Any] = [_lan_name_report_addresses]

#: The port the core serves on (``main.main`` runs uvicorn there). The
#: identity proof is signed for an address of this box only at a port the
#: core really listens on: the one the question arrived at, else this.
CORE_PORT = 6370


def _vouched_entry(value: object) -> str | None:
    text = str(value).strip()
    host, port = split_host_port(text)
    if not host:
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    if ip.is_unspecified or ip.is_multicast:
        return None
    if port is None:
        return str(ip)
    if not 0 < port < 65536:
        return None
    return f"[{ip}]:{port}" if ip.version == 6 else f"{ip}:{port}"


def host_vouched_addresses() -> set[str]:
    """Every address some :data:`VOUCHED_ADDRESS_SOURCES` entry vouches
    for, normalised: a bare IP (``192.168.1.30``, at the core's own port)
    or ``ip:port``. Names are dropped: a name is never vouched for here,
    for the same reason it is never resolved."""
    out: set[str] = set()
    for source in list(VOUCHED_ADDRESS_SOURCES):
        try:
            values = list(source() or [])
        except Exception as e:  # noqa: BLE001 — one broken source vouches for nothing
            log.debug("vouched-address source %r failed: %s", source, e)
            continue
        for value in values:
            entry = _vouched_entry(value)
            if entry is not None:
                out.add(entry)
    return out


def dialed_address_is_ours(addr: str, *, can_bind=None, vouched=None,
                           listen_ports=None) -> bool:
    """Whether ``addr`` — the ``host:port`` a satellite says it dialed — is
    an address this server is actually reachable at, and so one it may
    sign for.

    Yes when the host is a loopback or an IP literal of one of this box's
    own interfaces, or a name (or address, with or without a port) the
    operator listed in ``TRUSTED_HOSTS`` **exactly**. **A name is never
    resolved**: on the LAN a name can be answered by anyone (mDNS, LLMNR, a
    router's DNS), and resolving it here would hand the decision back to
    whoever answers — which is the relay this check exists to stop. A
    household whose satellites dial the core by a name, or through a NAT or
    port-forward whose outside address the core does not own, lists that
    address in ``TRUSTED_HOSTS``; the refusal is logged with that advice.

    A wildcard entry (``*.local``) is NOT a name for this purpose (REV-08):
    the Host-header guard keeps honouring it, but here it would sign for
    any name under the suffix — ``evil.local``, which anyone on the LAN can
    claim over mDNS — and reopen the relay. It is skipped, and said so once.

    Last, an IP literal no interface here owns is still ours when the
    machine hosting this core VOUCHES for it (:func:`host_vouched_addresses`,
    ``vouched`` in tests): the host's LAN address in front of a core that
    runs in a VM or a NAT'd distro, forwarded to it.

    **The port counts** (SAT-13). An address this box owns, a loopback,
    ``localhost`` or a bare vouched IP is ours only at a port the core
    listens on — ``listen_ports``: the port the question arrived at (the
    caller passes it), else :data:`CORE_PORT`. Anything else listening on
    this machine at another port and forwarding to the core is a relay the
    device must not mistake for its server. A vouched ``ip:port`` is ours
    at exactly that port; a ``TRUSTED_HOSTS`` entry with a port at that
    port, and one without a port — the operator's explicit word — at any.
    """
    can_bind = _can_bind if can_bind is None else can_bind
    ports = {CORE_PORT} if listen_ports is None else {int(p) for p in listen_ports if p}
    host, port = split_host_port(addr)
    if not host:
        return False
    for ehost, eport in _configured_host_entries():
        if eport is not None and eport != port:
            continue
        if ehost.startswith("*"):
            if ehost not in _WILDCARD_WARNED:
                _WILDCARD_WARNED.add(ehost)
                log.warning(
                    "TRUSTED_HOSTS entry %s is a wildcard: the identity proof is "
                    "signed only for names listed exactly, so a satellite that "
                    "dials this server by a name under it needs that name listed "
                    "on its own", ehost,
                )
            continue
        if host == ehost:
            return True
    at_core_port = port is not None and port in ports
    if host in ("localhost", "localhost.localdomain"):
        return at_core_port
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False      # a name: only TRUSTED_HOSTS can vouch for it
    if ip.is_unspecified or ip.is_multicast:
        return False
    if ip.is_loopback or can_bind(ip):
        return at_core_port
    if vouched is None:
        known = host_vouched_addresses()
    else:
        known = {e for e in (_vouched_entry(v) for v in vouched) if e is not None}
    if at_core_port and str(ip) in known:
        return True
    if port is None:
        return False
    exact = f"[{ip}]:{port}" if ip.version == 6 else f"{ip}:{port}"
    return exact in known


# ─── the identity itself ──────────────────────────────────────────────────

@dataclass(frozen=True)
class ServerIdentity:
    # The private half: never in a repr, so never in a log line or a
    # traceback that prints the object.
    seed: bytes = field(repr=False)
    public: bytes
    # Where the key was read from; the manifest serial store sits beside
    # it. None means "the install's own" (:func:`identity_path`).
    path: Path | None = None

    @property
    def fingerprint(self) -> str:
        return fingerprint_for(self.public)

    @property
    def public_key_b64(self) -> str:
        return b64(self.public)

    def sign(self, message: bytes) -> bytes:
        return sign(self.seed, message)

    def public_document(self) -> dict[str, str]:
        """What is safe to hand anyone who asks — and exactly what an image
        bakes in."""
        return {
            "algorithm": ALGORITHM,
            "fingerprint": self.fingerprint,
            "public_key": self.public_key_b64,
        }

    def health_answer(self, challenge: str, addr: str | None = None,
                      pairing_proof: int | None = None) -> dict[str, str]:
        """The identity block for ``/v1/health?challenge=…``.

        With ``addr`` the answer carries it back and the signature covers
        it: the caller checks that the address signed is the one it dialed.
        The caller (``main.health``) has already decided the address is
        one of ours — this method only signs what it is handed. With
        ``pairing_proof`` too (a bound answer only) the signature covers
        ``pairing_proof=N`` (:func:`health_message`); the caller puts the
        same N in the answer's ``pairing_proof``."""
        doc = self.public_document()
        doc["challenge"] = challenge
        if addr is not None:
            doc["addr"] = addr
        signed_proof = pairing_proof if addr is not None else None
        doc["signature"] = b64(self.sign(health_message(challenge, addr, signed_proof)))
        return doc

    def signed_support(self, doc: dict[str, Any]) -> dict[str, str | dict[str, Any]]:
        """A support-session control document and this key's signature over
        it (:func:`support_message`), as the ``signed`` field of the frame.
        The satellite acts only on what is inside ``doc``."""
        return {
            "algorithm": ALGORITHM,
            "public_key": self.public_key_b64,
            "doc": doc,
            "signature": b64(self.sign(support_message(doc))),
        }

    def signed_away(self, doc: dict[str, Any]) -> dict[str, str | dict[str, Any]]:
        """An away chat document (:func:`away_doc`) and this key's
        signature over it (:func:`away_message`), as the ``signed`` field
        of ``POST /api/away/enroll`` and ``GET /api/away/status``."""
        return {
            "algorithm": ALGORITHM,
            "public_key": self.public_key_b64,
            "doc": doc,
            "signature": b64(self.sign(away_message(doc))),
        }

    def serials_path(self) -> Path:
        base = self.path if self.path is not None else identity_path()
        return base.parent / MANIFEST_SERIALS_NAME

    def signed_manifest(
        self, channel: str, manifest: Any, *, now: float | None = None,
        serial_key: str | None = None,
    ) -> dict[str, Any]:
        """The ``manifest.sig`` envelope: the manifest, and signatures over
        it. Carrying the manifest inside the envelope is deliberate — a
        satellite that fetched the list and the signature as two requests
        could be handed a list that changed in between, and would then
        refuse a perfectly good upgrade.

        Two signatures, for the transition:

        * ``signature`` — over the channel and the list, exactly as before.
          Satellites running earlier code verify this one; it is what lets
          them take the code that teaches them the next one.
        * ``signature_v2`` — over the channel, the list, ``issued_at`` and
          a ``serial`` that only ever grows per channel. A satellite on
          current code verifies this one and remembers the serial, so a
          genuine envelope recorded earlier and served again is refused as
          older rather than installed as new.

        ``serial_key`` names the entry in the serial store when one channel
        serves several lists side by side — the sounds channel serves one
        per voice (:func:`sounds_serial_key`). Each list then keeps its own
        stable serial, and a caller alternating between them mints nothing.
        """
        issued_at, serial = _freshness_for(
            self.serials_path(), channel, manifest, now=now, key=serial_key
        )
        doc: dict[str, Any] = self.public_document()
        doc["channel"] = channel
        doc["manifest"] = manifest
        doc["issued_at"] = issued_at
        doc["serial"] = serial
        doc["signature"] = b64(self.sign(manifest_message(channel, manifest)))
        doc["signature_v2"] = b64(
            self.sign(manifest_message_v2(channel, manifest, issued_at, serial))
        )
        return doc


# ─── manifest serials ─────────────────────────────────────────────────────
#
# One file beside the key: ``{key: {serial, issued_at, digest}}``, where a
# key is a channel, or ``<channel>@<list>`` for a channel that serves several
# lists side by side (the sounds channel: one per voice, see
# :func:`sounds_serial_key`). The serial is minted when a key's list
# CHANGES (its digest differs from the one recorded for that key) and reused
# while it does not, so an unchanged list keeps a stable envelope. A new
# serial is ``max(highest serial on the channel + 1, now)``: strictly
# greater than anything the channel issued before, and — should this file
# ever be lost — still greater than any serial a satellite remembers,
# because every earlier serial was at most the time it was minted.
#
# That last promise holds only while lists change less than once a second,
# which is why the sounds channel is keyed per voice (V-st-01). Its list is
# chosen by an open ``?voice=``, and while every voice shared one entry, a
# LAN host alternating two voices flipped the digest on every request and
# minted serial + 1 each time, pushing the serial ahead of the clock by
# roughly its request rate; a later lost or restored store would then mint
# from the clock, below what pinned satellites remember, and they would
# refuse the sounds lists until the clock caught up. Keyed per voice, an
# alternation changes nothing, and a name with no rendered clips shares one
# entry, so the number of entries is bounded by the voices on disk.
#
# ``issued_at`` is when the serial was minted. Satellites do not judge it
# against their own clock (a Pi has none worth trusting before its first
# time sync); the serial is the anti-replay mechanism, the time is for
# people reading the envelope.

_SERIALS_LOCK = threading.Lock()
_SERIALS_WARNED: set[str] = set()


def _read_serials(path: Path) -> dict[str, Any]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _int_or(value: Any, default: int) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _channel_high_water(state: dict[str, Any], channel: str) -> int:
    """The highest serial any key of ``channel`` was given — the channel's
    own entry and every ``<channel>@...`` beside it."""
    high = 0
    for key, entry in state.items():
        if key != channel and not key.startswith(channel + "@"):
            continue
        if isinstance(entry, dict):
            high = max(high, _int_or(entry.get("serial"), 0))
    return high


def sounds_serial_key(voice_key: str) -> str:
    """The serial-store key for one voice's list on the sounds channel:
    ``""`` for the default voice (a request with no ``?voice=``), the
    voice's directory name for a voice with rendered clips, and one shared
    name for every voice that has none."""
    return f"{SOUNDS_CHANNEL}@{voice_key}"


def _freshness_for(
    path: Path, channel: str, manifest: Any, *, now: float | None = None,
    key: str | None = None,
) -> tuple[int, int]:
    """``(issued_at, serial)`` for the current list under ``key`` (the
    channel itself unless the channel serves several lists)."""
    key = key or channel
    digest = manifest_digest(manifest)
    stamp = int(time.time() if now is None else now)
    with _SERIALS_LOCK:
        state = _read_serials(path)
        entry = state.get(key)
        entry = entry if isinstance(entry, dict) else {}
        previous = _int_or(entry.get("serial"), 0)
        if entry.get("digest") == digest and previous > 0:
            return _int_or(entry.get("issued_at"), stamp), previous
        serial = max(_channel_high_water(state, channel) + 1, stamp)
        state[key] = {"serial": serial, "issued_at": stamp, "digest": digest}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, path)
        except OSError as e:
            # Still a valid, monotonic answer for this request; the next one
            # mints again from the clock. Said once per path, not per call.
            if str(path) not in _SERIALS_WARNED:
                _SERIALS_WARNED.add(str(path))
                log.warning(
                    "could not record the manifest serial at %s (%s); serials "
                    "will follow the clock until it is writable", path, e,
                )
    return stamp, serial


def identity_path() -> Path:
    """Where the key lives. ``CONFIG_DIR``-relative like the setup code and
    the device token, so a throwaway harness run keeps its own.

    A satellite running on the same box keeps its record of which server it
    belongs to in ``server-fingerprint.json`` beside this — a different
    file, because that one is public and this one is a private key."""
    from domovoi.admin_auth import CONFIG_DIR

    return CONFIG_DIR / "server-identity.json"


class IdentityFileConflict(OSError):
    """The identity file holds a document that is not this core's key.

    An :class:`OSError` on purpose: every caller already degrades when the
    config dir cannot give up an identity (``/v1/health`` drops its
    identity block, the signed-manifest routes fail), and "there is a file
    here that is not mine" needs the same fail-closed handling as "I cannot
    read the directory". What it must never do is fall through to
    generating a new key over the top."""


# A satellite's recorded-fingerprint sidecar used to share this filename.
_SATELLITE_RECORD_KIND = "satellite-server-fingerprint"


def _refuse_a_foreign_document(path: Path) -> None:
    """Stop rather than generate a key over somebody else's document.

    The one document that could plausibly be sitting here is a satellite's
    recorded server fingerprint: public-only, and written to this exact
    path by every satellite built before it was given a name of its own.
    Overwriting it would both destroy that device's pin and — far worse —
    mint a new server identity, which orphans every card ever prepared
    from this install. A corrupt or truncated key file of our own is a
    different thing and still regenerates, exactly as before."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(doc, dict) or doc.get("private_key"):
        return
    if doc.get("kind") == _SATELLITE_RECORD_KIND or doc.get("fingerprint"):
        raise IdentityFileConflict(
            f"{path} holds a public fingerprint and no private key — that is "
            "a satellite's record of its server, not this core's identity. "
            "Refusing to overwrite it, because generating a new key here "
            "would orphan every satellite image prepared from this install. "
            "Move it aside (a satellite's record now lives in "
            "server-fingerprint.json) or restore this core's key file."
        )


def _read_identity(path: Path) -> ServerIdentity | None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("algorithm") != ALGORITHM:
        return None
    seed = unb64(doc.get("private_key") or "")
    if seed is None or len(seed) != 32:
        return None
    try:
        public = public_key_for(seed)
    except ValueError:
        return None
    return ServerIdentity(seed=seed, public=public, path=path)


def _write_identity(path: Path, identity: ServerIdentity) -> None:
    """0600 before anything is written into it — the private half must never
    exist on disk world-readable, not even for the microsecond between
    create and chmod."""
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(
        {
            "schema": IDENTITY_SCHEMA,
            "algorithm": ALGORITHM,
            "private_key": b64(identity.seed),
            "public_key": identity.public_key_b64,
            "fingerprint": identity.fingerprint,
        },
        indent=2,
    ) + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, body.encode("utf-8"))
    finally:
        os.close(fd)
    try:
        os.chmod(path, 0o600)
    except OSError:      # pragma: no cover — Windows dev boxes
        pass


_CACHE: dict[str, ServerIdentity] = {}
# Held over the read-or-generate path of load_or_create. The core calls it on
# the event loop and from worker threads (asyncio.to_thread, d6eeb1038): two
# first calls at once must not each generate a key, one landing in the file
# and the other in the cache (R8-MAIN151-9).
_CREATE_LOCK = threading.Lock()


def load_or_create(path: Path | None = None) -> ServerIdentity:
    """This install's identity, generating it the first time. Idempotent:
    the file is the source of truth and is never regenerated over a usable
    one, because regenerating it would orphan every image ever prepared
    from this server."""
    target = identity_path() if path is None else path
    key = str(target)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    with _CREATE_LOCK:
        cached = _CACHE.get(key)              # another caller got here first
        if cached is not None:
            return cached
        identity = _read_identity(target)
        if identity is None:
            _refuse_a_foreign_document(target)
            seed = secrets.token_bytes(32)
            identity = ServerIdentity(seed=seed, public=public_key_for(seed), path=target)
            _write_identity(target, identity)
            log.info(
                "generated this server's identity %s (%s backend) at %s",
                identity.fingerprint, _backend(), target,
            )
        _CACHE[key] = identity
        return identity


def load_existing(path: Path | None = None) -> ServerIdentity | None:
    """This install's identity as the file holds it NOW, or None when there
    is no usable key file. Never generates one, and never caches: for the
    web process, which signs with the key the core made and publishes on
    ``/v1/health``, so it must never mint a second key of its own, and must
    pick up a rotation or restore without a restart."""
    target = identity_path() if path is None else path
    return _read_identity(target)


def reset_cache() -> None:
    """Forget the in-process cache. For tests, and for a rotation that
    rewrites the file underneath us."""
    _CACHE.clear()


def public_document() -> dict[str, str]:
    """The identity block ``/v1/health`` and the dashboard show. Degrades to
    an empty dict rather than failing a health check: an install whose
    config dir is read-only must still report healthy."""
    try:
        return load_or_create().public_document()
    except OSError as e:      # pragma: no cover — read-only config dir
        log.warning("could not load the server identity: %s", e)
        return {}


# ─── rotation ─────────────────────────────────────────────────────────────
#
# There is no in-band successor path yet: a satellite holds exactly one
# fingerprint, baked root-owned into its card, and nothing the core can say
# over the wire changes it. So rotating the key today means every card is
# re-prepared and re-flashed (or, for a hand-built unit, its pin files
# replaced by hand). This is the honest, explicit version of that — it
# retires the old key file rather than deleting it, so a later release that
# teaches satellites to accept a successor statement signed by the OLD key
# has something to sign with. docs/SECURITY_PRIVACY.md § Server identity
# says when to do this (the key file was copied off the box) and what it
# costs.

RETIRED_SUFFIX = ".retired-"


def rotate_identity(
    path: Path | None = None, *, confirm: bool = False, now: float | None = None
) -> dict[str, Any]:
    """Retire the current key and mint a new one — only with ``confirm``.

    Returns what happened: ``{rotated, old_fingerprint, new_fingerprint,
    retired_path, consequences}``. Without ``confirm`` nothing is written
    and ``rotated`` is False; the consequences are what a person must
    accept before saying yes."""
    target = identity_path() if path is None else path
    reset_cache()
    current = load_or_create(target)
    consequences = [
        "every satellite card prepared from this install trusts the OLD "
        "fingerprint and will refuse this server until it is re-prepared "
        "from the dashboard and re-flashed (a hand-built unit: replace "
        "/etc/domovoi/server-identity.json and ~/.domovoi/server-fingerprint.json "
        "by hand)",
        "the running core keeps the old key in memory until it is restarted",
        "the old key file is kept beside the new one, mode 0600, so a later "
        "release can publish a successor statement signed by it; delete it "
        "once every card has been re-prepared if the reason for rotating was "
        "that it had been copied",
    ]
    result: dict[str, Any] = {
        "rotated": False,
        "old_fingerprint": current.fingerprint,
        "new_fingerprint": None,
        "retired_path": None,
        "consequences": consequences,
    }
    if not confirm:
        return result
    stamp = time.strftime(
        "%Y%m%dT%H%M%SZ", time.gmtime(time.time() if now is None else now)
    )
    retired = target.with_name(target.name + RETIRED_SUFFIX + stamp)
    os.replace(target, retired)
    try:
        os.chmod(retired, 0o600)
    except OSError:      # pragma: no cover — Windows dev boxes
        pass
    reset_cache()
    fresh = load_or_create(target)
    log.warning(
        "rotated this server's identity: %s retired to %s, now %s — every "
        "prepared card must be re-prepared",
        current.fingerprint, retired, fresh.fingerprint,
    )
    result.update(
        rotated=True, new_fingerprint=fresh.fingerprint, retired_path=str(retired)
    )
    return result


# ─── backup and restore (1.5.0, S3-4) ─────────────────────────────────────
#
# A reinstall used to mint a new key, and every room set up for the old one
# then refused the house — rightly, and with no way back but setting each
# room up again. The way to avoid that is to keep the key: a keep-data
# uninstall leaves this file where it is, and a backup taken from the
# dashboard (or this module's CLI) can be handed to the next install.
#
# The backup IS the private key. It goes to nobody but an admin who just
# typed the password, is never logged, and is in no household export. A
# restore validates it completely before it is written — the format, the
# key pair (the public key and fingerprint must be the ones the private
# half makes, and it must sign something that verifies) — and never
# replaces a different key that is already here unless told to, in which
# case that key is retired beside it, not deleted. Nothing about a restore
# changes what a satellite checks: it holds the server to a fingerprint,
# and a restored key either is that fingerprint or it is refused.

BACKUP_KIND = "domovoi-server-identity-backup"
#: A real backup is well under a kilobyte; anything far past that is not one.
BACKUP_MAX_BYTES = 16 * 1024
BACKUP_FILENAME = "domovoi-house-identity.json"


class IdentityRestoreError(ValueError):
    """A backup that can't be used, with a reason a person can act on. The
    message never carries any of the file's contents."""


def backup_document(identity: ServerIdentity, *, now: float | None = None) -> dict[str, Any]:
    """The backup file's document: everything the key file holds, labelled
    as a backup, with when it was made. A secret."""
    stamp = time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now is None else now)
    )
    return {
        "kind": BACKUP_KIND,
        "schema": IDENTITY_SCHEMA,
        "created_at": stamp,
        "algorithm": ALGORITHM,
        "private_key": b64(identity.seed),
        "public_key": identity.public_key_b64,
        "fingerprint": identity.fingerprint,
        "note": (
            "This file is the Domovoi server's private key. Anyone who has it "
            "can pass for this house to its rooms. Keep it somewhere only you "
            "can open, and never share it."
        ),
    }


def backup_bytes(identity: ServerIdentity, *, now: float | None = None) -> bytes:
    return (json.dumps(backup_document(identity, now=now), indent=2) + "\n").encode("utf-8")


def validate_identity_document(doc: object) -> ServerIdentity:
    """The identity a backup (or a core key file) holds, or
    :class:`IdentityRestoreError`. Every check, none of them optional:

    * a document of the right kind (a backup, or a core key file; never a
      satellite's public record);
    * the schema, the algorithm, a 32-byte private key and a public key;
    * the key pair: the public key and the fingerprint are the ones the
      private key makes;
    * the key signs a fresh message and that signature verifies.
    """
    if not isinstance(doc, dict):
        raise IdentityRestoreError("not a Domovoi house identity backup (not a JSON object)")
    kind = doc.get("kind")
    if kind == _SATELLITE_RECORD_KIND:
        raise IdentityRestoreError(
            "this is a room device's record of its server (public only), not a "
            "house identity backup"
        )
    if kind is not None and kind != BACKUP_KIND:
        raise IdentityRestoreError("not a Domovoi house identity backup (unknown kind)")
    schema = doc.get("schema", IDENTITY_SCHEMA)
    if not isinstance(schema, int) or isinstance(schema, bool) or schema != IDENTITY_SCHEMA:
        raise IdentityRestoreError(
            "this backup was made by a different Domovoi version (unknown schema)"
        )
    if doc.get("algorithm") != ALGORITHM:
        raise IdentityRestoreError("not a Domovoi house identity backup (wrong algorithm)")
    seed = unb64(doc.get("private_key") or "")
    if seed is None or len(seed) != 32:
        raise IdentityRestoreError("the backup's private key is missing or damaged")
    public_claimed = unb64(doc.get("public_key") or "")
    if public_claimed is None or len(public_claimed) != 32:
        raise IdentityRestoreError("the backup's public key is missing or damaged")
    fingerprint_claimed = doc.get("fingerprint")
    if not isinstance(fingerprint_claimed, str) or not fingerprint_claimed:
        raise IdentityRestoreError("the backup has no fingerprint")
    try:
        public = public_key_for(seed)
    except ValueError as e:
        raise IdentityRestoreError("the backup's private key is damaged") from e
    if public != public_claimed:
        raise IdentityRestoreError(
            "the backup's keys don't belong together (its public key is not "
            "the one its private key makes): the file was changed or damaged"
        )
    identity = ServerIdentity(seed=seed, public=public)
    if fingerprint_claimed != identity.fingerprint:
        raise IdentityRestoreError(
            "the backup's fingerprint is not its key's: the file was changed or damaged"
        )
    probe = b"domovoi-identity-restore-check\x00" + secrets.token_bytes(16)
    if not verify(public, probe, sign(seed, probe)):
        raise IdentityRestoreError("the backup's key does not sign correctly")
    return identity


def read_backup(path: Path) -> ServerIdentity:
    """Read and validate a backup file. :class:`IdentityRestoreError` for
    anything that is not a usable one."""
    try:
        if path.is_symlink():
            raise IdentityRestoreError(f"{path} is a link; give the file itself")
        size = path.stat().st_size
    except OSError as e:
        raise IdentityRestoreError(f"can't read {path}: {e.strerror or e}") from e
    if size > BACKUP_MAX_BYTES:
        raise IdentityRestoreError("not a Domovoi house identity backup (far too large)")
    try:
        raw = path.read_bytes()
    except OSError as e:
        raise IdentityRestoreError(f"can't read {path}: {e.strerror or e}") from e
    return read_backup_bytes(raw)


def read_backup_bytes(raw: bytes) -> ServerIdentity:
    """:func:`read_backup` for a backup already in memory (stdin)."""
    if len(raw) > BACKUP_MAX_BYTES:
        raise IdentityRestoreError("not a Domovoi house identity backup (far too large)")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise IdentityRestoreError("not a Domovoi house identity backup (not JSON)") from e
    return validate_identity_document(doc)


def restore_identity(
    source: Path | bytes, path: Path | None = None, *, replace: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    """Install the identity in the backup at ``source`` (a file, or its
    bytes) as this install's.

    Returns ``{restored, fingerprint, replaced, retired_path}``.
    ``restored`` is False when the install already has exactly this key
    (nothing to do). A DIFFERENT working key already here is refused
    unless ``replace``; then it is retired beside the new one (mode 0600,
    like :func:`rotate_identity`), never deleted. A damaged key file of our
    own is replaced, as :func:`load_or_create` would regenerate it; a
    satellite's record there is refused, as everywhere else."""
    target = identity_path() if path is None else path
    incoming = read_backup_bytes(source) if isinstance(source, bytes) else read_backup(source)
    current = _read_identity(target)
    result: dict[str, Any] = {
        "restored": False, "fingerprint": incoming.fingerprint,
        "replaced": None, "retired_path": None,
    }
    if current is not None and current.seed == incoming.seed:
        return result
    if current is None and target.exists():
        try:
            _refuse_a_foreign_document(target)
        except IdentityFileConflict as e:
            raise IdentityRestoreError(str(e)) from e
    retired = None
    if current is not None:
        if not replace:
            raise IdentityRestoreError(
                f"this install already has a different identity ({current.fingerprint}) "
                f"and the backup is {incoming.fingerprint}. Replacing it means rooms set "
                "up for the current one stop trusting this server: say so explicitly "
                "(--replace-existing) if that is what you want"
            )
        stamp = time.strftime(
            "%Y%m%dT%H%M%SZ", time.gmtime(time.time() if now is None else now)
        )
        retired = target.with_name(target.name + RETIRED_SUFFIX + stamp)
        os.replace(target, retired)
        try:
            os.chmod(retired, 0o600)
        except OSError:      # pragma: no cover — Windows dev boxes
            pass
        result["replaced"] = current.fingerprint
        result["retired_path"] = str(retired)
    tmp = target.with_name(target.name + ".restoring")
    try:
        tmp.unlink()
    except FileNotFoundError:
        pass
    _write_identity(tmp, ServerIdentity(seed=incoming.seed, public=incoming.public, path=target))
    os.replace(tmp, target)
    reset_cache()
    result["restored"] = True
    # The fingerprint is public; the key never reaches a log.
    log.warning(
        "restored this server's identity %s from a backup%s",
        incoming.fingerprint,
        f" (the previous {current.fingerprint} retired to {retired})" if retired else "",
    )
    return result


def _stdin_backup() -> bytes:
    import sys

    return sys.stdin.buffer.read(BACKUP_MAX_BYTES + 1)


def main(argv: list[str] | None = None) -> int:
    """``python -m domovoi.server_identity --rotate-identity
    [--confirm-reprovision]`` — see :func:`rotate_identity`; and the
    backup verbs: ``--check-backup FILE``, ``--restore-identity FILE
    [--replace-existing]`` (:func:`restore_identity`) and ``--write-backup
    FILE``. Exit 0 done, 1 refused (the reason on stderr), 2 rotation not
    confirmed."""
    import argparse
    import sys

    parser = argparse.ArgumentParser(
        prog="python -m domovoi.server_identity",
        description="Show, rotate, back up or restore this install's server identity.",
    )
    parser.add_argument(
        "--rotate-identity", action="store_true",
        help="retire the current Ed25519 key and mint a new one",
    )
    parser.add_argument(
        "--confirm-reprovision", action="store_true",
        help="actually rotate: you accept that every prepared satellite card "
             "must be re-prepared and re-flashed",
    )
    parser.add_argument(
        "--path", type=Path, default=None,
        help="the key file (default: the install's ~/.domovoi/server-identity.json)",
    )
    parser.add_argument(
        "--check-backup", type=Path, metavar="FILE",
        help="check a house identity backup (format and key pair) and print "
             "its fingerprint; changes nothing; - reads it from stdin",
    )
    parser.add_argument(
        "--restore-identity", type=Path, metavar="FILE",
        help="make the identity in this backup this install's (checked first); "
             "- reads the backup from stdin",
    )
    parser.add_argument(
        "--replace-existing", action="store_true",
        help="with --restore-identity: replace a DIFFERENT identity this install "
             "already has (it is retired beside the new one, not deleted)",
    )
    parser.add_argument(
        "--write-backup", type=Path, metavar="FILE",
        help="write a backup of this install's identity to FILE (a new file, "
             "mode 0600). It is the private key: keep it safe",
    )
    args = parser.parse_args(argv)
    if args.check_backup is not None:
        try:
            identity = (read_backup_bytes(_stdin_backup()) if str(args.check_backup) == "-"
                        else read_backup(args.check_backup))
        except IdentityRestoreError as e:
            print(f"not usable: {e}", file=sys.stderr)
            return 1
        print(f"fingerprint {identity.fingerprint}")
        return 0
    if args.restore_identity is not None:
        try:
            source = (_stdin_backup() if str(args.restore_identity) == "-"
                      else args.restore_identity)
            result = restore_identity(source, args.path, replace=args.replace_existing)
        except IdentityRestoreError as e:
            print(f"not restored: {e}", file=sys.stderr)
            return 1
        if not result["restored"]:
            print(f"unchanged   this install already has {result['fingerprint']}")
        else:
            print(f"restored    {result['fingerprint']}")
            if result["retired_path"]:
                print(f"retired     {result['replaced']} -> {result['retired_path']}")
        return 0
    if args.write_backup is not None:
        identity = load_or_create(args.path)
        try:
            fd = os.open(args.write_backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except OSError as e:
            print(f"can't write {args.write_backup}: {e.strerror or e} "
                  "(it must be a new file)", file=sys.stderr)
            return 1
        try:
            os.write(fd, backup_bytes(identity))
        finally:
            os.close(fd)
        print(f"wrote a backup of {identity.fingerprint} to {args.write_backup}")
        print("It is this server's private key: keep it where only you can open it.")
        return 0
    if not args.rotate_identity:
        identity = load_or_create(args.path)
        print(f"fingerprint {identity.fingerprint}")
        print(f"key file    {args.path or identity_path()}")
        return 0
    result = rotate_identity(args.path, confirm=args.confirm_reprovision)
    out = sys.stdout
    if not result["rotated"]:
        print(f"current fingerprint: {result['old_fingerprint']}", file=out)
        print("Rotating the server identity means:", file=out)
        for line in result["consequences"]:
            print(f"  - {line}", file=out)
        print(
            "Nothing was changed. Re-run with --confirm-reprovision to rotate.",
            file=out,
        )
        return 2
    print(f"retired  {result['old_fingerprint']} -> {result['retired_path']}", file=out)
    print(f"new      {result['new_fingerprint']}", file=out)
    print(
        "Restart the core, then re-prepare and re-flash every satellite card.",
        file=out,
    )
    return 0


if __name__ == "__main__":      # pragma: no cover — exercised through main()
    raise SystemExit(main())
