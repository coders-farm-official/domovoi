package com.domovoi.app.alerts

import com.domovoi.app.net.ApiClient
import com.domovoi.app.player.ServerScope
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/** Announcements held for a call: kept, asked about, and said when lost. */
class HeldAnnouncementsTest {
    private lateinit var server: MockWebServer
    private var saved: String? = null
    private var clock = 1_000_000L
    private val here = ServerScope("http://house:6369", null)
    private val there = ServerScope("http://other:6369", null)
    private val unsaid = "Your announcement for the kitchen wasn't said: the call ran too long."

    private fun held() = HeldAnnouncements({ saved }, { saved = it }, { clock })

    @Before fun up() {
        server = MockWebServer().also { it.start() }
    }

    @After fun down() {
        server.shutdown()
    }

    private fun answer(vararg states: Pair<String, String>) = states.joinToString(",", "{\"announcements\":[", "]}") {
        val notice = if (it.second == "not_said") "\"$unsaid\"" else "null"
        "{\"ref\":\"${it.first}\",\"room_id\":\"kitchen\",\"state\":\"${it.second}\",\"notice\":$notice}"
    }

    @Test fun aLineNeverSaidStaysInTheServersWordsUntilDismissed() = runBlocking {
        val h = held()
        h.add(here, listOf("a", "b", "c", "d"))
        val url = server.url("/").toString().trimEnd('/')
        val api = ApiClient({ url }, { null })
        server.enqueue(MockResponse().setBody(answer("a" to "waiting", "b" to "said", "c" to "not_said", "d" to "unknown")))
        h.poll(api, url, here)
        assertEquals("/api/satellites/announcements/held?ref=a&ref=b&ref=c&ref=d", server.takeRequest().path)
        assertEquals(listOf("a"), h.waiting(here))
        assertEquals(unsaid, h.notice(h.lines.value, here)?.notice)
        assertNull(h.notice(h.lines.value, there))
        // Kept across the app closing.
        assertEquals(unsaid, held().let { it.notice(it.lines.value, here)?.notice })
        h.dismiss("c")
        assertNull(h.notice(h.lines.value, here))
    }

    @Test fun aFailedAskKeepsTheRef() = runBlocking {
        val h = held()
        h.add(here, listOf("a"))
        val url = server.url("/").toString().trimEnd('/')
        server.enqueue(MockResponse().setResponseCode(503))
        h.poll(ApiClient({ url }, { null }), url, here)
        assertEquals(listOf("a"), h.waiting(here))
    }

    @Test fun anotherHousesRefsAreNotAskedAbout() {
        val h = held()
        h.add(here, listOf("a"))
        assertEquals(emptyList<String>(), h.waiting(there))
        assertFalse(h.keepAsking(there))
    }

    @Test fun askingIsBoundedAndARefLastsADay() {
        val h = held()
        h.add(here, listOf("a"))
        clock += HeldAnnouncements.ASK_FOR_MS - 1
        assertTrue(h.keepAsking(here))
        clock += 1
        assertFalse(h.keepAsking(here))
        assertEquals(listOf("a"), h.waiting(here))
        clock += HeldAnnouncements.KEEP_MS
        assertEquals(emptyList<String>(), h.waiting(here))
    }

    @Test fun onlySoManyAreKeptAndNoneFromAnOlderServer() {
        val h = held()
        h.add(here, emptyList())
        assertNull(saved)
        h.add(here, (1..50).map { "r$it" })
        assertEquals(HeldAnnouncements.MAX_LINES, h.waiting(here).size)
        assertEquals("r50", h.waiting(here).last())
    }

    /** A shared tablet: the next person isn't told about the last one's. */
    @Test fun aNoticeIsForThePersonWhoSentTheAnnouncement() {
        val h = held()
        h.add(here, listOf("a"), owner = 3)
        h.apply(listOf(HeldAnswer("a", "not_said", unsaid)))
        assertNull(h.notice(h.lines.value, here, 4))
        assertNull(h.notice(h.lines.value, here, null))
        assertEquals(unsaid, h.notice(h.lines.value, here, 3)?.notice)
        assertEquals(unsaid, held().let { it.notice(it.lines.value, here, 3)?.notice })
    }

    /** The form the app of 1.6.1's line saved: no owner at all. */
    @Test fun aNoticeSavedBeforeOwnersIsShownToWhoeverHasThePhoneNow() {
        val house = ServerScope("http://192.168.1.20:6369", null)
        val old = """[{"ref":"r1","address":"http://192.168.1.20:6369","sentAt":1,"notice":"wasn't said"}]"""
        var kept = old
        val before = HeldAnnouncements({ kept }, { kept = it })
        assertEquals("without the step it never shows", null, before.notice(before.lines.value, house, 7L))
        val upgraded = HeldAnnouncements({ kept }, { kept = it }, fromBeforeOwners = true)
        assertEquals("r1", upgraded.notice(upgraded.lines.value, house, 7L)?.ref)
        // Kept that way: the next start needs no step.
        val after = HeldAnnouncements({ kept }, { kept = it })
        assertEquals("r1", after.notice(after.lines.value, house, 7L)?.ref)
    }
}
