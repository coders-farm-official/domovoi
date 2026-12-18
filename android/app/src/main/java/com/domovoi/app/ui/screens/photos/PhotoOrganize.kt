package com.domovoi.app.ui.screens.photos

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyGridScope
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.grid.rememberLazyGridState
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.outlined.FavoriteBorder
import androidx.compose.material.icons.outlined.Home
import androidx.compose.material.icons.outlined.Image
import androidx.compose.material.icons.outlined.LocationOff
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.domovoi.app.AppContainer
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.net.Pager
import com.domovoi.app.net.PagedState
import com.domovoi.app.net.Paging
import com.domovoi.app.net.decode
import com.domovoi.app.net.failureText
import com.domovoi.app.net.rememberApi
import com.domovoi.app.net.toPage
import com.domovoi.app.ui.components.ConfirmDialog
import com.domovoi.app.ui.components.EmptyState
import com.domovoi.app.ui.components.LoadMoreNearEnd
import com.domovoi.app.ui.components.LoadingState
import com.domovoi.app.ui.components.PagedFooter
import com.domovoi.app.ui.components.PromptDialog
import com.domovoi.app.ui.components.rememberPager
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull

/*
 * Photos organizing on the phone (PhotoOrganizeModels.kt has the routes and
 * the words): Favorites, Albums, Places, More like this, "On this day", and
 * select mode with Add to album / Remove from album. Every control that
 * changes something shows only when the server's flag says this phone may:
 * a shared screen or a phone that isn't anyone's gets the flags false, and
 * the controls are simply not there.
 */

// ─── select mode ─────────────────────────────────────────────────────────

/** The tiles picked in select mode, by catalogue id. */
internal class PhotoSelection {
    var selecting by mutableStateOf(false)
    val ids = mutableStateListOf<Long>()

    fun toggle(id: Long) { if (id in ids) ids.remove(id) else ids.add(id) }
    fun start() { selecting = true }
    fun stop() { selecting = false; ids.clear() }
}

// ─── server calls ────────────────────────────────────────────────────────

private fun idsBody(ids: List<Long>) = JsonObject(mapOf("item_ids" to JsonArray(ids.map { JsonPrimitive(it) })))

internal object PhotosOrganizeApi {
    suspend fun createAlbum(app: AppContainer, name: String, private: Boolean): PhotoAlbum =
        app.api.post(
            "/api/photos/albums",
            JsonObject(mapOf("name" to JsonPrimitive(name.trim().take(ALBUM_NAME_MAX)), "private" to JsonPrimitive(private))),
        ).decode()

    suspend fun add(app: AppContainer, albumId: Long, ids: List<Long>) {
        app.api.post(albumItemsPath(albumId), idsBody(ids))
    }

    suspend fun remove(app: AppContainer, albumId: Long, ids: List<Long>): Int {
        val r = app.api.delete(albumItemsPath(albumId), idsBody(ids)) as? JsonObject
        return (r?.get("removed") as? JsonPrimitive)?.content?.toIntOrNull() ?: ids.size
    }

    suspend fun change(app: AppContainer, albumId: Long, body: Map<String, Any?>) {
        val json = JsonObject(body.mapValues { (_, v) ->
            when (v) {
                null -> JsonNull
                is Boolean -> JsonPrimitive(v)
                is Number -> JsonPrimitive(v)
                else -> JsonPrimitive(v.toString())
            }
        })
        app.api.patch(albumPath(albumId), json)
    }

    suspend fun delete(app: AppContainer, albumId: Long) {
        app.api.delete(albumPath(albumId))
    }

    suspend fun heart(app: AppContainer, itemId: Long, on: Boolean): FavoriteAnswer =
        (if (on) app.api.put(favoritePath(itemId)) else app.api.delete(favoritePath(itemId))).decode()
}

// ─── shared pieces ───────────────────────────────────────────────────────

