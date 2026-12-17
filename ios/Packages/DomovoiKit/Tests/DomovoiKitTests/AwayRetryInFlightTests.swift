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

    // MARK: once a try may have written it, it is never "taken back" (R8M)

    /// A message whose in-flight try was stopped by "Don't send", marked
    /// "May have been sent", then tapped to retry with the house still down.
    private func markedAndRetried(_ m: ChatModel, _ link: AwayRetryTests.HouseLink, _ waits: AwayRetryTests.ManualWaits,
                                  text: String = "lights") async -> ChatLiveMessage? {
        XCTAssertTrue(m.send(text))
        _ = await awayEventually { waits.pending == 1 }
        link.stall = true
        waits.releaseAllOnce()
        _ = await awayEventually { link.attempts.count == 2 }
        guard let msg = m.transcript.messages.first(where: { $0.content == text }) else { return nil }
        _ = m.deleteWaiting(msg)
        link.stall = false
        _ = await awayEventually { !m.sending }
        guard let kept = m.transcript.messages.first(where: { $0.content == text }), kept.notSent != nil else { return nil }
        return kept
    }

    func testARetryWithTheHouseDownThenDontSendBetweenTriesKeepsIt() async {
        let link = AwayRetryTests.HouseLink()
        let waits = AwayRetryTests.ManualWaits()
        let m = model(link, waits)
        guard let kept = await markedAndRetried(m, link, waits) else { return XCTFail("not marked") }
        XCTAssertTrue(m.retryUnsent(kept))
        let waiting = await awayEventually { waits.pending == 1 && m.transcript.messages.contains { $0.waiting } }
        XCTAssertTrue(waiting)
        guard let again = m.transcript.messages.first(where: { $0.content == "lights" }) else { return XCTFail("gone") }
        _ = m.deleteWaiting(again)
        let still = m.transcript.messages.first { $0.content == "lights" }
        XCTAssertNotNil(still, "an earlier try may have written it: never shown as taken back")
        XCTAssertEqual(still?.notSent, "")
        XCTAssertEqual(still?.notSentRetryable, true)
        XCTAssertEqual(still?.mayHaveBeenSent, true)
        XCTAssertEqual(Set(link.attempts.map(\.id)).count, 1)
        // And "Tap to retry" on it again still carries the same id and lands once.
        link.up = true
        XCTAssertTrue(m.retryUnsent(still!))
        let done = await awayEventually { !m.sending && link.delivered == ["lights"] }
        XCTAssertTrue(done)
        XCTAssertEqual(Set(link.attempts.map(\.id)).count, 1)
    }

    func testTheSameWithAnotherMessageQueuedKeepsIt() async {
        let link = AwayRetryTests.HouseLink()
        let waits = AwayRetryTests.ManualWaits()
        let m = model(link, waits)
        guard let kept = await markedAndRetried(m, link, waits) else { return XCTFail("not marked") }
        // Another message is waiting for the house, and the marked one is retried behind it.
        XCTAssertTrue(m.send("two"))
        _ = await awayEventually { waits.pending == 1 }
        XCTAssertTrue(m.retryUnsent(kept))
        guard let queued = m.transcript.messages.first(where: { $0.content == "lights" && $0.waiting }) else { return XCTFail("not queued") }
        _ = m.deleteWaiting(queued)
        let still = m.transcript.messages.first { $0.content == "lights" }
        XCTAssertNotNil(still, "the queue's Don't send doesn't remove a message that may have been written")
        XCTAssertEqual(still?.notSent, "")
        XCTAssertEqual(still?.waiting, false)
        XCTAssertEqual(still?.mayHaveBeenSent, true)
    }

    func testTheSameWhenTheWindowEndsSaysMayHaveBeenSentNotNotSent() async {
        let link = AwayRetryTests.HouseLink()
        let waits = AwayRetryTests.ManualWaits()
        let m = model(link, waits)
        guard let kept = await markedAndRetried(m, link, waits) else { return XCTFail("not marked") }
        XCTAssertTrue(m.retryUnsent(kept))
        _ = await awayEventually { waits.pending == 1 }
        waits.releaseAll()
        let over = await awayEventually { !m.sending && m.transcript.messages.first { $0.content == "lights" }?.notSent != nil }
        XCTAssertTrue(over)
        let msg = m.transcript.messages.first { $0.content == "lights" }
        XCTAssertEqual(msg?.notSent, "", "not \"Can't reach your house.\" / Not sent: it may have been written")
        XCTAssertEqual(msg?.notSentRetryable, true)
        XCTAssertEqual(msg?.mayHaveBeenSent, true)
    }

    func testTheSameWhenTheChatClosesBetweenTries() async {
        let link = AwayRetryTests.HouseLink()
        let waits = AwayRetryTests.ManualWaits()
        let m = model(link, waits)
        guard let kept = await markedAndRetried(m, link, waits) else { return XCTFail("not marked") }
        XCTAssertTrue(m.retryUnsent(kept))
        _ = await awayEventually { waits.pending == 1 }
        m.stop()
        let msg = m.transcript.messages.first { $0.content == "lights" }
        XCTAssertEqual(msg?.notSent, "")
        XCTAssertEqual(msg?.mayHaveBeenSent, true)
    }

    /// A refusal speaks for the try it answers, not for an earlier one that
    /// may have written the message (the house sends some refusals before it
    /// looks up the client_id).
    func testARefusalDoesNotClearTheMarkOfAnEarlierTry() async {
        let link = AwayRetryTests.HouseLink()
        let waits = AwayRetryTests.ManualWaits()
        let m = model(link, waits)
        guard let kept = await markedAndRetried(m, link, waits) else { return XCTFail("not marked") }
        // A retry the house answers "unavailable" (before it looks at the id).
        link.refusal = AwayErr(code: "unavailable")
        XCTAssertTrue(m.retryUnsent(kept))
        let refused = await awayEventually { !m.sending && m.transcript.messages.first { $0.content == "lights" }?.notSent != nil }
        XCTAssertTrue(refused)
        link.refusal = nil
        guard let after = m.transcript.messages.first(where: { $0.content == "lights" }) else { return XCTFail("gone") }
        XCTAssertEqual(after.mayHaveBeenSent, true, "an earlier try may have written it: still marked")
        XCTAssertEqual(after.notSent, AwayStrings.unavailable, "and the house's reason is shown with it")
        // Another retry, the house down: it waits.
        XCTAssertTrue(m.retryUnsent(after))
        let waiting = await awayEventually { waits.pending == 1 && m.transcript.messages.contains { $0.waiting } }
        XCTAssertTrue(waiting)
        guard let again = m.transcript.messages.first(where: { $0.content == "lights" }) else { return XCTFail("gone") }
        _ = m.deleteWaiting(again)
        let still = m.transcript.messages.first { $0.content == "lights" }
        XCTAssertNotNil(still, "the house may have it: Don't send never makes it disappear")
        XCTAssertEqual(still?.mayHaveBeenSent, true)
        XCTAssertEqual(still?.notSentRetryable, true)
        XCTAssertEqual(Set(link.attempts.map(\.id)).count, 1)
    }
}
