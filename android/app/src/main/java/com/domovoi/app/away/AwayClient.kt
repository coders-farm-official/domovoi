package com.domovoi.app.away

import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.sync.Mutex
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.longOrNull

/**
 * The plain lines away chat shows (the same words on the iPhone).
 */
/** What the phone knows of how away chat reached a house: null is nothing yet. */
enum class AwayPqState {
    /** The current or last connection was DAC2. */
    Dac2,

    /** The last connection was DAC1 (no v2 document seen: an older house). */
    Dac1,

    /** A pinned house no longer speaks DAC2 or refuses it: a changed
     *  commitment, or a signed
     *  v1 document from a house whose version is unknown or below 1.6.0. */
    PinBroken,

    /** A pinned house broke by a signed v1 document at the home check, from
     *  a 1.6.0+ house: its own start-up self-check failed (it signs v2 only
     *  once that passes). The pin stays broken; only the wording differs. */
    PinBrokenSelfCheck,

    /** Not pinned, and the home check found a signed v1 document from a
     *  1.6.0+ house: its own start-up self-check failed. */
    SelfCheckFailed;

    /** The stored form (Prefs). */
    val key: String get() = when (this) {
        Dac2 -> "dac2"
        Dac1 -> "dac1"
        PinBroken -> "broken"
        PinBrokenSelfCheck -> "broken_selfcheck"
        SelfCheckFailed -> "selfcheck"
    }

    companion object {
        fun fromKey(key: String?): AwayPqState? = entries.firstOrNull { it.key == key }

        /** What a connection that just worked leaves [current] as. DAC2
         *  always wins (it clears the others); a DAC1 connection never
         *  hides a known self-check failure of the house. */
        fun afterConnection(current: AwayPqState?, hybrid: Boolean): AwayPqState =
            if (hybrid) Dac2 else if (current == SelfCheckFailed) SelfCheckFailed else Dac1
    }
}

object AwayText {
    const val CONNECTING = "Connecting to your house…"
    /** Shown on the away chat card while the first enrolment is in flight
     *  (the house may take up to 45 s to finish its PQ check). */
    const val ENROLLING = "Setting up a secure link to your house…"
    const val UNREACHABLE = "Can't reach your house."
    const val AWAY_OFF = "Chat from away is turned off on your house."
    const val INTERNET_OFF = "Your house's internet setting doesn't allow chat from away."
    const val NOT_SET_UP = "Away chat isn't set up for this phone any more."
    const val SET_UP_AGAIN = "Away chat needs setting up again at home."
    /** An UNSIGNED `enrolled: false` (R8-ANDROID-FIXES-3): said softly, the
     *  keys kept (as the iPhone, AwayStrings.mayNotBeSetUp). */
    const val MAY_NOT_BE_SET_UP =
        "Away chat may not be set up for this phone any more. Check it at home: set it up again, or turn it off."
    const val PICTURE = "That picture couldn't be sent."
    const val WRONG = "Something went wrong."

    // The owner's final DAC2 lines for the phone's own away chat card in
    // Settings (never the word "quantum" in anything shown). Exactly one
    // shows, by [AwayPqState]; see [pqLine].

    /** Pinned, and the current or last connection used DAC2. */
    const val FUTURE_PROOF_LINE = "Chat from away is future-proof."

    /** Not pinned and DAC1 was used: an older house. Chat still works. */
    const val FUTURE_PROOF_NEEDS_UPDATE_LINE =
        "Your house needs a Domovoi update for future-proof chat from away. Chat still works and is still encrypted."

    /** A pinned house no longer speaks DAC2 or refuses it (a verified signed v1
     *  document, or a changed commitment; never a close before the house
     *  answered). No
     *  override. */
    const val FUTURE_PROOF_LOST_LINE =
        "Your house used to have future-proof protection and now doesn't. Connect on your home Wi-Fi to check it."

