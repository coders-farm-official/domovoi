'use strict'
// The helper's pure parts: probes (shared vectors with Python), STUN,
// addresses and NAT labels, the router tools' output, order checks and
// log redaction.

const test = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')
const fs = require('node:fs')
const dgram = require('node:dgram')
const readline = require('node:readline')
const { EventEmitter } = require('node:events')
const { execFile, execFileSync, spawn } = require('node:child_process')

const probe = require('../src/probe')
const stun = require('../src/stun')
const nat = require('../src/nat')
const upnp = require('../src/upnp')
const control = require('../src/control')
const { Helper, installStop } = require('../src/main')

const V = JSON.parse(fs.readFileSync(path.join(__dirname, 'vectors.json'), 'utf8'))
const H = s => Buffer.from(s, 'hex')

test('probes match the Python vectors, and a wrong MAC is refused', () => {
  const key = probe.tokenKey(H(V.token_a), H(V.token_b))
  for (const p of V.probes) {
    const got = probe.encode(key, p.direction, H(V.attempt_id), p.seq)
    assert.equal(got.toString('hex'), p.packet)
    const back = probe.verify(key, got)
    assert.equal(back.seq, p.seq)
    assert.equal(back.direction, p.direction)
    const bad = Buffer.from(got)
    bad[41] ^= 1
    assert.equal(probe.verify(key, bad), null)
  }
  // the tokens in the other order are another key
  assert.equal(probe.verify(probe.tokenKey(H(V.token_b), H(V.token_a)), H(V.probes[0].packet)), null)
  assert.equal(probe.verify(key, Buffer.alloc(42)), null)
  assert.equal(probe.verify(key, H(V.probes[0].packet).subarray(0, 41)), null)
})

test('the stream auth frame matches the Python vectors', () => {
  const key = probe.tokenKey(H(V.token_a), H(V.token_b))
  assert.equal(probe.streamAuth(key, true, H(V.handshake_hash)).toString('hex'), V.stream_auth_initiator)
  assert.equal(probe.streamAuth(key, false, H(V.handshake_hash)).toString('hex'), V.stream_auth_responder)
})

test('STUN: request, answer for v4 and v6, wrong transaction refused', () => {
  const { txid, packet } = stun.request()
  assert.equal(packet.length, 20)
  assert.equal(packet.readUInt32BE(4), stun.COOKIE)
  const r = stun.response(txid, '203.0.113.7', 40000)
  assert.deepEqual(stun.parseResponse(r, txid), { family: 4, address: '203.0.113.7', port: 40000 })
  const r6 = stun.response(txid, '2001:db8:0:0:0:0:0:5', 6372)
  assert.deepEqual(stun.parseResponse(r6, txid), { family: 6, address: '2001:db8:0:0:0:0:0:5', port: 6372 })
  assert.equal(stun.parseResponse(r, Buffer.alloc(12)), null)
  const cut = Buffer.from(r)
  cut.writeUInt16BE(200, 2) // length lies
  assert.equal(stun.parseResponse(cut, txid), null)
  assert.equal(stun.parseResponse(Buffer.alloc(600), txid), null)
})

test('addresses a probe may go to', () => {
  for (const a of ['192.168.1.20', '203.0.113.7', '100.64.1.1', '2001:db8::5']) assert.ok(nat.usable(a), a)
  for (const a of ['127.0.0.1', '0.0.0.0', '224.0.0.1', '255.255.255.255', '169.254.1.1', '::1', '::', 'fe80::1', 'ff02::1', '::ffff:1.2.3.4', 'nonsense']) {
    assert.ok(!nat.usable(a), a)
  }
  assert.ok(nat.usable('127.0.0.1', { loopbackOk: true }))
  assert.ok(nat.isCarrierNat('100.100.0.1'))
  assert.ok(!nat.isCarrierNat('100.128.0.1'))
})

