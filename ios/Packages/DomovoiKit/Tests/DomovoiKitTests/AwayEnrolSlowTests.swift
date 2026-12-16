import XCTest
@testable import DomovoiKit

// R8M-HANDSHAKES-5 follow-up: a phone's first enrolment can wait up to 45 s
// while the house finishes its PQ check.

private let home = "http://192.168.1.20:6369"

final class AwayEnrolTimeoutTests: XCTestCase {

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    /// The URLRequest the client sends carries 60 s for the enrolment POST
    /// only, and the session's own request timeout does not cut it shorter.
    func testTheEnrolRequestCarriesSixtySeconds() async {
        StubURLProtocol.dispatch { _ in .json("{}") }
        let client = DomovoiClient(
            book: .fixed(server: home, token: "household-abc"),
            gate: AdmitsAnyServer(),
            configuration: StubURLProtocol.session()
        )
        let api = AwayEnrolApi(deviceID: { "ios-1" }, identity: { AwayTestIdentity.publicKey },
                               call: AwayEnrolApi.over(client, server: { home }))
        _ = try? await api.enrollment(server: home)   // the answer is not the subject
        _ = try? await api.status()
        let posts = StubURLProtocol.recorded.filter { $0.httpMethod == "POST" && $0.url?.path == "/api/away/enroll" }
        XCTAssertEqual(posts.count, 1, "asked once, not again after a failure")
        XCTAssertEqual(posts.first?.timeoutInterval, 60)
        let others = StubURLProtocol.recorded.filter { $0.url?.path != "/api/away/enroll" }
        XCTAssertFalse(others.isEmpty)
        XCTAssertTrue(others.allSatisfy { $0.timeoutInterval == 20 }, "60 s is for the enrolment only")
        XCTAssertGreaterThanOrEqual(client.session.configuration.timeoutIntervalForResource, 60)
    }
}

@MainActor
final class AwayEnrolLineTests: XCTestCase {

    func testTheCardSaysSettingUpWhileEnrolmentIsInFlightAndNotAfter() async {
        XCTAssertEqual(AwayStrings.settingUpLink, "Setting up a secure link to your house\u{2026}")
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answer("POST /api/away/enroll", """
        {"onion":"\(String(repeating: "e", count: 56)).onion","port":80,"house_noise_pub":"\(AwayKeyCodec.base64url(house.key.publicKey))","proto":1,"state":"ready"}
        """)
        final class Seen: @unchecked Sendable { var model: AwayModel?; var during: [String?] = [] }
        let seen = Seen()
        let api = AwayEnrolApi(deviceID: { "ios-1" }, identity: { AwayTestIdentity.publicKey }) { m, p, b, h throws(DomovoiError) in
            if m == "POST" {
                let line = await MainActor.run { seen.model?.shownLine }
                seen.during.append(line)
            }
            return try calls.call(m, p, b, h)
        }
        let model = AwayModel(keys: AwayKeyStore(), api: api, transport: FakeAwayTransport(house: house),
                              version: "1.0.0", server: { home })
        seen.model = model
        XCTAssertNotEqual(model.shownLine, AwayStrings.settingUpLink)
        await model.turnOn()
        XCTAssertEqual(seen.during, [AwayStrings.settingUpLink], "the line while the request was in flight")
        XCTAssertFalse(model.enrolling)
        XCTAssertNotEqual(model.shownLine, AwayStrings.settingUpLink, "after it, the normal line follows")
        XCTAssertTrue(model.enrolled)
    }
}
