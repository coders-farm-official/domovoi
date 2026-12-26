package com.domovoi.app.calls

import com.domovoi.app.away.HouseReply
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.ReceiveChannel
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.net.InetAddress

/**
 * Phases C2/C2b/C3 (calls from away): the requests as the house's closed
 * schema takes them (domovoi/away/wire.py), the gate on away calling, the
 * candidate filter (domovoi/calls_away.py `usable_phone_candidates`), the
 * call packet framing (byte for byte the helper's, domovoi/fh_direct/src/
 * call.js `encode`, checked with node), the psk (HKDF as
 * `calls_away_media.call_psk`), and the ring-only link.
 */
class AwayCallsTest {
    private fun hex(b: ByteArray) = b.joinToString("") { "%02x".format(it) }
    private fun json(s: String) = Json.parseToJsonElement(s).jsonObject
    private val callId = CallProof.b64url(ByteArray(32) { (200 + it).toByte() })

    // ── The requests ────────────────────────────────────────────────────

    @Test fun theRequestsCarryExactlyTheKeysTheHouseTakes() {
        assertEquals(setOf("op"), AwayCallWire.listen().keys)
        assertEquals(setOf("op", "ring_only"), AwayCallWire.listen(ringOnly = true).keys)
        assertEquals(setOf("op", "call_id"), AwayCallWire.answer(callId).keys)
        assertEquals(setOf("op", "call_id"), AwayCallWire.hangup(callId).keys)
        assertEquals(setOf("op", "call_id", "reason"), AwayCallWire.decline(callId, busy = true).keys)
        assertEquals("busy", AwayCallWire.decline(callId, busy = true)["reason"]!!.jsonPrimitive.content)
        assertEquals(setOf("op", "room_id", "client_id"), AwayCallWire.start("kitchen", "0f0e0d0c-0b0a-4908-8706-050403020100").keys)
        assertEquals(setOf("op", "call_id", "connected", "step"), AwayCallWire.connected(callId, "punch").keys)
        assertEquals(setOf("op", "call_id", "connected", "reason"), AwayCallWire.failed(callId, "udp_blocked").keys)
    }

    @Test fun mediaCarriesThreeKeysAndAtMostSixteenCandidates() {
        val k = ByteArray(32) { 1 }
        val many = (1..20).map { Candidate(6, "ipv6", "2606:4700::$it", 6372) }
        val m = AwayCallWire.media(callId, k, k, k, many)
        assertEquals(setOf("op", "call_id", "pub", "token_half", "pq_half", "candidates"), m.keys)
        assertEquals(43, m["pub"]!!.jsonPrimitive.content.length)
        val cands = m["candidates"]!!.jsonArray
        assertEquals(16, cands.size)
        assertEquals(setOf("family", "kind", "address", "port"), cands[0].jsonObject.keys)
    }

    // ── The gate ────────────────────────────────────────────────────────

    @Test fun awayCallingShowsOnlyWithAudioCallsAndAnAppThatCarriesIt() {
        val yes = ListenAnswer.of(json("""{"calls":1,"audio":true,"ring_timeout_sec":30}"""))
        val noAudio = ListenAnswer.of(json("""{"calls":1,"audio":false,"ring_timeout_sec":30}"""))
        assertTrue(AwayCallGate.shown(yes, 1, phoneCarriesAudio = true))
        assertFalse(AwayCallGate.shown(noAudio, 1, true))
        assertFalse("the status document didn't say calls", AwayCallGate.shown(yes, null, true))
        assertFalse(AwayCallGate.shown(yes, 0, true))
        assertFalse("an older house: no listen answer", AwayCallGate.shown(null, 1, true))
        assertFalse("this build can't carry the audio", AwayCallGate.shown(yes, 1, DirectCallMedia.available))
    }

    // ── The listen's STUN list ──────────────────────────────────────────

