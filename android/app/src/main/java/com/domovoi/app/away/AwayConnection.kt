package com.domovoi.app.away

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.ReceiveChannel
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.longOrNull
import java.io.ByteArrayOutputStream
import java.io.Closeable
import java.io.DataInputStream
import java.io.EOFException
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong

/** A byte stream to the house's away onion (or, in tests, its listener). */
interface AwayStream : Closeable {
    val input: InputStream
    val output: OutputStream
}

/** A plain socket as an [AwayStream]. */
class SocketStream(private val socket: java.net.Socket) : AwayStream {
    override val input: InputStream = socket.getInputStream()
    override val output: OutputStream = socket.getOutputStream()
    override fun close() = runCatching { socket.close() }.let { }
}

/** One message (or the end) for one request. */
sealed interface HouseReply {
    /** The request's answer (a split RESP joined up). */
    data class Resp(val body: JsonObject) : HouseReply

    /** One stream event (`delta`, `done`, `error`). */
    data class Event(val body: JsonObject) : HouseReply {
        val type: String? get() = (body["type"] as? JsonPrimitive)?.contentOrNull
    }

    /** The house refused the request; it is over. */
    data class Err(val code: String, val detail: String, val retryAfter: Long?) : HouseReply

    /** The connection closed before the request was over: [code] is the
     *  house's BYE (`revoked`, `away_off`, `idle`, …), null when it closed
     *  without a word (or the network did). */
    data class Closed(val code: String?) : HouseReply
}

/** How a connection ended. */
data class AwayClosed(
    /** The house's BYE code, or null for a close without one. */
    val code: String?,
    /** Closed during the handshake: the house (or Tor) said nothing at all. */
    val duringHandshake: Boolean = false,
)

/** The house closed (or never answered) during the handshake: §2.3's
 *  silence. The app says "Can't reach your house." and re-checks
 *  `GET /api/away/status` the next time it is home. */
open class AwaySilence(message: String) : IOException(message)

/** DAC2 only: the stream closed before a complete message 2 arrived (the
 *  one case a phone that hasn't pinned the house falls back to DAC1 on). */
class Dac2Closed(message: String) : AwaySilence(message)

/** DAC2 only: the handshake failed in a way that is never a reason to try
 *  DAC1: a message 2 that doesn't verify or doesn't fit, a timeout, a
 *  library that is missing or refused. */
class AwayHandshakeFailed(message: String) : AwaySilence(message)

/**
 * One connection to the house's away listener: the preface, the Noise IK
 * handshake with PHONE_HELLO / HOUSE_HELLO, then framed messages both ways
 * (AWAY-CHAT-WIRE §2–3). [call] sends one request and returns its replies
 * in order; a reader routes the house's messages to their request. At most
 * [AwayWire.OPEN_REQUESTS] requests are open at once (a fifth waits). A
 * PING goes every [AwayWire.PING_EVERY_MS] when nothing else did.
 *
 * Nothing from a message's text or a picture is logged here.
 */