    /** A 1.6.0+ house that signs v1 documents: its own start-up check of
     *  DAC2 failed (shown instead of the lines above for that cause). */
    const val FUTURE_PROOF_SELF_CHECK_LINE =
        "Your house couldn't turn on future-proof chat — restarting it usually fixes this"

    /** The one DAC2 line for [pinned] and [state], or null for none (nothing
     *  known yet, or a state that doesn't fit the pin). "Future-proof" is
     *  never said for a connection that didn't use DAC2. */
    fun pqLine(pinned: Boolean, state: AwayPqState?): String? = when {
        state == AwayPqState.PinBroken -> FUTURE_PROOF_LOST_LINE
        state == AwayPqState.PinBrokenSelfCheck || state == AwayPqState.SelfCheckFailed -> FUTURE_PROOF_SELF_CHECK_LINE
        state == AwayPqState.Dac2 && pinned -> FUTURE_PROOF_LINE
        state == AwayPqState.Dac1 && !pinned -> FUTURE_PROOF_NEEDS_UPDATE_LINE
        else -> null
    }

    /** The house's enrolment answer didn't hold up (R7-TOR-1): nothing kept. */
    const val NOT_SAFE = "Away chat couldn't be set up safely. Try again at home."

    /** The house held keys for this phone that weren't its own: they were
     *  removed and away chat was set up again. */
    const val SET_UP_AGAIN_DONE = "Away chat was set up again for this phone."

    /** The house couldn't sign its answer just now (`identity_unavailable`):
     *  nothing was set up. */
    const val HOUSE_BUSY = "Your house is busy. Try again shortly."

    /** The house is still starting (R8-DAC2-1: its checks aren't finished,
     *  the first minutes after a start; enrol answers 503 `starting`).
     *  Nothing was set up; not an error. */
    const val HOUSE_STARTING_RETRY = "Your house is still starting. Try again in a minute."

    /** The house's own words for an ERR, per code (core-0094). */
    const val BUSY = "Your house is still answering your last message."
    const val RATE = "You're sending messages too fast. Wait a moment."
    const val UNAVAILABLE = "Your house couldn't answer right now. Try again shortly."

    /** More than 32,000 characters (code points): never sent. */
    const val TOO_LONG = "That message is too long to send."

    /** The house's away link is still coming up (state `starting`,
     *  `publishing`, or one this phone doesn't know): keep connecting. */
    const val STARTING = "Your house is getting ready. This can take a minute or two."

    /** The house said it was coming up, the "getting ready" window has passed
     *  and its onion still can't be found: away chat may have been turned
     *  off while the phone wasn't connected, which only the house at home can tell. */
    const val NOT_ANSWERING = "Your house isn't answering. Away chat may be off — check at home."

    /** [STARTING] once the house said how long (`seconds_left`, core-0107)
     *  and that time has run out. */
    const val STARTING_ALMOST = "Your house is getting ready. Almost there."

    /** The "getting ready" line, with the house's countdown when it gave one
     *  ([secondsLeft]: null keeps [STARTING] as it is). */
    fun startingLine(secondsLeft: Long?): String = when {
        secondsLeft == null -> STARTING
        secondsLeft > 0 -> "Your house is getting ready. About $secondsLeft s left."
        else -> STARTING_ALMOST
    }

    /** Whole seconds from [nowMs] until [readyAtMs] (rounded up, never below
     *  0), or null when the house didn't say. */
    fun secondsLeft(readyAtMs: Long?, nowMs: Long): Long? =
        readyAtMs?.let { ((it - nowMs + 999) / 1000).coerceAtLeast(0) }

    /** AI is off on the house (core-0103): the notice at the top of a chat,
     *  and an `ai_off` refusal's words when it came without its own. */
    const val AI_OFF = "AI is off on this house, so I can only do house commands, like timers, music and announcements."

    /** Under a message that didn't reach the house (core-0098). */
    const val NOT_SENT = "Not sent. Tap to retry"

