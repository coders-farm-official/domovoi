package com.domovoi.app.ui.screens.friendhouses

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.friendhouses.FhBlockedHouse
import com.domovoi.app.friendhouses.FhConversation
import com.domovoi.app.friendhouses.FhFriend
import com.domovoi.app.friendhouses.FhFriends
import com.domovoi.app.friendhouses.FhRequest
import com.domovoi.app.friendhouses.FhStatus
import com.domovoi.app.friendhouses.fhNotices
import com.domovoi.app.friendhouses.fhServerLine
import com.domovoi.app.friendhouses.fhTrue
import com.domovoi.app.friendhouses.fhUnfriendedKey
import com.domovoi.app.friendhouses.FriendHousesAdminApi
import com.domovoi.app.friendhouses.fhProblem
import com.domovoi.app.net.AdminSession
import com.domovoi.app.net.ServerChangedException
import com.domovoi.app.ui.components.ConfirmDialog
import com.domovoi.app.ui.components.DomovoiCard
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.time.LocalDate

/*
 * Friends and connections on the phone (1.5.0; design §1's Friend Houses
 * jobs): accept or decline a friend request, remove or block a friend,
 * unblock a house, and save a copy of or delete a conversation (a friend's,
 * or a former friend's). Only while this phone holds admin
 * (net/AdminSession.kt): the tab is not there otherwise ([fhTabsFor]), and
 * these are the only places a conversation is saved or deleted from. Making
 * or adding friend files, this house's name, renaming, verifying and apps
 * stay on the dashboard ([FhAdminWords.ON_DASHBOARD]).
 *
 * Every name and last_error came from another house: shown through FhPlain
 * (or a plain String), as the rest of the screen.
 */

/** The tabs this phone shows: the household's two, and the admin one while
 *  this phone holds admin (signed in, or kept today) and is not a shared
 *  screen. */
/** The tab a notification's [com.domovoi.app.friendhouses.EXTRA_FH_TAB] asks for; null (any other value) keeps the usual one. */
fun fhTabForRequest(extra: String?): FhTab? =
    if (extra == com.domovoi.app.friendhouses.FH_TAB_SHARES) FhTab.Shares else null

fun fhTabsFor(admin: AdminSession.State, shared: Boolean, shares: Boolean = false): List<FhTab> = buildList {
    add(FhTab.Messages)
    add(FhTab.Shared)
    // Photos and files (1.6.0): only where the server has them.
    if (shares) add(FhTab.Shares)
    if (admin !is AdminSession.State.SignedOut && !shared) add(FhTab.Connections)
}

object FhAdminWords {
    const val SUB = "Requests, friends and blocked houses, as admin on this phone."
    const val ON_DASHBOARD =
        "Making a friend file, adding a friend from their file, this house's name, renaming and checking codes are on the dashboard."
    const val NO_REQUESTS = "No requests waiting."
    const val NO_FRIENDS = "No friend houses yet."
    const val UNLOCK = "show with your fingerprint or face"

    fun incoming(r: FhRequest): String = "${r.theirName?.takeIf { it.isNotBlank() } ?: "A house"} (calls itself) wants to be friends"

    fun outgoing(r: FhRequest): String {
        val who = r.name?.takeIf { it.isNotBlank() } ?: r.theirName?.takeIf { it.isNotBlank() } ?: "That house"
        return when (r.state) {
            "unsent" -> "Asked $who: not reached yet"
            else -> "Asked $who: waiting for them to accept"
        }
    }

    fun accepted(r: FhRequest): String = "${r.name ?: r.theirName ?: "A house"}: accepted, telling them now"

    /** Another house's name inside one of these sentences. */
    private fun theirs(r: FhRequest): String =
        fhServerLine(r.theirName.orEmpty(), NAME_MAX).ifEmpty { "This house" }

    fun declineBody(r: FhRequest): String =
        if (fhTrue(r.unconfirmed)) "${theirs(r)} is also removed from your friends: their house doesn’t have the friendship."
        else "${theirs(r)} won’t become a friend of this house."

    const val AGAIN =
        "They’re already in your friends, but their house doesn’t have the friendship yet. Accept to complete it."

