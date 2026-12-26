package com.domovoi.app.calls

import com.domovoi.app.away.HouseReply
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.ReceiveChannel
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.concurrent.CopyOnWriteArrayList

/**
 * The away-call engine against fakes of the native link and codec
 * ([DirectMediaProvider]), the house's away link ([CallLink]) and the
 * phone's audio ([CallAudioIo]): the requests in order, the media's keys
 * and candidates, the 20 ms audio both ways (timing, loss, FEC, concealment),
 * hang up, and every way a call ends.
 */
class AwayCallEngineTest {
    private fun json(s: String) = Json.parseToJsonElement(s).jsonObject
    private val callId = CallProof.b64url(ByteArray(32) { (40 + it).toByte() })
    private val housePq = ByteArray(32) { 9 }
    private fun b(n: Int) = CallProof.b64url(ByteArray(32) { n.toByte() })

    private val mediaResp = json(
        """{"pub":"${b(1)}","token_half":"${b(2)}","pq_half":"${CallProof.b64url(housePq)}",
           "candidates":[{"family":6,"kind":"ipv6","address":"2606:4700::20","port":6372}],
           "stun":[{"host":"stun.example.org","port":3478}],"outside_lookups":true,"go_delay_ms":0,"step":"punch"}""",
    )

    // ── Fakes ───────────────────────────────────────────────────────────

    /** The house over the away link. */
    inner class House {
        val sent = CopyOnWriteArrayList<JsonObject>()
        val media = Channel<HouseReply>(Channel.UNLIMITED)
        var startReply: HouseReply = HouseReply.Resp(json("""{"call_id":"$callId","state":"connecting"}"""))
        var answerReply: HouseReply = HouseReply.Resp(json("{}"))
        var mediaFirst: HouseReply = HouseReply.Resp(mediaResp)

        fun ops() = sent.map { it["op"]!!.jsonPrimitive.content }

        val link = object : CallLink {
            override suspend fun call(request: JsonObject): ReceiveChannel<HouseReply> {
                sent += request
                return when (request["op"]!!.jsonPrimitive.content) {
                    "call.start" -> one(startReply)
                    "call.answer" -> one(answerReply)
                    "call.media" -> media.also { it.trySend(mediaFirst) }
                    else -> one(HouseReply.Resp(json("{}")))
                }
            }

            override val isOpen = true
            override fun close() = Unit
        }

        fun event(s: String) {
            media.trySend(HouseReply.Event(json(s)))
        }

        private fun one(r: HouseReply) = Channel<HouseReply>(1).also {
            it.trySend(r)
            it.close()
        }
    }

    class FakeDirect : DirectLink {
        val sent = CopyOnWriteArrayList<ByteArray>()
        @Volatile var closed = false
        override fun send(message: ByteArray): Boolean = sent.add(message)
        override fun close() {
            closed = true
        }

        fun packets() = sent.mapNotNull { CallPacket.parse(it) }
    }

    class FakeAttempt : DirectAttempt {
        override val pub = ByteArray(32) { 3 }
        override val tokenHalf = ByteArray(32) { 4 }
        override val pqHalf = ByteArray(32) { 5 }
        override val localPort = 50_000
        override val candidates = listOf(Candidate(4, "cached", "203.0.113.9", 50_000), Candidate(4, "stun", "8.8.4.4", 50_001))
        @Volatile var params: DirectLinkParams? = null
        @Volatile var events: DirectLinkEvents? = null
        @Volatile var closed = false
        val direct = FakeDirect()
        override fun open(params: DirectLinkParams, events: DirectLinkEvents): DirectLink {
            this.params = params
            this.events = events
            return direct
        }

        override fun close() {
            closed = true
        }
    }

    /** Marks each frame so the tests can tell decode, FEC and concealment apart. */
    class FakeCodec : CallCodec {
        @Volatile var closed = false
        override fun encode(pcm: ShortArray): ByteArray? = if (pcm[0] == 0.toShort()) null else byteArrayOf(pcm[0].toByte(), 0x55)
        override fun decode(packet: ByteArray) = ShortArray(CallPacket.SAMPLES) { packet[0].toShort() }
        override fun decodeFec(next: ByteArray) = ShortArray(CallPacket.SAMPLES) { (1000 + next[0]).toShort() }
        override fun conceal() = ShortArray(CallPacket.SAMPLES) { (-1).toShort() }
        override fun close() {
            closed = true
        }
    }

