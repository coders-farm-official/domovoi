import Foundation
import XCTest
@testable import DomovoiKit

/// A reply the house never finishes no longer keeps the room deaf
/// (``ReplyWatch``, PC #296/#297), and the lows found in the review of #300:
/// no audio frame follows a Mute, a Mute ends the turn it came in, a wake
/// while a call opens is acted on only for a house that says it hangs up.
/// The engine on fakes, with a clock the test moves.
final class RoomReplyDeadlineTests: XCTestCase {

    typealias Paced = RoomWakeClaimEngineTests.PacedPCMSource

    private let core = RoomTestCore()
    private var engines: [RoomEngine] = []

    override func tearDown() {
        for e in engines { e.stop() }
        engines = []
        super.tearDown()
    }

    // MARK: - the rig

    struct Rig {
        let engine: RoomEngine
        let transport: FakeRoomTransport
        let clips: RoomWakeClaimEngineTests.RecordingClips
        let directory: URL
        var socket: FakeRoomSocket? { transport.last }
    }

    static let withCancel = ["speech_pause", "end_capture", "wake_claim", "capture_cancel"]
    static let hangUp = "hang_up_while_opening"
    static let claimRoom = #"{"room_id":"kitchen","name":"Kitchen","shared":true,"claim":true}"#
    static let soloRoom = #"{"room_id":"kitchen","name":"Kitchen","shared":false,"claim":false}"#

    static func ready(features: [String], room: String? = nil, beat: Int? = nil) -> String {
        let f = features.map { "\"\($0)\"" }.joined(separator: ",")
        let r = room.map { #","room":\#($0)"# } ?? ""
        let b = beat.map { #","reply_beat_sec":\#($0)"# } ?? ""
        return #"{"type":"ready","protocol_version":"0.1","room_id":"kitchen","features":[\#(f)]\#(r)\#(b)}"#
    }

    func rig<Source: RoomPCMSource & Sendable>(
        ready: String, source: Source, clock: @escaping @Sendable () -> Int64 = RoomClock.monotonicMS,
        store given: (any RoomKeeping)? = nil, output: any RoomSpeakerOutput = RoomSilentSpeakerOutput(),
        ears: any RoomEarsLoading = FakeRoomEarsLoader()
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
        let clips = RoomWakeClaimEngineTests.RecordingClips()
        let dir = RoomTestKit.tempDir()
        let engine = RoomEngine(parts: RoomEngineParts(
            store: store, ears: ears, pcm: { source }, device: FixedRoomDeviceFacts(), directory: dir,
            acquireMic: { {} }, micRefusal: { nil },
            http: http, transport: transport, wifi: FakeRoomWifi(),
            speaker: RoomSpeaker(output: output, now: clock), clips: clips, music: FakeRoomMusic(),
            echoCanceller: true, wakeWordsMax: 5, clock: clock, claimWaitMS: 30_000
        ))
        engines.append(engine)
        transport.bind(engine)
        return Rig(engine: engine, transport: transport, clips: clips, directory: dir)
    }

    func waitFor(_ what: String, _ seconds: Double = 30, _ condition: () -> Bool, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(RoomTestKit.wait(seconds, condition), "never: \(what)", file: file, line: line)
    }

    func up(_ r: Rig) throws -> FakeRoomSocket {
        r.engine.start()
        waitFor("ready") { r.engine.status.link == .ready }
        r.engine.useModels(RoomModelFiles(melspectrogram: r.directory, embedding: r.directory, vad: r.directory, wake: r.directory, wakeKey: "hey_jarvis"))
        waitFor("wake ready") { r.engine.status.wakeReady }
        return try XCTUnwrap(r.transport.last)
    }

    static let responseStart = #"{"type":"response_start","text":"Hello","audio_sample_rate":22050}"#
    static let audio = Data(repeating: 1, count: 640)

    func speaking(_ r: Rig) -> Bool { r.engine.parts.speaker.active }

    /// The listening thread has been round its loop at least once since:
    /// two frames queued, both taken (each loop begins with the deadline's
    /// check).
    func drain(_ source: Paced) {
        source.queue(2, frames: 2)
        waitFor("the loop went round") { source.queued == 0 }
    }

    func wake(_ source: Paced, speech: Int = 60) {
        source.queue(FakeRoomEars.wakeMark, frames: 1)
        source.queue(1_000, frames: speech)
    }

    /// A wake taken to the start of its capture with the microphone held
    /// there: frames are handed over one at a time (the acknowledgement's
    /// drop window reads however many it needs), so none of what the test
    /// queues next is swallowed by it, and the capture lasts as long as the
    /// test holds it. Without this, a slow runner let the acknowledgement
    /// drop the test's speech (the capture then ran on to its length limit,
    /// which is a cooldown for the next wake) or let a capture of a few
    /// hundred milliseconds end before the test's next step.
    func wakeIntoCapture(_ source: Paced, _ r: Rig) {
        source.hold()
        waitFor("held") { source.stalled }
        source.queue(FakeRoomEars.wakeMark, frames: 1)
        while r.engine.status.phase != .capturing {
            source.release(1)
            waitFor("one frame was read") { source.stalled || r.engine.status.phase == .capturing }
        }
        waitFor("held in the capture") { source.stalled }
    }

    // MARK: - the deadline

    /// A house that beats (`reply_beat_sec`): a reply it never ends keeps the
    /// room deaf for 25 s from its last word, then the wake works again.
    func testAReplyThatNeverEndsIsClosedAfter25SecondsWithBeatsAndTheWakeWorksAgain() throws {
        let skew = RoomWakeClaimEngineTests.SkewClock()
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom, beat: 8), source: source, clock: skew.clock)
        let socket = try up(r)
        // An announcement: no turn, no `response_end` ever.
        socket.say(Self.responseStart)
        socket.events.binary(Self.audio)
        XCTAssertTrue(speaking(r))
        // Deaf: a wake is dropped while it speaks.
        wake(source)
        waitFor("the wake was read") { source.queued == 0 }
        XCTAssertNil(socket.first("utterance_start"))
        // (The clock is the real one plus the test's offset, so a second of
        // margin; the exact edge is ``ReplyWatchTests``.)
        skew.advance(ms: 24_000)
        drain(source)
        XCTAssertTrue(speaking(r), "not yet: 25 s are from the last word")
        skew.advance(ms: 2_000)
        waitFor("the speaker was let go") { !self.speaking(r) }
        waitFor("listening") { r.engine.status.phase == .listening }
        // Nothing was shown or said for it.
        XCTAssertNil(socket.first("capture_cancel"))
        XCTAssertNil(socket.first("utterance_start"))
        XCTAssertEqual(.ready, r.engine.status.link, "nothing shown")
        wake(source)
        waitFor("a wake works") { socket.first("utterance_start") != nil }
    }