    const val UNCONFIRMED =
        "Still trying to reach them. If their house never confirms the friendship, they’ll be removed from your friends."

    const val NAME_MAX = 60

    const val DISMISS = "dismiss"
    const val DISMISS_ALL = "dismiss all"

    fun moreNotices(n: Int): String = if (n == 1) "1 more notice on the dashboard" else "$n more notices on the dashboard"

    fun removeBody(): String = "They won’t be able to reach this house any more. (Block also stops them asking again.)"

    fun blockBody(name: String): String = "They’re removed and can’t ask to be friends again unless you unblock them."

    const val KEEP_MESSAGES = "Keep our messages with them"
    const val NEW_ADDRESS =
        "Move this house to a new private address (recommended): the blocked house can’t even reach the door. " +
            "Your other friends are told the new address automatically; messages may take a few minutes to get through while it changes."

    fun blocked(name: String, moving: Boolean, finishing: Boolean = false): String = buildString {
        append("$name is blocked")
        if (finishing) append(" · cleanup is still running")
        if (moving) append(" · this house is moving to a new private address")
    }

    fun unblockBody(name: String): String = "Unblock $name? They aren’t friends again; they can ask with a new friend file."

    // ---- a conversation: Save a copy, Delete (the dashboard's words) ----

    const val SAVE_COPY = "Save a copy"
    const val SAVE_FIRST = "Save a copy first"
    const val DELETE = "Delete"
    const val DELETE_TITLE = "Delete these messages?"
    const val DELETED = "messages deleted"
    const val SAVED = "copy saved"
    const val NOT_SAVED = "couldn't save the copy"
    const val FORMER = "Former friends"
    const val FORMER_SUB = "Messages kept from houses that are no longer friends."

    fun deleteBody(name: String): String =
        "Delete every message with $name? This can’t be undone. Save a copy first if you might need it."
}

/** Whether a waiting request offers Accept: not at the friend limit, unless
 *  it is a friend asking again (accepting adds nobody). */
internal fun fhCanAccept(full: Boolean, r: FhRequest): Boolean = !full || fhTrue(r.again)

/** What an outgoing request shows under its line: why it isn't through yet. */
internal fun fhOutgoingError(r: FhRequest): String? =
    r.lastError?.takeIf { (r.state == "unsent" || r.state == "sent") && it.isNotBlank() }

/** [work], sent only while the admin session is for [at], the server whose
 *  rows the tap was on: one house's ids never go to another. */
internal fun <T> fhOnServer(
    at: String,
    work: suspend (Map<String, String>, String) -> T,
): suspend (Map<String, String>, String) -> T = { headers, server ->
    if (server.trim().trimEnd('/') != at.trim().trimEnd('/')) throw ServerChangedException()
    work(headers, server)
}

/** The newest notice, with Dismiss while this phone holds admin (never on a
 *  shared screen). Dismiss clears every notice on the server, and nothing
 *  is hidden until the server says it did. */
@Composable
internal fun FhNotices(status: FhStatus, server: String) {
    val list = fhNotices(status)
    val newest = list.firstOrNull() ?: return
    val app = LocalApp.current
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val adminApi = remember(app) { FriendHousesAdminApi(app.api) }
    val state by app.admin.state.collectAsState()
    val controls = fhAdminControls(state, com.domovoi.app.net.LocalSharedScreen.current)
    var busy by remember { mutableStateOf(false) }
    var problem by remember(newest) { mutableStateOf<String?>(null) }
    DisposableEffect(context) {
        onDispose { if (app.adminLocker.promptHost === context) app.adminLocker.promptHost = null }
    }
    NoticeLine(newest)
    if (controls) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            TextButton(enabled = !busy, onClick = {
                busy = true
                problem = null
                app.adminLocker.promptHost = context
                scope.launch {
                    try {
                        app.admin.act(fhOnServer(server) { h, srv -> adminApi.dismissNotices(h, srv) })
                        app.friendHouses.refresh()
                    } catch (e: CancellationException) {
                        throw e
                    } catch (e: AdminSession.AdminUnavailable) {
                        problem = e.message
                    } catch (e: Exception) {
                        problem = fhProblem("dismiss", e)
                    } finally {
                        busy = false
                    }
                }
            }) { Text(if (list.size > 1) FhAdminWords.DISMISS_ALL else FhAdminWords.DISMISS, color = Domovoi.colors.fgMuted) }
            if (list.size > 1) {
                FhPlain(FhAdminWords.moreNotices(list.size - 1), style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgSubtle)
            }
        }
        problem?.let { FhPlain(it, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.warn) }
    }
}