    @Test fun aListenAnswerCarriesTheHousesStunList() {
        val a = ListenAnswer.of(
            json(
                """{"calls":1,"audio":true,"ring_timeout_sec":30,"outside_lookups":true,
                   "stun":[{"host":"stun.example.org","port":3478},{"host":"stun.example.net","port":19302}]}""",
            ),
        )
        assertEquals(listOf("stun.example.org" to 3478, "stun.example.net" to 19302), a.stun)
        assertEquals(true, a.outsideLookups)
        assertEquals(a.stun, a.stunServers)
        assertTrue("the gate reads the rest as before", AwayCallGate.shown(a, 1, phoneCarriesAudio = true))
    }

    @Test fun aListenThatAsksNoOutsideServersGivesNone() {
        val off = ListenAnswer.of(json("""{"calls":1,"audio":true,"ring_timeout_sec":30,"stun":[],"outside_lookups":false}"""))
        assertEquals(false, off.outsideLookups)
        assertEquals(emptyList<Pair<String, Int>>(), off.stunServers)
        // A list beside "false" is never asked.
        val contradictory = ListenAnswer.of(
            json("""{"calls":1,"audio":true,"stun":[{"host":"stun.example.org","port":3478}],"outside_lookups":false}"""),
        )
        assertEquals(emptyList<Pair<String, Int>>(), contradictory.stunServers)
    }

    @Test fun anOlderHousesListenSaysNothingAboutStun() {
        val old = ListenAnswer.of(json("""{"calls":1,"audio":true,"ring_timeout_sec":30}"""))
        assertEquals(ListenAnswer(1, true, 30), old)
        assertNull("call.media's list stands", old.stunServers)
        // "true" with no list is no list either.
        assertNull(ListenAnswer.of(json("""{"calls":1,"audio":true,"stun":[],"outside_lookups":true}""")).stunServers)
    }

    @Test fun outsideLookupsMustBeAJsonBoolean() {
        val listen = ListenAnswer.of(
            json("""{"calls":1,"audio":true,"stun":[{"host":"stun.example.org","port":3478}],"outside_lookups":"true"}"""),
        )
        assertNull(listen.outsideLookups)
        assertNull("said nothing: call.media's list stands", listen.stunServers)
        assertNull(ListenAnswer.of(json("""{"calls":1,"audio":true,"outside_lookups":1}""")).outsideLookups)
        val k = CallProof.b64url(ByteArray(32) { 1 })
        val media = MediaAnswer.of(
            json(
                """{"pub":"$k","token_half":"$k","pq_half":"$k","candidates":[],"step":"punch",
                   "stun":[{"host":"stun.example.org","port":3478}],"outside_lookups":"true"}""",
            ),
        )!!
        assertFalse(media.outsideLookups)
        assertEquals("a bad entry is skipped, the rest kept", listOf("stun.example.org" to 3478), media.stun)
    }

    @Test fun aStunListKeepsOnlyWellFormedServers() {
        val list = AwayCallWire.stunList(
            json(
                """{"stun":[{"host":"stun.example.org","port":3478},{"host":"","port":3478},
                   {"host":"stun.example.org","port":0},{"host":"stun.example.org","port":70000},
                   {"host":"stun.example.org","port":"3478"},{"host":5,"port":3478},"stun.example.net",
                   {"host":"stun.example.org","port":3478},{"host":" stun.example.net ","port":3479}]}""",
            ),
        )
        assertEquals(listOf("stun.example.org" to 3478, "stun.example.net" to 3479), list)
        assertEquals(emptyList<Pair<String, Int>>(), AwayCallWire.stunList(json("""{"stun":"stun.example.org"}""")))
        val many = (1..20).joinToString(",") { """{"host":"stun$it.example.org","port":3478}""" }
        assertEquals(AwayCallWire.MAX_STUN, AwayCallWire.stunList(json("""{"stun":[$many]}""")).size)
    }

    @Test fun futureProofOnlyWhenTheHouseSaysSo() {
        assertEquals("Future-proof", futureProofLabel(AwayCallEvent.Connected(true)))
        assertNull(futureProofLabel(AwayCallEvent.Connected(false)))
        assertNull(futureProofLabel(null))
        assertEquals(AwayCallEvent.Connected(false), AwayCallEvent.of(json("""{"type":"connected"}""")))
    }

