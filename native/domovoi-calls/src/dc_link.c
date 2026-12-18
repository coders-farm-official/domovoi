/*
 * The direct link, the phone's side of domovoi/fh_direct/src/link.js: the
 * hole punch (an Attempt, the phone always its initiator), the UDX stream on
 * the chosen pair, secret-stream's Noise XX with the psk mixed in (pq.js),
 * secretstream and the first frame's MAC, then secret-stream's unordered
 * messages. Everything network runs on the link's own thread, a libuv loop;
 * the app's threads talk to it through a locked queue and an async wake-up.
 *
 * Domovoi's own code: MIT (the repository's LICENSE).
 */
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <sodium.h>
#include <udx.h>
#include <uv.h>

#include "dc_internal.h"

/* link.js's numbers. */
#define PROBE_EVERY_MS 50
#define PROBE_WINDOW_MS 10000
#define MAX_PROBES 4000
#define CHOOSE_AFTER_MS 250
#define STREAM_DEADLINE_MS 10000
#define KEEPALIVE_MS 15000 /* secret-stream's keepAlive: an empty ordered message */
#ifndef IDLE_MS /* only tests/unit.sh sets it (short); the phone builds never do */
#define IDLE_MS 120000 /* secret-stream's setTimeout: nothing on the ordered stream */
#endif
#define MAX_HANDSHAKE_FRAME 4096
#define MAX_FRAME (1 << 20)
#define MAX_REFLEXIVE 64
#define INBOX_MAX 256
#define OUTBOX_MAX 512
/* stun.js */
#define STUN_COOKIE 0x2112a442u
#define STUN_MAX 548
/* secretstream */
#define SS_ABYTES crypto_secretstream_xchacha20poly1305_ABYTES
#define SS_HEADER crypto_secretstream_xchacha20poly1305_HEADERBYTES
#define ID_HEADER (32 + SS_HEADER)

typedef struct item {
  struct item *next;
  int call_kind; /* 0: a raw message; else a call message of this kind */
  uint32_t ts;
  size_t len;
  uint8_t data[];
} item;

typedef struct stun_req {
  struct stun_req *next;
  struct dc_link *link;
  char host[256];
  uint16_t port;
  int timeout_ms;
  /* loop side */
  uv_getaddrinfo_t gai;
  uv_timer_t resend, deadline;
  /* What libuv still holds of this request: its two timers (until their
   * close callbacks) and its lookup (until the lookup's callback, which
   * libuv runs exactly once: after the answer, or after uv_cancel). The
   * request isn't freed before all of them are let go. */
  int handles;
  bool gai_pending; /* the lookup is with libuv */
  int refs;         /* the caller's and the loop's, under link->mu */
  int resend_i;
  struct sockaddr_in server;
  bool have_server;
  uint8_t txid[12];
  uint8_t packet[20];
  /* the answer */
  int result;
  dc_address mapped;
  bool done; /* the answer is in (the caller may leave) */
} stun_req;

typedef struct {
  int family;
  int kind;
  struct sockaddr_storage addr;
} target;

enum { PH_NONE, PH_NOISE, PH_SS_SETUP, PH_SS_AUTH, PH_SS_DATA };

struct dc_link {
  uv_loop_t loop;
  uv_thread_t thread;
  uv_async_t async;
  uv_mutex_t mu;
  uv_cond_t cond;
  uv_mutex_t call_mu; /* held while the loop hands something to the call */
  bool thread_started;

  udx_t udx;
  udx_socket_t sock4, sock6;
  bool has6;
  int port;
  bool allow_loopback;

  /* ── under mu ── */
  int state, reason;
  bool close_wanted;
  bool async_closed;
  bool connect_pending;
  dc_link_params pending; /* copied; candidates copied below */
  dc_candidate pending_cands[DC_MAX_CANDIDATES];
  char pending_addr[DC_MAX_CANDIDATES][46];
  uint8_t pending_psk[32];
  stun_req *stuns_new;
  item *out_head, *out_tail;
  int out_count;
  item *in_head, *in_tail;
  int in_count;
  struct dc_call *call;
  bool call_timers_wanted;
  dc_link_info info;

  /* ── the loop's own ── */
  bool shutting;
  stun_req *stuns; /* live on the loop */
  uv_timer_t t_start, t_tick, t_deadline, t_choose, t_select, t_stream, t_keepalive, t_idle, t_kill, t_house,
      t_report;
  int open_timers;
  uint8_t attempt[16];
  uint8_t pk[32], sk[64];
  uint8_t token_key[64];
  uint8_t remote_key[32];
  uint8_t psk[32];
  bool has_psk;
  int step;
  target remote[DC_MAX_CANDIDATES];
  int remote_count;
  target targets[DC_MAX_CANDIDATES];
  int target_count;
  bool probe_live; /* the step's _finish is set */
  uint32_t probe_seq;
  uint32_t probes;
  uint32_t probes_ok;
  struct sockaddr_storage reflexive[MAX_REFLEXIVE];
  int reflexive_count;
  target confirmed[MAX_REFLEXIVE];
  int confirmed_count;
  bool choosing;
  target pair;
  int select_i;
  uv_interface_address_t *own;
  int own_count;
  /* the stream */
  udx_stream_t stream;
  bool stream_inited, stream_closed;
  int phase;
  dc_noise noise;
  uint8_t *rx;
  size_t rx_len, rx_cap;
  uint8_t hash[64];
  size_t hash_len;
  uint8_t tx_key[32], rx_key[32];
  crypto_secretstream_xchacha20poly1305_state push, pull;
  uint8_t send_key[32], recv_key[32];
  uint8_t counter[8], counter0[8];
  bool send_ready;
  uint32_t call_seq;
  bool call_timers_on;
#ifdef DC_UNIT_TEST
  int test_idle_op; /* under mu: 1 connected + arm, 2 touch (tests/unit_test.c) */
#endif
};

static void loop_wake(dc_link *l) {
  /* under mu */
  if (!l->async_closed) uv_async_send(&l->async);
}

static void set_state(dc_link *l, int state, int reason) {
  uv_mutex_lock(&l->mu);
  if (l->state != state || (reason && !l->reason)) {
    l->state = state;
    if (reason && !l->reason) l->reason = reason;
    l->info.state = l->state;
    l->info.reason = l->reason;
  }
  uv_cond_broadcast(&l->cond);
  uv_mutex_unlock(&l->mu);
}

static int get_state(dc_link *l) {
  uv_mutex_lock(&l->mu);
  int s = l->state;
  uv_mutex_unlock(&l->mu);
  return s;
}

double dc_now_ms(void) {
  return (double) uv_hrtime() / 1e6;
}

/* ── addresses ────────────────────────────────────────────────────────── */

static bool parse_address(int family, const char *text, struct sockaddr_storage *out, uint16_t port) {
  memset(out, 0, sizeof(*out));
  if (!text) return false;
  if (family == DC_FAMILY_IPV4) {
    struct sockaddr_in *a = (struct sockaddr_in *) out;
    a->sin_family = AF_INET;
    a->sin_port = htons(port);
    return uv_inet_pton(AF_INET, text, &a->sin_addr) == 0;
  }
  if (family == DC_FAMILY_IPV6) {
    /* v4-embedded text or a scope: never (nat.js usable) */
    if (strchr(text, '.') || strchr(text, '%')) return false;
    struct sockaddr_in6 *a = (struct sockaddr_in6 *) out;
    a->sin6_family = AF_INET6;
    a->sin6_port = htons(port);
    return uv_inet_pton(AF_INET6, text, &a->sin6_addr) == 0;
  }
  return false;
}

static bool same_addr(const struct sockaddr *a, const struct sockaddr *b) {
  if (a->sa_family != b->sa_family) return false;
  if (a->sa_family == AF_INET) {
    const struct sockaddr_in *x = (const void *) a, *y = (const void *) b;
    return x->sin_port == y->sin_port && x->sin_addr.s_addr == y->sin_addr.s_addr;
  }
  if (a->sa_family == AF_INET6) {
    const struct sockaddr_in6 *x = (const void *) a, *y = (const void *) b;
    return x->sin6_port == y->sin6_port && memcmp(&x->sin6_addr, &y->sin6_addr, 16) == 0;
  }
  return false;
}

static uint16_t addr_port(const struct sockaddr *a) {
  return a->sa_family == AF_INET ? ntohs(((const struct sockaddr_in *) a)->sin_port)
                                 : ntohs(((const struct sockaddr_in6 *) a)->sin6_port);
}

static void to_dc_address(const struct sockaddr *a, dc_address *out) {
  memset(out, 0, sizeof(*out));
  if (a->sa_family == AF_INET) {
    out->family = DC_FAMILY_IPV4;
    uv_inet_ntop(AF_INET, &((const struct sockaddr_in *) a)->sin_addr, out->address, sizeof(out->address));
  } else {
    out->family = DC_FAMILY_IPV6;
    uv_inet_ntop(AF_INET6, &((const struct sockaddr_in6 *) a)->sin6_addr, out->address, sizeof(out->address));
  }
  out->port = addr_port(a);
}

static bool is_loopback(const struct sockaddr *a) {
  if (a->sa_family == AF_INET) return (ntohl(((const struct sockaddr_in *) a)->sin_addr.s_addr) >> 24) == 127;
  static const uint8_t one[16] = {0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1};
  return memcmp(&((const struct sockaddr_in6 *) a)->sin6_addr, one, 16) == 0;
}

