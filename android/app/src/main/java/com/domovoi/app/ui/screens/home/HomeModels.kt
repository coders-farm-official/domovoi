package com.domovoi.app.ui.screens.home

import com.domovoi.app.net.Capabilities
import com.domovoi.app.ui.screens.music.NowPlayingGroup
import com.domovoi.app.ui.components.Tone
import com.domovoi.app.ui.components.parseInstant
import com.domovoi.app.ui.shell.EverythingRoutes
import com.domovoi.app.ui.shell.NavEntry
import com.domovoi.app.ui.shell.NavGroupInfo
import com.domovoi.app.ui.shell.PhoneBar
import com.domovoi.app.ui.shell.Route
import com.domovoi.app.ui.shell.navTree
import com.domovoi.app.ui.shell.visibleOn
import kotlinx.serialization.Serializable
import com.domovoi.app.ui.screens.satellites.RoomInfo
import com.domovoi.app.ui.screens.satellites.RowRef
import com.domovoi.app.ui.screens.satellites.SatDeviceRef
import com.domovoi.app.ui.screens.satellites.cardRows
import com.domovoi.app.ui.screens.satellites.roomsWithoutCard
import com.domovoi.app.ui.screens.satellites.roomLastSeenIso
import com.domovoi.app.ui.components.relTime
import kotlinx.serialization.json.JsonElement
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToLong

// ---------------------------------------------------------------------------
// Home — the pure half: wire models for the reads Home composes, and every
// rule web/static/home.jsx applies to them, kept free of Compose so the JVM
// tests can hold them to the web's behaviour. HomeScreen.kt draws it.
//
// Every model tolerates missing fields (nullable + defaults): the backend
// evolves, and DomovoiJson ignores unknown keys.
// ---------------------------------------------------------------------------

internal const val HOME_LIVE_POLL_MS = 30_000L       // rooms + timers, only while the socket is down
internal const val HOME_HEALTH_MS = 60_000L          // health + the problem-rows setting
internal const val HOME_FOCUS_GAP_MS = 15_000L       // back on screen: re-read at most this often
internal const val HOME_DONE_MS = 60_000L            // "done · kitchen" lingers this long
internal const val HOME_ROOM_DEBOUNCE_MS = 300L      // every /api/satellites read opens an MPD connection per room
internal const val HOME_STOP_ALL_ARM_MS = 4_000L
internal const val HOME_PHONE_ROWS = 3               // attention rows and today rows a phone shows
internal const val HOME_TODAY_ROWS = 6               // ...and a wider screen
internal const val HOME_PHONE_TIMERS = 2             // timers a phone shows, so the rooms start above the fold
internal const val HOME_FRESH_MS = 5_000L            // a read this young needs no re-read on (re)connect
internal const val HOME_SOON_SEC = 600L              // countdowns turn warn under 10 min

/** Room pushes Home re-reads on (debounced). The Wi-Fi one is merged, not re-read. */
internal val HOME_ROOM_EVENTS = setOf(
    "satellites.presence.changed", "satellites.wifi.changed", "satellites.dropins.changed",
    "satellites.display.changed", "satellites.pending.changed", "music.now_playing.changed",
)
internal const val HOME_WIFI_EVENT = "satellites.wifi.changed"

/** Pushes that re-read GET /api/rooms on Home besides every rows read. */
internal val HOME_ROOMS_DOC_EVENTS = setOf("room_battery.changed", "satellites.health.changed")

// ─── Wire models ──────────────────────────────────────────────────────────

/** GET /api/config — only what Home reads. */
@Serializable
internal data class HomeConfig(
    val bot_name: String? = null,
    // "everyone" | "summary" | "admins" (HOME_PROBLEMS_VISIBILITY). Absent
    // from a server older than the setting, which behaves as "everyone".
    val home_problems_visibility: String? = null,
)

/** GET /api/health. */
@Serializable
internal data class HomeHealth(
    val status: String? = null,
    val db_reachable: Boolean? = null,
    val domovoi_reachable: Boolean? = null,
    // ok / fallback / unavailable / stub / not_loaded; null when the core
    // did not answer (or the server predates the field).
    val stt: String? = null,
)

/** One row of GET /api/timers. A reminder is a timer with a message. */
@Serializable
internal data class HomeTimer(
    val id: Long = 0,
    val expires_at: String? = null,
    val created_at: String? = null,
    val label: String? = null,
    val message: String? = null,
    val room_id: String? = null,
    val is_reminder: Boolean = false,
)

/** Where a fire was announced, and how it went (only what Home reads). */
@Serializable
internal data class HomeFireDelivery(
    val room_id: String? = null,
    // pending | sending | spoken | interrupted | failed | offline | busy_timeout | cancelled
    val outcome: String? = null,
)

/** A timer or reminder that went off, from the server's fire ledger — only
 *  the fields Home needs. `room_id` is where it was set (null: no room). */
@Serializable
internal data class HomeFire(
    val id: Long = 0,
    val timer_id: Long = 0,
    val kind: String? = null,
    val is_reminder: Boolean = false,
    val label: String? = null,
    val message: String? = null,
    val masked: Boolean = false,
    val room_id: String? = null,
    val created_at: String? = null,
    val due_at: String? = null,
    val fired_at: String? = null,
    val heard_in: List<String> = emptyList(),
    // "heard in garage, kitchen · still announcing" — the server's words, no speech.
    val summary: String? = null,
    val deliveries: List<HomeFireDelivery> = emptyList(),
)

