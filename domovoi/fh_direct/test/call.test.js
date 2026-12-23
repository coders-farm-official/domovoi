'use strict'
// Calls from away (src/call.js, src/opus.js, the helper's call orders):
// the datagram header and its refusals, the replay guard, the jitter
// buffer, a call session's bounds (bad messages, decoder errors, the
// packets-a-second cap, a quiet link), the Opus loader and round trip when
// libopus is vendored, and a real call between two helpers on loopback.

const test = require('node:test')
const assert = require('node:assert/strict')
const crypto = require('node:crypto')
const { EventEmitter } = require('node:events')

const call = require('../src/call')
const opus = require('../src/opus')
const nat = require('../src/nat')
const control = require('../src/control')
const transfer = require('../src/transfer')
const { Helper } = require('../src/main')

const { KIND, PCM_BYTES } = call

// A codec that needs no libopus: the "packet" is the frame's first byte,
// decoded back to a frame filled with it.
function fakeCodec ({ throwOn = null } = {}) {
  return {
    encode: pcm => Buffer.from([pcm[0], 0x55]),
    decode: pkt => {
      if (throwOn !== null && pkt[0] === throwOn) throw new Error('corrupted stream')
      return Buffer.alloc(PCM_BYTES, pkt[0])
    },
    delete () {}
  }
}

// One end of a link: send() lands as 'message' on the other end.
function linkPair () {
  const a = new EventEmitter()
  const b = new EventEmitter()
  a.sent = []
  b.sent = []
  a.send = m => { a.sent.push(m); setImmediate(() => b.emit('message', m)) }
  b.send = m => { b.sent.push(m); setImmediate(() => a.emit('message', m)) }
  return [a, b]
}

// One message's trip over linkPair (the far end's 'message' runs).
function settle () {
  return new Promise(resolve => setImmediate(resolve))
}

function clock (t = 1000) {
  const c = () => c.t
  c.t = t
  return c
}

test('the header round-trips, and every wrong shape is refused', () => {
  const m = call.encode(KIND.AUDIO, 7, 320, Buffer.from([1, 2, 3]))
  assert.deepEqual({ ...call.parse(m), body: [...call.parse(m).body] }, { kind: 1, seq: 7, ts: 320, body: [1, 2, 3] })
  const r = call.encode(KIND.REPORT, 1, 0, call.report({ loss: 3.4, late: 1, jitterMs: 12, bufferMs: 80 }))
  assert.deepEqual(call.parseReport(call.parse(r).body), { loss: 3, late: 1, jitterMs: 12, bufferMs: 80 })
  const bad = [
    Buffer.alloc(5), // short
    Buffer.concat([Buffer.from([2, 1]), Buffer.alloc(8), Buffer.from([1])]), // cver
    call.encode(9, 1), // kind
    call.encode(KIND.AUDIO, 1), // empty audio
    call.encode(KIND.AUDIO, 1, 0, Buffer.alloc(call.BODY_MAX + 1)), // too big
    call.encode(KIND.REPORT, 1, 0, Buffer.alloc(5)),
    call.encode(KIND.KEEPALIVE, 1, 0, Buffer.alloc(1)),
    call.encode(KIND.BYE, 1, 0, Buffer.alloc(2))
  ]
  for (const b of bad) assert.throws(() => call.parse(b), call.CallBad)
})

test('the replay guard: a repeat or one too far behind is dropped', () => {
  const g = new call.SeqGuard()
  assert.equal(g.accept(10), true)
  assert.equal(g.accept(10), false)
  assert.equal(g.accept(8), true)
  assert.equal(g.accept(8), false)
  assert.equal(g.accept(100), true)
  assert.equal(g.accept(100 - call.SEQ_WINDOW), false)
  assert.equal(g.accept(99), true)
  assert.ok(g.seen.size <= call.SEQ_WINDOW)
})

test('the jitter buffer fills, plays in order, marks a lost packet, drops a late one', () => {
  const now = clock()
  const j = new call.JitterBuffer({ now })
  const push = (n) => { j.push(n * 320, Buffer.from([n])); now.t += 20 }
  push(0)
  assert.equal(j.pop(), undefined) // filling to 80 ms
  push(1); push(3); push(4)
  assert.deepEqual([...j.pop()], [0])
  assert.deepEqual([...j.pop()], [1])
  assert.equal(j.pop(), null) // 2 never came
  assert.equal(j.push(640, Buffer.from([2])), false) // after its turn
  assert.deepEqual([...j.pop()], [3])
  assert.equal(j.counts.lost, 1)
  assert.equal(j.counts.late, 1)
  assert.ok(j.targetMs >= call.JITTER_MIN_MS && j.targetMs <= call.JITTER_MAX_MS)
})

test('the jitter buffer never runs far past its depth: the oldest go', () => {
  const j = new call.JitterBuffer({ now: clock() })
  for (let n = 0; n < 500; n++) j.push(n * 320, Buffer.from([n & 0xff]))
  assert.ok(j.bufferedMs <= j.targetMs + call.JITTER_SLACK_MS, String(j.bufferedMs))
  assert.ok(j.counts.dropped > 0)
  // What's left is the newest, in order.
  const out = []
  for (let i = 0; i < 20; i++) { const b = j.pop(); if (b) out.push(b[0]) }
  assert.deepEqual(out, [...out].sort((x, y) => x - y))
  assert.equal(out.at(-1), 499 & 0xff)
})

