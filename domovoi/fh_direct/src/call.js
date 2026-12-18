'use strict'
// Calls from away (1.6.0, phase C3; design note CALLS.md 4.5): a call's
// audio on a connected link. Core hands the helper the room's sound as
// fixed-size PCM frames (20 ms, 16 kHz mono int16: 640 bytes); the helper
// encodes them as Opus and sends each as one of secret-stream's unordered
// messages (`stream.send`): no retransmission, no head-of-line blocking.
// What comes back is checked, put in order by a small jitter buffer,
// decoded, and handed to core as 640-byte PCM frames again. Core never
// parses a byte that came over UDP: it gets frames and checks their length.
//
// Inside each message (after secret-stream decrypts it):
//
//   cver  u8      1
//   kind  u8      1 audio, 2 keepalive, 3 report, 4 bye
//   seq   u32 BE  per direction, +1 per message
//   ts    u32 BE  audio clock in 16 kHz samples (audio only; 0 otherwise)
//   body          audio: one Opus packet, 1..400 bytes
//                 report: loss %, late %, jitter ms, buffer ms (u8, u8, u16, u16)
//                 keepalive, bye: empty
//
// Anything else is dropped and counted; 50 bad messages end the call
// (`damaged`). A repeat or a seq 64 behind the newest is dropped. A decoder
// error never reaches the helper: the packet is dropped and counted. The
// decode work is bounded: at most PACKETS_PER_SEC_MAX messages a second are
// looked at, the rest dropped. No message for LINK_LOST_MS ends the call
// (`link_lost`).

const CVER = 1
const KIND = Object.freeze({ AUDIO: 1, KEEPALIVE: 2, REPORT: 3, BYE: 4 })
const HEADER = 10
const BODY_MAX = 400
const REPORT_SIZE = 6
const FRAME_MS = 20
const SAMPLES = 320 // 20 ms at 16 kHz
const PCM_BYTES = SAMPLES * 2
const SEQ_WINDOW = 64
const BAD_MAX = 50
const PACKETS_PER_SEC_MAX = 120 // 50 a second is the call; the rest is slack
const KEEPALIVE_MS = 1000
const REPORT_MS = 2000
const LINK_LOST_MS = 10000
const JITTER_MIN_MS = 40
const JITTER_MAX_MS = 200
const JITTER_START_MS = 80
// How far past its depth the jitter buffer may run before the oldest goes.
const JITTER_SLACK_MS = 60
// A jump of the audio clock this big (in frames, 10 s) starts the buffer again.
const RESET_FRAMES = 500

class CallBad extends Error {}

function encode (kind, seq, ts = 0, body = Buffer.alloc(0)) {
  const out = Buffer.alloc(HEADER + body.length)
  out[0] = CVER
  out[1] = kind
  out.writeUInt32BE(seq >>> 0, 2)
  out.writeUInt32BE(ts >>> 0, 6)
  body.copy(out, HEADER)
  return out
}

// A message as { kind, seq, ts, body }, or CallBad.
function parse (buf) {
  if (!Buffer.isBuffer(buf)) buf = Buffer.from(buf)
  if (buf.length < HEADER) throw new CallBad('short')
  if (buf[0] !== CVER) throw new CallBad('cver')
  const kind = buf[1]
  const seq = buf.readUInt32BE(2)
  const ts = buf.readUInt32BE(6)
  const body = buf.subarray(HEADER)
  switch (kind) {
    case KIND.AUDIO:
      if (body.length < 1 || body.length > BODY_MAX) throw new CallBad('audio size')
      break
    case KIND.REPORT:
      if (body.length !== REPORT_SIZE) throw new CallBad('report size')
      break
    case KIND.KEEPALIVE:
    case KIND.BYE:
      if (body.length !== 0) throw new CallBad('body')
      break
    default:
      throw new CallBad('kind')
  }
  return { kind, seq, ts, body }
}

function report ({ loss = 0, late = 0, jitterMs = 0, bufferMs = 0 }) {
  const b = Buffer.alloc(REPORT_SIZE)
  b[0] = Math.max(0, Math.min(100, Math.round(loss)))
  b[1] = Math.max(0, Math.min(100, Math.round(late)))
  b.writeUInt16BE(Math.max(0, Math.min(65535, Math.round(jitterMs))), 2)
  b.writeUInt16BE(Math.max(0, Math.min(65535, Math.round(bufferMs))), 4)
  return b
}

function parseReport (body) {
  return { loss: body[0], late: body[1], jitterMs: body.readUInt16BE(2), bufferMs: body.readUInt16BE(4) }
}

// The replay and duplicate guard: a seq newer than any seen, or one of the
// last SEQ_WINDOW not seen before.
class SeqGuard {
  constructor () {
    this.newest = -1
    this.seen = new Set()
  }

  accept (seq) {
    if (this.newest < 0 || seq > this.newest) {
      this.newest = seq
      this.seen.add(seq)
      for (const s of this.seen) if (s <= seq - SEQ_WINDOW) this.seen.delete(s)
      return true
    }
    if (seq <= this.newest - SEQ_WINDOW || this.seen.has(seq)) return false
    this.seen.add(seq)
    return true
  }
}

