package com.domovoi.app.ui.screens.photos

import kotlinx.serialization.Serializable
import java.time.YearMonth
import java.util.Locale

/*
 * Photos organizing (1.6.0, design note PHOTOS-ORGANIZE; the web's
 * photos_organize.jsx), over /api/photos (web/backend/api/photos_organize.py):
 *
 *   GET  /api/photos/timeline?month=YYYY-MM&cursor=         the Timeline (opaque cursor)
 *   GET  /api/photos/months                                 the month jump
 *   GET  /api/photos/favorites?person_id=&cursor=           Mine, or "Liked by X"
 *   GET  /api/photos/favorites/people                       who has liked something
 *   PUT|DELETE /api/photos/items/{id}/favorite              the heart (can_like)
 *   GET|POST /api/photos/albums                             albums (can_create, can_make_private)
 *   GET|PATCH|DELETE /api/photos/albums/{id}                one album (can_edit)
 *   POST|DELETE /api/photos/albums/{id}/items {item_ids}    add, take out (can_change_items)
 *   GET  /api/photos/places, /places/items?name=|at_home=true|no_town=true
 *   GET  /api/photos/memories?year=                         "On this day"
 *   GET  /api/photos/items/{id}/similar?cursor=             More like this
 *   GET  /api/photos/settings                               memories_on_home
 *
 * The server decides every permission and says so in each answer
 * (can_create, can_change_items, can_edit, can_make_private, can_like,
 * can_organize): a shared screen or a phone that isn't anyone's gets them
 * false. The phone shows a control only when its flag is true, and leaves
 * it out (never greys it out) otherwise.
 *
 * Photos only (owner, 2026-12-06): these lists take no kind and answer with
 * photos only. A video's details say can_like and can_organize false;
 * hearting one answers 422 "Only photos can be hearted" and adding one to an
 * album 422 "Only photos go in albums", shown as the server says it.
 */

/** The exact words for a private album (the owner's). */
internal const val PRIVATE_ALBUM_LABEL = "Only me (the photos stay in Pictures for everyone)"
internal const val HOUSEHOLD_ALBUM_LABEL = "Everyone at home"

/** More like this: a page, and the most it ever shows. */
internal const val SIMILAR_PAGE = 30
internal const val SIMILAR_CAPPED = "That’s the 300 closest."

/** The longest album name the server takes. */
internal const val ALBUM_NAME_MAX = 80

// ─── wire models ─────────────────────────────────────────────────────────

/** GET /api/photos/months `months`. */
@Serializable
internal data class PhotoMonth(val year: Int = 0, val month: Int = 0, val count: Int = 0) {
    val yearMonth: YearMonth? get() = runCatching { YearMonth.of(year, month) }.getOrNull()
}

@Serializable
internal data class PhotoMonths(val months: List<PhotoMonth> = emptyList())

/** GET /api/photos/favorites/people. [me]: this phone's person, null when it is nobody's. */
@Serializable
internal data class FavoritePerson(val id: Long = 0, val name: String = "", val count: Int = 0)

@Serializable
internal data class FavoritePeople(val people: List<FavoritePerson> = emptyList(), val me: Long? = null)

/** An album's cover, or a town's: always a photo. */
@Serializable
internal data class PhotoCover(val id: Long = 0, val library_id: String = "", val path: String = "")

/** One album (GET /api/photos/albums `albums`, an album page's `album`). */
@Serializable
internal data class PhotoAlbum(
    val id: Long = 0,
    val name: String = "",
    val private: Boolean = false,
    val count: Int = 0,
    val can_edit: Boolean = false,
    val can_change_items: Boolean = false,
    val mine: Boolean = false,
    val cover: PhotoCover? = null,
    /** 1.6.0: the friend house whose album this one follows (its photos
     *  come from them), or null. */
    val follows: AlbumFollows? = null,
    /** 1.6.0: the friend houses it is shared with, by name. */
    val shared_with: List<String> = emptyList(),
)

/** An album that follows a friend house's (FRIEND-SHARES 1.1): who, and
 *  what they call it. Another house's words: plain text. */
@Serializable
internal data class AlbumFollows(val friend_name: String = "", val their_title: String? = null)

/** A photo received from a friend house (items/{id}/albums `received`):
 *  from whom, and whether this phone may "Make my own copy". */
