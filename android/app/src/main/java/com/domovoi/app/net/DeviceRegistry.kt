package com.domovoi.app.net

import android.content.Context
import android.os.Build
import android.provider.Settings
import com.domovoi.app.AppContainer
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put

/**
 * This install's identity on the server — the Android half of the web's
 * DeviceIdentity (web/static/data.js).
 *
 * The id is the one [com.domovoi.app.data.Prefs.deviceId] already mints for
 * resume positions, so a phone is ONE device everywhere: renaming it relabels
 * its room-queue entries, and an admin block on it covers both features.
 *
 * [registerDevice] is idempotent and safe on every launch — the server seeds
 * `name` only when the row is new, so sending the phone's own name
 * ([phoneName]) can't stomp a name someone chose.
 *
 * **Whose phone this is** ("this is me", 2026-11-12; web/backend/api/
 * devices.py `claim_decision`). The server decides, and every device answer
 * (the registration's and the claim's) says who the phone belongs to:
 * `owner_person_id` / `owner_person_name` / `owner_claimed_at`. That answer
 * is what the app stores and shows, per server ([rememberDeviceAnswer]),
 * never what it asked for, so a refused claim is never shown as the owner.
 * The registration no longer carries an owner at all: an app start must not
 * undo a claim made on the People page, in the dashboard, or by an admin.
 * Only [claimThisPhone] ("this is me" / "not me", and the Connection
 * panel's picker) changes it.
 */

@Serializable
data class DeviceRow(
    @SerialName("device_id") val deviceId: String = "",
    val name: String = "",
    val platform: String? = null,
    @SerialName("last_seen_at") val lastSeenAt: String? = null,
    /** Whether an admin marked this device a shared screen (V014). Absent
     *  from a server older than shared screens — see [sharedScreenAnswer]. */
    @SerialName("shared_screen") val sharedScreen: Boolean? = null,
    @SerialName("owner_person_id") val ownerPersonId: Long? = null,
    @SerialName("owner_person_name") val ownerPersonName: String? = null,
    @SerialName("owner_claimed_at") val ownerClaimedAt: String? = null,
    /** This sign-in is confirmed, so the person's chats follow onto it
     *  (V133). Null: the house doesn't say (an older one). */
    @SerialName("chats_follow") val chatsFollow: Boolean? = null,
)

/** The person a server says this phone is: [id] on THAT server, the name
 *  it had in the answer, and when this phone itself last said "this is
 *  me" (null after an admin set it, or a claim from before keys). */
@Serializable
data class DeviceOwner(
    val id: Long,
    val name: String = "",
    val claimedAt: String? = null,
    /** Whether this sign-in is confirmed (`chats_follow`): the person's chats
     *  follow onto this phone. Null: the house doesn't say. */
    val chatsFollow: Boolean? = null,
)

/** Where whose-phone-this-is and the claim key are kept, per server
 *  (normalised address). [com.domovoi.app.data.Prefs] in the app; a map in
 *  the tests. */
interface ClaimBook {
    fun deviceOwnerFor(server: String): DeviceOwner?
    fun claimKeyFor(server: String): String?

    /** Store [owner] (null: nobody) as the phone's owner at [server], and
     *  [claimKey] as the key it holds there (null: none). */
    fun rememberDeviceOwner(server: String, owner: DeviceOwner?, claimKey: String?)
    fun setSharedScreen(url: String, shared: Boolean)
}

/** The header the claim key goes in (devices.py CLAIM_KEY_HEADER). */
const val CLAIM_KEY_HEADER = "X-Domovoi-Claim-Key"

/** The header this phone names itself by on the calls that act as its
 *  person (the server's files.caller_device_id). */
const val DEVICE_ID_HEADER = "X-Device-Id"

/** The headers a call acting as this phone's person carries: its id, and
 *  the claim key when it holds one for that server. */
fun claimHeaders(deviceId: String, claimKey: String?): Map<String, String> = buildMap {
    put(DEVICE_ID_HEADER, deviceId)
    headerSafeClaimKey(claimKey)?.let { put(CLAIM_KEY_HEADER, it) }
}

/** A claim key as the server mints it (url-safe base64, 43 characters):
 *  printable ASCII only, or nothing — OkHttp throws on anything else, with
 *  the value in its message. */
