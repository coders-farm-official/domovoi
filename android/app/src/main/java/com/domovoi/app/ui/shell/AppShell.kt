package com.domovoi.app.ui.shell

import android.os.SystemClock
import android.util.Log
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.ime
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBars
import androidx.compose.foundation.layout.statusBars
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.layout.widthIn
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CloudOff
import androidx.compose.material.icons.filled.DarkMode
import androidx.compose.material.icons.filled.Dns
import androidx.compose.material.icons.filled.LightMode
import androidx.compose.material3.Badge
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.BadgedBox
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationBarItemDefaults
import androidx.compose.material3.NavigationRail
import androidx.compose.material3.NavigationRailItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.adaptive.currentWindowAdaptiveInfo
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import androidx.window.core.layout.WindowWidthSizeClass
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.alerts.CHAT_ROUTE
import com.domovoi.app.alerts.CONTAINERS_ROUTE
import com.domovoi.app.alerts.IncidentAlerts
import com.domovoi.app.friendhouses.FRIEND_HOUSES_ROUTE
import com.domovoi.app.data.ServerCredentials
import com.domovoi.app.net.IdentityGate
import com.domovoi.app.net.IdentityVerdict
import com.domovoi.app.net.LocalSharedScreen
import com.domovoi.app.net.canRegister
import com.domovoi.app.net.isSharedScreen
import com.domovoi.app.net.registerDevice
import com.domovoi.app.net.LocalCapabilities
import com.domovoi.app.net.dropsStations
import com.domovoi.app.net.manifestFor
import com.domovoi.app.net.rememberCapabilities
import com.domovoi.app.ui.components.DomovoiGlyph
import com.domovoi.app.ui.components.StatusDot
import com.domovoi.app.ui.components.Tone
import com.domovoi.app.ui.screens.ScreenRouter
import com.domovoi.app.ui.screens.local.LocalSourceChoices
import com.domovoi.app.ui.screens.local.SourceChoices
import com.domovoi.app.ui.screens.settings.LocalSettingsButton
import com.domovoi.app.ui.screens.settings.LocalSettingsScreen
import com.domovoi.app.ui.screens.settings.PairingScreen
import com.domovoi.app.player.playFailureText
import com.domovoi.app.ui.shell.player.DockedPlayer
import com.domovoi.app.ui.theme.Domovoi
import com.domovoi.app.ui.theme.ThemeMode
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

