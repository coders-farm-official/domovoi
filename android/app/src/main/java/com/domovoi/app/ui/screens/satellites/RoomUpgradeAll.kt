package com.domovoi.app.ui.screens.satellites

import com.domovoi.app.net.AdminSession
import com.domovoi.app.net.ApiException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

/*
 * "Upgrade all" for a room (contract §8, web satellites.jsx RoomUpgradeAll):
 * every connected satellite the server says is behind (health reason
 * `needs_upgrade`), one at a time through the same per-device endpoint and
 * its one-upgrade-at-a-time lock. Truly one at a time: the next starts only
 * once GET /api/rooms shows the last connected with no `upgrading` reason
 * (or SAT_UPGRADE_WAIT_MS passed), so at most one satellite of the room is
 * restarting at any moment. Admin only, the tier of the device's own
 * Upgrade satellite button.
 */

const val ROOM_UPGRADE_POLL_MS = 3_000L

/** The satellites "Upgrade all" upgrades, in the room's order. */
fun roomUpgradeTargets(room: RoomInfo?): List<RoomSat> = room?.satellites.orEmpty().filter { s ->
    s.connected && s.health?.reasons.orEmpty().any { it.code == "needs_upgrade" }
}

/** Where one satellite's upgrade stands, from a GET /api/rooms answer:
 *  running, done, rolled_back, old_code or not_back. */
fun roomUpgradeWatch(doc: RoomsDoc?, satId: String, expected: String?): String {
    val sat = doc?.rooms.orEmpty().flatMap { it.satellites }.firstOrNull { it.satellite_id == satId }
        ?: return "running"
    val codes = sat.health?.reasons.orEmpty().mapNotNull { it.code }
    if ("upgrading" in codes) return "running"
    if (!sat.connected) return "not_back"
    if ("upgrade_rolled_back" in codes) return "rolled_back"
    if (expected != null && sat.version != null && sat.version != expected) return "old_code"
    return "done"
}

/** The dashboard's words for each outcome (ROOM_UPGRADE_SAID), word for
 *  word, except that the app has no Logs tab: the logs are on the dashboard. */
val ROOM_UPGRADE_SAID: Map<String, String> = mapOf(
    "done" to "upgraded",
    "rolled_back" to "came back on its old code (its logs on the dashboard say why)",
    "old_code" to "is still on its old code (its logs on the dashboard say why)",
    "not_back" to "didn’t come back yet",
    "timeout" to "no word within 6 minutes",
    "already" to "was already upgrading",
    "refused" to "refused",
)

fun roomUpgradeLine(name: String, outcome: String): String = "$name ${ROOM_UPGRADE_SAID[outcome] ?: outcome}"

/** The toast at the end: "Upgraded 1 of 2 · Kitchen phone came back on…". */
fun roomUpgradeSummary(results: List<Pair<String, String>>, total: Int): String =
    "Upgraded ${results.count { it.second == "done" }} of $total" +
        results.filter { it.second != "done" }.joinToString("") { (n, o) -> " · ${roomUpgradeLine(n, o)}" }

/** The confirm, the dashboard's words. */
fun roomUpgradeConfirm(roomName: String, names: List<String>): String =
    "Upgrade ${if (names.size == 1) "1 satellite" else "${names.size} satellites"} in the $roomName?\n\n" +
        names.joinToString("\n") + "\n\n" +
        "One at a time: each pulls the new software from the Domovoi server and restarts, and the next " +
        "starts once it is back. While one restarts the room may stop listening for a moment. " +
        "One that won't start on the new code rolls back by itself."

const val ROOM_UPGRADE_NOTE =
    "One satellite at a time, each once the last is back. While one restarts the room may stop listening for a moment."

/** The line beside the button. */
fun roomUpgradeStatus(run: RoomUpgradeRun?, targets: Int): String = when {
    run?.busy == true -> "Upgrading ${run.name} (${run.index!! + 1} of ${run.total})…"
    targets == 1 -> "1 satellite here needs an upgrade."
    targets > 1 -> "$targets satellites here need an upgrade."
    else -> "Upgrade finished."
}

/** One "Upgrade all" run: [index] the satellite under way (null once done). */
data class RoomUpgradeRun(
    val atMs: Long? = null,
    val index: Int? = null,
    val total: Int = 0,
    val name: String? = null,
    val results: List<Pair<String, String>> = emptyList(),
) {
    val busy: Boolean get() = index != null
}

/** This app's runs, room → run, for the life of the process: closing the
 *  room doesn't stop one, and opening it again shows where it is. */
object RoomUpgradeRuns {
    private val _runs = MutableStateFlow<Map<String, RoomUpgradeRun>>(emptyMap())
    val runs: StateFlow<Map<String, RoomUpgradeRun>> = _runs
    fun set(room: String, run: RoomUpgradeRun) { _runs.value = _runs.value + (room to run) }
    fun clear(room: String) { _runs.value = _runs.value - room }
}

/** A failed request's outcome, and whether to stop asking for the rest (a
 *  sign-in that didn't happen). 409: one is already under way. */
fun roomUpgradeFailure(e: Throwable): Pair<String, Boolean> = when {
    e is ApiException && e.status == 409 -> "already" to false
    e is ApiException && (e.status == 401 || e.status == 403) -> "refused" to true
    e is AdminSession.AdminUnavailable || e is AdminSession.NotSignedIn -> "refused" to true
    else -> "refused" to false
}

/**
 * The run itself, with every outside thing passed in so it can be tested
 * with a fake clock: [upgrade] asks the server to upgrade one satellite (its
 * own id) and returns the press; [readRooms] is GET /api/rooms (null when it
 * couldn't be read); [now] and [sleep] the clock.
 */
class RoomUpgradeSequencer(
    private val upgrade: suspend (satId: String) -> SatUpgradePress,
    private val readRooms: suspend () -> RoomsDoc?,
    private val now: () -> Long,
    private val sleep: suspend (Long) -> Unit,
    private val pollMs: Long = ROOM_UPGRADE_POLL_MS,
    private val waitMs: Long = SAT_UPGRADE_WAIT_MS,
) {
    private suspend fun waitBack(satId: String, expected: String?): String {
        val start = now()
        while (true) {
            val doc = try { readRooms() } catch (e: CancellationException) { throw e } catch (e: Exception) { null }
            val v = roomUpgradeWatch(doc, satId, expected)
            if (v != "running") return v
            if (now() - start > waitMs) return "timeout"
            sleep(pollMs)
        }
    }

    /** Upgrades [targets] ((id, name) pairs) in order; [onStep] hears each
     *  step. Returns each name with its outcome. */
    suspend fun run(
        targets: List<Pair<String, String>>,
        onStep: (RoomUpgradeRun) -> Unit = {},
        onPress: (String, SatUpgradePress) -> Unit = { _, _ -> },
    ): List<Pair<String, String>> {
        val results = mutableListOf<Pair<String, String>>()
        for ((i, t) in targets.withIndex()) {
            val (id, name) = t
            onStep(RoomUpgradeRun(atMs = now(), index = i, total = targets.size, name = name, results = results.toList()))
            val outcome = try {
                val press = upgrade(id)
                onPress(id, press)
                waitBack(id, press.expected)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                val (o, stop) = roomUpgradeFailure(e)
                if (stop) {
                    results += name to o
                    break
                }
                o
            }
            results += name to outcome
        }
        onStep(RoomUpgradeRun(index = null, total = targets.size, results = results.toList()))
        return results
    }
}
