package com.domovoi.app.calls

/**
 * The call's audio over the direct link (calls from away, phase C3): Opus
 * over the fast-transfer link (UDX + secret-stream, TRANSPORT.md's probes,
 * the call's psk mixed into the link's keys). Both halves are native code
 * (native/domovoi-calls: UDX, secret-stream, libopus 1.5.2 with in-band FEC
 * and DTX, behind a C API and a JNI shim). The app talks to them only
 * through the interfaces below, so the engine ([AwayCallEngine]) and its
 * tests never need the library.
 *
 * The library is packaged only once its release is published (or with
 * `-Pdomovoi.calls.fromSource`); without it [DirectCallMedia.available] is
 * false and away calling stays hidden ([AwayCallGate]).
 */
object DirectCallMedia {
    /**
     * THE place the native implementation plugs in: [NativeDirectMedia.load]
     * returns the JNI-backed [DirectMediaProvider], or null when the library
     * isn't in this build (or won't load on this phone, or is another API
     * version). Nothing else in the app names the native code.
     */
    val provider: DirectMediaProvider? by lazy { runCatching { NativeDirectMedia.load() }.getOrNull() }

    /** Whether this app can carry a call's audio from away:
     *  [com.domovoi.app.calls.direct.NativeCalls.available], false unless
     *  the library is packaged. */
    val available: Boolean get() = provider != null
}

/**
 * The native side of calls from away: one per app. Thread-safe; each call
 * makes its own [DirectAttempt] and [CallCodec].
 */
interface DirectMediaProvider {
    /**
     * A fresh attempt for one call: binds the call's UDP socket and makes the
     * phone's half of the link (a new key pair, token half and `pq_half`,
     * TRANSPORT.md), which go to the house in `call.media`, with the
     * socket's own addresses as candidates. [stun]: STUN servers to ask,
     * through THIS socket (a server-reflexive address is the mapping of the
     * socket that asked), for its public mapping: a "stun" candidate from
     * the first that answers, the next tried when one doesn't. Empty unless
     * the house listed them (its `call.listen` answer, else an earlier
     * `call.media` one) and said `"outside_lookups": true`. Blocking; call
     * off the main thread. Throws when the socket can't be bound.
     */
    fun prepare(stun: List<Pair<String, Int>> = emptyList()): DirectAttempt

    /**
     * A fresh Opus codec at the call's settings: 16 kHz mono, VOIP, 20 ms
     * frames (320 samples), 24 kbit/s, in-band FEC and DTX on, the decoder
     * told to expect loss (the house's libopus 1.5.2 settings).
     */
    fun codec(): CallCodec
}

/** One call's link, before it is up: the phone's half, and its socket. */
interface DirectAttempt : AutoCloseable {
    /** The link's public key, 32 bytes (`call.media`'s `pub`). */
    val pub: ByteArray

    /** The phone's token half, 32 bytes (`token_half`). */
    val tokenHalf: ByteArray

    /** The phone's `pq_half`, 32 bytes: half of the call's psk. */
    val pqHalf: ByteArray

    /** The UDP port the call's socket is bound to (its candidates' port). */
    val localPort: Int

    /** The socket's own addresses (and a STUN mapping, when asked); the
     *  engine filters them ([CallCandidates.usable]) before any of them go. */
    val candidates: List<Candidate>

    /**
     * Run the house's [DirectLinkParams.step] as the initiator, after
     * [DirectLinkParams.goDelayMs]. Returns at once; [events] says how it
     * went, from the native side's own threads: exactly one of
     * [DirectLinkEvents.connected] or [DirectLinkEvents.failed], then
     * messages until [DirectLinkEvents.closed]. Called once per attempt.
     */
    fun open(params: DirectLinkParams, events: DirectLinkEvents): DirectLink

    /** Frees the socket and keys when the link never opened (or after it closed). */
    override fun close()
}

/** What the house sent back in `call.media`'s RESP, and the ids and psk the
 *  phone derived from it ([CallLinkKeys]). */
class DirectLinkParams(
    /** The call id's first 16 bytes. */
    val attemptId: ByteArray,
    /** HKDF-SHA256 over both `pq_half`s, 32 bytes: mixed into the link's keys. */
    val psk: ByteArray,
    val housePub: ByteArray,
    val houseTokenHalf: ByteArray,
    val houseCandidates: List<Candidate>,
    /** The house's STUN servers, asked only when [outsideLookups]. */
    val stun: List<Pair<String, Int>>,
    val outsideLookups: Boolean,
    /** `dial` or `punch`. */
    val step: String,
    val goDelayMs: Long,
    /** Give up (`failed("timeout")`) if the link isn't up by then. */
    val timeoutMs: Long,
) {
    override fun toString(): String = "DirectLinkParams(step $step, ${houseCandidates.size} candidates)"
}

/** The link's news, from the native side's threads. */
interface DirectLinkEvents {
    /** The link is up; [step]: how (`dial`, `ipv6` or `punch`: `call.result`'s step). */
    fun connected(step: String)

    /** It never came up; [reason] is one of [AwayCallWire.RESULT_REASONS]. */
    fun failed(reason: String)

    /** One of secret-stream's unordered messages, decrypted: a [CallPacket]. */
    fun message(data: ByteArray)

    /** The link is gone (closed by either end, or lost). */
    fun closed()
}

/** An open direct link. */
interface DirectLink : AutoCloseable {
    /** Send one unordered message (no retransmission). False: it couldn't go. */
    fun send(message: ByteArray): Boolean

    override fun close()
}

/**
 * Opus for one call (one encoder, one decoder). A frame is 320 samples of
 * 16 kHz mono PCM16. Not thread-safe: the engine calls it under its lock.
 */
interface CallCodec : AutoCloseable {
    /** One frame to a packet (1..400 bytes: DTX's silence is a 1- or 2-byte
     *  packet, sent as it is); null only when the encoder refused it. */
    fun encode(pcm: ShortArray): ByteArray?

    /** A packet to one frame, or null on a decoder error. */
    fun decode(packet: ByteArray): ShortArray?

    /** The LOST frame recovered from [next]'s in-band FEC (`opus_decode`
     *  with decode_fec = 1), or null when it carries none. */
    fun decodeFec(next: ByteArray): ShortArray?

    /** Opus's own loss concealment for a lost frame (`opus_decode` with no
     *  packet), or null. */
    fun conceal(): ShortArray?

    override fun close()
}
