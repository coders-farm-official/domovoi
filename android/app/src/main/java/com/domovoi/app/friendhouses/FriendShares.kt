package com.domovoi.app.friendhouses

import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.ApiException
import com.domovoi.app.net.DomovoiJson
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

// ---------------------------------------------------------------------------
// Photos and files between friend houses on the phone (1.6.0, P2 and P3):
// the dashboard's web/backend/api/friend_shares.py routes, as the web's
// friend_shares.jsx uses them.
//
// The core decides who is asking from the device key (net/DeviceKey.kt
// carries it on /api/friend-houses/shares): a linked adult on their own
// phone may answer an offer, a child or a shared screen may not. The phone
// never decides that itself: every control follows a flag the server sent
// (can_answer, can_cancel, can_approve, can_allow_sender, can_share), and
// every sentence (`text`, `data_cap_line`, `sender_question`, `saved_to`,
// `checks`, `free_after`) is shown as written: the phone maps no codes.
//
// Names, notes and file names come from ANOTHER house: shown only as plain
// text (FhPlain), never logged.
// ---------------------------------------------------------------------------

/** One share, in or out (`GET /api/friend-houses/shares` `shares`). */
@Serializable
data class FhShare(
    val id: String = "",
    /** in | out. */
    val direction: String = "in",
    /** photos | files. */
    val purpose: String = "photos",
    @SerialName("friend_id") val friendId: String? = null,
    @SerialName("friend_name") val friendName: String? = null,
    /** It follows (or offers) an album rather than a few photos. */
    val album: Boolean = false,
    @SerialName("album_name") val albumName: String? = null,
    @SerialName("album_id") val albumId: Long? = null,
    @SerialName("sender_name") val senderName: String? = null,
    /** offered, waiting, checking, accepted, moving, paused, done,
     *  declined, cancelled, expired, failed. */
    val state: String = "",
    @SerialName("item_count") val itemCount: Int = 0,
    @SerialName("items_done") val itemsDone: Int = 0,
    @SerialName("total_bytes") val totalBytes: Long = 0,
    @SerialName("bytes_done") val bytesDone: Long = 0,
    /** The sender's note (another house's words). */
    val note: String? = null,
    /** Still moving or waiting to (the server's LIVE states). */
    val live: Boolean = false,
    /** Arrived and nobody here has looked at it yet. */
    val new: Boolean = false,
    /** The plain sentence to show. */
    val text: String = "",
    @SerialName("data_cap_line") val dataCapLine: String? = null,
    @SerialName("can_cancel") val canCancel: Boolean = false,
    @SerialName("can_answer") val canAnswer: Boolean = false,
    @SerialName("can_approve") val canApprove: Boolean = false,
    /** This caller may answer the "allow this sender" question (an admin). */
    @SerialName("can_allow_sender") val canAllowSender: Boolean = false,
    @SerialName("needs_sender_ok") val needsSenderOk: Boolean = false,
    @SerialName("sender_question") val senderQuestion: String? = null,
    @SerialName("default_album_name") val defaultAlbumName: String? = null,
    /** A files offer: "Saved to: Documents → From <friend>". */
    @SerialName("saved_to") val savedTo: String? = null,
    /** A files offer: who is responsible for what is in them. */
    val checks: String? = null,
)

@Serializable
data class FhShares(
    val shares: List<FhShare> = emptyList(),
    @SerialName("next_cursor") val nextCursor: String? = null,
    @SerialName("can_accept") val canAccept: Boolean = false,
    val admin: Boolean = false,
)

/** One item of a share (`GET /api/friend-houses/shares/{id}` `items`). */
@Serializable
data class FhShareItem(
    val index: Int = 0,
    val name: String = "",
    val type: String = "",
    val size: Long = 0,
    val state: String = "",
    @SerialName("flag_text") val flagText: String? = null,
)

/** One share with its items: what a files offer's card shows. */
@Serializable
data class FhShareDetail(
    val items: List<FhShareItem> = emptyList(),
    /** A files share: the lines to show, once each. */
    val flags: List<String> = emptyList(),
    @SerialName("saved_to") val savedTo: String? = null,
    @SerialName("free_after") val freeAfter: String? = null,
    val checks: String? = null,
)

/** A friend house photos could go to now (`/shares/available` `friends`). */
@Serializable
data class FhShareFriend(
    val id: String = "",
    val name: String = "",
    val ready: Boolean = false,
    val why: String? = null,
    @SerialName("connect_note") val connectNote: String? = null,
)

