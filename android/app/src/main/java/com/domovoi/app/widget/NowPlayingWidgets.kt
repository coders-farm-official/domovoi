package com.domovoi.app.widget

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.util.Log
import android.util.SizeF
import android.view.View
import android.widget.RemoteViews
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DataSourceBitmapLoader
import androidx.media3.datasource.DefaultDataSource
import androidx.media3.datasource.okhttp.OkHttpDataSource
import com.domovoi.app.DomovoiApplication
import com.domovoi.app.MainActivity
import com.domovoi.app.R
import com.domovoi.app.alerts.EXTRA_ROUTE
import com.domovoi.app.net.HouseholdLock
import com.domovoi.app.player.PlayTarget
import com.domovoi.app.player.SessionMedia
import com.google.common.util.concurrent.FutureCallback
import com.google.common.util.concurrent.Futures
import java.util.concurrent.Executor
import kotlinx.coroutines.launch

/** What the widget's tap asks MainActivity for: the full player (DockedPlayer). */
const val PLAYER_ROUTE = "player"

/**
 * Keeps every Now Playing widget on the home screen in step with the media
 * session ([NowPlayingModel], [NowPlayingSource]).
 *
 * Event-driven: PlaybackService hands over the player its session holds
 * ([follow]) and the skip buttons it shows ([buttonsShown]); a change the
 * session hears (play, pause, a new item, a room's reading, a book's last
 * chapter) redraws the widgets, coalesced over [DEBOUNCE_MS]. While something
 * with a length plays, the progress bar moves every
 * [NowPlayingModel.TICK_MS] (sooner for a book's next chapter), only while
 * the screen is on, on the main thread's own timer — no alarm, no wake-up,
 * and nothing at all when no widget is placed. A redraw that would draw
 * the same thing sends the launcher nothing.
 *
 * Artwork is loaded once per picture through the app's own HTTP client (the
 * device token and the cleartext policy, as the notification's artwork
 * loader) and decoded at most [ART_MAX_PX] on a side.
 *
 * Main thread throughout.
 */
@UnstableApi
object NowPlayingWidgets {
    private const val TAG = "NowPlayingWidgets"
    private const val DEBOUNCE_MS = 250L

    /** The largest artwork kept for the widget, in pixels on a side. */
    const val ART_MAX_PX = 320

    /** At or above this width (dp) a widget shows everything; below it, the
     *  art and play/pause. */
    const val WIDE_MIN_DP = 200f

    private const val ACTION_PREFIX = "com.domovoi.app.widget.NOW_PLAYING."

    private val main = Handler(Looper.getMainLooper())
    private val onMain = Executor { main.post(it) }

    private var appContext: Context? = null
    private var started = false

    /** The player the media session holds now; null while there is no session. */
    private var followed: Player? = null

    /** The skip buttons the session shows in the notification now. */
    private var buttons: List<SessionMedia.Button> = emptyList()

    private var lastView: NowPlayingView? = null
    private var lastArt: Bitmap? = null

    private var artUri: String? = null
    private var artBitmap: Bitmap? = null
    private var loader: DataSourceBitmapLoader? = null

    private val listener = object : Player.Listener {
        override fun onEvents(player: Player, events: Player.Events) = refreshSoon()
    }

    private val redraw = Runnable { render(force = false) }

    /** The progress bar's step while something plays. With the screen off
     *  nobody sees the home screen: it only waits for the next step. */
    private val tick: Runnable = object : Runnable {
        override fun run() {
            val ctx = appContext ?: return
            val screenOn = ctx.getSystemService(PowerManager::class.java)?.isInteractive ?: true
            if (screenOn) render(force = false) else main.postDelayed(this, NowPlayingModel.TICK_MS)
        }
    }

    /** Once, from DomovoiApplication: draw the widgets as this process finds
     *  things (nothing playing yet, or room mode), and again whenever room
     *  mode starts or ends. */
    fun start(context: Context) {
        if (started) return
        started = true
        appContext = context.applicationContext
        HouseholdLock.onChange { refreshSoon() }
        // The queue cleared, the player closed, a cast started or ended:
        // redrawn even with no media session to say so (160-0021 F2).
        val controller = (context.applicationContext as DomovoiApplication).container.player
        watch.launch { NowPlayingSource.loadedChanges(controller).collect { refreshSoon() } }
        refreshSoon()
    }