    /** Under a message the person took back after a try may have reached the
     *  house (or that ran out of tries after one did): it may be there. */
    const val MAY_HAVE_BEEN_SENT = "May have been sent. Tap to retry"

    /** Under a message still going to the house (away chat keeps trying). */
    const val SENDING = "Sending…"

    /** Under a message that is still waiting: take it back, nothing is sent. */
    const val DONT_SEND = "Don't send"

    /** A "May I look this up online?" card away: its buttons can't answer
     *  over the away link (core-0099). */
    const val LOOKUP_AT_HOME = "Looking things up online works when you're home."

    /** Answering a lookup card away (1.6.0, `chat.lookup`): someone (or
     *  another phone) answered it first; the chat is read again. */
    const val LOOKUP_ANSWERED = "That was already answered."

    /** `not_found`: the card isn't on that message any more. */
    const val LOOKUP_GONE = "That question isn't there any more."

    /** A card in a chat this phone can only read. */
    const val LOOKUP_READ_ONLY = "Only someone who can write in this chat can answer this."

    /** The line under a lookup card the house refused to take an answer
     *  for ([code]: `already_answered`, `not_found`, `busy`, `ai_off`, or
     *  any other ERR, said as [forErr] says it). */
    fun forLookupErr(code: String, detail: String = ""): String = when (code) {
        "already_answered" -> LOOKUP_ANSWERED
        "not_found" -> LOOKUP_GONE
        else -> forErr(code, detail)
    }

    /** What a pending lookup card shows in place of its answers away, or
     *  null when its buttons work: the house takes `chat.lookup`
     *  ([lookupCards], `chat.history`'s `lookup_cards: true`) and this
     *  phone can write in the chat. */
    fun lookupUnanswerable(lookupCards: Boolean, writable: Boolean): String? = when {
        !lookupCards -> LOOKUP_AT_HOME
        !writable -> LOOKUP_READ_ONLY
        else -> null
    }

    /** The card's state once answered with [decision], as the home chat marks it. */
    fun lookupState(decision: String): String = when (decision) {
        "once" -> "allowed_once"
        "chat" -> "allowed_chat"
        else -> "declined"
    }

    /** Turning away chat off from away, when the house couldn't do it now
     *  (ERR unavailable / rate, or no answer): nothing changed. */
    const val LEAVE_KEPT = "Your house couldn't turn chat from away off just now, so it's still on. Try again shortly."

    /** The offer, right after pairing, on a profile claim, and in Settings. */
    const val OFFER = "Chat with your house when you're away? You can turn this off any time."

    /** The line for an ERR [code] (§5, §8 item 6, core-0094). An `ai_off`
     *  refusal says the house's own sentence ([detail]); `forbidden` too. */
    fun forErr(code: String, detail: String = ""): String = when (code) {
        "unsupported_picture", "picture_too_large" -> PICTURE
        "busy" -> BUSY
        "rate" -> RATE
        "unavailable" -> UNAVAILABLE
        "too_long", "too_large" -> TOO_LONG
        "ai_off" -> detail.ifBlank { AI_OFF }
        "forbidden" -> detail.ifBlank { WRONG }
        else -> WRONG
    }

    /** The line for a house BYE [code] (§3.1), or a close without one. */
    fun forBye(code: String?): String = when (code) {
        "away_off" -> AWAY_OFF
        "revoked" -> NOT_SET_UP
        else -> UNREACHABLE
    }

    /** Whether the house's away link is still coming up: any state but
     *  `ready` ("starting", "publishing", one added later); null is no answer. */
    fun starting(state: String?): Boolean = state != null && state != "ready"

    /** [text] with any onion address cut out, for a log line (Arti's error
     *  text can name the address; core-0078). */
    fun scrub(text: String?): String = (text ?: "").replace(ONION_IN_TEXT, "<onion>")

    private val ONION_IN_TEXT = Regex("[a-z2-7]{56}(\\.onion)?", RegexOption.IGNORE_CASE)
}