/** `GET /api/friend-houses/shares/available`: whether THIS phone, as the
 *  person it is, may share at all (the controls are hidden otherwise). */
@Serializable
data class FhShareAvailable(
    @SerialName("can_share") val canShare: Boolean = false,
    val friends: List<FhShareFriend> = emptyList(),
    @SerialName("can_accept") val canAccept: Boolean = false,
    val admin: Boolean = false,
)

/** One event for the alerts: an offer waiting here, or a share that
 *  arrived and nobody looked at. Never a note, a file name or a photo. */
@Serializable
data class FhShareEvent(
    /** share_offer | share_arrived. */
    val kind: String = "",
    val id: String = "",
    @SerialName("friend_id") val friendId: String? = null,
    @SerialName("friend_name") val friendName: String? = null,
    @SerialName("sender_name") val senderName: String? = null,
    val count: Int = 0,
    val album: Boolean = false,
    val at: String? = null,
    val text: String = "",
)

/** How many shares want someone here: offers to answer, arrivals unseen. */
@Serializable
data class FhSharesUnread(val offers: Int = 0, val arrived: Int = 0, val total: Int = 0)

@Serializable
data class FhShareEvents(
    val events: List<FhShareEvent> = emptyList(),
    val unread: FhSharesUnread = FhSharesUnread(),
)

/** The event kinds this build can say; any other is skipped (never louder). */
val FH_SHARE_EVENT_KINDS = setOf("share_offer", "share_arrived")

/** [status]'s `shares_unread`, or null: a server before shares (1.6.0), or
 *  a value this build can't read. Never fails the status read. */
fun fhSharesUnread(status: FhStatus): FhSharesUnread? {
    val o = status.sharesUnread as? JsonObject ?: return null
    fun n(k: String) = (o[k] as? JsonPrimitive)?.takeIf { !it.isString }?.content?.toIntOrNull()?.coerceAtLeast(0)
    val total = n("total") ?: return null
    return FhSharesUnread(offers = n("offers") ?: 0, arrived = n("arrived") ?: 0, total = total)
}

/** The Friend Houses notice (`status.notice`): e.g. a friend file closed
 *  after failed tries, or "The Smiths removed you as a friend." */
data class FhNotice(val kind: String, val text: String, val at: String?)

/** [status]'s notice, or null: none, or no words to show. */
fun fhNotice(status: FhStatus): FhNotice? {
    val o = status.notice as? JsonObject ?: return null
    fun str(k: String) = (o[k] as? JsonPrimitive)?.takeIf { it.isString }?.content
    val text = str("text")?.takeIf { it.isNotBlank() } ?: return null
    return FhNotice(kind = str("kind").orEmpty(), text = text, at = str("at"))
}

/** The notice that says a friend house removed this one: the friend is
 *  gone from the list, so the screen reads it again. */
const val FH_NOTICE_UNFRIENDED = "unfriended"

/** A key that changes with each "unfriended" notice (null for any other):
 *  the screens read the friends again when it does. */
fun fhUnfriendedKey(notice: FhNotice?): String? =
    notice?.takeIf { it.kind == FH_NOTICE_UNFRIENDED }?.let { "${it.at.orEmpty()}|${it.text}" }

/** The routes. Only a 32-hex share id and numbers ever go into a URL. */
object FhSharePaths {
    const val SHARES = "/api/friend-houses/shares"
    const val AVAILABLE = "$SHARES/available"
    const val EVENTS = "$SHARES/events"
    const val SEEN = "$SHARES/seen"

    const val PHOTO_PREVIEW = "/api/photos/share-preview"
    const val PHOTO_SEND = "/api/photos/send-to-friend"
    const val FILE_OWN_COPY = "/api/files/make-own-copy"

    /** At most this many photos in one send (the server's limit). */
    const val SEND_MAX = 500

    private val ID = Regex("[0-9a-f]{32}")
    private val CURSOR = Regex("[0-9A-Za-z:+._-]{1,120}")

    fun isShareId(value: String?): Boolean = value != null && ID.matches(value)

    private fun id(value: String): String {
        require(isShareId(value)) { "not a share id" }
        return value
    }

    /** The list, newest first; the page after [cursor] when given. */
    fun list(cursor: String? = null): String =
        cursor?.takeIf { CURSOR.matches(it) }?.let { "$SHARES?cursor=${java.net.URLEncoder.encode(it, "UTF-8")}" } ?: SHARES

