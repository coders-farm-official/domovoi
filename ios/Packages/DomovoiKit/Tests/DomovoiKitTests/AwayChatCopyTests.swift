import CryptoKit
import Foundation
import XCTest
@testable import DomovoiKit

/// The saved copy of the away chat list and of the chats opened
/// (``AwayChatCopy``): kept from a fetch that worked, shown while the house
/// can't be reached, sealed on disk, wiped with the keys.
@MainActor
final class AwayChatCopyTests: XCTestCase {

    nonisolated static let server = "http://192.168.1.20:6369"
    /// Typed, so the clock sums below stay quick for the type checker.
    nonisolated static let minute: Int64 = 60 * 1000
    nonisolated static let hour: Int64 = 60 * minute
    nonisolated static let day: Int64 = 24 * hour
    typealias ManualWaits = AwayRetryTests.ManualWaits

    /// A house that answers a list and a history while `up`, and can't be reached otherwise.
    final class CopyLink: ChatAwayLink, @unchecked Sendable {
        private let lock = NSLock()
        private var _up = true
        private var _threads: [ChatThread] = []
        private var _messages: [Int64: [ChatMessage]] = [:]
        private var _sent: [(id: String, chat: Int64?)] = []
        private var _delivered = 0
        var up: Bool { get { lock.withLock { _up } } set { lock.withLock { _up = newValue } } }
        var threadRows: [ChatThread] { get { lock.withLock { _threads } } set { lock.withLock { _threads = newValue } } }
        func setMessages(_ id: Int64, _ m: [ChatMessage]) { lock.withLock { _messages[id] = m } }
        var attempts: [(id: String, chat: Int64?)] { lock.withLock { _sent } }
        var delivered: Int { lock.withLock { _delivered } }
        func threads(archived: Bool) async throws -> ChatThreadList {
            guard up else { throw AwayTransportError.unreachable("no route") }
            return ChatThreadList(threads: threadRows.filter { $0.archived == archived })
        }
        func messages(_ chatID: Int64) async throws -> ChatMessageList {
            guard up else { throw AwayTransportError.unreachable("no route") }
            let rows = lock.withLock { _messages[chatID] ?? [] }
            let thread = lock.withLock { _threads.first { $0.id == chatID } }
            return ChatMessageList(messages: rows, thread: thread)
        }
        func send(chatID: Int64?, clientID: String, text: String, picture: AwayPicture?) async throws -> AwaySendStart {
            try await send(chatID: chatID, clientID: clientID, text: text, picture: picture, writing: {})
        }
        func send(chatID: Int64?, clientID: String, text: String, picture: AwayPicture?,
                  writing: @escaping @Sendable () -> Void) async throws -> AwaySendStart {
            lock.withLock { _sent.append((clientID, chatID)) }
            guard up else { throw AwayTransportError.unreachable("no route") }
            lock.withLock { _delivered += 1 }
            return AwaySendStart(chatID: chatID ?? 5, messageID: 1, events: AsyncThrowingStream { c in
                c.yield(ServerEvent(name: "done", data: #"{"id":2,"role":"assistant","content":"ok"}"#))
                c.finish()
            })
        }
        func resume(_ chatID: Int64) async throws -> AsyncThrowingStream<ServerEvent, Error>? { nil }
        func cancel(_ chatID: Int64) async throws -> Bool { true }
        func lookup(chatID: Int64, messageID: Int64, decision: String) async throws -> AwaySendStart { throw AwayErr(code: "not_found") }
        func retryStretch(_ on: Bool) {}
        func probe() async throws { if !up { throw AwayTransportError.unreachable("no route") } }
    }

    /// What survives the app being closed: the folders and the keys.
    final class Phone: @unchecked Sendable {
        let dirKept = FileManager.default.temporaryDirectory.appendingPathComponent("copy-kept-\(UUID().uuidString)", isDirectory: true)
        let dirCopy = FileManager.default.temporaryDirectory.appendingPathComponent("copy-copy-\(UUID().uuidString)", isDirectory: true)
        let keychain = InMemoryKeychain()
        let copyKeychain = InMemoryKeychain()
        let salts = InMemoryKeychain()
        let awayKeychain = InMemoryKeychain()
        let now = Locked<Int64>(1_800_000_000_000)
        var clock: Int64 { get { now.withLock { $0 } } set { now.withLock { $0 = newValue } } }
        func enrol(_ keys: AwayKeyStore, noise: Data = NoiseKeyPair.generate().privateKey) -> AwayEnrolment {
            let e = AwayEnrolment(server: AwayChatCopyTests.server, torAuthPrivate: NoiseKeyPair.generate().privateKey,
                                  noisePrivate: noise, onion: String(repeating: "a", count: 56) + ".onion", port: 80,
                                  houseNoisePublic: NoiseKeyPair.generate().publicKey, proto: 1)
            XCTAssertTrue(keys.keep(e))
            return e
        }
        deinit {
            try? FileManager.default.removeItem(at: dirKept)
            try? FileManager.default.removeItem(at: dirCopy)
        }
    }

    private struct Rig {
        let phone: Phone
        let keys: AwayKeyStore
        let container: AppContainer
        let store: InMemoryShellStore
        let link: CopyLink
        let waits: ManualWaits
        let model: ChatModel
        var copy: AwayChatCopy { container.awayCopy }
    }

    private func rig(_ phone: Phone = Phone(), link: CopyLink = CopyLink(), keys: AwayKeyStore? = nil, enrolled: Bool = true,
                     shared: Locked<Bool> = Locked(false)) -> Rig {
        let keys = keys ?? AwayKeyStore(items: phone.awayKeychain)
        if enrolled && keys.enrolment(for: Self.server) == nil { _ = phone.enrol(keys) }
        let waits = ManualWaits()
        let store = InMemoryShellStore(serverURL: Self.server, token: "household-abc")
        let kept = AwayKeptStore(dir: phone.dirKept, sealer: KeychainAwayKeptSealer(items: phone.keychain),
                                 identity: { _ in "SHA256:aaa" }, clock: { [phone] in phone.clock }, saltItems: phone.salts)
        let copy = AwayChatCopy(dir: phone.dirCopy, sealer: KeychainAwayKeptSealer(items: phone.copyKeychain),
                                clock: { [phone] in phone.clock })
        let container = AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(),
                                     clock: { 0 }, configuration: StubURLProtocol.session(timeout: 1),
                                     awayKeys: keys, awayKept: kept, awayCopy: copy)
        kept.setIdentity { _ in "SHA256:aaa" }
        let m = ChatModel(in: container, deviceID: "ios-1", pins: ChatPinBook(place: SavedStateBox()), wait: waits.sleeper,
                          nowMs: { [phone] in phone.clock }, sharedScreen: { shared.withLock { $0 } })
        m.awayJitter = { 1 }
        m.useAway(link)
        return Rig(phone: phone, keys: keys, container: container, store: store, link: link, waits: waits, model: m)
    }

    private static func chat(_ id: Int64, _ title: String, archived: Bool = false) -> ChatThread {
        ChatThread(id: id, title: title, updatedAt: "2026-12-28T10:00:00", messageCount: 2, lastSnippet: "snippet \(title)", archived: archived)
    }

    private static func said(_ id: Int64, _ role: String, _ text: String) -> ChatMessage {
        ChatMessage(id: id, role: role, content: text, createdAt: "2026-12-28T10:00:00")
    }

    private func onlineLink() -> CopyLink {
        let link = CopyLink()
        link.threadRows = [Self.chat(5, "shopping"), Self.chat(6, "garden"), Self.chat(7, "old plans", archived: true)]
        link.setMessages(5, [Self.said(1, "user", "need oat milk"), Self.said(2, "assistant", "added oat milk to the list")])
        return link
    }

    /// The copy as saved so far, after the queues have run.
    private func saved(_ r: Rig) async -> AwayCopySnapshot? {
        await r.copy.submit { _ in () }.value
        return await r.copy.submit { $0.load(Self.server) }.value
    }

    /// An app launch on a phone that already saved a copy: new objects over the same files and keys.
    private func relaunch(_ phone: Phone, link: CopyLink) -> Rig { rig(phone, link: link) }

    // MARK: 1. a fetch saves a copy

    func testAnAwayFetchSavesTheListAndTheOpenedChat() async throws {
        let r = rig(link: onlineLink())
        r.model.open(thread: 5, title: "shopping")
        await awayExpect("the list and the chat were read") { r.model.rows.count == 2 && r.model.transcript.messages.count == 2 }
        let snap = await awaitSaved(r) { $0.open != nil && $0.archived != nil && $0.chat(5) != nil }
        XCTAssertEqual(snap?.open?.threads.map(\.title), ["shopping", "garden"])
        XCTAssertEqual(snap?.archived?.threads.map(\.title), ["old plans"])
        XCTAssertEqual(snap?.chat(5)?.messages.map(\.content), ["need oat milk", "added oat milk to the list"])
        XCTAssertNil(snap?.chat(6), "a chat that was never opened keeps no messages")
        r.model.stop()
    }

