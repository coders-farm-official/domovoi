package com.domovoi.app.ui.screens.photos

import android.graphics.BitmapFactory
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.outlined.Circle
import androidx.compose.material.icons.outlined.Image
import androidx.compose.material.icons.outlined.Info
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshots.SnapshotStateMap
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import coil.compose.AsyncImage
import coil.request.ImageRequest
import com.domovoi.app.AppContainer
import com.domovoi.app.LocalApp
import com.domovoi.app.ui.components.fmtDur
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.flow.filter

/*
 * Tiles and thumbnails. Every picture but a face's ([FaceCrops], memory only)
 * comes through Coil's one image loader
 * (DomovoiApplication), so it is kept in its memory cache while the app runs
 * and on disk between runs, both bounded there; the server's thumbnail
 * carries an ETag, so a picture kept on disk is asked about, not fetched
 * again. A grid asks only for the tiles on screen (a lazy grid), at the
 * tile's size, and loads a page of the list at a time as it scrolls.
 *
 * A thumbnail the server hasn't made yet answers 204: the tile shows its
 * quiet placeholder and asks again when `media_thumbs.ready` names it, as
 * the dashboard's useMediaThumb does.
 */

/** How many times each thumbnail was named by `media_thumbs.ready`. */
internal val LocalThumbReady = compositionLocalOf<SnapshotStateMap<String, Int>> { mutableStateMapOf() }

/** The book [LocalThumbReady] reads, filled from the live socket while the screen is up. */
@Composable
internal fun rememberThumbReady(app: AppContainer): SnapshotStateMap<String, Int> {
    val ready = remember { mutableStateMapOf<String, Int>() }
    LaunchedEffect(app) {
        app.bus.events.filter { it.type == "media_thumbs.ready" }.collect { ev ->
            // A long session's names, bounded: a tile only cares about a
            // push that comes after it was refused.
            if (ready.size > 2_000) ready.clear()
            readyIdents(ev.payload).forEach { ready[it] = (ready[it] ?: 0) + 1 }
        }
    }
    return ready
}

/** One thumbnail (a photo's at [size], a video's poster), cropped to fill. */
@Composable
internal fun Thumb(
    libraryId: String,
    path: String,
    video: Boolean,
    modifier: Modifier = Modifier,
    size: String = "m",
    contentScale: ContentScale = ContentScale.Crop,
) {
    val app = LocalApp.current
    val context = LocalContext.current
    val ident = thumbIdent(libraryId, path, video, size)
    val readyCount = LocalThumbReady.current[ident] ?: 0
    var waiting by remember(ident) { mutableStateOf(false) }
    var attempt by remember(ident) { mutableIntStateOf(0) }
    LaunchedEffect(readyCount) {
        if (waiting && readyCount > 0) {
            waiting = false
            attempt++
        }
    }
    val request = remember(ident, attempt) {
        ImageRequest.Builder(context)
            .data(app.api.absolute(thumbPath(libraryId, path, video, size)))
            .setParameter("attempt", attempt)
            .crossfade(true)
            .build()
    }
    Box(modifier.background(Domovoi.colors.sunken)) {
        if (waiting) {
            Icon(
                Icons.Outlined.Image, contentDescription = null, tint = Domovoi.colors.fgFaint,
                modifier = Modifier.align(Alignment.Center).size(22.dp),
            )
        }
        AsyncImage(
            model = request,
            contentDescription = null,
            contentScale = contentScale,
            onError = { waiting = true },
            onSuccess = { waiting = false },
            modifier = Modifier.fillMaxSize(),
        )
    }
}

/**
 * One tile of a grid: the picture and its date, nothing more (owner,
 * 2026-12-06: no "Might show" guess on a tile; it is in the details). Its
 * label is the file's name, never a caption. A tap opens a photo's details.
 *
 * Photos' own lists hold photos only. The one place a video still reaches a
 * tile is a person's page (People ▸ a person, unchanged): there it gets its
 * play badge, a tap plays it and its Info opens its details.
 */
