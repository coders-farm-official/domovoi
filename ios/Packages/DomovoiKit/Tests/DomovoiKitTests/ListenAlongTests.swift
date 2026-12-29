import Foundation
import Synchronization
import XCTest
@testable import DomovoiKit

/// Listening along (1.5.0, LISTEN-ALONG.md): when Join is offered, the join,
/// the heartbeat's answers, the stream's reconnect, the controls on the host
/// room, the lock screen, and the rule with the phone's own player.
@MainActor
final class ListenAlongTests: XCTestCase {

    private let server = "http://10.0.0.42:6369"
    private let stream = "http://10.0.0.42:8051"

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    // MARK: - the rig

    /// A house: answers per path, and what was posted.
    final class House: @unchecked Sendable {
        let answers = Mutex<[String: [StubURLProtocol.Answer]]>([:])
        /// Called (on the stub's thread, after the answer is chosen and before
        /// it is returned) for every request that isn't the health check. A
        /// test blocks one here to hold a read in flight.
        private let hookLock = NSLock()
        private var hookBody: (@Sendable (String) -> Void)?
        var hook: (@Sendable (String) -> Void)? {
            get { hookLock.lock(); defer { hookLock.unlock() }; return hookBody }
            set { hookLock.lock(); defer { hookLock.unlock() }; hookBody = newValue }
        }

        func on(_ path: String, _ answer: StubURLProtocol.Answer...) {
            answers.withLock { $0[path, default: []].append(contentsOf: answer) }
        }

        func install() {
            StubURLProtocol.dispatch { [self] request in
                let path = request.url?.path ?? ""
                if path == "/api/health", let url = request.url,
                   let parts = URLComponents(url: url, resolvingAgainstBaseURL: false) {
                    let challenge = (parts.queryItems ?? []).first { $0.name == "challenge" }?.value
                    return .json((try? TestIdentity.real.healthBody(challenge: challenge)) ?? "{}")
                }
                let chosen = answers.withLock { all -> StubURLProtocol.Answer in
                    guard var list = all[path], !list.isEmpty else {
                        return path == "/api/music/now-playing" ? .json("[]") : .json("{}")
                    }
                    // The last answer stays for every later request.
                    let first = list.count > 1 ? list.removeFirst() : list[0]
                    all[path] = list
                    return first
                }
                hook?(path)
                return chosen
            }
        }
    }

    final class Waits: Sendable {
        private let seen = Mutex<[Double]>([])
        func add(_ sec: Double) { seen.withLock { $0.append(sec) } }
        var all: [Double] { seen.withLock { $0 } }
    }

    private struct Rig {
        let model: ListenAlongModel
        let audio: RecordingListenAlongAudio
        let session: RecordingPlayerAudioSession
        let lock: RecordingNowPlayingPublisher
        let waits: Waits
    }

    private func rig(
        _ house: House,
        deviceID: @escaping @MainActor () -> String = { "ios-0011223344556677" }
    ) -> Rig {
        house.install()
        let store = InMemoryShellStore(serverURL: server, token: "household-abc")
        store.trustServer(server, identity: TestIdentity.real.pin)
        let container = AppContainer(
            store: store,
            vault: TokenVault(items: InMemoryKeychain()),
            lock: HouseholdLock(),
            clock: { 0 },
            configuration: StubURLProtocol.session(timeout: 1)
        )
        let audio = RecordingListenAlongAudio()
        let session = RecordingPlayerAudioSession()
        let lock = RecordingNowPlayingPublisher()
        let waits = Waits()
        // The heartbeat loop and the reconnect wait here: the tests drive
        // beats by hand, so a loop's wait never returns.
        let model = ListenAlongModel(
            client: container.client,
            deviceID: deviceID,
            audio: audio,
            session: session,
            lockScreen: lock,
            wait: { sec in
                waits.add(sec)
                if sec >= 5 { try await Task.sleep(for: .seconds(3600)) }
            },
            // The now-playing poll runs on a REAL wait (a short one, so real
            // sleeps fire and are cancelled mid-sleep by hand-offs and by the
            // teardown), as in the app.
            pollWait: { _ in try await Task.sleep(for: .milliseconds(50)) }
        )
        // No heartbeat, reconnect or poll task outlives its test.
        addTeardownBlock { @MainActor in model.abandon() }
        return Rig(model: model, audio: audio, session: session, lock: lock, waits: waits)
    }