    func testNothingIsKeptWhenChatFromAwayIsNotSetUp() async throws {
        let r = rig(link: onlineLink(), enrolled: false)
        r.model.open(thread: 5, title: "shopping")
        await awayExpect("read") { r.model.transcript.messages.count == 2 }
        let snap = await saved(r)
        XCTAssertNil(snap)
        XCTAssertFalse(FileManager.default.fileExists(atPath: r.phone.dirCopy.path), "no file was made")
        r.model.stop()
    }

    func testAChatKeepsOnlyItsNewestThirtyMessages() async throws {
        let link = onlineLink()
        link.setMessages(5, (1...45).map { Self.said(Int64($0), $0 % 2 == 0 ? "assistant" : "user", "line \($0)") })
        let r = rig(link: link)
        r.model.open(thread: 5, title: "shopping")
        let snap = await awaitSaved(r) { $0.chat(5) != nil }
        XCTAssertEqual(snap?.chat(5)?.messages.count, AwayChatCopy.maxMessagesPerChat)
        XCTAssertEqual(snap?.chat(5)?.messages.first?.content, "line 16")
        XCTAssertEqual(snap?.chat(5)?.messages.last?.content, "line 45")
        r.model.stop()
    }

    // MARK: 2. offline shows the copy and the line

    func testOfflineTheSavedListAndChatShowUnderOnePlainLine() async throws {
        let phone = Phone()
        let first = rig(phone, link: onlineLink())
        first.model.open(thread: 5, title: "shopping")
        _ = await awaitSaved(first) { $0.open != nil && $0.archived != nil && $0.chat(5) != nil }
        first.model.stop()

        phone.clock += 5 * Self.minute
        let down = onlineLink()
        down.up = false
        let r = relaunch(phone, link: down)
        await awayExpect("the saved list shows") { r.model.rows.count == 2 }
        XCTAssertEqual(r.model.rows.map(\.title), ["shopping", "garden"].sorted { a, b in r.model.rows.map(\.title).firstIndex(of: a)! < r.model.rows.map(\.title).firstIndex(of: b)! })
        XCTAssertEqual(r.model.savedCopyLine(linkUp: false), "Saved copy from 5m ago. New messages will show when you're back online.")
        XCTAssertEqual(r.model.archivedRows.map(\.title), ["old plans"])
        r.model.open(thread: 5, title: "shopping")
        await awayExpect("the saved messages show") { r.model.transcript.messages.map(\.content) == ["need oat milk", "added oat milk to the list"] }
        XCTAssertNotNil(r.model.savedChatLine)
        XCTAssertTrue(r.model.composerOffered, "the composer is there")
        r.model.stop()
    }

    func testTheCopyIsNotShownOnASharedScreen() async throws {
        let phone = Phone()
        let first = rig(phone, link: onlineLink())
        _ = await awaitSaved(first) { $0.open != nil }
        first.model.stop()
        let down = onlineLink(); down.up = false
        let r = rig(phone, link: down, shared: Locked(true))
        await awayExpect("copy read") { r.model.savedCopy != nil }
        XCTAssertTrue(r.model.rows.isEmpty)
        XCTAssertNil(r.model.savedCopyLine(linkUp: false))
        r.model.stop()
    }

    // MARK: 3. sending offline into a saved chat

    func testSendingOfflineIntoASavedChatGoesToTheOutboxForThatChatAndIsNotDelivered() async throws {
        let phone = Phone()
        let first = rig(phone, link: onlineLink())
        first.model.open(thread: 5, title: "shopping")
        _ = await awaitSaved(first) { $0.chat(5) != nil }
        first.model.stop()

        let down = onlineLink(); down.up = false
        let r = relaunch(phone, link: down)
        await awayExpect("list") { r.model.rows.count == 2 }
        r.model.open(thread: 5, title: "shopping")
        await awayExpect("saved messages") { r.model.transcript.messages.count == 2 }
        XCTAssertTrue(r.model.send("and eggs"))
        let kept = await awaitKept(r) { $0.contains { $0.text == "and eggs" } }
        XCTAssertEqual(kept.first { $0.text == "and eggs" }?.chatId, 5, "waits under the chat it was written in")
        XCTAssertEqual(down.delivered, 0, "nothing reached the house")
        // After the app is closed the message is back, unsent, with its tap to send.
        r.model.stop()
        let again = relaunch(phone, link: down)
        again.model.open(thread: 5, title: "shopping")
        await awayExpect("not sent shows") { again.model.transcript.messages.contains { $0.content == "and eggs" && $0.notSent != nil } }
        XCTAssertEqual(down.delivered, 0)
        again.model.stop()
    }

    // MARK: 4. wipes

    private func assertWiped(_ r: Rig, _ what: String, file: StaticString = #filePath, line: UInt = #line) async {
        await r.copy.submit { _ in () }.value
        let snap = await r.copy.submit { $0.load(Self.server) }.value
        XCTAssertNil(snap, "\(what): the copy is empty", file: file, line: line)
        XCTAssertFalse(FileManager.default.fileExists(atPath: r.phone.dirCopy.appendingPathComponent("copy").path),
                       "\(what): no file left", file: file, line: line)
    }

    private func savedRig() async -> Rig {
        let r = rig(link: onlineLink())
        r.model.open(thread: 5, title: "shopping")
        _ = await awaitSaved(r) { $0.open != nil && $0.chat(5) != nil }
        r.model.stop()
        return r
    }

    func testTurningChatFromAwayOffOrForgettingTheHouseWipesIt() async throws {
        let r = await savedRig()
        XCTAssertTrue(r.keys.wipe(server: Self.server))
        await assertWiped(r, "keys wiped for the house")
    }

    func testTheKeysGoingForAnyReasonWipesIt() async throws {
        let r = await savedRig()
        // The re-enrolment path keeps the unsent messages; the saved copy goes anyway.
        _ = r.keys.wipe(server: Self.server, keepMessages: true)
        await assertWiped(r, "keys removed, messages kept")
    }

    func testSettingUpAgainWipesTheOldCopyAtOnce() async throws {
        let r = await savedRig()
        _ = r.phone.enrol(r.keys)   // keep(): new keys replace the old ones
        XCTAssertFalse(FileManager.default.fileExists(atPath: r.phone.dirCopy.appendingPathComponent("copy").path),
                       "gone at once, not at the next load")
        await assertWiped(r, "enrolment replaced")
    }

    func testAnOldCopyWithTheWrongBindingIsDeletedBeforeAnyTextIsDecoded() async throws {
        let r = await savedRig()
        // Same file, but the person is now someone else, and nothing wiped: it must not even open.
        let sealerSpy = KeychainAwayKeptSealer(items: r.phone.copyKeychain)
        let bytes = try Data(contentsOf: r.phone.dirCopy.appendingPathComponent("copy"))
        r.container.attachAwayCopyPerson { _ in "99" }
        let e = try XCTUnwrap(r.keys.enrolment(for: Self.server))
        let was = AwayChatCopy.sealContext(house: Self.server, binding: AwayChatCopy.binding(of: e, pin: "", person: nil))
        let now = AwayChatCopy.sealContext(house: Self.server, binding: AwayChatCopy.binding(of: e, pin: "", person: "99"))
        XCTAssertNoThrow(try sealerSpy.open(bytes, context: was))
        XCTAssertThrowsError(try sealerSpy.open(bytes, context: now), "the binding is in the AAD")
        let snap = await r.copy.submit { $0.load(Self.server) }.value
        XCTAssertNil(snap)
        await assertWiped(r, "other binding")
    }

    func testTheTokenBeingDroppedWipesIt() async throws {
        let r = await savedRig()
        r.store.setToken("household-abc", for: Self.server)
        r.store.setToken(nil, for: Self.server)   // the token for the house goes
        await assertWiped(r, "token dropped")
    }

    func testSwitchingToAnotherHouseWipesIt() async throws {
        let r = await savedRig()
        r.keys.activeServerIs("http://192.168.1.30:6369")
        await assertWiped(r, "another house became the active one")
    }

