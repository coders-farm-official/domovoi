import Foundation
import XCTest
@testable import DomovoiKit

// ---------------------------------------------------------------------------
// Files' upload into Pictures (HEIC-ON-PHONE §2, "Files upload"; owner Q1):
// the JPEG copy of a HEIC, HEIF or ProRAW and the photo's edit go beside it,
// named as phone backup names them, after the name the photo got.
// ---------------------------------------------------------------------------

/// The folder on the house: which names are there, and what was sent.
private final class Folder: @unchecked Sendable {
    private let lock = NSLock()
    private var _there: Set<String>
    private var _asked: [[String]] = []
    private var _sent: [(name: String, bytes: Data, type: String)] = []
    var failAsk = false
    var refuseSend: Set<String> = []

    init(_ there: Set<String> = []) { _there = there }

    var asked: [[String]] { lock.withLock { _asked } }
    var sent: [(name: String, bytes: Data, type: String)] { lock.withLock { _sent } }
    var names: [String] { sent.map(\.name) }

    func seams(_ converter: any PhoneBackupConverting, dir: URL) -> PhoneUploadCompanions.Seams {
        PhoneUploadCompanions.Seams(
            existing: { names in
                try self.lock.withLock {
                    self._asked.append(names)
                    if self.failAsk { throw DomovoiError.unreachable("old house") }
                    return names.filter { self._there.contains($0) }
                }
            },
            send: { name, file, type in
                let bytes = try Data(contentsOf: file)
                return try self.lock.withLock {
                    if self.refuseSend.contains(name) { throw DomovoiError.unreachable("gone") }
                    self._sent.append((name, bytes, type))
                    self._there.insert(name)
                    return Data(#"{"saved": "Phone/\#(name)", "skipped": null}"#.utf8)
                }
            },
            converter: converter,
            tempFile: { dir.appendingPathComponent(UUID().uuidString + ".jpg") }
        )
    }
}

final class PhoneUploadCompanionsTests: XCTestCase {

    let converter = CountingConverter()
    var dir: URL!

