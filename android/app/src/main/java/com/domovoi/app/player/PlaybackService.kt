package com.domovoi.app.player

import android.app.PendingIntent
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.util.Log
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DataSourceBitmapLoader
import androidx.media3.datasource.DefaultDataSource
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.session.CacheBitmapLoader
import androidx.media3.session.CommandButton
import androidx.media3.session.MediaController
import androidx.media3.session.MediaSession
import androidx.media3.session.MediaSessionService
import androidx.media3.session.SessionCommand
import androidx.media3.session.SessionResult
import androidx.media3.session.SessionToken
import com.domovoi.app.DomovoiApplication
import com.domovoi.app.MainActivity
import com.google.common.util.concurrent.Futures
import com.google.common.util.concurrent.ListenableFuture
import kotlinx.coroutines.launch

/**
 * Foreground media service: exposes the shared player through a
 * MediaSession so playback survives backgrounding and shows the standard
 * media notification with transport controls (the Media Session API analog
 * of the web player). While casting, those controls drive the room
 * ([CastAwarePlayer]).
 *
 * Exported, as every MediaSessionService is, so the system's media
 * controls can find it — which means any app on the phone can bind to it
 * too. What such a controller may do is decided by [SessionAccess]: a
 * foreign package is turned away, and nobody admitted gets to choose what
 * plays (security round 3, A6-01).
 */
@UnstableApi
class PlaybackService : MediaSessionService() {
    private var session: MediaSession? = null

    override fun onCreate() {
        super.onCreate()
        running = true
        // Not the ExoPlayer itself: while casting, the notification and the
        // lock screen act on the room (CastAwarePlayer).
        val player = (application as DomovoiApplication).container.player.sessionPlayer
        val openApp = PendingIntent.getActivity(
            this, 0,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        session = MediaSession.Builder(this, player)
            .setSessionActivity(openApp)
            .setBitmapLoader(artworkLoader())
            .setCallback(AccessCallback(packageName))
            .build()
        // The UI drives ExoPlayer directly (the app's own code never connects
        // a MediaController), so onGetSession fires only for the system's
        // controllers — the session must be added explicitly or the service
        // owns nothing and never posts the media notification.
        addSession(session!!)
        player.addListener(buttonsFollowTheItem)
        showButtons()
        // The Now Playing widget mirrors this session: its player, and the
        // skip buttons shown with it (widget/NowPlayingWidgets.kt).
        com.domovoi.app.widget.NowPlayingWidgets.follow(this, player)
        followListenAlong()
    }

    // ---- listening along ------------------------------------------------------
    private val serviceScope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.SupervisorJob() + kotlinx.coroutines.Dispatchers.Main)

    /**
     * While the phone listens along (listenalong/ListenAlong.kt) the session
     * holds the listen-along player instead: the notification and the lock
     * screen show the room's music with the bar's controls, and the stream
     * plays on in the background. The phone's own player comes back when
     * listening ends.
     */
    private fun followListenAlong() {
        val container = (application as DomovoiApplication).container
        val listen = container.listenAlong
        serviceScope.launch {
            listen.state.collect { st ->
                val s = session ?: return@collect
                val want: Player = if (st is com.domovoi.app.listenalong.ListenState.On) container.listenAlongPlayer else container.player.sessionPlayer
                if (s.player !== want) {
                    s.player.removeListener(buttonsFollowTheItem)
                    s.player = want
                    com.domovoi.app.widget.NowPlayingWidgets.follow(this@PlaybackService, want)
                    if (want === container.player.sessionPlayer) {
                        want.addListener(buttonsFollowTheItem)
                        shownButtons = null
                        showButtons()
                    } else {
                        shownButtons = emptyList()
                        s.setMediaButtonPreferences(emptyList())
                        com.domovoi.app.widget.NowPlayingWidgets.buttonsShown(emptyList())
                    }
                }
                (want as? com.domovoi.app.listenalong.ListenAlongPlayer)?.refresh()
            }
        }
    }

    // ---- the kind's own buttons ---------------------------------------------
    /** The skip buttons on show now (SessionMedia.buttons); null before the first. */
    private var shownButtons: List<SessionMedia.Button>? = null

