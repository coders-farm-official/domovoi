package com.domovoi.app.calls

import com.domovoi.app.calls.direct.NativeCalls
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.concurrent.thread

/**
 * Where native/domovoi-calls plugs into the app: the ONLY file that uses its
 * JNI binding ([NativeCalls]), behind the interfaces in DirectMedia.kt.
 *
 * [load] gives the provider when the library is in this build and is the
 * API version the binding was written for ([NativeCalls.available]); the
 * build packages it only once its release is published (or with
 * `-Pdomovoi.calls.fromSource`; native/domovoi-calls/README.md). Otherwise
 * null, and away calling stays hidden.
 */
internal object NativeDirectMedia {
    fun load(): DirectMediaProvider? = if (NativeCalls.available) NativeProvider else null

    /** The kinds as call.media spells them, as the library numbers them. */
    private val KINDS = mapOf(
        "lan" to NativeCalls.KIND_LAN, "ipv6" to NativeCalls.KIND_IPV6, "upnp" to NativeCalls.KIND_UPNP,
        "forward" to NativeCalls.KIND_FORWARD, "stun" to NativeCalls.KIND_STUN, "cached" to NativeCalls.KIND_CACHED,
        "guess" to NativeCalls.KIND_GUESS,
    )

    /** "family|address|port" (the binding's address text) as a candidate of [kind]. */
    internal fun candidateOf(text: String, kind: String? = null): Candidate? {
        val parts = text.split('|')
        if (parts.size != 3) return null
        val family = parts[0].toIntOrNull() ?: return null
        val port = parts[2].toIntOrNull()?.takeIf { it in 1..65535 } ?: return null
        val k = kind ?: if (family == NativeCalls.FAMILY_IPV6) "ipv6" else "lan"
        return Candidate(family, k, parts[1], port)
    }

    /** The first of at most [MAX_STUN_SERVERS] of [stun] whose lookup
     *  ([ask]: the binding's address text, or null) answers, as a "stun"
     *  candidate; null when none does. */
    internal fun stunCandidate(stun: List<Pair<String, Int>>, ask: (String, Int) -> String?): Candidate? {
        for ((host, port) in stun.take(MAX_STUN_SERVERS)) {
            ask(host, port)?.let { candidateOf(it, "stun") }?.let { return it }
        }
        return null
    }

    private fun check(rc: Int, what: String) {
        if (rc != NativeCalls.OK) throw java.io.IOException("$what failed ($rc)")
    }

    private object NativeProvider : DirectMediaProvider {
        override fun prepare(stun: List<Pair<String, Int>>): DirectAttempt {
            val pub = ByteArray(NativeCalls.KEY_BYTES)
            val secret = ByteArray(NativeCalls.SECRET_KEY_BYTES)
            val token = ByteArray(NativeCalls.KEY_BYTES)
            val pq = ByteArray(NativeCalls.KEY_BYTES)
            check(NativeCalls.nativeKeypair(pub, secret), "the call's key pair")
            check(NativeCalls.nativeRandom(token), "the token half")
            check(NativeCalls.nativeRandom(pq), "the pq half")
            val err = IntArray(1)
            val link = NativeCalls.nativeLinkNew(0, true, err)
            if (link == 0L) {
                secret.fill(0)
                throw java.io.IOException("the call's socket couldn't open (${err[0]})")
            }
            val candidates = ArrayList<Candidate>()
            runCatching { NativeCalls.nativeLinkLocalAddresses(link) }.getOrNull().orEmpty()
                .mapNotNullTo(candidates) { candidateOf(it) }
            // Through the call's own socket (its public mapping, nobody
            // else's): the next server when one doesn't answer.
            stunCandidate(stun) { host, port ->
                runCatching { NativeCalls.nativeLinkStun(link, host, port, STUN_TIMEOUT_MS, IntArray(1)) }.getOrNull()
            }?.let(candidates::add)
            return NativeAttempt(link, pub, secret, token, pq, NativeCalls.nativeLinkPort(link), candidates)
        }

        override fun codec(): CallCodec {
            val err = IntArray(1)
            val h = NativeCalls.nativeOpusNew(err)
            if (h == 0L) throw java.io.IOException("the codec couldn't start (${err[0]})")
            return NativeCodec(h)
        }
    }

