package com.domovoi.app.data

import android.content.Context
import android.util.Log
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import com.domovoi.app.listens.ListenerPicks
import com.domovoi.app.net.AdminSessions
import com.domovoi.app.net.ClaimBook
import com.domovoi.app.net.DeviceKeyBook
import com.domovoi.app.net.DeviceOwner
import com.domovoi.app.net.HouseholdLock
import com.domovoi.app.net.IdentityGate
import com.domovoi.app.net.PersonScope
import com.domovoi.app.net.ServerIdentity
import com.domovoi.app.net.newDeviceId
import com.domovoi.app.net.TokenHealth
import com.domovoi.app.player.LyricsNudge
import com.domovoi.app.ui.shell.PhoneBar
import com.domovoi.app.ui.theme.ThemeMode
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.Serializable
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.builtins.MapSerializer
import kotlinx.serialization.builtins.serializer
import kotlinx.serialization.json.Json

private val Context.dataStore by preferencesDataStore(name = "domovoi")

/** A saved domovoi/dashboard endpoint the user can switch between. */
@Serializable
data class KnownServer(val url: String, val name: String? = null)

/**
 * App-level settings. Mirrors the web's localStorage keys:
 * domovoi-theme, domovoi-client-id, domovoi-listener-person — plus the server
 * base URL, which the browser gets for free from location.origin.
 *
 * What is kept where: everything but the household tokens in the plain
 * Preferences DataStore `domovoi`; the tokens in the [TokenVault] (sealed
 * under an Android Keystore key, A6-04). A plain `device_tokens` value
 * found in the DataStore at start — an install from before the vault, or
 * the test harness pairing the emulator — is swept into the vault and
 * removed.
 */
