package com.domovoi.app.roommode

import kotlinx.serialization.builtins.serializer
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * The room phone against docs/uml/satellite-fixtures.json, the file the
 * core's tests (domovoi/tests/test_satellite_supports.py) and the Pi's
 * (satellite/tests/test_protocol_fixtures.py) read: its hello is the
 * fixture's `android_room` hello, it declares only abilities the core knows,
 * and it understands every frame the core may send a device that declared
 * what it declares.
 */
class RoomProtocolTest {
    private val fixtures: JsonObject by lazy {
        val path = System.getProperty("domovoi.satellite.fixtures")
            ?: File(System.getProperty("domovoi.repo.dir") ?: "../..", "docs/uml/satellite-fixtures.json").path
        Json.parseToJsonElement(File(path).readText()) as JsonObject
    }
    private val device get() = fixtures["devices"]!!.jsonObject["android_room"]!!.jsonObject

    @Test
    fun theHelloIsTheFixturesAndroidRoomHello() {
        val want = device["hello"]!!.jsonObject
        val ours = RoomProtocol.hello(
            roomId = want["room_id"]!!.jsonPrimitive.content,
            wakeWord = want["wake_word"]!!.jsonPrimitive.content,
            pairingToken = want["pairing_token"]!!.jsonPrimitive.content,
            approvalCode = want["approval_code"]!!.jsonPrimitive.content,
            echoCanceller = true,
            // 1.4.0: what it loaded, and how many it can run (a 64-bit phone with memory to spare).
            wakeWords = want["wake_words"]!!.jsonArray.map { it.jsonPrimitive.content },
            wakeWordsMax = WakeWords.limitFor(is64Bit = true, totalRamBytes = 6L shl 30),
        )
        // 1.5.0: the phone also names itself, the path's id (the fixture's
        // hello carries it, as the iPhone's does).
        // The fixture's device is a phone from before claims; `room_turns`
        // says what a claiming one adds, at the end of `supports`.
        val adds = fixtures["room_turns"]!!.jsonObject["hello_supports_adds"]!!.jsonPrimitive.content
        // ...and `mic_state`, which the fixture's older phone didn't have.
        val claiming = JsonObject(
            want + ("supports" to JsonArray(want["supports"]!!.jsonArray + JsonPrimitive(adds) + JsonPrimitive("mic_state"))),
        )
        assertEquals(claiming, ours)
        assertEquals(want["room_id"], want["satellite_id"])
        assertFalse("requested_room" in ours)
        assertEquals(listOf("hey_jarvis"), want["wake_words"]!!.jsonArray.map { it.jsonPrimitive.content })
        assertEquals(5, want["wake_words_max"]!!.jsonPrimitive.content.toInt())
        assertEquals(RoomProtocol.BOARD, device["expect"]!!.jsonObject["board"]!!.jsonPrimitive.content)
    }

    @Test
    fun withoutAnEchoCancellerThereIsNoFullDuplexAndNeverChatMode() {
        val supports = RoomProtocol.supports(echoCanceller = false)
        assertFalse("full_duplex" in supports)
        assertFalse("chat_mode" in RoomProtocol.supports(echoCanceller = true))
        // `mic_state` joins the shared fixture with the server's side of it.
        val known = fixtures["abilities"]!!.jsonObject.keys + "mic_state"
        for (name in RoomProtocol.supports(true)) assertTrue("$name is not an ability the core knows", name in known)
    }

    @Test
    fun everyFrameTheCoreMaySendIsHandled() {
        val expect = device["expect"]!!.jsonObject
        val frames = fixtures["always_sent"]!!.jsonArray.map { it.jsonPrimitive.content } +
            expect["frames_sent"]!!.jsonArray.map { it.jsonPrimitive.content }
        for (frame in frames) {
            // "announcement" is a response_start out of turn, not a frame type.
            val type = if (frame == "announcement") "response_start" else frame
            val parsed = RoomProtocol.parse(buildJsonObject { put("type", type) }.toString())
            assertFalse("$type is sent to this device and not handled", parsed is RoomProtocol.ServerFrame.Other)
        }
        // And nothing is declared that brings a frame this client ignores.
        // (The claim frames are the fixture device's "never" only because it
        // does not claim: this phone does, and reads them.)
        val claimFrames = fixtures["frame_gates"]!!.jsonObject.filterValues { gate ->
            gate.jsonArray.any { it.jsonPrimitive.content == WakeClaim.ABILITY }
        }.keys
        assertEquals(setOf("wake_grant", "capture_keep"), claimFrames)
        for (frame in claimFrames) {
            assertFalse(frame, RoomProtocol.parse(buildJsonObject { put("type", frame) }.toString()) is RoomProtocol.ServerFrame.Other)
        }
        for (frame in expect["frames_never"]!!.jsonArray.map { it.jsonPrimitive.content } - claimFrames) {
            assertTrue(frame, RoomProtocol.parse(buildJsonObject { put("type", frame) }.toString()) is RoomProtocol.ServerFrame.Other)
        }
    }

