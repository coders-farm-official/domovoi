package com.domovoi.app.ui.shell.player

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.PlaylistAdd
import androidx.compose.material.icons.filled.Lyrics
import androidx.compose.material.icons.filled.Pause
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.SkipNext
import androidx.compose.material.icons.filled.SkipPrevious
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.calls.CallSheet
import com.domovoi.app.listenalong.ListenState
import com.domovoi.app.listenalong.ListenText
import com.domovoi.app.player.LyricsResult
import com.domovoi.app.ui.components.StatusDot
import com.domovoi.app.ui.components.SectionLabel
import com.domovoi.app.ui.components.Tone
import com.domovoi.app.ui.screens.music.LyricsFollow
import com.domovoi.app.ui.screens.music.LyricsPanel
import com.domovoi.app.ui.screens.music.QueueAddBox
import com.domovoi.app.ui.screens.music.QueueTarget
import com.domovoi.app.ui.screens.music.rememberLyricsLoad
import com.domovoi.app.ui.screens.music.windowLyricsHeight
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.launch

/**
 * "Listening along with <room>" (1.5.0, LISTEN-ALONG.md §4): docked where
 * the mini player is, while this phone listens along. Previous, pause or
 * resume, skip and add to queue act on the HOST room, so every room of the
 * shared queue hears them (the owner's choice); Leave is this phone's stop
 * and changes nothing in any room. There is no stop button. The phone's own
 * volume stays its own (the hardware keys). Paused shows from the house's
 * state, not from the stream (a paused room's stream goes quiet).
 */
