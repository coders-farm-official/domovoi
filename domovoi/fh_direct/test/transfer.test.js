'use strict'
// The transfer engine over an in-memory pair of transports: hashes,
// resume, a damaged chunk asked for again, the damaged-data limit, and the
// capped decompression.

const test = require('node:test')
const assert = require('node:assert/strict')
const crypto = require('node:crypto')
const zlib = require('node:zlib')
const os = require('node:os')
const fs = require('node:fs')
const path = require('node:path')

const tr = require('../src/transfer')

const SMALL = 64 * 1024

// Two muxes wired together; `tamper(buf)` may change what A sends to B.
function pair ({ tamper } = {}) {
  const a = { mux: null }
  const b = { mux: null }
  a.t = { send: buf => setImmediate(() => b.mux.onMessage(tamper ? tamper(Buffer.from(buf)) : Buffer.from(buf))) }
  b.t = { send: buf => setImmediate(() => a.mux.onMessage(Buffer.from(buf))) }
  a.mux = new tr.Mux(a.t)
  b.mux = new tr.Mux(b.t)
  return { a, b }
}

function memSink () {
  const parts = new Map()
  return {
    parts,
    write: async (i, o, buf) => { parts.set(i, Buffer.from(buf)) },
    finish: async () => {},
    joined: () => Buffer.concat([...parts.keys()].sort((x, y) => x - y).map(i => parts.get(i)))
  }
}

async function send (data, { have = [], tamper, maxBytes, receiverFirst = true } = {}) {
  const { a, b } = pair({ tamper })
  const id = crypto.randomBytes(16)
  const source = tr.bufferSource(data)
  const expected = tr.sha256(await tr.hashList(source, SMALL))
  const sink = memSink()
  for (const i of have) sink.parts.set(i, data.subarray(i * SMALL, (i + 1) * SMALL))
  const sender = new tr.Sender(a.t, id, source, { chunkSize: SMALL })
  const receiver = new tr.Receiver(b.t, id, expected, sink, { maxBytes, have })
  if (receiverFirst) b.mux.add(id, receiver)
  a.mux.add(id, sender)
  await sender.start()
  if (!receiverFirst) b.mux.add(id, receiver)
  const [s, r] = await Promise.allSettled([sender.done, receiver.done])
  return { s, r, sink, sender }
}

test('a share arrives whole, chunk by chunk, compressed in transit', async () => {
  const data = Buffer.concat([crypto.randomBytes(3 * SMALL), Buffer.alloc(2 * SMALL + 123, 7)])
  const { s, r, sink, sender } = await send(data)
  assert.equal(s.status, 'fulfilled')
  assert.equal(r.status, 'fulfilled')
  assert.ok(sink.joined().equals(data))
  // the zeros compressed: fewer bytes on the wire than the data
  assert.ok(sender.bytes < data.length)
})

test('a message for a share not added yet waits for it', async () => {
  const data = crypto.randomBytes(2 * SMALL)
  const { r, sink } = await send(data, { receiverFirst: false })
  assert.equal(r.status, 'fulfilled')
  assert.ok(sink.joined().equals(data))
})

test('resume: only the missing chunks move', async () => {
  const data = crypto.randomBytes(6 * SMALL)
  const { r, sink, sender } = await send(data, { have: [0, 1, 2, 4] })
  assert.equal(r.status, 'fulfilled')
  assert.equal(sender.sent, 2)
  assert.ok(sink.joined().equals(data))
})

test('a damaged chunk is thrown away and asked for again', async () => {
  const data = crypto.randomBytes(3 * SMALL)
  let hits = 0
  const tamper = buf => {
    if (buf[0] === tr.T.CHUNK && buf.readUInt32BE(17) === 1 && hits++ < 2) buf[buf.length - 1] ^= 0xff
    return buf
  }
  const { r, sink } = await send(data, { tamper })
  assert.equal(r.status, 'fulfilled')
  assert.equal(hits, 3)
  assert.ok(sink.joined().equals(data))
})

