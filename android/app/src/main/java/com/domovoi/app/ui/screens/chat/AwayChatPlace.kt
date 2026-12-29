package com.domovoi.app.ui.screens.chat

import android.graphics.BitmapFactory
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.ime
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.platform.LocalDensity
import com.domovoi.app.ui.stage.ChatStatusInput
import com.domovoi.app.ui.stage.HouseStage
import com.domovoi.app.ui.stage.StageAction
import com.domovoi.app.ui.stage.StageSize
import com.domovoi.app.ui.stage.StageView
import com.domovoi.app.ui.stage.awayWaitingCount
import com.domovoi.app.ui.stage.chatStatus
import com.domovoi.app.ui.stage.rememberChatStageView
import com.domovoi.app.ui.stage.rememberStageSheet
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.outlined.AttachFile
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.Image
import androidx.compose.material.icons.outlined.Stop
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.domovoi.app.AppContainer
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.away.AwayCarrier
import com.domovoi.app.away.AwayChatList
import com.domovoi.app.away.AwayHistoryReads
import com.domovoi.app.away.AwayListPerson
import com.domovoi.app.away.AwayDropped
import com.domovoi.app.away.AwayLink
import com.domovoi.app.away.KeptMessage
import com.domovoi.app.away.AwayPicture
import com.domovoi.app.away.AwayRefused
import com.domovoi.app.away.AwaySession
import com.domovoi.app.away.AwayText
import com.domovoi.app.away.SendUpdate
import com.domovoi.app.data.ServerCredentials
import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.ui.components.Pill
import com.domovoi.app.ui.components.Tone
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull

/*
 * Chat from away (1.5.0, away/): the home server's chats over the house's
 * away onion, while the phone is off the home network. The same list and
 * the same conversation view as at home, with a small "away" marker in the
 * header and one plain line when something is in the way. The requests
 * are the wire's five (AWAY-CHAT-WIRE §4): the list, a chat's history, a
 * send with its streamed reply, picking a reply up again, and stopping one.
 * Away there is no rename, archive, delete, search, voice or documents, and
 * pictures in a chat's history show as a placeholder unless this phone
 * still holds them (they aren't downloadable away in v1).
 *
 * Tor runs only while this is on screen (AwaySession: acquired on start,
 * let go on stop or when Chat closes, stopped shortly after).
 */

/** The header's marker. */
const val AWAY_MARKER = "away"

/** What a picture the phone doesn't hold says in its place. */
const val AWAY_PICTURE_PLACEHOLDER = "picture"

/** The list's line while away chat works: nothing to say. Otherwise what is in the way. */
internal fun awayListLine(link: AwayLink, note: String?): String? = when (link) {
    is AwayLink.Failed -> link.line
    is AwayLink.Connecting -> link.line
    else -> note
}

/** Seconds until [readyAt] (the house's `seconds_left`, AwaySession.readyAt),
 *  counting down on screen each second and never below 0; null when the
 *  house didn't say. */
@Composable
internal fun awaySecondsLeft(readyAt: Long?): Long? {
    var now by remember { mutableStateOf(System.currentTimeMillis()) }
    LaunchedEffect(readyAt) {
        now = System.currentTimeMillis()
        while (readyAt != null && now < readyAt) {
            val part = (readyAt - now) % 1000
            kotlinx.coroutines.delay(if (part == 0L) 1000 else part)
            now = System.currentTimeMillis()
        }
    }
    return AwayText.secondsLeft(readyAt, now)
}

/** A thread row from `chat.list` as a row of Chat's list: away there is no
 *  rename, archive or delete (the request set has none). */
internal fun awayRow(t: ThreadRow): ChatRow = t.toChatRow().copy(canWrite = false, canDelete = false)

/** How many pictures a message from `chat.history` had (`images: [{"kind": "picture"}]`). */
internal fun awayPictures(message: JsonObject): Int = (message["images"] as? JsonArray)?.size ?: 0

/** Whether a `chat.history` answer says the house takes `chat.lookup`
 *  (1.6.0, `lookup_cards: true`); absent on an older house. */
internal fun awayTakesLookups(history: JsonObject): Boolean =
    (history["lookup_cards"] as? JsonPrimitive)?.booleanOrNull == true

/** A message row from the house, as the home chat reads one (pictures apart). */
internal fun awayMessageRow(o: JsonObject): MessageRow =
    DomovoiJson.decodeFromJsonElement(MessageRow.serializer(), JsonObject(o - "images"))

/** Holds the away session while this is composed and the app is on screen. */
@Composable
internal fun HoldAwaySession(session: AwaySession) {
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    DisposableEffect(lifecycle, session) {
        var held = false
        val obs = LifecycleEventObserver { _, e ->
            when (e) {
                Lifecycle.Event.ON_START -> if (!held) { session.acquire(); held = true }
                Lifecycle.Event.ON_STOP -> if (held) { session.release(); held = false }
                else -> Unit
            }
        }
        lifecycle.addObserver(obs)
        onDispose {
            lifecycle.removeObserver(obs)
            if (held) session.release()
        }
    }
}

