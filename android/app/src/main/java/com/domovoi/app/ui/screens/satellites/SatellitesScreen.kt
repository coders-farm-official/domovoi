package com.domovoi.app.ui.screens.satellites

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Campaign
import androidx.compose.material.icons.filled.Wifi
import androidx.compose.material3.Button
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.adaptive.currentWindowAdaptiveInfo
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.window.core.layout.WindowWidthSizeClass
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.net.decode
import com.domovoi.app.net.rememberApi
import com.domovoi.app.ui.components.EmptyState
import com.domovoi.app.ui.components.ErrorState
import com.domovoi.app.ui.components.DomovoiCard
import com.domovoi.app.ui.components.LoadingState
import com.domovoi.app.ui.components.PageHeader
import com.domovoi.app.ui.components.Pill
import com.domovoi.app.ui.components.StatusDot
import com.domovoi.app.ui.components.Tone
import com.domovoi.app.ui.components.fmtDur
import com.domovoi.app.ui.components.relTime
import com.domovoi.app.ui.components.parseInstant
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import com.domovoi.app.ui.components.toneColor
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import com.domovoi.app.net.failureText

/**
 * Satellites — per-room Pi grid + drill-in detail + broadcast composer.
 * 1.5.0: satellites live inside their room. Each card shows its room's
 * satellites as small icons and its health; tapping one opens the room on
 * its Satellites tab with that satellite open ([SatelliteDetail]).
 * Android analog of web/static/satellites.jsx. Since 2026-10-11 a Settings
 * tab (Settings → Rooms), [embedded] under the Settings header: the
 * roster's counts become its first line instead of a page header of its
 * own. Every read and action is the same either way.
 */
