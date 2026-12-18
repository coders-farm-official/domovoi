'use strict'
// The transfer engine: chunked, resumable, every chunk hashed, every chunk
// compressed in transit (or sent "stored" when deflate saves nothing), and
// decompression capped at the chunk's declared size.
//
// It runs over any message transport ({ send(buf), on('message') }): on a
// house, the encrypted direct stream (secret-stream over UDX). The
// receiver pulls: it asks for the chunks it doesn't have, a window at a
// time, so it controls the pace and its own disk. The sender's whole
// chunk-hash list goes first, and its SHA-256 must equal the one the
// receiver was told over Tor (the signed share offer; for a Test, both
// sides derive it from the attempt).
//
// Messages: type u8, share_id[16], then
//   0x10 MANIFEST  total u64, chunk_size u32, count u32, hashes[count * 32]
//   0x11 WANT      n u16 (1..WINDOW), index u32 * n
//   0x12 CHUNK     index u32, flags u8 (0 stored, 1 deflate), raw_len u32, data
//   0x13 DONE
//   0x14 ABORT     reason u8

const crypto = require('node:crypto')
const zlib = require('node:zlib')

const CHUNK_SIZE = 1024 * 1024
const WINDOW = 16
// Requests a sender will hold while it serves one (R8M-DIRECT-1).
const SERVE_QUEUE_MAX = WINDOW
const BAD_PER_CHUNK = 3
const BAD_PER_SHARE = 64
const T = Object.freeze({ MANIFEST: 0x10, WANT: 0x11, CHUNK: 0x12, DONE: 0x13, ABORT: 0x14 })
const ABORT = Object.freeze({ DAMAGED: 1, TOO_BIG: 2, CANCELLED: 3, PROTOCOL: 4, DISK: 5 })
const ABORT_NAMES = Object.freeze({ 1: 'damaged', 2: 'too_big', 3: 'cancelled', 4: 'damaged', 5: 'disk_full' })

class TransferError extends Error {
  constructor (code, message) {
    super(message || code)
    this.code = code
  }
}

function sha256 (b) {
  return crypto.createHash('sha256').update(b).digest()
}

function chunkLength (total, chunkSize, index) {
  const start = index * chunkSize
  return Math.max(0, Math.min(chunkSize, total - start))
}

function chunkCount (total, chunkSize) {
  return Math.max(1, Math.ceil(total / chunkSize))
}

function head (type, shareId, extra) {
  const b = Buffer.alloc(17 + extra)
  b[0] = type
  shareId.copy(b, 1)
  return b
}

// Deflate a chunk; "stored" when that saves nothing.
function pack (raw) {
  const d = zlib.deflateRawSync(raw, { level: 6 })
  return d.length < raw.length ? { flags: 1, data: d } : { flags: 0, data: raw }
}

// The raw chunk, or null when it isn't exactly `rawLen` bytes once
// unpacked: more output than declared is a bad chunk, never a bigger buffer.
function unpack (flags, data, rawLen) {
  if (flags === 0) return data.length === rawLen ? data : null
  if (flags !== 1 || data.length > rawLen + 1024) return null
  try {
    const out = zlib.inflateRawSync(data, { maxOutputLength: Math.max(1, rawLen) })
    return out.length === rawLen ? out : null
  } catch {
    return null
  }
}

// A source: { total, read(offset, length) -> Promise<Buffer> }.
function bufferSource (buf) {
  return { total: buf.length, read: async (o, n) => buf.subarray(o, o + n) }
}

// The deterministic Test payload: AES-256-CTR of zeros, chunk by chunk,
// keyed by `seed`, so both houses can compute its hash list.
function testSource (seed, total, chunkSize = CHUNK_SIZE) {
  const key = sha256(Buffer.concat([Buffer.from('domovoi-fh-test-payload', 'ascii'), seed]))
  return {
    total,
    read: async (offset, length) => {
      const index = Math.floor(offset / chunkSize)
      const iv = Buffer.alloc(16)
      iv.writeUInt32BE(index, 12)
      const c = crypto.createCipheriv('aes-256-ctr', key, iv)
      return Buffer.concat([c.update(Buffer.alloc(length)), c.final()])
    }
  }
}

