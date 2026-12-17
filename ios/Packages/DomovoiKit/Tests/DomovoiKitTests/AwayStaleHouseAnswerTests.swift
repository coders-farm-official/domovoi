import Foundation
import XCTest
@testable import DomovoiKit

/// [[read-after-await-wrong-key]] for the header's "the house answered": an
/// answer that lands after the phone moved to another house must not mark the
/// new house ready or clear its "turned off" line. Every request that tells
/// the header takes the house when it starts (``ChatModel``'s house epoch).
@MainActor
final class AwayStaleHouseAnswerTests: XCTestCase {

    /// Holds a request until the test lets it go.
    final class Gate: @unchecked Sendable {
        private let lock = NSLock()
        private var open = false
        private var waiting: [CheckedContinuation<Void, Never>] = []
        func wait() async {
            await withCheckedContinuation { c in
                lock.lock()
                if open { lock.unlock(); c.resume() } else { waiting.append(c); lock.unlock() }
            }
        }
        func release() {
            lock.lock(); open = true
            let all = waiting; waiting = []
            lock.unlock()
            all.forEach { $0.resume() }
        }
    }

    /// A house whose lists and history answer only when released, and whose
    /// reply stream ends only when told to.
    final class Link: ChatAwayLink, @unchecked Sendable {
        let lists = Gate()
        let history = Gate()
        private let lock = NSLock()
        private var cont: AsyncThrowingStream<ServerEvent, Error>.Continuation?
        /// A house that answers every request with "away chat is off".
        let refuses: Bool
        init(refuses: Bool = false) { self.refuses = refuses }

        func threads(archived: Bool) async throws -> ChatThreadList {
            if refuses { throw AwayErr(code: "away_off") }
            await lists.wait()
            return try DomovoiClient.decode(Data(#"{"threads":[]}"#.utf8), as: ChatThreadList.self)
        }
        func messages(_ chatID: Int64) async throws -> ChatMessageList {
            if refuses { throw AwayErr(code: "away_off") }
            await history.wait()
            return try DomovoiClient.decode(
                Data(#"{"thread":{"id":7,"title":"t"},"messages":[{"id":1,"role":"user","content":"hi"},{"id":2,"role":"assistant","content":"ok"}]}"#.utf8),
                as: ChatMessageList.self)
        }
        func send(chatID: Int64?, clientID: String, text: String, picture: AwayPicture?) async throws -> AwaySendStart {
            if refuses { throw AwayErr(code: "away_off") }
            let stream = AsyncThrowingStream<ServerEvent, Error> { c in
                self.lock.lock(); self.cont = c; self.lock.unlock()
            }
            return AwaySendStart(chatID: chatID ?? 7, messageID: 10, events: stream)
        }
        func endReply() { lock.lock(); let c = cont; lock.unlock(); c?.finish() }
        func resume(_ chatID: Int64) async throws -> AsyncThrowingStream<ServerEvent, Error>? { nil }
        func cancel(_ chatID: Int64) async throws -> Bool { true }
        func lookup(chatID: Int64, messageID: Int64, decision: String) async throws -> AwaySendStart {
            throw AwayErr(code: "not_found")
        }
    }

    private func model() -> ChatModel {
        let store = InMemoryShellStore(serverURL: "http://192.168.1.20:6369", token: "household-abc")
        let container = AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(),
                                     clock: { 0 }, configuration: StubURLProtocol.session(timeout: 1))
        return ChatModel(in: container, deviceID: "ios-1", pins: ChatPinBook(place: SavedStateBox()))
    }

    private func settle() async { try? await Task.sleep(for: .milliseconds(150)) }

    /// Told: true when the answer was a success (the header goes ready).
    private func record(_ m: ChatModel) -> Box {
        let box = Box()
        m.awayAnswered = { error in box.told.append(error == nil) }
        return box
    }
    @MainActor final class Box { var told: [Bool] = [] }

    /// Same house: the list that worked still clears the old line.
    func testASameHouseListAnswerStillTellsTheHeader() async {
        let a = Link()
        let m = model()
        let box = record(m)
        m.useAway(a)
        await settle()
        a.lists.release()
        let heard = await awayEventually { box.told.contains(true) }
        XCTAssertTrue(heard, "a list read that worked must clear a stale away-off line")
    }

    /// The old house's list answers after the switch: the new house (which
    /// says "off") is not marked ready.
    func testAnOldHouseListAnswerAfterASwitchSaysNothing() async {
        let a = Link()
        let b = Link(refuses: true)
        let m = model()
        m.useAway(a)
        await settle()
        let box = record(m)
        m.useAway(b)
        await settle()
        box.told = []
        a.lists.release()
        await settle()
        XCTAssertFalse(box.told.contains(true), "the old house's list answered for the new house")
    }

    /// The same, for the open conversation's history read.
    func testAnOldHouseHistoryAnswerAfterASwitchSaysNothing() async {
        let a = Link()
        a.lists.release()
        let b = Link(refuses: true)
        let m = model()
        m.useAway(a)
        m.open(thread: 7, title: "t")
        await settle()
        let box = record(m)
        m.useAway(b)
        await settle()
        box.told = []
        a.history.release()
        await settle()
        XCTAssertFalse(box.told.contains(true), "the old house's history answered for the new house")
    }

    /// The same, for a reply stream that ends cleanly after the switch.
    func testAnOldHouseReplyEndingAfterASwitchSaysNothing() async {
        let a = Link()
        a.lists.release()
        a.history.release()
        let b = Link(refuses: true)
        let m = model()
        m.useAway(a)
        m.open(thread: 7, title: "t")
        _ = await awayEventually { !m.transcript.messages.isEmpty }
        XCTAssertTrue(m.send("hi"))
        await settle()
        let box = record(m)
        // (Leaving the house cancels the stream's reader, which ends it: that
        // end is the old house's answer too, so nothing is cleared here.)
        m.useAway(b)
        await settle()
        a.endReply()
        await settle()
        XCTAssertFalse(box.told.contains(true), "the old house's reply answered for the new house")
    }

    /// Same house: a reply that ends cleanly still tells the header.
    func testASameHouseReplyEndingStillTellsTheHeader() async {
        let a = Link()
        a.lists.release()
        a.history.release()
        let m = model()
        m.useAway(a)
        m.open(thread: 7, title: "t")
        _ = await awayEventually { !m.transcript.messages.isEmpty }
        XCTAssertTrue(m.send("hi"))
        await settle()
        let box = record(m)
        a.endReply()
        let heard = await awayEventually { box.told.contains(true) }
        XCTAssertTrue(heard)
    }
}
