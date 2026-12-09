package com.domovoi.app.ui.screens.routines

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.OpenInNew
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.net.failureText
import com.domovoi.app.net.rememberApi
import com.domovoi.app.ui.components.DomovoiCard
import com.domovoi.app.ui.components.EmptyState
import com.domovoi.app.ui.components.ErrorState
import com.domovoi.app.ui.components.LoadingState
import com.domovoi.app.ui.components.PageHeader
import com.domovoi.app.ui.components.Pill
import com.domovoi.app.ui.components.Tone
import com.domovoi.app.ui.components.openWebLink
import com.domovoi.app.ui.screens.home.dashboardUrl
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

/**
 * Routines (1.6.0, the web's #routines): the household's routines, each
 * with what starts it, its schedule and conditions, its last run and Run
 * now, and its log on request. Making, changing and deleting them is on
 * the dashboard; one line says so and opens it.
 */
@Composable
fun RoutinesScreen() {
    val app = LocalApp.current
    val toast = LocalToast.current
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val token by app.prefs.deviceToken.collectAsState()
    val serverUrl by app.prefs.serverUrl.collectAsState()
    val paired = !token.isNullOrBlank()
    var refused by remember { mutableStateOf(false) }
    val doc = rememberApi(paired) {
        if (!paired) null else try {
            RoutinesApi.list(it.api).also { refused = false }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            if (routinesRefused(e)) { refused = true; null } else throw e
        }
    }
    val running = remember { mutableStateMapOf<Long, Boolean>() }
    // Each card's log, read again after a run.
    var logTick by remember { mutableStateOf(0) }

    val run: (Routine) -> Unit = { r ->
        if (running[r.id] != true) {
            running[r.id] = true
            val at = app.prefs.serverUrl.value
            scope.launch {
                try {
                    val out = RoutinesApi.run(app.api, r.id)
                    if (app.prefs.serverUrl.value == at) toast(routineRunToast(r.name, out))
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    if (app.prefs.serverUrl.value == at) toast(failureText("run", e))
                } finally {
                    running.remove(r.id)
                    logTick++
                    doc.refresh()
                }
            }
        }
    }
    val openDashboard: () -> Unit = {
        val url = dashboardUrl(serverUrl, ROUTINES_DASHBOARD_HASH)
        if (url == null || !openWebLink(context, url)) toast("no browser found to open the dashboard")
    }

    Column(Modifier.fillMaxSize().padding(horizontal = 16.dp)) {
        PageHeader("Routines", "several things at once, from one phrase, a button or a schedule", Modifier.padding(top = 16.dp))
        Spacer(Modifier.size(12.dp))
        val routines = doc.data?.routines
        when {
            !paired || refused -> EmptyState("paired devices only", "pair this phone to see the household's routines")
            doc.loading && routines == null -> LoadingState()
            doc.error != null && routines == null -> ErrorState(doc.error ?: "request failed", doc.refresh)
            routines.isNullOrEmpty() -> EmptyState(ROUTINES_EMPTY_TITLE, ROUTINES_EMPTY_SUB) {
                DashboardLink(openDashboard)
            }
            else -> LazyColumn(
                Modifier.fillMaxSize(),
                contentPadding = PaddingValues(bottom = 16.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                items(routines, key = { it.id }) { r ->
                    RoutineCard(r, running = running[r.id] == true, logTick = logTick, onRun = { run(r) })
                }
                item(key = "edit") {
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text(ROUTINES_EDIT_ON_DASHBOARD, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
                        DashboardLink(openDashboard)
                    }
                }
            }
        }
    }
}

@Composable
private fun DashboardLink(onClick: () -> Unit) {
    TextButton(onClick = onClick, modifier = Modifier.heightIn(min = 44.dp)) {
        Icon(Icons.AutoMirrored.Filled.OpenInNew, contentDescription = null, modifier = Modifier.size(16.dp))
        Spacer(Modifier.size(6.dp))
        Text("open on the dashboard")
    }
}

@Composable
private fun Hint(text: String) {
    Text(text, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
}

/** One routine (web RoutinesCard), its Run now, and its log on request. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun RoutineCard(r: Routine, running: Boolean, logTick: Int, onRun: () -> Unit) {
    var showLog by rememberSaveable(r.id) { mutableStateOf(false) }
    DomovoiCard(Modifier.fillMaxWidth()) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text(r.name, style = MaterialTheme.typography.titleMedium, color = Domovoi.colors.fg)
                    if (!r.enabled) Pill("off", Tone.Idle)
                }
                routineSayLine(r)?.let { Hint(it) }
            }
            OutlinedButton(
                onClick = onRun,
                enabled = !running,
                modifier = Modifier.heightIn(min = 44.dp).semantics { contentDescription = "run ${r.name} now" },
            ) {
                Icon(Icons.Filled.PlayArrow, contentDescription = null, modifier = Modifier.size(16.dp))
                Spacer(Modifier.size(4.dp))
                Text(if (running) "running…" else "run now")
            }
        }
        Spacer(Modifier.size(8.dp))
        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            r.name_note?.takeIf { it.isNotBlank() }?.let { Hint(it) }
            Hint(routineScheduleLine(r))
            routineConditionLine(r)?.let { Hint(it) }
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Hint(routineStepsLine(r))
                if (r.last_result != null) {
                    val (tone, label) = routineResult(r.last_result)
                    Hint("Last run ${routineWhen(r.last_run_at)}:")
                    Pill(label, tone)
                } else {
                    Hint("Never run.")
                }
            }
            r.last_detail?.takeIf { it.isNotBlank() }?.let { Hint(it) }
            TextButton(onClick = { showLog = !showLog }, modifier = Modifier.heightIn(min = 44.dp), contentPadding = PaddingValues(0.dp)) {
                Text(if (showLog) "hide the log" else "show the log", color = Domovoi.colors.brandPress)
            }
            if (showLog) RoutineLog(r.id, logTick)
        }
    }
}

/** A routine's runs, newest first (web RoutinesLog). */
@Composable
private fun RoutineLog(id: Long, tick: Int) {
    val detail = rememberApi(id, tick) { RoutinesApi.detail(it.api, id) }
    val runs = detail.data?.runs
    when {
        runs == null && detail.error != null -> Hint(failureLine(detail.error))
        runs == null -> Hint("loading…")
        runs.isEmpty() -> Hint("It hasn’t run yet.")
        else -> Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            runs.forEach { run ->
                Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        val (tone, label) = routineResult(run.result)
                        Pill(label, tone)
                        Hint(listOf(routineWhen(run.started_at), routineTrigger(run.trigger)).filter { it.isNotEmpty() }.joinToString(" · "))
                    }
                    run.detail?.takeIf { it.isNotBlank() }?.let { Hint(it) }
                    routineStepLines(run).forEach { Hint(it) }
                }
            }
        }
    }
}

private fun failureLine(error: String?): String = "couldn't read the log: ${error ?: "request failed"}"