    /// The house's own `revoked` goodbye, heard by the real ``AwayModel`` over
    /// the same key store the container wired (not `houseGone` called by hand).
    func testTheHouseSayingRevokedWipesIt() async throws {
        let house = FakeAwayHouse { m in
            m.json["op"] as? String == "away.leave" ? [(.houseBye, 0, #"{"code":"revoked"}"#, false)] : []
        }
        let phone = Phone()
        let keys = AwayKeyStore(items: phone.awayKeychain)
        let enrolment = await fakeEnrolment(house: house, server: Self.server)
        XCTAssertTrue(keys.keep(enrolment))
        let r = rig(phone, link: onlineLink(), keys: keys)
        r.model.open(thread: 5, title: "shopping")
        _ = await awaitSaved(r) { $0.open != nil && $0.chat(5) != nil }
        r.model.stop()
        let (m, _) = awayModel(house, keys: keys)
        m.controller.homeChanged(atHome: false)
        await m.turnOff()
        await assertWiped(r, "revoked")
        XCTAssertNil(keys.enrolment, "the keys went with it")
    }

    /// The house's `away_off` goodbye over the away link empties the copy; the keys stay (M1).
    func testTheHouseSayingAwayOffOverTheLinkWipesIt() async throws {
        let house = FakeAwayHouse { m in
            m.json["op"] as? String == "away.leave" ? [(.houseBye, 0, #"{"code":"away_off"}"#, false)] : []
        }
        let phone = Phone()
        let keys = AwayKeyStore(items: phone.awayKeychain)
        let enrolment = await fakeEnrolment(house: house, server: Self.server)
        XCTAssertTrue(keys.keep(enrolment))
        let r = rig(phone, link: onlineLink(), keys: keys)
        r.model.open(thread: 5, title: "shopping")
        _ = await awaitSaved(r) { $0.open != nil && $0.chat(5) != nil }
        r.model.stop()
        let (m, _) = awayModel(house, keys: keys)
        m.controller.homeChanged(atHome: false)
        await m.turnOff()
        await assertWiped(r, "away_off over the link")
        XCTAssertNotNil(keys.enrolment, "chat being off at the house is not this phone leaving")
    }

    /// A status read at home that says `away_off` (a recheck) empties the copy (M1).
    func testTheHouseSayingAwayOffAtHomeOnARecheckWipesIt() async throws {
        let house = FakeAwayHouse()
        let phone = Phone()
        let keys = AwayKeyStore(items: phone.awayKeychain)
        let enrolment = await fakeEnrolment(house: house, server: Self.server)
        XCTAssertTrue(keys.keep(enrolment))
        let r = rig(phone, link: onlineLink(), keys: keys)
        r.model.open(thread: 5, title: "shopping")
        _ = await awaitSaved(r) { $0.open != nil && $0.chat(5) != nil }
        r.model.stop()
        let calls = AwayCalls()
        calls.answer("GET /api/away/status", #"{"house":"away_off","enrolled":true,"state":null}"#)
        let (m, _) = awayModel(house, keys: keys, calls: calls)
        m.controller.homeChanged(atHome: true)
        await m.checkAtHome(force: true)
        await assertWiped(r, "away_off on a recheck at home")
    }

    /// An `away_off` heard from another house (a stale session's late goodbye) leaves this
    /// house's copy alone; one from this house wipes it.
    func testAnAwayOffFromAnotherHouseLeavesTheCopyAlone() async throws {
        let r = await savedRig()
        r.keys.houseAwayOff?("http://192.168.1.99:6369")
        await r.copy.submit { _ in () }.value
        XCTAssertNotNil(r.copy.load(Self.server), "another house's word does not wipe this one's copy")
        r.keys.houseAwayOff?(Self.server)
        await assertWiped(r, "away_off from this house")
    }

    /// A status that says the house is on leaves the copy alone (M1 must not over-wipe).
    func testTheHouseSayingOnLeavesTheCopy() async throws {
        let house = FakeAwayHouse()
        let phone = Phone()
        let keys = AwayKeyStore(items: phone.awayKeychain)
        let enrolment = await fakeEnrolment(house: house, server: Self.server)
        XCTAssertTrue(keys.keep(enrolment))
        let r = rig(phone, link: onlineLink(), keys: keys)
        r.model.open(thread: 5, title: "shopping")
        _ = await awaitSaved(r) { $0.open != nil && $0.chat(5) != nil }
        r.model.stop()
        let calls = AwayCalls()
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":true,"state":null}"#)
        let (m, _) = awayModel(house, keys: keys, calls: calls)
        m.controller.homeChanged(atHome: true)
        await m.checkAtHome(force: true)
        await r.copy.submit { _ in () }.value
        XCTAssertTrue(FileManager.default.fileExists(atPath: phone.dirCopy.appendingPathComponent("copy").path))
    }

    /// A removal that fails once leaves the file; the key goes with it unless
    /// a save was made after the wipe. `background` queues the second half, so
    /// a save can come in between.
    private func stuckRig(_ phone: Phone, failures: Int = 1) -> (AwayChatCopy, KeychainAwayKeptSealer) {
        let left = Locked(failures)
        let sealer = KeychainAwayKeptSealer(items: phone.copyKeychain)
        let copy = AwayChatCopy(
            dir: phone.dirCopy, sealer: sealer, binding: { _ in "b" }, clock: { [phone] in phone.clock },
            background: true,
            removeFile: { url in
                let skip = left.withLock { (n: inout Int) -> Bool in
                    if url.lastPathComponent == "copy", n > 0 { n -= 1; return true }
                    return false
                }
                if skip { return }
                try? FileManager.default.removeItem(at: url)
            }
        )
        return (copy, sealer)
    }

    func testASaveRightAfterAWipeThatLeftTheFileStuckKeepsItsKey() async throws {
        let phone = Phone()
        let (copy, _) = stuckRig(phone)
        let list = ChatThreadList(threads: [Self.chat(5, "shopping")])
        XCTAssertTrue(copy.saveList(Self.server, archived: false, list, wipesSeen: copy.wipes))
        // Hold the queue so the wipe's second half waits behind this.
        let gate = DispatchSemaphore(value: 0)
        copy.submit { _ in _ = gate.wait(timeout: .now() + 20) }
        copy.forget()   // the file is stuck (removal failed once); finishWipe is queued
        XCTAssertTrue(FileManager.default.fileExists(atPath: phone.dirCopy.appendingPathComponent("copy").path), "stuck")
        XCTAssertTrue(copy.saveList(Self.server, archived: false, list, wipesSeen: copy.wipes), "a save after the wipe")
        gate.signal()
        await copy.submit { _ in () }.value
        XCTAssertEqual(copy.load(Self.server)?.open?.threads.map(\.title), ["shopping"],
                       "finishWipe saw a newer write and left the key alone")
    }

    func testAWipeThatLeftTheFileStuckDropsTheKeyAndTheFile() async throws {
        let phone = Phone()
        let (copy, sealer) = stuckRig(phone)
        let list = ChatThreadList(threads: [Self.chat(5, "shopping")])
        XCTAssertTrue(copy.saveList(Self.server, archived: false, list, wipesSeen: copy.wipes))
        let bytes = try Data(contentsOf: phone.dirCopy.appendingPathComponent("copy"))
        copy.forget()
        await copy.submit { _ in () }.value
        XCTAssertFalse(FileManager.default.fileExists(atPath: phone.dirCopy.appendingPathComponent("copy").path))
        XCTAssertNil(copy.load(Self.server))
        // The key is gone: what was on disk can't be opened any more.
        XCTAssertThrowsError(try sealer.open(bytes, context: AwayChatCopy.sealContext(house: ServerCredentials.normalize(Self.server), binding: "b")))
    }

    func testACopyReadBeforeAWipeIsNeverShownAfterIt() async throws {
        let phone = Phone()
        let first = rig(phone, link: onlineLink())
        _ = await awaitSaved(first) { $0.open != nil }
        first.model.stop()
        let down = onlineLink(); down.up = false
        let r = relaunch(phone, link: down)
        r.copy.forget()   // before the model's read can be applied
        await r.copy.submit { _ in () }.value
        try? await Task.sleep(for: .milliseconds(100))
        XCTAssertNil(r.model.savedCopy, "a read that began before the wipe is dropped")
        XCTAssertTrue(r.model.rows.isEmpty)
        r.model.stop()
    }

    func testAChangedHouseIdentityNeverReadsTheOldCopy() async throws {
        let phone = Phone()
        let store = InMemoryShellStore(serverURL: Self.server, token: "t")
        let key = try XCTUnwrap(IdentityGate.pinKey(Self.server))
        store.pin(key, ServerIdentity.Pin(publicKey: "k1", fingerprint: "SHA256:one"))
        let keys = AwayKeyStore(items: phone.awayKeychain)
        let e = phone.enrol(keys)
        let copy = AwayChatCopy(dir: phone.dirCopy, sealer: KeychainAwayKeptSealer(items: phone.copyKeychain), clock: { phone.clock })
        let pin = Locked("SHA256:one")
        copy.setBinding { _ in AwayChatCopy.binding(of: e, pin: pin.withLock { $0 }) }
        XCTAssertTrue(copy.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(5, "shopping")]), wipesSeen: copy.wipes))
        XCTAssertNotNil(copy.load(Self.server))
        pin.withLock { $0 = "SHA256:two" }
        XCTAssertNil(copy.load(Self.server))
        XCTAssertFalse(FileManager.default.fileExists(atPath: phone.dirCopy.appendingPathComponent("copy").path))
    }

    func testThePhoneChangingHandsWipesIt() async throws {
        let r = await savedRig()
        r.container.awayCopy.forgetAll()
        await assertWiped(r, "not me")
    }

    func testAFetchThatBeganBeforeAWipeNeverWritesAfterIt() async throws {
        let quiet = onlineLink()
        quiet.up = false   // the model's own reads save nothing
        let r = rig(link: quiet)
        let seen = r.copy.wipes
        r.copy.forget()
        XCTAssertFalse(r.copy.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(5, "shopping")]), wipesSeen: seen))
        await assertWiped(r, "late write")
        r.model.stop()
    }