internal fun headerSafeClaimKey(key: String?): String? =
    key?.trim()?.takeIf { it.isNotEmpty() && it.length <= 200 && it.all { c -> c.code in 0x21..0x7E } }

/**
 * What a device answer means for the phone at its server, or null when the
 * answer says nothing about whose it is (a server from before V035). The
 * web's DeviceIdentity.rememberOwner rule: the key comes once, in the
 * answer to the claim that minted it; a phone that is nobody's now, or
 * whose person changed without a new key (an admin set it), holds none.
 */
data class OwnerAnswer(val owner: DeviceOwner?, val claimKey: String?)

fun ownerAnswer(answer: JsonObject, before: DeviceOwner?, heldKey: String?): OwnerAnswer? {
    if ("owner_person_id" !in answer) return null
    val id = (answer["owner_person_id"] as? JsonPrimitive)?.longOrNull
    val next = id?.let {
        DeviceOwner(
            id = it,
            name = (answer["owner_person_name"] as? JsonPrimitive)?.contentOrNull.orEmpty(),
            claimedAt = (answer["owner_claimed_at"] as? JsonPrimitive)?.takeIf { p -> p !is JsonNull }?.contentOrNull,
            chatsFollow = (answer["chats_follow"] as? JsonPrimitive)?.booleanOrNull,
        )
    }
    val minted = headerSafeClaimKey((answer["claim_key"] as? JsonPrimitive)?.takeIf { it !is JsonNull }?.contentOrNull)
    val key = when {
        minted != null -> minted
        next == null -> null
        before != null && before.id != next.id -> null
        else -> heldKey
    }
    return OwnerAnswer(next, key)
}

/** Store what [answer] says about the phone at [server] (the server the
 *  call was made to, read before it: never the active one afterwards). */
fun rememberDeviceAnswer(book: ClaimBook, server: String, answer: JsonObject) {
    val row = runCatching { answer.decode<DeviceRow>() }.getOrNull() ?: return
    book.setSharedScreen(server, sharedScreenAnswer(row))
    ownerAnswer(answer, book.deviceOwnerFor(server), book.claimKeyFor(server))?.let {
        book.rememberDeviceOwner(server, it.owner, it.claimKey)
    }
    // A change away from a person ended the admin sign-in here (the
    // server's `admin_ended`): the identity change already ends it on the
    // phone, so this is the same forget, harmless twice. Its `refresh:
    // "full"` needs nothing: the identity change runs the one blocking
    // refresh (net/PersonScope.kt), never a second.
    if (ownerChangeFlags(answer).adminEnded) AdminSessions.ownerChanged()
}

/** A claim collected from an approved request ([answer]: its device row
 *  with the claim key, once), stored for [server] like a claim's answer,
 *  under the registration's lock. */
suspend fun storeCollectedClaim(book: ClaimBook, server: String, answer: JsonObject): DeviceOwner? =
    registering.withLock {
        rememberDeviceAnswer(book, server, answer)
        book.deviceOwnerFor(server)
    }

/** What this phone is called when the OS gives no name of its own. Never
 *  its model (Build.MODEL and the like): a model is not what anyone calls
 *  their phone, and the listener line in rooms shows this name. */
const val PHONE_NAME_FALLBACK = "Android phone"

/**
 * The name this phone goes by at the house (its queue tag, the "Listen
 * along" listener line on room cards): the name its owner set on the phone
 * ([userSet], Settings > About phone > Device name), trimmed, else
 * [fallback]. Only a SEED: the server keeps a name someone chose, and the
 * real answer is whatever they type in the Connection panel.
 */
fun listenerName(userSet: String?, fallback: String): String =
    userSet?.trim()?.takeIf { it.isNotEmpty() } ?: fallback

/** Settings.Global.DEVICE_NAME, the phone's user-set name; null when the
 *  OS has none or won't say. */
fun userSetDeviceName(context: Context): String? =
    runCatching { Settings.Global.getString(context.contentResolver, Settings.Global.DEVICE_NAME) }.getOrNull()

/** This phone's name as sent to the house ([listenerName]). */
fun phoneName(context: Context): String = listenerName(userSetDeviceName(context), PHONE_NAME_FALLBACK)

