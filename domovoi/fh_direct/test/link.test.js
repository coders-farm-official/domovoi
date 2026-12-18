'use strict'
// Two helpers on this machine's loopback, real UDP sockets (udx-native's
// prebuilt addon): the punch, the direct dial, the dial back, the
// encrypted stream with the key and token checks, the Test's transfer,
// and silence for anyone without the attempt's tokens.

const test = require('node:test')
const assert = require('node:assert/strict')
const crypto = require('node:crypto')
const dgram = require('node:dgram')

const { Helper } = require('../src/main')
const probe = require('../src/probe')

const noRouter = { detect: async () => ({ router: 'none', external: null }), map: async () => ({ ok: false }), unmap: async () => ({ ok: true }) }

function helper () {
  const out = []
  const h = new Helper({
    port: 0,
    write: o => out.push(o),
    log: () => {},
    router: noRouter,
    loopbackOk: true,
    localAddresses: () => ({ lan: [], ipv6: [] })
  })
  h.start()
  h.out = out
  h.call = async (o) => {
    out.length = 0
    await h.handle(JSON.stringify(o))
    return out.find(x => x.id === o.id)
  }
  return h
}

async function prepared (a, b, attempt) {
  const pa = await a.call({ id: 1, op: 'prepare', attempt })
  const pb = await b.call({ id: 1, op: 'prepare', attempt })
  return { pa, pb }
}

function orders (attempt, pa, pb, a, b, step, { aKind = 'stun', bKind = 'stun', badKey = false } = {}) {
  const cand = (h, kind) => [{ family: 4, kind, port: h.port, address: '127.0.0.1' }]
  return [
    { id: 2, op: 'attempt', attempt, initiator: true, remote_key: badKey ? 'ab'.repeat(32) : pb.public_key, remote_token: pb.token, remote: cand(b, bKind), step, delay_ms: 0 },
    { id: 2, op: 'attempt', attempt, initiator: false, remote_key: pa.public_key, remote_token: pa.token, remote: cand(a, aKind), step, delay_ms: 0 }
  ]
}

async function run (step, opts = {}) {
  const a = helper()
  const b = helper()
  const attempt = crypto.randomBytes(16).toString('hex')
  const { pa, pb } = await prepared(a, b, attempt)
  const [oa, ob] = orders(attempt, pa, pb, a, b, step, opts)
  const [ra, rb] = await Promise.all([a.call(oa), b.call(ob)])
  return { a, b, attempt, ra, rb }
}

async function close (...hs) {
  for (const h of hs) await h.shutdown()
}

test('punch: both sides connect, then the Test moves 4 MB each way', { timeout: 60000 }, async () => {
  const { a, b, attempt, ra, rb } = await run('punch')
  try {
    assert.equal(ra.ok, true, JSON.stringify(ra))
    assert.equal(rb.ok, true, JSON.stringify(rb))
    assert.equal(ra.remote_kind, 'stun')
    const bytes = 4 * 1024 * 1024
    const [ta, tb] = await Promise.all([
      a.call({ id: 3, op: 'test-transfer', attempt, bytes }),
      b.call({ id: 3, op: 'test-transfer', attempt, bytes })
    ])
    assert.equal(ta.ev, 'tested', JSON.stringify(ta))
    assert.equal(tb.ev, 'tested', JSON.stringify(tb))
    assert.equal(ta.received, bytes)
    assert.ok(ta.wire_out > bytes) // random payload: stored, plus framing
  } finally {
    await close(a, b)
  }
})

test('direct dial: only the dialler probes; the dialled side needs a mapping candidate', { timeout: 30000 }, async () => {
  const ok = await run('dial', { bKind: 'upnp' })
  try {
    assert.equal(ok.ra.ok, true, JSON.stringify(ok.ra))
    assert.equal(ok.ra.remote_kind, 'upnp')
  } finally {
    await close(ok.a, ok.b)
  }
  // only a STUN candidate on the dialled side: nothing to dial
  const none = await run('dial', { bKind: 'stun' })
  try {
    assert.equal(none.ra.ok, false)
    assert.equal(none.ra.reason, 'no_packets')
  } finally {
    await close(none.a, none.b)
  }
})

test('dial back: the responder dials the initiator', { timeout: 30000 }, async () => {
  const { a, b, ra, rb } = await run('dial_back', { aKind: 'forward' })
  try {
    assert.equal(ra.ok, true, JSON.stringify(ra))
    assert.equal(rb.ok, true, JSON.stringify(rb))
  } finally {
    await close(a, b)
  }
})

