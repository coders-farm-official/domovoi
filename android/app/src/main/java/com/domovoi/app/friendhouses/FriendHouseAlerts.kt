package com.domovoi.app.friendhouses

import com.domovoi.app.alerts.SYNC_BUDGET_MS
import com.domovoi.app.ui.screens.home.plural
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.withTimeoutOrNull

// ---------------------------------------------------------------------------
// Friend Houses notifications on the phone, with Android at arm's length
// (the shape of alerts/IncidentEngine.kt): the decision, and the background
// sync's tick that feeds it. FriendHouses.kt wires it to the notification
// shade; the JVM tests to a fake sink and a MockWebServer.
//
// Each friend's `alert` level (set by an admin on the dashboard) already
// governs what the rooms do with a new message; the phone follows it
// (owner decision 2: least intrusive by default):
//
//   inbox (the default)  the in-app unread badge only, no notification
//   sender               "A message from <name>", with no text
//   read                 the name and the message, cut to about 200
//                        characters, control characters taken out
//
// An alert level this build doesn't know notifies nothing (never louder).
//
// No push, nothing hosted: the existing background sync's tick
// (alerts/TimerSync.kt TimerSyncReceiver, about every 15 minutes, on Wi-Fi
// or Ethernet only) asks `GET /api/friend-houses` for `unread`, and only
// when that changed, the inbox, then the new messages of the conversations
// whose friend asked for more than the inbox.
//
// Photos and files from friend houses (1.6.0) ride the same tick: while
// the status's `shares_unread` total is above zero, GET
// /api/friend-houses/shares/events at every tick (at zero, every share
// notification still shown is taken back, and nothing more is asked).
// The tick remembers each share by id AND kind, never by the count (Testing
// N-2: an offer accepted and arrived leaves the count alone, and a new
// offer can bring it back to a value seen before): an event whose id or
// kind this phone hasn't dealt with is notified, under the friend's alert
// level as messages are (N-1):
//
//   inbox (the default)  nothing
//   sender               the house and photos or files only: "An offer of
//                        photos from The Smiths", "Photos from The Smiths
//                        arrived"; no count, no person
//   read                 the event's `text` as the server wrote it
//
// A share's notification has the tag `share:<id>`, so its arrival replaces
// its offer, and one that left the events (answered, moving, seen, ended)
// is taken back. An event never carries a note, a file name or a photo.
// The tick never posts /shares/seen: an arrival is seen when someone opens
// the Shares list (FriendSharesTab), as on the web.
//
// Nothing here logs a name, a title or a message: only counts and the
// tick's outcome ([FhTick]).
// ---------------------------------------------------------------------------

/** Notification text is cut to about this many characters. */
const val FH_NOTE_TEXT_MAX = 200

/** A name in a notification's title, likewise. */
const val FH_NOTE_NAME_MAX = 60

/** One conversation's notification. [house] is its 64-hex house key (the
 *  notification's tag); [newestId] the newest message it covers. */
data class FhNote(
    val house: String,
    val title: String,
    /** Null for the `sender` level: the name only. */
    val text: String?,
    val count: Int,
    val newestId: Long,
    /** A share's notification (photos or files), not a conversation's:
     *  [house] is then `share:<id>` ([FhNotify.shareTag]). */
    val share: Boolean = false,
)

object FhNotify {
    /**
     * What a notification never carries: control characters (C0, DEL, C1),
     * every format character (Unicode Cf: the bidi marks, embeddings,
     * overrides and isolates, zero-width spaces and joiners U+200B-200D,
     * U+2060-2064, the BOM U+FEFF, the tag characters U+E0001-E007F, the
     * soft hyphen), and the line and paragraph separators U+2028/2029.
     * The server strips the bidi and control ones already.
     */
    internal fun isUnsafe(c: Int): Boolean {
        val type = Character.getType(c)
        return type == Character.CONTROL.toInt() || type == Character.FORMAT.toInt() ||
            type == Character.LINE_SEPARATOR.toInt() || type == Character.PARAGRAPH_SEPARATOR.toInt() ||
            c < 0x20 || c in 0x7F..0x9F || c in 0x200B..0x200F || c in 0x202A..0x202E ||
            c in 0x2060..0x206F || c == 0xFEFF || c in 0xE0000..0xE007F || c == 0x061C
    }

