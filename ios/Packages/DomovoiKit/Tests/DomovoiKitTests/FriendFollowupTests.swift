import Foundation
import XCTest
@testable import DomovoiKit

/// Dismiss over the admin client, the limit that never stops an `again`
/// request, a sent request's error, the notices list, and nothing sent to
/// another house once the phone has moved.
final class FriendFollowupTests: XCTestCase {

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

    // MARK: - requests

    func testAnAgainRequestIsNeverStoppedAtTheLimit() {
        let again = FhRequest(id: "r1", again: true)
        let fresh = FhRequest(id: "r2")
        XCTAssertNil(fhAcceptStop(again, cap: "Full."))
        XCTAssertEqual("Full.", fhAcceptStop(fresh, cap: "Full."))
        XCTAssertNil(fhAcceptStop(fresh, cap: nil))
    }

    func testASentRequestShowsItsErrorToo() {
        XCTAssertEqual("no route", FhAdminWords.outgoingError(FhRequest(direction: "out", state: "unsent", lastError: "no route")))
        XCTAssertEqual("refused", FhAdminWords.outgoingError(FhRequest(direction: "out", state: "sent", lastError: "refused")))
        XCTAssertNil(FhAdminWords.outgoingError(FhRequest(direction: "out", state: "sent", lastError: "  ")))
        XCTAssertNil(FhAdminWords.outgoingError(FhRequest(direction: "out", state: "sent")))
        XCTAssertNil(FhAdminWords.outgoingError(FhRequest(direction: "in", state: "waiting", lastError: "x")))
    }

    // MARK: - notices

    private func status(_ json: String) throws -> FhStatus {
        try XCTUnwrap(FhGate.decide(code: 200, body: Data(json.utf8)).status)
    }

    func testANoticeIsPlainOneLineAndCapped() throws {
        let long = String(repeating: "word ", count: 200)
        let json = #"{"status":"on","notices":[{"kind":"x","text":"  Two\n\nlines\u0007 "},{"kind":"y","text":"\#(long)"}]}"#
        let s = try status(json)
        XCTAssertEqual("Two lines", s.notices.first?.text)
        XCTAssertLessThanOrEqual(try XCTUnwrap(s.notices.last).text.count, ServerNotice.maxLength + 1)
    }

    func testAnUnfriendedNoticeIsFoundWhereverItIs() throws {
        let json = #"""
        {"status":"on","notices":[{"kind":"not_completed","text":"Newest."},
        {"kind":"unfriended","text":"The Smiths removed you as a friend.","at":"t1"}]}
        """#
        let s = try status(json)
        XCTAssertEqual("Newest.", s.notice?.text)
        XCTAssertEqual("t1|The Smiths removed you as a friend.", s.unfriendedKey)
        XCTAssertNil(try status(#"{"status":"on","notices":[{"kind":"x","text":"a"}]}"#).unfriendedKey)
        XCTAssertEqual("|Gone.", try status(#"{"status":"on","notice":{"kind":"unfriended","text":"Gone."}}"#).unfriendedKey)
    }

    func testOnlyTheFirstTwentyNoticesAreRead() throws {
        let rows = (0..<30).map { #"{"kind":"x","text":"n\#($0)"}"# }.joined(separator: ",")
        XCTAssertEqual(20, try status(#"{"status":"on","notices":[\#(rows)]}"#).notices.count)
    }

    // MARK: - another house

    @MainActor
    func testAQuestionOpenedForOneHouseSendsNothingToTheNext() async throws {
        let fh = FhHouse()
        let container = await admin(fh)
        let zone = FriendHousesAdminModel(admin: container.admin)
        await zone.load(viaAct: false)
        let request = try XCTUnwrap(zone.requests?.first)
        let friend = try XCTUnwrap(zone.friends.first)
        let opened = zone.generation
        fh.answer("POST", "/api/friend-houses/requests/r1/decline", "{}")
        fh.answer("POST", "/api/friend-houses/requests/r1/accept", "{}")
        fh.answer("POST", "/api/friend-houses/friends/f1/block", "{}")
        // The phone moves to another house (its data is read again).
        container.store.trustServer("http://192.168.1.30:6369", identity: TestIdentity.real.pin)
        XCTAssertTrue(container.store.setServerURL("http://192.168.1.30:6369"))
        await zone.load(viaAct: false)
        XCTAssertNotEqual(opened, zone.generation)
        let declined = await zone.decline(request, expecting: opened)
        let accepted = await zone.accept(request, name: "x", expecting: opened)
        let blocked = await zone.block(friend, keepMessages: true, newAddress: true, expecting: opened)
        XCTAssertNil(declined)
        XCTAssertNil(accepted)
        XCTAssertNil(blocked)
        XCTAssertNil(sent("POST", "/api/friend-houses/requests/r1/decline"))
        XCTAssertNil(sent("POST", "/api/friend-houses/requests/r1/accept"))
        XCTAssertNil(sent("POST", "/api/friend-houses/friends/f1/block"))
    }

    @MainActor
    func testWhenAdminLapsesAnOpenQuestionSendsNothing() async throws {
        let fh = FhHouse()
        let container = await admin(fh)
        let zone = FriendHousesAdminModel(admin: container.admin)
        await zone.load(viaAct: false)
        let request = try XCTUnwrap(zone.requests?.first)
        let opened = zone.generation
        zone.forget()
        fh.answer("POST", "/api/friend-houses/requests/r1/decline", "{}")
        let declined = await zone.decline(request, expecting: opened)
        XCTAssertNil(declined)
        XCTAssertNil(sent("POST", "/api/friend-houses/requests/r1/decline"))
    }

    @MainActor
    func testAPersonChangeAtTheSameHouseSendsNothingFromAnOpenQuestion() async throws {
        let fh = FhHouse()
        let container = await admin(fh)
        container.personScope.update(PersonIdentity(server: server, token: "household-a"))
        let zone = FriendHousesAdminModel(admin: container.admin, personScope: container.personScope)
        await zone.load(viaAct: false)
        let request = try XCTUnwrap(zone.requests?.first)
        let friend = try XCTUnwrap(zone.friends.first)
        let opened = zone.generation
        fh.answer("POST", "/api/friend-houses/requests/r1/decline", "{}")
        fh.answer("POST", "/api/friend-houses/requests/r1/accept", "{}")
        fh.answer("POST", "/api/friend-houses/friends/f1/block", "{}")
        container.personScope.update(PersonIdentity(server: server, token: "household-b"))
        XCTAssertNotEqual(opened, zone.generation)
        let declined = await zone.decline(request, expecting: opened)
        let accepted = await zone.accept(request, name: "x", expecting: opened)
        let blocked = await zone.block(friend, keepMessages: true, newAddress: true, expecting: opened)
        XCTAssertNil(declined)
        XCTAssertNil(accepted)
        XCTAssertNil(blocked)
        XCTAssertNil(sent("POST", "/api/friend-houses/requests/r1/decline"))
        XCTAssertNil(sent("POST", "/api/friend-houses/requests/r1/accept"))
        XCTAssertNil(sent("POST", "/api/friend-houses/friends/f1/block"))
    }
}
