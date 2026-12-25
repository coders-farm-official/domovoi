package com.domovoi.app.ui.screens.photos

import com.domovoi.app.net.decode
import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.ui.components.parseInstant
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import java.time.YearMonth
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.FormatStyle
import java.util.Locale

/*
 * Photos (1.6.0): the dashboard's Photos page and its People tab (web/static/
 * photos.jsx) on the phone, over the same routes and the same tiers. Photos
 * only (owner, 2026-12-06): videos, a phone's clips in Pictures among them,
 * are on the Videos screen. The search asks for `kind=image` and a video the
 * server sends anyway is left off ([photosOnly]); the organizing lists take
 * no kind and answer with photos only.
 *
 *   GET  /api/media-understanding             switches and progress (household)
 *   GET  /api/media/search?q=&kind=image&cursor=   the search (household)
 *   /api/photos/...                           the Timeline, Favorites, Albums, Places,
 *                                             On this day, More like this (PhotoOrganizeModels.kt)
 *   GET  /api/media/items/{id}/details        one file's details (household)
 *   GET  /api/media/items/details?library_id=&path=   the same, by its file
 *   GET  /api/faces/status|people             (household; never a shared screen)
 *   GET  /api/faces/groups/{id}               a group's faces
 *   GET  /api/faces/people/{id}/items         a person's photos and videos
 *   POST /api/faces/groups/{id}/name|hide, /face/{id}/confirm|not-this-person,
 *        /split, /people/{id}/forget
 *   GET  /api/faces/suggestions; POST /api/faces/merge, /merge/undo, /not-same
 *   GET  /api/faces/face/{id}/thumb           the server's face picture (PhotosParity.kt)
 *   POST /api/media-understanding/small-pictures   pause or resume (admin)
 *   GET  /api/files/browse                    Folders: the folders in Pictures
 *   POST /api/files/delete                    deleting (admin: the Files rule)
 *   Thumbnails: /api/images/thumb (photos), /api/videos/poster (videos).
 *
 * The server decides every permission; the phone leaves off what it would
 * refuse, as the dashboard does. Every caption, tag and piece of text found
 * in a picture is untrusted text a model or OCR made: drawn only as plain
 * text, and a caption always reads "Might show: …".
 *
 * No upload and no phone backup here: that is its own feature.
 */

/** One page of the timeline or the search, as the dashboard asks for it. */
internal const val PHOTOS_PAGE_SIZE = 40

/** The search box's longest query (the server's Q_MAX). */
internal const val PHOTOS_QUERY_MAX = 300

/** The Pictures library: what Folders lists the folders of. */
internal const val PICTURES_LIBRARY = "core:pictures"

/** What Photos asks the search for: photos only (videos are on the Videos screen). */
internal const val PHOTOS_KIND = "image"

// ─── wire models ─────────────────────────────────────────────────────────

@Serializable
internal data class MuKind(val total: Int = 0, val done: Int = 0, val left: Int = 0, val failed: Int = 0)

@Serializable
internal data class MuProgress(val photos: MuKind = MuKind(), val videos: MuKind = MuKind())

@Serializable
internal data class MuSettings(
    val enabled: Boolean = false,
    val faces: Boolean = false,
    val places: Boolean = false,
    val paused: Boolean = false,
)

/** GET /api/media-understanding: what Photos needs of it. */
@Serializable
internal data class MediaUnderstanding(
    val settings: MuSettings = MuSettings(),
    val progress: MuProgress = MuProgress(),
    /** The newest photos' small pictures made ahead (null: nothing to say). */
    val small_pictures: SmallPictures? = null,
    /**
     * The house is newer than 1.6.1: it serves face pictures, sorts the
     * Timeline and has "same person?", merge Undo, small-picture progress and
     * forget/delete notices, which all arrived together. Its version number
     * can't say (it moves only at a release); [muFrom] reads it from the
     * answer's shape.
     */
    @kotlinx.serialization.Transient
    val current: Boolean = false,
)