    /** Message text for a notification: control and format characters out,
     *  line breaks kept (a tab or a carriage return becomes a space). */
    fun cleanText(raw: String): String {
        val out = StringBuilder(raw.length)
        var i = 0
        while (i < raw.length) {
            val c = raw.codePointAt(i)
            when {
                c == '\n'.code -> out.append('\n')
                c == '\t'.code || c == '\r'.code -> out.append(' ')
                isUnsafe(c) -> Unit
                else -> out.appendCodePoint(c)
            }
            i += Character.charCount(c)
        }
        return out.toString().trim()
    }

    /** A name for a title: one line, control characters out, cut short. */
    fun cleanName(raw: String?): String {
        val one = cleanText(raw.orEmpty()).replace('\n', ' ').replace(Regex(" {2,}"), " ").trim()
        return cut(one, FH_NOTE_NAME_MAX).ifEmpty { "a friend house" }
    }

    /** [text] cut to [max] characters (never through a surrogate pair),
     *  with an ellipsis when it was longer. */
    fun cut(text: String, max: Int = FH_NOTE_TEXT_MAX): String {
        if (text.codePointCount(0, text.length) <= max) return text
        val end = text.offsetByCodePoints(0, max)
        return text.substring(0, end).trimEnd() + "…"
    }

    /**
     * The notification for [count] new messages from [name], the newest
     * [body], under the friend's [alert] level; null for none (`inbox`, or
     * a level this build doesn't know).
     */
    fun noteFor(alert: String?, house: String, name: String?, body: String?, count: Int, newestId: Long): FhNote? {
        if (count <= 0) return null
        val who = cleanName(name)
        return when (alert) {
            "sender" -> FhNote(house, "A message from $who", null, count, newestId)
            "read" -> FhNote(house, who, cut(cleanText(body.orEmpty())).ifEmpty { null }, count, newestId)
            else -> null
        }
    }

    /** The title of every share notification. */
    const val SHARE_TITLE = "Friend houses"

    /** The tag part of a share's notification, in place of a house key. */
    fun shareTag(id: String): String = "share:$id"

    /**
     * A share event's notification under the friend's [alert] level, as a
     * message's ([noteFor]): null for `inbox`, a level this build doesn't
     * know, a kind it can't say, or no words. `read` says the event's
     * `text` (cleaned and cut); `sender` only the house and whether photos
     * or files ([shareSenderText]).
     */
    fun noteForShare(e: FhShareEvent, alert: String?): FhNote? {
        if (e.kind !in FH_SHARE_EVENT_KINDS || !FhSharePaths.isShareId(e.id)) return null
        val text = when (alert) {
            "read" -> cut(cleanText(e.text).replace('\n', ' '))
            "sender" -> shareSenderText(e)
            else -> return null
        }.ifEmpty { return null }
        return FhNote(shareTag(e.id), SHARE_TITLE, text, count = 1, newestId = 0, share = true)
    }

    /** The `sender` level's words: "An offer of photos from The Smiths",
     *  "Files from The Smiths arrived". */
    fun shareSenderText(e: FhShareEvent): String {
        val things = if (e.purpose == "files") "files" else "photos"
        val who = cleanName(e.friendName)
        return if (e.kind == "share_offer") "An offer of $things from $who"
        else "${things.replaceFirstChar { it.uppercase() }} from $who arrived"
    }
}

/** Where the notifications go. The Android one is [FriendHouseNotifier]. */
interface FhSink {
    /** Notifications are on for this app and the friend houses' channel. */
    fun canPost(): Boolean

    fun post(serverKey: String, note: FhNote)

    /** Take back [house]'s notification: its messages were read. */
    fun withdraw(serverKey: String, house: String)
}

/** What the tick remembers per server between runs: the unread total it
 *  last saw, and each conversation's newest message id it has dealt with;
 *  and for shares, the `shares_unread` total it last saw (null: none yet,
 *  a server before shares) and the share events it has dealt with, id to
 *  kind (`share_offer`, `share_arrived`; "" for an id an older build
 *  stored without its kind, which matches either). */
