import Foundation
import XCTest
@testable import DomovoiKit

/// One turn per wake word (1.5.0) on the whole room, on fakes: a core that
/// answers `wake_claim` as the test says, a microphone that hands over one
/// frame at a time when the test lets it (so a quiet stream's frames are
/// counted exactly), and clips that record their chimes. The Pi's and
/// Android's cases (`WakeClaimTest`, `RoomEngine` claim path).
final class RoomWakeClaimEngineTests: XCTestCase {

    private let core = RoomTestCore()
    private var engines: [RoomEngine] = []
    private let noise: Int16 = 2

    override func tearDown() {
        for e in engines { e.stop() }
        engines = []
        super.tearDown()
    }

    // MARK: - the rig

    /// A microphone that can be held: frames are handed over only while
    /// ``release(_:)`` has allowed them (``free()`` lifts the hold).
    final class PacedPCMSource: RoomPCMSource, @unchecked Sendable {
        private let state = RoomLock<(open: Bool, queue: [[Int16]], allowance: Int?, waiting: Bool)>((false, [], nil, false))

        func hold() { state.withLock { $0.allowance = 0 } }
        func free() { state.withLock { $0.allowance = nil } }
        func release(_ n: Int) { state.withLock { $0.allowance = ($0.allowance ?? 0) + n } }

        func queue(_ sample: Int16, frames count: Int) {
            state.withLock { $0.queue += Array(repeating: [Int16](repeating: sample, count: RoomAudioFrame.samples), count: count) }
        }

        /// The reader is blocked on the hold: it has taken every frame it was
        /// allowed and is asking for the next.
        var stalled: Bool { state.withLock { $0.waiting && ($0.allowance ?? 1) <= 0 } }

        /// Frames queued and not yet read.
        var queued: Int { state.withLock { $0.queue.count } }

        func start(call: Bool) throws { state.withLock { $0.open = true } }

        func read(into frame: inout [Int16]) -> Int {
            while true {
                let next: [Int16]?? = state.withLock { s in
                    guard s.open else { return .none }
                    if let a = s.allowance {
                        if a <= 0 { s.waiting = true; return .some(nil) }  // held: wait
                        s.allowance = a - 1
                    }
                    s.waiting = false
                    return .some(s.queue.isEmpty ? [] : s.queue.removeFirst())
                }
                guard let next else { return -1 }
                guard let samples = next else {
                    Thread.sleep(forTimeInterval: 0.002)
                    continue
                }
                if samples.isEmpty {
                    // Never exact zeros (the mic would read as blocked).
                    for i in frame.indices { frame[i] = Int16((i % 5) - 2) | 1 }
                    Thread.sleep(forTimeInterval: 0.001)
                } else {
                    for i in frame.indices { frame[i] = samples[i] }
                }
                return frame.count
            }
        }

        func stop() { state.withLock { $0.open = false } }
    }

    /// Records every chime (when, and whether `wake_claim` had gone out
    /// first); the first can be held until the test lets it go.
    final class RecordingClips: RoomClipPlaying, @unchecked Sendable {
        private let state = RoomLock<(times: [Date], claimFirst: [Bool], holdFirst: Bool)>(([], [], false))
        let gate = DispatchSemaphore(value: 0)
        let probe = RoomLock<@Sendable () -> Bool>({ false })

        var times: [Date] { state.withLock { $0.times } }
        var claimFirst: [Bool] { state.withLock { $0.claimFirst } }
        var chimes: Int { state.withLock { $0.times.count } }
        func holdFirstChime() { state.withLock { $0.holdFirst = true } }

        func play(_ file: URL, capMS: Int64) -> Bool { false }

        func chime() {
            let sent = probe.withLock { $0 }()
            let hold = state.withLock { s -> Bool in
                s.times.append(Date())
                s.claimFirst.append(sent)
                let h = s.holdFirst && s.times.count == 1
                return h
            }
            if hold { _ = gate.wait(timeout: .now() + 30) }
        }
    }

    private struct Rig {
        let engine: RoomEngine
        let transport: FakeRoomTransport
        let source: PacedPCMSource
        let music: FakeRoomMusic
        let clips: RecordingClips
        let directory: URL
        var socket: FakeRoomSocket? { transport.last }
    }

    private static func ready(features: [String], room: String?) -> String {
        let f = features.map { "\"\($0)\"" }.joined(separator: ",")
        let r = room.map { #","room":\#($0)"# } ?? ""
        return #"{"type":"ready","protocol_version":"0.1","room_id":"kitchen","features":[\#(f)]\#(r)}"#
    }

    private static let claimRoom = #"{"room_id":"kitchen","name":"Kitchen","shared":true,"claim":true}"#
    private static let soloRoom = #"{"room_id":"kitchen","name":"Kitchen","shared":false,"claim":false}"#
    private static let withClaims = ["speech_pause", "end_capture", "wake_claim"]

    /// `claimWaitMS`: long, so a grant the test sends is always in time;
    /// the cases about the 150 ms use the contract's own.
    private func rig(
        ready: String, claimWaitMS: Int64 = 30_000, ears: any RoomEarsLoading = FakeRoomEarsLoader(),
        store given: (any RoomKeeping)? = nil, clock: @escaping @Sendable () -> Int64 = RoomClock.monotonicMS
    ) -> Rig {
        let store: any RoomKeeping = given ?? InMemoryRoomStore(
            enrolment: RoomEnrolment(coreURL: "http://192.168.1.30:6370", fingerprint: core.fingerprint, roomID: "kitchen", roomLabel: "Kitchen"),
            pairingToken: "ROOM-KEY", approvalCode: "111222"
        )
        let transport = FakeRoomTransport()
        transport.onOpen.withLock { $0 = { s in s.say(ready) } }
        let http = FakeRoomHTTP.core(core, lists: [
            "/v1/wake-base/manifest.sig": core.envelope(channel: RoomIdentity.wakeBaseChannel, manifest: [:], serial: 1),
            "/v1/wake-models/manifest.sig": core.envelope(channel: RoomIdentity.wakeModelsChannel, manifest: [:], serial: 1),
            "/v1/sounds/manifest.sig": core.envelope(channel: RoomIdentity.soundsChannel, manifest: [:], serial: 1),
        ])
        let source = PacedPCMSource()
        let music = FakeRoomMusic()
        let clips = RecordingClips()
        let dir = RoomTestKit.tempDir()
        let engine = RoomEngine(parts: RoomEngineParts(
            store: store, ears: ears, pcm: { source }, device: FixedRoomDeviceFacts(), directory: dir,
            acquireMic: { {} }, micRefusal: { nil },
            http: http, transport: transport, wifi: FakeRoomWifi(),
            speaker: RoomSpeaker(output: RoomSilentSpeakerOutput()), clips: clips, music: music,
            echoCanceller: true, wakeWordsMax: 5, clock: clock, claimWaitMS: claimWaitMS
        ))
        engines.append(engine)
        transport.bind(engine)
        let r = Rig(engine: engine, transport: transport, source: source, music: music, clips: clips, directory: dir)
        clips.probe.withLock { $0 = { [transport] in transport.last?.first("wake_claim") != nil } }
        return r
    }

    private func waitFor(_ what: String, _ seconds: Double = 30, _ condition: () -> Bool, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(RoomTestKit.wait(seconds, condition), "never: \(what)", file: file, line: line)
    }

    /// Started, ready, the wake word loaded. `held`: the microphone is held
    /// from the first frame, then one frame lets the listening thread load
    /// the wake word; nothing else is read until the test releases it.
    private func up(_ r: Rig, held: Bool) throws -> FakeRoomSocket {
        if held { r.source.hold() }
        r.engine.start()
        waitFor("ready") { r.engine.status.link == .ready }
        r.engine.useModels(RoomModelFiles(melspectrogram: r.directory, embedding: r.directory, vad: r.directory, wake: r.directory, wakeKey: "hey_jarvis"))
        if held { r.source.release(1) }
        waitFor("wake ready") { r.engine.status.wakeReady }
        return try XCTUnwrap(r.socket)
    }

    private func claimFrames(_ s: FakeRoomSocket) -> [RoomJSON] { s.all("wake_claim") }

    // MARK: - quiet

    func testAQuietGrantStreamsItsLimitWithNoChimeNoMusicStopAndNoUtteranceStart() throws {
        let r = rig(ready: Self.ready(features: Self.withClaims, room: Self.claimRoom))
        let socket = try up(r, held: true)
        let stopsBefore = r.music.stops.withLock { $0 }
        // 70 quiet frames (the room's floor), the wake, the command.
        r.source.queue(noise, frames: 70)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.queue(noise, frames: 20)
        r.source.release(71)
        waitFor("wake_claim") { !self.claimFrames(socket).isEmpty }
        let claim = try XCTUnwrap(claimFrames(socket).first)
        XCTAssertEqual(.string("wake_claim"), claim["type"])
        XCTAssertEqual(.int(1), claim["claim"])
        XCTAssertEqual(.string("hey_jarvis"), claim["word"])
        XCTAssertEqual(.double(0.912), claim["score"])
        XCTAssertNil(claim["barge_in"])
        // The room's floor: the median level of the frames before the phrase.
        let level = OnnxRoomEars.dbfs([Int16](repeating: noise, count: RoomAudioFrame.samples), count: RoomAudioFrame.samples)
        XCTAssertEqual(.double((level * 10).rounded() / 10), claim["floor_dbfs"])
        // Held for the grant: no chime, no greeting, no music stop, no capture.
        XCTAssertEqual(0, r.clips.chimes)
        XCTAssertNil(socket.first("utterance_start"))
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"quiet","stream_ms":90}"#)
        r.source.release(10)
        waitFor("quiet_end") { socket.first("quiet_end") != nil }
        let end = try XCTUnwrap(socket.first("quiet_end"))
        XCTAssertEqual(.int(1), end["claim"])
        XCTAssertEqual(.int(3), end["frames"])
        XCTAssertEqual(.string("limit"), end["reason"])
        XCTAssertEqual(3, socket.binaries)
        XCTAssertEqual(0, r.clips.chimes)
        XCTAssertEqual(stopsBefore, r.music.stops.withLock { $0 })
        XCTAssertNil(socket.first("utterance_start"))
        XCTAssertNil(socket.first("utterance_end"))
        waitFor("listening again") { r.engine.status.phase == .listening && !r.engine.status.micLive }
    }

