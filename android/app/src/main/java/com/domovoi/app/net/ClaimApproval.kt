package com.domovoi.app.net

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put

/*
 * Claim approval (1.5.0; the server's web/backend/api/claim_requests.py and
 * the dashboard's web/static/claim_approval.jsx, whose words these are with
 * "phone" for "browser").
 *
 * When a person is already some other phone's or browser's, "this is me"
 * here is refused (403 `claimed_elsewhere`). Instead of an admin, this phone
 * may ASK that person's devices: one of them says yes or no, and on a yes
 * this phone collects its claim key once. The same requests confirm a device
 * key the house won't hand out on the household token alone
 * (`device_key_pending` in the registration answer: kind `device_key`), and
 * "Someone new? Welcome!" (kind `new_person`).
 *
 * Pure Kotlin: the rules are unit-tested (ClaimApprovalTest); the screens
 * are ui/screens/people/ClaimApprovalUi.kt and home/WhoIsUsingCard.kt.
 */

// ─── Refusals ({detail, code}) ───────────────────────────────────────────

/** The `code`s the house branches its refusals on (claim_requests.py). */
object ClaimCodes {
    const val CLAIMED_ELSEWHERE = "claimed_elsewhere"
    const val NEEDS_ADMIN = "claim_needs_admin"
    const val NEEDS_APPROVAL = "claim_needs_approval"
    const val BLOCKED = "claim_blocked"
    const val KEY_REQUIRED = "claim_key_required"
    const val NOT_APPROVER = "claim_not_approver"
    const val CODE_MISMATCH = "claim_code_mismatch"
    const val TOO_MANY = "too_many_requests"
    const val CLOSED = "claim_request_closed"
    const val PENDING = "claim_request_pending"
    const val NOT_NEEDED = "claim_not_needed"
    const val PERSON_EXISTS = "person_exists"
    const val SHARED_SCREEN = "shared_screen"

    /** A keyed device named itself without the device key its row holds
     *  (1.5.1, devices.py `_own_key_missing`): `{detail, code, update_app}`,
     *  `update_app` true for a phone (an app too old to send it), false for
     *  a browser (its key cookie gone). */
    const val DEVICE_KEY_MISSING = "device_key_missing"

    /** Proposed for the house (core-0205), not sent by any server yet: a
     *  refusal because the app is too old to prove it holds its device key.
     *  The app then says "Update the Domovoi app to do this". */
    const val APP_UPDATE_REQUIRED = "app_update_required"
}

/** The refusal's detail phrase older servers (and older apps) know it by:
 *  matched when a body carries no `code`. */
const val CLAIMED_ELSEWHERE_WORDS = "already claimed by another phone or browser"

/** A refusal body as JSON, or null. */
internal fun refusalBody(body: String?): JsonObject? =
    runCatching { DomovoiJson.parseToJsonElement(body.orEmpty()) as? JsonObject }.getOrNull()

/** The refusal's `code`, or null. */
fun refusalCode(body: String?): String? = refusalBody(body)?.str("code")

/** The refusal's `detail` sentence, or null. */
fun refusalDetail(body: String?): String? = refusalBody(body)?.str("detail")?.takeIf { it.isNotBlank() }

/**
 * "This is me" was refused because another device holds the person: the
 * house's own sentence ([detail], shown as is) and whether that person's
 * devices can say yes ([available]; false when this phone can't prove
 * itself, is blocked for an hour, or none of theirs can approve).
 */
data class ElsewhereOffer(
    val personId: Long,
    val personName: String,
    val detail: String,
    val available: Boolean,
)

/**
 * The [ElsewhereOffer] in a refusal of "this is me" for [personId], or
 * null when it is another refusal. Matched on `code`; a body without one
 * (an older server) is recognised by [CLAIMED_ELSEWHERE_WORDS], and then
 * nobody can be asked (only the admin route).
 */
fun claimedElsewhere(status: Int, body: String?, personId: Long, personName: String): ElsewhereOffer? {
    if (status != 403) return null
    val obj = refusalBody(body)
    val code = obj?.str("code")
    val detail = obj?.str("detail").orEmpty()
    return when {
        code == ClaimCodes.CLAIMED_ELSEWHERE -> ElsewhereOffer(
            personId, personName, detail,
            available = ((obj["approval"] as? JsonObject)?.get("available") as? JsonPrimitive)?.booleanOrNull == true,
        )
        code == null && detail.contains(CLAIMED_ELSEWHERE_WORDS) -> ElsewhereOffer(personId, personName, detail, false)
        // A plain-text body from an old server.
        code == null && obj == null && body.orEmpty().contains(CLAIMED_ELSEWHERE_WORDS) ->
            ElsewhereOffer(personId, personName, body.orEmpty(), false)
        else -> null
    }
}

/** The offer's words above its buttons: the house's sentence, as it is. */
fun offerText(offer: ElsewhereOffer): String = offer.detail.ifBlank {
    if (offer.available) {
        "${offer.personName} is already someone’s phone or browser here. One of ${offer.personName}’s devices can " +
            "say yes to this one, or an admin can."
    } else {
        "${offer.personName} is already someone’s phone or browser here. An admin can add this one too."
    }
}

/** The ask button's words ("Ask Sam's devices"). */
fun askDevicesLabel(name: String): String = "Ask ${name.ifBlank { "their" }}’s devices"

// ─── Requests, as the asker reads them ───────────────────────────────────

/** What a request asks for (the wire's `kind`). */
enum class AskKind(val wire: String) {
    Claim("claim"),
    DeviceKey("device_key"),
    NewPerson("new_person"),
    ;

    companion object {
        fun of(wire: String?): AskKind? = entries.firstOrNull { it.wire == wire }
    }
}

/** Where a request stands for the asker. A collected request reads as
 *  [Approved] (`collected: true`). */
enum class AskStatus {
    /** [Closed]: the house closed it ([AskState.closedReason] says why:
     *  `too_many_wrong_codes`, a replacement whose code was typed wrong
     *  five times; core-0192). */
    Pending, Approved, Denied, Expired, Cancelled, Closed;

