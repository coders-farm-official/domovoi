/*
 * domovoi_calls.h: calls from away, the phone's side of the direct link.
 *
 * One C library for both phone apps (Android through its JNI shim, the
 * iPhone through the module DomovoiCallsFFI). It is the house helper's
 * domovoi/fh_direct (link.js, pq.js, probe.js, call.js, opus.js) for a
 * phone, wire for wire:
 *
 *   - the hole punch: TRANSPORT.md's probes (42 bytes, HMAC over the two
 *     token halves), the phone always the attempt's initiator;
 *   - a UDX stream (libudx, the house's udx-native's C core) on the pair
 *     that answered;
 *   - Noise XX over Ed25519 (secret-stream's, @hyperswarm/secret-stream
 *     6.9.2), the house's key checked, the call's psk mixed into the keys
 *     and the handshake hash (pq.js), secretstream on the ordered stream and
 *     its first frame's HMAC (probe.streamAuth);
 *   - secret-stream's unordered messages (secretbox, keys from the hash)
 *     carrying call.js's 10-byte call header and Opus 1.5.2 (16 kHz mono,
 *     VOIP, 20 ms, 24 kbit/s, in-band FEC and DTX on).
 *
 * Three layers; an app uses the link and either the call or its own engine
 * with the codec:
 *
 *   dc_link_*   the direct link: probes, stream, handshake, messages.
 *   dc_call_*   call.js's CallSession on a connected link: 20 ms PCM in,
 *               20 ms PCM out (jitter buffer, FEC, concealment, keepalives,
 *               reports, BYE, link lost, damaged), as the house runs it.
 *   dc_opus_*   the codec alone, the house's settings.
 *
 * Threads: every function may be called from any thread. A link runs its
 * own thread (its network loop); nothing blocks it but the calls that say
 * they wait. No global state but libsodium's one-time init. A handle is
 * freed exactly once, after which it must not be used.
 *
 * Domovoi's own code: MIT (the repository's LICENSE). The libraries built
 * into it: libsodium (ISC), libopus (BSD-3-Clause), libuv (MIT), libudx
 * (Apache-2.0); THIRD-PARTY-LICENSES.txt beside the binaries.
 */
#ifndef DOMOVOI_CALLS_H
#define DOMOVOI_CALLS_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#if defined(_WIN32)
#define DC_API
#else
#define DC_API __attribute__((visibility("default")))
#endif

/* This header's API; dc_api_version() answers it, so an app can check the
 * library it loaded is the one it was written against. */
#define DC_API_VERSION 1

/* ── Results ──────────────────────────────────────────────────────────── */

#define DC_OK 0
#define DC_ERR_INVALID (-1) /* an argument is wrong (size, NULL, range) */
#define DC_ERR_STATE (-2)   /* not in this state (connect twice, send unconnected) */
#define DC_ERR_NOMEM (-3)
#define DC_ERR_SYSTEM (-4)  /* the system refused (socket, bind, thread) */
#define DC_ERR_TIMEOUT (-5) /* nothing within the time given */
#define DC_ERR_CLOSED (-6)  /* the link or call has ended */
#define DC_ERR_CODEC (-7)   /* Opus refused this packet or frame */

/* ── Sizes ────────────────────────────────────────────────────────────── */

#define DC_KEY_BYTES 32         /* public key, token half, pq_half, psk */
#define DC_SECRET_KEY_BYTES 64  /* libsodium's Ed25519 secret key */
#define DC_ATTEMPT_ID_BYTES 16  /* the call id's first 16 bytes */
#define DC_CALL_ID_BYTES 32
#define DC_FRAME_SAMPLES 320    /* 20 ms at 16 kHz, mono int16 */
#define DC_SAMPLE_RATE 16000
#define DC_OPUS_MAX 400         /* call.js BODY_MAX: an Opus packet's cap */
#define DC_MESSAGE_MAX 1024     /* one unordered message (a call message is <= 410) */
#define DC_MAX_CANDIDATES 16

