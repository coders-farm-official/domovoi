package com.domovoi.app.away

import java.lang.ref.WeakReference
import java.util.concurrent.CopyOnWriteArrayList

/**
 * Every [AwaySession] in the process, so the places that end the
 * household side at once (a server switch or forget, an unpair, the
 * server's identity changing, room mode: data/Prefs.kt, net/HouseholdLock.kt)
 * can stop away chat's link and its Tor with one call, as
 * net/AdminSession.kt's AdminSessions does for admin sign-ins.
 */
object AwayLinks {
    private val sessions = CopyOnWriteArrayList<WeakReference<AwaySession>>()

    fun register(s: AwaySession) {
        sessions.removeAll { it.get() == null }
        sessions += WeakReference(s)
    }

    private val goneListeners = CopyOnWriteArrayList<(String) -> Unit>()

    /** [listener] is told the house [server] is gone for away chat (forgotten,
     *  unpaired, its enrolment removed or left, or it said revoked / away_off):
     *  what the app holds only for that house (unsent messages) goes. */
    fun onHouseGone(listener: (String) -> Unit) {
        goneListeners += listener
    }

    /** Takes [listener] off again (tests). */
    fun offHouseGone(listener: (String) -> Unit) {
        goneListeners -= listener
    }

    fun houseGone(server: String) {
        for (l in goneListeners) runCatching { l(server) }
    }

    private val endedListeners = CopyOnWriteArrayList<(String) -> Unit>()

    /** [listener] is told [server]'s away enrolment ended or the house turned
     *  chat from away off: what only makes sense under that enrolment (the
     *  saved copy of the chat list, AwayChatCopy) goes. Unsent messages stay:
     *  they are [onHouseGone]'s. */
    fun onEnrolmentEnded(listener: (String) -> Unit) {
        endedListeners += listener
    }

    fun offEnrolmentEnded(listener: (String) -> Unit) {
        endedListeners -= listener
    }

    fun enrolmentEnded(server: String) {
        for (l in endedListeners) runCatching { l(server) }
    }

    fun stopAll() {
        for (ref in sessions) runCatching { ref.get()?.let { it.stopNow(); it.forgetHeld() } }
        sessions.removeAll { it.get() == null }
    }
}
