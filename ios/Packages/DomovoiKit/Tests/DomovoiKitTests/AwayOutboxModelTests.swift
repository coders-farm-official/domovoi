import Foundation
import XCTest
@testable import DomovoiKit

/// The away outbox as the chat uses it: a message is saved on the phone when
/// the person sends it, comes back "Not sent" after the app was killed, and
/// is NEVER sent without a tap.
@MainActor
final class AwayOutboxModelTests: XCTestCase {

    typealias ManualWaits = AwayRetryTests.ManualWaits
    nonisolated static let server = "http://192.168.1.20:6369"

    /// A house that tells the model when a request is written: only when the
    /// phone reached it (up, hanging, or refusing). A house that can't be
    /// reached has been written nothing.
    final class HouseLink: ChatAwayLink, @unchecked Sendable {
        private let lock = NSLock()
        private var all: [(id: String, text: String)] = []
        private var stored: [String] = []
        private var _up = false, _stall = false
        private var _refusal: (any Error)?
        var up: Bool { get { lock.withLock { _up } } set { lock.withLock { _up = newValue } } }
        var stall: Bool { get { lock.withLock { _stall } } set { lock.withLock { _stall = newValue } } }
        var refusal: (any Error)? { get { lock.withLock { _refusal } } set { lock.withLock { _refusal = newValue } } }
        var attempts: [(id: String, text: String)] { lock.withLock { all } }
        var delivered: [String] { lock.withLock { stored } }
        func threads(archived: Bool) async throws -> ChatThreadList { ChatThreadList() }
        func messages(_ chatID: Int64) async throws -> ChatMessageList {
            try DomovoiClient.decode(Data(#"{"messages":[]}"#.utf8), as: ChatMessageList.self)
        }
        func send(chatID: Int64?, clientID: String, text: String, picture: AwayPicture?) async throws -> AwaySendStart {
            try await send(chatID: chatID, clientID: clientID, text: text, picture: picture, writing: {})
        }
        func send(chatID: Int64?, clientID: String, text: String, picture: AwayPicture?,
                  writing: @escaping @Sendable () -> Void) async throws -> AwaySendStart {
            lock.withLock { all.append((clientID, text)) }
            guard up || stall || refusal != nil else { throw AwayTransportError.unreachable("the house's onion wasn't found") }
            writing()
            while stall && !Task.isCancelled { try? await Task.sleep(for: .milliseconds(5)) }
            if let refusal { throw refusal }
            guard up else { throw AwayTransportError.unreachable("closed") }
            lock.withLock { stored.append(text) }
            return AwaySendStart(chatID: chatID ?? 5, messageID: 1, events: AsyncThrowingStream { c in
                c.yield(ServerEvent(name: "done", data: #"{"id":2,"role":"assistant","content":"ok"}"#))
                c.finish()
            })
        }
        func resume(_ chatID: Int64) async throws -> AsyncThrowingStream<ServerEvent, Error>? { nil }
        func cancel(_ chatID: Int64) async throws -> Bool { true }
        func lookup(chatID: Int64, messageID: Int64, decision: String) async throws -> AwaySendStart { throw AwayErr(code: "not_found") }
    }

    /// What the "phone" keeps across a kill: the folder and the key.
    final class Phone: @unchecked Sendable {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("away-outbox-model-\(UUID().uuidString)", isDirectory: true)
        let keychain = InMemoryKeychain()
        let salts = InMemoryKeychain()
        let now = Locked<Int64>(1_800_000_000_000)
        let pin = Locked<String?>("SHA256:aaa")
        var clock: Int64 { get { now.withLock { $0 } } set { now.withLock { $0 = newValue } } }
        let sealer: AwayKeptStoreTests.FlakySealer
        init() { sealer = AwayKeptStoreTests.FlakySealer(KeychainAwayKeptSealer(items: keychain)) }
        deinit { try? FileManager.default.removeItem(at: dir) }
        func store() -> AwayKeptStore {
            AwayKeptStore(dir: dir, sealer: sealer, identity: { [pin] _ in pin.withLock { $0 } }, clock: { [now] in now.withLock { $0 } }, saltItems: salts)
        }
    }

    private struct Rig {
        let phone: Phone
        let container: AppContainer
        let link: HouseLink
        let waits: ManualWaits
        let model: ChatModel
        var kept: AwayKeptStore { container.awayKept }
    }

    /// A chat as the app has it, for `phone`'s kept messages. `open`: chat 5, or a new chat when nil.
    private func rig(_ phone: Phone = Phone(), link: HouseLink = HouseLink(), open: Int64? = 5, keys: AwayKeyStore = AwayKeyStore(),
                     shared: Locked<Bool> = Locked(false), atHome: Bool = false) -> Rig {
        let waits = ManualWaits()
        let store = InMemoryShellStore(serverURL: Self.server, token: "household-abc")
        // The container starts the kept store's purge on its own queue the moment
        // it is made, reading the identity from THIS store. Pin the phone's own
        // first, or a purge that gets there before `setIdentity` below sees "no
        // identity", drops every kept message as another person's, and the case
        // finds nothing (seen under load, 1 in 40).
        if let key = IdentityGate.pinKey(Self.server), let fp = phone.pin.withLock({ $0 }) {
            store.pin(key, ServerIdentity.Pin(publicKey: "test-key", fingerprint: fp))
        }
        let container = AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(),
                                     clock: { 0 }, configuration: StubURLProtocol.session(timeout: 1),
                                     awayKeys: keys, awayKept: phone.store())
        // The pin the house proved (the test container has none of its own).
        container.awayKept.setIdentity { [pin = phone.pin] _ in pin.withLock { $0 } }
        let m = ChatModel(in: container, deviceID: "ios-1", pins: ChatPinBook(place: SavedStateBox()), wait: waits.sleeper,
                          nowMs: { [phone] in phone.clock }, sharedScreen: { shared.withLock { $0 } })
        m.awayJitter = { 1 }
        if !atHome {
            m.useAway(link)
            if let open { m.open(thread: open, title: "shopping") } else { m.startNewChat() }
        }
        return Rig(phone: phone, container: container, link: link, waits: waits, model: m)
    }

    /// A try has started and its "may have been written" mark is on disk.
    /// The mark is made by `writing()` right after the attempt is noted, so the
    /// attempt being there does not mean the mark is: a case that then "kills
    /// the app" must wait for the mark, not for a queue turn.
    private func waitForTheWrittenMark(_ r: Rig) async {
        await awayExpect("a try started") { !r.link.attempts.isEmpty }
        var marked = false
        let end = Date().addingTimeInterval(30)
        while !marked && Date() < end {
            await idle(r)
            marked = await kept(r).first?.writtenAt != nil
            if !marked { try? await Task.sleep(for: .milliseconds(5)) }
        }
        XCTAssertTrue(marked, "the written mark was never made")
    }

    private func idle(_ r: Rig) async { await r.kept.submit { _ in () }.value }

    private func kept(_ r: Rig) async -> [KeptMessage] {
        await r.kept.submit { $0.forHouse(Self.server) }.value
    }

    private func mine(_ m: ChatModel, _ text: String) -> ChatLiveMessage? {
        m.transcript.messages.first { $0.role == "user" && $0.content == text }
    }

    /// A house that can't be reached, a window that runs out: the message is "Not sent", kept.
    private func failedSend(_ r: Rig, _ text: String) async {
        XCTAssertTrue(r.model.send(text))
        await awayExpect("waited-for state") { r.waits.pending == 1 }
        r.waits.releaseAll()
        let failed = await awayEventually(30) { !r.model.sending && self.mine(r.model, text)?.notSent != nil }
        XCTAssertTrue(failed)
    }

    // MARK: saved at the tap

    func testAMessageIsSavedBeforeTheFirstTryAndMarkedWrittenOnceATryStarts() async throws {
        let link = HouseLink()
        link.stall = true
        let r = rig(link: link)
        XCTAssertTrue(r.model.send("need milk"))
        let tried = await awayEventually(30) { !link.attempts.isEmpty }
        XCTAssertTrue(tried)
        // The mark is made by `writing()` right after the attempt is noted: wait for it, not for a queue turn.
        var marked = false
        for _ in 0..<400 where !marked {
            await idle(r)
            marked = await kept(r).first?.writtenAt != nil
            if !marked { try? await Task.sleep(for: .milliseconds(5)) }
        }
        let saved = await kept(r)
        XCTAssertEqual(saved.map(\.text), ["need milk"])
        XCTAssertEqual(saved.first?.clientId, link.attempts.first?.id, "kept under the id the house sees")
        XCTAssertEqual(saved.first?.chatId, 5)
        XCTAssertEqual(saved.first?.chatTitle, "shopping")
        XCTAssertNotNil(saved.first?.writtenAt, "a try started writing it")
        link.stall = false
        r.model.stop()
    }

    func testTheHouseStoringItTakesTheKeptCopyAway() async throws {
        let link = HouseLink()
        link.up = true
        let r = rig(link: link)
        XCTAssertTrue(r.model.send("lights"))
        let done = await awayEventually(30) { link.delivered == ["lights"] && !r.model.sending }
        XCTAssertTrue(done)
        await idle(r)
        let left = await kept(r)
        XCTAssertEqual(left, [])
        XCTAssertNil(r.model.awayNote(for: mine(r.model, "lights") ?? ChatLiveMessage(role: "user")))
    }

    func testAnAiOffAnswerTakesItAwayToo() async throws {
        let link = HouseLink()
        link.refusal = AwayErr(code: "ai_off")
        let r = rig(link: link)
        XCTAssertTrue(r.model.send("hello"))
        await awayExpect("waited-for state") { !r.model.sending && !link.attempts.isEmpty }
        await idle(r)
        let left = await kept(r)
        XCTAssertEqual(left, [])
    }

    func testARefusalThatCanNeverSucceedIsKeptAsDeleteOnly() async throws {
        let link = HouseLink()
        link.refusal = AwayErr(code: "too_long")
        let r = rig(link: link)
        XCTAssertTrue(r.model.send("a message"))
        let failed = await awayEventually(30) { !r.model.sending && self.mine(r.model, "a message")?.notSent != nil }
        XCTAssertTrue(failed)
        await idle(r)
        let saved = await kept(r)
        XCTAssertEqual(saved.first?.retryable, false)
        // After a kill: shown, Delete only.
        let r2 = rig(r.phone, link: HouseLink())
        let shown = await awayEventually(30) { self.mine(r2.model, "a message") != nil }
        XCTAssertTrue(shown)
        XCTAssertEqual(mine(r2.model, "a message")?.notSentRetryable, false)
        XCTAssertEqual(mine(r2.model, "a message")?.notSent, AwayStrings.cantSendAsIs)
    }

    func testAMessageThatCantBeKeptIsStillSentAndSaysSo() async throws {
        let phone = Phone()
        phone.pin.withLock { $0 = nil }   // no pin: nothing is kept
        let link = HouseLink()
        link.stall = true
        let r = rig(phone, link: link)
        XCTAssertTrue(r.model.send("hello"))
        await awayExpect("waited-for state") { !link.attempts.isEmpty }
        let msg = try XCTUnwrap(mine(r.model, "hello"))
        XCTAssertEqual(r.model.awayNote(for: msg), AwayStrings.notKept)
        let left = await kept(r)
        XCTAssertEqual(left, [])
        link.stall = false
        r.model.stop()
    }

    func testWhenFullTheNewMessageIsNotKeptSaysSoAndNothingOldGoes() async throws {
        let phone = Phone()
        let seed = phone.store()
        for i in 0..<AwayKeptStore.maxMessages {
            XCTAssertEqual(seed.keep(KeptMessage(house: Self.server, clientId: "old-\(i)", text: "m", queuedAt: phone.clock, chatId: 5)),
                           .kept(pictureKept: false))
        }
        let link = HouseLink()
        link.stall = true
        let r = rig(phone, link: link)
        XCTAssertTrue(r.model.send("one too many"))
        await awayExpect("waited-for state") { !link.attempts.isEmpty }
        let msg = try XCTUnwrap(mine(r.model, "one too many"))
        XCTAssertEqual(r.model.awayNote(for: msg), AwayStrings.notKept)
        let all = await kept(r)
        XCTAssertEqual(all.count, 50)
        XCTAssertTrue(all.contains { $0.clientId == "old-0" })
        link.stall = false
        r.model.stop()
    }

    // MARK: killed and restored: never auto-sent

    private func killedWithTwo() async -> Phone {
        let r = rig()
        await failedSend(r, "first note")
        // A second, written a minute later.
        r.phone.clock += 60_000
        r.link.up = false
        XCTAssertTrue(r.model.send("second note"))
        // The house can't be reached, so nothing was written: the second note is kept at the tap.
        var both = false
        for _ in 0..<3000 where !both {
            await idle(r)
            both = await kept(r).count == 2
            if !both { try? await Task.sleep(for: .milliseconds(10)) }
        }
        XCTAssertTrue(both, "both notes kept")
        // The phone is "killed": this session stops for good before anything
        // else reads what it kept, so a retry it still had waiting can't
        // rewrite the store under the next session's read.
        r.model.stop()
        r.waits.releaseAll()
        await idle(r)
        let saved = await kept(r)
        XCTAssertEqual(saved.count, 2)
        return r.phone
    }

    func testAfterAKillTheMessagesComeBackNotSentAndNothingIsSent() async throws {
        let phone = await killedWithTwo()
        let link = HouseLink()
        link.up = true   // the house is reachable now
        let r = rig(phone, link: link)
        let shown = await awayEventually(30) { r.model.transcript.messages.filter { $0.notSent != nil }.count == 2 }
        XCTAssertTrue(shown)
        XCTAssertEqual(r.model.transcript.messages.map(\.content), ["first note", "second note"])
        // Resume, a re-check, a network change, another session and a reopen: nothing is sent.
        r.model.awayTrigger(.activation, headerFailed: false)
        r.model.awayTrigger(.pathReturn, headerFailed: true)
        r.model.awayTrigger(.appeared, headerFailed: false)
        r.model.useAway(HouseLink())
        r.model.useAway(link)
        r.model.open(thread: 5, title: "shopping")
        await awayExpect("waited-for state") { r.model.transcript.messages.filter { $0.notSent != nil }.count == 2 }
        await idle(r)
        XCTAssertEqual(link.attempts.count, 0, "nothing is sent but by a tap")
        XCTAssertEqual(link.delivered, [])
        XCTAssertEqual(r.model.transcript.messages.map(\.content), ["first note", "second note"], "each shown once")
        XCTAssertFalse(r.model.sending)
    }

    func testRestoredMessagesAreNeverShownInAnotherChatOrAnotherHouse() async throws {
        let phone = await killedWithTwo()
        let other = rig(phone, open: 9)
        await idle(other)
        XCTAssertTrue(other.model.transcript.messages.isEmpty, "keyed by chat")
        let fresh = rig(phone, open: nil)
        await idle(fresh)
        XCTAssertTrue(fresh.model.transcript.messages.isEmpty, "a chat not made yet has its own")
    }

    func testSendNowSendsTheRestoredMessageUnderItsOriginalClientIdOnce() async throws {
        let phone = await killedWithTwo()
        let ids = phone.store().forHouse(Self.server).map(\.clientId)
        XCTAssertEqual(ids.count, 2, "both notes were kept")
        guard ids.count == 2 else { return }
        let link = HouseLink()
        link.up = true
        let r = rig(phone, link: link)
        await awayExpect("waited-for state") { r.model.transcript.messages.contains { $0.notSent != nil } }
        let first = try XCTUnwrap(mine(r.model, "first note"))
        XCTAssertTrue(r.model.retryUnsent(first))
        let done = await awayEventually(30) { link.delivered == ["first note"] && !r.model.sending }
        XCTAssertTrue(done)
        XCTAssertEqual(link.attempts.map(\.id), [ids[0]], "the id it was first given")
        await idle(r)
        let left = await kept(r)
        XCTAssertEqual(left.map(\.clientId), [ids[1]], "the sent one is gone, the other stays")
        XCTAssertEqual(mine(r.model, "second note")?.notSent != nil, true)
    }

    func testSendAllSendsTheRestoredOnesOldestFirstEachUnderItsOwnId() async throws {
        let phone = await killedWithTwo()
        let ids = phone.store().forHouse(Self.server).sorted { $0.queuedAt < $1.queuedAt }.map(\.clientId)
        XCTAssertEqual(ids.count, 2, "both notes were kept")
        guard ids.count == 2 else { return }
        let link = HouseLink()
        link.up = true
        let r = rig(phone, link: link)
        await awayExpect("waited-for state") { r.model.transcript.messages.filter { $0.notSent != nil }.count == 2 }
        XCTAssertEqual(r.model.sendAllCount, 2)
        XCTAssertTrue(r.model.sendAll())
        let done = await awayEventually(30) { link.delivered.count == 2 && !r.model.sending }
        XCTAssertTrue(done)
        XCTAssertEqual(link.delivered, ["first note", "second note"])
        XCTAssertEqual(link.attempts.map(\.id), ids)
        await idle(r)
        let left = await kept(r)
        XCTAssertEqual(left, [])
    }

    func testAMessageThatMayHaveBeenWrittenIsRestoredAsSuchAndNeverSaidToBeTakenBack() async throws {
        let link = HouseLink()
        link.stall = true
        let r = rig(link: link)
        XCTAssertTrue(r.model.send("in flight"))
        await waitForTheWrittenMark(r)
        r.model.stop()   // the app is killed here
        link.stall = false
        let r2 = rig(r.phone)
        let shown = await awayEventually(30) { self.mine(r2.model, "in flight") != nil }
        XCTAssertTrue(shown)
        let msg = try XCTUnwrap(mine(r2.model, "in flight"))
        XCTAssertTrue(msg.mayHaveBeenSent)
        XCTAssertEqual(r2.model.unsentHeadline(msg), AwayStrings.mayHaveBeenSent)
        XCTAssertFalse(r2.model.deleteWaiting(msg), "it isn't waiting: nothing to take back")
    }

    func testPast23HoursASentMessageSaysItMayAlreadyBeInTheChatAndSendAllSkipsIt() async throws {
        let link = HouseLink()
        link.stall = true
        let r = rig(link: link)
        XCTAssertTrue(r.model.send("maybe there"))
        await waitForTheWrittenMark(r)
        r.model.stop()
        link.stall = false
        // 22 hours later: the ordinary line. 24 hours later: the careful one.
        r.phone.clock += 22 * 3_600_000
        let early = rig(r.phone)
        await awayExpect("waited-for state") { self.mine(early.model, "maybe there") != nil }
        XCTAssertEqual(early.model.unsentHeadline(try XCTUnwrap(mine(early.model, "maybe there"))), AwayStrings.mayHaveBeenSent)
        r.phone.clock += 2 * 3_600_000
        let late = rig(r.phone)
        await awayExpect("waited-for state") { self.mine(late.model, "maybe there") != nil }
        let msg = try XCTUnwrap(mine(late.model, "maybe there"))
        XCTAssertEqual(late.model.unsentHeadline(msg), "May already be in the chat. Check before sending it again")
        XCTAssertEqual(late.model.sendAllCount, 0, "Send all leaves it out")
        // A person can still choose to send that one.
        XCTAssertTrue(msg.notSentRetryable)
    }

    func testAPictureThatWasntKeptIsSaidWhenItIsSentAndAfterARestart() async throws {
        let phone = Phone()
        // Five pictures are kept already; this message's picture does not fit.
        let seed = phone.store()
        for i in 0..<5 { seed.keep(KeptMessage(house: Self.server, clientId: "pic-\(i)", text: "p", queuedAt: phone.clock, chatId: 5), jpeg: Data([1])) }
        let link = HouseLink()
        link.stall = true
        let r = rig(phone, link: link)
        let jpeg = Data(repeating: 0xFF, count: 400)
        let picture = AwayPicture(jpeg: jpeg, sha256: AwayPicture.hex(jpeg), width: 1, height: 1)
        XCTAssertTrue(r.model.send("with picture", picture: picture))
        await awayExpect("waited-for state") { !link.attempts.isEmpty }
        let msg = try XCTUnwrap(mine(r.model, "with picture"))
        XCTAssertEqual(r.model.awayNote(for: msg), AwayStrings.pictureNotSaved, "said when it is sent, not only after a restart")
        link.stall = false
        r.model.stop()
        await idle(r)
        let r2 = rig(phone)
        await awayExpect("waited-for state") { self.mine(r2.model, "with picture") != nil }
        XCTAssertEqual(mine(r2.model, "with picture")?.notSent, AwayStrings.pictureNotKept)
    }

    // MARK: delete

    func testDeleteRemovesItFromThePhoneAndTheNextRunDoesNotShowIt() async throws {
        let phone = await killedWithTwo()
        let r = rig(phone)
        await awayExpect("waited-for state") { r.model.transcript.messages.filter { $0.notSent != nil }.count == 2 }
        XCTAssertTrue(r.model.deleteUnsent(try XCTUnwrap(mine(r.model, "first note"))))
        XCTAssertNil(mine(r.model, "first note"))
        await idle(r)
        let left = await kept(r)
        XCTAssertEqual(left.map(\.text), ["second note"])
        let r2 = rig(phone)
        await awayExpect("waited-for state") { self.mine(r2.model, "second note") != nil }
        XCTAssertNil(mine(r2.model, "first note"))
    }

    func testADeleteThatCantBeSavedIsSaid() async throws {
        let phone = await killedWithTwo()
        let r = rig(phone)
        await awayExpect("waited-for state") { r.model.transcript.messages.filter { $0.notSent != nil }.count == 2 }
        phone.sealer.failSeal = true
        XCTAssertTrue(r.model.deleteUnsent(try XCTUnwrap(mine(r.model, "first note"))))
        let said = await awayEventually(30) { r.model.toast == AwayStrings.deleteNotSaved }
        XCTAssertTrue(said)
        XCTAssertEqual(AwayStrings.deleteNotSaved, "This phone couldn't save that delete, so the message may come back.")
        phone.sealer.failSeal = false
    }

    func testTakingBackAMessageNoTryWroteRemovesItFromThePhone() async throws {
        let r = rig()
        XCTAssertTrue(r.model.send("never mind"))
        await awayExpect("waited-for state") { r.waits.pending == 1 }
        let waiting = try XCTUnwrap(mine(r.model, "never mind"))
        XCTAssertTrue(r.model.deleteWaiting(waiting))
        await idle(r)
        let left = await kept(r)
        XCTAssertEqual(left, [])
    }

    // MARK: chats

    func testAChatGoneAtTheHouseMovesTheMessageToANewChatAndTellsThePerson() async throws {
        let link = HouseLink()
        link.refusal = AwayErr(code: "not_found")
        let r = rig(link: link)
        XCTAssertTrue(r.model.send("into a chat that is gone"))
        let moved = await awayEventually(30) { r.model.toast == AwayStrings.chatMoved }
        XCTAssertTrue(moved)
        XCTAssertFalse(r.model.conversationOpen)
        await idle(r)
        let saved = await kept(r)
        XCTAssertEqual(saved.map(\.text), ["into a chat that is gone"], "not dropped")
        XCTAssertNil(saved.first?.chatId)
        // It waits under "new chat", and is not sent until a tap.
        let fresh = rig(r.phone, link: HouseLink(), open: nil)
        let shown = await awayEventually(30) { self.mine(fresh.model, "into a chat that is gone") != nil }
        XCTAssertTrue(shown)
        XCTAssertEqual(fresh.link.attempts.count, 0)
    }

    func testAnotherMessageMakingTheChatSendsOlderNewChatMessagesBackUnderNewChat() async throws {
        let phone = Phone()
        phone.store().keep(KeptMessage(house: Self.server, clientId: "older", text: "older for new", queuedAt: phone.clock - 1000, chatId: nil))
        let link = HouseLink()
        link.up = true
        let r = rig(phone, link: link, open: nil)
        let shown = await awayEventually(30) { self.mine(r.model, "older for new") != nil }
        XCTAssertTrue(shown)
        XCTAssertTrue(r.model.send("makes the chat"))
        let made = await awayEventually(30) { r.model.openThread == 5 && !r.model.sending }
        XCTAssertTrue(made)
        XCTAssertNil(mine(r.model, "older for new"), "it leaves this chat")
        XCTAssertEqual(r.model.toast, AwayStrings.othersKeptForNew)
        XCTAssertEqual(r.model.sendAllCount, 0, "and is never in this chat's Send all")
        await idle(r)
        let left = await kept(r)
        XCTAssertEqual(left.map(\.clientId), ["older"])
        XCTAssertNil(left.first?.chatId)
        XCTAssertEqual(link.attempts.map(\.text), ["makes the chat"])
    }

    func testTheListShowsOneLinePerChatAndNotOnASharedScreen() async throws {
        let phone = await killedWithTwo()
        let r = rig(phone, open: nil)
        r.model.closeChat()
        let shown = await awayEventually(30) { r.model.unsentChats.count == 1 }
        XCTAssertTrue(shown)
        XCTAssertEqual(r.model.unsentChats.first?.count, 2)
        XCTAssertEqual(r.model.unsentChats.first?.chatID, 5)
        XCTAssertEqual(AwayStrings.unsentLine(count: 2, title: "shopping"), "2 messages not sent · shopping")
        // Opening the line shows the chat; sends nothing.
        guard let line = r.model.unsentChats.first else { return XCTFail("no line to open") }
        r.model.openUnsent(line)
        await awayExpect("waited-for state") { r.model.transcript.messages.count == 2 }
        XCTAssertEqual(r.link.attempts.count, 0)
    }

    // MARK: wipes

    private func nothingLeft(_ phone: Phone) -> Bool {
        phone.store().forHouse(Self.server).isEmpty
    }

    func testAWipeWhileTheConversationIsOpenClosesItAndKeepsNothing() async throws {
        let phone = await killedWithTwo()
        let r = rig(phone)
        await awayExpect("waited-for state") { r.model.transcript.messages.filter { $0.notSent != nil }.count == 2 }
        r.kept.forget(Self.server)
        let closed = await awayEventually(30) { !r.model.conversationOpen }
        XCTAssertTrue(closed, "back to the list")
        await idle(r)
        XCTAssertTrue(nothingLeft(phone))
        // Closing it again writes nothing back.
        r.model.closeChat()
        await idle(r)
        XCTAssertTrue(nothingLeft(phone))
    }

    func testASendFromAScreenThatWasWipedIsNotSentAndSaysSo() async throws {
        let r = rig()
        r.kept.forget(Self.server)
        // Before the screen has even heard of it:
        XCTAssertFalse(r.model.send("too late"))
        XCTAssertEqual(r.model.toast, AwayStrings.notSavedNotSent)
        XCTAssertEqual(AwayStrings.notSavedNotSent, "This phone couldn't save your message, so it wasn't sent.")
        XCTAssertEqual(r.link.attempts.count, 0)
        XCTAssertFalse(r.model.conversationOpen)
        await idle(r)
        XCTAssertTrue(nothingLeft(r.phone))
    }

    func testAChangedPinStopsTheScreenToo() async throws {
        let phone = await killedWithTwo()
        let r = rig(phone)
        await awayExpect("waited-for state") { r.model.transcript.messages.filter { $0.notSent != nil }.count == 2 }
        phone.pin.withLock { $0 = "SHA256:other" }
        let first = try XCTUnwrap(mine(r.model, "first note"))
        XCTAssertFalse(r.model.retryUnsent(first), "not sent for an identity it wasn't written for")
        XCTAssertEqual(r.link.attempts.count, 0)
        XCTAssertEqual(r.model.toast, AwayStrings.notSavedNotSent)
        XCTAssertFalse(r.model.conversationOpen)
    }

    func testTheKeysBeingWipedTakesTheMessagesForThatHouse() async throws {
        let phone = await killedWithTwo()
        let keys = AwayKeyStore()
        let r = rig(phone, keys: keys)
        // Chat from away turned off, forget the house, forget the token, a changed token, start over:
        // every one of them goes through the key store's wipe for the house.
        keys.wipe(server: Self.server + "/")
        await idle(r)
        XCTAssertTrue(nothingLeft(phone))
    }

    func testEveryKeyWipeButTheTwoItKeepsTellsTheOutbox() {
        let told = Locked<[String]>([])
        func store(_ items: InMemoryKeychain = InMemoryKeychain()) -> AwayKeyStore {
            let s = AwayKeyStore(items: items)
            s.houseGone = { house in told.withLock { $0.append(house) } }
            return s
        }
        let enrolment = AwayEnrolment(server: Self.server, torAuthPrivate: Data(repeating: 7, count: 32),
                                      noisePrivate: Data(repeating: 8, count: 32), onion: "abcdefghijklmnop.onion", port: 6371,
                                      houseNoisePublic: Data(repeating: 9, count: 32), proto: 1)
        // wipe(server:)
        let a = store()
        a.wipe(server: Self.server + "/")
        XCTAssertEqual(told.withLock { $0 }, [Self.server], "told even with no keys left (a message may outlive them)")
        told.withLock { $0 = [] }
        // wipe() of the enrolment's house
        let b = store()
        XCTAssertTrue(b.keep(enrolment))
        b.wipe()
        XCTAssertEqual(told.withLock { $0 }, [Self.server])
        told.withLock { $0 = [] }
        // set up again at home: the messages stay
        let c = store()
        XCTAssertTrue(c.keep(enrolment))
        c.wipe(server: Self.server, keepMessages: true)
        XCTAssertEqual(told.withLock { $0 }, [])
        // another server became the active one: not the person turning chat off
        let d = store()
        XCTAssertTrue(d.keep(enrolment))
        d.activeServerIs("http://192.168.1.99:6369")
        XCTAssertNil(d.enrolment)
        XCTAssertEqual(told.withLock { $0 }, [])
    }

    func testTheContainerWiresTheKeyWipesAndTheDeviceKeyStartOverToTheOutbox() async throws {
        let phone = Phone()
        let r = rig(phone)
        func fill() { r.kept.keep(KeptMessage(house: Self.server, clientId: "id-\(UUID().uuidString.prefix(8))", text: "x", queuedAt: phone.clock, chatId: 5)) }
        // start over (a new device id): the house revokes away chat on a device-key change
        fill()
        r.container.deviceKeys.startedOver?(Self.server)
        XCTAssertTrue(nothingLeft(phone), "start over")
        // an unpair or a changed household token
        fill()
        r.container.store.setToken(nil, for: Self.server)
        await awayExpect("waited-for state") { self.nothingLeft(phone) }
        XCTAssertTrue(nothingLeft(phone), "token dropped")
    }

    func testThePhoneChangingHandsWipesEveryHouse() async throws {
        let phone = Phone()
        phone.pin.withLock { $0 = "SHA256:aaa" }
        let r = rig(phone)
        r.kept.keep(KeptMessage(house: Self.server, clientId: "a", text: "x", queuedAt: phone.clock))
        r.kept.keep(KeptMessage(house: "http://192.168.1.77:6369", clientId: "b", text: "y", queuedAt: phone.clock))
        r.kept.forgetAll()
        await idle(r)
        XCTAssertEqual(phone.store().forHouse(Self.server), [])
        XCTAssertEqual(phone.store().forHouse("http://192.168.1.77:6369"), [])
    }

    func testForgettingTheHouseThroughTheShellWipesItsMessages() async throws {
        let phone = Phone()
        let r = rig(phone)
        r.kept.keep(KeptMessage(house: Self.server, clientId: "a", text: "x", queuedAt: phone.clock, chatId: 5))
        let shell = ShellModel(container: r.container)
        defer { shell.stop() }
        XCTAssertNotNil(shell.forgetTheActiveServer())
        await idle(r)
        XCTAssertTrue(nothingLeft(phone), "forget the server")
    }

    func testThePhoneChangingHandsThroughTheShellWipesEveryHouse() async throws {
        let phone = Phone()
        let r = rig(phone)
        r.kept.keep(KeptMessage(house: Self.server, clientId: "a", text: "x", queuedAt: phone.clock, chatId: 5))
        r.kept.keep(KeptMessage(house: "http://192.168.1.77:6369", clientId: "b", text: "y", queuedAt: phone.clock))
        let shell = ShellModel(container: r.container)
        defer { shell.stop() }
        // "Not me" / the house saying the phone changed hands.
        await shell.ownerChangedByTheHouse(previous: .some(nil), registerAgain: false)
        await idle(r)
        XCTAssertTrue(nothingLeft(phone))
        XCTAssertEqual(phone.store().forHouse("http://192.168.1.77:6369"), [], "any saved house, not only the active one")
    }

    // MARK: review items

    func testAnIdentityChangeEmptiesTheListsNotSentLinesAtOnce() async throws {
        let phone = await killedWithTwo()
        let r = rig(phone, open: nil)
        r.model.closeChat()
        let shown = await awayEventually(30) { r.model.unsentChats.count == 1 }
        XCTAssertTrue(shown)
        r.model.identityChanged()
        XCTAssertEqual(r.model.unsentChats, [], "a chat's title is a person's words")
    }

    func testAScreenTurningSharedEmptiesTheLinesAndTurningBackBringsThemBack() async throws {
        let phone = await killedWithTwo()
        let shared = Locked(false)
        let r = rig(phone, open: nil, shared: shared)
        r.model.closeChat()
        let shown = await awayEventually(30) { r.model.unsentChats.count == 1 }
        XCTAssertTrue(shown)
        r.container.personScope.update(PersonIdentity(server: Self.server, token: "household-abc"))
        shared.withLock { $0 = true }
        r.container.personScope.update(PersonIdentity(server: Self.server, token: "household-abc", sharedScreen: true))
        let hidden = await awayEventually(30) { r.model.unsentChats.isEmpty }
        XCTAssertTrue(hidden, "a shared screen shows no one's words")
        shared.withLock { $0 = false }
        r.container.personScope.update(PersonIdentity(server: Self.server, token: "household-abc"))
        let back = await awayEventually(30) { r.model.unsentChats.count == 1 }
        XCTAssertTrue(back)
    }

    // MARK: at home

    func testAtHomeTheListShowsTheLineForAHouseWithKeptNotes() async throws {
        let phone = await killedWithTwo()
        // The home chat: no away link at all.
        let r = rig(phone, atHome: true)
        r.model.start()
        let shown = await awayEventually(30) { r.model.unsentChats.count == 1 }
        XCTAssertTrue(shown)
        XCTAssertFalse(r.model.onAway)
        XCTAssertEqual(r.model.unsentChats.first?.count, 2)
        XCTAssertEqual(r.model.unsentChats.first?.chatID, 5)
        XCTAssertEqual(r.link.attempts.count, 0, "listing sends nothing")
    }

    func testAtHomeAHouseWithNothingKeptShowsNoLine() async throws {
        // Never anything kept: no line.
        let empty = rig(Phone(), atHome: true)
        empty.model.start()
        await idle(empty)
        XCTAssertTrue(empty.model.unsentChats.isEmpty)
        // Kept, then gone (sent, deleted or wiped): the line goes with it.
        let phone = await killedWithTwo()
        let r = rig(phone, atHome: true)
        r.model.start()
        let shown = await awayEventually(30) { r.model.unsentChats.count == 1 }
        XCTAssertTrue(shown)
        r.kept.forget(Self.server)
        let gone = await awayEventually(30) { r.model.unsentChats.isEmpty }
        XCTAssertTrue(gone)
    }

    func testAtHomeOpeningTheLineOpensTheAwayConversationAndSendsNothing() async throws {
        let phone = await killedWithTwo()
        let r = rig(phone, atHome: true)
        r.model.start()
        await awayExpect("waited-for state") { r.model.unsentChats.count == 1 }
        // What the screen does once the engine's link is up: follow it, then open the line.
        guard let line = r.model.unsentChats.first else { return XCTFail("no line") }
        r.model.useAway(r.link)
        r.model.openUnsent(line)
        let shown = await awayEventually(30) { r.model.transcript.messages.filter { $0.notSent != nil }.count == 2 }
        XCTAssertTrue(shown)
        XCTAssertTrue(r.model.onAway)
        XCTAssertEqual(r.model.transcript.messages.map(\.content), ["first note", "second note"])
        r.model.awayTrigger(.activation, headerFailed: false)
        await idle(r)
        XCTAssertEqual(r.link.attempts.count, 0, "opening it at home never sends")
    }

    func testAtHomeSendNowSendsTheKeptNoteUnderItsOriginalClientIdExactlyOnce() async throws {
        let phone = await killedWithTwo()
        let ids = phone.store().forHouse(Self.server).sorted { $0.queuedAt < $1.queuedAt }.map(\.clientId)
        XCTAssertEqual(ids.count, 2, "both notes were kept")
        guard ids.count == 2 else { return }
        let link = HouseLink()
        link.up = true
        let r = rig(phone, link: link, atHome: true)
        r.model.start()
        await awayExpect("waited-for state") { r.model.unsentChats.count == 1 }
        guard let line = r.model.unsentChats.first else { return XCTFail("no line") }
        r.model.useAway(link)
        r.model.openUnsent(line)
        await awayExpect("waited-for state") { r.model.transcript.messages.filter { $0.notSent != nil }.count == 2 }
        let first = try XCTUnwrap(mine(r.model, "first note"))
        XCTAssertTrue(r.model.retryUnsent(first))
        let done = await awayEventually(30) { link.delivered == ["first note"] && !r.model.sending }
        XCTAssertTrue(done)
        XCTAssertEqual(link.attempts.map(\.id), [ids[0]], "its own id, sent once")
        // Send all sends the one left, under its own id; the first is not sent again.
        XCTAssertTrue(r.model.sendAll())
        let all = await awayEventually(30) { link.delivered == ["first note", "second note"] && !r.model.sending }
        XCTAssertTrue(all)
        XCTAssertEqual(link.attempts.map(\.id), ids)
        await idle(r)
        let left = await kept(r)
        XCTAssertEqual(left, [])
    }

    // MARK: the engine at home

    private func enrolled() async -> (AwayKeyStore, AwayChatController, OrderedTransport) {
        let house = FakeAwayHouse()
        let keys = AwayKeyStore()
        keys.keep(await fakeEnrolment(house: house, server: Self.server))
        let transport = OrderedTransport(house: house)
        let c = AwayChatController(keys: keys, transport: transport, version: "1.6.0", server: { Self.server },
                                   stopDelay: 0.05)
        return (keys, c, transport)
    }

    func testAtHomeTheEngineRunsOnlyForTheUnsentChatAndStopsWhenItCloses() async throws {
        let (_, c, _) = await enrolled()
        XCTAssertTrue(c.atHome)
        // The ordinary away chat is not for home.
        c.chatOpened()
        XCTAssertFalse(c.running)
        c.chatClosed()
        // The unsent chat is: it gets a link and a connection.
        c.chatOpenedForUnsentAtHome()
        XCTAssertTrue(c.running)
        XCTAssertNotNil(c.link)
        let ready = await awayEventually(30) { c.phase == .ready }
        XCTAssertTrue(ready, "phase \(c.phase)")
        c.chatClosed()
        let stopped = await awayEventually(30) { !c.running }
        XCTAssertTrue(stopped, "closing it at home stops the engine at once")
    }

    func testAtHomeAPhoneWithoutKeysHasNoEngineForIt() async throws {
        let keys = AwayKeyStore()
        let c = AwayChatController(keys: keys, transport: OrderedTransport(house: FakeAwayHouse()), version: "1.6.0",
                                   server: { Self.server })
        c.chatOpenedForUnsentAtHome()
        XCTAssertFalse(c.running)
        XCTAssertNil(c.link)
    }

    // MARK: at home: another house, a wipe, a missed close

    private static let otherServer = "http://192.168.1.30:6369"
    private var otherHouse: FakeAwayHouse?

    private func keepOther(_ keys: AwayKeyStore) async {
        keys.keep(await fakeEnrolment(house: otherHouse ?? FakeAwayHouse(), server: Self.otherServer))
    }

    /// Keys for the first house and a saved house that can be switched. (The
    /// phone holds one enrolment: the other house's keys are `keepOther`.)
    private func twoHouses() async -> (AwayKeyStore, AwayChatController, Locked<String>) {
        let house = FakeAwayHouse()
        let keys = AwayKeyStore()
        keys.keep(await fakeEnrolment(house: house, server: Self.server))
        otherHouse = house
        let saved = Locked(Self.server)
        let c = AwayChatController(keys: keys, transport: OrderedTransport(house: house), version: "1.6.0",
                                   server: { saved.withLock { $0 } }, stopDelay: 0.05)
        return (keys, c, saved)
    }

    func testAtHomeSwitchingHouseClosesTheScreenAndStartsNothingForTheOther() async throws {
        let (keys, c, saved) = await twoHouses()
        c.chatOpenedForUnsentAtHome()
        XCTAssertTrue(c.running)
        saved.withLock { $0 = Self.otherServer }
        await keepOther(keys)   // the other house has keys of its own
        c.serverMovedAtHome()
        XCTAssertFalse(c.unsentAtHome)
        let stopped = await awayEventually(30) { !c.running }
        XCTAssertTrue(stopped)
        // A later look at the rule (the app leaving and returning) never starts Tor for the other house.
        c.activeChanged(false)
        c.activeChanged(true)
        XCTAssertFalse(c.running, "the other house has keys, but nobody opened its screen")
        XCTAssertNil(c.link)
    }

    func testAtHomeTheRuleItselfNeverRunsForAnotherHouseThanTheScreenWasOpenedFor() async throws {
        let (keys, c, saved) = await twoHouses()
        c.chatOpenedForUnsentAtHome()
        XCTAssertTrue(c.running)
        saved.withLock { $0 = Self.otherServer }   // switched, and nothing told the controller
        await keepOther(keys)
        c.activeChanged(false)
        let stopped = await awayEventually(30) { !c.running }
        XCTAssertTrue(stopped)
        c.activeChanged(true)
        XCTAssertFalse(c.running)
    }

    func testAtHomeAWipeOfTheKeysClosesTheScreen() async throws {
        let (keys, c, _) = await twoHouses()
        c.chatOpenedForUnsentAtHome()
        XCTAssertTrue(c.running)
        _ = keys.wipe(server: Self.server)
        c.keysChanged()
        XCTAssertFalse(c.unsentAtHome)
        let stopped = await awayEventually(30) { !c.running }
        XCTAssertTrue(stopped)
        XCTAssertFalse(c.wanted)
    }

    func testAtHomeAMissedCloseCannotLeaveTheEngineUpWhenTheAwayChatOpens() async throws {
        let (_, c, _) = await twoHouses()
        c.chatOpenedForUnsentAtHome()
        XCTAssertTrue(c.unsentAtHome)
        c.chatOpened()   // the away chat's own open, no close in between
        XCTAssertFalse(c.unsentAtHome)
        let stopped = await awayEventually(30) { !c.running }
        XCTAssertTrue(stopped, "at home the away chat's open doesn't want the engine")
        c.chatClosed()
    }

    func testAtHomeKeysReplacedAtTheSameHouseCloseTheScreenAndMoveTheEpoch() async throws {
        let (keys, c, _) = await twoHouses()
        c.chatOpenedForUnsentAtHome()
        XCTAssertTrue(c.running)
        let before = c.keysEpoch
        // Set up again at the same house: enrolled stays true, the keys are new.
        keys.keep(await fakeEnrolment(house: FakeAwayHouse(), server: Self.server))
        c.keysChanged()
        XCTAssertEqual(c.keysEpoch, before + 1, "the screen watches this")
        XCTAssertFalse(c.unsentAtHome)
        XCTAssertFalse(c.wanted)
        let stopped = await awayEventually(30) { !c.running }
        XCTAssertTrue(stopped)
    }
}