/* nat.js usable(): never loopback (unless allowed), multicast,
 * unspecified, link-local, reserved, broadcast or v4-mapped. */
static bool usable(const struct sockaddr *a, bool loopback_ok) {
  if (a->sa_family == AF_INET) {
    uint32_t ip = ntohl(((const struct sockaddr_in *) a)->sin_addr.s_addr);
    uint8_t x = (uint8_t) (ip >> 24), y = (uint8_t) (ip >> 16);
    if (x == 127) return loopback_ok;
    if (x == 0 || x >= 224) return false;
    if (x == 169 && y == 254) return false;
    return true;
  }
  if (a->sa_family == AF_INET6) {
    const uint8_t *r = ((const struct sockaddr_in6 *) a)->sin6_addr.s6_addr;
    static const uint8_t zero[16] = {0};
    if (is_loopback(a)) return loopback_ok;
    if (memcmp(r, zero, 16) == 0) return false;
    if (r[0] == 0xff) return false;
    if (r[0] == 0xfe && (r[1] & 0xc0) == 0x80) return false;
    if (memcmp(r, zero, 10) == 0 && r[10] == 0xff && r[11] == 0xff) return false;
    return true;
  }
  return false;
}

/* link.js isSelf(): this link's own port, on loopback or one of this
 * phone's own addresses. */
static bool is_self(dc_link *l, const struct sockaddr *a) {
  if (addr_port(a) != l->port) return false;
  if (is_loopback(a)) return true;
  for (int i = 0; i < l->own_count; i++) {
    struct sockaddr_storage s;
    memset(&s, 0, sizeof(s));
    if (l->own[i].address.address4.sin_family == AF_INET)
      memcpy(&s, &l->own[i].address.address4, sizeof(struct sockaddr_in));
    else
      memcpy(&s, &l->own[i].address.address6, sizeof(struct sockaddr_in6));
    if (s.ss_family == AF_INET) ((struct sockaddr_in *) &s)->sin_port = htons((uint16_t) l->port);
    else ((struct sockaddr_in6 *) &s)->sin6_port = htons((uint16_t) l->port);
    if (s.ss_family == AF_INET6) ((struct sockaddr_in6 *) &s)->sin6_scope_id = 0;
    struct sockaddr_storage b;
    memcpy(&b, a, a->sa_family == AF_INET ? sizeof(struct sockaddr_in) : sizeof(struct sockaddr_in6));
    if (b.ss_family == AF_INET6) ((struct sockaddr_in6 *) &b)->sin6_scope_id = 0;
    if (same_addr((struct sockaddr *) &s, (struct sockaddr *) &b)) return true;
  }
  return false;
}

static udx_socket_t *socket_for(dc_link *l, int family) {
  if (family == DC_FAMILY_IPV4) return &l->sock4;
  return l->has6 ? &l->sock6 : NULL;
}

/* ── raw UDP sends (probes, STUN) ─────────────────────────────────────── */

typedef struct {
  udx_socket_send_t req;
  uint8_t data[64];
} raw_send;

static void on_raw_sent(udx_socket_send_t *req, int status) {
  (void) status;
  free(req->data);
}

static bool raw_send_to(dc_link *l, int family, const struct sockaddr *to, const uint8_t *data, size_t len) {
  udx_socket_t *s = socket_for(l, family);
  if (!s || l->shutting || len > sizeof(((raw_send *) 0)->data)) return false;
  raw_send *r = malloc(sizeof(*r));
  if (!r) return false;
  memcpy(r->data, data, len);
  r->req.data = r;
  uv_buf_t buf = uv_buf_init((char *) r->data, (unsigned int) len);
  if (udx_socket_send(&r->req, s, &buf, 1, to, on_raw_sent) < 0) {
    free(r);
    return false;
  }
  return true;
}

/* ── the step (Attempt.run, _onProbe, _confirm) ───────────────────────── */

static void stream_connect(dc_link *l);
static void fail(dc_link *l, int reason);

static void stop_probing(dc_link *l) {
  l->probe_live = false;
  uv_timer_stop(&l->t_start);
  uv_timer_stop(&l->t_tick);
  uv_timer_stop(&l->t_deadline);
  uv_timer_stop(&l->t_choose);
}

static bool send_probe(dc_link *l, int family, int direction, uint32_t seq, const struct sockaddr *to) {
  if (l->shutting || l->probes >= MAX_PROBES) return false;
  uint8_t p[DC_PROBE_SIZE];
  l->probes++;
  dc_probe_encode(l->token_key, direction, l->attempt, seq, p);
  bool ok = raw_send_to(l, family, to, p, sizeof(p));
  if (ok) l->probes_ok++;
  uv_mutex_lock(&l->mu);
  l->info.probes_sent = l->probes;
  uv_mutex_unlock(&l->mu);
  return ok;
}

static void on_tick(uv_timer_t *t) {
  dc_link *l = t->data;
  l->probe_seq++;
  for (int i = 0; i < l->target_count; i++)
    send_probe(l, l->targets[i].family, DC_PROBE_PROBE, l->probe_seq, (struct sockaddr *) &l->targets[i].addr);
}

static void on_deadline(uv_timer_t *t) {
  dc_link *l = t->data;
  if (!l->probe_live) return;
  stop_probing(l);
  fail(l, l->probes_ok ? DC_REASON_NO_PACKETS : DC_REASON_UDP_BLOCKED);
}

static void on_start(uv_timer_t *t) {
  dc_link *l = t->data;
  if (!l->probe_live || l->shutting) return;
  /* The phone is the attempt's initiator: active in a dial and a punch. */
  on_tick(&l->t_tick);
  uv_timer_start(&l->t_tick, on_tick, PROBE_EVERY_MS, PROBE_EVERY_MS);
  uv_timer_start(&l->t_deadline, on_deadline, PROBE_WINDOW_MS, 0);
}

static int kind_of(dc_link *l, const struct sockaddr *a) {
  for (int i = 0; i < l->remote_count; i++)
    if (same_addr((struct sockaddr *) &l->remote[i].addr, a)) return l->remote[i].kind;
  return DC_KIND_REFLEXIVE;
}

static void on_select(uv_timer_t *t) {
  dc_link *l = t->data;
  send_probe(l, l->pair.family, DC_PROBE_SELECT, (uint32_t) l->select_i, (struct sockaddr *) &l->pair.addr);
  if (++l->select_i < 3) uv_timer_start(&l->t_select, on_select, 50, 0);
}

static void on_choose(uv_timer_t *t) {
  dc_link *l = t->data;
  if (!l->probe_live) return;
  /* KIND_PRIORITY order is DC_KIND_* order; the first confirmed wins a tie */
  int best = 0;
  for (int i = 1; i < l->confirmed_count; i++)
    if (l->confirmed[i].kind < l->confirmed[best].kind) best = i;
  l->pair = l->confirmed[best];
  l->select_i = 0;
  on_select(&l->t_select);
  stop_probing(l);
  uv_mutex_lock(&l->mu);
  to_dc_address((struct sockaddr *) &l->pair.addr, &l->info.pair);
  l->info.pair_kind = l->pair.kind;
  uv_mutex_unlock(&l->mu);
  set_state(l, DC_LINK_HANDSHAKE, 0);
  stream_connect(l);
}

static void confirm(dc_link *l, int family, const struct sockaddr *from) {
  for (int i = 0; i < l->confirmed_count; i++)
    if (same_addr((struct sockaddr *) &l->confirmed[i].addr, from)) return;
  if (l->confirmed_count >= MAX_REFLEXIVE) return;
  target *c = &l->confirmed[l->confirmed_count++];
  c->family = family;
  c->kind = kind_of(l, from);
  memset(&c->addr, 0, sizeof(c->addr));
  memcpy(&c->addr, from, from->sa_family == AF_INET ? sizeof(struct sockaddr_in) : sizeof(struct sockaddr_in6));
  if (c->addr.ss_family == AF_INET6) ((struct sockaddr_in6 *) &c->addr)->sin6_scope_id = 0;
  if (l->choosing) return;
  l->choosing = true;
  uv_timer_start(&l->t_choose, on_choose, CHOOSE_AFTER_MS, 0);
}

static void on_probe(dc_link *l, int family, const uint8_t *buf, size_t len, const struct sockaddr *from) {
  uint8_t attempt[16];
  uint32_t seq;
  if (!l->probe_live || l->shutting) return;
  if (len < 22 || memcmp(buf + 6, l->attempt, 16) != 0) return; /* not this attempt: no answer */
  if (is_self(l, from)) return;
  int dir = dc_probe_verify(l->token_key, buf, len, attempt, &seq);
  if (dir < 0) return; /* wrong MAC: no answer at all */
  bool known = false;
  for (int i = 0; i < l->reflexive_count; i++)
    if (same_addr((struct sockaddr *) &l->reflexive[i], from)) known = true;
  if (!known && l->reflexive_count < MAX_REFLEXIVE) {
    /* the MAC proves it is the house: its observed address may be answered */
    memset(&l->reflexive[l->reflexive_count], 0, sizeof(struct sockaddr_storage));
    memcpy(&l->reflexive[l->reflexive_count++], from,
           from->sa_family == AF_INET ? sizeof(struct sockaddr_in) : sizeof(struct sockaddr_in6));
  }
  if (dir == DC_PROBE_PROBE) {
    send_probe(l, family, DC_PROBE_ANSWER, seq, from);
    /* the initiator is never passive in a call's steps, so no confirm here */
  } else if (dir == DC_PROBE_ANSWER) {
    confirm(l, family, from);
  }
  /* SELECT is the responder's to read */
}