/** Upsert this device's row and refresh last_seen_at. Returns null on any
 *  failure — the app works unnamed, queue entries just carry no tag. The
 *  answer also says whether this install is a shared screen and whose it
 *  is, which is remembered for the server that gave it (net/SharedScreen.kt,
 *  [rememberDeviceAnswer]). */
suspend fun registerDevice(app: AppContainer): DeviceRow? = runCatching {
    val row = registerWith(
        app.api, app.prefs, app.prefs, app.prefs.serverUrl.value,
        app.phoneName(), "Android ${Build.VERSION.RELEASE}; ${Build.MODEL}",
    )
    // The server answered: a good moment to send the songs waiting in the
    // listening-history outbox (listens/ListenLog.kt).
    app.listens.flushSoon()
    // And to take up this phone's own ask the house still holds (a "Someone
    // new" one waits days; 1.5.1), collecting a yes that came meanwhile.
    app.resumeOwnAsk(app.prefs.serverUrl.value)
    row
}.getOrNull()

/** One registration at a time, app-wide: two first registrations racing
 *  (the shell's start and the Connection panel, say) would have the server
 *  mint ONE key, answer it to one of them, and tell the other
 *  `device_key_ok: false`, which reads as a lost key. One after the other,
 *  the second presents the key the first stored. */
private val registering = Mutex()

/**
 * The registration itself, for [server]: the body (with `want_device_key`,
 * always), the call (sent only while [server] is still the active one; the
 * interceptor adds the device key this phone holds there), and the answer
 * stored for [server]: whose the phone is, and the device key.
 *
 *  * `device_key` (just minted, answered once): kept, before anything else
 *    can register.
 *  * `device_key_ok: false` (the row has a key this phone didn't present:
 *    lost to a reinstall, cleared storage, a Keystore that forgot its key;
 *    or a claimed row with no key and no matching claim key): the id and
 *    the key are KEPT and the phone says it needs an admin to reconnect it
 *    to its chats ([DeviceKeyBook.setReconnectNeeded], core-0131). Only
 *    "Start fresh on this phone" starts over ([startFreshAt]).
 *  * `device_key_ok: true`: nothing changes (a reconnect note goes).
 *  * Neither (a server from before 1.5.0): the phone carries on keyless.
 *
 * Once sent, a registration runs to the end even if its caller is
 * cancelled ([NonCancellable]): the server may already have minted the key,
 * which it answers only once. Most callers are `LaunchedEffect`s keyed on
 * the live connection, which restart the moment a fresh pairing comes live;
 * a key minted for the cancelled one was dropped, and the next registration
 * read as a lost key on a phone paired seconds before (devcore check
 * 2026-11-30).
 *
 * Throws on a failure.
 */
suspend fun registerWith(
    api: ApiClient,
    book: ClaimBook,
    keys: DeviceKeyBook,
    server: String,
    name: String,
    userAgent: String,
): DeviceRow = registering.withLock { withContext(NonCancellable) { registerLocked(api, book, keys, server, name, userAgent) } }

/** The registration's `device_key_pending` to keep: none while the key
 *  vault can't be read (R7F-ANDROID-ID-1). */
fun keyPendingUnlessUnreadable(pending: KeyPending?, unreadable: Boolean): KeyPending? = pending.takeUnless { unreadable }

/**
 * Whether a yes to this phone's `device_key` ask may put the key it was
 * handed in place of a key it HOLDS (R7F-ANDROID-ID-1): only when the
 * house's last registration said this phone's key is lost ([reconnectNeeded],
 * or the stored note's reason `lost`). Without a held key it always may.
 * Otherwise the held key stays and the handed one is dropped.
 */
fun pendingKeyMayReplace(holdsKey: Boolean, reconnectNeeded: Boolean, pendingReason: String?): Boolean =
    !holdsKey || reconnectNeeded || pendingReason == "lost"

/** The most one registration call may take, end to end. */
const val REGISTER_CALL_TIMEOUT_MS = 20_000L