/** A grid of photos from one pager: tiles (photos only), the footer, an optional header. */
@Composable
internal fun PhotoPagedGrid(
    pager: Pager<MediaHit>,
    noun: String,
    onOpen: (PhotoItem) -> Unit,
    onInfo: (PhotoItem) -> Unit,
    sel: PhotoSelection? = null,
    autoLoad: Boolean = true,
    empty: Pair<String, String?>? = null,
    footer: (@Composable (PagedState<MediaHit>) -> Unit)? = null,
    header: LazyGridScope.() -> Unit = {},
) {
    val paged by pager.state.collectAsState()
    val items = paged.items.photosOnly().map { it.toItem() }
    val grid = rememberLazyGridState()
    if (autoLoad) LoadMoreNearEnd(grid, pager)
    LazyVerticalGrid(
        state = grid,
        columns = GridCells.Adaptive(104.dp),
        contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 8.dp, bottom = 16.dp),
        horizontalArrangement = Arrangement.spacedBy(4.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
        modifier = Modifier.fillMaxSize(),
    ) {
        header()
        if (!paged.loaded && paged.loading) item(key = "loading", span = { GridItemSpan(maxLineSpan) }) { LoadingState() }
        if (empty != null && paged.loaded && items.isEmpty() && paged.error == null) {
            item(key = "empty", span = { GridItemSpan(maxLineSpan) }) { EmptyState(empty.first, empty.second) }
        }
        items(items, key = { it.key }) { tile ->
            val selecting = sel?.selecting == true && tile.id != null
            PhotoTile(
                tile,
                onOpen = if (selecting) ({ t: PhotoItem -> t.id?.let { sel!!.toggle(it) }; Unit }) else onOpen,
                onInfo = onInfo,
                selecting = selecting,
                selected = selecting && tile.id in sel!!.ids,
            )
        }
        item(key = "footer", span = { GridItemSpan(maxLineSpan) }) {
            Column {
                PagedFooter(paged, noun, pager::retry, pager::loadMore)
                footer?.invoke(paged)
            }
        }
    }
}

/** A row in a list of albums or places: a cover, a name and a line. */
@Composable
private fun CoverRow(cover: PhotoCover?, title: String, line: String, onClick: () -> Unit, icon: (@Composable () -> Unit)? = null) {
    Row(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp)).clickable(onClick = onClick).padding(vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Box(Modifier.size(56.dp).clip(RoundedCornerShape(6.dp)), contentAlignment = Alignment.Center) {
            if (cover != null) {
                Thumb(cover.library_id, cover.path, video = false, modifier = Modifier.fillMaxSize())
            } else {
                Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    icon?.invoke() ?: Icon(Icons.Outlined.Image, contentDescription = null, tint = Domovoi.colors.fgFaint)
                }
            }
        }
        Column(Modifier.weight(1f)) {
            Text(title, style = MaterialTheme.typography.bodyLarge, color = Domovoi.colors.fg, maxLines = 2, overflow = TextOverflow.Ellipsis)
            Muted(line)
        }
    }
}

// ─── albums ──────────────────────────────────────────────────────────────

/** Making an album: a name, and who sees it only where this phone may make a private one. */
@Composable
private fun NewAlbumDialog(canPrivate: Boolean, onMade: (PhotoAlbum) -> Unit, onDismiss: () -> Unit) {
    val app = LocalApp.current
    val scope = rememberCoroutineScope()
    var name by remember { mutableStateOf("") }
    var private by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = Domovoi.colors.raised,
        title = { Text("New album", style = MaterialTheme.typography.titleMedium) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                OutlinedTextField(
                    value = name,
                    onValueChange = { name = it.take(ALBUM_NAME_MAX) },
                    singleLine = true,
                    placeholder = { Text("Album name", color = Domovoi.colors.fgSubtle) },
                    modifier = Modifier.fillMaxWidth(),
                )
                if (canPrivate) {
                    Muted("Who can see it")
                    WhoChoice(HOUSEHOLD_ALBUM_LABEL, !private) { private = false }
                    WhoChoice(PRIVATE_ALBUM_LABEL, private) { private = true }
                }
                error?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.err) }
            }
        },
        confirmButton = {
            TextButton(
                enabled = name.isNotBlank() && !busy,
                onClick = {
                    busy = true
                    error = null
                    scope.launch {
                        try {
                            onMade(PhotosOrganizeApi.createAlbum(app, name, canPrivate && private))
                        } catch (e: CancellationException) {
                            throw e
                        } catch (e: Exception) {
                            error = failureText("Making the album", e)
                        } finally {
                            busy = false
                        }
                    }
                },
            ) { Text("make album", color = Domovoi.colors.brand) }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("cancel", color = Domovoi.colors.fgMuted) } },
    )
}