/* ── STUN (stun.js) ───────────────────────────────────────────────────── */

/* A STUN server the house names must be a public, globally routable
 * address once resolved (R8-IOS-CALLS-1): a name that resolves to a home
 * network's address (private, loopback, link-local, CGNAT, ULA, documentation,
 * multicast, reserved, v4-mapped...) is refused, so the phone never sends
 * from the call's socket into the home network or to the phone's own host.
 * One check for both apps (it runs here, after the lookup). IPv6 is allowed
 * only from the global unicast block 2000::/3 less the ranges that aren't
 * public. Internal: declared in dc_internal.h, for the tests. */
bool dc_stun_address_public(const struct sockaddr *a) {
  if (!a) return false;
  if (a->sa_family == AF_INET) {
    uint32_t ip = ntohl(((const struct sockaddr_in *) a)->sin_addr.s_addr);
    uint8_t b0 = (uint8_t) (ip >> 24), b1 = (uint8_t) (ip >> 16), b2 = (uint8_t) (ip >> 8);
    if (b0 == 0 || b0 == 10 || b0 == 127) return false;             /* this, private, loopback */
    if (b0 >= 224) return false;                                    /* multicast, reserved, broadcast */
    if (b0 == 100 && (b1 & 0xc0) == 64) return false;               /* 100.64/10 CGNAT */
    if (b0 == 169 && b1 == 254) return false;                       /* link-local */
    if (b0 == 172 && (b1 & 0xf0) == 16) return false;               /* 172.16/12 */
    if (b0 == 192 && b1 == 168) return false;                       /* 192.168/16 */
    if (b0 == 192 && b1 == 0 && (b2 == 0 || b2 == 2)) return false; /* 192.0.0/24, 192.0.2/24 */
    if (b0 == 192 && b1 == 88 && b2 == 99) return false;            /* 6to4 relay */
    if (b0 == 198 && (b1 & 0xfe) == 18) return false;               /* 198.18/15 benchmarking */
    if (b0 == 198 && b1 == 51 && b2 == 100) return false;           /* documentation */
    if (b0 == 203 && b1 == 0 && b2 == 113) return false;            /* documentation */
    return true;
  }
  if (a->sa_family == AF_INET6) {
    const uint8_t *r = ((const struct sockaddr_in6 *) a)->sin6_addr.s6_addr;
    /* only 2000::/3: never ::, ::1, ::ffff:v4, 64:ff9b::, fc00::/7, fe80::/10, ff00::/8 */
    if ((r[0] & 0xe0) != 0x20) return false;
    if (r[0] == 0x20 && r[1] == 0x01 && (r[2] & 0xfe) == 0) return false;            /* 2001::/23 protocol assignments, Teredo */
    if (r[0] == 0x20 && r[1] == 0x01 && r[2] == 0x0d && r[3] == 0xb8) return false;  /* 2001:db8::/32 documentation */
    if (r[0] == 0x20 && r[1] == 0x02) return false;                                  /* 2002::/16 6to4 */
    if (r[0] == 0x3f && r[1] == 0xff && (r[2] & 0xf0) == 0) return false;            /* 3fff::/20 documentation */
    return true;
  }
  return false;
}


static bool stun_looks(const uint8_t *b, size_t len) {
  if (len < 20 || len > STUN_MAX || (b[0] & 0xc0) != 0) return false;
  uint32_t c = ((uint32_t) b[4] << 24) | ((uint32_t) b[5] << 16) | ((uint32_t) b[6] << 8) | b[7];
  return c == STUN_COOKIE;
}

static bool stun_decode(const uint8_t *v, size_t vlen, bool xor_, const uint8_t *msg, dc_address *out) {
  if (vlen < 4) return false;
  uint16_t port = (uint16_t) ((v[2] << 8) | v[3]);
  if (xor_) port ^= (uint16_t) (STUN_COOKIE >> 16);
  memset(out, 0, sizeof(*out));
  if (v[1] == 0x01) {
    if (vlen != 8) return false;
    uint8_t raw[4];
    for (int i = 0; i < 4; i++) raw[i] = (uint8_t) (v[4 + i] ^ (xor_ ? msg[4 + i] : 0));
    out->family = DC_FAMILY_IPV4;
    uv_inet_ntop(AF_INET, raw, out->address, sizeof(out->address));
  } else if (v[1] == 0x02) {
    if (vlen != 20) return false;
    uint8_t raw[16];
    for (int i = 0; i < 16; i++) raw[i] = (uint8_t) (v[4 + i] ^ (xor_ ? msg[4 + i] : 0));
    out->family = DC_FAMILY_IPV6;
    uv_inet_ntop(AF_INET6, raw, out->address, sizeof(out->address));
  } else {
    return false;
  }
  out->port = port;
  return true;
}

static bool stun_parse(const uint8_t *b, size_t len, const uint8_t txid[12], dc_address *out) {
  if (!stun_looks(b, len)) return false;
  if (((b[0] << 8) | b[1]) != 0x0101) return false;
  size_t alen_total = (size_t) ((b[2] << 8) | b[3]);
  if (alen_total + 20 != len || alen_total % 4) return false;
  if (sodium_memcmp(b + 8, txid, 12) != 0) return false;
  dc_address plain, xored;
  bool have_plain = false, have_xor = false;
  size_t at = 20;
  while (at + 4 <= len) {
    unsigned type = (unsigned) ((b[at] << 8) | b[at + 1]);
    size_t alen = (size_t) ((b[at + 2] << 8) | b[at + 3]);
    size_t start = at + 4;
    if (start + alen > len) return false;
    if (type == 0x0020) have_xor = stun_decode(b + start, alen, true, b, &xored);
    else if (type == 0x0001) have_plain = stun_decode(b + start, alen, false, b, &plain);
    at = start + alen + ((4 - (alen % 4)) % 4);
  }
  if (have_xor) *out = xored;
  else if (have_plain) *out = plain;
  else return false;
  return true;
}

/* Lets go of one of what libuv holds. The last one gives the loop's
 * reference up (the caller's may be gone already: whoever lets go last
 * frees). */
static void stun_release(stun_req *r) {
  if (--r->handles > 0) return;
  dc_link *l = r->link;
  uv_mutex_lock(&l->mu);
  bool last = --r->refs == 0;
  uv_mutex_unlock(&l->mu);
  if (last) free(r);
}

static void stun_handle_closed(uv_handle_t *h) {
  stun_release(h->data);
}

static void stun_finish(stun_req *r, int result) {
  dc_link *l = r->link;
  if (r->done) return;
  /* off the loop's list */
  for (stun_req **p = &l->stuns; *p; p = &(*p)->next)
    if (*p == r) {
      *p = r->next;
      break;
    }
  uv_mutex_lock(&l->mu);
  r->result = result;
  r->done = true;
  uv_cond_broadcast(&l->cond); /* the caller leaves now, a slow lookup or not */
  uv_mutex_unlock(&l->mu);
  uv_timer_stop(&r->resend);
  uv_timer_stop(&r->deadline);
  uv_close((uv_handle_t *) &r->resend, stun_handle_closed);
  uv_close((uv_handle_t *) &r->deadline, stun_handle_closed);
  /* A lookup libuv still holds (the link closed, or the deadline passed,
   * before it answered): cancel it. Its callback runs either way (at once
   * as cancelled, or when the resolver returns) and only then is the
   * request let go of: never freed under libuv (R8-CALLSNATIVE-1). */
  if (r->gai_pending) uv_cancel((uv_req_t *) &r->gai);
}

static const int STUN_RESEND_MS[] = {500, 1500, 3500};

static void stun_fire(stun_req *r) {
  raw_send_to(r->link, DC_FAMILY_IPV4, (struct sockaddr *) &r->server, r->packet, sizeof(r->packet));
}

static void on_stun_resend(uv_timer_t *t) {
  stun_req *r = t->data;
  stun_fire(r);
  int prev = STUN_RESEND_MS[r->resend_i];
  if (++r->resend_i < 3 && STUN_RESEND_MS[r->resend_i] < r->timeout_ms)
    uv_timer_start(&r->resend, on_stun_resend, (uint64_t) (STUN_RESEND_MS[r->resend_i] - prev), 0);
}

static void on_stun_deadline(uv_timer_t *t) {
  stun_finish(t->data, DC_ERR_TIMEOUT);
}

static void stun_resolved(stun_req *r, int status, struct addrinfo *res) {
  if (r->done) return;
  if (status < 0 || !res || res->ai_family != AF_INET || (size_t) res->ai_addrlen < sizeof(struct sockaddr_in)) {
    stun_finish(r, DC_ERR_INVALID);
    return;
  }
  memcpy(&r->server, res->ai_addr, sizeof(struct sockaddr_in));
  r->server.sin_port = htons(r->port);
  /* Public addresses only, whatever the name was (the loopback exception
   * is the tests': dc_link_config.allow_loopback). */
  const struct sockaddr *to = (const struct sockaddr *) &r->server;
  if (!dc_stun_address_public(to) && !(r->link->allow_loopback && is_loopback(to))) {
    stun_finish(r, DC_ERR_INVALID);
    return;
  }
  r->have_server = true;
  randombytes_buf(r->txid, sizeof(r->txid));
  memset(r->packet, 0, sizeof(r->packet));
  r->packet[1] = 0x01; /* Binding request, length 0 */
  r->packet[4] = 0x21;
  r->packet[5] = 0x12;
  r->packet[6] = 0xa4;
  r->packet[7] = 0x42;
  memcpy(r->packet + 8, r->txid, 12);
  stun_fire(r);
  r->resend_i = 0;
  /* the deadline has been running since the lookup began */
  uint64_t left = uv_timer_get_due_in(&r->deadline);
  if ((uint64_t) STUN_RESEND_MS[0] < left) uv_timer_start(&r->resend, on_stun_resend, (uint64_t) STUN_RESEND_MS[0], 0);
}