    /** Where [start] follows the phone's player; lives as long as the app. */
    private val watch = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.SupervisorJob() + kotlinx.coroutines.Dispatchers.Main)

    /** PlaybackService: its session now holds [player] (null: the service is
     *  going). */
    fun follow(context: Context, player: Player?) {
        appContext = context.applicationContext
        if (followed === player) return
        followed?.removeListener(listener)
        followed = player
        player?.addListener(listener)
        if (player == null) buttons = emptyList()
        refreshSoon()
    }

    /** PlaybackService: the skip buttons the notification shows now. */
    internal fun buttonsShown(shown: List<SessionMedia.Button>) {
        if (shown == buttons) return
        buttons = shown
        refreshSoon()
    }

    /** Redraw shortly; any thread. */
    fun refreshSoon() {
        main.removeCallbacks(redraw)
        main.postDelayed(redraw, DEBOUNCE_MS)
    }

    /** Redraw every widget now, even if nothing changed (one was placed,
     *  resized, or the launcher asked). */
    fun refreshNow(context: Context) {
        appContext = context.applicationContext
        main.removeCallbacks(redraw)
        render(force = true)
    }

    /** The control a widget button's broadcast names; null for any other. */
    fun controlOf(action: String?): WidgetControl? =
        action?.takeIf { it.startsWith(ACTION_PREFIX) }
            ?.removePrefix(ACTION_PREFIX)
            ?.let { name -> WidgetControl.entries.firstOrNull { it.name == name } }

    /**
     * A widget button was pressed: run it, if the widget as it stands now
     * still offers it (a widget drawn before the app's process ended, or for
     * an older state, offers nothing it can't do — it is redrawn instead).
     */
    fun perform(context: Context, control: WidgetControl) {
        appContext = context.applicationContext
        if (HouseholdLock.roomModeActive) {
            refreshNow(context)
            return
        }
        val app = (context.applicationContext as DomovoiApplication).container
        val view = NowPlayingModel.view(stateNow(context), roomMode = false)
        if (!NowPlayingModel.offers(view, control)) {
            refreshNow(context)
            return
        }
        val player = followed ?: app.player.sessionPlayerOrNull
        runCatching {
            NowPlayingSource.perform(control, player, live = followed != null, resumeHere = { app.player.resume() })
        }.onFailure { Log.w(TAG, "widget $control failed", it) }
        refreshSoon()
    }

    // ---- reading ---------------------------------------------------------------

    /** The session as it stands; null with no player (nothing played yet). */
    private fun stateNow(context: Context): SessionState? {
        val app = (context.applicationContext as DomovoiApplication).container
        val controller = app.player
        val own = controller.sessionPlayerOrNull
        val player = followed ?: own ?: return null
        val ownInfo = if (player === own) {
            NowPlayingSource.Own(controller.current, controller.target.value is PlayTarget.Room)
        } else {
            null
        }
        return NowPlayingSource.read(player, ownInfo, live = followed != null, buttons = buttons)
    }

    // ---- drawing -----------------------------------------------------------------

    private fun widgetIds(context: Context): IntArray = runCatching {
        AppWidgetManager.getInstance(context).getAppWidgetIds(ComponentName(context, NowPlayingWidget::class.java))
    }.getOrDefault(IntArray(0))

    private fun render(force: Boolean) {
        main.removeCallbacks(tick)
        val ctx = appContext ?: return
        val ids = widgetIds(ctx)
        if (ids.isEmpty()) {
            lastView = null
            lastArt = null
            dropArt()
            return
        }
        val roomMode = HouseholdLock.roomModeActive
        val state = if (roomMode) null else runCatching { stateNow(ctx) }.onFailure { Log.w(TAG, "read failed", it) }.getOrNull()
        val view = NowPlayingModel.view(state, roomMode)
        val art = artFor(ctx, view.artworkUri)
        if (force || view != lastView || art !== lastArt) {
            lastView = view
            lastArt = art
            val mgr = AppWidgetManager.getInstance(ctx)
            for (id in ids) {
                runCatching { mgr.updateAppWidget(id, remoteViews(ctx, view, art, mgr.getAppWidgetOptions(id))) }
                    .onFailure { Log.w(TAG, "update failed", it) }
            }
        }
        NowPlayingModel.nextRefreshMs(state, view)?.let { main.postDelayed(tick, it) }
    }

    private fun dropArt() {
        artUri = null
        artBitmap = null
    }

    /** The picture for [uri] if it is loaded; starts loading it otherwise
     *  (the widget redraws when it arrives). Null for none. */
    private fun artFor(context: Context, uri: String?): Bitmap? {
        if (uri == null) {
            dropArt()
            return null
        }
        if (uri == artUri) return artBitmap
        artUri = uri
        artBitmap = null
        val future = runCatching { bitmapLoader(context).loadBitmap(Uri.parse(uri)) }.getOrNull() ?: return null
        Futures.addCallback(
            future,
            object : FutureCallback<Bitmap> {
                override fun onSuccess(result: Bitmap) {
                    if (artUri != uri) return
                    artBitmap = bounded(result)
                    render(force = false)
                }

                override fun onFailure(t: Throwable) {
                    // No picture: the placeholder stays.
                }
            },
            onMain,
        )
        return null
    }

    private fun bitmapLoader(context: Context): DataSourceBitmapLoader = loader ?: run {
        val http = (context.applicationContext as DomovoiApplication).container.api.http
        DataSourceBitmapLoader(
            DataSourceBitmapLoader.DEFAULT_EXECUTOR_SERVICE.get(),
            DefaultDataSource.Factory(context.applicationContext, OkHttpDataSource.Factory(http)),
            null,
            ART_MAX_PX,
        ).also { loader = it }
    }

    /** [b] no larger than [ART_MAX_PX] on a side (the loader's subsampling
     *  stops at a power of two above it). */
    private fun bounded(b: Bitmap): Bitmap {
        val edge = maxOf(b.width, b.height)
        if (edge <= ART_MAX_PX) return b
        val scale = ART_MAX_PX.toFloat() / edge
        return Bitmap.createScaledBitmap(b, (b.width * scale).toInt().coerceAtLeast(1), (b.height * scale).toInt().coerceAtLeast(1), true)
    }

    private fun remoteViews(context: Context, view: NowPlayingView, art: Bitmap?, options: Bundle): RemoteViews {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            // The launcher picks the layout for the size the widget has now.
            return RemoteViews(
                mapOf(
                    SizeF(40f, 40f) to layout(context, view, art, small = true),
                    SizeF(WIDE_MIN_DP, 40f) to layout(context, view, art, small = false),
                ),
            )
        }
        // Older launchers: by the width they report (none yet: the default
        // size, which is wide).
        val width = options.getInt(AppWidgetManager.OPTION_APPWIDGET_MIN_WIDTH, 0)
        return layout(context, view, art, small = width in 1 until WIDE_MIN_DP.toInt())
    }

    private fun layout(context: Context, view: NowPlayingView, art: Bitmap?, small: Boolean): RemoteViews {
        val rv = RemoteViews(
            context.packageName,
            if (small) R.layout.now_playing_widget_small else R.layout.now_playing_widget_wide,
        )
        rv.setOnClickPendingIntent(android.R.id.background, openPlayer(context))
        val notice = view.notice
        if (art != null) {
            rv.setImageViewBitmap(R.id.now_playing_art, art)
        } else {
            rv.setImageViewResource(R.id.now_playing_art, R.drawable.now_playing_widget_art)
        }
        val title = when (notice) {
            Notice.NothingPlaying -> context.getString(R.string.now_playing_nothing)
            Notice.RoomMode -> context.getString(R.string.now_playing_room_mode)
            null -> view.title ?: context.getString(R.string.now_playing_untitled)
        }
        rv.setTextViewText(R.id.now_playing_title, title)
        if (small) {
            // Small: the art and play/pause. With no item, the words and a
            // small note in the art's place, centred: drawn over the art,
            // the words covered its placeholder (160-0021 F4).
            rv.setViewVisibility(R.id.now_playing_art, if (notice == null) View.VISIBLE else View.GONE)
            rv.setViewVisibility(R.id.now_playing_notice, if (notice != null) View.VISIBLE else View.GONE)
            slot(context, rv, R.id.now_playing_main, null, null, view.main)
            return rv
        }
        val subtitle = if (notice == null) view.subtitle else null
        rv.setTextViewText(R.id.now_playing_subtitle, subtitle.orEmpty())
        rv.setViewVisibility(R.id.now_playing_subtitle, if (subtitle != null) View.VISIBLE else View.GONE)
        val progress = view.progress
        if (progress != null) {
            rv.setProgressBar(R.id.now_playing_progress, NowPlayingModel.PROGRESS_STEPS, progress, false)
            rv.setViewVisibility(R.id.now_playing_progress, View.VISIBLE)
        } else {
            rv.setViewVisibility(R.id.now_playing_progress, View.INVISIBLE)
        }
        slot(context, rv, R.id.now_playing_left, R.id.now_playing_left_icon, R.id.now_playing_left_label, view.left)
        slot(context, rv, R.id.now_playing_main, null, null, view.main)
        slot(context, rv, R.id.now_playing_right, R.id.now_playing_right_icon, R.id.now_playing_right_label, view.right)
        return rv
    }

    /** One button: its icon, its words for a screen reader, the seconds on a
     *  skip, and what a press sends; gone when there is no [control]. */
    private fun slot(context: Context, rv: RemoteViews, frame: Int, icon: Int?, label: Int?, control: WidgetControl?) {
        if (control == null) {
            rv.setViewVisibility(frame, View.GONE)
            return
        }
        rv.setViewVisibility(frame, View.VISIBLE)
        rv.setImageViewResource(icon ?: frame, iconOf(control))
        rv.setContentDescription(frame, describe(context, control))
        rv.setOnClickPendingIntent(frame, controlIntent(context, control))
        if (label != null) {
            val seconds = secondsOf(control)
            rv.setTextViewText(label, seconds?.toString().orEmpty())
            rv.setViewVisibility(label, if (seconds != null) View.VISIBLE else View.GONE)
        }
    }

    private fun iconOf(control: WidgetControl): Int = when (control) {
        WidgetControl.Play -> R.drawable.now_playing_widget_play
        WidgetControl.Pause -> R.drawable.now_playing_widget_pause
        WidgetControl.Stop -> R.drawable.now_playing_widget_stop
        WidgetControl.Previous -> R.drawable.now_playing_widget_previous
        WidgetControl.Next -> R.drawable.now_playing_widget_next
        WidgetControl.SkipBack -> R.drawable.now_playing_widget_back
        WidgetControl.SkipForward -> R.drawable.now_playing_widget_forward
    }

    /** The seconds a skip moves ([NowPlayingModel.skipSeconds]), so the
     *  button says what it does. */
    private fun secondsOf(control: WidgetControl): Int? = NowPlayingModel.skipSeconds(control)

    private fun describe(context: Context, control: WidgetControl): String = when (control) {
        WidgetControl.Play -> context.getString(R.string.now_playing_play)
        WidgetControl.Pause -> context.getString(R.string.now_playing_pause)
        WidgetControl.Stop -> context.getString(R.string.now_playing_stop)
        WidgetControl.Previous -> context.getString(R.string.now_playing_previous)
        WidgetControl.Next -> context.getString(R.string.now_playing_next)
        WidgetControl.SkipBack -> context.getString(R.string.now_playing_back, secondsOf(control))
        WidgetControl.SkipForward -> context.getString(R.string.now_playing_forward, secondsOf(control))
    }

    /** The full player: MainActivity opens DockedPlayer's sheet (or the room
     *  screen, in room mode, as every way into the app does). */
    private fun openPlayer(context: Context): PendingIntent =
        PendingIntent.getActivity(
            context, REQUEST_OPEN,
            // Its own action: no other PendingIntent of the app's (a timer's,
            // whatever its request code) is ever the same intent as this.
            Intent(context, MainActivity::class.java)
                .setAction(ACTION_PREFIX + "OPEN")
                .putExtra(EXTRA_ROUTE, PLAYER_ROUTE)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

    /** A button's press: a broadcast to the widget's own receiver, which no
     *  other app can send to (not exported). */
    private fun controlIntent(context: Context, control: WidgetControl): PendingIntent =
        PendingIntent.getBroadcast(
            context, REQUEST_CONTROL + control.ordinal,
            Intent(context, NowPlayingWidget::class.java).setAction(ACTION_PREFIX + control.name),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

    private const val REQUEST_OPEN = 7_100
    private const val REQUEST_CONTROL = 7_110
}
