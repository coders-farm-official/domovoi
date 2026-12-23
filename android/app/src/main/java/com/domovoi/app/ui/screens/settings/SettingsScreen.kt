package com.domovoi.app.ui.screens.settings

import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material.icons.automirrored.filled.MenuBook
import androidx.compose.material.icons.automirrored.filled.OpenInNew
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material.icons.filled.Dns
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.RecordVoiceOver
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Shield
import androidx.compose.material3.Button
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.ui.components.DomovoiCard
import com.domovoi.app.ui.components.PageHeader
import com.domovoi.app.ui.screens.assistant.AssistantIn64BitAppNote
import com.domovoi.app.ui.screens.assistant.assistantIn64BitAppOnly
import com.domovoi.app.net.LocalSharedScreen
import com.domovoi.app.ui.screens.containers.HealthPanel
import com.domovoi.app.ui.screens.people.PeopleScreen
import com.domovoi.app.ui.screens.printing.PrintersPanel
import com.domovoi.app.ui.screens.satellites.SatellitesScreen
import com.domovoi.app.ui.shell.LocalSettingsTabRequest
import com.domovoi.app.ui.shell.Route
import com.domovoi.app.ui.theme.Domovoi
import com.domovoi.app.update.AboutAppUpdateCard

/**
 * Settings — the web dashboard's groups and names (settings.jsx
 * SETTINGS_GROUPS / SETTINGS_SECTIONS, the regroup of 2026-10-21), as a
 * phone shows them: a search box and the groups, then a group's sections,
 * then the section. Back steps out one level.
 *
 * What belongs to this phone lives here: the rooms ([SatellitesScreen]),
 * the household's people ([PeopleScreen], a section since the nav regroup:
 * hidden on a shared screen, as every launcher hides People there), which
 * server it talks to and who's listening (Phones & browsers), its bar (App
 * layout, under System), how it speaks (Voices), About & updates, and Health.
 * What only an admin changes on the server (greetings, wake words, models,
 * the internet answer, voice history, Advanced) needs the dashboard's admin
 * session, which this app does not have: those sections say so and open
 * the dashboard on the same section ([DashboardPanel]).
 *
 * [SettingsSection.key] is how a link names a section (ui/shell/PhoneBar.kt
 * LocalOpenSettingsTab; Route.Satellites opens "rooms", Route.Containers
 * "health", Route.People "people"); [SettingsSection.aliases] are the tab
 * keys it had before the regroup, so a link from before still lands, and
 * [SettingsGroup.aliases] the same for a group (Household was "Rooms &
 * devices", key "rooms-and-devices", until the nav regroup).
 * [SettingsSection.dashboard] is the dashboard's address for it, in the
 * words every dashboard version understands (an older server has no
 * "advanced", but "configuration").
 */
internal enum class SettingsGroup(
    val key: String,
    val label: String,
    val icon: ImageVector,
    val aliases: List<String> = emptyList(),
) {
    Household("household", "Household", Icons.Filled.Home, listOf("rooms-and-devices")),
    Voice("voice", "Voice", Icons.Filled.RecordVoiceOver),
    ChatAndAi("chat-and-ai", "Chat & AI", Icons.Filled.AutoAwesome),
    Privacy("privacy", "Privacy", Icons.Filled.Shield),
    System("system", "System", Icons.Filled.Dns),
}