static void on_stun_resolved(uv_getaddrinfo_t *g, int status, struct addrinfo *res) {
  stun_req *r = g->data;
  r->gai_pending = false;
  stun_resolved(r, status, res);
  if (res) uv_freeaddrinfo(res);
  stun_release(r); /* the lookup's hold */
}

static void stun_begin(dc_link *l, stun_req *r) {
  r->link = l;
  r->handles = 2;
  uv_timer_init(&l->loop, &r->resend);
  uv_timer_init(&l->loop, &r->deadline);
  r->resend.data = r->deadline.data = r->gai.data = r;
  r->next = l->stuns;
  l->stuns = r;
  if (l->shutting) {
    stun_finish(r, DC_ERR_CLOSED);
    return;
  }
  /* One deadline for the whole lookup, the name's resolution included
   * (R8-CALLSNATIVE-2). */
  uv_timer_start(&r->deadline, on_stun_deadline, (uint64_t) r->timeout_ms, 0);
  struct addrinfo hints;
  memset(&hints, 0, sizeof(hints));
  hints.ai_family = AF_INET;
  hints.ai_socktype = SOCK_DGRAM;
  r->handles++;
  r->gai_pending = true;
  if (uv_getaddrinfo(&l->loop, &r->gai, on_stun_resolved, r->host, NULL, &hints) < 0) {
    r->gai_pending = false;
    r->handles--; /* libuv never took it */
    stun_finish(r, DC_ERR_INVALID);
  }
}

static void on_stun_answer(dc_link *l, const uint8_t *buf, size_t len, const struct sockaddr *from) {
  for (stun_req *r = l->stuns; r; r = r->next) {
    if (!r->have_server || !same_addr((struct sockaddr *) &r->server, from)) continue;
    dc_address a;
    if (!stun_parse(buf, len, r->txid, &a)) continue; /* anything else: keep waiting */
    uv_mutex_lock(&l->mu);
    r->mapped = a;
    uv_mutex_unlock(&l->mu);
    stun_finish(r, DC_OK);
    return;
  }
}

/* ── the socket ───────────────────────────────────────────────────────── */

static void on_sock_recv(udx_socket_t *s, ssize_t n, const uv_buf_t *buf, const struct sockaddr *from) {
  dc_link *l = s->data;
  if (n <= 0 || !from || l->shutting) return;
  int family = s == &l->sock4 ? DC_FAMILY_IPV4 : DC_FAMILY_IPV6;
  if (dc_probe_looks((const uint8_t *) buf->base, (size_t) n)) {
    on_probe(l, family, (const uint8_t *) buf->base, (size_t) n, from);
    return;
  }
  if (stun_looks((const uint8_t *) buf->base, (size_t) n)) on_stun_answer(l, (const uint8_t *) buf->base, (size_t) n, from);
  /* anything else: ignored, no answer */
}

/* ── the stream ───────────────────────────────────────────────────────── */

static void on_write_ack(udx_stream_write_t *req, int status, int unordered) {
  (void) status;
  (void) unordered;
  free(req);
}

static void stream_write(dc_link *l, const uint8_t *data, size_t len) {
  if (!l->stream_inited || l->stream_closed) return;
  size_t head = (size_t) udx_stream_write_sizeof(1);
  udx_stream_write_t *req = malloc(head + len);
  if (!req) return;
  uint8_t *copy = (uint8_t *) req + head;
  memcpy(copy, data, len);
  uv_buf_t buf = uv_buf_init((char *) copy, (unsigned int) len);
  if (udx_stream_write(req, &l->stream, &buf, 1, on_write_ack) < 0) free(req);
}

/* One frame: a 3-byte little-endian length, then the bytes. */
static void write_frame(dc_link *l, const uint8_t *a, size_t alen, const uint8_t *b, size_t blen) {
  size_t n = alen + blen;
  uint8_t *f = malloc(3 + n);
  if (!f) return;
  f[0] = (uint8_t) n;
  f[1] = (uint8_t) (n >> 8);
  f[2] = (uint8_t) (n >> 16);
  if (alen) memcpy(f + 3, a, alen);
  if (blen) memcpy(f + 3 + alen, b, blen);
  stream_write(l, f, 3 + n);
  free(f);
}

/* An ordered secretstream message (secret-stream's write()). */
static void ss_write(dc_link *l, const uint8_t *plain, size_t len) {
  uint8_t *c = malloc(len + SS_ABYTES);
  if (!c) return;
  crypto_secretstream_xchacha20poly1305_push(&l->push, c, NULL, plain, len, NULL, 0,
                                             crypto_secretstream_xchacha20poly1305_TAG_MESSAGE);
  write_frame(l, c, len + SS_ABYTES, NULL, 0);
  free(c);
}

static void on_kill(uv_timer_t *t) {
  dc_link *l = t->data;
  if (l->stream_inited && !l->stream_closed) udx_stream_destroy(&l->stream);
}

static void stop_stream_timers(dc_link *l) {
  uv_timer_stop(&l->t_stream);
  uv_timer_stop(&l->t_keepalive);
  uv_timer_stop(&l->t_idle);
}

static void call_link_closed(dc_link *l) {
  uv_mutex_lock(&l->call_mu);
  uv_mutex_lock(&l->mu);
  struct dc_call *c = l->call;
  uv_mutex_unlock(&l->mu);
  if (c) dc_call_on_link_closed(c);
  uv_mutex_unlock(&l->call_mu);
}

/* The attempt failed before it connected, or the connected link ended. */
static void fail(dc_link *l, int reason) {
  int s = get_state(l);
  if (s == DC_LINK_FAILED || s == DC_LINK_CLOSED) return;
  stop_probing(l);
  uv_timer_stop(&l->t_select);
  stop_stream_timers(l);
  l->send_ready = false;
  dc_noise_wipe(&l->noise);
  sodium_memzero(l->sk, sizeof(l->sk));
  if (s == DC_LINK_CONNECTED) {
    set_state(l, DC_LINK_CLOSED, reason);
    call_link_closed(l);
  } else {
    set_state(l, DC_LINK_FAILED, reason);
  }
  /* the stream goes outside its own callbacks */
  if (l->stream_inited && !l->stream_closed && !l->shutting) uv_timer_start(&l->t_kill, on_kill, 0, 0);
}

static void on_stream_deadline(uv_timer_t *t) {
  fail(t->data, DC_REASON_TIMEOUT);
}

static void on_keepalive(uv_timer_t *t) {
  dc_link *l = t->data;
  if (get_state(l) == DC_LINK_CONNECTED || l->phase >= PH_SS_SETUP) ss_write(l, NULL, 0);
}

static void on_idle(uv_timer_t *t) {
  fail(t->data, DC_REASON_LOST);
}

/* (Re)start the idle timer. t_idle has no repeat, so uv_timer_again would do
 * nothing (libuv restarts only a repeating timer): starting a running timer
 * is what restarts it. */
static void idle_restart(dc_link *l) {
  uv_timer_start(&l->t_idle, on_idle, IDLE_MS, 0);
}

/* pq.js mix + secret-stream's _setupSecretStream / _setupSecretSend. */
static void secure(dc_link *l) {
  uint8_t ns_i[32], ns_r[32], ns_s[32];
  dc_ns(0, ns_i);
  dc_ns(1, ns_r);
  dc_ns(2, ns_s);
  if (l->has_psk) {
    /* the phone is the attempt's initiator: its tx carries I->R */
    uint8_t i2r[32], r2i[32];
    dc_hkdf_sha256(l->psk, 32, l->noise.tx, 32, "domovoi-fh-direct-I2R", i2r);
    dc_hkdf_sha256(l->psk, 32, l->noise.rx, 32, "domovoi-fh-direct-R2I", r2i);
    memcpy(l->tx_key, i2r, 32);
    memcpy(l->rx_key, r2i, 32);
    crypto_hash_sha256_state h;
    crypto_hash_sha256_init(&h);
    crypto_hash_sha256_update(&h, l->noise.h, 64);
    crypto_hash_sha256_update(&h, l->psk, 32);
    crypto_hash_sha256_final(&h, l->hash);
    l->hash_len = 32;
    sodium_memzero(i2r, 32);
    sodium_memzero(r2i, 32);
  } else {
    memcpy(l->tx_key, l->noise.tx, 32);
    memcpy(l->rx_key, l->noise.rx, 32);
    memcpy(l->hash, l->noise.h, 64);
    l->hash_len = 64;
  }
  /* the header message: our id, then the secretstream header */
  uint8_t idh[ID_HEADER];
  crypto_generichash(idh, 32, ns_i, 32, l->hash, l->hash_len);
  crypto_secretstream_xchacha20poly1305_init_push(&l->push, idh + 32, l->tx_key);
  /* unordered messages: secretbox keys from the hash only */
  uint8_t in[64];
  memcpy(in, ns_i, 32);
  memcpy(in + 32, ns_s, 32);
  crypto_generichash(l->send_key, 32, in, 64, l->hash, l->hash_len);
  memcpy(in, ns_r, 32);
  crypto_generichash(l->recv_key, 32, in, 64, l->hash, l->hash_len);
  randombytes_buf(l->counter0, 8);
  memcpy(l->counter, l->counter0, 8);
  l->send_ready = true;
  write_frame(l, idh, sizeof(idh), NULL, 0);
  /* the first frame: HMAC(tokens, 'I' || hash) */
  uint8_t auth[32];
  dc_stream_auth(l->token_key, true, l->hash, l->hash_len, auth);
  ss_write(l, auth, 32);
  uv_timer_start(&l->t_keepalive, on_keepalive, KEEPALIVE_MS, KEEPALIVE_MS);
  idle_restart(l);
  l->phase = PH_SS_SETUP;
}