    companion object {
        fun of(wire: String?): AskStatus = when (wire) {
            "pending" -> Pending
            "approved", "collected" -> Approved
            "denied" -> Denied
            "cancelled" -> Cancelled
            "closed" -> Closed
            else -> Expired
        }
    }
}

/** The house's `closed_reason` for a replacement closed after five wrong codes. */
const val CLOSED_TOO_MANY_WRONG_CODES = "too_many_wrong_codes"

/** What a closed ask says (core-0192). */
fun askClosedText(reason: String?): String =
    if (reason == CLOSED_TOO_MANY_WRONG_CODES) "Closed: the code was typed wrong five times. Ask again, or ask an admin."
    else ASK_EXPIRED

/** This phone's own request ([ClaimAsker]): no key in it, ever. */
data class AskState(
    val server: String,
    val kind: AskKind,
    val requestId: String,
    val personId: Long?,
    val personName: String,
    /** "Someone new": the name typed (the server's `proposed_name`). */
    val name: String? = null,
    val status: AskStatus = AskStatus.Pending,
    /** The four digits the approver's card shows too ("4821"). */
    val matchCode: String? = null,
    /** The person here answered "Delete" to the on-phone chats question
     *  before this ask (a change away from a person): applied on collection. */
    val deleteChats: Boolean = false,
    /** Why the house closed it ([AskStatus.Closed]), as sent. */
    val closedReason: String? = null,
    /** When it was made (the house's `created_at`, epoch ms; else when this
     *  phone took it up): the poll slows down from it ([askPollDelayMs]). */
    val startedAtMs: Long? = null,
)

/** A request id as the server makes them (`cr_` and 24 hex digits): never
 *  anything else goes into a path. */
private val REQUEST_ID = Regex("^cr_[0-9a-f]{24}$")

fun isRequestId(id: String?): Boolean = id != null && REQUEST_ID.matches(id)

/** The words for this phone's request ([noun]: "phone"). */
fun askLine(s: AskState, noun: String = "phone"): String {
    val who = s.personName.ifBlank { "that person" }
    return when (s.status) {
        AskStatus.Pending -> when (s.kind) {
            AskKind.NewPerson -> "Welcome, ${s.name.orEmpty()}! Waiting for an admin to say yes."
            AskKind.DeviceKey -> if (s.personId != null && s.personName.isNotBlank()) {
                "Waiting for one of $who’s devices or an admin to say yes…"
            } else {
                "Waiting for an admin to say yes…"
            }
            AskKind.Claim -> "Waiting for one of $who’s devices to say yes…"
        }
        AskStatus.Approved -> when (s.kind) {
            AskKind.DeviceKey -> "Confirmed: this $noun’s private chats are back."
            AskKind.NewPerson -> "This $noun is ${s.name.orEmpty()}’s now."
            AskKind.Claim -> "This $noun is $who’s now."
        }
        AskStatus.Denied ->
            if (s.kind == AskKind.NewPerson || s.personId == null || s.personName.isBlank()) "An admin said no."
            else "$who’s device said no."
        AskStatus.Cancelled -> "Cancelled."
        AskStatus.Expired -> ASK_EXPIRED
        AskStatus.Closed -> askClosedText(s.closedReason)
    }
}

const val ASK_EXPIRED = "No answer. Try again, or ask an admin."

/** The match code beside the waiting line ("code 4821"), or null. */
fun askCodeLine(s: AskState): String? =
    s.matchCode?.takeIf { s.status == AskStatus.Pending && it.isNotBlank() }?.let { "code $it" }

/** How an ask went. */
sealed interface AskOutcome {
    /** Asked (or the same ask already waiting): [state] is this phone's now. */
    data class Started(val state: AskState) : AskOutcome

    /** "Someone new" with a name the house already has: [people] (id,
     *  name) to pick instead, under the house's [detail]. */
    data class PersonExists(val detail: String, val people: List<Pair<Long, String>>) : AskOutcome

    /** Refused: the house's [detail] (shown as is) and its [code]. */
    data class Refused(val status: Int, val code: String?, val detail: String) : AskOutcome
}

/** The asker's calls, made for [server] alone. [pendingKey]: the device key
 *  a `device_key` ask was handed, presented on that request's own calls
 *  only (the only thing it proves until the yes). Throw [ApiException]. */
interface ClaimAskApi {
    suspend fun ask(server: String, body: JsonObject, pendingKey: String?): JsonObject
    suspend fun read(server: String, requestId: String, pendingKey: String?): JsonObject
    suspend fun cancel(server: String, requestId: String, pendingKey: String?)

    /** `GET /api/devices/{id}/claim-requests` (1.5.1): this phone's own open
     *  claim and "someone new" asks, newest first, proven by its device
     *  key (anyone else reads `[]`). An older house has none. */
    suspend fun listOwn(server: String): List<JsonObject> = emptyList()
}

/** What the asker does with the answers. */
interface ClaimAskHooks {
    /** The first read after a yes to a claim or "someone new" ([answer]
     *  carries `claim_key` and `device`, ONCE): store them as after "this is
     *  me". Called at most once per request. */
    suspend fun collected(state: AskState, answer: JsonObject)

    /** The key a `device_key` ask was handed: kept, inactive, with its
     *  request. True once it is on disk. */
    suspend fun holdPendingKey(server: String, key: String, requestId: String): Boolean

    /** The inactive key held for [server] and its request id, or null. */
    fun pendingKey(server: String): Pair<String, String>?

    /** A yes to the `device_key` ask: the held key becomes the device key. */
    suspend fun promotePendingKey(server: String)

    /** The `device_key` ask ended without a yes: the held key goes. */
    fun dropPendingKey(server: String)
}

/**
 * This phone's own request: ask, read it while it waits (every 3 s, slower
 * after the first minutes: [askPollDelayMs], run by [launch]; only while
 * the app is on screen, [onScreen]: off it, the background tick reads it),
 * cancel, and react to the outcome. One at a time; it outlives the screens
 * (AppContainer holds it). After a start or a registration, [resumeOwn]
 * takes up an ask the house still holds for this phone.
 */
