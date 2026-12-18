package com.domovoi.app.ui.screens.music

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.QueueMusic
import androidx.compose.material.icons.filled.Star
import androidx.compose.material3.Button
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.net.ApiException
import com.domovoi.app.net.ApiState
import com.domovoi.app.net.decode
import com.domovoi.app.net.failureText
import com.domovoi.app.ui.components.EmptyState
import com.domovoi.app.ui.components.ErrorState
import com.domovoi.app.ui.components.LoadingState
import com.domovoi.app.ui.components.launchAction
import com.domovoi.app.ui.components.relTime
import com.domovoi.app.ui.components.rememberStillComposed
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

/** Playlists tab — Favorites (virtual) pinned by the backend, then real
 *  playlists. Tap opens the PlaylistDrawer. Mirrors web PlaylistsTab: the
 *  list leads with "new playlist", which opens the web's form in place
 *  (name, description, emoji; [NewPlaylistPanel]). */
internal fun LazyListScope.playlistsTab(
    playlists: ApiState<List<Playlist>>,
    onSelect: (Playlist) -> Unit,
    /** Plays it in a room; null while no room can play (MUS-17/21). */
    onPlay: ((Playlist) -> Unit)?,
    /** A playlist made here: the screen opens it. */
    onCreated: (Playlist) -> Unit = onSelect,
) {
    val list = playlists.data.orEmpty()
    // The web shows "loading playlists…" alone until the first answer; after
    // that the button leads, whatever the list holds.
    if (!(playlists.loading && list.isEmpty())) {
        item(key = "pl-new") { NewPlaylistPanel(list.size, onRefresh = playlists.refresh, onCreated = onCreated) }
    }
    when {
        playlists.loading && list.isEmpty() -> item(key = "pl-loading") { LoadingState() }
        playlists.error != null && list.isEmpty() -> item(key = "pl-error") {
            ErrorState(playlists.error ?: "request failed", playlists.refresh)
        }
        list.isEmpty() -> item(key = "pl-empty") {
            EmptyState("no playlists yet", PLAYLISTS_EMPTY_HINT)
        }
        else -> items(list, key = { "pl-${it.id}" }) { p ->
            PlaylistRow(p, onClick = { onSelect(p) }, onPlay = onPlay?.let { play -> { play(p) } })
        }
    }
}

@Composable
internal fun PlaylistCover(p: Playlist, sizeDp: Int) {
    val coverBg = p.coverColor?.let { c ->
        runCatching { androidx.compose.ui.graphics.Color(android.graphics.Color.parseColor(c)) }.getOrNull()
    }
    Box(
        Modifier
            .size(sizeDp.dp)
            .background(
                when {
                    p.isVirtual -> Domovoi.colors.brandSoft
                    coverBg != null -> coverBg
                    else -> Domovoi.colors.sunken
                },
                RoundedCornerShape(8.dp),
            )
            .border(1.dp, Domovoi.colors.border, RoundedCornerShape(8.dp)),
        contentAlignment = Alignment.Center,
    ) {
        when {
            !p.coverEmoji.isNullOrBlank() && !p.isVirtual ->
                Text(p.coverEmoji, style = MaterialTheme.typography.titleMedium)
            p.isVirtual -> Icon(
                Icons.Filled.Star, contentDescription = null,
                tint = Domovoi.colors.brand, modifier = Modifier.size((sizeDp / 2).dp),
            )
            else -> Icon(
                Icons.Filled.QueueMusic, contentDescription = null,
                tint = Domovoi.colors.fgMuted, modifier = Modifier.size((sizeDp / 2).dp),
            )
        }
    }
}

