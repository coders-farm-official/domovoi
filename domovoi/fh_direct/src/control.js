'use strict'
// Core's orders, one JSON object per line on stdin, checked field by field
// before anything acts on them; the helper's answers and events, one JSON
// object per line on stdout. Log lines go to stderr and never carry an
// address, a key or a token (`redact` is the backstop).

const net = require('node:net')
const nat = require('./nat')

const LINE_MAX = 64 * 1024
const OPS = new Set(['hello', 'probe-nat', 'upnp-unmap', 'prepare', 'attempt', 'test-transfer', 'send-share',
  'receive-share', 'cancel', 'stop', 'call-open', 'call-audio', 'call-close'])
// A call's PCM frame (src/call.js): 20 ms of 16 kHz mono int16, base64.
const PCM_BYTES = 640
const PCM_B64 = /^[A-Za-z0-9+/]{852}[A-Za-z0-9+/=]{4}$/
// A prepared item in the outbox: <share hex>-<index>.<jpg|png> for photos,
// <share hex>-<index>.bin for files (P3).
const STAGED = /^([0-9a-f]{32})-([0-9]{1,3})\.(jpg|png|bin)$/
const SHARE_ITEMS_MAX = 500
const RECEIVE_SHARES_MAX = 8
const ITEM_BYTES_MAX = 50 * 1024 ** 3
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

function candidates (list, { loopbackOk = false, phone = false } = {}) {
  if (!Array.isArray(list) || list.length > 16) throw new BadOrder('candidates')
  const seen = new Set()
  return list.map(c => {
    if (!c || typeof c !== 'object') throw new BadOrder('candidate')
    const family = int(c.family, 4, 6, 'family')
    if (family !== 4 && family !== 6) throw new BadOrder('family')
    if (!KINDS.has(c.kind)) throw new BadOrder('kind')
    const port = int(c.port, 1, 65535, 'port')
    if (typeof c.address !== 'string' || net.isIP(c.address) !== family ||
        !(phone ? nat.usablePhone : nat.usable)(c.address, { loopbackOk })) throw new BadOrder('address')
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
    case 'upnp-unmap':
      // Optionally the port of a mapping an earlier helper left behind.
      for (const key of Object.keys(o)) if (key !== 'id' && key !== 'op' && key !== 'stale_port') throw new BadOrder('field')
      if (o.stale_port !== undefined) out.stalePort = int(o.stale_port, 1024, 65535, 'stale port')
      break
    case 'probe-nat':
      out.stun = stunList(o.stun || [])
      out.router = o.router === true
      // A call's probe (1.6.0): a short STUN wait and the router as last
      // found (QUICK in main.js); a Test's or a share's: the full one.
      out.quick = o.quick === true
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
      // A call from away (1.6.0): the remote is a phone; its addresses
      // must be globally routable (core filtered them; this is the second
      // check, Security's C3).
      if (o.purpose !== undefined && o.purpose !== 'call') throw new BadOrder('purpose')
      out.purpose = o.purpose === 'call' ? 'call' : null
      out.remote = candidates(o.remote, { ...opts, phone: out.purpose === 'call' })
      if (!STEPS.has(o.step)) throw new BadOrder('step')
      out.step = o.step
      out.delayMs = int(o.delay_ms || 0, 0, 10000, 'delay')
      break
    case 'test-transfer':
      out.attempt = hex(o.attempt, 16, 'attempt')
      out.bytes = int(o.bytes, 1, 16 * 1024 * 1024, 'bytes')
      break
    case 'send-share': {
      out.attempt = hex(o.attempt, 16, 'attempt')
      out.share = hex(o.share, 16, 'share')
      if (!Array.isArray(o.files) || !o.files.length || o.files.length > SHARE_ITEMS_MAX) throw new BadOrder('files')
      const want = out.share.toString('hex')
      out.files = o.files.map((f, i) => {
        const m = f && typeof f.name === 'string' ? STAGED.exec(f.name) : null
        // Only this share's own staged files, by their index, in order: no
        // path ever comes from an order.
        if (!m || m[1] !== want || Number(m[2]) !== i) throw new BadOrder('file name')
        return { name: f.name, size: int(f.size, 0, ITEM_BYTES_MAX, 'file size') }
      })
      // The household's speed cap ("use at most N Mbit/s"), or none.
      out.mbit = o.mbit === undefined || o.mbit === null ? null : int(o.mbit, 1, 100000, 'mbit')
      break
    }
    case 'call-open':
      out.attempt = hex(o.attempt, 16, 'attempt')
      out.call = hex(o.call, 16, 'call')
      break
    case 'call-audio':
      out.call = hex(o.call, 16, 'call')
      if (typeof o.pcm !== 'string' || !PCM_B64.test(o.pcm)) throw new BadOrder('pcm')
      out.pcm = Buffer.from(o.pcm, 'base64')
      if (out.pcm.length !== PCM_BYTES) throw new BadOrder('pcm size')
      break
    case 'call-close':
      out.call = hex(o.call, 16, 'call')
      break
    case 'receive-share':
      out.attempt = hex(o.attempt, 16, 'attempt')
      if (!Array.isArray(o.shares) || !o.shares.length || o.shares.length > RECEIVE_SHARES_MAX) throw new BadOrder('shares')
      out.maxItemBytes = int(o.max_item_bytes, 1, ITEM_BYTES_MAX, 'max item bytes')
      out.shares = o.shares.map(sh => {
        if (!sh || typeof sh !== 'object') throw new BadOrder('share')
        const count = int(sh.count, 1, SHARE_ITEMS_MAX, 'count')
        const skip = Array.isArray(sh.skip) ? sh.skip.map(i => int(i, 0, count - 1, 'skip')) : []
        const have = {}
        for (const [k, v] of Object.entries(sh.have || {})) {
          const i = int(Number(k), 0, count - 1, 'have index')
          if (typeof v !== 'string' || v.length > 20000 || !/^[A-Za-z0-9+/=]*$/.test(v)) throw new BadOrder('have')
          have[i] = Buffer.from(v, 'base64')
        }
        return { share: hex(sh.share, 16, 'share'), hashlist: hex(sh.hashlist, 32, 'hashlist'), count, skip: new Set(skip), have }
      })
      break
  }
  return out
}

// The id of an order that was refused, when it can still be read, so the core
// is answered instead of waiting out its timeout (R8M-DIRECT-5).
function idOf (line) {
  if (typeof line !== 'string') return null
  let id = null
  if (line.length <= LINE_MAX) {
    try {
      const o = JSON.parse(line)
      id = o && typeof o === 'object' ? o.id : null
    } catch {}
  } else {
    // Too long to read whole (it was cut): core writes the id first.
    const m = /^\{\s*"id"\s*:\s*(\d{1,10})\s*,/.exec(line.slice(0, 64))
    id = m ? Number(m[1]) : null
  }
  return Number.isSafeInteger(id) && id >= 0 && id <= 2 ** 31 ? id : null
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

module.exports = { parse, idOf, candidates, stunList, redact, BadOrder, LINE_MAX, STAGED, PCM_BYTES }