test('NAT labels from two STUN answers', () => {
  const a = (address, port) => ({ address, port })
  assert.equal(nat.classify([], 6372), 'unknown')
  // Nobody answered: blocked only when two servers were really asked.
  assert.equal(nat.classify([], 6372, [], 2), 'udp_blocked')
  assert.equal(nat.classify([null, null], 6372, [], 2), 'udp_blocked')
  assert.equal(nat.classify([], 6372, [], 1), 'unknown')
  assert.equal(nat.classify([], 6372, [], 0), 'unknown') // lookups off, or no DNS
  // The router took a UPnP / NAT-PMP mapping: not every UDP path is shut.
  assert.equal(nat.classify([], 6372, [], 2, true), 'unknown')
  assert.equal(nat.classify([], 6372, [], 2, false), 'udp_blocked')
  assert.equal(nat.classify([a('203.0.113.7', 6372)], 6372, [], 2), 'keeps_port')
  assert.equal(nat.classify([a('203.0.113.7', 6372), a('203.0.113.7', 6372)], 6372), 'keeps_port')
  assert.equal(nat.classify([a('203.0.113.7', 41000), a('203.0.113.7', 41000)], 6372), 'one_mapping')
  assert.equal(nat.classify([a('203.0.113.7', 41000), a('203.0.113.7', 41001)], 6372), 'changes_port')
  assert.equal(nat.classify([a('192.168.1.20', 6372)], 6372, ['192.168.1.20']), 'open')
  assert.deepEqual(nat.routerSituation('100.70.0.1', '203.0.113.7'), { carrierNat: true, twoRouters: false })
  assert.deepEqual(nat.routerSituation('10.0.0.2', '203.0.113.7'), { carrierNat: false, twoRouters: true })
  assert.deepEqual(nat.routerSituation('203.0.113.7', '203.0.113.7'), { carrierNat: false, twoRouters: false })
})

test('local addresses: private v4 on the LAN, global v6 only', () => {
  const got = nat.localAddresses({
    lo: [{ family: 'IPv4', address: '127.0.0.1', internal: true }],
    eth0: [
      { family: 'IPv4', address: '192.168.1.20', internal: false },
      { family: 'IPv6', address: 'fe80::1', internal: false },
      { family: 'IPv6', address: '2001:db8::20', internal: false }
    ]
  })
  assert.deepEqual(got, { lan: ['192.168.1.20'], ipv6: ['2001:db8::20'] })
})

test('the router: upnpc and natpmpc output, map and read back, unmap', async () => {
  const calls = []
  const outputs = {
    'upnpc -s': 'Found valid IGD : http://192.168.1.1:5000/ctl/IPConn\nLocal LAN ip address : 192.168.1.20\nExternalIPAddress = 203.0.113.7\n',
    'upnpc -l': ' 0 UDP  6372->192.168.1.20:6372  \'Domovoi fast transfer\' \'\' 3600\n'
  }
  const run = async (cmd, args) => {
    calls.push([cmd, ...args].join(' '))
    return { ok: true, out: outputs[[cmd, ...args].join(' ')] || '' }
  }
  const r = new upnp.Router({ run })
  assert.deepEqual(await r.detect(), { router: 'upnp', external: '203.0.113.7' })
  assert.deepEqual(await r.map(6372), { ok: true, externalPort: 6372 })
  assert.ok(calls.includes('upnpc -e Domovoi fast transfer -a 192.168.1.20 6372 6372 UDP 3600'))
  outputs['upnpc -d 6372 UDP'] = ''
  await r.unmap()
  assert.deepEqual(calls.slice(-3), ['upnpc -l', 'upnpc -d 6372 UDP', 'upnpc -l'])
  await assert.rejects(r.map(80), /port/)

  const pmp = new upnp.Router({
    run: async (cmd, args) => ({
      ok: true,
      out: cmd === 'upnpc' ? 'No IGD UPnP Device found on the network !' : args.length ? 'Mapped public port 6400 protocol UDP to local port 6372 liftime 3600' : 'Public IP address : 203.0.113.9'
    })
  })
  assert.deepEqual(await pmp.detect(), { router: 'natpmp', external: '203.0.113.9' })
  assert.deepEqual(await pmp.map(6372), { ok: true, externalPort: 6400 })

  const none = new upnp.Router({ run: async () => ({ ok: false, out: '' }) })
  assert.deepEqual(await none.detect(), { router: 'none', external: null })
  assert.deepEqual(await none.map(6372), { ok: false })
})

test('a mapping the router does not list back is not trusted', async () => {
  const r = new upnp.Router({
    run: async (cmd, args) => ({ ok: true, out: args[0] === '-s' ? 'Found valid IGD\nLocal LAN ip address : 192.168.1.20\n' : '' })
  })
  await r.detect()
  assert.deepEqual(await r.map(6372), { ok: false, externalPort: null, unread: true })
})

