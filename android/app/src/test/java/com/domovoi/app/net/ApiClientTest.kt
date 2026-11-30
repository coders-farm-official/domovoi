package com.domovoi.app.net

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test
import java.io.IOException

/**
 * The JSON client's contract with the web backend, the same one
 * web/static/data.js keeps: non-2xx throws "{status} {reason}: {body}".
 */
class ApiClientTest {
    private lateinit var server: MockWebServer
    private lateinit var api: ApiClient

    @Before fun up() {
        server = MockWebServer().also { it.start() }
        api = ApiClient(baseUrlProvider = { server.url("/").toString().trimEnd('/') })
    }

    @After fun down() = server.shutdown()

    @Test fun absolute_prefixesRelativePathsOnly() {
        assertEquals("${api.baseUrl}/api/health", api.absolute("/api/health"))
        assertEquals("https://x.example/a.mp3", api.absolute("https://x.example/a.mp3"))
    }

    @Test fun answers_countsAnyHttpStatusEvenARefusal() = runBlocking {
        // An unpaired phone: the server is there, it just says no.
        server.enqueue(MockResponse().setResponseCode(403))
        assertTrue(api.answers())
        assertEquals("/api/health", server.takeRequest().path)
        server.enqueue(MockResponse().setBody("{}"))
        assertTrue(api.answers())
    }

    @Test fun answers_isFalseOnlyWhenNothingAnswers() = runBlocking {
        server.shutdown()
        assertFalse(api.answers())
        assertFalse(ApiClient(baseUrlProvider = { "" }).answers())
    }

    @Test fun get_parsesJson() = runBlocking {
        server.enqueue(MockResponse().setBody("""{"ok":true,"bot_name":"domovoi"}"""))
        val el = api.get("/api/health")
        assertEquals("domovoi", el.jsonObject["bot_name"]!!.jsonPrimitive.content)
        val req = server.takeRequest()
        assertEquals("GET", req.method)
        assertEquals("/api/health", req.path)
    }

    @Test fun aRefusalKeepsItsWholeBodyAndThePartTheServerNamed() = runBlocking {
        // The core names what failed in `failed` (2026-10-01); a long
        // detail before it must not cut it off, as the message's 200
        // characters would.
        val body = """{"detail":"${"x".repeat(300)}","failed":"music_player"}"""
        server.enqueue(MockResponse().setResponseCode(502).setBody(body))
        try {
            api.post("/api/music/play-tracks")
            fail("a 502 was not an error")
        } catch (e: ApiException) {
            assertEquals(502, e.status)
            assertEquals(body, e.body)
            assertEquals("music_player", e.failedPart)
            assertFalse(e.message!!.contains("music_player"))
        }
    }

