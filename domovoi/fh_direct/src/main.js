'use strict'
// fh-direct: faster direct connections between friend houses.
//
// Core (Python) decides everything: who may connect, consent, limits, what
// is sent. This helper owns one UDP port and does what core orders, one
// JSON line per order on stdin; it answers on stdout. When stdin closes
// (core went away) it removes its router mapping and stops. It never
// touches the database or the Files folders: it reads only the outbox
// staging folder and writes only the inbox staging folder.

const crypto = require('node:crypto')
const path = require('node:path')
const readline = require('node:readline')
const SecretStream = require('@hyperswarm/secret-stream')

const control = require('./control')
const nat = require('./nat')
const transfer = require('./transfer')
const call = require('./call')
const opus = require('./opus')
const { Endpoint } = require('./link')
const { Router } = require('./upnp')

// What the transfer engine sends through: write() says false when the
// link's buffer is full, and drain() waits until it has emptied (or the
// stream is gone), so a sender never piles up chunks the link can't carry.
function streamTransport (stream) {
  return {
    send: b => stream.write(b),
    drain: () => new Promise(resolve => {
      if (stream.destroyed) return resolve()
      const done = () => {
        stream.off('drain', done)
        stream.off('close', done)
        resolve()
      }
      stream.once('drain', done)
      stream.once('close', done)
    })
  }
}

const VERSION = 1
const DEFAULT_PORT = 6372
// The two staging folders (direct_runtime.py mounts them; the outbox
// read-only).
const OUTBOX = '/var/lib/fh-direct/out'
const INBOX = '/var/lib/fh-direct/in'
const ATTEMPT_TTL_MS = 5 * 60 * 1000
// A call's NAT probe (quick): each STUN server gets this long, not the full
// STUN_WAIT_MS (an answer comes in well under a second; the long wait is
// for a Test's honest "no answer" label), and the router's kind and public
// address are reused for ROUTER_REUSE_MS. Testing found 18-19 s per call:
// upnpc's search, then natpmpc retrying to its 10 s limit, then STUN, one
// after the other.
const QUICK_STUN_MS = 2500
const ROUTER_REUSE_MS = 10 * 60 * 1000
// While a call is live, a share is paced to this (Mbit/s), so the call's
// ~50 kbit/s each way always has room (CALLS.md 4.6).
const CALL_SHARE_MBIT = 4
// At most this many calls at once (CALLS.md 8.4: two for the house).
const CALLS_MAX = 2

class Helper {
  constructor ({ port = DEFAULT_PORT, write, log, router, endpoint, loopbackOk = false, localAddresses, outbox = OUTBOX, inbox = INBOX, codec } = {}) {
    this.port = port
    this.outbox = outbox
    this.inbox = inbox
    this.write = write || (o => process.stdout.write(JSON.stringify(o) + '\n'))
    this.log = log || (m => process.stderr.write(control.redact(m) + '\n'))
    this.router = router || new Router()
    this.ep = endpoint || new Endpoint({ port, log: this.log, loopbackOk, ownAddresses: () => this._own() })
    this.loopbackOk = loopbackOk
    this.localAddresses = localAddresses || (() => nat.localAddresses())
    this.prepared = new Map() // attempt hex -> { keyPair, token, at }
    this.live = new Map() // attempt hex -> { attempt, stream, mux }
    this.bound = false
    // Calls from away (1.6.0): call hex -> { session, attempt hex, codec }.
    // `codec` (tests) makes one codec per call; else Opus, when it loads.
    this.calls = new Map()
    this.publicAddresses = new Set() // from the last NAT probe
    this.newCodec = codec || (() => new opus.OpusCodec())
    this.callsAvailable = codec ? true : opus.available()
  }

  _own () {
    const { lan, ipv6 } = this.localAddresses()
    return [...lan, ...ipv6]
  }

  start () {
    const { ipv6 } = this.localAddresses()
    try {
      this.port = this.ep.bind({ ipv6: ipv6.length > 0 })
      this.bound = true
    } catch (err) {
      this.log('the fast-transfer port could not be opened (in use?)')
    }
  }

  async handle (line) {
    let order
    try {
      order = control.parse(line, { loopbackOk: this.loopbackOk })
    } catch (err) {
      this.log(`an order was refused: ${err.message}`)
      const id = control.idOf(line)
      if (id !== null) this.write({ id, ev: 'failed', reason: 'bad_order' })
      return
    }
    try {
      const out = await this[`_${order.op.replace('-', '_')}`](order)
      if (out) this.write({ id: order.id, ...out })
    } catch (err) {
      this.log(`an order failed: ${err.code || err.message}`)
      this.write({ id: order.id, ev: 'failed', reason: err.code || 'helper_down' })
    }
  }

