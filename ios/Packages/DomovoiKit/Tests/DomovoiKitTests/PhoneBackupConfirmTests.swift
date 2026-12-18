import Foundation
import XCTest
@testable import DomovoiKit

// R8F-IOS-BACKUP-CONFIRM-1 (a confirmation ages from when the house said it,
// holds for a week, and belongs to the house identity) and IOS-FIXES-3 (the
// per-person limit on a file ends the run).
// R8M-PHONES-3: a "sent" mark alone never skips a file; only a live
// confirmation from the proved identity does. No test resets the record.

final class PhoneBackupConfirmTests: XCTestCase {

    final class Clock: @unchecked Sendable {
        private let lock = NSLock()
        private var ms: Int64
        init(_ ms: Int64) { self.ms = ms }
        var now: Int64 { lock.withLock { ms } }
        func advance(_ by: Int64) { lock.withLock { ms += by } }
    }

    static let week = PhoneBackupLedger.confirmationMaxAgeMs
    static let t0: Int64 = 1_800_000_000_000
    static let key = "ios-folder:x"

    let ledger = PhoneBackupMemoryLedger()
    var clock = Clock(PhoneBackupConfirmTests.t0)

    func engine(_ house: FakeHouse) -> PhoneBackupEngine {
        let ledger = self.ledger, clock = self.clock
        return PhoneBackupEngine(
            house: house, ledgerFor: { _ in ledger },
            hooks: .init(sleep: { _ in }, report: { _ in }, nowMs: { clock.now })
        )
    }

    func source(_ n: Int = 3) throws -> FakeSource {
        let src = try FakeSource(key: Self.key, photos: false)
        for i in 0..<n { try src.add("f\(i)", path: "f\(i).txt", bytes: Data("file \(i)".utf8)) }
        return src
    }

    func asked(_ house: FakeHouse) async -> Int { await house.checks.flatMap { $0 }.count }

    // MARK: - age

    func testAConfirmationJustUnderAWeekOldIsNotAskedAbout() async throws {
        let house = FakeHouse(), src = try source()
        _ = await engine(house).run(sources: [src])
        let asked1 = await asked(house)
        XCTAssertEqual(asked1, 3)
        clock.advance(Self.week - 1)
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        let asked2 = await asked(house)
        XCTAssertEqual(asked2, 3, "still held at a week less a millisecond")
        XCTAssertEqual(s.alreadyThere, 0, "skipped without asking: nothing to do this run")
        XCTAssertEqual(s.uploaded, 0)
    }

    func testAConfirmationAtAWeekIsUnconfirmedAndTheRunAsksAgain() async throws {
        let house = FakeHouse(), src = try source()
        _ = await engine(house).run(sources: [src])
        clock.advance(Self.week)
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        let asked3 = await asked(house)
        XCTAssertEqual(asked3, 6, "asked again at exactly a week")
        XCTAssertEqual(s.alreadyThere, 3, "the house still has them")
        XCTAssertEqual(s.uploaded, 0)
    }

    func testARunThatDidNotAskNeverRefreshesTheTime() async throws {
        let house = FakeHouse(), src = try source()
        _ = await engine(house).run(sources: [src])          // the house says so at t0
        for _ in 0..<3 {                                     // runs at 2, 4, 6 days: no asking
            clock.advance(2 * 24 * 60 * 60 * 1000)
            _ = await engine(house).run(sources: [src])
        }
        let asked4 = await asked(house)
        XCTAssertEqual(asked4, 3)
        clock.advance(24 * 60 * 60 * 1000)                   // 7 days from t0, not from the last run
        _ = await engine(house).run(sources: [src])
        let asked5 = await asked(house)
        XCTAssertEqual(asked5, 6, "it aged from what the house said, not from the runs between")
    }

    func testAnAskedRunTakesTheHousesNewWordAndItHoldsAnotherWeek() async throws {
        let house = FakeHouse(), src = try source()
        _ = await engine(house).run(sources: [src])
        clock.advance(Self.week)
        _ = await engine(house).run(sources: [src])
        let asked6 = await asked(house)
        XCTAssertEqual(asked6, 6)
        clock.advance(Self.week - 1)
        _ = await engine(house).run(sources: [src])
        let asked7 = await asked(house)
        XCTAssertEqual(asked7, 6, "the new word counts from when the house said it")
        let held = PhoneBackupLedger.decoded(ledger.load()).confirmed[Self.key]?.values.map(\.atMs)
        XCTAssertEqual(Set(held ?? []), [Self.t0 + Self.week])
    }

