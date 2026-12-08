'use strict'
// The call codec (1.6.0, CALLS.md 4.4): Opus, 16 kHz mono, VOIP mode,
// 20 ms frames, 24 kbit/s, in-band FEC on, DTX on.
//
// libopus compiled to plain WebAssembly (BSD-3-Clause), the `wasm/opus.wasm`
// that `@evan/opus` (MIT) ships, pinned in the lockfile. Only that file is
// used: none of the package's JavaScript, and never its prebuilt native
// addons (scripts/dev/fh_direct_vendor.sh removes them from the vendored
// tree). This loader is ours: WebAssembly.Module / Instance with
// hand-written imports, then libopus's own C functions called directly. No
// eval, no `new Function`, no JS glue, so it runs under the helper's
// `--disallow-code-generation-from-strings` (opusscript's Emscripten glue
// did not). An import the module asks for that isn't in IMPORTS is
// refused, so a different .wasm can't quietly get more.
//
// Everything that reaches the decoder came from the internet, so: a packet
// over the call header's 400-byte cap never gets here (src/call.js), is
// refused here too, a decoder error is thrown to the caller (which drops
// and counts it), and an answer that isn't exactly one 20 ms frame is
// refused (a 40 or 60 ms packet is a libopus "buffer too small" error).

const fs = require('node:fs')
const path = require('node:path')

const SAMPLE_RATE = 16000
const CHANNELS = 1
const FRAME_SAMPLES = 320
const PCM_BYTES = FRAME_SAMPLES * 2
const BITRATE = 24000
const PACKET_MAX = 400 // as src/call.js's BODY_MAX
const OUT_MAX = 1500 // an encoder's output buffer (libopus's own cap is 1275 a frame)
// libopus constants (opus_defines.h).
const OPUS_APPLICATION_VOIP = 2048
const OPUS_SET_BITRATE_REQUEST = 4002
const OPUS_SET_INBAND_FEC_REQUEST = 4012
const OPUS_SET_PACKET_LOSS_PERC_REQUEST = 4014
const OPUS_SET_DTX_REQUEST = 4016

// The imports the module may ask for: Emscripten's WASI stubs (libopus
// never writes a file; an exit is an error) and its memory-growth note
// (the heap view is made fresh on every call, so nothing to do).
const IMPORTS = {
  wasi_snapshot_preview1: {
    fd_seek: () => 0,
    fd_write: () => 0,
    fd_close: () => 0,
    proc_exit: () => { throw new Error('opus: the codec tried to exit') }
  },
  env: {
    emscripten_notify_memory_growth: () => {}
  }
}

// The exports this loader calls.
const EXPORTS = ['memory', 'malloc', 'free', 'opus_encoder_get_size', 'opus_encoder_init', 'opus_encoder_ctl_set',
  'opus_encode', 'opus_decoder_get_size', 'opus_decoder_init', 'opus_decode']

function wasmFile () {
  return require.resolve('@evan/opus/wasm/opus.wasm')
}

// A compiled libopus module's exports, from its bytes: only IMPORTS given,
// only a module that exports everything in EXPORTS.
function instantiate (bytes) {
  const mod = new WebAssembly.Module(bytes)
  for (const imp of WebAssembly.Module.imports(mod)) {
    const ns = Object.prototype.hasOwnProperty.call(IMPORTS, imp.module) ? IMPORTS[imp.module] : null
    if (!ns || !Object.prototype.hasOwnProperty.call(ns, imp.name) || imp.kind !== 'function') {
      throw new Error(`opus: the module wants an import this loader doesn't give (${imp.module}.${imp.name})`)
    }
  }
  const w = new WebAssembly.Instance(mod, IMPORTS).exports
  for (const name of EXPORTS) {
    if (!(name in w)) throw new Error(`opus: the module has no ${name}`)
  }
  return w
}

let LIB = null

function load () {
  if (LIB === null) LIB = instantiate(fs.readFileSync(wasmFile()))
  return LIB
}

// Whether the codec can be loaded here (the vendored node_modules has it).
function available (loader = load) {
  try {
    loader()
    return true
  } catch {
    return false
  }
}

function cString (w, ptr) {
  const heap = new Uint8Array(w.memory.buffer)
  let end = ptr
  while (end < heap.length && heap[end] !== 0 && end - ptr < 256) end += 1
  return Buffer.from(heap.subarray(ptr, end)).toString('latin1')
}

// libopus's own version string ("libopus 1.x.y"), when the module exports it.
function version (loader = load) {
  const w = loader()
  return typeof w.opus_get_version_string === 'function' ? cString(w, w.opus_get_version_string()) : null
}

class OpusError extends Error {}

function check (w, code, what) {
  if (code < 0) throw new OpusError(`opus: ${what} failed (${code})`)
  return code
}

class OpusCodec {
  constructor (loader = load) {
    const w = this.w = loader()
    this.ptrs = []
    const alloc = (n) => {
      const p = w.malloc(n)
      if (!p) throw new OpusError('opus: out of memory')
      this.ptrs.push(p)
      return p
    }
    try {
      this.enc = alloc(w.opus_encoder_get_size(CHANNELS))
      check(w, w.opus_encoder_init(this.enc, SAMPLE_RATE, CHANNELS, OPUS_APPLICATION_VOIP), 'encoder init')
      this.dec = alloc(w.opus_decoder_get_size(CHANNELS))
      check(w, w.opus_decoder_init(this.dec, SAMPLE_RATE, CHANNELS), 'decoder init')
      this.pcmIn = alloc(PCM_BYTES)
      this.pcmOut = alloc(PCM_BYTES)
      this.packet = alloc(OUT_MAX)
      for (const [ctl, arg] of [[OPUS_SET_BITRATE_REQUEST, BITRATE], [OPUS_SET_INBAND_FEC_REQUEST, 1],
        [OPUS_SET_PACKET_LOSS_PERC_REQUEST, 10], [OPUS_SET_DTX_REQUEST, 1]]) {
        check(w, w.opus_encoder_ctl_set(this.enc, ctl, arg), `encoder setting ${ctl}`)
      }
    } catch (err) {
      this.delete()
      throw err
    }
  }

  encode (pcm) {
    if (!Buffer.isBuffer(pcm) || pcm.length !== PCM_BYTES) throw new OpusError('frame size')
    const w = this.w
    new Uint8Array(w.memory.buffer).set(pcm, this.pcmIn)
    const n = check(w, w.opus_encode(this.enc, this.pcmIn, FRAME_SAMPLES, this.packet, OUT_MAX), 'encode')
    return Buffer.from(new Uint8Array(w.memory.buffer).slice(this.packet, this.packet + n))
  }

  decode (packet) {
    if (!packet || packet.length < 1 || packet.length > PACKET_MAX) throw new OpusError('packet size')
    const w = this.w
    new Uint8Array(w.memory.buffer).set(packet, this.packet)
    const n = check(w, w.opus_decode(this.dec, this.packet, packet.length, this.pcmOut, FRAME_SAMPLES, 0), 'decode')
    if (n !== FRAME_SAMPLES) throw new OpusError('not one frame')
    return Buffer.from(new Uint8Array(w.memory.buffer).slice(this.pcmOut, this.pcmOut + PCM_BYTES))
  }

  delete () {
    for (const p of this.ptrs.splice(0)) {
      try { this.w.free(p) } catch {}
    }
  }
}

module.exports = {
  OpusCodec, OpusError, available, version, instantiate, IMPORTS, EXPORTS,
  SAMPLE_RATE, FRAME_SAMPLES, PCM_BYTES, BITRATE, PACKET_MAX
}
