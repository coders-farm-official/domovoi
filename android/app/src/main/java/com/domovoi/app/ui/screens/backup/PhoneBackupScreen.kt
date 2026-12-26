package com.domovoi.app.ui.screens.backup

import android.Manifest
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.StatFs
import android.provider.DocumentsContract
import android.provider.OpenableColumns
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.RemoveCircleOutline
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.backup.ApiBackupHouse
import com.domovoi.app.backup.AndroidBackupSource
import com.domovoi.app.backup.BackupFolder
import com.domovoi.app.backup.BackupProgress
import com.domovoi.app.backup.BackupRefused
import com.domovoi.app.backup.BackupReport
import com.domovoi.app.backup.BackupStatus
import com.domovoi.app.backup.BackupStore
import com.domovoi.app.backup.BackupTarget
import com.domovoi.app.backup.BackupTargets
import com.domovoi.app.backup.BackupWords
import com.domovoi.app.backup.FolderKind
import com.domovoi.app.backup.PhoneBackupJobs
import com.domovoi.app.backup.RefusalKind
import com.domovoi.app.backup.copyUnavailable
import com.domovoi.app.backup.MediaAccess
import com.domovoi.app.backup.hasMediaLocation
import com.domovoi.app.backup.heifDecoderPresent
import com.domovoi.app.backup.mediaAccess
import com.domovoi.app.backup.mediaStillOff
import com.domovoi.app.backup.mediaLocationMatters
import com.domovoi.app.backup.mediaReadPermissions
import com.domovoi.app.backup.pendingOf
import com.domovoi.app.backup.pickedFolderKey
import com.domovoi.app.net.HouseholdLock
import com.domovoi.app.net.LocalSharedScreen
import com.domovoi.app.ui.components.DomovoiCard
import com.domovoi.app.ui.components.FullScreenPage
import com.domovoi.app.ui.components.LoadingState
import com.domovoi.app.ui.components.PermissionOffDialog
import com.domovoi.app.ui.components.permissionOffBody
import com.domovoi.app.ui.components.pointToSettings
import com.domovoi.app.ui.components.SectionLabel
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.IOException

/*
 * Phone backup's screen (160-0005 item 1, 160-0023 item 2, 160-0025):
 * reached from Files and from Home's card, as a full-screen page over
 * them. Shown only for a paired phone that belongs to a person; otherwise
 * it says why (the house's own words for no_owner and shared_screen).
 * Before the first backup it shows where files go (Pictures, and Videos
 * for videos), that the household sees them, the house's and the phone's
 * space, what there is to back up, and the limit used and left. When
 * Android 14+ lets the app see only the photos the person selected, the
 * folders card says only those are backed up, with "change selection". There is
 * no "free up space": deleting on the phone never removes anything from
 * the house.
 */

/** Phone backup as a page over the screen that opened it. */
@Composable
fun PhoneBackupOverlay(onClose: () -> Unit) {
    FullScreenPage(onClose) { PhoneBackupScreen(onClose) }
}

/** What the house said to `/status`. */
private sealed interface HouseView {
    data object Loading : HouseView
    data class Ready(val status: BackupStatus) : HouseView
    data class NotAllowed(val code: String, val detail: String) : HouseView
    data object Away : HouseView
    /** The house didn't prove its pinned identity: nothing is backed up to it. */
    data class NotProved(val detail: String) : HouseView
    data class Failed(val detail: String) : HouseView
}

