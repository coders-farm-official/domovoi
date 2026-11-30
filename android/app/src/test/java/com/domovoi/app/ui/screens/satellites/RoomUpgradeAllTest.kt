package com.domovoi.app.ui.screens.satellites

import com.domovoi.app.net.ApiException
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * "Upgrade all" (contract §8, web satellites.jsx RoomUpgradeAll): one
 * satellite at a time, the next only once GET /api/rooms shows the last
 * connected with no `upgrading` reason, at most six minutes each. A fake
 * clock and a fake server: [script] says what GET /api/rooms answers for a
 * satellite on each read after its upgrade started.
 */
class RoomUpgradeAllTest {

    private fun reason(code: String) = SatReason(code, code, "warn")

    private fun sat(id: String, connected: Boolean, version: String?, vararg codes: String) = RoomSat(
        satellite_id = id, connected = connected, version = version,
        health = SatHealth(state = if (codes.isEmpty()) "ok" else "warn", reasons = codes.map(::reason)),
    )

    private val kitchen = RoomInfo(
        "kitchen", "Kitchen",
        listOf(
            sat("kitchen", true, "old", "needs_upgrade"),
            sat("kitchen_2", true, "old", "needs_upgrade").copy(name = "Kitchen phone"),
            sat("kitchen_3", false, "old", "needs_upgrade"),   // offline: not a target
            sat("kitchen_4", true, "new"),                     // up to date: not a target
        ),
    )

    private class Fake(val script: Map<String, List<RoomSat>>, val refuse: Map<String, Exception> = emptyMap()) {
        var clock = 0L
        val log = mutableListOf<String>()
        private var current: String? = null
        private var reads = 0
        val upgrade: suspend (String) -> SatUpgradePress = { id ->
            log += "upgrade $id @${clock / 1000}"
            refuse[id]?.let { throw it }
            // Never two at once: the last one is back before this starts.
            check(current == null || log.last { it.startsWith("back") }.endsWith(current!!)) { "overlap" }
            current = id
            reads = 0
            SatUpgradePress(atMs = clock, expected = "new", serverStartedMs = clock)
        }
        val readRooms: suspend () -> RoomsDoc? = {
            val id = current!!
            val steps = script.getValue(id)
            val s = steps[minOf(reads, steps.size - 1)]
            reads++
            if (s.health?.reasons.orEmpty().none { it.code == "upgrading" }) log += "back $id"
            RoomsDoc(listOf(RoomInfo("kitchen", "Kitchen", listOf(s))))
        }
        val sleep: suspend (Long) -> Unit = { clock += it }
    }

    private fun run(fake: Fake, room: RoomInfo = kitchen): Pair<List<Pair<String, String>>, List<RoomUpgradeRun>> {
        val steps = mutableListOf<RoomUpgradeRun>()
        val seq = RoomUpgradeSequencer(fake.upgrade, fake.readRooms, { fake.clock }, fake.sleep)
        val targets = roomUpgradeTargets(room).map { it.satellite_id to satelliteName(it, room.title) }
        val out = runBlocking { seq.run(targets, onStep = { steps += it }) }
        return out to steps
    }

    @Test fun onlyConnectedSatellitesThatNeedAnUpgrade() {
        assertEquals(listOf("kitchen", "kitchen_2"), roomUpgradeTargets(kitchen).map { it.satellite_id })
        assertTrue(roomUpgradeTargets(null).isEmpty())
    }

    @Test fun eachIsUpgradedOnceTheLastIsBack() {
        val fake = Fake(
            mapOf(
                "kitchen" to listOf(
                    sat("kitchen", true, "old", "upgrading"),
                    sat("kitchen", false, "old", "upgrading"),
                    sat("kitchen", true, "new"),
                ),
                "kitchen_2" to listOf(sat("kitchen_2", false, null, "upgrading"), sat("kitchen_2", true, "new")),
            ),
        )
        val (out, steps) = run(fake)
        assertEquals(listOf("Satellite for the Kitchen" to "done", "Kitchen phone" to "done"), out)
        // The second started only after the first was back (two polls, 6 s).
        assertEquals(
            listOf("upgrade kitchen @0", "back kitchen", "upgrade kitchen_2 @6", "back kitchen_2"),
            fake.log,
        )
        assertEquals(listOf(0, 1, null), steps.map { it.index })
        assertEquals("Upgrading Kitchen phone (2 of 2)…", roomUpgradeStatus(steps[1], 2))
        assertEquals("Upgraded 2 of 2", roomUpgradeSummary(out, 2))
    }

