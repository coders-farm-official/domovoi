package com.domovoi.app.calls.direct

/**
 * Calls from away's native library, libdomovoi_calls.so (the repository's
 * native/domovoi-calls: the direct link, UDX + secret-stream's Noise XX with
 * the call's psk, as the house's fast-transfer helper runs it, and the call
 * codec, libopus 1.5.2). These are its JNI calls (src/dc_jni.c), one for one
 * with include/domovoi_calls.h's dc_link_*, dc_opus_* and key functions; the
 * call session itself (call.js) runs in Kotlin over them.
 *
 * [available] is false when the library isn't in this build (the app's
 * Gradle task packages the published release, or -Pdomovoi.calls.fromSource's
 * build; none only while a new version isn't published yet,
 * native/domovoi-calls/README.md) or is another API version: away calling
 * then stays hidden.
 *
 * Handles are the native pointers as a Long (0 is none); free each exactly
 * once (close first), never use one after. Every call may come from any
 * thread; [nativeLinkWait], [nativeLinkRecv] and [nativeLinkStun] block.
 * Results are 0 (ok) or a negative code, [OK] and the ERR_ constants. PCM is
 * a 640-byte array: 320 samples of 16 kHz mono, 16-bit little-endian.
 */
object NativeCalls {
    const val API_VERSION = 1

    /** dc_* results. */
    const val OK = 0
    const val ERR_INVALID = -1
    const val ERR_STATE = -2
    const val ERR_NOMEM = -3
    const val ERR_SYSTEM = -4
    const val ERR_TIMEOUT = -5
    const val ERR_CLOSED = -6
    const val ERR_CODEC = -7

    const val FAMILY_IPV4 = 4
    const val FAMILY_IPV6 = 6

    /** Candidate kinds (call.media's), in the house's preference order. */
    const val KIND_LAN = 0
    const val KIND_IPV6 = 1
    const val KIND_UPNP = 2
    const val KIND_FORWARD = 3
    const val KIND_STUN = 4
    const val KIND_CACHED = 5
    const val KIND_GUESS = 6
    const val KIND_REFLEXIVE = 7

    const val STEP_DIAL = 1
    const val STEP_PUNCH = 2

    /** nativeLinkWait / nativeLinkInfo states. */
    const val LINK_IDLE = 0
    const val LINK_PROBING = 1
    const val LINK_HANDSHAKE = 2
    const val LINK_CONNECTED = 3
    const val LINK_FAILED = 4
    const val LINK_CLOSED = 5

    /** Reasons; [nativeReasonText] gives call.result's word for each. */
    const val REASON_NONE = 0
    const val REASON_NO_PACKETS = 1
    const val REASON_UDP_BLOCKED = 2
    const val REASON_TIMEOUT = 3
    const val REASON_WRONG_KEY = 4
    const val REASON_CANCELLED = 5
    const val REASON_REMOTE = 6
    const val REASON_LOST = 7
    const val REASON_CLOSED = 8
    const val REASON_FAILED = 9

    const val KEY_BYTES = 32
    const val SECRET_KEY_BYTES = 64
    const val ATTEMPT_ID_BYTES = 16
    const val PCM_BYTES = 640
    const val OPUS_MAX = 400
    const val MESSAGE_MAX = 1024
    const val MAX_CANDIDATES = 16

    /** nativeLinkInfo's array: what each index holds. */
    const val INFO_STATE = 0
    const val INFO_REASON = 1
    const val INFO_STEP = 2
    const val INFO_PAIR_FAMILY = 3
    const val INFO_PAIR_KIND = 4
    const val INFO_PAIR_PORT = 5
    const val INFO_PQ = 6
    const val INFO_RTT_MS = 7
    const val INFO_PROBES = 8
    const val INFO_MESSAGES_IN = 9
    const val INFO_MESSAGES_OUT = 10
    const val INFO_SIZE = 11

    val available: Boolean by lazy {
        try {
            System.loadLibrary("domovoi_calls")
            nativeApiVersion() == API_VERSION
        } catch (_: Throwable) {
            false
        }
    }