test('orders are checked field by field', () => {
  const ok = control.parse(JSON.stringify({
    id: 3,
    op: 'attempt',
    attempt: '00'.repeat(16),
    initiator: true,
    remote_key: 'ab'.repeat(32),
    remote_token: 'cd'.repeat(32),
    remote: [{ family: 4, kind: 'stun', port: 6372, address: '203.0.113.7' }],
    step: 'punch',
    delay_ms: 400
  }))
  assert.equal(ok.step, 'punch')
  assert.equal(ok.remote.length, 1)
  const bad = [
    'not json',
    '[]',
    JSON.stringify({ id: 1, op: 'shell' }),
    JSON.stringify({ id: 1, op: 'prepare', attempt: 'zz'.repeat(16) }),
    JSON.stringify({ id: 1, op: 'probe-nat', stun: [{ name: 'not a host', port: 3478 }] }),
    JSON.stringify({ id: 1, op: 'test-transfer', attempt: '00'.repeat(16), bytes: 1e9 }),
    JSON.stringify({ id: 1, op: 'attempt', attempt: '00'.repeat(16), initiator: true, remote_key: 'ab'.repeat(32), remote_token: 'cd'.repeat(32), remote: [{ family: 4, kind: 'lan', port: 6372, address: '127.0.0.1' }], step: 'punch' }),
    JSON.stringify({ id: 1, op: 'attempt', attempt: '00'.repeat(16), initiator: true, remote_key: 'ab'.repeat(32), remote_token: 'cd'.repeat(32), remote: [{ family: 4, kind: 'lan', port: 6372, address: '224.0.0.1' }], step: 'punch' }),
    JSON.stringify({ id: 1, op: 'attempt', attempt: '00'.repeat(16), initiator: true, remote_key: 'ab'.repeat(32), remote_token: 'cd'.repeat(32), remote: [], step: 'spray' }),
    'x'.repeat(control.LINE_MAX + 1)
  ]
  for (const line of bad) assert.throws(() => control.parse(line), control.BadOrder, line.slice(0, 60))
})

test('log lines never carry addresses, keys or tokens', () => {
  const line = control.redact('dialled 203.0.113.7:6372 and 2001:db8::5 with ' + 'ab'.repeat(32))
  assert.ok(!line.includes('203.0.113.7'))
  assert.ok(!line.includes('2001:db8'))
  assert.ok(!line.includes('abab'))
})

// ─── share orders (FRIEND-SHARES 5.3) ─────────────────────────────────────

test('send-share names only this share\'s own staged files, in order', () => {
  const ctl = require('../src/control')
  const share = 'ab'.repeat(16)
  const attempt = 'cd'.repeat(16)
  const ok = ctl.parse(JSON.stringify({ id: 1, op: 'send-share', attempt, share,
    files: [{ name: `${share}-0.jpg`, size: 10 }, { name: `${share}-1.png`, size: 0 }, { name: `${share}-2.bin`, size: 5 }] }))
  assert.equal(ok.files.length, 3)
  for (const files of [
    [{ name: '../etc/passwd', size: 1 }],
    [{ name: `${'ef'.repeat(16)}-0.jpg`, size: 1 }],          // another share's file
    [{ name: `${share}-1.jpg`, size: 1 }],                    // out of order
    [{ name: `${share}-0.exe`, size: 1 }],
    [{ name: `${share}-0.bin.exe`, size: 1 }],
    [{ name: `${share}-0.BIN`, size: 1 }],
    [{ name: `${share}-0.jpg`, size: -1 }],
    []
  ]) {
    assert.throws(() => ctl.parse(JSON.stringify({ id: 1, op: 'send-share', attempt, share, files })), ctl.BadOrder)
  }
})

test('receive-share is bounded: shares, counts, skips and have-lists', () => {
  const ctl = require('../src/control')
  const attempt = 'cd'.repeat(16)
  const sh = { share: 'ab'.repeat(16), hashlist: '01'.repeat(32), count: 3, skip: [1], have: { 0: Buffer.from([7]).toString('base64') } }
  const ok = ctl.parse(JSON.stringify({ id: 2, op: 'receive-share', attempt, max_item_bytes: 1000, shares: [sh] }))
  assert.ok(ok.shares[0].skip.has(1))
  assert.deepEqual(require('../src/transfer').bitsOf(ok.shares[0].have[0]), [0, 1, 2])
  for (const bad of [
    { ...sh, count: 0 }, { ...sh, count: 501 }, { ...sh, skip: [3] }, { ...sh, have: { 9: '' } },
    { ...sh, have: { 0: 'not base64!' } }, { ...sh, hashlist: '01' }
  ]) {
    assert.throws(() => ctl.parse(JSON.stringify({ id: 2, op: 'receive-share', attempt, max_item_bytes: 1000, shares: [bad] })), ctl.BadOrder)
  }
  assert.throws(() => ctl.parse(JSON.stringify({ id: 2, op: 'receive-share', attempt, max_item_bytes: 1000, shares: Array(9).fill(sh) })), ctl.BadOrder)
})

