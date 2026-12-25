import XCTest
@testable import DomovoiKit

/// The small-pictures line and its reason never run together: the dashboard
/// sets the reason apart in a muted colour, the phone on a line of its own,
/// and a screen reader hears a full stop between them.
final class SmallPicturesJoinTests: XCTestCase {

    func testTheSpokenLineHasAFullStopBetweenCountAndReason() {
        let s = SmallPictures(done: 1200, total: 2000, waiting: "music")
        XCTAssertEqual("Preparing small pictures: 1,200 of 2,000. Waiting while music is playing.", SmallPicturesRules.spoken(s))
    }

    func testAPausedLineKeepsItsOwnStopOnce() {
        let s = SmallPictures(paused: true, done: 1, total: 2)
        XCTAssertEqual(
            "Preparing small pictures is paused. So Photos opens quickly. It waits while the house is busy.",
            SmallPicturesRules.spoken(s)
        )
    }
}