static void deliver(dc_link *l, const uint8_t *msg, size_t len);

/* The house closed the stream. Once the Noise handshake is done and our
 * header and first frame are out, that is the house refusing them (secret-
 * stream destroys the stream on a header or first frame it can't check:
 * another psk, other tokens); before, the handshake just didn't finish. */
static int refused_reason(dc_link *l) {
  if (get_state(l) == DC_LINK_CONNECTED) return DC_REASON_REMOTE;
  return l->phase >= PH_SS_SETUP ? DC_REASON_WRONG_KEY : DC_REASON_TIMEOUT;
}

/* One frame off the ordered stream. false: stop (the link failed). */
static bool on_frame(dc_link *l, const uint8_t *msg, size_t len) {
  switch (l->phase) {
    case PH_NOISE: {
      if (dc_noise_read2(&l->noise, msg, len) != 0) {
        fail(l, DC_REASON_FAILED);
        return false;
      }
      if (sodium_memcmp(l->noise.rs, l->remote_key, 32) != 0) {
        fail(l, DC_REASON_WRONG_KEY);
        return false;
      }
      uint8_t m3[64];
      int n = dc_noise_write3(&l->noise, m3, sizeof(m3));
      if (n < 0) {
        fail(l, DC_REASON_FAILED);
        return false;
      }
      write_frame(l, m3, (size_t) n, NULL, 0);
      secure(l);
      dc_noise_wipe(&l->noise);
      sodium_memzero(l->sk, sizeof(l->sk));
      return true;
    }
    case PH_SS_SETUP: {
      uint8_t ns_r[32], want[32];
      if (len != ID_HEADER) {
        fail(l, DC_REASON_FAILED);
        return false;
      }
      dc_ns(1, ns_r);
      crypto_generichash(want, 32, ns_r, 32, l->hash, l->hash_len);
      if (sodium_memcmp(want, msg, 32) != 0) {
        /* another hash: another psk, or not this house */
        fail(l, DC_REASON_WRONG_KEY);
        return false;
      }
      if (crypto_secretstream_xchacha20poly1305_init_pull(&l->pull, msg + 32, l->rx_key) != 0) {
        fail(l, DC_REASON_FAILED);
        return false;
      }
      l->phase = PH_SS_AUTH;
      return true;
    }
    case PH_SS_AUTH:
    case PH_SS_DATA: {
      if (len < SS_ABYTES) {
        fail(l, DC_REASON_FAILED);
        return false;
      }
      uint8_t *plain = malloc(len - SS_ABYTES + 1);
      unsigned long long plen = 0;
      unsigned char tag = 0;
      if (!plain) return true;
      if (crypto_secretstream_xchacha20poly1305_pull(&l->pull, plain, &plen, &tag, msg, len, NULL, 0) != 0) {
        free(plain);
        fail(l, l->phase == PH_SS_AUTH ? DC_REASON_WRONG_KEY : DC_REASON_FAILED);
        return false;
      }
      if (plen == 0) { /* a keepalive (secret-stream eats them) */
        free(plain);
        return true;
      }
      if (l->phase == PH_SS_AUTH) {
        uint8_t want[32];
        dc_stream_auth(l->token_key, false, l->hash, l->hash_len, want);
        bool ok = plen == 32 && sodium_memcmp(want, plain, 32) == 0;
        free(plain);
        if (!ok) {
          fail(l, DC_REASON_WRONG_KEY);
          return false;
        }
        l->phase = PH_SS_DATA;
        uv_timer_stop(&l->t_stream);
        uv_mutex_lock(&l->mu);
        l->info.pq = l->has_psk ? 1 : 0;
        uv_mutex_unlock(&l->mu);
        set_state(l, DC_LINK_CONNECTED, 0);
        return true;
      }
      free(plain); /* ordered data on a call's link: nothing reads it */
      return true;
    }
    default:
      return true;
  }
}

static void on_stream_read(udx_stream_t *s, ssize_t n, const uv_buf_t *buf) {
  dc_link *l = s->data;
  if (n < 0) { /* the house ended its side */
    fail(l, refused_reason(l));
    return;
  }
  if (n == 0 || l->shutting) return;
  if (l->phase >= PH_SS_SETUP) idle_restart(l);
  if (l->rx_len + (size_t) n > l->rx_cap) {
    size_t cap = l->rx_cap ? l->rx_cap : 4096;
    while (cap < l->rx_len + (size_t) n) cap *= 2;
    if (cap > MAX_FRAME * 2) {
      fail(l, DC_REASON_FAILED);
      return;
    }
    uint8_t *p = realloc(l->rx, cap);
    if (!p) {
      fail(l, DC_REASON_FAILED);
      return;
    }
    l->rx = p;
    l->rx_cap = cap;
  }
  memcpy(l->rx + l->rx_len, buf->base, (size_t) n);
  l->rx_len += (size_t) n;
  size_t at = 0;
  while (l->rx_len - at >= 3) {
    size_t len = (size_t) l->rx[at] | ((size_t) l->rx[at + 1] << 8) | ((size_t) l->rx[at + 2] << 16);
    if (l->phase == PH_NOISE && (len == 0 || len > MAX_HANDSHAKE_FRAME)) {
      fail(l, DC_REASON_FAILED);
      return;
    }
    if (len > MAX_FRAME) {
      fail(l, DC_REASON_FAILED);
      return;
    }
    if (l->rx_len - at < 3 + len) break;
    if (!on_frame(l, l->rx + at + 3, len)) return;
    at += 3 + len;
  }
  memmove(l->rx, l->rx + at, l->rx_len - at);
  l->rx_len -= at;
}

/* An unordered message (secret-stream's _onmessage). */
static void on_stream_recv(udx_stream_t *s, ssize_t n, const uv_buf_t *buf) {
  dc_link *l = s->data;
  if (n <= 0 || !l->send_ready || l->shutting) return;
  size_t len = (size_t) n;
  if (len < crypto_secretbox_NONCEBYTES || len - 8 < crypto_secretbox_MACBYTES) return;
  if (len - 8 - crypto_secretbox_MACBYTES > DC_MESSAGE_MAX) return;
  uint8_t nonce[crypto_secretbox_NONCEBYTES];
  uint8_t plain[DC_MESSAGE_MAX];
  memset(nonce, 0, sizeof(nonce));
  memcpy(nonce, buf->base, 8);
  if (crypto_secretbox_open_easy(plain, (const uint8_t *) buf->base + 8, len - 8, nonce, l->recv_key) != 0) return;
  deliver(l, plain, len - 8 - crypto_secretbox_MACBYTES);
}

static void deliver(dc_link *l, const uint8_t *msg, size_t len) {
  uv_mutex_lock(&l->call_mu);
  uv_mutex_lock(&l->mu);
  l->info.messages_in++;
  l->info.rtt_ms = l->stream.srtt;
  struct dc_call *c = l->call;
  if (!c) {
    item *it = malloc(sizeof(item) + len);
    if (it) {
      it->next = NULL;
      it->call_kind = 0;
      it->len = len;
      memcpy(it->data, msg, len);
      if (l->in_tail) l->in_tail->next = it;
      else l->in_head = it;
      l->in_tail = it;
      if (++l->in_count > INBOX_MAX) { /* the app fell behind: the oldest go */
        item *old = l->in_head;
        l->in_head = old->next;
        if (!l->in_head) l->in_tail = NULL;
        l->in_count--;
        free(old);
      }
      uv_cond_broadcast(&l->cond);
    }
  }
  uv_mutex_unlock(&l->mu);
  if (c) dc_call_on_message(c, msg, len);
  uv_mutex_unlock(&l->call_mu);
}

static void on_send_done(udx_stream_send_t *req, int status) {
  (void) status;
  free(req);
}

/* One unordered message out (secret-stream's _boxMessage + send). */
static void box_send(dc_link *l, const uint8_t *plain, size_t len) {
  if (!l->send_ready || l->stream_closed) return;
  sodium_increment(l->counter, 8);
  if (sodium_memcmp(l->counter, l->counter0, 8) == 0) { /* nonce exhausted (never, in a call) */
    fail(l, DC_REASON_FAILED);
    return;
  }
  size_t env = 8 + crypto_secretbox_MACBYTES + len;
  udx_stream_send_t *req = malloc(sizeof(udx_stream_send_t) + env);
  if (!req) return;
  uint8_t *e = (uint8_t *) (req + 1);
  uint8_t nonce[crypto_secretbox_NONCEBYTES];
  memset(nonce, 0, sizeof(nonce));
  memcpy(nonce, l->counter, 8);
  memcpy(e, l->counter, 8);
  crypto_secretbox_easy(e + 8, plain, len, nonce, l->send_key);
  uv_buf_t buf = uv_buf_init((char *) e, (unsigned int) env);
  if (udx_stream_send(req, &l->stream, &buf, 1, on_send_done) < 0) free(req);
}