class ClaimAsker(
    private val api: ClaimAskApi,
    private val hooks: ClaimAskHooks,
    /** Starts the poll loop (the app's scope); the tests drive [poll]. */
    private val launch: (suspend () -> Unit) -> Unit = {},
    private val wait: suspend (Long) -> Unit = { kotlinx.coroutines.delay(it) },
    private val now: () -> Long = System::currentTimeMillis,
    /** The app is on screen: the loop reads only then. */
    private val onScreen: () -> Boolean = { true },
) {
    private val _state = MutableStateFlow<AskState?>(null)
    val state: StateFlow<AskState?> = _state

    /** Requests whose claim key was collected here: never twice. */
    private val collectedIds = java.util.Collections.synchronizedSet(HashSet<String>())

    /** Bumped on every new ask and on cancel/clear: a loop for an older one stops. */
    @Volatile
    private var loop = 0

    /** "Be [personName]'s too" ([personId]). */
    suspend fun askClaim(server: String, personId: Long, personName: String, deleteChats: Boolean = false): AskOutcome =
        ask(server, AskKind.Claim, buildJsonObject { put("person_id", personId) }, personName, null, deleteChats)

    /** "Someone new? Welcome!" with the [name] typed. */
    suspend fun askNewPerson(server: String, name: String): AskOutcome =
        ask(server, AskKind.NewPerson, buildJsonObject { put("kind", "new_person"); put("name", name.trim()) }, "", name.trim(), false)

    /** Confirm this phone's device key ([personName]: whose the row is, if
     *  anyone's). Presents a key already held for an earlier ask, so the
     *  same waiting request comes back (200) rather than a new one. */
    suspend fun askDeviceKey(server: String, personName: String): AskOutcome =
        ask(server, AskKind.DeviceKey, buildJsonObject { put("kind", "device_key") }, personName, null, false)

    private suspend fun ask(
        server: String,
        kind: AskKind,
        body: JsonObject,
        personName: String,
        name: String?,
        deleteChats: Boolean,
    ): AskOutcome {
        val pending = if (kind == AskKind.DeviceKey) hooks.pendingKey(server)?.first else null
        val answer = try {
            api.ask(server, body, pending)
        } catch (e: ApiException) {
            return refusedAsk(e)
        }
        val id = answer.str("id")
        if (!isRequestId(id)) return AskOutcome.Refused(0, null, "unexpected answer from the house")
        if (kind == AskKind.DeviceKey) {
            // Handed once, in the 201 only: kept before anything else.
            val key = headerSafeDeviceKey(answer.str("device_key"))
            if (key != null && !hooks.holdPendingKey(server, key, id!!)) {
                runCatching { api.cancel(server, id, key) }
                return AskOutcome.Refused(0, null, "couldn’t keep this phone’s new key: try again")
            }
        }
        val s = AskState(
            server = server,
            kind = kind,
            requestId = id!!,
            personId = answer.long("person_id"),
            personName = personName,
            name = answer.str("proposed_name") ?: name,
            status = AskStatus.Pending,
            matchCode = answer.str("match_code"),
            deleteChats = deleteChats,
            startedAtMs = answer.str("created_at")?.let(::parseIsoMs) ?: now(),
        )
        val gen = ++loop
        _state.value = s
        // Self-add ("someone new" with "New people can add themselves" on)
        // answers collected at once: applied like a read.
        apply(s, answer)
        if (_state.value?.status == AskStatus.Pending) startLoop(gen)
        return AskOutcome.Started(_state.value ?: s)
    }

    private fun refusedAsk(e: ApiException): AskOutcome {
        val obj = refusalBody(e.body)
        val code = obj?.str("code")
        val detail = obj?.str("detail")?.takeIf { it.isNotBlank() } ?: failureText("ask", e)
        if (e.status == 409 && code == ClaimCodes.PERSON_EXISTS) {
            val people = (obj?.get("people") as? JsonArray).orEmpty().mapNotNull { p ->
                val o = p as? JsonObject ?: return@mapNotNull null
                val pid = o.long("id") ?: return@mapNotNull null
                pid to o.str("name").orEmpty()
            }
            return AskOutcome.PersonExists(detail, people)
        }
        return AskOutcome.Refused(e.status, code, detail)
    }

    private fun startLoop(gen: Int) {
        val since = _state.value?.startedAtMs ?: now()
        launch {
            while (gen == loop && _state.value?.status == AskStatus.Pending) {
                wait(nextPollMs(since))
                if (gen != loop) break
                // Off screen: the background tick reads it instead.
                if (onScreen()) poll()
            }
        }
    }

    /** The wait before the loop's next read of an ask made at [sinceMs]. */
    fun nextPollMs(sinceMs: Long): Long = askPollDelayMs((now() - sinceMs).coerceAtLeast(0))

    /** Read the ask now if one waits (coming back to the app, the
     *  background tick). */
    suspend fun pollIfWaiting(): AskState? =
        _state.value?.takeIf { it.status == AskStatus.Pending }?.let { poll() }

    /** Read the request once (the loop, a `claim_request_answered` event,
     *  coming back to the app) and act on what it says. */
    suspend fun poll(): AskState? {
        val s = _state.value ?: return null
        if (s.status != AskStatus.Pending) return s
        val pending = if (s.kind == AskKind.DeviceKey) hooks.pendingKey(s.server)?.takeIf { it.second == s.requestId }?.first else null
        val answer = try {
            api.read(s.server, s.requestId, pending)
        } catch (e: CancellationException) {
            throw e
        } catch (e: ApiException) {
            // Not this phone's any more, or gone: it ran out.
            if (e.status == 404) finish(s, AskStatus.Expired)
            return _state.value
        } catch (_: Exception) {
            // Offline for a moment: the next read tries again.
            return _state.value
        }
        apply(s, answer)
        return _state.value
    }

    private suspend fun apply(s: AskState, answer: JsonObject) {
        if (answer.str("id") != s.requestId) return
        val status = AskStatus.of(answer.str("status"))
        val code = answer.str("match_code") ?: s.matchCode
        when (status) {
            AskStatus.Pending -> if (_state.value?.requestId == s.requestId) _state.value = s.copy(matchCode = code)
            AskStatus.Approved -> {
                when (s.kind) {
                    AskKind.DeviceKey -> hooks.promotePendingKey(s.server)
                    else -> if (collectedIds.add(s.requestId)) hooks.collected(s, answer)
                }
                finish(s.copy(matchCode = code), AskStatus.Approved)
            }
            AskStatus.Closed -> finish(s.copy(closedReason = answer.str("closed_reason")), status)
            else -> finish(s, status)
        }
    }

    private fun finish(s: AskState, status: AskStatus) {
        if (s.kind == AskKind.DeviceKey && status != AskStatus.Approved) hooks.dropPendingKey(s.server)
        if (_state.value?.requestId == s.requestId) _state.value = s.copy(status = status)
    }

    /** Cancel: the approvers' cards go away. The line goes at once. */
    suspend fun cancel() {
        val s = _state.value ?: return
        loop++
        _state.value = null
        if (s.status == AskStatus.Pending) {
            val pending = if (s.kind == AskKind.DeviceKey) hooks.pendingKey(s.server)?.first else null
            try {
                api.cancel(s.server, s.requestId, pending)
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                // Answered or ran out meanwhile: nothing to cancel.
            }
            if (s.kind == AskKind.DeviceKey) hooks.dropPendingKey(s.server)
        }
    }

    /** Whose the phone is changed (a claim, "not me", the house's word): a
     *  finished ask's line ("This phone is Alex's now", "said no") is
     *  over. One still waiting stays. */
    fun ownerChanged() {
        val s = _state.value ?: return
        if (s.status != AskStatus.Pending) clear()
    }

    /** "ok" on an outcome: the line goes. */
    fun clear() {
        loop++
        _state.value = null
    }

    /** A `claim_request_answered` event for [requestId]: true when it is
     *  this phone's request (read it now). */
    fun isMine(requestId: String?): Boolean = requestId != null && _state.value?.requestId == requestId

    /**
     * After a restart: a `device_key` ask this phone still holds a key for
     * at [server] is read again (and waited on, if it still waits).
     */
    suspend fun resumeDeviceKey(server: String, personName: String) {
        if (_state.value != null) return
        val (_, id) = hooks.pendingKey(server) ?: return
        val s = AskState(server, AskKind.DeviceKey, id, null, personName, startedAtMs = now())
        val gen = ++loop
        _state.value = s
        poll()
        if (_state.value?.status == AskStatus.Pending) startLoop(gen)
    }

    /**
     * After the app starts or registers at [server]: the newest claim or
     * "someone new" ask the house still holds for this phone (one can wait
     * days) is taken up again and read at once, which collects a yes that
     * came while the app was off. Nothing when an ask is already here.
     */
    suspend fun resumeOwn(server: String): AskState? {
        if (_state.value != null) return _state.value
        val rows = try {
            api.listOwn(server)
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            return null
        }
        val r = rows.firstOrNull {
            isRequestId(it.str("id")) && AskKind.of(it.str("kind")).let { k -> k == AskKind.Claim || k == AskKind.NewPerson }
        } ?: return null
        if (_state.value != null) return _state.value
        val s = AskState(
            server = server,
            kind = AskKind.of(r.str("kind"))!!,
            requestId = r.str("id")!!,
            personId = r.long("person_id"),
            personName = "",
            name = r.str("proposed_name"),
            status = AskStatus.Pending,
            matchCode = r.str("match_code"),
            startedAtMs = r.str("created_at")?.let(::parseIsoMs) ?: now(),
        )
        val gen = ++loop
        _state.value = s
        poll()
        if (gen == loop && _state.value?.status == AskStatus.Pending) startLoop(gen)
        return _state.value
    }

    companion object {
        /** How often a waiting request is read at first (CLAIM-APPROVAL.md
         *  §4); slower later ([askPollDelayMs]). */
        const val POLL_MS = 3_000L
    }
}

