'use strict'
// Fast transfer's hybrid keys (src/pq.js, PQ-HYBRID.md 4): the psk and the
// mixed keys against the Python vectors, both sides agreeing (labelled by
// direction), what secret-stream's unordered send() is keyed from, two
// helpers on loopback with and without matching psks, and the order checks
// and log redaction for pq_half / psk.

const test = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')
const fs = require('node:fs')
const crypto = require('node:crypto')

const SecretStream = require('@hyperswarm/secret-stream')
const sodium = require('sodium-universal')
const hcrypto = require('hypercore-crypto')

const pq = require('../src/pq')
const probe = require('../src/probe')
const control = require('../src/control')
const { Helper } = require('../src/main')

const V = JSON.parse(fs.readFileSync(path.join(__dirname, 'vectors.json'), 'utf8'))
const P = V.pq
const H = s => Buffer.from(s, 'hex')

test('psk and the mixed keys match the Python vectors, from both sides', () => {
  const psk = pq.psk(H(V.attempt_id), H(P.pq_half_initiator), H(P.pq_half_responder))
  assert.equal(psk.toString('hex'), P.psk)
  const hash = H(V.handshake_hash)
  // The initiator's Noise tx carries I->R; the responder's rx is that same key.
  const ini = pq.streamKeys({ tx: H(P.noise_k_i2r), rx: H(P.noise_k_r2i), hash }, { initiator: true, psk })
  const res = pq.streamKeys({ tx: H(P.noise_k_r2i), rx: H(P.noise_k_i2r), hash }, { initiator: false, psk })
  assert.equal(ini.tx.toString('hex'), P.k_i2r_mixed)
  assert.equal(ini.rx.toString('hex'), P.k_r2i_mixed)
  assert.equal(res.rx.toString('hex'), P.k_i2r_mixed)
  assert.equal(res.tx.toString('hex'), P.k_r2i_mixed)
  assert.equal(ini.hash.toString('hex'), P.hash_mixed)
  assert.equal(res.hash.toString('hex'), P.hash_mixed)
  const key = probe.tokenKey(H(V.token_a), H(V.token_b))
  assert.equal(probe.streamAuth(key, true, ini.hash).toString('hex'), P.stream_auth_initiator)
  assert.equal(probe.streamAuth(key, false, res.hash).toString('hex'), P.stream_auth_responder)
})

test('labels by direction: whoever started Noise, the two ends agree; by side they would not', () => {
  const psk = crypto.randomBytes(32)
  const hash = crypto.randomBytes(64)
  const a = crypto.randomBytes(32)
  const b = crypto.randomBytes(32)
  for (const [iTx, iRx] of [[a, b], [b, a]]) {
    const ini = pq.streamKeys({ tx: iTx, rx: iRx, hash }, { initiator: true, psk })
    const res = pq.streamKeys({ tx: iRx, rx: iTx, hash }, { initiator: false, psk })
    assert.deepEqual(ini.tx, res.rx)
    assert.deepEqual(ini.rx, res.tx)
    assert.notDeepEqual(ini.tx, ini.rx)
  }
  // Mixed keys differ from Noise's own, and from another psk's.
  const one = pq.mix({ tx: a, rx: b, hash }, { initiator: true, psk })
  const two = pq.mix({ tx: a, rx: b, hash }, { initiator: true, psk: crypto.randomBytes(32) })
  assert.notDeepEqual(one.kI2R, a)
  assert.notDeepEqual(one.kI2R, two.kI2R)
  assert.notDeepEqual(one.hash, two.hash)
  assert.throws(() => pq.psk(Buffer.alloc(16), Buffer.alloc(31), Buffer.alloc(32)))
  assert.throws(() => pq.mix({ tx: a, rx: b, hash }, { initiator: true, psk: Buffer.alloc(16) }))
})