test('send-share takes an optional speed cap within bounds', () => {
  const ctl = require('../src/control')
  const share = 'ab'.repeat(16)
  const base = { id: 1, op: 'send-share', attempt: 'cd'.repeat(16), share, files: [{ name: `${share}-0.jpg`, size: 1 }] }
  assert.equal(ctl.parse(JSON.stringify(base)).mbit, null)
  assert.equal(ctl.parse(JSON.stringify({ ...base, mbit: 20 })).mbit, 20)
  for (const mbit of [0, -1, 100001, 1.5, '20']) {
    assert.throws(() => ctl.parse(JSON.stringify({ ...base, mbit })), ctl.BadOrder)
  }
})

test('a refused order with a readable id can be answered (R8M-DIRECT-5)', () => {
  assert.equal(control.idOf(JSON.stringify({ id: 7, op: 'nonsense' })), 7)
  assert.equal(control.idOf('{"id": 12, "op": "receive-share", "shares": [' + '0,'.repeat(control.LINE_MAX) + '0]}'), 12)
  for (const bad of ['', 'not json', '[1]', JSON.stringify({ id: -1 }), JSON.stringify({ id: 'x' }), JSON.stringify({ op: 'x' }), null]) {
    assert.equal(control.idOf(bad), null)
  }
})

test('0.0.0.0/8 is refused by the helper as it is by core (R8M-DIRECT-5)', () => {
  assert.ok(!nat.usable('0.1.2.3'))
})

test('upnp-unmap: an optional stale port, no other fields (R8M-DIRECT-7)', () => {
  assert.deepEqual(control.parse(JSON.stringify({ id: 1, op: 'upnp-unmap' })), { id: 1, op: 'upnp-unmap' })
  assert.equal(control.parse(JSON.stringify({ id: 1, op: 'upnp-unmap', stale_port: 6372 })).stalePort, 6372)
  for (const extra of [{ stale_port: 80 }, { stale_port: 70000 }, { stale_port: '6372' }, { stale_port: 6372.5 }, { port: 6372 }, { map: true }]) {
    assert.throws(() => control.parse(JSON.stringify({ id: 1, op: 'upnp-unmap', ...extra })), control.BadOrder)
  }
})

test('the router removes a stale mapping by port, with either tool', async () => {
  const calls = []
  const r = new upnp.Router({ run: async (cmd, args) => { calls.push([cmd, ...args].join(' ')); return cmd === 'natpmpc' ? { ok: true, out: '' } : NO_IGD } })
  assert.deepEqual(await r.unmapStale(6372), { ok: true })
  // The NAT-PMP removal names OUR private port and public port 0 (RFC 6886):
  // private port 0 would remove every UDP mapping of this computer.
  assert.deepEqual(calls, ['upnpc -l', 'natpmpc -a 0 6372 udp 0'])
  await assert.rejects(r.unmapStale(80), /port/)
  const none = new upnp.Router({ run: async () => ({ ok: false, out: '' }) })
  assert.deepEqual(await none.unmapStale(6372), { ok: false })
})

// ─── Removing the router mapping: only ours, only confirmed, also when the
// helper is stopped by a signal or in the middle of asking for it. The last
// test runs the real natpmpc (libnatpmp) against a tiny gateway that
// follows RFC 6886's removal rules. ──────────────────────────────────────

// `upnpc -l` as miniupnpc prints it: the entries, then the router's "no
// such index" that ends a whole list.
const listing = (entries, end = 'GetGenericPortMappingEntry() returned 713 (SpecifiedArrayIndexInvalid)\n') =>
  ' i protocol exPort->inAddr:inPort description remoteHost leaseTime\n' +
  entries.map((e, i) => ` ${i} UDP  ${e.port || 6372}->${e.to}:${String(e.inner || e.port || 6372).padEnd(5)} '${e.name}' '' 3600\n`).join('') + end
const OURS = { to: '192.168.1.20', name: 'Domovoi fast transfer' }
const NO_IGD = { ok: false, out: '', err: 'No IGD UPnP Device found on the network !\n' }
const UPNP_STATUS = 'Found valid IGD : http://192.168.1.1:5000/ctl/IPConn\nLocal LAN ip address : 192.168.1.20\nExternalIPAddress = 203.0.113.7\n'

