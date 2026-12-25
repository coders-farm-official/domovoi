package com.domovoi.app.ui.screens.photos

import kotlinx.coroutines.flow.map
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.Lifecycle
import androidx.activity.compose.BackHandler
import kotlinx.coroutines.withContext
import kotlinx.coroutines.Dispatchers
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.layout.heightIn
import kotlinx.serialization.json.put
import kotlinx.serialization.json.buildJsonObject
import kotlinx.coroutines.launch
import kotlinx.coroutines.CancellationException
import com.domovoi.app.ui.components.DomovoiCard
import com.domovoi.app.net.ServerChangedException
import com.domovoi.app.data.ServerCredentials
import com.domovoi.app.LocalToast
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.grid.rememberLazyGridState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.ScrollableTabRow
import androidx.compose.material3.Tab
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.net.AdminSession
import com.domovoi.app.net.LocalSharedScreen
import com.domovoi.app.net.Paging
import com.domovoi.app.net.decode
import com.domovoi.app.net.rememberApi
import com.domovoi.app.net.toPage
import com.domovoi.app.ui.components.EmptyState
import com.domovoi.app.ui.components.ErrorState
import com.domovoi.app.ui.components.LoadMoreNearEnd
import com.domovoi.app.ui.components.LoadingState
import com.domovoi.app.ui.components.PageHeader
import com.domovoi.app.ui.components.PagedFooter
import com.domovoi.app.ui.components.rememberPager
import com.domovoi.app.ui.screens.videos.FeedVideo
import com.domovoi.app.ui.screens.videos.VideoFeedPlayer
import com.domovoi.app.ui.theme.Domovoi
import java.time.YearMonth

/*
 * Photos (1.6.0): the dashboard's Photos page and its People tab on the
 * phone (PhotosModels.kt and PhotoOrganizeModels.kt list the routes).
 * Photos only (owner, 2026-12-06): videos, a phone's clips in Pictures
 * among them, are on the Videos screen, so there is no photos / videos
 * filter here. Tabs, in the owner's order:
 *
 *  - timeline: every photo the house has found by date taken, newest
 *    first, under month headings (/api/photos/timeline, a month jump from
 *    /api/photos/months), "On this day" above it, and the dashboard's
 *    search ("dog at the beach", /api/media/search?kind=image); select
 *    mode adds to an album;
 *  - favorites: Mine, or "Liked by X" (never on a shared screen);
 *  - albums: Domovoi's own hand-picked albums (PhotoOrganize.kt);
 *  - folders: the folders in Pictures and the photos in them (PhotoFolders.kt);
 *  - people: the faces (PhotoFaces.kt), the old Faces page as a tab here,
 *    only while "Recognize faces" is on as the server says (a refusal or
 *    no answer means hidden) and never on a shared screen. There is no
 *    other way in: no Faces screen in the drawer or on the bar;
 *  - places: by town, only while photo locations are on and never on a
 *    shared screen.
 *
 * A photo opens its details (PhotoDetails.kt: open full size, share, the
 * heart, add to album, More like this, delete for an admin). A person's
 * page (unchanged) still lists their videos too: there a video plays (the
 * Videos feed's player) and its Info opens its details. Every control that
 * changes something shows only when the server's answer says this phone may
 * (can_like, can_organize, can_create, can_change_items, can_edit,
 * can_make_private).
 */

