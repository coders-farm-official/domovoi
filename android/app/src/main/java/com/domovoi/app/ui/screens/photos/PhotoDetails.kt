package com.domovoi.app.ui.screens.photos

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.OpenInNew
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.outlined.Delete
import androidx.compose.material.icons.outlined.Share
import androidx.compose.material3.Button
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.net.AdminSession
import com.domovoi.app.net.LocalSharedScreen
import com.domovoi.app.net.FriendPicture
import com.domovoi.app.net.ServerFileTransfer
import com.domovoi.app.net.decode
import com.domovoi.app.net.deleteFiles
import com.domovoi.app.net.failureText
import com.domovoi.app.net.filesDownloadPath
import com.domovoi.app.net.imagesRawPath
import com.domovoi.app.net.rememberApi
import com.domovoi.app.ui.components.ConfirmDialog
import com.domovoi.app.ui.components.fmtBytes
import com.domovoi.app.ui.components.fmtDur
import com.domovoi.app.ui.screens.settings.AdminDeleteWords
import com.domovoi.app.ui.screens.settings.deletesAdminHeld
import com.domovoi.app.ui.screens.settings.filesDeleteLine
import com.domovoi.app.ui.theme.Domovoi
import com.domovoi.app.ui.theme.MonoFamily
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

/** Deleting on a shared screen: not here (the Files screen's words). */
internal const val PHOTOS_DELETE_SHARED = "deleting is on the dashboard"

