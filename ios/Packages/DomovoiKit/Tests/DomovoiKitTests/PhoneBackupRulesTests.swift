import Foundation
import ImageIO
import XCTest
@testable import DomovoiKit

/// Phone backup's pure rules: names (HEIC-ON-PHONE T1), what gets a copy
/// (T2), the copy's metadata (T3), the size cap (T5), the resource pick
/// (I.7), the refusals (§3.13b) and the ledger (T4).
final class PhoneBackupRulesTests: XCTestCase {

    // MARK: - names (T1)

    func testTheCopyReplacesTheLastExtensionWithLowerCaseJpg() {
        XCTAssertEqual(PhoneBackupRules.copyPath(for: "IMG_1.HEIC", taken: []), "IMG_1.jpg")
        XCTAssertEqual(PhoneBackupRules.copyPath(for: "a/b.heif", taken: []), "a/b.jpg")
        XCTAssertEqual(PhoneBackupRules.copyPath(for: "2024/x.y.HEIC", taken: []), "2024/x.y.jpg")
        XCTAssertEqual(PhoneBackupRules.copyPath(for: "noext", taken: []), "noext.jpg")
        XCTAssertEqual(PhoneBackupRules.copyPath(for: "2024/IMG_2.DNG", taken: []), "2024/IMG_2.jpg")
    }

    func testATakenCopyNameFallsBackToTheWholeNameCaseInsensitively() {
        XCTAssertEqual(PhoneBackupRules.copyPath(for: "2024/IMG_1.HEIC", taken: ["2024/img_1.jpg"]), "2024/IMG_1.HEIC.jpg")
        // IMG_1.HEIC and IMG_1.HEIF together: the second gets the fallback.
        let first = PhoneBackupRules.copyPath(for: "IMG_1.HEIC", taken: ["img_1.heic", "img_1.heif"])
        XCTAssertEqual(first, "IMG_1.jpg")
        let second = PhoneBackupRules.copyPath(for: "IMG_1.HEIF", taken: ["img_1.heic", "img_1.heif", first.lowercased()])
        XCTAssertEqual(second, "IMG_1.HEIF.jpg")
    }

    func testTheEditNameFollowsTheCopysRule() {
        XCTAssertEqual(PhoneBackupRules.editPath(for: "2024/IMG_1.HEIC", copy: "2024/IMG_1.jpg", taken: []), "2024/IMG_1-edited.jpg")
        XCTAssertEqual(PhoneBackupRules.editPath(for: "2024/IMG_1.HEIC", copy: "2024/IMG_1.HEIC.jpg", taken: []),
                       "2024/IMG_1.HEIC-edited.jpg")
        // A JPEG original (no copy) still gets the plain edit name.
        XCTAssertEqual(PhoneBackupRules.editPath(for: "IMG_3.JPG", copy: nil, taken: []), "IMG_3-edited.jpg")
        XCTAssertEqual(PhoneBackupRules.editPath(for: "IMG_2.DNG", copy: "IMG_2.jpg", taken: []), "IMG_2-edited.jpg")
        // Taken: the fallback, never a cut name.
        XCTAssertEqual(PhoneBackupRules.editPath(for: "IMG_3.JPG", copy: nil, taken: ["img_3-edited.jpg"]), "IMG_3.JPG-edited.jpg")
    }

    func testANameTooLongForTheSuffixTakesTheFallbackAndEverySegmentPassesTheRules() {
        let stem = String(repeating: "a", count: 250)
        let copy = PhoneBackupRules.copyPath(for: "\(stem).HEIC", taken: [])
        XCTAssertNil(PhoneBackupRules.segmentProblem(PhoneBackupRules.lastSegment(copy)))
        let edit = PhoneBackupRules.editPath(for: "\(stem).HEIC", copy: copy, taken: [])
        XCTAssertTrue(edit.hasSuffix("-edited.jpg"))
        XCTAssertTrue(edit.hasPrefix(stem))
    }

    func testEditNamesAreRecognisedCaseInsensitivelyOnTheStem() {
        XCTAssertTrue(PhoneBackupRules.isEditPath("2024/IMG_1-edited.jpg"))
        XCTAssertTrue(PhoneBackupRules.isEditPath("IMG_1-EDITED.JPG"))
        XCTAssertTrue(PhoneBackupRules.isEditPath("IMG_1.HEIC-edited.jpg"))
        XCTAssertFalse(PhoneBackupRules.isEditPath("IMG_1.jpg"))
        XCTAssertFalse(PhoneBackupRules.isEditPath("edited/IMG_1.jpg"))
    }

