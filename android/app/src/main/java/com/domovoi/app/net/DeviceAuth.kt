package com.domovoi.app.net

import okhttp3.HttpUrl
import okhttp3.Interceptor
import okhttp3.Request
import okhttp3.Response
import java.io.IOException

/**
 * The household device token on the wire.
 *
 * Domovoi asks a household device to prove it belongs before it may change
 * anything (`X-Device-Token`, see docs/SECURITY_PRIVACY.md). One phone-wide
 * OkHttp interceptor is what makes that true of EVERY request this app
 * makes to its server — the JSON client, media3's audio/video data source
 * and Coil's image loads all run on the same [okhttp3.OkHttpClient] —
 * rather than of the handful of call sites somebody remembered.
 *
 * And ONLY to its server. The interceptor is authoritative about where the
 * token goes ([TokenScope]): a request to any other scheme, host or port
 * leaves without it, whatever header a caller put on it. Before 2026-10-08
 * the token rode on everything the client sent — a radio stream's host, the
 * LAN sweep's probes, a URL another app pushed into the media session.
 *
 * WebSockets go through the same client and the same interceptor; the
 * upgrade requests the app builds ([ApiClient.wsRequest]) also set the
 * header themselves so a reader of StateBus or DropinCallClient can see
 * what is sent, and the interceptor still decides.
 */
const val DEVICE_TOKEN_HEADER = "X-Device-Token"

/** Smallest household token the server will store — the pairing screen
 *  refuses anything shorter so a typo never becomes a saved credential.
 *  Mirrors DEVICE_TOKEN_MIN_LEN in domovoi/admin_auth.py. */
const val DEVICE_TOKEN_MIN_LEN = 12

/** Largest, likewise (DEVICE_TOKEN_MAX_LEN). */
const val DEVICE_TOKEN_MAX_LEN = 128

/**
 * True when [token] is a value this phone may put in a header at all:
 * printable ASCII, 0x20 through 0x7E.
 *
 * This matters because OkHttp does NOT degrade gracefully — `Headers`
 * `require(c == '\t' || c in ' '..'~')` and throws
 * `IllegalArgumentException` on the request builder, on EVERY request the
 * app makes, with the offending value in the message (`X-Device-Token` is
 * not in OkHttp's `isSensitiveHeader` set, so it is not redacted). A
 * server will never mint a token outside this set, but the pairing screen
 * is a paste target, so the check belongs in front of the save.
 *
 * Tab is legal to OkHttp and still refused here: the server trims it away
 * at the edges and refuses it anywhere else.
 */
fun isStorableDeviceToken(token: String): Boolean =
    token.length in DEVICE_TOKEN_MIN_LEN..DEVICE_TOKEN_MAX_LEN &&
        token.all { it.code in 0x20..0x7E }

/** The token as it may appear in a header, or null: blank is "not paired",
 *  and a value OkHttp would refuse is dropped rather than thrown (an
 *  IllegalArgumentException here would escape through every call in the
 *  app AND carry the token in its message). */
internal fun headerSafeToken(token: String?): String? =
    token?.trim()?.takeIf { it.isNotEmpty() && it.all { c -> c.code in 0x20..0x7E } }

/**
 * Something the active server has to prove before the token goes to it
 * (security round 3, A6-03: its identity, after every network change).
 * [requireAdmitted] returns normally when a token-bearing request to
 * [base] may go out now and throws an [IOException] — the request never
 * leaves — otherwise. Consulted only when there is a token to protect:
 * by the interceptor for every request, and by [ApiClient.tokenForDownload]
 * for the one save-to-device route the system DownloadManager makes with
 * the token.
 */
fun interface TokenGate {
    @Throws(IOException::class)
    fun requireAdmitted(base: HttpUrl)

    /** Whether a refusal from [base] may raise the pairing screen (a server
     *  that has not proved itself must not invite a paste of the token). */
    fun admitsPairingPrompt(base: HttpUrl?): Boolean = base != null
}

