package com.domovoi.app.ui.screens.photos

import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.delay
import com.domovoi.app.net.PersonScope
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import com.domovoi.app.net.ApiException
import com.domovoi.app.net.failureText
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

/*
 * What the dashboard's Photos page does that the phone's didn't (the server's
 * Photos and faces routes; docs/PHOTOS_AND_VIDEOS.md; the iPhone's
 * PhotosParity.swift): the Timeline's order, "Same person?" with Undo, the
 * server's own face pictures, "Preparing small pictures" and the server's
 * notice after a forget or a delete. The words are the dashboard's
 * (web/static/photos.jsx, media_understanding.jsx, people.jsx).
 */

/**
 * The house and the asker an answer belongs to: the server's address and
 * PersonScope's generation. Read BEFORE a request; an answer, an Undo or a
 * picture whose key is no longer the current one is dropped.
 */
internal data class HouseKey(val server: String, val generation: Long)

// ─── the server's words ──────────────────────────────────────────────────

/** The longest server sentence shown: a forget's notice is several, each
 *  naming people more than once (about 1,450 characters with one holder and
 *  100-character names). */
internal const val SERVER_TEXT_MAX = 4000

/**
 * Server text as one line of plain text: control and format characters (the
 * direction overrides among them) dropped, white space made one space, cut
 * at [max] with an ellipsis. Null: nothing left.
 */
internal fun serverText(raw: String?, max: Int = SERVER_TEXT_MAX): String? {
    if (raw == null) return null
    val out = StringBuilder()
    var kept = 0
    var spaced = false
    var cut = false
    var i = 0
    var looked = 0
    while (i < raw.length) {
        val c = raw.codePointAt(i)
        i += Character.charCount(c)
        if (++looked > max * 10) { cut = true; break }
        if (Character.isWhitespace(c) || Character.isSpaceChar(c)) { spaced = true; continue }
        val type = Character.getType(c).toByte()
        if (Character.isISOControl(c) || type == Character.FORMAT || type == Character.SURROGATE) continue
        if (kept >= max) { cut = true; break }
        if (spaced && kept > 0) { out.append(' '); kept++ }
        spaced = false
        out.appendCodePoint(c)
        kept++
    }
    if (out.isEmpty()) return null
    return if (cut) "$out…" else out.toString()
}

/** The `notice` of a 2xx answer (a forget, a person delete), tidied; null
 *  for none (a `204`, no `notice`, not a string). */
internal fun noticeFrom(answer: JsonElement?): String? {
    val p = (answer as? JsonObject)?.get("notice") as? JsonPrimitive ?: return null
    return if (p.isString) serverText(p.content) else null
}

/** Why a faces or pictures change didn't happen: the server's sentence,
 *  else the usual failure line. */
internal fun whyNot(e: Exception, action: String = "change it"): String =
    serverText((e as? ApiException)?.let { refusalDetail(it.body) })
        ?: (e as? com.domovoi.app.net.AdminSession.AdminUnavailable)?.message
        ?: failureText(action, e)

/** Who a held notice may be shown to, at its house. */
internal sealed interface NoticeFor {
    /** The asker at the tap (a forgotten face). */
    data class Asker(val generation: Long) : NoticeFor

    /** Whoever the phone belongs to AFTER a person delete (null: nobody).
     *  Not by generation: deleting the phone's own person moves it, more
     *  than once, around the delete's answer. */
    data class Owner(val personId: Long?) : NoticeFor
}

/** The server's notice, held until dismissed (or an explicit admin sign-out). */
internal data class HouseNotice(val server: String, val audience: NoticeFor, val text: String)

/** Whether the phone, as it is [now], may show [notice]: at its house, to
 *  its audience, never on a shared screen or a room. */
