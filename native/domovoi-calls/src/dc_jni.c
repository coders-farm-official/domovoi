/*
 * The Android app's view of libdomovoi_calls: JNI for
 * com.domovoi.app.calls.direct.NativeCalls (android/app/src/main/java/com/
 * domovoi/app/calls/direct/NativeCalls.kt, whose `external fun`s these
 * are, name for name). The link, its keys and the codec; the app runs the
 * call session itself (call.js mirrored in Kotlin). Handles are the C
 * pointers as a Long; 0 is none. PCM crosses as 640-byte arrays of 16-bit
 * little-endian samples (every Android ABI is little-endian).
 *
 * Domovoi's own code: MIT (the repository's LICENSE).
 */
#include <jni.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <sodium.h>

#include "dc_internal.h"

#define FN(ret, name) JNIEXPORT ret JNICALL Java_com_domovoi_app_calls_direct_NativeCalls_##name
#define PCM_BYTES (DC_FRAME_SAMPLES * 2)

static dc_link *L(jlong h) {
  return (dc_link *) (intptr_t) h;
}

static dc_opus *O(jlong h) {
  return (dc_opus *) (intptr_t) h;
}

/* `n` bytes of a Java array into out; false when it isn't exactly n long. */
static bool take(JNIEnv *env, jbyteArray a, uint8_t *out, jsize n) {
  if (!a || (*env)->GetArrayLength(env, a) != n) return false;
  (*env)->GetByteArrayRegion(env, a, 0, n, (jbyte *) out);
  return true;
}

static void put_err(JNIEnv *env, jintArray err, int code) {
  if (err && (*env)->GetArrayLength(env, err) >= 1) {
    jint v = code;
    (*env)->SetIntArrayRegion(env, err, 0, 1, &v);
  }
}

static jstring address_text(JNIEnv *env, const dc_address *a) {
  char text[80];
  snprintf(text, sizeof(text), "%d|%s|%u", a->family, a->address, (unsigned) a->port);
  return (*env)->NewStringUTF(env, text);
}

FN(jint, nativeApiVersion)(JNIEnv *env, jclass cls) {
  return dc_api_version();
}

FN(jstring, nativeVersion)(JNIEnv *env, jclass cls) {
  return (*env)->NewStringUTF(env, dc_version());
}

/* ── keys ─────────────────────────────────────────────────────────────── */

FN(jint, nativeKeypair)(JNIEnv *env, jclass cls, jbyteArray pub, jbyteArray secret) {
  uint8_t p[DC_KEY_BYTES], s[DC_SECRET_KEY_BYTES];
  if (!pub || !secret || (*env)->GetArrayLength(env, pub) != DC_KEY_BYTES ||
      (*env)->GetArrayLength(env, secret) != DC_SECRET_KEY_BYTES)
    return DC_ERR_INVALID;
  int r = dc_keypair(p, s);
  if (r == DC_OK) {
    (*env)->SetByteArrayRegion(env, pub, 0, DC_KEY_BYTES, (const jbyte *) p);
    (*env)->SetByteArrayRegion(env, secret, 0, DC_SECRET_KEY_BYTES, (const jbyte *) s);
  }
  sodium_memzero(s, sizeof(s));
  return r;
}

FN(jint, nativeRandom)(JNIEnv *env, jclass cls, jbyteArray out) {
  if (!out) return DC_ERR_INVALID;
  jsize n = (*env)->GetArrayLength(env, out);
  uint8_t *b = malloc(n ? (size_t) n : 1);
  if (!b) return DC_ERR_NOMEM;
  int r = dc_random(b, (size_t) n);
  if (r == DC_OK) (*env)->SetByteArrayRegion(env, out, 0, n, (const jbyte *) b);
  sodium_memzero(b, (size_t) n);
  free(b);
  return r;
}

