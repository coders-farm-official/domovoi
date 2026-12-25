import Foundation
import XCTest
@testable import DomovoiKit

/// One turn per wake word (1.5.0), the phone's pure side: the Pi's
/// `tests/test_wake_claim.py` and Android's `WakeClaimTest`, case for case.
final class WakeClaimTests: XCTestCase {

    // MARK: - decide

    func testNoAnswerInTimeIsOwningAndFailingOpen() {
        XCTAssertEqual(WakeClaim.Decision(.owner, failedOpen: true), WakeClaim.decide(nil))
    }

    func testAnOwnerGrantOwnsAndAnUnknownRoleIsAnOwnerToo() {
        XCTAssertEqual(WakeClaim.Decision(.owner), WakeClaim.decide(RoomWakeGrant(claim: 1, quiet: false)))
        // The parser says `quiet: false` for any role but "quiet".
        guard case let .wakeGrant(g) = RoomProtocol.parse(#"{"type":"wake_grant","claim":1,"role":"referee","stream_ms":2000}"#) else {
            return XCTFail("did not parse")
        }
        XCTAssertEqual(WakeClaim.Decision(.owner), WakeClaim.decide(g))
    }

    func testAQuietGrantStreamsItsFramesClampedToFiveSeconds() {
        XCTAssertEqual(WakeClaim.Decision(.quiet, streamFrames: 66), WakeClaim.decide(RoomWakeGrant(claim: 1, quiet: true, streamMS: 2_000)))
        XCTAssertEqual(WakeClaim.Decision(.quiet, streamFrames: 1), WakeClaim.decide(RoomWakeGrant(claim: 1, quiet: true, streamMS: 30)))
        XCTAssertEqual(WakeClaim.Decision(.quiet, streamFrames: 166), WakeClaim.decide(RoomWakeGrant(claim: 1, quiet: true, streamMS: 5_000)))
        XCTAssertEqual(WakeClaim.Decision(.quiet, streamFrames: 166), WakeClaim.decide(RoomWakeGrant(claim: 1, quiet: true, streamMS: 9_999_999)))
    }

    func testAQuietGrantWithNothingToStreamStandsDown() {
        for ms in [0, 29, -5] {
            XCTAssertEqual(WakeClaim.Decision(.standDown), WakeClaim.decide(RoomWakeGrant(claim: 1, quiet: true, streamMS: ms)), "\(ms)")
        }
    }

    func testTheContractsNumbers() {
        XCTAssertEqual(150, WakeClaim.failOpenMS)
        XCTAssertEqual(1_000, WakeClaim.cooldownMS)
        XCTAssertEqual(5_000, WakeClaim.maxStreamMS)
        XCTAssertEqual(96, WakeClaim.preWakeFrames)
    }

    // MARK: - floorDbfs

    /// Levels: `n` frames of one level.
    private func flat(_ n: Int, _ db: Double) -> [Double] { Array(repeating: db, count: n) }

    func testTheFloorIsTheMedianOfTheTwoSecondsBeforeThePhrase() {
        // 66 floor frames at -50, then the phrase (30 frames) at -20.
        let levels = flat(66, -50) + flat(30, -20)
        XCTAssertEqual(-50, WakeClaim.floorDbfs(levels))
        // The phrase never counts, however loud.
        XCTAssertEqual(-50, WakeClaim.floorDbfs(flat(66, -50) + flat(30, 0)))
    }

    func testTheFloorIsTheMedianNotTheMean() {
        var window = flat(30, -60) + flat(10, -30)
        window += flat(26, -55)
        let floor = WakeClaim.floorDbfs(window + flat(30, -10))
        XCTAssertEqual(-55, floor)
    }

