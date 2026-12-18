package com.domovoi.app.ui.screens.photos

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.grid.rememberLazyGridState
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Folder
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.net.Paging
import com.domovoi.app.net.toPage
import com.domovoi.app.ui.components.EmptyState
import com.domovoi.app.ui.components.FILES_CHANGED
import com.domovoi.app.ui.components.LoadMoreNearEnd
import com.domovoi.app.ui.components.LoadingState
import com.domovoi.app.ui.components.PagedFooter
import com.domovoi.app.ui.components.rememberPager
import com.domovoi.app.ui.theme.Domovoi

/*
 * Folders: the folders in the Pictures library, as Files lists them
 * (GET /api/files/browse, newest first, a page at a time). A folder is how
 * a house already groups its pictures on disk (a trip, a year, Phone
 * backups); albums (PhotoAlbums.kt) are Domovoi's own hand-picked sets and
 * never move a file. A folder shows its folders first, then its photos
 * (photos only: a video in Pictures, a phone's clip, is on the Videos
 * screen); a tile opens the same details as the timeline (found by its
 * library and path, "not looked at yet" when the catalogue hasn't got it).
 */

/** The empty Folders tab's line. */
internal const val FOLDERS_EMPTY_LINE = "The folders in the Pictures library show here. Files moves pictures into them."

/** The title of the folder at [path]: its folder's name, "Pictures" at the top. */
internal fun folderTitle(path: String): String = path.trimEnd('/').substringAfterLast('/').ifBlank { "Pictures" }

/** The folder above [path], or null at the top. */
internal fun folderUp(path: String): String? =
    if (path.isBlank()) null else path.trimEnd('/').substringBeforeLast('/', missingDelimiterValue = "")

@Composable
internal fun FolderPage(
    path: String,
    onFolder: (String) -> Unit,
    onOpen: (PhotoItem) -> Unit,
    onInfo: (PhotoItem) -> Unit,
) {
    val app = LocalApp.current
    val pager = rememberPager<FolderEntry>(path, pageSize = PHOTOS_PAGE_SIZE, keyOf = { it.rel }, eventTypes = setOf(FILES_CHANGED)) { a, req ->
        a.api.get(Paging.path(folderPath(path, a.prefs.deviceId), req)).toPage("entries", loadedBefore = req.offset)
    }
    val paged by pager.state.collectAsState()
    val grid = rememberLazyGridState()
    LoadMoreNearEnd(grid, pager)
    val shown = paged.items.filter { it.inFolder() }
    val folders = shown.filter { it.is_dir }
    val files = shown.filter { !it.is_dir }
    LazyVerticalGrid(
        state = grid,
        columns = GridCells.Adaptive(104.dp),
        contentPadding = PaddingValues(16.dp),
        horizontalArrangement = Arrangement.spacedBy(4.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
        modifier = Modifier.fillMaxSize(),
    ) {
        if (!paged.loaded && paged.loading) {
            item(key = "loading", span = { GridItemSpan(maxLineSpan) }) { LoadingState() }
        }
        items(folders, key = { "d${it.rel}" }, span = { GridItemSpan(maxLineSpan) }) { f ->
            Row(
                Modifier.fillMaxWidth().clickable { onFolder(f.rel) }.padding(vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Icon(Icons.Outlined.Folder, contentDescription = null, tint = Domovoi.colors.brand, modifier = Modifier.size(22.dp))
                Text(f.name, style = MaterialTheme.typography.bodyLarge, color = Domovoi.colors.fg,
                    maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        }
        items(files, key = { "f${it.rel}" }) { e -> PhotoTile(e.toItem(PICTURES_LIBRARY), onOpen, onInfo) }
        if (paged.loaded && shown.isEmpty() && !paged.hasMore && paged.error == null) {
            item(key = "empty", span = { GridItemSpan(maxLineSpan) }) {
                EmptyState(
                    if (path.isBlank()) "no folders yet" else "nothing in this folder",
                    FOLDERS_EMPTY_LINE,
                )
            }
        }
        item(key = "footer", span = { GridItemSpan(maxLineSpan) }) {
            PagedFooter(paged, "items", pager::retry, pager::loadMore)
        }
    }
}
