import CryptoKit
import Foundation
import ImageIO

// ---------------------------------------------------------------------------
// Phone backup's pure rules: what goes where, what a refusal means, what a
// file is called on the house, which PhotoKit resource is the one to send,
// and what gets a JPEG copy. No I/O here, so every branch is a unit test.
//
// API_REFERENCE §3.13b; the HEIC plan (HEIC-ON-PHONE §2, owner-answered in
// core-0233); the edit scheme (160-0025).
// ---------------------------------------------------------------------------

public enum PhoneBackupRules {

    /// The Photos library's folder key (§3.13b: "on the iPhone `ios-photos`").
    public static let photosKey = "ios-photos"

    /// The house's own limits, used until `/status` says otherwise.
    public static let maxCheckFiles = 500
    public static let maxOpenUploads = 4
    /// The most files one run asks the house about. At it the run stops, and
    /// the next goes on (what the house confirmed is not asked again).
    public static let maxFilesPerRun = 200_000

    /// Nil only for a house that proved the key this phone pinned; else why
    /// not, in plain words (R8-IOS-BACKUP-A-4).
    public static func unprovedLine(_ verdict: IdentityVerdict?) -> String? {
        switch verdict {
        case .verified: return nil
        case .legacy: return PhoneBackupStrings.notPinned
        case .mismatch: return PhoneBackupStrings.notTheSameHouse
        case .unavailable: return PhoneBackupStrings.houseNotUp
        case .unproven, nil: return PhoneBackupStrings.notProved
        }
    }
    public static let chunkMaxBytes: Int64 = 16 * 1024 * 1024
    /// What the phone sends per PUT: smaller than the house allows, so four
    /// uploads at once hold at most 16 MB of bytes in memory.
    public static let phoneChunkBytes: Int64 = 4 * 1024 * 1024

    /// `domovoi/media_understanding/catalog.py` `VIDEO_EXTENSIONS`: what the
    /// house sends to Videos. Everything else goes to Pictures.
    public static let videoExtensions: Set<String> = [
        "mp4", "m4v", "mov", "mkv", "webm", "avi", "mpg", "mpeg", "3gp", "wmv", "ts", "mts", "m2ts",
    ]

    /// Whether the house will put `path` in Videos (by its extension, any case).
    public static func isVideo(path: String) -> Bool {
        videoExtensions.contains(fileExtension(of: lastSegment(path)).lowercased())
    }

    // MARK: - batches and limits

    /// `/check` batches: at most 500 files, or fewer if the house says so.
    public static func batches<T>(_ items: [T], houseMax: Int?) -> [[T]] {
        let size = max(1, min(maxCheckFiles, houseMax ?? maxCheckFiles))
        return stride(from: 0, to: items.count, by: size).map { Array(items[$0..<min($0 + size, items.count)]) }
    }

    /// Uploads open at once: at most 4, or fewer if the house says so.
    public static func openUploads(houseMax: Int?) -> Int {
        max(1, min(maxOpenUploads, houseMax ?? maxOpenUploads))
    }

    /// Bytes per PUT: the phone's chunk, never more than the house allows.
    public static func chunkBytes(houseMax: Int64?) -> Int64 {
        max(1, min(phoneChunkBytes, houseMax ?? chunkMaxBytes))
    }

    // MARK: - what a refusal means

    public enum RefusalAction: Equatable, Sendable {
        /// Stop the whole backup and show the house's sentence exactly:
        /// `limit_reached`, `house_full`, `no_pictures_folder`.
        case stop(code: String, detail: String)
        /// Wait this long, then send the same request again: `slow_down`,
        /// `too_many_uploads`.
        case wait(ms: Int64)
        /// Leave this one file out and list it: `bad_name`, `too_big`,
        /// `no_videos_folder`, `bad_hash`.
        case skip(code: String, detail: String)
        /// Phone backup works only at home: `away`, or nothing answered.
        case pausedUntilHome(detail: String?)
        /// This phone may not back up at all, and why: `no_owner`,
        /// `shared_screen`, `not_paired`, `phones_only`, `not_set_up`.
        case notAllowed(code: String, detail: String)
        /// Go on from `received` (`wrong_offset`, `not_complete`).
        case resume(from: Int64)
        /// The upload is gone on the house: start the file again
        /// (`no_upload`, `hash_mismatch`).
        case restartFile
        /// Send it the plain way, without `replaces_sha256` (160-0025).
        case sendPlain
        /// Anything else: the run ends and says so.
        case fail(detail: String)
    }

