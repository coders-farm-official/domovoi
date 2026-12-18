package com.domovoi.app.dropin

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.longOrNull
import java.time.Instant
import java.util.Locale

/*
 * Kids' room listen-in (1.6.0), the listening phone's side: a parent's or an
 * admin's phone hears a kids' room and can talk back, 30 minutes at a time.
 * The contract is docs/API_REFERENCE.md §3.13c (`WS /v1/kids-listen/{room}`,
 * `GET /api/kids-rooms/mine`, `GET /api/kids-rooms/log`); the server is
 * domovoi/kids_listen.py and domovoi/kids_room.py.
 *
 * Everything here is pure, so the rules are tested as written
 * (KidsListenTest): the frames, the words for every refusal, the session's
 * states, the time left and the renew, and the lock gate that every start
 * must pass. The socket, the audio and the service are KidsListenClient.kt.
 */

/** One frame from `/v1/kids-listen/{room}` (server → phone). */
sealed interface ListenFrame {
    /** A refusal before anything opened; the socket closes 1008 next. */
    data class Error(val code: String) : ListenFrame
    /** The call is open (as `/v1/dropin`). */
    data object DropinStart : ListenFrame
    data class Start(
        val roomId: String?,
        val roomName: String?,
        val chime: Boolean?,
        val expiresAt: String?,
        val limitSec: Long?,
    ) : ListenFrame
    /** One minute left: offer Renew prominently. */
    data class Expiring(val expiresAt: String?, val secondsLeft: Long?) : ListenFrame
    data class Renewed(val expiresAt: String?, val limitSec: Long?) : ListenFrame
    data class RenewRefused(val code: String) : ListenFrame
    data object TimeUp : ListenFrame
    /** The 30-second recheck found the listener may no longer listen here:
     *  [detail] is shown as written; a 1008 close with [code] follows. */
    data class Stopped(val code: String, val detail: String?) : ListenFrame
    data class End(val reason: String?) : ListenFrame
    data class Other(val type: String?) : ListenFrame
}

object KidsListenProtocol {
    /** The socket on the core's port (dropinSocketUrl with this name). */
    const val SOCKET = "kids-listen"

    const val RENEW = """{"type":"listen_renew"}"""
    const val END = """{"type":"listen_end"}"""

    /** The server's limit when it says none (`limit_sec`, 30 minutes). */
    const val DEFAULT_LIMIT_SEC = 1800L

    /** What the server may put in `detail`: plain words, at most this long. */
    private const val MAX_DETAIL = 400

    fun parse(text: String): ListenFrame {
        val o = runCatching { com.domovoi.app.net.DomovoiJson.parseToJsonElement(text) as? JsonObject }.getOrNull()
            ?: return ListenFrame.Other(null)
        fun s(k: String): String? = (o[k] as? JsonPrimitive)?.takeIf { it !is JsonNull && it.isString }?.content
        fun l(k: String): Long? = (o[k] as? JsonPrimitive)?.takeIf { it !is JsonNull }?.let { it.longOrNull ?: it.doubleOrNull?.toLong() }
        fun b(k: String): Boolean? = (o[k] as? JsonPrimitive)?.takeIf { it !is JsonNull }?.booleanOrNull
        return when (val type = s("type")) {
            "error" -> ListenFrame.Error(s("code") ?: "refused")
            "dropin_start" -> ListenFrame.DropinStart
            "listen_start" -> ListenFrame.Start(s("room_id"), s("room_name"), b("chime"), s("expires_at"), l("limit_sec"))
            "listen_expiring" -> ListenFrame.Expiring(s("expires_at"), l("seconds_left"))
            "listen_renewed" -> ListenFrame.Renewed(s("expires_at"), l("limit_sec"))
            "listen_renew_refused" -> ListenFrame.RenewRefused(s("code") ?: "unavailable")
            "listen_time_up" -> ListenFrame.TimeUp
            "listen_stopped" -> ListenFrame.Stopped(s("code") ?: "not_allowed", cleanDetail(s("detail")))
            "dropin_end" -> ListenFrame.End(s("reason"))
            else -> ListenFrame.Other(type)
        }
    }

