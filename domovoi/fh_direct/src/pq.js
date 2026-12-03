'use strict'
// Fast transfer's hybrid keys (design note PQ-HYBRID.md section 4).
//
// The core derives a per-attempt secret from the two `pq_half`s the houses
// swapped inside their Friend Houses session (OFFER and ANSWER), and hands
// it to this helper as `psk` on the `attempt` order:
//
//   psk = HKDF-SHA256(salt = attempt_id, ikm = pq_half_I || pq_half_R,
//                     info = "domovoi-fh-direct-pq-v1", 32)
//
// (I = the attempt's initiator, who sent OFFER; R = the responder.) The
// helper never does ML-KEM: when those sessions were DFH2 (hybrid), psk is
// already post-quantum secret, and mixing it in here carries that to the
// direct path.
//
// The helper runs secret-stream's own Noise XX itself (`handshake`, below:
// secret-stream's Handshake class, its framing, on the raw UDX stream), then
// mixes psk into the keys it produced and hands secret-stream the result
// through its `handshake` option. Keys are named BY DIRECTION, never by side:
//
//   k_I2R = the key carrying the attempt initiator's traffic to the responder
//           (the initiator's tx, the responder's rx), k_R2I the other;
//   k_I2R' = HKDF-SHA256(salt = psk, ikm = k_I2R, info = "domovoi-fh-direct-I2R", 32)
//   k_R2I' = HKDF-SHA256(salt = psk, ikm = k_R2I, info = "domovoi-fh-direct-R2I", 32)
//   hash'  = SHA-256(hash || psk)
//
// and each side's tx/rx are taken from those (the initiator tx = k_I2R'; the
// responder rx = k_I2R'). Labelling by side would give the two ends one
// label for two different keys, and the stream would never decrypt.
//
// What secret-stream does with them (6.9.2, checked): the ordered stream
// (write / 'data') is libsodium secretstream keyed by tx[0:32] / rx[0:32];
// its first message carries an id BLAKE2b(NS_role, hash'), checked by the
// other side. Its unordered datagrams (send() / trySend() / 'message') use
// secretbox keys BLAKE2b(NS_role || NS_SEND, hash') -- derived from the
// handshake hash ONLY, never from tx/rx. Without mixing that hash is the
// public Noise transcript (no DH output is in it), so stock send() keys can
// be computed by anyone who recorded the handshake. With hash' they depend on
// psk: secret, and post-quantum when psk is, but with no direct-path DH in
// them (their forward secrecy is the Friend Houses session's). The first
// frame's MAC (probe.streamAuth) is over hash' too, so it proves both sides
// hold psk.

const crypto = require('node:crypto')
const Handshake = require('@hyperswarm/secret-stream/lib/handshake')

const PSK_INFO = 'domovoi-fh-direct-pq-v1'
const I2R_INFO = 'domovoi-fh-direct-I2R'
const R2I_INFO = 'domovoi-fh-direct-R2I'
const KEY_BYTES = 32
// Noise XX's three messages are a few hundred bytes at most.
const MAX_HANDSHAKE_FRAME = 4096

function hkdf (salt, ikm, info) {
  return Buffer.from(crypto.hkdfSync('sha256', ikm, salt, Buffer.from(info, 'ascii'), KEY_BYTES))
}

function need32 (b, what) {
  if (!Buffer.isBuffer(b) || b.length !== KEY_BYTES) throw new Error(`${what} is 32 bytes`)
}

// The core's derivation (domovoi/friend_houses/direct_wire.py
// `direct_pq_psk` mirrors it; test/vectors.json pins both).
function psk (attemptId, pqHalfInitiator, pqHalfResponder) {
  if (!Buffer.isBuffer(attemptId) || attemptId.length !== 16) throw new Error('attempt id is 16 bytes')
  need32(pqHalfInitiator, 'pq_half')
  need32(pqHalfResponder, 'pq_half')
  return hkdf(attemptId, Buffer.concat([pqHalfInitiator, pqHalfResponder]), PSK_INFO)
}

// { kI2R, kR2I, hash } from one side's Noise result. `initiator` is the
// ATTEMPT's initiator flag (who sent OFFER), whoever started Noise.
function mix ({ tx, rx, hash }, { initiator, psk: key }) {
  need32(key, 'psk')
  const mine = Buffer.from(tx).subarray(0, KEY_BYTES)
  const theirs = Buffer.from(rx).subarray(0, KEY_BYTES)
  const kI2R = initiator ? mine : theirs
  const kR2I = initiator ? theirs : mine
  return {
    kI2R: hkdf(key, kI2R, I2R_INFO),
    kR2I: hkdf(key, kR2I, R2I_INFO),
    hash: crypto.createHash('sha256').update(Buffer.from(hash)).update(key).digest()
  }
}

// The `handshake` option for secret-stream: this side's tx/rx from the
// mixed keys.
function streamKeys (noise, { initiator, psk: key }) {
  const m = mix(noise, { initiator, psk: key })
  return {
    tx: initiator ? m.kI2R : m.kR2I,
    rx: initiator ? m.kR2I : m.kI2R,
    hash: m.hash
  }
}

// Run secret-stream's Noise XX (its Handshake class and its framing: a
// 3-byte little-endian length, then the message) on `raw`. Resolves
// { tx, rx, hash, publicKey, remotePublicKey, rest } where `rest` is
// anything that arrived after the last handshake message (it belongs to the
// secret-stream built next). `raw` is left paused, so nothing is lost
// before secret-stream attaches. Rejects on a broken or oversized message,
// an error or a close.
function handshake (raw, { noiseInitiator, keyPair }) {
  const hs = new Handshake(noiseInitiator, keyPair, null, 'XX')
  let buf = Buffer.alloc(0)
  let settled = false
  return new Promise((resolve, reject) => {
    const stop = () => {
      settled = true
      raw.pause()
      raw.removeListener('data', ondata)
      raw.removeListener('error', onerror)
      raw.removeListener('close', onclose)
    }
    const fail = (why) => {
      if (settled) return
      stop()
      hs.destroy()
      reject(new Error(why))
    }
    const step = (h) => {
      if (h === null) return fail('handshake failed')
      if (h.data) raw.write(h.data)
      if (!h.tx) return
      stop()
      resolve({ tx: h.tx, rx: h.rx, hash: h.hash, publicKey: keyPair.publicKey, remotePublicKey: h.remotePublicKey, rest: buf })
    }
    const ondata = (data) => {
      if (settled) return
      buf = Buffer.concat([buf, Buffer.from(data)])
      while (!settled && buf.length >= 3) {
        const len = buf[0] | (buf[1] << 8) | (buf[2] << 16)
        if (len === 0 || len > MAX_HANDSHAKE_FRAME) return fail('handshake message size')
        if (buf.length < 3 + len) return
        const msg = buf.subarray(3, 3 + len)
        buf = buf.subarray(3 + len)
        step(hs.recv(msg))
      }
    }
    const onerror = () => fail('stream error')
    const onclose = () => fail('stream closed')
    raw.on('data', ondata)
    raw.on('error', onerror)
    raw.on('close', onclose)
    if (noiseInitiator) step(hs.send())
  })
}

module.exports = { psk, mix, streamKeys, handshake, PSK_INFO, I2R_INFO, R2I_INFO }