@Serializable
internal data class ReceivedPhoto(val friend_name: String = "", val can_copy: Boolean = false)

@Serializable
internal data class PhotoAlbums(
    val albums: List<PhotoAlbum> = emptyList(),
    val can_create: Boolean = false,
    val can_make_private: Boolean = false,
)

/** An album a photo is in (details' `albums`). */
@Serializable
internal data class AlbumRef(val id: Long = 0, val name: String = "", val private: Boolean = false)

/** Someone who liked a photo (details' `liked_by`). */
@Serializable
internal data class LikedBy(val id: Long = 0, val name: String = "")

/** PUT / DELETE /api/photos/items/{id}/favorite. */
@Serializable
internal data class FavoriteAnswer(val id: Long = 0, val favorite: Boolean = false, val liked_by: List<LikedBy>? = null)

/** GET /api/photos/items/{id}/albums. */
@Serializable
internal data class ItemAlbums(val id: Long = 0, val albums: List<AlbumRef> = emptyList(), val received: ReceivedPhoto? = null)

@Serializable
internal data class PlaceTown(val name: String = "", val count: Int = 0, val cover: PhotoCover? = null)

@Serializable
internal data class PlaceCount(val count: Int = 0)

/** GET /api/photos/places. */
@Serializable
internal data class PhotoPlaces(
    val places: List<PlaceTown> = emptyList(),
    val at_home: PlaceCount? = null,
    val no_town: Int = 0,
)

/** One year of "On this day". */
@Serializable
internal data class MemoryGroup(
    val year: Int = 0,
    val years_ago: Int = 0,
    val count: Int = 0,
    val title: String = "",
    val items: List<MediaHit> = emptyList(),
)

@Serializable
internal data class PhotoMemories(val date: String? = null, val groups: List<MemoryGroup> = emptyList())

/** GET /api/photos/settings. */
@Serializable
internal data class PhotosSettings(val memories_on_home: Boolean = false)

// ─── tabs ────────────────────────────────────────────────────────────────

/** Photos' tabs, in the owner's order. */
internal enum class PhotosTab(val label: String) {
    Timeline("timeline"),
    Favorites("favorites"),
    Albums("albums"),
    Folders("folders"),
    People("people"),
    Places("places"),
}

/**
 * Which tabs show. Favorites (who liked what) and Places never on a shared
 * screen; Places only while photo locations are on; People (the faces, a tab
 * inside Photos since 2026-12-06) only while faces are shown ([facesShown]).
 */
internal fun photosTabs(facesOn: Boolean, shared: Boolean, placesOn: Boolean = false): List<PhotosTab> =
    PhotosTab.entries.filter {
        when (it) {
            PhotosTab.Favorites -> !shared
            PhotosTab.People -> facesOn && !shared
            PhotosTab.Places -> placesOn && !shared
            else -> true
        }
    }

/**
 * The People tab and the faces pages: only while "Recognize faces" is on as
 * the server says (/api/faces/status `enabled`; a refusal, which is what a
 * guest gets, or no answer yet is null: hidden), never on a shared screen.
 * The web's rule (PhotosPage, useFacesPage).
 */
internal fun facesShown(facesEnabled: Boolean?, shared: Boolean): Boolean = facesEnabled == true && !shared

// ─── routes ──────────────────────────────────────────────────────────────

private fun enc(s: String): String = java.net.URLEncoder.encode(s, "UTF-8").replace("+", "%20")

private fun query(vararg parts: Pair<String, String?>): String =
    parts.filter { it.second != null }.joinToString("&") { "${it.first}=${it.second}" }.let { if (it.isEmpty()) "" else "?$it" }

internal fun monthParam(m: YearMonth): String = String.format(Locale.US, "%04d-%02d", m.year, m.monthValue)

/** The Timeline, from the end of [month] when one is picked (the paging adds the cursor). */
internal fun timelinePath(month: YearMonth?, sort: PhotosSort = PhotosSort.Newest): String =
    "/api/photos/timeline" + query(
        "month" to month?.let(::monthParam),
        "sort" to PhotosSort.Oldest.key.takeIf { sort == PhotosSort.Oldest },
    )

internal const val MONTHS_PATH = "/api/photos/months"

/** One person's hearts; the caller's own when [personId] is null. */
internal fun favoritesPath(personId: Long?): String =
    "/api/photos/favorites" + query("person_id" to personId?.toString())

