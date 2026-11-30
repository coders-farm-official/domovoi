package com.domovoi.app.ui.screens.satellites

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material.icons.filled.ChevronLeft
import androidx.compose.material3.Button
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.net.LocalSharedScreen
import com.domovoi.app.net.decode
import com.domovoi.app.ui.components.ConfirmDialog
import com.domovoi.app.ui.components.EmptyState
import com.domovoi.app.ui.components.Pill
import com.domovoi.app.ui.components.SectionLabel
import com.domovoi.app.ui.components.StatusDot
import com.domovoi.app.ui.components.Tone
import com.domovoi.app.ui.components.relTime
import com.domovoi.app.ui.components.toneColor
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch

/*
 * The room's Satellites tab (1.5.0, web satellites.jsx RoomDrawer's
 * Satellites tab and SatDeviceView): every satellite of the room with its
 * icon, name, health and version; "Upgrade all" for admin; opening one
 * shows that satellite's own controls inside the tab. There is no separate
 * satellite screen: every way that opened one opens this tab on it.
 */

/**
 * [room] the room (GET /api/rooms), null for a satellite in no room yet
 * ([orphan] its own row); [sats] every GET /api/satellites row (a device's
 * own controls read its row); [openSat] the satellite open, or null for
 * the list.
 */
@Composable
fun RoomSatellitesTab(
    room: RoomInfo?,
    orphan: Satellite?,
    sats: List<Satellite>,
    openSat: String?,
    onOpenSat: (String?) -> Unit,
    onRefresh: () -> Unit,
) {
    val list = room?.satellites ?: listOfNotNull(orphan?.let(::satFromRow))
    val opened = openSat?.let { id -> list.firstOrNull { it.satellite_id == id } }
    if (room == null) {
        // A satellite in no room yet: its controls only.
        list.firstOrNull()?.let { SatDeviceView(it, null, sats, onBack = null, onRefresh = onRefresh) }
        return
    }
    if (opened != null) {
        SatDeviceView(opened, room, sats, onBack = { onOpenSat(null) }, onRefresh = onRefresh)
        return
    }
    Column(Modifier.fillMaxWidth()) {
        RoomUpgradeAllCard(room, onRefresh)
        if (list.isEmpty()) {
            EmptyState("no satellites here yet", "approve a new one into this room")
        }
        list.forEach { sat ->
            SatListRow(sat, room) { onOpenSat(sat.satellite_id) }
            HorizontalDivider(color = Domovoi.colors.borderSoft)
        }
    }
}

/** One satellite in the list (web RoomSatelliteRow): icon, name, health,
 *  board · type · version; the whole row opens it. */
@Composable
private fun SatListRow(sat: RoomSat, room: RoomInfo, onOpen: () -> Unit) {
    val name = satelliteName(sat, room.title)
    val state = satState(sat)
    Row(
        Modifier
            .fillMaxWidth()
            .heightIn(min = 56.dp)
            .clickable(onClickLabel = "open", onClick = onOpen)
            .semantics(mergeDescendants = true) { contentDescription = "Open ${satHealthName(sat, room.title)}" }
            .padding(horizontal = 16.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        if (satKindIcon(sat.kind) != null) SatKindGlyph(sat)
        else Box(Modifier.size(24.dp), contentAlignment = Alignment.Center) {
            StatusDot(if (sat.connected) Tone.Ok else Tone.Idle, live = sat.connected)
        }
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(
                    name, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold,
                    color = Domovoi.colors.fg, maxLines = 1, overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f, fill = false),
                )
                if (sat.speaks_for_room) Pill("speaks for the room", Tone.Brand)
            }
            SatHealthPill(sat)
            Text(
                satRowDetail(sat), style = MaterialTheme.typography.labelSmall,
                color = Domovoi.colors.fgMuted, maxLines = 2, overflow = TextOverflow.Ellipsis,
            )
            satUpdateLine(sat)?.let {
                Text(it, style = MaterialTheme.typography.labelSmall, color = toneColor(Tone.Warn))
            }
        }
        Icon(
            Icons.AutoMirrored.Filled.KeyboardArrowRight, contentDescription = null,
            tint = Domovoi.colors.fgFaint, modifier = Modifier.size(20.dp),
        )
    }
}

/** A satellite's health as a pill: the server's state and words, with the
 *  shape beside it (web SatHealthPill). */
@Composable
fun SatHealthPill(sat: RoomSat) {
    val h = sat.health
    if (h == null) {
        Pill(satHealthPillText(sat), if (sat.connected) Tone.Brand else Tone.Idle, live = sat.connected)
        return
    }
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        SatMarkView(satMark(h.state), satTone(h.state))
        Pill(satHealthPillText(sat), satTone(h.state), live = h.state == "ok")
    }
}

/* ---- One satellite, inside its room ----------------------------------------- */

private enum class DeviceTab(val label: String) { Controls("controls"), Settings("settings") }

/**
 * One satellite's own view (web SatDeviceView): its name and health, what
 * needs attention, then its controls (id, type, version, last heard,
 * pairing, volume, maintenance) and its settings. Every call it makes uses
 * the satellite's own id ([satDeviceRow]).
 */