@Composable
private fun WhoChoice(label: String, chosen: Boolean, onPick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().selectable(chosen, onClick = onPick, role = Role.RadioButton).padding(vertical = 2.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        RadioButton(selected = chosen, onClick = null)
        Text(label, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg, modifier = Modifier.padding(start = 8.dp))
    }
}

/**
 * "Add to album": the albums this phone may add to and, where it may make
 * albums, a new one. [onDone] gets what happened in words, or null when
 * nothing was added.
 */
@Composable
internal fun AddToAlbumDialog(ids: List<Long>, onDone: (String?) -> Unit) {
    val app = LocalApp.current
    val scope = rememberCoroutineScope()
    val doc = rememberApi("photos-albums-add") { it.api.get("/api/photos/albums").decode<PhotoAlbums>() }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var making by remember { mutableStateOf(false) }
    fun add(album: PhotoAlbum) {
        busy = true
        error = null
        scope.launch {
            try {
                PhotosOrganizeApi.add(app, album.id, ids)
                onDone(addedLine(album.name))
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                error = failureText("Adding to the album", e)
            } finally {
                busy = false
            }
        }
    }
    if (making) {
        NewAlbumDialog(doc.data?.can_make_private == true, onMade = { making = false; add(it) }, onDismiss = { making = false })
        return
    }
    val albums = albumsToAddTo(doc.data)
    AlertDialog(
        onDismissRequest = { onDone(null) },
        containerColor = Domovoi.colors.raised,
        title = { Text(addTitle(ids.size), style = MaterialTheme.typography.titleMedium) },
        text = {
            Column(Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                when {
                    doc.data == null && doc.error != null -> Muted("Couldn’t load the albums.")
                    doc.data == null -> Muted("loading…")
                }
                albums.forEach { a ->
                    TextButton(onClick = { add(a) }, enabled = !busy, modifier = Modifier.fillMaxWidth()) {
                        Column(Modifier.fillMaxWidth()) {
                            Text(
                                a.name + if (a.private) " · only me" else "",
                                color = Domovoi.colors.fg, maxLines = 1, overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.fillMaxWidth(),
                            )
                            // A shared album sends what is added to the friend house.
                            addPickLine(a)?.let { Muted(it) }
                        }
                    }
                }
                if (doc.data?.can_create == true) {
                    TextButton(onClick = { making = true }, enabled = !busy) {
                        Icon(Icons.Filled.Add, contentDescription = null, tint = Domovoi.colors.brand, modifier = Modifier.size(16.dp))
                        Text(" new album", color = Domovoi.colors.brand)
                    }
                }
                error?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.err) }
            }
        },
        confirmButton = {},
        dismissButton = { TextButton(onClick = { onDone(null) }) { Text("close", color = Domovoi.colors.fgMuted) } },
    )
}