static void on_stream_close(udx_stream_t *s, int status) {
  dc_link *l = s->data;
  l->stream_closed = true;
  l->send_ready = false;
  int st = get_state(l);
  /* UV_ETIMEDOUT: nothing came back (udx gave up resending); 0 or
   * UV_ECONNRESET: the house destroyed the stream */
  if (st == DC_LINK_CONNECTED) fail(l, status == UV_ETIMEDOUT ? DC_REASON_LOST : DC_REASON_REMOTE);
  else if (st == DC_LINK_HANDSHAKE) fail(l, status == UV_ETIMEDOUT ? DC_REASON_TIMEOUT : refused_reason(l));
}

static void on_stream_finalize(udx_stream_t *s) {
  (void) s;
}

/* link.js streamIds */
static void stream_ids(const uint8_t a[16], uint32_t *i, uint32_t *r) {
  uint32_t x = ((uint32_t) a[0] << 24) | ((uint32_t) a[1] << 16) | ((uint32_t) a[2] << 8) | a[3];
  uint32_t y = ((uint32_t) a[4] << 24) | ((uint32_t) a[5] << 16) | ((uint32_t) a[6] << 8) | a[7];
  if (!x) x = 1;
  if (!y) y = 2;
  if (x == y) {
    y = y + 1;
    if (!y) y = 2;
  }
  *i = x;
  *r = y;
}

static void stream_connect(dc_link *l) {
  uint32_t i, r;
  stream_ids(l->attempt, &i, &r);
  if (udx_stream_init(&l->udx, &l->stream, i, on_stream_close, on_stream_finalize) < 0) {
    fail(l, DC_REASON_FAILED);
    return;
  }
  l->stream.data = l;
  l->stream_inited = true;
  udx_socket_t *sock = socket_for(l, l->pair.family);
  if (!sock || udx_stream_connect(&l->stream, sock, r, (struct sockaddr *) &l->pair.addr) < 0 ||
      udx_stream_read_start(&l->stream, on_stream_read) < 0 || udx_stream_recv_start(&l->stream, on_stream_recv) < 0) {
    fail(l, DC_REASON_FAILED);
    return;
  }
  uv_timer_start(&l->t_stream, on_stream_deadline, STREAM_DEADLINE_MS, 0);
  /* Noise XX: the attempt's initiator starts it */
  dc_noise_init(&l->noise, l->pk, l->sk);
  l->phase = PH_NOISE;
  uint8_t m1[32];
  int n = dc_noise_write1(&l->noise, m1, sizeof(m1));
  write_frame(l, m1, (size_t) n, NULL, 0);
}

/* ── the call's timers ────────────────────────────────────────────────── */

static void on_house(uv_timer_t *t) {
  dc_link *l = t->data;
  uv_mutex_lock(&l->call_mu);
  uv_mutex_lock(&l->mu);
  struct dc_call *c = l->call;
  l->info.rtt_ms = l->stream.srtt;
  uv_mutex_unlock(&l->mu);
  if (c) dc_call_on_housekeeping(c);
  uv_mutex_unlock(&l->call_mu);
}

static void on_report(uv_timer_t *t) {
  dc_link *l = t->data;
  uv_mutex_lock(&l->call_mu);
  uv_mutex_lock(&l->mu);
  struct dc_call *c = l->call;
  uv_mutex_unlock(&l->mu);
  if (c) dc_call_on_report_timer(c);
  uv_mutex_unlock(&l->call_mu);
}

/* ── the loop's commands ──────────────────────────────────────────────── */

static void begin_connect(dc_link *l, const dc_link_params *p, const dc_candidate *cands, size_t count) {
  memcpy(l->attempt, p->attempt_id, 16);
  memcpy(l->pk, p->public_key, 32);
  memcpy(l->sk, p->secret_key, 64);
  /* probe.tokenKey(initiator's, responder's): the phone's first */
  memcpy(l->token_key, p->local_token, 32);
  memcpy(l->token_key + 32, p->remote_token, 32);
  memcpy(l->remote_key, p->remote_key, 32);
  l->has_psk = p->psk != NULL;
  if (p->psk) memcpy(l->psk, p->psk, 32);
  l->step = p->step;
  if (l->own) uv_free_interface_addresses(l->own, l->own_count);
  l->own = NULL;
  l->own_count = 0;
  uv_interface_addresses(&l->own, &l->own_count);
  l->remote_count = 0;
  l->target_count = 0;
  for (size_t k = 0; k < count && k < DC_MAX_CANDIDATES; k++) {
    target t;
    t.family = cands[k].family;
    t.kind = cands[k].kind;
    if (t.kind < DC_KIND_LAN || t.kind > DC_KIND_GUESS) continue;
    if (!parse_address(t.family, cands[k].address, &t.addr, cands[k].port) || !cands[k].port) continue;
    l->remote[l->remote_count++] = t;
    bool dial_kind = t.kind == DC_KIND_LAN || t.kind == DC_KIND_IPV6 || t.kind == DC_KIND_UPNP ||
                     t.kind == DC_KIND_FORWARD || t.kind == DC_KIND_CACHED;
    if (socket_for(l, t.family) && usable((struct sockaddr *) &t.addr, l->allow_loopback) &&
        !is_self(l, (struct sockaddr *) &t.addr) && (l->step == DC_STEP_PUNCH || dial_kind))
      l->targets[l->target_count++] = t;
  }
  uv_mutex_lock(&l->mu);
  l->info.step = l->step;
  uv_mutex_unlock(&l->mu);
  set_state(l, DC_LINK_PROBING, 0);
  if (!l->target_count) {
    fail(l, DC_REASON_NO_PACKETS);
    return;
  }
  l->probe_live = true;
  int delay = p->go_delay_ms < 0 ? 0 : p->go_delay_ms > 10000 ? 10000 : p->go_delay_ms;
  uv_timer_start(&l->t_start, on_start, (uint64_t) delay, 0);
}

static void close_handle_cb(uv_handle_t *h) {
  (void) h;
}

static void shutdown_loop(dc_link *l) {
  if (l->shutting) return;
  int s = get_state(l);
  if (s == DC_LINK_CONNECTED) fail(l, DC_REASON_CLOSED);
  else if (s != DC_LINK_FAILED && s != DC_LINK_CLOSED) {
    if (s == DC_LINK_IDLE) set_state(l, DC_LINK_CLOSED, DC_REASON_CLOSED);
    else fail(l, DC_REASON_CANCELLED);
  }
  l->shutting = true;
  while (l->stuns) stun_finish(l->stuns, DC_ERR_CLOSED);
  uv_timer_t *timers[] = {&l->t_start,     &l->t_tick, &l->t_deadline, &l->t_choose, &l->t_select, &l->t_stream,
                          &l->t_keepalive, &l->t_idle, &l->t_kill,     &l->t_house,  &l->t_report};
  for (size_t i = 0; i < sizeof(timers) / sizeof(timers[0]); i++) {
    uv_timer_stop(timers[i]);
    uv_close((uv_handle_t *) timers[i], close_handle_cb);
  }
  udx_teardown(&l->udx); /* destroys the stream, closes the sockets */
  uv_mutex_lock(&l->mu);
  l->async_closed = true;
  /* lookups asked for after the loop last looked: never started */
  for (stun_req *r = l->stuns_new; r;) {
    stun_req *next = r->next;
    r->result = DC_ERR_CLOSED;
    r->done = true;
    if (--r->refs == 0) free(r); /* the loop's reference; the waiting caller holds the other */
    r = next;
  }
  l->stuns_new = NULL;
  uv_cond_broadcast(&l->cond);
  uv_mutex_unlock(&l->mu);
  uv_close((uv_handle_t *) &l->async, close_handle_cb);
}

static void send_out(dc_link *l, item *it) {
  if (!it->call_kind) {
    box_send(l, it->data, it->len);
    return;
  }
  uint8_t m[10 + DC_OPUS_MAX];
  size_t len = it->len > DC_OPUS_MAX ? DC_OPUS_MAX : it->len;
  uint32_t seq = l->call_seq++;
  m[0] = 1;
  m[1] = (uint8_t) it->call_kind;
  m[2] = (uint8_t) (seq >> 24);
  m[3] = (uint8_t) (seq >> 16);
  m[4] = (uint8_t) (seq >> 8);
  m[5] = (uint8_t) seq;
  m[6] = (uint8_t) (it->ts >> 24);
  m[7] = (uint8_t) (it->ts >> 16);
  m[8] = (uint8_t) (it->ts >> 8);
  m[9] = (uint8_t) it->ts;
  if (len) memcpy(m + 10, it->data, len);
  box_send(l, m, 10 + len);
}

