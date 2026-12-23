'use strict'
// One UDP port per house, the direct link between two friend houses, and
// the hole punch that opens it.
//
// The Endpoint owns the port (default 6372/udp): one UDX socket per address
// family. Everything it sends goes through `send()`, which refuses any
// destination that isn't allowed right now (TRANSPORT.md 1.5): a STUN
// server during a lookup, a friend's candidate during a live attempt, or
// the source of a probe whose MAC proved it is that friend. Anything else
// is refused and logged as a bug (without the address).
//
// An Attempt runs one step (dial, dial back, or punch) and, when a pair of
// addresses works in both directions, opens a UDX stream on it with
// secret-stream on top. The remote key must be exactly the one the friend
// sent over Tor for this attempt, and the first message each side sends is
// HMAC(token_a || token_b, I/R || handshakeHash); anything else closes it.
// With a `psk` from core (PQ-HYBRID.md 4), the helper runs the Noise
// handshake itself and mixes psk into secret-stream's keys and hash
// (src/pq.js); the attempt then reports `pq: true`.

const crypto = require('node:crypto')
const dns = require('node:dns').promises
const { EventEmitter } = require('node:events')

const UDX = require('udx-native')
const SecretStream = require('@hyperswarm/secret-stream')

const probe = require('./probe')
const pq = require('./pq')
const stun = require('./stun')
const nat = require('./nat')

const PROBE_EVERY_MS = 50
const PROBE_WINDOW_MS = 10000
const MAX_PROBES = 4000
const MAX_PAIRS = 16
// How many source addresses, besides the candidates it was given, one
// attempt may learn from verified probes (#522). A real peer behind a NAT
// shows one or two.
const MAX_LEARNED = 16
const CHOOSE_AFTER_MS = 250
const STREAM_DEADLINE_MS = 10000
const KEEPALIVE_MS = 15000
const IDLE_MS = 120000
// A STUN lookup: resent on this schedule (RFC 5389's doubling, from 0.5 s),
// an answer to any send accepted for STUN_WAIT_MS from the first.
const STUN_RESEND_MS = [500, 1500, 3500]
const STUN_WAIT_MS = 8000
const KIND_PRIORITY = ['lan', 'ipv6', 'upnp', 'forward', 'stun', 'cached', 'guess', 'reflexive']
const DIAL_KINDS = new Set(['lan', 'ipv6', 'upnp', 'forward', 'cached'])

class LinkError extends Error {
  constructor (code, message) {
    super(message || code)
    this.code = code
  }
}

function addrKey (host, port) {
  return `${host}|${port}`
}

class Endpoint extends EventEmitter {
  // ownAddresses: this machine's own addresses (LAN and IPv6), read when
  // needed, so a candidate that is this helper itself is never probed.
  constructor ({ port, log = () => {}, loopbackOk = false, udx = new UDX(), ownAddresses = () => [] } = {}) {
    super()
    this.port = port
    this.log = log
    this.loopbackOk = loopbackOk
    this.ownAddresses = ownAddresses
    this.udx = udx
    this.sockets = {}
    this.attempts = new Map() // attempt id hex -> Attempt
    this.stunWaits = new Map() // txid hex -> { resolve, host, port }
    this.allowed = new Map() // addrKey -> count of holders
    this.refused = 0
  }

  bind ({ ipv6 = false, host4 = '0.0.0.0', host6 = '::' } = {}) {
    const s4 = this.udx.createSocket()
    s4.bind(this.port, host4)
    if (!this.port) this.port = s4.address().port
    s4.on('message', (buf, rinfo) => this._onMessage(4, buf, rinfo))
    this.sockets[4] = s4
    if (ipv6) {
      try {
        const s6 = this.udx.createSocket({ ipv6Only: true })
        s6.bind(this.port, host6)
        s6.on('message', (buf, rinfo) => this._onMessage(6, buf, rinfo))
        this.sockets[6] = s6
      } catch (err) {
        this.log('the IPv6 side of the port could not be opened')
      }
    }
    return this.port
  }