/** The answer of GET /api/media-understanding, with [MediaUnderstanding.current]:
 *  a newer house always sends `small_pictures`, null or not; 1.6.1 never. */
internal fun muFrom(answer: JsonElement): MediaUnderstanding =
    answer.decode<MediaUnderstanding>().copy(current = (answer as? JsonObject)?.containsKey("small_pictures") == true)

/** A search hit (GET /api/media/search `items`). */
@Serializable
internal data class MediaHit(
    val id: Long? = null,
    val library_id: String = "",
    val path: String = "",
    val name: String? = null,
    val kind: String? = null,
    val analysed: Boolean? = null,
    val state: String? = null,
    val taken_at: String? = null,
    val date_from: String? = null,
    val might_show: String? = null,
    val tags: List<String> = emptyList(),
    val text: String? = null,
    val place: String? = null,
    val at_s: Double? = null,
)

/** A person's photo or video (GET /api/faces/people/{id}/items `items`). */
@Serializable
internal data class PersonItem(
    val item_id: Long = 0,
    val library_id: String = "",
    val rel_path: String = "",
    val kind: String? = null,
    val taken_at: String? = null,
    val moments: List<Double> = emptyList(),
    val confirmed: Boolean? = null,
)

/** One file in a Pictures folder (GET /api/files/browse `entries`). */
@Serializable
internal data class FolderEntry(
    val name: String = "",
    val rel: String = "",
    val is_dir: Boolean = false,
    val size: Long? = null,
    val mtime: Double? = null,
    val kind: String = "other",
)

@Serializable
internal data class FacesStatus(
    val enabled: Boolean = false,
    val models_ready: Boolean = false,
    val fetch_error: String? = null,
)

@Serializable
internal data class FacePerson(
    val id: Long = 0,
    val name: String = "",
    val faces: Int = 0,
    val confirmed: Int = 0,
    val group_id: Long? = null,
    /** What forgetting them would also remove (a merge of the last day). */
    val merged_warning: String? = null,
)

@Serializable
internal data class FaceGroupRow(val group_id: Long = 0, val hidden: Boolean = false, val faces: Int = 0)

@Serializable
internal data class FacesOverview(
    val people: List<FacePerson> = emptyList(),
    val groups: List<FaceGroupRow> = emptyList(),
    val shown_min_faces: Int = 3,
)

@Serializable
internal data class FaceRow(
    val face_id: Long = 0,
    val item_id: Long? = null,
    val library_id: String = "",
    val rel_path: String = "",
    val kind: String? = null,
    val at_s: Double? = null,
    val end_s: Double? = null,
    val box: List<Double> = emptyList(),
    val group_id: Long? = null,
    val person_id: Long? = null,
    val confirmed: Boolean = false,
    val suggested: Boolean = false,
)

@Serializable
internal data class FaceGroup(
    val group_id: Long = 0,
    val person_id: Long? = null,
    val hidden: Boolean = false,
    val faces: List<FaceRow> = emptyList(),
)

/** The answer to naming a group: who it is now. */
@Serializable
internal data class NamedGroup(val person_id: Long? = null)

@Serializable
internal data class HouseholdPerson(val id: Long = 0, val name: String = "")

@Serializable
internal data class DetailsUnderstanding(
    val on: Boolean = false,
    val faces_shown: Boolean = false,
    val places_shown: Boolean = false,
)

@Serializable
internal data class DetailsAnalysis(
    val state: String? = null,
    val stage: String? = null,
    val error_code: String? = null,
    val analysed_at: String? = null,
    val vision_model: String? = null,
)

@Serializable
internal data class DetailsFace(
    val person_id: Long? = null,
    val name: String? = null,
    val confirmed: Boolean = false,
    val group_id: Long? = null,
    val hidden: Boolean = false,
    val at_s: Double? = null,
)