/** GET /api/timers: every timer in the house, soonest first, plus the
 *  server's clock — the one that decides when a timer fires — and the
 *  fires of the last ten minutes. `fires` is null from a server without
 *  the fire ledger (older, or V018 not applied): Home then falls back to
 *  guessing from rows that vanish ([TimerBook]). */
@Serializable
internal data class HomeTimerList(
    val server_now: String? = null,
    val timers: List<HomeTimer> = emptyList(),
    val fires: List<HomeFire>? = null,
)

@Serializable
internal data class HomeSong(
    val title: String? = null,
    val artist: String? = null,
    val file: String? = null,
    val duration_sec: Double? = null,
)

@Serializable
internal data class HomeNowPlaying(
    val state: String? = null,
    val song: HomeSong? = null,
    val elapsed_sec: Double? = null,
    // The group this room is in (V060), null outside one. A member room's
    // state and song are already its host's: the server answers so.
    val group: NowPlayingGroup? = null,
    // 1.6.0: the room's live stream (its host's in a group), what a phone
    // listening along plays, and the phones listening along now: the same
    // now_playing Music reads.
    val stream_url: String? = null,
    val listeners: List<com.domovoi.app.listenalong.ListenerRow> = emptyList(),
)

@Serializable
internal data class HomeWifi(
    val rx_mbits: Double? = null,
    val tx_mbits: Double? = null,
    // Since 2026-10-12 (null from an older satellite): the received signal,
    // and "ap" while the radio hosts the setup hotspot.
    val signal_dbm: Double? = null,
    val mode: String? = null,
)

@Serializable
internal data class HomeDisplay(
    val kiosk_alive: Boolean? = null,
)

/** One room of GET /api/satellites (all rooms in one call). */
@Serializable
internal data class HomeRoom(
    val room_id: String = "",
    // "online" | "offline" | "waiting" (set up, never connected)
    val status: String? = null,
    // When the room's MPD row was last (re)allocated, NOT when it was last
    // heard: only a fallback for an older server ([homeLastSeenIso]).
    val last_connected_at: String? = null,
    // When the room was last heard from (health samples, the paired hello).
    val last_seen_at: String? = null,
    val now_playing: HomeNowPlaying? = null,
    val wifi: HomeWifi? = null,
    val in_call_with: String? = null,
    val sat_type: String = "voice",
    val room_label: String? = null,
    val display: HomeDisplay? = null,
    // 1.5.0: a room's row lists the devices it holds (read only to hide a
    // second device's own row before GET /api/rooms answers).
    val devices: List<SatDeviceRef>? = null,
) {
    val online: Boolean get() = status == "online"
}

/** A room's "last seen" (satellites/RoomLastSeen.kt [roomLastSeenIso]):
 *  [seenOnlineMs] is when this app last saw it online. */
internal fun homeLastSeenIso(r: HomeRoom, seenOnlineMs: Long? = null): String? =
    roomLastSeenIso(r.last_seen_at, r.last_connected_at, seenOnlineMs)

/** The rows that get a card on Home: not a second device's own row
 *  (satellites/RoomSatellites.kt cardRows). */
internal fun homeCardRooms(rows: List<HomeRoom>, rooms: List<RoomInfo>?): List<HomeRoom> {
    val refs = rows.map { r -> RowRef(r.room_id, r.devices.orEmpty().mapNotNull { it.satellite_id }) }
    val keep = cardRows(refs, rooms).map { it.id }.toSet()
    return rows.filter { it.room_id in keep }
}

/** Rooms with satellites that no card row stands for, as waiting rooms
 *  (set up, not connected yet). An empty room has nothing to show here. */
internal fun homeWaitingRooms(cards: List<HomeRoom>, rooms: List<RoomInfo>?): List<HomeRoom> =
    roomsWithoutCard(rooms, cards.map { RowRef(it.room_id) })
        .filter { it.satellites.isNotEmpty() }
        .map { HomeRoom(room_id = it.room_id, status = "waiting") }

/** One plugin of GET /api/plugins (open: errors show for everyone). */
@Serializable
internal data class HomePlugin(
    val slug: String = "",
    val name: String? = null,
    val enabled: Boolean? = null,
    val status: String? = null,
    val web_load_error: JsonElement? = null,
    val page_errors: JsonElement? = null,
)

@Serializable
internal data class HomePlugins(val plugins: List<HomePlugin> = emptyList())

/** A media request — only its kind and status; never its text. */
@Serializable
internal data class HomeAcquisition(
    val id: Long = 0,
    val kind: String? = null,
    val status: String? = null,
)

@Serializable
internal data class HomeAcquisitions(
    val acquisitions: List<HomeAcquisition> = emptyList(),
    val can_fulfill_query: Boolean? = null,
    val can_fulfill_url: Boolean? = null,
    val core_reachable: Boolean = false,
)

/** A calendar event as Home shows it. No description field on purpose:
 *  Home never shows one, so it never even decodes one. */
@Serializable
internal data class HomeEvent(
    val id: Long = 0,
    val title: String = "",
    val starts_at: String = "",
    val ends_at: String? = null,
    val location: String? = null,
    /** 1.3.0: an all-day event, read by its written date. */
    val all_day: Boolean = false,
    /** The calendar it comes from (a linked or phone one); null for the
     *  household's own. Its colour is for the row's dot only. */
    val calendar_name: String? = null,
    val calendar_color: String? = null,
    val calendar_kind: String? = null,
    /** A private event a phone shared as busy (server V057). */
    val busy: Boolean = false,
)