/** Ask refusals in plain words: the house's own [AskOutcome.Refused.detail]. */
fun askRefusalText(o: AskOutcome.Refused): String = o.detail

// ─── The registration's `device_key_pending` ─────────────────────────────

/**
 * A device key that needs a yes (the registration answer's
 * `device_key_pending`): [reason] `"person"` / `"chats"` (a first key for a
 * row that already has a person or chats) or `"lost"` (the row has a key
 * this phone didn't present). Never a reason to start over by itself.
 */
data class KeyPending(
    val reason: String,
    val personId: Long?,
    val personName: String,
    val hasChats: Boolean,
    val via: List<String>,
    val approvalAvailable: Boolean,
    /** The request this phone's held key belongs to, as the house read it. */
    val requestId: String? = null,
) {
    /** The person's devices can say yes (else an admin only). */
    val byApproval: Boolean get() = approvalAvailable && "approval" in via && personName.isNotBlank()
}

/** Read `device_key_pending` from a registration [answer], or null. */
fun keyPending(answer: JsonObject): KeyPending? {
    val o = answer["device_key_pending"] as? JsonObject ?: return null
    val reason = o.str("reason") ?: return null
    val via = (o["via"] as? JsonArray).orEmpty().mapNotNull { (it as? JsonPrimitive)?.contentOrNull }
    val available = ((o["approval"] as? JsonObject)?.get("available") as? JsonPrimitive)?.booleanOrNull == true
    val req = (o["request"] as? JsonObject)?.str("id")?.takeIf(::isRequestId)
    return KeyPending(
        reason = reason,
        personId = o.long("person_id"),
        personName = o.str("person_name").orEmpty(),
        hasChats = (o["has_chats"] as? JsonPrimitive)?.booleanOrNull == true,
        via = via,
        approvalAvailable = available,
        requestId = req,
    )
}

