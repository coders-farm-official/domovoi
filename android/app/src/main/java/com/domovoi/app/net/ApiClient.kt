package com.domovoi.app.net

import com.domovoi.app.data.Prefs
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import okhttp3.Call
import okhttp3.Callback
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import java.io.IOException
import java.net.UnknownServiceException
import java.util.concurrent.TimeUnit
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

val DomovoiJson = Json {
    ignoreUnknownKeys = true
    explicitNulls = false
    coerceInputValues = true
    isLenient = true
}

/** The header a Domovoi server names a deliberate refusal in (the core's
 *  ai_features.py / egress.py REFUSAL_HEADER): see [ApiException.refusal]. */
const val REFUSAL_HEADER = "X-Domovoi-Refusal"

class ApiException(
    val status: Int,
    message: String,
    /** The server asked this phone to pair, not to log in (see
     *  [isDeviceTokenRefusal]) — the UI routes to the pairing screen. */
    val deviceTokenRequired: Boolean = false,
    /** The response body (its first 4,096 characters; the message keeps
     *  200); empty when there was none. */
    val body: String = "",
    /** The server's `X-Domovoi-Refusal` header, when it sent one: why it
     *  refused in a word ("ai-off": the household's AI features are off;
     *  "internet-off"). Null for any other error. */
    val refusal: String? = null,
    /** The server's `Retry-After` header in seconds (a 429's "wait this
     *  long"), when it sent a number; null otherwise. */
    val retryAfterSec: Long? = null,
) : IOException(message) {
    /**
     * The part of the house the server says failed, from `failed` in a JSON
     * error body: "music_player" (a room's music player, on the domovoi
     * server) or "satellite" (2026-10-01, the core's music controls and
     * casts). Null when the server named none — an older core, or any other
     * error. Read from [body], or from the message's copy of it.
     */
    val failedPart: String? by lazy {
        val text = body.ifBlank { message?.substringAfter(": ", "").orEmpty() }
        runCatching {
            (DomovoiJson.parseToJsonElement(text) as? JsonObject)
                ?.get("failed")?.let { it as? JsonPrimitive }
                ?.takeIf { it.isString }?.content
        }.getOrNull()
    }
}

/** An [ApiException]'s message: "{status} {reason}: {body}", or, for an
 *  admin-only refusal, [ADMIN_ONLY] alone, so a toast that shows the message
 *  as it is never shows the raw 401 ([isAdminRefusal]). */
fun apiErrorMessage(status: Int, reason: String, body: String): String =
    if (isAdminRefusal(status, body)) ADMIN_ONLY else "$status $reason: ${body.take(200)}"

/** What a web framework says by itself for a status (FastAPI's default
 *  `detail` for a bare HTTPException): not a word from the house. */
private val GENERIC_DETAILS = setOf(
    "Bad Request", "Unauthorized", "Forbidden", "Not Found", "Method Not Allowed", "Conflict",
    "Unprocessable Entity", "Too Many Requests", "Internal Server Error", "Bad Gateway",
    "Service Unavailable", "Gateway Timeout",
)

/**
 * The house's own sentence for a failed call (core-0090/0091): the JSON
 * `detail` of the error body, exactly as sent — a string, or the `message`
 * of an error object (`{code, message}`, listen along; `{error: {message}}`,
 * the room queue's coded errors). Null when there is
 * none: not an [ApiException], no JSON body, a list (a validation error), or
 * only the framework's own reason ("Not Found"). Never the status, the
 * reason phrase or the raw body.
 */
fun houseDetail(e: Throwable): String? {
    val api = e as? ApiException ?: return null
    val text = api.body.ifBlank { api.message?.substringAfter(": ", "").orEmpty() }
    val detail = runCatching { (DomovoiJson.parseToJsonElement(text) as? JsonObject)?.get("detail") }.getOrNull()
    val sentence = when (detail) {
        is JsonPrimitive -> detail.takeIf { it.isString }?.content
        is JsonObject -> ((detail["message"] ?: (detail["error"] as? JsonObject)?.get("message")) as? JsonPrimitive)
            ?.takeIf { it.isString }?.content
        else -> null
    }?.trim()
    return sentence?.takeIf { it.isNotEmpty() && it !in GENERIC_DETAILS }
}

