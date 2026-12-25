import Foundation
import XCTest
@testable import DomovoiKit

/// No audio frame follows a Mute (the review of #300, LOW): the mute is asked
/// again right before a frame is sent, in a quiet stream, a drop-in relay and
/// a capture. The mute lands inside the microphone's read, as a tap while the
/// reader waits for its frame.
extension RoomReplyDeadlineTests {

    /// A microphone that runs a hook on its Nth read (from ``arm(_:)``), in
    /// the read itself: a Mute tapped while the reader waits for a frame.
    final class HookedPCMSource: RoomPCMSource, @unchecked Sendable {
        private let state = RoomLock<(open: Bool, queue: [[Int16]], reads: Int, hook: (@Sendable (Int) -> Void)?)>((false, [], 0, nil))

        func queue(_ sample: Int16, frames count: Int) {
            state.withLock { $0.queue += Array(repeating: [Int16](repeating: sample, count: RoomAudioFrame.samples), count: count) }
        }

        var queued: Int { state.withLock { $0.queue.count } }

        /// From the next read, `hook(n)` runs on the reading thread before
        /// the n-th frame is handed over.
        func arm(_ hook: @escaping @Sendable (Int) -> Void) {
            state.withLock {
                $0.reads = 0
                $0.hook = hook
            }
        }

        func start(call: Bool) throws { state.withLock { $0.open = true } }

        func read(into frame: inout [Int16]) -> Int {
            Thread.sleep(forTimeInterval: 0.001)
            let step: (Bool, [Int16]?, Int, (@Sendable (Int) -> Void)?) = state.withLock { s in
                guard s.open else { return (false, nil, 0, nil) }
                s.reads += 1
                let next = s.queue.isEmpty ? nil : s.queue.removeFirst()
                return (true, next, s.reads, s.hook)
            }
            guard step.0 else { return -1 }
            step.3?(step.2)
            for i in frame.indices { frame[i] = step.1?[i] ?? Int16((i % 5) - 2) | 1 }
            return frame.count
        }

        func stop() { state.withLock { $0.open = false } }
    }

    /// A quiet stream (claim 1, streaming) on the house with `features`:
    /// Mute is tapped while the reader waits for its next frame. Returns the
    /// socket, with the count of audio frames sent when the mute landed.
    private func muteInTheQuietStream(features: [String]) throws -> (FakeRoomSocket, Int, Int) {
        let source = HookedPCMSource()
        let r = rig(ready: Self.ready(features: features, room: Self.claimRoom), source: source)
        let socket = try up(r)
        source.queue(FakeRoomEars.wakeMark, frames: 1)
        waitFor("wake_claim") { !socket.all("wake_claim").isEmpty }
        let sentWhenMuted = RoomLock(-1)
        let engine = r.engine
        source.arm { [weak socket, weak engine] n in
            guard n == 6, let socket, let engine else { return }
            sentWhenMuted.withLock { $0 = socket.binaries }
            engine.setMuted(true)
        }
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"quiet","stream_ms":5000}"#)
        waitFor("quiet_end") { socket.first("quiet_end") != nil }
        waitFor("the mic is closed") { !r.engine.status.micOpen }
        let frames = socket.first("quiet_end")?["frames"].flatMap { v -> Int? in if case .int(let n) = v { return Int(n) } else { return nil } } ?? -1
        return (socket, sentWhenMuted.withLock { $0 }, frames)
    }

    func testNoAudioFrameFollowsAMuteInAQuietStream() throws {
        let (socket, before, frames) = try muteInTheQuietStream(features: Self.withCancel)
        XCTAssertEqual(5, before, "five frames went before the sixth read")
        XCTAssertEqual(5, socket.binaries, "the frame read as Mute landed is not sent")
        XCTAssertEqual(5, frames)
        XCTAssertEqual(.string("muted"), socket.first("quiet_end")?["reason"])
    }

    func testNoAudioFrameFollowsAMuteInAQuietStreamOnAnOldHouse() throws {
        let (socket, before, frames) = try muteInTheQuietStream(features: ["speech_pause", "end_capture", "wake_claim"])
        XCTAssertEqual(5, before)
        XCTAssertEqual(5, socket.binaries)
        XCTAssertEqual(5, frames)
        XCTAssertEqual(.string("stopped"), socket.first("quiet_end")?["reason"], "an older house is told `stopped`")
    }

    /// A drop-in relays the mic; Mute lands while the reader waits: that
    /// frame is not relayed.
    func testNoAudioFrameFollowsAMuteInADropInRelay() throws {
        let source = HookedPCMSource()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom), source: source)
        let socket = try up(r)
        socket.say(#"{"type":"dropin_start","peer_room":"den","peer_label":"Den","audio_sample_rate":16000,"full_duplex":true}"#)
        waitFor("in the call") { r.engine.inCall }
        waitFor("relaying") { socket.binaries > 3 }
        let sentWhenMuted = RoomLock(-1)
        let engine = r.engine
        source.arm { [weak socket, weak engine] n in
            guard n == 6, let socket, let engine else { return }
            sentWhenMuted.withLock { $0 = socket.binaries }
            engine.setMuted(true)
        }
        waitFor("the mute landed") { r.engine.status.muted }
        waitFor("the mic is closed") { !r.engine.status.micOpen }
        let before = sentWhenMuted.withLock { $0 }
        XCTAssertGreaterThan(before, 0)
        XCTAssertEqual(before, socket.binaries, "no call audio follows the mute")
    }

    /// The same for a capture's own frames: after the cancel, none.
    func testNoAudioFrameFollowsTheCaptureCancelOfAMute() throws {
        let source = HookedPCMSource()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom), source: source)
        let socket = try up(r)
        source.queue(FakeRoomEars.wakeMark, frames: 1)
        source.queue(1_000, frames: 3_000)
        waitFor("audio on its way") { socket.binaries >= 3 }
        let sentWhenMuted = RoomLock(-1)
        let engine = r.engine
        source.arm { [weak socket, weak engine] n in
            guard n == 4, let socket, let engine else { return }
            sentWhenMuted.withLock { $0 = socket.binaries }
            engine.setMuted(true)
        }
        waitFor("capture_cancel") { socket.first("capture_cancel") != nil }
        waitFor("idle") { r.engine.status.phase == .listening && !r.engine.status.micLive }
        XCTAssertEqual(sentWhenMuted.withLock { $0 }, socket.binaries, "no audio after the cancel")
        XCTAssertNil(socket.first("utterance_end"))
    }
}