/**
 * The full details of one photo or video (PhotosDetails): the picture,
 * play / open full size / share / delete, the file (name, folder, size,
 * date, place), what the house worked out (state, when, which vision model;
 * the caption, tags, text, people) and, for a video, its frames, what is
 * said and its summary, each moment a button that plays from there. Read
 * from the details route; until it answers (or when it can't), what the
 * list already knows.
 *
 * Photos' lists hold photos only (owner, 2026-12-06), so from them this is
 * always a photo's. The video parts (play, length, frames, what is said,
 * the summary) serve a person's page only, which still lists their videos
 * and is unchanged. A video's details say can_like and can_organize false,
 * so it gets no heart and no Add to album; if the server ever refuses one
 * anyway (422), its own words are shown (failureText).
 *
 * Deleting is the Files delete, so it has the Files rule: admin on the
 * server, offered only while this phone holds admin and never on a shared
 * screen, asked first in the dashboard's words.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun PhotoDetailsPane(
    item: PhotoItem,
    onClose: () -> Unit,
    onPlayAt: ((Double) -> Unit)?,
    onPerson: (Long) -> Unit,
    onGroup: (Long) -> Unit,
    onDeleted: (PhotoItem) -> Unit,
    /** An album it is in, opened from the details. */
    onAlbum: (Long) -> Unit = {},
    /** More like this, for this photo. */
    onSimilar: (Long) -> Unit = {},
    /** A heart or an album changed here: the lists that show them read again. */
    onChanged: () -> Unit = {},
) {
    BackHandler(onBack = onClose)
    val app = LocalApp.current
    val toast = LocalToast.current
    val context = LocalContext.current
    val shared = LocalSharedScreen.current
    val adminState by app.admin.state.collectAsState()
    val scope = rememberCoroutineScope()
    val base = detailsPath(item)
    val details = rememberApi("photo-details", base) { it.api.get(base).decode<MediaDetails>() }
    val d = details.data
    val notCatalogued = item.id == null && d == null && details.status == 404
    val extraFrames = remember(base) { mutableStateListOf<DetailsFrame>() }
    val extraLines = remember(base) { mutableStateListOf<DetailsLine>() }
    var framesPage by remember(base) { mutableStateOf<DetailsPage?>(null) }
    var linesPage by remember(base) { mutableStateOf<DetailsPage?>(null) }
    var busy by remember { mutableStateOf(false) }
    var askDelete by remember { mutableStateOf(false) }
    val mime = if (item.video) "video/*" else "image/*"
    // A picture from a friend house is never decoded here: another app
    // views it, under a size ceiling, and above it only Save is offered.
    var received by remember(base) { mutableStateOf<Boolean?>(if (item.video) false else null) }
    val itemId = d?.id ?: item.id
    androidx.compose.runtime.LaunchedEffect(itemId) {
        if (item.video || itemId == null) return@LaunchedEffect
        received = runCatching { app.api.get(itemAlbumsPath(itemId)).decode<ItemAlbums>() }
            .getOrNull()?.let { it.received != null }
    }
    val plan = FriendPicture.plan(received, d?.size_bytes, item.name)
    val rawCap = if (plan == FriendPicture.Plan.Capped) FriendPicture.MAX_BYTES else null

    fun more(frames: Boolean) {
        val page = (if (frames) framesPage ?: d?.frames_page else linesPage ?: d?.transcript_page) ?: return
        val next = page.next ?: return
        if (!page.more || busy) return
        busy = true
        scope.launch {
            runCatching { app.api.get(morePath(base, frames, next)).decode<MediaDetails>() }
                .onSuccess { r ->
                    if (frames) { extraFrames.addAll(r.frames); framesPage = r.frames_page }
                    else { extraLines.addAll(r.transcript); linesPage = r.transcript_page }
                }
            // A failure leaves the button: a later tap tries again.
            busy = false
        }
    }

    Column(Modifier.fillMaxSize().background(Domovoi.colors.canvas)) {
        Row(Modifier.fillMaxWidth().padding(horizontal = 4.dp, vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
            IconButton(onClick = onClose) {
                Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "close", tint = Domovoi.colors.fg)
            }
            Text(
                item.name, style = MaterialTheme.typography.titleMedium, color = Domovoi.colors.fg,
                maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f),
            )
        }
        Column(
            Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Box(Modifier.fillMaxWidth().heightIn(min = 200.dp, max = 420.dp)) {
                Thumb(
                    item.libraryId, item.path, item.video, size = "xl", contentScale = ContentScale.Fit,
                    modifier = Modifier.fillMaxWidth().heightIn(min = 200.dp, max = 420.dp),
                )
            }
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                if (item.video && onPlayAt != null) {
                    Button(onClick = { onPlayAt(0.0) }) {
                        Icon(Icons.Filled.PlayArrow, contentDescription = null, modifier = Modifier.size(16.dp))
                        Spacer(Modifier.width(6.dp))
                        Text("play")
                    }
                }
                if (!item.video && plan == FriendPicture.Plan.SaveOnly) {
                    OutlinedButton(onClick = {
                        toast(FriendPicture.saveOnlyLine(item.name, notCatalogued, true) ?: FriendPicture.TOO_BIG)
                        ServerFileTransfer.download(context, app, imagesRawPath(item.libraryId, item.path), ServerFileTransfer.saveName(item.name, false), toast)
                    }) {
                        Text("save", color = Domovoi.colors.fg)
                    }
                } else {
                if (!item.video) {
                    OutlinedButton(onClick = {
                        ServerFileTransfer.open(context, app, imagesRawPath(item.libraryId, item.path), item.name, mime, toast, maxBytes = rawCap)
                    }) {
                        Icon(Icons.AutoMirrored.Filled.OpenInNew, contentDescription = null, modifier = Modifier.size(16.dp), tint = Domovoi.colors.fg)
                        Spacer(Modifier.width(6.dp))
                        Text("open full size", color = Domovoi.colors.fg)
                    }
                }
                OutlinedButton(onClick = {
                    // A photo goes as its original; a video as its file.
                    val path = if (item.video) filesDownloadPath(item.libraryId, item.path) else imagesRawPath(item.libraryId, item.path)
                    ServerFileTransfer.share(context, app, path, item.name, mime, toast, maxBytes = rawCap)
                }) {
                    Icon(Icons.Outlined.Share, contentDescription = null, modifier = Modifier.size(16.dp), tint = Domovoi.colors.fg)
                    Spacer(Modifier.width(6.dp))
                    Text("share", color = Domovoi.colors.fg)
                }
                }
                if (deletesAdminHeld(adminState, shared)) {
                    OutlinedButton(onClick = { askDelete = true }) {
                        Icon(Icons.Outlined.Delete, contentDescription = null, modifier = Modifier.size(16.dp), tint = Domovoi.colors.err)
                        Spacer(Modifier.width(6.dp))
                        Text("delete", color = Domovoi.colors.err)
                    }
                }
            }
            if (!item.video && plan == FriendPicture.Plan.SaveOnly) {
                FriendPicture.saveOnlyLine(item.name, notCatalogued, d != null)?.let { Muted(it) }
            }
            filesDeleteLine(adminState, shared, PHOTOS_DELETE_SHARED)?.let { Muted(it) }

            when {
                notCatalogued -> {
                    Known(item)
                    Note(
                        "Not looked at yet",
                        "Domovoi hasn’t looked at this ${if (item.video) "video" else "photo"} yet. With Understand photos " +
                            "and videos on, it finds new ones within the hour and looks at them at night and when the house is quiet.",
                    )
                }
                d == null && details.error != null -> {
                    Known(item)
                    Muted("Couldn’t load the rest of the details.")
                }
                d == null -> {
                    Known(item)
                    Muted("loading…")
                }
                else -> DetailsBody(
                    d, item.video, d.frames + extraFrames, d.transcript + extraLines,
                    framesMore = (framesPage ?: d.frames_page)?.more == true,
                    linesMore = (linesPage ?: d.transcript_page)?.more == true,
                    busy = busy, onMore = ::more, onPlayAt = onPlayAt, onPerson = onPerson, onGroup = onGroup,
                    onAlbum = onAlbum, onSimilar = onSimilar, onChanged = onChanged,
                )
            }
            Spacer(Modifier.size(24.dp))
        }
    }

    if (askDelete) {
        ConfirmDialog(
            title = AdminDeleteWords.filesTitle(1),
            body = AdminDeleteWords.filesBody(0, listOf(item.path)),
            confirmLabel = AdminDeleteWords.filesConfirmLabel(false),
            destructive = true,
            onConfirm = {
                // The app's scope: the details close before the server answers.
                app.scope.launch {
                    try {
                        val r = app.admin.act { h, srv -> deleteFiles(app, item.libraryId, listOf(item.path), false, h, srv) }
                        toast(AdminDeleteWords.filesDeleted(r.deleted, r.failed))
                        if (r.deleted > 0) onDeleted(item)
                    } catch (e: CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        toast(if (e is AdminSession.AdminUnavailable) e.message ?: "admin isn't available" else failureText("delete", e))
                    }
                }
            },
            onDismiss = { askDelete = false },
        )
    }
}