    /** The server's words, shown as written: only control characters go,
     *  and a runaway string is cut. */
    internal fun cleanDetail(raw: String?): String? =
        raw?.filter { !it.isISOControl() }?.trim()?.take(MAX_DETAIL)?.takeIf { it.isNotEmpty() }

    /** A room from `GET /api/kids-rooms/mine`. */
    data class MineRoom(
        val roomId: String,
        val name: String,
        val chime: Boolean,
        /** False: [code] says why (`parent_device_unconfirmed`). */
        val allowed: Boolean,
        val code: String?,
    )

    data class Mine(val rooms: List<MineRoom>, val reason: String?, val limitSec: Long)

    /** `GET /api/kids-rooms/mine`. A room the server marks neither allowed
     *  nor waiting for an admin is not listed (the phone shows a Listen in
     *  entry only for the rooms it was given). */
    fun parseMine(o: JsonObject): Mine {
        val rooms = (o["rooms"] as? JsonArray).orEmpty().mapNotNull { e ->
            val r = e as? JsonObject ?: return@mapNotNull null
            fun s(k: String) = (r[k] as? JsonPrimitive)?.takeIf { it !is JsonNull }?.contentOrNull
            val id = s("room_id")?.takeIf { it.isNotBlank() } ?: return@mapNotNull null
            val allowed = (r["allowed"] as? JsonPrimitive)?.booleanOrNull == true
            val code = s("code")
            if (!allowed && code != "parent_device_unconfirmed") return@mapNotNull null
            MineRoom(
                roomId = id,
                name = s("name")?.takeIf { it.isNotBlank() } ?: id.replace('_', ' '),
                chime = (r["chime"] as? JsonPrimitive)?.booleanOrNull ?: true,
                allowed = allowed,
                code = code,
            )
        }
        val reason = (o["reason"] as? JsonPrimitive)?.takeIf { it !is JsonNull }?.contentOrNull
        val limit = (o["limit_sec"] as? JsonPrimitive)?.longOrNull?.takeIf { it > 0 } ?: DEFAULT_LIMIT_SEC
        return Mine(rooms, reason, limit)
    }
}

/** The app's words for a listen-in. The iPhone says the same. */
object KidsListenWords {
    const val TITLE = "Listen in"

    /** Each refusal code of §3.13c ([roomName]: the room, for
     *  `not_kids_room`, after which the list is read again and the room
     *  is gone from it). */
    fun refusal(code: String, roomName: String? = null): String = when (code) {
        "unauthorized" -> "The house didn't accept this phone. Pair it with the house again."
        "setup_required" -> "The house isn't set up yet. Finish its first-run setup on the dashboard."
        "not_home_network" -> "Listening in works only on your home Wi-Fi."
        "not_kids_room" -> "That room isn't a kids' room any more."
        "device_key_missing" -> "Register this phone with the house again."
        "shared_screen" -> "A shared screen can't listen in."
        "not_allowed" -> "Only this room's parents and admins can listen in."
        "parent_device_unconfirmed" -> ASK_AN_ADMIN
        "target_offline" -> "That room isn't connected."
        "target_no_aec" -> "That room's microphone can't take a call (it needs echo cancellation)."
        "target_busy" -> "That room is already in a call."
        "initiator_busy" -> "This phone is already in a call."
        "disabled" -> "Drop-in is turned off in the house's settings, and listening in uses it."
        "log_unavailable", "unavailable" -> "Try again in a moment."
        // A code this phone doesn't know yet (a newer house): a whole
        // sentence, never the code itself.
        else -> UNKNOWN_REFUSAL
    }

    /** What [refusal] says for a code this phone doesn't know. */
    const val UNKNOWN_REFUSAL = "The house couldn't start listening in."

    /** What [renewRefused] says for a code this phone doesn't know. */
    const val UNKNOWN_RENEW_REFUSAL = "The house didn't renew listening in."

    const val ASK_AN_ADMIN =
        "Ask an admin to allow this phone (Settings › Household › Rooms › the room › Settings › Kids' room)."

