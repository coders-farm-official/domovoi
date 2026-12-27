package com.domovoi.app.roommode

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.media.AudioManager
import android.os.Process
import android.os.SystemClock
import android.util.Log
import androidx.core.content.ContextCompat
import com.domovoi.app.audio.MicArbiter
import com.domovoi.app.audio.MicOwnership
import com.domovoi.app.diagnostics.SpokenLog
import com.domovoi.app.update.AppOffer
import com.domovoi.app.update.AppUpdates
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import okhttp3.OkHttpClient
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString
import java.io.File
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicInteger
import kotlin.math.log10
import kotlin.math.sqrt

/**
 * The room itself: a phone speaking the satellite protocol on
 * `/v1/stream/{room}` the way a Pi does (satellite/client.py), with the
 * Android parts around it. Lives in the foreground service ([RoomService]).
 *
 * Three moving parts:
 *
 * - **The connection** ([connectLoop], a coroutine): wait for Wi-Fi; prove
 *   the core is the pinned one ([RoomIdentity.verifyServer], before EVERY
 *   connect); fetch the listening models; open the socket and send the
 *   hello at once (the core closes a socket with no hello in 5 s); then
 *   either `ready`, or a refusal the screen explains (waiting for approval
 *   with the code, another device owns the room, another device is
 *   waiting under the name). Back off and try again.
 * - **The listening thread** ([listenLoop]): reads 30 ms mic frames for
 *   good, runs the wake word on them, acknowledges a wake (greeting or
 *   chime, and drops what the mic heard under it), streams the capture
 *   with the core's pause hints ([CaptureMachine]), waits for the reply
 *   and its follow-up, and relays the mic during a drop-in.
 * - **The socket's thread** ([onText] / [onAudio]): the core's frames —
 *   speech to the speaker, `end_capture`, volume, music, drop-ins, wake
 *   model pushes, the sound cache.
 */
class RoomEngine(private val context: Context, private val store: RoomStore) : RoomDisplaySource {
    // ── what the room screen shows ──────────────────────────────────────

    sealed class Link {
        data class Offline(val reason: String) : Link()
        data object Connecting : Link()
        /** Parked for approval; [removed] when the core had accepted this
         *  room before (it was removed on the dashboard, or its pairing reset). */
        data class AwaitingApproval(val code: String?, val removed: Boolean = false) : Link()
        data class Rejected(val reason: String) : Link()
        data class Conflict(val reason: String) : Link()
        data object Ready : Link()
    }

    enum class Phase { LISTENING, ACK, CAPTURING, THINKING, SPEAKING, CALL }

    data class Status(
        val link: Link = Link.Connecting,
        val phase: Phase = Phase.LISTENING,
        val muted: Boolean = false,
        val micLive: Boolean = false,
        /** A recorder is open right now (what the mic chip follows). */
        val micOpen: Boolean = false,
        val micBlocked: Boolean = false,
        val wakeReady: Boolean = false,
        /** Why the wake word is not ready (models missing on the server). */
        val wakeProblem: String? = null,
        val peerRoom: String? = null,
        val musicPlaying: Boolean = false,
        /** The app release this core hands out (update/AppUpdate.kt), read
         *  after connecting, at most every few hours; the screen decides. */
        val appOffer: AppOffer? = null,
        /** The room this phone is in, as the server said it (`ready.room`,
         *  the `room` frame; 1.5.0); null before that, or from an older
         *  core. The screen says its name, never its id. */
        val place: RoomProtocol.RoomPlace? = null,
        /** Someone is listening in on this room (a kids' room, 1.6.0): from
         *  a `dropin_start` marked `listen_in` until `dropin_end` or the
         *  socket drops. The screen shows it over everything. */
        val listenIn: ListenIn? = null,
    )

    /** Who is listening in; [listener] null: someone the server didn't name. */
    data class ListenIn(val listener: String?)

    private val _status = MutableStateFlow(Status(muted = store.muted))
    val status: StateFlow<Status> = _status

    private fun update(f: (Status) -> Status) {
        synchronized(_status) { _status.value = f(_status.value) }
    }

    // ── what the room display shows beyond the status (RoomDisplayFeed) ─

    private val _feed = MutableStateFlow<RoomFeed?>(null)
    override val feed: StateFlow<RoomFeed?> = _feed

    override fun control(action: RoomControl): Boolean {
        if (!ready || RoomDisplayFeed.ABILITY !in features) return false
        return send(RoomDisplayFeed.control(action))
    }

    override fun volume(): Int = volume.level()

    override fun setVolume(level: Int): Boolean {
        if (!ready) return false
        volume.set(level)
        return send(RoomProtocol.volumeStatus(volume.level()))
    }

    override suspend fun art(path: String): ByteArray? {
        // A cover or a photo result's thumbnail, on this room's own server,
        // with no credential (the room key goes on no HTTP request).
        if (!RoomDisplayFeed.isImagePath(path)) return null
        val client = http ?: return null
        val core = store.enrolment?.coreUrl?.trimEnd('/') ?: return null
        return withContext(Dispatchers.IO) {
            runCatching { RoomModels.get(client, core + path, limit = MAX_ART_BYTES) }.getOrNull()
        }
    }

    // ── parts ───────────────────────────────────────────────────────────

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val network = RoomNetwork(context)
    private val modelsDir = File(context.filesDir, "room/models")
    private val models = RoomModels(modelsDir, store)
    private val sounds = RoomSounds(File(context.filesDir, "room/sounds"), store)
    private val volume = RoomVolume(context)
    private val audioManager = context.getSystemService(AudioManager::class.java)
    private val speaker = RoomSpeaker(onIdle = { onSpeakerIdle() })
    /** Closes a reply the server never finishes. */
    private val replyWatch = ReplyWatch { SystemClock.elapsedRealtime() }
    private val music = RoomMusic(context, onReady = { send(RoomProtocol.MUSIC_READY) }, onFailed = { u, r, a ->
        if ("music_failed" in features) send(RoomProtocol.musicFailed(u, r, a))
        update { it.copy(musicPlaying = false) }
    })
    private val worker = Executors.newSingleThreadExecutor { r -> Thread(r, "room-worker").apply { isDaemon = true } }
    private val echoCanceller = RoomMic.echoCanceller

    @Volatile private var running = false
    private var lease: MicOwnership.Lease? = null
    private var connectJob: Job? = null
    private var healthJob: Job? = null
    private var listenThread: Thread? = null

    // ── session state (socket thread writes, listening thread reads) ───

    @Volatile private var ws: WebSocket? = null
    @Volatile private var http: OkHttpClient? = null
    @Volatile private var features: Set<String> = emptySet()
    @Volatile private var ready = false
    /** The voice the server renders this room in (`ready.room_voice`; null:
     *  the server's own): whose greeting clips the room mirrors. Not the
     *  phone's own voice (Settings → Voices), which room mode never uses. */
    @Volatile private var roomVoice: String? = null
    @Volatile private var readyAt = 0L
    @Volatile private var downSince = SystemClock.elapsedRealtime()
    private val reconnects = AtomicInteger(0)
    @Volatile private var sessionGen = 0
    @Volatile private var appOfferAt = 0L
    @Volatile private var outcome: ReadyWait? = null
    private var closed: CompletableDeferred<Unit>? = null
    private val checkNow = MutableStateFlow(0)

    // ── turn state ──────────────────────────────────────────────────────

    @Volatile private var phase = Phase.LISTENING
    /** Mute, and the only way a microphone frame reaches the socket. */
    private val gate = MicSendGate(store.muted)
    private val muted: Boolean get() = gate.muted
    private var uttSeq = 0
    @Volatile private var captureUtt: Int? = null
    // One turn per wake word ([WakeClaim]): the claims, whether this room
    // says `claim` (`ready.room`, the `room` frame), and the claim the
    // running capture was sent with.
    private val claims = ClaimBook()
    @Volatile private var roomClaim = false
    @Volatile private var captureClaim: Int? = null
    /** Frame levels just before a wake (the listening thread's own). */
    private val preWake = ArrayDeque<Double>()
    @Volatile private var endCaptureFor: Int? = null
    private val responseStarts = AtomicInteger(0)
    @Volatile private var acceptingAudio = false
    @Volatile private var responseEndSeen = false
    @Volatile private var expectFollowup = false
    @Volatile private var pendingMusic: String? = null
    @Volatile private var inCall = false
    /** The last quiet claim and when it streamed, for a mute after it. */
    @Volatile private var lastQuiet: Pair<Int, Long>? = null
    private val lateMute = WakeClaim.LateMute()
    @Volatile private var forgetCallWake = false
    /** The speaker is on the call's 16 kHz track (not a reply's). */
    @Volatile private var callTrack = false
    @Volatile private var callPeer: String? = null
    @Volatile private var wantModels: RoomModels.Files? = null
    /** The wake word whose model the listening thread has loaded, for the
     *  health frame's `wake_word` (null until one loads, or after a load
     *  failed). */
    @Volatile private var loadedWake: String? = null
    @Volatile private var wakeWord = store.wakeWord
    @Volatile private var wakeThreshold = store.wakeThreshold
    /** How many wake words this phone runs at once (the hello's
     *  `wake_words_max`, by device class: [RoomDevice.wakeWordsMax]). */
    private val wakeWordsMax: Int = RoomDevice.wakeWordsMax(context)
    /** Every word the room was told to listen for, main word first, cut to
     *  [wakeWordsMax] ([WakeWords]). */
    @Volatile private var wakeWords: List<WakeWords.Word> = store.wakeWords.take(wakeWordsMax)
    /** The words the listening thread has loaded (main word first) and the
     *  files they came from; null until a load. */
    @Volatile private var loadedWords: List<String>? = null
    @Volatile private var loadedFiles: RoomModels.Files? = null
    /** What this session's hello said the room listens for: when a load
     *  ends up with other words, the room reconnects to say so. */
    @Volatile private var helloWords: List<String>? = null
    /** The room closed its own session to send a new hello (a changed word
     *  list): the screen says "connecting", not "dropped". */
    @Volatile private var rehello = false
    /** The last turn went wrong (ignored as background talk, cut off at the
     *  length cap, an error, no reply, no server): the next wake waits out
     *  the cooldown ([WakeGate]). Set from either thread, taken once by the
     *  listening thread when it is back to listening. */
    @Volatile private var quietNextWake = false
    /** A `dropin_start` marked `await_ready` waits here for the reply that
     *  announced it; its lock guards the call state ([inCall]). */
    private val dropin = DropinAfterReply(
        // A reply arriving or playing; a call's own track is not one.
        stillPlaying = { replyPlaying() },
        sendReady = { send(RoomProtocol.DROPIN_READY) },
        now = { SystemClock.elapsedRealtime() },
        launch = { work -> scope.launch { work() } },
        pause = { ms -> delay(ms) },
    )