// The spike (PQ-HYBRID.md 4): which keys does send() use? secret-stream
// 6.9.2 keys its unordered datagrams from the handshake hash alone:
// BLAKE2b(NS_role || NS_SEND, hash). So with hash' they follow psk, and
// tx/rx play no part in them.
test("secret-stream's send() keys come from the hash it is given, never from tx/rx", () => {
  const [NS_INITIATOR, NS_RESPONDER, NS_SEND] = hcrypto.namespace('hyperswarm/secret-stream', 3)
  const sendKey = (role, hash) => {
    const out = Buffer.alloc(32)
    sodium.crypto_generichash_batch(out, [role, NS_SEND], hash)
    return out
  }
  const kp = SecretStream.keyPair()
  const rawHash = crypto.randomBytes(64)
  const mixed = pq.streamKeys({ tx: crypto.randomBytes(32), rx: crypto.randomBytes(32), hash: rawHash },
    { initiator: true, psk: crypto.randomBytes(32) })
  const make = (keys) => {
    const s = new SecretStream(true, null, { handshake: { ...keys, publicKey: kp.publicKey, remotePublicKey: kp.publicKey } })
    const st = Buffer.from(s._sendState)
    s.destroy()
    return { enc: st.subarray(0, 32), dec: st.subarray(32, 64) }
  }
  const got = make(mixed)
  assert.deepEqual(got.enc, sendKey(NS_INITIATOR, mixed.hash))
  assert.deepEqual(got.dec, sendKey(NS_RESPONDER, mixed.hash))
  assert.notDeepEqual(got.enc, sendKey(NS_INITIATOR, rawHash), 'the public transcript hash no longer gives the key')
  const otherKeys = make({ ...mixed, tx: crypto.randomBytes(32), rx: crypto.randomBytes(32) })
  assert.deepEqual(otherKeys.enc, got.enc, 'tx/rx are not in the send() keys')
})

// ── two helpers on loopback ─────────────────────────────────────────────────

const noRouter = { detect: async () => ({ router: 'none', external: null }), map: async () => ({ ok: false }), unmap: async () => ({ ok: true }) }

function helper (logs) {
  const out = []
  const h = new Helper({
    port: 0,
    write: o => out.push(o),
    log: m => logs && logs.push(control.redact(m)),
    router: noRouter,
    loopbackOk: true,
    localAddresses: () => ({ lan: [], ipv6: [] })
  })
  h.start()
  h.call = async (o) => {
    out.length = 0
    await h.handle(JSON.stringify(o))
    return out.find(x => x.id === o.id)
  }
  return h
}

async function run ({ pskA, pskB, step = 'punch' }, logs) {
  const a = helper(logs)
  const b = helper(logs)
  const attempt = crypto.randomBytes(16).toString('hex')
  const pa = await a.call({ id: 1, op: 'prepare', attempt })
  const pb = await b.call({ id: 1, op: 'prepare', attempt })
  const cand = h => [{ family: 4, kind: 'stun', port: h.port, address: '127.0.0.1' }]
  const oa = { id: 2, op: 'attempt', attempt, initiator: true, remote_key: pb.public_key, remote_token: pb.token, remote: cand(b), step, delay_ms: 0 }
  const ob = { id: 2, op: 'attempt', attempt, initiator: false, remote_key: pa.public_key, remote_token: pa.token, remote: cand(a), step, delay_ms: 0 }
  if (pskA) oa.psk = pskA.toString('hex')
  if (pskB) ob.psk = pskB.toString('hex')
  const [ra, rb] = await Promise.all([a.call(oa), b.call(ob)])
  return { a, b, attempt, ra, rb }
}

async function close (...hs) {
  for (const h of hs) await h.shutdown()
}