  async _hello () {
    return { ev: 'hello', version: VERSION, port: this.port, bound: this.bound, calls: this.callsAvailable }
  }

  async _probe_nat (o) {
    const local = this.localAddresses()
    const report = { ev: 'nat-report', port: this.port, port_bound: this.bound, lan: local.lan, ipv6: local.ipv6 }
    report.router = 'off'
    report.mapping_ok = null
    report.external = null
    report.external_port = null
    // A removal asked for while this probe still looks for the router (the
    // caller hung up) means: add nothing.
    const unmaps = this.router.unmaps
    // The router and STUN at the same time: neither needs the other.
    const routerPart = (async () => {
      if (!o.router) return
      const now = Date.now()
      let r
      if (o.quick && this._routerSeen && now - this._routerSeen.at < ROUTER_REUSE_MS) {
        r = this._routerSeen.report
      } else {
        r = await this.router.detect()
        this._routerSeen = { at: now, report: r }
      }
      report.router = r.router
      report.external = r.external
      // Never a port this helper doesn't hold: another program's would be
      // opened to the internet.
      if (o.map && this.bound && r.router !== 'none' && this.router.unmaps === unmaps) {
        const m = await this.router.map(this.port, local.lan[0])
        report.mapping_ok = m.ok
        report.external_port = m.externalPort
        report.mapping_kept = !!m.kept // already forwarded by hand: nothing added
        this.log(m.kept ? 'the router already forwards the port here: left as it is'
          : m.ok ? 'router mapping added'
            : m.taken ? 'the router already forwards the port elsewhere: left as it is'
              : m.unread ? 'the router\'s list of forwards couldn\'t be read: nothing added'
                : 'the router refused a mapping')
      }
    })()
    report.stun = []
    const answers = []
    const stats = { sent: 0 }
    // Both servers at once, each with its own full wait (link.js lookup),
    // or QUICK_STUN_MS for a call. Per server: whether a request went out
    // and how long it waited, so a label says which it came from: "no
    // answer within N ms" or "no lookup sent" (core keeps only name and ok).
    const servers = o.stun.slice(0, 2)
    const infos = servers.map(() => ({ sent: false, ms: 0 }))
    const wait = o.quick ? { waitMs: QUICK_STUN_MS } : {}
    const [got] = await Promise.all([
      Promise.all(servers.map((s, i) => this.bound ? this.ep.lookup(s, { stats, info: infos[i], ...wait }) : null)),
      routerPart
    ])
    servers.forEach((s, i) => {
      const a = got[i]
      report.stun.push({ name: s.name, ok: !!a, sent: infos[i].sent, ms: infos[i].ms })
      this.log(a ? `STUN ${s.name} answered in ${infos[i].ms} ms`
        : infos[i].sent ? `STUN ${s.name} did not answer within ${infos[i].ms} ms`
          : `STUN ${s.name}: no lookup sent`)
      if (a) answers.push(a)
    })
    report.mapped = answers[0] ? { address: answers[0].address, port: answers[0].port } : null
    // The house's public faces, kept for a call's phone check (any port).
    this.publicAddresses = new Set([report.external, report.mapped && report.mapped.address].filter(Boolean))
    // Two servers asked and neither answered: outgoing UDP is blocked here
    // (TRANSPORT.md 5, "This network doesn't allow direct connections"),
    // unless the router took a mapping, which says otherwise.
    report.nat = nat.classify(answers, this.port, local.lan, stats.sent, report.mapping_ok === true)
    const situation = nat.routerSituation(report.external, answers[0] && answers[0].address)
    report.carrier_nat = situation.carrierNat
    report.two_routers = situation.twoRouters
    return report
  }

  async _upnp_unmap (o = {}) {
    // A mapping an earlier helper left (R8M-DIRECT-7): removed by its port.
    if (o.stalePort !== undefined) {
      // Only for a port this helper holds: otherwise another program or a
      // second house on this computer has it, and the mapping is theirs.
      if (!this.bound || o.stalePort !== this.port) {
        this.log('an old router mapping is left alone: this helper does not hold its port')
        return { ev: 'unmapped', ok: false }
      }
      const s = await this.router.unmapStale(o.stalePort, this.localAddresses().lan)
      this.log(s.ok ? 'no old router mapping is left to remove' : 'an old router mapping could not be removed')
      return { ev: 'unmapped', ok: s.ok }
    }
    const r = await this.router.unmap()
    this.log(r.ok ? 'router mapping removed' : 'the router mapping could not be removed')
    return { ev: 'unmapped', ok: r.ok }
  }