    /// An older house says no `reply_beat_sec`: 120 s, from the last word.
    func testAHouseWithNoReplyBeatSecUses120Seconds() throws {
        let skew = RoomWakeClaimEngineTests.SkewClock()
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom), source: source, clock: skew.clock)
        let socket = try up(r)
        socket.say(Self.responseStart)
        socket.events.binary(Self.audio)
        XCTAssertTrue(speaking(r))
        skew.advance(ms: 25_000)
        drain(source)
        XCTAssertTrue(speaking(r), "25 s is nothing to an older house")
        skew.advance(ms: 94_000)
        drain(source)
        XCTAssertTrue(speaking(r))
        skew.advance(ms: 2_000)
        waitFor("the speaker was let go at 120 s") { !self.speaking(r) }
        wake(source)
        waitFor("a wake works") { socket.first("utterance_start") != nil }
    }

    /// `reply_beat_sec` of 0 is not a beat (only its presence above 0 counts).
    func testAReplyBeatSecOfZeroIsAnOldHouse() throws {
        XCTAssertEqual(false, Self.replyBeats(#"{"type":"ready","reply_beat_sec":0}"#))
        XCTAssertEqual(false, Self.replyBeats(#"{"type":"ready"}"#))
        XCTAssertEqual(true, Self.replyBeats(#"{"type":"ready","reply_beat_sec":8}"#))
        XCTAssertEqual(true, Self.replyBeats(#"{"type":"ready","reply_beat_sec":3,"later":[1]}"#), "only its presence counts")
        XCTAssertEqual(.replyBeat, RoomProtocol.parse(#"{"type":"reply_beat"}"#))
        XCTAssertEqual(.replyBeat, RoomProtocol.parse(#"{"type":"reply_beat","reply":4,"x":{"y":1}}"#), "unknown fields are fine")
    }

    private static func replyBeats(_ text: String) -> Bool? {
        if case let .ready(_, _, _, _, _, _, beats) = RoomProtocol.parse(text) { return beats }
        return nil
    }

    /// The deadline is from the last `reply_beat`, never from the start.
    func testBeatsKeepAReplyAlive() throws {
        let skew = RoomWakeClaimEngineTests.SkewClock()
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom, beat: 8), source: source, clock: skew.clock)
        let socket = try up(r)
        socket.say(Self.responseStart)
        for _ in 0..<10 {
            skew.advance(ms: 20_000)
            socket.say(#"{"type":"reply_beat"}"#)
            drain(source)
            XCTAssertTrue(speaking(r), "a beat 20 s ago")
        }
        skew.advance(ms: 25_000)
        waitFor("closed 25 s after the last beat") { !self.speaking(r) }
    }

    /// Audio keeps it alive too, and a long reply is not cut.
    func testAudioKeepsAReplyAlive() throws {
        let skew = RoomWakeClaimEngineTests.SkewClock()
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom, beat: 8), source: source, clock: skew.clock)
        let socket = try up(r)
        socket.say(Self.responseStart)
        for _ in 0..<10 {
            skew.advance(ms: 20_000)
            socket.events.binary(Self.audio)
            drain(source)
            XCTAssertTrue(speaking(r), "audio 20 s ago")
        }
        skew.advance(ms: 25_000)
        waitFor("closed 25 s after the last audio") { !self.speaking(r) }
    }

    /// Audio that comes after the deadline reopens the speaker (and is
    /// watched again).
    func testAudioAfterTheDeadlineReopensTheSpeaker() throws {
        let skew = RoomWakeClaimEngineTests.SkewClock()
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom, beat: 8), source: source, clock: skew.clock)
        let socket = try up(r)
        socket.say(Self.responseStart)
        skew.advance(ms: 25_000)
        waitFor("closed") { !self.speaking(r) }
        socket.events.binary(Self.audio)
        XCTAssertTrue(speaking(r), "a reply again")
        XCTAssertTrue(r.engine.shared.withLock { $0.acceptingAudio })
        skew.advance(ms: 25_000)
        waitFor("closed again") { !self.speaking(r) }
    }

    /// ... but not over a capture: if the phone is capturing, that audio is
    /// dropped; once it is over, audio reopens it.
    func testAudioAfterTheDeadlineDuringACaptureIsDropped() throws {
        let skew = RoomWakeClaimEngineTests.SkewClock()
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom, beat: 8), source: source, clock: skew.clock)
        let socket = try up(r)
        wakeIntoCapture(source, r)
        // Speech to go on with, handed over only as the test lets it.
        source.queue(1_000, frames: 3_000)
        // An announcement starts over the capture and is never ended.
        socket.say(Self.responseStart)
        XCTAssertTrue(speaking(r))
        skew.advance(ms: 25_000)
        // The capture reads on three frames; the deadline is asked before
        // each, and closes the reply.
        source.release(3)
        waitFor("closed (the capture goes on)") { !self.speaking(r) }
        waitFor("held again") { source.stalled }
        XCTAssertEqual(.capturing, r.engine.status.phase)
        socket.events.binary(Self.audio)
        XCTAssertFalse(speaking(r), "dropped: the phone is capturing")
        XCTAssertFalse(r.engine.shared.withLock { $0.acceptingAudio })
        // The capture ends (Mute); audio then reopens the speaker.
        r.engine.setMuted(true)
        source.free()
        waitFor("the turn is over") { r.engine.status.phase == .listening && !r.engine.status.micLive }
        r.engine.setMuted(false)
        socket.events.binary(Self.audio)
        XCTAssertTrue(speaking(r), "no capture: a reply again")
    }

    /// A normal `response_end` is as it was: the speaker plays out, nothing
    /// is watched after, however long the house is quiet.
    func testANormalResponseEndIsUnchanged() throws {
        let skew = RoomWakeClaimEngineTests.SkewClock()
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom, beat: 8), source: source, clock: skew.clock)
        let socket = try up(r)
        socket.say(Self.responseStart)
        socket.events.binary(Self.audio)
        socket.say(#"{"type":"response_end","interrupted":false,"expect_followup":false}"#)
        waitFor("played out") { !self.speaking(r) }
        // A late audio frame after the end is no reply: the speaker stays off.
        skew.advance(ms: 1_000_000)
        socket.events.binary(Self.audio)
        XCTAssertFalse(speaking(r))
        XCTAssertFalse(r.engine.shared.withLock { $0.acceptingAudio })
        wake(source)
        waitFor("a wake works") { socket.first("utterance_start") != nil }
    }

    /// A turn whose reply starts and never ends: its wait ends at the
    /// deadline (not the 60 s from the turn's start), with the end seen and
    /// no cooldown (the next wake works at once).
    func testATurnsReplyThatNeverEndsEndsItsWaitAtTheDeadlineWithNoCooldown() throws {
        let skew = RoomWakeClaimEngineTests.SkewClock()
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom, beat: 8), source: source, clock: skew.clock)
        let socket = try up(r)
        wakeIntoCapture(source, r)
        // Speech, then the quiet that ends the capture: by its silence, not
        // by its length limit (which is a cooldown of its own).
        source.queue(1_000, frames: 20)
        source.free()
        waitFor("utterance_end") { socket.first("utterance_end") != nil }
        XCTAssertFalse(r.engine.shared.withLock { $0.quietNextWake }, "the capture ended by its silence")
        socket.say(Self.responseStart)
        socket.events.binary(Self.audio)
        waitFor("waiting for the reply") { r.engine.status.phase == .speaking }
        skew.advance(ms: 25_000)
        waitFor("listening again") { r.engine.status.phase == .listening && !self.speaking(r) }
        XCTAssertFalse(r.engine.shared.withLock { $0.quietNextWake }, "no cooldown, as on Android")
        source.queue(FakeRoomEars.wakeMark, frames: 1)
        source.queue(1_000, frames: 20)
        waitFor("the next wake works at once") { socket.all("utterance_start").count == 2 }
    }
}