    @Test
    fun muteIsSaidOnlyToAHouseThatListsIt() {
        assertEquals("""{"type":"mic_state","muted":true}""", RoomProtocol.micState(true).toString())
        assertEquals("""{"type":"mic_state","muted":false}""", RoomProtocol.micState(false).toString())
        assertFalse(RoomProtocol.maySend(RoomProtocol.micState(true), emptySet()))
        assertFalse(RoomProtocol.maySend(RoomProtocol.micState(true), setOf("health", "capture_cancel")))
        assertTrue(RoomProtocol.maySend(RoomProtocol.micState(true), setOf("mic_state")))
        assertTrue("mic_state" in RoomProtocol.supports(echoCanceller = false))
    }

    @Test
    fun theReadyFeaturesGateTheNewMessageTypes() {
        val ready = RoomProtocol.parse(device["ready"]!!.toString()) as RoomProtocol.ServerFrame.Ready
        assertEquals(setOf("speech_pause", "end_capture", "music_failed", "health", "log_push", "problem_report", "hang_up_while_opening", "reply_beat", "room_display"), ready.features)
        val pause = buildJsonObject { put("type", "speech_pause") }
        assertTrue(RoomProtocol.maySend(pause, ready.features))
        assertFalse(RoomProtocol.maySend(pause, emptySet()))
        assertFalse(RoomProtocol.maySend(buildJsonObject { put("type", "health") }, setOf("speech_pause")))
        assertTrue(RoomProtocol.maySend(buildJsonObject { put("type", "utterance_end") }, emptySet()))
        // The room display's controls go only to a core that sends the display.
        val control = RoomDisplayFeed.control(RoomControl.Music(Transport.PAUSE))
        assertTrue(RoomProtocol.maySend(control, ready.features))
        assertFalse(RoomProtocol.maySend(control, ready.features - "room_display"))
    }

    @Test
    fun theRoomDisplayIsDeclaredAndItsFrameGated() {
        assertTrue("room_display" in RoomProtocol.supports(echoCanceller = true))
        assertTrue("every phone shows the display", "room_display" in RoomProtocol.supports(echoCanceller = false))
        val gate = fixtures["frame_gates"]!!.jsonObject["room_display"]!!.jsonArray.map { it.jsonPrimitive.content }
        assertEquals(listOf("room_display"), gate)
        assertTrue(RoomProtocol.parse("""{"type":"room_display"}""") is RoomProtocol.ServerFrame.Display)
    }

    @Test
    fun serverFramesParse() {
        assertEquals(
            RoomProtocol.ServerFrame.Error("awaiting_approval", "waiting for approval on the dashboard", "305117"),
            RoomProtocol.parse("""{"type":"error","reason":"awaiting_approval","message":"waiting for approval on the dashboard","code":"305117"}"""),
        )
        assertEquals(RoomProtocol.ServerFrame.ResponseStart("Hi", 22050), RoomProtocol.parse("""{"type":"response_start","text":"Hi","audio_sample_rate":22050}"""))
        assertEquals(RoomProtocol.ServerFrame.ResponseEnd(false, true), RoomProtocol.parse("""{"type":"response_end","interrupted":false,"expect_followup":true}"""))
        assertEquals(RoomProtocol.ServerFrame.EndCapture(7), RoomProtocol.parse("""{"type":"end_capture","utt":7}"""))
        assertEquals(RoomProtocol.ServerFrame.SetVolume(100), RoomProtocol.parse("""{"type":"set_volume","level":140}"""))
        assertEquals(RoomProtocol.ServerFrame.SetWakeWord("hey_house", 0.6), RoomProtocol.parse("""{"type":"set_wake_word","slug":"hey_house","threshold":0.6}"""))
        assertEquals(RoomProtocol.ServerFrame.DropinStart("office", "Office", 16000, true), RoomProtocol.parse("""{"type":"dropin_start","peer_room":"office","peer_label":"Office","audio_sample_rate":16000,"full_duplex":true}"""))
        assertTrue(RoomProtocol.parse("not json") is RoomProtocol.ServerFrame.Other)
        assertTrue(RoomProtocol.parse("""{"type":"chat_start"}""") is RoomProtocol.ServerFrame.Other)
    }

