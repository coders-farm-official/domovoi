package com.domovoi.app.ui.screens.chat

import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import com.domovoi.app.AppContainer
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.net.AdminSession
import com.domovoi.app.net.ApiState
import com.domovoi.app.net.decode
import com.domovoi.app.net.failureText
import com.domovoi.app.net.rememberApi
import com.domovoi.app.ui.components.parseInstant
import kotlinx.coroutines.launch
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.net.URLEncoder

/** A server thread as a row of Chat's list. */
internal fun ThreadRow.toChatRow(): ChatRow = ChatRow(
    place = ChatPlaceKind.Server,
    id = id.toString(),
    title = title ?: NEW_CHAT,
    snippet = last_snippet ?: "no messages yet",
    updatedMs = parseInstant(updated_at)?.toEpochMilli() ?: 0L,
    messages = message_count,
    archived = archived,
    match = match_snippet,
    usedInternet = used_internet,
    shared = shared,
    canWrite = writable,
    canDelete = deletable,
    owner = owner_name?.takeIf { mine != true && it.isNotBlank() },
)

/** The search route for [query]: `GET /api/chat/threads?q=` (archived
 *  threads included), and an admin's "All chats in the house" (`scope=all`)
 *  as the dashboard's chatRailPath adds it. */
internal fun threadSearchPath(query: String, all: Boolean = false): String =
    "/api/chat/threads?q=" + URLEncoder.encode(query.trim().take(SEARCH_MAX_CHARS), "UTF-8").replace("+", "%20") +
        (if (all) "&scope=all" else "")

/** The longest search the server takes. */
internal const val SEARCH_MAX_CHARS = 200

/** A home-server thread as plain text, for the share sheet. */
internal fun serverChatText(title: String, messages: List<MessageRow>): String = buildString {
    append(title).append("\n")
    append("Chat with Domovoi on the home server\n")
    messages.forEach { m ->
        val who = if (m.role == "user") (m.speaker_name ?: "You") else "Domovoi"
        val words = buildString {
            append(m.content.trim())
            m.error?.let { if (isNotEmpty()) append("\n"); append("[").append(it).append("]") }
        }
        append("\n").append(who).append(": ").append(words).append("\n")
    }
}

/**
 * The home server's chat as a Chat place: today's `/api/chat` threads, read
 * and deleted as the old thread list did, and [ConversationPane] (the REST
 * and SSE send, the server's voice view and photos) for a conversation.
 * Only offered while the server is in reach and allows chat
 * ([com.domovoi.app.net.Capabilities.aiEnabled]); the phone keeps no copy of these
 * threads. Rename and archive are the server's (`PATCH`), so they show on
 * every paired device; pins are this phone's own (ChatHome).
 */
@Composable
internal fun rememberServerChatPlace(): ChatPlace {
    val app = LocalApp.current
    val toast = LocalToast.current
    // Read again when this phone's device key comes or goes: a list read
    // without one shows the shared chats only (1.5.0).
    val keysTick by app.prefs.deviceKeysChanged.collectAsState()
    // An admin's "All chats in the house" (`scope=all`). The list, its
    // search, and every read and change of a chat go with this phone's
    // admin session while it holds one (ChatAsAdmin.kt, CH-08); signing in
    // or out reads the list again.
    val adminState by app.admin.state.collectAsState()
    val adminServer by app.prefs.serverUrl.collectAsState()
    val asAdmin = adminHere(adminState, adminServer)
    var wantAll by rememberSaveable { mutableStateOf(false) }
    val all = chatListAll(asAdmin, wantAll)
    // Who the list is read as (R7-APP-1): whose phone the server says this
    // is, the household token, and whether it called this a shared screen.
    // Any change reads the list again, and the old one is never shown for
    // the new answer (rememberApi; net/PersonScope.kt clears it at once).
    val asWho = rememberChatReader()
    val threads = rememberApi("chat-threads", keysTick, all, asAdmin, asWho, eventTypes = setOf("chat.changed")) {
        chatCall(it, "GET", threadListPath(archived = false, all = all)).decode<ThreadList>().threads
    }
    val archived = rememberApi("chat-threads-archived", keysTick, all, asAdmin, asWho, eventTypes = setOf("chat.changed")) {
        chatCall(it, "GET", threadListPath(archived = true, all = all)).decode<ThreadList>().threads
    }
    // Whether the server's chat model is installed: the first default place.
    val models = rememberApi("chat-models") {
        it.api.get("/api/chat/models").decode<ChatModelsInfo>()
    }
    // The server these rows were read from: a delete, rename or archive goes
    // there only (never to a server the app moved to meanwhile).
    val listServer by app.prefs.serverUrl.collectAsState()
    return ServerChatPlace(app, toast, listServer, threads, archived, serverHasChatModel(models.data), all, asAdmin) { wantAll = it }
}

/** Who the active server's chat list is read as, as one value that
 *  changes with any of: the owner it last named, the household token (as a
 *  digest), its shared-screen answer, and whether this phone's sign-in is
 *  confirmed (`chats_follow`: the list then holds the person's followed chats). */