DC_API int dc_api_version(void);
/* "domovoi-calls <version> (libopus 1.5.2, libsodium 1.0.21, libudx <commit>)" */
DC_API const char *dc_version(void);

/* ── Keys ─────────────────────────────────────────────────────────────── */

/* A fresh key pair for one call's link (secret-stream's: Ed25519,
 * libsodium's crypto_sign_keypair). `pub` goes to call.media as "pub";
 * keep `secret` for dc_link_connect, then wipe it. */
DC_API int dc_keypair(uint8_t pub[DC_KEY_BYTES], uint8_t secret[DC_SECRET_KEY_BYTES]);

/* `len` random bytes (token_half, pq_half): libsodium's randombytes. */
DC_API int dc_random(uint8_t *out, size_t len);

/* The call's psk (API_REFERENCE "The direct link"): HKDF-SHA256(salt = the
 * call id's 32 bytes, ikm = pq_half_phone || pq_half_house,
 * info = "domovoi-call-direct-pq-v1"), 32 bytes. The apps already have it;
 * this is the same, for convenience and tests. */
DC_API int dc_call_psk(const uint8_t call_id[DC_CALL_ID_BYTES], const uint8_t pq_half_phone[DC_KEY_BYTES],
                       const uint8_t pq_half_house[DC_KEY_BYTES], uint8_t psk[DC_KEY_BYTES]);

/* ── The link ─────────────────────────────────────────────────────────── */

typedef struct dc_link dc_link;

typedef struct {
  /* The local UDP port: 0 for any (the usual). */
  uint16_t port;
  /* Also open the IPv6 side, on the same port. When it can't be opened the
   * link carries on with IPv4 alone. */
  int ipv6;
  /* Tests only: allow 127.0.0.1 and ::1 as the house's candidates (as the
   * helper's loopbackOk). Never in an app. */
  int allow_loopback;
} dc_link_config;

/* Opens the link's UDP socket(s) and starts its thread. NULL on failure,
 * with the reason in *error (when error isn't NULL). */
DC_API dc_link *dc_link_new(const dc_link_config *config, int *error);

/* The local port (for this phone's candidates in call.media). */
DC_API int dc_link_port(dc_link *link);

/* Address families and candidate kinds, as call.media spells them. */
/* (dc_address and the kinds are below.) */
#define DC_FAMILY_IPV4 4
#define DC_FAMILY_IPV6 6

#define DC_KIND_LAN 0
#define DC_KIND_IPV6 1
#define DC_KIND_UPNP 2
#define DC_KIND_FORWARD 3
#define DC_KIND_STUN 4
#define DC_KIND_CACHED 5
#define DC_KIND_GUESS 6
#define DC_KIND_REFLEXIVE 7 /* only in dc_link_info: an address the house's probes came from */

typedef struct {
  int family;          /* DC_FAMILY_IPV4 or DC_FAMILY_IPV6 */
  char address[46];    /* text, as in call.media (no scope id) */
  uint16_t port;
} dc_address;

/* One STUN Binding lookup (RFC 5389) through the link's own socket, so the
 * answer is this phone's mapping for the port the call uses: a "stun"
 * candidate. `host` is an IPv4 address or a name (resolved here, IPv4).
 * Sent again at 0.5, 1.5 and 3.5 s, one transaction id; waits up to
 * `timeout_ms` (the helper's quick lookup is 2500). Blocks the calling
 * thread. DC_OK with *mapped filled, DC_ERR_TIMEOUT, or DC_ERR_INVALID for a
 * name that doesn't resolve.
 *
 * When to use it: the phone's candidates go out in call.media, BEFORE the
 * house's answer brings its STUN list. So either use servers already known
 * (the "stun" list of an earlier call.media answer from the same house,
 * kept with it, and only when that answer said "outside_lookups": true),
 * or none: skip it and rely on the step. In a punch the phone probes the
 * house's candidates first, and the house answers each probe whose MAC
 * checks out at the address it came from (the phone's NAT mapping, a
 * "reflexive" pair), so a phone behind NAT connects without a "stun"
 * candidate whenever its probes reach the house. A "stun" candidate only
 * adds a way in when the house's probes must open the path first. Never
 * call it when the house said "outside_lookups": false. */
