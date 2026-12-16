/*
 * dc-peer: the phone's side of the interop test (tests/interop.js runs the
 * house's side with the helper's own code). It is what an app does, through
 * the public API only:
 *
 *   dc-peer MODE HOUSE_PORT HOUSE_PUB HOUSE_TOKEN CALL_ID PQ_PHONE PQ_HOUSE STEP SECONDS [PSK_OVERRIDE]
 *
 * MODE: call (dc_call: PCM in and out), raw (dc_link_send/recv and dc_opus,
 * dropping one of the house's packets and recovering it from the next one's
 * FEC), hold (a long call: audio both ways for up to SECONDS, then it says
 * how and when the link ended; DC_PEER_SILENT_AFTER_S stops this side's
 * audio after that many seconds, nothing is sent but the library's own
 * keepalive), nopsk (raw without the psk), stun (one STUN lookup to the "house
 * port", the harness's STUN answerer). Hex arguments; STEP dial or punch.
 * PSK_OVERRIDE (hex) replaces the derived psk: the wrong-psk test.
 * DC_PEER_HOUSE: the house's IPv4 address (default 127.0.0.1); DC_PEER_KIND:
 * the house candidate's kind (DC_KIND_*).
 *
 * Prints one JSON line first ({"pub","token","port"}: what call.media
 * would carry), then, at the end, one JSON line of results.
 *
 * Domovoi's own code: MIT (the repository's LICENSE).
 */
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "domovoi_calls.h"

static int unhex(const char *s, uint8_t *out, size_t n) {
  if (strlen(s) != n * 2) return -1;
  for (size_t i = 0; i < n; i++) {
    unsigned v;
    if (sscanf(s + 2 * i, "%2x", &v) != 1) return -1;
    out[i] = (uint8_t) v;
  }
  return 0;
}

static void hex(const uint8_t *b, size_t n, char *out) {
  for (size_t i = 0; i < n; i++) sprintf(out + 2 * i, "%02x", b[i]);
}

static double now_ms(void) {
  struct timespec t;
  clock_gettime(CLOCK_MONOTONIC, &t);
  return t.tv_sec * 1e3 + t.tv_nsec / 1e6;
}

static void sleep_until(double t) {
  double left = t - now_ms();
  if (left <= 0) return;
  struct timespec ts = {(time_t) (left / 1e3), (long) (fmod(left, 1e3) * 1e6)};
  nanosleep(&ts, NULL);
}

/* Frame `n` of a voice-like sound (a gliding 120-160 Hz pitch through
 * three formants, a 4 Hz syllable rhythm: Opus's voice detector takes it
 * as speech, so every packet carries in-band FEC, as a real voice's do)
 * plus a marker tone at `hz` that says which side it came from. interop.js
 * makes the same sound. */
static void voice(int16_t *pcm, int n, double hz) {
  for (int i = 0; i < DC_FRAME_SAMPLES; i++) {
    double t = (double) (n * DC_FRAME_SAMPLES + i) / DC_SAMPLE_RATE;
    double f0 = 140 + 20 * sin(2 * M_PI * 3 * t), v = 0;
    for (int h = 1; h < 20; h++) {
      double fh = f0 * h;
      double a = exp(-pow((fh - 700) / 400, 2)) + 0.6 * exp(-pow((fh - 1200) / 500, 2)) + 0.3 * exp(-pow((fh - 2500) / 600, 2));
      /* the phase of harmonic h: 2 pi h times the integral of f0 */
      v += a * sin(2 * M_PI * h * (140 * t - 20 / (6 * M_PI) * cos(6 * M_PI * t)));
    }
    v = 2500 * v * (0.6 + 0.4 * sin(2 * M_PI * 4 * t)) + 2500 * sin(2 * M_PI * hz * t);
    pcm[i] = (int16_t) (v > 32767 ? 32767 : v < -32768 ? -32768 : v);
  }
}

/* The power of `hz` in a frame (Goertzel). */
static double power(const int16_t *pcm, double hz) {
  double w = 2 * M_PI * hz / DC_SAMPLE_RATE, c = 2 * cos(w), s1 = 0, s2 = 0;
  for (int i = 0; i < DC_FRAME_SAMPLES; i++) {
    double s0 = pcm[i] + c * s1 - s2;
    s2 = s1;
    s1 = s0;
  }
  return s1 * s1 + s2 * s2 - c * s1 * s2;
}

