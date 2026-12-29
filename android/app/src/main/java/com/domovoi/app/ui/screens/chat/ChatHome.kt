package com.domovoi.app.ui.screens.chat

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.clickable
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.ime
import androidx.compose.ui.platform.LocalDensity
import com.domovoi.app.ui.stage.ChatStatus
import com.domovoi.app.ui.stage.ChatStatusInput
import com.domovoi.app.ui.stage.HouseStage
import com.domovoi.app.ui.stage.StageAction
import com.domovoi.app.ui.stage.StageSize
import com.domovoi.app.ui.stage.chatStatus
import com.domovoi.app.ui.stage.rememberChatStageView
import com.domovoi.app.ui.stage.rememberStageSheet
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.outlined.Archive
import androidx.compose.material.icons.outlined.Lock
import androidx.compose.material.icons.outlined.MoreVert
import androidx.compose.material.icons.outlined.Public
import androidx.compose.material.icons.outlined.PushPin
import androidx.compose.material.icons.outlined.Share
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.SwipeToDismissBox
import androidx.compose.material3.SwipeToDismissBoxValue
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberSwipeToDismissBoxState
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.CustomAccessibilityAction
import androidx.compose.ui.semantics.customActions
import androidx.compose.ui.text.style.TextAlign
import com.domovoi.app.data.ServerCredentials
import com.domovoi.app.ui.components.shareText
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.runtime.snapshotFlow
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.Button
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.assistant.AssistantSupport
import com.domovoi.app.assistant.DeviceTier
import com.domovoi.app.net.LocalCapabilities
import com.domovoi.app.net.decode
import com.domovoi.app.net.rememberApi
import com.domovoi.app.net.LocalSharedScreen
import com.domovoi.app.ui.components.ConfirmDialog
import com.domovoi.app.ui.components.DomovoiCard
import com.domovoi.app.ui.components.EmptyState
import com.domovoi.app.ui.components.PageHeader
import com.domovoi.app.ui.components.Pill
import com.domovoi.app.ui.components.Tone
import com.domovoi.app.ui.components.relTime
import com.domovoi.app.ui.screens.assistant.rememberPhoneChatPlace
import com.domovoi.app.ui.screens.assistant.unsupportedText
import com.domovoi.app.ui.shell.keyboardCrowdsTheWindow
import com.domovoi.app.ui.theme.Domovoi
import java.time.Instant

/**
 * Chat (Route.Chat): one history list and one conversation view for the
 * chats on this phone and on the home server (assistant plan part 6,
 * ChatPlace.kt). [away]: the local shell, where the home server isn't in
 * reach (or the person chose this phone's media); its chats are not listed
 * then, and [awayLine] says when they come back.
 */
