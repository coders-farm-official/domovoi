package com.domovoi.app.ui.screens.photos

import androidx.compose.runtime.DisposableEffect
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyGridScope
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.grid.rememberLazyGridState
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import com.domovoi.app.data.ServerCredentials
import com.domovoi.app.net.ServerChangedException
import com.domovoi.app.AppContainer
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.net.AdminSession
import com.domovoi.app.net.Paging
import com.domovoi.app.net.claimHeaders
import com.domovoi.app.net.decode
import com.domovoi.app.net.rememberApi
import com.domovoi.app.net.toPage
import com.domovoi.app.ui.components.ConfirmDialog
import com.domovoi.app.ui.components.DomovoiCard
import com.domovoi.app.ui.components.EmptyState
import com.domovoi.app.ui.components.ErrorState
import com.domovoi.app.ui.components.LoadMoreNearEnd
import com.domovoi.app.ui.components.LoadingState
import com.domovoi.app.ui.components.PagedFooter
import com.domovoi.app.ui.components.SectionLabel
import com.domovoi.app.ui.components.rememberPager
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/*
 * People: the dashboard's Faces page (photos.jsx FacesOverview, FacesPerson,
 * FacesGroup) as Photos' third tab. Never on a shared screen, never while
 * faces are off (PhotosScreen leaves the tab out; the server refuses both
 * anyway). The household views, names, confirms, says "not this person" and
 * hides a group; "Forget my face" is an admin's or the person's own phone's.
 * An admin's merge, split, move and hidden groups stay on the dashboard.
 * Nothing here asks "who is this?": an unnamed group offers a name field,
 * and the small groups (mostly strangers) stay folded away.
 */

/**
 * A faces change, said and refused in the server's words. The house and the
 * asker are read before it is sent: it goes to that house only, and when
 * either moved before the answer, nothing is said and null comes back.
 */
private suspend fun facesCall(
    app: AppContainer,
    toast: (String) -> Unit,
    said: String?,
    asAdmin: Boolean,
    asOwner: Boolean = false,
    key: HouseKey = app.houseKey(),
    send: suspend (headers: Map<String, String>, server: String) -> JsonElement,
): JsonElement? {
    if (app.houseKey() != key) return null
    return try {
        val out = when {
            // An admin's call goes with the admin session, and only when that
            // session is for the house the screen was read from.
            asAdmin -> app.admin.act { h, srv ->
                if (ServerCredentials.normalize(srv) != ServerCredentials.normalize(key.server)) throw ServerChangedException()
                send(h, srv)
            }
            // The person's own phone proves it with its claim key.
            asOwner -> send(claimHeaders(app.prefs.deviceIdFor(key.server), app.prefs.claimKeyFor(key.server)), key.server)
            else -> send(emptyMap(), key.server)
        }
        if (app.houseKey() != key) return null
        said?.let(toast)
        out
    } catch (e: CancellationException) {
        throw e
    } catch (e: Exception) {
        if (app.houseKey() == key) toast("not done: ${whyNot(e)}")
        null
    }
}

/** A person's or group's best face (the server lists confirmed, then by quality). */
@Composable
private fun GroupFace(groupId: Long?, size: androidx.compose.ui.unit.Dp) {
    val face = rememberApi("face-thumb", groupId) {
        if (groupId == null) null else it.api.get("/api/faces/groups/$groupId?limit=1").decode<FaceGroup>().faces.firstOrNull()
    }
    FaceCropImage(face.data, size)
}

