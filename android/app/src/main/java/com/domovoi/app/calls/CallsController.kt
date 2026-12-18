package com.domovoi.app.calls

import android.content.Context
import android.content.SharedPreferences
import android.media.AudioManager
import android.util.Log
import com.domovoi.app.data.Prefs
import com.domovoi.app.dropin.DropinCallClient
import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.HouseholdLock
import com.domovoi.app.net.IdentityGate
import com.domovoi.app.net.IdentityVerdict
import com.domovoi.app.net.TokenScope
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import java.net.URI

/**
 * Calls on this phone (1.6.0, phase C1: ringing at home;
 * docs/API_REFERENCE.md §3.13d).
 *
 * "Ring this phone at home" is opt-in, per server. While it is on (and the
 * phone is paired, not a room, and the app's [CallRingService] runs with
 * its permanent notification), the phone keeps one ringing line,
 * `WS /v1/calls/listen` on the core's port, open to the house — and only
 * once the house has proved its identity on this network ([IdentityGate],
 * Verified with a pinned fingerprint): nothing carrying the household token
 * or the device key goes on that line before. The line's proof is signed
 * with this phone's ring key over the fingerprint THIS PHONE PINNED.
 *
 * A ring shows a normal heads-up call notification with Answer and Decline
 * ([CallNotifier]; no full-screen intent). Nothing here answers by itself:
 * [answer] is called only from a person's press of Answer ([CallActivity]).
 * A "no" ([decline]) ends the ring at once.
 */