/** What the list already knows, until the details come. */
@Composable
private fun Known(item: PhotoItem) {
    item.takenAt?.let { Muted(dayLabel(it) + if (item.dateFrom == "file") " (the file’s date)" else "") }
    item.mightShow?.let { Body(mightShow(it)) }
    if (item.tags.isNotEmpty()) Muted(item.tags.joinToString(", "))
    item.text?.let { Body("Text in it: $it") }
}

@Composable
private fun DetailsBody(
    d: MediaDetails,
    video: Boolean,
    frames: List<DetailsFrame>,
    lines: List<DetailsLine>,
    framesMore: Boolean,
    linesMore: Boolean,
    busy: Boolean,
    onMore: (Boolean) -> Unit,
    onPlayAt: ((Double) -> Unit)?,
    onPerson: (Long) -> Unit,
    onGroup: (Long) -> Unit,
    onAlbum: (Long) -> Unit,
    onSimilar: (Long) -> Unit,
    onChanged: () -> Unit,
) {
    val u = d.understanding
    val a = d.analysis
    val anything = d.might_show != null || d.tags.isNotEmpty() || d.text != null || frames.isNotEmpty() ||
        lines.isNotEmpty() || d.summary != null
    val analysed = a.state == "done" || anything
    val folder = if (!d.folder.isNullOrBlank()) "${d.library.orEmpty()} › ${d.folder}" else d.library.orEmpty()
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Fact("File", d.name.orEmpty())
        Fact("Folder", folder)
        Fact("Size", fmtBytes(d.size_bytes))
        if (video && d.duration_s != null) Fact("Length", fmtDur(d.duration_s))
        d.taken_at?.let { Fact(if (d.date_from == "photo") "Taken" else "Date", whenLabel(it) + if (d.date_from == "file") " (the file’s date)" else "") }
        if (u.places_shown && !d.place.isNullOrBlank()) Fact("Place", d.place)
        Fact("State", stateLine(a.state, a.stage, a.error_code))
        a.analysed_at?.let { Fact("Analysed", whenLabel(it)) }
        a.vision_model?.let { Fact("Vision model", it, mono = true) }
    }
    if (d.missing) Muted("This file wasn’t there at the last look at the folder.")
    // Photos organizing (1.6.0): the heart, who liked it, its albums, Add to
    // album and More like this, each only where the server says so.
    OrganizeSection(d, onAlbum, onSimilar, onChanged)
    when {
        !u.on -> Note("Understanding is off", "Domovoi looks at photos and videos only while it is on.")
        !analysed && (a.state == "failed" || a.state == "skipped") ->
            Note(if (a.state == "failed") "Couldn’t be analysed" else "Skipped", "Domovoi tries again if the file changes.")
        !analysed -> Note("Not analysed yet", "Domovoi looks at photos and videos at night and when the house is quiet.")
    }
    // Off, the server leaves captions, tags and text out: their rows go too.
    d.might_show?.takeIf { it.isNotBlank() }?.let { Body(mightShow(it)) }
    val tags = d.tags.filter { it.isNotBlank() }
    if (tags.isNotEmpty()) Muted(tags.joinToString(", "))
    d.text?.takeIf { it.isNotBlank() }?.let { Body("Text in it: $it" + if (d.text_cut) " …" else "") }

    if (video) d.summary?.let { s ->
        Heading("Summary")
        s.suggested_title?.let { Text(it, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold, color = Domovoi.colors.fg) }
        s.text?.let { Body(it) }
    }

    val faces = d.faces
    // Faces are hidden (not shown empty) while understanding is off.
    if (u.on && u.faces_shown && faces != null && (analysed || faces.isNotEmpty())) {
        Heading("People")
        if (faces.isEmpty()) Muted("No faces found.")
        faces.forEach { f ->
            val label = detailsFaceLabel(f)
            val open: (() -> Unit)? = when {
                f.person_id != null && !f.name.isNullOrBlank() -> ({ onPerson(f.person_id) })
                f.group_id != null -> ({ onGroup(f.group_id) })
                else -> null
            }
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (video) f.at_s?.let { Moment(it, onPlayAt) }
                Text(
                    label,
                    style = MaterialTheme.typography.bodyMedium,
                    color = if (open != null) Domovoi.colors.brand else Domovoi.colors.fg,
                    modifier = if (open != null) Modifier.clickable(onClick = open).padding(vertical = 4.dp) else Modifier,
                )
            }
        }
    }

    if (video && frames.isNotEmpty()) {
        Heading("What it might show")
        frames.forEach { f ->
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Moment(f.at_s, onPlayAt)
                Column(Modifier.weight(1f)) {
                    f.might_show?.let { Body(mightShow(it)) }
                    if (f.tags.isNotEmpty()) Muted(f.tags.joinToString(", "))
                    f.text?.let { Body("Text in it: $it") }
                }
            }
        }
        if (framesMore) TextButton(onClick = { onMore(true) }, enabled = !busy) { Text("show more frames", color = Domovoi.colors.brand) }
    }

    if (video && lines.isNotEmpty()) {
        Heading("What is said")
        lines.forEach { t ->
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Moment(t.start_s, onPlayAt)
                Text(t.text, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg, modifier = Modifier.weight(1f))
            }
        }
        if (linesMore) TextButton(onClick = { onMore(false) }, enabled = !busy) { Text("show more of what is said", color = Domovoi.colors.brand) }
    }

    if (!d.might_show.isNullOrBlank() || frames.any { !it.might_show.isNullOrBlank() } || d.summary?.text != null) Muted(MIGHT_BE_WRONG_ONE)
}