internal fun noticeShows(
    notice: HouseNotice,
    server: String,
    generation: Long,
    now: PersonScope.Key,
    shared: Boolean = false,
): Boolean {
    if (notice.server != server || shared || now.sharedScreen || now.roomMode) return false
    return when (val a = notice.audience) {
        is NoticeFor.Asker -> a.generation == generation
        is NoticeFor.Owner -> a.personId == now.personId
    }
}

/** A person delete, as read at the tap. */
internal data class DeleteAsk(val server: String, val ownerAtTap: Long?, val personId: Long) {
    /** Deleting the phone's own person leaves it nobody's. */
    val ownerAfter: Long? get() = ownerAtTap.takeUnless { it == personId }
}

/**
 * What a confirmed delete says: the house's notice if it has one (held in
 * [houseNotice], shown by [noticeShows]), else [usual]. Nothing at another
 * house; [usual] never to someone who switched in while it was on its way.
 */
internal fun deleteSaid(
    ask: DeleteAsk,
    notice: String?,
    usual: String,
    server: String,
    now: PersonScope.Key,
    houseNotice: MutableStateFlow<HouseNotice?>,
    toast: (String) -> Unit,
    forgotten: () -> Unit,
) {
    if (server != ask.server) return
    if (notice != null) {
        houseNotice.value = HouseNotice(ask.server, NoticeFor.Owner(ask.ownerAfter), notice)
    } else if (!now.sharedScreen && !now.roomMode && (now.personId == ask.ownerAtTap || now.personId == ask.ownerAfter)) {
        toast(usual)
    }
    forgotten()
}

/** The admin's own "sign out": the held notice goes with them. Not tied to
 *  the admin state, which also ends when the phone's own person is deleted. */
internal suspend fun signOutByChoice(houseNotice: MutableStateFlow<HouseNotice?>, signOut: suspend () -> Unit) {
    houseNotice.value = null
    signOut()
}

// ─── 1. order ────────────────────────────────────────────────────────────

internal const val SORT_HEADING = "Order"
internal const val SORT_SPOKEN = "Order photos by"

/** The Timeline's orders (PHOTOS_SORTS); anything else kept is "newest". */
internal enum class PhotosSort(val key: String, val label: String) {
    Newest("newest", "Newest first"),
    Oldest("oldest", "Oldest first");

    companion object {
        fun of(stored: String?): PhotosSort = entries.firstOrNull { it.key == stored } ?: Newest
    }
}

// ─── 4. "Preparing small pictures" ───────────────────────────────────────

/** `small_pictures` of GET /api/media-understanding. */
@Serializable
internal data class SmallPictures(
    val paused: Boolean = false,
    val done: Int = 0,
    val total: Int = 0,
    val waiting: String? = null,
)

internal const val SMALL_PICTURES_PATH = "/api/media-understanding/small-pictures"

/** Nothing pushes the count, so it is read again this often. */
internal const val SMALL_POLL_MS = 15_000L

/** [read] every [everyMs] while [visible]; nothing while the screen isn't. */
internal suspend fun pollWhileVisible(visible: Flow<Boolean>, everyMs: Long, read: () -> Unit) {
    visible.distinctUntilChanged().collectLatest { on ->
        while (on) {
            delay(everyMs)
            read()
        }
    }
}

/** Shown while some are left, and while paused (where Resume is). */
internal fun smallShown(s: SmallPictures?): Boolean = s != null && (s.paused || s.done < s.total)

internal fun smallPolls(s: SmallPictures?): Boolean = smallShown(s) && s?.paused == false

internal fun smallLine(s: SmallPictures): String =
    if (s.paused) "Preparing small pictures is paused."
    else "Preparing small pictures: ${count(s.done)} of ${count(s.total)}"

internal fun smallReason(s: SmallPictures): String = when (s.waiting.takeUnless { s.paused }) {
    "music" -> "Waiting while music is playing."
    "video" -> "Waiting while a video is being watched."
    "busy" -> "Waiting while the house is busy with other work."
    else -> "So Photos opens quickly. It waits while the house is busy."
}

internal fun smallButton(s: SmallPictures): String = if (s.paused) "Resume pictures" else "Pause pictures"