@Composable
fun PhotosScreen() {
    val app = LocalApp.current
    val shared = LocalSharedScreen.current
    val adminState by app.admin.state.collectAsState()
    val admin = adminState is AdminSession.State.SignedIn
    val ready = rememberThumbReady(app)
    val server by app.prefs.serverUrl.collectAsState()
    val identity = app.prefs.personScope.observed
    val adminHeld = adminState !is AdminSession.State.SignedOut
    val storedSort by app.prefs.photosSort.collectAsState()
    val scope = rememberCoroutineScope()
    val toast = LocalToast.current
    // The faces' pictures: in memory only, gone with the screen.
    val crops = remember {
        FaceCrops(scope, app::houseKey, { id, at -> app.api.picture(facePicturePath(id), onlyTo = at)?.let { withContext(Dispatchers.Default) { decodeFace(it) } } })
    }
    // "Same person?" and its Undo, kept while Photos is up.
    val same = remember {
        SamePerson(
            keyNow = app::houseKey,
            now = System::currentTimeMillis,
            launch = { block -> app.scope.launch { block() } },
            send = { path, body, at -> app.api.post(path, body, onlyTo = at) },
        )
    }
    // Admin kept today asks for the fingerprint or face here (a delete, a
    // forget): this screen is where the prompt shows.
    val context = LocalContext.current
    DisposableEffect(context) {
        app.adminLocker.promptHost = context
        onDispose { if (app.adminLocker.promptHost === context) app.adminLocker.promptHost = null }
    }

    val mu = rememberApi("photos-mu", eventTypes = setOf("media_understanding.changed")) {
        muFrom(it.api.get("/api/media-understanding"))
    }
    // Faces: asked only off a shared screen, as the dashboard's launcher asks.
    val faces = rememberApi("photos-faces", shared, eventTypes = setOf("media_understanding.changed")) {
        if (shared) null else runCatching { it.api.get("/api/faces/status").decode<FacesStatus>() }.getOrNull()
    }
    val understandingOn = mu.data?.settings?.enabled == true
    // A house that can't sort gets no order control, and is sent no order.
    val sortable = mu.data?.current == true
    val sort = if (sortable) PhotosSort.of(storedSort) else PhotosSort.Newest
    val facePictures = serverCrops(mu.data?.current, mu.error != null)
    val facesOn = facesShown(faces.data?.enabled, shared)
    val placesOn = mu.data?.settings?.places == true
    val tabs = photosTabs(facesOn, shared, placesOn)

    var tabName by rememberSaveable { mutableStateOf(PhotosTab.Timeline.label) }
    val tab = tabs.firstOrNull { it.label == tabName } ?: PhotosTab.Timeline
    var folderAt by rememberSaveable { mutableStateOf("") }
    var albumId by rememberSaveable { mutableStateOf<Long?>(null) }
    var placeAt by rememberSaveable { mutableStateOf<String?>(null) }
    var likedBy by rememberSaveable { mutableStateOf<Long?>(null) }
    var similarOf by rememberSaveable { mutableStateOf<Long?>(null) }
    var personId by rememberSaveable { mutableStateOf<Long?>(null) }
    var groupId by rememberSaveable { mutableStateOf<Long?>(null) }
    var open by remember { mutableStateOf<PhotoItem?>(null) }
    var playing by remember { mutableStateOf<Pair<PhotoItem, Double>?>(null) }
    // Moves on every album change, so the lists that show albums read again.
    var albumsVersion by remember { mutableIntStateOf(0) }
    val albumsChanged: () -> Unit = { albumsVersion++ }

    // The timeline's list lives here so a delete in the details can take
    // its tile away at once.
    var query by rememberSaveable { mutableStateOf("") }
    var asked by rememberSaveable { mutableStateOf("") }
    var monthAt by rememberSaveable { mutableStateOf("") }
    val month = runCatching { YearMonth.parse(monthAt) }.getOrNull()
    val totals = totals(mu.data)
    val listReady = mu.data != null && totals.total > 0
    val timeline = rememberPager<MediaHit>(asked, month, sort, listReady, pageSize = PHOTOS_PAGE_SIZE, keyOf = { it.id ?: "${it.library_id}/${it.path}" }) { a, req ->
        if (!listReady) com.domovoi.app.net.Page(emptyList(), 0, false, null)
        // The Timeline by date taken; the search by what matched best.
        else a.api.get(Paging.path(if (asked.isBlank()) timelinePath(month, sort) else searchPath(asked), req))
            .toPage("items", loadedBefore = req.offset)
    }
    val sel = remember { PhotoSelection() }

    val openItem: (PhotoItem) -> Unit = { item -> if (item.video) playing = item to (item.atS ?: 0.0) else open = item }
    val info: (PhotoItem) -> Unit = { open = it }
    // The face pictures go on leaving People (or a person or group page), on
    // another house or asker, and when admin is signed out.
    val inPeople = facesOn && (personId != null || groupId != null || tab == PhotosTab.People)
    DisposableEffect(inPeople, server, identity, facePictures) { onDispose { crops.clear() } }
    DisposableEffect(adminHeld) { onDispose { if (adminHeld) crops.clear() } }
    val pickTab: (PhotosTab) -> Unit = { t ->
        tabName = t.label
        personId = null; groupId = null; albumId = null; placeAt = null; similarOf = null
        sel.stop()
    }

    CompositionLocalProvider(LocalThumbReady provides ready, LocalFaceCrops provides crops, LocalServerCrops provides facePictures) {
        Box(Modifier.fillMaxSize()) {
            Column(Modifier.fillMaxSize()) {
                Column(Modifier.padding(start = 16.dp, end = 16.dp, top = 16.dp)) {
                    PageHeader(
                        "Photos",
                        if (tab == PhotosTab.People) "the people in your photos and videos; only this household sees them"
                        else "your photos, by what is in them and when",
                    )
                    if (tabs.size > 1) {
                        ScrollableTabRow(
                            selectedTabIndex = tabs.indexOf(tab).coerceAtLeast(0),
                            containerColor = Color.Transparent,
                            contentColor = Domovoi.colors.fg,
                            edgePadding = 0.dp,
                        ) {
                            tabs.forEach { t ->
                                Tab(
                                    selected = tab == t,
                                    onClick = { pickTab(t) },
                                    text = {
                                        Text(t.label, style = MaterialTheme.typography.labelLarge,
                                            color = if (tab == t) Domovoi.colors.fg else Domovoi.colors.fgMuted)
                                    },
                                )
                            }
                        }
                    }
                }
                HouseNoticeCard(Modifier.padding(horizontal = 16.dp, vertical = 4.dp))
                val person = personId
                val group = groupId
                val album = albumId
                val place = PlaceKey.of(placeAt)
                val like = similarOf
                when {
                    // A person or group opened from a tile's details shows on
                    // any tab: the faces pages are reached from there too.
                    person != null && facesOn -> SubPage("all faces", onBack = { personId = null }) {
                        PersonPage(person, openItem, info, onGone = { personId = null })
                    }
                    group != null && facesOn -> SubPage("all faces", onBack = { groupId = null }) {
                        GroupPage(group, onPerson = { groupId = null; personId = it }, onGone = { groupId = null })
                    }
                    // More like this, from a photo's details: hidden with understanding off.
                    like != null && understandingOn -> SubPage(SIMILAR_TITLE, onBack = { similarOf = null }) {
                        SimilarPage(like, openItem, info)
                    }
                    // An album, from the Albums tab or a photo's details.
                    album != null -> SubPage("all albums", onBack = { albumId = null; sel.stop() }) {
                        AlbumPage(album, albumsVersion, openItem, info, onChanged = albumsChanged, onGone = { albumId = null })
                    }
                    tab == PhotosTab.People -> PeopleOverview({ personId = it }, { groupId = it }, faces.data, same)
                    tab == PhotosTab.Favorites -> FavoritesTab(likedBy, { likedBy = it }, albumsVersion, openItem, info)
                    tab == PhotosTab.Albums -> AlbumsTab(albumsVersion, onAlbum = { albumId = it }, onChanged = albumsChanged)
                    tab == PhotosTab.Places -> {
                        if (place != null) {
                            SubPage(placeTitle(place), onBack = { placeAt = null }) { PlacePage(place, openItem, info) }
                        } else PlacesTab(onPlace = { placeAt = it.saved() })
                    }
                    tab == PhotosTab.Folders -> {
                        val up = folderUp(folderAt)
                        if (up != null) {
                            SubPage(folderTitle(folderAt), onBack = { folderAt = up }) {
                                FolderPage(folderAt, { folderAt = it }, openItem, info)
                            }
                        } else FolderPage(folderAt, { folderAt = it }, openItem, info)
                    }
                    else -> Timeline(
                        mu = mu, admin = admin, pager = timeline,
                        query = query, onQuery = { query = it.take(PHOTOS_QUERY_MAX) },
                        asked = asked, onAsk = { asked = query.trim(); sel.stop() }, onClear = { query = ""; asked = "" },
                        month = month, onMonth = { monthAt = it?.let(::monthParam).orEmpty() },
                        sort = sort, sortable = sortable, onSort = { app.prefs.setPhotosSort(it.key) },
                        smallAdmin = adminHeld && !shared, toast = toast,
                        sel = sel, albumsVersion = albumsVersion, onAlbumsChanged = albumsChanged,
                        onOpen = openItem, onInfo = info,
                    )
                }
            }

            open?.let { item ->
                PhotoDetailsPane(
                    item,
                    onClose = { open = null },
                    onPlayAt = if (item.video) ({ at -> open = null; playing = item to at }) else null,
                    onPerson = { open = null; personId = it },
                    onGroup = { open = null; groupId = it },
                    onDeleted = { gone ->
                        open = null
                        timeline.remove(gone.id ?: "${gone.libraryId}/${gone.path}")
                    },
                    onAlbum = { open = null; similarOf = null; albumId = it },
                    onSimilar = { open = null; albumId = null; similarOf = it },
                    onChanged = albumsChanged,
                )
            }

            playing?.let { (item, at) ->
                VideoFeedPlayer(
                    videos = listOf(
                        FeedVideo(
                            key = item.key,
                            title = item.name,
                            uri = app.api.absolute(streamPath(item.libraryId, item.path)),
                            posterModel = app.api.absolute(thumbPath(item.libraryId, item.path, video = true)),
                        ),
                    ),
                    startIndex = 0,
                    resumeSec = at.toLong(),
                    onClose = { playing = null },
                )
            }
        }
    }
}

