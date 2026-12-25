import Foundation
import XCTest
@testable import DomovoiKit

/// ``ReplyWatch`` on a clock the test sets (the Android `ReplyWatchTest`,
/// PC #296): the edges are exact here.
final class ReplyWatchTests: XCTestCase {

    private final class Room: @unchecked Sendable {
        let clock = RoomLock<Int64>(0)
        var speaker = false
        var closed = 0
        let watch: ReplyWatch

        init(beats: Bool = true) {
            let c = clock
            watch = ReplyWatch(now: { c.withLock { $0 } })
            watch.beats = beats
        }

        func start() { watch.begin(sampleRate: 22_050) { speaker = true } }

        func set(_ ms: Int64) { clock.withLock { $0 = ms } }

        @discardableResult
        func at(_ ms: Int64, backlog: Bool = false) -> Bool {
            set(ms)
            return watch.expire(backlog: backlog) {
                closed += 1
                speaker = false
            }
        }
    }

    func testAReplyThatNeverEndsIsClosedAfterTheDeadline() {
        let room = Room()
        room.start()
        XCTAssertFalse(room.at(ReplyWatch.staleMS - 1))
        XCTAssertTrue(room.speaker)
        XCTAssertTrue(room.at(ReplyWatch.staleMS))
        XCTAssertFalse(room.speaker)
        XCTAssertFalse(room.at(1_000_000))
        XCTAssertEqual(1, room.closed)
    }

    func testTheDeadlinesAre25And120Seconds() {
        XCTAssertEqual(25_000, ReplyWatch.staleMS)
        XCTAssertEqual(120_000, ReplyWatch.staleNoBeatMS)
    }

    func testALongReplyWithSteadyAudioIsNotCut() {
        let room = Room()
        room.start()
        for i in 1...100 {
            room.set(Int64(i) * 10_000)
            room.watch.audio()
            XCTAssertFalse(room.at(Int64(i) * 10_000 + 5_000))
        }
        XCTAssertTrue(room.speaker)
    }

    func testASlowModelThatBeatsIsNotCut() {
        let room = Room()
        room.start()
        for i in 1...20 {
            room.set(Int64(i) * 8_000)
            room.watch.beat()
            XCTAssertFalse(room.at(Int64(i) * 8_000 + 7_000))
        }
    }

    func testAPauseOfAFewSecondsIsNotCutWithOrWithoutBeats() {
        for beats in [true, false] {
            let room = Room(beats: beats)
            room.start()
            XCTAssertFalse(room.at(8_000))
        }
    }

    func testAnOlderHouseGetsTheLongDeadline() {
        let room = Room(beats: false)
        room.start()
        XCTAssertFalse(room.at(ReplyWatch.staleNoBeatMS - 1))
        XCTAssertTrue(room.at(ReplyWatch.staleNoBeatMS))
    }

    func testAudioStillQueuedIsNotSilence() {
        let room = Room()
        room.start()
        XCTAssertFalse(room.at(500_000, backlog: true))
        XCTAssertFalse(room.at(500_000 + ReplyWatch.staleMS - 1))
        XCTAssertTrue(room.at(500_000 + ReplyWatch.staleMS))
    }

    func testBeatsForEverWithNoAudioDoNotHoldTheRoom() {
        let room = Room()
        room.start()
        room.set(ReplyWatch.noAudioMaxMS)
        room.watch.beat()
        XCTAssertTrue(room.at(ReplyWatch.noAudioMaxMS))
    }

    func testAReplyThatEndedIsNotWatched() {
        let room = Room()
        room.start()
        room.watch.end()
        XCTAssertFalse(room.at(1_000_000))
        var reopened = 0
        room.watch.reopen { _ in reopened += 1 }
        XCTAssertEqual(0, reopened)
    }

    func testAReplyOpenWhenACaptureStartsIsStillWatched() {
        // Its speaker is still on: dropping it would leave the room deaf.
        let room = Room()
        room.start()
        room.watch.supersede()
        XCTAssertTrue(room.at(ReplyWatch.staleMS))
        XCTAssertFalse(room.speaker)
    }

    func testAReplyClosedHereDoesNotComeBackOverACapture() {
        let room = Room()
        room.start()
        room.at(ReplyWatch.staleMS)
        room.watch.supersede()
        var reopened = 0
        room.watch.reopen { _ in reopened += 1 }
        XCTAssertEqual(0, reopened)
    }

    func testAudioThatComesAfterAllReopensItAtItsRate() {
        let room = Room()
        room.start()
        room.at(ReplyWatch.staleMS)
        var rate = 0
        room.watch.reopen { rate = $0 }
        XCTAssertEqual(22_050, rate)
        XCTAssertTrue(room.at(room.clock.withLock { $0 } + ReplyWatch.staleMS))
        XCTAssertEqual(2, room.closed)
    }

    func testAReplyOpenedAgainByLateAudioIsLetGoWhenACaptureStarts() {
        let room = Room()
        room.start()
        room.at(ReplyWatch.staleMS)
        room.watch.reopen { _ in }
        XCTAssertTrue(room.watch.abandonReopened())
        XCTAssertFalse(room.at(1_000_000), "no longer watched")
        XCTAssertFalse(room.watch.abandonReopened(), "once")
    }

    func testAReplyTheHouseOpenedIsNotLetGoByACapture() {
        let room = Room()
        room.start()
        XCTAssertFalse(room.watch.abandonReopened())
        room.at(ReplyWatch.staleMS)
        room.watch.reopen { _ in }
        room.start()
        XCTAssertFalse(room.watch.abandonReopened(), "a new response_start made it the house's again")
        XCTAssertTrue(room.at(room.clock.withLock { $0 } + ReplyWatch.staleMS))
    }
}