    /**
     * One call's link. The native link runs its own network thread; here a
     * waiter (the step's outcome) and a reader (the messages). It is freed
     * once both have stopped, never from either of them while the other runs.
     */
    private class NativeAttempt(
        private val link: Long,
        override val pub: ByteArray,
        private val secret: ByteArray,
        override val tokenHalf: ByteArray,
        override val pqHalf: ByteArray,
        override val localPort: Int,
        override val candidates: List<Candidate>,
    ) : DirectAttempt {
        private val closed = AtomicBoolean(false)
        private val freed = AtomicBoolean(false)
        @Volatile private var waiter: Thread? = null
        @Volatile private var reader: Thread? = null

        override fun open(params: DirectLinkParams, events: DirectLinkEvents): DirectLink {
            val house = params.houseCandidates.filter { it.kind in KINDS }.take(NativeCalls.MAX_CANDIDATES)
            val rc = NativeCalls.nativeLinkConnect(
                link, params.attemptId, pub, secret, tokenHalf, params.houseTokenHalf, params.housePub, params.psk,
                house.map { it.family }.toIntArray(), house.map { KINDS.getValue(it.kind) }.toIntArray(),
                house.map { it.address }.toTypedArray(), house.map { it.port }.toIntArray(),
                if (params.step == "dial") NativeCalls.STEP_DIAL else NativeCalls.STEP_PUNCH,
                params.goDelayMs.coerceIn(0, 10_000).toInt(),
            )
            // The library copied the secret key (and wipes its copy).
            secret.fill(0)
            val direct = NativeLink(link, closed)
            if (rc != NativeCalls.OK) {
                events.failed("failed")
                return direct
            }
            val deadline = System.currentTimeMillis() + params.goDelayMs + params.timeoutMs
            waiter = thread(name = "away-call-link", isDaemon = true) {
                var state = NativeCalls.LINK_PROBING
                while (!closed.get() && state in WAITING) {
                    val left = deadline - System.currentTimeMillis()
                    if (left <= 0) break
                    state = NativeCalls.nativeLinkWait(link, state, minOf(left, 1_000L).toInt())
                }
                when {
                    closed.get() -> Unit
                    state == NativeCalls.LINK_CONNECTED -> {
                        events.connected(NativeCalls.nativeLinkResultStep(link) ?: "dial")
                        reader = thread(name = "away-call-recv", isDaemon = true) { read(events) }
                    }
                    state == NativeCalls.LINK_FAILED || state == NativeCalls.LINK_CLOSED -> {
                        val info = LongArray(NativeCalls.INFO_SIZE)
                        runCatching { NativeCalls.nativeLinkInfo(link, info) }
                        events.failed(NativeCalls.nativeReasonText(info[NativeCalls.INFO_REASON].toInt()))
                    }
                    else -> {
                        NativeCalls.nativeLinkClose(link)
                        events.failed("timeout")
                    }
                }
            }
            return direct
        }

        private fun read(events: DirectLinkEvents) {
            val buf = ByteArray(NativeCalls.MESSAGE_MAX)
            while (!closed.get()) {
                val n = NativeCalls.nativeLinkRecv(link, buf, RECV_WAIT_MS)
                when {
                    n > 0 -> events.message(buf.copyOf(n))
                    n == NativeCalls.ERR_TIMEOUT -> continue
                    else -> {
                        if (!closed.get()) events.closed()
                        return
                    }
                }
            }
        }

        /** Closes the link now; frees it once the waiter and reader are done
         *  (on a thread of its own: this may be called from either). */
        override fun close() {
            closed.set(true)
            NativeCalls.nativeLinkClose(link)
            secret.fill(0)
            if (!freed.compareAndSet(false, true)) return
            thread(name = "away-call-free", isDaemon = true) {
                waiter?.join()
                reader?.join()
                NativeCalls.nativeLinkFree(link)
            }
        }
    }

    private class NativeLink(private val link: Long, private val closed: AtomicBoolean) : DirectLink {
        override fun send(message: ByteArray): Boolean =
            !closed.get() && NativeCalls.nativeLinkSend(link, message, 0, message.size) == NativeCalls.OK

        override fun close() {
            closed.set(true)
            NativeCalls.nativeLinkClose(link)
        }
    }

    /** Opus for one call; PCM crosses as 640-byte little-endian frames. */
    private class NativeCodec(private val h: Long) : CallCodec {
        private val freed = AtomicBoolean(false)

        override fun encode(pcm: ShortArray): ByteArray? {
            if (freed.get()) return null
            val out = ByteArray(NativeCalls.OPUS_MAX)
            val n = NativeCalls.nativeOpusEncode(h, toBytes(pcm), out)
            return if (n > 0) out.copyOf(n) else null
        }

        override fun decode(packet: ByteArray): ShortArray? = frame { NativeCalls.nativeOpusDecode(h, packet, packet.size, it) }

        override fun decodeFec(next: ByteArray): ShortArray? = frame { NativeCalls.nativeOpusDecodeFec(h, next, next.size, it) }

        override fun conceal(): ShortArray? = frame { NativeCalls.nativeOpusConceal(h, it) }

        private inline fun frame(fn: (ByteArray) -> Int): ShortArray? {
            if (freed.get()) return null
            val pcm = ByteArray(NativeCalls.PCM_BYTES)
            return if (fn(pcm) == NativeCalls.OK) toShorts(pcm) else null
        }

        override fun close() {
            if (freed.compareAndSet(false, true)) NativeCalls.nativeOpusFree(h)
        }
    }

    internal fun toBytes(pcm: ShortArray): ByteArray {
        val b = ByteBuffer.allocate(pcm.size * 2).order(ByteOrder.LITTLE_ENDIAN)
        b.asShortBuffer().put(pcm)
        return b.array()
    }

    internal fun toShorts(bytes: ByteArray): ShortArray {
        val out = ShortArray(bytes.size / 2)
        ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN).asShortBuffer().get(out)
        return out
    }

    private val WAITING = setOf(NativeCalls.LINK_IDLE, NativeCalls.LINK_PROBING, NativeCalls.LINK_HANDSHAKE)
    /** Each server's answer is waited for this long; at most
     *  [MAX_STUN_SERVERS] are asked, so a call waits 3 s at worst. */
    private const val STUN_TIMEOUT_MS = 1_500
    internal const val MAX_STUN_SERVERS = 2
    private const val RECV_WAIT_MS = 500
}
