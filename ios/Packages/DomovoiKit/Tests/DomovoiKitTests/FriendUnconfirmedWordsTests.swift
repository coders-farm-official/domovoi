import Foundation
import XCTest
@testable import DomovoiKit

/// The `again` and `unconfirmed` fields (server batch 7): decoded leniently
/// (a wrong type is absent), and the dashboard's words for them.
final class FriendUnconfirmedWordsTests: XCTestCase {

    private func request(_ json: String) throws -> FhRequest {
        try JSONDecoder().decode(FhRequest.self, from: Data(json.utf8))
    }

    private func friend(_ json: String) throws -> FhFriend {
        try JSONDecoder().decode(FhFriend.self, from: Data(json.utf8))
    }

    func testARequestReadsAgainAndUnconfirmed() throws {
        let r = try request(#"{"id":"r1","again":true,"unconfirmed":true}"#)
        XCTAssertTrue(r.again)
        XCTAssertTrue(r.unconfirmed)
        XCTAssertEqual(FhAdminWords.againWords, FhAdminWords.againLine(r))
    }

    func testAWrongTypeOrNothingIsAbsent() throws {
        for json in [#"{"id":"r1"}"#, #"{"id":"r1","again":"yes","unconfirmed":1}"#, #"{"id":"r1","again":null,"unconfirmed":[]}"#] {
            let r = try request(json)
            XCTAssertFalse(r.again)
            XCTAssertFalse(r.unconfirmed)
            XCTAssertNil(FhAdminWords.againLine(r))
        }
        for json in [#"{"id":"f1"}"#, #"{"id":"f1","unconfirmed":"true"}"#, #"{"id":"f1","unconfirmed":null}"#] {
            XCTAssertFalse(try friend(json).unconfirmed)
            XCTAssertNil(FhAdminWords.unconfirmedLine(try friend(json)))
        }
    }

    func testTheDashboardsWords() throws {
        XCTAssertEqual(
            "They’re already in your friends, but their house doesn’t have the friendship yet. Accept to complete it.",
            FhAdminWords.againWords
        )
        XCTAssertEqual(
            "Still trying to reach them. If their house never confirms the friendship, they’ll be removed from your friends.",
            FhAdminWords.unconfirmedLine(try friend(#"{"id":"f1","unconfirmed":true}"#))
        )
    }

    func testAnUnconfirmedFriendStaysUnconfirmedWhenChecked() throws {
        let f = try friend(#"{"id":"f1","unconfirmed":true}"#)
        XCTAssertTrue(f.unconfirmed)
        XCTAssertTrue(FhFriend(id: "f1", unconfirmed: true).unconfirmed)
    }
}
