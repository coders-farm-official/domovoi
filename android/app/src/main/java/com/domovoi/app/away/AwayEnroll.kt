package com.domovoi.app.away

import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put
import com.domovoi.app.net.ServerIdentity
import java.util.Base64

/*
 * Setting away chat up, over the home network only (AWAY-CHAT-WIRE §1):
 * POST / DELETE /api/away/enroll and GET /api/away/status on the
 * dashboard's API, with the phone's identity as at home (the household
 * token and the device key; net/DeviceKey.kt carries the key on /api/away).
 */

/** The dashboard's API as the enrolment needs it: the app's ApiClient, or
 *  OkHttp in the loopback test. A refusal throws [AwayHttpError]. */
interface AwayHttp {
    suspend fun post(path: String, body: JsonObject): JsonElement

    /** [post] with this one call limited to [timeoutMs] (read and whole call).
     *  The default ignores the limit, for fakes that don't care. */
    suspend fun postWithin(path: String, body: JsonObject, timeoutMs: Long): JsonElement = post(path, body)
    suspend fun get(path: String): JsonElement
    suspend fun delete(path: String): JsonElement
}

class AwayHttpError(val status: Int, val body: String) : java.io.IOException("HTTP $status")

/** Where the enrolment is kept for one server (data/Prefs.kt; a map in tests). */
interface AwayKeyBook {
    fun awayEnrolmentFor(server: String): AwayEnrolment?

    /** "This server's house speaks DAC2", pinned (null: not yet). Kept
     *  apart from the enrolment record, but cleared with it: every wipe of
     *  the enrolment (unpairing, a new token, forgetting the server, and
     *  turning chat from away off, [AwayEnroll.unenroll] / [AwayEnroll.leaveFromAway])
     *  clears it, and so does enrolling again ([AwayEnroll.enroll] starts it
     *  over, then pins what the verified document says). Re-pairing at home
     *  is the way a legitimately changed house gets pinned afresh. */
    fun awayPinFor(server: String): AwayPin?

    /** Keep [pin] for [server] (sticky: it never replaces a commitment
     *  with another; the callers check that first). */
    fun rememberAwayPin(server: String, pin: AwayPin): Boolean

    /** Forget the pin: a fresh enrolment at home starts it over (every wipe
     *  of the enrolment does too, in the real book). */
    fun clearAwayPin(server: String)

    /** How away chat last reached this house (for the Settings line); null:
     *  nothing yet. Defaults keep older books working. */
    fun awayPqStateFor(server: String): AwayPqState? = null

    /** Keep [state] for [server] (null: forget it). */
    fun setAwayPqState(server: String, state: AwayPqState?) {}

    /** Keep [e] for [server] (null: wipe it). True once it is on disk. */
    fun rememberAwayEnrolment(server: String, e: AwayEnrolment?): Boolean

    /** Drop [server]'s keys only to set away chat up again straight away (the
     *  at-home check): messages waiting on the phone stay (AwayKeptStore).
     *  Turning away chat off is [rememberAwayEnrolment] null, which wipes them. */
    fun dropAwayKeysForSetUpAgain(server: String): Boolean = rememberAwayEnrolment(server, null)

    /** Bumped by every wipe of away keys, for any server and for any
     *  reason (turned off, unpaired, a new token, starting over, a replaced
     *  pin, a forgotten server), even when nothing was kept yet. */
    val awayWipes: Long get() = 0

    /**
     * Keep [e] for [server] only if no wipe happened since [wipesSeen] (read
     * before the enrolment's request went out): an enrolment in flight when
     * the token went, or the phone started over, is never kept afterwards.
     * Atomic with the wipes in the real book. False: nothing was kept.
     */
    fun keepAwayEnrolmentUnlessWiped(server: String, e: AwayEnrolment, wipesSeen: Long): Boolean =
        awayWipes == wipesSeen && rememberAwayEnrolment(server, e)
}

/**
 * What the house's signed answers are checked against (R7-TOR-1): this
 * phone's device id at that server, and the server identity this phone
 * pinned for it (standard base64 Ed25519 public key; null when none is
 * pinned, and then no answer can be verified and none is kept).
 */
