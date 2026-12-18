package com.domovoi.app.ui.screens.files

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.Transient

/**
 * Shapes returned by the web backend's generic Files surface
 * (web/backend/api/files.py). The client only ever sends a [FileLibrary.id]
 * plus a RELATIVE path; the absolute root is held server-side and never
 * serialized — see files_security.MediaLibrary.public().
 *
 * Everything is nullable-with-defaults: the backend evolves, and unknown keys
 * are ignored by DomovoiJson.
 */

/** One browsable root (core media dir, plugin library, or removable drive).
 *  Mirrors MediaLibrary.public(). */
@Serializable
data class FileLibrary(
    val id: String = "",
    val label: String = "",
    val kind: String = "",                  // "core" | "plugin" | "removable"
    val icon: String = "",                  // lucide glyph name (per-library)
    @SerialName("kind_icon") val kindIcon: String = "",
    val owner: String? = null,              // null (core) | plugin slug | drive device
    val importable: Boolean = false,        // may be an import DESTINATION
    val editable: Boolean = false,          // upload/delete allowed inside
    @SerialName("doc_editing") val docEditing: Boolean = false,
    @SerialName("reindex_kind") val reindexKind: String? = null,
    val present: Boolean = true,            // removable: false = ejected/absent
)

@Serializable
data class LibrariesResponse(
    val libraries: List<FileLibrary> = emptyList(),
)

/** One directory entry. `kind` ∈ folder|audio|doc-office|doc-text|image|pdf|other.
 *  `mtime` is unix SECONDS (a float), not an ISO string. `locked_by` is only
 *  meaningful for core:documents rows (editor lock). */
@Serializable
data class FileEntry(
    val name: String = "",
    val rel: String = "",
    @SerialName("is_dir") val isDir: Boolean = false,
    @Serializable(with = com.domovoi.app.net.LenientSize::class) val size: Long? = null,
    val mtime: Double? = null,
    val kind: String = "other",
    @SerialName("locked_by") val lockedBy: String? = null,
    /** 1.6.0: the friend house this file came from (it is marked as
     *  received: "Make my own copy", never "Send to a friend"), or null. */
    @SerialName("from_friend") val fromFriend: String? = null,
    /** Its flag (program, locked, nested, old_office), or null. */
    val flag: String? = null,
    /** Its program flag's line ("A program: …"), or null. */
    @SerialName("flag_text") val flagText: String? = null,
)

/** A file marked as received from a friend house. The house's editors
 *  refuse it (409 `received_item`), so it is never edited here: it opens
 *  as its raw file, as the dashboard opens it. */
internal fun isReceived(e: FileEntry): Boolean = !e.isDir && !e.fromFriend.isNullOrBlank()

/** A received file the house flags as a program: "Open it anyway?" before
 *  it opens. */
internal fun asksBeforeOpening(e: FileEntry): Boolean = isReceived(e) && e.flag == RECEIVED_PROGRAM_FLAG

internal const val RECEIVED_PROGRAM_FLAG = "program"

/** The received badge's words (the web's FilesFromFriend): "From The
 *  Smiths"; null for this house's own files. The flag line is apart
 *  ([receivedFlag]): in the pill it was cut off (Testing). */
internal fun receivedBadge(e: FileEntry): String? {
    val from = e.fromFriend?.takeIf { it.isNotBlank() } ?: return null
    return com.domovoi.app.friendhouses.FhShareWords.from(from)
}

/** A received file's flag line ("Program: only open it if you expected
 *  it"), shown in bold under the badge, wrapping; null when none. */
internal fun receivedFlag(e: FileEntry): String? =
    e.flagText?.takeIf { receivedBadge(e) != null && it.isNotBlank() }

/** The line under a library in the picker: what kind of library it is,
 *  where that says something ("removable drive", "from a plugin"; nothing
 *  for the house's own), and "read-only". Never the bare `kind` code
 *  ("core" under every library, Testing). Null when there is nothing. */
internal fun libraryNote(lib: FileLibrary): String? = listOfNotNull(
    when (lib.kind) {
        "removable" -> "removable drive"
        "plugin" -> "from a plugin"
        else -> null
    },
    "read-only".takeIf { !lib.editable },
).joinToString(" · ").ifEmpty { null }

/** "Make my own copy" on a row: a received server file (not a folder), and
 *  only where this phone may write here (the web's `canWrite`). */
internal fun offersOwnCopy(e: FileEntry, onPhone: Boolean, canWrite: Boolean): Boolean =
    !onPhone && !e.isDir && !e.fromFriend.isNullOrBlank() && canWrite

@Serializable
data class FileBrowse(
    @SerialName("library_id") val libraryId: String = "",
    val path: String = "",                  // normalized rel of the listed dir ("" at root)
    val editable: Boolean = false,
    val importable: Boolean = false,
    @SerialName("doc_editing") val docEditing: Boolean = false,
    val breadcrumb: List<String> = emptyList(),
    val entries: List<FileEntry> = emptyList(),
    /** Whether THIS device may upload/move/import here. `editable` is the
     *  library's property; this is the device's — an admin can block a named
     *  device from writing (Settings → Phones & browsers → Files access on the web).
     *  Reads are never blocked, so a blocked device still sees the folder and
     *  is told why in [blockedReason]. Defaults to true for older servers. */
    val writable: Boolean = true,
    @SerialName("blocked_reason") val blockedReason: String? = null,
    /** Paging (web/backend/api/paging.py): [entries] is one page; [total]
     *  counts the entries matching the filter, [folderTotal] the whole
     *  folder. An older server answers with the whole folder and none of
     *  these, which reads as one complete page. */
    val total: Int? = null,
    @SerialName("folder_total") val folderTotal: Int? = null,
    @SerialName("has_more") val hasMore: Boolean = false,
    @SerialName("next_cursor") val nextCursor: String? = null,
    /** The path each [breadcrumb] segment leads to, when it is not simply the
     *  segments joined by "/" (the phone's photo albums, listed by id). Never
     *  sent by the server. */
    @Transient val crumbPaths: List<String>? = null,
    /** Show this listing as an image grid (a phone photo album). */
    @Transient val grid: Boolean = false,
)

/** Where deleting from the home server is, on a shared screen: it is admin
 *  on the server (the iPhone's FileStrings.deleteIsAnAdminJob, word for
 *  word). Signed out it is AdminDeleteWords.FILES_OR_PHONE; with admin held
 *  the rows offer Delete (filesDeleteLine). */
internal const val FILES_DELETE_ON_DASHBOARD =
    "deleting is on the dashboard — a phone can't sign in as an admin"
