import Foundation
import XCTest
@testable import DomovoiKit

/// R8M follow-up: away chat looks again by itself when the network comes back,
/// the app becomes active or the screen appears (F1, F2).
@MainActor
final class AwayRecheckTests: XCTestCase {

    // MARK: the decision, with a clock handed in

    func testHealthyAsksNothing() {
        var r = AwayRecheck()
        XCTAssertEqual(r.decide(.init(), now: 0), .healthy)
        XCTAssertEqual(r.decide(.init(), now: 1), .healthy)
        // Healthy never spends the slot.
        XCTAssertEqual(r.decide(.init(headerFailed: true), now: 2), .run(.readList))
    }

    func testABurstIsOneRequestAndTheNextIsAfterTheSpacing() {
        var r = AwayRecheck()
        let need = AwayRecheck.Need(headerFailed: true)
        XCTAssertEqual(AwayRecheck.spacing, 30)
        XCTAssertEqual(r.decide(need, now: 100), .run(.readList))
        for t in stride(from: 100.5, through: 129.9, by: 3) { XCTAssertEqual(r.decide(need, now: t), .spacing) }
        XCTAssertEqual(r.decide(need, now: 130), .run(.readList))
    }

    func testAClockSetBackDoesNotBlockForever() {
        var r = AwayRecheck()
        let need = AwayRecheck.Need(headerFailed: true)
        XCTAssertEqual(r.decide(need, now: 1000), .run(.readList))
        XCTAssertEqual(r.decide(need, now: 10), .run(.readList))
    }

    func testPriorityIsPendingSendThenLostReplyThenTheList() {
        var r = AwayRecheck()
        XCTAssertEqual(r.decide(.init(pendingSend: true, replyDropped: true, headerFailed: true), now: 0), .run(.retryPending))
        XCTAssertEqual(r.decide(.init(replyDropped: true, headerFailed: true), now: 100), .run(.askForReply))
        XCTAssertEqual(r.decide(.init(headerFailed: true), now: 200), .run(.readList))
    }

    func testPathReturnIsAnUnusablePathBecomingUsable() {
        var p = AwayPathReturn()
        XCTAssertFalse(p.update(satisfied: true), "the first update only records")
        XCTAssertFalse(p.update(satisfied: true))
        XCTAssertFalse(p.update(satisfied: false))
        XCTAssertTrue(p.update(satisfied: true))
        XCTAssertFalse(p.update(satisfied: true))
        var q = AwayPathReturn()
        XCTAssertFalse(q.update(satisfied: false))
        XCTAssertTrue(q.update(satisfied: true), "started offline, came online")
    }

    // MARK: the model

    final class Clock: @unchecked Sendable {
        private let lock = NSLock()
        private var value: Int64 = 5_000_000
        var ms: Int64 { lock.lock(); defer { lock.unlock() }; return value }
        func advance(seconds: Double) { lock.lock(); value += Int64(seconds * 1000); lock.unlock() }
    }

    final class Answers: @unchecked Sendable {
        var healthy = 0
        var failed = 0
    }

    /// A house that counts what it is asked.
    final class CountingLink: ChatAwayLink, @unchecked Sendable {
        private let lock = NSLock()
        private var _lists = 0, _histories = 0, _resumes = 0
        private var _ids: [String] = []
        private var _delivered: [String] = []
        var up = true
        var listError: (any Error)?
        var streamBreaks = false
        var resumeError: (any Error)?
        var lists: Int { lock.lock(); defer { lock.unlock() }; return _lists }
        var histories: Int { lock.lock(); defer { lock.unlock() }; return _histories }
        var resumes: Int { lock.lock(); defer { lock.unlock() }; return _resumes }
        var ids: [String] { lock.lock(); defer { lock.unlock() }; return _ids }
        var delivered: [String] { lock.lock(); defer { lock.unlock() }; return _delivered }