internal data class ChatReader(val owner: Long?, val token: String, val shared: Boolean?, val chatsFollow: Boolean? = null)

@Composable
private fun rememberChatReader(): ChatReader {
    val app = LocalApp.current
    val server by app.prefs.serverUrl.collectAsState()
    val owners by app.prefs.deviceOwners.collectAsState()
    val token by app.prefs.deviceToken.collectAsState()
    val shared by app.prefs.sharedScreens.collectAsState()
    return chatReader(server, owners, token, shared)
}

internal fun chatReader(
    server: String,
    owners: Map<String, com.domovoi.app.net.DeviceOwner>,
    token: String?,
    shared: Map<String, Boolean>,
): ChatReader = ChatReader(
    owner = owners[com.domovoi.app.data.ServerCredentials.normalize(server)]?.id,
    chatsFollow = owners[com.domovoi.app.data.ServerCredentials.normalize(server)]?.chatsFollow,
    token = com.domovoi.app.net.PersonScope.Key.digest(token),
    shared = com.domovoi.app.data.ServerCredentials.sharedAnswerFor(shared, server),
)

private class ServerChatPlace(
    private val app: AppContainer,
    private val toast: (String) -> Unit,
    private val server: String,
    private val threads: ApiState<List<ThreadRow>>,
    private val archivedThreads: ApiState<List<ThreadRow>>,
    override val ready: Boolean?,
    override val allChats: Boolean,
    private val asAdmin: Boolean,
    private val setAll: (Boolean) -> Unit,
) : ChatPlace {
    override val kind = ChatPlaceKind.Server

    private val rows = threads.data.orEmpty() + archivedThreads.data.orEmpty()

    override val chats: List<ChatRow> = rows.map { it.toChatRow() }

    // Loaded once the list answered (or failed: an empty list is still an
    // answer, and a new chat starts).
    override val loaded: Boolean = !threads.loading

    override fun refresh() {
        threads.refresh()
        archivedThreads.refresh()
    }

    // F-A010: destructive, so it is confirmed first (web chat.jsx parity);
    // the household's, so it says whose it is.
    // Private chats (1.5.0): a private one's is this phone's (and the
    // admins'); a shared one's is the household's.
    override fun deleteText(row: ChatRow): String = deleteChatText(row.title, row.shared)

    override val offersScope: Boolean = offersAdminScope(asAdmin)

    override fun showAllChats(all: Boolean) = setAll(all)

    override fun delete(row: ChatRow) {
        app.scope.launch {
            runCatching { chatCall(app, "DELETE", "/api/chat/threads/${row.id}", onlyTo = server) }
                .onFailure { toast(failureText("delete", it)) }
            refresh()
        }
    }

    override fun rename(row: ChatRow, title: String) {
        val name = title.trim()
        if (name.isEmpty()) return
        app.scope.launch {
            runCatching { chatCall(app, "PATCH", "/api/chat/threads/${row.id}", buildJsonObject { put("title", name) }, onlyTo = server) }
                .onFailure { toast(failureText("rename", it)) }
            refresh()
        }
    }

    override fun setArchived(row: ChatRow, archived: Boolean) {
        app.scope.launch {
            runCatching { chatCall(app, "PATCH", "/api/chat/threads/${row.id}", buildJsonObject { put("archived", archived) }, onlyTo = server) }
                .onSuccess { toast(if (archived) "archived" else "moved back to chats") }
                .onFailure { toast(failureText(if (archived) "archive" else "move back", it)) }
            refresh()
        }
    }

    // A failure is thrown: the list says it couldn't search, not "no chats
    // match".
    override suspend fun search(query: String): List<ChatRow> =
        chatCall(app, "GET", threadSearchPath(query, allChats)).decode<ThreadList>().threads.map { it.toChatRow() }

    override suspend fun shareText(row: ChatRow): String? = runCatching {
        val messages = chatCall(app, "GET", "/api/chat/threads/${row.id}/messages").decode<MessageList>().messages
        serverChatText(row.title, messages)
    }.getOrNull()

    @Composable
    override fun Conversation(row: ChatRow?, frame: ChatFrame) {
        val thread = row?.let { r ->
            rows.firstOrNull { it.id.toString() == r.id }
                ?: r.id.toLongOrNull()?.let { ThreadRow(id = it, title = r.title) }
        }
        // The title as the list has it now (the model's title arrives after
        // the first reply; a rename on another device shows too).
        val titleOf = { id: Long? -> id?.let { i -> rows.firstOrNull { it.id == i }?.title } }
        ConversationPane(
            thread, frame, titleOf = titleOf,
            rowOf = { id -> id?.let { i -> rows.firstOrNull { it.id == i } } },
            onCreated = { threads.refresh() },
            onDropped = { threads.refresh() },
            onVoiceTurn = { threads.refresh() },
        )
    }
}
