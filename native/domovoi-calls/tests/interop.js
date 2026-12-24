'use strict'
// The interop test: the house's side is the fast-transfer helper's own code
// (domovoi/fh_direct: link.js's Endpoint and Attempt, pq.js, probe.js,
// call.js's CallSession, opus.js with the house's opus.wasm), the phone's is
// libdomovoi_calls through tests/dc_peer.c, on loopback. Run by interop.sh:
//
//   node interop.js FH_DIR DC_PEER
//
// FH_DIR: a copy of domovoi/fh_direct with its node_modules (and
// node_modules/.libopus/opus.wasm). Exits non-zero on the first failure.

const assert = require('node:assert/strict')
const crypto = require('node:crypto')
const { spawn } = require('node:child_process')
const path = require('node:path')
const readline = require('node:readline')
const { EventEmitter } = require('node:events')
const dgram = require('node:dgram')

const [FH, PEER] = process.argv.slice(2)
// INTEROP_SH (Windows): the shell that runs a --peer script.
const spawnPeer = (args, opts) => process.env.INTEROP_SH
  ? spawn(process.env.INTEROP_SH, [PEER, ...args], opts)
  : spawn(PEER, args, opts)
const { Endpoint } = require(path.join(FH, 'src', 'link.js'))
const call = require(path.join(FH, 'src', 'call.js'))
const opus = require(path.join(FH, 'src', 'opus.js'))
const SecretStream = require(path.join(FH, 'node_modules', '@hyperswarm', 'secret-stream'))

const CALL_PSK_INFO = 'domovoi-call-direct-pq-v1'

function callPsk (callId, pqPhone, pqHouse) {
  return Buffer.from(crypto.hkdfSync('sha256', Buffer.concat([pqPhone, pqHouse]), callId, Buffer.from(CALL_PSK_INFO), 32))
}

// dc_peer.c's voice(): a voice-like sound (so Opus puts in-band FEC in
// every packet, as it does for speech) plus a marker tone saying whose it is.
function voice (n, hz) {
  const b = Buffer.alloc(640)
  for (let i = 0; i < 320; i++) {
    const t = (n * 320 + i) / 16000
    const f0 = 140 + 20 * Math.sin(2 * Math.PI * 3 * t)
    let v = 0
    for (let h = 1; h < 20; h++) {
      const fh = f0 * h
      const a = Math.exp(-(((fh - 700) / 400) ** 2)) + 0.6 * Math.exp(-(((fh - 1200) / 500) ** 2)) + 0.3 * Math.exp(-(((fh - 2500) / 600) ** 2))
      v += a * Math.sin(2 * Math.PI * h * (140 * t - 20 / (6 * Math.PI) * Math.cos(6 * Math.PI * t)))
    }
    v = 2500 * v * (0.6 + 0.4 * Math.sin(2 * Math.PI * 4 * t)) + 2500 * Math.sin(2 * Math.PI * hz * t)
    b.writeInt16LE(Math.max(-32768, Math.min(32767, Math.trunc(v))), i * 2)
  }
  return b
}

// The power of `hz` in a frame (Goertzel).
function power (pcm, hz) {
  const w = 2 * Math.PI * hz / 16000
  const c = 2 * Math.cos(w)
  let s1 = 0
  let s2 = 0
  for (let i = 0; i < 320; i++) {
    const s0 = pcm.readInt16LE(i * 2) + c * s1 - s2
    s2 = s1
    s1 = s0
  }
  return s1 * s1 + s2 * s2 - c * s1 * s2
}