/** The note's first line (the dashboard's, with "phone"). */
fun keyPendingTitle(p: KeyPending): String =
    if (p.reason == "lost") "This phone lost its key, so its private chats are hidden here."
    else "This phone needs a yes before its private chats show here."

/** The note's second line: who can say yes. Without an approver it is the
 *  admin's, as before ([RECONNECT_NEEDED] for a lost key). */
fun keyPendingDetail(p: KeyPending): String = when {
    p.byApproval -> "Ask ${p.personName}’s devices or an admin to confirm this phone."
    p.reason == "lost" -> RECONNECT_NEEDED
    else -> "Ask an admin to confirm this phone."
}

/** The note's ask button. */
fun keyPendingAskLabel(p: KeyPending): String = if (p.byApproval) askDevicesLabel(p.personName) else "Ask an admin"

/**
 * The calls of a `device_key` request that present the key it was handed
 * ([PendingDeviceKey]): the ask itself and its own reads and cancel, under
 * this phone's id. Nothing else ever carries that key.
 */
object PendingKeyRoutes {
    private val PATH = Regex("^/api/devices/[A-Za-z0-9._:%-]+/claim-requests(/cr_[0-9a-f]{24})?$")

    fun carries(path: String): Boolean = PATH.matches(path.substringBefore('?'))
}

/**
 * The inactive device key of a `device_key` ask, for [server]: carried in
 * the coroutine context of that request's own calls; [ApiClient] tags the
 * request and the interceptor sends it in place of the held key, on
 * [PendingKeyRoutes] only, to [server] only while it is the active one.
 */
class PendingDeviceKey(val server: String, val secret: String) :
    kotlin.coroutines.AbstractCoroutineContextElement(PendingDeviceKey) {
    companion object Key : kotlin.coroutines.CoroutineContext.Key<PendingDeviceKey>

    override fun toString(): String = "PendingDeviceKey(…)"
}

// ─── Approvers ───────────────────────────────────────────────────────────

/** A waiting request, as one of the person's devices reads it. */
data class ApprovalRequest(
    val id: String,
    val kind: AskKind,
    val personId: Long?,
    val askerDeviceId: String,
    val askerName: String,
    val askerKind: String,
    val expiresAt: String?,
    /** Null when the approver types it ([replacesKey]). */
    val matchCode: String?,
    /** A yes signs out the device that uses this key now: the code is typed. */
    val replacesKey: Boolean,
    /** Only an admin may say yes: this phone offers "no" alone. */
    val adminOnly: Boolean,
    /** "Someone new": the name they typed. */
    val proposedName: String = "",
    /** Whose it would be (the admin list's `person_name`), when the row says. */
    val personName: String = "",
    /** From the admin list (`GET /api/admin/claim-requests`): answered with
     *  this phone's admin session, yes and no alike. */
    val viaAdmin: Boolean = false,
)

/** Read `GET /api/people/{id}/claim-requests`. */
fun approvalRequests(json: JsonElement?): List<ApprovalRequest> =
    (json as? JsonArray).orEmpty().mapNotNull { e ->
        val o = e as? JsonObject ?: return@mapNotNull null
        val id = o.str("id")?.takeIf(::isRequestId) ?: return@mapNotNull null
        ApprovalRequest(
            id = id,
            kind = AskKind.of(o.str("kind")) ?: AskKind.Claim,
            personId = o.long("person_id"),
            askerDeviceId = o.str("asker_device_id").orEmpty(),
            askerName = o.str("asker_name").orEmpty().ifBlank { "a device" },
            askerKind = o.str("asker_kind").orEmpty().ifBlank { "phone or browser" },
            expiresAt = o.str("expires_at"),
            matchCode = o.str("match_code"),
            replacesKey = (o["replaces_key"] as? JsonPrimitive)?.booleanOrNull == true,
            adminOnly = (o["admin_only"] as? JsonPrimitive)?.booleanOrNull == true,
            proposedName = o.str("proposed_name").orEmpty(),
            personName = o.str("person_name").orEmpty(),
        )
    }

/** Read `GET /api/admin/claim-requests` (`{requests, blocks}`): every
 *  waiting request, for a phone signed in as admin (1.5.1: what an admin
 *  phone's "someone is waiting" notification leads to). */
fun adminApprovalRequests(json: JsonElement?): List<ApprovalRequest> =
    approvalRequests((json as? JsonObject)?.get("requests")).map { it.copy(viaAdmin = true) }

/** This person's cards and the admin's, one card per request (the
 *  person's first, as the dashboard merges them). */
fun mergeApprovals(mine: List<ApprovalRequest>, admin: List<ApprovalRequest>): List<ApprovalRequest> {
    val ids = mine.mapTo(HashSet()) { it.id }
    return mine + admin.filter { it.id !in ids }
}

/** The cards to show: not this phone's own, not answered here, not run out. */
fun visibleApprovals(all: List<ApprovalRequest>, myDeviceId: String, gone: Set<String>, nowMs: Long): List<ApprovalRequest> =
    all.filter { q ->
        q.id !in gone && q.askerDeviceId != myDeviceId &&
            (q.expiresAt?.let { parseIsoMs(it) }?.let { it > nowMs } ?: true)
    }

internal fun parseIsoMs(iso: String): Long? = runCatching { java.time.Instant.parse(iso).toEpochMilli() }.getOrNull()
    ?: runCatching { java.time.OffsetDateTime.parse(iso).toInstant().toEpochMilli() }.getOrNull()

/** "phone" or "browser" for a kind label. */
fun claimNoun(kind: String): String = if (kind.trim().lowercase() == "browser") "browser" else "phone"

