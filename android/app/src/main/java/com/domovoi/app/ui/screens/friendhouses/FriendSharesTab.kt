package com.domovoi.app.ui.screens.friendhouses

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.friendhouses.FhCardActions
import com.domovoi.app.friendhouses.FhShare
import com.domovoi.app.friendhouses.FhShareDetail
import com.domovoi.app.friendhouses.FhShareWords
import com.domovoi.app.friendhouses.FhShares
import com.domovoi.app.friendhouses.fhNewIds
import com.domovoi.app.friendhouses.fhShareSplit
import com.domovoi.app.net.failureText
import com.domovoi.app.ui.components.ConfirmDialog
import com.domovoi.app.ui.components.EmptyState
import com.domovoi.app.ui.components.LoadingState
import com.domovoi.app.ui.components.Pill
import com.domovoi.app.ui.components.Tone
import com.domovoi.app.ui.components.fmtBytes
import com.domovoi.app.ui.screens.files.isDocumentName
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

// ---------------------------------------------------------------------------
// Friend houses → Shares (1.6.0, P2 and P3): photos and files in and out,
// the web's FhSharesCard at phone width. Offers waiting for an answer
// first (Accept / Decline / Later), then the rest with their state,
// progress and Cancel. Every control is there only where the server's flag
// says so ([FhCardActions]); every sentence is the server's, as written.
// Names, notes, album and file names are another house's words: FhPlain.
// ---------------------------------------------------------------------------

/** The list as the screen holds it: the newest page (read again with the
 *  inbox) and any older pages asked for. */
data class FhSharesView(val first: FhShares, val older: List<FhShare> = emptyList(), val cursor: String? = first.nextCursor) {
    val all: List<FhShare> get() = (first.shares + older).distinctBy { it.id }
}

@Composable
internal fun SharesTab(read: FhRead<FhShares>?, onChanged: () -> Unit) {
    val app = LocalApp.current
    val scope = rememberCoroutineScope()
    var older by remember { mutableStateOf<List<FhShare>>(emptyList()) }
    var cursor by remember { mutableStateOf<String?>(null) }
    var moreProblem by remember { mutableStateOf<String?>(null) }
    when (read) {
        null -> LoadingState()
        is FhRead.Problem -> Problem(read.text)
        is FhRead.Ok -> {
            val view = FhSharesView(read.value, older, if (older.isEmpty()) read.value.nextCursor else cursor)
            val all = view.all
            MarksSharesSeen(all)
            val (waiting, rest) = fhShareSplit(all)
            LazyColumn(Modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                item(key = "explain") { Note(FhShareWords.TAB_EXPLAIN, Modifier.padding(bottom = 8.dp)) }
                if (all.isEmpty()) item(key = "none") { EmptyState(FhShareWords.NONE) }
                if (waiting.isNotEmpty()) item(key = "waiting") { SectionLabel(FhShareWords.WAITING) }
                items(waiting, key = { "w-${it.id}" }) { s -> ShareCard(s, onChanged) }
                if (rest.isNotEmpty()) item(key = "rest") { SectionLabel(FhShareWords.IN_AND_OUT) }
                items(rest, key = { "r-${it.id}" }) { s -> ShareCard(s, onChanged) }
                val next = view.cursor
                if (next != null) {
                    item(key = "more") {
                        TextButton(onClick = {
                            scope.launch {
                                when (val r = fhRead("load older shares") { app.friendHouses.shares.list(next) }) {
                                    is FhRead.Ok -> { older = older + r.value.shares; cursor = r.value.nextCursor; moreProblem = null }
                                    is FhRead.Problem -> moreProblem = r.text
                                }
                            }
                        }) { Text(FhShareWords.MORE) }
                        moreProblem?.let { Problem(it) }
                    }
                }
            }
        }
    }
}

/** Seeing an arrival takes it off the badge and the alerts (the web's
 *  useFhShareSeen): once per set of new ones on screen. */
@Composable
internal fun MarksSharesSeen(all: List<FhShare>) {
    val app = LocalApp.current
    val fresh = fhNewIds(all)
    LaunchedEffect(fresh.joinToString(",")) {
        if (fresh.isEmpty()) return@LaunchedEffect
        try {
            app.friendHouses.shares.seen(fresh)
            app.friendHouses.sharesSeen(fresh)
            app.friendHouses.refresh()
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            // The next read tries again.
        }
    }
}

/** One share: who and what, the server's sentence, progress, the note,
 *  the data-cap line, and the controls its flags allow. */
