package com.domovoi.app.ui.screens.music

import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Headphones
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.listenalong.ListenState
import com.domovoi.app.listenalong.ListenText
import com.domovoi.app.listenalong.ListenerRow
import com.domovoi.app.net.HouseholdLock
import com.domovoi.app.ui.shell.LocalServerChoice
import com.domovoi.app.ui.shell.ServerChoice
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.launch

/*
 * Listen along's Join (1.5.0, LISTEN-ALONG.md §7): on a room's now-playing,
 * in Music's room cards and the room's own sheet (its queue drawer).
 */

/**
 * Whether Join shows for [np] (no misleading controls): only with the phone
 * at home on the house ([atHome]: the house answers here, so its LAN stream
 * can be reached), holding the household token ([paired]: a guest can't
 * listen along in 1.5.0), not a room itself ([roomMode]), the room playing
 * or paused, and its now-playing carrying a stream to play.
 */
internal fun showsJoin(np: NowPlayingRoom, atHome: Boolean, paired: Boolean, roomMode: Boolean): Boolean =
    atHome && paired && !roomMode &&
        (np.state == "play" || np.state == "pause") &&
        !np.streamUrl.isNullOrBlank()

/** Whether this phone is listening along to [roomId]'s music now (the room
 *  it tapped, or the host whose player it hears). */
internal fun listeningTo(state: ListenState, roomId: String): Boolean = when (state) {
    is ListenState.On -> state.room == roomId || state.hostRoom == roomId
    is ListenState.Joining -> state.room == roomId
    ListenState.Off -> false
}

/** The web card's words for the phones listening along (music.jsx). */
internal fun listenersLine(listeners: List<ListenerRow>): String? {
    val names = listeners.map { it.name?.takeIf { n -> n.isNotBlank() } ?: "A phone" }
    return when (names.size) {
        0 -> null
        1 -> "${names[0]} is listening along"
        2 -> "${names[0]} and ${names[1]} are listening along"
        else -> "${names[0]} and ${names.size - 1} more are listening along"
    }
}

/** The quiet line under a room's song naming the phones listening along. */
@Composable
internal fun ListenersLine(np: NowPlayingRoom) {
    val line = listenersLine(np.listeners) ?: return
    Text(
        line,
        style = MaterialTheme.typography.labelSmall,
        color = Domovoi.colors.fgSubtle,
        maxLines = 1,
        overflow = TextOverflow.Ellipsis,
    )
}

/**
 * "Listen along" for [np], or "Leave" while this phone listens to it. The
 * join runs in the app's scope and toasts the house's sentence when it is
 * refused (its own words: "Nothing is playing in Kitchen.").
 */
@Composable
internal fun ListenAlongJoin(np: NowPlayingRoom, modifier: Modifier = Modifier) {
    val app = LocalApp.current
    val toast = LocalToast.current
    val token by app.prefs.deviceToken.collectAsState()
    val state by app.listenAlong.state.collectAsState()
    val choice = LocalServerChoice.current
    val atHome = choice is ServerChoice.Available && !choice.needsPairing
    if (listeningTo(state, np.roomId)) {
        TextButton(onClick = { app.listenAlong.leave() }, modifier = modifier.heightIn(min = 48.dp)) {
            Text(ListenText.LEAVE, color = Domovoi.colors.fgMuted)
        }
        return
    }
    if (!showsJoin(np, atHome, paired = !token.isNullOrBlank(), roomMode = HouseholdLock.roomModeActive)) return
    val label = ListenText.joinLabel(np.roomId)
    OutlinedButton(
        onClick = {
            app.scope.launch { app.listenAlong.join(np.roomId)?.let(toast) }
        },
        modifier = modifier.heightIn(min = 48.dp).semantics { contentDescription = label },
    ) {
        Icon(Icons.Filled.Headphones, contentDescription = null, tint = Domovoi.colors.fgMuted, modifier = Modifier.size(16.dp))
        Spacer(Modifier.size(6.dp))
        Text(ListenText.JOIN, color = Domovoi.colors.fg, maxLines = 1)
    }
}

/** A playing room's listen-along row: who listens along, and this phone's
 *  Join (or Leave). */
@Composable
internal fun ListenAlongRow(np: NowPlayingRoom) {
    androidx.compose.foundation.layout.Row(
        Modifier.fillMaxWidth(),
        verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
    ) {
        androidx.compose.foundation.layout.Box(Modifier.weight(1f)) { ListenersLine(np) }
        ListenAlongJoin(np)
    }
}