    /** `listen_stopped` without words of its own (a server always sends them). */
    fun stoppedFallback(code: String): String = when (code) {
        "not_allowed" -> "You're no longer allowed to listen in here, so listening stopped."
        "not_kids_room" -> "That room isn't a kids' room any more, so listening stopped."
        "parent_device_unconfirmed" -> "This phone isn't allowed to listen any more. $ASK_AN_ADMIN"
        "shared_screen" -> "This device is a shared screen now, so listening stopped."
        "device_key_missing" -> "This phone isn't registered with the house any more, so listening stopped."
        else -> "You can't listen in here any more, so listening stopped."
    }

    fun renewRefused(code: String): String =
        refusal(code).let { if (it == UNKNOWN_REFUSAL) UNKNOWN_RENEW_REFUSAL else "Not renewed. $it" }

    fun timeUp(limitSec: Long): String =
        "${minutes(limitSec)} are up, so listening stopped. Listen in again to hear the room."

    const val ENDED = "Listening ended."
    const val ROOM_ENDED = "The room ended the call, so listening ended."
    const val CONNECTION_LOST = "The connection to the house was lost, so listening stopped."
    const val CREDENTIAL_GONE = "The house no longer accepts this phone's sign-in, so listening ended."

    const val NEEDS_A_LOCK =
        "Set a screen lock on this phone to listen in. Listening asks for the phone's unlock (fingerprint, face, PIN or pattern) every time."
    const val UNLOCK_TITLE = "Listen in"
    const val UNLOCK_CANCELLED = "Listening didn't start: the phone's unlock wasn't confirmed."
    const val NEEDS_THE_MIC = "Listening in needs the microphone, for talking back."

    fun unlockSubtitle(roomName: String): String = "Confirm it's you to listen in to $roomName."

    const val LIST_INTRO =
        "Hear a kids' room from this phone, and talk back. Only its parents and admins can, on the home Wi-Fi."

    const val EXPIRING = "One minute left. Renew to keep listening for another 30 minutes."

    const val RENEW = "Renew"
    const val RENEWING = "Renewing…"
    const val TALK_BACK = "Talk back"
    const val MUTE_TALK_BACK = "Mute"

    const val LOG_TITLE = "Listen log"
    const val LOG_INTRO =
        "Every listen-in, every refused try from a registered phone, and every clearing. Only an admin can clear it, on the dashboard."

    fun listeningTo(roomName: String): String = "Listening to $roomName"

    /** The room's own words when this phone tries to drop in on a kids'
     *  room (the server's `kids_room`). */
    fun kidsRoomCall(roomName: String): String =
        "$roomName is a kids' room. Only its parents or an admin can listen in, from the Listen in screen."

    const val TALK_BACK_OFF = "The room can't hear you."
    const val TALK_BACK_ON = "The room can hear you."

    /** "29:59 left"; "0:00 left" once it is up. */
    fun timeLeft(ms: Long): String {
        val s = (ms.coerceAtLeast(0) + 999) / 1000
        return "%d:%02d left".format(Locale.ROOT, s / 60, s % 60)
    }

    fun minutes(sec: Long): String {
        val m = ((sec + 59) / 60).coerceAtLeast(1)
        return if (m == 1L) "1 minute" else "$m minutes"
    }

    /** What the room hears and sees, said before every start. */
    fun before(chime: Boolean, limitSec: Long): String =
        (if (chime) "The room hears a chime when you start. " else "The chime is off for this room. ") +
            "Listening lasts ${minutes(limitSec)}, then ends unless you renew it. Every adult in the house can see who listened."
}

/** Where a listen-in is. */
enum class ListenPhase { IDLE, CONNECTING, LIVE, ENDED }

/**
 * A listen-in as the phone shows it. Times are on the phone's monotonic
 * clock (elapsedRealtime), so a phone whose wall clock is off still shows
 * the right time left: the deadline comes from `limit_sec` / `seconds_left`,
 * and from `expires_at` only when the server sent neither.
 */