    func testTheLedgerRuleAtTheBoundary() {
        var l = PhoneBackupLedger()
        l.confirm("k", path: "A.txt", sha256: "aa", nowMs: 1000)
        let w = PhoneBackupLedger.confirmationMaxAgeMs
        XCTAssertEqual(w, 7 * 24 * 60 * 60 * 1000)
        XCTAssertTrue(l.isConfirmed("k", path: "a.txt", sha256: "aa", nowMs: 1000 + w - 1))
        XCTAssertFalse(l.isConfirmed("k", path: "a.txt", sha256: "aa", nowMs: 1000 + w))
        XCTAssertFalse(l.isConfirmed("k", path: "a.txt", sha256: "bb", nowMs: 1000), "other bytes")
        XCTAssertFalse(l.isConfirmed("k", path: "a.txt", sha256: "aa", nowMs: 999), "a clock that went back")
    }

    func testASentFileAWeekOldIsAskedAboutAndNotSkippedOnTheSentMark() async throws {
        let house = FakeHouse(), src = try source()
        _ = await engine(house).run(sources: [src])
        let saved = PhoneBackupLedger.decoded(ledger.load())
        XCTAssertTrue(saved.folders[Self.key]?.values.allSatisfy(\.sent) ?? false, "the first run left them marked sent")
        clock.advance(Self.week + 1)
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        let n = await asked(house)
        XCTAssertEqual(n, 6, "sent but a week old: the house is asked")
        XCTAssertEqual(s.alreadyThere, 3)
    }

    func testUnderAWeekWithTheSameIdentityTheFileIsSkippedWithoutAsking() async throws {
        let house = FakeHouse(), src = try source()
        await house.configure { $0.identity = "tag-A" }
        _ = await engine(house).run(sources: [src])
        clock.advance(Self.week - 1000)
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        let n = await asked(house)
        XCTAssertEqual(n, 3, "no new /check")
        XCTAssertEqual(s.uploaded, 0)
    }

    func testARebuiltHouseAtTheSameAddressIsAskedAboutEverythingAndGetsIt() async throws {
        let house = FakeHouse(), src = try source()
        await house.configure { $0.identity = "tag-A" }
        _ = await engine(house).run(sources: [src])
        clock.advance(1000)                              // well under a week
        let rebuilt = FakeHouse()
        await rebuilt.configure { $0.identity = "tag-B" }
        let outcome = await engine(rebuilt).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        let n = await asked(rebuilt)
        XCTAssertEqual(n, 3, "every file asked, though marked sent")
        XCTAssertEqual(s.uploaded, 3)
    }

    func testBindingToAnotherIdentityClearsTheSentMarksToo() {
        var l = PhoneBackupLedger()
        l.bind(houseTag: "A")
        l.set("k", "1", .init(path: "a.jpg", size: 1, mtimeMs: nil, sha256: "aa", state: "sent",
                              copy: .init(path: "a-copy.jpg", sha256: "cc", state: "sent"),
                              edit: .init(path: "a-edit.jpg", sha256: "ee", state: "sent")))
        l.set("k", "2", .init(path: "b.txt", size: 1, mtimeMs: nil, sha256: "bb", state: "skipped:too_big"))
        l.confirm("k", path: "a.jpg", sha256: "aa", nowMs: 5)
        l.bind(houseTag: "A")
        XCTAssertTrue(l.folders["k"]?["1"]?.sent ?? false, "the same house keeps its marks")
        l.bind(houseTag: "B")
        XCTAssertTrue(l.confirmed.isEmpty)
        let e = l.folders["k"]?["1"]
        XCTAssertEqual(e?.state, "pending")
        XCTAssertEqual(e?.copy?.state, "pending")
        XCTAssertEqual(e?.edit?.state, "pending")
        XCTAssertEqual(l.folders["k"]?["2"]?.state, "skipped:too_big", "a skip stays")
    }

    // MARK: - R8M-PHONES-5: a sent copy and a sent edit are held to the same rule

    static let photoKey = "ios-photos"
    static let editBytes = Data([0xFF, 0xD8, 0xFF, 0xE0]) + Data("edit one".utf8)

    let converter = CountingConverter()

    func photoEngine(_ house: FakeHouse) throws -> PhoneBackupEngine {
        let ledger = self.ledger, clock = self.clock
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("pb-cf-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return PhoneBackupEngine(
            house: house, ledgerFor: { _ in ledger }, converter: converter,
            hooks: .init(sleep: { _ in }, report: { _ in }, nowMs: { clock.now }),
            tempFile: { dir.appendingPathComponent(UUID().uuidString + ".jpg") }
        )
    }

