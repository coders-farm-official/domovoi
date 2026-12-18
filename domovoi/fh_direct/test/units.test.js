'use strict'
// The helper's pure parts: probes (shared vectors with Python), STUN,
// addresses and NAT labels, the router tools' output, order checks and
// log redaction.

const test = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')
const fs = require('node:fs')

const probe = require('../src/probe')
const stun = require('../src/stun')
const nat = require('../src/nat')
const upnp = require('../src/upnp')
const control = require('../src/control')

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
  await r.unmap()
  assert.equal(calls.at(-1), 'upnpc -d 6372 UDP')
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
  assert.deepEqual(await r.map(6372), { ok: false, externalPort: null })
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
  const r = new upnp.Router({ run: async (cmd, args) => { calls.push([cmd, ...args].join(' ')); return { ok: cmd === 'natpmpc', out: '' } } })
  assert.deepEqual(await r.unmapStale(6372), { ok: true })
  assert.deepEqual(calls, ['upnpc -d 6372 UDP', 'natpmpc -a 6372 0 udp 0'])
  await assert.rejects(r.unmapStale(80), /port/)
  const none = new upnp.Router({ run: async () => ({ ok: false, out: '' }) })
  assert.deepEqual(await none.unmapStale(6372), { ok: false })
})
