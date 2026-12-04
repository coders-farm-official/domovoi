package com.domovoi.app.ui.screens.satellites

import com.domovoi.app.net.ApiException
import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.net.decode
import com.domovoi.app.ui.components.Tone
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException

/**
 * Satellites live inside their room (1.5.0): what the app reads from GET
 * /api/rooms, the words it says, the card's icons, and where a link lands.
 * The web twins are components.jsx (satHealthName, SatelliteHealthIcons,
 * rowIsOtherRoomsSatellite) and satellites.jsx (roomDrawerTarget); the
 * contract is the server's domovoi/room_health.py.
 */
class RoomSatellitesTest {

    // The contract's example answer, plus a newer server's unknown values.
    private val doc = DomovoiJson.parseToJsonElement(
        """{"rooms":[
          {"room_id":"kitchen","name":"Kitchen","shared":true,"linked_rooms":[],
           "satellites":[
             {"satellite_id":"kitchen","name":null,"sat_type":"voice","board":null,"paired":true,"connected":true,
              "speaks_for_room":true,"needs_update":false,"kind":"voice","version":"ab12cd3",
              "last_seen_at":"2026-11-29T09:58:00+00:00",
              "health":{"state":"warn","label":"online, needs upgrade","hears":true,
                        "reasons":[{"code":"needs_upgrade","label":"needs upgrade","severity":"warn"}]}},
             {"satellite_id":"kitchen_2","name":"Kitchen phone","sat_type":"voice","board":"android_room","paired":true,
              "connected":false,"speaks_for_room":false,"kind":"phone","version":null,
              "last_seen_at":"2026-11-28T21:10:00+00:00",
              "health":{"state":"down","label":"offline","hears":false,
                        "reasons":[{"code":"offline","label":"offline","severity":"down"}]}}],
           "health":{"state":"warn","label":"2 satellites need attention","hearing":1,"total":2,"problems":2}},
          {"room_id":"attic","name":"Attic","satellites":[
             {"satellite_id":"attic_sat","connected":true,"kind":"hologram","future_field":1,
              "health":{"state":"sparkly","label":"online, glowing","hears":true,
                        "reasons":[{"code":"glow","label":"glowing","severity":"shiny"}]}}],
           "health":{"state":"murky","label":"something new"}},
          {"room_id":"den","name":"Den","satellites":[],"health":{"state":"empty","label":"no satellites"}}
        ],"merge_offers":[],"link_suggestions":[]}""",
    ).decode<RoomsDoc>()

    private val kitchen get() = doc.rooms[0]
    private val attic get() = doc.rooms[1]
    private val den get() = doc.rooms[2]

    @Test fun theNewFieldsAreRead() {
        val pi = kitchen.satellites[0]
        assertEquals("voice", pi.kind)
        assertEquals("ab12cd3", pi.version)
        assertEquals("2026-11-29T09:58:00+00:00", pi.last_seen_at)
        assertEquals("warn", pi.health?.state)
        assertEquals("online, needs upgrade", pi.health?.label)
        assertTrue(pi.health!!.hears)
        assertEquals("needs_upgrade", pi.health!!.reasons!!.single().code)
        assertNull(pi.name)
        val phone = kitchen.satellites[1]
        assertEquals("phone", phone.kind)
        assertNull(phone.version)
        assertEquals("down", satState(phone))
        assertEquals("warn", kitchen.health?.state)
        assertEquals(2, kitchen.health?.problems)
        assertEquals(1, kitchen.health?.hearing)
    }

    @Test fun anOlderServerHasNoHealthAndStillReads() {
        val old = DomovoiJson.parseToJsonElement(
            """{"rooms":[{"room_id":"kitchen","name":"Kitchen","satellites":[{"satellite_id":"kitchen","connected":true},
               {"satellite_id":"k2","connected":false}]}]}""",
        ).decode<RoomsDoc>()
        val r = old.rooms.single()
        assertNull(r.health)
        assertFalse(roomHealthShown(r.health))
        assertEquals("ok", satState(r.satellites[0]))
        assertEquals("down", satState(r.satellites[1]))
        assertEquals(SatKindIcon.AudioLines, satKindIcon(r.satellites[0].kind))
        assertEquals("Satellite for the Kitchen, online", satHealthName(r.satellites[0], r.title))
        assertEquals("Satellite for the Kitchen, offline", satHealthName(r.satellites[1], r.title))
        assertNull(roomAccent(r.health?.state))
    }