internal enum class SettingsSection(
    val key: String,
    val label: String,
    val group: SettingsGroup,
    val sub: String,
    val words: String = "",
    val aliases: List<String> = emptyList(),
    /** The dashboard's address for a section only the dashboard changes. */
    val dashboard: String? = null,
) {
    Rooms("rooms", "Rooms", SettingsGroup.Household,
        "Each room's device: status, announcements, and each room's details.",
        "satellite satellites pi speaker microphone mic room announce announcement wifi wi-fi " +
            // What each room's own page holds (NAV-04: "quiet" found nothing).
            "quiet hours night silent silence do not disturb dnd volume loud sensitivity timers reminders alarms " +
            "drop in intercom call display screen brightness kiosk battery upgrade group groups approve approval " +
            "join use this phone room mode",
        listOf("satellites")),
    People("people", "People", SettingsGroup.Household,
        "Who lives here: each person's profile, what Domovoi remembers, and their conversations.",
        "people person persons family member members household voice voices profile enrolled enrol enroll speaker " +
            "recognize recognise who memory memories forget rename samples conversations denylist"),
    PhonesAndBrowsers("phones-and-browsers", "Phones & browsers", SettingsGroup.Household,
        "Which server this phone talks to, and who's listening. The household's other phones and browsers are on the dashboard.",
        "connection server pair pairing unpair household token phone device devices identity trust whose owner " +
            "shared screen tablet forget name address",
        listOf("connection")),
    // 1.6.0: set on the dashboard by an admin; the card itself is on Home.
    GuestWifi("guest-wifi", "Guest Wi-Fi", SettingsGroup.Household,
        "Your guest network's name and password as a card with a code phones join from: on Home, on a screen, printed.",
        "wifi wi-fi guest guests network password ssid qr code join card print visitors wlan wireless",
        dashboard = "guest-wifi"),
    MusicMix("music-mix", "Music mix", SettingsGroup.Household,
        "How Up next picks the songs that follow: discovery or favorites, close or wandering, autoplay, repeats, similar artists.",
        "music mix up next autoplay shuffle discovery favorites favourites wander similar artists popularity listenbrainz repeats radio station",
        listOf("mix", "up-next")),
    Printers("printers", "Printers & scanners", SettingsGroup.Household,
        "The printers and scanners your home server prints and scans with.",
        "printer printers print printing scanner scanners scan scanning ink toner paper"),
    PhoneCalendars("phone-calendars", "Phone calendars", SettingsGroup.Household,
        "Show this phone's calendars on the household calendar, read-only. Off until you turn it on.",
        "calendar calendars share sharing events google microsoft outlook samsung agenda"),
    // Calls (1.6.0): "Ring this phone at home" and the person's own
    // ringing choices (CallsPanel). A person's, so not on a shared screen.
    Calls("calls", "Calls", SettingsGroup.Household,
        "Let the rooms ring this phone at home, and say when they may ring you.",
        "call calls ring ringing rung phone answer decline incoming don't do not disturb dnd quiet rooms can ring me"),
    AdminOnPhone("admin-on-phone", "Admin on this phone", SettingsGroup.Household,
        "Sign in as the admin here, for an hour or for the rest of the day behind your fingerprint or face.",
        "admin administrator sign in signin password fingerprint face biometric approve approvals day"),
    WakeWords("wake-words", "Wake words", SettingsGroup.Voice,
        "The words that wake Domovoi: train your own, record clips in a room.",
        "wake word hey hello train", dashboard = "wake-words"),
    Voices("voices", "Voices", SettingsGroup.Voice,
        "How this phone speaks: your Domovoi's voice, downloaded once, or the phone's own.",
        "voice speak speaking tts piper pronounce pronunciation say", listOf("voice")),
    Greetings("greetings", "Greetings", SettingsGroup.Voice,
        "What a room says when it hears the wake word, before it listens.",
        "greeting hello chime", dashboard = "greetings"),
    Models("models", "Models", SettingsGroup.ChatAndAi,
        "AI chat and questions, and the models behind speech and answers.",
        "model ai chat questions llm whisper speech recognition", dashboard = "models"),
    Chat("chat", "Chat", SettingsGroup.ChatAndAi,
        "Chat from away, and a heads-up before shaky results, on this phone.",
        "chat away from home tor mobile data outside remote heads-up heads up warning warn trust shaky calculate exactly reliable"),
    Internet("internet", "Internet", SettingsGroup.Privacy,
        "Will this Domovoi have internet? It sets the defaults of the online extras.",
        "internet online offline network web", dashboard = "internet"),
    // How long the house keeps what was said (1.5.0), read-only: an admin
    // changes it on the dashboard (KeepVoiceHistoryPanel).
    KeepVoiceHistory("keep-voice-history", "Keep voice history", SettingsGroup.Privacy,
        "How long what people say to Domovoi, and what it answered, is kept.",
        "voice history keep kept retention how long days year forever conversations sessions said transcript privacy delete"),
    // "Voice history" until 1.5.0: it is the opt-in command recordings (the
    // dashboard's Settings → Privacy → Command recordings). Its old keys
    // still land here. The dashboard is opened at `recordings`, the address
    // every dashboard version understands: a 1.4.x dashboard has no
    // `command-recordings`, and a 1.5.0 one redirects `recordings` to it.
    CommandRecordings("command-recordings", "Command recordings", SettingsGroup.Privacy,
        "Commands kept from the rooms an admin opted in — reviewed on the dashboard.",
        "command commands recordings recording captures kept audio privacy tuning",
        listOf("voice-history", "recordings"), dashboard = "recordings"),
    About("about", "About & updates", SettingsGroup.System,
        "What Domovoi is, the user manual, this app's version and updates, and this phone's problem reports.",
        "about version update updates upgrade manual licence licences license licenses open source privacy problem reports " +
            "crash bug feedback"),
    Health("health", "Health", SettingsGroup.System,
        "Every check on your Domovoi this phone can see, green or not.",
        "health status problems check containers incident server database"),
    AppLayout("app-layout", "App layout", SettingsGroup.System,
        "The tabs along the bottom of this phone, left to right.",
        "phone bar tabs bottom bar layout menu navigation reorder", listOf("phonebar", "phone-bar")),
    Advanced("advanced", "Advanced", SettingsGroup.System,
        "The admin account and every setting of the Domovoi server — on the dashboard.",
        "advanced configuration config admin password settings", listOf("server", "configuration"),
        dashboard = "configuration");

    companion object {
        /** The section a link names, by its key or a key it had before. */
        fun named(key: String?): SettingsSection? =
            key?.let { k -> entries.firstOrNull { it.key == k } ?: entries.firstOrNull { k in it.aliases } }
    }
}

