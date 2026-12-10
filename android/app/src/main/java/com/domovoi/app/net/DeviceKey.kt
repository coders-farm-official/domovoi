package com.domovoi.app.net

import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull

/**
 * The per-device key (1.5.0, PRIVATE-CHATS.md §2.1; docs/SECURITY_PRIVACY.md
 * "Private chats").
 *
 * The household token is the same on every phone and the device id is
 * self-asserted, so neither can say "this chat is THIS phone's". The server
 * mints a 256-bit device key the first time this phone's row registers
 * asking for one (`want_device_key`), answers it ONCE (`device_key`), and
 * keeps only its SHA-256. The phone keeps it, per server, sealed under an
 * Android Keystore key of its own (data/Prefs.kt), and sends it as
 * [DEVICE_KEY_HEADER] on the routes that decide whose something is
 * ([DeviceKeyRoutes]).
 *
 * Where it goes is the interceptor's decision alone (DeviceAuthInterceptor),
 * by the household token's rules made stricter: only to the ACTIVE server,
 * the very scheme, host and port it was issued by (never the drop-in
 * socket's other port), only after that server has proved its identity
 * (the claim key's L56 rule), never in room mode, never on a redirect to
 * anywhere else, and a header a caller set itself is always stripped. It is
 * never logged and never shown, and it never sits in a data class (whose
 * toString would print it): it is read straight out of the JSON answer.
 */
const val DEVICE_KEY_HEADER = "X-Domovoi-Device-Key"

/** The registration body's ask (core-0063: on EVERY register, at pairing
 *  and on every app start). Without it a 1.5.0 server mints no key. */
const val WANT_DEVICE_KEY = "want_device_key"

/**
 * The routes that carry the device key (core-0056, and the server routes
 * that read it through `devices.caller_device_row`): chat and its files,
 * the deliveries' catch-up read, the state socket, the phone admin grant,
 * a person's music mix, listening history, up next and the room plays that
 * say whose music a room follows, faces, the shared-screen checks of photo
 * search and a photo's details, Photos organizing (hearts, albums), the
 * device's own row ("this is me", the registration itself:
 * `device_key_ok` is only true when the registration presents it), and away
 * chat's setup (`/api/away`: enrol, turn off, status), phone backup
 * (`/api/phone-backup`), and the shares between friend houses
 * (`/api/friend-houses/shares`, and a received file's "Make my own copy").
 * Nothing
 * else: the key proves nothing anywhere else, so it goes nowhere else.
 */
object DeviceKeyRoutes {
    /** Whole-segment prefixes: `/api/chat` covers `/api/chat/threads/7`,
     *  never `/api/chatter`. */
    private val PREFIXES = listOf(
        "/api/chat",
        "/api/help/deliveries",
        "/ws/state",
        "/api/auth/phone-grant",
        "/api/music/listens",
        "/api/music/up-next",
        "/api/faces",
        "/api/media/search",
        // Photos organizing (1.6.0): who is asking decides the hearts, the
        // private albums and who may change an album (photos_organize.py
        // `viewer`), and a photo's details carry the same flags
        // (media_details.py: can_like, can_organize, liked_by).
        "/api/photos",
        "/api/media/items",
        "/api/devices",
        // Away chat's setup (1.5.0): enrol, turn off, status. The house
        // resolves the phone from its key alone.
        "/api/away",
        // Claim approval (1.5.0): an approver's answer, proven by its key
        // (the asker's own routes are under /api/devices).
        "/api/claim-requests",
        // Kids' room listen-in (1.6.0, web/backend/api/kids_rooms.py): the
        // rooms THIS phone may listen to, and the listen log, which only an
        // adult's keyed phone reads.
        "/api/kids-rooms",
        // Phone backup (1.6.0, API_REFERENCE §3.13b): the house backs up
        // only a paired phone it knows by its key, into its owner's place.
        "/api/phone-backup",
        // Photos and files between friend houses (1.6.0): who is asking
        // decides who may answer an offer, cancel, see a share or send
        // (friend_shares.py forwards the key to the core).
        "/api/friend-houses/shares",
        // Calls (1.6.0): the ring key, the person's own ringing choices and
        // their calls, each proven by the key (web/backend/api/calls.py).
        "/api/calls",
    )