        func threads(archived: Bool) async throws -> ChatThreadList {
            if !archived { lock.withLock { _lists += 1 } }
            if let listError { throw listError }
            return ChatThreadList()
        }
        func messages(_ chatID: Int64) async throws -> ChatMessageList {
            lock.withLock { _histories += 1 }
            return try DomovoiClient.decode(Data(#"{"messages":[]}"#.utf8), as: ChatMessageList.self)
        }
        func send(chatID: Int64?, clientID: String, text: String, picture: AwayPicture?) async throws -> AwaySendStart {
            let isUp = up
            lock.withLock { _ids.append(clientID); if isUp { _delivered.append(text) } }
            if !isUp { throw AwayTransportError.unreachable("down") }
            let breaks = streamBreaks
            return AwaySendStart(chatID: chatID ?? 5, messageID: 1, events: AsyncThrowingStream { c in
                if breaks { c.finish(throwing: AwayClosed.lost) } else {
                    c.yield(ServerEvent(name: "done", data: #"{"id":2,"role":"assistant","content":"ok"}"#))
                    c.finish()
                }
            })
        }
        func resume(_ chatID: Int64) async throws -> AsyncThrowingStream<ServerEvent, Error>? {
            lock.withLock { _resumes += 1 }
            if let resumeError { throw resumeError }
            return nil
        }
        func cancel(_ chatID: Int64) async throws -> Bool { true }
        func lookup(chatID: Int64, messageID: Int64, decision: String) async throws -> AwaySendStart {
            throw AwayErr(code: "not_found")
        }
    }

    private func model(_ link: any ChatAwayLink, _ clock: Clock, waits: AwayRetryTests.ManualWaits? = nil,
                       answers: Answers? = nil) -> ChatModel {
        let store = InMemoryShellStore(serverURL: "http://192.168.1.20:6369", token: "household-abc")
        let container = AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(),
                                     clock: { 0 }, configuration: StubURLProtocol.session(timeout: 1))
        let m = ChatModel(in: container, deviceID: "ios-1", pins: ChatPinBook(place: SavedStateBox()),
                          wait: waits?.sleeper ?? { @Sendable _ in }, nowMs: { clock.ms })
        m.awayJitter = { 1 }
        if let answers {
            m.awayAnswered = { error in if error == nil { answers.healthy += 1 } else { answers.failed += 1 } }
        }
        m.useAway(link)
        return m
    }

    private func settled(_ link: CountingLink) async -> Int {
        try? await Task.sleep(for: .milliseconds(150))
        return link.lists
    }

    /// F2: a failure line in the header and the screen appears: one list read.
    func testAFailedHeaderMakesExactlyOneListRead() async {
        let link = CountingLink()
        let m = model(link, Clock())
        let base = await settled(link)
        m.awayTrigger(.appeared, headerFailed: true)
        let read = await awayEventually { link.lists == base + 1 }
        XCTAssertTrue(read)
        try? await Task.sleep(for: .milliseconds(100))
        XCTAssertEqual(link.lists, base + 1)
    }

    func testAHealthyHeaderMakesNoRead() async {
        let link = CountingLink()
        let m = model(link, Clock())
        let base = await settled(link)
        for t in [AwayRecheck.Trigger.appeared, .activation, .pathReturn] { m.awayTrigger(t, headerFailed: false) }
        let after = await settled(link)
        XCTAssertEqual(after, base)
        XCTAssertEqual(link.ids.count, 0, "and nothing is ever sent")
    }

    func testABurstOfTriggersIsOneReadAndTheNextWaitsForTheSpacing() async {
        let link = CountingLink()
        let clock = Clock()
        let m = model(link, clock)
        let base = await settled(link)
        for t in [AwayRecheck.Trigger.pathReturn, .activation, .appeared, .pathReturn, .activation] {
            m.awayTrigger(t, headerFailed: true)
        }
        let one = await settled(link)
        XCTAssertEqual(one, base + 1)
        clock.advance(seconds: 31)
        m.awayTrigger(.pathReturn, headerFailed: true)
        let two = await settled(link)
        XCTAssertEqual(two, base + 2)
    }

    /// Conditions 3 and 5: a failed check schedules nothing and clears nothing;
    /// the house's answer is what clears the line.
    func testAFailedCheckClearsNothingAndSchedulesNothingAndASuccessClears() async {
        let link = CountingLink()
        let clock = Clock()
        let answers = Answers()
        let m = model(link, clock, answers: answers)
        _ = await settled(link)
        let healthyBefore = answers.healthy
        link.listError = AwayTransportError.unreachable("down")
        let base = link.lists
        m.awayTrigger(.activation, headerFailed: true)
        let once = await settled(link)
        XCTAssertEqual(once, base + 1)
        XCTAssertEqual(answers.healthy, healthyBefore, "a failed read never tells the header it is fine")
        try? await Task.sleep(for: .milliseconds(300))
        XCTAssertEqual(link.lists, base + 1, "and nothing tries again by itself")
        link.listError = nil
        clock.advance(seconds: 31)
        m.awayTrigger(.activation, headerFailed: true)
        let cleared = await awayEventually { answers.healthy == healthyBefore + 1 }
        XCTAssertTrue(cleared, "the house answered over the link: the line may go")
    }

    /// F1: the network returns while a message waits between tries: it goes
    /// now, with the same client id, instead of after the held wait.
    func testPathReturnSendsThePendingMessageAgainWithTheSameId() async {
        let link = CountingLink()
        link.up = false
        let waits = AwayRetryTests.ManualWaits()
        let m = model(link, Clock(), waits: waits)
        m.open(thread: 5, title: "t")
        XCTAssertTrue(m.send("lights"))
        _ = await awayEventually { waits.pending == 1 }
        XCTAssertEqual(link.ids.count, 1)
        link.up = true
        m.awayTrigger(.pathReturn, headerFailed: true)
        let landed = await awayEventually { link.delivered == ["lights"] && !m.sending }
        XCTAssertTrue(landed, "woken by the network, not by the held wait")
        XCTAssertEqual(Set(link.ids).count, 1, "one client id: the house stores it once")
        XCTAssertEqual(link.ids.count, 2)
    }

    /// Condition 1: a message taken back is not sent by any trigger.
    func testATakenBackMessageIsNeverSentByATrigger() async {
        let link = CountingLink()
        link.up = false
        let waits = AwayRetryTests.ManualWaits()
        let clock = Clock()
        let m = model(link, clock, waits: waits)
        m.open(thread: 5, title: "t")
        XCTAssertTrue(m.send("lights"))
        _ = await awayEventually { waits.pending == 1 }
        guard let msg = m.transcript.messages.first(where: { $0.content == "lights" }) else { return XCTFail("gone") }
        XCTAssertTrue(m.deleteWaiting(msg))
        link.up = true
        for t in [AwayRecheck.Trigger.pathReturn, .activation, .appeared] {
            clock.advance(seconds: 31)
            m.awayTrigger(t, headerFailed: true)
        }
        try? await Task.sleep(for: .milliseconds(200))
        XCTAssertEqual(link.ids.count, 1, "only the first try, before it was taken back")
        XCTAssertTrue(link.delivered.isEmpty)
    }

    /// Condition 1: "Not sent" (past the window) stays unsent through triggers.
    func testNotSentStaysNotSentThroughTriggers() async {
        let link = CountingLink()
        link.up = false
        let waits = AwayRetryTests.ManualWaits()
        let clock = Clock()
        let m = model(link, clock, waits: waits)
        m.open(thread: 5, title: "t")
        XCTAssertTrue(m.send("lights"))
        waits.releaseAll()
        let failed = await awayEventually { m.transcript.messages.contains { $0.notSent != nil } }
        XCTAssertTrue(failed, "ran out of its window")
        let tries = link.ids.count
        link.up = true
        for t in [AwayRecheck.Trigger.pathReturn, .activation] {
            clock.advance(seconds: 31)
            m.awayTrigger(t, headerFailed: true)
        }
        try? await Task.sleep(for: .milliseconds(200))
        XCTAssertEqual(link.ids.count, tries)
        XCTAssertTrue(link.delivered.isEmpty)
    }

    /// F1: a reply cut off mid-way is asked for (history, then the stream),
    /// and the message is not sent again.
    func testPathReturnAsksForALostReplyAndNeverSendsAgain() async {
        let link = CountingLink()
        link.streamBreaks = true
        link.resumeError = AwayTransportError.unreachable("down")
        let m = model(link, Clock())
        m.open(thread: 5, title: "t")
        _ = await awayEventually { link.histories >= 1 }
        XCTAssertTrue(m.send("lights"))
        _ = await awayEventually { !m.sending && link.delivered == ["lights"] }
        try? await Task.sleep(for: .milliseconds(150))
        let sends = link.ids.count
        let resumes = link.resumes
        let histories = link.histories
        link.streamBreaks = false
        link.resumeError = nil
        m.awayTrigger(.pathReturn, headerFailed: false)
        let asked = await awayEventually { link.resumes == resumes + 1 && link.histories == histories + 1 }
        XCTAssertTrue(asked, "history and stream asked for")
        XCTAssertEqual(link.ids.count, sends, "never sent again")
        // And a second trigger inside the spacing asks nothing more.
        m.awayTrigger(.activation, headerFailed: true)
        try? await Task.sleep(for: .milliseconds(150))
        XCTAssertEqual(link.resumes, resumes + 1)
    }
}