// Two houses whose helpers have the same LAN address (both 192.168.1.100,
// say: common with home routers' default ranges). Each one's LAN candidate
// is then this helper's own address and port. Probing it reached this
// helper itself, its own probe passed the MAC (same tokens), and the
// initiator picked "itself" as the best (LAN) pair, so every punch and dial
// between such houses failed. Here: loopback with the helper's own port.
test('a candidate that is this helper itself is never probed or chosen', { timeout: 30000 }, async () => {
  const a = helper()
  const b = helper()
  const attempt = crypto.randomBytes(16).toString('hex')
  const { pa, pb } = await prepared(a, b, attempt)
  const lo = (port, kind) => ({ family: 4, kind, port, address: '127.0.0.1' })
  try {
    const [ra, rb] = await Promise.all([
      a.call({ id: 2, op: 'attempt', attempt, initiator: true, remote_key: pb.public_key, remote_token: pb.token, remote: [lo(a.port, 'lan'), lo(b.port, 'stun')], step: 'punch', delay_ms: 0 }),
      b.call({ id: 2, op: 'attempt', attempt, initiator: false, remote_key: pa.public_key, remote_token: pa.token, remote: [lo(b.port, 'lan'), lo(a.port, 'stun')], step: 'punch', delay_ms: 0 })
    ])
    assert.equal(ra.ok, true, JSON.stringify(ra))
    assert.equal(rb.ok, true, JSON.stringify(rb))
    assert.equal(ra.remote_kind, 'stun')
  } finally {
    await close(a, b)
  }
})

test('this helper\'s own address and port count as itself', () => {
  const { Endpoint } = require('../src/link')
  const ep = new Endpoint({ port: 6372, ownAddresses: () => ['192.168.1.100', '2001:db8::5'] })
  assert.equal(ep.isSelf('192.168.1.100', 6372), true)
  assert.equal(ep.isSelf('2001:db8::5', 6372), true)
  assert.equal(ep.isSelf('127.0.0.1', 6372), true)
  assert.equal(ep.isSelf('::1', 6372), true)
  assert.equal(ep.isSelf('192.168.1.100', 6373), false) // another house on this machine
  assert.equal(ep.isSelf('192.168.1.101', 6372), false) // another house on this network
})

test('a key other than the one sent over Tor is refused', { timeout: 30000 }, async () => {
  const { a, b, ra } = await run('punch', { badKey: true })
  try {
    assert.equal(ra.ok, false)
    assert.equal(ra.reason, 'wrong_key')
  } finally {
    await close(a, b)
  }
})

test('the port answers nothing without the attempt tokens', { timeout: 30000 }, async () => {
  const a = helper()
  const b = helper()
  const attempt = crypto.randomBytes(16).toString('hex')
  const { pa, pb } = await prepared(a, b, attempt)
  const sock = dgram.createSocket('udp4')
  await new Promise(resolve => sock.bind(0, '127.0.0.1', resolve))
  const heard = []
  sock.on('message', m => heard.push(m))
  try {
    const [oa] = orders(attempt, pa, pb, a, b, 'dial', { bKind: 'upnp' })
    // b is passive in a dial: a stranger's probes, right attempt id, wrong key
    const pending = b.call({ ...orders(attempt, pa, pb, a, b, 'dial', { bKind: 'upnp' })[1] })
    const wrong = probe.encode(Buffer.alloc(64, 9), 0, Buffer.from(attempt, 'hex'), 1)
    for (let i = 0; i < 5; i++) sock.send(wrong, b.port, '127.0.0.1')
    sock.send(Buffer.from('hello'), b.port, '127.0.0.1')
    await new Promise(resolve => setTimeout(resolve, 300))
    assert.equal(heard.length, 0)
    await a.call(oa) // the real friend still gets in
    const rb = await pending
    assert.equal(rb.ok, true, JSON.stringify(rb))
  } finally {
    sock.close()
    await close(a, b)
  }
})

test('an attempt nobody prepared is refused', async () => {
  const a = helper()
  try {
    const r = await a.call({ id: 9, op: 'attempt', attempt: '11'.repeat(16), initiator: true, remote_key: 'ab'.repeat(32), remote_token: 'cd'.repeat(32), remote: [], step: 'punch' })
    assert.equal(r.ev, 'failed')
    assert.equal(r.reason, 'cancelled')
  } finally {
    await close(a)
  }
})

test('a destination that is not allowed is refused and counted', async () => {
  const a = helper()
  try {
    assert.equal(a.ep.send(4, Buffer.from('x'), 9, '127.0.0.1'), false)
    assert.equal(a.ep.refused, 1)
  } finally {
    await close(a)
  }
})