    @Test fun everyErrorsDetailIsShownAsWritten() {
        assertEquals("Some words the house chose.", AwayCallText.forErr("no_direct_path", "Some words the house chose."))
        assertEquals(
            "This network doesn't give the phone an address the house can reach.",
            AwayCallText.forErr("no_direct_path", ""),
        )
        assertEquals("The call couldn't connect.", AwayCallText.forErr("something_new", " "))
    }

    // ── The candidate filter ────────────────────────────────────────────

    @Test fun onlyGloballyRoutableAddressesAreOffered() {
        fun g(a: String) = CallCandidates.globallyRoutable(InetAddress.getByName(a))
        listOf("8.8.8.8", "2606:4700::1", "2001:4860::8888", "1.1.1.1").forEach { assertTrue(it, g(it)) }
        listOf(
            "10.1.2.3", "172.16.0.1", "192.168.1.20", "100.64.1.1", "127.0.0.1", "169.254.1.1", "0.0.0.0",
            "192.0.2.5", "198.18.0.1", "203.0.113.9", "224.0.0.1", "240.0.0.1", "255.255.255.255",
            "fd00::1", "fe80::1", "::1", "::", "2001:db8::1", "2001:0:1::1", "2002:c0a8:101::1",
            "64:ff9b::a00:1", "64:ff9b:1::1", "ff02::1", "3fff::1",
        ).forEach { assertFalse(it, g(it)) }
    }

    @Test fun theFilterMirrorsTheHouses() {
        val kept = CallCandidates.usable(
            listOf(
                Candidate(6, "ipv6", "2606:4700::1", 6372),
                Candidate(6, "ipv6", "2606:4700:0::1", 6372), // the same one again
                Candidate(4, "stun", "8.8.8.8", 40000),
                Candidate(6, "stun", "8.8.8.8", 40000), // the wrong family
                Candidate(4, "lan", "192.168.1.30", 6372),
                Candidate(6, "ipv6", "::ffff:8.8.8.8", 6372), // IPv4-mapped
                Candidate(4, "stun", "8.8.4.4", 0), // no port
                Candidate(4, "bogus", "8.8.4.4", 1), // an unknown kind
                Candidate(4, "stun", "dns.example", 53), // never a name
            ),
        )
        assertEquals(
            listOf(Candidate(6, "ipv6", "2606:4700:0:0:0:0:0:1", 6372), Candidate(4, "stun", "8.8.8.8", 40000)),
            kept,
        )
        assertEquals(16, CallCandidates.usable((1..40).map { Candidate(4, "stun", "8.8.8.8", it) }).size)
    }

    // ── The packet framing ──────────────────────────────────────────────

    @Test fun packetsAreByteForByteTheHelpers() {
        // node -e "c=require('./src/call.js'); c.encode(...)" (fh_direct).
        assertEquals("010101020304a0b0c0d0fc01", hex(CallPacket.audio(0x01020304, 0xA0B0C0D0, byteArrayOf(0xFC.toByte(), 1)).encode()))
        assertEquals("01030000000700000000050100280050", hex(CallPacket.report(7, CallReport(5, 1, 40, 80)).encode()))
        assertEquals("0102ffffffff00000000", hex(CallPacket.keepalive(0xFFFFFFFFL).encode()))
        val back = CallPacket.parse(CallPacket.audio(0xFFFFFFFFL, 123, ByteArray(400) { 9 }).encode())!!
        assertEquals(0xFFFFFFFFL, back.seq)
        assertEquals(400, back.body.size)
        assertEquals(CallReport(5, 1, 40, 80), CallReport.of(CallPacket.parse(CallPacket.report(1, CallReport(5, 1, 40, 80)).encode())!!.body))
    }