@Composable
fun ChatScreen(away: Boolean = false, awayLine: String? = null, awayChat: Boolean = false) {
    val app = LocalApp.current
    val shared = LocalSharedScreen.current
    val phoneEngine = AssistantSupport.available
    // The controller is built only where the phone place can exist: never
    // on a 32-bit install, nor on a shared screen.
    val assistant = if (phoneEngine && !shared) app.assistant else null
    val phoneTier = if (assistant != null) assistant.state.collectAsState().value.tier else null
    // The phone's one-line news (a delete that failed, say), wherever Chat
    // is showing: the list as much as a phone chat.
    if (assistant != null) {
        val toast = LocalToast.current
        LaunchedEffect(assistant) { assistant.messages.collect { toast(it) } }
    }
    val facts = PlaceFacts(
        away = away,
        // With AI off the house's chat still does house commands (core-0100):
        // listed and startable, with the notice at the top.
        serverChatOn = true,
        phoneEngine = phoneEngine,
        phoneCapable = phoneTier != DeviceTier.Unsupported,
        shared = shared,
        awayChat = awayChat,
    )
    val listed = listedPlaces(facts)
    // Away from home, the server's chats come over its away onion (AwayChatPlace.kt).
    val server = when {
        ChatPlaceKind.Server !in listed -> null
        away -> rememberAwayChatPlace()
        else -> rememberServerChatPlace()
    }
    val phone = if (ChatPlaceKind.Phone in listed && assistant != null) rememberPhoneChatPlace(assistant) else null
    val places = listOfNotNull(server, phone)
    val startable = startablePlaces(facts)
    val lastUsed by app.prefs.chatPlace.collectAsState()
    // The household note stays on the chip for this whole visit, so it is
    // still there while the first home-server message is being written.
    // With a device key (1.5.0) a new home-server chat is private, so the
    // chip never says "shared with the household" (ChatPrivacy.kt says
    // what each chat is).
    val serverShareSeen = remember { app.prefs.chatServerShareSeen.value }
    val serverUrl by app.prefs.serverUrl.collectAsState()
    val keysTick by app.prefs.deviceKeysChanged.collectAsState()
    val serverKeyed = remember(serverUrl, keysTick) { app.prefs.holdsDeviceKey(serverUrl) }
    // A help notification's tap: its home-server thread (alerts/HelpNotifier.kt).
    val pendingThread by app.pendingChatThread.collectAsState()
    val pendingPhone by app.pendingPhoneChat.collectAsState()
    val unsupported = assistant?.state?.value?.memory
        ?.takeIf { phoneEngine && !facts.phoneCapable }
        ?.let { unsupportedText(it.marketedGb, it.lowRamDevice) }
    val pins by app.prefs.chatPins.collectAsState()
    val context = LocalContext.current
    val awayTick by app.prefs.awayChanged.collectAsState()
    val awayHeld = remember(serverUrl, awayTick) { app.prefs.holdsAway(serverUrl) }
    var askAwayOff by remember { mutableStateOf(false) }
    // Messages written away that are still on this phone: found from the list,
    // away and at home. Never on a shared screen.
    val keptTick by app.awayKept.changes.collectAsState()
    // What is kept is wiped with the house, so it shows even while away chat
    // still has to be set up again.
    // Read on the store's queue: opening it can take the Keystore a while.
    var unsent by remember(serverUrl, shared) { mutableStateOf(emptyList<UnsentChat>()) }
    LaunchedEffect(serverUrl, keptTick, shared) {
        unsent = if (shared) emptyList() else unsentChats(app.awayKept.submit { forHouse(serverUrl) }.await())
    }
    // At home the list's server chats are the home ones: an unsent one opens
    // over the away link, where it was written.
    var unsentOpen by remember { mutableStateOf(false) }
    val unsentPlace = if (!away && (unsent.isNotEmpty() || unsentOpen)) rememberAwayUnsentPlace() else null
    val request by app.pendingChat.collectAsState()
    // Whether the house can read a picture: the empty list's hint leaves out
    // "or a picture" when it can't. Not asked away from home.
    val hintModels = rememberApi("chat-models-hint", away) { a ->
        if (away) null else a.api.get("/api/chat/models").decode<ChatModelsInfo>()
    }
    // Under the list, signed in: whether this person's chats follow them
    // onto this phone (ChatPrivacy.kt chatFollowNote). Home only.
    val followOwners by app.prefs.deviceOwners.collectAsState()
    val followKeyPending by app.prefs.keyPending.collectAsState()
    val reconnectSet by app.prefs.reconnectNeeded.collectAsState()
    val reconnectNote = remember(reconnectSet, serverUrl) { app.prefs.reconnectNeededAt(serverUrl) }
    val followNote = if (away || server == null) null else chatFollowNote(
        followsOn = com.domovoi.app.net.LocalCapabilities.current.chatsFollowPerson,
        sharedScreen = shared,
        owner = followOwners[ServerCredentials.normalize(serverUrl)],
        keyPending = followKeyPending[ServerCredentials.normalize(serverUrl)] != null,
        hasKey = serverKeyed,
        reconnectNeeded = reconnectNote,
    )
    // Away: how the connection to the house stands, for the list (ui/stage/).
    var listStatus: ChatStatus? = null
    var listStage: (@Composable (StageSize) -> Unit)? = null
    if (away && server != null) {
        val link by app.away.link.collectAsState()
        val notes by app.prefs.awayNotes.collectAsState()
        val readyAt by app.away.readyAt.collectAsState()
        val status = chatStatus(ChatStatusInput(link, notes[ServerCredentials.normalize(serverUrl)]))
        listStatus = status
        val stageState = app.awayStage
        val stage = rememberChatStageView(
            stageState, status, "${app.away.activeHouse()}#${app.away.runs}", readyAt,
            active = stageState.conversations == 0,
        )
        val scope = rememberCoroutineScope()
        var dismissed by remember(stage?.stage) { mutableStateOf(false) }
        val openSheet = rememberStageSheet(stage)
        // Not shown yet (a connect under a second old): nothing, rather than
        // "no chats yet" for a house still being reached.
        if (stage == null && status.view != null) listStage = { }
        if (stage != null) {
            listStage = { asked ->
                val size = if (dismissed || WindowInsets.ime.getBottom(LocalDensity.current) > 0) StageSize.Strip else asked
                HouseStage(
                    stage,
                    size,
                    actions = stage.actions.filter { it != StageAction.Ok || size != StageSize.Strip },
                    enabled = { it != StageAction.TryNow || !stageState.trying },
                    trying = stageState.trying,
                    openSheet = openSheet,
                ) { a ->
                    when (a) {
                        StageAction.TryNow -> stageState.tryNow(scope, { app.away.lightCheck() }) {
                            places.firstOrNull { it.kind == ChatPlaceKind.Server }?.refresh()
                        }
                        StageAction.Ok -> dismissed = true
                        else -> Unit
                    }
                }
            }
        }
    }
    Column(Modifier.fillMaxSize()) {
        // Calls from away: a Call button per room, only where away calling can work.
        if (away && server != null && !shared) {
            // "This phone" picked by hand has no header Call button: Chat
            // still hears a room's ring.
            com.domovoi.app.calls.AwayCallWatch()
            AwayCallRooms()
        }
        Box(Modifier.weight(1f)) {
            ChatHome(
                request = request,
                onRequestTaken = { app.pendingChat.value = null },
                places = places,
                startable = startable,
                lastUsed = ChatPlaceKind.of(lastUsed),
                pins = pins,
                server = ServerCredentials.normalize(serverUrl),
                onPin = app.prefs::setChatPinned,
                onShare = { title, text -> shareText(context, title, text) },
                serverShareSeen = serverShareSeen || serverKeyed,
                awayLine = if (away && server != null) listStatus?.line else awayLine?.takeIf { away },
                awayStage = listStage,
                subtitle = chatSubtitle(startable),
                emptyHint = emptyHint(startable, unsupported, visionMissing(hintModels.data)),
                onUsed = { kind ->
                    app.prefs.setChatPlace(kind.key)
                    if (kind == ChatPlaceKind.Server) app.prefs.setChatServerShareSeen()
                },
                openThread = pendingThread?.let { (id, title) -> id.toString() to title },
                onThreadOpened = { app.pendingChatThread.value = null },
                openNewPhone = pendingPhone,
                onNewPhoneOpened = { app.pendingPhoneChat.value = false },
                onAwayOff = if (away && server != null && awayHeld) ({ askAwayOff = true }) else null,
                unsent = unsent,
                unsentHint = if (awayHeld) UNSENT_HINT else UNSENT_NOT_SET_UP_HINT,
                unsentPlace = unsentPlace,
                onUnsentOpen = { unsentOpen = it },
            )
        }
        followNote?.let { Box(Modifier.padding(horizontal = 16.dp)) { ChatNote(it) } }
    }
    if (askAwayOff) {
        val toast = LocalToast.current
        com.domovoi.app.ui.components.ConfirmDialog(
            title = "turn off chat from away",
            body = "This phone stops reaching your house from away, and its keys for it are deleted. You can turn it on again in Settings, at home.",
            confirmLabel = "turn off",
            destructive = true,
            onConfirm = {
                askAwayOff = false
                app.scope.launch {
                    val r = com.domovoi.app.away.AwayEnroll.leaveFromAway(app.away.client, app.prefs, serverUrl)
                    toast(awayOffToast(r))
                }
            },
            onDismiss = { askAwayOff = false },
        )
    }
}

