package com.domovoi.app.away

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Base64
import java.util.concurrent.CopyOnWriteArrayList

/**
 * A dial writes only to the server it was started for (a Tor handshake can
 * end 90 s after the person switched to another house), and a close we
 * caused never marks a pin broken.
 */
class AwayDialServerTest {
    private val phone = Curve25519.newPrivate()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    private fun enrolment(house: FakeHouse, state: String? = null) = AwayEnrolment(
        torPrivate = Base64.getEncoder().encodeToString(Curve25519.newPrivate()),
        noisePrivate = Base64.getEncoder().encodeToString(phone),
        onion = "c".repeat(56) + ".onion", port = 80,
        houseNoisePub = AwayKeys.b64url(house.housePublic), proto = 1, state = state,
    )

    @Test fun aHandshakeThatEndsAfterAServerSwitchWritesToTheServerItWasFor() = runBlocking {
        FakeHouse { c -> while (c.next(3_000) != null) Unit }.use { house ->
            var active = "A"
            val events = CopyOnWriteArrayList<String>()
            val entered = CompletableDeferred<Unit>()
            val gate = CompletableDeferred<Unit>()
            val s = AwaySession(
                AwaySessionTest.Loop(house), { server -> enrolment(house, state = "starting").takeIf { server in listOf("A", "B") } }, "1.6.0", scope,
                opener = { _, _, _ ->
                    entered.complete(Unit)
                    gate.await()
                    AwayConnection.openHybrid(house.stream(), phone, house.housePublic, "1.6.0", timeoutMs = 5_000)
                },
                pinned = { server -> events += "pinned?$server"; false },
                onHybrid = { server -> events += "pin:$server" },
                onConnected = { server, hybrid -> events += "state:$server:$hybrid" },
                onReady = { server -> events += "ready:$server" },
                currentServer = { active },
            )
            s.acquire()
            val dial = async { s.connection() }
            withTimeout(5_000) { entered.await() }
            active = "B" // the person switched houses while the handshake is pending
            gate.complete(Unit)
            withTimeout(10_000) { dial.await() }
            assertEquals(listOf("pinned?A", "pin:A", "state:A:true"), events.filter { !it.startsWith("ready") })
            assertEquals(listOf("ready:A"), events.filter { it.startsWith("ready") })
            assertTrue("nothing for B: $events", events.none { it.endsWith(":B") || it.endsWith("?B") || it.contains(":B:") })
            s.stopNow().join()
        }
    }

    @Test fun silenceAfterAServerSwitchIsForTheServerItWasFor() = runBlocking {
        FakeHouse { c -> while (c.next(3_000) != null) Unit }.use { house ->
            var active = "A"
            val silences = CopyOnWriteArrayList<String>()
            val entered = CompletableDeferred<Unit>()
            val gate = CompletableDeferred<Unit>()
            val s = AwaySession(
                AwaySessionTest.Loop(house), { enrolment(house) }, "1.6.0", scope,
                opener = { _, _, _ -> entered.complete(Unit); gate.await(); throw AwaySilence("nothing") },
                onSilence = { server, _ -> silences += server },
                currentServer = { active },
            )
            s.acquire()
            val dial = async { runCatching { s.connection() } }
            withTimeout(5_000) { entered.await() }
            active = "B"
            gate.complete(Unit)
            withTimeout(10_000) { dial.await() }
            assertEquals(listOf("A"), silences.toList())
            s.stopNow().join()
        }
    }
}
