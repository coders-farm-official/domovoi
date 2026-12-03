/*
 * domovoi_tor_pq.h: away chat's hybrid handshake in native/domovoi-tor
 * (DAC2, Domovoi 1.6.0): ML-KEM-768 (FIPS 203) and the hybrid combiner.
 * src/pq.rs is the implementation and says what each call does; the
 * design is design note PQ-HYBRID.md (sections 2.2 and 6.2). A header of
 * its own beside domovoi_tor.h, in the same module (DomovoiTorFFI).
 * Results: DTOR_OK (0) or a negative code: DTOR_ERR_FAILED (-1) and
 * DTOR_ERR_PANIC (-6) from domovoi_tor.h, or the two below.
 */
#ifndef DOMOVOI_TOR_PQ_H
#define DOMOVOI_TOR_PQ_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/*
 * Away chat's hybrid handshake (DAC2, 1.6.0): ML-KEM-768 (FIPS 203) and the
 * hybrid combiner (src/pq.rs). The phone is the caller: dtor_pq_keygen per
 * connection, ek into Noise message 1, dtor_pq_decapsulate on message 2's
 * ct, then dtor_pq_combine in place of Noise's Split(). The ML-KEM private
 * key never leaves the library: the app holds only an opaque handle.
 * These calls are quick and never block on the network.
 */
#define DTOR_PQ_EK_LEN 1184
#define DTOR_PQ_CT_LEN 1088
#define DTOR_PQ_SS_LEN 32
#define DTOR_PQ_KEY_LEN 32
/* The handle is unknown: never issued, already used, or freed. */
#define DTOR_ERR_PQ_HANDLE (-8)
/* A wrong length or null buffer, an ek that fails FIPS 203's check, or an unknown label. */
#define DTOR_ERR_PQ_INVALID (-9)

/*
 * A fresh key pair for one connection: ek (DTOR_PQ_EK_LEN bytes) into
 * ek_out, the private key's handle (> 0) into *handle_out. Returns DTOR_OK,
 * DTOR_ERR_PQ_INVALID or DTOR_ERR_FAILED (no randomness, or too many
 * handles left unused: free them).
 */
int32_t dtor_pq_keygen(uint8_t *ek_out, size_t ek_len, uint64_t *handle_out);

/*
 * Decapsulate ct (DTOR_PQ_CT_LEN bytes) with the handle's key; the 32-byte
 * secret into ss_out (ss_len 32). The handle is used up whatever the
 * result. Returns DTOR_OK, DTOR_ERR_PQ_HANDLE or DTOR_ERR_PQ_INVALID. Zero
 * ss_out once the keys are derived.
 */
int32_t dtor_pq_decapsulate(uint64_t handle, const uint8_t *ct, size_t ct_len, uint8_t *ss_out, size_t ss_len);

/* Drop a handle that won't be used (a connection that ended early). Harmless for an unknown one. */
void dtor_pq_free(uint64_t handle);

/* DTOR_OK if ek passes FIPS 203's encapsulation-key check, else DTOR_ERR_PQ_INVALID. */
int32_t dtor_pq_validate_ek(const uint8_t *ek, size_t ek_len);

/*
 * The answerer's side, for tests and a loopback house only (a phone never
 * answers): checks ek first, then encapsulates. randomness is 32 bytes, or
 * NULL for fresh randomness. ct_out (DTOR_PQ_CT_LEN), ss_out (32).
 */
int32_t dtor_pq_encapsulate(const uint8_t *ek, size_t ek_len, const uint8_t *randomness,
                            uint8_t *ct_out, size_t ct_len, uint8_t *ss_out, size_t ss_len);

/*
 * The hybrid combiner (design note PQ-HYBRID.md 2.2): from the KEM secret,
 * Noise's final chaining key ck and handshake hash h (32 bytes each), the
 * link label ("away" for away chat; "fh-session", "fh-pairing"), ek and ct,
 * writes k_i2r (caller to answerer), k_r2i and h_pq (32 bytes each).
 */
int32_t dtor_pq_combine(const uint8_t *ss_kem, const uint8_t *ck, const uint8_t *h, const char *label,
                        const uint8_t *ek, size_t ek_len, const uint8_t *ct, size_t ct_len,
                        uint8_t *k_i2r_out, uint8_t *k_r2i_out, uint8_t *h_pq_out);

#ifdef __cplusplus
}
#endif

#endif /* DOMOVOI_TOR_PQ_H */
