package com.domovoi.app.ui.screens.settings

import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import com.domovoi.app.AppContainer
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.away.AwayEnroll
import com.domovoi.app.away.AwayHouseStatus
import com.domovoi.app.away.AwayPqState
import com.domovoi.app.away.AwayText
import com.domovoi.app.away.EnrollResult
import com.domovoi.app.away.HomeCheck
import com.domovoi.app.net.HouseholdLock
import com.domovoi.app.net.LocalSharedScreen
import com.domovoi.app.ui.components.ConfirmDialog
import com.domovoi.app.ui.theme.Domovoi
import kotlinx.coroutines.launch

/*
 * Chat from away, on the phone's side (1.5.0, away/): the offer right after
 * pairing, the switch in Settings → Chat & AI → Chat, and the status
 * re-check when the phone is home again after its away link went quiet
 * (AWAY-CHAT-WIRE §8 item 8). All of it runs on the home network only: the
 * house refuses the setup from anywhere else (`lan_only`).
 */

/** Why away chat can't be offered on this phone now, or null when it can. */
internal fun awayUnavailable(paired: Boolean, hasDeviceKey: Boolean, shared: Boolean, roomMode: Boolean): String? = when {
    roomMode -> "Not while this phone is a room."
    shared -> "Chat from away is for household members' phones, not shared screens."
    !paired -> "Pair this phone first."
    !hasDeviceKey -> "This phone is still registering with your house. Try again in a moment."
    else -> null
}

/** What the card says under its switch. [state]: the house's away link as
 *  last heard (the status read, else the enrolment's own answer): anything
 *  but `ready` is still coming up (core-0078 B1). [secondsLeft]: the house's
 *  countdown for that (core-0107), counted down here; null: it didn't say. */
internal fun awayCardLine(
    enrolled: Boolean,
    status: AwayHouseStatus?,
    note: String?,
    state: String? = status?.state,
    secondsLeft: Long? = null,
): String = when {
    status?.line != null && enrolled -> status.line!!
    // The house no longer has this phone (a re-check at home): said here
    // as the iPhone says it; Chat away says it needs setting up again.
    !enrolled && note == AwayText.SET_UP_AGAIN -> AwayText.NOT_SET_UP
    note != null -> note
    enrolled && AwayText.starting(state) -> AwayText.startingLine(secondsLeft)
    enrolled -> "On. Away from home, Chat reaches your house over Tor while it's open."
    else -> "Off."
}

/** Whether to offer away chat now (core-0092): at home with the house
 *  answering, on a household member's phone that holds its device key and
 *  isn't set up for away chat yet, and only while the house says away chat
 *  is on (`GET /api/away/status` house `on`; not `away_off` or
 *  `internet_off`, nor no answer). */
internal fun awayOfferShown(
    atHome: Boolean,
    shared: Boolean,
    roomMode: Boolean,
    hasKey: Boolean,
    enrolled: Boolean,
    house: String?,
    /** The house's own word that this phone is set up there (the status's
     *  `enrolled`): never offered then either. */
    houseEnrolled: Boolean = false,
): Boolean = atHome && !shared && !roomMode && hasKey && !enrolled && !houseEnrolled && house == "on"

/**
 * Whether a claim ("this is me", an approved ask, Settings' person) should
 * raise the offer at [server]: only when this phone isn't set up for away
 * chat there already ([enrolledHere]). A dev-core run saw it come back after
 * every claim on a phone already set up.
 */
internal fun awayOfferOnClaim(enrolledHere: Boolean): Boolean = !enrolledHere

/** What a pairing's or claim's offer does once the house has answered. */
internal enum class AwayOfferStep {
    /** Offer it ("Chat from away? Yes / Not now"). */
    Offer,

    /** Set up here already: nothing. */
    Nothing,

    /** The house has this phone set up, but the phone no longer holds its
     *  keys: no offer popped; Settings says it needs setting up again and
     *  the toast says where (Main, a follow-up of the dev-core run). */
    SetUpAgainInSettings,
}

internal fun awayOfferStep(enrolledHere: Boolean, houseEnrolled: Boolean): AwayOfferStep = when {
    enrolledHere -> AwayOfferStep.Nothing
    houseEnrolled -> AwayOfferStep.SetUpAgainInSettings
    else -> AwayOfferStep.Offer
}

