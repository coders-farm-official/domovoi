import CryptoKit
import Foundation
import XCTest
@testable import DomovoiKit

/// A value behind a lock, shareable with closures (a `Mutex` can't be captured).
final class Locked<T>: @unchecked Sendable {
    private let lock = NSLock()
    private var value: T
    init(_ value: T) { self.value = value }
    func withLock<R>(_ body: (inout T) -> R) -> R { lock.lock(); defer { lock.unlock() }; return body(&value) }
}

/// The away outbox's store (`AwayKeptStore`): messages that never reached the
/// house, kept sealed on the phone. Mirrors Android's `AwayKeptStoreTest`.
final class AwayKeptStoreTests: XCTestCase {

    static let house = "http://192.168.1.20:6369"
    static let other = "http://192.168.1.21:6369"

    /// A sealer that can be told to fail, like a locked phone or a full disk.
    final class FlakySealer: AwayKeptSealer, @unchecked Sendable {
        let inner: any AwayKeptSealer
        private let lock = NSLock()
        private var _failSeal = false
        private var _failOpen = false
        var failSeal: Bool { get { lock.withLock { _failSeal } } set { lock.withLock { _failSeal = newValue } } }
        var failOpen: Bool { get { lock.withLock { _failOpen } } set { lock.withLock { _failOpen = newValue } } }
        init(_ inner: any AwayKeptSealer) { self.inner = inner }
        func seal(_ plain: Data, context: Data) throws -> Data {
            if failSeal { throw AwayKeptSealError.unavailable }
            return try inner.seal(plain, context: context)
        }
        func open(_ sealed: Data, context: Data) throws -> Data {
            if failOpen { throw AwayKeptSealError.unavailable }
            return try inner.open(sealed, context: context)
        }
        func dropKey() { inner.dropKey() }
    }

    final class Harness: @unchecked Sendable {
        let dir: URL
        let keychain = InMemoryKeychain()
        let salts = InMemoryKeychain()
        let creates = Locked<[(String, [FileAttributeKey: Any])]>([])
        let clockMs = Locked<Int64>(1_800_000_000_000)
        let pins = Locked<[String: String]>([AwayKeptStoreTests.house: "SHA256:aaa", AwayKeptStoreTests.other: "SHA256:bbb"])
        let logs = Locked<[String]>([])
        let sealer: FlakySealer

        init() {
            dir = FileManager.default.temporaryDirectory
                .appendingPathComponent("away-outbox-test-\(UUID().uuidString)", isDirectory: true)
            sealer = FlakySealer(KeychainAwayKeptSealer(items: keychain))
        }

        deinit { try? FileManager.default.removeItem(at: dir) }

        var now: Int64 { get { clockMs.withLock { $0 } } set { clockMs.withLock { $0 = newValue } } }

        /// A store over the same folder and key: what the next run of the app sees.
        func store(background: Bool = false, sealer other: (any AwayKeptSealer)? = nil) -> AwayKeptStore {
            AwayKeptStore(
                dir: dir, sealer: other ?? sealer,
                identity: { [pins] house in pins.withLock { $0[house] } },
                clock: { [clockMs] in clockMs.withLock { $0 } },
                log: { [logs] line in logs.withLock { $0.append(line) } },
                background: background,
                saltItems: salts,
                createFile: { [creates] path, data, attributes in
                    creates.withLock { $0.append((URL(fileURLWithPath: path).lastPathComponent, attributes)) }
                    return FileManager.default.createFile(atPath: path, contents: data, attributes: attributes)
                }
            )
        }

        /// The name a house's marker has (it is salted: this install's own).
        func marker(_ house: String) -> String { store().markerName(house)! }
        func aheadFiles() -> [String] { files().filter { $0.hasPrefix("ahead-") } }

        func files() -> [String] { ((try? FileManager.default.contentsOfDirectory(atPath: dir.path)) ?? []).sorted() }
    }

    private func message(_ id: String, _ text: String = "hello", house: String = house, chat: Int64? = 5,
                         at: Int64? = nil, h: Harness) -> KeptMessage {
        KeptMessage(house: house, clientId: id, text: text, queuedAt: at ?? h.now, chatId: chat, chatTitle: "shopping")
    }

    private func make() -> (Harness, AwayKeptStore) {
        let h = Harness()
        return (h, h.store())
    }

    // MARK: seal and open

    func testKeptMessagesAreSealedOnDiskAndOpenInTheNextRun() {
        let (h, s) = make()
        XCTAssertEqual(s.keep(message("id-1", "buy oat milk", h: h)), .kept(pictureKept: false))
        let index = try! Data(contentsOf: h.dir.appendingPathComponent("index"))
        XCTAssertNil(index.range(of: Data("oat milk".utf8)), "words are never in the file as they are")
        XCTAssertNil(index.range(of: Data("shopping".utf8)))
        XCTAssertNil(index.range(of: Data(Self.house.utf8)))
        let next = h.store()
        XCTAssertEqual(next.forHouse(Self.house).map(\.text), ["buy oat milk"])
        XCTAssertEqual(next.forChat(Self.house, 5).first?.clientId, "id-1")
        XCTAssertEqual(next.forChat(Self.house, nil).count, 0, "keyed by chat")
        XCTAssertEqual(next.forHouse(Self.other).count, 0, "keyed by house")
    }

    func testABlobAnotherKeySealedIsGoneForGoodAndTheStoreStartsEmpty() {
        let (h, s) = make()
        s.keep(message("id-1", h: h))
        let stranger = AwayKeptStore(
            dir: h.dir, sealer: KeychainAwayKeptSealer(items: InMemoryKeychain()),
            identity: { _ in "SHA256:aaa" }, clock: { h.now }
        )
        // A key that was never made here: nothing opens, and it is wiped.
        XCTAssertEqual(stranger.forHouse(Self.house), [])
        XCTAssertFalse(h.files().contains("index"))
        // And the store still takes new messages.
        XCTAssertEqual(stranger.keep(message("id-2", h: h)), .kept(pictureKept: false))
    }

    func testAKeyThatCantBeReadJustNowNeverOverwritesWhatIsThere() {
        let (h, s) = make()
        s.keep(message("id-1", h: h))
        let locked = h.store()
        h.sealer.failOpen = true
        XCTAssertEqual(locked.keep(message("id-2", h: h)), .failed, "unreadable: nothing is written over it")
        XCTAssertNil(locked.forHouse(Self.house).first)
        h.sealer.failOpen = false
        XCTAssertEqual(h.store().forHouse(Self.house).map(\.clientId), ["id-1"])
    }

    func testTheKeyIsThePersistedAndItsKeychainClassIsTheAwayKeysOwn() {
        // The real attributes: this-device-only, after-unlock-while-unlocked (the away keys'
        // class), never synchronised, and under a service of its own.
        let away = AwayKeychain().addAttributes(account: "x", secret: Data([1]))
        let outbox = AwayKeychain(service: KeychainAwayKeptSealer.service).addAttributes(account: "seal-key", secret: Data([1]))
        XCTAssertEqual(outbox[kSecAttrAccessible as String] as? String, kSecAttrAccessibleWhenUnlockedThisDeviceOnly as String)
        XCTAssertEqual(outbox[kSecAttrAccessible as String] as? String, away[kSecAttrAccessible as String] as? String)
        XCTAssertEqual(outbox[kSecAttrSynchronizable as String] as? Bool, false)
        XCTAssertEqual(outbox[kSecUseDataProtectionKeychain as String] as? Bool, true)
        XCTAssertEqual(outbox[kSecAttrService as String] as? String, "org.codersfarm.domovoi.away-outbox")
        XCTAssertNotEqual(outbox[kSecAttrService as String] as? String, away[kSecAttrService as String] as? String)
        XCTAssertEqual(away[kSecAttrService as String] as? String, AwayKeychain.service, "the away keys are unchanged")
    }

