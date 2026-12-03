package com.domovoi.app.ui.screens.satellites

import com.domovoi.app.ui.components.Tone
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.serialization.Serializable

/*
 * Satellites live inside their room (1.5.0). A room is a place; a satellite
 * is a device in it (a Raspberry Pi, a spare PC, a phone in room mode). The
 * server works health out once (domovoi/room_health.py) and GET /api/rooms
 * carries it on every satellite and every room: this file only reads what
 * it said, the dashboard's components.jsx twins (SAT_KIND_ICON,
 * SAT_HEALTH_TONE, ROOM_HEALTH_TONE, ROOM_HEALTH_ICON, satelliteName,
 * satHealthName, roomForRow, rowIsOtherRoomsSatellite) and satellites.jsx's
 * roomDrawerTarget / roomDrawerForRow / satDeviceRow. Never colour alone: a
 * label, an accessibility name and a shape go with every colour.
 *
 * Unknown values (a newer server's state, code or kind) are shown by their
 * label, in grey, and nothing else changes.
 */

// ---- GET /api/rooms --------------------------------------------------------

@Serializable
data class SatReason(
    val code: String? = null,
    val label: String? = null,
    /** The state the reason pushes the satellite to; "info" changes nothing. */
    val severity: String? = null,
)

@Serializable
data class SatHealth(
    /** ok | warn | down | off; anything else is shown grey by its label. */
    val state: String? = null,
    val label: String? = null,
    val hears: Boolean = false,
    val reasons: List<SatReason>? = null,
)

@Serializable
data class RoomHealth(
    /** ok | warn | deaf | empty. */
    val state: String? = null,
    val label: String? = null,
    val hearing: Int = 0,
    val total: Int = 0,
    val problems: Int = 0,
)

/** One satellite of a room, as GET /api/rooms lists it. */
@Serializable
data class RoomSat(
    val satellite_id: String = "",
    val name: String? = null,
    val sat_type: String? = null,
    val board: String? = null,
    val paired: Boolean? = null,
    val connected: Boolean = false,
    val speaks_for_room: Boolean = false,
    val needs_update: Boolean = false,
    /** voice | phone | tablet | video (1.5.0); null from an older server. */
    val kind: String? = null,
    val version: String? = null,
    val last_seen_at: String? = null,
    val health: SatHealth? = null,
    /** What THIS satellite declared in its own hello (contract rev 3); null
     *  when it declared nothing (a Pi), and from an older server. */
    val supports: List<String>? = null,
)

@Serializable
data class RoomInfo(
    val room_id: String = "",
    val name: String? = null,
    val satellites: List<RoomSat> = emptyList(),
    val health: RoomHealth? = null,
) {
    /** What a sentence calls it: its name, else its id. */
    val title: String get() = name?.takeIf { it.isNotBlank() } ?: room_id
}

@Serializable
data class RoomsDoc(val rooms: List<RoomInfo> = emptyList())

/** The pushes the Rooms screen re-reads on; GET /api/rooms is read again on
 *  every one of them (contract §1), and on focus. */
val ROOM_HEALTH_EVENTS: Set<String> = setOf(
    "satellites.presence.changed",
    "satellites.wifi.changed",
    "satellites.dropins.changed",
    "satellites.display.changed",
    "satellites.pending.changed",
    "satellites.health.changed",
    "room_battery.changed",
)

// ---- colours and shapes ------------------------------------------------------

/** The shape that goes with a satellite's colour (styles.css .sat-hmark). */
enum class SatMark { Dot, Triangle, Square, Ring, Plain }

/** A satellite's state, or what it reads as from a server with no health. */
fun satState(sat: RoomSat): String = sat.health?.state ?: if (sat.connected) "ok" else "down"

/** web SAT_HEALTH_TONE: green, yellow, red, grey; unknown grey. */
/** An "online"/"connected" pill: the healthy green, as the web's (#110),
 *  never the brand amber; grey when not. */
fun onlinePillTone(online: Boolean): Tone = if (online) Tone.Ok else Tone.Idle

fun satTone(state: String?): Tone = when (state) {
    "ok" -> Tone.Ok
    "warn" -> Tone.Warn
    "down" -> Tone.Err
    else -> Tone.Idle
}