    func testTheMedianOfAnEvenCountRoundsHalfToEvenLikeThePi() {
        // 22 frames: indices 0...21, (22-1)*0.5 = 10.5 -> 10 (even).
        var window: [Double] = []
        for i in 0..<22 { window.append(-80 + Double(i)) }
        XCTAssertEqual(-70, WakeClaim.floorDbfs(window + flat(30, 0)))
        // 23 frames minus one: 21 frames -> index 10 exactly.
        // 24 frames: (24-1)*0.5 = 11.5 -> 12 (even).
        var even: [Double] = []
        for i in 0..<24 { even.append(-80 + Double(i)) }
        XCTAssertEqual(-68, WakeClaim.floorDbfs(even + flat(30, 0)))
    }

    func testOnlyTheLastTwoSecondsBeforeThePhraseCount() {
        // 20 old frames at -90 (outside the window), 66 at -40, the phrase.
        let levels = flat(20, -85) + flat(66, -40) + flat(30, -10)
        XCTAssertEqual(-40, WakeClaim.floorDbfs(levels))
    }

    func testTooLittleBeforeThePhraseIsNoFloor() {
        XCTAssertNil(WakeClaim.floorDbfs([]))
        XCTAssertNil(WakeClaim.floorDbfs(flat(30, -50)))
        // Under the phrase's own length there is nothing before it.
        XCTAssertNil(WakeClaim.floorDbfs(flat(40, -50)))
        // 19 usable frames before the phrase: still none; 20: a floor.
        XCTAssertNil(WakeClaim.floorDbfs(flat(19, -50) + flat(30, -10)))
        XCTAssertEqual(-50, WakeClaim.floorDbfs(flat(20, -50) + flat(30, -10)))
    }

    func testSilentAndNonFiniteFramesAreLeftOut() {
        // 30 digital-silence frames (-120) and 20 real ones: 20 usable.
        XCTAssertEqual(-48, WakeClaim.floorDbfs(flat(30, -120) + flat(20, -48) + flat(30, -10)))
        // 19 real + silence: under the minimum.
        XCTAssertNil(WakeClaim.floorDbfs(flat(30, -120) + flat(19, -48) + flat(30, -10)))
        XCTAssertNil(WakeClaim.floorDbfs(flat(30, -.infinity) + flat(19, -48) + flat(30, -10)))
        XCTAssertNil(WakeClaim.floorDbfs(flat(40, .nan) + flat(30, -10)))
    }

    // MARK: - WakeClaimBook

    private func owner(_ claim: Int) -> RoomWakeGrant { RoomWakeGrant(claim: claim, quiet: false) }
    private func quiet(_ claim: Int, _ ms: Int = 2_000) -> RoomWakeGrant { RoomWakeGrant(claim: claim, quiet: true, streamMS: ms) }

    func testClaimNumbersIncreaseAndAreNeverReused() {
        let book = WakeClaimBook()
        let a = book.open()
        _ = book.await(a, timeoutMS: 0)
        let b = book.open()
        XCTAssertEqual(1, a)
        XCTAssertEqual(2, b)
    }

    func testAGrantThatComesInTimeIsReturned() {
        let book = WakeClaimBook()
        let claim = book.open()
        XCTAssertNil(book.onGrant(owner(claim)))
        XCTAssertEqual(owner(claim), book.await(claim))
    }

    func testAGrantThatComesWhileWaitingWakesTheWait() {
        let book = WakeClaimBook()
        let claim = book.open()
        let got = RoomLock<RoomWakeGrant?>(nil)
        let done = XCTestExpectation(description: "awaited")
        DispatchQueue.global().async {
            got.withLock { $0 = book.await(claim, timeoutMS: 30_000) }
            done.fulfill()
        }
        // Delivered from this thread while the waiter waits (or just before
        // it does: either way it is returned, never lost).
        XCTAssertNil(book.onGrant(owner(claim)))
        wait(for: [done], timeout: 10)
        XCTAssertEqual(owner(claim), got.withLock { $0 })
    }