/**
 * The bar over a grid in select mode: "select", then "add to album" and,
 * inside an album, "remove from album" and "use as cover". Shown only where
 * the server says this phone may change albums ([canAdd]: the albums
 * list's can_create; inside an album, its own flags).
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun SelectBar(sel: PhotoSelection, canAdd: Boolean, album: PhotoAlbum? = null, onChanged: () -> Unit = {}) {
    val app = LocalApp.current
    val toast = LocalToast.current
    val scope = rememberCoroutineScope()
    val canRemove = album?.can_change_items == true
    val canCover = album?.can_edit == true
    // "Send to a friend" (1.6.0): only where the server says this person
    // may share; received photos among those picked are left out and
    // counted by the server (never sent on).
    val available = rememberShareAvailable()
    val canSend = available?.canShare == true && album?.follows == null
    if (!canAdd && !canRemove && !canCover && !canSend) return
    var adding by remember { mutableStateOf(false) }
    var sending by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    FlowRow(
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
        modifier = Modifier.padding(vertical = 4.dp),
    ) {
        if (!sel.selecting) {
            OutlinedButton(onClick = { sel.start() }) { Text("select", color = Domovoi.colors.fg) }
            return@FlowRow
        }
        val ids = sel.ids.toList()
        Text("${count(ids.size)} selected", style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg,
            modifier = Modifier.align(Alignment.CenterVertically))
        if (canAdd) {
            OutlinedButton(onClick = { adding = true }, enabled = ids.isNotEmpty() && !busy) {
                Text("add to album", color = Domovoi.colors.fg)
            }
        }
        if (canSend) {
            OutlinedButton(onClick = { sending = true }, enabled = ids.isNotEmpty() && !busy) {
                Text(com.domovoi.app.friendhouses.FhShareWords.SEND.lowercase(), color = Domovoi.colors.fg)
            }
        }
        if (album != null && canRemove) {
            OutlinedButton(
                enabled = ids.isNotEmpty() && !busy,
                onClick = {
                    busy = true
                    scope.launch {
                        try {
                            val n = PhotosOrganizeApi.remove(app, album.id, ids)
                            toast(removedLine(n, album.name))
                            sel.stop()
                            onChanged()
                        } catch (e: CancellationException) {
                            throw e
                        } catch (e: Exception) {
                            toast(failureText("Taking them out", e))
                        } finally {
                            busy = false
                        }
                    }
                },
            ) { Text("remove from album", color = Domovoi.colors.fg) }
        }
        if (album != null && canCover && ids.size == 1) {
            OutlinedButton(
                enabled = !busy,
                onClick = {
                    busy = true
                    scope.launch {
                        try {
                            PhotosOrganizeApi.change(app, album.id, mapOf("cover_item_id" to ids.first()))
                            toast("cover changed")
                            sel.stop()
                            onChanged()
                        } catch (e: CancellationException) {
                            throw e
                        } catch (e: Exception) {
                            toast(failureText("Changing the cover", e))
                        } finally {
                            busy = false
                        }
                    }
                },
            ) { Text("use as cover", color = Domovoi.colors.fg) }
        }
        TextButton(onClick = { sel.stop() }) { Text("done", color = Domovoi.colors.brand) }
    }
    if (adding) {
        AddToAlbumDialog(sel.ids.toList()) { done ->
            adding = false
            if (done != null) {
                toast(done)
                sel.stop()
                onChanged()
            }
        }
    }
    val avail = available
    if (sending && avail != null) {
        SendToFriendDialog(sel.ids.toList(), avail) { done ->
            sending = false
            if (done != null) {
                toast(done)
                sel.stop()
            }
        }
    }
}

/** The Albums tab: the albums this phone may see, and "new album" where it may make one. */
@Composable
internal fun AlbumsTab(version: Int, onAlbum: (Long) -> Unit, onChanged: () -> Unit) {
    val doc = rememberApi("photos-albums", version) { it.api.get("/api/photos/albums").decode<PhotoAlbums>() }
    var making by remember { mutableStateOf(false) }
    val data = doc.data
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp, vertical = 8.dp)) {
        when {
            data == null && doc.error != null -> { Muted("Couldn’t load the albums."); return@Column }
            data == null -> { LoadingState(); return@Column }
        }
        if (data!!.can_create) {
            OutlinedButton(onClick = { making = true }) {
                Icon(Icons.Filled.Add, contentDescription = null, tint = Domovoi.colors.fg, modifier = Modifier.size(16.dp))
                Text(" new album", color = Domovoi.colors.fg)
            }
        }
        if (data.albums.isEmpty()) EmptyState(ALBUMS_EMPTY_TITLE, ALBUMS_EMPTY_LINE)
        data.albums.forEach { a -> CoverRow(a.cover, a.name, albumLine(a), onClick = { onAlbum(a.id) }) }
    }
    if (making && data != null) {
        NewAlbumDialog(data.can_make_private, onMade = { making = false; onChanged(); onAlbum(it.id) }, onDismiss = { making = false })
    }
}

