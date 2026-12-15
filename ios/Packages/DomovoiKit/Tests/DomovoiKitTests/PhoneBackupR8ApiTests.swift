import Foundation
import XCTest
@testable import DomovoiKit

// Security round 8 on the iPhone: the pieces that are new API (the limit per
// run, the house's confirmations, the album line, the unchecked line, the
// words). See PhoneBackupR8Tests.swift for the behaviour that was there before.

final class PhoneBackupR8ApiTests: XCTestCase {

    var nowMs: Int64 { Int64(Date().timeIntervalSince1970 * 1000) }

    // MARK: - A-1: the per-run limit is a stop

    func testTheFileLimitStopsTheRunWithAPlainLineAndTheNextRunGoesOnPastWhatWasConfirmed() async throws {
        let house = FakeHouse()
        let ledger = PhoneBackupMemoryLedger()
        let src = try FakeSource(key: "ios-folder:x", photos: false)
        for i in 0..<7 { try src.add("f\(i)", path: "f\(i).txt", bytes: Data("file \(i)".utf8)) }
        func engine() -> PhoneBackupEngine {
            PhoneBackupEngine(house: house, ledgerFor: { _ in ledger },
                              hooks: .init(sleep: { _ in }, report: { _ in }, maxFilesChecked: 3))
        }
        let first = await engine().run(sources: [src])
        guard case .stopped(let code, let detail, let s1) = first else { return XCTFail("\(first)") }
        XCTAssertEqual(code, "too_many_files")
        XCTAssertEqual(detail, PhoneBackupStrings.tooManyFiles(3))
        XCTAssertEqual(s1.uploaded, 3)
        let asked1 = await house.checks.flatMap { $0 }.count
        XCTAssertEqual(asked1, 3)

        let second = await engine().run(sources: [src])
        guard case .stopped(_, _, let s2) = second else { return XCTFail("\(second)") }
        XCTAssertEqual(s2.uploaded, 3, "it went on past the three already confirmed")
        let third = await engine().run(sources: [src])
        guard case .finished(let s3) = third else { return XCTFail("\(third)") }
        XCTAssertEqual(s3.uploaded, 1)
        let all = await house.checks.flatMap { $0 }.map(\.path)
        XCTAssertEqual(all.count, 7, "no file was asked about twice: \(all)")
        XCTAssertEqual(PhoneBackupRules.maxFilesPerRun, 200_000)
    }

    func testTheHousesConfirmationIsDroppedWhenItSaysTheFileIsGone() async throws {
        let house = FakeHouse()
        let ledger = PhoneBackupMemoryLedger()
        let src = try FakeSource()
        try src.add("a", path: "IMG_1.JPG", bytes: Data("original".utf8))
        let render = Data([0xFF, 0xD8, 0xFF]) + Data("one".utf8)
        src.setEdit("a", fingerprint: "r1", bytes: render)
        func engine() -> PhoneBackupEngine {
            PhoneBackupEngine(house: house, ledgerFor: { _ in ledger }, hooks: .init(sleep: { _ in }, report: { _ in }))
        }
        _ = await engine().run(sources: [src])
        let sha = PhoneBackupRules.sha256(of: render)
        XCTAssertTrue(PhoneBackupLedger.decoded(ledger.load()).isConfirmed("ios-photos", path: "IMG_1-edited.jpg", sha256: sha, nowMs: nowMs))
        // The house loses the edit; the person reverts it: `no_file`.
        await house.configure { $0.stored["IMG_1-edited.jpg"] = nil }
        src.setEdit("a", fingerprint: nil, bytes: nil)
        _ = await engine().run(sources: [src])
        let after = PhoneBackupLedger.decoded(ledger.load())
        XCTAssertFalse(after.isConfirmed("ios-photos", path: "IMG_1-edited.jpg", sha256: sha, nowMs: nowMs))
        XCTAssertTrue(after.isConfirmed("ios-photos", path: "IMG_1.JPG", sha256: PhoneBackupRules.sha256(of: Data("original".utf8)), nowMs: nowMs))
    }

    func testALedgerSavedBeforeConfirmationsExistStillReads() {
        let old = #"{"version":1,"folders":{},"openUploads":[]}"#
        let ledger = PhoneBackupLedger.decoded(Data(old.utf8))
        XCTAssertTrue(ledger.confirmed.isEmpty)
        XCTAssertEqual(ledger.version, 1)
    }

    // MARK: - B-2, 6, 7: the photos words

    func testAddToAlbumNamesTheFriendHousesAnAlbumIsSharedWith() {
        let shared = PhotoAlbum(id: 1, name: "Trip", canChangeItems: true, sharedWith: ["The Smiths", "Ana"])
        XCTAssertEqual(PhotosOrganizeRules.addToAlbumNote(shared), PhotosOrganizeRules.sharedWithLine(["The Smiths", "Ana"]))
        XCTAssertTrue(PhotosOrganizeRules.addToAlbumNote(shared)?.contains("The Smiths, Ana") == true)
        XCTAssertNil(PhotosOrganizeRules.addToAlbumNote(PhotoAlbum(id: 2, name: "Mine", canChangeItems: true)))
    }

    func testTheSendPreviewCarriesTheHousesUncheckedLine() throws {
        let json = #"{"count":2,"left_out":[],"unchecked":1,"unchecked_line":"1 photo hasn't been checked for faces."}"#
        let p = try JSONDecoder().decode(FhPhotoPreview.self, from: Data(json.utf8))
        XCTAssertEqual(p.uncheckedLine, "1 photo hasn't been checked for faces.")
        let none = try JSONDecoder().decode(FhPhotoPreview.self, from: Data(#"{"count":1,"unchecked_line":null}"#.utf8))
        XCTAssertNil(none.uncheckedLine)
    }

    func testNothingTheAppSaysHasAnAdultCheckingAnyMore() {
        let said = PhotosOrganizeRules.sentLine(FhPhotoSent(count: 3, checking: 2))
        XCTAssertTrue(said.contains("2 wait for an admin to approve them"), said)
        XCTAssertFalse(said.localizedCaseInsensitiveContains("adult"))
        XCTAssertTrue(PhotosOrganizeRules.sentLine(FhPhotoSent(count: 1, checking: 1)).contains("waits for an admin to approve it"))
    }

    // MARK: - B-4: the limit

    func testFullSizeIsInMemoryOnlyUpToFiftyMegabytesAndOfAKnownSize() {
        XCTAssertEqual(PhotosRules.maxFullSizeBytes, 50 * 1024 * 1024)
        XCTAssertFalse(PhotosRules.fullSizeTooBig(50 * 1024 * 1024))
        XCTAssertTrue(PhotosRules.fullSizeTooBig(50 * 1024 * 1024 + 1))
        XCTAssertTrue(PhotosRules.fullSizeTooBig(nil))
        XCTAssertTrue(PhotosRules.fullSizeTooBig(-1))
    }
}