async function hashList (source, chunkSize = CHUNK_SIZE) {
  const count = chunkCount(source.total, chunkSize)
  const out = Buffer.alloc(count * 32)
  for (let i = 0; i < count; i++) {
    const n = chunkLength(source.total, chunkSize, i)
    sha256(await source.read(i * chunkSize, n)).copy(out, i * 32)
  }
  return out
}

// The speed cap ("use at most N Mbit/s"): a token bucket of one second's
// worth, so a share never goes faster than the household asked. Null: no
// cap. `now` and `sleep` are for tests.
// `mbit` may be a function, read again for every chunk: a live call caps a
// share while it lasts (1.6.0, CALLS.md 4.6), whatever the household's own
// cap is; null from it means no cap for that chunk.
function pacer (mbit, { now = () => Date.now(), sleep = ms => new Promise(resolve => setTimeout(resolve, ms)) } = {}) {
  if (!mbit) return null
  const cap = typeof mbit === 'function' ? mbit : () => mbit
  let tokens = null
  let last = now()
  return async function take (n) {
    for (;;) {
      const m = cap()
      if (!m) return
      const rate = m * 1000 * 1000 / 8 / 1000 // bytes per millisecond
      const t = now()
      tokens = tokens === null ? rate * 1000 : Math.min(rate * 1000, tokens + (t - last) * rate)
      last = t
      if (tokens >= n || tokens >= rate * 1000) { tokens -= n; return }
      await sleep(Math.ceil((n - tokens) / rate))
    }
  }
}

class Sender {
  constructor (transport, shareId, source, { chunkSize = CHUNK_SIZE, pace = null, onSent = null } = {}) {
    this.t = transport
    this.shareId = shareId
    this.source = source
    this.chunkSize = chunkSize
    this.pace = pace
    this.onSent = onSent
    this.count = chunkCount(source.total, chunkSize)
    this.sent = 0
    this.bytes = 0
    // Requests are served one at a time, whatever called onMessage and how
    // often (R8M-DIRECT-1): never more than one chunk read and unsent.
    this._tail = Promise.resolve()
    this._queued = 0
    // A receiver may ask again for a damaged chunk, but not for ever.
    this.budget = this.count * (BAD_PER_CHUNK + 1) + BAD_PER_SHARE
    this.done = new Promise((resolve, reject) => { this._resolve = resolve; this._reject = reject })
  }

  async start () {
    this.hashes = await hashList(this.source, this.chunkSize)
    const m = head(T.MANIFEST, this.shareId, 16 + this.hashes.length)
    m.writeBigUInt64BE(BigInt(this.source.total), 17)
    m.writeUInt32BE(this.chunkSize, 25)
    m.writeUInt32BE(this.count, 29)
    this.hashes.copy(m, 33)
    this.t.send(m)
    return sha256(this.hashes)
  }

  async onMessage (type, body) {
    if (type === T.DONE) return this._resolve({ bytes: this.bytes, chunks: this.sent })
    if (type === T.ABORT) return this._reject(new TransferError(ABORT_NAMES[body[0]] || 'damaged', 'the other house stopped'))
    if (type !== T.WANT || body.length < 2) throw new TransferError('damaged', 'unexpected message')
    const n = body.readUInt16BE(0)
    if (n < 1 || n > WINDOW || body.length !== 2 + 4 * n) throw new TransferError('damaged', 'bad want')
    // A receiver has at most WINDOW chunks outstanding, so it never has more
    // requests waiting than this; past it the link is damaged.
    if (this._queued >= SERVE_QUEUE_MAX) throw new TransferError('damaged', 'asked too often')
    this._queued++
    const run = this._tail.then(() => this._serve(body, n))
    this._tail = run.catch(() => {})
    try { await run } finally { this._queued-- }
  }