  async close () {
    for (const a of this.attempts.values()) a.cancel('cancelled')
    await Promise.all(Object.values(this.sockets).map(s => s.close()))
    this.sockets = {}
  }

  allow (host, port) {
    const k = addrKey(host, port)
    this.allowed.set(k, (this.allowed.get(k) || 0) + 1)
    return () => {
      const n = (this.allowed.get(k) || 1) - 1
      if (n > 0) this.allowed.set(k, n)
      else this.allowed.delete(k)
    }
  }

  // Whether host:port is this helper's own port. Two friend houses often
  // have the same LAN address (both 192.168.1.100, say): the friend's LAN
  // candidate is then this helper itself, and its own probes would pass
  // the MAC (both sides hold the same tokens). `own`: the addresses
  // already read (an attempt reads them once, not per probe).
  isSelf (host, port, own = null) {
    if (port !== this.port) return false
    if (host === '::1' || /^127\./.test(host)) return true
    return (own || this.ownAddresses()).includes(host)
  }

  send (family, buf, port, host) {
    const s = this.sockets[family]
    if (!s) return false
    if (!this.allowed.has(addrKey(host, port))) {
      this.refused++
      this.log('BUG: a send to an address that is not allowed right now was refused')
      return false
    }
    if (s.closing) return false
    try {
      s.trySend(buf, port, host)
    } catch {
      return false // not sent: never counted as asked or probed
    }
    return true
  }

  _onMessage (family, buf, rinfo) {
    if (probe.looksLikeProbe(buf)) {
      const a = this.attempts.get(buf.subarray(6, 22).toString('hex'))
      if (a) a._onProbe(family, buf, rinfo)
      return // no live attempt: no answer at all
    }
    if (stun.looksLikeStun(buf)) {
      const w = this.stunWaits.get(buf.subarray(8, 20).toString('hex'))
      if (w && w.host === rinfo.host && w.port === rinfo.port) w.resolve(buf)
    }
    // anything else: ignored, no answer (the port looks closed)
  }

  // One STUN lookup to `server` ({ name, port }): its answer, or null.
  // `stats.sent` counts the lookups whose request actually went out (the
  // name resolved and send() took it), so "nobody answered" can be told
  // from "no DNS" or "nothing was sent".
  // The request is sent again at STUN_RESEND_MS, one transaction id
  // throughout, and an answer to any of the sends counts until
  // `waitMs` after the first: a slow path or a loaded machine only delays
  // the answer, it never turns it into "no answer".
  // `info`, when given, gets { sent, ms }: whether a request went out, and
  // how long the lookup took (for the NAT report's "why").
  async lookup (server, { resolve = dns.lookup, stats = null, info = null, waitMs = STUN_WAIT_MS } = {}) {
    const t0 = Date.now()
    const done = (v, sent) => {
      if (info) Object.assign(info, { sent, ms: Date.now() - t0 })
      return v
    }
    let host
    try {
      host = (await resolve(server.name, { family: 4 })).address
    } catch {
      return done(null, false)
    }
    if (!nat.usable(host, { loopbackOk: this.loopbackOk })) return done(null, false)
    const { txid, packet } = stun.request()
    const key = txid.toString('hex')
    const release = this.allow(host, server.port)
    let sent = false
    const timers = []
    try {
      const answer = await new Promise(resolve => {
        this.stunWaits.set(key, {
          host,
          port: server.port,
          resolve: buf => {
            const parsed = stun.parseResponse(buf, txid)
            if (parsed) resolve(parsed) // anything else: keep waiting
          }
        })
        const fire = () => {
          if (this.send(4, packet, server.port, host) && !sent) {
            sent = true
            if (stats) stats.sent = (stats.sent || 0) + 1
          }
        }
        fire()
        for (const at of STUN_RESEND_MS) if (at < waitMs) timers.push(setTimeout(fire, at))
        timers.push(setTimeout(() => resolve(null), waitMs))
      })
      return done(answer, sent)
    } finally {
      for (const t of timers) clearTimeout(t)
      this.stunWaits.delete(key)
      release()
    }
  }