    @Test fun unknownValuesShowTheirLabelInGrey() {
        val s = attic.satellites.single()
        assertEquals("sparkly", satState(s))
        assertEquals(Tone.Idle, satTone(satState(s)))
        assertEquals(SatMark.Plain, satMark(satState(s)))
        assertEquals("online, glowing", satHealthPillText(s))
        // An unknown kind draws no icon (as the dashboard), its label still said.
        assertNull(satKindIcon(s.kind))
        assertEquals("Satellite for the Attic, online, glowing", satHealthName(s, attic.title))
        // An unknown room state: its words, grey, no accent and no shape.
        assertTrue(roomHealthShown(attic.health))
        assertEquals(Tone.Idle, roomTone(attic.health?.state))
        assertNull(roomAccent(attic.health?.state))
        assertNull(roomHealthShape(attic.health?.state))
        // An unknown severity: grey, plain mark; info colours nothing.
        assertEquals(Tone.Idle, reasonTone("shiny"))
        assertEquals(Tone.Ok, reasonTone("info"))
        assertEquals(SatMark.Dot, reasonMark("info"))
    }

    @Test fun coloursAndShapesNeverAlone() {
        assertEquals(listOf(Tone.Ok, Tone.Warn, Tone.Err, Tone.Idle), listOf("ok", "warn", "down", "off").map(::satTone))
        assertEquals(listOf(SatMark.Dot, SatMark.Triangle, SatMark.Square, SatMark.Ring), listOf("ok", "warn", "down", "off").map(::satMark))
        assertEquals(listOf(Tone.Ok, Tone.Warn, Tone.Err), listOf("ok", "warn", "deaf").map { roomAccent(it) })
        assertEquals(
            listOf(RoomHealthShape.CircleCheck, RoomHealthShape.TriangleAlert, RoomHealthShape.CircleX),
            listOf("ok", "warn", "deaf").map(::roomHealthShape),
        )
        // Empty: no accent, no label.
        assertNull(roomAccent(den.health?.state))
        assertFalse(roomHealthShown(den.health))
        assertEquals(SatKindIcon.Smartphone, satKindIcon("phone"))
        assertEquals(SatKindIcon.Tablet, satKindIcon("tablet"))
        assertNull(satKindIcon("video"))
    }

    @Test fun theAccessibilityStringIsNameThenLabel() {
        assertEquals("Satellite for the Kitchen, online, needs upgrade", satHealthName(kitchen.satellites[0], kitchen.title))
        assertEquals("Kitchen phone, offline", satHealthName(kitchen.satellites[1], kitchen.title))
        assertEquals("Kitchen Pi, online, needs upgrade", satHealthName(kitchen.satellites[0].copy(name = "Kitchen Pi"), "Kitchen"))
        assertEquals("Kitchen: 2 satellites need attention", roomHealthName(kitchen))
        assertEquals("Satellite for the Kitchen", satelliteName(RoomSat(satellite_id = "kitchen", name = " "), "Kitchen"))
        assertEquals("kitchen", satelliteName(RoomSat(satellite_id = "kitchen"), null))
        assertEquals("Raspberry Pi · voice · ab12cd3", satRowDetail(kitchen.satellites[0]))
        assertEquals("Android room · voice", satRowDetail(kitchen.satellites[1]))
        assertEquals("Raspberry Pi · voice · not paired", satRowDetail(RoomSat(satellite_id = "x", paired = false)))
        assertEquals("Update the app on this phone.", satUpdateLine(RoomSat(board = "android_room", needs_update = true)))
        assertEquals("Update the software on this satellite.", satUpdateLine(RoomSat(needs_update = true)))
        assertNull(satUpdateLine(RoomSat()))
    }

