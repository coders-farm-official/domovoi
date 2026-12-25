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
    /** photos | files (null: a server before files shares, so photos). */
    val purpose: String? = null,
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

/** The longest notice shown. */
const val FH_NOTICE_MAX = 500

/** The most notices read (the server keeps 10). */
private const val FH_NOTICES_READ = 20

/** Server words as one plain line: control characters become spaces,
 *  trimmed, at most [max] characters (never half of a surrogate pair). */
fun fhServerLine(text: String, max: Int): String {
    val line = text.map { if (it.isISOControl()) ' ' else it }.joinToString("").trim()
    if (line.length <= max) return line
    val cut = if (line[max - 1].isHighSurrogate()) max - 1 else max
    return line.substring(0, cut).trim()
}

private fun readNotice(value: JsonElement?): FhNotice? {
    val o = value as? JsonObject ?: return null
    fun str(k: String) = (o[k] as? JsonPrimitive)?.takeIf { it.isString }?.content
    val text = fhServerLine(str("text").orEmpty(), FH_NOTICE_MAX).ifEmpty { return null }
    return FhNotice(kind = str("kind").orEmpty(), text = text, at = str("at"))
}

/** [status]'s notices that have words, newest first: the `notices` list, or
 *  the single `notice` of a server that sends no usable list. */
fun fhNotices(status: FhStatus): List<FhNotice> =
    (status.notices as? JsonArray)?.take(FH_NOTICES_READ)?.mapNotNull(::readNotice)?.takeIf { it.isNotEmpty() }
        ?: listOfNotNull(readNotice(status.notice))

/** The newest notice, or null: none, or no words to show. */
fun fhNotice(status: FhStatus): FhNotice? = fhNotices(status).firstOrNull()

/** The notice that says a friend house removed this one: the friend is
 *  gone from the list, so the screen reads it again. */
const val FH_NOTICE_UNFRIENDED = "unfriended"

/** [fhUnfriendedKey] of the newest "unfriended" notice, wherever it is in
 *  the list (a newer notice of another kind may be above it). */