/** Sections a shared screen (the kitchen tablet) leaves out: one person's
 *  things, as ui/shell/Routes.kt SharedScreenHidden leaves People off every
 *  launcher. Presentational, like the rest of the shared view. */
internal val SharedScreenHiddenSections: Set<SettingsSection> =
    setOf(SettingsSection.People, SettingsSection.PhoneCalendars, SettingsSection.Calls, SettingsSection.AdminOnPhone)

internal fun SettingsSection.shownOn(shared: Boolean): Boolean = !(shared && this in SharedScreenHiddenSections)

internal fun sectionsOf(group: SettingsGroup, shared: Boolean = false): List<SettingsSection> =
    SettingsSection.entries.filter { it.group == group && it.shownOn(shared) }

/** The group a key names, by its key or a key it had before. */
internal fun groupNamed(key: String?): SettingsGroup? =
    key?.let { k -> SettingsGroup.entries.firstOrNull { it.key == k } ?: SettingsGroup.entries.firstOrNull { k in it.aliases } }

private fun searchWords(text: String): List<String> =
    text.lowercase().replace("'", "").replace("’", "").split(Regex("[^a-z0-9-]+")).filter { it.isNotEmpty() }

/**
 * The sections a search finds (the web's settingsSearch): every word typed
 * must start a word of the section's name, group, old names or words; its
 * own name ranks first. A shared screen finds none of the sections it hides.
 */
internal fun searchSettings(query: String, shared: Boolean = false): List<SettingsSection> {
    val q = searchWords(query)
    if (q.isEmpty()) return emptyList()
    val phrase = q.joinToString(" ")
    return SettingsSection.entries.mapIndexedNotNull { i, s ->
        if (!s.shownOn(shared)) return@mapIndexedNotNull null
        val label = searchWords(s.label)
        val all = label + searchWords(s.group.label) + searchWords(s.words) + s.aliases.flatMap(::searchWords)
        if (!q.all { w -> all.any { it.startsWith(w) } }) return@mapIndexedNotNull null
        val name = label.joinToString(" ")
        val score = when {
            name == phrase -> 5
            name.startsWith(phrase) -> 4
            q.all { w -> label.any { it.startsWith(w) } } -> 3
            else -> 1
        }
        Triple(s, score, i)
    }.sortedWith(compareBy({ -it.second }, { it.third })).map { it.first }
}

/** Where Settings is: the list of groups (null), a group, or a section. */
internal sealed interface SettingsPlace {
    data object Index : SettingsPlace
    data class Group(val group: SettingsGroup) : SettingsPlace
    data class Section(val section: SettingsSection) : SettingsPlace
}

/** A place, as the key rememberSaveable keeps: "" for the list of groups,
 *  "group:<key>" for a group (a group's key may be a section's old name:
 *  "voice"; an old group key still lands: "group:rooms-and-devices" is
 *  Household), else a section's key. A section a [shared] screen hides is
 *  its group instead (a link to People on the kitchen tablet opens
 *  Household, without People). */
internal fun placeOf(key: String?, shared: Boolean = false): SettingsPlace {
    if (key.isNullOrEmpty()) return SettingsPlace.Index
    if (key.startsWith(GROUP_PLACE)) {
        return groupNamed(key.removePrefix(GROUP_PLACE))?.let { SettingsPlace.Group(it) } ?: SettingsPlace.Index
    }
    // A bare group key ("household", or the old "rooms-and-devices") opens
    // the group; a section's key or old key wins ("voice" is Voices).
    val s = SettingsSection.named(key)
        ?: return groupNamed(key)?.let { SettingsPlace.Group(it) } ?: SettingsPlace.Index
    return if (s.shownOn(shared)) SettingsPlace.Section(s) else SettingsPlace.Group(s.group)
}