@Composable
internal fun rememberAwayChatPlace(): ChatPlace {
    val app = LocalApp.current
    val session = app.away
    HoldAwaySession(session)
    val hooks = remember { AwayRecheckHooks() }
    var reads by remember { mutableIntStateOf(0) }
    var threads by remember { mutableStateOf<List<ThreadRow>>(emptyList()) }
    var loaded by remember { mutableStateOf(false) }
    val awayTick by app.prefs.awayChanged.collectAsState()
    val server by app.prefs.serverUrl.collectAsState()
    val enrolled = remember(server, awayTick) { app.prefs.holdsAway(server) }
    // A stale failure / off line is re-checked when the screen resumes, and
    // pending work is caught up when the network comes back (AwayRecheck.kt).
    val linkNow by session.link.collectAsState()
    val notesNow by app.prefs.awayNotes.collectAsState()
    // Ready before a first message is typed in the list's box.
    LaunchedEffect(enrolled) { if (enrolled) app.awayKept.submit { prepareWriteAhead() } }
    AwayRecheckEffect(session, hooks, enabled = enrolled) {
        linkNow is AwayLink.Failed || notesNow[com.domovoi.app.data.ServerCredentials.normalize(server)] != null
    }
    // The saved copy: shown at once, and for as long as the house hasn't
    // answered (no connection, or a slow one). The live list replaces it.
    var savedAt by remember { mutableStateOf<Long?>(null) }
    var live by remember { mutableStateOf(false) }
    val houseKey = ServerCredentials.normalize(server)
    // Wipes of the copy when it was shown: a later one (away chat turned off by the house, another
    // person's list) takes it off the screen.
    var savedWipes by remember { mutableIntStateOf(0) }
    val copyTick by app.awayChats.wipeTicks.collectAsState()
    LaunchedEffect(copyTick) {
        val next = awayListOnWipe(AwayListShown(threads, savedAt, loaded), live, savedWipes, app.awayChats.wipes(houseKey))
        if (next.savedAt != savedAt || next.loaded != loaded) {
            threads = next.threads
            savedAt = next.savedAt
            loaded = next.loaded
        }
    }
    // A shared screen never shows the saved copy (the iPhone's sharedScreenNow() rule). This place is
    // not reachable there (AppShell's awayChat and listedPlaces both need !shared); this keeps it so.
    val shared = com.domovoi.app.net.LocalSharedScreen.current
    LaunchedEffect(enrolled, houseKey, shared) {
        if (!enrolled || shared) {
            // Not the copy's rows left standing as if live.
            val next = awayListWhenCopyNotAllowed(AwayListShown(threads, savedAt, loaded), live)
            threads = next.threads
            savedAt = next.savedAt
            loaded = next.loaded
            return@LaunchedEffect
        }
        val wipesBefore = app.awayChats.wipes(houseKey)
        val saved = withContext(Dispatchers.IO) { runCatching { awaySavedList(app.awayChats.read(houseKey)) }.getOrNull() }
        if (saved != null && awayMayShowSavedList(shared, live, app.prefs.holdsAway(houseKey), wipesBefore, app.awayChats.wipes(houseKey))) {
            savedWipes = wipesBefore
            threads = saved.threads
            savedAt = saved.savedAt
            loaded = true
        }
    }
    // Back online after a failed read: read the list again.
    LaunchedEffect(linkNow) { if (linkNow is AwayLink.Connected && savedAt != null) reads++ }
    LaunchedEffect(reads, enrolled) {
        // Not set up (any more): nothing to ask; the list says why.
        if (!enrolled) {
            threads = emptyList()
            loaded = true
            savedAt = null
            live = false
            return@LaunchedEffect
        }
        try {
            val wipesSeen = app.awayChats.wipes(houseKey)
            val open = session.client.listPages(archived = false)
            val archived = session.client.listPages(archived = true)
            val all = open.threads + archived.threads
            val read = AwayChatList(all, AwayListPerson.merge(open.person, archived.person))
            threads = all.mapNotNull { runCatching { DomovoiJson.decodeFromJsonElement(ThreadRow.serializer(), it) }.getOrNull() }
            loaded = true
            live = true
            savedAt = null
            // Replaces the copy (never after a wipe, never without an enrolment).
            withContext(Dispatchers.IO) { runCatching { app.awayChats.saveListRead(houseKey, read, wipesSeen) } }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            // Not read: the line under the list says why (the session's
            // link), and Chat doesn't open a new chat as if there were none.
            // The saved copy, if there is one, stays on show.
        }
    }
    return AwayChatPlace(app, session, threads, loaded, hooks, savedAt?.let(::awaySavedLine)) { reads++ }
}

private class AwayChatPlace(
    private val app: AppContainer,
    private val session: AwaySession,
    private val threads: List<ThreadRow>,
    override val loaded: Boolean,
    private val hooks: AwayRecheckHooks,
    override val savedLine: String?,
    private val reread: () -> Unit,
) : ChatPlace {
    override val kind = ChatPlaceKind.Server
    override val chats: List<ChatRow> = threads.map(::awayRow)
    override val ready: Boolean? = true
    override fun refresh() = reread()
    override fun deleteText(row: ChatRow): String = ""
    override fun delete(row: ChatRow) {}

    override suspend fun shareText(row: ChatRow): String? = runCatching {
        val id = row.id.toLong()
        val h = session.client.history(id)
        val messages = (h["messages"] as? JsonArray).orEmpty().mapNotNull { (it as? JsonObject)?.let(::awayMessageRow) }
        serverChatText(row.title, messages)
    }.getOrNull()

    @Composable
    override fun Conversation(row: ChatRow?, frame: ChatFrame) {
        val thread = row?.let { r -> threads.firstOrNull { it.id.toString() == r.id } ?: r.id.toLongOrNull()?.let { ThreadRow(id = it, title = r.title) } }
        AwayConversation(session, thread, frame, hooks, onCreated = reread, fromCopy = savedLine != null)
    }
}

/**
 * The conversation for messages written away and still unsent, opened while
 * the phone is at home (the list there is the home chat's): the same away
 * conversation, over the away link, so "Send now" goes with the message's
 * own client id. Nothing is listed or sent by opening it.
 */
@Composable
internal fun rememberAwayUnsentPlace(): ChatPlace {
    val app = LocalApp.current
    return remember(app) {
        object : ChatPlace {
            override val kind = ChatPlaceKind.Server
            override val chats: List<ChatRow> = emptyList()
            override val ready: Boolean? = true
            override fun refresh() {}
            override fun deleteText(row: ChatRow): String = ""
            override fun delete(row: ChatRow) {}

            @Composable
            override fun Conversation(row: ChatRow?, frame: ChatFrame) {
                HoldAwaySession(app.away)
                val thread = row?.let { r -> r.id.toLongOrNull()?.let { ThreadRow(id = it, title = r.title) } }
                AwayConversation(app.away, thread, frame, remember { AwayRecheckHooks() }, onCreated = {})
            }
        }
    }
}

/** A line of an away conversation: the home chat's message, and its pictures
 *  ([held]: the one this phone sent, still in memory). A message this phone
 *  sent keeps what a retry needs: its [clientId] (a resend after a drop
 *  passes the same one, so nothing posts twice: §8 item 3), its [text] and
 *  [picture]. */
internal class AwayEntry(
    val m: LiveMessage,
    val pictures: Int = 0,
    val held: ByteArray? = null,
    val clientId: String? = null,
    val text: String = "",
    val picture: ByteArray? = null,
    /** A line of the saved copy (read-only; replaced when the house answers). */
    val saved: Boolean = false,
) {
    /** Not sent: why (core-0098), shown under it with "Not sent. Tap to retry". */
    var failed by mutableStateOf<String?>(null)

    /** Whether a retry could work (a message too long never will). */
    var retryable by mutableStateOf(true)

    /** A line under this message (a reply cut off by a drop). */
    var note by mutableStateOf<String?>(null)

    /** Going to the house and not stored there yet: "Sending…" (the outbox
     *  keeps trying while the house can't be reached). */
    var sending by mutableStateOf(false)

    /** A try got as far as writing the request (or may have): the house may
     *  have the message, so it is never said to be "not sent" or taken back. */
    @Volatile var mayHaveSent = false

    /** How many times the outbox tried this message (every one with [clientId]). */
    var attempts = 0

    /** When a try first started writing it (null: none has). */
    @Volatile var writtenAt: Long? = null

    /** Brought back for a chat not made yet: it stays that until sent. */
    var forNewChat = false

    /** The house's pinned identity it was written for (this phone's own). */
    var identity: String? = null

    /** Bumped by every send and take-back: a save still in flight for an
     *  earlier one queues nothing. */
    var turn = 0
}

/** What a refused send says under its message, by the house's code
 *  (core-0094; the code is logged by the away client, never the words). */
internal fun awaySendRefusalLine(code: String, detail: String): String = AwayText.forErr(code, detail)

/** Whether a send refused with [code] could go through if tried again as it is. */
internal fun awayRetryable(code: String): Boolean = code !in setOf("too_long", "too_large", "picture_too_large", "unsupported_picture", "forbidden", "ai_off")