test('a removal that fails stays noted and is tried again; one already gone is confirmed', async () => {
  let listedNow = true
  let deletes = 0
  const r = new upnp.Router({
    run: async (cmd, args) => {
      if (args[0] === '-s') return { ok: true, out: UPNP_STATUS }
      if (args[0] === '-l') return { ok: true, out: listing(listedNow ? [OURS] : []) }
      if (args[0] === '-d') { deletes++; return { ok: false, out: '' } }
      return { ok: true, out: '' }
    }
  })
  await r.detect()
  assert.equal((await r.map(6372)).ok, true)
  assert.deepEqual(await r.unmap(), { ok: false })
  assert.deepEqual(await r.unmap(), { ok: false })
  assert.equal(deletes, 2)
  listedNow = false
  assert.deepEqual(await r.unmap(), { ok: true })
  assert.deepEqual(await r.unmap(), { ok: true })
  assert.equal(deletes, 2) // gone: not deleted again, nothing noted any more
})

test('a port another computer holds is never deleted: not after a refused add, not by the sweep', async () => {
  const calls = []
  const theirs = ' 0 UDP  6372->192.168.1.50:6372  \'Domovoi fast transfer\' \'\' 3600\n'
  const r = new upnp.Router({
    run: async (cmd, args) => {
      calls.push(args[0])
      if (args[0] === '-s') return { ok: true, out: UPNP_STATUS }
      if (args[0] === '-e') return { ok: false, out: 'AddPortMapping failed with code 718' }
      if (args[0] === '-l') return { ok: true, out: theirs }
      return { ok: cmd === 'upnpc', out: '' }
    }
  })
  await r.detect()
  assert.equal((await r.map(6372)).ok, false)
  assert.deepEqual(await r.unmap(), { ok: true })
  assert.deepEqual(await r.unmapStale(6372, ['192.168.1.20']), { ok: true })
  assert.ok(!calls.includes('-d'), calls.join(' '))
})

test('a removal asked before the add starts (the caller hung up) means no add', async () => {
  let mapped = 0
  let found
  const router = new upnp.Router({ run: async () => ({ ok: true, out: '' }) })
  router.detect = () => new Promise(resolve => { found = resolve })
  router.map = async () => { mapped++; return { ok: true } }
  const out = []
  const h = new Helper({ port: 6372, write: o => out.push(o), log: () => {}, router, localAddresses: () => ({ lan: ['192.168.1.20'], ipv6: [] }) })
  h.bound = true
  const probing = h.handle(JSON.stringify({ id: 1, op: 'probe-nat', stun: [], router: true, map: true }))
  await new Promise(resolve => setImmediate(resolve))
  await h.handle(JSON.stringify({ id: 2, op: 'upnp-unmap' }))
  found({ router: 'upnp', external: null })
  await probing
  assert.equal(mapped, 0)
})

test('a removal asked while the add is still going removes it once it is made', async () => {
  const calls = []
  let answer
  const r = new upnp.Router({
    run: (cmd, args) => {
      calls.push(args[0])
      if (args[0] === '-s') return Promise.resolve({ ok: true, out: UPNP_STATUS })
      if (args[0] === '-e') return new Promise(resolve => { answer = resolve })
      if (args[0] === '-l') return Promise.resolve({ ok: true, out: listing(calls.includes('-d') || !calls.includes('-e') ? [] : [OURS]) })
      return Promise.resolve({ ok: true, out: '' })
    }
  })
  await r.detect()
  const adding = r.map(6372)
  await new Promise(resolve => setImmediate(resolve)) // listed; now adding
  const removing = r.unmap()
  await new Promise(resolve => setImmediate(resolve))
  assert.ok(!calls.includes('-d'), 'not before the router answered the add')
  answer({ ok: true, out: '' })
  assert.equal((await adding).ok, true)
  assert.deepEqual(await removing, { ok: true })
  assert.ok(calls.includes('-d'))
})

test('a helper that does not hold its port never maps it', async () => {
  let mapped = 0
  const out = []
  const h = new Helper({
    port: 6372, write: o => out.push(o), log: () => {}, localAddresses: () => ({ lan: ['192.168.1.20'], ipv6: [] }),
    router: { detect: async () => ({ router: 'upnp', external: null }), map: async () => { mapped++; return { ok: true } }, unmap: async () => ({ ok: true }) }
  })
  h.bound = false
  await h.handle(JSON.stringify({ id: 1, op: 'probe-nat', stun: [], router: true, map: true }))
  assert.equal(out[0].ev, 'nat-report')
  assert.equal(out[0].mapping_ok, null)
  assert.equal(mapped, 0)
})

