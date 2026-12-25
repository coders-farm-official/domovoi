package com.domovoi.app.player

import com.domovoi.app.net.isDeviceTokenRefusal
import com.domovoi.app.net.IdentityGate
import com.domovoi.app.net.ApiException
import android.content.Context
import android.content.Intent
import android.os.SystemClock
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DefaultDataSource
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import com.domovoi.app.data.Prefs
import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.ui.screens.music.NowPlayingGroup
import com.domovoi.app.ui.screens.music.pathSegment
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.put
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.longOrNull
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.AtomicInteger

/** An item the engine is about to play and hasn't loaded any of yet. */
internal fun loadingAtStart(playWhenReady: Boolean, state: Int, positionMs: Long): Boolean =
    playWhenReady && state == Player.STATE_BUFFERING && positionMs == 0L

/** Where transport controls are pointed: this device, or a satellite room. */
sealed class PlayTarget {
    data object Local : PlayTarget()
    data class Room(val roomId: String) : PlayTarget()
}

data class RemoteNowPlaying(
    val roomId: String,
    val state: String,
    val title: String?,
    val artist: String?,
    val elapsedSec: Double,
    val durationSec: Double?,
    /** The library track the room plays (now-playing's `track_id`); null
     *  for a stream or a file that is not in the library. */
    val trackId: Long? = null,
    /** [SystemClock.elapsedRealtime] when this reading came in: lyrics
     *  follow the room from it ([LyricsMath.roomPositionMs]). */
    val readAtMs: Long = 0L,
    /** The shared queue the room hears (V060); null outside a group. A
     *  stop there stops every room of it, so the stop buttons name it. */
    val group: NowPlayingGroup? = null,
)

/**
 * The Android analog of player.jsx's PlaybackProvider: one queue for
 * library / radio / podcast / audiobook items, an ExoPlayer engine exposed
 * through PlaybackService (media notification + background audio), spoken
 * position save/restore keyed by device x listener person, and
 * Spotify-Connect-style casting to satellite rooms.
 */
