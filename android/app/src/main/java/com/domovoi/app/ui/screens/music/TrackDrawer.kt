package com.domovoi.app.ui.screens.music

import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Download
import androidx.compose.material.icons.filled.Headphones
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.QueueMusic
import androidx.compose.material.icons.filled.SubdirectoryArrowRight
import androidx.compose.material3.Button
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.player.CoverArt
import com.domovoi.app.ui.components.CoverImage
import com.domovoi.app.ui.components.Pill
import com.domovoi.app.ui.components.SectionLabel
import com.domovoi.app.ui.components.Tone
import com.domovoi.app.ui.components.fmtDur
import com.domovoi.app.ui.components.launchAction
import com.domovoi.app.ui.components.relTime
import com.domovoi.app.ui.theme.Domovoi
import com.domovoi.app.net.housePlayErrorText

/** Where the library's upkeep is, on a shared screen: rescanning, the tag
 *  fixer and deleting a track are admin on the server (reindex, enrich,
 *  DELETE /api/music/library/{id}). With admin held here a track can be
 *  deleted from the drawer (TrackAdminDelete.kt); see musicUpkeepLine. */
internal const val MUSIC_UPKEEP_ON_DASHBOARD =
    "rescanning the library, fixing tags and deleting tracks are done on the dashboard"

/** Track detail drawer — metadata, play-in-room chips, local play/queue.
 *  Mirrors the web Drawer, without its admin delete. */
