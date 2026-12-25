package com.domovoi.app.ui.screens.friendhouses

import com.domovoi.app.friendhouses.FhCheckResult
import com.domovoi.app.friendhouses.FhFriend
import com.domovoi.app.friendhouses.FhFriends
import com.domovoi.app.friendhouses.FriendHousesAdminApi
import com.domovoi.app.friendhouses.FriendHousesApi
import com.domovoi.app.friendhouses.fhProblem
import com.domovoi.app.net.AdminSession
import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.ApiException
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.Collections

/** Close friends on the phone: grouping, the full rule, the words, the
 *  409 sentence, the cap, the one-time note, the check flow, admin gating. */
class FriendHousesCloseTest {

    private val house = "ab".repeat(32)
    private fun f(id: String, close: Boolean, online: Boolean? = false, seen: String? = null) =
        FhFriend(id = id, name = id.uppercase(), house = house, close = close, online = online, lastSeenAt = seen)

    private fun roster(
        friends: List<FhFriend>, max: Int? = 8, count: Int? = friends.size, friendMax: Int? = 150, note: Boolean = false,
    ) = FhFriends(friends = friends, closeMax = max, friendCount = count, friendMax = friendMax, closeNote = note)

    // ---- grouping and ordering ----

    @Test fun friendsSplitIntoCloseAndOthersKeepingServerOrder() {
        val g = fhFriendGroups(roster(listOf(f("a", false), f("b", true), f("c", false), f("d", true))))
        assertTrue(g.enabled)
        assertEquals(listOf("b", "d"), g.close.map { it.id })
        assertEquals(listOf("a", "c"), g.others.map { it.id })
        assertEquals("Close friends (2 of 8)", g.header)
        assertEquals("Friends", FhCloseWords.FRIENDS)
        assertFalse(g.full)
        assertNull(g.fullLine)
    }

    @Test fun theHeaderUsesTheServersMaximum() {
        val g = fhFriendGroups(roster(listOf(f("a", true)), max = 5))
        assertEquals("Close friends (1 of 5)", g.header)
        assertEquals("Up to 5 close friends", FhCloseWords.full(5))
    }

    @Test fun anOlderHouseHasNoGroupsAndNoToggle() {
        for (max in listOf<Int?>(null, 0)) {
            val fr = listOf(f("a", true), f("b", false))
            val g = fhFriendGroups(roster(fr, max = max))
            assertFalse(g.enabled)
            assertNull(g.header)
            assertTrue(g.close.isEmpty())
            assertEquals(listOf("a", "b"), g.others.map { it.id })
            assertFalse(fr.any { g.canToggle(it) })
            assertFalse(fhShowCloseNote(roster(fr, max = max, note = true), adminControls = true))
            assertFalse(fhCanCheck(fr[1], g, FhCheck.Idle))
        }
    }

    // ---- the full group ----

    @Test fun aFullGroupHidesMakeCloseButKeepsNotCloseAndSaysSo() {
        val close = (1..8).map { f("c$it", true) }
        val other = f("o", false)
        val g = fhFriendGroups(roster(close + other))
        assertTrue(g.full)
        assertEquals("Up to 8 close friends", g.fullLine)
        assertFalse(g.canToggle(other))
        assertTrue(g.canToggle(close[0]))
        assertEquals("Make close friend", FhCloseWords.MAKE_CLOSE)
        assertEquals("Not a close friend", FhCloseWords.NOT_CLOSE)
        // One short of full: still offered.
        val g7 = fhFriendGroups(roster(close.take(7) + other))
        assertFalse(g7.full)
        assertTrue(g7.canToggle(other))
    }

    // ---- 409, the cap ----

    private fun conflict(detail: String) =
        ApiException(409, "409 Conflict: x", body = """{"detail":"$detail"}""")

    @Test fun aConflictShowsTheServersSentenceAsIs() {
        val d = "You can have up to 8 close friends. Remove one first."
        assertEquals(d, fhProblem("close friend", conflict(d)))
        val cap = "This house has reached 42 friends, its limit. Remove a friend to add another, or change the limit in Settings."
        assertEquals(cap, fhProblem("accept", conflict(cap)))
        // A 409 with no sentence: the usual line.
        assertEquals("accept failed. Try again.", fhProblem("accept", ApiException(409, "409 Conflict", body = "")))
    }