@UnstableApi
class PlayerController(
    private val context: Context,
    private val api: ApiClient,
    private val prefs: Prefs,
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)

    val exoPlayer: ExoPlayer by lazy {
        // DefaultDataSource routes http(s) through OkHttp and handles
        // content:// / file:// natively — required for on-device media
        // (PlayKind.Device) in offline/local mode.
        val dataSource = DefaultDataSource.Factory(context, OkHttpDataSource.Factory(api.http))
        ExoPlayer.Builder(context)
            // A book of several files plays as one item (BookMediaSources).
            .setMediaSourceFactory(BookMediaSources(DefaultMediaSourceFactory(dataSource)))
            .setHandleAudioBecomingNoisy(true)
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(C.USAGE_MEDIA)
                    .setContentType(C.AUDIO_CONTENT_TYPE_MUSIC)
                    .build(),
                /* handleAudioFocus = */ true,
            )
            .build()
            .also { attach(it) }
    }

    // ---- observable state -------------------------------------------------
    private val _queue = MutableStateFlow<List<PlayItem>>(emptyList())
    val queue: StateFlow<List<PlayItem>> = _queue

    private val _index = MutableStateFlow(0)
    val index: StateFlow<Int> = _index

    private val _isPlaying = MutableStateFlow(false)
    val isPlaying: StateFlow<Boolean> = _isPlaying

    /**
     * What a play/pause button shows: true (Pause) while the phone plays or
     * is about to, including while the next song is still loading, when
     * [isPlaying] is false. [isPlaying] stays "sound is coming out", for
     * listens, lyrics and the saved places.
     */
    private val _showsPause = MutableStateFlow(false)
    val showsPause: StateFlow<Boolean> = _showsPause

    private val _positionSec = MutableStateFlow(0.0)
    val positionSec: StateFlow<Double> = _positionSec

    private val _durationSec = MutableStateFlow(0.0)
    val durationSec: StateFlow<Double> = _durationSec

    private val _speed = MutableStateFlow(1.0f)
    val speed: StateFlow<Float> = _speed

    private val _target = MutableStateFlow<PlayTarget>(PlayTarget.Local)
    val target: StateFlow<PlayTarget> = _target

    private val _remote = MutableStateFlow<RemoteNowPlaying?>(null)
    val remote: StateFlow<RemoteNowPlaying?> = _remote

    private val _sleepRemainingSec = MutableStateFlow<Int?>(null)
    val sleepRemainingSec: StateFlow<Int?> = _sleepRemainingSec

    val current: PlayItem? get() = _queue.value.getOrNull(_index.value)

    /** Listening history (listens/ListenLog.kt), set by AppContainer; null
     *  in the tests: nothing is logged. */
    var listens: com.domovoi.app.listens.ListenLog? = null

    /** The phone's own Up next session (PhoneUpNext.kt), set by
     *  AppContainer with [upNextHost]; null in the tests: no Up next. */
    var upNext: PhoneUpNext? = null

    /** The queue as [PhoneUpNext] edits it: picks join at the end, picks it
     *  takes back leave, the session's id goes on the songs of its start. */
    val upNextHost: PhoneUpNext.Host = object : PhoneUpNext.Host {
        override val queue: List<PlayItem> get() = _queue.value
        override val index: Int get() = _index.value
        override val casting: Boolean get() = _target.value is PlayTarget.Room
        override fun retag(f: (PlayItem) -> PlayItem) {
            _queue.value = _queue.value.map(f)
        }
        override fun append(items: List<PlayItem>) {
            if (items.isEmpty() || _queue.value.isEmpty()) return
            tagQueued(items, replaced = false)
            _queue.value = _queue.value + items
            items.forEach { exoPlayer.addMediaItem(mediaItemFor(it)) }
        }
        override fun removeWaiting(drop: (PlayItem) -> Boolean) {
            val q = _queue.value
            val at = _index.value
            val gone = q.indices.filter { it > at && drop(q[it]) }
            if (gone.isEmpty()) return
            val set = gone.toSet()
            _queue.value = q.filterIndexed { i, _ -> i !in set }
            gone.asReversed().forEach { exoPlayer.removeMediaItem(it) }
        }
        override fun sessionArrived() {
            listens?.sessionArrived(current)
        }
    }

    private var saveJob: Job? = null
    private var sleepJob: Job? = null
    private var remotePollJob: Job? = null

    /** The server the app talks to now ([serverChanged]); null before the
     *  first word from AppContainer. */
    private var activeServer: ServerScope? = null

    /** The server the queue's server media came from (ServerScope.kt);
     *  null while the queue holds none (empty, or the phone's own songs). */
    private var queueServer: ServerScope? = null

    /** Note where server media just queued came from. */
    private fun tagQueued(items: List<PlayItem>, replaced: Boolean) {
        if (replaced) queueServer = null
        if (items.any(ServerSwitch::fromServer)) queueServer = queueServer ?: activeServer
    }

    /**
     * The app now talks to [to] (AppContainer watches the saved server and
     * the identity pinned for it). The same server — the same identity at
     * any address, a mode switch, a reconnect — changes nothing. A
     * DIFFERENT server, or none: whatever came from the old one stops and
     * goes from the queue and the mini player, a cast to one of its rooms
     * ends here without a word to the new server (that room is the old
     * server's), and nothing of the old one is saved, re-read or re-cast
     * through the new one. The phone's own songs stay, and keep playing
     * when one of them is what plays.
     */
    fun serverChanged(to: ServerScope) {
        val before = activeServer
        activeServer = to
        val queued = queueServer
        if (queued != null && queued.isSameServer(to)) {
            queueServer = queued.merge(to)
            followCast(before, to)
            return
        }
        val leaving = (queued != null) || (before != null && !before.isSameServer(to))
        if (!leaving) return followCast(before, to)
        dropServerMedia()
    }

    /** The same house at another address: its room is watched and controlled
     *  there from now on. */
    private fun followCast(before: ServerScope?, to: ServerScope) {
        val room = (_target.value as? PlayTarget.Room)?.roomId ?: return
        if (before == null || !before.isSameServer(to)) return
        val now = api.baseUrl
        // The saved address may have moved again since [to] was read: that
        // move's own call follows it.
        if (now.isBlank() || castServer.isBlank() || now == castServer || IdentityGate.pinKey(now) != to.address) return
        val pairedBefore = api.hasTokenFor(castServer)
        startRemotePoll(room, now)
        if (pairedBefore && !api.hasTokenFor(now)) roomNeedsPairing()
    }

    /**
     * This phone stopped being the person's ("not me", or someone else's
     * now: net/PersonScope.kt): what it queued from the server as them goes
     * from the queue, the mini player and the media session, and a cast to
     * a room ends here, as on a switch to another server. The phone's own
     * songs stay. Main thread.
     */
    fun personChanged() {
        if (queueServer == null && _target.value !is PlayTarget.Room) return
        dropServerMedia()
    }

    /**
     * Whose the phone is is about to change (the person confirmed "not me" or
     * a claim, or the house moved the phone; the blocking refresh is up):
     * playing on the phone stops, and what it played stays the person's it
     * was. The open listen goes into the outbox and is sent, and an
     * audiobook's place is kept and sent, before this returns (at most
     * [timeoutMs]), so neither is credited to the next owner. A room being
     * cast to is the house's and plays on ([personChanged] then stops
     * watching it).
     */
    suspend fun settleForPersonChange(timeoutMs: Long = SETTLE_TIMEOUT_MS) {
        class Place(val id: Long, val server: ServerScope, val pos: Double, val speed: Float)
        var row: com.domovoi.app.listens.OutboxRow? = null
        var place: Place? = null
        withContext(Dispatchers.Main) {
            row = listens?.closeOpen()
            val item = current
            if (item != null && item.kind == PlayKind.Audiobook && bookPositions != null) {
                bookServer(item)?.let { place = Place(item.id, it, _positionSec.value, _speed.value) }
            }
            if (_target.value !is PlayTarget.Room && _isPlaying.value) exoPlayer.pause()
        }
        kotlinx.coroutines.withTimeoutOrNull(timeoutMs) {
            withContext(Dispatchers.IO) {
                val books = bookPositions
                val p = place
                if (books != null && p != null) {
                    runCatching { books.record(p.id, p.server, p.pos, p.speed) }
                    runCatching { books.push(p.id, p.server) }
                }
                listens?.keepAndSend(row)
            }
        }
    }

    private fun dropServerMedia() {
        queueServer = null
        // The session lives on the server being left.
        upNext?.drop()
        if (_target.value is PlayTarget.Room) {
            // The room is the old server's: stop watching it, and say
            // nothing about it to the new one.
            playHereGen.incrementAndGet()
            remotePollJob?.cancel()
            remotePollJob = null
            _remote.value = null
            _target.value = PlayTarget.Local
        }
        applyDrop(ServerSwitch.plan(_queue.value, _index.value))
    }

    /**
     * The saved server went out of reach (the phone left the house): stop
     * casting to its room on this phone. The room is at home and nothing
     * here can reach it, so nothing is sent to it; it plays on there. Without
     * this the mini player kept saying "casting to <room>", and its play,
     * pause, next and stop all went to a server that could not answer, with
     * nothing to say so (a dead end the away-layout audit found, 2026-11-19).
     * The phone's queue stays: songs from home play again once the phone is
     * back in reach, and the phone's own songs play now.
     */
    fun serverOutOfReach() {
        if (_target.value !is PlayTarget.Room) return
        playHereGen.incrementAndGet()
        remotePollJob?.cancel()
        remotePollJob = null
        _remote.value = null
        _target.value = PlayTarget.Local
    }

    /**
     * Listening along starts (listenalong/ListenAlong.kt): the phone's own
     * music stops here. Its player pauses (the queue stays), and a cast is
     * let go of like [serverOutOfReach] does: the room plays on, and is sent
     * nothing (it may be the very room the phone is joining). The media
     * service is started, so the stream plays on in the background.
     */
    fun handOverForListening() {
        serverOutOfReach()
        if (exoPlayer.playWhenReady) exoPlayer.pause()
        ensureService()
    }

    /**
     * Something in the queue could not be played (most often a song from
     * home, with the phone away from it): one line for a toast. The shell
     * shows it; the engine stops on that song as it always did.
     */
    private val _playFailures = kotlinx.coroutines.flow.MutableSharedFlow<PlayFailure>(extraBufferCapacity = 4)
    val playFailures: kotlinx.coroutines.flow.SharedFlow<PlayFailure> = _playFailures

    /** A line for a toast about the room being cast to (the shell shows it). */
    private val _roomNotes = kotlinx.coroutines.flow.MutableSharedFlow<String>(extraBufferCapacity = 4)
    val roomNotes: kotlinx.coroutines.flow.SharedFlow<String> = _roomNotes

    /**
     * The house turned the room call away for want of the household token:
     * it is at an address this phone isn't paired at (tokens are kept per
     * address, and are never carried to another one). Said in a toast, and on
     * the room's line, which the notification and the lock screen show, until
     * the room can be read again.
     */
    private fun roomNeedsPairing() {
        _roomNotes.tryEmit(ROOM_RECONNECT_TEXT)
        _remote.value = _remote.value?.copy(artist = ROOM_RECONNECT_TEXT)
    }

    private fun noteRoomRefusal(e: Throwable) {
        if (e is ApiException && isDeviceTokenRefusal(e.status, e.body)) roomNeedsPairing()
    }

    /**
     * The server stopped running our Radio plugin (removed, disabled, or
     * another server's manifest without it; the shell calls this once a
     * manifest has answered, AppShell): its stations leave the queue, the
     * mini player and the media notification, as the Stations screen leaves
     * the app. A station playing stops; anything else plays on.
     */
    fun dropStations() {
        applyDrop(ServerSwitch.planDropping(_queue.value, _index.value) { it.kind == PlayKind.Radio })
    }

    private fun applyDrop(plan: ServerSwitchPlan) {
        if (plan.removed.isEmpty()) return
        if (plan.currentGoes) {
            // The queue changes first, so the pause's position save finds
            // only what stays (nothing of what went to send anywhere).
            _queue.value = plan.kept
            _index.value = plan.keptIndex
            exoPlayer.pause()
            exoPlayer.stop()
            if (plan.kept.isEmpty()) exoPlayer.clearMediaItems()
            else exoPlayer.setMediaItems(plan.kept.map(::mediaItemFor), plan.keptIndex, 0L)
        } else {
            // What plays now stays (one of the phone's own songs on a server
            // move): it plays on.
            plan.removed.forEach { exoPlayer.removeMediaItem(it) }
            _queue.value = plan.kept
            _index.value = plan.keptIndex
        }
    }

    /** Whether the engine plays now or will as soon as it can: what a
     *  play/pause button shows, and what a tap on it turns around. */
    private fun playWanted(player: Player): Boolean =
        player.playWhenReady &&
            player.playbackState != Player.STATE_IDLE && player.playbackState != Player.STATE_ENDED &&
            player.playbackSuppressionReason == Player.PLAYBACK_SUPPRESSION_REASON_NONE

    /**
     * The engine's place, published at once: the seek bar and the times
     * must not show the last song's under the new song's title until the
     * next tick.
     */
    private fun publishPlace(player: Player) {
        _positionSec.value = player.currentPosition / 1000.0
        val dur = player.duration
        _durationSec.value = if (dur > 0) dur / 1000.0 else (current?.durationSec ?: 0.0)
    }

    /** What the engine tells the controller. A method of its own so a JVM
     *  test can fire it without the app's coroutines. */
    internal fun engineListener(player: Player): Player.Listener = object : Player.Listener {
        override fun onIsPlayingChanged(isPlaying: Boolean) {
            _isPlaying.value = isPlaying
            // A song still loading at its very start has no place of its
            // own to keep: saving 0 would wipe the saved one.
            if (!isPlaying && !loadingAtStart(player.playWhenReady, player.playbackState, player.currentPosition)) {
                flushSpokenPosition()
            }
            listens?.playing(isPlaying, current, _target.value is PlayTarget.Local, player.duration.takeIf { it > 0 }?.div(1000.0))
        }
        override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) {
            _index.value = player.currentMediaItemIndex
            publishPlace(player)
            val natural = reason == Player.MEDIA_ITEM_TRANSITION_REASON_AUTO || reason == Player.MEDIA_ITEM_TRANSITION_REASON_REPEAT
            listens?.transition(current, natural, _target.value is PlayTarget.Local, player.isPlaying)
            // Up next asks for more when the queue is nearly over. Not
            // while a play is replacing the queue: the engine calls this
            // from inside setMediaItems, before that play's own start.
            if (!holdUpNext) upNext?.check()
        }
        override fun onTimelineChanged(timeline: androidx.media3.common.Timeline, reason: Int) {
            // A move or a removal around the song playing shifts its
            // place without a transition: the queue's index follows the
            // engine's, so Up next counts what is left from the right row.
            if (reason == Player.TIMELINE_CHANGE_REASON_PLAYLIST_CHANGED && !player.currentTimeline.isEmpty) {
                _index.value = player.currentMediaItemIndex
            }
        }
        override fun onPositionDiscontinuity(
            oldPosition: Player.PositionInfo,
            newPosition: Player.PositionInfo,
            reason: Int,
        ) {
            // A seek inside the item playing. A move to another item is
            // [onMediaItemTransition]'s, which moves the index first.
            if (newPosition.mediaItemIndex == _index.value) publishPlace(player)
        }
        override fun onPlayWhenReadyChanged(playWhenReady: Boolean, reason: Int) {
            _showsPause.value = playWanted(player)
        }
        override fun onPlaybackSuppressionReasonChanged(playbackSuppressionReason: Int) {
            _showsPause.value = playWanted(player)
        }
        override fun onPlaybackStateChanged(state: Int) {
            _showsPause.value = playWanted(player)
            if (state == Player.STATE_ENDED) listens?.ended()
        }
        override fun onPlaybackParametersChanged(params: androidx.media3.common.PlaybackParameters) {
            _speed.value = params.speed
        }
        override fun onPlayerError(error: androidx.media3.common.PlaybackException) {
            val item = current
            _playFailures.tryEmit(PlayFailure(item?.title, item != null && ServerSwitch.fromServer(item)))
        }
    }

    private fun attach(player: Player) {
        player.addListener(engineListener(player))
        // Casting: the room logs its own listens; the phone's song stops here.
        scope.launch { _target.collect { if (it is PlayTarget.Room) listens?.stopped() } }
        // Position ticker + throttled spoken-position save (web: rAF ticker,
        // save every 10s while playing, flush on pause).
        scope.launch {
            var sinceSave = 0
            while (isActive) {
                delay(500)
                if (player.playbackState != Player.STATE_IDLE) {
                    _positionSec.value = player.currentPosition / 1000.0
                    val dur = player.duration
                    _durationSec.value = if (dur > 0) dur / 1000.0 else (current?.durationSec ?: 0.0)
                }
                bookCommandsTick()
                if (_isPlaying.value) {
                    sinceSave++
                    if (sinceSave >= 20) { // 10s
                        sinceSave = 0
                        flushSpokenPosition()
                    }
                } else sinceSave = 0
            }
        }
    }

    /** What the session last heard about next ([bookCommandsTick]). */
    private var sessionCanNext: Boolean? = null

    /**
     * A book's next comes and goes with its chapters (none from the last
     * one), which the ExoPlayer never hears of: when it changes, tell the
     * session, so the notification and the lock screen show next only when
     * there is one. Only once the session exists, and only on this phone
     * (a room's next is always there).
     */
    internal fun bookCommandsTick() {
        val s = session ?: return
        if (_target.value !is PlayTarget.Local) {
            sessionCanNext = null
            return
        }
        val can = canNextHere()
        if (can != sessionCanNext) {
            sessionCanNext = can
            s.commandsChanged()
        }
    }

    /** Server-relative paths resolve against the API base; on-device items
     *  carry full content:// (or other scheme) URIs that pass through. */
    private fun resolveSrc(pathOrUri: String): String =
        if (pathOrUri.startsWith("/")) api.absolute(pathOrUri) else pathOrUri

    private fun mediaItemFor(item: PlayItem): MediaItem {
        // What the notification and the lock screen show for each kind
        // (SessionMedia): title, the line under it, artwork, media type.
        val meta = SessionMedia.metadata(item, api::absolute)
        return MediaItem.Builder()
            .setMediaId(item.uid)
            .setUri(resolveSrc(item.src))
            .setMediaMetadata(meta)
            .apply {
                if (item.parts.size > 1) {
                    setTag(BookMediaSources.Parts(item.parts.map { resolveSrc(it.src) }, item.parts.map { it.durationSec }))
                }
            }
            .build()
    }

    /**
     * `library.cover.changed` moved some covers' versions (CoverArt.versions):
     * every library song in the queue whose cover is now older takes the
     * new versioned URL, in the queue (the player screens) and in the
     * engine, whose item is swapped in place (same audio URI, so the song
     * plays on). The session's metadata changes with it, and Media3's
     * bitmap loader, which keeps the last picture by URI, loads the new one
     * for the notification and the lock screen. A song whose version did
     * not move is left alone.
     */
    fun coversChanged() {
        val q = _queue.value
        val changes = q.mapIndexedNotNull { i, item -> CoverArt.refreshedItem(item)?.let { i to it } }
        if (changes.isEmpty()) return
        _queue.value = q.toMutableList().apply { changes.forEach { (i, item) -> set(i, item) } }
        // The engine holds the same items in the same order; swap only an
        // entry that is still the same song there.
        changes.forEach { (i, item) ->
            if (i < exoPlayer.mediaItemCount && exoPlayer.getMediaItemAt(i).mediaId == item.uid) {
                exoPlayer.replaceMediaItem(i, mediaItemFor(item))
            }
        }
    }

    /**
     * The media service as the player sees it: whether it is up, and how it
     * is brought up. A seam for the JVM tests, which have no service.
     */
    internal interface MediaService {
        /** The service is up, with its session and notification ([PlaybackService.running]). */
        val running: Boolean
        fun start()
        /** Nothing is loaded any more: let go of anything holding the service up. */
        fun release()
    }

    internal var mediaService: MediaService = object : MediaService {
        override val running: Boolean get() = PlaybackService.running

        override fun start() {
            val refused = runCatching {
                context.startService(Intent(context, PlaybackService::class.java))
            }.exceptionOrNull()
            // Android refuses to start a service for an app in the background
            // (a play from outside the app, a minute after it was left):
            // bring it up through its media session instead.
            if (refused is IllegalStateException) runCatching { PlaybackService.wake(context) }
        }

        override fun release() {
            runCatching { PlaybackService.letGo() }
        }
    }

    private fun ensureService() = mediaService.start()

    /**
     * Before the phone plays: the media service, its session and its
     * notification must be up. Not only from idle: about a minute after a
     * pause with the app in the background Android stops the service while
     * the player stays ready, and a play then was heard with no session, no
     * notification and nothing that could stop it (160-0021 F1, the 1.5.0
     * app).
     */
    private fun ensureServiceToPlay() {
        if (exoPlayer.playbackState == Player.STATE_IDLE || !mediaService.running) ensureService()
    }

    // ---- queue ------------------------------------------------------------
    /**
     * Replace the queue and play it ON THIS PHONE. A list longer than
     * [QueueWindow.MAX] is cut to a window around [startIndex]: every item
     * costs a MediaItem built here on the main thread, and the media session
     * publishes them all.
     *
     * Every caller is a "play here" (a library row's play-here, a station,
     * a podcast or audiobook, a song saved on the phone), so while casting
     * this ends the cast rather than sending the list to the room: the room
     * is paused and no longer watched ([leaveRoom]). Before 2026-10-01 the
     * target quietly became this phone while the room played on and its
     * poll kept running, so two players were heard. Starting the room
     * somewhere else is the cast menu's job, and a queue row tapped while
     * casting ([castFrom]) still re-casts. Returns the room that was left;
     * [onLeft] hears whether that room's pause happened (called on a
     * background thread), so a toast can say "paused office" only once it
     * has — the core answers a pause its player never got with a 502.
     *
     * A play here also wins over a change of target still on its way
     * ([playHereGen]): a cast picked before it does nothing more, and a room
     * that already took that cast's queue is paused again. Before
     * 2026-10-01 such a cast landed after the play here and paused it.
     */
    fun playItems(
        items: List<PlayItem>,
        startIndex: Int = 0,
        resumeSec: Double = 0.0,
        speed: Float? = null,
        onLeft: ((room: String, paused: Boolean) -> Unit)? = null,
    ): String? {
        if (items.isEmpty()) return null
        // A new play replaces the Up next session; what it plays was asked
        // for (a restored queue's old picks included). A queue of library
        // songs then gets a session of its own near its end (check).
        upNext?.newPlay()
        val left = playHere(items.map(::asAskedFor), startIndex, resumeSec, speed, onLeft)
        upNext?.check()
        return left
    }

    /**
     * A library song tapped inside a list (Up next P8, the web's
     * playFromList): the song plays here on its own, and Up next goes on
     * with the rest of [context] (null: songs like it from the whole
     * library). [list] is the list as shown, [at] the tapped one.
     */
    internal fun playFromList(
        list: List<PlayItem>,
        at: Int,
        context: com.domovoi.app.ui.screens.music.UpNextContext?,
        onLeft: ((room: String, paused: Boolean) -> Unit)? = null,
    ): String? {
        if (list.isEmpty()) return null
        val track = list[at.coerceIn(0, list.lastIndex)]
        val u = upNext
        val gen = u?.newPlay() ?: 0
        val left = playHere(listOf(asAskedFor(track).copy(upNextGen = gen)), 0, 0.0, null, onLeft)
        u?.startFromList(track.id, context, list.filter { it.isLibrarySong }.map { it.id })
        return left
    }

    /**
     * A whole list played (or shuffled) on purpose (the web's playList): the
     * list is the queue, as it is; Up next carries on with similar songs
     * when it is nearly over, while autoplay is on.
     */
    internal fun playList(
        items: List<PlayItem>,
        context: com.domovoi.app.ui.screens.music.UpNextContext?,
        onLeft: ((room: String, paused: Boolean) -> Unit)? = null,
    ): String? {
        if (items.isEmpty()) return null
        val u = upNext
        val gen = u?.newPlay() ?: 0
        val tagged = items.map { asAskedFor(it).copy(queueOrigin = QueueOrigin.WholeList, upNextGen = gen) }
        val left = playHere(tagged, 0, 0.0, null, onLeft)
        u?.startWholeList(context, items.filter { it.isLibrarySong }.map { it.id })
        return left
    }

    /** [item] without any Up next tags: somebody asked for it. */
    private fun asAskedFor(item: PlayItem): PlayItem =
        if (item.queueOrigin == QueueOrigin.Explicit && item.sessionId == null && item.upNextSeq == null && item.upNextGen == 0) item
        else item.copy(queueOrigin = QueueOrigin.Explicit, upNextSeq = null, reasonLabel = null, why = null, sessionId = null, upNextGen = 0)

    /** True while a play replaces the queue ([playHere]): the engine's
     *  transition callbacks then ask Up next nothing. */
    private var holdUpNext = false

    private fun playHere(
        items: List<PlayItem>,
        startIndex: Int,
        resumeSec: Double,
        speed: Float?,
        onLeft: ((room: String, paused: Boolean) -> Unit)?,
    ): String? {
        holdUpNext = true
        try {
            return playHereNow(items, startIndex, resumeSec, speed, onLeft)
        } finally {
            holdUpNext = false
        }
    }

    private fun playHereNow(
        items: List<PlayItem>,
        startIndex: Int,
        resumeSec: Double,
        speed: Float?,
        onLeft: ((room: String, paused: Boolean) -> Unit)?,
    ): String? {
        val window = QueueWindow.around(items, startIndex)
        playHereGen.incrementAndGet()
        val left = leaveRoom(onLeft)
        ensureService()
        tagQueued(window.items, replaced = true)
        listens?.stopped()
        _queue.value = window.items
        _index.value = window.index
        exoPlayer.setMediaItems(window.items.map(::mediaItemFor), window.index, (resumeSec * 1000).toLong())
        speed?.let { exoPlayer.setPlaybackSpeed(it) }
        exoPlayer.prepare()
        exoPlayer.play()
        listens?.transition(current, natural = false, local = true, playing = exoPlayer.isPlaying)
        return left
    }

    /** "Add to queue": after the songs somebody asked for, before the
     *  first Up next pick still to come ([UpNextRules.addAt]). */
    fun enqueue(items: List<PlayItem>) {
        if (items.isEmpty()) return
        if (_queue.value.isEmpty()) { playItems(items); return }
        val add = items.map(::asAskedFor)
        tagQueued(add, replaced = false)
        val at = UpNextRules.addAt(_queue.value, _index.value)
        if (at >= _queue.value.size) {
            _queue.value = _queue.value + add
            add.forEach { exoPlayer.addMediaItem(mediaItemFor(it)) }
        } else {
            _queue.value = _queue.value.toMutableList().apply { addAll(at, add) }
            add.forEachIndexed { i, it -> exoPlayer.addMediaItem(at + i, mediaItemFor(it)) }
        }
        upNext?.check()
    }

    /** "Play next": right after the song playing. */
    fun playNext(items: List<PlayItem>) {
        if (items.isEmpty()) return
        if (_queue.value.isEmpty()) { playItems(items); return }
        val add = items.map(::asAskedFor)
        tagQueued(add, replaced = false)
        val at = _index.value + 1
        _queue.value = _queue.value.toMutableList().apply { addAll(at, add) }
        add.forEachIndexed { i, it -> exoPlayer.addMediaItem(at + i, mediaItemFor(it)) }
        upNext?.check()
    }

    fun jumpTo(i: Int) {
        // While casting, a jump is a re-cast (castFrom), never local
        // playback under a room that is still playing.
        if (_target.value is PlayTarget.Room) return
        if (i in _queue.value.indices) {
            if (i != _index.value) listens?.skip()
            ensureServiceToPlay()
            if (exoPlayer.playbackState == Player.STATE_IDLE) exoPlayer.prepare()
            exoPlayer.seekTo(i, 0)
            exoPlayer.play()
        }
    }

    fun removeAt(i: Int) {
        if (i !in _queue.value.indices) return
        val gone = _queue.value[i]
        if (i == _index.value) listens?.skip()
        _queue.value = _queue.value.toMutableList().apply { removeAt(i) }
        exoPlayer.removeMediaItem(i)
        // An Up next pick taken out: the session hears it (best-effort).
        if (gone.queueOrigin == QueueOrigin.Auto) upNext?.removed(gone)
        upNext?.check()
    }

    fun moveItem(from: Int, to: Int) {
        val q = _queue.value.toMutableList()
        if (from !in q.indices || to !in q.indices) return
        val it = q.removeAt(from); q.add(to, it)
        _queue.value = q
        exoPlayer.moveMediaItem(from, to)
    }

    /**
     * Room mode begins (roommode/): this phone stops playing, and a room it
     * was casting to plays on, neither stopped nor paused: the phone only
     * stops watching it. The local queue is cleared.
     */
    fun detachForRoomMode() {
        if (_target.value is PlayTarget.Room) {
            remotePollJob?.cancel()
            remotePollJob = null
            _remote.value = null
            _target.value = PlayTarget.Local
        }
        clearQueue()
    }

    fun clearQueue() {
        listens?.stopped()
        flushSpokenPosition()
        upNext?.drop()
        queueServer = null
        _queue.value = emptyList()
        _index.value = 0
        exoPlayer.stop()
        exoPlayer.clearMediaItems()
        mediaService.release()
    }

    // ---- transport ----------------------------------------------------------
    /**
     * Play the loaded queue on this phone: the mini player's play, the
     * player screens', the assistant's resume, and a hand-back from a room. The media
     * service comes up first whenever it isn't up ([ensureServiceToPlay]),
     * so the session and the notification come back with the sound. From
     * STATE_IDLE (the notification swiped away while paused: its delete
     * intent sends COMMAND_STOP to the player) the player is prepared again.
     */
    private fun resumeLocal() {
        if (exoPlayer.mediaItemCount == 0) return
        ensureServiceToPlay()
        if (exoPlayer.playbackState == Player.STATE_IDLE) exoPlayer.prepare()
        exoPlayer.play()
    }

    fun toggle() {
        val t = _target.value
        if (t is PlayTarget.Room) {
            val playing = _remote.value?.state == "play"
            roomAction(if (playing) "pause" else "resume", t.roomId)
            return
        }
        // Pause while it is still loading too: the button shows Pause then.
        if (playWanted(exoPlayer)) exoPlayer.pause() else resumeLocal()
    }

    /** Play: the room while casting, else this phone. */
    fun resume() {
        val t = _target.value
        if (t is PlayTarget.Room) return roomAction("resume", t.roomId)
        resumeLocal()
    }

    fun pause() {
        val t = _target.value
        if (t is PlayTarget.Room) return roomAction("pause", t.roomId)
        exoPlayer.pause()
    }

    fun stop() {
        val t = _target.value
        if (t is PlayTarget.Room) return roomAction("stop", t.roomId)
        clearQueue()
    }

    /**
     * The mini player's "Stop and close" (web/static/player.jsx closePlayer):
     * a room being cast to is stopped first and waited for; then the phone
     * stops watching it, the queue is emptied and the bar goes. False — and
     * nothing here changed — when the room says it didn't stop: the bar
     * stays and the caller says so.
     *
     * In line with the casts ([castLock]), so it stops the room a cast in
     * flight lands on. A "play here" that comes while the room's answer is
     * on its way ([playHereGen]) owns the queue and the bar by then, and
     * they are left to it.
     */
    suspend fun stopAndClose(): Boolean {
        val gen = playHereGen.get()
        return withContext(NonCancellable) {
            castLock.withLock {
                if (playHereGen.get() != gen) return@withLock true
                val room = (_target.value as? PlayTarget.Room)?.roomId
                if (room != null) {
                    if (!roomActionNow("stop", room)) return@withLock false
                    if (playHereGen.get() != gen || (_target.value as? PlayTarget.Room)?.roomId != room) {
                        return@withLock true
                    }
                    remotePollJob?.cancel()
                    remotePollJob = null
                    _remote.value = null
                    _target.value = PlayTarget.Local
                }
                clearQueue()
                true
            }
        }
    }

    fun next() {
        val t = _target.value
        if (t is PlayTarget.Room) return roomAction("skip", t.roomId)
        // A book is one item: next is its next chapter (ChapterSkip).
        val item = current
        if (ChapterSkip.applies(item)) {
            return move(ChapterSkip.next(item!!.chapters, exoPlayer.currentPosition / 1000.0, hasNextItem()))
        }
        listens?.skip()
        exoPlayer.seekToNextMediaItem()
    }

    /** Whether next does anything on this phone now ([ChapterSkip.canNext]). */
    fun canNextHere(): Boolean =
        ChapterSkip.canNext(_queue.value, _index.value, exoPlayer.currentPosition / 1000.0, casting = false)

    /**
     * Whether a next button does anything ([ChapterSkip.canNext]), for the
     * app's buttons, which are greyed when not. It changes only when the
     * answer does (a book reaching its last chapter), so a button reading it
     * is not recomposed on every position tick.
     */
    val canNext: Flow<Boolean>
        get() = combine(_queue, _index, _positionSec, _target) { q, i, pos, t ->
            ChapterSkip.canNext(q, i, pos, casting = t is PlayTarget.Room)
        }.distinctUntilChanged()

    /** [canNext] as it stands, for the first frame. */
    fun canNextNow(): Boolean =
        ChapterSkip.canNext(_queue.value, _index.value, _positionSec.value, casting = _target.value is PlayTarget.Room)

    private fun hasNextItem(): Boolean = _index.value < _queue.value.lastIndex

    private fun move(m: ChapterSkip.Move) {
        when (m) {
            is ChapterSkip.Move.Seek -> seekTo(m.sec)
            ChapterSkip.Move.NextItem -> exoPlayer.seekToNextMediaItem()
            ChapterSkip.Move.PreviousItem -> exoPlayer.seekToPreviousMediaItem()
            ChapterSkip.Move.None -> {}
        }
    }

    fun prev() {
        // While casting: back one song in the ROOM's queue (the core's MPD
        // previous, /api/music/previous; on the queue's first song it starts
        // again). Until 2026-10-01 there was no previous for a room and this
        // did nothing; the phone's own player is never the one moved.
        val t = _target.value
        if (t is PlayTarget.Room) return roomAction("previous", t.roomId)
        // A book: this chapter's start, or the one before (ChapterSkip).
        val item = current
        if (ChapterSkip.applies(item)) {
            return move(ChapterSkip.previous(item!!.chapters, exoPlayer.currentPosition / 1000.0, _index.value > 0))
        }
        // Web behavior: restart if >3s in, else go to previous item.
        if (exoPlayer.currentPosition > 3000) exoPlayer.seekTo(0)
        else exoPlayer.seekToPreviousMediaItem()
    }

    fun seekTo(sec: Double) {
        if (_target.value is PlayTarget.Room) return
        if (current?.seekable != false) exoPlayer.seekTo((sec * 1000).toLong())
    }

    fun seekBy(sec: Double) = seekTo((_positionSec.value + sec).coerceAtLeast(0.0))

    fun setSpeed(v: Float) {
        exoPlayer.setPlaybackSpeed(v)
        flushSpokenPosition()
    }

    fun jumpToChapter(i: Int) {
        current?.chapters?.getOrNull(i)?.let { seekTo(it.startSec) }
    }

    // ---- sleep timer --------------------------------------------------------
    fun setSleepMinutes(minutes: Int) {
        sleepJob?.cancel()
        _sleepRemainingSec.value = minutes * 60
        sleepJob = scope.launch {
            while (isActive) {
                delay(1000)
                val left = (_sleepRemainingSec.value ?: break) - 1
                _sleepRemainingSec.value = left
                if (left <= 0) {
                    pause()
                    _sleepRemainingSec.value = null
                    break
                }
            }
        }
    }

    fun setSleepEndOfTrack() {
        sleepJob?.cancel()
        val left = (_durationSec.value - _positionSec.value).toInt().coerceAtLeast(1)
        setSleepMinutes(0)
        _sleepRemainingSec.value = left
        sleepJob = scope.launch {
            while (isActive) {
                delay(1000)
                val l = (_sleepRemainingSec.value ?: break) - 1
                _sleepRemainingSec.value = l
                if (l <= 0) { pause(); _sleepRemainingSec.value = null; break }
            }
        }
    }

    fun cancelSleep() {
        sleepJob?.cancel()
        _sleepRemainingSec.value = null
    }

    // ---- spoken position sync (podcasts/audiobooks) --------------------------
    private fun positionPath(item: PlayItem): String? = when (item.kind) {
        PlayKind.Podcast -> "/api/podcasts/positions/${item.id}"
        PlayKind.Audiobook -> "/api/audiobooks/${item.id}/position"
        else -> null
    }

    /**
     * The phone's places in books (audiobooks/BookPositions.kt), set by
     * AppContainer: ONE place per book, for streaming and a saved copy
     * alike, kept on the phone and sent to the book's server when it is the
     * connected one. Null (the tests' default): books use the server's slot
     * directly, as podcasts do.
     */
    var bookPositions: com.domovoi.app.audiobooks.PositionSync? = null

    /** The server a book's place belongs to: a saved book's own, else the
     *  connected one's. */
    private fun bookServer(item: PlayItem): ServerScope? = item.origin ?: activeServer

    private var bookPushJob: Job? = null

    suspend fun fetchPosition(item: PlayItem): Pair<Double, Float> {
        val books = bookPositions
        if (item.kind == PlayKind.Audiobook && books != null) {
            val server = bookServer(item) ?: return 0.0 to 1.0f
            return withContext(Dispatchers.IO) { books.open(item.id, server) }
        }
        val base = positionPath(item) ?: return 0.0 to 1.0f
        val person = prefs.listenerPersonId.value
        val q = "?device_id=${prefs.deviceId}" + (person?.let { "&person_id=$it" } ?: "")
        return runCatching {
            val obj = api.get(base + q).jsonObject
            val pos = obj["position_sec"]?.jsonPrimitive?.doubleOrNull ?: 0.0
            val sp = obj["speed"]?.jsonPrimitive?.doubleOrNull?.toFloat() ?: 1.0f
            pos to sp
        }.getOrDefault(0.0 to 1.0f)
    }

    private fun flushSpokenPosition() {
        val item = current ?: return
        val books = bookPositions
        if (item.kind == PlayKind.Audiobook && books != null) {
            val server = bookServer(item) ?: return
            val pos = _positionSec.value
            val sp = _speed.value
            scope.launch(Dispatchers.IO) {
                runCatching { books.record(item.id, server, pos, sp) }
                if (bookPushJob?.isActive != true) {
                    bookPushJob = scope.launch(Dispatchers.IO) { runCatching { books.push(item.id, server) } }
                }
            }
            return
        }
        val path = positionPath(item) ?: return
        val pos = _positionSec.value
        val sp = _speed.value
        if (saveJob?.isActive == true) return
        saveJob = scope.launch(Dispatchers.IO) {
            runCatching {
                api.post(path, buildJsonObject {
                    put("device_id", prefs.deviceId)
                    put("position_sec", pos.toInt())
                    prefs.listenerPersonId.value?.let { put("person_id", it) }
                    put("speed", sp.toDouble())
                })
            }
        }
    }

    // ---- casting to rooms -----------------------------------------------------
    //
    // The hand-off rules (2026-10-01), the same on the web dashboard
    // (web/static/player.jsx):
    //  - A room that is LEFT — for this phone, for another room, or by a
    //    "play here" while casting — is paused, never left playing unheard.
    //    Paused rather than stopped: a person's pause holds against every
    //    automatic restart (a voice turn's auto-resume, an announcement's
    //    restart: domovoi/music_pause.py), so the room cannot come back on by
    //    itself; it keeps its queue and place for someone in that room to
    //    resume; and a later cast back to it is a new start, which clears the
    //    hold. Stop would throw the place away and tear down the satellite's
    //    music stream for nothing.
    //  - The new player starts where the old one had got to: a room-to-room
    //    cast and a hand-back to this phone both follow the room's track and
    //    elapsed time (CastPlanner.planFor / handBack).
    //  - The new room is told first; the old player is silenced only once
    //    it has taken the queue, so a failed cast changes nothing.
    private fun roomAction(action: String, roomId: String) {
        // A reading asked before the press says nothing about after it.
        dropReadingsAsked()
        val server = castHouse()
        scope.launch(Dispatchers.IO) {
            runCatching { api.post(roomActionPath(action, roomId), onlyTo = server) }.onFailure(::noteRoomRefusal)
            rereadRoom(roomId)
        }
    }

    /** Numbers the readings of the cast room as they are asked for; also the
     *  lock for [roomReadFloor]. */
    private val roomReadSeq = AtomicLong()

    /** Readings asked at or before this one are no longer shown. */
    private var roomReadFloor = 0L

    /** The server the cast went to; only it is asked about the room. */
    @Volatile private var castServer = ""

    private fun dropReadingsAsked() = synchronized(roomReadSeq) { roomReadFloor = roomReadSeq.get() }

    /** Read [roomId] and show it, unless a newer reading or a button press
     *  came meanwhile, or the cast moved on. */
    private suspend fun readAndShow(roomId: String, server: String) {
        val asked = roomReadSeq.incrementAndGet()
        val reading = readRoom(roomId, onlyTo = server) ?: return
        synchronized(roomReadSeq) {
            if (asked > roomReadFloor && (_target.value as? PlayTarget.Room)?.roomId == roomId) {
                roomReadFloor = asked
                _remote.value = reading
            }
        }
    }

    /**
     * [roomId] has just done something asked of it (a button, a queue row):
     * read it now instead of at the next 2 s poll. Nothing unless this phone
     * is casting there.
     */
    fun rereadRoom(roomId: String) {
        if ((_target.value as? PlayTarget.Room)?.roomId != roomId) return
        dropReadingsAsked()
        val server = castServer
        scope.launch(Dispatchers.IO) { readAndShow(roomId, server) }
    }

    /** The room song's cover as the notification and the widget load it. */
    fun roomArtworkUrl(remote: RemoteNowPlaying?): String? =
        CoverArt.sized(CoverArt.model(roomCoverPath(_queue.value, remote), api::absolute), CoverSize.XL)

    /** The address of the server a call was meant for ([sentTo], the server
     *  then being [at]): where that same server is now, if it moved. */
    private fun whereNow(sentTo: String?, at: ServerScope?): String? {
        val now = activeServer
        val address = api.baseUrl
        return if (at != null && now != null && at.isSameServer(now) && IdentityGate.pinKey(address) == now.address) address else sentTo
    }

    /** The server a room call of the cast goes to, and only it. */
    private fun castHouse(): String? = castServer.ifBlank { null }

    /**
     * The same, waited for: whether the room DID it. A non-2xx is a no —
     * since 2026-10-01 the core answers a control its player never got with
     * 502 (409 nothing playing, 503 no speakers); before, it answered 200
     * with "I couldn't reach the music player." and every hand-off took the
     * room for paused — and so is a 2xx that says `ok: false`.
     */
    private suspend fun roomActionNow(action: String, roomId: String, server: String? = castHouse()): Boolean = runCatching {
        val answer = api.post(roomActionPath(action, roomId), onlyTo = server)
        (answer as? JsonObject)?.get("ok")?.jsonPrimitive?.booleanOrNull != false
    }.onFailure(::noteRoomRefusal).getOrDefault(false)

    /**
     * Stop casting without a hand-back (a "play here" while casting): stop
     * watching the room, point the controls at this phone, and pause the
     * room in the background; [onLeft] hears whether the pause happened.
     * Returns the room that was left, if any.
     */
    private fun leaveRoom(onLeft: ((room: String, paused: Boolean) -> Unit)? = null): String? {
        val room = (_target.value as? PlayTarget.Room)?.roomId ?: return null
        remotePollJob?.cancel()
        remotePollJob = null
        _remote.value = null
        _target.value = PlayTarget.Local
        val server = castHouse()
        scope.launch(Dispatchers.IO) {
            val paused = roomActionNow("pause", room, server)
            onLeft?.invoke(room, paused)
        }
        return room
    }

    /**
     * How many "play here"s ([playItems]) there have been. A change of
     * target reads it when it is PICKED and again at each step that waits
     * (the lock, a read, the cast's POST): if a play here came in between,
     * the play here won and the change stops there ([CastOutcome.Superseded])
     * — a room that already took its queue is paused again.
     */
    private val playHereGen = AtomicInteger(0)

    /** A cast that would send a room nothing. Its message is for the person. */
    class NothingToCast(message: String) : Exception(message)

    /**
     * What a cast right now would send: the library tracks from the current
     * one on, starting at the current position. While already casting, from
     * where that room has got to rather than where the phone stopped
     * ([CastPlanner.planFor], JVM-tested).
     */
    fun castPlan(): CastPlan =
        // The player's own position, not the 500 ms tick's copy of it.
        CastPlanner.planFor(
            _queue.value, _index.value, exoPlayer.currentPosition / 1000.0, _target.value, _remote.value,
        )

    /**
     * Hand the queue to a satellite room (see [CastPlan]), or with null come
     * back to this device ([castHere]). Throws [NothingToCast] when the queue
     * has nothing a room can play, and then leaves the target alone: the
     * player never reads "casting" for a room that was sent nothing.
     *
     * From another room, the plan follows where THAT room has got to (read
     * afresh first), and the room being left is paused once the new one has
     * taken the queue. The room starts the way the player it takes over
     * from was: playing, or PAUSED there when the phone (or the room left)
     * was paused — Spotify Connect's hand-off. Before 2026-10-01 a cast from
     * a paused phone started the room playing.
     *
     * Not cancelled with its caller: the cast menu's scope ends as soon as
     * the person leaves the player tab — very often to "play here" from the
     * library — and a cast cut off mid-POST left a room playing that nothing
     * watched or paused. It runs to the end and then says what happened.
     */
    suspend fun castTo(roomId: String?): CastOutcome {
        val gen = playHereGen.get()
        return withContext(NonCancellable) {
            castLock.withLock {
                when {
                    playHereGen.get() != gen -> CastOutcome.Superseded(roomId)
                    roomId == null -> castHere(gen)
                    else -> castToRoom(roomId, gen)
                }
            }
        }
    }

    /**
     * One change of target at a time. The cast menu closes as soon as a
     * room is picked, and a cast takes seconds (the room readies its stream
     * first), so a second pick can come while the first is still on its way.
     * Before 2026-10-01 both then started from the target as it was: office
     * then den from this phone started BOTH rooms, office playing on with
     * nothing watching or pausing it; office then "this device" said
     * "playing on this device" and then cast to office anyway. Now the
     * second pick waits for the first and starts from where it left things:
     * room to room (office is paused) or back here (office is paused).
     */
    private val castLock = Mutex()

    private suspend fun castToRoom(roomId: String, gen: Int): CastOutcome {
        val from = (_target.value as? PlayTarget.Room)?.roomId
        // The room being left is on the server its cast went to.
        val leftOn = castHouse()
        if (from != null) {
            readRoom(from, onlyTo = leftOn)?.let { _remote.value = it }
            if (playHereGen.get() != gen) return CastOutcome.Superseded(roomId)
        }
        val plan = castPlan()
        CastPlanner.refusal(plan)?.let { throw NothingToCast(it) }
        val playing = if (from != null) {
            // A room that can't be read at all is taken to be playing, as before.
            _remote.value?.takeIf { it.roomId == from }?.let { it.state == "play" } ?: true
        } else {
            exoPlayer.playWhenReady &&
                exoPlayer.playbackState != Player.STATE_ENDED && exoPlayer.playbackState != Player.STATE_IDLE
        }
        // Where this cast goes ([sendCast] reads the same), for its undoing.
        val sentTo = api.baseUrl
        val sentFrom = activeServer
        if (!sendCast(roomId, plan, startPaused = !playing, gen = gen)) {
            return CastOutcome.Superseded(roomId, sent = true, undone = roomActionNow("pause", roomId, whereNow(sentTo, sentFrom)))
        }
        val left = from?.takeIf { it != roomId } ?: return CastOutcome.ToRoom(plan, roomId, paused = !playing)
        return CastOutcome.ToRoom(plan, roomId, left, leftPaused = roomActionNow("pause", left, whereNow(leftOn, sentFrom)), paused = !playing)
    }

    /**
     * While casting: start the room on queue entry [i] (a tapped queue row).
     * Waits in line with the casts, and a play here meanwhile wins the same
     * way ([CastOutcome.Superseded]).
     */
    suspend fun castFrom(i: Int): CastOutcome {
        val gen = playHereGen.get()
        return withContext(NonCancellable) {
            castLock.withLock {
                val room = (_target.value as? PlayTarget.Room)?.roomId
                    ?: if (playHereGen.get() != gen) return@withLock CastOutcome.Superseded(null)
                    else throw NothingToCast("not casting to a room")
                val item = _queue.value.getOrNull(i) ?: throw NothingToCast("that queue entry is gone")
                CastPlanner.refusal(item)?.let { throw NothingToCast(it) }
                val plan = CastPlanner.plan(_queue.value, i, 0.0)
                if (!sendCast(room, plan, startPaused = false, gen = gen)) {
                    CastOutcome.Superseded(room, sent = true, undone = roomActionNow("pause", room))
                } else {
                    CastOutcome.ToRoom(plan, room)
                }
            }
        }
    }

    /**
     * Back to this phone from a room: pause the room, move the phone's queue
     * to where the room had got to (its track and elapsed time,
     * [CastPlanner.handBack]), and play on the phone only if the room was
     * playing AND took the pause — never two players at once, and never a
     * "playing" toast over a silent phone ([CastOutcome.Here.note]). A play
     * here that came meanwhile has already done all of that its own way,
     * and the phone is left to it.
     */
    private suspend fun castHere(gen: Int): CastOutcome {
        val room = (_target.value as? PlayTarget.Room)?.roomId
            ?: return CastOutcome.Here(left = null, playing = exoPlayer.isPlaying)
        // Where the room is now; the last poll's reading if that fails.
        val server = castHouse()
        val reading = readRoom(room, onlyTo = server) ?: _remote.value?.takeIf { it.roomId == room }
        val wasPlaying = reading?.state == "play"
        val paused = roomActionNow("pause", room, server)
        if (playHereGen.get() != gen) return CastOutcome.Superseded(null)
        remotePollJob?.cancel()
        remotePollJob = null
        val queue = _queue.value
        if (queue.isNotEmpty()) {
            val at = CastPlanner.handBack(queue, _index.value, reading)
            val posMs = at.positionSec?.let { (it * 1000).toLong() }
            if (at.index < exoPlayer.mediaItemCount) {
                when {
                    posMs != null -> exoPlayer.seekTo(at.index, posMs)
                    at.index != exoPlayer.currentMediaItemIndex -> exoPlayer.seekTo(at.index, 0L)
                }
            }
            _index.value = at.index
            at.positionSec?.let { _positionSec.value = it }
        }
        _target.value = PlayTarget.Local
        _remote.value = null
        // Up next comes home with the music: the session the room carried
        // on moves back to this phone (or is dropped when the room no
        // longer has it).
        upNext?.handBack()
        val play = wasPlaying && paused && queue.isNotEmpty()
        if (play) resumeLocal()
        return CastOutcome.Here(
            left = room, playing = play, leftPaused = paused,
            leftWasPlaying = wasPlaying, queued = queue.isNotEmpty(),
        )
    }

    /**
     * Send [plan] to [roomId] and, once the room has taken it, make it the
     * target. False — and nothing here touched — when a play here ([gen]
     * moved on) came while the room was taking it; the caller pauses the
     * room again.
     */
    private suspend fun sendCast(roomId: String, plan: CastPlan, startPaused: Boolean, gen: Int): Boolean {
        // The room is this server's: the cast and its watching are pinned to
        // it ([startRemotePoll]).
        val server = api.baseUrl
        val sentFrom = activeServer
        api.post("/api/music/play-tracks", onlyTo = server, body = buildJsonObject {
            put("room_id", roomId)
            put("track_ids", kotlinx.serialization.json.buildJsonArray {
                plan.trackIds.forEach { add(kotlinx.serialization.json.JsonPrimitive(it)) }
            })
            // A server from before start_sec ignores it and starts the
            // track from the top; the track itself is still the right one.
            if (plan.startSec > 0) put("start_sec", plan.startSec)
            // The room waits paused there until play (a core from before
            // 2026-10-01 ignores it and plays, as every cast used to).
            if (startPaused) put("start_paused", true)
            // Up next goes with the queue (P4): this phone's session carries
            // on in the room, whose server refills it there; without one the
            // room arms its own. Autoplay and whose mix it is go too.
            upNext?.castFields(this)
        })
        if (playHereGen.get() != gen) return false
        // Only once the room has taken it: a failed cast leaves the phone
        // playing and the target where it was.
        exoPlayer.pause()
        // The phone's queue position follows the room's start, so the
        // highlighted row is the one the room is on, and coming back to this
        // device picks up from there.
        if (plan.startIndex >= 0 && plan.startIndex != exoPlayer.currentMediaItemIndex &&
            plan.startIndex < exoPlayer.mediaItemCount
        ) {
            exoPlayer.seekTo(plan.startIndex, plan.startSec * 1000L)
        }
        if (plan.startIndex >= 0) _index.value = plan.startIndex
        // A reading of the room being left says nothing about this one.
        if (_remote.value?.roomId != roomId) _remote.value = null
        _target.value = PlayTarget.Room(roomId)
        startRemotePoll(roomId, server)
        // The house moved while the room was taking it: go on at the new address.
        activeServer?.let { followCast(sentFrom, it) }
        return true
    }

    /** [roomId]'s now-playing row, read now; null when it can't be read. */
    private suspend fun readRoom(roomId: String, onlyTo: String? = null): RemoteNowPlaying? = runCatching {
        api.get("/api/music/now-playing", onlyTo = onlyTo).jsonArray
            .map { it.jsonObject }
            .firstOrNull { it["room_id"]?.jsonPrimitive?.contentOrNull == roomId }
            ?.let { remoteFrom(roomId, it) }
    }.getOrNull()

    private fun remoteFrom(roomId: String, row: kotlinx.serialization.json.JsonObject): RemoteNowPlaying {
        val song = row["song"] as? kotlinx.serialization.json.JsonObject
        return RemoteNowPlaying(
            roomId = roomId,
            state = row["state"]?.jsonPrimitive?.contentOrNull ?: "stop",
            title = song?.get("title")?.jsonPrimitive?.contentOrNull,
            artist = song?.get("artist")?.jsonPrimitive?.contentOrNull,
            elapsedSec = row["elapsed_sec"]?.jsonPrimitive?.doubleOrNull ?: 0.0,
            durationSec = song?.get("duration_sec")?.jsonPrimitive?.doubleOrNull,
            trackId = row["track_id"]?.jsonPrimitive?.longOrNull,
            readAtMs = SystemClock.elapsedRealtime(),
            group = (row["group"] as? kotlinx.serialization.json.JsonObject)?.let {
                runCatching { DomovoiJson.decodeFromJsonElement(NowPlayingGroup.serializer(), it) }.getOrNull()
            },
        )
    }

    /**
     * Watches [roomId] on [server], the server the cast went to, and only
     * there. The poll starts on another thread a moment after the cast, and
     * the app may have moved to another server by then (its address changes
     * a moment before [serverChanged] cancels this): unpinned, that first
     * read went to the NEW server, asking it about the old one's room
     * (core-0101, PlayerServerSwitchTest's flake).
     */
    private fun startRemotePoll(roomId: String, server: String) {
        remotePollJob?.cancel()
        castServer = server
        // A (re-)cast: what was asked before it is the old queue's.
        dropReadingsAsked()
        remotePollJob = scope.launch(Dispatchers.IO) {
            while (isActive) {
                readAndShow(roomId, server)
                delay(2000)
            }
        }
    }

    // ---- the media session ------------------------------------------------------
    /**
     * The player the media notification, the lock screen and headset
     * buttons drive. While casting it acts on the ROOM and shows the room
     * ([CastAwarePlayer]); before 2026-10-01 the session held the ExoPlayer
     * itself, so a lock-screen "play" started the phone under a playing room.
     */
    /** [sessionPlayer], once something asked for it. */
    private var session: CastAwarePlayer? = null

    /** [sessionPlayer] if the media service has made it, without making it
     *  (and the ExoPlayer under it): the Now Playing widget reads it, and
     *  with none nothing has played in this process. Main thread. */
    val sessionPlayerOrNull: CastAwarePlayer? get() = session

    val sessionPlayer: CastAwarePlayer by lazy {
        CastAwarePlayer(exoPlayer, this).also { p ->
            session = p
            // The session reads the player's getters only when told
            // something changed; a room's play state and track change
            // without the ExoPlayer knowing, so say so whenever they do.
            scope.launch {
                combine(_target, _remote) { t, r ->
                    listOf(t, r?.roomId, r?.state, r?.title, r?.artist, r?.trackId)
                }.distinctUntilChanged().collect { p.refresh() }
            }
        }
    }
}

internal const val ROOM_RECONNECT_TEXT = "Reconnect to the house to control this room."

/** `/api/music/<action>/<room>`, the room id escaped as ONE path segment: a
 *  `/`, `?`, `#` or `%` in it must not change which URL this is. */
internal fun roomActionPath(action: String, roomId: String): String =
    "/api/music/$action/${com.domovoi.app.ui.screens.music.pathSegment(roomId)}"

/** How long [PlayerController.settleForPersonChange] may hold up a change
 *  of owner: a server out of reach must not keep the blocking screen up. */
const val SETTLE_TIMEOUT_MS = 4_000L
