package com.domovoi.app.calls

import java.nio.ByteBuffer
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/**
 * A call's messages on the direct link (phase C3; the helper's side is
 * domovoi/fh_direct/src/call.js `encode` / `parse`). Each is one of
 * secret-stream's unordered messages, after decryption:
 *
 * ```
 * cver  u8      1
 * kind  u8      1 audio, 2 keepalive, 3 report, 4 bye
 * seq   u32 BE  per direction, +1 per message
 * ts    u32 BE  audio clock in 16 kHz samples (audio only; 0 otherwise)
 * body          audio: one Opus packet, 1..400 bytes
 *               report: loss %, late %, jitter ms, buffer ms (u8, u8, u16, u16)
 *               keepalive, bye: empty
 * ```
 *
 * The audio is Opus, 16 kHz mono, VOIP, 20 ms frames (320 samples),
 * 24 kbit/s, in-band FEC and DTX on (the house's libopus 1.5.2).
 */
data class CallPacket(val kind: Int, val seq: Long, val ts: Long, val body: ByteArray) {
    fun encode(): ByteArray {
        val out = ByteBuffer.allocate(HEADER + body.size)
        out.put(CVER.toByte())
        out.put(kind.toByte())
        out.putInt((seq and 0xFFFF_FFFFL).toInt())
        out.putInt((ts and 0xFFFF_FFFFL).toInt())
        out.put(body)
        return out.array()
    }

    override fun equals(other: Any?): Boolean =
        other is CallPacket && other.kind == kind && other.seq == seq && other.ts == ts && other.body.contentEquals(body)

    override fun hashCode(): Int = ((kind * 31 + seq.hashCode()) * 31 + ts.hashCode()) * 31 + body.contentHashCode()

    companion object {
        const val CVER = 1
        const val AUDIO = 1
        const val KEEPALIVE = 2
        const val REPORT = 3
        const val BYE = 4
        const val HEADER = 10
        const val BODY_MAX = 400
        const val REPORT_SIZE = 6

        /** The codec's settings, as the house's. */
        const val SAMPLE_RATE = 16_000
        const val FRAME_MS = 20
        const val SAMPLES = 320
        const val PCM_BYTES = SAMPLES * 2
        const val BITRATE = 24_000

        /** The link's timing (call.js). */
        const val KEEPALIVE_MS = 1_000L
        const val REPORT_MS = 2_000L
        const val LINK_LOST_MS = 10_000L
        const val BAD_MAX = 50
        const val PACKETS_PER_SEC_MAX = 120
        const val SEQ_WINDOW = 64

        fun audio(seq: Long, ts: Long, opus: ByteArray): CallPacket {
            require(opus.size in 1..BODY_MAX) { "an Opus packet is 1 to $BODY_MAX bytes" }
            return CallPacket(AUDIO, seq, ts, opus)
        }

        fun keepalive(seq: Long) = CallPacket(KEEPALIVE, seq, 0, ByteArray(0))

        fun bye(seq: Long) = CallPacket(BYE, seq, 0, ByteArray(0))

        fun report(seq: Long, r: CallReport) = CallPacket(REPORT, seq, 0, r.encode())

        /** A message, or null for anything the helper would count as bad. */
        fun parse(data: ByteArray): CallPacket? {
            if (data.size < HEADER || data[0].toInt() != CVER) return null
            val b = ByteBuffer.wrap(data)
            b.position(1)
            val kind = b.get().toInt() and 0xFF
            val seq = b.int.toLong() and 0xFFFF_FFFFL
            val ts = b.int.toLong() and 0xFFFF_FFFFL
            val body = data.copyOfRange(HEADER, data.size)
            val ok = when (kind) {
                AUDIO -> body.size in 1..BODY_MAX
                REPORT -> body.size == REPORT_SIZE
                KEEPALIVE, BYE -> body.isEmpty()
                else -> false
            }
            return if (ok) CallPacket(kind, seq, ts, body) else null
        }
    }
}

/** A report's body: loss %, late %, jitter ms, buffer ms. */
data class CallReport(val loss: Int, val late: Int, val jitterMs: Int, val bufferMs: Int) {
    fun encode(): ByteArray = ByteBuffer.allocate(CallPacket.REPORT_SIZE)
        .put(loss.coerceIn(0, 100).toByte())
        .put(late.coerceIn(0, 100).toByte())
        .putShort(jitterMs.coerceIn(0, 65535).toShort())
        .putShort(bufferMs.coerceIn(0, 65535).toShort())
        .array()

    companion object {
        fun of(body: ByteArray): CallReport? {
            if (body.size != CallPacket.REPORT_SIZE) return null
            val b = ByteBuffer.wrap(body)
            return CallReport(b.get().toInt() and 0xFF, b.get().toInt() and 0xFF, b.short.toInt() and 0xFFFF, b.short.toInt() and 0xFFFF)
        }
    }
}

/** The direct link's ids and keys for a call (API_REFERENCE "The direct link"). */
object CallLinkKeys {
    const val PSK_INFO = "domovoi-call-direct-pq-v1"

    /** The attempt id: the call id's first 16 bytes. */
    fun attemptId(callId: String): ByteArray? = CallProof.unb64url(callId, 32)?.copyOf(16)

    /** HKDF-SHA256(salt = the call id's 32 bytes, ikm = the phone's pq half
     *  then the house's, info = [PSK_INFO]), 32 bytes. */
    fun psk(callId: String, pqHalfPhone: ByteArray, pqHalfHouse: ByteArray): ByteArray? {
        val salt = CallProof.unb64url(callId, 32) ?: return null
        if (pqHalfPhone.size != 32 || pqHalfHouse.size != 32) return null
        val prk = hmac(salt, pqHalfPhone + pqHalfHouse)
        return hmac(prk, PSK_INFO.toByteArray(Charsets.UTF_8) + byteArrayOf(1))
    }

    private fun hmac(key: ByteArray, data: ByteArray): ByteArray =
        Mac.getInstance("HmacSHA256").apply { init(SecretKeySpec(key, "HmacSHA256")) }.doFinal(data)
}