    @Test fun theCapSentenceReplacesTheAddControls() {
        val fr = listOf(f("a", false))
        assertTrue(fhFriendsFull(roster(fr, count = 150)))
        assertTrue(fhFriendsFull(roster(fr, count = 151)))
        assertFalse(fhFriendsFull(roster(fr, count = 149)))
        assertFalse(fhFriendsFull(roster(fr, friendMax = null)))
        assertFalse(fhFriendsFull(roster(fr, count = null)))
    }

    // What GET /api/friend-houses/friends sends, read as the app reads it.
    private fun words(extra: String): String {
        reply("GET /api/friend-houses/friends", """{"friends":[],"friend_count":42,"friend_max":42$extra}""")
        val r = runBlocking { FriendHousesApi(ApiClient({ base })).roster() }
        assertTrue(fhFriendsFull(r))
        return fhFriendsFullWords(r)
    }

    private val oldWords = "This house has reached its limit of friends. Remove a friend to add another."

    @Test fun aFullHouseSaysTheServersSentence() {
        val d = "This house has reached 42 friends, its limit. Remove a friend to add another, or change the limit in Settings."
        assertEquals(d, words(""","friend_full_words":"$d""""))
    }

    @Test fun anOlderHouseGetsASentenceThatPromisesNoNumberOrSetting() {
        assertEquals(oldWords, words(""))
        assertEquals(oldWords, words(""","friend_full_words":null"""))
    }

    @Test fun anOddSentenceFallsBackAndNeverFailsTheRead() {
        for (odd in listOf("\"\"", "\"   \"", "7", "true", "[\"a\"]", "{\"a\":1}", "\"two\\nlines\"", "\"${"x".repeat(301)}\"")) {
            assertEquals(odd, oldWords, words(""","friend_full_words":$odd"""))
        }
        assertEquals("x".repeat(300), words(""","friend_full_words":"${"x".repeat(300)}""""))
    }

    // ---- the note ----

    @Test fun theNoteShowsOnlyToAnAdminWhenTheServerSaysSo() {
        val fr = listOf(f("a", true))
        assertTrue(fhShowCloseNote(roster(fr, note = true), adminControls = true))
        assertFalse(fhShowCloseNote(roster(fr, note = true), adminControls = false))
        assertFalse(fhShowCloseNote(roster(fr, note = false), adminControls = true))
        assertEquals(
            "Domovoi now keeps an eye on up to 8 close friends: the ones you heard from most recently. You can change them.",
            FhCloseWords.note(8),
        )
        assertEquals("Got it", FhCloseWords.GOT_IT)
    }

    // ---- admin gating ----

    @Test fun controlsAreForAnAdminAndNeverOnASharedScreen() {
        assertFalse(fhAdminControls(AdminSession.State.SignedOut, shared = false))
        assertFalse(fhAdminControls(AdminSession.State.SignedOut, shared = true))
        val signedIn = AdminSession.State.SignedIn("http://x", null)
        val kept = AdminSession.State.Kept("http://x", 1L)
        assertTrue(fhAdminControls(signedIn, shared = false))
        assertTrue(fhAdminControls(kept, shared = false))
        assertFalse(fhAdminControls(signedIn, shared = true))
    }

    // ---- the check flow ----

    @Test fun presenceLineWhileCheckingAndAfter() {
        val fr = f("a", false, online = false, seen = null)
        assertEquals("Not reached yet", fhPresenceLine(fr, FhCheck.Idle))
        assertEquals("Checking…", fhPresenceLine(fr, FhCheck.Checking))
        assertEquals("Online", fhPresenceLine(fr, FhCheck.Done(FhCheckResult(online = true, lastSeenAt = null, checked = true))))
        assertNull(fhPresenceLine(f("o", false, online = null), FhCheck.Idle))
        val g = fhFriendGroups(roster(listOf(fr)))
        assertTrue(fhCanCheck(fr, g, FhCheck.Idle))
        assertFalse(fhCanCheck(fr, g, FhCheck.Checking))
        assertFalse(fhCanCheck(f("c", true), g, FhCheck.Idle))
    }

    private lateinit var mock: MockWebServer
    private val seen = Collections.synchronizedList(mutableListOf<RecordedRequest>())
    private val answers = HashMap<String, MockResponse>()

    @Before fun setUp() {
        mock = MockWebServer()
        mock.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                seen += request
                return answers["${request.method} ${request.path}"] ?: MockResponse().setResponseCode(404).setBody("""{"detail":"Not Found"}""")
            }
        }
        mock.start()
    }

    @After fun tearDown() = mock.shutdown()

    private fun reply(key: String, body: String, code: Int = 200) {
        answers[key] = MockResponse().setResponseCode(code).setBody(body).setHeader("Content-Type", "application/json")
    }

    private val base get() = mock.url("").toString().trimEnd('/')

    @Test fun theCheckFlowRunsThroughCheckingToTheResult() = runBlocking {
        reply("POST /api/friend-houses/friends/f1/check", """{"online":false,"last_seen_at":"2020-01-01T00:00:00+00:00","checked":true}""")
        val api = FriendHousesApi(ApiClient({ base }))
        val states = mutableListOf<FhCheck>()
        val out = fhRunCheck(api, "f1") { states += it }
        assertEquals(FhCheck.Checking, states.first())
        val done = states.last() as FhCheck.Done
        assertTrue(done.result.checked)
        assertTrue((out as FhCheckOutcome.Found).result.checked)
        assertEquals("POST", seen.single().method)
        assertTrue(fhPresenceLine(f("f1", false), done)!!.startsWith("Last seen"))
    }

    @Test fun insideTheWindowTheAnswerIsTheCurrentViewWithNoDial() = runBlocking {
        reply("POST /api/friend-houses/friends/f1/check", """{"online":true,"last_seen_at":null,"checked":false}""")
        val api = FriendHousesApi(ApiClient({ base }))
        val states = mutableListOf<FhCheck>()
        val out = fhRunCheck(api, "f1") { states += it } as FhCheckOutcome.Found
        assertFalse(out.result.checked)
        assertEquals("Online", fhPresenceLine(f("f1", false), states.last()))
    }

    @Test fun aFailedCheckGoesBackToIdleWithASentence() = runBlocking {
        reply("POST /api/friend-houses/friends/f1/check", """{"detail":"Not Found"}""", 404)
        val api = FriendHousesApi(ApiClient({ base }))
        val states = mutableListOf<FhCheck>()
        val out = fhRunCheck(api, "f1") { states += it }
        assertTrue(out is FhCheckOutcome.Problem)
        assertEquals(FhCheck.Idle, states.last())
    }

    // ---- the routes ----

    @Test fun theCloseRoutesCarryTheBearerAndBody() = runBlocking {
        reply("PUT /api/friend-houses/friends/f1/close", """{"ok":true,"close":true}""")
        reply("POST /api/friend-houses/close-note/dismiss", """{"ok":true}""")
        val api = FriendHousesAdminApi(ApiClient({ base }))
        val h = mapOf("Authorization" to "Bearer ${"a".repeat(64)}")
        assertTrue(api.setClose("f1", true, h, base))
        api.dismissCloseNote(h, base)
        assertEquals(listOf("PUT", "POST"), seen.map { it.method })
        assertEquals("""{"close":true}""", seen[0].body.readUtf8())
        assertTrue(seen.all { it.getHeader("Authorization") == h["Authorization"] })
    }

    @Test fun aFullCloseGroupAnswers409WithItsSentence() = runBlocking {
        val d = "You can have up to 8 close friends. Remove one first."
        reply("PUT /api/friend-houses/friends/f1/close", """{"detail":"$d"}""", 409)
        val api = FriendHousesAdminApi(ApiClient({ base }))
        try {
            api.setClose("f1", true, emptyMap(), base)
            org.junit.Assert.fail("expected 409")
        } catch (e: ApiException) {
            assertEquals(d, fhProblem("close friend", e))
        }
    }
}
