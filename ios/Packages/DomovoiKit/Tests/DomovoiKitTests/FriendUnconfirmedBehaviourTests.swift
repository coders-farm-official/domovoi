import Foundation
import XCTest
@testable import DomovoiKit

/// Server batch 7's Friend Houses fields on the phone (block sends `house`,
/// a block's `finishing`, a decline of an `unconfirmed` request), against the
/// fake dashboard. An older house sends none of them: nothing changes.
final class FriendUnconfirmedBehaviourTests: XCTestCase {

    private let server = "http://192.168.1.20:6369"
    private let smiths = String(repeating: "ab", count: 32)

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    @MainActor
    private func zone(_ fh: FhHouse) async -> FriendHousesAdminModel {
        fh.answer("POST", "/api/auth/login", #"{"ok":true,"token":"\#(String(repeating: "a", count: 64))","idle_timeout_min":60}"#)
        fh.answer("GET", "/api/friend-houses/requests", #"{"requests":[]}"#)
        fh.answer("GET", "/api/friend-houses/blocked", #"{"blocked":[]}"#)
        fh.answer("GET", "/api/friend-houses/friends", #"{"friends":[{"id":"f1","name":"The Joneses","house":"\#(smiths)"}]}"#)
        let (container, _) = fhContainer(fh, server: server)
        _ = await container.admin.signIn(password: "right-password", label: "phone")
        let model = FriendHousesAdminModel(admin: container.admin)
        await model.load(viaAct: false)
        return model
    }

    private func blockBody() -> [String: Any] {
        let request = StubURLProtocol.recorded.last { $0.httpMethod == "POST" && $0.url?.path == "/api/friend-houses/friends/f1/block" }
        return (request?.httpBody).flatMap { (try? JSONSerialization.jsonObject(with: $0)) as? [String: Any] } ?? [:]
    }

    @MainActor
    func testBlockSendsTheHousesKey() async throws {
        let fh = FhHouse()
        let model = await zone(fh)
        fh.answer("POST", "/api/friend-houses/friends/f1/block", #"{"blocked":true,"new_address":false}"#)
        let friend = try XCTUnwrap(model.friends.first)
        _ = await model.block(friend, keepMessages: true, newAddress: false)
        XCTAssertEqual(smiths, blockBody()["house"] as? String)
        XCTAssertEqual(true, blockBody()["keep_messages"] as? Bool)
        XCTAssertEqual(false, blockBody()["new_address"] as? Bool)
    }

    @MainActor
    func testBlockLeavesOutAHouseKeyThatIsNotOne() async {
        let fh = FhHouse()
        let model = await zone(fh)
        fh.answer("POST", "/api/friend-houses/friends/f1/block", #"{"blocked":true}"#)
        _ = await model.block(FhFriend(id: "f1", name: "The Joneses", house: "nope"), keepMessages: true, newAddress: true)
        XCTAssertNil(blockBody()["house"])
    }

    @MainActor
    func testABlockStillRunningSaysTheHouseIsBlocked() async throws {
        let fh = FhHouse()
        let model = await zone(fh)
        fh.answer("POST", "/api/friend-houses/friends/f1/block",
                  #"{"blocked":true,"new_address":false,"messages_deleted":0,"finishing":true}"#)
        let friend = try XCTUnwrap(model.friends.first)
        let said = await model.block(friend, keepMessages: true, newAddress: true)
        XCTAssertEqual("The Joneses is blocked · clean-up is still running", said)
    }

    @MainActor
    func testAnOldHousesBlockAnswerReadsAsBefore() async throws {
        let fh = FhHouse()
        let model = await zone(fh)
        let friend = try XCTUnwrap(model.friends.first)
        for (reply, expected) in [
            (#"{"ok":true,"new_address":true}"#, "The Joneses is blocked · this house is moving to a new private address"),
            (#"{"ok":true}"#, "The Joneses is blocked"),
            (#"{"ok":true,"finishing":"yes","new_address":"maybe"}"#, "The Joneses is blocked"),
        ] {
            fh.answer("POST", "/api/friend-houses/friends/f1/block", reply)
            let said = await model.block(friend, keepMessages: true, newAddress: true)
            XCTAssertEqual(expected, said)
        }
    }

    func testDecliningAnUnconfirmedRequestSaysTheyAreRemovedToo() throws {
        let json = #"{"id":"r1","direction":"in","state":"waiting","their_name":"The Smiths","unconfirmed":true}"#
        let request = try JSONDecoder().decode(FhRequest.self, from: Data(json.utf8))
        XCTAssertEqual("The Smiths is also removed from your friends: their house doesn’t have the friendship.",
                       FhAdminWords.declineBody(request))
    }

    func testDecliningAnOrdinaryOrOldRequestSaysWhatItDidBefore() throws {
        let old = try JSONDecoder().decode(FhRequest.self, from: Data(#"{"id":"r1","their_name":"The Smiths"}"#.utf8))
        let wrong = try JSONDecoder().decode(FhRequest.self, from: Data(#"{"id":"r1","their_name":"The Smiths","unconfirmed":"true","again":1}"#.utf8))
        for request in [old, wrong] {
            XCTAssertEqual("The Smiths won’t become a friend of this house.", FhAdminWords.declineBody(request))
        }
    }
}
