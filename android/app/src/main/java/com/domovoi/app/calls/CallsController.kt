package com.domovoi.app.calls

import android.content.Context
import android.content.SharedPreferences
import android.media.AudioManager
import android.os.PowerManager
import android.os.SystemClock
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
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.update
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
    /** The house's signed away status, read at home without changing
     *  anything: null when it couldn't be checked. */
    private val readHouseCalls: suspend (server: String) -> HouseCallsRead? = { null },
    /** Whether this build can carry a call from away (its native library). */
    private val carriesAudio: () -> Boolean = { DirectCallMedia.available },
    /** Where rings are shown (the tests record them). */
    private val notices: (Context) -> RingNotices = { CallNotifier(it) },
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

    private val notifier by lazy { notices(context) }

    @Volatile private var lineJob: Job? = null
    @Volatile private var line: RingLineClient? = null
    private val wake = Channel<Unit>(Channel.CONFLATED)

    /** The ring being answered, its server's pin and seed: for the audio proof. */
    private class Answering(val ring: Ring, val server: String, val seed: ByteArray, val fingerprint: String)

    private val _answeringId = MutableStateFlow<String?>(null)
    /** The call id of a home ring whose Answer is waiting for the house. */
    val answeringId: StateFlow<String?> = _answeringId

    @Volatile private var answering: Answering? = null
        set(value) {
            field = value
            _answeringId.value = value?.ring?.callId
        }

    /** A home ring kept for [RING_HOLD_MS] while the line reconnects. */
    @Volatile private var heldRing: String? = null
    @Volatile private var holdJob: Job? = null
    @Volatile private var declineWhenBack: Ring? = null

    /** A ring the home line took up without the house having sent it there. */
    @Volatile private var adoptedRing: Ring? = null

    /** The call id of the ring the home line raised last. */
    @Volatile private var homeRing: String? = null

    /** The house the ring from away came from. */
    @Volatile private var awayRingHouse: String? = null

    /** The house's ring time as its away listen last said it. */
    @Volatile private var awayRingSec = 0

    /** When the ring from away came, and since when the home line listens. */
    @Volatile private var awayRingAt = 0L
    @Volatile private var homeSince = 0L

    private val missed = MissedOnce()

    // Before init: refreshSetting() sets it.
    private val _ringWhenAway = MutableStateFlow(false)
    /** "Ring this phone when I'm away" (Android only, opt-in, C2b). */
    val ringWhenAway: StateFlow<Boolean> = _ringWhenAway

    /** What a listen may say on screen: only of the house the app is on. */
    private val forHouse = ForHouse { norm(serverKey()) }

    /** Held while the ring-only link says anything, and while it is stopped:
     *  nothing it said gets in after [stopAwayLink] cleaned up. */
    private val ringLock = Any()

    /** The ring-only link whose answer set the Call buttons, or null when the
     *  app's own listen answered since. */
    @Volatile private var readyFrom: AwayRingLink? = null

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
                    synchronized(ringLock) {
                        silenceAwayRing()
                        // The ring-only link was the old house's; the new house's own switch decides.
                        stopAwayLink()
                    }
                    // A call left running has no screen holding it now: it ends with the house it was in.
                    endLiveCall()
                    forHouse.reset {
                        // A ring the old house got in while this ran goes too.
                        silenceAwayRing()
                    }
                    // What is known of the house (reach, the Call buttons) is
                    // reset by [watchLoop] alone, before it starts the new
                    // house's listen. A second reset here could land after
                    // that listen had spoken and leave "still reaching".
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
     *  read at home. */
    fun noteHouseCalls(server: String, calls: Int?) {
        val key = KEY_HOUSE_CALLS + norm(server)
        if (calls == null) settings.edit().remove(key).apply() else settings.edit().putInt(key, calls).apply()
        // At home: the rooms a call from away can reach, for the Call buttons.
        if (calls == 1 && DirectCallMedia.available) scope.launch { refreshRooms(server) }
    }

    @Volatile private var homeSeenAt: Pair<String, Long>? = null

    /**
     * The home server is in reach (every return to the app at home): read
     * again whether it carries calls and which rooms can take one. Turning
     * calls on at the house, or a reinstall, needs no Force stop.
     */
    fun homeSeen() {
        val server = serverKey()
        if (server.isBlank() || !prefs.isPaired() || HouseholdLock.roomModeActive || !DirectCallMedia.available) return
        val now = android.os.SystemClock.elapsedRealtime()
        homeSeenAt?.let { (s, at) -> if (s == server && now - at < HOME_AGAIN_MS) return }
        homeSeenAt = server to now
        scope.launch {
            if (prefs.holdsAway(norm(server))) {
                // 0: the house says it takes none (not "never read").
                runCatching { readHouseCalls(norm(server)) }.getOrNull()?.let { noteHouseCalls(norm(server), it.calls ?: 0) }
            }
            refreshRooms(server)
        }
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
        get() = carriesAudio() && houseCalls(serverKey()) == 1 && prefs.holdsAway(norm(serverKey()))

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

    private val _awayHouse = MutableStateFlow(AwayHouse())
    /** What the away link last said, for the header's Call button and dot. */
    val awayHouse: StateFlow<AwayHouse> = _awayHouse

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
    private fun keepListen(server: String, answer: ListenAnswer): Boolean {
        // The house itself, over the away link, saying it carries calls now:
        // newer than what was read at home.
        if (answer.calls == 1 && answer.audio) {
            settings.edit().putInt(KEY_HOUSE_CALLS + norm(server), 1).apply()
        }
        answer.rooms?.let { settings.edit().putString(KEY_ROOMS + norm(server), CallRoom.encode(it)).apply() }
        return AwayCallGate.shown(answer, houseCalls(server), DirectCallMedia.available).also { shown ->
            // What the screen shows is the house the app is on now, only.
            forHouse.write(norm(server)) {
                _awayHouse.value = AwayHouse(AwayReach.Reachable, audio = answer.audio)
                _awayCallsReady.value = shown
                awayRingSec = answer.ringTimeoutSec
                // Its STUN list, for the next call's own lookup.
                away.listened(answer)
            }
        }
    }

    /** How an away listen ended, for the header: the house refused it (its
     *  own sentence), or the link to it dropped. */
    private fun noteListenEnd(server: String, end: StreamEnd) {
        // The house turned chat from away off: the saved chat copy goes (calls_away_off is calls only).
        if (end is StreamEnd.Dropped) com.domovoi.app.away.AwayEnroll.noteCallsBye(prefs, norm(server), end.byeCode)
        forHouse.write(norm(server)) {
            when (end) {
                is StreamEnd.Refused -> _awayHouse.value = AwayHouse(AwayReach.Reachable, refused = end.line)
                is StreamEnd.Dropped -> _awayHouse.value = AwayHouse(AwayReach.Unreachable)
                is StreamEnd.Ended -> Unit
            }
        }
    }

    /** What [server]'s house said on an away `call.listen` ([link]: where it
     *  came). One the app has left rings nothing and is never "missed". */
    private fun onAwayEvent(ev: AwayCallEvent, link: CallLink?, server: String) {
        if (!forHouse.write(norm(server)) { heardFromHouse(ev, link, norm(server)) } && ev is AwayCallEvent.Cancelled) {
            notifier.cancelRing(ev.callId)
        }
    }

    private fun heardFromHouse(ev: AwayCallEvent, link: CallLink?, house: String) {
        when (ev) {
            is AwayCallEvent.Rang -> {
                if (link == null) return
                // Already in a call: busy, as the house asks. Never an answer.
                if (busy()) {
                    scope.launch { runCatching { AwayCallClient { link }.decline(ev.ring.callId, busy = true) } }
                    return
                }
                makeWayFor(ev.ring.callId)
                awayRing = ev.ring.callId to link
                awayRingHouse = house
                awayRingAt = System.nanoTime() / 1_000_000
                _incoming.value = ev.ring
                _notice.value = null
                val wait = ringWait()
                notifier.ring(ev.ring, wait)
                // However its cancel gets lost, a ring doesn't outlast itself.
                scope.launch {
                    delay(wait)
                    if (awayRing?.first == ev.ring.callId) dropAwayRing()
                    // Handed to the home line: its cancel may have gone by before.
                    endUnheard(ev.ring)
                }
            }
            is AwayCallEvent.Cancelled -> {
                notifier.cancelRing(ev.callId)
                val ring = _incoming.value?.takeIf { it.callId == ev.callId }
                if (awayRing?.first == ev.callId) awayRing = null
                if (ring != null) {
                    _notice.value = CallsText.cancelled(ev.reason)
                    _incoming.value = null
                }
                sayMissed(ev.callId, ring?.from?.label, ev.reason)
            }
            else -> Unit
        }
    }

    /** The house, the pairing or room mode takes the away ring with it: no
     *  "missed call" from a house this phone has left. */
    private fun silenceAwayRing() {
        val (callId, _) = awayRing ?: return
        awayRing = null
        notifier.cancelRing(callId)
        if (_incoming.value?.callId == callId) _incoming.value = null
    }

    /** An away ring whose listen is over: nothing can answer it now. */
    private fun dropAwayRing(link: CallLink? = null, handOver: Boolean = false) {
        val (callId, on) = awayRing ?: return
        if (link != null && on !== link) return
        awayRing = null
        val ring = _incoming.value?.takeIf { it.callId == callId }
        // A house this phone has left, or a room phone: quietly.
        val left = awayRingHouse != norm(serverKey()) || HouseholdLock.roomModeActive
        // Replaced by this phone's own ring-only link: the ring goes on there.
        val next = awayLink?.link
        if (ring != null && !left && handOver && next != null && next !== on) {
            awayRing = callId to next
            return
        }
        // The home line can still answer it: it stays up, and isn't missed.
        if (ring != null && !left && handToHomeLine(ring, mayHandOver(handOver, homeSince, awayRingAt))) return
        notifier.cancelRing(callId)
        if (ring == null) return
        _incoming.value = null
        if (left) return
        // The home line may already have heard how it ended.
        val gone = line?.goneReason(callId)
        if (gone != null) _notice.value = CallsText.cancelled(gone)
        sayMissed(callId, ring.from.label, gone)
    }

    /** False unless the home line is listening and now holds [ring]: it was
     *  sent it, or [mayAdopt] and it takes it over. */
    private fun handToHomeLine(ring: Ring, mayAdopt: Boolean): Boolean {
        if (!_listening.value) return false
        if (ring.callId != homeRing) {
            if (!mayAdopt || line?.adopt(ring) != true) return false
            homeRing = ring.callId
            adoptedRing = ring
        }
        return true
    }

    /** A ring of the home line's (its own, or one handed to it) that rang its
     *  whole time with no word of its end: the line may be left behind with
     *  the home Wi-Fi. A ring also held from away has its own timer. */
    private fun endUnheard(ring: Ring, graceOver: Boolean = false) {
        if (homeRing != ring.callId || _incoming.value?.callId != ring.callId) return
        if (awayRing?.first == ring.callId) return
        // A press of Answer at the last moment: the house gets time to reply.
        if (answering?.ring?.callId == ring.callId && !graceOver) {
            scope.launch {
                delay(ANSWER_GRACE_MS)
                endUnheard(ring, graceOver = true)
            }
            return
        }
        notifier.cancelRing(ring.callId)
        _incoming.value = null
        if (!answerFailed(ring.callId)) sayMissed(ring.callId, ring.from.label)
    }

    /** True: the person had pressed Answer for [callId] and no reply came. Said
     *  as a call that didn't open, never as one they missed. */
    private fun answerFailed(callId: String): Boolean {
        if (answering?.ring?.callId != callId) return false
        answering = null
        _notice.value = CallsText.AUDIO_FAILED
        missed.first(callId)
        return true
    }

    private fun ringWait(): Long =
        ringWaitMs(maxOf(line?.ringTimeoutSec ?: 0, awayRingSec), CallNotifier.RING_TIMEOUT_MS)

    private fun sayMissed(callId: String, label: String?, reason: String? = null) {
        // Named even when not said, so a later word doesn't say it either.
        if (missed.first(callId) && reason != "answered_elsewhere") notifier.missed(callId, label)
    }

    /** A second call while one rings: the newer one shows. The older one's
     *  notification goes (it could no longer be answered from it) and it is
     *  said as missed; the house still rings the person's other phones. */
    private fun makeWayFor(callId: String) {
        val old = _incoming.value ?: return
        if (old.callId == callId) return
        notifier.cancelRing(old.callId)
        if (awayRing?.first == old.callId) awayRing = null
        if (answering?.ring?.callId != old.callId) sayMissed(old.callId, old.from.label)
    }

    /** The chat's own connection as a [CallLink] to [house] only: requests
     *  go on whatever connection away chat has (never closed here: the chat
     *  owns it), and none once the app is on another house. */
    private fun chatLink(session: com.domovoi.app.away.AwaySession, house: String): CallLink {
        val bound = norm(house)
        return HouseBoundLink(bound, { norm(serverKey()) }) { request ->
            val connection = session.connection()
            // The dial can take a minute: looked at again before anything goes.
            if (norm(serverKey()) != bound) throw java.io.IOException("the app is on another house")
            connection.call(request)
        }
    }

    /**
     * Call [roomId] from away (the app's open screen, a person's press of
     * Call). Null when the call is under way (the call screen shows it),
     * else the line to show.
     */
    fun callRoom(roomId: String, room: String): String? {
        if (!_awayCallsReady.value || !awayCallingShown) return whyNotCall() ?: CallWhy.CHECKING
        if (busy()) return AwayCallText.REASONS.getValue("busy")
        val session = awaySession()
        session.acquire()
        val started = away.call(chatLink(session, serverKey()), roomId, room) {
            session.release()
            ensureRunning()
        }
        if (!started) {
            session.release()
            return AwayCallText.REASONS.getValue("busy")
        }
        // The service, for the microphone while the person leaves the app.
        lastCalled = serverKey() to CallRoom(roomId, room)
        ensureRunning()
        return null
    }

    @Volatile private var lastCalled: Pair<String, CallRoom>? = null

    /** The room this phone last called from away on this house, for the call
     *  screen's "Try again"; null on another house. */
    fun lastCalledRoom(): CallRoom? = lastCalled?.takeIf { norm(it.first) == norm(serverKey()) }?.second

    /** How many screens want it (the header and Chat can both). */
    private val watchers = MutableStateFlow(0)
    private val awayWake = Channel<Unit>(Channel.CONFLATED)

    /**
     * The app is on screen away from home (or Chat is): keep a `call.listen`
     * of its own, so the header knows whether the house can be reached and
     * a room can ring this phone.
     */
    fun setAwayWatch(wanted: Boolean) {
        watchers.update { (it + if (wanted) 1 else -1).coerceAtLeast(0) }
    }

    /** Look again now (a tap on a Call button that couldn't call). */
    fun recheckAway() {
        awayWake.trySend(Unit)
    }

    private suspend fun watchLoop() {
        var job: Job? = null
        var jobServer = ""
        var seenServer: String? = null
        kotlinx.coroutines.flow.combine(watchers, _incoming, prefs.serverUrl) { n, ring, server ->
            Triple(n > 0, ring != null, server)
        }.collect { (wanted, ringing, server) ->
            if (job != null && jobServer != server) {
                job?.cancel()
                job = null
            }
            // Another house: nothing heard of the last one is said of it.
            val house = norm(server)
            forHouse.reset {
                if (seenServer != null && seenServer != house) _awayCallsReady.value = false
                _awayHouse.value = awayHouseFor(seenServer, house, _awayHouse.value)
            }
            seenServer = house
            val running = job?.isActive == true
            val keep = keepAwayListen(wanted, running, ringing)
            if (keep && !running) {
                jobServer = server
                job = scope.launch { listenInApp(server.trim()) }
            } else if (!keep && running) {
                job?.cancel()
                job = null
                if (!_ringWhenAway.value) forHouse.reset { _awayHouse.value = AwayHouse() }
            }
        }
    }

    /**
     * The app's own `call.listen` on away chat's link. Not while the ring
     * service's link is up: that one listens, and a newer listen of the same
     * phone ends the older. A refusal is looked at again, never latched.
     */
    private suspend fun listenInApp(server: String) {
        if (!DirectCallMedia.available || HouseholdLock.roomModeActive || !prefs.holdsAway(norm(server))) return
        val session = awaySession()
        session.acquire()
        var attempt = 0
        var refusals = 0
        var asked = false
        var link: CallLink? = null
        val house = norm(server)
        try {
            while (kotlinx.coroutines.currentCoroutineContext().isActive && serverKey() == server) {
                if (_ringWhenAway.value && awayJob?.isActive == true) {
                    delay(5_000)
                    continue
                }
                // The house said at home that it takes no calls: no Tor for
                // that, until a person taps Call.
                if (houseCalls(server) == 0 && !asked) {
                    forHouse.write(house) { _awayHouse.value = AwayHouse(refused = CallWhy.OFF_AT_HOME) }
                    while (awayWake.tryReceive().isSuccess) Unit
                    awayWake.receive()
                    asked = true
                    forHouse.write(house) { _awayHouse.value = AwayHouse() }
                    continue
                }
                forHouse.write(house) {
                    if (_awayHouse.value.reach == AwayReach.Unknown) _awayHouse.value = AwayHouse(AwayReach.Checking)
                }
                val mine = chatLink(session, server)
                link = mine
                var kept = true
                val end = try {
                    AwayCallClient { mine }.listen(
                        ringOnly = false,
                        onAnswer = {
                            keepListen(server, it).also { ok ->
                                kept = ok
                                readyFrom = null
                            }
                        },
                        onEvent = { onAwayEvent(it, mine, server) },
                    )
                } catch (e: kotlinx.coroutines.CancellationException) {
                    throw e
                } catch (e: Exception) {
                    StreamEnd.Dropped(null)
                }
                forHouse.write(house) { _awayCallsReady.value = false }
                dropAwayRing(mine, handOver = end.replaced)
                val wait = if (!kept) {
                    refusedRetryMs(refusals++)
                } else {
                    noteListenEnd(server, end)
                    when (val next = AwayRingLink.after(end, attempt)) {
                        is AwayRingLink.Next.Stop -> {
                            attempt = 0
                            refusedRetryMs(refusals++)
                        }
                        is AwayRingLink.Next.Reconnect -> {
                            refusals = 0
                            attempt = if (next.afterMs == 0L) 0 else attempt + 1
                            next.afterMs.coerceIn(1_000, IN_APP_RETRY_MS)
                        }
                    }
                }
                while (awayWake.tryReceive().isSuccess) Unit
                withTimeoutOrNull(wait) { awayWake.receive() }
            }
        } finally {
            link?.let { dropAwayRing(it) }
            if (!_ringWhenAway.value) forHouse.write(house) { _awayCallsReady.value = false }
            session.release()
        }
    }

    // ── Rooms to call from away ──────────────────────────────────────────

    /** The rooms a phone away can call, read at home: rooms that can take
     *  calls (a microphone that cancels echo). */
    fun awayRooms(): List<CallRoom> = CallRoom.decode(settings.getString(KEY_ROOMS + norm(serverKey()), null))

    /** As [awayRooms], but null when this phone never learned them. */
    fun learnedRooms(): List<CallRoom>? =
        if (settings.contains(KEY_ROOMS + norm(serverKey()))) awayRooms() else null

    /** Why the header's Call button can't call now, or null to pick a room. */
    fun whyNotCall(): String? = callBlocker(
        phoneCarriesAudio = DirectCallMedia.available,
        setUpForAway = prefs.holdsAway(norm(serverKey())),
        house = _awayHouse.value,
        rooms = learnedRooms(),
        busy = busy(),
    ) ?: CallWhy.CHECKING.takeUnless { _awayCallsReady.value && awayCallingShown }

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
        lateinit var link: AwayRingLink
        // Stopped or replaced, it may still be ending: it says nothing more.
        fun live() = awayLink === link
        link = AwayRingLink(
            open = {
                if (_listening.value) {
                    // Nothing tried: nothing from before is said of the house.
                    synchronized(ringLock) {
                        if (live()) forHouse.write(norm(server)) { _awayHouse.value = AwayHouse() }
                    }
                    throw HomeLineStandDown()
                }
                forHouse.write(norm(server)) {
                    if (_awayHouse.value.reach == AwayReach.Unknown) _awayHouse.value = AwayHouse(AwayReach.Checking)
                }
                val session = awaySession()
                session.acquire()
                val conn = try {
                    session.openSeparate()
                } catch (e: Exception) {
                    session.release()
                    throw e
                }
                OnceCloseLink(AwayConnectionLink(conn)) { session.release() }
            },
            keep = { synchronized(ringLock) { live() && keepListen(server, it).also { readyFrom = link } } },
            onEvent = { ev -> synchronized(ringLock) { if (live()) onAwayEvent(ev, link.link, server) } },
            inCall = ::inCall,
            say = { synchronized(ringLock) { if (live()) _status.value = it } },
            onEnd = {
                synchronized(ringLock) {
                    if (live()) {
                        dropAwayRing(handOver = it.replaced)
                        noteListenEnd(server, it)
                    }
                }
            },
        )
        awayLink = link
        awayJob = scope.launch {
            val line = link.run()
            // Not after [stopAwayLink], which cleaned up then: a newer link's,
            // or another house's, rings and buttons are not this one's.
            synchronized(ringLock) {
                if (live()) {
                    dropAwayRing()
                    _awayCallsReady.value = false
                    if (line.isNotEmpty()) _status.value = line
                }
            }
            // A stop that waited for a call to end: the service goes now.
            if (!mayRunService()) CallRingService.stop(context)
        }
    }

    fun stopAwayLink() {
        val old = synchronized(ringLock) {
            val old = awayLink
            awayLink = null
            awayJob = null
            if (old != null) {
                // Its cleanup is here and now: its job may end only after a
                // call. By its last link, so one that has just ended counts.
                old.lastLink?.let { dropAwayRing(it, handOver = true) }
                // Only the buttons it lit: the app's own listen keeps its own.
                if (readyFrom === old) {
                    readyFrom = null
                    _awayCallsReady.value = false
                }
            }
            old
        }
        old?.stop()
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
    private fun mayRunService(): Boolean =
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
            synchronized(ringLock) {
                silenceAwayRing()
                stopAwayLink()
            }
            endLiveCall()
            _awayHouse.value = AwayHouse()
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
            synchronized(ringLock) {
                silenceAwayRing()
                stopAwayLink()
            }
            endLiveCall()
            CallRingService.stop(context)
            _status.value = CallsText.ROOM_MODE
        }
    }

    /** The network changed: a line waiting to retry tries now. */
    fun networkChanged() {
        wake.trySend(Unit)
        // The line's socket is the old network's, and can sit "listening" for
        // minutes: closed, so that it looks again. Never under a ring or an
        // answer on it.
        if (_listening.value && _incoming.value == null) line?.close()
        awayLink?.wake()
    }

    /** The service is up: run the line until [stopLine]. */
    fun startLine() {
        if (lineJob?.isActive == true) return
        lineJob = scope.launch { lineLoop() }
    }

    /** Android is taking the ring service down. A stop the person or the
     *  app chose has already taken its ring ([stopLine]); one still up was
     *  cut off. */
    fun serviceDestroyed() {
        dropHomeRing(lineEnded = true)
        stopLine()
    }

    fun stopLine() {
        lineJob?.cancel()
        lineJob = null
        line?.close()
        line = null
        _listening.value = false
        // Stopped on purpose (a switch, an unpair, turned off): quietly.
        heldRing = null
        declineWhenBack = null
        answering = null
        dropHomeRing(lineEnded = false)
        awayLink?.wake()
    }

    /** The home line's ring ends with it. A ring from away is not its to take. */
    private fun dropHomeRing(lineEnded: Boolean) {
        // The line that raised it is gone: it can't answer it any more.
        val raised = homeRing
        homeRing = null
        val ring = _incoming.value ?: return
        if (!homeLineClears(ring.callId, raised, awayRing?.first)) return
        notifier.cancelRing(ring.callId)
        _incoming.value = null
        // Lost with the line (the phone left home, another listen took its
        // place, Android took the service): said, never dropped in silence.
        if (lineEnded && !answerFailed(ring.callId)) sayMissed(ring.callId, ring.from.label)
    }

    /** True: the ring stays up while the line reconnects. If the line isn't
     *  back holding it in [RING_HOLD_MS], it is lost and said as missed. */
    private fun holdHomeRing(): Boolean {
        val ring = _incoming.value ?: return false
        if (homeRing != ring.callId || awayRing?.first == ring.callId) return false
        if (answering?.ring?.callId == ring.callId) return false
        // A second drop doesn't start the time over.
        if (heldRing == ring.callId) return true
        heldRing = ring.callId
        holdJob?.cancel()
        holdJob = scope.launch {
            delay(RING_HOLD_MS)
            if (heldRing == ring.callId && _incoming.value?.callId == ring.callId) {
                heldRing = null
                dropHomeRing(lineEnded = true)
            }
        }
        return true
    }

    /** The line is back: it takes its held ring up again. */
    private fun resumeHeldRing() {
        declineWhenBack?.let { said ->
            if (line?.adopt(said) == true) {
                line?.decline(said.callId)
                declineWhenBack = null
            }
        }
        val held = heldRing ?: return
        val ring = _incoming.value?.takeIf { it.callId == held } ?: return
        if (line?.adopt(ring) != true) return
        adoptedRing = ring
        heldRing = null
        holdJob?.cancel()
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
            // The home line lost the house: the away link looks now. Not on
            // each failed try after, which would undo its back-off.
            if (wasListening) awayLink?.wake()
            // A short drop keeps the ring a moment (L6); anything else ends it.
            if (!(end is LineEnd.Dropped && end.code == null && holdHomeRing())) dropHomeRing(lineEnded = true)
            if (end is LineEnd.Dropped && wasListening) attempt = 0
            when (val next = RingLinePolicy.after(end, attempt, reregistered)) {
                is LineNext.Retry -> {
                    if (end is LineEnd.NotHome) _status.value = end.why
                    else if (!wasListening) _status.value = CallsText.LINE_UNREACHABLE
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
        if (_status.value != CallsText.LINE_UNREACHABLE) _status.value = CallsText.CONNECTING
        // The IdentityGate before ANY token goes on this line.
        val pin = provenPin(server) ?: return LineEnd.NotHome(CallsText.NOT_HOME)
        if (!settings.getBoolean(KEY_REGISTERED + norm(server), false)) {
            register(server)?.let { return LineEnd.NotHome(it) }
        }
        val seed = CallProof.unb64url(prefs.ringKeyFor(server), 32) ?: return LineEnd.Refused("no_ring_key")
        val port = corePort(server) ?: return LineEnd.NotHome(CallsText.LINE_UNREACHABLE)
        val url = coreSocketUrl(server, "/v1/calls/listen", port) ?: return LineEnd.NotHome(CallsText.NOT_HOME)
        val m = RingLineMachine(prefs.deviceIdFor(server), pin, seed)
        val client = RingLineClient(api.http, api.wsRequest(url), m) { ev -> handle(ev, server, port) }
        line = client
        return try {
            client.run(scope)
        } finally {
            if (line === client) line = null
        }
    }

    /** The port the house says its core listens on (the drop-in's
     *  `phone-info`, a static answer under any room id), kept for when it
     *  can't be asked. Null: the house named something that isn't a port. */
    private suspend fun corePort(server: String): Int? {
        val key = KEY_PORT + norm(server)
        val info = try {
            api.get("/api/satellites/calls/dropin/phone-info", onlyTo = server) as? kotlinx.serialization.json.JsonObject
        } catch (e: kotlinx.coroutines.CancellationException) {
            throw e
        } catch (e: Exception) {
            null
        }
        if (info == null) return settings.getInt(key, CORE_PORT)
        return advertisedCorePort(info)?.also { settings.edit().putInt(key, it).apply() }
    }

    private fun handle(ev: LineEvent, server: String, port: Int) {
        when (ev) {
            is LineEvent.Send, is LineEvent.Refused -> Unit
            LineEvent.Listening -> {
                wasListening = true
                homeSince = System.nanoTime() / 1_000_000
                _listening.value = true
                _status.value = CallsText.LISTENING
                resumeHeldRing()
            }
            is LineEvent.Rang -> {
                // Already in a call (Domovoi's or the phone network's): busy,
                // as the house asks. Never an answer.
                if (busy()) {
                    line?.decline(ev.ring.callId, busy = true)
                    return
                }
                makeWayFor(ev.ring.callId)
                homeRing = ev.ring.callId
                _incoming.value = ev.ring
                _notice.value = null
                val wait = ringWait()
                notifier.ring(ev.ring, wait)
                scope.launch {
                    delay(wait)
                    endUnheard(ev.ring)
                }
            }
            is LineEvent.Cancelled -> {
                notifier.cancelRing(ev.callId)
                // Over for every line: the away side has nothing left to drop.
                if (awayRing?.first == ev.callId) awayRing = null
                val ring = _incoming.value?.takeIf { it.callId == ev.callId }
                if (answering?.ring?.callId == ev.callId) {
                    // Answer was pressed: a call that didn't open, not a missed one.
                    if (ev.reason != "answered_elsewhere") {
                        answerFailed(ev.callId)
                        if (ring != null) _incoming.value = null
                        return
                    }
                    answering = null
                }
                if (ring != null) {
                    _notice.value = CallsText.cancelled(ev.reason)
                    _incoming.value = null
                }
                sayMissed(ev.callId, ring?.from?.label, ev.reason)
            }
            is LineEvent.Answered -> {
                val a = answering?.takeIf { it.ring.callId == ev.callId } ?: return
                answering = null
                missed.first(ev.callId)
                if (_incoming.value?.callId == ev.callId) _incoming.value = null
                notifier.cancelRing(ev.callId)
                val url = coreSocketUrl(server, ev.audioPath, port)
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
                    // With no call named, only the home line's own ring.
                    if (ev.callId == null) dropHomeRing(lineEnded = false)
                    else if (_incoming.value?.callId == ev.callId) _incoming.value = null
                    answering = null
                    _notice.value = CallsText.answerLost(ev.code)
                    val taken = adoptedRing?.takeIf { it.callId == ev.callId }
                    if (taken != null && ev.code == "not_ringing") sayMissed(taken.callId, taken.from.label)
                }
            }
        }
    }

    /** A person pressed Answer on [callId]. The only way a call is answered. */
    fun answer(callId: String): Boolean {
        val ring = _incoming.value?.takeIf { it.callId == callId } ?: return false
        // One call at a time: the ring stays, to be answered once that ends.
        val dropin = audio.state.value
        if (away.busy || dropin is DropinCallClient.CallState.Connecting || dropin is DropinCallClient.CallState.Live) {
            _notice.value = CallWhy.BUSY
            return false
        }
        // A ring from away is answered on the link it came over.
        awayRing?.takeIf { it.first == callId }?.let { (_, link) ->
            val session = awaySession()
            session.acquire()
            val started = away.answer(link, ring) {
                session.release()
                ensureRunning()
            }
            if (!started) {
                session.release()
                _notice.value = CallWhy.BUSY
                return false
            }
            awayRing = null
            _incoming.value = null
            notifier.cancelRing(callId)
            // Answered here: the house's later cancel isn't a missed call.
            missed.first(callId)
            return true
        }
        // Every way an Answer can't go says why.
        fun refused(): Boolean {
            _notice.value = CallsText.AUDIO_FAILED
            return false
        }
        val l = line ?: return refused()
        val server = serverKey()
        val seed = CallProof.unb64url(prefs.ringKeyFor(server), 32) ?: return refused()
        val pin = prefs.pinForServer(server)?.fingerprint ?: return refused()
        // Held before the frame goes: the house's "answered" may come at once.
        answering = Answering(ring, server, seed, pin)
        if (!l.answer(callId)) {
            answering = null
            return refused()
        }
        return true
    }

    /** A person pressed Decline: the ring ends at once. */
    fun decline(callId: String) {
        // The house still sends its cancel to a phone that said no.
        missed.first(callId)
        if (answering?.ring?.callId == callId) answering = null
        // Declined while the line reconnects: told once it is back.
        if (heldRing == callId) {
            declineWhenBack = _incoming.value?.takeIf { it.callId == callId }
            heldRing = null
        }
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

    private fun endLiveCall() {
        if (away.busy) away.hangUp()
        val s = audio.state.value
        if (s is DropinCallClient.CallState.Connecting || s is DropinCallClient.CallState.Live) audio.hangUp()
    }

    // ── "drop in from this phone" ───────────────────────────────────────

    private val _dropinRoom = MutableStateFlow<String?>(null)
    /** The room this phone last dropped in on, so its screen can find the call again. */
    val dropinRoom: StateFlow<String?> = _dropinRoom

    /** Drop in on [roomId] (a person's press). In the app's scope: the call
     *  outlives the screen that started it. False: already in a call. */
    fun dropIn(roomId: String, roomName: String?): Boolean {
        if (busy()) return false
        audio.reset()
        _dropinRoom.value = roomId
        scope.launch(Dispatchers.Main) { audio.start(roomId, roomName) }
        return true
    }

    /** What the in-call notification says, or null when no call is on. */
    fun liveTitle(): String? = liveCallTitle(audio.state.value, away.state.value)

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

    /** Screens of the app now showing; each has Hang up while a call is on. */
    private val screens = MutableStateFlow(0)

    // Coming back also ends a picker's grace. Here and not at resume: a
    // result arrives before that, and may open a picker of its own.
    fun screenShown() {
        picker.back()
        screens.update { it + 1 }
    }

    fun screenGone() = screens.update { (it - 1).coerceAtLeast(0) }

    private val picker = PickerGrace(SystemClock::elapsedRealtime)

    /** One of the app's screens started something with [action]. */
    fun appStarted(action: String?) = picker.opened(action, screens.value > 0)

    /** The person touched one of the app's screens: it is in front. */
    fun appTouched() = picker.back()

    private fun screenOn(): Boolean =
        (context.getSystemService(Context.POWER_SERVICE) as? PowerManager)?.isInteractive == true

    /** [CallLiveService] is in the foreground with its notification. */
    @Volatile var shadeHeld = false

    // Last, so every state it reads exists.
    init {
        // A call that is on holds the foreground (and its notification),
        // however it began; CallLiveService takes itself down when it ends.
        scope.launch {
            callLive.distinctUntilChanged().collect { live -> if (live) CallLiveService.start(context) }
        }
        scope.launch { watchLoop() }
        // Unpaired ("forget the token"): the call, the ringing line, the away
        // link and the ring service go with the pairing.
        scope.launch {
            var paired = false
            prefs.deviceToken.collect { token ->
                if (!token.isNullOrBlank()) {
                    paired = true
                } else if (paired) {
                    paired = false
                    endLiveCall()
                    stopLine()
                    synchronized(ringLock) {
                        silenceAwayRing()
                        stopAwayLink()
                    }
                    CallRingService.stop(context)
                }
            }
        }
        // A call that is on is seen, or it ends: looked at for as long as it
        // lasts, as the notification can be switched off mid-call.
        scope.launch {
            kotlinx.coroutines.flow.combine(callLive, screens) { live, n -> live to n }
                .distinctUntilChanged()
                .collectLatest { (live, _) ->
                    while (live) {
                        // Grace for a rotation, and for the service to start.
                        delay(UNSEEN_GRACE_MS)
                        if (callUnseen(screens.value, shadeHeld && CallNotifier.canShowLive(context), picker.holds(screenOn()))) {
                            Log.i(TAG, "ending a call nothing could show")
                            endLiveCall()
                        }
                    }
                }
        }
    }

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
        private const val KEY_PORT = CallsSettings.PORT
        private const val HOME_AGAIN_MS = 30_000L
        private const val IN_APP_RETRY_MS = 60_000L
        private const val UNSEEN_GRACE_MS = 1_500L
        private const val ANSWER_GRACE_MS = 15_000L
        private const val RING_HOLD_MS = 10_000L

        /** The core's port when the house names none. */
        const val CORE_PORT = 6370

        private fun norm(server: String) = com.domovoi.app.data.ServerCredentials.normalize(server)

        /**
         * A calls socket's address: the core's [port] on the saved server's
         * OWN host, always (as the drop-in socket: an answer never points
         * the phone anywhere else), [path] checked to be one of the two
         * calls sockets.
         */
        fun coreSocketUrl(server: String, path: String, port: Int = CORE_PORT): String? {
            if (!com.domovoi.app.net.CallSocketRoutes.carries(path)) return null
            val uri = runCatching { URI(server.trim()) }.getOrNull() ?: return null
            val host = uri.host?.takeIf { it.isNotBlank() } ?: return null
            val scheme = if (server.trim().startsWith("https", ignoreCase = true)) "wss" else "ws"
            val h = if (host.contains(':') && !host.startsWith("[")) "[$host]" else host
            if (port !in 1..65535) return null
            return "$scheme://$h:$port$path"
        }
    }
}
