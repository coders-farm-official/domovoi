package com.domovoi.app.ui.screens.satellites

import com.domovoi.app.ui.screens.music.RoomQueueButton
import com.domovoi.app.ui.screens.music.RoomQueueSheet
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowDropDown
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.outlined.CellTower
import androidx.compose.material.icons.outlined.Forum
import androidx.compose.material.icons.outlined.Info
import androidx.compose.material.icons.outlined.MusicNote
import androidx.compose.material.icons.outlined.Schedule
import androidx.compose.material.icons.outlined.Settings
import androidx.compose.material.icons.outlined.StickyNote2
import androidx.compose.material.icons.outlined.Timer
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.domovoi.app.ui.components.Pill
import com.domovoi.app.ui.components.StatusDot
import com.domovoi.app.ui.components.Tone
import com.domovoi.app.ui.shell.keyboardCrowdsTheWindow
import com.domovoi.app.ui.theme.Domovoi

/**
 * The room screen (web satellites.jsx RoomDrawer, 1.5.0: satellites live
 * inside their room). The room-wide tabs as they were, and the Satellites
 * tab: every satellite of the room, each opening its own controls inside
 * the tab. There is no separate satellite screen. Icon-only tabs (the
 * labels overflow narrow widths, same reason as web). Overview and Settings
 * need the room's own GET /api/satellites row: a room with none (its
 * satellites all still waiting to connect) offers the others.
 */
private enum class SatTab(val label: String, val icon: ImageVector, val needsRow: Boolean = false) {
    Overview("overview", Icons.Outlined.Info, needsRow = true),
    Satellites("satellites", Icons.Outlined.CellTower),
    Sessions("sessions", Icons.Outlined.Schedule),
    Conversations("conversations", Icons.Outlined.Forum),
    Recently("recently played", Icons.Outlined.MusicNote),
    Notes("notes", Icons.Outlined.StickyNote2),
    Timers("timers", Icons.Outlined.Timer),
    Settings("settings", Icons.Outlined.Settings, needsRow = true),
}

/**
 * [target] what to open (the resolution rule, RoomSatellites.kt); [room]
 * the room from GET /api/rooms (null for a satellite in no room yet, or
 * while the rooms can't be read: then [row] stands for the room, as
 * before); [row] the room's GET /api/satellites row, if it has one.
 */
@Composable
fun SatelliteDetail(
    target: RoomTarget,
    room: RoomInfo?,
    row: Satellite?,
    sats: List<Satellite>,
    roomsKnown: Boolean,
    onClose: () -> Unit,
    modifier: Modifier = Modifier,
    onRefresh: () -> Unit = {},
) {
    val roomId = room?.room_id ?: row?.room_id ?: return
    // Rooms unknown (an older server, or one this phone may not read): the
    // row is the room and its only satellite, as before.
    val shownRoom = room ?: if (!roomsKnown && row != null) {
        RoomInfo(room_id = row.room_id, satellites = listOf(satFromRow(row)))
    } else null
    val orphan = if (shownRoom == null) row else null
    val tabs = SatTab.entries.filter { !it.needsRow || row != null }
    val first = if (target.satId != null || target.satellitesTab || row == null) SatTab.Satellites else SatTab.Overview
    var tab by remember(target) { mutableStateOf(first) }
    var openSat by remember(target) { mutableStateOf(target.satId) }
    val shown = if (orphan == null && tab in tabs) tab else SatTab.Satellites
    // Out here, not in the header: the header leaves while a keyboard
    // crowds the window, and the sheet's search box raises one.
    var queueOpen by remember(roomId) { mutableStateOf(false) }
    if (queueOpen && row != null) RoomQueueSheet(row.room_id) { queueOpen = false }

    Surface(
        modifier = modifier,
        shape = RoundedCornerShape(10.dp),
        color = Domovoi.colors.card,
        border = BorderStroke(1.dp, Domovoi.colors.border),
    ) {
        Column(Modifier.fillMaxSize()) {
            CardHeader(shownRoom, row, roomId, onClose) { queueOpen = true }
            // A satellite in no room yet: its controls only (contract §7).
            if (orphan == null) CardTabStrip(tabs, shown) { tab = it; if (it != SatTab.Satellites) openSat = null }

            Column(
                Modifier
                    .weight(1f)
                    .fillMaxWidth()
                    .verticalScroll(rememberScrollState()),
            ) {
                when (shown) {
                    SatTab.Overview -> row?.let { SatOverviewTab(it, sats, onRefresh, roomName = shownRoom?.title) }
                    SatTab.Satellites -> RoomSatellitesTab(shownRoom, orphan, sats, openSat, { openSat = it }, onRefresh)
                    SatTab.Sessions -> SatSessionsTab(roomId)
                    SatTab.Conversations -> SatConversationsTab(roomId)
                    SatTab.Recently -> SatRecentlyPlayedTab(roomId)
                    SatTab.Notes -> SatNotesTab(roomId)
                    SatTab.Timers -> SatTimersTab(roomId)
                    SatTab.Settings -> SatSettingsTab(roomId)
                }
            }
        }
    }
}