@kotlinx.serialization.Serializable
private data class AlbumHead(val album: PhotoAlbum? = null)

/** One album: its photos, and what this phone may do with it (each only when its flag says so). */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun AlbumPage(
    id: Long,
    version: Int,
    onOpen: (PhotoItem) -> Unit,
    onInfo: (PhotoItem) -> Unit,
    onChanged: () -> Unit,
    onGone: () -> Unit,
) {
    val app = LocalApp.current
    val toast = LocalToast.current
    val scope = rememberCoroutineScope()
    val head = rememberApi("photos-album", id, version) { it.api.get(albumPath(id) + "?limit=1").decode<AlbumHead>() }
    val pager = rememberPager<MediaHit>(id, version, pageSize = PHOTOS_PAGE_SIZE, keyOf = { it.id ?: it.path }) { a, req ->
        a.api.get(Paging.path(albumPath(id), req)).toPage("items", loadedBefore = req.offset)
    }
    val sel = remember(id) { PhotoSelection() }
    val albums = rememberApi("photos-albums-flags", version) {
        runCatching { it.api.get("/api/photos/albums").decode<PhotoAlbums>() }.getOrNull()
    }
    var renaming by remember { mutableStateOf(false) }
    var deleting by remember { mutableStateOf(false) }
    val album = head.data?.album
    if (album == null) {
        if (head.error != null) EmptyState(ALBUM_GONE_TITLE, ALBUM_GONE_LINE) else LoadingState()
        return
    }
    fun act(what: String, block: suspend () -> Unit) {
        scope.launch {
            try {
                block()
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                toast(failureText(what, e))
            }
        }
    }
    PhotoPagedGrid(
        pager, "photos", onOpen, onInfo, sel = sel,
        empty = ALBUM_EMPTY_TITLE to (if (album.can_change_items) ALBUM_EMPTY_CAN_ADD else null),
    ) {
        item(key = "album-head", span = { GridItemSpan(maxLineSpan) }) {
            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(album.name, style = MaterialTheme.typography.titleMedium, color = Domovoi.colors.fg,
                    modifier = Modifier.semantics { heading() })
                Muted(albumWho(album))
                album.follows?.let { Muted(followsLine(it)) }
                if (album.shared_with.isNotEmpty()) Muted(sharedWithLine(album.shared_with))
                if (album.can_edit) {
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedButton(onClick = { renaming = true }) { Text("rename", color = Domovoi.colors.fg) }
                        if (album.private) {
                            OutlinedButton(onClick = {
                                act("Changing who sees it") {
                                    PhotosOrganizeApi.change(app, id, mapOf("private" to false)); onChanged()
                                }
                            }) { Text("show to everyone at home", color = Domovoi.colors.fg) }
                        } else if (album.mine) {
                            OutlinedButton(onClick = {
                                act("Changing who sees it") {
                                    PhotosOrganizeApi.change(app, id, mapOf("private" to true)); onChanged()
                                }
                            }) { Text(PRIVATE_ALBUM_LABEL, color = Domovoi.colors.fg) }
                        }
                        OutlinedButton(onClick = { deleting = true }) { Text("delete album", color = Domovoi.colors.err) }
                    }
                }
                SelectBar(sel, canAdd = albums.data?.can_create == true, album = album, onChanged = onChanged)
            }
        }
    }
    if (renaming) {
        PromptDialog(
            title = "Rename the album",
            initial = album.name,
            confirmLabel = "rename",
            onConfirm = { name -> act("Renaming") { PhotosOrganizeApi.change(app, id, mapOf("name" to name.take(ALBUM_NAME_MAX))); onChanged() } },
            onDismiss = { renaming = false },
        )
    }
    if (deleting) {
        ConfirmDialog(
            title = deleteAlbumTitle(album.name),
            body = DELETE_ALBUM_BODY,
            confirmLabel = "delete album",
            destructive = true,
            onConfirm = { act("Deleting the album") { PhotosOrganizeApi.delete(app, id); onChanged(); onGone() } },
            onDismiss = { deleting = false },
        )
    }
}

