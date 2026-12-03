"""Make domovoi/tests/vectors/pq_hybrid.json, the shared hybrid vectors.

The file is the contract between every implementation of Domovoi's hybrid
(X25519 + ML-KEM-768) handshakes: the core and the listener (Python), the
phones' Rust library (native/domovoi-tor), and the Kotlin and Swift code
around it. Its format is described in the file itself (``about``) and in
docs/FRIEND_HOUSES_WIRE.md, "Hybrid handshakes".

Everything here is deterministic: fixed keys, fixed ML-KEM seeds and fixed
encapsulation randomness. Encapsulation with chosen randomness needs FIPS
203's Encaps_internal, which pyca/cryptography doesn't expose, so the
test-only reference (domovoi/tests/mlkem_ref.py) makes those ciphertexts;
every one of them is also decapsulated by OpenSSL here, and the file is not
written unless OpenSSL agrees on every key, ciphertext and secret.

    python scripts/dev/gen_pq_vectors.py           # write the file
    python scripts/dev/gen_pq_vectors.py --check   # exit 1 if it differs
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from cryptography.hazmat.primitives.asymmetric import mlkem  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey  # noqa: E402

from domovoi.friend_houses import identity as fid  # noqa: E402
from domovoi.friend_houses import pairing as fp  # noqa: E402
from domovoi.friend_houses import pq  # noqa: E402
from domovoi.friend_houses.noise import CipherState, Handshake  # noqa: E402
from domovoi.tests import mlkem_ref as ref  # noqa: E402

OUT = ROOT / "domovoi" / "tests" / "vectors" / "pq_hybrid.json"


def h(b: bytes) -> str:
    return b.hex()


def seq(start: int, n: int) -> bytes:
    return bytes((start + i) % 256 for i in range(n))


ABOUT = {
    "what": "Domovoi hybrid (X25519 + ML-KEM-768) vectors, format 1. Owned by the core "
            "(domovoi/friend_houses/pq.py), made by scripts/dev/gen_pq_vectors.py; the spec is "
            "docs/FRIEND_HOUSES_WIRE.md, 'Hybrid handshakes'. Every byte string is lower-case hex. Every "
            "implementation (pytest, cargo test in native/domovoi-tor, fh_direct, the Android JVM tests, "
            "DomovoiKit) checks every section it can; each section is optional to a reader.",
    "mlkem768": "array of {d, z, ek, dk_sha256, m, ct, ss}: FIPS 203 KeyGen_internal(d, z) gives ek (seed = "
                "d || z, 64 bytes: pyca from_seed_bytes, libcrux generate_key_pair) and a 2,400-byte dk "
                "whose SHA-256 is dk_sha256; Encaps_internal(ek, m) = (ss, ct). A library that can't fix m "
                "checks Decaps(dk, ct) = ss instead.",
    "mlkem768_implicit_reject": "array of {d, z, ct, ss}: ct has one bit flipped; FIPS 203 decapsulation "
                                "returns ss = J(z || ct), never an error. Kyber round 3 fails these.",
    "invalid_ek": "array of {ek, why}: keys every answering side must refuse BEFORE encapsulating: a "
                  "coefficient >= q = 3329 (FIPS 203 7.2's modulus check), or the wrong length.",
    "mlkem768_official": "{acvp, cctv, note}: slots for the NIST ACVP and C2SP CCTV ML-KEM-768 files "
                         "(null until added).",
    "combiner": "array of {label, ss_kem, ck, h, ek, ct, ek_sha256, ct_sha256, k_i2r, k_r2i, h_pq}: okm = "
                "HKDF-SHA256(salt = h, ikm = ss_kem || ck, info = 'domovoi-pq-hybrid-v1' || label || "
                "SHA-256(ek) || SHA-256(ct), 64); k_i2r = okm[0:32] (caller to answerer), k_r2i = okm[32:64]; "
                "h_pq = SHA-256(h || 'domovoi-pq-hybrid-v1' || SHA-256(ek) || SHA-256(ct)). Labels: "
                "fh-session, fh-pairing, away.",
    "rekey": "array of {k, rekeyed}: Noise Rekey(k) = ENCRYPT(k, nonce 2^64-1, ad empty, 32 zero bytes)[0:32]; "
             "the nonce counter carries on.",
    "handshakes": "array: whole Noise_IK (or IKpsk2) runs with the ML-KEM exchange inside the payloads: "
                  "message 1 payload = payload1 || 0x01 || ek (ek from mlkem_seed), message 2 payload = "
                  "payload2 || ct (Encaps_internal with encaps_m), then the combiner with 'label' instead of "
                  "Split(). frames_*: transport messages (ChaCha20-Poly1305, ad empty, nonce = 4 zero bytes "
                  "|| counter u64 LE); rekey_after.i2r = n: the sender rekeys after its n-th frame (on the "
                  "wire that frame is the REKEY, sent under the old key).",
    "statement_v2": "an address statement v2 (202 bytes, context domovoi-fh-address-v2) for the given seeds.",
    "pairing_code_v4": "the 6-digit friending code of pairing v3 (DFP3), over h_pq.",
}


def mlkem_sections() -> dict:
    cases, reject, invalid = [], [], []
    seeds = [seq(0, 64), seq(0x80, 64), bytes([0xA5]) * 32 + bytes([0x5A]) * 32]
    for key, m in ((0, bytes([0x42]) * 32), (1, seq(7, 32)), (2, bytes(32))):
        d_z = seeds[key]
        ek, dk = ref.keygen(d_z[:32], d_z[32:])
        assert mlkem.MLKEM768PrivateKey.from_seed_bytes(d_z).public_key().public_bytes_raw() == ek
        ss, ct = ref.encaps(ek, m)
        assert mlkem.MLKEM768PrivateKey.from_seed_bytes(d_z).decapsulate(ct) == ss
        cases.append({"d": h(d_z[:32]), "z": h(d_z[32:]), "ek": h(ek),
                      "dk_sha256": h(hashlib.sha256(dk).digest()), "m": h(m), "ct": h(ct), "ss": h(ss)})
        bad = bytearray(ct)
        bad[(key * 97) % len(bad)] ^= 0x01
        bad = bytes(bad)
        ss_bad = ref.decaps(dk, bad)
        assert mlkem.MLKEM768PrivateKey.from_seed_bytes(d_z).decapsulate(bad) == ss_bad != ss
        reject.append({"d": h(d_z[:32]), "z": h(d_z[32:]), "ct": h(bad), "ss": h(ss_bad)})
    ek0 = ref.keygen(seeds[0][:32], seeds[0][32:])[0]
    # One coefficient set to q (3329 = 0xD01), as 12 bits little-endian, in
    # the first, a middle and the last polynomial; and 0xFFF (4095).
    for poly, coeff, value, why in ((0, 0, 3329, "first coefficient = q"),
                                    (1, 128, 4095, "a coefficient = 4095"),
                                    (2, 255, 3329, "last coefficient of t[2] = q")):
        raw = bytearray(ek0)
        base = 384 * poly + (coeff // 2) * 3
        b0, b1, b2 = raw[base], raw[base + 1], raw[base + 2]
        if coeff % 2 == 0:
            b0, b1 = value & 0xFF, (b1 & 0xF0) | (value >> 8)
        else:
            b1, b2 = (b1 & 0x0F) | ((value & 0x0F) << 4), value >> 4
        raw[base], raw[base + 1], raw[base + 2] = b0, b1, b2
        bad_ek = bytes(raw)
        assert not ref.ek_valid(bad_ek)
        invalid.append({"ek": h(bad_ek), "why": why})
    invalid.append({"ek": h(ek0[:-1]), "why": "1,183 bytes"})
    invalid.append({"ek": h(ek0 + b"\x00"), "why": "1,185 bytes"})
    return {
        "mlkem768": cases, "mlkem768_implicit_reject": reject, "invalid_ek": invalid,
        "mlkem768_official": {
            "acvp": None, "cctv": None,
            "note": "The NIST ACVP ML-KEM-768 keyGen/encapDecap files and C2SP CCTV's ML-KEM vectors "
                    "(unlucky and bad-encapsulation-key cases) go here once downloaded with the owner's OK. "
                    "The cases above were made with FIPS 203 Encaps_internal (domovoi/tests/mlkem_ref.py) and "
                    "every key, ciphertext and secret checked against OpenSSL (pyca/cryptography 50.0.2).",
        },
    }


def combiner_section() -> list:
    out = []
    for i, label in enumerate((pq.LABEL_SESSION, pq.LABEL_PAIRING, pq.LABEL_AWAY)):
        ss, ck, hh = seq(i, 32), seq(0x40 + i, 32), seq(0x80 + i, 32)
        ek, ct = seq(0x10 + i, pq.EK_SIZE), seq(0x20 + i, pq.CT_SIZE)
        k1, k2, hpq = pq.combine(ss, ck, hh, ek, ct, label)
        out.append({"label": label.decode(), "ss_kem": h(ss), "ck": h(ck), "h": h(hh), "ek": h(ek), "ct": h(ct),
                    "ek_sha256": h(hashlib.sha256(ek).digest()), "ct_sha256": h(hashlib.sha256(ct).digest()),
                    "k_i2r": h(k1), "k_r2i": h(k2), "h_pq": h(hpq)})
    return out


def rekey_section() -> list:
    out = []
    for i in range(2):
        key = seq(0x33 * (i + 1), 32)
        cs = CipherState(key)
        cs.rekey()
        out.append({"k": h(key), "rekeyed": h(cs._key)})
    return out


def _x(seed: int) -> X25519PrivateKey:
    return X25519PrivateKey.from_private_bytes(seq(seed, 32))


def handshake(name: str, prologue: bytes, label: bytes, *, psk: bytes | None = None) -> dict:
    pattern = "IKpsk2" if psk is not None else "IK"
    s_i, s_r, e_i, e_r = _x(1), _x(2), _x(3), _x(4)
    seed, m = seq(0x90, 64), seq(0xC0, 32)
    payload1, payload2 = b"hello from the caller", b"hello from the answerer"
    init = Handshake(pattern, initiator=True, prologue=prologue, static=s_i,
                     remote_static=fid.public_bytes(s_r), psk=psk, ephemeral=e_i)
    resp = Handshake(pattern, initiator=False, prologue=prologue, static=s_r, ephemeral=e_r)
    private, ek = pq.from_seed(seed)
    msg1 = init.write_message(payload1 + bytes([pq.PQ_VERSION]) + ek)
    got1 = resp.read_message(msg1)
    assert got1[-pq.EK_SIZE:] == ek
    ss, ct = ref.encaps(ek, m)
    if psk is not None:
        resp.provide_psk(psk)
    msg2 = resp.write_message(payload2 + ct)
    got2 = init.read_message(msg2)
    assert pq.decapsulate(private, got2[-pq.CT_SIZE:]) == ss
    ck, hh = init.chaining_key, init.handshake_hash
    assert (ck, hh) == (resp.chaining_key, resp.handshake_hash)
    ti = init.hybrid_transport(ss, ek, ct, label)
    tr = resp.hybrid_transport(ss, ek, ct, label)
    k1, k2, hpq = pq.combine(ss, ck, hh, ek, ct, label)
    frames_i2r, frames_r2i = [], []
    for n in range(3):
        plain = bytes([0x10]) + seq(n, 8)  # a PING-shaped body
        c = ti.encrypt(plain)
        assert tr.decrypt(c) == plain
        frames_i2r.append({"plain": h(plain), "cipher": h(c)})
        if n == 0:  # the caller rekeys after its first frame
            ti.rekey_send()
            tr.rekey_recv()
    for n in range(2):
        plain = bytes([0x11]) + seq(0x50 + n, 8)
        c = tr.encrypt(plain)
        assert ti.decrypt(c) == plain
        frames_r2i.append({"plain": h(plain), "cipher": h(c)})
    return {
        "name": name, "pattern": f"Noise_{pattern}_25519_ChaChaPoly_SHA256", "prologue": prologue.decode(),
        "label": label.decode(),
        "initiator_static": h(seq(1, 32)), "responder_static": h(seq(2, 32)),
        "initiator_ephemeral": h(seq(3, 32)), "responder_ephemeral": h(seq(4, 32)),
        "psk": h(psk) if psk is not None else None,
        "mlkem_seed": h(seed), "encaps_m": h(m), "ek_sha256": h(hashlib.sha256(ek).digest()),
        "ct": h(ct), "ss_kem": h(ss),
        "payload1": h(payload1), "payload2": h(payload2),
        "msg1": h(msg1), "msg2": h(msg2), "ck": h(ck), "h": h(hh), "h_pq": h(hpq),
        "k_i2r": h(k1), "k_r2i": h(k2),
        "frames_i2r": frames_i2r, "frames_r2i": frames_r2i, "rekey_after": {"i2r": 1, "r2i": None},
    }


def statement_section() -> dict:
    house_seed, session, onion = seq(0x11, 32), seq(0x22, 32), seq(0x33, 32)
    mldsa_seed = seq(0x44, 32)
    keys = fid.HouseKeys(house_seed, session, None, mldsa_seed)
    st = keys.address_statement_v2(onion, 1_800_000_000)
    assert fid.AddressStatement.parse(st.to_bytes()) == st
    mldsa_pub = MLDSA65PrivateKey.from_seed_bytes(mldsa_seed).public_key().public_bytes_raw()
    return {"house_seed": h(house_seed), "session_private": h(session), "onion_key": h(onion),
            "issued_at": 1_800_000_000, "flags": 1, "mldsa65_seed": h(mldsa_seed),
            "mldsa65_public_sha256": h(hashlib.sha256(mldsa_pub).digest()),
            "context": fid.CTX_ADDRESS_V2.decode(), "statement": h(st.to_bytes())}


def code_section() -> dict:
    hh, a, b, na, nb = seq(1, 32), seq(2, 32), seq(3, 32), seq(4, 32), seq(5, 32)
    return {"context": fp.CODE_CONTEXT_V4.decode(), "h_pq": h(hh), "inviter_house": h(a), "asker_house": h(b),
            "n_inviter": h(na), "n_asker": h(nb), "code": fp.code(hh, a, b, na, nb, v3=True)}


def build() -> str:
    doc = {
        "about": ABOUT,
        "format": 1,
        **mlkem_sections(),
        "combiner": combiner_section(),
        "rekey": rekey_section(),
        "handshakes": [
            handshake("fh-session (DFH2)", b"domovoi-fh-session-v2-pq", pq.LABEL_SESSION),
            handshake("away (DAC2)", b"domovoi-away-v2-pq", pq.LABEL_AWAY),
            handshake("fh-pairing (DFP3)", b"domovoi-fh-pairing-v3-pq", pq.LABEL_PAIRING, psk=seq(0xEE, 32)),
        ],
        "statement_v2": statement_section(),
        "pairing_code_v4": code_section(),
    }
    return json.dumps(doc, indent=1) + "\n"


def main(argv: list[str]) -> int:
    text = build()
    if argv[1:] == ["--check"]:
        if OUT.read_text(encoding="utf-8") != text:
            print(f"{OUT} differs from what the generator makes now")
            return 1
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {OUT} ({len(text)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