class CallsController(
    private val context: Context,
    private val api: ApiClient,
    private val prefs: Prefs,
    private val identity: IdentityGate,
    val audio: DropinCallClient,
    /** Away chat's link (C2b's ring-only connection rides its Tor). */
    private val awaySession: () -> com.domovoi.app.away.AwaySession,
) {
    private val calls = CallsApi(api)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val settings: SharedPreferences = context.getSharedPreferences(SETTINGS_FILE, Context.MODE_PRIVATE)

    private val _ringAtHome = MutableStateFlow(false)
    /** "Ring this phone at home" for the active server. */
    val ringAtHome: StateFlow<Boolean> = _ringAtHome

    private val _status = MutableStateFlow<String?>(null)
    /** One plain line about the ringing line (listening, waiting, why not). */
    val status: StateFlow<String?> = _status

    private val _listening = MutableStateFlow(false)
    val listening: StateFlow<Boolean> = _listening

    private val _incoming = MutableStateFlow<Ring?>(null)
    /** The ring a person can answer now, or null. */
    val incoming: StateFlow<Ring?> = _incoming

    private val _notice = MutableStateFlow<String?>(null)
    /** What happened to the last ring or answer ("Answered on another phone"). */
    val notice: StateFlow<String?> = _notice

    private val notifier by lazy { CallNotifier(context) }

    @Volatile private var lineJob: Job? = null
    @Volatile private var line: RingLineClient? = null
    private val wake = Channel<Unit>(Channel.CONFLATED)

    /** The ring being answered, its server's pin and seed: for the audio proof. */
    private class Answering(val ring: Ring, val server: String, val seed: ByteArray, val fingerprint: String)

    @Volatile private var answering: Answering? = null

    // Before init: refreshSetting() sets it.
    private val _ringWhenAway = MutableStateFlow(false)
    /** "Ring this phone when I'm away" (Android only, opt-in, C2b). */
    val ringWhenAway: StateFlow<Boolean> = _ringWhenAway

    init {
        refreshSetting()
        // A server switch: the line is the old house's; the new one's own
        // setting decides (each server has its own ring key).
        scope.launch {
            var last: String? = null
            prefs.serverUrl.collect { now ->
                val before = last
                last = now
                if (before != null && before != now) {
                    stopLine()
                    // The ring-only link was the old house's; the new house's own switch decides.
                    stopAwayLink()
                    _status.value = null
                    ensureRunning()
                }
            }
        }
    }

    // ── The setting ──────────────────────────────────────────────────────

    private fun serverKey(): String = prefs.serverUrl.value.trim()

    /** Read the setting again for the active server (a server switch). */
    fun refreshSetting() {
        val key = norm(serverKey())
        _ringAtHome.value = settings.getBoolean(KEY_RING_HOME + key, false)
        // Off whenever away calling can't show (an older house, this build).
        _ringWhenAway.value = CallsSettings.ringWhenAway(settings, key, awayCallingShown)
        // Off for this house: the old house's ring-only link must not stay up.
        if (!_ringWhenAway.value) stopAwayLink()
        CallsSettings.clearStaleLatch(settings, key)
    }

    /**
     * Turn "Ring this phone at home" on: a fresh ring key, registered with
     * the house (home network only, once it proved itself), then the
     * service. Returns null when done, or the line to show.
     */
    suspend fun turnOn(): String? = withContext(Dispatchers.IO) {
        val server = serverKey()
        when {
            server.isBlank() || !prefs.isPaired() -> return@withContext CallsText.NOT_PAIRED
            HouseholdLock.roomModeActive -> return@withContext CallsText.ROOM_MODE
        }
        // A fresh key each time it is turned on (off forgot the old one).
        val seed = CallProof.newSeed()
        if (!prefs.rememberRingKey(server, CallProof.b64url(seed))) return@withContext "This phone couldn't save its ring key."
        settings.edit().putBoolean(KEY_REGISTERED + norm(server), false).remove(KEY_HALTED + norm(server)).apply()
        _status.value = null
        register(server)?.let { return@withContext it }
        settings.edit().putBoolean(KEY_RING_HOME + norm(server), true).apply()
        _ringAtHome.value = true
        ensureRunning()
        null
    }

    /** Turn it off: the line closes, the service stops, the ring key is
     *  forgotten here and dropped at the house (best effort). */
    suspend fun turnOff() = withContext(Dispatchers.IO) {
        val server = serverKey()
        settings.edit().putBoolean(KEY_RING_HOME + norm(server), false)
            .putBoolean(KEY_REGISTERED + norm(server), false).remove(KEY_HALTED + norm(server)).apply()
        _ringAtHome.value = false
        stopLine()
        if (!mayRunService()) CallRingService.stop(context)
        runCatching { calls.dropRingKey(server) }.onFailure { Log.i(TAG, "dropping the ring key: ${it.javaClass.simpleName}") }
        prefs.rememberRingKey(server, null)
        _status.value = null
    }

    /** Register this server's ring key: only once the house proved itself
     *  here, and only when its answer names the fingerprint this phone
     *  pinned. Null when registered, else the line to show. */
    private suspend fun register(server: String): String? {
        val pin = provenPin(server) ?: return CallsText.NOT_PROVEN
        val seed = CallProof.unb64url(prefs.ringKeyFor(server), 32) ?: return CallsText.NO_RING_KEY
        val answer = try {
            calls.registerRingKey(server, CallProof.publicKey(seed))
        } catch (e: Exception) {
            return "Couldn't reach the house to set up calls. Try again at home."
        }
        return when (answer) {
            is RingKeyAnswer.Refused -> answer.line
            is RingKeyAnswer.Registered -> {
                if (answer.fingerprint != null && answer.fingerprint != pin) {
                    CallsText.FINGERPRINT_CHANGED
                } else {
                    settings.edit().putBoolean(KEY_REGISTERED + norm(server), true).apply()
                    null
                }
            }
        }
    }

    /** The pinned fingerprint of [server], once the house proved itself on
     *  this network (Verified: a legacy, unpinned house can't sign calls). */
    private fun provenPin(server: String): String? {
        val base = TokenScope.baseOf(server) ?: return null
        val verdict = runCatching { identity.verdictFor(base) }.getOrNull() ?: return null
        if (verdict !is IdentityVerdict.Verified) return null
        val pinned = prefs.pinForServer(server)?.fingerprint ?: return null
        return pinned.takeIf { it == verdict.fingerprint }
    }

    // ── Calls from away (C2/C2b): gated ─────────────────────────────────

    /** What the house's signed away status last said about calls (`calls`),
     *  read at home by the away chat check. */
    fun noteHouseCalls(server: String, calls: Int?) {
        val key = KEY_HOUSE_CALLS + norm(server)
        if (calls == null) settings.edit().remove(key).apply() else settings.edit().putInt(key, calls).apply()
        // At home: the rooms a call from away can reach, for the Call buttons.
        if (calls == 1 && DirectCallMedia.available) scope.launch { refreshRooms(server) }
    }

    private fun houseCalls(server: String): Int? =
        settings.getInt(KEY_HOUSE_CALLS + norm(server), -1).takeIf { it >= 0 }

    /**
     * Whether away calling may show at all: the house's status says
     * `"calls": 1` and this app can carry the audio ([DirectCallMedia]: not
     * in this build). `call.listen`'s `"audio": true` is checked again on
     * every listen ([AwayCallGate]).
     */
    val awayCallingShown: Boolean
        get() = DirectCallMedia.available && houseCalls(serverKey()) == 1 && prefs.holdsAway(norm(serverKey()))

    /** The call from away on this phone ([AwayCallEngine]). */
    val away = AwayCallEngine(
        provider = { DirectCallMedia.provider },
        audio = AndroidCallAudio(context),
        scope = scope,
        // A "stun" candidate only from servers this house listed (its
        // listen's answer, or a call.media one) where it allowed outside
        // lookups.
        stunServers = { stunFor(serverKey()) },
        rememberStun = { keepStun(serverKey(), it) },
    )

    private fun stunFor(server: String): List<Pair<String, Int>> =
        settings.getString(KEY_STUN + norm(server), null).orEmpty().split('\n').mapNotNull { line ->
            val host = line.substringBeforeLast(':', "").takeIf { it.isNotBlank() } ?: return@mapNotNull null
            val port = line.substringAfterLast(':').toIntOrNull()?.takeIf { it in 1..65535 } ?: return@mapNotNull null
            host to port
        }

    private fun keepStun(server: String, list: List<Pair<String, Int>>) {
        val key = KEY_STUN + norm(server)
        if (list.isEmpty()) settings.edit().remove(key).apply()
        else settings.edit().putString(key, list.take(4).joinToString("\n") { "${it.first}:${it.second}" }).apply()
    }

    private val _awayCallsReady = MutableStateFlow(false)
    /**
     * A Call button may show: [awayCallingShown], and the last `call.listen`
     * on an away link answered `"audio": true` ([AwayCallGate]). False again
     * when that listen ends.
     */
    val awayCallsReady: StateFlow<Boolean> = _awayCallsReady

    /** Whether a call is being set up or is live (either kind): the ring
     *  service holds the microphone type while it is. */
    val callLive: kotlinx.coroutines.flow.Flow<Boolean> =
        kotlinx.coroutines.flow.combine(audio.state, away.state) { a, w ->
            a is DropinCallClient.CallState.Connecting || a is DropinCallClient.CallState.Live ||
                w is AwayCallState.Connecting || w is AwayCallState.Live
        }

    /** The ring that came over an away link, and that link (its answer goes there). */
    @Volatile private var awayRing: Pair<String, CallLink>? = null

    /** A listen's answer on an away link: whether to keep it ([AwayCallGate]). */
    private fun keepListen(server: String, answer: ListenAnswer): Boolean =
        AwayCallGate.shown(answer, houseCalls(server), DirectCallMedia.available).also { shown ->
            _awayCallsReady.value = shown
            // Its STUN list, for the next call's own lookup (the house the
            // app is on now only).
            if (norm(server) == norm(serverKey())) away.listened(answer)
        }

    /** What the house said on an away `call.listen` ([link]: where it came). */
    private fun onAwayEvent(ev: AwayCallEvent, link: CallLink?) {
        when (ev) {
            is AwayCallEvent.Rang -> {
                if (link == null) return
                // Already in a call: busy, as the house asks. Never an answer.
                if (busy()) {
                    scope.launch { runCatching { AwayCallClient { link }.decline(ev.ring.callId, busy = true) } }
                    return
                }
                awayRing = ev.ring.callId to link
                _incoming.value = ev.ring
                _notice.value = null
                notifier.ring(ev.ring)
            }
            is AwayCallEvent.Cancelled -> {
                notifier.cancelRing(ev.callId)
                val ring = _incoming.value?.takeIf { it.callId == ev.callId }
                if (awayRing?.first == ev.callId) awayRing = null
                if (ring != null) {
                    _notice.value = CallsText.cancelled(ev.reason)
                    _incoming.value = null
                }
                if (ev.reason != "answered_elsewhere") notifier.missed(ev.callId, ring?.from?.label)
            }
            else -> Unit
        }
    }

    /** The chat's own connection as a [CallLink]: requests go on whatever
     *  connection away chat has (never closed here: the chat owns it). */
    private fun chatLink(session: com.domovoi.app.away.AwaySession): CallLink = object : CallLink {
        override suspend fun call(request: kotlinx.serialization.json.JsonObject) = session.connection().call(request)
        override val isOpen: Boolean get() = true
        override fun close() = Unit
    }

    /**
     * Call [roomId] from away (the app's open screen, a person's press of
     * Call). Null when the call is under way (the call screen shows it),
     * else the line to show.
     */
    fun callRoom(roomId: String, room: String): String? {
        if (!_awayCallsReady.value || !awayCallingShown) return AwayCallText.REASONS.getValue("helper_down")
        if (busy()) return AwayCallText.REASONS.getValue("busy")
        val session = awaySession()
        session.acquire()
        val started = away.call(chatLink(session), roomId, room) {
            session.release()
            ensureRunning()
        }
        if (!started) {
            session.release()
            return AwayCallText.REASONS.getValue("busy")
        }
        // The service, for the microphone while the person leaves the app.
        ensureRunning()
        return null
    }

    /**
     * While away chat is on screen: its own `call.listen`, so a room can
     * ring this phone there (the in-chat ring). Not while "Ring this phone
     * when I'm away" is on: that link listens, and a newer listen of the
     * same phone ends the older. Returns when cancelled, or refused for good.
     */
    suspend fun listenInChat() {
        if (!awayCallingShown) return
        val server = serverKey()
        val session = awaySession()
        session.acquire()
        var attempt = 0
        try {
            while (kotlinx.coroutines.currentCoroutineContext().isActive) {
                if (_ringWhenAway.value) {
                    delay(5_000)
                    continue
                }
                val link = chatLink(session)
                var kept = true
                val end = try {
                    AwayCallClient { link }.listen(
                        ringOnly = false,
                        onAnswer = { keepListen(server, it).also { ok -> kept = ok } },
                        onEvent = { onAwayEvent(it, link) },
                    )
                } catch (e: kotlinx.coroutines.CancellationException) {
                    throw e
                } catch (e: Exception) {
                    StreamEnd.Dropped(null)
                }
                _awayCallsReady.value = false
                if (!kept) return
                when (val next = AwayRingLink.after(end, attempt)) {
                    is AwayRingLink.Next.Stop -> {
                        _status.value = next.line
                        attempt = 0
                        delay(next.retryAfterMs)
                    }
                    is AwayRingLink.Next.Reconnect -> {
                        attempt = if (next.afterMs == 0L) 0 else attempt + 1
                        delay(maxOf(next.afterMs, 1_000))
                    }
                }
            }
        } finally {
            if (!_ringWhenAway.value) _awayCallsReady.value = false
            session.release()
        }
    }

    // ── Rooms to call from away ──────────────────────────────────────────

    /** The rooms a phone away can call, read at home: rooms that can take
     *  calls (a microphone that cancels echo). */
    fun awayRooms(): List<CallRoom> = CallRoom.decode(settings.getString(KEY_ROOMS + norm(serverKey()), null))

    /** Read the house's rooms (at home) and keep the ones a call can reach. */
    private suspend fun refreshRooms(server: String) {
        val rooms = runCatching {
            val sats = api.getUntracked("/api/satellites", onlyTo = server)
            val names = runCatching { api.getUntracked("/api/rooms", onlyTo = server) }.getOrNull()
            CallRoom.fromHouse(sats, names)
        }.getOrNull() ?: return
        settings.edit().putString(KEY_ROOMS + norm(server), CallRoom.encode(rooms)).apply()
    }

    /** Turn "Ring this phone when I'm away" on or off. Only offered while
     *  [awayCallingShown]; refused otherwise. */
    suspend fun setRingWhenAway(on: Boolean): String? = withContext(Dispatchers.IO) {
        if (on && !awayCallingShown) return@withContext AwayCallText.REASONS.getValue("helper_down")
        settings.edit().putBoolean(KEY_RING_AWAY + norm(serverKey()), on).apply()
        _ringWhenAway.value = on
        if (!on) stopAwayLink()
        // Off with nothing else needing it: the service and its notification
        // go now, not at the next app start.
        when (CallsSettings.afterRingWhenAway(on, mayRunService())) {
            CallsSettings.ServiceStep.START -> ensureRunning()
            CallsSettings.ServiceStep.STOP -> CallRingService.stop(context)
            CallsSettings.ServiceStep.LEAVE -> Unit
        }
        null
    }

    @Volatile private var awayLink: AwayRingLink? = null
    @Volatile private var awayJob: Job? = null

    /** The ring-only link, while the home line isn't listening (a newer
     *  listen of this phone ends the older, so they never both hold one). */
    fun startAwayLink() {
        if (awayJob?.isActive == true || !_ringWhenAway.value || !awayCallingShown) return
        val server = serverKey()
        val link = AwayRingLink(
            open = {
                if (_listening.value) throw java.io.IOException("the line at home is listening")
                val session = awaySession()
                session.acquire()
                val conn = try {
                    session.openSeparate()
                } catch (e: Exception) {
                    session.release()
                    throw e
                }
                object : CallLink by AwayConnectionLink(conn) {
                    override fun close() {
                        conn.close()
                        session.release()
                    }
                }
            },
            keep = { keepListen(server, it) },
            onEvent = { ev -> onAwayEvent(ev, awayLink?.link) },
            inCall = ::inCall,
            say = { _status.value = it },
        )
        awayLink = link
        awayJob = scope.launch {
            val line = link.run()
            _awayCallsReady.value = false
            if (line.isNotEmpty()) _status.value = line
            // A stop that waited for a call to end: the service goes now.
            if (!mayRunService()) CallRingService.stop(context)
        }
    }

    fun stopAwayLink() {
        awayLink?.stop()
        awayLink = null
        awayJob = null
    }

    private fun inCall(): Boolean = away.busy || audio.state.value.let {
        it is DropinCallClient.CallState.Connecting || it is DropinCallClient.CallState.Live
    }

    // ── The service and the line ─────────────────────────────────────────

    /** Start the service when the setting is on and it may run (an app
     *  start, a return to the app, a boot). */
    fun ensureRunning() {
        refreshSetting()
        if (mayRunService()) CallRingService.start(context) else CallRingService.stop(context)
    }

    /** Whether the service is needed now, read afresh from the settings: the
     *  service asks before it shows anything, so a system restart of it never
     *  puts up a listening notification with nothing to listen for. */
    fun serviceNeeded(): Boolean {
        refreshSetting()
        return mayRunService()
    }

    /** The service runs for the line at home, the ring-only link away, or both. */
    private fun mayRunService(): Boolean = away.busy ||
        (mayListen() || (_ringWhenAway.value && awayCallingShown)) && prefs.isPaired() && !HouseholdLock.roomModeActive

    private fun mayListen(): Boolean =
        _ringAtHome.value && prefs.isPaired() && serverKey().isNotBlank() && !HouseholdLock.roomModeActive

    /** A server was forgotten (Prefs.onServerForgotten): its calls opt-ins and
     *  notes go (its ring key goes with Prefs, in the same step). When it is
     *  the server the line runs on, the line stops first. */
    fun forgetServer(server: String) {
        val key = norm(server)
        if (key.isBlank()) return
        if (key == norm(serverKey())) {
            stopLine()
            stopAwayLink()
            _ringAtHome.value = false
            _ringWhenAway.value = false
            _status.value = null
        }
        CallsSettings.forget(settings, key)
        if (!mayRunService()) CallRingService.stop(context)
    }

    /** Room mode came or went: a room phone closes its ringing line. */
    fun roomModeChanged() {
        if (HouseholdLock.roomModeActive) {
            stopLine()
            stopAwayLink()
            CallRingService.stop(context)
            _status.value = CallsText.ROOM_MODE
        }
    }

    /** The network changed: a line waiting to retry tries now. */
    fun networkChanged() {
        wake.trySend(Unit)
    }

    /** The service is up: run the line until [stopLine]. */
    fun startLine() {
        if (lineJob?.isActive == true) return
        lineJob = scope.launch { lineLoop() }
    }

    fun stopLine() {
        lineJob?.cancel()
        lineJob = null
        line?.close()
        line = null
        _listening.value = false
        _incoming.value?.let { notifier.cancelRing(it.callId) }
        _incoming.value = null
    }

    private suspend fun lineLoop() {
        var attempt = 0
        var reregistered = false
        while (scope.isActive) {
            if (!mayListen()) {
                _status.value = when {
                    HouseholdLock.roomModeActive -> CallsText.ROOM_MODE
                    else -> null
                }
                if (!mayRunService()) CallRingService.stop(context)
                return
            }
            val server = serverKey()
            val end = runLineOnce(server)
            _listening.value = false
            _incoming.value?.let { notifier.cancelRing(it.callId) }
            _incoming.value = null
            if (end is LineEnd.Dropped && wasListening) attempt = 0
            when (val next = RingLinePolicy.after(end, attempt, reregistered)) {
                is LineNext.Retry -> {
                    if (end is LineEnd.NotHome) _status.value = end.why
                    else if (_status.value == CallsText.LISTENING) _status.value = CallsText.CONNECTING
                    attempt++
                    waitOrWake(next.afterMs)
                }
                LineNext.Reregister -> {
                    reregistered = true
                    settings.edit().putBoolean(KEY_REGISTERED + norm(server), false).apply()
                    register(server)?.let { line ->
                        _status.value = line
                        waitOrWake(RingLinePolicy.backoff(3))
                    }
                }
                is LineNext.Stop -> {
                    _status.value = next.line
                    // Nothing the wire says latches ringing off (R8-ANDROID-
                    // CALLS-2): the line says why and looks again later, a
                    // failed proof only every 10 minutes (the lockout is 5
                    // in 10).
                    delay(next.retryAfterMs)
                    attempt = 0
                }
            }
        }
    }

    @Volatile private var wasListening = false

    private suspend fun waitOrWake(ms: Long) {
        while (wake.tryReceive().isSuccess) Unit
        withTimeoutOrNull(ms) { wake.receive() }
    }

    /** One line, from the identity check to its close. */
    private suspend fun runLineOnce(server: String): LineEnd {
        wasListening = false
        _status.value = CallsText.CONNECTING
        // The IdentityGate before ANY token goes on this line.
        val pin = provenPin(server) ?: return LineEnd.NotHome(CallsText.NOT_HOME)
        if (!settings.getBoolean(KEY_REGISTERED + norm(server), false)) {
            register(server)?.let { return LineEnd.NotHome(it) }
        }
        val seed = CallProof.unb64url(prefs.ringKeyFor(server), 32) ?: return LineEnd.Refused("no_ring_key")
        val url = coreSocketUrl(server, "/v1/calls/listen") ?: return LineEnd.NotHome(CallsText.NOT_HOME)
        val m = RingLineMachine(prefs.deviceIdFor(server), pin, seed)
        val client = RingLineClient(api.http, api.wsRequest(url), m) { ev -> handle(ev, server) }
        line = client
        return try {
            client.run(scope)
        } finally {
            if (line === client) line = null
        }
    }

    private fun handle(ev: LineEvent, server: String) {
        when (ev) {
            is LineEvent.Send, is LineEvent.Refused -> Unit
            LineEvent.Listening -> {
                wasListening = true
                _listening.value = true
                _status.value = CallsText.LISTENING
            }
            is LineEvent.Rang -> {
                // Already in a call (Domovoi's or the phone network's): busy,
                // as the house asks. Never an answer.
                if (busy()) {
                    line?.decline(ev.ring.callId, busy = true)
                    return
                }
                _incoming.value = ev.ring
                _notice.value = null
                notifier.ring(ev.ring)
            }
            is LineEvent.Cancelled -> {
                notifier.cancelRing(ev.callId)
                val ring = _incoming.value?.takeIf { it.callId == ev.callId }
                if (ring != null) {
                    _notice.value = CallsText.cancelled(ev.reason)
                    _incoming.value = null
                }
                if (ev.reason != "answered_elsewhere") notifier.missed(ev.callId, ring?.from?.label)
            }
            is LineEvent.Answered -> {
                val a = answering?.takeIf { it.ring.callId == ev.callId } ?: return
                answering = null
                _incoming.value = null
                notifier.cancelRing(ev.callId)
                val url = coreSocketUrl(server, ev.audioPath)
                if (url == null) {
                    _notice.value = CallsText.AUDIO_FAILED
                    return
                }
                audio.startAnswered(url, a.ring.from.label) { challenge ->
                    CallProof.answer(a.seed, CallProof.AUDIO_CONTEXT, a.ring.callId, challenge, a.fingerprint)
                }
            }
            is LineEvent.AnswerLost -> {
                ev.callId?.let(notifier::cancelRing)
                if (ev.callId == null || _incoming.value?.callId == ev.callId || answering?.ring?.callId == ev.callId) {
                    _incoming.value = null
                    answering = null
                    _notice.value = CallsText.answerLost(ev.code)
                }
            }
        }
    }

    /** A person pressed Answer on [callId]. The only way a call is answered. */
    fun answer(callId: String): Boolean {
        val ring = _incoming.value?.takeIf { it.callId == callId } ?: return false
        // A ring from away is answered on the link it came over.
        awayRing?.takeIf { it.first == callId }?.let { (_, link) ->
            awayRing = null
            _incoming.value = null
            notifier.cancelRing(callId)
            if (!away.answer(link, ring) { ensureRunning() }) return false
            ensureRunning()
            return true
        }
        val l = line ?: return false
        val server = serverKey()
        val seed = CallProof.unb64url(prefs.ringKeyFor(server), 32) ?: return false
        val pin = prefs.pinForServer(server)?.fingerprint ?: return false
        // Held before the frame goes: the house's "answered" may come at once.
        answering = Answering(ring, server, seed, pin)
        if (!l.answer(callId)) {
            answering = null
            return false
        }
        return true
    }

    /** A person pressed Decline: the ring ends at once. */
    fun decline(callId: String) {
        val viaAway = awayRing?.takeIf { it.first == callId }
        if (viaAway != null) {
            awayRing = null
            scope.launch { runCatching { AwayCallClient { viaAway.second }.decline(callId) } }
        } else {
            line?.decline(callId)
        }
        notifier.cancelRing(callId)
        if (_incoming.value?.callId == callId) _incoming.value = null
    }

    fun hangUp() {
        if (away.busy) away.hangUp() else audio.hangUp()
    }

    fun clearNotice() {
        _notice.value = null
    }

    /** Whether this phone is in a call already: Domovoi's, or the phone's own. */
    private fun busy(): Boolean {
        if (away.busy) return true
        val s = audio.state.value
        if (s is DropinCallClient.CallState.Connecting || s is DropinCallClient.CallState.Live) return true
        val am = context.getSystemService(Context.AUDIO_SERVICE) as? AudioManager ?: return false
        return am.mode == AudioManager.MODE_IN_CALL || am.mode == AudioManager.MODE_IN_COMMUNICATION
    }

    // ── Settings → Calls ─────────────────────────────────────────────────

    suspend fun me(): CallsMe = calls.me(serverKey())

    suspend fun saveMe(roomsCanRing: Boolean? = null, doNotRing: String? = null): CallsMe =
        calls.saveMe(serverKey(), roomsCanRing, doNotRing)

    companion object {
        private const val TAG = "Calls"
        private const val SETTINGS_FILE = CallsSettings.FILE
        private const val KEY_RING_HOME = CallsSettings.RING_HOME
        private const val KEY_REGISTERED = CallsSettings.REGISTERED
        private const val KEY_HALTED = CallsSettings.HALTED
        private const val KEY_RING_AWAY = CallsSettings.RING_AWAY
        private const val KEY_HOUSE_CALLS = CallsSettings.HOUSE_CALLS
        private const val KEY_ROOMS = CallsSettings.ROOMS
        private const val KEY_STUN = CallsSettings.STUN

        /** The core's port: the house's own convention (6370). */
        const val CORE_PORT = 6370

        private fun norm(server: String) = com.domovoi.app.data.ServerCredentials.normalize(server)

        /**
         * A calls socket's address: the core's port on the saved server's
         * OWN host, always (as the drop-in socket: an answer never points
         * the phone anywhere else), [path] checked to be one of the two
         * calls sockets.
         */
        fun coreSocketUrl(server: String, path: String): String? {
            if (!com.domovoi.app.net.CallSocketRoutes.carries(path)) return null
            val uri = runCatching { URI(server.trim()) }.getOrNull() ?: return null
            val host = uri.host?.takeIf { it.isNotBlank() } ?: return null
            val scheme = if (server.trim().startsWith("https", ignoreCase = true)) "wss" else "ws"
            val h = if (host.contains(':') && !host.startsWith("[")) "[$host]" else host
            return "$scheme://$h:$CORE_PORT$path"
        }
    }
}