    fun one(id: String): String = "$SHARES/${id(id)}"

    /** accept, decline, later, cancel, retry, approve. */
    fun action(id: String, verb: String): String {
        require(verb in VERBS) { "not a share action" }
        return "${one(id)}/$verb"
    }

    val VERBS = setOf("accept", "decline", "later", "cancel", "retry", "approve")

    fun photoOwnCopy(itemId: Long): String = "/api/photos/items/$itemId/make-own-copy"
}

/** What the phone sends to accept: an album name (an album offer only),
 *  and the admin's "allow this sender" when the server asked it. */
fun fhAcceptBody(s: FhShare, albumName: String?, allowSender: Boolean): JsonObject = buildJsonObject {
    if (s.album) albumName?.trim()?.takeIf { it.isNotEmpty() }?.let { put("album_name", it.take(80)) }
    if (s.needsSenderOk && s.canAllowSender && allowSender) put("allow_sender", true)
}

/** The household's share routes, over the app's one client. */
class FriendSharesApi(private val api: ApiClient) {
    suspend fun list(cursor: String? = null): FhShares =
        DomovoiJson.decodeFromJsonElement(FhShares.serializer(), api.get(FhSharePaths.list(cursor)))

    suspend fun one(id: String): FhShareDetail =
        DomovoiJson.decodeFromJsonElement(FhShareDetail.serializer(), api.get(FhSharePaths.one(id)))

    /**
     * Whether this phone may share, or null where the server has no such
     * read for it (a server before shares: 404; a guest: 401; 403; 501).
     * Null hides every "Send to a friend". Never raises the pairing screen.
     */
    suspend fun available(): FhShareAvailable? = try {
        DomovoiJson.decodeFromString(FhShareAvailable.serializer(), api.raw("GET", FhSharePaths.AVAILABLE, trackPairing = false))
    } catch (e: ApiException) {
        if (e.status in FhGate.HIDING_CODES) null else throw e
    }

    /** The alerts' read: offers waiting and arrivals unseen. Never raises
     *  the pairing screen (the background tick asks it). */
    suspend fun events(): FhShareEvents =
        DomovoiJson.decodeFromString(FhShareEvents.serializer(), api.raw("GET", FhSharePaths.EVENTS, trackPairing = false))

    /** These arrivals were seen here: they leave the count and the events. */
    suspend fun seen(ids: List<String>) {
        val ok = ids.filter { FhSharePaths.isShareId(it) }
        if (ok.isEmpty()) return
        api.post(FhSharePaths.SEEN, buildJsonObject { put("ids", buildJsonArray { ok.forEach { add(JsonPrimitive(it)) } }) })
    }

    suspend fun accept(s: FhShare, albumName: String?, allowSender: Boolean) {
        api.post(FhSharePaths.action(s.id, "accept"), fhAcceptBody(s, albumName, allowSender))
    }

    suspend fun decline(id: String) { api.post(FhSharePaths.action(id, "decline")) }

    /** "Later": the offer stays waiting (the server checks it still is). */
    suspend fun later(id: String) { api.post(FhSharePaths.action(id, "later")) }

    suspend fun cancel(id: String) { api.post(FhSharePaths.action(id, "cancel")) }

    suspend fun approve(id: String) { api.post(FhSharePaths.action(id, "approve")) }

    /** The send sheet's facts for [itemIds] to [friendId] (null: none picked yet). */
    suspend fun photoPreview(itemIds: List<Long>, friendId: String?, resize: Boolean): FhPhotoPreview =
        DomovoiJson.decodeFromJsonElement(
            FhPhotoPreview.serializer(),
            api.post(FhSharePaths.PHOTO_PREVIEW, buildJsonObject {
                put("item_ids", ids(itemIds))
                put("resize", resize)
                friendId?.let { put("friend_id", it) }
            }),
        )

    suspend fun sendPhotos(itemIds: List<Long>, friendId: String, resize: Boolean, acceptNotice: Boolean): FhPhotoSent =
        DomovoiJson.decodeFromJsonElement(
            FhPhotoSent.serializer(),
            api.post(FhSharePaths.PHOTO_SEND, buildJsonObject {
                put("friend_id", friendId)
                put("item_ids", ids(itemIds))
                put("resize", resize)
                put("accept_notice", acceptNotice)
            }, callTimeoutMs = 60_000),
        )

