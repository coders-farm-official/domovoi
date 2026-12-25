import Foundation
import XCTest
@testable import DomovoiKit

/// The notice is the admin's: not shown without admin, nor on a shared screen.
final class FriendNoticeAdminTests: XCTestCase {

    private let status = FhStatus(status: "on", notice: FhNotice(kind: "x", text: "Gone."))

    func testOnlyAnAdminSeesIt() {
        let signedIn = AdminSession.State.signedIn(server: "http://192.168.1.20:6369", idleUntilMs: nil, keptUntilMs: nil)
        let kept = AdminSession.State.kept(server: "http://192.168.1.20:6369", untilMs: 1)
        XCTAssertEqual("Gone.", fhNoticeShown(status, admin: signedIn, sharedScreen: false)?.text)
        XCTAssertEqual("Gone.", fhNoticeShown(status, admin: kept, sharedScreen: false)?.text)
        XCTAssertNil(fhNoticeShown(status, admin: signedIn, sharedScreen: true))
        XCTAssertNil(fhNoticeShown(status, admin: .signedOut, sharedScreen: false))
        XCTAssertNil(fhNoticeShown(nil, admin: signedIn, sharedScreen: false))
    }
}
