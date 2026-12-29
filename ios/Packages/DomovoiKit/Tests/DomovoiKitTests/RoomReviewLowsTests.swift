import Foundation
import XCTest
@testable import DomovoiKit

/// What the review of #300 found missing, the Mute-ends-the-turn rule, and the
/// `hang_up_while_opening` gate, on the same rig as ``RoomReplyDeadlineTests``.
extension RoomReplyDeadlineTests {

    /// A call that starts opening under a live quiet stream: the stream says
    /// `call` (a new house) or `stopped` (an old one).
    func testAQuietStreamEndedByACallOpeningSaysCallOnANewHouseAndStoppedOnAnOldOne() throws {
        for (features, reason) in [(Self.withCancel, "call"), (["speech_pause", "end_capture", "wake_claim"], "stopped")] {
            let source = Paced()
            let r = rig(ready: Self.ready(features: features, room: Self.claimRoom), source: source)
            let socket = try up(r)
            source.queue(FakeRoomEars.wakeMark, frames: 1)
            waitFor("wake_claim") { !socket.all("wake_claim").isEmpty }
            socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"quiet","stream_ms":5000}"#)
            waitFor("streaming") { socket.binaries >= 3 }
            r.engine.shared.withLock { $0.acceptingAudio = true }
            socket.say(#"{"type":"dropin_start","peer_room":"den","peer_label":"Den","audio_sample_rate":16000,"full_duplex":true,"await_ready":true}"#)
            waitFor("quiet_end") { socket.first("quiet_end") != nil }
            XCTAssertEqual(.string(reason), socket.first("quiet_end")?["reason"], "\(features)")
            XCTAssertEqual(1, socket.all("quiet_end").count)
        }
    }