class Prefs(
    private val context: Context,
    private val vault: TokenVault = TokenVault(PrefsVaultStore(context), KeystoreSealer()) { Log.w(TAG, it) },
    /** The claim keys ("this is me", net/DeviceRegistry.kt), per server:
     *  sealed like the tokens, under a Keystore key of their own, in a file
     *  of their own (excluded from every backup and transfer). */
    private val claimVault: TokenVault = TokenVault(
        PrefsVaultStore(context, CLAIM_KEYS_FILE),
        KeystoreSealer(CLAIM_KEYS_ALIAS, CLAIM_KEYS_AAD),
    ) { Log.w(TAG, it.replace("token", "claim key")) },
    /** The calendar keys (calendarshare/: the key a server hands this phone
     *  with its first calendar snapshot, sent on every later one), per
     *  server: sealed under a Keystore key of their own, in a file of their
     *  own, outside every backup and transfer like everything here. */
    private val calendarKeyVault: TokenVault = TokenVault(
        PrefsVaultStore(context, CALENDAR_KEYS_FILE),
        KeystoreSealer(CALENDAR_KEYS_ALIAS, CALENDAR_KEYS_AAD),
    ) { Log.w(TAG, it.replace("token", "calendar key")) },
    /** The device keys (private chats, 1.5.0; net/DeviceKey.kt), per
     *  server: sealed under a Keystore key of their own, in a file of their
     *  own, outside every backup and transfer like the tokens. */
    private val deviceKeyVault: TokenVault = TokenVault(
        PrefsVaultStore(context, DEVICE_KEYS_FILE),
        KeystoreSealer(DEVICE_KEYS_ALIAS, DEVICE_KEYS_AAD),
    ) { Log.w(TAG, it.replace("token", "device key")) },
    /** Away chat's keys (1.5.0, away/AwayKeys.kt), per server: the Tor
     *  client-auth and Noise private keys with the house's answer, sealed
     *  under a Keystore key of their own, in a file of their own, outside
     *  every backup and transfer like the tokens. */
    private val awayVault: TokenVault = TokenVault(
        PrefsVaultStore(context, AWAY_KEYS_FILE),
        KeystoreSealer(AWAY_KEYS_ALIAS, AWAY_KEYS_AAD),
    ) { Log.w(TAG, it.replace("token", "away key")) },
    /** The ring keys (1.6.0 calls, calls/CallProof.kt), per server: the
     *  Ed25519 seed this phone signs the house's ring-key challenges with,
     *  sealed under a Keystore key of their own, in a file of their own,
     *  outside every backup and transfer like the device keys. */
    private val ringKeyVault: TokenVault = TokenVault(
        PrefsVaultStore(context, RING_KEYS_FILE),
        KeystoreSealer(RING_KEYS_ALIAS, RING_KEYS_AAD),
    ) { Log.w(TAG, it.replace("token", "ring key")) },
) : IdentityGate.PinStore, DeveloperOptions.Store, TokenHealth.RejectedBook, ClaimBook,
    com.domovoi.app.calendarshare.CalendarKeys, com.domovoi.app.net.GrantShelf, DeviceKeyBook,
    com.domovoi.app.away.AwayKeyBook, com.domovoi.app.away.AwayRecheckBook, com.domovoi.app.away.AwayStateBook, com.domovoi.app.net.ClaimWaitingBook, com.domovoi.app.net.AdminPhoneMarks {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    /** Who hears that a server was forgotten ([onServerForgotten]). */
    private val serverForgotten = java.util.concurrent.CopyOnWriteArrayList<(String) -> Unit>()

    /** Who hears that the person left a server ([onOwnerLeft]). */
    private val ownerLeft = java.util.concurrent.CopyOnWriteArrayList<(String) -> Unit>()
    private val houseForgotten = java.util.concurrent.CopyOnWriteArrayList<(String) -> Unit>()

    /** Who this phone's requests are made as on the active server, and the
     *  one place that says it changed (net/PersonScope.kt). Every write
     *  below that can change it ends with [identityTouched]. */
    val personScope = PersonScope(log = { Log.i(TAG, it) })

    private val kServer = stringPreferencesKey("server_url")
    private val kServers = stringPreferencesKey("known_servers")
    private val kTrusted = stringPreferencesKey("trusted_servers")
    /** The pre-vault home of the tokens; read once at start and removed. */
    private val kDeviceTokens = stringPreferencesKey("device_tokens")
    private val kIdentityPins = stringPreferencesKey("identity_pins")
    /** Today's admin grant (net/AdminGrant.kt): ciphertext under a
     *  biometric-gated Keystore key, with the server and identity it is
     *  bound to. Never the grant itself, a Bearer or the password. */
    private val kAdminGrant = stringPreferencesKey("admin_grant")
    /** Servers (by pin key) whose trust decision was taken with the identity
     *  in view — pinned from the dialog, or recorded as offering none. */
    private val kTrustDecided = stringPreferencesKey("trust_decisions")
    /** Servers (by normalised address) that refused the token this phone
     *  holds for them (net/TokenHealth.kt). No token or hash is kept here:
     *  any change to a server's token clears its entry. */
    private val kRejectedTokens = stringPreferencesKey("rejected_tokens")
    private val kTheme = stringPreferencesKey("theme_mode")
    private val kDeviceId = stringPreferencesKey("client_id")
    /** The device id per server where it is not [kDeviceId]: a server whose
     *  device key this phone lost gets a new one (net/DeviceKey.kt). Not a
     *  secret: the id is sent on every queue add. */
    private val kDeviceIds = stringPreferencesKey("device_ids")
    /** The one "listening as" pick from before 2026-11-12 (all servers);
     *  moved into [kListenerPicks] for the active server at start. */
    private val kListener = stringPreferencesKey("listener_person")
    /** "Listening as", per server: a person id, "none" (the household on
     *  purpose), or absent (follow whose the phone is). */
    private val kListenerPicks = stringPreferencesKey("listener_picks")
    private val kOwners = stringPreferencesKey("owner_people")
    /** Whose the phone is, per server, as the server last answered
     *  (net/DeviceRegistry.kt): id, name, when it claimed. */
    private val kDeviceOwners = stringPreferencesKey("device_owners")
    private val kSharedScreens = stringPreferencesKey("shared_screens")
    private val kLyricsPanelOpen = booleanPreferencesKey("lyrics_panel_open")
    private val kLyricsSheetOpen = booleanPreferencesKey("lyrics_sheet_open")
    private val kLyricsRoomNudge = stringPreferencesKey("lyrics_room_nudge")
    private val kPreferLocal = booleanPreferencesKey("prefer_local")
    /** Photos' Timeline order, as the browser keeps it ("newest" / "oldest"). */
    private val kPhotosSort = stringPreferencesKey("domovoi.sort.photos")
    private val kUpNextAutoplay = booleanPreferencesKey("up_next_autoplay")
    private val kPhoneFolders = stringPreferencesKey("phone_folders")
    private val kPhoneBar = stringPreferencesKey("phone_bar")
    private val kNavGroupsOpen = stringPreferencesKey("nav_groups_open")
    private val kChatPlace = stringPreferencesKey("chat_place")
    private val kChatServerShareSeen = booleanPreferencesKey("chat_server_share_seen")
    private val kChatPrivateNoteSeen = booleanPreferencesKey("chat_private_note_seen")
    private val kChatPins = stringPreferencesKey("chat_pins")
    private val kVoiceChoice = stringPreferencesKey("voice_choice")
    private val kVoiceInfo = stringPreferencesKey("voice_server_info")
    private val kDeveloperOptions = booleanPreferencesKey("developer_options")
    /** Away chat (away/): servers whose away link went silent (or said
     *  revoked / away_off) and want `GET /api/away/status` asked at home;
     *  the line to show for each until then; servers whose offer after
     *  pairing was answered. No key in any of them. */
    private val kAwayRecheck = stringPreferencesKey("away_recheck")
    private val kAwayNotes = stringPreferencesKey("away_notes")
    private val kAwayOffered = stringPreferencesKey("away_offered")
    private val kAwayPins = stringPreferencesKey("away_pq_pins")
    private val kAwayPqStates = stringPreferencesKey("away_pq_states")
    /** Servers (by normalised address) whose registration last answered
     *  `device_key_ok: false` (core-0131): this phone needs an admin to
     *  reconnect it to its chats there. No key in it. */
    private val kReconnectNeeded = stringPreferencesKey("reconnect_needed")
    /** "Who's using this phone?" → "Not now", per server: when (epoch ms).
     *  Kept on the phone; the card shows again after 7 days, or when the
     *  phone stops being someone's (net/ClaimApproval.kt). */
    private val kWhoSnooze = stringPreferencesKey("who_snooze")
    /** Claim approval, 1.5.1 (net/ClaimWaiting.kt), per server: the
     *  `latest_at` the "someone is waiting for an admin" notification was
     *  last posted for (never twice for one, across restarts), the one its
     *  in-app hint was dismissed at, and the servers this phone signed in
     *  as admin at and hasn't signed out of. Times and addresses only. */
    private val kClaimNotified = stringPreferencesKey("claim_waiting_notified")
    private val kClaimDismissed = stringPreferencesKey("claim_waiting_dismissed")
    private val kAdminPhones = stringPreferencesKey("admin_phone_servers")

    private val _serverUrl = MutableStateFlow("")
    val serverUrl: StateFlow<String> = _serverUrl

    private val _knownServers = MutableStateFlow<List<KnownServer>>(emptyList())
    val knownServers: StateFlow<List<KnownServer>> = _knownServers

    /** Servers the user confirmed in the picker (ServerCredentials). */
    private val _trustedServers = MutableStateFlow<Set<String>>(emptySet())
    val trustedServers: StateFlow<Set<String>> = _trustedServers

    /** Household device token of the ACTIVE server; null = not paired yet. */
    private val _deviceToken = MutableStateFlow<String?>(null)
    val deviceToken: StateFlow<String?> = _deviceToken
    private var deviceTokens: Map<String, String> = emptyMap()

    /** Each server's pinned identity, by [IdentityGate.pinKey] (A6-03). */
    private val _identityPins = MutableStateFlow<Map<String, ServerIdentity.Pin>>(emptyMap())
    val identityPins: StateFlow<Map<String, ServerIdentity.Pin>> = _identityPins

    @Volatile
    private var trustDecided: Set<String> = emptySet()

    /** Servers whose answer said the token this phone holds for them is
     *  wrong (TokenHealth): the token is not sent there until it changes. */
    private val _rejectedTokens = MutableStateFlow<Set<String>>(emptySet())
    val rejectedTokens: StateFlow<Set<String>> = _rejectedTokens

    private val _themeMode = MutableStateFlow(ThemeMode.System)
    val themeMode: StateFlow<ThemeMode> = _themeMode

    /** Who the phone listens as on the ACTIVE server (podcast and book
     *  places, listening history): the pick there, else whose the phone is
     *  (unless it is a shared screen); null = the household. Worked out from
     *  [listenerPicks], [deviceOwners] and [sharedScreens]
     *  ([ListenerPicks.effective], web player.jsx SpokenAudio.getPerson). */
    private val _listenerPersonId = MutableStateFlow<String?>(null)
    val listenerPersonId: StateFlow<String?> = _listenerPersonId

    /** The "listening as" pick per server (normalised address -> a person
     *  id or [ListenerPicks.HOUSEHOLD]); absent: follow the phone. */
    private val _listenerPicks = MutableStateFlow<Map<String, String>>(emptyMap())
    val listenerPicks: StateFlow<Map<String, String>> = _listenerPicks

    /** Whose the phone is per server, as each server last said. */
    private val _deviceOwners = MutableStateFlow<Map<String, DeviceOwner>>(emptyMap())
    val deviceOwners: StateFlow<Map<String, DeviceOwner>> = _deviceOwners

    /** The claim key held per server (never logged, never shown). */
    @Volatile
    private var claimKeys: Map<String, String> = emptyMap()

    /** The calendar key held per server (never logged, never shown). */
    @Volatile
    private var calendarKeys: Map<String, String> = emptyMap()
    @Volatile private var ringKeys: Map<String, String> = emptyMap()

    /** The device keys held per server (never logged, never shown), over
     *  a vault that may not open at first (HeldDeviceKeys): loaded in init,
     *  so declared before it. */
    private val heldDeviceKeys = HeldDeviceKeys(deviceKeyVault)

    /** The device key held per server, as held now. */
    private val deviceKeys: Map<String, String> get() = heldDeviceKeys.keys

    /** Bumped whenever a device key comes or goes, so Chat redraws what it
     *  says about privacy. Carries no key. */
    private val _deviceKeysChanged = MutableStateFlow(0)
    val deviceKeysChanged: StateFlow<Int> = _deviceKeysChanged

    /** True while a device key this phone holds couldn't be saved (the key
     *  vault can't be read yet, or a write failed): it is kept in memory
     *  until the app closes, and Settings says so with a retry
     *  ([retrySaveDeviceKeys]). */
    private val _deviceKeysUnsaved = MutableStateFlow(false)
    val deviceKeysUnsaved: StateFlow<Boolean> = _deviceKeysUnsaved

    /** Away chat's enrolments by server (JSON records; never logged). */
    @Volatile
    private var awayRecords: Map<String, String> = emptyMap()

    /** Bumped whenever away chat is set up or wiped somewhere. Carries no key. */
    private val _awayChanged = MutableStateFlow(0)
    val awayChanged: StateFlow<Int> = _awayChanged

    private val _awayRecheck = MutableStateFlow<Set<String>>(emptySet())
    val awayRecheck: StateFlow<Set<String>> = _awayRecheck

    private val _awayNotes = MutableStateFlow<Map<String, String>>(emptyMap())
    val awayNotes: StateFlow<Map<String, String>> = _awayNotes

    /** Servers whose house is pinned to DAC2: "1", or "1:<commitment>". Not
     *  a secret. Cleared only by [forgetAway] (what wipes away chat's keys
     *  for good), never by turning chat from away off. */
    private val _awayPins = MutableStateFlow<Map<String, String>>(emptyMap())
    val awayPins: StateFlow<Map<String, String>> = _awayPins
    private val awayPinStore = AwayPinStore(context.dataStore, kAwayPins, _awayPins)

    /** Every other away write (state, notes, re-check, offered, the keys'
     *  file) goes through one ordered queue, as the pin does
     *  (R8-ANDROID-FIXES-5): the last one issued is what ends on disk. */
    private val awayWrites = AwayWriteQueue()
    private val awayVaultLock = Any()

    /** Write the away keys as they are now (never a copy from an earlier moment). */
    private fun writeAwayVault(): Boolean = synchronized(awayVaultLock) { awayVault.write(awayRecords) }

    /** How away chat last reached each house ("dac2", "dac1", "broken"): for
     *  the Settings line only. Not a secret. */
    private val _awayPqStates = MutableStateFlow<Map<String, String>>(emptyMap())
    val awayPqStates: StateFlow<Map<String, String>> = _awayPqStates

    override fun awayPqStateFor(server: String): com.domovoi.app.away.AwayPqState? =
        com.domovoi.app.away.AwayPqState.fromKey(_awayPqStates.value[ServerCredentials.normalize(server)])

    @Synchronized
    override fun setAwayPqState(server: String, state: com.domovoi.app.away.AwayPqState?) {
        val clean = ServerCredentials.normalize(server)
        if (clean.isBlank()) return
        val raw = state?.key
        val next = ServerCredentials.withOwner(_awayPqStates.value, clean, raw)
        if (next == _awayPqStates.value) return
        _awayPqStates.value = next
        awayWrites.submit { context.dataStore.edit { it[kAwayPqStates] = ServerCredentials.encodeOwners(_awayPqStates.value) } }
    }

    private val _awayOffered = MutableStateFlow<Set<String>>(emptySet())
    val awayOffered: StateFlow<Set<String>> = _awayOffered

    /** Servers where this phone needs an admin to reconnect it to its chats
     *  ([setReconnectNeeded]). */
    private val _reconnectNeeded = MutableStateFlow<Set<String>>(emptySet())
    val reconnectNeeded: StateFlow<Set<String>> = _reconnectNeeded

    /** The registration's `device_key_pending` per server (claim approval):
     *  in memory, every registration says it again. No key in it. */
    private val _keyPending = MutableStateFlow<Map<String, com.domovoi.app.net.KeyPending>>(emptyMap())
    val keyPending: StateFlow<Map<String, com.domovoi.app.net.KeyPending>> = _keyPending

    /** "Not now" on the who's-using card, per server (epoch ms). */
    private val _whoSnooze = MutableStateFlow<Map<String, String>>(emptyMap())
    val whoSnooze: StateFlow<Map<String, String>> = _whoSnooze

    private val _claimNotified = MutableStateFlow<Map<String, String>>(emptyMap())
    private val _claimDismissed = MutableStateFlow<Map<String, String>>(emptyMap())

    /** The hint's "dismiss", per server (the `latest_at` it was said to). */
    val claimDismissed: StateFlow<Map<String, String>> = _claimDismissed
    private val _adminPhones = MutableStateFlow<Set<String>>(emptySet())

    /** Servers this phone signed in as admin at and hasn't signed out of. */
    val adminPhones: StateFlow<Set<String>> = _adminPhones

    /** Device ids by server, where one differs from [baseDeviceId]. */
    @Volatile
    private var deviceIds: Map<String, String> = emptyMap()

    /** Bumped whenever a claim key comes or goes, so a screen that shows
     *  "can't prove it yet" follows. Carries no key. */
    private val _claimKeysChanged = MutableStateFlow(0)
    val claimKeysChanged: StateFlow<Int> = _claimKeysChanged

    /** "This phone belongs to", per server (normalised address -> that
     *  server's `people.id`): who usually talks from this phone. Voice ID
     *  still decides who spoke; a voice message's speaker marker is drawn
     *  softer when it names someone else (ui/screens/chat/SpeakerMarker.kt).
     *  Read with [ServerCredentials.ownerFor]; absent: nobody in particular. */
    private val _owners = MutableStateFlow<Map<String, String>>(emptyMap())
    val owners: StateFlow<Map<String, String>> = _owners

    /**
     * Each server's last answer to "is this install a shared screen?"
     * (the `shared_screen` on this device's own row), keyed by server URL.
     * The web keeps the same answer in localStorage so a reload paints the
     * shared view at once instead of flashing personal content while the
     * registration is in flight; this is that, per server. A server with no
     * entry has not answered yet — see net/SharedScreen.kt.
     */
    private val _sharedScreens = MutableStateFlow<Map<String, Boolean>>(emptyMap())
    val sharedScreens: StateFlow<Map<String, Boolean>> = _sharedScreens

    /** Whether the player tab's "lyrics" section is open (open until closed;
     *  the web's localStorage `domovoi-lyrics-panel-open`). */
    private val _lyricsPanelOpen = MutableStateFlow(true)
    val lyricsPanelOpen: StateFlow<Boolean> = _lyricsPanelOpen

    /** Whether the player sheet's "lyrics" section is open (closed until
     *  opened; the web's `domovoi-lyrics-sheet-open`). */
    private val _lyricsSheetOpen = MutableStateFlow(false)
    val lyricsSheetOpen: StateFlow<Boolean> = _lyricsSheetOpen

    /** Each room's lyrics timing nudge, room → ms (positive = lyrics later,
     *  ±10 000; [LyricsNudge]); the web keeps one per room in localStorage. */
    private val _lyricsRoomNudge = MutableStateFlow<Map<String, Long>>(emptyMap())
    val lyricsRoomNudge: StateFlow<Map<String, Long>> = _lyricsRoomNudge

    /** The connection dialog's "this phone" choice: stay on the phone's own
     *  media even while the saved server answers, until the server is picked
     *  again (ui/shell/ShellMode.kt). */
    private val _preferLocal = MutableStateFlow(false)
    val preferLocal: StateFlow<Boolean> = _preferLocal

    private val _photosSort = MutableStateFlow<String?>(null)
    val photosSort: StateFlow<String?> = _photosSort

    /** Up next's Autoplay on THIS phone (the web's localStorage
     *  `domovoi-upnext-autoplay`): null until the person flips the switch
     *  here, then what they chose. While null nothing is sent, so a start,
     *  cast or room play takes the household's Music mix default (1.3.0);
     *  once set it goes with every one. The key is written only by a flip
     *  ([setUpNextAutoplay]), so a phone switched before 1.3.0 keeps its
     *  choice. What the switch shows while null:
     *  [com.domovoi.app.mix.effectiveAutoplay]. */
    private val _upNextAutoplay = MutableStateFlow<Boolean?>(null)
    val upNextAutoplay: StateFlow<Boolean?> = _upNextAutoplay

    /** Folders added to the phone's Files tab (data/PhoneFolders.kt). */
    private val _phoneFolders = MutableStateFlow<List<PhoneFolder>>(emptyList())
    val phoneFolders: StateFlow<List<PhoneFolder>> = _phoneFolders

    /** This phone's bottom-bar tabs as picked in Settings → App layout, as
     *  ui/shell/PhoneBar.kt encodes them; null = never picked (the
     *  default). The web keeps the same choice in localStorage. */
    private val _phoneBar = MutableStateFlow<String?>(null)
    val phoneBar: StateFlow<String?> = _phoneBar

    /** Which drawer groups (Media, Tools, …) this phone has open or shut,
     *  as ui/shell/Routes.kt NavGroupsOpen encodes it; null = never
     *  toggled (each group's default). Per device, as the web keeps it in
     *  localStorage. */
    private val _navGroupsOpen = MutableStateFlow<String?>(null)
    val navGroupsOpen: StateFlow<String?> = _navGroupsOpen

    /** Where this phone last chatted (ui/screens/chat/ChatPlace.kt
     *  ChatPlaceKind.key: "phone" or "server"); null = never, so a new chat
     *  starts in the first default. */
    private val _chatPlace = MutableStateFlow<String?>(null)
    val chatPlace: StateFlow<String?> = _chatPlace

    /** This phone has sent a message in a home-server chat, so the chip no
     *  longer needs to say those chats are shared with the household. */
    private val _chatServerShareSeen = MutableStateFlow(false)
    val chatServerShareSeen: StateFlow<Boolean> = _chatServerShareSeen

    /** The private-chats note pointing at the phone's own chat was shown
     *  once (ui/screens/chat/ChatPrivacy.kt). */
    private val _chatPrivateNoteSeen = MutableStateFlow(false)
    val chatPrivateNoteSeen: StateFlow<Boolean> = _chatPrivateNoteSeen

    /** The chats pinned on this phone, both kinds (ChatPlace.kt pinKey):
     *  kept here, never on the server, so one person's pins don't move the
     *  household's list. */
    private val _chatPins = MutableStateFlow<Set<String>>(emptySet())
    val chatPins: StateFlow<Set<String>> = _chatPins

    /** The phone's voice (Settings → Voices): "server" (the default: the
     *  server's voice) or a voice id (voice/PhoneVoice.kt). */
    private val _voiceChoice = MutableStateFlow("server")
    val voiceChoice: StateFlow<String> = _voiceChoice

    /** Each server's last `GET /api/voice` answer (its voice and "say it
     *  like" list), by normalised address, for when the phone is offline. */
    private var voiceInfo: Map<String, String> = emptyMap()

    /** Developer options as last set on this phone (data/DeveloperOptions.kt);
     *  null = never set, so the build decides. */
    @Volatile
    private var developerOptions: Boolean? = null

    /** Stable per-install client id, e.g. "android-4f21" (web: "browser-xxxx"). */
    private var baseDeviceId: String = ""

    /** This phone's id at the ACTIVE server: the install's id, unless that
     *  server's device key was lost and the phone started over there under a
     *  new one ([deviceIdFor]). */
    val deviceId: String get() = deviceIdFor(serverUrl.value)

    init {
        // Small blocking read at process start keeps everything downstream simple.
        runBlocking {
            val p = context.dataStore.data.first()
            _serverUrl.value = p[kServer] ?: ""
            _knownServers.value = runCatching {
                Json.decodeFromString(ListSerializer(KnownServer.serializer()), p[kServers] ?: "[]")
            }.getOrDefault(emptyList())
            // An install from before the trust list existed only ever saved a
            // server because the user picked it by hand, so those count as
            // trusted rather than being asked about again.
            _trustedServers.value = p[kTrusted]?.let { ServerCredentials.decodeTrusted(it) }
                ?: (_knownServers.value.map { ServerCredentials.normalize(it.url) }.toSet() +
                    setOfNotNull(_serverUrl.value.takeIf { it.isNotBlank() })).also { seeded ->
                    scope.launch {
                        context.dataStore.edit { it[kTrusted] = ServerCredentials.encodeTrusted(seeded) }
                    }
                }
            deviceTokens = vault.read()
            // The sweep: a plain `device_tokens` value is moved into the
            // vault, whoever wrote it, and the plain key goes.
            val plain = p[kDeviceTokens]
            if (plain != null) {
                val legacy = ServerCredentials.decodeTokens(plain)
                var moved = true
                if (legacy.isNotEmpty()) {
                    deviceTokens = TokenVault.merged(deviceTokens, legacy)
                    moved = vault.write(deviceTokens)
                    if (moved) Log.i(TAG, "moved ${legacy.size} household token(s) into the vault")
                }
                // The plain key goes only once the vault holds the tokens: a
                // phone whose Keystore will not seal keeps them where they
                // were (the vault said so in the log) rather than losing them.
                if (moved) scope.launch { context.dataStore.edit { it.remove(kDeviceTokens) } }
            }
            _deviceToken.value = ServerCredentials.tokenFor(deviceTokens, _serverUrl.value)
            _identityPins.value = ServerIdentity.decodePins(p[kIdentityPins])
            adminGrant = p[kAdminGrant]?.let { runCatching { Json.decodeFromString(com.domovoi.app.net.StoredGrant.serializer(), it) }.getOrNull() }
            trustDecided = ServerCredentials.decodeTrusted(p[kTrustDecided])
            _rejectedTokens.value = ServerCredentials.decodeTrusted(p[kRejectedTokens])
            _themeMode.value = runCatching { ThemeMode.valueOf(p[kTheme] ?: "System") }.getOrDefault(ThemeMode.System)
            _owners.value = ServerCredentials.decodeOwners(p[kOwners])
            _sharedScreens.value = ServerCredentials.decodeSharedAnswers(p[kSharedScreens])
            _deviceOwners.value = decodeDeviceOwners(p[kDeviceOwners])
            claimKeys = claimVault.read()
            calendarKeys = calendarKeyVault.read()
            ringKeys = ringKeyVault.read()
            heldDeviceKeys.load()
            awayRecords = awayVault.read()
            _awayRecheck.value = ServerCredentials.decodeTrusted(p[kAwayRecheck])
            _awayNotes.value = ServerCredentials.decodeOwners(p[kAwayNotes])
            _awayOffered.value = ServerCredentials.decodeTrusted(p[kAwayOffered])
            _awayPins.value = ServerCredentials.decodeOwners(p[kAwayPins])
            _awayPqStates.value = ServerCredentials.decodeOwners(p[kAwayPqStates])
            _reconnectNeeded.value = ServerCredentials.decodeTrusted(p[kReconnectNeeded])
            _whoSnooze.value = ServerCredentials.decodeOwners(p[kWhoSnooze])
            _claimNotified.value = ServerCredentials.decodeOwners(p[kClaimNotified])
            _claimDismissed.value = ServerCredentials.decodeOwners(p[kClaimDismissed])
            _adminPhones.value = ServerCredentials.decodeTrusted(p[kAdminPhones])
            deviceIds = ServerCredentials.decodeOwners(p[kDeviceIds])
            var picks = ServerCredentials.decodeOwners(p[kListenerPicks])
            val legacyPick = p[kListener]
            if (legacyPick != null) {
                // The pick from before it was per server belongs to the server
                // the phone was on.
                val active = ServerCredentials.normalize(_serverUrl.value)
                if (active.isNotBlank() && active !in picks) picks = picks + (active to legacyPick)
                val moved = picks
                scope.launch {
                    context.dataStore.edit {
                        it[kListenerPicks] = ServerCredentials.encodeOwners(moved)
                        it.remove(kListener)
                    }
                }
            }
            _listenerPicks.value = picks
            recomputeListener()
            _lyricsPanelOpen.value = p[kLyricsPanelOpen] ?: true
            _lyricsSheetOpen.value = p[kLyricsSheetOpen] ?: false
            _lyricsRoomNudge.value = LyricsNudge.decode(p[kLyricsRoomNudge])
            _preferLocal.value = p[kPreferLocal] ?: false
            _photosSort.value = p[kPhotosSort]
            _upNextAutoplay.value = p[kUpNextAutoplay]
            _phoneFolders.value = PhoneFolders.decode(p[kPhoneFolders])
            // The retired Assistant tab moves to Chat, written back once
            // (PhoneBar.migrate).
            val savedBar = p[kPhoneBar]
            val bar = PhoneBar.migrate(savedBar)
            _phoneBar.value = bar
            if (bar != null && bar != savedBar) scope.launch { context.dataStore.edit { it[kPhoneBar] = bar } }
            _navGroupsOpen.value = p[kNavGroupsOpen]
            _chatPlace.value = p[kChatPlace]
            _chatServerShareSeen.value = p[kChatServerShareSeen] ?: false
            _chatPrivateNoteSeen.value = p[kChatPrivateNoteSeen] ?: false
            _chatPins.value = ServerCredentials.decodeTrusted(p[kChatPins])
            _voiceChoice.value = p[kVoiceChoice] ?: "server"
            voiceInfo = decodeVoiceInfo(p[kVoiceInfo])
            developerOptions = p[kDeveloperOptions]
            val savedId = p[kDeviceId]
            baseDeviceId = com.domovoi.app.net.firstDeviceId(savedId).also { id ->
                if (savedId == null) scope.launch { context.dataStore.edit { it[kDeviceId] = id } }
            }
        }
        // Who the phone is at start: nothing is cached yet, nothing to clear.
        personScope.update { identityNow() }
    }

    // ── Who the requests are made as (net/PersonScope.kt) ─────────────

    /** The identity on the active server as it stands now. */
    private fun identityNow(): PersonScope.Key {
        val server = ServerCredentials.normalize(_serverUrl.value)
        return PersonScope.Key.of(
            server = server,
            deviceId = if (server.isBlank()) "" else deviceIdFor(server),
            token = ServerCredentials.tokenFor(deviceTokens, server),
            tokenRefused = server.isNotBlank() && isTokenRejected(server),
            deviceKey = if (server.isBlank()) null else deviceKeyFor(server),
            personId = if (server.isBlank()) null else deviceOwnerFor(server)?.id,
            sharedScreen = server.isNotBlank() && sharedHere(server),
            roomMode = HouseholdLock.roomModeActive,
            personName = if (server.isBlank()) "" else deviceOwnerFor(server)?.name.orEmpty(),
        )
    }

    /**
     * Something that may change who the phone is was written: the server,
     * its token (or the server's refusal of it), the device id or key there,
     * whose phone the server says this is, a shared-screen answer, room
     * mode. A real change clears every per-person cache at once, before
     * this returns (net/PersonScope.kt); otherwise nothing happens.
     */
    fun identityTouched() {
        // Read inside the scope's lock: two writers can't each read, then
        // land the older identity last.
        personScope.update { identityNow() }
    }

    /**
     * Point the app at [url]. Refused for a server the user has not trusted
     * (nothing written, `false` returned) — the picker shows the address and
     * asks first, then calls [trustServer].
     *
     * Switching also drops trust that belongs to nothing any more: an
     * address trusted but never listed as a known server (the Connection
     * panel used to do that) has no row and no forget button, and would
     * otherwise be reused silently the next time a sweep found something at
     * it (P2-at-01). Only the TRUST goes — not the token or the pin: a
     * harness-paired or older install whose server was never listed would
     * otherwise be unpaired from it by the next switch (P2-at-01 review).
     * The one being switched to is never pruned.
     */
    fun setServerUrl(url: String): Boolean {
        val clean = ServerCredentials.normalize(url)
        if (clean.isNotBlank() && !isTrusted(clean)) return false
        val switched = clean != _serverUrl.value
        _serverUrl.value = clean
        // L57: an admin sign-in belongs to the server it was made on.
        if (switched) AdminSessions.forgetAll()
        // Away chat's link (and Tor) belongs to the server it was opened for.
        if (switched) com.domovoi.app.away.AwayLinks.stopAll()
        _deviceToken.value = ServerCredentials.tokenFor(deviceTokens, clean)
        identityTouched()
        recomputeListener()
        scope.launch { context.dataStore.edit { it[kServer] = clean } }
        ServerCredentials.orphanTrust(_trustedServers.value, _knownServers.value.map { it.url }, clean)
            .forEach { untrustServer(it) }
        return true
    }

    // ── Trust ──────────────────────────────────────────────────────────

    fun isTrusted(url: String): Boolean =
        ServerCredentials.isTrusted(_trustedServers.value, url)

    /**
     * Trust [url], with the [identity] the trust dialog (or the Connection
     * panel's probe) showed. That identity becomes the pin — the first
     * proof has to match it, not whoever answers first on some network —
     * unless one is pinned already (a pin changes only by forgetting the
     * server). A server that advertised none is recorded as such, so it
     * is not pinned later behind the user's back
     * ([mayPinOnFirstProof]; A6-03 review).
     */
    fun trustServer(url: String, identity: ServerIdentity.Pin? = null) {
        setTrusted(ServerCredentials.withTrusted(_trustedServers.value, url))
        val key = IdentityGate.pinKey(url) ?: return
        if (identity != null && pinFor(key) == null) pin(key, identity)
        setTrustDecided(trustDecided + key)
    }

    fun untrustServer(url: String) = setTrusted(ServerCredentials.withoutTrusted(_trustedServers.value, url))

    private fun setTrusted(next: Set<String>) {
        _trustedServers.value = next
        scope.launch {
            context.dataStore.edit { it[kTrusted] = ServerCredentials.encodeTrusted(next) }
        }
    }

    // ── Household device token ─────────────────────────────────────────

    /** Store (or, with a blank value, forget) the active server's token. */
    fun setDeviceToken(token: String?) = setDeviceTokenFor(_serverUrl.value, token)

    fun setDeviceTokenFor(url: String, token: String?) {
        // Unpaired, or paired again with another token (a changed household
        // token cuts every phone's away chat off: AWAY-CHAT-WIRE §8 item 8):
        // the away keys made under the old one go.
        val held = ServerCredentials.tokenFor(deviceTokens, url)
        if (held != null && held != token?.trim()) forgetAway(url)
        val next = ServerCredentials.withToken(deviceTokens, url, token)
        deviceTokens = next
        // A new token (or none) is not the one the server refused.
        clearTokenRejected(url)
        _deviceToken.value = ServerCredentials.tokenFor(next, _serverUrl.value)
        identityTouched()
        scope.launch { vault.write(next) }
    }

    // ── A token the server refused (TokenHealth.RejectedBook) ──────────

    override fun isTokenRejected(url: String): Boolean =
        ServerCredentials.normalize(url) in _rejectedTokens.value

    /** Only while a token is held for [url]: "refused" describes that token. */
    override fun markTokenRejected(url: String) {
        if (ServerCredentials.tokenFor(deviceTokens, url) == null) return
        setRejected(ServerCredentials.withTrusted(_rejectedTokens.value, url))
    }

    /** Send the held token to [url] again (the card's "check again", or a
     *  new token replacing it). */
    fun clearTokenRejected(url: String) {
        if (!isTokenRejected(url)) return
        setRejected(ServerCredentials.withoutTrusted(_rejectedTokens.value, url))
    }

    private fun setRejected(next: Set<String>) {
        _rejectedTokens.value = next
        identityTouched()
        scope.launch { context.dataStore.edit { it[kRejectedTokens] = ServerCredentials.encodeTrusted(next) } }
    }

    /** The token issued by the server at [url] (by its saved spelling), or
     *  null. What the interceptor asks, with the base it scoped the
     *  request to, so a request intercepted between a switch's two writes
     *  can never pair the new address with the old household's token. */
    fun tokenForServer(url: String): String? = ServerCredentials.tokenFor(deviceTokens, url)

    fun isPaired(): Boolean = !_deviceToken.value.isNullOrBlank()

    /** A household token for ANY server is on this phone (room mode then
     *  needs a screen lock: roommode/RoomLockRules.kt). */
    fun holdsHouseholdToken(): Boolean = deviceTokens.values.any { it.isNotBlank() }

    // ── Today's admin grant (net.GrantShelf) ───────────────────────────

    @Volatile
    private var adminGrant: com.domovoi.app.net.StoredGrant? = null

    override fun readGrant(): com.domovoi.app.net.StoredGrant? = adminGrant

    override fun writeGrant(grant: com.domovoi.app.net.StoredGrant?) {
        adminGrant = grant
        scope.launch {
            context.dataStore.edit {
                if (grant == null) it.remove(kAdminGrant)
                else it[kAdminGrant] = Json.encodeToString(com.domovoi.app.net.StoredGrant.serializer(), grant)
            }
        }
    }

    // ── Server identity pins (IdentityGate.PinStore) ───────────────────

    override fun pinFor(key: String): ServerIdentity.Pin? = _identityPins.value[key]

    override fun pin(key: String, pin: ServerIdentity.Pin) = setPins(_identityPins.value + (key to pin))

    /** Only a server trusted before the dialog pinned identities (an
     *  upgraded install) may be pinned from its first proof. */
    override fun mayPinOnFirstProof(key: String): Boolean = key !in trustDecided

    private fun setTrustDecided(next: Set<String>) {
        trustDecided = next
        scope.launch { context.dataStore.edit { it[kTrustDecided] = ServerCredentials.encodeTrusted(next) } }
    }

    /** The identity pinned for a saved server address, if any. */
    fun pinForServer(url: String): ServerIdentity.Pin? = IdentityGate.pinKey(url)?.let(::pinFor)

    /**
     * Pin [pin] for [url] IN PLACE OF the one pinned: the person said yes to
     * "this looks like a different Domovoi, or it was reinstalled" with
     * both fingerprints in view (ui/shell/IdentityChanged.kt). The one way
     * a pin changes without forgetting the server, and never without that
     * yes. The household token is DROPPED with the old pin: it belongs to
     * the identity it was paired with, and must not go to whatever holds the
     * new key (review S-T1, 2026-10-17). A reinstall is a new household and
     * would refuse it anyway, so the phone goes on to pairing.
     */
    fun replacePin(url: String, pin: ServerIdentity.Pin) {
        val key = IdentityGate.pinKey(url) ?: return
        setDeviceTokenFor(url, null)
        // The device key too: it was issued by the identity the person just
        // replaced, and must not go to whatever holds the new one.
        forgetDeviceKey(url)
        forgetAway(url)
        pin(key, pin)
        setTrustDecided(trustDecided + key)
    }

    fun clearPinFor(url: String) {
        val key = IdentityGate.pinKey(url) ?: return
        if (key in _identityPins.value) setPins(_identityPins.value - key)
    }

    private fun setPins(next: Map<String, ServerIdentity.Pin>) {
        // L57: an admin sign-in is bound to the identity proved then; a new
        // or dropped pin ends it here at once.
        val changed = next != _identityPins.value
        _identityPins.value = next
        if (changed) AdminSessions.forgetAll(dropGrants = true)
        scope.launch { context.dataStore.edit { it[kIdentityPins] = ServerIdentity.encodePins(next) } }
    }

    // ── Known servers ──────────────────────────────────────────────────

    fun upsertKnownServer(url: String, name: String? = null) {
        val clean = url.trim().trimEnd('/')
        if (clean.isBlank()) return
        val kept = _knownServers.value.filter { it.url != clean }
        // Keep an existing name if the new sighting didn't resolve one.
        val existing = _knownServers.value.firstOrNull { it.url == clean }?.name
        setKnownServers(kept + KnownServer(clean, name ?: existing))
    }

    /** Forget a server completely: its entry, its trust, its token, its
     *  pinned identity and whether it called this install a shared screen. */
    fun removeKnownServer(url: String) {
        setKnownServers(_knownServers.value.filter { it.url != url })
        forgetServer(url)
    }

    /**
     * Forget the ACTIVE server: the app is left with no server (the shell
     * returns to the server list) and the server's row, trust, token,
     * pinned identity and trust decision all go. The way out after a
     * legitimate identity change — a reinstalled core, new hardware at the
     * same address — which the shell would otherwise report as "did not
     * prove it is the Domovoi this phone paired with" for good, since
     * neither list could forget the server in use (P2-at-01 review).
     * Returns the address forgotten, or null when there was none.
     */
    fun forgetActiveServer(): String? {
        val url = _serverUrl.value.takeIf { it.isNotBlank() } ?: return null
        _serverUrl.value = ""
        AdminSessions.forgetAll()
        com.domovoi.app.away.AwayLinks.stopAll()
        com.domovoi.app.away.AwayLinks.houseGone(ServerCredentials.normalize(url))
        _deviceToken.value = null
        identityTouched()
        scope.launch { context.dataStore.edit { it[kServer] = "" } }
        removeKnownServer(url)
        return url
    }

    /** Everything remembered ABOUT [url] (not its known-server row). The
     *  pin is shared by every spelling of one server, so another spelling
     *  of the ACTIVE server keeps it ([ServerCredentials.clearsPinOf]). */
    private fun forgetServer(url: String) {
        // The pinned identity names the house, and goes below: note it first.
        val pinnedBefore = pinForServer(url)?.fingerprint
        untrustServer(url)
        com.domovoi.app.away.AwayLinks.houseGone(ServerCredentials.normalize(url))
        setDeviceTokenFor(url, null)
        if (ServerCredentials.clearsPinOf(url, _serverUrl.value)) {
            clearPinFor(url)
            IdentityGate.pinKey(url)?.let { key -> if (key in trustDecided) setTrustDecided(trustDecided - key) }
        }
        setSharedAnswers(_sharedScreens.value - ServerCredentials.normalize(url))
        setOwners(ServerCredentials.withOwner(_owners.value, url, null))
        rememberDeviceOwner(url, null, null)
        setListenerPicks(ServerCredentials.withOwner(_listenerPicks.value, url, null))
        setCalendarKey(url, null)
        // The ring key for calls (R8-ANDROID-CALLS-4): this server's seed
        // leaves the Keystore-sealed vault; its opt-ins go with the calls
        // hook below (CallsController.forgetServer).
        rememberRingKey(url, null)
        // The device key and any id this phone started over under there: a
        // forgotten server is a new start (it never gets a key it can't
        // tell from a new one).
        forgetDeviceKey(url)
        // Away chat's keys and notes: its onion is that house's.
        forgetAway(url)
        setAwayOffered(url, false)
        setReconnectNeeded(url, false)
        // Claim approval's notes about the house (1.5.1).
        setClaimNotifiedAt(url, null)
        setClaimHintDismissedAt(url, null)
        markAdminPhone(url, false)
        // What lives outside Prefs (the listening-history outbox: R7-APP-6).
        val clean = ServerCredentials.normalize(url)
        if (clean.isNotBlank()) serverForgotten.forEach { hook -> runCatching { hook(clean) } }
        // The house itself is forgotten only when its pin went (another
        // spelling of the server in use keeps it).
        if (pinnedBefore != null && pinForServer(url) == null) {
            houseForgotten.forEach { hook -> runCatching { hook(pinnedBefore) } }
        }
    }

    /** Run [hook] with the pinned identity's fingerprint of every house this
     *  phone forgets (its pin dropped), for what is kept per house
     *  (AppContainer: phone backup's settings). */
    fun onHouseForgotten(hook: (String) -> Unit) {
        houseForgotten += hook
    }

    /** Run [hook] with a server's address when the person this phone was
     *  there stops being it ("not me", someone else claims it, released),
     *  whether or not that server is the active one. */
    fun onOwnerLeft(hook: (String) -> Unit) {
        ownerLeft += hook
    }

    /** Run [hook] with the (normalised) address of every server this phone
     *  forgets, after Prefs has forgotten it (AppContainer: the listening
     *  outbox), as the iPhone does. */
    fun onServerForgotten(hook: (String) -> Unit) {
        serverForgotten += hook
    }

    // ── Shared screen ──────────────────────────────────────────────────

    /** Record [url]'s answer; a no-op when it has not changed, because the
     *  shell re-asks every couple of minutes and the answer rarely moves. */
    override fun setSharedScreen(url: String, shared: Boolean) {
        val clean = ServerCredentials.normalize(url)
        if (clean.isBlank() || _sharedScreens.value[clean] == shared) return
        setSharedAnswers(_sharedScreens.value + (clean to shared))
        // Marked a shared screen: a "listening as" pick saved for it goes
        // (web player.jsx: SpokenAudio.forgetPick).
        if (shared) setListenerPicks(_listenerPicks.value - clean)
    }

    private fun setSharedAnswers(next: Map<String, Boolean>) {
        _sharedScreens.value = next
        identityTouched()
        recomputeListener()
        scope.launch {
            context.dataStore.edit { it[kSharedScreens] = ServerCredentials.encodeSharedAnswers(next) }
        }
    }

    private fun setKnownServers(list: List<KnownServer>) {
        _knownServers.value = list
        scope.launch {
            context.dataStore.edit {
                it[kServers] = Json.encodeToString(ListSerializer(KnownServer.serializer()), list)
            }
        }
    }

    /** Display label for the active server: its saved name, else host:port. */
    fun serverLabel(): String {
        val url = _serverUrl.value
        if (url.isBlank()) return "no server"
        val known = _knownServers.value.firstOrNull { it.url == url }?.name
        if (!known.isNullOrBlank()) return known
        return url.removePrefix("http://").removePrefix("https://")
    }

    fun setThemeMode(mode: ThemeMode) {
        _themeMode.value = mode
        scope.launch { context.dataStore.edit { it[kTheme] = mode.name } }
    }

    fun setPhotosSort(sort: String) {
        if (_photosSort.value == sort) return
        _photosSort.value = sort
        scope.launch { context.dataStore.edit { it[kPhotosSort] = sort } }
    }

    fun setPreferLocal(local: Boolean) {
        if (_preferLocal.value == local) return
        _preferLocal.value = local
        scope.launch { context.dataStore.edit { it[kPreferLocal] = local } }
    }

    fun setUpNextAutoplay(on: Boolean) {
        if (_upNextAutoplay.value == on) return
        _upNextAutoplay.value = on
        scope.launch { context.dataStore.edit { it[kUpNextAutoplay] = on } }
    }

    fun setPhoneFolders(list: List<PhoneFolder>) {
        if (_phoneFolders.value == list) return
        _phoneFolders.value = list
        scope.launch { context.dataStore.edit { it[kPhoneFolders] = PhoneFolders.encode(list) } }
    }

    /** [encoded] null = back to the default bar. */
    fun setPhoneBar(encoded: String?) {
        if (_phoneBar.value == encoded) return
        _phoneBar.value = encoded
        scope.launch {
            context.dataStore.edit { if (encoded == null) it.remove(kPhoneBar) else it[kPhoneBar] = encoded }
        }
    }

    fun setNavGroupsOpen(encoded: String) {
        if (_navGroupsOpen.value == encoded) return
        _navGroupsOpen.value = encoded
        scope.launch {
            runCatching { context.dataStore.edit { it[kNavGroupsOpen] = encoded } }
                .onFailure { Log.w(TAG, "nav groups not saved: ${it.message}") }
        }
    }

    fun setChatPlace(key: String) {
        if (_chatPlace.value == key) return
        _chatPlace.value = key
        scope.launch { context.dataStore.edit { it[kChatPlace] = key } }
    }

    /** Pins (or unpins) the chat [key] names on this phone. */
    fun setChatPinned(key: String, pinned: Boolean) {
        val next = if (pinned) _chatPins.value + key else _chatPins.value - key
        if (next == _chatPins.value) return
        _chatPins.value = next
        scope.launch { context.dataStore.edit { it[kChatPins] = ServerCredentials.encodeTrusted(next) } }
    }

    /** Private chats' first-use note ("Want it truly private?…") was shown. */
    fun setChatPrivateNoteSeen() {
        if (_chatPrivateNoteSeen.value) return
        _chatPrivateNoteSeen.value = true
        scope.launch { context.dataStore.edit { it[kChatPrivateNoteSeen] = true } }
    }

    fun setChatServerShareSeen() {
        if (_chatServerShareSeen.value) return
        _chatServerShareSeen.value = true
        scope.launch { context.dataStore.edit { it[kChatServerShareSeen] = true } }
    }

    fun setVoiceChoice(choice: String) {
        if (_voiceChoice.value == choice) return
        _voiceChoice.value = choice
        scope.launch { context.dataStore.edit { it[kVoiceChoice] = choice } }
    }

    /** The cached `/api/voice` answer of the server at [url], or null. */
    fun voiceInfoFor(url: String): String? =
        ServerCredentials.normalize(url).takeIf { it.isNotBlank() }?.let { voiceInfo[it] }

    fun setVoiceInfo(url: String, json: String) {
        val key = ServerCredentials.normalize(url)
        if (key.isBlank() || voiceInfo[key] == json) return
        val next = voiceInfo + (key to json)
        voiceInfo = next
        scope.launch { context.dataStore.edit { it[kVoiceInfo] = encodeVoiceInfo(next) } }
    }

    private fun setOwners(next: Map<String, String>) {
        if (next == _owners.value) return
        _owners.value = next
        scope.launch { context.dataStore.edit { it[kOwners] = ServerCredentials.encodeOwners(next) } }
    }

    // ── Whose the phone is, and its claim key (ClaimBook) ──────────────

    override fun deviceOwnerFor(server: String): DeviceOwner? =
        _deviceOwners.value[ServerCredentials.normalize(server)]

    override fun claimKeyFor(server: String): String? =
        claimKeys[ServerCredentials.normalize(server)]?.takeIf { it.isNotBlank() }

    /** What a server said about whose this phone is (net/DeviceRegistry.kt
     *  rememberDeviceAnswer): the owner, mirrored into [owners] (help
     *  alerts and the chat mic read it), and the claim key held there. */
    override fun rememberDeviceOwner(server: String, owner: DeviceOwner?, claimKey: String?) {
        val clean = ServerCredentials.normalize(server)
        if (clean.isBlank()) return
        val was = _deviceOwners.value[clean]
        if (was != null && was.id != owner?.id) ownerLeft.forEach { hook -> runCatching { hook(clean) } }
        val owners = if (owner == null) _deviceOwners.value - clean else _deviceOwners.value + (clean to owner)
        if (owners != _deviceOwners.value) {
            _deviceOwners.value = owners
            scope.launch { context.dataStore.edit { it[kDeviceOwners] = encodeDeviceOwners(owners) } }
        }
        setOwners(ServerCredentials.withOwner(_owners.value, clean, owner?.id?.toString()))
        val keys = ServerCredentials.withToken(claimKeys, clean, claimKey)
        if (keys != claimKeys) {
            claimKeys = keys
            _claimKeysChanged.value += 1
            scope.launch { claimVault.write(keys) }
        }
        identityTouched()
        recomputeListener()
    }

    // ── The calendar key (calendarshare/CalendarKeys) ───────────────────

    override fun calendarKeyFor(server: String): String? =
        calendarKeys[ServerCredentials.normalize(server)]?.takeIf { it.isNotBlank() }

    @Synchronized
    override fun setCalendarKey(server: String, key: String?) {
        val clean = ServerCredentials.normalize(server)
        if (clean.isBlank()) return
        val next = ServerCredentials.withToken(calendarKeys, clean, key)
        if (next == calendarKeys) return
        calendarKeys = next
        // The map as it is when the write runs: two quick changes never
        // leave the older one on disk.
        scope.launch { calendarKeyVault.write(calendarKeys) }
    }

    // ── The ring key (1.6.0 calls, calls/CallProof.kt) ───────────────────

    /** This phone's ring key seed for [server] (unpadded base64url), or null.
     *  Never logged. */
    fun ringKeyFor(server: String): String? =
        ringKeys[ServerCredentials.normalize(server)]?.takeIf { it.isNotBlank() }

    /** Keep [seed] for [server] (null: forget it). Written at once: true
     *  once it is on disk. Callers are on a background thread. */
    @Synchronized
    fun rememberRingKey(server: String, seed: String?): Boolean {
        val clean = ServerCredentials.normalize(server)
        if (clean.isBlank()) return false
        val next = ServerCredentials.withToken(ringKeys, clean, seed)
        if (next == ringKeys) return true
        ringKeys = next
        return ringKeyVault.write(next)
    }

    // ── The device key and the device id per server (DeviceKeyBook) ─────

    override fun deviceKeyFor(server: String): String? =
        deviceKeys[ServerCredentials.normalize(server)]?.takeIf { it.isNotBlank() }

    /** Whether this phone holds a device key for [server]. */
    fun holdsDeviceKey(server: String): Boolean = deviceKeyFor(server) != null

    /** Written at once (commit), not later: the key is answered once, and a
     *  process killed before an asynchronous write would lose it. Callers
     *  are on a background thread (DeviceRegistry). */
    @Synchronized
    override fun rememberDeviceKey(server: String, key: String?): Boolean {
        val clean = ServerCredentials.normalize(server)
        if (clean.isBlank()) return false
        val next = ServerCredentials.withToken(deviceKeys, clean, key)
        if (next == deviceKeys) return !deviceKeysUnreadable()
        setDeviceKeys(next)
        _deviceKeysChanged.value += 1
        identityTouched()
        return writeDeviceKeys()
    }

    private fun setDeviceKeys(next: Map<String, String>) = heldDeviceKeys.set(next)

    /** Writes the keys held to the vault, only once it has been read
     *  (HeldDeviceKeys.write: while it can't be, a write would wipe the
     *  other servers' keys on disk; the key stays in memory). True once
     *  on disk. */
    private fun writeDeviceKeys(): Boolean {
        val ok = if (deviceKeysUnreadable()) {
            Log.w(TAG, "device key vault still unreadable: the key is kept in memory, not written")
            false
        } else {
            heldDeviceKeys.write()
        }
        _deviceKeysUnsaved.value = heldDeviceKeys.unsaved
        return ok
    }

    /** Whether the key vault will never open (HeldDeviceKeys.stuck): "Try
     *  again" then asks before replacing it ([overwriteDeviceKeyVault]). */
    @Synchronized
    fun deviceKeyVaultStuck(): Boolean = heldDeviceKeys.stuck

    /** After the person's yes: the unreadable vault replaced with the keys
     *  in memory (those saved for other houses are lost). True once on disk. */
    @Synchronized
    fun overwriteDeviceKeyVault(): Boolean {
        val ok = heldDeviceKeys.overwrite()
        _deviceKeysUnsaved.value = heldDeviceKeys.unsaved
        if (ok) {
            Log.w(TAG, "device key vault replaced with the keys held in memory, as the person agreed")
            _deviceKeysChanged.value += 1
            identityTouched()
        }
        return ok
    }

    /** "Try again" on the unsaved-key notice: the vault read and the write
     *  once more. True once everything held is on disk. */
    @Synchronized
    fun retrySaveDeviceKeys(): Boolean {
        if (!heldDeviceKeys.unsaved) return true
        writeDeviceKeys()
        return !heldDeviceKeys.unsaved
    }

    /** Tries the read again first: a Keystore that failed once (at boot,
     *  say) often answers later, and the keys it then gives are the ones
     *  held (with any minted meanwhile, written now). True only while the
     *  vault still can't be read. */
    @Synchronized
    override fun deviceKeysUnreadable(): Boolean {
        val before = heldDeviceKeys.keys
        if (heldDeviceKeys.unreadable()) return true
        _deviceKeysUnsaved.value = heldDeviceKeys.unsaved
        if (heldDeviceKeys.keys != before) {
            _deviceKeysChanged.value += 1
            identityTouched()
        }
        return false
    }

    override fun deviceIdFor(server: String): String =
        deviceIds[ServerCredentials.normalize(server)]?.takeIf { it.isNotBlank() } ?: baseDeviceId

    @Synchronized
    override fun startOverAt(server: String): String {
        val clean = ServerCredentials.normalize(server)
        if (clean.isNotBlank()) {
            // The old device's away keys, owner and claim key belong to the
            // old id: they go before the id changes (and an away enrolment
            // still in flight is not kept: awayWipes).
            forgetAway(clean)
            rememberDeviceOwner(clean, null, null)
        }
        rememberDeviceKey(clean, null)
        // An ask for the old id's key is the old id's.
        rememberPendingDeviceKey(clean, null, null)
        setKeyPending(clean, null)
        val id = newDeviceId()
        if (clean.isBlank()) return id
        setDeviceIds(deviceIds + (clean to id))
        setReconnectNeeded(clean, false)
        identityTouched()
        Log.i(TAG, "starting fresh at a server, as the person asked: registering there under a new device id")
        // A grant kept there was issued to the old id: it goes with it.
        AdminSessions.startedOver(clean)
        return id
    }

    override fun reconnectNeededAt(server: String): Boolean =
        ServerCredentials.isTrusted(_reconnectNeeded.value, server)

    override fun setReconnectNeeded(server: String, needed: Boolean) {
        if (ServerCredentials.normalize(server).isBlank()) return
        val next = if (needed) ServerCredentials.withTrusted(_reconnectNeeded.value, server)
        else ServerCredentials.withoutTrusted(_reconnectNeeded.value, server)
        if (next == _reconnectNeeded.value) return
        _reconnectNeeded.value = next
        scope.launch { context.dataStore.edit { it[kReconnectNeeded] = ServerCredentials.encodeTrusted(next) } }
    }

    // ── A device key waiting for a yes (claim approval, 1.5.0) ─────────

    override fun setKeyPending(server: String, pending: com.domovoi.app.net.KeyPending?) {
        val clean = ServerCredentials.normalize(server)
        if (clean.isBlank()) return
        val next = if (pending == null) _keyPending.value - clean else _keyPending.value + (clean to pending)
        if (next != _keyPending.value) _keyPending.value = next
    }

    override fun keyPendingAt(server: String): com.domovoi.app.net.KeyPending? =
        _keyPending.value[ServerCredentials.normalize(server)]

    /** Kept in the device key vault beside the keys, under a slot of its
     *  own per server: never [deviceKeyFor]'s, so never sent but by
     *  [com.domovoi.app.net.PendingDeviceKey]. */
    private fun pendingSlot(clean: String) = "$PENDING_KEY_SLOT$clean"
    private fun pendingRequestSlot(clean: String) = "$PENDING_REQUEST_SLOT$clean"

    override fun pendingDeviceKeyFor(server: String): Pair<String, String>? {
        val clean = ServerCredentials.normalize(server)
        if (clean.isBlank()) return null
        val key = deviceKeys[pendingSlot(clean)]?.takeIf { it.isNotBlank() } ?: return null
        val id = deviceKeys[pendingRequestSlot(clean)]?.takeIf { it.isNotBlank() } ?: return null
        return key to id
    }

    @Synchronized
    override fun rememberPendingDeviceKey(server: String, key: String?, requestId: String?): Boolean {
        val clean = ServerCredentials.normalize(server)
        if (clean.isBlank()) return false
        val keep = key != null && requestId != null
        val next = ServerCredentials.withToken(
            ServerCredentials.withToken(deviceKeys, pendingSlot(clean), if (keep) key else null),
            pendingRequestSlot(clean), if (keep) requestId else null,
        )
        if (next == deviceKeys) return !deviceKeysUnreadable()
        setDeviceKeys(next)
        return writeDeviceKeys()
    }

    /**
     * A yes to this phone's `device_key` ask at [server]: the key it was
     * handed becomes its device key there (in place of a lost one), and the
     * inactive copy goes. False when there was none, or it couldn't be kept.
     */
    @Synchronized
    fun promotePendingDeviceKey(server: String): Boolean {
        val (key, _) = pendingDeviceKeyFor(server) ?: return false
        val clean = ServerCredentials.normalize(server)
        // A key this phone holds is replaced only when the house's last
        // registration said it is lost (R7F-ANDROID-ID-1); else it stays
        // and the handed one goes.
        if (!com.domovoi.app.net.pendingKeyMayReplace(
                deviceKeyFor(clean) != null, reconnectNeededAt(clean), keyPendingAt(clean)?.reason,
            )
        ) {
            Log.w(TAG, "a device_key yes while this phone's key is not lost: the held key is kept")
            rememberPendingDeviceKey(clean, null, null)
            setKeyPending(clean, null)
            return false
        }
        val next = ServerCredentials.withToken(
            ServerCredentials.withToken(
                ServerCredentials.withToken(deviceKeys, clean, key), pendingSlot(clean), null,
            ),
            pendingRequestSlot(clean), null,
        )
        setDeviceKeys(next)
        _deviceKeysChanged.value += 1
        setReconnectNeeded(clean, false)
        setKeyPending(clean, null)
        identityTouched()
        return writeDeviceKeys()
    }

    /** Whether "Not now" still hides the who's-using card at [server]. */
    fun whoSnoozedAt(server: String, nowMs: Long = System.currentTimeMillis()): Boolean =
        com.domovoi.app.net.whoSnoozed(_whoSnooze.value[ServerCredentials.normalize(server)]?.toLongOrNull(), nowMs)

    /** "Not now" ([atMs]) or show it again (null). */
    fun setWhoSnooze(server: String, atMs: Long?) {
        val next = ServerCredentials.withOwner(_whoSnooze.value, server, atMs?.toString())
        if (next == _whoSnooze.value) return
        _whoSnooze.value = next
        scope.launch { context.dataStore.edit { it[kWhoSnooze] = ServerCredentials.encodeOwners(next) } }
    }

    // ── Someone waiting for an admin (net.ClaimWaitingBook, 1.5.1) ─────

    override fun claimNotifiedAt(server: String): String? = _claimNotified.value[ServerCredentials.normalize(server)]

    override fun setClaimNotifiedAt(server: String, latestAt: String?) {
        val next = ServerCredentials.withOwner(_claimNotified.value, server, latestAt)
        if (next == _claimNotified.value) return
        _claimNotified.value = next
        scope.launch { context.dataStore.edit { it[kClaimNotified] = ServerCredentials.encodeOwners(next) } }
    }

    override fun claimHintDismissedAt(server: String): String? = _claimDismissed.value[ServerCredentials.normalize(server)]

    override fun setClaimHintDismissedAt(server: String, latestAt: String?) {
        val next = ServerCredentials.withOwner(_claimDismissed.value, server, latestAt)
        if (next == _claimDismissed.value) return
        _claimDismissed.value = next
        scope.launch { context.dataStore.edit { it[kClaimDismissed] = ServerCredentials.encodeOwners(next) } }
    }

    // ── Admin phones (net.AdminPhoneMarks, 1.5.1) ──────────────────────

    /** Whether this phone signed in as admin at [server] and hasn't signed out. */
    fun adminPhoneAt(server: String): Boolean = ServerCredentials.normalize(server) in _adminPhones.value

    /** Whether today's grant held here is [server]'s (expired or not: it
     *  was taken after a sign-in there that no sign-out ended). */
    fun grantHeldFor(server: String): Boolean =
        readGrant()?.let { ServerCredentials.normalize(it.server) == ServerCredentials.normalize(server) } == true

    override fun markAdminPhone(server: String, on: Boolean) {
        val key = ServerCredentials.normalize(server)
        if (key.isBlank()) return
        val next = if (on) _adminPhones.value + key else _adminPhones.value - key
        if (next == _adminPhones.value) return
        _adminPhones.value = next
        scope.launch { context.dataStore.edit { it[kAdminPhones] = ServerCredentials.encodeTrusted(next) } }
    }

    override fun clearAdminPhones() {
        if (_adminPhones.value.isEmpty()) return
        _adminPhones.value = emptySet()
        scope.launch { context.dataStore.edit { it[kAdminPhones] = ServerCredentials.encodeTrusted(emptySet()) } }
    }

    @Synchronized
    private fun forgetDeviceKey(url: String) {
        val clean = ServerCredentials.normalize(url)
        if (clean.isBlank()) return
        // Never written while the vault is unread (writeDeviceKeys): the
        // forget stays in memory, and the read that works later can't bring
        // the key back on its own (setDeviceKeys).
        if (deviceKeys.containsKey(pendingSlot(clean)) || deviceKeys.containsKey(pendingRequestSlot(clean))) {
            setDeviceKeys(deviceKeys - pendingSlot(clean) - pendingRequestSlot(clean))
            scope.launch { synchronized(this@Prefs) { writeDeviceKeys() } }
        }
        setKeyPending(clean, null)
        if (deviceKeys.containsKey(clean)) {
            setDeviceKeys(deviceKeys - clean)
            _deviceKeysChanged.value += 1
            scope.launch { synchronized(this@Prefs) { writeDeviceKeys() } }
        }
        if (clean in deviceIds) setDeviceIds(deviceIds - clean)
        identityTouched()
    }

    private fun setDeviceIds(next: Map<String, String>) {
        deviceIds = next
        scope.launch { context.dataStore.edit { it[kDeviceIds] = ServerCredentials.encodeOwners(next) } }
    }

    // ── Away chat (away/AwayKeyBook) ───────────────────────────────────

    override fun awayEnrolmentFor(server: String): com.domovoi.app.away.AwayEnrolment? =
        com.domovoi.app.away.AwayKeys.decode(awayRecords[ServerCredentials.normalize(server)])

    override fun awayPinFor(server: String): com.domovoi.app.away.AwayPin? {
        val raw = _awayPins.value[ServerCredentials.normalize(server)] ?: return null
        return com.domovoi.app.away.AwayPin(raw.removePrefix("1").removePrefix(":").ifEmpty { null })
    }

    @Synchronized
    override fun clearAwayPin(server: String) {
        val clean = ServerCredentials.normalize(server)
        if (clean !in _awayPins.value) return
        awayPinStore.set(clean, null)
    }

    @Synchronized
    override fun rememberAwayPin(server: String, pin: com.domovoi.app.away.AwayPin): Boolean {
        val clean = ServerCredentials.normalize(server)
        if (clean.isBlank()) return false
        val held = awayPinFor(clean)
        // Sticky: a commitment seen once is never replaced by another, and
        // one is never forgotten for a pin that has none.
        if (held?.commit != null && pin.commit != null && held.commit != pin.commit) return false
        val commit = pin.commit ?: held?.commit
        val value = if (commit == null) "1" else "1:$commit"
        if (_awayPins.value[clean] == value) return true
        awayPinStore.set(clean, value)
        return true
    }

    /** [rememberAwayPin], returning only once the pin is on disk: a kill
     *  right after a DAC2 handshake must not lose it (a lost pin leaves the
     *  house open to a later downgrade to DAC1). */
    suspend fun rememberAwayPinDurably(server: String, pin: com.domovoi.app.away.AwayPin): Boolean {
        val kept = rememberAwayPin(server, pin)
        awayPinStore.flush()
        return kept
    }

    /** Whether away chat is set up on this phone for [server]. */
    fun holdsAway(server: String): Boolean = awayEnrolmentFor(server) != null

    /** Bumped by every away-key wipe (away/AwayKeyBook.awayWipes): an
     *  enrolment in flight across one is not kept. */
    @Volatile
    override var awayWipes: Long = 0L
        private set

    @Synchronized
    override fun keepAwayEnrolmentUnlessWiped(server: String, e: com.domovoi.app.away.AwayEnrolment, wipesSeen: Long): Boolean =
        awayWipes == wipesSeen && rememberAwayEnrolment(server, e)

    /** Written at once (commit): the house answered for these keys only. */
    @Synchronized
    override fun rememberAwayEnrolment(server: String, e: com.domovoi.app.away.AwayEnrolment?): Boolean =
        writeAwayEnrolment(server, e, houseGone = e == null)

    /** The at-home check setting away chat up again: the keys go, the house
     *  does not (unsent messages stay). */
    @Synchronized
    override fun dropAwayKeysForSetUpAgain(server: String): Boolean = writeAwayEnrolment(server, null, houseGone = false)

    private fun writeAwayEnrolment(server: String, e: com.domovoi.app.away.AwayEnrolment?, houseGone: Boolean): Boolean {
        val clean = ServerCredentials.normalize(server)
        if (e == null) awayWipes++
        if (houseGone) com.domovoi.app.away.AwayLinks.houseGone(clean)
        // Whatever the reason (set up again too), the saved chat list was read under this enrolment.
        if (e == null) com.domovoi.app.away.AwayLinks.enrolmentEnded(clean)
        // Any wipe of the enrolment (chat off, unpair, ...) resets the DAC2 pin.
        if (e == null) clearAwayPin(clean)
        if (clean.isBlank()) return false
        val gone = if (e == null) awayEnrolmentFor(clean) else null
        // An enrolment that lands after the token went (an unpair, a forget)
        // is not kept: the away keys belong to a paired phone.
        if (e != null && ServerCredentials.tokenFor(deviceTokens, clean) == null) return false
        val next = ServerCredentials.withToken(awayRecords, clean, e?.let { com.domovoi.app.away.AwayKeys.encode(it) })
        if (next != awayRecords) {
            awayRecords = next
            _awayChanged.value += 1
            // The record first, then the link: a session that starts in
            // between finds no enrolment.
            if (e == null) com.domovoi.app.away.AwayLinks.stopAll()
            if (e == null) awayKeysGone(gone)
        }
        // Wiped again now the record is gone: a read that started in between could have saved a copy.
        if (e == null) com.domovoi.app.away.AwayLinks.enrolmentEnded(clean)
        // Set up again, or turned off here: what was said before is over.
        setAwayRecheck(clean, false)
        setAwayNote(clean, null)
        return writeAwayVault()
    }

    /** The house's away link as last heard for [server] ([state]: `ready`,
     *  `starting`, `publishing`, …), kept with its enrolment; nothing else
     *  about it changes (no re-check or note is cleared). */
    @Synchronized
    override fun setAwayState(server: String, state: String?, at: Long?) {
        val clean = ServerCredentials.normalize(server)
        val e = awayEnrolmentFor(clean) ?: return
        val stamp = at.takeIf { com.domovoi.app.away.AwayText.starting(state) }
        if (e.state == state && e.stateAt == stamp) return
        val next = ServerCredentials.withToken(awayRecords, clean, com.domovoi.app.away.AwayKeys.encode(e.copy(state = state, stateAt = stamp)))
        awayRecords = next
        _awayChanged.value += 1
        awayWrites.submit { writeAwayVault() }
    }

    /** Wipe away chat's keys for [url] (and stop its link). */
    @Synchronized
    override fun forgetAway(url: String) {
        val clean = ServerCredentials.normalize(url)
        // Even with nothing kept yet: an enrolment in flight is not kept.
        awayWipes++
        if (clean.isBlank()) return
        com.domovoi.app.away.AwayLinks.houseGone(clean)
        // Pairing again starts over: the DAC2 pin goes with the keys.
        setAwayPqState(clean, null)
        if (clean in _awayPins.value) {
            awayPinStore.set(clean, null)
        }
        if (clean in awayRecords) {
            val gone = awayEnrolmentFor(clean)
            // The record first, then the link (as above).
            awayRecords = awayRecords - clean
            _awayChanged.value += 1
            com.domovoi.app.away.AwayLinks.stopAll()
            awayWrites.submit { writeAwayVault() }
            awayKeysGone(gone)
        }
        // Wiped again now the record is gone: a read that started in between could have saved a copy.
        com.domovoi.app.away.AwayLinks.enrolmentEnded(clean)
        setAwayRecheck(clean, false)
        setAwayNote(clean, null)
    }

    /** Whether away chat is set up on this phone for any server. */
    @Synchronized
    fun holdsAnyAway(): Boolean = awayRecords.isNotEmpty()

    /**
     * Away chat's keys for a server just went: Tor's client-auth key file
     * goes now, directly rather than through an away session, which may not
     * exist (R7-TOR-3; away/AwayTorFiles.kt). With the last enrolment gone,
     * Tor's state and cache go too, off this thread.
     */
    private fun awayKeysGone(gone: com.domovoi.app.away.AwayEnrolment?) {
        val files = context.filesDir
        // That enrolment's key file only (R7F-ANDROID-ID-4).
        runCatching { com.domovoi.app.away.AwayTorFiles.clearAuthFor(files, gone?.onionHost) }
        if (awayRecords.isEmpty()) {
            scope.launch { if (!holdsAnyAway()) runCatching { com.domovoi.app.away.AwayTorFiles.clearAll(files) } }
        }
    }

    @Synchronized
    override fun setAwayRecheck(server: String, on: Boolean) {
        val next = if (on) ServerCredentials.withTrusted(_awayRecheck.value, server)
        else ServerCredentials.withoutTrusted(_awayRecheck.value, server)
        if (next == _awayRecheck.value) return
        _awayRecheck.value = next
        awayWrites.submit { context.dataStore.edit { it[kAwayRecheck] = ServerCredentials.encodeTrusted(_awayRecheck.value) } }
    }

    /** The away line kept for [server] (a status re-check's answer). */
    override fun awayNoteFor(server: String): String? = _awayNotes.value[ServerCredentials.normalize(server)]

    @Synchronized
    override fun setAwayNote(server: String, line: String?) {
        val next = ServerCredentials.withOwner(_awayNotes.value, server, line)
        if (next == _awayNotes.value) return
        _awayNotes.value = next
        awayWrites.submit { context.dataStore.edit { it[kAwayNotes] = ServerCredentials.encodeOwners(_awayNotes.value) } }
    }

    fun awayOfferedFor(server: String): Boolean = ServerCredentials.isTrusted(_awayOffered.value, server)

    @Synchronized
    fun setAwayOffered(server: String, offered: Boolean) {
        val next = if (offered) ServerCredentials.withTrusted(_awayOffered.value, server)
        else ServerCredentials.withoutTrusted(_awayOffered.value, server)
        if (next == _awayOffered.value) return
        _awayOffered.value = next
        awayWrites.submit { context.dataStore.edit { it[kAwayOffered] = ServerCredentials.encodeTrusted(_awayOffered.value) } }
    }

    // ── "Listening as" ────────────────────────────────────────────────

    /** Pick who the phone listens as on the active server: a person id, or
     *  null for the household. Picking whose the phone is goes back to
     *  following the phone (web player.jsx SpokenAudio.setPerson). */
    fun setListenerPersonId(id: String?) {
        val server = ServerCredentials.normalize(_serverUrl.value)
        if (server.isBlank()) return
        val stored = ListenerPicks.toStore(id, deviceOwnerFor(server)?.id, sharedHere(server))
        setListenerPicks(ServerCredentials.withOwner(_listenerPicks.value, server, stored))
    }

    /** The raw pick for [server]: a person id, [ListenerPicks.HOUSEHOLD], or
     *  null (follow the phone). What a listening-history row is sent with. */
    fun listenerPickFor(server: String): String? = _listenerPicks.value[ServerCredentials.normalize(server)]

    /** Whether [server] last said this phone is a shared screen. */
    fun sharedHere(server: String): Boolean =
        ServerCredentials.sharedAnswerFor(_sharedScreens.value, server) == true

    private fun setListenerPicks(next: Map<String, String>) {
        if (next != _listenerPicks.value) {
            _listenerPicks.value = next
            scope.launch { context.dataStore.edit { it[kListenerPicks] = ServerCredentials.encodeOwners(next) } }
        }
        recomputeListener()
    }

    private fun recomputeListener() {
        val server = ServerCredentials.normalize(_serverUrl.value)
        _listenerPersonId.value = ListenerPicks.effective(
            _listenerPicks.value[server], deviceOwnerFor(server)?.id, sharedHere(server),
        )
    }

    // ── Lyrics ─────────────────────────────────────────────────────────

    fun setLyricsPanelOpen(open: Boolean) {
        _lyricsPanelOpen.value = open
        scope.launch { context.dataStore.edit { it[kLyricsPanelOpen] = open } }
    }

    fun setLyricsSheetOpen(open: Boolean) {
        _lyricsSheetOpen.value = open
        scope.launch { context.dataStore.edit { it[kLyricsSheetOpen] = open } }
    }

    /** Set [room]'s lyrics nudge (clamped to ±10 000 ms; zero forgets it). */
    fun setLyricsRoomNudge(room: String, ms: Long) {
        val next = LyricsNudge.with(_lyricsRoomNudge.value, room, ms)
        if (next == _lyricsRoomNudge.value) return
        _lyricsRoomNudge.value = next
        scope.launch { context.dataStore.edit { it[kLyricsRoomNudge] = LyricsNudge.encode(next) } }
    }

    // ── Developer options (DeveloperOptions.Store) ─────────────────────

    override fun loadDeveloperOptions(): Boolean? = developerOptions

    override fun saveDeveloperOptions(on: Boolean) {
        developerOptions = on
        scope.launch { context.dataStore.edit { it[kDeveloperOptions] = on } }
    }

    private companion object {
        const val TAG = "Prefs"
        const val CLAIM_KEYS_FILE = "domovoi-claim-keys"
        const val CLAIM_KEYS_ALIAS = "domovoi-claim-keys"
        val CLAIM_KEYS_AAD: ByteArray = "domovoi-claim-keys-v1".toByteArray(Charsets.UTF_8)
        const val CALENDAR_KEYS_FILE = "domovoi-calendar-keys"
        const val CALENDAR_KEYS_ALIAS = "domovoi-calendar-keys"
        val CALENDAR_KEYS_AAD: ByteArray = "domovoi-calendar-keys-v1".toByteArray(Charsets.UTF_8)
        const val DEVICE_KEYS_FILE = "domovoi-device-keys"
        const val DEVICE_KEYS_ALIAS = "domovoi-device-keys"
        val DEVICE_KEYS_AAD: ByteArray = "domovoi-device-keys-v1".toByteArray(Charsets.UTF_8)
        /** The device key vault's slots for a `device_key` ask's inactive
         *  key and its request id: never a server address. */
        const val PENDING_KEY_SLOT = "pending-key|"
        const val PENDING_REQUEST_SLOT = "pending-request|"
        const val RING_KEYS_FILE = "domovoi-ring-keys"
        const val RING_KEYS_ALIAS = "domovoi-ring-keys"
        val RING_KEYS_AAD: ByteArray = "domovoi-ring-keys-v1".toByteArray(Charsets.UTF_8)
        const val AWAY_KEYS_FILE = "domovoi-away-keys"
        const val AWAY_KEYS_ALIAS = "domovoi-away-keys"
        val AWAY_KEYS_AAD: ByteArray = "domovoi-away-keys-v1".toByteArray(Charsets.UTF_8)

        private val deviceOwnersSerializer = MapSerializer(String.serializer(), DeviceOwner.serializer())

        fun decodeDeviceOwners(raw: String?): Map<String, DeviceOwner> =
            raw?.let { runCatching { Json.decodeFromString(deviceOwnersSerializer, it) }.getOrNull() } ?: emptyMap()

        fun encodeDeviceOwners(map: Map<String, DeviceOwner>): String = Json.encodeToString(deviceOwnersSerializer, map)

        private val voiceInfoSerializer = MapSerializer(String.serializer(), String.serializer())

        fun decodeVoiceInfo(raw: String?): Map<String, String> =
            raw?.let { runCatching { Json.decodeFromString(voiceInfoSerializer, it) }.getOrNull() } ?: emptyMap()

        fun encodeVoiceInfo(map: Map<String, String>): String = Json.encodeToString(voiceInfoSerializer, map)
    }
}
