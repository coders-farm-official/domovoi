package com.domovoi.app.calls

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull

/*
 * The decisions behind the calls screens and notifications, kept pure so
 * they are unit-tested (CallsLogicTest).
 */

/** The core's port as the house says it (`phone-info`'s `domovoi_port`):
 *  6370 when it says none, null when what it says is not a port. */
fun advertisedCorePort(info: JsonObject): Int? {
    val p = info["domovoi_port"] as? JsonPrimitive ?: return CallsController.CORE_PORT
    val port = p.intOrNull ?: return if (p.contentOrNull == null) CallsController.CORE_PORT else null
    return port.takeIf { it in 1..65535 }
}

/** What this phone knows about reaching its house from away. */
enum class AwayReach { Unknown, Checking, Reachable, Unreachable }

/** What is known of the house after the app's server became [server]:
 *  nothing, once it is another one than [before] (null: the first seen). */
fun awayHouseFor(before: String?, server: String, known: AwayHouse): AwayHouse =
    if (before != null && before != server) AwayHouse() else known

/**
 * Writes about one house, kept off another's screen. A listen answers on its
 * own thread, and the person can switch houses between its check and its
 * write: [write] does both at once, and [reset] (a switch) waits for a write
 * already under way and then has the last word.
 */
class ForHouse(private val current: () -> String) {
    /** False: [house] isn't the one the app is on, and [block] didn't run. */
    @Synchronized
    fun write(house: String, block: () -> Unit): Boolean {
        if (house != current()) return false
        block()
        return true
    }

    @Synchronized
    fun reset(block: () -> Unit) = block()
}

/** Whether the home line, ending or retrying, takes down the ring [shown]:
 *  only one it raised itself ([raisedAtHome]), and never one that also came
 *  from away ([fromAway]), which can still be answered there. */
fun homeLineClears(shown: String?, raisedAtHome: String?, fromAway: String?): Boolean =
    shown != null && shown == raisedAtHome && shown != fromAway

/** How long a ring is held before it is given up on: the house's own ring
 *  time ([seconds], 0 when unsaid; at most its own limit of 300) and a few
 *  seconds for its cancel to arrive, never under [floorMs]. */
fun ringWaitMs(seconds: Int, floorMs: Long): Long = maxOf(floorMs, seconds.coerceIn(0, 300) * 1_000L + 5_000)

/** Whether a ring from away may be given to a home line that never got it:
 *  the away side was [deliberate]ly replaced or stopped, or the line began
 *  listening after the ring came, so it is surely alive. A line from before
 *  may be a socket left behind with the home Wi-Fi. */
fun mayHandOver(deliberate: Boolean, homeSince: Long, ringAt: Long): Boolean = deliberate || homeSince > ringAt

/** Each call is said as missed once: the first word wins, so a later one
 *  without the caller's name doesn't write over "Kitchen called". */
class MissedOnce(private val keep: Int = 32) {
    private val said = LinkedHashSet<String>()

    /** True the first time [callId] is named. */
    @Synchronized
    fun first(callId: String): Boolean {
        if (!said.add(callId)) return false
        if (said.size > keep) said.remove(said.first())
        return true
    }
}

/** The away link's last word: [audio] is `call.listen`'s (null: not heard),
 *  [refused] the house's own sentence for refusing the listen. */
data class AwayHouse(
    val reach: AwayReach = AwayReach.Unknown,
    val audio: Boolean? = null,
    val refused: String? = null,
)

object CallWhy {
    const val PHONE_CANT = "This phone can't make calls from away."
    const val SET_UP_AT_HOME = "Open Domovoi at home once, with chat from away turned on, so this phone can call."
    const val CHECKING = "Still reaching your house. Try again in a moment."
    const val UNREACHABLE = "Can't reach your house right now."
    const val NO_AUDIO = "Your house can't carry calls right now. Check that fast transfer is turned on at home."
    const val LEARN_ROOMS = "Open Domovoi at home once so it can learn your rooms."
    const val NO_ROOMS = "No room at your house can take a call. A room needs a microphone that cancels echo."
    const val BUSY = "This phone is already in a call."
    const val OFF_AT_HOME = "Calls were off at your house when this phone was last home."
}

/**
 * Why the header's Call button can't call right now, or null when a room
 * can be picked. [rooms] null: never learned.
 */
fun callBlocker(
    phoneCarriesAudio: Boolean,
    setUpForAway: Boolean,
    house: AwayHouse,
    rooms: List<CallRoom>?,
    busy: Boolean,
): String? = when {
    !phoneCarriesAudio -> CallWhy.PHONE_CANT
    !setUpForAway -> CallWhy.SET_UP_AT_HOME
    busy -> CallWhy.BUSY
    house.refused != null -> house.refused
    house.reach == AwayReach.Unreachable -> CallWhy.UNREACHABLE
    house.reach != AwayReach.Reachable -> CallWhy.CHECKING
    house.audio != true -> CallWhy.NO_AUDIO
    rooms == null -> CallWhy.LEARN_ROOMS
    rooms.isEmpty() -> CallWhy.NO_ROOMS
    else -> null
}