    /** The room plays that replace a room's queue (music.py `_note_room_start`). */
    private val EXACT = setOf(
        // An admin sign-in is bound to the phone its key proves (core-0189).
        "/api/auth/login",
        "/api/auth/setup",
        // "Make my own copy" of a received file: the core decides who is
        // asking from the key (files.py make_own_copy).
        "/api/files/make-own-copy",
        "/api/music/play",
        "/api/music/play-playlist",
        "/api/music/play-track",
        "/api/music/play-tracks",
    )

    /** `/api/people/{id}/music-mix`. */
    private val MUSIC_MIX = Regex("^/api/people/[^/]+/music-mix/?$")

    /** `/api/people/{id}/claim-requests` and `/api/people/{id}/devices`:
     *  read by the person's own devices, proven by the key (claim approval). */
    private val PERSON_CLAIMS = Regex("^/api/people/[^/]+/(claim-requests|devices)/?$")

    /** The core's one socket that reads the key (1.6.0): a kids' room
     *  listen-in, `/v1/kids-listen/{room}`, whose rules are the device and
     *  its person (domovoi/kids_room.py `listener_from`). */
    private val CORE_SOCKET = Regex("^/v1/kids-listen/([^/]+)/?$")

    /**
     * Whether an upgrade the app built itself (TokenScope.WsUpgrade) to
     * ANOTHER port of the active server's host (the core's) carries the key:
     * only the kids' room listen-in socket. The drop-in socket on the same
     * port never does.
     */
    fun carriesOnCore(path: String): Boolean {
        val room = CORE_SOCKET.matchEntire(path.substringBefore('?'))?.groupValues?.get(1) ?: return false
        // A room id as rooms have them (roommode/RoomEnrolment.isRoomId), nothing else.
        return com.domovoi.app.roommode.RoomEnrolment.isRoomId(room)
    }

    fun carries(path: String): Boolean {
        val p = path.substringBefore('?')
        if (p in EXACT) return true
        if (MUSIC_MIX.matches(p)) return true
        if (PERSON_CLAIMS.matches(p)) return true
        return PREFIXES.any { p == it || p.startsWith("$it/") }
    }
}

/**
 * The two calls sockets on the core's port (1.6.0, docs/API_REFERENCE.md
 * §3.13d): the ringing line and the answering phone's audio. The house
 * admits them only with the device key, so the interceptor sends it to
 * these two paths on the active server's HOST (the core's port, like the
 * household token on the drop-in socket), on a WebSocket upgrade only.
 * Nothing else on that port gets the key.
 */
object CallSocketRoutes {
    private val AUDIO = Regex("^/v1/calls/[A-Za-z0-9_-]{43}/audio$")

    fun carries(path: String): Boolean {
        val p = path.substringBefore('?')
        return p == "/v1/calls/listen" || AUDIO.matches(p)
    }
}

/** A device key as the server mints it (url-safe base64, 43 characters):
 *  printable ASCII only, or nothing. OkHttp throws on anything else, with
 *  the value in its message. */
internal fun headerSafeDeviceKey(key: String?): String? =
    key?.trim()?.takeIf { it.isNotEmpty() && it.length <= 200 && it.all { c -> c.code in 0x21..0x7E } }

/**
 * Where the device keys are kept, and which device id this phone uses, per
 * server (normalised address). [com.domovoi.app.data.Prefs] in the app; a
 * map in the tests.
 */
interface DeviceKeyBook {
    /** The key this phone holds for [server], or null. Never logged. */
    fun deviceKeyFor(server: String): String?

    /** Keep [key] for [server] (null: forget it). True once it is ON DISK:
     *  the key is answered once, so a write that didn't land is a key lost. */
    fun rememberDeviceKey(server: String, key: String?): Boolean

    /** The device id this phone registers under at [server]. */
    fun deviceIdFor(server: String): String