  attempt (opts) {
    const a = new Attempt(this, opts)
    this.attempts.set(opts.attemptId.toString('hex'), a)
    return a
  }

  _done (attempt) {
    const k = attempt.attemptId.toString('hex')
    if (this.attempts.get(k) === attempt) this.attempts.delete(k)
  }
}

function streamIds (attemptId) {
  let i = attemptId.readUInt32BE(0) || 1
  let r = attemptId.readUInt32BE(4) || 2
  if (i === r) r = (r + 1) >>> 0 || 2
  return { i, r }
}

class Attempt {
  // keyPair: this side's fresh key pair for this attempt (secret-stream's).
  // localToken / remoteToken: each side's 32-byte half.
  // remote: the friend's candidates [{ family, kind, port, address }].
  // psk: core's 32-byte per-attempt secret from the two pq_halfs, or null.
  // allowSource(host, port): in a call, the address rule a verified probe's
  // SOURCE must pass before it is answered or can become the pair; null
  // (friend houses, which may be on the same LAN): any source.
  constructor (endpoint, { attemptId, initiator, keyPair, localToken, remoteToken, remoteKey, remote, psk = null, allowSource = null }) {
    this.ep = endpoint
    this.attemptId = attemptId
    this.initiator = initiator
    this.keyPair = keyPair
    this.remoteKey = remoteKey
    this.key = initiator ? probe.tokenKey(localToken, remoteToken) : probe.tokenKey(remoteToken, localToken)
    this.remote = (remote || []).slice(0, MAX_PAIRS)
    this.psk = psk
    // Whether the stream's keys had psk mixed in (set once connected).
    this.pq = false
    this.sent = 0
    this.releases = []
    this.reflexive = new Set()
    this.allowSource = allowSource
    this.learned = 0
    // Verified probes not answered: by the address rule, or past MAX_LEARNED.
    // Counts only, never an address.
    this.refusedSources = { rule: 0, limit: 0 }
    this.closed = false
    this.stream = null
    this._own = null // this machine's addresses, read once per attempt
  }

  _isSelf (host, port) {
    if (port !== this.ep.port) return false
    if (!this._own) this._own = this.ep.ownAddresses()
    return this.ep.isSelf(host, port, this._own)
  }

  _kindOf (host, port) {
    const c = this.remote.find(x => x.address === host && x.port === port)
    return c ? c.kind : 'reflexive'
  }

  _sendProbe (family, direction, seq, port, host) {
    // A cancelled or finished attempt sends nothing more (a SELECT still
    // queued, a late timer): never a refused send.
    if (this.closed || this.sent >= MAX_PROBES) return false
    this.sent++
    return this.ep.send(family, probe.encode(this.key, direction, this.attemptId, seq), port, host)
  }

  // One step: 'dial' (the initiator dials the responder's reachable
  // addresses), 'dial_back' (the other way round), or 'punch' (both).
  // Resolves { ok: true, pair } or { ok: false, reason }.
  run (step, delayMs = 0) {
    if (this.closed) return Promise.resolve({ ok: false, reason: 'cancelled' })
    const active = step === 'punch' || (step === 'dial') === this.initiator
    const targets = this.remote.filter(c => this.ep.sockets[c.family] &&
      nat.usable(c.address, { loopbackOk: this.ep.loopbackOk }) && !this._isSelf(c.address, c.port) &&
      (step === 'punch' || DIAL_KINDS.has(c.kind)))
    for (const t of targets) this.releases.push(this.ep.allow(t.address, t.port))
    this.confirmed = new Map()
    this._choose = null
    this.passive = !active
    return new Promise(resolve => {
      this._finish = (res) => {
        if (this._settled) return
        this._settled = true
        clearTimeout(this._start)
        clearInterval(this._tick)
        clearTimeout(this._deadline)
        clearTimeout(this._choose)
        this._start = null
        this._tick = null
        this._finish = null
        resolve(res)
      }
      this._settled = false
      let seq = 0
      const start = () => {
        // Cancelled during the go-delay: nothing starts (F-5: a late start
        // ran its probe timer for the helper's life).
        this._start = null
        if (this.closed || this._settled || !this._finish) return
        if (active && targets.length) {
          const fire = () => {
            seq++
            for (const t of targets) this._sendProbe(t.family, probe.DIR.PROBE, seq, t.port, t.address)
          }
          fire()
          this._tick = setInterval(fire, PROBE_EVERY_MS)
        }
        this._deadline = setTimeout(() => this._finish && this._finish({ ok: false, reason: 'no_packets' }), PROBE_WINDOW_MS)
      }
      if (!targets.length && active) return this._finish({ ok: false, reason: 'no_packets' })
      this._start = setTimeout(start, Math.max(0, Math.min(delayMs, 10000)))
    })
  }

