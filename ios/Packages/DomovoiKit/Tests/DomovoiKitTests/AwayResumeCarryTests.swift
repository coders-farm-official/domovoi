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

    private func model(_ waits: AwayRetryTests.ManualWaits, _ clock: TestClock,
                       first link: AwayRetryTests.HouseLink) -> ChatModel {
        let store = InMemoryShellStore(serverURL: "http://192.168.1.20:6369", token: "household-abc")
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
}