test('a far end whose clock runs a little fast settles at the depth, not the cap', () => {
  // 50.5 packets a second against 50 played: before, the buffer crept to
  // its 400 ms cap and stayed there.
  const now = clock()
  const j = new call.JitterBuffer({ now })
  let ts = 0
  let sent = 0
  for (let ms = 0; ms < 60000; ms += 1) {
    now.t = 1000 + ms
    while (sent < (ms * 50.5) / 1000) { j.push(ts, Buffer.from([1])); ts += 320; sent += 1 }
    if (ms % 20 === 0) j.pop()
  }
  assert.ok(j.bufferedMs <= j.targetMs + call.JITTER_SLACK_MS, String(j.bufferedMs))
  assert.ok(j.bufferedMs < 200, String(j.bufferedMs))
})

test('reports and keepalives between audio leave no hole in the play-out', async () => {
  const [la, lb] = linkPair()
  const got = []
  const a = new call.CallSession(la, fakeCodec(), { onPcm: () => {}, onEnd: () => {}, timers: false })
  const b = new call.CallSession(lb, fakeCodec(), { onPcm: f => got.push(f), onEnd: () => {}, timers: false })
  for (let i = 1; i <= 30; i++) {
    a.pushPcm(Buffer.alloc(PCM_BYTES, i))
    if (i % 5 === 0) a.sendReport()
    if (i % 7 === 0) a._send(KIND.KEEPALIVE, 0)
    await settle()
    b.tick()
  }
  for (let i = 0; i < 10; i++) b.tick()
  assert.equal(b.jitter.counts.lost, 0)
  assert.ok(got.length >= 20)
  assert.deepEqual(got.map(f => f[0]), got.map((_, i) => i + 1)) // no silent frame in between
  a.end('ended')
  b.end('ended')
})

test('the audio clock moves on a frame the encoder skipped (DTX): the gap is in place', async () => {
  const [la, lb] = linkPair()
  const got = []
  const quiet = { encode: pcm => (pcm[0] === 3 ? Buffer.alloc(0) : Buffer.from([pcm[0]])), decode: p => Buffer.alloc(PCM_BYTES, p[0]) }
  const a = new call.CallSession(la, quiet, { onPcm: () => {}, onEnd: () => {}, timers: false })
  const b = new call.CallSession(lb, fakeCodec(), { onPcm: f => got.push(f), onEnd: () => {}, timers: false })
  for (let i = 1; i <= 8; i++) { a.pushPcm(Buffer.alloc(PCM_BYTES, i)); await settle(); b.tick() }
  for (let i = 0; i < 8; i++) b.tick()
  assert.deepEqual(got.slice(0, 5).map(f => f[0]), [1, 2, 0, 4, 5])
  a.end('ended')
  b.end('ended')
})

test('a jump of the far end clock starts the buffer again', () => {
  const j = new call.JitterBuffer({ now: clock() })
  for (let n = 0; n < 5; n++) j.push(n * 320, Buffer.from([1]))
  j.push(5000 * 320, Buffer.from([2]))
  assert.equal(j.next, 5000)
  assert.equal(j.packets.size, 1)
  // A wrap of the u32 clock (after ~74 h) is a jump too, not "late".
  const w = new call.JitterBuffer({ now: clock() })
  w.push(0xFFFFFFFF - 319, Buffer.from([1]))
  assert.equal(w.push(0, Buffer.from([2])), true)
  assert.equal(w.counts.late, 0)
})

test('a call session: frames out, frames in, in order, through the codec', async () => {
  const [la, lb] = linkPair()
  const got = []
  const a = new call.CallSession(la, fakeCodec(), { onPcm: () => {}, onEnd: () => {}, timers: false })
  const b = new call.CallSession(lb, fakeCodec(), { onPcm: f => got.push(f), onEnd: () => {}, timers: false })
  for (let i = 1; i <= 6; i++) { assert.equal(a.pushPcm(Buffer.alloc(PCM_BYTES, i)), true); await settle(); b.tick() }
  assert.equal(a.pushPcm(Buffer.alloc(100)), false) // only 640-byte frames
  for (let i = 0; i < 6; i++) b.tick()
  assert.ok(got.length >= 2)
  assert.deepEqual(got.map(f => f[0]), got.map((_, i) => i + 1))
  for (const f of got) assert.equal(f.length, PCM_BYTES)
  a.end('ended')
  b.end('ended')
})

