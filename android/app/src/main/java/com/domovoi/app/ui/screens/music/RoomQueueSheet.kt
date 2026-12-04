package com.domovoi.app.ui.screens.music

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.QueueMusic
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.net.decode
import com.domovoi.app.ui.theme.Domovoi

/*
 * A room's queue, one tap from the room (batch 2 §2): Home's room rows,
 * Music's room cards and the room's own settings each carry a queue button
 * that opens this sheet — the same rows, edits and search box as Music's
 * "room queue" tab, for that one room.
 */

/** The sheet for [room]'s queue. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun RoomQueueSheet(room: String, onDismiss: () -> Unit) {
    val rq = rememberRoomQueue(listOf(room), room, rememberOfflineRooms())
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        containerColor = Domovoi.colors.card,
    ) {
        // The search box raises a keyboard, and a modal sheet's window
        // ignores it (ADJUST_NOTHING): the sheet makes room itself.
        LazyColumn(
            Modifier.fillMaxWidth().imePadding(),
            contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 4.dp, bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            // Listen along (1.5.0): the room's own drawer offers Join too.
            item(key = "room-sheet-listen") { RoomSheetListen(room) }
            queueTab(listOf(room), rq, picker = false)
        }
    }
    RoomQueueDialogs(rq)
}

/**
 * The queue button a room shows, 48dp, "<room>'s queue" to TalkBack. Hidden
 * on a phone that isn't paired: the room's queue is a household read.
 */
@Composable
internal fun RoomQueueButton(room: String, onOpen: () -> Unit) {
    val app = LocalApp.current
    val token by app.prefs.deviceToken.collectAsState()
    if (token.isNullOrBlank()) return
    IconButton(onClick = onOpen) {
        Icon(Icons.AutoMirrored.Filled.QueueMusic, contentDescription = roomQueueLabel(room), tint = Domovoi.colors.fgMuted)
    }
}

/** TalkBack's name for a room's queue button. */
internal fun roomQueueLabel(room: String) = "$room's queue"

/** The sheet's Join row: [room]'s now-playing, read here, with who listens
 *  along and this phone's Join (or Leave); nothing when Join can't show. */
@Composable
private fun RoomSheetListen(room: String) {
    val np = com.domovoi.app.net.rememberApi(room, eventTypes = setOf("music.now_playing.changed")) {
        it.api.get("/api/music/now-playing").decode<List<NowPlayingRoom>>()
    }.data?.firstOrNull { it.roomId == room } ?: return
    if (np.state == "play" || np.state == "pause") ListenAlongRow(np)
}
