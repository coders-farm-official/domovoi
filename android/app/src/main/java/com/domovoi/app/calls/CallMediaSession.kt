package com.domovoi.app.calls

/**
 * One live call's audio on a connected direct link: the phone's side of the
 * helper's `CallSession` (domovoi/fh_direct/src/call.js), rule for rule, so
 * both ends treat the link the same way:
 *
 * - each microphone frame (20 ms, 320 samples) is encoded and sent as one
 *   [CallPacket] (audio); the audio clock moves with every frame of time,
 *   sent or not (mute, an encoder refusal), so the far end sees the gap
 *   where it belongs; DTX's 1- or 2-byte silence packets go as they are;
 * - what comes back is checked ([CallPacket.parse]; 50 bad messages end the
 *   call, `damaged`), de-duplicated ([CallSeqGuard]), rate-limited (at most
 *   120 a second looked at) and put in order by [CallJitterBuffer];
 * - one play-out [tick] every 20 ms: the frame due, decoded; a lost one
 *   recovered from the next packet's in-band FEC when that has come, else
 *   concealed by Opus, silence only when the codec can do neither;
 * - a keepalive when nothing went for a second, a report every 2 s, and no
 *   message for 10 s ends the call (`link_lost`); a BYE from the far end
 *   ends it (`ended`).
 *
 * Pure: no Android, no threads of its own. The engine calls [tick] every
 * 20 ms, [housekeeping] every 500 ms and [sendReport] every 2 s; the mic
 * thread calls [pushPcm], the link's thread [receive]. Thread-safe.
 * [onEnd] is called once, outside the lock.
 */
