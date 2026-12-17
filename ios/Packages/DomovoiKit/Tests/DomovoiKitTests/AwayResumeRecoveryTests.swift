import Foundation
import XCTest
@testable import DomovoiKit

/// Away chat when the connection drops after the house stored a message: the
/// phone asks for the reply again, and when the house says "not running" (the
/// reply already finished) it reads the stored rows, so the reply is on
/// screen and no empty bubble is left.
@MainActor
final class AwayResumeRecoveryTests: XCTestCase {

    final class Link: ChatAwayLink, @unchecked Sendable {
        let lock = NSLock()
        var calls: [String] = []
        var histories: [String]
        var sendEvents: [ServerEvent] = []
        var resumeError: (any Error)?
        var resumeEvents: [ServerEvent]?
        private var reads = 0

        init(histories: [String]) { self.histories = histories }

        private func note(_ s: String) { lock.lock(); calls.append(s); lock.unlock() }
        var seen: [String] { lock.lock(); defer { lock.unlock() }; return calls }

        private func nextHistory() -> String {
            lock.lock(); defer { lock.unlock() }
            let body = histories[min(reads, histories.count - 1)]
            reads += 1
            return body
        }

        func threads(archived: Bool) async throws -> ChatThreadList {
            try DomovoiClient.decode(Data(#"{"threads":[]}"#.utf8), as: ChatThreadList.self)
        }
        func messages(_ chatID: Int64) async throws -> ChatMessageList {
            note("history \(chatID)")
            let body = nextHistory()
            return try DomovoiClient.decode(Data(body.utf8), as: ChatMessageList.self)
        }
        func send(chatID: Int64?, clientID: String, text: String, picture: AwayPicture?) async throws -> AwaySendStart {
            note("send")
            let events = sendEvents
            return AwaySendStart(chatID: chatID ?? 7, messageID: 10, events: AsyncThrowingStream { c in
                for e in events { c.yield(e) }
                c.finish()
            })
        }
        func resume(_ chatID: Int64) async throws -> AsyncThrowingStream<ServerEvent, Error>? {
            note("resume \(chatID)")
            if let resumeError { throw resumeError }
            guard let resumeEvents else { return nil }
            return AsyncThrowingStream { c in
                for e in resumeEvents { c.yield(e) }
                c.finish()
            }
        }
        func cancel(_ chatID: Int64) async throws -> Bool { true }
        func lookup(chatID: Int64, messageID: Int64, decision: String) async throws -> AwaySendStart {
            throw AwayErr(code: "not_found")
        }
    }

    private let asked = #"{"thread":{"id":7,"title":"t"},"messages":[{"id":1,"role":"user","content":"hi"}]}"#
    private let answered = #"{"thread":{"id":7,"title":"t"},"messages":[{"id":1,"role":"user","content":"hi"},{"id":2,"role":"assistant","content":"the stored reply"}]}"#

    private func model() -> ChatModel {
        let store = InMemoryShellStore(serverURL: "http://192.168.1.20:6369", token: "household-abc")
        let container = AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(),
                                     clock: { 0 }, configuration: StubURLProtocol.session(timeout: 1))
        return ChatModel(in: container, deviceID: "ios-1", pins: ChatPinBook(place: SavedStateBox()))
    }

    private func opened(_ link: Link) async -> ChatModel {
        let m = model()
        m.useAway(link)
        m.open(thread: 7, title: "t")
        _ = await awayEventually { !m.transcript.messages.isEmpty && !m.sending }
        return m
    }