/** Said once the server answered, by the state pressed from. */
internal fun smallDone(from: SmallPictures): String = if (from.paused) "carrying on" else "paused"

// ─── 2. "Same person?" ───────────────────────────────────────────────────

internal const val SAME_TITLE = "same person?"
internal const val SAME_SUB = "these look alike, but Domovoi isn’t sure"
internal const val SAME_YES = "Yes, same person"
internal const val SAME_NO = "No"
internal const val PUT_TOGETHER = "put together"
internal const val UNDONE = "undone"
internal const val UNDO = "Undo"

internal const val SUGGESTIONS_PATH = "/api/faces/suggestions"
internal const val MERGE_PATH = "/api/faces/merge"
internal const val MERGE_UNDO_PATH = "/api/faces/merge/undo"
internal const val NOT_SAME_PATH = "/api/faces/not-same"

/** The server keeps a merge's record for a day; Undo is offered a little less. */
internal const val UNDO_WINDOW_MS = 23L * 3600 * 1000

/** The most pairs drawn. */
private const val SUGGEST_SHOWN_MAX = 50

@Serializable
internal data class FaceSide(
    val group_id: Long = 0,
    val person_id: Long? = null,
    val name: String? = null,
    val faces: Int = 0,
    val cover: FaceRow? = null,
)

@Serializable
internal data class FaceSuggestion(val into: FaceSide = FaceSide(), val other: FaceSide = FaceSide()) {
    val key: String get() = "${minOf(into.group_id, other.group_id)}:${maxOf(into.group_id, other.group_id)}"
}

@Serializable
internal data class FaceSuggestions(val suggestions: List<FaceSuggestion> = emptyList())

/**
 * The pairs this phone may ask about: two real, different, UNNAMED groups
 * (the phone merges with the household token; a named pair is an admin's, on
 * the dashboard), each pair once.
 */
internal fun askable(list: List<FaceSuggestion>): List<FaceSuggestion> =
    list.filter { s ->
        s.into.group_id > 0 && s.other.group_id > 0 && s.into.group_id != s.other.group_id &&
            listOf(s.into, s.other).all { it.person_id == null && it.name.isNullOrBlank() }
    }.distinctBy { it.key }.take(SUGGEST_SHOWN_MAX)

internal fun mergeBody(into: Long, other: Long): JsonObject =
    JsonObject(mapOf("into" to JsonPrimitive(into), "groups" to JsonArray(listOf(JsonPrimitive(other)))))

internal fun undoBody(undo: String): JsonObject = JsonObject(mapOf("undo" to JsonPrimitive(undo)))

/** "No": the two covers' faces. Null when a side has none to point at. */
internal fun notSameBody(s: FaceSuggestion): JsonObject? {
    val a = s.into.cover?.face_id ?: return null
    val b = s.other.cover?.face_id ?: return null
    if (a <= 0 || b <= 0 || a == b) return null
    return JsonObject(mapOf("faces" to JsonArray(listOf(JsonPrimitive(a), JsonPrimitive(b)))))
}

/** The `undo` id of a merge's answer, if it is one the server would take. */
internal fun undoId(answer: JsonElement?): String? {
    val p = (answer as? JsonObject)?.get("undo") as? JsonPrimitive ?: return null
    return p.content.takeIf { p.isString && it.length in 1..64 }
}

internal data class MergeUndo(val id: String, val key: HouseKey, val offeredAtMs: Long)

/**
 * "Yes" / "No" on a pair and the Undo after a merge. Everything held is
 * filed under the [HouseKey] read at the tap: at another house, or for
 * another asker, none of it is shown, an answer still on its way is dropped,
 * and an Undo is never sent. Nothing says "put together" before a 2xx.
 */