    public static let gateCodes: Set<String> = ["no_owner", "shared_screen", "not_paired", "phones_only", "not_set_up"]
    public static let stopCodes: Set<String> = ["limit_reached", "house_full", "no_pictures_folder"]
    public static let skipCodes: Set<String> = ["bad_name", "too_big", "no_videos_folder", "bad_hash"]

    public static func action(for refusal: PhoneBackupRefusal) -> RefusalAction {
        let code = refusal.code
        if stopCodes.contains(code) {
            return .stop(code: code, detail: refusal.detail ?? PhoneBackupStrings.stoppedFallback(code))
        }
        if gateCodes.contains(code) {
            return .notAllowed(code: code, detail: refusal.detail ?? PhoneBackupStrings.gate(code))
        }
        switch code {
        case "slow_down", "too_many_uploads":
            return .wait(ms: refusal.retryAfterMs ?? defaultWaitMs)
        case "away", PhoneBackupRefusal.unreachable:
            return .pausedUntilHome(detail: refusal.detail)
        case "wrong_offset", "not_complete":
            return .resume(from: refusal.received ?? 0)
        case "no_upload", "hash_mismatch":
            return .restartFile
        case "not_replaceable":
            return .sendPlain
        default:
            if skipCodes.contains(code) {
                return .skip(code: code, detail: refusal.detail ?? PhoneBackupStrings.skippedFallback)
            }
            return .fail(detail: refusal.detail ?? PhoneBackupStrings.failedFallback)
        }
    }

    /// The wait when the house named none.
    public static let defaultWaitMs: Int64 = 5_000

    // MARK: - names

    /// A picked folder's stable key: the same folder gives the same key on
    /// every run, and the key says nothing of the path.
    public static func folderKey(forPath path: String) -> String {
        let digest = SHA256.hash(data: Data(path.utf8)).map { String(format: "%02x", $0) }.joined()
        return "ios-folder:" + digest.prefix(32)
    }

    /// The Photos library's path for one asset: `<year>/<file name>`, as the
    /// HEIC plan's examples have it (`2024/IMG_0001.HEIC`). When that name is
    /// already another asset's (iPhone numbers wrap, imports repeat), the
    /// stem gets eight characters of the asset's own id, so the two never
    /// land on one path and the house never keeps one as "(earlier)".
    ///
    /// `taken` is the folder's paths so far, lower-cased.
    public static func photoPath(filename: String, year: Int, assetID: String, taken: Set<String>) -> String {
        var name = cleanSegment(filename)
        if name.isEmpty { name = "photo" }
        let folder = String(format: "%04d", max(0, min(9999, year)))
        let plain = "\(folder)/\(name)"
        if !taken.contains(plain.lowercased()) { return plain }
        let tag = SHA256.hash(data: Data(assetID.utf8)).map { String(format: "%02x", $0) }.joined().prefix(8)
        let ext = fileExtension(of: name)
        let stem = ext.isEmpty ? name : String(name.dropLast(ext.count + 1))
        let tagged = ext.isEmpty ? "\(stem)_\(tag)" : "\(stem)_\(tag).\(ext)"
        return "\(folder)/\(tagged)"
    }