    @Test
    fun theRoomsVoiceIsTheServersToChoose() {
        // The phone keeps no voice choice: "voice" is not declared, so the
        // server keeps the room's and says it in `ready` / `sounds_changed`.
        assertFalse("voice" in RoomProtocol.supports(echoCanceller = true))
        val ready = RoomProtocol.parse(device["ready"]!!.toString()) as RoomProtocol.ServerFrame.Ready
        assertEquals(null, ready.roomVoice)
        val ryan = RoomProtocol.parse("""{"type":"ready","features":[],"room_voice":"Ryan"}""") as RoomProtocol.ServerFrame.Ready
        assertEquals("Ryan", ryan.roomVoice)
        assertEquals(null, (RoomProtocol.parse("""{"type":"ready","room_voice":"  "}""") as RoomProtocol.ServerFrame.Ready).roomVoice)
        // sounds_changed: with the key it names the voice (null: the
        // server's own); an older core's bare frame keeps the voice it had.
        assertEquals(RoomProtocol.ServerFrame.SoundsChanged("Ryan", true), RoomProtocol.parse("""{"type":"sounds_changed","room_voice":"Ryan"}"""))
        assertEquals(RoomProtocol.ServerFrame.SoundsChanged(null, true), RoomProtocol.parse("""{"type":"sounds_changed","room_voice":null}"""))
        assertEquals(RoomProtocol.ServerFrame.SoundsChanged(null, false), RoomProtocol.parse("""{"type":"sounds_changed"}"""))
    }

    @Test
    fun onlyAnHttpUrlIsAStream() {
        assertTrue(RoomProtocol.isStreamUrl("http://192.168.1.30:8051/stream.mp3"))
        assertFalse(RoomProtocol.isStreamUrl("-w /sdcard/x"))
        assertFalse(RoomProtocol.isStreamUrl("file:///etc/passwd"))
        assertFalse(RoomProtocol.isStreamUrl("http://h/a b"))
        assertFalse(RoomProtocol.isStreamUrl(null))
    }

    @Test
    fun theStreamUrlFollowsTheCoreUrl() {
        assertEquals("ws://192.168.1.30:6370/v1/stream/kitchen", RoomProtocol.streamUrl("http://192.168.1.30:6370", "kitchen"))
        assertEquals("wss://h:6370/v1/stream/a", RoomProtocol.streamUrl("https://h:6370/", "a"))
    }

    @Test
    fun theHealthSampleCarriesOnlyWhatTheCoreKeepsPlusTheBatteryPair() {
        // Every key the core keeps from some device's sample.
        val stored = fixtures["devices"]!!.jsonObject.values.flatMap {
            it.jsonObject["health"]!!.jsonObject["stored"]!!.jsonObject.keys
        }.toSet()
        val sample = HealthSample.build(
            HealthSample.Facts(
                seq = 3, ts = 1760280120.0, rssKb = 98000, cpuPct = 6.5, tempC = 34.0, uptimeS = 432000,
                procUptimeS = 5400, coreOk = true, micExpected = true, micFps = 0.0, idle = true, wsUp = true,
                wsDownForS = 0, reconnects = 2, wifiRxMbits = 144.0, wifiSsid = null, wifiSignalDbm = -58,
                batteryPercent = 64, batteryCharging = false, onPower = true, micBlocked = true,
                wakeLoopAgeS = 0.1, threads = 31, wakeWord = "hey_jarvis",
            ),
        )
        assertEquals("health", sample["type"]!!.jsonPrimitive.content)
        // Only keys the core keeps; the battery as its one object.
        val extra = sample.keys - stored - "type"
        assertEquals(emptySet<String>(), extra)
        assertEquals(null, sample["battery_percent"])
        assertEquals(null, sample["battery_charging"])
        assertEquals(
            device["health"]!!.jsonObject["frame"]!!.jsonObject["battery"],
            sample["battery"],
        )
        assertEquals(64, sample["battery"]!!.jsonObject["percent"]!!.jsonPrimitive.content.toInt())
        assertEquals(JsonPrimitive(true), sample["mic_blocked"])
        assertTrue(sample.toString().length < 4096)
        // The loaded wake model, as the core keeps it ("wakes on").
        assertEquals(device["health"]!!.jsonObject["stored"]!!.jsonObject["wake_word"], sample["wake_word"])
    }