    func testTheKeyIsMadeOnceAndReused() throws {
        let (h, s) = make()
        s.keep(message("id-1", h: h))
        XCTAssertEqual(h.keychain.accounts, ["seal-key"])
        let first = try h.keychain.get(account: "seal-key")
        h.store().keep(message("id-2", h: h))
        XCTAssertEqual(try h.keychain.get(account: "seal-key"), first)
        XCTAssertEqual(first?.count, 32)
    }

    func testTheFolderIsOutOfBackupsAndNothingBackedUpHoldsAName() throws {
        let (h, s) = make()
        s.keep(message("id-1", h: h))
        let values = try h.dir.resourceValues(forKeys: [.isExcludedFromBackupKey])
        XCTAssertEqual(values.isExcludedFromBackup, true)
        // No file name carries an address or a chat title.
        for name in h.files() {
            XCTAssertFalse(name.contains("192.168"), name)
            XCTAssertFalse(name.contains("shopping"), name)
        }
    }

    func testAMessageNeverDescribesItself() {
        let m = KeptMessage(house: Self.house, clientId: "id-secret", text: "private words", queuedAt: 1, chatTitle: "private title")
        for text in ["\(m)", String(reflecting: m), m.description, m.debugDescription] {
            XCTAssertFalse(text.contains("private"), text)
            XCTAssertFalse(text.contains("id-secret"), text)
            XCTAssertFalse(text.contains("192.168"), text)
        }
    }

    // MARK: bounds

    func testTheFiftyFirstMessageIsNotKeptAndNothingOldGoesAway() {
        let (h, s) = make()
        for i in 0..<AwayKeptStore.maxMessages { XCTAssertEqual(s.keep(message("id-\(i)", "m\(i)", h: h)), .kept(pictureKept: false)) }
        XCTAssertEqual(s.keep(message("id-new", "newest", h: h)), .full)
        let kept = s.forHouse(Self.house)
        XCTAssertEqual(kept.count, 50)
        XCTAssertFalse(kept.contains { $0.clientId == "id-new" })
        XCTAssertTrue(kept.contains { $0.clientId == "id-0" }, "the oldest is still there")
        // A message already kept can still be updated when full.
        XCTAssertEqual(s.keep(message("id-3", "m3", h: h)), .kept(pictureKept: false))
    }

    func testOneMessageIsAtMostThe32000CharacterWireLimit() {
        let (h, s) = make()
        let ok = String(repeating: "a", count: 32_000)
        XCTAssertEqual(s.keep(message("id-1", ok, h: h)), .kept(pictureKept: false))
        XCTAssertEqual(AwayKeptStore.maxTextUnits, 64_000, "UTF-16 units: two a character at most")
        let tooLong = String(repeating: "a", count: AwayKeptStore.maxTextUnits + 1)
        XCTAssertEqual(s.keep(message("id-2", tooLong, h: h)), .failed)
    }

    func testAllTheWordsTogetherAreAtMost256000UTF16Units() {
        let (h, s) = make()
        let big = String(repeating: "b", count: 60_000)
        for i in 0..<4 { XCTAssertEqual(s.keep(message("id-\(i)", big, h: h)), .kept(pictureKept: false)) }   // 240,000
        XCTAssertEqual(s.keep(message("id-4", big, h: h)), .full, "300,000 would not fit")
        XCTAssertEqual(s.keep(message("id-5", String(repeating: "c", count: 16_000), h: h)), .kept(pictureKept: false), "exactly 256,000")
        XCTAssertEqual(s.keep(message("id-6", "x", h: h)), .full)
        XCTAssertEqual(s.forHouse(Self.house).count, 5)
    }

    func testFivePicturesAtMostOneMiBEachAndAPictureThatDoesntFitLeavesTheWords() {
        let (h, s) = make()
        let jpeg = Data(repeating: 7, count: 1000)
        for i in 0..<5 { XCTAssertEqual(s.keep(message("p-\(i)", h: h), jpeg: jpeg), .kept(pictureKept: true)) }
        XCTAssertEqual(s.keep(message("p-5", "words", h: h), jpeg: jpeg), .kept(pictureKept: false), "the sixth picture: words only")
        XCTAssertTrue(s.pictureDropped("p-5"))
        XCTAssertNil(s.picture("p-5"))
        XCTAssertEqual(s.picture("p-0"), jpeg)
        XCTAssertEqual(s.keep(message("big", "w", h: h), jpeg: Data(count: 1_048_577)), .kept(pictureKept: false))
        XCTAssertTrue(s.pictureDropped("big"))
    }

    func testAnExactlyOneMiBPictureIsKept() {
        let (h, s) = make()
        let one = Data(repeating: 1, count: 1_048_576)
        XCTAssertEqual(s.keep(message("p", h: h), jpeg: one), .kept(pictureKept: true))
        XCTAssertEqual(s.picture("p")?.count, 1_048_576)
    }

    // MARK: expiry and the clock

    func testAMessageExpiresAfterSevenDaysAndItsPictureGoesWithIt() {
        let (h, s) = make()
        s.keep(message("old", h: h), jpeg: Data([1, 2, 3]))
        h.now += AwayKeptStore.keepMs - 1
        XCTAssertEqual(s.forHouse(Self.house).count, 1, "not yet")
        h.now += 1
        XCTAssertEqual(s.forHouse(Self.house).count, 0)
        XCTAssertFalse(h.files().contains("pic-old"))
        XCTAssertEqual(AwayKeptStore.keepDays, 7)
    }

    func testExpiredMessagesGoAtStartWithoutChatBeingOpened() {
        let (h, s) = make()
        s.keep(message("old", h: h))
        h.now += AwayKeptStore.keepMs + 1
        let next = h.store()
        next.purge()
        XCTAssertFalse(h.files().contains("index"), "nothing left, no index")
    }

    func testAClockSetBackRedatesAFutureMessageToNowSoItDoesNotLiveForever() {
        let (h, s) = make()
        s.keep(message("future", at: h.now + 3 * 24 * 3_600_000, h: h))
        let kept = s.forHouse(Self.house)
        XCTAssertEqual(kept.first?.queuedAt, h.now)
        h.now += AwayKeptStore.keepMs + 1
        XCTAssertEqual(s.forHouse(Self.house).count, 0, "and it then expires like any other")
    }

    // MARK: pins

