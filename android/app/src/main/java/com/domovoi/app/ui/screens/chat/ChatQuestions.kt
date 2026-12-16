package com.domovoi.app.ui.screens.chat

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.domovoi.app.ui.theme.Domovoi

/*
 * Pieces home chat and chat from away share (1.5.0): the Yes / No answers
 * under a reply that asks a yes/no question (core-0104), the AI-off notice
 * at the top of a chat (core-0103), and the "Not sent" marker under a
 * message that didn't reach the house (core-0098).
 */

/** What the Yes / No buttons send as the reply. */
const val ANSWER_YES = "yes"
const val ANSWER_NO = "no"

/**
 * Whether a message shows Yes / No under it: a finished reply the house
 * marked both `stats.yes_no: true` and `stats.expect_followup: true` (the
 * house waits for the answer: core-0106), while it is the newest message
 * (an answer, or anything newer, ends the question).
 */
internal fun showsYesNo(role: String, stats: ChatStats?, pending: Boolean, newest: Boolean): Boolean =
    role != "user" && !pending && newest && stats?.yes_no == true && stats.expect_followup == true

@Composable
internal fun YesNoButtons(enabled: Boolean, onAnswer: (String) -> Unit) {
    Row(
        Modifier.padding(top = 6.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Button(onClick = { onAnswer(ANSWER_YES) }, enabled = enabled) { Text("Yes") }
        OutlinedButton(onClick = { onAnswer(ANSWER_NO) }, enabled = enabled) { Text("No") }
    }
}

/** The AI-off notice, at the top of a chat (not dismissible: it is the
 *  house's state, and it goes when AI is on again). */
@Composable
internal fun AiOffNotice(text: String) {
    Text(
        text,
        style = MaterialTheme.typography.bodySmall,
        color = Domovoi.colors.fgMuted,
        modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp).semantics { liveRegion = LiveRegionMode.Polite },
    )
}

/**
 * Under a message that didn't reach the house: "Not sent. Tap to retry"
 * ([canRetry]: a retry could work; one that can't, a message too long, say,
 * shows only why), and [reason], the plain line for what happened.
 */
@Composable
internal fun NotSentMarker(reason: String?, canRetry: Boolean, headline: String = NOT_SENT_LINE, onRetry: () -> Unit) {
    Column(horizontalAlignment = Alignment.End, modifier = Modifier.padding(top = 3.dp, end = 2.dp)) {
        if (canRetry) {
            Text(
                headline,
                style = MaterialTheme.typography.labelMedium,
                color = Domovoi.colors.err,
                modifier = Modifier.clickable(role = Role.Button, onClickLabel = "retry", onClick = onRetry),
            )
        }
        reason?.takeIf { it.isNotBlank() }?.let {
            Text(
                it,
                style = MaterialTheme.typography.bodySmall,
                color = Domovoi.colors.fgMuted,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
            )
        }
    }
}

/** core-0098's marker, the same on the iPhone. */
const val NOT_SENT_LINE = com.domovoi.app.away.AwayText.NOT_SENT
