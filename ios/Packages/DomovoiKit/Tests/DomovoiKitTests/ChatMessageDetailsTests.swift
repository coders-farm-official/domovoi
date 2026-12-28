import XCTest
@testable import DomovoiKit

/// The model name is in a message's details and nowhere under the reply
/// (owner's rule, 2026-12-28); the signed-out chat list says where the admin
/// filter went.
final class ChatMessageDetailsTests: XCTestCase {

    private func reply(model: String? = "llama3.2:3b-instruct-q4_K_M", device: String? = nil) -> ChatLiveMessage {
        ChatLiveMessage(
            role: "assistant", content: "Hello! How can I help you today?", id: 42,
            createdAt: "2026-12-28T09:15:30Z", model: model, device: device
        )
    }

    func testTheLineUnderAReplyNeverNamesTheModel() {
        XCTAssertNil(ChatMessageDetails.attribution(for: reply()))
        let line = ChatMessageDetails.attribution(for: reply(device: "Kitchen tablet"))
        XCTAssertEqual(line, "Kitchen tablet")
        XCTAssertFalse((line ?? "").contains("llama"))
    }

    func testTheDetailsNameTheModel() {
        let rows = ChatMessageDetails.rows(for: reply(), threadID: 7, timeZone: TimeZone(identifier: "UTC")!)
        XCTAssertEqual(rows.first(where: { $0.label == "model" })?.value, "llama3.2:3b-instruct-q4_K_M")
        XCTAssertEqual(rows.first(where: { $0.label == "from" })?.value, "domovoi")
        XCTAssertEqual(rows.first(where: { $0.label == "sent" })?.value, "Mon 28 Dec 2026, 9:15:30")
        XCTAssertEqual(rows.first(where: { $0.label == "message" })?.value, "#42 in thread #7")
        XCTAssertEqual(rows.first(where: { $0.label == "length" })?.value, "32 characters · 7 words · 1 line")
    }

    func testAPersonsOwnMessageHasNoModelRowButHasItsDevice() {
        let mine = ChatLiveMessage(role: "user", content: "Hi", model: "llama", device: "this phone")
        let rows = ChatMessageDetails.rows(for: mine, threadID: nil)
        XCTAssertNil(rows.first(where: { $0.label == "model" }))
        XCTAssertEqual(rows.first(where: { $0.label == "device" })?.value, "this phone")
        XCTAssertEqual(rows.first(where: { $0.label == "from" })?.value, "you")
    }

    func testAReplyWithNoModelLeavesTheRowOut() {
        let rows = ChatMessageDetails.rows(for: reply(model: nil), threadID: 7)
        XCTAssertNil(rows.first(where: { $0.label == "model" }))
        let blank = ChatMessageDetails.rows(for: reply(model: "  "), threadID: 7)
        XCTAssertNil(blank.first(where: { $0.label == "model" }))
    }

    func testAnUnsavedMessageSaysSo() {
        let m = ChatLiveMessage(role: "assistant", content: "x", pending: true)
        let rows = ChatMessageDetails.rows(for: m, threadID: 9)
        XCTAssertEqual(rows.last?.value, "thread #9 (not saved yet)")
    }

    func testLengthLine() {
        XCTAssertEqual(ChatMessageDetails.lengthLine(""), "0 characters · 0 words · 0 lines")
        XCTAssertEqual(ChatMessageDetails.lengthLine("a\nb \n"), "5 characters · 2 words · 2 lines")
    }

    func testTheSignedOutListSaysWhereTheFilterWent() {
        XCTAssertTrue(ChatPrivacyRules.offersScopeSignIn(adminSignedIn: false, onAway: false))
        XCTAssertFalse(ChatPrivacyRules.offersScopeSignIn(adminSignedIn: true, onAway: false))
        // Away there is no admin view to sign in for.
        XCTAssertFalse(ChatPrivacyRules.offersScopeSignIn(adminSignedIn: false, onAway: true))
        XCTAssertEqual(ChatPrivacyStrings.scopeSignedOutLine, "Signing in as admin shows all chats in the house.")
    }

    func testThePrivacyBandWaitsForTheKeyboardOnAShortScreen() {
        // Keyboard down: always.
        XCTAssertTrue(ChatPrivacyRules.showsBand(keyboardHeight: 0, screenHeight: 667))
        // iPhone SE (667 high) with a 260-point keyboard: 407 left, too little.
        XCTAssertFalse(ChatPrivacyRules.showsBand(keyboardHeight: 260, screenHeight: 667))
        // iPhone 14 (844) with a 336-point keyboard: 508 left.
        XCTAssertTrue(ChatPrivacyRules.showsBand(keyboardHeight: 336, screenHeight: 844))
    }
}
