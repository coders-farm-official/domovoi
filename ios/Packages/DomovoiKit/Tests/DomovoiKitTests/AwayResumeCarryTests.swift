import Foundation
import XCTest
@testable import DomovoiKit

/// R8M follow-up, F1 on the iPhone: a message waiting for the house when the
/// session is replaced (the app went to the background and came back) is not
/// lost or left for a tap: while it is inside its retry window it goes again
/// over the new link under the same `client_id`. One taken back, or past its
/// window, is never sent. These use only the API that existed before the
/// change (`useAway`, `send`, `deleteWaiting`), so they can be run red against
/// the old code.
@MainActor
final class AwayResumeCarryTests: XCTestCase {

    final class TestClock: @unchecked Sendable {
        private let lock = NSLock()
        private var value: Int64 = 1_000_000
        var ms: Int64 { lock.lock(); defer { lock.unlock() }; return value }
        func advance(seconds: Double) { lock.lock(); value += Int64(seconds * 1000); lock.unlock() }
    }

    private var store: InMemoryShellStore?

    private func model(_ waits: AwayRetryTests.ManualWaits, _ clock: TestClock,
                       first link: AwayRetryTests.HouseLink) -> ChatModel {
        let store = InMemoryShellStore(serverURL: "http://192.168.1.20:6369", token: "household-abc")
        self.store = store
        let container = AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(),
                                     clock: { 0 }, configuration: StubURLProtocol.session(timeout: 1))
        let m = ChatModel(in: container, deviceID: "ios-1", pins: ChatPinBook(place: SavedStateBox()),
                          wait: waits.sleeper, nowMs: { clock.ms })
        m.awayJitter = { 1 }
        m.useAway(link)
        m.open(thread: 5, title: "t")
        return m
    }

    private func mine(_ m: ChatModel, _ text: String) -> ChatLiveMessage? {
        m.transcript.messages.first { $0.role == "user" && $0.content == text }
    }

    func testAMessageInsideItsWindowGoesAgainOverTheNewSessionWithTheSameId() async {
        let a = AwayRetryTests.HouseLink()
        let b = AwayRetryTests.HouseLink()
        b.up = true
        let waits = AwayRetryTests.ManualWaits()
        let m = model(waits, TestClock(), first: a)
        XCTAssertTrue(m.send("lights"))
        _ = await awayEventually { waits.pending == 1 }
        m.useAway(b)
        let landed = await awayEventually { b.delivered == ["lights"] && !m.sending }
        XCTAssertTrue(landed, "the new session sent it")
        XCTAssertEqual(a.attempts.count, 1)
        XCTAssertEqual(b.attempts.map(\.id), a.attempts.map(\.id), "the same client id")
        XCTAssertNil(mine(m, "lights")?.notSent)
    }

    func testAStoppedSessionParksTheMessageAndTheNextSessionSendsIt() async {
        let a = AwayRetryTests.HouseLink()
        a.down = AwayTransportError.stopped
        let b = AwayRetryTests.HouseLink()
        b.up = true
        let waits = AwayRetryTests.ManualWaits()
        let m = model(waits, TestClock(), first: a)
        XCTAssertTrue(m.send("lights"))
        _ = await awayEventually { a.attempts.count == 1 }
        try? await Task.sleep(for: .milliseconds(100))
        XCTAssertNil(mine(m, "lights")?.notSent, "our own stop is not the house's refusal")
        XCTAssertEqual(mine(m, "lights")?.waiting, true)
        m.useAway(b)
        let landed = await awayEventually { b.delivered == ["lights"] }
        XCTAssertTrue(landed)
        XCTAssertEqual(b.attempts.map(\.id), a.attempts.map(\.id))
    }

    func testAMessageTakenBackIsNeverSentByTheNewSession() async {
        let a = AwayRetryTests.HouseLink()
        let b = AwayRetryTests.HouseLink()
        b.up = true
        let waits = AwayRetryTests.ManualWaits()
        let m = model(waits, TestClock(), first: a)
        XCTAssertTrue(m.send("lights"))
        _ = await awayEventually { waits.pending == 1 }
        guard let msg = mine(m, "lights") else { return XCTFail("gone") }
        XCTAssertTrue(m.deleteWaiting(msg))
        m.useAway(b)
        try? await Task.sleep(for: .milliseconds(150))
        XCTAssertTrue(b.attempts.isEmpty, "taken back stays taken back")
        XCTAssertNil(mine(m, "lights"))
    }

    func testAMessagePastItsWindowIsNeverSentByTheNewSession() async {
        let a = AwayRetryTests.HouseLink()
        let b = AwayRetryTests.HouseLink()
        b.up = true
        let waits = AwayRetryTests.ManualWaits()
        let clock = TestClock()
        let m = model(waits, clock, first: a)
        XCTAssertTrue(m.send("lights"))
        _ = await awayEventually { waits.pending == 1 }
        clock.advance(seconds: AwayRetry.window + 1)
        m.useAway(b)
        try? await Task.sleep(for: .milliseconds(150))
        XCTAssertTrue(b.attempts.isEmpty, "past its window it is Not sent, not sent again by itself")
        XCTAssertFalse(m.awayReconnecting)
    }

    // MARK: past its window while the session changes

    /// A message whose window ended while the app was away stays on screen,
    /// marked, and nothing but the person's tap sends it, under its own id.
    func testAMessagePastItsWindowStaysShownAsNotSentAndOnlyATapSendsIt() async {
        let a = AwayRetryTests.HouseLink()
        let b = AwayRetryTests.HouseLink()
        let waits = AwayRetryTests.ManualWaits()
        let clock = TestClock()
        let m = model(waits, clock, first: a)
        XCTAssertTrue(m.send("lights"))
        _ = await awayEventually { waits.pending == 1 }
        clock.advance(seconds: AwayRetry.window + 1)
        m.useAway(b)
        b.up = true
        try? await Task.sleep(for: .milliseconds(150))
        guard let shown = mine(m, "lights") else { return XCTFail("the message vanished") }
        XCTAssertNotNil(shown.notSent, "marked Not sent")
        XCTAssertEqual(shown.notSentRetryable, true)
        for t in [AwayRecheck.Trigger.pathReturn, .activation, .appeared] {
            clock.advance(seconds: 31)
            m.awayTrigger(t, headerFailed: true)
        }
        try? await Task.sleep(for: .milliseconds(150))
        XCTAssertTrue(b.attempts.isEmpty, "no trigger and no new session sent it")
        guard let again = mine(m, "lights") else { return XCTFail("gone after triggers") }
        XCTAssertTrue(m.retryUnsent(again), "the tap works")
        let sent = await awayEventually { b.delivered == ["lights"] }
        XCTAssertTrue(sent)
        XCTAssertEqual(b.attempts.map(\.id), a.attempts.map(\.id).prefix(1).map { $0 }, "the same client id")
    }

    func testAMessageThatMayHaveBeenWrittenStaysShownAsSuch() async {
        let a = AwayRetryTests.HouseLink()
        let b = AwayRetryTests.HouseLink()
        let waits = AwayRetryTests.ManualWaits()
        let clock = TestClock()
        let m = model(waits, clock, first: a)
        XCTAssertTrue(m.send("lights"))
        _ = await awayEventually { waits.pending == 1 }
        a.stall = true
        waits.releaseAllOnce()
        _ = await awayEventually { a.attempts.count == 2 }
        clock.advance(seconds: AwayRetry.window + 1)
        m.useAway(b)
        b.up = true
        a.stall = false
        try? await Task.sleep(for: .milliseconds(150))
        guard let shown = mine(m, "lights") else { return XCTFail("the message vanished") }
        XCTAssertEqual(shown.mayHaveBeenSent, true)
        XCTAssertTrue(b.attempts.isEmpty)
        XCTAssertTrue(m.retryUnsent(shown))
        let sent = await awayEventually { b.delivered == ["lights"] }
        XCTAssertTrue(sent)
        XCTAssertEqual(Set((a.attempts + b.attempts).map(\.id)).count, 1, "one client id across every try")
    }

    /// A different house never shows it.
    func testAnotherHousesSessionDoesNotShowIt() async {
        let a = AwayRetryTests.HouseLink()
        let b = AwayRetryTests.HouseLink()
        let waits = AwayRetryTests.ManualWaits()
        let clock = TestClock()
        let m = model(waits, clock, first: a)
        XCTAssertTrue(m.send("lights"))
        _ = await awayEventually { waits.pending == 1 }
        clock.advance(seconds: AwayRetry.window + 1)
        store?.trustServer("http://192.168.1.30:6369")
        XCTAssertEqual(store?.setServerURL("http://192.168.1.30:6369"), true)
        m.useAway(b)
        b.up = true
        try? await Task.sleep(for: .milliseconds(150))
        XCTAssertNil(mine(m, "lights"), "not in another house's chat")
        XCTAssertTrue(b.attempts.isEmpty)
        m.awayTrigger(.pathReturn, headerFailed: true)
        try? await Task.sleep(for: .milliseconds(100))
        XCTAssertTrue(b.attempts.isEmpty)
    }

    /// Another house's session never SENDS a message carried from the first:
    /// the clear that normally runs first (person scope) has not run here, so
    /// the carry's own house check is what stops it.
    func testAnotherHousesSessionNeverSendsTheCarriedMessage() async {
        let a = AwayRetryTests.HouseLink()
        let b = AwayRetryTests.HouseLink()
        b.up = true
        let waits = AwayRetryTests.ManualWaits()
        let clock = TestClock()
        let m = model(waits, clock, first: a)
        XCTAssertTrue(m.send("lights"))
        _ = await awayEventually { waits.pending == 1 }
        store?.trustServer("http://192.168.1.30:6369")
        XCTAssertEqual(store?.setServerURL("http://192.168.1.30:6369"), true)
        XCTAssertTrue(m.awayReconnecting, "the message is still waiting: no clear has run")
        m.useAway(b)
        for t in [AwayRecheck.Trigger.pathReturn, .activation, .appeared] {
            clock.advance(seconds: 31)
            m.awayTrigger(t, headerFailed: true)
        }
        try? await Task.sleep(for: .milliseconds(200))
        XCTAssertTrue(b.attempts.isEmpty, "another house never gets the message")
        XCTAssertNil(mine(m, "lights"))
    }

    // MARK: the house says away chat is off

    /// The house's goodbye "away_off" / "internet_off" is not a reason to
    /// throw the message away: it stays, marked, and a tap sends it again
    /// under the same client id once the house is on.
    func testAMessageIsKeptAndRetryableWhenTheHouseSaysAwayChatIsOff() async {
        for reason in ["away_off", "internet_off"] {
            let a = AwayRetryTests.HouseLink()
            a.refusal = AwayClosed.bye(reason)
            let m = model(AwayRetryTests.ManualWaits(), TestClock(), first: a)
            XCTAssertTrue(m.send("lights"))
            let failed = await awayEventually { mine(m, "lights")?.notSent != nil }
            XCTAssertTrue(failed, reason)
            guard let shown = mine(m, "lights") else { return XCTFail("gone: \(reason)") }
            XCTAssertEqual(shown.notSentRetryable, true, "\(reason): the way to send it again stays")
            a.refusal = nil
            a.up = true
            XCTAssertTrue(m.retryUnsent(shown), reason)
            let sent = await awayEventually { a.delivered == ["lights"] }
            XCTAssertTrue(sent, reason)
            XCTAssertEqual(Set(a.attempts.map(\.id)).count, 1, "\(reason): the same client id")
        }
    }

    func testARevokedGoodbyeStillEndsItWithNoRetry() async {
        let a = AwayRetryTests.HouseLink()
        a.refusal = AwayClosed.bye("revoked")
        let m = model(AwayRetryTests.ManualWaits(), TestClock(), first: a)
        XCTAssertTrue(m.send("lights"))
        let failed = await awayEventually { mine(m, "lights")?.notSent != nil }
        XCTAssertTrue(failed)
        XCTAssertEqual(mine(m, "lights")?.notSentRetryable, false)
    }
}
