import Foundation
import XCTest
@testable import DomovoiKit

/// Yes / No buttons need both marks a house turn sets when it waits for the
/// answer: `stats.yes_no` and `stats.expect_followup` (core-0106).
final class ChatYesNoMarkerTests: XCTestCase {

    private func stats(_ json: String) throws -> ChatStats {
        try JSONDecoder().decode(ChatStats.self, from: Data(json.utf8))
    }

    func testBothMarksAskYesOrNo() throws {
        XCTAssertTrue(try stats(#"{"yes_no":true,"expect_followup":true}"#).yesNo)
    }

    func testOneMarkAloneDoesNot() throws {
        XCTAssertFalse(try stats(#"{"yes_no":true}"#).yesNo)
        XCTAssertFalse(try stats(#"{"expect_followup":true}"#).yesNo)
        XCTAssertFalse(try stats(#"{"yes_no":true,"expect_followup":false}"#).yesNo)
        XCTAssertFalse(try stats("{}").yesNo)
    }
}