@Composable
private fun PlaylistRow(p: Playlist, onClick: () -> Unit, onPlay: (() -> Unit)?) {
    Row(
        Modifier
            .fillMaxWidth()
            .clickable(onClick = onClick)
            .padding(vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        PlaylistCover(p, 36)
        Column(Modifier.weight(1f).padding(horizontal = 10.dp)) {
            Text(
                p.name,
                style = MaterialTheme.typography.titleSmall,
                color = Domovoi.colors.fg,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                when {
                    !p.description.isNullOrBlank() -> p.description
                    p.isVirtual -> "derived from your favorites"
                    else -> "${p.trackCount} track" + (if (p.trackCount == 1) "" else "s")
                },
                style = MaterialTheme.typography.bodySmall,
                color = Domovoi.colors.fgMuted,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
        Column(horizontalAlignment = Alignment.End) {
            Text(
                "${p.trackCount}",
                style = MaterialTheme.typography.labelMedium,
                fontFamily = FontFamily.Monospace,
                color = Domovoi.colors.fg,
            )
            Text(
                if (p.createdAt != null) relTime(p.createdAt) else "—",
                style = MaterialTheme.typography.labelSmall,
                fontFamily = FontFamily.Monospace,
                color = Domovoi.colors.fgSubtle,
            )
        }
        onPlay?.let { play -> SmallIconButton(Icons.Filled.PlayArrow, "play", tint = Domovoi.colors.fg) { play() } }
    }
    HorizontalDivider(color = Domovoi.colors.borderSoft)
}

/** The empty list's hint (the web's, with "tap" for "click"). */
internal const val PLAYLISTS_EMPTY_HINT =
    "create one above, tap + on a library row, or say \"make a new playlist called X\""

/** The server's limits on a new playlist (PlaylistCreate). */
internal const val PLAYLIST_NAME_MAX = 120
internal const val PLAYLIST_DESCRIPTION_MAX = 500
internal const val PLAYLIST_EMOJI_MAX = 4

/** "3 playlists", "1 playlist": the toolbar's count. */
internal fun playlistsCount(n: Int): String = "$n playlist" + if (n == 1) "" else "s"

/**
 * What the form posts to `POST /api/playlists` (the web's playlistFields):
 * the trimmed name, and each optional field trimmed or null when empty.
 * Null for a blank name: nothing is sent.
 */
internal fun newPlaylistBody(name: String, description: String, emoji: String): JsonObject? {
    val n = name.trim().take(PLAYLIST_NAME_MAX)
    if (n.isEmpty()) return null
    fun opt(v: String, max: Int) = v.trim().take(max).ifEmpty { null }?.let { JsonPrimitive(it) } ?: JsonNull
    return JsonObject(
        mapOf(
            "name" to JsonPrimitive(n),
            "description" to opt(description, PLAYLIST_DESCRIPTION_MAX),
            "cover_emoji" to opt(emoji, PLAYLIST_EMOJI_MAX),
        ),
    )
}

/**
 * A failed create in plain words: a name another playlist already has
 * (409; names are the household's, compared without case), else the app's
 * usual words (the server's sentence, or "(offline?)" when it can't be
 * reached).
 */
internal fun createPlaylistErrorText(e: Throwable, name: String): String =
    if (e is ApiException && e.status == 409) "There’s already a playlist called “${name.trim()}”. Pick another name."
    else failureText("Creating the playlist", e)

/**
 * The toolbar above the list (the web's): how many playlists, and "new
 * playlist", which opens the web's form here: name, description (optional),
 * emoji. Playlists are the household's, as on the web: the server takes
 * this phone's device token, and a refusal is said in its own words.
 * "create" makes an empty playlist and opens it; a failure stays on the
 * form, with the typing kept, and says why.
 */
@Composable
private fun NewPlaylistPanel(count: Int, onRefresh: () -> Unit, onCreated: (Playlist) -> Unit) {
    val app = LocalApp.current
    val toast = LocalToast.current
    val open = rememberStillComposed()
    var creating by rememberSaveable { mutableStateOf(false) }
    var name by rememberSaveable { mutableStateOf("") }
    var description by rememberSaveable { mutableStateOf("") }
    var emoji by rememberSaveable { mutableStateOf("") }
    var busy by rememberSaveable { mutableStateOf(false) }
    var error by rememberSaveable { mutableStateOf<String?>(null) }

    fun reset() {
        creating = false; name = ""; description = ""; emoji = ""; error = null
    }

    fun create() {
        val body = newPlaylistBody(name, description, emoji) ?: return
        val asked = name
        busy = true
        error = null
        // The app's scope: the tab can scroll away before the server answers.
        app.scope.launchAction(
            action = { app.api.post("/api/playlists", body).decode<Playlist>() },
            onSuccess = { made ->
                busy = false
                toast("created ${made.name.ifBlank { asked.trim() }}")
                onRefresh()
                reset()
                if (open()) onCreated(made)
            },
            onFailure = {
                busy = false
                error = createPlaylistErrorText(it, asked)
            },
        )
    }

    Column(Modifier.fillMaxWidth().padding(bottom = 6.dp)) {
        Row(
            Modifier.fillMaxWidth().padding(vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                playlistsCount(count),
                style = MaterialTheme.typography.labelMedium,
                fontFamily = FontFamily.Monospace,
                color = Domovoi.colors.fgMuted,
                modifier = Modifier.weight(1f),
            )
            if (creating) {
                OutlinedButton(onClick = { reset() }, enabled = !busy) {
                    Icon(Icons.Filled.Close, contentDescription = null, modifier = Modifier.size(16.dp), tint = Domovoi.colors.fg)
                    Spacer(Modifier.width(6.dp))
                    Text("cancel", color = Domovoi.colors.fg)
                }
            } else {
                Button(onClick = { creating = true }) {
                    Icon(Icons.Filled.Add, contentDescription = null, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(6.dp))
                    Text("new playlist")
                }
            }
        }
        if (creating) {
            Column(
                Modifier
                    .fillMaxWidth()
                    .background(Domovoi.colors.sunken, RoundedCornerShape(8.dp))
                    .padding(12.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text("new playlist", style = MaterialTheme.typography.labelMedium, color = Domovoi.colors.fgMuted)
                OutlinedTextField(
                    value = name,
                    onValueChange = { name = it.take(PLAYLIST_NAME_MAX); error = null },
                    placeholder = { Text("name", color = Domovoi.colors.fgSubtle) },
                    singleLine = true,
                    enabled = !busy,
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = description,
                    onValueChange = { description = it.take(PLAYLIST_DESCRIPTION_MAX) },
                    placeholder = { Text("description (optional)", color = Domovoi.colors.fgSubtle) },
                    singleLine = true,
                    enabled = !busy,
                    modifier = Modifier.fillMaxWidth(),
                )
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedTextField(
                        value = emoji,
                        onValueChange = { emoji = it.take(PLAYLIST_EMOJI_MAX) },
                        placeholder = { Text("emoji", color = Domovoi.colors.fgSubtle) },
                        singleLine = true,
                        enabled = !busy,
                        modifier = Modifier.width(110.dp),
                    )
                    PlaylistCover(Playlist(name = name, coverEmoji = emoji.trim().ifEmpty { null }), 36)
                    Spacer(Modifier.weight(1f))
                    Button(onClick = { create() }, enabled = !busy && name.isNotBlank()) {
                        Text(if (busy) "create…" else "create")
                    }
                }
                error?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.err) }
            }
        }
    }
}
