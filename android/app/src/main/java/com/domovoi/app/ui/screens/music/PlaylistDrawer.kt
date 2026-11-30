package com.domovoi.app.ui.screens.music

import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.ContentCopy
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material.icons.filled.Headphones
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.KeyboardArrowUp
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.QueueMusic
import androidx.compose.material.icons.filled.Shuffle
import androidx.compose.material.icons.filled.SubdirectoryArrowRight
import androidx.compose.material3.Button
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.net.decode
import com.domovoi.app.net.rememberApi
import com.domovoi.app.ui.components.ConfirmDialog
import com.domovoi.app.ui.components.EmptyState
import com.domovoi.app.ui.components.LoadingState
import com.domovoi.app.ui.components.SectionLabel
import com.domovoi.app.ui.components.launchAction
import com.domovoi.app.ui.components.rememberStillComposed
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.launch
import kotlinx.serialization.json.add
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import com.domovoi.app.net.housePlayErrorText
import com.domovoi.app.net.failureText

/** Playlist detail drawer — tracks in playback order, play/shuffle to a
 *  room, edit meta, up/down reorder, remove, delete. Virtual Favorites
 *  can't be edited, reordered, or deleted; a playlist made from the music
 *  files (V058) can't be changed at all, and offers a copy instead
 *  (PlaylistReadOnly.kt). Mirrors web PlaylistDrawer. */
