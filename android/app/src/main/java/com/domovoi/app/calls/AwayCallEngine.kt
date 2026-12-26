package com.domovoi.app.calls

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import java.util.UUID
import java.util.concurrent.atomic.AtomicBoolean

/** Where a call from away stands, for the call screen. */
sealed interface AwayCallState {
    data object Idle : AwayCallState

    /** Setting up ([line]: "Calling Kitchen…", "Connecting…"). */
    data class Connecting(val room: String, val line: String) : AwayCallState

    /** The direct link is up (the house said `connected`). [futureProof]:
     *  that event's `future_proof`, nothing else. [line]: what the room is
     *  doing while it isn't in the call yet ("Asking Kitchen…"), else null. */
    data class Live(val room: String, val futureProof: Boolean, val line: String?) : AwayCallState

    /** Over: [line] says why, the house's words as written where it gave some. */
    data class Ended(val line: String) : AwayCallState
}

/**
 * Calls from away (1.6.0, C2/C2b/C3): one call at a time, from its first
 * request to its end.
 *
 * - [call]: the app calls a room (`call.start`, from the open app only);
 *   [answer]: a person answered a ring that came over an away link (the
 *   ring-only link, or the chat's own `call.listen`) (`call.answer`).
 * - Then `call.media` with the phone's half of the direct link (a fresh key
 *   pair, token half and `pq_half` from [DirectMediaProvider.prepare], and the phone's globally routable candidates only,
 *   its "stun" one from the STUN list a `call.listen` answer gave ([listened])); with the
 *   house's half the link runs ([DirectAttempt.open], the call's psk and
 *   attempt id from [CallLinkKeys]); `call.result` says how it went.
 * - Once the link is up: the microphone in 20 ms frames, encoded and sent;
 *   what comes back through the jitter buffer, decoded (FEC, then Opus's
 *   concealment, on a loss) and played ([CallMediaSession]).
 * - It ends once: the person's Hang up (`call.hangup` and a BYE), the
 *   house's `ended`, an `ERR` (its `detail` shown as written), the link
 *   failing or going quiet. [CallLink]s are never closed here: [call] and
 *   [answer]'s `onDone` gives the link back to whoever holds it.
 *
 * [pump] false: the tests drive the 20 ms clock with [stepForTest].
 */
