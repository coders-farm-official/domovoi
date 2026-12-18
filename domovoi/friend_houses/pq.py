"""The hybrid (X25519 + ML-KEM-768) layer of Friend Houses and away chat.

Friend Houses ("serverless messaging and friend system between households")
and away chat run Noise IK over Tor. Since 1.6.0 an upgraded caller also
sends a fresh ML-KEM-768 encapsulation key (FIPS 203) inside Noise message
1, the answerer sends back a ciphertext inside message 2, and both mix the
ML-KEM shared secret with Noise's final chaining key (:func:`combine`), so a
recording of the connection stays private even if X25519 is broken one day
(design note PQ-HYBRID, docs/FRIEND_HOUSES_WIRE.md "Hybrid handshakes").

What lives here is what both the core and the listener container need:
standard library and ``cryptography`` only (``listener_runtime.SOURCES``).

* :func:`generate`, :func:`encapsulate`, :func:`decapsulate`: thin wrappers
  around pyca/cryptography's ``MLKEM768`` (OpenSSL 3.5 or later underneath).
  :func:`encapsulate` loads the caller's key first, which runs FIPS 203's
  encapsulation-key check (7.2); any failure is :class:`PQRefused`, which the
  answering side treats like any refused handshake (silent close, finding L2).
* :func:`combine`: the HKDF combiner, exactly as the note's 2.2.
* :func:`self_check`: one ML-KEM round and one known-answer decapsulation,
  run once at start by the core and by the listener. A house advertises
  the hybrid protocols only when both passed (finding M2).

There is deliberately no pure-Python ML-KEM here (crypto_backend's rule):
decapsulation touches secret data, and pure Python isn't constant time. The
test-only reference in domovoi/tests/mlkem_ref.py makes the vectors.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re

log = logging.getLogger(__name__)

EK_SIZE = 1184
CT_SIZE = 1088
SS_SIZE = 32
SEED_SIZE = 64
#: The ML-KEM version byte after the hello in message 1. 1 = ML-KEM-768.
PQ_VERSION = 1

COMBINER_CONTEXT = b"domovoi-pq-hybrid-v1"
LABEL_SESSION = b"fh-session"
LABEL_PAIRING = b"fh-pairing"
LABEL_AWAY = b"away"
LABELS = frozenset({LABEL_SESSION, LABEL_PAIRING, LABEL_AWAY})

#: Each sender rekeys its own direction after this many transport frames
#: or this many seconds, whichever comes first (note 2.3, finding L4).
REKEY_FRAMES = 65536
REKEY_SECONDS = 600.0
#: A hybrid connection older than this is closed and dialled again.
MAX_CONNECTION_SECONDS = 24 * 3600.0


class PQRefused(Exception):
    """An ML-KEM value from the other end was refused (wrong size, an
    encapsulation key that fails FIPS 203's check). Never says more."""


class PQUnavailable(Exception):
    """This process can't do ML-KEM-768 (an old ``cryptography`` or an
    OpenSSL without it)."""


def _mlkem():
    try:
        from cryptography.hazmat.primitives.asymmetric import mlkem
    except ImportError as exc:  # cryptography < 47
        raise PQUnavailable("this cryptography has no ML-KEM") from exc
    return mlkem


def generate():
    """A fresh ML-KEM-768 key pair for one connection: ``(private, ek)``."""
    mlkem = _mlkem()
    try:
        private = mlkem.MLKEM768PrivateKey.generate()
    except Exception as exc:  # UnsupportedAlgorithm and friends
        raise PQUnavailable(str(exc)) from exc
    return private, private.public_key().public_bytes_raw()


def from_seed(seed: bytes):
    """The key pair FIPS 203's KeyGen_internal makes from ``d || z`` (64
    bytes): ``(private, ek)``. For the vectors and the start-up check."""
    if len(seed) != SEED_SIZE:
        raise ValueError("an ML-KEM seed is 64 bytes")
    mlkem = _mlkem()
    private = mlkem.MLKEM768PrivateKey.from_seed_bytes(seed)
    return private, private.public_key().public_bytes_raw()


def encapsulate(ek: bytes) -> tuple[bytes, bytes]:
    """``(shared secret, ciphertext)`` for the caller's ``ek``. The key is
    checked first (size, then FIPS 203's encoding check, which OpenSSL runs
    when it loads the key); anything wrong is :class:`PQRefused`."""
    if not isinstance(ek, (bytes, bytearray)) or len(ek) != EK_SIZE:
        raise PQRefused("bad encapsulation key")
    mlkem = _mlkem()
    try:
        public = mlkem.MLKEM768PublicKey.from_public_bytes(bytes(ek))
        shared, ct = public.encapsulate()
    except Exception as exc:  # noqa: BLE001 — any refusal is the same refusal
        raise PQRefused("bad encapsulation key") from exc
    if len(shared) != SS_SIZE or len(ct) != CT_SIZE:
        raise PQRefused("bad encapsulation")
    return shared, ct


def decapsulate(private, ct: bytes) -> bytes:
    """The shared secret in ``ct``. A wrong ciphertext gives a wrong secret
    (ML-KEM's implicit rejection), so the first transport frame fails."""
    if not isinstance(ct, (bytes, bytearray)) or len(ct) != CT_SIZE:
        raise PQRefused("bad ciphertext")
    try:
        return private.decapsulate(bytes(ct))
    except Exception as exc:  # noqa: BLE001
        raise PQRefused("bad ciphertext") from exc


def _hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    """RFC 5869 HKDF-SHA256 (standard library: the listener and the phones'
    vectors compute the same bytes)."""
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    out, block, counter = b"", b"", 1
    while len(out) < length:
        block = hmac.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        out += block
        counter += 1
    return out[:length]


def combine(ss_kem: bytes, ck: bytes, h: bytes, ek: bytes, ct: bytes,
            label: bytes) -> tuple[bytes, bytes, bytes]:
    """The hybrid keys (note 2.2): ``(k_i2r, k_r2i, h_pq)``.

    ``ikm = ss_kem || ck``, ``salt = h``,
    ``info = "domovoi-pq-hybrid-v1" || label || SHA-256(ek) || SHA-256(ct)``,
    64 bytes of HKDF-SHA256 split into the caller-to-answerer key and the
    answerer-to-caller key; ``h_pq = SHA-256(h || "domovoi-pq-hybrid-v1" ||
    SHA-256(ek) || SHA-256(ct))`` replaces ``h`` for anything that reads
    this handshake's hash later (the friending code)."""
    if label not in LABELS:
        raise ValueError("unknown hybrid label")
    if len(ss_kem) != SS_SIZE or len(ck) != 32 or len(h) != 32:
        raise ValueError("the hybrid inputs have the wrong sizes")
    if len(ek) != EK_SIZE or len(ct) != CT_SIZE:  # the same two checks as the Rust and Kotlin combiners
        raise ValueError("the hybrid inputs have the wrong sizes")
    ek_hash, ct_hash = hashlib.sha256(ek).digest(), hashlib.sha256(ct).digest()
    okm = _hkdf(h, ss_kem + ck, COMBINER_CONTEXT + label + ek_hash + ct_hash, 64)
    h_pq = hashlib.sha256(h + COMBINER_CONTEXT + ek_hash + ct_hash).digest()
    return okm[:32], okm[32:], h_pq


# ─── the start-up check (note 6.1, finding M2) ────────────────────────────
# One known answer: the seed 00 01 .. 3f, the ciphertext made with
# encapsulation randomness 42 42 .. 42 (FIPS 203 Encaps_internal, by the
# test-only reference; the same case is in the shared vector file).
_KAT_SEED = bytes(range(64))
_KAT_EK_SHA256 = "0b7934c83125c788995e2ba6bd761e33046b3e40571be53e023309a29f398cc9"
_KAT_SS = "b83e7f23b33f909715c7a50b0d4b1f6684d53e1f4b9056f803b29f058ccb5566"
_KAT_CT = (
    "28aba0d0d59bdbb12a8d5925c51d51dac3245003a15015476bd2dbfd07661b19c2a1ed36976808c98d0c5340d952e530"
    "d71142b0626d5658a5f2d011b9ec12593be34d3146dd36bbe50ba0f8d12295ebfbc6d5c030899c76c3dbe512e4e8524a"
    "23e7a35c564959bfb4daf6063899d41cabbbc7e082ab70c4f3de837d231f9c21cc5ea855e7e2cf11927ea2e8614523bb"
    "0c8e59f6b6cf4fd343bb7ba64ca2bef6ab5297e97369adba8e667e8e79a7ac76752081e596ffcfc9b87f8c9b032c6879"
    "eac59e946b41abbe82afe3f81d863a610af3ea9f6480413d4505ef15d303f9caa71dfa32cc20c5fada89a024fed34eea"
    "bc1456a8fa01291b4b9d835d9464412992b672f6f0803767561de14c420190e24dc4add9bdbd4f3916974de2e8bbc6b5"
    "ebf039e40420eeaa370e0adc289d1b3f784e22887c8cae9bd4de00a15bdf1c87df56072db74c5e2b7ff41c43a534f3cc"
    "03ad6c24ac7f2d7e660e687c61cbedf4b201286e244992996ceeaf927c3b75aa69ae7769a14c85a61649999a944ae464"
    "b125c7a5a50e244f3c9b6729acba28d4ea61cb572515b98f0c912688ec236d61cbc8328f6b303389f85035821acfa756"
    "2ec48003390c62a536833fb8ade8aa2e2d7c26b2d913fe05a10afe1f9bc54e96e68cbca2f4264d5911878173716e4bca"
    "4a8b1efa4c26d53b821631d9402064fce4136594464615da80baa88c8fed77f690d421ce2990c24791f0dc7670476896"
    "88e5a045475475f1c3501e6f8edf36f8a089cb88884c4dfc62be93005223274fc52c5c4c2a4c302b7e62d33a2e1da3cf"
    "f64a835c7d2c5d1156565c7e4c65bff585a0f58e1db3767783bc373de3b97e0d9e08a92c8846efa6a053d1b4ec44b5e3"
    "ad7f1843a8c40e4b4047f9ed290dafe05c3e914e7bb13744f6414779586350a0de060dab62a148cab1460765ceb8adb1"
    "ac73ddd46dff02b1d834a383e0dfbf015d2516047c1c9445cf6f6d3cafd79aaaaa5018934e8da60d2d143c2e3d9fd487"
    "91f94172dc85923d0c3103ddc0970939580d474874665dcce1e5e213edb6effa6a5f3fcd43df35df56acab1497101b72"
    "8b32345c87f8bee6f6da98ecc9aeb718e3828bd2b034a587d2f179e7d18050afd96dbab019308eae39584eb18689ffd0"
    "1d72d9b925db83267051048f83c09660a58a712c526f3036aa4977249f30f075bb6364028ff1732a625f03c48b409a1a"
    "575886332640211a660385fcab7565f04d1179a5e895cc44d18e972253b68c4a7c51a8c8518968a264a8a44ee47d076d"
    "5f44c7f0bc213b42cd713ca00fb78347adecb058e93ef0c22ed9f04363fe4a663536da21e8bd99d3e5c504cfc5a31177"
    "4390b6fc09d892f37ceb4ad7386dee5fe9ea1d0863293fb26a1e2cf362040f88c8899d44cee3c6dd713c6f867cb67e22"
    "c2cc3ac1ccc50cb1945cd93418f94178365f4a11a26cb9680dceb8f8b41cc7a423ec4cba91a901be795225eab4592487"
    "a95f930a8bb2a7bc6ec628efcd1ecf04ad654a3149425f0d63a61bb9d0dad97a"
)

_STATE: dict[str, bool | None] = {"ok": None}


def self_check(*, force: bool = False) -> bool:
    """One ML-KEM-768 round (generate, encapsulate, decapsulate, compare)
    and one known-answer decapsulation. False (logged, never raised) when
    this process can't do ML-KEM: the house then stays classical and says
    so. The answer is kept for the life of the process."""
    if _STATE["ok"] is not None and not force:
        return bool(_STATE["ok"])
    ok = False
    try:
        private, ek = generate()
        shared, ct = encapsulate(ek)
        if not hmac.compare_digest(decapsulate(private, ct), shared):
            raise PQUnavailable("an ML-KEM round didn't agree")
        kat_private, kat_ek = from_seed(_KAT_SEED)
        if hashlib.sha256(kat_ek).hexdigest() != _KAT_EK_SHA256:
            raise PQUnavailable("ML-KEM key generation gave the wrong key")
        if decapsulate(kat_private, bytes.fromhex("".join(_KAT_CT))).hex() != _KAT_SS:
            raise PQUnavailable("ML-KEM decapsulation gave the wrong secret")
        ok = True
    except Exception as e:  # noqa: BLE001 — never a crash, never a silent claim
        log.warning("this process can't make hybrid (ML-KEM-768) connections: %s", e)
    _STATE["ok"] = ok
    return ok


# ─── app versions (away chat, note 5.3) ───────────────────────────────────

_VERSION = re.compile(r"^(\d{1,6})(?:\.(\d{1,6}))?(?:\.(\d{1,6}))?")


def version_tuple(version: str) -> tuple[int, int, int] | None:
    """``1.6.0-beta.2`` -> ``(1, 6, 0)``; None when it doesn't start with a
    number. Pre-release suffixes count as the release (a beta of the first
    version that speaks DAC2 speaks it too)."""
    m = _VERSION.match(version or "")
    if m is None:
        return None
    return tuple(int(g) if g else 0 for g in m.groups())  # type: ignore[return-value]


def version_at_least(version: str, floor: str | None) -> bool:
    if floor is None:
        return False
    have, need = version_tuple(version), version_tuple(floor)
    return have is not None and need is not None and have >= need


def main(argv: list[str] | None = None) -> int:  # pragma: no cover — CI's image check
    """``python3 -m domovoi.friend_houses.pq --selfcheck``: exit 0 when this
    interpreter passes the start-up check (the listener image's CI job)."""
    import sys

    args = sys.argv[1:] if argv is None else argv
    if args != ["--selfcheck"]:
        print("usage: python3 -m domovoi.friend_houses.pq --selfcheck", file=sys.stderr)
        return 2
    ok = self_check()
    print("ML-KEM-768 self-check:", "passed" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