  async _serve (body, n) {
    for (let k = 0; k < n; k++) {
      if (this.failed) return
      const index = body.readUInt32BE(2 + 4 * k)
      if (index >= this.count) throw new TransferError('damaged', 'want out of range')
      if (--this.budget < 0) throw new TransferError('damaged', 'asked too often')
      const len = chunkLength(this.source.total, this.chunkSize, index)
      const raw = await this.source.read(index * this.chunkSize, len)
      const { flags, data } = pack(raw)
      const c = head(T.CHUNK, this.shareId, 9 + data.length)
      c.writeUInt32BE(index, 17)
      c[21] = flags
      c.writeUInt32BE(len, 22)
      data.copy(c, 26)
      if (this.pace) await this.pace(c.length)
      // Never more than this chunk unsent: when the link's buffer is full,
      // wait for it to drain before reading and sending the next one
      // (R8-FHDIRECT-NODE-1). A transport without drain() (the tests) sends on.
      if (this.t.send(c) === false && this.t.drain) await this.t.drain()
      if (this.onSent) this.onSent(len)
      this.sent++
      this.bytes += c.length
    }
  }

  fail (err) { this.failed = true; this._reject(err) }
}

class Receiver {
  // sink: { write(index, offset, buf) -> Promise, finish() -> Promise }
  // have: the chunk indices already safely written (resume).
  constructor (transport, shareId, expectedHashListSha, sink, { maxBytes, have = [], onProgress } = {}) {
    this.t = transport
    this.shareId = shareId
    this.expected = expectedHashListSha
    this.sink = sink
    this.maxBytes = maxBytes
    this.have = new Set(have)
    this.onProgress = onProgress || (() => {})
    this.inflight = new Set()
    this.bad = new Map()
    this.badTotal = 0
    this.bytes = 0
    this.done = new Promise((resolve, reject) => { this._resolve = resolve; this._reject = reject })
  }

  async onMessage (type, body) {
    if (type === T.ABORT) return this._reject(new TransferError(ABORT_NAMES[body[0]] || 'damaged', 'the other house stopped'))
    if (type === T.MANIFEST) return this._manifest(body)
    if (type === T.CHUNK) return this._chunk(body)
    throw new TransferError('damaged', 'unexpected message')
  }

  _manifest (body) {
    if (this.hashes) throw new TransferError('damaged', 'second manifest')
    if (body.length < 16) throw new TransferError('damaged', 'short manifest')
    const total = Number(body.readBigUInt64BE(0))
    const chunkSize = body.readUInt32BE(8)
    const count = body.readUInt32BE(12)
    if (!Number.isSafeInteger(total) || chunkSize < 1 || chunkSize > CHUNK_SIZE ||
        count !== chunkCount(total, chunkSize) || body.length !== 16 + count * 32) {
      return this._abort(ABORT.PROTOCOL, 'damaged')
    }
    if (this.maxBytes !== undefined && total > this.maxBytes) return this._abort(ABORT.TOO_BIG, 'too_big')
    const hashes = body.subarray(16)
    if (!crypto.timingSafeEqual(sha256(hashes), this.expected)) return this._abort(ABORT.DAMAGED, 'damaged')
    for (const i of this.have) if (i >= count) this.have.delete(i)
    Object.assign(this, { total, chunkSize, count, hashes: Buffer.from(hashes) })
    return this._pull()
  }