@Composable
fun PhoneBackupScreen(onClose: () -> Unit) {
    BackHandler { onClose() }
    val app = LocalApp.current
    val ctx = LocalContext.current
    val toast = LocalToast.current
    val server by app.prefs.serverUrl.collectAsState()
    val token by app.prefs.deviceToken.collectAsState()
    val shared = LocalSharedScreen.current
    val store = remember { PhoneBackupJobs.store(ctx) }
    val storeData by store.data.collectAsState()
    // The house this screen is for: the one the phone has pinned an identity for.
    val pinned = remember(server, token) { app.prefs.pinForServer(server.trim().trimEnd('/'))?.fingerprint }
    var house by remember(server) { mutableStateOf<String?>(pinned?.let(BackupStore::houseKey)) }
    val settings = BackupStore.settingsIn(storeData, house)
    val houseName = remember(server) { app.prefs.serverLabel() }
    val infos by remember { PhoneBackupJobs.watch(ctx) }.collectAsState(initial = emptyList())
    val (running, progress) = PhoneBackupJobs.running(infos)
    val waitingForWifi = !running && PhoneBackupJobs.waitingForWifi(infos)
    val base = server.trim().trimEnd('/')

    var reload by remember { mutableIntStateOf(0) }
    // Keyed by the server: after a switch the old house's status is gone at
    // once and the new house's loads (it was shown for a few seconds).
    var view by remember(base) { mutableStateOf<HouseView>(HouseView.Loading) }
    LaunchedEffect(base, reload, running) {
        // A run doesn't re-read the house. A screen opened during one still
        // reads it once, or it would show only a spinner until the run ends.
        if (running && view is HouseView.Ready) return@LaunchedEffect
        view = when {
            base.isBlank() || token.isNullOrBlank() || HouseholdLock.roomModeActive || shared -> view
            else -> try {
                val target = withContext(Dispatchers.IO) {
                    BackupTargets.resolve(store, app.identity, base) { app.prefs.pinForServer(it)?.fingerprint }
                }
                when (target) {
                    is BackupTarget.Ready -> house = target.house
                    is BackupTarget.NotProved -> house = target.house
                    else -> Unit
                }
                when (target) {
                    is BackupTarget.NotProved -> return@LaunchedEffect run { view = HouseView.NotProved(target.detail) }
                    BackupTarget.Away -> return@LaunchedEffect run { view = HouseView.Away }
                    else -> Unit
                }
                HouseView.Ready(ApiBackupHouse(app.api, base).status())
            } catch (e: CancellationException) {
                throw e
            } catch (e: BackupRefused) {
                when (e.kind) {
                    RefusalKind.AWAY -> HouseView.Away
                    RefusalKind.NOT_ALLOWED -> HouseView.NotAllowed(e.code, e.detail)
                    else -> HouseView.Failed(e.detail)
                }
            } catch (e: IOException) {
                HouseView.Away
            }
        }
    }
    val report = remember(house, infos, reload) { house?.let(store::report) }
    // Photo access, read again whenever the app comes back (the person may
    // have changed it in Android's settings) and after each prompt.
    var mediaTick by remember { mutableIntStateOf(0) }
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { mediaTick++ }
    val access = remember(mediaTick) { mediaAccess(ctx) }

    Column(Modifier.fillMaxSize()) {
        Row(
            Modifier.fillMaxWidth().padding(start = 16.dp, end = 4.dp, top = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(BackupWords.TITLE, style = MaterialTheme.typography.headlineSmall, color = Domovoi.colors.fg, modifier = Modifier.weight(1f))
            IconButton(onClick = onClose) { Icon(Icons.Outlined.Close, "close", tint = Domovoi.colors.fgMuted) }
        }
        LazyColumn(
            Modifier.fillMaxSize().padding(horizontal = 16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            item { Text(BackupWords.WHAT, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgMuted) }
            if (base.isNotBlank()) item { Text(BackupWords.houseLine(houseName), style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg) }
            when {
                token.isNullOrBlank() -> item { Notice("Not paired", BackupWords.NOT_PAIRED) }
                HouseholdLock.roomModeActive -> item { Notice("Room mode", BackupWords.ROOM_MODE) }
                shared -> item { Notice(BackupWords.notAllowedTitle("shared_screen"), "This device is a shared screen, so it can't back up. Only a person's own phone can.") }
                else -> when (val v = view) {
                    HouseView.Loading -> item { LoadingState() }
                    is HouseView.NotAllowed -> item { Notice(BackupWords.notAllowedTitle(v.code), v.detail) }
                    is HouseView.NotProved -> item { Notice("Not backing up", v.detail) { TextButton(onClick = { reload++ }) { Text("check again") } } }
                    HouseView.Away -> item {
                        Notice(BackupWords.PAUSED_TITLE, BackupWords.PAUSED) { TextButton(onClick = { reload++ }) { Text("check again") } }
                    }
                    is HouseView.Failed -> item {
                        Notice("Couldn't read the backup's state", v.detail) { TextButton(onClick = { reload++ }) { Text("try again") } }
                    }
                    is HouseView.Ready -> {
                        item {
                            FoldersCard(
                                settings.folders, access,
                                onAccessAsked = { mediaTick++ },
                                onChange = { folders -> house?.let { h -> store.update(h) { it.copy(folders = folders) } } },
                            )
                        }
                        item { SummaryCard(v.status, settings.folders, house, settings.placesAsked, running, access) }
                        item {
                            RunCard(
                                started = settings.started,
                                hasFolders = settings.folders.isNotEmpty(),
                                running = running,
                                progress = progress,
                                waitingForWifi = waitingForWifi,
                                auto = settings.auto,
                                needsPlaces = mediaLocationMatters() && !settings.placesAsked && !hasMediaLocation(ctx) &&
                                    settings.folders.any { it.kind != FolderKind.PICKED },
                                onPlaces = { granted, asked ->
                                    house?.let { h -> store.update(h) { it.copy(placesAsked = asked || it.placesAsked, placesDeclined = !granted) } }
                                },
                                onStart = {
                                    house?.let { h -> store.update(h) { it.copy(started = true) } }
                                    PhoneBackupJobs.runNow(ctx)
                                    toast("backup started")
                                },
                                onStop = { PhoneBackupJobs.stop(ctx) },
                                onAuto = { on ->
                                    house?.let { h -> store.update(h) { it.copy(auto = on) } }
                                    PhoneBackupJobs.refreshAuto(ctx)
                                },
                            )
                        }
                        report?.let { r -> item { LastRunCard(r) } }
                    }
                }
            }
            item { Spacer(Modifier.height(24.dp)) }
        }
    }
}

@Composable
private fun Notice(title: String, body: String, action: (@Composable () -> Unit)? = null) {
    DomovoiCard(Modifier.fillMaxWidth()) {
        Text(title, style = MaterialTheme.typography.titleMedium, color = Domovoi.colors.fg)
        Spacer(Modifier.height(4.dp))
        Text(body, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgMuted)
        action?.let { Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) { it() } }
    }
}

// ── folders ─────────────────────────────────────────────────────────────

private val CAMERA = BackupFolder(FolderKind.CAMERA_KEY, "Camera", FolderKind.CAMERA)
private val SCREENSHOTS = BackupFolder(FolderKind.SCREENSHOTS_KEY, "Screenshots", FolderKind.SCREENSHOTS)

@Composable
internal fun FoldersCard(
    folders: List<BackupFolder>,
    access: MediaAccess,
    onAccessAsked: () -> Unit,
    onChange: (List<BackupFolder>) -> Unit,
) {
    val ctx = LocalContext.current
    val toast = LocalToast.current
    var pendingPreset by remember { mutableStateOf<BackupFolder?>(null) }
    /** What is still off after an ask Android may have answered by itself. */
    var permissionOff by remember { mutableStateOf<List<String>>(emptyList()) }
    // Allowed since (in Android's settings): nothing left to say.
    LaunchedEffect(access) { if (access == MediaAccess.ALL) permissionOff = emptyList() }
    val askMedia = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { _ ->
        onAccessAsked()
        val preset = pendingPreset
        pendingPreset = null
        // Every photo, or only the selected ones (Android 14+): either way
        // the folder can be backed up; the card says which.
        val now = mediaAccess(ctx)
        // A selection is the person's own answer; anything less than that or
        // everything may be Android refusing without asking.
        val off = mediaStillOff(ctx)
        permissionOff = if (now != MediaAccess.SELECTED && pointToSettings(ctx, off)) off else emptyList()
        if (preset != null && now != MediaAccess.NONE) onChange(folders + preset)
        else if (preset != null && permissionOff.isEmpty()) toast("allow photos and videos to back up ${preset.label}")
    }
    val pickFolder = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { tree ->
        if (tree == null) return@rememberLauncherForActivityResult
        val folder = pickedFolder(ctx, tree)
        when {
            folder == null -> toast("Android wouldn't keep access to that folder")
            folders.any { it.key == folder.key } -> toast("${folder.label} is already backed up")
            else -> onChange(folders + folder)
        }
    }
    fun toggle(preset: BackupFolder, on: Boolean) {
        if (!on) {
            onChange(folders.filterNot { it.key == preset.key })
        } else if (mediaAccess(ctx) != MediaAccess.NONE) {
            onChange(folders + preset)
        } else {
            pendingPreset = preset
            askMedia.launch(mediaReadPermissions())
        }
    }
    DomovoiCard(Modifier.fillMaxWidth()) {
        SectionLabel("folders to back up")
        Spacer(Modifier.height(6.dp))
        listOf(CAMERA to "Photos and videos from the camera", SCREENSHOTS to "Screenshots").forEach { (preset, sub) ->
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(preset.label, style = MaterialTheme.typography.bodyLarge, color = Domovoi.colors.fg)
                    Text(sub, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
                }
                Switch(
                    checked = folders.any { it.key == preset.key },
                    onCheckedChange = { toggle(preset, it) },
                    colors = SwitchDefaults.colors(checkedTrackColor = Domovoi.colors.brand),
                )
            }
        }
        BackupWords.mediaLine(access, folders.any { it.kind != FolderKind.PICKED })?.let { line ->
            Text(line, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.warn)
            // Asking again shows Android's choice again: allow all, or
            // another selection (Android 14+).
            TextButton(onClick = { askMedia.launch(mediaReadPermissions()) }) {
                Text(
                    if (access == MediaAccess.SELECTED) BackupWords.CHANGE_SELECTION else "allow access",
                    color = Domovoi.colors.brand,
                )
            }
        }
        folders.filter { it.kind == FolderKind.PICKED }.forEach { f ->
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Text(f.label, style = MaterialTheme.typography.bodyLarge, color = Domovoi.colors.fg, modifier = Modifier.weight(1f))
                IconButton(onClick = { onChange(folders.filterNot { it.key == f.key }) }) {
                    Icon(Icons.Outlined.RemoveCircleOutline, "stop backing up ${f.label}", tint = Domovoi.colors.fgMuted)
                }
            }
        }
        Spacer(Modifier.height(6.dp))
        if (permissionOff.isNotEmpty()) {
            PermissionOffDialog(permissionOffBody(Build.VERSION.SDK_INT, permissionOff)) { permissionOff = emptyList() }
        }
        OutlinedButton(onClick = { pickFolder.launch(null) }) { Text("add a folder") }
        Spacer(Modifier.height(6.dp))
        Text(BackupWords.FOLDER_STOP_KEEPS, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgSubtle)
    }
}