internal class SamePerson(
    private val keyNow: () -> HouseKey,
    private val now: () -> Long,
    private val launch: (suspend () -> Unit) -> Unit,
    private val send: suspend (path: String, body: JsonObject, server: String) -> JsonElement,
) {
    private var busyKey by mutableStateOf<HouseKey?>(null)
    private var words by mutableStateOf<Pair<HouseKey, String>?>(null)
    private var offer by mutableStateOf<MergeUndo?>(null)

    val busy: Boolean get() = busyKey == keyNow()

    /** What the last answer said, until dismissed. */
    val said: String? get() = words?.takeIf { it.first == keyNow() }?.second

    val undo: MergeUndo?
        get() = offer?.takeIf { it.key == keyNow() && now() - it.offeredAtMs < UNDO_WINDOW_MS }

    fun yes(pair: FaceSuggestion, changed: () -> Unit) =
        answer(MERGE_PATH, mergeBody(pair.into.group_id, pair.other.group_id), changed, "not done") { key, at, out ->
            offer = undoId(out)?.let { MergeUndo(it, key, at) }
            words = key to PUT_TOGETHER
        }

    fun no(pair: FaceSuggestion, changed: () -> Unit) {
        val body = notSameBody(pair) ?: return
        answer(NOT_SAME_PATH, body, changed, "not done") { _, _, _ -> }
    }

    /** Gone once pressed, whatever the answer, as the dashboard's toast is. */
    fun undoMerge(changed: () -> Unit) {
        val o = undo ?: return
        if (busy) return
        offer = null
        words = null
        answer(MERGE_UNDO_PATH, undoBody(o.id), changed, "not undone") { key, _, _ -> words = key to UNDONE }
    }

    fun dismiss() {
        offer = null
        words = null
    }

    private fun answer(
        path: String,
        body: JsonObject,
        changed: () -> Unit,
        failed: String,
        ok: (HouseKey, Long, JsonElement) -> Unit,
    ) {
        if (busy) return
        val key = keyNow()
        val at = now()
        busyKey = key
        launch {
            // The house or the asker moved between the tap and here: not sent.
            if (keyNow() != key) return@launch
            val out = try {
                Result.success(send(path, body, key.server))
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Result.failure(e)
            }
            // Moved while it was on its way: not this screen's answer.
            if (keyNow() != key) return@launch
            busyKey = null
            out.fold(
                onSuccess = { ok(key, at, it) },
                onFailure = { words = key to "$failed: ${whyNot(it as Exception)}" },
            )
            changed()
        }
    }
}

// ─── 3. the server's face pictures ───────────────────────────────────────

/** Which faces of a page are composed on screen with their picture drawn:
 *  what a button about the page's faces waits for. */
internal class DrawnFaces {
    private val drawn = mutableStateMapOf<Long, Boolean>()

    fun shown(faceId: Long, isDrawn: Boolean) {
        drawn[faceId] = isDrawn
    }

    /** The face left the screen. */
    fun gone(faceId: Long) {
        drawn.remove(faceId)
    }

    operator fun get(faceId: Long): Boolean = drawn[faceId] == true

    fun any(held: (Long) -> Boolean = { true }): Boolean = drawn.any { it.value && held(it.key) }
}

internal fun facePicturePath(faceId: Long): String = "/api/faces/face/$faceId/thumb"

/** A face's picture on this house: the server's own crop, else (before it
 *  had one) the photo's thumbnail, cut on the phone. [ident] is what
 *  `media_thumbs.ready` will call it. */
internal data class FaceAsk(val path: String, val ident: String, val cut: Boolean)

internal fun faceAsk(face: FaceRow, serverCrops: Boolean): FaceAsk =
    if (serverCrops) FaceAsk(facePicturePath(face.face_id), faceIdent(face.face_id), cut = false)
    else FaceAsk(
        thumbPath(face.library_id, face.rel_path, video = false, size = "l"),
        thumbIdent(face.library_id, face.rel_path, video = false, size = "l"),
        cut = true,
    )

/** Which of the two to use: null while the house hasn't said (nothing is
 *  asked); the old way when it couldn't be asked, which works on any house. */