    inner class Provider : DirectMediaProvider {
        val attempt = FakeAttempt()
        val codec = FakeCodec()
        var prepared = 0
        @Volatile var askedStun: List<Pair<String, Int>>? = null
        override fun prepare(stun: List<Pair<String, Int>>): DirectAttempt = attempt.also {
            prepared++
            askedStun = stun
        }
        override fun codec(): CallCodec = codec
    }

    class FakeAudio : CallAudioIo {
        @Volatile var onFrame: ((ShortArray) -> Unit)? = null
        val played = CopyOnWriteArrayList<Short>()
        @Volatile var speaker: Boolean? = null
        @Volatile var stops = 0
        var refuse: String? = null
        override fun start(onFrame: (ShortArray) -> Unit): String? {
            refuse?.let { return it }
            this.onFrame = onFrame
            return null
        }

        override fun play(pcm: ShortArray) {
            played += pcm[0]
        }

        override fun setSpeaker(on: Boolean) {
            speaker = on
        }

        override fun stop() {
            stops++
            onFrame = null
        }

        fun mic(marker: Int) = onFrame!!.invoke(ShortArray(CallPacket.SAMPLES) { marker.toShort() })
    }

    @Volatile private var clock = 1_000L
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val house = House()
    private val provider = Provider()
    private val audio = FakeAudio()
    private var hasProvider = true
    private var knownStun = listOf("stun.example.net" to 3478)
    private val remembered = CopyOnWriteArrayList<List<Pair<String, Int>>>()

    private fun engine(connectTimeoutMs: Long = 30_000, backstopMs: Long = 2_000) = AwayCallEngine(
        provider = { if (hasProvider) provider else null },
        audio = audio,
        scope = scope,
        now = { clock },
        ownCandidates = { port -> listOf(Candidate(4, "lan", "192.168.1.30", port), Candidate(6, "ipv6", "2606:4700::7", port)) },
        stunServers = { knownStun },
        rememberStun = { remembered += it },
        newClientId = { "0f0e0d0c-0b0a-4908-8706-050403020100" },
        pump = false,
        connectTimeoutMs = connectTimeoutMs,
        backstopMs = backstopMs,
        hangupWaitMs = 2_000,
    )

    @After fun tearDown() {
        scope.cancel()
    }

    private fun eventually(what: String, ms: Long = 3_000, cond: () -> Boolean) {
        val end = System.currentTimeMillis() + ms
        while (!cond()) {
            if (System.currentTimeMillis() > end) throw AssertionError("timed out waiting for: $what")
            Thread.sleep(2)
        }
    }

    /** A call to the kitchen, up to its link being up. */
    private fun connectedCall(e: AwayCallEngine = engine(), futureProof: Boolean = false): AwayCallEngine {
        assertTrue(e.call(house.link, "kitchen", "Kitchen"))
        eventually("the link opens") { provider.attempt.events != null }
        provider.attempt.events!!.connected("punch")
        eventually("call.result") { "call.result" in house.ops() }
        house.event("""{"type":"connected","future_proof":$futureProof}""")
        eventually("live") { e.state.value is AwayCallState.Live }
        return e
    }

    private fun audioPacket(seq: Long, frame: Int) =
        CallPacket.audio(seq, frame.toLong() * CallPacket.SAMPLES, byteArrayOf(frame.toByte(), 1)).encode()

    // ── Setting up ──────────────────────────────────────────────────────

    @Test fun aCallStartsThenSendsTheMediaWithOnlyGlobalCandidates() {
        val e = engine()
        assertTrue(e.call(house.link, "kitchen", "Kitchen"))
        eventually("the link opens") { provider.attempt.params != null }
        assertEquals(listOf("call.start", "call.media"), house.ops())
        assertEquals("kitchen", house.sent[0]["room_id"]!!.jsonPrimitive.content)
        val media = house.sent[1]
        assertEquals(callId, media["call_id"]!!.jsonPrimitive.content)
        assertEquals(CallProof.b64url(provider.attempt.pub), media["pub"]!!.jsonPrimitive.content)
        assertEquals(CallProof.b64url(provider.attempt.tokenHalf), media["token_half"]!!.jsonPrimitive.content)
        val addresses = media["candidates"]!!.jsonArray.map { it.jsonObject["address"]!!.jsonPrimitive.content }
        // The documentation range and the LAN address never go.
        assertEquals(listOf("8.8.4.4", "2606:4700:0:0:0:0:0:7"), addresses)
        assertEquals(AwayCallState.Connecting("Kitchen", AwayCallText.CONNECTING), e.state.value)
    }