FN(jint, nativeCallPsk)(JNIEnv *env, jclass cls, jbyteArray call_id, jbyteArray pq_phone, jbyteArray pq_house, jbyteArray out) {
  uint8_t c[DC_CALL_ID_BYTES], a[DC_KEY_BYTES], b[DC_KEY_BYTES], psk[DC_KEY_BYTES];
  if (!take(env, call_id, c, DC_CALL_ID_BYTES) || !take(env, pq_phone, a, DC_KEY_BYTES) ||
      !take(env, pq_house, b, DC_KEY_BYTES) || !out || (*env)->GetArrayLength(env, out) != DC_KEY_BYTES)
    return DC_ERR_INVALID;
  int r = dc_call_psk(c, a, b, psk);
  if (r == DC_OK) (*env)->SetByteArrayRegion(env, out, 0, DC_KEY_BYTES, (const jbyte *) psk);
  sodium_memzero(psk, sizeof(psk));
  return r;
}

/* ── the link ─────────────────────────────────────────────────────────── */

FN(jlong, nativeLinkNew)(JNIEnv *env, jclass cls, jint port, jboolean ipv6, jintArray err) {
  dc_link_config cfg = {(uint16_t) port, ipv6 ? 1 : 0, 0};
  int e = DC_OK;
  if (port < 0 || port > 65535) {
    put_err(env, err, DC_ERR_INVALID);
    return 0;
  }
  dc_link *l = dc_link_new(&cfg, &e);
  put_err(env, err, e);
  return (jlong) (intptr_t) l;
}

FN(jint, nativeLinkPort)(JNIEnv *env, jclass cls, jlong link) {
  return link ? dc_link_port(L(link)) : DC_ERR_INVALID;
}

/* "family|address|port" for each of this phone's own addresses. */
FN(jobjectArray, nativeLinkLocalAddresses)(JNIEnv *env, jclass cls, jlong link) {
  dc_address a[32];
  int n = link ? dc_link_local_addresses(L(link), a, 32) : 0;
  if (n < 0) n = 0;
  jclass str = (*env)->FindClass(env, "java/lang/String");
  jobjectArray out = (*env)->NewObjectArray(env, n, str, NULL);
  for (int i = 0; out && i < n; i++) {
    jstring s = address_text(env, &a[i]);
    (*env)->SetObjectArrayElement(env, out, i, s);
    (*env)->DeleteLocalRef(env, s);
  }
  return out;
}

/* "family|address|port", or null with the reason in err[0]. Blocks. */
FN(jstring, nativeLinkStun)(JNIEnv *env, jclass cls, jlong link, jstring host, jint port, jint timeout_ms, jintArray err) {
  if (!link || !host || port <= 0 || port > 65535) {
    put_err(env, err, DC_ERR_INVALID);
    return NULL;
  }
  const char *h = (*env)->GetStringUTFChars(env, host, NULL);
  if (!h) return NULL;
  char copy[256];
  snprintf(copy, sizeof(copy), "%s", h);
  (*env)->ReleaseStringUTFChars(env, host, h);
  dc_address a;
  int r = dc_link_stun(L(link), copy, (uint16_t) port, timeout_ms, &a);
  put_err(env, err, r);
  return r == DC_OK ? address_text(env, &a) : NULL;
}

