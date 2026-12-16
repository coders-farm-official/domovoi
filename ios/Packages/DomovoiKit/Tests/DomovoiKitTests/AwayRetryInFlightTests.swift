import Foundation
import XCTest
@testable import DomovoiKit

/// "Don't send" never says a message was taken back when the house may
/// already have it (R8M). Uses only what existed before the change, so it
/// can be shown red on the old code.
@MainActor
final class AwayRetryInFlightTests: XCTestCase {

    private func model(_ link: AwayRetryTests.HouseLink, _ waits: AwayRetryTests.ManualWaits) -> ChatModel {
        let store = InMemoryShellStore(serverURL: "http://192.168.1.20:6369", token: "household-abc")
        let container = AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(),
                                     clock: { 0 }, configuration: StubURLProtocol.session(timeout: 1))
        let m = ChatModel(in: container, deviceID: "ios-1", pins: ChatPinBook(place: SavedStateBox()),
                          wait: waits.sleeper)
        m.useAway(link)
        m.open(thread: 5, title: "t")
        return m
    }

    func testDeletingWhileATryIsInFlightKeepsTheMessageAndStopsTheTries() async {
        let link = AwayRetryTests.HouseLink()
        let waits = AwayRetryTests.ManualWaits()
        let m = model(link, waits)
        XCTAssertTrue(m.send("lights"))
        _ = await awayEventually { waits.pending == 1 }
        // The next try goes out and hangs: it may have written the message.
        link.stall = true
        waits.releaseAllOnce()
        let inFlight = await awayEventually { link.attempts.count == 2 }
        XCTAssertTrue(inFlight)
        guard let msg = m.transcript.messages.first(where: { $0.content == "lights" }) else { return XCTFail("gone") }
        _ = m.deleteWaiting(msg)
        link.stall = false
        waits.releaseAll()
        try? await Task.sleep(for: .milliseconds(150))
        let kept = m.transcript.messages.first { $0.content == "lights" }
        XCTAssertNotNil(kept, "the house may have it: it is not shown as taken back")
        XCTAssertNotNil(kept?.notSent, "marked, with the way to send it again")
        XCTAssertEqual(kept?.notSentRetryable, true)
        XCTAssertEqual(kept?.mayHaveBeenSent, true)
        XCTAssertEqual(AwayStrings.mayHaveBeenSent, "May have been sent. Tap to retry")
        XCTAssertEqual(link.attempts.count, 2, "no further tries")
        XCTAssertFalse(m.sending)
        guard let kept else { return }
        // A manual retry carries the same client id.
        link.up = true
        XCTAssertTrue(m.retryUnsent(kept))
        let done = await awayEventually { !m.sending && link.delivered == ["lights"] }
        XCTAssertTrue(done)
        XCTAssertEqual(Set(link.attempts.map(\.id)).count, 1, "the same client_id on every try")
    }

    func testDeletingBetweenTriesWithNothingWrittenRemovesIt() async {
        let link = AwayRetryTests.HouseLink()
        let waits = AwayRetryTests.ManualWaits()
        let m = model(link, waits)
        XCTAssertTrue(m.send("lights"))
        _ = await awayEventually { waits.pending == 1 }
        guard let msg = m.transcript.messages.first(where: { $0.content == "lights" }) else { return XCTFail("gone") }
        XCTAssertTrue(m.deleteWaiting(msg))
        XCTAssertNil(m.transcript.messages.first { $0.content == "lights" }, "no try had started writing it")
        waits.releaseAll()
        try? await Task.sleep(for: .milliseconds(100))
        XCTAssertEqual(link.attempts.count, 1)
    }

    func testClosingTheChatWhileATryIsInFlightSaysItMayHaveBeenSent() async {
        let link = AwayRetryTests.HouseLink()
        let waits = AwayRetryTests.ManualWaits()
        let m = model(link, waits)
        XCTAssertTrue(m.send("lights"))
        _ = await awayEventually { waits.pending == 1 }
        link.stall = true
        waits.releaseAllOnce()
        _ = await awayEventually { link.attempts.count == 2 }
        m.stop()
        link.stall = false
        let kept = m.transcript.messages.first { $0.content == "lights" }
        XCTAssertEqual(kept?.mayHaveBeenSent, true)
        XCTAssertEqual(kept?.notSent, "")
        XCTAssertFalse(m.transcript.messages.contains { $0.waiting })
    }
}