static void on_async(uv_async_t *a) {
  dc_link *l = a->data;
  uv_mutex_lock(&l->mu);
  bool close_now = l->close_wanted;
  bool connect = l->connect_pending;
  l->connect_pending = false;
  dc_link_params p = l->pending;
  uint8_t psk[32];
  if (p.psk) {
    memcpy(psk, p.psk, 32);
    p.psk = psk;
  }
  dc_candidate cands[DC_MAX_CANDIDATES];
  size_t count = l->pending.candidate_count;
  memcpy(cands, l->pending_cands, sizeof(cands));
  stun_req *stuns = l->stuns_new;
  l->stuns_new = NULL;
  item *out = l->out_head;
  l->out_head = l->out_tail = NULL;
  l->out_count = 0;
  bool timers = l->call_timers_wanted;
#ifdef DC_UNIT_TEST
  int test_op = l->test_idle_op;
  l->test_idle_op = 0;
#endif
  if (connect) {
    sodium_memzero(&l->pending, sizeof(l->pending));
    sodium_memzero(l->pending_psk, sizeof(l->pending_psk));
  }
  uv_mutex_unlock(&l->mu);

#ifdef DC_UNIT_TEST
  if (test_op == 1) set_state(l, DC_LINK_CONNECTED, 0);
  if (test_op && !close_now) idle_restart(l);
#endif
  if (connect && !close_now) begin_connect(l, &p, cands, count);
  sodium_memzero(&p, sizeof(p));
  sodium_memzero(psk, sizeof(psk));
  while (stuns) {
    stun_req *next = stuns->next;
    stun_begin(l, stuns);
    stuns = next;
  }
  while (out) {
    item *next = out->next;
    if (!close_now && get_state(l) == DC_LINK_CONNECTED) send_out(l, out);
    free(out);
    out = next;
  }
  if (timers && !l->call_timers_on && !close_now) {
    l->call_timers_on = true;
    uv_timer_start(&l->t_house, on_house, 500, 500);
    uv_timer_start(&l->t_report, on_report, 2000, 2000);
  } else if (!timers && l->call_timers_on) {
    l->call_timers_on = false;
    uv_timer_stop(&l->t_house);
    uv_timer_stop(&l->t_report);
  }
  if (close_now) shutdown_loop(l);
}

#ifdef DC_UNIT_TEST
/* Test only: the idle timer as the secure step arms it (op 1, the link
 * connected) and as each ordered frame refreshes it (op 2), on the loop. */
void dc_test_idle_op(dc_link *l, int op) {
  uv_mutex_lock(&l->mu);
  l->test_idle_op = op;
  loop_wake(l);
  uv_mutex_unlock(&l->mu);
}
#endif

static void run(void *arg) {
  dc_link *l = arg;
  uv_run(&l->loop, UV_RUN_DEFAULT);
}

/* ── the API ──────────────────────────────────────────────────────────── */


#ifndef DC_LIBUDX_COMMIT
#define DC_LIBUDX_COMMIT "unknown"
#endif

int dc_api_version(void) {
  return DC_API_VERSION;
}

const char *dc_version(void) {
  return "domovoi-calls " DC_VERSION_TEXT " (libopus 1.5.2, libsodium " SODIUM_VERSION_STRING
         ", libuv 1.51.0, libudx " DC_LIBUDX_COMMIT ")";
}

int dc_keypair(uint8_t pub[DC_KEY_BYTES], uint8_t secret[DC_SECRET_KEY_BYTES]) {
  if (!pub || !secret) return DC_ERR_INVALID;
  if (dc_sodium_ready() != 0) return DC_ERR_SYSTEM;
  crypto_sign_keypair(pub, secret);
  return DC_OK;
}

int dc_random(uint8_t *out, size_t len) {
  if (!out && len) return DC_ERR_INVALID;
  if (dc_sodium_ready() != 0) return DC_ERR_SYSTEM;
  randombytes_buf(out, len);
  return DC_OK;
}

int dc_call_psk(const uint8_t call_id[DC_CALL_ID_BYTES], const uint8_t pq_half_phone[DC_KEY_BYTES],
                const uint8_t pq_half_house[DC_KEY_BYTES], uint8_t psk[DC_KEY_BYTES]) {
  if (!call_id || !pq_half_phone || !pq_half_house || !psk) return DC_ERR_INVALID;
  if (dc_sodium_ready() != 0) return DC_ERR_SYSTEM;
  uint8_t ikm[64];
  memcpy(ikm, pq_half_phone, 32);
  memcpy(ikm + 32, pq_half_house, 32);
  dc_hkdf_sha256(call_id, DC_CALL_ID_BYTES, ikm, sizeof(ikm), "domovoi-call-direct-pq-v1", psk);
  sodium_memzero(ikm, sizeof(ikm));
  return DC_OK;
}

static void free_items(item *it) {
  while (it) {
    item *next = it->next;
    free(it);
    it = next;
  }
}

/* Tear down a link whose thread never started (dc_link_new failing). */
static void abandon(dc_link *l) {
  shutdown_loop(l);
  uv_run(&l->loop, UV_RUN_DEFAULT);
  uv_loop_close(&l->loop);
  uv_mutex_destroy(&l->mu);
  uv_mutex_destroy(&l->call_mu);
  uv_cond_destroy(&l->cond);
  free(l);
}

static int bind_socket(dc_link *l, udx_socket_t *s, int family, int port) {
  int err = udx_socket_init(&l->udx, s, NULL);
  if (err < 0) return err;
  s->data = l;
  struct sockaddr_storage a;
  memset(&a, 0, sizeof(a));
  if (family == AF_INET) uv_ip4_addr("0.0.0.0", port, (struct sockaddr_in *) &a);
  else uv_ip6_addr("::", port, (struct sockaddr_in6 *) &a);
  err = udx_socket_bind(s, (struct sockaddr *) &a, family == AF_INET6 ? UV_UDP_IPV6ONLY : 0);
  if (err < 0) {
    udx_socket_close(s);
    return err;
  }
  return udx_socket_recv_start(s, on_sock_recv);
}

dc_link *dc_link_new(const dc_link_config *config, int *error) {
  dc_link_config defaults;
  memset(&defaults, 0, sizeof(defaults));
  if (!config) config = &defaults;
  if (error) *error = DC_OK;
  if (dc_sodium_ready() != 0) {
    if (error) *error = DC_ERR_SYSTEM;
    return NULL;
  }
  dc_link *l = calloc(1, sizeof(*l));
  if (!l) {
    if (error) *error = DC_ERR_NOMEM;
    return NULL;
  }
  l->allow_loopback = config->allow_loopback != 0;
  if (uv_loop_init(&l->loop) != 0) {
    free(l);
    if (error) *error = DC_ERR_SYSTEM;
    return NULL;
  }
  uv_mutex_init(&l->mu);
  uv_mutex_init(&l->call_mu);
  uv_cond_init(&l->cond);
  uv_async_init(&l->loop, &l->async, on_async);
  l->async.data = l;
  uv_timer_t *timers[] = {&l->t_start,     &l->t_tick, &l->t_deadline, &l->t_choose, &l->t_select, &l->t_stream,
                          &l->t_keepalive, &l->t_idle, &l->t_kill,     &l->t_house,  &l->t_report};
  for (size_t i = 0; i < sizeof(timers) / sizeof(timers[0]); i++) {
    uv_timer_init(&l->loop, timers[i]);
    timers[i]->data = l;
  }
  l->state = DC_LINK_IDLE;
  int err = udx_init(&l->loop, &l->udx, NULL);
  if (err == 0) err = bind_socket(l, &l->sock4, AF_INET, config->port);
  if (err < 0) {
    abandon(l);
    if (error) *error = DC_ERR_SYSTEM;
    return NULL;
  }
  struct sockaddr_storage name;
  int name_len = sizeof(name);
  udx_socket_getsockname(&l->sock4, (struct sockaddr *) &name, &name_len);
  l->port = addr_port((struct sockaddr *) &name);
  if (config->ipv6) l->has6 = bind_socket(l, &l->sock6, AF_INET6, l->port) == 0;
  if (uv_thread_create(&l->thread, run, l) != 0) {
    abandon(l);
    if (error) *error = DC_ERR_SYSTEM;
    return NULL;
  }
  l->thread_started = true;
  return l;
}

int dc_link_port(dc_link *l) {
  return l ? l->port : DC_ERR_INVALID;
}

int dc_link_stun(dc_link *l, const char *host, uint16_t port, int timeout_ms, dc_address *mapped) {
  if (!l || !host || !*host || strlen(host) >= sizeof(((stun_req *) 0)->host) || !port || timeout_ms <= 0 || !mapped)
    return DC_ERR_INVALID;
  stun_req *r = calloc(1, sizeof(*r));
  if (!r) return DC_ERR_NOMEM;
  strcpy(r->host, host);
  r->port = port;
  r->timeout_ms = timeout_ms;
  r->link = l;
  r->refs = 2; /* the caller's and the loop's */
  uv_mutex_lock(&l->mu);
  if (l->async_closed || l->close_wanted) {
    uv_mutex_unlock(&l->mu);
    free(r);
    return DC_ERR_CLOSED;
  }
  r->next = l->stuns_new;
  l->stuns_new = r;
  loop_wake(l);
  /* Leaves when the answer is in (r->done). The loop may still hold the
   * request (a lookup still running in libuv): it frees the request when
   * it lets go, or this call does when the loop already has. */
  while (!r->done) uv_cond_wait(&l->cond, &l->mu);
  int result = r->result;
  if (result == DC_OK) *mapped = r->mapped;
  bool last = --r->refs == 0;
  uv_mutex_unlock(&l->mu);
  if (last) free(r);
  return result;
}

