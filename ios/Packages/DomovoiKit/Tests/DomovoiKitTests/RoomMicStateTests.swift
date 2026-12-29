import Foundation
import XCTest
@testable import DomovoiKit

/// The Mute said to the house (`mic_state`, domovoi/mic_state.py): a muted
/// microphone is never opened for a drop-in or a listen-in, so the house has
/// to know. On fakes: a core that says `ready` only when the test does, and a
/// socket the test closes.
final class RoomMicStateTests: XCTestCase {

    private let core = RoomTestCore()
    private var engines: [RoomEngine] = []

    override func tearDown() {
        for e in engines { e.stop() }
        engines = []
        super.tearDown()
    }

    private static func ready(_ features: [String]) -> String {
        let f = features.map { "\"\($0)\"" }.joined(separator: ",")
        return #"{"type":"ready","protocol_version":"0.1","room_id":"kitchen","features":[\#(f)]}"#
    }

    private static let withMic = ["speech_pause", "health", "mic_state"]
    private static let older = ["speech_pause", "end_capture", "music_failed", "health", "log_push"]

    private struct Rig {
        let engine: RoomEngine
        let store: InMemoryRoomStore
        let transport: FakeRoomTransport
    }

    /// No script: the test says `ready` itself, on the socket it picks.
    private func rig(muted: Bool = false) -> Rig {
        let store = InMemoryRoomStore(
            enrolment: RoomEnrolment(coreURL: "http://192.168.1.30:6370", fingerprint: core.fingerprint, roomID: "kitchen", roomLabel: "Kitchen"),
            pairingToken: "ROOM-KEY", approvalCode: "111222"
        )
        store.setMuted(muted)
        let transport = FakeRoomTransport()
        let http = FakeRoomHTTP.core(core, lists: [
            "/v1/wake-base/manifest.sig": core.envelope(channel: RoomIdentity.wakeBaseChannel, manifest: [:], serial: 1),
            "/v1/wake-models/manifest.sig": core.envelope(channel: RoomIdentity.wakeModelsChannel, manifest: [:], serial: 1),
            "/v1/sounds/manifest.sig": core.envelope(channel: RoomIdentity.soundsChannel, manifest: [:], serial: 1),
        ])
        let engine = RoomEngine(parts: RoomEngineParts(
            store: store, ears: FakeRoomEarsLoader(), pcm: { ScriptedPCMSource() }, device: FixedRoomDeviceFacts(),
            directory: RoomTestKit.tempDir(), acquireMic: { {} }, micRefusal: { nil },
            http: http, transport: transport, wifi: FakeRoomWifi(),
            speaker: RoomSpeaker(output: RoomSilentSpeakerOutput()), music: FakeRoomMusic(),
            echoCanceller: true, wakeWordsMax: 5
        ))
        engines.append(engine)
        transport.bind(engine)
        return Rig(engine: engine, store: store, transport: transport)
    }

    private func waitFor(_ what: String, _ seconds: Double = 30, _ condition: () -> Bool, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(RoomTestKit.wait(seconds, condition), "never: \(what)", file: file, line: line)
    }

    /// The `n`th socket, once the hello went on it.
    private func socket(_ r: Rig, _ n: Int) throws -> FakeRoomSocket {
        waitFor("socket \(n)") { r.transport.sockets.count > n && r.transport.sockets[n].first("hello") != nil }
        return r.transport.sockets[n]
    }

    private func states(_ s: FakeRoomSocket) -> [Bool?] { s.all("mic_state").map { frame -> Bool? in
        if case .bool(let b)? = frame["muted"] { return b }
        return nil
    } }

    /// A `ready` said and handled: the engine's own `ready` flag, then the
    /// frames it sends on it (`volume_status` goes last of the ones it
    /// always sends).
    ///
    /// With `health` listed, `onReady` also sends the battery at once, but
    /// from the health queue, so it can land after anything the test does
    /// next. Wait for that report too, so a test that asks which frame went
    /// last never sees it arrive late.
    private func sayReady(_ r: Rig, _ s: FakeRoomSocket, _ features: [String]) {
        let before = s.all("volume_status").count
        let healthBefore = s.all("health").count
        s.say(Self.ready(features))
        waitFor("ready handled") { r.engine.ready && s.all("volume_status").count > before }
        if features.contains("health") {
            waitFor("the battery said at ready") { s.all("health").count > healthBefore }
        }
    }