    @Test
    fun theHealthSampleLeavesOutTheWakeWordUntilAModelLoads() {
        val f = HealthSample.Facts(
            seq = 1, ts = 1.5, rssKb = null, cpuPct = null, tempC = null, uptimeS = 1, procUptimeS = 1, coreOk = true,
            micExpected = true, micFps = 33.3, idle = true, wsUp = true, wsDownForS = 0, reconnects = 0,
            wifiRxMbits = null, wifiSsid = null, wifiSignalDbm = null, batteryPercent = null, batteryCharging = null,
            onPower = null, micBlocked = false, wakeLoopAgeS = null, threads = null,
        )
        assertEquals(null, HealthSample.build(f)["wake_word"])
        assertEquals(null, HealthSample.build(f.copy(wakeWord = ""))["wake_word"])
        assertEquals(JsonPrimitive("domovoi_v1"), HealthSample.build(f.copy(wakeWord = "domovoi_v1"))["wake_word"])
    }

    // -- batch 2 item 7: drop-in after the reply, the wake gate's report --

    @Test
    fun dropinReadyIsDeclaredOnlyWithTheEchoCanceller() {
        // It goes with full_duplex: only a phone that can take a drop-in
        // asks the core to hold the call's audio until its dropin_ready.
        assertTrue("dropin_ready" in RoomProtocol.supports(echoCanceller = true))
        assertFalse("dropin_ready" in RoomProtocol.supports(echoCanceller = false))
        val hello = RoomProtocol.hello("nursery", "hey_jarvis", "t", "305117", echoCanceller = false)
        assertFalse(JsonPrimitive("dropin_ready") in hello["supports"]!!.jsonArray)
        // The core knows the name, and it is a declared behaviour (hello key).
        val ability = fixtures["abilities"]!!.jsonObject["dropin_ready"]!!.jsonObject
        assertEquals("dropin_ready", ability["hello_key"]!!.jsonPrimitive.content)
    }

    @Test
    fun theDropinStartsAwaitReadyAndTheReadyFrameAreTheContracts() {
        // What domovoi/streaming.py sends a room whose hello said dropin_ready.
        val f = RoomProtocol.parse(
            """{"type":"dropin_start","peer_room":"office","peer_label":"office","audio_sample_rate":16000,"full_duplex":true,"await_ready":true}""",
        ) as RoomProtocol.ServerFrame.DropinStart
        assertTrue(f.awaitReady)
        assertTrue(f.fullDuplex)
        // An older core's frame: no wait.
        val old = RoomProtocol.parse("""{"type":"dropin_start","peer_room":"office","audio_sample_rate":16000,"full_duplex":true}""")
        assertFalse((old as RoomProtocol.ServerFrame.DropinStart).awaitReady)
        assertEquals("""{"type":"dropin_ready"}""", RoomProtocol.DROPIN_READY.toString())
        // A turn the core ignored as background talk starts the cooldown.
        assertEquals(
            RoomProtocol.ServerFrame.ResponseEnd(false, false, ignored = true),
            RoomProtocol.parse("""{"type":"response_end","interrupted":false,"expect_followup":false,"ignored":true}"""),
        )
        assertFalse((RoomProtocol.parse("""{"type":"response_end"}""") as RoomProtocol.ServerFrame.ResponseEnd).ignored)
    }

