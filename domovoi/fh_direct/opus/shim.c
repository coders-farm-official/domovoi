/*
 * The one function the helper's Opus loader (src/opus.js) needs beyond
 * libopus's own exports: opus_encoder_ctl is variadic, which plain
 * WebAssembly calls can't reach, so the four settings the call codec makes
 * (CALLS.md 4.4) each get a fixed-signature case here. Anything else is
 * OPUS_UNIMPLEMENTED. Built with libopus by scripts/dev/fh_direct_opus.sh.
 *
 * Domovoi's own code: MIT (see the repository's LICENSE).
 */
#include <opus.h>

int domovoi_opus_encoder_set(OpusEncoder *st, int request, int value)
{
    switch (request) {
    case OPUS_SET_BITRATE_REQUEST:
        return opus_encoder_ctl(st, OPUS_SET_BITRATE(value));
    case OPUS_SET_INBAND_FEC_REQUEST:
        return opus_encoder_ctl(st, OPUS_SET_INBAND_FEC(value));
    case OPUS_SET_PACKET_LOSS_PERC_REQUEST:
        return opus_encoder_ctl(st, OPUS_SET_PACKET_LOSS_PERC(value));
    case OPUS_SET_DTX_REQUEST:
        return opus_encoder_ctl(st, OPUS_SET_DTX(value));
    default:
        return OPUS_UNIMPLEMENTED;
    }
}