/** Contract §3: filled dot, triangle, square, hollow ring. An unknown state
 *  gets the plain grey mark the dashboard draws for it. */
fun satMark(state: String?): SatMark = when (state) {
    "ok" -> SatMark.Dot
    "warn" -> SatMark.Triangle
    "down" -> SatMark.Square
    "off" -> SatMark.Ring
    else -> SatMark.Plain
}

/** A reason's mark: its severity's, "info" drawn as fine (it colours nothing). */
fun reasonMark(severity: String?): SatMark = satMark(if (severity == "info") "ok" else severity)
fun reasonTone(severity: String?): Tone = satTone(if (severity == "info") "ok" else severity)

/** web ROOM_HEALTH_TONE: ok green, warn yellow, deaf red; empty and unknown grey. */
fun roomTone(state: String?): Tone = when (state) {
    "ok" -> Tone.Ok
    "warn" -> Tone.Warn
    "deaf" -> Tone.Err
    else -> Tone.Idle
}

/** The card's thin edge: only for ok, warn and deaf (no accent for empty,
 *  nor for a state this app doesn't know). */
fun roomAccent(state: String?): Tone? = when (state) {
    "ok", "warn", "deaf" -> roomTone(state)
    else -> null
}

/** web ROOM_HEALTH_ICON: the shape that goes with the room's label. */
enum class RoomHealthShape { CircleCheck, TriangleAlert, CircleX }

fun roomHealthShape(state: String?): RoomHealthShape? = when (state) {
    "ok" -> RoomHealthShape.CircleCheck
    "warn" -> RoomHealthShape.TriangleAlert
    "deaf" -> RoomHealthShape.CircleX
    else -> null
}

/** Whether a room's health label is shown at all: never for empty. */
fun roomHealthShown(h: RoomHealth?): Boolean =
    h != null && !h.state.isNullOrBlank() && h.state != "empty" && !h.label.isNullOrBlank()

// ---- icons and names ---------------------------------------------------------

/** web SAT_KIND_ICON (Lucide audio-lines, smartphone, tablet). */
enum class SatKindIcon { AudioLines, Smartphone, Tablet }

/** A video satellite, and a kind this app doesn't know, get no icon (the
 *  dashboard draws none for them either). No kind (an older server): voice. */
fun satKindIcon(kind: String?): SatKindIcon? = when (kind ?: "voice") {
    "voice" -> SatKindIcon.AudioLines
    "phone" -> SatKindIcon.Smartphone
    "tablet" -> SatKindIcon.Tablet
    else -> null
}

/** Its name, else "Satellite for the <room name>" (web satelliteName). */
fun satelliteName(sat: RoomSat?, roomName: String?): String =
    sat?.name?.takeIf { it.isNotBlank() }
        ?: roomName?.takeIf { it.isNotBlank() }?.let { "Satellite for the $it" }
        ?: sat?.satellite_id?.takeIf { it.isNotBlank() }
        ?: "satellite"

/** "<name>, <health.label>": what a tooltip and a screen reader say (web
 *  satHealthName). From a server with no health, online or offline. */
fun satHealthName(sat: RoomSat?, roomName: String?): String {
    val label = sat?.health?.label?.takeIf { it.isNotBlank() }
    val tail = label ?: if (sat?.connected == true) "online" else "offline"
    return "${satelliteName(sat, roomName)}, $tail"
}

/** Up to this many icons on a card, then "+N" (contract §6). */
const val SAT_ICONS_PHONE_MAX = 4

data class SatIconRow(val visible: List<RoomSat>, val more: Int) {
    val empty: Boolean get() = visible.isEmpty() && more == 0
}

/** The card's icons: the satellites that have one, the first [max] shown. */
fun satIconRow(room: RoomInfo?, max: Int = SAT_ICONS_PHONE_MAX): SatIconRow {
    val shown = room?.satellites.orEmpty().filter { satKindIcon(it.kind) != null }
    return SatIconRow(shown.take(max), (shown.size - max).coerceAtLeast(0))
}

fun satMoreLabel(more: Int): String = "+$more"

