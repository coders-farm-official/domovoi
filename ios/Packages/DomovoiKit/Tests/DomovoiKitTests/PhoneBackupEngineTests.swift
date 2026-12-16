import CryptoKit
import Foundation
import XCTest
@testable import DomovoiKit

// ---------------------------------------------------------------------------
// The engine against a house in memory: the states a run ends in, every
// refusal §3.13b names, resuming from `received`, at most 4 uploads open,
// the original before its copy, nothing converted twice, and the edit
// scheme of 160-0025 (replace, not_replaceable, remove).
// ---------------------------------------------------------------------------

/// The house, in memory. Stores what was finished, checks every chunk's
/// offset and the whole file's SHA-256 as the real one does.
actor FakeHouse: PhoneBackupHouse {
    struct Upload { var file: PhoneBackupFile; var bytes: Data }

    var statusAnswer = PhoneBackupStatus(
        person: PhoneBackupPerson(id: 3, name: "Sam"), housePath: "Pictures › Phone backups › Sam › Phone",
        videosHousePath: "Videos › Phone backups › Sam › Phone", limitBytes: 1 << 30, usedBytes: 0
    )
    var stored: [String: String] = [:]
    var uploads: [String: Upload] = [:]
    var log: [String] = []
    var checks: [[PhoneBackupFile]] = []
    var begins: [PhoneBackupFile] = []
    var puts: [(offset: Int64, count: Int)] = []
    var removes: [(path: String, sha: String)] = []
    var open = 0
    var maxOpen = 0
    var putDelayNs: UInt64 = 0
    var nextID = 0
    var finishes = 0

    var refuseStatus: PhoneBackupRefusal?
    var refuseChecks: [PhoneBackupRefusal] = []
    var refuseBegin: (@Sendable (PhoneBackupFile) -> PhoneBackupRefusal?)?
    var refusePuts: [PhoneBackupRefusal] = []
    var refuseFinish: [String: PhoneBackupRefusal] = [:]
    var refuseRemove: PhoneBackupRefusal?
    var checkOverride: (@Sendable (PhoneBackupFile) -> PhoneBackupCheckResult?)?
    var startAt: [String: Int64] = [:]
    /// What `begin` says was `received` for a path, whatever it holds (a bad
    /// house's), and what every `put` says it has.
    var begunReceived: [String: Int64] = [:]
    var putSays: Int64?
    /// Answers to give to the next puts, in order, ignoring the data (a
    /// bad house's); once spent the house is honest again.
    var putQueue: [Int64] = []
    /// A runaway guard so a test of a loop can't hang: past this many puts
    /// the house fails the run.
    var putCap = 60
    /// A finish that always sends the phone back (a bad house's).
    var finishAlwaysSays: PhoneBackupRefusal?
    /// Why this house hasn't proved its pinned key (nil: it has).
    var unproved: String?

    func unprovedLine() async -> String? { unproved }

    /// The identity this house proved (nil: none to name).
    var identity: String?
    func identityTag() async -> String? { identity }

    func configure(_ body: @Sendable (isolated FakeHouse) -> Void) { body(self) }

    func status() async throws -> PhoneBackupStatus {
        log.append("status")
        if let r = refuseStatus { throw r }
        return statusAnswer
    }

    func addFolder(key: String, label: String) async throws -> PhoneBackupFolderAnswer {
        log.append("folder \(key)")
        return PhoneBackupFolderAnswer(id: 7, key: key, label: label)
    }

    func check(folderID: Int, files: [PhoneBackupFile]) async throws -> PhoneBackupCheckAnswer {
        log.append("check \(files.count)")
        checks.append(files)
        if !refuseChecks.isEmpty { throw refuseChecks.removeFirst() }
        return PhoneBackupCheckAnswer(files: files.map { f in
            if let o = checkOverride?(f) { return o }
            if stored[f.path] == f.sha256 { return PhoneBackupCheckResult(path: f.path, status: "have") }
            if let r = f.replacesSha256 {
                return stored[f.path] == r
                    ? PhoneBackupCheckResult(path: f.path, status: "upload", replaces: true)
                    : PhoneBackupCheckResult(path: f.path, status: "refused", code: "not_replaceable", detail: "Changed on the house.")
            }
            return PhoneBackupCheckResult(path: f.path, status: "upload")
        }, usedBytes: 10, limitBytes: 1 << 30)
    }

    func begin(folderID: Int, file: PhoneBackupFile) async throws -> PhoneBackupUploadAnswer {
        log.append("begin \(file.path)")
        begins.append(file)
        if begins.count > putCap { throw PhoneBackupRefusal(status: 500, code: "test_runaway") }
        if let r = refuseBegin?(file) { throw r }
        if let (id, u) = uploads.first(where: { $0.value.file.path == file.path && $0.value.file.sha256 == file.sha256 }) {
            uploads[id]?.file = file
            return PhoneBackupUploadAnswer(uploadId: id, received: Int64(u.bytes.count), size: file.size, resumed: true)
        }
        nextID += 1
        let id = "u\(nextID)"
        if let said = begunReceived[file.path] {
            uploads[id] = Upload(file: file, bytes: Data())
            return PhoneBackupUploadAnswer(uploadId: id, received: said, size: file.size)
        }
        let start = startAt[file.path] ?? 0
        let data = Data(repeating: 0, count: Int(start))
        uploads[id] = Upload(file: file, bytes: data)
        open += 1
        maxOpen = max(maxOpen, open)
        return PhoneBackupUploadAnswer(uploadId: id, received: start, size: file.size)
    }

    /// For a resume test: the bytes already "received" must be the file's.
    func seed(_ id: String, with prefix: Data) { uploads[id]?.bytes = prefix }

    func put(uploadID: String, offset: Int64, bytes: Data) async throws -> PhoneBackupChunkAnswer {
        puts.append((offset, bytes.count))
        if puts.count > putCap { throw PhoneBackupRefusal(status: 500, code: "test_runaway") }
        if !putQueue.isEmpty { return PhoneBackupChunkAnswer(received: putQueue.removeFirst(), size: 0) }
        if !refusePuts.isEmpty { throw refusePuts.removeFirst() }
        if let said = putSays { return PhoneBackupChunkAnswer(received: said, size: 0) }
        if putDelayNs > 0 { try await Task.sleep(nanoseconds: putDelayNs) }
        guard var u = uploads[uploadID] else { throw PhoneBackupRefusal(status: 404, code: "no_upload") }
        guard offset == Int64(u.bytes.count) else {
            throw PhoneBackupRefusal(status: 409, code: "wrong_offset", received: Int64(u.bytes.count))
        }
        u.bytes.append(bytes)
        uploads[uploadID] = u
        return PhoneBackupChunkAnswer(received: Int64(u.bytes.count), size: u.file.size)
    }

    func finish(uploadID: String) async throws -> PhoneBackupFinishAnswer {
        finishes += 1
        if finishes > putCap { throw PhoneBackupRefusal(status: 500, code: "test_runaway") }
        if let r = finishAlwaysSays { throw r }
        guard let u = uploads[uploadID] else { throw PhoneBackupRefusal(status: 404, code: "no_upload") }
        if let r = refuseFinish.removeValue(forKey: u.file.path), u.file.replacesSha256 != nil || r.code != "not_replaceable" {
            throw r
        }
        guard Int64(u.bytes.count) == u.file.size else {
            throw PhoneBackupRefusal(status: 409, code: "not_complete", received: Int64(u.bytes.count))
        }
        let sha = SHA256.hash(data: u.bytes).map { String(format: "%02x", $0) }.joined()
        guard sha == u.file.sha256 else {
            uploads[uploadID] = nil
            open -= 1
            throw PhoneBackupRefusal(status: 422, code: "hash_mismatch")
        }
        let replaced = u.file.replacesSha256 != nil && stored[u.file.path] == u.file.replacesSha256
        stored[u.file.path] = sha
        uploads[uploadID] = nil
        open -= 1
        log.append("finish \(u.file.path)")
        return PhoneBackupFinishAnswer(replaced: replaced, usedBytes: 100, limitBytes: 1 << 30)
    }

    func cancel(uploadID: String) async throws {
        if uploads.removeValue(forKey: uploadID) != nil { open -= 1 }
        log.append("cancel \(uploadID)")
    }

    func remove(folderID: Int, path: String, sha256: String) async throws -> PhoneBackupRemoveAnswer {
        removes.append((path, sha256))
        if let r = refuseRemove { throw r }
        guard stored[path] == sha256 else { throw PhoneBackupRefusal(status: 404, code: "no_file") }
        stored[path] = nil
        return PhoneBackupRemoveAnswer(usedBytes: 50)
    }
}