    @Test fun rolledBackAndOldCodeAreSaid() {
        val fake = Fake(
            mapOf(
                "kitchen" to listOf(sat("kitchen", true, "old", "upgrade_rolled_back")),
                "kitchen_2" to listOf(sat("kitchen_2", true, "old")),
            ),
        )
        val (out, _) = run(fake)
        assertEquals(listOf("Satellite for the Kitchen" to "rolled_back", "Kitchen phone" to "old_code"), out)
        assertEquals(
            "Upgraded 0 of 2 · Satellite for the Kitchen came back on its old code (its logs on the dashboard say why)" +
                " · Kitchen phone is still on its old code (its logs on the dashboard say why)",
            roomUpgradeSummary(out, 2),
        )
    }

    @Test fun oneThatDidNotComeBackIsSaidAndTheNextGoesAhead() {
        val fake = Fake(
            mapOf(
                // Not connected and no longer upgrading: it didn't come back.
                "kitchen" to listOf(sat("kitchen", false, "old", "upgrading"), sat("kitchen", false, "old", "offline")),
                // Still upgrading after six minutes: no word.
                "kitchen_2" to listOf(sat("kitchen_2", false, "old", "upgrading")),
            ),
        )
        val (out, _) = run(fake)
        assertEquals(listOf("Satellite for the Kitchen" to "not_back", "Kitchen phone" to "timeout"), out)
        assertEquals("Satellite for the Kitchen didn’t come back yet", roomUpgradeLine("Satellite for the Kitchen", "not_back"))
        assertEquals("Kitchen phone no word within 6 minutes", roomUpgradeLine("Kitchen phone", "timeout"))
        // It waited the full six minutes for the second, and no longer.
        assertTrue(fake.clock in SAT_UPGRADE_WAIT_MS..(SAT_UPGRADE_WAIT_MS + 2 * ROOM_UPGRADE_POLL_MS + 3_000))
    }

    @Test fun aSatelliteAlreadyUpgradingIsLockedAndTheRestGoAhead() {
        val fake = Fake(
            mapOf("kitchen_2" to listOf(sat("kitchen_2", true, "new"))),
            refuse = mapOf("kitchen" to ApiException(409, "an upgrade is already running")),
        )
        val (out, _) = run(fake)
        assertEquals(listOf("Satellite for the Kitchen" to "already", "Kitchen phone" to "done"), out)
        assertEquals("Satellite for the Kitchen was already upgrading", roomUpgradeLine("Satellite for the Kitchen", "already"))
    }

    @Test fun aSignInThatDidNotHappenStopsTheRest() {
        val fake = Fake(emptyMap(), refuse = mapOf("kitchen" to ApiException(401, "admin only")))
        val (out, steps) = run(fake)
        assertEquals(listOf("Satellite for the Kitchen" to "refused"), out)
        assertEquals(listOf("upgrade kitchen @0"), fake.log)
        assertEquals(null, steps.last().index)
    }

    @Test fun theConfirmSaysTheRoomMayStopListening() {
        val text = roomUpgradeConfirm("Kitchen", listOf("Kitchen Pi", "Kitchen phone"))
        assertTrue(text.startsWith("Upgrade 2 satellites in the Kitchen?\n\nKitchen Pi\nKitchen phone\n\n"))
        assertTrue(text.contains("While one restarts the room may stop listening for a moment."))
        assertTrue(roomUpgradeConfirm("Kitchen", listOf("x")).startsWith("Upgrade 1 satellite in the Kitchen?"))
        assertTrue(ROOM_UPGRADE_NOTE.contains("the room may stop listening for a moment"))
        assertEquals("1 satellite here needs an upgrade.", roomUpgradeStatus(null, 1))
        assertEquals("Upgrade finished.", roomUpgradeStatus(RoomUpgradeRun(total = 2), 0))
    }

    @Test fun watchReadsTheRooms() {
        assertEquals("running", roomUpgradeWatch(null, "k", "new"))
        val doc = RoomsDoc(listOf(RoomInfo("r", satellites = listOf(sat("k", true, "new")))))
        assertEquals("done", roomUpgradeWatch(doc, "k", "new"))
        assertEquals("done", roomUpgradeWatch(doc, "k", null))
        assertEquals("running", roomUpgradeWatch(doc, "other", "new"))
    }
}
