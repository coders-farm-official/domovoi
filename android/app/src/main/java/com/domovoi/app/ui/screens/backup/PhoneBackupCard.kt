package com.domovoi.app.ui.screens.backup

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.State
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.domovoi.app.backup.BackupReport
import com.domovoi.app.backup.BackupSettings
import com.domovoi.app.backup.BackupStore
import com.domovoi.app.backup.BackupWords
import com.domovoi.app.backup.PhoneBackupJobs
import com.domovoi.app.ui.components.DomovoiCard
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/*
 * Home's phone backup card (160-0005: "reachable from the Files tab and
 * from a card on the main tabs"). Before backup is set up it offers it
 * once ("not now" puts it away; Files still has it). Once set up it speaks
 * only when the last run needs the person: the house stopped it (the
 * limit, a full disk), the phone may not back up, or files were skipped.
 */

/** What Home's card says, or null for no card. Pure, so the rule is tested. */
internal fun backupCardText(
    eligible: Boolean,
    settings: BackupSettings,
    report: BackupReport?,
    now: Long,
): Pair<String, String>? = when {
    !eligible -> null
    !settings.started && settings.folders.isEmpty() && !settings.cardDismissed ->
        "Back up this phone" to "Copy your photos to the house, on your home Wi-Fi. Everyone in your household can see them."
    settings.started && BackupWords.needsAttention(report) ->
        BackupWords.TITLE to BackupWords.outcomeLine(report!!, now) +
            if (report.skippedCount > 0 && report.outcome == com.domovoi.app.backup.Outcome.DONE) {
                " ${report.skippedCount} not backed up."
            } else {
                ""
            }
    else -> null
}

/**
 * The key of the house at [base] this phone pinned an identity for, read off
 * the drawing path: [BackupStore.houseFor] reads folders and can move files
 * (the old settings' migration), so it runs on Dispatchers.IO. Null until
 * it answers, and for a house with no pin.
 */
@Composable
private fun rememberHouseKey(store: BackupStore, base: String): String? {
    val app = com.domovoi.app.LocalApp.current
    val house: State<String?> = produceState<String?>(initialValue = null, base) {
        value = withContext(Dispatchers.IO) {
            app.prefs.pinForServer(base)?.fingerprint?.let { store.houseFor(base, it) }
        }
    }
    return house.value
}

/**
 * What Home's card says now, or null for no card, for a paired phone that
 * belongs to a person ([eligible]: not a shared screen, not room mode, an
 * owner known for this server).
 */
@Composable
fun rememberBackupCard(eligible: Boolean, server: String): Pair<String, String>? {
    val ctx = LocalContext.current
    val store = remember { PhoneBackupJobs.store(ctx) }
    val data by store.data.collectAsState()
    val infos by remember { PhoneBackupJobs.watch(ctx) }.collectAsState(initial = emptyList())
    val base = server.trim().trimEnd('/')
    // This house's own settings and report (the house the phone pinned an identity for); none for a house not set up.
    val house = rememberHouseKey(store, base)
    val settings = BackupStore.settingsIn(data, house)
    val report = remember(house, infos) { if (house == null || !eligible) null else store.report(house) }
    return backupCardText(eligible, settings, report, System.currentTimeMillis())
}

@Composable
fun PhoneBackupHomeCard(text: Pair<String, String>, onOpen: () -> Unit) {
    val ctx = LocalContext.current
    val app = com.domovoi.app.LocalApp.current
    val store = remember { PhoneBackupJobs.store(ctx) }
    val data by store.data.collectAsState()
    val server by app.prefs.serverUrl.collectAsState()
    val base = server.trim().trimEnd('/')
    val house = rememberHouseKey(store, base)
    val settings = BackupStore.settingsIn(data, house)
    DomovoiCard(Modifier.fillMaxWidth()) {
        Text(text.first, style = MaterialTheme.typography.titleMedium, color = Domovoi.colors.fg)
        Spacer(Modifier.height(4.dp))
        Text(text.second, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgMuted)
        Spacer(Modifier.height(8.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp, androidx.compose.ui.Alignment.End)) {
            if (!settings.started) {
                TextButton(onClick = { house?.let { h -> store.update(h) { it.copy(cardDismissed = true) } } }) {
                    Text("not now", color = Domovoi.colors.fgMuted)
                }
                OutlinedButton(onClick = onOpen) { Text("set up") }
            } else {
                OutlinedButton(onClick = onOpen) { Text("open") }
            }
        }
    }
}