test('the same psk on both sides: connected, pq reported, data and datagrams both ways', { timeout: 60000 }, async () => {
  const logs = []
  const psk = crypto.randomBytes(32)
  const { a, b, attempt, ra, rb } = await run({ pskA: psk, pskB: psk }, logs)
  try {
    assert.equal(ra.ok, true, JSON.stringify(ra))
    assert.equal(rb.ok, true, JSON.stringify(rb))
    assert.equal(ra.pq, true)
    assert.equal(rb.pq, true)
    const bytes = 1024 * 1024
    const [ta, tb] = await Promise.all([
      a.call({ id: 3, op: 'test-transfer', attempt, bytes }),
      b.call({ id: 3, op: 'test-transfer', attempt, bytes })
    ])
    assert.equal(ta.ev, 'tested', JSON.stringify(ta))
    assert.equal(tb.ev, 'tested', JSON.stringify(tb))
    assert.equal(ta.received, bytes)
    // Unordered datagrams (what calls would use) work on the mixed keys.
    const sa = a.live.get(attempt).stream
    const sb = b.live.get(attempt).stream
    const got = new Promise(resolve => sb.once('message', m => resolve(Buffer.from(m))))
    const msg = crypto.randomBytes(100)
    for (let i = 0; i < 20; i++) sa.trySend(msg)
    assert.deepEqual(await got, msg)
    assert.ok(logs.some(l => l.includes('psk mixed in')))
    assert.ok(!logs.some(l => l.includes(psk.toString('hex'))))
  } finally {
    await close(a, b)
  }
})

test('no psk on either side: connected, classical, and it says so', { timeout: 30000 }, async () => {
  const { a, b, ra, rb } = await run({})
  try {
    assert.equal(ra.ok, true, JSON.stringify(ra))
    assert.equal(ra.pq, false)
    assert.equal(rb.pq, false)
  } finally {
    await close(a, b)
  }
})

test('different psks fail closed on both sides', { timeout: 30000 }, async () => {
  const { a, b, ra, rb } = await run({ pskA: crypto.randomBytes(32), pskB: crypto.randomBytes(32) })
  try {
    assert.equal(ra.ok, false, JSON.stringify(ra))
    assert.equal(rb.ok, false, JSON.stringify(rb))
    assert.ok(['no_packets', 'wrong_key'].includes(ra.reason), ra.reason)
  } finally {
    await close(a, b)
  }
})

test('a psk on one side only fails closed (no quiet fallback to classical)', { timeout: 30000 }, async () => {
  const { a, b, ra, rb } = await run({ pskA: crypto.randomBytes(32) })
  try {
    assert.equal(ra.ok, false, JSON.stringify(ra))
    assert.equal(rb.ok, false, JSON.stringify(rb))
  } finally {
    await close(a, b)
  }
})

// ── orders and logs ─────────────────────────────────────────────────────────

test('the attempt order takes an optional 32-byte psk and refuses anything else', () => {
  const base = { id: 1, op: 'attempt', attempt: '00'.repeat(16), initiator: true, remote_key: '11'.repeat(32), remote_token: '22'.repeat(32), remote: [], step: 'punch' }
  assert.equal(control.parse(JSON.stringify(base)).psk, null)
  assert.equal(control.parse(JSON.stringify({ ...base, psk: null })).psk, null)
  assert.deepEqual(control.parse(JSON.stringify({ ...base, psk: '33'.repeat(32) })).psk, Buffer.alloc(32, 0x33))
  for (const bad of ['33'.repeat(31), '33'.repeat(33), 'zz'.repeat(32), 'AB'.repeat(32), 7, true]) {
    assert.throws(() => control.parse(JSON.stringify({ ...base, psk: bad })), control.BadOrder, String(bad))
  }
})

test('redact masks pq_half and psk in any encoding, and keeps the rest', () => {
  const cases = [
    ['psk=abc', 'psk=[secret]'],
    ['{"pq_half":"q83vEjRWeJA="}', '{"pq_half":[secret]}'],
    ['pq-half: deadbeef and 192.168.1.20', 'pq-half: [secret] and [address]'],
    ["PSK = 'x y'", 'PSK = [secret]'],
    ['psk: ' + 'ab'.repeat(32) + ', ok', 'psk: [secret], ok'],
    ['pq_halfs: [1,2] then', 'pq_halfs: [secret] then'],
    ['pqHalf=AAAA;next', 'pqHalf=[secret];next']
  ]
  for (const [inp, want] of cases) assert.equal(control.redact(inp), want, inp)
  // A bare 32-byte hex secret with no name is still caught by the hex rule.
  assert.equal(control.redact('x ' + 'cd'.repeat(32)), 'x [hex]')
  assert.equal(control.redact('connected (punch, stun, psk mixed in)'), 'connected (punch, stun, psk mixed in)')
})