DC_API int dc_link_stun(dc_link *link, const char *host, uint16_t port, int timeout_ms, dc_address *mapped);

/* This phone's own addresses, each with the link's port: every interface
 * address that isn't loopback, link-local, multicast or unspecified (IPv6
 * only when the link has its IPv6 side). For call.media's candidates
 * ("lan" for IPv4, "ipv6" for IPv6), which the app then filters with its
 * usable-candidate rule (only globally routable ones leave the phone).
 * Returns how many were written, at most `cap`. */
DC_API int dc_link_local_addresses(dc_link *link, dc_address *out, int cap);

typedef struct {
  int family;
  int kind;            /* DC_KIND_* */
  const char *address; /* text: an IPv4 or IPv6 address */
  uint16_t port;
} dc_candidate;

#define DC_STEP_DIAL 1  /* call.media's "step": "dial" */
#define DC_STEP_PUNCH 2 /* "punch" */

typedef struct {
  uint8_t attempt_id[DC_ATTEMPT_ID_BYTES];  /* the call id's first 16 bytes */
  uint8_t public_key[DC_KEY_BYTES];         /* this phone's (dc_keypair): call.media "pub" */
  uint8_t secret_key[DC_SECRET_KEY_BYTES];
  uint8_t local_token[DC_KEY_BYTES];        /* this phone's token_half */
  uint8_t remote_token[DC_KEY_BYTES];       /* the house's token_half (the answer) */
  uint8_t remote_key[DC_KEY_BYTES];         /* the house's "pub" (the answer) */
  const uint8_t *psk;                       /* 32 bytes (dc_call_psk), or NULL for none */
  const dc_candidate *candidates;           /* the house's (the answer's "candidates") */
  size_t candidate_count;                   /* at most DC_MAX_CANDIDATES are used */
  int step;                                 /* DC_STEP_* (the answer's "step") */
  int go_delay_ms;                          /* the answer's "go_delay_ms" */
} dc_link_params;

/* Starts the step: after go_delay_ms, probes the house's candidates (every
 * 50 ms, for up to 10 s), takes the best pair that answers, opens the
 * stream on it and runs the handshake (10 s). Returns at once; follow it
 * with dc_link_wait / dc_link_info. Once per link. The secret key is
 * copied and wiped when the handshake is done. */
DC_API int dc_link_connect(dc_link *link, const dc_link_params *params);

#define DC_LINK_IDLE 0      /* opened, not connecting */
#define DC_LINK_PROBING 1   /* the step's probes */
#define DC_LINK_HANDSHAKE 2 /* the stream and its handshake */
#define DC_LINK_CONNECTED 3 /* both sides proved the attempt: messages flow */
#define DC_LINK_FAILED 4    /* never connected; dc_link_info's reason says why */
#define DC_LINK_CLOSED 5    /* was connected (or closed by the app), and has ended */

/* Why a link failed or ended. For call.result: DC_REASON_NO_PACKETS is
 * "no_direct_path", DC_REASON_UDP_BLOCKED "udp_blocked", DC_REASON_TIMEOUT
 * "timeout", DC_REASON_CANCELLED "cancelled", anything else "failed". */
#define DC_REASON_NONE 0
#define DC_REASON_NO_PACKETS 1  /* no probe answered in the window */
#define DC_REASON_UDP_BLOCKED 2 /* not one probe could be sent */
#define DC_REASON_TIMEOUT 3     /* a pair answered, the stream or handshake didn't finish */
#define DC_REASON_WRONG_KEY 4   /* not the house's key, the first frame's MAC was wrong, or the house refused
                                   ours (another psk or token: it closed the stream on them) */
#define DC_REASON_CANCELLED 5   /* dc_link_close before it connected */
#define DC_REASON_REMOTE 6      /* the house closed the stream */
#define DC_REASON_LOST 7        /* the stream timed out (nothing back), or 120 s without a frame */
#define DC_REASON_CLOSED 8      /* dc_link_close after it connected */
#define DC_REASON_FAILED 9      /* a protocol error */

