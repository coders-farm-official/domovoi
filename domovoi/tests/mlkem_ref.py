"""A slow, readable ML-KEM-768 (FIPS 203) for test vectors only.

NEVER used by the house: it is pure Python, so not constant time, and the
core's rule (domovoi/crypto_backend.py) is that no secret ever goes through
pure-Python crypto. It exists because pyca/cryptography (OpenSSL) can't
encapsulate with chosen randomness, and the shared vector file
(domovoi/tests/vectors/pq_hybrid.json) needs fixed-randomness answers that
the Rust, Kotlin and Swift sides can reproduce byte for byte.

It is checked against OpenSSL in domovoi/tests/test_pq_hybrid.py: the same
seed gives the same encapsulation key, and OpenSSL decapsulates this
module's ciphertexts to this module's shared secrets (implicit rejection
included).

Written from FIPS 203 (August 2024), algorithm numbers in the comments.
"""

from __future__ import annotations

import hashlib

N, Q, K = 256, 3329, 3
ETA1 = ETA2 = 2
DU, DV = 10, 4


def _bitrev7(i: int) -> int:
    return int(f"{i:07b}"[::-1], 2)


ZETAS = [pow(17, _bitrev7(i), Q) for i in range(128)]
GAMMAS = [pow(17, 2 * _bitrev7(i) + 1, Q) for i in range(128)]


def H(data: bytes) -> bytes:
    return hashlib.sha3_256(data).digest()


def G(data: bytes) -> tuple[bytes, bytes]:
    out = hashlib.sha3_512(data).digest()
    return out[:32], out[32:]


def J(data: bytes) -> bytes:
    return hashlib.shake_256(data).digest(32)


def PRF(eta: int, s: bytes, b: int) -> bytes:
    return hashlib.shake_256(s + bytes([b])).digest(64 * eta)


def byte_encode(f: list[int], d: int) -> bytes:  # Algorithm 5
    bits = 0
    nbits = 0
    out = bytearray()
    for a in f:
        bits |= (a % (1 << d) if d < 12 else a) << nbits
        nbits += d
        while nbits >= 8:
            out.append(bits & 0xFF)
            bits >>= 8
            nbits -= 8
    return bytes(out)


def byte_decode(data: bytes, d: int) -> list[int]:  # Algorithm 6
    m = (1 << d) if d < 12 else Q
    value = int.from_bytes(data, "little")
    mask = (1 << d) - 1
    return [((value >> (d * i)) & mask) % m for i in range(N)]