@Serializable
internal data class DetailsFrame(
    val at_s: Double = 0.0,
    val might_show: String? = null,
    val tags: List<String> = emptyList(),
    val text: String? = null,
)

@Serializable
internal data class DetailsLine(val start_s: Double = 0.0, val end_s: Double? = null, val text: String = "")

@Serializable
internal data class DetailsPage(val more: Boolean = false, val next: Int? = null)

@Serializable
internal data class DetailsSummary(val text: String? = null, val suggested_title: String? = null)

/** GET /api/media/items/{id}/details. */
@Serializable
internal data class MediaDetails(
    val id: Long? = null,
    val kind: String? = null,
    val name: String? = null,
    val folder: String? = null,
    val library_id: String? = null,
    val library: String? = null,
    val path: String? = null,
    @Serializable(with = com.domovoi.app.net.LenientSize::class) val size_bytes: Long? = null,
    val duration_s: Double? = null,
    val taken_at: String? = null,
    val date_from: String? = null,
    val missing: Boolean = false,
    val understanding: DetailsUnderstanding = DetailsUnderstanding(),
    val analysis: DetailsAnalysis = DetailsAnalysis(),
    val might_show: String? = null,
    val tags: List<String> = emptyList(),
    val text: String? = null,
    val text_cut: Boolean = false,
    val place: String? = null,
    val faces: List<DetailsFace>? = null,
    val frames: List<DetailsFrame> = emptyList(),
    val frames_page: DetailsPage? = null,
    val transcript: List<DetailsLine> = emptyList(),
    val transcript_page: DetailsPage? = null,
    val summary: DetailsSummary? = null,
    // Photos organizing (1.6.0): the caller's own heart, whether this phone
    // may heart it or add it to an album, who liked it (left out on a shared
    // screen), the albums it is in that the caller may see, and whether
    // More like this is on offer.
    val favorite: Boolean = false,
    val can_like: Boolean = false,
    val can_organize: Boolean = false,
    val liked_by: List<LikedBy>? = null,
    val albums: List<AlbumRef> = emptyList(),
    val similar: Boolean = false,
)

// ─── one tile, whatever list it came from ────────────────────────────────

/**
 * A photo or video as a tile and its details: from a search hit, a
 * person's item, or a file in a folder. [id] is its catalogue id, null for
 * a folder's file (its details are then found by library and path).
 */
internal data class PhotoItem(
    val key: String,
    val id: Long?,
    val libraryId: String,
    val path: String,
    val name: String,
    val video: Boolean,
    val takenAt: String? = null,
    val dateFrom: String? = null,
    val mightShow: String? = null,
    val tags: List<String> = emptyList(),
    val text: String? = null,
    val analysed: Boolean = true,
    val state: String? = null,
    /** Where a video opens: the moment the search matched, or a person's first appearance. */
    val atS: Double? = null,
)

internal fun fileName(path: String): String = path.trimEnd('/').substringAfterLast('/')

/** The dashboard's photosFromHit. */
internal fun MediaHit.toItem(): PhotoItem = PhotoItem(
    key = "i${id ?: "$library_id/$path"}",
    id = id,
    libraryId = library_id,
    path = path,
    name = name?.takeIf { it.isNotBlank() } ?: fileName(path),
    video = kind == "video",
    takenAt = taken_at,
    dateFrom = date_from,
    mightShow = might_show?.takeIf { it.isNotBlank() },
    tags = tags,
    text = text?.takeIf { it.isNotBlank() },
    analysed = analysed != false,
    state = state,
    atS = at_s,
)

/** The dashboard's photosFromPersonItem. */
internal fun PersonItem.toItem(): PhotoItem = PhotoItem(
    key = "i$item_id",
    id = item_id,
    libraryId = library_id,
    path = rel_path,
    name = fileName(rel_path),
    video = kind == "video",
    takenAt = taken_at,
    atS = moments.firstOrNull(),
)