    @Test
    fun theReportedConfigCarriesTheThreeWakeKeys() {
        val f = RoomProtocol.configStatus(0.6f, WakeGate.PATIENCE_DEFAULT, WakeGate.COOLDOWN_SEC_DEFAULT)
        assertEquals("config_status", f["type"]!!.jsonPrimitive.content)
        val config = f["config"]!!.jsonObject
        assertEquals(setOf("wake.threshold", "wake.patience_frames", "wake.cooldown_sec"), config.keys)
        // 0.6f is reported as 0.6, the value the Settings tab would show.
        assertEquals("0.6", config["wake.threshold"]!!.jsonPrimitive.content)
        assertEquals(2, config["wake.patience_frames"]!!.jsonPrimitive.content.toInt())
        assertEquals(2.0, config["wake.cooldown_sec"]!!.jsonPrimitive.content.toDouble(), 0.0)
        // Every key is one the core's settings schema names (fixtures:
        // the Pi's list, which the schema mirrors), and a config_status
        // is never feature-gated.
        assertTrue(RoomProtocol.maySend(f, emptySet()))
    }

    @Test
    fun aPushedThresholdIsTheRoomsOneThresholdAndAMissingOneKeepsIt() {
        // set_wake_word with a threshold: that value, as the Pi takes it (0-1).
        val push = RoomProtocol.parse("""{"type":"set_wake_word","slug":"hey_house","threshold":0.62}""") as RoomProtocol.ServerFrame.SetWakeWord
        assertEquals(0.62f, RoomStore.thresholdValue(push.threshold)!!, 0f)
        assertEquals(0f, RoomStore.thresholdValue(0.0)!!, 0f)
        assertEquals(1f, RoomStore.thresholdValue(1.0)!!, 0f)
        // Without one, or with one out of range: null, so the threshold stays.
        val bare = RoomProtocol.parse("""{"type":"set_wake_word","slug":"hey_domovoi"}""") as RoomProtocol.ServerFrame.SetWakeWord
        assertEquals(null, RoomStore.thresholdValue(bare.threshold))
        assertEquals(null, RoomStore.thresholdValue(1.5))
        assertEquals(null, RoomStore.thresholdValue(-0.1))
        assertEquals(null, RoomStore.thresholdValue(Double.NaN))
        // And the threshold the room wakes at is the one it reports.
        val t = RoomStore.thresholdValue(push.threshold)!!
        val reported = RoomProtocol.configStatus(t, 1, 2.0)["config"]!!.jsonObject["wake.threshold"]!!.jsonPrimitive.content
        assertEquals("0.62", reported)
        assertEquals(t, WakeGate(t).threshold, 0f)
    }

    @Test
    fun theTurnCarriesTheWakesPeakScore() {
        val f = RoomProtocol.utteranceStart("wake_word", 3, 0, 412, wakeScore = 0.91234f)
        assertEquals("0.912", f["wake_score"]!!.jsonPrimitive.content)
        assertEquals(412, f["wake_ms"]!!.jsonPrimitive.content.toInt())
        // The gate's peak is what goes: a two-chunk run's highest score.
        val g = WakeGate(0.5f, patience = 2, cooldownSec = 0.0)
        g.feed(0.7f, 0)
        assertTrue(g.feed(0.88f, 80))
        assertEquals("0.88", RoomProtocol.utteranceStart("wake_word", 4, 0, 10, g.lastPeak)["wake_score"]!!.jsonPrimitive.content)
        // Only after a wake word, and only when there is one.
        assertFalse("wake_score" in RoomProtocol.utteranceStart("followup", 5, 0, null, 0.9f))
        assertFalse("wake_score" in RoomProtocol.utteranceStart("wake_word", 6, 0, 10, null))
    }

    // ── rooms and satellites (1.5.0) ────────────────────────────────────

    private fun hello(requestedRoom: String?) = RoomProtocol.hello(
        roomId = "kitchen_2", wakeWord = "hey_jarvis", pairingToken = "t", approvalCode = "305117",
        echoCanceller = true, requestedRoom = requestedRoom,
    )