    override func setUpWithError() throws {
        dir = FileManager.default.temporaryDirectory.appendingPathComponent("puc-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    }

    override func tearDown() {
        try? FileManager.default.removeItem(at: dir)
    }

    private func file(_ bytes: Data, _ name: String = UUID().uuidString) throws -> URL {
        let url = dir.appendingPathComponent(name)
        try bytes.write(to: url)
        return url
    }

    private static let jpeg = Data([0xFF, 0xD8, 0xFF, 0xE0]) + Data(repeating: 7, count: 60)

    private func send(
        _ original: Data, stored: String, folder: Folder, uti: String? = nil, library: Bool = true,
        edit: Data? = nil
    ) async throws -> PhoneUploadCompanions.Result {
        let editFile = try edit.map { data -> PhoneUploadFile in
            let url = try file(data, "edit-\(UUID().uuidString)")
            return .spooled(url)
        }
        return try await PhoneUploadCompanions.send(
            original: try file(original), uti: uti, fromPhotoLibrary: library, stored: stored,
            edit: editFile, seams: folder.seams(converter, dir: dir)
        )
    }

    // MARK: - where

    func testOnlyPicturesGetsThemAtItsRootOrInAnyFolder() {
        let pictures = PhoneUploadCompanions.applies(to: .library(id: "core:pictures", label: "Pictures", path: "Trips/2024"))
        XCTAssertEqual(pictures?.libraryID, "core:pictures")
        XCTAssertEqual(pictures?.folder, "Trips/2024")
        XCTAssertNotNil(PhoneUploadCompanions.applies(to: .library(id: "core:pictures", label: "Pictures", path: "")))
        XCTAssertNil(PhoneUploadCompanions.applies(to: .library(id: "core:documents", label: "Documents", path: "")))
        XCTAssertNil(PhoneUploadCompanions.applies(to: .library(id: "core:videos", label: "Videos", path: "")))
        XCTAssertNil(PhoneUploadCompanions.applies(to: .musicLibrary))
    }

    func testTheNamesAskedAboutCoverEveryCaseOfTheCopysAndTheEditsPlainNames() {
        let copyOnly = PhoneUploadCompanions.namesToAsk(stored: "IMG_1.HEIC", edit: false)
        XCTAssertTrue(copyOnly.contains("IMG_1.jpg"))
        XCTAssertTrue(copyOnly.contains("IMG_1.JPG"))
        XCTAssertTrue(copyOnly.contains("img_1.jpg"))
        XCTAssertFalse(copyOnly.contains { $0.contains("edited") })
        XCTAssertEqual(Set(copyOnly).count, copyOnly.count, "each once")
        let both = PhoneUploadCompanions.namesToAsk(stored: "IMG_1.HEIC", edit: true)
        XCTAssertTrue(both.contains("IMG_1-edited.jpg"))
        XCTAssertTrue(both.contains("IMG_1-EDITED.JPG"))
        XCTAssertLessThan(both.count, 5000, "inside upload-check's limit")
        XCTAssertEqual(PhoneUploadCompanions.casings("jpg").count, 8)
    }

    // MARK: - the copy

    func testAHeicGetsItsJpegCopyUnderThePlainName() async throws {
        let folder = Folder()
        let result = try await send(PhoneBackupRulesTests.heicHead(), stored: "IMG_1.HEIC", folder: folder)
        XCTAssertEqual(result, .init(copy: .sent("IMG_1.jpg"), edit: .none))
        XCTAssertEqual(folder.names, ["IMG_1.jpg"])
        XCTAssertEqual(folder.sent.first?.type, "image/jpeg")
        XCTAssertEqual(folder.sent.first?.bytes.prefix(2), Data([0xFF, 0xD8]))
        XCTAssertEqual(converter.count, 1)
        let left = try FileManager.default.contentsOfDirectory(atPath: dir.path).filter { $0.hasSuffix(".jpg") }
        XCTAssertTrue(left.isEmpty, "the copy's temporary file is deleted once sent")
    }

    func testARealJpgBesideItInAnyCaseMakesTheCopyTakeTheWholeNameAndTheEditFollows() async throws {
        let folder = Folder(["IMG_1.JPG"])
        let result = try await send(PhoneBackupRulesTests.heicHead(), stored: "IMG_1.HEIC", folder: folder,
                                    edit: PhoneBackupRulesTests.heicHead() + Data("edit".utf8))
        XCTAssertEqual(result, .init(copy: .sent("IMG_1.HEIC.jpg"), edit: .sent("IMG_1.HEIC-edited.jpg")))
        XCTAssertEqual(folder.names, ["IMG_1.HEIC.jpg", "IMG_1.HEIC-edited.jpg"], "the copy first, then the edit")
        XCTAssertEqual(folder.asked.count, 1, "one upload-check for both")
    }

    func testTheNamesFollowTheNameThePhotoGotOnTheHouse() async throws {
        let folder = Folder()
        let result = try await send(PhoneBackupRulesTests.heicHead(), stored: "IMG_1 (1).HEIC", folder: folder)
        XCTAssertEqual(result.copy, .sent("IMG_1 (1).jpg"))
    }

    func testAProRawFromTheLibraryGetsACopyAndThePlainTiffOrAFoldersDngDoesNot() async throws {
        let folder = Folder()
        let raw = try await send(PhoneBackupRulesTests.dngHead(), stored: "IMG_2.DNG", folder: folder,
                                 uti: PhoneBackupRules.rawImageUTI)
        XCTAssertEqual(raw.copy, .sent("IMG_2.jpg"))
        let fromFolder = try await send(PhoneBackupRulesTests.dngHead(), stored: "IMG_3.DNG", folder: folder,
                                        uti: PhoneBackupRules.rawImageUTI, library: false)
        XCTAssertEqual(fromFolder, .init())
        XCTAssertEqual(folder.names, ["IMG_2.jpg"])
    }

    func testAPlainJpegWithNoEditSendsNothingAndAsksNothing() async throws {
        let folder = Folder()
        let result = try await send(Self.jpeg, stored: "IMG_1.JPG", folder: folder)
        XCTAssertEqual(result, .init())
        XCTAssertTrue(folder.asked.isEmpty)
        XCTAssertTrue(folder.sent.isEmpty)
        XCTAssertEqual(converter.count, 0)
    }

    func testACopyThisPhoneCantMakeIsSaidAndNothingIsSent() async throws {
        converter.fail = true
        let folder = Folder()
        let result = try await send(PhoneBackupRulesTests.heicHead(), stored: "IMG_1.HEIC", folder: folder)
        XCTAssertEqual(result.copy, .notMade)
        XCTAssertTrue(folder.sent.isEmpty)
    }

    func testAHouseThatCantSayWhatIsThereGetsThePlainNames() async throws {
        let folder = Folder()
        folder.failAsk = true
        let result = try await send(PhoneBackupRulesTests.heicHead(), stored: "IMG_1.HEIC", folder: folder)
        XCTAssertEqual(result.copy, .sent("IMG_1.jpg"))
    }

    func testACopyTheHouseDidntTakeIsFailedNotThrown() async throws {
        let folder = Folder()
        folder.refuseSend = ["IMG_1.jpg"]
        let result = try await send(PhoneBackupRulesTests.heicHead(), stored: "IMG_1.HEIC", folder: folder)
        XCTAssertEqual(result.copy, .failed)
    }

    // MARK: - the edit

    func testAJpegEditOfAJpegGoesAsItIsUnderTheEditName() async throws {
        let folder = Folder()
        let render = Self.jpeg + Data("edited".utf8)
        let result = try await send(Self.jpeg, stored: "IMG_1.JPG", folder: folder, edit: render)
        XCTAssertEqual(result, .init(copy: .none, edit: .sent("IMG_1-edited.jpg")))
        XCTAssertEqual(folder.sent.first?.bytes, render, "a JPEG render goes as it is")
        XCTAssertEqual(converter.count, 0)
    }

    func testAHeicEditIsConvertedAndOneThisPhoneCantConvertGoesWithItsOwnExtension() async throws {
        let folder = Folder()
        let result = try await send(Self.jpeg, stored: "IMG_1.JPG", folder: folder,
                                    edit: PhoneBackupRulesTests.heicHead() + Data("e".utf8))
        XCTAssertEqual(result.edit, .sent("IMG_1-edited.jpg"))
        XCTAssertEqual(converter.count, 1)

        converter.fail = true
        let other = Folder()
        let asIs = try await send(Self.jpeg, stored: "IMG_2.JPG", folder: other,
                                  edit: PhoneBackupRulesTests.heicHead() + Data("e".utf8))
        XCTAssertEqual(asIs.edit, .sent("IMG_2-edited.heic"))
        XCTAssertEqual(other.sent.first?.type, "application/octet-stream")
    }

    func testTheEditFileIsLetGoOf() async throws {
        let url = try file(Self.jpeg, "render.jpg")
        let released = Shared(false)
        let edit = PhoneUploadFile(url: url) { released.set(true) }
        _ = try await PhoneUploadCompanions.send(
            original: try file(Self.jpeg), uti: nil, fromPhotoLibrary: true, stored: "IMG_1.JPG",
            edit: edit, seams: Folder().seams(converter, dir: dir)
        )
        XCTAssertTrue(released.current)
    }

    // MARK: - the words

    func testTheToastSaysWhatWentBesideThePhotoAndWhatDidnt() {
        typealias R = PhoneUploadCompanions.Result
        XCTAssertEqual(PhoneMediaStrings.besideTail(R()), "")
        XCTAssertEqual(PhoneMediaStrings.besideTail(R(copy: .sent("a.jpg"))), " · with a JPEG copy")
        XCTAssertEqual(PhoneMediaStrings.besideTail(R(edit: .sent("a-edited.jpg"))), " · with your edit")
        XCTAssertEqual(PhoneMediaStrings.besideTail(R(copy: .sent("a.jpg"), edit: .sent("a-edited.jpg"))),
                       " · with a JPEG copy and your edit")
        XCTAssertEqual(PhoneMediaStrings.besideTail(R(copy: .notMade)), " · this phone couldn't make a JPEG copy")
        XCTAssertEqual(PhoneMediaStrings.besideTail(R(copy: .failed, edit: .failed)),
                       " · the JPEG copy wasn't sent · your edit wasn't sent")
    }
}