    func testNothingIsKeptWithoutAPinAndAChangedPinDropsTheMessageAndItsPicture() {
        let (h, s) = make()
        XCTAssertEqual(s.keep(message("id-1", house: "http://10.0.0.9:6369", h: h)), .failed, "no pin: nothing is kept")
        s.keep(message("id-2", h: h), jpeg: Data([9]))
        XCTAssertEqual(s.forHouse(Self.house).count, 1)
        h.pins.withLock { $0[Self.house] = "SHA256:zzz" }
        XCTAssertEqual(s.forHouse(Self.house).count, 0, "shown only while the pin is the one it was written for")
        XCTAssertFalse(h.files().contains("pic-id-2"))
        h.pins.withLock { $0[Self.house] = nil }
        XCTAssertEqual(s.forHouse(Self.house).count, 0)
    }

    // MARK: the markers

    func testTheNotYetWrittenMarkerSaysNoTryWroteItAndAMissingOneReadsMayHaveBeenSent() {
        let (h, s) = make()
        s.keep(message("fresh", h: h))
        XCTAssertTrue(h.files().contains("fresh-fresh"))
        XCTAssertNil(h.store().forHouse(Self.house).first?.writtenAt, "still not written in the next run")
        s.noteWriting("fresh")
        XCTAssertFalse(h.files().contains("fresh-fresh"), "deleted just before the request goes out")
        // The save of "written at" never ran (killed): without the marker it reads written.
        let next = h.store()
        XCTAssertEqual(next.forHouse(Self.house).first?.writtenAt, next.forHouse(Self.house).first?.queuedAt)
    }

    func testMarkWrittenKeepsTheFirstTime() {
        let (h, s) = make()
        s.keep(message("w", h: h))
        s.markWritten("w")
        let first = s.forHouse(Self.house).first?.writtenAt
        XCTAssertEqual(first, h.now)
        h.now += 5_000
        s.markWritten("w")
        XCTAssertEqual(s.forHouse(Self.house).first?.writtenAt, first)
    }

    func testADeleteMakesItsMarkerAtOnceSoAKillCantBringTheMessageBack() {
        let (h, s) = make()
        s.keep(message("gone", h: h))
        s.markDeleted("gone")
        XCTAssertTrue(h.files().contains("gone-gone"))
        // Killed before the removal ran: the next run doesn't show it.
        let next = h.store()
        XCTAssertEqual(next.forHouse(Self.house), [])
        XCTAssertFalse(h.files().contains("gone-gone"), "the marker goes once the index is written")
    }

    func testRemoveReportsAWriteThatFailedAndWritesAgainOnTheNextRead() {
        let (h, s) = make()
        s.keep(message("a", h: h))
        s.keep(message("b", "bee", h: h))
        h.sealer.failSeal = true
        XCTAssertFalse(s.remove(clientId: "a"), "couldn't be saved")
        h.sealer.failSeal = false
        XCTAssertEqual(s.forHouse(Self.house).map(\.clientId), ["b"], "gone for this run")
        XCTAssertEqual(h.store().forHouse(Self.house).map(\.clientId), ["b"], "and written again by the read")
    }

    // MARK: the failed-write paths

    func testAFailedSaveIsNotKeptNowOrLater() {
        let (h, s) = make()
        h.sealer.failSeal = true
        XCTAssertEqual(s.keep(message("id-1", h: h)), .failed)
        h.sealer.failSeal = false
        // The person was told it wasn't kept: it is not shown as kept later.
        XCTAssertEqual(s.forHouse(Self.house), [])
        XCTAssertEqual(h.store().forHouse(Self.house), [])
    }

    func testADiskThatCantBeWrittenAtAllIsAFailureNotACrash() throws {
        let (h, s) = make()
        // The folder's place is taken by a file: nothing can be made in it.
        try Data().write(to: h.dir)
        XCTAssertEqual(s.keep(message("id-1", h: h)), .failed)
        try FileManager.default.removeItem(at: h.dir)
    }

    // MARK: wipes

    func testForgetWipesOnlyThatHouseAndCountsAtOnce() {
        let (h, s) = make()
        s.keep(message("a", h: h), jpeg: Data([1]))
        s.keep(message("b", house: Self.other, h: h))
        let before = s.wipes(Self.house)
        s.forget(Self.house + "/")
        XCTAssertEqual(s.wipes(Self.house), before + 1)
        XCTAssertEqual(s.wipes(Self.other), 0)
        XCTAssertEqual(s.forHouse(Self.house), [])
        XCTAssertEqual(h.store().forHouse(Self.house), [])
        XCTAssertEqual(s.forHouse(Self.other).map(\.clientId), ["b"])
        XCTAssertFalse(h.files().contains("pic-a"))
        XCTAssertFalse(h.files().contains { $0.hasPrefix("wipe-") }, "the marker goes once the wiped state is on disk")
    }

    func testAWipeMarkerLeftByAKilledAppBringsNothingBack() throws {
        let (h, s) = make()
        s.keep(message("a", h: h))
        s.keep(message("b", house: Self.other, h: h))
        // As if forget() had made the marker and the app died before the disk work.
        FileManager.default.createFile(atPath: h.dir.appendingPathComponent(h.marker(Self.house)).path, contents: Data())
        let next = h.store()
        XCTAssertEqual(next.forHouse(Self.house), [])
        XCTAssertEqual(next.forHouse(Self.other).map(\.clientId), ["b"])
        XCTAssertFalse(h.files().contains { $0.hasPrefix("wipe-") })
        XCTAssertFalse(h.files().contains("fresh-a"))
    }

    func testTheMarkerNamesASaltedHashNotTheAddress() {
        let (h, s) = make()
        let name = s.markerName(Self.house)!
        XCTAssertEqual(name.count, "wipe-".count + 64)
        // (A random hex name can hold any three digits: only the address as it is must be absent.)
        XCTAssertFalse(name.contains("192.168"))
        // Not the plain SHA-256 of the address: a guess can't be tested without the salt.
        XCTAssertNotEqual(name, "wipe-" + AwayKeptStore.sha256Hex(Data(Self.house.utf8)))
        // The same install names it the same; another install's salt does not.
        XCTAssertEqual(h.store().markerName(Self.house), name)
        let other = AwayKeptStore(dir: h.dir, sealer: h.sealer, saltItems: InMemoryKeychain())
        XCTAssertNotEqual(other.markerName(Self.house), name)
    }

    func testTheSaltLivesInTheMarkersClassNotTheAwayKeysClass() {
        // The salt must be readable by a background wipe on a locked phone.
        XCTAssertEqual(
            SystemKeychain(service: AwayKeptStore.saltService)
                .addAttributes(account: AwayKeptStore.saltAccount, secret: Data())[kSecAttrAccessible as String] as? String,
            kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly as String
        )
    }

    func testWithoutTheSaltAWipeTakesTheWholeStore() {
        let (h, s) = make()
        s.keep(message("a", h: h))
        let blind = AwayKeptStore(
            dir: h.dir, sealer: h.sealer, identity: { _ in "SHA256:aaa" }, clock: { h.now },
            saltItems: UnreadableKeychain()
        )
        blind.forget(Self.house)
        XCTAssertEqual(h.files().filter { !$0.hasPrefix("wipe-") }, [])
        XCTAssertNil(blind.markerName(Self.house))
    }

    func testAForgetRunsItsDiskWorkOnTheQueueEvenWhenTheMarkerCouldntBeMade() async {
        let h = Harness()
        let s = AwayKeptStore(
            dir: h.dir, sealer: h.sealer, identity: { _ in "SHA256:aaa" }, clock: { h.now }, background: true,
            saltItems: h.salts, createFile: { _, _, _ in false }
        )
        s.keep(message("a", h: h))
        s.forget(Self.house)
        // On the queue: the store still shows what was there until it ran.
        await s.submit { _ in () }.value
        XCTAssertEqual(h.store().forHouse(Self.house), [])
    }