internal fun albumPath(id: Long): String = "/api/photos/albums/$id"

internal fun albumItemsPath(id: Long): String = "/api/photos/albums/$id/items"

internal fun favoritePath(itemId: Long): String = "/api/photos/items/$itemId/favorite"

internal fun itemAlbumsPath(itemId: Long): String = "/api/photos/items/$itemId/albums"

internal fun similarPath(itemId: Long): String = "/api/photos/items/$itemId/similar"

internal fun memoriesPath(year: Int?): String = "/api/photos/memories" + query("year" to year?.toString())

/** A place's page: a town by name, "At home", or "No town found". */
internal sealed interface PlaceKey {
    data class Town(val name: String) : PlaceKey
    data object AtHome : PlaceKey
    data object NoTown : PlaceKey

    /** As kept in saved state: "home", "none", or "town:<name>". */
    fun saved(): String = when (this) {
        AtHome -> "home"
        NoTown -> "none"
        is Town -> "town:$name"
    }

    companion object {
        fun of(saved: String?): PlaceKey? = when {
            saved == null -> null
            saved == "home" -> AtHome
            saved == "none" -> NoTown
            saved.startsWith("town:") -> Town(saved.removePrefix("town:"))
            else -> null
        }
    }
}

internal fun placeItemsPath(key: PlaceKey): String = "/api/photos/places/items?" + when (key) {
    is PlaceKey.Town -> "name=" + enc(key.name)
    PlaceKey.AtHome -> "at_home=true"
    PlaceKey.NoTown -> "no_town=true"
}

internal fun placeTitle(key: PlaceKey): String = when (key) {
    is PlaceKey.Town -> key.name
    PlaceKey.AtHome -> "At home"
    PlaceKey.NoTown -> "No town found"
}

/** A cover as a tile's picture: a photo's thumbnail. */
internal fun PhotoCover.toItem(): PhotoItem = PhotoItem(
    key = "c$id", id = id, libraryId = library_id, path = path, name = fileName(path), video = false,
)

// ─── words ───────────────────────────────────────────────────────────────

/** "12 photos", "1 photo". */
internal fun photosCount(n: Int): String = "${count(n)} ${if (n == 1) "photo" else "photos"}"

/** An album's line under its name; "From <friend>" only when the name
 *  doesn't say it already (an arrived album is named "From The Smiths"). */
internal fun albumLine(a: PhotoAlbum): String {
    val from = a.follows?.let { com.domovoi.app.friendhouses.FhShareWords.from(it.friend_name) }
        ?.takeIf { !a.name.trim().startsWith(it, ignoreCase = true) }
    return photosCount(a.count) + (if (a.private) " · only me" else "") + (from?.let { " · $it" } ?: "")
}

/** An album that follows a friend's, on its page (the web's words):
 *  "Follows The Smiths’s album. The Smiths calls it Beach. Photos come
 *  from them." */
internal fun followsLine(f: AlbumFollows): String {
    val who = f.friend_name.ifBlank { "a friend house" }
    val calls = f.their_title?.takeIf { it.isNotBlank() }?.let { " $who calls it $it." } ?: ""
    return "Follows $who’s album.$calls Photos come from them."
}

/** Under an album shared with friend houses (the iPhone's sharedWithLine). */
internal fun sharedWithLine(names: List<String>): String =
    "This album is shared with ${names.joinToString(", ")}. Photos you add go to their house. " +
        "Edits made after sharing go to friends only when you add them again."

/** Who sees the album, under its name on its page. */
internal fun albumWho(a: PhotoAlbum): String =
    if (a.private) "only you see this album; the photos stay in Pictures for everyone" else "everyone at home"

/** The month jump's words for a month: "July 2024 (312)". */
internal fun monthChoice(m: PhotoMonth): String =
    (m.yearMonth?.let(::monthLabel) ?: "${m.year}-${m.month}") + " (${count(m.count)})"

/** "Liked by Sam, Alex", or null when nobody (or a shared screen, where it is left out). */
internal fun likedByLine(liked: List<LikedBy>?): String? =
    liked?.takeIf { it.isNotEmpty() }?.joinToString(", ", prefix = "Liked by ") { it.name }

/** The heart's words. */
internal fun heartLabel(on: Boolean): String = if (on) "liked" else "like"