/** The card's sentence (the dashboard's ClaimApprovalHost). */
fun approvalCardText(q: ApprovalRequest, personName: String): String {
    val who = personName.ifBlank { "someone" }
    return when {
        q.kind == AskKind.NewPerson -> if (q.proposedName.isNotBlank()) {
            "A new ${claimNoun(q.askerKind)} says it belongs to someone new: ${q.proposedName}. Add them?"
        } else {
            "A new ${claimNoun(q.askerKind)} says it belongs to someone new. Add them?"
        }
        q.kind == AskKind.DeviceKey && q.replacesKey ->
            "${q.askerName} (${q.askerKind}) asks for a new key${if (q.personId != null) " as $who’s" else ""}. " +
                "Yes signs out the device called ${q.askerName} that uses this key now."
        q.kind == AskKind.DeviceKey -> if (q.personId != null) {
            "${q.askerName} (${q.askerKind}) asks to be confirmed as $who’s. Is it yours?"
        } else {
            "${q.askerName} (${q.askerKind}) asks for its key back (it has earlier chats). Confirm it?"
        }
        else -> {
            val art = if (claimNoun(q.askerKind) == "phone") "A phone" else "A browser"
            "$art wants to be $who’s too: ${q.askerName} (${q.askerKind}). Is it yours?"
        }
    }
}

/** A yes to [q] carries the 4-digit code the asking device shows, typed
 *  here: every device-key request (a first key too: owner decision,
 *  core-0196) and every key replacement. A server that doesn't ask for it
 *  yet ignores the extra field. */
fun answerNeedsTypedCode(q: ApprovalRequest): Boolean = q.kind == AskKind.DeviceKey || q.replacesKey

/** A yes to [q] is an admin's alone: a key still in use (`admin_only`), and
 *  any replacement of a lost key (owner decision, core-0196). */
fun answerNeedsAdmin(q: ApprovalRequest): Boolean = q.adminOnly || q.replacesKey

/** The card's second line: who may say yes, how (a typed code), or the
 *  match code. [liveAdmin]: an admin is signed in on this phone right now. */
fun approvalDetail(q: ApprovalRequest, liveAdmin: Boolean = false, showsChats: Boolean = false, adminChats: Boolean = false): String? = when {
    q.replacesKey && q.adminOnly && !liveAdmin ->
        "That key was used in the last day, so only an admin (signed in) can say yes. Say no if it isn’t you."
    answerNeedsAdmin(q) && !liveAdmin ->
        "Only an admin (signed in on this phone) can say yes to a new key in place of a lost one. Say no if it isn’t you."
    answerNeedsTypedCode(q) -> "To say yes, type the 4-digit code the asking device shows."
    // A yes from a confirmed phone of theirs also shows their chats there
    // (the dashboard's card says the same words).
    else -> listOfNotNull(
        APPROVAL_SHOWS_CHATS.takeIf { showsChats && q.kind == AskKind.Claim },
        APPROVAL_ADMIN_CHATS.takeIf { adminChats && !showsChats && q.kind == AskKind.Claim },
        q.matchCode?.takeIf { it.isNotBlank() }?.let { "It should show the code $it." },
    ).joinToString(" ").ifEmpty { null }
}

/** Added to a claim card when this phone is confirmed for that person (web
 *  claim_approval.jsx). */
const val APPROVAL_SHOWS_CHATS = "Saying yes lets it see and write in the new chats you type while signed in."

/** Added to a claim card when an admin is live on this phone and this phone
 *  isn't confirmed for that person (web claim_approval.jsx, `claimIsAdmin()`). */
const val APPROVAL_ADMIN_CHATS =
    "If none of their phones or browsers shows their chats yet, saying yes lets this one see and write in the new chats they type while signed in."

/** The claim card says [APPROVAL_ADMIN_CHATS]: the house follows chats, an
 *  admin is live ([liveAdmin]), and this phone isn't confirmed for that
 *  person ([approvalShowsChats] false). */
fun approvalAdminChats(q: ApprovalRequest, chatsFollowPerson: Boolean, owner: DeviceOwner?, liveAdmin: Boolean): Boolean =
    chatsFollowPerson && liveAdmin && q.kind == AskKind.Claim && !approvalShowsChats(q, chatsFollowPerson, owner)

/** The claim card says [APPROVAL_SHOWS_CHATS] when the house follows chats,
 *  this phone's sign-in is confirmed, and it is that person's request. */
fun approvalShowsChats(q: ApprovalRequest, chatsFollowPerson: Boolean, owner: DeviceOwner?): Boolean =
    chatsFollowPerson && q.kind == AskKind.Claim && owner?.chatsFollow == true && q.personId == owner.id

/** The answer's body. [code]: typed for a key replacement's yes. */
fun answerBody(yes: Boolean, code: String? = null): JsonObject = buildJsonObject {
    put("answer", if (yes) "yes" else "no")
    if (yes && !code.isNullOrBlank()) put("code", code.trim())
}

/** How an answer went. */
sealed interface AnswerOutcome {
    data object Done : AnswerOutcome

    /** Answered elsewhere, cancelled or run out (409): said plainly. */
    data class Closed(val text: String) : AnswerOutcome

    /** The typed code was wrong: the card stays. */
    data class WrongCode(val text: String) : AnswerOutcome

    data class Refused(val text: String) : AnswerOutcome
}

const val ANSWER_CLOSED = "Already answered, or it ran out of time."

/** What a refused answer means: a 409 (`claim_request_closed`: answered
 *  elsewhere, cancelled, run out, or the asking row no longer the person's)
 *  in the house's own plain words. */
fun answerOutcome(e: ApiException): AnswerOutcome {
    val code = refusalCode(e.body)
    val detail = refusalDetail(e.body)
    return when {
        // The house's own sentence, as sent: it says how many tries are left
        // (core-0192).
        code == ClaimCodes.CODE_MISMATCH -> AnswerOutcome.WrongCode(detail ?: "That code doesn’t match.")
        e.status == 409 -> AnswerOutcome.Closed(detail?.replaceFirstChar { it.uppercase() }?.let { if (it.endsWith(".")) it else "$it." } ?: ANSWER_CLOSED)
        else -> AnswerOutcome.Refused(detail ?: failureText("answer", e))
    }
}

/** Whether the card offers "Yes": always, but for a key replacement whose
 *  key is alive (`admin_only`), which only a live admin Bearer may approve
 *  (anyone else gets `claim_needs_admin`). */