  async _chunk (body) {
    if (!this.hashes || body.length < 9) throw new TransferError('damaged', 'chunk before manifest')
    const index = body.readUInt32BE(0)
    const flags = body[4]
    const rawLen = body.readUInt32BE(5)
    if (!this.inflight.has(index)) throw new TransferError('damaged', 'a chunk nobody asked for')
    this.inflight.delete(index)
    const want = chunkLength(this.total, this.chunkSize, index)
    const raw = rawLen === want ? unpack(flags, body.subarray(9), rawLen) : null
    const good = raw && crypto.timingSafeEqual(sha256(raw), this.hashes.subarray(index * 32, index * 32 + 32))
    if (!good) {
      const n = (this.bad.get(index) || 0) + 1
      this.bad.set(index, n)
      this.badTotal++
      if (n >= BAD_PER_CHUNK || this.badTotal >= BAD_PER_SHARE) return this._abort(ABORT.DAMAGED, 'damaged')
      return this._pull()
    }
    try {
      await this.sink.write(index, index * this.chunkSize, raw)
    } catch {
      return this._abort(ABORT.DISK, 'disk_full')
    }
    this.have.add(index)
    this.bytes += body.length
    this.onProgress({ index, have: this.have.size, count: this.count })
    return this._pull()
  }

  async _pull () {
    if (this.have.size === this.count) {
      if (this._finished) return
      this._finished = true
      await this.sink.finish()
      this.t.send(head(T.DONE, this.shareId, 0))
      return this._resolve({ bytes: this.bytes, chunks: this.count })
    }
    const ask = []
    for (let i = 0; i < this.count && this.inflight.size + ask.length < WINDOW; i++) {
      if (!this.have.has(i) && !this.inflight.has(i)) ask.push(i)
    }
    if (!ask.length) return
    const w = head(T.WANT, this.shareId, 2 + 4 * ask.length)
    w.writeUInt16BE(ask.length, 17)
    ask.forEach((i, k) => { w.writeUInt32BE(i, 19 + 4 * k); this.inflight.add(i) })
    this.t.send(w)
  }

  _abort (code, name) {
    const a = head(T.ABORT, this.shareId, 1)
    a[17] = code
    this.t.send(a)
    this._reject(new TransferError(name))
  }

  fail (err) { this._reject(err) }
}

// Routes the messages on one stream to the shares on it: each share id is
// either sent here or received here, never both. A message for a share
// not added yet (the other house started a moment earlier) waits, up to
// MUX_HOLD messages and MUX_HOLD_BYTES; past that the link is damaged.
const MUX_HOLD = 64
const MUX_HOLD_BYTES = 4 * 1024 * 1024

class Mux {
  constructor (transport) {
    this.t = transport
    this.shares = new Map()
    this.held = []
    this.heldBytes = 0
    this.pending = []
    this.draining = null
  }

  add (shareId, endpoint) {
    const k = shareId.toString('hex')
    this.shares.set(k, endpoint)
    const now = this.held.filter(m => m.k === k)
    this.held = this.held.filter(m => m.k !== k)
    for (const m of now) {
      this.heldBytes -= m.buf.length
      this.pending.push({ endpoint, buf: m.buf })
    }
    if (this.pending.length && !this.draining) this.draining = Promise.resolve().then(() => this._drain())
  }

  // Held messages go to their share one at a time, awaited, in the order they
  // arrived and ahead of anything newer: the same pace as live ones, so a
  // share never has several chunks in flight (R8M-DIRECT-1).
  async _drain () {
    try {
      while (this.pending.length) {
        const m = this.pending.shift()
        await this._deliver(m.endpoint, m.buf)
      }
    } finally {
      this.draining = null
    }
  }

  // The link is over: nothing held or waiting is handed on any more.
  close () {
    this.closed = true
    this.held = []
    this.heldBytes = 0
    this.pending = []
  }

  async onMessage (buf) {
    while (this.draining) await this.draining
    if (this.closed) return
    if (buf.length < 17) throw new TransferError('damaged', 'short message')
    const k = buf.subarray(1, 17).toString('hex')
    const endpoint = this.shares.get(k)
    if (!endpoint) {
      if (this.held.length >= MUX_HOLD || this.heldBytes + buf.length > MUX_HOLD_BYTES) {
        throw new TransferError('damaged', 'unknown share')
      }
      this.held.push({ k, buf })
      this.heldBytes += buf.length
      return
    }
    return this._deliver(endpoint, buf)
  }