@Composable
fun SatellitesScreen(embedded: Boolean = false) {
    // The room screen open, if any (RoomTarget: a room, a room on one of
    // its satellites, or a satellite in no room yet). It belongs to the
    // house it was opened at: a switch closes it (core-0190).
    val server by LocalApp.current.prefs.serverUrl.collectAsState()
    var drawer by remember(server) { mutableStateOf<RoomTarget?>(null) }

    val satsState = rememberApi(
        eventTypes = setOf(
            "satellites.presence.changed",
            "satellites.wifi.changed",
            "satellites.dropins.changed",
            "music.now_playing.changed",
        ),
    ) { it.api.get("/api/satellites").decode<List<Satellite>>() }
    val sats = satsState.data ?: emptyList()
    // A row reads "online" only when the core answered (it reads every room
    // as offline while it is down): remember when, for "last heard" later
    // (RoomLastSeen.kt). At the time of the read, not of drawing it.
    remember(satsState.data, server) {
        satsState.data?.let { rows ->
            RoomsSeenOnline.record(server, rows.filter { it.online }.map { it.room_id }, System.currentTimeMillis())
        }
    }
    // The rooms and the satellites in each, with the server's health (GET
    // /api/rooms, domovoi/room_health.py): read again whenever the rows are,
    // on the other room pushes, and on coming back. A failed read keeps the
    // last answer; none at all (an older server, a phone that may not read
    // it) leaves every row standing for its room, as before.
    val roomsState = rememberApi(satsState.data, eventTypes = ROOM_HEALTH_EVENTS) {
        it.api.get("/api/rooms").decode<RoomsDoc>()
    }
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { roomsState.refresh() }
    val roomList: List<RoomInfo>? = roomsState.data?.rooms
    val roomsKnown = roomList != null
    val rooms = roomList.orEmpty()

    // A link from Home (a room card, a satellite icon, "+N"): opened once
    // the rows and the rooms have answered, by the resolution rule.
    val pendingLink by RoomLinks.pending.collectAsState()
    val roomsSettled = roomsState.data != null || roomsState.error != null
    LaunchedEffect(pendingLink, satsState.data, roomsSettled) {
        val link = pendingLink ?: return@LaunchedEffect
        if (satsState.data == null || !roomsSettled) return@LaunchedEffect
        RoomLinks.consume()
        val rowIds = sats.map { it.room_id }
        val t = if (roomList != null) resolveRoomLink(link, roomList, rowIds)
        else (link.satId ?: link.roomId)?.takeIf { it in rowIds }?.let { RoomTarget(rowId = it) }
        if (t != null) drawer = t
    }

    // 1s ticker extrapolating now-playing progress between fetches; the base
    // resets whenever a fresh payload lands so we follow the canonical
    // elapsed_sec (web: tick state reset on payload change).
    var nowMs by remember { mutableLongStateOf(System.currentTimeMillis()) }
    var tickBase by remember { mutableLongStateOf(System.currentTimeMillis()) }
    LaunchedEffect(Unit) {
        while (true) {
            delay(1000)
            nowMs = System.currentTimeMillis()
        }
    }
    val payloadKey = sats.joinToString("|") {
        "${it.room_id}:${it.now_playing?.elapsed_sec}:${it.now_playing?.song?.title}"
    }
    LaunchedEffect(payloadKey) { tickBase = System.currentTimeMillis() }
    val extraSec = ((nowMs - tickBase) / 1000.0).coerceAtLeast(0.0)

    val onlineCount = sats.count { it.online }
    val offlineCount = sats.size - onlineCount
    // A second device's own row lives inside its room: no card of its own.
    // A room no row stands for still gets one, drawn from the rooms.
    val cards = cardRows(sats.map { it.ref() }, roomList)
    val cardIds = cards.map { it.id }.toSet()
    val cardSats = sats.filter { it.room_id in cardIds }
    val roomOnly = roomsWithoutCard(roomList, cards)
    val openRow: (Satellite) -> Unit = { s ->
        drawer = if (roomsKnown) roomTargetForRow(s.room_id, rooms) else RoomTarget(rowId = s.room_id)
    }
    val openSat: (RoomInfo, String) -> Unit = { r, id -> drawer = RoomTarget(roomId = r.room_id, satId = id) }
    val openMore: (RoomInfo) -> Unit = { r -> drawer = RoomTarget(roomId = r.room_id, satellitesTab = true) }

    // A card tapped before the rooms answered named only its row: once they
    // do, it opens that row's room (on the satellite), not the row alone.
    val target = drawer?.let { settleRoomTarget(it, roomList) }
    val drawerRoom = target?.roomId?.let { id -> rooms.firstOrNull { it.room_id == id } }
    val drawerRow = target?.let { d -> sats.firstOrNull { it.room_id == (d.roomId ?: d.rowId) } }
    val open = target?.takeIf { drawerRoom != null || drawerRow != null }

    val compact = currentWindowAdaptiveInfo()
        .windowSizeClass.windowWidthSizeClass == WindowWidthSizeClass.COMPACT

    // Compact width: the detail takes over the whole screen with a back
    // affordance (web: right-side drawer overlay).
    if (compact && open != null) {
        BackHandler { drawer = null }
        Box(Modifier.fillMaxSize().padding(12.dp)) {
            SatelliteDetail(
                target = open,
                room = drawerRoom,
                row = drawerRow,
                sats = sats,
                roomsKnown = roomsKnown,
                onClose = { drawer = null },
                modifier = Modifier.fillMaxSize(),
                onRefresh = { satsState.refresh(); roomsState.refresh() },
            )
        }
        return
    }

    Row(Modifier.fillMaxSize()) {
        Box(Modifier.weight(1f)) {
            LazyVerticalGrid(
                columns = GridCells.Adaptive(280.dp),
                modifier = Modifier.fillMaxSize(),
                contentPadding = PaddingValues(16.dp),
                horizontalArrangement = Arrangement.spacedBy(14.dp),
                verticalArrangement = Arrangement.spacedBy(14.dp),
            ) {
                item(span = { GridItemSpan(maxLineSpan) }) {
                    val summary = "$onlineCount online · $offlineCount offline · ${sats.size} provisioned"
                    if (embedded) {
                        Text(summary, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgMuted)
                    } else {
                        PageHeader("Rooms", summary)
                    }
                }
                // Devices asking to join: only while this phone holds admin.
                item(span = { GridItemSpan(maxLineSpan) }) {
                    JoinRequestsCard()
                }
                // Kids' room listen-in (1.6.0): the rooms this phone may
                // listen to, and the listen log for adults.
                item(span = { GridItemSpan(maxLineSpan) }) {
                    KidsListenCard()
                }
                val err = satsState.error
                when {
                    satsState.loading && sats.isEmpty() ->
                        item(span = { GridItemSpan(maxLineSpan) }) { LoadingState() }
                    err != null && sats.isEmpty() && roomOnly.isEmpty() ->
                        item(span = { GridItemSpan(maxLineSpan) }) { ErrorState(err, satsState.refresh) }
                    sats.isEmpty() && roomOnly.isEmpty() ->
                        item(span = { GridItemSpan(maxLineSpan) }) {
                            EmptyState("no rooms set up yet", "set up a Raspberry Pi room, or use a spare phone as a room")
                        }
                    else -> {
                        items(cardSats, key = { it.room_id }) { s ->
                            val room = roomForRow(s.room_id, roomList)
                            SatCard(
                                s, room, extraSec,
                                lastSeen = satLastSeenIso(s, RoomsSeenOnline.at(server, s.room_id)),
                                onOpen = { openRow(s) },
                                onSatellite = { id -> room?.let { openSat(it, id) } },
                                onMore = { room?.let(openMore) },
                            )
                        }
                        items(roomOnly, key = { "room:" + it.room_id }) { r ->
                            RoomOnlyCard(
                                r,
                                onOpen = { drawer = RoomTarget(roomId = r.room_id) },
                                onSatellite = { id -> openSat(r, id) },
                                onMore = { openMore(r) },
                            )
                        }
                    }
                }
                item(span = { GridItemSpan(maxLineSpan) }) {
                    BroadcastComposer(onlineCount)
                }
                // Groups (V060): named sets of rooms that play one shared queue.
                item(span = { GridItemSpan(maxLineSpan) }) {
                    MusicGroupsCard(sats)
                }
                // "Use this device as a room" (roommode/).
                item(span = { GridItemSpan(maxLineSpan) }) {
                    com.domovoi.app.roommode.RoomModeEntryCard()
                }
            }
        }
        if (open != null) {
            SatelliteDetail(
                target = open,
                room = drawerRoom,
                row = drawerRow,
                sats = sats,
                roomsKnown = roomsKnown,
                onClose = { drawer = null },
                modifier = Modifier
                    .width(440.dp)
                    .fillMaxHeight()
                    .padding(top = 16.dp, end = 16.dp, bottom = 16.dp),
                onRefresh = { satsState.refresh(); roomsState.refresh() },
            )
        }
    }
}