/** A page inside a tab with a way back (BackHandler, and the arrow). */
@Composable
private fun SubPage(backLabel: String, onBack: () -> Unit, content: @Composable () -> Unit) {
    BackHandler(onBack = onBack)
    Column(Modifier.fillMaxSize()) {
        Row(Modifier.padding(horizontal = 4.dp), verticalAlignment = Alignment.CenterVertically) {
            IconButton(onClick = onBack) {
                Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "back", tint = Domovoi.colors.fg)
            }
            Text(backLabel, style = MaterialTheme.typography.titleSmall, color = Domovoi.colors.fg,
                maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.semantics { heading() })
        }
        content()
    }
}

@Composable
private fun Timeline(
    mu: com.domovoi.app.net.ApiState<MediaUnderstanding>,
    admin: Boolean,
    pager: com.domovoi.app.net.Pager<MediaHit>,
    query: String,
    onQuery: (String) -> Unit,
    asked: String,
    onAsk: () -> Unit,
    onClear: () -> Unit,
    month: YearMonth?,
    onMonth: (YearMonth?) -> Unit,
    sort: PhotosSort,
    sortable: Boolean,
    onSort: (PhotosSort) -> Unit,
    /** Pause and Resume of the small pictures: admin's. */
    smallAdmin: Boolean,
    toast: (String) -> Unit,
    sel: PhotoSelection,
    albumsVersion: Int,
    onAlbumsChanged: () -> Unit,
    onOpen: (PhotoItem) -> Unit,
    onInfo: (PhotoItem) -> Unit,
) {
    val data = mu.data
    val searching = asked.isNotBlank()
    val small = data?.small_pictures
    // Read again while some are left, only while the screen is visible.
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LaunchedEffect(smallPolls(small), lifecycle) {
        if (smallPolls(small)) {
            val visible = lifecycle.currentStateFlow.map { it.isAtLeast(Lifecycle.State.STARTED) }
            pollWhileVisible(visible, SMALL_POLL_MS) { mu.refresh() }
        }
    }
    // The month jump, "On this day", and whether this phone may add to albums.
    val months = rememberApi("photos-months", data != null) {
        if (data == null) null else runCatching { it.api.get(MONTHS_PATH).decode<PhotoMonths>().months }.getOrNull()
    }
    val memories = rememberApi("photos-memories", data != null) {
        if (data == null) null else runCatching { it.api.get(memoriesPath(null)).decode<PhotoMemories>().groups }.getOrNull()
    }
    val albums = rememberApi("photos-albums-can", albumsVersion) {
        runCatching { it.api.get("/api/photos/albums").decode<PhotoAlbums>() }.getOrNull()
    }
    when {
        data == null && mu.error != null -> {
            // The household's photos are for paired phones (a guest gets 401).
            ErrorState(mu.error, mu.refresh, title = "couldn’t load the household’s photos")
            return
        }
        data == null -> { LoadingState(); return }
        totals(data).total == 0 -> {
            val (title, line) = notReady(data, admin)
            EmptyState(title, line + " ($PHOTOS_SETTINGS_WHERE)")
            return
        }
    }
    val paged by pager.state.collectAsState()
    // Photos only: a video the server sends anyway is left off (it is on the Videos screen).
    val items = paged.items.photosOnly().map { it.toItem() }
    val runs = monthRuns(items, byMonth = !searching)
    val grid = rememberLazyGridState()
    LoadMoreNearEnd(grid, pager)
    LazyVerticalGrid(
        state = grid,
        columns = GridCells.Adaptive(104.dp),
        contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 8.dp, bottom = 16.dp),
        horizontalArrangement = Arrangement.spacedBy(4.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
        modifier = Modifier.fillMaxSize(),
    ) {
        progressLine(data, admin)?.let { line -> item(key = "progress", span = { GridItemSpan(maxLineSpan) }) { Muted(line) } }
        if (smallShown(small) && small != null) item(key = "small", span = { GridItemSpan(maxLineSpan) }) {
            SmallPicturesRow(small, smallAdmin, toast, mu.refresh)
        }
        item(key = "search", span = { GridItemSpan(maxLineSpan) }) {
            OutlinedTextField(
                value = query,
                onValueChange = onQuery,
                singleLine = true,
                placeholder = { Text(SEARCH_HINT, color = Domovoi.colors.fgSubtle, maxLines = 1, overflow = TextOverflow.Ellipsis) },
                leadingIcon = { Icon(Icons.Filled.Search, contentDescription = null, tint = Domovoi.colors.fgMuted) },
                trailingIcon = if (asked.isNotEmpty() || query.isNotEmpty()) ({
                    IconButton(onClick = onClear) { Icon(Icons.Filled.Close, contentDescription = "clear", tint = Domovoi.colors.fgMuted) }
                }) else null,
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                keyboardActions = KeyboardActions(onSearch = { onAsk() }),
                modifier = Modifier.fillMaxWidth(),
            )
        }
        // The order is the Timeline's: a search is best match first.
        if (!searching && sortable) item(key = "order", span = { GridItemSpan(maxLineSpan) }) { SortControl(sort, onSort) }
        if (!searching) {
            item(key = "memories", span = { GridItemSpan(maxLineSpan) }) { MemoriesStrip(compact = false, memories.data, onOpen) }
            val ms = months.data.orEmpty()
            if (ms.size >= 2) item(key = "jump", span = { GridItemSpan(maxLineSpan) }) { MonthJump(ms, month, onMonth) }
        }
        item(key = "select", span = { GridItemSpan(maxLineSpan) }) {
            SelectBar(sel, canAdd = albums.data?.can_create == true, onChanged = onAlbumsChanged)
        }
        if (paged.loaded && items.isEmpty() && paged.error == null) {
            val (title, line) = emptyGrid(searching)
            item(key = "empty", span = { GridItemSpan(maxLineSpan) }) { EmptyState(title, line) }
        }
        runs.forEachIndexed { i, run ->
            if (!searching) {
                item(key = "m$i-${run.month}", span = { GridItemSpan(maxLineSpan) }) {
                    Text(
                        monthLabel(run.month),
                        style = MaterialTheme.typography.titleSmall,
                        color = Domovoi.colors.fg,
                        modifier = Modifier.padding(top = 10.dp, bottom = 2.dp).semantics { heading() },
                    )
                }
            }
            items(run.items, key = { it.key }) { tile ->
                val selecting = sel.selecting && tile.id != null
                PhotoTile(
                    tile,
                    onOpen = if (selecting) ({ t: PhotoItem -> t.id?.let(sel::toggle); Unit }) else onOpen,
                    onInfo = onInfo,
                    selecting = selecting,
                    selected = selecting && tile.id in sel.ids,
                )
            }
        }
        item(key = "footer", span = { GridItemSpan(maxLineSpan) }) {
            PagedFooter(paged, "photos", pager::retry, pager::loadMore)
        }
    }
}

