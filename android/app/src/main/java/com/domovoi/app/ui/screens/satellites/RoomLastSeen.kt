package com.domovoi.app.ui.screens.satellites

import com.domovoi.app.ui.components.parseInstant
import java.time.Instant

/*
 * When a room was last heard from (owner, 2026-12-02): the core stalled for
 * minutes and every Home card read "last seen 37d ago", though all four
 * rooms had been heard moments before. The card showed last_connected_at,
 * which moves only when the room's MPD row is (re)allocated, so a room
 * connected for weeks read weeks. The web twin is home.jsx HomeLastSeen
 * (satellites.jsx satLastSeen).
 */

/**
 * When this app last saw each room online, in a rooms read the core
 * answered (room id -> epoch ms). Process-wide, so moving between screens
 * keeps it; it belongs to one server, and a read of another forgets it
 * (another house's rooms are other rooms).
 */
internal object RoomsSeenOnline {
    private var server: String? = null
    private val seen = HashMap<String, Long>()

    /** [roomIds] were online in a read made at [atMs] on [server]. */
    @Synchronized
    fun record(server: String?, roomIds: Collection<String>, atMs: Long) {
        if (server != this.server) {
            seen.clear()
            this.server = server
        }
        roomIds.forEach { id -> if ((seen[id] ?: 0L) < atMs) seen[id] = atMs }
    }

    /** When [roomId] was last seen online on [server], or null. */
    @Synchronized
    fun at(server: String?, roomId: String): Long? = if (server == this.server) seen[roomId] else null

    @Synchronized
    fun clear() {
        seen.clear()
        server = null
    }
}

/**
 * A room's "last seen", as an ISO instant, or null for a room never heard
 * from: the newest of the server's [lastSeenAt] (health samples, the
 * paired hello), [lastConnectedAt] (only a fallback for an older server)
 * and [seenOnlineMs], when this app last saw it online.
 */
internal fun roomLastSeenIso(lastSeenAt: String?, lastConnectedAt: String?, seenOnlineMs: Long?): String? {
    val best = listOfNotNull(
        parseInstant(lastSeenAt)?.toEpochMilli(),
        parseInstant(lastConnectedAt)?.toEpochMilli(),
        seenOnlineMs?.takeIf { it > 0 },
    ).maxOrNull() ?: return null
    return Instant.ofEpochMilli(best).toString()
}

/** A GET /api/satellites row's "last seen" ([roomLastSeenIso]). */
internal fun satLastSeenIso(s: Satellite, seenOnlineMs: Long? = null): String? =
    roomLastSeenIso(s.last_seen_at, s.last_connected_at, seenOnlineMs)