@Composable
fun SatDeviceView(sat: RoomSat, room: RoomInfo?, sats: List<Satellite>, onBack: (() -> Unit)?, onRefresh: () -> Unit) {
    val s = satDeviceRow(sat, sats)
    val own = sats.firstOrNull { it.room_id == sat.satellite_id }
    val online = s.online
    val name = satelliteName(sat, room?.title)
    var tab by remember(sat.satellite_id) { mutableStateOf(DeviceTab.Controls) }
    val reasons = sat.health?.reasons.orEmpty()

    Column(Modifier.fillMaxWidth()) {
        Row(
            Modifier.fillMaxWidth().padding(start = if (onBack != null) 4.dp else 16.dp, end = 16.dp, top = 6.dp, bottom = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            if (onBack != null) {
                IconButton(onClick = onBack) {
                    Icon(Icons.Filled.ChevronLeft, contentDescription = "All satellites", tint = Domovoi.colors.fgMuted)
                }
            }
            satKindIcon(sat.kind)?.let {
                Icon(satKindVector(it), contentDescription = null, tint = Domovoi.colors.fgMuted, modifier = Modifier.size(18.dp))
            }
            Text(
                name, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold,
                color = Domovoi.colors.fg, maxLines = 2, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
        }
        Box(Modifier.padding(start = 16.dp, end = 16.dp, bottom = 8.dp)) { SatHealthPill(sat) }
        HorizontalDivider(color = Domovoi.colors.borderSoft)
        if (room == null) {
            Text(
                SAT_NOT_IN_A_ROOM, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 10.dp),
            )
            HorizontalDivider(color = Domovoi.colors.borderSoft)
        }
        if (reasons.isNotEmpty()) {
            Column(
                Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp)
                    .semantics { contentDescription = "$name: what needs attention" },
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                reasons.forEach { r ->
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        SatMarkView(reasonMark(r.severity), reasonTone(r.severity))
                        Text(r.label ?: r.code.orEmpty(), style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fg)
                    }
                }
            }
            HorizontalDivider(color = Domovoi.colors.borderSoft)
        }
        Row(Modifier.fillMaxWidth()) {
            DeviceTab.entries.forEach { t ->
                val selected = t == tab
                Column(
                    Modifier.weight(1f).heightIn(min = 48.dp).clickable { tab = t }.padding(top = 12.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                ) {
                    Text(
                        t.label, style = MaterialTheme.typography.labelLarge,
                        color = if (selected) Domovoi.colors.brand else Domovoi.colors.fgMuted,
                    )
                    Box(
                        Modifier.padding(top = 8.dp).width(28.dp).height(2.dp)
                            .background(if (selected) Domovoi.colors.brand else Color.Transparent),
                    )
                }
            }
        }
        HorizontalDivider(color = Domovoi.colors.borderSoft)
        when (tab) {
            DeviceTab.Controls -> {
                Column(
                    Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    DeviceRow("satellite id", sat.satellite_id, mono = true)
                    DeviceRow("type", s.sat_type ?: "voice", mono = true)
                    s.board?.takeIf { it.isNotBlank() }?.let { b ->
                        val label = SAT_BOARD_LABELS[b]
                        DeviceRow("board", if (label != null && label != b) "$label · $b" else b, mono = true, muted = true)
                    }
                    DeviceRow("version", s.version ?: "—", mono = true, muted = s.version == null)
                    val heard = satLastHeardIso(sat, own)
                    DeviceRow("last heard", if (online) "active now" else if (heard != null) relTime(heard) else "never", muted = true)
                    val paired = sat.paired ?: s.pairing?.paired ?: false
                    DeviceRow("pairing", if (paired) "paired" else "unpaired", muted = !paired, tone = if (paired) Tone.Ok else null)
                }
                HorizontalDivider(color = Domovoi.colors.borderSoft)
                if (online) {
                    VolumeSection(s, who = name)
                    HorizontalDivider(color = Domovoi.colors.borderSoft)
                }
                SatDeviceMaintenance(s, name, sat.health, onRefresh)
            }
            DeviceTab.Settings -> when {
                satCan(s, "config") -> SatDeviceSettings(sat.satellite_id, name)
                s.board in PHONE_ROOM_BOARDS -> Text(
                    "The phone’s other settings stay on the phone itself.",
                    style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted,
                    modifier = Modifier.padding(horizontal = 16.dp, vertical = 12.dp),
                )
                else -> EmptyState(
                    "settings stay on the device",
                    "${s.board?.let { SAT_BOARD_LABELS[it] }?.let { "this $it" } ?: "this device"} didn't offer remote settings — change them on the device itself",
                )
            }
        }
    }
}

@Composable
private fun DeviceRow(label: String, value: String, mono: Boolean = false, muted: Boolean = false, tone: Tone? = null) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.Top) {
        SectionLabel(label, Modifier.width(96.dp))
        Text(
            value,
            style = MaterialTheme.typography.bodySmall,
            fontFamily = if (mono) FontFamily.Monospace else null,
            color = tone?.let { toneColor(it) } ?: if (muted) Domovoi.colors.fgMuted else Domovoi.colors.fg,
            modifier = Modifier.weight(1f),
        )
    }
}

