package com.domovoi.app.net

import com.domovoi.app.data.ServerCredentials
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull

/*
 * Claim approval, 1.5.1 (owner, 2026-12-02: a lapsed admin sign-in hid a
 * "Someone new" ask, which then ran out): the server's
 * `GET /api/claim-requests/waiting` and the dashboard's
 * web/static/claim_approval.jsx and components.jsx SidebarFooter, whose
 * words these are with "phone" for "browser".
 *
 *  * How many asks wait for an admin's yes, and when the newest came: a
 *    count and a time, never a name, code, person or device ([AdminWaiting]).
 *  * Not signed in as admin: a hint where the approval cards show
 *    ([adminWaitingHintShown]); "dismiss" hides it until `latest_at` changes.
 *  * An admin phone ([isAdminPhone]) gets ONE notification per `latest_at`
 *    ([planAdminNotice]), remembered per server across restarts, and
 *    withdrawn when nothing waits any more.
 *  * The asker reads its own ask every 3 s for 2 minutes, then every 30 s,
 *    then every 60 s after 30 minutes ([askPollDelayMs]).
 *  * Whose phone this is, with the admin state under it ([whoFooter]).
 *
 * Pure Kotlin but [ClaimWaitingEngine]'s Android ends (ClaimWaitingTest).
 */

/** The read (device tier: the household token is enough). */
const val CLAIM_WAITING_PATH = "/api/claim-requests/waiting"

/** How often the count is read again while some wait and the app is on
 *  screen: an ask can run out with no frame on the socket. */
const val CLAIM_WAITING_REREAD_MS = 60_000L

/** `{admin_waiting, latest_at}`. */
data class AdminWaiting(val count: Int, val latestAt: String?)

/** Read the answer, or null when it isn't one. */
fun adminWaiting(json: JsonElement?): AdminWaiting? {
    val o = json as? JsonObject ?: return null
    val n = (o["admin_waiting"] as? JsonPrimitive)?.takeIf { it !is JsonNull && !it.isString }?.intOrNull ?: return null
    val latest = (o["latest_at"] as? JsonPrimitive)?.takeIf { it !is JsonNull && it.isString }?.contentOrNull
        ?.takeIf { it.isNotBlank() }
    return AdminWaiting(n.coerceAtLeast(0), latest)
}

// ─── The hint (not signed in as admin) ───────────────────────────────────

/** The hint's line (the dashboard's). */
fun adminWaitingText(count: Int): String =
    if (count <= 1) ADMIN_WAITING_NOTICE else "$count asks are waiting for an admin to say yes."

/** The hint's second line. */
const val ADMIN_WAITING_DETAIL = "Sign in as admin to see who."

/** The notification's one line, and the hint's for one ask: neutral enough
 *  for a lock screen. */
const val ADMIN_WAITING_NOTICE = "Someone is waiting for an admin to say yes."

/**
 * Whether the hint shows: something waits for an admin, this phone has no
 * live admin session for the server (a sign-in kept for the day but not
 * opened counts as none: "sign in" goes on with the fingerprint), it isn't
 * a shared screen (which never holds admin), and "dismiss" wasn't said to
 * this `latest_at` ([dismissedAt]).
 */
fun adminWaitingHintShown(waiting: AdminWaiting?, liveAdmin: Boolean, shared: Boolean, dismissedAt: String?): Boolean =
    waiting != null && waiting.count > 0 && !liveAdmin && !shared && (dismissedAt == null || waiting.latestAt != dismissedAt)

// ─── The admin phone's notification ──────────────────────────────────────

/**
 * Whether this phone is an admin phone for a server: it signed in as admin
 * there and hasn't signed out ([signedInHere]: kept on the phone, so an
 * hour's sign-in that lapsed still counts; ended by "sign out", a change of
 * whose the phone is, room mode, a new identity pin and forgetting the
 * server), or it holds the day's grant for it ([grantHeld]). Never a shared
 * screen, never in room mode.
 */