data class AwayTrust(val deviceId: String, val pinnedKey: String?)

/** Whether what the house holds for this phone could be checked, and how
 *  it came out (`GET /api/away/status` with its `signed` block). */
enum class AwayKeyCheck {
    /** Signed by the pinned identity, over our challenge: the phone's own keys. */
    OURS,

    /** Signed by the pinned identity, over our challenge, and NOT what this
     *  phone holds: keys somebody else enrolled for it (or out of date). */
    NOT_OURS,

    /** Couldn't be checked (unsigned, a signature or challenge that doesn't
     *  hold up, no pin, nothing kept here, no answer). Never a pass, never a
     *  reason to enrol again: ask again later. */
    NOT_CHECKED,
}

/** A status read and its key check ([code]: why, when not [AwayKeyCheck.OURS]). */
data class AwayStatusCheck(
    val status: AwayHouseStatus?,
    val keys: AwayKeyCheck,
    val code: String?,
    /** The signed status document's `calls` (1.6.0: 1 while the house can
     *  carry calls from away), only once it verified; null otherwise. */
    val houseCalls: Int? = null,
    /** A verified v2 document's pin, when [keys] is [AwayKeyCheck.OURS]. */
    val pin: AwayPin? = null,
    /** The house signed a v1 document to a phone that pinned DAC2: it
     *  answers only DAC1 now. No override ([AwayText.FUTURE_PROOF_LOST_LINE]). */
    val houseNeedsUpdate: Boolean = false,
)

/** What the at-home check did. */
sealed interface HomeCheck {
    /** Nothing to do: the house holds this phone's own keys, or it isn't
     *  enrolled there (the existing re-check path handles that). */
    data class Fine(val status: AwayHouseStatus, val houseCalls: Int? = null) : HomeCheck

    /** Couldn't be checked now: ask again later. [code] for the log. */
    data class NotChecked(val code: String) : HomeCheck

    /** A pinned DAC2 house now signs v1 documents only, or signs another
     *  commitment: its pin is broken
     *  ([AwayText.FUTURE_PROOF_LOST_LINE]); nothing is changed, ask again later. */
    data object PinBroken : HomeCheck

    /** The house held keys that aren't this phone's: they were removed and
     *  away chat was set up again ([result]). */
    data class SetUpAgain(val result: EnrollResult) : HomeCheck
}

/** `GET /api/away/status`. */
data class AwayHouseStatus(
    /** `on`, `away_off` or `internet_off`. */
    val house: String,
    val enrolled: Boolean,
    /** `ready`, `starting`, `publishing` (any but `ready`: still coming
     *  up, [AwayText.starting]), or null. */
    val state: String?,
    /** Whole seconds until it should be up, while `publishing` (core-0107):
     *  null otherwise, and from a house before that. */
    val secondsLeft: Long? = null,
) {
    /** What the app says about it, or null when all is well. */
    val line: String?
        get() = when {
            house == "away_off" -> AwayText.AWAY_OFF
            house == "internet_off" -> AwayText.INTERNET_OFF
            !enrolled -> AwayText.SET_UP_AGAIN
            else -> null
        }
}

/** What a status re-check at home may change ([AwayEnroll.applyRecheck]). */
interface AwayRecheckBook {
    fun setAwayRecheck(server: String, on: Boolean)
    fun setAwayNote(server: String, line: String?)
    /** Wipes the away keys and the pin: never for an unsigned answer. */
    fun forgetAway(url: String)
}

/** What a status read at home may change about the enrolment's state and note. */
interface AwayStateBook {
    /** [at]: when the house was heard (kept only for a coming-up [state]). */
    fun setAwayState(server: String, state: String?, at: Long? = null)
    fun setAwayNote(server: String, line: String?)
    fun awayNoteFor(server: String): String?
}

/** How setting away chat up went. */
sealed interface EnrollResult {
    /** [secondsLeft]: the answer's `seconds_left` (core-0107), or null. */
    data class Ok(val enrolment: AwayEnrolment, val secondsLeft: Long? = null) : EnrollResult