for (const signal of ['SIGTERM', 'SIGINT']) {
  test(`${signal} removes the mapping once, then exits`, async () => {
    const proc = new EventEmitter()
    const seen = []
    proc.exit = code => seen.push(`exit ${code}`)
    let stops = 0
    const stop = installStop({ shutdown: async () => { stops++; seen.push('shutdown') } }, proc)
    proc.emit(signal)
    proc.emit(signal)
    await stop()
    assert.equal(stops, 1)
    assert.deepEqual(seen, ['shutdown', 'exit 0'])
  })
}

test('the real helper exits cleanly on SIGTERM', { skip: process.platform === 'win32' && 'no signals on Windows', timeout: 30000 }, async () => {
  const port = 20000 + Math.floor(Math.random() * 20000)
  const child = spawn(process.execPath, [path.join(__dirname, '..', 'src', 'main.js'), '--port', String(port)], { stdio: ['pipe', 'pipe', 'ignore'] })
  const lines = readline.createInterface({ input: child.stdout })
  await new Promise(resolve => lines.once('line', resolve)) // ready
  const gone = new Promise(resolve => child.on('exit', (code, sig) => resolve({ code, sig })))
  child.kill('SIGTERM')
  assert.deepEqual(await gone, { code: 0, sig: null })
})

// ─── The real natpmpc against an RFC 6886 gateway ────────────────────────

function hasNatpmpc () {
  try {
    execFileSync('natpmpc', ['-h'], { stdio: 'ignore', timeout: 5000 })
    return true
  } catch (err) {
    return err.code !== 'ENOENT'
  }
}

// RFC 6886 3.3 and 3.4: a request with lifetime 0 removes the mapping of
// that INTERNAL port, and with internal port 0 every mapping of that
// protocol the asking computer has.
function gateway (mappings) {
  const sock = dgram.createSocket('udp4')
  const requests = []
  sock.on('message', (m, from) => {
    const reply = Buffer.alloc(m[1] === 0 ? 12 : 16)
    reply[1] = 128 + m[1]
    reply.writeUInt32BE(1, 4) // seconds since the gateway started
    if (m[1] === 0) {
      // A public one: Debian's natpmpc stops at a reserved address.
      Buffer.from([9, 9, 9, 9]).copy(reply, 8)
    } else {
      const req = { op: m[1], internal: m.readUInt16BE(4), external: m.readUInt16BE(6), lifetime: m.readUInt32BE(8) }
      requests.push(req)
      if (req.lifetime === 0) {
        if (req.internal === 0) mappings.clear()
        else mappings.delete(req.internal)
      } else mappings.add(req.internal)
      reply.writeUInt16BE(req.internal, 8)
      reply.writeUInt16BE(req.lifetime ? req.external : 0, 10)
      reply.writeUInt32BE(req.lifetime, 12)
    }
    sock.send(reply, from.port, from.address)
  })
  return new Promise(resolve => sock.bind(5351, '127.0.0.1', () => resolve({ sock, requests })))
}

test('with the real natpmpc, removal takes away only our own mapping', { skip: !hasNatpmpc() && 'natpmpc is not installed here', timeout: 60000 }, async () => {
  const mappings = new Set([5000]) // another program's, on this computer
  const { sock, requests } = await gateway(mappings)
  const said = [] // what natpmpc printed, for a failure's message
  const run = (cmd, args) => new Promise(resolve => {
    if (cmd !== 'natpmpc') return resolve({ ok: false, out: '' })
    execFile(cmd, ['-g', '127.0.0.1', ...args], { timeout: 10000 }, (err, stdout, stderr) => {
      said.push(`${args.join(' ')} -> ${err ? err.code || err.signal : 0}: ${stdout}${stderr}`)
      resolve({ ok: !err, out: String(stdout) })
    })
  })
  try {
    const r = new upnp.Router({ run })
    r.kind = 'natpmp'
    const made = await r.map(6372)
    assert.equal(made.ok, true, said.join('\n'))
    assert.deepEqual([...mappings].sort(), [5000, 6372])
    assert.deepEqual(await r.unmap(), { ok: true })
    assert.deepEqual([...mappings], [5000])
    assert.deepEqual(requests.at(-1), { op: 1, internal: 6372, external: 0, lifetime: 0 })
    mappings.add(6372)
    assert.deepEqual(await r.unmapStale(6372), { ok: true })
    assert.deepEqual([...mappings], [5000])
  } finally {
    sock.close()
  }
})