/** "turn off chat from away", in Chat's list while away. */
const val AWAY_OFF_ACTION = "turn off chat from away"

/** What turning it off from away came to. */
internal fun awayOffToast(r: com.domovoi.app.away.LeaveResult): String = when (r) {
    com.domovoi.app.away.LeaveResult.Left -> "chat from away is off"
    is com.domovoi.app.away.LeaveResult.Kept -> com.domovoi.app.away.AwayText.LEAVE_KEPT
}

/** The list's subtitle, by the places a chat can start in now ([startable]):
 *  never a place that can't. */
internal fun chatSubtitle(startable: List<ChatPlaceKind>): String = when {
    ChatPlaceKind.Server in startable && ChatPlaceKind.Phone in startable ->
        "text chat with Domovoi — on this phone, or on your home server"
    ChatPlaceKind.Phone in startable -> "text chat with Domovoi on this phone — no server needed"
    ChatPlaceKind.Server in startable -> "text chat with Domovoi — runs on your own hardware"
    else -> "text chat with Domovoi"
}

/** The empty list's hint: how to start, or why nothing can start here. */
internal fun emptyHint(startable: List<ChatPlaceKind>, unsupported: String?, picturesOff: Boolean = false): String? = when {
    ChatPlaceKind.Server in startable -> "start one — ${attachHint(picturesOff)}"
    ChatPlaceKind.Phone in startable -> "start one — it runs on this phone, with no internet"
    else -> unsupported
}

/** The chat open in Chat's conversation view: [row] null is a new chat in
 *  [place]; [visit] tells two openings of the same chat apart; [first]: a
 *  message from the list's "Message Domovoi…" box, sent as it opens. */
private data class OpenChat(
    val place: ChatPlaceKind,
    val row: ChatRow?,
    val visit: Int,
    val first: String? = null,
    /** Opened from the "not sent" lines. */
    val unsent: Boolean = false,
)

/** A chat with messages written away that haven't reached the house
 *  ([chatId] null: a chat not made yet). */
internal data class UnsentChat(val chatId: Long?, val title: String, val count: Int, val preview: String)

/** The list's "not sent" lines, the chat with the oldest first. */
internal fun unsentChats(kept: List<com.domovoi.app.away.KeptMessage>): List<UnsentChat> =
    kept.sortedBy { it.queuedAt }.groupBy { it.chatId }.map { (chatId, ms) ->
        UnsentChat(
            chatId,
            ms.firstNotNullOfOrNull { it.chatTitle?.takeIf { t -> t.isNotBlank() } } ?: NEW_CHAT,
            ms.size,
            ms.first().text.trim().ifEmpty { "a picture" }.replace('\n', ' ').take(80),
        )
    }

internal fun unsentLine(c: UnsentChat): String =
    "${c.count} ${if (c.count == 1) "message" else "messages"} not sent · ${c.title}"

/** Said with the lines: where they are and for how long. */
internal val UNSENT_HINT = "Saved on this phone for ${com.domovoi.app.away.AwayKeptStore.KEEP_DAYS} days. " +
    "Nothing is sent until you open it and tap Send now."

internal val UNSENT_NOT_SET_UP_HINT = "Saved on this phone for ${com.domovoi.app.away.AwayKeptStore.KEEP_DAYS} days. " +
    "To send, set up chat from away again in Settings, at home."


/** Chat's text fields (search, "Message Domovoi…"): (value, onChange,
 *  placeholder, modifier). A local so the JVM tests, which have no Android
 *  resources for Material's text field, can put a plain one in. */
internal val LocalChatField = staticCompositionLocalOf<@Composable (String, (String) -> Unit, String, Modifier) -> Unit> {
    { value, onChange, placeholder, modifier ->
        OutlinedTextField(
            value = value,
            onValueChange = onChange,
            placeholder = { Text(placeholder) },
            modifier = modifier,
            singleLine = placeholder == SEARCH_HINT,
            maxLines = 4,
        )
    }
}

