package com.domovoi.app

import android.content.Context
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import android.content.pm.ApplicationInfo
import android.os.SystemClock
import android.util.Log
import androidx.compose.runtime.staticCompositionLocalOf
import com.domovoi.app.net.ReportUpload
import com.domovoi.app.alerts.HelpAlerts
import com.domovoi.app.alerts.RoomBatteryAlerts
import com.domovoi.app.alerts.IncidentAlerts
import com.domovoi.app.assistant.AppActionHost
import com.domovoi.app.assistant.AssistantBench
import com.domovoi.app.assistant.AssistantController
import com.domovoi.app.assistant.AppPhoneContext
import com.domovoi.app.assistant.AssistantSettings
import com.domovoi.app.assistant.AssistantSupport
import com.domovoi.app.assistant.ModelDownloader
import com.domovoi.app.assistant.PhoneContext
import com.domovoi.app.data.HouseholdNames
import com.domovoi.app.alerts.TimerAlerts
import com.domovoi.app.data.DeveloperOptions
import com.domovoi.app.data.Prefs
import com.domovoi.app.audiobooks.ApiPositionRemote
import com.domovoi.app.audiobooks.BookDownloads
import com.domovoi.app.audiobooks.BookStore
import com.domovoi.app.audiobooks.PositionStore
import com.domovoi.app.audiobooks.PositionSync
import com.domovoi.app.audiobooks.SavedShelf
import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.HouseholdLock
import com.domovoi.app.net.DeviceAuthInterceptor
import com.domovoi.app.net.DeviceDownloads
import com.domovoi.app.net.Discovery
import com.domovoi.app.net.IdentityGate
import com.domovoi.app.net.NetworkWatch
import com.domovoi.app.net.PhoneUploads
import com.domovoi.app.net.StateBus
import com.domovoi.app.net.TokenHealth
import com.domovoi.app.ui.screens.manual.ManualRepository
import com.domovoi.app.player.LyricsRepository
import com.domovoi.app.player.PlayerController
import com.domovoi.app.player.PhoneUpNext
import com.domovoi.app.player.HttpUpNextApi
import com.domovoi.app.player.ServerScope
import com.domovoi.app.voice.PhoneVoice
import kotlinx.coroutines.CoroutineScope
import com.domovoi.app.away.followPerson
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.launch
import java.util.concurrent.TimeUnit

/** Process-wide singletons. Deliberately no DI framework — one small graph. */
class AppContainer(context: Context) {
    private val appContext: Context = context.applicationContext
    val prefs = Prefs(context)

    private val settingsContext: Context = context.applicationContext

    /** This phone's name as sent to the house: the one its owner set on the
     *  phone, never its model (net/DeviceRegistry.kt [com.domovoi.app.net.listenerName]). */
    fun phoneName(): String = com.domovoi.app.net.phoneName(settingsContext)

    /** The networks the phone is on, as one fingerprint every identity
     *  verdict is keyed to (net/NetworkWatch.kt). Registered with
     *  ConnectivityManager by DomovoiApplication. A change also cancels
     *  any save-to-device download still carrying the household token
     *  (net/DeviceDownloads.kt). */
    val network = NetworkWatch(
        onChange = {
            identity.networkChanged()
            DeviceDownloads.networkChanged(context)
            // A new network is most often home again: books waiting to
            // save try now, and places set while away go up
            // (audiobooks/BookDownloads.kt, BookPositions.kt).
            booksReconnected(context)
            // ...and the listening-history outbox goes (listens/ListenLog.kt).
            listens.flushSoon(3_000)
            // ...and a ringing line waiting for home tries now (calls/).
            runCatching { calls.networkChanged() }
        },
        log = { Log.i("NetworkWatch", it) },
    )

    /** The saved server proves its identity on each network before the
     *  household token goes to it (net/IdentityGate.kt, A6-03). Its probe
     *  runs on a token-less copy of the app's client; the pins live in
     *  Prefs. */
    val identity: IdentityGate = IdentityGate(
        probe = { base, challenge ->
            IdentityGate.httpProbe(Discovery.client(api.http, IdentityGate.PROBE_TIMEOUT_MS), base, challenge)
        },
        pins = prefs,
        network = { network.fingerprint },
        log = { Log.i("IdentityGate", it) },
    )
    /** What the server's answers said about this phone's household token
     *  (net/TokenHealth.kt): a refused token is not sent again (kept in
     *  Prefs), and a server's "wait" (429 Retry-After) is honoured before
     *  anything carrying the token goes to it. */
    val tokenHealth = TokenHealth(prefs, clock = SystemClock::elapsedRealtime, log = { Log.i("TokenHealth", it) })
    val api: ApiClient = ApiClient(prefs, identity, tokenHealth)

    /** Away chat messages not yet at the house, sealed on the phone so a
     *  killed app keeps them (away/AwayKeptStore.kt). Never sends them. */
    val awayKept = com.domovoi.app.away.AwayKeptStore(
        java.io.File(context.applicationContext.filesDir, com.domovoi.app.away.AwayKeptStore.DIR),
        com.domovoi.app.data.KeystoreSealer(
            com.domovoi.app.away.AwayKeptStore.KEY_ALIAS, com.domovoi.app.away.AwayKeptStore.KEY_AAD,
        ),
        identity = { prefs.pinForServer(it)?.fingerprint },
        log = { Log.w("AwayKept", it) },
        background = true,
    )

    /** The saved copy of the away chat list and recent messages, so the list
     *  shows with no connection (away/AwayChatCopy.kt). Sealed under the
     *  outbox's Keystore key; wiped with it. */
    val awayChats = com.domovoi.app.away.AwayChatCopy(
        java.io.File(context.applicationContext.filesDir, com.domovoi.app.away.AwayChatCopy.DIR),
        com.domovoi.app.data.KeystoreSealer(
            com.domovoi.app.away.AwayKeptStore.KEY_ALIAS, com.domovoi.app.away.AwayChatCopy.AAD,
        ),
        enrolment = { server ->
            prefs.awayEnrolmentFor(server)?.let { com.domovoi.app.away.AwayChatCopy.enrolmentTag(it, prefs.deviceOwnerFor(server)?.id) }
        },
        log = { Log.w("AwayChats", it) },
        person = { prefs.deviceOwnerFor(it)?.id },
        // The house says another person's chats than this phone thinks it is: ask whose phone this is.
        onPersonMismatch = { askWhoseAgain() },
    )