    @Test fun upToFourIconsThenPlusN() {
        fun room(n: Int, extra: List<RoomSat> = emptyList()) =
            RoomInfo("r", "Hall", (1..n).map { RoomSat(satellite_id = "s$it", kind = "voice") } + extra)
        assertEquals(SatIconRow(room(3).satellites, 0), satIconRow(room(3)))
        assertEquals(4, satIconRow(room(4)).visible.size)
        assertEquals(0, satIconRow(room(4)).more)
        val six = satIconRow(room(6))
        assertEquals(listOf("s1", "s2", "s3", "s4"), six.visible.map { it.satellite_id })
        assertEquals(2, six.more)
        assertEquals("+2", satMoreLabel(six.more))
        assertEquals("2 more satellites in the Hall", satMoreName(six.more, "Hall"))
        assertEquals("1 more satellite in the Hall", satMoreName(1, "Hall"))
        // A screen (video) has no icon and does not count toward +N.
        val withVideo = satIconRow(room(4, listOf(RoomSat(satellite_id = "tv", kind = "video"))))
        assertEquals(0, withVideo.more)
        assertTrue(satIconRow(den).empty)
        assertTrue(satIconRow(null).empty)
    }

    // ---- the resolution rule (contract §7) ----------------------------------

    private val rowIds = listOf("kitchen", "kitchen_2", "garage_pi", "attic_sat")

    @Test fun aSatelliteInARoomOpensThatRoomOnIt() {
        assertEquals(RoomTarget(roomId = "kitchen", satId = "kitchen_2"), resolveRoomLink(RoomLink(satId = "kitchen_2"), doc.rooms, rowIds))
        // A satellite that moved rooms opens in its new room, whatever the link thought.
        assertEquals(
            RoomTarget(roomId = "kitchen", satId = "kitchen_2"),
            resolveRoomLink(RoomLink(roomId = "den", satId = "kitchen_2"), doc.rooms, rowIds),
        )
    }

    @Test fun aRowInNoRoomOpensAloneWithItsControls() {
        assertEquals(RoomTarget(rowId = "garage_pi", satId = "garage_pi"), resolveRoomLink(RoomLink(satId = "garage_pi"), doc.rooms, rowIds))
    }

    @Test fun aRoomsOwnIdOpensTheRoom() {
        val rooms = doc.rooms + RoomInfo(room_id = "porch", name = "Porch")
        assertEquals(RoomTarget(roomId = "porch"), resolveRoomLink(RoomLink(satId = "porch"), rooms, rowIds + "porch"))
        assertEquals(RoomTarget(roomId = "den"), resolveRoomLink(RoomLink(roomId = "den"), doc.rooms, rowIds))
        assertEquals(
            RoomTarget(roomId = "den", satellitesTab = true),
            resolveRoomLink(RoomLink(roomId = "den", satellitesTab = true), doc.rooms, rowIds),
        )
    }

    @Test fun aCardTappedBeforeTheRoomsAnsweredOpensItsRoomOnceTheyDo() {
        // core-0190: tapped with the rooms unknown, the target names only the row.
        val tapped = RoomTarget(rowId = "kitchen_2")
        assertEquals("rooms still unknown: as it is", tapped, settleRoomTarget(tapped, null))
        assertEquals(RoomTarget(roomId = "kitchen", satId = "kitchen_2"), settleRoomTarget(tapped, doc.rooms))
        assertEquals(RoomTarget(roomId = "kitchen"), settleRoomTarget(RoomTarget(rowId = "kitchen"), doc.rooms))
        // A row in no room stays a row; a room target is never moved.
        assertEquals(RoomTarget(rowId = "garage_pi"), settleRoomTarget(RoomTarget(rowId = "garage_pi"), doc.rooms))
        val room = RoomTarget(roomId = "den", satellitesTab = true)
        assertEquals(room, settleRoomTarget(room, doc.rooms))
    }