/* call.result's words for a reason: "no_direct_path", "udp_blocked",
 * "timeout", "cancelled", "link_lost" or "failed" (AwayCallResult's
 * reasons); "" for DC_REASON_NONE. Never NULL. */
DC_API const char *dc_reason_text(int reason);

typedef struct {
  int state;            /* DC_LINK_* */
  int reason;           /* DC_REASON_* */
  int step;             /* the step run (DC_STEP_*) */
  dc_address pair;      /* the house's address the link uses (when connected) */
  int pair_kind;        /* DC_KIND_* of that address */
  int pq;               /* 1 when the psk was mixed into the keys ("future_proof" needs this) */
  uint32_t rtt_ms;      /* the stream's smoothed round trip */
  uint32_t probes_sent;
  uint64_t messages_in;
  uint64_t messages_out;
} dc_link_info;

/* A snapshot; returns the state. */
DC_API int dc_link_info_get(dc_link *link, dc_link_info *info);

/* call.result's "step" for a connected link: "punch" after a punch, else
 * "ipv6" when the pair is IPv6, else "dial". NULL when not connected. */
DC_API const char *dc_link_result_step(dc_link *link);

/* Blocks until the state is no longer `state`, or timeout_ms passes (-1:
 * no limit). Returns the state then. */
DC_API int dc_link_wait(dc_link *link, int state, int timeout_ms);

/* One of secret-stream's unordered messages (no retransmission), 1 to
 * DC_MESSAGE_MAX bytes: a call message in call.js's framing, when the app
 * runs its own call engine. DC_ERR_STATE before it is connected,
 * DC_ERR_CLOSED after. Not while a dc_call is open on the link (the call
 * sends its own). */
DC_API int dc_link_send(dc_link *link, const uint8_t *message, size_t len);

/* The next unordered message from the house (decrypted; not checked
 * further: that is call.js's job, the app's or dc_call's). Its length, or
 * DC_ERR_TIMEOUT, or DC_ERR_CLOSED. timeout_ms 0 polls, -1 waits for ever.
 * At most 256 wait; older ones are dropped when the app falls behind.
 * While a dc_call is open, its messages go to the call instead. */
DC_API int dc_link_recv(dc_link *link, uint8_t *buf, size_t cap, int timeout_ms);

/* Ends the link (the stream, the sockets, the thread's work). Any thread,
 * any time, more than once. A link that hadn't connected fails with
 * DC_REASON_CANCELLED. */
DC_API void dc_link_close(dc_link *link);

/* Closes it, waits for its thread, frees it. Free its dc_call first. */
DC_API void dc_link_free(dc_link *link);

/* ── The call (call.js's CallSession) ─────────────────────────────────── */

/* Optional. The apps run call.js's session (seq window, jitter buffer,
 * keepalives, reports, BYE) in Kotlin and Swift over dc_link_send/recv and
 * dc_opus_*; this is the same session in C, which the interop test drives
 * against the house's own CallSession. Not in the Android JNI. */

typedef struct dc_call dc_call;

/* The call on a connected link: from now on the link's messages are the
 * call's. Keepalives, reports, the replay guard, the 120-a-second cap, 50
 * bad messages (damaged) and 10 s of nothing (link lost) are handled here,
 * on the link's thread, exactly as call.js does. NULL on failure (*error). */
DC_API dc_call *dc_call_open(dc_link *link, int *error);

/* One 20 ms frame from the microphone: DC_FRAME_SAMPLES of 16 kHz mono.
 * Encoded (Opus) and sent. The audio clock moves on with every frame, sent
 * or not. DC_OK, DC_ERR_CODEC (this frame wasn't sent), DC_ERR_CLOSED. */
DC_API int dc_call_push_pcm(dc_call *call, const int16_t pcm[DC_FRAME_SAMPLES]);

