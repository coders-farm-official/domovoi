import XCTest
import CoreGraphics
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

    /// Android's `detailRows` (`ChatMessageActions.kt:150`): the model with
    /// why it was used, for a reply about pictures too.
    func testTheModelRowSaysWhyItWasUsed() {
        let cases: [(String?, String)] = [
            ("chat", " (chat model)"),
            ("vision", " (vision model: images attached)"),
            ("override", " (chosen for this message)"),
            ("lookup", ""),
            (nil, ""),
        ]
        for (role, why) in cases {
            var m = reply(model: "llava:7b")
            m.stats = ChatStats(modelRole: role)
            let value = ChatMessageDetails.rows(for: m, threadID: 7).first(where: { $0.label == "model" })?.value
            XCTAssertEqual(value, "llava:7b" + why, "model_role \(role ?? "nil")")
        }
    }

    func testModelRoleIsReadFromTheServersStats() throws {
        let stats = try JSONDecoder().decode(ChatStats.self, from: Data(#"{"model_role":"vision"}"#.utf8))
        XCTAssertEqual(stats.modelRole, "vision")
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
        XCTAssertEqual(rows.first(where: { $0.label == "message" })?.value, "thread #9 (not saved yet)")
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

    func testThePrivacyBandStepsAsideWithHysteresis() {
        // Not measured yet, or plenty of room: drawn.
        XCTAssertTrue(ChatPrivacyRules.showsBand(room: 0, wasShown: false))
        XCTAssertTrue(ChatPrivacyRules.showsBand(room: 700, wasShown: true))
        XCTAssertTrue(ChatPrivacyRules.showsBand(room: 700, wasShown: false))
        // Shown, and the room drops a little: stays until 360.
        XCTAssertTrue(ChatPrivacyRules.showsBand(room: 380, wasShown: true))
        XCTAssertFalse(ChatPrivacyRules.showsBand(room: 340, wasShown: true))
        // Hidden, and the room comes back a little: stays hidden until 420.
        XCTAssertFalse(ChatPrivacyRules.showsBand(room: 380, wasShown: false))
        XCTAssertFalse(ChatPrivacyRules.showsBand(room: 410, wasShown: false))
        XCTAssertTrue(ChatPrivacyRules.showsBand(room: 430, wasShown: false))
    }

    func testTheHeaderScrollsOnlyWhenTheRoomIsTiny() {
        XCTAssertFalse(ChatPrivacyRules.headerScrolls(room: 0))
        XCTAssertFalse(ChatPrivacyRules.headerScrolls(room: 500))
        XCTAssertTrue(ChatPrivacyRules.headerScrolls(room: 180))
    }

    func testTheHeaderSwapHasAGapSoItDoesNotFlip() {
        // Pinned: goes into the scroll only below 300.
        XCTAssertFalse(ChatPrivacyRules.headerScrolls(room: 320, wasScrolling: false))
        XCTAssertTrue(ChatPrivacyRules.headerScrolls(room: 290, wasScrolling: false))
        // Scrolling: pinned again only from 340.
        XCTAssertTrue(ChatPrivacyRules.headerScrolls(room: 320, wasScrolling: true))
        XCTAssertFalse(ChatPrivacyRules.headerScrolls(room: 340, wasScrolling: true))
        // Not measured yet: pinned.
        XCTAssertFalse(ChatPrivacyRules.headerScrolls(room: 0, wasScrolling: true))
    }

    func testOnlyADockedRealKeyboardCounts() {
        let window = CGRect(x: 0, y: 0, width: 393, height: 852)
        // Docked, 336 high.
        XCTAssertEqual(KeyboardRules.dockedHeight(frame: CGRect(x: 0, y: 516, width: 393, height: 336), window: window), 336)
        // Sliding away below the window: nothing.
        XCTAssertEqual(KeyboardRules.dockedHeight(frame: CGRect(x: 0, y: 852, width: 393, height: 336), window: window), 0)
        // A floating iPad keyboard: narrow, off the foot.
        XCTAssertEqual(KeyboardRules.dockedHeight(frame: CGRect(x: 100, y: 400, width: 300, height: 260), window: window), 0)
        // A hardware keyboard's shortcut bar.
        XCTAssertEqual(KeyboardRules.dockedHeight(frame: CGRect(x: 0, y: 802, width: 393, height: 50), window: window), 0)
    }
}