/** Keep read access to a picked folder and name it; null when Android won't keep the grant. */
private fun pickedFolder(ctx: Context, tree: Uri): BackupFolder? {
    val resolver = ctx.contentResolver
    if (runCatching { resolver.takePersistableUriPermission(tree, Intent.FLAG_GRANT_READ_URI_PERMISSION) }.isFailure) return null
    val name = runCatching {
        val doc = DocumentsContract.buildDocumentUriUsingTree(tree, DocumentsContract.getTreeDocumentId(tree))
        resolver.query(doc, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
            if (c.moveToFirst()) c.getString(0) else null
        }
    }.getOrNull()?.takeIf { it.isNotBlank() } ?: "Folder"
    return BackupFolder(pickedFolderKey(tree.toString()), name.take(120), FolderKind.PICKED, tree.toString())
}

// ── before the backup ───────────────────────────────────────────────────

@Composable
private fun SummaryCard(
    status: BackupStatus,
    folders: List<BackupFolder>,
    house: String?,
    placesAsked: Boolean,
    running: Boolean,
    access: MediaAccess,
) {
    val ctx = LocalContext.current
    val store = remember { PhoneBackupJobs.store(ctx) }
    val makesCopies = remember { copyUnavailable(Build.VERSION.SDK_INT, heifDecoderPresent()) == null }
    // What there is to back up: read off the phone, against what the ledger
    // knows (only the selected photos, when that is all the app may see).
    var toBackUp by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(folders, running, house, access) {
        toBackUp = null
        // Not shown during a run: the progress line counts differently.
        if (running) return@LaunchedEffect
        if (folders.isEmpty()) {
            toBackUp = "Choose a folder first"
            return@LaunchedEffect
        }
        toBackUp = withContext(Dispatchers.IO) {
            val source = AndroidBackupSource(ctx)
            val ledger = store.ledger(house ?: return@withContext BackupWords.toBackUp(0, 0))
            var files = 0
            var bytes = 0L
            var unreadable = false
            folders.forEach { f ->
                try {
                    val (n, b) = pendingOf(f.key, source.list(f), ledger)
                    files += n
                    bytes += b
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    unreadable = true
                }
            }
            BackupWords.toBackUp(files, bytes) + if (unreadable) " (some folders couldn't be read)" else ""
        }
    }
    val phoneFree = remember { runCatching { StatFs(ctx.filesDir.path).availableBytes }.getOrNull() }
    DomovoiCard(Modifier.fillMaxWidth()) {
        SectionLabel("where it goes")
        Spacer(Modifier.height(6.dp))
        BackupWords.destinations(status).forEach { d ->
            Text(d.what, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
            Text(d.where ?: d.note.orEmpty(), style = MaterialTheme.typography.bodyMedium, color = if (d.where != null) Domovoi.colors.fg else Domovoi.colors.warn)
            Spacer(Modifier.height(6.dp))
        }
        Text(BackupWords.HOUSEHOLD_SEES, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg)
        Spacer(Modifier.height(10.dp))
        Fact("Space on the house", BackupWords.houseSpace(status))
        Fact("Space on this phone", phoneFree?.let { "${BackupWords.size(it)} free" } ?: "unknown")
        if (!running) Fact("To back up", toBackUp ?: "counting…")
        Spacer(Modifier.height(6.dp))
        Text(BackupWords.limitLine(status, makesCopies, running), style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
        status.limit_message?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.warn) }
        Spacer(Modifier.height(6.dp))
        Text(if (makesCopies) BackupWords.COPIES else BackupWords.ANDROID_8, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
        Text(BackupWords.EDITS, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
        Text(BackupWords.DELETE_KEEPS, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
        Text(BackupWords.HOME_ONLY, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
        if (mediaLocationMatters() && placesAsked && !hasMediaLocation(ctx) && folders.any { it.kind != FolderKind.PICKED }) {
            Spacer(Modifier.height(4.dp))
            Text(BackupWords.PLACES_OFF, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.warn)
        }
    }
}

@Composable
private fun Fact(label: String, value: String) {
    Row(Modifier.fillMaxWidth().padding(vertical = 2.dp)) {
        Text(label, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgMuted, modifier = Modifier.weight(1f))
        Text(value, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg, modifier = Modifier.widthIn(max = 220.dp))
    }
}

// ── running ─────────────────────────────────────────────────────────────

@Composable
private fun RunCard(
    started: Boolean,
    hasFolders: Boolean,
    running: Boolean,
    progress: BackupProgress?,
    waitingForWifi: Boolean,
    auto: Boolean,
    needsPlaces: Boolean,
    onPlaces: (granted: Boolean, asked: Boolean) -> Unit,
    onStart: () -> Unit,
    onStop: () -> Unit,
    onAuto: (Boolean) -> Unit,
) {
    var asking by remember { mutableStateOf(false) }
    val askPlaces = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        onPlaces(granted, true)
        onStart()
    }
    DomovoiCard(Modifier.fillMaxWidth()) {
        when {
            running -> {
                Text(progress?.let(BackupWords::progressLine) ?: "Starting…", style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg)
                Spacer(Modifier.height(6.dp))
                if (progress != null && progress.total > 0) {
                    LinearProgressIndicator(
                        progress = { progress.done.toFloat() / progress.total },
                        modifier = Modifier.fillMaxWidth(), color = Domovoi.colors.brand,
                    )
                } else {
                    LinearProgressIndicator(Modifier.fillMaxWidth(), color = Domovoi.colors.brand)
                }
                if (progress?.phase == BackupProgress.SENDING) {
                    Spacer(Modifier.height(4.dp))
                    Text(BackupWords.SENDING_COUNTS, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
                }
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                    TextButton(onClick = onStop) { Text("stop") }
                }
            }
            else -> {
                if (waitingForWifi) {
                    Text("Waiting for Wi-Fi.", style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgMuted)
                    Spacer(Modifier.height(6.dp))
                }
                Button(
                    onClick = { if (needsPlaces) asking = true else onStart() },
                    enabled = hasFolders,
                    colors = ButtonDefaults.buttonColors(containerColor = Domovoi.colors.brand),
                ) { Text(if (started) "back up now" else "start backup") }
                if (!hasFolders) {
                    Text("Choose a folder to back up first.", style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
                }
            }
        }
        Spacer(Modifier.height(10.dp))
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text("Back up automatically", style = MaterialTheme.typography.bodyLarge, color = Domovoi.colors.fg)
                Text(BackupWords.AUTO_SUB, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
            }
            Switch(
                checked = auto,
                onCheckedChange = onAuto,
                enabled = hasFolders || auto,
                colors = SwitchDefaults.colors(checkedTrackColor = Domovoi.colors.brand),
            )
        }
    }
    if (asking) {
        AlertDialog(
            onDismissRequest = { asking = false },
            containerColor = Domovoi.colors.raised,
            title = { Text(BackupWords.PLACES_TITLE, style = MaterialTheme.typography.titleMedium) },
            text = { Text(BackupWords.PLACES_BODY, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgMuted) },
            confirmButton = {
                TextButton(onClick = {
                    asking = false
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) askPlaces.launch(Manifest.permission.ACCESS_MEDIA_LOCATION)
                    else { onPlaces(true, true); onStart() }
                }) { Text(BackupWords.PLACES_ALLOW, color = Domovoi.colors.brand) }
            },
            dismissButton = {
                TextButton(onClick = {
                    asking = false
                    onPlaces(false, true)
                    onStart()
                }) { Text(BackupWords.PLACES_WITHOUT, color = Domovoi.colors.fgMuted) }
            },
        )
    }
}

// ── the last run ────────────────────────────────────────────────────────

@Composable
private fun LastRunCard(r: BackupReport) {
    DomovoiCard(Modifier.fillMaxWidth()) {
        SectionLabel("last backup")
        Spacer(Modifier.height(6.dp))
        Text(BackupWords.outcomeLine(r, System.currentTimeMillis()), style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg)
        val extra = buildList {
            if (r.copies > 0) add(if (r.copies == 1) "1 JPEG copy made." else "${r.copies} JPEG copies made.")
            if (r.edits > 0) add(if (r.edits == 1) "1 edit backed up." else "${r.edits} edits backed up.")
            if (r.editsRemoved > 0) add(if (r.editsRemoved == 1) "1 undone edit removed from the house." else "${r.editsRemoved} undone edits removed from the house.")
            if (r.changed > 0) add("${r.changed} changed while being sent; they go next time.")
            if (r.unreadable.isNotEmpty()) add("Couldn't read: ${r.unreadable.joinToString()}.")
        } + BackupWords.copyLines(r)
        extra.forEach { Text(it, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted) }
        if (r.skippedCount > 0) {
            Spacer(Modifier.height(8.dp))
            SectionLabel(if (r.skippedCount == 1) "1 file not backed up" else "${r.skippedCount} files not backed up")
            r.skipped.take(SHOWN_SKIPPED).forEach { s ->
                Text(
                    listOf(s.folder, s.path).filter { it.isNotEmpty() }.joinToString(" › "),
                    style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fg,
                    modifier = Modifier.padding(top = 4.dp),
                )
                Text(s.detail, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
            }
            if (r.skippedCount > SHOWN_SKIPPED) {
                Text("and ${r.skippedCount - SHOWN_SKIPPED} more", style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgSubtle)
            }
        }
    }
}

private const val SHOWN_SKIPPED = 30
