import XCTest
@testable import DomovoiKit

/// Satellites live inside their room (1.5.0): `GET /api/rooms`' new fields,
/// the words and shapes the dashboard draws, the "+N" overflow, the cards
/// and contract §7's four ways to open a room on a satellite.
final class RoomSatellitesTests: XCTestCase {

    /// The contract's own example (ROOM-SATELLITES-HEALTH §2).
    private let contractJSON = #"""
    {"rooms":[{"room_id":"kitchen","name":"Kitchen","shared":true,"linked_rooms":[],"tunable_speakers":1,
      "calibration":null,
      "satellites":[
        {"satellite_id":"kitchen","name":null,"sat_type":"voice","board":null,"paired":true,"connected":true,
         "speaks_for_room":true,"output_latency_us":0,"calibrated_at":"2026-11-22T15:00:00+00:00","needs_update":false,
         "kind":"voice","version":"ab12cd3","last_seen_at":"2026-11-29T09:58:00+00:00",
         "health":{"state":"warn","label":"online, needs upgrade","hears":true,
           "reasons":[{"code":"needs_upgrade","label":"needs upgrade","severity":"warn"}]}},
        {"satellite_id":"kitchen_2","name":"Kitchen phone","sat_type":"voice","board":"android_room","paired":true,
         "connected":false,"speaks_for_room":false,"output_latency_us":null,"calibrated_at":null,"needs_update":false,
         "kind":"phone","version":null,"last_seen_at":"2026-11-28T21:10:00+00:00",
         "health":{"state":"down","label":"offline","hears":false,
           "reasons":[{"code":"offline","label":"offline","severity":"down"}]}}
      ],
      "health":{"state":"warn","label":"2 satellites need attention","hearing":1,"total":2,"problems":2}}],
     "merge_offers":[],"link_suggestions":[]}
    """#

    private func decode(_ json: String) throws -> HouseRoomsDoc {
        try JSONDecoder().decode(HouseRoomsDoc.self, from: Data(json.utf8))
    }

    // MARK: - parsing

    func testTheContractsExampleParses() throws {
        let doc = try decode(contractJSON)
        XCTAssertEqual(1, doc.rooms.count)
        let room = try XCTUnwrap(doc.rooms.first)
        XCTAssertEqual("kitchen", room.roomID)
        XCTAssertEqual("Kitchen", room.name)
        XCTAssertEqual(RoomHealth(state: "warn", label: "2 satellites need attention", hearing: 1, total: 2, problems: 2),
                       room.health)
        XCTAssertEqual(.warn, room.health?.roomState)

        let pi = room.satellites[0]
        XCTAssertEqual("kitchen", pi.satelliteID)
        XCTAssertNil(pi.name)
        XCTAssertEqual("voice", pi.kind)
        XCTAssertEqual("ab12cd3", pi.version)
        XCTAssertEqual("2026-11-29T09:58:00+00:00", pi.lastSeenAt)
        XCTAssertTrue(pi.connected && pi.speaksForRoom && pi.paired)
        XCTAssertEqual(.warn, pi.state)
        XCTAssertTrue(pi.needsUpgrade)
        XCTAssertEqual([SatelliteHealthReason(code: "needs_upgrade", label: "needs upgrade", severity: "warn")],
                       pi.health?.reasons)
        XCTAssertEqual(true, pi.health?.hears)

        let phone = room.satellites[1]
        XCTAssertEqual("Kitchen phone", phone.name)
        XCTAssertEqual("phone", phone.kind)
        XCTAssertTrue(phone.isPhone)
        XCTAssertNil(phone.version)
        XCTAssertEqual(.down, phone.state)
        XCTAssertFalse(phone.connected)
    }

    /// Unknown `state`, `code` and `kind` are shown as given, grey, and
    /// nothing fails (contract §2).
    func testUnknownValuesAreShownGreyAndNothingFails() throws {
        let doc = try decode(#"""
        {"rooms":[{"room_id":"attic","name":"Attic","satellites":[
          {"satellite_id":"attic","connected":true,"kind":"hologram",
           "health":{"state":"sleepy","label":"online, dreaming","hears":true,
             "reasons":[{"code":"dreaming","label":"dreaming","severity":"later"}]}}],
          "health":{"state":"mystery","label":"something new"}}]}
        """#)
        let room = try XCTUnwrap(doc.rooms.first)
        let sat = try XCTUnwrap(room.satellites.first)
        XCTAssertEqual(.unknown("sleepy"), sat.state)
        XCTAssertEqual(.idle, sat.state.tone)
        XCTAssertEqual(.ring, sat.state.shape)
        XCTAssertEqual("online, dreaming", sat.health?.label)
        XCTAssertEqual(.ring, sat.health?.reasons.first?.mark.shape, "an unknown severity is grey too")
        XCTAssertNil(satKindSymbol("hologram"), "an unknown kind draws no icon on a card, as on the web")
        XCTAssertEqual(0, RoomSatIcons(room).shown.count)
        XCTAssertEqual(0, RoomSatIcons(room).more, "and isn't counted in +N")
        XCTAssertTrue(RoomSatIcons.drawn(room), "the room's label is still said")
        XCTAssertEqual("Satellite for the Attic, online, dreaming", satelliteAccessibilityName(sat, roomName: room.name))

        let state = try XCTUnwrap(room.health?.roomState)
        XCTAssertEqual(.unknown("mystery"), state)
        XCTAssertNil(state.accent, "no colour for a state this app doesn't know")
        XCTAssertEqual(.idle, state.ink)
        XCTAssertNil(state.symbol)
        XCTAssertTrue(state.shown, "its words are still said")
    }

    /// A server before 1.5.0: no kind, no version, no health. The state is
    /// connected or not, the icon a voice one.
    func testAnOlderServerStillDraws() throws {
        let doc = try decode(#"""
        {"rooms":[{"room_id":"den","name":"Den","satellites":[
          {"satellite_id":"den","connected":true},{"satellite_id":"den_2","connected":false}]}]}
        """#)
        let room = try XCTUnwrap(doc.rooms.first)
        XCTAssertNil(room.health)
        XCTAssertEqual(.ok, room.satellites[0].state)
        XCTAssertEqual(.down, room.satellites[1].state)
        XCTAssertEqual("waveform", satKindSymbol(room.satellites[0].kind))
        XCTAssertEqual("Satellite for the Den, online", satelliteAccessibilityName(room.satellites[0], roomName: "Den"))
        XCTAssertEqual("Satellite for the Den, offline", satelliteAccessibilityName(room.satellites[1], roomName: "Den"))
    }

    /// One satellite or room that doesn't decode is left out, never the list.
    func testOneBadEntryIsLeftOut() throws {
        let doc = try decode(#"""
        {"rooms":[{"room_id":"den","satellites":[{"name":"no id"},{"satellite_id":"den","connected":"yes"}]},
                  {"name":"a room with no id"}]}
        """#)
        XCTAssertEqual(["den"], doc.rooms.map(\.roomID))
        XCTAssertEqual("den", doc.rooms[0].name, "no name: the id")
        XCTAssertEqual(["den"], doc.rooms[0].satellites.map(\.satelliteID))
        XCTAssertFalse(doc.rooms[0].satellites[0].connected, "a field of the wrong type is its default")
    }

    // MARK: - words, colours and shapes

    func testTheIconsAndShapesByKindAndState() {
        XCTAssertEqual("waveform", satKindSymbol("voice"))
        XCTAssertEqual("iphone", satKindSymbol("phone"))
        XCTAssertEqual("ipad", satKindSymbol("tablet"))
        XCTAssertNil(satKindSymbol("video"), "a screen satellite gets no icon yet")
        XCTAssertEqual("waveform", satKindSymbol(nil))

        XCTAssertEqual([.ok, .warn, .err, .idle], ["ok", "warn", "down", "off"].map { SatHealthState($0).tone })
        XCTAssertEqual([.dot, .triangle, .square, .ring], ["ok", "warn", "down", "off"].map { SatHealthState($0).shape })
    }

    func testTheRoomsLabelHasAShapeAndNothingForEmpty() {
        XCTAssertEqual("checkmark.circle", RoomHealthState("ok").symbol)
        XCTAssertEqual("exclamationmark.triangle", RoomHealthState("warn").symbol)
        XCTAssertEqual("xmark.circle", RoomHealthState("deaf").symbol)
        XCTAssertEqual([.ok, .warn, .err], ["ok", "warn", "deaf"].compactMap { RoomHealthState($0).accent })
        XCTAssertNil(RoomHealthState("empty").accent)
        XCTAssertNil(RoomHealthState("empty").symbol)
        XCTAssertFalse(RoomHealthState("empty").shown)
    }

    func testTheAccessibilityStringIsNameCommaLabel() throws {
        let doc = try decode(contractJSON)
        let room = try XCTUnwrap(doc.rooms.first)
        XCTAssertEqual("Satellite for the Kitchen, online, needs upgrade",
                       satelliteAccessibilityName(room.satellites[0], roomName: room.name))
        XCTAssertEqual("Kitchen phone, offline", satelliteAccessibilityName(room.satellites[1], roomName: room.name))
        XCTAssertEqual("Satellite for the Kitchen", satelliteDisplayName(room.satellites[0], roomName: "Kitchen"))
        XCTAssertEqual("Kitchen phone", satelliteDisplayName(room.satellites[1], roomName: "Kitchen"))
        XCTAssertEqual("3 more satellites in the Kitchen", satellitesMoreLabel(3, roomName: "Kitchen"))
        XCTAssertEqual("Open Kitchen phone, offline", RoomSatelliteWords.open(room.satellites[1], roomName: "Kitchen"))
    }

    func testTheDashboardsWordsForOneSatellite() {
        XCTAssertEqual(
            "Not in a room yet. Its controls are all here; it joins a room when it is approved into one or moved.",
            RoomSatelliteWords.notInARoomYet
        )
        XCTAssertEqual("no satellites here yet", RoomSatelliteWords.noSatellites)
        XCTAssertEqual("move one in from another room, or approve a new one into this room",
                       RoomSatelliteWords.noSatellitesHint)
        XCTAssertEqual("1 satellite", RoomSatelliteWords.count(1))
        XCTAssertEqual("2 satellites", RoomSatelliteWords.count(2))
        XCTAssertEqual("Kitchen Pi is offline", RoomSatelliteWords.isOffline("Kitchen Pi"))
        XCTAssertEqual("Restart satellite", RoomAdminWords.restart)
        XCTAssertEqual("Upgrade satellite", RoomAdminWords.upgrade)
    }

    // MARK: - "+N"

    private func room(_ n: Int, video: Int = 0, health: RoomHealth? = nil) -> HouseRoom {
        let sats = (0..<n).map { HouseSatellite(satelliteID: "s\($0)", connected: true) }
            + (0..<video).map { HouseSatellite(satelliteID: "v\($0)", satType: "video", kind: "video") }
        return HouseRoom(roomID: "hall", name: "Hall", satellites: sats, health: health)
    }

    func testUpToFourIconsThenPlusN() {
        let six = RoomSatIcons(room(6, video: 1))
        XCTAssertEqual(["s0", "s1", "s2", "s3"], six.shown.map(\.satelliteID))
        XCTAssertEqual(2, six.more, "the video satellite draws no icon and isn't counted")

        let four = RoomSatIcons(room(4))
        XCTAssertEqual(4, four.shown.count)
        XCTAssertEqual(0, four.more)

        XCTAssertEqual(1, RoomSatIcons(room(1)).shown.count)
        XCTAssertEqual(0, RoomSatIcons(room(0)).shown.count)
    }

    func testAnEmptyRoomDrawsNoRowButAScreenOnlyRoomSaysItsLabel() {
        XCTAssertFalse(RoomSatIcons.drawn(room(0, health: RoomHealth(state: "empty", label: "no satellites"))))
        XCTAssertTrue(RoomSatIcons.drawn(room(0, video: 1, health: RoomHealth(state: "ok", label: "no microphone"))))
        XCTAssertFalse(RoomSatIcons.drawn(room(0, video: 1)))
        XCTAssertTrue(RoomSatIcons.drawn(room(1)))
    }

    // MARK: - the cards

    private let rooms = [
        HouseRoom(roomID: "kitchen", name: "Kitchen", satellites: [
            HouseSatellite(satelliteID: "kitchen", connected: true),
            HouseSatellite(satelliteID: "kitchen_2", name: "Kitchen phone", board: "ios_room", kind: "phone"),
        ]),
        HouseRoom(roomID: "garage", name: "Garage", satellites: [
            HouseSatellite(satelliteID: "garage_pi", connected: false),
        ]),
        HouseRoom(roomID: "attic", name: "Attic", satellites: [
            HouseSatellite(satelliteID: "attic_new", paired: true, connected: false, kind: "voice"),
        ]),
    ]

    func testASecondDevicesRowIsInsideItsRoomAndARoomWithNoRowIsStillACard() {
        let rows = [
            RoomsSatellite(roomID: "kitchen", status: "online"),
            RoomsSatellite(roomID: "kitchen_2", status: "offline"),
            RoomsSatellite(roomID: "garage_pi", status: "offline"),
            RoomsSatellite(roomID: "spare", status: "online"),
        ]
        let cards = roomsCards(rows: rows, rooms: rooms)
        XCTAssertEqual(["kitchen", "garage", "spare", "attic"], cards.map(\.id))
        XCTAssertEqual("Kitchen", cards[0].title, "the room's display name, never its id (#110)")
        XCTAssertEqual("Garage", cards[1].title, "a satellite's row stands in for a room with no row: the room's name")
        XCTAssertEqual("garage_pi", cards[1].row?.roomID)
        XCTAssertNil(cards[2].room, "a row in no room")
        XCTAssertEqual("spare", cards[2].title, "no room, no name: the id")
        // Before the rooms read answers, the row's id.
        XCTAssertEqual("kitchen", roomsCards(rows: rows, rooms: nil).first?.title)
        XCTAssertEqual("Kitchen", roomDisplayName("kitchen", rooms: rooms))
        XCTAssertEqual("Garage", roomDisplayName("garage_pi", rooms: rooms), "a stand-in row says its room's name")
        XCTAssertEqual("spare", roomDisplayName("spare", rooms: rooms))
        XCTAssertEqual("kitchen", roomDisplayName("kitchen", rooms: nil))
        XCTAssertEqual(["kitchen": "Kitchen", "garage": "Garage", "attic": "Attic"], roomDisplayNames(rooms))
        XCTAssertNil(cards[3].row, "every satellite still waiting: still a card")
        XCTAssertEqual("Attic", cards[3].title)

        XCTAssertTrue(rowIsOtherRoomsSatellite("kitchen_2", rooms: rooms, rowIDs: rows.map(\.roomID)))
        XCTAssertFalse(rowIsOtherRoomsSatellite("kitchen", rooms: rooms, rowIDs: rows.map(\.roomID)))
        XCTAssertFalse(rowIsOtherRoomsSatellite("garage_pi", rooms: rooms, rowIDs: rows.map(\.roomID)))
        XCTAssertFalse(rowIsOtherRoomsSatellite("spare", rooms: rooms, rowIDs: rows.map(\.roomID)))
    }

    /// Before `GET /api/rooms` answers, a row another row lists among its
    /// `devices` is hidden, so a card doesn't show and then vanish.
    func testBeforeTheRoomsAnswerTheDevicesListHidesASecondDevice() throws {
        let rows = try JSONDecoder().decode([RoomsSatellite].self, from: Data(#"""
        [{"room_id":"kitchen","status":"online","devices":[{"satellite_id":"kitchen"},{"satellite_id":"kitchen_2"}]},
         {"room_id":"kitchen_2","status":"offline","pairing":{"paired":true},"board":"ios_room","sat_type":"voice"}]
        """#.utf8))
        XCTAssertEqual(["kitchen", "kitchen_2"], rows[0].devices)
        XCTAssertEqual(true, rows[1].paired)
        XCTAssertEqual("ios_room", rows[1].board)
        XCTAssertEqual(["kitchen"], roomsCards(rows: rows, rooms: nil).map(\.id))
    }

    // MARK: - opening a room on a satellite (contract §7)

    func testTheFourDeepLinkCases() {
        let rowIDs = ["kitchen", "kitchen_2", "spare"]
        // 1. a satellite in a room: that room, on it (it moved: its new room).
        XCTAssertEqual(.room("kitchen", satellite: "kitchen_2"),
                       resolveRoomsLink(satelliteID: "kitchen_2", roomID: "garage", rooms: rooms, rowIDs: rowIDs))
        // 2. a row that is no room: a satellite in no room yet, alone.
        XCTAssertEqual(.lone("spare"),
                       resolveRoomsLink(satelliteID: "spare", roomID: nil, rooms: rooms, rowIDs: rowIDs))
        // 3. a room's id: the room.
        let roomOnly = [HouseRoom(roomID: "porch", name: "Porch")]
        XCTAssertEqual(.room("porch", satellite: nil),
                       resolveRoomsLink(satelliteID: "porch", roomID: nil, rooms: roomOnly, rowIDs: []))
        // 4. nothing: stay on the Rooms list.
        XCTAssertEqual(.none, resolveRoomsLink(satelliteID: "gone", roomID: nil, rooms: rooms, rowIDs: rowIDs))

        // `#settings/rooms/room/<room_id>`: the room.
        XCTAssertEqual(.room("garage", satellite: nil),
                       resolveRoomsLink(satelliteID: nil, roomID: "garage", rooms: rooms, rowIDs: rowIDs))
        XCTAssertEqual(.none, resolveRoomsLink(satelliteID: nil, roomID: "nowhere", rooms: rooms, rowIDs: rowIDs))
    }

    func testWhatACardOpens() {
        let rows = [RoomsSatellite(roomID: "kitchen"), RoomsSatellite(roomID: "garage_pi"), RoomsSatellite(roomID: "spare")]
        XCTAssertEqual(.room("kitchen", satellite: nil),
                       roomsCardTarget(RoomsCard(row: rows[0], room: rooms[0]), rooms: rooms))
        XCTAssertEqual(.room("garage", satellite: "garage_pi"),
                       roomsCardTarget(RoomsCard(row: rows[1], room: rooms[1]), rooms: rooms))
        XCTAssertEqual(.lone("spare"), roomsCardTarget(RoomsCard(row: rows[2], room: nil), rooms: rooms))
        XCTAssertEqual(.room("attic", satellite: nil), roomsCardTarget(RoomsCard(row: nil, room: rooms[2]), rooms: rooms))

        XCTAssertEqual(RoomsOpenRoom("spare", satellite: "spare", lone: true), RoomsOpenRoom(.lone("spare")))
        XCTAssertNil(RoomsOpenRoom(.none))
    }

    // MARK: - one satellite's own row

    func testADevicesRowTakesTheRoomsWordOnConnectedAndVersion() {
        let sat = HouseSatellite(satelliteID: "kitchen_2", board: "ios_room", connected: true, kind: "phone",
                                 version: "new1234", lastSeenAt: "2026-11-29T10:00:00Z")
        let none = satelliteDeviceRow(sat, rows: [])
        XCTAssertEqual("kitchen_2", none.roomID)
        XCTAssertTrue(none.online)
        XCTAssertEqual("new1234", none.version)
        XCTAssertNil(none.supports, "a phone with no row named nothing")
        XCTAssertFalse(roomsCan(none, "restart"), "a phone board with no list offers no Restart")
        XCTAssertFalse(roomsCan(none, "config"), "nor the config editor")

        let own = RoomsSatellite(roomID: "kitchen_2", status: "online", volume: 40, version: "old0000",
                                 supports: ["restart"])
        let joined = satelliteDeviceRow(
            HouseSatellite(satelliteID: "kitchen_2", connected: false, version: "new1234"), rows: [own]
        )
        XCTAssertFalse(joined.online, "the rooms read's word on connected wins")
        XCTAssertEqual("new1234", joined.version)
        XCTAssertEqual(40, joined.volume)
        XCTAssertEqual(["restart"], joined.supports)
    }

    /// Contract rev 3: each satellite's controls come from ITS OWN
    /// `supports`, never its room speaker's.
    func testASatellitesControlsFollowItsOwnSupportsNeverItsSpeakers() throws {
        let doc = try decode(#"""
        {"rooms":[{"room_id":"kitchen","name":"Kitchen","satellites":[
          {"satellite_id":"kitchen","board":"android_room","connected":true,"kind":"phone",
           "supports":["code_sync","config","restart"]},
          {"satellite_id":"kitchen_2","board":"ios_room","connected":true,"kind":"tablet","supports":null},
          {"satellite_id":"kitchen_3","board":"ios_room","connected":true,"kind":"phone","supports":["restart"]},
          {"satellite_id":"kitchen_pi","board":null,"connected":true,"kind":"voice","supports":null}
        ]}]}
        """#)
        let sats = try XCTUnwrap(doc.rooms.first).satellites
        XCTAssertEqual(["code_sync", "config", "restart"], sats[0].supports)
        XCTAssertTrue(sats[1].supportsSent)
        XCTAssertNil(sats[1].supports)
        XCTAssertEqual("tablet", sats[1].kind)
        XCTAssertEqual("ipad", satKindSymbol(sats[1].kind))
        // The room's row is the speaker's: its top-level list must not be
        // borrowed by the room's other satellites.
        let speakerRow = RoomsSatellite(roomID: "kitchen", status: "online", supports: ["code_sync", "config", "restart"],
                                        board: "android_room", devices: ["kitchen", "kitchen_2", "kitchen_3", "kitchen_pi"])
        let speaker = satelliteDeviceRow(sats[0], rows: [speakerRow])
        XCTAssertTrue(roomsCan(speaker, "restart") && roomsCan(speaker, "config"))

        let tablet = satelliteDeviceRow(sats[1], rows: [speakerRow])
        XCTAssertNil(tablet.supports)
        XCTAssertEqual("ios_room", tablet.board)
        XCTAssertFalse(roomsCan(tablet, "restart"), "null on a room-mode board: no Restart")
        XCTAssertFalse(roomsCan(tablet, "config"), "and no config")
        let b = SatelliteMaintenanceButtons(device: tablet, sat: sats[1], coreSha: nil, restarting: false, asking: false)
        XCTAssertFalse(b.restartEnabled)

        let phone = satelliteDeviceRow(sats[2], rows: [speakerRow])
        XCTAssertTrue(roomsCan(phone, "restart"))
        XCTAssertFalse(roomsCan(phone, "config"), "its own list, which has no config")

        let pi = satelliteDeviceRow(sats[3], rows: [speakerRow])
        XCTAssertTrue(roomsCan(pi, "restart") && roomsCan(pi, "config"), "a Pi declares nothing and does everything")
    }

    /// `GET /api/satellites` devices[] carry each device's own board and
    /// supports: used when the rooms answer (an older one) sent none.
    func testADeviceEntrysOwnBoardAndSupportsAreUsed() throws {
        let rows = try JSONDecoder().decode([RoomsSatellite].self, from: Data(#"""
        [{"room_id":"kitchen","status":"online","board":null,"supports":null,
          "devices":[{"satellite_id":"kitchen"},
                     {"satellite_id":"kitchen_2","board":"android_room","supports":null},
                     {"satellite_id":"kitchen_3","board":"ios_room","supports":["restart","config"]}]}]
        """#.utf8))
        let row = try XCTUnwrap(rows.first)
        XCTAssertEqual(["kitchen", "kitchen_2", "kitchen_3"], row.devices)
        XCTAssertEqual(RoomsDeviceEntry(satelliteID: "kitchen_2", board: "android_room", supports: nil, supportsSent: true),
                       row.deviceEntries[1])
        XCTAssertFalse(row.deviceEntries[0].supportsSent)
        // An older rooms answer: no `supports`, no board on the satellite.
        let second = satelliteDeviceRow(HouseSatellite(satelliteID: "kitchen_2", connected: true, kind: "phone"), rows: rows)
        XCTAssertEqual("android_room", second.board)
        XCTAssertFalse(roomsCan(second, "restart"))
        XCTAssertFalse(roomsCan(second, "config"))
        let third = satelliteDeviceRow(HouseSatellite(satelliteID: "kitchen_3", connected: true, kind: "phone"), rows: rows)
        XCTAssertTrue(roomsCan(third, "restart") && roomsCan(third, "config"))
    }

    func testMaintenanceFollowsTheServersHealth() {
        let sat = HouseSatellite(
            satelliteID: "kitchen", connected: true, version: "aaaa111",
            health: SatelliteHealth(state: "warn", label: "online, needs upgrade",
                                    reasons: [SatelliteHealthReason(code: "needs_upgrade", label: "needs upgrade", severity: "warn")])
        )
        let device = satelliteDeviceRow(sat, rows: [])
        let b = SatelliteMaintenanceButtons(device: device, sat: sat, coreSha: "bbbb222", restarting: false, asking: false)
        XCTAssertTrue(b.restartEnabled && b.upgradeEnabled && b.upgradePrimary)
        XCTAssertEqual("Upgrade satellite", b.upgradeLabel)

        let upgrading = HouseSatellite(
            satelliteID: "kitchen", connected: false,
            health: SatelliteHealth(state: "warn", label: "upgrading",
                                    reasons: [SatelliteHealthReason(code: "upgrading", label: "upgrading", severity: "warn")])
        )
        let u = SatelliteMaintenanceButtons(device: satelliteDeviceRow(upgrading, rows: []), sat: upgrading,
                                            coreSha: "bbbb222", restarting: false, asking: false)
        XCTAssertTrue(u.upgrading)
        XCTAssertFalse(u.restartEnabled || u.upgradeEnabled)
        XCTAssertEqual("Upgrading…", u.upgradeLabel)

        let fine = HouseSatellite(satelliteID: "kitchen", connected: true, version: "aaaa111",
                                  health: SatelliteHealth(state: "ok", label: "online"))
        let f = SatelliteMaintenanceButtons(device: satelliteDeviceRow(fine, rows: []), sat: fine,
                                            coreSha: "bbbb222", restarting: false, asking: false)
        XCTAssertFalse(f.upgradePrimary, "the server's health says it is not behind")
    }

    func testLastHeard() {
        let now = isoMs("2026-11-29T12:00:00Z")!
        XCTAssertEqual("active now", satelliteLastHeard(HouseSatellite(satelliteID: "a", connected: true), nowMs: now))
        XCTAssertEqual("never", satelliteLastHeard(HouseSatellite(satelliteID: "a"), nowMs: now))
        XCTAssertEqual(relTime("2026-11-29T10:00:00Z", nowMs: now),
                       satelliteLastHeard(HouseSatellite(satelliteID: "a", lastSeenAt: "2026-11-29T10:00:00Z"), nowMs: now))
    }

    // MARK: - room mode's hello

    func testTheHelloSaysPhoneOrTablet() {
        let tablet = RoomProtocol.hello(roomID: "den", wakeWord: "hey_jarvis", pairingToken: "t", approvalCode: nil,
                                        echoCanceller: true, formFactor: RoomFormFactor(isPad: true))
        XCTAssertEqual(.string("tablet"), tablet["form_factor"])
        XCTAssertEqual(.string("ios_room"), tablet["board"], "beside the board, unchanged")
        let phone = RoomProtocol.hello(roomID: "den", wakeWord: "hey_jarvis", pairingToken: "t", approvalCode: nil,
                                       echoCanceller: true, formFactor: RoomFormFactor(isPad: false))
        XCTAssertEqual(.string("phone"), phone["form_factor"])
        let before = RoomProtocol.hello(roomID: "den", wakeWord: "hey_jarvis", pairingToken: "t", approvalCode: nil,
                                        echoCanceller: true)
        XCTAssertNil(before["form_factor"], "additive: left out when not given")
    }
}