    /** 1.5.0: the hello says whether this is a phone or a tablet
     *  (`form_factor`, additive), by the platform's smallest-width rule. */
    @Test
    fun theHelloSaysPhoneOrTablet() {
        assertEquals("phone", RoomProtocol.formFactor(360))
        assertEquals("phone", RoomProtocol.formFactor(599))
        assertEquals("tablet", RoomProtocol.formFactor(600))
        assertEquals("tablet", RoomProtocol.formFactor(800))
        fun h(ff: String?) = RoomProtocol.hello(
            roomId = "kitchen_2", wakeWord = "hey_jarvis", pairingToken = "t", approvalCode = null,
            echoCanceller = true, formFactor = ff,
        )
        assertEquals("phone", h("phone")["form_factor"]!!.jsonPrimitive.content)
        assertEquals("tablet", h(RoomProtocol.formFactor(720))["form_factor"]!!.jsonPrimitive.content)
        // Not given, or not one of the two: no key (the fixture's hello has none).
        assertFalse("form_factor" in h(null))
        assertFalse("form_factor" in h("watch"))
    }

    /** The hello names the phone (`satellite_id`, the path's id: the core
     *  refuses any other) and, while it waits to be approved, the room its
     *  room code's `in=` asked for. */
    @Test
    fun theHelloNamesThePhoneAndTheRoomItAskedFor() {
        val h = hello("kitchen")
        assertEquals("kitchen_2", h["room_id"]!!.jsonPrimitive.content)
        assertEquals("kitchen_2", h["satellite_id"]!!.jsonPrimitive.content)
        assertEquals("kitchen", h["requested_room"]!!.jsonPrimitive.content)
        assertEquals(RoomProtocol.streamUrl("http://192.168.1.20:6370", "kitchen_2").substringAfterLast('/'), h["satellite_id"]!!.jsonPrimitive.content)
        // Approved (no room asked for), or a value that is not a room id: no key.
        assertFalse("requested_room" in hello(null))
        assertFalse("requested_room" in hello("Kitchen"))
        assertEquals("2nd-floor", hello("2nd-floor")["requested_room"]!!.jsonPrimitive.content)
    }

    @Test
    fun readyNamesThePhoneAndItsRoom() {
        // The fixture's `ready` (what a 1.5.0 core sends the room phone).
        val ready = RoomProtocol.parse(device["ready"]!!.toString()) as RoomProtocol.ServerFrame.Ready
        assertEquals("nursery", ready.satelliteId)
        assertEquals(RoomProtocol.RoomPlace("nursery", "nursery", shared = false, claim = false), ready.room)
        // A room that other devices share, with its own name and wake claims
        // (room_turns.ready_room): the claim flag is read, and the phone
        // says it can claim (`wake_claim` in its supports).
        val roomTurns = fixtures["room_turns"]!!.jsonObject
        val shared = buildJsonObject {
            put("type", "ready")
            put("satellite_id", "kitchen_2")
            put("room_id", "kitchen")
            put("room", roomTurns["ready_room"]!!)
        }
        val r = RoomProtocol.parse(shared.toString()) as RoomProtocol.ServerFrame.Ready
        assertEquals(RoomProtocol.RoomPlace("kitchen", "Kitchen", shared = true, claim = true), r.room)
        assertEquals("kitchen_2", r.satelliteId)
        assertTrue(roomTurns["hello_supports_adds"]!!.jsonPrimitive.content in RoomProtocol.supports(true))
        // An older core says neither.
        val old = RoomProtocol.parse("""{"type":"ready","room_id":"kitchen","features":[]}""") as RoomProtocol.ServerFrame.Ready
        assertEquals(null, old.satelliteId)
        assertEquals(null, old.room)
    }

    // ── rooms (1.5.0): satellite-fixtures.json `rooms` ─────────────────

    private val rooms get() = fixtures["rooms"]!!.jsonObject