/** How long typing pauses before a search runs. */
private const val SEARCH_DEBOUNCE_MS = 250L

/**
 * Chat with no Android behind it (the tests compose it with fake places):
 * the history list of every place's chats, pinned first and then by last
 * use, each with its chip, a search across them, the "archived" view at
 * the end, and the "Message Domovoi…" box pinned at the bottom, which
 * starts a new chat in [defaultPlace] (its picker moves it while nothing is
 * said; [startable]: the places that work right now). With no chats at all,
 * a new chat opens at once (assistant plan part 7). Each chat's long-press
 * menu (and its "more" button) renames, pins ([pins], [onPin]: this
 * phone's own), archives, shares and deletes it; a swipe archives it.
 */
@Composable
internal fun ChatHome(
    places: List<ChatPlace>,
    startable: List<ChatPlaceKind>,
    lastUsed: ChatPlaceKind?,
    serverShareSeen: Boolean,
    awayLine: String?,
    subtitle: String,
    emptyHint: String?,
    onUsed: (ChatPlaceKind) -> Unit,
    pins: Set<String> = emptySet(),
    server: String = "",
    onPin: (String, Boolean) -> Unit = { _, _ -> },
    onShare: (String, String) -> Unit = { _, _ -> },
    /** A home-server thread to open now (id, title): help steps' tap. */
    openThread: Pair<String, String>? = null,
    onThreadOpened: () -> Unit = {},
    /** A new phone chat to open now: "Ask Domovoi for help" away from home. */
    openNewPhone: Boolean = false,
    onNewPhoneOpened: () -> Unit = {},
    request: ChatOpenRequest? = null,
    onRequestTaken: () -> Unit = {},
    /** Away with chat from away set up: "turn off chat from away" under
     *  [awayLine] (away.leave, §4.7); null: not offered. */
    onAwayOff: (() -> Unit)? = null,
    /** Chats with messages that haven't reached the house. */
    unsent: List<UnsentChat> = emptyList(),
    /** Where those open when not in the server's own place (at home). */
    unsentPlace: ChatPlace? = null,
    onUnsentOpen: (Boolean) -> Unit = {},
    unsentHint: String = UNSENT_HINT,
    /** Away: the house stage, at the size asked (ui/stage/); null: none. */
    awayStage: (@Composable (StageSize) -> Unit)? = null,
) {
    var open by remember { mutableStateOf<OpenChat?>(null) }
    var visits by remember { mutableIntStateOf(0) }
    val serverListed = places.any { it.kind == ChatPlaceKind.Server }
    LaunchedEffect(openThread, serverListed) {
        val (id, title) = openThread ?: return@LaunchedEffect
        // Until the home server's chats are listed (its capabilities still
        // loading at a cold start, or away from home) the ask waits.
        if (!serverListed) return@LaunchedEffect
        open = OpenChat(ChatPlaceKind.Server, ChatRow(ChatPlaceKind.Server, id, title, null, 0L, 0), ++visits)
        onThreadOpened()
    }
    val phoneStartable = ChatPlaceKind.Phone in startable
    LaunchedEffect(openNewPhone, phoneStartable) {
        if (!openNewPhone || !phoneStartable) return@LaunchedEffect
        open = OpenChat(ChatPlaceKind.Phone, null, ++visits)
        onNewPhoneOpened()
    }
    // A chat asked for from outside (Files' "Ask about this document"):
    // opened here once its place is listed.
    LaunchedEffect(request, places.map { it.kind }) {
        val r = request ?: return@LaunchedEffect
        val kind = ChatPlaceKind.of(r.place) ?: return@LaunchedEffect onRequestTaken()
        if (places.none { it.kind == kind }) return@LaunchedEffect
        open = OpenChat(kind, ChatRow(kind, r.id, NEW_CHAT, null, 0L, 0), ++visits)
        onRequestTaken()
    }
    var deleteTarget by remember { mutableStateOf<ChatRow?>(null) }
    var renameTarget by remember { mutableStateOf<ChatRow?>(null) }
    var showArchived by remember { mutableStateOf(false) }
    var query by remember { mutableStateOf("") }
    var hits by remember { mutableStateOf<List<ChatRow>?>(null) }
    var searchFailed by remember { mutableStateOf(false) }
    var draft by remember { mutableStateOf("") }
    var autoOpened by remember { mutableStateOf(false) }
    val listState = rememberLazyListState()
    var listTouched by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    val chip = { kind: ChatPlaceKind -> placeChip(kind, serverShareSeen) }
    val serverReady = places.firstOrNull { it.kind == ChatPlaceKind.Server }?.ready
    val fallbackPlace = defaultPlace(startable, lastUsed, serverReady)
    var boxPlace by remember { mutableStateOf<ChatPlaceKind?>(null) }
    val newPlace = boxPlace?.takeIf { it in startable } ?: fallbackPlace

    val all = withPins(places.flatMap { it.chats }, pins, server)
    val rows = orderChats(all)
    val archived = archivedChats(all)

    // No chats at all, once every place has said so: a new chat opens at
    // once, as it did before there was a list (once per visit to Chat).
    val allLoaded = places.all { it.loaded }
    LaunchedEffect(allLoaded, all.isEmpty(), fallbackPlace) {
        if (!autoOpened && allLoaded && all.isEmpty() && open == null && fallbackPlace != null) {
            autoOpened = true
            open = OpenChat(fallbackPlace, null, ++visits)
        }
    }
    // A search across every place, after a short pause in the typing.
    LaunchedEffect(query) {
        val q = query.trim()
        if (q.isEmpty()) {
            hits = null
            return@LaunchedEffect
        }
        delay(SEARCH_DEBOUNCE_MS)
        var failed = false
        val found = places.flatMap { p ->
            try {
                p.search(q)
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                failed = true
                emptyList()
            }
        }
        searchFailed = failed
        hits = withPins(found, pins, server).sortedByDescending { it.updatedMs }
    }

    val current = open
    val place = current?.let { o ->
        unsentPlace?.takeIf { o.unsent } ?: places.firstOrNull { it.kind == o.place }
    }
    LaunchedEffect(current?.unsent == true) { onUnsentOpen(current?.unsent == true) }
    // The place went (the server's AI switched off, say): back to the list.
    LaunchedEffect(current, place) { if (current != null && place == null) open = null }
    if (current != null && place != null) {
        val close = {
            open = null
            places.forEach { it.refresh() }
        }
        // F-A006: the system back key closes the conversation like the
        // in-app chevron does.
        BackHandler(onBack = close)
        key(current.visit, current.place) {
            place.Conversation(
                current.row,
                ChatFrame(
                    chip = chip(current.place),
                    onBack = close,
                    picker = if (current.row == null && !current.unsent && startable.isNotEmpty()) {
                        { PlacePicker(startable, current.place, chip) { k -> open = current.copy(place = k, first = null) } }
                    } else {
                        null
                    },
                    onSent = { onUsed(current.place) },
                    firstMessage = current.first,
                    truePrivateNote = ChatPlaceKind.Phone in startable,
                ),
            )
        }
        return
    }

    if (showArchived) BackHandler { showArchived = false }
    val searching = query.isNotBlank()
    val openRow = { row: ChatRow -> open = OpenChat(row.place, row, ++visits) }
    val act = { row: ChatRow, action: String ->
        val owner = places.firstOrNull { it.kind == row.place }
        // Only what the row offers (a swipe archives too): what the server
        // would refuse isn't done.
        if (action in rowActions(row)) when (action) {
            ACTION_RENAME -> renameTarget = row
            ACTION_PIN, ACTION_UNPIN -> onPin(pinKey(row, server), action == ACTION_PIN)
            ACTION_ARCHIVE -> owner?.setArchived(row, true)
            ACTION_UNARCHIVE -> owner?.setArchived(row, false)
            ACTION_SHARE -> scope.launch { owner?.shareText(row)?.let { onShare(row.title, it) } }
            ACTION_DELETE -> deleteTarget = row
        }
        Unit
    }
    Column(Modifier.fillMaxSize().padding(horizontal = 16.dp)) {
        Spacer(Modifier.height(16.dp))
        PageHeader(
            "Chat", subtitle,
            actions = if (startable.isEmpty()) null else {
                {
                    Button(onClick = {
                        if (newPlace != null) open = OpenChat(newPlace, null, ++visits)
                    }) { Text("new chat") }
                }
            },
        )
        Spacer(Modifier.height(12.dp))
        if (all.isNotEmpty() || searching) {
            LocalChatField.current(query, { query = it }, SEARCH_HINT, Modifier.fillMaxWidth())
            Spacer(Modifier.height(8.dp))
        }
        awayLine?.let {
            Text(it, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
            Spacer(Modifier.height(8.dp))
        }
        places.firstNotNullOfOrNull { it.savedLine }?.let {
            Text(
                it, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
            )
            Spacer(Modifier.height(8.dp))
        }
        onAwayOff?.let { off ->
            TextButton(onClick = off) { Text(AWAY_OFF_ACTION, color = Domovoi.colors.fgMuted) }
        }
        // An admin's filter (1.5.0): this phone's and the shared chats, or
        // every chat in the house.
        places.firstOrNull { it.offersScope }?.let { p ->
            ScopeFilter(p.allChats, p::showAllChats)
            Spacer(Modifier.height(8.dp))
        }
        if (showArchived && !searching) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                IconButton(onClick = { showArchived = false }) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "back to chats", tint = Domovoi.colors.fg)
                }
                Text("archived", style = MaterialTheme.typography.titleSmall, color = Domovoi.colors.fg,
                    modifier = Modifier.semantics { heading() })
            }
        }
        val shown = when {
            searching -> hits.orEmpty()
            showArchived -> archived
            else -> rows
        }
        // The places' lists arrive at different moments; a chat landing above
        // the first one shown would leave the list scrolled part-way into it.
        // Until the person scrolls it, the list stays at its top.
        val firstKey = shown.firstOrNull()?.let { "${it.place.key}:${it.id}" }
        LaunchedEffect(firstKey, showArchived, searching) {
            val away = listState.firstVisibleItemIndex != 0 || listState.firstVisibleItemScrollOffset != 0
            if (!listTouched && away) listState.scrollToItem(0)
        }
        LaunchedEffect(listState) {
            snapshotFlow { listState.isScrollInProgress }.collect { if (it) listTouched = true }
        }
        if (searching && searchFailed && shown.isNotEmpty()) {
            Text("$SEARCH_FAILED everywhere: some chats may be missing", style = MaterialTheme.typography.bodySmall,
                color = Domovoi.colors.fgMuted)
            Spacer(Modifier.height(6.dp))
        }
        if (!showArchived && !searching && unsent.isNotEmpty() &&
            (unsentPlace != null || places.any { it.kind == ChatPlaceKind.Server })
        ) {
            UnsentLines(unsent, unsentHint) { c ->
                val row = c.chatId?.let { ChatRow(ChatPlaceKind.Server, it.toString(), c.title, null, 0L, 0) }
                open = OpenChat(ChatPlaceKind.Server, row, ++visits, unsent = true)
            }
            Spacer(Modifier.height(8.dp))
        }
        val stageInList = shown.isEmpty() && !searching && !showArchived
        if (!stageInList) awayStage?.invoke(StageSize.Strip)
        Box(Modifier.weight(1f).fillMaxWidth()) {
            val stage = awayStage.takeIf { stageInList }
            when {
                searching && hits == null -> Unit
                // In the empty list's place: "no chats yet" would be untrue
                // of a house that hasn't been reached.
                shown.isEmpty() && stage != null -> BoxWithConstraints(Modifier.fillMaxSize()) {
                    val small = maxHeight < 380.dp
                    Column(
                        Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).heightIn(min = maxHeight),
                        verticalArrangement = Arrangement.Center,
                    ) { stage(if (small) StageSize.Strip else StageSize.Full) }
                }
                shown.isEmpty() -> EmptyState(
                    when {
                        searching && searchFailed -> SEARCH_FAILED
                        searching -> "no chats match"
                        showArchived -> "no archived chats"
                        else -> "no chats yet"
                    },
                    if (searching || showArchived) null else emptyHint,
                )
                else -> LazyColumn(state = listState, verticalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxSize()) {
                    items(shown, key = { "${it.place.key}:${it.id}" }) { row ->
                        SwipeToArchive(row, onArchive = { act(row, if (row.archived) ACTION_UNARCHIVE else ACTION_ARCHIVE) }) {
                            ChatRowCard(
                                row, chip(row.place),
                                onOpen = { openRow(row) },
                                onAction = { a -> act(row, a) },
                            )
                        }
                    }
                    // The archived view sits at the end of the list.
                    if (!searching && !showArchived && archived.isNotEmpty()) {
                        item(key = "archived") {
                            ArchivedEntry(archived.size) { showArchived = true }
                        }
                    }
                }
            }
        }
        // "Message Domovoi…", pinned at the bottom: a new chat is one tap
        // or keystroke away. Its first message opens the chat and goes out.
        if (newPlace != null && !showArchived && !searching) {
            // The short chips here: the long household note would wrap the
            // picker onto a second line under a list that needs the room.
            if (startable.size > 1) PlacePicker(startable, newPlace, { placeChip(it, true) }) { boxPlace = it }
            NewChatBox(draft, { draft = it }) {
                val text = draft.trim()
                if (text.isNotEmpty()) {
                    draft = ""
                    open = OpenChat(newPlace, null, ++visits, first = text)
                }
            }
        }
        Spacer(Modifier.height(10.dp))
    }
    deleteTarget?.let { row ->
        val owner = places.firstOrNull { it.kind == row.place }
        if (owner != null) {
            ConfirmDialog(
                title = "delete chat",
                body = owner.deleteText(row),
                confirmLabel = "delete",
                destructive = true,
                onConfirm = {
                    owner.delete(row)
                    onPin(pinKey(row, server), false)
                },
                onDismiss = { deleteTarget = null },
            )
        }
    }
    renameTarget?.let { row ->
        RenameDialog(row.title, onDismiss = { renameTarget = null }) { name ->
            places.firstOrNull { it.kind == row.place }?.rename(row, name)
            renameTarget = null
        }
    }
}