    func testPhotoPathsAreByYearAndASecondSameNameGetsTheAssetsTag() {
        let first = PhoneBackupRules.photoPath(filename: "IMG_0001.HEIC", year: 2024, assetID: "A/L0/001", taken: [])
        XCTAssertEqual(first, "2024/IMG_0001.HEIC")
        let second = PhoneBackupRules.photoPath(filename: "IMG_0001.HEIC", year: 2024, assetID: "B/L0/001",
                                                taken: [first.lowercased()])
        XCTAssertNotEqual(second.lowercased(), first.lowercased())
        XCTAssertTrue(second.hasPrefix("2024/IMG_0001_"))
        XCTAssertTrue(second.hasSuffix(".HEIC"))
        // The same asset always gets the same tag.
        XCTAssertEqual(second, PhoneBackupRules.photoPath(filename: "IMG_0001.HEIC", year: 2024, assetID: "B/L0/001",
                                                          taken: [first.lowercased()]))
        XCTAssertEqual(PhoneBackupRules.photoPath(filename: "a/b.jpg", year: 2023, assetID: "x", taken: []), "2023/a b.jpg")
    }

    func testFolderKeysAreStableAndSayNothingOfThePath() {
        let a = PhoneBackupRules.folderKey(forPath: "/private/var/mobile/Docs/Scans")
        XCTAssertEqual(a, PhoneBackupRules.folderKey(forPath: "/private/var/mobile/Docs/Scans"))
        XCTAssertNotEqual(a, PhoneBackupRules.folderKey(forPath: "/private/var/mobile/Docs/Other"))
        XCTAssertTrue(a.hasPrefix("ios-folder:"))
        XCTAssertFalse(a.contains("Scans"))
        XCTAssertLessThanOrEqual(a.count, 200)
    }

    func testVideosAreDecidedAsTheHouseDecidesThem() {
        XCTAssertTrue(PhoneBackupRules.isVideo(path: "2024/IMG_1.MOV"))
        XCTAssertTrue(PhoneBackupRules.isVideo(path: "clip.m2ts"))
        XCTAssertFalse(PhoneBackupRules.isVideo(path: "2024/IMG_1.HEIC"))
        XCTAssertFalse(PhoneBackupRules.isVideo(path: "mov"))
    }

    // MARK: - batches and limits

    func testCheckBatchesAreAtMost500OrTheHousesNumber() {
        let items = Array(0..<1201)
        XCTAssertEqual(PhoneBackupRules.batches(items, houseMax: nil).map(\.count), [500, 500, 201])
        XCTAssertEqual(PhoneBackupRules.batches(items, houseMax: 1000).map(\.count), [500, 500, 201])
        XCTAssertEqual(PhoneBackupRules.batches(Array(0..<5), houseMax: 2).map(\.count), [2, 2, 1])
        XCTAssertEqual(PhoneBackupRules.openUploads(houseMax: nil), 4)
        XCTAssertEqual(PhoneBackupRules.openUploads(houseMax: 10), 4)
        XCTAssertEqual(PhoneBackupRules.openUploads(houseMax: 2), 2)
        XCTAssertEqual(PhoneBackupRules.chunkBytes(houseMax: 1024), 1024)
        XCTAssertEqual(PhoneBackupRules.chunkBytes(houseMax: nil), PhoneBackupRules.phoneChunkBytes)
    }

    // MARK: - refusals

    func testEachRefusalIsHandledAsTheContractSays() {
        func act(_ code: String, _ detail: String? = "As written.", wait: Int64? = nil, received: Int64? = nil)
            -> PhoneBackupRules.RefusalAction {
            PhoneBackupRules.action(for: PhoneBackupRefusal(status: 400, code: code, detail: detail,
                                                            retryAfterMs: wait, received: received))
        }
        XCTAssertEqual(act("limit_reached"), .stop(code: "limit_reached", detail: "As written."))
        XCTAssertEqual(act("house_full"), .stop(code: "house_full", detail: "As written."))
        XCTAssertEqual(act("slow_down", wait: 30_000), .wait(ms: 30_000))
        XCTAssertEqual(act("too_many_uploads", wait: nil), .wait(ms: PhoneBackupRules.defaultWaitMs))
        XCTAssertEqual(act("bad_name"), .skip(code: "bad_name", detail: "As written."))
        XCTAssertEqual(act("too_big"), .skip(code: "too_big", detail: "As written."))
        XCTAssertEqual(act("no_videos_folder"), .skip(code: "no_videos_folder", detail: "As written."))
        XCTAssertEqual(act("no_owner"), .notAllowed(code: "no_owner", detail: "As written."))
        XCTAssertEqual(act("shared_screen", nil), .notAllowed(code: "shared_screen", detail: PhoneBackupStrings.gate("shared_screen")))
        XCTAssertEqual(act("away"), .pausedUntilHome(detail: "As written."))
        XCTAssertEqual(act(PhoneBackupRefusal.unreachable, nil), .pausedUntilHome(detail: nil))
        XCTAssertEqual(act("wrong_offset", received: 42), .resume(from: 42))
        XCTAssertEqual(act("not_complete", received: 7), .resume(from: 7))
        XCTAssertEqual(act("no_upload"), .restartFile)
        XCTAssertEqual(act("not_replaceable"), .sendPlain)
    }