/** The "+N" button's accessibility name (web .sat-hmore aria-label). */
fun satMoreName(more: Int, roomName: String): String =
    "$more more ${if (more == 1) "satellite" else "satellites"} in the $roomName"

/** A room label's tooltip (web .room-health-label title). */
fun roomHealthName(room: RoomInfo): String = "${room.title}: ${room.health?.label.orEmpty()}"

/** What the Satellites tab and the device view call a satellite's health
 *  pill: the server's label, else whether it is connected. */
fun satHealthPillText(sat: RoomSat): String =
    sat.health?.label?.takeIf { it.isNotBlank() } ?: if (sat.connected) "connected" else "not connected"

/** Behind the server: the server's health says so; a satellite with no
 *  health (one in no room yet, an older server) compares versions. */
fun satNeedsUpgrade(health: SatHealth?, version: String?, coreSha: String?): Boolean =
    if (health != null) health.reasons.orEmpty().any { it.code == "needs_upgrade" }
    else coreSha != null && version != null && version != coreSha

// ---- rooms and their GET /api/satellites rows -------------------------------

/** A GET /api/satellites row's id and the devices it lists (only for the
 *  moment before GET /api/rooms answers). */
data class RowRef(val id: String, val devices: List<String> = emptyList())

fun Satellite.ref(): RowRef = RowRef(room_id, devices.orEmpty().mapNotNull { it.satellite_id?.takeIf(String::isNotBlank) })

/** The room a row belongs to: the room with its id, else the room holding
 *  the satellite of that id (a second device's row). Null when neither. */
fun roomForRow(rowId: String, rooms: List<RoomInfo>?): RoomInfo? {
    val list = rooms.orEmpty()
    return list.firstOrNull { it.room_id == rowId }
        ?: list.firstOrNull { r -> r.satellites.any { it.satellite_id == rowId } }
}

/**
 * A row that is a satellite of ANOTHER room, already drawn by that room's
 * card: no card of its own. A room with no row of its own is drawn by its
 * first satellite's row, which then stands in for it. Before GET /api/rooms
 * answers ([rooms] null), a row another row lists among its devices.
 */
fun rowIsOtherRoomsSatellite(row: RowRef, rooms: List<RoomInfo>?, rows: List<RowRef>): Boolean {
    if (rooms != null) {
        if (rooms.any { it.room_id == row.id }) return false
        val home = roomForRow(row.id, rooms) ?: return false
        if (rows.any { it.id == home.room_id }) return true
        val ids = home.satellites.map { it.satellite_id }.toSet()
        val first = rows.firstOrNull { it.id in ids }
        return first != null && first.id != row.id
    }
    return rows.any { it !== row && it.id != row.id && row.id in it.devices }
}

/** The rows that get a card of their own. */
fun cardRows(rows: List<RowRef>, rooms: List<RoomInfo>?): List<RowRef> =
    rows.filter { !rowIsOtherRoomsSatellite(it, rooms, rows) }

/** Rooms no card row stands for (every satellite still waiting to connect,
 *  or none at all): they still get a card, drawn from GET /api/rooms. */
fun roomsWithoutCard(rooms: List<RoomInfo>?, cards: List<RowRef>): List<RoomInfo> {
    val drawn = cards.mapNotNull { roomForRow(it.id, rooms)?.room_id }.toSet()
    return rooms.orEmpty().filter { it.room_id !in drawn }
}

/** The name on a row's card: the room's name when the row stands in for
 *  another room, else the row's own id (as the dashboard). */
fun cardTitle(rowId: String, room: RoomInfo?): String = room?.title ?: rowId

/**
 * The name a person reads for a room (web roomDisplayName, owner decision
 * 2026-11-30): its display name from GET /api/rooms ("Kitchen"), found by
 * the room's id or one of its satellites' ids; the id ("kitchen") only when
 * the room has no name or the rooms aren't known.
 */
fun roomDisplayName(id: String, rooms: List<RoomInfo>?): String = roomForRow(id, rooms)?.title ?: id

/** [roomDisplayName] over [rooms], for passing around. */
fun roomNamer(rooms: List<RoomInfo>?): (String) -> String = { roomDisplayName(it, rooms) }

