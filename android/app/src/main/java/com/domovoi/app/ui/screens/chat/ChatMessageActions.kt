package com.domovoi.app.ui.screens.chat

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.domovoi.app.ui.components.parseInstant
import com.domovoi.app.ui.components.relTime
import com.domovoi.app.ui.theme.Domovoi
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.temporal.ChronoUnit
import java.util.Locale
import kotlin.math.roundToInt
import kotlinx.serialization.Serializable

/*
 * Long-press on a chat message: copy it, or open its details. Formatting is
 * pure (unit-tested on the JVM); the dialog only lays it out.
 */

/**
 * A reply's figures as the server keeps them (`chat_messages.stats`, V017).
 * Every field is optional: older rows have none, and a failed reply has
 * only the server's own timings.
 */
@Serializable
internal data class ChatStats(
    val prompt_tokens: Long? = null,
    val output_tokens: Long? = null,
    val tokens_per_sec: Double? = null,
    val total_ms: Double? = null,
    val load_ms: Double? = null,
    val prompt_ms: Double? = null,
    val generate_ms: Double? = null,
    val first_token_ms: Double? = null,
    val wall_ms: Double? = null,
    val done_reason: String? = null,
    val context_sent: Int? = null,
    val context_in_thread: Int? = null,
    val context_limit: Int? = null,
    val num_ctx: Long? = null,
    val model_role: String? = null,
    /** A letter photo's reader: the picture model that read it (the reply's own model explained it). */
    val vision_model: String? = null,
    /** Why a reply has an error, for the clients' own wording (ChatErrors.kt). */
    val error_code: String? = null,
    /** The oldest message the model was sent, when it didn't see the whole
     *  thread (V034): the window divider goes above it. */
    val window_from_id: Long? = null,
    // A spoken turn's reply (the chat mic, V025): what answered it and where
    // the time went, instead of Ollama's figures.
    val matched_handler: String? = null,
    val matched_path: String? = null,
    val audio_ms: Double? = null,
    val stt_ms: Double? = null,
    val identify_ms: Double? = null,
    val route_ms: Double? = null,
    val tts_ms: Double? = null,
    /** A lookup's permission card (part 5, W1): the reply is the card. */
    val lookup_card: com.domovoi.app.assistant.lookup.LookupCard? = null,
    /** The reply asks a yes/no question (core-0104): Yes / No buttons under
     *  it, while it is the newest message, and only with [expect_followup]
     *  too (core-0106: a house turn that waits for the answer sets both). */
    val yes_no: Boolean? = null,
    val expect_followup: Boolean? = null,
    /** A new chat's first reply with AI off (core-0103): its first line is
     *  the AI-off notice already; shown as it is. */
    val ai_off_notice: Boolean? = null,
)

/** What the details dialog knows about one message. [firstWordsMs] and
 *  [totalMs] are measured on this phone while a reply streams — the
 *  fallback for a reply whose row has no server timings. */
internal data class MessageFacts(
    val id: Long?,
    val threadId: Long,
    val role: String,
    val content: String,
    val createdAt: String?,
    val model: String?,
    val error: String?,
    val imageNames: List<String>,
    val firstWordsMs: Long? = null,
    val totalMs: Long? = null,
    val stats: ChatStats? = null,
    /** The sending device's name; for a message sent from here, "this phone". */
    val device: String? = null,
    /** "voice" for a turn said into the chat mic. */
    val source: String? = null,
    /** Who voice identification heard (a spoken message), by name. */
    val speaker: String? = null,
    /** A letter photo whose picture read no words (its sources are all
     *  empty): nothing was explained, so only the reader is named. */
    val readNothing: Boolean = false,
)

/**
 * The small stamp under a message: "12:37" today, "yesterday 12:37",
 * "wed 12:37" within the week, "3 sep 12:37" this year, else with the year.
 * Lowercase, like the rest of the chrome.
 */