/** A folder's file: found by its library and path. */
internal fun FolderEntry.toItem(libraryId: String): PhotoItem = PhotoItem(
    key = "f$libraryId/$rel",
    id = null,
    libraryId = libraryId,
    path = rel,
    name = name.ifBlank { fileName(rel) },
    video = kind == "video",
)

/** Whether Folders lists this entry: a folder or a photo (videos are on the Videos screen). */
internal fun FolderEntry.inFolder(): Boolean = is_dir || kind == "image"

/** A list for Photos: a video the server sends anyway is left off (photos.jsx). */
internal fun List<MediaHit>.photosOnly(): List<MediaHit> = filter { it.kind != "video" }

// ─── words ───────────────────────────────────────────────────────────────

/** What the runner's state means, in words (PHOTOS_STATES). */
internal fun stateWords(state: String?): String = when (state) {
    "pending" -> "waiting to be looked at"
    "running" -> "being looked at now"
    "done" -> "looked at"
    "failed" -> "couldn’t be read"
    "skipped" -> "skipped"
    null -> "unknown"
    else -> state
}

/**
 * Why a look at a photo or video stopped, in words (the runner's codes:
 * domovoi/media_understanding/runner.py, photos.py, videos.py, faces.py),
 * for the "State" line; null for a code that says nothing the state
 * doesn't ("media-failed" is "couldn’t be read" already) or one this build
 * doesn't know: a code is never shown as it is (Testing).
 */
internal fun errorWords(code: String?): String? = when (code) {
    "media-interrupted" -> "it was interrupted"
    "media-missing" -> "the file wasn’t there"
    "ai-off" -> "AI is off"
    "photo-unreadable", "video-unreadable", "faces-photo-unreadable" -> "the file couldn’t be opened"
    "photo-too-large", "faces-photo-too-large", "video-too-big" -> "it’s too large"
    "vision-model-missing" -> "the picture model isn’t installed"
    "vision-model-not-local" -> "the picture model isn’t on this server"
    "video-no-tools" -> "the video tools aren’t installed"
    "video-no-picture" -> "the video has no picture"
    "video-format-unsupported", "faces-format-unsupported" -> "its format can’t be read"
    "stt-off" -> "speech to text is off"
    "faces-off" -> "faces are off"
    "faces-models-missing" -> "the faces model isn’t installed"
    else -> null
}

/** The "State" line: "couldn’t be read", "being looked at now (frames)",
 *  "skipped · AI is off". */
internal fun stateLine(state: String?, stage: String?, errorCode: String?): String =
    stateWords(state) + (if (state == "running" && stage != null) " ($stage)" else "") +
        (errorWords(errorCode)?.let { " · $it" } ?: "")

internal const val MIGHT_BE_WRONG_ONE = "A description is a computer’s guess at what a picture shows, and is sometimes wrong."
internal const val PHOTOS_SETTINGS_WHERE = "Settings → Chat & AI → Photos and videos, on the dashboard"
internal const val SEARCH_HINT = "dog at the beach, christmas 2023, snow last winter"

internal fun mightShow(text: String): String = "Might show: $text"

/** The photos' totals (photosTotals): photos only, as this screen lists them. */
internal fun totals(mu: MediaUnderstanding?): MuKind = mu?.progress?.photos ?: MuKind()

private val COUNT = java.text.NumberFormat.getIntegerInstance(Locale.US)

internal fun count(n: Int): String = COUNT.format(n)

/** The line above the timeline (PhotosProgressLine); null: nothing to say. */
internal fun progressLine(mu: MediaUnderstanding?, admin: Boolean): String? {
    val s = mu?.settings ?: return null
    if (!s.enabled) {
        return "Understanding is off: these are listed by date, and found by their file names. " +
            if (admin) "Turn it on in $PHOTOS_SETTINGS_WHERE." else "An admin turns it on in Settings."
    }
    val t = totals(mu)
    if (t.left == 0) return null
    return "${if (t.done == 0) "None" else count(t.done)} of ${count(t.total)} looked at so far. " +
        "Search by what is in them, descriptions, places and people fill in as Domovoi looks at the rest, " +
        "at night and when the house is quiet."
}