@Composable
internal fun ListenAlongBar(state: ListenState) {
    val app = LocalApp.current
    val toast = LocalToast.current
    var adding by remember { mutableStateOf(false) }
    var reading by remember { mutableStateOf(false) }
    // The room's song, as the phone hears it. The button shows only for a
    // library song whose lyrics the house will give this phone; a house (or
    // a phone) that gives none gets no button.
    val heard = (state as? ListenState.On)?.heard
    val trackId = heard?.trackId
    var lyricsHere by remember { mutableStateOf(false) }
    if (trackId != null) {
        val result = rememberLyricsLoad(trackId).result
        if (result != null) lyricsHere = result !is LyricsResult.Hidden
    }
    fun control(action: String) {
        app.scope.launch { app.listenAlong.control(action)?.let(toast) }
    }
    Surface(color = Domovoi.colors.card) {
        Column {
            val on = state as? ListenState.On
            val d = on?.durationSec ?: 0.0
            val progress = if (on != null && d > 0) ((on.elapsedSec ?: 0.0) / d).toFloat() else 0f
            Box(Modifier.fillMaxWidth().height(2.dp).background(Domovoi.colors.border)) {
                Box(Modifier.fillMaxWidth(progress.coerceIn(0f, 1f)).fillMaxHeight().background(Domovoi.colors.brand))
            }
            // What this bar is, on a line of its own across the bar:
            // "Listening along with <room>" (or joining / reconnecting).
            Row(
                Modifier.fillMaxWidth().padding(start = 12.dp, end = 12.dp, top = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                val (line, tone) = when (state) {
                    is ListenState.Joining -> ListenText.joining(state.room) to Tone.Idle
                    is ListenState.On ->
                        if (state.reconnecting) ListenText.RECONNECTING to Tone.Idle else ListenText.bar(state.room) to Tone.Brand
                    ListenState.Off -> "" to Tone.Idle
                }
                StatusDot(tone, live = on?.playing == true && on.reconnecting.not())
                Spacer(Modifier.width(6.dp))
                Text(
                    line,
                    style = MaterialTheme.typography.labelMedium,
                    color = if (tone == Tone.Brand) Domovoi.colors.brand else Domovoi.colors.fgMuted,
                    maxLines = 1, overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                // On the bar's top line, in words: the row below is full.
                if (trackId != null && lyricsHere) {
                    TextButton(onClick = { reading = true }, modifier = Modifier.heightIn(min = 48.dp)) {
                        Icon(
                            Icons.Filled.Lyrics, null,
                            tint = Domovoi.colors.brand, modifier = Modifier.size(18.dp),
                        )
                        Spacer(Modifier.width(4.dp))
                        Text(ListenText.LYRICS, color = Domovoi.colors.brand)
                    }
                }
            }
            Row(
                Modifier.fillMaxWidth().padding(start = 12.dp, end = 4.dp, bottom = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f)) {
                    if (on != null) {
                        Text(
                            on.title?.takeIf { it.isNotBlank() } ?: ListenText.bar(on.room),
                            style = MaterialTheme.typography.titleSmall,
                            color = Domovoi.colors.fg,
                            maxLines = 1, overflow = TextOverflow.Ellipsis,
                        )
                        on.artist?.takeIf { it.isNotBlank() }?.let {
                            Text(
                                it,
                                style = MaterialTheme.typography.bodySmall,
                                color = Domovoi.colors.fgMuted,
                                maxLines = 1, overflow = TextOverflow.Ellipsis,
                            )
                        }
                    }
                }
                if (on != null) {
                    IconButton(onClick = { control("previous") }) {
                        Icon(Icons.Filled.SkipPrevious, "previous", tint = Domovoi.colors.fgMuted)
                    }
                    IconButton(onClick = { control(if (on.playing) "pause" else "resume") }) {
                        Icon(
                            if (on.playing) Icons.Filled.Pause else Icons.Filled.PlayArrow,
                            if (on.playing) "pause" else "resume",
                            tint = Domovoi.colors.fg,
                        )
                    }
                    IconButton(onClick = { control("skip") }) {
                        Icon(Icons.Filled.SkipNext, "skip", tint = Domovoi.colors.fgMuted)
                    }
                    IconButton(onClick = { adding = true }) {
                        Icon(Icons.AutoMirrored.Filled.PlaylistAdd, "add to queue", tint = Domovoi.colors.fgMuted)
                    }
                }
                TextButton(onClick = { app.listenAlong.leave() }, modifier = Modifier.heightIn(min = 48.dp)) {
                    Text(ListenText.LEAVE, color = Domovoi.colors.brand)
                }
            }
        }
    }
    val on = state as? ListenState.On
    if (adding && on != null) ListenAddSheet(on.hostRoom) { adding = false }
    if (reading && on != null) ListenLyricsSheet(on) { reading = false }
}

/**
 * The room's lyrics, timed to what this phone hears. It follows the song;
 * it goes with the bar when listening along ends.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun ListenLyricsSheet(on: ListenState.On, onDismiss: () -> Unit) {
    CallSheet(
        onDismissRequest = onDismiss,
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        containerColor = Domovoi.colors.card,
    ) {
        ListenLyrics(on, windowLyricsHeight(LISTEN_LYRICS_HEIGHT))
    }
}

/** The sheet's contents. */
@Composable
internal fun ListenLyrics(on: ListenState.On, height: Dp) {
    Column(
        Modifier.fillMaxWidth().padding(start = 16.dp, end = 16.dp, top = 4.dp, bottom = 24.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        SectionLabel("lyrics · ${on.room}")
        on.title?.takeIf { it.isNotBlank() }?.let {
            Text(
                it,
                style = MaterialTheme.typography.titleSmall,
                color = Domovoi.colors.fg,
                maxLines = 1, overflow = TextOverflow.Ellipsis,
            )
        }
        val heard = on.heard
        val trackId = heard?.trackId
        if (heard == null || trackId == null) {
            // The room went on to something outside the library.
            Text(
                "no lyrics for this song",
                style = MaterialTheme.typography.bodyMedium,
                color = Domovoi.colors.fgMuted,
            )
        } else {
            LyricsPanel(trackId, LyricsFollow.Listening(on.hostRoom, heard.measured), height)
        }
    }
}

private val LISTEN_LYRICS_HEIGHT = 420.dp

/** Add to the shared queue: the host room's search box (every room hears it). */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun ListenAddSheet(hostRoom: String, onDismiss: () -> Unit) {
    CallSheet(
        onDismissRequest = onDismiss,
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        containerColor = Domovoi.colors.card,
    ) {
        LazyColumn(
            Modifier.fillMaxWidth().imePadding(),
            contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 4.dp, bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            item { SectionLabel("add to $hostRoom's queue") }
            item { QueueAddBox(QueueTarget.Room(hostRoom)) }
        }
    }
}