  async _prepare (o) {
    const k = o.attempt.toString('hex')
    this._expire()
    if (this.prepared.size >= 8) throw Object.assign(new Error('busy'), { code: 'busy' })
    const keyPair = SecretStream.keyPair()
    const token = crypto.randomBytes(32)
    this.prepared.set(k, { keyPair, token, at: Date.now() })
    return { ev: 'prepared', public_key: Buffer.from(keyPair.publicKey).toString('hex'), token: token.toString('hex') }
  }

  _expire () {
    const now = Date.now()
    for (const [k, p] of this.prepared) {
      if (now - p.at > ATTEMPT_TTL_MS && !this.live.has(k)) this.prepared.delete(k)
    }
  }

  async _attempt (o) {
    const k = o.attempt.toString('hex')
    const p = this.prepared.get(k)
    if (!p) throw Object.assign(new Error('unknown attempt'), { code: 'cancelled' })
    if (!this.bound) throw Object.assign(new Error('port'), { code: 'helper_down' })
    let allowSource = null
    if (o.purpose === 'call') {
      // A phone's candidates (CALLS.md 8.2): never this house, on any port
      // (its LAN and IPv6 addresses, its public and mapped ones). Core
      // checked this; here again.
      const own = new Set([...this._own(), ...this.publicAddresses].map(nat.canonical))
      o.remote = o.remote.filter(c => !own.has(nat.canonical(c.address)))
      // Nothing left to send to: only a dial this house answers can still
      // work (the phone dials the house's open port; core asks for this
      // only when there is one). It sends nothing until a probe proves it.
      const passive = o.step === 'dial' && !o.initiator
      if (!o.remote.length && !passive) return { ev: 'step', ok: false, step: o.step, reason: 'no_packets' }
      // And the address a verified probe came from obeys the same rule
      // before it is answered or becomes the call's pair (#522).
      allowSource = host => nat.usablePhone(host, { loopbackOk: this.loopbackOk }) && !own.has(nat.canonical(host))
    }
    let live = this.live.get(k)
    if (!live) {
      const attempt = this.ep.attempt({
        attemptId: o.attempt,
        initiator: o.initiator,
        keyPair: p.keyPair,
        localToken: p.token,
        remoteToken: o.remoteToken,
        remoteKey: o.remoteKey,
        remote: o.remote,
        psk: o.psk,
        allowSource
      })
      live = { attempt }
      this.live.set(k, live)
    }
    const res = await live.attempt.run(o.step, o.delayMs)
    const refused = live.attempt.refusedSources
    if (refused.rule || refused.limit) {
      this.log(`verified probes not answered: ${refused.rule} by the address rule, ${refused.limit} past the address limit`)
    }
    if (!res.ok) return { ev: 'step', ok: false, step: o.step, reason: res.reason }
    try {
      live.stream = await live.attempt.connect(res.pair)
    } catch (err) {
      return { ev: 'step', ok: false, step: o.step, reason: err.code || 'no_packets' }
    }
    live.mux = new transfer.Mux(streamTransport(live.stream))
    // One message at a time, in order; a damaged link ends the attempt.
    // The backlog is bounded and goes with the link (R8M-DIRECT-2).
    live.inbound = new transfer.InboundQueue(buf => live.mux.onMessage(buf), {
      onEnd: () => this._end(k),
      pause: () => live.stream.pause(),
      resume: () => live.stream.resume()
    })
    live.stream.on('data', m => live.inbound.push(Buffer.from(m)))
    live.stream.on('close', () => this._end(k))
    live.stream.resume()
    this.log(`connected (${o.step}, ${res.pair.kind}${live.attempt.pq ? ', psk mixed in' : ''})`)
    // pq: whether this stream's keys had core's psk mixed in. Core marks the
    // transfer protected only if this is true AND both pq_halfs came over
    // DFH2 sessions (PQ-HYBRID.md 4, step 5).
    return { ev: 'step', ok: true, step: o.step, remote_kind: res.pair.kind, family: res.pair.family, pq: live.attempt.pq }
  }