class CallMediaSession(
    private val send: (ByteArray) -> Boolean,
    private val codec: CallCodec,
    private val onEnd: (String) -> Unit,
    private val now: () -> Long,
    private val onReport: (CallReport) -> Unit = {},
) {
    class Counts {
        var bad = 0
        var decodeErrors = 0
        var overRate = 0
        var sent = 0
        var received = 0
        var fec = 0
        var concealed = 0
        var silent = 0
        var encoded = 0
        var skipped = 0
    }

    private val lock = Any()
    private var seq = 0L
    private var ts = 0L
    private val guard = CallSeqGuard()
    val jitter = CallJitterBuffer(now)
    val counts = Counts()
    private var lastHeard = now()
    private var lastSent = 0L
    private var windowStart = now()
    private var windowCount = 0

    @Volatile var ended = false
        private set

    /** The far end's last report. */
    @Volatile var farReport: CallReport? = null
        private set

    private fun sendLocked(kind: Int, ts: Long, body: ByteArray) {
        if (ended) return
        val packet = CallPacket(kind, seq, ts, body).encode()
        runCatching { send(packet) }
        seq = (seq + 1) and 0xFFFF_FFFFL
        lastSent = now()
        counts.sent++
    }

    /** One microphone frame (320 samples). False: nothing went (the encoder
     *  refused it, the wrong size, or the call is over). */
    fun pushPcm(pcm: ShortArray): Boolean = synchronized(lock) {
        if (ended || pcm.size != CallPacket.SAMPLES) return false
        val at = ts
        ts = (ts + CallPacket.SAMPLES) and 0xFFFF_FFFFL
        val packet = try {
            codec.encode(pcm)
        } catch (e: Exception) {
            null
        }
        if (packet == null || packet.isEmpty() || packet.size > CallPacket.BODY_MAX) return false
        counts.encoded++
        sendLocked(CallPacket.AUDIO, at, packet)
        true
    }

    /** A frame of time with nothing sent (muted): the clock still moves. */
    fun skipFrame() {
        synchronized(lock) {
            if (ended) return
            ts = (ts + CallPacket.SAMPLES) and 0xFFFF_FFFFL
            counts.skipped++
        }
    }

    /** One message from the link. */
    fun receive(raw: ByteArray) {
        var damaged = false
        var bye = false
        synchronized(lock) {
            if (ended) return
            val t = now()
            if (t - windowStart >= 1000) {
                windowStart = t
                windowCount = 0
            }
            windowCount++
            if (windowCount > CallPacket.PACKETS_PER_SEC_MAX) {
                counts.overRate++
                return
            }
            val msg = CallPacket.parse(raw)
            if (msg == null) {
                counts.bad++
                if (counts.bad >= CallPacket.BAD_MAX) damaged = true
            } else {
                if (!guard.accept(msg.seq)) return
                lastHeard = t
                counts.received++
                when (msg.kind) {
                    CallPacket.AUDIO -> jitter.push(msg.ts, msg.body)
                    CallPacket.REPORT -> CallReport.of(msg.body)?.let { r ->
                        farReport = r
                        runCatching { onReport(r) }
                    }
                    CallPacket.BYE -> bye = true
                }
            }
        }
        if (bye) end("ended", tellFar = false)
        if (damaged) end("damaged")
    }

    /** One 20 ms play-out tick: null while the buffer fills (or the far end
     *  is quiet), else the frame to play (silence only when nothing else). */
    fun tick(): ShortArray? = synchronized(lock) {
        if (ended) return null
        val popped = jitter.pop()
        val pcm: ShortArray? = when (popped) {
            CallJitterBuffer.Pop.Waiting -> return null
            is CallJitterBuffer.Pop.Packet -> attempt { codec.decode(popped.body) }
            CallJitterBuffer.Pop.Lost -> {
                var out: ShortArray? = null
                val next = jitter.peek()
                if (next != null) {
                    out = attempt { codec.decodeFec(next) }
                    if (out != null) counts.fec++
                }
                if (out == null) {
                    out = attempt { codec.conceal() }
                    if (out != null) counts.concealed++
                }
                out
            }
        }
        if (pcm == null) counts.silent++
        pcm ?: ShortArray(CallPacket.SAMPLES)
    }

    private inline fun attempt(fn: () -> ShortArray?): ShortArray? {
        val pcm = try {
            fn()
        } catch (e: Exception) {
            counts.decodeErrors++
            return null
        }
        if (pcm == null || pcm.size != CallPacket.SAMPLES) {
            counts.decodeErrors++
            return null
        }
        return pcm
    }

    /** Every 500 ms: the link's silence, and a keepalive when due. */
    fun housekeeping() {
        var lost = false
        synchronized(lock) {
            if (ended) return
            val t = now()
            if (t - lastHeard >= CallPacket.LINK_LOST_MS) {
                lost = true
            } else if (t - lastSent >= CallPacket.KEEPALIVE_MS) {
                sendLocked(CallPacket.KEEPALIVE, 0, ByteArray(0))
            }
        }
        if (lost) end("link_lost", tellFar = false)
    }

    fun stats(): CallReport = synchronized(lock) {
        val c = jitter.counts
        val due = c.received + c.lost
        CallReport(
            loss = if (due > 0) Math.round(100.0 * c.lost / due).toInt() else 0,
            late = if (c.received > 0) Math.round(100.0 * c.late / c.received).toInt() else 0,
            jitterMs = Math.round(jitter.jitterMs).toInt(),
            bufferMs = jitter.bufferedMs.toInt(),
        )
    }

    /** Every 2 s. */
    fun sendReport() {
        val r = stats()
        synchronized(lock) { if (!ended) sendLocked(CallPacket.REPORT, 0, r.encode()) }
    }

    /** End the call's audio (once): a BYE to the far end unless it went
     *  quiet or said goodbye itself. */
    fun end(reason: String, tellFar: Boolean = true) {
        synchronized(lock) {
            if (ended) return
            if (tellFar) sendLocked(CallPacket.BYE, 0, ByteArray(0))
            ended = true
        }
        onEnd(reason)
    }
}

/** The replay and duplicate guard: a seq newer than any seen, or one of
 *  the last [CallPacket.SEQ_WINDOW] not seen before (call.js `SeqGuard`). */