fun approvalYesShown(q: ApprovalRequest, liveAdmin: Boolean): Boolean = !answerNeedsAdmin(q) || liveAdmin

/**
 * The person this phone may approve for at its server: the one it holds,
 * proven by its device key, when it isn't a shared screen. Null otherwise
 * (no cards).
 */
fun approverPerson(owner: DeviceOwner?, holdsDeviceKey: Boolean, shared: Boolean): DeviceOwner? =
    owner?.takeIf { holdsDeviceKey && !shared }

// ─── Realtime frames (ids only, top level) ───────────────────────────────

const val CLAIM_REQUEST_EVENT = "claim_request"
const val CLAIM_REQUEST_ANSWERED_EVENT = "claim_request_answered"
const val KEY_REPLACE_REQUESTED_EVENT = "device_key_replace_requested"
val CLAIM_EVENTS: Set<String> = setOf(CLAIM_REQUEST_EVENT, CLAIM_REQUEST_ANSWERED_EVENT, KEY_REPLACE_REQUESTED_EVENT)

/** A claim frame, read from the TOP level of the socket's message. */
sealed interface ClaimEvent {
    /** A request for [personId] came, went or ran out: its devices re-read. */
    data class RequestChanged(val personId: Long?, val requestId: String) : ClaimEvent

    /** [deviceId]'s request [requestId] was answered: that asker re-reads. */
    data class Answered(val requestId: String, val deviceId: String) : ClaimEvent

    /** Someone under [deviceId] asked for a new key ([requestId]). */
    data class KeyReplaceRequested(val deviceId: String, val requestId: String) : ClaimEvent
}

fun claimEvent(type: String, frame: JsonObject?): ClaimEvent? {
    frame ?: return null
    val rid = frame.str("request_id")?.takeIf(::isRequestId) ?: return null
    return when (type) {
        CLAIM_REQUEST_EVENT -> ClaimEvent.RequestChanged(frame.long("person_id"), rid)
        CLAIM_REQUEST_ANSWERED_EVENT -> frame.str("device_id")?.let { ClaimEvent.Answered(rid, it) }
        KEY_REPLACE_REQUESTED_EVENT -> frame.str("device_id")?.let { ClaimEvent.KeyReplaceRequested(it, rid) }
        else -> null
    }
}

/** Whether a claim frame from [eventServer] concerns the approver cards of
 *  [personId] at [activeServer]. Another person's is ignored. */
fun concernsApprover(ev: ClaimEvent, personId: Long?, eventServer: String, activeServer: String): Boolean {
    if (!sameServer(eventServer, activeServer)) return false
    return ev is ClaimEvent.RequestChanged && personId != null && ev.personId == personId
}

/** An admin call's server ([srv], the live session's at call time) is the
 *  one [captured] before it: else [ServerChangedException], so an answer is
 *  never filed under a house it didn't come from (R7F-ANDROID-ID-3). */
fun requireSameServer(srv: String, captured: String) {
    if (!sameServer(srv, captured)) throw ServerChangedException()
}

internal fun sameServer(a: String, b: String): Boolean {
    val x = com.domovoi.app.data.ServerCredentials.normalize(a)
    return x.isNotBlank() && x == com.domovoi.app.data.ServerCredentials.normalize(b)
}

/** The key holder's warning ("someone asked to replace this phone's key"). */
const val KEY_REPLACE_TITLE = "Someone asked to replace this phone’s key."
const val KEY_REPLACE_DETAIL = "If that wasn’t you, say no: a yes would sign this phone out of its private chats."

/** "No, keep mine" didn't reach the house (the iPhone's words). */
const val KEEP_MINE_FAILED = "Couldn't send your no. Try again."

/** Whether the "someone asked to replace this phone's key" card goes after
 *  "No, keep mine" ([failure] null: sent). A 409 (answered, cancelled or
 *  run out) also ends it; any other failure keeps the card to try again. */
fun keepMineCardGoes(failure: Throwable?): Boolean =
    failure == null || (failure is ApiException && failure.status == 409)

// ─── The device row's owner-change flags ─────────────────────────────────

/** A device row's `refresh: "full"` / `admin_ended: true` (a change away
 *  from a person). The app runs the blocking refresh and ends admin from
 *  the identity change itself (net/PersonScope.kt), once: the flags never
 *  start a second one. */
data class OwnerChangeFlags(val fullRefresh: Boolean, val adminEnded: Boolean)

fun ownerChangeFlags(row: JsonObject?): OwnerChangeFlags = OwnerChangeFlags(
    fullRefresh = row?.str("refresh") == "full",
    adminEnded = (row?.get("admin_ended") as? JsonPrimitive)?.booleanOrNull == true,
)

// ─── "Who's using this phone?" ───────────────────────────────────────────

const val WHO_TITLE = "Who’s using this phone?"
const val WHO_SUB = "Pick your name so your chats, music and reminders are yours."
const val WHO_NEW = "Someone new? Welcome!"
const val WHO_SHARED = "This is a shared screen"
const val WHO_NOT_NOW = "Not now"

/** "Not now" hides the card this long (kept on the phone, per server). */
const val WHO_SNOOZE_MS: Long = 7L * 24 * 3600 * 1000

/** Whether a "Not now" at [snoozedAtMs] still hides the card (the web's
 *  `Date.now() - t < 7 days`). */
fun whoSnoozed(snoozedAtMs: Long?, nowMs: Long): Boolean = snoozedAtMs != null && nowMs - snoozedAtMs < WHO_SNOOZE_MS

/**
 * Whether Home shows the card: a paired phone that is nobody's, not a
 * shared screen, not a room, not hidden with "Not now". While this phone's
 * own claim or "someone new" ask is running it stays, to say how it went.
 */
fun whoCardShown(
    paired: Boolean,
    owner: DeviceOwner?,
    shared: Boolean,
    roomMode: Boolean,
    snoozed: Boolean,
    ask: AskState? = null,
): Boolean {
    if (whoCardAsk(ask) != null) return true
    return paired && owner == null && !shared && !roomMode && !snoozed
}