    /** The house said no: its [code] (`away_off`, `internet_off`, `guest`,
     *  `lan_only`, `bad_key`, `device_key_required`, …) and the plain [line].
     *  Or the answer failed its signed checks ([AwayText.NOT_SAFE]): [retry]
     *  when the house had enrolled keys that weren't ours (they were removed:
     *  offer Try again). */
    data class Refused(val status: Int, val code: String?, val line: String, val retry: Boolean = false) : EnrollResult {
        /** 503 `starting` (R8-DAC2-1): the house is coming up, nothing was
         *  kept, and the person is NOT counted as having been offered. */
        val houseStarting: Boolean get() = status == 503 && code == "starting"
    }
}

object AwayEnroll {
    const val ENROLL = "/api/away/enroll"
    const val STATUS = "/api/away/status"

    /** The first enrolment can wait up to 45 s while the house finishes its
     *  PQ check (R8M-HANDSHAKES-5): this request alone gets 60 s, and it is
     *  sent once (nothing retries it on a shorter limit). */
    const val ENROLL_TIMEOUT_MS = 60_000L

    /** [HomeCheck.NotChecked]'s code for "the house's version isn't known yet". */
    const val VERSION_PENDING = "version_pending"

    /** The line for an enrolment refusal (§1's table and §8 item 6). */
    fun refusalLine(status: Int, code: String?): String = when {
        code == "away_off" -> AwayText.AWAY_OFF
        code == "internet_off" -> AwayText.INTERNET_OFF
        code == "guest" -> "Chat from away is for household members' phones, not shared screens or guests."
        code == "lan_only" -> "Set chat from away up on your home network."
        code == "device_key_required" -> "This phone needs to register with your house again first. Open the app at home and try again."
        code == "identity_unavailable" -> AwayText.HOUSE_BUSY
        code == "starting" -> AwayText.HOUSE_STARTING_RETRY
        status == 501 -> "Your house isn't set up yet. An admin sets it up on the dashboard first."
        status == 404 || status == 405 -> "Your house doesn't have chat from away yet: it comes with Domovoi 1.5.0."
        status == 401 || status == 403 -> "Your house didn't accept this phone. Pair it again in Settings."
        else -> AwayText.WRONG
    }

    private fun codeOf(body: String): String? = runCatching {
        (AwayWire.json.parseToJsonElement(body) as? JsonObject)?.get("code")?.let { it as? JsonPrimitive }?.contentOrNull
    }.getOrNull()

    /** A failed check of the house's enrolment answer: [code] for the log
     *  (never a key or the onion); [notOurKeys] when the house signed keys
     *  this phone didn't make. */
    data class Unsafe(val code: String, val notOurKeys: Boolean = false, val houseNeedsUpdate: Boolean = false)

    /** [checkEnrolment]'s answer: what to keep, or why not, and the pin the
     *  verified document taught (null: none). */
    data class EnrolCheck(val enrolment: AwayEnrolment?, val unsafe: Unsafe?, val pin: AwayPin? = null)

    /**
     * How a verified document sits with what this phone already pinned
     * ([kept]): a v1 document to a pinned house is a downgrade (the house
     * needs updating), a different commitment is refused (sticky from first
     * sight). Null: fine; [pinFor] is then what to keep.
     */
    internal fun pinProblem(doc: AwaySigned.Doc, kept: AwayPin?): Unsafe? = when {
        kept == null -> null
        !doc.pq -> Unsafe("pq_downgrade", houseNeedsUpdate = true)
        kept.commit != null && kept.commit != doc.pqIdCommitment -> Unsafe("pq_commitment")
        else -> null
    }

    internal fun pinFor(doc: AwaySigned.Doc): AwayPin? = if (doc.pq) AwayPin(doc.pqIdCommitment) else null