/** Messages still on this phone: a line per chat, tapped to open it. */
@Composable
private fun UnsentLines(chats: List<UnsentChat>, hint: String, onOpen: (UnsentChat) -> Unit) {
    Column(Modifier.heightIn(max = 220.dp).verticalScroll(rememberScrollState())) {
        chats.forEach { c ->
            Column(
                Modifier.fillMaxWidth().heightIn(min = 48.dp).clickable(onClickLabel = "open") { onOpen(c) }.padding(vertical = 6.dp),
            ) {
                Text(unsentLine(c), style = MaterialTheme.typography.titleSmall, color = Domovoi.colors.err)
                Text(c.preview, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted,
                    maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        }
        Text(hint, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgFaint)
    }
}

/** The list's "Message Domovoi…" box: type, then send. */
@Composable
private fun NewChatBox(draft: String, onChange: (String) -> Unit, onSend: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().padding(top = 6.dp),
        verticalAlignment = Alignment.Bottom,
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        LocalChatField.current(draft, onChange, COMPOSER_HINT, Modifier.weight(1f))
        IconButton(onClick = onSend, enabled = draft.isNotBlank()) {
            Icon(
                Icons.AutoMirrored.Filled.Send, contentDescription = "send",
                tint = if (draft.isNotBlank()) Domovoi.colors.brand else Domovoi.colors.fgFaint,
            )
        }
    }
}

/** The last row of the list: the archived chats, and how many. */
@Composable
private fun ArchivedEntry(count: Int, onOpen: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 48.dp).clickable(onClickLabel = "open", onClick = onOpen).padding(horizontal = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Icon(Icons.Outlined.Archive, contentDescription = null, tint = Domovoi.colors.fgMuted)
        Text(archivedLabel(count), style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgMuted)
    }
}