/** Why there is nothing to list yet (PhotosNotReady): title and line. */
internal fun notReady(mu: MediaUnderstanding, admin: Boolean): Pair<String, String> =
    if (!mu.settings.enabled) {
        "no photos found yet" to
            "Domovoi looks through Pictures and the other media folders every hour and lists your photos here by date. " +
            "Videos are on the Videos page. " +
            "Understanding photos and videos is off, so it doesn’t search by what is in them; " +
            "${if (admin) "turn it on" else "an admin turns it on"} in Settings. Files shows the folders as they are."
    } else {
        "no photos found yet" to
            "Domovoi looks through Pictures and the other media folders every hour (Rescan in Settings " +
            "looks now), and lists them here as it finds them. Videos are on the Videos page; " +
            "Files shows the folders as they are."
    }

/** The empty grid's words (the dashboard's): a search that found nothing, or no photos at all. */
internal fun emptyGrid(searched: Boolean): Pair<String, String> =
    if (searched) "nothing found" to "Try other words, or a time like “last summer” or “2023”."
    else "no photos yet" to "Put them in the Pictures library. Videos are on the Videos page."

// ─── the timeline ────────────────────────────────────────────────────────

private val MONTH = DateTimeFormatter.ofPattern("MMMM yyyy", Locale.US)
private val DAY = DateTimeFormatter.ofLocalizedDate(FormatStyle.MEDIUM).withLocale(Locale.US)
private val WHEN = DateTimeFormatter.ofLocalizedDateTime(FormatStyle.MEDIUM, FormatStyle.SHORT).withLocale(Locale.US)

/** The month a photo belongs to on the timeline, in this phone's zone; null: no date. */
internal fun monthOf(iso: String?, zone: ZoneId = ZoneId.systemDefault()): YearMonth? =
    parseInstant(iso)?.atZone(zone)?.let { YearMonth.from(it) }

internal fun monthLabel(m: YearMonth?): String = m?.format(MONTH) ?: "no date"

internal fun dayLabel(iso: String?, zone: ZoneId = ZoneId.systemDefault()): String =
    parseInstant(iso)?.atZone(zone)?.format(DAY).orEmpty()

internal fun whenLabel(iso: String?, zone: ZoneId = ZoneId.systemDefault()): String =
    parseInstant(iso)?.atZone(zone)?.format(WHEN).orEmpty()

/** A run of the timeline under one month heading. */
internal data class MonthRun(val month: YearMonth?, val items: List<PhotoItem>)

/**
 * The timeline's months: [items] (newest first, as the catalogue lists them)
 * cut where the month changes. A search lists by how well each matched, not
 * by date, so its hits are one run with no heading ([byMonth] false).
 */
internal fun monthRuns(items: List<PhotoItem>, byMonth: Boolean, zone: ZoneId = ZoneId.systemDefault()): List<MonthRun> {
    if (!byMonth) return if (items.isEmpty()) emptyList() else listOf(MonthRun(null, items))
    val out = mutableListOf<MonthRun>()
    var cur: YearMonth? = null
    var run = mutableListOf<PhotoItem>()
    var started = false
    for (it in items) {
        val m = monthOf(it.takenAt, zone)
        if (started && m != cur) {
            out += MonthRun(cur, run)
            run = mutableListOf()
        }
        cur = m
        started = true
        run += it
    }
    if (run.isNotEmpty()) out += MonthRun(cur, run)
    return out
}

// ─── routes ──────────────────────────────────────────────────────────────

/** A query value, encoded (java.net, so the JVM tests see the real thing). */
private fun enc(s: String): String = java.net.URLEncoder.encode(s, "UTF-8").replace("+", "%20")