    /// The JPEG copy's path: the original's with its last extension replaced
    /// by `.jpg` (`2024/IMG_0001.HEIC` → `2024/IMG_0001.jpg`). When that name
    /// is taken (a real `IMG_0001.JPG` beside it, or `IMG_1.HEIC` and
    /// `IMG_1.HEIF` together), the whole original name plus `.jpg`
    /// (`IMG_0001.HEIC.jpg`). Matching is case-insensitive, as the house's
    /// pairing is.
    public static func copyPath(for original: String, taken: Set<String>) -> String {
        let (dir, name) = split(original)
        let ext = fileExtension(of: name)
        let stem = ext.isEmpty ? name : String(name.dropLast(ext.count + 1))
        let plain = join(dir, "\(stem).jpg")
        if plain.lowercased() != original.lowercased(), !taken.contains(plain.lowercased()),
           segmentProblem("\(stem).jpg") == nil {
            return plain
        }
        return join(dir, "\(name).jpg")
    }

    /// The edit's path: `<stem>-edited.jpg` (`IMG_0001-edited.jpg`), always
    /// the same name for one photo so a new edit replaces the old one. When
    /// the photo's JPEG copy took the fallback name (`copy`, nil when it has
    /// no copy), or this name is taken or too long, the whole name plus
    /// `-edited.jpg` (`IMG_0001.HEIC-edited.jpg`), so the house pairs all
    /// three by the same rule.
    public static func editPath(for original: String, copy: String?, taken: Set<String>) -> String {
        let (dir, name) = split(original)
        let ext = fileExtension(of: name)
        let stem = ext.isEmpty ? name : String(name.dropLast(ext.count + 1))
        let copyFallback = copy?.lowercased() == join(dir, "\(name).jpg").lowercased()
        let plainName = "\(stem)-edited.jpg"
        let plain = join(dir, plainName)
        if !copyFallback, !taken.contains(plain.lowercased()), segmentProblem(plainName) == nil {
            return plain
        }
        return join(dir, "\(name)-edited.jpg")
    }

    /// Whether `path`'s last segment is an edit name (`-edited` on the stem,
    /// any case), the only names the house lets a phone replace or remove.
    public static func isEditPath(_ path: String) -> Bool {
        let name = lastSegment(path)
        let ext = fileExtension(of: name)
        let stem = ext.isEmpty ? name : String(name.dropLast(ext.count + 1))
        return stem.lowercased().hasSuffix("-edited")
    }

    /// The house's Files upload rule for one segment, as far as the phone can
    /// know it (the house is the judge and answers `bad_name`). Nil: fine.
    public static func segmentProblem(_ segment: String) -> String? {
        if segment.isEmpty || segment == "." || segment == ".." { return "empty" }
        if segment.utf8.count > 255 { return "too long" }
        if segment.contains("/") || segment.contains("\\") { return "separator" }
        if segment.unicodeScalars.contains(where: { $0.value < 0x20 || $0.value == 0x7F }) { return "control" }
        if segment.hasPrefix(" ") || segment.hasSuffix(" ") || segment.hasSuffix(".") { return "edge" }
        return nil
    }

    /// A file name from the phone made safe as one segment: separators and
    /// control characters become spaces, the ends are trimmed, and a name too
    /// long keeps its extension.
    public static func cleanSegment(_ raw: String) -> String {
        var out = String(raw.unicodeScalars.map { s -> Character in
            (s.value < 0x20 || s.value == 0x7F || s == "/" || s == "\\") ? " " : Character(s)
        })
        out = out.trimmingCharacters(in: CharacterSet(charactersIn: " ."))
        while out.utf8.count > 200 {
            let ext = fileExtension(of: out)
            let stem = ext.isEmpty ? out : String(out.dropLast(ext.count + 1))
            guard stem.count > 1 else { break }
            out = ext.isEmpty ? String(stem.dropLast()) : "\(stem.dropLast()).\(ext)"
        }
        return out
    }

    static func lastSegment(_ path: String) -> String {
        path.split(separator: "/", omittingEmptySubsequences: false).last.map(String.init) ?? path
    }

    static func fileExtension(of name: String) -> String {
        guard let dot = name.lastIndex(of: "."), dot != name.startIndex else { return "" }
        return String(name[name.index(after: dot)...])
    }