    /** Admin on this phone (net/AdminSession.kt): the password signs in, the
     *  Bearer is held in memory only, and today's grant may be kept sealed
     *  under the phone's biometrics (net/AdminGrant.kt). One for the app,
     *  so a sign-in holds across screens. */
    val adminLocker = com.domovoi.app.data.BiometricGrantLocker(context.applicationContext)
    val admin = com.domovoi.app.net.AdminSession(
        api,
        com.domovoi.app.audiobooks.IdentityAdmission.fingerprintOf(identity),
        grants = prefs,
        locker = adminLocker,
        deviceId = { prefs.deviceId },
        marks = prefs,
    )
    val bus = StateBus(api, prefs)
    val player = PlayerController(context, api, prefs)

    /** The household's Music mix Autoplay default, by server (mix/MusicMix.kt):
     *  what Up next's switch shows until the person flips it on this phone. */
    val mixDefaults = com.domovoi.app.mix.MixDefaults()

    /** Listening history from the phone's own player: the outbox and its
     *  sending (listens/ListenLog.kt). The player calls its hooks. */
    val listens: com.domovoi.app.listens.ListenLog =
        com.domovoi.app.listens.ListenLog.forApp(context, api, prefs).also { player.listens = it }

    /** Books saved to the phone (audiobooks/BookStore.kt): the app's own
     *  storage, filesDir/audiobooks. */
    val books = BookStore.forApp(context)

    /** Announcements held for a room's call (alerts/HeldAnnouncements.kt). */
    val heldAnnouncements by lazy { com.domovoi.app.alerts.HeldAnnouncements.forApp(appContext) }

    /** The server the app talks to now, as books and their places know it. */
    fun activeServerScope(): ServerScope = ServerScope.of(prefs.serverUrl.value, prefs.pinForServer(prefs.serverUrl.value))

    /** One place per book on the phone, synced to the book's server
     *  (audiobooks/BookPositions.kt). */
    val bookPositions = PositionSync(
        store = PositionStore(java.io.File(context.filesDir, "audiobook-positions.json")),
        remote = {
            if (prefs.serverUrl.value.isBlank() || HouseholdLock.roomModeActive) null
            else ApiPositionRemote(api, prefs, activeServerScope())
        },
        person = { prefs.listenerPersonId.value },
    )

    private fun booksReconnected(context: Context) {
        scope.launch(Dispatchers.IO) {
            // Let the new network settle before asking the server.
            kotlinx.coroutines.delay(3_000)
            runCatching { BookDownloads.kickWaiting(context, books) }
            runCatching { bookPositions.pushAll(activeServerScope()) }
        }
    }

    /** Lyrics for what plays, household tier only (player/Lyrics.kt). */
    val lyrics = LyricsRepository(api)

    /** The connected server's user manual, kept per server
     *  (ui/screens/manual/ManualRepository.kt). */
    internal val manual = ManualRepository(api, java.io.File(context.filesDir, "manual"))

    /** Timer and reminder alerts: live notifications plus the local alarm
     *  mirror (alerts/TimerAlerts.kt). Started by DomovoiApplication. */
    val alerts = TimerAlerts(context, api, bus, prefs)

    /** The container guard: the shell's banner, the Containers screen and
     *  one notification per incident (alerts/IncidentAlerts.kt). Started by
     *  DomovoiApplication. */
    val containerAlerts = IncidentAlerts(context, api, bus, prefs)

    /** A screen something outside the UI asked for ("home" from a timer
     *  alert's tap, "containers" from a container incident's); AppShell
     *  navigates there and clears it. */
    val pendingRoute = MutableStateFlow<String?>(null)
    /** The Friend houses tab a notification asked for (a share's: "photos & files"), taken once by the screen. */
    val pendingFriendHouseTab = MutableStateFlow<com.domovoi.app.ui.screens.friendhouses.FhTab?>(null)

    /** The full player asked for from outside the UI (the Now Playing
     *  widget's tap, widget/NowPlayingWidgets.kt): DockedPlayer opens its
     *  sheet when there is something in it, and clears this. */
    val pendingPlayer = MutableStateFlow(false)

    /** Help steps sent by voice to this phone's owner: one notification
     *  each (alerts/HelpAlerts.kt). Started by DomovoiApplication. */
    val helpAlerts = HelpAlerts(context, api, bus, prefs)

    /** A phone room's battery running low: one notification per room
     *  (alerts/RoomBatteryAlerts.kt). Started by DomovoiApplication. */
    val batteryAlerts = RoomBatteryAlerts(context, api, bus, prefs)

    /** Friend Houses: the shell's availability gate and unread badge, and
     *  the notifications the background sync's tick posts
     *  (friendhouses/FriendHouses.kt). Started by DomovoiApplication. */
    val friendHouses = com.domovoi.app.friendhouses.FriendHouses(context, api, bus, prefs)

    /** Calls (1.6.0, calls/CallsController.kt): "Ring this phone at home",
     *  the incoming call and its audio. Opt-in; nothing runs until the
     *  person turns it on. */
    val calls = com.domovoi.app.calls.CallsController(
        context.applicationContext, api, prefs, identity,
        com.domovoi.app.dropin.DropinCallClient(context.applicationContext, api, prefs),
        awaySession = { away },
        readHouseCalls = { server ->
            // Read-only: what the house signed for this phone's own keys.
            val check = com.domovoi.app.away.AwayEnroll.checkStatus(
                awayHttp(), prefs.awayEnrolmentFor(server), awayTrust(server), pinned = prefs.awayPinFor(server),
            )
            com.domovoi.app.away.AwayEnroll.noteHouseOff(server, check.status)
            if (check.keys == com.domovoi.app.away.AwayKeyCheck.OURS &&
                com.domovoi.app.data.ServerCredentials.normalize(prefs.serverUrl.value) == server
            ) {
                com.domovoi.app.calls.HouseCallsRead(check.houseCalls)
            } else {
                null
            }
        },
    )

    /** The home-server chat a help notification's tap asked for (thread
     *  id, title); Chat opens it and clears it. */
    val pendingChatThread = MutableStateFlow<Pair<Long, String>?>(null)

    /** A new phone chat asked for (Settings → About, "Ask Domovoi for
     *  help" with no home-server chat to start); Chat opens one and clears it. */
    val pendingPhoneChat = MutableStateFlow(false)

    /** A chat something asked Chat to open ("Ask about this document" in
     *  Files): Chat opens it and clears it. */
    /** Away chat's stage clock and "Try now" state, for the list and the
     *  conversation alike (ui/stage/). */
    val awayStage = com.domovoi.app.ui.stage.ChatStageState()