    func testAWipeThatCantWriteTheIndexDeletesTheWholeStore() {
        let (h, s) = make()
        s.keep(message("a", h: h))
        s.keep(message("b", house: Self.other, h: h), jpeg: Data([1]))
        h.sealer.failSeal = true
        s.forget(Self.house)
        XCTAssertEqual(h.files().filter { !$0.hasPrefix("wipe-") }, [], "a wipe never fails quiet")
        h.sealer.failSeal = false
        XCTAssertEqual(h.store().forHouse(Self.other), [])
    }

    func testAWipeThatCantReadWhatIsThereDeletesTheWholeStore() {
        let (h, s) = make()
        s.keep(message("a", h: h))
        let next = h.store()
        h.sealer.failOpen = true
        next.forget(Self.house)
        h.sealer.failOpen = false
        XCTAssertFalse(h.files().contains("index"))
        XCTAssertEqual(h.store().forHouse(Self.house), [])
    }

    func testAWipeInTheBackgroundMakesItsMarkerAtOnceAndFinishesOnTheQueue() async {
        let h = Harness()
        let s = h.store(background: true)
        s.keep(message("a", h: h))
        s.forget(Self.house)
        await s.submit { _ in () }.value
        XCTAssertEqual(s.forHouse(Self.house), [])
        XCTAssertFalse(h.files().contains { $0.hasPrefix("wipe-") })
    }

    func testForgetAllWipesEveryHouseAndAKilledOneStillDoes() {
        let (h, s) = make()
        s.keep(message("a", h: h))
        s.keep(message("b", house: Self.other, h: h))
        let before = s.wipes(Self.other)
        s.forgetAll()
        XCTAssertGreaterThan(s.wipes(Self.other), before)
        XCTAssertEqual(s.forHouse(Self.house), [])
        XCTAssertEqual(s.forHouse(Self.other), [])
        // And a wipe-everything marker left by a killed run.
        s.keep(message("c", h: h))
        FileManager.default.createFile(atPath: h.dir.appendingPathComponent("wipe-all").path, contents: Data())
        XCTAssertEqual(h.store().forHouse(Self.house), [])
    }

    func testWipeObserversAreToldAtOnce() {
        let (h, s) = make()
        let told = Locked(0)
        let id = s.observeWipes { told.withLock { $0 += 1 } }
        s.forget(Self.house)
        s.forgetAll()
        XCTAssertEqual(told.withLock { $0 }, 2)
        s.stopObservingWipes(id)
        s.forget(Self.house)
        XCTAssertEqual(told.withLock { $0 }, 2)
        _ = h
    }

    func testASaveCarryingAnOldWipeCountIsRefusedInsideTheLock() {
        let (h, s) = make()
        let seen = s.wipes(Self.house)
        s.forget(Self.house)
        XCTAssertEqual(s.keep(message("late", h: h), wipesSeen: seen), .wiped)
        XCTAssertEqual(s.forHouse(Self.house), [])
        XCTAssertEqual(s.keep(message("fresh", h: h), wipesSeen: s.wipes(Self.house)), .kept(pictureKept: false))
    }

    // MARK: security review items

    private final class UnreadableKeychain: KeychainItems, @unchecked Sendable {
        func set(_ secret: Data, account: String) throws { throw TokenVaultError.keychain(errSecInteractionNotAllowed) }
        func get(account: String) throws -> Data? { throw TokenVaultError.keychain(errSecInteractionNotAllowed) }
        func remove(account: String) throws {}
    }

    private func writeAheadTwo(_ h: Harness, _ s: AwayKeptStore) {
        s.prepareWriteAhead()
        XCTAssertTrue(s.writeAhead(message("ah-1", "one", h: h), hadPicture: false, wipesSeen: 0))
        XCTAssertTrue(s.writeAhead(message("ah-2", "two", h: h), hadPicture: false, wipesSeen: 0))
        XCTAssertEqual(h.aheadFiles().count, 2)
    }

    /// MEDIUM-1: a kill after the marker was made and part of the ahead files
    /// were deleted (no index yet): nothing may come back.
    func testAKillMidWayThroughAWipeBringsNoWrittenAheadMessageBack() {
        let (h, s) = make()
        writeAheadTwo(h, s)
        FileManager.default.createFile(atPath: h.dir.appendingPathComponent(h.marker(Self.house)).path, contents: Data())
        try? FileManager.default.removeItem(at: h.dir.appendingPathComponent(h.aheadFiles()[0]))
        let next = h.store()
        XCTAssertEqual(next.forHouse(Self.house), [])
        XCTAssertEqual(h.aheadFiles(), [], "the other file went unread")
        XCTAssertFalse(h.files().contains { $0.hasPrefix("wipe-") }, "the marker went after its files did")
        XCTAssertEqual(h.store().forHouse(Self.house), [])
    }

    func testTheSameKillWithAnIndexAlreadyThere() {
        let (h, s) = make()
        s.keep(message("kept", h: h))
        writeAheadTwo(h, s)
        FileManager.default.createFile(atPath: h.dir.appendingPathComponent(h.marker(Self.house)).path, contents: Data())
        try? FileManager.default.removeItem(at: h.dir.appendingPathComponent(h.aheadFiles()[0]))
        XCTAssertEqual(h.store().forHouse(Self.house), [])
        XCTAssertEqual(h.aheadFiles(), [])
    }

    func testTheSameKillOfAWipeOfEverything() {
        let (h, s) = make()
        writeAheadTwo(h, s)
        FileManager.default.createFile(atPath: h.dir.appendingPathComponent("wipe-all").path, contents: Data())
        try? FileManager.default.removeItem(at: h.dir.appendingPathComponent(h.aheadFiles()[0]))
        XCTAssertEqual(h.store().forHouse(Self.house), [])
        XCTAssertEqual(h.aheadFiles(), [])
        XCTAssertFalse(h.files().contains("wipe-all"))
    }

    func testAMarkerFileOnlyGoesAfterItsWrittenAheadFilesEvenIfTheyCantBeOpenedYet() {
        let (h, s) = make()
        writeAheadTwo(h, s)
        FileManager.default.createFile(atPath: h.dir.appendingPathComponent(h.marker(Self.house)).path, contents: Data())
        // A locked key: the files can't be opened, and must go all the same.
        h.sealer.failOpen = true
        XCTAssertEqual(h.store().forHouse(Self.house), [])
        h.sealer.failOpen = false
        XCTAssertEqual(h.aheadFiles(), [])
        XCTAssertEqual(h.store().forHouse(Self.house), [])
    }