    func testACopyOlderThanSevenDaysIsDropped() async throws {
        let r = await savedRig()
        XCTAssertEqual(AwayChatCopy.keepDays, 7)
        r.phone.clock += (AwayChatCopy.keepDays + 1) * Self.day
        await assertWiped(r, "expired")
    }

    func testAChangeOfThePersonSignedInWipesIt() async throws {
        for change in [("another person is picked", "8" as String?), ("the person signs out", nil)] {
            let r = rig(link: onlineLink())
            let person = Locked<String?>("7")
            r.container.attachAwayCopyPerson { _ in person.withLock { $0 } }
            r.model.open(thread: 5, title: "shopping")
            _ = await awaitSaved(r) { $0.open != nil && $0.chat(5) != nil }
            r.model.stop()
            person.withLock { $0 = change.1 }
            let snap = await r.copy.submit { $0.load(Self.server) }.value
            XCTAssertNil(snap, "\(change.0): another person never reads it")
            await assertWiped(r, change.0)
        }
    }

    func testTheCopyIsBoundToThePersonAndSurvivesTheSamePerson() async throws {
        let r = rig(link: onlineLink())
        let person = Locked<String?>("7")
        r.container.attachAwayCopyPerson { _ in person.withLock { $0 } }
        r.model.open(thread: 5, title: "shopping")
        _ = await awaitSaved(r) { $0.open != nil }
        r.model.stop()
        let again = await r.copy.submit { $0.load(Self.server) }.value
        XCTAssertNotNil(again)
    }

    func testAChatDeletedAtTheHouseDisappearsFromTheCopy() async throws {
        let phone = Phone()
        let first = rig(phone, link: onlineLink())
        first.model.open(thread: 5, title: "shopping")
        _ = await awaitSaved(first) { $0.open != nil && $0.archived != nil && $0.chat(5) != nil }
        first.model.stop()
        let link = onlineLink()
        link.threadRows = [Self.chat(6, "garden")]   // chat 5 and 7 were deleted
        let r = relaunch(phone, link: link)
        let snap = await awaitSaved(r) { $0.open?.threads.map(\.id) == [6] && $0.archived?.threads.isEmpty == true }
        XCTAssertNil(snap?.chat(5), "its saved messages went with it")
        XCTAssertEqual(snap?.open?.threads.map(\.title), ["garden"], "replaced outright, not merged")
        r.model.stop()
    }

    func testTheCopyStaysUnderItsSizeCapDroppingTheOldestReadChatsFirst() async throws {
        let quiet = onlineLink(); quiet.up = false
        let r = rig(link: quiet)
        let copy = r.copy
        let list = ChatThreadList(threads: (1...25).map { Self.chat(Int64($0), "chat \($0)") })
        XCTAssertTrue(copy.saveList(Self.server, archived: false, list, wipesSeen: copy.wipes))
        let big = String(repeating: "x", count: 7_900)
        for id in 1...25 {
            r.phone.clock += 1000
            let msgs = (1...30).map { Self.said(Int64($0), "user", big) }
            XCTAssertTrue(copy.saveChat(Self.server, id: Int64(id), ChatMessageList(messages: msgs), wipesSeen: copy.wipes))
        }
        let snap = try XCTUnwrap(copy.load(Self.server))
        XCTAssertLessThanOrEqual(snap.chats.count, AwayChatCopy.maxChats)
        XCTAssertNotNil(snap.chat(25), "the newest read stays")
        XCTAssertNil(snap.chat(1), "the oldest read went")
        let bytes = try JSONEncoder().encode(snap)
        XCTAssertLessThanOrEqual(bytes.count, AwayChatCopy.maxJSONChars)
        r.model.stop()
    }

    func testEachChatsMessagesExpireSevenDaysAfterThatChatWasReadAndAListReadRenewsNone() async throws {
        let quiet = onlineLink(); quiet.up = false
        let r = rig(link: quiet)
        let c = r.copy
        let day: Int64 = 24 * 60 * 60 * 1000
        let list = ChatThreadList(threads: [Self.chat(5, "shopping"), Self.chat(6, "garden")])
        XCTAssertTrue(c.saveList(Self.server, archived: false, list, wipesSeen: c.wipes))
        XCTAssertTrue(c.saveList(Self.server, archived: true, ChatThreadList(), wipesSeen: c.wipes))
        XCTAssertTrue(c.saveChat(Self.server, id: 5, ChatMessageList(messages: [Self.said(1, "user", "old")]), wipesSeen: c.wipes))
        r.phone.clock += 5 * day
        XCTAssertTrue(c.saveChat(Self.server, id: 6, ChatMessageList(messages: [Self.said(1, "user", "new")]), wipesSeen: c.wipes))
        r.phone.clock += 3 * day   // chat 5 was read 8 days ago, chat 6 3 days ago, the list 8 days ago
        XCTAssertTrue(c.saveList(Self.server, archived: false, list, wipesSeen: c.wipes))   // renews the list, not the chats
        let snap = try XCTUnwrap(c.load(Self.server))
        XCTAssertNil(snap.chat(5), "its messages expired")
        XCTAssertNotNil(snap.chat(6))
    }