/** The line under a chat's chip: an admin's view of another device's chat
 *  names the device first (the dashboard's rail does the same). */
internal fun rowSnippet(row: ChatRow): String? {
    val words = (row.match ?: row.snippet)?.takeIf { it.isNotBlank() }
    return listOfNotNull(row.owner, words).joinToString(" · ").ifEmpty { null }
}

/** The admin's "My chats" / "All chats in the house". */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun ScopeFilter(all: Boolean, onPick: (Boolean) -> Unit) {
    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        listOf(false to CHAT_SCOPE_MINE, true to CHAT_SCOPE_ALL).forEach { (value, label) ->
            FilterChip(
                selected = all == value,
                onClick = { if (all != value) onPick(value) },
                label = { Text(label) },
                colors = FilterChipDefaults.filterChipColors(
                    selectedContainerColor = Domovoi.colors.brandSoft,
                    selectedLabelColor = Domovoi.colors.fg,
                    labelColor = Domovoi.colors.fgMuted,
                ),
            )
        }
    }
}

/** "archived · 3". */
internal fun archivedLabel(count: Int): String = "archived · $count"

/** A chat that swipes away to the archive (or back out of it). The swipe
 *  is a shortcut: the long-press menu does the same. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun SwipeToArchive(row: ChatRow, onArchive: () -> Unit, content: @Composable () -> Unit) {
    val state = rememberSwipeToDismissBoxState(
        confirmValueChange = { value ->
            if (value != SwipeToDismissBoxValue.Settled) onArchive()
            false
        },
    )
    SwipeToDismissBox(
        state = state,
        backgroundContent = {
            Row(
                Modifier.fillMaxSize().padding(horizontal = 16.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = if (state.dismissDirection == SwipeToDismissBoxValue.StartToEnd) Arrangement.Start else Arrangement.End,
            ) {
                Icon(Icons.Outlined.Archive, contentDescription = null, tint = Domovoi.colors.fgMuted)
                Spacer(Modifier.size(6.dp))
                Text(if (row.archived) "move back" else ACTION_ARCHIVE, style = MaterialTheme.typography.labelMedium,
                    color = Domovoi.colors.fgMuted)
            }
        },
        content = { content() },
    )
}

/** Renaming a chat: its title to edit; a blank name can't be saved. */
@Composable
private fun RenameDialog(title: String, onDismiss: () -> Unit, onSave: (String) -> Unit) {
    var name by remember { mutableStateOf(title.removeSuffix("…")) }
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = Domovoi.colors.raised,
        title = { Text("rename chat") },
        text = { LocalChatField.current(name, { name = it.take(200) }, "name", Modifier.fillMaxWidth()) },
        confirmButton = {
            TextButton(onClick = { onSave(name.trim()) }, enabled = name.isNotBlank()) {
                Text("save", color = if (name.isNotBlank()) Domovoi.colors.brand else Domovoi.colors.fgFaint)
            }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("cancel", color = Domovoi.colors.fgMuted) } },
    )
}