    func testForgetMakesTheMarkerBeforeItDeletesAnAheadFile() {
        let h = Harness()
        let s = h.store()
        writeAheadTwo(h, s)
        let order = Locked<[String]>([])
        let spy = AwayKeptStore(
            dir: h.dir, sealer: h.sealer, identity: { _ in "SHA256:aaa" }, clock: { h.now },
            saltItems: h.salts, createFile: { path, data, attributes in
                order.withLock { $0.append("create:" + URL(fileURLWithPath: path).lastPathComponent.prefix(5)) }
                // Whatever was left when the marker was made.
                if URL(fileURLWithPath: path).lastPathComponent.hasPrefix("wipe-") {
                    order.withLock { $0.append("ahead-left:\(h.aheadFiles().count)") }
                }
                return FileManager.default.createFile(atPath: path, contents: data, attributes: attributes)
            }
        )
        spy.forget(Self.house)
        XCTAssertTrue(order.withLock { $0 }.contains("ahead-left:2"), "both files were still there when the marker was made")
    }

    /// MEDIUM-2.
    func testASendThatSucceededButWhoseIndexSaveFailedDoesNotComeBack() {
        let (h, s) = make()
        s.keep(message("sent-1", h: h))
        s.keep(message("other", h: h))
        s.markWritten("sent-1")
        h.sealer.failSeal = true   // a locked phone: the index can't be rewritten
        s.markDeleted("sent-1")
        XCTAssertFalse(s.remove(clientId: "sent-1"))
        h.sealer.failSeal = false
        XCTAssertEqual(h.store().forHouse(Self.house).map(\.clientId), ["other"], "the delivered message is not shown as may-have-been-sent")
    }

    func testARemoveWhoseSaveFailsLeavesItsOwnTombstone() {
        let (h, s) = make()
        s.keep(message("sent-2", h: h))
        s.keep(message("other", h: h))
        h.sealer.failSeal = true
        XCTAssertFalse(s.remove(clientId: "sent-2"))
        XCTAssertTrue(h.files().contains("gone-sent-2"))
        h.sealer.failSeal = false
        XCTAssertEqual(h.store().forHouse(Self.house).map(\.clientId), ["other"])
        XCTAssertFalse(h.files().contains("gone-sent-2"), "dropped once the index no longer lists it")
    }

    func testARemoveThatCantReadTheIndexLeavesATombstoneToo() {
        let (h, s) = make()
        s.keep(message("sent-3", h: h))
        s.keep(message("other", h: h))
        let next = h.store()
        h.sealer.failOpen = true
        XCTAssertFalse(next.remove(clientId: "sent-3"))
        XCTAssertTrue(h.files().contains("gone-sent-3"))
        h.sealer.failOpen = false
        XCTAssertEqual(h.store().forHouse(Self.house).map(\.clientId), ["other"])
    }

    /// LOW-1.
    func testAClockSetBackStillReadsAsPastTheHousesMemory() throws {
        let (h, s) = make()
        s.keep(message("w", h: h))
        s.markWritten("w")
        // The phone's clock goes back two days: writtenAt is now "in the future".
        h.now -= 2 * 24 * 3_600_000
        let m = try XCTUnwrap(s.forHouse(Self.house).first)
        XCTAssertGreaterThan(h.now - (m.writtenAt ?? h.now), AwayKeptStore.dedupSafeMs)
        XCTAssertEqual(
            AwayUnsentRules.headline(mayHaveBeenSent: true, writtenAt: m.writtenAt, now: h.now),
            AwayStrings.mayBeThere
        )
        XCTAssertEqual(h.store().forHouse(Self.house).first?.writtenAt, m.writtenAt, "kept so")
    }

    /// LOW-2.
    func testALateWriteAheadForAMessageAlreadyKeptSentOrDeletedWritesNothing() {
        let (h, s) = make()
        s.prepareWriteAhead()
        // Kept, then the write-ahead lands.
        s.keep(message("late-1", h: h))
        XCTAssertFalse(s.writeAhead(message("late-1", h: h), hadPicture: false, wipesSeen: 0), "the index has it")
        s.remove(clientId: "late-1")
        XCTAssertFalse(s.writeAhead(message("late-1", h: h), hadPicture: false, wipesSeen: 0))
        // A delete marker from another run.
        s.markDeleted("late-2")
        XCTAssertFalse(s.writeAhead(message("late-2", h: h), hadPicture: false, wipesSeen: 0))
        XCTAssertEqual(h.aheadFiles(), [])
    }

    func testAStrayAheadFileOfADeletedMessageIsSweptNotShown() {
        let (h, s) = make()
        writeAheadTwo(h, s)
        FileManager.default.createFile(atPath: h.dir.appendingPathComponent("gone-ah-1").path, contents: Data())
        XCTAssertEqual(h.store().forHouse(Self.house).map(\.clientId), ["ah-2"])
        XCTAssertEqual(h.aheadFiles(), [])
    }

    func testAnAheadFileOfALongerIdIsNotDroppedForAShorterOne() {
        let (h, s) = make()
        s.keep(message("first", h: h))
        s.prepareWriteAhead()
        XCTAssertTrue(s.writeAhead(message("x-id", h: h), hadPicture: false, wipesSeen: 0))
        s.keep(message("id", h: h))
        XCTAssertEqual(h.aheadFiles().count, 1, "x-id's file stays")
    }

    /// LOW-3.
    func testASealedFileMovedToAnotherNameDoesNotOpen() throws {
        let (h, s) = make()
        s.keep(message("a", h: h), jpeg: Data(repeating: 7, count: 100))
        let index = try Data(contentsOf: h.dir.appendingPathComponent("index"))
        let picture = try Data(contentsOf: h.dir.appendingPathComponent("pic-a"))
        // A picture file given the index's name (or the reverse) is refused.
        XCTAssertThrowsError(try h.sealer.open(picture, context: "index"))
        XCTAssertThrowsError(try h.sealer.open(index, context: "pic-a"))
        XCTAssertNoThrow(try h.sealer.open(picture, context: "pic-a"))
    }

    func testASwappedPictureIsNeverShown() throws {
        let (h, s) = make()
        s.keep(message("a", h: h), jpeg: Data(repeating: 7, count: 100))
        s.keep(message("b", h: h), jpeg: Data(repeating: 9, count: 100))
        XCTAssertEqual(s.picture("a"), Data(repeating: 7, count: 100))
        // The container's files swapped.
        let a = h.dir.appendingPathComponent("pic-a"), b = h.dir.appendingPathComponent("pic-b")
        let da = try Data(contentsOf: a), db = try Data(contentsOf: b)
        try db.write(to: a)
        try da.write(to: b)
        let next = h.store()
        XCTAssertNil(next.picture("a"))
        XCTAssertNil(next.picture("b"))
    }

    func testTheRecordKeepsTheHashOfItsPicture() {
        let (h, s) = make()
        let jpeg = Data(repeating: 7, count: 100)
        s.keep(message("a", h: h), jpeg: jpeg)
        XCTAssertEqual(s.forHouse(Self.house).first?.pictureSha, AwayKeptStore.sha256Hex(jpeg))
    }

    /// LOW-4.
    func testForgetAllMakesAFreshKey() throws {
        let (h, s) = make()
        s.keep(message("a", h: h))
        let before = try h.keychain.get(account: KeychainAwayKeptSealer.account)
        XCTAssertNotNil(before)
        s.forgetAll()
        XCTAssertNil(try h.keychain.get(account: KeychainAwayKeptSealer.account), "the key went with the store")
        XCTAssertEqual(s.keep(message("b", h: h)), .kept(pictureKept: false))
        let after = try h.keychain.get(account: KeychainAwayKeptSealer.account)
        XCTAssertNotNil(after)
        XCTAssertNotEqual(before, after)
        XCTAssertEqual(h.store().forHouse(Self.house).map(\.clientId), ["b"])
    }