    /**
     * Check the house's enrolment [answer] (R7-TOR-1) and turn it into what
     * the phone keeps, or say why not. Before anything is kept: a `signed`
     * block; its signature by the PINNED identity ([trust]) over
     * `domovoi-away-enroll-v1\n` + the canonical doc; the doc echoes the
     * [challenge] sent, this phone's two public keys ([keys], canonical
     * encodings) and its device id; its onion, port, house key and proto
     * equal the top-level fields (the doc's values are the ones used). An
     * `issued_at` far from [nowS] is only logged.
     */
    fun checkEnrolment(
        answer: JsonObject,
        keys: AwayKeyPairs,
        trust: AwayTrust,
        challenge: String,
        nowS: Long,
        log: (String) -> Unit = ::logAway,
        /** What this phone already pinned for this house. */
        kept: AwayPin? = null,
    ): EnrolCheck {
        fun unsafe(code: String, notOurs: Boolean = false) = EnrolCheck(null, Unsafe(code, notOurs))
        val doc = when (val v = AwaySigned.verify(answer["signed"], AwaySigned.ENROLL_KIND, trust.pinnedKey, challenge)) {
            is AwaySigned.Verdict.Invalid -> return unsafe(v.code)
            is AwaySigned.Verdict.Valid -> v.doc
        }
        if (doc.noisePub != keys.noisePub || doc.torAuthPub != keys.torAuthPub) return unsafe("keys_not_ours", notOurs = true)
        if (doc.deviceId != trust.deviceId) return unsafe("device_id")
        fun s(k: String) = (answer[k] as? JsonPrimitive)?.takeIf { it.isString }?.content
        fun i(k: String) = (answer[k] as? JsonPrimitive)?.takeIf { !it.isString }?.intOrNull
        if (s("onion") != doc.onion || i("port") != doc.port || s("house_noise_pub") != doc.houseNoisePub || i("proto") != doc.proto) {
            return unsafe("top_level_mismatch")
        }
        if (!AwaySigned.freshEnough(doc.issuedAt, nowS)) {
            log("away chat: the enrolment's issued_at is ${doc.issuedAt - nowS} s from this phone's clock (a warning only)")
        }
        val onion = doc.onion
        if (!AwayKeys.isOnion(onion) || doc.port !in 1..65535 || AwayKeys.unb64url(doc.houseNoisePub, 32) == null) {
            return unsafe("doc_shape")
        }
        if (doc.proto != (if (doc.pq) AwayWire.PROTO_PQ else AwayWire.PROTO)) return unsafe("proto")
        pinProblem(doc, kept)?.let { return EnrolCheck(null, it) }
        val enc = Base64.getEncoder()
        return AwayEnrolment(
            torPrivate = enc.encodeToString(keys.torPrivate),
            noisePrivate = enc.encodeToString(keys.noisePrivate),
            onion = onion, port = doc.port, houseNoisePub = doc.houseNoisePub, proto = doc.proto, state = s("state"),
            stateAt = if (AwayText.starting(s("state"))) System.currentTimeMillis() else null,
        ).let { EnrolCheck(it, null, pinFor(doc)) }
    }

    /**
     * Make two fresh key pairs, send their public halves with a fresh
     * challenge, and keep the private halves with the house's answer for
     * [server], once the answer passed [checkEnrolment] against [trust].
     * Enrolling again replaces both keys (§1). Nothing is kept unless the
     * house said yes in a signed answer that holds up, and nothing at all
     * if away keys were wiped meanwhile (unpaired, started over).
     */
    suspend fun enroll(
        http: AwayHttp,
        book: AwayKeyBook,
        server: String,
        trust: AwayTrust,
        keys: AwayKeyPairs = AwayKeyPairs.generate(),
        challenge: String = ServerIdentity.newChallenge(),
        clock: () -> Long = System::currentTimeMillis,
        log: (String) -> Unit = ::logAway,
    ): EnrollResult {
        val wipesSeen = book.awayWipes
        val body = buildJsonObject {
            put("tor_auth_pub", keys.torAuthPub)
            put("noise_pub", keys.noisePub)
            put("challenge", challenge)
        }
        val answer = try {
            http.postWithin(ENROLL, body, ENROLL_TIMEOUT_MS) as? JsonObject
        } catch (e: AwayHttpError) {
            val code = codeOf(e.body)
            return EnrollResult.Refused(e.status, code, refusalLine(e.status, code))
        } ?: return EnrollResult.Refused(200, null, AwayText.WRONG)
        // kept = null: enrolling always starts the pin over, so no downgrade check applies here.
        val (e, unsafe, learned) = checkEnrolment(answer, keys, trust, challenge, clock() / 1000, log, null)
        if (e == null) {
            val why = unsafe ?: Unsafe("unknown")
            log("away chat: the house's enrolment answer was refused (${why.code}); nothing kept")
            if (why.notOurKeys) {
                // The house now holds keys this phone didn't make: have it drop them.
                val told = runCatching { http.delete(ENROLL) }.isSuccess
                log("away chat: asked the house to drop the keys it enrolled for this phone (${if (told) "done" else "no answer"})")
            }
            return EnrollResult.Refused(200, why.code, AwayText.NOT_SAFE, retry = why.notOurKeys)
        }
        if (!book.keepAwayEnrolmentUnlessWiped(server, e, wipesSeen)) {
            if (book.awayWipes != wipesSeen) {
                log("away chat: away keys were wiped while the enrolment was in flight; nothing kept")
                return EnrollResult.Refused(200, "wiped", AwayText.SET_UP_AGAIN)
            }
            return EnrollResult.Refused(200, "storage", AwayText.WRONG)
        }
        // A fresh enrolment at home starts the pin over (an admin's new
        // commitment is a legitimate change, as pairing again would be); what
        // its verified document says is pinned. Away and status checks keep
        // refusing a downgrade or a changed commitment.
        book.clearAwayPin(server)
        book.setAwayPqState(server, null)
        if (learned != null && !book.rememberAwayPin(server, learned)) log("away chat: the DAC2 pin couldn't be kept")
        return EnrollResult.Ok(e, secondsLeftOf(answer))
    }

