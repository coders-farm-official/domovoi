'use strict'
// Hole-punch probes and the stream's first frame.
//
// A probe is 42 bytes: "DFHP", version 1, direction (0 probe, 1 answer,
// 2 select), attempt_id[16], seq u32 (big-endian), then a 16-byte MAC:
// HMAC-SHA256 keyed with token_a || token_b (the initiator's half first)
// over everything before it, truncated. It carries nothing else. A probe
// with a wrong MAC, or for an attempt that isn't live, gets no answer.
// Mirrors domovoi/friend_houses/direct_wire.py (probe_mac, stream_auth);
// test/vectors.json pins both.

const crypto = require('node:crypto')

const MAGIC = Buffer.from('DFHP', 'ascii')
const VERSION = 1
const SIZE = 4 + 1 + 1 + 16 + 4 + 16
const DIR = Object.freeze({ PROBE: 0, ANSWER: 1, SELECT: 2 })

function head (direction, attemptId, seq) {
  const b = Buffer.alloc(SIZE - 16)
  MAGIC.copy(b, 0)
  b[4] = VERSION
  b[5] = direction
  attemptId.copy(b, 6)
  b.writeUInt32BE(seq >>> 0, 22)
  return b
}

function mac (key, direction, attemptId, seq) {
  return crypto.createHmac('sha256', key).update(head(direction, attemptId, seq)).digest().subarray(0, 16)
}

function encode (key, direction, attemptId, seq) {
  if (attemptId.length !== 16) throw new Error('attempt id is 16 bytes')
  return Buffer.concat([head(direction, attemptId, seq), mac(key, direction, attemptId, seq)])
}

// Whether a datagram looks like a probe at all (cheap; no MAC yet).
function looksLikeProbe (buf) {
  return buf.length === SIZE && buf[0] === 0x44 && buf[1] === 0x46 && buf[2] === 0x48 && buf[3] === 0x50
}

// { direction, attemptId, seq } when the MAC checks out under `key`, else null.
function verify (key, buf) {
  if (!looksLikeProbe(buf) || buf[4] !== VERSION || buf[5] > 2) return null
  const attemptId = buf.subarray(6, 22)
  const seq = buf.readUInt32BE(22)
  const want = mac(key, buf[5], attemptId, seq)
  if (!crypto.timingSafeEqual(want, buf.subarray(26, 42))) return null
  return { direction: buf[5], attemptId: Buffer.from(attemptId), seq }
}

function streamAuth (key, initiator, handshakeHash) {
  return crypto.createHmac('sha256', key)
    .update(Buffer.concat([Buffer.from(initiator ? 'I' : 'R', 'ascii'), handshakeHash]))
    .digest()
}

function tokenKey (tokenInitiator, tokenResponder) {
  if (tokenInitiator.length !== 32 || tokenResponder.length !== 32) throw new Error('tokens are 32 bytes')
  return Buffer.concat([tokenInitiator, tokenResponder])
}

module.exports = { SIZE, DIR, VERSION, encode, verify, looksLikeProbe, streamAuth, tokenKey }