test('three bad copies of one chunk end the share as damaged', async () => {
  const data = crypto.randomBytes(3 * SMALL)
  const tamper = buf => {
    if (buf[0] === tr.T.CHUNK && buf.readUInt32BE(17) === 2) buf[buf.length - 1] ^= 0xff
    return buf
  }
  const { s, r } = await send(data, { tamper })
  assert.equal(r.status, 'rejected')
  assert.equal(r.reason.code, 'damaged')
  assert.equal(s.status, 'rejected') // the sender was told
})

test('a hash list that is not the one offered is refused', async () => {
  const data = crypto.randomBytes(2 * SMALL)
  const tamper = buf => {
    if (buf[0] === tr.T.MANIFEST) buf[buf.length - 1] ^= 1
    return buf
  }
  const { r } = await send(data, { tamper })
  assert.equal(r.status, 'rejected')
  assert.equal(r.reason.code, 'damaged')
})

test('a share bigger than the limit is refused before any chunk', async () => {
  const data = crypto.randomBytes(2 * SMALL)
  const { r, sender } = await send(data, { maxBytes: SMALL })
  assert.equal(r.status, 'rejected')
  assert.equal(r.reason.code, 'too_big')
  assert.equal(sender.sent, 0)
})

test('decompression is capped at the declared size', () => {
  const bomb = zlib.deflateRawSync(Buffer.alloc(8 * 1024 * 1024))
  assert.equal(tr.unpack(1, bomb, 1024), null) // more output than declared
  const ok = tr.pack(Buffer.alloc(1000, 1))
  assert.equal(ok.flags, 1)
  assert.equal(tr.unpack(1, ok.data, 1000).length, 1000)
  assert.equal(tr.unpack(1, ok.data, 999), null)
  const rnd = crypto.randomBytes(1000)
  const stored = tr.pack(rnd)
  assert.equal(stored.flags, 0)
  assert.equal(tr.unpack(0, stored.data, 999), null)
  assert.equal(tr.unpack(7, stored.data, 1000), null)
  assert.equal(tr.unpack(1, Buffer.from('not deflate'), 10), null)
})

test('a sender waits for the link to drain before it sends the next chunk (R8-FHDIRECT-NODE-1)', async () => {
  const id = crypto.randomBytes(16)
  const sent = []
  let release = null
  const t = {
    send: b => { sent.push(b); return false }, // the link's buffer is always full
    drain: () => new Promise(resolve => { release = resolve })
  }
  const data = crypto.randomBytes(SMALL * 3)
  const sender = new tr.Sender(t, id, tr.bufferSource(data), { chunkSize: SMALL })
  await sender.start()
  const before = sent.length
  const want = Buffer.alloc(2 + 4 * 3)
  want.writeUInt16BE(3, 0)
  for (let i = 0; i < 3; i++) want.writeUInt32BE(i, 2 + 4 * i)
  const done = sender.onMessage(tr.T.WANT, want)
  for (let i = 0; i < 20; i++) await new Promise(resolve => setImmediate(resolve))
  assert.equal(sent.length - before, 1, 'one chunk out, then it waits')
  release()
  for (let i = 0; i < 20; i++) await new Promise(resolve => setImmediate(resolve))
  assert.equal(sent.length - before, 2)
  release()
  for (let i = 0; i < 20; i++) await new Promise(resolve => setImmediate(resolve))
  release()
  await done
  assert.equal(sent.length - before, 3)
})