@Serializable
internal data class HomeAnnounceResult(
    val announced_to: List<String> = emptyList(),
    /** Rooms on a call, which hear it when the call ends (absent from an
     *  older server). */
    val after_call: List<String> = emptyList(),
    /** Room to ref, for asking what became of a held line
     *  (alerts/HeldAnnouncements.kt). */
    val held: Map<String, String> = emptyMap(),
)

// ─── Small helpers ────────────────────────────────────────────────────────

internal fun isoMs(iso: String?): Long? = parseInstant(iso)?.toEpochMilli()

internal fun plural(n: Int, one: String, many: String = "${one}s"): String =
    "$n ${if (n == 1) one else many}"

private val HOME_WEEKDAYS = listOf("mon", "tue", "wed", "thu", "fri", "sat", "sun")
private val HOME_MONTHS = listOf("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")

/** "mon 28 sep" — the header's date (web HomeFmtDate). */
internal fun homeDate(ms: Long, zone: ZoneId): String {
    val d = Instant.ofEpochMilli(ms).atZone(zone)
    return "${HOME_WEEKDAYS[d.dayOfWeek.value - 1]} ${d.dayOfMonth} ${HOME_MONTHS[d.monthValue - 1]}"
}

private val clockFmt = DateTimeFormatter.ofPattern("h:mm a", Locale.US)

/** "9:00am" — the calendar's clock (web fmtClock). */
internal fun homeClock(ms: Long, zone: ZoneId): String =
    Instant.ofEpochMilli(ms).atZone(zone).format(clockFmt).lowercase(Locale.US).replace(" ", "")

/** Local midnight of the day [ms] falls in, [plusDays] later. */
internal fun dayStartMs(ms: Long, zone: ZoneId, plusDays: Long = 0): Long =
    Instant.ofEpochMilli(ms).atZone(zone).toLocalDate().plusDays(plusDays)
        .atStartOfDay(zone).toInstant().toEpochMilli()

/** "12m 04s", "1h 5m", "40s" — the web's fmtRemaining; "2d 3h" past a day. */
internal fun fmtLeft(sec: Long): String {
    val s = max(0L, sec)
    if (s >= 86_400) return "${s / 86_400}d ${(s % 86_400) / 3600}h"
    val h = s / 3600
    val m = (s % 3600) / 60
    val ss = s % 60
    return when {
        h > 0 -> "${h}h ${m}m"
        m > 0 -> "${m}m ${ss.toString().padStart(2, '0')}s"
        else -> "${ss}s"
    }
}

// ─── Timers ───────────────────────────────────────────────────────────────

/**
 * What a timer is called. A reminder's words are household content and show
 * — except on a shared screen, where it reads "reminder · office". A timer's
 * own label ("pasta") is low-risk and always shows.
 */
internal fun timerTitle(t: HomeTimer, shared: Boolean, nameOf: (String) -> String = { it }): String {
    if (t.is_reminder) {
        return if (shared) "reminder · ${t.room_id?.let(nameOf) ?: "no room"}"
        else t.message?.takeIf { it.isNotEmpty() } ?: t.label?.takeIf { it.isNotEmpty() } ?: "reminder"
    }
    t.label?.takeIf { it.isNotEmpty() }?.let { return it }
    val at = isoMs(t.expires_at)
    val created = isoMs(t.created_at)
    val total = if (at != null && created != null) (at - created) / 1000.0 else Double.NaN
    if (!(total > 0)) return "timer"
    return if (total < 90) "${total.roundToLong()}s timer" else "${(total / 60).roundToLong()} min timer"
}

/** ...and what a toast calls it: "cancelled pasta timer". */
internal fun timerNoun(t: HomeTimer, shared: Boolean): String = when {
    t.is_reminder -> "reminder"
    !t.label.isNullOrEmpty() -> "${t.label} timer"
    else -> timerTitle(t, shared)
}

/** Whole seconds until [t] fires, against the SERVER's clock ([nowMs] is
 *  already offset by [serverOffsetMs]). Never negative. */
internal fun secondsLeft(t: HomeTimer, nowMs: Long): Long {
    val at = isoMs(t.expires_at) ?: return 0
    return max(0L, ((at - nowMs) / 1000.0).roundToLong())
}

/** How much of [t] has run, 0..1, for its elapsed bar. */
internal fun elapsedFraction(t: HomeTimer, nowMs: Long): Float {
    val at = isoMs(t.expires_at) ?: return 0f
    val created = isoMs(t.created_at) ?: return 0f
    val span = at - created
    if (span <= 0) return 0f
    return ((nowMs - created).toFloat() / span).coerceIn(0f, 1f)
}

/** Server clock minus this phone's, from a read received at [receivedAtMs]:
 *  a phone whose clock is minutes off still counts down to the second. */
internal fun serverOffsetMs(serverNow: String?, receivedAtMs: Long): Long =
    isoMs(serverNow)?.let { it - receivedAtMs } ?: 0L

/** A "done · kitchen" line: what fired, when, and — from the fire ledger —
 *  where it was heard ([summary]) and the dot's tone. */
internal data class DoneTimer(
    val timer: HomeTimer,
    val doneAtMs: Long,
    val summary: String? = null,
    val tone: Tone = Tone.Ok,
)