    // health facts
    @Volatile private var lastFrameAt = 0L
    private val framesThisMinute = AtomicInteger(0)
    private val healthSeq = AtomicInteger(0)
    /** The last minute's facts: a battery frame between two minutes reuses
     *  them with the battery's own fields fresh (so mic_fps and the CPU
     *  average stay the minute's). */
    @Volatile private var lastFacts: HealthSample.Facts? = null
    private val batteryReporter = BatteryReporter()
    private var batteryReceiver: BroadcastReceiver? = null
    @Volatile private var batteryRetry = false
    // CPU time since the last sample; the first one averages since the
    // process started.
    private var lastCpu = 0L
    private var lastCpuAt = Process.getStartElapsedRealtime()

    /** Starts the room. False (with the reason on [status]) when the mic
     *  is someone else's or the phone was never enrolled. */
    fun start(): Boolean {
        if (running) return true
        val enrol = store.enrolment
        if (enrol == null || store.pairingToken() == null) {
            update { it.copy(link = Link.Offline("this phone is not set up as a room")) }
            return false
        }
        val l = MicArbiter.tryAcquire(MicOwnership.Owner.ROOM_MODE)
        if (l == null) {
            update { it.copy(link = Link.Offline(MicArbiter.refusal(MicOwnership.Owner.ROOM_MODE) ?: "the microphone is in use")) }
            return false
        }
        lease = l
        running = true
        network.start()
        connectJob = scope.launch {
            // What is already here listens at once, before the server answers
            // (re-hashed off the main thread).
            models.local(wakeSlugs())?.let { if (wantModels == null) wantModels = it }
            connectLoop(enrol)
        }
        healthJob = scope.launch { healthLoop() }
        scope.launch {
            while (running) {
                delay(ReplyWatch.CHECK_EVERY_MS)
                closeStaleReply()
            }
        }
        watchBattery()
        listenThread = Thread({
            Process.setThreadPriority(Process.THREAD_PRIORITY_URGENT_AUDIO)
            listenLoop()
        }, "room-listen").apply { isDaemon = true; start() }
        return true
    }

    fun stop() {
        if (!running) return
        running = false
        // A call still waiting for its announcement never opens now.
        dropin.cancel()
        connectJob?.cancel()
        healthJob?.cancel()
        batteryReceiver?.let { runCatching { context.unregisterReceiver(it) } }
        batteryReceiver = null
        // The lock [dialRoomSocket] stores under: an open socket is closed
        // here, one still opening sees `running` false and is cancelled.
        synchronized(this) {
            runCatching { ws?.close(1000, "room mode stopped") }
            ws = null
        }
        _feed.value = null
        // The microphone is let go below, so nobody listens in any more.
        update { if (it.listenIn != null) it.copy(listenIn = null) else it }
        listenThread?.interrupt()
        listenThread?.join(2_000)
        listenThread = null
        speaker.release()
        music.stop()
        if (inCall) leaveCall()
        network.stop()
        worker.shutdownNow()
        scope.cancel()
        lease?.close()
        lease = null
    }

    fun setMuted(on: Boolean) {
        // The gate is muted before the block runs, so no audio frame is
        // queued behind what the block sends.
        gate.set(on) {
            // A quiet stream (running or over) whose turn may still be running.
            val last = lastQuiet
            lastQuiet = null
            val now = SystemClock.elapsedRealtime()
            lateMute.mute(last?.first, now - (last?.second ?: 0L), now)
                // Sent from here: it only queues on the socket, and the
                // worker may be busy with a download.
                ?.let { frame -> send(frame) }
            // A wake heard in a call and not yet acted on is forgotten.
            forgetCallWake = true
        }
        // Every change, on and off.
        tellMicState()
        store.setMuted(on)
        update { it.copy(muted = on, micLive = if (on) false else it.micLive) }
    }

    /** Mute as it is, to a house that asks ([RoomProtocol.MIC_STATE]). */
    private fun tellMicState() = gate.report { send(RoomProtocol.micState(it)) }

    /** "Check now" while waiting for approval: one retry, at most every 10 s. */
    fun retryNow() {
        checkNow.value = checkNow.value + 1
    }

    // ── the connection ──────────────────────────────────────────────────

    private suspend fun connectLoop(enrol: Enrolment) {
        var backoff = 1_000L
        var lastNudge = checkNow.value
        while (scope.isActive && running) {
            if (network.network.value == null) update { it.copy(link = Link.Offline("waiting for Wi-Fi")) }
            val net = network.awaitNetwork()
            val client = network.client(net)
            http = client
            // While parked, refused or never finished, the screen keeps
            // saying so (and the code) through each retry.
            update { it.copy(link = RoomSessionRules.whileDialing(it.link)) }
            // This round dials one address, and the proof is asked for that
            // address (RoomIdentity.dialBase).
            val dialed = withContext(Dispatchers.IO) {
                runCatching {
                    val e = enrol.copy(coreUrl = RoomIdentity.dialBase(enrol.coreUrl) { host ->
                        net.getAllByName(host).mapNotNull { it.hostAddress }
                    })
                    RoomIdentity.verifyServer(e.coreUrl, e.fingerprint) { url ->
                        RoomModels.get(client, url, limit = 64 * 1024).toString(Charsets.UTF_8)
                    }
                    e
                }
            }
            val identity = dialed
            if (identity.isFailure) {
                val why = (identity.exceptionOrNull() as? RoomIdentity.IdentityException)?.message ?: "the server did not answer"
                Log.w(TAG, "identity: $why")
                update { it.copy(link = Link.Offline(why)) }
                backoff = waitBackoff(backoff, 60_000L)
                continue
            }
            val round = dialed.getOrThrow()
            syncModels(client, round)
            checkAppOffer(client, round)
            when (val result = session(client, round)) {
                "ready" -> {
                    backoff = 1_000L
                    closed?.await()
                    if (rehello) {
                        // Our own close, to say the new word list: at once.
                        rehello = false
                        update { it.copy(link = Link.Connecting) }
                    } else {
                        update { it.copy(link = Link.Offline("the connection to the server dropped")) }
                        delay(backoff)
                    }
                }
                "awaiting_approval", "pairing_rejected", "approval_conflict", "approval_throttled", "satellite_id_mismatch" -> {
                    // Parked or refused: ask again later (RoomSessionRules),
                    // or at once on "check now".
                    lastNudge = waitOrNudge(RoomSessionRules.retryAfterMs(result, backoff), lastNudge)
                }
                "approval_code_invalid" -> {
                    store.renewApprovalCode()
                    delay(1_000)
                }
                else -> {
                    if (result != "closed") Log.w(TAG, "session ended before ready: $result")
                    update { it.copy(link = RoomSessionRules.endedBeforeReady(result)) }
                    backoff = waitBackoff(backoff, RoomSessionRules.RECONNECT_CAP_MS)
                }
            }
        }
    }

    private suspend fun waitBackoff(current: Long, cap: Long): Long {
        delay(current)
        return RoomSessionRules.nextBackoff(current, cap)
    }

    /** Waits [ms], or until "check now" — but never retries within 10 s of
     *  the last attempt (the core's per-source approval budget). */
    private suspend fun waitOrNudge(ms: Long, last: Int): Int {
        val start = SystemClock.elapsedRealtime()
        withTimeoutOrNull(ms) {
            while (checkNow.value == last) delay(250)
        }
        val since = SystemClock.elapsedRealtime() - start
        if (since < NUDGE_FLOOR_MS) delay(NUDGE_FLOOR_MS - since)
        return checkNow.value
    }