// ---- opening the room on a satellite (contract §7) ---------------------------

/**
 * What the room screen opens on: [roomId] a room of GET /api/rooms; [rowId]
 * a row in no room yet (or, while the rooms are unknown, the row as before);
 * [satId] the satellite to open on its Satellites tab; [satellitesTab]
 * opens that tab with no satellite open (a card's "+N").
 */
data class RoomTarget(
    val roomId: String? = null,
    val rowId: String? = null,
    val satId: String? = null,
    val satellitesTab: Boolean = false,
)

/** A link into the rooms: a room, a room on a satellite, a satellite
 *  wherever it is now, or a room's Satellites tab. */
data class RoomLink(
    val roomId: String? = null,
    val satId: String? = null,
    val satellitesTab: Boolean = false,
)

/**
 * The resolution rule (contract §7, web roomDrawerTarget). For a satellite:
 * 1. the room whose satellites contain it, open on it;
 * 2. else a row with its id that is not a room: a satellite in no room yet;
 * 3. else a room with that id: open the room;
 * 4. else nothing.
 * A room link opens the room, else a row by that id; else nothing.
 */
fun resolveRoomLink(link: RoomLink, rooms: List<RoomInfo>, rowIds: Collection<String>): RoomTarget? {
    val satId = link.satId?.takeIf { it.isNotBlank() }
    val roomId = link.roomId?.takeIf { it.isNotBlank() }
    if (satId == null && roomId == null) return null
    if (satId != null) {
        rooms.firstOrNull { r -> r.satellites.any { it.satellite_id == satId } }
            ?.let { return RoomTarget(roomId = it.room_id, satId = satId) }
        if (satId in rowIds && rooms.none { it.room_id == satId }) return RoomTarget(rowId = satId, satId = satId)
        if (rooms.any { it.room_id == satId }) return RoomTarget(roomId = satId, satellitesTab = link.satellitesTab)
    }
    if (roomId != null && rooms.any { it.room_id == roomId }) return RoomTarget(roomId = roomId, satellitesTab = link.satellitesTab)
    if (roomId != null && roomId in rowIds) return RoomTarget(rowId = roomId)
    return null
}

/**
 * [target] once the rooms are known ([rooms] non-null): one that named
 * only a row (a card tapped before GET /api/rooms answered) becomes that
 * row's room, on the satellite when the row is another room's satellite
 * ([roomTargetForRow]); anything else, or rooms still unknown, as it is.
 */
fun settleRoomTarget(target: RoomTarget, rooms: List<RoomInfo>?): RoomTarget {
    if (rooms == null || target.roomId != null) return target
    val row = target.rowId ?: return target
    val settled = roomTargetForRow(row, rooms)
    if (settled.roomId == null) return target
    return settled.copy(satId = target.satId ?: settled.satId, satellitesTab = target.satellitesTab || settled.satellitesTab)
}

/** What a card of the Rooms screen opens (web roomDrawerForRow): its room;
 *  another room's satellite opens that room on it; a row in no room alone. */
fun roomTargetForRow(rowId: String, rooms: List<RoomInfo>): RoomTarget {
    if (rooms.any { it.room_id == rowId }) return RoomTarget(roomId = rowId)
    val home = rooms.firstOrNull { r -> r.satellites.any { it.satellite_id == rowId } }
    if (home != null) return RoomTarget(roomId = home.room_id, satId = rowId)
    return RoomTarget(rowId = rowId)
}

/** A link waiting for the Rooms screen: Home's icons and cards set it, then
 *  open Settings → Rooms, which resolves it once the rooms are known. */
object RoomLinks {
    private val _pending = MutableStateFlow<RoomLink?>(null)
    val pending: StateFlow<RoomLink?> = _pending
    fun open(link: RoomLink) { _pending.value = link }
    fun consume(): RoomLink? = _pending.value.also { _pending.value = null }
}

// ---- one satellite's own row ---------------------------------------------------

