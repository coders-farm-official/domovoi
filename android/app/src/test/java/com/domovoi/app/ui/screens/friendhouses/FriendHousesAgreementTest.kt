package com.domovoi.app.ui.screens.friendhouses

import com.domovoi.app.friendhouses.FH_NOTICE_MAX
import com.domovoi.app.friendhouses.FhBlockResult
import com.domovoi.app.friendhouses.FhFriends
import com.domovoi.app.friendhouses.FhRequest
import com.domovoi.app.friendhouses.FhRequests
import com.domovoi.app.friendhouses.FhStatus
import com.domovoi.app.friendhouses.FriendHousesAdminApi
import com.domovoi.app.friendhouses.fhNotice
import com.domovoi.app.friendhouses.fhNotices
import com.domovoi.app.friendhouses.fhServerLine
import com.domovoi.app.friendhouses.fhTrue
import com.domovoi.app.friendhouses.fhUnfriendedKey
import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.ApiException
import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.net.ServerChangedException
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
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test
import java.util.Collections

/** Friendships both houses agree on: the newer server's fields (all of them
 *  absent on an older one), the block, and the dismissible notices. */
class FriendHousesAgreementTest {

    private val house = "ab".repeat(32)
    private val odd = listOf("null", "false", "\"true\"", "1", "{}", "[true]")

    private fun request(extra: String = ""): FhRequest = DomovoiJson.decodeFromString(
        FhRequests.serializer(),
        """{"requests":[{"id":"r1","direction":"in","state":"waiting","their_name":"The Smiths"$extra}]}""",
    ).requests.single()

    private fun friends(extra: String = ""): FhFriends =
        DomovoiJson.decodeFromString(FhFriends.serializer(), """{"friends":[{"id":"f1","name":"Gran"$extra}]}""")

    private fun status(extra: String): FhStatus =
        DomovoiJson.decodeFromString(FhStatus.serializer(), """{"status":"on"$extra}""")

    // ---- the flags -----------------------------------------------------------

    @Test fun anOlderHouseSendsNoneOfItAndNothingChanges() {
        val r = request()
        assertFalse(fhTrue(r.again))
        assertFalse(fhTrue(r.unconfirmed))
        assertEquals("The Smiths won’t become a friend of this house.", FhAdminWords.declineBody(r))
        assertFalse(fhCanAccept(full = true, r))
        assertTrue(fhCanAccept(full = false, r))
        assertFalse(fhTrue(friends().friends.single().unconfirmed))
        assertEquals("Gran is blocked", FhAdminWords.blocked("Gran", moving = false))
    }

    @Test fun onlyTheJsonTrueCountsAndAnOddValueNeverFailsTheRead() {
        for (v in odd) {
            val r = request(""","again":$v,"unconfirmed":$v""")
            assertFalse(v, fhTrue(r.again))
            assertFalse(v, fhTrue(r.unconfirmed))
            assertFalse(v, fhTrue(friends(""","unconfirmed":$v""").friends.single().unconfirmed))
        }
        assertTrue(fhTrue(request(""","again":true""").again))
        assertTrue(fhTrue(friends(""","unconfirmed":true""").friends.single().unconfirmed))
    }

    @Test fun aFriendAskingAgainSaysSoAndCanBeAcceptedEvenWhenFull() {
        assertEquals(
            "They’re already in your friends, but their house doesn’t have the friendship yet. Accept to complete it.",
            FhAdminWords.AGAIN,
        )
        assertTrue(fhCanAccept(full = true, request(""","again":true""")))
    }

    @Test fun decliningAnUnconfirmedOneSaysTheyAreRemoved() {
        assertEquals(
            "The Smiths is also removed from your friends: their house doesn’t have the friendship.",
            FhAdminWords.declineBody(request(""","unconfirmed":true""")),
        )
        val hostile = FhRequest(theirName = "A\u0007\n" + "x".repeat(200))
        val body = FhAdminWords.declineBody(hostile)
        assertTrue(body, body.none { it.isISOControl() })
        assertTrue(body, body.length < 130)
        assertTrue(FhAdminWords.declineBody(FhRequest(theirName = " \n ")).startsWith("This house "))
    }

    @Test fun anOutgoingRequestShowsWhyUntilTheyAccept() {
        fun out(state: String, error: String?) = fhOutgoingError(FhRequest(direction = "out", state = state, lastError = error))
        assertEquals("no answer", out("unsent", "no answer"))
        assertEquals("no answer", out("sent", "no answer"))
        assertNull(out("sent", null))
        assertNull(out("sent", " "))
        assertNull(out("accepted", "no answer"))
    }

    @Test fun aBlockStillCleaningUpSaysSo() {
        assertEquals("Gran is blocked · cleanup is still running", FhAdminWords.blocked("Gran", false, finishing = true))
        assertEquals(
            "Gran is blocked · cleanup is still running · this house is moving to a new private address",
            FhAdminWords.blocked("Gran", true, finishing = true),
        )
    }

    // ---- notices -------------------------------------------------------------