test('a lookup counts as asked only when its request went out', { timeout: 15000 }, async () => {
  const a = helper()
  const silent = dgram.createSocket('udp4') // a server that never answers
  await new Promise(resolve => silent.bind(0, '127.0.0.1', resolve))
  try {
    const stats = { sent: 0 }
    const server = { name: 'stun.example.org', port: silent.address().port }
    assert.equal(await a.ep.lookup(server, { stats, resolve: async () => { throw new Error('no DNS') } }), null)
    assert.equal(stats.sent, 0)
    assert.equal(await a.ep.lookup(server, { stats, resolve: async () => ({ address: '127.0.0.1' }) }), null)
    assert.equal(stats.sent, 1)
  } finally {
    silent.close()
    await close(a)
  }
})

test('a STUN lookup goes only to the server asked, and reads its answer', { timeout: 15000 }, async () => {
  const stun = require('../src/stun')
  const a = helper()
  const server = dgram.createSocket('udp4')
  await new Promise(resolve => server.bind(0, '127.0.0.1', resolve))
  server.on('message', (m, r) => {
    server.send(stun.response(m.subarray(8, 20), '203.0.113.7', 41000), r.port, r.address)
  })
  try {
    const got = await a.ep.lookup({ name: 'stun.example.org', port: server.address().port },
      { resolve: async () => ({ address: '127.0.0.1' }) })
    assert.deepEqual(got, { family: 4, address: '203.0.113.7', port: 41000 })
    assert.equal(a.ep.allowed.size, 0) // the allowance ended with the lookup
  } finally {
    server.close()
    await close(a)
  }
})

test('a STUN lookup counts as asked only once send() took it', { timeout: 30000 }, async () => {
  const { Endpoint } = require('../src/link')
  const server = { name: 'stun.example', port: 3478 }
  const resolve = async () => ({ address: '127.0.0.1' })
  // Never bound: no socket, so nothing is sent and nothing is counted.
  const unbound = new Endpoint({ port: 0, log: () => {}, loopbackOk: true, ownAddresses: () => [] })
  const quiet = dgram.createSocket('udp4') // takes the request, never answers
  await new Promise(resolve => quiet.bind(0, '127.0.0.1', resolve))
  const bound = new Endpoint({ port: 0, log: () => {}, loopbackOk: true, ownAddresses: () => [] })
  bound.bind()
  try {
    const none = { sent: 0 }
    const one = { sent: 0 }
    const [a, b] = await Promise.all([
      unbound.lookup(server, { resolve, stats: none }),
      bound.lookup({ ...server, port: quiet.address().port }, { resolve, stats: one })
    ])
    assert.equal(a, null)
    assert.equal(b, null)
    assert.equal(none.sent, 0)
    assert.equal(one.sent, 1) // two tries, one server asked
  } finally {
    quiet.close()
    await bound.close()
  }
})

test('no STUN answer with a working router mapping is not "UDP blocked"', async () => {
  const lookups = { n: 0 }
  const endpoint = {
    lookup: async (s, { stats }) => { lookups.n++; stats.sent++; return null }
  }
  const mapped = { detect: async () => ({ router: 'upnp', external: '203.0.113.5' }), map: async () => ({ ok: true, externalPort: 6372 }), unmap: async () => ({ ok: true }) }
  const refused = { ...mapped, map: async () => ({ ok: false, externalPort: null }) }
  const stun = [{ name: 'stun1.example', port: 3478 }, { name: 'stun2.example', port: 3478 }]
  for (const [router, want] of [[mapped, 'unknown'], [refused, 'udp_blocked']]) {
    const out = []
    const h = new Helper({ port: 6372, write: o => out.push(o), log: () => {}, router, endpoint, localAddresses: () => ({ lan: ['192.168.1.20'], ipv6: [] }) })
    h.bound = true
    await h.handle(JSON.stringify({ id: 1, op: 'probe-nat', stun, router: true, map: true }))
    const report = out.find(x => x.id === 1)
    assert.equal(report.ev, 'nat-report', JSON.stringify(report))
    assert.equal(report.nat, want, JSON.stringify(report))
  }
  assert.equal(lookups.n, 4)
})

test('an attempt reads this machine\'s addresses once, not per probe', () => {
  const { Endpoint } = require('../src/link')
  let reads = 0
  const ep = new Endpoint({ port: 6372, log: () => {}, ownAddresses: () => { reads++; return ['192.168.1.20'] } })
  const a = ep.attempt({
    attemptId: crypto.randomBytes(16),
    initiator: true,
    keyPair: null,
    localToken: crypto.randomBytes(32),
    remoteToken: crypto.randomBytes(32),
    remoteKey: crypto.randomBytes(32),
    remote: []
  })
  a._finish = () => {}
  const junk = Buffer.alloc(64, 7)
  for (let i = 0; i < 50; i++) a._onProbe(4, junk, { host: '192.168.1.30', port: 6372 })
  assert.equal(reads, 1)
  a._onProbe(4, junk, { host: '192.168.1.20', port: 6372 }) // itself: still the one read
  assert.equal(reads, 1)
})