internal data class TimerView(val active: List<HomeTimer>, val done: List<DoneTimer>)

/**
 * The house's timers plus the ones that just fired (web HomeHooks.useTimers).
 * The server deletes a timer the moment it fires, so this is the only place
 * that remembers it for the minute of "done · kitchen". A timer that vanishes
 * well before its time was cancelled, not fired, and leaves no line; so does
 * one this phone cancelled ([cancelled]). One instance per Home, main thread.
 */
internal class TimerBook {
    private var prev: Map<Long, HomeTimer> = emptyMap()
    private val fired = LinkedHashMap<Long, DoneTimer>()

    /** Ids this phone asked to cancel: never "done" when they vanish. */
    val cancelled: MutableSet<Long> = mutableSetOf()

    /** A new read arrived: anything gone from it that was due within 2 s fired. */
    fun observe(list: List<HomeTimer>, nowMs: Long) {
        val next = list.associateBy { it.id }
        for ((id, t) in prev) {
            if (id in next || id in cancelled) continue
            val at = isoMs(t.expires_at) ?: continue
            if (at <= nowMs + 2000) fired[id] = DoneTimer(t, at)
        }
        prev = next
    }

    /** Running timers (in the read's order, soonest first) and the done lines,
     *  newest first, each for [HOME_DONE_MS] after it fired. */
    fun view(list: List<HomeTimer>, nowMs: Long): TimerView {
        val active = mutableListOf<HomeTimer>()
        val done = LinkedHashMap<Long, DoneTimer>()
        for (t in list) {
            val at = isoMs(t.expires_at) ?: continue
            if (at > nowMs) active += t
            else if (t.id !in cancelled) done[t.id] = DoneTimer(t, at)
        }
        val it = fired.entries.iterator()
        while (it.hasNext()) {
            val (id, d) = it.next()
            if (nowMs - d.doneAtMs >= HOME_DONE_MS) it.remove()
            else if (id !in done) done[id] = d
        }
        val doneList = done.values
            .filter { nowMs - it.doneAtMs < HOME_DONE_MS }
            .sortedByDescending { it.doneAtMs }
        return TimerView(active, doneList)
    }
}

/** A fire as the timer it was, for the title rules ([timerTitle]). */
internal fun fireAsTimer(f: HomeFire): HomeTimer = HomeTimer(
    id = f.timer_id,
    expires_at = f.due_at,
    created_at = f.created_at,
    label = f.label,
    message = f.message,
    room_id = f.room_id,
    is_reminder = f.is_reminder || f.kind == "reminder",
)

/** Heard somewhere: ok. Still announcing: warn. Heard nowhere: err. */
internal fun fireTone(f: HomeFire): Tone = when {
    f.heard_in.isNotEmpty() -> Tone.Ok
    f.deliveries.any { it.outcome == "pending" || it.outcome == "sending" } -> Tone.Warn
    else -> Tone.Err
}

/** The done lines, from the fire ledger alone: every fire younger than
 *  [HOME_DONE_MS] on the server's clock ([nowMs]), newest first. A timer
 *  that merely vanished (cancelled anywhere) draws nothing. */
internal fun fireDoneLines(fires: List<HomeFire>, nowMs: Long): List<DoneTimer> =
    fires.mapNotNull { f -> isoMs(f.fired_at)?.let { f to it } }
        .filter { (_, at) -> nowMs - at < HOME_DONE_MS }
        .sortedByDescending { (_, at) -> at }
        .map { (f, at) -> DoneTimer(fireAsTimer(f), at, f.summary?.takeIf { it.isNotEmpty() }, fireTone(f)) }

/**
 * Home's timers: the running ones, and the done lines — from the server's
 * fire ledger when the read carries one (`fires` present), else from
 * [TimerBook]'s watching rows vanish, exactly as before the ledger existed.
 */
internal fun homeTimerView(list: HomeTimerList?, book: TimerBook, nowMs: Long): TimerView {
    val rows = list?.timers.orEmpty()
    val legacy = book.view(rows, nowMs)
    val fires = list?.fires ?: return legacy
    return TimerView(legacy.active, fireDoneLines(fires, nowMs))
}

/** Seconds to the soonest running timer in each room — the rooms' chips. */
internal fun timerLeftByRoom(active: List<HomeTimer>, nowMs: Long): Map<String, Long> {
    val out = LinkedHashMap<String, Long>()
    for (t in active) {
        val room = t.room_id ?: continue
        if (room !in out) out[room] = secondsLeft(t, nowMs)
    }
    return out
}

// ─── Rooms ────────────────────────────────────────────────────────────────

/**
 * What a room is playing, or null. Only an online room that is playing or
 * paused has a song: a STOPPED room's player keeps the last song loaded and
 * the read still names it (state "stop", song set), which made a room
 * nobody was listening to look like it was playing that song at 0:00 on
 * Home while Music and Satellites said nothing (2026-10-11). A stopped room
 * is quiet, as everywhere else — the web's HomeRoomSong.
 */
internal fun roomSong(r: HomeRoom): HomeSong? {
    val np = r.now_playing ?: return null
    if (!r.online || np.song == null) return null
    return if (np.state == "play" || np.state == "pause") np.song else null
}

/**
 * A room's now-playing as Music's room cards read it, for Listen along on
 * Home (1.6.0): the same Join rule ([com.domovoi.app.ui.screens.music.showsJoin])
 * then decides. Null for a room offline, or while the read is a stale one
 * (the core down, or a kept read): what it plays now isn't known.
 */