internal fun chatStamp(iso: String?, now: Instant = Instant.now(), zone: ZoneId = ZoneId.systemDefault()): String? {
    val t = parseInstant(iso) ?: return null
    val at = t.atZone(zone)
    val today = now.atZone(zone).toLocalDate()
    val days = ChronoUnit.DAYS.between(at.toLocalDate(), today)
    val time = at.format(DateTimeFormatter.ofPattern("H:mm", Locale.ENGLISH))
    val stamp = when {
        days == 0L -> time
        days == 1L -> "yesterday $time"
        days in 2..6 -> at.format(DateTimeFormatter.ofPattern("EEE", Locale.ENGLISH)) + " $time"
        at.year == today.year -> at.format(DateTimeFormatter.ofPattern("d MMM", Locale.ENGLISH)) + " $time"
        else -> at.format(DateTimeFormatter.ofPattern("d MMM yyyy", Locale.ENGLISH)) + " $time"
    }
    return stamp.lowercase(Locale.ENGLISH)
}

/** The line under every message: its time and nothing else. The model that
 *  wrote a reply is shown only in the details dialog (owner's rule 2026-12-28). */
internal fun messageStampLine(m: LiveMessage, now: Instant = Instant.now(), zone: ZoneId = ZoneId.systemDefault()): String? =
    chatStamp(m.createdAt, now, zone)

/** Whether a reply's `doc.sources` read no words at all: some were read and
 *  every one is empty (web chat_details.js: "nothing was explained"). */
internal fun readNothing(sourceTexts: List<String>): Boolean = sourceTexts.isNotEmpty() && sourceTexts.all { it.isBlank() }

/** The details dialog's one "model" row: the only place a model is named in
 *  chat (owner's rule 2026-12-28), with why it was used, in the dashboard's
 *  words (web/static/chat_details.js). A letter photo names both: the one
 *  that read the picture and the one that explained it; when no words were
 *  read, nothing was explained, so only the reader. */
internal fun modelRow(f: MessageFacts): String? {
    if (f.role == "user") return null
    val st = f.stats
    val model = f.model?.takeIf { it.isNotBlank() } ?: return null
    if (st?.model_role == "letter") {
        val reader = st.vision_model?.takeIf { it.isNotBlank() }?.let { "$it (vision model: read the picture)" }
        return when {
            reader == null -> "$model (vision model: letter photo, not finished)"
            f.readNothing -> reader
            else -> "$reader · $model (chat model: explained it)"
        }
    }
    val why = when (st?.model_role) {
        "chat" -> " (chat model)"
        "vision" -> " (vision model: images attached)"
        "override" -> " (chosen for this message)"
        "documents" -> " (chat model: answered from the attached documents)"
        "lookup" -> " (chat model: answered from what was looked up)"
        "draft" -> " (chat model: wrote the draft)"
        "video" -> " (chat model: about the video)"
        else -> ""
    }
    return model + why
}

