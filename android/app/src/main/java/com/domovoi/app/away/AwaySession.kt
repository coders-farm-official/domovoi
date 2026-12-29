package com.domovoi.app.away

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.isActive
import kotlin.coroutines.coroutineContext
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/** The last time [server]'s house was heard from (wall-clock ms). */
data class HouseHeard(val server: String, val atMs: Long)

/** Where the away link stands, for the chat's header and its one line. */
sealed interface AwayLink {
    /** Nothing running. */
    data object Idle : AwayLink

    /** Tor starting, or the handshake on its way: "Connecting to your house…"
     *  ([starting]: the house said its away link is still coming up, so
     *  "Your house is getting ready…" instead). */
    data class Connecting(val starting: Boolean = false) : AwayLink {
        val line: String get() = if (starting) AwayText.STARTING else AwayText.CONNECTING
    }

    data object Connected : AwayLink

    /** It didn't work: [line] says so in plain words. */
    data class Failed(val line: String) : AwayLink
}

/**
 * Away chat's one connection to the house, for the chat screen
 * (AWAY-CHAT-WIRE §2). The screen [acquire]s it while it is open and the
 * phone is off the home network; the transport (Tor) starts with the first
 * request, and stops [graceMs] after the last [release] (the chat closed,
 * or the app left the screen), so it never runs in the background.
 *
 * [onSilence]: the house closed without a word, or said `revoked` /
 * `away_off`; the app re-checks `GET /api/away/status` the next time it is
 * home (§8 item 8), and keeps the line meanwhile.
 */
