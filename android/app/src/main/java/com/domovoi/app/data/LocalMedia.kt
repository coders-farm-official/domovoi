package com.domovoi.app.data

import android.Manifest
import android.content.ContentUris
import android.content.Context
import android.content.pm.PackageManager
import android.database.Cursor
import android.net.Uri
import android.os.Build
import android.provider.MediaStore
import androidx.core.content.ContextCompat
import com.domovoi.app.backup.mediaReadPermissions
import com.domovoi.app.net.Page
import com.domovoi.app.net.PageRequest

/**
 * MediaStore queries for offline/local mode: the on-device music + video
 * libraries the app shows when no domovoi is connected. Files saved by the
 * download actions (Downloads/Domovoi via DownloadManager) are indexed by
 * MediaStore automatically, so they appear here with zero extra bookkeeping.
 */
data class LocalTrack(
    val id: Long,
    val title: String,
    val artist: String?,
    val album: String?,
    val durationSec: Double?,
    val uri: String,
    val albumArtUri: String?,
)

data class LocalVideo(
    val id: Long,
    val name: String,
    val durationSec: Double?,
    val sizeBytes: Long,
    val uri: String,
)

object LocalMedia {
    /** The runtime permission local browsing needs on this API level. */
    fun audioPermission(): String =
        if (Build.VERSION.SDK_INT >= 33) Manifest.permission.READ_MEDIA_AUDIO
        else Manifest.permission.READ_EXTERNAL_STORAGE

    fun videoPermission(): String =
        if (Build.VERSION.SDK_INT >= 33) Manifest.permission.READ_MEDIA_VIDEO
        else Manifest.permission.READ_EXTERNAL_STORAGE

    /**
     * Whether what [permission] guards can be read: it is held, or (photos and
     * videos on Android 14+) the person allowed only the ones they selected
     * (READ_MEDIA_VISUAL_USER_SELECTED, declared for phone backup), so
     * MediaStore lists just those.
     */
    fun hasPermission(context: Context, permission: String): Boolean =
        readable(Build.VERSION.SDK_INT, permission) { granted(context, it) }

    /** Readable only through the person's selection: [permission] itself is not
     *  held, so the screen keeps offering to ask for it. */
    fun onlySelected(context: Context, permission: String): Boolean =
        hasPermission(context, permission) && !granted(context, permission)

    private fun granted(context: Context, permission: String): Boolean =
        ContextCompat.checkSelfPermission(context, permission) == PackageManager.PERMISSION_GRANTED

    /**
     * [hasPermission]'s rule, pure (JVM-tested). The selection counts only when
     * neither READ_MEDIA_IMAGES nor READ_MEDIA_VIDEO is held: "allow all" for
     * one kind grants READ_MEDIA_VISUAL_USER_SELECTED too, and that says
     * nothing about the other kind.
     */
    internal fun readable(sdk: Int, permission: String, granted: (String) -> Boolean): Boolean {
        if (granted(permission)) return true
        if (!isVisual(permission) || sdk < 34 || !granted(Manifest.permission.READ_MEDIA_VISUAL_USER_SELECTED)) return false
        return !granted(Manifest.permission.READ_MEDIA_IMAGES) && !granted(Manifest.permission.READ_MEDIA_VIDEO)
    }

    /**
     * What to ask Android for when a screen needs [permission]. Photos and
     * videos are asked for together: Android shows them as one question, and
     * asking for one alone left the other looking empty.
     */
    internal fun permissionsToAsk(sdk: Int, permission: String): Array<String> =
        if (isVisual(permission)) mediaReadPermissions(sdk) else arrayOf(permission)

    private fun isVisual(permission: String): Boolean =
        permission == Manifest.permission.READ_MEDIA_IMAGES || permission == Manifest.permission.READ_MEDIA_VIDEO

    /**
     * One page of the phone's music, title order, [q] matching title, artist
     * or album. Read off MediaStore's cursor from [PageRequest.offset]: the
     * cursor keeps its rows in the provider's window, so only a page of
     * tracks is ever built here (owner decision 2026-10-11 — no list holds
     * everything at once).
     */
    fun pageTracks(context: Context, q: String, req: PageRequest): Page<LocalTrack> {
        val proj = arrayOf(
            MediaStore.Audio.Media._ID,
            MediaStore.Audio.Media.TITLE,
            MediaStore.Audio.Media.ARTIST,
            MediaStore.Audio.Media.ALBUM,
            MediaStore.Audio.Media.ALBUM_ID,
            MediaStore.Audio.Media.DURATION,
        )
        val needle = q.trim()
        val sel = "${MediaStore.Audio.Media.IS_MUSIC} != 0" + if (needle.isEmpty()) "" else
            " AND (${MediaStore.Audio.Media.TITLE} LIKE ? ESCAPE '\\' OR ${MediaStore.Audio.Media.ARTIST} LIKE ? ESCAPE '\\'" +
            " OR ${MediaStore.Audio.Media.ALBUM} LIKE ? ESCAPE '\\')"
        val args = if (needle.isEmpty()) null else Array(3) { "%" + likeEscape(needle) + "%" }
        return pageOf(
            context, MediaStore.Audio.Media.EXTERNAL_CONTENT_URI, proj, sel, args,
            "${MediaStore.Audio.Media.TITLE} COLLATE NOCASE ASC, ${MediaStore.Audio.Media._ID} ASC", req,
        ) { c ->
            val id = c.getLong(0)
            val albumId = c.getLong(4)
            LocalTrack(
                id = id,
                title = c.getString(1) ?: "unknown",
                artist = c.getString(2)?.takeIf { it != "<unknown>" },
                album = c.getString(3)?.takeIf { it != "<unknown>" },
                durationSec = c.getLong(5).takeIf { it > 0 }?.div(1000.0),
                uri = ContentUris.withAppendedId(MediaStore.Audio.Media.EXTERNAL_CONTENT_URI, id).toString(),
                albumArtUri = if (albumId > 0) {
                    ContentUris.withAppendedId(Uri.parse("content://media/external/audio/albumart"), albumId).toString()
                } else null,
            )
        }
    }