    @Test fun stunServersFromAnEarlierAnswerAreAskedAndOnlyAllowedOnesKept() {
        engine().call(house.link, "kitchen", "Kitchen")
        eventually("the link opens") { provider.attempt.params != null }
        assertEquals(listOf("stun.example.net" to 3478), provider.askedStun)
        // This answer allows outside lookups: its list is kept for the next call.
        assertEquals(listOf(listOf("stun.example.org" to 3478)), remembered.toList())
    }

    // ── The listen's STUN list (kept for the call's own lookup) ─────────

    private fun listen(s: String) = ListenAnswer.of(json(s))

    /** The kept list as CallsController keeps it: the last one remembered. */
    private fun keepLikeTheApp() {
        remembered.lastOrNull()?.let { knownStun = it }
    }

    @Test fun aListensStunListIsKeptAndTheFirstCallAsksItOnItsOwnSocket() {
        knownStun = emptyList()
        val e = engine()
        e.listened(
            listen("""{"calls":1,"audio":true,"ring_timeout_sec":30,"outside_lookups":true,"stun":[{"host":"stun.example.com","port":3478}]}"""),
        )
        assertEquals(listOf(listOf("stun.example.com" to 3478)), remembered.toList())
        assertEquals("nothing is asked when the listen comes", 0, provider.prepared)
        keepLikeTheApp()
        e.call(house.link, "kitchen", "Kitchen")
        eventually("the link opens") { provider.attempt.params != null }
        // The call's own socket asks the listen's servers: its "stun"
        // candidate goes in the first call.media.
        assertEquals(listOf("stun.example.com" to 3478), provider.askedStun)
        val sent = house.sent.first { it["op"]!!.jsonPrimitive.content == "call.media" }["candidates"]!!.jsonArray
        assertTrue(sent.any { it.jsonObject["kind"]!!.jsonPrimitive.content == "stun" })
    }

    @Test fun aListenThatAsksNoOutsideServersClearsTheKeptList() {
        val e = engine()
        e.listened(listen("""{"calls":1,"audio":true,"ring_timeout_sec":30,"stun":[],"outside_lookups":false}"""))
        assertEquals(listOf(emptyList<Pair<String, Int>>()), remembered.toList())
        keepLikeTheApp()
        e.call(house.link, "kitchen", "Kitchen")
        eventually("the link opens") { provider.attempt.params != null }
        assertEquals(emptyList<Pair<String, Int>>(), provider.askedStun)
    }

    @Test fun anOlderHousesListenOrAnEmptyListKeepsCallMediasList() {
        val e = engine()
        // No STUN keys at all (a house from before), and "true" with no list.
        e.listened(listen("""{"calls":1,"audio":true,"ring_timeout_sec":30}"""))
        e.listened(listen("""{"calls":1,"audio":true,"ring_timeout_sec":30,"stun":[],"outside_lookups":true}"""))
        // A string is not a JSON boolean: said nothing.
        e.listened(listen("""{"calls":1,"audio":true,"stun":[{"host":"stun.example.com","port":3478}],"outside_lookups":"true"}"""))
        assertTrue(remembered.isEmpty())
        e.call(house.link, "kitchen", "Kitchen")
        eventually("the link opens") { provider.attempt.params != null }
        assertEquals("what an earlier call.media kept", listOf("stun.example.net" to 3478), provider.askedStun)
        // And call.media's own list still updates what is kept.
        assertEquals(listOf(listOf("stun.example.org" to 3478)), remembered.toList())
    }

    @Test fun anAnswerThatForbidsOutsideLookupsForgetsTheServers() {
        house.mediaFirst = HouseReply.Resp(
            json(mediaResp.toString().replace("\"outside_lookups\":true", "\"outside_lookups\":false")),
        )
        engine().call(house.link, "kitchen", "Kitchen")
        eventually("the link opens") { provider.attempt.params != null }
        assertEquals(listOf(emptyList<Pair<String, Int>>()), remembered.toList())
    }