/** "Jump to": the months that have photos, newest first, and "Newest" back to the top. */
@Composable
private fun MonthJump(months: List<PhotoMonth>, month: YearMonth?, onMonth: (YearMonth?) -> Unit) {
    var menu by remember { mutableStateOf(false) }
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        Muted("Jump to")
        Box {
            TextButton(onClick = { menu = true }) {
                Text(month?.let(::monthLabel) ?: "Newest", color = Domovoi.colors.brand)
            }
            DropdownMenu(expanded = menu, onDismissRequest = { menu = false }, containerColor = Domovoi.colors.raised) {
                DropdownMenuItem(text = { Text("Newest") }, onClick = { menu = false; onMonth(null) })
                months.forEach { m ->
                    DropdownMenuItem(text = { Text(monthChoice(m)) }, onClick = { menu = false; onMonth(m.yearMonth) })
                }
            }
        }
    }
}

/** "Order": newest or oldest first, remembered on this phone. */
@Composable
private fun SortControl(sort: PhotosSort, onSort: (PhotosSort) -> Unit) {
    var menu by remember { mutableStateOf(false) }
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        Muted(SORT_HEADING)
        Box {
            TextButton(onClick = { menu = true }, modifier = Modifier.semantics { contentDescription = "$SORT_SPOKEN, ${sort.label}" }) {
                Text(sort.label, color = Domovoi.colors.brand)
            }
            DropdownMenu(expanded = menu, onDismissRequest = { menu = false }, containerColor = Domovoi.colors.raised) {
                PhotosSort.entries.forEach { o ->
                    DropdownMenuItem(text = { Text(o.label) }, onClick = { menu = false; onSort(o) })
                }
            }
        }
    }
}