// ─── Removing only what is ours, and only saying so when it is true ───────

// A router with a mapping table. `fail` breaks one of its answers.
function router (table = [], fail = {}) {
  const calls = []
  const run = async (cmd, args) => {
    calls.push(cmd === 'upnpc' ? args[0] : 'natpmpc')
    if (cmd === 'natpmpc') return { ok: !fail.natpmp, out: '' }
    if (args[0] === '-s') return { ok: true, out: UPNP_STATUS }
    if (args[0] === '-l') return fail.list ? fail.list() : { ok: true, out: listing(table, fail.end) }
    if (args[0] === '-e') { // -e name -a address port port UDP lease
      const row = { to: args[3], port: Number(args[5]), name: fail.renames ? 'libminiupnpc' : args[1] }
      const at = table.findIndex(e => (e.port || 6372) === row.port)
      if (at >= 0) table.splice(at, 1) // a router that replaces instead of refusing
      table.push(row)
      return { ok: true, out: '' }
    }
    if (args[0] === '-d') {
      const at = table.findIndex(e => String(e.port || 6372) === args[1])
      if (at >= 0 && !fail.delete) table.splice(at, 1)
      return { ok: !fail.delete, out: '' }
    }
    return { ok: false, out: '' }
  }
  return { table, calls, run }
}

async function upnpRouter (table, fail) {
  const f = router(table, fail)
  const r = new upnp.Router({ run: f.run })
  await r.detect()
  return { ...f, r }
}

const BY_HAND = { to: '192.168.1.20', name: 'my manual forward' }

test('a forward made by hand to this computer is used as it is, and never removed', async () => {
  const f = await upnpRouter([{ ...BY_HAND }])
  assert.deepEqual(await f.r.map(6372), { ok: true, externalPort: 6372, kept: true })
  assert.deepEqual(await f.r.unmap(), { ok: true })
  assert.deepEqual(await f.r.unmapStale(6372, ['192.168.1.20']), { ok: true })
  assert.deepEqual(f.table, [BY_HAND])
  assert.ok(!f.calls.includes('-e') && !f.calls.includes('-d'), f.calls.join(' '))
})

test('our mapping replaced by a hand-made one while up is left alone', async () => {
  const f = await upnpRouter([])
  assert.equal((await f.r.map(6372)).ok, true)
  f.table.splice(0, 1, { ...BY_HAND })
  assert.deepEqual(await f.r.unmap(), { ok: true })
  assert.deepEqual(f.table, [BY_HAND])
})

test('a port another device holds is not taken over, even by a router that would replace it', async () => {
  for (const holder of [
    { to: '192.168.1.50', name: 'game console' },
    { to: '192.168.1.50', name: 'Domovoi fast transfer' }, // another house
    { to: '192.168.1.20', inner: 9999, name: 'my manual forward' } // here, but for another program
  ]) {
    const f = await upnpRouter([{ ...holder }])
    assert.deepEqual(await f.r.map(6372), { ok: false, externalPort: null, taken: true })
    assert.deepEqual(await f.r.unmap(), { ok: true })
    assert.deepEqual(f.table, [holder])
    assert.ok(!f.calls.includes('-e') && !f.calls.includes('-d'), f.calls.join(' '))
  }
  const blind = await upnpRouter([], { list: () => ({ ok: false, out: '' }) })
  assert.equal((await blind.r.map(6372)).ok, false)
  assert.ok(!blind.calls.includes('-e'), 'no add without a list')
})

test('a UPnP removal that did not happen is not confirmed by NAT-PMP', async () => {
  const fail = { delete: true }
  const f = await upnpRouter([{ ...OURS }], fail)
  assert.deepEqual(await f.r.unmapStale(6372, ['192.168.1.20']), { ok: false })
  assert.ok(f.calls.includes('natpmpc'))
  // The helper's next unmap still knows its own addresses.
  f.r.lan = null
  assert.deepEqual(await f.r.unmap(), { ok: false })
  fail.delete = false
  assert.deepEqual(await f.r.unmap(), { ok: true })
  assert.deepEqual(f.table, [])
})