    @Test fun aPhoneRoomThatSaysNothingIsNotOfferedRestartOrSettings() {
        // core-0190: a second-satellite phone with null `supports` is not a Pi.
        for (board in listOf("android_room", "ios_room")) {
            val phone = Satellite(room_id = "kitchen_2", board = board)
            assertFalse(board, satCan(phone, "restart"))
            assertFalse(board, satCan(phone, "code_sync"))
            assertFalse(board, satCan(phone, "config"))
            assertTrue("a phone that lists it", satCan(phone.copy(supports = listOf("restart")), "restart"))
        }
        // A Pi (no list) is offered them, as before; a PC only what it lists.
        assertTrue(satCan(Satellite(room_id = "kitchen"), "restart"))
        assertFalse(satCan(Satellite(room_id = "pc", board = "linux_pc", supports = listOf("config")), "restart"))
        // The second satellite's own row is built from its RoomSat when it has none.
        val second = satDeviceRow(doc.rooms.first().satellites[1], emptyList())
        assertEquals("android_room", second.board)
        assertFalse(satCan(second, "restart"))
    }

    @Test fun theRoomsArePushedOnHealthChanges() {
        assertTrue("satellites.health.changed" in ROOM_HEALTH_EVENTS)
        assertTrue("satellites.health.changed" in com.domovoi.app.ui.screens.home.HOME_ROOMS_DOC_EVENTS)
    }

    @Test fun anythingElseOpensNothing() {
        assertNull(resolveRoomLink(RoomLink(satId = "nowhere"), doc.rooms, rowIds))
        assertNull(resolveRoomLink(RoomLink(roomId = "nowhere"), doc.rooms, rowIds))
        assertNull(resolveRoomLink(RoomLink(), doc.rooms, rowIds))
    }

    @Test fun aCardOpensItsRoomOrItsRoomOnIt() {
        assertEquals(RoomTarget(roomId = "kitchen"), roomTargetForRow("kitchen", doc.rooms))
        assertEquals(RoomTarget(roomId = "kitchen", satId = "kitchen_2"), roomTargetForRow("kitchen_2", doc.rooms))
        assertEquals(RoomTarget(rowId = "garage_pi"), roomTargetForRow("garage_pi", doc.rooms))
    }

    // ---- cards ------------------------------------------------------------------

    @Test fun roomsAreCalledByTheirNameEverywhere() {
        // A room's id, or one of its satellites', reads as the room's name.
        assertEquals("Kitchen", roomDisplayName("kitchen", doc.rooms))
        assertEquals("Kitchen", roomDisplayName("kitchen_2", doc.rooms))
        assertEquals("the id only when the rooms aren't known", "kitchen", roomDisplayName("kitchen", null))
        assertEquals("garage_pi", roomDisplayName("garage_pi", doc.rooms))
        val nameOf = roomNamer(doc.rooms)
        assertEquals("Attic", nameOf("attic"))
        // Home's words: groups, stop, timers, health lines.
        val group = com.domovoi.app.ui.screens.music.NowPlayingGroup(rooms = listOf("kitchen", "attic"))
        assertEquals("with Attic", com.domovoi.app.ui.screens.music.groupChipText("kitchen", group, nameOf))
        assertEquals("stop the group: Kitchen, Attic", com.domovoi.app.ui.screens.music.groupStopLabel(group, "stop Kitchen", nameOf))
        val reminder = com.domovoi.app.ui.screens.home.HomeTimer(id = 1, room_id = "kitchen", is_reminder = true)
        assertEquals("reminder · Kitchen", com.domovoi.app.ui.screens.home.timerTitle(reminder, shared = true, nameOf = nameOf))
        val offline = com.domovoi.app.ui.screens.home.HomeRoom(room_id = "kitchen", status = "offline")
        val checks = com.domovoi.app.ui.screens.home.healthChecks(null, listOf(offline), null, null, nameOf = nameOf)
        assertTrue(checks.any { it.text == "Kitchen is offline · it can't hear anyone right now" })
        // Every place on Rooms and Home that drew `room_id` as a title now goes through a name.
        val root = listOf("src/main/java", "app/src/main/java").map { java.io.File(it) }.first { it.isDirectory }
        val home = root.resolve("com/domovoi/app/ui/screens/home/HomeSections.kt").readText()
        for (bad in listOf("\"pause ${'$'}{r.room_id}\"", "\"resume ${'$'}{r.room_id}\"", "\"stop ${'$'}{r.room_id}\"",
            "RoomQueueButton(r.room_id", "GroupMenu(r.room_id", "RoomChip(t.room_id")) {
            assertFalse(bad, home.contains(bad))
        }
    }