FN(jint, nativeLinkConnect)(JNIEnv *env, jclass cls, jlong link, jbyteArray attempt_id, jbyteArray public_key,
                      jbyteArray secret_key, jbyteArray local_token, jbyteArray remote_token, jbyteArray remote_key,
                      jbyteArray psk, jintArray families, jintArray kinds, jobjectArray addresses, jintArray ports,
                      jint step, jint go_delay_ms) {
  if (!link || !families || !kinds || !addresses || !ports) return DC_ERR_INVALID;
  dc_link_params p;
  uint8_t k[DC_KEY_BYTES];
  memset(&p, 0, sizeof(p));
  if (!take(env, attempt_id, p.attempt_id, DC_ATTEMPT_ID_BYTES) || !take(env, public_key, p.public_key, DC_KEY_BYTES) ||
      !take(env, secret_key, p.secret_key, DC_SECRET_KEY_BYTES) || !take(env, local_token, p.local_token, DC_KEY_BYTES) ||
      !take(env, remote_token, p.remote_token, DC_KEY_BYTES) || !take(env, remote_key, p.remote_key, DC_KEY_BYTES) ||
      (psk && !take(env, psk, k, DC_KEY_BYTES))) {
    sodium_memzero(&p, sizeof(p));
    return DC_ERR_INVALID;
  }
  if (psk) p.psk = k;
  jsize n = (*env)->GetArrayLength(env, families);
  if ((*env)->GetArrayLength(env, kinds) != n || (*env)->GetArrayLength(env, ports) != n ||
      (*env)->GetArrayLength(env, addresses) != n) {
    sodium_memzero(&p, sizeof(p));
    return DC_ERR_INVALID;
  }
  if (n > DC_MAX_CANDIDATES) n = DC_MAX_CANDIDATES;
  dc_candidate cands[DC_MAX_CANDIDATES];
  char text[DC_MAX_CANDIDATES][64];
  jint f[DC_MAX_CANDIDATES], kd[DC_MAX_CANDIDATES], pt[DC_MAX_CANDIDATES];
  (*env)->GetIntArrayRegion(env, families, 0, n, f);
  (*env)->GetIntArrayRegion(env, kinds, 0, n, kd);
  (*env)->GetIntArrayRegion(env, ports, 0, n, pt);
  for (jsize i = 0; i < n; i++) {
    text[i][0] = 0;
    jstring s = (jstring) (*env)->GetObjectArrayElement(env, addresses, i);
    if (s) {
      const char *c = (*env)->GetStringUTFChars(env, s, NULL);
      if (c) {
        snprintf(text[i], sizeof(text[i]), "%s", c);
        (*env)->ReleaseStringUTFChars(env, s, c);
      }
      (*env)->DeleteLocalRef(env, s);
    }
    cands[i].family = f[i];
    cands[i].kind = kd[i];
    cands[i].address = text[i];
    cands[i].port = (uint16_t) (pt[i] < 0 || pt[i] > 65535 ? 0 : pt[i]);
  }
  p.candidates = cands;
  p.candidate_count = (size_t) n;
  p.step = step;
  p.go_delay_ms = go_delay_ms;
  int r = dc_link_connect(L(link), &p);
  sodium_memzero(&p, sizeof(p));
  sodium_memzero(k, sizeof(k));
  return r;
}

FN(jint, nativeLinkWait)(JNIEnv *env, jclass cls, jlong link, jint state, jint timeout_ms) {
  return link ? dc_link_wait(L(link), state, timeout_ms) : DC_ERR_INVALID;
}

/* out (at least 11): state, reason, step, pair family, pair kind, pair
 * port, pq, rtt ms, probes sent, messages in, messages out. Returns the
 * pair's address (or null). */
FN(jstring, nativeLinkInfo)(JNIEnv *env, jclass cls, jlong link, jlongArray out) {
  dc_link_info i;
  if (!link || dc_link_info_get(L(link), &i) < 0) return NULL;
  if (out && (*env)->GetArrayLength(env, out) >= 11) {
    jlong v[11] = {i.state,     i.reason, i.step,         i.pair.family,        i.pair_kind,          i.pair.port,
                   i.pq,        i.rtt_ms, i.probes_sent, (jlong) i.messages_in, (jlong) i.messages_out};
    (*env)->SetLongArrayRegion(env, out, 0, 11, v);
  }
  return i.pair.address[0] ? (*env)->NewStringUTF(env, i.pair.address) : NULL;
}

FN(jstring, nativeReasonText)(JNIEnv *env, jclass cls, jint reason) {
  return (*env)->NewStringUTF(env, dc_reason_text(reason));
}

FN(jstring, nativeLinkResultStep)(JNIEnv *env, jclass cls, jlong link) {
  const char *s = link ? dc_link_result_step(L(link)) : NULL;
  return s ? (*env)->NewStringUTF(env, s) : NULL;
}

FN(jint, nativeLinkSend)(JNIEnv *env, jclass cls, jlong link, jbyteArray msg, jint off, jint len) {
  uint8_t b[DC_MESSAGE_MAX];
  if (!link || !msg || off < 0 || len < 1 || len > DC_MESSAGE_MAX || off + len > (*env)->GetArrayLength(env, msg))
    return DC_ERR_INVALID;
  (*env)->GetByteArrayRegion(env, msg, off, len, (jbyte *) b);
  return dc_link_send(L(link), b, (size_t) len);
}

