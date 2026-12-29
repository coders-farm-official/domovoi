import Foundation
import XCTest
@testable import DomovoiKit

/// The follow-ups to #310 (Core's code read): a Mute undone while the
/// listening thread was stalled, a reply given up before a call, the "call is
/// still connecting" line, the speaker's backlog across a gap, the abandon of
/// a reopened reply, and the send lock's order. The engine on fakes, on the
/// rig of ``RoomReplyDeadlineTests``.
extension RoomReplyDeadlineTests {

    // MARK: - fakes

    /// A microphone whose recorder is NEW each time it starts: what was
    /// buffered before is gone (a fresh `AVAudioEngine` tap). Frames queued
    /// while it is open are read in order, then quiet noise.
    final class FreshRingSource: RoomPCMSource, @unchecked Sendable {
        struct Refused: Error {}
        private let state = RoomLock<(open: Bool, queue: [[Int16]], starts: Int, refuse: Bool)>((false, [], 0, false))

        var starts: Int { state.withLock { $0.starts } }
        /// A start from now on throws.
        func refuseStarts() { state.withLock { $0.refuse = true } }

        func queue(_ sample: Int16, frames count: Int) {
            state.withLock { $0.queue += Array(repeating: [Int16](repeating: sample, count: RoomAudioFrame.samples), count: count) }
        }

        func start(call: Bool) throws {
            try state.withLock { s in
                if s.refuse { throw Refused() }
                s.open = true
                s.queue.removeAll()
                s.starts += 1
            }
        }

        func read(into frame: inout [Int16]) -> Int {
            Thread.sleep(forTimeInterval: 0.001)
            let next: [Int16]?? = state.withLock { s in
                guard s.open else { return .none }
                return .some(s.queue.isEmpty ? nil : s.queue.removeFirst())
            }
            guard let next else { return -1 }
            for i in frame.indices { frame[i] = next?[i] ?? Int16((i % 5) - 2) | 1 }
            return frame.count
        }

        func stop() { state.withLock { $0.open = false } }
    }

    /// Ears that can be made to stall in a wake-word step (a model reload):
    /// ``arm()``, then the next frame blocks until ``release()``. Records the
    /// first sample of every frame it was given.
    final class StallEars: RoomEars, @unchecked Sendable {
        private let state = RoomLock<(armed: Bool, stalled: Bool, seen: [Int16], calls: Int)>((false, false, [], 0))
        private let gate = DispatchSemaphore(value: 0)

        func arm() { state.withLock { $0.armed = true } }
        func release() { gate.signal() }
        var stalled: Bool { state.withLock { $0.stalled } }
        var calls: Int { state.withLock { $0.calls } }
        var seen: [Int16] { state.withLock { $0.seen } }

        func wakeScore(_ frame: [Int16]) throws -> Float? {
            let block: Bool = state.withLock { s in
                s.calls += 1
                s.seen.append(frame.first ?? 0)
                guard s.armed else { return false }
                s.armed = false
                s.stalled = true
                return true
            }
            if block {
                _ = gate.wait(timeout: .now() + 60)
                state.withLock { $0.stalled = false }
            }
            return frame.first == FakeRoomEars.wakeMark ? 0.912 : 0.01
        }

        func resetWake() {}
        func isSpeech(_ frame: [Int16]) throws -> Bool { (frame.first ?? 0) > 500 }
        func resetVoice() {}
    }

    struct StallEarsLoader: RoomEarsLoading {
        let ears: StallEars
        func load(_ files: RoomModelFiles) throws -> any RoomEars { ears }
    }

    static let dropinStart = #"{"type":"dropin_start","peer_room":"den","peer_label":"Den","audio_sample_rate":16000,"full_duplex":true}"#
    static let dropinRefused = #"{"type":"dropin_start","peer_room":"den","peer_label":"Den","audio_sample_rate":16000,"full_duplex":false}"#

    // MARK: - L1: a Mute undone while the reader was stalled