/// A folder of files in a temporary directory, with edits for the tests.
final class FakeSource: PhoneBackupSource, @unchecked Sendable {
    let key: String
    let label = "Test"
    let fromPhotoLibrary: Bool
    let dir: URL
    private let lock = NSLock()
    private var _items: [PhoneBackupItem] = []
    private var _fingerprints: [String: String] = [:]
    private var _edits: [String: Data] = [:]
    private var _exports = 0
    private var _editExports = 0

    init(key: String = "ios-photos", photos: Bool = true) throws {
        self.key = key
        fromPhotoLibrary = photos
        dir = FileManager.default.temporaryDirectory.appendingPathComponent("pb-src-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    }

    var exports: Int { lock.withLock { _exports } }
    var editExports: Int { lock.withLock { _editExports } }

    /// The file an item's bytes live in (ids may hold `/`).
    func file(_ id: String) -> URL { dir.appendingPathComponent(id.replacingOccurrences(of: "/", with: "_")) }

    func add(_ id: String, path: String, bytes: Data, edited: Bool? = nil, changed: Bool = true) throws {
        try bytes.write(to: file(id))
        lock.withLock {
            _items.removeAll { $0.id == id }
            _items.append(PhoneBackupItem(id: id, path: path, size: fromPhotoLibrary ? nil : Int64(bytes.count),
                                          mtimeMs: 1_700_000_000_000, isVideo: PhoneBackupRules.isVideo(path: path),
                                          edited: edited, changed: changed))
        }
    }

    func setEdit(_ id: String, fingerprint: String?, bytes: Data?, changed: Bool = true) {
        lock.withLock {
            _fingerprints[id] = fingerprint
            _edits[id] = bytes
            if let i = _items.firstIndex(where: { $0.id == id }) {
                let it = _items[i]
                _items[i] = PhoneBackupItem(id: it.id, path: it.path, size: it.size, mtimeMs: it.mtimeMs, isVideo: it.isVideo,
                                            edited: fingerprint != nil, changed: changed)
            }
        }
    }

    func scan(assigned: [String: String], taken: Set<String>, changeToken: Data?) async throws -> PhoneBackupScan {
        lock.withLock {
            PhoneBackupScan(items: _items.map { it in
                PhoneBackupItem(id: it.id, path: assigned[it.id] ?? it.path, size: it.size, mtimeMs: it.mtimeMs,
                                isVideo: it.isVideo, uti: it.uti, edited: it.edited, changed: it.changed)
            }, changeToken: Data("token".utf8))
        }
    }

    func export(_ item: PhoneBackupItem) async throws -> PhoneBackupExport {
        lock.withLock { _exports += 1 }
        let url = file(item.id)
        guard FileManager.default.fileExists(atPath: url.path) else { throw PhoneBackupRefusal(status: 0, code: "unreadable") }
        return PhoneBackupExport(url: url)
    }

    func editFingerprint(_ item: PhoneBackupItem) async throws -> String? {
        lock.withLock { _fingerprints[item.id] }
    }

    func exportEdit(_ item: PhoneBackupItem) async throws -> PhoneBackupExport {
        lock.withLock { _editExports += 1 }
        guard let bytes = lock.withLock({ _edits[item.id] }) else { throw PhoneBackupRefusal(status: 0, code: "unreadable") }
        let url = dir.appendingPathComponent("edit-\(UUID().uuidString)")
        try bytes.write(to: url)
        return PhoneBackupExport(url: url) { try? FileManager.default.removeItem(at: url) }
    }
}

/// Counts conversions, writes a small JPEG-shaped file, or fails on purpose.
final class CountingConverter: PhoneBackupConverting, @unchecked Sendable {
    private let lock = NSLock()
    private var _count = 0
    private var _concurrent = 0
    private var _maxConcurrent = 0
    var fail = false

    var count: Int { lock.withLock { _count } }
    var maxConcurrent: Int { lock.withLock { _maxConcurrent } }

    func convert(_ source: URL, plan: PhoneBackupRules.CopyPlan, to destination: URL) throws {
        lock.withLock { _count += 1; _concurrent += 1; _maxConcurrent = max(_maxConcurrent, _concurrent) }
        defer { lock.withLock { _concurrent -= 1 } }
        Thread.sleep(forTimeInterval: 0.01)
        if lock.withLock({ fail }) { throw PhoneBackupJpeg.Failure.damaged }
        var jpeg = Data([0xFF, 0xD8, 0xFF, 0xE0])
        jpeg.append(try Data(contentsOf: source).prefix(32))
        jpeg.append(Data("copy".utf8))
        try jpeg.write(to: destination)
    }
}

/// What the hooks saw.
final class Seen: @unchecked Sendable {
    private let lock = NSLock()
    private var _sleeps: [Int64] = []
    private var _events: [PhoneBackupEvent] = []
    var sleeps: [Int64] { lock.withLock { _sleeps } }
    var events: [PhoneBackupEvent] { lock.withLock { _events } }
    func slept(_ ms: Int64) { lock.withLock { _sleeps.append(ms) } }
    func saw(_ e: PhoneBackupEvent) { lock.withLock { _events.append(e) } }
}

final class PhoneBackupEngineTests: XCTestCase {

    let ledger = PhoneBackupMemoryLedger()
    let converter = CountingConverter()
    let seen = Seen()
    var tempDir: URL!

    override func setUpWithError() throws {
        tempDir = FileManager.default.temporaryDirectory.appendingPathComponent("pb-tmp-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: tempDir, withIntermediateDirectories: true)
    }

    func engine(_ house: FakeHouse, voiceTurn: @escaping @Sendable () -> Bool = { false },
                roomMode: @escaping @Sendable () -> Bool = { false }) -> PhoneBackupEngine {
        let ledger = self.ledger, seen = self.seen, dir = self.tempDir!
        return PhoneBackupEngine(
            house: house,
            ledgerFor: { _ in ledger },
            converter: converter,
            hooks: .init(
                sleep: { ms in seen.slept(ms) },
                voiceTurn: voiceTurn,
                roomMode: roomMode,
                report: { seen.saw($0) }
            ),
            tempFile: { dir.appendingPathComponent(UUID().uuidString + ".jpg") }
        )
    }

    static func bytes(_ s: String, count: Int = 0) -> Data {
        var d = Data(s.utf8)
        if count > d.count { d.append(Data(repeating: 0x41, count: count - d.count)) }
        return d
    }

    static func heic(_ tag: String) -> Data {
        var d = PhoneBackupRulesTests.heicHead()
        d.append(Data(tag.utf8))
        return d
    }

    static func sha(_ d: Data) -> String { PhoneBackupRules.sha256(of: d) }

    // MARK: - a plain run

    func testARunHashesChecksUploadsAndFinishesThenSendsNothingTheSecondTime() async throws {
        let house = FakeHouse()
        let src = try FakeSource()
        try src.add("a", path: "2024/IMG_1.JPG", bytes: Self.bytes("one", count: 100))
        try src.add("b", path: "2024/IMG_2.MOV", bytes: Self.bytes("two", count: 50))
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.uploaded, 2)
        let stored = await house.stored
        XCTAssertEqual(stored["2024/IMG_1.JPG"], Self.sha(Self.bytes("one", count: 100)))
        XCTAssertEqual(stored["2024/IMG_2.MOV"], Self.sha(Self.bytes("two", count: 50)))
        let log = await house.log
        XCTAssertEqual(Array(log.prefix(3)), ["status", "folder ios-photos", "check 2"])
        XCTAssertEqual(converter.count, 0, "JPEG and MOV get no copy")
        let firstExports = src.exports

        let again = await engine(house).run(sources: [src])
        guard case .finished(let s2) = again else { return XCTFail("\(again)") }
        XCTAssertEqual(s2.uploaded, 0)
        XCTAssertEqual(src.exports, firstExports, "nothing is read again")
        let checks = await house.checks
        XCTAssertEqual(checks.count, 1, "nothing is checked again")
        XCTAssertGreaterThan(ledger.saves, 0)
    }

    func testWhatTheHouseHasIsNotSentAndChecksAreAtMost500() async throws {
        let house = FakeHouse()
        let src = try FakeSource(key: "ios-folder:x", photos: false)
        for i in 0..<1001 { try src.add("f\(i)", path: "f\(i).txt", bytes: Self.bytes("file \(i)")) }
        await house.configure { h in
            for i in 0..<1001 { h.stored["f\(i).txt"] = PhoneBackupRules.sha256(of: Data("file \(i)".utf8)) }
        }
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.alreadyThere, 1001)
        XCTAssertEqual(s.uploaded, 0)
        let sizes = await house.checks.map(\.count)
        XCTAssertEqual(sizes, [500, 500, 1])
        let begins = await house.begins
        XCTAssertTrue(begins.isEmpty)
    }

    func testAtMostFourUploadsAreOpenAtOnce() async throws {
        let house = FakeHouse()
        await house.configure { $0.putDelayNs = 20_000_000 }
        let src = try FakeSource(key: "ios-folder:y", photos: false)
        for i in 0..<12 { try src.add("f\(i)", path: "f\(i).bin", bytes: Self.bytes("payload \(i)", count: 64)) }
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.uploaded, 12)
        let maxOpen = await house.maxOpen
        XCTAssertLessThanOrEqual(maxOpen, 4)
        XCTAssertGreaterThan(maxOpen, 1, "uploads do run side by side")
    }