  async _deliver (endpoint, buf) {
    try {
      await endpoint.onMessage(buf[0], buf.subarray(17))
    } catch (err) {
      endpoint.fail(err instanceof TransferError ? err : new TransferError('damaged', err.message))
    }
  }
}

// The messages that arrived on one link and wait their turn: handled one at
// a time, in order. While the handler at the head is slow (the link is full,
// an item is being hashed) the stream is paused past a modest backlog, so the
// transport's own window holds the other house back; a peer that keeps
// sending anyway, or a backlog past the hard limit, ends the link, and what
// is queued is dropped with it (R8M-DIRECT-2).
const QUEUE_PAUSE_MESSAGES = 64
const QUEUE_PAUSE_BYTES = 8 * 1024 * 1024
const QUEUE_MAX_MESSAGES = 1024
const QUEUE_MAX_BYTES = 40 * 1024 * 1024

class InboundQueue {
  // handle(buf) -> Promise. onEnd(): the link is to end (overflow or a
  // handler error). pause()/resume(): the stream's flow control.
  constructor (handle, { onEnd, pause = () => {}, resume = () => {}, pauseMessages = QUEUE_PAUSE_MESSAGES, pauseBytes = QUEUE_PAUSE_BYTES, maxMessages = QUEUE_MAX_MESSAGES, maxBytes = QUEUE_MAX_BYTES } = {}) {
    Object.assign(this, { handle, onEnd, _pause: pause, _resume: resume, pauseMessages, pauseBytes, maxMessages, maxBytes })
    this.tail = Promise.resolve()
    this.count = 0
    this.bytes = 0
    this.paused = false
    this.stopped = false
  }

  push (buf) {
    if (this.stopped) return
    this.count++
    this.bytes += buf.length
    if (this.count > this.maxMessages || this.bytes > this.maxBytes) return this._end()
    if (!this.paused && (this.count >= this.pauseMessages || this.bytes >= this.pauseBytes)) {
      this.paused = true
      this._pause()
    }
    this.tail = this.tail.then(async () => {
      try {
        if (!this.stopped) await this.handle(buf)
      } finally {
        this.count--
        this.bytes -= buf.length
        if (this.paused && !this.stopped && this.count < this.pauseMessages / 2 && this.bytes < this.pauseBytes / 2) {
          this.paused = false
          this._resume()
        }
      }
    }).catch(() => this._end())
  }

  _end () {
    this.stop()
    if (this.onEnd) this.onEnd()
  }

  // Nothing queued is handled after this.
  stop () { this.stopped = true }
}

// A sink that writes a `.part` file at chunk offsets (inbox staging).
function fileSink (path) {
  const fsp = require('node:fs/promises')
  let fh = null
  return {
    write: async (index, offset, buf) => {
      if (!fh) fh = await fsp.open(path, 'a+').then(h => h.close()).then(() => fsp.open(path, 'r+'))
      await fh.write(buf, 0, buf.length, offset)
    },
    finish: async () => { if (fh) { await fh.sync(); await fh.close(); fh = null } }
  }
}

// A sink that only counts (the Test: nothing is kept).
function nullSink () {
  return { write: async () => {}, finish: async () => {} }
}

// ─── shares: several files over one link (FRIEND-SHARES 5.3) ─────────────
//
// A share's photos or files each move as their own transfer above, on a
// sub-id of their own: SHA-256(share_id || index u32)[:16]. On the share's
// id itself:
//   0x15 INDEX  count u32, then per item: size u64, digest[32] (the SHA-256
//               of that item's chunk-hash list). Its SHA-256 is the
//               hashlist the signed offer carried: the receiver checks it
//               before it asks for anything.
//   0x16 OPEN   index u32: the receiver asks for one item (one at a time,
//               so it controls the pace and its disk).
//   0x13 DONE   the receiver has every item it wanted.
//   0x14 ABORT  reason u8.
const S = Object.freeze({ INDEX: 0x15, OPEN: 0x16 })
const INDEX_ENTRY = 40
const SHARE_ITEMS_MAX = 500

