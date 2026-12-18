package com.domovoi.app.ui.screens.music

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.FavoriteBorder
import androidx.compose.material.icons.filled.Pause
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Shuffle
import androidx.compose.material.icons.filled.SkipNext
import androidx.compose.material.icons.filled.SkipPrevious
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.domovoi.app.net.LocalCapabilities
import com.domovoi.app.ui.components.EmptyState
import com.domovoi.app.ui.components.DomovoiCard
import com.domovoi.app.ui.components.Pill
import com.domovoi.app.ui.components.RoomChip
import com.domovoi.app.ui.components.Tone
import com.domovoi.app.ui.components.fmtDur
import com.domovoi.app.ui.components.openWebLink
import com.domovoi.app.ui.components.toneForSlug
import com.domovoi.app.ui.components.webLinkOrNull
import com.domovoi.app.ui.theme.Domovoi

/**
 * A room card's transport buttons. Each is that room's own control,
 * `POST /api/music/{action}/{room}`, sent through [control] (action, room):
 * MusicScreen's roomCtl. Previous stayed greyed out on the cards until
 * 2026-10-01, after rooms had gained a previous (`/api/music/previous`) and
 * the player tab's previous already drove the room.
 */
internal class RoomTransport(private val control: (action: String, room: String) -> Unit) {
    fun pause(room: String) = control("pause", room)
    fun resume(room: String) = control("resume", room)
    fun previous(room: String) = control("previous", room)
    fun skip(room: String) = control("skip", room)
    fun stop(room: String) = control("stop", room)
}

/** One card per provisioned room — web NPCard grid. Single column on
 *  phones, two columns on wider screens. */
@Composable
internal fun NowPlayingStrip(
    nowPlaying: List<NowPlayingRoom>,
    tick: Int,
    onPlayRandom: (String) -> Unit,
    transport: RoomTransport,
    onFavorite: (String) -> Unit,
    /** Rooms with no device connected (MUS-17/21): their card says so
     *  instead of offering "play something". */
    offline: Set<String> = emptySet(),
    /** The room's queue button ([RoomQueueSheet]); null: none. */
    onOpenQueue: ((String) -> Unit)? = null,
    /** Listen along's row under a playing room ([ListenAlongRow]); null: none. */
    listenAlong: (@Composable (NowPlayingRoom) -> Unit)? = null,
) {
    if (nowPlaying.isEmpty()) {
        DomovoiCard(Modifier.fillMaxWidth()) {
            EmptyState(
                "no rooms provisioned yet",
                "set up a room to bring it online",
            )
        }
        return
    }
    val cols = if (compactWidth()) 1 else 2
    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
        nowPlaying.chunked(cols).forEach { row ->
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                row.forEach { np ->
                    NPCard(
                        np, tick, Modifier.weight(1f),
                        onPlayRandom = onPlayRandom.takeIf { np.roomId !in offline }, transport = transport, onFavorite = onFavorite,
                        onOpenQueue = onOpenQueue, listenAlong = listenAlong,
                    )
                }
                repeat(cols - row.size) { Spacer(Modifier.weight(1f)) }
            }
        }
    }
}

