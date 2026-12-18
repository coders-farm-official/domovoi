// `@preconcurrency` for PhonePhotosSource's reason: PhotoKit's handlers and
// `PHAsset` aren't `Sendable`. Every PhotoKit walk below is synchronous, so
// no `PHAsset` is live across an `await`; only resources reach a
// continuation, as in PhonePhotosSource.
@preconcurrency import Photos
import DomovoiKit
import Foundation

/// The Photos library as a backup source (folder key `ios-photos`).
///
/// * **Paths:** `<year>/<file name>` from the original's own name; a name
///   another asset already has gets eight characters of the asset's id
///   (``PhoneBackupRules/photoPath(filename:year:assetID:taken:)``). A path,
///   once given, is the ledger's and never changes.
/// * **The original** is the `.photo` / `.video` resource, picked by type
///   (``PhoneAssetResourcePick``). A Live Photo's movie is not backed up yet.
/// * **Edits** (160-0025): `hasAdjustments` says whether a still is edited
///   now; the edit's fingerprint is the SHA-256 of its `.adjustmentData`
///   (the edit recipe), so a favourite or an album change, which moves no
///   recipe, sends nothing; the edit itself is the `.fullSizePhoto`.
///   `fetchPersistentChanges(since:)` says which assets changed since the
///   last run, so only those are looked at again; with no token, or one the
///   library no longer knows, every edited asset is.
/// * Everything is written with `isNetworkAccessAllowed`, so a photo kept
///   only in iCloud is fetched, to `tmp/phone-backup-spool/`, and deleted
///   once the engine lets go of it.
struct PhoneBackupPhotosSource: PhoneBackupSource {

    var key: String { PhoneBackupRules.photosKey }
    var label: String { PhoneBackupStrings.photosLibrary }
    var fromPhotoLibrary: Bool { true }

    static let spoolName = "phone-backup-spool"