/** The house's AI switch on a `chat.list` or `chat.history` answer
 *  (core-0107): [off], and the house's own sentence for the notice. */
data class AwayAiOff(val off: Boolean, val notice: String?) {
    companion object {
        /** Null when the answer doesn't say (a house from before core-0107). */
        fun of(answer: JsonObject): AwayAiOff? {
            val off = (answer["ai_off"] as? JsonPrimitive)?.booleanOrNull ?: return null
            return AwayAiOff(off, (answer["ai_off_notice"] as? JsonPrimitive)?.contentOrNull?.takeIf { it.isNotBlank() })
        }
    }
}

/** The notice at the top of an away chat: the house's own sentence, else
 *  [AwayText.AI_OFF]; null while AI is on (or the house didn't say). */
fun awayAiOffNotice(aiOff: Boolean, notice: String?): String? = if (aiOff) notice ?: AwayText.AI_OFF else null

/** A request the house refused, or a connection that ended under it. */
class AwayRefused(val code: String, val detail: String, val retryAfter: Long? = null) :
    Exception(AwayText.forErr(code, detail)) {
    val line: String get() = AwayText.forErr(code, detail)
}

/** The connection ended before the answer: [byeCode] is the house's BYE
 *  (`revoked`, `away_off`, …), null for a close without a word. */
class AwayDropped(val byeCode: String?) : java.io.IOException(AwayText.forBye(byeCode))

/** How `away.leave` went (§4.7). */
sealed interface LeaveResult {
    /** RESP {} (or BYE revoked right after it): the house took this phone
     *  off; wipe the keys and the onion. */
    data object Left : LeaveResult

    /** Nothing happened (ERR unavailable / rate, any other ERR, or no
     *  answer): keep the keys and say so. */
    data class Kept(val code: String?, val retryAfter: Long?) : LeaveResult
}

/** What a `chat.send` (or a `chat.stream` that found a reply running)
 *  brings, in order. */
sealed interface SendUpdate {
    /** The house stored the user turn: `{chat_id, message_id, user_message}`
     *  for a send; `{streaming: true, message_id}` for a stream. */
    data class Stored(val chatId: Long?, val messageId: Long?, val body: JsonObject) : SendUpdate

    /** More of the reply (a long one comes as several: they join up). */
    data class Delta(val text: String) : SendUpdate

    /** The stored reply. [tooLarge]: its row didn't fit one event and came
     *  without its text; read it from `chat.history` (§8 item 4). */
    data class Done(val message: JsonObject?, val tooLarge: Boolean) : SendUpdate

    /** The reply failed with a home chat error code (`vision_model_missing`,
     *  `ai_off`, `cancelled`, …) and its stored row, if any. [tooLarge]: its
     *  row didn't fit one event; read it from `chat.history` (§8 item 4). */
    data class Failed(val code: String?, val detail: String, val message: JsonObject?, val tooLarge: Boolean = false) : SendUpdate

    /** `chat.stream` found nothing running: the reply is in history. */
    data object NotRunning : SendUpdate

    /** The house refused the request (an ERR): nothing was sent.
     *  [local]: this phone refused it itself (a reply already being written
     *  here, a message or picture over the limit) and it never reached the
     *  house, so it says nothing about the house answering. */
    data class Refused(val code: String, val detail: String, val retryAfter: Long?, val local: Boolean = false) : SendUpdate

    /** The connection dropped mid-reply: the house goes on and stores it;
     *  `chat.stream` picks it up after reconnecting. */
    data class Dropped(val byeCode: String?) : SendUpdate
}

/** Which house's connection actually carried one request: set (once) when the
 *  connection is handed out, null for a request that never got one. */
class AwayCarrier {
    @Volatile var house: String? = null
}