/**
 * The detail card's own title row — and nothing at all in a window the
 * keyboard has left too short for it.
 *
 * Measured on a landscape phone (1080px tall, IME top 394): the card gets
 * y=116..394, this header takes 129px of it and [CardTabStrip] another 126,
 * so the tab CONTENT — where every field on this card lives — was left 11px.
 * With the keyboard up on the overview tab the whole uiautomator dump
 * contained NO EditText at all: the announce field, the one control in this
 * app that makes a speaker in the house talk out loud, was simply not on
 * screen while you typed into it, and neither was 'send'.
 *
 * Nothing important is lost: the room name this row shows is repeated by the
 * field's own label ("announce to kitchen"), and the close button comes back
 * the instant the keyboard closes. In portrait (578dp left) it never goes.
 *
 * A leaf so the `keyboardCrowdsTheWindow()` read — snapshot state that moves
 * on every frame of the IME animation — cannot invalidate the card body.
 */
@Composable
private fun CardHeader(room: RoomInfo?, row: Satellite?, roomId: String, onClose: () -> Unit, onQueue: () -> Unit) {
    if (keyboardCrowdsTheWindow()) return
    val online = row?.online == true
    Row(
        Modifier.fillMaxWidth().padding(start = 16.dp, end = 8.dp, top = 8.dp, bottom = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        StatusDot(if (online) Tone.Ok else Tone.Idle, live = online)
        Column(Modifier.weight(1f)) {
            Text(
                room?.title ?: roomId,
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
                color = Domovoi.colors.fg,
                maxLines = 1, overflow = TextOverflow.Ellipsis,
            )
            val n = room?.satellites?.size
            Text(
                when (n) {
                    null -> "not in a room yet"
                    1 -> "1 satellite"
                    else -> "$n satellites"
                },
                style = MaterialTheme.typography.labelSmall,
                color = Domovoi.colors.fgMuted,
            )
        }
        if (row != null) {
            Pill(row.status ?: "offline", onlinePillTone(online), live = online)
            // The room's queue, one tap from the room (batch 2 §2).
            RoomQueueButton(row.room_id, onQueue)
        }
        IconButton(onClick = onClose) {
            Icon(Icons.Filled.Close, contentDescription = "close", tint = Domovoi.colors.fgMuted)
        }
    }
    // The room's health in words with its shape (nothing for empty).
    if (room != null && roomHealthShown(room.health)) {
        RoomHealthLabel(room, Modifier.padding(start = 16.dp, end = 16.dp, bottom = 8.dp))
    }
    HorizontalDivider(color = Domovoi.colors.borderSoft)
}

/**
 * The icon tabs — and nothing at all in a crowded window. See
 * [CardHeader] for the measurement; this row is the other 126px.
 *
 * Switching tab is not something anyone does mid-word: you are typing into
 * the tab you already chose, and the strip is back before you can reach for
 * it. Dropping it is what buys the field its pixels.
 */
@Composable
private fun CardTabStrip(tabs: List<SatTab>, tab: SatTab, onTab: (SatTab) -> Unit) {
    if (keyboardCrowdsTheWindow()) return
    Row(Modifier.fillMaxWidth()) {
        tabs.forEach { t ->
            val selected = t == tab
            Column(
                modifier = Modifier
                    .weight(1f)
                    .clickable { onTab(t) }
                    .padding(vertical = 10.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Icon(
                    t.icon,
                    contentDescription = t.label,
                    tint = if (selected) Domovoi.colors.brand else Domovoi.colors.fgMuted,
                    modifier = Modifier.size(18.dp),
                )
                Box(
                    Modifier
                        .padding(top = 6.dp)
                        .width(18.dp)
                        .height(2.dp)
                        .background(if (selected) Domovoi.colors.brand else Color.Transparent),
                )
            }
        }
    }
    HorizontalDivider(color = Domovoi.colors.borderSoft)
}

/** Simple non-experimental dropdown used by the drop-in peer picker and the
 *  settings "choice" fields. */
@Composable
internal fun SatDropdown(
    value: String?,
    options: List<String>,
    placeholder: String,
    enabled: Boolean = true,
    modifier: Modifier = Modifier,
    labelOf: (String) -> String = { it },
    onSelect: (String) -> Unit,
) {
    var open by remember { mutableStateOf(false) }
    Box(modifier) {
        OutlinedButton(
            onClick = { open = true },
            enabled = enabled,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text(
                value?.takeIf { it.isNotBlank() }?.let(labelOf) ?: placeholder,
                style = MaterialTheme.typography.bodySmall,
                maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            Icon(
                Icons.Filled.ArrowDropDown,
                contentDescription = null,
                modifier = Modifier.size(18.dp),
            )
        }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            options.forEach { opt ->
                DropdownMenuItem(
                    text = { Text(labelOf(opt), style = MaterialTheme.typography.bodySmall) },
                    onClick = {
                        onSelect(opt)
                        open = false
                    },
                )
            }
        }
    }
}