    @Test fun theOnlinePillIsTheHealthyGreen() {
        // Web #110: an online room's pill is the ok tone, not the brand amber.
        assertEquals(Tone.Ok, onlinePillTone(true))
        assertEquals(Tone.Idle, onlinePillTone(false))
        val root = listOf("src/main/java", "app/src/main/java").map { java.io.File(it) }.first { it.isDirectory }
        val sats = root.resolve("com/domovoi/app/ui/screens/satellites")
        for (f in listOf("SatellitesScreen.kt", "SatelliteDetail.kt", "RoomSatellitesTab.kt")) {
            val src = sats.resolve(f).readText()
            assertFalse(f, Regex("""if \((online|sat\.connected|onlineCount > 0)\) Tone\.Brand""").containsMatchIn(src))
            assertTrue(f, src.contains("onlinePillTone("))
        }
    }

    @Test fun anotherRoomsSatelliteIsNotARoom() {
        val rows = rowIds.map { RowRef(it) }
        val cards = cardRows(rows, doc.rooms).map { it.id }
        // kitchen_2 is a second device of the kitchen: no card of its own.
        assertEquals(listOf("kitchen", "garage_pi", "attic_sat"), cards)
        assertEquals("kitchen", roomForRow("kitchen_2", doc.rooms)?.room_id)
        // The attic has no row of its own: its first satellite's row stands for it.
        assertEquals("attic", roomForRow("attic_sat", doc.rooms)?.room_id)
        assertEquals("Attic", cardTitle("attic_sat", roomForRow("attic_sat", doc.rooms)))
        // The room's display name, never its id (owner, 2026-11-30; web #110).
        assertEquals("Kitchen", cardTitle("kitchen", kitchen))
        assertEquals("kitchen", cardTitle("kitchen", null))
        // Rooms with no row still get a card: the empty den.
        assertEquals(listOf("den"), roomsWithoutCard(doc.rooms, cardRows(rows, doc.rooms)).map { it.room_id })
        // Before the rooms answer, a row another row lists among its devices.
        val early = listOf(RowRef("kitchen", listOf("kitchen", "kitchen_2")), RowRef("kitchen_2"), RowRef("garage_pi"))
        assertEquals(listOf("kitchen", "garage_pi"), cardRows(early, null).map { it.id })
        assertTrue(roomsWithoutCard(null, early).isEmpty())
    }

    @Test fun aRoomWhoseSatellitesHaveNoRowsStillGetsACard() {
        val rooms = listOf(RoomInfo("loft", "Loft", listOf(RoomSat(satellite_id = "loft_pi"))))
        assertEquals(listOf("loft"), roomsWithoutCard(rooms, emptyList()).map { it.room_id })
    }

    // ---- one satellite's own row (contract §8) ------------------------------------

    @Test fun theDeviceRowIsAddressedByTheSatellitesOwnId() {
        val rows = listOf(
            Satellite(room_id = "kitchen", status = "online", version = "old", volume = 40.0),
            Satellite(room_id = "kitchen_2", status = "offline", board = "android_room"),
        )
        val pi = satDeviceRow(kitchen.satellites[0], rows)
        assertEquals("kitchen", pi.room_id)
        assertEquals("online", pi.status)
        assertEquals("ab12cd3", pi.version)   // the rooms' word wins
        assertEquals(40.0, pi.volume)
        val phone = satDeviceRow(kitchen.satellites[1], rows)
        assertEquals("kitchen_2", phone.room_id)
        assertFalse(phone.online)
        assertEquals("/api/satellites/kitchen_2/restart", satPath(phone.room_id, "/restart"))
        // No row of its own: made from what the rooms say.
        val lone = satDeviceRow(RoomSat(satellite_id = "loft_pi", connected = true, board = "linux_pc", paired = true), rows)
        assertEquals("loft_pi", lone.room_id)
        assertTrue(lone.online)
        assertEquals("linux_pc", lone.board)
        assertTrue(lone.pairing!!.paired)
    }