    /** One room-id rule for an id from outside (`in=`, `requested_room`,
     *  `ready.room.room_id`): the core's `in_room_rule`. */
    @Test
    fun theRoomIdRuleIsTheCoresInRoomRule() {
        assertEquals("^[a-z0-9][a-z0-9_-]{0,31}\\Z", rooms["in_room_rule"]!!.jsonPrimitive.content)
        val valid = rooms["in_room_valid"]!!.jsonArray.map { it.jsonPrimitive.content }
        val invalid = rooms["in_room_invalid"]!!.jsonArray.map { it.jsonPrimitive.content }
        assertTrue(valid.isNotEmpty() && invalid.isNotEmpty())
        valid.forEach { assertTrue(it, RoomEnrolment.isRoomId(it)) }
        invalid.forEach { assertFalse(it, RoomEnrolment.isRoomId(it)) }
        // The same rule for requested_room in the hello and ready.room.room_id.
        valid.forEach { assertEquals(it, hello(it)["requested_room"]!!.jsonPrimitive.content) }
        invalid.forEach { assertFalse(it, "requested_room" in hello(it)) }
        valid.forEach { id ->
            val r = RoomProtocol.parse("""{"type":"room","room":{"room_id":${Json.encodeToString(String.serializer(), id)},"name":"Den"}}""")
            assertEquals(id, (r as RoomProtocol.ServerFrame.Room).room?.roomId)
        }
        invalid.forEach { id ->
            val r = RoomProtocol.parse("""{"type":"room","room":{"room_id":${Json.encodeToString(String.serializer(), id)},"name":"Den"}}""")
            assertEquals(id, RoomProtocol.ServerFrame.Room(null), r)
        }
        // An id the phone MAKES from its own name keeps the stricter rule.
        assertEquals("room_2nd_bedroom", RoomEnrolment.roomIdFor("2nd bedroom"))
        assertFalse(RoomEnrolment.ROOM_ID.matches("living-room"))
    }

    /** The core could not read the room's row: `name` is null, never the id. */
    @Test
    fun anUnnamedRoomHasNoName() {
        val ready = buildJsonObject {
            put("type", "ready")
            put("satellite_id", "kitchen_2")
            put("room_id", "kitchen")
            put("room", rooms["ready_room_unnamed"]!!)
        }
        val r = RoomProtocol.parse(ready.toString()) as RoomProtocol.ServerFrame.Ready
        assertEquals(RoomProtocol.RoomPlace("kitchen", null, shared = false, claim = false), r.room)
        assertEquals(
            RoomProtocol.ServerFrame.Room(RoomProtocol.RoomPlace("den", null, shared = false, claim = false)),
            RoomProtocol.parse(rooms["room_move_unnamed"]!!.toString()),
        )
        // The named ones, for contrast.
        assertEquals(
            RoomProtocol.ServerFrame.Room(RoomProtocol.RoomPlace("den", "Den", shared = false, claim = false)),
            RoomProtocol.parse(rooms["room_move"]!!.toString()),
        )
    }

    /** An admin moved the phone: it carries on, connected, in the new room. */
    @Test
    fun theRoomFrameIsTheNewRoom() {
        assertEquals(
            RoomProtocol.ServerFrame.Room(RoomProtocol.RoomPlace("den", "Den", shared = true, claim = true)),
            RoomProtocol.parse("""{"type":"room","room":{"room_id":"den","name":"Den","shared":true,"claim":true}}"""),
        )
        // `claim` is optional; a blank, null or missing name is no name,
        // never the id.
        for (name in listOf("\"name\":\" \",", "\"name\":null,", "")) {
            assertEquals(
                name,
                RoomProtocol.ServerFrame.Room(RoomProtocol.RoomPlace("den", null, shared = false)),
                RoomProtocol.parse("""{"type":"room","room":{"room_id":"den",$name"shared":false}}"""),
            )
        }
        // No room, or no room id: nothing to carry on in.
        assertEquals(RoomProtocol.ServerFrame.Room(null), RoomProtocol.parse("""{"type":"room"}"""))
        assertEquals(RoomProtocol.ServerFrame.Room(null), RoomProtocol.parse("""{"type":"room","room":{"name":"Den"}}"""))
        assertEquals(RoomProtocol.ServerFrame.Room(null), RoomProtocol.parse("""{"type":"room","room":{"room_id":"Den Room"}}"""))
    }

    @Test
    fun aMismatchedIdIsARefusal() {
        val f = RoomProtocol.parse(
            """{"type":"error","reason":"satellite_id_mismatch","message":"the hello's satellite_id is not the one in the path"}""",
        ) as RoomProtocol.ServerFrame.Error
        val v = RoomSessionRules.verdict(f.reason, f.code, "305117")
        assertEquals(RoomEngine.Link.Rejected(RoomSessionRules.MISMATCH_TEXT), v.link)
        assertEquals("satellite_id_mismatch", v.outcome)
        assertEquals(RoomSessionRules.REFUSED_RETRY_MS, RoomSessionRules.retryAfterMs("satellite_id_mismatch", 1_000))
        assertFalse("household words", "satellite" in RoomSessionRules.MISMATCH_TEXT.lowercase())
    }
}