internal fun homeListenRoom(r: HomeRoom, stale: Boolean): com.domovoi.app.ui.screens.music.NowPlayingRoom? {
    val np = r.now_playing ?: return null
    if (!r.online || stale) return null
    return com.domovoi.app.ui.screens.music.NowPlayingRoom(
        roomId = r.room_id,
        state = np.state,
        group = np.group,
        streamUrl = np.stream_url,
        listeners = np.listeners,
    )
}

/** Playing, then paused, then online and quiet, then waiting, then offline. */
internal fun roomRank(r: HomeRoom): Int {
    val np = r.now_playing
    val hasSong = np?.song != null
    return when {
        r.online && hasSong && np?.state == "play" -> 0
        r.online && hasSong && np?.state == "pause" -> 1
        r.online -> 2
        r.status == "waiting" -> 3
        else -> 4
    }
}

internal fun sortRooms(rooms: List<HomeRoom>): List<HomeRoom> =
    rooms.sortedWith(compareBy<HomeRoom>({ roomRank(it) }, { it.room_id }))

internal data class RoomGroup(val label: String?, val rooms: List<HomeRoom>)

/** Rooms under their physical-room labels, labels A→Z, the unlabelled
 *  last as "ungrouped" — or one unlabelled group when nobody set a label. */
internal fun groupRooms(sorted: List<HomeRoom>): List<RoomGroup> {
    val labels = sorted.mapNotNull { it.room_label?.takeIf { l -> l.isNotEmpty() } }.distinct().sorted()
    if (labels.isEmpty()) return listOf(RoomGroup(null, sorted))
    val out = labels.map { l -> RoomGroup(l, sorted.filter { it.room_label == l }) }
    val loose = sorted.filter { it.room_label.isNullOrEmpty() }
    return if (loose.isEmpty()) out else out + RoomGroup("ungrouped", loose)
}

/** A Wi-Fi push carries every room's new link: merged in, never re-read
 *  (every room sends one a minute). Nothing else is taken from it. */
internal fun mergeWifi(rooms: List<HomeRoom>, push: Map<String, HomeWifi>?): List<HomeRoom> {
    if (push.isNullOrEmpty()) return rooms
    return rooms.map { r ->
        val w = push[r.room_id] ?: return@map r
        r.copy(wifi = (r.wifi ?: HomeWifi()).copy(
            rx_mbits = w.rx_mbits, tx_mbits = w.tx_mbits, signal_dbm = w.signal_dbm, mode = w.mode,
        ))
    }
}

/** Where a room's song is now: the read's elapsed_sec plus the time since
 *  the read while it plays. A stale read (the core is down) is where it was.
 *  Never past the song's end: between a song ending and the read that
 *  brings the next one, the count used to run on ("0:14 / 0:13"). */
internal fun roomElapsedSec(r: HomeRoom, stale: Boolean, sinceReadSec: Double): Double {
    val np = r.now_playing ?: return 0.0
    val song = roomSong(r) ?: return 0.0
    val playing = np.state == "play"
    val ran = (np.elapsed_sec ?: 0.0) + if (playing && !stale) sinceReadSec else 0.0
    val dur = song.duration_sec ?: 0.0
    return if (dur > 0) min(ran, dur) else ran
}

internal fun roomProgress(r: HomeRoom, elapsedSec: Double): Float {
    val dur = r.now_playing?.song?.duration_sec ?: 0.0
    return if (dur > 0) min(1.0, elapsedSec / dur).toFloat() else 0f
}

internal fun songTitle(song: HomeSong?): String =
    song?.title?.takeIf { it.isNotEmpty() }
        ?: song?.file?.substringAfterLast('/')?.takeIf { it.isNotEmpty() }
        ?: "unknown"

/** Weak Wi-Fi is the web wifiTone's 'err' band: by signal (below -70 dBm,
 *  or the radio hosting the setup hotspot) when the satellite reports one;
 *  an older satellite's rate under 5 Mbit/s otherwise. An idle link reads
 *  the 1 Mbit/s beacon rate, so a signal-reporting room is never weak for
 *  its rate alone. */
internal fun weakWifi(r: HomeRoom): Boolean {
    val w = r.wifi ?: return false
    if (!r.online) return false
    if (w.mode == "ap") return true
    w.signal_dbm?.let { return it < -70.0 }
    val rx = w.rx_mbits ?: return false
    return rx < 5
}

internal fun kioskDead(r: HomeRoom): Boolean =
    r.online && r.sat_type == "video" && r.display?.kiosk_alive == false

// ─── Status line ──────────────────────────────────────────────────────────

/**
 * "3 online · 1 offline · 2 playing · 1 timer" — from the sections below,
 * no extra fetch. [rooms] is null until the rooms read has answered with
 * data; the timer counts come from the database, not that read, so they
 * count on their own.
 *
 * With the core down nobody can say which rooms are online (the server
 * reads every one as offline then): "last known · 4 rooms · last seen 2m
 * ago", the newest of the rooms' [lastSeen], never "0 online · 4 offline"
 * (owner, 2026-12-02; home.jsx). [heldAsOf] is set when the rooms shown
 * are an earlier read kept after the last one failed: "last known as of
 * 2:14pm · 4 rooms", the time of that read, not an age that would say
 * the rooms were offline that long.
 */