class AwayCallEngine(
    private val provider: () -> DirectMediaProvider?,
    private val audio: CallAudioIo,
    private val scope: CoroutineScope,
    private val now: () -> Long = { System.nanoTime() / 1_000_000 },
    private val ownCandidates: (Int) -> List<Candidate> = CallCandidates::own,
    /** STUN servers from this house's last `call.listen` or `call.media`
     *  answer that allowed outside lookups, or none ([rememberStun] keeps them). */
    private val stunServers: () -> List<Pair<String, Int>> = { emptyList() },
    private val rememberStun: (List<Pair<String, Int>>) -> Unit = {},
    private val newClientId: () -> String = { UUID.randomUUID().toString() },
    private val pump: Boolean = true,
    private val connectTimeoutMs: Long = CONNECT_TIMEOUT_MS,
    /** How long past [connectTimeoutMs] before the engine stops waiting for
     *  the native side to say. */
    private val backstopMs: Long = BACKSTOP_MS,
    private val hangupWaitMs: Long = HANGUP_WAIT_MS,
) {
    private val _state = MutableStateFlow<AwayCallState>(AwayCallState.Idle)
    val state: StateFlow<AwayCallState> = _state

    private val _muted = MutableStateFlow(false)
    val muted: StateFlow<Boolean> = _muted

    private val _speaker = MutableStateFlow(false)
    val speaker: StateFlow<Boolean> = _speaker

    /** The call that ended last had been up with the room (a screen says
     *  "Call ended" then, not that it didn't go through), and whether this
     *  phone had answered it. Set before [state] says it ended. */
    @Volatile var endedInCall = false
        private set
    @Volatile var endedAnswered = false
        private set

    /** One call's pieces. */
    private inner class Call(val link: CallLink, var room: String, val answered: Boolean, val onDone: () -> Unit) {
        val client = AwayCallClient { link }
        val ended = AtomicBoolean(false)
        @Volatile var callId: String? = null
        @Volatile var job: Job? = null
        @Volatile var attempt: DirectAttempt? = null
        @Volatile var direct: DirectLink? = null
        @Volatile var codec: CallCodec? = null
        @Volatile var session: CallMediaSession? = null
        @Volatile var linkUp = false
        @Volatile var houseConnected = false
        @Volatile var futureProof = false
        @Volatile var open = false
        @Volatile var waitLine: String? = null
        @Volatile var connectWatch: Job? = null
        @Volatile var pumpJob: Job? = null
        var lastHousekeeping = 0L
        var lastReport = 0L
    }

    @Volatile private var current: Call? = null

    /**
     * A `call.listen` answer came ([answer]). Its STUN list is the house's
     * choice now, kept for the next call's own lookup (through that call's
     * socket, in [DirectMediaProvider.prepare]), so even a house's first
     * call carries this phone's "stun" candidate without waiting for
     * call.media's answer: `"outside_lookups": true` with a list keeps it,
     * false forgets any kept list; a house that said nothing (or true with
     * no list) leaves what an earlier call.media answer kept. Nothing is
     * asked of any outside server here.
     */
    fun listened(answer: ListenAnswer) {
        val servers = answer.stunServers ?: return
        runCatching { rememberStun(servers) }
    }

    /** A call is being set up or is live. */
    val busy: Boolean get() = current != null

    /** The call's id while there is one (a ring for it isn't a new call). */
    val callId: String? get() = current?.callId

    /**
     * Call [roomId] ([room]: its name) over [link]. False when a call is
     * already on. [onDone] once it is over and the house was told.
     */
    fun call(link: CallLink, roomId: String, room: String, onDone: () -> Unit = {}): Boolean =
        begin(Call(link, room, answered = false, onDone), AwayCallText.calling(room)) { c ->
            when (val r = c.client.single(AwayCallWire.start(roomId, newClientId()))) {
                is CallReply.Ok -> r.body.str("call_id") ?: run {
                    finish(c, AwayCallText.COULDNT_CONNECT, tellHouse = false)
                    null
                }
                is CallReply.Refused -> null.also { finish(c, r.line, tellHouse = false) }
                is CallReply.Dropped -> null.also { finish(c, AwayCallText.REASONS.getValue("link_lost"), tellHouse = false) }
            }
        }

    /** A person answered [ring], which came over [link]. False when a call
     *  is already on. */
    fun answer(link: CallLink, ring: Ring, onDone: () -> Unit = {}): Boolean =
        begin(Call(link, ring.from.label, answered = true, onDone), AwayCallText.CONNECTING) { c ->
            c.callId = ring.callId
            when (val r = c.client.answer(ring.callId)) {
                is CallReply.Ok -> ring.callId
                is CallReply.Refused -> null.also { finish(c, r.line, tellHouse = false) }
                is CallReply.Dropped -> null.also { finish(c, AwayCallText.REASONS.getValue("link_lost"), tellHouse = false) }
            }
        }

    private fun begin(c: Call, line: String, id: suspend (Call) -> String?): Boolean {
        synchronized(this) {
            if (current != null) return false
            current = c
        }
        _muted.value = false
        _speaker.value = false
        _state.value = AwayCallState.Connecting(c.room, line)
        c.job = scope.launch {
            try {
                val callId = id(c) ?: return@launch
                c.callId = callId
                if (c.ended.get()) {
                    // Hung up while it started: the house hears it now.
                    tellHouse(c, null)
                    return@launch
                }
                media(c, callId)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                finish(c, AwayCallText.COULDNT_CONNECT, tellHouse = true)
            }
        }
        return true
    }

    private suspend fun media(c: Call, callId: String) {
        val p = provider() ?: return finish(c, AwayCallText.REASONS.getValue("helper_down"), tellHouse = true)
        val attempt = try {
            withContext(Dispatchers.IO) { p.prepare(stunServers()) }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            return finish(c, AwayCallText.COULDNT_CONNECT, tellHouse = true, result = AwayCallWire.failed(callId, "failed"))
        }
        c.attempt = attempt
        if (c.ended.get()) {
            runCatching { attempt.close() }
            return
        }
        _state.value = AwayCallState.Connecting(c.room, AwayCallText.CONNECTING)
        val pq = attempt.pqHalf
        val candidates = CallCandidates.usable(attempt.candidates + ownCandidates(attempt.localPort))
        val request = AwayCallWire.media(callId, attempt.pub, attempt.tokenHalf, pq, candidates)
        var badAnswer = false
        val end = c.client.media(
            request,
            onAnswer = { ans -> openLink(c, callId, attempt, ans, pq).also { if (!it) badAnswer = true } },
            onEvent = { ev -> houseSaid(c, ev) },
        )
        when (end) {
            is StreamEnd.Ended ->
                if (badAnswer) {
                    finish(c, AwayCallText.COULDNT_CONNECT, tellHouse = true, result = AwayCallWire.failed(callId, "failed"))
                } else {
                    finish(c, houseEnded(c, end.reason), tellHouse = false)
                }
            // The house's own words, as written.
            is StreamEnd.Refused -> finish(c, end.line, tellHouse = true)
            is StreamEnd.Dropped -> finish(c, AwayCallText.REASONS.getValue("link_lost"), tellHouse = true)
        }
    }

    /** The house's half came: run the link. False: it doesn't fit. */
    private fun openLink(c: Call, callId: String, attempt: DirectAttempt, ans: MediaAnswer?, pq: ByteArray): Boolean {
        if (ans == null || c.ended.get()) return false
        // For the next call's "stun" candidate: only what this house allows.
        runCatching { rememberStun(if (ans.outsideLookups) ans.stun else emptyList()) }
        val psk = CallLinkKeys.psk(callId, pq, ans.pqHalf) ?: return false
        val attemptId = CallLinkKeys.attemptId(callId) ?: return false
        val params = DirectLinkParams(
            attemptId = attemptId, psk = psk, housePub = ans.pub, houseTokenHalf = ans.tokenHalf,
            houseCandidates = ans.candidates, stun = ans.stun, outsideLookups = ans.outsideLookups,
            step = ans.step, goDelayMs = ans.goDelayMs, timeoutMs = connectTimeoutMs,
        )
        c.direct = try {
            attempt.open(params, linkEvents(c, callId))
        } catch (e: Exception) {
            return false
        }
        // The native side gives up itself at timeoutMs; this is the backstop.
        c.connectWatch = scope.launch {
            delay(ans.goDelayMs + connectTimeoutMs + backstopMs)
            if (!c.linkUp) linkFailed(c, callId, "timeout")
        }
        return true
    }

    private fun linkEvents(c: Call, callId: String) = object : DirectLinkEvents {
        override fun connected(step: String) {
            if (c.ended.get() || c.linkUp) return
            c.linkUp = true
            c.connectWatch?.cancel()
            val s = step.takeIf { it in AwayCallWire.RESULT_STEPS } ?: "dial"
            scope.launch { runCatching { c.client.single(AwayCallWire.connected(callId, s)) } }
            startAudio(c)
        }

        override fun failed(reason: String) {
            if (!c.linkUp) linkFailed(c, callId, reason)
        }

        override fun message(data: ByteArray) {
            c.session?.receive(data)
        }

        override fun closed() {
            val s = c.session
            when {
                s != null -> s.end("link_lost", tellFar = false)
                !c.linkUp -> linkFailed(c, callId, "link_lost")
                else -> finish(c, AwayCallText.ended("link_lost"), tellHouse = true)
            }
        }
    }

    private fun linkFailed(c: Call, callId: String, reason: String) {
        val r = reason.takeIf { it in AwayCallWire.RESULT_REASONS } ?: "failed"
        finish(c, AwayCallText.linkFailed(r), tellHouse = true, result = AwayCallWire.failed(callId, r))
    }

    private fun startAudio(c: Call) {
        val p = provider() ?: return finish(c, AwayCallText.REASONS.getValue("helper_down"), tellHouse = true)
        val codec = try {
            p.codec()
        } catch (e: Exception) {
            return finish(c, AwayCallText.COULDNT_CONNECT, tellHouse = true)
        }
        c.codec = codec
        val session = CallMediaSession(
            send = { bytes -> c.direct?.send(bytes) == true },
            codec = codec,
            // "ended": the far end's BYE (the house's `ended` follows);
            // link_lost, damaged: the house hears it from the phone too.
            onEnd = { reason -> finish(c, AwayCallText.ended(reason), tellHouse = reason != "ended") },
            now = now,
        )
        c.session = session
        if (c.ended.get()) return
        audio.start { pcm -> if (_muted.value) session.skipFrame() else session.pushPcm(pcm) }?.let { line ->
            return finish(c, line, tellHouse = true)
        }
        // Ended while the microphone opened: finish may have missed it.
        if (c.ended.get()) return audio.stop()
        audio.setSpeaker(_speaker.value)
        val t = now()
        c.lastHousekeeping = t
        c.lastReport = t
        if (pump) c.pumpJob = scope.launch { pumpLoop(c) }
    }

    /** The 20 ms play-out clock, on deadlines (no drift). */
    private suspend fun pumpLoop(c: Call) {
        var next = now()
        while (scope.isActive && !c.ended.get()) {
            next += CallPacket.FRAME_MS
            val wait = next - now()
            if (wait > 0) delay(wait) else if (wait < -LATE_RESET_MS) next = now()
            step(c)
        }
    }

    private fun step(c: Call) {
        val s = c.session ?: return
        if (c.ended.get()) return
        s.tick()?.let(audio::play)
        val t = now()
        if (t - c.lastHousekeeping >= HOUSEKEEPING_MS) {
            c.lastHousekeeping = t
            s.housekeeping()
        }
        if (t - c.lastReport >= CallPacket.REPORT_MS) {
            c.lastReport = t
            s.sendReport()
        }
    }

    /** One 20 ms tick of the current call (the tests' clock). */
    internal fun stepForTest() {
        current?.let(::step)
    }

    /** The current call's audio, for the tests' numbers. */
    internal val sessionForTest: CallMediaSession? get() = current?.session

    private fun houseSaid(c: Call, ev: AwayCallEvent) {
        if (c.ended.get()) return
        when (ev) {
            is AwayCallEvent.Connected -> {
                c.houseConnected = true
                c.futureProof = ev.futureProof
                // A room's call this phone answered: the room is the caller,
                // already in it.
                if (c.answered) c.open = true
                if (!c.open && c.waitLine == null) c.waitLine = AwayCallText.waitingFor(c.room)
            }
            is AwayCallEvent.RoomRinging -> {
                if (ev.label.isNotBlank()) c.room = ev.label
                c.waitLine = AwayCallText.asking(c.room)
            }
            is AwayCallEvent.Open -> {
                if (ev.label.isNotBlank()) c.room = ev.label
                c.open = true
                c.waitLine = null
            }
            is AwayCallEvent.Ended -> return finish(c, houseEnded(c, ev.reason), tellHouse = false)
            else -> return
        }
        _state.value = if (c.houseConnected) {
            AwayCallState.Live(c.room, c.futureProof, if (c.open) null else c.waitLine)
        } else {
            AwayCallState.Connecting(c.room, c.waitLine ?: AwayCallText.CONNECTING)
        }
    }

    /** The line for the house ending [c]. With no reason given before the
     *  room was in the call, it never connected: not "Call ended". */
    private fun houseEnded(c: Call, reason: String?): String =
        if ((reason == null || reason == "ended") && !(c.linkUp && c.open)) {
            AwayCallText.COULDNT_CONNECT
        } else {
            AwayCallText.ended(reason ?: "ended")
        }

    /** The person's Hang up. */
    fun hangUp() {
        current?.let { finish(it, AwayCallText.CALL_ENDED, tellHouse = true) }
    }

    fun setMuted(on: Boolean) {
        _muted.value = on
    }

    fun setSpeaker(on: Boolean) {
        _speaker.value = on
        if (current?.session != null) audio.setSpeaker(on)
    }

    /** The ended call's screen was closed. */
    fun reset() {
        if (current == null && _state.value is AwayCallState.Ended) _state.value = AwayCallState.Idle
    }

    /**
     * The call is over (once): everything here stops at once, the screen
     * says [line], and then the house is told ([result] first, then
     * `call.hangup`) unless it ended the call itself.
     */
    private fun finish(c: Call, line: String, tellHouse: Boolean, result: JsonObject? = null) {
        if (!c.ended.compareAndSet(false, true)) return
        c.connectWatch?.cancel()
        c.pumpJob?.cancel()
        // A BYE on the link when the phone ends it.
        runCatching { c.session?.end("ended", tellFar = tellHouse) }
        if (c.session != null) audio.stop()
        runCatching { c.direct?.close() }
        runCatching { c.attempt?.close() }
        runCatching { c.codec?.close() }
        synchronized(this) { if (current === c) current = null }
        endedInCall = c.linkUp && c.open
        endedAnswered = c.answered
        _state.value = AwayCallState.Ended(line)
        _muted.value = false
        _speaker.value = false
        scope.launch(NonCancellable) {
            if (tellHouse) tellHouse(c, result)
            c.job?.cancel()
            runCatching { c.onDone() }
        }
    }

    private suspend fun tellHouse(c: Call, result: JsonObject?) {
        val id = c.callId ?: return
        withTimeoutOrNull(hangupWaitMs) {
            runCatching {
                result?.let { c.client.single(it) }
                c.client.single(AwayCallWire.hangup(id))
            }
        }
    }

    companion object {
        /** The link's step can take up to its 10 s window plus the stream;
         *  the house gives an answered call 45 s. */
        const val CONNECT_TIMEOUT_MS = 30_000L
        const val BACKSTOP_MS = 2_000L
        const val HANGUP_WAIT_MS = 5_000L
        const val HOUSEKEEPING_MS = 500L
        /** Fallen this far behind (the phone was busy): start the clock again, no burst. */
        const val LATE_RESET_MS = 200L
    }
}

private fun JsonObject.str(key: String): String? = (this[key] as? JsonPrimitive)?.takeIf { it.isString }?.contentOrNull