// The jitter buffer: audio packets by their place on the audio clock
// (ts / SAMPLES: one per 20 ms frame), never by seq, which also counts
// keepalives and reports. Played out one per 20 ms tick, in order. Its
// depth adapts between 40 and 200 ms (starting at 80) to the arrival jitter
// it sees; when what it holds runs JITTER_SLACK_MS past that depth (the far
// end's clock a little fast, a burst after a stall) the oldest goes, so it
// never sits at its cap. A packet that arrives after its turn is late and
// dropped, never played out of order. A jump of more than RESET_FRAMES
// either way (the far end restarted its clock, or it wrapped after ~74 h)
// starts again from that packet. `pop` answers a packet's body, or null
// for one that never came (the caller plays silence for it).
class JitterBuffer {
  constructor ({ now = () => Date.now() } = {}) {
    this.now = now
    this.packets = new Map() // frame -> body
    this.next = null // the next frame to play
    this.newest = null
    this.targetMs = JITTER_START_MS
    this.jitterMs = 0
    this.lastArrival = null
    this.lastTs = null
    this.started = false
    this.counts = { received: 0, lost: 0, late: 0, dropped: 0 }
  }

  push (ts, body) {
    const t = this.now()
    if (this.lastArrival !== null && this.lastTs !== null) {
      // RFC 3550's interarrival jitter, in ms.
      const d = Math.abs((t - this.lastArrival) - (((ts - this.lastTs) | 0) / 16))
      this.jitterMs += (d - this.jitterMs) / 16
      this.targetMs = Math.max(JITTER_MIN_MS, Math.min(JITTER_MAX_MS, Math.round(this.jitterMs * 3 + JITTER_MIN_MS)))
    }
    this.lastArrival = t
    this.lastTs = ts
    const frame = Math.floor((ts >>> 0) / SAMPLES)
    if (this.next !== null && Math.abs(frame - this.next) > RESET_FRAMES) {
      this.packets.clear()
      this.next = null
      this.newest = null
      this.started = false
    }
    if (this.next !== null && frame < this.next) {
      this.counts.late += 1
      return false
    }
    if (this.packets.has(frame)) return false
    this.packets.set(frame, body)
    this.counts.received += 1
    if (this.next === null) this.next = frame
    if (this.newest === null || frame > this.newest) this.newest = frame
    // Held well past the depth: the oldest go (a hole is just skipped).
    while (this.packets.size > 1 && this.bufferedMs > this.targetMs + JITTER_SLACK_MS) {
      if (this.packets.delete(this.next)) this.counts.dropped += 1
      this.next += 1
    }
    return true
  }

  // How much audio it holds: from the next frame to the newest.
  // The packet due right after the one just popped, if it has come (for
  // in-band FEC of a lost frame). Never removes it.
  peek () {
    return this.next === null ? undefined : this.packets.get(this.next)
  }

  get bufferedMs () {
    if (this.next === null || !this.packets.size) return 0
    return (this.newest - this.next + 1) * FRAME_MS
  }

  // One 20 ms tick: undefined while it is filling to its depth, then a
  // body, or null for a packet that never came.
  pop () {
    if (!this.started) {
      if (this.next === null || this.bufferedMs < this.targetMs) return undefined
      this.started = true
    }
    if (this.next === null) return undefined
    if (!this.packets.size) {
      // Nothing held: the far end is quiet (DTX) or gone. Wait for it.
      this.started = false
      return undefined
    }
    const body = this.packets.get(this.next)
    this.packets.delete(this.next)
    this.next += 1
    if (body === undefined) {
      this.counts.lost += 1
      return null
    }
    return body
  }
}

// One live call on a connected link. `link`: { send(buf), on('message'),
// destroy() } (secret-stream). `codec`: { encode(pcm640) -> Buffer,
// decode(packet) -> Buffer (640 bytes) }. `onPcm(frame)`: a decoded frame
// for core. `onEnd(reason)`: once. `onReport(r)`: the far end's report.
class CallSession {
  constructor (link, codec, { onPcm, onEnd, onReport = () => {}, now = () => Date.now(), timers = true } = {}) {
    this.link = link
    this.codec = codec
    this.onPcm = onPcm
    this.onEnd = onEnd
    this.onReport = onReport
    this.now = now
    this.seq = 0
    this.ts = 0
    this.guard = new SeqGuard()
    this.jitter = new JitterBuffer({ now })
    this.counts = { bad: 0, decodeErrors: 0, overRate: 0, sent: 0, received: 0, fec: 0, concealed: 0, silent: 0 }
    this.lastHeard = now()
    this.lastSent = 0
    this.windowStart = now()
    this.windowCount = 0
    this.ended = false
    this.onMessage = (m) => this.receive(m)
    link.on('message', this.onMessage)
    this.timers = []
    if (timers) {
      this.timers.push(setInterval(() => this.tick(), FRAME_MS))
      this.timers.push(setInterval(() => this.housekeeping(), KEEPALIVE_MS / 2))
      this.timers.push(setInterval(() => this.sendReport(), REPORT_MS))
    }
  }