    /// The mic is told how many Mutes there have been: the count moving since
    /// it opened gives a fresh source (nothing buffered before is read), and a
    /// fresh source that will not open is `mutedRead`, never "failed".
    func testTheMicOpensAFreshSourceWhenAMuteCountMovedSinceItOpened() throws {
        let source = FreshRingSource()
        let mutes = RoomLock(0)
        let mic = RoomMic(source: { source }, muted: { false }, mutes: { mutes.withLock { $0 } })
        try mic.open(call: false)
        XCTAssertEqual(1, source.starts)
        var buf = [Int16](repeating: 0, count: RoomAudioFrame.samples)
        source.queue(7, frames: 2)
        XCTAssertEqual(RoomAudioFrame.samples, mic.read(&buf))
        XCTAssertEqual(7, buf[0])
        XCTAssertEqual(1, source.starts, "no Mute: the same source")
        // A Mute and an unmute while nobody read: what was said meanwhile.
        mutes.withLock { $0 += 1 }
        XCTAssertEqual(RoomAudioFrame.samples, mic.read(&buf))
        XCTAssertEqual(2, source.starts, "a fresh source")
        XCTAssertNotEqual(7, buf[0], "the buffered frame is gone")
        source.queue(8, frames: 1)
        XCTAssertEqual(RoomAudioFrame.samples, mic.read(&buf))
        XCTAssertEqual(8, buf[0])
        XCTAssertEqual(2, source.starts, "once per Mute")
        // One that will not open is a mute, not a failure.
        mutes.withLock { $0 += 1 }
        source.refuseStarts()
        XCTAssertEqual(RoomMic.mutedRead, mic.read(&buf))
        XCTAssertFalse(mic.isOpen)
    }

