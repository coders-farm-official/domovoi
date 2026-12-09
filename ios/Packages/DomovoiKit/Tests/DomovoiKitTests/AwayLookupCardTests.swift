import Foundation
import XCTest
@testable import DomovoiKit

/// Away chat's lookup card (1.6.0): `chat.lookup` on the wire, the
/// `lookup_cards` flag, and the card's answers and refusals in the chat.
@MainActor
final class AwayLookupCardTests: XCTestCase {

    typealias FakeLink = ChatModelAwayTests.FakeLink

    private static let cardHistory = #"""
    {"thread":{"id":7,"title":"lentils"},"lookup_cards":true,"messages":[
     {"id":1,"role":"user","content":"what are lentils?"},
     {"id":2,"role":"assistant","content":"May I look this up online? “lentils” goes to Wikipedia.",
      "stats":{"model_role":"lookup","lookup_card":{"id":"ab","kind":"search","query":"lentils",
               "destination":"Wikipedia","state":"pending"}}}]}
    """#

    private func model() -> ChatModel {
        let store = InMemoryShellStore(serverURL: "http://192.168.1.20:6369", token: "household-abc")
        let container = AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(),
                                     clock: { 0 }, configuration: StubURLProtocol.session(timeout: 1))
        return ChatModel(in: container, deviceID: "ios-1", pins: ChatPinBook(place: SavedStateBox()))
    }

    private func openCard(_ link: FakeLink) async -> ChatModel {
        let m = model()
        m.useAway(link)
        m.open(thread: 7, title: "lentils")
        _ = await awayEventually { m.transcript.messages.count == 2 }
        return m
    }

    private func card(_ m: ChatModel) -> ChatLiveMessage { m.transcript.messages[1] }

    // MARK: the wire

    func testTheRequestCarriesOnlyItsOwnKeys() throws {
        let r = AwayRequest.lookup(chatID: 7, messageID: 12, decision: "chat")
        XCTAssertEqual(r.op, "chat.lookup")
        XCTAssertTrue(r.runsReply, "a lookup answer counts as a send")
        XCTAssertFalse(r.isSend)
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: try r.json()) as? [String: Any])
        XCTAssertEqual(Set(body.keys), ["op", "chat_id", "message_id", "decision"])
        XCTAssertEqual(body["decision"] as? String, "chat")
        XCTAssertEqual((body["message_id"] as? NSNumber)?.int64Value, 12)
    }

    func testABadLookupNeverLeaves() {
        XCTAssertThrowsError(try AwayRequest.lookup(chatID: 7, messageID: 12, decision: "always").json())
        XCTAssertThrowsError(try AwayRequest.lookup(chatID: 0, messageID: 12, decision: "once").json())
        XCTAssertThrowsError(try AwayRequest.lookup(chatID: 7, messageID: 0, decision: "no").json())
        for d in ["once", "chat", "no"] {
            XCTAssertNoThrow(try AwayRequest.lookup(chatID: 7, messageID: 12, decision: d).json())
        }
    }

    func testEventsFollowALookupAsASend() {
        XCTAssertTrue(AwayConnection.eventsFollow(.lookup(chatID: 7, messageID: 2, decision: "once"), [:]))
    }

    func testTheFlagAndTheCardDecode() throws {
        let list = try DomovoiClient.decode(Data(Self.cardHistory.utf8), as: ChatMessageList.self)
        XCTAssertTrue(list.lookupCards)
        let stats = try XCTUnwrap(list.messages[1].stats)
        XCTAssertTrue(stats.hasLookupCard)
        XCTAssertEqual(stats.lookupCard?.query, "lentils")
        XCTAssertEqual(stats.lookupCard?.destination, "Wikipedia")
        XCTAssertTrue(stats.lookupCard?.isPending == true)
        let older = try DomovoiClient.decode(Data(#"{"messages":[]}"#.utf8), as: ChatMessageList.self)
        XCTAssertFalse(older.lookupCards, "an older house says nothing: the old line stays")
    }

    // MARK: the chat

    func testAReadOnlyChatSaysWhoCanAnswer() async {
        let link = FakeLink()
        link.history = Self.cardHistory.replacingOccurrences(
            of: #""thread":{"id":7,"title":"lentils"}"#,
            with: #""thread":{"id":7,"title":"lentils","shared":false,"mine":false,"can_write":false}"#)
        let m = await openCard(link)
        _ = await awayEventually { !m.openWritable }
        XCTAssertFalse(m.awayLookupAnswerable(card(m)))
        XCTAssertEqual(m.awayLookupUnanswerable(card(m)), "Only someone who can write in this chat can answer this.")
        XCTAssertFalse(m.decideAwayLookup(card(m), decision: "once"))
    }

    func testAnOlderHouseSaysItWorksAtHome() async {
        let link = FakeLink()
        link.history = Self.cardHistory.replacingOccurrences(of: #""lookup_cards":true,"#, with: "")
        let m = await openCard(link)
        XCTAssertEqual(m.awayLookupUnanswerable(card(m)), "Looking things up online works when you're home.")
        let answerable = FakeLink()
        answerable.history = Self.cardHistory
        let n = await openCard(answerable)
        XCTAssertNil(n.awayLookupUnanswerable(card(n)), "its buttons work")
    }

    func testWithoutTheFlagTheCardHasNoButtons() async {
        let link = FakeLink()
        link.history = Self.cardHistory.replacingOccurrences(of: #""lookup_cards":true,"#, with: "")
        let m = await openCard(link)
        XCTAssertFalse(m.awayLookupCards)
        XCTAssertFalse(m.awayLookupAnswerable(card(m)))
        XCTAssertFalse(m.decideAwayLookup(card(m), decision: "once"))
        XCTAssertFalse(link.seen.contains { $0.hasPrefix("lookup") })
    }

    func testAllowingStreamsTheReplyMarksTheCardAndReadsBack() async {
        let link = FakeLink()
        link.history = Self.cardHistory
        let m = await openCard(link)
        XCTAssertTrue(m.awayLookupCards)
        XCTAssertTrue(m.awayLookupAnswerable(card(m)))
        XCTAssertTrue(m.decideAwayLookup(card(m), decision: "chat"))
        XCTAssertEqual(m.awayLookupCard(card(m))?.state, "allowed_chat", "answered at once")
        XCTAssertFalse(m.awayLookupAnswerable(card(m)))
        XCTAssertFalse(m.canSend, "one reply at a time")
        // What the house holds once the answer is stored.
        link.history = Self.cardHistory
            .replacingOccurrences(of: #""state":"pending""#, with: #""state":"allowed_chat""#)
            .replacingOccurrences(of: "}}}]}", with: #"}}},{"id":13,"role":"assistant","content":"Lentils are legumes."}]}"#)
        let done = await awayEventually { !m.sending }
        XCTAssertTrue(done)
        XCTAssertTrue(link.seen.contains("lookup 7 2 chat"))
        let reread = await awayEventually { link.seen.filter { $0 == "history 7" }.count == 2 }
        XCTAssertTrue(reread, "the stored rows are read back")
        let landed = await awayEventually { m.transcript.messages.count == 3 }
        XCTAssertTrue(landed)
        XCTAssertEqual(m.transcript.messages.last?.content, "Lentils are legumes.")
        XCTAssertEqual(m.awayLookupCard(card(m))?.state, "allowed_chat", "as the house read it back")
        XCTAssertFalse(m.awayLookupAnswerable(card(m)))
    }

    func testAlreadyAnsweredSaysSoAndReadsTheChatAgain() async {
        let link = FakeLink()
        link.history = Self.cardHistory
        link.lookupError = AwayErr(code: "already_answered", detail: "that lookup card was already answered")
        let m = await openCard(link)
        XCTAssertTrue(m.decideAwayLookup(card(m), decision: "once"))
        let said = await awayEventually { m.awayCardLine(for: self.card(m)) != nil }
        XCTAssertTrue(said)
        XCTAssertEqual(m.awayCardLine(for: card(m)), "That was already answered.")
        let reread = await awayEventually { link.seen.filter { $0 == "history 7" }.count == 2 }
        XCTAssertTrue(reread)
        XCTAssertFalse(m.sending)
    }

    func testEachRefusalHasItsPlainLineAndTheCardComesBack() async {
        let cases: [(AwayErr, String)] = [
            (AwayErr(code: "not_found", detail: "there's no lookup card there"), "That question isn't there any more."),
            (AwayErr(code: "busy", detail: "chat 3 is still answering"), AwayStrings.busy),
            (AwayErr(code: "ai_off", detail: ""), AwayStrings.aiOff),
        ]
        for (err, line) in cases {
            let link = FakeLink()
            link.history = Self.cardHistory
            link.lookupError = err
            let m = await openCard(link)
            XCTAssertTrue(m.decideAwayLookup(card(m), decision: "no"), err.code)
            let said = await awayEventually { m.awayCardLine(for: self.card(m)) != nil }
            XCTAssertTrue(said, err.code)
            XCTAssertEqual(m.awayCardLine(for: card(m)), line, err.code)
            XCTAssertTrue(m.awayLookupCard(card(m))?.isPending == true, "\(err.code): not answered after all")
            XCTAssertFalse(m.sending, err.code)
        }
    }

    // MARK: "Remember to X" with no time (1.6.0)

    func testTheRememberOfferGetsYesAndNo() async {
        let link = FakeLink()
        link.history = #"""
        {"thread":{"id":7,"title":"lentils"},"messages":[{"id":1,"role":"user","content":"remember to call mom"},
         {"id":2,"role":"assistant","content":"I'll remember: call mom. Should I remind you at a time?",
          "stats":{"model_role":"action","yes_no":true,"expect_followup":true}}]}
        """#
        let m = await openCard(link)
        XCTAssertTrue(m.offersYesNo(m.transcript.messages[1]))
    }
}

/// `chat.lookup` on the connection itself: its RESP (`{chat_id,
/// message_id}`, with no `user_message` and no `streaming`) is followed by
/// the reply's events, which the request stays open for until `done`.
final class AwayLookupWireTests: XCTestCase {

    private func connect(_ house: FakeAwayHouse) async throws -> AwayConnection {
        let (phone, houseEnd) = AwayPipeEnd.pair()
        await house.serve(houseEnd)
        let c = AwayConnection(stream: phone, phoneKey: .generate(), housePublicKey: house.key.publicKey, version: "1.6.0")
        _ = try await c.open(timeout: 5)
        return c
    }

    private static let reply: @Sendable (PhoneMessage) -> [FakeAwayHouse.Reply] = { m in
        [
            (AwayKind.resp, m.req, #"{"chat_id":7,"message_id":2}"#, false),
            (AwayKind.event, m.req, #"{"type":"delta","text":"Lentils are"}"#, false),
            (AwayKind.event, m.req, #"{"type":"done","message":{"id":13,"role":"assistant","content":"Lentils are legumes."}}"#, false),
        ]
    }

    func testTheRequestStaysOpenForTheRepliesEvents() async throws {
        let house = FakeAwayHouse(answer: Self.reply)
        let c = try await connect(house)
        var answers: [AwayAnswer] = []
        for try await a in try await c.request(.lookup(chatID: 7, messageID: 2, decision: "once")) { answers.append(a) }
        XCTAssertEqual(answers.count, 3, "the RESP, then the delta and the done")
        let sent = await house.received
        XCTAssertEqual(sent.first?.json["op"] as? String, "chat.lookup")
        XCTAssertEqual(sent.first?.json["decision"] as? String, "once")
        let open = await c.openRequests
        XCTAssertEqual(open, 0, "done ends it")
    }

    func testTheClientHandsTheEventsOnAsASendsAre() async throws {
        let house = FakeAwayHouse(answer: Self.reply)
        let c = try await connect(house)
        let (body, events) = try await AwayChatClient.split(try await c.request(.lookup(chatID: 7, messageID: 2, decision: "chat")))
        XCTAssertEqual((try AwayWire.houseObject(body)["message_id"] as? NSNumber)?.int64Value, 2)
        var names: [String] = []
        for try await e in events { names.append(e.name) }
        XCTAssertEqual(names, ["delta", "done"])
    }
}