    @Test fun badPacketsAreRefusedAsTheHelperRefusesThem() {
        assertNull("short", CallPacket.parse(ByteArray(9)))
        assertNull("cver", CallPacket.parse(byteArrayOf(2, 1, 0, 0, 0, 0, 0, 0, 0, 0, 1)))
        assertNull("an empty audio body", CallPacket.parse(byteArrayOf(1, 1, 0, 0, 0, 0, 0, 0, 0, 0)))
        assertNull("audio over 400", CallPacket.parse(byteArrayOf(1, 1, 0, 0, 0, 0, 0, 0, 0, 0) + ByteArray(401)))
        assertNull("a report of 5", CallPacket.parse(byteArrayOf(1, 3, 0, 0, 0, 0, 0, 0, 0, 0) + ByteArray(5)))
        assertNull("a keepalive with a body", CallPacket.parse(byteArrayOf(1, 2, 0, 0, 0, 0, 0, 0, 0, 0, 1)))
        assertNull("an unknown kind", CallPacket.parse(byteArrayOf(1, 9, 0, 0, 0, 0, 0, 0, 0, 0)))
        assertTrue(CallPacket.parse(CallPacket.bye(3).encode())!!.kind == CallPacket.BYE)
        // Out of range is clamped, as the helper clamps it.
        assertEquals("6400ffff0001", hex(CallReport(500, -3, 70000, 1).encode()))
    }

    @Test fun thePskAndAttemptIdAreTheHouses() {
        // calls_away_media.call_psk(bytes(range(200, 232)), bytes(range(32)), bytes(range(32, 64)))
        val psk = CallLinkKeys.psk(callId, ByteArray(32) { it.toByte() }, ByteArray(32) { (32 + it).toByte() })!!
        assertEquals("9bce990e07e7773132aa1936e944876a4c9acffa03a94c8f153534ddf961ce62", hex(psk))
        assertArrayEquals(ByteArray(16) { (200 + it).toByte() }, CallLinkKeys.attemptId(callId))
        assertNull(CallLinkKeys.psk("short", ByteArray(32), ByteArray(32)))
    }

    // ── The signalling over a link ──────────────────────────────────────

    /** A link whose replies the test scripts, recording what was asked. */
    private class FakeLink(private val script: (JsonObject) -> List<HouseReply>) : CallLink {
        val asked = mutableListOf<JsonObject>()
        var closed = false
        override suspend fun call(request: JsonObject): ReceiveChannel<HouseReply> {
            asked += request
            val ch = Channel<HouseReply>(Channel.UNLIMITED)
            script(request).forEach { ch.trySend(it) }
            ch.close()
            return ch
        }
        override val isOpen: Boolean get() = !closed
        override fun close() {
            closed = true
        }
    }

    private val ring = json("""{"type":"ring","call_id":"$callId","from":{"kind":"room","room_id":"kitchen","label":"Kitchen"},"ring_until":"x"}""")

    @Test fun aListenHearsRingsUntilItEndsAndNeverAnswers() = runBlocking {
        val link = FakeLink {
            listOf(
                HouseReply.Resp(json("""{"calls":1,"audio":true,"ring_timeout_sec":30}""")),
                HouseReply.Event(ring),
                HouseReply.Event(json("""{"type":"ring_cancel","call_id":"$callId","reason":"timeout"}""")),
                HouseReply.Event(json("""{"type":"listen_ended","reason":"replaced"}""")),
            )
        }
        val events = mutableListOf<AwayCallEvent>()
        var answer: ListenAnswer? = null
        val end = AwayCallClient { link }.listen(false, { answer = it; true }) { events += it }
        assertEquals(StreamEnd.Ended("replaced"), end)
        assertEquals(ListenAnswer(1, true, 30), answer)
        assertEquals("Kitchen is calling", (events[0] as AwayCallEvent.Rang).ring.title)
        assertEquals(AwayCallEvent.Cancelled(callId, "timeout"), events[1])
        assertEquals("only the listen was asked: no answer by itself", listOf("call.listen"), link.asked.map { it["op"]!!.jsonPrimitive.content })
    }