    /// Mute and unmute both land while the listening thread is stalled in a
    /// wake-word step, and what was said in between is in the ring: none of
    /// it reaches the wake word.
    func testAMuteAndUnmuteWhileTheReaderIsStalledNeverFeedsTheMutedAudioToTheWakeWord() throws {
        let ears = StallEars()
        let source = FreshRingSource()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom), source: source, ears: StallEarsLoader(ears: ears))
        let socket = try up(r)
        waitFor("listening") { ears.calls > 5 }
        ears.arm()
        waitFor("the reader is stalled") { ears.stalled }
        let starts = source.starts
        r.engine.setMuted(true)
        // What the open recorder buffers while muted: a wake word and speech.
        source.queue(FakeRoomEars.wakeMark, frames: 3)
        source.queue(2_222, frames: 10)
        r.engine.setMuted(false)
        let calls = ears.calls
        ears.release()
        waitFor("it listens on", 10) { ears.calls > calls + 15 }
        XCTAssertFalse(ears.seen.contains(FakeRoomEars.wakeMark), "the muted wake word was heard")
        XCTAssertFalse(ears.seen.contains(2_222))
        XCTAssertNil(socket.first("utterance_start"))
        XCTAssertNil(socket.first("wake_claim"))
        XCTAssertGreaterThan(source.starts, starts, "a fresh recorder")
    }

    /// The same in a drop-in: the frames of the muted period are not relayed
    /// to the other room (the one in hand at the Mute was dropped already).
    func testAMuteAndUnmuteWhileTheReaderIsStalledNeverRelaysTheMutedAudioInADropIn() throws {
        let ears = StallEars()
        let source = FreshRingSource()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom), source: source, ears: StallEarsLoader(ears: ears))
        let socket = try up(r)
        socket.say(Self.dropinStart)
        waitFor("in the call") { r.engine.inCall }
        waitFor("relaying") { socket.binaries > 3 }
        ears.arm()
        waitFor("the reader is stalled") { ears.stalled }
        r.engine.setMuted(true)
        source.queue(7_777, frames: 8)
        r.engine.setMuted(false)
        let calls = ears.calls
        ears.release()
        waitFor("it relays on", 10) { ears.calls > calls + 15 }
        // Every frame that is relayed goes on to the wake word's ears.
        XCTAssertFalse(ears.seen.contains(7_777), "the muted period was relayed")
    }

    // MARK: - L2: a given-up reply does not reopen after a call

    private func giveUpAReply(_ r: Rig, _ socket: FakeRoomSocket, _ skew: RoomWakeClaimEngineTests.SkewClock) {
        socket.say(Self.responseStart)
        skew.advance(ms: 25_000)
        waitFor("the reply was given up") { !self.speaking(r) }
    }

    func testAStrayAudioFrameAfterACallEndsDoesNotReopenAGivenUpReply() throws {
        let skew = RoomWakeClaimEngineTests.SkewClock()
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom, beat: 8), source: source, clock: skew.clock)
        let socket = try up(r)
        giveUpAReply(r, socket, skew)
        socket.say(Self.dropinStart)
        waitFor("in the call") { r.engine.inCall }
        socket.say(#"{"type":"dropin_end"}"#)
        waitFor("the call is over") { !r.engine.inCall && !self.speaking(r) && r.engine.status.phase == .listening }
        socket.events.binary(Self.audio)
        XCTAssertFalse(speaking(r), "a stray frame is no reply")
        XCTAssertFalse(r.engine.shared.withLock { $0.acceptingAudio })
        wake(source)
        waitFor("a wake works") { socket.first("utterance_start") != nil }
    }

    func testAStrayAudioFrameAfterARefusedDropInDoesNotReopenAGivenUpReply() throws {
        let skew = RoomWakeClaimEngineTests.SkewClock()
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom, beat: 8), source: source, clock: skew.clock)
        let socket = try up(r)
        giveUpAReply(r, socket, skew)
        socket.say(Self.dropinRefused)
        waitFor("it was refused") { socket.first("dropin_end") != nil }
        XCTAssertFalse(r.engine.inCall)
        socket.events.binary(Self.audio)
        XCTAssertFalse(speaking(r))
        XCTAssertFalse(r.engine.shared.withLock { $0.acceptingAudio })
        wake(source)
        waitFor("a wake works") { socket.first("utterance_start") != nil }
    }

    /// Once in a call, late audio of a reply the deadline closed there is not
    /// a reply again (the other room's voice is not a reply's to reopen).
    func testNoReopenOnceInACall() throws {
        let skew = RoomWakeClaimEngineTests.SkewClock()
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom, beat: 8), source: source, clock: skew.clock)
        let socket = try up(r)
        socket.say(Self.dropinStart)
        waitFor("in the call") { r.engine.inCall }
        // The house answers a command in the call: a reply, open.
        socket.say(Self.responseStart)
        XCTAssertTrue(r.engine.shared.withLock { $0.acceptingAudio })
        skew.advance(ms: 25_000)
        waitFor("the reply was given up") { !r.engine.shared.withLock { $0.acceptingAudio } }
        socket.events.binary(Self.audio)
        XCTAssertFalse(r.engine.shared.withLock { $0.acceptingAudio }, "no reopen in a call")
        XCTAssertTrue(r.engine.inCall)
    }

    /// The deadline never touches a call's own track, however long it runs.
    func testTheDeadlineNeverTouchesACallsSpeaker() throws {
        let skew = RoomWakeClaimEngineTests.SkewClock()
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom, beat: 8), source: source, clock: skew.clock)
        let socket = try up(r)
        socket.say(Self.dropinStart)
        waitFor("on the call's track") { r.engine.inCall && r.engine.shared.withLock { $0.callTrack } }
        XCTAssertTrue(speaking(r))
        skew.advance(ms: 200_000)
        drain(source)
        drain(source)
        XCTAssertTrue(speaking(r), "the call's speaker is on")
        XCTAssertTrue(r.engine.inCall)
        XCTAssertTrue(r.engine.shared.withLock { $0.callTrack })
        socket.events.binary(Self.audio)
        XCTAssertTrue(speaking(r))
    }

    // MARK: - L3: "the call is still connecting"

    func testAWakeWhileACallOpensOnAHouseWithoutHangUpShowsALineWithNoSound() throws {
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom), source: source)
        let socket = try up(r)
        Self.openingCall(socket, r.engine)
        XCTAssertTrue(r.engine.callOpening)
        XCTAssertFalse(r.engine.status.callStillConnecting, "nothing before a wake")
        wake(source)
        waitFor("the line") { r.engine.status.callStillConnecting }
        let line = RoomModeStrings.callStillConnecting(wakeWord: "hey_jarvis")
        XCTAssertEqual(line, RoomStatusText.detail(r.engine.status, running: true, wakeWord: "hey_jarvis"))
        XCTAssertEqual("The call is still connecting. Once it's through, say “Hey Jarvis, hang up”.", line)
        XCTAssertEqual(0, r.clips.chimes, "no sound over the opening call")
        XCTAssertEqual(0, socket.binaries)
        XCTAssertNil(socket.first("utterance_start"))
        // The call connects (its announcement has played out): the line goes.
        r.engine.shared.withLock { $0.acceptingAudio = false }
        waitFor("in the call") { r.engine.inCall }
        waitFor("the line is gone") { !r.engine.status.callStillConnecting }
        XCTAssertNotEqual(line, RoomStatusText.detail(r.engine.status, running: true, wakeWord: "hey_jarvis"))
    }

    func testTheCallStillConnectingLineGoesWhenTheCallEndsWhileOpening() throws {
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom), source: source)
        let socket = try up(r)
        Self.openingCall(socket, r.engine)
        wake(source)
        waitFor("the line") { r.engine.status.callStillConnecting }
        socket.say(#"{"type":"dropin_end"}"#)
        waitFor("the line is gone") { !r.engine.status.callStillConnecting }
        XCTAssertFalse(r.engine.callOpening)
        XCTAssertFalse(r.engine.inCall)
    }

    func testNoCallStillConnectingLineOnAHouseThatHangsUp() throws {
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel + [Self.hangUp], room: Self.soloRoom), source: source)
        let socket = try up(r)
        Self.openingCall(socket, r.engine)
        wake(source)
        waitFor("the in-call command") { socket.first("utterance_start") != nil }
        XCTAssertFalse(r.engine.status.callStillConnecting)
        XCTAssertNotEqual(RoomModeStrings.callStillConnecting(wakeWord: "hey_jarvis"),
                          RoomStatusText.detail(r.engine.status, running: true, wakeWord: "hey_jarvis"))
    }

    func testNoCallStillConnectingLineWhenMutedOrNoCallIsOpening() throws {
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom), source: source)
        let socket = try up(r)
        // An ordinary wake with no call: no line.
        wake(source, speech: 3)
        waitFor("a turn") { socket.first("utterance_start") != nil }
        XCTAssertFalse(r.engine.status.callStillConnecting)
        // A muted room says it is muted, call or not.
        Self.openingCall(socket, r.engine)
        r.engine.setMuted(true)
        XCTAssertFalse(r.engine.status.callStillConnecting)
        XCTAssertEqual(RoomStatusText.mutedLine, RoomStatusText.detail(r.engine.status, running: true, wakeWord: "hey_jarvis"))
    }

    // MARK: - reply_beat_sec, as Android reads it

    func testOnlyAPositiveNumberIsAReplyBeat() {
        let cases: [(String, Bool)] = [
            ("8", true), ("1", true), ("0.9", false), ("1.5", true), ("8.7", true), ("0", false), ("-3", false), ("-0.5", false),
            ("99999999999999", true), ("1e20", true), ("-1e20", false), ("9223372036854775807", true),
            ("\"8\"", true), ("\"abc\"", false), ("\"0\"", false), ("\"-8\"", false), ("\"\"", false),
            ("true", false), ("false", false), ("null", false), ("[8]", false), ("{\"a\":8}", false),
        ]
        for (value, expect) in cases {
            let frame = RoomProtocol.parse(#"{"type":"ready","reply_beat_sec":\#(value)}"#)
            guard case let .ready(_, _, _, _, _, _, beats) = frame else { return XCTFail("\(value): not a ready frame") }
            XCTAssertEqual(expect, beats, "reply_beat_sec: \(value)")
        }
    }

    // MARK: - the speaker's backlog across a gap

    /// A reply streamed with a 5 s gap (an underrun): the backlog is bounded by
    /// the play-out of what arrived after the gap, not by the first chunk's
    /// start plus the total length.
    func testABacklogAfterAGapInTheAudioLastsUntilItsRealEnd() throws {
        let clock = RoomLock<Int64>(1_000)
        let speaker = RoomSpeaker(output: RoomReplyDeadlineTests.NeverPlayedOutput(), now: { clock.withLock { $0 } })
        speaker.begin(sampleRate: 22_050, call: false)
        speaker.write(Data(repeating: 1, count: 44_100))  // one second, at 1.0 s
        XCTAssertTrue(RoomTestKit.wait(5) { speaker.expectedPlayoutEndMS == 2_000 })
        // Five seconds of nothing, then another second.
        clock.withLock { $0 = 6_000 }
        speaker.write(Data(repeating: 1, count: 44_100))
        XCTAssertTrue(RoomTestKit.wait(5) { speaker.expectedPlayoutEndMS == 7_000 }, "the gap is not play-out time")
        clock.withLock { $0 = 8_999 }
        XCTAssertTrue(speaker.backlog, "its real end is 7.0 s, and the slack is 2 s")
        clock.withLock { $0 = 9_000 }
        XCTAssertFalse(speaker.backlog)
        // `end()`'s backstop is what is left of the play-out and the slack.
        XCTAssertEqual(3_000, RoomSpeaker.backstopDelayMS(playoutEndMS: speaker.expectedPlayoutEndMS, now: 6_000))
        XCTAssertEqual(2_000, RoomSpeaker.backstopDelayMS(playoutEndMS: 7_000, now: 8_000), "never negative")
    }

    /// Back-to-back buffers still add up: no gap, no change from before.
    func testBackToBackBuffersAddUp() throws {
        let clock = RoomLock<Int64>(1_000)
        let speaker = RoomSpeaker(output: RoomReplyDeadlineTests.NeverPlayedOutput(), now: { clock.withLock { $0 } })
        speaker.begin(sampleRate: 22_050, call: false)
        for _ in 0..<4 { speaker.write(Data(repeating: 1, count: 22_050)) }  // 4 x 0.5 s
        XCTAssertTrue(RoomTestKit.wait(5) { speaker.expectedPlayoutEndMS == 3_000 })
    }

    // MARK: - the abandon of a reopened reply

    /// What `capture()` does when it lets go of a reopened reply (clear the
    /// audio flag, stop the speaker) runs inside the watch's lock, as a
    /// `response_start`'s own opening does: one landing now waits, so the
    /// release never cuts the reply it opens.
    func testTheAbandonOfAReopenedReplyIsOneStepWithAResponseStart() {
        let t = RoomLock<Int64>(0)
        let watch = ReplyWatch(now: { t.withLock { $0 } })
        watch.beats = true
        watch.begin(sampleRate: 22_050) {}
        t.withLock { $0 = 30_000 }
        XCTAssertTrue(watch.expire(backlog: false) {})
        var reopened = false
        watch.reopen { _ in reopened = true }
        XCTAssertTrue(reopened)
        let order = RoomLock<[String]>([])
        let entered = DispatchSemaphore(value: 0)
        let done = DispatchSemaphore(value: 0)
        let abandoned = watch.abandonReopened {
            Thread.detachNewThread {
                entered.signal()
                watch.begin(sampleRate: 16_000) { order.withLock { $0.append("begin") } }
                done.signal()
            }
            // The response_start is on its way; it cannot open before this
            // release is over.
            entered.wait()
            order.withLock { $0.append("release") }
        }
        XCTAssertTrue(abandoned)
        XCTAssertEqual(.success, done.wait(timeout: .now() + 10))
        XCTAssertEqual(["release", "begin"], order.withLock { $0 })
        XCTAssertFalse(watch.abandonReopened(), "the new reply is the house's own")
    }

    // MARK: - the send lock's order

    /// The reader is held inside the mic's read; Mute is tapped; the read is
    /// released. The cancel is the LAST thing sent, after exactly the frames
    /// that had gone, and the frame in hand is not sent.
    func testTheCancelOfAMuteIsTheLastThingSentAfterExactlyTheFramesThatWent() throws {
        let source = HookedPCMSource()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom), source: source)
        let socket = try up(r)
        source.queue(FakeRoomEars.wakeMark, frames: 1)
        source.queue(1_000, frames: 3_000)
        waitFor("audio on its way") { socket.binaries >= 3 }
        let reached = DispatchSemaphore(value: 0)
        let gate = DispatchSemaphore(value: 0)
        addTeardownBlock { gate.signal() }
        source.arm { n in
            guard n == 4 else { return }
            reached.signal()
            _ = gate.wait(timeout: .now() + 60)
        }
        XCTAssertEqual(.success, reached.wait(timeout: .now() + 30), "the reader is held in its read")
        let went = socket.binaries
        XCTAssertGreaterThanOrEqual(went, 3)
        r.engine.setMuted(true)
        gate.signal()
        waitFor("capture_cancel") { socket.first("capture_cancel") != nil }
        waitFor("idle") { r.engine.status.phase == .listening && !r.engine.status.micLive }
        XCTAssertEqual(went, socket.binaries, "exactly the frames that had gone; the one in hand is not sent")
        XCTAssertEqual("capture_cancel", socket.wire.last, "the cancel is the last thing sent")
        XCTAssertEqual(went, socket.wire.filter { $0 == FakeRoomSocket.binaryMark }.count)
        XCTAssertEqual(1, socket.wire.filter { $0 == "capture_cancel" }.count)
        XCTAssertNil(socket.first("utterance_end"))
    }

    /// The same in a quiet stream: five frames, then the cancel, then
    /// `quiet_end`, and not a frame between or after.
    func testTheCancelOfAMuteComesAfterTheFramesOfAQuietStreamAndBeforeItsEnd() throws {
        let source = HookedPCMSource()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom), source: source)
        let socket = try up(r)
        source.queue(FakeRoomEars.wakeMark, frames: 1)
        waitFor("wake_claim") { !socket.all("wake_claim").isEmpty }
        let reached = DispatchSemaphore(value: 0)
        let gate = DispatchSemaphore(value: 0)
        addTeardownBlock { gate.signal() }
        source.arm { n in
            guard n == 6 else { return }
            reached.signal()
            _ = gate.wait(timeout: .now() + 60)
        }
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"quiet","stream_ms":5000}"#)
        XCTAssertEqual(.success, reached.wait(timeout: .now() + 30), "the reader is held in its read")
        XCTAssertEqual(5, socket.binaries)
        r.engine.setMuted(true)
        gate.signal()
        waitFor("quiet_end") { socket.first("quiet_end") != nil }
        let mark = FakeRoomSocket.binaryMark
        XCTAssertEqual(Array(repeating: mark, count: 5) + ["capture_cancel", "quiet_end"], Array(socket.wire.suffix(7)))
        XCTAssertEqual(5, socket.binaries)
    }
}

extension RoomReplyDeadlineTests {
    /// A link that delivers `ready` before `open` has returned (the engine
    /// stores the socket only after it): what the engine answers `ready`
    /// with, and a wake's claim, still go out.
    func testAReadyTakenBeforeOpenReturnsIsStillAnsweredAndAWakeStillClaims() throws {
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom), source: source)
        r.transport.inline.withLock { $0 = true }
        let socket = try up(r)
        waitFor("volume_status") { socket.first("volume_status") != nil }
        waitFor("config_status") { socket.first("config_status") != nil }
        source.queue(FakeRoomEars.wakeMark, frames: 1)
        waitFor("wake_claim") { !socket.all("wake_claim").isEmpty }
    }
}