@Composable
private fun NPCard(
    np: NowPlayingRoom,
    tick: Int,
    modifier: Modifier,
    /** "play something"; null: the room is offline. */
    onPlayRandom: ((String) -> Unit)?,
    transport: RoomTransport,
    onFavorite: (String) -> Unit,
    onOpenQueue: ((String) -> Unit)?,
    listenAlong: (@Composable (NowPlayingRoom) -> Unit)?,
) {
    val context = LocalContext.current
    val playing = np.state == "play" && np.song != null
    val paused = np.state == "pause" && np.song != null
    val songDur = np.song?.durationSec ?: 0.0
    val elapsed = if (playing || paused) (np.elapsedSec ?: 0.0) + (if (playing) tick else 0) else 0.0
    val progress = if (songDur > 0) (elapsed / songDur).toFloat().coerceAtMost(1f) else 0f

    DomovoiCard(modifier = modifier, padding = 14) {
        Row(
            Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            RoomChip(np.roomId)
            if (playing) Pill("live", Tone.Brand, live = true)
            if (paused) Pill("paused", Tone.Idle)
            // Provider-agnostic "open externally" pill: rendered whenever
            // the now-playing source supplied an http(s) source_url (design
            // §10.2); any other scheme shows no pill. Label + tone come from
            // the server's handler_display metadata.
            val sourceLink = webLinkOrNull(np.sourceUrl)
            if ((playing || paused) && sourceLink != null) {
                val caps = LocalCapabilities.current
                Box(
                    Modifier
                        .clip(RoundedCornerShape(999.dp))
                        .clickable { openWebLink(context, sourceLink) },
                ) {
                    Pill(
                        (caps.labelFor(np.source) ?: "source").lowercase() + " ↗",
                        toneForSlug(caps.toneFor(np.source)),
                    )
                }
            }
            // The room's queue, one tap from its card (batch 2 §2).
            if (onOpenQueue != null) {
                Spacer(Modifier.weight(1f))
                RoomQueueButton(np.roomId) { onOpenQueue(np.roomId) }
            }
        }
        Spacer(Modifier.height(8.dp))

        if (playing || paused) {
            val title = np.song?.title
                ?: np.song?.file?.let { f ->
                    if (f.startsWith("http")) "online stream" else f.substringAfterLast('/')
                }
                ?: "unknown"
            Text(
                title,
                style = MaterialTheme.typography.titleSmall,
                color = Domovoi.colors.fg,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            val artist = np.song?.artist
            if (artist != null) {
                Text(
                    artist,
                    style = MaterialTheme.typography.bodySmall,
                    color = Domovoi.colors.fgMuted,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            // The line the room is singing, for a library track with timed
            // lyrics (nothing otherwise, nor outside the household tier).
            RoomLyricLine(np, tick)
            Spacer(Modifier.height(10.dp))
            ProgressBar(progress)
            Spacer(Modifier.height(4.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    fmtDur(elapsed) + if (songDur > 0) " / " + fmtDur(songDur) else "",
                    style = MaterialTheme.typography.labelSmall,
                    fontFamily = FontFamily.Monospace,
                    color = Domovoi.colors.fgMuted,
                    modifier = Modifier.weight(1f),
                    maxLines = 1,
                )
                SmallIconButton(Icons.Filled.SkipPrevious, "previous") { transport.previous(np.roomId) }
                SmallIconButton(
                    if (playing) Icons.Filled.Pause else Icons.Filled.PlayArrow,
                    if (playing) "pause" else "resume",
                    tint = Domovoi.colors.fg,
                ) { if (playing) transport.pause(np.roomId) else transport.resume(np.roomId) }
                SmallIconButton(Icons.Filled.SkipNext, "skip") { transport.skip(np.roomId) }
                // In a group the stop stops every room of it (music.jsx NPCard).
                SmallIconButton(Icons.Filled.Stop, groupStopLabel(np.group, "stop")) { transport.stop(np.roomId) }
                SmallIconButton(
                    if (np.favorited) Icons.Filled.Favorite else Icons.Filled.FavoriteBorder,
                    "favorite",
                    tint = if (np.favorited) Domovoi.colors.brand else Domovoi.colors.fgMuted,
                ) { onFavorite(np.roomId) }
            }
            // Listen along (1.5.0): who listens along, and this phone's Join.
            listenAlong?.invoke(np)
        } else {
            Text(
                if (onPlayRandom == null) roomOfflineLine(np.roomId) else "nothing playing in ${np.roomId}",
                style = MaterialTheme.typography.bodySmall,
                color = Domovoi.colors.fgMuted,
            )
            if (onPlayRandom != null) Spacer(Modifier.height(10.dp))
            if (onPlayRandom != null) Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                OutlinedButton(onClick = { onPlayRandom(np.roomId) }) {
                    Icon(
                        Icons.Filled.Shuffle,
                        contentDescription = null,
                        modifier = Modifier.size(16.dp),
                        tint = Domovoi.colors.fg,
                    )
                    Spacer(Modifier.size(6.dp))
                    Text("play something", color = Domovoi.colors.fg)
                }
            }
        }
    }
}

/** An offline room's card, where "play something" would be: why not. */
internal fun roomOfflineLine(room: String): String = "$room is offline: no device there is connected, so nothing can play"