/** [registerWith]'s body, under its lock and not cancellable. */
private suspend fun registerLocked(
    api: ApiClient,
    book: ClaimBook,
    keys: DeviceKeyBook,
    server: String,
    name: String,
    userAgent: String,
): DeviceRow {
    // Each registration call has an overall limit (REGISTER_CALL_TIMEOUT_MS):
    // it runs not cancellable under the lock, so one that hung would hold
    // every later registration and claim behind it.
    suspend fun post(deviceId: String, headers: Map<String, String> = emptyMap()): JsonObject =
        api.post(
            "/api/devices/register", registerPayload(deviceId, name, userAgent), headers = headers, onlyTo = server,
            callTimeoutMs = REGISTER_CALL_TIMEOUT_MS,
        )
            as? JsonObject ?: throw java.io.IOException("unexpected registration answer")
    // The claim key this phone holds there goes with the registration
    // (devices.py `_device_key`, pre-merge review M1): a row that says
    // "this is me" but has no device key yet is given its first key only
    // on a registration that presents it. Without it the answer is
    // `device_key_ok: false`, and the phone would start over below under a
    // new id, leaving that row's claim and private chats behind for good.
    val obj = post(keys.deviceIdFor(server), registrationHeaders(book.claimKeyFor(server)))
    // A device key that needs a yes (claim approval, 1.5.0): what the note
    // asks for, the right ask or the admin's. Never a reason to start over.
    // Not while the phone can't READ its keys (R7F-ANDROID-ID-1): it
    // presented none because the vault failed to open, and an ask then
    // would retire a key still on disk.
    val unreadable = withContext(Dispatchers.IO) { keys.deviceKeysUnreadable() }
    keys.setKeyPending(server, keyPendingUnlessUnreadable(keyPending(obj), unreadable))
    when (val key = deviceKeyAnswer(obj)) {
        is DeviceKeyAnswer.Minted -> withContext(Dispatchers.IO) {
            // Only into an empty place: a key held for this server is never
            // replaced from a registration answer (the server mints one only
            // for a row without one; owner decision, the server enforces it).
            if (keys.deviceKeyFor(server) == null) keys.rememberDeviceKey(server, key.reveal())
            keys.setReconnectNeeded(server, false)
            // A key of its own now: an inactive one from an ask is no use.
            if (keys.pendingDeviceKeyFor(server) != null) keys.rememberPendingDeviceKey(server, null, null)
        }
        DeviceKeyAnswer.Ok -> withContext(Dispatchers.IO) {
            keys.setReconnectNeeded(server, false)
            if (keys.pendingDeviceKeyFor(server) != null) keys.rememberPendingDeviceKey(server, null, null)
        }
        // The row's key is not the one this phone presented (or it holds a
        // claim and no matching claim key came). The id and the key are
        // KEPT (core-0131): starting over on its own would leave this
        // phone's private chats behind for good. The phone says it needs an
        // admin, and only the person's "Start fresh on this phone" starts
        // over ([startFreshAt]). Not when the phone could not READ its keys:
        // it presented none because the vault failed to open, not because
        // the key is gone.
        DeviceKeyAnswer.Lost -> if (!unreadable) {
            keys.setReconnectNeeded(server, true)
        }
        DeviceKeyAnswer.None -> {}
    }
    rememberDeviceAnswer(book, server, obj)
    return obj.decode()
}

/**
 * "Start fresh on this phone" (core-0131), the person's own choice after
 * the warning: this phone forgets its key at [server], takes a NEW device
 * id there and registers under it. Its private chats there stay on the
 * server, out of its reach. The only way the app starts over at a server
 * it keeps (forgetting the server is the other). Throws on a failure of
 * the registration.
 */
suspend fun startFreshAt(
    api: ApiClient,
    book: ClaimBook,
    keys: DeviceKeyBook,
    server: String,
    name: String,
    userAgent: String,
): DeviceRow {
    registering.withLock {
        withContext(Dispatchers.IO) { keys.startOverAt(server) }
        keys.setReconnectNeeded(server, false)
    }
    return registerWith(api, book, keys, server, name, userAgent)
}

/** [startFreshAt] for the active server. */
suspend fun startFreshOnThisPhone(app: AppContainer): DeviceRow = startFreshAt(
    app.api, app.prefs, app.prefs, app.prefs.serverUrl.value,
    app.phoneName(), "Android ${Build.VERSION.RELEASE}; ${Build.MODEL}",
)

