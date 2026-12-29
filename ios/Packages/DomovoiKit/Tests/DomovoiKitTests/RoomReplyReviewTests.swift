import Foundation
import XCTest
@testable import DomovoiKit

/// The security review of the reply deadline: a speaker whose callbacks never
/// run, a Mute from another thread, Mute then unmute under a stream and a
/// relay, and late audio during a turn.
extension RoomReplyDeadlineTests {

    /// An output whose `played` never runs (an interruption, a media-services
    /// reset).
    final class NeverPlayedOutput: RoomSpeakerOutput, @unchecked Sendable {
        func open(sampleRate: Int, call: Bool) throws {}
        func schedule(_ pcm: Data, played: @escaping @Sendable () -> Void) {}
        func close() {}
    }

    private func giveUp(_ r: Rig, _ socket: FakeRoomSocket, _ skew: RoomWakeClaimEngineTests.SkewClock) {
        socket.say(Self.responseStart)
        skew.advance(ms: 25_000)
        waitFor("the reply was given up") { !self.speaking(r) }
    }

    // MARK: - a backlog that never drains

    func testABacklogThatNeverDrainsDoesNotHoldTheDeadlineOff() throws {
        let skew = RoomWakeClaimEngineTests.SkewClock()
        let source = RoomWakeClaimEngineTests.PacedPCMSource()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom, beat: 8), source: source,
                    clock: skew.clock, output: NeverPlayedOutput())
        let socket = try up(r)
        socket.say(Self.responseStart)
        // Over the 150 ms prebuffer: scheduled, and never reported played.
        socket.events.binary(Data(repeating: 1, count: 8_000))
        XCTAssertTrue(speaking(r))
        // (The speaker schedules on its own queue.)
        waitFor("scheduled and not yet played") { r.engine.parts.speaker.backlog }
        skew.advance(ms: 30_000)
        XCTAssertFalse(r.engine.parts.speaker.backlog, "past its play-out and the slack: not a backlog")
        waitFor("the deadline fired") { !self.speaking(r) }
        wake(source)
        waitFor("a wake works") { socket.first("utterance_start") != nil }
    }

    func testTheBacklogIsBoundedByTheExpectedPlayOut() {
        let clock = RoomLock<Int64>(1_000)
        let speaker = RoomSpeaker(output: NeverPlayedOutput(), now: { clock.withLock { $0 } })
        speaker.begin(sampleRate: 22_050, call: false)
        speaker.write(Data(repeating: 1, count: 44_100))  // one second
        XCTAssertTrue(RoomTestKit.wait(5) { speaker.backlog })
        clock.withLock { $0 = 1_000 + 1_000 + 1_999 }
        XCTAssertTrue(speaker.backlog)
        clock.withLock { $0 = 1_000 + 1_000 + 2_000 }
        XCTAssertFalse(speaker.backlog)
    }

    // MARK: - a Mute from another thread

    func testNoAudioFrameIsSentAfterSetMutedReturnsWhateverThreadSends() throws {
        let source = RoomWakeClaimEngineTests.PacedPCMSource()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom), source: source)
        let socket = try up(r)
        let engine = r.engine
        let frame = [Int16](repeating: 7, count: RoomAudioFrame.samples)
        let stop = RoomLock(false)
        let sawMuted = RoomLock(false)
        let done = DispatchSemaphore(value: 0)
        Thread.detachNewThread {
            while !stop.withLock({ $0 }) {
                if engine.sendAudio(frame, frame.count) == .muted { sawMuted.withLock { $0 = true } }
            }
            done.signal()
        }
        waitFor("frames are going") { socket.binaries > 50 }
        engine.setMuted(true)
        let atMute = socket.binaries
        waitFor("the sender was told") { sawMuted.withLock { $0 } }
        stop.withLock { $0 = true }
        XCTAssertEqual(.success, done.wait(timeout: .now() + 10))
        XCTAssertEqual(atMute, socket.binaries, "no frame reached the socket after setMuted returned")
        XCTAssertEqual(RoomEngine.AudioSend.muted, engine.sendAudio(frame, frame.count))
        engine.setMuted(false)
        XCTAssertEqual(RoomEngine.AudioSend.sent, engine.sendAudio(frame, frame.count))
    }

    // MARK: - Mute then unmute under a stream and a relay

    func testAMuteThenUnmuteUnderAQuietStreamStopsItWithoutTheFrameInHand() throws {
        let source = HookedPCMSource()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom), source: source)
        let socket = try up(r)
        source.queue(FakeRoomEars.wakeMark, frames: 1)
        waitFor("wake_claim") { !socket.all("wake_claim").isEmpty }
        let engine = r.engine
        source.arm { [weak engine] n in
            guard n == 6, let engine else { return }
            engine.setMuted(true)
            engine.setMuted(false)
        }
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"quiet","stream_ms":5000}"#)
        waitFor("quiet_end") { socket.first("quiet_end") != nil }
        XCTAssertEqual(.string("muted"), socket.first("quiet_end")?["reason"])
        XCTAssertEqual(.int(5), socket.first("quiet_end")?["frames"])
        XCTAssertEqual(5, socket.binaries)
    }

    func testAMuteThenUnmuteInADropInDropsOneFrameAndRelaysOn() throws {
        let source = HookedPCMSource()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom), source: source)
        let socket = try up(r)
        socket.say(#"{"type":"dropin_start","peer_room":"den","peer_label":"Den","audio_sample_rate":16000,"full_duplex":true}"#)
        waitFor("in the call") { r.engine.inCall }
        waitFor("relaying") { socket.binaries > 3 }
        let at6 = RoomLock(-1)
        let at16 = RoomLock(-1)
        let engine = r.engine
        source.arm { [weak socket, weak engine] n in
            guard let socket, let engine else { return }
            if n == 6 {
                at6.withLock { $0 = socket.binaries }
                engine.setMuted(true)
                engine.setMuted(false)
            }
            if n == 16 { at16.withLock { $0 = socket.binaries } }
        }
        waitFor("ten more reads") { at16.withLock { $0 } >= 0 }
        // Reads 6...15 are ten frames; the one in hand at the mute is not sent.
        XCTAssertEqual(9, at16.withLock { $0 } - at6.withLock { $0 })
    }

    // MARK: - late audio during a turn

    func testLateAudioDuringTheGreetingDoesNotReopenTheSpeaker() throws {
        let skew = RoomWakeClaimEngineTests.SkewClock()
        let source = RoomWakeClaimEngineTests.PacedPCMSource()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom, beat: 8), source: source, clock: skew.clock)
        r.clips.holdFirstChime()
        addTeardownBlock { r.clips.gate.signal() }
        let socket = try up(r)
        giveUp(r, socket, skew)
        wake(source)
        waitFor("the greeting") { r.clips.chimes == 1 }
        socket.events.binary(Self.audio)
        XCTAssertFalse(speaking(r), "no reply over the acknowledgement")
        XCTAssertFalse(r.engine.shared.withLock { $0.acceptingAudio })
        r.clips.gate.signal()
    }

    func testLateAudioDuringTheClaimWaitDoesNotReopenTheSpeaker() throws {
        let skew = RoomWakeClaimEngineTests.SkewClock()
        let source = RoomWakeClaimEngineTests.PacedPCMSource()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom, beat: 8), source: source, clock: skew.clock)
        let socket = try up(r)
        giveUp(r, socket, skew)
        wake(source)
        waitFor("wake_claim") { !socket.all("wake_claim").isEmpty }
        socket.events.binary(Self.audio)
        XCTAssertFalse(speaking(r))
        XCTAssertFalse(r.engine.shared.withLock { $0.acceptingAudio })
    }

    func testLateAudioWhileACallOpensDoesNotReopenTheSpeaker() throws {
        let skew = RoomWakeClaimEngineTests.SkewClock()
        let source = RoomWakeClaimEngineTests.PacedPCMSource()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom, beat: 8), source: source, clock: skew.clock)
        let socket = try up(r)
        giveUp(r, socket, skew)
        Self.openingCall(socket, r.engine)
        XCTAssertTrue(r.engine.callOpening)
        XCTAssertFalse(r.engine.inCall, "only opening")
        socket.events.binary(Self.audio)
        XCTAssertFalse(speaking(r))
    }

    /// A reply late audio reopened (no `response_start`) is let go when a
    /// capture starts, so it does not play over it.
    func testACaptureLetsGoAReplyThatLateAudioReopened() throws {
        let skew = RoomWakeClaimEngineTests.SkewClock()
        let source = RoomWakeClaimEngineTests.PacedPCMSource()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom, beat: 8), source: source, clock: skew.clock)
        let socket = try up(r)
        r.engine.replyWatch.begin(sampleRate: 22_050) {}
        skew.advance(ms: 25_000)
        waitFor("closed by its deadline") {
            var hit = false
            r.engine.replyWatch.reopen { _ in hit = true }
            return hit
        }
        r.engine.shared.withLock { $0.acceptingAudio = true }
        wake(source)
        waitFor("utterance_start") { socket.first("utterance_start") != nil }
        XCTAssertFalse(r.engine.shared.withLock { $0.acceptingAudio }, "late audio is not played over a capture")
    }
}