/** A satellite in no room yet, as the Satellites tab lists it (web satFromRow). */
fun satFromRow(row: Satellite): RoomSat = RoomSat(
    satellite_id = row.room_id,
    sat_type = row.sat_type,
    board = row.board,
    paired = row.pairing?.paired == true,
    connected = row.online,
    version = row.version,
    kind = when {
        row.sat_type == "video" -> "video"
        row.board == "android_room" || row.board == "ios_room" -> "phone"
        else -> "voice"
    },
    last_seen_at = satLastSeenIso(row),
    // The row standing alone is its own device: its top-level board and
    // supports are that device's.
    supports = row.supports,
)

/**
 * The device's own row for its controls (web satDeviceRow): its own GET
 * /api/satellites row when it has one, else one made from what the rooms
 * say, with `room_id` its satellite id (every device route takes that id,
 * contract §8) and whether it is connected and its version from the rooms.
 */
fun satDeviceRow(sat: RoomSat, rows: List<Satellite>): Satellite {
    val own = rows.firstOrNull { it.room_id == sat.satellite_id }
    val base = own ?: Satellite(
        room_id = sat.satellite_id,
        sat_type = sat.sat_type,
        pairing = SatPairing(paired = sat.paired == true),
    )
    val status = when {
        sat.connected -> "online"
        base.status == "waiting" -> "waiting"
        else -> "offline"
    }
    // Its controls come from ITS OWN hello (contract rev 3): GET /api/rooms'
    // entry, else its entry in a row's devices[]. A row's top-level board
    // and supports describe the room's speaker, so they stand for this
    // satellite only when it is the speaker (an older server, which says
    // nothing per satellite).
    val entry = rows.asSequence().flatMap { it.devices.orEmpty().asSequence() }
        .firstOrNull { it.satellite_id == sat.satellite_id }
    val speaker = own?.takeIf { sat.speaks_for_room }
    return base.copy(
        room_id = sat.satellite_id,
        status = status,
        version = sat.version ?: base.version,
        board = sat.board ?: entry?.board ?: speaker?.board,
        supports = sat.supports ?: entry?.supports ?: speaker?.supports,
        sat_type = base.sat_type ?: sat.sat_type,
    )
}

// ---- the Satellites tab's words ---------------------------------------------

/** web SAT_BOARD_LABELS. */
val SAT_BOARD_LABELS: Map<String, String> = mapOf(
    "linux_pc" to "Linux PC",
    "windows_pc" to "Windows PC",
    "android_room" to "Android room",
)

fun satIsPhone(sat: RoomSat): Boolean = sat.board == "android_room" || sat.board == "ios_room"

/** A satellite row's second line (web RoomSatelliteRow): its board, type,
 *  version and pairing. */
fun satRowDetail(sat: RoomSat): String = buildString {
    append(sat.board?.takeIf { it.isNotBlank() }?.let { SAT_BOARD_LABELS[it] ?: it } ?: "Raspberry Pi")
    append(" · ").append(sat.sat_type?.takeIf { it.isNotBlank() } ?: "voice")
    sat.version?.takeIf { it.isNotBlank() }?.let { append(" · ").append(it) }
    if (sat.paired == false) append(" · not paired")
}

/** An older app or image that can't share the room's wake word: words only. */
fun satUpdateLine(sat: RoomSat): String? = if (!sat.needs_update) null
    else if (satIsPhone(sat)) "Update the app on this phone." else "Update the software on this satellite."

const val SAT_NOT_IN_A_ROOM =
    "Not in a room yet. Its controls are all here; it joins a room when it is approved into one or moved."

/** "last heard": now, how long ago, or never. */
fun satLastHeardIso(sat: RoomSat, row: Satellite?): String? = sat.last_seen_at ?: row?.let { satLastSeenIso(it) }

/** A per-device route's 404 for a known satellite that isn't connected is a
 *  normal answer (contract §8): say it plainly. */
fun satNotConnectedText(who: String): String = "$who isn't connected right now"

/** A device call's failure in words: a known satellite that isn't
 *  connected answers 404, said plainly; anything else as every mutation. */
fun satFailureText(action: String, who: String, e: Throwable): String =
    if (e is com.domovoi.app.net.ApiException && e.status == 404) satNotConnectedText(who)
    else com.domovoi.app.net.failureText(action, e)