    /// 1. The stream ends with no `done` and the house says "not running":
    /// the stored reply is read and shown.
    func testAFinishedReplyAfterTheDropIsReadFromTheHistory() async {
        let link = Link(histories: [asked, asked, answered])
        link.sendEvents = [ServerEvent(name: "delta", data: #"{"type":"delta","text":"the sto"}"#)]
        let m = await opened(link)
        m.send("hi")
        let shown = await awayEventually { m.transcript.messages.last?.content == "the stored reply" && !m.sending }
        XCTAssertTrue(shown, "\(m.transcript.messages.map(\.content))")
        XCTAssertTrue(link.seen.contains("resume 7"))
        XCTAssertFalse(m.transcript.messages.contains { $0.role == "assistant" && $0.content.isEmpty })
    }

    /// 2. A refusal on the resume keeps the stored rows and says why.
    func testARefusedResumeKeepsTheRowsAndSaysWhy() async {
        let link = Link(histories: [asked, asked, answered])
        link.sendEvents = [ServerEvent(name: "delta", data: #"{"type":"delta","text":"x"}"#)]
        link.resumeError = AwayErr(code: "busy", detail: "")
        let m = await opened(link)
        m.send("hi")
        let shown = await awayEventually { m.transcript.messages.last?.content == "the stored reply" && !m.sending }
        XCTAssertTrue(shown)
        XCTAssertEqual(m.toast, awayFailureLine(AwayErr(code: "busy")))
        XCTAssertEqual(m.transcript.messages.count, 2)
    }

    /// 3. A `done` with no message and no deltas leaves no empty bubble.
    func testADoneWithNothingInItLeavesNoEmptyBubble() async {
        let link = Link(histories: [asked, asked, answered])
        link.sendEvents = [ServerEvent(name: "done", data: "{}")]
        let m = await opened(link)
        m.send("hi")
        let shown = await awayEventually { m.transcript.messages.last?.content == "the stored reply" && !m.sending }
        XCTAssertTrue(shown, "\(m.transcript.messages.map(\.content))")
    }

    /// 4. Opening a chat whose rows end on the person's turn, while the reply
    /// finishes between the read and the resume: the rows are read again.
    func testOpenReadsAgainWhenTheReplyFinishedBetweenHistoryAndResume() async {
        let link = Link(histories: [asked, answered])
        let m = model()
        m.useAway(link)
        m.open(thread: 7, title: "t")
        let shown = await awayEventually { m.transcript.messages.last?.content == "the stored reply" }
        XCTAssertTrue(shown, "\(m.transcript.messages.map(\.content))")
        XCTAssertEqual(link.seen.filter { $0 == "history 7" }.count, 2)
    }

    /// Opening a chat whose last row is already a reply does not read twice.
    func testOpenDoesNotReadAgainWhenTheReplyIsThere() async {
        let link = Link(histories: [answered])
        let m = model()
        m.useAway(link)
        m.open(thread: 7, title: "t")
        _ = await awayEventually { link.seen.contains("resume 7") }
        try? await Task.sleep(for: .milliseconds(100))
        XCTAssertEqual(link.seen.filter { $0 == "history 7" }.count, 1)
    }

    /// 5. A history read does not wipe a live reply.
    func testAHistoryReadDuringALiveStreamLeavesTheLiveBubble() {
        var t = ChatTranscript()
        t.load([], thisDeviceID: nil)
        XCTAssertTrue(t.beginResume())
        XCTAssertFalse(t.load([], thisDeviceID: nil))
        XCTAssertNotNil(t.live)
    }

    /// A thread list that worked is an answer: the header's old "turned off"
    /// failure follows it (``AwayChatController/linkAnswered()``).
    func testAThreadListThatWorkedCountsAsTheHouseAnswering() async {
        let link = Link(histories: [answered])
        let m = model()
        var told: [Bool] = []
        m.awayAnswered = { error in told.append(error == nil) }
        m.useAway(link)
        let heard = await awayEventually { told.contains(true) }
        XCTAssertTrue(heard, "a list read that worked must clear a stale away-off line")
    }

    /// The scroll follows a new message even when its words equal the last
    /// one's, and a different thread's rows, not only a longer last reply.
    func testTheFollowKeyMovesOnEveryNewRow() {
        var t = ChatTranscript()
        t.load([], thisDeviceID: nil)
        let empty = t.followKey
        _ = t.beginSend(content: "ok", atISO: "2026-01-01T00:00:00Z")
        let first = t.followKey
        XCTAssertNotEqual(empty, first)
        t.finishStream(atISO: "2026-01-01T00:00:01Z")
        _ = t.beginSend(content: "ok", atISO: "2026-01-01T00:00:02Z")
        XCTAssertNotEqual(first, t.followKey)
    }
}