test('a decoder error never escapes: the packet plays as silence and is counted', async () => {
  const [la, lb] = linkPair()
  const got = []
  const a = new call.CallSession(la, fakeCodec(), { onPcm: () => {}, onEnd: () => {}, timers: false })
  const b = new call.CallSession(lb, fakeCodec({ throwOn: 2 }), { onPcm: f => got.push(f), onEnd: () => {}, timers: false })
  for (let i = 1; i <= 5; i++) { a.pushPcm(Buffer.alloc(PCM_BYTES, i)); await settle(); b.tick() }
  for (let i = 0; i < 5; i++) b.tick()
  assert.equal(b.counts.decodeErrors, 1)
  assert.equal(b.ended, false)
  const second = got[1]
  assert.ok(second.equals(Buffer.alloc(PCM_BYTES)))
  // A codec answering the wrong size is the same.
  const odd = new call.CallSession(new EventEmitter(), { encode: () => Buffer.from([1]), decode: () => Buffer.alloc(10) },
    { onPcm: f => got.push(f), onEnd: () => {}, timers: false })
  odd.jitter.push(0, Buffer.from([1])); odd.jitter.push(320, Buffer.from([1]))
  odd.jitter.push(640, Buffer.from([1])); odd.jitter.push(960, Buffer.from([1]))
  odd.tick()
  assert.equal(odd.counts.decodeErrors, 1)
})

test('50 bad messages end the call as damaged', () => {
  const link = new EventEmitter()
  link.send = () => {}
  const ends = []
  const s = new call.CallSession(link, fakeCodec(), { onPcm: () => {}, onEnd: r => ends.push(r), now: clock(), timers: false })
  for (let i = 0; i < call.BAD_MAX - 1; i++) link.emit('message', Buffer.from('nonsense'))
  assert.deepEqual(ends, [])
  link.emit('message', Buffer.alloc(3))
  assert.deepEqual(ends, ['damaged'])
  assert.equal(s.counts.bad, call.BAD_MAX)
})

test('more than the packets-a-second cap is dropped unread', () => {
  const link = new EventEmitter()
  link.send = () => {}
  const now = clock()
  const s = new call.CallSession(link, fakeCodec(), { onPcm: () => {}, onEnd: () => {}, now, timers: false })
  for (let i = 0; i < 300; i++) link.emit('message', call.encode(KIND.KEEPALIVE, i))
  assert.equal(s.counts.received, call.PACKETS_PER_SEC_MAX)
  assert.equal(s.counts.overRate, 300 - call.PACKETS_PER_SEC_MAX)
  now.t += 1000
  link.emit('message', call.encode(KIND.KEEPALIVE, 999))
  assert.equal(s.counts.received, call.PACKETS_PER_SEC_MAX + 1)
})

test('keepalives go out on a quiet line; ten silent seconds end it as link_lost', () => {
  const link = new EventEmitter()
  const sent = []
  link.send = m => sent.push(call.parse(m))
  const now = clock()
  const ends = []
  const s = new call.CallSession(link, fakeCodec(), { onPcm: () => {}, onEnd: r => ends.push(r), now, timers: false })
  now.t += call.KEEPALIVE_MS
  s.housekeeping()
  assert.equal(sent.at(-1).kind, KIND.KEEPALIVE)
  s.sendReport()
  assert.equal(sent.at(-1).kind, KIND.REPORT)
  now.t += call.LINK_LOST_MS
  s.housekeeping()
  assert.deepEqual(ends, ['link_lost'])
  assert.notEqual(sent.at(-1).kind, KIND.BYE) // nobody to tell
})

test('a bye from the far end ends it; ending here sends one', () => {
  const [la, lb] = linkPair()
  const ends = []
  const a = new call.CallSession(la, fakeCodec(), { onPcm: () => {}, onEnd: r => ends.push(['a', r]), timers: false })
  const b = new call.CallSession(lb, fakeCodec(), { onPcm: () => {}, onEnd: r => ends.push(['b', r]), timers: false })
  a.end('ended')
  assert.equal(call.parse(la.sent.at(-1)).kind, KIND.BYE)
  return new Promise(resolve => setImmediate(() => {
    assert.deepEqual(ends, [['a', 'ended'], ['b', 'ended']])
    assert.equal(b.ended, true)
    resolve()
  }))
})

test('a phone candidate must be globally routable', () => {
  for (const ok of ['8.8.8.8', '2a00:1450:4001:80b::200e']) assert.equal(nat.usablePhone(ok), true, ok)
  for (const no of ['10.0.0.1', '192.168.1.2', '172.16.0.1', '100.64.0.1', '127.0.0.1', '169.254.1.1',
    '192.0.2.1', '198.51.100.1', '203.0.113.1', '198.18.0.1', '0.0.0.0', '224.0.0.1', '255.255.255.255',
    'fe80::1', 'fd00::1', '::1', '2001:db8::1', '::ffff:8.8.8.8',
    // Tunnels and translators that can carry a private IPv4 address.
    '2001:0:4136:e378:8000:63bf:3fff:fdd2', '2002:c0a8:0101::1', '64:ff9b::7f00:1', '64:ff9b::c0a8:101',
    '64:ff9b:1::a00:1']) {
    assert.equal(nat.usablePhone(no), false, no)
  }
  assert.equal(nat.usablePhone('127.0.0.1', { loopbackOk: true }), true)
  const order = (address) => JSON.stringify({
    id: 1, op: 'attempt', attempt: 'ab'.repeat(16), initiator: false, remote_key: 'cd'.repeat(32),
    remote_token: 'ef'.repeat(32), remote: [{ family: 4, kind: 'stun', address, port: 4000 }], step: 'punch', delay_ms: 0, purpose: 'call'
  })
  assert.throws(() => control.parse(order('192.168.1.2')), control.BadOrder)
  assert.equal(control.parse(order('8.8.8.8')).purpose, 'call')
  // The same private address is fine for a friend house (a shared LAN).
  assert.equal(control.parse(order('192.168.1.2').replace(',"purpose":"call"', '')).purpose, null)
  assert.throws(() => control.parse(order('8.8.8.8').replace('"call"', '"other"')), control.BadOrder)
})