    func testAKeptQuietStreamGoesOnToItsOwnEndOfSpeech() throws {
        let r = rig(ready: Self.ready(features: Self.withClaims, room: Self.claimRoom))
        let socket = try up(r, held: true)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.queue(noise, frames: 10)
        r.source.queue(1_000, frames: 5)
        r.source.queue(noise, frames: 60)
        r.source.release(1)
        waitFor("wake_claim") { !self.claimFrames(socket).isEmpty }
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"quiet","stream_ms":5000}"#)
        r.source.release(10)
        waitFor("ten frames streamed") { socket.binaries == 10 }
        waitFor("the mic chip is on while it streams") { r.engine.status.micLive }
        XCTAssertNil(socket.first("quiet_end"), "under its limit, not kept: still streaming")
        socket.say(#"{"type":"capture_keep","claim":1,"turn":"t1"}"#)
        waitFor("kept") { r.engine.claims.kept }
        // 5 speech frames, then 40 silent ones (1.2 s): the phone's own end.
        r.source.release(45)
        waitFor("quiet_end") { socket.first("quiet_end") != nil }
        let end = try XCTUnwrap(socket.first("quiet_end"))
        XCTAssertEqual(.string("vad_silence_after_speech"), end["reason"])
        XCTAssertEqual(.int(55), end["frames"])
        XCTAssertEqual(55, socket.binaries)
        XCTAssertEqual(0, r.clips.chimes)
        XCTAssertNil(socket.first("utterance_start"))
    }

    func testEndCaptureForTheClaimStopsTheStreamAndNeverEndsAnUtterance() throws {
        let r = rig(ready: Self.ready(features: Self.withClaims, room: Self.claimRoom))
        let socket = try up(r, held: true)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.release(1)
        waitFor("wake_claim") { !self.claimFrames(socket).isEmpty }
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"quiet","stream_ms":5000}"#)
        r.source.release(10)
        waitFor("ten frames streamed") { socket.binaries == 10 }
        // Another claim's, then this one's.
        socket.say(#"{"type":"end_capture","claim":99}"#)
        socket.say(#"{"type":"end_capture","claim":1}"#)
        waitFor("stopped") { r.engine.claims.stopped }
        XCTAssertNil(r.engine.shared.withLock { $0.endCaptureFor }, "a claim's end_capture is not an utterance's")
        r.source.release(1)
        waitFor("quiet_end") { socket.first("quiet_end") != nil }
        let end = try XCTUnwrap(socket.first("quiet_end"))
        XCTAssertEqual(.string("stopped"), end["reason"])
        XCTAssertEqual(.int(11), end["frames"])
        XCTAssertEqual(11, socket.binaries)
        XCTAssertFalse(r.engine.claims.stopped, "the next stream starts clean")
        XCTAssertFalse(r.engine.claims.quietActive)
    }

    func testMuteStopsAQuietStreamAtOnceAndItSaysSo() throws {
        let r = rig(ready: Self.ready(features: Self.withClaims, room: Self.claimRoom))
        let socket = try up(r, held: true)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.release(1)
        waitFor("wake_claim") { !self.claimFrames(socket).isEmpty }
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"quiet","stream_ms":5000}"#)
        r.source.release(10)
        waitFor("ten frames streamed") { socket.binaries == 10 }
        waitFor("mic chip on") { r.engine.status.micLive }
        r.engine.setMuted(true)
        r.source.release(1)
        waitFor("quiet_end") { socket.first("quiet_end") != nil }
        let end = try XCTUnwrap(socket.first("quiet_end"))
        XCTAssertEqual(.string("stopped"), end["reason"])
        // The frame the mic handed over after the mute is not sent: exactly
        // the ten before it.
        XCTAssertEqual(.int(10), end["frames"])
        XCTAssertEqual(10, socket.binaries)
        waitFor("mic chip off") { !r.engine.status.micLive }
        XCTAssertNil(socket.first("utterance_start"))
    }

