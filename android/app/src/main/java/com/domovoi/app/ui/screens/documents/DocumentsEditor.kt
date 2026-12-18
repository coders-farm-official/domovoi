package com.domovoi.app.ui.screens.documents

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.Description
import androidx.compose.material3.Button
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextField
import androidx.compose.material3.TextFieldDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalToast
import com.domovoi.app.ui.components.ConfirmDialog
import com.domovoi.app.ui.screens.files.FileSource
import com.domovoi.app.ui.screens.files.TextLoad
import com.domovoi.app.ui.components.LoadingState
import com.domovoi.app.ui.components.Pill
import com.domovoi.app.ui.components.Tone
import com.domovoi.app.ui.shell.keyboardCrowdsTheWindow
import com.domovoi.app.ui.theme.Domovoi
import com.domovoi.app.ui.theme.MonoFamily
import kotlinx.coroutines.launch
import com.domovoi.app.net.failureText
import com.domovoi.app.net.houseErrorCode

private sealed class EditorStatus {
    data object Loading : EditorStatus()
    data object Ready : EditorStatus()
    data class Unpreviewable(val reason: String) : EditorStatus()
    /** [received]: the house refused it as a file from a friend house
     *  (409 `received_item`): its raw file is offered instead. */
    data class Error(val message: String, val received: Boolean = false) : EditorStatus()
}

/** The house's refusal code for a file received from a friend house. */
internal const val RECEIVED_ITEM_CODE = "received_item"

/** What an editor says when a file won't load: the house's own sentence
 *  (a received file's "This file came from a friend's house…"), never a
 *  bare status like "409 Conflict". */
internal fun editorLoadText(e: Throwable): String = failureText("Loading", e)

/** Whether the house refused a load because the file came from a friend house. */
internal fun refusedAsReceived(e: Throwable): Boolean = houseErrorCode(e) == RECEIVED_ITEM_CODE

/** One markdown toolbar action: wrap the selection or prefix its lines. */
internal data class MdTool(val label: String, val before: String, val after: String = "", val linePrefix: Boolean = false)

private val MD_TOOLS = listOf(
    MdTool("B", "**", "**"),
    MdTool("I", "*", "*"),
    MdTool("H1", "# ", linePrefix = true),
    MdTool("H2", "## ", linePrefix = true),
    MdTool("•", "- ", linePrefix = true),
    MdTool("1.", "1. ", linePrefix = true),
    MdTool("`", "`", "`"),
    MdTool(">", "> ", linePrefix = true),
)

internal fun applyMdTool(value: androidx.compose.ui.text.input.TextFieldValue, tool: MdTool): androidx.compose.ui.text.input.TextFieldValue {
    val s = value.selection.min
    val e = value.selection.max
    val text = value.text
    return if (tool.linePrefix) {
        val lineStart = text.lastIndexOf('\n', (s - 1).coerceAtLeast(0)).let { if (it < 0) 0 else it + 1 }
        val next = text.substring(0, lineStart) + tool.before + text.substring(lineStart)
        value.copy(text = next, selection = androidx.compose.ui.text.TextRange(e + tool.before.length))
    } else {
        val sel = text.substring(s, e)
        val next = text.substring(0, s) + tool.before + sel + tool.after + text.substring(e)
        value.copy(
            text = next,
            selection = androidx.compose.ui.text.TextRange(s + tool.before.length, s + tool.before.length + sel.length),
        )
    }
}

/**
 * The markdown formatting row — and nothing at all in a window the keyboard
 * has left too short for it.
 *
 * Measured on a landscape phone (1080px tall, IME 686 of it): the shell ends
 * this editor at the top of the keyboard, the editor's own header and this
 * toolbar take 330 of the 394px that leaves, and the body gets 63px — less
 * than the TextField's own 16dp+16dp padding, so NOT ONE LINE of the document
 * renders and the caret is behind the keyboard. The toolbar is chrome; the
 * document is the point. It returns the instant the keyboard closes, and in
 * portrait (578dp left) it never goes.
 *
 * It is its own composable so the `keyboardCrowdsTheWindow()` read — a
 * snapshot state that changes on every frame of the IME animation — sits in a
 * leaf instead of invalidating the whole editor, caret and all.
 */