class AwaySession(
    private val transport: AwayTransport,
    /** The enrolment kept for the given server (see [currentServer]). */
    private val enrolment: (server: String) -> AwayEnrolment?,
    private val version: String,
    private val scope: CoroutineScope,
    /** The house said nothing, or `revoked` / `away_off`: for the server the
     *  dial was for, never the one that is active by the time it ends. */
    private val onSilence: (server: String, byeCode: String?) -> Unit = { _, _ -> },
    /** A connection worked: the house's away link is up (its enrolment's
     *  state is `ready` from now on). */
    private val onReady: (server: String) -> Unit = {},
    /** The house answered: a connection kept, or a reply/answer on it ([noteHouseAnswered]). */
    private val onAnswered: (server: String) -> Unit = {},
    private val graceMs: Long = STOP_AFTER_MS,
    /** Opens a connection to the house: (a way to open streams, the
     *  enrolment, whether the house is pinned to DAC2). Null: [AwayDial]. */
    private val opener: (suspend (suspend () -> AwayStream, AwayEnrolment, Boolean) -> AwayConnection)? = null,
    /** Whether this house is pinned to DAC2 (a verified v2 document or an
     *  earlier DAC2 handshake): DAC2 only, never DAC1. */
    private val pinned: (server: String) -> Boolean = { false },
    /** A DAC2 connection completed with a house not pinned yet: pin it. */
    private val onHybrid: suspend (server: String) -> Unit = {},
    /** How a connection went: true DAC2, false DAC1 (for the Settings line). */
    private val onConnected: (server: String, hybrid: Boolean) -> Unit = { _, _ -> },
    /** The server that is active now. Read ONCE per dial, at its start, with
     *  the enrolment; everything the dial writes afterwards (pin, state,
     *  notes) goes to that server, whatever is active when a Tor handshake
     *  of up to 90 s ends. */
    private val currentServer: () -> String = { "" },
    /** Wall-clock ms; the tests move it. */
    private val clock: () -> Long = System::currentTimeMillis,
    /** How long the light check's request may take before the link is taken
     *  for dead: nothing else bounds a request on an open connection. */
    private val requestMs: Long = REQUEST_MS,
    /** The failure line the app kept for [server] (its saved note: "turned
     *  off", "not set up", ...), which the chat list shows while this session
     *  is idle. A dial treats it as the line shown. */
    private val savedLine: (server: String) -> String? = { null },
) {
    private val _hybrid = MutableStateFlow(false)

    /** Whether the chat's connection now is DAC2 (hybrid keys). For the
     *  tests; the chat shows no mark for it (Settings' line comes from
     *  [onConnected]). False whenever there is no open connection. */
    val hybrid: StateFlow<Boolean> = _hybrid

    private val _link = MutableStateFlow<AwayLink>(AwayLink.Idle)
    val link: StateFlow<AwayLink> = _link

    private val _houseSaidGoodbye = MutableStateFlow(false)

    /** The house closed with `shutting_down` (it is restarting or being shut
     *  down) and nothing has connected since. Only what to say: nothing here
     *  dials or waits differently. */
    val houseSaidGoodbye: StateFlow<Boolean> = _houseSaidGoodbye

    private val _heard = MutableStateFlow<HouseHeard?>(null)

    /** The newest proof a house was there: a handshake or any frame from it,
     *  on any of this session's connections. Null after a failed try, a
     *  closed connection or a stop. */
    val heard: StateFlow<HouseHeard?> = _heard

    /** At most one change a second (a streamed reply is many frames). */
    private fun heardFrom(server: String) {
        val now = clock()
        val last = _heard.value
        if (last == null || last.server != server || now - last.atMs !in 0 until 1_000) {
            _heard.value = HouseHeard(server, now)
        }
    }

    private fun lostProof() {
        _heard.value = null
    }

    private val lock = Mutex()
    @Volatile private var current: AwayConnection? = null
    private var users = 0

    /** [onSilence] was called for the current stretch of unreachable tries:
     *  not again until a connection works or [endUnreachableStretch] (a
     *  message waiting through the retry window must not ask for a status
     *  check at home on every try). */
    private var silenceReported = false

    /** The first unreachable try of a stretch asks for the check; later ones don't. */
    private fun reportSilenceOnce(server: String) {
        val first = synchronized(this) { !silenceReported.also { silenceReported = true } }
        if (first) onSilence(server, null)
    }

    /** The stretch of waiting is over (the window ended, or nothing waits any
     *  more): the next unreachable try counts as a first one again. */
    fun endUnreachableStretch() = synchronized(this) { silenceReported = false }
    private var stopJob: Job? = null

    /** Stops so far, the grace period's included: what is timed about one
     *  run of the away link starts over after one. */
    @Volatile var runs = 0
        private set

    /** A transport stop on its way (off the main thread): the next
     *  connection waits for it, so an old stop never ends a new Tor. */
    @Volatile private var stopping: Job? = null

    /** Hard stops so far ([stopNow]: a server switch, an unpair, the
     *  household lock), under this object's monitor with [current]. A
     *  connection that one overtook is never kept: it may be to the house
     *  the person just left. */
    private var hardStops = 0L

    /** Dials started so far: the newest one is the only one whose end counts. */
    private val dialGen = java.util.concurrent.atomic.AtomicLong()

    val client = AwayClient(heardAiOff = { noteAiOff(it.off, it.notice) }) { connection() }

    private val _aiOff = MutableStateFlow(false)
    private val _aiOffNotice = MutableStateFlow<String?>(null)

    /** The house said its AI is off: a `chat.list` / `chat.history` answer's
     *  `ai_off` (core-0107; an older house doesn't send it), an `ai_off`
     *  refusal, or a reply marked as the first with AI off. Away chat shows
     *  the notice and no attach. The newest word wins (an answer with
     *  `ai_off: false` takes it down); it starts over when the link stops. */
    val aiOff: StateFlow<Boolean> = _aiOff

    /** The house's own sentence for the notice (`ai_off_notice`), or null:
     *  [AwayText.AI_OFF] ([awayAiOffNotice]). */
    val aiOffNotice: StateFlow<String?> = _aiOffNotice

    /** [notice]: the house's sentence, when it sent one (a refusal or a
     *  marked reply keeps the one heard before). */
    fun noteAiOff(off: Boolean, notice: String? = null) {
        _aiOff.value = off
        if (!off) _aiOffNotice.value = null else if (notice != null) _aiOffNotice.value = notice
    }

    private val _readyAt = MutableStateFlow<Long?>(null)

    /** When the house expects its away link to be up (wall-clock ms): the
     *  last home-network answer's `seconds_left` (core-0107) from when it
     *  came. Null: it didn't say (ready, or an older house). In memory only;
     *  the "getting ready" lines count down to it ([AwayText.startingLine]). */
    val readyAt: StateFlow<Long?> = _readyAt

    /** A status or enrolment answer's `seconds_left` ([secondsLeft] null:
     *  none, which clears the countdown). */
    fun noteSecondsLeft(secondsLeft: Long?, nowMs: Long = System.currentTimeMillis()) {
        _readyAt.value = secondsLeft?.let { nowMs + it.coerceAtLeast(0) * 1000 }
    }

    /** An at-home answer's state (`GET /api/away/status` or the enrolment's
     *  own): a house still coming up starts the "getting ready" window from
     *  now; anything else ends it, and the stale "isn't answering" line with
     *  it (the house has just answered). */
    fun noteHouseState(state: String?, nowMs: Long = clock()) {
        // A house still coming up has its time kept with the enrolment
        // ([AwayEnrolment.stateAt]); anything else ends the stale failure.
        if (!AwayText.starting(state)) clearStaleFailure()
    }

    /** The house [server] answered (a reply, an answer, or picking one up):
     *  the notes of an earlier off, not-answering or getting-ready state are
     *  stale. [server] is the house whose connection carried the request
     *  ([AwayConnection.house], via [AwayCarrier]), never the house read when
     *  the answer lands or when the request started: a switch meanwhile must
     *  not have the other house marked ready. The enrolment's note
     *  and state are written for [server] only; the link's own line and
     *  countdown belong to the house that is active, so they change only if
     *  it is still [server]. */
    fun noteHouseAnswered(server: String) {
        if (server.isBlank() || enrolment(server) == null) return
        runCatching { onAnswered(server) }
        if (currentServer() == server) {
            _houseSaidGoodbye.value = false
            _readyAt.value = null
            clearStaleFailure()
            clearConnecting()
        }
    }

    /** "Connecting to your house…" over an answer the house has just given
     *  is stale, though another dial may still be on its way (the answer came
     *  on an earlier connection). That dial says how it went when it ends. */
    private fun clearConnecting() {
        synchronized(this) {
            if (_link.value is AwayLink.Connecting) {
                _link.value = if (current?.isOpen == true) AwayLink.Connected else AwayLink.Idle
            }
        }
    }

    /** A failure line from an earlier try, with nothing connecting now: gone. */
    fun clearStaleFailure() {
        synchronized(this) {
            if (_link.value is AwayLink.Failed && current == null) _link.value = AwayLink.Idle
        }
    }

    /** The house that is active now (the key an automatic check's spacing is kept under). */
    fun activeHouse(): String = currentServer()

    /**
     * One light, read-only check (the chat list's first page) over the away
     * link, for the foreground re-check ([AwayRecheck]). The connection hands
     * out its own house ([AwayCarrier]), and that is the house noted as
     * answering, never the one active when the answer lands. A line clears
     * only when the house answers over this link (a kept connection, or the
     * answer); a failed check never clears or softens one ([awayKeepWorse]).
     * True when the house answered with the list.
     */
    suspend fun lightCheck(): Boolean {
        val before = _link.value
        val via = AwayCarrier()
        return try {
            val conn = connection()
            val asked = conn.mark()
            val busy = conn.openRequests > 0
            // On its own job: a write stuck on a dead link can't be cancelled,
            // only closed under.
            val asking = CoroutineScope(SupervisorJob() + Dispatchers.IO).async { client.list(archived = false, via = via) }
            val answered = try {
                withTimeoutOrNull(requestMs) { asking.await() }
            } finally {
                asking.cancel()
            }
            if (answered == null) {
                if (!stillHeard(conn, asked, busy)) dropDead(conn)
                return false
            }
            via.house?.let(::noteHouseAnswered)
            true
        } catch (e: kotlinx.coroutines.CancellationException) {
            throw e
        } catch (e: AwayRefused) {
            // A refusal is still the house answering, except that it is off.
            if (e.code != "away_off" && e.code != "internet_off") via.house?.let(::noteHouseAnswered)
            // The house said chat from away is off, as a refusal: the same as its BYE (recheck, note,
            // saved copy gone; never the outbox).
            if (e.code == "away_off") (via.house ?: currentServer()).let { server -> if (held(server)) onSilence(server, "away_off") }
            keepWorseFailure(before)
            false
        } catch (e: Exception) {
            keepWorseFailure(before)
            false
        }
    }

    /** Whether a link whose check ran out of time may well be alive: it was
     *  heard from since it was asked, or it was [busy] with another request
     *  (a picture going up can hold the check back) and was heard not long
     *  ago. Its own frames only: another link's say nothing of this one. */
    private fun stillHeard(conn: AwayConnection, asked: Long, busy: Boolean): Boolean =
        conn.heardSince(asked) || (busy && conn.silentMs < BUSY_QUIET_MS)

    /** A connection that stopped answering: gone, and said so. */
    private fun dropDead(conn: AwayConnection) {
        synchronized(this) { if (current === conn) current = null }
        scope.launch(Dispatchers.IO) { runCatching { conn.close() } }
        setFailed(AwayText.UNREACHABLE)
    }

    private fun keepWorseFailure(before: AwayLink) {
        synchronized(this) {
            if (current != null) return
            val now = _link.value
            val keep = awayKeepWorse(before, now)
            if (keep != now) _link.value = keep
        }
    }

    /** Whether a house that last said it was coming up could still be
     *  publishing: [WINDOW_MS] from the time kept with the enrolment
     *  ([AwayEnrolment.stateAt], so it survives a restart of the app; a time
     *  ahead of the clock counts as now), and never before the house's own
     *  countdown ([readyAt]) has run out. No time kept (an older build's
     *  state): expired. */
    private var futureSeen: Pair<Long, Long>? = null

    private fun startingWindowOpen(e: AwayEnrolment): Boolean {
        val now = clock()
        val at = e.stateAt?.let { kept ->
            if (kept <= now) kept
            else synchronized(this) {
                // Ahead of the clock: counts as the moment it was first seen, once.
                if (futureSeen?.first != kept) futureSeen = kept to now
                futureSeen!!.second
            }
        }
        return (at != null && now < at + WINDOW_MS) || (_readyAt.value?.let { now < it } ?: false)
    }

    init {
        AwayLinks.register(this)
    }

    /** Pictures this phone sent away, by the user message's id, in memory
     *  only: the house's copies aren't downloadable away (v1), so these are
     *  the ones the chat can still show. */
    private val held = java.util.concurrent.ConcurrentHashMap<Long, ByteArray>()

    fun holdPicture(messageId: Long, jpeg: ByteArray) {
        if (held.size >= HELD_PICTURES) held.clear()
        held[messageId] = jpeg
    }

    fun heldPicture(messageId: Long): ByteArray? = held[messageId]

    /** The household side ended (a switch, an unpair, room mode). */
    fun forgetHeld() = held.clear()

    /** The screen is using away chat: the transport may run. */
    @Synchronized
    fun acquire() {
        users++
        stopJob?.cancel()
        stopJob = null
    }

    /** The screen let go: everything stops [graceMs] later unless it is
     *  acquired again by then. */
    @Synchronized
    fun release() {
        users = (users - 1).coerceAtLeast(0)
        if (users == 0) {
            stopJob?.cancel()
            stopJob = scope.launch {
                delay(graceMs)
                stopNow(unlessInUse = true)
            }
        }
    }

    val inUse: Boolean @Synchronized get() = users > 0

    /** Close the connection and stop the transport (a server switch, an
     *  unpair, room mode, or shortly after the chat closed). Returns at once:
     *  the closing and Tor's stop (which can take seconds) run on
     *  Dispatchers.IO, and the next [connection] waits for them. */
    fun stopNow(): Job = stopNow(unlessInUse = false)

    /**
     * [unlessInUse]: the grace period's stop. It runs after any earlier stop
     * and asks then (before it cuts a Tor start short: ArtiTransport); if
     * the chat came back meanwhile, Tor is wanted again, so it stays (B3:
     * an old stop must never end the Tor a new visit is using).
     */
    private fun stopNow(unlessInUse: Boolean): Job {
        val conn: AwayConnection?
        synchronized(this) {
            runs++
            if (!unlessInUse) hardStops++
            stopJob?.cancel()
            stopJob = null
            conn = current
            current = null
        }
        _link.value = AwayLink.Idle
        lostProof()
        _houseSaidGoodbye.value = false
        _hybrid.value = false
        _aiOff.value = false
        _aiOffNotice.value = null
        return queueStop(conn, unlessInUse)
    }

    /**
     * The stop itself, after any earlier one. The transport stops first (R7-
     * TOR-5): Tor going takes the stream with it, so the BYE after it never
     * waits on a write stuck behind a slow onion. [AwayConnection.close]
     * doesn't wait for one either.
     */
    @Synchronized
    private fun queueStop(conn: AwayConnection?, unlessInUse: Boolean): Job {
        val previous = stopping
        val job = scope.launch(Dispatchers.IO + NonCancellable) {
            previous?.join()
            runCatching { if (unlessInUse) transport.stopIf { !inUse } else transport.stop() }
            // A chat that came back keeps its Tor (stopIf), never this
            // connection: nobody holds it any more.
            runCatching { conn?.close() }
        }
        stopping = job
        return job
    }

    /**
     * A connection of its own, never the chat's (calls' ring-only link,
     * 1.6.0 C2b: its first request must be the ring-only `call.listen`).
     * The caller holds [acquire] while it lives, so Tor keeps running, and
     * closes it itself; a hard stop ends it with Tor. Throws [AwayDropped]
     * when the house can't be reached.
     */
    suspend fun openSeparate(): AwayConnection {
        if (!inUse) throw AwayDropped(null)
        val server = currentServer()
        val e = enrolment(server) ?: throw AwayDropped("revoked")
        val since = synchronized(this) { hardStops }
        stopping?.join()
        return try {
            dial(e, server) { inUse && synchronized(this) { hardStops == since } }
        } catch (x: kotlinx.coroutines.CancellationException) {
            throw x
        } catch (x: Throwable) {
            lostProof()
            throw AwayDropped(null)
        }
    }

    /** The open connection, or a new one (Tor first, if it isn't running).
     *  Throws [AwayDropped] (with the line set) when the house can't be
     *  reached or refuses this phone. */
    suspend fun connection(): AwayConnection = lock.withLock {
        current?.takeIf { it.isOpen }?.let { return it }
        if (!inUse) throw AwayDropped(null)
        // Before the enrolment is read: a hard stop after this point may
        // have ended (or never seen) what this connection is about to start.
        val since = synchronized(this) { hardStops }
        fun overtaken() = synchronized(this) { hardStops != since }
        val server = currentServer()
        val e = enrolment(server) ?: run {
            _link.value = AwayLink.Failed(AwayText.NOT_SET_UP)
            throw AwayDropped("revoked")
        }
        val stateStarting = AwayText.starting(e.state)
        // "Getting ready" only while a house that said it was coming up
        // could still be publishing; after that it is just not answering.
        val starting = stateStarting && startingWindowOpen(e)
        // A failure line that is shown stays through the try (outbox retries,
        // wake-ups, the re-check's read, a stream catch-up): "Connecting…" over
        // it and back is a flicker, and it would soften "turned off". It goes
        // when the house answers (Connected) or is replaced by the worse line.
        // A session that was reset (the chat was closed for a while) holds no
        // line, but the app still shows the saved note ("turned off", ...): that
        // note is the line shown, so it is taken up here and treated alike.
        synchronized(this) {
            if (_link.value !is AwayLink.Failed) {
                val saved = runCatching { savedLine(server) }.getOrNull()?.takeIf { it.isNotBlank() }
                _link.value = if (saved != null) AwayLink.Failed(saved) else AwayLink.Connecting(starting)
            }
        }
        stopping?.join()
        // R7-TOR-4: the chat may have closed while an earlier stop ran, and
        // its own grace stop, queued behind that one, found nothing to stop;
        // or a hard stop (queued behind the same one) already ran. Starting
        // Tor now would leave it running with nobody to stop it, or for the
        // enrolment the person just left.
        if (!inUse || overtaken()) {
            if (_link.value is AwayLink.Connecting) _link.value = AwayLink.Idle
            throw AwayDropped(null)
        }
        val conn = try {
            try {
                dial(e, server) { inUse && !overtaken() }
            } catch (x: Throwable) {
                // Tor may be up though the handshake failed: with the chat
                // closed meanwhile, or a hard stop already done, nobody else
                // would stop it (R7-TOR-4).
                if (overtaken()) queueStop(null, unlessInUse = false)
                else if (!inUse) queueStop(null, unlessInUse = true)
                throw x
            }
        } catch (x: AwayDropped) {
            // The enrolment went while the dial ran (unpaired, forgotten): quiet.
            if (_link.value is AwayLink.Connecting) _link.value = AwayLink.Idle
            throw x
        } catch (x: AwaySilence) {
            // A close WE caused (a hard stop, the chat closed meanwhile) is
            // not the house's silence: end quietly, like TorStopped.
            if (overtaken() || !inUse) {
                _link.value = AwayLink.Idle
                throw AwayDropped(null)
            }
            // Still coming up (its onion may not be out yet): not a house
            // that refused this phone, so no re-check; keep saying so.
            val coming = (stateStarting && startingWindowOpen(e))
            if (!coming && held(server)) reportSilenceOnce(server)
            setFailed(unreachable(stateStarting, coming))
            throw AwayDropped(null)
        } catch (x: OnionRefused) {
            // F4/F5: the descriptor needs a client-auth key this phone
            // doesn't hold (any more). Like silence: re-check at home.
            val coming = (stateStarting && startingWindowOpen(e))
            if (!coming && held(server) && (x.socksCode == 0xF4 || x.socksCode == 0xF5)) reportSilenceOnce(server)
            setFailed(unreachable(stateStarting, coming))
            throw AwayDropped(null)
        } catch (x: TorStopped) {
            // Our own stop (or a newer start) won: quiet, no "can't reach".
            _link.value = AwayLink.Idle
            throw AwayDropped(null)
        } catch (x: java.io.IOException) {
            if (overtaken() || !inUse) {
                _link.value = AwayLink.Idle
                throw AwayDropped(null)
            }
            setFailed(unreachable(stateStarting, (stateStarting && startingWindowOpen(e))))
            throw AwayDropped(null)
        } catch (x: kotlinx.coroutines.CancellationException) {
            if (_link.value is AwayLink.Connecting) _link.value = AwayLink.Idle
            throw x
        } catch (x: Throwable) {
            // Anything else from the transport (a native library that won't
            // load, say) is a house that can't be reached, never a crash.
            setFailed(unreachable(stateStarting, (stateStarting && startingWindowOpen(e))))
            throw AwayDropped(null)
        }
        // Again once Tor is up, and kept only in the same breath as the
        // check (stopNow takes [current] under the same monitor). A hard
        // stop meanwhile: this Tor and connection may be for the enrolment
        // just left, so both stop, whatever the chat does. A chat that closed
        // while Tor started (its grace stop may have come and gone): a
        // stopIf, so a chat that comes straight back keeps Tor.
        val kept = synchronized(this) {
            when {
                hardStops != since -> false.also { queueStop(conn, unlessInUse = false) }
                users == 0 -> false.also { queueStop(conn, unlessInUse = true) }
                else -> true.also {
                    current = conn
                    conn.house = server
                    silenceReported = false
                    _houseSaidGoodbye.value = false
                    _link.value = AwayLink.Connected
                    _hybrid.value = conn.hybrid
                }
            }
        }
        if (!kept) {
            if (_link.value is AwayLink.Connecting) _link.value = AwayLink.Idle
            throw AwayDropped(null)
        }
        if (stateStarting) {
            _readyAt.value = null
            runCatching { onReady(server) }
        }
        runCatching { onAnswered(server) }
        scope.launch {
            val c = conn.closed.first { it != null } ?: return@launch
            synchronized(this@AwaySession) {
                if (current === conn) {
                    current = null
                    _hybrid.value = false
                    if (c.code == "shutting_down") _houseSaidGoodbye.value = true
                }
            }
            when (c.code) {
                "revoked", "away_off" -> {
                    if (held(server)) onSilence(server, c.code)
                    _link.value = AwayLink.Failed(AwayText.forBye(c.code))
                }
                // A close that wasn't asked for: the next request
                // reconnects; nothing to say until then.
                else -> if (_link.value == AwayLink.Connected) _link.value = AwayLink.Idle
            }
        }
        conn
    }

    /** A failed try's line: never softer than the failure already shown
     *  ([awayKeepWorse]: turned off > not answering > can't reach). */
    private fun setFailed(line: String) {
        lostProof()
        synchronized(this) { _link.value = awayKeepWorse(_link.value, AwayLink.Failed(line)) }
    }

    private suspend fun dial(e: AwayEnrolment, server: String, callerMayRetry: () -> Boolean = { true }): AwayConnection {
        val open: suspend () -> AwayStream = { transport.open(e) }
        val isPinned = pinned(server)
        // Newest dial wins: an older one that ends later is no longer
        // about the link the person has now.
        val gen = dialGen.incrementAndGet()
        val mayRetry = { callerMayRetry() && dialGen.get() == gen }
        val conn = try {
            opener?.invoke(open, e, isPinned) ?: AwayDial.dial(open, e, version, isPinned, mayRetry)
        } catch (x: Dac2Closed) {
            // A close before the house answered (a restart, an update, a
            // dropped circuit) is "can't reach your house", never a broken
            // pin (R8-ANDROID-FIXES-6): the "lost" line is only for a verified
            // signed v1 document or a changed commitment, at the home check.
            if (!held(server)) throw AwayDropped(null)
            throw x
        }
        // The server was unpaired or forgotten while the handshake ran: no
        // pin or state is written for it, and the connection is not kept.
        if (!held(server)) {
            runCatching { conn.close() }
            throw AwayDropped(null)
        }
        heardFrom(server)
        conn.onHeard = { heardFrom(server) }
        scope.launch {
            conn.closed.first { it != null }
            lostProof()
        }
        if (conn.hybrid && !isPinned) runCatching { onHybrid(server) }
        runCatching { onConnected(server, conn.hybrid) }
        return conn
    }

    /** Whether away chat is still set up for [server] (an unpair or a forget
     *  during a dial takes the enrolment, and the dial then writes nothing). */
    private fun held(server: String) = enrolment(server) != null

    /** [coming]: still inside the "getting ready" window. A house that said it
     *  was coming up, past the window, says [AwayText.NOT_ANSWERING]. */
    private fun unreachable(stateStarting: Boolean, coming: Boolean) = when {
        coming -> AwayText.STARTING
        stateStarting -> AwayText.NOT_ANSWERING
        else -> AwayText.UNREACHABLE
    }

    companion object {
        /** "Shortly after the chat closes" (core-0070). */
        const val STOP_AFTER_MS = 20_000L

        /** A chat list over a slow onion answers well within this. */
        const val REQUEST_MS = 30_000L

        /** The longest a busy link may be silent and still be kept. */
        const val BUSY_QUIET_MS = 90_000L

        /** How long after a house was last known to be starting (or the
         *  phone's first failed try) "getting ready" may still be said. */
        const val WINDOW_MS = 10 * 60_000L
        private const val HELD_PICTURES = 24
    }
}