    static func split(_ path: String) -> (dir: String, name: String) {
        guard let slash = path.lastIndex(of: "/") else { return ("", path) }
        return (String(path[..<slash]), String(path[path.index(after: slash)...]))
    }

    static func join(_ dir: String, _ name: String) -> String { dir.isEmpty ? name : "\(dir)/\(name)" }

    // MARK: - which PhotoKit resource

    /// `PHAssetResourceType`, in this package's own words (the package
    /// builds without PhotoKit's types in its tests' way).
    public enum ResourceKind: Equatable, Sendable {
        case photo, video, fullSizePhoto, fullSizeVideo, pairedVideo, fullSizePairedVideo
        case adjustmentData, adjustmentBasePhoto, alternatePhoto, audio, other
    }

    /// Which version of an asset.
    public enum AssetVersion: Equatable, Sendable {
        /// As shot: `.photo` / `.video`. What a backup's original and a Files
        /// upload send.
        case original
        /// What the person sees now: `.fullSizePhoto` / `.fullSizeVideo` when
        /// the asset is edited, else the original.
        case current
    }

    /// The index of the resource to send, **by type**, never by position
    /// (the order of `assetResources(for:)` is not documented; HEIC-ON-PHONE
    /// I.7). A Live Photo's movie, the edit recipe, the pre-edit base and a
    /// RAW+JPEG pair's RAW are never picked. Nil: nothing to send.
    public static func pickResource(_ kinds: [ResourceKind], isVideo: Bool, version: AssetVersion) -> Int? {
        let original: ResourceKind = isVideo ? .video : .photo
        let edited: ResourceKind = isVideo ? .fullSizeVideo : .fullSizePhoto
        let order: [ResourceKind] = version == .current ? [edited, original] : [original, edited]
        for kind in order {
            if let i = kinds.firstIndex(of: kind) { return i }
        }
        return nil
    }

    // MARK: - which files get a JPEG copy

    public enum CopyPlan: String, Codable, Equatable, Sendable {
        case none, heic, heif, proRaw
    }

    /// The uniform type PhotoKit gives a ProRAW (DNG) resource.
    public static let rawImageUTI = "com.adobe.raw-image"

    /// A JPEG copy for HEIC and HEIF **by their bytes**, whatever the name
    /// says, and for an iPhone ProRAW: PhotoKit calls the resource
    /// `com.adobe.raw-image` and the bytes are a TIFF with a DNG version tag.
    /// AVIF needs none (the house reads it itself, 160-0025); JPEG XL and
    /// other RAW are backed up as they are.
    public static func copyPlan(head: Data, uti: String?, fromPhotoLibrary: Bool) -> CopyPlan {
        switch ChatMorePicture.sniff(head.prefix(64)) {
        case .heic: return .heic
        case .heif: return .heif
        case .tiff:
            if fromPhotoLibrary, uti == rawImageUTI, isDNG(head) { return .proRaw }
            return .none
        default: return .none
        }
    }

    /// Whether these first bytes are a TIFF whose first IFD carries the
    /// DNGVersion tag (50706). Reads only what is in `head`.
    public static func isDNG(_ head: Data) -> Bool {
        let b = [UInt8](head)
        guard b.count >= 8 else { return false }
        let little: Bool
        if b[0] == 0x49, b[1] == 0x49, b[2] == 0x2A, b[3] == 0 { little = true }
        else if b[0] == 0x4D, b[1] == 0x4D, b[2] == 0, b[3] == 0x2A { little = false }
        else { return false }
        func u16(_ i: Int) -> Int? {
            guard i + 1 < b.count else { return nil }
            return little ? Int(b[i]) | Int(b[i + 1]) << 8 : Int(b[i]) << 8 | Int(b[i + 1])
        }
        func u32(_ i: Int) -> Int? {
            guard i + 3 < b.count else { return nil }
            let v = little
                ? Int(b[i]) | Int(b[i + 1]) << 8 | Int(b[i + 2]) << 16 | Int(b[i + 3]) << 24
                : Int(b[i]) << 24 | Int(b[i + 1]) << 16 | Int(b[i + 2]) << 8 | Int(b[i + 3])
            return v
        }
        guard let ifd = u32(4), let count = u16(ifd), count < 1000 else { return false }
        for n in 0..<count {
            guard let tag = u16(ifd + 2 + n * 12) else { return false }
            if tag == 50706 { return true }
        }
        return false
    }

