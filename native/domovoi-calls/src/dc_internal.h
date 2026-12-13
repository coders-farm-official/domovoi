/*
 * The library's insides, shared by its files. Not installed.
 * Domovoi's own code: MIT (the repository's LICENSE).
 */
#ifndef DC_INTERNAL_H
#define DC_INTERNAL_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "domovoi_calls.h"

#define DC_VERSION_TEXT "1.0.1"

/* ── crypto (dc_crypto.c) ─────────────────────────────────────────────── */

/* libsodium's sodium_init, once. 0 when ready. */
int dc_sodium_ready(void);

/* secret-stream's namespaces: BLAKE2b-256 over BLAKE2b-256("hyperswarm/
 * secret-stream") || i, for i = 0 (initiator), 1 (responder), 2 (send). */
void dc_ns(int i, uint8_t out[32]);

/* HKDF-SHA256 (RFC 5869), 32 bytes out. */
void dc_hkdf_sha256(const uint8_t *salt, size_t salt_len, const uint8_t *ikm, size_t ikm_len, const char *info,
                    uint8_t out[32]);

/* HMAC-SHA256 with a key of any length. */
void dc_hmac_sha256(const uint8_t *key, size_t key_len, const uint8_t *a, size_t a_len, const uint8_t *b,
                    size_t b_len, uint8_t out[32]);

/* probe.js: 42 bytes. */
#define DC_PROBE_SIZE 42
#define DC_PROBE_PROBE 0
#define DC_PROBE_ANSWER 1
#define DC_PROBE_SELECT 2
void dc_probe_encode(const uint8_t key[64], int direction, const uint8_t attempt[16], uint32_t seq,
                     uint8_t out[DC_PROBE_SIZE]);
bool dc_probe_looks(const uint8_t *buf, size_t len);
/* direction (0..2) and seq when the MAC checks out, else -1. */
int dc_probe_verify(const uint8_t key[64], const uint8_t *buf, size_t len, uint8_t attempt_out[16],
                    uint32_t *seq_out);
/* HMAC-SHA256(key, 'I' or 'R' || hash). */
void dc_stream_auth(const uint8_t key[64], bool initiator, const uint8_t *hash, size_t hash_len, uint8_t out[32]);

/* Noise XX, Ed25519, ChaChaPoly, BLAKE2b: the INITIATOR's side of
 * noise-handshake 4.2.1 with noise-curve-ed, empty prologue and payloads,
 * as secret-stream runs it. */
typedef struct {
  uint8_t h[64];
  uint8_t ck[64];
  uint8_t k[32];
  bool has_k;
  uint64_t n;
  uint8_t s_pk[32], s_sk[64];
  uint8_t e_pk[32], e_sk[64];
  uint8_t re[32], rs[32];
  int step; /* 0: send msg 1; 1: recv msg 2; 2: send msg 3; 3: done */
  /* the result */
  uint8_t tx[32], rx[32];
} dc_noise;

void dc_noise_init(dc_noise *st, const uint8_t s_pk[32], const uint8_t s_sk[64]);
/* Message 1 (32 bytes) into out; its length. */
int dc_noise_write1(dc_noise *st, uint8_t *out, size_t cap);
/* Message 2: 0, or -1 when it doesn't check out. */
int dc_noise_read2(dc_noise *st, const uint8_t *msg, size_t len);
/* Message 3 (64 bytes) into out, then the split: its length, or -1. */
int dc_noise_write3(dc_noise *st, uint8_t *out, size_t cap);
void dc_noise_wipe(dc_noise *st);

/* ── the codec (dc_opus.c) ────────────────────────────────────────────── */

const char *dc_opus_version_string(void);

/* ── the call (dc_call.c), driven by the link's thread ────────────────── */

struct dc_call;
/* A message for the call, on the link's thread. */
void dc_call_on_message(struct dc_call *call, const uint8_t *msg, size_t len);
/* Every 500 ms and every 2 s, on the link's thread. */
void dc_call_on_housekeeping(struct dc_call *call);
void dc_call_on_report_timer(struct dc_call *call);
/* The link ended under the call (on the link's thread). */
void dc_call_on_link_closed(struct dc_call *call);

/* ── the link (dc_link.c), for the call ───────────────────────────────── */

/* Queues one call message (kind, ts, body) for the link's thread, which
 * gives it the next seq as it sends it. 0, or a DC_ERR. */
int dc_link_queue_call(struct dc_link *link, int kind, uint32_t ts, const uint8_t *body, size_t len);
/* The link's monotonic clock, ms. */
double dc_now_ms(void);
int dc_link_attach_call(struct dc_link *link, struct dc_call *call);
void dc_link_detach_call(struct dc_link *link, struct dc_call *call);

/* A STUN server's resolved address must be public (dc_link.c). IPv4 or
 * IPv6 sockaddr; false for anything else. */
struct sockaddr;
bool dc_stun_address_public(const struct sockaddr *a);

/* nativeLinkSend's range check (R8-CALLSNATIVE-5): len >= 1 bytes from off
 * lie inside an array of arr_len bytes. off and len are each checked against
 * the length, never summed, so no int overflows (off + len wrapped negative
 * for large values and passed the old test). */
static inline bool dc_region_ok(int32_t arr_len, int32_t off, int32_t len) {
  return arr_len >= 0 && off >= 0 && len >= 1 && off <= arr_len && len <= arr_len - off;
}

#endif