    /** One socket: returns "ready" (then [closed] completes at its end), the
     *  refusal / close reason, or [ReadyWait.NO_READY]. */
    private suspend fun session(client: OkHttpClient, enrol: Enrolment): String {
        val token = store.pairingToken() ?: return "no_key"
        val gen = synchronized(this) { ++sessionGen }
        var dialled: WebSocket? = null
        // A server that takes the socket and never says `ready` (the pings
        // are answered) is given up: later frames and callbacks of this
        // socket are ignored, so the session ends once.
        val result = ReadyWait(giveUp = {
            Log.w(TAG, "no ready in ${ReadyWait.READY_DEADLINE_MS / 1000} s: giving this connection up")
            synchronized(this) { ++sessionGen }
            sessionEnded()
            dialled?.cancel()
        })
        val end = CompletableDeferred<Unit>()
        outcome = result
        closed = end
        val words = reportedWords()
        helloWords = words
        // The room the room code asked to join (`in=`), until approved.
        val hello = RoomProtocol.hello(
            enrol.roomId, wakeWord, token, store.approvalCode, echoCanceller,
            wakeWords = words, wakeWordsMax = wakeWordsMax, requestedRoom = store.requestedRoom,
            formFactor = RoomProtocol.formFactor(context.resources.configuration.smallestScreenWidthDp),
        )
        val request = RoomNetwork.streamRequest(RoomProtocol.streamUrl(enrol.coreUrl, enrol.roomId))
        val listener = object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                webSocket.send(hello.toString())
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                if (gen == sessionGen) onText(webSocket, text)
            }

            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                if (gen == sessionGen) onAudio(bytes.toByteArray())
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                if (gen == sessionGen) sessionEnded()
                result.end("closed")
                end.complete(Unit)
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                Log.w(TAG, "socket: ${t.javaClass.simpleName}: ${t.message}")
                if (gen == sessionGen) sessionEnded()
                result.end("failed: ${t.message ?: t.javaClass.simpleName}")
                end.complete(Unit)
            }
        }
        // `ws` is stored before the first frame is handled, so what answers
        // `ready` has a socket to go out on.
        dialled = dialRoomSocket(
            dial = { client.newWebSocket(request, it) },
            listener = listener,
            lock = this,
            wanted = { running && gen == sessionGen },
            keep = { ws = it },
        )
        return result.await()
    }

    private fun onText(socket: WebSocket, text: String) {
        when (val f = RoomProtocol.parse(text)) {
            is RoomProtocol.ServerFrame.Ready -> onReady(f)
            is RoomProtocol.ServerFrame.Error -> onError(f)
            is RoomProtocol.ServerFrame.Room -> onRoom(f)
            is RoomProtocol.ServerFrame.Transcript -> Log.i(TAG, "heard: ${SpokenLog.said(f.text)}")
            is RoomProtocol.ServerFrame.ResponseStart -> onResponseStart(f)
            is RoomProtocol.ServerFrame.ResponseEnd -> onResponseEnd(f)
            is RoomProtocol.ServerFrame.ReplyBeat -> replyWatch.beat()
            is RoomProtocol.ServerFrame.EndCapture -> when {
                f.utt == null && f.claim != null -> claims.onEndCapture(f.claim)
                f.utt != null && f.utt == captureUtt -> endCaptureFor = f.utt
                else -> Unit
            }
            is RoomProtocol.ServerFrame.WakeGrant -> onWakeGrant(f)
            is RoomProtocol.ServerFrame.CaptureKeep -> claims.onKeep(f.claim)
            is RoomProtocol.ServerFrame.SetVolume -> {
                volume.set(f.level)
                send(RoomProtocol.volumeStatus(volume.level()))
            }
            is RoomProtocol.ServerFrame.MusicStart -> onMusicStart(f.streamUrl)
            is RoomProtocol.ServerFrame.MusicStop -> {
                pendingMusic = null
                music.stop()
                update { it.copy(musicPlaying = false) }
            }
            is RoomProtocol.ServerFrame.SoundsChanged -> {
                if (f.saysVoice) roomVoice = f.roomVoice
                background { syncSounds() }
            }
            is RoomProtocol.ServerFrame.SetWakeWord -> background { switchWakeWord(f.slug, f.threshold, f.words) }
            is RoomProtocol.ServerFrame.WakeModelsChanged -> background { refreshModels() }
            is RoomProtocol.ServerFrame.DropinStart -> onDropinStart(f)
            is RoomProtocol.ServerFrame.DropinEnd -> onDropinEnd()
            // Only from a core that said it sends it: anything else is not
            // this room's to show.
            is RoomProtocol.ServerFrame.Display -> when {
                RoomDisplayFeed.ABILITY !in features -> _feed.value = null
                // One sent before the frame on screen: dropped.
                RoomDisplayFeed.newer(_feed.value, f.feed) -> _feed.value = f.feed.copy(receivedAt = SystemClock.elapsedRealtime())
            }
            is RoomProtocol.ServerFrame.Pong -> Unit
            is RoomProtocol.ServerFrame.Other -> Log.d(TAG, "ignored frame ${f.type}")
        }
    }

    private fun onReady(f: RoomProtocol.ServerFrame.Ready) {
        // Too late: this session has just been given up.
        if (outcome?.ready() == false) return
        store.setApprovedOnce()
        // Accepted: the server decides the room from now on, so the room
        // code's `in=` is asked for no more.
        store.clearRequestedRoom()
        val own = store.enrolment?.roomId
        if (f.satelliteId != null && own != null && f.satelliteId != own) {
            Log.w(TAG, "ready names this phone ${f.satelliteId}, not $own")
        }
        f.room?.let { here ->
            store.noteRoom(here)
            update { it.copy(place = here) }
        }
        features = f.features
        replyWatch.beats = f.replyBeats
        roomVoice = f.roomVoice
        roomClaim = f.room?.claim == true
        ready = true
        readyAt = SystemClock.elapsedRealtime()
        reconnects.incrementAndGet()
        update { it.copy(link = Link.Ready) }
        // First of all: until it hears, the house goes by what it last knew.
        tellMicState()
        // A mute this house may not have heard (offline, or a dead socket).
        lateMute.onReady(SystemClock.elapsedRealtime())?.let { send(it) }
        send(RoomProtocol.volumeStatus(volume.level()))
        sendConfigStatus()
        background { syncSounds() }
        // The core hears the battery now, not at the end of the first minute.
        batteryReporter.reset()
        scope.launch { onBattery(RoomDevice.battery(context)) }
    }

    /**
     * The `room` frame (1.5.0): an admin moved this phone to another room,
     * or the room's wake claims changed. The phone stays connected and
     * carries on in [f]'s room: its name on the screen, the rest (wake
     * words, voice, music, the room display) the server sends as for any
     * room. Only a hello that named `satellite_id` gets this frame.
     */
    private fun onRoom(f: RoomProtocol.ServerFrame.Room) {
        val here = f.room ?: return
        val before = _status.value.place
        if (before?.roomId != here.roomId) Log.i(TAG, "moved to another room (${here.roomId})")
        store.noteRoom(here)
        roomClaim = here.claim
        update { it.copy(place = here) }
    }

    /** A grant that comes after the phone failed open and says `quiet` ends
     *  that capture (the core drops it anyway). */
    private fun onWakeGrant(f: RoomProtocol.ServerFrame.WakeGrant) {
        val late = claims.onGrant(f) ?: return
        Log.i(TAG, "wake claim $late answered quiet after failing open")
        val utt = captureUtt
        if (utt != null && captureClaim == late) endCaptureFor = utt
    }

    /** Work off the socket's thread; dropped once the room has stopped. */
    private fun background(work: () -> Unit) {
        runCatching { worker.execute(work) }
    }

    private fun onError(f: RoomProtocol.ServerFrame.Error) {
        val v = RoomSessionRules.verdict(f.reason, f.code, store.approvalCode, store.approvedOnce)
        v.code?.let { store.setApprovalCode(it) }
        v.link?.let { link -> update { it.copy(link = link) } }
        if (f.reason == "satellite_id_mismatch") Log.w(TAG, "server refused this phone's id: ${f.message}")
        if (v.outcome != null) {
            outcome?.end(v.outcome)
            return
        }
        // Any other error during a turn ends it, as a Pi treats it, so the
        // listening thread never waits for a reply that is not coming.
        Log.w(TAG, "server error: ${f.reason} ${f.message}")
        // A turn that went wrong: the next wake waits out the cooldown.
        quietNextWake = true
        replyWatch.end()
        acceptingAudio = false
        speaker.stop()
        responseEndSeen = true
        expectFollowup = false
    }

    private fun onResponseStart(f: RoomProtocol.ServerFrame.ResponseStart) {
        Log.i(TAG, "reply at ${f.sampleRate} Hz")
        responseStarts.incrementAndGet()
        pendingMusic = null
        music.stop()
        callTrack = false
        replyWatch.begin(f.sampleRate) {
            acceptingAudio = true
            responseEndSeen = false
            speaker.begin(f.sampleRate)
        }
        update { it.copy(musicPlaying = false) }
    }

    private fun onResponseEnd(f: RoomProtocol.ServerFrame.ResponseEnd) {
        replyWatch.end()
        // The end of a reply from before the capture now open (an
        // announcement the person spoke over): its audio is over, this
        // turn's wait for its own reply is not (the Pi's `_turn_mark`).
        if (phase == Phase.CAPTURING && responseStarts.get() == captureMark) {
            acceptingAudio = false
            speaker.end()
            return
        }
        acceptingAudio = false
        // Taken for background talk: the next wake waits out the cooldown.
        if (f.ignored) quietNextWake = true
        expectFollowup = f.expectFollowup && !f.interrupted
        responseEndSeen = true
        speaker.end()
    }

    /** The core's audio: a reply's speech while one is on, else the other
     *  room's voice during a drop-in once the call's track is open. */
    private fun onAudio(bytes: ByteArray) {
        if (!inCall && phase != Phase.CAPTURING) {
            replyWatch.reopen { rate ->
                acceptingAudio = true
                responseEndSeen = false
                speaker.begin(rate)
            }
        }
        // In a call the other room's audio would count for a reply.
        if (!inCall) replyWatch.audio()
        if (acceptingAudio || (inCall && callTrack)) speaker.write(bytes)
    }

    /** A reply the server stopped sending is closed: what came of it plays
     *  out, the speaker is let go and the wake word is listened for again.
     *  Nothing is shown or said. */
    private fun closeStaleReply() {
        replyWatch.expire(backlog = !inCall && speaker.backlog) {
            Log.w(TAG, "the server stopped part-way through a reply: listening again")
            acceptingAudio = false
            // A capture open now, or a reply older than the latest capture:
            // that turn's wait is for its own reply, not this one.
            if (phase != Phase.CAPTURING && responseStarts.get() != captureMark) {
                expectFollowup = false
                responseEndSeen = true
            }
            speaker.end()
        }
    }

    private fun onMusicStart(url: String?) {
        if (!RoomProtocol.isStreamUrl(url)) {
            if (url != null && "music_failed" in features) send(RoomProtocol.musicFailed(url, "bad_url", 0))
            return
        }
        pendingMusic = url
        maybeStartMusic()
    }

    /** A held `music_start` plays once the room is idle: no turn, no speech. */
    private fun maybeStartMusic() {
        val url = pendingMusic ?: return
        if (phase != Phase.LISTENING || speaker.active || inCall) return
        val client = http ?: return
        pendingMusic = null
        music.start(url, client)
        update { it.copy(musicPlaying = true) }
    }

    private fun onSpeakerIdle() {
        // A reply in the middle of a call has played out: back to the call.
        if (inCall) {
            speaker.begin(RoomProtocol.SAMPLE_RATE, call = true)
            callTrack = true
            return
        }
        maybeStartMusic()
    }

    private fun onDropinStart(f: RoomProtocol.ServerFrame.DropinStart) {
        // Never open the mic-while-playing on a phone without an echo
        // canceller, whatever the core says (the Pi's defence in depth).
        if (!acceptsDropin(echoCanceller, f.fullDuplex)) {
            dropin.cancel()
            send(RoomProtocol.DROPIN_END)
            return
        }
        // With `await_ready` the reply announcing the call plays out first
        // (at most 8 s), then the call opens and `dropin_ready` goes out;
        // without it the call opens now, as it always did.
        if (f.awaitReady && replyPlaying()) Log.i(TAG, "drop-in: finishing the reply before opening the call")
        // A listen-in is shown from this frame on, before any audio flows,
        // and is never cleared by another call's start: only its end or the
        // socket dropping clears it.
        if (f.listenIn) update { it.copy(listenIn = ListenIn(f.listener)) }
        dropin.start(f.awaitReady) { enterCall(f) }
    }

    private fun replyPlaying(): Boolean = acceptingAudio || (speaker.active && !callTrack)

    /** Opens the call (under [dropin]'s lock). */
    private fun enterCall(f: RoomProtocol.ServerFrame.DropinStart) {
        pendingMusic = null
        music.stop()
        callPeer = f.peerLabel ?: f.peerRoom
        @Suppress("DEPRECATION")
        runCatching {
            audioManager.mode = AudioManager.MODE_IN_COMMUNICATION
            audioManager.isSpeakerphoneOn = true
        }
        inCall = true
        // A reply still playing ("dropping in…") finishes first; the call's
        // track opens when it has ([onSpeakerIdle]).
        if (!speaker.active) {
            speaker.begin(f.sampleRate, call = true)
            callTrack = true
        }
        update { it.copy(phase = Phase.CALL, peerRoom = callPeer, musicPlaying = false) }
    }

    private fun onDropinEnd() {
        update { if (it.listenIn != null) it.copy(listenIn = null) else it }
        synchronized(dropin) {
            // A call still waiting for its announcement is dropped too.
            dropin.cancel()
            if (!inCall) return
            leaveCall()
        }
        // The core's "disconnected" chime came just before this frame.
        speaker.end()
        update { it.copy(peerRoom = null) }
    }

    private fun leaveCall() {
        inCall = false
        callTrack = false
        callPeer = null
        @Suppress("DEPRECATION")
        runCatching {
            audioManager.isSpeakerphoneOn = false
            audioManager.mode = AudioManager.MODE_NORMAL
        }
    }

    private fun sessionEnded() {
        replyWatch.end()
        ws = null
        ready = false
        features = emptySet()
        // A claim waiting for its grant fails open; a quiet stream stops.
        roomClaim = false
        claims.abort()
        // What the server said about this room is not known any more.
        _feed.value = null
        // No socket, no listen-in.
        update { if (it.listenIn != null) it.copy(listenIn = null) else it }
        downSince = SystemClock.elapsedRealtime()
        acceptingAudio = false
        speaker.stop()
        responseEndSeen = true
        expectFollowup = false
        synchronized(dropin) {
            // A call still waiting for its announcement is gone with the session.
            dropin.cancel()
            if (inCall) leaveCall()
        }
        closed?.complete(Unit)
    }

    /** The room's wake settings, so what the core holds for it is what it does. */
    private fun sendConfigStatus() {
        send(RoomProtocol.configStatus(wakeThreshold, WakeGate.PATIENCE_DEFAULT, WakeGate.COOLDOWN_SEC_DEFAULT))
    }

    /** Sends [frame] if a session is up and the core understands it. */
    private fun send(frame: JsonObject): Boolean {
        val socket = ws ?: return false
        if (!RoomProtocol.maySend(frame, features)) return false
        return socket.send(frame.toString())
    }

    /** Only ever called inside [MicSendGate.send]. */
    private fun sendAudio(frame: ShortArray, n: Int): Boolean {
        // Nothing from the microphone before `ready`: a turn that outlives its
        // session must not stream into the next, unfinished one.
        if (!ready) return false
        val socket = ws ?: return false
        val bytes = ByteArray(n * 2)
        for (i in 0 until n) {
            val v = frame[i].toInt()
            bytes[2 * i] = (v and 0xff).toByte()
            bytes[2 * i + 1] = (v shr 8 and 0xff).toByte()
        }
        return socket.send(bytes.toByteString())
    }

    // ── models and sounds ───────────────────────────────────────────────

    private fun syncModels(client: OkHttpClient, enrol: Enrolment) {
        when (val r = models.sync(client, enrol.coreUrl, enrol.fingerprint, wakeSlugs())) {
            is RoomModels.Outcome.Ready -> {
                if (r.skipped.isNotEmpty()) Log.w(TAG, "wake words not on the server (not listening for them): ${r.skipped}")
                if (wantModels?.words != r.files.words || !_status.value.wakeReady) wantModels = r.files
                update { it.copy(wakeProblem = null) }
            }
            is RoomModels.Outcome.Missing -> {
                Log.w(TAG, "models missing on the server: ${r.names}")
                update {
                    it.copy(wakeProblem = "The server has no wake-word models yet (${r.names.joinToString()}). " +
                        "On the dashboard: Settings → Rooms → Prepare a room's SD card → Refresh caches.")
                }
            }
            is RoomModels.Outcome.Failed -> {
                Log.w(TAG, "model sync: ${r.reason}")
                val why = if (r.reason.startsWith("404 ")) {
                    "The server does not hand wake-word models to phones yet: update the Domovoi server."
                } else {
                    "Wake-word models: ${r.reason}"
                }
                if (wantModels == null && !_status.value.wakeReady) update { it.copy(wakeProblem = why) }
            }
        }
    }

    /** The core's public app release ([AppUpdates.CORE_PATH], no credential),
     *  for the room screen's quiet update line: after connecting, then every
     *  [APP_OFFER_EVERY_MS] (a failure: again in [APP_OFFER_RETRY_MS]),
     *  keeping the last answer meanwhile. */
    private fun checkAppOffer(client: OkHttpClient, enrol: Enrolment) {
        val now = SystemClock.elapsedRealtime()
        if (appOfferAt != 0L && now - appOfferAt < APP_OFFER_EVERY_MS) return
        appOfferAt = now
        val offer = runCatching {
            val body = RoomModels.get(client, enrol.coreUrl + AppUpdates.CORE_PATH, limit = 64 * 1024)
            AppUpdates.fromCore(enrol.coreUrl, body.toString(Charsets.UTF_8))
        }.onFailure { Log.i(TAG, "app release check: ${it.message}") }.getOrNull()
        if (offer != null) {
            update { it.copy(appOffer = offer) }
        } else {
            appOfferAt = now - APP_OFFER_EVERY_MS + APP_OFFER_RETRY_MS
        }
    }

    private fun refreshModels() {
        val client = http ?: return
        val enrol = store.enrolment ?: return
        syncModels(client, enrol)
    }

    /**
     * A `set_wake_word`: [slug] is the main word, [threshold] the room's
     * threshold, [words] (1.4.0) the whole list, cut to what this phone
     * runs ([WakeWords.plan]; without it, [slug] alone and any extras are
     * dropped). The models are fetched; once the listening thread has
     * loaded them the room reconnects with a hello naming what loaded
     * ([maybeRehello]).
     */
    private fun switchWakeWord(slug: String?, threshold: Double?, words: List<WakeWords.Word>?) {
        if (!RoomModels.isSlug(slug)) {
            Log.w(TAG, "set_wake_word: refused slug $slug")
            return
        }
        val plan = WakeWords.plan(slug!!, words, wakeWordsMax)
        if (words != null && words.size > plan.size) {
            Log.i(TAG, "set_wake_word: this phone runs $wakeWordsMax word(s); not loading ${words.drop(plan.size).map { it.slug }}")
        }
        store.setWakeWord(slug, threshold, plan)
        wakeWord = slug
        wakeThreshold = store.wakeThreshold
        wakeWords = plan
        // The pushed threshold is the room's one threshold now: say so.
        sendConfigStatus()
        refreshModels()
    }

    /** The slugs the room was told to listen for, main word first. */
    private fun wakeSlugs(): List<String> = wakeWords.map { it.slug }.ifEmpty { listOf(wakeWord) }

    /**
     * The hello's `wake_words`: what the listening thread has loaded; when
     * newer models are waiting to load, those (it takes them on its next
     * frame, and reconnects if a word then fails to load); before any
     * model, the main word alone.
     */
    private fun reportedWords(): List<String> {
        val want = wantModels
        val loaded = loadedWords
        return when {
            want != null && want !== loadedFiles -> want.slugs
            loaded != null -> loaded
            else -> listOf(wakeWord)
        }
    }

    private fun syncSounds() {
        val client = http ?: return
        val enrol = store.enrolment ?: return
        runCatching { sounds.sync(client, enrol.coreUrl, enrol.fingerprint, roomVoice) }
            .onSuccess { if (it > 0) Log.i(TAG, "sound sync: $it clip(s) updated") }
            .onFailure { Log.w(TAG, "sound sync failed (keeping the cached clips): ${it.message}") }
    }

    // ── the listening thread ────────────────────────────────────────────

    /** What the listening thread runs: one wake detector (one front end,
     *  a classifier per word in [slugs], main word first) and the voice
     *  detector. */
    private class Ears(val files: RoomModels.Files, val slugs: List<String>, val wake: WakeDetector, val vad: SileroVad) {
        fun close() {
            runCatching { wake.close() }
            runCatching { vad.close() }
        }
    }

    /**
     * Loads [want]: the front end once, then each word's classifier. The
     * main word failing fails the load (as it always did); an extra word
     * whose model will not load is left out (logged), and the hello then
     * says so ([maybeRehello]).
     */
    private fun loadEars(want: RoomModels.Files): Ears {
        val front = OrtWakeFrontEnd(want.melspectrogram, want.embedding)
        val slugs = ArrayList<String>()
        val classifiers = ArrayList<WakeClassifier>()
        try {
            for ((i, w) in want.words.withIndex()) {
                val c = try {
                    OrtWakeClassifier(w.file)
                } catch (e: Exception) {
                    if (i == 0) throw e
                    Log.w(TAG, "could not load the wake word ${w.slug}: ${e.message}")
                    continue
                }
                slugs += w.slug
                classifiers += c
            }
            val vad = SileroVad(want.vad)
            val detector = try {
                WakeDetector(front, classifiers)
            } catch (e: Exception) {
                vad.close()
                throw e
            }
            return Ears(want, slugs, detector, vad)
        } catch (e: Exception) {
            classifiers.forEach { runCatching { it.close() } }
            runCatching { front.close() }
            throw e
        }
    }

    /**
     * After a load whose words are not what this session's hello said (a
     * pushed list, a word that would not load): close the session, so the
     * next hello names what is running. Only while the room is idle — never
     * in a turn or a call.
     */
    private fun maybeRehello() {
        if (!ready || inCall || speaker.active || phase != Phase.LISTENING) return
        val loaded = loadedWords ?: return
        val said = helloWords ?: return
        if (loaded == said) return
        Log.i(TAG, "wake words now $loaded (the hello said $said): reconnecting to say so")
        helloWords = null
        rehello = true
        runCatching { ws?.close(1000, "wake words changed") }
    }

    @Volatile private var captureMark = 0

    private fun listenLoop() {
        val mic = RoomMic(muted = { muted }, onOpenChanged = { open -> update { it.copy(micOpen = open) } }, mutes = { gate.mutes })
        val frame = ShortArray(RoomProtocol.FRAME_SAMPLES)
        var ears: Ears? = null
        try {
            while (running && !Thread.currentThread().isInterrupted) {
                // New models (first load, a pushed wake word): swapped here,
                // the only thread that uses them.
                val want = wantModels
                if (want != null && want !== ears?.files) {
                    ears?.close()
                    ears = runCatching { loadEars(want) }
                        .onFailure { Log.w(TAG, "could not load the wake word: ${it.message}") }.getOrNull()
                    loadedWake = ears?.files?.wakeKey
                    loadedFiles = want
                    loadedWords = ears?.slugs
                    gates = null
                    ears?.let { if (it.slugs.size > 1) Log.i(TAG, "listening for wake words ${it.slugs}") }
                    update { it.copy(wakeReady = ears != null) }
                }
                maybeRehello()
                if (muted) {
                    if (mic.openAs != null) mic.close()
                    update { it.copy(micLive = false, micBlocked = false) }
                    Thread.sleep(100)
                    continue
                }
                val wantCall = inCall
                if (mic.openAs != wantCall) {
                    val opened = runCatching { mic.open(wantCall) }
                    if (opened.isFailure) {
                        Log.w(TAG, "mic: ${opened.exceptionOrNull()?.message}")
                        update { it.copy(micBlocked = true) }
                        Thread.sleep(2_000)
                        continue
                    }
                }
                // Taken before the read: a Mute while it blocks refuses the frame.
                val mutes = gate.mutes
                val n = mic.read(frame)
                if (n == RoomMic.MUTED) continue
                if (n <= 0) {
                    mic.close()
                    Thread.sleep(500)
                    continue
                }
                lastFrameAt = SystemClock.elapsedRealtime()
                framesThisMinute.incrementAndGet()
                if (_status.value.micBlocked != mic.blocked) update { it.copy(micBlocked = mic.blocked) }
                val e = ears
                if (forgetCallWake) {
                    // Muted since: nothing heard before it counts as a wake.
                    forgetCallWake = false
                    e?.wake?.reset()
                    preWake.clear()
                }
                try {
                    when {
                        inCall -> {
                            val heard = callFrame(frame, n, e, mutes)
                            // Muted while it was being scored: not acted on.
                            if (heard != null && e != null && gate.mutes == mutes) callCommand(mic, frame, e, heard, mutes)
                        }
                        e == null -> idleFrame()
                        // A wake scored across a Mute (undone or not) is none.
                        else -> if (listenFrame(frame, n, e) && gate.mutes == mutes) turn(mic, frame, e, "wake_word", mutes)
                    }
                } catch (ie: InterruptedException) {
                    throw ie
                } catch (ex: Exception) {
                    // A failed step (a model that throws, a socket gone
                    // mid-send) must not take the room down: back to
                    // listening for the wake word.
                    Log.w(TAG, "listening: ${ex.javaClass.simpleName}: ${ex.message}")
                    captureUtt = null
                    setPhase(Phase.LISTENING)
                    update { it.copy(micLive = false) }
                    runCatching { e?.wake?.reset() }
                    Thread.sleep(200)
                }
            }
        } catch (_: InterruptedException) {
        } finally {
            mic.close()
            ears?.close()
        }
    }

    /** A frame with no wake word to run (models not there yet). */
    private fun idleFrame() {
        val p = if (speaker.active) Phase.SPEAKING else Phase.LISTENING
        if (phase != p) setPhase(p)
        maybeStartMusic()
    }

    // The listening thread's own: the wake gates, one per loaded word
    // (rebuilt when the words or a threshold change), and the peak score and
    // word of the wake that opened the next turn.
    private var gates: WakeGates? = null
    private var wakePeak: Float? = null
    private var wakeFired: String? = null

    private fun wakeGates(e: Ears): WakeGates {
        val thresholds = WakeWords.thresholds(e.slugs, wakeWords, wakeThreshold)
        val g = gates
        if (g != null && g.slugs == e.slugs && g.thresholds == thresholds) return g
        return WakeGates(e.slugs, thresholds).also { gates = it }
    }

    /** One frame while listening for the wake word: true on a wake. */
    private fun listenFrame(frame: ShortArray, n: Int, e: Ears): Boolean {
        if (phase != Phase.LISTENING && phase != Phase.SPEAKING) setPhase(Phase.LISTENING)
        // Our own voice (a reply, an announcement) does not wake us.
        if (speaker.active) {
            if (phase != Phase.SPEAKING) setPhase(Phase.SPEAKING)
            preWake.clear()
            return false
        }
        preWake.addLast(dbfs(frame, n))
        while (preWake.size > WakeClaim.PRE_WAKE_FRAMES) preWake.removeFirst()
        val g = wakeGates(e)
        if (phase == Phase.SPEAKING) {
            setPhase(Phase.LISTENING)
            e.wake.reset()
            g.reset()
        }
        // Back to listening after a turn that went wrong: no wake for the
        // cooldown, counted from here (the reply, if any, is over).
        if (quietNextWake) {
            quietNextWake = false
            g.quietFor(SystemClock.elapsedRealtime())
        }
        maybeStartMusic()
        val scores = e.wake.accept(frame, n) ?: return false
        val fired = g.feed(scores, SystemClock.elapsedRealtime()) ?: return false
        wakePeak = g.lastPeak
        wakeFired = g.slugs[fired]
        Log.i(TAG, "wake word %s (peak score %.3f over %d chunk(s); threshold %.2f, %d in a row needed)"
            .format(g.slugs[fired], g.lastPeak ?: scores[fired], g.lastRun, g.thresholds[fired], g.patience))
        return true
    }

    /** A whole turn from the wake: acknowledge, capture, reply, follow-ups. */
    private fun turn(mic: RoomMic, frame: ShortArray, e: Ears, firstTrigger: String, mutesAtWake: Int) {
        val wokeAt = SystemClock.elapsedRealtime()
        // Taken once: a wake's score is about the capture right after it.
        val wakeScore = wakePeak
        val woken = wakeFired
        wakePeak = null
        wakeFired = null
        try {
            // A room with several satellites: claim the wake and wait for
            // the answer (at most 150 ms), holding the chime and the music
            // stop. Only the owner goes on. A phone with no server says so
            // below, as ever.
            var claim: Int? = null
            if (claimsActive()) {
                val (n, decision) = claimWake(woken ?: wakeWord, wakeScore)
                if (decision.role != WakeClaim.Role.OWNER) {
                    quietListen(mic, frame, e, n, decision, mutesAtWake)
                    e.wake.reset()
                    e.vad.reset()
                    // Back to listening after a second.
                    gates?.quietFor(SystemClock.elapsedRealtime(), WakeClaim.COOLDOWN_MS)
                    setPhase(Phase.LISTENING)
                    return
                }
                claim = n
            }
            turnAfterWake(mic, frame, e, firstTrigger, wokeAt, wakeScore, woken, claim, mutesAtWake)
        } finally {
            // Whatever run the gates were in is over with the turn.
            gates?.reset()
            preWake.clear()
        }
    }

    /** This wake is claimed: the core lists `wake_claim` and the room says
     *  `claim`. Otherwise it goes as it always did, with no added delay. */
    private fun claimsActive(): Boolean = ready && roomClaim && WakeClaim.ABILITY in features

    /** Sends `wake_claim` and waits for its grant; no answer is owning the
     *  turn. The mic's buffer keeps what is said meanwhile. */
    private fun claimWake(word: String, score: Float?): Pair<Int, WakeClaim.Decision> {
        val claim = claims.open()
        val floor = WakeClaim.floorDbfs(preWake.toList())
        // Behind a Mute it would tell the house this microphone is open.
        val sent = gate.send(gate.mutes) { send(RoomProtocol.wakeClaim(claim, word, score, floor)) } == MicSend.SENT
        val decision = WakeClaim.decide(claims.await(claim, if (sent) WakeClaim.FAIL_OPEN_MS else 0))
        Log.i(TAG, "wake claim $claim: ${decision.role}" + if (decision.failedOpen && sent) " (no answer in time)" else "")
        return claim to decision
    }

    /**
     * A claim answered `quiet`: no chime, no greeting, no music stop. The
     * command is streamed as heard, at most `stream_ms` of it, or on to this
     * phone's own end of speech once the core keeps it (`capture_keep`);
     * `end_capture` stops it. Then `quiet_end`. Stand down: nothing sent.
     * Mute stops it, and the mic chip is on while it streams.
     */
    private fun quietListen(
        mic: RoomMic,
        frame: ShortArray,
        e: Ears,
        claim: Int,
        decision: WakeClaim.Decision,
        mutesAtWake: Int,
    ) {
        if (decision.role != WakeClaim.Role.QUIET) return
        val rules = CaptureRules()
        val stream = QuietStream(decision.streamFrames, rules.maxFrames, rules.silenceLimit)
        var reason = WakeClaim.STOPPED
        lastQuiet = claim to SystemClock.elapsedRealtime()
        e.vad.reset()
        update { it.copy(micLive = true) }
        try {
            var n = 0
            reason = streamQuiet(
                stream, gate, mutesAtWake,
                goOn = { running && !inCall && !claims.stopped },
                kept = { claims.kept },
                read = {
                    n = mic.read(frame)
                    if (n > 0) {
                        framesThisMinute.incrementAndGet()
                        lastFrameAt = SystemClock.elapsedRealtime()
                    }
                    n
                },
                send = { sendAudio(frame, n) },
                isSpeech = { isSpeech(frame, n, e.vad) },
            )
        } finally {
            claims.endQuiet()
            update { it.copy(micLive = false) }
        }
        reason = WakeClaim.quietReason(inCall, reason)
        send(RoomProtocol.quietEnd(claim, stream.frames, reason))
        Log.i(TAG, "quiet stream $claim ended ($reason) after ${stream.frames} frames")
    }

    private fun turnAfterWake(
        mic: RoomMic,
        frame: ShortArray,
        e: Ears,
        firstTrigger: String,
        wokeAt: Long,
        wakeScore: Float?,
        woken: String?,
        claim: Int?,
        mutesAtWake: Int,
    ) {
        pendingMusic = null
        val musicWas = music.playing
        music.stop()
        update { it.copy(musicPlaying = false) }
        if (!ready) {
            // No server: say so instead of streaming into the void.
            setPhase(Phase.ACK)
            playAndDrop(mic, frame) { sounds.clip("network_issues.mp3")?.let { RoomClips.play(it, 6_000) } ?: RoomClips.chime() }
            // No server: a turn that went wrong.
            quietNextWake = true
            e.wake.reset()
            setPhase(Phase.LISTENING)
            return
        }
        setPhase(Phase.ACK)
        var greeting: File? = null
        playAndDrop(mic, frame) {
            greeting = if (!musicWas) sounds.pickGreeting() else null
            val played = greeting?.let { RoomClips.play(it, 4_000) } ?: false
            if (!played) {
                greeting = null
                RoomClips.chime()
            }
        }
        if (muted || gate.mutes != mutesAtWake) {
            // Muted during the acknowledgement: no capture.
            tellStopped(claim, null)
            e.wake.reset()
            setPhase(Phase.LISTENING)
            return
        }
        val ack = CaptureMachine.ackFields(greeting?.name, ackBeforeCapture = true)
        val wakeMs = (SystemClock.elapsedRealtime() - wokeAt).toInt()
        var first = true
        wakeTurn(
            gate, mutesAtWake,
            goOn = { running },
            capture = { followup ->
                first = false
                // The wake's score and word go with the capture right after
                // it only, never a follow-up.
                capture(
                    mic, frame, e,
                    trigger = if (followup) "followup" else firstTrigger,
                    ack = if (followup) emptyMap() else ack,
                    wakeMs = if (followup) null else wakeMs,
                    preSpeech = if (followup) CaptureRules().followupPreSpeech else null,
                    wakeScore = if (followup) null else wakeScore,
                    wakeWord = if (followup) null else woken,
                    claim = if (followup) null else claim,
                    since = mutesAtWake,
                ) == CaptureOutcome.SENT
            },
            awaitReply = { onFrame -> awaitReply(mic, frame, onFrame) },
            takeFollowup = { expectFollowup.also { expectFollowup = false } },
            tellMuted = { tellStopped(null, null) },
        )
        // Muted, or room mode stopping, before the loop began: no capture
        // closed the claim. A stop must not say `muted` (the core passes a
        // muted turn on to another device).
        if (first) tellStopped(claim, null, WakeClaim.noCaptureReason(gate, mutesAtWake))
        e.wake.reset()
        e.vad.reset()
        setPhase(Phase.LISTENING)
    }

    /** Plays [sound] on the worker while this thread reads and DROPS the
     *  mic, then 210 ms more: nothing said over the acknowledgement is sent. */
    private fun playAndDrop(mic: RoomMic, frame: ShortArray, sound: () -> Unit) {
        val done = CompletableDeferred<Unit>()
        runCatching {
            worker.execute {
                try {
                    sound()
                } finally {
                    done.complete(Unit)
                }
            }
        }.onFailure { done.complete(Unit) }
        val deadline = SystemClock.elapsedRealtime() + 8_000
        while (!done.isCompleted && SystemClock.elapsedRealtime() < deadline && running) {
            if (mic.read(frame) <= 0) Thread.sleep(30)
        }
        repeat(ACK_TAIL_FRAMES) { mic.read(frame) }
    }

    private enum class CaptureOutcome { SENT, ABANDONED, DROPPED, CANCELLED }

    private fun capture(
        mic: RoomMic,
        frame: ShortArray,
        e: Ears,
        trigger: String,
        ack: Map<String, JsonElement>,
        wakeMs: Int?,
        preSpeech: Int?,
        wakeScore: Float? = null,
        wakeWord: String? = null,
        claim: Int? = null,
        calledInCall: Boolean = false,
        /** [MicSendGate.mutes] as the turn began: any Mute since ends it. */
        since: Int = gate.mutes,
    ): CaptureOutcome {
        // Said during a call, or knowing one is about to open ("hang up").
        val startedInCall = calledInCall || dropin.waiting
        val utt = ++uttSeq
        val hints = "speech_pause" in features
        val m = CaptureMachine(utt, CaptureRules(), hints, preSpeech)
        val started = SystemClock.elapsedRealtime()
        fun clock(): Map<String, Int> = mapOf("sat_ms" to (SystemClock.elapsedRealtime() - started).toInt(), "backlog_ms" to 0)
        // Any Mute since the turn began ends this capture, one already undone too.
        val mutes = since
        captureMark = responseStarts.get()
        replyWatch.supersede()
        captureClaim = claim
        captureUtt = utt
        endCaptureFor = null
        // Failed open, then the answer came after all, and it is quiet:
        // another device owns the turn, so nothing is captured. The core
        // holds a quiet stream for this phone, which is closed here. Asked
        // only now: a grant from this line on sees the capture above.
        if (claim != null && claims.revoked(claim)) {
            tellStopped(claim, null)
            captureUtt = null
            return CaptureOutcome.CANCELLED
        }
        responseEndSeen = false
        expectFollowup = false
        e.vad.reset()
        if (muted || gate.mutes != mutes) {
            captureUtt = null
            tellStopped(claim, null)
            return CaptureOutcome.CANCELLED
        }
        if (WakeClaim.cancelledByCall(inCall, startedInCall, serverEnded = false, features)) {
            tellStopped(claim, null, WakeClaim.CALL)
            captureUtt = null
            return CaptureOutcome.CANCELLED
        }
        // Behind a Mute it would tell the house this microphone is open.
        val started = if (!ready) MicSend.FAILED else gate.send(mutes) {
            send(RoomProtocol.utteranceStart(trigger, utt, 0, wakeMs, wakeScore, wakeWord, claim))
        }
        if (started != MicSend.SENT) {
            captureUtt = null
            if (started == MicSend.MUTED) tellStopped(claim, null, WakeClaim.MUTED)
            return if (started == MicSend.MUTED) CaptureOutcome.CANCELLED else CaptureOutcome.DROPPED
        }
        setPhase(Phase.CAPTURING)
        update { it.copy(micLive = true) }
        try {
            while (running) {
                if (endCaptureFor == utt) {
                    m.endNow(ExitReason.SERVER)
                    break
                }
                val n = mic.read(frame)
                if (n == RoomMic.MUTED) {
                    // Muted mid-command: the turn is CANCELLED, never sent
                    // for transcription (no utterance_end). The core drops
                    // the half-heard audio at the next utterance_start.
                    Log.i(TAG, "muted mid-capture: turn cancelled")
                    captureUtt = null
                    tellStopped(claim, utt)
                    return CaptureOutcome.CANCELLED
                }
                if (n <= 0) {
                    m.endNow(ExitReason.SHUTDOWN)
                    break
                }
                // A call opened mid-command: nothing more goes to the turn.
                if (WakeClaim.cancelledByCall(inCall, startedInCall, endCaptureFor == utt, features)) {
                    captureUtt = null
                    tellStopped(claim, utt, WakeClaim.CALL)
                    return CaptureOutcome.CANCELLED
                }
                framesThisMinute.incrementAndGet()
                lastFrameAt = SystemClock.elapsedRealtime()
                val speech = isSpeech(frame, n, e.vad)
                val step = m.onFrame(speech)
                if (step.resumeBefore) send(m.resumePayload(step.resumeFrame, clock()))
                if (step.sendAudio) {
                    when (gate.send(mutes) { sendAudio(frame, n) }) {
                        MicSend.SENT -> Unit
                        // Muted while the read blocked: this frame stays here.
                        MicSend.MUTED -> {
                            Log.i(TAG, "muted mid-capture: turn cancelled")
                            captureUtt = null
                            tellStopped(claim, utt)
                            return CaptureOutcome.CANCELLED
                        }
                        MicSend.FAILED -> {
                            captureUtt = null
                            return CaptureOutcome.DROPPED
                        }
                    }
                }
                if (step.pauseAfter) send(m.pausePayload(ack, clock()))
                if (step.abandoned) {
                    captureUtt = null
                    return CaptureOutcome.ABANDONED
                }
                if (step.end != null) break
            }
            // Speech that never paused (media, most likely): the next wake
            // waits out the cooldown.
            if (m.ended == ExitReason.MAX_LENGTH) quietNextWake = true
            // A call that opened on the last frame.
            if (WakeClaim.cancelledByCall(inCall, startedInCall, m.ended == ExitReason.SERVER, features)) {
                captureUtt = null
                tellStopped(claim, utt, WakeClaim.CALL)
                return CaptureOutcome.CANCELLED
            }
            // A revoked turn (a late `quiet`) goes idle at once: no listening
            // on. Its `utterance_end` still goes, which closes the capture
            // at the core.
            val revoked = claim != null && claims.revoked(claim)
            val afterEnd = if (WakeClaim.listensOn(m.ended, m.speaking, revoked)) {
                listenAfterEnd(mic, frame, e, m)
            } else {
                emptyMap()
            }
            captureUtt = null
            setPhase(Phase.THINKING)
            // A Mute after the last frame (while listening on) cancels too.
            return when (gate.send(mutes) { send(m.endPayload(ack, clock(), afterEnd)) }) {
                MicSend.SENT -> CaptureOutcome.SENT
                MicSend.FAILED -> CaptureOutcome.DROPPED
                MicSend.MUTED -> {
                    tellStopped(claim, utt)
                    CaptureOutcome.CANCELLED
                }
            }
        } finally {
            update { it.copy(micLive = false) }
        }
    }

    /** A capture stopped, or never started, with no `utterance_end`: the
     *  core is told at once ([WakeClaim.stoppedFrame]). */
    private fun tellStopped(claim: Int?, utt: Int?, reason: String = WakeClaim.MUTED) {
        WakeClaim.stoppedFrame(claim, claim != null && claims.revoked(claim), utt, reason)?.let { send(it) }
    }

    /** After the core ended the capture: listen on, sending nothing, for as
     *  long as this phone would have, to report speech that came after. */
    private fun listenAfterEnd(mic: RoomMic, frame: ShortArray, e: Ears, m: CaptureMachine): Map<String, Int> {
        val budget = m.listenAfterEndBudget()
        var listened = 0
        while (listened < budget && running) {
            if (responseStarts.get() != captureMark && speaker.active) break
            if (mic.read(frame) <= 0) break
            listened += 1
            if (isSpeech(frame, frame.size, e.vad)) {
                val ms = listened * RoomProtocol.FRAME_MS
                return mapOf("voiced_after_end_ms" to ms, "listened_after_end_ms" to ms)
            }
        }
        return mapOf("voiced_after_end_ms" to 0, "listened_after_end_ms" to listened * RoomProtocol.FRAME_MS)
    }

    /** Waits for the reply (reading and dropping the mic meanwhile): true
     *  when it ended normally. [onFrame] runs once per pass. */
    private fun awaitReply(mic: RoomMic, frame: ShortArray, onFrame: () -> Unit = {}): Boolean {
        val deadline = SystemClock.elapsedRealtime() + REPLY_TIMEOUT_MS
        while (running && SystemClock.elapsedRealtime() < deadline) {
            onFrame()
            if (responseEndSeen && (!speaker.active || inCall)) return true
            if (!ready) return false
            if (speaker.active && phase != Phase.SPEAKING) setPhase(Phase.SPEAKING)
            if (mic.read(frame) <= 0) Thread.sleep(30)
        }
        // No reply: the next wake waits out the cooldown.
        if (running) quietNextWake = true
        return false
    }

    /** A wake word heard during a drop-in: which word, and its score. */
    private data class Heard(val slug: String, val score: Float)

    /** One frame of a drop-in: relayed as it is. The wake word heard
     *  ("hey jarvis, hang up"; any of the room's words), else null. One
     *  chunk over the word's threshold is enough here, as on a Pi: the wake
     *  gate's patience and cooldown are the main wake loop's only. */
    private fun callFrame(frame: ShortArray, n: Int, e: Ears?, mutes: Int): Heard? {
        if (phase != Phase.CALL) setPhase(Phase.CALL)
        // Muted while the read blocked: not relayed, and no wake word in it.
        if (gate.send(mutes) { sendAudio(frame, n) } == MicSend.MUTED) return null
        update { if (!it.micLive) it.copy(micLive = true) else it }
        if (e == null) return null
        val scores = e.wake.accept(frame, n) ?: return null
        val g = wakeGates(e)
        val i = g.hit(scores) ?: return null
        return Heard(g.slugs[i], scores[i])
    }

    /** A command in the middle of a call: framed as a turn, so the core
     *  transcribes it instead of relaying it; the call goes on after. */
    private fun callCommand(mic: RoomMic, frame: ShortArray, e: Ears, heard: Heard, mutes: Int) {
        val outcome = capture(mic, frame, e, "wake_word", CaptureMachine.ackFields(null, false), 0, null, heard.score, heard.slug, calledInCall = true, since = mutes)
        if (outcome == CaptureOutcome.SENT) awaitReply(mic, frame)
        e.wake.reset()
        if (inCall) setPhase(Phase.CALL) else setPhase(Phase.LISTENING)
    }

    private fun isSpeech(frame: ShortArray, n: Int, vad: SileroVad): Boolean {
        if (dbfs(frame, n) < SPEECH_FLOOR_DBFS) {
            vad.probability(frame, n) // keep its state moving
            return false
        }
        return vad.probability(frame, n) >= VAD_THRESHOLD
    }

    private fun setPhase(p: Phase) {
        phase = p
        update { if (it.phase != p) it.copy(phase = p) else it }
    }

    // ── health ──────────────────────────────────────────────────────────

    private suspend fun healthLoop() {
        while (scope.isActive && running) {
            delay(HEALTH_INTERVAL_MS)
            // A room stays connected for days: the release check rides this tick (it waits its hours).
            if (ready) http?.let { c -> store.enrolment?.let { e -> checkAppOffer(c, e) } }
            if (!ready || "health" !in features) continue
            runCatching {
                val f = healthFacts()
                lastFacts = f
                if (send(HealthSample.build(f))) batteryReporter.sent(batteryOf(f), SystemClock.elapsedRealtime())
            }
        }
    }

    // ── battery (domovoi/room_battery.py warns at 20 % and 10 %) ────────

    /** Android's battery broadcast, no permission needed: the charger going
     *  on or off, or the level moving 5 %, sends a frame between minutes. */
    private fun watchBattery() {
        val r = object : BroadcastReceiver() {
            override fun onReceive(c: Context?, intent: Intent?) {
                if (intent?.action != Intent.ACTION_BATTERY_CHANGED) return
                val b = RoomDevice.battery(intent, capacity())
                // Not the room worker: a model download there must not hold it up.
                scope.launch { onBattery(b) }
            }
        }
        batteryReceiver = r
        runCatching {
            ContextCompat.registerReceiver(context, r, IntentFilter(Intent.ACTION_BATTERY_CHANGED), ContextCompat.RECEIVER_NOT_EXPORTED)
        }.onFailure { Log.w(TAG, "battery broadcast: ${it.message}"); batteryReceiver = null }
    }

    private fun capacity(): Int? = runCatching {
        context.getSystemService(android.os.BatteryManager::class.java)
            ?.getIntProperty(android.os.BatteryManager.BATTERY_PROPERTY_CAPACITY)
    }.getOrNull()

    private fun onBattery(b: RoomDevice.Battery) {
        if (!running || !ready || "health" !in features) return
        // One decision at a time: two broadcasts landing together send once.
        synchronized(batteryReporter) {
            val now = SystemClock.elapsedRealtime()
            val wait = batteryReporter.decide(b, now) ?: return
            if (wait == 0L) {
                sendBattery(b, now)
            } else if (!batteryRetry) {
                // Inside the gap: look again when it ends (one look pending).
                batteryRetry = true
                scope.launch {
                    delay(wait)
                    batteryRetry = false
                    onBattery(RoomDevice.battery(context))
                }
            }
        }
    }

    private fun sendBattery(b: RoomDevice.Battery, now: Long) {
        runCatching {
            val base = lastFacts ?: healthFacts().also { lastFacts = it }
            val f = base.copy(
                seq = healthSeq.incrementAndGet(),
                ts = System.currentTimeMillis() / 1000.0,
                batteryPercent = b.percent,
                batteryCharging = b.charging,
                onPower = b.onPower,
                plugged = b.plugged,
                tempC = b.tempC ?: base.tempC,
                // Now, not as it was a minute ago.
                micExpected = !muted,
            )
            if (send(HealthSample.build(f))) batteryReporter.sent(b, now)
        }
    }

    private fun batteryOf(f: HealthSample.Facts) =
        RoomDevice.Battery(f.batteryPercent, f.batteryCharging, f.onPower, f.tempC, f.plugged)

    private fun healthFacts(): HealthSample.Facts {
        val now = SystemClock.elapsedRealtime()
        val cpu = Process.getElapsedCpuTime()
        val cpuPct = (cpu - lastCpu) * 100.0 / maxOf(1L, now - lastCpuAt)
        lastCpu = cpu
        lastCpuAt = now
        val battery = RoomDevice.battery(context)
        val wifi = RoomDevice.wifi(context)
        val frames = framesThisMinute.getAndSet(0)
        return HealthSample.Facts(
            seq = healthSeq.incrementAndGet(),
            ts = System.currentTimeMillis() / 1000.0,
            rssKb = RoomDevice.rssKb(),
            cpuPct = cpuPct,
            tempC = battery.tempC,
            uptimeS = now / 1000,
            procUptimeS = (now - Process.getStartElapsedRealtime()) / 1000,
            coreOk = ready,
            micExpected = !muted,
            micFps = frames * 1000.0 / HEALTH_INTERVAL_MS,
            idle = phase == Phase.LISTENING,
            wsUp = ready,
            wsDownForS = if (ready) 0 else (now - downSince) / 1000,
            reconnects = maxOf(0, reconnects.get() - 1),
            wifiRxMbits = wifi.linkMbps?.toDouble(),
            wifiSsid = null,
            wifiSignalDbm = wifi.rssi,
            batteryPercent = battery.percent,
            batteryCharging = battery.charging,
            onPower = battery.onPower,
            plugged = battery.plugged,
            micBlocked = _status.value.micBlocked,
            wakeLoopAgeS = if (lastFrameAt > 0) (now - lastFrameAt) / 1000.0 else null,
            threads = RoomDevice.threads(),
            wakeWord = loadedWake,
        )
    }

    companion object {
        private const val TAG = "RoomEngine"
        /** A cover is a thumbnail: anything bigger is not drawn. */
        const val MAX_ART_BYTES = 2L * 1024 * 1024
        const val NUDGE_FLOOR_MS = 10_000L
        const val REPLY_TIMEOUT_MS = 60_000L
        const val HEALTH_INTERVAL_MS = 60_000L
        /** How often the room asks its core which app release it offers. */
        const val APP_OFFER_EVERY_MS = 6 * 60 * 60_000L
        const val APP_OFFER_RETRY_MS = 30 * 60_000L
        /** 210 ms of mic dropped after the acknowledgement (the Pi's tail). */
        const val ACK_TAIL_FRAMES = 7
        /** Quieter than this is never speech, whatever the detector says. */
        const val SPEECH_FLOOR_DBFS = -55.0
        const val VAD_THRESHOLD = 0.5f

        /** A drop-in is taken only on a phone with an echo canceller, and
         *  only when the core says the call is full duplex. */
        fun acceptsDropin(echoCanceller: Boolean, fullDuplex: Boolean): Boolean = echoCanceller && fullDuplex

        fun dbfs(frame: ShortArray, n: Int): Double {
            if (n <= 0) return -120.0
            var sum = 0.0
            for (i in 0 until n) {
                val s = frame[i] / 32768.0
                sum += s * s
            }
            val rms = sqrt(sum / n)
            return if (rms <= 0.0) -120.0 else 20 * log10(rms)
        }
    }
}