    /** "Make my own copy" of a received photo. */
    suspend fun ownPhotoCopy(itemId: Long) {
        api.post(FhSharePaths.photoOwnCopy(itemId), buildJsonObject { }, callTimeoutMs = 60_000)
    }

    /** "Make my own copy" of a received file: beside it, in the same folder. */
    suspend fun ownFileCopy(libraryId: String, rel: String, deviceId: String) {
        api.post(FhSharePaths.FILE_OWN_COPY, buildJsonObject {
            put("library_id", libraryId)
            put("path", rel)
            put("to_path", rel.substringBeforeLast('/', ""))
            put("device_id", deviceId)
        }, callTimeoutMs = 120_000)
    }

    private fun ids(itemIds: List<Long>): JsonArray =
        buildJsonArray { itemIds.take(FhSharePaths.SEND_MAX).forEach { add(JsonPrimitive(it)) } }
}

/** `POST /api/photos/share-preview`: all of it said by the server. */
@Serializable
data class FhPhotoPreview(
    val count: Int = 0,
    @SerialName("estimate_bytes") val estimateBytes: FhEstimate? = null,
    @SerialName("what_leaves") val whatLeaves: String? = null,
    @SerialName("left_out") val leftOut: List<String> = emptyList(),
    @SerialName("children_line") val childrenLine: String? = null,
    val repass: String? = null,
    /** The responsibility notice to tick, the first time; else null. */
    val notice: String? = null,
    val responsible: String? = null,
)

@Serializable
data class FhEstimate(val smaller: Long = 0, val full: Long = 0)

@Serializable
data class FhPhotoSent(
    val count: Int = 0,
    val checking: Int = 0,
    @SerialName("left_out") val leftOut: List<String> = emptyList(),
)

// ---------------------------------------------------------------------------
// The words and decisions, apart from Compose so the JVM tests pin them.
// The words are the web's (friend_shares.jsx).
// ---------------------------------------------------------------------------

object FhShareWords {
    const val TAB_EXPLAIN = "Photos and files between this house and friend houses, over fast transfer."
    const val WAITING = "waiting for an answer"
    const val IN_AND_OUT = "in and out"
    const val NONE = "nothing shared yet"
    const val ACCEPT = "Accept"
    const val DECLINE = "Decline"
    const val LATER = "Later"
    const val LATER_SAID = "It waits here until someone answers."
    const val CANCEL = "Cancel"
    const val APPROVE = "The photos are fine to send"
    const val ALBUM_NAME = "Album name here"
    const val ADMIN_ANSWERS = "An admin answers this the first time."
    const val MORE = "Show older"
    const val DECLINE_TITLE = "Decline this share?"
    const val DECLINE_BODY = "Nothing is kept, and they are told you said no."
    const val CANCEL_TITLE = "Cancel this share?"
    const val CANCEL_BODY = "Nothing more moves. What already arrived stays."
    const val KEEP = "keep it"

    const val RECEIVED = "received"
    const val OWN_COPY = "Make my own copy"
    const val PHOTO_OWN_COPY = "Make my own copy. It’s saved in your Pictures and becomes yours, so you can share it like your own photos."
    const val PHOTO_OWN_COPY_DONE = "Your own copy is in your Pictures."
    const val FILE_OWN_COPY = "Make my own copy. It becomes yours, so you can send it like your own files."
    const val FILE_OWN_COPY_DONE = "Your own copy is beside it."
    const val FILE_RECEIVED_TIP = "It came from a friend house. Domovoi doesn’t open it or read it."
    /** A received file the house flags as a program, before it opens. */
    const val OPEN_ANYWAY_TITLE = "Open it anyway?"
    const val OPEN_ANYWAY = "Open anyway"
    fun openAnywayBody(name: String, friend: String?): String =
        "“$name” came from ${friend?.takeIf { it.isNotBlank() } ?: "a friend house"}, and it looks like a program. " +
            "Only open it if you expected it."

    const val SEND = "Send to a friend"
    const val NO_FRIEND_READY = "No friend house can take photos right now."
    const val SMALLER = "Make photos smaller (about 2048 px)"

    /** "From The Smiths" (a received album, photo or file). */
    fun from(friend: String?): String = "From ${friend?.takeIf { it.isNotBlank() } ?: "a friend house"}"

    /** The card's first line: "From The Smiths · Beach 2026" / "To …". */
    fun header(s: FhShare): String {
        val who = s.friendName?.takeIf { it.isNotBlank() } ?: "a friend house"
        val head = if (s.direction == "out") "To $who" else "From $who"
        return head + (s.albumName?.takeIf { it.isNotBlank() }?.let { " · $it" } ?: "")
    }

