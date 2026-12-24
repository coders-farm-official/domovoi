import Foundation
import XCTest
@testable import DomovoiKit

/// Room mode is a preview (owner decision 2, 2026-10-16; Android's
/// `RoomModePreviewTest`): the card that offers it and its explainer say so,
/// as a label beside the choice. The views are the app target's, so that the
/// card and the explainer draw it is read off the source by
/// `domovoi/tests/test_ios_source_rules.py`.
final class RoomModePreviewTests: XCTestCase {

    func testThePreviewWordsAreAndroids() {
        XCTAssertEqual("preview", RoomModeStrings.previewLabel)
        XCTAssertEqual(
            "It works, but it has been tried on fewer phones than the rest of Domovoi, and it may still change.",
            RoomModeStrings.previewMeans
        )
        XCTAssertEqual("Use this phone in a room", RoomModeStrings.entryTitle)
        XCTAssertEqual(RoomModeStrings.entryTitle, RoomModeStrings.entryButton, "named twice, as Android's card")
    }
}