data class ListenState(
    val phase: ListenPhase = ListenPhase.IDLE,
    val roomId: String? = null,
    val roomName: String? = null,
    val chime: Boolean? = null,
    /** Monotonic ms when the time runs out; null before `listen_start`. */
    val deadlineMs: Long? = null,
    val limitSec: Long = KidsListenProtocol.DEFAULT_LIMIT_SEC,
    /** The server said one minute is left: Renew is offered prominently. */
    val expiring: Boolean = false,
    /** A renew was sent and not answered yet. */
    val renewing: Boolean = false,
    /** A line under the time (a renew refused). */
    val note: String? = null,
    /** The words the end that the server said is coming will carry (time
     *  up, a renew refused for good); [endFailed]: drawn as an error. */
    val endWords: String? = null,
    val endFailed: Boolean = false,
    /** Why it ended (ENDED), in words; null while it runs. */
    val message: String? = null,
    /** It ended badly (a refusal, a lost right): drawn as an error. */
    val failed: Boolean = false,
) {
    val active: Boolean get() = phase == ListenPhase.CONNECTING || phase == ListenPhase.LIVE

    fun msLeft(nowMs: Long): Long? = deadlineMs?.let { (it - nowMs).coerceAtLeast(0) }

    /** Renew is a button while live and no renew is waiting: one tap, never
     *  sent on a timer. */
    val canRenew: Boolean get() = phase == ListenPhase.LIVE && !renewing
}

/**
 * The listen-in's states, from what the server sends and what the person
 * does. Pure: no timers, no I/O. Nothing here ever renews: [renewSent] is
 * called only from the Renew button.
 */
object KidsListenMachine {
    fun connecting(roomId: String, roomName: String): ListenState =
        ListenState(phase = ListenPhase.CONNECTING, roomId = roomId, roomName = roomName)

    /** [nowMs]: monotonic; [wallMs]: the wall clock, for `expires_at` alone. */
    fun on(s: ListenState, f: ListenFrame, nowMs: Long, wallMs: Long): ListenState {
        if (s.phase == ListenPhase.ENDED || s.phase == ListenPhase.IDLE) return s
        return when (f) {
            is ListenFrame.Error -> ended(
                s,
                if (f.code == "not_kids_room") KidsListenWords.refusal(f.code, s.roomName) else KidsListenWords.refusal(f.code),
                failed = true,
            )
            ListenFrame.DropinStart -> s
            is ListenFrame.Start -> {
                val limit = f.limitSec?.takeIf { it > 0 } ?: s.limitSec
                s.copy(
                    phase = ListenPhase.LIVE,
                    roomName = f.roomName?.takeIf { it.isNotBlank() } ?: s.roomName,
                    chime = f.chime,
                    limitSec = limit,
                    deadlineMs = deadline(nowMs, wallMs, f.limitSec, f.expiresAt) ?: (nowMs + limit * 1000),
                    expiring = false,
                )
            }
            is ListenFrame.Expiring -> s.copy(
                expiring = true,
                deadlineMs = deadline(nowMs, wallMs, f.secondsLeft, f.expiresAt) ?: s.deadlineMs,
            )
            is ListenFrame.Renewed -> {
                val limit = f.limitSec?.takeIf { it > 0 } ?: s.limitSec
                s.copy(
                    limitSec = limit,
                    deadlineMs = deadline(nowMs, wallMs, f.limitSec, f.expiresAt) ?: (nowMs + limit * 1000),
                    expiring = false,
                    renewing = false,
                    note = null,
                )
            }
            is ListenFrame.RenewRefused -> {
                val words = KidsListenWords.renewRefused(f.code)
                // With these two the session ends next (§3.13c).
                if (f.code in ENDING_RENEW_CODES) s.copy(renewing = false, note = words, endWords = words, endFailed = true)
                else s.copy(renewing = false, note = words)
            }
            // The end follows (dropin_end); these are its words.
            ListenFrame.TimeUp -> s.copy(endWords = KidsListenWords.timeUp(s.limitSec), endFailed = false)
            is ListenFrame.Stopped -> ended(s, f.detail ?: KidsListenWords.stoppedFallback(f.code), failed = true)
            is ListenFrame.End -> when {
                s.endWords != null -> ended(s, s.endWords, failed = s.endFailed)
                f.reason == "time_limit" -> ended(s, KidsListenWords.timeUp(s.limitSec), failed = false)
                else -> ended(s, KidsListenWords.ENDED, failed = false)
            }
            is ListenFrame.Other -> s
        }
    }