class CallSeqGuard {
    private var newest = -1L
    private val seen = HashSet<Long>()

    fun accept(seq: Long): Boolean {
        if (newest < 0 || seq > newest) {
            newest = seq
            seen.add(seq)
            seen.removeAll { it <= seq - CallPacket.SEQ_WINDOW }
            return true
        }
        if (seq <= newest - CallPacket.SEQ_WINDOW || seq in seen) return false
        seen.add(seq)
        return true
    }
}

/**
 * The jitter buffer (call.js `JitterBuffer`): audio packets by their place
 * on the audio clock (ts / 320: one per 20 ms frame), never by seq. Played
 * one per tick, in order. Its depth adapts between 40 and 200 ms (starting
 * at 80) to the arrival jitter (RFC 3550); when what it holds runs 60 ms
 * past that depth the oldest go. A packet after its turn is late and
 * dropped. A clock jump of more than 500 frames starts it again.
 */
class CallJitterBuffer(private val now: () -> Long) {
    sealed interface Pop {
        /** Filling to its depth, or nothing held: play nothing yet. */
        data object Waiting : Pop

        /** The frame due never came. */
        data object Lost : Pop

        class Packet(val body: ByteArray) : Pop
    }

    class Counts {
        var received = 0
        var lost = 0
        var late = 0
        var dropped = 0
    }

    private val packets = HashMap<Long, ByteArray>()
    private var next: Long? = null
    private var newest: Long? = null
    var targetMs = START_MS
        private set
    var jitterMs = 0.0
        private set
    private var lastArrival: Long? = null
    private var lastTs: Long? = null
    private var started = false
    val counts = Counts()

    fun push(ts: Long, body: ByteArray): Boolean {
        val t = now()
        val la = lastArrival
        val lt = lastTs
        if (la != null && lt != null) {
            val d = Math.abs((t - la) - ((ts - lt).toInt() / 16.0))
            jitterMs += (d - jitterMs) / 16
            targetMs = Math.round(jitterMs * 3 + MIN_MS).toInt().coerceIn(MIN_MS, MAX_MS)
        }
        lastArrival = t
        lastTs = ts
        val frame = (ts and 0xFFFF_FFFFL) / CallPacket.SAMPLES
        next?.let { n ->
            if (Math.abs(frame - n) > RESET_FRAMES) {
                packets.clear()
                next = null
                newest = null
                started = false
            }
        }
        next?.let { n ->
            if (frame < n) {
                counts.late++
                return false
            }
        }
        if (packets.containsKey(frame)) return false
        packets[frame] = body
        counts.received++
        if (next == null) next = frame
        if (newest == null || frame > newest!!) newest = frame
        while (packets.size > 1 && bufferedMs > targetMs + SLACK_MS) {
            if (packets.remove(next!!) != null) counts.dropped++
            next = next!! + 1
        }
        return true
    }

    /** The packet due next, if it has come (for the lost one's FEC). */
    fun peek(): ByteArray? = next?.let { packets[it] }

    val bufferedMs: Long
        get() {
            val n = next ?: return 0
            if (packets.isEmpty()) return 0
            return (newest!! - n + 1) * CallPacket.FRAME_MS
        }

    fun pop(): Pop {
        if (!started) {
            if (next == null || bufferedMs < targetMs) return Pop.Waiting
            started = true
        }
        val n = next ?: return Pop.Waiting
        if (packets.isEmpty()) {
            // Nothing held: the far end is quiet (DTX) or gone. Wait for it.
            started = false
            return Pop.Waiting
        }
        val body = packets.remove(n)
        next = n + 1
        if (body == null) {
            counts.lost++
            return Pop.Lost
        }
        return Pop.Packet(body)
    }

    companion object {
        const val MIN_MS = 40
        const val MAX_MS = 200
        const val START_MS = 80
        const val SLACK_MS = 60
        const val RESET_FRAMES = 500
    }
}
