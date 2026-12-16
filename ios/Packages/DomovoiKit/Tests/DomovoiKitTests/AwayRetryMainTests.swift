import Foundation
import XCTest
@testable import DomovoiKit

/// R8M: away chat keeps a message "Sending…" while the house can't be
/// reached (it just restarted), instead of marking it "Not sent" at once.
/// This file uses only what existed before the change, so it can be run
/// against the old code and shown red.
@MainActor
final class AwayRetryMainTests: XCTestCase {

    /// A sleeper that returns at once and remembers what it was asked.
    final class InstantWaits: @unchecked Sendable {
        private let lock = NSLock()
        private var asked: [Int64] = []
        var millis: [Int64] { lock.lock(); defer { lock.unlock() }; return asked }
        private func note(_ ms: Int64) { lock.lock(); asked.append(ms); lock.unlock() }
        var sleeper: @Sendable (Int64) async throws -> Void {
            { [self] ms in
                note(ms)
                await Task.yield()
            }
        }
    }

    func testAnUnreachableHouseKeepsTheMessageSendingAndTheRetryLandsIt() async {
        let link = AwaySendLockTests.ScriptedLink()
        link.script = [
            { throw AwayTransportError.unreachable("the house's onion wasn't found") },
            { throw AwayClosed.timedOut },
        ]
        let waits = InstantWaits()
        let store = InMemoryShellStore(serverURL: "http://192.168.1.20:6369", token: "household-abc")
        let container = AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(),
                                     clock: { 0 }, configuration: StubURLProtocol.session(timeout: 1))
        let m = ChatModel(in: container, deviceID: "ios-1", pins: ChatPinBook(place: SavedStateBox()),
                          wait: waits.sleeper)
        m.useAway(link)
        m.open(thread: 5, title: "t")
        XCTAssertTrue(m.send("turn on the porch light"))
        let landed = await awayEventually { !m.sending && link.sent.count == 3 }
        XCTAssertTrue(landed, "two failed tries, then the one that got through")
        XCTAssertFalse(m.transcript.messages.contains { $0.notSent != nil }, "never marked Not sent")
        XCTAssertEqual(Set(link.sent.map(\.0)).count, 1, "the same client id on every try")
        XCTAssertEqual(waits.millis.count, 2, "it waited between the tries")
    }
}
