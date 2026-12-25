import Foundation
import XCTest
@testable import DomovoiKit

/// The notice's Dismiss is an admin write: over the admin sign-in with the
/// `X-Requested-With` header; a refusal is said and never "dismissed".
final class FriendDismissAdminTests: XCTestCase {

    private let server = "http://192.168.1.20:6369"
    private let smiths = String(repeating: "ab", count: 32)
    private let bearer = "Bearer " + String(repeating: "a", count: 64)

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    private func sent(_ method: String, _ path: String) -> URLRequest? {
        StubURLProtocol.recorded.last { $0.httpMethod == method && $0.url?.path == path }
    }

    @MainActor
    private func admin(_ fh: FhHouse, signedIn: Bool = true) async -> AppContainer {
        fh.answer("POST", "/api/auth/login", #"{"ok":true,"token":"\#(String(repeating: "a", count: 64))","idle_timeout_min":60}"#)
        fh.answer("GET", "/api/friend-houses/requests", #"{"requests":[{"id":"r1","direction":"in","state":"waiting","their_name":"The Smiths"}]}"#)
        fh.answer("GET", "/api/friend-houses/blocked", #"{"blocked":[]}"#)
        fh.answer("GET", "/api/friend-houses/friends", #"{"friends":[{"id":"f1","name":"The Joneses","house":"\#(smiths)"}]}"#)
        let (container, _) = fhContainer(fh, server: server)
        if signedIn { _ = await container.admin.signIn(password: "right-password", label: "phone") }
        return container
    }

    @MainActor
    func testDismissGoesOverAdminWithTheHeader() async {
        let fh = FhHouse()
        let container = await admin(fh)
        fh.answer("DELETE", "/api/friend-houses/notice", "{}")
        let model = FriendHousesModel(container: container, gate: FriendHousesGate(container: container))
        await model.dismissNotice()
        let request = sent("DELETE", "/api/friend-houses/notice")
        XCTAssertEqual(bearer, request?.value(forHTTPHeaderField: "Authorization"))
        XCTAssertEqual("DomovoiApp", request?.value(forHTTPHeaderField: "X-Requested-With"))
        XCTAssertNil(model.toast, "nothing said as done")
    }

    @MainActor
    func testARefusedDismissSaysSoAndNothingIsSaidDone() async {
        let fh = FhHouse()
        let container = await admin(fh)
        fh.answer("DELETE", "/api/friend-houses/notice", #"{"detail":"Admin only."}"#, status: 403)
        let model = FriendHousesModel(container: container, gate: FriendHousesGate(container: container))
        await model.dismissNotice()
        XCTAssertEqual(1, fh.count("DELETE /api/friend-houses/notice"))
        XCTAssertEqual(fhAdminOnly, model.toast)
    }

    @MainActor
    func testWithoutAdminDismissSendsNothing() async {
        let fh = FhHouse()
        let container = await admin(fh, signedIn: false)
        let model = FriendHousesModel(container: container, gate: FriendHousesGate(container: container))
        await model.dismissNotice()
        XCTAssertNil(sent("DELETE", "/api/friend-houses/notice"))
        XCTAssertEqual(fhAdminOnly, model.toast)
    }

}
