import Foundation

/// A folder the person picked (Files' "Add a folder"), backed up as it is:
/// every file in it and in its folders, at the same path inside the backup
/// folder on the house. Names are never changed on the phone: one the house
/// can't store is refused (`bad_name`) and listed.
public struct PhoneBackupFolderSource: PhoneBackupSource {
    public let key: String
    public let label: String
    public var fromPhotoLibrary: Bool { false }
    let root: @Sendable () -> URL?

    public init(folder: PhoneFolder, resolve: @escaping @Sendable (Data) -> URL? = PhoneFolderBookmarks.resolve) {
        key = PhoneBackupRules.folderKey(forPath: folder.path)
        label = folder.name.isEmpty ? "Folder" : folder.name
        let bookmark = folder.bookmark
        root = { resolve(bookmark) }
    }

    /// A folder already open (tests, or a folder in the app's own space).
    public init(key: String, label: String, url: URL) {
        self.key = key
        self.label = label
        root = { url }
    }

    public func scan(assigned: [String: String], taken: Set<String>, changeToken: Data?) async throws -> PhoneBackupScan {
        guard let root = root() else { throw PhoneBackupRefusal(status: 0, code: "unreadable", detail: PhoneBackupStrings.folderUnreadable) }
        let scoped = root.startAccessingSecurityScopedResource()
        defer { if scoped { root.stopAccessingSecurityScopedResource() } }
        let keys: [URLResourceKey] = [.isRegularFileKey, .fileSizeKey, .contentModificationDateKey]
        guard let walk = FileManager.default.enumerator(
            at: root, includingPropertiesForKeys: keys, options: [.skipsHiddenFiles, .skipsPackageDescendants]
        ) else { return PhoneBackupScan(items: []) }
        let base = root.standardizedFileURL.resolvingSymlinksInPath().pathComponents
        var items: [PhoneBackupItem] = []
        while let next = walk.nextObject() as? URL {
            guard let values = try? next.resourceValues(forKeys: Set(keys)), values.isRegularFile == true else { continue }
            let parts = next.standardizedFileURL.resolvingSymlinksInPath().pathComponents
            guard parts.count > base.count, Array(parts.prefix(base.count)) == base else { continue }
            let rel = parts.dropFirst(base.count).joined(separator: "/")
            let modified = values.contentModificationDate.map { Int64($0.timeIntervalSince1970 * 1000) }
            items.append(PhoneBackupItem(
                id: rel, path: rel, size: Int64(values.fileSize ?? 0), mtimeMs: modified,
                isVideo: PhoneBackupRules.isVideo(path: rel)
            ))
        }
        items.sort { $0.path < $1.path }
        return PhoneBackupScan(items: items)
    }

    public func export(_ item: PhoneBackupItem) async throws -> PhoneBackupExport {
        guard let root = root() else { throw PhoneBackupRefusal(status: 0, code: "unreadable") }
        let scoped = root.startAccessingSecurityScopedResource()
        let url = item.id.split(separator: "/").reduce(root) { $0.appendingPathComponent(String($1)) }
        guard FileManager.default.isReadableFile(atPath: url.path) else {
            if scoped { root.stopAccessingSecurityScopedResource() }
            throw PhoneBackupRefusal(status: 0, code: "unreadable")
        }
        return PhoneBackupExport(url: url) {
            if scoped { root.stopAccessingSecurityScopedResource() }
        }
    }
}

/// Whether a voice turn is going on: room mode sets it from its engine's
/// status, and a backup's conversions wait while it is (HEIC-ON-PHONE §2,
/// "paused during a voice turn").
public enum PhoneBackupVoiceTurn {
    private static let box = Box()

    final class Box: @unchecked Sendable {
        let lock = NSLock()
        var active = false
    }

    public static var active: Bool { box.lock.withLock { box.active } }

    public static func set(_ active: Bool) { box.lock.withLock { box.active = active } }
}

/// What the person chose, per server: kept on this phone.
public struct PhoneBackupSettings: Codable, Equatable, Sendable {

    public struct Choice: Codable, Equatable, Sendable {
        /// Backup is on (runs by itself when the phone lets the app run).
        public var enabled = false
        /// The Photos library is backed up.
        public var photos = true
        /// The picked folders backed up, by ``PhoneFolder/path``.
        public var folders: [String] = []
        /// The pre-backup summary was shown and the person started.
        public var confirmed = false
        public var lastFinishedMs: Int64?
        public var lastSkipped: [PhoneBackupSkipped] = []
        public var lastCopyFailures = 0

        public init() {}
    }

    public var servers: [String: Choice] = [:]

    public init() {}

    public static let key = "domovoi.phone-backup"

    public func choice(for server: String) -> Choice {
        servers[ServerCredentials.normalize(server)] ?? Choice()
    }

    public mutating func set(_ choice: Choice, for server: String) {
        servers[ServerCredentials.normalize(server)] = choice
    }

    public static func read(_ place: any SavedState) -> PhoneBackupSettings {
        guard let data = place.read(), let s = try? JSONDecoder().decode(PhoneBackupSettings.self, from: data) else {
            return PhoneBackupSettings()
        }
        return s
    }

    public func write(_ place: any SavedState) {
        if let data = try? JSONEncoder().encode(self) { place.write(data) }
    }
}