/**
 * A wake word's captures and replies: the first capture, then one follow-up
 * for each reply that asks for it. A Mute at any time since [since]
 * ([MicSendGate.mutes] at the wake), one already undone included, ends the
 * turn: no further capture opens without a new wake word. [capture] is true
 * when its `utterance_end` went (it tells the core itself of a Mute that
 * stops it); [awaitReply] is true when the reply ended normally; [tellMuted]
 * runs once for a Mute after a capture was sent, as soon as it is seen.
 * Outside the engine so it runs without a phone.
 */
internal fun wakeTurn(
    gate: MicSendGate,
    since: Int,
    goOn: () -> Boolean,
    capture: (followup: Boolean) -> Boolean,
    awaitReply: (onFrame: () -> Unit) -> Boolean,
    takeFollowup: () -> Boolean,
    tellMuted: () -> Unit,
) {
    fun mutedSince() = gate.muted || gate.mutes != since
    var told = false
    fun tellIfMuted() {
        if (!told && mutedSince()) {
            told = true
            tellMuted()
        }
    }
    var followup = false
    while (goOn()) {
        if (mutedSince()) {
            // Before the first capture, the caller says why there was none.
            if (followup) tellIfMuted()
            break
        }
        if (!capture(followup)) break
        val replied = awaitReply(::tellIfMuted)
        tellIfMuted()
        if (!replied || !takeFollowup()) break
        followup = true
    }
}

/**
 * A quiet stream's read-and-send loop: why it ended (`quiet_end`'s reason,
 * before [WakeClaim.quietReason]). Outside the engine so it runs without a
 * phone. [since] is [MicSendGate.mutes] as it was at the wake, so a Mute at
 * any point after it sends nothing more.
 */
internal fun streamQuiet(
    stream: QuietStream,
    gate: MicSendGate,
    since: Int,
    goOn: () -> Boolean,
    kept: () -> Boolean,
    read: () -> Int,
    send: () -> Boolean,
    isSpeech: () -> Boolean,
): String {
    while (goOn()) {
        stream.due(kept())?.let { return it }
        val n = read()
        // Muted, or the mic failed.
        if (n <= 0) return WakeClaim.micStopReason(n == RoomMic.MUTED)
        when (gate.send(since, send)) {
            MicSend.SENT -> Unit
            MicSend.MUTED -> return WakeClaim.MUTED
            MicSend.FAILED -> break
        }
        stream.sent(isSpeech(), kept())?.let { return it }
    }
    return WakeClaim.STOPPED
}