/** The toast for [AwayOfferStep.SetUpAgainInSettings]. */
internal const val AWAY_SET_UP_AGAIN_IN_SETTINGS =
    "Chat from away needs setting up again on this phone: Settings → Chat & AI → Chat."

/** How often the card re-reads the status while the house's away link is
 *  still coming up. */
internal const val AWAY_STATUS_POLL_MS = 10_000L

/** At most this many reads in one go (about five minutes). */
private const val AWAY_STATUS_POLLS = 30

/** The at-home key check (R7-TOR-1 §4): a check that couldn't be made is
 *  tried again after this long, at most [AWAY_KEY_CHECK_TRIES] times. */
private const val AWAY_KEY_CHECK_RETRY_MS = 60_000L
private const val AWAY_KEY_CHECK_TRIES = 5

/** Servers whose away keys this run of the app has checked at home. */
private val awayKeysChecked: MutableSet<String> = java.util.Collections.synchronizedSet(mutableSetOf())

/** A status read's state, kept for Chat away too, and its countdown
 *  (`seconds_left`, core-0107; none clears it). No answer changes nothing. */
private fun noteStatus(app: AppContainer, server: String, st: AwayHouseStatus?) {
    st ?: return
    if (st.enrolled && st.state != null) app.prefs.setAwayState(server, st.state)
    app.away.noteSecondsLeft(st.secondsLeft.takeIf { st.enrolled && AwayText.starting(st.state) })
}

/** Set away chat up for the active server, now, on the home network. */
internal suspend fun enrollAway(app: AppContainer): EnrollResult {
    val server = app.prefs.serverUrl.value
    val r = AwayEnroll.enroll(app.awayHttp(), app.prefs, server, app.awayTrust(server))
    // A house still starting set nothing up: the offer stays open for later.
    if (!(r is EnrollResult.Refused && r.houseStarting)) app.prefs.setAwayOffered(server, true)
    if (r is EnrollResult.Ok) app.away.noteSecondsLeft(r.secondsLeft.takeIf { AwayText.starting(r.enrolment.state) })
    return r
}

/** The card's line while a setup is in flight, or null when none is. */
internal fun awayEnrollingLine(enrolling: Boolean): String? = if (enrolling) AwayText.ENROLLING else null

/** The toast for a setup. */
internal fun enrollToast(r: EnrollResult): String = when (r) {
    is EnrollResult.Ok -> "chat from away is on"
    is EnrollResult.Refused -> r.line
}

/** Whether a setup's answer calls for the Try again offer: the house had
 *  enrolled keys that weren't this phone's, and they were removed. */
internal fun enrollOffersRetry(r: EnrollResult): Boolean = enrollRetryBody(r) != null

/** The words of the Try again offer, or null when none is offered: keys that
 *  weren't this phone's were removed ([AwayText.NOT_SAFE]), or the house is
 *  still starting (R8-DAC2-1: 503 `starting`, nothing was kept or broken, the
 *  house is just not ready: [AwayText.HOUSE_STARTING_RETRY]). */
internal fun enrollRetryBody(r: EnrollResult): String? = when {
    r !is EnrollResult.Refused -> null
    r.retry -> AwayText.NOT_SAFE
    r.houseStarting -> AwayText.HOUSE_STARTING_RETRY
    else -> null
}

/** The Try again offer after an unsafe setup ([AwayText.NOT_SAFE]). */
@Composable
private fun AwayRetryDialog(body: String, onRetry: () -> Unit, onDismiss: () -> Unit) {
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = Domovoi.colors.raised,
        title = { Text("Chat from away", style = MaterialTheme.typography.titleMedium) },
        text = { Text(body, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgMuted) },
        confirmButton = { TextButton(onClick = onRetry) { Text("Try again") } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Not now") } },
    )
}