class DeviceAuthInterceptor(
    /** The token for the server at a saved address. Looked up by the base
     *  the request is scoped to — never read as "the active token" on its
     *  own — so a request intercepted between a server switch's two
     *  writes (address first, token second) cannot pair the new address
     *  with the old household's token (A6-01 review). */
    private val tokenFor: (base: String) -> String?,
    /** The active server; the token goes to it and nowhere else. */
    private val baseUrlProvider: () -> String?,
    private val gate: TokenGate? = null,
    /** What the server has said about the token ([TokenHealth]): a token
     *  it refused is not sent again, and while it asks the phone to wait,
     *  nothing that would carry the token is sent at all. */
    private val health: TokenHealth? = null,
    /** The device key for the server at a saved address (net/DeviceKey.kt),
     *  looked up by the base the request is scoped to, like the token. */
    private val deviceKeyFor: (base: String) -> String? = { null },
) : Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
        val request = chain.request()
        // Whatever a caller set, the decision is made here: the token and
        // the device key are only ever this interceptor's.
        val stripped = request.newBuilder().removeHeader(DEVICE_TOKEN_HEADER).removeHeader(DEVICE_KEY_HEADER).build()
        // The claim key a caller set (DeviceRegistry) goes only where the
        // token would: to the active server, once it has proved who it is.
        // A request the token skips (room mode, another host, no token, a
        // refused one) carries it only after that same proof, and never off
        // the active server (security review 2026-11-22, L56).
        val claimed = request.header(CLAIM_KEY_HEADER) != null
        val unclaimed = if (claimed) stripped.newBuilder().removeHeader(CLAIM_KEY_HEADER).build() else stripped
        // Room mode: the household token goes nowhere (net/HouseholdLock.kt),
        // and neither does the device key.
        if (HouseholdLock.roomModeActive) return chain.proceed(unclaimed)
        val raw = baseUrlProvider()
        val base = TokenScope.baseOf(raw)
        val wsUpgrade = request.tag(TokenScope.WsUpgrade::class.java) != null
        if (!TokenScope.admits(base, request.url, wsUpgrade)) return chain.proceed(unclaimed)
        // The device key (1.5.0): the active server itself (its exact port:
        // never the drop-in socket's), on the routes that read it, the key
        // that server issued. Like the claim key it goes only once the
        // server has proved who it is, token or not.
        val onServer = TokenScope.sameServer(base, request.url) && DeviceKeyRoutes.carries(request.url.encodedPath)
        // The two exceptions to the exact port (1.6.0), each an upgrade the
        // app built, to the active server's host: the kids' room listen-in
        // socket on the core's port, and the calls sockets (those two paths
        // only).
        val onCore = wsUpgrade && TokenScope.sameHost(base, request.url) &&
            (DeviceKeyRoutes.carriesOnCore(request.url.encodedPath) || CallSocketRoutes.carries(request.url.encodedPath))
        val deviceKey = if (onServer || onCore) {
            // A `device_key` claim request's own calls present the key it was
            // handed (inactive until the yes) instead of the one held; for
            // the active server alone, on those routes alone.
            headerSafeDeviceKey(pendingDeviceKey(request, raw) ?: raw?.let(deviceKeyFor))
        } else {
            null
        }
        val bare = if (deviceKey != null) stripped.newBuilder().header(DEVICE_KEY_HEADER, deviceKey).build() else stripped
        /** Sent without the token: a claim or device key only once the server proved itself. */
        fun withoutToken(): Response {
            if (claimed || deviceKey != null) gate?.requireAdmitted(base!!)
            return chain.proceed(bare)
        }
        val token = headerSafeToken(raw?.let(tokenFor) ?: partingToken(request, raw, base)) ?: return withoutToken()
        val server: String = raw ?: return chain.proceed(unclaimed)
        if (health != null) {
            // Refused once: never again, until a new token (or the person)
            // says otherwise. Without it the request is an unpaired phone's,
            // which the server's wrong-token count never sees.
            if (health.isRejected(server)) return withoutToken()
            val wait = health.waitMs(server)
            if (wait > 0) throw TokenThrottledException(wait)
        }
        gate?.requireAdmitted(base!!)
        val response = chain.proceed(bare.newBuilder().header(DEVICE_TOKEN_HEADER, token).build())
        // Only the server's own answers (its scheme, host and port) speak for
        // its token; the drop-in socket on the core's port keeps its own count.
        if (health != null && TokenScope.sameServer(base!!, request.url)) {
            health.observe(server, token, headerSafeToken(tokenFor(server)), response)
        }
        return response
    }
}

/**
 * The household token "forget the token" just dropped, for the goodbye calls
 * made right after it (the house revoking the away keys, the calendars
 * withdrawn): the phone forgets the token and the away keys FIRST, without
 * waiting on the house, and those calls still prove they are this phone.
 * Carried in the coroutine context of the calls made for it
 * (`withContext(PartingToken(server, token)) { … }`); [ApiClient] tags its
 * requests with it, and [DeviceAuthInterceptor] uses it only when no token
 * is held for [server], only for [server] itself while it is the active
 * one, and after the same proof as the token always needs.
 */
class PartingToken(val server: String, val token: String) :
    kotlin.coroutines.AbstractCoroutineContextElement(PartingToken) {
    companion object Key : kotlin.coroutines.CoroutineContext.Key<PartingToken>
    override fun toString(): String = "PartingToken(…)"
}

/** The [PartingToken] tagged on [request], when it is for the active
 *  server [raw], the request goes to that server itself, and it is one of
 *  the goodbye calls ([PartingRoutes]: a DELETE on its two paths). */
internal fun partingToken(request: Request, raw: String?, base: okhttp3.HttpUrl?): String? {
    val parting = request.tag(PartingToken::class.java) ?: return null
    if (raw == null || !TokenScope.sameServer(base, request.url)) return null
    if (!PartingRoutes.carries(request.method, request.url.encodedPath, base)) return null
    val norm = com.domovoi.app.data.ServerCredentials::normalize
    return parting.token.takeIf { norm(parting.server) == norm(raw) }
}