    /// The copy's long edge: at most 4096 px, never enlarged.
    public static let copyMaxEdge = 4096

    public static func copyEdge(width: Int, height: Int) -> Int {
        let long = max(width, height)
        return long > 0 ? min(copyMaxEdge, long) : copyMaxEdge
    }

    /// The copy's JPEG quality (ImageIO's 0...1 scale; Android uses 85).
    public static let copyQuality = 0.85

    // MARK: - the copy's metadata

    static let exifKept: [String] = ([
        kCGImagePropertyExifDateTimeOriginal, kCGImagePropertyExifDateTimeDigitized,
        kCGImagePropertyExifOffsetTimeOriginal, kCGImagePropertyExifOffsetTimeDigitized,
        kCGImagePropertyExifOffsetTime,
        kCGImagePropertyExifSubsecTimeOriginal, kCGImagePropertyExifSubsecTimeDigitized,
        kCGImagePropertyExifLensModel, kCGImagePropertyExifFNumber, kCGImagePropertyExifExposureTime,
        kCGImagePropertyExifISOSpeedRatings, kCGImagePropertyExifFocalLength, kCGImagePropertyExifFlash,
    ] as [CFString]).map { $0 as String }
    static let tiffKept: [String] = ([kCGImagePropertyTIFFMake, kCGImagePropertyTIFFModel, kCGImagePropertyTIFFDateTime]
        as [CFString]).map { $0 as String }

    /// The properties a copy is written with, from the original's: an
    /// **allowlist** (dates and their offsets, camera and lens, exposure, and
    /// the whole `{GPS}` block, since a backup goes only to the household's
    /// own server), with the orientation set to 1 because the pixels are
    /// already turned. Nothing else gets through: no MakerNote, no XMP, no
    /// thumbnail, no pixel sizes, no depth or gain map.
    public static func copyProperties(from original: [String: Any], quality: Double = copyQuality) -> [String: Any] {
        var out: [String: Any] = [
            kCGImageDestinationLossyCompressionQuality as String: quality,
            kCGImagePropertyOrientation as String: 1,
        ]
        if let exif = original[kCGImagePropertyExifDictionary as String] as? [String: Any] {
            var kept: [String: Any] = [:]
            for key in exifKept { if let v = exif[key] { kept[key] = v } }
            if !kept.isEmpty { out[kCGImagePropertyExifDictionary as String] = kept }
        }
        var tiff: [String: Any] = [kCGImagePropertyTIFFOrientation as String: 1]
        if let source = original[kCGImagePropertyTIFFDictionary as String] as? [String: Any] {
            for key in tiffKept { if let v = source[key] { tiff[key] = v } }
        }
        out[kCGImagePropertyTIFFDictionary as String] = tiff
        if let gps = original[kCGImagePropertyGPSDictionary as String] as? [String: Any], !gps.isEmpty {
            out[kCGImagePropertyGPSDictionary as String] = gps
        }
        return out
    }

    // MARK: - hashing

    /// The SHA-256 of a file, read 1 MB at a time: 64 lower-case hex and its
    /// size.
    public static func sha256(ofFile url: URL) throws -> (hex: String, size: Int64) {
        let handle = try FileHandle(forReadingFrom: url)
        defer { try? handle.close() }
        var hasher = SHA256()
        var size: Int64 = 0
        while true {
            let more: Bool = try autoreleasepool {
                guard let chunk = try handle.read(upToCount: 1 << 20), !chunk.isEmpty else { return false }
                hasher.update(data: chunk)
                size += Int64(chunk.count)
                return true
            }
            if !more { break }
        }
        return (hasher.finalize().map { String(format: "%02x", $0) }.joined(), size)
    }

    public static func sha256(of data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }
}