    /** The socket closed ([code], [reason]). A `listen_stopped` before it
     *  already said why; a 1008 with a refusal code as its reason says it
     *  in words; a 1008 with the server's sentence is a credential gone. */
    fun closed(s: ListenState, code: Int, reason: String): ListenState {
        if (!s.active) return s
        val words = when {
            s.endWords != null -> s.endWords
            code == 1008 && reason in STOP_CODES && s.phase == ListenPhase.LIVE -> KidsListenWords.stoppedFallback(reason)
            code == 1008 && (reason in REFUSAL_CODES || reason in STOP_CODES) -> KidsListenWords.refusal(reason, s.roomName)
            code == 1008 -> KidsListenWords.CREDENTIAL_GONE
            s.phase == ListenPhase.LIVE -> KidsListenWords.ENDED
            else -> KidsListenWords.CONNECTION_LOST
        }
        val failed = if (s.endWords != null) s.endFailed else code == 1008 || s.phase != ListenPhase.LIVE
        return ended(s, words, failed)
    }

    fun failed(s: ListenState, message: String): ListenState =
        if (s.active) ended(s, message, failed = true) else s

    /** End pressed. */
    fun endPressed(s: ListenState): ListenState = if (s.active) ended(s, KidsListenWords.ENDED, failed = false) else s

    /** Renew pressed (the only way a renew is ever sent). */
    fun renewSent(s: ListenState): ListenState = if (s.canRenew) s.copy(renewing = true, note = null) else s

    private fun ended(s: ListenState, message: String, failed: Boolean) =
        s.copy(phase = ListenPhase.ENDED, message = message, failed = failed, renewing = false, expiring = false, endWords = null)

    /** Seconds from now when the server said them, else `expires_at` read
     *  against the wall clock; null when neither can be read. */
    internal fun deadline(nowMs: Long, wallMs: Long, seconds: Long?, expiresAt: String?): Long? {
        seconds?.takeIf { it >= 0 }?.let { return nowMs + it * 1000 }
        val at = expiresAt?.let { runCatching { Instant.parse(it).toEpochMilli() }.getOrNull() }
            ?: expiresAt?.let { runCatching { java.time.OffsetDateTime.parse(it).toInstant().toEpochMilli() }.getOrNull() }
            ?: return null
        return nowMs + (at - wallMs).coerceAtLeast(0)
    }

    /** The codes `listen_stopped` carries. */
    private val STOP_CODES = setOf("not_allowed", "not_kids_room", "parent_device_unconfirmed", "shared_screen", "device_key_missing")

    /** A renew refused with these ends the session next. */
    private val ENDING_RENEW_CODES = setOf("not_allowed", "parent_device_unconfirmed")

    private val REFUSAL_CODES = setOf(
        "unauthorized", "setup_required", "not_home_network", "target_offline", "target_no_aec", "target_busy",
        "initiator_busy", "disabled", "log_unavailable", "unavailable",
    )
}

/**
 * The phone's lock screen or biometrics before EVERY start (§3.13c: the
 * device key proves the phone, not the hand). A pass is for one room, is
 * used once, and is good for [ttlMs] only: a start without a fresh pass for
 * that very room is refused. Nothing starts a listen-in but a pass taken
 * here.
 */
class ListenStartGate(private val clock: () -> Long, private val ttlMs: Long = 60_000L) {
    private var pass: Pair<String, Long>? = null

    /** The phone's unlock just succeeded, for [roomId]. */
    @Synchronized
    fun unlocked(roomId: String) {
        pass = roomId to clock()
    }

    /** Takes the pass for [roomId]: true once, then false until the next
     *  unlock. A pass for another room, or a stale one, is dropped. */
    @Synchronized
    fun take(roomId: String): Boolean {
        val p = pass
        pass = null
        if (p == null || p.first != roomId) return false
        val age = clock() - p.second
        return age in 0..ttlMs
    }
}

/** One line of `GET /api/kids-rooms/log`, in words. */
object KidsListenLog {
    data class Entry(val id: Long, val line: String, val detail: String?, val live: Boolean)

    fun parse(o: JsonObject, zone: java.time.ZoneId, locale: Locale): Pair<List<Entry>, Boolean> {
        val entries = (o["entries"] as? JsonArray).orEmpty().mapNotNull { e -> (e as? JsonObject)?.let { entry(it, zone, locale) } }
        val canClear = (o["can_clear"] as? JsonPrimitive)?.booleanOrNull == true
        return entries to canClear
    }