/** The registration's headers: the claim key held for its server, when
 *  there is one (only what the interceptor lets through goes out: the
 *  active server, once it proved itself). */
fun registrationHeaders(claimKey: String?): Map<String, String> =
    headerSafeClaimKey(claimKey)?.let { mapOf(CLAIM_KEY_HEADER to it) } ?: emptyMap()

/**
 * The register body. No `owner_person_id`: left out, the server keeps the
 * person the phone already has. Sending it (as this app did until
 * 2026-11-12, `null` when the local "This phone belongs to" was unset)
 * would undo, on every app start, a claim made on the People page or by an
 * admin. Whose the phone is comes back in the answer instead.
 *
 * `want_device_key: true` on EVERY registration (core-0063): this app keeps
 * the key, so the server may mint one for a row that has none. A 1.4.x app
 * never asked, so its row stayed keyless and this app's first start gets
 * the key without pairing again.
 */
fun registerPayload(deviceId: String, name: String, userAgent: String): JsonObject =
    buildJsonObject {
        put("device_id", deviceId)
        put("name", name)
        put("platform", "android")
        put("user_agent", userAgent)
        put(WANT_DEVICE_KEY, true)
    }

/** Rename this device. Throws so the Settings panel can report the failure. */
suspend fun renameDevice(app: AppContainer, name: String): DeviceRow {
    val server = app.prefs.serverUrl.value
    val answer = app.api.patch(
        "/api/devices/${android.net.Uri.encode(app.prefs.deviceIdFor(server))}",
        buildJsonObject { put("name", name) },
        onlyTo = server,
    )
    (answer as? JsonObject)?.let { rememberDeviceAnswer(app.prefs, server, it) }
    return answer.decode()
}

// ─── "This is me" ─────────────────────────────────────────────────────────

/**
 * "This is me" ([personId]) or "not me" (null) for THIS phone at [server]:
 * `PUT /api/devices/{id}/person` with `X-Device-Id` and, when one is held,
 * the claim key. The answer is stored for [server] ([rememberDeviceAnswer])
 * and returned: whose the phone is NOW, which is what the caller shows.
 *
 * Throws [ApiException] on a refusal (the caller shows the server's
 * sentence, [claimRefusal]). A refusal that says the phone can't prove
 * whose it is drops the stored key: it no longer works.
 */
suspend fun claimThisPhone(
    api: ApiClient,
    book: ClaimBook,
    server: String,
    deviceId: String,
    personId: Long?,
): DeviceOwner? = registering.withLock {
    // Under the registration's lock: a registration answered just before
    // the claim can't land after it and put the old owner back.
    val path = "/api/devices/${encodePathSegment(deviceId)}/person"
    val body = buildJsonObject { if (personId == null) put("person_id", JsonNull) else put("person_id", personId) }
    val answer = try {
        api.put(path, body, headers = claimHeaders(deviceId, book.claimKeyFor(server)), onlyTo = server)
    } catch (e: ApiException) {
        if (claimRefusal(e.status, apiDetail(e), refusalCode(e.body)) == ClaimRefusal.CantProve) {
            book.rememberDeviceOwner(server, book.deviceOwnerFor(server), null)
        }
        throw e
    }
    val obj = answer as? JsonObject ?: throw java.io.IOException("unexpected claim answer")
    rememberDeviceAnswer(book, server, obj)
    book.deviceOwnerFor(server)
}

/** The server's refusals of a claim (the hand-off's table), by what the app
 *  does about each. */
enum class ClaimRefusal {
    /** Another phone or browser already has the person: ask their devices
     *  (claim approval) or an admin. */
    TakenByAnother,
    /** This phone said "this is me" before claims had keys and can't prove
     *  it yet: confirm its device key first (`claim_needs_approval`). */
    NeedsApproval,
    /** The house can't tell the caller is this phone: it named itself
     *  without the device key its row holds ("only that phone or browser
     *  itself, or an admin"; `device_key_missing` since 1.5.1). */
    NotThisDevice,
    /** No claim key, or the wrong one: drop it, offer "this is me". */
    CantProve,
    /** Only an admin can do this one (`claim_needs_admin`): the dashboard
     *  or admin on this phone. */
    NeedsAdmin,
    /** An admin marked this phone a shared screen. */
    SharedScreen,
    /** The person (or the device row) is gone: refresh People. */
    Gone,
    Other,
}