def compress(x: int, d: int) -> int:
    return ((x << d) + Q // 2) // Q % (1 << d)


def decompress(y: int, d: int) -> int:
    return (y * Q + (1 << (d - 1))) >> d


def sample_ntt(seed: bytes) -> list[int]:  # Algorithm 7
    xof = hashlib.shake_128(seed).digest(840 * 3)
    a: list[int] = []
    pos = 0
    while len(a) < N:
        if pos + 3 > len(xof):  # practically never; read further
            xof = hashlib.shake_128(seed).digest(len(xof) * 2)
        c0, c1, c2 = xof[pos], xof[pos + 1], xof[pos + 2]
        pos += 3
        d1 = c0 + 256 * (c1 % 16)
        d2 = (c1 // 16) + 16 * c2
        if d1 < Q:
            a.append(d1)
        if d2 < Q and len(a) < N:
            a.append(d2)
    return a


def sample_cbd(data: bytes, eta: int) -> list[int]:  # Algorithm 8
    bits = int.from_bytes(data, "little")
    f = []
    for i in range(N):
        x = sum((bits >> (2 * i * eta + j)) & 1 for j in range(eta))
        y = sum((bits >> (2 * i * eta + eta + j)) & 1 for j in range(eta))
        f.append((x - y) % Q)
    return f


def ntt(f: list[int]) -> list[int]:  # Algorithm 9
    f = list(f)
    i = 1
    length = 128
    while length >= 2:
        for start in range(0, N, 2 * length):
            zeta = ZETAS[i]
            i += 1
            for j in range(start, start + length):
                t = zeta * f[j + length] % Q
                f[j + length] = (f[j] - t) % Q
                f[j] = (f[j] + t) % Q
        length //= 2
    return f


def intt(f: list[int]) -> list[int]:  # Algorithm 10
    f = list(f)
    i = 127
    length = 2
    while length <= 128:
        for start in range(0, N, 2 * length):
            zeta = ZETAS[i]
            i -= 1
            for j in range(start, start + length):
                t = f[j]
                f[j] = (t + f[j + length]) % Q
                f[j + length] = zeta * (f[j + length] - t) % Q
        length *= 2
    return [x * 3303 % Q for x in f]


def mul_ntt(f: list[int], g: list[int]) -> list[int]:  # Algorithms 11, 12
    h = [0] * N
    for i in range(128):
        a0, a1, b0, b1 = f[2 * i], f[2 * i + 1], g[2 * i], g[2 * i + 1]
        h[2 * i] = (a0 * b0 + a1 * b1 * GAMMAS[i]) % Q
        h[2 * i + 1] = (a0 * b1 + a1 * b0) % Q
    return h


def _add(f: list[int], g: list[int]) -> list[int]:
    return [(a + b) % Q for a, b in zip(f, g)]


def _matrix(rho: bytes) -> list[list[list[int]]]:
    return [[sample_ntt(rho + bytes([j, i])) for j in range(K)] for i in range(K)]


def pke_keygen(d: bytes) -> tuple[bytes, bytes]:  # Algorithm 13
    rho, sigma = G(d + bytes([K]))
    a = _matrix(rho)
    n = 0
    s, e = [], []
    for _ in range(K):
        s.append(sample_cbd(PRF(ETA1, sigma, n), ETA1))
        n += 1
    for _ in range(K):
        e.append(sample_cbd(PRF(ETA1, sigma, n), ETA1))
        n += 1
    s_hat = [ntt(x) for x in s]
    e_hat = [ntt(x) for x in e]
    t_hat = []
    for i in range(K):
        acc = [0] * N
        for j in range(K):
            acc = _add(acc, mul_ntt(a[i][j], s_hat[j]))
        t_hat.append(_add(acc, e_hat[i]))
    ek = b"".join(byte_encode(t, 12) for t in t_hat) + rho
    dk = b"".join(byte_encode(x, 12) for x in s_hat)
    return ek, dk


def pke_encrypt(ek: bytes, m: bytes, r: bytes) -> bytes:  # Algorithm 14
    t_hat = [byte_decode(ek[384 * i:384 * (i + 1)], 12) for i in range(K)]
    rho = ek[384 * K:]
    a = _matrix(rho)
    n = 0
    y, e1 = [], []
    for _ in range(K):
        y.append(sample_cbd(PRF(ETA1, r, n), ETA1))
        n += 1
    for _ in range(K):
        e1.append(sample_cbd(PRF(ETA2, r, n), ETA2))
        n += 1
    e2 = sample_cbd(PRF(ETA2, r, n), ETA2)
    y_hat = [ntt(x) for x in y]
    u = []
    for i in range(K):
        acc = [0] * N
        for j in range(K):
            acc = _add(acc, mul_ntt(a[j][i], y_hat[j]))  # A transposed
        u.append(_add(intt(acc), e1[i]))
    mu = [decompress(b, 1) for b in byte_decode(m, 1)]
    acc = [0] * N
    for i in range(K):
        acc = _add(acc, mul_ntt(t_hat[i], y_hat[i]))
    v = _add(_add(intt(acc), e2), mu)
    c1 = b"".join(byte_encode([compress(x, DU) for x in p], DU) for p in u)
    c2 = byte_encode([compress(x, DV) for x in v], DV)
    return c1 + c2


def pke_decrypt(dk: bytes, c: bytes) -> bytes:  # Algorithm 15
    c1, c2 = c[:32 * DU * K], c[32 * DU * K:]
    u = [[decompress(x, DU) for x in byte_decode(c1[32 * DU * i:32 * DU * (i + 1)], DU)] for i in range(K)]
    v = [decompress(x, DV) for x in byte_decode(c2, DV)]
    s_hat = [byte_decode(dk[384 * i:384 * (i + 1)], 12) for i in range(K)]
    acc = [0] * N
    for i in range(K):
        acc = _add(acc, mul_ntt(s_hat[i], ntt(u[i])))
    w = [(a - b) % Q for a, b in zip(v, intt(acc))]
    return byte_encode([compress(x, 1) for x in w], 1)


def keygen(d: bytes, z: bytes) -> tuple[bytes, bytes]:  # Algorithm 16
    ek, dk_pke = pke_keygen(d)
    return ek, dk_pke + ek + H(ek) + z


def ek_valid(ek: bytes) -> bool:
    """FIPS 203 7.2: the type check and the modulus check."""
    if len(ek) != 384 * K + 32:
        return False
    for i in range(K):
        chunk = ek[384 * i:384 * (i + 1)]
        if byte_encode(byte_decode(chunk, 12), 12) != chunk:
            return False
    return True


def encaps(ek: bytes, m: bytes) -> tuple[bytes, bytes]:  # Algorithm 17
    shared, r = G(m + H(ek))
    return shared, pke_encrypt(ek, m, r)


def decaps(dk: bytes, c: bytes) -> bytes:  # Algorithm 18
    dk_pke = dk[:384 * K]
    ek = dk[384 * K:768 * K + 32]
    h = dk[768 * K + 32:768 * K + 64]
    z = dk[768 * K + 64:]
    m2 = pke_decrypt(dk_pke, c)
    shared, r2 = G(m2 + h)
    rejected = J(z + c)
    return shared if pke_encrypt(ek, m2, r2) == c else rejected