/* ---- Satellite card ------------------------------------------------------ */

/** One room's card. [room] (GET /api/rooms) adds the room's satellites as
 *  small icons above the "active now" line and its health as a thin edge
 *  with its words (web SatCard with SatelliteHealthIcons). */
@Composable
private fun SatCard(
    s: Satellite,
    room: RoomInfo?,
    extraSec: Double,
    /** When the room was last heard from ([satLastSeenIso]). */
    lastSeen: String?,
    onOpen: () -> Unit,
    onSatellite: (String) -> Unit,
    onMore: () -> Unit,
) {
    val online = s.online
    val np = s.now_playing
    val playing = np?.state == "play" && np?.song != null
    val songDur = np?.song?.duration_sec ?: 0.0
    val elapsed = if (playing) (np?.elapsed_sec ?: 0.0) + extraSec else 0.0
    val progress = if (playing && songDur > 0) (elapsed / songDur).coerceIn(0.0, 1.0) else 0.0
    val wTone = wifiTone(s.wifi)
    val (wMain, wSub) = wifiLinkText(s.wifi)

    DomovoiCard(
        modifier = Modifier
            .fillMaxWidth()
            .alpha(if (online) 1f else 0.78f)
            .clickable(onClick = onOpen)
            .roomAccentEdge(room?.health?.state),
        padding = 0,
    ) {
        Row(
            Modifier.fillMaxWidth().padding(start = 16.dp, top = 14.dp, end = 16.dp, bottom = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            StatusDot(if (online) Tone.Ok else Tone.Idle, live = online)
            Text(
                cardTitle(s.room_id, room),
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
                color = if (online) Domovoi.colors.fg else Domovoi.colors.fgMuted,
                maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            Pill(if (online) "online" else "offline", onlinePillTone(online), live = online)
        }

        Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp).heightIn(min = 48.dp)) {
            if (playing) {
                val artist = np?.song?.artist
                Text(
                    songTitle(np) + (artist?.let { " · $it" } ?: ""),
                    style = MaterialTheme.typography.bodyMedium,
                    color = Domovoi.colors.fg,
                    maxLines = 1, overflow = TextOverflow.Ellipsis,
                )
                Row(
                    Modifier.fillMaxWidth().padding(top = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Box(
                        Modifier
                            .weight(1f)
                            .height(3.dp)
                            .clip(RoundedCornerShape(2.dp))
                            .background(Domovoi.colors.sunken),
                    ) {
                        Box(
                            Modifier
                                .fillMaxWidth(progress.toFloat())
                                .fillMaxHeight()
                                .background(Domovoi.colors.brand),
                        )
                    }
                    Text(
                        fmtDur(elapsed) + (if (songDur > 0) " / ${fmtDur(songDur)}" else ""),
                        style = MaterialTheme.typography.labelSmall,
                        color = Domovoi.colors.fgMuted,
                    )
                }
            } else {
                Text("no music", style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgFaint)
            }
        }

        if (room != null) {
            SatelliteHealthIcons(
                room, onSatellite = onSatellite, onMore = onMore,
                modifier = Modifier.padding(start = 16.dp, end = 8.dp, top = 4.dp),
            )
        }
        Spacer(Modifier.height(if (room != null) 4.dp else 12.dp))
        HorizontalDivider(color = Domovoi.colors.borderSoft)
        Row(
            Modifier.fillMaxWidth().background(Domovoi.colors.sunken)
                .padding(horizontal = 16.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Icon(
                Icons.Filled.Wifi, contentDescription = null,
                tint = toneColor(wTone), modifier = Modifier.size(13.dp),
            )
            Spacer(Modifier.width(6.dp))
            Text(
                wMain,
                style = MaterialTheme.typography.labelMedium,
                color = if (s.wifi?.mode == "ap") toneColor(wTone) else Domovoi.colors.fg,
            )
            if (wSub != null) {
                Text(
                    " · $wSub",
                    style = MaterialTheme.typography.labelSmall,
                    color = Domovoi.colors.fgMuted,
                )
            }
            Spacer(Modifier.weight(1f))
            Text(
                if (online) "active now" else lastSeen?.let { "last heard ${relTime(it)}" } ?: "never heard",
                style = MaterialTheme.typography.labelSmall,
                color = if (online) Domovoi.colors.ok else Domovoi.colors.fgFaint,
            )
        }
    }
}

/** A room no GET /api/satellites row stands for (its satellites still
 *  waiting to connect, or none yet): drawn from GET /api/rooms alone. */
@Composable
private fun RoomOnlyCard(room: RoomInfo, onOpen: () -> Unit, onSatellite: (String) -> Unit, onMore: () -> Unit) {
    val heard = room.satellites.mapNotNull { it.last_seen_at }.maxByOrNull { parseInstant(it)?.toEpochMilli() ?: 0L }
    DomovoiCard(
        modifier = Modifier.fillMaxWidth().alpha(0.78f).clickable(onClick = onOpen).roomAccentEdge(room.health?.state),
        padding = 0,
    ) {
        Row(
            Modifier.fillMaxWidth().padding(start = 16.dp, top = 14.dp, end = 16.dp, bottom = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            StatusDot(Tone.Idle)
            Text(
                room.title,
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
                color = Domovoi.colors.fgMuted,
                maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
        }
        Text(
            if (room.satellites.isEmpty()) "no satellites here yet" else "set up, not connected yet",
            style = MaterialTheme.typography.bodySmall,
            color = Domovoi.colors.fgFaint,
            modifier = Modifier.padding(horizontal = 16.dp),
        )
        SatelliteHealthIcons(
            room, onSatellite = onSatellite, onMore = onMore,
            modifier = Modifier.padding(start = 16.dp, end = 8.dp, top = 4.dp),
        )
        Spacer(Modifier.height(4.dp))
        HorizontalDivider(color = Domovoi.colors.borderSoft)
        Row(
            Modifier.fillMaxWidth().background(Domovoi.colors.sunken).padding(horizontal = 16.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Spacer(Modifier.weight(1f))
            Text(
                if (heard != null) "last heard ${relTime(heard)}" else "never heard from",
                style = MaterialTheme.typography.labelSmall,
                color = Domovoi.colors.fgFaint,
            )
        }
    }
}

/* ---- Broadcast composer -------------------------------------------------- */

@Composable
private fun BroadcastComposer(onlineCount: Int) {
    val app = LocalApp.current
    val toast = LocalToast.current
    val scope = rememberCoroutineScope()
    var msg by remember { mutableStateOf("") }
    var sending by remember { mutableStateOf(false) }

    fun send() {
        val m = msg.trim()
        if (m.isEmpty()) {
            toast("type a message first")
            return
        }
        if (onlineCount == 0) {
            toast("no rooms connected — nothing to broadcast to")
            return
        }
        scope.launch {
            sending = true
            runCatching {
                app.api.post(
                    "/api/satellites/announce-all",
                    buildJsonObject { put("message", m) },
                ).decode<AnnounceResult>()
            }.onSuccess { res ->
                // Inspect announced_to for an honest toast — a 200 can still
                // mean dead WSes underneath the active-sessions map.
                val delivered = res.announced_to
                when {
                    delivered.isEmpty() ->
                        toast("broadcast queued but no rooms accepted it (dead connections?)")
                    delivered.size < onlineCount ->
                        toast("broadcast partial — ${delivered.size}/$onlineCount reached (${delivered.joinToString(", ")})")
                    else ->
                        toast("broadcasted to ${delivered.size} room" + if (delivered.size == 1) "" else "s")
                }
                msg = ""
            }.onFailure { toast(failureText("broadcast", it)) }
            sending = false
        }
    }

    DomovoiCard(Modifier.fillMaxWidth(), padding = 0) {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 14.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Icon(
                Icons.Filled.Campaign, contentDescription = null,
                tint = Domovoi.colors.fgMuted, modifier = Modifier.size(16.dp),
            )
            Text(
                "Broadcast",
                style = MaterialTheme.typography.titleSmall,
                fontWeight = FontWeight.SemiBold,
                color = Domovoi.colors.fg,
            )
            Pill("$onlineCount online", onlinePillTone(onlineCount > 0), live = onlineCount > 0)
        }
        HorizontalDivider(color = Domovoi.colors.borderSoft)
        Column(Modifier.fillMaxWidth().background(Domovoi.colors.sunken).padding(16.dp)) {
            Text(
                "Speaks in every connected room at once.",
                style = MaterialTheme.typography.bodySmall,
                color = Domovoi.colors.fgMuted,
            )
            Row(
                Modifier.fillMaxWidth().padding(top = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedTextField(
                    value = msg,
                    onValueChange = { msg = it },
                    placeholder = { Text("dinner's ready", color = Domovoi.colors.fgSubtle) },
                    enabled = onlineCount > 0,
                    singleLine = true,
                    textStyle = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.weight(1f),
                )
                Button(
                    onClick = { send() },
                    enabled = msg.isNotBlank() && onlineCount > 0 && !sending,
                ) {
                    Icon(Icons.Filled.Campaign, contentDescription = null, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(6.dp))
                    Text("broadcast")
                }
            }
        }
    }
}