/** The Favorites chips: "Mine" first (only when this phone is someone's), then everyone else. */
internal fun favoriteChoices(doc: FavoritePeople): List<Pair<Long, String>> =
    listOfNotNull(doc.me?.let { it to "Mine" }) +
        doc.people.filter { it.id != doc.me }.map { it.id to "Liked by ${it.name}" }

/** Whose favorites show: the one picked, else this phone's person, else nobody yet. */
internal fun favoritesWho(picked: Long?, doc: FavoritePeople?): Long? = picked ?: doc?.me

/** The albums "Add to album" offers: the ones this phone may add to. */
internal fun albumsToAddTo(doc: PhotoAlbums?): List<PhotoAlbum> = doc?.albums.orEmpty().filter { it.can_change_items }

/** Under an album's name in "Add to album": that it is shared with friend houses (the album page's line), or null. */
internal fun addPickLine(a: PhotoAlbum): String? = a.shared_with.takeIf { it.isNotEmpty() }?.let(::sharedWithLine)

/** "Add this photo" / "Add 3 photos". */
internal fun addTitle(n: Int): String = if (n == 1) "Add this photo to an album" else "Add ${count(n)} photos to an album"

/** What an add or a take-out did, in words. */
internal fun addedLine(albumName: String): String = "added to $albumName"
internal fun removedLine(n: Int, albumName: String): String = "${count(n)} taken out of $albumName"

internal const val DELETE_ALBUM_BODY = "Only the album goes. The photos stay in Pictures and in their other albums."
internal fun deleteAlbumTitle(name: String): String = "Delete the album “$name”?"

internal const val ALBUMS_EMPTY_TITLE = "no albums yet"
internal const val ALBUMS_EMPTY_LINE =
    "An album is a hand-picked set of photos. It lives in Domovoi only: your files aren’t moved or changed, and a photo can be in many albums."
internal const val ALBUM_EMPTY_TITLE = "nothing in this album yet"
internal const val ALBUM_EMPTY_CAN_ADD = "Open a photo and choose Add to album, or Select several on the Timeline."
internal const val ALBUM_GONE_TITLE = "no such album"
internal const val ALBUM_GONE_LINE = "It may have been deleted, or it’s someone else’s."

internal const val FAVORITES_PICK_TITLE = "pick someone"
internal const val FAVORITES_PICK_LINE =
    "Each person has their own favorites. This phone isn’t anyone’s yet, so it can show what others liked but can’t heart photos."
internal const val FAVORITES_MINE_EMPTY_TITLE = "no favorites yet"
internal const val FAVORITES_MINE_EMPTY_LINE =
    "Open a photo and tap the heart. Your favorites are yours; everyone at home can see what you liked."
internal fun favoritesTheirsEmpty(name: String?): String = "nothing liked by ${name ?: "them"} yet"

internal const val PLACES_OFF_TITLE = "places aren’t on"
internal const val PLACES_OFF_LINE = "An admin turns on Use photo locations in Settings → Photos and videos."
internal const val PLACES_EMPTY_TITLE = "no places yet"
internal const val PLACES_EMPTY_LINE = "Photos that say where they were taken show up here by town, as Domovoi reads them."

internal const val SIMILAR_TITLE = "More like this"
internal const val SIMILAR_EMPTY_TITLE = "nothing like it yet"
internal const val SIMILAR_EMPTY_LINE =
    "As Domovoi looks at more photos, ones that share what is in them, their album, people or place show up here."
internal const val SIMILAR_OFF_TITLE = "More like this isn’t on"

internal const val MEMORIES_TITLE = "On this day"

/** Whether More like this is offered for a photo: the server's `similar`, a photo (not a video), understanding on. */
internal fun offersSimilar(d: MediaDetails): Boolean = d.similar && d.kind != "video" && d.understanding.on && d.id != null

/** Whether a memory's "See all" is offered: there are more than the strip shows. */
internal fun memoryHasMore(g: MemoryGroup, shown: Int): Boolean = g.count > shown

/** The Home card: the admin's switch on, a paired phone (never a guest) and never a shared screen. */
internal fun memoriesOnHome(settings: PhotosSettings?, paired: Boolean, shared: Boolean): Boolean =
    paired && !shared && settings?.memories_on_home == true
