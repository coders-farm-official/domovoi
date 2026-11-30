package com.domovoi.app.net

/**
 * While this phone is a room (roommode/), the household side is shut: the
 * household device token goes on NO request ([DeviceAuthInterceptor] and
 * [ApiClient.tokenForDownload] ask here first), so a phone that is also a
 * household device keeps its token sealed and unused until the person
 * leaves room mode with the phone's unlock.
 *
 * Process-wide and set early: DomovoiApplication.onCreate reads it from the
 * room's store before anything can make a request, and the room's store
 * sets it the moment room mode starts or ends (RoomStore.setActive).
 */
object HouseholdLock {
    /** Entering room mode also forgets every admin sign-in on this phone at
     *  once (security review 2026-11-23, L57), not only at its next call,
     *  and drops today's kept grant (net/AdminGrant.kt), and stops away
     *  chat's link (away/AwaySession.kt). */
    @Volatile
    var roomModeActive: Boolean = false
        set(on) {
            field = on
            if (on) AdminSessions.forgetAll(dropGrants = true)
            // Away chat's link (and Tor) is the household's too.
            if (on) com.domovoi.app.away.AwayLinks.stopAll()
            // Requests are made as someone else now (as nobody, in a room):
            // every per-person cache goes (net/PersonScope.kt).
            for (l in listeners) runCatching { l() }
        }

    private val listeners = java.util.concurrent.CopyOnWriteArrayList<() -> Unit>()

    /** Called after every change of [roomModeActive] (AppContainer: the
     *  identity check, Prefs.identityTouched). */
    fun onChange(listener: () -> Unit) {
        listeners += listener
    }
}