    func scan(assigned: [String: String], taken: Set<String>, changeToken: Data?) async throws -> PhoneBackupScan {
        // Read before the walk: a change made during this run is seen next
        // time, never lost.
        let next = Self.archive(PHPhotoLibrary.shared().currentChangeToken)
        let changed = Self.changedIDs(since: changeToken)
        let options = PHFetchOptions()
        // Oldest first, so the older of two same-named photos keeps the plain
        // name.
        options.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: true)]
        options.predicate = NSPredicate(
            format: "mediaType IN %@",
            [PHAssetMediaType.image, PHAssetMediaType.video].map { NSNumber(value: $0.rawValue) }
        )
        let found = PHAsset.fetchAssets(with: options)
        var taken = taken
        var items: [PhoneBackupItem] = []
        items.reserveCapacity(found.count)
        let calendar = Calendar.current
        found.enumerateObjects { asset, _, _ in
            let id = asset.localIdentifier
            let isVideo = asset.mediaType == .video
            let shot = asset.creationDate
            let mtime = shot.map { Int64($0.timeIntervalSince1970 * 1000) }
            let edited: Bool? = isVideo ? nil : asset.hasAdjustments
            let moved = changed.map { $0.contains(id) } ?? true
            if let path = assigned[id] {
                items.append(PhoneBackupItem(id: id, path: path, mtimeMs: mtime, isVideo: isVideo,
                                             edited: edited, changed: moved))
                return
            }
            guard let resource = PhoneAssetResourcePick.resource(of: asset, version: .original) else { return }
            let year = calendar.component(.year, from: shot ?? Date())
            let path = PhoneBackupRules.photoPath(filename: resource.originalFilename, year: year, assetID: id, taken: taken)
            taken.insert(path.lowercased())
            items.append(PhoneBackupItem(id: id, path: path, mtimeMs: mtime, isVideo: isVideo,
                                         uti: resource.uniformTypeIdentifier, edited: edited, changed: true))
        }
        return PhoneBackupScan(items: items, changeToken: next)
    }

    func export(_ item: PhoneBackupItem) async throws -> PhoneBackupExport {
        guard let resource = Self.asset(item.id).flatMap({ PhoneAssetResourcePick.resource(of: $0, version: .original) })
        else { throw PhoneBackupRefusal(status: 0, code: "unreadable") }
        return try await Self.write(resource)
    }

    func editFingerprint(_ item: PhoneBackupItem) async throws -> String? {
        guard let asset = Self.asset(item.id), asset.hasAdjustments else { return nil }
        let resources = PHAssetResource.assetResources(for: asset)
        guard let recipe = PhoneAssetResourcePick.resource(in: resources, type: .adjustmentData) else {
            // Edited, but PhotoKit gave no recipe: one fingerprint for "edited"
            // (a later edit of such a photo isn't told apart; see the report).
            return "edited-without-recipe"
        }
        let bytes = try await Self.read(recipe)
        return PhoneBackupRules.sha256(of: bytes)
    }

    func exportEdit(_ item: PhoneBackupItem) async throws -> PhoneBackupExport {
        guard let asset = Self.asset(item.id),
              let render = PhoneAssetResourcePick.resource(in: PHAssetResource.assetResources(for: asset), type: .fullSizePhoto)
        else { throw PhoneBackupRefusal(status: 0, code: "unreadable") }
        return try await Self.write(render)
    }

    func cleanUp() {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(Self.spoolName, isDirectory: true)
        guard let names = try? FileManager.default.contentsOfDirectory(atPath: dir.path) else { return }
        for name in names { try? FileManager.default.removeItem(at: dir.appendingPathComponent(name)) }
    }

    // MARK: - PhotoKit

    private static func asset(_ id: String) -> PHAsset? {
        PHAsset.fetchAssets(withLocalIdentifiers: [id], options: nil).firstObject
    }

    /// A resource written straight to a file (a 4 GB video never passes
    /// through memory), deleted when the engine lets go of it.
    private static func write(_ resource: PHAssetResource) async throws -> PhoneBackupExport {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(spoolName, isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let ext = (resource.originalFilename as NSString).pathExtension
        let url = dir.appendingPathComponent(ext.isEmpty ? UUID().uuidString : "\(UUID().uuidString).\(ext)")
        let options = PHAssetResourceRequestOptions()
        options.isNetworkAccessAllowed = true
        try await withCheckedThrowingContinuation { (resume: CheckedContinuation<Void, any Error>) in
            PHAssetResourceManager.default().writeData(for: resource, toFile: url, options: options) { error in
                if let error {
                    try? FileManager.default.removeItem(at: url)
                    resume.resume(throwing: error)
                } else {
                    resume.resume(returning: ())
                }
            }
        }
        return PhoneBackupExport(url: url, uti: resource.uniformTypeIdentifier) {
            try? FileManager.default.removeItem(at: url)
        }
    }

    /// A small resource's bytes (the edit recipe).
    private static func read(_ resource: PHAssetResource) async throws -> Data {
        let options = PHAssetResourceRequestOptions()
        options.isNetworkAccessAllowed = true
        let sink = PhoneAssetBytes()
        return try await withCheckedThrowingContinuation { resume in
            PHAssetResourceManager.default().requestData(
                for: resource, options: options,
                dataReceivedHandler: { sink.append($0) },
                completionHandler: { error in
                    if let error { resume.resume(throwing: error) } else { resume.resume(returning: sink.all) }
                }
            )
        }
    }

    // MARK: - what changed

    static func archive(_ token: PHPersistentChangeToken) -> Data? {
        try? NSKeyedArchiver.archivedData(withRootObject: token, requiringSecureCoding: true)
    }

    /// The assets inserted or updated since `data`'s token; nil when there
    /// is no token or the library can't say (then every asset is looked at).
    static func changedIDs(since data: Data?) -> Set<String>? {
        guard let data,
              let token = try? NSKeyedUnarchiver.unarchivedObject(ofClass: PHPersistentChangeToken.self, from: data),
              let changes = try? PHPhotoLibrary.shared().fetchPersistentChanges(since: token)
        else { return nil }
        var ids = Set<String>()
        for change in changes {
            guard let details = try? change.changeDetails(for: PHObjectType.asset) else { return nil }
            ids.formUnion(details.insertedLocalIdentifiers)
            ids.formUnion(details.updatedLocalIdentifiers)
        }
        return ids
    }
}
