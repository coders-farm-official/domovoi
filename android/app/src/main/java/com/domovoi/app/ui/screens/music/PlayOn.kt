package com.domovoi.app.ui.screens.music

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Cast
import androidx.compose.material.icons.filled.CastConnected
import androidx.compose.material.icons.filled.Check
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.foundation.BorderStroke
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.net.rememberApi
import com.domovoi.app.net.decode
import com.domovoi.app.player.CastPlanner
import com.domovoi.app.player.PlayTarget
import com.domovoi.app.ui.components.launchAction
import com.domovoi.app.ui.theme.Domovoi

/*
 * "Play on…" (core-0087/0088/0089, 1.5.0): the owner couldn't find how to
 * send his phone's queue to a room. The cast control was a small unlabelled
 * icon at the far end of Music → Player's control row, and the now-playing
 * sheet opened from the mini player had none at all. Now every full player
 * surface (that sheet and Music → Player) has this labelled button by the
 * transport: "Play on…", or "Playing on <room>" while casting. It opens the
 * room list with "this phone" first (the web has the same: a labelled
 * speaker control near the transport).
 */

/** The button's words: where the phone's queue plays. */
internal fun playOnLabel(target: PlayTarget): String = when (target) {
    is PlayTarget.Room -> "Playing on ${target.roomId}"
    else -> "Play on…"
}

/**
 * Whether the button shows (no misleading controls): only while there is a
 * room to send the queue to, or while casting (to come back to this phone).
 * With no rooms, or the house out of reach (its now-playing read fails, so
 * no rooms), there is nothing to pick.
 */
internal fun showsPlayOn(rooms: List<String>, target: PlayTarget): Boolean =
    target is PlayTarget.Room || rooms.isNotEmpty()

/** The first entry of the menu: this phone. */
internal const val PLAY_ON_THIS_PHONE = "this phone"

/**
 * The rooms "Play on…" offers, read here for a surface that has no list of
 * its own (the mini player's sheet): the rooms that answered now-playing
 * ([castRooms]), none while the read fails.
 */
@Composable
internal fun rememberCastRooms(): List<String> {
    val app = LocalApp.current
    val token by app.prefs.deviceToken.collectAsState()
    val np = rememberApi(token, eventTypes = setOf("music.now_playing.changed")) {
        it.api.get("/api/music/now-playing").decode<List<NowPlayingRoom>>()
    }
    // A failed read is no rooms, not the last list: the house isn't there.
    // A room with no device connected is no place to send the queue.
    val offline = rememberOfflineRooms()
    return if (np.error != null) emptyList() else playableRooms(castRooms(np.data.orEmpty()), offline)
}

/**
 * The rooms no device is connected in (MUS-17/21, 1.6.0): rooms
 * `GET /api/rooms` lists with none of their devices connected. Music offered
 * Play in a room while every room was offline, and the song went to a
 * speaker nobody hears. A room is left out only on the server's word: while
 * that read hasn't answered, or failed (an older server has no
 * `/api/rooms`), none is.
 */
internal fun offlineRooms(doc: com.domovoi.app.ui.screens.satellites.RoomsDoc?): Set<String> =
    doc?.rooms.orEmpty().filter { r -> r.room_id.isNotBlank() && r.satellites.none { it.connected } }
        .map { it.room_id }.toSet()

/** The rooms a Play may go to: [rooms] without the ones [offline] names. */
internal fun playableRooms(rooms: List<String>, offline: Set<String>): List<String> = rooms.filter { it !in offline }

/** Said where a room Play would be, when rooms exist but none is online. */
internal const val NO_ROOM_ONLINE = "no rooms online: a room's device has to be connected to play there"

/** [offlineRooms], read and kept fresh as the rooms come and go. */
@Composable
internal fun rememberOfflineRooms(): Set<String> {
    val app = LocalApp.current
    val token by app.prefs.deviceToken.collectAsState()
    val doc = rememberApi("offline-rooms", token, eventTypes = com.domovoi.app.ui.screens.satellites.ROOM_HEALTH_EVENTS) {
        if (token.isNullOrBlank()) null
        else it.api.get("/api/rooms").decode<com.domovoi.app.ui.screens.satellites.RoomsDoc>()
    }
    return if (doc.error != null) emptySet() else offlineRooms(doc.data)
}

/**
 * The labelled "Play on…" button and its menu: this phone, then [rooms]
 * (the one being cast to ticked). Picking one casts there (or comes back
 * here) through [com.domovoi.app.player.PlayerController.castTo], in the
 * app's scope, and toasts what happened. Hidden when [showsPlayOn] says so.
 */
@Composable
internal fun PlayOnButton(rooms: List<String>, modifier: Modifier = Modifier) {
    val app = LocalApp.current
    val toast = LocalToast.current
    // The app's scope: the surface may close before the cast lands
    // (ServerAction.kt says why).
    val scope = app.scope
    val target by app.player.target.collectAsState()
    if (!showsPlayOn(rooms, target)) return
    val castingTo = (target as? PlayTarget.Room)?.roomId
    val label = playOnLabel(target)
    Box(modifier) {
        var open by remember { mutableStateOf(false) }
        OutlinedButton(
            onClick = { open = true },
            border = BorderStroke(1.dp, if (castingTo != null) Domovoi.colors.brand else Domovoi.colors.border),
            contentPadding = ButtonDefaults.ButtonWithIconContentPadding,
            modifier = Modifier.heightIn(min = 48.dp).semantics { contentDescription = label },
        ) {
            Icon(
                if (castingTo != null) Icons.Filled.CastConnected else Icons.Filled.Cast,
                contentDescription = null,
                tint = if (castingTo != null) Domovoi.colors.brand else Domovoi.colors.fgMuted,
                modifier = Modifier.size(18.dp),
            )
            Spacer(Modifier.width(8.dp))
            Text(
                label,
                color = if (castingTo != null) Domovoi.colors.brand else Domovoi.colors.fg,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            // What a cast would send, worked out as the menu opens. A queue
            // with nothing a room can play (songs saved on this phone) gets
            // its rooms greyed out and the reason, instead of a "playing on"
            // label over a silent room.
            val refusal = remember { CastPlanner.refusal(app.player.castPlan()) }
            DropdownMenuItem(
                text = { Text(PLAY_ON_THIS_PHONE) },
                trailingIcon = { if (castingTo == null) Icon(Icons.Filled.Check, null, tint = Domovoi.colors.brand) },
                onClick = {
                    open = false
                    // The toast is what happened: "playing" only when the
                    // phone took over from a room that was playing and was
                    // paused (CastOutcome.Here).
                    scope.launchAction(
                        action = { app.player.castTo(null) },
                        onSuccess = { toast(it.note) },
                        onFailure = { toast(castFailure(it, null)) },
                    )
                },
            )
            if (refusal != null && rooms.isNotEmpty()) {
                Text(
                    refusal,
                    style = MaterialTheme.typography.bodySmall,
                    color = Domovoi.colors.fgMuted,
                    modifier = Modifier
                        .widthIn(max = 260.dp)
                        .padding(horizontal = 12.dp, vertical = 6.dp),
                )
            }
            rooms.forEach { r ->
                DropdownMenuItem(
                    text = { Text(r) },
                    enabled = refusal == null,
                    trailingIcon = { if (r == castingTo) Icon(Icons.Filled.Check, null, tint = Domovoi.colors.brand) },
                    onClick = {
                        open = false
                        scope.launchAction(
                            action = { app.player.castTo(r) },
                            onSuccess = { toast(it.note) },
                            onFailure = { toast(castFailure(it, r)) },
                        )
                    },
                )
            }
        }
    }
}