/** Settings → Chat & AI → Chat: the "Chat from away" card. */
@Composable
internal fun AwayChatCard() {
    val app = LocalApp.current
    val toast = LocalToast.current
    val scope = rememberCoroutineScope()
    val server by app.prefs.serverUrl.collectAsState()
    val token by app.prefs.deviceToken.collectAsState()
    val keysTick by app.prefs.deviceKeysChanged.collectAsState()
    val awayTick by app.prefs.awayChanged.collectAsState()
    val notes by app.prefs.awayNotes.collectAsState()
    val pqStates by app.prefs.awayPqStates.collectAsState()
    val pins by app.prefs.awayPins.collectAsState()
    val shared = LocalSharedScreen.current
    val enrolled = remember(server, awayTick) { app.prefs.holdsAway(server) }
    val hasKey = remember(server, keysTick) { app.prefs.holdsDeviceKey(server) }
    val blocked = awayUnavailable(!token.isNullOrBlank(), hasKey, shared, HouseholdLock.roomModeActive)
    var status by remember(server) { mutableStateOf<AwayHouseStatus?>(null) }
    var busy by remember { mutableStateOf(false) }
    // Only while the enrolment request itself is in flight (not for turning off).
    var enrolling by remember { mutableStateOf(false) }
    var askOff by remember { mutableStateOf(false) }
    var offerRetry by remember { mutableStateOf<String?>(null) }
    // The enrolment's own state until the house has been asked (B1: the
    // first "starting" window shows from the enrol answer).
    val keptState = remember(server, awayTick) { app.prefs.awayEnrolmentFor(server)?.state }
    val readyAt by app.away.readyAt.collectAsState()
    val secondsLeft = com.domovoi.app.ui.screens.chat.awaySecondsLeft(readyAt)
    LaunchedEffect(server, awayTick) {
        if (!enrolled) return@LaunchedEffect
        // While it is still coming up, ask again now and then, so the line
        // turns to "On" by itself; the state is kept for Chat away too.
        while (true) {
            val st = AwayEnroll.status(app.awayHttp())
            status = st
            noteStatus(app, server, st)
            if (st == null || !AwayText.starting(st.state)) break
            kotlinx.coroutines.delay(AWAY_STATUS_POLL_MS)
        }
    }
    PanelCard(
        "Chat from away",
        "Chat with your house when you're away from home: the same chats, over Tor, only while Chat is open. " +
            "Set up here on your home network.",
    ) {
        Row(
            Modifier.fillMaxWidth().toggleable(value = enrolled, enabled = !busy && (blocked == null || enrolled), role = Role.Switch) { on ->
                if (!on) {
                    askOff = true
                    return@toggleable
                }
                busy = true
                enrolling = true
                scope.launch {
                    val r = try { enrollAway(app) } finally { enrolling = false }
                    busy = false
                    toast(enrollToast(r))
                    offerRetry = enrollRetryBody(r)
                }
            },
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Switch(checked = enrolled, onCheckedChange = null, enabled = !busy && (blocked == null || enrolled))
            Text(if (busy) "…" else if (enrolled) "on" else "off", style = MaterialTheme.typography.labelLarge,
                color = Domovoi.colors.fg, modifier = Modifier.padding(start = 10.dp))
        }
        Text(
            awayEnrollingLine(enrolling) ?: blocked?.takeIf { !enrolled } ?: awayCardLine(
                enrolled, status, notes[com.domovoi.app.data.ServerCredentials.normalize(server)],
                state = status?.state ?: keptState, secondsLeft = secondsLeft,
            ),
            style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted, modifier = Modifier.padding(top = 6.dp),
        )
        // One DAC2 line, by state; nothing while nothing is known.
        if (enrolled) {
            val key = com.domovoi.app.data.ServerCredentials.normalize(server)
            val pqState = AwayPqState.fromKey(pqStates[key])
            AwayText.pqLine(key in pins, pqState)?.let {
                Text(it, style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted, modifier = Modifier.padding(top = 4.dp))
            }
        }
    }
    offerRetry?.let { retryBody ->
        AwayRetryDialog(
            body = retryBody,
            onRetry = {
                offerRetry = null
                busy = true
                enrolling = true
                scope.launch {
                    val r = try { enrollAway(app) } finally { enrolling = false }
                    busy = false
                    toast(enrollToast(r))
                    offerRetry = enrollRetryBody(r)
                }
            },
            onDismiss = { offerRetry = null },
        )
    }
    if (askOff) {
        ConfirmDialog(
            title = "turn off chat from away",
            body = "This phone stops reaching your house from away, and its keys for it are deleted. You can turn it on again here, at home.",
            confirmLabel = "turn off",
            destructive = true,
            onConfirm = {
                askOff = false
                busy = true
                scope.launch {
                    val told = AwayEnroll.unenroll(app.awayHttp(), app.prefs, server)
                    busy = false
                    toast(if (told) "chat from away is off" else "chat from away is off on this phone; your house will drop it when it next hears from it")
                }
            },
            onDismiss = { askOff = false },
        )
    }
}