internal fun statusLine(
    rooms: List<HomeRoom>?,
    coreDown: Boolean,
    active: List<HomeTimer>,
    lastSeen: (HomeRoom) -> String? = { homeLastSeenIso(it) },
    heldAsOf: String? = null,
): List<String> {
    val line = mutableListOf<String>()
    if (rooms != null) {
        if (rooms.isEmpty()) {
            line += "no rooms yet"
        } else if (heldAsOf != null) {
            line += "last known as of $heldAsOf"
            line += plural(rooms.size, "room")
        } else if (coreDown) {
            line += "last known"
            line += plural(rooms.size, "room")
            rooms.mapNotNull { r -> lastSeen(r)?.let { parseInstant(it) } }.maxOrNull()
                ?.let { line += "last seen ${relTime(it.toString())}" }
        } else {
            line += "${rooms.count { it.online }} online"
            val off = rooms.count { it.status == "offline" }
            val wait = rooms.count { it.status == "waiting" }
            if (off > 0) line += "$off offline"
            if (wait > 0) line += "$wait waiting"
            val playing = rooms.count { roomRank(it) == 0 }
            if (playing > 0) line += "$playing playing"
        }
    }
    val nTimers = active.count { !it.is_reminder }
    val nReminders = active.size - nTimers
    if (nTimers > 0) line += plural(nTimers, "timer")
    if (nReminders > 0) line += plural(nReminders, "reminder")
    return line
}

/** When a kept rooms read was made, for "last known as of …": "2:14pm"
 *  today, "sun 1 dec, 2:14pm" on another day. */
internal fun heldAsOfText(readMs: Long, nowMs: Long, zone: ZoneId): String {
    val clock = homeClock(readMs, zone)
    return if (dayStartMs(readMs, zone) == dayStartMs(nowMs, zone)) clock else "${homeDate(readMs, zone)}, $clock"
}

/** The line under a room's name when no song is shown. [stale]: the core
 *  is down or the read is a kept one, so whether the room is online now is
 *  unknown. [heldAsOf]: the time of that kept read. */
internal fun roomQuietText(r: HomeRoom, stale: Boolean, lastSeen: String?, heldAsOf: String? = null): String = when {
    heldAsOf != null -> "as of $heldAsOf"
    r.online && !stale -> "quiet"
    r.status == "waiting" -> "set up, not connected yet"
    lastSeen != null -> "last seen ${relTime(lastSeen)}"
    else -> "never connected"
}

// ─── Is my house OK? ──────────────────────────────────────────────────────

/** One check of GET /api/house-check (only what Home reads). */
@Serializable
internal data class HouseCheckItem(
    val key: String = "",
    // ok | warn | err | idle | info
    val tone: String? = null,
)

/** GET /api/house-check (1.6.0, "Is my house OK?"): the house's one
 *  sentence from what it already knows. The server follows "Who sees
 *  problems" itself: `audience` `none` (and `ok` null) under "admins only". */
@Serializable
internal data class HouseCheck(
    val ok: Boolean? = null,
    val summary: String? = null,
    val attention: Int? = null,
    val checks: List<HouseCheckItem> = emptyList(),
    val audience: String? = null,
)

/** What Home's "is my house OK?" card says, or null for no card (web
 *  HomeHouseCheckLine): nothing read, nothing the household may see, or no
 *  answer. A shared screen shows the count at most, as Health does. */
internal fun houseCheckLine(doc: HouseCheck?, shared: Boolean): Pair<Tone, String>? {
    val summary = doc?.summary ?: return null
    val ok = doc.ok ?: return null
    if (doc.audience == "none") return null
    val tone = when {
        ok -> Tone.Ok
        doc.checks.any { it.tone == "err" } -> Tone.Err
        else -> Tone.Warn
    }
    val text = if (!shared) summary
    else if (ok) "Everything looks fine."
    else plural(doc.attention ?: 0, "thing needs", "things need") + " attention."
    return tone to text
}

// ─── Needs attention ──────────────────────────────────────────────────────

/** Where a problem row leads: an app screen, or — for what only the
 *  dashboard can show (the plugin list) — the dashboard in the browser. */
internal sealed interface HomeTarget {
    data class Screen(val route: Route) : HomeTarget
    data class Dashboard(val hash: String) : HomeTarget
    /** A section of the app's Settings, by its key (SettingsSection). */
    data class Settings(val tab: String) : HomeTarget
}

/** Deep link into the connected server's dashboard ("<server>/#plugins");
 *  null with no server configured. */
internal fun dashboardUrl(serverUrl: String?, hash: String): String? {
    val base = serverUrl?.trim()?.trimEnd('/').orEmpty()
    if (base.isEmpty()) return null
    return "$base/$hash"
}

internal data class AttentionRow(
    val key: String,
    val tone: Tone,
    val text: String,
    /** Where a tap goes; null for a row that opens nothing (the update notice). */
    val target: HomeTarget?,
    /** When it happened (ISO), shown relative — "offline · 2h ago". */
    val at: String? = null,
    /** The update notice's lines (HomeUpdateNotice.kt): drawn as its own
     *  wrapping row, not one line. Null for every other row. */
    val update: UpdateNoticeLines? = null,
)

/** What the "needs attention" card shows. */
internal sealed interface AttentionView {
    data object None : AttentionView
    /** "something needs the admin's attention", with how many things, and
     *  under it the rows that aren't problems ([withRow]). */
    data class Summary(val count: Int, val extra: List<AttentionRow> = emptyList()) : AttentionView
    data class Rows(val rows: List<AttentionRow>) : AttentionView
}