    // MARK: - the hello

    func testTheHelloSaysItSendsMicState() throws {
        let r = rig()
        XCTAssertTrue(r.engine.start())
        let s = try socket(r, 0)
        let supports = try XCTUnwrap(s.first("hello")?["supports"])
        XCTAssertTrue(supports.serialized.contains("\"mic_state\""), supports.serialized)
        XCTAssertTrue(RoomProtocol.supports(echoCanceller: false).contains("mic_state"))
    }

    func testTheFrameIsTypeAndABooleanAndGatedOnTheFeature() {
        XCTAssertEqual(.object(["type": .string("mic_state"), "muted": .bool(true)]),
                       RoomJSON.parse(RoomProtocol.text(RoomProtocol.micState(muted: true))))
        XCTAssertEqual(.bool(false), RoomProtocol.micState(muted: false)["muted"])
        XCTAssertTrue(RoomProtocol.maySend(RoomProtocol.micState(muted: true), features: ["mic_state"]))
        XCTAssertFalse(RoomProtocol.maySend(RoomProtocol.micState(muted: true), features: ["health", "wake_claim"]))
    }

    // MARK: - after `ready`

    func testItIsSentAfterReadyOnlyWhenTheHouseListsTheFeature() throws {
        let r = rig()
        XCTAssertTrue(r.engine.start())
        let s = try socket(r, 0)
        XCTAssertEqual([], states(s), "nothing before ready")
        sayReady(r, s, Self.withMic)
        XCTAssertEqual([false], states(s), "the open microphone, said once")
    }

    func testAnOlderHouseGetsNothingNewAtReadyOrOnAMuteChange() throws {
        let r = rig()
        XCTAssertTrue(r.engine.start())
        let s = try socket(r, 0)
        sayReady(r, s, Self.older)
        r.engine.setMuted(true)
        r.engine.setMuted(false)
        XCTAssertEqual([], states(s))
        XCTAssertNil(s.first("mic_state"))
    }

    // MARK: - a change

    func testAMuteChangeSendsAFrameEachWay() throws {
        let r = rig()
        XCTAssertTrue(r.engine.start())
        let s = try socket(r, 0)
        sayReady(r, s, Self.withMic)
        r.engine.setMuted(true)
        r.engine.setMuted(false)
        r.engine.setMuted(true)
        XCTAssertEqual([false, true, false, true], states(s))
    }

    func testAMuteMadeBeforeReadyIsSaidAtReadyNotBefore() throws {
        let r = rig()
        XCTAssertTrue(r.engine.start())
        let s = try socket(r, 0)
        r.engine.setMuted(true)
        XCTAssertEqual([], states(s), "the house has not accepted this session yet")
        sayReady(r, s, Self.withMic)
        XCTAssertEqual([true], states(s))
    }

    // MARK: - restart, reconnect, off and on

    func testARestartWhileMutedSaysMutedAtTheFirstReady() throws {
        let r = rig(muted: true)  // the persisted Mute, read before any `ready`
        XCTAssertTrue(r.engine.start())
        let s = try socket(r, 0)
        sayReady(r, s, Self.withMic)
        XCTAssertEqual([true], states(s))
    }

    func testAReconnectSaysTheCurrentStateAgain() throws {
        let r = rig()
        XCTAssertTrue(r.engine.start())
        let first = try socket(r, 0)
        sayReady(r, first, Self.withMic)
        r.engine.setMuted(true)
        XCTAssertEqual([false, true], states(first))
        first.serverClose()
        let second = try socket(r, 1)
        XCTAssertEqual([], states(second), "nothing before the new ready")
        sayReady(r, second, Self.withMic)
        XCTAssertEqual([true], states(second))
    }

    func testAMuteChangedWhileTheSocketIsDownIsSaidAtTheNextReadyNeverAStaleOne() throws {
        let r = rig()
        XCTAssertTrue(r.engine.start())
        let first = try socket(r, 0)
        sayReady(r, first, Self.withMic)
        first.serverClose()
        waitFor("down") { !r.engine.ready }
        r.engine.setMuted(true)    // while down
        r.engine.setMuted(false)   // and back
        r.engine.setMuted(true)    // the state at the next ready
        XCTAssertEqual([false], states(first), "nothing goes to a closed session")
        let second = try socket(r, 1)
        r.engine.setMuted(false)
        r.engine.setMuted(true)
        XCTAssertEqual([], states(second), "still no ready on this one")
        sayReady(r, second, Self.withMic)
        XCTAssertEqual([true], states(second))
    }