    func testARefusalBodyIsReadForItsCodeDetailWaitAndReceived() {
        let body = #"{"detail":"This phone already has 4 files on their way. Finish or cancel one first.","code":"too_many_uploads","retry_after":5}"#
        // The Retry-After header first, else the body's retry_after.
        let r = PhoneBackupRefusal.from(.rateLimited(ApiFailure(status: 429, message: "", body: body), waitMs: 60_000))
        XCTAssertEqual(r.code, "too_many_uploads")
        XCTAssertEqual(r.retryAfterMs, 60_000)
        XCTAssertEqual(PhoneBackupRefusal.parse(status: 429, body: body, headerWaitMs: nil).retryAfterMs, 5_000)
        XCTAssertEqual(PhoneBackupClientHouse.retryAfterMs("30"), 30_000)
        XCTAssertNil(PhoneBackupClientHouse.retryAfterMs(nil))
        XCTAssertNil(PhoneBackupClientHouse.retryAfterMs("soon"))
        XCTAssertEqual(r.detail, "This phone already has 4 files on their way. Finish or cancel one first.")
        // slow_down: the header's wait when the body names none.
        let slow = PhoneBackupRefusal.from(.rateLimited(ApiFailure(status: 429, message: "", body: #"{"detail":"x","code":"slow_down"}"#), waitMs: 12_000))
        XCTAssertEqual(slow.retryAfterMs, 12_000)
        let offset = PhoneBackupRefusal.from(.httpError(ApiFailure(status: 409, message: "", body: #"{"detail":"d","code":"wrong_offset","received":99}"#)))
        XCTAssertEqual(offset.received, 99)
        XCTAssertEqual(PhoneBackupRefusal.from(.unreachable("no route")).code, PhoneBackupRefusal.unreachable)
        XCTAssertEqual(PhoneBackupRefusal.from(.refused(ApiFailure(status: 401, message: "", body: "{}"))).code, "not_paired")
    }

    // MARK: - the resource pick (I.7)

    func testTheOriginalIsPickedByTypeWhateverTheOrder() {
        typealias K = PhoneBackupRules.ResourceKind
        let live: [K] = [.pairedVideo, .adjustmentData, .fullSizePhoto, .photo, .adjustmentBasePhoto]
        XCTAssertEqual(PhoneBackupRules.pickResource(live, isVideo: false, version: .original), 3)
        XCTAssertEqual(PhoneBackupRules.pickResource(live, isVideo: false, version: .current), 2)
        let unedited: [K] = [.pairedVideo, .photo]
        XCTAssertEqual(PhoneBackupRules.pickResource(unedited, isVideo: false, version: .current), 1)
        let video: [K] = [.fullSizeVideo, .adjustmentData, .video]
        XCTAssertEqual(PhoneBackupRules.pickResource(video, isVideo: true, version: .original), 2)
        XCTAssertEqual(PhoneBackupRules.pickResource(video, isVideo: true, version: .current), 0)
        // A RAW+JPEG pair: the JPEG (.photo), never the RAW (.alternatePhoto).
        XCTAssertEqual(PhoneBackupRules.pickResource([.alternatePhoto, .photo], isVideo: false, version: .original), 1)
        // Nothing sendable: nil, never the recipe or the movie.
        XCTAssertNil(PhoneBackupRules.pickResource([.adjustmentData, .pairedVideo], isVideo: false, version: .original))
    }

    // MARK: - what gets a copy (T2)

    static func heicHead(_ brand: String = "heic") -> Data {
        // Appended piece by piece: one long `+` chain of arrays timed out the
        // type checker on CI's runner.
        var d = Data([0, 0, 0, 0x18])
        d.append(contentsOf: Array("ftyp".utf8))
        d.append(contentsOf: Array(brand.utf8))
        d.append(contentsOf: [UInt8](repeating: 0, count: 4))
        d.append(contentsOf: Array("mif1".utf8))
        d.append(contentsOf: Array(brand.utf8))
        d.append(Data(repeating: 0, count: 40))
        return d
    }

    static func dngHead(little: Bool = true) -> Data {
        // A TIFF header, IFD0 at 8 with two entries: ImageWidth and DNGVersion.
        func u16(_ v: Int) -> [UInt8] { little ? [UInt8(v & 0xFF), UInt8(v >> 8)] : [UInt8(v >> 8), UInt8(v & 0xFF)] }
        func u32(_ v: Int) -> [UInt8] {
            little ? [UInt8(v & 0xFF), UInt8((v >> 8) & 0xFF), UInt8((v >> 16) & 0xFF), UInt8(v >> 24)]
                : [UInt8(v >> 24), UInt8((v >> 16) & 0xFF), UInt8((v >> 8) & 0xFF), UInt8(v & 0xFF)]
        }
        var b: [UInt8] = little ? [0x49, 0x49, 0x2A, 0] : [0x4D, 0x4D, 0, 0x2A]
        b += u32(8)
        b += u16(2)
        b += u16(256)
        b += u16(4)
        b += u32(1)
        b += u32(4000)
        b += u16(50706)
        b += u16(1)
        b += u32(4)
        b += [UInt8]([1, 6, 0, 0])
        b += u32(0)
        return Data(b)
    }

    func testCopiesAreForHeicHeifAndProRawByTheirBytes() {
        typealias R = PhoneBackupRules
        XCTAssertEqual(R.copyPlan(head: Self.heicHead(), uti: "public.jpeg", fromPhotoLibrary: true), .heic)
        XCTAssertEqual(R.copyPlan(head: Self.heicHead("mif1"), uti: nil, fromPhotoLibrary: false), .heif)
        // A JPEG named .HEIC gets none; AVIF gets none (the house reads it).
        XCTAssertEqual(R.copyPlan(head: Data([0xFF, 0xD8, 0xFF, 0xE0] + [UInt8](repeating: 0, count: 60)), uti: "public.heic",
                                  fromPhotoLibrary: true), .none)
        XCTAssertEqual(R.copyPlan(head: Self.heicHead("avif"), uti: nil, fromPhotoLibrary: true), .none)
        // ProRAW: PhotoKit's raw type AND a DNG version tag, from Photos only.
        XCTAssertEqual(R.copyPlan(head: Self.dngHead(), uti: R.rawImageUTI, fromPhotoLibrary: true), .proRaw)
        XCTAssertEqual(R.copyPlan(head: Self.dngHead(little: false), uti: R.rawImageUTI, fromPhotoLibrary: true), .proRaw)
        XCTAssertEqual(R.copyPlan(head: Self.dngHead(), uti: R.rawImageUTI, fromPhotoLibrary: false), .none)
        XCTAssertEqual(R.copyPlan(head: Self.dngHead(), uti: "public.tiff", fromPhotoLibrary: true), .none)
        // A plain TIFF (no DNG tag) is not a DNG.
        var tiff = Self.dngHead()
        tiff[8 + 2 + 12] = 0x01  // change the tag number
        XCTAssertFalse(R.isDNG(tiff))
        XCTAssertTrue(R.isDNG(Self.dngHead()))
    }

    // MARK: - the copy's size and metadata (T5, T3)

    func testTheLongEdgeIsCappedAt4096AndNeverEnlarged() {
        XCTAssertEqual(PhoneBackupRules.copyEdge(width: 4032, height: 3024), 4032)
        XCTAssertEqual(PhoneBackupRules.copyEdge(width: 5712, height: 4284), 4096)
        XCTAssertEqual(PhoneBackupRules.copyEdge(width: 6000, height: 8000), 4096)
        XCTAssertEqual(PhoneBackupRules.copyEdge(width: 8160, height: 6120), 4096)
        XCTAssertEqual(PhoneBackupRules.copyEdge(width: 640, height: 480), 640)
        XCTAssertEqual(PhoneBackupRules.copyEdge(width: 0, height: 0), 4096)
    }

    func testTheCopysMetadataIsAnAllowlistWithOrientationOne() {
        let original: [String: Any] = [
            kCGImagePropertyOrientation as String: 6,
            kCGImagePropertyPixelWidth as String: 4032,
            kCGImagePropertyExifDictionary as String: [
                kCGImagePropertyExifDateTimeOriginal as String: "2024:05:01 10:00:00",
                kCGImagePropertyExifOffsetTimeOriginal as String: "+02:00",
                kCGImagePropertyExifSubsecTimeOriginal as String: "123",
                kCGImagePropertyExifFNumber as String: 1.8,
                kCGImagePropertyExifMakerNote as String: "secret",
                kCGImagePropertyExifPixelXDimension as String: 4032,
            ],
            kCGImagePropertyTIFFDictionary as String: [
                kCGImagePropertyTIFFMake as String: "Apple",
                kCGImagePropertyTIFFOrientation as String: 6,
                kCGImagePropertyTIFFSoftware as String: "18.1",
            ],
            kCGImagePropertyGPSDictionary as String: [kCGImagePropertyGPSLatitude as String: 51.5],
            kCGImagePropertyMakerAppleDictionary as String: ["1": 2],
            "{XMP}": "x",
        ]
        let out = PhoneBackupRules.copyProperties(from: original)
        XCTAssertEqual(out[kCGImagePropertyOrientation as String] as? Int, 1)
        XCTAssertEqual(out[kCGImageDestinationLossyCompressionQuality as String] as? Double, 0.85)
        let exif = out[kCGImagePropertyExifDictionary as String] as? [String: Any]
        XCTAssertEqual(exif?[kCGImagePropertyExifDateTimeOriginal as String] as? String, "2024:05:01 10:00:00")
        XCTAssertEqual(exif?[kCGImagePropertyExifOffsetTimeOriginal as String] as? String, "+02:00")
        XCTAssertEqual(exif?[kCGImagePropertyExifSubsecTimeOriginal as String] as? String, "123")
        XCTAssertNil(exif?[kCGImagePropertyExifMakerNote as String])
        XCTAssertNil(exif?[kCGImagePropertyExifPixelXDimension as String])
        let tiff = out[kCGImagePropertyTIFFDictionary as String] as? [String: Any]
        XCTAssertEqual(tiff?[kCGImagePropertyTIFFOrientation as String] as? Int, 1)
        XCTAssertEqual(tiff?[kCGImagePropertyTIFFMake as String] as? String, "Apple")
        XCTAssertNil(tiff?[kCGImagePropertyTIFFSoftware as String])
        XCTAssertNotNil(out[kCGImagePropertyGPSDictionary as String])
        XCTAssertNil(out[kCGImagePropertyMakerAppleDictionary as String])
        XCTAssertNil(out["{XMP}"])
        XCTAssertNil(out[kCGImagePropertyPixelWidth as String])
    }

    // MARK: - the ledger (T4)

    func testTheLedgerKnowsWhatIsTakenAndWhatStillNeedsWork() {
        var ledger = PhoneBackupLedger()
        ledger.set("ios-photos", "A", .init(path: "2024/IMG_1.HEIC", size: 10, mtimeMs: 1, sha256: "aa", state: "sent",
                                            copy: .init(path: "2024/IMG_1.jpg", state: "sent"),
                                            edit: .init(path: "2024/IMG_1-edited.jpg", state: "sent")))
        XCTAssertEqual(ledger.taken("ios-photos"), ["2024/img_1.heic", "2024/img_1.jpg", "2024/img_1-edited.jpg"])
        XCTAssertEqual(ledger.assigned("ios-photos"), ["A": "2024/IMG_1.HEIC"])
        XCTAssertFalse(PhoneBackupLedger.needsWork(nil))
        XCTAssertTrue(PhoneBackupLedger.needsWork(.init()))
        XCTAssertFalse(PhoneBackupLedger.needsWork(.init(state: "sent")))
        XCTAssertTrue(PhoneBackupLedger.needsWork(.init(state: "failed:damaged", tries: 1)))
        XCTAssertFalse(PhoneBackupLedger.needsWork(.init(state: "failed:damaged", tries: 2)))
        ledger.set("ios-photos", "B", .init(path: "b.HEIC", size: 1, mtimeMs: nil, sha256: "bb", state: "sent",
                                            copy: .init(state: "failed:damaged", tries: 2)))
        XCTAssertEqual(ledger.copyFailures, 1)
        ledger.opened(.init(uploadID: "u1", folderID: 1, path: "p", sha256: "s"))
        ledger.opened(.init(uploadID: "u1", folderID: 1, path: "p", sha256: "s"))
        XCTAssertEqual(ledger.openUploads.count, 1)
        let back = PhoneBackupLedger.decoded(ledger.encoded())
        XCTAssertEqual(back, ledger)
        XCTAssertEqual(PhoneBackupLedger.decoded(Data("not json".utf8)), PhoneBackupLedger())
    }

    func testTheLedgersFileNameSaysNeitherServerNorPerson() {
        let name = PhoneBackupFileLedger.name(server: "http://192.168.1.20:6369", personID: 3)
        XCTAssertFalse(name.contains("192"))
        XCTAssertNotEqual(name, PhoneBackupFileLedger.name(server: "http://192.168.1.20:6369", personID: 4))
        XCTAssertEqual(name, PhoneBackupFileLedger.name(server: "http://192.168.1.20:6369/", personID: 3))
    }

    // MARK: - wire shapes

    func testTheWireIsSnakeCaseAndReplacesIsLeftOutWhenNil() throws {
        let plain = PhoneBackupFile(path: "a.jpg", size: 3, mtimeMs: 5, sha256: "ab")
        let json = String(decoding: try PhoneBackupClientHouse.encoder.encode(plain), as: UTF8.self)
        XCTAssertTrue(json.contains("\"mtime_ms\":5"), json)
        XCTAssertFalse(json.contains("replaces"), json)
        let edit = PhoneBackupFile(path: "a-edited.jpg", size: 3, mtimeMs: nil, sha256: "ab", replacesSha256: "cd")
        let editJSON = String(decoding: try PhoneBackupClientHouse.encoder.encode(edit), as: UTF8.self)
        XCTAssertTrue(editJSON.contains("\"replaces_sha256\":\"cd\""), editJSON)
        let status = #"""
        {"allowed":true,"person":{"id":3,"name":"Sam"},"device_name":"Phone","house_path":"Pictures › Phone backups › Sam › Phone",
         "videos_house_path":null,"limit_bytes":100,"limit_set_by":"default","used_bytes":40,"left_bytes":60,
         "limit_reached":false,"limit_message":null,
         "house_disk":{"total_bytes":9,"free_bytes":8,"reserve_bytes":1,"available_bytes":7},"videos_disk":null,
         "last_backup_at":null,"folders":[],"rules":{"chunk_max_bytes":16777216,"max_file_bytes":1,"max_check_files":500,"max_folders":50,"max_open_uploads":4}}
        """#
        let s = try PhoneBackupClientHouse.decoder.decode(PhoneBackupStatus.self, from: Data(status.utf8))
        XCTAssertNil(s.videosHousePath)
        XCTAssertEqual(s.houseDisk?.availableBytes, 7)
        XCTAssertEqual(s.left, 60)
        XCTAssertEqual(s.rules?.maxOpenUploads, 4)
        let check = try PhoneBackupClientHouse.decoder.decode(
            PhoneBackupCheckAnswer.self,
            from: Data(#"{"files":[{"path":"a-edited.jpg","status":"upload","replaces":true}],"used_bytes":1,"limit_bytes":2}"#.utf8)
        )
        XCTAssertEqual(check.files.first?.replaces, true)
        let finish = try PhoneBackupClientHouse.decoder.decode(
            PhoneBackupFinishAnswer.self,
            from: Data(#"{"status":"saved","stored":"x","library":"videos","house_path":"Videos › x","kept_earlier":false,"replaced":true,"used_bytes":5,"limit_bytes":9}"#.utf8)
        )
        XCTAssertEqual(finish.library, "videos")
        XCTAssertEqual(finish.replaced, true)
        let up = try PhoneBackupClientHouse.decoder.decode(
            PhoneBackupUploadAnswer.self,
            from: Data(#"{"upload_id":"abc_-1","received":3,"size":9,"chunk_max_bytes":16,"resumed":true}"#.utf8)
        )
        XCTAssertEqual(up.uploadId, "abc_-1")
        XCTAssertEqual(PhoneBackupClientHouse.idSegment("ab/../c?d"), "abcd")
    }

    func testPhoneBackupRoutesCarryTheDeviceKey() {
        XCTAssertTrue(DeviceKeyRoutes.carries("/api/phone-backup/status"))
        XCTAssertTrue(DeviceKeyRoutes.carries("/api/phone-backup/uploads/abc?offset=4"))
        XCTAssertFalse(DeviceKeyRoutes.carries("/api/phone-backupx"))
    }
}