    /// One HEIC photo with an edit, sent and confirmed by a first run.
    func sentPhoto(_ house: FakeHouse) async throws -> FakeSource {
        let src = try FakeSource()
        try src.add("a", path: "IMG_1.HEIC", bytes: PhoneBackupEngineTests.heic("one"))
        src.setEdit("a", fingerprint: "r1", bytes: Self.editBytes)
        let outcome = await (try photoEngine(house)).run(sources: [src])
        guard case .finished(let s) = outcome else { XCTFail("\(outcome)"); return src }
        XCTAssertEqual(s.uploaded, 1)
        XCTAssertEqual(s.copies, 1)
        XCTAssertEqual(s.edits, 1)
        let stored = await house.stored
        XCTAssertEqual(Set(stored.keys), ["IMG_1.HEIC", "IMG_1.jpg", "IMG_1-edited.jpg"])
        return src
    }

    func testASentCopyAndASentEditAWeekOldAreAskedAboutAgainAndSentWhenTheHouseLostThem() async throws {
        let house = FakeHouse()
        let src = try await sentPhoto(house)
        await house.configure { $0.stored["IMG_1.jpg"] = nil; $0.stored["IMG_1-edited.jpg"] = nil }
        clock.advance(Self.week + 1)
        let before = await asked(house)
        let outcome = await (try photoEngine(house)).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        let paths = await house.checks.flatMap { $0 }.map(\.path).dropFirst(before)
        XCTAssertTrue(paths.contains("IMG_1.jpg"), "the copy is asked about: \(paths)")
        XCTAssertTrue(paths.contains("IMG_1-edited.jpg"), "the edit is asked about: \(paths)")
        XCTAssertEqual(s.copies, 1)
        XCTAssertEqual(s.edits, 1)
        let stored = await house.stored
        XCTAssertNotNil(stored["IMG_1.jpg"])
        XCTAssertNotNil(stored["IMG_1-edited.jpg"])
    }

    func testAWeekOldSentCopyAndEditAreAskedAboutByTheirStoredPathAndBytesWithNoExportOrConvert() async throws {
        let house = FakeHouse()
        let src = try await sentPhoto(house)
        let saved = PhoneBackupLedger.decoded(ledger.load()).entry(Self.photoKey, "a")
        let copySha = try XCTUnwrap(saved?.copy?.sha256), editSha = try XCTUnwrap(saved?.edit?.sha256)
        let exports = src.exports, editExports = src.editExports, converted = converter.count
        let before = await asked(house), begun = await house.begins.count
        clock.advance(Self.week + 1)
        let outcome = await (try photoEngine(house)).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        let asked2 = await house.checks.flatMap { $0 }.dropFirst(before)
        XCTAssertEqual(asked2.first { $0.path == "IMG_1.jpg" }?.sha256, copySha)
        XCTAssertEqual(asked2.first { $0.path == "IMG_1-edited.jpg" }?.sha256, editSha)
        XCTAssertEqual(src.exports, exports, "the original was not exported to ask")
        XCTAssertEqual(src.editExports, editExports, "the edit was not rendered to ask")
        XCTAssertEqual(converter.count, converted, "nothing was converted to ask")
        let begun2 = await house.begins.count
        XCTAssertEqual(begun2, begun)
        XCTAssertEqual(s.copies + s.edits + s.uploaded, 0)
        // The house's new word is held: a run just under a week later asks nothing.
        let again = await asked(house)
        clock.advance(Self.week - 1000)
        _ = await (try photoEngine(house)).run(sources: [src])
        let last = await asked(house)
        XCTAssertEqual(last, again)
    }