@Composable
internal fun PlaylistDrawer(
    playlist: Playlist,
    rooms: List<String>,
    onClose: () -> Unit,
    onEdited: (Playlist) -> Unit,
    refreshPlaylists: () -> Unit,
    refreshNP: () -> Unit,
) {
    val app = LocalApp.current
    val toast = LocalToast.current
    val queueSong = rememberSongQueue()
    // The app's scope, not this drawer's: "play" closes the drawer before
    // the server answers, and a back gesture can close it mid-request
    // (ServerAction.kt says why). [open] keeps a late answer off a drawer
    // that has closed.
    val scope = app.scope
    val open = rememberStillComposed()

    val tracksState = rememberApi(
        playlist.id,
        eventTypes = setOf("playlists.changed", "library.indexer.changed"),
    ) { it.api.get("/api/playlists/${playlist.id}/tracks").decode<List<LibraryTrack>>() }

    // The picked chip, else the first room the server reported; null with
    // no room online (never a made-up "kitchen").
    var picked by remember(playlist.id) { mutableStateOf<String?>(null) }
    val room = picked?.takeIf { it in rooms } ?: rooms.firstOrNull()
    var editing by remember(playlist.id) { mutableStateOf(false) }
    var editName by remember(playlist.id) { mutableStateOf("") }
    var editDesc by remember(playlist.id) { mutableStateOf("") }
    var editEmoji by remember(playlist.id) { mutableStateOf("") }
    var localOrder by remember(playlist.id) { mutableStateOf<List<LibraryTrack>?>(null) }
    var confirmDelete by remember(playlist.id) { mutableStateOf(false) }

    val items = localOrder ?: tracksState.data.orEmpty()

    // A 409 from any write here: the playlist is one the files own and this
    // drawer opened from an older list. Say so in plain words and re-read
    // the list, whose row then carries the flag that hides these controls.
    fun failed(action: String, e: Throwable) {
        val conflict = playlistConflictText(e)
        toast(conflict ?: failureText(action, e))
        if (conflict != null) refreshPlaylists()
    }

    fun copy() {
        scope.launchAction(
            action = { copyPlaylist(app.api, playlist.id) },
            onSuccess = { made ->
                toast(copiedText(made))
                refreshPlaylists()
                if (open()) onClose()
            },
            onFailure = { toast(failureText("copy playlist", it)) },
        )
    }

    fun play(shuffle: Boolean) {
        val room = room ?: return
        toast((if (shuffle) "shuffling" else "playing") + " ${playlist.name} in $room…")
        scope.launchAction(
            // The whole playlist becomes the room's queue, Up next armed after it.
            action = { playPlaylistInRoom(app, room, playlist.id, shuffle) },
            onSuccess = { refreshNP() },
            onFailure = { toast(housePlayErrorText(it, room)) },
        )
        onClose()
    }

    // The list as shown (a reorder in flight included), every track of it.
    fun playHere(shuffle: Boolean) {
        if (playTracksHereAndSay(
                app.player, items, playlist.name, shuffle, toast, onMain = { scope.launch { it() } },
                context = playlistContext(playlist),
            )
        ) {
            onClose()
        }
    }

    fun saveEdit() {
        scope.launchAction(
            action = {
                app.api.patch("/api/playlists/${playlist.id}", buildJsonObject {
                    put("name", editName.trim())
                    put("description", editDesc.trim())
                    put("cover_emoji", editEmoji.trim())
                })
            },
            onSuccess = {
                toast("playlist updated")
                refreshPlaylists()
                // Closed meanwhile: don't reopen it with the new name.
                if (open()) {
                    editing = false
                    onEdited(
                        playlist.copy(
                            name = editName.trim(),
                            description = editDesc.trim(),
                            coverEmoji = editEmoji.trim(),
                        ),
                    )
                }
            },
            onFailure = { failed("update", it) },
        )
    }

    fun move(index: Int, dir: Int) {
        val next = items.toMutableList()
        val j = index + dir
        if (index !in next.indices || j !in next.indices) return
        val moved = next.removeAt(index)
        next.add(j, moved)
        localOrder = next
        scope.launchAction(
            action = {
                app.api.patch("/api/playlists/${playlist.id}/order", buildJsonObject {
                    putJsonArray("track_ids") { next.forEach { add(it.id) } }
                })
            },
            onSuccess = { refreshPlaylists() },
            onFailure = {
                failed("reorder", it)
                localOrder = null
            },
        )
    }

    fun removeTrack(t: LibraryTrack) {
        scope.launchAction(
            action = { app.api.delete("/api/playlists/${playlist.id}/tracks/${t.id}") },
            onSuccess = {
                toast("removed \"${t.title ?: "track"}\" from ${playlist.name}")
                localOrder = null
                tracksState.refresh()
                refreshPlaylists()
            },
            onFailure = { failed("remove", it) },
        )
    }

    DrawerScaffold(onClose = onClose, widthDp = 460) {
        DrawerHeader(
            eyebrow = when {
                playlist.isVirtual -> "virtual"
                playlist.imported -> IMPORTED_EYEBROW
                else -> "playlist"
            } + " · #${playlist.id}",
            onClose = onClose,
        )
        // A lazy list, a row per track: a long playlist (or a big Favorites)
        // drawn all at once in a scrolling Column built every row on the main
        // thread in one frame, the same freeze the player tab had.
        val rows = items
        LazyColumn(Modifier.weight(1f)) {
            item(key = "playlist-head") {
                Column {
                    // Identity block
                    Row(
                        Modifier.fillMaxWidth().padding(16.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(12.dp),
                    ) {
                        PlaylistCover(playlist, 56)
                        Column(Modifier.weight(1f)) {
                            Text(
                                playlist.name,
                                style = MaterialTheme.typography.titleMedium,
                                color = Domovoi.colors.fg,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                            Text(
                                "${playlist.trackCount} track" + (if (playlist.trackCount == 1) "" else "s"),
                                style = MaterialTheme.typography.bodySmall,
                                color = Domovoi.colors.fgMuted,
                            )
                            if (!playlist.description.isNullOrBlank()) {
                                Text(
                                    playlist.description,
                                    style = MaterialTheme.typography.bodySmall,
                                    color = Domovoi.colors.fgMuted,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis,
                                )
                            }
                        }
                    }
                    HorizontalDivider(color = Domovoi.colors.borderSoft)

                    // Play in room
                    Column(Modifier.fillMaxWidth().padding(16.dp)) {
                        SectionLabel(if (rooms.isEmpty()) "play in room · no rooms online" else "play in room")
                        Spacer(Modifier.size(8.dp))
                        Row(Modifier.horizontalScroll(rememberScrollState())) {
                            RoomPickRow(rooms, room.orEmpty()) { picked = it }
                        }
                        Spacer(Modifier.size(12.dp))
                        Row(
                            Modifier.horizontalScroll(rememberScrollState()),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            Button(onClick = { play(shuffle = false) }, enabled = room != null) {
                                Icon(
                                    Icons.Filled.PlayArrow, contentDescription = null,
                                    modifier = Modifier.size(16.dp),
                                )
                                Spacer(Modifier.size(6.dp))
                                Text("play")
                            }
                            OutlinedButton(onClick = { play(shuffle = true) }, enabled = room != null) {
                                Icon(
                                    Icons.Filled.Shuffle, contentDescription = null,
                                    modifier = Modifier.size(16.dp), tint = Domovoi.colors.fg,
                                )
                                Spacer(Modifier.size(6.dp))
                                Text(if (compactWidth()) "shuffle" else "shuffle all", color = Domovoi.colors.fg)
                            }
                            if (playlist.editable) {
                                OutlinedButton(onClick = {
                                    if (editing) {
                                        editing = false
                                    } else {
                                        editName = playlist.name
                                        editDesc = playlist.description ?: ""
                                        editEmoji = playlist.coverEmoji ?: ""
                                        editing = true
                                    }
                                }) {
                                    Icon(
                                        Icons.Filled.Edit, contentDescription = null,
                                        modifier = Modifier.size(14.dp), tint = Domovoi.colors.fg,
                                    )
                                    Spacer(Modifier.size(6.dp))
                                    Text(if (editing) "cancel" else "edit", color = Domovoi.colors.fg)
                                }
                            }
                            if (playlist.imported) {
                                OutlinedButton(onClick = { copy() }) {
                                    Icon(
                                        Icons.Filled.ContentCopy, contentDescription = null,
                                        modifier = Modifier.size(14.dp), tint = Domovoi.colors.fg,
                                    )
                                    Spacer(Modifier.size(6.dp))
                                    Text(COPY_TO_NEW_PLAYLIST, color = Domovoi.colors.fg)
                                }
                            }
                        }
                        // This phone: the whole list (the tracks route is
                        // unpaged), Favorites included — the web's "this
                        // browser" pair. Only once the tracks are in.
                        Spacer(Modifier.size(12.dp))
                        SectionLabel("this device")
                        Spacer(Modifier.size(8.dp))
                        Row(
                            Modifier.horizontalScroll(rememberScrollState()),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            OutlinedButton(onClick = { playHere(shuffle = false) }, enabled = items.isNotEmpty()) {
                                Icon(
                                    Icons.Filled.Headphones, contentDescription = null,
                                    modifier = Modifier.size(16.dp), tint = Domovoi.colors.fg,
                                )
                                Spacer(Modifier.size(6.dp))
                                Text("play here", color = Domovoi.colors.fg)
                            }
                            OutlinedButton(onClick = { playHere(shuffle = true) }, enabled = items.isNotEmpty()) {
                                Icon(
                                    Icons.Filled.Shuffle, contentDescription = null,
                                    modifier = Modifier.size(16.dp), tint = Domovoi.colors.fg,
                                )
                                Spacer(Modifier.size(6.dp))
                                Text("shuffle here", color = Domovoi.colors.fg)
                            }
                        }
                        phoneCapNote(items.size)?.let { note ->
                            Spacer(Modifier.size(8.dp))
                            Text(note, style = MaterialTheme.typography.labelSmall, color = Domovoi.colors.fgMuted)
                        }
                        if (playlist.imported) {
                            Spacer(Modifier.size(10.dp))
                            Text(
                                IMPORTED_NOTE,
                                style = MaterialTheme.typography.labelSmall,
                                color = Domovoi.colors.fgMuted,
                            )
                        }
                        if (editing && playlist.editable) {
                            Spacer(Modifier.size(12.dp))
                            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                OutlinedTextField(
                                    value = editName,
                                    onValueChange = { editName = it },
                                    placeholder = { Text("name", color = Domovoi.colors.fgSubtle) },
                                    singleLine = true,
                                    modifier = Modifier.fillMaxWidth(),
                                )
                                OutlinedTextField(
                                    value = editDesc,
                                    onValueChange = { editDesc = it },
                                    placeholder = { Text("description (optional)", color = Domovoi.colors.fgSubtle) },
                                    singleLine = true,
                                    modifier = Modifier.fillMaxWidth(),
                                )
                                Row(
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                                ) {
                                    OutlinedTextField(
                                        value = editEmoji,
                                        onValueChange = { editEmoji = it.take(4) },
                                        placeholder = { Text("emoji", color = Domovoi.colors.fgSubtle) },
                                        singleLine = true,
                                        modifier = Modifier.width(110.dp),
                                    )
                                    Spacer(Modifier.weight(1f))
                                    Button(onClick = { saveEdit() }, enabled = editName.isNotBlank()) {
                                        Text("save")
                                    }
                                }
                            }
                        }
                    }
                    HorizontalDivider(color = Domovoi.colors.borderSoft)
                }
            }

            // Track list
            when {
                tracksState.loading && rows.isEmpty() -> item(key = "playlist-loading") { LoadingState() }
                rows.isEmpty() -> item(key = "playlist-empty") {
                    EmptyState(
                        "no tracks yet",
                        when {
                            playlist.isVirtual -> "favorite a track to add it here"
                            // Nothing can be added to one the files own.
                            playlist.imported -> null
                            else -> "tap + on a library row to add tracks"
                        },
                    )
                }
                else -> items(
                    count = rows.size,
                    key = { "playlist-track-${rows[it].id}-$it" },
                    contentType = { "playlist-track" },
                ) { i ->
                    val t = rows[i]
                    Column {
                        Row(
                            Modifier
                                .fillMaxWidth()
                                .padding(horizontal = 16.dp, vertical = 6.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(
                                "${i + 1}",
                                style = MaterialTheme.typography.labelSmall,
                                fontFamily = FontFamily.Monospace,
                                color = Domovoi.colors.fgFaint,
                                modifier = Modifier.width(24.dp),
                            )
                            Column(Modifier.weight(1f)) {
                                Text(
                                    t.title
                                        ?: t.filePath?.substringAfterLast('/')?.substringAfterLast('\\')
                                        ?: "—",
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = Domovoi.colors.fg,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                                Text(
                                    artistWithCredits(t.artist ?: "—", creditedWith(t)),
                                    style = MaterialTheme.typography.bodySmall,
                                    color = Domovoi.colors.fgMuted,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                            }
                            // This phone's queue, or the room it casts to (batch 2 §2).
                            SmallIconButton(Icons.Filled.SubdirectoryArrowRight, "play next") { queueSong(t, true) }
                            SmallIconButton(Icons.Filled.QueueMusic, "add to queue") { queueSong(t, false) }
                            if (playlist.editable) {
                                SmallIconButton(
                                    Icons.Filled.KeyboardArrowUp, "move up",
                                    enabled = i > 0,
                                ) { move(i, -1) }
                                SmallIconButton(
                                    Icons.Filled.KeyboardArrowDown, "move down",
                                    enabled = i < rows.size - 1,
                                ) { move(i, 1) }
                            }
                            if (!playlist.imported) {
                                SmallIconButton(Icons.Filled.Close, "remove from playlist") {
                                    removeTrack(t)
                                }
                            }
                        }
                        if (i < rows.size - 1) {
                            HorizontalDivider(color = Domovoi.colors.borderSoft)
                        }
                    }
                }
            }
        }

        // Delete footer (household playlists only)
        if (playlist.editable) {
            HorizontalDivider(color = Domovoi.colors.border)
            Column(
                Modifier
                    .fillMaxWidth()
                    .background(Domovoi.colors.sunken)
                    .padding(16.dp),
            ) {
                TextButton(onClick = { confirmDelete = true }) {
                    Icon(
                        Icons.Filled.Delete, contentDescription = null,
                        tint = Domovoi.colors.err, modifier = Modifier.size(16.dp),
                    )
                    Spacer(Modifier.size(6.dp))
                    Text("delete playlist", color = Domovoi.colors.err)
                }
            }
        }
    }

    if (confirmDelete) {
        ConfirmDialog(
            title = "delete playlist",
            body = "Delete playlist \"${playlist.name}\"? Tracks stay in the library.",
            confirmLabel = "delete",
            destructive = true,
            onConfirm = {
                scope.launchAction(
                    action = { app.api.delete("/api/playlists/${playlist.id}") },
                    onSuccess = {
                        toast("deleted ${playlist.name}")
                        if (open()) onClose()
                        refreshPlaylists()
                    },
                    onFailure = { failed("delete", it) },
                )
            },
            onDismiss = { confirmDelete = false },
        )
    }
}