/**
 * Friend Houses' unread messages (web HomeFriendHousesRow): one row, not a
 * problem, a count only (no names, no text), opening Friend houses on its
 * Messages. Null at 0, and null when [unread] is unknown (not read, a
 * server without the count, or Friend Houses hidden here: nothing to open).
 */
internal fun fhUnreadRow(unread: Int?): AttentionRow? {
    val n = unread ?: return null
    if (n <= 0) return null
    return AttentionRow(
        key = "fh-unread",
        tone = Tone.Brand,
        text = plural(n, "unread Friend Houses message"),
        target = HomeTarget.Screen(Route.FriendHouses),
    )
}

/** [row] added to whatever the problems show (web HomeWithRow): after the
 *  rows, below a summary line, or on its own. Not subject to the problem
 *  rows' visibility setting: it is the household's own inbox. */
internal fun withRow(view: AttentionView, row: AttentionRow?): AttentionView = when {
    row == null -> view
    view is AttentionView.Rows -> AttentionView.Rows(view.rows + row)
    view is AttentionView.Summary -> view.copy(extra = view.extra + row)
    else -> AttentionView.Rows(listOf(row))
}

/**
 * Who sees which rows (HOME_PROBLEMS_VISIBILITY, admin-set; web
 * HomeAttentionView) — for a household member, which is all this app ever is:
 *   everyone  the rows they can notice
 *   summary   one neutral line
 *   admins    nothing
 * A shared screen shows the neutral line at most, whatever the setting.
 * Until the setting has answered ([settingKnown]) nothing shows, so an
 * "admins only" house never flashes its rows while /api/config loads.
 */
internal fun attentionView(
    rows: List<AttentionRow>,
    visibility: String?,
    shared: Boolean,
    settingKnown: Boolean,
): AttentionView {
    if (!settingKnown) return AttentionView.None
    val summary = if (rows.isEmpty()) AttentionView.None else AttentionView.Summary(rows.size)
    if (shared) return if (visibility != "admins") summary else AttentionView.None
    return when (visibility) {
        "admins" -> AttentionView.None
        "summary" -> summary
        else -> AttentionView.Rows(rows)
    }
}

// ─── Today / next ─────────────────────────────────────────────────────────

/** The date an all-day event's ISO string names, as written ("2026-10-01"
 *  of "2026-10-01T00:00:00Z"): never moved into another zone. */
private fun writtenDay(iso: String?): java.time.LocalDate? =
    iso?.trim()?.takeIf { it.length >= 10 }?.let { runCatching { java.time.LocalDate.parse(it.take(10)) }.getOrNull() }

internal fun eventStartMs(e: HomeEvent, zone: ZoneId = ZoneId.systemDefault()): Long =
    (if (e.all_day) writtenDay(e.starts_at)?.atStartOfDay(zone)?.toInstant()?.toEpochMilli() else null)
        ?: isoMs(e.starts_at) ?: Long.MAX_VALUE

/** An event with no end runs an hour; an all-day one to the end of its
 *  last day. */
internal fun eventEndMs(e: HomeEvent, zone: ZoneId = ZoneId.systemDefault()): Long {
    if (e.all_day) {
        writtenDay(e.ends_at)?.let { return it.atStartOfDay(zone).toInstant().toEpochMilli() }
        writtenDay(e.starts_at)?.let { return it.plusDays(1).atStartOfDay(zone).toInstant().toEpochMilli() }
    }
    return isoMs(e.ends_at) ?: (eventStartMs(e, zone).takeIf { it != Long.MAX_VALUE }?.plus(3_600_000) ?: Long.MAX_VALUE)
}

/** How many rows "today / next" shows on a wider screen (a phone shows
 *  [HOME_PHONE_ROWS]). */
internal const val HOME_NEXT_ROWS = 5

/** What it says when the coming week is empty. */
internal const val HOME_CAL_EMPTY = "nothing on the calendar this week"

internal data class TodayRow(
    val event: HomeEvent,
    val startMs: Long,
    val endMs: Long?,
    /** "busy" on a shared screen. */
    val title: String,
    /** Never on a shared screen. */
    val location: String?,
    val running: Boolean,
    val allDay: Boolean = false,
    /** The calendar's own colour (0xAARRGGBB) for the row's dot; null for
     *  the household's own events, which get none. */
    val dot: Long? = null,
    /** The calendar's name beside the dot ("Work"), so the source is not
     *  told by colour alone; never on a shared screen, and null for the
     *  household's own events. */
    val calendar: String? = null,
)

internal data class TodayDay(val label: String, val rows: List<TodayRow>)

/** "#33b679" → 0xFF33B679; anything else null. */
internal fun homeHexColor(hex: String?): Long? {
    val h = hex?.trim()?.removePrefix("#") ?: return null
    if (h.length != 6 || !h.all { it.isDigit() || it.lowercaseChar() in 'a'..'f' }) return null
    return 0xFF000000L or h.toLong(16)
}

/**
 * Today / next: the events still to come or under way in the coming week
 * (from now to local midnight 7 days on), across the household's calendar
 * and every linked and phone calendar, soonest first, at most [limit]
 * ([HOME_NEXT_ROWS], or [HOME_PHONE_ROWS] on a phone), under "today",
 * "tomorrow" or the day ("thu 1 oct"). The cap is applied before the
 * grouping, so a day whose every row was cut leaves no bare label behind.
 * Never the description; a shared screen gets the times and "busy" only.
 * Empty when there is none — then it says [HOME_CAL_EMPTY].
 */