/**
 * The only calls a [PartingToken] goes on (core-0191 hardening): the two
 * goodbyes "forget the token" sends, each a DELETE: the away keys revoked
 * (`/api/away/enroll`) and this phone's calendars withdrawn
 * (`/api/calendar/phones/{device_id}`). Paths are read after the saved
 * server's own path, if it has one.
 */
internal object PartingRoutes {
    private val PATHS = listOf(
        Regex("^/api/away/enroll$"),
        Regex("^/api/calendar/phones/[A-Za-z0-9._:%-]+$"),
    )

    fun carries(method: String, encodedPath: String, base: okhttp3.HttpUrl? = null): Boolean {
        if (!method.equals("DELETE", ignoreCase = true)) return false
        val prefix = base?.encodedPath?.trimEnd('/').orEmpty()
        val path = if (prefix.isNotEmpty() && encodedPath.startsWith("$prefix/")) encodedPath.removePrefix(prefix) else encodedPath
        return PATHS.any { it.matches(path) }
    }
}

/** The [PendingDeviceKey] tagged on [request], when it is for the active
 *  server [raw] and the request is one of its claim request's own calls
 *  ([PendingKeyRoutes]). */
internal fun pendingDeviceKey(request: Request, raw: String?): String? {
    val pending = request.tag(PendingDeviceKey::class.java) ?: return null
    if (raw == null || !PendingKeyRoutes.carries(request.url.encodedPath)) return null
    val norm = com.domovoi.app.data.ServerCredentials::normalize
    return pending.secret.takeIf { norm(pending.server) == norm(raw) }
}

/** Put the token on a request this app builds itself (the WS upgrades).
 *  Same drop-rather-than-throw rule as the interceptor, which still has the
 *  last word on whether it stays. */
fun Request.Builder.withDeviceToken(token: String?): Request.Builder =
    also { b -> headerSafeToken(token)?.let { b.header(DEVICE_TOKEN_HEADER, it) } }

/**
 * True when a refusal is the server asking to be paired rather than asking
 * for the admin password: the device tier answers `401` (nothing, or a
 * stale token) and `403` (a credential that does not authorize this tier),
 * and names the header in the detail. An admin-tier `401 admin session
 * required` is a different conversation and must not send the phone to the
 * pairing screen.
 */
fun isDeviceTokenRefusal(status: Int, body: String?): Boolean {
    if (status != 401 && status != 403) return false
    val text = body.orEmpty()
    return text.contains("device token", ignoreCase = true) ||
        text.contains(DEVICE_TOKEN_HEADER, ignoreCase = true)
}

/** The core's and the web's own device-tier refusals, word for word
 *  (domovoi/admin_auth.py require_device / require_device_read, the
 *  guest-queue gate): the only bodies that mean "this household token is
 *  not accepted". [isDeviceTokenRefusal] matches any body naming the header,
 *  which is right for raising the pairing screen; a plugin's own 401 that
 *  happens to mention it must not make the phone drop its token (review
 *  N-T2, 2026-10-17). */
private val SERVER_DEVICE_REFUSALS = setOf(
    "$DEVICE_TOKEN_HEADER or admin session required",
    "$DEVICE_TOKEN_HEADER required — the dashboard cookie does not authorize device-tier actions",
)

fun isServerDeviceRefusal(status: Int, body: String?): Boolean {
    if (status != 401 && status != 403) return false
    val detail = runCatching {
        (DomovoiJson.parseToJsonElement(body.orEmpty()) as? kotlinx.serialization.json.JsonObject)
            ?.get("detail")?.let { it as? kotlinx.serialization.json.JsonPrimitive }
            ?.takeIf { it.isString }?.content
    }.getOrNull() ?: return false
    return detail in SERVER_DEVICE_REFUSALS
}

/** What the phone says when the server refuses an action because only an
 *  admin may take it: the phone has no admin session, so the raw
 *  `401 … {"detail":"admin session required"}` is never shown (the phone
 *  admin audit, 22 Nov 2026). The same sentence as Friend Houses'. */
const val ADMIN_ONLY = "Only an admin can do that, on the dashboard."

/** The admin tiers' own refusals, word for word (domovoi/admin_auth.py
 *  require_admin_mutation / _security / _security_read, and
 *  domovoi/auth.py require_admin for plugins). Matched whole, never as a
 *  substring: the device tier's "X-Device-Token or admin session required"
 *  ends with the same words and means "pair this phone". */
private const val ADMIN_SESSION_REQUIRED = "admin session required"
private const val ADMIN_COOKIE_ONLY = "mutations require Authorization: Bearer"

fun isAdminRefusal(status: Int, body: String?): Boolean {
    if (status != 401 && status != 403) return false
    val detail = runCatching {
        (DomovoiJson.parseToJsonElement(body.orEmpty()) as? kotlinx.serialization.json.JsonObject)
            ?.get("detail")?.let { it as? kotlinx.serialization.json.JsonPrimitive }
            ?.takeIf { it.isString }?.content
    }.getOrNull()?.trim() ?: return false
    return detail == ADMIN_SESSION_REQUIRED || detail.startsWith(ADMIN_COOKIE_ONLY)
}