private const val GROUP_PLACE = "group:"

/** One level out: a section → its group, a group → the list. */
internal fun SettingsPlace.up(): SettingsPlace? = when (this) {
    SettingsPlace.Index -> null
    is SettingsPlace.Group -> SettingsPlace.Index
    is SettingsPlace.Section -> SettingsPlace.Group(section.group)
}

internal val SettingsPlace.key: String
    get() = when (this) {
        SettingsPlace.Index -> ""
        is SettingsPlace.Group -> GROUP_PLACE + group.key
        is SettingsPlace.Section -> section.key
    }

@Composable
fun SettingsScreen(navigate: (Route) -> Unit) {
    // A section a link asked for (Home's rooms → Rooms, Home's problem rows
    // → Health, the grid's "edit the bar", Route.People → People): opened on
    // it, and taken, so coming back later starts as usual. A key Settings
    // does not know leaves it where it is.
    val shared = LocalSharedScreen.current
    val request = LocalSettingsTabRequest.current
    var at by rememberSaveable { mutableStateOf(placeOf(request.tab, shared).key) }
    var query by rememberSaveable { mutableStateOf("") }
    LaunchedEffect(request.tab) {
        placeOf(request.tab, shared).takeIf { it != SettingsPlace.Index }?.let { at = it.key }
        if (request.tab != null) request.take()
    }
    val place = placeOf(at, shared)
    BackHandler(enabled = place != SettingsPlace.Index) { at = place.up()?.key ?: "" }

    when (place) {
        SettingsPlace.Index -> SettingsIndex(query, { query = it }, shared, navigate, openGroup = { at = SettingsPlace.Group(it).key }) { at = it.key }
        is SettingsPlace.Group -> SettingsGroupList(place.group, shared, onBack = { at = "" }) { at = it.key }
        is SettingsPlace.Section -> Column(Modifier.fillMaxSize()) {
            BackRow(place.section.group.label) { at = SettingsPlace.Group(place.section.group).key }
            PageHeader(
                place.section.label,
                place.section.sub,
                modifier = Modifier.padding(start = 16.dp, top = 4.dp, end = 16.dp),
            )
            Spacer(Modifier.height(4.dp))
            Column(Modifier.weight(1f)) {
                when (place.section) {
                    SettingsSection.Rooms -> SatellitesScreen(embedded = true)
                    SettingsSection.People -> PeopleScreen(embedded = true)
                    SettingsSection.PhonesAndBrowsers -> ConnectionPanel()
                    SettingsSection.MusicMix -> MusicMixPanel()
                    SettingsSection.Printers -> PrintersPanel()
                    SettingsSection.PhoneCalendars -> PhoneCalendarsPanel()
                    SettingsSection.Calls -> CallsPanel(navigate)
                    SettingsSection.AdminOnPhone -> AdminPanel()
                    SettingsSection.AppLayout -> PhoneBarPanel()
                    SettingsSection.Voices -> VoicePanel()
                    SettingsSection.About -> AboutPanel(navigate)
                    SettingsSection.Health -> HealthPanel(navigate)
                    SettingsSection.Chat -> ChatSettingsPanel(navigate)
                    SettingsSection.KeepVoiceHistory -> KeepVoiceHistoryPanel()
                    else -> DashboardPanel(place.section)
                }
            }
        }
    }
}

/** "‹ Voice": one level out, a 48 dp target. */
@Composable
private fun BackRow(label: String, onBack: () -> Unit) {
    Row(
        Modifier
            .fillMaxWidth()
            .heightIn(min = 48.dp)
            .clickable(onClickLabel = "back to $label", onClick = onBack)
            .padding(horizontal = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = null, tint = Domovoi.colors.brand)
        Text(label, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg)
    }
}