// One run: the peer (phone) and the house's helper code against each other.
// opts: { mode, step, seconds, wrongPsk, housePsk (false: none),
//         dropFromPhone (seq of the phone's audio the house never sees),
//         dropToPhone (seq of the house's audio that never goes) }
async function run (name, opts) {
  const t0 = Date.now()
  const ep = new Endpoint({ port: 0, loopbackOk: true, log: () => {} })
  ep.bind({ ipv6: false })
  const houseKey = SecretStream.keyPair()
  const houseToken = crypto.randomBytes(32)
  const callId = crypto.randomBytes(32)
  const pqPhone = crypto.randomBytes(32)
  const pqHouse = crypto.randomBytes(32)
  const psk = callPsk(callId, pqPhone, pqHouse)
  const args = [opts.mode, String(ep.port), houseKey.publicKey.toString('hex'), houseToken.toString('hex'),
    callId.toString('hex'), pqPhone.toString('hex'), pqHouse.toString('hex'), opts.step || 'punch', String(opts.seconds || 4)]
  if (opts.wrongHouseKey) args[2] = SecretStream.keyPair().publicKey.toString('hex')
  if (opts.wrongPsk) args.push(crypto.randomBytes(32).toString('hex'))
  const peer = spawnPeer(args, { stdio: ['ignore', 'pipe', 'inherit'], env: { ...process.env, ...(opts.env || {}) } })
  const lines = readline.createInterface({ input: peer.stdout })
  const it = lines[Symbol.asyncIterator]()
  const first = JSON.parse((await it.next()).value)
  const exited = new Promise(resolve => peer.on('exit', code => resolve(code)))

  // The phone's psk is the house's: dc_call_psk is the core's call_psk.
  assert.equal(first.psk, opts.wrongPsk ? first.psk : psk.toString('hex'), 'dc_call_psk matches the house')

  const attempt = ep.attempt({
    attemptId: callId.subarray(0, 16),
    initiator: false,
    keyPair: houseKey,
    localToken: houseToken,
    remoteToken: Buffer.from(first.token, 'hex'),
    remoteKey: Buffer.from(first.pub, 'hex'),
    remote: [{ family: 4, kind: 'stun', address: '127.0.0.1', port: first.port }],
    psk: opts.housePsk === false ? null : psk
  })
  const res = await attempt.run(opts.step || 'punch', 250)
  const house = { step: res, connected: false }
  let session = null
  const heard = { frames: 0, p440: 0, p660: 0 }
  const fromPhone = []
  let ended = null
  if (res.ok) {
    try {
      const stream = await attempt.connect(res.pair)
      house.connected = true
      house.pq = attempt.pq
      stream.resume()
      if (opts.mode === 'call' || opts.mode === 'raw' || opts.mode === 'nopsk' || opts.mode === 'hold') {
        // The link CallSession sees: the real stream, with one message from
        // the phone dropped (FEC on the house's side) or one of the house's
        // never sent (FEC on the phone's).
        const link = new EventEmitter()
        let blackout = false
        if (opts.blackoutAfterMs) setTimeout(() => { blackout = true }, opts.blackoutAfterMs)
        if (opts.silentAfterMs !== undefined) {
          // The house goes quiet: no audio, no reports, no CallSession keepalives (link.send is cut), and
          // the stream's own keepalive and idle timeout are switched off (the test's stream object; the
          // house's product code is untouched), so the house never ends the link before the phone does.
          setTimeout(() => {
            blackout = true
            stream.setKeepAlive(0)
            stream.setTimeout(0)
            house.silentAtS = (Date.now() - t0) / 1000
          }, opts.silentAfterMs)
        }
        if (opts.tickSec) {
          const tick = setInterval(() => console.log(`house hold: ${((Date.now() - t0) / 1000).toFixed(0)} s, stream ${stream.destroyed ? 'closed' : 'open'}`), opts.tickSec * 1000)
          tick.unref()
          stream.on('close', () => { clearInterval(tick); house.streamClosedS = (Date.now() - t0) / 1000 })
        }
        link.send = (buf) => {
          if (blackout) return
          const m = call.parse(buf)
          if (m.kind === call.KIND.AUDIO && opts.dropToPhone !== undefined && m.seq === opts.dropToPhone) return
          return stream.send(buf)
        }
        stream.on('message', (buf) => {
          let m = null
          try { m = call.parse(buf) } catch {}
          if (blackout) return
          if (m && m.kind === call.KIND.AUDIO) fromPhone.push(Buffer.from(m.body))
          if (m && m.kind === call.KIND.AUDIO && opts.dropFromPhone !== undefined && m.seq === opts.dropFromPhone) return
          link.emit('message', buf)
        })
        link.destroy = () => stream.destroy()
        const codec = new opus.OpusCodec()
        session = new call.CallSession(link, codec, {
          onPcm: (pcm) => {
            heard.frames++
            heard.p440 += power(pcm, 440)
            heard.p660 += power(pcm, 660)
          },
          onEnd: (reason) => { ended = reason },
          onReport: (r) => { house.report = r }
        })
        if (opts.houseEndsAfterMs) setTimeout(() => session.end('ended'), opts.houseEndsAfterMs)
        // The room's sound: 660 Hz, a frame every 20 ms.
        let n = 0
        const started = Date.now()
        const feed = setInterval(() => {
          while (n < (Date.now() - started) / 20) session.pushPcm(voice(n++, 660))
        }, 10)
        await exited
        clearInterval(feed)
        await new Promise(resolve => setTimeout(resolve, 100))
        house.counts = { ...session.counts }
        house.jitter = { ...session.jitter.counts }
        if (!ended) session.end('ended')
      } else {
        await exited
      }
    } catch (err) {
      house.error = err.code || err.message
    }
  }
  const resultLine = (await it.next()).value
  const phone = resultLine ? JSON.parse(resultLine) : null
  const code = await exited
  attempt.cancel()
  await ep.close()
  house.ended = ended
  // the phone's marker (440 Hz) over the house's own (660 Hz), dB
  house.marker_db = 10 * Math.log10((heard.p440 + 1) / (heard.p660 + 1))
  house.frames = heard.frames
  house.replay = replay(fromPhone)
  return { name, ms: Date.now() - t0, code, version: first.version, phone, house }
}

