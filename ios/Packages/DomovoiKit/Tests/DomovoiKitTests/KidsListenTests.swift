import Foundation
import XCTest
@testable import DomovoiKit

/// Kids' room listen-in (1.6.0, docs/API_REFERENCE.md §3.13c): the listening
/// phone (the reads, the phone's own check before every start, the socket
/// and its frames, the words) and the device key's one new place.
@MainActor
final class KidsListenTests: XCTestCase {

    private let server = "http://10.0.0.42:6369"
    private static let deviceKey = "dk-kids-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
        PlayerMicArbiter.shared.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        PlayerMicArbiter.shared.reset()
        super.tearDown()
    }

    // MARK: - the rig

    private final class FakeTransport: DropInSocketTransport {
        let opened = Shared<[URLRequest]>([])
        let events = Shared<DropInSocketEvents?>(nil)
        let link = FakeSocket()

        func open(_ request: URLRequest, reporting events: DropInSocketEvents) -> any DropInSocket {
            opened.mutate { $0.append(request) }
            self.events.set(events)
            return link
        }

        var last: URLRequest? { opened.current.last }
    }

    private final class FakeSocket: DropInSocket {
        let text = Shared<[String]>([])
        let closes = Shared(0)
        func sendBinary(_ data: Data) {}
        func sendText(_ text: String) { self.text.mutate { $0.append(text) } }
        func close() { closes.mutate { $0 += 1 } }
    }

    /// The house: `mine`, `log`, `phone-info` and the admin login.
    private final class House: Sendable {
        let mine = Shared(#"{"rooms":[{"room_id":"nursery","name":"Nursery","chime":true,"allowed":true,"code":null}],"reason":null,"limit_sec":1800}"#)
        /// What `mine` says to the admin's Bearer.
        let mineAsAdmin = Shared(#"{"rooms":[{"room_id":"nursery","name":"Nursery","chime":true,"allowed":true,"code":null},{"room_id":"den","name":"Den","chime":false,"allowed":true,"code":null}],"reason":null,"limit_sec":1800}"#)
        let log = Shared(#"{"entries":[],"can_clear":false}"#)
        let logStatus = Shared(200)
        let seen = Shared<[(path: String, bearer: String?, key: String?)]>([])

        func install() {
            StubURLProtocol.dispatch { [self] request in
                let path = request.url?.path ?? ""
                let bearer = request.value(forHTTPHeaderField: "Authorization")
                seen.mutate { $0.append((path, bearer, request.value(forHTTPHeaderField: deviceKeyHeader))) }
                switch path {
                case "/api/auth/login":
                    return .json(#"{"ok":true,"token":"\#(String(repeating: "a", count: 64))","idle_timeout_min":60}"#)
                case KidsListenApi.mine:
                    return .json(bearer == nil ? mine.current : mineAsAdmin.current)
                case "/api/kids-rooms/log":
                    guard logStatus.current == 200 else {
                        return .json(#"{"detail":"no","code":"not_a_household_adult"}"#, status: logStatus.current)
                    }
                    return .json(log.current)
                default:
                    if path.hasSuffix("/dropin/phone-info") {
                        return .json(#"{"room_id":"nursery","domovoi_host":null,"domovoi_port":6370,"ws_path":"/v1/dropin/nursery","audio_sample_rate":16000}"#)
                    }
                    return .json("{}")
                }
            }
        }

        func reads(_ path: String) -> Int { seen.current.filter { $0.path == path }.count }
    }

    private struct Rig {
        let model: KidsListenModel
        let house: House
        let transport: FakeTransport
        let audio: RecordingDropInAudio
        let check: FixedOwnerCheck
        let admin: AdminSession
        let clock: Shared<Date>
    }

    private func rig(check: KidsListenOwnerAnswer = .confirmed, deviceKey: String? = KidsListenTests.deviceKey) -> Rig {
        let house = House()
        house.install()
        let keys = DeviceKeyStore()
        if let deviceKey { _ = keys.rememberDeviceKey(deviceKey, for: server) }
        let server = server
        let client = DomovoiClient(
            book: ServerBook(
                activeServer: { server },
                tokenForServer: { _ in "household-abc" },
                deviceKeyForServer: { keys.deviceKey(for: $0) }
            ),
            gate: AdmitsAnyServer(),
            lock: HouseholdLock(),
            configuration: StubURLProtocol.session(timeout: 5)
        )
        let admin = AdminSession(client: client, prove: { _ in "SHA256:test" })
        let transport = FakeTransport()
        let audio = RecordingDropInAudio()
        let owner = FixedOwnerCheck(check)
        let clock = Shared(Date(timeIntervalSince1970: 1_000_000))
        let model = KidsListenModel(
            client: client,
            admin: admin,
            transport: transport,
            audio: audio,
            session: RecordingPlayerAudioSession(),
            permission: FixedMicPermission(true),
            ownerCheck: owner,
            phoneID: { "ios-7f3a" },
            now: { clock.current }
        )
        return Rig(model: model, house: house, transport: transport, audio: audio, check: owner, admin: admin, clock: clock)
    }

    private func settle(_ done: @MainActor () -> Bool, _ what: String, file: StaticString = #filePath, line: UInt = #line) async {
        await settleOnWall(done, what, file: file, line: line)
    }

    private func say(_ rig: Rig, _ text: String) {
        rig.transport.events.current?.text(text)
    }

    private static let nursery = KidsRoom(roomID: "nursery", name: "Nursery")

    /// Start, and get the house's `listen_start`.
    private func live(_ rig: Rig, _ room: KidsRoom = KidsListenTests.nursery) async {
        await rig.model.start(room)
        await settle({ rig.transport.events.current != nil }, "the socket opened")
        say(rig, #"{"type":"dropin_start","peer_room":"nursery","audio_sample_rate":16000,"full_duplex":true}"#)
        say(rig, #"{"type":"listen_start","room_id":"nursery","room_name":"Nursery","chime":true,"expires_at":"2026-12-07T20:30:00+00:00","limit_sec":1800}"#)
        await settle({ rig.model.state == .live && rig.model.deadline != nil }, "live")
    }

    // MARK: - the phone's own check, before every start

    func testNothingOpensUntilThePhonesOwnCheckSaysYes() async {
        let rig = rig(check: .notConfirmed)
        await rig.model.start(Self.nursery)
        XCTAssertEqual(rig.model.state, .failed(note: KidsListenStrings.notConfirmed))
        XCTAssertEqual(rig.check.asked, [KidsListenStrings.confirmReason("Nursery")])
        XCTAssertNil(rig.transport.last, "a socket opened without the phone's unlock")
        XCTAssertEqual(rig.audio.starts, 0, "the microphone opened without the phone's unlock")
        XCTAssertEqual(rig.house.reads("/api/satellites/nursery/dropin/phone-info"), 0)
        XCTAssertNil(PlayerMicArbiter.shared.holder())
    }

    func testAPhoneWithNoPasscodeCantListen() async {
        let rig = rig(check: .noPasscode)
        await rig.model.start(Self.nursery)
        XCTAssertEqual(rig.model.state, .failed(note: KidsListenStrings.noPasscode))
        XCTAssertNil(rig.transport.last)
    }

    func testEveryStartAsksAgain() async {
        let rig = rig()
        await live(rig)
        rig.model.end()
        XCTAssertEqual(rig.model.state, .ended(note: KidsListenStrings.youEnded))
        await rig.model.start(Self.nursery)
        XCTAssertEqual(rig.check.asked.count, 2, "the second start went without asking")
    }

    func testARoomThePhoneMayNotListenToYetIsNeverAskedOrOpened() async {
        let rig = rig()
        await rig.model.start(KidsRoom(roomID: "nursery", name: "Nursery", allowed: false, code: "parent_device_unconfirmed"))
        XCTAssertEqual(rig.model.state, .failed(note: KidsListenStrings.refusal("parent_device_unconfirmed")))
        XCTAssertTrue(rig.check.asked.isEmpty)
        XCTAssertNil(rig.transport.last)
    }

    // MARK: - the socket

    func testTheSocketGoesToTheCoreWithTheTokenAndTheDeviceKeyAndNoBearer() async throws {
        let rig = rig()
        await live(rig)
        let request = try XCTUnwrap(rig.transport.last)
        XCTAssertEqual(request.url?.absoluteString, "ws://10.0.0.42:6370/v1/kids-listen/nursery?phone_id=ios-7f3a")
        XCTAssertEqual(request.value(forHTTPHeaderField: deviceTokenHeader), "household-abc")
        XCTAssertEqual(request.value(forHTTPHeaderField: deviceKeyHeader), Self.deviceKey)
        XCTAssertNil(request.value(forHTTPHeaderField: "Authorization"), "a parent's own room went with a Bearer")
        XCTAssertEqual(rig.audio.muteCalls.first, true, "talk-back didn't start muted")
        XCTAssertTrue(rig.model.talkBackMuted)
        XCTAssertEqual(PlayerMicArbiter.shared.holder(), .dropIn)
    }

    func testWithoutADeviceKeyNothingOpens() async {
        let rig = rig(deviceKey: nil)
        await rig.model.start(Self.nursery)
        XCTAssertEqual(rig.model.state, .failed(note: KidsListenStrings.refusal("device_key_missing")))
        XCTAssertNil(rig.transport.last)
        XCTAssertNil(PlayerMicArbiter.shared.holder(), "the microphone stayed taken")
    }

    func testTheTimeLeftIsThePhonesOwnCount() async {
        let rig = rig()
        await live(rig)
        XCTAssertEqual(rig.model.secondsLeft(at: rig.clock.current), 1800)
        XCTAssertEqual(rig.model.secondsLeft(at: rig.clock.current.addingTimeInterval(90)), 1710)
        XCTAssertEqual(KidsListenStrings.timeLeft(1710), "28:30 left")
        XCTAssertEqual(rig.model.chime, true)
    }

    func testRenewIsOneTapOneFrameAndNeverByItself() async {
        let rig = rig()
        await live(rig)
        say(rig, #"{"type":"listen_expiring","expires_at":"x","seconds_left":60}"#)
        await settle({ rig.model.expiring }, "expiring")
        XCTAssertEqual(rig.model.secondsLeft(at: rig.clock.current), 60)
        XCTAssertFalse(rig.transport.link.text.current.contains(KidsListenFrame.renew), "renewed by itself")
        rig.model.renew()
        rig.model.renew()
        XCTAssertEqual(rig.transport.link.text.current.filter { $0 == KidsListenFrame.renew }.count, 1)
        rig.clock.set(rig.clock.current.addingTimeInterval(30))
        say(rig, #"{"type":"listen_renewed","expires_at":"x","limit_sec":1800}"#)
        await settle({ !rig.model.renewing }, "renewed")
        XCTAssertFalse(rig.model.expiring)
        XCTAssertEqual(rig.model.secondsLeft(at: rig.clock.current), 1800, "30 minutes from now, not added on top")
    }

    func testARefusedRenewSaysWhyAndTheEndKeepsIt() async {
        let rig = rig()
        await live(rig)
        rig.model.renew()
        say(rig, #"{"type":"listen_renew_refused","code":"not_allowed"}"#)
        await settle({ rig.model.renewNote != nil }, "refused")
        XCTAssertEqual(rig.model.renewNote, "Not renewed. Only this room's parents and admins can listen in.")
        say(rig, #"{"type":"dropin_end","reason":"ended"}"#)
        await settle({ !rig.model.state.isBusy }, "ended")
        XCTAssertEqual(rig.model.state, .ended(note: "Not renewed. Only this room's parents and admins can listen in."))
    }

    func testTimeUpSaysSo() async {
        let rig = rig()
        await live(rig)
        say(rig, #"{"type":"listen_time_up"}"#)
        say(rig, #"{"type":"dropin_end","reason":"time_limit"}"#)
        await settle({ !rig.model.state.isBusy }, "ended")
        XCTAssertEqual(rig.model.state, .ended(note: KidsListenStrings.timeUp))
        XCTAssertEqual(rig.audio.stops, 1)
        XCTAssertNil(PlayerMicArbiter.shared.holder())
    }

    /// `listen_stopped`: the house's `detail` as written; the 1008 close
    /// that follows changes nothing.
    func testListenStoppedShowsTheHousesWordsAsWritten() async {
        let rig = rig()
        await live(rig)
        let events = rig.transport.events.current
        say(rig, #"{"type":"listen_stopped","code":"not_allowed","detail":"You're no longer a parent for the Nursery, so listening stopped."}"#)
        await settle({ !rig.model.state.isBusy }, "stopped")
        events?.closed()
        events?.failed(nil)
        for _ in 0..<50 { await Task.yield() }
        XCTAssertEqual(rig.model.state, .ended(note: "You're no longer a parent for the Nursery, so listening stopped."))
    }

    /// A muted room: the house's `detail` is shown (a mid-listen mute and a
    /// refused start both send `listen_stopped`), else the drop-in words.
    func testListenStoppedForAMutedRoomShowsTheDetailElseTheFallback() async {
        for (frame, note) in [
            (#"{"type":"listen_stopped","code":"target_muted","detail":"That room's microphone is muted."}"#,
             "That room's microphone is muted."),
            (#"{"type":"listen_stopped","code":"target_muted","detail":"The microphones in that room are muted."}"#,
             "The microphones in that room are muted."),
            (#"{"type":"listen_stopped","code":"target_muted"}"#, "That room's microphone is muted."),
        ] {
            let rig = rig()
            await live(rig)
            say(rig, frame)
            await settle({ !rig.model.state.isBusy }, "stopped")
            XCTAssertEqual(rig.model.state, .ended(note: note), frame)
        }
    }

    func testListenStoppedWithoutWordsFallsBackToTheCodesWords() async {
        let rig = rig()
        await rig.model.refresh()
        await live(rig)
        say(rig, #"{"type":"listen_stopped","code":"not_kids_room"}"#)
        await settle({ !rig.model.state.isBusy }, "stopped")
        XCTAssertEqual(rig.model.state, .ended(note: KidsListenStrings.refusal("not_kids_room")))
        XCTAssertFalse(rig.model.rooms.contains { $0.roomID == "nursery" }, "an unmarked room is hidden")
    }

    func testEveryRefusalCodeHasWords() async {
        let table: [String: String] = [
            "not_home_network": "Listening in works only on your home Wi-Fi.",
            "device_key_missing": "Register this phone with the house again.",
            "shared_screen": "A shared screen can't listen in.",
            "not_allowed": "Only this room's parents and admins can listen in.",
            "parent_device_unconfirmed":
                "Ask an admin to allow this phone (Settings › Household › Rooms › the room › Settings › Kids' room).",
            "log_unavailable": "Try again in a moment.",
            "unavailable": "Try again in a moment.",
            "target_offline": DropInStrings.refusal("target_offline"),
            "target_busy": DropInStrings.refusal("target_busy"),
            "unauthorized": DropInStrings.refusal("unauthorized"),
            "setup_required": DropInStrings.refusal("setup_required"),
        ]
        for (code, words) in table {
            XCTAssertEqual(KidsListenStrings.refusal(code), words, code)
            XCTAssertFalse(KidsListenStrings.refusal(code).hasPrefix("refused:"), code)
        }
        let rig = rig()
        await rig.model.start(Self.nursery)
        await settle({ rig.transport.events.current != nil }, "opened")
        say(rig, #"{"type":"error","code":"not_home_network"}"#)
        await settle({ !rig.model.state.isBusy }, "refused")
        XCTAssertEqual(rig.model.state, .failed(note: "Listening in works only on your home Wi-Fi."))
        XCTAssertNil(PlayerMicArbiter.shared.holder())
    }

    func testEndTellsTheHouse() async {
        let rig = rig()
        await live(rig)
        rig.model.setTalkBackMuted(false)
        XCTAssertEqual(rig.audio.muteCalls.last, false)
        rig.model.end()
        XCTAssertTrue(rig.transport.link.text.current.contains(KidsListenFrame.end))
        XCTAssertEqual(rig.transport.link.closes.current, 1)
        XCTAssertEqual(rig.model.state, .ended(note: KidsListenStrings.youEnded))
    }

    /// K-2 (Testing 160): the listen log is read again once a listen ends.
    func testTheLogIsReadAgainAfterAListenEnds() async {
        let rig = rig()
        await rig.model.loadLog()
        let before = rig.house.reads("/api/kids-rooms/log")
        await live(rig)
        await settle({ rig.house.reads("/api/kids-rooms/log") > before }, "the log was read when it went live")
        rig.house.log.set(#"{"entries":[{"id":4,"kind":"listen","room_id":"nursery","room_name":"Nursery","person_name":"Sam","device_name":"Sam's iPhone","as_admin":false,"chime":true,"started_at":"2026-12-07T20:00:00+00:00","expires_at":"2026-12-07T20:30:00+00:00","ended_at":"2026-12-07T20:05:00+00:00","end_reason":"not_kids_room","renewals":0,"live":false}],"can_clear":false}"#)
        rig.model.end()
        await settle({ rig.model.log.count == 1 }, "the log was read again")
        XCTAssertGreaterThan(rig.house.reads("/api/kids-rooms/log"), before)
        XCTAssertEqual(KidsListenStrings.logDetail(rig.model.log[0]),
                       "on Sam's iPhone · chime on · stopped: no longer a kids' room")
    }

    /// K-4 (Testing 160): a code this phone doesn't know is a plain
    /// sentence, never the code.
    func testAnUnknownCodeIsAPlainSentence() {
        XCTAssertEqual("The house couldn't start listening in.", KidsListenStrings.refusal("something_new"))
        XCTAssertFalse(KidsListenStrings.refusal("something_new").contains("something_new"))
        XCTAssertEqual("The house didn't renew listening in.", KidsListenStrings.renewRefused("something_new"))
        XCTAssertEqual("Not renewed. Try again in a moment.", KidsListenStrings.renewRefused("unavailable"))
        XCTAssertEqual("ended", KidsListenStrings.endReason("something_new"))
        XCTAssertEqual("stopped: no longer a kids' room", KidsListenStrings.endReason("not_kids_room"))
    }

    /// K-1 (Testing 160): the drop-in sheet's title is the room's name.
    func testTheDropInTitleIsTheRoomsName() {
        XCTAssertEqual("Bench Room", DropInStrings.title(room: "bench", name: "Bench Room"))
        XCTAssertEqual("hung up Bench Room", RoomsStrings.hungUp(DropInStrings.title(room: "bench", name: "Bench Room")))
        XCTAssertEqual("living room", DropInStrings.title(room: "living_room", name: "living_room"))
        XCTAssertEqual("living room", DropInStrings.title(room: "living_room", name: nil))
    }

    // MARK: - the list and the admin's Bearer

    func testTheListIsThePhonesAndOnlyAdminOnlyRoomsGoWithTheBearer() async throws {
        let rig = rig()
        await rig.model.refresh()
        XCTAssertEqual(rig.model.rooms.map(\.roomID), ["nursery"], "signed out: the phone's list only")

        let signedIn = await rig.admin.signIn(password: "pw", label: "phone")
        XCTAssertEqual(signedIn, .ok)
        await rig.model.refresh()
        XCTAssertEqual(rig.model.rooms.map(\.roomID), ["nursery", "den"])
        XCTAssertEqual(rig.model.rooms.map(\.asAdmin), [false, true])

        await live(rig, rig.model.rooms[0])
        XCTAssertNil(rig.transport.last?.value(forHTTPHeaderField: "Authorization"), "a parent's own room took the Bearer")
        rig.model.end()

        await rig.model.start(rig.model.rooms[1])
        await settle({ rig.transport.opened.current.count == 2 }, "the admin's socket")
        let request = try XCTUnwrap(rig.transport.last)
        XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer " + String(repeating: "a", count: 64))
        XCTAssertEqual(request.value(forHTTPHeaderField: deviceKeyHeader), Self.deviceKey)
    }

    func testAnAdminOnlyRoomWithNoSessionDoesNotOpen() async {
        let rig = rig()
        await rig.model.start(KidsRoom(roomID: "den", name: "Den", asAdmin: true))
        XCTAssertEqual(rig.model.state, .failed(note: KidsListenStrings.refusal("admin_signed_out")))
        XCTAssertNil(rig.transport.last)
    }

    func testTheReadsCarryTheDeviceKey() async {
        let rig = rig()
        await rig.model.refresh()
        await rig.model.loadLog()
        let keys = rig.house.seen.current.filter { $0.path.hasPrefix("/api/kids-rooms") }.map(\.key)
        XCTAssertEqual(keys, [Self.deviceKey, Self.deviceKey])
    }

    func testTheLogIsHiddenOnA403() async {
        let rig = rig()
        rig.house.log.set(#"{"entries":[{"id":3,"kind":"listen","room_id":"nursery","room_name":"Nursery","person_name":"Sam","device_name":"Sam's iPhone","as_admin":false,"chime":true,"started_at":"2026-12-07T20:00:00.123456+00:00","expires_at":"2026-12-07T20:30:00+00:00","ended_at":null,"end_reason":null,"renewals":1,"live":true}],"can_clear":false}"#)
        await rig.model.loadLog()
        XCTAssertFalse(rig.model.logHidden)
        XCTAssertEqual(rig.model.log.count, 1)
        let entry = rig.model.log[0]
        XCTAssertNotNil(entry.startedAt)
        XCTAssertEqual(KidsListenStrings.logLine(entry), "Sam listened to Nursery")
        XCTAssertEqual(KidsListenStrings.logDetail(entry), "on Sam's iPhone · listening now · renewed 1 time · chime on")

        rig.house.logStatus.set(403)
        await rig.model.loadLog()
        XCTAssertTrue(rig.model.logHidden)
        XCTAssertTrue(rig.model.log.isEmpty)
    }

    // MARK: - the parts

    func testMineParsing() throws {
        let data = Data(#"{"rooms":[{"room_id":"nursery","name":"  Nursery\n","chime":false,"allowed":false,"code":"parent_device_unconfirmed"},{"room_id":"../x","name":"Bad","allowed":true}],"reason":null,"limit_sec":1800}"#.utf8)
        let mine = try XCTUnwrap(KidsRoomsMine.parse(data))
        XCTAssertEqual(mine.rooms, [KidsRoom(roomID: "nursery", name: "Nursery", chime: false, allowed: false, code: "parent_device_unconfirmed")])
        let empty = try XCTUnwrap(KidsRoomsMine.parse(Data(#"{"rooms":[],"reason":"shared_screen","limit_sec":1800}"#.utf8)))
        XCTAssertEqual(empty.reason, "shared_screen")
    }

    func testTheSocketAddress() {
        XCTAssertEqual(
            kidsListenSocketURL(house: "https://domovoi.lan", info: DropInPhoneInfo(domovoiPort: 6370), roomID: "nursery", phoneID: nil),
            "wss://domovoi.lan:6370/v1/kids-listen/nursery"
        )
        XCTAssertNil(
            kidsListenSocketURL(house: "http://10.0.0.42:6369", info: DropInPhoneInfo(domovoiHost: "10.0.0.99"), roomID: "nursery", phoneID: nil),
            "another host: the credentials never go there"
        )
        XCTAssertNil(kidsListenSocketURL(house: "http://10.0.0.42:6369", info: DropInPhoneInfo(), roomID: "../x", phoneID: nil))
    }

    func testTheDeviceKeyGoesOnTheListenSocketOnTheCoresPortOnly() {
        let keys = DeviceKeyStore()
        _ = keys.rememberDeviceKey(Self.deviceKey, for: server)
        let server = server
        let lock = HouseholdLock()
        let c = DomovoiClient(
            book: ServerBook(activeServer: { server }, tokenForServer: { _ in "household-abc" },
                             deviceKeyForServer: { keys.deviceKey(for: $0) }),
            gate: AdmitsAnyServer(),
            lock: lock,
            configuration: StubURLProtocol.session(timeout: nil)
        )
        func key(_ url: String) -> String? { c.webSocketUpgrade(url)?.mint()?.value(forHTTPHeaderField: deviceKeyHeader) }
        XCTAssertEqual(key("ws://10.0.0.42:6370/v1/kids-listen/nursery?phone_id=ios-1"), Self.deviceKey)
        XCTAssertNil(key("ws://10.0.0.42:6370/v1/dropin/nursery"), "the drop-in socket never carries it")
        XCTAssertNil(key("ws://10.0.0.99:6370/v1/kids-listen/nursery"), "another host")
        XCTAssertNil(key("ws://10.0.0.42:6370/v1/kids-listen/../ws"), "not a room id")
        XCTAssertTrue(DeviceKeyRoutes.carries("/api/kids-rooms/mine"))
        XCTAssertTrue(DeviceKeyRoutes.carries("/api/kids-rooms/log"))
        lock.setRoomModeActive(true)
        XCTAssertNil(key("ws://10.0.0.42:6370/v1/kids-listen/nursery"), "never in room mode")
    }

    // MARK: - drop-in to a kids' room

    func testCallingAKidsRoomSaysWhatToDoInstead() {
        XCTAssertEqual(
            DropInStrings.refusal("kids_room", room: "Nursery"),
            "Nursery is a kids' room. Only its parents or an admin can listen in, from the Listen in screen."
        )
        XCTAssertEqual(DropInStrings.refusal("target_busy", room: "Nursery"), DropInStrings.refusal("target_busy"))
    }

    // MARK: - R8-IOS-CALLS-2: the house's numbers, before any arithmetic

    /// `limit_sec` and `seconds_left` of Int.max (or 1e30) used to reach
    /// `Int(_:)` and `Date` math and trap; now they land on a day's cap.
    func testAHugeLimitOrSecondsLeftNeverReachesTheArithmetic() async {
        let huge = KidsListenFrame.parse(#"{"type":"listen_start","limit_sec":9223372036854775807}"#)
        XCTAssertEqual(huge?.limitSec, HouseSeconds.ceiling)
        let bigDouble = KidsListenFrame.parse(#"{"type":"listen_expiring","seconds_left":1e30}"#)
        XCTAssertEqual(bigDouble?.secondsLeft, HouseSeconds.ceiling)
        XCTAssertEqual(KidsListenFrame.parse(#"{"type":"x","seconds_left":-5}"#)?.secondsLeft, 0)
        XCTAssertNil(KidsListenFrame.parse(#"{"type":"x","seconds_left":true}"#)?.secondsLeft, "a Boolean is not a number")
        XCTAssertNil(KidsListenFrame.parse(#"{"type":"x","limit_sec":0}"#)?.limitSec, "no limit shown for a non-limit")

        let rig = rig()
        await live(rig)
        say(rig, #"{"type":"listen_renewed","expires_at":"x","limit_sec":9223372036854775807}"#)
        await settle({ rig.model.secondsLeft(at: rig.clock.current) == HouseSeconds.ceiling }, "the capped renewal")
        say(rig, #"{"type":"listen_expiring","expires_at":"x","seconds_left":9223372036854775807}"#)
        await settle({ rig.model.expiring }, "expiring")
        XCTAssertEqual(rig.model.secondsLeft(at: rig.clock.current), HouseSeconds.ceiling)
        XCTAssertEqual(rig.model.secondsLeft(at: Date.distantFuture), 0, "a clock far off is no crash either")
    }

    func testTheRoomsListsHugeLimitIsTheUsualHalfHour() throws {
        let data = Data(#"{"rooms":[],"reason":null,"limit_sec":9223372036854775807}"#.utf8)
        let mine = try XCTUnwrap(KidsRoomsMine.parse(data))
        XCTAssertEqual(mine.limitSec, HouseSeconds.ceiling)
        let odd = try XCTUnwrap(KidsRoomsMine.parse(Data(#"{"rooms":[],"limit_sec":"soon"}"#.utf8)))
        XCTAssertEqual(odd.limitSec, 1800)
    }
}

/// The kids' room itself: a room-mode phone shows who is listening.
final class KidsListenRoomTests: XCTestCase {

    func testDropinStartCarriesListenIn() {
        let frame = RoomProtocol.parse(#"{"type":"dropin_start","peer_room":"phone-ios-1","peer_label":"Sam","audio_sample_rate":16000,"full_duplex":true,"listen_in":true,"listener":"Sam"}"#)
        XCTAssertEqual(frame, .dropinStart(peerRoom: "phone-ios-1", peerLabel: "Sam", sampleRate: 16_000, fullDuplex: true,
                                           awaitReady: false, listenIn: true, listener: "Sam"))
        let plain = RoomProtocol.parse(#"{"type":"dropin_start","peer_room":"office","audio_sample_rate":16000,"full_duplex":true}"#)
        XCTAssertEqual(plain, .dropinStart(peerRoom: "office", peerLabel: nil, sampleRate: 16_000, fullDuplex: true, awaitReady: false))
    }

    func testTheWords() {
        XCTAssertEqual(KidsListenStrings.someoneIsListening("Sam"), "Sam is listening")
        XCTAssertEqual(KidsListenStrings.someoneIsListening(nil), "Someone is listening")
        XCTAssertEqual(KidsListenStrings.someoneIsListening("  \u{0007} "), "Someone is listening")
        XCTAssertEqual(KidsListenStrings.listeningInStatus("Sam"), "Listening in: Sam")
    }

    /// The status line says it over every other line, muted included.
    func testTheStatusLineSaysListeningIn() {
        var s = RoomStatus(link: .ready, phase: .call, muted: true, peerRoom: "Sam", listenIn: true, listener: "Sam")
        XCTAssertEqual(RoomStatusText.detail(s, running: true, wakeWord: "domovoi"), "Listening in: Sam")
        s.listenIn = false
        XCTAssertEqual(RoomStatusText.detail(s, running: true, wakeWord: "domovoi"), RoomStatusText.mutedLine)
    }
}