  // The Test's 4 MB each way: a deterministic payload both sides can
  // check, through the same chunked engine real shares use. Nothing is kept.
  async _test_transfer (o) {
    const k = o.attempt.toString('hex')
    const live = this.live.get(k)
    if (!live || !live.stream) throw Object.assign(new Error('not connected'), { code: 'no_packets' })
    const initiator = live.attempt.initiator
    const seed = role => Buffer.concat([o.attempt, Buffer.from([role ? 1 : 2])])
    const shareOut = transfer.sha256(seed(initiator)).subarray(0, 16)
    const shareIn = transfer.sha256(seed(!initiator)).subarray(0, 16)
    const theirs = transfer.testSource(seed(!initiator), o.bytes)
    const expected = transfer.sha256(await transfer.hashList(theirs))
    const t = streamTransport(live.stream)
    const sender = new transfer.Sender(t, shareOut, transfer.testSource(seed(initiator), o.bytes))
    const receiver = new transfer.Receiver(t, shareIn, expected, transfer.nullSink(), { maxBytes: o.bytes })
    live.mux.add(shareOut, sender)
    live.mux.add(shareIn, receiver)
    const started = Date.now()
    await sender.start()
    let timer
    const deadline = new Promise((resolve, reject) => {
      timer = setTimeout(() => reject(Object.assign(new Error('slow'), { code: 'no_packets' })), 120000)
    })
    try {
      const [sent, got] = await Promise.race([Promise.all([sender.done, receiver.done]), deadline])
      const ms = Date.now() - started
      return { ev: 'tested', sent: o.bytes, received: o.bytes, wire_out: sent.bytes, wire_in: got.bytes, ms, rtt_ms: live.attempt.rttMs() }
    } finally {
      clearTimeout(timer)
    }
  }

  // A share's photos (or files) out, from the outbox: core names this
  // share's own staged files by index; the receiver pulls them one by one.
  async _send_share (o) {
    const live = this._linked(o)
    const items = o.files.map(f => ({ source: transfer.fileSource(path.join(this.outbox, f.name), f.size) }))
    const sid = o.share.toString('hex')
    const sender = new transfer.ShareSender(live.mux, streamTransport(live.stream), o.share, items, {
      // A live call caps the share while it lasts (CALLS.md 4.6).
      mbit: () => (this.calls.size ? Math.min(o.mbit || Infinity, CALL_SHARE_MBIT) : o.mbit),
      // What went out, chunk by chunk: core pauses the share at today's limit.
      onSent: n => this.write({ ev: 'share-sent', share: sid, bytes: n })
    })
    live.mux.add(o.share, sender)
    const hashlist = await sender.start()
    const r = await sender.done
    return { ev: 'shared', share: o.share.toString('hex'), hashlist: hashlist.toString('hex'), bytes: r.bytes }
  }

  // Shares in, into the inbox as .part files. Core lists the shares it has
  // accepted from this friend (the sender moves one per link); events say
  // each verified chunk (the have-list) and each finished item (core then
  // re-hashes it and lands it).
  async _receive_share (o) {
    const live = this._linked(o)
    const t = streamTransport(live.stream)
    const dones = o.shares.map(sh => {
      const sid = sh.share.toString('hex')
      const r = new transfer.ShareReceiver(live.mux, t, sh.share, sh.hashlist, sh.count, {
        skip: sh.skip,
        maxItemBytes: o.maxItemBytes,
        sinkFor: i => transfer.fileSink(path.join(this.inbox, `${sid}-${i}.part`)),
        haveFor: i => transfer.bitsOf(sh.have[i]),
        onIndex: entries => this.write({ ev: 'share-index', share: sid, index: entries.map(e => ({ size: e.size, digest: e.digest.toString('hex') })) }),
        onChunk: (i, chunk) => this.write({ ev: 'share-chunk', share: sid, item: i, chunk }),
        onItem: async (i, entry) => this.write({ ev: 'share-item', share: sid, item: i, size: entry.size })
      })
      live.mux.add(sh.share, r)
      return r.done.then(res => ({ share: sid, bytes: res.bytes, items: res.items }))
    })
    const got = await Promise.race(dones)
    return { ev: 'received', ...got }
  }

