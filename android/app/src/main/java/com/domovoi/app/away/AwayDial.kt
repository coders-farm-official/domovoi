package com.domovoi.app.away

import kotlinx.coroutines.ensureActive
import kotlin.coroutines.coroutineContext

/**
 * Which preface a phone speaks (docs/FRIEND_HOUSES_WIRE.md "Away chat:
 * DAC2"; no downgrade):
 *
 *  - the house is **pinned** (a verified v2 document, or a DAC2 handshake
 *    that completed): `DAC2` only. A close before message 2 is a failed
 *    connection. DAC1 is never spoken to it.
 *  - **not yet pinned**: `DAC2` first. Only a stream that closed before a
 *    complete message 2 ([Dac2Closed]) falls back to DAC1 (a house from
 *    before 1.6.0 closes on the unknown preface). A bad message 2, a
 *    timeout or a failing ML-KEM library ([AwayHandshakeFailed]) never does.
 *    The fallback is logged by this fact alone, never with a key.
 */
object AwayDial {
    suspend fun dial(
        open: suspend () -> AwayStream,
        e: AwayEnrolment,
        version: String,
        pinned: Boolean,
        /** False once a stop or a hard stop made another stream pointless. */
        mayRetry: () -> Boolean = { true },
        kem: KemBackend = HybridKem.backend,
        log: (String) -> Unit = ::logDial,
        timeoutMs: Long = AwayConnection.HANDSHAKE_TIMEOUT_MS,
        rekeyFrames: Int = AwayConnection.REKEY_FRAMES,
        rekeyMs: Long = AwayConnection.REKEY_MS,
        monotonic: () -> Long = { System.nanoTime() / 1_000_000 },
        pingEveryMs: Long = AwayWire.PING_EVERY_MS,
        maxAgeMs: Long = AwayConnection.MAX_AGE_MS,
    ): AwayConnection {
        val house = e.housePublicBytes() ?: throw AwaySilence("no house key")
        val phone = e.noisePrivateBytes()
        try {
            return try {
                AwayConnection.openHybrid(
                    open(), phone, house, version, timeoutMs = timeoutMs, pingEveryMs = pingEveryMs, kem = kem,
                    monotonic = monotonic, rekeyFrames = rekeyFrames, rekeyMs = rekeyMs, maxAgeMs = maxAgeMs,
                )
            } catch (x: Dac2Closed) {
                if (pinned) {
                    log("away chat: a house this phone pinned to DAC2 closed before message 2; not trying DAC1")
                    throw x
                }
                coroutineContext.ensureActive()
                if (!mayRetry()) throw x
                log("away chat: the house closed before message 2 on DAC2 and isn't pinned; trying DAC1")
                AwayConnection.open(open(), phone, house, version, timeoutMs = timeoutMs, pingEveryMs = pingEveryMs)
            }
        } finally {
            phone.fill(0)
        }
    }

    private fun logDial(line: String) {
        runCatching { android.util.Log.i("AwayChat", line) }
    }
}