    /** Forget the key for [server] and start over there under a NEW
     *  device id, which is returned. ONLY on the person's own "Start fresh
     *  on this phone" (after a warning), never on its own (core-0131): the
     *  old id's private chats stay on the server, out of this phone's
     *  reach. Other servers keep their ids and keys. */
    fun startOverAt(server: String): String

    /** Whether [server] last answered `device_key_ok: false`: this phone
     *  needs an admin to reconnect it to its chats ([RECONNECT_NEEDED]).
     *  The id and key are kept meanwhile. */
    fun reconnectNeededAt(server: String): Boolean

    fun setReconnectNeeded(server: String, needed: Boolean)

    /** Whether the keys could not be READ (the vault failed to open: a
     *  Keystore hiccup), as opposed to holding none. A `device_key_ok:
     *  false` then says nothing about a key lost, so no admin note and no
     *  "Start fresh" follow from it. An implementation may try the read
     *  again here. */
    fun deviceKeysUnreadable(): Boolean = false

    /** The registration's `device_key_pending` at [server] (null: none):
     *  what the note asks for (net/ClaimApproval.kt). Not a secret. */
    fun setKeyPending(server: String, pending: KeyPending?) {}

    fun keyPendingAt(server: String): KeyPending? = null

    /** The inactive key a `device_key` claim request was handed at
     *  [server], with that request's id: never sent but on its own calls,
     *  and the device key only after the yes. Null: none. */
    fun pendingDeviceKeyFor(server: String): Pair<String, String>? = null

    /** Keep ([key] and [requestId]) or forget (null) the inactive key. True
     *  once it is on disk. */
    fun rememberPendingDeviceKey(server: String, key: String?, requestId: String?): Boolean = false
}

/** What the app says while a server answers `device_key_ok: false`
 *  (core-0131; the iPhone says the same). */
const val RECONNECT_NEEDED = "This phone needs an admin to reconnect it to its chats."

/** What a registration answer says about the device key. */
sealed interface DeviceKeyAnswer {
    /** Just minted: keep it. Comes once. */
    data class Minted(private val key: String) : DeviceKeyAnswer {
        /** The key itself, kept out of [toString]. */
        fun reveal(): String = key
        override fun toString(): String = "Minted(key=…)"
    }

    /** The key this phone presented is this row's: nothing to do. */
    data object Ok : DeviceKeyAnswer

    /** The row has a key and this phone didn't present it: lost. */
    data object Lost : DeviceKeyAnswer

    /** Nothing said: a server from before 1.5.0 (no field at all), or one
     *  that keeps no keys yet. The phone works keyless. */
    data object None : DeviceKeyAnswer
}

/** Read [answer]'s `device_key` / `device_key_ok` (devices.py register). */
fun deviceKeyAnswer(answer: JsonObject): DeviceKeyAnswer {
    val minted = headerSafeDeviceKey((answer["device_key"] as? JsonPrimitive)?.takeIf { it !is JsonNull }?.contentOrNull)
    if (minted != null) return DeviceKeyAnswer.Minted(minted)
    return when ((answer["device_key_ok"] as? JsonPrimitive)?.takeIf { it !is JsonNull }?.booleanOrNull) {
        true -> DeviceKeyAnswer.Ok
        false -> DeviceKeyAnswer.Lost
        null -> DeviceKeyAnswer.None
    }
}

/** A fresh device id: `android-` and 12 hex digits from SecureRandom (the
 *  server takes 3–64 of `[A-Za-z0-9._:-]`), for a new install's first id
 *  ([firstDeviceId]) and for a phone starting over. Long enough that it
 *  can't land on another phone's row (older installs kept a 4-digit one). */
fun newDeviceId(random: java.util.Random = java.security.SecureRandom()): String {
    val bytes = ByteArray(6).also { random.nextBytes(it) }
    return "android-" + bytes.joinToString("") { "%02x".format(it) }
}

/** This install's first device id: the one [saved] from before (an
 *  existing install keeps its own, whatever its length), else a new one
 *  like [newDeviceId] (R7-APP-7: no longer 4 hex digits from Random). */
fun firstDeviceId(saved: String?, random: java.util.Random = java.security.SecureRandom()): String =
    saved ?: newDeviceId(random)