    /** Turn away chat off for this phone: the house revokes its keys
     *  (always `{"ok": true}`), and the phone wipes them whatever the house
     *  answered. True when the house heard it. */
    suspend fun unenroll(http: AwayHttp, book: AwayKeyBook, server: String, settingUpAgain: Boolean = false): Boolean {
        val told = runCatching { http.delete(ENROLL) }.isSuccess
        if (settingUpAgain) book.dropAwayKeysForSetUpAgain(server) else book.rememberAwayEnrolment(server, null)
        // The card's DAC2 line goes with the keys, not at the next enrol.
        book.setAwayPqState(server, null)
        return told
    }

    /**
     * Turn away chat off for this phone from away (§4.7): `away.leave` over
     * the away link. Only when the house took it ([LeaveResult.Left]) are
     * the keys and the onion wiped; otherwise nothing changed and they stay.
     * At home it is [unenroll] (DELETE), as before.
     */
    suspend fun leaveFromAway(client: AwayClient, book: AwayKeyBook, server: String): LeaveResult {
        val r = client.leave()
        if (r is LeaveResult.Left) {
            book.rememberAwayEnrolment(server, null)
            book.setAwayPqState(server, null)
        }
        return r
    }

    /** An answer's `seconds_left` (core-0107): a whole number, never below 0;
     *  null when it is null or missing (not `publishing`, or an older house). */
    fun secondsLeftOf(answer: JsonObject): Long? =
        (answer["seconds_left"] as? JsonPrimitive)?.takeIf { !it.isString }?.longOrNull?.coerceAtLeast(0)

    private fun statusOf(o: JsonObject) = AwayHouseStatus(
        house = (o["house"] as? JsonPrimitive)?.contentOrNull ?: "on",
        enrolled = (o["enrolled"] as? JsonPrimitive)?.booleanOrNull == true,
        state = (o["state"] as? JsonPrimitive)?.contentOrNull,
        secondsLeft = secondsLeftOf(o),
    )

    /**
     * Any status read that says the house turned chat from away off ([st]
     * `away_off`) drops the saved copy of the chats here, the same way the
     * away link's "off" does ([AwayLinks.enrolmentEnded]: forget + wipeTicks,
     * so a screen showing the copy follows). Unsent messages are not
     * touched: they are [AwayLinks.houseGone]'s. A forged answer can only
     * delete a cache, never keep or add anything.
     */
    fun noteHouseOff(server: String, st: AwayHouseStatus?) {
        if (st?.house == "away_off") AwayLinks.enrolmentEnded(server)
    }