// Every single loss of the phone's packets replayed with the house's own
// codec (opus.js, the house's opus.wasm): fresh codecs hear packets 0..k-1,
// then one recovers frame k from packet k+1's in-band FEC (decodeFec) and
// another conceals it; each is held to frame k decoded from its own packet.
// Where Opus put FEC in packet k+1, the two differ.
function replay (packets) {
  const n = Math.min(packets.length, 300)
  const ref = new opus.OpusCodec()
  const refPcm = packets.slice(0, n).map(p => ref.decode(p))
  ref.delete()
  let tried = 0
  let recovered = 0
  let fecSum = 0
  let plcSum = 0
  const snr = (a, b) => {
    let s = 0
    let e = 0
    for (let i = 0; i < 320; i++) {
      const x = a.readInt16LE(i * 2)
      const y = b.readInt16LE(i * 2)
      s += x * x
      e += (x - y) * (x - y)
    }
    return e === 0 ? 99 : 10 * Math.log10(s / e)
  }
  for (let k = 10; k + 1 < n; k++) {
    const a = new opus.OpusCodec()
    const b = new opus.OpusCodec()
    for (let i = 0; i < k; i++) { a.decode(packets[i]); b.decode(packets[i]) }
    tried++
    const x = a.decodeFec(packets[k + 1])
    const y = b.conceal()
    a.delete()
    b.delete()
    if (!x.equals(y)) {
      recovered++
      fecSum += snr(refPcm[k], x)
      plcSum += snr(refPcm[k], y)
    }
  }
  return { packets: n, tried, recovered, fec_snr: recovered ? +(fecSum / recovered).toFixed(1) : null, plc_snr: recovered ? +(plcSum / recovered).toFixed(1) : null }
}

