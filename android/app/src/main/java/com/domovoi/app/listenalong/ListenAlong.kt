package com.domovoi.app.listenalong

import android.os.SystemClock
import android.util.Log
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.io.IOException

/** Where listening along stands. */
sealed interface ListenState {
    /** Not listening. */
    data object Off : ListenState

    /** Asked to join [room]; the house hasn't answered yet. */
    data class Joining(val room: String) : ListenState

    /**
     * Listening along with [room] (the room tapped), whose music comes from
     * [hostRoom]'s player (the room itself, or its shared queue's host):
     * [streamUrl] plays here. [state] is the house's `play` / `pause`;
     * [reconnecting] while the stream is being opened again after a drop.
     */
    data class On(
        val room: String,
        val hostRoom: String,
        val streamUrl: String,
        val state: String,
        val listeners: List<ListenerRow> = emptyList(),
        val title: String? = null,
        val artist: String? = null,
        val elapsedSec: Double? = null,
        val durationSec: Double? = null,
        val reconnecting: Boolean = false,
        /** Where the room's song is as the phone hears it, for the lyrics. */
        val heard: HeardReading? = null,
    ) : ListenState {
        val playing: Boolean get() = state == "play"
    }
}

/** The bar's words. Shared with the iPhone app (MUSIC-BRIEF §3). */
object ListenText {
    fun bar(room: String) = "Listening along with $room"
    fun joining(room: String) = "Joining $room…"
    const val JOIN = "Listen along"
    fun joinLabel(room: String) = "Listen along with $room"
    const val LEAVE = "Leave"
    const val RECONNECTING = "Reconnecting…"
    const val LYRICS = "Lyrics"
}

/** What plays the stream (an ExoPlayer in the app, [ExoListenEngine]). */
interface ListenEngine {
    /** Play [url] now, from its live edge (a new URL replaces the old). */
    fun play(url: String)
    fun stop()
    /** How far ahead of what is heard the stream is buffered, ms: this
     *  phone's share of the lag behind the rooms (logged each heartbeat);
     *  null when unknown. */
    fun aheadMs(): Long? = null
    /** Told when the stream drops ([onDropped]) and when it plays again. */
    var events: Events?

    interface Events {
        fun onDropped()
        fun onPlaying()
    }
}

/**
 * Listening along (1.5.0; LISTEN-ALONG.md, core-0082/0083/0084/0095/0096).
 *
 * - [join] asks the house, then plays the room's live stream here. It
 *   stops the phone's own music first ([Host.handOver]: the phone's player
 *   pauses, and a cast is let go of, its room playing on). The rule both
 *   apps follow: the phone is never listening along and playing (or
 *   casting) its own queue at once. Joining stops the phone's own; the
 *   phone's own starting ([ownPlaybackStarted]) leaves.
 * - A heartbeat every `heartbeat_sec` (15 s) while listening, in the
 *   background too (the media service keeps the process up). Its answers:
 *   still listening with another `stream_url` switches to it (the music
 *   moved rooms); `listening: false` stops and says the house's sentence;
 *   `not_listening` (expired, or the core restarted) re-joins silently,
 *   once, and says the sentence only if that fails.
 * - A dropped stream is opened again, after 1, 2, 4, then 8 s, for as long
 *   as the house says the phone is listening.
 * - Pause, resume, skip and previous act on the HOST room (the whole
 *   shared queue, every room hears them, the owner's choice). There is no
 *   stop: [leave] is this phone's stop, and changes nothing in any room.
 *
 * Decisions go by `code` and `reason`, never by the message text.
 */