  _onProbe (family, buf, rinfo) {
    if (this.closed || !this._finish) return
    if (this._isSelf(rinfo.host, rinfo.port)) return // our own probe, looped back
    const p = probe.verify(this.key, buf)
    if (!p) return // wrong MAC: no answer at all
    if (this.allowSource && !this.allowSource(rinfo.host, rinfo.port)) {
      // A call: the source must pass the same rule as a candidate (#522).
      this.refusedSources.rule++
      return
    }
    const k = addrKey(rinfo.host, rinfo.port)
    if (!this.reflexive.has(k)) {
      if (!this.remote.some(c => c.address === rinfo.host && c.port === rinfo.port)) {
        if (this.learned >= MAX_LEARNED) {
          this.refusedSources.limit++
          return
        }
        this.learned++
      }
      // The MAC proves it is the friend of this attempt: its observed
      // address may be answered (same size as the probe: no amplification).
      this.reflexive.add(k)
      this.releases.push(this.ep.allow(rinfo.host, rinfo.port))
    }
    if (p.direction === probe.DIR.PROBE) {
      this._sendProbe(family, probe.DIR.ANSWER, p.seq, rinfo.port, rinfo.host)
      if (this.initiator && this.passive) this._confirm(family, rinfo)
    } else if (p.direction === probe.DIR.ANSWER) {
      if (this.initiator) this._confirm(family, rinfo)
    } else if (p.direction === probe.DIR.SELECT && !this.initiator) {
      this._finish({ ok: true, pair: { family, host: rinfo.host, port: rinfo.port, kind: this._kindOf(rinfo.host, rinfo.port) } })
    }
  }

  _confirm (family, rinfo) {
    const k = addrKey(rinfo.host, rinfo.port)
    if (this.confirmed.has(k)) return
    this.confirmed.set(k, { family, host: rinfo.host, port: rinfo.port, kind: this._kindOf(rinfo.host, rinfo.port) })
    if (this._choose) return
    this._choose = setTimeout(() => {
      const pairs = [...this.confirmed.values()]
      pairs.sort((a, b) => KIND_PRIORITY.indexOf(a.kind) - KIND_PRIORITY.indexOf(b.kind))
      const pair = pairs[0]
      for (let i = 0; i < 3; i++) {
        setTimeout(() => this._sendProbe(pair.family, probe.DIR.SELECT, i, pair.port, pair.host), i * 50)
      }
      this._finish({ ok: true, pair })
    }, CHOOSE_AFTER_MS)
  }