#define DC_PCM_WAIT 0      /* nothing to play this tick: filling, or the house is quiet (DTX). pcm untouched */
#define DC_PCM_AUDIO 1     /* the frame */
#define DC_PCM_FEC 2       /* a lost frame, recovered from the next packet's in-band FEC */
#define DC_PCM_CONCEALED 3 /* a lost frame, concealed by Opus */
#define DC_PCM_SILENCE 4   /* a lost frame neither could cover: silence */

/* One 20 ms play-out tick (call every 20 ms from the speaker's clock):
 * fills `pcm` and returns DC_PCM_AUDIO..DC_PCM_SILENCE, or DC_PCM_WAIT, or
 * DC_ERR_CLOSED once the call has ended. The jitter buffer (40 to 200 ms,
 * adapting), late and lost frames, FEC and concealment are call.js's. */
DC_API int dc_call_pull_pcm(dc_call *call, int16_t pcm[DC_FRAME_SAMPLES]);

#define DC_CALL_LIVE 0
#define DC_CALL_ENDED 1     /* hung up: this phone (dc_call_end) or the house (BYE) */
#define DC_CALL_LINK_LOST 2 /* nothing for 10 s, or the link closed */
#define DC_CALL_DAMAGED 3   /* 50 bad messages */

typedef struct {
  int state;               /* DC_CALL_* */
  int by_house;            /* 1 when the house ended it (its BYE) */
  /* This side's, call.js's counts. */
  uint32_t sent, received, bad, over_rate, decode_errors, fec, concealed, silent;
  uint32_t frames_received, frames_lost, frames_late, frames_dropped;
  double loss_pct, late_pct, jitter_ms;
  uint32_t buffer_ms;
  /* The house's last report (report_seen 0 until one came). */
  int report_seen;
  uint32_t far_loss_pct, far_late_pct, far_jitter_ms, far_buffer_ms;
} dc_call_info;

/* A snapshot; returns the state. */
DC_API int dc_call_info_get(dc_call *call, dc_call_info *info);

/* Hangs up: tells the house (BYE) and stops. The link stays until
 * dc_link_close. */
DC_API void dc_call_end(dc_call *call);

/* Ends it (as dc_call_end) if live, detaches it from the link, frees it. */
DC_API void dc_call_free(dc_call *call);

/* ── The codec alone (opus.js) ────────────────────────────────────────── */

typedef struct dc_opus dc_opus;

/* One encoder and one decoder with the call's settings: 16 kHz mono, VOIP,
 * 24 kbit/s, in-band FEC on (packet loss 10 %), DTX on. The encoder and the
 * decoder each take one thread at a time (each has its own lock). */
DC_API dc_opus *dc_opus_new(int *error);

/* A 20 ms frame to a packet: its length (1..DC_OPUS_MAX; DTX gives tiny
 * packets for silence), or DC_ERR_CODEC. `cap` >= DC_OPUS_MAX. */
DC_API int dc_opus_encode(dc_opus *codec, const int16_t pcm[DC_FRAME_SAMPLES], uint8_t *packet, size_t cap);

/* A packet (1..DC_OPUS_MAX bytes) to one 20 ms frame. DC_OK, or
 * DC_ERR_CODEC (anything that isn't exactly one 20 ms frame too). */
DC_API int dc_opus_decode(dc_opus *codec, const uint8_t *packet, size_t len, int16_t pcm[DC_FRAME_SAMPLES]);

/* A lost frame, from the NEXT packet's in-band FEC (that packet is then
 * decoded normally on its own turn). */
DC_API int dc_opus_decode_fec(dc_opus *codec, const uint8_t *next_packet, size_t len, int16_t pcm[DC_FRAME_SAMPLES]);

/* A lost frame with nothing to recover it from: Opus's concealment. */
DC_API int dc_opus_conceal(dc_opus *codec, int16_t pcm[DC_FRAME_SAMPLES]);

DC_API void dc_opus_free(dc_opus *codec);

#ifdef __cplusplus
}
#endif

#endif /* DOMOVOI_CALLS_H */