fun claimRefusal(status: Int, detail: String?, code: String? = null): ClaimRefusal {
    val d = detail.orEmpty()
    // The house's `code` first (1.5.0); the words for an older one. Any
    // other code (claim_blocked, too_many_requests, a 409 that isn't the
    // shared screen's...) is its own refusal, said in the house's words:
    // never read as a shared screen by its status alone (core-0191).
    when (code) {
        ClaimCodes.CLAIMED_ELSEWHERE -> return ClaimRefusal.TakenByAnother
        ClaimCodes.NEEDS_APPROVAL -> return ClaimRefusal.NeedsApproval
        ClaimCodes.SHARED_SCREEN -> return ClaimRefusal.SharedScreen
        ClaimCodes.KEY_REQUIRED -> return ClaimRefusal.CantProve
        ClaimCodes.NEEDS_ADMIN -> return ClaimRefusal.NeedsAdmin
        // The keyed device's refusal, saying why (1.5.1): this phone, unproven.
        ClaimCodes.DEVICE_KEY_MISSING -> return ClaimRefusal.NotThisDevice
        null -> Unit
        else -> return if (status == 404) ClaimRefusal.Gone else ClaimRefusal.Other
    }
    return when {
        // A 409 without a code: an older server's shared screen.
        status == 409 -> ClaimRefusal.SharedScreen
        status == 404 -> ClaimRefusal.Gone
        status != 403 -> ClaimRefusal.Other
        d.contains("already claimed by another phone or browser") -> ClaimRefusal.TakenByAnother
        d.contains("only that phone or browser itself") -> ClaimRefusal.NotThisDevice
        d.contains("can't prove it is") || d.contains("say \"this is me\" again") -> ClaimRefusal.CantProve
        else -> ClaimRefusal.Other
    }
}

/**
 * Why this phone couldn't prove it is itself when the house refused its
 * claim as another device's ("only that phone or browser itself, or an
 * admin, can change whose it is", core-0204/0205). The claim always
 * carries this phone's device key when it holds one (DeviceKeyRoutes has
 * `/api/devices`), so that refusal means the key wasn't there to send, or
 * the house no longer takes it, or (by the house's own word) the app is
 * too old to prove it.
 *
 * Since 1.5.1 the house says `device_key_missing` with `update_app` (true
 * for any phone row). What this phone knows about its own key comes first:
 * an up-to-date app with an unreadable vault or a lost key is not helped by
 * "update the app". Only when it holds a readable key the house still
 * didn't get is the house's `update_app` taken at its word.
 */
enum class ClaimKeyCause {
    /** The key vault can't be read right now: try again. */
    Unreadable,
    /** No key for this house, or one the house no longer takes: the
     *  lost-key route (an admin confirms a new one). */
    Lost,
    /** The house says this app is too old to prove it ([ClaimCodes.APP_UPDATE_REQUIRED]). */
    UpdateApp,
}

/** [ClaimKeyCause] for a refused claim, or null when it says nothing about
 *  the key. [keyHeld]: a device key is held for the house; [reconnectNeeded]:
 *  the house last answered the registration `device_key_ok: false`. */
fun claimKeyCause(
    refusal: ClaimRefusal,
    code: String?,
    unreadable: Boolean,
    keyHeld: Boolean,
    reconnectNeeded: Boolean,
    /** The refusal's `update_app` (`device_key_missing`). */
    updateApp: Boolean = false,
): ClaimKeyCause? = when {
    code == ClaimCodes.APP_UPDATE_REQUIRED -> ClaimKeyCause.UpdateApp
    refusal != ClaimRefusal.NotThisDevice -> null
    unreadable -> ClaimKeyCause.Unreadable
    !keyHeld || reconnectNeeded -> ClaimKeyCause.Lost
    code == ClaimCodes.DEVICE_KEY_MISSING && updateApp -> ClaimKeyCause.UpdateApp
    else -> null
}

/** The refusal's `update_app` (`device_key_missing`, 1.5.1): true only when
 *  the house said so. */