    fun entry(r: JsonObject, zone: java.time.ZoneId, locale: Locale): Entry? {
        fun s(k: String) = (r[k] as? JsonPrimitive)?.takeIf { it !is JsonNull }?.contentOrNull?.takeIf { it.isNotBlank() }
        fun l(k: String) = (r[k] as? JsonPrimitive)?.takeIf { it !is JsonNull }?.longOrNull
        val id = l("id") ?: return null
        val who = s("person_name") ?: s("device_name")?.let { "a phone ($it)" } ?: "Someone"
        val room = s("room_name") ?: s("room_id")?.replace('_', ' ') ?: "a kids' room"
        val live = (r["live"] as? JsonPrimitive)?.booleanOrNull == true
        val asAdmin = (r["as_admin"] as? JsonPrimitive)?.booleanOrNull == true
        val start = s("started_at")?.let { time(it, zone, locale) }
        val end = s("ended_at")?.let { time(it, zone, locale) }
        return when (s("kind")) {
            "listen" -> {
                val renewals = l("renewals") ?: 0
                val detail = listOfNotNull(
                    when {
                        live -> "listening now" + (start?.let { " since $it" } ?: "")
                        start != null && end != null -> "$start to $end"
                        else -> start
                    },
                    if (asAdmin) "as an admin" else null,
                    when (renewals) { 0L -> null; 1L -> "renewed once"; else -> "renewed $renewals times" },
                    if (!live) endReason(s("end_reason")) else null,
                    if ((r["chime"] as? JsonPrimitive)?.booleanOrNull == false) "no chime" else null,
                ).joinToString(" · ")
                Entry(id, "$who listened to $room", detail.ifEmpty { null }, live)
            }
            "refused" -> Entry(
                id, "$who was refused for $room",
                listOfNotNull(start, s("end_reason")?.let { KidsListenWords.refusal(it, room) }).joinToString(" · ").ifEmpty { null },
                false,
            )
            "cleared" -> {
                val n = l("cleared_count") ?: 0
                Entry(id, "$who cleared ${if (n == 1L) "1 entry" else "$n entries"}", start, false)
            }
            else -> null
        }
    }

    /** Whether the kids' rooms card reads the log again when this phone's
     *  listen-in reaches [phase]: once it is live (its "listening now"
     *  line) and once it has ended (how it ended). */
    fun rereadsOn(phase: ListenPhase): Boolean = phase == ListenPhase.LIVE || phase == ListenPhase.ENDED

    /** How long after the end the log is read a second time: the house
     *  writes the end a moment after the phone hears it. */
    const val SETTLE_MS = 2_000L

    fun endReason(code: String?): String? = when (code) {
        null -> null
        "ended" -> "ended"
        "time_limit" -> "stopped after 30 minutes"
        "not_allowed" -> "stopped: no longer allowed"
        "not_kids_room" -> "stopped: no longer a kids' room"
        "room_ended" -> "the room ended it"
        "did_not_start" -> "didn't start"
        "failed" -> "failed"
        // An end this phone doesn't know yet: never the raw code (as the iPhone).
        else -> "ended"
    }

    /** "Dec 7, 9:12 PM", the phone's own way. */
    fun time(iso: String, zone: java.time.ZoneId, locale: Locale): String? = runCatching {
        val at = runCatching { Instant.parse(iso) }.getOrElse { java.time.OffsetDateTime.parse(iso).toInstant() }
        java.time.format.DateTimeFormatter.ofLocalizedDateTime(java.time.format.FormatStyle.MEDIUM, java.time.format.FormatStyle.SHORT)
            .withLocale(locale).withZone(zone).format(at)
    }.getOrNull()
}


/** When a running listen-in must end (R8-ANDROID-UI-B-2). Pure. */
object ListenInRules {
    /** A listen-in belongs to the house it started on. */
    fun mustEndOnServerChange(active: Boolean, startedOn: String, now: String): Boolean =
        active && startedOn.trim().trimEnd('/') != now.trim().trimEnd('/')

    /** A room phone is no parent's phone: no listening in. */
    fun mustEndInRoomMode(active: Boolean, roomMode: Boolean): Boolean = active && roomMode
}