int dc_link_connect(dc_link *l, const dc_link_params *p) {
  if (!l || !p || (p->step != DC_STEP_DIAL && p->step != DC_STEP_PUNCH) || (!p->candidates && p->candidate_count))
    return DC_ERR_INVALID;
  uv_mutex_lock(&l->mu);
  if (l->state != DC_LINK_IDLE || l->connect_pending || l->close_wanted) {
    uv_mutex_unlock(&l->mu);
    return DC_ERR_STATE;
  }
  l->pending = *p;
  size_t n = p->candidate_count > DC_MAX_CANDIDATES ? DC_MAX_CANDIDATES : p->candidate_count;
  for (size_t i = 0; i < n; i++) {
    l->pending_cands[i] = p->candidates[i];
    l->pending_addr[i][0] = 0;
    if (p->candidates[i].address && strlen(p->candidates[i].address) < sizeof(l->pending_addr[i]))
      strcpy(l->pending_addr[i], p->candidates[i].address);
    l->pending_cands[i].address = l->pending_addr[i];
  }
  l->pending.candidates = l->pending_cands;
  l->pending.candidate_count = n;
  if (p->psk) {
    memcpy(l->pending_psk, p->psk, 32);
    l->pending.psk = l->pending_psk;
  }
  l->connect_pending = true;
  loop_wake(l);
  uv_mutex_unlock(&l->mu);
  return DC_OK;
}

const char *dc_reason_text(int reason) {
  switch (reason) {
    case DC_REASON_NONE: return "";
    case DC_REASON_NO_PACKETS: return "no_direct_path";
    case DC_REASON_UDP_BLOCKED: return "udp_blocked";
    case DC_REASON_TIMEOUT: return "timeout";
    case DC_REASON_CANCELLED:
    case DC_REASON_CLOSED: return "cancelled";
    case DC_REASON_REMOTE:
    case DC_REASON_LOST: return "link_lost";
    default: return "failed";
  }
}

const char *dc_link_result_step(dc_link *l) {
  if (!l) return NULL;
  uv_mutex_lock(&l->mu);
  const char *r = NULL;
  if (l->state == DC_LINK_CONNECTED)
    r = l->info.step == DC_STEP_PUNCH ? "punch" : l->info.pair.family == DC_FAMILY_IPV6 ? "ipv6" : "dial";
  uv_mutex_unlock(&l->mu);
  return r;
}

int dc_link_local_addresses(dc_link *l, dc_address *out, int cap) {
  if (!l || (!out && cap > 0) || cap < 0) return DC_ERR_INVALID;
  uv_interface_address_t *ifs = NULL;
  int n = 0, w = 0;
  if (uv_interface_addresses(&ifs, &n) != 0) return 0;
  for (int i = 0; i < n && w < cap; i++) {
    if (ifs[i].is_internal) continue;
    struct sockaddr_storage a;
    memset(&a, 0, sizeof(a));
    if (ifs[i].address.address4.sin_family == AF_INET) {
      memcpy(&a, &ifs[i].address.address4, sizeof(struct sockaddr_in));
      ((struct sockaddr_in *) &a)->sin_port = htons((uint16_t) l->port);
    } else if (ifs[i].address.address6.sin6_family == AF_INET6 && l->has6) {
      memcpy(&a, &ifs[i].address.address6, sizeof(struct sockaddr_in6));
      ((struct sockaddr_in6 *) &a)->sin6_port = htons((uint16_t) l->port);
      ((struct sockaddr_in6 *) &a)->sin6_scope_id = 0;
    } else {
      continue;
    }
    if (!usable((struct sockaddr *) &a, false)) continue;
    dc_address d;
    to_dc_address((struct sockaddr *) &a, &d);
    bool dup = false;
    for (int j = 0; j < w; j++)
      if (out[j].family == d.family && strcmp(out[j].address, d.address) == 0) dup = true;
    if (!dup) out[w++] = d;
  }
  uv_free_interface_addresses(ifs, n);
  return w;
}

int dc_link_info_get(dc_link *l, dc_link_info *info) {
  if (!l) return DC_ERR_INVALID;
  uv_mutex_lock(&l->mu);
  if (info) *info = l->info;
  if (info) info->state = l->state, info->reason = l->reason;
  int s = l->state;
  uv_mutex_unlock(&l->mu);
  return s;
}

/* Waits on the link's condition until `done` or the deadline; under mu. */
static bool wait_until(dc_link *l, double deadline) {
  if (deadline < 0) {
    uv_cond_wait(&l->cond, &l->mu);
    return true;
  }
  double left = deadline - dc_now_ms();
  if (left <= 0) return false;
  uv_cond_timedwait(&l->cond, &l->mu, (uint64_t) (left * 1e6));
  return true;
}

int dc_link_wait(dc_link *l, int state, int timeout_ms) {
  if (!l) return DC_ERR_INVALID;
  double deadline = timeout_ms < 0 ? -1 : dc_now_ms() + timeout_ms;
  uv_mutex_lock(&l->mu);
  while (l->state == state && wait_until(l, deadline)) {
  }
  int s = l->state;
  uv_mutex_unlock(&l->mu);
  return s;
}

static int enqueue(dc_link *l, int kind, uint32_t ts, const uint8_t *data, size_t len) {
  item *it = malloc(sizeof(item) + len);
  if (!it) return DC_ERR_NOMEM;
  it->next = NULL;
  it->call_kind = kind;
  it->ts = ts;
  it->len = len;
  if (len) memcpy(it->data, data, len);
  if (l->out_count >= OUTBOX_MAX) {
    free(it);
    return DC_ERR_NOMEM;
  }
  if (l->out_tail) l->out_tail->next = it;
  else l->out_head = it;
  l->out_tail = it;
  l->out_count++;
  loop_wake(l);
  return DC_OK;
}

static int send_state(dc_link *l) {
  if (l->state == DC_LINK_CONNECTED && !l->close_wanted) return DC_OK;
  if (l->state == DC_LINK_CLOSED || l->state == DC_LINK_FAILED || l->close_wanted) return DC_ERR_CLOSED;
  return DC_ERR_STATE;
}

int dc_link_send(dc_link *l, const uint8_t *message, size_t len) {
  if (!l || !message || len < 1 || len > DC_MESSAGE_MAX) return DC_ERR_INVALID;
  uv_mutex_lock(&l->mu);
  int r = send_state(l);
  if (r == DC_OK && l->call) r = DC_ERR_STATE;
  if (r == DC_OK) {
    r = enqueue(l, 0, 0, message, len);
    if (r == DC_OK) l->info.messages_out++;
  }
  uv_mutex_unlock(&l->mu);
  return r;
}

int dc_link_queue_call(dc_link *l, int kind, uint32_t ts, const uint8_t *body, size_t len) {
  if (kind < 1 || len > DC_OPUS_MAX) return DC_ERR_INVALID;
  uv_mutex_lock(&l->mu);
  int r = send_state(l);
  if (r == DC_ERR_STATE) r = DC_ERR_CLOSED;
  if (r == DC_OK) {
    r = enqueue(l, kind, ts, body, len);
    if (r == DC_OK) l->info.messages_out++;
  }
  uv_mutex_unlock(&l->mu);
  return r;
}

int dc_link_recv(dc_link *l, uint8_t *buf, size_t cap, int timeout_ms) {
  if (!l || (!buf && cap)) return DC_ERR_INVALID;
  double deadline = timeout_ms < 0 ? -1 : dc_now_ms() + timeout_ms;
  uv_mutex_lock(&l->mu);
  for (;;) {
    if (l->in_head) {
      item *it = l->in_head;
      if (it->len > cap) {
        uv_mutex_unlock(&l->mu);
        return DC_ERR_INVALID;
      }
      l->in_head = it->next;
      if (!l->in_head) l->in_tail = NULL;
      l->in_count--;
      uv_mutex_unlock(&l->mu);
      int n = (int) it->len;
      memcpy(buf, it->data, it->len);
      free(it);
      return n;
    }
    if (l->state == DC_LINK_CLOSED || l->state == DC_LINK_FAILED) {
      uv_mutex_unlock(&l->mu);
      return DC_ERR_CLOSED;
    }
    if (timeout_ms == 0 || !wait_until(l, deadline)) {
      uv_mutex_unlock(&l->mu);
      return DC_ERR_TIMEOUT;
    }
  }
}

int dc_link_attach_call(dc_link *l, struct dc_call *c) {
  uv_mutex_lock(&l->mu);
  int r = send_state(l);
  if (r == DC_OK && l->call) r = DC_ERR_STATE;
  if (r == DC_OK) {
    l->call = c;
    l->call_timers_wanted = true;
    loop_wake(l);
  }
  uv_mutex_unlock(&l->mu);
  return r;
}

void dc_link_detach_call(dc_link *l, struct dc_call *c) {
  uv_mutex_lock(&l->call_mu); /* no message is being handed to it now */
  uv_mutex_lock(&l->mu);
  if (l->call == c) {
    l->call = NULL;
    l->call_timers_wanted = false;
    loop_wake(l);
  }
  uv_mutex_unlock(&l->mu);
  uv_mutex_unlock(&l->call_mu);
}

void dc_link_close(dc_link *l) {
  if (!l) return;
  uv_mutex_lock(&l->mu);
  l->close_wanted = true;
  loop_wake(l);
  uv_mutex_unlock(&l->mu);
}

void dc_link_free(dc_link *l) {
  if (!l) return;
  dc_link_close(l);
  if (l->thread_started) uv_thread_join(&l->thread);
  uv_loop_close(&l->loop);
  free_items(l->out_head);
  free_items(l->in_head);
  if (l->own) uv_free_interface_addresses(l->own, l->own_count);
  free(l->rx);
  uv_mutex_destroy(&l->mu);
  uv_mutex_destroy(&l->call_mu);
  uv_cond_destroy(&l->cond);
  sodium_memzero(l, sizeof(*l));
  free(l);
}