fun refusalUpdateApp(body: String?): Boolean =
    (refusalBody(body)?.get("update_app") as? kotlinx.serialization.json.JsonPrimitive)
        ?.let { if (it.isString) null else it.content.toBooleanStrictOrNull() } == true

const val CLAIM_KEY_UNREADABLE =
    "This phone can’t read its saved key right now, so the house can’t tell it’s this phone. Try again in a moment."
const val CLAIM_KEY_LOST =
    "This phone has lost its key for this house, so the house can’t tell it’s this phone. An admin can confirm it."
const val CLAIM_UPDATE_APP = "Update the Domovoi app to do this."

/** What to say for [cause], or null to say the house's own sentence. */
fun claimKeyCauseText(cause: ClaimKeyCause?): String? = when (cause) {
    ClaimKeyCause.Unreadable -> CLAIM_KEY_UNREADABLE
    ClaimKeyCause.Lost -> CLAIM_KEY_LOST
    ClaimKeyCause.UpdateApp -> CLAIM_UPDATE_APP
    null -> null
}

/** Whether an admin's sign-in on this phone gets past [refusal]: the
 *  house lets an admin set any device's person (devices.py claim_decision),
 *  except on a shared screen. */
fun claimAdminFixes(refusal: ClaimRefusal?): Boolean = refusal in setOf(
    ClaimRefusal.NotThisDevice,
    ClaimRefusal.NeedsAdmin,
    ClaimRefusal.CantProve,
    ClaimRefusal.TakenByAnother,
    ClaimRefusal.NeedsApproval,
)

/** The `detail` sentence of a refusal, or null. */
fun apiDetail(e: ApiException): String? = runCatching {
    ((DomovoiJson.parseToJsonElement(e.body) as? JsonObject)?.get("detail"))?.jsonPrimitive?.contentOrNull
}.getOrNull()?.takeIf { it.isNotBlank() }

/** A device id as one URL path segment (they are `[A-Za-z0-9._:-]`, but
 *  never trust that on the way out). Pure, unlike android.net.Uri. */
internal fun encodePathSegment(s: String): String =
    java.net.URLEncoder.encode(s, "UTF-8").replace("+", "%20")

// ─── The house says whose a device is changed ─────────────────────────────

/** The realtime event the house sends, to EVERY socket, when a device's
 *  person changes (an admin in the dashboard, another device's claim, a
 *  collected approval): `{type, device_id, owner_person_id}`, the fields at
 *  the TOP level of the message (null `owner_person_id`: released). */
const val DEVICE_OWNER_CHANGED_EVENT = "device_owner_changed"

/**
 * Whether a state-socket message says THIS phone's person changed at the
 * active server. [frame]: the event's fields, `{device_id,
 * owner_person_id}` at the top level of the message (WsEvent.payload, which
 * is the message itself when it has no `data`). [eventServer]: the server
 * the socket that heard it was open to. Only a frame naming this phone's
 * `device_id` counts; another device's, one without the field, or no frame
 * at all (null) is never this phone's.
 */
fun ownerChangedForThisDevice(
    type: String,
    frame: kotlinx.serialization.json.JsonElement?,
    eventServer: String,
    activeServer: String,
    deviceId: String,
): Boolean {
    if (type != DEVICE_OWNER_CHANGED_EVENT || deviceId.isBlank()) return false
    val active = com.domovoi.app.data.ServerCredentials.normalize(activeServer)
    if (active.isBlank() || com.domovoi.app.data.ServerCredentials.normalize(eventServer) != active) return false
    val obj = frame as? JsonObject ?: return false
    val id = (obj["device_id"] as? JsonPrimitive)?.takeIf { it !is JsonNull && it.isString }?.contentOrNull ?: return false
    return id == deviceId
}

/**
 * Whether a `device_owner_changed` frame names, as `owner_person_id`, the
 * owner this phone already holds ([heldOwnerId], null for nobody): then it
 * changes nothing here and no refresh runs (what was read is read again,
 * nothing more). A frame without the field (or with something that is not
 * a number or null) is not known to be the same, so it is not this.
 */
