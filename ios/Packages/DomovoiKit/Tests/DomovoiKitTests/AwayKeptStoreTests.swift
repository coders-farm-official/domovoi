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
        func seal(_ plain: Data) throws -> Data {
            if failSeal { throw AwayKeptSealError.unavailable }
            return try inner.seal(plain)
        }
        func open(_ sealed: Data) throws -> Data {
            if failOpen { throw AwayKeptSealError.unavailable }
            return try inner.open(sealed)
        }
    }

    final class Harness: @unchecked Sendable {
        let dir: URL
        let keychain = InMemoryKeychain()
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
                background: background
            )
        }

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

    func testAFailedSaveIsNotKeptAndTheNextReadWritesItAgain() {
        let (h, s) = make()
        h.sealer.failSeal = true
        XCTAssertEqual(s.keep(message("id-1", h: h)), .failed)
        h.sealer.failSeal = false
        XCTAssertEqual(s.forHouse(Self.house).map(\.clientId), ["id-1"], "still held in this run")
        XCTAssertEqual(h.store().forHouse(Self.house).map(\.clientId), ["id-1"], "and now on disk")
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
        FileManager.default.createFile(atPath: h.dir.appendingPathComponent("wipe-" + AwayKeptStore.hashOf(Self.house)).path, contents: Data())
        let next = h.store()
        XCTAssertEqual(next.forHouse(Self.house), [])
        XCTAssertEqual(next.forHouse(Self.other).map(\.clientId), ["b"])
        XCTAssertFalse(h.files().contains { $0.hasPrefix("wipe-") })
        XCTAssertFalse(h.files().contains("fresh-a"))
    }

    func testTheMarkerNamesAHashNotTheAddress() {
        XCTAssertEqual(AwayKeptStore.hashOf(Self.house).count, 64)
        XCTAssertFalse(AwayKeptStore.hashOf(Self.house).contains("192"))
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
        FileManager.default.createFile(atPath: h.dir.appendingPathComponent("wipe-" + AwayKeptStore.hashOf(Self.other)).path, contents: Data())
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