@Composable
fun AppShell() {
    val app = LocalApp.current
    val serverUrl by app.prefs.serverUrl.collectAsState()
    val connected by app.bus.connected.collectAsState()
    val pairingRequired by app.api.pairingRequired.collectAsState()
    val preferLocal by app.prefs.preferLocal.collectAsState()
    val workspaceState = rememberSaveableStateHolder()
    // The connection dialog lives here, above both shells: picking a side,
    // or the server dropping out of reach, swaps the shell underneath it,
    // and a dialog owned by a shell would vanish mid-use with it.
    var showConnection by rememberSaveable { mutableStateOf(false) }

    // A saved server that has not answered for the grace period drops the
    // app back to local media (see shellMode); an answer brings the
    // workspace straight back. The live socket being down is not enough on
    // its own — an unpaired phone's socket is refused by a server that is
    // right there — so while it is down the server is asked directly, and
    // any HTTP answer counts. Reset per server, so a switch gets a fresh
    // grace period rather than inheriting the old server's verdict.
    //
    // Only while the app is on screen ([Reachability]): a spell in the
    // background — frozen behind the system folder picker, say — used to
    // count against the grace by the wall clock, so one failed probe on the
    // way back (a stale connection after the thaw) dropped a phone sitting
    // next to a healthy server to local media. Asking now stops when the app
    // leaves the screen and starts again, with a fresh probe, when it
    // returns; a probe that straddles the trip is dropped with its coroutine.
    val reach = remember(serverUrl) { Reachability() }
    var unreachable by remember(serverUrl) { mutableStateOf(false) }
    // Until the server has answered once (opening the app, or a switch of
    // server), the workspace is not shown: a plain Connecting screen, then
    // the phone's own media with a "Looking for" line (shellMode). After
    // that, a stretch on screen that goes LOOKING_AFTER_MS unanswered covers
    // the workspace's spinning pages until an answer or the grace's verdict
    // (coversWorkspace). Neither is reset by a trip to the background: only
    // an answer clears "looking".
    var answeredOnce by remember(serverUrl) { mutableStateOf(false) }
    var looking by remember(serverUrl) { mutableStateOf(false) }
    val shellLifecycle = LocalLifecycleOwner.current.lifecycle
    // Home in reach (each return to the app): the calls state and the rooms
    // are read again, never kept for the life of the process.
    LaunchedEffect(serverUrl, connected, shellLifecycle) {
        if (serverUrl.isBlank() || !connected) return@LaunchedEffect
        shellLifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) { app.calls.homeSeen() }
    }
    LaunchedEffect(serverUrl, connected, shellLifecycle) {
        if (serverUrl.isBlank() || connected) {
            reach.connected()
            unreachable = false
            looking = false
            if (connected) answeredOnce = true
            return@LaunchedEffect
        }
        shellLifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            var answeredThisStretch = false
            launch {
                delay(LOOKING_AFTER_MS)
                if (!answeredThisStretch) looking = true
            }
            askWhileOnScreen(
                reach,
                probe = { app.api.answers() },
                clock = SystemClock::elapsedRealtime,
                onAnswer = {
                    answeredThisStretch = true
                    answeredOnce = true
                    looking = false
                },
            ) { now ->
                if (now != unreachable) {
                    Log.i(
                        "AppShell",
                        if (now) "server out of reach after ${UNREACHABLE_GRACE_MS / 1000} s of asking on screen; local media"
                        else "server answered again; workspace",
                    )
                    unreachable = now
                }
            }
        }
    }

    // Toast host — bottom-center, auto-dismiss 2.4s, like the web useToast().
    val toasts = remember { mutableStateListOf<Pair<Long, String>>() }
    val toast: (String) -> Unit = { msg ->
        val id = System.nanoTime()
        toasts.add(id to msg)
    }
    LaunchedEffect(toasts.size) {
        if (toasts.isNotEmpty()) {
            delay(2400)
            if (toasts.isNotEmpty()) toasts.removeAt(0)
        }
    }

    // Whether the active server has been claimed (UnclaimedServer.kt): the
    // open status read, asked when the server is picked, when its socket
    // comes or goes, every time the app comes back on screen (the owner
    // claimed it in a browser and switched back), and on "Check again".
    // Once claimed it is not asked again for that server. A read that
    // fails keeps what was known: a doubtful answer never blocks the house.
    var setupComplete by remember(serverUrl) { mutableStateOf<Boolean?>(null) }
    var claimChecks by remember(serverUrl) { mutableIntStateOf(0) }
    // Set by "Check again" and spent by the read it starts: only that read
    // may say "still not set up" (a later resume or socket change is quiet).
    var askedByButton by remember(serverUrl) { mutableStateOf(false) }
    var checkingClaim by remember(serverUrl) { mutableStateOf(false) }
    LaunchedEffect(serverUrl, connected, unreachable, claimChecks, shellLifecycle) {
        if (serverUrl.isBlank() || unreachable || setupComplete == true) return@LaunchedEffect
        shellLifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            if (setupComplete == true) return@repeatOnLifecycle
            checkingClaim = true
            val read = try {
                setupCompleteOf(app.api.getUntracked("/api/auth/status"))
            } catch (e: CancellationException) {
                checkingClaim = false
                throw e
            } catch (e: Exception) {
                null
            }
            checkingClaim = false
            if (read != null) setupComplete = read
            val fromButton = askedByButton
            askedByButton = false
            if (saysStillUnclaimed(fromButton, read)) toast(UNCLAIMED_STILL)
        }
    }
    val unclaimed = showsUnclaimed(serverUrl, setupComplete)

    // "Out of reach" has three faces: nothing answered; something answered
    // at the saved address that is NOT the Domovoi this phone paired with —
    // its identity failed the proof, so no request with the token was sent
    // to it (net/IdentityGate.kt, A6-03); or the web backend answered but
    // its core did not, so the proof could not be taken and the token is
    // held until it can — not an impostor, never a reason to forget the
    // server. The connection dialog and the local shell's banner both say
    // which (ShellMode.kt, ServerChoice).
    val identity by app.identity.status.collectAsState()
    val activeVerdict = identity?.takeIf { it.base == IdentityGate.pinKey(serverUrl) }?.verdict
    val notOurs = activeVerdict is IdentityVerdict.Mismatch || activeVerdict is IdentityVerdict.Unproven
    val coreDown = activeVerdict is IdentityVerdict.Unavailable
    val identityChanged = activeVerdict is IdentityVerdict.Mismatch

    // The server answered but will not take this phone's token: it refused
    // it, or asked the phone to wait after wrong ones (net/TokenHealth.kt).
    // One card instead of "offline" and a page of errors (ShellMode.kt
    // tokenTrouble); the wait counts down on screen.
    val rejectedTokens by app.prefs.rejectedTokens.collectAsState()
    val waits by app.tokenHealth.waits.collectAsState()
    val activeToken by app.prefs.deviceToken.collectAsState()
    val waitUntil = waits[ServerCredentials.normalize(serverUrl)]
    var clockNow by remember { mutableLongStateOf(app.tokenHealth.clock()) }
    LaunchedEffect(waitUntil) {
        clockNow = app.tokenHealth.clock()
        while (waitUntil != null && clockNow < waitUntil) {
            delay(1000)
            clockNow = app.tokenHealth.clock()
        }
    }
    val trouble = tokenTrouble(
        serverUrl = serverUrl,
        paired = !activeToken.isNullOrBlank(),
        rejected = ServerCredentials.normalize(serverUrl) in rejectedTokens,
        waitMs = waitUntil?.let { it - clockNow } ?: 0L,
        identityChanged = identityChanged,
    )
    val choice = serverChoice(
        serverUrl = serverUrl,
        label = if (serverUrl.isBlank()) "" else app.prefs.serverLabel(),
        unreachable = unreachable,
        notOurs = notOurs,
        coreDown = coreDown,
        pairingRequired = pairingRequired || trouble is TokenTrouble.NotRecognised,
        looking = looking,
    )
    // Out of reach: a cast to one of its rooms is let go on this phone
    // (PlayerController.serverOutOfReach), so the mini player stops saying
    // "casting" with controls that could reach nothing.
    LaunchedEffect(unreachable) {
        if (unreachable) {
            app.player.serverOutOfReach()
            // Listening along is home-network only: its stream is a LAN address.
            app.listenAlong.drop()
        }
    }
    // Listening along's sentences (the house's own): a stop, an ending, a
    // refused control from the notification.
    LaunchedEffect(app.listenAlong) { app.listenAlong.notices.collect { toast(it) } }
    LaunchedEffect(app.listenAlong) { app.listenNotices.collect { toast(it) } }
    // A song that won't play says so (most often one from home, away).
    val homeOutOfReach by rememberUpdatedState(unreachable || looking)
    LaunchedEffect(app.player) {
        app.player.playFailures.collect { toast(playFailureText(it, homeOutOfReach)) }
    }
    LaunchedEffect(app.player) { app.player.roomNotes.collect { toast(it) } }
    // Forgetting the active server (Settings, or the server list) leaves
    // the app with none and asks for the list: open the connection dialog.
    // It is owned here, above both shells, so it survives the shell swap
    // the forget itself causes (the workspace drops to local media).
    val pendingRoute by app.pendingRoute.collectAsState()
    LaunchedEffect(pendingRoute) {
        if (pendingRoute == "picker") {
            showConnection = true
            app.pendingRoute.value = null
        }
    }

    CompositionLocalProvider(
        LocalToast provides toast,
        LocalServerChoice provides choice,
        LocalOpenConnection provides { showConnection = true },
    ) {
        if (showConnection) ConnectionDialog(onDismiss = { showConnection = false })
        HeldAnnouncementNotice()
        Box(Modifier.fillMaxSize().background(Domovoi.colors.canvas)) {
            val mode = shellMode(
                serverUrl, unreachable, pairingRequired, preferLocal, identityChanged, trouble != null,
                answeredOnce = answeredOnce, looking = looking,
            )
            // Each mode in a group of its own, keyed by the mode: a flip
            // (Looking to out of reach on a cold launch with a saved
            // server) always makes fresh groups, and the offline shell can
            // never read slots the workspace's tree wrote (1.5.x crash: a
            // lambda from Chat's camera capture met the shell's
            // rememberSaveable).
            key(mode) {
                when (mode) {
                    ShellMode.Local -> OfflineShell(choice, activeVerdict)
                    ShellMode.Connecting -> ConnectingScreen(choice.title())
                    // Kept in a saveable slot so a trip through local media
                    // (server out of reach) returns to the same screen.
                    ShellMode.Workspace -> workspaceState.SaveableStateProvider(serverUrl) {
                        ShellContent(trouble, unclaimed, checkingClaim, onCheckAgain = {
                            askedByButton = true
                            claimChecks += 1
                        })
                    }
                }
            }
            if (coversWorkspace(mode, answeredOnce, looking, unreachable)) LookingCover(choice.title())
            // Claim approval (1.5.0): "A phone wants to be Sam's too. Is it
            // yours?" on whatever screen is open, for Sam's own phone.
            if (mode == ShellMode.Workspace) {
                com.domovoi.app.ui.screens.people.ClaimApprovalHost(
                    Modifier.align(Alignment.TopCenter).statusBarsPadding().padding(top = 8.dp),
                )
            }
            // The phone stopped being someone's: nothing can be touched or
            // opened until every screen and cache is rebuilt (core-0133).
            val refreshing by app.identityRefresh.collectAsState()
            refreshing?.let { IdentityRefreshCover(it) }
            // Toasts overlay. This Column is a SIBLING of the shells, so the
            // shells' own consumption of WindowInsets.ime cannot reach it —
            // without imePadding() here a "saved" or "save failed" message
            // renders 252px up a 2400px screen, i.e. squarely behind the
            // keyboard, and auto-dismisses after 2.4s unseen. Which is exactly
            // the message you need while typing. The root Box consumes
            // nothing, so this is a single consumption and cannot double-count
            // with BottomChrome.
            Column(
                Modifier.align(Alignment.BottomCenter).imePadding().padding(bottom = 96.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                toasts.forEach { (id, msg) ->
                    Surface(
                        shape = RoundedCornerShape(999.dp),
                        color = Domovoi.colors.raised,
                        shadowElevation = 6.dp,
                        border = androidx.compose.foundation.BorderStroke(1.dp, Domovoi.colors.border),
                    ) {
                        Row(
                            Modifier.padding(horizontal = 14.dp, vertical = 8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            Box(Modifier.size(7.dp).background(Domovoi.colors.brand, CircleShape))
                            Text(msg, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg)
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun ShellContent(
    trouble: TokenTrouble?,
    unclaimed: Boolean = false,
    checkingClaim: Boolean = false,
    onCheckAgain: () -> Unit = {},
) {
    val app = LocalApp.current
    // Nobody has claimed this Domovoi yet: one screen that says to claim it
    // on the dashboard, before anything else (UnclaimedServer.kt).
    if (unclaimed) {
        UnclaimedServerScreen(checking = checkingClaim, onCheckAgain = onCheckAgain)
        return
    }
    // The server will not take the token this phone holds (refused, or a
    // wait after wrong ones): one card, with pair again, and no panel behind
    // it asking the server for anything (TokenTroubleScreen.kt).
    if (trouble != null) {
        TokenTroubleScreen(trouble)
        return
    }
    // Refused for want of the household token: the phone goes to the pairing
    // screen rather than showing empty panels it cannot load (FE-2 / the
    // device tier). Pairing clears the flag and the shell comes back.
    val pairingRequired by app.api.pairingRequired.collectAsState()
    val deviceToken by app.prefs.deviceToken.collectAsState()
    var pairingDismissed by remember(deviceToken) { mutableStateOf(false) }
    if (pairingRequired && !pairingDismissed) {
        PairingScreen(
            onDone = { pairingDismissed = false },
            onSkip = { pairingDismissed = true },
        )
        return
    }
    var route by rememberSaveable { mutableStateOf(StartRoute) }
    // Which side of the "your device" switch each page last showed, for
    // this server, across routes, rotation and a trip through local media.
    val sourceChoices = rememberSaveable(saver = SourceChoices.Saver) { SourceChoices() }
    val backStack = remember { mutableStateListOf<Route>() }
    val go: (Route) -> Unit = { r ->
        if (r != route) {
            backStack.add(route)
            route = r
        }
    }
    // A Settings tab asked for by a link (Home's rooms → Satellites, the
    // grid's "edit the bar"): Settings opens on it and takes it, as the
    // web's openSettingsTab does through sessionStorage.
    var settingsTab by rememberSaveable { mutableStateOf<String?>(null) }
    val openSettingsTab: (String) -> Unit = { tab ->
        settingsTab = tab
        go(Route.Settings)
    }
    val settingsRequest = remember(settingsTab) { SettingsTabRequest(settingsTab) { settingsTab = null } }
    // A route that is a Settings tab (Satellites, People, Containers) opens
    // Settings on it: a bar saved with People still opens People there.
    val navigate: (Route) -> Unit = { r ->
        val tab = settingsTabFor(r)
        if (tab != null) openSettingsTab(tab) else go(r)
    }
    BackHandler(enabled = backStack.isNotEmpty()) {
        route = backStack.removeAt(backStack.lastIndex)
    }
    // A screen asked for from outside the UI: a timer or reminder alert's
    // tap lands on Home, where the timers and their "done" lines are; a
    // container incident's on the Containers screen.
    // Capability manifest — fetched at connect, refreshed when the WS
    // comes (back) up. Absence of the endpoint ⇒ EMPTY ⇒ gated screens
    // stay hidden (design §8). Only the ACTIVE server's own manifest
    // counts (manifestFor): after a server switch it is EMPTY until the new
    // one's loads, never the previous server's. Friend Houses rides on it:
    // shown only while GET /api/friend-houses says it is on, on THIS server
    // (friendhouses/FriendHouses.kt FhGateState.shownFor).
    val activeServer by app.prefs.serverUrl.collectAsState()
    val capsState = rememberCapabilities()
    val fhGate by app.friendHouses.state.collectAsState()
    val fhStatus = fhGate.shownFor(activeServer)
    val caps = manifestFor(capsState.data, activeServer).copy(friendHouses = fhStatus != null)

    val pendingRoute by app.pendingRoute.collectAsState()
    LaunchedEffect(pendingRoute, fhStatus != null, fhGate.server) {
        // Someone waiting for an admin (1.5.1: the notification's tap, the
        // hint's "sign in"): the admin sign-in, unless this phone is signed
        // in here already; the approval cards then show on any screen.
        if (pendingRoute == com.domovoi.app.alerts.CLAIM_APPROVALS_ROUTE) {
            app.pendingRoute.value = null
            val here = com.domovoi.app.net.adminHere(app.admin.state.value, app.prefs.serverUrl.value)
            if (here == com.domovoi.app.net.AdminHere.Admin) navigate(Route.Home) else openSettingsTab("admin-on-phone")
            return@LaunchedEffect
        }
        val target = when (pendingRoute) {
            "home" -> Route.Home
            CHAT_ROUTE -> Route.Chat
            CONTAINERS_ROUTE -> Route.Containers
            FRIEND_HOUSES_ROUTE -> when {
                fhStatus != null -> Route.FriendHouses
                // This server's verdict is in and it is hidden: nothing to open.
                fhGate.server == ServerCredentials.normalize(activeServer) -> {
                    app.pendingRoute.value = null
                    null
                }
                // A cold start from the notification: wait for the first read.
                else -> null
            }
            else -> null
        }
        if (target != null) {
            navigate(target)
            app.pendingRoute.value = null
        }
    }
    val connected by app.bus.connected.collectAsState()
    LaunchedEffect(connected) { if (connected) capsState.refresh() }
    // A station in the phone's queue belongs to our Radio plugin: once the
    // active server's manifest has LOADED without it (removed, disabled, a
    // server that never had it), its stations go from the queue, the mini
    // player and the media notification. Not on the EMPTY of a switch, a
    // fetch that failed or one not landed (dropsStations).
    LaunchedEffect(capsState.data, activeServer) {
        if (dropsStations(capsState.data, activeServer)) app.player.dropStations()
    }
    // Introduce this install to the server (id + a seeded name) so room
    // queues can say "added by <device>". Idempotent; the server keeps any
    // name the user has since chosen. Re-run on reconnect, on a server
    // switch (a different server has never heard of us) and when the
    // household token changes. The answer also says whether this install
    // is a shared screen (net/SharedScreen.kt), which is how a freshly
    // paired kitchen tablet learns it is one — so a paired install asks
    // even while the live connection is down (canRegister).
    val shellServerUrl by app.prefs.serverUrl.collectAsState()
    val paired = !deviceToken.isNullOrBlank()
    // Whose phone this is no longer rides on the register (it would undo a
    // claim made elsewhere): the answer says it (net/DeviceRegistry.kt).
    LaunchedEffect(connected, shellServerUrl, deviceToken) {
        if (shellServerUrl.isNotBlank() && canRegister(connected, paired)) registerDevice(app)
    }
    // ...and again every couple of minutes while the app is on screen, and
    // on coming back to it: nothing pushes an admin's shared-screen change,
    // and a wall tablet never leaves Home. The register is an upsert, so
    // asking is cheap (the web's DeviceIdentity.boot does the same).
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LaunchedEffect(lifecycle, shellServerUrl) {
        var lastAsked = System.currentTimeMillis()
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            while (true) {
                if (System.currentTimeMillis() - lastAsked >= REASK_GAP_MS &&
                    canRegister(app.bus.connected.value, app.prefs.isPaired())
                ) {
                    lastAsked = System.currentTimeMillis()
                    registerDevice(app)
                }
                delay(REASK_EVERY_MS)
            }
        }
    }
    // The container guard's banner: while the app is on screen with the live
    // socket down (an unpaired phone's is refused for good), re-read every
    // 30 s, as the web does; with it up, `containers.changed` says.
    LaunchedEffect(lifecycle) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            while (true) {
                delay(IncidentAlerts.POLL_WHILE_DOWN_MS)
                if (!app.bus.connected.value) app.containerAlerts.refresh()
            }
        }
    }
    // Friend Houses has no push: while the app is on screen its status (and
    // the unread badge) is read again every minute.
    LaunchedEffect(lifecycle) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            while (true) {
                delay(FRIEND_HOUSES_POLL_MS)
                app.friendHouses.refresh()
            }
        }
    }
    val sharedAnswers by app.prefs.sharedScreens.collectAsState()
    val shared = isSharedScreen(ServerCredentials.sharedAnswerFor(sharedAnswers, shellServerUrl), paired)
    // If the active route lost its capability (plugin uninstalled,
    // different server, Chat with the server's AI features turned off),
    // fall back home rather than rendering a stub.
    LaunchedEffect(caps, route) {
        if (!route.visibleWith(caps)) {
            backStack.clear()
            route = StartRoute
        }
    }

    CompositionLocalProvider(
        LocalCapabilities provides caps,
        com.domovoi.app.net.LocalCapabilitiesLoaded provides (capsState.data?.server == activeServer),
        LocalSharedScreen provides shared,
        LocalOpenSettingsTab provides openSettingsTab,
        LocalSettingsTabRequest provides settingsRequest,
        LocalSourceChoices provides sourceChoices,
    ) {
        // Unread messages, and (1.6.0) shares waiting for an answer or
        // arrived unseen: both are answered on the Friend houses screen.
        val counts = SidebarCounts(
            friendHouses = fhStatus?.let { it.unread.coerceAtLeast(0) + (com.domovoi.app.friendhouses.fhSharesUnread(it)?.total ?: 0) }
                ?.takeIf { it > 0 },
        )
        val widthClass = currentWindowAdaptiveInfo().windowSizeClass.windowWidthSizeClass

        when (widthClass) {
            WindowWidthSizeClass.COMPACT -> CompactShell(route, navigate, counts)
            WindowWidthSizeClass.MEDIUM -> RailShell(route, navigate, counts)
            else -> DrawerShell(route, navigate, counts)
        }
        // Chat from away (1.5.0): the offer right after pairing, and the
        // status re-check when home again after the away link went quiet.
        // The workspace shows only while the server answers here: home.
        com.domovoi.app.ui.screens.settings.AwayHomeHost(atHome = true)
        // A kids' room listen-in (1.6.0): its screen over everything while
        // it runs, wherever the person is in the app.
        com.domovoi.app.ui.screens.satellites.KidsListenHost()
    }
}

/** How often the Friend Houses badge is read while the app is on screen. */
private const val FRIEND_HOUSES_POLL_MS = 60 * 1000L

/** Shared-screen re-ask cadence while the app is on screen... */
private const val REASK_EVERY_MS = 2 * 60 * 1000L

/** ...and the least gap between two asks, so coming back to the app (which
 *  restarts the loop above) re-asks at most this often. */
private const val REASK_GAP_MS = 15 * 1000L

// ---------------------------------------------------------------------------
// The soft keyboard, and why the shells have to deal with it
//
// MainActivity calls enableEdgeToEdge(), so the window is NEVER resized for
// the IME — android:windowSoftInputMode="adjustResize" is inert on targetSdk
// 35 and doubly so under edge-to-edge. (Leave the manifest line alone anyway:
// minSdk is 26, and on API 26-29 the legacy resize path is what makes the
// inset observable at all.) Nothing in the app consumed WindowInsets.ime, so
// the keyboard was simply painted over the bottom of every screen: the docked
// player and the nav bar did not move, and a scroll container believed its
// viewport was the full window, which is why the tail of a long document
// could not be scrolled up past the keyboard either.
//
// The cure is to make the shells' BOTTOM CHROME exactly as tall as the
// keyboard. Scaffold gives its body a bottom padding equal to the MEASURED
// height of the bottomBar slot whenever that slot is non-empty — material3
// 1.3.1 ScaffoldLayout computes
//     if (bottomBarPlaceables.isEmpty() || bottomBarHeight == null)
//         contentWindowInsets.calculateBottomPadding() else bottomBarHeight
// — which is also why passing `contentWindowInsets = systemBars.union(ime)`
// here would move exactly zero pixels: these shells always have a bottomBar,
// so the inset's bottom component is discarded. Sizing the SLOT instead is
// exact and needs no arithmetic in app code: the body ends where the keyboard
// begins, every scroll container inside it learns its real height, and
// Compose's existing caret bring-into-view starts doing real work.
//
// While the keyboard is up the docked player and the nav bar are dropped
// rather than lifted above it. They are not visible in that state today
// either (measured: the nav bar stays put and the IME covers it), nobody
// switches tab mid-word, and a player plus a nav bar wedged between the caret
// and the keyboard would eat ~130dp of the ~900px an editor has left. Both
// come back the moment the keyboard closes.
//
// The tablet shells (RailShell, DrawerShell) have no Scaffold, so their root
// Row carries imePadding() instead — and a phone in LANDSCAPE is one of them,
// because landscape is width class EXPANDED. There the keyboard leaves only
// ~150dp, so ending the shell above it is necessary but not sufficient: the
// topbar has to go too, or the caret gets no line. TopChrome does that, on a
// measured threshold rather than on a guess about form factor.
//
// Not reachable from here, by construction: Dialog/AlertDialog are separate
// windows that the platform still resizes for the IME (verified on the
// emulator — they already work, and adding imePadding inside one would
// double-count), and PairingScreen renders behind an early
// return before any shell exists, so they carry their own imePadding().
// ---------------------------------------------------------------------------

// A phone in LANDSCAPE is the hard case and it is not exotic — it is width
// class EXPANDED, so it gets DrawerShell, and the keyboard takes 64% of the
// screen (measured: 686px of 1080). Ending the shell at the top of the
// keyboard is still right — the caret has to be somewhere visible — but 150dp
// is not enough to also spend on a breadcrumb bar, so in a window that short
// the topbar goes with the bottom chrome and the space goes to the field.
// See [TopChrome].
private val CONTENT_FLOOR = 260.dp

/** True while the soft keyboard is on screen (or animating in). */
@Composable
private fun keyboardUp(): Boolean =
    WindowInsets.ime.getBottom(LocalDensity.current) > 0

/**
 * True when the keyboard has left the window too short to spend on chrome.
 *
 * Internal rather than private because a screen whose OWN chrome is the last
 * thing between the caret and the keyboard needs the same answer — see
 * DocumentsEditor's formatting toolbar. Read it inside a small composable:
 * WindowInsets.ime changes every frame of the IME animation, so the read site
 * is the invalidation scope.
 */
@Composable
internal fun keyboardCrowdsTheWindow(): Boolean {
    val density = LocalDensity.current
    val ime = WindowInsets.ime.getBottom(density)
    if (ime <= 0) return false
    // targetSdk 35: Configuration reports the whole window, system bars
    // included, which is the number the IME inset is measured against.
    val left = LocalConfiguration.current.screenHeightDp.dp - with(density) { ime.toDp() }
    return left < CONTENT_FLOOR
}

/**
 * The compact shells' bottomBar slot: the chrome when there is no keyboard,
 * and the keyboard's own height when there is.
 */
@Composable
private fun BottomChrome(content: @Composable () -> Unit) {
    Box(Modifier.fillMaxWidth().windowInsetsPadding(WindowInsets.ime)) {
        if (!keyboardUp()) Column { content() }
    }
}

/**
 * The tablet shells' bottom chrome. Same decision as [BottomChrome] — player
 * and navigation-bar spacer are dropped while the keyboard is up — but those
 * shells have no Scaffold slot to put it in, so it is its own composable for
 * a second reason: `keyboardUp()` reads a snapshot state that Compose updates
 * on EVERY frame of the ~250ms IME animation, and its read site is the
 * invalidation scope. Called inline, that scope was the whole shell (rail and
 * drawer item lambdas, the ScreenRouter call site) about 15 times per
 * animation. Here it is a leaf that composes nothing when the keyboard is up.
 */
@Composable
private fun BottomChromeColumn() {
    if (!keyboardUp()) {
        DockedPlayer()
        Box(Modifier.windowInsetsPadding(WindowInsets.navigationBars))
    }
}

/**
 * The top chrome, in every shell. Normally just [content]; in a window the
 * keyboard has left shorter than [CONTENT_FLOOR] it collapses to the status
 * bar inset alone, handing those ~56dp to whatever is being typed into.
 *
 * Collapsing to a status-bar-height Box rather than to nothing is deliberate:
 * in the Scaffold shells an empty topBar slot makes Scaffold fall back to its
 * own content insets for the body's top padding (the mirror of the bottomBar
 * rule this whole fix rests on), and in the tablet shells nothing else
 * consumes statusBars, so content would slide under the clock. Same leaf-scope
 * reasoning as [BottomChromeColumn].
 */
@Composable
private fun TopChrome(content: @Composable () -> Unit) {
    if (keyboardCrowdsTheWindow()) {
        Box(Modifier.fillMaxWidth().windowInsetsPadding(WindowInsets.statusBars))
    } else {
        content()
    }
}

// ---------------------------------------------------------------------------
// Offline/local mode: no domovoi configured, or the saved one is out of
// reach ([unreachableServer] names it). Music, Videos and Files, backed by
// the phone's own media (MediaStore) and folders, and Chat with the chats on
// this phone where this install has the engine ([localTabs]); "connect" opens the
// discovery/startup screen. Connecting flips prefs.serverUrl (or, for an
// unreachable server, the live connection coming back), which recomposes
// AppShell straight into the full workspace.
// ---------------------------------------------------------------------------
/**
 * The offline shell's two saved values, each in a composable of its own: the
 * shell swaps in for the connecting screen at the same place in the
 * composition, and a call this small keeps its slots apart from the shell's
 * many remembers. Typed savers (HOME-03): a restored value of another type
 * is ignored, never a crash.
 */
@Composable
internal fun rememberOfflineTab(): MutableState<String> =
    rememberSaveable(key = OFFLINE_TAB_KEY, saver = typedStateSaver(String::class)) {
        mutableStateOf(Route.Music.name)
    }

@Composable
internal fun rememberOfflineSettingsOpen(): MutableState<Boolean> =
    rememberSaveable(key = OFFLINE_SETTINGS_KEY, saver = typedStateSaver(Boolean::class)) {
        mutableStateOf(false)
    }

@Composable
private fun OfflineShell(choice: ServerChoice, verdict: IdentityVerdict?) {
    // Music, videos, files, and Chat (this phone's chats) where this install
    // has the engine (localTabs); the index of the one showing. A shared
    // screen (the kitchen tablet, as the saved server last answered) leaves
    // Files and Chat off here too, as the workspace does (N7).
    val app = LocalApp.current
    val savedServer by app.prefs.serverUrl.collectAsState()
    val savedToken by app.prefs.deviceToken.collectAsState()
    val sharedAnswers by app.prefs.sharedScreens.collectAsState()
    val shared = savedServer.isNotBlank() && isSharedScreen(
        ServerCredentials.sharedAnswerFor(sharedAnswers, savedServer), !savedToken.isNullOrBlank(),
    )
    // Audiobooks is a tab once the phone holds a saved book (Routes.localTabs).
    val savedBooks by androidx.compose.runtime.produceState(false, app) {
        value = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
            runCatching { app.books.list().isNotEmpty() }.getOrDefault(false)
        }
    }
    // Chat from away (1.5.0, away/): the saved server's chats over its away
    // onion, when it is set up for it and this phone is off the home
    // network (nothing answered there, or something else did). Not while it
    // is still being looked for (it may answer: Tor never starts at home),
    // not when the web answers without its core (that is home), nor when the
    // person chose this phone's media with the server right there.
    val awayTick by app.prefs.awayChanged.collectAsState()
    val awayNotes by app.prefs.awayNotes.collectAsState()
    val offHome = choice.offHome
    // Set up, or set up until the house said it no longer is (its line,
    // "needs setting up again at home", shows in Chat).
    val awayChat = offHome && !shared && savedServer.isNotBlank() &&
        (remember(savedServer, awayTick) { app.prefs.holdsAway(savedServer) } ||
            awayNotes[ServerCredentials.normalize(savedServer)] == com.domovoi.app.away.AwayText.SET_UP_AGAIN)
    val tabs = remember(shared, savedBooks, awayChat) { localTabs(shared = shared, savedBooks = savedBooks, awayChat = awayChat) }
    // The tab is kept by route, not by place in the bar: the bar is one
    // shorter for a moment after the app is rebuilt (the saved-book check is
    // still out), and a kept index was reset to Music by that, or showed a
    // different tab until the check came back (away-layout audit, 2026-11-19).
    // Its own key and a typed saver: a saved value of another type (an
    // older build's Int index, restored after an update) is ignored, never
    // a crash (HOME-03; SafeSaveable.kt).
    var tabName by rememberOfflineTab()
    val tab = tabs.indexOfFirst { it.name == tabName }.coerceAtLeast(0)
    // "Ask about this document" in Files: to the Chat tab, which opens it.
    // A notification tapped while away asks for a screen of the workspace
    // (Home's timers, a container incident, Friend houses): with no
    // workspace here it is let go rather than kept, which used to jump the
    // app there whenever home came back, maybe hours later. Not while the
    // server is still being looked for at launch: it may answer in a moment
    // and the workspace take the tap as asked.
    val askedRoute by app.pendingRoute.collectAsState()
    LaunchedEffect(askedRoute, tabs, choice) {
        when (askedRoute) {
            CHAT_ROUTE -> when {
                Route.Chat in tabs -> {
                    tabName = Route.Chat.name
                    app.pendingRoute.value = null
                }
                // Still looking: away chat's tab comes only once the server
                // is out of reach (or the workspace, once it answers).
                choice is ServerChoice.Looking -> Unit
                else -> {
                    // No Chat here: a help thread from the server has nowhere
                    // to open, and must not pop up on some later visit.
                    app.pendingChatThread.value = null
                    app.pendingRoute.value = null
                }
            }
            "home", CONTAINERS_ROUTE, FRIEND_HOUSES_ROUTE ->
                if (choice !is ServerChoice.Looking) app.pendingRoute.value = null
        }
    }
    // This phone's own settings (voice, problem reports, the app's version
    // and developer options): the top bar's gear opens them, with no server
    // needed.
    var settingsOpen by rememberOfflineSettingsOpen()
    if (settingsOpen) {
        LocalSettingsScreen(onBack = { settingsOpen = false })
        return
    }
    val openConnection = LocalOpenConnection.current
    val toast = LocalToast.current
    val context = androidx.compose.ui.platform.LocalContext.current
    // A reinstalled or replaced Domovoi at the saved address proved a new
    // key: the banner says so in household words and offers the yes that
    // pins it (IdentityChanged.kt). Never without the person's answer.
    val changed = changedIdentity(verdict)
    var askTrustAgain by remember { mutableStateOf(false) }
    if (askTrustAgain && changed != null && savedServer.isNotBlank()) {
        TrustAgainDialog(
            address = ServerCredentials.address(savedServer),
            mismatch = changed,
            onDismiss = { askTrustAgain = false },
            onConfirm = {
                askTrustAgain = false
                trustAgain(app, context, savedServer, changed, toast)
            },
        )
    }
    // The banner is for a server that can't be used. Choosing "this phone"
    // with the server right there is not an outage, so it says nothing.
    // "Can't be used" has three faces (ShellMode.kt): nothing answered;
    // something answered at the saved address that is NOT the Domovoi this
    // phone paired with — its identity failed the proof, so no request with
    // the token was sent to it (net/IdentityGate.kt, A6-03); or the web
    // backend answered but its core did not, so the proof could not be taken
    // and the token is held until it can — not an impostor, never a reason to
    // forget the server. The banner says which.
    val outOfReach = when (choice) {
        is ServerChoice.Looking -> choice.label
        is ServerChoice.Unreachable -> choice.label
        is ServerChoice.NotOurs -> choice.label
        is ServerChoice.CoreDown -> choice.label
        else -> null
    }
    val serverName = when (choice) {
        ServerChoice.NoServer -> null
        else -> choice.title()
    }

    Scaffold(
        containerColor = Domovoi.colors.canvas,
        topBar = {
          TopChrome { Column {
            Surface(color = Domovoi.colors.canvas) {
                Row(
                    Modifier
                        .fillMaxWidth()
                        .windowInsetsPadding(WindowInsets.statusBars)
                        .padding(horizontal = 16.dp, vertical = 6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    DomovoiGlyph(20)
                    Text(
                        "  " + choice.localTitle(),
                        style = MaterialTheme.typography.titleSmall,
                        color = Domovoi.colors.fg,
                        maxLines = 1,
                        overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
                        modifier = Modifier
                            .weight(1f, fill = false)
                            .semantics { heading() },
                    )
                    Box(Modifier.weight(1f))
                    // Away from home, calling the house is the first thing
                    // to reach for: there while the phone has internet, and it
                    // says why when it can't (calls/AwayCallHeader.kt).
                    val awayCalls = choice is ServerChoice.Unreachable && !shared &&
                        !com.domovoi.app.net.HouseholdLock.roomModeActive
                    if (awayCalls) {
                        com.domovoi.app.calls.AwayCallWatch()
                        com.domovoi.app.calls.AwayCallButton()
                        Box(Modifier.width(8.dp))
                    }
                    Row(
                        Modifier
                            .background(Domovoi.colors.sunken, RoundedCornerShape(999.dp))
                            .clickable { openConnection() }
                            .padding(horizontal = 10.dp, vertical = 4.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        Icon(
                            Icons.Filled.Dns,
                            contentDescription = if (serverName == null) "connect" else "switch server",
                            tint = Domovoi.colors.brand, modifier = Modifier.size(13.dp),
                        )
                        Text(
                            serverName ?: "connect",
                            style = MaterialTheme.typography.labelMedium,
                            color = Domovoi.colors.fgMuted,
                            maxLines = 1,
                            overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
                            modifier = Modifier.widthIn(max = if (awayCalls) 90.dp else 140.dp),
                        )
                    }
                    if (serverName != null && !awayCalls) {
                        val available = choice.enabled
                        Box(Modifier.width(10.dp))
                        StatusDot(if (available) Tone.Ok else Tone.Idle)
                        Text(
                            if (available) "  available" else "  offline",
                            style = MaterialTheme.typography.labelMedium,
                            color = Domovoi.colors.fgMuted,
                        )
                    }
                    Box(Modifier.width(6.dp))
                    LocalSettingsButton { settingsOpen = true }
                }
            }
            if (outOfReach != null) {
                val unreachableServer = outOfReach
                // A tinted card, not a grey footnote: this layout has no Home,
                // and this is the line that says why.
                Surface(
                    color = Domovoi.colors.brandSoft,
                    shape = RoundedCornerShape(12.dp),
                    modifier = Modifier.fillMaxWidth().padding(start = 12.dp, end = 12.dp, bottom = 8.dp),
                ) {
                  Column {
                    Row(
                        Modifier.padding(start = 12.dp, end = 12.dp, top = 10.dp, bottom = 10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        if (choice is ServerChoice.Looking) {
                            CircularProgressIndicator(
                                modifier = Modifier.size(16.dp),
                                strokeWidth = 2.dp,
                                color = Domovoi.colors.brand,
                            )
                        } else {
                            Icon(
                                Icons.Filled.CloudOff,
                                contentDescription = null,
                                tint = Domovoi.colors.brand,
                                modifier = Modifier.size(18.dp),
                            )
                        }
                        Text(
                            when (choice) {
                                is ServerChoice.NotOurs ->
                                    identityChangedText(unreachableServer, canTrustAgain = changed != null)
                                else -> choice.awayLine().orEmpty()
                            },
                            style = MaterialTheme.typography.bodySmall,
                            color = Domovoi.colors.fg,
                            modifier = Modifier.weight(1f),
                        )
                    }
                    if (choice is ServerChoice.NotOurs && changed != null) {
                        TextButton(
                            onClick = { askTrustAgain = true },
                            modifier = Modifier.padding(start = 8.dp),
                        ) { Text("it's my Domovoi — trust it again") }
                    }
                  }
                }
            }
          } }
        },
        bottomBar = {
            BottomChrome {
                DockedPlayer()
                NavigationBar(containerColor = Domovoi.colors.card, tonalElevation = 0.dp) {
                    tabs.forEachIndexed { i, r ->
                        NavigationBarItem(
                            selected = tab == i,
                            onClick = { tabName = r.name },
                            icon = { Icon(r.icon, contentDescription = r.label) },
                            label = { Text(r.label.lowercase(), style = MaterialTheme.typography.labelMedium) },
                            colors = NavigationBarItemDefaults.colors(
                                selectedIconColor = Domovoi.colors.brandFg,
                                indicatorColor = Domovoi.colors.brand,
                                selectedTextColor = Domovoi.colors.fg,
                                unselectedIconColor = Domovoi.colors.fgMuted,
                                unselectedTextColor = Domovoi.colors.fgMuted,
                            ),
                        )
                    }
                }
            }
        },
    ) { pad ->
        // Away chat's list and threads are the person's: rebuilt from
        // nothing when who the phone is changes (net/PersonScope.kt).
        Box(Modifier.padding(pad).fillMaxSize()) { com.domovoi.app.net.ForgetOnIdentityChange {
            when (tabs.getOrElse(tab) { Route.Music }) {
                Route.Videos -> com.domovoi.app.ui.screens.local.LocalVideosScreen()
                Route.Files -> com.domovoi.app.ui.screens.files.LocalFilesScreen()
                // Chat with the chats kept on this phone; the server's are
                // listed again once it is in reach (ChatPlace.kt).
                Route.Chat -> com.domovoi.app.ui.screens.chat.ChatScreen(
                    away = true,
                    awayChat = awayChat,
                    awayLine = when {
                        serverName == null -> null
                        outOfReach != null -> com.domovoi.app.ui.screens.chat.AWAY_LINE
                        else -> com.domovoi.app.ui.screens.chat.LOCAL_CHOSEN_LINE
                    },
                )
                Route.Audiobooks -> com.domovoi.app.ui.screens.audiobooks.SavedBooksScreen(offline = true)
                else -> com.domovoi.app.ui.screens.local.LocalMusicScreen()
            }
        } }
    }
}

// ---------------------------------------------------------------------------
// Before the saved server first answers (ShellMode.Connecting): the cat and
// one line, for the moment it takes at home. No workspace behind it, so
// nothing asks the server for pages it may never answer.
// ---------------------------------------------------------------------------
@Composable
private fun ConnectingScreen(serverName: String) {
    Column(
        Modifier.fillMaxSize().background(Domovoi.colors.canvas).padding(24.dp),
        verticalArrangement = Arrangement.Center,
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        DomovoiGlyph(48)
        Box(Modifier.size(16.dp))
        Text(
            connectingLine(serverName),
            style = MaterialTheme.typography.bodyLarge,
            color = Domovoi.colors.fgMuted,
            textAlign = TextAlign.Center,
        )
    }
}

// ---------------------------------------------------------------------------
// The server answered earlier but has gone quiet on screen (coversWorkspace):
// a card over the workspace instead of pages that can only spin. The
// workspace stays composed underneath (a screen waiting on the system picker
// still gets its answer); an answer lifts the card, the grace's verdict
// swaps in the phone's own media.
// ---------------------------------------------------------------------------
@Composable
private fun LookingCover(serverName: String) {
    // A Surface takes the touches, so nothing underneath can be tapped.
    Surface(color = Domovoi.colors.canvas, modifier = Modifier.fillMaxSize()) {
        Column(
            Modifier.fillMaxSize().windowInsetsPadding(WindowInsets.statusBars).padding(24.dp),
            verticalArrangement = Arrangement.Center,
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            CircularProgressIndicator(modifier = Modifier.size(28.dp), strokeWidth = 3.dp, color = Domovoi.colors.brand)
            Box(Modifier.size(16.dp))
            Text(
                lookingCoverTitle(serverName),
                style = MaterialTheme.typography.titleMedium,
                color = Domovoi.colors.fg,
                textAlign = TextAlign.Center,
                modifier = Modifier.semantics { heading() },
            )
            Box(Modifier.size(8.dp))
            Text(
                LOOKING_COVER_LINE,
                style = MaterialTheme.typography.bodyMedium,
                color = Domovoi.colors.fgMuted,
                textAlign = TextAlign.Center,
            )
        }
    }
}

// ---------------------------------------------------------------------------
// Compact: bottom bar (this phone's phone bar, PhoneBar.kt: home, music,
// videos, chat unless picked otherwise in Settings → App layout), mini player
// docked above it. Everything else is on Home's "everything" grid, and while
// one of those screens is open the home tab is the one lit, as on the web
// strip (and as the More tab was).
// ---------------------------------------------------------------------------
@Composable
private fun CompactShell(route: Route, navigate: (Route) -> Unit, counts: SidebarCounts) {
    val caps = LocalCapabilities.current
    val shared = LocalSharedScreen.current
    val savedBar by LocalApp.current.prefs.phoneBar.collectAsState()
    val bar = PhoneBar.routes(PhoneBar.decode(savedBar), caps, shared)
    Scaffold(
        containerColor = Domovoi.colors.canvas,
        topBar = { TopChrome { Topbar(route, navigate) } },
        bottomBar = {
            BottomChrome {
                DockedPlayer()
                NavigationBar(containerColor = Domovoi.colors.card, tonalElevation = 0.dp) {
                    // A shared screen never shows a personal tab, whatever
                    // the bar says (PhoneBar.routes filters with visibleOn).
                    bar.forEach { r ->
                        val selected = route == r || (r == Route.Home && route !in bar)
                        NavigationBarItem(
                            selected = selected,
                            onClick = { navigate(r) },
                            icon = { RouteIcon(r, counts) },
                            label = { Text(r.label.lowercase(), style = MaterialTheme.typography.labelMedium) },
                            colors = NavigationBarItemDefaults.colors(
                                selectedIconColor = Domovoi.colors.brandFg,
                                indicatorColor = Domovoi.colors.brand,
                                selectedTextColor = Domovoi.colors.fg,
                                unselectedIconColor = Domovoi.colors.fgMuted,
                                unselectedTextColor = Domovoi.colors.fgMuted,
                            ),
                        )
                    }
                }
            }
        },
    ) { pad ->
        Column(Modifier.padding(pad).fillMaxSize()) {
            ContainerGuardBanner(route, navigate)
            Box(Modifier.weight(1f).fillMaxWidth()) { ScreenRouter(route, navigate, counts) }
        }
    }
}

// ---------------------------------------------------------------------------
// Medium: navigation rail with all workspace routes + settings. Too narrow
// for group headers, so it stays flat, in the drawer's grouped order, with
// a hairline around each group ([navTree]).
// ---------------------------------------------------------------------------
@Composable
private fun RailShell(route: Route, navigate: (Route) -> Unit, counts: SidebarCounts) {
    val caps = LocalCapabilities.current
    val shared = LocalSharedScreen.current
    // No Scaffold here, so the shrink is on the root: imePadding() ends the
    // whole shell — rail included — at the top of the keyboard.
    Row(Modifier.fillMaxSize().imePadding()) {
        NavigationRail(containerColor = Domovoi.colors.card, windowInsets = drawerSheetInsets) {
            // The top-left glyph is the way home, as the brand is everywhere.
            Box(
                Modifier
                    .padding(vertical = 4.dp)
                    .size(48.dp)
                    .clip(CircleShape)
                    .clickable(onClickLabel = "home") { navigate(Route.Home) },
                contentAlignment = Alignment.Center,
            ) { DomovoiGlyph(24) }
            Column(Modifier.verticalScroll(rememberScrollState()).weight(1f)) {
                // Home leads the rail, as it leads the phone's bottom bar.
                val railItem: @Composable (Route) -> Unit = { r ->
                    NavigationRailItem(
                        selected = route == r,
                        onClick = { navigate(r) },
                        icon = { RouteIcon(r, counts) },
                        label = { Text(r.label.lowercase(), style = MaterialTheme.typography.labelSmall) },
                    )
                }
                val railDivider: @Composable () -> Unit = {
                    androidx.compose.material3.HorizontalDivider(
                        Modifier.padding(horizontal = 16.dp, vertical = 4.dp).width(48.dp),
                        color = Domovoi.colors.borderSoft,
                    )
                }
                railItem(Route.Home)
                var afterGroup = false
                navTree(WorkspaceRoutes.filter { it.visibleOn(caps, shared) }).forEach { e ->
                    when (e) {
                        is NavEntry.Item -> {
                            if (afterGroup) railDivider()
                            afterGroup = false
                            railItem(e.route)
                        }
                        is NavEntry.Group -> {
                            railDivider()
                            e.routes.forEach { railItem(it) }
                            afterGroup = true
                        }
                    }
                }
                if (afterGroup) railDivider()
                railItem(Route.Settings)
            }
        }
        Column(Modifier.weight(1f).windowInsetsPadding(shellContentInsets)) {
            TopChrome { Topbar(route, navigate) }
            ContainerGuardBanner(route, navigate)
            Box(Modifier.weight(1f)) { ScreenRouter(route, navigate, counts) }
            BottomChromeColumn()
        }
    }
}

// ---------------------------------------------------------------------------
// Expanded: permanent sidebar, the web layout.
// ---------------------------------------------------------------------------
@Composable
private fun DrawerShell(route: Route, navigate: (Route) -> Unit, counts: SidebarCounts) {
    val caps = LocalCapabilities.current
    val shared = LocalSharedScreen.current
    // As RailShell: no Scaffold, so the root carries the keyboard inset.
    Row(Modifier.fillMaxSize().imePadding()) {
        Surface(color = Domovoi.colors.card, modifier = Modifier.width(232.dp).fillMaxSize()) {
            Column(Modifier.windowInsetsPadding(drawerSheetInsets).padding(12.dp).verticalScroll(rememberScrollState())) {
                // The brand row is the way home, as on the web desktop, so
                // the workspace list below leaves Home out.
                Row(
                    Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(6.dp))
                        .background(
                            if (route == Route.Home) Domovoi.colors.brandSoft else androidx.compose.ui.graphics.Color.Transparent,
                            RoundedCornerShape(6.dp),
                        )
                        .clickable(onClickLabel = "home") { navigate(Route.Home) }
                        .padding(horizontal = 4.dp, vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    DomovoiGlyph(22)
                    Text("domovoi", style = MaterialTheme.typography.titleMedium, color = Domovoi.colors.fg)
                    Text("/ android", style = MaterialTheme.typography.labelMedium, color = Domovoi.colors.fgSubtle)
                }
                Text(
                    "workspace",
                    style = MaterialTheme.typography.labelSmall,
                    color = Domovoi.colors.fgSubtle,
                    modifier = Modifier.padding(top = 18.dp, bottom = 6.dp, start = 4.dp),
                )
                // Grouped as the web sidebar is: Chat, Media, Tools
                // (NavGroupsUi.kt, navTree); People is in Settings.
                GroupedWorkspace(route, WorkspaceRoutes.filter { it.visibleOn(caps, shared) }) { r ->
                    SidebarItem(r, route == r, counts) { navigate(r) }
                }
                Text(
                    "system",
                    style = MaterialTheme.typography.labelSmall,
                    color = Domovoi.colors.fgSubtle,
                    modifier = Modifier.padding(top = 18.dp, bottom = 6.dp, start = 4.dp),
                )
                SidebarItem(Route.Settings, route == Route.Settings, counts) { navigate(Route.Settings) }
                SidebarItem(Route.Manual, route == Route.Manual, counts) { navigate(Route.Manual) }
                // Whose phone this is, and the admin state (the web
                // sidebar's footer, 1.5.1).
                ThisPhoneWho(navigate, Modifier.padding(top = 18.dp, start = 4.dp, end = 4.dp))
            }
        }
        Column(Modifier.weight(1f).windowInsetsPadding(shellContentInsets)) {
            TopChrome { Topbar(route, navigate) }
            ContainerGuardBanner(route, navigate)
            Box(Modifier.weight(1f)) { ScreenRouter(route, navigate, counts) }
            BottomChromeColumn()
        }
    }
}

@Composable
private fun SidebarItem(r: Route, selected: Boolean, counts: SidebarCounts, onClick: () -> Unit) {
    Row(
        Modifier
            .fillMaxWidth()
            .background(
                if (selected) Domovoi.colors.brandSoft else androidx.compose.ui.graphics.Color.Transparent,
                RoundedCornerShape(6.dp),
            )
            .clickable(onClick = onClick)
            .padding(horizontal = 10.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Icon(r.icon, contentDescription = r.label, tint = if (selected) Domovoi.colors.brand else Domovoi.colors.fgMuted, modifier = Modifier.size(18.dp))
        Text(
            r.label,
            style = MaterialTheme.typography.bodyMedium,
            color = if (selected) Domovoi.colors.fg else Domovoi.colors.fgMuted,
            modifier = Modifier.weight(1f),
        )
        counts.forRoute(r)?.let { n ->
            Text("$n", style = MaterialTheme.typography.labelMedium, color = Domovoi.colors.fgSubtle)
        }
    }
}

@Composable
private fun RouteIcon(r: Route, counts: SidebarCounts) {
    val n = counts.forRoute(r)
    if (n != null && n > 0) {
        BadgedBox(badge = { Badge { Text(if (n > 99) "99+" else "$n") } }) {
            Icon(r.icon, contentDescription = r.label)
        }
    } else {
        Icon(r.icon, contentDescription = r.label)
    }
}

// ---------------------------------------------------------------------------
// Topbar: breadcrumb, WS status, theme toggle (web Topbar analog).
// ---------------------------------------------------------------------------
@Composable
private fun Topbar(route: Route, navigate: (Route) -> Unit) {
    val app = LocalApp.current
    val connected by app.bus.connected.collectAsState()
    val themeMode by app.prefs.themeMode.collectAsState()
    val serverUrl by app.prefs.serverUrl.collectAsState()
    val knownServers by app.prefs.knownServers.collectAsState()
    val openConnection = LocalOpenConnection.current

    val serverLabel = knownServers.firstOrNull { it.url == serverUrl }?.name
        ?: serverUrl.removePrefix("http://").removePrefix("https://")
    // A server the phone cannot hold to a key (no identity pinned, token
    // sent as before) is said so, where the server's name is.
    val identityStatus by app.identity.status.collectAsState()
    val unverified = identityStatus?.let {
        it.base == IdentityGate.pinKey(serverUrl) && it.verdict is IdentityVerdict.Legacy
    } == true

    // targetSdk 35 forces edge-to-edge, so this bar is laid out from y=0 and
    // would render UNDER the status bar — clock and battery icons on top of
    // the title, and the row's tap targets unreachable behind them. Scaffold
    // only hands its contentWindowInsets to the BODY; topBar/bottomBar have
    // to consume their own (M3's own TopAppBar does exactly this internally).
    Surface(color = Domovoi.colors.canvas) {
        Row(
            Modifier
                .fillMaxWidth()
                .windowInsetsPadding(WindowInsets.statusBars)
                .padding(horizontal = 16.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            // The "domovoi" crumb is the way home: the web phone topbar's
            // crumb, and the only top-left brand a phone has.
            Box(
                Modifier
                    .heightIn(min = 40.dp)
                    .clip(RoundedCornerShape(6.dp))
                    .clickable(onClickLabel = "home") { navigate(Route.Home) },
                contentAlignment = Alignment.Center,
            ) {
                Text("domovoi", style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgSubtle)
            }
            Text(" / ", style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgFaint)
            Text(route.label.lowercase(), style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg)
            Box(Modifier.weight(1f))
            // Which server we're on — tap to switch.
            Row(
                Modifier
                    .background(Domovoi.colors.sunken, RoundedCornerShape(999.dp))
                    .clickable { openConnection() }
                    .padding(horizontal = 10.dp, vertical = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Icon(
                    Icons.Filled.Dns,
                    contentDescription = "switch server",
                    tint = Domovoi.colors.brand,
                    modifier = Modifier.size(13.dp),
                )
                Text(
                    serverLabel,
                    style = MaterialTheme.typography.labelMedium,
                    color = Domovoi.colors.fgMuted,
                    maxLines = 1,
                    overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
                    modifier = Modifier.widthIn(max = 140.dp),
                )
                if (unverified) {
                    Text("unverified", style = MaterialTheme.typography.labelSmall, color = Domovoi.colors.warn)
                }
            }
            // Admin on this phone (design §1): a badge while signed in, or
            // while admin is kept today; a tap opens its settings.
            val admin by app.admin.state.collectAsState()
            val openSettingsTab = LocalOpenSettingsTab.current
            if (admin !is com.domovoi.app.net.AdminSession.State.SignedOut && !LocalSharedScreen.current) {
                Box(Modifier.width(8.dp))
                Text(
                    "admin",
                    style = MaterialTheme.typography.labelSmall,
                    color = if (admin is com.domovoi.app.net.AdminSession.State.SignedIn) Domovoi.colors.brandFg else Domovoi.colors.fgMuted,
                    modifier = Modifier
                        .background(
                            if (admin is com.domovoi.app.net.AdminSession.State.SignedIn) Domovoi.colors.brand else Domovoi.colors.sunken,
                            RoundedCornerShape(999.dp),
                        )
                        .clickable(onClickLabel = "admin on this phone") { openSettingsTab("admin-on-phone") }
                        .padding(horizontal = 8.dp, vertical = 3.dp),
                )
            }
            Box(Modifier.width(10.dp))
            StatusDot(if (connected) Tone.Ok else Tone.Idle, live = connected)
            Text(
                if (connected) "  live" else "  offline",
                style = MaterialTheme.typography.labelMedium,
                color = Domovoi.colors.fgMuted,
            )
            IconButton(onClick = {
                app.prefs.setThemeMode(
                    when (themeMode) {
                        ThemeMode.System -> ThemeMode.Dark
                        ThemeMode.Dark -> ThemeMode.Light
                        ThemeMode.Light -> ThemeMode.System
                    }
                )
            }) {
                Icon(
                    if (Domovoi.colors.isDark) Icons.Filled.LightMode else Icons.Filled.DarkMode,
                    contentDescription = "theme",
                    tint = Domovoi.colors.fgMuted,
                    modifier = Modifier.size(18.dp),
                )
            }
        }
    }
}