/** The `code` of an error object `detail` (`{code, message}`): what the app
 *  decides by, never the message text. Null for any other error. */
fun houseErrorCode(e: Throwable): String? {
    val api = e as? ApiException ?: return null
    return runCatching {
        ((DomovoiJson.parseToJsonElement(api.body) as? JsonObject)?.get("detail") as? JsonObject)
            ?.get("code")?.let { it as? JsonPrimitive }?.takeIf { it.isString }?.content
    }.getOrNull()
}

/**
 * What to show for a failed call to the house (core-0090): the house's own
 * sentence ([houseDetail]) as is, else [fallback], a plain line naming the
 * action ("Couldn't play that in the garage."). An admin-only refusal says
 * only that.
 */
fun houseErrorText(e: Throwable, fallback: String): String = when {
    e is ApiException && isAdminRefusal(e.status, e.body) -> ADMIN_ONLY
    else -> houseDetail(e) ?: fallback
}

/** What a failed "Play on…"/cast/play-in-room says when the house's detail
 *  is not one of its own plain sentences (the iPhone app says the same). */
const val HOUSE_PLAY_FALLBACK = "The house couldn't play it there. Try again."

// The same rules as the iPhone app's.
/** An "error:"-style prefix anywhere, any case ("MPD error: …", "error: timeout"). */
private val ERROR_PREFIX = Regex("""(?i)error\s*:""")
/** The words "mpd" and "errno", and "traceback" anywhere, any case. */
private val TECHNICAL_WORDS = Regex("""(?i)\bmpd\b|\berrno\b|traceback""")
/** An exception-like name: an identifier ending in Error/Exception,
 *  case-sensitive so a plain "error" in a sentence doesn't trip it
 *  ("ConnectionRefusedError", "KeyError", "java.io.IOException"). */
private val EXCEPTION_NAME = Regex("""\b[A-Za-z_][A-Za-z0-9_.$]*(Error|Exception)\b""")

/** True when [text] reads like a program's error rather than a sentence
 *  for a person: an "error:" prefix, MPD, errno, a traceback, an exception name. */
fun isTechnicalDetail(text: String): Boolean =
    ERROR_PREFIX.containsMatchIn(text) || TECHNICAL_WORDS.containsMatchIn(text) ||
        EXCEPTION_NAME.containsMatchIn(text)

/**
 * The house's [detail] for a failed play/cast/queue change, shown only when
 * it is one of its own plain sentences (trimmed); anything technical-looking
 * ([isTechnicalDetail]), blank or missing is [HOUSE_PLAY_FALLBACK].
 */
fun plainHouseDetail(detail: String?): String {
    val text = detail?.trim().orEmpty()
    return if (text.isEmpty() || isTechnicalDetail(text)) HOUSE_PLAY_FALLBACK else text
}

/**
 * What a failed play in a room says: an admin-only refusal says only that;
 * the house's sentence through [plainHouseDetail]; no sentence at all, the
 * plain line naming the room ([playFailedText]).
 */
fun housePlayErrorText(e: Throwable, room: String? = null): String = when {
    e is ApiException && isAdminRefusal(e.status, e.body) -> ADMIN_ONLY
    else -> houseDetail(e)?.let(::plainHouseDetail) ?: playFailedText(room)
}

/** core-0091's plain line for a play the house refused without a word of
 *  its own: with the room when it is known. */
fun playFailedText(room: String? = null): String =
    room?.trim()?.takeIf { it.isNotEmpty() }?.let { "Couldn't play that in $it." } ?: "Couldn't play that here. Try again."