test('a want out of range, or a chunk nobody asked for, is damage', async () => {
  const id = crypto.randomBytes(16)
  const sent = []
  const sender = new tr.Sender({ send: b => sent.push(b) }, id, tr.bufferSource(Buffer.alloc(10)), { chunkSize: SMALL })
  await sender.start()
  const want = Buffer.alloc(6)
  want.writeUInt16BE(1, 0)
  want.writeUInt32BE(5, 2)
  await assert.rejects(sender.onMessage(tr.T.WANT, want), /out of range/)
  const big = Buffer.alloc(2 + 4 * 17)
  big.writeUInt16BE(17, 0)
  await assert.rejects(sender.onMessage(tr.T.WANT, big), /bad want/)

  const receiver = new tr.Receiver({ send: () => {} }, id, tr.sha256(sender.hashes), tr.nullSink())
  const m = sent[0].subarray(17)
  await receiver.onMessage(tr.T.MANIFEST, m)
  const stray = Buffer.alloc(9 + 10)
  stray.writeUInt32BE(3, 0)
  await assert.rejects(receiver.onMessage(tr.T.CHUNK, stray), /nobody asked/)
})

test('the file sink writes chunks at their offsets in a .part file', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'fhd-'))
  try {
    const p = path.join(dir, 'share.part')
    const sink = tr.fileSink(p)
    await sink.write(1, 4, Buffer.from('5678'))
    await sink.write(0, 0, Buffer.from('1234'))
    await sink.finish()
    assert.equal(fs.readFileSync(p, 'utf8'), '12345678')
  } finally {
    fs.rmSync(dir, { recursive: true, force: true })
  }
})

test('the Test payload is the same on both houses', async () => {
  const seed = Buffer.from('00112233445566778899aabbccddeeff01', 'hex')
  const a = await tr.hashList(tr.testSource(seed, 3 * tr.CHUNK_SIZE + 5))
  const b = await tr.hashList(tr.testSource(seed, 3 * tr.CHUNK_SIZE + 5))
  assert.ok(a.equals(b))
  assert.equal(a.length, 4 * 32)
})

// ─── shares: several files over one link (FRIEND-SHARES 5.3) ─────────────

function tmpFiles (sizes) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'fhshare-'))
  return sizes.map((n, i) => {
    const p = path.join(dir, `item-${i}`)
    fs.writeFileSync(p, crypto.randomBytes(n))
    return p
  })
}

async function shareOnce (files, { skip = new Set(), haveFor, expected, tamperIndex, mutate, onSent } = {}) {
  const { a, b } = pair()
  const sid = crypto.randomBytes(16)
  const items = files.map(p => ({ source: tr.fileSource(p, fs.statSync(p).size) }))
  const sender = new tr.ShareSender(a.mux, a.t, sid, items, { chunkSize: SMALL, onSent })
  // What the offer carries: the index's SHA-256, computed the same way core does.
  const index = Buffer.concat(files.map(p => {
    const e = Buffer.alloc(40)
    const data = fs.readFileSync(p)
    e.writeBigUInt64BE(BigInt(data.length), 0)
    const hs = []
    for (let o = 0; o < Math.max(1, data.length); o += SMALL) hs.push(tr.sha256(data.subarray(o, o + SMALL)))
    tr.sha256(Buffer.concat(hs)).copy(e, 8)
    return e
  }))
  const sinks = new Map()
  const landed = []
  const chunks = []
  const receiver = new tr.ShareReceiver(b.mux, b.t, sid, expected || tr.sha256(index), files.length, {
    skip,
    sinkFor: i => { const s = memSink(); sinks.set(i, s); return s },
    haveFor: haveFor || (() => []),
    onChunk: (i, c) => chunks.push([i, c]),
    onItem: async (i, entry) => landed.push([i, entry.size])
  })
  a.mux.add(sid, sender)
  b.mux.add(sid, receiver)
  const offered = await sender.start()
  assert.deepEqual(offered, tr.sha256(index))
  if (mutate) mutate()
  const [s, r] = await Promise.allSettled([sender.done, receiver.done])
  return { s, r, sinks, landed, chunks }
}