// ─── favorites ───────────────────────────────────────────────────────────

/** Favorites: Mine (when this phone is someone's) and "Liked by X" for everyone else who liked something. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun FavoritesTab(picked: Long?, onPick: (Long) -> Unit, version: Int, onOpen: (PhotoItem) -> Unit, onInfo: (PhotoItem) -> Unit) {
    val doc = rememberApi("photos-likers", version) { it.api.get("/api/photos/favorites/people").decode<FavoritePeople>() }
    val data = doc.data
    val who = favoritesWho(picked, data)
    val pager = rememberPager<MediaHit>(who, version, pageSize = PHOTOS_PAGE_SIZE, keyOf = { it.id ?: it.path }) { a, req ->
        if (who == null) com.domovoi.app.net.Page(emptyList(), 0, false, null)
        else a.api.get(Paging.path(favoritesPath(who), req)).toPage("items", loadedBefore = req.offset)
    }
    when {
        data == null && doc.error != null -> { EmptyState("couldn’t load the favorites", doc.error); return }
        data == null -> { LoadingState(); return }
    }
    val choices = favoriteChoices(data!!)
    val empty = when {
        who == null -> null
        who == data.me -> FAVORITES_MINE_EMPTY_TITLE to FAVORITES_MINE_EMPTY_LINE
        else -> favoritesTheirsEmpty(data.people.firstOrNull { it.id == who }?.name) to null
    }
    PhotoPagedGrid(pager, "photos", onOpen, onInfo, empty = empty) {
        item(key = "whose", span = { GridItemSpan(maxLineSpan) }) {
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                choices.forEach { (id, label) ->
                    FilterChip(
                        selected = who == id,
                        onClick = { onPick(id) },
                        label = { Text(label, maxLines = 1, overflow = TextOverflow.Ellipsis) },
                        colors = FilterChipDefaults.filterChipColors(
                            selectedContainerColor = Domovoi.colors.brandSoft,
                            selectedLabelColor = Domovoi.colors.fg,
                            labelColor = Domovoi.colors.fgMuted,
                        ),
                    )
                }
            }
        }
        if (who == null) item(key = "pick", span = { GridItemSpan(maxLineSpan) }) { EmptyState(FAVORITES_PICK_TITLE, FAVORITES_PICK_LINE) }
    }
}

// ─── places ──────────────────────────────────────────────────────────────

/** Places: "At home", the towns, "No town found". */
@Composable
internal fun PlacesTab(onPlace: (PlaceKey) -> Unit) {
    val doc = rememberApi("photos-places") { it.api.get("/api/photos/places").decode<PhotoPlaces>() }
    val data = doc.data
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp, vertical = 8.dp)) {
        when {
            data == null && doc.status == 409 -> { EmptyState(PLACES_OFF_TITLE, PLACES_OFF_LINE); return@Column }
            data == null && doc.error != null -> { EmptyState("couldn’t load the places", doc.error); return@Column }
            data == null -> { LoadingState(); return@Column }
        }
        val home = data!!.at_home?.count ?: 0
        if (home > 0) {
            CoverRow(null, "At home", photosCount(home), onClick = { onPlace(PlaceKey.AtHome) }) {
                Icon(Icons.Outlined.Home, contentDescription = null, tint = Domovoi.colors.fgMuted)
            }
        }
        data.places.forEach { t -> CoverRow(t.cover, t.name, photosCount(t.count), onClick = { onPlace(PlaceKey.Town(t.name)) }) }
        if (data.no_town > 0) {
            CoverRow(null, "No town found", photosCount(data.no_town), onClick = { onPlace(PlaceKey.NoTown) }) {
                Icon(Icons.Outlined.LocationOff, contentDescription = null, tint = Domovoi.colors.fgMuted)
            }
        }
        if (data.places.isEmpty() && home == 0 && data.no_town == 0) EmptyState(PLACES_EMPTY_TITLE, PLACES_EMPTY_LINE)
    }
}