    @Test fun noDirectPathEndsWithThePlainDetail() = runBlocking {
        val link = FakeLink { listOf(HouseReply.Err("no_direct_path", "This network doesn't give the phone an address the house can reach.", null)) }
        val k = ByteArray(32)
        val end = AwayCallClient { link }.media(AwayCallWire.media(callId, k, k, k, emptyList()), { true }) {}
        assertEquals("This network doesn't give the phone an address the house can reach.", (end as StreamEnd.Refused).line)
    }

    @Test fun aMediaAnswerIsReadAndItsEventsFollow() = runBlocking {
        val key = CallProof.b64url(ByteArray(32) { 3 })
        val link = FakeLink {
            listOf(
                HouseReply.Resp(json("""{"pub":"$key","token_half":"$key","pq_half":"$key","candidates":[{"family":4,"kind":"stun","address":"8.8.8.8","port":6372}],
                    "stun":[{"host":"stun.example","port":3478}],"outside_lookups":true,"go_delay_ms":250,"step":"punch"}""")),
                HouseReply.Event(json("""{"type":"connected","future_proof":true}""")),
                HouseReply.Event(json("""{"type":"open","label":"Kitchen"}""")),
                HouseReply.Event(json("""{"type":"ended","reason":"ended"}""")),
            )
        }
        var media: MediaAnswer? = null
        val events = mutableListOf<AwayCallEvent>()
        val k = ByteArray(32)
        val end = AwayCallClient { link }.media(AwayCallWire.media(callId, k, k, k, emptyList()), { media = it; true }) { events += it }
        assertEquals(StreamEnd.Ended("ended"), end)
        assertEquals("punch", media!!.step)
        assertEquals(250L, media!!.goDelayMs)
        assertEquals(1, media!!.candidates.size)
        assertEquals(listOf(AwayCallEvent.Connected(true), AwayCallEvent.Open("Kitchen"), AwayCallEvent.Ended("ended")), events)
    }

    // ── The ring-only link (C2b) ────────────────────────────────────────

    @Test fun theRingOnlyLinksFirstRequestIsTheRingOnlyListen() = runBlocking {
        val opened = mutableListOf<FakeLink>()
        var rounds = 0
        lateinit var ringLink: AwayRingLink
        ringLink = AwayRingLink(
            open = {
                FakeLink {
                    rounds++
                    if (rounds == 1) {
                        listOf(HouseReply.Resp(json("""{"calls":1,"audio":true,"ring_timeout_sec":30}""")), HouseReply.Closed("max_age"))
                    } else {
                        ringLink.stop()
                        listOf(HouseReply.Resp(json("""{"calls":1,"audio":true,"ring_timeout_sec":30}""")), HouseReply.Closed(null))
                    }
                }.also { opened += it }
            },
            keep = { true }, onEvent = {}, inCall = { false }, sleep = { error("max_age reconnects at once, without waiting") },
        )
        withTimeout(5_000) { ringLink.run() }
        assertEquals("a fresh handshake after max_age", 2, opened.size)
        opened.forEach {
            assertEquals(AwayCallWire.listen(ringOnly = true), it.asked.first())
            assertTrue(it.closed)
        }
    }

    @Test fun ringOnlyPolicy() {
        assertEquals(AwayRingLink.Next.Reconnect(0), AwayRingLink.after(StreamEnd.Dropped("max_age"), 3))
        assertEquals(AwayRingLink.Next.Reconnect(5_000), AwayRingLink.after(StreamEnd.Dropped(null), 0))
        assertEquals(AwayRingLink.Next.Reconnect(300_000), AwayRingLink.after(StreamEnd.Ended("replaced"), 0))
        val refused = AwayRingLink.after(StreamEnd.Refused("not_allowed", "This connection can't do that.", null), 0)
        assertEquals(AwayRingLink.Next.Stop("This connection can't do that.", 600_000), refused)
        assertEquals(AwayRingLink.Next.Reconnect(60_000), AwayRingLink.after(StreamEnd.Refused("rate", "", 60), 0))
    }