fun fhUnfriendedKey(status: FhStatus): String? =
    fhUnfriendedKey(fhNotices(status).firstOrNull { it.kind == FH_NOTICE_UNFRIENDED })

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
    /** A friend's id as the server makes them (share_routes.py `_FRIEND`). */
    private val FRIEND = Regex("[a-z0-9]{1,32}")

    fun isShareId(value: String?): Boolean = value != null && ID.matches(value)

    fun isFriendId(value: String?): Boolean = value != null && FRIEND.matches(value)

    private fun id(value: String): String {
        require(isShareId(value)) { "not a share id" }
        return value
    }

    /** The list, newest first; the page after [cursor] when given; only
     *  [friendId]'s shares when given (a friend's conversation). */
    fun list(cursor: String? = null, friendId: String? = null): String {
        val q = listOfNotNull(
            friendId?.takeIf { isFriendId(it) }?.let { "friend_id=$it" },
            cursor?.takeIf { CURSOR.matches(it) }?.let { "cursor=${java.net.URLEncoder.encode(it, "UTF-8")}" },
        )
        return if (q.isEmpty()) SHARES else "$SHARES?${q.joinToString("&")}"
    }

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

    /** [friendId]'s shares, for their conversation (the web's FhShareOffersFor). */
    suspend fun listFor(friendId: String): FhShares {
        require(FhSharePaths.isFriendId(friendId)) { "not a friend id" }
        return DomovoiJson.decodeFromJsonElement(FhShares.serializer(), api.get(FhSharePaths.list(friendId = friendId)))
    }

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
    /** "1 photo hasn't been checked for faces…", when the face check hasn't looked at some; null when it has (or faces are off). */
    @SerialName("unchecked_line") val uncheckedLine: String? = null,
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
    const val LATER_SAID = "Nothing changed. It keeps waiting here for an answer, and expires after 14 days."
    const val CANCEL = "Cancel"
    const val APPROVE = "The photos are fine to send"
    const val ALBUM_NAME = "Album name here"
    const val ADMIN_ANSWERS = "An admin answers this the first time."
    const val MORE = "Show older"
    const val DECLINE_TITLE = "Decline this share?"
    const val DECLINE_BODY = "No photos or files are kept. The list of what was offered stays here. They are told you said no."
    const val CANCEL_TITLE = "Cancel this share?"
    const val CANCEL_BODY = "Nothing more moves. What already arrived stays."
    const val KEEP = "keep it"

    const val RECEIVED = "received"
    const val OWN_COPY = "Make my own copy"
    const val PHOTO_OWN_COPY = "Make my own copy. It’s saved in your Pictures and becomes yours, so you can share it like your own photos."
    const val PHOTO_OWN_COPY_DONE = "Your own copy is in your Pictures."
    const val FILE_OWN_COPY = "Make my own copy. It becomes yours, so you can send it like your own files."
    const val FILE_OWN_COPY_DONE = "Your own copy is beside it."
    const val FILE_RECEIVED_TIP = "It came from a friend house. The house stores it in its folders, where everyone at home can see it."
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

    /**
     * An album's name without a leading "From <friend>" (the name this house
     * gives an arrived album: "From The Smiths" or "From The Smiths: Beach"),
     * so a line that already says who it is from doesn't say it twice: ""
     * when nothing else is left, the name itself when it doesn't start so.
     */
    fun albumTail(albumName: String, friend: String?): String {
        val name = albumName.trim()
        val head = from(friend)
        if (!name.startsWith(head, ignoreCase = true)) return name
        val rest = name.substring(head.length)
        // "From The Smiths: Beach" / "From The Smiths · Beach", never
        // "From The Smithsons".
        if (rest.isNotEmpty() && rest[0].isLetterOrDigit()) return name
        return rest.trimStart(':', '·', '-', '–', '—', ' ').trim()
    }

    /** The card's first line: "From The Smiths · Beach 2026" / "To …"; an
     *  arrived album named "From The Smiths" says it once (Testing). */
    fun header(s: FhShare): String {
        val who = s.friendName?.takeIf { it.isNotBlank() } ?: "a friend house"
        val head = if (s.direction == "out") "To $who" else "From $who"
        val album = s.albumName?.takeIf { it.isNotBlank() }
            ?.let { if (s.direction == "out") it.trim() else albumTail(it, s.friendName) }
            ?.takeIf { it.isNotBlank() }
        return head + (album?.let { " · $it" } ?: "")
    }

    /** One file of a files offer: "run.sh · script · 2 KB" (a plain kind,
     *  never a MIME type; the flag goes on its own line, in bold). */
    fun fileLine(item: FhShareItem, bytes: (Long) -> String): String =
        "${item.name} · ${fhPlainKind(item.name, item.type)} · ${bytes(item.size)}"

    /**
     * Where Files lists what isn't a document. The server puts every
     * received file in the shared Documents folder (its "Saved to:
     * Documents → From <friend>"), and Files shows only documents in
     * Documents: a picture, a program or an archive there is listed in
     * Other, in the same "From <friend>" folder (Testing W-2). Null when
     * every file is a document ([isDocument], the server's list).
     */
    fun otherLine(friend: String?, names: List<String>, isDocument: (String) -> Boolean): String? {
        val others = names.filterNot(isDocument)
        if (others.isEmpty()) return null
        val where = "Other → ${from(friend)}"
        return if (others.size == names.size) "In Files, ${if (others.size == 1) "it is" else "they are"} in $where."
        else "In Files, what isn’t a document is in $where."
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

    /** "Sent: 3 photos. 1 waits for an admin to approve it. <left out>" (the web's words). */
    fun sent(r: FhPhotoSent): String {
        fun n(k: Int, one: String, many: String) = "$k ${if (k == 1) one else many}"
        val checking = if (r.checking > 0) {
            " ${n(r.checking, "waits", "wait")} for an admin to approve ${if (r.checking == 1) "it" else "them"}."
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

/** A friend's shares in their conversation (the web's FhShareOffersFor):
 *  only what waits for an answer, is still moving, or arrived unseen. */
fun fhConversationShares(all: List<FhShare>, friendId: String?): List<FhShare> =
    if (friendId == null) emptyList()
    else all.filter { FhSharePaths.isShareId(it.id) && it.friendId == friendId && (it.canAnswer || it.live || it.new) }

private val PICTURE_EXTS = setOf("jpg", "jpeg", "png", "gif", "webp", "heic", "heif", "bmp", "tif", "tiff", "avif", "ico", "svg", "raw", "dng")
private val VIDEO_EXTS = setOf("mp4", "m4v", "mov", "webm", "mkv", "avi", "wmv", "3gp")
private val AUDIO_EXTS = setOf("mp3", "m4a", "m4b", "aac", "flac", "ogg", "oga", "opus", "wav", "wma")
private val SHEET_EXTS = setOf("xlsx", "xls", "xlsm", "ods", "csv", "tsv", "numbers")
private val DOC_EXTS = setOf("docx", "doc", "odt", "rtf", "pages")
private val SLIDES_EXTS = setOf("pptx", "ppt", "odp", "key")
private val WEB_EXTS = setOf("html", "htm")
private val SCRIPT_EXTS = setOf("sh", "bash", "zsh", "ps1", "bat", "cmd", "vbs", "py", "js", "jsx", "ts", "tsx", "rb", "pl", "php")
private val PROGRAM_EXTS = setOf("exe", "msi", "apk", "aab", "dmg", "pkg", "app", "deb", "rpm", "appimage", "jar", "com", "scr", "dll", "so", "bin", "elf")
private val ARCHIVE_EXTS = setOf("zip", "7z", "rar", "tar", "gz", "tgz", "bz2", "xz", "zst", "iso")
private val TEXT_EXTS = setOf("txt", "md", "markdown", "rst", "log", "json", "yaml", "yml", "ini", "toml", "conf", "cfg", "xml", "css", "sql", "c", "h", "cpp", "java", "go", "rs", "kt", "swift")

/**
 * A file's kind in plain words, for a files offer (Testing: "text/x-sh"
 * was shown as it came): picture, video, audio, PDF, document,
 * spreadsheet, slides, web page, script, program, archive, text, or file.
 * By the name's extension first, then the server's MIME [type].
 */
fun fhPlainKind(name: String, type: String?): String {
    val dot = name.lastIndexOf('.')
    val ext = if (dot > 0 && dot < name.length - 1) name.substring(dot + 1).lowercase() else ""
    val byExt = when (ext) {
        in PICTURE_EXTS -> "picture"
        in VIDEO_EXTS -> "video"
        in AUDIO_EXTS -> "audio"
        "pdf" -> "PDF"
        in SHEET_EXTS -> "spreadsheet"
        in DOC_EXTS -> "document"
        in SLIDES_EXTS -> "slides"
        in WEB_EXTS -> "web page"
        in SCRIPT_EXTS -> "script"
        in PROGRAM_EXTS -> "program"
        in ARCHIVE_EXTS -> "archive"
        in TEXT_EXTS -> "text"
        else -> null
    }
    if (byExt != null) return byExt
    val mime = type.orEmpty().lowercase().substringBefore(';').trim()
    return when {
        mime.startsWith("image/") -> "picture"
        mime.startsWith("video/") -> "video"
        mime.startsWith("audio/") -> "audio"
        mime == "application/pdf" -> "PDF"
        "spreadsheet" in mime || "excel" in mime || mime == "text/csv" -> "spreadsheet"
        "presentation" in mime || "powerpoint" in mime -> "slides"
        "wordprocessing" in mime || "msword" in mime || mime == "application/rtf" -> "document"
        mime == "text/html" -> "web page"
        "x-sh" in mime || "shellscript" in mime || "python" in mime || "javascript" in mime ||
            "x-bat" in mime || "powershell" in mime -> "script"
        "executable" in mime || "x-msdownload" in mime || "x-msi" in mime || "android.package" in mime ||
            "x-apple-diskimage" in mime || "x-mach" in mime || "x-elf" in mime || "java-archive" in mime -> "program"
        "zip" in mime || "x-7z" in mime || "x-rar" in mime || "x-tar" in mime || "gzip" in mime || "x-xz" in mime ||
            "x-bzip" in mime -> "archive"
        mime.startsWith("text/") -> "text"
        else -> "file"
    }
}