static double rms(const int16_t *pcm) {
  double s = 0;
  for (int i = 0; i < DC_FRAME_SAMPLES; i++) s += (double) pcm[i] * pcm[i];
  return sqrt(s / DC_FRAME_SAMPLES);
}

/* Signal to noise of b against reference a, dB. */
static double snr(const int16_t *a, const int16_t *b) {
  double s = 0, e = 0;
  for (int i = 0; i < DC_FRAME_SAMPLES; i++) {
    s += (double) a[i] * a[i];
    e += ((double) a[i] - b[i]) * ((double) a[i] - b[i]);
  }
  return e == 0 ? 99 : 10 * log10(s / e);
}

static const char *state_name(int s) {
  static const char *n[] = {"idle", "probing", "handshake", "connected", "failed", "closed"};
  return s >= 0 && s <= 5 ? n[s] : "?";
}

int main(int argc, char **argv) {
  if (argc < 10) {
    fprintf(stderr, "usage: dc-peer MODE HOUSE_PORT HOUSE_PUB HOUSE_TOKEN CALL_ID PQ_PHONE PQ_HOUSE STEP SECONDS [PSK]\n");
    return 2;
  }
  const char *mode = argv[1];
  int house_port = atoi(argv[2]);
  uint8_t house_pub[32], house_token[32], call_id[32], pq_phone[32], pq_house[32], psk[32];
  if (unhex(argv[3], house_pub, 32) || unhex(argv[4], house_token, 32) || unhex(argv[5], call_id, 32) ||
      unhex(argv[6], pq_phone, 32) || unhex(argv[7], pq_house, 32)) {
    fprintf(stderr, "dc-peer: bad hex\n");
    return 2;
  }
  int step = strcmp(argv[8], "punch") == 0 ? DC_STEP_PUNCH : DC_STEP_DIAL;
  double seconds = atof(argv[9]);
  if (dc_api_version() != DC_API_VERSION) return 3;

  dc_link_params p;
  memset(&p, 0, sizeof(p));
  memcpy(p.attempt_id, call_id, 16);
  dc_keypair(p.public_key, p.secret_key);
  dc_random(p.local_token, 32);
  memcpy(p.remote_token, house_token, 32);
  memcpy(p.remote_key, house_pub, 32);
  dc_call_psk(call_id, pq_phone, pq_house, psk);
  if (argc > 10 && unhex(argv[10], psk, 32)) return 2;
  p.psk = strcmp(mode, "nopsk") == 0 ? NULL : psk;
  /* the house's candidate: a "forward" (a dial kind) for a dial, else a
   * "stun" (a dial never probes one: link.js DIAL_KINDS) */
  /* DC_PEER_HOUSE: the house's address as this peer sees it (an Android
   * emulator reaches the Mac at 10.0.2.2, through its NAT) */
  const char *house_host = getenv("DC_PEER_HOUSE") ? getenv("DC_PEER_HOUSE") : "127.0.0.1";
  dc_candidate cand = {DC_FAMILY_IPV4, step == DC_STEP_DIAL ? DC_KIND_FORWARD : DC_KIND_STUN, house_host,
                       (uint16_t) house_port};
  if (getenv("DC_PEER_KIND")) cand.kind = atoi(getenv("DC_PEER_KIND"));
  p.candidates = &cand;
  p.candidate_count = 1;
  p.step = step;
  p.go_delay_ms = 250;

  int err = 0;
  dc_link_config cfg = {0, 0, 1};
  dc_link *link = dc_link_new(&cfg, &err);
  if (!link) {
    printf("{\"error\":\"dc_link_new %d\"}\n", err);
    return 1;
  }
  char pub_hex[65], token_hex[65], psk_hex[65];
  hex(p.public_key, 32, pub_hex);
  hex(p.local_token, 32, token_hex);
  hex(psk, 32, psk_hex);
  printf("{\"pub\":\"%s\",\"token\":\"%s\",\"port\":%d,\"psk\":\"%s\",\"version\":\"%s\"}\n", pub_hex, token_hex,
         dc_link_port(link), psk_hex, dc_version());
  fflush(stdout);

  if (strcmp(mode, "stun") == 0) {
    dc_address a;
    int r = dc_link_stun(link, getenv("DC_PEER_HOUSE") ? getenv("DC_PEER_HOUSE") : "127.0.0.1", (uint16_t) house_port, 2500, &a);
    printf("{\"stun\":%d,\"family\":%d,\"address\":\"%s\",\"port\":%d}\n", r, r == 0 ? a.family : 0,
           r == 0 ? a.address : "", r == 0 ? a.port : 0);
    dc_link_free(link);
    return r == 0 ? 0 : 1;
  }

  /* The house starts its side once it has read the line above. */
  double t0 = now_ms();
  if (dc_link_connect(link, &p) != DC_OK) return 1;
  dc_address own[16];
  int own_n = dc_link_local_addresses(link, own, 16);
  int s = DC_LINK_IDLE;
  while (s != DC_LINK_CONNECTED && s != DC_LINK_FAILED && s != DC_LINK_CLOSED) s = dc_link_wait(link, s, 30000);
  dc_link_info info;
  dc_link_info_get(link, &info);
  double connect_ms = now_ms() - t0;
  const char *result_step = dc_link_result_step(link);
  fprintf(stderr, "dc-peer: %s after %.0f ms (call.result step %s; %d local addresses on port %d)\n", state_name(s),
          connect_ms, result_step ? result_step : "-", own_n, dc_link_port(link));
  if (s != DC_LINK_CONNECTED) {
    printf("{\"connected\":false,\"state\":\"%s\",\"reason\":%d,\"reason_text\":\"%s\",\"probes\":%u,\"ms\":%.0f}\n",
           state_name(s), info.reason, dc_reason_text(info.reason), info.probes_sent, connect_ms);
    dc_link_free(link);
    return 0;
  }

  if (strcmp(mode, "call") == 0) {
    int err2 = 0;
    dc_call *call = dc_call_open(link, &err2);
    if (!call) {
      printf("{\"error\":\"dc_call_open %d\"}\n", err2);
      return 1;
    }
    int frames = (int) (seconds * 50);
    int kinds[5] = {0};
    double p440 = 0, p660 = 0, rms_sum = 0;
    int freq_n = 0;
    int16_t in[DC_FRAME_SAMPLES], out[DC_FRAME_SAMPLES];
    double start = now_ms();
    int ended_at = -1;
    for (int n = 0; n < frames; n++) {
      sleep_until(start + n * 20.0);
      voice(in, n, 440.0);
      if (dc_call_push_pcm(call, in) == DC_ERR_CLOSED) {
        ended_at = n;
        break;
      }
      int k = dc_call_pull_pcm(call, out);
      if (k == DC_ERR_CLOSED) {
        ended_at = n;
        break;
      }
      if (k >= 0 && k <= 4) kinds[k]++;
      if (k == DC_PCM_AUDIO) {
        p440 += power(out, 440);
        p660 += power(out, 660);
        rms_sum += rms(out);
        freq_n++;
      }
    }
    dc_call_info ci;
    int cs = dc_call_info_get(call, &ci);
    if (cs == DC_CALL_LIVE) dc_call_end(call); /* BYE */
    /* let the BYE go out before the link closes */
    sleep_until(now_ms() + 200);
    dc_call_info_get(call, &ci);
    dc_link_info_get(link, &info);
    printf("{\"connected\":true,\"ms\":%.0f,\"pq\":%d,\"pair_kind\":%d,\"step\":%d,\"state_at_end\":%d,"
           "\"ended_at\":%d,\"by_house\":%d,\"pcm\":{\"wait\":%d,\"audio\":%d,\"fec\":%d,\"concealed\":%d,"
           "\"silence\":%d},\"marker_db\":%.1f,\"rms\":%.0f,\"sent\":%u,\"received\":%u,\"bad\":%u,\"decode_errors\":%u,"
           "\"lost\":%u,\"late\":%u,\"report_seen\":%d,\"far_loss\":%u,\"far_buffer\":%u,\"rtt\":%u}\n",
           connect_ms, info.pq, info.pair_kind, info.step, cs, ended_at, ci.by_house, kinds[0], kinds[1], kinds[2],
           kinds[3], kinds[4], 10 * log10((p660 + 1) / (p440 + 1)), freq_n ? rms_sum / freq_n : 0, ci.sent, ci.received,
           ci.bad, ci.decode_errors, ci.frames_lost, ci.frames_late, ci.report_seen, ci.far_loss_pct,
           ci.far_buffer_ms, info.rtt_ms);
    dc_call_free(call);
    dc_link_free(link);
    return 0;
  }

  if (strcmp(mode, "hold") == 0) {
    /* A long call (tests/interop.js INTEROP_HOLD_S / INTEROP_SILENT_HOLD_S): audio both ways until the
     * link ends or SECONDS pass. A line on stderr every 30 s; the last JSON line says how and when it ended. */
    int err3 = 0;
    dc_opus *enc = dc_opus_new(&err3);
    const char *sa = getenv("DC_PEER_SILENT_AFTER_S");
    double silent_after = sa ? atof(sa) : -1;
    int frames = (int) (seconds * 50);
    uint32_t seq = 0;
    int16_t in[DC_FRAME_SAMPLES];
    uint8_t pkt[DC_OPUS_MAX], msg[DC_MESSAGE_MAX];
    int got_audio = 0, byes = 0, st = DC_LINK_CONNECTED;
    double start = now_ms(), last_rx = 0, ended_at = -1, next_line = 30000;
    for (int n = 0; n < frames; n++) {
      sleep_until(start + n * 20.0);
      double el = now_ms() - start;
      if (silent_after < 0 || el < silent_after * 1000.0) {
        voice(in, n, 440.0);
        int len = dc_opus_encode(enc, in, pkt, sizeof(pkt));
        if (len > 0) {
          uint32_t ts = (uint32_t) n * DC_FRAME_SAMPLES;
          uint8_t head[10] = {1, 1, (uint8_t) (seq >> 24), (uint8_t) (seq >> 16), (uint8_t) (seq >> 8), (uint8_t) seq,
                              (uint8_t) (ts >> 24), (uint8_t) (ts >> 16), (uint8_t) (ts >> 8), (uint8_t) ts};
          memcpy(msg, head, 10);
          memcpy(msg + 10, pkt, (size_t) len);
          dc_link_send(link, msg, 10 + (size_t) len);
          seq++;
        }
      }
      for (;;) {
        int m = dc_link_recv(link, msg, sizeof(msg), 0);
        if (m < 0) break;
        last_rx = el;
        if (m >= 10 && msg[0] == 1 && msg[1] == 4) byes++;
        if (m >= 10 && msg[0] == 1 && msg[1] == 1) got_audio++;
      }
      st = dc_link_info_get(link, &info);
      if (el >= next_line) {
        fprintf(stderr, "dc-peer hold: %.0f s, link %s, last frame from the house %.1f s ago\n", el / 1000.0, state_name(st),
                (el - last_rx) / 1000.0);
        next_line += 30000;
      }
      if (st != DC_LINK_CONNECTED || byes > 0) { /* the link ended, or the house said BYE */
        ended_at = el;
        break;
      }
    }
    double total = now_ms() - start;
    const char *how = ended_at < 0 ? "still_up" : (byes > 0 || info.reason == DC_REASON_REMOTE) ? "house_hangup"
                      : info.reason == DC_REASON_LOST ? "link_lost" : "other";
    printf("{\"connected\":true,\"ended\":\"%s\",\"ended_s\":%.1f,\"held_s\":%.1f,\"last_rx_s\":%.1f,\"state\":\"%s\","
           "\"reason\":%d,\"reason_text\":\"%s\",\"byes\":%d,\"audio\":%d,\"sent\":%u,\"silent_after_s\":%.0f}\n",
           how, ended_at < 0 ? -1.0 : ended_at / 1000.0, total / 1000.0, last_rx / 1000.0, state_name(st), info.reason,
           dc_reason_text(info.reason), byes, got_audio, seq, silent_after);
    dc_opus_free(enc);
    dc_link_free(link);
    return 0;
  }

  /* raw / nopsk: the app's own engine with the link's messages and the
   * codec. The house's packets are kept, then every single loss is
   * replayed: fresh decoders hear packets 0..k-1, then one recovers frame k
   * from packet k+1's in-band FEC and another conceals it; each is held to
   * frame k as decoded from its own packet. Where Opus put FEC in packet
   * k+1 (it does for voice, not for silence), the two differ. */
  enum { KEEP = 400 };
  static uint8_t kept[KEEP][DC_OPUS_MAX];
  static size_t kept_len[KEEP];
  static int16_t ref_pcm[KEEP][DC_FRAME_SAMPLES];
  dc_opus *codec = dc_opus_new(&err), *ref = dc_opus_new(&err);
  int frames = (int) (seconds * 50);
  uint32_t seq = 0;
  int16_t in[DC_FRAME_SAMPLES];
  uint8_t pkt[DC_OPUS_MAX], msg[DC_MESSAGE_MAX];
  int got_audio = 0, bad = 0, byes = 0, keepalives = 0, reports = 0;
  double start = now_ms();
  for (int n = 0; n < frames; n++) {
    sleep_until(start + n * 20.0);
    voice(in, n, 440.0);
    int len = dc_opus_encode(codec, in, pkt, sizeof(pkt));
    if (len > 0) {
      uint32_t ts = (uint32_t) n * DC_FRAME_SAMPLES;
      uint8_t head[10] = {1, 1, (uint8_t) (seq >> 24), (uint8_t) (seq >> 16), (uint8_t) (seq >> 8), (uint8_t) seq,
                          (uint8_t) (ts >> 24), (uint8_t) (ts >> 16), (uint8_t) (ts >> 8), (uint8_t) ts};
      memcpy(msg, head, 10);
      memcpy(msg + 10, pkt, (size_t) len);
      dc_link_send(link, msg, 10 + (size_t) len);
      seq++;
    }
    for (;;) {
      int m = dc_link_recv(link, msg, sizeof(msg), 0);
      if (m < 0) break;
      if (m < 10 || msg[0] != 1) {
        bad++;
        continue;
      }
      if (msg[1] == 2) keepalives++;
      if (msg[1] == 3) reports++;
      if (msg[1] == 4) byes++;
      if (msg[1] != 1) continue;
      size_t olen = (size_t) m - 10;
      if (got_audio < KEEP) {
        memcpy(kept[got_audio], msg + 10, olen);
        kept_len[got_audio] = olen;
        if (dc_opus_decode(ref, msg + 10, olen, ref_pcm[got_audio]) != DC_OK) bad++;
      }
      got_audio++;
    }
  }
  int kept_n = got_audio < KEEP ? got_audio : KEEP, tried = 0, recovered = 0;
  double fec_sum = 0, plc_sum = 0;
  for (int k = 10; k + 1 < kept_n; k++) {
    dc_opus *a = dc_opus_new(&err), *b = dc_opus_new(&err);
    int16_t x[DC_FRAME_SAMPLES], y[DC_FRAME_SAMPLES];
    for (int i = 0; i < k; i++) {
      dc_opus_decode(a, kept[i], kept_len[i], x);
      dc_opus_decode(b, kept[i], kept_len[i], x);
    }
    tried++;
    if (dc_opus_decode_fec(a, kept[k + 1], kept_len[k + 1], x) == DC_OK && dc_opus_conceal(b, y) == DC_OK &&
        memcmp(x, y, sizeof(x)) != 0) {
      recovered++;
      fec_sum += snr(ref_pcm[k], x);
      plc_sum += snr(ref_pcm[k], y);
    }
    dc_opus_free(a);
    dc_opus_free(b);
  }
  double fec_snr = recovered ? fec_sum / recovered : -99, plc_snr = recovered ? plc_sum / recovered : -99;
  int fec_ok = recovered > 0;
  dc_opus_free(codec);
  dc_opus_free(ref);
  dc_link_info_get(link, &info);
  printf("{\"connected\":true,\"ms\":%.0f,\"pq\":%d,\"audio\":%d,\"bad\":%d,\"keepalives\":%d,\"reports\":%d,"
         "\"byes\":%d,\"sent\":%u,\"fec_ok\":%d,\"losses_tried\":%d,\"fec_recovered\":%d,\"fec_snr\":%.1f,"
         "\"plc_snr\":%.1f,\"messages_in\":%llu,\"messages_out\":%llu}\n",
         connect_ms, info.pq, got_audio, bad, keepalives, reports, byes, seq, fec_ok, tried, recovered, fec_snr, plc_snr,
         (unsigned long long) info.messages_in, (unsigned long long) info.messages_out);
  dc_link_free(link);
  return 0;
}
