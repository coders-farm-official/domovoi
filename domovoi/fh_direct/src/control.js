'use strict'
// Core's orders, one JSON object per line on stdin, checked field by field
// before anything acts on them; the helper's answers and events, one JSON
// object per line on stdout. Log lines go to stderr and never carry an
// address, a key or a token (`redact` is the backstop).

const net = require('node:net')
const nat = require('./nat')

const LINE_MAX = 64 * 1024
const OPS = new Set(['hello', 'probe-nat', 'upnp-unmap', 'prepare', 'attempt', 'test-transfer', 'cancel', 'stop'])
const STEPS = new Set(['dial', 'dial_back', 'punch'])
const KINDS = new Set(['lan', 'ipv6', 'upnp', 'forward', 'stun', 'guess', 'cached'])
const HOSTNAME = /^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/i

class BadOrder extends Error {}

function hex (v, bytes, what) {
  if (typeof v !== 'string' || v.length !== bytes * 2 || !/^[0-9a-f]+$/.test(v)) throw new BadOrder(what)
  return Buffer.from(v, 'hex')
}

function int (v, lo, hi, what) {
  if (!Number.isInteger(v) || v < lo || v > hi) throw new BadOrder(what)
  return v
}

function candidates (list, { loopbackOk = false } = {}) {
  if (!Array.isArray(list) || list.length > 16) throw new BadOrder('candidates')
  const seen = new Set()
  return list.map(c => {
    if (!c || typeof c !== 'object') throw new BadOrder('candidate')
    const family = int(c.family, 4, 6, 'family')
    if (family !== 4 && family !== 6) throw new BadOrder('family')
    if (!KINDS.has(c.kind)) throw new BadOrder('kind')
    const port = int(c.port, 1, 65535, 'port')
    if (typeof c.address !== 'string' || net.isIP(c.address) !== family ||
        !nat.usable(c.address, { loopbackOk })) throw new BadOrder('address')
    const k = `${c.address}|${port}`
    if (seen.has(k)) throw new BadOrder('duplicate candidate')
    seen.add(k)
    return { family, kind: c.kind, port, address: c.address }
  })
}

function stunList (list) {
  if (!Array.isArray(list) || list.length > 8) throw new BadOrder('stun')
  return list.map(s => {
    if (!s || typeof s.name !== 'string' || !HOSTNAME.test(s.name)) throw new BadOrder('stun name')
    return { name: s.name.toLowerCase(), port: int(s.port, 1, 65535, 'stun port') }
  })
}

// A checked order, or BadOrder.
function parse (line, opts = {}) {
  if (typeof line !== 'string' || line.length > LINE_MAX) throw new BadOrder('size')
  let o
  try {
    o = JSON.parse(line)
  } catch {
    throw new BadOrder('json')
  }
  if (!o || typeof o !== 'object' || Array.isArray(o)) throw new BadOrder('shape')
  const id = int(o.id, 0, 2 ** 31, 'id')
  if (!OPS.has(o.op)) throw new BadOrder('op')
  const out = { id, op: o.op }
  switch (o.op) {
    case 'probe-nat':
      out.stun = stunList(o.stun || [])
      out.router = o.router === true
      out.map = o.map === true
      break
    case 'prepare':
    case 'cancel':
      out.attempt = hex(o.attempt, 16, 'attempt')
      break
    case 'attempt':
      out.attempt = hex(o.attempt, 16, 'attempt')
      if (typeof o.initiator !== 'boolean') throw new BadOrder('initiator')
      out.initiator = o.initiator
      out.remoteKey = hex(o.remote_key, 32, 'remote key')
      out.remoteToken = hex(o.remote_token, 32, 'remote token')
      // PQ-HYBRID.md 4: core's per-attempt secret from the two pq_halfs.
      // Optional: without it the stream is classical (and says so).
      out.psk = o.psk === undefined || o.psk === null ? null : hex(o.psk, 32, 'psk')
      out.remote = candidates(o.remote, opts)
      if (!STEPS.has(o.step)) throw new BadOrder('step')
      out.step = o.step
      out.delayMs = int(o.delay_ms || 0, 0, 10000, 'delay')
      break
    case 'test-transfer':
      out.attempt = hex(o.attempt, 16, 'attempt')
      out.bytes = int(o.bytes, 1, 16 * 1024 * 1024, 'bytes')
      break
  }
  return out
}

const IPV4 = /\b(?:\d{1,3}\.){3}\d{1,3}\b/g
const IPV6 = /\b(?:[0-9a-f]{0,4}:){2,7}[0-9a-f]{0,4}\b/gi
const LONGHEX = /\b[0-9a-f]{32,}\b/gi
// A named secret, in any encoding: `pq_half` / `psk` (any case, `_`, `-` or
// nothing between the words), then `:` or `=`, quoted or not; the value goes
// up to its closing quote or the next separator, so base64 or a short value
// can't slip past LONGHEX.
const SECRET_FIELD = /((?:pq[_-]?halfs?|psk)["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|\[[^\]]*\]|[^\s,;}\]]+)/gi

// The backstop for log lines: addresses, keys, tokens and the post-quantum
// secrets never reach a log.
function redact (text) {
  return String(text).replace(SECRET_FIELD, '$1[secret]').replace(LONGHEX, '[hex]')
    .replace(IPV4, '[address]').replace(IPV6, '[address]')
}

module.exports = { parse, candidates, stunList, redact, BadOrder, LINE_MAX }