    func testAForgetOfOneHouseKeepsTheKey() throws {
        let (h, s) = make()
        s.keep(message("a", h: h))
        let before = try h.keychain.get(account: KeychainAwayKeptSealer.account)
        s.forget(Self.house)
        XCTAssertEqual(try h.keychain.get(account: KeychainAwayKeptSealer.account), before)
    }

    func testTheWriteAheadKeyIsMadeAnewAfterForgetAll() {
        let (h, s) = make()
        s.prepareWriteAhead()
        s.forgetAll()
        XCTAssertFalse(s.writeAhead(message("n", h: h), hadPicture: false, wipesSeen: s.wipes(Self.house)), "its key went too")
        s.prepareWriteAhead()
        XCTAssertTrue(s.writeAhead(message("n", h: h), hadPicture: false, wipesSeen: s.wipes(Self.house)))
        XCTAssertEqual(h.store().forHouse(Self.house).map(\.clientId), ["n"])
    }

    /// Info: a keep that failed is not kept later.
    func testAMessageThatCouldntBeSavedIsNotSavedLater() {
        let (h, s) = make()
        s.keep(message("ok", h: h))
        h.sealer.failSeal = true
        XCTAssertEqual(s.keep(message("nope", h: h), jpeg: Data([1, 2, 3])), .failed)
        h.sealer.failSeal = false
        // A later read, a later change, a later run: it never shows.
        XCTAssertEqual(s.forHouse(Self.house).map(\.clientId), ["ok"])
        s.markWritten("ok")
        XCTAssertEqual(h.store().forHouse(Self.house).map(\.clientId), ["ok"])
        XCTAssertFalse(h.files().contains("pic-nope"))
        XCTAssertFalse(h.files().contains("fresh-nope"))
    }

    func testAFailedKeepDropsItsWrittenAheadCopyToo() {
        let (h, s) = make()
        s.prepareWriteAhead()
        XCTAssertTrue(s.writeAhead(message("nope", h: h), hadPicture: false, wipesSeen: 0))
        h.sealer.failSeal = true
        XCTAssertEqual(s.keep(message("nope", h: h)), .failed)
        h.sealer.failSeal = false
        XCTAssertEqual(h.store().forHouse(Self.house), [])
    }

    func testASealerThatCantMakeABlobThrowsInsteadOfWritingNothing() {
        // A sealed box always has a combined form: what is returned opens, and is never empty.
        let sealer = KeychainAwayKeptSealer(items: InMemoryKeychain())
        let blob = try! sealer.seal(Data("x".utf8), context: "index")
        XCTAssertGreaterThan(blob.count, 16)
        XCTAssertEqual(try? sealer.open(blob, context: "index"), Data("x".utf8))
    }

    // MARK: second review

    /// R1.
    func testAWipeAllMarkerLeftByAKilledRunAlsoDropsTheKeysOnTheNextStart() throws {
        let (h, s) = make()
        s.keep(message("a", h: h))
        let before = try h.keychain.get(account: KeychainAwayKeptSealer.account)
        XCTAssertNotNil(before)
        // The app was killed after the marker, before the wipe's disk work.
        FileManager.default.createFile(atPath: h.dir.appendingPathComponent("wipe-all").path, contents: Data())
        let next = h.store()
        next.prepareWriteAhead()
        XCTAssertEqual(next.forHouse(Self.house), [])
        XCTAssertNil(try h.keychain.get(account: KeychainAwayKeptSealer.account), "the sealing key went with the store")
        XCTAssertFalse(next.writeAhead(message("n", h: h), hadPicture: false, wipesSeen: next.wipes(Self.house)),
                       "the write-ahead data key was wrapped by the old key")
        next.prepareWriteAhead()
        XCTAssertTrue(next.writeAhead(message("n", h: h), hadPicture: false, wipesSeen: next.wipes(Self.house)))
        XCTAssertEqual(h.store().forHouse(Self.house).map(\.clientId), ["n"])
        XCTAssertNotEqual(try h.keychain.get(account: KeychainAwayKeptSealer.account), before)
    }

    func testTheSameWithNoIndexLeftBehind() throws {
        let (h, s) = make()
        s.keep(message("seed", house: Self.other, h: h))
        s.remove(clientId: "seed")
        s.prepareWriteAhead()
        XCTAssertTrue(s.writeAhead(message("a", h: h), hadPicture: false, wipesSeen: 0))
        XCTAssertFalse(h.files().contains("index"))
        FileManager.default.createFile(atPath: h.dir.appendingPathComponent("wipe-all").path, contents: Data())
        let next = h.store()
        XCTAssertEqual(next.forHouse(Self.house), [])
        XCTAssertNil(try h.keychain.get(account: KeychainAwayKeptSealer.account))
    }

    /// R2: written 30 hours ago, the clock set back 10 hours: it would read as 20.
    func testAClockSetBackBySomeHoursStillReadsAMessageAsPastTheHousesMemory() {
        let (h, s) = make()
        let start = h.now
        s.keep(message("w", h: h))
        s.markWritten("w")
        s.keep(message("fresh", h: h))   // never written
        h.now = start + 30 * 3_600_000
        XCTAssertEqual(s.forHouse(Self.house).first { $0.clientId == "w" }?.writtenAt, start)
        // The latest time seen is written (at most every ten minutes).
        XCTAssertTrue(h.files().contains("seen"))
        h.now = start + 20 * 3_600_000   // 10 hours back
        let m = s.forHouse(Self.house).first { $0.clientId == "w" }!
        XCTAssertEqual(
            AwayUnsentRules.headline(mayHaveBeenSent: true, writtenAt: m.writtenAt, now: h.now), AwayStrings.mayBeThere,
            "20 hours by the clock, 30 in fact"
        )
        XCTAssertNil(s.forHouse(Self.house).first { $0.clientId == "fresh" }?.writtenAt, "one no try wrote is not marked")
        // A new run reads the high-water mark from the file.
        let next = h.store()
        let again = next.forHouse(Self.house).first { $0.clientId == "w" }!
        XCTAssertEqual(
            AwayUnsentRules.headline(mayHaveBeenSent: true, writtenAt: again.writtenAt, now: h.now), AwayStrings.mayBeThere
        )
    }

    func testAClockSetBackDoesNotMakeAMessageOutliveItsWeek() {
        let (h, s) = make()
        let start = h.now
        s.keep(message("old", h: h))
        h.now = start + 6 * 24 * 3_600_000
        XCTAssertEqual(s.forHouse(Self.house).count, 1)
        // The clock is set back to the start; a week after the first is 6.5 days later by the high-water mark.
        h.now = start
        XCTAssertEqual(h.store().forHouse(Self.house).count, 1, "not yet a week by the later time")
        XCTAssertEqual(s.forHouse(Self.house).count, 1)
    }