fun isAdminPhone(signedInHere: Boolean, grantHeld: Boolean, shared: Boolean, roomMode: Boolean): Boolean =
    !shared && !roomMode && (signedInHere || grantHeld)

/** What the notification does after a read. */
enum class AdminNotice { Post, Withdraw, Keep }

/**
 * After a read: nothing waits (or this is no admin phone) → take it back;
 * a `latest_at` past the one last notified ([lastNotified], kept per
 * server across restarts) → post once; otherwise leave it as it is. An
 * older `latest_at` (the newest ask was answered or cancelled) never posts
 * again.
 */
fun planAdminNotice(waiting: AdminWaiting, lastNotified: String?, adminPhone: Boolean): AdminNotice = when {
    waiting.count <= 0 || !adminPhone -> AdminNotice.Withdraw
    waiting.latestAt == null -> AdminNotice.Keep
    movedPast(waiting.latestAt, lastNotified) -> AdminNotice.Post
    else -> AdminNotice.Keep
}

/** [latest] is past [last] (compared as instants; as text when either
 *  doesn't parse). */
internal fun movedPast(latest: String, last: String?): Boolean {
    if (last == null) return true
    val a = parseIsoMs(latest)
    val b = parseIsoMs(last)
    return if (a != null && b != null) a > b else latest != last
}

// ─── The asker's poll ────────────────────────────────────────────────────

/** How long to wait before reading this phone's own ask again, [waitedMs]
 *  after it was made: 3 s for 2 minutes, 30 s until 30 minutes, then 60 s
 *  (a "Someone new" ask can wait days). `claim_request_answered` still
 *  reads it at once. */
fun askPollDelayMs(waitedMs: Long): Long = when {
    waitedMs < 2 * 60_000L -> ClaimAsker.POLL_MS
    waitedMs < 30 * 60_000L -> 30_000L
    else -> 60_000L
}

// ─── Whose phone this is ─────────────────────────────────────────────────

/** This phone's admin state for the active server. */
enum class AdminHere {
    /** A live admin session. */
    Admin,

    /** Admin kept today, opened with the fingerprint or face when needed
     *  (the dashboard's "view only": held, but not live). */
    Kept,
    SignedOut,
}

/** The block under the brand: [title] (whose it is), [adminLine] under it,
 *  and its two actions. */
data class WhoFooter(
    val title: String,
    val adminLine: String?,
    /** "sign in" after "not signed in as admin ·". */
    val offerSignIn: Boolean,
    /** "who's using this?": Home's card again. */
    val offerWhoIsUsing: Boolean,
)

const val WHO_FOOTER_SHARED = "Shared screen"
const val WHO_FOOTER_ASK = "who’s using this?"

/**
 * The dashboard's SidebarFooter: a claimed phone says whose it is
 * ([ownerName], the register answer's `owner_person_name`, updated on
 * `device_owner_changed`) with "admin" / "admin (view only)" / "not signed
 * in as admin · sign in" under it; a shared screen says so with the same
 * line (no "sign in": a shared screen never holds admin); a phone that is
 * nobody's keeps today's words and offers "who's using this?" where Home's
 * card can show ([canAsk]: paired, not a room).
 */
fun whoFooter(ownerName: String?, shared: Boolean, admin: AdminHere, canAsk: Boolean): WhoFooter {
    val name = ownerName?.trim()?.takeIf { it.isNotEmpty() }
    if (shared || name != null) {
        val title = if (shared) WHO_FOOTER_SHARED else name!!
        return when (admin) {
            AdminHere.Admin -> WhoFooter(title, "admin", offerSignIn = false, offerWhoIsUsing = false)
            AdminHere.Kept -> WhoFooter(title, "admin (view only)", offerSignIn = false, offerWhoIsUsing = false)
            AdminHere.SignedOut -> WhoFooter(title, "not signed in as admin", offerSignIn = !shared, offerWhoIsUsing = false)
        }
    }
    val title = when (admin) {
        AdminHere.Admin -> "Admin"
        AdminHere.Kept -> "Admin (view only)"
        AdminHere.SignedOut -> "Not signed in"
    }
    return WhoFooter(title, null, offerSignIn = false, offerWhoIsUsing = canAsk)
}