    @Test fun thePqHalfIsTheNativeSides() {
        engine().call(house.link, "kitchen", "Kitchen")
        eventually("the link opens") { provider.attempt.params != null }
        assertEquals(CallProof.b64url(provider.attempt.pqHalf), house.sent[1]["pq_half"]!!.jsonPrimitive.content)
    }

    @Test fun theLinkGetsTheHousesHalfThePskAndTheAttemptId() {
        engine().call(house.link, "kitchen", "Kitchen")
        eventually("the link opens") { provider.attempt.params != null }
        val p = provider.attempt.params!!
        val phonePq = CallProof.unb64url(house.sent[1]["pq_half"]!!.jsonPrimitive.content, 32)!!
        assertArrayEquals(CallLinkKeys.psk(callId, phonePq, housePq), p.psk)
        assertArrayEquals(CallLinkKeys.attemptId(callId), p.attemptId)
        assertArrayEquals(ByteArray(32) { 1 }, p.housePub)
        assertArrayEquals(ByteArray(32) { 2 }, p.houseTokenHalf)
        assertEquals("punch", p.step)
        assertEquals(listOf("stun.example.org" to 3478), p.stun)
        assertEquals(1, p.houseCandidates.size)
    }

    @Test fun aConnectedLinkSaysSoAndStartsTheAudio() {
        val e = connectedCall()
        val result = house.sent.first { it["op"]!!.jsonPrimitive.content == "call.result" }
        assertEquals(true, result["connected"]!!.jsonPrimitive.booleanOrNull)
        assertEquals("punch", result["step"]!!.jsonPrimitive.content)
        assertTrue(audio.onFrame != null)
        assertEquals(false, audio.speaker)
        assertEquals(AwayCallState.Live("Kitchen", false, AwayCallText.waitingFor("Kitchen")), e.state.value)
        house.event("""{"type":"room_ringing","label":"Kitchen"}""")
        eventually("asking") { (e.state.value as AwayCallState.Live).line == "Asking Kitchen…" }
        house.event("""{"type":"open","label":"Kitchen"}""")
        eventually("open") { (e.state.value as AwayCallState.Live).line == null }
    }

    @Test fun futureProofOnlyWhenConnectedSaysIt() {
        val e = connectedCall(futureProof = true)
        assertEquals(true, (e.state.value as AwayCallState.Live).futureProof)
        assertEquals("Future-proof", AwayCallView.of(e.state.value, false, false)!!.label)
    }

    @Test fun noFutureProofLabelOtherwise() {
        val e = connectedCall(futureProof = false)
        assertNull(AwayCallView.of(e.state.value, false, false)!!.label)
    }

    // ── The audio ───────────────────────────────────────────────────────

    @Test fun eachMicFrameGoesAsOneAudioPacketOnTheAudioClock() {
        connectedCall()
        audio.mic(1)
        audio.mic(2)
        audio.mic(3)
        val sent = provider.attempt.direct.packets().filter { it.kind == CallPacket.AUDIO }
        assertEquals(listOf(0L, 1L, 2L), sent.map { it.seq })
        assertEquals(listOf(0L, 320L, 640L), sent.map { it.ts })
        assertEquals(listOf(1, 2, 3), sent.map { it.body[0].toInt() })
    }

    @Test fun aRefusedFrameAndMuteSendNothingButTheClockMoves() {
        val e = connectedCall()
        audio.mic(1)
        audio.mic(0) // the encoder refused it
        e.setMuted(true)
        audio.mic(5)
        e.setMuted(false)
        audio.mic(6)
        val sent = provider.attempt.direct.packets().filter { it.kind == CallPacket.AUDIO }
        assertEquals(listOf(1, 6), sent.map { it.body[0].toInt() })
        assertEquals(listOf(0L, 960L), sent.map { it.ts })
        assertEquals("seq counts messages, not frames", listOf(0L, 1L), sent.map { it.seq })
    }

    /** One 20 ms step: the packet for [frame] arrives (unless lost), then a tick. */
    private fun step(e: AwayCallEngine, frame: Int, lost: Boolean = false) {
        clock += CallPacket.FRAME_MS
        if (!lost) provider.attempt.events!!.message(audioPacket(frame.toLong(), frame))
        e.stepForTest()
    }