@Composable
internal fun PlacePage(key: PlaceKey, onOpen: (PhotoItem) -> Unit, onInfo: (PhotoItem) -> Unit) {
    val path = placeItemsPath(key)
    val pager = rememberPager<MediaHit>(path, pageSize = PHOTOS_PAGE_SIZE, keyOf = { it.id ?: it.path }) { a, req ->
        a.api.get(Paging.path(path, req)).toPage("items", loadedBefore = req.offset)
    }
    PhotoPagedGrid(pager, "photos", onOpen, onInfo, empty = "nothing here now" to null)
}

// ─── More like this ──────────────────────────────────────────────────────

/** More like this: 30 at a time, a "load more" button (never on its own as it scrolls), at most 300. */
@Composable
internal fun SimilarPage(id: Long, onOpen: (PhotoItem) -> Unit, onInfo: (PhotoItem) -> Unit) {
    val path = similarPath(id)
    val pager = rememberPager<MediaHit>(path, pageSize = SIMILAR_PAGE, keyOf = { it.id ?: it.path }) { a, req ->
        a.api.get(Paging.path(path, req)).toPage("items", loadedBefore = req.offset)
    }
    val paged by pager.state.collectAsState()
    if (paged.items.isEmpty() && paged.error != null) {
        EmptyState(SIMILAR_OFF_TITLE, paged.error)
        return
    }
    PhotoPagedGrid(
        pager, "photos", onOpen, onInfo, autoLoad = false,
        empty = SIMILAR_EMPTY_TITLE to SIMILAR_EMPTY_LINE,
        footer = { s -> if (similarCapped(s.extra)) Muted(SIMILAR_CAPPED) },
    )
}

/** The answer's `capped`: More like this stopped at its 300. */
internal fun similarCapped(extra: JsonObject?): Boolean = (extra?.get("capped") as? JsonPrimitive)?.booleanOrNull == true

// ─── On this day ─────────────────────────────────────────────────────────

/**
 * "On this day": photos from this day in earlier years, a row per year.
 * [compact] (the Home card) shows six of each and no "See all"; the Timeline
 * shows the twelve the server sends and "See all" for the rest of that day.
 * Draws nothing when there are none.
 */
@Composable
internal fun MemoriesStrip(compact: Boolean, groups: List<MemoryGroup>?, onOpen: (PhotoItem) -> Unit, onSeePhotos: (() -> Unit)? = null) {
    val app = LocalApp.current
    val scope = rememberCoroutineScope()
    val all = remember { mutableStateMapOf<Int, List<MediaHit>>() }
    val shown = groups.orEmpty()
    if (shown.isEmpty()) return
    Column(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Text(MEMORIES_TITLE, style = MaterialTheme.typography.titleSmall, color = Domovoi.colors.fg, modifier = Modifier.semantics { heading() })
        shown.forEach { g ->
            val hits = all[g.year] ?: g.items
            val items = hits.photosOnly().map { it.toItem() }.let { if (compact) it.take(6) else it }
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(g.title, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold, color = Domovoi.colors.fg,
                    maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f, fill = false))
                Muted(photosCount(g.count))
                if (!compact && memoryHasMore(g, hits.size)) {
                    TextButton(onClick = {
                        scope.launch {
                            // A failure leaves the strip as it is.
                            runCatching { app.api.get(memoriesPath(g.year)).decode<PhotoMemories>() }
                                .getOrNull()?.groups?.firstOrNull()?.let { all[g.year] = it.items }
                        }
                    }) { Text("see all", color = Domovoi.colors.brand) }
                }
                if (compact && onSeePhotos != null) {
                    TextButton(onClick = onSeePhotos) { Text("see in Photos", color = Domovoi.colors.brand) }
                }
            }
            LazyRow(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                items(items, key = { it.key }) { PhotoTile(it, onOpen, onOpen, modifier = Modifier.size(88.dp)) }
            }
        }
    }
}

// ─── the details sheet's part ────────────────────────────────────────────