    /** R8-ANDROID-CALLS-2, away side: no BYE or refusal from the wire latches the link off. */
    @Test fun noWordFromTheWireStopsTheRingOnlyLinkForGood() {
        val ends = listOf(
            StreamEnd.Dropped("revoked"), StreamEnd.Dropped("away_off"), StreamEnd.Dropped("anything"), StreamEnd.Dropped(null),
            StreamEnd.Ended("replaced"), StreamEnd.Ended("x"),
            StreamEnd.Refused("not_allowed", "No.", null), StreamEnd.Refused("unauthorized", "No.", null),
            StreamEnd.Refused("never-heard-of-it", "No.", null), StreamEnd.Refused("rate", "", null),
        )
        for (end in ends) when (val next = AwayRingLink.after(end, 0)) {
            is AwayRingLink.Next.Reconnect -> assertTrue("$end", next.afterMs >= 0)
            is AwayRingLink.Next.Stop -> assertTrue("$end must come back by itself", next.retryAfterMs >= 600_000)
        }
    }

    @Test fun aRefusedRingOnlyLinkSaysSoWaitsAndOpensAgain() = runBlocking {
        val said = mutableListOf<String>()
        val slept = mutableListOf<Long>()
        var opens = 0
        lateinit var rl: AwayRingLink
        rl = AwayRingLink(
            open = {
                opens++
                FakeLink {
                    if (opens == 1) listOf(HouseReply.Err("not_allowed", "No.", null))
                    else { rl.stop(); listOf(HouseReply.Resp(json("""{"calls":1,"audio":true,"ring_timeout_sec":30}""")), HouseReply.Closed(null)) }
                }
            },
            keep = { true }, onEvent = {}, inCall = { false },
            sleep = { slept += it }, say = { said += it },
        )
        withTimeout(5_000) { rl.run() }
        assertEquals(2, opens)
        assertEquals(listOf("No."), said)
        assertEquals(listOf(600_000L), slept)
    }

    /** R8-ANDROID-FIXES-4: "can't carry audio now" is said, then looked at again after the slow retry. */
    @Test fun aHouseThatCantCarryTheAudioIsSaidThenLookedAtAgainAfterTheSlowRetry() = runBlocking {
        val said = mutableListOf<String>()
        val slept = mutableListOf<Long>()
        val links = mutableListOf<FakeLink>()
        lateinit var rl: AwayRingLink
        rl = AwayRingLink(
            open = {
                val n = links.size + 1
                FakeLink {
                    if (n == 2) {
                        // The call helper is back: the second look carries audio.
                        rl.stop()
                        listOf(HouseReply.Resp(json("""{"calls":1,"audio":true,"ring_timeout_sec":30}""")), HouseReply.Closed(null))
                    } else listOf(HouseReply.Resp(json("""{"calls":1,"audio":false,"ring_timeout_sec":30}""")))
                }.also { links += it }
            },
            keep = { AwayCallGate.shown(it, 1, true) }, onEvent = {}, inCall = { false },
            sleep = { slept += it }, say = { said += it },
        )
        val line = withTimeout(5_000) { rl.run() }
        assertEquals("", line)
        assertEquals("opened again, not left off", 2, links.size)
        assertEquals(listOf("This house can't carry calls from away right now."), said)
        assertEquals(listOf(AwayRingLink.SLOW_RETRY_MS), slept)
        assertTrue(links.all { it.closed })
    }

    @Test fun aStopCutsAWaitBetweenTriesShort() = runBlocking {
        val waiting = kotlinx.coroutines.CompletableDeferred<Unit>()
        val rl = AwayRingLink(
            open = { FakeLink { listOf(HouseReply.Err("not_allowed", "No.", null)) } },
            keep = { true }, onEvent = {}, inCall = { false },
            sleep = { waiting.complete(Unit); kotlinx.coroutines.awaitCancellation() },
        )
        val run = async { rl.run() }
        withTimeout(5_000) { waiting.await() }
        rl.stop()
        assertEquals("", withTimeout(5_000) { run.await() })
    }

