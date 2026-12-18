/*
 * A call's audio on a connected link: domovoi/fh_direct/src/call.js's
 * CallSession for the phone, line for line (SeqGuard, JitterBuffer,
 * receive, tick, housekeeping, reports, end). The phone's microphone and
 * speaker drive push and pull every 20 ms; the link's thread hands it the
 * house's messages and runs its timers.
 *
 * Domovoi's own code: MIT (the repository's LICENSE).
 */
#include <math.h>
#include <stdlib.h>
#include <string.h>

#include <uv.h>

#include "dc_internal.h"

/* call.js */
#define CVER 1
#define K_AUDIO 1
#define K_KEEPALIVE 2
#define K_REPORT 3
#define K_BYE 4
#define HEADER 10
#define REPORT_SIZE 6
#define FRAME_MS 20
#define SAMPLES 320
#define SEQ_WINDOW 64
#define BAD_MAX 50
#define PACKETS_PER_SEC_MAX 120
#define KEEPALIVE_MS 1000
#define LINK_LOST_MS 10000
#define JITTER_MIN_MS 40
#define JITTER_MAX_MS 200
#define JITTER_START_MS 80
#define JITTER_SLACK_MS 60
#define RESET_FRAMES 500
#define SLOTS 32 /* the buffer never holds more than ~14 (its depth plus slack) */

typedef struct {
  int64_t frame;
  uint16_t len;
  uint8_t body[DC_OPUS_MAX];
} slot;

struct dc_call {
  dc_link *link;
  dc_opus *codec;
  uv_mutex_t mu;
  /* CallSession */
  uint32_t ts;
  bool ended;
  int state;
  bool by_house;
  double last_heard, last_sent, window_start;
  uint32_t window_count;
  uint32_t sent, received, bad, over_rate, decode_errors, fec, concealed, silent;
  /* SeqGuard */
  int64_t newest_seq;
  uint64_t seen; /* bit d: newest_seq - d was seen */
  /* JitterBuffer */
  slot slots[SLOTS];
  int count;
  bool has_next, has_newest;
  int64_t next, newest;
  double target_ms, jitter_ms;
  bool has_last;
  double last_arrival;
  uint32_t last_ts;
  bool started;
  uint32_t j_received, j_lost, j_late, j_dropped;
  /* the house's last report */
  int report_seen;
  uint32_t far_loss, far_late, far_jitter, far_buffer;
};

/* ── SeqGuard ─────────────────────────────────────────────────────────── */

static bool guard_accept(dc_call *c, uint32_t seq32) {
  int64_t seq = seq32;
  if (c->newest_seq < 0 || seq > c->newest_seq) {
    int64_t shift = c->newest_seq < 0 ? 64 : seq - c->newest_seq;
    c->seen = shift >= 64 ? 0 : c->seen << shift;
    c->seen |= 1;
    c->newest_seq = seq;
    return true;
  }
  int64_t d = c->newest_seq - seq;
  if (d >= SEQ_WINDOW || (c->seen >> d) & 1) return false;
  c->seen |= (uint64_t) 1 << d;
  return true;
}

/* ── JitterBuffer ─────────────────────────────────────────────────────── */

static slot *find(dc_call *c, int64_t frame) {
  for (int i = 0; i < c->count; i++)
    if (c->slots[i].frame == frame) return &c->slots[i];
  return NULL;
}

static bool erase(dc_call *c, int64_t frame) {
  for (int i = 0; i < c->count; i++)
    if (c->slots[i].frame == frame) {
      c->slots[i] = c->slots[--c->count];
      return true;
    }
  return false;
}

static double buffered_ms(dc_call *c) {
  if (!c->has_next || !c->count) return 0;
  return (double) (c->newest - c->next + 1) * FRAME_MS;
}