// A STUN answerer on loopback (stun.js's response), for dc_link_stun.
async function stunRun () {
  const stun = require(path.join(FH, 'src', 'stun.js'))
  const sock = dgram.createSocket('udp4')
  await new Promise(resolve => sock.bind(0, process.env.INTEROP_NAT ? '0.0.0.0' : '127.0.0.1', resolve))
  sock.on('message', (msg, rinfo) => {
    if (msg.length !== 20 || msg.readUInt16BE(0) !== 1) return
    sock.send(stun.response(msg.subarray(8, 20), rinfo.address, rinfo.port), rinfo.port, rinfo.address)
  })
  const z = '00'.repeat(32)
  const peer = spawnPeer(['stun', String(sock.address().port), z, z, z, z, z, 'dial', '1'], { stdio: ['ignore', 'pipe', 'inherit'] })
  const lines = readline.createInterface({ input: peer.stdout })
  const out = []
  for await (const l of lines) out.push(JSON.parse(l))
  sock.close()
  return { first: out[0], answer: out[1] }
}

async function main () {
  const results = []
  const check = (cond, what) => {
    if (!cond) {
      console.log(JSON.stringify(results, null, 2))
      throw new Error('FAILED: ' + what)
    }
    console.log('ok   ' + what)
  }

  console.log(`house: fh_direct link.js + call.js + opus.js (${opus.version()})`)

  // A long call: INTEROP_HOLD_S=300 holds it that long with audio both ways, then the house hangs up;
  // INTEROP_SILENT_HOLD_S=300 has both sides go quiet after INTEROP_QUIET_AFTER_S (default 5) and holds
  // the call until the phone's link ends (or that many seconds pass). Prints a line every 30 s.
  const holdS = Number(process.env.INTEROP_HOLD_S || 0)
  const silentS = Number(process.env.INTEROP_SILENT_HOLD_S || 0)
  if (holdS || silentS) {
    const quiet = Number(process.env.INTEROP_QUIET_AFTER_S || 5)
    const secs = holdS || silentS
    const env = silentS ? { DC_PEER_SILENT_AFTER_S: String(quiet) } : {}
    const opts = { mode: 'hold', step: 'dial', seconds: secs + 30, env, tickSec: 30 }
    if (holdS) opts.houseEndsAfterMs = holdS * 1000
    else opts.silentAfterMs = quiet * 1000
    const r = await run(holdS ? `hold ${holdS} s, frames flowing` : `silent hold ${silentS} s`, opts)
    console.log(JSON.stringify(r.phone))
    const p = r.phone
    check(p && p.connected && r.house.connected, 'hold: connected')
    console.log(`RESULT ${r.name}: phone link ${p.ended} at ${p.ended_s} s after the call began` +
      ` (state ${p.state}, reason ${p.reason_text}, house hang-ups seen ${p.byes}, audio in ${p.audio}, last frame from the house at ${p.last_rx_s} s);` +
      ` house session ended: ${r.house.ended}; house stream closed at ${r.house.streamClosedS && r.house.streamClosedS.toFixed(1)} s` +
      (r.house.silentAtS ? `; house went silent at ${r.house.silentAtS.toFixed(1)} s` : '') + `; run took ${(r.ms / 1000).toFixed(1)} s`)
    console.log('hold done')
    return
  }

  if (process.env.INTEROP_JNI) {
    // A peer driving the Android app's JNI binding (NativeCalls): the link
    // and the codec through it, against the house.
    for (const step of ['punch', 'dial']) {
      const r = await run(`jni ${step}`, { mode: 'raw', step, seconds: 3 })
      results.push(r)
      console.log(`peer: ${r.version}`)
      check(r.phone && r.phone.connected && r.house.connected && r.phone.pq === 1 && r.house.pq === true, `jni/${step}: connects through NativeCalls, psk mixed in (${r.phone && r.phone.ms} ms, ${r.phone && r.phone.result_step})`)
      check(r.phone.audio > 100 && r.phone.bad === 0 && r.house.counts.received > 100 && r.house.counts.bad === 0 && r.house.counts.decodeErrors === 0,
        `jni/${step}: Opus both ways through nativeLinkSend/Recv and nativeOpus* (phone heard ${r.phone.audio}, house ${r.house.counts.received})`)
    }
    const r = await run('jni wrong psk', { mode: 'raw', step: 'punch', seconds: 1, wrongPsk: true })
    check(r.phone && !r.phone.connected && r.phone.reason_text === 'failed', `jni: a wrong psk fails (${r.phone && r.phone.reason_text})`)
    const s = await stunRun()
    // the emulator reaches the house at 10.0.2.2, a private address: the library refuses it as a STUN server
    check(s.answer.stun === -1, `jni: nativeLinkStun refuses a private STUN server (${s.answer.stun}; ${s.first.own} own addresses)`)
    console.log('all interop checks passed')
    return
  }

  // 1. The full call, punch: dc_call on the phone, CallSession at the house;
  //    one packet lost each way, recovered from the next one's FEC.
  let r = await run('call punch, psk, a packet lost each way', { mode: 'call', step: 'punch', seconds: 5, dropFromPhone: 80, dropToPhone: 80 })
  results.push(r)
  console.log(`peer: ${r.version}`)
  check(r.phone && r.phone.connected && r.house.connected, 'call/punch: the handshake completes, the house\'s key and the first frames check out on both sides')
  check(r.phone.pq === 1 && r.house.pq === true, 'call/punch: the psk is mixed in on both sides (future_proof)')
  check(r.phone.pcm.audio > 150 && r.phone.marker_db > 6, `call/punch: the house's sound (660 Hz marker) reaches the phone (${r.phone.pcm.audio} frames, marker ${r.phone.marker_db} dB over the phone's)`)
  check(r.house.counts.received > 150 && r.house.marker_db > 6, `call/punch: the phone's sound (440 Hz marker) reaches the house (${r.house.counts.received} messages, marker ${r.house.marker_db.toFixed(1)} dB over the house's)`)
  check(r.phone.pcm.fec >= 1, `call/punch: the phone recovers the house's lost packet from FEC (fec ${r.phone.pcm.fec}, concealed ${r.phone.pcm.concealed})`)
  check(r.house.counts.fec >= 1, `call/punch: the house recovers the phone's lost packet from FEC (fec ${r.house.counts.fec}, concealed ${r.house.counts.concealed})`)
  check(r.house.counts.bad === 0 && r.house.counts.decodeErrors === 0 && r.phone.bad === 0 && r.phone.decode_errors === 0, 'call/punch: no bad messages and no decode errors either way')
  check(r.phone.report_seen === 1 && r.house.report !== undefined, 'call/punch: reports flow both ways')
  check(r.house.ended === 'ended', `call/punch: the phone's hang-up (BYE) ends the house's session (${r.house.ended})`)

  // 2. Dial, raw: the app's own engine (dc_link_send/recv + dc_opus).
  r = await run('raw dial, psk', { mode: 'raw', step: 'dial', seconds: 4 })
  results.push(r)
  check(r.phone.connected && r.house.connected && r.phone.pq === 1, 'raw/dial: connects with the psk mixed in')
  check(r.phone.audio > 150 && r.phone.bad === 0, `raw/dial: the house's Opus packets reach dc_link_recv and decode (${r.phone.audio})`)
  check(r.house.counts.received > 150 && r.house.counts.bad === 0 && r.house.counts.decodeErrors === 0, `raw/dial: call.js accepts every message the phone framed (${r.house.counts.received})`)
  check(r.phone.fec_recovered >= r.phone.losses_tried / 4 && r.phone.fec_snr > r.phone.plc_snr + 3,
    `raw/dial: dc_opus_decode_fec recovers the house's lost packets from the next one's FEC (${r.phone.fec_recovered} of ${r.phone.losses_tried} single losses carried FEC; recovered ${r.phone.fec_snr} dB against the real frame, concealment ${r.phone.plc_snr} dB)`)
  const hr = r.house.replay
  check(hr.recovered >= hr.tried / 4 && hr.fec_snr > hr.plc_snr + 3,
    `raw/dial: the house's codec recovers the phone's lost packets from the next one's FEC (${hr.recovered} of ${hr.tried} single losses carried FEC; recovered ${hr.fec_snr} dB, concealment ${hr.plc_snr} dB)`)
  check(r.phone.keepalives >= 0 && r.phone.reports >= 1, `raw/dial: the house's reports arrive (${r.phone.reports})`)

  // 3. No psk: stock secret-stream keys (the house's non-mixed path).
  r = await run('raw punch, no psk', { mode: 'nopsk', step: 'punch', seconds: 2, housePsk: false })
  results.push(r)
  check(r.phone.connected && r.house.connected && r.phone.pq === 0 && r.house.pq === false, 'nopsk: stock secret-stream (no psk on either side) connects, pq off')
  check(r.phone.audio > 50 && r.house.counts.received > 50, 'nopsk: messages flow both ways')

  // 4. A wrong psk: never connects, on either side.
  r = await run('wrong psk', { mode: 'raw', step: 'punch', seconds: 1, wrongPsk: true })
  results.push(r)
  check(r.phone && !r.phone.connected && r.phone.reason === 4 && !r.house.connected, `wrong psk: refused on both sides (phone reason ${r.phone && r.phone.reason}, house ${r.house.error})`)

  // 5. psk on one side only: refused too.
  r = await run('psk on the phone only', { mode: 'raw', step: 'dial', seconds: 1, housePsk: false })
  results.push(r)
  check(r.phone && !r.phone.connected && !r.house.connected, 'psk on one side only: refused on both sides')

  // 6. Not the house's key: the phone refuses the handshake.
  r = await run('wrong house key', { mode: 'raw', step: 'punch', seconds: 1, wrongHouseKey: true })
  results.push(r)
  check(r.phone && !r.phone.connected && r.phone.reason === 4 && !r.house.connected, `wrong house key: the phone refuses it (${r.phone && r.phone.reason_text})`)

  // 7. A dial never probes a "stun" candidate (link.js DIAL_KINDS): no direct path, at once.
  r = await run('dial with only a stun candidate', { mode: 'raw', step: 'dial', seconds: 1, env: { DC_PEER_KIND: '4' } })
  results.push(r)
  check(r.phone && !r.phone.connected && r.phone.reason_text === 'no_direct_path' && r.phone.probes === 0, `dial, stun candidate only: no_direct_path without a probe (${r.phone && r.phone.ms} ms)`)

  // 8. The house hangs up: its BYE ends the phone's call.
  r = await run('the house hangs up', { mode: 'call', step: 'punch', seconds: 5, houseEndsAfterMs: 2000 })
  results.push(r)
  check(r.phone.connected && r.phone.ended_at > 0 && r.phone.state_at_end === 1 && r.phone.by_house === 1, `house hangs up: the phone's call ends (frame ${r.phone.ended_at}, by the house)`)

  // 9. The link goes silent: 10 s of nothing ends the phone's call (link_lost).
  r = await run('the link goes silent', { mode: 'call', step: 'punch', seconds: 14, blackoutAfterMs: 1500 })
  results.push(r)
  check(r.phone.connected && r.phone.state_at_end === 2 && r.phone.ended_at > 0, `silence: the phone's call ends as link_lost after 10 s (frame ${r.phone.ended_at})`)

  // 10. STUN through the link's socket.
  const s = await stunRun()
  if (process.env.INTEROP_NAT) {
    // behind the emulator's NAT the house is at 10.0.2.2, a private address:
    // a STUN server must be public (R8-IOS-CALLS-1), so the library refuses it
    // (DC_ERR_INVALID) and nothing is sent
    check(s.answer.stun === -1, `dc_link_stun: a private STUN server (the emulator's host) is refused (${s.answer.stun})`)
  } else {
    check(s.answer.stun === 0 && s.answer.address === '127.0.0.1' && s.answer.port === s.first.port, `dc_link_stun: the mapped address is the link's own port (${s.answer.address}:${s.answer.port})`)
  }

  console.log(JSON.stringify(results, null, 2))
  console.log('all interop checks passed')
}

main().catch((err) => {
  console.error(err.message)
  process.exit(1)
})