    @Test fun aLinkStoppedWhileItDialledAsksTheHouseNothing() = runBlocking {
        val link = FakeLink { emptyList() }
        lateinit var rl: AwayRingLink
        rl = AwayRingLink(open = { rl.stop(); link }, keep = { true }, onEvent = {}, inCall = { false })
        withTimeout(5_000) { rl.run() }
        assertTrue(link.asked.isEmpty())
        assertTrue(link.closed)
    }

    @Test fun standingDownForTheHomeLineSaysNothingAndAWakeEndsTheWait() = runBlocking {
        var homeListening = true
        var opens = 0
        val ends = mutableListOf<StreamEnd>()
        val waits = mutableListOf<Long>()
        val waiting = kotlinx.coroutines.channels.Channel<Unit>(kotlinx.coroutines.channels.Channel.UNLIMITED)
        lateinit var rl: AwayRingLink
        rl = AwayRingLink(
            open = {
                opens++
                if (homeListening) throw HomeLineStandDown()
                rl.stop()
                FakeLink { emptyList() }
            },
            keep = { true }, onEvent = {}, inCall = { false },
            sleep = { waits += it; waiting.send(Unit); kotlinx.coroutines.awaitCancellation() },
            onEnd = { ends += it },
        )
        val run = async { rl.run() }
        withTimeout(5_000) { waiting.receive() }
        // A network change while the home line still looks alive: down again.
        rl.wake()
        withTimeout(5_000) { waiting.receive() }
        homeListening = false
        rl.wake()
        withTimeout(5_000) { run.await() }
        assertEquals(3, opens)
        assertEquals("never a long back-off", listOf(AwayRingLink.STAND_DOWN_MS, AwayRingLink.STAND_DOWN_MS), waits)
        assertTrue("the house is never said unreachable for it", ends.isEmpty())
    }

    @Test fun aLinkClosedTwiceGivesItsHoldBackOnce() = runBlocking {
        var released = 0
        val inner = FakeLink { emptyList() }
        lateinit var rl: AwayRingLink
        val held = OnceCloseLink(inner) { released++ }
        rl = AwayRingLink(
            // run() closes it when the listen ends; asked again below.
            open = { held }, keep = { true }, onEvent = {}, inCall = { false },
            sleep = { rl.stop() },
        )
        assertNull(rl.lastLink)
        withTimeout(5_000) { rl.run() }
        held.close()
        assertEquals(1, released)
        assertTrue(inner.closed)
        assertNull("not listening now", rl.link)
        assertEquals("but its ring is still its own", held, rl.lastLink)
    }

    @Test fun aStopDuringACallWaitsForTheCallToEnd() = runBlocking {
        var inCall = true
        val link = FakeLink { emptyList() }
        val rl = AwayRingLink(open = { link }, keep = { true }, onEvent = {}, inCall = { inCall })
        // Not through run(): the stop itself.
        val field = AwayRingLink::class.java.getDeclaredField("current").apply { isAccessible = true }
        field.set(rl, link)
        rl.stop()
        assertFalse("never closed mid-call", link.closed)
        inCall = false
        rl.stop()
        assertTrue(link.closed)
    }

    /** The house's signed away status says `"calls": 1` while it can carry
     *  calls from away (domovoi/server_identity.py); the enrolment never does. */
    @Test fun theStatusDocumentsCallsIsRead() {
        val h = com.domovoi.app.away.SignedHouse()
        val base = h.doc(com.domovoi.app.away.AwaySigned.STATUS_KIND, "phone-1", "n", "t", "ch")
        fun verify(doc: JsonObject) = com.domovoi.app.away.AwaySigned.verify(
            h.signed(com.domovoi.app.away.AwaySigned.STATUS_CONTEXT, doc), com.domovoi.app.away.AwaySigned.STATUS_CONTEXT,
            com.domovoi.app.away.AwaySigned.STATUS_KIND, h.publicKey, "ch",
        ) as com.domovoi.app.away.AwaySigned.Verdict.Valid
        val withCalls = JsonObject(base + ("calls" to kotlinx.serialization.json.JsonPrimitive(1)))
        assertEquals(1, verify(withCalls).doc.calls)
        assertEquals(0, verify(base).doc.calls)
    }
}