data class FhSeen(
    val unread: Int = 0,
    val lastIds: Map<String, Long> = emptyMap(),
    val sharesTotal: Int? = null,
    val shareKinds: Map<String, String> = emptyMap(),
) {
    /** This event was dealt with already (notified, or quiet by its level). */
    fun handled(e: FhShareEvent): Boolean = shareKinds[e.id].let { it == e.kind || it == "" }
}

interface FhSeenStore {
    suspend fun read(serverKey: String): FhSeen?
    suspend fun write(serverKey: String, seen: FhSeen)
}

/** What one background tick did (logged; pinned by the tests). */
enum class FhTick {
    /** Posted at least one notification. */
    NOTIFIED,

    /** Asked, and nothing new needed a notification. */
    QUIET,

    /** The first look at this server: what was there is the baseline. */
    BASELINE,

    /** Friend Houses is off or not offered here: nothing more asked. */
    HIDDEN,

    /** No answer. */
    UNREACHABLE,

    /** The phone is a room: no household request, no notification. */
    ROOM_MODE,

    NOTIFICATIONS_OFF,
    OFF_LAN,
    NO_SERVER,
    TIMED_OUT,
}

class FriendHouseAlerts(
    private val api: FriendHousesApi,
    private val store: FhSeenStore,
    private val sink: FhSink,
    private val serverUrl: () -> String,
    private val serverKey: (String) -> String,
    /** Every status answer, so the in-app gate and badge learn it too. */
    private val onStatus: (server: String, FhAvailability) -> Unit = { _, _ -> },
    /** The phone is a room (roommode/): nothing asked, nothing posted. */
    private val roomMode: () -> Boolean = { false },
    private val budgetMs: Long = SYNC_BUDGET_MS,
    /** Never handed a name, a title or a message. */
    private val log: (String) -> Unit = {},
    /** The share events' read (1.6.0); null: no share notifications. */
    private val shareApi: FriendSharesApi? = null,
) {
    /** The background sync's tick. Never throws. */
    suspend fun backgroundTick(onLan: Boolean): FhTick {
        val result = try {
            val server = serverUrl()
            when {
                roomMode() -> FhTick.ROOM_MODE
                server.isBlank() -> FhTick.NO_SERVER
                !sink.canPost() -> FhTick.NOTIFICATIONS_OFF
                !onLan -> FhTick.OFF_LAN
                else -> withTimeoutOrNull(budgetMs) { check(server) } ?: FhTick.TIMED_OUT
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            // The class only: a message could quote what the server sent.
            log("friend houses tick failed: ${e.javaClass.simpleName}")
            FhTick.UNREACHABLE
        }
        log("friend houses tick: ${result.toString().lowercase()}")
        return result
    }

    private suspend fun check(server: String): FhTick {
        val availability = api.status()
        onStatus(server, availability)
        val status = when (availability) {
            is FhAvailability.Shown -> availability.status
            FhAvailability.Hidden -> return FhTick.HIDDEN
            FhAvailability.Unknown -> return FhTick.UNREACHABLE
        }
        val key = serverKey(server)
        val seen = store.read(key)
        val unread = status.unread.coerceAtLeast(0)
        val shares = if (shareApi != null) fhSharesUnread(status) else null

        if (seen == null) {
            // First look: what is already there was there before this phone
            // was asked; the badge shows it, a notification would be old news.
            val ids = if (unread > 0) api.inbox().newestFirst().associate { it.house to it.lastId } else emptyMap()
            store.write(key, FhSeen(unread, ids, shares?.total, shareBaseline(shares)))
            return FhTick.BASELINE
        }
        // The friends' alert levels, asked at most once a tick, and only
        // when something new needs them.
        var levels: Map<String, String>? = null
        val alerts: suspend () -> Map<String, String> = {
            levels ?: api.friends().associate { it.id to it.alert }.also { levels = it }
        }
        val (afterMessages, messagesPosted) = messages(key, seen, unread, alerts)
        val (next, sharesPosted) = shares(key, afterMessages, shares, alerts)
        if (next != seen) store.write(key, next)
        val posted = messagesPosted + sharesPosted
        return if (posted > 0) FhTick.NOTIFIED else FhTick.QUIET
    }

    /** The share events already there at a first look: never notified. */
    private suspend fun shareBaseline(shares: FhSharesUnread?): Map<String, String> =
        if (shareApi != null && shares != null && shares.total > 0) kinds(shareApi.events().events) else emptyMap()

    private fun kinds(events: List<FhShareEvent>): Map<String, String> =
        events.filter { FhSharePaths.isShareId(it.id) }.associate { it.id to it.kind }

    /** The messages' part: what to remember next, and how many were posted. */
    private suspend fun messages(
        key: String,
        seen: FhSeen,
        unread: Int,
        levels: suspend () -> Map<String, String>,
    ): Pair<FhSeen, Int> {
        if (unread == seen.unread) return seen to 0
        if (unread == 0) {
            // Everything was read (here or elsewhere): take back what is shown.
            seen.lastIds.keys.forEach { sink.withdraw(key, it) }
            return seen.copy(unread = 0) to 0
        }

        val inbox = api.inbox().newestFirst()
        val fresh = inbox.filter { it.unread > 0 && it.lastId > (seen.lastIds[it.house] ?: 0L) && it.friendId != null }
        val alerts: Map<String, String> =
            if (fresh.isEmpty()) emptyMap() else levels()
        var posted = 0
        for (c in inbox) {
            if (c.unread == 0) sink.withdraw(key, c.house)
        }
        for (c in fresh) {
            val alert = alerts[c.friendId]
            if (alert != "sender" && alert != "read") continue
            val since = seen.lastIds[c.house] ?: 0L
            val news = api.conversation(c.house, limit = FhPaths.PAGE)
                .filter { it.incoming && it.state == "unread" && it.id > since }
            val newest = news.maxByOrNull { it.id } ?: continue
            val note = FhNotify.noteFor(alert, c.house, c.name, newest.body, news.size, newest.id) ?: continue
            sink.post(key, note)
            posted++
        }
        log("friend houses: ${plural(fresh.size, "conversation")} with new messages, $posted notified")
        return seen.copy(unread = unread, lastIds = seen.lastIds + inbox.associate { it.house to it.lastId }) to posted
    }

    /**
     * The shares' part: the events, whenever any share wants someone here
     * or this phone still shows one; a notification for each event whose
     * id and kind it hasn't dealt with (an arrival replaces its offer:
     * same tag), and the notifications of those that left (answered,
     * moving, seen, ended) taken back. A server before shares ([shares]
     * null) changes nothing; the first total this phone sees is a
     * baseline, like the first look.
     */
    private suspend fun shares(
        key: String,
        seen: FhSeen,
        shares: FhSharesUnread?,
        levels: suspend () -> Map<String, String>,
    ): Pair<FhSeen, Int> {
        val read = shareApi
        if (shares == null || read == null) return seen to 0
        if (seen.sharesTotal == null) return seen.copy(sharesTotal = shares.total, shareKinds = shareBaseline(shares)) to 0
        if (shares.total == 0) {
            // Nothing waits: take back whatever this phone still shows.
            seen.shareKinds.keys.forEach { sink.withdraw(key, FhNotify.shareTag(it)) }
            return seen.copy(sharesTotal = 0, shareKinds = emptyMap()) to 0
        }
        val events = read.events().events.filter { FhSharePaths.isShareId(it.id) }
        val now = kinds(events)
        (seen.shareKinds.keys - now.keys).forEach { sink.withdraw(key, FhNotify.shareTag(it)) }
        val fresh = events.filter { !seen.handled(it) }
        val alerts = if (fresh.isEmpty()) emptyMap() else levels()
        var posted = 0
        for (e in fresh) {
            val note = FhNotify.noteForShare(e, alerts[e.friendId])
            if (note == null) {
                // Quiet at this level (or a kind this build can't say): an
                // older notification for the same share must not stay.
                if (e.id in seen.shareKinds) sink.withdraw(key, FhNotify.shareTag(e.id))
                continue
            }
            sink.post(key, note)
            posted++
        }
        log("friend houses: ${plural(events.size, "share")} waiting or arrived, $posted notified")
        return seen.copy(sharesTotal = shares.total, shareKinds = now) to posted
    }
}
