import Foundation
import XCTest
@testable import DomovoiKit

/// A friend-share notification's tap opens Friend houses on the photos & files
/// tab, once; a message's tap leaves the tab alone.
@MainActor
final class FriendHousesTapTabTests: XCTestCase {

    private let server = "http://10.0.0.42:6369"

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    func testAShareNotificationNamesTheSharesTabAndAMessageDoesNot() {
        let share = FhNotificationSink.shareRequest(serverKey: "k1", id: "s1", text: "a photo")
        XCTAssertEqual(FriendHousesGate.route, share.userInfo[AlertsPayloadKey.route])
        XCTAssertEqual("shares", share.userInfo[AlertsPayloadKey.fhTab])
        let message = FhNotificationSink.request(
            serverKey: "k1",
            note: FhNote(house: String(repeating: "ab", count: 32), title: "The Smiths", text: "hi", count: 1, newestId: 5)
        )
        XCTAssertNil(message.userInfo[AlertsPayloadKey.fhTab])
    }

    func testTheContainerKeepsOnlyTheSharesTabAndGivesItOnce() {
        let (container, _) = fhContainer(FhHouse(), server: server)
        container.requestFriendHousesTab("messages")
        XCTAssertNil(container.takePendingFriendHousesTab(), "any other tab is ignored")
        container.requestFriendHousesTab(nil)
        XCTAssertNil(container.takePendingFriendHousesTab())
        container.requestFriendHousesTab("shares")
        XCTAssertEqual("shares", container.takePendingFriendHousesTab())
        XCTAssertNil(container.takePendingFriendHousesTab(), "taken once")
    }

    func testTheScreenOpensOnSharesAfterATapAndOnMessagesOtherwise() {
        let (container, _) = fhContainer(FhHouse(), server: server)
        let model = FriendHousesModel(container: container, gate: FriendHousesGate(container: container))
        model.select(.shared)
        container.requestFriendHousesTab("shares")
        model.start()
        XCTAssertEqual(.shares, model.tab)
        model.stop()
        model.select(.messages)
        model.start()
        XCTAssertEqual(.messages, model.tab, "no tap, no jump")
        model.stop()
    }
}