    /** "3 of 10 photos · 12.0 MB of 40.0 MB", or null when nothing to say. */
    fun progress(s: FhShare, bytes: (Long) -> String): String? {
        if (s.itemCount <= 0) return null
        if (!s.live && s.state != "done") return null
        val things = if (s.purpose == "files") (if (s.itemCount == 1) "file" else "files") else (if (s.itemCount == 1) "photo" else "photos")
        val items = "${s.itemsDone.coerceIn(0, s.itemCount)} of ${s.itemCount} $things"
        val size = if (s.totalBytes > 0) " · ${bytes(s.bytesDone.coerceIn(0, s.totalBytes))} of ${bytes(s.totalBytes)}" else ""
        return items + size
    }

    /** The fraction for a progress bar, or null: no bar (not moving). */
    fun fraction(s: FhShare): Float? =
        if (s.live && s.itemCount > 0) (s.itemsDone.coerceIn(0, s.itemCount).toFloat() / s.itemCount) else null

    /** "Sent: 3 photos. 1 waits for an adult to check it. <left out>" (the web's words). */
    fun sent(r: FhPhotoSent): String {
        fun n(k: Int, one: String, many: String) = "$k ${if (k == 1) one else many}"
        val checking = if (r.checking > 0) {
            " ${n(r.checking, "waits", "wait")} for an adult to check ${if (r.checking == 1) "it" else "them"}."
        } else {
            ""
        }
        val left = r.leftOut.joinToString(" ").takeIf { it.isNotBlank() }?.let { " $it" }.orEmpty()
        return "Sent: ${n(r.count, "photo", "photos")}.$checking$left"
    }

    /** "3 photos, about 12 MB." */
    fun previewLine(p: FhPhotoPreview, smaller: Boolean): String {
        val est = p.estimateBytes?.let { if (smaller) it.smaller else it.full } ?: 0L
        val mb = if (est > 0) ", about ${maxOf(1L, Math.round(est / 1_048_576.0))} MB" else ""
        return "${p.count} ${if (p.count == 1) "photo" else "photos"}$mb."
    }
}

/** The controls a share's card shows: each only where the server's flag
 *  says so. Accept is there to press only when it can succeed. */
data class FhCardActions(
    val answer: Boolean,
    /** The admin's "allow this sender" tick-box. */
    val allowSenderBox: Boolean,
    /** The sender needs an admin's yes, and this phone isn't one. */
    val adminMustAllow: Boolean,
    val cancel: Boolean,
    val approve: Boolean,
    /** Ask for the album's name here (an album offer). */
    val albumName: Boolean,
) {
    /** Accept may be pressed (the admin's tick given, when it is asked). */
    fun canAccept(allowTicked: Boolean): Boolean =
        answer && !adminMustAllow && (!allowSenderBox || allowTicked)

    companion object {
        fun of(s: FhShare): FhCardActions {
            val answer = s.canAnswer && s.direction == "in"
            return FhCardActions(
                answer = answer,
                allowSenderBox = answer && s.needsSenderOk && s.canAllowSender,
                adminMustAllow = answer && s.needsSenderOk && !s.canAllowSender,
                cancel = s.canCancel && !answer,
                approve = s.canApprove && s.direction == "out",
                albumName = answer && s.album,
            )
        }
    }
}

/** The list as the web shows it: those waiting for an answer here first,
 *  then the rest, each in the server's order (newest first). */
fun fhShareSplit(all: List<FhShare>): Pair<List<FhShare>, List<FhShare>> =
    all.filter { FhSharePaths.isShareId(it.id) }.partition { it.canAnswer }

/** The arrivals on screen nobody had seen: POST /shares/seen with these. */
fun fhNewIds(all: List<FhShare>): List<String> =
    all.filter { it.new && it.direction == "in" && FhSharePaths.isShareId(it.id) }.map { it.id }

/** "Send to a friend" on a photo: only where the server says this person
 *  may share, and never on a photo received from a friend house. */
fun fhMaySendPhoto(available: FhShareAvailable?, received: Boolean): Boolean =
    available?.canShare == true && !received

/** The friends photos can go to now, in the server's order. */
fun fhReadyFriends(available: FhShareAvailable?): List<FhShareFriend> =
    available?.friends.orEmpty().filter { it.ready && it.id.isNotBlank() }