/** The People tab's first page: named people, unnamed groups. */
@Composable
internal fun PeopleOverview(
    onPerson: (Long) -> Unit,
    onGroup: (Long) -> Unit,
    status: FacesStatus?,
    same: SamePerson,
) {
    // A house before 1.6.2 has no "same person?" to ask about.
    val asks = LocalServerCrops.current == true
    val suggestions = rememberApi("faces-suggestions", asks, eventTypes = setOf("media_understanding.changed")) {
        if (asks) it.api.get(SUGGESTIONS_PATH).decode<FaceSuggestions>() else null
    }
    var more by rememberSaveable { mutableStateOf(false) }
    val data = rememberApi("faces-people", more, eventTypes = setOf("media_understanding.changed")) {
        it.api.get("/api/faces/people" + if (more) "?more=true" else "").decode<FacesOverview>()
    }
    val o = data.data
    LazyVerticalGrid(
        columns = GridCells.Adaptive(112.dp),
        contentPadding = PaddingValues(16.dp),
        horizontalArrangement = Arrangement.spacedBy(10.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
        modifier = Modifier.fillMaxSize(),
    ) {
        full("note") { ModelsLine(status) }
        when {
            o == null && data.error != null -> full("err") { ErrorState("couldn’t load faces: ${data.error}", data.refresh) }
            o == null -> full("loading") { LoadingState() }
            else -> {
                val changed = {
                    suggestions.refresh()
                    data.refresh()
                }
                if (same.said != null) full("same-said") { SameSaid(same, changed) }
                val pairs = askable(suggestions.data?.suggestions.orEmpty())
                if (pairs.isNotEmpty()) {
                    full("same-h") { CardHead(SAME_TITLE, SAME_SUB) }
                    pairs.forEach { pair -> full("same-${pair.key}") { SamePair(pair, same, changed) } }
                }
                full("people-h") { CardHead("people", "named in your photos and videos") }
                if (o.people.isEmpty()) full("people-none") { Muted("nobody named yet") }
                items(o.people, key = { "p${it.id}" }) { p ->
                    FaceCard(p.group_id, p.name, personLine(p)) { onPerson(p.id) }
                }
                full("groups-h") { CardHead("unnamed groups", "the same face across photos; add a name to the ones you know") }
                if (o.groups.isEmpty()) full("groups-none") { Muted(if (more) "no unnamed groups" else "no unnamed groups yet") }
                items(o.groups, key = { "g${it.group_id}" }) { g ->
                    FaceCard(g.group_id, null, faces(g.faces)) { onGroup(g.group_id) }
                }
                full("more") {
                    Column {
                        TextButton(onClick = { more = !more }) { Text(if (more) "show fewer" else "show more", color = Domovoi.colors.brand) }
                        Muted(
                            if (more) "Every group, the small ones too."
                            else "Groups of fewer than ${o.shown_min_faces} faces are folded away: mostly people in the background.",
                        )
                    }
                }
            }
        }
    }
}

/** What the last "Yes" or Undo said, with Undo while it is on offer; it
 *  stays until dismissed. */
@Composable
private fun SameSaid(same: SamePerson, changed: () -> Unit) {
    val said = same.said ?: return
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(said, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg,
            modifier = Modifier.weight(1f).semantics { liveRegion = LiveRegionMode.Polite })
        if (same.undo != null) TextButton(enabled = !same.busy, onClick = { same.undoMerge(changed) }) {
            Text(UNDO, color = Domovoi.colors.brand)
        }
        IconButton(onClick = same::dismiss) {
            Icon(Icons.Filled.Close, contentDescription = "dismiss", tint = Domovoi.colors.fgMuted)
        }
    }
}

/** One "same person?" pair (FacesSameCard). */
@Composable
private fun SamePair(pair: FaceSuggestion, same: SamePerson, changed: () -> Unit) {
    var first by remember(pair.key) { mutableStateOf(false) }
    var second by remember(pair.key) { mutableStateOf(false) }
    // Nobody answers about a face they can't see.
    val seen = first && second
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            FaceCropImage(pair.into.cover, 96.dp, onShown = { first = it })
            FaceCropImage(pair.other.cover, 96.dp, onShown = { second = it })
        }
        FlowRow2 {
            Button(enabled = !same.busy && seen, onClick = { same.yes(pair, changed) }) { Text(SAME_YES) }
            OutlinedButton(enabled = !same.busy && seen && notSameBody(pair) != null, onClick = { same.no(pair, changed) }) {
                Text(SAME_NO, color = Domovoi.colors.fg)
            }
        }
    }
}

/** "getting the face models ready…" while they aren't here. */
@Composable
private fun ModelsLine(status: FacesStatus?) {
    if (status == null || status.models_ready) return
    Muted(status.fetch_error?.let { "the face models aren’t here yet: $it" } ?: "getting the face models ready…")
}