    /** The names of the genres the phone's songs carry (the phone
     *  assistant's library check, AssistantController.musicFor). */
    fun genres(context: Context): List<String> =
        context.contentResolver.query(
            MediaStore.Audio.Genres.EXTERNAL_CONTENT_URI, arrayOf(MediaStore.Audio.Genres.NAME), null, null, null,
        )?.use { c -> buildList { while (c.moveToNext()) c.getString(0)?.takeIf { it.isNotBlank() }?.let { add(it) } } }
            .orEmpty().distinct()

    /** Up to [limit] of the phone's songs in genre [name] (as [genres] gave it). */
    fun genreTracks(context: Context, name: String, limit: Int): List<LocalTrack> {
        val ids = context.contentResolver.query(
            MediaStore.Audio.Genres.EXTERNAL_CONTENT_URI, arrayOf(MediaStore.Audio.Genres._ID),
            "${MediaStore.Audio.Genres.NAME} = ?", arrayOf(name), null,
        )?.use { c -> buildList { while (c.moveToNext()) add(c.getLong(0)) } }.orEmpty()
        return ids.flatMap { gid ->
            context.contentResolver.query(
                MediaStore.Audio.Genres.Members.getContentUri("external", gid),
                arrayOf(MediaStore.Audio.Media._ID, MediaStore.Audio.Media.TITLE, MediaStore.Audio.Media.ARTIST,
                    MediaStore.Audio.Media.ALBUM, MediaStore.Audio.Media.DURATION, MediaStore.Audio.Media.ALBUM_ID),
                "${MediaStore.Audio.Media.IS_MUSIC} != 0", null, "${MediaStore.Audio.Media.TITLE} COLLATE NOCASE ASC",
            )?.use { c ->
                buildList {
                    while (c.moveToNext() && size < limit) {
                        val id = c.getLong(0)
                        val albumId = c.getLong(5)
                        add(LocalTrack(
                            id = id,
                            title = c.getString(1) ?: "unknown",
                            artist = c.getString(2)?.takeIf { it != "<unknown>" },
                            album = c.getString(3)?.takeIf { it != "<unknown>" },
                            durationSec = c.getLong(4).takeIf { it > 0 }?.div(1000.0),
                            uri = ContentUris.withAppendedId(MediaStore.Audio.Media.EXTERNAL_CONTENT_URI, id).toString(),
                            albumArtUri = if (albumId > 0) {
                                ContentUris.withAppendedId(Uri.parse("content://media/external/audio/albumart"), albumId).toString()
                            } else null,
                        ))
                    }
                }
            }.orEmpty()
        }.distinctBy { it.id }.take(limit)
    }

    /** One page of the phone's videos, newest first (see [pageTracks]);
     *  [q] matches the file name (the phone assistant's find_video). */
    fun pageVideos(context: Context, req: PageRequest, q: String = ""): Page<LocalVideo> {
        val proj = arrayOf(
            MediaStore.Video.Media._ID,
            MediaStore.Video.Media.DISPLAY_NAME,
            MediaStore.Video.Media.DURATION,
            MediaStore.Video.Media.SIZE,
        )
        val needle = q.trim()
        val sel = if (needle.isEmpty()) null else "${MediaStore.Video.Media.DISPLAY_NAME} LIKE ? ESCAPE '\\'"
        val args = if (needle.isEmpty()) null else arrayOf("%" + likeEscape(needle) + "%")
        return pageOf(
            context, MediaStore.Video.Media.EXTERNAL_CONTENT_URI, proj, sel, args,
            "${MediaStore.Video.Media.DATE_ADDED} DESC, ${MediaStore.Video.Media._ID} DESC", req,
        ) { c ->
            val id = c.getLong(0)
            LocalVideo(
                id = id,
                name = c.getString(1) ?: "video",
                durationSec = c.getLong(2).takeIf { it > 0 }?.div(1000.0),
                sizeBytes = c.getLong(3),
                uri = ContentUris.withAppendedId(MediaStore.Video.Media.EXTERNAL_CONTENT_URI, id).toString(),
            )
        }
    }

    private fun <T> pageOf(
        context: Context,
        uri: Uri,
        proj: Array<String>,
        sel: String?,
        args: Array<String>?,
        order: String,
        req: PageRequest,
        row: (Cursor) -> T,
    ): Page<T> {
        val out = ArrayList<T>(req.limit)
        var total = 0
        context.contentResolver.query(uri, proj, sel, args, order)?.use { c ->
            total = c.count
            if (c.moveToPosition(req.offset)) {
                do {
                    runCatching { row(c) }.getOrNull()?.let { out += it }
                } while (out.size < req.limit && c.moveToNext())
            }
        }
        return Page(out, total, req.offset + req.limit < total, null)
    }

    /** [s] as a LIKE pattern body: its own %, _ and backslash taken literally. */
    private fun likeEscape(s: String) = s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
}