/** Whether the newest message is a reply with text in it. An empty one is a
 *  reply still waited for. */
internal fun awayAnswered(newest: LiveMessage?): Boolean =
    newest != null && newest.role != "user" && newest.content.isNotEmpty()

@Composable
private fun AwayConversation(
    session: AwaySession, thread: ThreadRow?, frame: ChatFrame, hooks: AwayRecheckHooks, onCreated: () -> Unit,
    /** Opened from the list's saved copy: its title and header are the copy's too. */
    fromCopy: Boolean = false,
) {
    val app = LocalApp.current
    val toast = LocalToast.current
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val listState = rememberLazyListState()
    val link by session.link.collectAsState()
    var chatId by remember { mutableStateOf(thread?.id) }
    var title by remember { mutableStateOf(thread?.title ?: NEW_CHAT) }
    var writable by remember { mutableStateOf(thread?.can_write != false) }
    // The house this conversation is for, read once: a switch later must not
    // move what is parked into the other house's chat.
    val house = remember { session.activeHouse() }
    // Read before anything is restored: a wipe from here on keeps nothing of this screen.
    val wipesAtOpen = remember { app.awayKept.wipes(house) }
    val shelfWipesAtOpen = remember { awayUnsentShelf.wipes(house) }
    val identityAtOpen = remember { app.awayKept.identityOf(house) }
    LaunchedEffect(Unit) { app.awayKept.submit { prepareWriteAhead() } }
    // Messages left unsent when this chat was closed before come back as "Not sent"
    // (what the phone keeps is read below, off the main thread).
    val entries = remember {
        mutableStateListOf<AwayEntry>().also { awayRestoreShelved(awayUnsentShelf, house, thread?.id, it, identityAtOpen) }
    }
    var askDelete by remember { mutableStateOf<AwayEntry?>(null) }
    // The saved copy of this chat is what shows (no live read yet): when it
    // was read. Replaced by the house's answer.
    var savedAt by remember { mutableStateOf<Long?>(null) }
    var liveHistory by remember { mutableStateOf(false) }
    val sharedScreen = com.domovoi.app.net.LocalSharedScreen.current
    val openedFromCopy = remember { fromCopy }
    // The screen turned shared while the copy's lines show: they go (a shared screen never shows the copy).
    LaunchedEffect(sharedScreen) {
        if (awayDropSavedChatOnShared(savedAt != null || entries.any { it.saved }, sharedScreen, liveHistory)) {
            entries.removeAll { it.saved }
            savedAt = null
        }
    }
    val copyWipesAtOpen = remember { app.awayChats.wipes(house) }
    // A wipe of the copy while it is what shows: the saved lines go and the chat closes (as stale() does).
    val copyTick by app.awayChats.wipeTicks.collectAsState()
    LaunchedEffect(copyTick) {
        if (awayDropSavedOnWipe(savedAt != null || openedFromCopy, liveHistory, copyWipesAtOpen, app.awayChats.wipes(house))) {
            entries.removeAll { it.saved }
            savedAt = null
            frame.onBack()
        }
    }
    // Deleted on this screen: a read still on its way must not bring them back.
    val deletedHere = remember { mutableSetOf<String>() }
    // The last send waiting for its save: the next is queued after it.
    val lastQueued = remember { arrayOfNulls<kotlinx.coroutines.Job>(1) }

    /** Wiped, or the house's pinned identity replaced, since this opened. */
    fun stale(): Boolean = app.awayKept.wipes(house) != wipesAtOpen ||
        (identityAtOpen != null && app.awayKept.identityOf(house) != identityAtOpen)

    // Then what this screen shows goes with it: back to the list, built anew.
    val wipeTick by app.awayKept.wipeTicks.collectAsState()
    val pinsNow by app.prefs.identityPins.collectAsState()
    LaunchedEffect(wipeTick, pinsNow) { if (stale()) frame.onBack() }
    var more by remember { mutableStateOf(false) }
    var draft by remember { mutableStateOf("") }
    var picture by remember { mutableStateOf<ByteArray?>(null) }
    var preparing by remember { mutableStateOf(false) }
    var sending by remember { mutableStateOf(false) }
    var line by remember { mutableStateOf<String?>(null) }
    // A chat whose reply was lost mid-way, or whose history couldn't be read:
    // the re-check asks the house for it (never sends the message again).
    var catchUpChat by remember { mutableStateOf<Long?>(null) }
    var catchUpHistory by remember { mutableStateOf(false) }
    // The house takes answers to web-lookup cards away (1.6.0: chat.history's
    // `lookup_cards: true`); an older house leaves it out, and its cards say
    // they work at home.
    var lookupCards by remember { mutableStateOf(false) }
    // AI is off on the house: the list's or history's ai_off (core-0107),
    // an ai_off refusal, or a reply marked as the first with AI off.
    val aiOff by session.aiOff.collectAsState()
    val aiOffNotice by session.aiOffNotice.collectAsState()
    // When the house expects its away link up: brings the slow line forward.
    val readyAt by session.readyAt.collectAsState()
    val goodbye by session.houseSaidGoodbye.collectAsState()
    // The house asked for a pause (ERR rate's retry_after): sending waits.
    var waitUntil by remember { mutableStateOf(0L) }
    var now by remember { mutableStateOf(System.currentTimeMillis()) }
    LaunchedEffect(waitUntil) {
        while (System.currentTimeMillis() < waitUntil) {
            now = System.currentTimeMillis()
            kotlinx.coroutines.delay(500)
        }
        now = System.currentTimeMillis()
    }
    val waiting = now < waitUntil

    /** [marked]: a reply marked as the first with AI off says AI is off;
     *  only when the answer itself didn't say (an older house), since an
     *  old marker in the history isn't the house's state now. */
    fun entryOf(o: JsonObject, marked: Boolean = true): AwayEntry {
        val r = awayMessageRow(o)
        val m = LiveMessage(
            r.role, r.content, emptyList(), r.model, r.error,
            id = r.id.takeIf { it > 0 }, createdAt = r.created_at, stats = r.stats, errorCode = r.stats?.error_code,
            device = if (r.device_id != null && r.device_id == app.prefs.deviceId) "this phone" else r.device_name ?: r.device_id,
            source = r.source, speakerPersonId = r.speaker_person_id, speakerName = r.speaker_name,
            speakerConfident = r.speaker_confident, documents = r.documents.orEmpty(), doc = r.doc,
        )
        if (marked && r.stats?.ai_off_notice == true) session.noteAiOff(true)
        return AwayEntry(m, awayPictures(o), r.id.takeIf { it > 0 }?.let { session.heldPicture(it) })
    }

    /** The house has it: the kept copy goes (tried again on the next read if it can't). */
    fun forgetKept(id: String) {
        app.awayKept.submit { remove(id) }
    }

    /** The person deleted it: said if that couldn't be saved. Heard even if the chat closes. */
    fun deleteKept(id: String) {
        deletedHere.add(id)
        app.awayKept.markDeleted(id)
        val removing = app.awayKept.submit { remove(id) }
        app.scope.launch { if (!removing.await()) toast(AWAY_DELETE_NOT_SAVED) }
    }

    /** This chat is gone on the house: [unsent] waits for a new chat instead. */
    fun moveToNewChat(unsent: List<AwayEntry>) {
        unsent.forEach {
            it.sending = false
            if (it.failed == null) it.failed = ""
        }
        val ids = unsent.mapNotNull { it.clientId }
        app.awayKept.submit { move(ids, null) }
        awayUnsentShelf.park(house, null, unsent, shelfWipesAtOpen)
        entries.removeAll(unsent)
        toast(AWAY_CHAT_MOVED)
    }

    // Whose chat the pages read on this screen say it is (`person_id`; they must agree).
    val historyReads = remember(thread?.id) { AwayHistoryReads() }

    suspend fun loadHistory(id: Long, before: Long? = null): Boolean = try {
        val h = session.client.history(id, before)
        val said = historyReads.onPage(before, h)
        // An older page naming another person (or none, after one did) wipes the copy and is not
        // shown; what is on screen follows the wipe through wipeTicks. A check that fails
        // to answer counts as no (fail closed).
        if (before != null && !withContext(Dispatchers.IO) { runCatching { app.awayChats.checkHistoryPerson(house, said) }.getOrDefault(false) }) return false
        (h["thread"] as? JsonObject)?.let { t ->
            runCatching { DomovoiJson.decodeFromJsonElement(ThreadRow.serializer(), t) }.getOrNull()?.let {
                title = it.title ?: title
                writable = it.can_write != false
            }
        }
        lookupCards = awayTakesLookups(h)
        val told = com.domovoi.app.away.AwayAiOff.of(h) != null
        val page = (h["messages"] as? JsonArray).orEmpty().mapNotNull { (it as? JsonObject)?.let { o -> entryOf(o, marked = !told) } }
        more = (h["more"] as? JsonPrimitive)?.booleanOrNull == true
        if (before == null) {
            // Messages this phone couldn't send stay, after what the house has.
            val unsent = entries.filter { it.failed != null || it.sending }
            entries.clear()
            entries.addAll(page)
            entries.addAll(unsent)
            liveHistory = true
            savedAt = null
            // The newest of it is the saved copy now (never after a wipe).
            val raw = (h["messages"] as? JsonArray).orEmpty().mapNotNull { it as? JsonObject }
            app.scope.launch(Dispatchers.IO) { runCatching { app.awayChats.saveHistoryRead(house, id, raw, said, copyWipesAtOpen) } }
        } else {
            entries.addAll(0, page)
        }
        line = null
        true
    } catch (e: AwayRefused) {
        if (e.code == "not_found") {
            val unsent = awayUnsentOf(entries)
            if (unsent.isEmpty()) toast(CHAT_GONE_LINE) else moveToNewChat(unsent)
            frame.onBack()
        } else {
            line = e.line
        }
        false
    } catch (e: AwayDropped) {
        line = AwayText.forBye(e.byeCode)
        false
    }

    val replies = AwayReplyFollower(entries, { loadHistory(it) }, session::noteAiOff, { line = it }, noteAnswered = { house -> session.noteHouseAnswered(house) })

    suspend fun follow(updates: kotlinx.coroutines.flow.Flow<SendUpdate>, reply: () -> LiveMessage?, via: AwayCarrier, onStored: (SendUpdate.Stored) -> Unit = {}): SendUpdate? =
        replies.follow(updates, reply, via, onStored)

    /** Pick up this phone's reply still being written in this chat. */
    suspend fun resume(id: Long): SendUpdate? {
        // A new request, maybe on a new connection: its own carrier.
        val via = AwayCarrier()
        return replies.resume(id, session.client.stream(id, via), via)
    }

    // A saved chat shows its saved messages at once, read-only, until the
    // house's own answer replaces them. The shared-screen check reads the
    // screen as it is when the saved read returns, not when the read began.
    val sharedNow by rememberUpdatedState(sharedScreen)
    LaunchedEffect(thread?.id) {
        val id = thread?.id ?: return@LaunchedEffect
        val saved = withContext(Dispatchers.IO) {
            runCatching { awaySavedEntries(app.awayChats.read(house), id, app.prefs.deviceId) }.getOrNull()
        } ?: return@LaunchedEffect
        if (!awayMaySeedSaved(liveHistory, stale(), app.prefs.holdsAway(house), copyWipesAtOpen, app.awayChats.wipes(house), sharedNow)) return@LaunchedEffect
        entries.addAll(0, saved.second)
        savedAt = saved.first
    }
    // A chat opened from the list: its newest page, then any reply still running.
    LaunchedEffect(thread?.id) {
        val id = thread?.id ?: return@LaunchedEffect
        if (loadHistory(id)) {
            catchUpHistory = false
            val r = resume(id)
            catchUpChat = if (r is SendUpdate.Dropped && r.byeCode == null) id else null
        } else {
            catchUpChat = id
            catchUpHistory = true
        }
    }
    // The newest item stays where the person looks: on open and on return
    // (the list may still be at an old position), when entries are added, and
    // when the keyboard shrinks the list.
    var loadingEarlier by remember { mutableStateOf(false) }
    var shownCount by remember { mutableIntStateOf(0) }
    LaunchedEffect(entries.size, more) {
        val plan = awayScrollPlan(shownCount, entries.size, more, keepPlace = loadingEarlier)
        loadingEarlier = false
        shownCount = entries.size
        when (plan) {
            is AwayScroll.Jump -> listState.scrollToItem(plan.index)
            is AwayScroll.Animate -> listState.animateScrollToItem(plan.index)
            null -> Unit
        }
    }
    val screenLifecycle = LocalLifecycleOwner.current.lifecycle
    DisposableEffect(screenLifecycle) {
        val obs = LifecycleEventObserver { _, e ->
            if (e == Lifecycle.Event.ON_RESUME && entries.isNotEmpty()) {
                scope.launch { listState.scrollToItem(awayLastItemIndex(entries.size, more)) }
            }
        }
        screenLifecycle.addObserver(obs)
        onDispose { screenLifecycle.removeObserver(obs) }
    }
    LaunchedEffect(listState) {
        var before = 0 to false
        androidx.compose.runtime.snapshotFlow {
            val info = listState.layoutInfo
            val height = info.viewportEndOffset - info.viewportStartOffset
            val shown = info.visibleItemsInfo.lastOrNull()?.index == info.totalItemsCount - 1
            height to shown
        }.collect { now ->
            if (awayKeepNewestInView(before.first, now.first, before.second) && entries.isNotEmpty()) {
                listState.scrollToItem(awayLastItemIndex(entries.size, more))
            }
            before = now.first to (listState.layoutInfo.visibleItemsInfo.lastOrNull()?.index == listState.layoutInfo.totalItemsCount - 1)
        }
    }

    // The house's retry_after hold (read by the outbox before each try).
    val holdUntil = remember { java.util.concurrent.atomic.AtomicLong(0L) }

    /**
     * One try of [entry]'s send, for the outbox. Returns [AwayAttempt.Unreachable]
     * when the house couldn't be reached (the message may not have got there:
     * the next try passes the same client_id, so it can't post twice), and
     * [AwayAttempt.Refused] for a definite answer, said under the message.
     */
    suspend fun attemptSend(entry: AwayEntry): AwayAttempt {
        val text = entry.text
        val pic = entry.picture
        val user = entry.m
        val reply = LiveMessage("assistant", "", pending = true).also { it.sentAtMs = System.currentTimeMillis() }
        val replyEntry = AwayEntry(reply)
        // Right after its own message, so a later message queued behind it
        // never has its reply in between.
        val at = entries.indexOf(entry).takeIf { it >= 0 } ?: return AwayAttempt.Refused
        entries.add(at + 1, replyEntry)
        entry.attempts++
        var outcome = AwayAttempt.Reached
        // Names the house whose connection carries this try (set when it is handed out).
        val via = AwayCarrier()
        try {
            var stored = false
            var last = follow(session.client.send(chatId, text, pic, entry.clientId!!, onWriting = {
                entry.mayHaveSent = true
                if (entry.writtenAt == null) entry.writtenAt = System.currentTimeMillis()
                // Before the request goes, without the Keystore; the rest follows.
                val id = entry.clientId
                app.awayKept.noteWriting(id)
                app.awayKept.submit { markWritten(id) }
            }, via = via), { reply }, via) { s ->
                stored = true
                // The house has it: the kept copy goes.
                forgetKept(entry.clientId)
                entry.note = null
                entry.sending = false
                sending = true
                if (chatId == null && s.chatId != null) {
                    chatId = s.chatId
                    // Older ones written for "a new chat" are not for this one.
                    if (awayParkForNewChat(awayUnsentShelf, house, entries, shelfWipesAtOpen)) toast(AWAY_OTHERS_KEPT_FOR_NEW)
                    // What else waits in this new chat now belongs to it.
                    val ids = entries.mapNotNull { it.clientId }
                    app.awayKept.submit { move(ids, s.chatId) }
                    onCreated()
                }
                s.messageId?.let { id ->
                    user.id = id
                    pic?.let { session.holdPicture(id, it) }
                }
            }
            // Dropped mid-reply: the house goes on; reconnect once and pick it up.
            // (Only once the house had stored the message: one that never got
            // there is tried again, and "Not sent" after the window.)
            if (last is SendUpdate.Dropped && stored && chatId != null && last.byeCode == null) {
                last = runCatching { resume(chatId!!) }.getOrNull() ?: last
                if (last !is SendUpdate.Dropped) last = null
            }
            // A reply still lost after the one try to pick it up: the re-check asks again.
            catchUpChat = if (stored && last is SendUpdate.Dropped && last.byeCode == null) chatId else null
            catchUpHistory = false
            if (last is SendUpdate.Done || last is SendUpdate.Failed) forgetKept(entry.clientId)
            when (val l = last) {
                is SendUpdate.Refused -> {
                    entries.remove(replyEntry)
                    entry.sending = false
                    outcome = AwayAttempt.Refused
                    when (l.code) {
                        "not_found" -> {
                            // Saved for a new chat instead of being lost with this one.
                            entry.failed = ""
                            moveToNewChat(awayUnsentOf(entries))
                            frame.onBack()
                        }
                        // AI off: the house's sentence is the reply, and the
                        // message stays as said (nothing is stored there).
                        "ai_off" -> {
                            // The house answered: nothing is waiting.
                            forgetKept(entry.clientId)
                            session.noteAiOff(true)
                            reply.pending = false
                            reply.content = l.detail.ifBlank { AwayText.AI_OFF }
                            entries.add((entries.indexOf(entry) + 1).coerceAtLeast(0), replyEntry)
                        }
                        else -> {
                            entry.failed = awaySendRefusalLine(l.code, l.detail)
                            entry.retryable = awayRetryable(l.code)
                            if (!entry.retryable) {
                                val id = entry.clientId
                                app.awayKept.submit { setRetryable(id, false) }
                            }
                            // A message too long can't go as it is: back in the box to shorten.
                            if (l.code == "too_long" && draft.isEmpty()) draft = text
                            l.retryAfter?.takeIf { it > 0 }?.let {
                                waitUntil = System.currentTimeMillis() + it * 1000
                                holdUntil.set(waitUntil)
                            }
                        }
                    }
                }
                is SendUpdate.Dropped -> {
                    reply.pending = false
                    if (!stored) {
                        entries.remove(replyEntry)
                        if (l.byeCode == null) {
                            // Can't reach the house (yet): stays "Sending…".
                            outcome = AwayAttempt.Unreachable
                        } else {
                            // The house said no (away chat off, not set up): at once.
                            entry.sending = false
                            entry.failed = AwayText.forBye(l.byeCode)
                            entry.retryable = l.byeCode != "revoked"
                            outcome = AwayAttempt.Refused
                        }
                    } else {
                        if (reply.content.isEmpty()) entries.remove(replyEntry)
                        (if (reply.content.isEmpty()) entry else replyEntry).note = AwayText.forBye(l.byeCode)
                    }
                }
                is SendUpdate.Done -> chatId?.let { if (awayDoneNeedsHistory(l, reply) || entry.attempts > 1) replies.reload(it, reply) }
                // An error whose row didn't fit (too_large): history has it.
                is SendUpdate.Failed -> chatId?.let { if (l.tooLarge || l.detail.isBlank()) loadHistory(it) }
                else -> Unit
            }
        } catch (c: kotlinx.coroutines.CancellationException) {
            // Taken back ("Don't send") or the chat closed: no empty reply left.
            entries.remove(replyEntry)
            throw c
        } finally {
            reply.pending = false
            sending = false
        }
        return outcome
    }

    // The outbox: one message at a time, in order; one that can't reach the
    // house stays "Sending…" and is tried again for the retry window.
    val attemptNow = rememberUpdatedState<suspend (AwayEntry) -> AwayAttempt> { attemptSend(it) }
    val outbox = remember {
        AwayOutbox<AwayEntry>(
            scope,
            attempt = awayGuardedAttempt(
                house, { session.activeHouse() },
                park = { e ->
                    // The active house is not this conversation's: nothing goes;
                    // the message waits, "Not sent", for its own house's chat.
                    awayPark(e)
                    awayUnsentShelf.park(house, chatId, listOf(e), shelfWipesAtOpen)
                    entries.remove(e)
                },
            // Nothing goes from a screen a wipe has passed over.
            ) { if (stale()) AwayAttempt.Refused else attemptNow.value(it) },
            holdUntilMs = { holdUntil.get() },
            gaveUp = { e ->
                e.sending = false
                e.failed = AwayText.forBye(null)
                e.retryable = true
            },
        )
    }
    val reconnecting by outbox.waiting.collectAsState()
    // Closing the chat parks what is still unsent (under this house and chat) before the outbox stops.
    DisposableEffect(outbox) {
        onDispose {
            // Not after a wipe (forgotten, unpaired, turned off, "not me"):
            // what this screen still shows goes with it.
            if (!stale()) {
                val unsent = awayUnsentOf(entries)
                unsent.forEach(::awayPark)
                val (unmade, here) = unsent.partition { it.forNewChat }
                awayUnsentShelf.park(house, null, unmade, shelfWipesAtOpen)
                awayUnsentShelf.park(house, chatId, here, shelfWipesAtOpen)
            }
            outbox.close()
        }
    }
    // Nothing waits any more (sent, given up, deleted): the next unreachable
    // try asks for a status check at home again.
    LaunchedEffect(reconnecting) { if (reconnecting == 0) session.endUnreachableStretch() }
    // Away chat turned off, or this phone no longer set up: waiting messages stop.
    val awayTick by app.prefs.awayChanged.collectAsState()
    val serverNow by app.prefs.serverUrl.collectAsState()
    val enrolledNow = remember(serverNow, awayTick) { app.prefs.holdsAway(serverNow) }
    LaunchedEffect(enrolledNow) {
        if (!enrolledNow) {
            // The saved copy went with the enrolment: it is not shown any more.
            entries.removeAll { it.saved }
            savedAt = null
            outbox.close()
            val kept = app.awayKept.submit { forHouse(house).map { it.clientId }.toSet() }.await()
            entries.filter { it.sending }.forEach {
                it.sending = false
                it.failed = AwayText.NOT_SET_UP
                // Still kept (being set up again): it can be sent after.
                it.retryable = it.clientId in kept
            }
        }
    }

    // The foreground re-check's view of this conversation (AwayRecheck.kt).
    DisposableEffect(hooks, outbox) {
        hooks.pendingSend = { outbox.waiting.value > 0 }
        hooks.lostReply = { catchUpChat != null && !sending }
        hooks.line = { line != null }
        hooks.retrySend = { outbox.retryNow() }
        hooks.askReply = {
            val id = catchUpChat
            if (id != null) scope.launch {
                val needHistory = catchUpHistory
                var ok = false
                try {
                    if (!needHistory || loadHistory(id)) {
                        catchUpHistory = false
                        val r = resume(id)
                        ok = !(r is SendUpdate.Dropped && r.byeCode == null)
                    }
                } catch (c: CancellationException) {
                    throw c
                } catch (e: Exception) {
                    // Still lost: the next trigger (spaced) asks again.
                }
                catchUpChat = if (ok) null else id
            }
        }
        onDispose {
            hooks.pendingSend = { false }
            hooks.lostReply = { false }
            hooks.line = { false }
            hooks.retrySend = {}
            hooks.askReply = {}
        }
    }

    /** Take back a message still waiting to go: its tries stop, nothing is sent. */
    fun dontSend(e: AwayEntry) {
        outbox.cancel(e)
        e.sending = false
        e.turn++
        awayRemovePlaceholderAfter(entries, e) { it.m.role != "user" && it.m.content.isEmpty() && it.m.error == null }
        when (awayTakeBack(e.mayHaveSent)) {
            AwayTakeBack.Remove -> {
                entries.remove(e)
                e.clientId?.let { deleteKept(it) }
            }
            AwayTakeBack.KeepMayHaveBeenSent -> {
                e.failed = ""
                e.retryable = true
            }
        }
    }

    /**
     * Send [text] (and [pic]); [again]: a message that wasn't sent, tried
     * again in its place with its own client_id. It goes through the outbox:
     * "Sending…" while the house can't be reached, "Not sent. Tap to retry"
     * (and why) under it only after the retry window or a refusal, never at
     * the top, and the message box is left as it is (core-0098; the iPhone
     * does the same).
     */
    fun send(text: String, pic: ByteArray?, again: AwayEntry? = null) {
        if (waiting || (text.isBlank() && pic == null)) return
        // Wiped since this opened: it can't be saved, so it isn't sent, and that is said.
        if (stale()) {
            toast(AWAY_NOT_SAVED_NOT_SENT)
            return
        }
        line = null
        val entry = again ?: AwayEntry(
            LiveMessage("user", text, device = "this phone"), if (pic != null) 1 else 0, pic,
            clientId = com.domovoi.app.away.AwayWire.newClientId(), text = text, picture = pic,
        ).also { entries.add(it) }
        entry.failed = null
        entry.retryable = true
        entry.sending = true
        entry.forNewChat = false
        entry.identity = identityAtOpen
        val turn = ++entry.turn
        // Sealed on the phone before the first try, so a killed app keeps it.
        // It is never sent from there without a tap. Never after a wipe (the
        // store refuses it): a screen left up must not put a copy back. The
        // save runs on the store's queue even if this screen closes.
        val saving = if (app.prefs.holdsAway(house) && app.awayKept.wipes(house) == wipesAtOpen) {
            val message = awayKeptFor(house, entry, chatId, title, System.currentTimeMillis())
            val jpeg = entry.picture
            // A new message's words are on disk before this tap returns: a
            // kill before the queued save keeps them (AwayKeptStore.writeAhead).
            if (again == null) app.awayKept.writeAhead(message, jpeg != null, wipesAtOpen)
            app.awayKept.submit {
                val saved = keep(message, jpeg, wipesAtOpen)
                when {
                    !saved -> AWAY_NOT_KEPT
                    jpeg != null && pictureDropped(message.clientId) -> AWAY_PICTURE_NOT_SAVED
                    else -> null
                }
            }
        } else {
            null
        }
        // A retry goes back to the end, where its reply will be.
        if (again != null && entries.lastOrNull() !== again) {
            entries.remove(again)
            entries.add(again)
        }
        frame.onSent()
        // Queued once the save is done, in the order of the taps.
        val before = lastQueued[0]
        lastQueued[0] = scope.launch {
            before?.join()
            val note = saving?.await()
            // Taken back meanwhile.
            if (entry.turn != turn || !entry.sending) return@launch
            if (stale()) {
                entries.remove(entry)
                toast(AWAY_NOT_SAVED_NOT_SENT)
                return@launch
            }
            // Not saved anew (no keys just now): what was said under it stays.
            if (saving != null) entry.note = note
            outbox.enqueue(entry)
        }
    }

    /**
     * Answer the web-lookup card on [e] (1.6.0, `chat.lookup`): the card
     * shows the answer at once and the reply streams in under it, as a
     * send's does. A refusal puts the card back as it was with a line under
     * it; `already_answered` reads the chat again first, so the card shows
     * the answer it already has.
     */
    fun decideLookup(e: AwayEntry, decision: String) {
        val id = chatId ?: return
        val messageId = e.m.id ?: return
        val before = e.m.stats ?: return
        if (sending || waiting || before.lookup_card == null) return
        sending = true
        line = null
        e.note = null
        e.m.stats = before.copy(lookup_card = before.lookup_card.copy(state = AwayText.lookupState(decision)))
        val reply = LiveMessage("assistant", "", pending = true).also { it.sentAtMs = System.currentTimeMillis() }
        val replyEntry = AwayEntry(reply).also { entries.add(it) }
        frame.onSent()
        val via = AwayCarrier()
        scope.launch {
            var stored = false
            var last = follow(session.client.lookup(id, messageId, decision, via), { reply }, via) { stored = true }
            // Dropped after the house took the answer: pick the reply up.
            if (last is SendUpdate.Dropped && stored && last.byeCode == null) {
                last = runCatching { resume(id) }.getOrNull() ?: last
                if (last !is SendUpdate.Dropped) last = null
            }
            when (val l = last) {
                is SendUpdate.Refused -> {
                    entries.remove(replyEntry)
                    e.m.stats = before
                    if (l.code == "ai_off") session.noteAiOff(true)
                    l.retryAfter?.takeIf { it > 0 }?.let { waitUntil = System.currentTimeMillis() + it * 1000 }
                    val why = AwayText.forLookupErr(l.code, l.detail)
                    if (l.code == "already_answered" && loadHistory(id)) {
                        entries.firstOrNull { it.m.id == messageId }?.note = why
                    } else {
                        e.note = why
                    }
                }
                is SendUpdate.Dropped -> {
                    reply.pending = false
                    if (!stored) {
                        entries.remove(replyEntry)
                        e.m.stats = before
                        e.note = AwayText.forBye(l.byeCode)
                    } else {
                        if (reply.content.isEmpty()) entries.remove(replyEntry)
                        (if (reply.content.isEmpty()) e else replyEntry).note = AwayText.forBye(l.byeCode)
                    }
                }
                // Read back, as the home chat does: the card's own state and the stored reply.
                is SendUpdate.Done, is SendUpdate.Failed -> loadHistory(id)
                else -> Unit
            }
            reply.pending = false
            sending = false
        }
    }

    fun deleteUnsent(e: AwayEntry) {
        outbox.cancel(e)
        e.turn++
        entries.remove(e)
        e.clientId?.let { deleteKept(it) }
    }

    // What the phone keeps for this chat, and the message from the list's
    // "Message Domovoi…" box. That one is sent (and saved) at once, so leaving
    // before the read is done loses nothing; the older ones go above it.
    LaunchedEffect(Unit) {
        val reading = app.awayKept.submit { awayReadKept(this, house, thread?.id) }
        val had = entries.size
        frame.firstMessage?.let { send(it, null) }
        val first = entries.getOrNull(had)
        val records = reading.await().filter { it.first.clientId !in deletedHere }
        if (!stale() && (thread != null || chatId == null)) awayRestoreKept(entries, thread?.id, records, above = first)
    }

    val picker = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        uri ?: return@rememberLauncherForActivityResult
        preparing = true
        scope.launch {
            val made = withContext(Dispatchers.IO) {
                runCatching {
                    val size = context.contentResolver.openAssetFileDescriptor(uri, "r")?.use { it.length }?.takeIf { it >= 0 }
                    if (pickedTooBig(size)) null
                    else context.contentResolver.openInputStream(uri)?.use { it.readBytes() }?.let(AwayPicture::prepare)
                }.getOrNull()
            }
            preparing = false
            if (made == null) toast(AwayText.PICTURE) else picture = made
        }
    }

    Column(Modifier.fillMaxSize().padding(horizontal = 16.dp)) {
        val failedLast = entries.lastOrNull()?.let { it.failed != null || it.note != null } == true
        val notes by app.prefs.awayNotes.collectAsState()
        val status = chatStatus(
            ChatStatusInput(
                link = link,
                note = notes[com.domovoi.app.data.ServerCredentials.normalize(house)],
                waiting = awayWaitingCount(reconnecting, entries.any { it.sending }),
                goodbye = goodbye,
                answered = awayAnswered(entries.lastOrNull()?.m),
                line = line,
                failedUnderMessage = failedLast,
            ),
        )
        val stageState = app.awayStage
        DisposableEffect(stageState) {
            stageState.conversations++
            onDispose { stageState.conversations-- }
        }
        val stage = rememberChatStageView(stageState, status, "${session.activeHouse()}#${session.runs}", readyAt)
        val keyboardUp = WindowInsets.ime.getBottom(LocalDensity.current) > 0
        // Nothing said yet and room to show it: the whole stage; else a strip.
        val fullStage = entries.isEmpty() && !keyboardUp
        ChatHeader(title, frame.chip, ChatPlaceKind.Server, frame.onBack, actions = {
            Pill(AWAY_MARKER, Tone.Brand)
        })
        com.domovoi.app.away.awayAiOffNotice(aiOff, aiOffNotice)?.let { AiOffNotice(it) }
        status.line?.let {
            Text(
                it,
                style = MaterialTheme.typography.bodySmall,
                color = Domovoi.colors.fgMuted,
                modifier = Modifier.padding(bottom = 6.dp).semantics { liveRegion = LiveRegionMode.Polite },
            )
        }
        savedAt?.let {
            Text(
                awaySavedLine(it),
                style = MaterialTheme.typography.bodySmall,
                color = Domovoi.colors.fgMuted,
                modifier = Modifier.padding(bottom = 6.dp).semantics { liveRegion = LiveRegionMode.Polite },
            )
        }
        // "Don't send" on the stage only when there is one waiting message to mean.
        val onlyWaiting = entries.singleOrNull { it.sending }
        var dismissed by remember(stage?.stage) { mutableStateOf(false) }
        val openSheet = rememberStageSheet(stage)
        @Composable
        fun stagePanel(view: StageView, size: StageSize) {
            val shownSize = if (dismissed) StageSize.Strip else size
            HouseStage(
                view,
                shownSize,
                actions = view.actions.filter { a ->
                    when (a) {
                        StageAction.DontSend -> onlyWaiting != null
                        // Folds the stage away; a strip has nothing to fold.
                        StageAction.Ok -> shownSize != StageSize.Strip
                        else -> true
                    }
                },
                enabled = { it != StageAction.TryNow || !stageState.trying },
                trying = stageState.trying,
                openSheet = openSheet,
            ) { a ->
                when (a) {
                    // A read only: never sends anything by itself.
                    StageAction.TryNow -> stageState.tryNow(scope, { session.lightCheck() }) {
                        line = null
                        hooks.askReply()
                    }
                    StageAction.DontSend -> onlyWaiting?.let(::dontSend)
                    StageAction.Ok -> dismissed = true
                    else -> Unit
                }
            }
        }
        if (stage != null && !fullStage) stagePanel(stage, StageSize.Strip)
        Box(Modifier.weight(1f).fillMaxWidth()) {
            LazyColumn(state = listState, modifier = Modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                if (more) item {
                    TextButton(onClick = {
                        val id = chatId ?: return@TextButton
                        val first = entries.firstOrNull()?.m?.id ?: return@TextButton
                        scope.launch {
                            // Earlier messages go in above: the place stays (the
                            // scroll effect clears this when the entries change).
                            val had = entries.size
                            loadingEarlier = true
                            loadHistory(id, first)
                            if (entries.size == had) loadingEarlier = false
                        }
                    }) { Text("earlier messages") }
                }
                itemsIndexed(entries) { i, e ->
                    Column(Modifier.fillMaxWidth(), horizontalAlignment = if (e.m.role == "user") Alignment.End else Alignment.Start) {
                        if (e.pictures > 0) AwayPictures(e.pictures, e.held)
                        val card = e.m.stats?.lookup_card
                        if (card != null && e.m.role != "user") {
                            // A house that takes chat.lookup (1.6.0) answers it
                            // away; an older one only at home (core-0099).
                            com.domovoi.app.ui.screens.assistant.LookupCardView(
                                card,
                                enabled = !sending && !waiting && !e.saved,
                                unanswerable = AwayText.lookupUnanswerable(lookupCards, writable),
                            ) { d -> decideLookup(e, d) }
                        } else if (e.m.content.isNotEmpty() || e.m.pending || e.m.error != null || e.pictures == 0) {
                            MessageBubble(e.m, chatId ?: 0L)
                        }
                        if (e.sending) {
                            Row(Modifier.padding(top = 3.dp, end = 2.dp), verticalAlignment = Alignment.CenterVertically) {
                                Text(
                                    AwayText.SENDING,
                                    style = MaterialTheme.typography.bodySmall,
                                    color = Domovoi.colors.fgMuted,
                                    modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                                )
                                TextButton(onClick = { dontSend(e) }) { Text(AwayText.DONT_SEND) }
                            }
                        }
                        e.failed?.let { why ->
                            NotSentMarker(why, e.retryable && writable, awayNotSentHeadline(e)) { send(e.text, e.picture, again = e) }
                            if (e.m.role == "user" && e.clientId != null) {
                                Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                                    if (e.retryable && writable) {
                                        TextButton(enabled = !waiting, onClick = { send(e.text, e.picture, again = e) }) { Text(AWAY_SEND_NOW) }
                                    }
                                    TextButton(onClick = { askDelete = e }) { Text(AWAY_DELETE_UNSENT, color = Domovoi.colors.fgMuted) }
                                }
                            }
                        }
                        e.note?.let {
                            Text(it, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted, modifier = Modifier.padding(top = 3.dp))
                        }
                        if (writable && showsYesNo(e.m.role, e.m.stats, e.m.pending, newest = i == entries.lastIndex)) {
                            YesNoButtons(enabled = !sending && !waiting) { answer -> send(answer, null) }
                        }
                    }
                }
            }
            if (stage != null && fullStage) {
                BoxWithConstraints(Modifier.fillMaxSize()) {
                    val small = maxHeight < 380.dp
                    Column(
                        Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).heightIn(min = maxHeight),
                        verticalArrangement = Arrangement.Center,
                    ) {
                        stagePanel(stage, if (small) StageSize.Strip else StageSize.Full)
                    }
                }
            }
        }
        val sendable = if (writable) awaySendable(entries, inChat = chatId != null) else emptyList()
        if (sendable.size > 1) {
            TextButton(enabled = !waiting, onClick = { sendable.forEach { send(it.text, it.picture, again = it) } }) {
                Text(awaySendAllLabel(sendable.size))
            }
        }
        askDelete?.let { e ->
            com.domovoi.app.ui.components.ConfirmDialog(
                title = "delete message",
                body = "This message hasn't reached your house. Deleting it can't be undone.",
                confirmLabel = "delete",
                destructive = true,
                onConfirm = {
                    askDelete = null
                    deleteUnsent(e)
                },
                onDismiss = { askDelete = null },
            )
        }
        if (thread == null && entries.isEmpty() && !sending) frame.picker?.invoke()
        picture?.let { p ->
            Row(Modifier.fillMaxWidth().padding(top = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                AwayPictures(1, p)
                Text(
                    "picture · ${p.size / 1024} KB",
                    style = MaterialTheme.typography.bodySmall,
                    color = Domovoi.colors.fgMuted,
                    modifier = Modifier.padding(start = 8.dp).weight(1f),
                )
                IconButton(onClick = { picture = null }) {
                    Icon(Icons.Outlined.Close, contentDescription = "remove the picture", tint = Domovoi.colors.fgMuted)
                }
            }
        }
        if (writable) Row(
            Modifier.fillMaxWidth().padding(top = 6.dp),
            verticalAlignment = Alignment.Bottom,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            // A picture needs the house's AI: no attach while it is off.
            if (!aiOff) {
                IconButton(onClick = { picker.launch("image/*") }, enabled = !sending && !preparing && picture == null) {
                    Icon(Icons.Outlined.AttachFile, contentDescription = "attach a picture", tint = Domovoi.colors.fgMuted)
                }
            }
            OutlinedTextField(
                value = draft, onValueChange = { draft = it },
                placeholder = { Text(COMPOSER_HINT) },
                modifier = Modifier.weight(1f),
                maxLines = 4,
            )
            if (sending && chatId != null) {
                IconButton(onClick = {
                    val id = chatId ?: return@IconButton
                    scope.launch { runCatching { session.client.cancel(id) } }
                }) {
                    Icon(Icons.Outlined.Stop, contentDescription = "stop the reply", tint = Domovoi.colors.brand)
                }
            } else {
                val canSend = (draft.isNotBlank() || picture != null) && !sending && !preparing && !waiting
                IconButton(onClick = {
                    val text = draft.trim()
                    val pic = picture
                    draft = ""
                    picture = null
                    send(text, pic)
                }, enabled = canSend) {
                    Icon(
                        Icons.AutoMirrored.Filled.Send, contentDescription = "send",
                        tint = if (canSend) Domovoi.colors.brand else Domovoi.colors.fgFaint,
                    )
                }
            }
        }
        ChatPaneGutterSpace()
    }
}