/** One chat in the list: its title, where it runs, when, its last words
 *  (or a search's match) where the place keeps them, and its actions
 *  ([rowActions]) on a long press or the "more" button. */
@OptIn(ExperimentalFoundationApi::class)
@Composable
internal fun ChatRowCard(row: ChatRow, chip: String, onOpen: () -> Unit, onAction: (String) -> Unit) {
    var menu by remember { mutableStateOf(false) }
    DomovoiCard(
        Modifier.fillMaxWidth()
            .combinedClickable(
                onClickLabel = "open",
                onLongClickLabel = "chat actions",
                onClick = onOpen,
                // The long press's own haptic tick is combinedClickable's.
                onLongClick = { menu = true },
            )
            .semantics {
                customActions = rowActions(row).map { a -> CustomAccessibilityAction(a) { onAction(a); true } }
            },
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    if (row.pinned) {
                        Icon(Icons.Outlined.PushPin, contentDescription = "pinned", tint = Domovoi.colors.fgMuted,
                            modifier = Modifier.size(14.dp))
                    }
                    // A private home-server chat (1.5.0): a lock, not words.
                    if (row.shared == false) {
                        Icon(Icons.Outlined.Lock, contentDescription = "private", tint = Domovoi.colors.fgMuted,
                            modifier = Modifier.size(13.dp))
                    }
                    Text(
                        row.title,
                        style = MaterialTheme.typography.titleSmall,
                        color = Domovoi.colors.fg,
                        maxLines = 1, overflow = TextOverflow.Ellipsis,
                    )
                    // Looked things up online (part 5, W1): an icon, not an emoji.
                    if (row.usedInternet) {
                        Icon(Icons.Outlined.Public, contentDescription = "used the internet",
                            tint = Domovoi.colors.fgMuted, modifier = Modifier.size(13.dp))
                    }
                }
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    PlaceChip(row.place, chip)
                    if (row.updatedMs > 0) {
                        Text(
                            relTime(Instant.ofEpochMilli(row.updatedMs).toString()),
                            style = MaterialTheme.typography.labelSmall,
                            color = Domovoi.colors.fgMuted,
                        )
                    }
                    if (row.archived) {
                        Text("archived", style = MaterialTheme.typography.labelSmall, color = Domovoi.colors.fgMuted)
                    }
                }
                // A reply that failed leaves the server's snippet blank: no
                // empty line under the chip.
                // Another device's chat, for an admin: that device's name first.
                rowSnippet(row)?.let {
                    Text(
                        it,
                        style = MaterialTheme.typography.bodySmall,
                        color = Domovoi.colors.fgFaint,
                        maxLines = if (row.match != null) 2 else 1, overflow = TextOverflow.Ellipsis,
                    )
                }
            }
            Box {
                IconButton(onClick = { menu = true }) {
                    Icon(Icons.Outlined.MoreVert, contentDescription = "chat actions", tint = Domovoi.colors.fgMuted)
                }
                DropdownMenu(expanded = menu, onDismissRequest = { menu = false }, containerColor = Domovoi.colors.raised) {
                    rowActions(row).forEach { a ->
                        DropdownMenuItem(
                            text = { Text(a, color = if (a == ACTION_DELETE) Domovoi.colors.err else Color.Unspecified) },
                            onClick = { menu = false; onAction(a) },
                        )
                    }
                }
            }
        }
    }
}