test('call orders: a frame must be exactly 640 bytes of base64', () => {
  const o = (pcm) => JSON.stringify({ id: 1, op: 'call-audio', call: 'ab'.repeat(16), pcm })
  assert.equal(control.parse(o(Buffer.alloc(PCM_BYTES, 7).toString('base64'))).pcm.length, PCM_BYTES)
  assert.throws(() => control.parse(o(Buffer.alloc(PCM_BYTES - 2).toString('base64'))), control.BadOrder)
  assert.throws(() => control.parse(o('!'.repeat(856))), control.BadOrder)
  assert.throws(() => control.parse(JSON.stringify({ id: 1, op: 'call-open', attempt: 'ab', call: 'ab'.repeat(16) })), control.BadOrder)
})

test('a share is paced to the call cap while a call is live', async () => {
  let live = false
  let t = 0
  let slept = 0
  const take = transfer.pacer(() => (live ? 4 : null), { now: () => t, sleep: async ms => { slept += ms; t += ms } })
  for (let i = 0; i < 10; i++) await take(1024 * 1024)
  assert.equal(slept, 0)
  live = true
  for (let i = 0; i < 10; i++) await take(1024 * 1024)
  assert.ok(slept > 10000, String(slept)) // ~10 MB at 4 Mbit/s is ~20 s
})

test('Opus round trip: 640 bytes in, a small packet, 640 bytes out', { skip: !opus.available() && 'opus is not vendored here' }, () => {
  const c = new opus.OpusCodec()
  try {
    const pcm = Buffer.alloc(PCM_BYTES)
    for (let i = 0; i < 320; i++) pcm.writeInt16LE(Math.round(8000 * Math.sin(i / 5)), i * 2)
    let packet
    for (let i = 0; i < 5; i++) packet = c.encode(pcm)
    assert.ok(packet.length > 0 && packet.length <= call.BODY_MAX)
    assert.equal(c.decode(packet).length, PCM_BYTES)
    assert.throws(() => c.encode(Buffer.alloc(100)))
    // A malformed packet either throws (CallSession counts it) or decodes
    // to a full frame; it never takes the process down.
    for (const junk of [Buffer.from([0xff, 0xff, 0xff]), crypto.randomBytes(400), Buffer.from([0x0b])]) {
      try { assert.equal(c.decode(junk).length, PCM_BYTES) } catch (err) { assert.ok(err instanceof Error) }
    }
  } finally {
    c.delete()
  }
})

// Two helpers on loopback, a real secret-stream link, the call orders.
const noRouter = { detect: async () => ({ router: 'none', external: null }), map: async () => ({ ok: false }), unmap: async () => ({ ok: true }) }

function helper () {
  const out = []
  const h = new Helper({
    port: 0, write: o => out.push(o), log: () => {}, router: noRouter, loopbackOk: true,
    localAddresses: () => ({ lan: [], ipv6: [] }), codec: () => fakeCodec()
  })
  h.start()
  h.out = out
  h.call = async (o) => {
    await h.handle(JSON.stringify(o))
    return out.filter(x => x.id === o.id).at(-1)
  }
  return h
}

test('a call between two helpers: audio both ways, then a bye ends both', { timeout: 60000 }, async () => {
  const a = helper()
  const b = helper()
  try {
    const attempt = crypto.randomBytes(16).toString('hex')
    const cid = crypto.randomBytes(16).toString('hex')
    const pa = await a.call({ id: 1, op: 'prepare', attempt })
    const pb = await b.call({ id: 1, op: 'prepare', attempt })
    const cand = h => [{ family: 4, kind: 'stun', port: h.port, address: '127.0.0.1' }]
    const psk = crypto.randomBytes(32).toString('hex')
    const [ra, rb] = await Promise.all([
      a.call({ id: 2, op: 'attempt', attempt, initiator: true, remote_key: pb.public_key, remote_token: pb.token, remote: cand(b), step: 'punch', delay_ms: 0, purpose: 'call', psk }),
      b.call({ id: 2, op: 'attempt', attempt, initiator: false, remote_key: pa.public_key, remote_token: pa.token, remote: cand(a), step: 'punch', delay_ms: 0, purpose: 'call', psk })
    ])
    assert.equal(ra.ok, true, JSON.stringify(ra))
    assert.equal(rb.ok, true, JSON.stringify(rb))
    const oa = await a.call({ id: 3, op: 'call-open', attempt, call: cid })
    const ob = await b.call({ id: 3, op: 'call-open', attempt, call: cid })
    assert.equal(oa.ev, 'call-opened', JSON.stringify(oa))
    assert.equal(oa.pq, true)
    assert.equal(ob.ev, 'call-opened')
    assert.equal((await a.call({ id: 4, op: 'call-open', attempt, call: cid })).reason, 'busy')
    for (let i = 1; i <= 20; i++) {
      await a.handle(JSON.stringify({ id: 5, op: 'call-audio', call: cid, pcm: Buffer.alloc(PCM_BYTES, i).toString('base64') }))
      await b.handle(JSON.stringify({ id: 5, op: 'call-audio', call: cid, pcm: Buffer.alloc(PCM_BYTES, 100 + i).toString('base64') }))
      await new Promise(resolve => setTimeout(resolve, 20))
    }
    await new Promise(resolve => setTimeout(resolve, 300))
    const heard = (h) => h.out.filter(x => x.ev === 'call-pcm' && x.call === cid).map(x => Buffer.from(x.pcm, 'base64'))
    const atB = heard(b).filter(f => f[0] !== 0)
    const atA = heard(a).filter(f => f[0] !== 0)
    assert.ok(atB.length >= 10, `b heard ${atB.length}`)
    assert.ok(atA.length >= 10, `a heard ${atA.length}`)
    assert.equal(atB[0][0], 1)
    assert.equal(atA[0][0], 101)
    for (const f of atB) assert.equal(f.length, PCM_BYTES)
    await a.call({ id: 6, op: 'call-close', call: cid })
    await new Promise(resolve => setTimeout(resolve, 300))
    assert.deepEqual(a.out.filter(x => x.ev === 'call-closed').map(x => x.reason), ['ended'])
    assert.deepEqual(b.out.filter(x => x.ev === 'call-closed').map(x => x.reason), ['ended'])
    assert.equal(a.calls.size, 0)
    assert.equal(b.calls.size, 0)
  } finally {
    await a.shutdown()
    await b.shutdown()
  }
})