  // A call's audio on a connected link (CALLS.md 4.5): from core, 640-byte
  // PCM frames (call-audio) encoded and sent; from the phone, decoded
  // frames back to core as call-pcm events. call-closed says why it ended.
  async _call_open (o) {
    const live = this._linked(o)
    // Call audio rides on keys that are public unless core's psk is mixed in
    // (src/pq.js): never open a call on a link without it (R8M-DIRECT-6).
    if (!live.attempt.pq) throw Object.assign(new Error('no psk'), { code: 'no_psk' })
    const cid = o.call.toString('hex')
    if (!this.callsAvailable) throw Object.assign(new Error('no codec'), { code: 'codec_missing' })
    if (this.calls.has(cid)) throw Object.assign(new Error('open'), { code: 'busy' })
    if (this.calls.size >= CALLS_MAX) throw Object.assign(new Error('busy'), { code: 'busy' })
    const codec = this.newCodec()
    const k = o.attempt.toString('hex')
    const session = new call.CallSession(live.stream, codec, {
      onPcm: frame => this.write({ ev: 'call-pcm', call: cid, pcm: frame.toString('base64') }),
      onReport: r => this.write({ ev: 'call-report', call: cid, loss: r.loss, late: r.late, jitter_ms: r.jitterMs, buffer_ms: r.bufferMs }),
      onEnd: reason => {
        this.calls.delete(cid)
        try { codec.delete && codec.delete() } catch {}
        const c = session.counts
        this.write({ ev: 'call-closed', call: cid, reason, bad: c.bad, decode_errors: c.decodeErrors, fec: c.fec, concealed: c.concealed, silent: c.silent })
        this._end(k)
      }
    })
    this.calls.set(cid, { session, attempt: k })
    live.stream.on('close', () => session.end('link_lost', { tellFar: false }))
    this.log(`call open (${live.attempt.pq ? 'psk mixed in' : 'classical'})`)
    // pq: the call's datagram keys come from the stream's handshake hash, which
    // has core's psk mixed in exactly when this is true (src/pq.js streamKeys;
    // secret-stream derives send() keys from that hash).
    return { ev: 'call-opened', call: cid, pq: live.attempt.pq }
  }

  async _call_audio (o) {
    const c = this.calls.get(o.call.toString('hex'))
    if (c) c.session.pushPcm(o.pcm)
    return null
  }

  async _call_close (o) {
    const c = this.calls.get(o.call.toString('hex'))
    if (c) c.session.end('ended')
    return { ev: 'call-closing', call: o.call.toString('hex') }
  }

  _linked (o) {
    const live = this.live.get(o.attempt.toString('hex'))
    if (!live || !live.stream) throw Object.assign(new Error('not connected'), { code: 'no_packets' })
    return live
  }

  async _cancel (o) {
    this._end(o.attempt.toString('hex'))
    return { ev: 'cancelled' }
  }

  _end (k) {
    const live = this.live.get(k)
    if (live) {
      this.live.delete(k)
      // A call on this link ends with it, telling the far end first.
      for (const c of [...this.calls.values()]) if (c.attempt === k) c.session.end('ended')
      if (live.inbound) live.inbound.stop()
      live.attempt.cancel()
      // A share on this link stops with it (its order answers "cancelled";
      // the have-list keeps what arrived).
      if (live.mux) {
        live.mux.close()
        for (const ep of live.mux.shares.values()) ep.fail(new transfer.TransferError('cancelled', 'the link ended'))
      }
    }
    this.prepared.delete(k)
  }

  async _stop () {
    await this.shutdown()
    return { ev: 'stopped' }
  }

  async shutdown () {
    for (const k of [...this.live.keys()]) this._end(k)
    try { await this.router.unmap() } catch {}
    try { await this.ep.close() } catch {}
  }
}

// Longer than this and the process goes anyway: the router's one-hour lease
// is the backstop. (docker stop waits 10 s before it kills.)
const STOP_DEADLINE_MS = 9000

// The one way out, for a closed stdin, SIGTERM (docker stop: the helper is
// PID 1, which gets no default handler) and SIGINT: remove the router
// mapping, then exit.
function installStop (helper, proc = process) {
  let stopping = null
  const stop = () => {
    if (!stopping) {
      stopping = (async () => {
        const deadline = setTimeout(() => proc.exit(1), STOP_DEADLINE_MS)
        await helper.shutdown()
        clearTimeout(deadline)
        proc.exit(0)
      })()
    }
    return stopping
  }
  proc.on('SIGTERM', stop)
  proc.on('SIGINT', stop)
  return stop
}

function main (argv = process.argv.slice(2)) {
  let port = DEFAULT_PORT
  const i = argv.indexOf('--port')
  if (i >= 0) port = Number(argv[i + 1])
  if (!Number.isInteger(port) || port < 1024 || port > 65535) {
    process.stderr.write('a port from 1024 to 65535 is needed\n')
    process.exit(2)
  }
  const helper = new Helper({ port })
  helper.start()
  const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity })
  rl.on('line', line => { helper.handle(line.slice(0, control.LINE_MAX + 1)) })
  const stop = installStop(helper)
  // Core went away: nothing of this helper outlives it.
  rl.on('close', stop)
  helper.write({ ev: 'ready', version: VERSION, port: helper.port, bound: helper.bound, calls: helper.callsAvailable })
}

if (require.main === module) main()

module.exports = { Helper, installStop, VERSION, DEFAULT_PORT }