    func testAStreamMsOfZeroStandsDownSendsNothingAndTheWakeWordWaitsASecond() throws {
        let r = rig(ready: Self.ready(features: Self.withClaims, room: Self.claimRoom))
        let socket = try up(r, held: true)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.release(1)
        waitFor("wake_claim") { !self.claimFrames(socket).isEmpty }
        r.source.free()
        let stoodDown = Date()
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"quiet","stream_ms":0}"#)
        // Wake words in the cooldown are ignored; the first after it claims.
        var asked = 0
        let deadline = Date().addingTimeInterval(30)
        while claimFrames(socket).count < 2 && Date() < deadline {
            asked += 1
            r.source.queue(FakeRoomEars.wakeMark, frames: 1)
            RoomTestKit.wait(0.03) { self.claimFrames(socket).count >= 2 }
        }
        XCTAssertGreaterThanOrEqual(claimFrames(socket).count, 2, "never: a second claim")
        let second = Date().timeIntervalSince(stoodDown)
        XCTAssertGreaterThan(asked, 1)
        XCTAssertGreaterThanOrEqual(second, 0.9, "the cooldown is one second")
        XCTAssertEqual(.int(2), claimFrames(socket).last?["claim"])
        // The stand-down closed its quiet stream: its keep and end are stale.
        socket.say(#"{"type":"capture_keep","claim":1,"turn":"t1"}"#)
        socket.say(#"{"type":"end_capture","claim":1}"#)
        socket.say(#"{"type":"room","room":{"room_id":"kitchen","name":"Kitchen","shared":false,"claim":false}}"#)
        waitFor("the frames behind it were handled") { !r.engine.shared.withLock { $0.roomClaim } }
        XCTAssertFalse(r.engine.claims.kept)
        XCTAssertFalse(r.engine.claims.stopped)
        XCTAssertFalse(r.engine.claims.quietActive)
        XCTAssertNil(socket.first("quiet_end"), "a stand-down sends nothing")
        XCTAssertNil(socket.first("utterance_start"))
        XCTAssertEqual(0, r.clips.chimes)
        XCTAssertEqual(0, socket.binaries)
    }

    // MARK: - owner

    func testAnOwnerGrantChimesAfterTheClaimAndTheUtteranceStartCarriesIt() throws {
        let r = rig(ready: Self.ready(features: Self.withClaims, room: Self.claimRoom))
        let socket = try up(r, held: true)
        let stopsBefore = r.music.stops.withLock { $0 }
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.release(1)
        waitFor("wake_claim") { !self.claimFrames(socket).isEmpty }
        XCTAssertEqual(0, r.clips.chimes, "held until the answer")
        XCTAssertEqual(stopsBefore, r.music.stops.withLock { $0 }, "the music stays until the answer")
        r.source.free()
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"owner"}"#)
        waitFor("utterance_start") { socket.first("utterance_start") != nil }
        let start = try XCTUnwrap(socket.first("utterance_start"))
        XCTAssertEqual(.int(1), start["claim"])
        XCTAssertEqual(.string("wake_word"), start["trigger"])
        XCTAssertEqual(.string("hey_jarvis"), start["wake_word"])
        XCTAssertEqual(1, r.clips.chimes)
        XCTAssertEqual([true], r.clips.claimFirst, "the claim went out before the chime")
        XCTAssertEqual(stopsBefore + 1, r.music.stops.withLock { $0 })
        XCTAssertNil(socket.first("quiet_end"))
    }

    func testNoGrantInTimeFailsOpenAsOwnerAfterAboutOneHundredFiftyMilliseconds() throws {
        let r = rig(ready: Self.ready(features: Self.withClaims, room: Self.claimRoom), claimWaitMS: WakeClaim.failOpenMS)
        let socket = try up(r, held: false)
        let t0 = Date()
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        waitFor("utterance_start") { socket.first("utterance_start") != nil }
        XCTAssertEqual(.int(1), socket.first("utterance_start")?["claim"])
        XCTAssertEqual(1, r.clips.chimes)
        let chimedAfter = try XCTUnwrap(r.clips.times.first).timeIntervalSince(t0)
        XCTAssertGreaterThanOrEqual(chimedAfter, 0.14, "it waited for the grant")
        XCTAssertEqual(1, claimFrames(socket).count)
    }

    // MARK: - no claim, no delay

    private func wakesAsAlways(_ r: Rig, file: StaticString = #filePath, line: UInt = #line) throws {
        let socket = try up(r, held: false)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        waitFor("utterance_start", 30, { socket.first("utterance_start") != nil }, file: file, line: line)
        XCTAssertNil(socket.first("wake_claim"), file: file, line: line)
        XCTAssertNil(socket.first("utterance_start")?["claim"], file: file, line: line)
        XCTAssertEqual(1, r.clips.chimes, file: file, line: line)
    }

    func testACoreThatDoesNotListTheFeatureGetsNoClaimEvenInAClaimingRoom() throws {
        try wakesAsAlways(rig(ready: Self.ready(features: ["speech_pause", "end_capture"], room: Self.claimRoom)))
    }

    func testARoomThatSaysClaimFalseGetsNoClaim() throws {
        try wakesAsAlways(rig(ready: Self.ready(features: Self.withClaims, room: Self.soloRoom)))
    }

    func testAnOlderCoreWithNoRoomAtAllGetsNoClaim() throws {
        try wakesAsAlways(rig(ready: Self.ready(features: Self.withClaims, room: nil)))
    }

    func testTheRoomFrameTurnsClaimingOnAndOffAgain() throws {
        let r = rig(ready: Self.ready(features: Self.withClaims, room: Self.soloRoom))
        let socket = try up(r, held: false)
        socket.say(#"{"type":"room","room":{"room_id":"kitchen","name":"Kitchen","shared":true,"claim":true}}"#)
        waitFor("claim on") { r.engine.shared.withLock { $0.roomClaim } }
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        waitFor("wake_claim") { !self.claimFrames(socket).isEmpty }
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"owner"}"#)
        waitFor("utterance_start") { socket.first("utterance_start") != nil }
        socket.say(#"{"type":"room","room":{"room_id":"kitchen","name":"Kitchen","shared":false,"claim":false}}"#)
        waitFor("claim off") { !r.engine.shared.withLock { $0.roomClaim } }
    }

    func testTheSessionEndingFailsAWaitingClaimOpenAtOnce() throws {
        let r = rig(ready: Self.ready(features: Self.withClaims, room: Self.claimRoom))
        // Dialled again after the close, it would say ready again: only once.
        let opened = RoomLock(0)
        let ready = Self.ready(features: Self.withClaims, room: Self.claimRoom)
        r.transport.onOpen.withLock { $0 = { s in if opened.withLock({ $0 += 1; return $0 }) == 1 { s.say(ready) } } }
        let socket = try up(r, held: false)
        XCTAssertTrue(r.engine.shared.withLock { $0.roomClaim })
        socket.serverClose()
        waitFor("claiming off with the session") { !r.engine.shared.withLock { $0.roomClaim } }
    }

    // MARK: - a quiet answer that comes late

    func testAQuietGrantDuringTheCaptureEndsItAsAServerEndAndSendsNoQuietEnd() throws {
        let r = rig(ready: Self.ready(features: Self.withClaims, room: Self.claimRoom), claimWaitMS: WakeClaim.failOpenMS)
        let socket = try up(r, held: false)
        // A long command, so the capture is still running when the answer comes.
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.queue(1_000, frames: 3_000)
        waitFor("utterance_start") { socket.first("utterance_start") != nil }
        waitFor("audio on its way") { socket.binaries >= 3 }
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"quiet","stream_ms":2000}"#)
        waitFor("utterance_end") { socket.first("utterance_end") != nil }
        let sent = socket.binaries
        let end = try XCTUnwrap(socket.first("utterance_end"))
        XCTAssertEqual(.string("server_endpoint"), end["exit_reason"])
        XCTAssertEqual(1, socket.all("utterance_end").count, "exactly once")
        XCTAssertNil(socket.first("quiet_end"), "utterance_start closed the quiet stream: a quiet_end does nothing")
        // The core answers the duplicate with an ignored response_end: the
        // phone goes back to the wake word, no follow-up capture.
        socket.say(#"{"type":"response_end","interrupted":true,"expect_followup":false,"ignored":true,"duplicate":true}"#)
        waitFor("listening again") { r.engine.status.phase == .listening && !r.engine.status.micLive }
        // The audio stopped with the revoke, and nothing else went out.
        XCTAssertEqual(sent, socket.binaries)
        XCTAssertEqual(1, socket.all("utterance_start").count, "no follow-up capture")
        XCTAssertEqual(1, socket.all("utterance_end").count)
        XCTAssertNil(socket.first("quiet_end"))
    }

    func testAMutedPhoneThatSkipsTheCaptureAfterARevokedClaimStillSendsOneQuietEnd() throws {
        let r = rig(ready: Self.ready(features: Self.withClaims, room: Self.claimRoom), claimWaitMS: WakeClaim.failOpenMS)
        r.clips.holdFirstChime()
        let socket = try up(r, held: false)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        waitFor("the owner's chime") { r.clips.chimes == 1 }
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"quiet","stream_ms":2000}"#)
        waitFor("revoked") { r.engine.claims.revoked(1) }
        r.engine.setMuted(true)
        r.clips.gate.signal()
        waitFor("quiet_end") { socket.first("quiet_end") != nil }
        let end = try XCTUnwrap(socket.first("quiet_end"))
        XCTAssertEqual(.int(1), end["claim"])
        XCTAssertEqual(.int(0), end["frames"])
        XCTAssertEqual(.string("stopped"), end["reason"])
        waitFor("listening again") { r.engine.status.phase == .listening }
        XCTAssertEqual(1, socket.all("quiet_end").count, "exactly once")
        XCTAssertNil(socket.first("utterance_start"))
        XCTAssertNil(socket.first("utterance_end"))
    }

    func testACallThatSkipsTheCaptureAfterARevokedClaimStillSendsOneQuietEnd() throws {
        let r = rig(ready: Self.ready(features: Self.withClaims, room: Self.claimRoom), claimWaitMS: WakeClaim.failOpenMS)
        r.clips.holdFirstChime()
        let socket = try up(r, held: false)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        waitFor("the owner's chime") { r.clips.chimes == 1 }
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"quiet","stream_ms":2000}"#)
        waitFor("revoked") { r.engine.claims.revoked(1) }
        r.engine.shared.withLock { $0.inCall = true }
        r.clips.gate.signal()
        waitFor("quiet_end") { socket.first("quiet_end") != nil }
        XCTAssertEqual(.int(1), socket.first("quiet_end")?["claim"])
        XCTAssertEqual(1, socket.all("quiet_end").count, "exactly once")
        XCTAssertNil(socket.first("utterance_start"))
        XCTAssertNil(socket.first("utterance_end"))
    }

    // MARK: - mute or a call stops an owned capture (`capture_cancel`)

    private static let withCancel = withClaims + ["capture_cancel"]