fun ownerFrameNamesHeldOwner(frame: kotlinx.serialization.json.JsonElement?, heldOwnerId: Long?): Boolean {
    val obj = frame as? JsonObject ?: return false
    if ("owner_person_id" !in obj) return false
    val named = when (val v = obj["owner_person_id"]) {
        null, is JsonNull -> null
        is JsonPrimitive -> if (v.isString) return false else v.longOrNull ?: return false
        else -> return false
    }
    return named == heldOwnerId
}

/**
 * Whether a state-socket event ([type], [payload]: WsEvent.payload, the
 * message's top-level fields) is a change of whose THIS phone is that it
 * must act on: one naming this phone ([ownerChangedForThisDevice]) and an
 * owner other than the one it holds ([heldOwnerId], null for nobody). The
 * held owner named again (the phone's own claim echoed back) is ignored
 * before anything is read again (claim approval, section 11).
 */
fun ownerFrameNeedsAsk(
    type: String,
    payload: kotlinx.serialization.json.JsonElement?,
    eventServer: String,
    activeServer: String,
    deviceId: String,
    heldOwnerId: Long?,
): Boolean =
    ownerChangedForThisDevice(type, payload, eventServer, activeServer, deviceId) &&
        !ownerFrameNamesHeldOwner(payload, heldOwnerId)

/**
 * `device_owner_changed` frames for this phone while a claim made here is
 * in flight. The claim's own answer says whose the phone is when it is
 * taken; when the claim is REFUSED, a frame heard meanwhile was someone
 * else's change (an admin's, another device's claim), so it is asked
 * about then ([claimEnded] true). Outside a claim a frame is acted on at
 * once ([frame] true).
 */
class OwnerFrames(private val now: () -> Long = System::currentTimeMillis) {
    private var claims = 0
    private var heard = false

    /** Collections read but not yet stored, by request id, since when
     *  (R7F-ANDROID-ID-6): one per id, never counted twice, and none holds
     *  frames longer than [COLLECTION_HOLD_MS], so an answer that is never
     *  stored can't hold every later frame for the life of the process. */
    private val collections = HashMap<String, Long>()

    private fun holding(): Boolean {
        val t = now()
        collections.entries.removeAll { t - it.value > COLLECTION_HOLD_MS }
        return claims > 0 || collections.isNotEmpty()
    }

    @Synchronized
    fun claimStarted() {
        claims++
    }

    /** A frame for this phone that says something changed: true to ask
     *  now, false when it waits for the claim in flight. */
    @Synchronized
    fun frame(): Boolean {
        if (!holding()) return true
        heard = true
        return false
    }

    /** The claim ended; [refused] when the server said no (or it failed).
     *  True when a frame heard during it should be asked about now. */
    @Synchronized
    fun claimEnded(refused: Boolean): Boolean {
        if (claims > 0) claims--
        return settle(refused)
    }

    /** A request's read carried its claim key ([requestId]): frames wait
     *  until it is stored ([collectionEnded]), at most [COLLECTION_HOLD_MS]. */
    @Synchronized
    fun holdCollection(requestId: String) {
        collections[requestId] = now()
    }

    /** That collection was stored (or failed). Nothing for an id not held:
     *  never ends someone else's hold. */
    @Synchronized
    fun collectionEnded(requestId: String, refused: Boolean): Boolean {
        if (collections.remove(requestId) == null) return false
        return settle(refused)
    }

    private fun settle(refused: Boolean): Boolean {
        val ask = refused && heard
        if (!holding() || ask) heard = false
        return ask
    }

    companion object {
        /** The longest a collection read holds frames before it is stored. */
        const val COLLECTION_HOLD_MS = 30_000L
    }
}

/** The waits between tries when the house said whose this phone is
 *  changed and the registration that asks failed (offline for a moment). */
val OWNER_ASK_RETRY_MS: List<Long> = listOf(2_000L, 5_000L, 15_000L)

/** Run [attempt] until it says true, waiting [waits] between tries (one
 *  try, plus one per wait). True when one succeeded. */
suspend fun withRetries(waits: List<Long>, attempt: suspend () -> Boolean): Boolean {
    if (runCatching { attempt() }.getOrDefault(false)) return true
    for (w in waits) {
        kotlinx.coroutines.delay(w)
        if (runCatching { attempt() }.getOrDefault(false)) return true
    }
    return false
}