/** The details dialog's rows, in order; a fact the message lacks is left out. */
internal fun detailRows(f: MessageFacts, zone: ZoneId = ZoneId.systemDefault()): List<Pair<String, String>> {
    val rows = mutableListOf<Pair<String, String>>()
    rows += "from" to if (f.role == "user") "you" else "domovoi"
    parseInstant(f.createdAt)?.let { t ->
        val full = DateTimeFormatter.ofPattern("EEE d MMM yyyy, H:mm:ss", Locale.ENGLISH).format(t.atZone(zone))
        rows += "sent" to "$full (${relTime(f.createdAt)})"
    }
    if (f.role == "user") f.device?.takeIf { it.isNotBlank() }?.let { rows += "device" to it }
    if (f.source == "voice") {
        rows += "spoken" to if (f.role == "user") "said into the chat mic" else "answered out loud"
        if (f.role == "user") rows += "heard as" to (f.speaker ?: "a voice Domovoi didn't recognize")
    }
    val st = f.stats
    if (st?.model_role == "voice") {
        st.matched_handler?.let { h -> rows += "answered by" to (st.matched_path?.let { "$h ($it)" } ?: h) }
        val parts = listOfNotNull(
            st.stt_ms?.let { "hearing ${secs(it.toLong())}" },
            st.route_ms?.let { "answering ${secs(it.toLong())}" },
            st.tts_ms?.let { "speaking ${secs(it.toLong())}" },
        )
        if (parts.isNotEmpty()) rows += "time spent" to parts.joinToString(" · ")
    }
    modelRow(f)?.let { rows += "model" to it }
    // Reply time: the server's own measurement when it kept one, else the
    // one this phone took while the reply streamed.
    val firstMs = st?.first_token_ms?.toLong() ?: f.firstWordsMs
    val doneMs = st?.wall_ms?.toLong() ?: f.totalMs
    if (firstMs != null || doneMs != null) {
        rows += "reply time" to listOfNotNull(
            firstMs?.let { "first words after ${secs(it)}" },
            doneMs?.let { "finished in ${secs(it)}" },
        ).joinToString(" · ")
    }
    if (st != null) {
        val load = st.load_ms?.toLong()
        val parts = listOfNotNull(
            load?.takeIf { it >= COLD_LOAD_MS }?.let { "loading the model ${secs(it)}" },
            st.prompt_ms?.let { "reading ${secs(it.toLong())}" },
            st.generate_ms?.let { "writing ${secs(it.toLong())}" },
        )
        if (parts.isNotEmpty()) rows += "time spent" to parts.joinToString(" · ")
        if (st.prompt_tokens != null || st.output_tokens != null) {
            rows += "tokens" to listOfNotNull(
                st.prompt_tokens?.let { "%,d in".format(Locale.ENGLISH, it) },
                st.output_tokens?.let { "%,d out".format(Locale.ENGLISH, it) },
            ).joinToString(" · ")
        }
        st.tokens_per_sec?.let { rows += "speed" to "%.1f tokens/s".format(Locale.ENGLISH, it) }
        st.done_reason?.let {
            rows += "stopped" to when (it) {
                "stop" -> "finished normally"
                "length" -> "cut off at the length limit"
                else -> it
            }
        }
        contextLine(st)?.let { rows += "context" to it }
    }
    rows += "length" to lengthLine(f.content)
    if (f.imageNames.isNotEmpty()) {
        val names = f.imageNames.map { it.ifBlank { "image" } }
        rows += "images" to "${names.size} · ${names.joinToString(", ")}"
    }
    f.error?.takeIf { it.isNotBlank() }?.let { rows += "error" to it }
    rows += "message" to (f.id?.let { "#$it in thread #${f.threadId}" } ?: "thread #${f.threadId} (not saved yet)")
    return rows
}

internal fun lengthLine(text: String): String {
    val words = text.split(Regex("\\s+")).count { it.isNotBlank() }
    val lines = if (text.isEmpty()) 0 else text.trimEnd().count { it == '\n' } + 1
    return "%,d %s · %,d %s · %,d %s".format(
        Locale.ENGLISH,
        text.length, if (text.length == 1) "character" else "characters",
        words, if (words == 1) "word" else "words",
        lines, if (lines == 1) "line" else "lines",
    )
}

/** Below this, "loading the model" is just Ollama's bookkeeping, not a cold start. */
private const val COLD_LOAD_MS = 250L

/** How much of the thread the model was given with this reply. */
internal fun contextLine(st: ChatStats): String? {
    val sent = st.context_sent ?: return null
    val inThread = st.context_in_thread
    val base = if (inThread != null && inThread > sent) {
        "saw the last $sent of $inThread messages; older ones were left out"
    } else {
        "saw all $sent ${if (sent == 1) "message" else "messages"} in the thread"
    }
    val window = st.num_ctx?.let { " · %,d-token window".format(Locale.ENGLISH, it) }.orEmpty()
    return base + window
}

private fun secs(ms: Long): String =
    if (ms < 10_000) "${(ms / 100.0).roundToInt() / 10.0}s" else "${(ms / 1000.0).roundToInt()}s"

@Composable
internal fun MessageDetailsDialog(facts: MessageFacts, onCopy: () -> Unit, onDismiss: () -> Unit) {
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = Domovoi.colors.raised,
        title = {
            Text("message details", style = MaterialTheme.typography.titleMedium, color = Domovoi.colors.fg)
        },
        text = {
            Column(
                Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                detailRows(facts).forEach { (label, value) ->
                    Row(Modifier.fillMaxWidth()) {
                        Text(
                            label,
                            style = MaterialTheme.typography.labelMedium,
                            color = Domovoi.colors.fgMuted,
                            modifier = Modifier.width(88.dp).padding(top = 1.dp),
                        )
                        Text(
                            value,
                            style = MaterialTheme.typography.bodyMedium,
                            color = if (label == "error") Domovoi.colors.err else Domovoi.colors.fg,
                        )
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text("close") } },
        dismissButton = { TextButton(onClick = onCopy) { Text("copy text") } },
    )
}
