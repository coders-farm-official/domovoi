import Foundation
import XCTest
@testable import DomovoiKit

/// R8M: a house that can't be reached yet (its Tor just restarted and has not
/// published the away onion's new descriptor) keeps a message "Sending…" and
/// is tried again for five minutes, in order, with the same client id.
@MainActor
final class AwayRetryTests: XCTestCase {

    /// A sleeper under the test's hand: each wait is held until released, or
    /// returns at once once ``autoRelease`` is on. It never really sleeps.
    final class ManualWaits: @unchecked Sendable {
        private let lock = NSLock()
        private var asked: [Int64] = []
        private var held: [(id: Int, cont: CheckedContinuation<Void, Error>)] = []
        private var next = 0
        private var auto = false
        var millis: [Int64] { lock.lock(); defer { lock.unlock() }; return asked }
        var seconds: Double { Double(millis.reduce(0, +)) / 1000 }
        var pending: Int { lock.lock(); defer { lock.unlock() }; return held.count }
        func releaseAllOnce() {
            lock.lock(); let all = held; held = []; lock.unlock()
            for h in all { h.cont.resume() }
        }
        func releaseAll() {
            lock.lock(); auto = true; let all = held; held = []; lock.unlock()
            for h in all { h.cont.resume() }
        }
        private func register(_ ms: Int64) -> (id: Int, auto: Bool) {
            lock.lock(); defer { lock.unlock() }
            asked.append(ms); next += 1
            return (next, auto)
        }
        /// Hold the wait, unless released meanwhile; true when it should go on at once.
        private func hold(_ id: Int, _ c: CheckedContinuation<Void, Error>) -> Bool {
            lock.lock(); defer { lock.unlock() }
            if auto { return true }
            held.append((id, c))
            return false
        }
        private func drop(_ id: Int) -> CheckedContinuation<Void, Error>? {
            lock.lock(); defer { lock.unlock() }
            let mine = held.first { $0.id == id }
            held.removeAll { $0.id == id }
            return mine?.cont
        }
        var sleeper: @Sendable (Int64) async throws -> Void {
            { [self] ms in
                let (id, auto) = register(ms)
                if auto { await Task.yield(); return }
                try await withTaskCancellationHandler {
                    try await withCheckedThrowingContinuation { (c: CheckedContinuation<Void, Error>) in
                        if hold(id, c) { c.resume() }
                    }
                } onCancel: {
                    drop(id)?.resume(throwing: CancellationError())
                }
            }
        }
    }

    /// A house that is down until ``up`` is set; a refusal when ``refusal`` is.
    final class HouseLink: ChatAwayLink, @unchecked Sendable {
        private let lock = NSLock()
        private var all: [(id: String, text: String)] = []
        private var stored: [String] = []
        private var _up = false
        var refusal: (any Error)?
        var down: any Error = AwayTransportError.unreachable("the house's onion wasn't found")
        var up: Bool { get { lock.lock(); defer { lock.unlock() }; return _up } set { lock.lock(); _up = newValue; lock.unlock() } }
        var attempts: [(id: String, text: String)] { lock.lock(); defer { lock.unlock() }; return all }
        var delivered: [String] { lock.lock(); defer { lock.unlock() }; return stored }

        private func record(_ id: String, _ text: String) -> Bool {
            lock.lock(); defer { lock.unlock() }
            all.append((id, text))
            if _up { stored.append(text) }
            return _up
        }