/** The search, photos only. */
internal fun searchPath(query: String): String =
    "/api/media/search?q=" + enc(query.trim().take(PHOTOS_QUERY_MAX)) + "&kind=$PHOTOS_KIND"

/** A tile's picture: a photo's thumbnail at [size] (s, m, l, xl), a video's poster. */
internal fun thumbPath(libraryId: String, path: String, video: Boolean, size: String = "m"): String =
    if (video) "/api/videos/poster?library_id=${enc(libraryId)}&path=${enc(path)}"
    else "/api/images/thumb?library_id=${enc(libraryId)}&path=${enc(path)}&size=$size"

internal fun streamPath(libraryId: String, path: String): String =
    "/api/videos/stream?library_id=${enc(libraryId)}&path=${enc(path)}"

/** The details route: by catalogue id, or by library and path. */
internal fun detailsPath(item: PhotoItem): String =
    item.id?.let { "/api/media/items/$it/details" }
        ?: "/api/media/items/details?library_id=${enc(item.libraryId)}&path=${enc(item.path)}"

/** The details route with a page of frames or of what is said after [base]'s first. */
internal fun morePath(base: String, frames: Boolean, from: Int): String =
    base + (if ('?' in base) "&" else "?") + (if (frames) "frames_from=$from" else "segments_from=$from")

internal fun folderPath(path: String, deviceId: String): String =
    "/api/files/browse?library_id=${enc(PICTURES_LIBRARY)}&path=${enc(path)}&device_id=${enc(deviceId)}&sort=newest"

// ─── the thumbnail worker's "ready" push ─────────────────────────────────

/**
 * The thumbnail a tile waits for, in the words of `media_thumbs.ready`
 * (the dashboard's mediaThumbIdent): a picture not made yet answers 204,
 * and the push names it once it is saved.
 */
internal fun thumbIdent(libraryId: String, path: String, video: Boolean, size: String = "m"): String =
    listOf(if (video) "poster" else "thumb", libraryId, path, if (video) "" else size).joinToString("\n")

/** The thumbnails one `media_thumbs.ready` push names. */
internal fun readyIdents(payload: JsonElement?): List<String> {
    val items = ((payload as? JsonObject)?.get("items") as? JsonArray) ?: return emptyList()
    return items.mapNotNull { e ->
        val o = e as? JsonObject ?: return@mapNotNull null
        fun s(k: String) = (o[k] as? JsonPrimitive)?.contentOrNull.orEmpty()
        val kind = s("kind").takeIf { it == "thumb" || it == "poster" || it == "face" } ?: return@mapNotNull null
        listOf(kind, s("library_id"), s("path"), if (kind == "thumb") s("size").ifBlank { "m" } else "").joinToString("\n")
    }
}

// ─── faces ───────────────────────────────────────────────────────────────

/**
 * For a house without the face-picture route ([MediaUnderstanding.current]):
 * where one face sits in its photo's thumbnail, with a margin around it
 * (FacesCrop): the picture is drawn [scaleX] × [scaleY] times the tile,
 * moved left and up by [offsetX] and [offsetY] of the tile.
 */
internal data class FaceCrop(val scaleX: Double, val scaleY: Double, val offsetX: Double, val offsetY: Double)

internal fun faceCrop(box: List<Double>): FaceCrop {
    val b = if (box.size == 4) box else listOf(0.0, 0.0, 1.0, 1.0)
    val pad = 0.35
    val w = minOf(1.0, b[2] * (1 + 2 * pad))
    val h = minOf(1.0, b[3] * (1 + 2 * pad))
    val x = maxOf(0.0, minOf(1 - w, b[0] - b[2] * pad))
    val y = maxOf(0.0, minOf(1 - h, b[1] - b[3] * pad))
    val sx = 1 / w.coerceAtLeast(0.01)
    val sy = 1 / h.coerceAtLeast(0.01)
    return FaceCrop(sx, sy, x * sx, y * sy)
}

