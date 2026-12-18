/*
 * The call codec, as the house's (domovoi/fh_direct/src/opus.js): libopus
 * 1.5.2, 16 kHz mono, VOIP, 20 ms frames, 24 kbit/s, in-band FEC on with
 * 10 % expected loss, DTX on. Everything that reaches the decoder came from
 * the internet: a packet over 400 bytes is refused, and an answer that
 * isn't exactly one 20 ms frame is an error.
 *
 * Domovoi's own code: MIT (the repository's LICENSE).
 */
#include <stdlib.h>
#include <string.h>

#include <opus.h>
#include <uv.h>

#include "dc_internal.h"

#define BITRATE 24000
#define OUT_MAX 1500

struct dc_opus {
  OpusEncoder *enc;
  OpusDecoder *dec;
  uv_mutex_t enc_mu;
  uv_mutex_t dec_mu;
};

const char *dc_opus_version_string(void) {
  return opus_get_version_string();
}

dc_opus *dc_opus_new(int *error) {
  int err = 0;
  dc_opus *c = calloc(1, sizeof(*c));
  if (!c) {
    if (error) *error = DC_ERR_NOMEM;
    return NULL;
  }
  c->enc = opus_encoder_create(DC_SAMPLE_RATE, 1, OPUS_APPLICATION_VOIP, &err);
  if (err == OPUS_OK) c->dec = opus_decoder_create(DC_SAMPLE_RATE, 1, &err);
  if (err == OPUS_OK) err = opus_encoder_ctl(c->enc, OPUS_SET_BITRATE(BITRATE));
  if (err == OPUS_OK) err = opus_encoder_ctl(c->enc, OPUS_SET_INBAND_FEC(1));
  if (err == OPUS_OK) err = opus_encoder_ctl(c->enc, OPUS_SET_PACKET_LOSS_PERC(10));
  if (err == OPUS_OK) err = opus_encoder_ctl(c->enc, OPUS_SET_DTX(1));
  if (err != OPUS_OK || uv_mutex_init(&c->enc_mu) != 0) {
    if (c->enc) opus_encoder_destroy(c->enc);
    if (c->dec) opus_decoder_destroy(c->dec);
    free(c);
    if (error) *error = DC_ERR_CODEC;
    return NULL;
  }
  if (uv_mutex_init(&c->dec_mu) != 0) {
    uv_mutex_destroy(&c->enc_mu);
    opus_encoder_destroy(c->enc);
    opus_decoder_destroy(c->dec);
    free(c);
    if (error) *error = DC_ERR_SYSTEM;
    return NULL;
  }
  if (error) *error = DC_OK;
  return c;
}

int dc_opus_encode(dc_opus *c, const int16_t pcm[DC_FRAME_SAMPLES], uint8_t *packet, size_t cap) {
  uint8_t out[OUT_MAX];
  if (!c || !pcm || !packet || cap < 1) return DC_ERR_INVALID;
  uv_mutex_lock(&c->enc_mu);
  int n = opus_encode(c->enc, pcm, DC_FRAME_SAMPLES, out, OUT_MAX);
  uv_mutex_unlock(&c->enc_mu);
  if (n < 1 || n > DC_OPUS_MAX || (size_t) n > cap) return DC_ERR_CODEC;
  memcpy(packet, out, (size_t) n);
  return n;
}

static int decode(dc_opus *c, const uint8_t *packet, size_t len, int16_t *pcm, int fec) {
  if (!c || !pcm) return DC_ERR_INVALID;
  if (packet && (len < 1 || len > DC_OPUS_MAX)) return DC_ERR_CODEC;
  uv_mutex_lock(&c->dec_mu);
  int n = opus_decode(c->dec, packet, packet ? (opus_int32) len : 0, pcm, DC_FRAME_SAMPLES, fec);
  uv_mutex_unlock(&c->dec_mu);
  return n == DC_FRAME_SAMPLES ? DC_OK : DC_ERR_CODEC;
}

int dc_opus_decode(dc_opus *c, const uint8_t *packet, size_t len, int16_t pcm[DC_FRAME_SAMPLES]) {
  if (!packet) return DC_ERR_INVALID;
  return decode(c, packet, len, pcm, 0);
}

int dc_opus_decode_fec(dc_opus *c, const uint8_t *next_packet, size_t len, int16_t pcm[DC_FRAME_SAMPLES]) {
  if (!next_packet) return DC_ERR_INVALID;
  return decode(c, next_packet, len, pcm, 1);
}

int dc_opus_conceal(dc_opus *c, int16_t pcm[DC_FRAME_SAMPLES]) {
  return decode(c, NULL, 0, pcm, 0);
}

void dc_opus_free(dc_opus *c) {
  if (!c) return;
  opus_encoder_destroy(c->enc);
  opus_decoder_destroy(c->dec);
  uv_mutex_destroy(&c->enc_mu);
  uv_mutex_destroy(&c->dec_mu);
  free(c);
}