static void jitter_push(dc_call *c, uint32_t ts, const uint8_t *body, size_t len) {
  double t = dc_now_ms();
  if (c->has_last) {
    /* RFC 3550's interarrival jitter, in ms */
    double d = fabs((t - c->last_arrival) - (double) (int32_t) (ts - c->last_ts) / 16.0);
    c->jitter_ms += (d - c->jitter_ms) / 16.0;
    double want = round(c->jitter_ms * 3 + JITTER_MIN_MS);
    c->target_ms = want < JITTER_MIN_MS ? JITTER_MIN_MS : want > JITTER_MAX_MS ? JITTER_MAX_MS : want;
  }
  c->has_last = true;
  c->last_arrival = t;
  c->last_ts = ts;
  int64_t frame = ts / SAMPLES;
  if (c->has_next && llabs(frame - c->next) > RESET_FRAMES) {
    c->count = 0;
    c->has_next = c->has_newest = false;
    c->started = false;
  }
  if (c->has_next && frame < c->next) {
    c->j_late++;
    return;
  }
  if (find(c, frame)) return;
  if (c->count >= SLOTS) return; /* never: the slack below keeps it small */
  slot *s = &c->slots[c->count++];
  s->frame = frame;
  s->len = (uint16_t) len;
  memcpy(s->body, body, len);
  c->j_received++;
  if (!c->has_next) {
    c->next = frame;
    c->has_next = true;
  }
  if (!c->has_newest || frame > c->newest) {
    c->newest = frame;
    c->has_newest = true;
  }
  /* held well past the depth: the oldest go (a hole is just skipped) */
  while (c->count > 1 && buffered_ms(c) > c->target_ms + JITTER_SLACK_MS) {
    if (erase(c, c->next)) c->j_dropped++;
    c->next++;
  }
}

/* 0: wait (undefined), 1: a body (into out), -1: lost (null) */
static int jitter_pop(dc_call *c, uint8_t *out, size_t *len) {
  if (!c->started) {
    if (!c->has_next || buffered_ms(c) < c->target_ms) return 0;
    c->started = true;
  }
  if (!c->has_next) return 0;
  if (!c->count) {
    /* nothing held: the far end is quiet (DTX) or gone; wait for it */
    c->started = false;
    return 0;
  }
  slot *s = find(c, c->next);
  int64_t was = c->next;
  c->next++;
  if (!s) {
    c->j_lost++;
    return -1;
  }
  memcpy(out, s->body, s->len);
  *len = s->len;
  erase(c, was);
  return 1;
}

static bool jitter_peek(dc_call *c, uint8_t *out, size_t *len) {
  if (!c->has_next) return false;
  slot *s = find(c, c->next);
  if (!s) return false;
  memcpy(out, s->body, s->len);
  *len = s->len;
  return true;
}

/* ── sending ──────────────────────────────────────────────────────────── */

static void send_msg(dc_call *c, int kind, uint32_t ts, const uint8_t *body, size_t len) {
  if (c->ended) return;
  dc_link_queue_call(c->link, kind, ts, body, len);
  c->last_sent = dc_now_ms();
  c->sent++;
}

static void end_call(dc_call *c, int state, bool tell_far) {
  if (c->ended) return;
  if (tell_far) send_msg(c, K_BYE, 0, NULL, 0);
  c->ended = true;
  c->state = state;
}

static void bad(dc_call *c) {
  c->bad++;
  if (c->bad >= BAD_MAX) end_call(c, DC_CALL_DAMAGED, true);
}

static void stats(dc_call *c, double *loss, double *late, double *jitter, double *buffer) {
  uint32_t due = c->j_received + c->j_lost;
  *loss = due ? 100.0 * c->j_lost / due : 0;
  *late = c->j_received ? 100.0 * c->j_late / c->j_received : 0;
  *jitter = c->jitter_ms;
  *buffer = buffered_ms(c);
}

static unsigned clampu(double v, unsigned hi) {
  double r = round(v);
  return r < 0 ? 0 : r > hi ? hi : (unsigned) r;
}

/* ── the link's thread ────────────────────────────────────────────────── */