    @Test fun emptyBodyIsJsonNull() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(204))
        assertEquals(JsonNull, api.delete("/api/things/1"))
        assertEquals("DELETE", server.takeRequest().method)
    }

    @Test fun post_sendsJsonBodyAndDefaultsToEmptyObject() = runBlocking {
        server.enqueue(MockResponse().setBody("{}"))
        server.enqueue(MockResponse().setBody("{}"))
        api.post("/api/a", buildJsonObject { put("room_id", "kitchen") })
        val r1 = server.takeRequest()
        assertEquals("POST", r1.method)
        assertTrue(r1.getHeader("Content-Type")!!.startsWith("application/json"))
        assertEquals("""{"room_id":"kitchen"}""", r1.body.readUtf8())
        api.post("/api/b")
        assertEquals("{}", server.takeRequest().body.readUtf8())
    }

    @Test fun non2xx_throwsApiExceptionWithStatusReasonAndBody() = runBlocking {
        server.enqueue(
            MockResponse().setResponseCode(502).setStatus("HTTP/1.1 502 Bad Gateway")
                .setBody("""{"detail":"core unreachable"}"""),
        )
        try {
            api.get("/api/rooms")
            fail("expected ApiException")
        } catch (e: ApiException) {
            assertEquals(502, e.status)
            assertEquals("""502 Bad Gateway: {"detail":"core unreachable"}""", e.message)
        }
    }

    @Test fun errorBodyIsTruncatedTo200Chars() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(500).setBody("x".repeat(1000)))
        try {
            api.get("/boom")
            fail("expected ApiException")
        } catch (e: ApiException) {
            assertEquals("500 Server Error: " + "x".repeat(200), e.message)
        }
    }

    // ---- failureText (F-A001) ----------------------------------------------

    @Test fun failureText_reportsTheServerErrorNotOffline() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(500).setBody("""{"detail":"boom"}"""))
        try {
            api.post("/api/podcasts/poll")
            fail("expected ApiException")
        } catch (e: ApiException) {
            val msg = failureText("Poll", e)
            // core-0090: the house's sentence as sent, never the status or body.
            assertEquals("boom", msg)
            assertFalse(msg.contains("offline"))
        }
    }

    @Test fun failureText_blamesTheConnectionOnlyForTransportFailures() {
        assertEquals(
            "Poll failed (offline?)",
            failureText("Poll", IOException("Failed to connect to /10.0.0.9:6370")),
        )
    }

    /**
     * A request this app decided not to send is not an outage.
     *
     * Both of these are IOExceptions so that every caller's existing failure
     * path applies, and that put them in the "(offline?)" branch, where the
     * phone blamed the network for its own decision — a control saying
     * something untrue. Each now says what actually happened.
     */
    @Test fun failureText_doesNotBlameTheNetworkForOurOwnRefusals() {
        val throttled = failureText("Poll", TokenThrottledException(60_000))
        assertFalse(throttled.contains("offline"))
        assertEquals("Poll failed: Domovoi asked this phone to wait 60 s before it tries "
                     + "the household token again", throttled)

        val unproven = failureText(
            "Poll",
            ServerIdentityException("server identity unproven: 10.0.0.9:6369 offered no identity "
                                    + "(this phone pinned SHA256:aaa)"),
        )
        assertFalse(unproven.contains("offline"))
        assertTrue(unproven.contains("server identity unproven"))
    }

    // ---- F-A009: subscribe / discover / news mutations use the same shape ----

    @Test fun failureText_namesTheServerReasonForSubscribeAndFeedFailures() = runBlocking {
        server.enqueue(
            MockResponse().setResponseCode(422).setStatus("HTTP/1.1 422 Unprocessable Entity")
                .setBody("""{"detail":"not a feed"}"""),
        )
        try {
            api.post("/api/podcasts/subscriptions")
            fail("expected ApiException")
        } catch (e: ApiException) {
            // POD-09 / NEWS-08: the server's own detail, and since core-0090
            // only that (no "422 Unprocessable Entity: {…}").
            assertEquals("not a feed", failureText("Subscribe", e))
            assertEquals("not a feed", failureText("add feed", e))
        }
    }

    @Test fun failureText_discoveryBlamesTheConnectionOnlyWhenTheRequestNeverArrived() {
        assertEquals("Discovery failed (offline?)", failureText("Discovery", IOException("timeout")))
        // A body that isn't the house's JSON sentence is never shown.
        assertEquals(
            "Discovery failed. Try again.",
            failureText("Discovery", ApiException(502, "502 Bad Gateway: upstream lookup failed")),
        )
    }

    /** core-0090/0091: the owner's toast read 'play failed: 404 Not Found:
     *  {"detail":"MPD couldn't find track…'. Only the detail sentence shows,
     *  whatever shape it comes in; the framework's own reason never does. */
    @Test fun houseErrorTextShowsOnlyTheHousesSentence() {
        fun err(status: Int, reason: String, body: String) =
            ApiException(status, apiErrorMessage(status, reason, body), body = body)
        val sentence = "The music player in the garage didn't answer. Try again in a minute."
        assertEquals(sentence, houseErrorText(err(502, "Bad Gateway", """{"detail":"$sentence"}"""), "fallback"))
        assertEquals(sentence, failureText("play", err(502, "Bad Gateway", """{"detail":"$sentence"}""")))
        // A coded detail ({code, message}: listen along) and a room-queue one ({error: {message}}).
        assertEquals("Nothing is playing in Kitchen.",
            houseErrorText(err(409, "Conflict", """{"detail":{"code":"nothing_playing","message":"Nothing is playing in Kitchen."}}"""), "x"))
        assertEquals("nothing_playing",
            houseErrorCode(err(409, "Conflict", """{"detail":{"code":"nothing_playing","message":"Nothing is playing in Kitchen."}}""")))
        assertEquals("That song is gone.",
            houseErrorText(err(404, "Not Found", """{"detail":{"error":{"code":"gone","message":"That song is gone."}}}"""), "x"))
        // No words of the house's: the plain fallback, never "404 Not Found".
        for (e in listOf(
            err(404, "Not Found", """{"detail":"Not Found"}"""),
            err(500, "Internal Server Error", "<html>oops</html>"),
            err(422, "Unprocessable Entity", """{"detail":[{"loc":["body"],"msg":"field required"}]}"""),
            err(503, "Service Unavailable", ""),
        )) {
            assertEquals(playFailedText("garage"), houseErrorText(e, playFailedText("garage")))
            val t = failureText("play", e)
            assertEquals("play failed. Try again.", t)
            assertFalse(t, t.contains("40") || t.contains("50") || t.contains("{"))
        }
        assertEquals("Couldn't play that in garage.", playFailedText("garage"))
        assertEquals("Couldn't play that here. Try again.", playFailedText(null))
        assertNull(houseErrorCode(IOException("reset")))
    }

    /** 1.5.0: a failed "Play on…"/cast/play-in-room shows the house's
     *  detail only when it is one of its own plain sentences. */
    @Test fun plainHouseDetailLetsOnlyPlainSentencesThrough() {
        val fallback = "The house couldn't play it there. Try again."
        assertEquals(fallback, HOUSE_PLAY_FALLBACK)
        assertEquals("Nothing is playing in Kitchen.", plainHouseDetail("Nothing is playing in Kitchen."))
        assertEquals("The garage speaker is off.", plainHouseDetail("  The garage speaker is off. "))
        for (technical in listOf(
            "MPD error: No such song",
            "ConnectionRefusedError: [Errno 111] Connection refused",
            "error: timeout",
            "Error: timeout",
            "KeyError: 'room_id'",
            "java.io.IOException: closed",
            "Traceback (most recent call last):",
            "mpd didn't answer",
            "[Errno 111] Connection refused",
            "play failed: ERROR: bad track",
            "errno 2 from the player",
            "MPDerror: x",
        )) assertEquals(technical, fallback, plainHouseDetail(technical))
        assertEquals(fallback, plainHouseDetail(null))
        assertEquals(fallback, plainHouseDetail(""))
        assertEquals(fallback, plainHouseDetail("   "))
        // A plain sentence that merely says "error" is not technical.
        assertEquals("There was an error in the room. Try again.", plainHouseDetail("There was an error in the room. Try again."))
    }

    @Test fun housePlayErrorTextFiltersTheHousesDetail() {
        fun err(status: Int, reason: String, body: String) =
            ApiException(status, apiErrorMessage(status, reason, body), body = body)
        assertEquals("Nothing is playing in Kitchen.",
            housePlayErrorText(err(409, "Conflict", """{"detail":"Nothing is playing in Kitchen."}"""), "kitchen"))
        assertEquals(HOUSE_PLAY_FALLBACK,
            housePlayErrorText(err(502, "Bad Gateway", """{"detail":"MPD error: No such song"}"""), "kitchen"))
        assertEquals(HOUSE_PLAY_FALLBACK,
            housePlayErrorText(err(502, "Bad Gateway", """{"detail":{"code":"x","message":"ConnectionRefusedError: [Errno 111]"}}"""), "kitchen"))
        // No sentence from the house: the plain line naming the room, as before.
        assertEquals("Couldn't play that in kitchen.", housePlayErrorText(err(500, "Internal Server Error", "oops"), "kitchen"))
    }

    @Test fun failureText_fallsBackWhenThereIsNoMessage() {
        assertEquals("Poll failed. Try again.", failureText("Poll", ApiException(502, "")))
        assertEquals(
            "Poll failed: IllegalStateException",
            failureText("Poll", IllegalStateException()),
        )
    }

    @Test fun noServerConfigured_failsBeforeAnyRequest() = runBlocking {
        val blank = ApiClient(baseUrlProvider = { "" })
        try {
            blank.get("/api/health")
            fail("expected IOException")
        } catch (e: IOException) {
            assertEquals("no server configured", e.message)
        }
        assertEquals(0, server.requestCount)
    }
}
