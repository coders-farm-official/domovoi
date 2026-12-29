package com.domovoi.app.ui.screens.chat

import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.OpenInNew
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.HideImage
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.ui.screens.settings.dashboardSettingsUrl
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.serialization.Serializable

/*
 * Pictures in chat, and the plain answers for a reply that failed. Worded
 * like the server (web/backend/api/chat.py: vision_missing_text and the
 * error codes) and the dashboard (web/static/chat_details.js), so the three
 * read alike. The logic is pure and unit-tested on the JVM.
 */

/** `GET /api/chat/models`. `vision_installed`: false when a picture would
 *  be refused, null when the server couldn't ask Ollama (or predates it). */
@Serializable
internal data class ChatModelsInfo(
    val installed: List<String> = emptyList(),
    val default_model: String? = null,
    val vision_model: String? = null,
    val vision_installed: Boolean? = null,
    /** Whether a video can be attached (1.4.0, ChatVideo.kt); null from an older server: no. */
    val video: ServerVideoInfo? = null,
)

/** What the paperclip takes: the server's upload allowlist, plus the phone
 *  photos this app turns into a JPEG first (ChatPhotoPlan.kt), and the
 *  documents it reads (DocExtract.ACCEPTS), up to 4 of each a message
 *  (MAX_CHAT_IMAGES, MAX_CHAT_DOCUMENTS). */
internal const val CHAT_ACCEPTS =
    "Chat takes text, pictures and documents, up to 4 of each a message. Pictures: PNG, JPEG, GIF, WebP " +
        "or BMP, and phone photos in HEIC or AVIF, which this phone turns into a JPEG first. Documents: " +
        com.domovoi.app.assistant.docs.DocExtract.ACCEPTS + "."

/** Pictures can't be read, as the dashboard words it for anyone who isn't an
 *  admin (web/static/chat_details.js PICTURES_OFF_TEXT). No model is named:
 *  only a signed-in admin is told which one (they install it); which model
 *  answered is in a reply's details. */
internal const val PICTURES_OFF_TEXT =
    "Pictures can't be read here yet. An admin can turn this on in Settings → Chat & AI → Models."
internal const val PICTURE_MEMORY_TEXT =
    "This picture couldn't be read: there isn't enough memory free right now. Try again in a few minutes."
internal const val CHAT_OFF_TEXT = "Chat can't answer here yet. An admin can fix this in Settings → Chat & AI → Models."
internal const val CHAT_MEMORY_TEXT = "There isn't enough memory free to answer right now. Try again in a few minutes."

/** What someone who isn't an admin reads for a model problem, else null
 *  (chat_details.js memberErrorText). [modelRole]: the reply's `stats.model_role`. */
internal fun memberErrorText(code: String?, modelRole: String?): String? {
    val picture = modelRole == "vision" || modelRole == "letter"
    return when (code) {
        "vision_model_missing", "vision_unsupported" -> PICTURES_OFF_TEXT
        "model_missing" -> if (picture) PICTURES_OFF_TEXT else CHAT_OFF_TEXT
        "model_memory" -> if (picture) PICTURE_MEMORY_TEXT else CHAT_MEMORY_TEXT
        else -> null
    }
}

/** Why a picture can't be read: plain for everyone but a live admin, who is
 *  told the model to install or pick (chat_details.js visionMissingText). */
internal fun visionMissingText(model: String?, admin: Boolean): String {
    if (!admin) return PICTURES_OFF_TEXT
    val name = model?.trim().orEmpty()
    return if (name.isNotEmpty()) {
        "Pictures need the vision model $name, which isn't installed on this Domovoi. " +
            "An admin can install it in Settings → Chat & AI → Models, or pick another vision model there."
    } else {
        "Pictures need a vision model, and none is set on this Domovoi. " +
            "An admin can pick one in Settings → Chat & AI → Models."
    }
}

/** The empty chat list's hint and the paperclip's menu line, by whether
 *  pictures can be read (the dashboard leaves out "or a picture" when not). */
internal fun attachHint(picturesOff: Boolean): String =
    "attach a document${if (picturesOff) "" else " or a picture"} to ask about it"

/**
 * Is a picture sure to be refused? The server's `vision_installed` when it
 * says. A server too old to say: the vision model missing from a list that
 * has something in it — an empty list means Ollama couldn't be asked, and
 * not knowing leaves it to the send.
 */
internal fun visionMissing(info: ChatModelsInfo?): Boolean {
    if (info == null) return false
    info.vision_installed?.let { return !it }
    if (info.installed.isEmpty()) return false
    val model = info.vision_model?.trim().orEmpty()
    if (model.isEmpty()) return true
    return info.installed.none { modelKey(it) == modelKey(model) }
}

/** A model name as Ollama reports it: lower case, `:latest` when untagged. */
private fun modelKey(name: String): String {
    val n = name.trim().lowercase()
    return if (n.isEmpty() || ":" in n) n else "$n:latest"
}

/** What a press on the paperclip does. */
internal enum class AttachAction { Pick, ExplainVision, AtCap }

internal fun attachAction(info: ChatModelsInfo?, attached: Int, cap: Int = MAX_CHAT_IMAGES): AttachAction = when {
    visionMissing(info) -> AttachAction.ExplainVision
    attached >= cap -> AttachAction.AtCap
    else -> AttachAction.Pick
}