    func testWhenTheHouseSaysUploadForAWeekOldCopyAndEditItThenExportsConvertsAndSends() async throws {
        let house = FakeHouse()
        let src = try await sentPhoto(house)
        await house.configure { $0.stored["IMG_1.jpg"] = nil; $0.stored["IMG_1-edited.jpg"] = nil }
        let exports = src.exports, editExports = src.editExports, converted = converter.count
        clock.advance(Self.week + 1)
        let outcome = await (try photoEngine(house)).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.copies, 1)
        XCTAssertEqual(s.edits, 1)
        XCTAssertGreaterThan(src.exports, exports)
        XCTAssertGreaterThan(src.editExports, editExports)
        XCTAssertEqual(converter.count, converted + 1)
        let stored = await house.stored
        XCTAssertNotNil(stored["IMG_1.jpg"])
        XCTAssertNotNil(stored["IMG_1-edited.jpg"])
    }

    func testWhenTheHouseAnswersUploadForTheOriginalTheCopyAndTheEditAreSentToo() async throws {
        let house = FakeHouse()
        let src = try await sentPhoto(house)
        // The house lost everything and says "gone" for the original only (the
        // other two confirmations are still fresh, under a week old).
        var l = PhoneBackupLedger.decoded(ledger.load())
        l.unconfirm(Self.photoKey, path: "IMG_1.HEIC")
        ledger.save(l.encoded())
        await house.configure { $0.stored = [:] }
        clock.advance(1000)
        let outcome = await (try photoEngine(house)).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.uploaded, 1)
        XCTAssertEqual(s.copies, 1, "the copy follows its original")
        XCTAssertEqual(s.edits, 1, "the edit follows its original")
        let stored = await house.stored
        XCTAssertEqual(Set(stored.keys), ["IMG_1.HEIC", "IMG_1.jpg", "IMG_1-edited.jpg"])
    }

    func testUnderAWeekWithTheSameIdentityTheCopyAndTheEditAreSkippedWithoutAsking() async throws {
        let house = FakeHouse()
        await house.configure { $0.identity = "tag-A" }
        let src = try await sentPhoto(house)
        let before = await asked(house)
        let begun = await house.begins.count
        clock.advance(Self.week - 1000)
        let outcome = await (try photoEngine(house)).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        let after = await asked(house)
        XCTAssertEqual(after, before, "no new /check for the original, the copy or the edit")
        let begun2 = await house.begins.count
        XCTAssertEqual(begun2, begun)
        XCTAssertEqual(s.copies + s.edits + s.uploaded, 0)
    }

    // MARK: - identity

    func testADifferentHouseIdentityAtTheSameAddressStartsWithNoConfirmations() async throws {
        let house = FakeHouse(), src = try source()
        await house.configure { $0.identity = "tag-A" }
        _ = await engine(house).run(sources: [src])
        _ = await engine(house).run(sources: [src])
        let asked8 = await asked(house)
        XCTAssertEqual(asked8, 3, "the same house: held")

        // The house is rebuilt: same ledger (same address and person), new key.
        let rebuilt = FakeHouse()
        await rebuilt.configure { $0.identity = "tag-B" }
        let outcome = await engine(rebuilt).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        let asked9 = await asked(rebuilt)
        XCTAssertEqual(asked9, 3, "every file was asked about")
        XCTAssertEqual(s.uploaded, 3, "and the new house had none of them")
        let saved = PhoneBackupLedger.decoded(ledger.load())
        XCTAssertEqual(saved.houseTag, "tag-B")
    }

    func testAHouseWithNoIdentityAfterOneThatHadStartsOverToo() async throws {
        let house = FakeHouse(), src = try source(1)
        await house.configure { $0.identity = "tag-A" }
        _ = await engine(house).run(sources: [src])
        let bare = FakeHouse()
        _ = await engine(bare).run(sources: [src])
        let asked10 = await asked(bare)
        XCTAssertEqual(asked10, 1)
    }

    // MARK: - what left the plan, and old ledgers

    func testAConfirmationWhosePathOrBytesLeftThePlanIsDropped() {
        var l = PhoneBackupLedger()
        l.set("k", "1", .init(path: "a.txt", size: 1, mtimeMs: nil, sha256: "aa"))
        l.set("k", "2", .init(path: "b.txt", size: 1, mtimeMs: nil, sha256: "bb",
                              copy: .init(path: "b.jpg", sha256: "cc", state: "sent")))
        let now: Int64 = 5000
        l.confirm("k", path: "a.txt", sha256: "aa", nowMs: now)          // in the plan
        l.confirm("k", path: "b.jpg", sha256: "cc", nowMs: now)          // a copy: in the plan
        l.confirm("k", path: "b.txt", sha256: "OLD", nowMs: now)         // the bytes changed
        l.confirm("k", path: "gone.txt", sha256: "dd", nowMs: now)       // the path left
        l.confirm("k", path: "old.txt", sha256: "ee", nowMs: now)
        l.set("k", "3", .init(path: "old.txt", size: 1, mtimeMs: nil, sha256: "ee"))
        l.pruneConfirmations("k", nowMs: now + PhoneBackupLedger.confirmationMaxAgeMs)   // all a week old
        XCTAssertTrue(l.confirmed["k"]?.isEmpty ?? false, "a week old: none held")
        l.confirm("k", path: "a.txt", sha256: "aa", nowMs: now)
        l.confirm("k", path: "b.jpg", sha256: "cc", nowMs: now)
        l.confirm("k", path: "b.txt", sha256: "OLD", nowMs: now)
        l.confirm("k", path: "gone.txt", sha256: "dd", nowMs: now)
        l.pruneConfirmations("k", nowMs: now + 1)
        XCTAssertEqual(Set(l.confirmed["k"]?.keys.map { $0 } ?? []), ["a.txt", "b.jpg"])
    }

    func testAFileThatChangedOnThePhoneIsAskedAboutAndOnlyTheNewBytesAreHeld() async throws {
        let house = FakeHouse(), src = try source(1)
        _ = await engine(house).run(sources: [src])
        try src.add("f0", path: "f0.txt", bytes: Data("a different file, longer".utf8))
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.uploaded, 1)
        let held = PhoneBackupLedger.decoded(ledger.load()).confirmed[Self.key] ?? [:]
        XCTAssertEqual(held.values.map(\.sha256), [PhoneBackupRules.sha256(of: Data("a different file, longer".utf8))])
    }

    func testALedgerWithUntimedConfirmationsReadsAsUnconfirmedAndTheRunAsks() async throws {
        let old = #"{"version":1,"folders":{},"openUploads":[],"confirmed":{"ios-folder:x":{"f0.txt":"abc"}}}"#
        let decoded = PhoneBackupLedger.decoded(Data(old.utf8))
        XCTAssertTrue(decoded.confirmed.isEmpty)
        XCTAssertFalse(decoded.isConfirmed(Self.key, path: "f0.txt", sha256: "abc", nowMs: Self.t0))

        let src = try source(1)
        let house = FakeHouse()
        let sha = PhoneBackupRules.sha256(of: Data("file 0".utf8))
        await house.configure { $0.stored["f0.txt"] = sha }
        let seed = #"{"version":1,"folders":{},"openUploads":[],"confirmed":{"ios-folder:x":{"f0.txt":"\#(sha)"}}}"#
        ledger.save(Data(seed.utf8))
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        let asked11 = await asked(house)
        XCTAssertEqual(asked11, 1, "the old untimed record was not trusted")
        XCTAssertEqual(s.alreadyThere, 1)
    }

    func testTimedConfirmationsSurviveSaveAndLoad() {
        var l = PhoneBackupLedger()
        l.bind(houseTag: "t")
        l.confirm("k", path: "A.txt", sha256: "aa", nowMs: 42)
        let back = PhoneBackupLedger.decoded(l.encoded())
        XCTAssertEqual(back.houseTag, "t")
        XCTAssertEqual(back.confirmed["k"]?["a.txt"], .init(sha256: "aa", atMs: 42))
    }

    // MARK: - IOS-FIXES-3: the per-person limit ends the run

    func testTheHousesLimitOnACheckedFileEndsTheRunAndSaysSo() async throws {
        let house = FakeHouse()
        await house.configure { h in
            h.checkOverride = { f in
                f.path == "f1.txt"
                    ? PhoneBackupCheckResult(path: f.path, status: "refused", code: "limit_reached", detail: nil) : nil
            }
        }
        let src = try source(4)
        let outcome = await engine(house).run(sources: [src])
        guard case .stopped(let code, let said, let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(code, "limit_reached")
        XCTAssertEqual(said, "Your space on the house is full, so the backup stopped. An admin can change it in Settings → Household → People.")
        XCTAssertEqual(said, PhoneBackupStrings.spaceFull)
        XCTAssertTrue(s.skipped.isEmpty, "it isn't a skipped file")
        let begins = await house.begins.map(\.path)
        XCTAssertTrue(begins.isEmpty, "nothing was sent after the house said the space is full: \(begins)")
        let saved = PhoneBackupLedger.decoded(ledger.load())
        XCTAssertFalse(saved.folders[Self.key]?.values.contains { $0.skippedCode != nil } ?? true,
                       "no file was marked skipped for it")
    }

    func testTheHousesOwnWordsAreShownWhenItGivesThem() async throws {
        let said = "You've reached your 50 GB phone backup limit."
        let house = FakeHouse()
        await house.configure { h in
            h.checkOverride = { f in
                PhoneBackupCheckResult(path: f.path, status: "refused", code: "limit_reached", detail: said)
            }
        }
        let outcome = await engine(house).run(sources: [try source(2)])
        guard case .stopped(let code, let detail, _) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(code, "limit_reached")
        XCTAssertEqual(detail, said)
    }
}