/* The next message into buf: its length, or DC_ERR_TIMEOUT / DC_ERR_CLOSED. */
FN(jint, nativeLinkRecv)(JNIEnv *env, jclass cls, jlong link, jbyteArray buf, jint timeout_ms) {
  uint8_t b[DC_MESSAGE_MAX];
  if (!link || !buf || (*env)->GetArrayLength(env, buf) < DC_MESSAGE_MAX) return DC_ERR_INVALID;
  int n = dc_link_recv(L(link), b, sizeof(b), timeout_ms);
  if (n > 0) (*env)->SetByteArrayRegion(env, buf, 0, n, (const jbyte *) b);
  return n;
}

FN(void, nativeLinkClose)(JNIEnv *env, jclass cls, jlong link) {
  if (link) dc_link_close(L(link));
}

FN(void, nativeLinkFree)(JNIEnv *env, jclass cls, jlong link) {
  if (link) dc_link_free(L(link));
}

/* ── the codec ────────────────────────────────────────────────────────── */

FN(jlong, nativeOpusNew)(JNIEnv *env, jclass cls, jintArray err) {
  int e = DC_OK;
  dc_opus *o = dc_opus_new(&e);
  put_err(env, err, e);
  return (jlong) (intptr_t) o;
}

/* A 640-byte frame into out (at least DC_OPUS_MAX): the packet's length, or
 * DC_ERR_CODEC. */
FN(jint, nativeOpusEncode)(JNIEnv *env, jclass cls, jlong codec, jbyteArray pcm, jbyteArray out) {
  int16_t frame[DC_FRAME_SAMPLES];
  uint8_t packet[DC_OPUS_MAX];
  if (!codec || !take(env, pcm, (uint8_t *) frame, PCM_BYTES) || !out ||
      (*env)->GetArrayLength(env, out) < DC_OPUS_MAX)
    return DC_ERR_INVALID;
  int n = dc_opus_encode(O(codec), frame, packet, sizeof(packet));
  if (n > 0) (*env)->SetByteArrayRegion(env, out, 0, n, (const jbyte *) packet);
  return n;
}

static jint decode_common(JNIEnv *env, jlong codec, jbyteArray packet, jint len, jbyteArray pcm, int fec) {
  uint8_t p[DC_OPUS_MAX];
  int16_t frame[DC_FRAME_SAMPLES];
  if (!codec || !pcm || (*env)->GetArrayLength(env, pcm) != PCM_BYTES) return DC_ERR_INVALID;
  if (!packet || len < 1 || len > DC_OPUS_MAX || len > (*env)->GetArrayLength(env, packet)) return DC_ERR_CODEC;
  (*env)->GetByteArrayRegion(env, packet, 0, len, (jbyte *) p);
  int r = fec ? dc_opus_decode_fec(O(codec), p, (size_t) len, frame) : dc_opus_decode(O(codec), p, (size_t) len, frame);
  if (r == DC_OK) (*env)->SetByteArrayRegion(env, pcm, 0, PCM_BYTES, (const jbyte *) frame);
  return r;
}

FN(jint, nativeOpusDecode)(JNIEnv *env, jclass cls, jlong codec, jbyteArray packet, jint len, jbyteArray pcm) {
  return decode_common(env, codec, packet, len, pcm, 0);
}

FN(jint, nativeOpusDecodeFec)(JNIEnv *env, jclass cls, jlong codec, jbyteArray next_packet, jint len, jbyteArray pcm) {
  return decode_common(env, codec, next_packet, len, pcm, 1);
}

FN(jint, nativeOpusConceal)(JNIEnv *env, jclass cls, jlong codec, jbyteArray pcm) {
  int16_t frame[DC_FRAME_SAMPLES];
  if (!codec || !pcm || (*env)->GetArrayLength(env, pcm) != PCM_BYTES) return DC_ERR_INVALID;
  int r = dc_opus_conceal(O(codec), frame);
  if (r == DC_OK) (*env)->SetByteArrayRegion(env, pcm, 0, PCM_BYTES, (const jbyte *) frame);
  return r;
}

FN(void, nativeOpusFree)(JNIEnv *env, jclass cls, jlong codec) {
  if (codec) dc_opus_free(O(codec));
}