class AwayConnection private constructor(
    private val stream: AwayStream,
    private val transport: NoiseTransport,
    val maxPicture: Long,
    private val clock: () -> Long,
    private val pingEveryMs: Long,
    private val monotonic: () -> Long = { System.nanoTime() / 1_000_000 },
    private val rekeyFrames: Int = REKEY_FRAMES,
    private val rekeyMs: Long = REKEY_MS,
    private val maxAgeMs: Long = MAX_AGE_MS,
) {
    /** Whether this is a DAC2 connection (hybrid keys, rekeying). */
    val hybrid: Boolean get() = transport.hybrid
    private val openedAtMono = monotonic()
    private var rekeyedAt = openedAtMono

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    /** Encryption and the write, one message at a time; [close] only tries it. */
    private val writeLock = java.util.concurrent.locks.ReentrantLock()
    private val lastWrite = AtomicLong(clock())
    private val nextReq = AtomicLong(1)
    private val open = Semaphore(AwayWire.OPEN_REQUESTS)
    private val requests = ConcurrentHashMap<Long, Pending>()
    private val _closed = MutableStateFlow<AwayClosed?>(null)
    private val closing = AtomicBoolean(false)

    /** Set once the connection is over. */
    val closed: StateFlow<AwayClosed?> = _closed

    val isOpen: Boolean get() = _closed.value == null

    /** The server this connection was dialled for, set by [AwaySession] when it
     *  keeps it. Null for a connection made outside a session. */
    @Volatile var house: String? = null

    /** Told of each frame received from the house, the PONG to a ping
     *  included: proof it was there just now. Changes nothing here. */
    @Volatile var onHeard: (() -> Unit)? = null

    private class Pending(
        val channel: Channel<HouseReply>,
        /** A `chat.lookup` (1.6.0): its RESP is always followed by the
         *  reply's events, so it stays open until `done` or `error`. */
        val lookup: Boolean = false,
        /** Calls (1.6.0): a `call.listen` or `call.media` stays open after
         *  its RESP, until its last EVENT ([lastEvents]). */
        val staysOpen: Boolean = false,
        val lastEvents: Set<String> = CHAT_LAST_EVENTS,
    ) {
        val respParts = ByteArrayOutputStream()
        @Volatile var refused = false
        @Volatile var done = false
    }

    /** How many requests hold one of the [AwayWire.OPEN_REQUESTS] slots
     *  now (for tests: none may be left held once its caller is gone). */
    val openRequests: Int get() = requests.size

    /** When a frame (or the handshake) last came in on this connection. */
    @Volatile private var lastHeardAt = monotonic()

    /** How long this connection, and no other, has been silent. */
    val silentMs: Long get() = monotonic() - lastHeardAt

    /** This connection's steady clock, to say whether it was heard since. */
    fun mark(): Long = monotonic()

    fun heardSince(mark: Long): Boolean = lastHeardAt > mark

    private fun start() {
        scope.launch { readLoop() }
        scope.launch { pingLoop() }
    }

    // ── Writing ────────────────────────────────────────────────────────

    /** Encrypt and write one message; encryption and writing in one lock,
     *  so the nonces go out in order. */
    private fun write(plain: ByteArray) {
        writeLock.lock()
        try {
            if (!isOpen) throw IOException("the connection is closed")
            if (transport.hybrid && (transport.sentSinceRekey >= rekeyFrames || monotonic() - rekeyedAt >= rekeyMs)) {
                // The last frame under the old key, then the switch.
                stream.output.write(AwayWire.frame(transport.encrypt(AwayWire.message(AwayWire.REKEY, 0))))
                transport.rekeySend()
                rekeyedAt = monotonic()
            }
            val data = AwayWire.frame(transport.encrypt(plain))
            stream.output.write(data)
            stream.output.flush()
            lastWrite.set(clock())
        } finally {
            writeLock.unlock()
        }
    }

    private suspend fun pingLoop() {
        while (scope.isActive && isOpen) {
            delay(minOf(5_000L, pingEveryMs))
            // A hybrid connection older than 24 hours is closed and dialled
            // again (docs/FRIEND_HOUSES_WIRE.md "Rekeying").
            if (transport.hybrid && monotonic() - openedAtMono >= maxAgeMs) return close()
            if (clock() - lastWrite.get() >= pingEveryMs) {
                runCatching { write(AwayWire.message(AwayWire.PING, 0)) }.onFailure { end(null) }
            }
        }
    }

    // ── Reading ────────────────────────────────────────────────────────

    private fun readLoop() {
        val input = DataInputStream(stream.input)
        try {
            while (isOpen) {
                val size = input.readUnsignedShort()
                if (size == 0) return end(null)
                val data = ByteArray(size).also { input.readFully(it) }
                val msg = AwayWire.parseHouse(transport.decrypt(data), transport.hybrid) ?: return end(null)
                lastHeardAt = monotonic()
                runCatching { onHeard?.invoke() }
                if (msg.kind == AwayWire.HOUSE_REKEY) {
                    transport.rekeyRecv() // the house's sending key changes now
                    continue
                }
                route(msg)
            }
        } catch (e: Exception) {
            end(null)
        }
    }

    private fun route(msg: HouseMessage) {
        when (msg.kind) {
            AwayWire.PONG -> return
            AwayWire.HOUSE_BYE -> {
                val code = AwayWire.parseObject(msg.body)?.get("code")?.let { it as? JsonPrimitive }?.contentOrNull
                return end(code ?: "")
            }
        }
        val p = requests[msg.req] ?: return
        when (msg.kind) {
            AwayWire.RESP -> {
                p.respParts.write(msg.body)
                if (p.respParts.size() > AwayWire.MAX_RESP) return end(null)
                if (msg.more) return
                val body = AwayWire.parseObject(p.respParts.toByteArray()) ?: return end(null)
                p.respParts.reset()
                p.channel.trySend(HouseReply.Resp(body))
                if (!p.lookup && !p.staysOpen && !streams(body)) finish(msg.req, p)
            }
            AwayWire.EVENT -> {
                val ev = HouseReply.Event(AwayWire.parseObject(msg.body) ?: return end(null))
                p.channel.trySend(ev)
                if (ev.type in p.lastEvents) finish(msg.req, p)
            }
            AwayWire.ERR -> {
                val o = AwayWire.parseObject(msg.body)
                p.refused = true
                p.channel.trySend(
                    HouseReply.Err(
                        o?.string("code") ?: "internal",
                        o?.string("detail").orEmpty(),
                        (o?.get("retry_after") as? JsonPrimitive)?.longOrNull,
                    ),
                )
                finish(msg.req, p)
            }
        }
    }

    @Synchronized
    private fun finish(req: Long, p: Pending) {
        if (p.done) return
        p.done = true
        requests.remove(req)
        p.channel.close()
        open.release()
    }

    private fun end(code: String?) {
        if (!closing.compareAndSet(false, true)) return
        _closed.value = AwayClosed(code?.ifEmpty { null })
        for ((req, p) in requests) {
            p.channel.trySend(HouseReply.Closed(code?.ifEmpty { null }))
            finish(req, p)
        }
        runCatching { stream.close() }
        scope.cancel()
        // Keys zeroed unless a write holds them right now (it finds the
        // connection closed on its next try; its keys go with the object).
        if (writeLock.tryLock()) {
            try { transport.wipe() } finally { writeLock.unlock() }
        }
    }

    // ── Requests ───────────────────────────────────────────────────────

    /**
     * Send [request] (one of §4's, as [AwayWire] builds them) and, for a
     * `chat.send` with a picture, its [picture] in BLOB pieces right after
     * (stopping at once if the house refuses the request: §8 item 7), then
     * hand its replies to [use], in order. The channel closes when the
     * request is over: a RESP that ends it, the last EVENT (`done` /
     * `error`), an ERR, or [HouseReply.Closed].
     *
     * Whatever way [use] ends (its answer, an exception, the caller
     * cancelled or gone), the request's slot is free again when this
     * returns: one the house hasn't finished is let go here (its later
     * messages are dropped; the house still counts it until it ends, and
     * says `busy` itself if that matters). A request cut off part-way
     * through its picture (cancelled, or the write failed) can't be taken
     * back on the wire, so the connection closes (BYE): the house drops the
     * half-sent request at once instead of waiting out its 120 s.
     */
    suspend fun <T> exchange(request: JsonObject, picture: ByteArray? = null, use: suspend (ReceiveChannel<HouseReply>) -> T): T {
        val (req, p) = begin(request, picture)
        try {
            return use(p.channel)
        } finally {
            finish(req, p)
        }
    }

    /** [exchange]'s first half, for callers that read the channel themselves
     *  (tests). The slot is let go when the request ends. */
    suspend fun call(request: JsonObject, picture: ByteArray? = null): ReceiveChannel<HouseReply> = begin(request, picture).second.channel

    private suspend fun begin(request: JsonObject, picture: ByteArray?): Pair<Long, Pending> {
        val json = AwayWire.encode(request)
        if (json.size > AwayWire.MAX_REQ) throw TooLarge()
        open.acquire()
        val req = nextReq.getAndIncrement().let { if (it > 0xFFFF_FFFFL) 1L.also { nextReq.set(2) } else it }
        val op = (request["op"] as? JsonPrimitive)?.contentOrNull
        val callEnds = CALL_LAST_EVENTS[op]
        // A chat.lookup's RESP ({chat_id, message_id}) is always followed
        // by the reply's events, as a send's is (1.6.0).
        val p = if (callEnds != null) Pending(Channel(Channel.UNLIMITED), staysOpen = true, lastEvents = callEnds)
        else Pending(Channel(Channel.UNLIMITED), lookup = op == "chat.lookup")
        requests[req] = p
        if (!isOpen) {
            p.channel.trySend(HouseReply.Closed(_closed.value?.code))
            finish(req, p)
            return req to p
        }
        try {
            withContext(Dispatchers.IO) {
                for (m in AwayWire.requestMessages(req, json)) write(m)
                if (picture != null) {
                    for (body in AwayWire.blobBodies(picture)) {
                        if (p.refused || !isOpen) break
                        ensureActive()
                        write(AwayWire.message(AwayWire.BLOB, req, body))
                    }
                }
            }
        } catch (e: IOException) {
            end(null)
        } catch (e: Throwable) {
            // Cancelled (or anything else) part-way: nothing half-sent may
            // stay open on this connection.
            withContext(NonCancellable + Dispatchers.IO) { close() }
            finish(req, p)
            throw e
        }
        return req to p
    }

    /**
     * Say BYE and close (the chat screen closed). Never waits on the wire
     * (R7-TOR-5): with another write stuck holding the lock (a slow onion,
     * a picture going out) it closes without the BYE, and a BYE that can't
     * go out within [BYE_WAIT_MS] is cut short. Closing the stream ends any
     * write still blocked on it.
     */
    fun close() {
        if (!isOpen) return
        if (writeLock.tryLock()) {
            val guard = scope.launch {
                delay(BYE_WAIT_MS)
                end(null)
            }
            try {
                runCatching { write(AwayWire.message(AwayWire.BYE, 0)) }
            } finally {
                writeLock.unlock()
                guard.cancel()
            }
        }
        end(null)
    }

    companion object {
        /** A chat request's last EVENTs. */
        private val CHAT_LAST_EVENTS = setOf("done", "error")

        /** Calls from away (1.6.0, docs/API_REFERENCE.md "Calls from away"):
         *  the requests that stay open after their RESP, and the EVENT that
         *  ends each (an ERR or the connection's end does too). */
        internal val CALL_LAST_EVENTS = mapOf(
            "call.listen" to setOf("listen_ended"),
            "call.media" to setOf("ended"),
        )

        /** Each side rekeys its sending direction after this many frames or
         *  this long, whichever comes first (the house: pq.py REKEY_FRAMES,
         *  REKEY_SECONDS). */
        const val REKEY_FRAMES = 65_536
        const val REKEY_MS = 600_000L

        /** A hybrid connection this old is closed (pq.py MAX_CONNECTION_SECONDS). */
        const val MAX_AGE_MS = 24 * 3600 * 1000L

        /** Handshake deadline: Tor's first connection to an onion can be slow. */
        const val HANDSHAKE_TIMEOUT_MS = 90_000L

        /** How long [close]'s BYE may take before the stream just closes. */
        const val BYE_WAIT_MS = 2_000L

        /**
         * The preface, message 1 (PHONE_HELLO), message 2 (HOUSE_HELLO).
         * Throws [AwaySilence] when the house closes without a word, never
         * answers within [timeoutMs], or answers with a hello that doesn't
         * fit (proto other than 1); the stream is closed then.
         */
        suspend fun open(
            stream: AwayStream,
            staticPrivate: ByteArray,
            housePublic: ByteArray,
            version: String,
            timeoutMs: Long = HANDSHAKE_TIMEOUT_MS,
            clock: () -> Long = System::currentTimeMillis,
            pingEveryMs: Long = AwayWire.PING_EVERY_MS,
        ): AwayConnection = withContext(Dispatchers.IO) {
            val timer: Job = launch {
                delay(timeoutMs)
                runCatching { stream.close() }
            }
            try {
                val hs = NoiseIK(true, AwayWire.PROLOGUE, staticPrivate, housePublic)
                val msg1 = hs.writeMessage(AwayWire.phoneHello(version))
                stream.output.write(AwayWire.PREFACE + AwayWire.frame(msg1))
                stream.output.flush()
                val input = DataInputStream(stream.input)
                val size = input.readUnsignedShort()
                if (size == 0) throw AwaySilence("an empty frame")
                val msg2 = ByteArray(size).also { input.readFully(it) }
                val hello = AwayWire.parseHouseHello(hs.readMessage(msg2)) ?: throw AwaySilence("a house hello that doesn't fit")
                if (hello.first != AwayWire.PROTO) throw AwaySilence("a proto this phone doesn't speak")
                timer.cancel()
                AwayConnection(stream, hs.transport(), hello.second, clock, pingEveryMs).also { it.start() }
            } catch (e: Exception) {
                timer.cancel()
                runCatching { stream.close() }
                when (e) {
                    is AwaySilence -> throw e
                    is EOFException, is IOException, is NoiseException -> throw AwaySilence("the house closed without a word")
                    else -> throw e
                }
            }
        }

        /**
         * DAC2: the preface "DAC2", message 1 (PHONE_HELLO proto 2 || 0x01 ||
         * ek), message 2 (HOUSE_HELLO proto 2 || ct); the transport keys come
         * from the combiner. Failures, and never a fallback from here:
         *  - [Dac2Closed]: the stream closed before a complete message 2;
         *  - [AwayHandshakeFailed]: anything else (a message 2 that doesn't
         *    verify or fit, a timeout, the ML-KEM library).
         * The caller ([AwayDial]) decides what a [Dac2Closed] means.
         * The ML-KEM handle is freed on every path; the shared secret is
         * zeroed as soon as the keys are made.
         */
        suspend fun openHybrid(
            stream: AwayStream,
            staticPrivate: ByteArray,
            housePublic: ByteArray,
            version: String,
            timeoutMs: Long = HANDSHAKE_TIMEOUT_MS,
            clock: () -> Long = System::currentTimeMillis,
            pingEveryMs: Long = AwayWire.PING_EVERY_MS,
            kem: KemBackend = HybridKem.backend,
            monotonic: () -> Long = { System.nanoTime() / 1_000_000 },
            rekeyFrames: Int = REKEY_FRAMES,
            rekeyMs: Long = REKEY_MS,
            maxAgeMs: Long = MAX_AGE_MS,
        ): AwayConnection = withContext(Dispatchers.IO) {
            val timedOut = AtomicBoolean(false)
            val timer: Job = launch {
                delay(timeoutMs)
                timedOut.set(true)
                runCatching { stream.close() }
            }
            try {
                val (transport, maxPicture) = hybridHandshake(stream, staticPrivate, housePublic, version, kem, timedOut)
                timer.cancel()
                if (timedOut.get()) {
                    transport.wipe()
                    throw AwayHandshakeFailed("the handshake timed out")
                }
                AwayConnection(stream, transport, maxPicture, clock, pingEveryMs, monotonic, rekeyFrames, rekeyMs, maxAgeMs)
                    .also { it.start() }
            } catch (e: Exception) {
                timer.cancel()
                runCatching { stream.close() }
                throw e
            }
        }

        /** The handshake itself (the vector test runs it with fixed keys). */
        internal fun hybridHandshake(
            stream: AwayStream,
            staticPrivate: ByteArray,
            housePublic: ByteArray,
            version: String,
            kem: KemBackend,
            timedOut: AtomicBoolean = AtomicBoolean(false),
            ephemeral: ByteArray? = null,
            /** Tests only (the shared vectors use their own hello bytes). */
            helloFor: (ByteArray) -> ByteArray = { AwayWire.phoneHelloPq(version, it) },
            splitHello2: (ByteArray) -> Pair<Long, ByteArray>? = AwayWire::parseHouseHelloPq,
            msg2Size: Int = AwayWire.MSG2_PQ_SIZE,
        ): Pair<NoiseTransport, Long> {
            val ek = ByteArray(AwayWire.EK_SIZE)
            var handle = 0L
            val ss = ByteArray(HybridCombiner.SS_SIZE)
            try {
                handle = try {
                    kem.keygen(ek)
                } catch (e: KemException) {
                    throw AwayHandshakeFailed("no ML-KEM key pair")
                } catch (e: LinkageError) {
                    throw AwayHandshakeFailed("no ML-KEM library")
                }
                val hs = NoiseIK(true, AwayWire.PROLOGUE_PQ, staticPrivate, housePublic, ephemeral)
                val msg1 = hs.writeMessage(helloFor(ek))
                val msg2: ByteArray
                try {
                    stream.output.write(AwayWire.PREFACE_PQ + AwayWire.frame(msg1))
                    stream.output.flush()
                    val input = DataInputStream(stream.input)
                    val size = input.readUnsignedShort()
                    if (size != msg2Size) throw AwayHandshakeFailed("message 2 has the wrong size")
                    msg2 = ByteArray(size).also { input.readFully(it) }
                } catch (e: AwayHandshakeFailed) {
                    throw e
                } catch (e: IOException) {
                    // Our own timeout closes the stream too: never a close by the house.
                    if (timedOut.get()) throw AwayHandshakeFailed("the handshake timed out")
                    if (e is EOFException || (e is java.net.SocketException && e !is java.net.SocketTimeoutException)) {
                        throw Dac2Closed("the house closed before message 2")
                    }
                    throw AwayHandshakeFailed("the stream failed")
                }
                val payload = try {
                    hs.readMessage(msg2)
                } catch (e: NoiseException) {
                    throw AwayHandshakeFailed("message 2 doesn't verify")
                }
                val (maxPicture, ct) = splitHello2(payload) ?: throw AwayHandshakeFailed("a house hello that doesn't fit")
                try {
                    kem.decapsulate(handle, ct, ss)
                } catch (e: KemException) {
                    throw AwayHandshakeFailed("ML-KEM decapsulation failed")
                }
                return hs.hybridTransport(ss, ek, ct, AwayWire.LABEL) to maxPicture
            } catch (e: NoiseException) {
                throw AwayHandshakeFailed("the handshake failed")
            } finally {
                ss.fill(0)
                if (handle > 0) kem.free(handle)
            }
        }

        /** Whether a RESP is followed by events: a send's, or a stream's
         *  that found a reply running. */
        internal fun streams(resp: JsonObject): Boolean =
            "user_message" in resp || (resp["streaming"] as? JsonPrimitive)?.booleanOrNull == true

        private fun JsonObject.string(key: String): String? = (this[key] as? JsonPrimitive)?.contentOrNull
    }
}