/** A file name of safe characters only (the dashboard's `fhSafe`). */
internal fun fhSafe(s: String?): String =
    s.orEmpty().replace(Regex("[^A-Za-z0-9 ._-]"), "").replace(Regex("\\s+"), " ").trim().take(60)

/** The saved copy's file name, as the dashboard names it (`fhExportName`):
 *  `Friend Houses - <name> - YYYY-MM-DD.json`, on this phone's date. */
internal fun fhExportName(name: String?, today: LocalDate): String =
    "Friend Houses - ${fhSafe(name).ifEmpty { "friend" }} - $today.json"

/** The conversations an admin can save or delete here: each friend's (when
 *  there are messages), then the former friends' (in the inbox with no
 *  friend). Houses a URL can't name are left out. */
internal fun fhConversationsByFriend(friends: List<FhFriend>, inbox: List<FhConversation>): Pair<Set<String>, List<FhConversation>> {
    val named = inbox.filter { com.domovoi.app.friendhouses.FhPaths.isHouseKey(it.house) }
    val friendHouses = friends.map { it.house }.toSet()
    val withMessages = named.map { it.house }.filter { it in friendHouses }.toSet()
    val former = named.filter { it.friendId == null && it.house !in friendHouses }
    return withMessages to former
}

@Composable
internal fun FriendsAndConnectionsTab(
    /** The server this tab's rows are read from: a tap acts on it or not at all. */
    server: String,
    onChanged: () -> Unit,
    /** Changes when a friend house removed this one ([fhUnfriendedKey]):
     *  the friends are read again, and that friend is gone from the list. */
    reloadKey: String? = null,
) {
    val app = LocalApp.current
    val context = LocalContext.current
    val toast = LocalToast.current
    val scope = rememberCoroutineScope()
    val adminApi = remember(app) { FriendHousesAdminApi(app.api) }
    val state by app.admin.state.collectAsState()
    val live = state is AdminSession.State.SignedIn
    // The close toggles and the one-time note are the admin's, and never on a shared screen.
    val controls = fhAdminControls(state, com.domovoi.app.net.LocalSharedScreen.current)
    var requests by remember { mutableStateOf<List<FhRequest>?>(null) }
    var roster by remember { mutableStateOf(FhFriends()) }
    val friends = roster.friends
    val groups = fhFriendGroups(roster)
    val full = fhFriendsFull(roster)
    var blocked by remember { mutableStateOf<List<FhBlockedHouse>>(emptyList()) }
    var inbox by remember { mutableStateOf<List<FhConversation>>(emptyList()) }
    /** A copy fetched and waiting for the file picker. */
    var pendingCopy by remember { mutableStateOf<String?>(null) }
    /** The friend whose Block dialog is open. Held here, not by the row, so
     *  it stays when the row goes (they removed this house just now). */
    var blocking by remember { mutableStateOf<FhFriend?>(null) }
    var problem by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    var tick by remember { mutableIntStateOf(0) }
    DisposableEffect(context) {
        app.adminLocker.promptHost = context
        onDispose { if (app.adminLocker.promptHost === context) app.adminLocker.promptHost = null }
    }

    suspend fun load(viaAct: Boolean) {
        try {
            val read: suspend (Map<String, String>, String) -> Pair<List<FhRequest>, List<FhBlockedHouse>> = { h, srv ->
                adminApi.requests(h, srv) to adminApi.blocked(h, srv)
            }
            val (r, b) = if (viaAct) app.admin.act(read) else app.admin.call(read)
            requests = r
            blocked = b
            roster = app.friendHouses.api.roster()
            inbox = runCatching { app.friendHouses.api.inbox().conversations }.getOrDefault(emptyList())
            problem = null
        } catch (e: CancellationException) {
            throw e
        } catch (e: AdminSession.NotSignedIn) {
            requests = null
        } catch (e: AdminSession.AdminUnavailable) {
            problem = e.message
        } catch (e: Exception) {
            problem = fhProblem("load", e)
        }
    }

    LaunchedEffect(live, tick, reloadKey) { if (live) load(viaAct = false) }
    // The admin sign-in ended (R7-APP3-8): what it read goes off screen.
    LaunchedEffect(live) { if (!live) { requests = null; blocked = emptyList(); blocking = null } }

    // Save a copy: the file is fetched first (Face/fingerprint when needed),
    // then Android's picker asks where it goes; nothing is written until a
    // file is picked.
    val pickFile = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/json")) { uri ->
        val text = pendingCopy
        pendingCopy = null
        if (uri == null || text == null) return@rememberLauncherForActivityResult
        scope.launch {
            val ok = runCatching {
                withContext(Dispatchers.IO) {
                    // "wt": a file picked to overwrite is cut to the copy.
                    context.contentResolver.openOutputStream(uri, "wt")?.use { it.write(text.toByteArray()) } ?: error("no file")
                }
            }.isSuccess
            toast(if (ok) FhAdminWords.SAVED else FhAdminWords.NOT_SAVED)
        }
    }

    fun saveCopy(house: String, name: String?) {
        busy = true
        problem = null
        scope.launch {
            try {
                pendingCopy = app.admin.act(fhOnServer(server) { h, srv -> adminApi.conversationFile(house, h, srv) })
                pickFile.launch(fhExportName(name, LocalDate.now()))
            } catch (e: CancellationException) {
                throw e
            } catch (e: AdminSession.AdminUnavailable) {
                problem = e.message
            } catch (e: Exception) {
                problem = fhProblem("save", e)
            } finally {
                busy = false
            }
        }
    }

    /** One admin change: through act (the fingerprint first when needed). */
    fun change(action: String, work: suspend (Map<String, String>, String) -> String) {
        busy = true
        problem = null
        scope.launch {
            try {
                toast(app.admin.act(fhOnServer(server, work)))
                tick++
                onChanged()
            } catch (e: CancellationException) {
                throw e
            } catch (e: AdminSession.AdminUnavailable) {
                problem = e.message
            } catch (e: Exception) {
                problem = fhProblem(action, e)
            } finally {
                busy = false
            }
        }
    }

    fun deleteConversation(house: String) {
        change("delete") { h, srv -> adminApi.deleteConversation(house, h, srv); FhAdminWords.DELETED }
    }

    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Text(FhAdminWords.SUB, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
        if (!live) {
            TextButton(enabled = !busy, onClick = { scope.launch { load(viaAct = true) } }) {
                Text(FhAdminWords.UNLOCK, color = Domovoi.colors.brand)
            }
        }
        problem?.let { FhPlain(it, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.warn) }
        val reqs = requests
        if (reqs != null) {
            DomovoiCard(Modifier.fillMaxWidth()) {
                Text("Requests", style = MaterialTheme.typography.titleSmall, color = Domovoi.colors.fg)
                if (reqs.isEmpty()) FhPlain(FhAdminWords.NO_REQUESTS, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
                reqs.forEachIndexed { i, r ->
                    if (i > 0) HorizontalDivider(color = Domovoi.colors.border)
                    // Keyed: an open dialog stays with its own request.
                    key(r.id) { RequestRow(r, busy, full = full, fullWords = fhFriendsFullWords(roster), change = ::change) }
                }
            }
            val (withMessages, former) = fhConversationsByFriend(friends, inbox)
            DomovoiCard(Modifier.fillMaxWidth()) {
                Text("Friends", style = MaterialTheme.typography.titleSmall, color = Domovoi.colors.fg)
                if (controls && fhShowCloseNote(roster, controls)) {
                    CloseNote(roster.closeMax ?: 0, busy) {
                        change("dismiss") { h, srv -> adminApi.dismissCloseNote(h, srv); FhCloseWords.GOT_IT }
                    }
                }
                if (friends.isEmpty()) FhPlain(FhAdminWords.NO_FRIENDS, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
                val row: @Composable (FhFriend, Boolean) -> Unit = { f, divider ->
                    if (divider) HorizontalDivider(color = Domovoi.colors.border)
                    key(f.id) {
                        FriendAdminRow(f, busy, adminApi, groups = groups, controls = controls, change = ::change, onBlock = { blocking = f })
                        if (f.house in withMessages) {
                            ConversationActions(f.name.ifBlank { "this house" }, busy,
                                onSave = { saveCopy(f.house, f.name) }, onDelete = { deleteConversation(f.house) })
                        }
                    }
                }
                if (groups.enabled && friends.isNotEmpty()) {
                    FhPlain(groups.header.orEmpty(), style = MaterialTheme.typography.titleSmall, color = Domovoi.colors.fg, modifier = Modifier.padding(top = 8.dp))
                    groups.fullLine?.let { FhPlain(it, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted) }
                    if (groups.close.isEmpty()) FhPlain(FhCloseWords.NONE_YET, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
                    groups.close.forEachIndexed { i, f -> row(f, i > 0) }
                    if (groups.others.isNotEmpty()) {
                        FhPlain(FhCloseWords.FRIENDS, style = MaterialTheme.typography.titleSmall, color = Domovoi.colors.fg, modifier = Modifier.padding(top = 12.dp))
                    }
                    groups.others.forEachIndexed { i, f -> row(f, i > 0) }
                } else {
                    friends.forEachIndexed { i, f -> row(f, i > 0) }
                }
            }
            if (former.isNotEmpty()) {
                DomovoiCard(Modifier.fillMaxWidth()) {
                    Text(FhAdminWords.FORMER, style = MaterialTheme.typography.titleSmall, color = Domovoi.colors.fg)
                    Text(FhAdminWords.FORMER_SUB, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
                    former.forEachIndexed { i, c ->
                        if (i > 0) HorizontalDivider(color = Domovoi.colors.border)
                        val name = c.name?.takeIf { it.isNotBlank() } ?: "this house"
                        FhPlain(name, modifier = Modifier.padding(top = 6.dp), maxLines = 1)
                        key(c.house) {
                            ConversationActions(name, busy, onSave = { saveCopy(c.house, c.name) }, onDelete = { deleteConversation(c.house) })
                        }
                    }
                }
            }
            if (blocked.isNotEmpty()) {
                DomovoiCard(Modifier.fillMaxWidth()) {
                    Text("Blocked", style = MaterialTheme.typography.titleSmall, color = Domovoi.colors.fg)
                    blocked.forEachIndexed { i, b ->
                        if (i > 0) HorizontalDivider(color = Domovoi.colors.border)
                        key(b.house) { BlockedRow(b, busy, adminApi, change = ::change) }
                    }
                }
            }
        }
        FhPlain(FhAdminWords.ON_DASHBOARD, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgSubtle)
    }
    blocking?.let { f ->
        val name = f.name.ifBlank { "this house" }
        BlockDialog(name, onDismiss = { blocking = null }) { keep, move ->
            change("block") { h, srv ->
                val done = adminApi.block(f.id, keep, move, h, srv, house = f.house)
                FhAdminWords.blocked(name, done.moving, done.finishing)
            }
        }
    }
}

@Composable
private fun RequestRow(
    r: FhRequest,
    busy: Boolean,
    full: Boolean,
    fullWords: String,
    change: (String, suspend (Map<String, String>, String) -> String) -> Unit,
) {
    val app = LocalApp.current
    val adminApi = remember(app) { FriendHousesAdminApi(app.api) }
    var name by remember(r.id) { mutableStateOf(r.theirName.orEmpty().take(60)) }
    var confirm by remember { mutableStateOf(false) }
    Column(Modifier.fillMaxWidth().padding(vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        when {
            r.direction == "in" && r.state == "waiting" -> {
                FhPlain(FhAdminWords.incoming(r))
                val again = fhTrue(r.again)
                if (again) FhPlain(FhAdminWords.AGAIN, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fg)
                r.code?.let { FhPlain("Code $it. Optional: call them and check they see the same code.", style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted) }
                // At the friend limit the sentence stands in for the add controls.
                // A friend asking again adds nobody, so theirs stay.
                val noRoom = !fhCanAccept(full, r)
                if (noRoom) {
                    FhPlain(fullWords, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
                } else {
                    OutlinedTextField(
                        value = name, onValueChange = { name = it.take(60) }, singleLine = true, enabled = !busy,
                        label = { Text("what do you call them?") }, modifier = Modifier.fillMaxWidth(),
                    )
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (!noRoom) TextButton(enabled = !busy && name.isNotBlank(), onClick = {
                        change("accept") { h, srv -> adminApi.accept(r.id, name, h, srv); "friends now" }
                    }) { Text("accept", color = Domovoi.colors.brand) }
                    TextButton(enabled = !busy, onClick = { confirm = true }) { Text("decline", color = Domovoi.colors.fgMuted) }
                }
            }
            r.direction == "in" -> FhPlain(FhAdminWords.accepted(r), color = Domovoi.colors.fgMuted)
            else -> {
                FhPlain(FhAdminWords.outgoing(r), color = Domovoi.colors.fgMuted)
                fhOutgoingError(r)?.let {
                    FhPlain(it, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgSubtle)
                }
            }
        }
    }
    if (confirm) {
        ConfirmDialog(
            title = "Decline this request?",
            body = FhAdminWords.declineBody(r),
            confirmLabel = "decline",
            destructive = true,
            onConfirm = { change("decline") { h, srv -> adminApi.decline(r.id, h, srv); "request declined" } },
            onDismiss = { confirm = false },
        )
    }
}

@Composable
private fun FriendAdminRow(
    f: FhFriend,
    busy: Boolean,
    adminApi: FriendHousesAdminApi,
    groups: FhFriendGroups,
    controls: Boolean,
    change: (String, suspend (Map<String, String>, String) -> String) -> Unit,
    onBlock: () -> Unit,
) {
    val app = LocalApp.current
    val scope = rememberCoroutineScope()
    var removing by remember { mutableStateOf(false) }
    var check by remember(f.id) { mutableStateOf<FhCheck>(FhCheck.Idle) }
    var checkProblem by remember(f.id) { mutableStateOf<String?>(null) }
    val name = f.name.ifBlank { "this house" }
    Row(Modifier.fillMaxWidth().padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        FhPlain(name, modifier = Modifier.weight(1f), maxLines = 1)
        TextButton(enabled = !busy, onClick = { removing = true }) { Text("remove", color = Domovoi.colors.fgMuted) }
        TextButton(enabled = !busy, onClick = onBlock) { Text("block", color = Domovoi.colors.err) }
    }
    if (fhTrue(f.unconfirmed)) {
        FhPlain(FhAdminWords.UNCONFIRMED, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
    }
    // Whether the friend's house is on. A friend that isn't close is looked
    // at only when asked: pressing the line runs one check (it can take
    // minutes, so the screen stays usable; leaving the screen cancels it).
    fhPresenceLine(f, check)?.let { line ->
        val canCheck = fhCanCheck(f, groups, check)
        TextButton(
            enabled = canCheck, onClick = {
                checkProblem = null
                scope.launch {
                    (fhRunCheck(app.friendHouses.api, f.id) { check = it } as? FhCheckOutcome.Problem)?.let { checkProblem = it.text }
                }
            },
        ) { Text(line, color = Domovoi.colors.fgMuted, style = MaterialTheme.typography.bodySmall) }
    }
    checkProblem?.let { FhPlain(it, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.warn) }
    if (controls && groups.canToggle(f)) {
        TextButton(enabled = !busy, onClick = {
            val make = !f.close
            change("close friend") { h, srv ->
                adminApi.setClose(f.id, make, h, srv)
                if (make) FhCloseWords.CLOSE_DONE else FhCloseWords.NOT_CLOSE_DONE
            }
        }) { Text(if (f.close) FhCloseWords.NOT_CLOSE else FhCloseWords.MAKE_CLOSE, color = Domovoi.colors.brand) }
    }
    if (removing) {
        ConfirmDialog(
            title = "Remove $name?",
            body = FhAdminWords.removeBody(),
            confirmLabel = "remove",
            destructive = true,
            onConfirm = { change("remove") { h, srv -> adminApi.remove(f.id, h, srv); "$name removed" } },
            onDismiss = { removing = false },
        )
    }
}

/** The one-time note about the close friends picked on upgrade (admin). */
@Composable
private fun CloseNote(max: Int, busy: Boolean, onGotIt: () -> Unit) {
    Row(Modifier.fillMaxWidth().padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
        FhPlain(FhCloseWords.note(max), style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fg, modifier = Modifier.weight(1f))
        TextButton(enabled = !busy, onClick = onGotIt) { Text(FhCloseWords.GOT_IT, color = Domovoi.colors.brand) }
    }
}

@Composable
private fun BlockDialog(name: String, onDismiss: () -> Unit, onBlock: (keepMessages: Boolean, newAddress: Boolean) -> Unit) {
    var keep by remember { mutableStateOf(true) }
    var move by remember { mutableStateOf(true) }
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = Domovoi.colors.raised,
        title = { Text("Block $name?", style = MaterialTheme.typography.titleMedium) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(FhAdminWords.blockBody(name), style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgMuted)
                CheckRow(FhAdminWords.KEEP_MESSAGES, keep) { keep = it }
                CheckRow(FhAdminWords.NEW_ADDRESS, move) { move = it }
            }
        },
        confirmButton = {
            TextButton(onClick = { onBlock(keep, move); onDismiss() }) { Text("block", color = Domovoi.colors.err) }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("cancel", color = Domovoi.colors.fgMuted) } },
    )
}

@Composable
private fun CheckRow(text: String, on: Boolean, onChange: (Boolean) -> Unit) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 44.dp).toggleable(value = on, role = Role.Checkbox, onValueChange = onChange),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Checkbox(checked = on, onCheckedChange = null)
        Text(text, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fg, modifier = Modifier.padding(start = 8.dp))
    }
}