test('call-open without a link, or with no codec, is refused', async () => {
  const h = new Helper({ port: 0, write: () => {}, log: () => {}, router: noRouter, loopbackOk: true, localAddresses: () => ({ lan: [], ipv6: [] }), codec: () => fakeCodec() })
  const out = []
  h.write = o => out.push(o)
  await h.handle(JSON.stringify({ id: 1, op: 'call-open', attempt: 'ab'.repeat(16), call: 'cd'.repeat(16) }))
  assert.equal(out.at(-1).ev, 'failed')
  assert.equal(out.at(-1).reason, 'no_packets')
  // Audio for a call that isn't open is dropped quietly.
  await h.handle(JSON.stringify({ id: 2, op: 'call-audio', call: 'cd'.repeat(16), pcm: Buffer.alloc(PCM_BYTES).toString('base64') }))
  assert.equal(out.length, 1)
  await h.shutdown()
})

test('a call attempt never aims at this house, on any port (its own and its public addresses)', async () => {
  const out = []
  const h = new Helper({
    port: 0, write: o => out.push(o), log: () => {}, router: noRouter, loopbackOk: true,
    localAddresses: () => ({ lan: ['192.168.1.5'], ipv6: ['2a00:1450:4001::5'] }), codec: () => fakeCodec()
  })
  h.start()
  try {
    h.publicAddresses = new Set(['8.8.4.4'])
    const attempt = crypto.randomBytes(16).toString('hex')
    await h.handle(JSON.stringify({ id: 1, op: 'prepare', attempt }))
    const order = (remote) => JSON.stringify({
      id: 2, op: 'attempt', attempt, initiator: false, remote_key: 'cd'.repeat(32), remote_token: 'ef'.repeat(32),
      remote, step: 'punch', delay_ms: 0, purpose: 'call'
    })
    await h.handle(order([{ family: 4, kind: 'stun', address: '8.8.4.4', port: 1234 },
      { family: 6, kind: 'ipv6', address: '2a00:1450:4001::5', port: 999 }]))
    const r = out.find(x => x.id === 2)
    assert.equal(r.ok, false)
    assert.equal(r.reason, 'no_packets')
    assert.equal(h.live.size, 0) // no attempt was even made
  } finally {
    await h.shutdown()
  }
})

// The helper runs as `node --disallow-code-generation-from-strings`
// (Dockerfile.fh-direct). opusscript's Emscripten glue failed there
// (EvalError); our loader (src/opus.js) must not: this proves it loads and
// round-trips under that flag, in a child started exactly so, and that the
// flag really is in force there.
test('Opus loads and round-trips under the helper\'s --disallow-code-generation-from-strings',
  { skip: !opus.available() && 'opus is not vendored here', timeout: 30000 }, () => {
    const { spawnSync } = require('node:child_process')
    const path = require('node:path')
    const src = path.resolve(__dirname, '..', 'src')
    const script = `
      let evalBlocked = false
      try { eval('1') } catch (e) { evalBlocked = e instanceof EvalError }
      const opus = require(${JSON.stringify(path.join(src, 'opus.js'))})
      const { Helper } = require(${JSON.stringify(path.join(src, 'main.js'))})
      const c = new opus.OpusCodec()
      const pcm = Buffer.alloc(opus.PCM_BYTES)
      for (let i = 0; i < 320; i++) pcm.writeInt16LE(Math.round(8000 * Math.sin(i / 5)), i * 2)
      let packet
      for (let i = 0; i < 5; i++) packet = c.encode(pcm)
      const back = c.decode(packet)
      c.delete()
      const h = new Helper({ port: 0, write: () => {}, log: () => {} })
      process.stdout.write(JSON.stringify({ evalBlocked, packet: packet.length, back: back.length, calls: h.callsAvailable,
        version: opus.versionInfo() }))
      process.exit(0)
    `
    const r = spawnSync(process.execPath, ['--disallow-code-generation-from-strings', '-e', script],
      { encoding: 'utf8', timeout: 25000 })
    assert.equal(r.status, 0, r.stderr)
    const got = JSON.parse(r.stdout)
    assert.equal(got.evalBlocked, true) // the flag is on in the child
    assert.ok(got.packet > 0 && got.packet <= call.BODY_MAX, JSON.stringify(got))
    assert.equal(got.back, PCM_BYTES)
    assert.equal(got.calls, true) // the helper says it can carry calls
    console.log(`  the vendored codec: ${got.version.version} (read from: ${got.version.how})`)
  })