function itemId (shareId, index) {
  const b = Buffer.alloc(20)
  shareId.copy(b, 0)
  b.writeUInt32BE(index, 16)
  return sha256(b).subarray(0, 16)
}

// A file in the outbox staging folder (mounted read-only), read at
// offsets. Its size is the one core gave: a file that shrinks while it is
// sent fails here, one changed in place fails its hashes at the receiver.
function fileSource (filePath, size) {
  const fsp = require('node:fs/promises')
  let fh = null
  let opening = null
  return {
    total: size,
    read: async (offset, length) => {
      // One open, however many callers (R8M-DIRECT-1): a second open would
      // lose the first handle.
      if (!fh) opening = opening || fsp.open(filePath, 'r').then(h => { fh = h; return h }, e => { opening = null; throw e })
      if (!fh) await opening
      const buf = Buffer.alloc(length)
      const { bytesRead } = await fh.read(buf, 0, length, offset)
      if (bytesRead !== length) throw new TransferError('changed', 'the file changed while it was being sent')
      return buf
    },
    close: async () => {
      if (opening) await opening.catch(() => {})
      opening = null
      if (fh) { const h = fh; fh = null; await h.close() }
    }
  }
}

class ShareSender {
  // items: [{ source }], in index order. mbit: the speed cap, or null.
  constructor (mux, transport, shareId, items, { chunkSize = CHUNK_SIZE, mbit = null, onSent = null } = {}) {
    if (!items.length || items.length > SHARE_ITEMS_MAX) throw new TransferError('damaged', 'items')
    Object.assign(this, { mux, t: transport, shareId, items, chunkSize, pace: pacer(mbit), onSent })
    this.opened = new Map()
    this.bytes = 0
    this.done = new Promise((resolve, reject) => { this._resolve = resolve; this._reject = reject })
    this.done.catch(() => {})
  }

  async start () {
    const index = Buffer.alloc(this.items.length * INDEX_ENTRY)
    for (let i = 0; i < this.items.length; i++) {
      const src = this.items[i].source
      const digest = sha256(await hashList(src, this.chunkSize))
      index.writeBigUInt64BE(BigInt(src.total), i * INDEX_ENTRY)
      digest.copy(index, i * INDEX_ENTRY + 8)
    }
    const m = head(S.INDEX, this.shareId, 4 + index.length)
    m.writeUInt32BE(this.items.length, 17)
    index.copy(m, 21)
    this.t.send(m)
    return sha256(index)
  }

  async onMessage (type, body) {
    if (type === T.DONE) {
      await this._close()
      return this._resolve({ bytes: this.bytes, items: this.opened.size })
    }
    if (type === T.ABORT) return this.fail(new TransferError(ABORT_NAMES[body[0]] || 'damaged', 'the other house stopped'))
    if (type !== S.OPEN || body.length !== 4) throw new TransferError('damaged', 'unexpected message')
    const index = body.readUInt32BE(0)
    if (index >= this.items.length || this.opened.has(index)) throw new TransferError('damaged', 'bad open')
    const sender = new Sender(this.t, itemId(this.shareId, index), this.items[index].source,
      { chunkSize: this.chunkSize, pace: this.pace, onSent: this.onSent })
    this.opened.set(index, sender)
    sender.done.then(r => { this.bytes += r.bytes }, err => this.fail(err))
    // Added after its manifest is out: requests that came early (held by the
    // mux) are then served one at a time, never beside the hashing here.
    await sender.start()
    this.mux.add(sender.shareId, sender)
  }

  async _close () {
    for (const it of this.items) { if (it.source.close) await it.source.close().catch(() => {}) }
  }

  fail (err) {
    this._close().finally(() => this._reject(err))
  }
}