// A fake STUN server that answers each new transaction once, `lateMs` after
// its first request (resends of it are only counted).
async function lateStun (lateMs) {
  const stun = require('../src/stun')
  const sock = dgram.createSocket('udp4')
  const seen = new Map()
  sock.on('message', (msg, from) => {
    if (!stun.looksLikeStun(msg)) return
    const k = msg.subarray(8, 20).toString('hex')
    seen.set(k, (seen.get(k) || 0) + 1)
    if (seen.get(k) > 1) return
    setTimeout(() => sock.send(stun.response(msg.subarray(8, 20), from.address, from.port), from.port, from.address), lateMs)
  })
  await new Promise(resolve => sock.bind(0, '127.0.0.1', resolve))
  return { sock, port: sock.address().port, seen }
}

test('a STUN answer that comes late (6 s, a loaded machine) still counts', { timeout: 30000 }, async () => {
  const servers = [await lateStun(6000), await lateStun(6000)]
  const out = []
  const h = new Helper({ port: 0, write: o => out.push(o), log: () => {}, router: noRouter, loopbackOk: true, localAddresses: () => ({ lan: ['192.168.1.20'], ipv6: [] }) })
  h.start()
  try {
    const t0 = Date.now()
    // The order as control.parse leaves it (its check wants a dotted name).
    const report = await h._probe_nat({ router: false, map: false, stun: servers.map(s => ({ name: '127.0.0.1', port: s.port })) })
    assert.notEqual(report.nat, 'udp_blocked', JSON.stringify(report))
    assert.equal(report.nat, 'keeps_port', JSON.stringify(report))
    assert.deepEqual(report.stun.map(x => [x.ok, x.sent]), [[true, true], [true, true]])
    assert.ok(report.stun.every(x => x.ms >= 5500), JSON.stringify(report.stun))
    assert.ok(Date.now() - t0 < 9000, 'the two servers are asked at once')
    for (const s of servers) assert.ok([...s.seen.values()][0] >= 3, 'the request was sent again while waiting')
  } finally {
    for (const s of servers) s.sock.close()
    await close(h)
  }
})

test('no answer at all: the report says the request went out and how long it waited', { timeout: 30000 }, async () => {
  const quiet = dgram.createSocket('udp4')
  await new Promise(resolve => quiet.bind(0, '127.0.0.1', resolve))
  const out = []
  const h = new Helper({ port: 0, write: o => out.push(o), log: () => {}, router: noRouter, loopbackOk: true, localAddresses: () => ({ lan: [], ipv6: [] }) })
  h.start()
  try {
    const port = quiet.address().port
    const report = await h._probe_nat({ router: false, map: false, stun: [{ name: '127.0.0.1', port }, { name: 'no-such-host.invalid', port }] })
    assert.equal(report.stun[0].sent, true)
    assert.ok(report.stun[0].ms >= 7500, JSON.stringify(report.stun))
    assert.equal(report.stun[1].sent, false) // no DNS: no lookup sent
    assert.equal(report.nat, 'unknown') // only one server really asked
  } finally {
    quiet.close()
    await close(h)
  }
})

test('cancelled during the go-delay: nothing starts, no timer left, no refused send (F-5)', { timeout: 15000 }, async () => {
  const logs = []
  const mk = () => {
    const out = []
    const h = new Helper({
      port: 0, write: o => out.push(o), log: m => logs.push(m), router: noRouter, loopbackOk: true,
      localAddresses: () => ({ lan: [], ipv6: [] })
    })
    h.start()
    h.out = out
    return h
  }
  const a = mk()
  const b = mk()
  try {
    const attempt = crypto.randomBytes(16).toString('hex')
    await a.handle(JSON.stringify({ id: 1, op: 'prepare', attempt }))
    await b.handle(JSON.stringify({ id: 1, op: 'prepare', attempt }))
    const pb = b.out.find(x => x.id === 1)
    const step = a.handle(JSON.stringify({
      id: 2, op: 'attempt', attempt, initiator: true, remote_key: pb.public_key, remote_token: pb.token,
      remote: [{ family: 4, kind: 'stun', port: b.port, address: '127.0.0.1' }], step: 'punch', delay_ms: 1500
    }))
    await new Promise(resolve => setTimeout(resolve, 200))
    const live = a.live.get(attempt)
    await a.handle(JSON.stringify({ id: 3, op: 'cancel', attempt }))
    await step
    assert.equal(a.out.find(x => x.id === 2).reason, 'cancelled')
    await new Promise(resolve => setTimeout(resolve, 2000)) // well past the go-delay
    assert.equal(live.attempt.sent, 0)
    assert.deepEqual(live.attempt._timers(), [])
    assert.deepEqual(logs.filter(m => /BUG/.test(m)), [])
  } finally {
    await close(a, b)
  }
})