  _send (kind, ts, body) {
    if (this.ended) return
    try {
      this.link.send(encode(kind, this.seq, ts, body))
    } catch {}
    this.seq = (this.seq + 1) >>> 0
    this.lastSent = this.now()
    this.counts.sent += 1
  }

  // A 640-byte frame of the room, from core.
  pushPcm (frame) {
    if (this.ended || !Buffer.isBuffer(frame) || frame.length !== PCM_BYTES) return false
    // The audio clock moves with every frame of time, sent or not (DTX,
    // an encoder refusal): the far end sees the gap where it belongs.
    const ts = this.ts
    this.ts = (this.ts + SAMPLES) >>> 0
    let packet
    try {
      packet = this.codec.encode(frame)
    } catch {
      return false
    }
    if (!packet || !packet.length || packet.length > BODY_MAX) return false
    this._send(KIND.AUDIO, ts, Buffer.from(packet))
    return true
  }

  receive (raw) {
    if (this.ended) return
    const t = this.now()
    if (t - this.windowStart >= 1000) {
      this.windowStart = t
      this.windowCount = 0
    }
    this.windowCount += 1
    if (this.windowCount > PACKETS_PER_SEC_MAX) {
      this.counts.overRate += 1
      return
    }
    let msg
    try {
      msg = parse(raw)
    } catch {
      return this._bad()
    }
    if (!this.guard.accept(msg.seq)) return
    this.lastHeard = t
    this.counts.received += 1
    if (msg.kind === KIND.AUDIO) this.jitter.push(msg.ts, Buffer.from(msg.body))
    else if (msg.kind === KIND.REPORT) this.onReport(parseReport(msg.body))
    else if (msg.kind === KIND.BYE) this.end('ended', { tellFar: false })
  }

  _bad () {
    this.counts.bad += 1
    if (this.counts.bad >= BAD_MAX) this.end('damaged')
  }

  // One play-out tick: decode what's due. A lost packet (CALLS.md 4.5) is
  // recovered from the next packet's in-band FEC when that has arrived,
  // else concealed by Opus's own loss concealment; silence only when the
  // codec can do neither (F-6: 20 ms holes were played before).
  tick () {
    if (this.ended) return
    const body = this.jitter.pop()
    if (body === undefined) return
    let pcm = null
    if (body !== null) {
      pcm = this._try(() => this.codec.decode(body))
    } else {
      const next = this.jitter.peek()
      if (next && typeof this.codec.decodeFec === 'function') {
        pcm = this._try(() => this.codec.decodeFec(next))
        if (pcm) this.counts.fec += 1
      }
      if (!pcm && typeof this.codec.conceal === 'function') {
        pcm = this._try(() => this.codec.conceal())
        if (pcm) this.counts.concealed += 1
      }
    }
    if (!pcm) this.counts.silent += 1
    this.onPcm(pcm || Buffer.alloc(PCM_BYTES))
  }

  _try (fn) {
    let pcm
    try {
      pcm = fn()
    } catch {
      this.counts.decodeErrors += 1
      return null
    }
    if (!pcm || pcm.length !== PCM_BYTES) {
      this.counts.decodeErrors += 1
      return null
    }
    return pcm
  }

  housekeeping () {
    if (this.ended) return
    const t = this.now()
    if (t - this.lastHeard >= LINK_LOST_MS) return this.end('link_lost', { tellFar: false })
    if (t - this.lastSent >= KEEPALIVE_MS) this._send(KIND.KEEPALIVE, 0)
  }

  stats () {
    const c = this.jitter.counts
    const due = c.received + c.lost
    return {
      loss: due ? (100 * c.lost) / due : 0,
      late: c.received ? (100 * c.late) / c.received : 0,
      jitterMs: this.jitter.jitterMs,
      bufferMs: this.jitter.bufferedMs
    }
  }

  sendReport () {
    if (!this.ended) this._send(KIND.REPORT, 0, report(this.stats()))
  }

  end (reason, { tellFar = true } = {}) {
    if (this.ended) return
    if (tellFar) this._send(KIND.BYE, 0)
    this.ended = true
    for (const t of this.timers) clearInterval(t)
    try { this.link.removeListener('message', this.onMessage) } catch {}
    this.onEnd(reason)
  }
}

module.exports = {
  CVER, KIND, HEADER, BODY_MAX, PCM_BYTES, SAMPLES, FRAME_MS, SEQ_WINDOW, BAD_MAX, PACKETS_PER_SEC_MAX,
  KEEPALIVE_MS, REPORT_MS, LINK_LOST_MS, JITTER_MIN_MS, JITTER_MAX_MS, JITTER_START_MS, JITTER_SLACK_MS, RESET_FRAMES,
  CallBad, encode, parse, report, parseReport, SeqGuard, JitterBuffer, CallSession
}