class ListenAlong(
    val api: ListenAlongApi,
    private val deviceId: () -> String,
    private val scope: CoroutineScope,
    private val engine: ListenEngine,
    private val host: Host,
    /** The heartbeat's period for the house's `heartbeat_sec` (tests shorten it). */
    private val heartbeatMs: (Int) -> Long = { it * 1000L },
    /** How often the bar's title and progress are read while listening. */
    private val nowPlayingMs: Long = NOW_PLAYING_MS,
    private val reconnectMs: List<Long> = RECONNECT_MS,
    private val log: (String) -> Unit = { runCatching { Log.i(TAG, it) } },
    /** The clock the lyrics run on ([SystemClock.elapsedRealtime]). */
    private val clock: () -> Long = { SystemClock.elapsedRealtime() },
) {
    /** The phone's own player, as listening along needs it. */
    interface Host {
        /** Stop the phone's own music before listening: pause its player
         *  and let go of a cast (the room plays on, nothing is sent to it).
         *  Start the media service, so the stream plays on in the background. */
        fun handOver()
    }

    private val _state = MutableStateFlow<ListenState>(ListenState.Off)
    val state: StateFlow<ListenState> = _state

    /** Sentences for the person (the house's own, as sent): a refused join,
     *  the music stopping or ending. The shell toasts them. */
    private val _notices = MutableSharedFlow<String>(extraBufferCapacity = 8)
    val notices: SharedFlow<String> = _notices

    private val lock = Mutex()
    private var heartbeat: Job? = null
    private var poll: Job? = null
    private var reconnect: Job? = null
    private val lag = HeardLag()

    /** A silent re-join after `not_listening` was tried in this session. */
    private var rejoined = false

    /** Bumped by every join and leave: work for an older one stops. */
    @Volatile private var generation = 0

    val listening: Boolean get() = _state.value is ListenState.On || _state.value is ListenState.Joining

    init {
        engine.events = object : ListenEngine.Events {
            override fun onDropped() = streamDropped()
            override fun onPlaying() {
                reconnect?.cancel()
                reconnect = null
                update { it.copy(reconnecting = false) }
            }
        }
    }

    /**
     * Join [room]: null when listening began, else the sentence to show (the
     * house's refusal as sent, or a plain line). Joining another room while
     * listening moves this phone there.
     */
    suspend fun join(room: String): String? = lock.withLock {
        val before = _state.value
        val gen = generation
        // While listening elsewhere the bar stays as it is until the house
        // has moved this phone (a refused move leaves it listening there).
        if (before !is ListenState.On) _state.value = ListenState.Joining(room)
        val answer = try {
            // Listening already: a move inside the session, on its house.
            api.join(room, deviceId(), stay = before is ListenState.On)
        } catch (e: CancellationException) {
            throw e
        } catch (e: ListenRefused) {
            log("join refused: ${e.code ?: e.status}")
            if (gen == generation && before !is ListenState.On) _state.value = ListenState.Off
            return@withLock e.message
        } catch (e: IOException) {
            log("join failed: no answer")
            if (gen == generation && before !is ListenState.On) _state.value = ListenState.Off
            return@withLock joinFailedText(room)
        }
        if (gen != generation) {
            // Left (or dropped) while the house was answering: it has this
            // phone as a listener now, so say leave.
            val id = deviceId()
            scope.launch { runCatching { api.leave(id) } }
            return@withLock null
        }
        rejoined = false
        start(room, answer, ++generation)
        null
    }

    /** Leave: this phone stops; the rooms play on. */
    fun leave() {
        if (_state.value == ListenState.Off) return
        generation++
        stopHere()
        val id = deviceId()
        scope.launch {
            // Nothing to undo if the house doesn't hear it: it drops a
            // listener with no heartbeat within 60 s.
            runCatching { api.leave(id) }.onFailure { log("leave: ${(it as? ListenRefused)?.code ?: it.javaClass.simpleName}") }
        }
    }

    /**
     * Stop here without a word to the house: the app moved to another
     * server, or the house went out of reach (the stream is a LAN address).
     * The house drops the listener once its heartbeats stop.
     */
    fun drop() {
        if (_state.value == ListenState.Off) return
        generation++
        stopHere()
    }

    /** The phone's own player started (or a cast did): leave (the rule). */
    fun ownPlaybackStarted() {
        if (listening) leave()
    }

    /** Pause, resume, skip or previous, on the host room: every room of the
     *  shared queue hears it. Null when sent, else the sentence to show. */
    suspend fun control(action: String): String? {
        val on = _state.value as? ListenState.On ?: return null
        return try {
            api.control(action, on.hostRoom)
            when (action) {
                "pause" -> update { it.copy(state = "pause") }
                "resume" -> update { it.copy(state = "play") }
            }
            null
        } catch (e: CancellationException) {
            throw e
        } catch (e: ListenRefused) {
            e.message
        } catch (e: IOException) {
            "That didn't reach ${on.hostRoom}. Try again."
        }
    }

    // ---- the session ----------------------------------------------------------

    private fun start(room: String, answer: ListenAnswer, gen: Int) {
        val url = answer.streamUrl
        val hostRoom = answer.hostRoom ?: room
        // No stream, or not one of the house's (R7-APP-2): a failed join.
        if (url == null || !playable(url)) {
            stopHere()
            _notices.tryEmit(joinFailedText(room))
            return
        }
        host.handOver()
        lag.reset()
        _state.value = ListenState.On(
            room = room,
            hostRoom = hostRoom,
            streamUrl = url,
            state = answer.state ?: "play",
            listeners = answer.listeners,
        )
        engine.play(url)
        startHeartbeat(answer.heartbeatSec, gen)
        startPoll(gen)
    }

    private fun startHeartbeat(sec: Int, gen: Int) {
        heartbeat?.cancel()
        heartbeat = scope.launch {
            var period = sec.coerceAtLeast(1)
            while (isActive && gen == generation) {
                delay(heartbeatMs(period))
                if (gen != generation) return@launch
                val answer = try {
                    api.heartbeat(deviceId())
                } catch (e: CancellationException) {
                    throw e
                } catch (e: ListenRefused) {
                    if (e.tokenRefused) {
                        // The household token was rotated: nothing here
                        // will be heard again.
                        if (gen == generation) end(e.message ?: "")
                        return@launch
                    }
                    continue
                } catch (e: IOException) {
                    // No answer (a Wi-Fi blip): keep the music and try again.
                    // A long silence ends at the house, which then answers
                    // not_listening, and the phone re-joins.
                    continue
                }
                if (gen != generation) return@launch
                engine.aheadMs()?.let { log("stream buffered ${it} ms ahead") }
                period = answer.heartbeatSec.coerceAtLeast(1)
                heard(answer, gen)
            }
        }
    }

    private suspend fun heard(answer: ListenAnswer, gen: Int) {
        if (answer.listening == true) {
            val url = answer.streamUrl?.takeIf { it.isNotBlank() }
            val before = _state.value as? ListenState.On ?: return
            val moved = url != null && url != before.streamUrl
            if (url != null && moved && !playable(url)) {
                // Not one of the house's streams (R7-APP-2): taken as a
                // heartbeat with no answer, so the music here plays on as
                // it was and nothing of this answer is kept.
                return
            }
            update {
                val host = answer.hostRoom ?: it.hostRoom
                it.copy(
                    hostRoom = host,
                    streamUrl = url ?: it.streamUrl,
                    state = answer.state ?: it.state,
                    listeners = answer.listeners,
                    // Another room's player now: its song isn't known yet.
                    heard = it.heard.takeIf { _ -> host == it.hostRoom && !moved },
                )
            }
            // The music moved to another room's player (a hand-off): play
            // that one's stream.
            if (moved) {
                log("hand-off to another room's stream")
                lag.reset()
                engine.play(url!!)
            }
            return
        }
        val reason = answer.reason
        log("heartbeat: not listening (${reason ?: "?"})")
        if (reason == ListenAlongApi.REASON_NOT_LISTENING && !rejoined) {
            // Expired (or the core restarted without it): once, silently,
            // if the room still plays. The join itself says whether it does.
            rejoined = true
            val room = (_state.value as? ListenState.On)?.room
            if (room != null) {
                // On the pinned house only: refused if the app moved.
                val again = runCatching { api.join(room, deviceId(), stay = true) }.getOrNull()
                if (gen != generation) return
                // A re-join whose stream isn't the house's failed like one
                // with no stream at all.
                val againUrl = again?.streamUrl?.takeIf { it.isNotBlank() && playable(it) }
                if (again != null && againUrl != null) {
                    val before = _state.value as? ListenState.On ?: return
                    update {
                        val host = again.hostRoom ?: it.hostRoom
                        it.copy(
                            hostRoom = host,
                            streamUrl = againUrl,
                            state = again.state ?: it.state,
                            listeners = again.listeners,
                            heard = it.heard.takeIf { _ -> host == it.hostRoom && againUrl == it.streamUrl },
                        )
                    }
                    if (againUrl != before.streamUrl) {
                        lag.reset()
                        engine.play(againUrl)
                    }
                    return
                }
            }
        }
        end(answer.message?.takeIf { it.isNotBlank() } ?: "This phone isn't listening along any more.")
    }

    /** Whether [url] may play here: the one check ([isHouseStream]) against
     *  the house the listening is pinned to. Every URL the player is given
     *  passed it (a reconnect replays the state's, which did). */
    private fun playable(url: String): Boolean =
        isHouseStream(url, api.pinned).also { if (!it) log("stream refused: not the house's") }

    /** The house ended it: stop here and say its sentence. */
    private fun end(message: String) {
        generation++
        stopHere()
        if (message.isNotBlank()) _notices.tryEmit(message)
    }

    private fun startPoll(gen: Int) {
        poll?.cancel()
        poll = scope.launch {
            while (isActive && gen == generation) {
                val on = _state.value as? ListenState.On ?: return@launch
                api.nowPlaying(on.hostRoom)?.let { np ->
                    // How far behind the phone is, read as the answer comes.
                    val behind = lag.add(engine.aheadMs())
                    val at = clock()
                    if (gen == generation) update {
                        // A hand-off while this was being read: it is about
                        // the room left, and none of it is kept.
                        if (it.hostRoom != on.hostRoom) return@update it
                        // The state shown is the house's (a paused stream
                        // goes quiet but stays open).
                        val state = np.state?.takeIf { s -> s == "play" || s == "pause" } ?: it.state
                        it.copy(
                            state = state,
                            heard = nextHeard(
                                it.heard, np.trackId, np.state ?: state, np.elapsedSec, np.durationSec, behind, at,
                            ),
                            title = np.title, artist = np.artist,
                            elapsedSec = np.elapsedSec, durationSec = np.durationSec,
                            listeners = np.listeners.ifEmpty { it.listeners },
                        )
                    }
                }
                delay(nowPlayingMs)
            }
        }
    }

    private fun streamDropped() {
        val on = _state.value as? ListenState.On ?: return
        if (reconnect?.isActive == true) return
        val gen = generation
        update { it.copy(reconnecting = true) }
        reconnect = scope.launch {
            var attempt = 0
            while (isActive && gen == generation) {
                delay(reconnectMs[attempt.coerceAtMost(reconnectMs.lastIndex)])
                if (gen != generation) return@launch
                val now = _state.value as? ListenState.On ?: return@launch
                log("stream dropped: opening it again (try ${attempt + 1})")
                engine.play(now.streamUrl)
                attempt++
                // onPlaying cancels this; a drop again calls back here.
                delay(RECONNECT_SETTLE_MS)
                if ((_state.value as? ListenState.On)?.reconnecting != true) return@launch
            }
        }
        log("stream dropped while listening with ${on.room}")
    }

    /**
     * Changes the listening state, atomically: the heartbeat, the bar's
     * now-playing read and the controls each change it from their own
     * coroutine, and a read-then-write lost the others' changes (the bar's
     * read wrote back the old host room over a hand-off; ListenAlongTest
     * caught it once in 26 runs under load). Nothing when not listening.
     */
    private fun update(change: (ListenState.On) -> ListenState.On) {
        _state.update { s -> (s as? ListenState.On)?.let(change) ?: s }
    }

    private fun stopHere() {
        heartbeat?.cancel(); heartbeat = null
        poll?.cancel(); poll = null
        reconnect?.cancel(); reconnect = null
        _state.value = ListenState.Off
        engine.stop()
    }

    companion object {
        private const val TAG = "ListenAlong"
        const val NOW_PLAYING_MS = 3_000L
        val RECONNECT_MS = listOf(1_000L, 2_000L, 4_000L, 8_000L)
        private const val RECONNECT_SETTLE_MS = 3_000L
    }
}