/** [faceCrop] in the pixels of a [width] x [height] thumbnail: left, top,
 *  width, height, always inside it. */
internal fun faceRegion(box: List<Double>, width: Int, height: Int): IntArray {
    val c = faceCrop(box)
    val w = (width / c.scaleX).toInt().coerceIn(1, width)
    val h = (height / c.scaleY).toInt().coerceIn(1, height)
    val x = (c.offsetX / c.scaleX * width).toInt().coerceIn(0, width - w)
    val y = (c.offsetY / c.scaleY * height).toInt().coerceIn(0, height - h)
    return intArrayOf(x, y, w, h)
}

/** A face's line under it: its file, and in a video when they appear (facesSpan). */
internal fun faceLabel(f: FaceRow): String {
    val name = fileName(f.rel_path)
    val at = f.at_s ?: return name
    val end = f.end_s
    val span = if (end != null && end - at >= 1) "${fmt(at)}–${fmt(end)}" else fmt(at)
    return "$name · $span"
}

private fun fmt(s: Double): String = com.domovoi.app.ui.components.fmtDur(s)

/** "12 faces", "1 face": a count with its word, the singular for one. */
internal fun faces(n: Int): String = "${count(n)} ${if (n == 1) "face" else "faces"}"

/** "12 faces · 3 to check". */
internal fun personLine(p: FacePerson): String =
    faces(p.faces) + if (p.faces > p.confirmed) " · ${count(p.faces - p.confirmed)} to check" else ""

/** A face in the details: the person, a suggestion, or a group nobody named. */
internal fun detailsFaceLabel(f: DetailsFace): String = when {
    !f.name.isNullOrBlank() -> f.name + if (f.confirmed) "" else " (suggested)"
    f.hidden -> "a hidden group"
    else -> "someone not named yet"
}

/**
 * Naming a group: an existing person by the name typed (case and spaces
 * ignored), else a new name (FacesNameForm). Null: nothing typed.
 */
internal fun nameBody(typed: String, people: List<HouseholdPerson>): JsonObject? {
    val n = typed.trim()
    if (n.isEmpty()) return null
    val hit = people.firstOrNull { it.name.trim().equals(n, ignoreCase = true) }
    return JsonObject(if (hit != null) mapOf("person_id" to JsonPrimitive(hit.id)) else mapOf("name" to JsonPrimitive(n)))
}

/**
 * Whether "Forget my face" is offered on a person's page: an admin, or this
 * phone when it is that person's (the server checks the rest: the claim's
 * age and key). Never on a shared screen, where faces aren't shown at all.
 */
internal fun offersForget(admin: Boolean, ownerPersonId: Long?, personId: Long, shared: Boolean): Boolean =
    !shared && (admin || ownerPersonId == personId)

/** The forget confirmation's words (FacesPerson). */
internal fun forgetTitle(mine: Boolean, name: String): String = if (mine) "Forget my face?" else "Forget $name’s face?"

internal fun forgetBody(name: String, mergedWarning: String? = null): String =
    "This deletes every saved face of $name and the groups they are in, and keeps a face pattern tied to nobody, " +
        "so new photos of them aren’t grouped or suggested again.\n\n" +
        "It’s permanent: $name stays forgotten even if faces are later turned off and on again " +
        "(turning faces off keeps the forget list).\n\n" +
        "Their photos and videos stay, and so does $name in People (voice, memories).\n\n" +
        (mergedWarning?.let { "$it\n\n" } ?: "") +
        "Faces filed under $name are forgotten, including any of someone else’s put together with them. " +
        "Faces that look very like theirs are removed too, which can include a close relative’s.\n\n" +
        "This can’t be undone."

/** A refusal's own words: the server's `detail`, else the failure text. */
internal fun refusalDetail(body: String?): String? = runCatching {
    ((DomovoiJson.parseToJsonElement(body.orEmpty()) as? JsonObject)?.get("detail") as? JsonPrimitive)?.contentOrNull
}.getOrNull()