    @Test fun whatComesBackIsBufferedThenPlayedInOrder() {
        val e = connectedCall()
        step(e, 0)
        assertTrue("still filling", audio.played.isEmpty())
        for (f in 1..5) step(e, f)
        assertEquals(listOf<Short>(0, 1, 2, 3, 4), audio.played.toList())
    }

    @Test fun aLostPacketIsRecoveredFromTheNextPacketsFec() {
        val e = connectedCall()
        step(e, 0)
        step(e, 1)
        step(e, 2)
        step(e, 3, lost = true)
        step(e, 4)
        step(e, 5)
        assertEquals(listOf<Short>(0, 1, 2, 1004, 4), audio.played.toList())
        assertEquals(1, e.sessionForTest!!.counts.fec)
    }

    @Test fun aLostPacketWithNothingAfterItIsConcealedNeverSilence() {
        val e = connectedCall()
        step(e, 0)
        step(e, 1)
        step(e, 2)
        step(e, 3, lost = true)
        step(e, 4, lost = true)
        step(e, 5)
        step(e, 6)
        // 3: nothing after it yet but 5 -> Opus's concealment; 4: 5's FEC.
        assertEquals(listOf<Short>(0, 1, 2, -1, 1005), audio.played.toList())
        val c = e.sessionForTest!!.counts
        assertEquals(1, c.concealed)
        assertEquals(1, c.fec)
        assertEquals(0, c.silent)
    }

    @Test fun aLatePacketIsDroppedNotPlayedOutOfOrder() {
        val e = connectedCall()
        step(e, 0)
        step(e, 1)
        step(e, 2)
        step(e, 3, lost = true)
        step(e, 4)
        step(e, 5)
        provider.attempt.events!!.message(audioPacket(50, 3))
        step(e, 6)
        assertEquals(listOf<Short>(0, 1, 2, 1004, 4, 5), audio.played.toList())
        assertEquals(1, e.sessionForTest!!.jitter.counts.late)
    }

    @Test fun aRepeatIsDroppedAndNeverCounted() {
        val e = connectedCall()
        val p = audioPacket(0, 0)
        provider.attempt.events!!.message(p)
        provider.attempt.events!!.message(p)
        assertEquals(1, e.sessionForTest!!.jitter.counts.received)
    }

    @Test fun aKeepaliveEverySecondAndAReportEveryTwo() {
        val e = connectedCall()
        clock += 500
        e.stepForTest()
        clock += 500
        e.stepForTest()
        provider.attempt.events!!.message(audioPacket(0, 0)) // the far end is alive
        clock += 1_000
        e.stepForTest()
        val kinds = provider.attempt.direct.packets().map { it.kind }
        assertTrue("a keepalive after a quiet second", CallPacket.KEEPALIVE in kinds)
        assertTrue("a report after 2 s", CallPacket.REPORT in kinds)
    }

    // ── Ends ────────────────────────────────────────────────────────────

    @Test fun hangUpSaysByeTellsTheHouseAndStopsEverything() {
        val e = connectedCall()
        e.hangUp()
        assertEquals(AwayCallState.Ended("Call ended."), e.state.value)
        assertFalse(e.busy)
        assertEquals(CallPacket.BYE, provider.attempt.direct.packets().last().kind)
        assertTrue(provider.attempt.direct.closed)
        assertTrue(provider.attempt.closed)
        assertTrue(provider.codec.closed)
        assertEquals(1, audio.stops)
        eventually("call.hangup") { "call.hangup" in house.ops() }
        e.reset()
        assertEquals(AwayCallState.Idle, e.state.value)
    }

    @Test fun theHousesEndedEndsItWithItsReasonAndNoHangup() {
        val e = connectedCall()
        house.event("""{"type":"ended","reason":"declined"}""")
        eventually("ended") { e.state.value is AwayCallState.Ended }
        assertEquals(AwayCallState.Ended("The room said no."), e.state.value)
        Thread.sleep(50)
        assertFalse("call.hangup" in house.ops())
    }

    @Test fun anEndRemembersWhetherTheRoomWasInTheCall() {
        val e = connectedCall()
        e.hangUp()
        assertFalse("still waiting for the room", e.endedInCall)
        assertFalse(e.endedAnswered)
    }