    val pendingChat = MutableStateFlow<com.domovoi.app.ui.screens.chat.ChatOpenRequest?>(null)

    /** Phone files on their way to the server ("Your device" → upload),
     *  by row; they run in [scope], so leaving the page doesn't stop one. */
    val uploads = PhoneUploads()

    /** App-lifetime scope for fire-and-forget work that must outlive a
     *  composable (e.g. the video position save on player dispose). */
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)

    /** Listening along (1.5.0, listenalong/ListenAlong.kt): this phone
     *  playing a room's music itself. Its stream has an ExoPlayer of its
     *  own; the phone's player and queue stay as they are underneath. */
    val listenEngine = com.domovoi.app.listenalong.ExoListenEngine(context, api.http)
    val listenAlong = com.domovoi.app.listenalong.ListenAlong(
        api = com.domovoi.app.listenalong.HttpListenAlongApi(api),
        deviceId = { prefs.deviceId },
        scope = scope,
        engine = listenEngine,
        host = object : com.domovoi.app.listenalong.ListenAlong.Host {
            override fun handOver() = player.handOverForListening()
        },
    )

    /** The media session's player while listening along (PlaybackService). */
    /** A kids' room listen-in from this phone (1.6.0, dropin/KidsListenClient.kt). */
    val kidsListen: com.domovoi.app.dropin.KidsListenClient by lazy {
        com.domovoi.app.dropin.KidsListenClient(appContext, api, prefs, admin, scope)
    }

    val listenAlongPlayer: com.domovoi.app.listenalong.ListenAlongPlayer by lazy {
        com.domovoi.app.listenalong.ListenAlongPlayer(
            listenEngine.player, listenAlong,
            send = { action -> scope.launch { listenAlong.control(action)?.let { listenNotices.tryEmit(it) } } },
            onLeave = { listenAlong.leave() },
        ).also { p ->
            scope.launch { listenAlong.state.collect { p.refresh() } }
        }
    }

    /** A control sent from the notification that the house refused. */
    val listenNotices = kotlinx.coroutines.flow.MutableSharedFlow<String>(extraBufferCapacity = 4)

    /** The saved books as every screen shows them, re-read whenever
     *  [books] changes (audiobooks/SavedShelf.kt). */
    val savedShelf = SavedShelf(books, scope)

    /** `device_owner_changed` frames heard while a claim made here is in
     *  flight (net/DeviceRegistry.kt OwnerFrames; ThisPhone's claimHere). */
    val ownerFrames = com.domovoi.app.net.OwnerFrames()

    /**
     * Claim approval (1.5.0, net/ClaimApproval.kt): this phone's own request
     * ("Ask Sam's devices", "Someone new", confirming its device key), read
     * every 3 s while it waits, outliving the screens.
     */
    val claimAsk: com.domovoi.app.net.ClaimAsker by lazy {
        com.domovoi.app.net.ClaimAsker(
            ClaimAskHttp(), ClaimAskStore(), launch = { block -> scope.launch { block() } },
            onScreen = { onScreen },
        )
    }

    /** The app is on screen (MainActivity's onStart/onStop): the asker's
     *  loop and the "someone is waiting" minute's re-read run only then;
     *  off screen, the background tick reads. */
    @Volatile
    var onScreen: Boolean = false

    /** Someone waiting for an admin's yes (1.5.1, alerts/ClaimWaitingAlerts.kt):
     *  the hint beside the approval cards and an admin phone's notification.
     *  Started by DomovoiApplication. */
    val claimWaiting: com.domovoi.app.alerts.ClaimWaitingAlerts by lazy {
        com.domovoi.app.alerts.ClaimWaitingAlerts(context, api, bus, prefs, admin, { claimAsk }, { onScreen })
    }

    /** After a start or a registration at [server]: an ask the house still
     *  holds for this phone (a "Someone new" one can wait days) is taken up
     *  again, and a yes that came meanwhile collected (ClaimAsker.resumeOwn).
     *  Only with a device key there: nothing else proves the asker. */
    fun resumeOwnAsk(server: String) {
        if (server.isBlank() || !prefs.holdsDeviceKey(server) || claimAsk.state.value != null) return
        scope.launch { runCatching { claimAsk.resumeOwn(com.domovoi.app.data.ServerCredentials.normalize(server)) } }
    }

    /** A request for some person came, went or ran out (`claim_request`):
     *  the approval cards of that person's devices read again. */
    val claimRequestEvents = kotlinx.coroutines.flow.MutableSharedFlow<com.domovoi.app.net.ClaimEvent.RequestChanged>(
        extraBufferCapacity = 16,
    )

    /** "Someone asked to replace this phone's key" (request ids), heard while
     *  this phone holds the key: it may say no. */
    val keyReplaceAsks = MutableStateFlow<List<String>>(emptyList())

    /** The asker's calls, for the server each request was made at; a
     *  `device_key` request's own calls present the key it was handed. */
    private inner class ClaimAskHttp : com.domovoi.app.net.ClaimAskApi {
        private fun path(server: String, id: String? = null): String =
            "/api/devices/${com.domovoi.app.net.encodePathSegment(prefs.deviceIdFor(server))}/claim-requests" +
                (id?.let { "/$it" } ?: "")

        private fun headers(server: String) = com.domovoi.app.net.claimHeaders(prefs.deviceIdFor(server), prefs.claimKeyFor(server))

        private suspend fun <T> presenting(server: String, pendingKey: String?, block: suspend () -> T): T =
            if (pendingKey == null) block()
            else kotlinx.coroutines.withContext(com.domovoi.app.net.PendingDeviceKey(server, pendingKey)) { block() }

        override suspend fun ask(server: String, body: kotlinx.serialization.json.JsonObject, pendingKey: String?) =
            presenting(server, pendingKey) {
                api.post(path(server), body, headers = headers(server), onlyTo = server)
                    as? kotlinx.serialization.json.JsonObject ?: throw java.io.IOException("unexpected answer from the house")
            }

        override suspend fun read(server: String, requestId: String, pendingKey: String?): kotlinx.serialization.json.JsonObject {
            require(com.domovoi.app.net.isRequestId(requestId))
            // The house's own `device_owner_changed` for a collection goes out
            // before this answer: it waits for it (OwnerFrames), and the
            // answer is kept whatever changed meanwhile (its claim key comes once).
            ownerFrames.claimStarted()
            var collected = false
            try {
                val text = presenting(server, pendingKey) {
                    api.raw("GET", path(server, requestId), headers = headers(server), onlyTo = server, dropIfIdentityChanged = false)
                }
                val obj = com.domovoi.app.net.DomovoiJson.parseToJsonElement(text) as? kotlinx.serialization.json.JsonObject
                    ?: throw java.io.IOException("unexpected answer from the house")
                collected = "claim_key" in obj
                // The claim key comes once: frames wait for it to be stored,
                // under a hold of its own for this request id (ended by
                // `collected`, or by itself after a while).
                if (collected) ownerFrames.holdCollection(requestId)
                return obj
            } finally {
                // This read's own watch ends here, always (R7F-ANDROID-ID-6).
                claimEnded(refused = !collected)
            }
        }

        override suspend fun cancel(server: String, requestId: String, pendingKey: String?) {
            require(com.domovoi.app.net.isRequestId(requestId))
            presenting(server, pendingKey) { api.delete(path(server, requestId), headers = headers(server), onlyTo = server) }
        }

        override suspend fun listOwn(server: String): List<kotlinx.serialization.json.JsonObject> {
            val text = api.raw("GET", path(server), headers = headers(server), onlyTo = server)
            return (com.domovoi.app.net.DomovoiJson.parseToJsonElement(text.ifBlank { "[]" }) as? kotlinx.serialization.json.JsonArray)
                .orEmpty().mapNotNull { it as? kotlinx.serialization.json.JsonObject }
        }
    }

    /** What the asker's answers do to this phone. */
    private inner class ClaimAskStore : com.domovoi.app.net.ClaimAskHooks {
        override suspend fun collected(state: com.domovoi.app.net.AskState, answer: kotlinx.serialization.json.JsonObject) {
            // The read that carried the key started a frame watch (ClaimAskHttp.read).
            try {
                val server = state.server
                val row = (answer["device"] as? kotlinx.serialization.json.JsonObject) ?: kotlinx.serialization.json.buildJsonObject {
                    answer["person_id"]?.let { put("owner_person_id", it) }
                    answer["claim_key"]?.let { put("claim_key", it) }
                }
                val newId = (row["owner_person_id"] as? kotlinx.serialization.json.JsonPrimitive)?.content?.toLongOrNull()
                val before = prefs.deviceOwnerFor(server)
                val store: suspend () -> Unit = { com.domovoi.app.net.storeCollectedClaim(prefs, server, row) }
                if (before != null && before.id != newId) {
                    // Away from a person (warned before the ask): the one
                    // blocking refresh, and the on-phone chats answer.
                    refreshForPerson(before.name) {
                        store()
                        if (state.deleteChats) deletePhoneChats()
                    }
                } else {
                    store()
                }
                if (newId != null) offerAwayAfterClaim(server)
                // No row in the answer: the registration says whose it is.
                if (answer["device"] !is kotlinx.serialization.json.JsonObject) askWhoseAgain()
            } finally {
                collectionEnded(state.requestId, refused = false)
            }
        }

        override suspend fun holdPendingKey(server: String, key: String, requestId: String): Boolean =
            kotlinx.coroutines.withContext(Dispatchers.IO) { prefs.rememberPendingDeviceKey(server, key, requestId) }

        override fun pendingKey(server: String): Pair<String, String>? = prefs.pendingDeviceKeyFor(server)

        override suspend fun promotePendingKey(server: String) {
            kotlinx.coroutines.withContext(Dispatchers.IO) { prefs.promotePendingDeviceKey(server) }
            // The registration with the new key: `device_key_ok: true`.
            askWhoseAgain()
        }

        override fun dropPendingKey(server: String) {
            scope.launch(Dispatchers.IO) { prefs.rememberPendingDeviceKey(server, null, null) }
        }
    }

    init {
        // What waits on the phone for a house goes with the house (forgotten,
        // unpaired, away chat turned off here, revoked). Before anything can
        // wipe.
        com.domovoi.app.away.AwayLinks.onHouseGone(awayKept::forget)
        com.domovoi.app.away.AwayLinks.onHouseGone(awayChats::forget)
        com.domovoi.app.away.AwayLinks.onEnrolmentEnded(awayChats::forget)
        // Another person on this phone: what was saved for the last one goes.
        awayChats.followPerson(prefs.personScope)
        awayKept.submit { purge() }
        scope.launch(Dispatchers.IO) {
            runCatching { awayChats.purge(prefs.knownServers.value.map { it.url } + prefs.serverUrl.value) }
        }
        // What the last person wrote and didn't send is not the next one's.
        prefs.onOwnerLeft { server ->
            awayKept.forget(server)
            awayChats.forget(server)
            com.domovoi.app.ui.screens.chat.awayUnsentShelf.forget(server)
        }
        // Away chat's Tor client-auth key in plain text, left behind when
        // the process was killed while Tor ran (R7-TOR-3): gone before any
        // away session can exist. With no enrolment left, Tor's state and
        // cache go too (away/AwayTorFiles.kt).
        runCatching { com.domovoi.app.away.AwayTorFiles.clearAuth(appContext.filesDir) }
        if (!prefs.holdsAnyAway()) {
            scope.launch(Dispatchers.IO) {
                if (!prefs.holdsAnyAway()) runCatching { com.domovoi.app.away.AwayTorFiles.clearAll(appContext.filesDir) }
            }
        }
        // The person files in the cache (chat documents, shared drafts and
        // documents, server files opened elsewhere) are transient: whoever
        // the phone was when the process ended, they go at start.
        scope.launch(Dispatchers.IO) { com.domovoi.app.net.PersonFiles.clear(appContext.cacheDir) }
        // A forgotten server's listens still waiting in the outbox go with
        // it (R7-APP-6), as on the iPhone.
        prefs.onServerForgotten { server -> listens.forgetServer(server) }
        // Its calls opt-ins and notes go too (the ring key goes in Prefs).
        prefs.onServerForgotten { server -> calls.forgetServer(server) }
        // Phone backup's choice, folders, "started" answer and report for the
        // forgotten house (R8-ANDROID-FIXES-6); other houses' stay.
        prefs.onHouseForgotten { fingerprint ->
            scope.launch(Dispatchers.IO) {
                runCatching {
                    com.domovoi.app.backup.PhoneBackupJobs.store(appContext)
                        .forgetHouse(com.domovoi.app.backup.BackupStore.houseKey(fingerprint))
                    com.domovoi.app.backup.PhoneBackupJobs.refreshAuto(appContext)
                }
            }
        }
        player.bookPositions = bookPositions
        // Up next on the phone itself (player/PhoneUpNext.kt): the server
        // the app talks to keeps a session for this phone's queue. Only
        // while paired, never in room mode.
        player.upNext = PhoneUpNext(
            api = HttpUpNextApi(api) { prefs.deviceId },
            host = player.upNextHost,
            env = object : PhoneUpNext.Env {
                override fun server() = prefs.serverUrl.value
                override fun paired() = prefs.isPaired() && !com.domovoi.app.net.HouseholdLock.roomModeActive
                override fun deviceId() = prefs.deviceId
                override fun autoplayChoice() = prefs.upNextAutoplay.value
                override fun autoplayDefault(server: String) = mixDefaults.autoplayFor(server)
                override fun saveAutoplay(on: Boolean) = prefs.setUpNextAutoplay(on)
                override fun listenerPick(server: String) = prefs.listenerPickFor(server)
                override fun shared(server: String) = prefs.sharedHere(server)
                override fun setListener(personId: String?) = prefs.setListenerPersonId(personId)
            },
            launch = { block -> scope.launch { block() } },
        )
        // What the phone queued from a server belongs to that server
        // (player/ServerScope.kt): the player hears which server the app
        // talks to — by its pinned identity, else its address — now, and on
        // every change, and clears the old one's media on a move to another.
        player.serverChanged(ServerScope.of(prefs.serverUrl.value, prefs.pinForServer(prefs.serverUrl.value)))
        scope.launch {
            combine(prefs.serverUrl, prefs.identityPins) { url, pins ->
                ServerScope.of(url, IdentityGate.pinKey(url)?.let { pins[it] })
            }.distinctUntilChanged().collect { player.serverChanged(it) }
        }
        // Listening along: the phone never plays its own music (or casts)
        // while listening, so its own starting leaves; and the stream
        // belongs to the house it came from, so another server ends it here.
        scope.launch { player.isPlaying.collect { if (it) listenAlong.ownPlaybackStarted() } }
        scope.launch { player.target.collect { if (it is com.domovoi.app.player.PlayTarget.Room) listenAlong.ownPlaybackStarted() } }
        scope.launch {
            prefs.serverUrl.collect { url ->
                val pinned = (listenAlong.api as? com.domovoi.app.listenalong.HttpListenAlongApi)?.pinned
                if (pinned != null && pinned != url) listenAlong.drop()
            }
        }
        // Calendar sharing's jobs follow the active, paired server
        // (calendarshare/CalendarShareWork.kt): matched to it at start, and
        // a send or delete owed to a server goes when the app is back on it.
        val appContext = context.applicationContext
        scope.launch {
            var first = true
            combine(prefs.serverUrl, prefs.deviceToken) { url, token ->
                com.domovoi.app.data.ServerCredentials.normalize(url) to !token.isNullOrBlank()
            }.distinctUntilChanged().collect {
                kotlinx.coroutines.withContext(Dispatchers.IO) {
                    runCatching {
                        if (first) com.domovoi.app.calendarshare.CalendarShare.schedule(appContext)
                        else com.domovoi.app.calendarshare.CalendarShare.serverChanged(appContext)
                    }
                }
                first = false
            }
        }
        // A cover changed on the server (V059 `library.cover.changed`): the
        // tracks it names take their new version (player/CoverArt.kt), so
        // every cover on screen redraws, and the phone's queue (and with it
        // the notification's artwork) moves to the new picture. Only the
        // active server's events count; a switch forgets the old versions.
        scope.launch { prefs.serverUrl.collect { com.domovoi.app.player.CoverArt.serverIs(it) } }
        // Who the phone's requests are made as changed (a claim, "not me",
        // a server switch or forget, an unpair, a new token, room mode):
        // every per-person cache outside the screens goes at once, before
        // the change returns (net/PersonScope.kt; the screens drop theirs
        // through rememberApi and ForgetOnIdentityChange).
        prefs.personScope.onChange { old, new ->
            // Owner decision: any change of owner (not me, claiming someone
            // else, the house moving or releasing the phone; not a first
            // claim on a phone that was nobody's) ends the admin sign-in,
            // the hour's session and the kept day grant alike.
            if (com.domovoi.app.net.PersonScope.personLeft(old, new)) {
                com.domovoi.app.net.AdminSessions.ownerChanged()
                // "Who's using this phone?" asks the next person, whatever
                // the last one said to it.
                prefs.setWhoSnooze(old.server, null)
            }
            clearPersonCaches(appContext)
            // A finished ask's line ("This phone is Alex's now") is over.
            claimAsk.ownerChanged()
            // The phone stopped being someone's without a "not me" here (an
            // admin, another device's claim, the house's event): the same
            // blocking refresh, up before anything can draw.
            personRefresh.onIdentityChange(old, new)
        }
        com.domovoi.app.net.HouseholdLock.onChange { prefs.identityTouched() }
        // A room phone closes its ringing line (calls/).
        com.domovoi.app.net.HouseholdLock.onChange { calls.roomModeChanged() }
        // A kids' room listen-in ends when this phone becomes a room, or
        // moves to another server (R8-ANDROID-UI-B-2).
        com.domovoi.app.net.HouseholdLock.onChange { kidsListen.roomModeChanged(com.domovoi.app.net.HouseholdLock.roomModeActive) }
        scope.launch { prefs.serverUrl.collect { kidsListen.serverChanged(it) } }
        // The house says whose this phone is changed (an admin, another
        // device's claim): `{type, device_id, owner_person_id}`, the fields
        // at the frame's top level (ev.payload, StateBus). A frame naming
        // the owner this phone already holds changes nothing and is ignored
        // BEFORE anything is read again (claim approval, section 11): the
        // phone's own claim echo does nothing. Any other frame for this
        // phone reads what was read for the person again at once
        // (PersonScope.invalidate: no blocking screen) and asks again whose
        // the phone is, retried a few times; that answer goes through the
        // identity clear (the full refresh if the owner moved). One heard
        // while a claim made here is in flight waits for it ([ownerFrames]:
        // asked about only if the claim is refused).
        scope.launch {
            bus.events.collect { ev ->
                if (ev.type != com.domovoi.app.net.DEVICE_OWNER_CHANGED_EVENT) return@collect
                val active = prefs.serverUrl.value
                val held = prefs.deviceOwnerFor(active)?.id
                if (!com.domovoi.app.net.ownerFrameNeedsAsk(ev.type, ev.payload, ev.server, active, prefs.deviceId, held)) return@collect
                if (!ownerFrames.frame()) return@collect
                prefs.personScope.invalidate()
                askWhoseAgain()
            }
        }
        // Claim approval's frames (ids only, top level): this phone's own
        // request was answered (read it now); a person's requests changed
        // (their devices' cards read again); someone asked to replace this
        // phone's key (it may say no).
        scope.launch {
            bus.events.collect { ev ->
                if (ev.type !in com.domovoi.app.net.CLAIM_EVENTS) return@collect
                if (!com.domovoi.app.net.sameServer(ev.server, prefs.serverUrl.value)) return@collect
                when (val ce = com.domovoi.app.net.claimEvent(ev.type, ev.frame)) {
                    is com.domovoi.app.net.ClaimEvent.Answered -> {
                        keyReplaceAsks.value = keyReplaceAsks.value - ce.requestId
                        if (ce.deviceId == prefs.deviceId && claimAsk.isMine(ce.requestId)) claimAsk.poll()
                    }
                    is com.domovoi.app.net.ClaimEvent.RequestChanged -> claimRequestEvents.tryEmit(ce)
                    is com.domovoi.app.net.ClaimEvent.KeyReplaceRequested ->
                        if (ce.deviceId == prefs.deviceId && !claimAsk.isMine(ce.requestId) && prefs.holdsDeviceKey(prefs.serverUrl.value) &&
                            ce.requestId !in keyReplaceAsks.value
                        ) {
                            keyReplaceAsks.value = keyReplaceAsks.value + ce.requestId
                        }
                    null -> {}
                }
            }
        }
        // A `device_key` ask this phone still holds a key for (the app was
        // closed while it waited): read it again, and wait on.
        scope.launch {
            val server = prefs.serverUrl.value
            if (server.isNotBlank() && prefs.pendingDeviceKeyFor(server) != null) {
                runCatching { claimAsk.resumeDeviceKey(server, prefs.keyPendingAt(server)?.personName.orEmpty()) }
            }
        }
        scope.launch {
            bus.events.collect { ev ->
                if (ev.type != com.domovoi.app.player.CoverArt.COVER_CHANGED_EVENT) return@collect
                val moved = com.domovoi.app.player.CoverArt.onCoverChanged(ev.server, prefs.serverUrl.value, ev.payload)
                if (moved.isNotEmpty()) player.coversChanged()
            }
        }
    }

    /**
     * The per-person caches that live outside the screens, cleared when who
     * the phone is changes (net/PersonScope.kt). Runs on the thread that
     * made the change, before it returns; disk goes on a background thread.
     */
    @OptIn(coil.annotation.ExperimentalCoilApi::class) // the disk cache's clear()
    private fun clearPersonCaches(context: Context) {
        // Away chat: the link opened as the old identity, the pictures held
        // from its chats, and the AI-off notice it heard (away/AwayLinks.kt).
        com.domovoi.app.away.AwayLinks.stopAll()
        // A chat something asked Chat to open (a help notification's tap,
        // Files' "ask about this"): the previous person's thread.
        pendingChatThread.value = null
        if (pendingChat.value?.place == com.domovoi.app.ui.screens.chat.ChatPlaceKind.Server.key) pendingChat.value = null
        // The state socket was opened as the old identity.
        bus.identityChanged()
        // Help notifications name (and open) the previous person's chats.
        com.domovoi.app.alerts.HelpNotifier.withdrawAll(context)
        // Pictures read with the old identity (a private chat's photos, a
        // person's files) stay in Coil's memory and disk caches by URL.
        val images = runCatching { coil.Coil.imageLoader(context) }.getOrNull()
        runCatching { images?.memoryCache?.clear() }
        diskClear = scope.launch(Dispatchers.IO) {
            runCatching { images?.diskCache?.clear() }
            com.domovoi.app.net.PersonFiles.clear(context.cacheDir)
        }
    }

    /** The server's notice after a face was forgotten or a person deleted,
     *  until dismissed (ui/screens/photos/HouseNoticeCard). */
    internal val houseNotice = kotlinx.coroutines.flow.MutableStateFlow<com.domovoi.app.ui.screens.photos.HouseNotice?>(null)

    /** The house and asker now: read before a request, checked after. */
    internal fun houseKey() =
        com.domovoi.app.ui.screens.photos.HouseKey(prefs.serverUrl.value, prefs.personScope.generation.value)

    /** Whether the phone holds on-phone chats (assistant/PhoneChats.kt):
     *  the question a person changing whose this phone is gets asked. */
    suspend fun phoneChatsHeld(): Boolean =
        kotlinx.coroutines.withContext(Dispatchers.IO) { runCatching { com.domovoi.app.assistant.PhoneChats.held(appContext.filesDir) }.getOrDefault(false) }

    /**
     * Delete every on-phone chat for good: ONLY when a person at the phone
     * changed whose it is and answered "Delete" (ThisPhone's claimHere).
     * Never on a change nobody here made (an admin, the house's event).
     */
    suspend fun deletePhoneChats() {
        // The assistant's own clear, when it is up, so what it shows goes too.
        if (assistantLazy.isInitialized()) runCatching { assistant.clearAll() }
        kotlinx.coroutines.withContext(Dispatchers.IO) {
            runCatching { com.domovoi.app.assistant.PhoneChats.deleteAll(appContext.filesDir) }
        }
    }

    /** A collection read for [requestId] was stored (ClaimAskStore): its
     *  hold ends, if it had one ([com.domovoi.app.net.OwnerFrames]). */
    fun collectionEnded(requestId: String, refused: Boolean) {
        if (ownerFrames.collectionEnded(requestId, refused)) {
            prefs.personScope.invalidate()
            askWhoseAgain()
        }
    }

    /** A claim made here ended: when it was refused and the house said
     *  meanwhile that whose this phone is changed, ask now. */
    fun claimEnded(refused: Boolean) {
        if (ownerFrames.claimEnded(refused)) {
            prefs.personScope.invalidate()
            askWhoseAgain()
        }
    }

    /** Register again to hear whose this phone is now, retried a few times
     *  ([com.domovoi.app.net.OWNER_ASK_RETRY_MS]) when it fails. */
    fun askWhoseAgain() {
        scope.launch {
            com.domovoi.app.net.withRetries(com.domovoi.app.net.OWNER_ASK_RETRY_MS) {
                com.domovoi.app.net.registerDevice(this@AppContainer) != null
            }
        }
    }

    /** The last disk clear on its way ([clearPersonCaches]). */
    @Volatile
    private var diskClear: kotlinx.coroutines.Job? = null

    /**
     * The blocking refresh (owner decision core-0133; net/PersonScope.kt
     * PersonRefresh): its words while it runs, which the shell draws over
     * everything, taking every touch and the back button, until every
     * screen and cache is rebuilt for the new state.
     */
    private val personRefresh by lazy {
        com.domovoi.app.net.PersonRefresh(
            prefs.personScope,
            launch = { block -> scope.launch { block() } },
            settle = { player.settleForPersonChange() },
        ) {
            rebuildForPerson()
        }
    }
    val identityRefresh: kotlinx.coroutines.flow.StateFlow<String?> get() = personRefresh.line

    /**
     * "Not me", or claiming this phone for someone else, made on this phone
     * ([name]: whose it was): the blocking screen goes up FIRST, [change]
     * runs (the claim), and when it changed who the phone is, everything is
     * rebuilt before the screen comes down. Run it in [scope]: the screens
     * behind it are rebuilt, and a screen's own scope would be cancelled
     * with them.
     */
    suspend fun <T> refreshForPerson(name: String, change: suspend () -> T): T = personRefresh.around(name, change)

    /**
     * Behind the blocking screen, after the identity clear (which already
     * dropped every cache in memory, the screens' state, away chat, the
     * socket and the help notifications): what the phone queued from the
     * server as the person goes from the player and its media session, the
     * disk caches finish going, and the rebuilt screens get time to compose
     * and start their reads under the new state.
     */
    private suspend fun rebuildForPerson() {
        kotlinx.coroutines.withContext(Dispatchers.Main) { runCatching { player.personChanged() } }
        // The person's name the phone chat's prompt kept (data/HouseholdNames.kt).
        runCatching { householdNames.forgetListener(prefs.serverUrl.value) }
        // Bounded: a slow disk must not hold the blocking screen up for good.
        kotlinx.coroutines.withTimeoutOrNull(DISK_CLEAR_WAIT_MS) { diskClear?.join() }
        kotlinx.coroutines.delay(REBUILD_SETTLE_MS)
    }

    /**
     * Chat from away (1.5.0, away/): the house's chats over its away onion
     * while the phone is off the home network. Tor (Arti: ArtiTransport) runs only
     * while the chat screen holds this, and stops shortly after
     * (AwaySession). A connect that met silence, or a house that said
     * revoked / away_off, asks `GET /api/away/status` the next time the
     * phone is home (AWAY-CHAT-WIRE §8 item 8).
     */
    val away: com.domovoi.app.away.AwaySession by lazy {
        com.domovoi.app.away.AwaySession(
            transport = com.domovoi.app.away.ArtiTransport(appContext),
            // Each dial reads the active server once (currentServer) and every
            // callback below gets that server: a handshake can end 90 s later,
            // with another house active by then.
            enrolment = { server -> prefs.awayEnrolmentFor(server) },
            currentServer = { prefs.serverUrl.value },
            savedLine = { server -> prefs.awayNoteFor(server) },
            version = BuildConfig.VERSION_NAME,
            scope = scope,
            onSilence = { server, code ->
                prefs.setAwayRecheck(server, true)
                // Only a revoked phone drops its parked messages; a house that turned chat off may come back.
                if (code == "revoked") com.domovoi.app.away.AwayLinks.houseGone(server)
                // The house turned chat from away off: its saved chat list goes (a revoke wiped it above).
                if (code == "away_off") com.domovoi.app.away.AwayLinks.enrolmentEnded(server)
                when (code) {
                    "revoked" -> prefs.setAwayNote(server, com.domovoi.app.away.AwayText.NOT_SET_UP)
                    "away_off" -> prefs.setAwayNote(server, com.domovoi.app.away.AwayText.AWAY_OFF)
                }
            },
            onReady = { server -> prefs.setAwayState(server, "ready") },
            onAnswered = { server -> com.domovoi.app.away.AwayEnroll.noteHouseAnswered(prefs, null, server) },
            pinned = { server -> prefs.awayPinFor(server) != null },
            // A DAC2 handshake completed with a house not pinned yet: pinned now,
            // and on disk before the connection is handed out (a kill right
            // after the handshake must not lose it).
            onHybrid = { server -> prefs.rememberAwayPinDurably(server, com.domovoi.app.away.AwayPin()) },
            onConnected = { server, hybrid ->
                prefs.setAwayPqState(server, com.domovoi.app.away.AwayPqState.afterConnection(prefs.awayPqStateFor(server), hybrid))
            },
        )
    }

    /** Away chat's setup calls for the active server (away/AwayEnroll.kt). */
    fun awayHttp(): com.domovoi.app.away.AwayHttp =
        com.domovoi.app.away.ApiAwayHttp(api, prefs.serverUrl.value, prefs.deviceId)

    /** What [server]'s signed away answers are checked against (R7-TOR-1):
     *  this phone's device id there and the server identity it pinned. */
    fun awayTrust(server: String = prefs.serverUrl.value): com.domovoi.app.away.AwayTrust =
        com.domovoi.app.away.AwayTrust(prefs.deviceIdFor(server), prefs.pinForServer(server)?.public_key)

    /** A server just paired on this phone, or someone just claimed it as
     *  theirs ("this is me", core-0092): the shell offers away chat once for
     *  it (ui/screens/settings/AwayChatCard.kt). Carries the server's address. */
    val awayOffer = MutableStateFlow<String?>(null)

    /** Someone claimed this phone at [server]: offer chat from away, unless
     *  it is set up there already (awayOfferOnClaim). */
    fun offerAwayAfterClaim(server: String) {
        if (com.domovoi.app.ui.screens.settings.awayOfferOnClaim(prefs.holdsAway(server))) awayOffer.value = server
    }

    /** Developer options (data/DeveloperOptions.kt): the benchmark and the
     *  assistant's timings, off for a household until the app version is
     *  tapped seven times; on from the start in a debug build. Kept in
     *  [prefs]. Nothing to show, so never on, without the on-device
     *  assistant (a 32-bit install). */
    val developerOptions: DeveloperOptions by lazy {
        DeveloperOptions(
            prefs,
            debugBuild = (context.applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE) != 0,
            available = AssistantSupport.available,
        )
    }

    /** The on-device assistant's benchmark (Settings → About & updates → developer
     *  options; M0 of the phone assistant). Built on first use. Its only
     *  network use is the
     *  model download the user starts, on a copy of the app's client WITHOUT
     *  the household token (the models come from public hosts): the same
     *  redirect and cleartext rules, no device token. */
    private val benchLazy: Lazy<AssistantBench> = lazy {
        AssistantBench(context, modelDownloader, phoneVoice, beforeLlmLoad = { if (assistantLazy.isInitialized()) assistant.unload() })
    }
    val assistantBench: AssistantBench by benchLazy

    /** The on-device assistant (assistant/AssistantController.kt): its model
     *  download, the language model in memory and the on-phone
     *  conversations. Built on first use. It never touches the network; the
     *  download job does, through [modelDownloader]. It and the benchmark
     *  each free the other's copy of the model before loading their own. */
    private val assistantLazy: Lazy<AssistantController> = lazy {
        AssistantController.forApp(
            context,
            beforeLoad = { if (benchLazy.isInitialized()) assistantBench.releaseModel() },
            // The phone's own voice for spoken replies (Settings -> Voice),
            // opened without asking any server.
            phoneVoice = { phoneVoice.openOnPhone() },
            headsUp = headsUp,
            lookups = phoneLookups(context),
            phone = { settings -> phoneChatContext(context, settings) },
            // N2: the Clock app, the player, the saved songs, books and
            // videos. Nothing in it holds the server client.
            actions = { AppActionHost(context, player, books, bookPositions) },
        )
    }

    /** The room names and listener name this phone's screens last saw, per
     *  server (data/HouseholdNames.kt): the phone chat's prompt reads them,
     *  never the server. */
    val householdNames: HouseholdNames by lazy { HouseholdNames.forApp(context) }

    /**
     * What a phone chat may read (assistant/AppPhoneContext.kt, N1): the
     * player's state, whether the connection is up, the cached listener
     * name and the saved books, all as they are on the phone now. Never the
     * server's rooms or its timer mirror (owner, 2026-10-21: phone chats
     * answer about the phone only); nothing here hands it the server client.
     */
    internal fun phoneChatContext(context: Context, settings: AssistantSettings): PhoneContext = AppPhoneContext(
        context = context,
        settings = settings,
        nowPlaying = { PhoneChatFacts.nowPlaying(player) },
        sleepRemainingSec = { player.sleepRemainingSec.value },
        serverSet = { prefs.serverUrl.value.isNotBlank() },
        connected = { bus.connected.value },
        listener = { householdNames.listenerName(prefs.serverUrl.value, prefs.listenerPersonId.value) },
        savedBooks = { PhoneChatFacts.savedBooks(books, bookPositions) },
    )
    val assistant: AssistantController by assistantLazy

    /** This phone's answers to the heads-up before shaky results (documents
     *  plan D3; Settings → Chat): kept here, used by its own chats and sent
     *  with every message in its home-server chats. */
    val headsUp: com.domovoi.app.assistant.docs.HeadsUpStore by lazy {
        com.domovoi.app.assistant.docs.HeadsUpStore.forApp(context)
    }

    /** Phone chats' lookups (assistant/lookup/, part 5 W1), used only after
     *  the person's allow: at home the home server's own route (with the
     *  household token, to the home server only); away Wikipedia, or the
     *  person's own search sealed in the keystore. Those clients carry no
     *  token and no cookies (plainClient). */
    private fun phoneLookups(context: Context): com.domovoi.app.assistant.PhoneLookups {
        val version = runCatching { context.packageManager.getPackageInfo(context.packageName, 0).versionName }
            .getOrNull().orEmpty()
        val http = com.domovoi.app.assistant.lookup.plainClient()
        val lanHttp = com.domovoi.app.assistant.lookup.plainClient(publicOnly = false)
        val own = com.domovoi.app.assistant.lookup.PhoneOwnSearchStore(context)
        val away = {
            val o = own.own
            if (o != null) com.domovoi.app.assistant.lookup.OwnSearchLookup(http, version, o, lanHttp = lanHttp)
            else com.domovoi.app.assistant.lookup.WikipediaLookup(http, version)
        }
        val home = com.domovoi.app.assistant.lookup.HomeLookup(post = { path, body ->
            try {
                Triple(200, api.raw("POST", path, body.toRequestBody("application/json".toMediaType())), null)
            } catch (e: com.domovoi.app.net.ApiException) {
                Triple(e.status, e.body, e.refusal)
            }
        }, get = { path ->
            try {
                200 to api.raw("GET", path)
            } catch (e: com.domovoi.app.net.ApiException) {
                e.status to e.body
            }
        })
        return com.domovoi.app.assistant.PhoneLookups(
            own = own,
            away = away,
            plan = { com.domovoi.app.assistant.LookupPlan(if (api.answers()) home else null, away()) },
            test = { o -> com.domovoi.app.assistant.lookup.OwnSearchLookup(http, version, o, lanHttp = lanHttp).test() },
        )
    }

    /** The phone's own voice (Settings → Voices): Domovoi's Piper voice
     *  through the Kotlin phonemizer once downloaded, the server's "say it
     *  like" list from `GET /api/voice` (cached per server), Android's
     *  TextToSpeech until then. Built on first use. */
    val phoneVoice: PhoneVoice by lazy { PhoneVoice(context, api, prefs) }

    /** The model download's client, used by the download job
     *  (assistant/ModelDownloadWork.kt). */
    val modelDownloader: ModelDownloader by lazy {
        val modelHttp = api.http.newBuilder()
            .apply { interceptors().removeAll { it is DeviceAuthInterceptor } }
            .pingInterval(0, TimeUnit.SECONDS)
            .build()
        ModelDownloader(modelHttp)
    }

    /** "Report this reply"'s HTTPS destination, when the owner has set one
     *  (assistant/ReplyReport.kt REPORT_DESTINATION): no household token,
     *  no redirects. Built on first use. */
    val reportUpload: ReportUpload by lazy { ReportUpload(api.http) }
}

/** How long the blocking refresh stays up after the clear, at least: the
 *  rebuilt screens compose and start reading under it. */
private const val REBUILD_SETTLE_MS = 800L

/** The longest the blocking refresh waits for the disk caches to go. */
private const val DISK_CLEAR_WAIT_MS = 5_000L

val LocalApp = staticCompositionLocalOf<AppContainer> {
    error("AppContainer not provided")
}

/** Bottom-center toast, the web useToast() analog. Provided by the shell. */
val LocalToast = staticCompositionLocalOf<(String) -> Unit> { {} }
