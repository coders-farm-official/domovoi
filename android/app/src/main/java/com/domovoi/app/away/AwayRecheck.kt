package com.domovoi.app.away

/*
 * Away chat's automatic re-check (foreground only). Something that can leave
 * the chat showing an old failure or a lost reply (the network coming back,
 * the app resuming) asks this unit what, if anything, to do. It decides; it
 * starts nothing and schedules nothing: a failed check leaves the next
 * trigger (or the outbox's own retry timing) to try again. Pure Kotlin with an
 * injectable clock, so the rules are tested without Android.
 *
 * Rules:
 *  - Nothing pending and no failure line: nothing to do, nothing logged.
 *  - At most one automatic check per house per [spacingMs], however many
 *    triggers come (network callbacks and resumes arrive in bursts).
 *  - A message waiting in the outbox: the outbox tries it again now, with the
 *    same client id (house dedup). A reply lost mid-way: it is ASKED for
 *    (stream or history), never by sending the message again. Only a
 *    failure line: one read-only chat-list request.
 *  - Opening the screen: its own first reads are the check, so they only mark
 *    the spacing; no extra request.
 */

/** What started a check. [label] is what the log line says. */
enum class AwayTrigger(val label: String) {
    Network("network"),
    Resume("resume"),
    Open("open"),
}

/** What is waiting to be caught up, at the moment of a trigger. */
data class AwayPendingState(
    /** A message waits in the outbox within its retry window (never one that
     *  was taken back or ran out its window). */
    val pendingSend: Boolean = false,
    /** A reply that was being written was lost mid-way (or a chat's history
     *  couldn't be read): it is asked for. */
    val lostReply: Boolean = false,
    /** The screen shows a failure, "turned off" or "not answering" line. */
    val failureLine: Boolean = false,
) {
    val any: Boolean get() = pendingSend || lostReply || failureLine
}

/** What the glue should start now. Nothing set: nothing. */
data class AwayRecheckPlan(
    val retrySend: Boolean = false,
    val askReply: Boolean = false,
    val listRead: Boolean = false,
) {
    val none: Boolean get() = !retrySend && !askReply && !listRead
}

class AwayRecheck(
    private val clock: () -> Long = System::currentTimeMillis,
    private val spacingMs: Long = SPACING_MS,
    /** Where the proof lines go (logcat; a test's list). Never message text or an address. */
    private val log: (String) -> Unit = {},
) {
    private val lastAt = HashMap<String, Long>()

    @Synchronized
    fun plan(trigger: AwayTrigger, house: String, state: AwayPendingState): AwayRecheckPlan {
        if (!state.any) return NONE
        val now = clock()
        val since = lastAt[house]?.let { now - it }
        // A clock that moved back counts as long ago, never as "within spacing forever".
        if (since != null && since in 0 until spacingMs) {
            log("away recheck: skipped (spacing)")
            return NONE
        }
        lastAt[house] = now
        log("away recheck: ${trigger.label}")
        if (trigger == AwayTrigger.Open) {
            // The screen's own first read is the check; this only keeps a
            // resume right behind it from asking again.
            return NONE
        }
        return when {
            state.pendingSend -> {
                log("away retry: pending send")
                AwayRecheckPlan(retrySend = true)
            }
            state.lostReply -> {
                log("away resume: asking for reply")
                AwayRecheckPlan(askReply = true)
            }
            else -> AwayRecheckPlan(listRead = true)
        }
    }

    companion object {
        /** 30 s: the outbox's own steady retry step, and about the least Tor
         *  needs to build a circuit and try a house; a burst of callbacks
         *  collapses to one, and a house that stays down costs at most two
         *  requests a minute from this path. */
        const val SPACING_MS = 30_000L
        private val NONE = AwayRecheckPlan()
    }
}

/** The first callback after registering describes the network as it already
 *  is, not one coming back: it triggers nothing. Later ones (a network that
 *  returned or a switch, which also kills Tor's circuits) do. */
class AwayNetworkEdge {
    private var seen = false

    @Synchronized
    fun onAvailable(): Boolean = seen.also { seen = true }
}

/** How bad a failure line is: a house that is off outranks one that isn't
 *  answering, which outranks plain "can't reach". */
internal fun awayLineRank(line: String): Int = when (line) {
    AwayText.AWAY_OFF, AwayText.NOT_SET_UP, AwayText.INTERNET_OFF -> 2
    AwayText.NOT_ANSWERING, AwayText.MAY_NOT_BE_SET_UP -> 1
    else -> 0
}

/** The link after a check that failed: [before] stays if it was a worse
 *  failure than what the failed try left ([after]). A failed check never
 *  makes the line more hopeful; a connected or connecting link is left as is. */
internal fun awayKeepWorse(before: AwayLink, after: AwayLink): AwayLink {
    if (before !is AwayLink.Failed) return after
    return when (after) {
        is AwayLink.Failed -> if (awayLineRank(before.line) > awayLineRank(after.line)) before else after
        is AwayLink.Idle -> before
        else -> after
    }
}