// The loader (src/opus.js): our own, over a plain libopus .wasm.
const WASM_HEADER = [0x00, 0x61, 0x73, 0x6d, 0x01, 0x00, 0x00, 0x00]

test('libopus\'s version is read from its export, else from the module\'s own bytes', () => {
  const memory = new WebAssembly.Memory({ initial: 1 })
  const heap = new Uint8Array(memory.buffer)
  heap.set(Buffer.from('libopus 1.5.2\0'), 64)
  assert.deepEqual(opus.versionInfo(() => ({ memory, opus_get_version_string: () => 64 })),
    { version: 'libopus 1.5.2', how: 'export' })
  const bytes = Buffer.concat([Buffer.from([0, 0x61, 0x73, 0x6d]), Buffer.from('xx libopus 1.3.1-rc\0yy')])
  assert.deepEqual(opus.versionInfo(() => ({ memory }), bytes), { version: 'libopus 1.3.1-rc', how: 'data' })
  assert.deepEqual(opus.versionInfo(() => ({ memory, opus_get_version_string: () => 0 }), Buffer.from('nothing')),
    { version: null, how: null })
  assert.deepEqual(opus.versionParts('libopus 1.5.2'), [1, 5, 2])
  assert.deepEqual(opus.versionParts('libopus 1.4'), [1, 4, 0])
  assert.deepEqual(opus.versionParts('libopus 1.3.1-rc'), [1, 3, 1])
  assert.equal(opus.versionParts('opus'), null)
})

test('the Opus loader refuses a module that wants an import it does not give', () => {
  // (type () -> ()) imported as env.evil
  const bytes = Uint8Array.from([...WASM_HEADER, 0x01, 0x04, 0x01, 0x60, 0x00, 0x00,
    0x02, 0x0c, 0x01, 0x03, 0x65, 0x6e, 0x76, 0x04, 0x65, 0x76, 0x69, 0x6c, 0x00, 0x00])
  assert.throws(() => opus.instantiate(bytes), /env\.evil/)
  // An empty module: none of libopus's functions.
  assert.throws(() => opus.instantiate(Uint8Array.from(WASM_HEADER)), /has no memory/)
})

