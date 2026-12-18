'use strict'
// STUN Binding (RFC 5389), just enough to learn this house's public
// address: a 20-byte request with a random transaction id, and the
// XOR-MAPPED-ADDRESS (or plain MAPPED-ADDRESS) of the answer. Nothing from
// a STUN server is trusted beyond "maybe this is my address": a wrong
// answer only makes a wrong candidate and a failed attempt.

const crypto = require('node:crypto')
const net = require('node:net')

const COOKIE = 0x2112a442
const BINDING_REQUEST = 0x0001
const BINDING_SUCCESS = 0x0101
const ATTR_MAPPED = 0x0001
const ATTR_XOR_MAPPED = 0x0020
const MAX_RESPONSE = 548

function request () {
  const txid = crypto.randomBytes(12)
  const b = Buffer.alloc(20)
  b.writeUInt16BE(BINDING_REQUEST, 0)
  b.writeUInt16BE(0, 2)
  b.writeUInt32BE(COOKIE, 4)
  txid.copy(b, 8)
  return { txid, packet: b }
}

function looksLikeStun (buf) {
  return buf.length >= 20 && buf.length <= MAX_RESPONSE && (buf[0] & 0xc0) === 0 &&
    buf.readUInt32BE(4) === COOKIE
}

// { address, port, family } from a Binding success whose transaction id is
// `txid`, or null for anything else.
function parseResponse (buf, txid) {
  if (!looksLikeStun(buf)) return null
  if (buf.readUInt16BE(0) !== BINDING_SUCCESS) return null
  const len = buf.readUInt16BE(2)
  if (len + 20 !== buf.length || len % 4 !== 0) return null
  if (!crypto.timingSafeEqual(buf.subarray(8, 20), txid)) return null
  let at = 20
  let plain = null
  let xored = null
  while (at + 4 <= buf.length) {
    const type = buf.readUInt16BE(at)
    const alen = buf.readUInt16BE(at + 2)
    const start = at + 4
    if (start + alen > buf.length) return null
    const value = buf.subarray(start, start + alen)
    if (type === ATTR_XOR_MAPPED) xored = decodeAddress(value, true, buf)
    else if (type === ATTR_MAPPED) plain = decodeAddress(value, false, buf)
    at = start + alen + ((4 - (alen % 4)) % 4)
  }
  return xored || plain
}

function decodeAddress (v, xor, msg) {
  if (v.length < 4) return null
  const family = v[1]
  let port = v.readUInt16BE(2)
  if (xor) port ^= COOKIE >>> 16
  if (family === 0x01) {
    if (v.length !== 8) return null
    const raw = Buffer.from(v.subarray(4, 8))
    if (xor) for (let i = 0; i < 4; i++) raw[i] ^= msg[4 + i]
    return { family: 4, address: Array.from(raw).join('.'), port }
  }
  if (family === 0x02) {
    if (v.length !== 20) return null
    const raw = Buffer.from(v.subarray(4, 20))
    if (xor) for (let i = 0; i < 16; i++) raw[i] ^= msg[4 + i]
    const parts = []
    for (let i = 0; i < 16; i += 2) parts.push(raw.readUInt16BE(i).toString(16))
    const address = parts.join(':')
    if (!net.isIPv6(address)) return null
    return { family: 6, address, port }
  }
  return null
}

// A Binding success for `txid` saying `address:port` (tests, and the
// shape a real server answers).
function response (txid, address, port) {
  const v4 = net.isIPv4(address)
  const alen = v4 ? 8 : 20
  const b = Buffer.alloc(20 + 4 + alen)
  b.writeUInt16BE(BINDING_SUCCESS, 0)
  b.writeUInt16BE(4 + alen, 2)
  b.writeUInt32BE(COOKIE, 4)
  txid.copy(b, 8)
  b.writeUInt16BE(ATTR_XOR_MAPPED, 20)
  b.writeUInt16BE(alen, 22)
  b[25] = v4 ? 0x01 : 0x02
  b.writeUInt16BE(port ^ (COOKIE >>> 16), 26)
  if (v4) {
    const parts = address.split('.').map(Number)
    for (let i = 0; i < 4; i++) b[28 + i] = parts[i] ^ b[4 + i]
  } else {
    const raw = ipv6Bytes(address)
    for (let i = 0; i < 16; i++) b[28 + i] = raw[i] ^ b[4 + i]
  }
  return b
}

function ipv6Bytes (address) {
  const [head, tail] = address.split('::')
  const h = head ? head.split(':') : []
  const t = tail !== undefined ? (tail ? tail.split(':') : []) : []
  const fill = tail !== undefined ? 8 - h.length - t.length : 0
  const groups = [...h, ...Array(fill).fill('0'), ...t]
  const out = Buffer.alloc(16)
  groups.forEach((g, i) => out.writeUInt16BE(parseInt(g, 16), i * 2))
  return out
}

module.exports = { request, parseResponse, response, looksLikeStun, ipv6Bytes, COOKIE }