test('a share of several files arrives item by item, skipping what is held', async () => {
  const files = tmpFiles([200 * 1024, 5, 0])
  const { s, r, sinks, landed } = await shareOnce(files, { skip: new Set([1]) })
  assert.equal(r.status, 'fulfilled')
  assert.equal(s.status, 'fulfilled')
  assert.deepEqual(landed.map(x => x[0]), [0, 2])
  assert.deepEqual(sinks.get(0).joined(), fs.readFileSync(files[0]))
  assert.ok(!sinks.has(1))
})

test('a share resumes from a have-list: only the missing chunks move', async () => {
  const files = tmpFiles([4 * SMALL])
  const { r, chunks } = await shareOnce(files, { haveFor: () => [0, 1, 2] })
  assert.equal(r.status, 'fulfilled')
  assert.deepEqual(chunks, [[0, 3]])
})

test('an index that is not the one offered is refused before anything moves', async () => {
  const files = tmpFiles([1000])
  const { r, landed } = await shareOnce(files, { expected: crypto.randomBytes(32) })
  assert.equal(r.status, 'rejected')
  assert.equal(r.reason.code, 'damaged')
  assert.equal(landed.length, 0)
})

test('a file changed while it is sent fails, never a mixed file', async () => {
  const files = tmpFiles([3 * SMALL])
  const { r, landed } = await shareOnce(files, {
    // After the index is made: the content changes in place.
    mutate: () => fs.writeFileSync(files[0], crypto.randomBytes(3 * SMALL))
  })
  assert.equal(r.status, 'rejected')
  assert.equal(landed.length, 0)
})

test('the speed cap paces a share, and no cap sends at once', async () => {
  assert.equal(tr.pacer(null), null)
  let clock = 0
  const slept = []
  const take = tr.pacer(8, { now: () => clock, sleep: async ms => { slept.push(ms); clock += ms } }) // 1 MB/s
  await take(1000 * 1000)          // the first second's worth: no wait
  assert.deepEqual(slept, [])
  await take(500 * 1000)           // half a second more
  assert.equal(slept.reduce((a, b) => a + b, 0), 500)
  const files = tmpFiles([3 * SMALL])
  const { r } = await shareOnce(files)
  assert.equal(r.status, 'fulfilled')
})

test('the sender reports what it sent, chunk by chunk (the house limit pauses on it)', async () => {
  const files = tmpFiles([2 * SMALL + 7, 10])
  const sent = []
  const { r } = await shareOnce(files, { onSent: n => sent.push(n) })
  assert.equal(r.status, 'fulfilled')
  assert.equal(sent.reduce((x, y) => x + y, 0), 2 * SMALL + 7 + 10)
})

// ─── R8M-DIRECT-1 / -2: one chunk in flight, bounded backlog ──────────────

// A transport whose link is always "full": send() says so and drain() takes a
// moment. Counts the chunks sent and not yet drained, and concurrent reads.
function slowLink () {
  const st = { sent: [], unsent: 0, maxUnsent: 0, reads: 0, maxReads: 0 }
  st.t = {
    send (buf) {
      if (buf[0] === tr.T.CHUNK) { st.unsent++; st.maxUnsent = Math.max(st.maxUnsent, st.unsent) }
      st.sent.push(buf[0])
      return buf[0] === tr.T.CHUNK ? false : true
    },
    drain: () => new Promise(resolve => setTimeout(() => { st.unsent = 0; resolve() }, 2))
  }
  st.watch = src => ({
    total: src.total,
    read: async (o, l) => {
      st.reads++; st.maxReads = Math.max(st.maxReads, st.reads)
      try { await new Promise(r => setImmediate(r)); return await src.read(o, l) } finally { st.reads-- }
    }
  })
  return st
}

function want (shareId, index) {
  const b = Buffer.alloc(17 + 2 + 4)
  b[0] = tr.T.WANT
  shareId.copy(b, 1)
  b.writeUInt16BE(1, 17)
  b.writeUInt32BE(index, 19)
  return b
}