    /**
     * A calls link (the in-app listen or the ring-only link) ended with the
     * house's BYE [byeCode]. Only `away_off` is the house turning CHAT from
     * away off: the saved copy goes ([noteHouseOff] path), and the phone asks
     * at home again, as the chat link's own `away_off` does. Never the
     * outbox (that is [AwayLinks.houseGone]'s). `calls_away_off` is a
     * refusal that only turns away CALLS off, so it does not come here and
     * the chat copy stays.
     */
    fun noteCallsBye(book: AwayRecheckBook, server: String, byeCode: String?) {
        if (byeCode != "away_off") return
        book.setAwayRecheck(server, true)
        book.setAwayNote(server, AwayText.AWAY_OFF)
        AwayLinks.enrolmentEnded(server)
    }

    /**
     * The re-check at home after the away link went quiet: [st] is the
     * UNSIGNED `GET /api/away/status`, which anyone who can alter answers on
     * the home network can forge. It never wipes the keys or the pin
     * (R8-ANDROID-FIXES-3): an unsigned `enrolled: false` for a phone that
     * holds keys is only a soft note ([AwayText.MAY_NOT_BE_SET_UP]); the
     * person's own "turn off" or "set up again", or a SIGNED answer
     * ([checkAtHome]: the house signing keys that aren't ours), are what wipe.
     */
    fun applyRecheck(book: AwayRecheckBook, server: String, st: AwayHouseStatus, holdsKeys: Boolean) {
        noteHouseOff(server, st)
        book.setAwayRecheck(server, false)
        book.setAwayNote(server, if (!st.enrolled && st.house == "on" && holdsKeys) AwayText.MAY_NOT_BE_SET_UP else st.line)
    }

    /**
     * What a status read at home teaches the phone ([st] null: no answer,
     * nothing changes). A house that says `away_off` is off: the note says so
     * and the enrolment no longer says "still coming up", so neither
     * "getting ready" nor "isn't answering" is left standing. Otherwise the
     * state and countdown are kept, and a house still coming up (re)starts
     * the "getting ready" window ([AwaySession.noteHouseState]).
     */
    fun noteHomeStatus(book: AwayStateBook, session: AwaySession, server: String, st: AwayHouseStatus?, nowMs: Long = System.currentTimeMillis()) {
        st ?: return
        noteHouseOff(server, st)
        if (st.house == "away_off") {
            book.setAwayNote(server, AwayText.AWAY_OFF)
            if (st.enrolled) book.setAwayState(server, null)
            session.noteSecondsLeft(null)
            session.noteHouseState(null)
            return
        }
        if (book.awayNoteFor(server) == AwayText.AWAY_OFF) book.setAwayNote(server, null)
        if (st.enrolled && st.state != null) book.setAwayState(server, st.state, nowMs.takeIf { AwayText.starting(st.state) })
        session.noteSecondsLeft(st.secondsLeft.takeIf { st.enrolled && AwayText.starting(st.state) })
        if (st.enrolled) session.noteHouseState(st.state)
    }

    /** Notes that said the house was off or not answering. */
    private val STALE_WHEN_ANSWERING = setOf(AwayText.AWAY_OFF, AwayText.INTERNET_OFF, AwayText.MAY_NOT_BE_SET_UP)

    /**
     * The house answered over the away link (a connection, a reply, an answer
     * or a resume): what an earlier off / not-answering / getting-ready state
     * said is no longer true. The note is cleared, the enrolment says "ready"
     * and the countdown is gone. [session] null: the book only.
     */
    fun noteHouseAnswered(book: AwayStateBook, session: AwaySession?, server: String) {
        if (book.awayNoteFor(server) in STALE_WHEN_ANSWERING) book.setAwayNote(server, null)
        book.setAwayState(server, "ready")
        session?.noteSecondsLeft(null)
        session?.clearStaleFailure()
    }

    /** `GET /api/away/status?challenge=…` (a fresh challenge every time). */
    private suspend fun readStatus(http: AwayHttp, challenge: String): JsonObject? = runCatching {
        http.get("$STATUS?challenge=$challenge") as JsonObject
    }.getOrNull()

    /** `GET /api/away/status`, or null when it couldn't be read. Its
     *  signature isn't checked here: for what the house holds, [checkStatus]. */
    suspend fun status(http: AwayHttp): AwayHouseStatus? =
        readStatus(http, ServerIdentity.newChallenge())?.let { runCatching { statusOf(it) }.getOrNull() }