    @Test fun eachSatellitesControlsComeFromItsOwnHello() {
        // core-0193 (contract rev 3): GET /api/rooms gives each satellite its
        // own `supports`; GET /api/satellites devices[] its own board and
        // supports; the row's top-level ones describe the room's speaker.
        val doc = DomovoiJson.parseToJsonElement(
            """{"rooms":[{"room_id":"kitchen","name":"Kitchen","satellites":[
                 {"satellite_id":"kitchen","board":"linux_pc","connected":true,"speaks_for_room":true,"kind":"voice",
                  "supports":["restart","code_sync","config"]},
                 {"satellite_id":"kitchen_2","board":"android_room","connected":true,"kind":"phone","supports":null},
                 {"satellite_id":"kitchen_3","board":"ios_room","connected":true,"kind":"tablet","supports":null},
                 {"satellite_id":"kitchen_4","connected":true,"kind":"voice","supports":null}]}]}""",
        ).decode<RoomsDoc>()
        val rows = DomovoiJson.parseToJsonElement(
            """[{"room_id":"kitchen","status":"online","board":"linux_pc","supports":["restart","code_sync","config"],
                 "devices":[{"satellite_id":"kitchen","connected":true,"board":"linux_pc","supports":["restart","code_sync","config"]},
                            {"satellite_id":"kitchen_2","connected":true,"board":"android_room","supports":null}]}]""",
        ).decode<List<Satellite>>()
        val sats = doc.rooms.single().satellites
        val speaker = satDeviceRow(sats[0], rows)
        assertTrue(satCan(speaker, "restart") && satCan(speaker, "config"))
        // The phone in room mode: its own null on a phone board, never the
        // speaker's list. No Restart, no config.
        for (s in sats.subList(1, 3)) {
            val d = satDeviceRow(s, rows)
            assertNull(s.satellite_id, d.supports)
            assertFalse(s.satellite_id, satCan(d, "restart"))
            assertFalse(s.satellite_id, satCan(d, "code_sync"))
            assertFalse(s.satellite_id, satCan(d, "config"))
        }
        assertEquals("tablet", sats[2].kind)
        assertEquals(SatKindIcon.Tablet, satKindIcon(sats[2].kind))
        // A Pi that declared nothing: everything, as before.
        assertTrue(satCan(satDeviceRow(sats[3], rows), "restart"))
        // devices[] alone (an entry the rooms' answer left without a list).
        val fromDevices = satDeviceRow(RoomSat(satellite_id = "kitchen", connected = true), rows)
        assertEquals(listOf("restart", "code_sync", "config"), fromDevices.supports)
        // A satellite with its own list keeps it, whatever the speaker's.
        val pc = satDeviceRow(RoomSat(satellite_id = "kitchen_9", board = "windows_pc", supports = listOf("config")), rows)
        assertFalse(satCan(pc, "restart"))
        assertTrue(satCan(pc, "config"))
        // An older server (no per-satellite word): the row's top-level list
        // stands for the speaker only, never for another satellite of it.
        val oldRows = listOf(Satellite(room_id = "kitchen", supports = listOf("restart"), board = "linux_pc"))
        assertEquals(listOf("restart"), satDeviceRow(RoomSat(satellite_id = "kitchen", speaks_for_room = true), oldRows).supports)
        assertNull(satDeviceRow(RoomSat(satellite_id = "kitchen", speaks_for_room = false, board = "android_room"), oldRows).supports)
    }

    @Test fun aSatelliteInNoRoomIsListedFromItsRow() {
        val row = Satellite(room_id = "garage_pi", status = "online", version = "v1", board = "android_room", pairing = SatPairing(paired = true))
        val s = satFromRow(row)
        assertEquals("garage_pi", s.satellite_id)
        assertEquals("phone", s.kind)
        assertTrue(s.connected)
        assertNull(s.health)
        assertEquals("video", satFromRow(Satellite(room_id = "tv", sat_type = "video")).kind)
        assertEquals("voice", satFromRow(Satellite(room_id = "pi")).kind)
    }