/** Codes whose fix is a model to install or pick, in Settings → Models. */
private val MODEL_CODES = setOf("vision_model_missing", "model_missing", "vision_unsupported", "model_memory")

/** An admin is signed in on this phone for THIS house: a session for another
 *  server (normalized) reveals no model name and no Models button here. */
internal fun adminHere(state: com.domovoi.app.net.AdminSession.State, activeServer: String): Boolean =
    (state as? com.domovoi.app.net.AdminSession.State.SignedIn)?.server
        ?.let { com.domovoi.app.data.ServerCredentials.normalize(it) == com.domovoi.app.data.ServerCredentials.normalize(activeServer) } == true

/** How a reply's error reads. [models]: Settings → Chat & AI → Models is where it is fixed. */
internal data class ChatErrorView(val text: String, val code: String?, val models: Boolean)

/**
 * The error under a reply, or null, as the dashboard words it
 * (chat_details.js errorView). [code] is the row's `stats.error_code` (or the
 * live stream's `error` event); [admin]: an admin is signed in on this phone.
 * An admin reads the server's own sentence (it names the model, which they
 * install); everyone else reads plain words. An error with no code is one the
 * server never made (this phone's own "send failed (offline?)").
 */
internal fun chatErrorView(
    error: String?, code: String?, admin: Boolean = false, model: String? = null, modelRole: String? = null,
): ChatErrorView? {
    if (error.isNullOrBlank()) return null
    var text = if (code == "vision_model_missing") visionMissingText(model, admin) else error
    if (!admin) text = memberErrorText(code, modelRole) ?: text
    // The Models link is an admin's: never true for a member.
    return ChatErrorView(text, code, admin && code in MODEL_CODES)
}

// ---------------------------------------------------------------------------
// UI
// ---------------------------------------------------------------------------

/**
 * The dashboard's Settings → Models on the connected server, in a browser
 * (it opened plain Settings until 22 Nov 2026, under a label naming Models).
 * Shown only to an admin signed in on this phone, as the dashboard's link is.
 */
@Composable
internal fun OpenModelsButton() {
    val app = LocalApp.current
    val toast = LocalToast.current
    val context = LocalContext.current
    val serverUrl by app.prefs.serverUrl.collectAsState()
    val url = dashboardSettingsUrl(serverUrl, "models") ?: return
    TextButton(onClick = { if (!openUrl(context, url)) toast("no browser found to open the dashboard") }) {
        Icon(
            Icons.AutoMirrored.Filled.OpenInNew, contentDescription = null,
            modifier = Modifier.padding(end = 6.dp).size(16.dp),
        )
        Text("Settings → Models on the dashboard")
    }
}

private fun openUrl(context: Context, url: String): Boolean =
    runCatching { context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url))) }.isSuccess

/** A reply's coded error: the plain sentence, and the dashboard hand-off
 *  when a model is the fix. */
@Composable
internal fun ChatErrorNote(err: ChatErrorView, admin: Boolean = false) {
    Column(
        Modifier.padding(top = 4.dp).widthIn(max = 480.dp)
            .clip(RoundedCornerShape(6.dp))
            .background(Domovoi.colors.errSoft)
            .padding(start = 10.dp, end = 10.dp, top = 8.dp, bottom = if (err.models && admin) 0.dp else 8.dp),
    ) {
        Text(err.text, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fg)
        if (err.models && admin) OpenModelsButton()
    }
}

/** The composer's note when a picked picture didn't reach the chat
 *  ([photoFailureText]: couldn't be converted, refused, or failed to send). */
@Composable
internal fun UploadNote(text: String, onClose: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().padding(top = 6.dp)
            .clip(RoundedCornerShape(8.dp))
            .background(Domovoi.colors.sunken)
            .padding(start = 10.dp, top = 8.dp, bottom = 8.dp),
        verticalAlignment = Alignment.Top,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Icon(
            Icons.Outlined.HideImage, contentDescription = null,
            tint = Domovoi.colors.fgMuted, modifier = Modifier.padding(top = 2.dp).size(16.dp),
        )
        Text(
            text, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fg,
            modifier = Modifier.weight(1f).padding(top = 1.dp),
        )
        IconButton(onClick = onClose, modifier = Modifier.size(32.dp)) {
            Icon(Icons.Outlined.Close, contentDescription = "close", tint = Domovoi.colors.fgMuted)
        }
    }
}

/** The composer's note when a picture can't be read here. */
@Composable
internal fun PictureNote(text: String, admin: Boolean, onClose: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().padding(top = 6.dp)
            .clip(RoundedCornerShape(8.dp))
            .background(Domovoi.colors.sunken)
            .padding(start = 10.dp, top = 8.dp),
        verticalAlignment = Alignment.Top,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Icon(
            Icons.Outlined.HideImage, contentDescription = null,
            tint = Domovoi.colors.fgMuted, modifier = Modifier.padding(top = 2.dp).size(16.dp),
        )
        Column(Modifier.weight(1f)) {
            Text(text, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fg)
            Text(
                CHAT_ACCEPTS, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted,
                modifier = Modifier.padding(top = 4.dp),
            )
            if (admin) OpenModelsButton()
        }
        IconButton(onClick = onClose) {
            Icon(Icons.Outlined.Close, contentDescription = "close", tint = Domovoi.colors.fgMuted)
        }
    }
}