@Composable
internal fun TrackDrawer(
    track: LibraryTrack,
    rooms: List<String>,
    onClose: () -> Unit,
    onBrowserPlay: (LibraryTrack) -> Unit,
    onQueueTrack: (LibraryTrack) -> Unit,
    refreshNP: () -> Unit,
    /** The list the track was opened from, when there is one (a genre's
     *  songs): "play in <room>" then plays on through that list. */
    listContext: UpNextContext? = null,
    /** The track was deleted (admin on this phone): close, read the list again. */
    onDeleted: () -> Unit = onClose,
) {
    val app = LocalApp.current
    val adminState by app.admin.state.collectAsState()
    val sharedScreen = com.domovoi.app.net.LocalSharedScreen.current
    val toast = LocalToast.current
    val context = LocalContext.current
    // The app's scope, not this drawer's: "play in room" closes the drawer
    // before the server answers (ServerAction.kt says why).
    val scope = app.scope

    // The picked chip, else the first room the server reported; null with
    // no room online (never a made-up "kitchen").
    var picked by remember(track.id) { mutableStateOf<String?>(null) }
    val room = picked?.takeIf { it in rooms } ?: rooms.firstOrNull()

    fun saveToDevice() = saveTrackToDevice(context, app, toast, track)
    // Play next / add to queue, in the picked room or on this phone (batch 2 §2).
    val queueTo = rememberSongQueueTo()

    fun playInRoom() {
        val room = room ?: return
        toast("playing \"${track.title ?: "track"}\" in $room…")
        // Close immediately so the tap feels responsive; the request runs in
        // the app's scope, so closing doesn't cancel it, and failure still
        // toasts.
        onClose()
        // The song starts the room's Up next (P4): it plays, then songs like
        // it (or the rest of [listContext]) follow it there, the mix following
        // whoever this phone listens as. Worked out now, for the server the
        // tap was on, and sent only to that one.
        val server = app.prefs.serverUrl.value
        val body = roomPlayTrackBody(
            room = room,
            trackId = track.id,
            deviceId = app.prefs.deviceId,
            context = listContext,
            pick = app.prefs.listenerPickFor(server),
            shared = app.prefs.sharedHere(server),
            // This phone's Autoplay, only once flipped here (else the
            // household's Music mix default applies).
            autoplay = app.prefs.upNextAutoplay.value,
        )
        scope.launchAction(
            action = { app.api.post("/api/music/play-track", body, onlyTo = server) },
            onSuccess = { refreshNP() },
            onFailure = { toast(housePlayErrorText(it, room)) },
        )
    }

    DrawerScaffold(onClose = onClose, widthDp = 420) {
        DrawerHeader(eyebrow = "track · #${track.id}", onClose = onClose)
        Column(
            Modifier
                .weight(1f)
                .verticalScroll(rememberScrollState()),
        ) {
            // Identity
            Row(
                Modifier.fillMaxWidth().padding(16.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                CoverImage(CoverArt.model(CoverArt.libraryPath(track.id, track.coverV), app.api::absolute), 64.dp)
                Column(Modifier.weight(1f)) {
                    Text(
                        track.title ?: "unknown title",
                        style = MaterialTheme.typography.titleMedium,
                        color = Domovoi.colors.fg,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(
                        track.artist ?: "unknown artist",
                        style = MaterialTheme.typography.bodySmall,
                        color = Domovoi.colors.fgMuted,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    // Further credited artists (the file's ARTISTS tag), quieter.
                    creditedWith(track).takeIf { it.isNotEmpty() }?.let {
                        Text(
                            it,
                            style = MaterialTheme.typography.bodySmall,
                            color = Domovoi.colors.fgFaint,
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                    Text(
                        track.album ?: "—",
                        style = MaterialTheme.typography.bodySmall,
                        color = Domovoi.colors.fgSubtle,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
            HorizontalDivider(color = Domovoi.colors.borderSoft)

            // Metadata
            Column(Modifier.fillMaxWidth().padding(16.dp)) {
                MetaRow("duration") { MonoText(fmtDur(track.durationSec)) }
                // A provider plugin's slug, or nothing: a file the library
                // found on disk already says "manual" under "added via".
                MetaRow("source") {
                    trackSource(track.source)?.let { Pill(it, Tone.Brand) } ?: MonoText("—")
                }
                MetaRow("source id") { MonoText(track.sourceId ?: "—") }
                MetaRow("added") { MonoText(relTime(track.addedAt)) }
                MetaRow("added via") {
                    Pill(track.addedVia ?: "—", if (track.addedVia == "voice") Tone.Brand else Tone.Idle)
                }
                MetaRow("enriched") {
                    MonoText(if (track.enrichedAt != null) relTime(track.enrichedAt) else "—")
                }
                MetaRow("path") {
                    Text(
                        track.filePath ?: "—",
                        style = MaterialTheme.typography.labelSmall,
                        fontFamily = FontFamily.Monospace,
                        color = Domovoi.colors.fgMuted,
                    )
                }
            }
            HorizontalDivider(color = Domovoi.colors.borderSoft)

            // Play targets
            Column(Modifier.fillMaxWidth().padding(16.dp)) {
                SectionLabel("play in room")
                Spacer(Modifier.size(8.dp))
                Row(Modifier.horizontalScroll(rememberScrollState())) {
                    RoomPickRow(rooms, room.orEmpty()) { picked = it }
                }
                Spacer(Modifier.size(12.dp))
                Row(
                    Modifier.horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Button(onClick = { playInRoom() }, enabled = room != null) {
                        Icon(
                            Icons.Filled.PlayArrow, contentDescription = null,
                            modifier = Modifier.size(16.dp),
                        )
                        Spacer(Modifier.size(6.dp))
                        Text(if (room != null) "play in $room" else "no rooms online")
                    }
                    if (room != null) {
                        OutlinedButton(onClick = { queueTo(QueueTarget.Room(room), track, true) }) {
                            Icon(
                                Icons.Filled.SubdirectoryArrowRight, contentDescription = null,
                                modifier = Modifier.size(16.dp), tint = Domovoi.colors.fg,
                            )
                            Spacer(Modifier.size(6.dp))
                            Text("play next in $room", color = Domovoi.colors.fg)
                        }
                        OutlinedButton(onClick = { queueTo(QueueTarget.Room(room), track, false) }) {
                            Icon(
                                Icons.Filled.QueueMusic, contentDescription = null,
                                modifier = Modifier.size(16.dp), tint = Domovoi.colors.fg,
                            )
                            Spacer(Modifier.size(6.dp))
                            Text("add to $room's queue", color = Domovoi.colors.fg)
                        }
                    }
                }
                Spacer(Modifier.size(12.dp))
                SectionLabel("this device")
                Spacer(Modifier.size(8.dp))
                Row(
                    Modifier.horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    OutlinedButton(onClick = { onBrowserPlay(track) }) {
                        Icon(
                            Icons.Filled.Headphones, contentDescription = null,
                            modifier = Modifier.size(16.dp), tint = Domovoi.colors.fg,
                        )
                        Spacer(Modifier.size(6.dp))
                        Text("play here", color = Domovoi.colors.fg)
                    }
                    OutlinedButton(onClick = { queueTo(QueueTarget.Phone, track, true) }) {
                        Icon(
                            Icons.Filled.SubdirectoryArrowRight, contentDescription = null,
                            modifier = Modifier.size(16.dp), tint = Domovoi.colors.fg,
                        )
                        Spacer(Modifier.size(6.dp))
                        Text("play next", color = Domovoi.colors.fg)
                    }
                    OutlinedButton(onClick = { onQueueTrack(track) }) {
                        Icon(
                            Icons.Filled.QueueMusic, contentDescription = null,
                            modifier = Modifier.size(16.dp), tint = Domovoi.colors.fg,
                        )
                        Spacer(Modifier.size(6.dp))
                        Text("add to queue", color = Domovoi.colors.fg)
                    }
                    OutlinedButton(onClick = { saveToDevice() }) {
                        Icon(
                            Icons.Filled.Download, contentDescription = null,
                            modifier = Modifier.size(16.dp), tint = Domovoi.colors.fg,
                        )
                        Spacer(Modifier.size(6.dp))
                        Text("save", color = Domovoi.colors.fg)
                    }
                }
            }
        }

        HorizontalDivider(color = Domovoi.colors.border)
        if (com.domovoi.app.ui.screens.settings.deletesAdminHeld(adminState, sharedScreen)) {
            TrackAdminDelete(track, onDeleted)
        }
        Text(
            com.domovoi.app.ui.screens.settings.musicUpkeepLine(adminState, sharedScreen, MUSIC_UPKEEP_ON_DASHBOARD),
            style = MaterialTheme.typography.labelSmall,
            color = Domovoi.colors.fgMuted,
            modifier = Modifier
                .fillMaxWidth()
                .background(Domovoi.colors.sunken)
                .padding(horizontal = 16.dp, vertical = 12.dp),
        )
    }
}

@Composable
private fun MetaRow(label: String, content: @Composable () -> Unit) {
    Row(
        Modifier.fillMaxWidth().padding(vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            label.lowercase(),
            style = MaterialTheme.typography.labelSmall,
            color = Domovoi.colors.fgMuted,
            modifier = Modifier.width(96.dp),
        )
        Box(Modifier.weight(1f)) { content() }
    }
}

@Composable
private fun MonoText(text: String) {
    Text(
        text,
        style = MaterialTheme.typography.bodySmall,
        fontFamily = FontFamily.Monospace,
        color = Domovoi.colors.fg,
        maxLines = 2,
        overflow = TextOverflow.Ellipsis,
    )
}