    private func joined(_ room: String = "kitchen", host: String = "kitchen", url: String? = nil, state: String = "play") -> StubURLProtocol.Answer {
        .json("""
        {"room_id":"\(room)","host_room":"\(host)","stream_url":"\(url ?? stream)","state":"\(state)",
         "group":null,"listeners":[{"device_id":"ios-0011223344556677","name":"Sam's phone"}],"heartbeat_sec":15}
        """)
    }

    private func beat(listening url: String? = nil, state: String = "play", host: String = "kitchen") -> StubURLProtocol.Answer {
        .json("""
        {"listening":true,"room_id":"kitchen","host_room":"\(host)","stream_url":"\(url ?? stream)",
         "state":"\(state)","listeners":[],"heartbeat_sec":15}
        """)
    }

    private func notListening(_ reason: String, _ message: String) -> StubURLProtocol.Answer {
        .json(#"{"listening":false,"reason":"\#(reason)","message":"\#(message)"}"#)
    }

    private func posted(_ path: String) -> [String] {
        StubURLProtocol.recorded
            .filter { $0.url?.path == path && $0.httpMethod == "POST" }
            .map { String(data: $0.httpBody ?? Data(), encoding: .utf8) ?? "" }
    }

    private func settleUntil(_ done: @MainActor () -> Bool, _ what: String, file: StaticString = #filePath, line: UInt = #line) async {
        await settleOnWall(done, what, file: file, line: line)
    }

    // MARK: - when Join is offered

    private func room(_ state: String?, stream: String? = "http://10.0.0.42:8051") -> NowPlayingRoom {
        NowPlayingRoom(roomID: "kitchen", state: state, song: NowPlayingSong(title: "Hey Jude"), streamURL: stream)
    }

    func testJoinIsOfferedOnlyForAPlayingOrPausedRoomWithAStreamToAPairedPhoneAtHome() {
        // (Casting the phone's own queue doesn't hide it: joining lets the
        // cast go, PlayerModel.handOverForListening().)
        XCTAssertTrue(ListenAlongRules.mayJoin(room("play"), paired: true, canPlay: true))
        XCTAssertTrue(ListenAlongRules.mayJoin(room("pause"), paired: true, canPlay: true))
        XCTAssertFalse(ListenAlongRules.mayJoin(room("stop"), paired: true, canPlay: true), "nothing playing")
        XCTAssertFalse(ListenAlongRules.mayJoin(room(nil), paired: true, canPlay: true))
        XCTAssertFalse(ListenAlongRules.mayJoin(room("play", stream: nil), paired: true, canPlay: true), "no stream")
        XCTAssertFalse(ListenAlongRules.mayJoin(room("play"), paired: false, canPlay: true), "a guest never joins")
        XCTAssertFalse(ListenAlongRules.mayJoin(room("play"), paired: true, away: true, canPlay: true), "home only")
        XCTAssertFalse(ListenAlongRules.mayJoin(room("play"), paired: true, canPlay: false), "no engine")
    }

    func testNowPlayingCarriesTheStreamAndTheListeners() throws {
        let rooms = try JSONDecoder().decode([NowPlayingRoom].self, from: Data("""
        [{"room_id":"kitchen","state":"play","stream_url":"http://10.0.0.42:8051",
          "listeners":[{"device_id":"ios-1","name":"Sam's phone"}]},
         {"room_id":"den","state":"stop"}]
        """.utf8))
        XCTAssertEqual("http://10.0.0.42:8051", rooms[0].streamURL)
        XCTAssertEqual([ListenAlongListener(deviceID: "ios-1", name: "Sam's phone")], rooms[0].listeners)
        XCTAssertNil(rooms[1].streamURL)
        XCTAssertEqual([], rooms[1].listeners)
    }

    // MARK: - the words

    func testTheCardsListenerLineIsTheWebsWords() {
        func rows(_ names: String...) -> [ListenAlongListener] {
            names.enumerated().map { ListenAlongListener(deviceID: "ios-\($0.offset)", name: $0.element) }
        }
        XCTAssertNil(ListenAlongStrings.listenersLine([]))
        XCTAssertEqual("Sam's phone is listening along", ListenAlongStrings.listenersLine(rows("Sam's phone")))
        XCTAssertEqual(
            "Sam's phone and Ana's phone are listening along",
            ListenAlongStrings.listenersLine(rows("Sam's phone", "Ana's phone"))
        )
        XCTAssertEqual(
            "Sam's phone and 2 more are listening along",
            ListenAlongStrings.listenersLine(rows("Sam's phone", "Ana's phone", "Lee's tablet"))
        )
        XCTAssertEqual("A phone is listening along", ListenAlongStrings.listenersLine(rows("  ")), "no name: A phone")
    }

    func testTheWordsMatchAndroid() {
        XCTAssertEqual("Listen along", ListenAlongStrings.join)
        XCTAssertEqual("Listen along with kitchen", ListenAlongStrings.joinLabel("kitchen"))
        XCTAssertEqual("Listening along with kitchen", ListenAlongStrings.listeningWith("kitchen"))
        XCTAssertEqual("Joining kitchen…", ListenAlongStrings.joiningWith("kitchen"))
        XCTAssertEqual("Reconnecting…", ListenAlongStrings.reconnecting)
        XCTAssertEqual("Leave", ListenAlongStrings.leave)
        XCTAssertEqual("Couldn't listen along in kitchen.", ListenAlongStrings.couldNotJoin("kitchen"))
    }

    func testTheBackoffAndTheHeartbeatPeriod() {
        XCTAssertEqual([1, 2, 4, 8, 8], (1...5).map { ListenAlongRules.reconnectDelaySec(attempt: $0) })
        XCTAssertEqual(15, ListenAlongRules.heartbeatSec(15))
        XCTAssertEqual(15, ListenAlongRules.heartbeatSec(nil))
        XCTAssertEqual(5, ListenAlongRules.heartbeatSec(0.5))
        XCTAssertEqual(30, ListenAlongRules.heartbeatSec(900))
    }

    // MARK: - join

    func testJoiningPostsTheRoomAndTheDevicePlaysTheStreamAndTakesTheLockScreen() async {
        let house = House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/now-playing", .json(#"[{"room_id":"kitchen","state":"play","song":{"title":"Hey Jude","artist":"The Beatles"},"track_id":7}]"#))
        let r = rig(house)
        var paused = 0
        r.model.pauseLocal = { paused += 1 }

        let ok = await r.model.joinNow("kitchen")

        XCTAssertTrue(ok)
        XCTAssertEqual([#"{"device_id":"ios-0011223344556677","room_id":"kitchen"}"#], posted("/api/music/listen/join"))
        XCTAssertEqual(.listening, r.model.phase)
        XCTAssertEqual("kitchen", r.model.hostRoom)
        XCTAssertEqual([URL(string: stream)!], r.audio.started, "the stream, once, no seek")
        XCTAssertEqual([.music], r.session.activations)
        XCTAssertEqual(1, paused, "joining pauses the phone's own player")
        XCTAssertEqual([.play, .pause, .togglePlayPause, .nextTrack, .previousTrack], r.lock.enabled)
        XCTAssertNotNil(r.lock.handler)
        await settleUntil({ r.model.song?.title == "Hey Jude" }, "now playing")
        XCTAssertEqual("Hey Jude", r.lock.latest?.title)
        XCTAssertEqual("The Beatles · with kitchen", r.lock.latest?.artist)
        XCTAssertEqual(false, r.lock.latest?.scrubbable, "a room has no seek")
        XCTAssertTrue(r.waits.all.contains(15), "the heartbeat waits heartbeat_sec")
    }

    // MARK: - the device id is per house, read for each join

    /// The phone's id at the house it is at: the shell reads it live, so a
    /// house switch (or a fresh start) changes it between joins.
    private final class LiveID: @unchecked Sendable {
        private let value = Mutex<String>("")
        init(_ first: String) { value.withLock { $0 = first } }
        var current: String {
            get { value.withLock { $0 } }
            set { value.withLock { $0 = newValue } }
        }
    }

    func testAChangedIdBetweenTwoJoinsIsTheOneTheSecondJoinSends() async {
        let house = House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/listen/leave", .json("{}"))
        let id = LiveID("ios-old")
        let r = rig(house, deviceID: { id.current })
        let first = await r.model.joinNow("kitchen")
        XCTAssertTrue(first)
        await r.model.leaveNow()
        // Another house, where this phone started fresh: a new id.
        id.current = "ios-fresh"
        let second = await r.model.joinNow("kitchen")
        XCTAssertTrue(second)
        XCTAssertEqual(
            [#"{"device_id":"ios-old","room_id":"kitchen"}"#, #"{"device_id":"ios-fresh","room_id":"kitchen"}"#],
            posted("/api/music/listen/join")
        )
    }

    func testASessionsHeartbeatAndLeaveKeepTheIdItJoinedWith() async {
        let house = House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/listen/heartbeat", beat())
        house.on("/api/music/listen/leave", .json("{}"))
        let id = LiveID("ios-old")
        let r = rig(house, deviceID: { id.current })
        await r.model.joinNow("kitchen")
        // The live id changes mid-session (started fresh here): this session
        // is still the old id's row at the house.
        id.current = "ios-fresh"
        await r.model.beat()
        await r.model.leaveNow()
        XCTAssertEqual([#"{"device_id":"ios-old"}"#], posted("/api/music/listen/heartbeat"))
        XCTAssertEqual([#"{"device_id":"ios-old"}"#], posted("/api/music/listen/leave"))
    }

    func testABlankIdDoesNotJoinAndSaysSo() async {
        let house = House()
        house.on("/api/music/listen/join", joined())
        let id = LiveID("  ")
        let r = rig(house, deviceID: { id.current })
        let ok = await r.model.joinNow("kitchen")
        XCTAssertFalse(ok)
        XCTAssertEqual([], posted("/api/music/listen/join"), "nothing is sent for a phone with no id")
        XCTAssertEqual(.idle, r.model.phase)
        XCTAssertEqual(
            "Couldn't listen along in kitchen: this phone isn't set up with this house yet.", r.model.takeToast()
        )
        XCTAssertEqual([], r.audio.started)
    }

    func testASilentRejoinPicksUpTheIdTheHouseNowKnowsThePhoneBy() async {
        let house = House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/listen/heartbeat", notListening("not_listening", "forgotten"), beat())
        let id = LiveID("ios-old")
        let r = rig(house, deviceID: { id.current })
        await r.model.joinNow("kitchen")
        // A start-fresh here: the old id has no row any more, so the house says so.
        id.current = "ios-fresh"
        await r.model.beat()
        XCTAssertEqual(
            [#"{"device_id":"ios-old","room_id":"kitchen"}"#, #"{"device_id":"ios-fresh","room_id":"kitchen"}"#],
            posted("/api/music/listen/join")
        )
        XCTAssertEqual(.listening, r.model.phase)
        await r.model.leaveNow()
        XCTAssertEqual([#"{"device_id":"ios-fresh"}"#], posted("/api/music/listen/leave"), "the new session's id")
    }

    func testAServerChangeClearsTheSessionsIdSoTheNextLeaveUsesTheLiveOne() async {
        let house = House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/listen/leave", .json("{}"))
        let id = LiveID("ios-old")
        let at = LiveID("http://10.0.0.42:6369")
        let r = rig(house, deviceID: { id.current })
        r.model.currentServer = { at.current }
        await r.model.joinNow("kitchen")
        at.current = "http://10.0.0.42:6370"
        r.model.serverChanged(to: at.current)
        XCTAssertEqual(.idle, r.model.phase)
        id.current = "ios-fresh"
        await r.model.leaveNow()
        XCTAssertEqual([#"{"device_id":"ios-fresh"}"#], posted("/api/music/listen/leave"))
    }

    func testAHeartbeatAfterTheServerMovedSendsNothingToTheNewHouse() async {
        let house = House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/listen/heartbeat", beat())
        house.on("/api/music/listen/leave", .json("{}"))
        let at = LiveID("http://10.0.0.42:6369")
        let r = rig(house)
        r.model.currentServer = { at.current }
        await r.model.joinNow("kitchen")
        // The saved server moved, and the shell has not told the model yet.
        at.current = "http://10.0.0.42:6370"
        await r.model.beat()
        XCTAssertEqual([], posted("/api/music/listen/heartbeat"))
        XCTAssertEqual(.idle, r.model.phase)
        XCTAssertEqual(1, r.audio.stops)
    }

    func testALeaveOrAControlAfterTheServerMovedSendsNothingToTheNewHouse() async {
        let house = House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/listen/leave", .json("{}"))
        house.on("/api/music/now-playing", .json("[]"))
        let at = LiveID("http://10.0.0.42:6369")
        let r = rig(house)
        r.model.currentServer = { at.current }
        await r.model.joinNow("kitchen")
        at.current = "http://10.0.0.42:6370"
        r.model.control(.pause)
        XCTAssertEqual(.idle, r.model.phase, "a control after the move ends the session and sends nothing")
        XCTAssertEqual([], StubURLProtocol.recorded.filter { $0.url?.path.contains("/transport") == true }.map { $0.url?.path })
        await r.model.joinNow("kitchen")
        at.current = "http://10.0.0.42:6371"
        await r.model.leaveNow()
        XCTAssertEqual([], posted("/api/music/listen/leave"))
        XCTAssertEqual(.idle, r.model.phase)
    }

    func testAFailedJoinWhileListeningStopsTheAudioAndFreesTheLockScreen() async {
        let house = House()
        house.on("/api/music/listen/join", joined(), .json(
            #"{"detail":{"code":"nothing_playing","message":"Nothing is playing in Den."}}"#, status: 409
        ))
        let r = rig(house)
        let first = await r.model.joinNow("kitchen")
        XCTAssertTrue(first)
        XCTAssertEqual(0, r.audio.stops)
        let second = await r.model.joinNow("den")
        XCTAssertFalse(second)
        XCTAssertEqual(.idle, r.model.phase)
        XCTAssertEqual(1, r.audio.stops, "the stream that was playing is stopped")
        XCTAssertEqual(1, r.session.deactivations)
        XCTAssertEqual([], r.lock.enabled, "the lock screen is given back")
        XCTAssertNil(r.lock.handler)
    }

    func testARefusedJoinSaysTheHousesSentenceAndStaysIdle() async {
        let house = House()
        house.on("/api/music/listen/join", .json(
            #"{"detail":{"code":"nothing_playing","message":"Nothing is playing in Kitchen."}}"#, status: 409
        ))
        let r = rig(house)
        let ok = await r.model.joinNow("kitchen")
        XCTAssertFalse(ok)
        XCTAssertEqual(.idle, r.model.phase)
        XCTAssertEqual("Nothing is playing in Kitchen.", r.model.takeToast())
        XCTAssertEqual([], r.audio.started)
        XCTAssertEqual([], r.session.activations)
    }

    func testARefusalWithNoSentenceNamesTheRoomNeverTheStatus() async {
        let house = House()
        house.on("/api/music/listen/join", .json(#"{"detail":"Not Found"}"#, status: 404))
        let r = rig(house)
        await r.model.joinNow("kitchen")
        XCTAssertEqual("Couldn't listen along in kitchen.", r.model.takeToast())
    }

    func testTheCodeIsReadFromTheStructuredDetail() {
        let failure = DomovoiError.httpError(ApiFailure(
            status: 409, message: "409: …",
            body: #"{"detail":{"code":"too_many_listeners","message":"Too many phones are listening along already."}}"#
        ))
        XCTAssertEqual(ListenAlongCode.tooManyListeners, failure.houseCode)
        XCTAssertEqual("Too many phones are listening along already.", failure.houseSentence)
    }

    // MARK: - the heartbeat

    func testAHeartbeatWithANewStreamSwitchesToIt() async {
        let house = House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/listen/heartbeat", beat(listening: "http://10.0.0.42:8052", host: "den"))
        let r = rig(house)
        await r.model.joinNow("kitchen")
        await r.model.beat()
        XCTAssertEqual([#"{"device_id":"ios-0011223344556677"}"#], posted("/api/music/listen/heartbeat"))
        XCTAssertEqual("den", r.model.hostRoom, "the music moved to the new host")
        XCTAssertEqual(
            [URL(string: stream)!, URL(string: "http://10.0.0.42:8052")!], r.audio.started, "the hand-off"
        )
    }

    // MARK: - only the house's streams play (R7-APP-2)

    /// Streams that aren't the house's (its host is 10.0.0.42).
    private let badStreams = [
        "http://10.0.0.99:8051",
        "https://10.0.0.99:8051/stream",
        "https://example.com/stream.mp3",
        "file:///var/mobile/Media/song.mp3",
        "content://media/external/audio/media/1",
        "ipod-library://item/item.mp3?id=1",
        "data:audio/mpeg;base64,AAAA",
        "javascript:alert(1)",
        "http://10.0.0.42:8051/a\nb",
        "http://10.0.0.42:8051/\u{0}",
        "http://10.0.0.42:8051/\u{7F}",
    ]

    /// A join (or, with `listening`, a heartbeat) answer playing `stream`,
    /// built as JSON so a control character in it travels escaped.
    private func answer(_ stream: String, host: String = "kitchen", listening: Bool = false) -> StubURLProtocol.Answer {
        var fields: [String: Any] = [
            "room_id": "kitchen", "host_room": host, "stream_url": stream,
            "state": "play", "listeners": [], "heartbeat_sec": 15,
        ]
        if listening { fields["listening"] = true }
        let data = (try? JSONSerialization.data(withJSONObject: fields)) ?? Data()
        return .json(String(data: data, encoding: .utf8) ?? "{}")
    }

    func testOnlyAStreamOnTheHousesOwnHostPlays() {
        for ok in ["http://10.0.0.42:8051", "https://10.0.0.42:8051/stream", "http://10.0.0.42/stream.mp3"] {
            XCTAssertEqual(URL(string: ok), ListenAlongRules.houseStream(ok, house: server), ok)
        }
        // badStreams has the control characters on the house's own host.
        for bad in badStreams + ["http://10.0.0.42:8051/a b", "http://10.0.0.42@10.0.0.99:8051/", "ftp://10.0.0.42:8051/", ""] {
            XCTAssertNil(ListenAlongRules.houseStream(bad, house: server), bad)
        }
        XCTAssertNil(ListenAlongRules.houseStream(nil, house: server), "nothing")
        XCTAssertNil(ListenAlongRules.houseStream(stream, house: nil), "no house")
        XCTAssertNil(ListenAlongRules.houseStream(stream, house: ""), "no house")
        // A house reached by name: its streams come on that name.
        XCTAssertNotNil(ListenAlongRules.houseStream("http://DOMOVOI.local:8051", house: "http://domovoi.local:6369"))
        XCTAssertNil(ListenAlongRules.houseStream(stream, house: "http://domovoi.local:6369"))
    }

    func testAJoinAnsweredWithAnotherStreamPlaysNothing() async {
        let house = House()
        for bad in badStreams { house.on("/api/music/listen/join", answer(bad)) }
        let r = rig(house)
        var paused = 0
        r.model.pauseLocal = { paused += 1 }
        for bad in badStreams {
            let ok = await r.model.joinNow("kitchen")
            XCTAssertFalse(ok, bad)
            XCTAssertEqual(.idle, r.model.phase, bad)
            XCTAssertEqual("Couldn't listen along in kitchen.", r.model.takeToast(), bad)
        }
        XCTAssertEqual(badStreams.count, posted("/api/music/listen/join").count)
        XCTAssertEqual([], r.audio.started)
        XCTAssertEqual([], r.session.activations)
        XCTAssertEqual(0, paused)
    }

    func testAHeartbeatWithAnotherStreamDoesNotSwitchThePlayer() async {
        let house = House()
        house.on("/api/music/listen/join", joined())
        for bad in badStreams { house.on("/api/music/listen/heartbeat", answer(bad, host: "den", listening: true)) }
        house.on("/api/music/listen/heartbeat", beat(listening: "http://10.0.0.42:8052", host: "den"))
        let r = rig(house)
        await r.model.joinNow("kitchen")
        for bad in badStreams {
            await r.model.beat()
            XCTAssertEqual(.listening, r.model.phase, bad)
            XCTAssertEqual([URL(string: stream)!], r.audio.started, bad)
            XCTAssertEqual(stream, r.model.streamURL, bad)
            XCTAssertEqual("kitchen", r.model.hostRoom, "nothing of a bad answer is kept: \(bad)")
        }
        XCTAssertNil(r.model.takeToast())
        // The house's own hand-off after them still switches.
        await r.model.beat()
        XCTAssertEqual([URL(string: stream)!, URL(string: "http://10.0.0.42:8052")!], r.audio.started)
        XCTAssertEqual("den", r.model.hostRoom)
    }

    func testAReJoinAnsweredWithAnotherStreamStops() async {
        let house = House()
        house.on("/api/music/listen/join", joined(), answer("file:///var/mobile/Media/song.mp3"))
        house.on("/api/music/listen/heartbeat", notListening("not_listening", "This phone isn't listening along any more."))
        let r = rig(house)
        await r.model.joinNow("kitchen")
        await r.model.beat()
        XCTAssertEqual(2, posted("/api/music/listen/join").count, "re-joined")
        XCTAssertEqual(.idle, r.model.phase)
        XCTAssertEqual("Couldn't listen along in kitchen.", r.model.takeToast())
        XCTAssertEqual([URL(string: stream)!], r.audio.started)
        XCTAssertEqual(1, r.audio.stops)
    }

    func testTheSameStreamIsNotRestarted() async {
        let house = House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/listen/heartbeat", beat(state: "pause"))
        let r = rig(house)
        await r.model.joinNow("kitchen")
        await r.model.beat()
        XCTAssertEqual(1, r.audio.started.count)
        XCTAssertTrue(r.model.isPaused, "paused from state, not from the audio")
        XCTAssertEqual(0, r.lock.latest?.rate)
    }

    func testStoppedEndsItWithTheHousesMessageAndGivesTheLockScreenBack() async {
        let house = House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/listen/heartbeat", notListening("stopped", "The music in Kitchen stopped."))
        let r = rig(house)
        var reclaimed = 0
        r.model.reclaimLockScreen = { reclaimed += 1 }
        await r.model.joinNow("kitchen")
        await r.model.beat()
        XCTAssertEqual(.idle, r.model.phase)
        XCTAssertEqual("The music in Kitchen stopped.", r.model.takeToast())
        XCTAssertEqual(1, r.audio.stops)
        XCTAssertEqual(1, r.session.deactivations)
        XCTAssertNil(r.lock.latest)
        XCTAssertEqual([], r.lock.enabled)
        XCTAssertEqual(1, reclaimed, "the phone's own player gets the lock screen back")
        XCTAssertEqual([], posted("/api/music/listen/leave"), "nothing to leave")
    }

    func testEndedSaysTheQueueRanOut() async {
        let house = House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/listen/heartbeat", notListening("ended", "The music in Kitchen finished."))
        let r = rig(house)
        await r.model.joinNow("kitchen")
        await r.model.beat()
        XCTAssertEqual("The music in Kitchen finished.", r.model.takeToast())
    }

    func testNotListeningRejoinsOnceSilentlyWhileTheRoomStillPlays() async {
        let house = House()
        house.on("/api/music/listen/join", joined(), joined())
        house.on("/api/music/listen/heartbeat", notListening("not_listening", "This phone isn't listening along any more."))
        let r = rig(house)
        await r.model.joinNow("kitchen")
        await r.model.beat()
        XCTAssertEqual(2, posted("/api/music/listen/join").count, "re-joined")
        XCTAssertEqual(.listening, r.model.phase)
        XCTAssertNil(r.model.takeToast(), "silently")
        // The second time it is said, and it stops.
        await r.model.beat()
        XCTAssertEqual(2, posted("/api/music/listen/join").count, "only once")
        XCTAssertEqual(.idle, r.model.phase)
        XCTAssertEqual("This phone isn't listening along any more.", r.model.takeToast())
    }

    func testNotListeningWhenTheRoomStoppedMeanwhileSaysTheJoinsRefusal() async {
        let house = House()
        house.on(
            "/api/music/listen/join", joined(),
            .json(#"{"detail":{"code":"nothing_playing","message":"Nothing is playing in Kitchen."}}"#, status: 409)
        )
        house.on("/api/music/listen/heartbeat", notListening("not_listening", "This phone isn't listening along any more."))
        let r = rig(house)
        await r.model.joinNow("kitchen")
        await r.model.beat()
        XCTAssertEqual(.idle, r.model.phase)
        XCTAssertEqual("Nothing is playing in Kitchen.", r.model.takeToast())
        XCTAssertEqual(1, r.audio.stops)
    }

    func testARotatedTokenEndsIt() async {
        let house = House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/listen/heartbeat", .json(#"{"detail":"Pair this phone again."}"#, status: 401))
        let r = rig(house)
        await r.model.joinNow("kitchen")
        await r.model.beat()
        XCTAssertEqual(.idle, r.model.phase)
    }

    func testAMissedHeartbeatKeepsListening() async {
        let house = House()
        house.on("/api/music/listen/join", joined())
        house.on("/api/music/listen/heartbeat", .json("{}", status: 503))
        let r = rig(house)
        await r.model.joinNow("kitchen")
        await r.model.beat()
        XCTAssertEqual(.listening, r.model.phase, "the house keeps the phone 60 s; the next beat tries again")
    }

    // MARK: - the stream drops

    func testADroppedStreamReconnectsWithABackoff() async {
        let house = House()
        house.on("/api/music/listen/join", joined())
        let r = rig(house)
        await r.model.joinNow("kitchen")
        XCTAssertFalse(r.model.reconnecting)
        r.audio.drop()
        XCTAssertTrue(r.model.reconnecting, "the bar says Reconnecting… at once")
        await settleUntil({ r.audio.started.count == 2 }, "the reconnect")
        XCTAssertTrue(r.model.reconnecting, "until sound comes back")
        r.audio.drop()
        await settleUntil({ r.audio.started.count == 3 }, "the second reconnect")
        XCTAssertEqual([1, 2], r.waits.all.filter { $0 < 5 })
        r.audio.nowPlaying()
        XCTAssertFalse(r.model.reconnecting, "sound came back")
        r.audio.drop()
        await settleUntil({ r.audio.started.count == 4 }, "after it played again")
        XCTAssertEqual([1, 2, 1], r.waits.all.filter { $0 < 5 }, "playing resets the backoff")
    }

    // MARK: - leave and the controls

    func testLeavePostsTheDeviceStopsOnlyThePhone() async {
        let house = House()
        house.on("/api/music/listen/join", joined())
        let r = rig(house)
        await r.model.joinNow("kitchen")
        let trouble = await r.model.leaveNow()
        XCTAssertNil(trouble)
        XCTAssertEqual([#"{"device_id":"ios-0011223344556677"}"#], posted("/api/music/listen/leave"))
        XCTAssertEqual(.idle, r.model.phase)
        XCTAssertEqual(1, r.audio.stops)
        XCTAssertFalse(StubURLProtocol.recorded.contains { $0.url?.path.hasPrefix("/api/music/stop") == true }, "no stop")
    }

    func testTheControlsActOnTheHostRoomAndTheLockScreenDoesTheSame() async {
        let house = House()
        house.on("/api/music/listen/join", joined("den", host: "kitchen"))
        let r = rig(house)
        await r.model.joinNow("den")
        XCTAssertEqual("den", r.model.shownRoom, "the bar names the room it joined from")
        r.model.control(.pause)
        r.model.control(.skip)
        r.lock.handler?(.previousTrack, nil)
        r.lock.handler?(.play, nil)
        r.model.control(.stop)
        await settleUntil({ StubURLProtocol.recorded.filter { $0.url?.path.hasPrefix("/api/music/") == true && $0.httpMethod == "POST" }.count >= 5 }, "four controls")
        let sent = StubURLProtocol.recorded.compactMap { $0.httpMethod == "POST" ? $0.url?.path : nil }
        XCTAssertTrue(sent.contains("/api/music/pause/kitchen"))
        XCTAssertTrue(sent.contains("/api/music/skip/kitchen"))
        XCTAssertTrue(sent.contains("/api/music/previous/kitchen"))
        XCTAssertTrue(sent.contains("/api/music/resume/kitchen"))
        XCTAssertFalse(sent.contains { $0.hasPrefix("/api/music/stop") }, "no stop on a listening phone")
    }

    func testThePhonesOwnPlaybackLeaves() async {
        let house = House()
        house.on("/api/music/listen/join", joined())
        let r = rig(house)
        await r.model.joinNow("kitchen")
        r.model.localPlaybackStarted()
        XCTAssertEqual(.idle, r.model.phase)
        await settleUntil({ !self.posted("/api/music/listen/leave").isEmpty }, "the leave")
    }

    func testTheRoomJoinedOffersLeaveFromTheRoomOrItsHost() async {
        let house = House()
        house.on("/api/music/listen/join", joined("den", host: "kitchen"))
        let r = rig(house)
        XCTAssertFalse(r.model.listeningTo("den"))
        await r.model.joinNow("den")
        XCTAssertTrue(r.model.listeningTo("den"), "the room tapped")
        XCTAssertTrue(r.model.listeningTo("kitchen"), "the host it hears")
        XCTAssertFalse(r.model.listeningTo("garage"))
        r.audio.drop()
        XCTAssertTrue(r.model.reconnecting)
        _ = await r.model.leaveNow()
        XCTAssertFalse(r.model.listeningTo("den"))
        XCTAssertFalse(r.model.reconnecting, "leaving clears it")
    }

    func testJoinIsHiddenForTheRoomAlreadyJoined() async {
        let house = House()
        house.on("/api/music/listen/join", joined())
        let r = rig(house)
        XCTAssertTrue(r.model.mayJoin(room("play"), paired: true))
        await r.model.joinNow("kitchen")
        XCTAssertFalse(r.model.mayJoin(room("play"), paired: true))
        _ = await r.model.leaveNow()
        XCTAssertTrue(r.model.mayJoin(room("play"), paired: true))
    }

    func testAnotherHouseEndsItWithoutAWord() async {
        let house = House()
        house.on("/api/music/listen/join", joined())
        let r = rig(house)
        r.model.currentServer = { self.server }
        await r.model.joinNow("kitchen")
        r.model.serverChanged(to: server)
        XCTAssertEqual(.listening, r.model.phase, "the same house")
        r.model.serverChanged(to: "http://10.0.0.43:6369")
        XCTAssertEqual(.idle, r.model.phase)
        XCTAssertEqual([], posted("/api/music/listen/leave"))
    }
}