/** [AdminSession.State] for [server] as [AdminHere]. */
fun adminHere(state: AdminSession.State, server: String): AdminHere {
    val here = ServerCredentials.normalize(server)
    return when (state) {
        is AdminSession.State.SignedIn -> if (ServerCredentials.normalize(state.server) == here) AdminHere.Admin else AdminHere.SignedOut
        is AdminSession.State.Kept -> if (ServerCredentials.normalize(state.server) == here) AdminHere.Kept else AdminHere.SignedOut
        AdminSession.State.SignedOut -> AdminHere.SignedOut
    }
}

// ─── The watcher ─────────────────────────────────────────────────────────

/** What the phone remembers per server (normalised address): the
 *  `latest_at` last notified, and the one the hint was dismissed at. */
interface ClaimWaitingBook {
    fun claimNotifiedAt(server: String): String?
    fun setClaimNotifiedAt(server: String, latestAt: String?)
    fun claimHintDismissedAt(server: String): String?
    fun setClaimHintDismissedAt(server: String, latestAt: String?)
}

/** Where the notification goes (alerts/ClaimWaitingNotifier.kt). */
interface ClaimNoticeSink {
    /** Notifications are on for the app and its channel. */
    fun canPost(): Boolean
    fun post(server: String)
    fun withdraw(server: String)
}

/** The count read for [server] (normalised). */
data class WaitingState(val server: String, val waiting: AdminWaiting)

/**
 * The count for the active server, read at start, on every `claim_request`
 * frame, on reconnect, on coming back to the app, about once a minute while
 * some wait, and on the background tick; and the admin phone's
 * notification from each read. Only the ACTIVE server is watched.
 */
class ClaimWaitingEngine(
    /** The read for [server]; throws when it can't be read. */
    private val read: suspend (server: String) -> AdminWaiting?,
    private val book: ClaimWaitingBook,
    private val sink: ClaimNoticeSink,
    /** [isAdminPhone] for [server], now. */
    private val adminPhone: (server: String) -> Boolean,
    private val serverUrl: () -> String,
) {
    private val _state = MutableStateFlow<WaitingState?>(null)
    val state: StateFlow<WaitingState?> = _state

    private val lock = Mutex()

    private fun active(): String? = ServerCredentials.normalize(serverUrl()).takeIf { it.isNotBlank() }

    /** The active server changed: the count shown was the old one's. */
    fun serverChanged() {
        _state.value = null
    }

    /** Read the count and act on it. True when it was read. Never throws
     *  (but cancellation). */
    suspend fun refresh(): Boolean {
        val server = active() ?: run { _state.value = null; return false }
        val w = try {
            read(server)
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            null
        } ?: return false
        lock.withLock {
            if (active() != server) return false
            _state.value = WaitingState(server, w)
            when (planAdminNotice(w, book.claimNotifiedAt(server), adminPhone(server))) {
                AdminNotice.Post -> if (sink.canPost()) {
                    // Remembered first: a crash in between loses a post
                    // rather than doubling one.
                    book.setClaimNotifiedAt(server, w.latestAt)
                    sink.post(server)
                }
                AdminNotice.Withdraw -> sink.withdraw(server)
                AdminNotice.Keep -> Unit
            }
        }
        return true
    }

    /** "dismiss" on the hint: hidden until `latest_at` changes. */
    fun dismissHint() {
        val s = _state.value ?: return
        book.setClaimHintDismissedAt(s.server, s.waiting.latestAt)
    }

    /** Some wait now (the minute's re-read runs while they do). */
    fun someWait(): Boolean = (_state.value?.waiting?.count ?: 0) > 0
}