@Composable
internal fun ShareCard(s: FhShare, onChanged: () -> Unit) {
    val app = LocalApp.current
    val scope = rememberCoroutineScope()
    val actions = FhCardActions.of(s)
    var albumName by remember(s.id) { mutableStateOf(s.defaultAlbumName.orEmpty()) }
    var allow by remember(s.id) { mutableStateOf(false) }
    var busy by remember(s.id) { mutableStateOf(false) }
    var said by remember(s.id) { mutableStateOf<String?>(null) }
    var confirm by remember(s.id) { mutableStateOf<String?>(null) }

    fun act(what: String, block: suspend () -> Unit, after: String? = null, changed: Boolean = true) {
        busy = true
        said = null
        scope.launch {
            try {
                block()
                said = after
                if (changed) onChanged()
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                // The server's sentence (a child, a shared screen, a full
                // disk, a share that isn't waiting any more), never a code.
                said = failureText(what, e)
            } finally {
                busy = false
            }
        }
    }

    Column(Modifier.fillMaxWidth().padding(vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            FhPlain(FhShareWords.header(s), fontWeight = FontWeight.SemiBold, maxLines = 3, modifier = Modifier.weight(1f))
            if (s.new) Pill("new", Tone.Brand)
        }
        if (s.text.isNotBlank()) FhPlain(s.text)
        FhShareWords.fraction(s)?.let { f ->
            LinearProgressIndicator(progress = { f }, modifier = Modifier.fillMaxWidth().padding(vertical = 2.dp))
        }
        FhShareWords.progress(s) { fmtBytes(it) }?.let { Note(it) }
        if (s.purpose == "files" && actions.answer) FilesOfferDetail(s)
        if (s.purpose == "files" && s.direction == "in" && s.state == "done") FilesArrivedWhere(s)
        s.note?.takeIf { it.isNotBlank() }?.let { Note("“$it”") }
        s.dataCapLine?.takeIf { it.isNotBlank() }?.let { Note(it) }
        if (actions.answer) {
            if (actions.albumName) {
                OutlinedTextField(
                    value = albumName,
                    onValueChange = { albumName = it.take(80) },
                    enabled = !busy,
                    label = { Text(FhShareWords.ALBUM_NAME) },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            val question = s.senderQuestion?.takeIf { it.isNotBlank() }
            if (actions.allowSenderBox && question != null) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Checkbox(checked = allow, onCheckedChange = { allow = it }, enabled = !busy)
                    FhPlain(question, modifier = Modifier.weight(1f))
                }
            }
            if (actions.adminMustAllow) Note(listOfNotNull(question, FhShareWords.ADMIN_ANSWERS).joinToString(" "))
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                Button(
                    onClick = { act("Accepting", { app.friendHouses.shares.accept(s, albumName, allow) }) },
                    enabled = !busy && actions.canAccept(allow),
                    colors = ButtonDefaults.buttonColors(containerColor = Domovoi.colors.brand, contentColor = Domovoi.colors.brandFg),
                ) { Text(FhShareWords.ACCEPT) }
                TextButton(onClick = { confirm = "decline" }, enabled = !busy) { Text(FhShareWords.DECLINE) }
                TextButton(
                    onClick = { act("Later", { app.friendHouses.shares.later(s.id) }, after = FhShareWords.LATER_SAID, changed = false) },
                    enabled = !busy,
                ) { Text(FhShareWords.LATER) }
            }
        }
        if (actions.approve || actions.cancel) {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                if (actions.approve) {
                    TextButton(onClick = { act("Approving", { app.friendHouses.shares.approve(s.id) }) }, enabled = !busy) {
                        Text(FhShareWords.APPROVE)
                    }
                }
                if (actions.cancel) {
                    TextButton(onClick = { confirm = "cancel" }, enabled = !busy) { Text(FhShareWords.CANCEL) }
                }
            }
        }
        said?.let { Note(it) }
        HorizontalDivider(color = Domovoi.colors.borderSoft, modifier = Modifier.padding(top = 4.dp))
    }
    when (confirm) {
        "decline" -> ConfirmDialog(
            title = FhShareWords.DECLINE_TITLE,
            body = FhShareWords.DECLINE_BODY,
            confirmLabel = FhShareWords.DECLINE,
            destructive = true,
            onConfirm = { confirm = null; act("Declining", { app.friendHouses.shares.decline(s.id) }) },
            onDismiss = { confirm = null },
        )
        "cancel" -> ConfirmDialog(
            title = FhShareWords.CANCEL_TITLE,
            body = FhShareWords.CANCEL_BODY,
            confirmLabel = FhShareWords.CANCEL,
            destructive = true,
            dismissLabel = FhShareWords.KEEP,
            onConfirm = { confirm = null; act("Cancelling", { app.friendHouses.shares.cancel(s.id) }) },
            onDismiss = { confirm = null },
        )
    }
}

/** A files offer's details (the web's FhShareFilesDetail): each item with
 *  its plain kind and size, its flag in bold on a line of its own, where it
 *  lands (and, for what isn't a document, where Files lists it), the free
 *  space after, and who is responsible. File names are the sender's:
 *  FhPlain. */
@Composable
private fun FilesOfferDetail(s: FhShare) {
    val d = rememberShareDetail(s.id) ?: return
    Column(verticalArrangement = Arrangement.spacedBy(2.dp), modifier = Modifier.padding(vertical = 4.dp)) {
        d.items.forEach { item ->
            FhPlain(FhShareWords.fileLine(item) { fmtBytes(it) }, style = MaterialTheme.typography.bodySmall, maxLines = 2)
            item.flagText?.takeIf { f -> f.isNotBlank() }?.let { f ->
                FhPlain(f, style = MaterialTheme.typography.bodySmall, fontWeight = FontWeight.Bold)
            }
        }
        d.savedTo?.let { Note(it) }
        FhShareWords.otherLine(s.friendName, d.items.map { it.name }, ::isDocumentName)?.let { Note(it) }
        d.freeAfter?.let { Note(it) }
        d.checks?.let { Note(it) }
    }
}

/** Files that arrived: the server says "Arrived in Documents → From
 *  <friend>."; what isn't a document is listed in Other (Testing W-2). */
@Composable
private fun FilesArrivedWhere(s: FhShare) {
    val d = rememberShareDetail(s.id) ?: return
    FhShareWords.otherLine(s.friendName, d.items.map { it.name }, ::isDocumentName)?.let { Note(it) }
}

@Composable
private fun rememberShareDetail(id: String): FhShareDetail? {
    val app = LocalApp.current
    var detail by remember(id) { mutableStateOf<FhShareDetail?>(null) }
    LaunchedEffect(id) {
        detail = (fhRead("load the files") { app.friendHouses.shares.one(id) } as? FhRead.Ok)?.value
    }
    return detail
}