    func testChunksFollowTheHousesSizeAndAResumeStartsFromReceived() async throws {
        let house = FakeHouse()
        let data = Self.bytes("resume me", count: 10)
        await house.configure { h in
            h.statusAnswer = PhoneBackupStatus(person: .init(id: 3, name: "Sam"), housePath: "P", limitBytes: 1 << 30,
                                               usedBytes: 0, rules: PhoneBackupHouseRules(chunkMaxBytes: 4))
        }
        let src = try FakeSource(key: "k", photos: false)
        try src.add("a", path: "a.bin", bytes: data)
        // An earlier run got the first 3 bytes there and was stopped.
        _ = try await house.begin(folderID: 7, file: PhoneBackupFile(path: "a.bin", size: 10, mtimeMs: nil, sha256: Self.sha(data)))
        await house.seed("u1", with: data.prefix(3))
        let outcome = await engine(house).run(sources: [src])
        guard case .finished = outcome else { return XCTFail("\(outcome)") }
        let puts = await house.puts
        XCTAssertEqual(puts.map(\.offset), [3, 7])
        XCTAssertEqual(puts.map(\.count), [4, 3])
        let stored = await house.stored
        XCTAssertEqual(stored["a.bin"], Self.sha(data))
    }

    func testWrongOffsetGoesOnFromWhatTheHouseHas() async throws {
        let house = FakeHouse()
        await house.configure { $0.refusePuts = [PhoneBackupRefusal(status: 409, code: "wrong_offset", received: 0)] }
        let src = try FakeSource(key: "k", photos: false)
        try src.add("a", path: "a.bin", bytes: Self.bytes("abc"))
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.uploaded, 1)
    }

    // MARK: - refusals

    func testLimitReachedStopsTheRunAndShowsDetailExactly() async throws {
        let detail = "You've reached your 50 GB phone backup limit. An admin can change it in Settings → Household → People."
        let house = FakeHouse()
        await house.configure { h in
            h.refuseBegin = { f in
                f.path == "b.bin" ? PhoneBackupRefusal(status: 403, code: "limit_reached", detail: detail) : nil
            }
        }
        let src = try FakeSource(key: "k", photos: false)
        try src.add("a", path: "a.bin", bytes: Self.bytes("a"))
        try src.add("b", path: "b.bin", bytes: Self.bytes("b"))
        let outcome = await engine(house).run(sources: [src])
        guard case .stopped(let code, let said, _) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(code, "limit_reached")
        XCTAssertEqual(said, detail)
    }

    func testHouseFullOnAChunkStopsTheRun() async throws {
        let house = FakeHouse()
        await house.configure {
            $0.refusePuts = [PhoneBackupRefusal(status: 507, code: "house_full", detail: "The house ran out of space, so this wasn't backed up.")]
        }
        let src = try FakeSource(key: "k", photos: false)
        try src.add("a", path: "a.bin", bytes: Self.bytes("a"))
        let outcome = await engine(house).run(sources: [src])
        XCTAssertEqual(outcome, .stopped(code: "house_full", detail: "The house ran out of space, so this wasn't backed up.",
                                         outcome.summary ?? PhoneBackupSummary()))
    }

    func testALimitAlreadyReachedStopsBeforeAnythingIsRead() async throws {
        let house = FakeHouse()
        await house.configure { h in
            h.statusAnswer = PhoneBackupStatus(person: .init(id: 3, name: "Sam"), housePath: "P", limitBytes: 10, usedBytes: 10,
                                               limitReached: true, limitMessage: "Limit words.")
        }
        let src = try FakeSource(key: "k", photos: false)
        try src.add("a", path: "a.bin", bytes: Self.bytes("a"))
        let outcome = await engine(house).run(sources: [src])
        guard case .stopped(_, let detail, _) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(detail, "Limit words.")
        XCTAssertEqual(src.exports, 0)
    }

    func testSlowDownAndTooManyUploadsWaitForRetryAfter() async throws {
        let house = FakeHouse()
        await house.configure { h in
            h.refuseChecks = [PhoneBackupRefusal(status: 429, code: "slow_down", detail: "Too many.", retryAfterMs: 30_000)]
            final class Once: @unchecked Sendable { var done = false }
            let once = Once()
            h.refuseBegin = { _ in
                if once.done { return nil }
                once.done = true
                return PhoneBackupRefusal(status: 429, code: "too_many_uploads", detail: "4 open.", retryAfterMs: 5_000)
            }
        }
        let src = try FakeSource(key: "k", photos: false)
        try src.add("a", path: "a.bin", bytes: Self.bytes("a"))
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.uploaded, 1)
        XCTAssertEqual(seen.sleeps, [30_000, 5_000])
        XCTAssertTrue(seen.events.contains(.waiting(ms: 30_000)))
    }

    func testBadNameTooBigAndNoVideosFolderAreSkippedAndListedWhileTheRestGoes() async throws {
        let house = FakeHouse()
        await house.configure { h in
            h.checkOverride = { f in
                switch f.path {
                case "bad:name.txt": return PhoneBackupCheckResult(path: f.path, status: "refused", code: "bad_name", detail: "Bad name.")
                case "clip.mov":
                    return PhoneBackupCheckResult(path: f.path, status: "refused", code: "no_videos_folder", detail: "No Videos folder.")
                default: return nil
                }
            }
            h.refuseBegin = { f in
                f.path == "huge.bin" ? PhoneBackupRefusal(status: 413, code: "too_big", detail: "Too big.") : nil
            }
        }
        let src = try FakeSource(key: "k", photos: false)
        try src.add("1", path: "bad:name.txt", bytes: Self.bytes("1"))
        try src.add("2", path: "clip.mov", bytes: Self.bytes("2"))
        try src.add("3", path: "huge.bin", bytes: Self.bytes("3"))
        try src.add("4", path: "ok.txt", bytes: Self.bytes("4"))
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.uploaded, 1)
        XCTAssertEqual(Set(s.skipped.map(\.code)), ["bad_name", "no_videos_folder", "too_big"])
        XCTAssertEqual(s.skipped.first { $0.path == "clip.mov" }?.detail, "No Videos folder.")
        let stored = await house.stored
        XCTAssertNil(stored["clip.mov"], "a video never goes to Pictures")
        XCTAssertEqual(PhoneBackupLedger.decoded(ledger.load()).entry("k", "2")?.skippedCode, "no_videos_folder")
    }

    func testGateRefusalsAwayAndNoAnswerEndTheRunWithTheirWords() async throws {
        for (refusal, expect) in [
            (PhoneBackupRefusal(status: 409, code: "no_owner", detail: "Choose who."), "no_owner"),
            (PhoneBackupRefusal(status: 403, code: "shared_screen", detail: "Shared."), "shared_screen"),
        ] {
            let house = FakeHouse()
            await house.configure { $0.refuseStatus = refusal }
            let outcome = await engine(house).run(sources: [])
            XCTAssertEqual(outcome, .notAllowed(code: expect, detail: refusal.detail!))
        }
        let away = FakeHouse()
        await away.configure { $0.refuseStatus = PhoneBackupRefusal(status: 403, code: "away", detail: "Only at home.") }
        let a = await engine(away).run(sources: [])
        guard case .pausedUntilHome(let d, _) = a else { return XCTFail("\(a)") }
        XCTAssertEqual(d, "Only at home.")
        let gone = FakeHouse()
        await gone.configure { $0.refuseStatus = PhoneBackupRefusal(status: 0, code: PhoneBackupRefusal.unreachable) }
        let g = await engine(gone).run(sources: [])
        guard case .pausedUntilHome = g else { return XCTFail("\(g)") }
    }

    func testARefusalNothingHandlesEndsTheRunWithTheHousesWords() async throws {
        let house = FakeHouse()
        await house.configure { h in
            h.refuseChecks = [PhoneBackupRefusal(status: 409, code: "too_many_folders", detail: "A phone can back up at most 50 folders.")]
        }
        let src = try FakeSource(key: "k", photos: false)
        try src.add("a", path: "a.bin", bytes: Self.bytes("a"))
        let outcome = await engine(house).run(sources: [src])
        guard case .failed(let detail, _) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(detail, "A phone can back up at most 50 folders.")
    }

    func testARoomNeverBacksUp() async throws {
        let house = FakeHouse()
        let outcome = await engine(house, roomMode: { true }).run(sources: [])
        XCTAssertEqual(outcome, .roomMode)
        let log = await house.log
        XCTAssertTrue(log.isEmpty)
    }

    func testAnUnfinishedUploadFromAnEarlierRunIsCancelledWhenTheHouseIsFull() async throws {
        var seeded = PhoneBackupLedger()
        seeded.opened(.init(uploadID: "old", folderID: 7, path: "gone.bin", sha256: "00"))
        ledger.save(seeded.encoded())
        let house = FakeHouse()
        await house.configure { h in
            final class Once: @unchecked Sendable { var done = false }
            let once = Once()
            h.refuseBegin = { _ in
                if once.done { return nil }
                once.done = true
                return PhoneBackupRefusal(status: 429, code: "too_many_uploads", detail: "4 open.", retryAfterMs: 5_000)
            }
        }
        let src = try FakeSource(key: "k", photos: false)
        try src.add("a", path: "a.bin", bytes: Self.bytes("a"))
        _ = await engine(house).run(sources: [src])
        let log = await house.log
        XCTAssertTrue(log.contains("cancel old"))
        XCTAssertTrue(PhoneBackupLedger.decoded(ledger.load()).openUploads.isEmpty)
    }

    // MARK: - HEIC copies

    func testAHeicIsSentFirstThenItsJpegCopyAndIsNeverConvertedTwice() async throws {
        let house = FakeHouse()
        let src = try FakeSource()
        try src.add("a", path: "2024/IMG_1.HEIC", bytes: Self.heic("one"))
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.copies, 1)
        XCTAssertEqual(converter.count, 1)
        let log = await house.log
        let original = try XCTUnwrap(log.firstIndex(of: "finish 2024/IMG_1.HEIC"))
        let copy = try XCTUnwrap(log.firstIndex(of: "begin 2024/IMG_1.jpg"))
        XCTAssertLessThan(original, copy, "the original is safe before the copy starts")
        let stored = await house.stored
        XCTAssertNotNil(stored["2024/IMG_1.jpg"])
        XCTAssertEqual(PhoneBackupLedger.decoded(ledger.load()).entry("ios-photos", "a")?.copy?.state, "sent")
        // The JPEG copy counts toward the limit: it was uploaded like any file.
        let got1 = await house.begins.contains { $0.path == "2024/IMG_1.jpg" }
        XCTAssertTrue(got1)

        _ = await engine(house).run(sources: [src])
        XCTAssertEqual(converter.count, 1, "a copy the house has is never made again")
        // Nothing left in the copies' folder.
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: tempDir.path), [])
    }

    func testACopyNameTakenByARealJpegFallsBack() async throws {
        let house = FakeHouse()
        let src = try FakeSource(key: "ios-folder:z", photos: false)
        try src.add("2024/IMG_1.HEIC", path: "2024/IMG_1.HEIC", bytes: Self.heic("one"))
        try src.add("2024/IMG_1.JPG", path: "2024/IMG_1.JPG", bytes: Self.bytes("a real jpeg"))
        _ = await engine(house).run(sources: [src])
        let stored = await house.stored
        XCTAssertNotNil(stored["2024/IMG_1.HEIC.jpg"])
        XCTAssertNil(stored["2024/IMG_1.jpg"])
    }

    func testAFailedConversionKeepsTheOriginalIsTriedOnceMoreThenLeft() async throws {
        converter.fail = true
        let house = FakeHouse()
        let src = try FakeSource()
        try src.add("a", path: "IMG_1.HEIC", bytes: Self.heic("one"))
        let first = await engine(house).run(sources: [src])
        guard case .finished = first else { return XCTFail("\(first)") }
        let stored = await house.stored
        XCTAssertNotNil(stored["IMG_1.HEIC"], "a failed copy never blocks the original")
        XCTAssertEqual(converter.count, 1)
        _ = await engine(house).run(sources: [src])
        XCTAssertEqual(converter.count, 2, "tried once more")
        let third = await engine(house).run(sources: [src])
        XCTAssertEqual(converter.count, 2, "then left")
        XCTAssertEqual(third.summary?.copyFailures, 1)
    }

    func testARestartBetweenTheOriginalAndItsCopyMakesOnlyTheCopy() async throws {
        let house = FakeHouse()
        let src = try FakeSource()
        let data = Self.heic("one")
        try src.add("a", path: "IMG_1.HEIC", bytes: data)
        var seeded = PhoneBackupLedger()
        seeded.set("ios-photos", "a", .init(path: "IMG_1.HEIC", size: Int64(data.count), mtimeMs: 1_700_000_000_000,
                                            sha256: Self.sha(data), state: "sent", copy: .init()))
        ledger.save(seeded.encoded())
        await house.configure { $0.stored["IMG_1.HEIC"] = PhoneBackupRules.sha256(of: data) }
        _ = await engine(house).run(sources: [src])
        let begins = await house.begins.map(\.path)
        XCTAssertEqual(begins, ["IMG_1.jpg"])
        XCTAssertEqual(converter.count, 1)
    }

    func testConversionsWaitOutAVoiceTurnAndRunOneAtATime() async throws {
        final class Turn: @unchecked Sendable {
            let lock = NSLock()
            var left = 2
            func active() -> Bool { lock.withLock { if left > 0 { left -= 1; return true }; return false } }
        }
        let turn = Turn()
        let house = FakeHouse()
        let src = try FakeSource()
        for i in 0..<6 { try src.add("h\(i)", path: "IMG_\(i).HEIC", bytes: Self.heic("\(i)")) }
        let outcome = await engine(house, voiceTurn: { turn.active() }).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.copies, 6)
        XCTAssertTrue(seen.events.contains(.voicePause))
        XCTAssertTrue(seen.sleeps.contains(500))
        XCTAssertEqual(converter.maxConcurrent, 1)
    }

    // MARK: - edits (160-0025)

    func testAnEditIsSentAsItsOwnJpegAndAFavouriteSendsNothing() async throws {
        let house = FakeHouse()
        let src = try FakeSource()
        try src.add("a", path: "2024/IMG_1.HEIC", bytes: Self.heic("one"))
        let render = Data([0xFF, 0xD8, 0xFF, 0xE0]) + Self.bytes("edit one")
        src.setEdit("a", fingerprint: "recipe-1", bytes: render)
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.edits, 1)
        let stored = await house.stored
        XCTAssertEqual(stored["2024/IMG_1-edited.jpg"], Self.sha(render), "a JPEG edit goes as it is")
        let log = await house.log
        XCTAssertLessThan(try XCTUnwrap(log.firstIndex(of: "finish 2024/IMG_1.jpg")),
                          try XCTUnwrap(log.firstIndex(of: "begin 2024/IMG_1-edited.jpg")), "original, copy, then edit")

        // A favourite: the asset changed, the recipe didn't.
        src.setEdit("a", fingerprint: "recipe-1", bytes: render, changed: true)
        let beginsBefore = await house.begins.count
        _ = await engine(house).run(sources: [src])
        let beginsAfter = await house.begins.count
        XCTAssertEqual(beginsAfter, beginsBefore)
    }

    func testANewEditReplacesTheOldOneAndAHeicEditIsConverted() async throws {
        let house = FakeHouse()
        let src = try FakeSource()
        try src.add("a", path: "IMG_1.JPG", bytes: Self.bytes("jpeg-ish original"))
        let first = Data([0xFF, 0xD8, 0xFF, 0xE0]) + Self.bytes("edit one")
        src.setEdit("a", fingerprint: "r1", bytes: first)
        _ = await engine(house).run(sources: [src])
        let firstSha = Self.sha(first)
        let got2 = await house.stored["IMG_1-edited.jpg"]
        XCTAssertEqual(got2, firstSha)
        let conversions = converter.count

        src.setEdit("a", fingerprint: "r2", bytes: Self.heic("edit two"))
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.edits, 1)
        XCTAssertEqual(converter.count, conversions + 1, "a HEIC edit becomes a JPEG")
        let check = await house.checks.last?.first
        XCTAssertEqual(check?.path, "IMG_1-edited.jpg")
        XCTAssertEqual(check?.replacesSha256, firstSha)
        let begun = await house.begins.last
        XCTAssertEqual(begun?.replacesSha256, firstSha)
        let got3 = await house.stored["IMG_1-edited.jpg"]
        XCTAssertNotEqual(got3, firstSha)
    }

    func testNotReplaceableAtFinishIsSentAgainThePlainWay() async throws {
        let house = FakeHouse()
        let src = try FakeSource()
        try src.add("a", path: "IMG_1.JPG", bytes: Self.bytes("original"))
        src.setEdit("a", fingerprint: "r1", bytes: Data([0xFF, 0xD8, 0xFF]) + Self.bytes("one"))
        _ = await engine(house).run(sources: [src])
        await house.configure {
            $0.refuseFinish["IMG_1-edited.jpg"] = PhoneBackupRefusal(status: 409, code: "not_replaceable", detail: "Changed.")
        }
        src.setEdit("a", fingerprint: "r2", bytes: Data([0xFF, 0xD8, 0xFF]) + Self.bytes("two"))
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.edits, 1)
        let edits = await house.begins.filter { $0.path == "IMG_1-edited.jpg" }
        XCTAssertEqual(edits.count, 3)
        XCTAssertNotNil(edits[1].replacesSha256)
        XCTAssertNil(edits[2].replacesSha256, "re-sent without replaces_sha256")
        XCTAssertEqual(PhoneBackupLedger.decoded(ledger.load()).entry("ios-photos", "a")?.edit?.state, "sent")
    }

    // R8M-PHONES-4: a house that keeps answering not_replaceable does not loop the phone.

    func testAHouseThatAlwaysSaysNotReplaceableAtFinishSkipsTheEditAfterOnePlainTry() async throws {
        let house = FakeHouse()
        let src = try FakeSource()
        try src.add("a", path: "IMG_1.JPG", bytes: Self.bytes("original"))
        src.setEdit("a", fingerprint: "r1", bytes: Data([0xFF, 0xD8, 0xFF]) + Self.bytes("one"))
        _ = await engine(house).run(sources: [src])
        let before = await house.finishes
        await house.configure {
            $0.finishAlwaysSays = PhoneBackupRefusal(status: 409, code: "not_replaceable", detail: "Changed.")
        }
        src.setEdit("a", fingerprint: "r2", bytes: Data([0xFF, 0xD8, 0xFF]) + Self.bytes("two"))
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        let finishes = await house.finishes - before
        XCTAssertLessThanOrEqual(finishes, 2, "one replace try, one plain try, then the file is skipped")
        XCTAssertTrue(s.skipped.contains { $0.code == "not_replaceable" }, "\(s.skipped)")
        XCTAssertEqual(s.edits, 0)
    }

    func testAHouseThatAlwaysSaysNotReplaceableAtBeginSkipsTheFile() async throws {
        let house = FakeHouse()
        await house.configure {
            $0.refuseBegin = { _ in PhoneBackupRefusal(status: 409, code: "not_replaceable", detail: "Changed.") }
        }
        let src = try FakeSource()
        try src.add("a", path: "IMG_1.JPG", bytes: Self.bytes("original"))
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        let begins = await house.begins.count
        XCTAssertLessThanOrEqual(begins, 2, "the plain try is the last")
        XCTAssertEqual(s.skipped.first?.code, "not_replaceable")
    }

    func testNotReplaceableAtCheckIsSentThePlainWay() async throws {
        let house = FakeHouse()
        let src = try FakeSource()
        try src.add("a", path: "IMG_1.JPG", bytes: Self.bytes("original"))
        src.setEdit("a", fingerprint: "r1", bytes: Data([0xFF, 0xD8, 0xFF]) + Self.bytes("one"))
        _ = await engine(house).run(sources: [src])
        // Someone changed the edit in Files on the house.
        await house.configure { $0.stored["IMG_1-edited.jpg"] = String(repeating: "e", count: 64) }
        src.setEdit("a", fingerprint: "r2", bytes: Data([0xFF, 0xD8, 0xFF]) + Self.bytes("two"))
        _ = await engine(house).run(sources: [src])
        let last = await house.begins.last
        XCTAssertEqual(last?.path, "IMG_1-edited.jpg")
        XCTAssertNil(last?.replacesSha256)
    }

    func testARevertRemovesThePhonesOwnEditAndNoFileMeansAlreadyGone() async throws {
        let house = FakeHouse()
        let src = try FakeSource()
        try src.add("a", path: "IMG_1.JPG", bytes: Self.bytes("original"))
        let render = Data([0xFF, 0xD8, 0xFF]) + Self.bytes("one")
        src.setEdit("a", fingerprint: "r1", bytes: render)
        _ = await engine(house).run(sources: [src])
        src.setEdit("a", fingerprint: nil, bytes: nil)
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.editsRemoved, 1)
        let removes = await house.removes
        XCTAssertEqual(removes.first?.path, "IMG_1-edited.jpg")
        XCTAssertEqual(removes.first?.sha, Self.sha(render))
        let got4 = await house.stored["IMG_1-edited.jpg"]
        XCTAssertNil(got4)
        XCTAssertNil(PhoneBackupLedger.decoded(ledger.load()).entry("ios-photos", "a")?.edit)
        let got5 = await house.stored["IMG_1.JPG"]
        XCTAssertNotNil(got5, "never an original")

        // Edit, then the house loses it, then revert: 404 no_file is fine.
        src.setEdit("a", fingerprint: "r3", bytes: render)
        _ = await engine(house).run(sources: [src])
        await house.configure { $0.stored["IMG_1-edited.jpg"] = nil }
        src.setEdit("a", fingerprint: nil, bytes: nil)
        let again = await engine(house).run(sources: [src])
        guard case .finished = again else { return XCTFail("\(again)") }
        XCTAssertNil(PhoneBackupLedger.decoded(ledger.load()).entry("ios-photos", "a")?.edit)
    }

    func testARemoveAnsweredNoFolderForgetsTheEditSilentlyAndAFailureKeepsItForNextTime() async throws {
        let house = FakeHouse()
        let src = try FakeSource()
        try src.add("a", path: "IMG_1.JPG", bytes: Self.bytes("original"))
        src.setEdit("a", fingerprint: "r1", bytes: Data([0xFF, 0xD8, 0xFF]) + Self.bytes("one"))
        _ = await engine(house).run(sources: [src])
        XCTAssertNotNil(PhoneBackupLedger.decoded(ledger.load()).entry("ios-photos", "a")?.edit)

        // A refusal that isn't "nothing of yours is there": kept, tried again.
        await house.configure { $0.refuseRemove = PhoneBackupRefusal(status: 500, code: "internal", detail: "Oops.") }
        src.setEdit("a", fingerprint: nil, bytes: nil)
        let kept = await engine(house).run(sources: [src])
        guard case .finished(let k) = kept else { return XCTFail("\(kept)") }
        XCTAssertEqual(k.editsRemoved, 0)
        XCTAssertNotNil(PhoneBackupLedger.decoded(ledger.load()).entry("ios-photos", "a")?.edit,
                        "a removal that failed for another reason is tried again next run")

        // 404 no_folder: the folder isn't this phone's, so nothing in it is.
        await house.configure {
            $0.refuseRemove = PhoneBackupRefusal(status: 404, code: "no_folder", detail: "That folder isn't this phone's.")
        }
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.editsRemoved, 0)
        XCTAssertTrue(s.skipped.isEmpty, "silently: nothing listed")
        XCTAssertNil(PhoneBackupLedger.decoded(ledger.load()).entry("ios-photos", "a")?.edit)
        let removes = await house.removes
        XCTAssertEqual(removes.count, 2)

        // Nothing left to remove: the next run asks the house nothing.
        _ = await engine(house).run(sources: [src])
        let after = await house.removes
        XCTAssertEqual(after.count, 2)
    }

    func testFoldersHaveNoEditsAndAChangedFileIsReadAgain() async throws {
        let house = FakeHouse()
        let src = try FakeSource(key: "ios-folder:q", photos: false)
        try src.add("doc.txt", path: "doc.txt", bytes: Self.bytes("v1"))
        _ = await engine(house).run(sources: [src])
        try src.add("doc.txt", path: "doc.txt", bytes: Self.bytes("version two"))
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.uploaded, 1)
        let got6 = await house.stored["doc.txt"]
        XCTAssertEqual(got6, Self.sha(Self.bytes("version two")))
    }

    func testAnEditThisPhoneCantConvertGoesAsItIsWithItsOwnExtension() async throws {
        let house = FakeHouse()
        let src = try FakeSource()
        try src.add("a", path: "IMG_1.JPG", bytes: Self.bytes("original"))
        src.setEdit("a", fingerprint: "r1", bytes: Self.heic("edit"))
        converter.fail = true
        let outcome = await engine(house).run(sources: [src])
        guard case .finished(let s) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(s.edits, 1)
        let stored = await house.stored
        XCTAssertEqual(stored["IMG_1-edited.heic"], Self.sha(Self.heic("edit")))
        XCTAssertNil(stored["IMG_1-edited.jpg"])
        // Converted next time: the JPEG takes the plain name and the as-is one goes.
        converter.fail = false
        src.setEdit("a", fingerprint: "r2", bytes: Self.heic("edit two"))
        _ = await engine(house).run(sources: [src])
        let after = await house.stored
        XCTAssertNotNil(after["IMG_1-edited.jpg"])
        XCTAssertNil(after["IMG_1-edited.heic"])
    }

    func testUnfinishedUploadsForGoneOrChangedFilesAreCancelledAtTheStart() async throws {
        let data = Self.bytes("keep")
        var seeded = PhoneBackupLedger()
        seeded.set("k", "a.bin", .init(path: "a.bin", size: Int64(data.count), mtimeMs: 1_700_000_000_000, sha256: Self.sha(data)))
        seeded.opened(.init(uploadID: "gone", folderID: 7, path: "gone.bin", sha256: "00"))
        seeded.opened(.init(uploadID: "changed", folderID: 7, path: "a.bin", sha256: "11"))
        ledger.save(seeded.encoded())
        let house = FakeHouse()
        let src = try FakeSource(key: "k", photos: false)
        try src.add("a.bin", path: "a.bin", bytes: data)
        let outcome = await engine(house).run(sources: [src])
        guard case .finished = outcome else { return XCTFail("\(outcome)") }
        let log = await house.log
        XCTAssertTrue(log.contains("cancel gone"))
        XCTAssertTrue(log.contains("cancel changed"))
        XCTAssertLessThan(try XCTUnwrap(log.firstIndex(of: "cancel gone")), try XCTUnwrap(log.firstIndex(where: { $0.hasPrefix("check") })))
        XCTAssertTrue(PhoneBackupLedger.decoded(ledger.load()).openUploads.isEmpty)
    }

    func testTheHouseIsAskedAtMost20TimesToWait() async throws {
        let house = FakeHouse()
        await house.configure { h in
            h.refuseChecks = Array(repeating: PhoneBackupRefusal(status: 429, code: "slow_down", detail: "Too many.",
                                                                 retryAfterMs: 1_000), count: 30)
        }
        let src = try FakeSource(key: "k", photos: false)
        try src.add("a", path: "a.bin", bytes: Self.bytes("a"))
        let outcome = await engine(house).run(sources: [src])
        guard case .failed(let detail, _) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(detail, "Too many.")
        XCTAssertEqual(seen.sleeps.count, 20)
    }

    // MARK: - settings

    func testChoicesAreKeptPerServer() {
        let box = SavedStateBox()
        var s = PhoneBackupSettings()
        var c = PhoneBackupSettings.Choice()
        c.enabled = true
        c.folders = ["/a"]
        s.set(c, for: "http://192.168.1.20:6369")
        s.write(box)
        let back = PhoneBackupSettings.read(box)
        XCTAssertEqual(back.choice(for: "http://192.168.1.20:6369/").folders, ["/a"])
        XCTAssertFalse(back.choice(for: "http://192.168.1.30:6369").enabled)
    }
}
