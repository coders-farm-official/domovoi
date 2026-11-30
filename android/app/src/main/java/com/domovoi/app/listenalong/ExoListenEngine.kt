package com.domovoi.app.listenalong

import android.content.Context
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import okhttp3.OkHttpClient

/**
 * Plays a room's live stream (MP3, 192 kbit/s, from the room's music player
 * on the house) for listening along, on an ExoPlayer of its own: the
 * phone's player keeps its queue untouched underneath.
 *
 * The forward buffer is kept short (LISTEN-ALONG.md §3: about 1–2 s), so the
 * phone stays about that far behind the rooms. It never seeks to align: a
 * live stream already carries every skip and pause as it happens.
 * [C.WAKE_MODE_NETWORK] keeps the Wi-Fi and the CPU up while it plays with
 * the screen off, which also keeps the heartbeat going.
 */
class ExoListenEngine(private val context: Context, private val http: OkHttpClient) : ListenEngine {
    override var events: ListenEngine.Events? = null

    private var built: ExoPlayer? = null

    /** The ExoPlayer, built on first use (on the main thread). */
    val player: ExoPlayer get() = built ?: build().also { built = it }

    private fun build(): ExoPlayer {
        // OkHttp alone, as room mode's player (RoomAudio): only http(s)
        // opens. A DefaultDataSource would also open file:, content:,
        // asset:, data: and android.resource: URLs (R7-APP-2).
        val source = OkHttpDataSource.Factory(http)
        return ExoPlayer.Builder(context)
            .setMediaSourceFactory(DefaultMediaSourceFactory(source))
            .setLoadControl(
                DefaultLoadControl.Builder()
                    .setBufferDurationsMs(MIN_BUFFER_MS, MAX_BUFFER_MS, START_BUFFER_MS, REBUFFER_MS)
                    .build(),
            )
            .setAudioAttributes(
                AudioAttributes.Builder().setUsage(C.USAGE_MEDIA).setContentType(C.AUDIO_CONTENT_TYPE_MUSIC).build(),
                /* handleAudioFocus = */ true,
            )
            .setHandleAudioBecomingNoisy(true)
            .setWakeMode(C.WAKE_MODE_NETWORK)
            .build()
            .also { p ->
                p.addListener(object : Player.Listener {
                    override fun onPlayerError(error: PlaybackException) {
                        events?.onDropped()
                    }

                    override fun onPlaybackStateChanged(state: Int) {
                        // A live stream has no end: an ending is a drop.
                        if (state == Player.STATE_ENDED && current != null) events?.onDropped()
                    }

                    override fun onIsPlayingChanged(isPlaying: Boolean) {
                        if (isPlaying) events?.onPlaying()
                    }
                })
            }
    }

    /** The stream playing (or being opened); null when stopped. */
    @Volatile var current: String? = null
        private set

    override fun play(url: String) {
        current = url
        val item = MediaItem.Builder()
            .setUri(url)
            .setMediaId("listen-along")
            .setMediaMetadata(MediaMetadata.Builder().setIsPlayable(true).build())
            .build()
        player.setMediaItem(item)
        player.prepare()
        player.play()
    }

    override fun aheadMs(): Long? = built?.takeIf { current != null }?.totalBufferedDuration

    override fun stop() {
        current = null
        // Not built yet: nothing to stop (and nothing to build for it).
        val p = built ?: return
        p.stop()
        p.clearMediaItems()
    }

    companion object {
        /** The forward buffer, ms (LISTEN-ALONG.md §3). */
        const val MIN_BUFFER_MS = 1_000
        const val MAX_BUFFER_MS = 2_000
        const val START_BUFFER_MS = 500
        const val REBUFFER_MS = 1_000
    }
}
