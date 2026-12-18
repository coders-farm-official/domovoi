package com.domovoi.app.ui.screens.chat

import com.domovoi.app.away.AwayLinks
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.yield
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * A waiting message is tried only while its conversation's house is still the
 * active one (a house switch can leave the conversation up for a moment: a
 * timer try or a wake-up may come before it is torn down), and what is parked
 * for a house goes when the house is gone for away chat.
 */
class AwayUnsentGuardTest {
    private class Rig(scope: CoroutineScope) {
        @Volatile var active = "http://a"
        val requests = mutableListOf<Pair<String, String>>() // (house at the time, client id)
        val shelf = AwayUnsentShelf<AwayEntry>()
        val tick = Channel<Unit>(Channel.UNLIMITED)
        val entries = mutableListOf<AwayEntry>()
        val outbox = AwayOutbox<AwayEntry>(
            scope,
            attempt = awayGuardedAttempt(
                "http://a", { active },
                park = { e -> awayPark(e); shelf.park("http://a", 7L, listOf(e)); entries.remove(e) },
            ) { e -> requests.add(active to e.clientId!!); AwayAttempt.Unreachable },
            gaveUp = { },
            pause = { tick.receive() },
            jitter = { 0.5 },
        )

        fun waiting(id: String) = AwayEntry(LiveMessage("user", "x"), clientId = id, text = "x").also { it.sending = true; entries.add(it) }
    }

    private suspend fun settle(done: () -> Boolean) {
        repeat(5_000) { if (done()) return; yield() }
        error("did not settle")
    }

    @Test(timeout = 30_000) fun aTimerTryAfterAHouseSwitchSendsNothingAndParksTheMessage() = runBlocking {
        val r = Rig(this)
        val e = r.waiting("id-1")
        r.outbox.enqueue(e)
        settle { r.requests.size == 1 && r.outbox.waiting.value == 1 }
        assertEquals("the first try was for the active house", listOf("http://a" to "id-1"), r.requests)

        r.active = "http://b" // the switch; the conversation is still up
        r.tick.send(Unit) // the backoff timer ends
        settle { r.outbox.waiting.value == 0 }
        repeat(200) { yield() }
        assertEquals("no request went out for the other house", 1, r.requests.size)
        assertFalse(e.sending)
        assertEquals("", e.failed)
        assertFalse("it left this screen", e in r.entries)
        assertEquals("parked for its own house", listOf(e), r.shelf.take("http://a", 7L))
        assertTrue("never in the other house's chat", r.shelf.take("http://b", 7L).isEmpty())
    }

    @Test(timeout = 30_000) fun aWakeUpAfterAHouseSwitchSendsNothingAndParksTheMessage() = runBlocking {
        val r = Rig(this)
        val e = r.waiting("id-1")
        r.outbox.enqueue(e)
        settle { r.requests.size == 1 && r.outbox.waiting.value == 1 }
        r.active = "http://b"
        settle { r.outbox.retryNow() }
        settle { r.outbox.waiting.value == 0 }
        repeat(200) { yield() }
        assertEquals(1, r.requests.size)
        assertEquals(listOf(e), r.shelf.take("http://a", 7L))
        assertTrue(r.shelf.take("http://b", 7L).isEmpty())
    }

    @Test(timeout = 30_000) fun withTheSameHouseActiveTheTryGoes() = runBlocking {
        val r = Rig(this)
        r.outbox.enqueue(r.waiting("id-1"))
        settle { r.requests.size == 1 && r.outbox.waiting.value == 1 }
        r.tick.send(Unit)
        settle { r.requests.size == 2 }
        assertEquals(listOf("id-1", "id-1"), r.requests.map { it.second })
        r.outbox.close()
    }

    @Test(timeout = 30_000) fun whatIsParkedForAHouseGoesWhenTheHouseIsGone() {
        val shelf = AwayUnsentShelf<AwayEntry>()
        fun e(id: String) = AwayEntry(LiveMessage("user", "x"), clientId = id, text = "x")
        shelf.park("http://a", 7L, listOf(e("1")))
        shelf.park("http://a", null, listOf(e("2")))
        shelf.park("http://b", 7L, listOf(e("3")))
        shelf.forget("http://a")
        assertTrue(shelf.take("http://a", 7L).isEmpty())
        assertTrue(shelf.take("http://a", null).isEmpty())
        assertEquals("another house keeps its own", 1, shelf.take("http://b", 7L).size)
    }

    @Test(timeout = 30_000) fun theAppsShelfIsEmptiedWhenAwayChatSaysAHouseIsGone() {
        awayUnsentShelf.park("http://gone", 1L, listOf(AwayEntry(LiveMessage("user", "x"), clientId = "1", text = "x")))
        awayUnsentShelf.park("http://kept", 1L, listOf(AwayEntry(LiveMessage("user", "x"), clientId = "2", text = "x")))
        AwayLinks.houseGone("http://gone")
        assertTrue(awayUnsentShelf.take("http://gone", 1L).isEmpty())
        assertEquals(1, awayUnsentShelf.take("http://kept", 1L).size)
    }

    @Test(timeout = 30_000) fun theEndsOfAnAwayHouseSayItIsGone() {
        val root = listOf(File("src/main/java"), File("app/src/main/java")).first { it.isDirectory }
        val prefs = File(root, "com/domovoi/app/data/Prefs.kt").readText()
        // forget the active server, forget a server, wipe an enrolment, forgetAway
        assertTrue(Regex("AwayLinks\\.houseGone\\(").findAll(prefs).count() >= 4)
        val app = File(root, "com/domovoi/app/AppContainer.kt").readText()
        // revoked empties the shelf; away_off and internet_off (the house turned chat off, maybe
        // for a while) do not: a house turned off and on again keeps the person's message.
        val line = app.lines().first { it.contains("AwayLinks.houseGone(server)") }
        assertTrue(line, line.contains("code == \"revoked\""))
        assertFalse(line, line.contains("away_off") || line.contains("internet_off"))
    }
}