internal fun serverCrops(current: Boolean?, failed: Boolean): Boolean? = current ?: if (failed) false else null

/** What `media_thumbs.ready` calls one face's picture ({"kind":"face","path":"<id>"}). */
internal fun faceIdent(faceId: Long): String = listOf("face", "", faceId.toString(), "").joinToString("\n")

/**
 * The faces' own small pictures, held in memory only: never in the image
 * loader's disk cache or any file. [clear] drops them all (a forget, leaving
 * People, another house or asker, admin sign-out), and a fetch still on its
 * way then lands nowhere ([epoch]). Each face is asked once: a `204` is asked
 * again only when `media_thumbs.ready` names it, a failure is not retried on
 * its own. Main thread only.
 */
internal class FaceCrops<T : Any>(
    private val scope: CoroutineScope,
    private val keyNow: () -> HouseKey,
    /** The picture, or null when the server hasn't made it yet (`204`). */
    private val fetch: suspend (faceId: Long, server: String) -> T?,
    private val max: Int = 200,
) {
    private sealed interface Crop<out T> {
        data object Asking : Crop<Nothing>
        data class Ready<T>(val picture: T) : Crop<T>
        /** Not made (204) or not got; [pushes]: the ready count asked at. */
        data class Without(val pushes: Int) : Crop<Nothing>
    }

    /** Moves on every [clear]; tiles ask again when it does. */
    var epoch by mutableIntStateOf(0)
        private set

    private val crops = mutableStateMapOf<Long, Crop<T>>()
    private val order = LinkedHashSet<Long>()
    private val pushes = HashMap<Long, Int>()
    private val jobs = HashSet<Job>()
    private val gate = Semaphore(4)
    private var held: HouseKey? = null

    fun picture(faceId: Long): T? =
        if (held != keyNow()) null else (crops[faceId] as? Crop.Ready<T>)?.picture

    /** Whether anything is held or being asked for this face. */
    fun knows(faceId: Long): Boolean = crops.containsKey(faceId)

    /** A tile shows this face; [readyCount] is how often the push named it;
     *  [load] is where this house's picture of it comes from. */
    fun want(faceId: Long, readyCount: Int, load: suspend (server: String) -> T? = { fetch(faceId, it) }) {
        val key = keyNow()
        if (held != key) {
            if (held != null) clear()
            held = key
        }
        pushes[faceId] = readyCount
        when (val c = crops[faceId]) {
            null -> ask(faceId, readyCount, key, load)
            is Crop.Without -> if (c.pushes != readyCount) ask(faceId, readyCount, key, load)
            else -> Unit
        }
    }

    fun clear() {
        epoch++
        jobs.toList().forEach { it.cancel() }
        jobs.clear()
        crops.clear()
        order.clear()
        pushes.clear()
        held = null
    }

    private fun ask(faceId: Long, readyCount: Int, key: HouseKey, load: suspend (String) -> T?) {
        val asked = epoch
        crops[faceId] = Crop.Asking
        order.add(faceId)
        while (order.size > max) {
            val old = order.first()
            order.remove(old)
            crops.remove(old)
        }
        val job = scope.launch {
            val got = try {
                gate.withPermit {
                    if (epoch != asked || keyNow() != key) return@launch
                    load(key.server)
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                null
            }
            // Dropped or moved on the way, or pushed out for room: nowhere.
            if (epoch != asked || keyNow() != key || !order.contains(faceId)) return@launch
            if (got != null) {
                crops[faceId] = Crop.Ready(got)
            } else {
                crops[faceId] = Crop.Without(readyCount)
                // Named while this was on its way: that push won't come again.
                val latest = pushes[faceId] ?: readyCount
                if (latest != readyCount) ask(faceId, latest, key, load)
            }
        }
        if (job.isActive) {
            jobs.add(job)
            job.invokeOnCompletion { jobs.remove(job) }
        }
    }
}