test('64 WANTs held for an item, then its OPEN: never more than one chunk in flight', async () => {
  const files = tmpFiles([4 * SMALL])
  const st = slowLink()
  const mux = new tr.Mux(st.t)
  const sid = crypto.randomBytes(16)
  const items = files.map(p => ({ source: st.watch(tr.fileSource(p, fs.statSync(p).size)) }))
  const ss = new tr.ShareSender(mux, st.t, sid, items, { chunkSize: SMALL })
  mux.shares.set(sid.toString('hex'), ss)
  const id0 = tr.itemId(sid, 0)
  for (let i = 0; i < 64; i++) await mux.onMessage(want(id0, i % 4))
  assert.equal(mux.held.length, 64)
  const open = Buffer.alloc(17 + 4)
  open[0] = tr.S.OPEN
  sid.copy(open, 1)
  await mux.onMessage(open)
  // a live message right behind the held ones waits for them
  await mux.onMessage(want(id0, 0))
  while (mux.draining) await mux.draining
  assert.equal(st.maxUnsent, 1)
  assert.equal(st.maxReads, 1)
  assert.equal(st.sent.filter(x => x === tr.T.CHUNK).length, 65)
})

test('a sender holds a few requests and refuses the rest, one chunk at a time', async () => {
  const st = slowLink()
  const id = crypto.randomBytes(16)
  const sender = new tr.Sender(st.t, id, st.watch(tr.bufferSource(crypto.randomBytes(4 * SMALL))), { chunkSize: SMALL })
  const body = want(id, 0).subarray(17)
  const calls = []
  for (let i = 0; i < 40; i++) calls.push(sender.onMessage(tr.T.WANT, body).then(() => 'ok', e => e.message))
  const res = await Promise.all(calls)
  assert.equal(res.filter(x => x === 'ok').length, tr.SERVE_QUEUE_MAX)
  assert.equal(res.filter(x => x !== 'ok').length, 40 - tr.SERVE_QUEUE_MAX)
  assert.equal(st.maxUnsent, 1)
  assert.equal(st.maxReads, 1)
})

test('many callers of a file source open the file once', async () => {
  const files = tmpFiles([2 * SMALL])
  const src = tr.fileSource(files[0], 2 * SMALL)
  const parts = await Promise.all([0, 1, 2, 3, 4].map(() => src.read(0, SMALL)))
  assert.equal(parts.length, 5)
  await src.close()
  const again = await src.read(0, 10)
  assert.equal(again.length, 10)
  await src.close()
})

test('the inbound backlog pauses the stream, then ends the link past the hard limit', async () => {
  let release
  const gate = new Promise(r => { release = r })
  const ev = []
  const handled = []
  const q = new tr.InboundQueue(async b => { handled.push(b.length); await gate }, {
    pauseMessages: 4, maxMessages: 10,
    onEnd: () => ev.push('end'), pause: () => ev.push('pause'), resume: () => ev.push('resume')
  })
  for (let i = 0; i < 4; i++) q.push(Buffer.alloc(5))
  assert.deepEqual(ev, ['pause'])
  for (let i = 0; i < 10; i++) q.push(Buffer.alloc(5))
  assert.ok(ev.includes('end'))
  release()
  await new Promise(r => setTimeout(r, 10))
  // after the link ended nothing queued is handled
  assert.ok(handled.length <= 1)
})

test('the inbound queue resumes the stream once it has drained, in order', async () => {
  const ev = []
  const seen = []
  const q = new tr.InboundQueue(async b => { seen.push(b[0]) }, {
    pauseMessages: 4, pause: () => ev.push('pause'), resume: () => ev.push('resume')
  })
  for (let i = 0; i < 6; i++) q.push(Buffer.from([i]))
  await new Promise(r => setTimeout(r, 10))
  assert.deepEqual(seen, [0, 1, 2, 3, 4, 5])
  assert.deepEqual(ev, ['pause', 'resume'])
})