/** What a read dropped by a change of identity says ([failureText]). */
const val IDENTITY_CHANGED_TEXT = "This phone's sign-in changed. Reading again."

/**
 * Toast text for a failed mutation (CONVENTIONS rule 4). A non-2xx response is
 * the backend's fault, not the network's, so it shows the house's own
 * sentence ([houseDetail]) and nothing else — never "{status} {reason}:
 * {body}" (core-0090: a toast read 'play failed: 404 Not Found: {"detail":…'),
 * with "<action> failed. Try again." when the house gave none. Only a real
 * transport failure is blamed on the connection.
 */
fun failureText(action: String, e: Throwable): String {
    val detail = e.message?.trim()?.takeIf { it.isNotEmpty() }
    return when {
        // Only an admin may do this, and a phone is never one: say that alone.
        e is ApiException && isAdminRefusal(e.status, e.body) -> ADMIN_ONLY
        e is ApiException -> houseDetail(e) ?: "$action failed. Try again."
        // A cleartext refusal (CleartextPolicy or the platform) is not an
        // outage: say why, so the address can be corrected.
        e is UnknownServiceException -> "$action failed: ${detail ?: "not permitted"}"
        // Neither is a request this app refused to send. Both of these are
        // IOExceptions so that every caller's existing failure path applies,
        // which is right — but it put them in the "(offline?)" branch below,
        // where the phone blamed the network for its own decision. The server
        // asking us to wait, and an address that has not proved it is the
        // Domovoi we paired with, each say so in their own message (found
        // 2026-10-29 while porting this layer to iOS).
        // A read dropped because who the phone is changed while it loaded
        // (net/PersonScope.kt): not a failure, the screen reads again.
        e is IdentityChangedException -> IDENTITY_CHANGED_TEXT
        e is TokenThrottledException -> "$action failed: ${detail ?: "waiting before the next try"}"
        e is ServerIdentityException -> "$action failed: ${detail ?: "the server has not proved who it is"}"
        e is IOException -> "$action failed (offline?)"
        else -> "$action failed: ${detail ?: e.javaClass.simpleName}"
    }
}

/**
 * Thin JSON client over OkHttp — the Android analog of web/static/data.js
 * (apiGet/apiPost/apiPatch/apiDelete/apiUpload). Same error contract:
 * non-2xx throws with "{status} {reason}: {body}".
 */