@Composable
internal fun MarkdownToolbar(onTool: (MdTool) -> Unit) {
    if (keyboardCrowdsTheWindow()) return
    Row(
        Modifier.fillMaxWidth()
            .background(Domovoi.colors.card)
            .padding(horizontal = 8.dp, vertical = 2.dp),
        horizontalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        MD_TOOLS.forEach { tool ->
            androidx.compose.material3.TextButton(onClick = { onTool(tool) }) {
                Text(
                    tool.label,
                    style = MaterialTheme.typography.labelMedium.copy(fontFamily = MonoFamily),
                    color = Domovoi.colors.fgMuted,
                )
            }
        }
    }
    HorizontalDivider(color = Domovoi.colors.borderSoft)
}

/**
 * The editor's own filename/save/close bar — full width in a normal window, a
 * 30dp strip with nothing but save and close in one the keyboard has crowded.
 *
 * Measured on a landscape phone (1080px tall, IME top 394): the shell ends
 * the editor at the top of the keyboard, leaving 320px from the status bar
 * down. This bar in its full form takes 181px of that and the document body
 * gets 139 — one line, and a band too short to fling, which is the owner's
 * original complaint ("I couldn't scroll down to see what I was typing")
 * still true in landscape after [MarkdownToolbar] had already gone.
 *
 * The bar cannot simply vanish the way the toolbar does: SAVE is a control
 * you need WHILE typing, and the close button is the only way back out of a
 * full-screen overlay that covers the shell's own chrome. So it collapses
 * rather than disappearing — the file icon, the path, the markdown pill and
 * the "unsaved" word are what go, since none of them is something you act on
 * mid-word, and the two buttons shrink to text labels on a fixed 30dp row.
 * "unsaved" survives as the save button's own enabled state.
 *
 * Portrait keeps the bar exactly as it was: 578dp of window is left there and
 * `keyboardCrowdsTheWindow()` never fires.
 *
 * A leaf, like [MarkdownToolbar], so the inset read does not invalidate the
 * TextField and its caret once per IME animation frame.
 */
@Composable
private fun EditorHeader(
    relPath: String,
    isMarkdown: Boolean,
    dirty: Boolean,
    saving: Boolean,
    ready: Boolean,
    onSave: () -> Unit,
    onClose: () -> Unit,
) {
    if (keyboardCrowdsTheWindow()) {
        Row(
            Modifier.fillMaxWidth()
                .background(Domovoi.colors.card)
                .height(30.dp)
                .padding(horizontal = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.End,
        ) {
            if (ready) {
                androidx.compose.material3.TextButton(
                    onClick = onSave,
                    enabled = dirty && !saving,
                    contentPadding = PaddingValues(horizontal = 10.dp, vertical = 0.dp),
                ) {
                    Text(
                        if (saving) "saving…" else "save",
                        style = MaterialTheme.typography.labelMedium,
                    )
                }
            }
            androidx.compose.material3.TextButton(
                onClick = onClose,
                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 0.dp),
            ) {
                Text(
                    "close",
                    style = MaterialTheme.typography.labelMedium,
                    color = Domovoi.colors.fgMuted,
                )
            }
        }
        HorizontalDivider(color = Domovoi.colors.border)
        return
    }
    Row(
        Modifier.fillMaxWidth()
            .background(Domovoi.colors.card)
            .padding(horizontal = 14.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Icon(
            Icons.Outlined.Description,
            contentDescription = null,
            tint = Domovoi.colors.fgMuted,
        )
        Text(
            relPath,
            style = MaterialTheme.typography.titleSmall,
            color = Domovoi.colors.fg,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f),
        )
        Pill(if (isMarkdown) "markdown" else "text", Tone.Idle)
        if (dirty) {
            Text(
                "unsaved",
                style = MaterialTheme.typography.labelMedium,
                color = Domovoi.colors.warn,
            )
        }
        if (ready) {
            Button(onClick = onSave, enabled = dirty && !saving) {
                Text(if (saving) "saving…" else "save")
            }
        }
        IconButton(onClick = onClose) {
            Icon(Icons.Outlined.Close, "close", tint = Domovoi.colors.fgMuted)
        }
    }
    HorizontalDivider(color = Domovoi.colors.border)
}

/**
 * Full-screen in-app text editor (web TextEditorOverlay / DocEditor):
 * load through the [FileSource] (the server's GET /text, or the file on the
 * phone) → edit in a monospace field → save writes it back (PUT {text}). Markdown files
 * additionally get a formatting toolbar (the mobile analog of the web
 * markdown editor's). Saves on the button only, so closing with unsaved
 * edits asks first. A 415 means the file isn't previewable as text — offer
 * the raw download instead.
 */