  // The encrypted stream on the chosen pair. Resolves the secret-stream
  // once both sides proved this attempt; rejects with a LinkError.
  connect (pair) {
    const { i, r } = streamIds(this.attemptId)
    const raw = this.ep.udx.createStream(this.initiator ? i : r)
    raw.connect(this.ep.sockets[pair.family], this.initiator ? r : i, pair.port, pair.host)
    this.raw = raw
    if (this.psk) return this._connectMixed(raw)
    const s = new SecretStream(this.initiator, raw, { keyPair: this.keyPair, keepAlive: KEEPALIVE_MS })
    s.setTimeout(IDLE_MS)
    this.stream = s
    return new Promise((resolve, reject) => {
      let authed = false
      const fail = (code) => {
        clearTimeout(t)
        if (!authed) s.destroy()
        reject(new LinkError(code))
      }
      const t = setTimeout(() => fail('no_packets'), STREAM_DEADLINE_MS)
      s.on('error', () => fail('no_packets'))
      s.on('close', () => { if (!authed) fail('no_packets') })
      s.once('handshake', () => {
        if (!s.remotePublicKey || s.remotePublicKey.length !== 32 ||
            !crypto.timingSafeEqual(Buffer.from(s.remotePublicKey), this.remoteKey)) {
          return fail('wrong_key')
        }
        s.write(probe.streamAuth(this.key, this.initiator, Buffer.from(s.handshakeHash)))
      })
      s.once('data', (first) => {
        const want = probe.streamAuth(this.key, !this.initiator, Buffer.from(s.handshakeHash))
        if (first.length !== 32 || !crypto.timingSafeEqual(Buffer.from(first), want)) return fail('wrong_key')
        authed = true
        clearTimeout(t)
        s.pause() // the caller attaches its reader, then resumes
        resolve(s)
      })
    })
  }

  // connect() with psk mixed in: Noise XX here (the attempt's initiator
  // starts it, as secret-stream would), then secret-stream on the mixed keys
  // and hash' (src/pq.js). Same checks and first frame as connect().
  _connectMixed (raw) {
    return new Promise((resolve, reject) => {
      let s = null
      let authed = false
      const fail = (code) => {
        clearTimeout(t)
        if (!authed) {
          if (s) s.destroy()
          else raw.destroy()
        }
        reject(new LinkError(code))
      }
      const t = setTimeout(() => fail('no_packets'), STREAM_DEADLINE_MS)
      pq.handshake(raw, { noiseInitiator: this.initiator, keyPair: this.keyPair }).then((noise) => {
        if (this.closed) return fail('cancelled')
        if (!noise.remotePublicKey || noise.remotePublicKey.length !== 32 ||
            !crypto.timingSafeEqual(Buffer.from(noise.remotePublicKey), this.remoteKey)) {
          return fail('wrong_key')
        }
        const keys = pq.streamKeys(noise, { initiator: this.initiator, psk: this.psk })
        s = new SecretStream(this.initiator, raw, {
          keepAlive: KEEPALIVE_MS,
          handshake: { ...keys, publicKey: noise.publicKey, remotePublicKey: noise.remotePublicKey },
          data: noise.rest.length ? noise.rest : null
        })
        s.setTimeout(IDLE_MS)
        this.stream = s
        s.on('error', () => fail('no_packets'))
        s.on('close', () => { if (!authed) fail('no_packets') })
        s.once('data', (first) => {
          const want = probe.streamAuth(this.key, !this.initiator, Buffer.from(s.handshakeHash))
          if (first.length !== 32 || !crypto.timingSafeEqual(Buffer.from(first), want)) return fail('wrong_key')
          authed = true
          clearTimeout(t)
          this.pq = true
          s.pause() // the caller attaches its reader, then resumes
          resolve(s)
        })
        // secret-stream is set up already (no 'handshake' event to wait for).
        s.write(probe.streamAuth(this.key, this.initiator, Buffer.from(s.handshakeHash)))
      }, () => fail('no_packets'))
    })
  }

  rttMs () {
    return this.raw ? this.raw.rtt : null
  }

  cancel () {
    if (this.closed) return
    this.closed = true
    if (this._finish) this._finish({ ok: false, reason: 'cancelled' })
    this.close()
  }

  // Every timer this attempt may still hold (for tests and close()).
  _timers () {
    return [this._start, this._tick, this._deadline, this._choose].filter(Boolean)
  }

  close () {
    this.closed = true
    clearTimeout(this._start)
    clearInterval(this._tick)
    clearTimeout(this._deadline)
    clearTimeout(this._choose)
    this._start = this._tick = this._deadline = this._choose = null
    for (const r of this.releases.splice(0)) r()
    if (this.stream) this.stream.destroy()
    this.ep._done(this)
  }
}

module.exports = { Endpoint, Attempt, LinkError, streamIds, PROBE_WINDOW_MS, MAX_PROBES, MAX_LEARNED, KIND_PRIORITY, STUN_WAIT_MS }