class ShareReceiver {
  // expected: the offer's hashlist (32 bytes); count: its item count.
  // opts: sinkFor(i), haveFor(i) -> chunk indexes, skip (Set of indexes
  // already held here), maxItemBytes, onIndex(entries), onChunk(i, chunk),
  // onItem(i, entry) -> Promise (core checks and lands it).
  constructor (mux, transport, shareId, expected, count, opts) {
    Object.assign(this, { mux, t: transport, shareId, expected, count })
    this.o = Object.assign({ skip: new Set(), haveFor: () => [], onIndex: () => {}, onChunk: () => {}, onItem: async () => {} }, opts)
    this.done_ = new Set()
    this.bytes = 0
    this.done = new Promise((resolve, reject) => { this._resolve = resolve; this._reject = reject })
    this.done.catch(() => {})
  }

  async onMessage (type, body) {
    if (type === T.ABORT) return this._reject(new TransferError(ABORT_NAMES[body[0]] || 'damaged', 'the other house stopped'))
    if (type !== S.INDEX || this.entries) throw new TransferError('damaged', 'unexpected message')
    if (body.length !== 4 + this.count * INDEX_ENTRY || body.readUInt32BE(0) !== this.count) return this._abort(ABORT.PROTOCOL, 'damaged')
    const index = body.subarray(4)
    if (!crypto.timingSafeEqual(sha256(index), this.expected)) return this._abort(ABORT.DAMAGED, 'damaged')
    this.entries = []
    for (let i = 0; i < this.count; i++) {
      const size = Number(index.readBigUInt64BE(i * INDEX_ENTRY))
      if (!Number.isSafeInteger(size)) return this._abort(ABORT.PROTOCOL, 'damaged')
      this.entries.push({ size, digest: Buffer.from(index.subarray(i * INDEX_ENTRY + 8, i * INDEX_ENTRY + 40)) })
    }
    if (this.o.maxItemBytes !== undefined && this.entries.some(e => e.size > this.o.maxItemBytes)) return this._abort(ABORT.TOO_BIG, 'too_big')
    this.o.onIndex(this.entries)
    return this._next()
  }

  _next () {
    let i = 0
    while (i < this.count && (this.o.skip.has(i) || this.done_.has(i))) i++
    if (i >= this.count) {
      this.t.send(head(T.DONE, this.shareId, 0))
      return this._resolve({ bytes: this.bytes, items: this.done_.size })
    }
    const entry = this.entries[i]
    const r = new Receiver(this.t, itemId(this.shareId, i), entry.digest, this.o.sinkFor(i), {
      maxBytes: entry.size, have: this.o.haveFor(i), onProgress: p => this.o.onChunk(i, p.index)
    })
    this.mux.add(r.shareId, r)
    r.done.then(async res => {
      this.bytes += res.bytes
      await this.o.onItem(i, entry)
      this.done_.add(i)
      return this._next()
    }).catch(err => this._reject(err instanceof TransferError ? err : new TransferError('damaged', err.message)))
    const o = head(S.OPEN, this.shareId, 4)
    o.writeUInt32BE(i, 17)
    this.t.send(o)
  }

  _abort (code, name) {
    const a = head(T.ABORT, this.shareId, 1)
    a[17] = code
    this.t.send(a)
    this._reject(new TransferError(name))
  }

  fail (err) { this._reject(err) }
}

// The chunk indexes set in a have-list bitmap (bit i of byte i >> 3, low
// bit first).
function bitsOf (buf) {
  const out = []
  if (!buf) return out
  for (let i = 0; i < buf.length * 8; i++) if (buf[i >> 3] & (1 << (i & 7))) out.push(i)
  return out
}

module.exports = {
  bitsOf,
  CHUNK_SIZE, WINDOW, SERVE_QUEUE_MAX, BAD_PER_CHUNK, BAD_PER_SHARE, T, S, ABORT, TransferError,
  Sender, Receiver, Mux, InboundQueue, pack, unpack, hashList, bufferSource, testSource, fileSink, nullSink,
  fileSource, itemId, ShareSender, ShareReceiver, pacer, chunkCount, chunkLength, sha256
}