void dc_call_on_message(dc_call *c, const uint8_t *m, size_t len) {
  uv_mutex_lock(&c->mu);
  if (c->ended) goto out;
  double t = dc_now_ms();
  if (t - c->window_start >= 1000) {
    c->window_start = t;
    c->window_count = 0;
  }
  if (++c->window_count > PACKETS_PER_SEC_MAX) {
    c->over_rate++;
    goto out;
  }
  /* call.js parse() */
  if (len < HEADER || m[0] != CVER) {
    bad(c);
    goto out;
  }
  int kind = m[1];
  uint32_t seq = ((uint32_t) m[2] << 24) | ((uint32_t) m[3] << 16) | ((uint32_t) m[4] << 8) | m[5];
  uint32_t ts = ((uint32_t) m[6] << 24) | ((uint32_t) m[7] << 16) | ((uint32_t) m[8] << 8) | m[9];
  size_t blen = len - HEADER;
  const uint8_t *body = m + HEADER;
  bool ok = (kind == K_AUDIO && blen >= 1 && blen <= DC_OPUS_MAX) || (kind == K_REPORT && blen == REPORT_SIZE) ||
            ((kind == K_KEEPALIVE || kind == K_BYE) && blen == 0);
  if (!ok) {
    bad(c);
    goto out;
  }
  if (!guard_accept(c, seq)) goto out;
  c->last_heard = t;
  c->received++;
  if (kind == K_AUDIO) {
    jitter_push(c, ts, body, blen);
  } else if (kind == K_REPORT) {
    c->report_seen = 1;
    c->far_loss = body[0];
    c->far_late = body[1];
    c->far_jitter = (uint32_t) (body[2] << 8 | body[3]);
    c->far_buffer = (uint32_t) (body[4] << 8 | body[5]);
  } else if (kind == K_BYE) {
    c->by_house = true;
    end_call(c, DC_CALL_ENDED, false);
  }
out:
  uv_mutex_unlock(&c->mu);
}

void dc_call_on_housekeeping(dc_call *c) {
  uv_mutex_lock(&c->mu);
  if (!c->ended) {
    double t = dc_now_ms();
    if (t - c->last_heard >= LINK_LOST_MS) end_call(c, DC_CALL_LINK_LOST, false);
    else if (t - c->last_sent >= KEEPALIVE_MS) send_msg(c, K_KEEPALIVE, 0, NULL, 0);
  }
  uv_mutex_unlock(&c->mu);
}

void dc_call_on_report_timer(dc_call *c) {
  uv_mutex_lock(&c->mu);
  if (!c->ended) {
    double loss, late, jitter, buffer;
    stats(c, &loss, &late, &jitter, &buffer);
    unsigned j = clampu(jitter, 65535), b = clampu(buffer, 65535);
    uint8_t r[REPORT_SIZE] = {(uint8_t) clampu(loss, 100), (uint8_t) clampu(late, 100), (uint8_t) (j >> 8),
                              (uint8_t) j, (uint8_t) (b >> 8), (uint8_t) b};
    send_msg(c, K_REPORT, 0, r, sizeof(r));
  }
  uv_mutex_unlock(&c->mu);
}

void dc_call_on_link_closed(dc_call *c) {
  uv_mutex_lock(&c->mu);
  end_call(c, DC_CALL_LINK_LOST, false);
  uv_mutex_unlock(&c->mu);
}

/* ── the API ──────────────────────────────────────────────────────────── */

dc_call *dc_call_open(dc_link *link, int *error) {
  int err = DC_OK;
  if (!link) {
    if (error) *error = DC_ERR_INVALID;
    return NULL;
  }
  dc_call *c = calloc(1, sizeof(*c));
  if (!c) {
    if (error) *error = DC_ERR_NOMEM;
    return NULL;
  }
  c->codec = dc_opus_new(&err);
  if (!c->codec || uv_mutex_init(&c->mu) != 0) {
    dc_opus_free(c->codec);
    free(c);
    if (error) *error = err ? err : DC_ERR_SYSTEM;
    return NULL;
  }
  c->link = link;
  c->newest_seq = -1;
  c->target_ms = JITTER_START_MS;
  double now = dc_now_ms();
  c->last_heard = now;
  c->last_sent = 0;
  c->window_start = now;
  err = dc_link_attach_call(link, c);
  if (err != DC_OK) {
    uv_mutex_destroy(&c->mu);
    dc_opus_free(c->codec);
    free(c);
    if (error) *error = err;
    return NULL;
  }
  if (error) *error = DC_OK;
  return c;
}