@Composable
private fun FaceCard(groupId: Long?, name: String?, line: String, onClick: () -> Unit) {
    Column(
        Modifier.fillMaxWidth().clickable(onClick = onClick).padding(4.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        GroupFace(groupId, 72.dp)
        name?.let {
            Text(it, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold,
                color = Domovoi.colors.fg, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        Text(line, style = MaterialTheme.typography.labelSmall, color = Domovoi.colors.fgMuted)
    }
}

@Composable
private fun CardHead(title: String, sub: String) {
    Column(Modifier.padding(top = 6.dp)) {
        Text(title, style = MaterialTheme.typography.titleSmall, color = Domovoi.colors.fg, modifier = Modifier.semantics { heading() })
        Muted(sub)
    }
}

private fun LazyGridScope.full(key: String, content: @Composable () -> Unit) {
    item(key = key, span = { GridItemSpan(maxLineSpan) }) { content() }
}

private const val WARNING_TEXT_MAX = 4000

/** What the forget confirmation was opened for: the house and asker then,
 *  and the warning the dialog shows. */
internal data class ForgetAsk(val key: HouseKey, val mine: Boolean, val name: String, val warning: String?)

/** The forget's body: `confirm_merged` only when the dialog showed a
 *  warning and it is still the current one. */
internal fun forgetRequest(ask: ForgetAsk, warningNow: String?): JsonObject =
    if (ask.warning != null && ask.warning == warningNow) JsonObject(mapOf("confirm_merged" to JsonPrimitive(true)))
    else JsonObject(emptyMap())

/**
 * A named person (FacesPerson): their photos and videos, the faces to check
 * ("yes, Sarah" / "not this person"), and Forget my face for an admin or
 * the person's own phone.
 */
@Composable
internal fun PersonPage(
    personId: Long,
    onOpen: (PhotoItem) -> Unit,
    onInfo: (PhotoItem) -> Unit,
    onGone: () -> Unit,
) {
    val app = LocalApp.current
    val toast = LocalToast.current
    val adminState by app.admin.state.collectAsState()
    val admin = adminState !is AdminSession.State.SignedOut
    val owners by app.prefs.deviceOwners.collectAsState()
    val server by app.prefs.serverUrl.collectAsState()
    val owner = owners[com.domovoi.app.data.ServerCredentials.normalize(server)]?.id
    var tick by remember { mutableStateOf(0) }
    val overview = rememberApi("faces-person-overview", personId, tick) {
        it.api.get("/api/faces/people?more=true").decode<FacesOverview>()
    }
    val person = overview.data?.people?.firstOrNull { it.id == personId }
    val gid = person?.group_id
    val group = rememberApi("faces-person-group", gid, tick) {
        if (gid == null) null else it.api.get("/api/faces/groups/$gid").decode<FaceGroup>()
    }
    val pager = rememberPager<PersonItem>(personId, pageSize = PHOTOS_PAGE_SIZE, keyOf = { it.item_id }) { a, req ->
        a.api.get(Paging.path("/api/faces/people/$personId/items", req)).toPage("items", loadedBefore = req.offset)
    }
    val paged by pager.state.collectAsState()
    var busy by remember { mutableStateOf(false) }
    var askForget by remember { mutableStateOf<ForgetAsk?>(null) }
    val crops = LocalFaceCrops.current
    val grid = rememberLazyGridState()
    LoadMoreNearEnd(grid, pager)

    fun act(said: String?, asAdmin: Boolean, asOwner: Boolean = false, after: (JsonElement) -> Unit = { tick++; pager.reload() },
            send: suspend (Map<String, String>, String) -> JsonElement) {
        if (busy) return
        busy = true
        val key = app.houseKey()
        app.scope.launch {
            facesCall(app, toast, said, asAdmin, asOwner, key, send)?.let(after)
            busy = false
        }
    }

    LazyVerticalGrid(
        state = grid,
        columns = GridCells.Adaptive(104.dp),
        contentPadding = PaddingValues(16.dp),
        horizontalArrangement = Arrangement.spacedBy(4.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
        modifier = Modifier.fillMaxSize(),
    ) {
        if (overview.data == null) {
            full("loading") { if (overview.error != null) ErrorState(overview.error, overview.refresh) else LoadingState() }
            return@LazyVerticalGrid
        }
        if (person == null) {
            full("none") { EmptyState("no faces for this person", "Their face may have been forgotten, or never named.") }
            return@LazyVerticalGrid
        }
        val name = person.name
        full("head") {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                GroupFace(gid, 64.dp)
                Column {
                    Text(name, style = MaterialTheme.typography.titleLarge, color = Domovoi.colors.fg)
                    Muted("${faces(person.faces)} · ${count(person.confirmed)} confirmed")
                }
            }
        }
        val toCheck = group.data?.faces.orEmpty().filter { it.suggested }
        if (toCheck.isNotEmpty()) {
            full("check-h") { CardHead("to check", "faces Domovoi thinks are $name") }
            items(toCheck, key = { "f${it.face_id}" }, span = { GridItemSpan(maxLineSpan) }) { f ->
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    var seen by remember(f.face_id) { mutableStateOf(false) }
                    FaceCropImage(f, 72.dp, onShown = { seen = it })
                    Column(Modifier.weight(1f)) {
                        Muted(faceLabel(f))
                        FlowRow2 {
                            Button(enabled = !busy && seen, onClick = {
                                act("confirmed: $name", asAdmin = false) { h, srv ->
                                    app.api.post("/api/faces/face/${f.face_id}/confirm", buildJsonObject { put("person_id", personId) }, h, onlyTo = srv)
                                }
                            }) { Text("yes, $name") }
                            OutlinedButton(enabled = !busy && seen, onClick = {
                                act("taken off", asAdmin = false) { h, srv ->
                                    app.api.post("/api/faces/face/${f.face_id}/not-this-person", null, h, onlyTo = srv)
                                }
                            }) { Text("not this person", color = Domovoi.colors.fg) }
                        }
                    }
                }
            }
        }
        full("items-h") { CardHead("photos and videos", "everything $name is in") }
        if (paged.loaded && paged.items.isEmpty() && paged.error == null) full("items-none") { Muted("none yet") }
        items(paged.items, key = { "i${it.item_id}" }) { pi ->
            val item = pi.toItem()
            PhotoTile(item, onOpen, onInfo)
        }
        full("footer") { PagedFooter(paged, "photos and videos", pager::retry, pager::loadMore) }
        if (offersForget(admin, owner, personId, shared = false)) {
            val mine = owner == personId
            full("forget") {
                DomovoiCard(Modifier.fillMaxWidth().padding(top = 12.dp)) {
                    SectionLabel("forget")
                    if (mine && !admin) Muted("this phone is yours")
                    Spacer(Modifier.size(4.dp))
                    Muted("Deletes every saved face of $name. Their photos and videos stay.")
                    Spacer(Modifier.size(8.dp))
                    OutlinedButton(enabled = !busy, onClick = {
                        askForget = ForgetAsk(app.houseKey(), mine, name, person.merged_warning)
                    }) {
                        Text(if (mine) "Forget my face" else "Forget $name’s face", color = Domovoi.colors.err)
                    }
                }
            }
        }
    }
    askForget?.let { ask ->
        ConfirmDialog(
            title = forgetTitle(ask.mine, ask.name),
            // Never cut short: confirm_merged answers exactly this.
            body = forgetBody(ask.name, serverText(ask.warning, max = WARNING_TEXT_MAX)),
            confirmLabel = "Forget face",
            destructive = true,
            onConfirm = {
                // Read again at the press: the warning may have changed.
                val body = forgetRequest(ask, person?.merged_warning)
                if (!busy) {
                    busy = true
                    app.scope.launch {
                        val out = facesCall(app, toast, said = null, asAdmin = admin, asOwner = !admin && ask.mine, key = ask.key) { h, srv ->
                            app.api.post("/api/faces/people/$personId/forget", body, h, onlyTo = srv)
                        }
                        if (out != null) {
                            crops?.clear()
                            val notice = noticeFrom(out)
                            if (notice != null) app.houseNotice.value = HouseNotice(ask.key.server, NoticeFor.Asker(ask.key.generation), notice) else toast("face forgotten")
                            onGone()
                        } else {
                            // A 409 carries a warning this page didn't have yet: read People again.
                            tick++
                        }
                        busy = false
                    }
                }
            },
            onDismiss = { askForget = null },
        )
    }
}

/**
 * An unnamed group (FacesGroup): add a name (someone the house knows, or a
 * new name), hide it, or take a face out ("not the same person"). A group
 * that has a person now opens their page.
 */
@Composable
internal fun GroupPage(groupId: Long, onPerson: (Long) -> Unit, onGone: () -> Unit) {
    val app = LocalApp.current
    val toast = LocalToast.current
    var tick by remember { mutableStateOf(0) }
    val group = rememberApi("faces-group", groupId, tick) { it.api.get("/api/faces/groups/$groupId").decode<FaceGroup>() }
    val people = rememberApi("faces-people-names") {
        it.api.get("/api/people").let { e ->
            runCatching { e.decode<List<HouseholdPerson>>() }.getOrElse { emptyList() }
        }
    }
    var typed by rememberSaveable(groupId) { mutableStateOf("") }
    // The faces on screen: naming or hiding the group waits for one.
    val drawn = remember(groupId) { DrawnFaces() }
    val crops = LocalFaceCrops.current
    var busy by remember { mutableStateOf(false) }

    fun act(said: String?, after: (JsonElement) -> Unit = { tick++ }, send: suspend (Map<String, String>, String) -> JsonElement) {
        if (busy) return
        busy = true
        val key = app.houseKey()
        app.scope.launch {
            facesCall(app, toast, said, asAdmin = false, key = key, send = send)?.let(after)
            busy = false
        }
    }

    val g = group.data
    // A face of the group as it is now, its picture still held.
    val videos = g?.faces.orEmpty().filter { it.kind == "video" }.map { it.face_id }.toSet()
    val anyDrawn = drawn.any { it in videos || crops?.picture(it) != null }
    LazyVerticalGrid(
        columns = GridCells.Adaptive(120.dp),
        contentPadding = PaddingValues(16.dp),
        horizontalArrangement = Arrangement.spacedBy(10.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
        modifier = Modifier.fillMaxSize(),
    ) {
        when {
            g == null && group.error != null -> full("err") { ErrorState("couldn’t load this group: ${group.error}", group.refresh) }
            g == null -> full("loading") { LoadingState() }
            g.person_id != null -> full("named") {
                TextButton(onClick = { onPerson(g.person_id) }) { Text("open this person", color = Domovoi.colors.brand) }
            }
            else -> {
                full("head") { CardHead(if (g.hidden) "hidden group" else "unnamed group", faces(g.faces.size)) }
                if (!g.hidden) full("name") {
                    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            OutlinedTextField(
                                value = typed,
                                onValueChange = { typed = it.take(80) },
                                placeholder = { Text("a name", color = Domovoi.colors.fgSubtle) },
                                singleLine = true,
                                modifier = Modifier.weight(1f),
                            )
                            Button(enabled = !busy && typed.isNotBlank() && anyDrawn, onClick = {
                                val body = nameBody(typed, people.data.orEmpty()) ?: return@Button
                                act("named", after = { out ->
                                    runCatching { out.decode<NamedGroup>().person_id }.getOrNull()?.let(onPerson) ?: onGone()
                                }) { h, srv -> app.api.post("/api/faces/groups/$groupId/name", body, h, onlyTo = srv) }
                            }) { Text("add name") }
                        }
                        // The people the house already knows (the dashboard's datalist).
                        val known = people.data.orEmpty()
                            .filter { typed.isBlank() || it.name.contains(typed.trim(), ignoreCase = true) }.take(8)
                        if (known.isNotEmpty()) FlowRow2 {
                            known.forEach { p -> AssistChip(onClick = { typed = p.name }, label = { Text(p.name) }) }
                        }
                        OutlinedButton(enabled = !busy && anyDrawn, onClick = {
                            act("hidden", after = { onGone() }) { h, srv ->
                                app.api.post("/api/faces/groups/$groupId/hide", buildJsonObject { put("hidden", true) }, h, onlyTo = srv)
                            }
                        }) { Text("hide this group", color = Domovoi.colors.fg) }
                    }
                }
                items(g.faces, key = { "f${it.face_id}" }) { f ->
                    // Scrolled away, it no longer counts.
                    DisposableEffect(f.face_id) { onDispose { drawn.gone(f.face_id) } }
                    Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        FaceCropImage(f, 96.dp, onShown = { drawn.shown(f.face_id, it) })
                        Text(faceLabel(f), style = MaterialTheme.typography.labelSmall, color = Domovoi.colors.fgMuted,
                            maxLines = 2, overflow = TextOverflow.Ellipsis)
                        TextButton(enabled = !busy && drawn[f.face_id], onClick = {
                            act("taken out of this group") { h, srv ->
                                app.api.post("/api/faces/split", buildJsonObject {
                                    put("face_ids", buildJsonArray { add(JsonPrimitive(f.face_id)) })
                                }, h, onlyTo = srv)
                            }
                        }) { Text("not the same person", color = Domovoi.colors.brand) }
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun FlowRow2(content: @Composable () -> Unit) {
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) { content() }
}