    @Test fun anEndAfterTheRoomOpenedWasInACall() {
        val e = connectedCall()
        house.event("""{"type":"open","label":"Kitchen"}""")
        eventually("in the call") { (e.state.value as? AwayCallState.Live)?.line == null }
        e.hangUp()
        assertTrue(e.endedInCall)
    }

    @Test fun anEndWithNoReasonBeforeTheRoomAnsweredDidNotGoThrough() {
        val e = connectedCall()
        house.event("""{"type":"ended","reason":"ended"}""")
        eventually("ended") { e.state.value is AwayCallState.Ended }
        assertEquals(AwayCallState.Ended("The call couldn't connect."), e.state.value)
    }

    @Test fun anErrDetailIsShownAsWritten() {
        house.startReply = HouseReply.Err("room_offline", "The kitchen's speaker is unplugged.", null)
        val e = engine()
        e.call(house.link, "kitchen", "Kitchen")
        eventually("ended") { e.state.value is AwayCallState.Ended }
        assertEquals(AwayCallState.Ended("The kitchen's speaker is unplugged."), e.state.value)
        assertEquals(0, provider.prepared)
        assertEquals(listOf("call.start"), house.ops())
    }

    @Test fun anErrWithoutDetailUsesTheHousesWordsForTheCode() {
        house.answerReply = HouseReply.Err("already_answered", "", null)
        val e = engine()
        e.answer(house.link, Ring(callId, RingFrom("kitchen", "Kitchen"), null))
        eventually("ended") { e.state.value is AwayCallState.Ended }
        assertEquals(AwayCallState.Ended("Another phone answered."), e.state.value)
    }

    @Test fun aMediaRefusalIsShownAsWrittenAndTheCallLetGo() {
        house.mediaFirst = HouseReply.Err("no_direct_path", "This network doesn't give the phone an address the house can reach.", null)
        val e = engine()
        e.call(house.link, "kitchen", "Kitchen")
        eventually("ended") { e.state.value is AwayCallState.Ended }
        assertEquals("This network doesn't give the phone an address the house can reach.", (e.state.value as AwayCallState.Ended).line)
        assertTrue(provider.attempt.closed)
        eventually("call.hangup") { "call.hangup" in house.ops() }
    }

    @Test fun aLinkThatFailsSaysWhyThenHangsUp() {
        val e = engine()
        e.call(house.link, "kitchen", "Kitchen")
        eventually("the link opens") { provider.attempt.events != null }
        provider.attempt.events!!.failed("udp_blocked")
        assertEquals(AwayCallState.Ended("This network blocks the call's direct connection."), e.state.value)
        eventually("call.hangup") { "call.hangup" in house.ops() }
        val ops = house.ops()
        assertTrue(ops.indexOf("call.result") < ops.indexOf("call.hangup"))
        val result = house.sent.first { it["op"]!!.jsonPrimitive.content == "call.result" }
        assertEquals(false, result["connected"]!!.jsonPrimitive.booleanOrNull)
        assertEquals("udp_blocked", result["reason"]!!.jsonPrimitive.content)
        assertNull("the microphone never opened", audio.onFrame)
    }

    @Test fun aLinkThatNeverComesUpTimesOut() {
        val e = engine(connectTimeoutMs = 50, backstopMs = 0)
        e.call(house.link, "kitchen", "Kitchen")
        eventually("timed out") { e.state.value is AwayCallState.Ended }
        assertEquals(AwayCallState.Ended("The call couldn't connect in time."), e.state.value)
        eventually("call.result") { "call.result" in house.ops() }
        val result = house.sent.first { it["op"]!!.jsonPrimitive.content == "call.result" }
        assertEquals("timeout", result["reason"]!!.jsonPrimitive.content)
    }

    @Test fun anAnswerThatDoesntFitIsReportedAsFailed() {
        house.mediaFirst = HouseReply.Resp(json("""{"pub":"short","token_half":"${b(2)}","pq_half":"${b(3)}","step":"punch"}"""))
        val e = engine()
        e.call(house.link, "kitchen", "Kitchen")
        eventually("ended") { e.state.value is AwayCallState.Ended }
        assertEquals(AwayCallState.Ended(AwayCallText.COULDNT_CONNECT), e.state.value)
        eventually("call.hangup") { "call.hangup" in house.ops() }
        val result = house.sent.first { it["op"]!!.jsonPrimitive.content == "call.result" }
        assertEquals("failed", result["reason"]!!.jsonPrimitive.content)
    }