test('an empty, cut-short or unreadable list is unknown, not removed', async () => {
  for (const list of [
    () => ({ ok: true, out: '' }),
    () => ({ ok: true, out: listing([], '') }),
    () => ({ ok: true, out: listing([], 'GetGenericPortMappingEntry() returned -3 (UnknownError)\n') }),
    () => ({ ok: false, out: '' }),
    () => ({ ok: false, out: 'Found a (not connected?) IGD : x\n', err: 'No valid UPNP Internet Gateway Device found.\n' })
  ]) {
    const f = await upnpRouter([], { list })
    assert.deepEqual(await f.r.unmapStale(6372, ['192.168.1.20']), { ok: false }, JSON.stringify(list()))
  }
  // No UPnP router at all: NAT-PMP's word is the only one there is.
  const none = await upnpRouter([], { list: () => NO_IGD })
  assert.deepEqual(await none.r.unmapStale(6372), { ok: true })
})

test('a list cut short after the delete does not confirm it', async () => {
  const f = await upnpRouter([])
  assert.equal((await f.r.map(6372)).ok, true)
  let lists = 0
  const run = f.r.run
  f.r.run = async (cmd, args) => {
    if (args[0] === '-l' && ++lists === 2) return { ok: true, out: '' }
    return run(cmd, args)
  }
  assert.deepEqual(await f.r.unmap(), { ok: false })
  assert.deepEqual(await f.r.unmap(), { ok: true })
})

test('a router that drops our name: the mapping is left to its lease, not called removed', async () => {
  const f = await upnpRouter([], { renames: true })
  assert.equal((await f.r.map(6372)).ok, true)
  assert.deepEqual(await f.r.unmap(), { ok: false })
  assert.ok(!f.calls.includes('-d'))
})

test('after this computer\'s address changed, the old entry is left to its lease', async () => {
  const old = { to: '192.168.1.99', name: 'Domovoi fast transfer' }
  const f = await upnpRouter([{ ...old }])
  assert.deepEqual(await f.r.unmapStale(6372, ['192.168.1.20']), { ok: true })
  assert.deepEqual(f.table, [old])
})

test('a helper that does not hold the port removes no old mapping', async () => {
  for (const [bound, stale] of [[false, 6372], [true, 6400]]) {
    const asked = []
    const out = []
    const h = new Helper({
      port: 6372, write: o => out.push(o), log: () => {}, localAddresses: () => ({ lan: ['192.168.1.20'], ipv6: [] }),
      router: { unmapStale: async () => { asked.push(1); return { ok: true } } }
    })
    h.bound = bound
    await h.handle(JSON.stringify({ id: 1, op: 'upnp-unmap', stale_port: stale }))
    assert.deepEqual(out, [{ id: 1, ev: 'unmapped', ok: false }])
    assert.deepEqual(asked, [])
  }
})

test('a removal asked while the list is still being read means no add', async () => {
  const f = await upnpRouter([])
  const adding = f.r.map(6372)
  const removing = f.r.unmap()
  assert.equal((await adding).ok, false)
  assert.deepEqual(await removing, { ok: true })
  assert.ok(!f.calls.includes('-e'))
})

test('a list that stops short shows nobody, so nothing is added; 402 and 714 end a whole list', async () => {
  for (const end of ['', 'GetGenericPortMappingEntry() returned 501 (Action Failed)\n']) {
    const f = await upnpRouter([], { end })
    assert.deepEqual(await f.r.map(6372), { ok: false, externalPort: null, unread: true })
    assert.ok(!f.calls.includes('-e'))
  }
  for (const code of [402, 714]) {
    const f = await upnpRouter([], { end: `GetGenericPortMappingEntry() returned ${code} (x)\n` })
    assert.equal((await f.r.map(6372)).ok, true)
    assert.deepEqual(await f.r.unmap(), { ok: true })
    assert.deepEqual(f.table, [])
  }
})

test('an entry here under another name is not removed on NAT-PMP\'s failure', async () => {
  const fail = { natpmp: true }
  const f = await upnpRouter([{ ...BY_HAND }], fail)
  assert.deepEqual(await f.r.unmapStale(6372, ['192.168.1.20']), { ok: false })
  fail.natpmp = false
  assert.deepEqual(await f.r.unmap(), { ok: true })
  assert.deepEqual(f.table, [BY_HAND])
})

test('an add asked while a removal is running waits for it, so the delete cannot take it', async () => {
  const f = await upnpRouter([])
  assert.equal((await f.r.map(6372)).ok, true)
  const removing = f.r.unmap()
  const adding = f.r.map(6372)
  assert.deepEqual(await removing, { ok: true })
  assert.equal((await adding).ok, true)
  assert.equal(f.table.length, 1)
  assert.deepEqual(await f.r.unmap(), { ok: true })
  assert.deepEqual(f.table, [])
})