    func testAClockSetFarAheadAndThenCorrectedDoesNotDropNewMessages() {
        let (h, s) = make()
        let start = h.now
        h.now = start + 30 * 24 * 3_600_000   // a date set a month ahead
        XCTAssertEqual(s.keep(message("m1", h: h)), .kept(pictureKept: false))
        h.now = start                          // and put right
        XCTAssertEqual(s.keep(message("m2", h: h)), .kept(pictureKept: false))
        XCTAssertEqual(Set(s.forHouse(Self.house).map(\.clientId)), ["m1", "m2"], "new messages are still kept and shown")
        XCTAssertEqual(Set(h.store().forHouse(Self.house).map(\.clientId)), ["m1", "m2"])
        // The mark is back at the clock: an ordinary clock-back still works after.
        h.now = start + 30 * 3_600_000
        _ = s.forHouse(Self.house)
        h.now = start + 20 * 3_600_000
        XCTAssertEqual(s.forHouse(Self.house).count, 2)
    }

    func testTheHighWaterMarkIsNotWrittenForAnEmptyStoreOrOnEveryRead() {
        let (h, s) = make()
        s.purge()
        XCTAssertFalse(h.files().contains("seen"))
        s.keep(message("a", h: h))
        let first = (try? Data(contentsOf: h.dir.appendingPathComponent("seen"))) ?? Data()
        h.now += 60_000
        _ = s.forHouse(Self.house)
        XCTAssertEqual((try? Data(contentsOf: h.dir.appendingPathComponent("seen"))) ?? Data(), first, "a step at a time")
    }

    /// R3.
    func testAFreshSaltOverFilesWipesTheWholeStore() {
        let (h, s) = make()
        s.keep(message("a", h: h))
        s.keep(message("b", house: Self.other, h: h))
        XCTAssertFalse(h.files().isEmpty)
        // The salt is lost (a Keychain reset) and the files stay.
        let lost = AwayKeptStore(
            dir: h.dir, sealer: h.sealer, identity: { _ in "SHA256:aaa" }, clock: { h.now }, saltItems: InMemoryKeychain()
        )
        XCTAssertEqual(lost.forHouse(Self.house), [])
        XCTAssertEqual(lost.forHouse(Self.other), [])
        XCTAssertEqual(h.files().filter { $0 != "wipe-all" }.filter { !$0.hasPrefix("fresh-") }, [])
        XCTAssertEqual(lost.wipes(Self.house), 1, "an open conversation is told")
        // It works again afterwards.
        XCTAssertEqual(lost.keep(message("c", h: h)), .kept(pictureKept: false))
    }

    func testAFreshSaltOnAnEmptyFolderWipesNothing() {
        let (h, s) = make()
        XCTAssertEqual(s.keep(message("a", h: h)), .kept(pictureKept: false))
        XCTAssertEqual(s.wipes(Self.house), 0)
    }

    /// R4.
    private final class SpyKeychain: KeychainItems, @unchecked Sendable {
        let inner = InMemoryKeychain()
        private let lock = NSLock()
        private var threads: [Thread] = []
        var count: Int { lock.withLock { threads.count } }
        private func note() { lock.withLock { threads.append(Thread.current) } }
        func set(_ secret: Data, account: String) throws { note(); try inner.set(secret, account: account) }
        func get(account: String) throws -> Data? { note(); return try inner.get(account: account) }
        func remove(account: String) throws { note(); try inner.remove(account: account) }
    }

    func testAForgetWithNoCachedSaltNeverTouchesTheKeychainOnTheCallersThread() {
        let (h, s) = make()
        s.keep(message("a", h: h))
        s.keep(message("b", house: Self.other, h: h))
        let spy = SpyKeychain()
        // A new run: nothing warmed yet.
        let cold = AwayKeptStore(
            dir: h.dir, sealer: h.sealer, identity: { _ in "SHA256:aaa" }, clock: { h.now }, saltItems: spy
        )
        cold.forget(Self.house)
        XCTAssertEqual(spy.count, 0, "no salt read to name a marker")
        // Not knowing the salt, everything goes (a wipe never fails quiet).
        XCTAssertEqual(h.store().forHouse(Self.other), [])
    }

    func testPurgeWarmsTheSaltOnTheQueueAndThenAForgetNamesOnlyItsHouse() async {
        let (h, s) = make()
        s.keep(message("a", h: h))
        s.keep(message("b", house: Self.other, h: h))
        let spy = SpyKeychain()
        _ = try? spy.inner.set(try! h.salts.get(account: AwayKeptStore.saltAccount)!, account: AwayKeptStore.saltAccount)
        let warm = AwayKeptStore(
            dir: h.dir, sealer: h.sealer, identity: { [h] house in h.pins.withLock { $0[house] } }, clock: { h.now },
            saltItems: spy
        )
        XCTAssertEqual(spy.count, 0, "nothing is read before the queue's warm-up")
        await warm.submit { $0.purge() }.value
        XCTAssertGreaterThan(spy.count, 0, "the warm-up read the salt")
        let before = spy.count
        warm.forget(Self.house)
        XCTAssertEqual(spy.count, before, "forget used the cached salt")
        XCTAssertEqual(warm.forHouse(Self.other).map(\.clientId), ["b"], "only its own house went")
    }

    // MARK: file attributes

    func testEveryFileIsMadeWithItsProtectionClass() {
        let (h, s) = make()
        s.prepareWriteAhead()
        s.writeAhead(message("p", h: h), hadPicture: false, wipesSeen: 0)
        s.keep(message("k", h: h), jpeg: Data([1]))
        s.markDeleted("k")
        s.forget(Self.house)
        let made = h.creates.withLock { $0 }
        XCTAssertFalse(made.isEmpty)
        for (name, attributes) in made {
            let want: FileProtectionType = (name.hasPrefix("wipe-") || name.hasPrefix("gone-") || name.hasPrefix("fresh-"))
                ? .completeUntilFirstUserAuthentication : .complete
            XCTAssertEqual(attributes[.protectionKey] as? FileProtectionType, want, name)
        }
        XCTAssertTrue(made.contains { $0.0.hasPrefix("index") })
        XCTAssertTrue(made.contains { $0.0.hasPrefix("ahead-") })
        XCTAssertTrue(made.contains { $0.0.hasPrefix("pic-") })
        XCTAssertTrue(made.contains { $0.0.hasPrefix("gone-") })
        XCTAssertTrue(made.contains { $0.0.hasPrefix("wipe-") })
    }

    func testTheFolderIsOutOfBackupsAgainWhenItIsMadeAgain() throws {
        let (h, s) = make()
        s.keep(message("a", h: h))
        XCTAssertEqual(try h.dir.resourceValues(forKeys: [.isExcludedFromBackupKey]).isExcludedFromBackup, true)
        try FileManager.default.removeItem(at: h.dir)
        XCTAssertEqual(s.keep(message("b", h: h)), .kept(pictureKept: false))
        XCTAssertEqual(try h.dir.resourceValues(forKeys: [.isExcludedFromBackupKey]).isExcludedFromBackup, true)
    }

    // MARK: tap-time recovery (write-ahead)