internal fun todayDays(
    events: List<HomeEvent>,
    nowMs: Long,
    zone: ZoneId,
    shared: Boolean,
    limit: Int = HOME_NEXT_ROWS,
): List<TodayDay> {
    val d1 = dayStartMs(nowMs, zone, 1)
    val d2 = dayStartMs(nowMs, zone, 2)
    val d7 = dayStartMs(nowMs, zone, 7)
    val shown = events.sortedBy { eventStartMs(it, zone) }
        .filter { eventStartMs(it, zone) < d7 && eventEndMs(it, zone) > nowMs }
        .take(limit)
    fun row(e: HomeEvent): TodayRow {
        val start = eventStartMs(e, zone)
        return TodayRow(
            event = e,
            startMs = start,
            endMs = if (e.all_day) null else isoMs(e.ends_at),
            title = when {
                shared -> "busy"
                e.busy -> "Busy"
                else -> e.title.ifBlank { "(no title)" }
            },
            location = if (shared || e.busy) null else e.location?.takeIf { it.isNotEmpty() },
            running = !e.all_day && start <= nowMs && nowMs < eventEndMs(e, zone),
            allDay = e.all_day,
            dot = homeHexColor(e.calendar_color),
            calendar = if (shared) null else e.calendar_name?.trim()?.takeIf { it.isNotEmpty() },
        )
    }
    // An event under way since before today sits under today.
    fun label(start: Long): String = when {
        start < d1 -> "today"
        start < d2 -> "tomorrow"
        else -> homeDate(start, zone)
    }
    return shown.groupBy { label(eventStartMs(it, zone)) }
        .map { (l, list) -> TodayDay(l, list.map(::row)) }
}

/** GET path for the events Home needs: from local midnight (an event
 *  already under way must still show — the server filters on starts_at)
 *  through the week. */
internal fun calendarPath(dayStartMs: Long, zone: ZoneId): String {
    val end = dayStartMs(dayStartMs, zone, 7)
    fun enc(ms: Long) = java.net.URLEncoder.encode(Instant.ofEpochMilli(ms).toString(), "UTF-8")
    return "/api/calendar/events?start=${enc(dayStartMs)}&end=${enc(end)}&limit=50"
}

// ─── First run ────────────────────────────────────────────────────────────

/** When the server's manual can't be read. Like Start here's own first
 *  phrase, it works on a fresh install: a timer, by its fast path, offline
 *  (domovoi/tests/test_manual_content.py). */
internal const val HOME_HINT_FALLBACK = "set a timer for 10 minutes"

/** The first-run hint: the user manual's Start here, its first "try saying"
 *  phrase ([startPhrase] of the connected server's manual), else the
 *  fallback. The dashboard's Home says the same (web/static/home.jsx). */
internal fun hintPhrase(startPhrase: String?): String = startPhrase?.takeIf { it.isNotBlank() } ?: HOME_HINT_FALLBACK

// ─── Everything ───────────────────────────────────────────────────────────

/** The "everything" grid: every screen that is not on this phone's bar
 *  ([bar], ui/shell/PhoneBar.kt; the default bar unless given), that this
 *  server's plugins allow, and — on a shared screen — that is not
 *  somebody's own. Satellites and People are not here: they are Settings
 *  sections. */
internal fun everythingTiles(
    caps: Capabilities,
    shared: Boolean,
    bar: List<Route> = PhoneBar.routes(null, caps, shared),
): List<Route> = EverythingRoutes.filter { it !in bar && it.visibleOn(caps, shared) }

/** A run of the grid's tiles: under a group's heading, or (null) under none. */
internal data class TileRun(val group: NavGroupInfo?, val routes: List<Route>)

/**
 * The grid's [tiles] under the drawer's group headings ([navTree]): each
 * group with two or more tiles left gets its heading; a lone tile (its
 * group's others on the bar) and the top-level ones (Chat, Settings, the
 * manual) join the heading-less run beside them.
 */
internal fun tileRuns(tiles: List<Route>): List<TileRun> {
    val out = mutableListOf<TileRun>()
    for (e in navTree(tiles)) {
        when (e) {
            is NavEntry.Group -> out += TileRun(e.group, e.routes)
            is NavEntry.Item -> {
                val last = out.lastOrNull()
                if (last != null && last.group == null) out[out.lastIndex] = last.copy(routes = last.routes + e.route)
                else out += TileRun(null, listOf(e.route))
            }
        }
    }
    return out
}

// ─── Stop all ─────────────────────────────────────────────────────────────

/**
 * "stop all" touches other people's rooms, so it always takes a second tap
 * within [HOME_STOP_ALL_ARM_MS]: the first arms it ("stop 3 rooms?"), the
 * second fires, and an armed button left alone disarms itself.
 */
internal data class StopAllArm(val armedAtMs: Long? = null) {
    fun isArmed(nowMs: Long): Boolean = armedAtMs != null && nowMs - armedAtMs < HOME_STOP_ALL_ARM_MS

    /** Returns the next state and whether this tap is the one that stops. */
    fun tap(nowMs: Long): Pair<StopAllArm, Boolean> =
        if (isArmed(nowMs)) StopAllArm() to true else StopAllArm(nowMs) to false
}
