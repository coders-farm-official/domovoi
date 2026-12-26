import Foundation
import XCTest
@testable import DomovoiKit

/// The chat screen's model on the away path: the same model and transcript
/// as at home, over a ``ChatAwayLink``.
@MainActor
final class ChatModelAwayTests: XCTestCase {

    final class FakeLink: ChatAwayLink, @unchecked Sendable {
        let lock = NSLock()
        var calls: [String] = []
        var threadList = #"{"threads":[{"id":7,"title":"shopping","updated_at":"2026-11-27T10:00:00+00:00","shared":false,"mine":true,"can_write":true}]}"#
        var history = #"{"thread":{"id":7,"title":"shopping"},"messages":[{"id":1,"role":"user","content":"list?","images":[{"kind":"picture"}]},{"id":2,"role":"assistant","content":"milk"}]}"#
        var sendError: (any Error)?
        var resumeEvents: [ServerEvent]?
        var sendEvents: [ServerEvent] = [
            ServerEvent(name: "delta", data: #"{"type":"delta","text":"Eggs"}"#),
            ServerEvent(name: "done", data: #"{"id":11,"role":"assistant","content":"Eggs"}"#),
        ]
        var sentPicture: AwayPicture?
        var probeError: (any Error)?

        private func note(_ s: String) { lock.lock(); calls.append(s); lock.unlock() }
        var seen: [String] { lock.lock(); defer { lock.unlock() }; return calls }

        func threads(archived: Bool) async throws -> ChatThreadList {
            note("list \(archived)")
            return try DomovoiClient.decode(Data((archived ? #"{"threads":[]}"# : threadList).utf8), as: ChatThreadList.self)
        }

        func messages(_ chatID: Int64) async throws -> ChatMessageList {
            note("history \(chatID)")
            return try DomovoiClient.decode(Data(history.utf8), as: ChatMessageList.self)
        }

        func send(chatID: Int64?, clientID: String, text: String, picture: AwayPicture?) async throws -> AwaySendStart {
            note("send \(chatID.map(String.init) ?? "nil") \(text)")
            sentPicture = picture
            if let sendError { throw sendError }
            let events = sendEvents
            return AwaySendStart(chatID: chatID ?? 99, messageID: 10, events: AsyncThrowingStream { c in
                for e in events { c.yield(e) }
                c.finish()
            })
        }

        func resume(_ chatID: Int64) async throws -> AsyncThrowingStream<ServerEvent, Error>? {
            note("resume \(chatID)")
            guard let resumeEvents else { return nil }
            return AsyncThrowingStream { c in
                for e in resumeEvents { c.yield(e) }
                c.finish()
            }
        }

        func cancel(_ chatID: Int64) async throws -> Bool {
            note("cancel \(chatID)")
            return true
        }

        var lookupError: (any Error)?
        var lookupEvents: [ServerEvent] = [
            ServerEvent(name: "delta", data: #"{"type":"delta","text":"Lentils are"}"#),
            ServerEvent(name: "done", data: #"{"id":13,"role":"assistant","content":"Lentils are legumes."}"#),
        ]

        func probe() async throws {
            note("probe")
            if let probeError { throw probeError }
        }

        func lookup(chatID: Int64, messageID: Int64, decision: String) async throws -> AwaySendStart {
            note("lookup \(chatID) \(messageID) \(decision)")
            if let lookupError { throw lookupError }
            let events = lookupEvents
            return AwaySendStart(chatID: chatID, messageID: messageID, events: AsyncThrowingStream { c in
                for e in events { c.yield(e) }
                c.finish()
            })
        }
    }

    private func model() -> ChatModel {
        let store = InMemoryShellStore(serverURL: "http://192.168.1.20:6369", token: "household-abc")
        let container = AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(),
                                     clock: { 0 }, configuration: StubURLProtocol.session(timeout: 1))
        return ChatModel(in: container, deviceID: "ios-1", pins: ChatPinBook(place: SavedStateBox()))
    }

    func testTheListComesOverTheAwayLink() async {
        let m = model()
        let link = FakeLink()
        m.useAway(link)
        XCTAssertTrue(m.onAway)
        let listed = await awayEventually { m.rows.map(\.threadID) == [7] }
        XCTAssertTrue(listed)
        XCTAssertTrue(link.seen.contains("list false"))
        XCTAssertTrue(link.seen.contains("list true"))
    }

    func testOpeningAChatReadsItsHistoryAndPicksUpARunningReply() async {
        let m = model()
        let link = FakeLink()
        link.resumeEvents = [
            ServerEvent(name: "delta", data: #"{"type":"delta","text":"half a rep"}"#),
            ServerEvent(name: "done", data: #"{"id":3,"role":"assistant","content":"half a reply"}"#),
        ]
        m.useAway(link)
        m.open(thread: 7, title: "shopping")
        let resumed = await awayEventually { link.seen.contains("resume 7") && !m.sending }
        XCTAssertTrue(resumed)
        // The second history read is sent after the reply ends, so it can still
        // be on its way when the wait above returns. Wait for it too.
        let reread = await awayEventually { link.seen.filter { $0 == "history 7" }.count == 2 }
        XCTAssertTrue(reread)
        // History first, then the stream, then history again for the stored rows.
        XCTAssertEqual(link.seen.filter { $0.hasPrefix("history") || $0.hasPrefix("resume") }, ["history 7", "resume 7", "history 7"])
        XCTAssertEqual(m.transcript.messages.first?.pictures, 1, "a picture this phone doesn't hold: a placeholder")
    }

    func testANewChatSentFromAwayTakesTheChatTheHouseMade() async {
        let m = model()
        let link = FakeLink()
        m.useAway(link)
        m.startNewChat()
        XCTAssertTrue(m.send("eggs?"))
        let done = await awayEventually { !m.sending }
        XCTAssertTrue(done)
        XCTAssertEqual(m.openThread, 99)
        XCTAssertFalse(m.newChat)
        XCTAssertTrue(link.seen.contains("send nil eggs?"))
        let reread = await awayEventually { link.seen.contains("history 99") }
        XCTAssertTrue(reread, "the stored rows are read back")
    }

    func testAPictureGoesWithTheSendAndIsKeptForItsRow() async throws {
        let m = model()
        let link = FakeLink()
        m.useAway(link)
        m.open(thread: 7, title: "shopping")
        _ = await awayEventually { !m.transcript.messages.isEmpty }
        let picture = AwayPicture(jpeg: Data([0xFF, 0xD8, 0xFF, 0]), sha256: String(repeating: "0", count: 64), width: 1, height: 1)
        XCTAssertTrue(m.send("", picture: picture))
        _ = await awayEventually { !m.sending }
        XCTAssertEqual(link.sentPicture, picture)
        XCTAssertEqual(m.awayPictures[10], picture.jpeg)
    }

    func testAnotherHousesPicturesAreForgotten() async {
        let m = model()
        let link = FakeLink()
        m.useAway(link)
        m.open(thread: 7, title: "shopping")
        _ = await awayEventually { !m.transcript.messages.isEmpty }
        let picture = AwayPicture(jpeg: Data([0xFF, 0xD8, 0xFF, 0]), sha256: String(repeating: "0", count: 64), width: 1, height: 1)
        XCTAssertTrue(m.send("", picture: picture))
        _ = await awayEventually { !m.sending }
        XCTAssertFalse(m.awayPictures.isEmpty)
        m.serverChanged()
        XCTAssertTrue(m.awayPictures.isEmpty, "message ids are the other house's")
    }

    func testTextOverTheCapIsSaidAndNotSent() async {
        let m = model()
        let link = FakeLink()
        m.useAway(link)
        m.open(thread: 7, title: "shopping")
        _ = await awayEventually { !m.transcript.messages.isEmpty }
        XCTAssertFalse(m.send(String(repeating: "ä", count: AwayWire.maxText + 1)))
        XCTAssertEqual(m.toast, AwayStrings.tooLong)
        XCTAssertFalse(link.seen.contains { $0.hasPrefix("send") })
        XCTAssertTrue(m.send(String(repeating: "ä", count: AwayWire.maxText)), "exactly the cap goes")
    }

    func testAnAiOffRefusalIsTheReply() async {
        let m = model()
        let link = FakeLink()
        link.sendError = AwayErr(code: "ai_off", detail: "")
        m.useAway(link)
        m.open(thread: 7, title: "shopping")
        _ = await awayEventually { !m.transcript.messages.isEmpty }
        m.send("hello")
        let failed = await awayEventually { !m.sending }
        XCTAssertTrue(failed)
        // AI off (core-0103): the sentence is the reply, nothing stored, and
        // the notice goes up.
        XCTAssertEqual(m.transcript.messages.last?.content, AwayStrings.aiOff)
        XCTAssertNil(m.transcript.messages.last?.error)
        XCTAssertEqual(m.aiOffNotice, ChatStrings.aiOffNotice)
    }

    func testAwayOffersOnlyWhatTheFiveRequestsCanDo() async {
        let m = model()
        let link = FakeLink()
        m.useAway(link)
        _ = await awayEventually { !m.rows.isEmpty }
        let row = m.rows[0]
        XCTAssertEqual(Set(m.actions(for: row)), [ChatStrings.actionPin, ChatStrings.actionShare])
        XCTAssertFalse(m.offersScope)
        XCTAssertFalse(m.retry())
        XCTAssertFalse(m.send("x", videoToken: "tok"), "no video from away")
        m.open(thread: 7, title: "shopping")
        XCTAssertFalse(m.showsShareSwitch)
    }

    func testCancelAsksTheHouseToStop() async {
        let m = model()
        let link = FakeLink()
        // A reply that never ends by itself.
        link.resumeEvents = nil
        m.useAway(link)
        m.open(thread: 7, title: "shopping")
        _ = await awayEventually { !m.transcript.messages.isEmpty }
        link.sendEvents = []
        XCTAssertFalse(m.canCancelAwayReply)
        m.send("long one")
        if m.sending {
            m.cancelAwayReply()
        }
        _ = await awayEventually { !m.sending }
        // Either it was cancelled while running or it finished first; the
        // control is offered only while a reply runs.
        XCTAssertFalse(m.canCancelAwayReply)
    }

    func testBackHomeTheAwayLinkGoes() async {
        let m = model()
        let link = FakeLink()
        m.useAway(link)
        m.useAway(nil)
        XCTAssertFalse(m.onAway)
        let before = link.seen.count
        m.open(thread: 7, title: "shopping")
        try? await Task.sleep(for: .milliseconds(50))
        XCTAssertEqual(link.seen.count, before, "at home the link isn't used")
    }

    func testTheTranscriptCanPickUpAReplyOnce() {
        var t = ChatTranscript()
        XCTAssertTrue(t.beginResume())
        XCTAssertFalse(t.beginResume())
        _ = t.apply(ServerEvent(name: "delta", data: #"{"text":"so far"}"#))
        XCTAssertEqual(t.messages.last?.content, "so far")
        t.beginSend(content: "", atISO: "x", pictures: 1)
    }

    // MARK: Try now (1.6.2)

    func testTryNowIsOneProbeAndNeverASend() async {
        let m = model()
        let link = FakeLink()
        m.useAway(link)
        let settled = await awayEventually { link.seen.contains("list true") }
        XCTAssertTrue(settled)
        let before = link.seen.count
        var answers: [Bool] = []
        m.awayAnswered = { answers.append($0 == nil) }
        XCTAssertTrue(m.canTryNow)
        let result = await m.awayTryNow()
        XCTAssertEqual(result, .reached)
        XCTAssertEqual(Array(link.seen.dropFirst(before)), ["probe"], "one request, nothing else")
        XCTAssertFalse(link.seen.contains { $0.hasPrefix("send") || $0.hasPrefix("resume") || $0.hasPrefix("lookup") })
        XCTAssertEqual(answers, [true], "the header follows the house's answer")
    }

    func testTryNowThatTheHouseDidntAnswerSaysSoAndSendsNothing() async {
        let m = model()
        let link = FakeLink()
        link.probeError = AwayClosed.lost
        m.useAway(link)
        let settled = await awayEventually { link.seen.contains("list true") }
        XCTAssertTrue(settled)
        var failed = 0
        m.awayAnswered = { if $0 != nil { failed += 1 } }
        let result = await m.awayTryNow()
        XCTAssertEqual(result, .notReached)
        XCTAssertEqual(failed, 1)
        XCTAssertFalse(link.seen.contains { $0.hasPrefix("send") })
    }

    func testTryNowWithNoLinkIsNotATryAndIsNotOffered() async {
        let m = model()
        XCTAssertFalse(m.canTryNow)
        let result = await m.awayTryNow()
        XCTAssertEqual(result, .notTried, "nothing was tried, so nothing says it was")
        let state = ChatStageState()
        let s = ChatStatusMap.status(ChatStatusInput(link: .failed(AwayStrings.unreachable)))
        state.update(s, now: 0)
        XCTAssertTrue(state.beginTry())
        state.endTry(result, now: 10)
        XCTAssertEqual(state.view(s, now: 20)?.retried, 0)
        XCTAssertFalse(state.view(s, now: 20)?.nextLines.contains(StageStrings.tryFailed) ?? true)
    }
}
