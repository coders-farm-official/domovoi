'use strict'
// The call codec (1.6.0, CALLS.md 4.4): Opus, 16 kHz mono, VOIP mode,
// 20 ms frames, 24 kbit/s, in-band FEC on, DTX on. From `opusscript`
// (MIT; its WebAssembly build of libopus, BSD-3-Clause), pinned in the
// lockfile: no native build, no install script, no runtime dependency.
//
// Everything that reaches the decoder came from the internet, so: a packet
// over the call header's 400-byte cap never gets here (src/call.js), a
// decoder error is thrown to the caller (which drops and counts it), and an
// answer that isn't exactly one 20 ms frame is refused.

const SAMPLE_RATE = 16000
const CHANNELS = 1
const FRAME_SAMPLES = 320
const PCM_BYTES = FRAME_SAMPLES * 2
const BITRATE = 24000
// libopus CTL numbers (opus_defines.h).
const OPUS_SET_INBAND_FEC_REQUEST = 4012
const OPUS_SET_PACKET_LOSS_PERC_REQUEST = 4014
const OPUS_SET_DTX_REQUEST = 4016

// Whether the codec can be loaded here (the vendored node_modules has it).
function available (load = () => require('opusscript')) {
  try {
    load()
    return true
  } catch {
    return false
  }
}

class OpusCodec {
  constructor (load = () => require('opusscript')) {
    const OpusScript = load()
    this.enc = new OpusScript(SAMPLE_RATE, CHANNELS, OpusScript.Application.VOIP)
    this.dec = new OpusScript(SAMPLE_RATE, CHANNELS, OpusScript.Application.VOIP)
    try { this.enc.setBitrate(BITRATE) } catch {}
    for (const [ctl, arg] of [[OPUS_SET_INBAND_FEC_REQUEST, 1], [OPUS_SET_PACKET_LOSS_PERC_REQUEST, 10], [OPUS_SET_DTX_REQUEST, 1]]) {
      try { this.enc.encoderCTL(ctl, arg) } catch {}
    }
  }

  encode (pcm) {
    if (!Buffer.isBuffer(pcm) || pcm.length !== PCM_BYTES) throw new Error('frame size')
    return Buffer.from(this.enc.encode(pcm, FRAME_SAMPLES))
  }

  decode (packet) {
    const out = Buffer.from(this.dec.decode(Buffer.from(packet)))
    if (out.length !== PCM_BYTES) throw new Error('not one frame')
    return out
  }

  delete () {
    try { this.enc.delete() } catch {}
    try { this.dec.delete() } catch {}
  }
}

module.exports = { OpusCodec, available, SAMPLE_RATE, FRAME_SAMPLES, PCM_BYTES, BITRATE }