@Composable
internal fun TextEditorOverlay(source: FileSource, libraryId: String, relPath: String, onClose: () -> Unit) {
    val toast = LocalToast.current
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current
    val isMarkdown = relPath.lowercase().endsWith(".md") || relPath.lowercase().endsWith(".markdown")

    var status by remember { mutableStateOf<EditorStatus>(EditorStatus.Loading) }
    var field by remember { mutableStateOf(androidx.compose.ui.text.input.TextFieldValue("")) }
    var dirty by remember { mutableStateOf(false) }
    var saving by remember { mutableStateOf(false) }
    var confirmDiscard by remember { mutableStateOf(false) }

    LaunchedEffect(libraryId, relPath) {
        status = EditorStatus.Loading
        runCatching { source.readText(libraryId, relPath) }
            .onSuccess { loaded ->
                status = when (loaded) {
                    is TextLoad.Unpreviewable -> EditorStatus.Unpreviewable(loaded.reason)
                    is TextLoad.Ready -> {
                        field = androidx.compose.ui.text.input.TextFieldValue(loaded.text)
                        EditorStatus.Ready
                    }
                }
            }
            .onFailure { status = EditorStatus.Error(editorLoadText(it), refusedAsReceived(it)) }
    }

    fun save() {
        if (saving || !dirty) return
        saving = true
        scope.launch {
            runCatching { source.writeText(libraryId, relPath, field.text) }
                .onSuccess {
                    dirty = false
                    toast("saved")
                }
                .onFailure { toast(failureText("save", it)) }
            saving = false
        }
    }

    fun requestClose() {
        if (dirty) confirmDiscard = true else onClose()
    }

    BackHandler { requestClose() }

    Box(Modifier.fillMaxSize().background(Domovoi.colors.canvas)) {
        Column(Modifier.fillMaxSize()) {
            EditorHeader(
                relPath = relPath,
                isMarkdown = isMarkdown,
                dirty = dirty,
                saving = saving,
                ready = status == EditorStatus.Ready,
                onSave = { save() },
                onClose = { requestClose() },
            )

            if (isMarkdown && status == EditorStatus.Ready) {
                MarkdownToolbar { tool ->
                    field = applyMdTool(field, tool)
                    dirty = true
                }
            }

            when (val st = status) {
                EditorStatus.Loading -> LoadingState()
                is EditorStatus.Error -> Column(
                    Modifier.padding(20.dp),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    Text(
                        st.message,
                        style = MaterialTheme.typography.bodyMedium,
                        color = if (st.received) Domovoi.colors.fgMuted else Domovoi.colors.err,
                    )
                    if (st.received) {
                        OutlinedButton(onClick = { source.openRaw(ctx, libraryId, relPath, toast) }) {
                            Text(source.rawLabel)
                        }
                    }
                }
                is EditorStatus.Unpreviewable -> Column(
                    Modifier.padding(24.dp),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    Text(
                        "Can't preview $relPath as text" + if (st.reason == "too_large") {
                            " — it's too large."
                        } else {
                            " — it looks binary."
                        },
                        style = MaterialTheme.typography.bodyMedium,
                        color = Domovoi.colors.fgMuted,
                    )
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedButton(onClick = { source.openRaw(ctx, libraryId, relPath, toast) }) {
                            Text(source.rawLabel)
                        }
                    }
                }
                EditorStatus.Ready -> TextField(
                    value = field,
                    onValueChange = {
                        if (it.text != field.text) dirty = true
                        field = it
                    },
                    modifier = Modifier.fillMaxSize(),
                    textStyle = MaterialTheme.typography.bodyMedium.copy(fontFamily = MonoFamily),
                    colors = TextFieldDefaults.colors(
                        focusedContainerColor = Domovoi.colors.canvas,
                        unfocusedContainerColor = Domovoi.colors.canvas,
                        focusedIndicatorColor = Color.Transparent,
                        unfocusedIndicatorColor = Color.Transparent,
                        cursorColor = Domovoi.colors.brand,
                        focusedTextColor = Domovoi.colors.fg,
                        unfocusedTextColor = Domovoi.colors.fg,
                    ),
                )
            }
        }
    }

    if (confirmDiscard) {
        ConfirmDialog(
            title = "unsaved changes",
            body = "You have unsaved changes. Discard them and close?",
            confirmLabel = "discard",
            destructive = true,
            onConfirm = onClose,
            onDismiss = { confirmDiscard = false },
        )
    }
}