    func testAFutureSavedAtIsClampedToNow() async throws {
        let quiet = onlineLink(); quiet.up = false
        let r = rig(link: quiet)
        XCTAssertTrue(r.copy.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(5, "shopping")]), wipesSeen: r.copy.wipes))
        let day: Int64 = 24 * 60 * 60 * 1000
        r.phone.clock -= 40 * day   // the clock was set back a long way
        let snap = r.copy.load(Self.server)
        XCTAssertNotNil(snap, "a stamp from the future counts as now: not expired")
        r.phone.clock += 48 * day
        XCTAssertNil(r.copy.load(Self.server))
    }

    func testClippingCountsScalarsNotCharacters() {
        let family = String(repeating: "👨‍👩‍👧‍👦", count: 3)   // 3 Characters, 21 scalars
        XCTAssertEqual(AwayChatCopy.clip(family, 10).unicodeScalars.count, 11, "10 scalars and an ellipsis")
        XCTAssertEqual(AwayChatCopy.clip("short", 10), "short")
    }

    func testTheListsCountInTheSizeCap() async throws {
        let quiet = onlineLink(); quiet.up = false
        let r = rig(link: quiet)
        let huge = String(repeating: "t", count: 190)
        let rows = (1...200).map { ChatThread(id: Int64($0), title: huge + "\($0)", lastSnippet: String(repeating: "s", count: 190)) }
        // A cap so low that the lists alone exceed it.
        let phone = r.phone
        let tight = AwayChatCopy(dir: phone.dirCopy.appendingPathComponent("tight"), sealer: KeychainAwayKeptSealer(items: InMemoryKeychain()),
                                 binding: { _ in "b" }, clock: { phone.clock }, maxJSONChars: 20_000)
        XCTAssertTrue(tight.saveList(Self.server, archived: false, ChatThreadList(threads: rows), wipesSeen: tight.wipes))
        let snap = try XCTUnwrap(tight.load(Self.server))
        XCTAssertLessThan(snap.open?.threads.count ?? 999, 200, "the oldest rows went")
        XCTAssertLessThanOrEqual(try JSONEncoder().encode(snap).count, 20_000)
        XCTAssertEqual(snap.open?.threads.first?.id, 1, "the newest rows stay")
    }

    func testArchivingAChatMovesItsRowAndKeepsItsMessages() async throws {
        let quiet = onlineLink(); quiet.up = false
        let r = rig(link: quiet)
        let c = r.copy
        XCTAssertTrue(c.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(5, "shopping")]), wipesSeen: c.wipes))
        XCTAssertTrue(c.saveList(Self.server, archived: true, ChatThreadList(), wipesSeen: c.wipes))
        XCTAssertTrue(c.saveChat(Self.server, id: 5, ChatMessageList(messages: [Self.said(1, "user", "kept")]), wipesSeen: c.wipes))
        XCTAssertTrue(c.moveThread(Self.server, id: 5, archived: true, wipesSeen: c.wipes))
        var snap = try XCTUnwrap(c.load(Self.server))
        XCTAssertEqual(snap.open?.threads.map(\.id), [])
        XCTAssertEqual(snap.archived?.threads.map(\.id), [5])
        XCTAssertEqual(snap.chat(5)?.messages.map(\.content), ["kept"])
        // Archived elsewhere between two reads: the pair of reads still keeps its messages.
        XCTAssertTrue(c.saveList(Self.server, archived: false, ChatThreadList(), wipesSeen: c.wipes))
        XCTAssertTrue(c.saveList(Self.server, archived: true, ChatThreadList(threads: [Self.chat(5, "shopping", archived: true)]), wipesSeen: c.wipes))
        snap = try XCTUnwrap(c.load(Self.server))
        XCTAssertEqual(snap.chat(5)?.messages.map(\.content), ["kept"])
        XCTAssertTrue(c.moveThread(Self.server, id: 5, archived: false, wipesSeen: c.wipes))
        snap = try XCTUnwrap(c.load(Self.server))
        XCTAssertEqual(snap.open?.threads.map(\.id), [5])
        XCTAssertEqual(snap.archived?.threads.map(\.id), [])
    }

    func testAnyChangeOfThePersonWipesAtOnce() {
        let watch = AwayCopyPersonWatch()
        func who(_ id: Int?, ann: Int = 0, admin: Bool = false, server: String = AwayChatCopyTests.server) -> PersonIdentity {
            PersonIdentity(server: server, personID: id, admin: admin, ownerAnnouncements: ann)
        }
        XCTAssertFalse(watch.moved(to: who(7)), "the first one only sets the baseline")
        XCTAssertFalse(watch.moved(to: who(7, admin: true)), "an admin sign-in is not another person")
        XCTAssertFalse(watch.moved(to: who(7, ann: 1)), "the house repeating who owns the phone moves nothing")
        XCTAssertFalse(watch.moved(to: who(7, ann: 2)), "nor an echo")
        XCTAssertTrue(watch.moved(to: who(8)), "another person is picked")
        XCTAssertTrue(watch.moved(to: who(nil)), "the person signs out")
        XCTAssertFalse(watch.moved(to: who(8)), "nobody to somebody is not a wipe: the file's binding covers it")
        XCTAssertFalse(watch.moved(to: who(8, server: "http://192.168.1.30:6369")), "another house sets a baseline")
    }

    // MARK: the shell's own observer

    private func shellWithCopy(person: Int?) -> (ShellModel, DeviceOwnerBook, Phone, AwayChatCopy) {
        let phone = Phone()
        let keys = AwayKeyStore(items: phone.awayKeychain)
        _ = phone.enrol(keys)
        let copy = AwayChatCopy(dir: phone.dirCopy, sealer: KeychainAwayKeptSealer(items: phone.copyKeychain),
                                clock: { [phone] in phone.clock })
        let store = InMemoryShellStore(serverURL: Self.server, token: "household-abc")
        let container = AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(),
                                     clock: { 0 }, configuration: StubURLProtocol.session(timeout: 1),
                                     awayKeys: keys, awayCopy: copy)
        let book = DeviceOwnerBook(place: SavedStateBox(), vault: ClaimKeyVault(items: InMemoryKeychain()))
        if let person {
            book.rememberDeviceOwner(DeviceOwner(id: person, name: "Alex", claimedAt: "2026-11-01T00:00:00Z"),
                                     claimKey: "alex-key-AAAAAAAAA", for: Self.server)
        }
        let shell = ShellModel(
            container: container,
            deviceSelf: { DeviceSelf(deviceID: "ios-1", name: "iPhone", userAgent: "ua") },
            listeners: PlayerListenerStore(place: SavedStateBox()), owners: book, serverAnsweredAtStart: true
        )
        return (shell, book, phone, copy)
    }

    func testAColdStartWithAStoredOwnerNeverWipesTheCopy() async throws {
        // Launch: the scope first carries the house with nobody read yet ...
        let (shell, book, phone, copy) = shellWithCopy(person: nil)
        shell.personIdentityMayHaveMoved()
        XCTAssertNil(shell.container.personScope.current.personID)
        XCTAssertFalse(shell.container.personScope.current.server.isEmpty)
        // ... then the owner the phone stored is read (the binding is that person's).
        book.rememberDeviceOwner(DeviceOwner(id: 3, name: "Alex", claimedAt: "2026-11-01T00:00:00Z"),
                                 claimKey: "alex-key-AAAAAAAAA", for: Self.server)
        let list = ChatThreadList(threads: [Self.chat(5, "shopping")])
        XCTAssertTrue(copy.saveList(Self.server, archived: false, list, wipesSeen: copy.wipes))
        let wipes = copy.wipes
        shell.ownersChanged()
        XCTAssertEqual(shell.container.personScope.current.personID, 3, "the scope did move, through the shell's observer")
        XCTAssertEqual(copy.wipes, wipes, "reading the stored owner is not a person change")
        XCTAssertEqual(copy.load(Self.server)?.open?.threads.map(\.title), ["shopping"])
        XCTAssertTrue(FileManager.default.fileExists(atPath: phone.dirCopy.appendingPathComponent("copy").path))
    }

    func testARealSignOutWipesTheCopyThroughTheShellsObserver() async throws {
        let (shell, book, phone, copy) = shellWithCopy(person: 3)
        let list = ChatThreadList(threads: [Self.chat(5, "shopping")])
        XCTAssertTrue(copy.saveList(Self.server, archived: false, list, wipesSeen: copy.wipes))
        shell.personIdentityMayHaveMoved()   // 3 is the person signed in
        XCTAssertEqual(shell.container.personScope.current.personID, 3)
        let wipes = copy.wipes
        book.rememberDeviceOwner(nil, claimKey: nil, for: Self.server)
        shell.ownersChanged()
        XCTAssertNil(shell.container.personScope.current.personID)
        XCTAssertEqual(copy.wipes, wipes + 1, "signed out: wiped")
        XCTAssertFalse(FileManager.default.fileExists(atPath: phone.dirCopy.appendingPathComponent("copy").path))
    }

    func testTheLineWaitsForTheLinkOrAFailedReadNotTheFirstFetch() async throws {
        let phone = Phone()
        let first = rig(phone, link: onlineLink())
        _ = await awaitSaved(first) { $0.open != nil }
        first.model.stop()
        let down = onlineLink(); down.up = false
        let r = relaunch(phone, link: down)
        await awayExpect("saved copy read") { r.model.rows.count == 2 }
        XCTAssertNotNil(r.model.savedCopyLine(linkUp: false), "the link isn't up")
        await awayExpect("the read failed") { r.model.savedCopyLine(linkUp: true) != nil }
        r.model.stop()
    }

    // MARK: 5. sealed

    func testNothingOnDiskIsInTheClear() async throws {
        let r = await savedRig()
        _ = await saved(r)
        let files = try FileManager.default.contentsOfDirectory(atPath: r.phone.dirCopy.path)
        XCTAssertEqual(files, ["copy"], "one file, no temp file left")
        let bytes = try Data(contentsOf: r.phone.dirCopy.appendingPathComponent("copy"))
        XCTAssertGreaterThan(bytes.count, 100)
        for word in ["oat milk", "shopping", "garden", "old plans", "snippet", "2026-12-28", "192.168"] {
            XCTAssertNil(bytes.range(of: Data(word.utf8)), "\(word) is in the clear on disk")
        }
        // It does open under its own key and nowhere else.
        let other = KeychainAwayKeptSealer(items: InMemoryKeychain())
        XCTAssertThrowsError(try other.open(bytes, context: Data("x".utf8)))
        let own = KeychainAwayKeptSealer(items: r.phone.copyKeychain)
        let e = try XCTUnwrap(r.keys.enrolment(for: Self.server))
        let context = AwayChatCopy.sealContext(house: Self.server, binding: AwayChatCopy.binding(of: e, pin: "", person: nil))
        XCTAssertNoThrow(try own.open(bytes, context: context))
        XCTAssertThrowsError(try own.open(bytes, context: Data("another-file".utf8)), "bound to its own context")
    }

    func testTheTypeNeverPrintsWords() {
        let t = AwayCopyThread(Self.chat(5, "secret title"))
        let m = AwayCopyMessage(Self.said(1, "user", "secret words"))
        XCTAssertFalse("\(t) \(m) \(String(reflecting: m))".contains("secret"))
    }

    func testASavedLetterPhotoReplyKeepsItsModelRoleAndVisionModel() throws {
        let reply = ChatMessage(
            id: 7, role: "assistant", content: "It says hello", model: "explainer",
            createdAt: "2026-12-28T10:00:00",
            stats: ChatStats(modelRole: "letter", visionModel: "reader-vision"),
            docReadNothing: true)
        let data = try JSONEncoder().encode(AwayCopyMessage(reply))
        let back = try JSONDecoder().decode(AwayCopyMessage.self, from: data).message
        XCTAssertEqual(back.stats?.modelRole, "letter")
        XCTAssertEqual(back.stats?.visionModel, "reader-vision")
        XCTAssertEqual(back.model, "explainer")
        XCTAssertTrue(back.docReadNothing)
    }

    func testAnOldSavedMessageWithoutTheNewFieldsStillLoads() throws {
        let old = Data("""
        {"id":3,"role":"assistant","content":"hi","model":"m","createdAt":"2026-12-28T10:00:00","errorCode":"boom","pictures":1}
        """.utf8)
        let m = try JSONDecoder().decode(AwayCopyMessage.self, from: old).message
        XCTAssertEqual(m.id, 3)
        XCTAssertEqual(m.stats?.errorCode, "boom")
        XCTAssertNil(m.stats?.modelRole)
        XCTAssertNil(m.stats?.visionModel)
        XCTAssertFalse(m.docReadNothing)
        XCTAssertEqual(m.images.count, 1)
    }

    func testASavedMessageWithNoStatsFieldsHasNoStats() throws {
        let plain = Data("""
        {"id":4,"role":"assistant","content":"hi","model":"m","createdAt":"2026-12-28T10:00:00","pictures":0}
        """.utf8)
        XCTAssertNil(try JSONDecoder().decode(AwayCopyMessage.self, from: plain).message.stats)
    }

    // MARK: orphans, moves

    private func seededCopy(_ phone: Phone) -> AwayChatCopy {
        AwayChatCopy(dir: phone.dirCopy, sealer: KeychainAwayKeptSealer(items: phone.copyKeychain),
                     binding: { _ in "b" }, clock: { [phone] in phone.clock })
    }

    func testADeletedChatsTextGoesAtTheNextArchivedReadNotAfterAWeek() throws {
        let phone = Phone()
        let c = seededCopy(phone)
        let msgs = ChatMessageList(messages: [Self.said(1, "user", "private words")])
        XCTAssertTrue(c.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(5, "a"), Self.chat(6, "b")]), wipesSeen: c.wipes))
        XCTAssertTrue(c.saveChat(Self.server, id: 5, msgs, wipesSeen: c.wipes))
        XCTAssertTrue(c.saveChat(Self.server, id: 6, msgs, wipesSeen: c.wipes))
        // Chat 5 is deleted at the house; the open list is read alone, long after the archived one.
        phone.clock += Self.hour
        XCTAssertTrue(c.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(6, "b")]), wipesSeen: c.wipes))
        XCTAssertNotNil(c.load(Self.server)?.chat(5), "kept until the archived list says where it went")
        phone.clock += 1000
        XCTAssertTrue(c.saveList(Self.server, archived: true, ChatThreadList(), wipesSeen: c.wipes))
        let snap = try XCTUnwrap(c.load(Self.server))
        XCTAssertNil(snap.chat(5), "gone at the archived read")
        XCTAssertNotNil(snap.chat(6))
    }

    func testASavedChatWithNoListYetSurvivesALoadAndTheListSaveAfterIt() throws {
        let phone = Phone()
        let c = seededCopy(phone)
        let msgs = ChatMessageList(messages: [Self.said(1, "user", "one"), Self.said(2, "assistant", "two")])
        XCTAssertTrue(c.saveChat(Self.server, id: 5, msgs, wipesSeen: c.wipes))
        let first = try XCTUnwrap(c.load(Self.server), "a chat alone is a copy")
        XCTAssertNil(first.open)
        XCTAssertNil(first.archived)
        XCTAssertEqual(first.chat(5)?.messages.count, 2)
        XCTAssertTrue(FileManager.default.fileExists(atPath: phone.dirCopy.appendingPathComponent("copy").path))
        // The archived list lands first: chat 5 is not in it, but the open list isn't saved yet.
        XCTAssertTrue(c.saveList(Self.server, archived: true, ChatThreadList(), wipesSeen: c.wipes))
        XCTAssertNotNil(c.load(Self.server)?.chat(5), "no open list yet: nothing says chat 5 is gone")
        XCTAssertTrue(c.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(5, "a")]), wipesSeen: c.wipes))
        let both = try XCTUnwrap(c.load(Self.server))
        XCTAssertEqual(both.open?.threads.map(\.id), [5])
        XCTAssertEqual(both.chat(5)?.messages.count, 2)
    }

    func testAnOrphanedChatsTextGoesAfterADayWithoutAnArchivedRead() throws {
        let phone = Phone()
        let c = seededCopy(phone)
        let msgs = ChatMessageList(messages: [Self.said(1, "user", "private words")])
        XCTAssertTrue(c.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(5, "a"), Self.chat(6, "b")]), wipesSeen: c.wipes))
        XCTAssertTrue(c.saveChat(Self.server, id: 5, msgs, wipesSeen: c.wipes))
        phone.clock += Self.hour
        XCTAssertTrue(c.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(6, "b")]), wipesSeen: c.wipes))
        phone.clock += 23 * Self.hour
        XCTAssertTrue(c.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(6, "b")]), wipesSeen: c.wipes))
        XCTAssertNotNil(c.load(Self.server)?.chat(5), "23 hours after it was first missed: still kept")
        phone.clock += 2 * Self.hour
        XCTAssertNil(c.load(Self.server)?.chat(5), "past 24 hours it is not even read back")
        XCTAssertTrue(c.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(6, "b")]), wipesSeen: c.wipes))
        XCTAssertNil(c.load(Self.server)?.chat(5))
    }

    func testMovingARowThatIsNotThereWritesNothing() throws {
        let phone = Phone()
        let c = seededCopy(phone)
        XCTAssertFalse(c.moveThread(Self.server, id: 9, archived: true, wipesSeen: c.wipes))
        XCTAssertFalse(FileManager.default.fileExists(atPath: phone.dirCopy.appendingPathComponent("copy").path), "no file made for it")
        XCTAssertTrue(c.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(5, "a")]), wipesSeen: c.wipes))
        let file = phone.dirCopy.appendingPathComponent("copy")
        let before = try Data(contentsOf: file)
        XCTAssertFalse(c.moveThread(Self.server, id: 9, archived: true, wipesSeen: c.wipes))
        XCTAssertEqual(try Data(contentsOf: file), before, "the sealed file was not rewritten")
    }

    /// A home model on the rig's container, with the PATCH answering `status`.
    private func archiveAtHome(status: Int, seed: Rig) async throws -> AwayCopySnapshot? {
        StubURLProtocol.dispatch { request in
            let items = URLComponents(url: request.url ?? URL(fileURLWithPath: "/"), resolvingAgainstBaseURL: false)
            let path = items?.path ?? ""
            let challenge = items?.queryItems?.first { $0.name == "challenge" }?.value
            switch (request.httpMethod ?? "GET", path) {
            case ("GET", "/api/health"): return .json((try? TestIdentity.real.healthBody(challenge: challenge)) ?? "{}")
            case ("PATCH", _): return .json(status == 200 ? "{}" : #"{"detail":"no"}"#, status: status)
            default: return .json(#"{"threads":[]}"#)
            }
        }
        seed.store.trustServer(Self.server, identity: TestIdentity.real.pin)
        let list = ChatThreadList(threads: [Self.chat(5, "shopping")])
        XCTAssertTrue(seed.copy.saveList(Self.server, archived: false, list, wipesSeen: seed.copy.wipes))
        XCTAssertTrue(seed.copy.saveList(Self.server, archived: true, ChatThreadList(), wipesSeen: seed.copy.wipes))
        let home = ChatModel(in: seed.container, deviceID: "ios-1", pins: ChatPinBook(place: SavedStateBox()))
        home.setArchived(ChatRow(id: "5", title: "shopping"), true)
        try? await Task.sleep(for: .milliseconds(400))
        await seed.copy.submit { _ in () }.value
        return seed.copy.load(Self.server)
    }

    func testTheRowMovesOnlyOnceTheHouseHasTakenTheArchive() async throws {
        let quiet = onlineLink(); quiet.up = false
        let failed = try await archiveAtHome(status: 500, seed: rig(link: quiet))
        XCTAssertEqual(failed?.open?.threads.map(\.id), [5], "the PATCH failed: nothing moved")
        XCTAssertEqual(failed?.archived?.threads.map(\.id), [])
        let ok = try await archiveAtHome(status: 200, seed: rig(link: quiet))
        XCTAssertEqual(ok?.open?.threads.map(\.id), [])
        XCTAssertEqual(ok?.archived?.threads.map(\.id), [5], "the house took it: moved")
    }

    func testAwayTheHouseTakesNoArchiveSoNothingMoves() async throws {
        let r = await savedRig()
        let wipes = r.copy.wipes
        r.model.setArchived(ChatRow(id: "5", title: "shopping"), true)
        try? await Task.sleep(for: .milliseconds(200))
        await r.copy.submit { _ in () }.value
        XCTAssertEqual(r.copy.wipes, wipes)
        let snap = r.copy.load(Self.server)
        XCTAssertTrue(snap?.open?.threads.contains { $0.id == 5 } == true, "away, the row stays where the house has it")
    }

    // MARK: owner announcement, disk trim, person on the list

    private func announce(_ shell: ShellModel, owner: String) {
        shell.deviceOwnerEventArrived(StateEvent(
            type: "device_owner_changed",
            frame: #"{"type":"device_owner_changed","device_id":"ios-1","owner_person_id":\#(owner)}"#))
    }

    func testTheOwnerAnnouncementNamingAnotherPersonWipesAtOnceEvenIfTheReReadFails() async throws {
        let (shell, _, phone, copy) = shellWithCopy(person: 3)
        let list = ChatThreadList(threads: [Self.chat(5, "shopping")])
        XCTAssertTrue(copy.saveList(Self.server, archived: false, list, wipesSeen: copy.wipes))
        let wipes = copy.wipes
        announce(shell, owner: "3")   // our own id again: a repeat or an echo
        XCTAssertEqual(copy.wipes, wipes, "the same id moves nothing")
        XCTAssertNotNil(copy.load(Self.server))
        announce(shell, owner: "4")   // A's phone now belongs to B; no stub answers the re-read
        XCTAssertEqual(copy.wipes, wipes + 1, "wiped by the announcement itself")
        XCTAssertFalse(FileManager.default.fileExists(atPath: phone.dirCopy.appendingPathComponent("copy").path))
        XCTAssertNil(copy.load(Self.server), "A's copy can't be loaded")
    }

    /// The house names another person's chats than the one this phone holds: the copy is
    /// wiped and the app is told once to ask whose the phone is (Android's onPersonMismatch) (L4).
    func testAListForAnotherPersonAsksWhoseThePhoneIsOnce() async throws {
        let phone = Phone()
        let copy = AwayChatCopy(dir: phone.dirCopy, sealer: KeychainAwayKeptSealer(items: phone.copyKeychain),
                                binding: { _ in "b" }, clock: { [phone] in phone.clock })
        copy.setBoundPerson { _ in "3" }
        let asked = Locked<[String]>([])
        copy.setPersonMismatch { house in asked.withLock { $0.append(house) } }
        let other = ChatThreadList(threads: [Self.chat(5, "a")], person: .id(4))
        XCTAssertFalse(copy.saveList(Self.server, archived: false, other, wipesSeen: copy.wipes))
        XCTAssertEqual(asked.withLock { $0 }, [ServerCredentials.normalize(Self.server)])
        XCTAssertFalse(copy.saveList(Self.server, archived: false, other, wipesSeen: copy.wipes))
        XCTAssertEqual(asked.withLock { $0 }.count, 1, "the same disagreement does not ask again")
        // The person it is bound to: kept, and a later disagreement asks afresh.
        XCTAssertTrue(copy.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(5, "a")], person: .id(3)), wipesSeen: copy.wipes))
        XCTAssertFalse(copy.saveList(Self.server, archived: false, other, wipesSeen: copy.wipes))
        XCTAssertEqual(asked.withLock { $0 }.count, 2)
        // Nobody named, while a person is held, is a disagreement too; a house that says nothing is not.
        XCTAssertFalse(copy.saveList(Self.server, archived: false, ChatThreadList(threads: [], person: .nobody), wipesSeen: copy.wipes))
        XCTAssertEqual(asked.withLock { $0 }.count, 3)
        XCTAssertTrue(copy.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(5, "a")]), wipesSeen: copy.wipes))
        XCTAssertEqual(asked.withLock { $0 }.count, 3)
    }

    /// The shell wires that to a fresh registration, which is how it hears whose the phone is.
    func testTheShellRegistersAgainWhenTheHouseNamesAnotherPerson() async throws {
        let (shell, _, _, copy) = shellWithCopy(person: 3)
        let registered = Locked(0)
        StubURLProtocol.dispatch { request in
            if request.httpMethod == "POST", request.url?.path == "/api/devices/register" { registered.withLock { $0 += 1 } }
            return .json("{}")
        }
        _ = shell
        let other = ChatThreadList(threads: [Self.chat(5, "a")], person: .id(4))
        XCTAssertFalse(copy.saveList(Self.server, archived: false, other, wipesSeen: copy.wipes))
        let did = await awayEventually(5) { registered.withLock { $0 } >= 1 }
        XCTAssertTrue(did, "the phone asked the house whose it is")
    }

    func testAnExplicitNullOwnerAnnouncementWipesToo() async throws {
        let (shell, _, _, copy) = shellWithCopy(person: 3)
        XCTAssertTrue(copy.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(5, "a")]), wipesSeen: copy.wipes))
        announce(shell, owner: "null")
        XCTAssertNil(copy.load(Self.server))
    }

    /// The sealed file as plain text (opened under its own key).
    private func plainFile(_ phone: Phone) throws -> String? {
        let url = phone.dirCopy.appendingPathComponent("copy")
        guard let bytes = try? Data(contentsOf: url) else { return nil }
        let sealer = KeychainAwayKeptSealer(items: phone.copyKeychain)
        let plain = try sealer.open(bytes, context: AwayChatCopy.sealContext(house: ServerCredentials.normalize(Self.server), binding: "b"))
        return String(decoding: plain, as: UTF8.self)
    }

    func testWhatExpiredIsRewrittenOutOfTheFileNotOnlyHiddenFromTheReader() throws {
        let phone = Phone()
        let c = seededCopy(phone)
        let msgs = ChatMessageList(messages: [Self.said(1, "user", "private words")])
        XCTAssertTrue(c.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(5, "a"), Self.chat(6, "b")]), wipesSeen: c.wipes))
        XCTAssertTrue(c.saveChat(Self.server, id: 5, msgs, wipesSeen: c.wipes))
        phone.clock += Self.hour
        XCTAssertTrue(c.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(6, "b")]), wipesSeen: c.wipes))
        XCTAssertTrue(try XCTUnwrap(plainFile(phone)).contains("private words"), "kept while orphaned for less than a day")
        phone.clock += 25 * Self.hour
        XCTAssertNil(c.load(Self.server)?.chat(5))
        let after = try XCTUnwrap(plainFile(phone))
        XCTAssertFalse(after.contains("private words"), "gone from the decrypted file after a day")
        XCTAssertTrue(after.contains("\"b\""), "what is still live stays")
        // Everything expired: the file itself goes.
        phone.clock += 8 * Self.day
        XCTAssertNil(c.load(Self.server))
        XCTAssertFalse(FileManager.default.fileExists(atPath: phone.dirCopy.appendingPathComponent("copy").path))
    }

    func testTheListsPersonIsDecodedAbsentNullOrAnId() throws {
        func decode(_ json: String) throws -> AwayListPerson {
            try DomovoiClient.decode(Data(json.utf8), as: ChatThreadList.self).person
        }
        XCTAssertEqual(try decode(#"{"threads":[]}"#), .absent)
        XCTAssertEqual(try decode(#"{"threads":[],"person_id":null}"#), .nobody)
        XCTAssertEqual(try decode(#"{"threads":[],"person_id":7}"#), .id(7))
    }

    private func copyBound(to person: String?, _ phone: Phone) -> AwayChatCopy {
        let c = seededCopy(phone)
        c.setBoundPerson { _ in person }
        return c
    }

    func testAListForThePersonTheCopyIsBoundToIsKept() throws {
        let phone = Phone()
        let c = copyBound(to: "3", phone)
        XCTAssertTrue(c.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(5, "a")], person: .id(3)), wipesSeen: c.wipes))
        XCTAssertTrue(c.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(6, "b")], person: .id(3)), wipesSeen: c.wipes))
        XCTAssertEqual(c.load(Self.server)?.open?.threads.map(\.id), [6], "replaced outright, never merged")
    }

    func testAListForAnotherPersonWipesTheCopyBeforeSavingAnything() throws {
        let phone = Phone()
        let c = copyBound(to: "3", phone)
        let msgs = ChatMessageList(messages: [Self.said(1, "user", "private words")])
        XCTAssertTrue(c.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(5, "a")], person: .id(3)), wipesSeen: c.wipes))
        XCTAssertTrue(c.saveChat(Self.server, id: 5, msgs, wipesSeen: c.wipes))
        let wipes = c.wipes
        XCTAssertFalse(c.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(9, "his")], person: .id(4)), wipesSeen: wipes))
        XCTAssertEqual(c.wipes, wipes + 1)
        XCTAssertNil(c.load(Self.server), "nothing of the old person's, and nothing of this read, is kept")
        XCTAssertFalse(FileManager.default.fileExists(atPath: phone.dirCopy.appendingPathComponent("copy").path))
    }

    func testANullPersonWhileOneIsBoundWipesTheCopy() throws {
        let phone = Phone()
        let c = copyBound(to: "3", phone)
        XCTAssertTrue(c.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(5, "a")], person: .id(3)), wipesSeen: c.wipes))
        XCTAssertFalse(c.saveList(Self.server, archived: false, ChatThreadList(threads: [], person: .nobody), wipesSeen: c.wipes))
        XCTAssertNil(c.load(Self.server))
        // Nobody on both sides is no change.
        let free = copyBound(to: nil, Phone())
        XCTAssertTrue(free.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(5, "a")], person: .nobody), wipesSeen: free.wipes))
        XCTAssertNotNil(free.load(Self.server))
    }

    func testAListThatSaysNothingOfThePersonChangesNothing() throws {
        let phone = Phone()
        let c = copyBound(to: "3", phone)
        XCTAssertTrue(c.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(5, "a")]), wipesSeen: c.wipes))
        XCTAssertEqual(c.load(Self.server)?.open?.threads.map(\.id), [5])
    }

    // MARK: a wipe while the saved copy is on screen

    func testAWipeClearsTheSavedListAndLineAlreadyOnScreen() async throws {
        let phone = Phone()
        let first = rig(phone, link: onlineLink())
        _ = await awaitSaved(first) { $0.open != nil && $0.archived != nil }
        first.model.stop()
        let down = onlineLink(); down.up = false
        let r = relaunch(phone, link: down)
        await awayExpect("the saved list shows") { r.model.rows.count == 2 }
        XCTAssertNotNil(r.model.savedCopyLine(linkUp: false))
        r.copy.forget()   // e.g. the house said another person, or the keys went
        await awayExpect("the saved rows go") { r.model.rows.isEmpty && r.model.archivedRows.isEmpty }
        XCTAssertNil(r.model.savedCopyLine(linkUp: false), "and so does the line")
        r.model.stop()
    }

    func testAWipeTakesAnOpenSavedConversationBackToTheList() async throws {
        let phone = Phone()
        let first = rig(phone, link: onlineLink())
        first.model.open(thread: 5, title: "shopping")
        _ = await awaitSaved(first) { $0.open != nil && $0.chat(5) != nil }
        first.model.stop()
        let down = onlineLink(); down.up = false
        let r = relaunch(phone, link: down)
        await awayExpect("the list") { r.model.rows.count == 2 }
        r.model.open(thread: 5, title: "shopping")
        await awayExpect("the saved messages show") { r.model.savedChatShown }
        r.copy.forget()
        await awayExpect("back at the list") { !r.model.conversationOpen }
        XCTAssertTrue(r.model.transcript.messages.isEmpty, "none of the wiped messages stay drawn")
        XCTAssertNil(r.model.savedChatLine)
        r.model.stop()
    }

    func testAWipeLeavesAConversationWhoseLiveHistoryAlreadyLoaded() async throws {
        let r = rig(link: onlineLink())
        r.model.open(thread: 5, title: "shopping")
        await awayExpect("the house's history is drawn") { r.model.transcript.messages.count == 2 && !r.model.savedChatShown }
        r.copy.forget()
        try? await Task.sleep(for: .milliseconds(150))
        XCTAssertTrue(r.model.conversationOpen, "the live chat stays")
        XCTAssertEqual(r.model.transcript.messages.count, 2)
        r.model.stop()
    }

    // MARK: every page's person, history person, watchers

    private func people(_ pages: [[String: Any]]) throws -> AwayListPerson {
        var p = AwayChatClient.PagePeople()
        for page in pages { p.note(page) }
        var body: [String: Any] = ["threads": []]
        p.put(in: &body)
        let data = try JSONSerialization.data(withJSONObject: body)
        return try DomovoiClient.decode(data, as: ChatThreadList.self).person
    }

    func testPagesThatDisagreeOnThePersonAreMixed() throws {
        XCTAssertEqual(try people([["person_id": 3], ["person_id": 3]]), .id(3))
        XCTAssertEqual(try people([["person_id": NSNull()], ["person_id": NSNull()]]), .nobody)
        XCTAssertEqual(try people([["threads": []], ["threads": []]]), .absent)
        XCTAssertEqual(try people([["person_id": 3], ["person_id": 4]]), .mixed)
        XCTAssertEqual(try people([["person_id": 3], ["threads": []]]), .mixed, "only some pages say")
        XCTAssertEqual(try people([["threads": []], ["person_id": 3]]), .mixed)
        XCTAssertEqual(try people([["person_id": 3], ["person_id": NSNull()]]), .mixed)
    }

    func testAMixedListWipesTheCopyAndSavesNothing() throws {
        let phone = Phone()
        let c = copyBound(to: "3", phone)
        XCTAssertTrue(c.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(5, "a")], person: .id(3)), wipesSeen: c.wipes))
        XCTAssertFalse(c.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(5, "a")], person: .mixed), wipesSeen: c.wipes))
        XCTAssertNil(c.load(Self.server))
        XCTAssertFalse(FileManager.default.fileExists(atPath: phone.dirCopy.appendingPathComponent("copy").path))
    }

    func testAHistoryForAnotherPersonWipesTheCopyAndSavesNothing() throws {
        let phone = Phone()
        let c = copyBound(to: "3", phone)
        XCTAssertTrue(c.saveList(Self.server, archived: false, ChatThreadList(threads: [Self.chat(5, "a")], person: .id(3)), wipesSeen: c.wipes))
        let said = [Self.said(1, "user", "private words")]
        XCTAssertTrue(c.saveChat(Self.server, id: 5, ChatMessageList(messages: said, person: .id(3)), wipesSeen: c.wipes), "the same person")
        XCTAssertNotNil(c.load(Self.server)?.chat(5))
        XCTAssertTrue(c.saveChat(Self.server, id: 5, ChatMessageList(messages: said), wipesSeen: c.wipes), "a history that doesn't say is not checked")
        XCTAssertFalse(c.saveChat(Self.server, id: 5, ChatMessageList(messages: said, person: .id(4)), wipesSeen: c.wipes))
        XCTAssertNil(c.load(Self.server), "wiped")
        XCTAssertFalse(FileManager.default.fileExists(atPath: phone.dirCopy.appendingPathComponent("copy").path))
        let again = copyBound(to: "3", Phone())
        XCTAssertFalse(again.saveChat(Self.server, id: 5, ChatMessageList(messages: said, person: .nobody), wipesSeen: again.wipes), "null while bound")
        XCTAssertFalse(again.saveChat(Self.server, id: 5, ChatMessageList(messages: said, person: .mixed), wipesSeen: again.wipes))
    }

    func testAWatcherWhoseOwnerHasGoneIsDroppedAndALiveOneIsTold() {
        final class Owner {}
        let told = Locked(0)
        let c = seededCopy(Phone())
        var gone: Owner? = Owner()
        c.onWipe(owner: gone!) { told.withLock { $0 += 100 } }
        let live = Owner()
        c.onWipe(owner: live) { told.withLock { $0 += 1 } }
        gone = nil
        c.forget()
        XCTAssertEqual(told.withLock { $0 }, 1, "only the live owner is told")
        c.forget()
        XCTAssertEqual(told.withLock { $0 }, 2)
        withExtendedLifetime(live) {}
    }

    // MARK: 6. back online

    func testBackOnlineTheHousesListReplacesTheCopyAndTheLineGoes() async throws {
        let phone = Phone()
        let first = rig(phone, link: onlineLink())
        _ = await awaitSaved(first) { $0.open != nil && $0.archived != nil }
        first.model.stop()

        let link = onlineLink()
        link.up = false
        link.threadRows = [Self.chat(5, "shopping"), Self.chat(6, "garden"), Self.chat(8, "new one")]
        let r = relaunch(phone, link: link)
        await awayExpect("saved copy shows") { r.model.savedCopyLine(linkUp: false) != nil }
        link.up = true
        r.model.start()
        await awayExpect("the house's list is on screen") { r.model.rows.contains { $0.title == "new one" } }
        XCTAssertNil(r.model.savedCopyLine(linkUp: true), "the line goes away")
        let snap = await awaitSaved(r) { $0.open?.threads.contains { $0.title == "new one" } == true }
        XCTAssertEqual(snap?.open?.threads.count, 3, "the copy was replaced")
        r.model.stop()
    }

    // MARK: helpers

    private func awaitSaved(_ r: Rig, _ ready: @escaping @Sendable (AwayCopySnapshot) -> Bool) async -> AwayCopySnapshot? {
        var out: AwayCopySnapshot?
        let end = Date().addingTimeInterval(30)
        while Date() < end {
            await r.copy.submit { _ in () }.value
            out = await r.copy.submit { $0.load(Self.server) }.value
            if let out, ready(out) { return out }
            try? await Task.sleep(for: .milliseconds(10))
        }
        XCTFail("the copy never became ready")
        return out
    }

    private func awaitKept(_ r: Rig, _ ready: @escaping @Sendable ([KeptMessage]) -> Bool) async -> [KeptMessage] {
        var out: [KeptMessage] = []
        let end = Date().addingTimeInterval(30)
        while Date() < end {
            out = await r.container.awayKept.submit { $0.forHouse(Self.server) }.value
            if ready(out) { return out }
            try? await Task.sleep(for: .milliseconds(10))
        }
        XCTFail("the message never reached the outbox")
        return out
    }
}