    /// Mute landing after the greeting's check and before the capture loop
    /// (the seam runs there): the wake is given up with its reason only.
    func testAMuteBetweenTheGreetingAndTheCaptureLoopCancelsTheWakeWithItsReasonOnly() throws {
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom), source: source)
        let socket = try up(r)
        let engine = r.engine
        r.engine.seams.withLock { $0.afterGreeting = { [weak engine] in engine?.setMuted(true) } }
        wake(source)
        waitFor("capture_cancel") { socket.first("capture_cancel") != nil }
        waitFor("listening") { r.engine.status.phase == .listening }
        XCTAssertEqual(.object(RoomProtocol.captureCancel(claim: nil, utt: nil, reason: "muted")), socket.first("capture_cancel"))
        XCTAssertEqual(1, socket.all("capture_cancel").count)
        XCTAssertNil(socket.first("utterance_start"))
        XCTAssertNil(socket.first("utterance_end"))
        XCTAssertEqual(0, socket.binaries)
    }

    /// The same for an owner of a claim: the cancel names the claim.
    func testAMuteBetweenTheGreetingAndTheCaptureLoopNamesTheClaim() throws {
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom), source: source)
        let socket = try up(r)
        let engine = r.engine
        r.engine.seams.withLock { $0.afterGreeting = { [weak engine] in engine?.setMuted(true) } }
        wake(source)
        waitFor("wake_claim") { !socket.all("wake_claim").isEmpty }
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"owner"}"#)
        waitFor("capture_cancel") { socket.first("capture_cancel") != nil }
        XCTAssertEqual(.object(RoomProtocol.captureCancel(claim: 1, utt: nil, reason: "muted")), socket.first("capture_cancel"))
        XCTAssertNil(socket.first("utterance_start"))
    }

    /// Mute then unmute during the greeting: the turn is over (as on
    /// Android), not an empty utterance.
    func testAMuteThenUnmuteDuringTheGreetingCancelsTheTurnInsteadOfSendingAnEmptyUtterance() throws {
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom), source: source)
        let socket = try up(r)
        let engine = r.engine
        r.engine.seams.withLock { $0.afterGreeting = { [weak engine] in
            engine?.setMuted(true)
            engine?.setMuted(false)
        } }
        wake(source)
        waitFor("capture_cancel") { socket.first("capture_cancel") != nil }
        waitFor("listening") { r.engine.status.phase == .listening }
        XCTAssertEqual(.object(RoomProtocol.captureCancel(claim: nil, utt: nil, reason: "muted")), socket.first("capture_cancel"))
        XCTAssertNil(socket.first("utterance_start"), "unmuting does not resume it")
        XCTAssertNil(socket.first("utterance_end"))
    }

    /// Mute then unmute inside a capture: the capture is cancelled at its
    /// next frame, with the cancel frame, and is not resumed.
    func testAMuteThenUnmuteDuringACaptureCancelsItAndDoesNotResumeIt() throws {
        let source = HookedPCMSource()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.soloRoom), source: source)
        let socket = try up(r)
        source.queue(FakeRoomEars.wakeMark, frames: 1)
        source.queue(1_000, frames: 3_000)
        waitFor("audio on its way") { socket.binaries >= 3 }
        let engine = r.engine
        source.arm { [weak engine] n in
            guard n == 2, let engine else { return }
            engine.setMuted(true)
            engine.setMuted(false)
        }
        waitFor("capture_cancel") { socket.first("capture_cancel") != nil }
        waitFor("idle") { r.engine.status.phase == .listening && !r.engine.status.micLive }
        XCTAssertEqual(.object(RoomProtocol.captureCancel(claim: nil, utt: 1, reason: "muted")), socket.first("capture_cancel"))
        XCTAssertNil(socket.first("utterance_end"))
        XCTAssertEqual(1, socket.all("utterance_start").count, "the turn was not resumed")
    }

    // MARK: - a call opening between the wake and the turn

    static func openingCall(_ socket: FakeRoomSocket, _ engine: RoomEngine) {
        engine.shared.withLock { $0.acceptingAudio = true }
        socket.say(#"{"type":"dropin_start","peer_room":"den","peer_label":"Den","audio_sample_rate":16000,"full_duplex":true,"await_ready":true}"#)
    }

    /// The call begins opening after the wake, before the turn goes on (the
    /// seam): a house that lists `hang_up_while_opening` takes the in-call
    /// wake path (`utterance_start`, no claim, no chime).
    func testACallOpeningBetweenTheWakeAndTheTurnTakesTheInCallPathOnAHouseThatHangsUp() throws {
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel + [Self.hangUp], room: Self.soloRoom), source: source)
        let socket = try up(r)
        let opened = RoomLock(false)
        let engine = r.engine
        r.engine.seams.withLock { $0.afterWake = { [weak engine, weak socket] in
            guard let engine, let socket else { return }
            Self.openingCall(socket, engine)
            opened.withLock { $0 = true }
        } }
        wake(source)
        waitFor("the call began opening") { opened.withLock { $0 } }
        waitFor("the in-call command") { socket.first("utterance_start") != nil }
        let start = socket.first("utterance_start")
        XCTAssertEqual(.string("wake_word"), start?["trigger"])
        XCTAssertNil(start?["claim"])
        XCTAssertNil(socket.first("wake_claim"))
        XCTAssertEqual(0, r.clips.chimes, "no chime or greeting")
    }

    /// ... and a house that does not list it hears nothing: no turn, no
    /// command, no cancel; the wake is simply ignored.
    func testACallOpeningBetweenTheWakeAndTheTurnSendsNothingToAHouseThatDoesNotHangUp() throws {
        for features in [Self.withCancel, ["speech_pause", "end_capture"]] {
            let source = Paced()
            let r = rig(ready: Self.ready(features: features, room: Self.soloRoom), source: source)
            let socket = try up(r)
            let opened = RoomLock(false)
            let engine = r.engine
            r.engine.seams.withLock { $0.afterWake = { [weak engine, weak socket] in
                guard let engine, let socket else { return }
                Self.openingCall(socket, engine)
                opened.withLock { $0 = true }
            } }
            wake(source)
            waitFor("the call began opening") { opened.withLock { $0 } }
            waitFor("the turn was dropped") { r.engine.status.phase == .listening }
            drain(source)
            for type in ["utterance_start", "utterance_end", "capture_cancel", "wake_claim", "quiet_end"] {
                XCTAssertNil(socket.first(type), "\(features): \(type)")
            }
            XCTAssertEqual(0, socket.binaries)
            XCTAssertEqual(0, r.clips.chimes)
        }
    }

    /// A wake heard while a call is opening (the first thing the room sees
    /// of it, `turn`): the in-call path with the flag, nothing without it.
    func testAWakeWhileACallOpensIsActedOnOnlyForAHouseThatHangsUp() throws {
        for (flag, expect) in [(true, true), (false, false)] {
            let source = Paced()
            let features = Self.withCancel + (flag ? [Self.hangUp] : [])
            let r = rig(ready: Self.ready(features: features, room: Self.soloRoom), source: source)
            let socket = try up(r)
            Self.openingCall(socket, r.engine)
            XCTAssertTrue(r.engine.callOpening)
            wake(source)
            if expect {
                waitFor("the in-call command") { socket.first("utterance_start") != nil }
                XCTAssertEqual(.string("wake_word"), socket.first("utterance_start")?["trigger"])
            } else {
                waitFor("the wake was read") { source.queued == 0 }
                drain(source)
                waitFor("listening") { r.engine.status.phase == .listening }
                for type in ["utterance_start", "capture_cancel", "wake_claim", "quiet_end"] {
                    XCTAssertNil(socket.first(type), type)
                }
                XCTAssertEqual(0, socket.binaries)
            }
            XCTAssertEqual(0, r.clips.chimes)
        }
    }

    // MARK: - a late mute is keyed to its stream's house

    /// `LateMute` itself: said only to the house it was made under.
    func testALateMuteIsOnlySaidToTheHouseItWasMadeUnder() {
        var m = WakeClaim.LateMute()
        XCTAssertNotNil(m.mute(claim: 1, sinceMS: 100, now: 1_000, house: "A"))
        XCTAssertNil(m.onReady(now: 2_000, house: "B"))
        XCTAssertFalse(m.isPending, "forgotten for good once another house said ready")
        XCTAssertNotNil(m.mute(claim: 1, sinceMS: 100, now: 1_000, house: "A"))
        XCTAssertNotNil(m.onReady(now: 2_000, house: "A"))
    }

    /// The engine, with no `stop()` to clear anything: the stream was on
    /// house A, the state now names house B (as a redial to another house
    /// would), and the mute is made offline. The next `ready` (B) is sent
    /// nothing: the mute was keyed to the stream's house, A. Fails if the
    /// mute is keyed to the house current at the time of the mute.
    func testAMuteMadeAfterAHouseChangeIsNeverSaidToTheNewHouseAndStopIsNotWhatSavesIt() throws {
        let source = Paced()
        let r = rig(ready: Self.ready(features: Self.withCancel, room: Self.claimRoom), source: source)
        let socket = try up(r)
        source.queue(FakeRoomEars.wakeMark, frames: 1)
        waitFor("wake_claim") { !socket.all("wake_claim").isEmpty }
        socket.say(#"{"type":"wake_grant","claim":1,"turn":"t1","role":"quiet","stream_ms":90}"#)
        waitFor("quiet_end") { socket.first("quiet_end") != nil }
        waitFor("listening again") { r.engine.status.phase == .listening && !r.engine.status.micLive }
        XCTAssertNotNil(r.engine.shared.withLock { $0.lastQuiet })
        r.transport.onOpen.withLock { $0 = nil }
        socket.serverClose()
        waitFor("offline") { r.engine.status.link != .ready }
        // The state now names another house (no stop(), no start()).
        r.engine.shared.withLock { $0.house = "http://192.168.1.31:6370|kitchen|other" }
        r.engine.setMuted(true)
        XCTAssertTrue(r.engine.shared.withLock { $0.lateMute.isPending }, "kept: a mute the house may not have heard")
        waitFor("the next socket") { r.transport.sockets.count == 2 }
        let next = try XCTUnwrap(r.transport.last)
        // The engine takes the socket a moment after it exists: a `ready`
        // said before that has nowhere to send what it answers with.
        waitFor("the engine holds the socket") { r.engine.holds(next) }
        next.say(Self.ready(features: Self.withCancel, room: Self.claimRoom))
        waitFor("ready again") { next.first("volume_status") != nil }
        XCTAssertNil(next.first("capture_cancel"), "a mute is never said to a house it was not made under")
        XCTAssertFalse(r.engine.shared.withLock { $0.lateMute.isPending })
    }
}