    @JvmStatic external fun nativeApiVersion(): Int

    @JvmStatic external fun nativeVersion(): String

    // ── keys ──

    /** A fresh Ed25519 pair for one call's link: [pub] (32) is call.media's "pub". */
    @JvmStatic external fun nativeKeypair(pub: ByteArray, secret: ByteArray): Int

    @JvmStatic external fun nativeRandom(out: ByteArray): Int

    @JvmStatic external fun nativeCallPsk(callId: ByteArray, pqHalfPhone: ByteArray, pqHalfHouse: ByteArray, out: ByteArray): Int

    // ── the link ──

    /** Binds the call's UDP socket (port 0: any) and starts its thread; 0 with err[0] on failure. */
    @JvmStatic external fun nativeLinkNew(port: Int, ipv6: Boolean, err: IntArray): Long

    @JvmStatic external fun nativeLinkPort(link: Long): Int

    /** This phone's own addresses on the link's port, each "family|address|port". */
    @JvmStatic external fun nativeLinkLocalAddresses(link: Long): Array<String>

    /** One STUN lookup through the link's socket (blocks): "family|address|port", or null with err[0]. */
    @JvmStatic external fun nativeLinkStun(link: Long, host: String, port: Int, timeoutMs: Int, err: IntArray): String?

    /** Starts the step (after goDelayMs); the house's candidates as parallel arrays. [psk] null: none. */
    @JvmStatic external fun nativeLinkConnect(
        link: Long,
        attemptId: ByteArray,
        publicKey: ByteArray,
        secretKey: ByteArray,
        localToken: ByteArray,
        remoteToken: ByteArray,
        remoteKey: ByteArray,
        psk: ByteArray?,
        families: IntArray,
        kinds: IntArray,
        addresses: Array<String>,
        ports: IntArray,
        step: Int,
        goDelayMs: Int,
    ): Int

    /** Blocks until the state isn't [state] (or [timeoutMs]; -1 for ever); the state then. */
    @JvmStatic external fun nativeLinkWait(link: Long, state: Int, timeoutMs: Int): Int

    /** Fills [out] (INFO_SIZE) and returns the pair's address, or null. */
    @JvmStatic external fun nativeLinkInfo(link: Long, out: LongArray): String?

    /** call.result's word: no_direct_path, udp_blocked, timeout, cancelled, link_lost or failed. */
    @JvmStatic external fun nativeReasonText(reason: Int): String

    /** call.result's "step" (punch, ipv6 or dial) for a connected link, else null. */
    @JvmStatic external fun nativeLinkResultStep(link: Long): String?

    /** One unordered message (never blocks; queued for the link's thread). */
    @JvmStatic external fun nativeLinkSend(link: Long, message: ByteArray, offset: Int, length: Int): Int

    /** The next message into [buf] (at least MESSAGE_MAX): its length, ERR_TIMEOUT or ERR_CLOSED. */
    @JvmStatic external fun nativeLinkRecv(link: Long, buf: ByteArray, timeoutMs: Int): Int

    @JvmStatic external fun nativeLinkClose(link: Long)

    @JvmStatic external fun nativeLinkFree(link: Long)

    // ── the codec ──

    @JvmStatic external fun nativeOpusNew(err: IntArray): Long

    /** A 640-byte frame into [out] (at least OPUS_MAX): the packet's length, or ERR_CODEC. */
    @JvmStatic external fun nativeOpusEncode(codec: Long, pcm: ByteArray, out: ByteArray): Int

    @JvmStatic external fun nativeOpusDecode(codec: Long, packet: ByteArray, length: Int, pcm: ByteArray): Int

    /** The lost frame before [nextPacket], from its in-band FEC. */
    @JvmStatic external fun nativeOpusDecodeFec(codec: Long, nextPacket: ByteArray, length: Int, pcm: ByteArray): Int

    @JvmStatic external fun nativeOpusConceal(codec: Long, pcm: ByteArray): Int

    @JvmStatic external fun nativeOpusFree(codec: Long)
}