class ApiClient(
    private val baseUrlProvider: () -> String,
    private val deviceTokenProvider: () -> String? = { null },
    /** What the active server must prove before the token goes to it
     *  (A6-03); null = nothing beyond being the active server. */
    private val gate: TokenGate? = null,
    /** The token by server address (Prefs.tokenForServer), so the one
     *  that goes out is the one issued by the server a request is scoped
     *  to; absent, [deviceTokenProvider] answers for every base (the
     *  tests' shape). */
    private val tokenForServer: ((String) -> String?)? = null,
    /** What the server's answers said about the token: refused, or "wait"
     *  ([TokenHealth]); null = nothing is learnt (the tests' default). */
    val health: TokenHealth? = null,
    /** The device key by server address (Prefs.deviceKeyFor; net/DeviceKey.kt):
     *  the interceptor puts the one the active server issued on its key
     *  routes. Absent: no key goes anywhere (the tests' default). */
    private val deviceKeyForServer: (String) -> String? = { null },
    /** Who the requests are made as, as a generation (Prefs.personScope,
     *  net/PersonScope.kt): a GET whose answer lands after it moved is
     *  dropped ([IdentityChangedException]). Absent: it never moves (the
     *  tests' default). */
    private val identityGeneration: () -> Long = { 0L },
) {
    /** Production wiring: the base URL, the household device token and the
     *  device key all follow the saved preferences for the active server. */
    constructor(prefs: Prefs, gate: TokenGate? = null, health: TokenHealth? = null) :
        this(
            { prefs.serverUrl.value }, { prefs.deviceToken.value }, gate, { prefs.tokenForServer(it) }, health,
            { prefs.deviceKeyFor(it) },
            { prefs.personScope.generation.value },
        )

    private val tokenFor: (String) -> String? = tokenForServer ?: { deviceTokenProvider() }

    /** The ONE http client the app uses — JSON calls, media3 playback,
     *  Coil images and both WebSockets (discovery takes a copy WITHOUT the
     *  token interceptor, [Discovery.client]). Every one of them gets all
     *  three interceptors, on EVERY hop: [RedirectPolicy] follows redirects
     *  itself (OkHttp's follower is off, since it would carry the token to
     *  whatever a 3xx named and skip the cleartext rule for that hop),
     *  [CleartextPolicy] runs next, so a plain-http connection the policy
     *  refuses never has the household token attached to it, and
     *  DeviceAuthInterceptor puts that token on everything that is
     *  addressed to the active server — and strips it from anything that
     *  is not ([TokenScope]). */
    val http: OkHttpClient = OkHttpClient.Builder()
        .followRedirects(false)
        .followSslRedirects(false)
        .addInterceptor(RedirectPolicy.interceptor)
        .addInterceptor(CleartextPolicy.interceptor)
        .addInterceptor(DeviceAuthInterceptor(tokenFor, baseUrlProvider, gate, health, deviceKeyForServer))
        .connectTimeout(6, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .writeTimeout(120, TimeUnit.SECONDS)
        // Walking out of Wi-Fi range often leaves the state socket half-open
        // rather than closed: no FIN arrives, so without a ping it would read
        // "live" indefinitely and the shell would never fall back to local
        // media. A missed pong fails the socket and StateBus reconnects.
        .pingInterval(15, TimeUnit.SECONDS)
        .build()

    /** Flipped when the server refuses this phone for want of the device
     *  token; the shell shows the pairing screen while it is true, and
     *  pairing (or switching server) clears it. */
    private val _pairingRequired = MutableStateFlow(false)
    val pairingRequired: StateFlow<Boolean> = _pairingRequired

    fun clearPairingRequired() { _pairingRequired.value = false }

    /** Called from the response path and from the WebSocket listeners,
     *  which see the refusal as a failed upgrade rather than a body. Only a
     *  server that has proved itself (or has nothing to prove) may raise
     *  the pairing screen: a rogue's 401 must not invite a paste (A6-03). */
    fun notePossiblePairingRefusal(status: Int, body: String?) {
        if (isPairingRefusalFromOurServer(status, body)) _pairingRequired.value = true
    }

    private fun isPairingRefusalFromOurServer(status: Int, body: String?): Boolean =
        isDeviceTokenRefusal(status, body) &&
            (gate?.admitsPairingPrompt(TokenScope.baseOf(baseUrl)) ?: true)

    val baseUrl: String get() = baseUrl()

    private fun baseUrl(): String = baseUrlProvider()

    /** Whether this phone holds a household token for [url]. */
    fun hasTokenFor(url: String): Boolean = !tokenFor(url).isNullOrBlank()

    /** The token for the active server (by its address). */
    val deviceToken: String? get() = tokenFor(baseUrl)

    /**
     * The token a request to [url] made OUTSIDE this client (the system
     * DownloadManager, for the one save-to-device route on the device
     * tier) may carry: the same rule the interceptor applies — the active
     * server itself, and only once it has proved itself on this network —
     * taking the proof now when there is no fresh one, which is why this
     * suspends (the probe runs on IO). Null when [url] is not the active
     * server or the phone is not paired; throws the gate's IOException
     * when the server did not prove itself, so the caller can say so
     * rather than queue a request that would carry the token and fail.
     */
    suspend fun tokenForDownload(url: HttpUrl): String? = withContext(Dispatchers.IO) {
        if (HouseholdLock.roomModeActive) return@withContext null
        val raw = baseUrl
        val base = TokenScope.baseOf(raw) ?: return@withContext null
        if (!TokenScope.sameServer(base, url)) return@withContext null
        val token = headerSafeToken(tokenFor(raw)) ?: return@withContext null
        // The interceptor's rules, here too: a refused token is not handed
        // out, and while the server asks the phone to wait, nothing is.
        health?.let { h ->
            if (h.isRejected(raw)) return@withContext null
            h.waitMs(raw).takeIf { it > 0 }?.let { throw TokenThrottledException(it) }
        }
        gate?.requireAdmitted(base)
        token
    }

    /**
     * Whether the active server accepts [candidate] as the household token,
     * asked ONCE before it is saved (the pairing screen, Settings →
     * Connection, the refused-token card): one device-tier read carrying the
     * candidate and nothing else. A wrong paste costs one wrong token on the
     * server's count, as it must; nothing here retries. The candidate goes
     * only to the active server, after the identity gate admits it, and not
     * at all while the server makes this address wait.
     */
    suspend fun checkDeviceToken(candidate: String): TokenCheck = withContext(Dispatchers.IO) {
        if (HouseholdLock.roomModeActive) return@withContext TokenCheck.Unavailable
        val raw = baseUrl
        val base = TokenScope.baseOf(raw) ?: return@withContext TokenCheck.Unavailable
        val token = headerSafeToken(candidate) ?: return@withContext TokenCheck.Refused
        health?.waitMs(raw)?.takeIf { it > 0 }?.let { return@withContext TokenCheck.Throttled(it) }
        try {
            gate?.requireAdmitted(base)
        } catch (e: IOException) {
            return@withContext TokenCheck.Unavailable
        }
        val probe = http.newBuilder()
            .apply { interceptors().removeAll { it is DeviceAuthInterceptor } }
            .callTimeout(8, TimeUnit.SECONDS)
            .build()
        val url = base.newBuilder().encodedPath(TOKEN_CHECK_PATH).build()
        val req = Request.Builder().url(url)
            .header(DEVICE_TOKEN_HEADER, token)
            .header("X-Requested-With", "DomovoiApp")
            .build()
        try {
            probe.newCall(req).execute().use { resp ->
                val body = runCatching { resp.peekBody(4096).string() }.getOrDefault("")
                when {
                    resp.isSuccessful || resp.code == 404 -> TokenCheck.Accepted
                    isServerDeviceRefusal(resp.code, body) -> TokenCheck.Refused
                    resp.code == 429 && TokenHealth.isDeviceTokenThrottle(body) -> {
                        val wait = TokenHealth.retryAfterMs(resp.header("Retry-After"))
                        health?.noteWait(raw, wait)
                        TokenCheck.Throttled(wait)
                    }
                    else -> TokenCheck.Unavailable
                }
            }
        } catch (e: IOException) {
            TokenCheck.Unavailable
        }
    }

    fun absolute(path: String): String = absolute(path, baseUrl)

    /** [path] against [base], a server address the caller already read. */
    private fun absolute(path: String, base: String): String {
        if (path.startsWith("http://") || path.startsWith("https://")) return path
        return base + path
    }

    /** Short-fused copy of [http] for [answers]: same interceptors, but a
     *  probe that hangs is itself the answer. */
    private val probeHttp: OkHttpClient by lazy {
        http.newBuilder().callTimeout(5, TimeUnit.SECONDS).build()
    }

    /**
     * Whether the server answers at all. Any HTTP status counts — a phone
     * that is not paired yet has its live socket refused (403), and that
     * server is plainly there — so only a transport failure means "out of
     * reach". A cleartext refusal is a setting to fix, not an outage, so it
     * counts as an answer too and the workspace stays up to say so. So does
     * a server that asked this phone to wait ([TokenThrottledException]):
     * it answered, and the shell shows the wait.
     */
    suspend fun answers(): Boolean = withContext(Dispatchers.IO) {
        val base = baseUrl
        if (base.isBlank()) return@withContext false
        try {
            probeHttp.newCall(Request.Builder().url("$base/api/health").build()).execute().use { true }
        } catch (e: UnknownServiceException) {
            true
        } catch (e: TokenThrottledException) {
            true
        } catch (e: IOException) {
            false
        }
    }

    /** A WebSocket upgrade carrying this phone's household token. Used by
     *  StateBus (/ws/state) and DropinCallClient (/v1/dropin/{room}). The
     *  tag tells DeviceAuthInterceptor this upgrade is the app's own, so the
     *  drop-in socket to the core's port on the server's host keeps its
     *  token; the interceptor still strips it from any other host. */
    fun wsRequest(url: String): Request =
        Request.Builder().url(url)
            .tag(TokenScope.WsUpgrade::class.java, TokenScope.WsUpgrade.MARK)
            .withDeviceToken(tokenFor(baseUrl))
            .build()

    /**
     * [wsRequest] with an admin's session headers (AdminSession.call) for a
     * socket that reads who is calling (the kids' room listen-in, 1.6.0). A
     * Bearer goes only to the active server's own host (any port: the
     * core's socket), as an admin call goes only to its own paths (L57);
     * to anywhere else nothing is sent ([IOException]).
     */
    fun wsRequest(url: String, adminHeaders: Map<String, String>): Request {
        if (adminHeaders.isEmpty()) return wsRequest(url)
        val target = url.replaceFirst("ws://", "http://").replaceFirst("wss://", "https://").toHttpUrlOrNull()
        if (target == null || !TokenScope.sameHost(TokenScope.baseOf(baseUrl), target)) {
            throw IOException("an admin call goes only to this server's own host")
        }
        return wsRequest(url).newBuilder().apply { adminHeaders.forEach { (k, v) -> header(k, v) } }.build()
    }

    private suspend fun Call.await(): Response = suspendCancellableCoroutine { cont ->
        enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                if (!cont.isCancelled) cont.resumeWithException(e)
            }
            override fun onResponse(call: Call, response: Response) = cont.resume(response)
        })
        cont.invokeOnCancellation { runCatching { cancel() } }
    }

    /** [trackPairing] false: the answer neither raises nor clears
     *  [pairingRequired] ([getUntracked]). [headers]: extra headers for this
     *  call alone (the claim key, X-Device-Id). [onlyTo]: the server this
     *  call was meant for; when the active server is another one by now,
     *  the call is not sent ([ServerChangedException]), so what a caller read
     *  for server A (a claim key, an outbox row) never goes to server B. */
    suspend fun raw(
        method: String,
        path: String,
        body: RequestBody? = null,
        trackPairing: Boolean = true,
        headers: Map<String, String> = emptyMap(),
        onlyTo: String? = null,
        /** False for a GET whose answer must reach its caller whatever
         *  happened meanwhile: a claim request's collecting read carries a
         *  claim key ONCE (net/ClaimApproval.kt), and the change it makes
         *  is itself the identity change. */
        dropIfIdentityChanged: Boolean = true,
        /** The whole call's limit (OkHttp's callTimeout), for a call that
         *  must not hang without end; null: the client's own timeouts. */
        callTimeoutMs: Long? = null,
        /** A longer read timeout for the one call that waits minutes for an
         *  answer (null: the client's own). */
        readTimeoutMs: Long? = null,
    ): String =
        withContext(Dispatchers.IO) {
            // The server read ONCE: the onlyTo check and the URL are built from
            // the same value, so a switch between them can't send the call
            // (and its headers) to a server it was not meant for (R7-APP-10).
            val base = baseUrl
            if (base.isBlank()) throw IOException("no server configured")
            // Who this read is made as: an answer that lands after a claim,
            // "not me", a switch or an unpair is the old identity's, and is
            // never handed to the new one (net/PersonScope.kt). Writes keep
            // their answer: the caller has to know a change landed.
            val asIdentity = identityGeneration()
            // The token "forget the token" just dropped, for its goodbye
            // calls only (net/DeviceAuth.kt PartingToken).
            val parting = currentCoroutineContext()[PartingToken]
            // The inactive key of a `device_key` claim request, for that
            // request's own calls only (net/ClaimApproval.kt).
            val pendingKey = currentCoroutineContext()[PendingDeviceKey]
            if (onlyTo != null && onlyTo.trim().trimEnd('/') != base.trim().trimEnd('/')) {
                throw ServerChangedException()
            }
            // A credential a caller set goes only to the server's own paths:
            // an absolute URL with an admin Bearer is refused, as on the
            // iPhone (security review 2026-11-22, L57).
            if (headers.keys.any { it.equals("Authorization", ignoreCase = true) } && !path.startsWith("/")) {
                throw IOException("an admin call goes only to this server's own paths")
            }
            val req = Request.Builder()
                .url(absolute(path, base))
                // Makes every call a preflighted one: a multipart or body-less
                // POST would otherwise be a CORS simple request the server
                // can't refuse before the side effect lands (WEB-6). The
                // dashboard sends the same header.
                .header("X-Requested-With", "DomovoiApp")
                .apply { headers.forEach { (k, v) -> header(k, v) } }
                .apply { if (parting != null) tag(PartingToken::class.java, parting) }
                .apply { if (pendingKey != null) tag(PendingDeviceKey::class.java, pendingKey) }
                .method(method, body)
                .build()
            val client = if (callTimeoutMs == null && readTimeoutMs == null) http else http.newBuilder().apply {
                callTimeoutMs?.let { callTimeout(it, TimeUnit.MILLISECONDS) }
                readTimeoutMs?.let { readTimeout(it, TimeUnit.MILLISECONDS) }
            }.build()
            client.newCall(req).await().use { resp ->
                val text = resp.body?.string().orEmpty()
                if (!resp.isSuccessful) {
                    val pairing = isPairingRefusalFromOurServer(resp.code, text)
                    if (pairing && trackPairing) _pairingRequired.value = true
                    throw ApiException(
                        resp.code, apiErrorMessage(resp.code, resp.message, text), pairing,
                        body = text.take(4096), refusal = resp.header(REFUSAL_HEADER),
                        retryAfterSec = resp.header("Retry-After")?.trim()?.toLongOrNull()?.takeIf { it >= 0 },
                    )
                }
                if (trackPairing && _pairingRequired.value) _pairingRequired.value = false
                if (method == "GET" && dropIfIdentityChanged && identityGeneration() != asIdentity) {
                    throw IdentityChangedException()
                }
                text
            }
        }

    /**
     * A small picture's bytes, sent only to [onlyTo]; null for a `204` (the
     * server hasn't made it yet). The client keeps no HTTP cache, so nothing
     * of it is written to disk. Over [maxBytes] is refused unread.
     */
    suspend fun picture(path: String, onlyTo: String, maxBytes: Long = PICTURE_MAX_BYTES): ByteArray? =
        withContext(Dispatchers.IO) {
            val base = baseUrl
            if (base.isBlank()) throw IOException("no server configured")
            if (onlyTo.trim().trimEnd('/') != base.trim().trimEnd('/')) throw ServerChangedException()
            val req = Request.Builder().url(absolute(path, base)).header("X-Requested-With", "DomovoiApp").build()
            http.newCall(req).await().use { resp ->
                if (resp.code == 204) return@use null
                if (!resp.isSuccessful) throw ApiException(resp.code, "${resp.code} ${resp.message}")
                val source = resp.body?.source() ?: return@use null
                if (source.request(maxBytes + 1)) throw IOException("the picture is too big")
                source.readByteArray()
            }
        }

    private fun jsonBody(body: JsonElement?): RequestBody =
        (body ?: JsonObject(emptyMap())).toString().toRequestBody("application/json".toMediaType())

    suspend fun get(path: String): JsonElement = parse(raw("GET", path))

    /** A GET sent only to [onlyTo] ([raw]): what a cast or listening along
     *  reads belongs to the server it began on. (An overload, not a default:
     *  the plain read stays the one `get` the read-only screens' checks see.) */
    suspend fun get(path: String, onlyTo: String?): JsonElement = parse(raw("GET", path, onlyTo = onlyTo))

    /**
     * A GET whose answer says nothing about pairing: a background read that
     * falls back to an OPEN endpoint (the container guard's summary) would
     * otherwise clear the pairing screen with its 200 the moment its
     * household read had raised it with a 401, and the shell would flicker
     * between the two. Errors still throw as from [get].
     */
    suspend fun getUntracked(path: String): JsonElement = parse(raw("GET", path, trackPairing = false))

    /** [getUntracked], sent only to [onlyTo] ([raw]): the answer is that
     *  server's, whatever the app moved to meanwhile. */
    suspend fun getUntracked(path: String, onlyTo: String?): JsonElement =
        parse(raw("GET", path, trackPairing = false, onlyTo = onlyTo))
    suspend fun post(
        path: String,
        body: JsonElement? = null,
        headers: Map<String, String> = emptyMap(),
        onlyTo: String? = null,
        callTimeoutMs: Long? = null,
        readTimeoutMs: Long? = null,
    ): JsonElement =
        parse(raw("POST", path, jsonBody(body), headers = headers, onlyTo = onlyTo, callTimeoutMs = callTimeoutMs, readTimeoutMs = readTimeoutMs))
    suspend fun patch(
        path: String,
        body: JsonElement? = null,
        headers: Map<String, String> = emptyMap(),
        onlyTo: String? = null,
    ): JsonElement =
        parse(raw("PATCH", path, jsonBody(body), headers = headers, onlyTo = onlyTo))
    suspend fun put(
        path: String,
        body: JsonElement? = null,
        headers: Map<String, String> = emptyMap(),
        onlyTo: String? = null,
    ): JsonElement =
        parse(raw("PUT", path, jsonBody(body), headers = headers, onlyTo = onlyTo))
    suspend fun delete(
        path: String,
        body: JsonElement? = null,
        headers: Map<String, String> = emptyMap(),
        onlyTo: String? = null,
    ): JsonElement =
        parse(raw("DELETE", path, body?.let { jsonBody(it) }, headers = headers, onlyTo = onlyTo))

    suspend fun upload(path: String, form: MultipartBody): JsonElement =
        parse(raw("POST", path, form))

    private fun parse(text: String): JsonElement =
        if (text.isBlank()) JsonNull else DomovoiJson.parseToJsonElement(text)
}

/** A call made for one server ([ApiClient.raw] `onlyTo`) while the app had
 *  moved to another: nothing was sent. An IOException, so it is kept and
 *  tried again like any call that didn't get through. */
class ServerChangedException : IOException("the server changed; not sent")

/** What the server said to a household token checked before saving
 *  ([ApiClient.checkDeviceToken]). */
sealed class TokenCheck {
    data object Accepted : TokenCheck()
    data object Refused : TokenCheck()
    data class Throttled(val waitMs: Long) : TokenCheck()
    /** 503, no answer, or a server that did not prove itself: not a verdict. */
    data object Unavailable : TokenCheck()
}

/** The most [ApiClient.picture] reads. */
internal const val PICTURE_MAX_BYTES = 512L * 1024

/** A device-tier read (the satellites list) any household token may make. */
internal const val TOKEN_CHECK_PATH = "/api/satellites"

/** Decode a JsonElement into a @Serializable model. */
inline fun <reified T> JsonElement.decode(): T = DomovoiJson.decodeFromJsonElement(kotlinx.serialization.serializer(), this)