/* ---- Upgrade all ------------------------------------------------------------- */

/**
 * "Upgrade all" (admin, the tier of Upgrade satellite): every connected
 * satellite the server says needs an upgrade, one at a time, each once the
 * last is back ([RoomUpgradeSequencer]). The run lives in the app's scope
 * ([RoomUpgradeRuns]), so closing the room doesn't stop it.
 */
@Composable
private fun RoomUpgradeAllCard(room: RoomInfo, onRefresh: () -> Unit) {
    val app = LocalApp.current
    val toast = LocalToast.current
    val context = LocalContext.current
    val shared = LocalSharedScreen.current
    val adminState by app.admin.state.collectAsState()
    if (!roomAdminHeld(adminState, shared)) return
    DisposableEffect(context) {
        app.adminLocker.promptHost = context
        onDispose { if (app.adminLocker.promptHost === context) app.adminLocker.promptHost = null }
    }
    val server by app.prefs.serverUrl.collectAsState()
    // The run is this house's room's: another house's "kitchen" is not this one.
    val runKey = RoomUpgradeKey.of(server, room.room_id)
    val runs by RoomUpgradeRuns.runs.collectAsState()
    val active by RoomUpgradeRuns.active.collectAsState()
    val run = runs[runKey]
    val targets = roomUpgradeTargets(room)
    var nowMs by remember { mutableLongStateOf(System.currentTimeMillis()) }
    var confirm by remember(room.room_id) { mutableStateOf(false) }
    val busy = run?.busy == true
    LaunchedEffect(busy) {
        while (busy) {
            nowMs = System.currentTimeMillis()
            delay(1000)
        }
    }
    if (targets.isEmpty() && run == null) return

    Column(
        Modifier.fillMaxWidth().background(Domovoi.colors.sunken).padding(horizontal = 16.dp, vertical = 10.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(
                roomUpgradeStatus(run, targets.size) +
                    (if (busy && run?.atMs != null) "  " + satUpgradeClock(nowMs - run.atMs) else ""),
                style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted,
                modifier = Modifier.weight(1f),
            )
            if (targets.isNotEmpty()) {
                Button(enabled = roomUpgradeAllowed(busy, runKey, active), onClick = { confirm = true }, modifier = Modifier.heightIn(min = 48.dp)) {
                    Text(if (busy) RoomAdminWords.UPGRADING else "Upgrade all")
                }
            }
        }
        if (busy) {
            Text(ROOM_UPGRADE_NOTE, style = MaterialTheme.typography.labelSmall, color = Domovoi.colors.fgFaint)
        }
        run?.results?.forEach { (n, o) ->
            Text(
                roomUpgradeLine(n, o), style = MaterialTheme.typography.bodySmall,
                color = toneColor(if (o == "done") Tone.Ok else Tone.Warn),
            )
        }
        if (run != null && !busy) Spacer(Modifier.height(2.dp))
    }
    HorizontalDivider(color = Domovoi.colors.borderSoft)

    if (confirm) {
        val list = targets.toList()
        val names = list.map { satelliteName(it, room.title) }
        ConfirmDialog(
            title = "Upgrade all",
            body = roomUpgradeConfirm(room.title, names),
            confirmLabel = "upgrade",
            onConfirm = {
                confirm = false
                // Pinned to the house it was started at: every request and
                // every poll goes there only (onlyTo), and a switch stops it.
                val pinned = server
                val here = { com.domovoi.app.net.sameServer(app.prefs.serverUrl.value, pinned) }
                val sequencer = RoomUpgradeSequencer(
                    upgrade = { id ->
                        app.admin.act { h, srv ->
                            if (!com.domovoi.app.net.sameServer(srv, pinned)) throw com.domovoi.app.net.ServerChangedException()
                            requestSatUpgrade(app.api, id, System.currentTimeMillis(), h, pinned)
                        }
                    },
                    readRooms = { app.api.get("/api/rooms", onlyTo = pinned).decode<RoomsDoc>() },
                    now = System::currentTimeMillis,
                    sleep = { delay(it) },
                    stillHere = here,
                )
                // A second tap while one runs starts nothing (the guard).
                RoomUpgradeRuns.start(runKey, app.scope) {
                    coroutineScope {
                        // Stop at once on a switch, even mid-wait.
                        val watch = launch {
                            app.prefs.serverUrl.first { !com.domovoi.app.net.sameServer(it, pinned) }
                            RoomUpgradeRuns.stopAllBut(app.prefs.serverUrl.value)
                        }
                        val results = sequencer.run(
                            list.map { it.satellite_id to satelliteName(it, room.title) },
                            onStep = { RoomUpgradeRuns.set(runKey, it) },
                            onPress = { id, p -> SatUpgradePresses.put(id, p) },
                        )
                        watch.cancel()
                        if (here()) {
                            toast(roomUpgradeSummary(results, list.size))
                            onRefresh()
                        }
                    }
                }
            },
            onDismiss = { confirm = false },
        )
    }
}