    func testNoGrantInTimeIsNilAfterAboutTheTimeout() {
        let book = WakeClaimBook()
        let claim = book.open()
        let t0 = Date()
        XCTAssertNil(book.await(claim, timeoutMS: 150))
        let took = Date().timeIntervalSince(t0)
        XCTAssertGreaterThanOrEqual(took, 0.14)
        XCTAssertLessThan(took, 10)
    }

    func testAGrantForAnotherClaimIsNotThisOnes() {
        let book = WakeClaimBook()
        let claim = book.open()
        XCTAssertNil(book.onGrant(owner(claim + 5)))
        XCTAssertNil(book.onGrant(RoomWakeGrant(claim: nil, quiet: false)))
        XCTAssertNil(book.await(claim, timeoutMS: 10))
    }

    func testAnOwnedClaimIsRevokedByALateQuietGrant() {
        let book = WakeClaimBook()
        let claim = book.open()
        XCTAssertNil(book.await(claim, timeoutMS: 0), "failed open")
        XCTAssertFalse(book.revoked(claim))
        XCTAssertEqual(claim, book.onGrant(quiet(claim)))
        XCTAssertTrue(book.revoked(claim))
        XCTAssertFalse(book.revoked(claim + 1))
        XCTAssertFalse(book.revoked(nil))
        // A late OWNER grant revokes nothing; a new claim clears the revoke.
        XCTAssertNil(book.onGrant(owner(claim)))
        _ = book.open()
        XCTAssertFalse(book.revoked(claim))
    }

    func testAQuietGrantForAnOwnedClaimRevokesItEvenAfterAnInTimeOwnerGrant() {
        let book = WakeClaimBook()
        let claim = book.open()
        _ = book.onGrant(owner(claim))
        XCTAssertEqual(owner(claim), book.await(claim))
        // A quiet one after it, for the same claim: the core never does this;
        // the phone owns the turn, so it is revoked (the Pi's rule).
        XCTAssertEqual(claim, book.onGrant(quiet(claim)))
    }

    func testAQuietGrantStartsTheQuietStreamAtOnce() {
        let book = WakeClaimBook()
        let claim = book.open()
        XCTAssertNil(book.onGrant(quiet(claim)))
        XCTAssertTrue(book.quietActive, "from the grant, so a keep right behind it is not lost")
        XCTAssertTrue(book.onKeep(claim))
        XCTAssertEqual(quiet(claim), book.await(claim))
        XCTAssertTrue(book.kept)
        XCTAssertFalse(book.revoked(claim))
    }

    func testKeepAndEndCaptureAreOnlyForTheActiveQuietClaim() {
        let book = WakeClaimBook()
        let claim = book.open()
        // Nothing quiet yet.
        XCTAssertFalse(book.onKeep(claim))
        XCTAssertFalse(book.onEndCapture(claim))
        _ = book.onGrant(quiet(claim))
        _ = book.await(claim)
        // Stale, wrong and missing ids.
        XCTAssertFalse(book.onKeep(claim - 1))
        XCTAssertFalse(book.onKeep(claim + 1))
        XCTAssertFalse(book.onKeep(nil))
        XCTAssertFalse(book.onEndCapture(claim + 1))
        XCTAssertFalse(book.onEndCapture(nil))
        XCTAssertFalse(book.kept)
        XCTAssertFalse(book.stopped)
        XCTAssertTrue(book.onKeep(claim))
        XCTAssertTrue(book.kept)
        XCTAssertTrue(book.onEndCapture(claim))
        XCTAssertTrue(book.stopped)
        book.endQuiet()
        XCTAssertFalse(book.kept)
        XCTAssertFalse(book.stopped)
        XCTAssertFalse(book.quietActive)
        // The stream is over: the same ids are stale now.
        XCTAssertFalse(book.onKeep(claim))
        XCTAssertFalse(book.onEndCapture(claim))
    }