    /**
     * `GET /api/away/status` with a fresh challenge, and whether the house
     * holds this phone's own keys ([kept], for [trust]): the signed doc
     * (`domovoi-away-status-v1`, kind `away_status`) verified with the
     * pinned identity, echoing the challenge, then compared with what the
     * phone keeps. Enrolled but unsigned, or any check that doesn't hold
     * up: [AwayKeyCheck.NOT_CHECKED], never a pass.
     */
    suspend fun checkStatus(
        http: AwayHttp,
        kept: AwayEnrolment?,
        trust: AwayTrust,
        challenge: String = ServerIdentity.newChallenge(),
        /** What this phone already pinned for this house. */
        pinned: AwayPin? = null,
    ): AwayStatusCheck {
        val o = readStatus(http, challenge) ?: return AwayStatusCheck(null, AwayKeyCheck.NOT_CHECKED, "no_answer")
        val st = runCatching { statusOf(o) }.getOrNull() ?: return AwayStatusCheck(null, AwayKeyCheck.NOT_CHECKED, "no_answer")
        if (!st.enrolled) return AwayStatusCheck(st, AwayKeyCheck.NOT_CHECKED, "not_enrolled")
        if (kept == null) return AwayStatusCheck(st, AwayKeyCheck.NOT_CHECKED, "nothing_kept")
        val doc = when (val v = AwaySigned.verify(o["signed"], AwaySigned.STATUS_KIND, trust.pinnedKey, challenge)) {
            is AwaySigned.Verdict.Invalid -> return AwayStatusCheck(st, AwayKeyCheck.NOT_CHECKED, v.code)
            is AwaySigned.Verdict.Valid -> v.doc
        }
        pinProblem(doc, pinned)?.let {
            return AwayStatusCheck(st, AwayKeyCheck.NOT_CHECKED, it.code, houseNeedsUpdate = it.houseNeedsUpdate)
        }
        val ours = runCatching {
            AwayKeys.base32(Curve25519.publicOf(kept.torPrivateBytes())) to AwayKeys.b64url(Curve25519.publicOf(kept.noisePrivateBytes()))
        }.getOrNull() ?: return AwayStatusCheck(st, AwayKeyCheck.NOT_CHECKED, "kept_unreadable")
        val (torPub, noisePub) = ours
        val code = when {
            doc.torAuthPub != torPub || doc.noisePub != noisePub -> "keys_not_ours"
            doc.deviceId != trust.deviceId -> "device_id"
            doc.onion != kept.onion || doc.port != kept.port || doc.houseNoisePub != kept.houseNoisePub || protoChanged(doc, kept) ->
                "house_details_changed"
            else -> return AwayStatusCheck(st, AwayKeyCheck.OURS, null, houseCalls = doc.calls, pin = pinFor(doc))
        }
        return AwayStatusCheck(st, AwayKeyCheck.NOT_OURS, code)
    }

    /** A house that upgraded to DAC2 since this phone enrolled signs proto 2
     *  where it enrolled at 1: not a change to keys or the onion (the keys
     *  are not wiped for it). Anything else that differs is. */
    private fun protoChanged(doc: AwaySigned.Doc, kept: AwayEnrolment): Boolean =
        doc.proto != kept.proto && !(doc.pq && kept.proto == AwayWire.PROTO && doc.proto == AwayWire.PROTO_PQ)

