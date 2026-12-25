import Foundation
import XCTest
@testable import DomovoiKit

/// The page's notices (#269): `notices` newest first, `notice` the older
/// server's one. The newest is shown; Dismiss clears them all (one DELETE).
final class FriendNoticeBehaviourTests: XCTestCase {

    private func status(_ json: String) throws -> FhStatus {
        try XCTUnwrap(FhGate.decide(code: 200, body: Data(json.utf8)).status)
    }

    func testThePluralShowsTheNewest() throws {
        let json = #"""
        {"status":"on","notices":[{"kind":"not_completed","text":"Newest.","at":"2026-12-24T10:00:00+00:00"},
        {"kind":"unfriended","text":"Older."}],"notice":{"kind":"not_completed","text":"Newest."}}
        """#
        XCTAssertEqual("Newest.", try status(json).notice?.text)
    }

    func testThePluralAloneAlsoWorks() throws {
        XCTAssertEqual("Only.", try status(#"{"status":"on","notices":[{"kind":"x","text":"Only."}]}"#).notice?.text)
    }

    func testAnOldServersSingularStaysAsItWas() throws {
        XCTAssertEqual("One.", try status(#"{"status":"on","notice":{"kind":"x","text":"One."}}"#).notice?.text)
        XCTAssertNil(try status(#"{"status":"on"}"#).notice)
    }

    func testWrongTypesAreAbsent() throws {
        for json in [
            #"{"status":"on","notices":"nope","notice":{"kind":"x","text":"One."}}"#,
            #"{"status":"on","notices":[1,null,{"text":5},{"kind":"x","text":"  "}],"notice":{"kind":"x","text":"One."}}"#,
        ] {
            XCTAssertEqual("One.", try status(json).notice?.text)
        }
        XCTAssertNil(try status(#"{"status":"on","notices":{"a":1},"notice":"text"}"#).notice)
        XCTAssertEqual("Real.", try status(#"{"status":"on","notices":[{"text":7},{"kind":"x","text":"Real."}]}"#).notice?.text)
    }

    @MainActor
    func testDismissSendsOneDeleteAndTheStatusIsReadAgain() async {
        StubURLProtocol.reset()
        defer { StubURLProtocol.reset() }
        let fh = FhHouse()
        let server = "http://192.168.1.20:6369"
        let (container, _) = fhContainer(fh, server: server)
        fh.answer("DELETE", "/api/friend-houses/notice", "{}")
        let model = FriendHousesModel(container: container, gate: FriendHousesGate(container: container))
        await model.dismissNotice()
        XCTAssertEqual(1, fh.count("DELETE /api/friend-houses/notice"))
        XCTAssertNil(model.toast)
    }
}