/** The ringing line's notification: what it says while the phone only waits. */
data class ListenerNotice(val title: String, val text: String)

const val NOTICE_HIDE = "Tap Hide notice to switch this off; calls still ring."

/**
 * [listeningHome]: the line at home is up. [awayOn]: "Ring this phone when
 * I'm away" is on, with [away] what its link says. [status]: the line's own
 * sentence, shown when something is wrong.
 */
fun listenerNotice(listeningHome: Boolean, awayOn: Boolean, away: AwayHouse, status: String?): ListenerNotice {
    val awayRings = awayOn && away.reach == AwayReach.Reachable && away.refused == null && away.audio != false
    val cantRing = "Can't ring this phone right now"
    return when {
        listeningHome || awayRings -> ListenerNotice("Ready for calls from rooms", NOTICE_HIDE)
        awayOn && away.reach == AwayReach.Unreachable ->
            ListenerNotice("Can't reach your house", "Rooms can't ring this phone right now. Domovoi keeps trying.")
        awayOn && away.refused != null -> ListenerNotice(cantRing, away.refused)
        awayOn && away.audio == false -> ListenerNotice(cantRing, CallWhy.NO_AUDIO)
        awayOn -> ListenerNotice("Getting ready for calls", "Reaching your house.")
        status == CallsText.NOT_HOME -> ListenerNotice(
            "Not at home, so rooms can't ring",
            "Android needs this notice so Domovoi can start ringing again when you're back. $NOTICE_HIDE",
        )
        status == CallsText.LINE_UNREACHABLE -> ListenerNotice(cantRing, status)
        else -> ListenerNotice("Getting ready for calls", status ?: CallsText.CONNECTING)
    }
}

/** Whether the in-app away link stays up: while the app wants it, and for
 *  as long as a ring is waiting on it (the call screen covers the app). */
fun keepAwayListen(wanted: Boolean, running: Boolean, ringing: Boolean): Boolean = wanted || (running && ringing)

/** At most this many rooms are taken from the house's answer. */
private const val MAX_ROOMS = 32

/** An optional `"rooms": [{"id", "name"}]` in `call.listen`'s answer, so a
 *  phone that never saw home can still pick a room. Null: not sent. */
fun listenRooms(o: JsonObject): List<CallRoom>? {
    val arr = o["rooms"] as? JsonArray ?: return null
    fun JsonObject.word(key: String) =
        (this[key] as? JsonPrimitive)?.takeIf { it.isString }?.content?.trim()?.takeIf { it.isNotEmpty() && it.length <= 64 }
    return arr.asSequence().mapNotNull { e ->
        val r = e as? JsonObject ?: return@mapNotNull null
        val id = r.word("id") ?: return@mapNotNull null
        CallRoom(id, r.word("name") ?: id)
    }.distinctBy { it.id }.take(MAX_ROOMS).toList()
}

/** The house's signed word on calls, as read at home ([calls] null: not offered). */
data class HouseCallsRead(val calls: Int?)

/** The in-call notification's title, or null when no call is on. */
fun liveCallTitle(dropin: com.domovoi.app.dropin.DropinCallClient.CallState, away: AwayCallState): String? = when {
    away is AwayCallState.Live -> "In a call with ${away.room}"
    away is AwayCallState.Connecting -> "Calling ${away.room}"
    dropin is com.domovoi.app.dropin.DropinCallClient.CallState.Live -> "In a call with ${dropin.peerRoom}"
    dropin is com.domovoi.app.dropin.DropinCallClient.CallState.Connecting -> "Connecting your call"
    else -> null
}

/**
 * A call that is on must be seen: a screen of the app (which always has Hang
 * up) or a Hang up in the shade. With neither, it ends, after the bounded
 * grace of a picker the app itself opened ([PickerGrace]).
 */
fun callUnseen(screens: Int, hangUpInShade: Boolean, inPicker: Boolean = false): Boolean =
    screens <= 0 && !hangUpInShade && !inPicker

/** Said wherever a call is on and its notification can't show. */
const val LEAVING_ENDS_CALL = "Notifications are off, so leaving the app ends the call."

/** How long a refused away listen waits before it is asked again: longer
 *  each time, up to ten minutes (a tap on Call asks at once). */
fun refusedRetryMs(refusals: Int): Long = (60_000L shl refusals.coerceIn(0, 4)).coerceAtMost(600_000L)

/** A [CallLink] for one house only: once the app is on another, nothing is
 *  sent (an old call's words never reach, or dial, the new house). */
class HouseBoundLink(
    private val house: String,
    private val active: () -> String,
    private val send: suspend (kotlinx.serialization.json.JsonObject) -> kotlinx.coroutines.channels.ReceiveChannel<com.domovoi.app.away.HouseReply>,
) : CallLink {
    override suspend fun call(request: kotlinx.serialization.json.JsonObject):
        kotlinx.coroutines.channels.ReceiveChannel<com.domovoi.app.away.HouseReply> {
        if (active() != house) throw java.io.IOException("the app is on another house")
        return send(request)
    }

    override val isOpen: Boolean get() = true
    override fun close() = Unit
}