/** A row of a list card: its title, a quiet line under it, a chevron. */
@Composable
private fun ListRow(title: String, sub: String?, icon: ImageVector?, onClick: () -> Unit) {
    Row(
        Modifier
            .fillMaxWidth()
            .heightIn(min = 56.dp)
            .clickable(onClick = onClick)
            .padding(horizontal = 16.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        if (icon != null) Icon(icon, contentDescription = null, tint = Domovoi.colors.fgMuted, modifier = Modifier.size(22.dp))
        Column(Modifier.weight(1f)) {
            Text(title, style = MaterialTheme.typography.titleSmall, color = Domovoi.colors.fg)
            if (sub != null) {
                Text(sub, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted, maxLines = 2)
            }
        }
        Icon(Icons.AutoMirrored.Filled.KeyboardArrowRight, contentDescription = null, tint = Domovoi.colors.fgMuted)
    }
}

/** The list of groups, with the search box above it. */
@Composable
private fun SettingsIndex(
    query: String,
    onQuery: (String) -> Unit,
    shared: Boolean,
    navigate: (Route) -> Unit,
    openGroup: (SettingsGroup) -> Unit,
    open: (SettingsSection) -> Unit,
) {
    val hits = searchSettings(query, shared)
    LazyColumn(
        Modifier.fillMaxSize(),
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item(key = "header") {
            PageHeader("Settings", "Everything Domovoi does, in groups. Search to jump straight to a setting.")
        }
        // Whose phone this is, and the admin state (the dashboard's sidebar
        // footer, 1.5.1).
        item(key = "who") { com.domovoi.app.ui.shell.ThisPhoneWho(navigate) }
        item(key = "search") {
            OutlinedTextField(
                value = query,
                onValueChange = onQuery,
                singleLine = true,
                placeholder = { Text("search settings · wake, voice history…") },
                leadingIcon = { Icon(Icons.Filled.Search, contentDescription = null) },
                modifier = Modifier.fillMaxWidth(),
            )
        }
        if (query.isNotBlank()) {
            item(key = "hits") {
                DomovoiCard(Modifier.fillMaxWidth(), padding = 0) {
                    if (hits.isEmpty()) {
                        Text(
                            "nothing matches “${query.trim()}”",
                            style = MaterialTheme.typography.bodyMedium,
                            color = Domovoi.colors.fgMuted,
                            modifier = Modifier.padding(16.dp),
                        )
                    }
                    hits.forEachIndexed { i, s ->
                        if (i > 0) HorizontalDivider(color = Domovoi.colors.borderSoft)
                        ListRow(s.label, s.group.label, null) { open(s) }
                    }
                }
            }
        } else {
            items(SettingsGroup.entries, key = { it.key }) { g ->
                DomovoiCard(Modifier.fillMaxWidth(), padding = 0) {
                    ListRow(g.label, sectionsOf(g, shared).joinToString(" · ") { it.label }, g.icon) { openGroup(g) }
                }
            }
        }
    }
}

/** One group's sections. */
@Composable
private fun SettingsGroupList(group: SettingsGroup, shared: Boolean, onBack: () -> Unit, open: (SettingsSection) -> Unit) {
    LazyColumn(
        Modifier.fillMaxSize(),
        contentPadding = PaddingValues(bottom = 16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        item(key = "back") { BackRow("all settings", onBack) }
        item(key = "title") {
            Text(
                group.label,
                style = MaterialTheme.typography.titleLarge,
                color = Domovoi.colors.fg,
                modifier = Modifier.padding(horizontal = 16.dp).semantics { heading() },
            )
        }
        item(key = "list") {
            DomovoiCard(Modifier.fillMaxWidth().padding(horizontal = 16.dp), padding = 0) {
                sectionsOf(group, shared).forEachIndexed { i, s ->
                    if (i > 0) HorizontalDivider(color = Domovoi.colors.borderSoft)
                    ListRow(s.label, s.sub, null) { open(s) }
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------
// A section only the dashboard changes — a signpost, not a panel. Changes
// there need the dashboard's admin session, which this app does not hold,
// so the section says so and opens the dashboard on the same section of
// the connected server.
// ---------------------------------------------------------------------------

@Composable
private fun DashboardPanel(section: SettingsSection) {
    val app = LocalApp.current
    val toast = LocalToast.current
    val context = LocalContext.current
    val serverUrl by app.prefs.serverUrl.collectAsState()
    val dashboardUrl = dashboardSettingsUrl(serverUrl, section.dashboard)

    LazyColumn(
        Modifier.fillMaxSize(),
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item {
            PanelCard("On the dashboard", "Changed on the Domovoi dashboard, not in this app.") {
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Text(
                        "${section.label} is changed on the Domovoi dashboard, where the admin signs in, " +
                            "so changes are handled properly. The dashboard runs at the same address " +
                            "this app is connected to.",
                        style = MaterialTheme.typography.bodyMedium,
                        color = Domovoi.colors.fgMuted,
                    )
                    Button(
                        enabled = dashboardUrl != null,
                        onClick = {
                            if (dashboardUrl != null && !openInBrowser(context, dashboardUrl)) {
                                toast("no browser found to open the dashboard")
                            }
                        },
                    ) {
                        Icon(
                            Icons.AutoMirrored.Filled.OpenInNew,
                            contentDescription = null,
                            modifier = Modifier.padding(end = 6.dp),
                        )
                        Text("Open on the dashboard")
                    }
                    if (dashboardUrl == null) {
                        Text(
                            "No server connected — add one under Phones & browsers first.",
                            style = MaterialTheme.typography.bodySmall,
                            color = Domovoi.colors.fgMuted,
                        )
                    } else {
                        Text(
                            dashboardUrl,
                            style = MaterialTheme.typography.labelSmall.copy(fontFamily = FontFamily.Monospace),
                            color = Domovoi.colors.fgFaint,
                        )
                    }
                }
            }
        }
    }
}

/** Hand a URL to whatever browser the system has; false when nothing can
 *  open it. Only for pages a browser loads on its own (the dashboard),
 *  never a device-tier API route (see ServerFileTransfer). */
internal fun openInBrowser(context: Context, url: String): Boolean =
    runCatching { context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url))) }.isSuccess

// ---------------------------------------------------------------------------
// About — pure frontend, no data fetch (settings.jsx AboutPanel). The app's
// version line (seven taps: developer options) and, while they are on, the
// developer options at the end (DeveloperOptionsSection.kt).
// ---------------------------------------------------------------------------

@Composable
private fun AboutPanel(navigate: (Route) -> Unit) {
    val developerOptions by LocalApp.current.developerOptions.on.collectAsState()
    val (admin, shared) = rememberServerAdmin()
    val fg = Domovoi.colors.fg
    val strong = SpanStyle(fontWeight = FontWeight.SemiBold, color = fg)

    LazyColumn(
        Modifier.fillMaxSize(),
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item {
            PanelCard(
                "About Domovoi",
                "The home computer system that just works.",
            ) {
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Text(
                        buildAnnotatedString {
                            withStyle(strong) { append("Domovoi") }
                            append(
                                " is named for the Slavic household guardian spirit — often a cat, " +
                                    "which is why one lives in the UI. The wake name you call it " +
                                    "by is configurable.",
                            )
                        },
                        style = MaterialTheme.typography.bodyMedium,
                        color = Domovoi.colors.fgMuted,
                    )
                    Text(
                        "A Pi in each room hears you, the Domovoi server does the thinking — " +
                            "speech-to-text, understanding, voice — and the answer plays back " +
                            "through that room's speakers.",
                        style = MaterialTheme.typography.bodyMedium,
                        color = Domovoi.colors.fgMuted,
                    )
                    Text(
                        buildAnnotatedString {
                            append("It's ")
                            withStyle(strong) { append("local-first") }
                            append(
                                ": speech, understanding, local voices, the music library, timers and " +
                                    "intercom all work with no internet. Only a few features (web search, " +
                                    "some plugins) need the network, and they degrade " +
                                    "gracefully instead of breaking.",
                            )
                        },
                        style = MaterialTheme.typography.bodyMedium,
                        color = Domovoi.colors.fgMuted,
                    )
                    AppVersionLine()
                    // With admin held here the server's card below says it;
                    // signed out the line names this phone's admin sign-in.
                    serverBuildLine(admin, shared)?.let {
                        Text(
                            it,
                            style = MaterialTheme.typography.labelSmall.copy(fontFamily = FontFamily.Monospace),
                            color = Domovoi.colors.fgFaint,
                        )
                    }
                    Button(onClick = { navigate(Route.Manual) }) {
                        Icon(
                            Icons.AutoMirrored.Filled.MenuBook,
                            contentDescription = null,
                            modifier = Modifier.padding(end = 6.dp),
                        )
                        Text("Open the user manual")
                    }
                }
            }
        }
        item { AskForHelpCard(navigate) }
        // The Domovoi server: install an update, restart (admin on this phone).
        if (serverAdminHeld(admin, shared)) item { ServerUpdateCard() }
        item { AboutAppUpdateCard() }
        item { ProblemReportsCard() }
        if (assistantIn64BitAppOnly()) item { AssistantIn64BitAppNote() }
        item { PrivacyCard() }
        item { LicencesCard() }
        if (developerOptions) item { DeveloperOptionsSection() }
    }
}
