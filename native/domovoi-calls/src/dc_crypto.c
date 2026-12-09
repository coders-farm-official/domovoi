/*
 * The link's cryptography, byte for byte the house helper's:
 *
 *   - secret-stream's Noise XX (noise-handshake 4.2.1 + noise-curve-ed
 *     2.1.0): "Noise_XX_Ed25519_ChaChaPoly_BLAKE2b", HKDF over
 *     HMAC-BLAKE2b (64-byte hash, 128-byte block), ChaCha20-Poly1305 IETF
 *     with the counter as a 32-bit little-endian number at nonce byte 4, DH
 *     as Ed25519 scalar multiplication with the seed's clamped SHA-512;
 *   - pq.js's psk mixing (HKDF-SHA256) and probe.js's MACs (HMAC-SHA256);
 *   - secret-stream's namespaces (hypercore-crypto's namespace()).
 *
 * Domovoi's own code: MIT (the repository's LICENSE).
 */
#include <string.h>

#include <sodium.h>

#include "dc_internal.h"

static const char PROTOCOL[] = "Noise_XX_Ed25519_ChaChaPoly_BLAKE2b";

int dc_sodium_ready(void) {
  /* sodium_init is itself safe to call from several threads at once, and
   * again (it answers 1 once done). */
  return sodium_init() < 0 ? -1 : 0;
}

void dc_ns(int i, uint8_t out[32]) {
  uint8_t ns[33];
  static const char name[] = "hyperswarm/secret-stream";
  crypto_generichash(ns, 32, (const uint8_t *) name, sizeof(name) - 1, NULL, 0);
  ns[32] = (uint8_t) i;
  crypto_generichash(out, 32, ns, sizeof(ns), NULL, 0);
}

void dc_hmac_sha256(const uint8_t *key, size_t key_len, const uint8_t *a, size_t a_len, const uint8_t *b,
                    size_t b_len, uint8_t out[32]) {
  crypto_auth_hmacsha256_state st;
  crypto_auth_hmacsha256_init(&st, key, key_len);
  if (a_len) crypto_auth_hmacsha256_update(&st, a, a_len);
  if (b_len) crypto_auth_hmacsha256_update(&st, b, b_len);
  crypto_auth_hmacsha256_final(&st, out);
  sodium_memzero(&st, sizeof(st));
}

void dc_hkdf_sha256(const uint8_t *salt, size_t salt_len, const uint8_t *ikm, size_t ikm_len, const char *info,
                    uint8_t out[32]) {
  uint8_t prk[32];
  uint8_t one = 1;
  dc_hmac_sha256(salt, salt_len, ikm, ikm_len, NULL, 0, prk);
  /* T(1) = HMAC(prk, info || 0x01): 32 bytes is one block. */
  crypto_auth_hmacsha256_state st;
  crypto_auth_hmacsha256_init(&st, prk, sizeof(prk));
  crypto_auth_hmacsha256_update(&st, (const uint8_t *) info, strlen(info));
  crypto_auth_hmacsha256_update(&st, &one, 1);
  crypto_auth_hmacsha256_final(&st, out);
  sodium_memzero(&st, sizeof(st));
  sodium_memzero(prk, sizeof(prk));
}

/* ── probe.js ─────────────────────────────────────────────────────────── */

static void probe_head(int direction, const uint8_t attempt[16], uint32_t seq, uint8_t head[26]) {
  memcpy(head, "DFHP", 4);
  head[4] = 1;
  head[5] = (uint8_t) direction;
  memcpy(head + 6, attempt, 16);
  head[22] = (uint8_t) (seq >> 24);
  head[23] = (uint8_t) (seq >> 16);
  head[24] = (uint8_t) (seq >> 8);
  head[25] = (uint8_t) seq;
}

void dc_probe_encode(const uint8_t key[64], int direction, const uint8_t attempt[16], uint32_t seq,
                     uint8_t out[DC_PROBE_SIZE]) {
  uint8_t mac[32];
  probe_head(direction, attempt, seq, out);
  dc_hmac_sha256(key, 64, out, 26, NULL, 0, mac);
  memcpy(out + 26, mac, 16);
}

bool dc_probe_looks(const uint8_t *buf, size_t len) {
  return len == DC_PROBE_SIZE && buf[0] == 0x44 && buf[1] == 0x46 && buf[2] == 0x48 && buf[3] == 0x50;
}