    func testARoomTurnedOffAndOnSaysTheStateItIsInThen() throws {
        let r = rig()
        XCTAssertTrue(r.engine.start())
        let first = try socket(r, 0)
        sayReady(r, first, Self.withMic)
        r.engine.stop()
        r.engine.setMuted(true)  // while off: only the saved state moves
        XCTAssertEqual([false], states(first))
        XCTAssertTrue(r.store.muted)
        XCTAssertTrue(r.engine.start())
        let second = try socket(r, 1)
        sayReady(r, second, Self.withMic)
        XCTAssertEqual([true], states(second))
        // And unmuted while off, then on again.
        r.engine.stop()
        r.engine.setMuted(false)
        XCTAssertTrue(r.engine.start())
        let third = try socket(r, 2)
        sayReady(r, third, Self.withMic)
        XCTAssertEqual([false], states(third))
    }

    // MARK: - the house's last word

    /// Mute, then a quick unmute, then a late `capture_cancel` with reason
    /// `muted` (the turn that began before the first tap): the house must
    /// end up with `mic_state {muted: false}` as its last word.
    func testAMuteQuickUnmuteAndALateMutedCancelEndsWithTheCurrentState() throws {
        let r = rig()
        XCTAssertTrue(r.engine.start())
        let s = try socket(r, 0)
        sayReady(r, s, Self.withMic + ["capture_cancel", "wake_claim"])
        r.engine.setMuted(true)
        r.engine.setMuted(false)
        r.engine.tellStopped(claim: nil, utt: 7, reason: WakeClaim.muted)
        XCTAssertNotNil(s.first("capture_cancel"))
        XCTAssertEqual([false, true, false, false], states(s))
        XCTAssertEqual("mic_state", s.types().last)
        // And a late `quiet_end` the same way.
        r.engine.sendThenMicState(WakeClaim.stoppedFrame(claim: 3, revoked: true, utt: nil, reason: WakeClaim.muted) ?? [:])
        XCTAssertNotNil(s.first("quiet_end"))
        XCTAssertEqual("mic_state", s.types().last)
        XCTAssertEqual(false, states(s).last ?? nil)
    }

    /// A `ready.features` that is not a list of names lists nothing: no
    /// `mic_state`, and no crash.
    func testAMalformedFeaturesListSendsNothingAndDoesNotCrash() throws {
        for features in [#""mic_state""#, #"{"mic_state":true}"#, "[1,null,true]", "null", "42"] {
            let r = rig()
            XCTAssertTrue(r.engine.start())
            let s = try socket(r, 0)
            let before = s.all("volume_status").count
            s.say(#"{"type":"ready","protocol_version":"0.1","room_id":"kitchen","features":\#(features)}"#)
            waitFor("ready handled") { r.engine.ready && s.all("volume_status").count > before }
            r.engine.setMuted(true)
            r.engine.setMuted(false)
            XCTAssertNil(s.first("mic_state"), features)
            r.engine.stop()
        }
    }


    /// A battery report between the minutes replays the minute's facts, but
    /// its `mic_expected` is the Mute at send time, not the cached one.
    func testABatteryReportCarriesTheMuteAtSendTimeNotTheCachedOne() throws {
        let r = rig()
        XCTAssertTrue(r.engine.start())
        let s = try socket(r, 0)
        sayReady(r, s, Self.withMic + ["health"])
        let run = r.engine.shared.withLock { $0.run }
        r.engine.healthTick(run: run)          // caches the minute's facts: open
        XCTAssertEqual(.bool(true), s.all("health").last?["mic_expected"])
        let before = s.all("health").count
        r.engine.setMuted(true)
        r.engine.sendBattery(r.engine.parts.device.battery(), now: 0)
        XCTAssertEqual(before + 1, s.all("health").count)
        XCTAssertEqual(.bool(false), s.all("health").last?["mic_expected"])
        r.engine.setMuted(false)
        r.engine.sendBattery(r.engine.parts.device.battery(), now: 0)
        XCTAssertEqual(.bool(true), s.all("health").last?["mic_expected"])
    }
}

