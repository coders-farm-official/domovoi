import Foundation
import XCTest
@testable import DomovoiKit

/// Where the room's song is as the phone hears it (1.6.2 lyrics while
/// listening along): Android's `ListenHeardTest`, one to one. Pure, so no
/// clock and no waiting.
final class ListenHeardTests: XCTestCase {

    private func heard(
        before: HeardReading? = nil,
        track: Int64? = 7,
        state: String = "play",
        elapsed: Double? = 40.0,
        behind: Double? = 2.0,
        now: Int64 = 1_000
    ) -> HeardReading {
        ListenHeardRules.next(
            before: before, trackID: track, state: state, elapsedSec: elapsed,
            durationSec: 200, behindSec: behind, nowMs: now
        )
    }

    func testThePhoneIsBehindTheRoomByWhatItHasNotPlayedYet() {
        let r = heard()
        XCTAssertEqual(38.0, r.positionSec, accuracy: 0.001)
        XCTAssertEqual(1_000, r.readAtMs)
        XCTAssertEqual(7, r.trackID)
        XCTAssertTrue(r.playing)
        XCTAssertTrue(r.measured)
        // Never before the start.
        XCTAssertEqual(0.0, heard(elapsed: 1.0).positionSec, accuracy: 0.001)
        // The buffer unknown: the room's own clock, and not "measured".
        let unknown = heard(behind: nil)
        XCTAssertEqual(40.0, unknown.positionSec, accuracy: 0.001)
        XCTAssertFalse(unknown.measured)
        // Once measured it stays so (the nudge doesn't change key mid-song).
        XCTAssertTrue(heard(before: r, behind: nil).measured)
    }

    func testAPausedRoomHasNothingOnTheWay() {
        let r = heard(state: "pause")
        XCTAssertEqual(40.0, r.positionSec, accuracy: 0.001)
        XCTAssertFalse(r.playing)
        // Still paused at the same place: the very same reading.
        XCTAssertEqual(r, heard(before: r, state: "pause", now: 9_000))
        XCTAssertEqual(1_000, heard(before: r, state: "pause", now: 9_000).readAtMs, "not re-stamped")
    }

    func testTheLastSongStaysWhileThePhoneStillHearsIt() {
        let old = heard(elapsed: 198.0)
        // The room is 1 s into the next song; the phone is 2 s behind.
        XCTAssertEqual(old, heard(before: old, track: 8, elapsed: 1.0, now: 4_000))
        let moved = heard(before: old, track: 8, elapsed: 4.0, now: 7_000)
        XCTAssertEqual(8, moved.trackID)
        XCTAssertEqual(2.0, moved.positionSec, accuracy: 0.001)
        // A stream or a file outside the library: no track, so no lyrics.
        XCTAssertNil(heard(before: old, track: nil, elapsed: 4.0).trackID)
    }

    func testTheLagIsTheMiddleOfTheLastFewSamples() {
        var lag = HeardLag()
        XCTAssertNil(lag.add(nil))
        XCTAssertNil(lag.add(90_000), "not believable")
        XCTAssertEqual(1.0, lag.add(1_000)!, accuracy: 0.001)
        _ = lag.add(2_000)
        XCTAssertEqual(1.5, lag.add(1_500)!, accuracy: 0.001)
        // Unknown now: what was known still holds.
        XCTAssertEqual(1.5, lag.add(nil)!, accuracy: 0.001)
        lag.reset()
        XCTAssertNil(lag.add(nil))
    }

    /// Five samples are kept and the middle of them is used, so one odd
    /// reading doesn't hop the lines. (Not in Android's test; the rule is its
    /// `KEEP = 5`.)
    func testOnlyTheLastFiveSamplesCountAndOneOddOneDoesNotMoveIt() {
        var lag = HeardLag()
        for ms in [1_000, 1_000, 1_000, 1_000] { _ = lag.add(Int64(ms)) }
        XCTAssertEqual(1.0, lag.add(9_000)!, accuracy: 0.001, "one odd sample is not the middle")
        // Six more of 2 s push the 1 s ones and the odd one out.
        var last = 0.0
        for _ in 0..<5 { last = lag.add(2_000)! }
        XCTAssertEqual(2.0, last, accuracy: 0.001)
    }

    // MARK: - what the bar offers, and the nudge's key

    func testTheNudgeIsListeningAlongsOwnOnceTheDelayIsKnown() {
        XCTAssertEqual("listening:kitchen", ListenHeardRules.nudgeKey(room: "kitchen", measured: true))
        XCTAssertEqual("kitchen", ListenHeardRules.nudgeKey(room: "kitchen", measured: false))
    }

    func testTheButtonIsOfferedForALibrarySongUnlessTheHouseGivesNoLyrics() {
        let none = MusicLyricsDoc(trackID: 24, status: "none")
        // A song with no lyrics still opens a view that says so.
        XCTAssertTrue(ListenLyricsRules.offered(was: false, result: .loaded(none)))
        // A failed read decides nothing: what was known holds, and it is asked again.
        XCTAssertFalse(ListenLyricsRules.offered(was: false, result: .failed))
        XCTAssertTrue(ListenLyricsRules.offered(was: true, result: .failed))
        XCTAssertFalse(ListenLyricsRules.isDefinite(.failed))
        XCTAssertTrue(ListenLyricsRules.isDefinite(.hidden))
        XCTAssertTrue(ListenLyricsRules.isDefinite(.loaded(none)))
        // A house (or a phone) that gives none gets no button.
        XCTAssertFalse(ListenLyricsRules.offered(was: true, result: .hidden))
        // Not answered yet: what was known holds.
        XCTAssertTrue(ListenLyricsRules.offered(was: true, result: nil))
        XCTAssertFalse(ListenLyricsRules.offered(was: false, result: nil))
        // A stream or a file outside the library: no button, offered or not.
        XCTAssertFalse(ListenLyricsRules.showsButton(trackID: nil, offered: true))
        XCTAssertFalse(ListenLyricsRules.showsButton(trackID: 12, offered: false))
        XCTAssertTrue(ListenLyricsRules.showsButton(trackID: 12, offered: true))
    }

    func testTheAnchorStandsStillUnlessTheMusicIsReallyComing() {
        let reading = HeardReading(
            trackID: 12, positionSec: 13, readAtMs: 0, playing: true, durationSec: 205, measured: true
        )
        func anchor(_ track: Int64 = 12, playing: Bool = true, reconnecting: Bool = false) -> MusicLyricsAnchor? {
            ListenHeardRules.anchor(reading, trackID: track, roomPlaying: playing, reconnecting: reconnecting)
        }
        XCTAssertEqual(true, anchor()?.playing)
        XCTAssertEqual(false, anchor(reconnecting: true)?.playing)
        XCTAssertEqual(false, anchor(playing: false)?.playing)
        XCTAssertNil(anchor(13), "another song")
        XCTAssertNil(ListenHeardRules.anchor(nil, trackID: 12, roomPlaying: true, reconnecting: false), "no reading")
    }
}