    func testANewQuietStreamStartsWithoutTheLastOnesKeep() {
        let book = WakeClaimBook()
        let a = book.open()
        _ = book.onGrant(quiet(a))
        _ = book.await(a)
        book.onKeep(a)
        book.endQuiet()
        let b = book.open()
        _ = book.onGrant(quiet(b))
        _ = book.await(b)
        XCTAssertFalse(book.kept)
        XCTAssertFalse(book.onKeep(a))
    }

    func testAbortFailsAWaitingClaimOpenAtOnceAndStopsAQuietStream() {
        let book = WakeClaimBook()
        let claim = book.open()
        let done = XCTestExpectation(description: "awaited")
        let got = RoomLock<RoomWakeGrant?>(owner(99))
        let took = RoomLock(0.0)
        DispatchQueue.global().async {
            let t0 = Date()
            got.withLock { $0 = book.await(claim, timeoutMS: 30_000) }
            took.withLock { $0 = Date().timeIntervalSince(t0) }
            done.fulfill()
        }
        // Before or while the waiter waits: it fails open either way.
        book.abort()
        wait(for: [done], timeout: 10)
        XCTAssertNil(got.withLock { $0 })
        XCTAssertLessThan(took.withLock { $0 }, 10, "abort ends the wait, not its 30 s ceiling")
        // A quiet stream stops.
        let q = book.open()
        _ = book.onGrant(quiet(q))
        _ = book.await(q)
        XCTAssertFalse(book.stopped)
        book.abort()
        XCTAssertTrue(book.stopped)
    }

    // MARK: - the quiet stream's end rules

    func testAStreamEndsAtItsLimitUnlessKept() {
        var s = QuietStream(limit: 3, maxFrames: 1_000, silenceLimit: 40)
        for _ in 0..<3 {
            XCTAssertNil(s.due(kept: false))
            XCTAssertNil(s.sent(isSpeech: false, kept: false))
        }
        XCTAssertEqual("limit", s.due(kept: false))
        XCTAssertEqual(3, s.frames)
        // Kept at the limit: it goes on.
        XCTAssertNil(s.due(kept: true))
    }

    func testAKeptStreamEndsAtItsOwnEndOfSpeech() {
        var s = QuietStream(limit: 5, maxFrames: 1_000, silenceLimit: 4)
        // Silence before any speech never ends it.
        for _ in 0..<10 { XCTAssertNil(s.sent(isSpeech: false, kept: true)) }
        for _ in 0..<3 { XCTAssertNil(s.sent(isSpeech: true, kept: true)) }
        for _ in 0..<3 { XCTAssertNil(s.sent(isSpeech: false, kept: true)) }
        // Speech resets the count.
        XCTAssertNil(s.sent(isSpeech: true, kept: true))
        for _ in 0..<3 { XCTAssertNil(s.sent(isSpeech: false, kept: true)) }
        XCTAssertEqual("vad_silence_after_speech", s.sent(isSpeech: false, kept: true))
        XCTAssertEqual(21, s.frames)
    }

    func testSilenceAfterSpeechDoesNotEndAStreamNotYetKept() {
        var s = QuietStream(limit: 100, maxFrames: 1_000, silenceLimit: 2)
        _ = s.sent(isSpeech: true, kept: false)
        for _ in 0..<10 { XCTAssertNil(s.sent(isSpeech: false, kept: false)) }
        // Kept after the silence: the very next quiet frame ends it.
        XCTAssertEqual("vad_silence_after_speech", s.sent(isSpeech: false, kept: true))
    }

    func testAKeptStreamEndsAtTheMaxRecordLength() {
        var s = QuietStream(limit: 5, maxFrames: 4, silenceLimit: 40)
        for _ in 0..<4 {
            XCTAssertNil(s.due(kept: true))
            _ = s.sent(isSpeech: true, kept: true)
        }
        XCTAssertEqual("max_record_seconds", s.due(kept: true))
        XCTAssertEqual(CaptureRules().maxFrames, 1_000)
    }