@OptIn(ExperimentalFoundationApi::class)
@Composable
internal fun PhotoTile(
    item: PhotoItem,
    onOpen: (PhotoItem) -> Unit,
    onInfo: (PhotoItem) -> Unit,
    /** Select mode (Add to album, Remove from album): a tap picks the tile. */
    selecting: Boolean = false,
    selected: Boolean = false,
    modifier: Modifier = Modifier.fillMaxWidth(),
) {
    val day = dayLabel(item.takenAt)
    val verb = when {
        selecting -> if (selected) "unselect" else "select"
        item.video -> "play"
        else -> "open"
    }
    Box(
        modifier
            .aspectRatio(1f)
            .clip(RoundedCornerShape(6.dp))
            .then(if (selected) Modifier.border(3.dp, Domovoi.colors.brand, RoundedCornerShape(6.dp)) else Modifier)
            .combinedClickable(onClick = { onOpen(item) }, onLongClick = if (selecting) null else ({ onInfo(item) }))
            .semantics {
                contentDescription = "$verb ${item.name}"
                if (selecting) this.selected = selected
            },
    ) {
        Thumb(item.libraryId, item.path, item.video, Modifier.fillMaxSize())
        if (selecting) {
            Icon(
                if (selected) Icons.Filled.CheckCircle else Icons.Outlined.Circle,
                contentDescription = null,
                tint = Color.White,
                modifier = Modifier.align(Alignment.TopStart).padding(4.dp).size(22.dp)
                    .background(Color.Black.copy(alpha = 0.35f), RoundedCornerShape(11.dp)),
            )
        }
        if (item.video) {
            Row(
                Modifier.align(if (selecting) Alignment.TopEnd else Alignment.TopStart).padding(4.dp)
                    .background(Color.Black.copy(alpha = 0.55f), RoundedCornerShape(4.dp))
                    .padding(horizontal = 4.dp, vertical = 1.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(2.dp),
            ) {
                Icon(Icons.Filled.PlayArrow, contentDescription = null, tint = Color.White, modifier = Modifier.size(12.dp))
                item.atS?.let { Text(fmtDur(it), style = MaterialTheme.typography.labelSmall, color = Color.White) }
            }
            if (!selecting) IconButton(
                onClick = { onInfo(item) },
                modifier = Modifier.align(Alignment.TopEnd).size(32.dp)
                    .semantics { contentDescription = "info about ${item.name}" },
            ) {
                Icon(
                    Icons.Outlined.Info, contentDescription = null, tint = Color.White,
                    modifier = Modifier.size(18.dp).background(Color.Black.copy(alpha = 0.45f), RoundedCornerShape(9.dp)),
                )
            }
        }
        if (day.isNotEmpty()) {
            Text(
                day,
                style = MaterialTheme.typography.labelSmall,
                color = Color.White,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.align(Alignment.BottomEnd).fillMaxWidth()
                    .background(Color.Black.copy(alpha = 0.5f))
                    .padding(horizontal = 4.dp, vertical = 2.dp),
            )
        }
    }
}

/** The screen's face pictures (PhotosParity.kt); null outside Photos. */
internal val LocalFaceCrops = compositionLocalOf<FaceCrops<ImageBitmap>?> { null }

/** A face picture's bytes as a bitmap; null when they aren't a small picture. */
internal fun decodeFace(bytes: ByteArray): ImageBitmap? {
    val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
    BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
    if (bounds.outWidth !in 1..FACE_EDGE_MAX || bounds.outHeight !in 1..FACE_EDGE_MAX) return null
    return BitmapFactory.decodeByteArray(bytes, 0, bytes.size)?.asImageBitmap()
}

/** The server makes them 192 across: more is not a face picture. */
private const val FACE_EDGE_MAX = 256

/**
 * One face: the server's own square picture of it (held in memory only,
 * [FaceCrops]); a face in a video shows the video's poster (no frame to cut
 * from). [face] null: an empty square while the face is read.
 */
@Composable
internal fun FaceCropImage(face: FaceRow?, size: Dp, modifier: Modifier = Modifier) {
    Box(
        modifier.size(size).clip(RoundedCornerShape(size / 2)).background(Domovoi.colors.sunken)
            .semantics { contentDescription = "a face" },
    ) {
        if (face == null) return@Box
        if (face.kind == "video") {
            Thumb(face.library_id, face.rel_path, video = true, modifier = Modifier.fillMaxSize())
            return@Box
        }
        val crops = LocalFaceCrops.current ?: return@Box
        val id = face.face_id
        val ready = LocalThumbReady.current[faceIdent(id)] ?: 0
        // Asked again after a drop: by then nothing is known of this face.
        val known = crops.knows(id)
        LaunchedEffect(id, ready, known, crops.epoch) { crops.want(id, ready) }
        val picture = crops.picture(id)
        if (picture != null) {
            Image(picture, contentDescription = null, contentScale = ContentScale.Crop, modifier = Modifier.fillMaxSize())
        } else {
            Icon(
                Icons.Outlined.Image, contentDescription = null, tint = Domovoi.colors.fgFaint,
                modifier = Modifier.align(Alignment.Center).size(22.dp),
            )
        }
    }
}