@Composable
private fun BlockedRow(
    b: FhBlockedHouse,
    busy: Boolean,
    adminApi: FriendHousesAdminApi,
    change: (String, suspend (Map<String, String>, String) -> String) -> Unit,
) {
    var confirm by remember { mutableStateOf(false) }
    val name = b.name?.takeIf { it.isNotBlank() } ?: "this house"
    Row(Modifier.fillMaxWidth().padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        FhPlain(name, modifier = Modifier.weight(1f), maxLines = 1)
        TextButton(enabled = !busy, onClick = { confirm = true }) { Text("unblock", color = Domovoi.colors.fgMuted) }
    }
    if (confirm) {
        ConfirmDialog(
            title = "Unblock $name?",
            body = FhAdminWords.unblockBody(name),
            confirmLabel = "unblock",
            onConfirm = { change("unblock") { h, srv -> adminApi.unblock(b.house, h, srv); "$name unblocked" } },
            onDismiss = { confirm = false },
        )
    }
}

/** A conversation's two admin actions: Save a copy, and Delete after the
 *  dashboard's confirm, which offers Save a copy first. */
@Composable
private fun ConversationActions(name: String, busy: Boolean, onSave: () -> Unit, onDelete: () -> Unit) {
    var confirm by remember { mutableStateOf(false) }
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        TextButton(enabled = !busy, onClick = onSave) { Text(FhAdminWords.SAVE_COPY, color = Domovoi.colors.brand) }
        TextButton(enabled = !busy, onClick = { confirm = true }) { Text(FhAdminWords.DELETE, color = Domovoi.colors.err) }
    }
    if (confirm) {
        AlertDialog(
            onDismissRequest = { confirm = false },
            containerColor = Domovoi.colors.raised,
            title = { Text(FhAdminWords.DELETE_TITLE, style = MaterialTheme.typography.titleMedium) },
            text = { FhPlain(FhAdminWords.deleteBody(name), color = Domovoi.colors.fgMuted) },
            confirmButton = {
                TextButton(enabled = !busy, onClick = { confirm = false; onDelete() }) {
                    Text(FhAdminWords.DELETE, color = Domovoi.colors.err)
                }
            },
            dismissButton = {
                Row {
                    TextButton(enabled = !busy, onClick = onSave) { Text(FhAdminWords.SAVE_FIRST, color = Domovoi.colors.brand) }
                    TextButton(onClick = { confirm = false }) { Text("cancel", color = Domovoi.colors.fgMuted) }
                }
            },
        )
    }
}