    // MARK: - a mute after a quiet stream (``WakeClaim/LateMute``)

    func testAMuteWithinSixtySecondsOfAQuietStreamSaysMutedForItsClaimAlone() {
        let frame = WakeClaim.muteQuietFrame(claim: 4, sinceMS: 10_000)
        XCTAssertEqual(RoomProtocol.captureCancel(claim: 4, utt: nil, reason: "muted"), frame)
        XCTAssertEqual(false, frame?.keys.contains("utt"))
        // The window's edge is in; past it, out; no stream at all, nothing.
        XCTAssertNotNil(WakeClaim.muteQuietFrame(claim: 4, sinceMS: 60_000))
        XCTAssertNil(WakeClaim.muteQuietFrame(claim: 4, sinceMS: 60_001))
        XCTAssertNil(WakeClaim.muteQuietFrame(claim: nil, sinceMS: 0))
    }

    func testALateMuteIsSaidOnceMoreAfterTheNextReadyWithinSixtySecondsOfTheMute() {
        var late = WakeClaim.LateMute()
        XCTAssertNotNil(late.mute(claim: 2, sinceMS: 5_000, now: 100_000, house: "a"))
        XCTAssertEqual(RoomProtocol.captureCancel(claim: 2, utt: nil, reason: "muted"), late.onReady(now: 160_000, house: "a"))
        XCTAssertNil(late.onReady(now: 160_001, house: "a"), "once")
    }

    func testALateMuteIsDroppedAfterSixtySecondsAndOnAnotherHouse() {
        var late = WakeClaim.LateMute()
        XCTAssertNotNil(late.mute(claim: 2, sinceMS: 5_000, now: 100_000, house: "a"))
        XCTAssertNil(late.onReady(now: 160_001, house: "a"))
        XCTAssertFalse(late.isPending, "dropped, not kept for later")
        XCTAssertNotNil(late.mute(claim: 3, sinceMS: 5_000, now: 200_000, house: "a"))
        XCTAssertNil(late.onReady(now: 201_000, house: "b"), "never to a different house")
        XCTAssertFalse(late.isPending)
    }

    func testAMuteWithNoRecentQuietStreamSendsNothingAndLeavesAnEarlierPendingMuteAlone() {
        var late = WakeClaim.LateMute()
        XCTAssertNotNil(late.mute(claim: 2, sinceMS: 5_000, now: 100_000, house: "a"))
        XCTAssertNil(late.mute(claim: nil, sinceMS: 0, now: 101_000, house: "a"))
        XCTAssertNil(late.mute(claim: 2, sinceMS: 90_000, now: 101_500, house: "a"))
        XCTAssertEqual(RoomProtocol.captureCancel(claim: 2, utt: nil, reason: "muted"), late.onReady(now: 102_000, house: "a"))
        var fresh = WakeClaim.LateMute()
        XCTAssertNil(fresh.mute(claim: 2, sinceMS: 90_000, now: 101_500, house: "a"))
        XCTAssertNil(fresh.onReady(now: 102_000, house: "a"), "nothing was ever kept")
    }

    func testAWakeGivenUpBeforeItsCaptureSaysOnlyItsReason() {
        XCTAssertEqual(RoomProtocol.captureCancel(claim: nil, utt: nil, reason: "muted"),
                       WakeClaim.stoppedFrame(claim: nil, revoked: false, utt: nil, reason: "muted"))
        XCTAssertEqual(RoomProtocol.captureCancel(claim: nil, utt: nil, reason: "call"),
                       WakeClaim.stoppedFrame(claim: nil, revoked: false, utt: nil, reason: "call"))
        let bare = RoomProtocol.captureCancel(claim: nil, utt: nil, reason: "muted")
        XCTAssertEqual(["type", "reason"], Set(bare.keys).sorted(by: >))
    }
}