/** The quiet divider above the first message the model still sees
 *  ([WINDOW_NOTE]). */
@Composable
internal fun WindowDivider() {
    Row(
        Modifier.fillMaxWidth().padding(vertical = 6.dp).semantics(mergeDescendants = true) {},
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        HorizontalDivider(Modifier.weight(1f), color = Domovoi.colors.border)
        Text(WINDOW_NOTE, style = MaterialTheme.typography.labelSmall, color = Domovoi.colors.fgSubtle,
            textAlign = TextAlign.Center, modifier = Modifier.widthIn(max = 260.dp))
        HorizontalDivider(Modifier.weight(1f), color = Domovoi.colors.border)
    }
}

/** Where the window divider goes: the index of the message with [fromId]
 *  in [ids] (the transcript's ids, null for one not saved yet); null when
 *  there is none, or it is the first message (nothing earlier fell out). */
internal fun windowDividerIndex(ids: List<Long?>, fromId: Long?): Int? {
    fromId ?: return null
    val at = ids.indexOf(fromId)
    return at.takeIf { it > 0 }
}

/** The header's "share this chat" button (the share sheet, as text). */
@Composable
internal fun ShareChatButton(onShare: () -> Unit) {
    IconButton(onClick = onShare) {
        Icon(Icons.Outlined.Share, contentDescription = "share chat", tint = Domovoi.colors.fgMuted)
    }
}

/** "try again", in a reply's long-press menu. */
internal const val ACTION_TRY_AGAIN = "try again"

/** Where a chat runs, as a chip: the phone's in the brand tone, the home
 *  server's neutral. */
@Composable
internal fun PlaceChip(kind: ChatPlaceKind, text: String, modifier: Modifier = Modifier) {
    Pill(text, if (kind == ChatPlaceKind.Phone) Tone.Brand else Tone.Idle, modifier = modifier)
}

/**
 * The conversation's header in every place: back to the list, the chat's
 * title, its place chip, and the place's own [actions]. Nothing at all in a
 * window the keyboard has left too short (ChatScreen.kt ThreadTitleRow says
 * why); system back still leaves the chat.
 */
@Composable
internal fun ChatHeader(
    title: String,
    chip: String,
    place: ChatPlaceKind,
    onBack: (() -> Unit)?,
    modifier: Modifier = Modifier,
    actions: (@Composable () -> Unit)? = null,
) {
    if (keyboardCrowdsTheWindow()) return
    Row(modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        onBack?.let { back ->
            IconButton(onClick = back) {
                Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "back", tint = Domovoi.colors.fg)
            }
        }
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(
                title,
                style = MaterialTheme.typography.titleMedium,
                color = Domovoi.colors.fg,
                maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.semantics { heading() },
            )
            PlaceChip(place, chip)
        }
        actions?.invoke()
    }
    Spacer(Modifier.height(8.dp))
}

/**
 * The place picker on the "Message Domovoi…" box of a chat with nothing
 * said yet: the places that work right now ([choices]), the chosen one
 * marked. With one place it is that place's chip alone, so it still says
 * where the chat runs.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun PlacePicker(
    choices: List<ChatPlaceKind>,
    selected: ChatPlaceKind,
    chip: (ChatPlaceKind) -> String,
    onPick: (ChatPlaceKind) -> Unit,
) {
    FlowRow(
        Modifier.fillMaxWidth().padding(top = 6.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
        verticalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        Text(
            "runs",
            style = MaterialTheme.typography.labelMedium,
            color = Domovoi.colors.fgMuted,
            modifier = Modifier.align(Alignment.CenterVertically),
        )
        if (choices.size <= 1) {
            PlaceChip(selected, chip(selected), Modifier.align(Alignment.CenterVertically))
        } else {
            choices.forEach { k ->
                FilterChip(
                    selected = k == selected,
                    onClick = { if (k != selected) onPick(k) },
                    label = { Text(chip(k)) },
                    colors = FilterChipDefaults.filterChipColors(
                        selectedContainerColor = Domovoi.colors.brandSoft,
                        selectedLabelColor = Domovoi.colors.fg,
                        labelColor = Domovoi.colors.fgMuted,
                    ),
                )
            }
        }
    }
}