/** A moment in a video: a button that plays from there, or plain text with no player. */
@Composable
private fun Moment(at: Double, onPlayAt: ((Double) -> Unit)?) {
    val label = fmtDur(at)
    if (onPlayAt == null) {
        Text(label, style = MaterialTheme.typography.labelMedium, fontFamily = MonoFamily, color = Domovoi.colors.fgMuted)
    } else {
        Text(
            label,
            style = MaterialTheme.typography.labelMedium,
            fontFamily = MonoFamily,
            color = Domovoi.colors.brand,
            modifier = Modifier.clickable { onPlayAt(at) }.padding(vertical = 4.dp),
        )
    }
}

@Composable
private fun Fact(label: String, value: String, mono: Boolean = false) {
    Row(Modifier.fillMaxWidth()) {
        Text(label, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted, modifier = Modifier.width(96.dp))
        Text(
            value, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fg,
            fontFamily = if (mono) MonoFamily else null, modifier = Modifier.weight(1f),
        )
    }
}

@Composable
private fun Note(title: String, line: String) {
    Column(
        Modifier.fillMaxWidth().background(Domovoi.colors.sunken, androidx.compose.foundation.shape.RoundedCornerShape(8.dp)).padding(10.dp),
        verticalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        Text(title, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold, color = Domovoi.colors.fg)
        Muted(line)
        Muted(PHOTOS_SETTINGS_WHERE)
    }
}

@Composable
private fun Heading(text: String) {
    Text(
        text, style = MaterialTheme.typography.titleSmall, color = Domovoi.colors.fg,
        modifier = Modifier.padding(top = 6.dp).semantics { heading() },
    )
}

@Composable
internal fun Body(text: String) {
    Text(text, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg)
}

@Composable
internal fun Muted(text: String) {
    Text(text, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
}