        func threads(archived: Bool) async throws -> ChatThreadList { ChatThreadList() }
        func messages(_ chatID: Int64) async throws -> ChatMessageList {
            try DomovoiClient.decode(Data(#"{"messages":[]}"#.utf8), as: ChatMessageList.self)
        }
        func send(chatID: Int64?, clientID: String, text: String, picture: AwayPicture?) async throws -> AwaySendStart {
            let isUp = record(clientID, text)
            while stall && !Task.isCancelled { try? await Task.sleep(for: .milliseconds(5)) }
            if let refusal { throw refusal }
            if !isUp { throw down }
            return AwaySendStart(chatID: chatID ?? 5, messageID: 1, events: AsyncThrowingStream { c in
                c.yield(ServerEvent(name: "done", data: #"{"id":2,"role":"assistant","content":"ok"}"#))
                c.finish()
            })
        }
        /// While set, a send hangs after it is recorded (a try in flight,
        /// which may have written the message before the connection gave).
        private var _stall = false
        var stall: Bool { get { lock.lock(); defer { lock.unlock() }; return _stall } set { lock.lock(); _stall = newValue; lock.unlock() } }
        private var marks: [Bool] = []
        var stretches: [Bool] { lock.lock(); defer { lock.unlock() }; return marks }
        func retryStretch(_ on: Bool) { lock.lock(); marks.append(on); lock.unlock() }
        func resume(_ chatID: Int64) async throws -> AsyncThrowingStream<ServerEvent, Error>? { nil }
        func cancel(_ chatID: Int64) async throws -> Bool { true }
        func lookup(chatID: Int64, messageID: Int64, decision: String) async throws -> AwaySendStart {
            throw AwayErr(code: "not_found")
        }
    }

    private func model(_ link: HouseLink, _ waits: ManualWaits) -> ChatModel {
        let store = InMemoryShellStore(serverURL: "http://192.168.1.20:6369", token: "household-abc")
        let container = AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(),
                                     clock: { 0 }, configuration: StubURLProtocol.session(timeout: 1))
        let m = ChatModel(in: container, deviceID: "ios-1", pins: ChatPinBook(place: SavedStateBox()),
                          wait: waits.sleeper)
        m.awayJitter = { 1 }
        m.useAway(link)
        m.open(thread: 5, title: "t")
        return m
    }

    private func mine(_ m: ChatModel, _ text: String) -> ChatLiveMessage? {
        m.transcript.messages.first { $0.role == "user" && $0.content == text }
    }

    // MARK: the schedule

    func testTheWaitsAre2_4_8_16ThenThirtyAndNeverPastTheWindow() {
        XCTAssertEqual(AwayRetry.window, 300)
        let steps = (0..<7).map { AwayRetry.delay(afterAttempt: $0, jitter: 1, remaining: 1000) }
        XCTAssertEqual(steps, [2, 4, 8, 16, 30, 30, 30])
        XCTAssertEqual(AwayRetry.delay(afterAttempt: 9, jitter: 1, remaining: 12), 12, "capped by what is left")
        XCTAssertEqual(AwayRetry.delay(afterAttempt: 0, jitter: 1.2, remaining: 1000), 2.4, accuracy: 0.0001)
        XCTAssertEqual(AwayRetry.delay(afterAttempt: 0, jitter: 1, remaining: -3), 0)
    }

    func testOnlyCantReachFailuresAreRetried() {
        XCTAssertTrue(AwayRetry.unreachable(AwayTransportError.unreachable("connect failed")))
        XCTAssertTrue(AwayRetry.unreachable(AwayClosed.timedOut))
        XCTAssertTrue(AwayRetry.unreachable(AwayClosed.dac2Unanswered))
        for no: any Error in [AwayErr(code: "too_large"), AwayErr(code: "unauthorized"), AwayErr(code: "rate", retryAfter: 3),
                              AwayClosed.lost, AwayClosed.silent, AwayClosed.bye("revoked"), AwayTransportError.stopped,
                              AwayTransportError.notAvailable] {
            XCTAssertFalse(AwayRetry.unreachable(no), "\(no)")
        }
    }

    // MARK: the wait

    func testWhileTheHouseIsDownTheMessageIsSendingAndTheLineIsShown() async {
        let link = HouseLink()
        let waits = ManualWaits()
        let m = model(link, waits)
        XCTAssertNil(m.awayReconnectingLine)
        XCTAssertTrue(m.send("lights"))
        let waiting = await awayEventually { waits.pending == 1 }
        XCTAssertTrue(waiting)
        XCTAssertEqual(m.awayReconnectingLine, "Your house is reconnecting. This can take a few minutes after it restarts.")
        XCTAssertEqual(AwayStrings.sending, "Sending…")
        let msg = mine(m, "lights")
        XCTAssertEqual(msg?.waiting, true)
        XCTAssertNil(msg?.notSent)
        XCTAssertFalse(m.transcript.messages.contains { $0.pending }, "no empty reply bubble while it waits")
        XCTAssertEqual(waits.millis, [2000])
        link.up = true
        waits.releaseAll()
        let done = await awayEventually { !m.sending && link.delivered == ["lights"] }
        XCTAssertTrue(done)
        XCTAssertNil(m.awayReconnectingLine, "gone once it went through")
        XCTAssertFalse(m.transcript.messages.contains { $0.notSent != nil || $0.waiting })
    }

    func testAfterTheWindowItIsNotSentWithTheRetryButtonAndTheLineIsGone() async {
        let link = HouseLink()
        let waits = ManualWaits()
        let m = model(link, waits)
        XCTAssertTrue(m.send("lights"))
        _ = await awayEventually { waits.pending == 1 }
        XCTAssertNotNil(m.awayReconnectingLine)
        waits.releaseAll()
        let failed = await awayEventually { !m.sending && mine(m, "lights")?.notSent != nil }
        XCTAssertTrue(failed)
        XCTAssertEqual(waits.seconds, 300, accuracy: 0.001, "it waited the whole window and no longer")
        XCTAssertEqual(waits.millis.prefix(6), [2000, 4000, 8000, 16000, 30000, 30000])
        XCTAssertEqual(link.attempts.count, waits.millis.count + 1)
        let msg = mine(m, "lights")
        XCTAssertEqual(msg?.notSent, AwayStrings.unreachable)
        XCTAssertEqual(msg?.notSentRetryable, true, "the existing Not sent retry button")
        XCTAssertEqual(msg?.waiting, false)
        XCTAssertNil(m.awayReconnectingLine)
        XCTAssertTrue(m.canSend)
        // And the button still works, with the same id.
        link.up = true
        XCTAssertTrue(m.retryUnsent(msg!))
        let landed = await awayEventually { !m.sending && link.delivered == ["lights"] }
        XCTAssertTrue(landed)
        XCTAssertEqual(Set(link.attempts.map(\.id)).count, 1)
    }

    func testTwoMessagesWrittenWhileDownGoInOrderOnceTheHouseAnswers() async {
        let link = HouseLink()
        let waits = ManualWaits()
        let m = model(link, waits)
        XCTAssertTrue(m.send("one"))
        _ = await awayEventually { waits.pending == 1 }
        XCTAssertTrue(m.canSend, "the person can keep writing")
        XCTAssertTrue(m.send("two"))
        XCTAssertTrue(m.send("three"))
        XCTAssertEqual(m.transcript.messages.map(\.content), ["one", "two", "three"])
        XCTAssertTrue(m.transcript.messages.allSatisfy(\.waiting))
        XCTAssertEqual(Set(link.attempts.map(\.text)), ["one"], "nothing behind it is tried before it")
        link.up = true
        waits.releaseAll()
        let done = await awayEventually { !m.sending && link.delivered.count == 3 && !m.transcript.messages.contains { $0.pending } }
        XCTAssertTrue(done)
        XCTAssertEqual(link.delivered, ["one", "two", "three"])
        let order = link.attempts.map(\.text)
        let lastOne = order.lastIndex(of: "one")!
        XCTAssertLessThan(lastOne, order.firstIndex(of: "two")!)
        XCTAssertLessThan(order.lastIndex(of: "two")!, order.firstIndex(of: "three")!)
        XCTAssertEqual(Set(link.attempts.map(\.id)).count, 3, "one id per message")
        XCTAssertNil(m.awayReconnectingLine)
        XCTAssertFalse(m.transcript.messages.contains { $0.notSent != nil || $0.waiting })
    }

    func testTheWindowEndingMarksEveryWaitingMessageNotSent() async {
        let link = HouseLink()
        let waits = ManualWaits()
        let m = model(link, waits)
        XCTAssertTrue(m.send("one"))
        _ = await awayEventually { waits.pending == 1 }
        XCTAssertTrue(m.send("two"))
        waits.releaseAll()
        let failed = await awayEventually { !m.sending && m.transcript.messages.allSatisfy { $0.notSent != nil } }
        XCTAssertTrue(failed)
        XCTAssertEqual(Set(link.attempts.map(\.text)), ["one"], "two was never sent ahead of one")
        XCTAssertNil(m.awayReconnectingLine)
    }

    // MARK: ids, once

    func testEveryTryCarriesTheSameIdAndTheMessageIsSentOnce() async {
        let link = HouseLink()
        let waits = ManualWaits()
        let m = model(link, waits)
        XCTAssertTrue(m.send("lights"))
        _ = await awayEventually { waits.pending == 1 }
        // Let a few tries pass, then let the house in.
        for _ in 0..<3 { link.up = false; waits.releaseAllOnce() ; _ = await awayEventually { waits.pending == 1 } }
        link.up = true
        waits.releaseAll()
        let done = await awayEventually { !m.sending && link.delivered == ["lights"] }
        XCTAssertTrue(done)
        XCTAssertGreaterThanOrEqual(link.attempts.count, 4)
        XCTAssertEqual(Set(link.attempts.map(\.id)).count, 1)
        XCTAssertEqual(link.attempts.first?.id.isEmpty, false)
        XCTAssertEqual(link.delivered, ["lights"])
    }

    // MARK: taking it back, closing

    func testDeletingAWaitingMessageCancelsItsTries() async {
        let link = HouseLink()
        let waits = ManualWaits()
        let m = model(link, waits)
        XCTAssertTrue(m.send("lights"))
        _ = await awayEventually { waits.pending == 1 }
        XCTAssertEqual(link.attempts.count, 1)
        XCTAssertTrue(m.deleteWaiting(mine(m, "lights")!))
        XCTAssertNil(mine(m, "lights"))
        XCTAssertFalse(m.sending)
        XCTAssertNil(m.awayReconnectingLine)
        XCTAssertTrue(m.canSend)
        link.up = true
        waits.releaseAll()
        try? await Task.sleep(for: .milliseconds(150))
        XCTAssertEqual(link.attempts.count, 1, "no further attempt")
        XCTAssertEqual(link.delivered, [])
        XCTAssertFalse(m.deleteWaiting(ChatLiveMessage(role: "user", content: "x")), "nothing waiting: no")
    }

    func testDeletingTheFirstLetsTheNextOneGo() async {
        let link = HouseLink()
        let waits = ManualWaits()
        let m = model(link, waits)
        XCTAssertTrue(m.send("one"))
        _ = await awayEventually { waits.pending == 1 }
        XCTAssertTrue(m.send("two"))
        XCTAssertTrue(m.send("three"))
        XCTAssertTrue(m.deleteWaiting(mine(m, "two")!), "one still waiting behind none")
        XCTAssertTrue(m.deleteWaiting(mine(m, "one")!))
        link.up = true
        waits.releaseAll()
        let done = await awayEventually { !m.sending && link.delivered == ["three"] }
        XCTAssertTrue(done)
        XCTAssertFalse(link.attempts.contains { $0.text == "two" })
        XCTAssertEqual(link.attempts.filter { $0.text == "one" }.count, 1)
    }

    func testClosingTheChatStopsTheTriesAndMarksItNotSent() async {
        let link = HouseLink()
        let waits = ManualWaits()
        let m = model(link, waits)
        XCTAssertTrue(m.send("one"))
        _ = await awayEventually { waits.pending == 1 }
        XCTAssertTrue(m.send("two"))
        m.stop()
        XCTAssertNil(m.awayReconnectingLine)
        XCTAssertFalse(m.sending)
        XCTAssertEqual(waits.pending, 0, "the sleeping try was cancelled")
        link.up = true
        waits.releaseAll()
        try? await Task.sleep(for: .milliseconds(150))
        XCTAssertEqual(link.delivered, [])
        XCTAssertEqual(link.attempts.count, 1)
        XCTAssertTrue(m.transcript.messages.allSatisfy { $0.notSent != nil && !$0.waiting })
    }

    func testTurningAwayChatOffStopsTheTries() async {
        let link = HouseLink()
        let waits = ManualWaits()
        let m = model(link, waits)
        XCTAssertTrue(m.send("one"))
        _ = await awayEventually { waits.pending == 1 }
        m.useAway(nil)
        XCTAssertNil(m.awayReconnectingLine)
        XCTAssertEqual(waits.pending, 0)
        waits.releaseAll()
        try? await Task.sleep(for: .milliseconds(150))
        XCTAssertEqual(link.attempts.count, 1)
    }

    // MARK: refusals are not waited out

    func testADefiniteRefusalStillFailsAtOnce() async {
        for code in ["too_large", "too_long", "forbidden", "unauthorized", "rate"] {
            let link = HouseLink()
            link.refusal = AwayErr(code: code)
            let waits = ManualWaits()
            let m = model(link, waits)
            XCTAssertTrue(m.send("lights"), code)
            let failed = await awayEventually { !m.sending && mine(m, "lights")?.notSent != nil }
            XCTAssertTrue(failed, code)
            XCTAssertEqual(link.attempts.count, 1, code)
            XCTAssertTrue(waits.millis.isEmpty, "\(code): no wait")
            XCTAssertNil(m.awayReconnectingLine, code)
            XCTAssertEqual(mine(m, "lights")?.waiting, false, code)
        }
    }

    func testALostConnectionAfterTheHelloStillFailsAtOnce() async {
        let link = HouseLink()
        link.down = AwayClosed.lost
        let waits = ManualWaits()
        let m = model(link, waits)
        XCTAssertTrue(m.send("lights"))
        let failed = await awayEventually { !m.sending && mine(m, "lights")?.notSent != nil }
        XCTAssertTrue(failed)
        XCTAssertTrue(waits.millis.isEmpty)
    }

    // MARK: the house's silence is said once per stretch

    func testTheGateLetsTheFirstSilenceThroughAndHoldsBackTheRestOfAStretch() {
        let gate = AwayStretchGate()
        XCTAssertFalse(gate.swallows(.dac2Unanswered), "outside a stretch: everything goes through")
        XCTAssertFalse(gate.swallows(.dac2Unanswered))
        gate.begin()
        XCTAssertFalse(gate.swallows(.dac2Unanswered), "the first one")
        XCTAssertTrue(gate.swallows(.dac2Unanswered))
        XCTAssertTrue(gate.swallows(.silent))
        XCTAssertTrue(gate.swallows(.timedOut))
        XCTAssertFalse(gate.swallows(.bye("revoked")), "the house's own word is never held back")
        XCTAssertFalse(gate.swallows(.lost))
        gate.end()
        XCTAssertFalse(gate.swallows(.silent), "a try got through, or nothing waits: again as usual")
        gate.begin()
        XCTAssertFalse(gate.swallows(.silent), "a new stretch says it once more")
        XCTAssertTrue(gate.swallows(.silent))
    }

    func testAWaitingStretchReportsTheFailureOnceNotOnEveryTry() async {
        let link = HouseLink()
        let waits = ManualWaits()
        let m = model(link, waits)
        _ = await awayEventually { m.transcript.messages.isEmpty }
        var answers: [Bool] = []   // true: a failure was reported
        m.awayAnswered = { answers.append($0 != nil) }
        // (the chat's own history read, if it is still on its way, says "worked")
        XCTAssertTrue(m.send("lights"))
        _ = await awayEventually { waits.pending == 1 }
        for _ in 0..<4 { waits.releaseAllOnce(); _ = await awayEventually { waits.pending == 1 } }
        XCTAssertGreaterThanOrEqual(link.attempts.count, 5)
        XCTAssertEqual(answers.filter { $0 }.count, 1, "five tries, one report")
        XCTAssertEqual(link.stretches, [true], "the link was told once that a stretch began")
        link.up = true
        waits.releaseAll()
        let done = await awayEventually { !m.sending && link.delivered == ["lights"] }
        XCTAssertTrue(done)
        XCTAssertEqual(link.stretches, [true, false], "and that it ended when a try got through")
        XCTAssertEqual(answers.filter { $0 }.count, 1)
        XCTAssertEqual(answers.last, false, "the try that reached the house says so")
    }

    func testTheStretchEndsWhenTheWindowDoes() async {
        let link = HouseLink()
        let waits = ManualWaits()
        let m = model(link, waits)
        var failures = 0
        m.awayAnswered = { if $0 != nil { failures += 1 } }
        XCTAssertTrue(m.send("lights"))
        _ = await awayEventually { waits.pending == 1 }
        waits.releaseAll()
        _ = await awayEventually { !m.sending && mine(m, "lights")?.notSent != nil }
        XCTAssertEqual(link.stretches, [true, false])
        XCTAssertEqual(failures, 2, "once when it began, once when it gave up")
    }

    func testDeletingTheLastWaitingMessageEndsTheStretch() async {
        let link = HouseLink()
        let waits = ManualWaits()
        let m = model(link, waits)
        XCTAssertTrue(m.send("lights"))
        _ = await awayEventually { waits.pending == 1 }
        XCTAssertTrue(m.deleteWaiting(mine(m, "lights")!))
        XCTAssertEqual(link.stretches, [true, false])
    }

    // MARK: retry_after holds what is queued

    func testARetryAfterHoldsTheQueueUntilItEnds() async {
        let link = HouseLink()
        let waits = ManualWaits()
        let m = model(link, waits)
        XCTAssertTrue(m.send("one"))
        _ = await awayEventually { waits.pending == 1 }
        XCTAssertTrue(m.send("two"))
        // The house is back, and asks for 5 s before the next message.
        link.down = AwayErr(code: "rate", detail: "", retryAfter: 5)
        waits.releaseAllOnce()
        let held = await awayEventually { m.awayWaiting && waits.pending == 1 }
        XCTAssertTrue(held)
        XCTAssertEqual(waits.millis.last, 5000)
        XCTAssertEqual(mine(m, "one")?.notSent != nil, true, "the refused one is a definite refusal")
        XCTAssertEqual(mine(m, "two")?.waiting, true, "two waits, shown as Sending…")
        XCTAssertFalse(m.sending)
        XCTAssertFalse(m.canSend, "the send button waits the hold out too")
        try? await Task.sleep(for: .milliseconds(100))
        XCTAssertEqual(Set(link.attempts.map(\.text)), ["one"], "nothing sent early")
        link.up = true
        link.down = AwayTransportError.unreachable("x")
        waits.releaseAllOnce()
        let done = await awayEventually { !m.sending && link.delivered == ["two"] }
        XCTAssertTrue(done, "once the hold ends, the next one goes")
        XCTAssertFalse(m.awayWaiting)
        XCTAssertEqual(link.attempts.filter { $0.text == "two" }.count, 1)
    }
}