    /**
     * A book or a podcast episode gets skip back and forward in the
     * notification and on the lock screen; music and stations don't. The
     * buttons follow the item (and a cast, where nothing skips).
     */
    private val buttonsFollowTheItem = object : Player.Listener {
        override fun onEvents(player: Player, events: Player.Events) {
            if (events.containsAny(
                    Player.EVENT_MEDIA_ITEM_TRANSITION,
                    Player.EVENT_TIMELINE_CHANGED,
                    Player.EVENT_MEDIA_METADATA_CHANGED,
                    Player.EVENT_AVAILABLE_COMMANDS_CHANGED,
                )
            ) {
                showButtons()
            }
        }
    }

    /** The seconds the skip back on show goes ([SessionMedia.skipSeconds]):
     *  a book's 30, an episode's 15. */
    private var shownBackSec = 0

    private fun showButtons() {
        val controller = (application as DomovoiApplication).container.player
        val item = controller.current
        val want = SessionMedia.buttons(item, casting = controller.target.value is PlayTarget.Room)
        val backSec = SessionMedia.skipSeconds(SessionMedia.Button.SkipBack, item)
        if (want == shownButtons && backSec == shownBackSec) return
        shownButtons = want
        shownBackSec = backSec
        com.domovoi.app.widget.NowPlayingWidgets.buttonsShown(want)
        session?.setMediaButtonPreferences(want.map { commandButton(it, item) })
    }

    /** A skip button with the seconds it moves for [item], on its icon and in
     *  its spoken name. */
    private fun commandButton(button: SessionMedia.Button, item: PlayItem?): CommandButton {
        val sec = SessionMedia.skipSeconds(button, item)
        val builder = when (button) {
            SessionMedia.Button.SkipBack -> CommandButton.Builder(
                when (sec) {
                    30 -> CommandButton.ICON_SKIP_BACK_30
                    15 -> CommandButton.ICON_SKIP_BACK_15
                    else -> CommandButton.ICON_SKIP_BACK
                },
            ).setDisplayName("back $sec seconds")
            SessionMedia.Button.SkipForward -> CommandButton.Builder(
                when (sec) {
                    30 -> CommandButton.ICON_SKIP_FORWARD_30
                    15 -> CommandButton.ICON_SKIP_FORWARD_15
                    else -> CommandButton.ICON_SKIP_FORWARD
                },
            ).setDisplayName("forward $sec seconds")
        }
        return builder.setSessionCommand(SessionCommand(button.action, Bundle.EMPTY)).build()
    }

    /**
     * Loads the notification / lock-screen artwork (each item's
     * MediaMetadata.artworkUri: a library track's
     * /api/music/library/{id}/cover?size=xl, SessionMedia.artwork)
     * through the app's one OkHttpClient, as playback itself does. Media3's
     * default loader opens its own connection, outside the cleartext policy
     * (net/CleartextPolicy.kt) and without the device token. content:// art
     * for songs on the phone still loads through DefaultDataSource. Decoded
     * at most 1024 px on a side, so a print-size embedded scan doesn't land
     * in the notification as a 36 MB bitmap.
     */
    private fun artworkLoader(): CacheBitmapLoader {
        val http = (application as DomovoiApplication).container.api.http
        val source = DefaultDataSource.Factory(this, OkHttpDataSource.Factory(http))
        return CacheBitmapLoader(
            DataSourceBitmapLoader(
                DataSourceBitmapLoader.DEFAULT_EXECUTOR_SERVICE.get(), source, null, ARTWORK_MAX_PX,
            ),
        )
    }