int dc_probe_verify(const uint8_t key[64], const uint8_t *buf, size_t len, uint8_t attempt_out[16],
                    uint32_t *seq_out) {
  uint8_t mac[32];
  if (!dc_probe_looks(buf, len) || buf[4] != 1 || buf[5] > 2) return -1;
  dc_hmac_sha256(key, 64, buf, 26, NULL, 0, mac);
  if (sodium_memcmp(mac, buf + 26, 16) != 0) return -1;
  memcpy(attempt_out, buf + 6, 16);
  *seq_out = ((uint32_t) buf[22] << 24) | ((uint32_t) buf[23] << 16) | ((uint32_t) buf[24] << 8) | buf[25];
  return buf[5];
}

void dc_stream_auth(const uint8_t key[64], bool initiator, const uint8_t *hash, size_t hash_len, uint8_t out[32]) {
  uint8_t who = initiator ? 'I' : 'R';
  dc_hmac_sha256(key, 64, &who, 1, hash, hash_len, out);
}

/* ── Noise XX (noise-handshake, noise-curve-ed) ───────────────────────── */

/* digest = BLAKE2b-512(digest || data) */
static void mix_hash(dc_noise *st, const uint8_t *data, size_t len) {
  crypto_generichash_state g;
  crypto_generichash_init(&g, NULL, 0, 64);
  crypto_generichash_update(&g, st->h, 64);
  if (len) crypto_generichash_update(&g, data, len);
  crypto_generichash_final(&g, st->h, 64);
}

/* noise-handshake's hmac.js: HMAC over BLAKE2b-512, 128-byte block; the
 * message is the concatenation of the parts. */
static void hmac_b2b(const uint8_t *key, size_t key_len, const uint8_t *const *parts, const size_t *lens, int n,
                     uint8_t out[64]) {
  uint8_t k[128], ipad[128], opad[128], inner[64];
  memset(k, 0, sizeof(k));
  if (key_len > 128) crypto_generichash(k, 64, key, key_len, NULL, 0);
  else memcpy(k, key, key_len);
  for (int i = 0; i < 128; i++) {
    ipad[i] = 0x36 ^ k[i];
    opad[i] = 0x5c ^ k[i];
  }
  crypto_generichash_state g;
  crypto_generichash_init(&g, NULL, 0, 64);
  crypto_generichash_update(&g, ipad, sizeof(ipad));
  for (int i = 0; i < n; i++)
    if (lens[i]) crypto_generichash_update(&g, parts[i], lens[i]);
  crypto_generichash_final(&g, inner, 64);
  crypto_generichash_init(&g, NULL, 0, 64);
  crypto_generichash_update(&g, opad, sizeof(opad));
  crypto_generichash_update(&g, inner, 64);
  crypto_generichash_final(&g, out, 64);
  sodium_memzero(k, sizeof(k));
  sodium_memzero(ipad, sizeof(ipad));
  sodium_memzero(opad, sizeof(opad));
  sodium_memzero(inner, sizeof(inner));
}

/* hkdf.js with info '' and two outputs (128 bytes): out1, out2. */
static void hkdf2(const uint8_t ck[64], const uint8_t *ikm, size_t ikm_len, uint8_t out1[64], uint8_t out2[64]) {
  uint8_t prk[64];
  const uint8_t *p1[] = {ikm};
  size_t l1[] = {ikm_len};
  hmac_b2b(ck, 64, p1, l1, 1, prk);
  uint8_t one = 1, two = 2;
  const uint8_t *p2[] = {&one};
  size_t l2[] = {1};
  hmac_b2b(prk, 64, p2, l2, 1, out1);
  const uint8_t *p3[] = {out1, &two};
  size_t l3[] = {64, 1};
  hmac_b2b(prk, 64, p3, l3, 2, out2);
  sodium_memzero(prk, sizeof(prk));
}

static int dh(const uint8_t remote_pk[32], const uint8_t local_sk[64], uint8_t out[32]) {
  uint8_t sk[64];
  crypto_hash_sha512(sk, local_sk, 32);
  sk[0] &= 248;
  sk[31] &= 127;
  sk[31] |= 64;
  int r = crypto_scalarmult_ed25519_noclamp(out, sk, remote_pk);
  sodium_memzero(sk, sizeof(sk));
  return r;
}

static int mix_key(dc_noise *st, const uint8_t remote_pk[32], const uint8_t local_sk[64]) {
  uint8_t shared[32], t1[64], t2[64];
  if (dh(remote_pk, local_sk, shared) != 0) return -1;
  hkdf2(st->ck, shared, 32, t1, t2);
  memcpy(st->ck, t1, 64);
  memcpy(st->k, t2, 32);
  st->has_k = true;
  st->n = 0;
  sodium_memzero(shared, sizeof(shared));
  sodium_memzero(t1, sizeof(t1));
  sodium_memzero(t2, sizeof(t2));
  return 0;
}