    func testAMessageWrittenAheadAndNeverSavedIsRecoveredByTheNextRead() {
        let (h, s) = make()
        s.prepareWriteAhead()
        XCTAssertTrue(s.writeAhead(message("ahead", "kept in a kill", h: h), hadPicture: false, wipesSeen: s.wipes(Self.house)))
        let bytes = try! Data(contentsOf: h.dir.appendingPathComponent(h.files().first { $0.hasPrefix("ahead-") }!))
        XCTAssertNil(bytes.range(of: Data("kept in a kill".utf8)), "sealed")
        // The app is killed before the queued save: the next run recovers it.
        let next = h.store()
        let got = next.forHouse(Self.house)
        XCTAssertEqual(got.map(\.text), ["kept in a kill"])
        XCTAssertNil(got.first?.writtenAt, "no try wrote it")
        XCTAssertFalse(h.files().contains { $0.hasPrefix("ahead-") }, "dropped once it is in the index")
        XCTAssertEqual(h.store().forHouse(Self.house).map(\.text), ["kept in a kill"])
    }

    func testARecoveredMessageThatHadAPictureSaysThePictureWasLost() {
        let (h, s) = make()
        s.prepareWriteAhead()
        XCTAssertTrue(s.writeAhead(message("ahead", h: h), hadPicture: true, wipesSeen: 0))
        let got = h.store().forHouse(Self.house).first
        XCTAssertEqual(got?.pictureDropped, true)
        XCTAssertEqual(got?.picture, false)
    }

    func testWriteAheadIsRefusedAfterAWipeWithoutAKeyOrForAnUnpinnedHouse() {
        let (h, s) = make()
        XCTAssertFalse(s.writeAhead(message("a", h: h), hadPicture: false, wipesSeen: 0), "no data key yet")
        s.prepareWriteAhead()
        s.forget(Self.house)
        XCTAssertFalse(s.writeAhead(message("b", h: h), hadPicture: false, wipesSeen: 0), "wiped since the screen opened")
        XCTAssertFalse(s.writeAhead(message("c", house: "http://10.0.0.9:6369", h: h), hadPicture: false, wipesSeen: 0), "no pin")
        XCTAssertTrue(s.writeAhead(message("d", "x", h: h), hadPicture: false, wipesSeen: s.wipes(Self.house)), "with the count it was given")
    }

    func testAWrittenAheadCopyIsNotBroughtBackAfterAWipeADeleteOrAnotherCopy() {
        let (h, s) = make()
        s.prepareWriteAhead()
        XCTAssertTrue(s.writeAhead(message("a", h: h), hadPicture: false, wipesSeen: 0))
        XCTAssertTrue(s.writeAhead(message("b", h: h), hadPicture: false, wipesSeen: 0))
        s.markDeleted("a")
        FileManager.default.createFile(atPath: h.dir.appendingPathComponent(h.marker(Self.other)).path, contents: Data())
        XCTAssertEqual(h.store().forHouse(Self.house).map(\.clientId), ["b"])
        // The same message in the index and written ahead: once.
        let (h2, s2) = make()
        s2.prepareWriteAhead()
        XCTAssertTrue(s2.writeAhead(message("dup", h: h2), hadPicture: false, wipesSeen: 0))
        s2.keep(message("dup", h: h2))
        XCTAssertEqual(h2.store().forHouse(Self.house).count, 1)
    }

    func testWriteAheadForgetsOnAWipeOfItsHouse() {
        let (h, s) = make()
        s.prepareWriteAhead()
        XCTAssertTrue(s.writeAhead(message("a", h: h), hadPicture: false, wipesSeen: 0))
        s.forget(Self.house)
        XCTAssertFalse(h.files().contains { $0.hasPrefix("ahead-") })
        XCTAssertEqual(h.store().forHouse(Self.house), [])
    }

    func testFullStoreSaysNoAndTheWrittenAheadCopyIsNotBroughtBackLater() {
        let (h, s) = make()
        for i in 0..<AwayKeptStore.maxMessages { s.keep(message("id-\(i)", h: h)) }
        s.prepareWriteAhead()
        XCTAssertTrue(s.writeAhead(message("extra", h: h), hadPicture: false, wipesSeen: 0))
        XCTAssertEqual(s.keep(message("extra", h: h)), .full)
        XCTAssertEqual(h.store().forHouse(Self.house).count, 50)
        XCTAssertFalse(h.store().forHouse(Self.house).contains { $0.clientId == "extra" })
    }

    // MARK: never in logs

    func testNoLogLineEverSaysWhatWasKept() {
        let (h, s) = make()
        h.sealer.failSeal = true
        s.keep(message("id-secret-1", "very private words", h: h))
        s.prepareWriteAhead()
        h.sealer.failSeal = false
        s.keep(message("id-secret-2", "very private words", h: h))
        h.sealer.failOpen = true
        _ = h.store().forHouse(Self.house)
        h.sealer.failOpen = false
        let stranger = AwayKeptStore(dir: h.dir, sealer: KeychainAwayKeptSealer(items: InMemoryKeychain()),
                                     identity: { _ in "SHA256:aaa" }, clock: { h.now }, log: { line in h.logs.withLock { $0.append(line) } })
        _ = stranger.forHouse(Self.house)
        let lines = h.logs.withLock { $0 }
        XCTAssertFalse(lines.isEmpty, "the failure paths do say that something failed")
        for line in lines {
            XCTAssertFalse(line.contains("private"), line)
            XCTAssertFalse(line.contains("id-secret"), line)
            XCTAssertFalse(line.contains("192.168"), line)
            XCTAssertFalse(line.contains("shopping"), line)
        }
    }

    // MARK: the chat lines

    func testTheListsLinesGroupByChatOldestFirst() {
        let a = KeptMessage(house: Self.house, clientId: "1", text: "first words\nmore", queuedAt: 10, chatId: 7, chatTitle: "shopping")
        let b = KeptMessage(house: Self.house, clientId: "2", text: "  ", queuedAt: 20, chatId: nil)
        let c = KeptMessage(house: Self.house, clientId: "3", text: "again", queuedAt: 30, chatId: 7, chatTitle: "shopping")
        let chats = AwayUnsentChat.chats(of: [c, b, a], newChatTitle: "new chat")
        XCTAssertEqual(chats.map(\.chatID), [7, nil])
        XCTAssertEqual(chats[0].count, 2)
        XCTAssertEqual(chats[0].preview, "first words more")
        XCTAssertEqual(chats[1].title, "new chat")
        XCTAssertEqual(chats[1].preview, "a picture")
        XCTAssertEqual(AwayStrings.unsentLine(count: chats[0].count, title: chats[0].title), "2 messages not sent · shopping")
        XCTAssertEqual(AwayStrings.unsentLine(count: 1, title: "x"), "1 message not sent · x")
        XCTAssertEqual(AwayStrings.unsentHint, "Saved on this phone for 7 days. Nothing is sent until you open it and tap Send now.")
    }

    func testTheTwentyThreeHourLine() {
        let day: Int64 = 3_600_000
        XCTAssertEqual(AwayKeptStore.dedupSafeMs, 23 * day)
        XCTAssertEqual(AwayUnsentRules.headline(mayHaveBeenSent: true, writtenAt: 0, now: 23 * day), AwayStrings.mayHaveBeenSent)
        XCTAssertEqual(AwayUnsentRules.headline(mayHaveBeenSent: true, writtenAt: 0, now: 23 * day + 1), AwayStrings.mayBeThere)
        XCTAssertEqual(AwayUnsentRules.headline(mayHaveBeenSent: false, writtenAt: 0, now: 30 * day), AwayStrings.notSentHeadline)
        XCTAssertEqual(AwayStrings.mayBeThere, "May already be in the chat. Check before sending it again")
    }
}