/**
 * The requests (§4) over one [AwayConnection], with the phone's half of
 * §4.6: one running reply at a time on this phone ([replyLock]: a send, or
 * a stream picking one up; a second is refused here as `busy`), and at most
 * four open requests (a fifth waits in [AwayConnection.exchange]).
 *
 * The reply lock is taken only once the connection is up and the request
 * is about to go out, never across "Connecting…" (core-0094), and every
 * way out of a send or a stream lets it go (the answer, a drop, an
 * exception, the collector cancelled or gone); so does the request's slot
 * ([AwayConnection.exchange]). Refusals are logged by their code only,
 * never with a message's words.
 */
class AwayClient(
    /** Where a refusal's code goes (logcat; a test's list). */
    private val log: (String) -> Unit = { android.util.Log.i(TAG, it) },
    /** What a `chat.list` or `chat.history` answer said about the house's
     *  AI (core-0107); not called when it didn't say. */
    private val heardAiOff: (AwayAiOff) -> Unit = {},
    private val connection: suspend () -> AwayConnection,
) {
    private val replyLock = Mutex()

    /** Whether a send or a stream holds this phone's one reply now. */
    val replyHeld: Boolean get() = replyLock.isLocked

    private suspend fun single(request: JsonObject, via: AwayCarrier? = null): JsonObject = connection().also { via?.house = it.house }.exchange(request) { replies ->
        for (r in replies) {
            when (r) {
                is HouseReply.Resp -> return@exchange r.body
                is HouseReply.Err -> {
                    log("${op(request)} refused: ${r.code}")
                    throw AwayRefused(r.code, r.detail, r.retryAfter)
                }
                is HouseReply.Closed -> throw AwayDropped(r.code)
                is HouseReply.Event -> Unit
            }
        }
        throw AwayDropped(null)
    }

    /** `chat.list`: `{threads, next}`, newest first (and, from a newer
     *  house, `ai_off` / `ai_off_notice`: [heardAiOff]). */
    suspend fun list(archived: Boolean = false, cursor: String? = null, via: AwayCarrier? = null): JsonObject =
        single(AwayWire.list(archived = archived, cursor = cursor), via).also(::hearAiOff)

    private fun hearAiOff(answer: JsonObject) {
        AwayAiOff.of(answer)?.let(heardAiOff)
    }

    /** Every page of `chat.list`, joined (at most [maxPages]). */
    suspend fun listAll(archived: Boolean = false, maxPages: Int = 10): List<JsonObject> =
        listPages(archived, maxPages).threads

    /** [listAll] with whose chats the pages say they are (`person_id`; every
     *  page of a 1.6.0 house carries it, and the pages must agree: [AwayListPerson.merge]). */
    suspend fun listPages(archived: Boolean = false, maxPages: Int = 10): AwayChatList {
        val pages = AwayListPages()
        var cursor: String? = null
        repeat(maxPages) {
            val page = list(archived, cursor)
            pages.add(page)
            cursor = (page["next"] as? JsonPrimitive)?.contentOrNull
            if (cursor == null) return pages.result()
        }
        return pages.result()
    }

    /** `chat.history`: `{thread, messages, more}`, oldest first in the page
     *  (and `ai_off` / `ai_off_notice` from a newer house: [heardAiOff]). */
    suspend fun history(chatId: Long, beforeId: Long? = null): JsonObject =
        single(AwayWire.history(chatId, beforeId)).also(::hearAiOff)

    /** [history] for up to [maxPages] pages (the newest, then older ones while
     *  the house says there are more), joined, with whose chat the pages say
     *  it is (`person_id`; the pages must agree: [AwayListPerson.merge]). */
    suspend fun historyPages(chatId: Long, maxPages: Int = 1): AwayHistoryRead {
        val pages = AwayHistoryPages()
        var before: Long? = null
        repeat(maxPages) {
            val page = history(chatId, before)
            pages.add(page)
            val read = pages.result()
            before = (read.messages.firstOrNull()?.get("id") as? JsonPrimitive)?.longOrNull
            if (!read.more || before == null) return read
        }
        return pages.result()
    }

    /** `chat.cancel`: whether a running reply was stopped. */
    suspend fun cancel(chatId: Long): Boolean =
        (single(AwayWire.cancel(chatId))["cancelled"] as? JsonPrimitive)?.booleanOrNull == true

    /**
     * `away.leave` (§4.7): this phone turns away chat off for itself, from
     * away. [LeaveResult.Left] only on RESP {} or the house's BYE revoked
     * (it comes right after the RESP); anything else changed nothing.
     */
    suspend fun leave(): LeaveResult {
        val conn = try {
            connection()
        } catch (e: AwayDropped) {
            // Already refused as revoked: the house has no keys for this phone.
            return if (e.byeCode == "revoked") LeaveResult.Left else LeaveResult.Kept(null, null)
        }
        return try {
            conn.exchange(AwayWire.leave()) { replies ->
                for (r in replies) {
                    when (r) {
                        is HouseReply.Resp -> return@exchange LeaveResult.Left
                        is HouseReply.Err -> {
                            log("away.leave refused: ${r.code}")
                            return@exchange LeaveResult.Kept(r.code, r.retryAfter)
                        }
                        is HouseReply.Closed -> return@exchange if (r.code == "revoked") LeaveResult.Left else LeaveResult.Kept(null, null)
                        is HouseReply.Event -> Unit
                    }
                }
                LeaveResult.Kept(null, null)
            }
        } catch (e: java.io.IOException) {
            LeaveResult.Kept(null, null)
        }
    }

    /**
     * `chat.send`: [text] (empty only with a [picture], a JPEG already
     * made small: [AwayPicture]) into [chatId] (null: a new chat, private
     * to this phone). [clientId] makes a resend after a drop safe: the
     * house answers the first send again (§4.3), so a retry of the same
     * message passes the same one.
     */
    fun send(
        chatId: Long?,
        text: String,
        picture: ByteArray? = null,
        clientId: String = AwayWire.newClientId(),
        /** Called once the connection is open and the request is about to be
         *  written: from then on the house may have the message (never called
         *  for a try that failed to connect or was refused here). */
        onWriting: () -> Unit = {},
        via: AwayCarrier? = null,
    ): Flow<SendUpdate> =
        flow {
            if (AwayWire.codePoints(text) > AwayWire.MAX_TEXT) {
                emit(refusedHere("too_long", "the message is over 32,000 characters"))
                return@flow
            }
            if (picture != null && picture.size > AwayWire.MAX_PICTURE) {
                emit(refusedHere("picture_too_large", "the picture is larger than 1 MiB"))
                return@flow
            }
            val info = picture?.let { PictureInfo.jpeg(it) }
            val conn = try {
                connection().also { via?.house = it.house }
            } catch (e: AwayDropped) {
                // Never reached the house (silence, Tor, no keys): said, not thrown.
                emit(SendUpdate.Dropped(e.byeCode))
                return@flow
            }
            // The house's own limit for a picture (HOUSE_HELLO max_picture).
            if (picture != null && conn.maxPicture > 0 && picture.size > conn.maxPicture) {
                emit(refusedHere("picture_too_large", "the picture is larger than the house takes"))
                return@flow
            }
            // One running reply on this phone: a second send is refused
            // here, as the house would (busy), not queued.
            if (!replyLock.tryLock()) {
                emit(refusedHere("busy", "a reply is still being written"))
                return@flow
            }
            try {
                onWriting()
                conn.exchange(AwayWire.send(chatId, clientId, text, info), picture) { replies -> follow(replies) { emit(it) } }
            } catch (e: TooLarge) {
                emit(refusedHere("too_long", "the message is too long"))
            } finally {
                replyLock.unlock()
            }
        }

    /** `chat.stream`: pick up this phone's reply still being written in
     *  [chatId] (after a drop, or reopening the chat). */
    fun stream(chatId: Long, via: AwayCarrier? = null): Flow<SendUpdate> = flow {
        val conn = try {
            connection().also { via?.house = it.house }
        } catch (e: AwayDropped) {
            emit(SendUpdate.Dropped(e.byeCode))
            return@flow
        }
        if (!replyLock.tryLock()) {
            emit(refusedHere("busy", "a reply is still being written"))
            return@flow
        }
        try {
            conn.exchange(AwayWire.stream(chatId)) { replies -> follow(replies) { emit(it) } }
        } finally {
            replyLock.unlock()
        }
    }

    /**
     * `chat.lookup` (1.6.0): answer the web-lookup card on [messageId] in
     * [chatId] (`once`, `chat` or `no`). It counts as a send: one running
     * reply on this phone, and the reply streams in as a send's does (its
     * [SendUpdate.Stored] names the card's row).
     */
    fun lookup(chatId: Long, messageId: Long, decision: String, via: AwayCarrier? = null): Flow<SendUpdate> = flow {
        val conn = try {
            connection().also { via?.house = it.house }
        } catch (e: AwayDropped) {
            emit(SendUpdate.Dropped(e.byeCode))
            return@flow
        }
        if (!replyLock.tryLock()) {
            emit(refusedHere("busy", "a reply is still being written"))
            return@flow
        }
        try {
            conn.exchange(AwayWire.lookup(chatId, messageId, decision)) { replies -> follow(replies) { emit(it) } }
        } finally {
            replyLock.unlock()
        }
    }

    private fun refusedHere(code: String, detail: String): SendUpdate.Refused {
        log("refused on this phone: $code")
        return SendUpdate.Refused(code, detail, null, local = true)
    }

    private fun op(request: JsonObject): String = (request["op"] as? JsonPrimitive)?.contentOrNull ?: "?"

    private suspend fun follow(replies: kotlinx.coroutines.channels.ReceiveChannel<HouseReply>, emit: suspend (SendUpdate) -> Unit) {
        for (r in replies) {
            when (r) {
                is HouseReply.Resp -> {
                    val b = r.body
                    if ((b["streaming"] as? JsonPrimitive)?.booleanOrNull == false) {
                        emit(SendUpdate.NotRunning)
                        return
                    }
                    emit(SendUpdate.Stored((b["chat_id"] as? JsonPrimitive)?.longOrNull, (b["message_id"] as? JsonPrimitive)?.longOrNull, b))
                }
                is HouseReply.Event -> {
                    val b = r.body
                    when (r.type) {
                        "delta" -> emit(SendUpdate.Delta((b["text"] as? JsonPrimitive)?.contentOrNull.orEmpty()))
                        "done" -> {
                            val m = b["message"] as? JsonObject
                            val big = (b["too_large"] as? JsonPrimitive)?.booleanOrNull == true ||
                                (m?.get("too_large") as? JsonPrimitive)?.booleanOrNull == true
                            emit(SendUpdate.Done(m, big))
                            return
                        }
                        "error" -> {
                            val code = (b["code"] as? JsonPrimitive)?.contentOrNull
                            log("a reply ended with an error: ${code ?: "no code"}")
                            val m = b["message"] as? JsonObject
                            emit(
                                SendUpdate.Failed(
                                    code,
                                    (b["detail"] as? JsonPrimitive)?.contentOrNull.orEmpty(),
                                    m,
                                    tooLarge = (b["too_large"] as? JsonPrimitive)?.booleanOrNull == true ||
                                        (m?.get("too_large") as? JsonPrimitive)?.booleanOrNull == true,
                                ),
                            )
                            return
                        }
                    }
                }
                is HouseReply.Err -> {
                    log("chat request refused: ${r.code}")
                    emit(SendUpdate.Refused(r.code, r.detail, r.retryAfter))
                    return
                }
                is HouseReply.Closed -> {
                    emit(SendUpdate.Dropped(r.code))
                    return
                }
            }
        }
        emit(SendUpdate.Dropped(null))
    }

    companion object {
        /** The logcat tag of every away line (`adb logcat -s AwayChat`). */
        const val TAG = "AwayChat"
    }
}