/**
 * The shell's part, at home with the server answering: the offer right
 * after pairing and when someone claims this phone as theirs (core-0092:
 * "this is me", the person picked in Settings), once each time, and only
 * while the house says away chat is on there ([awayOfferShown]); and the
 * status re-check after the away link went quiet (§8 item 8: enrolled:false
 * means "needs setting up again at home", and the offer comes back). "Not
 * now" leaves the Settings switch as the way in.
 */
@Composable
internal fun AwayHomeHost(atHome: Boolean) {
    val app = LocalApp.current
    val toast = LocalToast.current
    val scope = rememberCoroutineScope()
    val server by app.prefs.serverUrl.collectAsState()
    val offer by app.awayOffer.collectAsState()
    val recheck by app.prefs.awayRecheck.collectAsState()
    val keysTick by app.prefs.deviceKeysChanged.collectAsState()
    val awayTick by app.prefs.awayChanged.collectAsState()
    val shared = LocalSharedScreen.current
    var again by remember { mutableStateOf<String?>(null) }
    var offerRetry by remember { mutableStateOf<String?>(null) }
    val clean = com.domovoi.app.data.ServerCredentials.normalize(server)
    // R7-TOR-1 §4: once a run, at home, what the house holds for this
    // phone, signed by the identity it pinned. Keys that aren't its own are
    // removed and away chat is set up again; an answer that can't be
    // checked (unsigned, or not holding up) is asked again later and is
    // never a reason to enrol again. Keyed on the server only: the wipe and
    // the new enrolment must not cancel it halfway.
    // The house's own version, for the check below (null: unknown).
    val houseVersion = com.domovoi.app.net.LocalCapabilities.current.serverVersion
    // Capabilities not loaded yet: the version says nothing, so the check
    // decides nothing that depends on it, and runs again once they land.
    val capsLoaded = com.domovoi.app.net.LocalCapabilitiesLoaded.current
    LaunchedEffect(clean, atHome, capsLoaded) {
        if (!atHome || clean.isBlank() || clean in awayKeysChecked || !app.prefs.holdsAway(clean)) return@LaunchedEffect
        repeat(AWAY_KEY_CHECK_TRIES) {
            if (!app.prefs.holdsAway(clean) || app.prefs.serverUrl.value.let(com.domovoi.app.data.ServerCredentials::normalize) != clean) {
                return@LaunchedEffect
            }
            when (val r = AwayEnroll.checkAtHome(app.awayHttp(), app.prefs, clean, app.awayTrust(clean), enrolAgain = { enrollAway(app) }, houseVersion = houseVersion, versionPending = !capsLoaded)) {
                is HomeCheck.Fine -> {
                    awayKeysChecked += clean
                    // Calls from away (1.6.0): whether the house's signed status says it can carry them.
                    app.calls.noteHouseCalls(clean, r.houseCalls)
                    return@LaunchedEffect
                }
                is HomeCheck.SetUpAgain -> {
                    awayKeysChecked += clean
                    val res = r.result
                    toast(if (res is EnrollResult.Ok) AwayText.SET_UP_AGAIN_DONE else enrollToast(res))
                    offerRetry = enrollRetryBody(res)
                    return@LaunchedEffect
                }
                is HomeCheck.NotChecked ->
                    // Waiting for the capabilities: this effect starts again when they land.
                    if (r.code == AwayEnroll.VERSION_PENDING) return@LaunchedEffect
                    else kotlinx.coroutines.delay(AWAY_KEY_CHECK_RETRY_MS)
                // A pinned DAC2 house that answers only DAC1: said, with no
                // way around it here; asked again later in case it was updated.
                is HomeCheck.PinBroken -> {
                    kotlinx.coroutines.delay(AWAY_KEY_CHECK_RETRY_MS)
                }
            }
        }
    }
    offerRetry?.let { retryBody ->
        AwayRetryDialog(
            body = retryBody,
            onRetry = {
                offerRetry = null
                scope.launch {
                    val r = enrollAway(app)
                    toast(enrollToast(r))
                    offerRetry = enrollRetryBody(r)
                }
            },
            onDismiss = { offerRetry = null },
        )
    }
    // Back home after a quiet away link: what the house says now.
    LaunchedEffect(clean, atHome, clean in recheck) {
        if (!atHome || clean !in recheck || clean.isBlank()) return@LaunchedEffect
        val st = AwayEnroll.status(app.awayHttp()) ?: return@LaunchedEffect
        // Unsigned: never a reason to wipe keys or the pin (R8-ANDROID-FIXES-3).
        AwayEnroll.applyRecheck(app.prefs, clean, st, app.prefs.holdsAway(clean))
    }
    val asking = (offer?.let { com.domovoi.app.data.ServerCredentials.normalize(it) } ?: again)?.takeIf { it == clean }
    val hasKey = remember(clean, keysTick) { app.prefs.holdsDeviceKey(clean) }
    val enrolled = remember(clean, awayTick) { app.prefs.holdsAway(clean) }
    // Set up while the house's away link was still coming up: while home,
    // ask now and then until it says ready, so Chat away doesn't keep
    // saying "getting ready" about a house that is ready by now (B1).
    val keptState = remember(clean, awayTick) { app.prefs.awayEnrolmentFor(clean)?.state }
    LaunchedEffect(clean, atHome, AwayText.starting(keptState)) {
        if (!atHome || !AwayText.starting(keptState)) return@LaunchedEffect
        repeat(AWAY_STATUS_POLLS) {
            val st = AwayEnroll.status(app.awayHttp())
            noteStatus(app, clean, st)
            if (st != null && !AwayText.starting(st.state)) return@LaunchedEffect
            kotlinx.coroutines.delay(AWAY_STATUS_POLL_MS)
        }
    }
    // The house's answer for this offer (null until it is in, or none).
    var house by remember(asking) { mutableStateOf<String?>(null) }
    var houseEnrolled by remember(asking) { mutableStateOf(false) }
    LaunchedEffect(asking, atHome, hasKey) {
        if (asking == null || !atHome || !hasKey) return@LaunchedEffect
        val st = AwayEnroll.status(app.awayHttp())
        // Set up there already, as the house says: nothing to offer (only
        // for a pairing or a claim; a re-check is what it says it is).
        houseEnrolled = st?.enrolled == true && again == null
        house = st?.house
        android.util.Log.i("AwayChat", "offer for a ${if (again != null) "re-check" else "pairing or claim"}: house ${house ?: "no answer"}")
    }
    val dismiss = {
        app.awayOffer.value = null
        again = null
        app.prefs.setAwayOffered(clean, true)
    }
    // Set up already (on the switch meanwhile): nothing to offer. Nor when
    // the house has away chat off, or its internet setting doesn't allow it
    // (no misleading offer); the next pairing or claim asks again.
    LaunchedEffect(asking, enrolled, house, houseEnrolled) {
        if (asking == null) return@LaunchedEffect
        when (awayOfferStep(enrolled, houseEnrolled)) {
            AwayOfferStep.Nothing -> { dismiss(); return@LaunchedEffect }
            AwayOfferStep.SetUpAgainInSettings -> {
                dismiss()
                app.prefs.setAwayNote(clean, AwayText.SET_UP_AGAIN)
                toast(AWAY_SET_UP_AGAIN_IN_SETTINGS)
                return@LaunchedEffect
            }
            AwayOfferStep.Offer -> Unit
        }
        if (house != null && house != "on") { app.awayOffer.value = null; again = null }
    }
    if (asking != null && awayOfferShown(atHome, shared, HouseholdLock.roomModeActive, hasKey, enrolled, house, houseEnrolled)) {
        AlertDialog(
            onDismissRequest = dismiss,
            // A tap beside it isn't an answer: only Yes / Not now (or back)
            // close it, so it can't vanish unseen while the screen settles.
            properties = androidx.compose.ui.window.DialogProperties(dismissOnClickOutside = false),
            containerColor = Domovoi.colors.raised,
            title = { Text("Chat from away", style = MaterialTheme.typography.titleMedium) },
            text = {
                Text(
                    (if (again != null) AwayText.NOT_SET_UP + " " else "") + AwayText.OFFER,
                    style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgMuted,
                )
            },
            confirmButton = {
                TextButton(onClick = {
                    dismiss()
                    scope.launch {
                        val r = enrollAway(app)
                        toast(enrollToast(r))
                        offerRetry = enrollRetryBody(r)
                    }
                }) { Text("Yes") }
            },
            dismissButton = { TextButton(onClick = dismiss) { Text("Not now") } },
        )
    }
}