int dc_call_push_pcm(dc_call *c, const int16_t pcm[DC_FRAME_SAMPLES]) {
  uint8_t packet[DC_OPUS_MAX];
  if (!c || !pcm) return DC_ERR_INVALID;
  uv_mutex_lock(&c->mu);
  if (c->ended) {
    uv_mutex_unlock(&c->mu);
    return DC_ERR_CLOSED;
  }
  /* the audio clock moves with every frame of time, sent or not */
  uint32_t ts = c->ts;
  c->ts += SAMPLES;
  uv_mutex_unlock(&c->mu);
  int n = dc_opus_encode(c->codec, pcm, packet, sizeof(packet));
  if (n < 1) return DC_ERR_CODEC;
  uv_mutex_lock(&c->mu);
  int r = c->ended ? DC_ERR_CLOSED : DC_OK;
  send_msg(c, K_AUDIO, ts, packet, (size_t) n);
  uv_mutex_unlock(&c->mu);
  return r;
}

int dc_call_pull_pcm(dc_call *c, int16_t pcm[DC_FRAME_SAMPLES]) {
  uint8_t body[DC_OPUS_MAX], next[DC_OPUS_MAX];
  size_t blen = 0, nlen = 0;
  if (!c || !pcm) return DC_ERR_INVALID;
  uv_mutex_lock(&c->mu);
  if (c->ended) {
    uv_mutex_unlock(&c->mu);
    return DC_ERR_CLOSED;
  }
  int got = jitter_pop(c, body, &blen);
  bool have_next = got < 0 && jitter_peek(c, next, &nlen);
  uv_mutex_unlock(&c->mu);
  if (got == 0) return DC_PCM_WAIT;
  int kind = DC_PCM_SILENCE;
  uint32_t errors = 0;
  if (got > 0) {
    if (dc_opus_decode(c->codec, body, blen, pcm) == DC_OK) kind = DC_PCM_AUDIO;
    else errors++;
  } else {
    /* a lost packet: the next one's in-band FEC, else Opus's concealment */
    if (have_next) {
      if (dc_opus_decode_fec(c->codec, next, nlen, pcm) == DC_OK) kind = DC_PCM_FEC;
      else errors++;
    }
    if (kind == DC_PCM_SILENCE) {
      if (dc_opus_conceal(c->codec, pcm) == DC_OK) kind = DC_PCM_CONCEALED;
      else errors++;
    }
  }
  if (kind == DC_PCM_SILENCE) memset(pcm, 0, DC_FRAME_SAMPLES * sizeof(int16_t));
  uv_mutex_lock(&c->mu);
  c->decode_errors += errors;
  if (kind == DC_PCM_FEC) c->fec++;
  else if (kind == DC_PCM_CONCEALED) c->concealed++;
  else if (kind == DC_PCM_SILENCE) c->silent++;
  uv_mutex_unlock(&c->mu);
  return kind;
}

int dc_call_info_get(dc_call *c, dc_call_info *info) {
  if (!c) return DC_ERR_INVALID;
  uv_mutex_lock(&c->mu);
  int s = c->ended ? c->state : DC_CALL_LIVE;
  if (info) {
    memset(info, 0, sizeof(*info));
    info->state = s;
    info->by_house = c->by_house;
    info->sent = c->sent;
    info->received = c->received;
    info->bad = c->bad;
    info->over_rate = c->over_rate;
    info->decode_errors = c->decode_errors;
    info->fec = c->fec;
    info->concealed = c->concealed;
    info->silent = c->silent;
    info->frames_received = c->j_received;
    info->frames_lost = c->j_lost;
    info->frames_late = c->j_late;
    info->frames_dropped = c->j_dropped;
    double buffer;
    stats(c, &info->loss_pct, &info->late_pct, &info->jitter_ms, &buffer);
    info->buffer_ms = (uint32_t) buffer;
    info->report_seen = c->report_seen;
    info->far_loss_pct = c->far_loss;
    info->far_late_pct = c->far_late;
    info->far_jitter_ms = c->far_jitter;
    info->far_buffer_ms = c->far_buffer;
  }
  uv_mutex_unlock(&c->mu);
  return s;
}

void dc_call_end(dc_call *c) {
  if (!c) return;
  uv_mutex_lock(&c->mu);
  end_call(c, DC_CALL_ENDED, true);
  uv_mutex_unlock(&c->mu);
}

void dc_call_free(dc_call *c) {
  if (!c) return;
  dc_call_end(c);
  dc_link_detach_call(c->link, c);
  dc_opus_free(c->codec);
  uv_mutex_destroy(&c->mu);
  free(c);
}