    @Test fun aRoomIsLastHeardByItsLastSeenNotItsConnectTime() {
        // Owner, 2026-12-02: "last seen 37d ago" for a room heard minutes before.
        val row = DomovoiJson.decodeFromString(Satellite.serializer(),
            """{"room_id":"kitchen","status":"offline","last_connected_at":"2026-10-26T10:00:00+00:00",
               "last_seen_at":"2026-12-02T21:58:00+00:00"}""")
        assertEquals("2026-12-02T21:58:00Z", satLastSeenIso(row))
        assertEquals("2026-12-02T21:58:00Z", satFromRow(row).last_seen_at)
        assertEquals("2026-12-02T21:58:00Z", satLastHeardIso(RoomSat(satellite_id = "kitchen"), row))
        // An older server: the connect time is all there is.
        assertEquals("2026-10-26T10:00:00Z", satLastSeenIso(row.copy(last_seen_at = null)))
        assertNull(satLastSeenIso(Satellite(room_id = "new")))
    }

    @Test fun whenThisPhoneSawARoomOnlineBelongsToOneServer() {
        RoomsSeenOnline.clear()
        try {
            RoomsSeenOnline.record("http://192.168.1.20:6369", listOf("kitchen"), 2_000L)
            RoomsSeenOnline.record("http://192.168.1.20:6369", listOf("kitchen"), 1_000L) // an older read keeps the newer time
            assertEquals(2_000L, RoomsSeenOnline.at("http://192.168.1.20:6369", "kitchen"))
            assertNull(RoomsSeenOnline.at("http://192.168.1.20:6369", "den"))
            // Another house: its rooms are other rooms.
            assertNull(RoomsSeenOnline.at("http://192.168.1.21:6369", "kitchen"))
            RoomsSeenOnline.record("http://192.168.1.21:6369", listOf("den"), 3_000L)
            assertNull(RoomsSeenOnline.at("http://192.168.1.20:6369", "kitchen"))
            assertEquals(3_000L, RoomsSeenOnline.at("http://192.168.1.21:6369", "den"))
        } finally {
            RoomsSeenOnline.clear()
        }
    }

    @Test fun needsUpgradeIsTheServersWord() {
        assertTrue(satNeedsUpgrade(kitchen.satellites[0].health, "ab12cd3", "ab12cd3"))
        assertFalse(satNeedsUpgrade(kitchen.satellites[1].health, "old", "new"))
        // No health (a satellite in no room yet): versions, null is unknown.
        assertTrue(satNeedsUpgrade(null, "old", "new"))
        assertFalse(satNeedsUpgrade(null, null, "new"))
    }

    @Test fun aKnownOfflineSatellitesNotFoundIsSaidPlainly() {
        assertEquals("Kitchen phone isn't connected right now", satFailureText("volume", "Kitchen phone", ApiException(404, "not connected")))
        assertTrue(satFailureText("volume", "x", ApiException(500, "boom")).startsWith("volume failed"))
        assertTrue(satFailureText("volume", "x", IOException("reset")).startsWith("volume"))
    }

    @Test fun theSatellitesRowParsesTheNewOptionalFields() {
        val rows = DomovoiJson.parseToJsonElement(
            """[{"room_id":"kitchen","status":"online","sat_type":"voice","board":"linux_pc",
                 "pairing":{"paired":true,"paired_at":"2026-11-20T10:00:00+00:00"},
                 "devices":[{"satellite_id":"kitchen","connected":true},{"satellite_id":"kitchen_2","connected":false}]},
                {"room_id":"garage"}]""",
        ).decode<List<Satellite>>()
        assertEquals(RowRef("kitchen", listOf("kitchen", "kitchen_2")), rows[0].ref())
        assertTrue(rows[0].pairing!!.paired)
        assertEquals(RowRef("garage"), rows[1].ref())
    }
}
