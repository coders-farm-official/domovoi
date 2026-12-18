'use strict'
// The call codec (1.6.0, CALLS.md 4.4): Opus, 16 kHz mono, VOIP mode,
// 20 ms frames, 24 kbit/s, in-band FEC on, DTX on.
//
// libopus 1.5.2 (BSD-3-Clause) compiled by us to plain WebAssembly:
// scripts/dev/fh_direct_opus.sh builds it from xiph's release tarball (held
// to its published SHA-256) with a pinned Emscripten, STANDALONE_WASM, no
// JavaScript glue, and the vendoring puts it at
// node_modules/.libopus/opus.wasm, inside the tar the vendor pin covers.
// This loader is ours: WebAssembly.Module / Instance with hand-written
// imports, then libopus's own C functions called directly. No eval, no
// `new Function`, no JS glue, so it runs under the helper's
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

// The imports the module may ask for: WASI stubs (libopus never writes a
// file; an exit or abort is an error) and Emscripten's memory-growth note
// (the build's memory is fixed; the heap view is made fresh on every call
// anyway). The build is held to this list (fh_direct_opus.sh, step 5).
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
const EXPORTS = ['memory', 'malloc', 'free', 'opus_get_version_string', 'opus_encoder_get_size', 'opus_encoder_init',
  'domovoi_opus_encoder_set', 'opus_encode', 'opus_decoder_get_size', 'opus_decoder_init', 'opus_decode']

// Where the vendoring puts our build (node_modules/.libopus/opus.wasm,
// beside the helper's other modules, in the image too).
const WASM_FILE = path.join(__dirname, '..', 'node_modules', '.libopus', 'opus.wasm')

function wasmFile () {
  return WASM_FILE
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
  // A STANDALONE_WASM reactor runs its C constructors once, first.
  if (typeof w._initialize === 'function') w._initialize()
  return w
}

let LIB = null
let BYTES = null

function load () {
  if (LIB === null) {
    BYTES = fs.readFileSync(wasmFile())
    LIB = instantiate(BYTES)
  }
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

// A NUL-terminated C string at `ptr` in the module's memory (at most 256 bytes).
function cString (w, ptr) {
  const heap = new Uint8Array(w.memory.buffer)
  if (!Number.isInteger(ptr) || ptr <= 0 || ptr >= heap.length) return null
  let end = ptr
  while (end < heap.length && heap[end] !== 0 && end - ptr < 256) end += 1
  return Buffer.from(heap.subarray(ptr, end)).toString('latin1')
}

const VERSION_RE = /libopus (\d+\.\d+(?:\.\d+)?(?:-[0-9A-Za-z.]+)?)/

// libopus's version string as it built it ("libopus 1.x.y"), and how it was
// found: from opus_get_version_string() when the module exports it, else
// the same string where libopus compiled it into the module's data (the
// .wasm's own bytes: libopus puts "libopus " PACKAGE_VERSION there). Null
// when neither has it.
function versionInfo (loader = load, bytes = null) {
  const w = loader()
  if (typeof w.opus_get_version_string === 'function') {
    const s = cString(w, w.opus_get_version_string())
    const m = s && VERSION_RE.exec(s)
    if (m) return { version: m[0], how: 'export' }
  }
  const raw = bytes || (loader === load ? BYTES : null)
  if (raw) {
    const m = VERSION_RE.exec(Buffer.from(raw).toString('latin1'))
    if (m) return { version: m[0], how: 'data' }
  }
  return { version: null, how: null }
}

function version (loader = load, bytes = null) {
  return versionInfo(loader, bytes).version
}

// [major, minor, patch] of a "libopus 1.x.y" string, or null.
function versionParts (v) {
  const m = v && VERSION_RE.exec(v)
  if (!m) return null
  const [maj, min, pat = '0'] = m[1].split('-')[0].split('.')
  return [Number(maj), Number(min), Number(pat)]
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
        check(w, w.domovoi_opus_encoder_set(this.enc, ctl, arg), `encoder setting ${ctl}`)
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
    return this._decode(packet, 0)
  }

  // A lost frame recovered from the NEXT packet's in-band FEC (libopus's
  // decode_fec = 1: the low-bitrate copy of the previous frame it carries).
  // That packet is then decoded normally on its own turn.
  decodeFec (nextPacket) {
    return this._decode(nextPacket, 1)
  }

  // A lost frame with nothing to recover it from: libopus's own packet loss
  // concealment (opus_decode with no packet), which extrapolates from what
  // the decoder last heard instead of a hole of silence.
  conceal () {
    const w = this.w
    const n = check(w, w.opus_decode(this.dec, 0, 0, this.pcmOut, FRAME_SAMPLES, 0), 'conceal')
    if (n !== FRAME_SAMPLES) throw new OpusError('not one frame')
    return Buffer.from(new Uint8Array(w.memory.buffer).slice(this.pcmOut, this.pcmOut + PCM_BYTES))
  }

  _decode (packet, fec) {
    if (!packet || packet.length < 1 || packet.length > PACKET_MAX) throw new OpusError('packet size')
    const w = this.w
    new Uint8Array(w.memory.buffer).set(packet, this.packet)
    const n = check(w, w.opus_decode(this.dec, this.packet, packet.length, this.pcmOut, FRAME_SAMPLES, fec),
      fec ? 'decode fec' : 'decode')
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
  OpusCodec, OpusError, available, version, versionInfo, versionParts, instantiate, IMPORTS, EXPORTS, WASM_FILE,
  SAMPLE_RATE, FRAME_SAMPLES, PCM_BYTES, BITRATE, PACKET_MAX
}