    override fun onGetSession(controllerInfo: MediaSession.ControllerInfo): MediaSession? = session

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        // Started for real: by the app, or by media3 itself as it moves the
        // service into the foreground for playback. A controller that only
        // bound the service to bring it up ([wake]) can let go now.
        letGo()
        return super.onStartCommand(intent, flags, startId)
    }

    override fun onTaskRemoved(rootIntent: Intent?) {
        // Swiping the app away stops playback and dismisses the media
        // notification. clearQueue() also flushes the podcast/audiobook
        // resume position before tearing down. Listening along leaves.
        (application as DomovoiApplication).container.listenAlong.leave()
        (application as DomovoiApplication).container.player.clearQueue()
        stopSelf()
    }

    override fun onDestroy() {
        running = false
        letGo()
        serviceScope.coroutineContext[kotlinx.coroutines.Job]?.cancel()
        session?.player?.removeListener(buttonsFollowTheItem)
        // No session now: the widget shows what is left (the queue with play,
        // or nothing playing).
        com.domovoi.app.widget.NowPlayingWidgets.follow(this, null)
        session?.release()
        session = null
        super.onDestroy()
    }

    /**
     * The session's door: [SessionAccess] decides who comes in and with
     * which commands, and the two ways a controller could hand the player
     * a media item of its own are closed for everyone. media3's defaults
     * would accept every controller with every player command and pass any
     * item that carries a URI straight to the player — whose data source is
     * the app's authenticated client.
     */
    private class AccessCallback(private val ownPackage: String) : MediaSession.Callback {
        override fun onConnect(
            session: MediaSession,
            controller: MediaSession.ControllerInfo,
        ): MediaSession.ConnectionResult {
            val caller = SessionAccess.Caller(
                packageName = controller.packageName,
                ownPackage = ownPackage,
                isMediaNotificationController = session.isMediaNotificationController(controller),
                isAutomotiveController = session.isAutomotiveController(controller),
                isAutoCompanionController = session.isAutoCompanionController(controller),
                isTrustedBySystem = controller.isTrusted,
            )
            if (!SessionAccess.admits(caller)) {
                Log.w(TAG, SessionAccess.refusalLine(caller))
                return MediaSession.ConnectionResult.reject()
            }
            return MediaSession.ConnectionResult.AcceptedResultBuilder(session)
                .setAvailablePlayerCommands(
                    SessionAccess.playerCommandsFor(MediaSession.ConnectionResult.DEFAULT_PLAYER_COMMANDS),
                )
                // The skip buttons' commands: a seek on what already plays,
                // never a choice of what plays.
                .setAvailableSessionCommands(
                    MediaSession.ConnectionResult.DEFAULT_SESSION_COMMANDS.buildUpon()
                        .add(SessionCommand(SessionMedia.ACTION_SKIP_BACK, Bundle.EMPTY))
                        .add(SessionCommand(SessionMedia.ACTION_SKIP_FORWARD, Bundle.EMPTY))
                        .build(),
                )
                .build()
        }

        /** A skip button pressed in the notification, on the lock screen or
         *  in the car: the session's player skips (and a station stays put). */
        override fun onCustomCommand(
            session: MediaSession,
            controller: MediaSession.ControllerInfo,
            customCommand: SessionCommand,
            args: Bundle,
        ): ListenableFuture<SessionResult> {
            val done = SessionMedia.perform(customCommand.customAction, session.player)
            return Futures.immediateFuture(
                SessionResult(if (done) SessionResult.RESULT_SUCCESS else SessionResult.RESULT_ERROR_NOT_SUPPORTED),
            )
        }

        override fun onAddMediaItems(
            mediaSession: MediaSession,
            controller: MediaSession.ControllerInfo,
            mediaItems: MutableList<MediaItem>,
        ): ListenableFuture<MutableList<MediaItem>> = refused()

        override fun onSetMediaItems(
            mediaSession: MediaSession,
            controller: MediaSession.ControllerInfo,
            mediaItems: MutableList<MediaItem>,
            startIndex: Int,
            startPositionMs: Long,
        ): ListenableFuture<MediaSession.MediaItemsWithStartPosition> = refused()

        private fun <T> refused(): ListenableFuture<T> =
            Futures.immediateFailedFuture(
                UnsupportedOperationException("this session does not take media items from controllers"),
            )
    }

    companion object {
        private const val ARTWORK_MAX_PX = 1024
        private const val TAG = "PlaybackService"

        /**
         * Whether the service is up (between onCreate and onDestroy), and so
         * the media session and its notification with it. Android stops the
         * service about a minute after a pause with the app in the
         * background, while the player keeps its queue, ready to play
         * ([PlayerController] starts it again before playing). Main thread.
         */
        @Volatile
        var running = false
            private set

        /** The controller holding the service up after [wake]; null when none. */
        private var waking: com.google.common.util.concurrent.ListenableFuture<MediaController>? = null

        /**
         * Bring the service and its session up when Android refuses to start
         * it (the app is in the background: a play from outside the app, a
         * minute after it was left). Binding is allowed where starting
         * is not: a MediaController connecting to the service's session
         * creates the service, and media3 then starts it in the foreground,
         * with its notification, once the player plays. The controller lets
         * go when the service is started for real ([onStartCommand]), or when
         * the queue is cleared ([letGo]). Main thread.
         */
        fun wake(context: Context) {
            if (running || waking != null) return
            val token = SessionToken(context, ComponentName(context, PlaybackService::class.java))
            waking = MediaController.Builder(context, token).buildAsync()
        }

        /** Release [wake]'s controller, if there is one. Main thread. */
        fun letGo() {
            val w = waking ?: return
            waking = null
            MediaController.releaseFuture(w)
        }
    }
}