test('no string code generation anywhere in the helper\'s own code', () => {
  const fs = require('node:fs')
  const path = require('node:path')
  const dir = path.resolve(__dirname, '..', 'src')
  for (const f of fs.readdirSync(dir).filter(n => n.endsWith('.js'))) {
    const src = fs.readFileSync(path.join(dir, f), 'utf8').replace(/\/\/.*$/gm, '')
    assert.doesNotMatch(src, /\beval\s*\(|new\s+Function\b|\bFunction\s*\(/, f)
  }
})

test('the vendored codec is our own libopus 1.5.2 build, its version read from its export',
  { skip: !opus.available() && 'opus is not vendored here' }, () => {
    const fs = require('node:fs')
    const path = require('node:path')
    assert.ok(fs.existsSync(opus.WASM_FILE))
    const modules = path.resolve(__dirname, '..', 'node_modules')
    for (const p of ['opusscript', '@evan/opus', '@discordjs/opus']) {
      assert.equal(fs.existsSync(path.join(modules, p)), false, p)
    }
    const info = opus.versionInfo()
    console.log(`  the vendored codec: ${info.version} (read from: ${info.how})`)
    assert.deepEqual(info, { version: 'libopus 1.5.2', how: 'export' })
    // Its imports are the loader's, or fewer.
    const mod = new WebAssembly.Module(fs.readFileSync(opus.WASM_FILE))
    for (const imp of WebAssembly.Module.imports(mod)) {
      assert.ok(opus.IMPORTS[imp.module] && imp.name in opus.IMPORTS[imp.module], `${imp.module}.${imp.name}`)
    }
  })

test('a decoder fed junk throws or answers one frame; a 60 ms packet or an oversize one is refused',
  { skip: !opus.available() && 'opus is not vendored here' }, () => {
    const c = new opus.OpusCodec()
    try {
      const crypto = require('node:crypto')
      for (let i = 0; i < 2000; i++) {
        const junk = crypto.randomBytes(1 + (i % 400))
        try { assert.equal(c.decode(junk).length, PCM_BYTES) } catch (err) { assert.ok(err instanceof Error) }
      }
      // TOC 0x18: config 3 (SILK narrowband, 60 ms), one frame: more than
      // the 20 ms this decoder takes, so libopus refuses it.
      assert.throws(() => c.decode(Buffer.from([0x18])))
      assert.throws(() => c.decode(Buffer.alloc(401, 1)), /packet size/)
      // Still a working codec after all that.
      const pcm = Buffer.alloc(PCM_BYTES)
      assert.equal(c.decode(c.encode(pcm)).length, PCM_BYTES)
    } finally {
      c.delete()
    }
  })

// F-6: a lost packet is never a 20 ms hole once the decoder has state.
test('a lost packet is recovered from the next one\'s FEC, else concealed, never silence', async () => {
  const calls = []
  const codec = {
    encode: pcm => Buffer.from([pcm[0]]),
    decode: p => { calls.push(['decode', p[0]]); return Buffer.alloc(PCM_BYTES, p[0]) },
    decodeFec: p => { calls.push(['fec', p[0]]); return Buffer.alloc(PCM_BYTES, 100 + p[0]) },
    conceal: () => { calls.push(['conceal']); return Buffer.alloc(PCM_BYTES, 200) }
  }
  const got = []
  const now = clock()
  const j = new call.JitterBuffer({ now })
  const s = new call.CallSession(new EventEmitter(), codec, { onPcm: f => got.push(f[0]), onEnd: () => {}, timers: false })
  s.jitter = j
  // Frames 1, 2, (3, 4 lost), 5, (6 lost), 7, each arriving on time.
  const arrive = (n) => { now.t = 1000 + n * 20; j.push(n * 320, Buffer.from([n])) }
  arrive(1); arrive(2); s.tick(); s.tick()
  arrive(5); s.tick(); s.tick(); s.tick()
  arrive(7); s.tick(); s.tick()
  // 3: its next (4) never came either: concealed. 4: recovered from 5's
  // FEC. 6: from 7's.
  assert.deepEqual(got, [1, 2, 200, 105, 5, 107, 7])
  assert.equal(s.counts.fec, 2)
  assert.equal(s.counts.concealed, 1)
  assert.equal(s.counts.silent, 0)
})

test('real Opus: a lossy call plays no all-zero frame once the decoder has state',
  { skip: !opus.available() && 'opus is not vendored here' }, async () => {
    const [la, lb] = linkPair()
    let n = 0
    const send = la.send
    // 5% loss, and one burst of three.
    la.send = m => { n += 1; if (n % 20 === 7 || (n >= 60 && n <= 62)) return; send(m) }
    const got = []
    const a = new call.CallSession(la, new opus.OpusCodec(), { onPcm: () => {}, onEnd: () => {}, timers: false })
    const b = new call.CallSession(lb, new opus.OpusCodec(), { onPcm: f => got.push(f), onEnd: () => {}, timers: false })
    for (let i = 0; i < 150; i++) {
      const pcm = Buffer.alloc(PCM_BYTES)
      for (let k = 0; k < 320; k++) pcm.writeInt16LE(Math.round(6000 * Math.sin(2 * Math.PI * 440 * (i * 320 + k) / 16000)), k * 2)
      a.pushPcm(pcm)
      await settle()
      b.tick()
    }
    for (let i = 0; i < 10; i++) b.tick()
    const first = got.findIndex(f => f.some(x => x !== 0))
    assert.ok(first >= 0)
    const zero = got.slice(first).filter(f => f.every(x => x === 0)).length
    assert.equal(zero, 0, `${zero} all-zero frames`)
    assert.ok(b.counts.fec + b.counts.concealed >= 8, JSON.stringify(b.counts))
    assert.equal(b.counts.silent, 0)
    a.codec.delete(); b.codec.delete()
    a.end('ended'); b.end('ended')
  })

// Testing: call.media's answer took 18-19 s, almost all of it the NAT probe.
test('a call\'s quick probe reuses the router it last found; natpmpc gets 3 s, not 10', async () => {
  const { Router, NATPMP_DETECT_MS } = require('../src/upnp')
  const asked = []
  const r = new Router({ run: async (cmd, args, timeoutMs) => { asked.push([cmd, timeoutMs]); return { ok: false, out: '' } } })
  await r.detect()
  assert.deepEqual(asked, [['upnpc', undefined], ['natpmpc', NATPMP_DETECT_MS]])
  assert.equal(NATPMP_DETECT_MS, 3000)

  let detects = 0
  const router = {
    detect: async () => { detects += 1; return { router: 'none', external: null } },
    map: async () => ({ ok: false }),
    unmap: async () => ({ ok: true })
  }
  const out = []
  const h = new Helper({ port: 0, write: o => out.push(o), log: () => {}, router, loopbackOk: true,
    localAddresses: () => ({ lan: [], ipv6: [] }) })
  h.start()
  try {
    const probe = async (quick) => {
      await h.handle(JSON.stringify({ id: 9, op: 'probe-nat', stun: [], router: true, map: true, quick }))
      return out.at(-1)
    }
    assert.equal((await probe(true)).ev, 'nat-report')
    await probe(true)
    assert.equal(detects, 1) // the second call's probe reused it
    await probe(false)
    assert.equal(detects, 2) // a Test's probe always looks again
  } finally {
    await h.shutdown()
  }
})

// ─── A phone with no address the house can send to (the passive dial) and
// the source rule for verified probes (#522) ─────────────────────────────

const probe = require('../src/probe')
const { MAX_LEARNED } = require('../src/link')

test('a passive call: no phone address, the phone dials the house port; the house sends nothing first', { timeout: 30000 }, async () => {
  const house = helper()
  const phone = helper()
  try {
    const attempt = crypto.randomBytes(16).toString('hex')
    const pp = await phone.call({ id: 1, op: 'prepare', attempt })
    const ph = await house.call({ id: 1, op: 'prepare', attempt })
    let sent = 0
    const send = house.ep.send.bind(house.ep)
    house.ep.send = (...a) => { sent++; return send(...a) }
    const answering = house.call({ id: 2, op: 'attempt', attempt, initiator: false, remote_key: pp.public_key, remote_token: pp.token, remote: [], step: 'dial', delay_ms: 0, purpose: 'call' })
    await new Promise(resolve => setTimeout(resolve, 300))
    assert.equal(sent, 0)
    const dialling = phone.call({ id: 2, op: 'attempt', attempt, initiator: true, remote_key: ph.public_key, remote_token: ph.token, remote: [{ family: 4, kind: 'upnp', port: house.port, address: '127.0.0.1' }], step: 'dial', delay_ms: 0 })
    const [rh, rp] = await Promise.all([answering, dialling])
    assert.equal(rh.ok, true, JSON.stringify(rh))
    assert.equal(rp.ok, true, JSON.stringify(rp))
  } finally {
    await house.shutdown()
    await phone.shutdown()
  }
})

// A house in a passive call attempt, with fake packets "from" any address:
// which sources get an answer. loopbackOk is off, as in a real house.
async function answeringHouse () {
  const logs = []
  const h = new Helper({
    port: 0, write: () => {}, log: m => logs.push(m), router: noRouter, codec: () => fakeCodec(),
    localAddresses: () => ({ lan: ['192.168.1.5'], ipv6: ['2a00:1450:4001::5'] })
  })
  h.start()
  h.publicAddresses = new Set(['8.8.4.4', '2606:4700:4700::1111'])
  const out = []
  h.write = o => out.push(o)
  const attempt = crypto.randomBytes(16)
  await h.handle(JSON.stringify({ id: 1, op: 'prepare', attempt: attempt.toString('hex') }))
  const token = Buffer.from(out[0].token, 'hex')
  const phoneToken = crypto.randomBytes(32)
  const running = h.handle(JSON.stringify({ id: 2, op: 'attempt', attempt: attempt.toString('hex'), initiator: false, remote_key: 'cd'.repeat(32), remote_token: phoneToken.toString('hex'), remote: [], step: 'dial', delay_ms: 0, purpose: 'call' }))
  await settle()
  const a = [...h.ep.attempts.values()][0]
  const answered = []
  h.ep.send = (family, buf, port, host) => { answered.push(host); return true }
  const key = probe.tokenKey(phoneToken, token)
  const from = (host, direction = probe.DIR.PROBE, port = 40000) => {
    const family = host.includes(':') ? 6 : 4
    h.ep._onMessage(family, probe.encode(key, direction, attempt, 1), { host, port })
  }
  const done = async () => { await h.shutdown(); await running }
  return { h, a, from, answered, done, logs }
}

test('a verified probe from a private address, one of the house\'s own or a translator gets no answer', async () => {
  const { a, from, answered, done } = await answeringHouse()
  try {
    const bad = ['192.168.1.9', '10.0.0.1', '100.64.3.4', '127.0.0.1', '169.254.1.1', '192.0.0.4',
      '192.168.1.5', '8.8.4.4', '2a00:1450:4001::5', '2606:4700:4700:0:0:0:0:1111', 'fe80::1%eth0', 'fd00::1',
      '64:ff9b::808:808', '64:ff9b:1::808:808', '2002:808:808::1', '2001::1']
    for (const host of bad) from(host)
    // A SELECT from a refused source never becomes the pair.
    from('192.168.1.9', probe.DIR.SELECT)
    assert.deepEqual(answered, [])
    assert.equal(a.reflexive.size, 0)
    assert.equal(a.refusedSources.rule, bad.length + 1)
    assert.ok(a._finish, 'still waiting')
    from('9.9.9.9')
    from('2a00:1450:4001::7')
    assert.deepEqual(answered, ['9.9.9.9', '2a00:1450:4001::7'])
  } finally {
    await done()
  }
})

test('one attempt learns only so many addresses; past that there is no answer', async () => {
  const { a, from, answered, done } = await answeringHouse()
  try {
    for (let i = 1; i <= MAX_LEARNED; i++) from(`9.9.9.${i}`)
    assert.equal(answered.length, MAX_LEARNED)
    from('9.9.9.200')
    from('9.9.9.200', probe.DIR.SELECT)
    from('9.9.9.1', probe.DIR.PROBE, 40001) // another port is another address
    assert.equal(answered.length, MAX_LEARNED)
    assert.equal(a.refusedSources.limit, 3)
    assert.ok(a._finish, 'the SELECT of an unlearned source chose nothing')
    from('9.9.9.1') // a learned one still is
    assert.equal(answered.length, MAX_LEARNED + 1)
  } finally {
    await done()
  }
})