/**
 * The ask the "Who's using this phone?" card shows in place of the names:
 * a claim or "someone new" still waiting, or one that ended without a yes
 * (said no, ran out, closed). Never an approved one: "This phone is Alex's
 * now" is over once the phone is Alex's, and a later "not me" shows the
 * names again, not that line (a dev-core run, 2026-11-30).
 */
fun whoCardAsk(ask: AskState?): AskState? =
    ask?.takeIf { it.kind != AskKind.DeviceKey && it.status != AskStatus.Approved }

// ─── People → the person → Devices ───────────────────────────────────────

/** One of the person's phones and browsers (`GET /api/people/{id}/devices`). */
data class PersonDevice(
    val deviceId: String,
    val name: String,
    val kind: String,
    val lastSeenAt: String?,
    val linkedAt: String?,
    val linkedBy: String,
    val approvedByName: String?,
    val approvedByAdmin: Boolean,
    val approvedAt: String?,
    val thisDevice: Boolean,
    /** This device's sign-in is confirmed: the person's chats follow onto it
     *  (`chats_follow`, V133). False from a house that doesn't say. */
    val chatsFollow: Boolean = false,
)

fun personDevices(json: JsonElement?): List<PersonDevice> =
    (json as? JsonArray).orEmpty().mapNotNull { e ->
        val o = e as? JsonObject ?: return@mapNotNull null
        PersonDevice(
            deviceId = o.str("device_id") ?: return@mapNotNull null,
            name = o.str("name").orEmpty(),
            kind = o.str("kind").orEmpty(),
            lastSeenAt = o.str("last_seen_at"),
            linkedAt = o.str("linked_at"),
            linkedBy = o.str("linked_by").orEmpty(),
            approvedByName = o.str("approved_by_name"),
            approvedByAdmin = (o["approved_by_admin"] as? JsonPrimitive)?.booleanOrNull == true,
            approvedAt = o.str("approved_at"),
            thisDevice = (o["this_device"] as? JsonPrimitive)?.booleanOrNull == true,
            chatsFollow = (o["chats_follow"] as? JsonPrimitive)?.booleanOrNull == true,
        )
    }

/** How a device came to be the person's (the dashboard's words). */
fun howLinked(d: PersonDevice, date: (String?) -> String): String = when (d.linkedBy) {
    "approval" -> "linked by approval from ${if (d.approvedByAdmin) "an admin" else d.approvedByName ?: "another device"} on ${date(d.approvedAt)}"
    "this_is_me" -> "said “this is me” on ${date(d.linkedAt)}"
    else -> "linked by an admin"
}

// ─── The cat ─────────────────────────────────────────────────────────────

/** One pose of the who-cat's moving parts, in degrees (eyes: vertical scale). */
data class CatPose(
    val head: Float = 0f,
    val earLeft: Float = 0f,
    val earRight: Float = 0f,
    val eyes: Float = 1f,
    val tail: Float = 0f,
) {
    companion object {
        val STILL = CatPose()
    }
}

/**
 * The who-cat's motion (web/static/img/who-cat.svg's keyframes, played as
 * one short bout instead of a loop): once on appear, then now and then
 * ([nextPauseMs]); never while the system's animator duration scale is 0
 * (remove animations / reduce motion).
 */
object CatMotion {
    /** One bout: tilt, the left ear, a blink, the tail, the right ear. */
    const val BOUT_MS = 3_000L
    const val MIN_PAUSE_MS = 6_000L
    const val MAX_PAUSE_MS = 15_000L

    /** Whether the cat may move at all under the system's [animatorScale]. */
    fun animates(animatorScale: Float): Boolean = animatorScale > 0f

    /** The wait before the next bout: 6-15 s, never the same rhythm twice. */
    fun nextPauseMs(random: java.util.Random): Long =
        MIN_PAUSE_MS + (random.nextDouble() * (MAX_PAUSE_MS - MIN_PAUSE_MS)).toLong()

    /** The pose [t] ms into a bout; [CatPose.STILL] outside it. */
    fun pose(t: Long): CatPose {
        if (t <= 0 || t >= BOUT_MS) return CatPose.STILL
        return CatPose(
            head = keyed(t - 0, floatArrayOf(0f, 160f, 400f, 560f), floatArrayOf(0f, -7f, -7f, 0f)),
            earLeft = keyed(t - 500, floatArrayOf(0f, 60f, 120f, 160f), floatArrayOf(0f, -12f, 6f, 0f)),
            eyes = keyed(t - 1_000, floatArrayOf(0f, 60f, 120f), floatArrayOf(1f, 0.1f, 1f), rest = 1f),
            tail = keyed(t - 1_400, floatArrayOf(0f, 120f, 280f, 400f), floatArrayOf(0f, -10f, 6f, 0f)),
            earRight = keyed(t - 2_300, floatArrayOf(0f, 60f, 120f, 160f), floatArrayOf(0f, -12f, 6f, 0f)),
        )
    }

    /** Linear between keyframes ([at] ms, [v] values); [rest] outside. */
    private fun keyed(t: Long, at: FloatArray, v: FloatArray, rest: Float = 0f): Float {
        if (t <= 0 || t >= at.last()) return rest
        val i = at.indexOfLast { it <= t }.coerceAtLeast(0)
        if (i >= at.lastIndex) return v.last()
        val f = (t - at[i]) / (at[i + 1] - at[i])
        val eased = (1 - kotlin.math.cos(f * Math.PI)).toFloat() / 2
        return v[i] + (v[i + 1] - v[i]) * eased
    }
}

// ─── JSON helpers ────────────────────────────────────────────────────────

private fun JsonObject.str(key: String): String? =
    (this[key] as? JsonPrimitive)?.takeIf { it !is JsonNull && it.isString }?.contentOrNull

private fun JsonObject.long(key: String): Long? =
    (this[key] as? JsonPrimitive)?.takeIf { it !is JsonNull && !it.isString }?.longOrNull