    /// Owner, capture running with audio on its way: `(socket)`.
    private func ownerCapturing(_ r: Rig) throws -> FakeRoomSocket {
        let socket = try up(r, held: true)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.queue(1_000, frames: 3_000)
        r.source.release(1)
        waitFor("wake_claim") { !self.claimFrames(socket).isEmpty }
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"owner"}"#)
        r.source.free()
        waitFor("utterance_start") { socket.first("utterance_start") != nil }
        waitFor("audio on its way") { socket.binaries >= 3 }
        return socket
    }

    func testMutingMidCaptureSendsCaptureCancelWithUttAndClaimAndNoUtteranceEnd() throws {
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom))
        let socket = try ownerCapturing(r)
        r.engine.setMuted(true)
        waitFor("capture_cancel") { socket.first("capture_cancel") != nil }
        XCTAssertEqual(.object(RoomProtocol.captureCancel(claim: 1, utt: 1, reason: "muted")), socket.first("capture_cancel"))
        waitFor("idle") { r.engine.status.phase == .listening && !r.engine.status.micLive }
        XCTAssertNil(socket.first("utterance_end"), "mute means mute: nothing is sent for an answer")
        XCTAssertEqual(1, socket.all("capture_cancel").count)
        XCTAssertNil(socket.first("quiet_end"))
    }

    func testAnUnclaimedCaptureMutedMidCommandCancelsWithUttAlone() throws {
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom))
        let socket = try up(r, held: false)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.queue(1_000, frames: 3_000)
        waitFor("audio on its way") { socket.binaries >= 3 }
        r.engine.setMuted(true)
        waitFor("capture_cancel") { socket.first("capture_cancel") != nil }
        let frame = try XCTUnwrap(socket.first("capture_cancel"))
        XCTAssertNil(frame["claim"], "left out, never null")
        XCTAssertEqual(.int(1), frame["utt"])
        XCTAssertEqual(.string("muted"), frame["reason"])
        waitFor("idle") { r.engine.status.phase == .listening && !r.engine.status.micLive }
        XCTAssertNil(socket.first("utterance_end"))
    }

    func testACallOpeningMidCaptureSendsCaptureCancelCallAndNoUtteranceEnd() throws {
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom))
        let socket = try ownerCapturing(r)
        r.engine.shared.withLock { $0.inCall = true }
        waitFor("capture_cancel") { socket.first("capture_cancel") != nil }
        XCTAssertEqual(.object(RoomProtocol.captureCancel(claim: 1, utt: 1, reason: "call")), socket.first("capture_cancel"))
        waitFor("in the call") { r.engine.status.phase == .call }
        XCTAssertNil(socket.first("utterance_end"), "the call's audio is never sent for an answer")
        XCTAssertEqual(1, socket.all("capture_cancel").count)
    }

    func testMutedAfterAnOwnedClaimBeforeUtteranceStartCancelsWithClaimAlone() throws {
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom), claimWaitMS: WakeClaim.failOpenMS)
        r.clips.holdFirstChime()
        let socket = try up(r, held: false)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        waitFor("the owner's chime") { r.clips.chimes == 1 }
        r.engine.setMuted(true)
        r.clips.gate.signal()
        waitFor("capture_cancel") { socket.first("capture_cancel") != nil }
        let frame = try XCTUnwrap(socket.first("capture_cancel"))
        XCTAssertEqual(.object(RoomProtocol.captureCancel(claim: 1, utt: nil, reason: "muted")), frame)
        XCTAssertNil(frame["utt"], "left out, never null")
        waitFor("listening again") { r.engine.status.phase == .listening }
        XCTAssertNil(socket.first("utterance_start"))
        XCTAssertNil(socket.first("utterance_end"))
        XCTAssertNil(socket.first("quiet_end"))
        XCTAssertEqual(1, socket.all("capture_cancel").count)
    }

    func testACallAfterAnOwnedClaimBeforeUtteranceStartCancelsWithClaimAlone() throws {
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom), claimWaitMS: WakeClaim.failOpenMS)
        r.clips.holdFirstChime()
        let socket = try up(r, held: false)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        waitFor("the owner's chime") { r.clips.chimes == 1 }
        r.engine.shared.withLock { $0.inCall = true }
        r.clips.gate.signal()
        waitFor("capture_cancel") { socket.first("capture_cancel") != nil }
        XCTAssertEqual(.object(RoomProtocol.captureCancel(claim: 1, utt: nil, reason: "call")), socket.first("capture_cancel"))
        XCTAssertNil(socket.first("utterance_start"))
        XCTAssertNil(socket.first("utterance_end"))
        XCTAssertNil(socket.first("quiet_end"))
    }

    func testARevokedClaimWithNoCaptureSendsQuietEndNotCaptureCancel() throws {
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom), claimWaitMS: WakeClaim.failOpenMS)
        r.clips.holdFirstChime()
        let socket = try up(r, held: false)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        waitFor("the owner's chime") { r.clips.chimes == 1 }
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"quiet","stream_ms":2000}"#)
        waitFor("revoked") { r.engine.claims.revoked(1) }
        r.engine.setMuted(true)
        r.clips.gate.signal()
        waitFor("quiet_end") { socket.first("quiet_end") != nil }
        XCTAssertEqual(.object(RoomProtocol.quietEnd(claim: 1, frames: 0, reason: "stopped")), socket.first("quiet_end"))
        waitFor("listening again") { r.engine.status.phase == .listening }
        XCTAssertNil(socket.first("capture_cancel"))
        XCTAssertNil(socket.first("utterance_end"))
        XCTAssertEqual(1, socket.all("quiet_end").count)
    }

    func testACoreThatDoesNotListCaptureCancelGetsNothingNewOnMute() throws {
        // Muted mid-capture.
        let r = rig(ready: Self.ready(features: Self.withClaims, room: Self.claimRoom))
        let socket = try ownerCapturing(r)
        r.engine.setMuted(true)
        waitFor("idle") { r.engine.status.phase == .listening && !r.engine.status.micLive }
        XCTAssertNil(socket.first("capture_cancel"))
        XCTAssertNil(socket.first("utterance_end"), "still no utterance_end: mute means mute on an old house too")
        XCTAssertNil(socket.first("quiet_end"))
        // (A call on an old house: see the two tests below.)
        // Muted after the claim, before the capture.
        let r3 = rig(ready: Self.ready(features: Self.withClaims, room: Self.claimRoom), claimWaitMS: WakeClaim.failOpenMS)
        r3.clips.holdFirstChime()
        let socket3 = try up(r3, held: false)
        r3.source.queue(FakeRoomEars.wakeMark, frames: 1)
        waitFor("the owner's chime") { r3.clips.chimes == 1 }
        r3.engine.setMuted(true)
        r3.clips.gate.signal()
        waitFor("listening again") { r3.engine.status.phase == .listening }
        XCTAssertNil(socket3.first("capture_cancel"))
        XCTAssertNil(socket3.first("quiet_end"))
        XCTAssertNil(socket3.first("utterance_start"))
    }

    // MARK: - an old house (no capture_cancel): a call mid-capture

    func testACallMidCaptureOnAnOldHouseStopsTheAudioAndStillClosesTheUtterance() throws {
        let r = rig(ready: Self.ready(features: Self.withClaims, room: Self.claimRoom))
        let socket = try ownerCapturing(r)
        r.engine.shared.withLock { $0.inCall = true }
        waitFor("utterance_end") { socket.first("utterance_end") != nil }
        let end = try XCTUnwrap(socket.first("utterance_end"))
        XCTAssertEqual(.int(1), end["utt"])
        XCTAssertEqual(.string("shutdown"), end["exit_reason"])
        XCTAssertEqual(1, socket.all("utterance_end").count)
        XCTAssertNil(socket.first("capture_cancel"), "the old core does not know it")
        XCTAssertNil(socket.first("quiet_end"))
    }

    func testACallOpenBeforeUtteranceStartOnAnOldHouseGoesOnAsBeforeAndClosesAtOnce() throws {
        let r = rig(ready: Self.ready(features: Self.withClaims, room: Self.claimRoom), claimWaitMS: WakeClaim.failOpenMS)
        r.clips.holdFirstChime()
        let socket = try up(r, held: false)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        waitFor("the owner's chime") { r.clips.chimes == 1 }
        r.engine.shared.withLock { $0.inCall = true }
        r.clips.gate.signal()
        // As it always was, the capture starts; the call ends it with no audio.
        waitFor("utterance_end") { socket.first("utterance_end") != nil }
        XCTAssertEqual(.int(1), socket.first("utterance_start")?["claim"])
        XCTAssertEqual(.string("shutdown"), socket.first("utterance_end")?["exit_reason"])
        XCTAssertEqual(1, socket.all("utterance_end").count)
        XCTAssertNil(socket.first("capture_cancel"))
        XCTAssertNil(socket.first("quiet_end"))
    }

    // MARK: - a call is opening: an ordinary wake starts nothing

    private static let dropinStart =
        #"{"type":"dropin_start","peer_room":"den","peer_label":"Den","audio_sample_rate":16000,"full_duplex":true,"await_ready":true}"#
    /// `ready.features`: the house acts on a wake heard while a call opens.
    private static let hangUp = "hang_up_while_opening"
    private static let dropinStartNow =
        #"{"type":"dropin_start","peer_room":"den","peer_label":"Den","audio_sample_rate":16000,"full_duplex":true}"#

    /// The call is accepted but waits for the reply that announces it
    /// (`await_ready`): no call yet (`inCall` false), a call opening.
    private func openingCall(_ socket: FakeRoomSocket, _ r: Rig) {
        r.engine.shared.withLock { $0.acceptingAudio = true }
        socket.say(Self.dropinStart)
    }

    private func wakeAndSpeak(_ r: Rig) {
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.queue(1_000, frames: 60)
        r.source.free()
        waitFor("the microphone was read") { r.source.queued == 0 }
    }

    /// A wake while a call is only opening takes the in-call wake path (the
    /// house hears it and acts only on "hang up"): an `utterance_start` with
    /// the wake trigger and no claim, and none of an ordinary turn: no
    /// `wake_claim`, no chime or greeting, no cancel.
    private func assertInCallWakeOnly(_ socket: FakeRoomSocket, _ r: Rig, file: StaticString = #filePath, line: UInt = #line) {
        waitFor("the in-call command", 30, { socket.first("utterance_start") != nil }, file: file, line: line)
        let start = socket.first("utterance_start")
        XCTAssertEqual(.string("wake_word"), start?["trigger"], file: file, line: line)
        XCTAssertNil(start?["claim"], "a call's command carries no claim", file: file, line: line)
        XCTAssertEqual(1, socket.all("utterance_start").count, file: file, line: line)
        XCTAssertNil(socket.first("wake_claim"), file: file, line: line)
        XCTAssertNil(socket.first("capture_cancel"), file: file, line: line)
        XCTAssertNil(socket.first("quiet_end"), file: file, line: line)
        XCTAssertEqual(0, r.clips.chimes, "no chime or greeting", file: file, line: line)
    }

    /// An old house (no `wake_claim`, no `capture_cancel`): a wake whose
    /// capture would start just after `dropin_start` starts nothing, and the
    /// next one, once the call is gone, is a turn again.
    func testAWakeJustAfterDropinStartOnAnOldHouseTakesTheInCallWakePathWithNoOrdinaryTurn() throws {
        let r = rig(ready: Self.ready(features: ["speech_pause", "end_capture", Self.hangUp], room: nil))
        let socket = try up(r, held: true)
        openingCall(socket, r)
        wakeAndSpeak(r)
        XCTAssertFalse(r.engine.inCall, "the call is only opening")
        assertInCallWakeOnly(socket, r)
        // The house answers the command; the call never opens (`dropin_end`):
        // a wake is a turn again.
        waitFor("the command ended") { socket.first("utterance_end") != nil }
        socket.say(#"{"type":"response_end"}"#)
        socket.say(#"{"type":"dropin_end"}"#)
        waitFor("listening again") { r.engine.status.phase == .listening }
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.queue(1_000, frames: 60)
        waitFor("a turn again") { socket.all("utterance_start").count == 2 }
    }

    /// A new house (`capture_cancel`) that also claims: the wake is dropped
    /// before the claim, so there is nothing to cancel either.
    func testAWakeJustAfterDropinStartOnANewHouseTakesTheInCallWakePathAndSendsNoClaim() throws {
        let r = rig(ready: Self.ready(features: Self.withCancel + [Self.hangUp], room: Self.claimRoom))
        let socket = try up(r, held: true)
        openingCall(socket, r)
        wakeAndSpeak(r)
        assertInCallWakeOnly(socket, r)
    }

    func testAWakeJustAfterDropinStartOnANewHouseWithNoClaimTakesTheInCallWakePath() throws {
        let r = rig(ready: Self.ready(features: Self.withCancel + [Self.hangUp], room: Self.soloRoom))
        let socket = try up(r, held: true)
        openingCall(socket, r)
        wakeAndSpeak(r)
        assertInCallWakeOnly(socket, r)
    }

    /// The call opens during the acknowledgement (before `utterance_start`),
    /// no claim sent: an old house hears nothing, with no capture.
    func testACallOpeningDuringTheAckBeforeUtteranceStartOnAnOldHouseSendsNothing() throws {
        let r = rig(ready: Self.ready(features: ["speech_pause", "end_capture"], room: nil))
        r.clips.holdFirstChime()
        let socket = try up(r, held: false)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.queue(1_000, frames: 60)
        waitFor("the chime") { r.clips.chimes == 1 }
        r.engine.shared.withLock { $0.inCall = true }
        r.clips.gate.signal()
        waitFor("the turn is over") { r.engine.status.phase != .ack && r.engine.status.phase != .capturing }
        XCTAssertNil(socket.first("utterance_start"))
        XCTAssertNil(socket.first("utterance_end"))
        XCTAssertNil(socket.first("capture_cancel"))
        // (The call itself relays its audio, so binaries are the call's.)
    }

    /// An old house that already got a `wake_claim` and then the call
    /// (`await_ready`) during the claim wait: the capture exists only to close
    /// the claim. It sends no audio, no greeting or chime, stops no music, and
    /// ends at once with `utterance_end{shutdown}`.
    func testACallOpeningDuringTheClaimWaitOnAnOldHouseClosesAtOnceWithNoAudioChimeOrMusicStop() throws {
        let r = rig(ready: Self.ready(features: Self.withClaims, room: Self.claimRoom))
        let socket = try up(r, held: true)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.queue(1_000, frames: 3_000)
        r.source.release(1)
        waitFor("wake_claim") { !self.claimFrames(socket).isEmpty }
        openingCall(socket, r)
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"owner"}"#)
        r.source.free()
        waitFor("utterance_end") { socket.first("utterance_end") != nil }
        XCTAssertEqual(.int(1), socket.first("utterance_start")?["claim"])
        XCTAssertEqual(.string("shutdown"), socket.first("utterance_end")?["exit_reason"])
        XCTAssertEqual(1, socket.all("utterance_end").count)
        XCTAssertEqual(0, socket.binaries, "no audio streams while the call opens")
        XCTAssertEqual(0, r.clips.chimes, "no chime or greeting")
        XCTAssertEqual(0, r.music.stops.withLock { $0 }, "the music is not stopped")
        XCTAssertNil(socket.first("capture_cancel"))
    }

    /// A call that starts opening (`await_ready`) in the middle of a capture:
    /// the audio stops at the next frame. A new house cancels it.
    func testACallOpeningMidCaptureOnANewHouseCancelsAtTheNextFrame() throws {
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom))
        let socket = try ownerCapturing(r)
        openingCall(socket, r)
        waitFor("capture_cancel") { socket.first("capture_cancel") != nil }
        XCTAssertEqual(.object(RoomProtocol.captureCancel(claim: 1, utt: 1, reason: "call")), socket.first("capture_cancel"))
        XCTAssertNil(socket.first("utterance_end"))
        waitFor("listening again") { r.engine.status.phase == .listening && !r.engine.status.micLive }
        let sent = socket.binaries
        XCTAssertFalse(r.engine.inCall, "the call is only opening")
        XCTAssertEqual(sent, socket.binaries, "no audio after the cancel")
    }

    func testACallOpeningMidCaptureOnAnOldHouseEndsItAtTheNextFrame() throws {
        let r = rig(ready: Self.ready(features: Self.withClaims, room: Self.claimRoom))
        let socket = try ownerCapturing(r)
        openingCall(socket, r)
        waitFor("utterance_end") { socket.first("utterance_end") != nil }
        XCTAssertEqual(.string("shutdown"), socket.first("utterance_end")?["exit_reason"])
        XCTAssertNil(socket.first("capture_cancel"))
        // The capture's thread sent its audio before the end and sends none
        // after it (it now waits for the reply).
        let sent = socket.binaries
        waitFor("the turn is waiting for its reply") { r.engine.status.phase == .thinking }
        XCTAssertEqual(sent, socket.binaries, "no audio after the end")
        XCTAssertEqual(1, socket.all("utterance_end").count)
    }

    /// A call whose waiter is stuck (its queue is busy): at the cap since its
    /// `dropin_start` the call opens anyway (as the waiter's own capped pass
    /// would), so it is never "expired but not entered": the wake that finds
    /// the cap over opens it and sends no audio, no chime and no turn.
    func testAWakeAtTheCapWhileTheWaiterIsLateOpensTheCallAndSendsNoAudio() throws {
        let r = rig(ready: Self.ready(features: ["speech_pause", "end_capture"], room: nil))
        let gate = DispatchSemaphore(value: 0)
        addTeardownBlock { gate.signal() }
        r.engine.dropinQueue.async { gate.wait() }
        let socket = try up(r, held: true)
        let from = RoomClock.monotonicMS()
        openingCall(socket, r)
        waitFor("the cap has passed", 20) { RoomClock.monotonicMS() - from > DropinAfterReply.capMS + 100 }
        XCTAssertFalse(r.engine.inCall, "nothing has read the call yet; the waiter is stuck")
        // The microphone is held: one frame, the wake, is let through.
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.queue(1_000, frames: 60)
        r.source.release(1)
        waitFor("the call opened") { r.engine.inCall }
        waitFor("dropin_ready") { socket.first("dropin_ready") != nil }
        XCTAssertEqual(0, r.clips.chimes, "no chime: the wake was no turn")
        XCTAssertNil(socket.first("utterance_start"))
        XCTAssertNil(socket.first("wake_claim"))
        XCTAssertEqual(0, socket.binaries, "no audio before the call was entered")
    }

    /// (Earlier form, kept for the cap itself.)
    func testACallWhoseWaiterIsStuckOpensAtTheCapWithoutAWake() throws {
        let r = rig(ready: Self.ready(features: ["speech_pause", "end_capture"], room: nil))
        let gate = DispatchSemaphore(value: 0)
        addTeardownBlock { gate.signal() }
        r.engine.dropinQueue.async { gate.wait() }
        let socket = try up(r, held: false)
        openingCall(socket, r)
        XCTAssertTrue(r.engine.callOpening)
        // No wake, and nothing else reads the call: the listening loop does.
        waitFor("past the cap", 20) { r.engine.inCall }
        waitFor("dropin_ready") { socket.first("dropin_ready") != nil }
    }

    /// Muted, a wake while a call opens sends nothing at all.
    func testAMutedWakeWhileACallOpensSendsNothing() throws {
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom))
        let socket = try up(r, held: true)
        openingCall(socket, r)
        r.engine.setMuted(true)
        waitFor("muted") { r.engine.status.muted }
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.queue(1_000, frames: 60)
        r.source.free()
        waitFor("the microphone is closed") { !r.engine.status.micOpen }
        XCTAssertNil(socket.first("utterance_start"))
        XCTAssertNil(socket.first("capture_cancel"))
        XCTAssertNil(socket.first("wake_claim"))
        XCTAssertEqual(0, socket.binaries)
        XCTAssertEqual(0, r.clips.chimes)
    }

    /// The call's own wake path is untouched: a wake in an open call is a
    /// command, framed as a turn.
    func testAWakeInAnOpenCallStillRunsTheInCallCommand() throws {
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom))
        let socket = try up(r, held: true)
        socket.say(Self.dropinStartNow)
        waitFor("in the call") { r.engine.status.phase == .call || r.engine.inCall }
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.queue(1_000, frames: 3_000)
        r.source.free()
        waitFor("the in-call command") { socket.first("utterance_start") != nil }
        XCTAssertEqual(.string("wake_word"), socket.first("utterance_start")?["trigger"])
        XCTAssertNil(socket.first("capture_cancel"))
    }

    // MARK: - mute racing an end: still no utterance_end

    /// Ears that run `hook` (its call number, from the capture's first
    /// frame) before answering `isSpeech` as ``FakeRoomEars`` does: a mute
    /// or an end that lands exactly while a frame is judged.
    final class HookedEars: RoomEars, @unchecked Sendable {
        let hook: RoomLock<(Int) -> Bool?> = RoomLock({ _ in nil })
        let calls = RoomLock(0)
        let capturing: RoomLock<@Sendable () -> Bool> = RoomLock({ false })
        func wakeScore(_ frame: [Int16]) throws -> Float? { frame.first == FakeRoomEars.wakeMark ? 0.912 : 0.01 }
        func resetWake() {}
        func isSpeech(_ frame: [Int16]) throws -> Bool {
            if capturing.withLock({ $0 })() {
                let n = calls.withLock { $0 += 1; return $0 }
                if let verdict = hook.withLock({ $0 })(n) { return verdict }
            }
            return (frame.first ?? 0) > 500
        }
        func resetVoice() {}
    }

    struct HookedEarsLoader: RoomEarsLoading {
        let ears: HookedEars
        func load(_ files: RoomModelFiles) throws -> any RoomEars { ears }
    }

    private enum Race { case endAndMuteInOneFrame, endpointerLastFrame, muteWhileListeningAfterEnd }

    /// Runs `race` on a house with `features`; returns the socket once the
    /// mute has fired and the room is listening again.
    private func muteRace(_ race: Race, features: [String]) throws -> FakeRoomSocket {
        let ears = HookedEars()
        let r = rig(ready: Self.ready(features: features, room: Self.soloRoom), ears: HookedEarsLoader(ears: ears))
        let fired = RoomLock(false)
        let engine = r.engine
        ears.capturing.withLock { $0 = { [weak engine] in engine?.shared.withLock { $0.captureUtt } != nil } }
        let silenceLimit = CaptureRules().silenceLimit
        ears.hook.withLock { $0 = { [weak engine] n -> Bool? in
            guard let engine else { return nil }
            func end() { engine.shared.withLock { $0.endCaptureFor = $0.captureUtt } }
            func mute() { engine.setMuted(true); fired.withLock { $0 = true } }
            switch race {
            case .endAndMuteInOneFrame:
                if n == 3 { end(); mute() }
            case .endpointerLastFrame:
                // 5 speech frames, then silence: the frame that ends it.
                if n == 5 + silenceLimit { mute() }
                return n <= 5
            case .muteWhileListeningAfterEnd:
                if n == 3 { end() }
                if n == 4 { mute() }
            }
            return nil
        } }
        let socket = try up(r, held: false)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.queue(1_000, frames: 3_000)
        waitFor("the mute landed") { fired.withLock { $0 } }
        waitFor("listening again") { r.engine.status.phase == .listening && !r.engine.status.micLive }
        return socket
    }

    func testAMuteInTheSameFrameAsAnEndCaptureSendsNoUtteranceEnd() throws {
        let socket = try muteRace(.endAndMuteInOneFrame, features: Self.withCancel)
        XCTAssertEqual(.object(RoomProtocol.captureCancel(claim: nil, utt: 1, reason: "muted")), socket.first("capture_cancel"))
        XCTAssertNil(socket.first("utterance_end"))
    }

    func testAMuteOnTheEndpointersLastFrameSendsNoUtteranceEnd() throws {
        let socket = try muteRace(.endpointerLastFrame, features: Self.withCancel)
        XCTAssertEqual(.object(RoomProtocol.captureCancel(claim: nil, utt: 1, reason: "muted")), socket.first("capture_cancel"))
        XCTAssertNil(socket.first("utterance_end"))
    }

    func testAMuteWhileListeningOnAfterTheEndSendsNoUtteranceEnd() throws {
        let socket = try muteRace(.muteWhileListeningAfterEnd, features: Self.withCancel)
        XCTAssertEqual(.object(RoomProtocol.captureCancel(claim: nil, utt: 1, reason: "muted")), socket.first("capture_cancel"))
        XCTAssertNil(socket.first("utterance_end"))
    }

    func testTheSameMuteRacesOnAnOldHouseSendNothingAtAll() throws {
        for race in [Race.endAndMuteInOneFrame, .endpointerLastFrame, .muteWhileListeningAfterEnd] {
            let socket = try muteRace(race, features: Self.withClaims)
            XCTAssertNil(socket.first("utterance_end"), "\(race)")
            XCTAssertNil(socket.first("capture_cancel"), "\(race)")
            XCTAssertNil(socket.first("quiet_end"), "\(race)")
        }
    }

    // MARK: - end_capture {claim} on a quiet stream, at any time

    func testEndCaptureForTheClaimAfterCaptureKeepStopsTheStreamAtOnce() throws {
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom))
        let socket = try up(r, held: true)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.queue(1_000, frames: 500)
        r.source.release(1)
        waitFor("wake_claim") { !self.claimFrames(socket).isEmpty }
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"quiet","stream_ms":5000}"#)
        r.source.release(10)
        waitFor("ten frames streamed") { socket.binaries == 10 }
        socket.say(#"{"type":"capture_keep","claim":1,"turn":"t1"}"#)
        waitFor("kept") { r.engine.claims.kept }
        r.source.release(5)
        waitFor("fifteen frames streamed") { socket.binaries == 15 }
        socket.say(#"{"type":"end_capture","claim":1}"#)
        waitFor("stopped") { r.engine.claims.stopped }
        r.source.release(1)
        waitFor("quiet_end") { socket.first("quiet_end") != nil }
        let end = try XCTUnwrap(socket.first("quiet_end"))
        XCTAssertEqual(.string("stopped"), end["reason"])
        XCTAssertEqual(.int(1), end["claim"])
        XCTAssertEqual(.int(16), end["frames"], "the frame in hand, and no more")
        r.source.release(10)
        XCTAssertEqual(16, socket.binaries)
        XCTAssertNil(socket.first("capture_cancel"))
        XCTAssertNil(socket.first("utterance_end"))
        XCTAssertEqual(1, socket.all("quiet_end").count)
    }

    func testEndCaptureForTheClaimLateInTheStreamStopsItBeforeTheLimit() throws {
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom))
        let socket = try up(r, held: true)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.release(1)
        waitFor("wake_claim") { !self.claimFrames(socket).isEmpty }
        // 150 ms = 5 frames: the stream is one frame from its limit.
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"quiet","stream_ms":150}"#)
        r.source.release(4)
        waitFor("four frames streamed") { socket.binaries == 4 }
        socket.say(#"{"type":"end_capture","claim":1}"#)
        waitFor("stopped") { r.engine.claims.stopped }
        r.source.release(1)
        waitFor("quiet_end") { socket.first("quiet_end") != nil }
        let end = try XCTUnwrap(socket.first("quiet_end"))
        XCTAssertEqual(.string("stopped"), end["reason"])
        XCTAssertEqual(.int(5), end["frames"])
        r.source.release(10)
        XCTAssertEqual(5, socket.binaries)
        XCTAssertEqual(1, socket.all("quiet_end").count)
    }

    func testAQuietGrantAfterFailingOpenCancelsTheTurnAndClosesTheQuietStream() throws {
        let r = rig(ready: Self.ready(features: Self.withClaims, room: Self.claimRoom), claimWaitMS: WakeClaim.failOpenMS)
        r.clips.holdFirstChime()
        let socket = try up(r, held: false)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        // Failed open: it chimes (held here), as owner, with no grant.
        waitFor("the owner's chime") { r.clips.chimes == 1 }
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"quiet","stream_ms":2000}"#)
        waitFor("revoked") { r.engine.claims.revoked(1) }
        r.clips.gate.signal()
        waitFor("quiet_end") { socket.first("quiet_end") != nil }
        let end = try XCTUnwrap(socket.first("quiet_end"))
        XCTAssertEqual(.int(1), end["claim"])
        XCTAssertEqual(.int(0), end["frames"])
        XCTAssertEqual(.string("stopped"), end["reason"])
        XCTAssertNil(socket.first("utterance_start"), "another device owns the turn")
        waitFor("listening again") { r.engine.status.phase == .listening }
        XCTAssertNil(socket.first("utterance_start"))
    }

    // MARK: - a mute after a quiet stream, a wake given up, a stalled capture (PC #265, #268)

    /// The engine's clock, moved by the test: the real monotonic clock plus
    /// an offset, so no test waits out a 60 s window.
    final class SkewClock: @unchecked Sendable {
        private let offset = RoomLock<Int64>(0)
        func advance(ms: Int64) { offset.withLock { $0 += ms } }
        var clock: @Sendable () -> Int64 { { [self] in RoomClock.monotonicMS() + offset.withLock { $0 } } }
    }

    /// A quiet stream of claim 1 (three frames), over.
    private func aQuietStream(_ r: Rig) throws -> FakeRoomSocket {
        let socket = try up(r, held: true)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.release(1)
        waitFor("wake_claim") { !self.claimFrames(socket).isEmpty }
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"quiet","stream_ms":90}"#)
        r.source.release(10)
        waitFor("quiet_end") { socket.first("quiet_end") != nil }
        waitFor("listening again") { r.engine.status.phase == .listening && !r.engine.status.micLive }
        return socket
    }

    func testAMuteTenSecondsAfterAQuietStreamSendsCaptureCancelWithItsClaim() throws {
        let skew = SkewClock()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom), clock: skew.clock)
        let socket = try aQuietStream(r)
        skew.advance(ms: 10_000)
        r.engine.setMuted(true)
        XCTAssertEqual(.object(RoomProtocol.captureCancel(claim: 1, utt: nil, reason: "muted")), socket.first("capture_cancel"))
        XCTAssertEqual(1, socket.all("capture_cancel").count)
        XCTAssertNil(socket.first("utterance_end"))
        // A second mute has no stream left to name.
        r.engine.setMuted(false)
        r.engine.setMuted(true)
        XCTAssertEqual(1, socket.all("capture_cancel").count)
    }

    func testAMuteSixtyOneSecondsAfterAQuietStreamSendsNothing() throws {
        let skew = SkewClock()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom), clock: skew.clock)
        let socket = try aQuietStream(r)
        skew.advance(ms: 61_000)
        r.engine.setMuted(true)
        XCTAssertNil(socket.first("capture_cancel"))
        XCTAssertFalse(r.engine.shared.withLock { $0.lateMute.isPending }, "nothing kept either")
    }

    func testAMuteWhileAQuietStreamIsLiveSaysMutedInItsQuietEndOnANewHouseAndStoppedOnAnOldOne() throws {
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom))
        let socket = try up(r, held: true)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.release(1)
        waitFor("wake_claim") { !self.claimFrames(socket).isEmpty }
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"quiet","stream_ms":5000}"#)
        r.source.release(10)
        waitFor("ten frames streamed") { socket.binaries == 10 }
        r.engine.setMuted(true)
        r.source.release(1)
        waitFor("quiet_end") { socket.first("quiet_end") != nil }
        XCTAssertEqual(.string("muted"), socket.first("quiet_end")?["reason"])
        // (The old house's `stopped` is testMuteStopsAQuietStreamAtOnceAndItSaysSo.)
    }

    /// The stream (claim 1) done, the link dropped and not yet back; the
    /// next socket opens and says nothing until the test says `ready`.
    private func offlineAfterAQuietStream(_ r: Rig) throws -> FakeRoomSocket {
        let socket = try aQuietStream(r)
        r.transport.onOpen.withLock { $0 = nil }
        socket.serverClose()
        waitFor("offline") { r.engine.status.link != .ready }
        return socket
    }

    /// Says `ready` on the next socket and waits for what `onReady` sends
    /// right after the late mute (`volume_status`).
    private func readyAgain(_ r: Rig, sockets: Int, features: [String] = withCancel) throws -> FakeRoomSocket {
        waitFor("the next socket") { r.transport.sockets.count == sockets }
        let next = try XCTUnwrap(r.transport.last)
        // The engine takes the socket a moment after it exists: a `ready`
        // said before that has nowhere to send what it answers with.
        waitFor("the engine holds the socket") { r.engine.holds(next) }
        next.say(Self.ready(features: features, room: Self.claimRoom))
        waitFor("ready again") { next.first("volume_status") != nil }
        return next
    }

    func testAMuteWhileNotReadyThenReadyWithinSixtySecondsSendsExactlyOneCaptureCancel() throws {
        let skew = SkewClock()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom), clock: skew.clock)
        let first = try offlineAfterAQuietStream(r)
        skew.advance(ms: 20_000)
        r.engine.setMuted(true)
        XCTAssertNil(first.all("capture_cancel").first, "the dead socket got nothing")
        skew.advance(ms: 30_000)
        let next = try readyAgain(r, sockets: 2)
        XCTAssertEqual(.object(RoomProtocol.captureCancel(claim: 1, utt: nil, reason: "muted")), next.first("capture_cancel"))
        XCTAssertEqual(1, next.all("capture_cancel").count)
        XCTAssertEqual(0, first.all("capture_cancel").count)
        XCTAssertFalse(r.engine.shared.withLock { $0.lateMute.isPending }, "said once")
    }

    func testReadyAfterSixtySecondsOfTheMuteSendsNothing() throws {
        let skew = SkewClock()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom), clock: skew.clock)
        _ = try offlineAfterAQuietStream(r)
        r.engine.setMuted(true)
        XCTAssertTrue(r.engine.shared.withLock { $0.lateMute.isPending }, "kept while it may still count")
        skew.advance(ms: 61_000)
        let next = try readyAgain(r, sockets: 2)
        XCTAssertNil(next.first("capture_cancel"))
        XCTAssertFalse(r.engine.shared.withLock { $0.lateMute.isPending })
    }

    func testReadyOnAnotherHouseSendsNothing() throws {
        let store = RoomStore.inMemory()
        let a = RoomEnrolment(coreURL: "http://192.168.1.30:6370", fingerprint: core.fingerprint, roomID: "kitchen", roomLabel: "Kitchen")
        XCTAssertTrue(store.enrol(a))
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom), store: store)
        _ = try offlineAfterAQuietStream(r)
        r.engine.setMuted(true)
        XCTAssertTrue(r.engine.shared.withLock { $0.lateMute.isPending })
        // The phone is moved to another house, and dials it.
        r.engine.stop()
        let b = RoomEnrolment(coreURL: "http://192.168.1.31:6370", fingerprint: core.fingerprint, roomID: "kitchen", roomLabel: "Kitchen")
        XCTAssertTrue(store.enrol(b))
        r.transport.onOpen.withLock { $0 = nil }
        r.engine.start()
        let next = try readyAgain(r, sockets: 2)
        XCTAssertTrue(next.url.contains("192.168.1.31"), next.url)
        XCTAssertNil(next.first("capture_cancel"), "a mute is never sent to a different house")
    }

    func testAStopForgetsALateMuteSoAStartNeverSendsIt() throws {
        let store = RoomStore.inMemory()
        let a = RoomEnrolment(coreURL: "http://192.168.1.30:6370", fingerprint: core.fingerprint, roomID: "kitchen", roomLabel: "Kitchen")
        XCTAssertTrue(store.enrol(a))
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom), store: store)
        _ = try offlineAfterAQuietStream(r)
        r.engine.setMuted(true)
        XCTAssertTrue(r.engine.shared.withLock { $0.lateMute.isPending })
        r.engine.stop()
        XCTAssertFalse(r.engine.shared.withLock { $0.lateMute.isPending })
        r.transport.onOpen.withLock { $0 = nil }
        r.engine.start()
        let next = try readyAgain(r, sockets: 2)
        XCTAssertNil(next.first("capture_cancel"))
    }

    /// A quiet stream on house X, the phone stopped and re-enrolled to Y,
    /// then muted within 60 s: Y is never told of X's claim.
    func testAQuietStreamOnOneHouseIsNeverMutedToAnotherHouse() throws {
        let store = RoomStore.inMemory()
        let x = RoomEnrolment(coreURL: "http://192.168.1.30:6370", fingerprint: core.fingerprint, roomID: "kitchen", roomLabel: "Kitchen")
        XCTAssertTrue(store.enrol(x))
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom), store: store)
        let first = try aQuietStream(r)
        r.engine.stop()
        let y = RoomEnrolment(coreURL: "http://192.168.1.31:6370", fingerprint: core.fingerprint, roomID: "kitchen", roomLabel: "Kitchen")
        XCTAssertTrue(store.enrol(y))
        r.engine.setMuted(true)
        XCTAssertNil(first.first("capture_cancel"), "not to X's closed socket either")
        r.transport.onOpen.withLock { $0 = nil }
        r.engine.start()
        let next = try readyAgain(r, sockets: 2)
        XCTAssertTrue(next.url.contains("192.168.1.31"), next.url)
        XCTAssertNil(next.first("capture_cancel"), "a mute is never sent to a different house")
    }

    func testAnOldHouseGetsNoMuteFramesAtAll() throws {
        let skew = SkewClock()
        let r = rig(ready: Self.ready(features: Self.withClaims, room: Self.claimRoom), clock: skew.clock)
        let socket = try aQuietStream(r)
        r.engine.setMuted(true)
        XCTAssertNil(socket.first("capture_cancel"))
        // Offline, muted, back on the same old house: nothing again.
        let r2 = rig(ready: Self.ready(features: Self.withClaims, room: Self.claimRoom), clock: skew.clock)
        _ = try offlineAfterAQuietStream(r2)
        r2.engine.setMuted(true)
        let next = try readyAgain(r2, sockets: 2, features: Self.withClaims)
        XCTAssertNil(next.first("capture_cancel"))
        XCTAssertNil(next.first("quiet_end"))
        XCTAssertNil(next.first("utterance_end"))
    }

    // MARK: a wake given up before its capture says its reason only

    /// A solo room (no claim): the wake chimes, and `during` runs while the
    /// chime is held (the greeting).
    private func wakeThenDuringTheChime(features: [String], _ during: (Rig) -> Void) throws -> FakeRoomSocket {
        let r = rig(ready: Self.ready(features: features, room: Self.soloRoom))
        r.clips.holdFirstChime()
        let socket = try up(r, held: false)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.queue(1_000, frames: 60)
        waitFor("the chime") { r.clips.chimes == 1 }
        during(r)
        r.clips.gate.signal()
        waitFor("the turn is over") { r.engine.status.phase != .ack && r.engine.status.phase != .capturing }
        return socket
    }

    private func assertOnlyReason(_ socket: FakeRoomSocket, _ reason: String, file: StaticString = #filePath, line: UInt = #line) {
        waitFor("capture_cancel", 30, { socket.first("capture_cancel") != nil }, file: file, line: line)
        XCTAssertEqual(.object(RoomProtocol.captureCancel(claim: nil, utt: nil, reason: reason)), socket.first("capture_cancel"), file: file, line: line)
        let frame = socket.first("capture_cancel")
        XCTAssertNil(frame?["claim"], "left out, never null", file: file, line: line)
        XCTAssertNil(frame?["utt"], "left out, never null", file: file, line: line)
        XCTAssertEqual(1, socket.all("capture_cancel").count, file: file, line: line)
        XCTAssertNil(socket.first("utterance_start"), file: file, line: line)
        XCTAssertNil(socket.first("utterance_end"), file: file, line: line)
        XCTAssertNil(socket.first("quiet_end"), file: file, line: line)
    }

    /// Exit: muted during the greeting (nothing claimed).
    func testAWakeCutByAMuteDuringTheGreetingSendsCaptureCancelWithOnlyItsReason() throws {
        let socket = try wakeThenDuringTheChime(features: Self.withCancel) { $0.engine.setMuted(true) }
        assertOnlyReason(socket, "muted")
    }

    /// Exit: a call opened during the greeting, before `utterance_start`.
    func testAWakeCutByACallDuringTheGreetingSendsCaptureCancelWithOnlyItsReason() throws {
        let socket = try wakeThenDuringTheChime(features: Self.withCancel) { $0.engine.shared.withLock { $0.inCall = true } }
        assertOnlyReason(socket, "call")
    }

    /// Exit: a call that is only OPENING (`await_ready`) during the greeting.
    func testAWakeCutByACallThatIsOpeningSendsCaptureCancelWithOnlyItsReason() throws {
        let socket = try wakeThenDuringTheChime(features: Self.withCancel) { r in
            r.engine.shared.withLock { $0.acceptingAudio = true }
            r.socket?.say(Self.dropinStart)
        }
        assertOnlyReason(socket, "call")
    }

    func testAnOldHouseGetsNothingForAWakeGivenUp() throws {
        let socket = try wakeThenDuringTheChime(features: Self.withClaims) { $0.engine.setMuted(true) }
        XCTAssertNil(socket.first("capture_cancel"))
        XCTAssertNil(socket.first("utterance_start"))
        XCTAssertNil(socket.first("utterance_end"))
        XCTAssertNil(socket.first("quiet_end"))
        let old2 = try wakeThenDuringTheChime(features: ["speech_pause", "end_capture"]) { r in r.engine.shared.withLock { $0.inCall = true } }
        XCTAssertNil(old2.first("capture_cancel"))
        XCTAssertNil(old2.first("utterance_end"), "no capture on a call already open")
    }

    // MARK: a stalled capture, and the bare response_end that answers it

    private static let bareDroppedResponseEnd =
        #"{"type":"response_end","interrupted":true,"expect_followup":false,"ignored":true,"duplicate":true}"#

    /// A capture whose audio stalled (the held mic gives no more frames after
    /// the first few), the call pairs and the house drops the leg's capture:
    /// `end_capture {utt}`.
    /// `opening`: the call waits for the reply that announces it
    /// (`await_ready`), so the phone is still in its capture (`.capturing`);
    /// else it pairs at once (the call's own phase).
    private func stalledCapturePairedWithACall(_ r: Rig, opening: Bool = false) throws -> FakeRoomSocket {
        let socket = try up(r, held: true)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.queue(1_000, frames: 3_000)
        r.source.release(1)
        waitFor("wake_claim") { !self.claimFrames(socket).isEmpty }
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"owner"}"#)
        // The acknowledgement's frames, and a few of the command: then held.
        // `playAndDrop` reads a varying number of frames while the chime plays,
        // so the frames are let through one at a time until the capture's
        // audio is on its way (never a fixed count).
        r.source.release(RoomEngine.ackTailFrames + 10)
        waitFor("utterance_start") {
            if socket.first("utterance_start") == nil { r.source.release(1) }
            return socket.first("utterance_start") != nil
        }
        waitFor("audio on its way") {
            if socket.binaries < 3 { r.source.release(1) }
            return socket.binaries >= 3
        }
        waitFor("the mic stalled") { r.source.stalled }
        if opening {
            openingCall(socket, r)
            waitFor("a call opening") { r.engine.callOpening }
        } else {
            socket.say(Self.dropinStartNow)
            waitFor("in the call") { r.engine.inCall }
        }
        socket.say(#"{"type":"end_capture","utt":1}"#)
        waitFor("the end landed") { r.engine.shared.withLock { $0.endCaptureFor } == 1 }
        return socket
    }

    /// The call's own audio is going out again: frames the phone relays,
    /// counted from the socket.
    private func callAudioResumes(_ socket: FakeRoomSocket, _ r: Rig, file: StaticString = #filePath, line: UInt = #line) {
        r.source.free()
        let before = socket.binaries
        waitFor("call audio resumes", 10, { socket.binaries > before + 5 }, file: file, line: line)
        waitFor("the call's phase", 10, { r.engine.status.phase == .call }, file: file, line: line)
    }

    /// The order the house documents: the stalled phone's `utterance_end`
    /// comes, and is answered by a bare `response_end`.
    func testABareResponseEndAfterAStalledUtteranceEndEndsTheTurnAtOnceAndCallAudioResumes() throws {
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom))
        let socket = try stalledCapturePairedWithACall(r)
        // The mic comes back: the capture sees the end, listens on a moment
        // (it needs frames for that) and sends its `utterance_end`.
        r.source.free()
        waitFor("utterance_end") { socket.first("utterance_end") != nil }
        XCTAssertEqual(.string("server_endpoint"), socket.first("utterance_end")?["exit_reason"])
        XCTAssertNil(socket.first("capture_cancel"), "a capture the house ended is answered, not cancelled")
        r.source.hold()
        let relayed = socket.binaries
        socket.say(Self.bareDroppedResponseEnd)
        callAudioResumes(socket, r)
        XCTAssertGreaterThan(socket.binaries, relayed)
        XCTAssertEqual(1, socket.all("utterance_end").count)
    }

    /// The real frame order with a call that is only OPENING (the phone is
    /// still in its capture): `end_capture`, the phone's `utterance_end`,
    /// then the bare `response_end`; the turn ends at once and call audio
    /// resumes.
    func testEndCaptureThenUtteranceEndThenBareResponseEndWhileACallOpensEndsTheTurnAtOnce() throws {
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom))
        let socket = try stalledCapturePairedWithACall(r, opening: true)
        XCTAssertEqual(.capturing, r.engine.status.phase)
        r.source.free()
        waitFor("utterance_end") { socket.first("utterance_end") != nil }
        r.source.hold()
        socket.say(Self.bareDroppedResponseEnd)
        waitFor("the call opens", 10, { r.engine.inCall })
        callAudioResumes(socket, r)
        XCTAssertEqual(1, socket.all("utterance_end").count)
        XCTAssertNil(socket.first("capture_cancel"))
    }

    /// An earlier reply's `response_end` that lands while the phone listens
    /// on after the house's `end_capture` (before its own `utterance_end`) is
    /// not the answer to this capture: it ends nothing and sets no follow-up.
    func testAnEarlierRepliesResponseEndDuringListenAfterEndDoesNotEndTheTurn() throws {
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom))
        let socket = try stalledCapturePairedWithACall(r, opening: true)
        let queued = r.source.queued
        r.source.release(1)
        waitFor("the capture took its frame") { r.source.queued < queued }
        XCTAssertNil(socket.first("utterance_end"), "still listening on, the mic held")
        socket.say(#"{"type":"response_end","interrupted":false,"expect_followup":true}"#)
        XCTAssertEqual(.capturing, r.engine.status.phase)
        XCTAssertFalse(r.engine.shared.withLock { $0.responseEndSeen })
        XCTAssertFalse(r.engine.shared.withLock { $0.expectFollowup }, "no follow-up from an earlier reply")
        r.source.free()
        waitFor("utterance_end") { socket.first("utterance_end") != nil }
        XCTAssertFalse(r.engine.shared.withLock { $0.responseEndSeen }, "only the answer to this capture ends the turn")
        r.source.hold()
        socket.say(Self.bareDroppedResponseEnd)
        waitFor("the call opens", 10, { r.engine.inCall })
        callAudioResumes(socket, r)
    }

    /// An ordinary reply's `response_end` (no `end_capture` for the capture)
    /// still does not end a capture's wait: the announcement's end is
    /// ignored, as before.
    func testAResponseEndDuringACaptureThatTheHouseDidNotEndStillDoesNotEndTheWait() throws {
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom))
        let socket = try ownerCapturing(r)
        socket.say(#"{"type":"response_end","interrupted":true}"#)
        waitFor("still capturing") { r.engine.status.phase == .capturing }
        XCTAssertFalse(r.engine.shared.withLock { $0.responseEndSeen })
    }


    // MARK: - the Mute the house believes (`mic_state`)

    private static let withMic = withCancel + ["mic_state"]

    /// The Mute the house last heard: the `muted` of the last `mic_state`,
    /// and whether that frame is also the last frame of any kind.
    private func lastWord(_ s: FakeRoomSocket) -> (muted: Bool?, last: Bool) {
        let frames = s.frames
        guard let at = frames.lastIndex(where: { $0["type"]?.stringValue == "mic_state" }) else { return (nil, false) }
        var muted: Bool?
        if case .bool(let b)? = frames[at]["muted"] { muted = b }
        return (muted, at == frames.count - 1)
    }

    /// A Mute that lands after the turn took its count and before the claim
    /// goes: no claim goes (the house reads one as an open microphone), and
    /// the house's last word is `mic_state {muted: true}`.
    func testAMuteBetweenTheWakeAndTheClaimSendsNoClaim() throws {
        let r = rig(ready: Self.ready(features: Self.withMic, room: Self.claimRoom))
        let socket = try up(r, held: true)
        let fired = RoomLock(false)
        let stopsBefore = r.music.stops.withLock { $0 }
        r.engine.seams.withLock { $0.beforeClaim = { [weak engine = r.engine] in
            engine?.setMuted(true)
            fired.withLock { $0 = true }
        } }
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.release(1)
        waitFor("the window") { fired.withLock { $0 } }
        waitFor("the turn is over") { !r.engine.shared.withLock { $0.inTurn } }
        XCTAssertTrue(claimFrames(socket).isEmpty, "a claim after the mute would say the microphone is open")
        XCTAssertEqual(0, r.clips.chimes, "no chime or greeting for a muted turn")
        XCTAssertEqual(0, r.music.stops.withLock { $0 } - stopsBefore, "the music is not stopped")
        XCTAssertNil(socket.first("utterance_start"))
        let word = lastWord(socket)
        XCTAssertEqual(true, word.muted)
        XCTAssertTrue(word.last, "\(socket.types())")
    }

    /// The same window before the trigger `utterance_start`.
    func testAMuteBetweenTheClaimAndTheUtteranceStartSendsNoStart() throws {
        let r = rig(ready: Self.ready(features: Self.withMic, room: Self.claimRoom), claimWaitMS: WakeClaim.failOpenMS)
        let socket = try up(r, held: false)
        let fired = RoomLock(false)
        r.engine.seams.withLock { $0.beforeUtteranceStart = { [weak engine = r.engine] in
            engine?.setMuted(true)
            fired.withLock { $0 = true }
        } }
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        waitFor("the window") { fired.withLock { $0 } }
        waitFor("the turn is over") { !r.engine.shared.withLock { $0.inTurn } }
        XCTAssertNil(socket.first("utterance_start"))
        XCTAssertEqual(true, lastWord(socket).muted)
        // Whatever follows the claim, the last thing said is the Mute.
        XCTAssertTrue(lastWord(socket).last, "\(socket.types())")
    }

    /// A claim that is then told to stand down sends nothing more: the last
    /// frame is still `mic_state` with the current state, so the house never
    /// keeps the "open" the claim implied. A Mute after it says so too.
    func testAfterAClaimThatStandsDownTheLastFrameIsTheCurrentMute() throws {
        let r = rig(ready: Self.ready(features: Self.withMic, room: Self.claimRoom))
        let socket = try up(r, held: true)
        r.source.queue(FakeRoomEars.wakeMark, frames: 1)
        r.source.release(1)
        waitFor("wake_claim") { !self.claimFrames(socket).isEmpty }
        var word = lastWord(socket)
        XCTAssertEqual(false, word.muted)
        XCTAssertTrue(word.last, "the claim is followed by the Mute: \(socket.types())")
        r.engine.setMuted(true)
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"quiet","stream_ms":0}"#)
        waitFor("the turn is over") { !r.engine.shared.withLock { $0.inTurn } }
        word = lastWord(socket)
        XCTAssertEqual(true, word.muted)
        XCTAssertTrue(word.last, "\(socket.types())")
    }

}

private extension RoomJSON {
    var intValue: Int {
        if case .int(let n) = self { return Int(n) }
        return -1
    }
}