/** A message's pictures: the one this phone holds, or a placeholder for each. */
@Composable
private fun AwayPictures(count: Int, held: ByteArray?) {
    Row(horizontalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.padding(bottom = 4.dp)) {
        val bmp = remember(held) { held?.let { runCatching { BitmapFactory.decodeByteArray(it, 0, it.size) }.getOrNull() } }
        if (bmp != null) {
            Image(
                bmp.asImageBitmap(), contentDescription = "a picture sent from this phone",
                contentScale = ContentScale.Crop,
                modifier = Modifier.size(84.dp).clip(RoundedCornerShape(8.dp)).border(1.dp, Domovoi.colors.border, RoundedCornerShape(8.dp)),
            )
        } else {
            repeat(count.coerceAtMost(MAX_CHAT_IMAGES)) {
                Box(
                    Modifier.size(84.dp).clip(RoundedCornerShape(8.dp)).background(Domovoi.colors.sunken)
                        .border(1.dp, Domovoi.colors.border, RoundedCornerShape(8.dp))
                        .semantics { contentDescription = "a picture, shown when you're home" },
                    contentAlignment = Alignment.Center,
                ) {
                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        Icon(Icons.Outlined.Image, contentDescription = null, tint = Domovoi.colors.fgMuted)
                        Text(AWAY_PICTURE_PLACEHOLDER, style = MaterialTheme.typography.labelSmall, color = Domovoi.colors.fgMuted)
                    }
                }
            }
        }
    }
}

@Composable
private fun ChatPaneGutterSpace() {
    androidx.compose.foundation.layout.Spacer(Modifier.size(8.dp))
}