    @Test fun tenQuietSecondsEndItAsLinkLost() {
        val e = connectedCall()
        clock += CallPacket.LINK_LOST_MS
        e.stepForTest()
        assertEquals(AwayCallState.Ended("The connection to your house was lost."), e.state.value)
        eventually("call.hangup") { "call.hangup" in house.ops() }
    }

    @Test fun theFarEndsByeEndsItWithoutAHangup() {
        val e = connectedCall()
        provider.attempt.events!!.message(CallPacket.bye(0).encode())
        assertEquals(AwayCallState.Ended("Call ended."), e.state.value)
        Thread.sleep(50)
        assertFalse("call.hangup" in house.ops())
    }

    @Test fun fiftyBadMessagesEndItAsDamaged() {
        val e = connectedCall()
        repeat(CallPacket.BAD_MAX) { provider.attempt.events!!.message(byteArrayOf(7, 7, 7)) }
        assertEquals(AwayCallState.Ended("The call's connection was damaged, so it ended."), e.state.value)
    }

    @Test fun theLinkClosingMidCallEndsIt() {
        val e = connectedCall()
        provider.attempt.events!!.closed()
        assertEquals(AwayCallState.Ended("The connection to your house was lost."), e.state.value)
    }

    @Test fun theAwayLinkDroppingEndsIt() {
        val e = connectedCall()
        house.media.trySend(HouseReply.Closed(null))
        eventually("ended") { e.state.value is AwayCallState.Ended }
        assertEquals(AwayCallState.Ended("The connection to your house was lost."), e.state.value)
    }

    @Test fun aMicrophoneInUseEndsItWithThatLine() {
        audio.refuse = "The microphone is in use by the chat mic."
        val e = engine()
        e.call(house.link, "kitchen", "Kitchen")
        eventually("the link opens") { provider.attempt.events != null }
        provider.attempt.events!!.connected("dial")
        assertEquals(AwayCallState.Ended("The microphone is in use by the chat mic."), e.state.value)
    }

    @Test fun withoutTheNativeLibraryItEndsAsTheHouseWouldSay() {
        hasProvider = false
        val e = engine()
        e.call(house.link, "kitchen", "Kitchen")
        eventually("ended") { e.state.value is AwayCallState.Ended }
        assertEquals(AwayCallState.Ended("This house can't carry calls from away right now."), e.state.value)
    }

    @Test fun hangingUpWhileItStartsTellsTheHouseOnceItHasAnId() {
        val e = engine()
        e.call(house.link, "kitchen", "Kitchen")
        e.hangUp()
        assertEquals(AwayCallState.Ended("Call ended."), e.state.value)
        Thread.sleep(100)
        assertFalse("no media after a hang up", "call.media" in house.ops())
    }

    // ── Answering ───────────────────────────────────────────────────────

    @Test fun answeringARingFromAwayGoesStraightIntoTheCall() {
        val e = engine()
        val onDone = java.util.concurrent.atomic.AtomicInteger()
        assertTrue(e.answer(house.link, Ring(callId, RingFrom("kitchen", "Kitchen"), null)) { onDone.incrementAndGet() })
        eventually("the link opens") { provider.attempt.events != null }
        assertEquals(listOf("call.answer", "call.media"), house.ops())
        provider.attempt.events!!.connected("ipv6")
        house.event("""{"type":"connected","future_proof":false}""")
        eventually("live") { e.state.value is AwayCallState.Live }
        assertEquals(AwayCallState.Live("Kitchen", false, null), e.state.value)
        e.hangUp()
        eventually("done") { onDone.get() == 1 }
    }

    @Test fun oneCallAtATime() {
        val e = connectedCall()
        assertFalse(e.call(house.link, "office", "Office"))
        assertFalse(e.answer(house.link, Ring(callId, RingFrom("office", "Office"), null)))
        assertTrue(e.busy)
    }

    @Test fun theSpeakerSwitchReachesTheAudio() {
        val e = connectedCall()
        e.setSpeaker(true)
        assertEquals(true, audio.speaker)
        assertEquals("Speaker off", AwayCallView.of(e.state.value, false, e.speaker.value)!!.speakerLabel)
    }
}