    @Test fun theNewestOfTheListIsShownAndAnOlderHousesSingleNoticeStillIs() {
        val one = """{"kind":"invite_closed","text":"A friend file was closed.","at":"2026-12-20T10:00:00+00:00"}"""
        val two = """{"kind":"unfriended","text":"The Smiths removed you as a friend.","at":"2026-12-19T10:00:00+00:00"}"""
        val both = status(""","notices":[$one,$two],"notice":$one""")
        assertEquals("A friend file was closed.", fhNotice(both)?.text)
        assertEquals(2, fhNotices(both).size)
        // The removal is found under a newer notice, so the friends are read again.
        assertEquals("2026-12-19T10:00:00+00:00|The Smiths removed you as a friend.", fhUnfriendedKey(both))
        // Older house: only `notice`.
        assertEquals(listOf("A friend file was closed."), fhNotices(status(""","notice":$one""")).map { it.text })
        assertTrue(fhNotices(status("")).isEmpty())
        assertNull(fhUnfriendedKey(status("")))
        assertTrue(fhNotices(status(""","notices":[],"notice":null""")).isEmpty())
    }

    @Test fun oddNoticesAreSkippedOrFallBack() {
        val good = """{"kind":"k","text":"Fine."}"""
        for (bad in listOf("null", "\"x\"", "{}", "7", "[1,null,\"a\",{}]", """[{"text":5},{"text":"  "}]""")) {
            assertEquals(bad, listOf("Fine."), fhNotices(status(""","notices":$bad,"notice":$good""")).map { it.text })
            assertTrue(bad, fhNotices(status(""","notices":$bad""")).isEmpty())
        }
    }

    @Test fun noticeWordsAreOnePlainCappedLine() {
        val n = fhNotice(status(""","notices":[{"text":" a\u0000b\nc ${"z".repeat(2000)}"}]"""))!!
        assertEquals(FH_NOTICE_MAX, n.text.length)
        assertTrue(n.text.startsWith("a b c z"))
        assertTrue(n.text.none { it.isISOControl() })
        // Never half a surrogate pair.
        assertEquals("ab", fhServerLine("ab\uD83D\uDE00", 3))
    }

    // ---- the routes ----------------------------------------------------------

    private lateinit var mock: MockWebServer
    private val seen = Collections.synchronizedList(mutableListOf<Pair<RecordedRequest, String>>())
    private var blockAnswer = """{"blocked":true,"new_address":false,"messages_deleted":0}"""
    private var dismissCode = 200

    @Before fun setUp() {
        mock = MockWebServer()
        mock.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                seen += request to request.body.readUtf8()
                return when (request.method to request.path) {
                    "POST" to "/api/friend-houses/friends/f1/block" -> MockResponse().setBody(blockAnswer)
                    "DELETE" to "/api/friend-houses/notice" ->
                        MockResponse().setResponseCode(dismissCode).setBody("""{"detail":"no"}""")
                    else -> MockResponse().setResponseCode(404)
                }
            }
        }
        mock.start()
    }

    @After fun tearDown() = mock.shutdown()

    private fun base() = mock.url("").toString().trimEnd('/')
    private fun admin() = FriendHousesAdminApi(ApiClient({ base() }))
    private val bearer = mapOf("Authorization" to "Bearer ${"a".repeat(64)}")

    @Test fun blockSendsTheHouseKeyBesideWhatItSentBefore() = runBlocking {
        assertEquals(FhBlockResult(false, false), admin().block("f1", true, false, bearer, base(), house = house))
        assertEquals("""{"keep_messages":true,"new_address":false,"house":"$house"}""", seen.last().second)
        // Not a house key: left out.
        admin().block("f1", true, true, bearer, base(), house = "../x")
        assertEquals("""{"keep_messages":true,"new_address":true}""", seen.last().second)
        blockAnswer = """{"blocked":true,"new_address":true,"finishing":true}"""
        assertEquals(FhBlockResult(true, true), admin().block("f1", true, true, bearer, base(), house = house))
        blockAnswer = """{"blocked":true,"new_address":"true","finishing":{}}"""
        assertEquals(FhBlockResult(false, false), admin().block("f1", true, true, bearer, base()))
    }

    @Test fun dismissDeletesAllAndARefusalIsNotSuccess() = runBlocking {
        admin().dismissNotices(bearer, base())
        assertEquals("DELETE", seen.last().first.method)
        assertEquals(bearer["Authorization"], seen.last().first.getHeader("Authorization"))
        dismissCode = 403
        try {
            admin().dismissNotices(bearer, base())
            fail("a 403 is not dismissed")
        } catch (e: ApiException) {
            assertEquals(403, e.status)
        }
    }

    @Test fun aTapForOneHouseIsNeverSentToAnother() = runBlocking {
        val send = fhOnServer("http://192.168.1.20:6369") { h, srv -> admin().dismissNotices(h, srv); "sent" }
        try {
            send(bearer, base())
            fail("another house")
        } catch (e: ServerChangedException) {
            assertTrue(seen.isEmpty())
        }
        assertEquals("sent", fhOnServer(base() + "/") { h, srv -> admin().dismissNotices(h, srv); "sent" }(bearer, base()))
        assertEquals(1, seen.size)
    }
}