/** "Preparing small pictures: N of M", why it waits, and an admin's Pause or
 *  Resume, said only once the server answered. */
@Composable
private fun SmallPicturesRow(small: SmallPictures, admin: Boolean, toast: (String) -> Unit, refresh: () -> Unit) {
    val app = LocalApp.current
    var busy by remember { mutableStateOf(false) }
    Column {
        Muted("${smallLine(small)} ${smallReason(small)}")
        if (admin) TextButton(enabled = !busy, onClick = {
            busy = true
            val key = app.houseKey()
            app.scope.launch {
                try {
                    app.admin.act { h, srv ->
                        if (ServerCredentials.normalize(srv) != ServerCredentials.normalize(key.server)) throw ServerChangedException()
                        app.api.post(SMALL_PICTURES_PATH, buildJsonObject { put("paused", !small.paused) }, h, onlyTo = srv)
                    }
                    if (app.houseKey() == key) {
                        toast(smallDone(small))
                        refresh()
                    }
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    if (app.houseKey() == key) toast("not saved: ${whyNot(e, "save")}")
                } finally {
                    busy = false
                }
            }
        }) { Text(smallButton(small), color = Domovoi.colors.brand) }
    }
}

/** The server's notice after a forget or a delete: plain text, until
 *  dismissed, only to whom it was said ([noticeShows]). */
@Composable
internal fun HouseNoticeCard(modifier: Modifier = Modifier) {
    val app = LocalApp.current
    val held by app.houseNotice.collectAsState()
    val server by app.prefs.serverUrl.collectAsState()
    val shared = LocalSharedScreen.current
    // Reading `observed` draws this again when who the phone is changes.
    val generation = app.prefs.personScope.observed
    val notice = held?.takeIf { noticeShows(it, server, generation, app.prefs.personScope.key, shared) } ?: return
    DomovoiCard(modifier.fillMaxWidth()) {
        // Scrolls in its own box, so "dismiss" is never pushed off the screen.
        Text(notice.text, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg,
            modifier = Modifier.heightIn(max = 160.dp).verticalScroll(rememberScrollState())
                .semantics { liveRegion = LiveRegionMode.Polite })
        TextButton(onClick = { app.houseNotice.value = null }) { Text("dismiss", color = Domovoi.colors.brand) }
    }
}