    /**
     * The at-home check (§4; on every start at home, and before away chat
     * is used): when the house signed, over our challenge, keys that aren't
     * this phone's, have it drop them and enrol again. Unsigned or
     * unverifiable: [HomeCheck.NotChecked], ask again later; never enrol
     * again on that alone.
     */
    suspend fun checkAtHome(
        http: AwayHttp,
        book: AwayKeyBook,
        server: String,
        trust: AwayTrust,
        log: (String) -> Unit = ::logAway,
        enrolAgain: suspend () -> EnrollResult = { enroll(http, book, server, trust, log = log) },
        /** The house's version (capabilities `server_version`); null: unknown. */
        houseVersion: String? = null,
        /** The capabilities haven't loaded yet, so [houseVersion] says nothing:
         *  anything that depends on the version is NOT decided now
         *  ([HomeCheck.NotChecked] "version_pending", nothing written). */
        versionPending: Boolean = false,
    ): HomeCheck {
        val c = checkStatus(http, book.awayEnrolmentFor(server), trust, pinned = book.awayPinFor(server))
        noteHouseOff(server, c.status)
        if (c.houseNeedsUpdate && versionPending) {
            log("away chat: a v1 document from a pinned house, but the house's version isn't known yet; will ask again")
            return HomeCheck.NotChecked(VERSION_PENDING)
        }
        if (c.houseNeedsUpdate || c.code == "pq_commitment") {
            log("away chat: a house pinned to DAC2 answered with a v1 document or a changed commitment; the pin is broken")
            // A signed v1 document from a 1.6.0+ house: its own self-check failed.
            val selfCheck = c.houseNeedsUpdate && HouseVersion.atLeast(houseVersion, 1, 6, 0)
            book.setAwayPqState(server, if (selfCheck) AwayPqState.PinBrokenSelfCheck else AwayPqState.PinBroken)
            return HomeCheck.PinBroken
        }
        return when (c.keys) {
            AwayKeyCheck.OURS -> {
                // A verified v1 document with nothing pinned: whether that is a
                // 1.6.0+ house's failed self-check depends on its version, so
                // not "fine" until the version is known.
                if (versionPending && c.pin == null && book.awayPinFor(server) == null) {
                    log("away chat: the house's version isn't known yet; will ask again")
                    return HomeCheck.NotChecked(VERSION_PENDING)
                }
                // The verified v2 document teaches the pin (sticky).
                c.pin?.let { if (!book.rememberAwayPin(server, it)) log("away chat: the DAC2 pin couldn't be kept") }
                // The check at home passed: a broken pin is mended, said by nothing until a DAC2 connection.
                val was = book.awayPqStateFor(server)
                if (c.pin != null && (was == AwayPqState.PinBroken || was == AwayPqState.PinBrokenSelfCheck || was == AwayPqState.SelfCheckFailed)) {
                    book.setAwayPqState(server, null)
                }
                // Not pinned, and a 1.6.0+ house still signs v1: its own check failed.
                if (c.pin == null && book.awayPinFor(server) == null && HouseVersion.atLeast(houseVersion, 1, 6, 0)) {
                    book.setAwayPqState(server, AwayPqState.SelfCheckFailed)
                }
                HomeCheck.Fine(c.status!!, c.houseCalls)
            }
            AwayKeyCheck.NOT_CHECKED -> {
                val st = c.status
                if (st != null && (c.code == "not_enrolled" || c.code == "nothing_kept")) {
                    HomeCheck.Fine(st)
                } else {
                    log("away chat: the house's keys for this phone couldn't be checked (${c.code}); will ask again")
                    HomeCheck.NotChecked(c.code ?: "unknown")
                }
            }
            AwayKeyCheck.NOT_OURS -> {
                log("away chat: the house holds keys for this phone that aren't its own (${c.code}); setting it up again")
                unenroll(http, book, server, settingUpAgain = true)
                HomeCheck.SetUpAgain(enrolAgain())
            }
        }
    }

    /** Where away chat's setup logs go (logcat, as AwayClient's). */
    fun logAway(line: String) {
        runCatching { android.util.Log.i("AwayChat", line) }
    }
}

/** Comparing a house's `server_version` on major.minor.patch, numerically;
 *  any `-suffix` (or `+build`) is ignored. */
object HouseVersion {
    /** True when [version] is [major].[minor].[patch] or later; false when it is unknown or unreadable. */
    fun atLeast(version: String?, major: Int, minor: Int, patch: Int): Boolean {
        val core = version?.trim()?.removePrefix("v")?.substringBefore('-')?.substringBefore('+') ?: return false
        val parts = core.split('.')
        if (parts.size !in 1..3) return false
        val n = parts.map { it.toIntOrNull() ?: return false }
        val have = listOf(n[0], n.getOrElse(1) { 0 }, n.getOrElse(2) { 0 })
        val want = listOf(major, minor, patch)
        for (i in 0..2) if (have[i] != want[i]) return have[i] > want[i]
        return true
    }
}