/**
 * The heart (only where the server says this phone may: `can_like`), who
 * liked it, the albums it is in, "Add to album" (`can_organize`) and "More
 * like this" (`similar`, a photo, understanding on).
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun OrganizeSection(d: MediaDetails, onAlbum: (Long) -> Unit, onSimilar: (Long) -> Unit, onChanged: () -> Unit = {}) {
    val app = LocalApp.current
    val toast = LocalToast.current
    val scope = rememberCoroutineScope()
    val id = d.id ?: return
    var fav by remember(id) { mutableStateOf(d.favorite) }
    var liked by remember(id) { mutableStateOf(d.liked_by) }
    var albums by remember(id) { mutableStateOf(d.albums) }
    var adding by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    val similar = offersSimilar(d)
    // From a friend house (1.6.0)? Read once; "Send to a friend" waits for
    // the answer, so a received photo never shows it, not even briefly.
    var received by remember(id) { mutableStateOf<ReceivedPhoto?>(null) }
    var receivedKnown by remember(id) { mutableStateOf(d.kind == "video") }
    val available = rememberShareAvailable()
    androidx.compose.runtime.LaunchedEffect(id) {
        if (d.kind == "video") return@LaunchedEffect
        runCatching { app.api.get(itemAlbumsPath(id)).decode<ItemAlbums>() }.getOrNull()?.let {
            received = it.received
            receivedKnown = true
        }
    }
    val canSend = d.kind != "video" && receivedKnown &&
        com.domovoi.app.friendhouses.fhMaySendPhoto(available, received = received != null)
    var sending by remember { mutableStateOf(false) }
    received?.let { ReceivedMark(id, it, onChanged) }
    if (d.can_like || d.can_organize || similar || canSend) {
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            if (d.can_like) {
                OutlinedButton(
                    enabled = !busy,
                    onClick = {
                        busy = true
                        scope.launch {
                            try {
                                val r = PhotosOrganizeApi.heart(app, id, !fav)
                                fav = r.favorite
                                r.liked_by?.let { liked = it }
                                onChanged()
                            } catch (e: CancellationException) {
                                throw e
                            } catch (e: Exception) {
                                toast(failureText("Liking it", e))
                            } finally {
                                busy = false
                            }
                        }
                    },
                    modifier = Modifier.semantics { this.selected = fav },
                ) {
                    Icon(
                        if (fav) Icons.Filled.Favorite else Icons.Outlined.FavoriteBorder,
                        contentDescription = null, tint = if (fav) Domovoi.colors.err else Domovoi.colors.fg, modifier = Modifier.size(16.dp),
                    )
                    Text(" " + heartLabel(fav), color = Domovoi.colors.fg)
                }
            }
            if (d.can_organize) OutlinedButton(onClick = { adding = true }) { Text("add to album", color = Domovoi.colors.fg) }
            if (similar) OutlinedButton(onClick = { onSimilar(id) }) { Text("more like this", color = Domovoi.colors.fg) }
            if (canSend) {
                OutlinedButton(onClick = { sending = true }) {
                    Text(com.domovoi.app.friendhouses.FhShareWords.SEND.lowercase(), color = Domovoi.colors.fg)
                }
            }
        }
    }
    likedByLine(liked)?.let { Muted(it) }
    if (albums.isNotEmpty()) {
        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Muted("In")
            albums.forEach { a ->
                Text(
                    a.name + if (a.private) " · only me" else "",
                    style = MaterialTheme.typography.bodyMedium,
                    color = Domovoi.colors.brand,
                    modifier = Modifier.clickable { onAlbum(a.id) }.padding(vertical = 2.dp),
                )
            }
        }
    }
    val avail = available
    if (sending && avail != null) {
        SendToFriendDialog(listOf(id), avail) { done ->
            sending = false
            done?.let { toast(it) }
        }
    }
    if (adding) {
        AddToAlbumDialog(listOf(id)) { done ->
            adding = false
            if (done != null) {
                toast(done)
                onChanged()
                scope.launch {
                    runCatching { app.api.get(itemAlbumsPath(id)).decode<ItemAlbums>() }.getOrNull()?.let { albums = it.albums }
                }
            }
        }
    }
}