static void nonce_of(uint64_t n, uint8_t nonce[12]) {
  memset(nonce, 0, 12);
  nonce[4] = (uint8_t) n;
  nonce[5] = (uint8_t) (n >> 8);
  nonce[6] = (uint8_t) (n >> 16);
  nonce[7] = (uint8_t) (n >> 24);
}

/* encryptAndHash: out holds len (+16 with a key); its length. */
static size_t encrypt_and_hash(dc_noise *st, const uint8_t *plain, size_t len, uint8_t *out) {
  size_t olen = len;
  if (st->has_k) {
    uint8_t nonce[12];
    unsigned long long c = 0;
    nonce_of(st->n, nonce);
    crypto_aead_chacha20poly1305_ietf_encrypt(out, &c, plain, len, st->h, 64, NULL, nonce, st->k);
    st->n++;
    olen = (size_t) c;
  } else if (len) {
    memcpy(out, plain, len);
  }
  mix_hash(st, out, olen);
  return olen;
}

/* decryptAndHash: -1 when it doesn't open; else the plaintext's length. */
static long decrypt_and_hash(dc_noise *st, const uint8_t *cipher, size_t len, uint8_t *out) {
  long plen = (long) len;
  if (st->has_k) {
    uint8_t nonce[12];
    unsigned long long p = 0;
    if (len < 16) return -1;
    nonce_of(st->n, nonce);
    if (crypto_aead_chacha20poly1305_ietf_decrypt(out, &p, NULL, cipher, len, st->h, 64, nonce, st->k) != 0) return -1;
    st->n++;
    plen = (long) p;
  } else if (len) {
    memcpy(out, cipher, len);
  }
  mix_hash(st, cipher, len);
  return plen;
}

void dc_noise_init(dc_noise *st, const uint8_t s_pk[32], const uint8_t s_sk[64]) {
  memset(st, 0, sizeof(*st));
  memcpy(st->h, PROTOCOL, sizeof(PROTOCOL) - 1); /* <= 64: set, zero padded */
  memcpy(st->ck, st->h, 64);
  mix_hash(st, NULL, 0); /* the empty prologue */
  memcpy(st->s_pk, s_pk, 32);
  memcpy(st->s_sk, s_sk, 64);
}

int dc_noise_write1(dc_noise *st, uint8_t *out, size_t cap) {
  if (st->step != 0 || cap < 32) return -1;
  crypto_sign_keypair(st->e_pk, st->e_sk);
  mix_hash(st, st->e_pk, 32); /* e */
  memcpy(out, st->e_pk, 32);
  encrypt_and_hash(st, NULL, 0, out + 32); /* the empty payload, no key yet */
  st->step = 1;
  return 32;
}

int dc_noise_read2(dc_noise *st, const uint8_t *msg, size_t len) {
  uint8_t plain[1024];
  if (st->step != 1 || len < 32 + 48 + 16 || len > 32 + 48 + sizeof(plain)) return -1;
  memcpy(st->re, msg, 32); /* e */
  mix_hash(st, st->re, 32);
  if (mix_key(st, st->re, st->e_sk) != 0) return -1; /* ee */
  if (decrypt_and_hash(st, msg + 32, 48, st->rs) != 32) return -1; /* s */
  if (mix_key(st, st->rs, st->e_sk) != 0) return -1; /* es: the initiator's e, their s */
  if (decrypt_and_hash(st, msg + 80, len - 80, plain) < 0) return -1; /* the payload */
  st->step = 2;
  return 0;
}

int dc_noise_write3(dc_noise *st, uint8_t *out, size_t cap) {
  if (st->step != 2 || cap < 64) return -1;
  size_t n = encrypt_and_hash(st, st->s_pk, 32, out); /* s */
  if (mix_key(st, st->re, st->s_sk) != 0) return -1;  /* se: the initiator's s, their e */
  n += encrypt_and_hash(st, NULL, 0, out + n);         /* the empty payload */
  /* split: k1, k2 = HKDF(ck, ''); the initiator's tx is k1 */
  uint8_t t1[64], t2[64];
  hkdf2(st->ck, NULL, 0, t1, t2);
  memcpy(st->tx, t1, 32);
  memcpy(st->rx, t2, 32);
  sodium_memzero(t1, sizeof(t1));
  sodium_memzero(t2, sizeof(t2));
  st->step = 3;
  return (int) n;
}

void dc_noise_wipe(dc_noise *st) {
  sodium_memzero(st, sizeof(*st));
}
