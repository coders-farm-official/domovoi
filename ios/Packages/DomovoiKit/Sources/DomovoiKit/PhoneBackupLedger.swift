import Foundation

/// The phone's own record of what it backed up (HEIC-ON-PHONE §2, "Ledger").
///
/// Since the house pairs files by name alone (Q4), this is the only record
/// of which JPEG copy and which edit came from which original. It is what
/// keeps a run from reading, hashing or converting anything twice:
///
/// * an original the house has is never read again (a Photos original never
///   changes; a folder file is read again only when its size or time moved);
/// * a JPEG copy the house has is never made again, so an encoder change
///   never re-converts the library; a failed one is tried once more, then
///   left (``maxTries``);
/// * an edit is sent again only when its fingerprint (the SHA-256 of the
///   edit recipe) changed, so a favourite or an album change costs nothing.
///
/// One ledger per server and person (``PhoneBackupFileLedger/name(server:personID:)``):
/// a phone that changes hands backs up into the new person's place from the
/// start. Kept out of iCloud and device backups: asset ids mean nothing on
/// another phone.
public struct PhoneBackupLedger: Codable, Equatable, Sendable {

    public var version = 1
    /// Source key → item id (the asset's local id, or the path in a folder)
    /// → what was done.
    public var folders: [String: [String: Entry]] = [:]
    /// Uploads this phone opened and did not finish, so a stale one can be
    /// cancelled (the house allows 4 open at once).
    public var openUploads: [OpenUpload] = []
    /// The Photos library's persistent change token after the last run that
    /// looked at every change (an archived `PHPersistentChangeToken`).
    public var photoChangeToken: Data?
    /// What the house has confirmed (R8-IOS-BACKUP-A-1): source key → the
    /// house path, lower-cased → the SHA-256 the house said it has (`have`,
    /// `linked`, or a finished upload) and when it said so. A file whose
    /// path and bytes are here, and whose word is under a week old
    /// (``confirmationMaxAgeMs``), is not asked about again.
    ///
    /// R8F-IOS-BACKUP-CONFIRM-1: a confirmation ages from when the HOUSE
    /// last said it, never from a run that didn't ask; it belongs to the
    /// house identity in ``houseTag`` (a different house at the same address
    /// starts with none); a path is dropped when the house says the file is
    /// gone, or when its path or bytes left the plan. A ledger saved with
    /// untimed confirmations reads as having none.
    public var confirmed: [String: [String: Confirmation]] = [:]
    /// The pinned identity of the house the confirmations are from (a hash
    /// of its key's fingerprint, never the key); nil for a house with none.
    public var houseTag: String?

    /// What the house said about one file, and when.
    public struct Confirmation: Codable, Equatable, Sendable {
        public var sha256: String
        /// When the house said it has the file (ms since 1970).
        public var atMs: Int64

        public init(sha256: String, atMs: Int64) {
            self.sha256 = sha256
            self.atMs = atMs
        }
    }

    /// How long the house's word holds: a week, as on Android. At exactly a
    /// week it no longer does.
    public static let confirmationMaxAgeMs: Int64 = 7 * 24 * 60 * 60 * 1000

    public init() {}

    enum CodingKeys: String, CodingKey { case version, folders, openUploads, photoChangeToken, confirmed, houseTag }

    /// A ledger saved before `confirmed` existed (or with untimed ones) reads as one with none.
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        version = try c.decodeIfPresent(Int.self, forKey: .version) ?? 1
        folders = try c.decodeIfPresent([String: [String: Entry]].self, forKey: .folders) ?? [:]
        openUploads = try c.decodeIfPresent([OpenUpload].self, forKey: .openUploads) ?? []
        photoChangeToken = try c.decodeIfPresent(Data.self, forKey: .photoChangeToken)
        // The old untimed form (a plain sha per path) doesn't decode as
        // this one: it reads as no confirmations, so the next run asks.
        confirmed = (try? c.decodeIfPresent([String: [String: Confirmation]].self, forKey: .confirmed)) ?? [:]
        houseTag = try c.decodeIfPresent(String.self, forKey: .houseTag)
    }

    public struct Entry: Codable, Equatable, Sendable {
        public var path: String
        public var size: Int64
        public var mtimeMs: Int64?
        public var sha256: String
        /// `pending`, `sent`, or `skipped:<code>`.
        public var state: String
        /// The JPEG copy, for HEIC, HEIF and ProRAW originals only.
        public var copy: Part?
        /// The latest edit (Photos only).
        public var edit: Part?

        public init(path: String, size: Int64, mtimeMs: Int64?, sha256: String, state: String = "pending",
                    copy: Part? = nil, edit: Part? = nil) {
            self.path = path
            self.size = size
            self.mtimeMs = mtimeMs
            self.sha256 = sha256
            self.state = state
            self.copy = copy
            self.edit = edit
        }

        public var sent: Bool { state == "sent" }
        public var skippedCode: String? { state.hasPrefix("skipped:") ? String(state.dropFirst(8)) : nil }
    }

    /// A JPEG copy or an edit.
    public struct Part: Codable, Equatable, Sendable {
        /// Its path on the house, fixed the first time it is named.
        public var path: String?
        /// The bytes the house has (after `sent`).
        public var sha256: String?
        /// `pending`, `sent`, or `failed:<reason>`.
        public var state: String
        public var tries: Int
        /// Edits: the fingerprint of the edit the house has (or is getting).
        public var fingerprint: String?
        /// The bytes' size (after `sent`): lets a stale part be asked about
        /// without making it again. Nil in older ledgers.
        public var size: Int64?

        public init(path: String? = nil, sha256: String? = nil, state: String = "pending", tries: Int = 0,
                    fingerprint: String? = nil, size: Int64? = nil) {
            self.size = size
            self.path = path
            self.sha256 = sha256
            self.state = state
            self.tries = tries
            self.fingerprint = fingerprint
        }

        public var sent: Bool { state == "sent" }
        public var failed: Bool { state.hasPrefix("failed:") }
    }

    public struct OpenUpload: Codable, Equatable, Sendable {
        public let uploadID: String
        public let folderID: Int
        public let path: String
        public let sha256: String

        public init(uploadID: String, folderID: Int, path: String, sha256: String) {
            self.uploadID = uploadID
            self.folderID = folderID
            self.path = path
            self.sha256 = sha256
        }
    }

    /// A copy or an edit that failed is tried once more on a later run, then
    /// left (HEIC-ON-PHONE §2, "retry once, then stop").
    public static let maxTries = 2

    // MARK: - reading

    public func entry(_ source: String, _ id: String) -> Entry? { folders[source]?[id] }

    /// The paths given to each item so far: a new item never takes one.
    public func assigned(_ source: String) -> [String: String] {
        (folders[source] ?? [:]).mapValues(\.path)
    }

    /// Every path this folder uses on the house (originals, copies, edits),
    /// lower-cased: what a new name must not be.
    public func taken(_ source: String) -> Set<String> {
        var out = Set<String>()
        for e in (folders[source] ?? [:]).values {
            out.insert(e.path.lowercased())
            if let p = e.copy?.path { out.insert(p.lowercased()) }
            if let p = e.edit?.path { out.insert(p.lowercased()) }
        }
        return out
    }

    /// Whether a part still has work: not sent, and not given up on.
    public static func needsWork(_ part: Part?) -> Bool {
        guard let part else { return false }
        if part.sent { return false }
        if part.failed, part.tries >= maxTries { return false }
        return true
    }

    /// R8M-PHONES-5: whether a copy or an edit still has work. A part marked
    /// "sent" counts as done only while the house's own word about its bytes
    /// at its own path is under a week old (the same rule as an original);
    /// anything else is asked about again.
    public func needsWork(_ source: String, _ part: Part?, nowMs: Int64) -> Bool {
        guard let part else { return false }
        if part.sent {
            guard let path = part.path, let sha = part.sha256 else { return true }
            return !isConfirmed(source, path: path, sha256: sha, nowMs: nowMs)
        }
        return Self.needsWork(part)
    }

    /// The house asked for the original again: what it had of that item's
    /// copy and edit can't be trusted either, so both go back to pending.
    public mutating func reopenDerived(_ source: String, _ id: String) {
        update(source, id) { e in
            if e.copy?.state == "sent" { e.copy?.state = "pending" }
            if e.edit?.state == "sent" { e.edit?.state = "pending" }
        }
    }

    /// How many copies were given up on (the screen's one line about them).
    public var copyFailures: Int {
        folders.values.reduce(0) { n, items in
            n + items.values.filter { ($0.copy?.failed ?? false) && ($0.copy?.tries ?? 0) >= Self.maxTries }.count
        }
    }

    // MARK: - writing

    public mutating func set(_ source: String, _ id: String, _ entry: Entry) {
        folders[source, default: [:]][id] = entry
    }

    public mutating func update(_ source: String, _ id: String, _ change: (inout Entry) -> Void) {
        guard var e = folders[source]?[id] else { return }
        change(&e)
        folders[source]?[id] = e
    }

    /// The house said, at `nowMs`, that it has these bytes at this path.
    /// Called only with an answer the house just gave.
    public mutating func confirm(_ source: String, path: String, sha256: String, nowMs: Int64) {
        confirmed[source, default: [:]][path.lowercased()] = Confirmation(sha256: sha256, atMs: nowMs)
    }

    /// The house said the file is gone (or it is being removed): ask again.
    public mutating func unconfirm(_ source: String, path: String) {
        confirmed[source]?[path.lowercased()] = nil
    }

    /// Whether the house's word on these very bytes still holds at `nowMs`:
    /// under a week old (a time in the future, from a clock that moved back,
    /// doesn't hold either).
    public func isConfirmed(_ source: String, path: String, sha256: String, nowMs: Int64) -> Bool {
        guard let c = confirmed[source]?[path.lowercased()], c.sha256 == sha256 else { return false }
        let age = nowMs - c.atMs
        return age >= 0 && age < Self.confirmationMaxAgeMs
    }

    /// Hold the confirmations to one house: a different identity than the
    /// one that gave them (or none recorded) starts with none.
    public mutating func bind(houseTag tag: String?) {
        if houseTag != tag {
            confirmed = [:]
            // R8M-PHONES-3: what an earlier house took is no word from this
            // one: "sent" marks (originals, copies, edits) go back to pending.
            for (source, files) in folders {
                var changed = files
                for (id, var e) in files {
                    if e.state == "sent" { e.state = "pending" }
                    if e.copy?.state == "sent" { e.copy?.state = "pending" }
                    if e.edit?.state == "sent" { e.edit?.state = "pending" }
                    changed[id] = e
                }
                folders[source] = changed
            }
        }
        houseTag = tag
    }

    /// Drop the confirmations of `source` that no longer match the plan
    /// (the paths and bytes this folder's entries name) or are a week old.
    public mutating func pruneConfirmations(_ source: String, nowMs: Int64) {
        guard var mine = confirmed[source] else { return }
        var live = Set<String>()
        func add(_ path: String?, _ sha: String?) {
            if let path, let sha { live.insert(path.lowercased() + "\n" + sha) }
        }
        for e in (folders[source] ?? [:]).values {
            add(e.path, e.sha256)
            add(e.copy?.path, e.copy?.sha256)
            add(e.edit?.path, e.edit?.sha256)
        }
        mine = mine.filter { path, c in
            live.contains(path + "\n" + c.sha256) && nowMs - c.atMs >= 0 && nowMs - c.atMs < Self.confirmationMaxAgeMs
        }
        confirmed[source] = mine
    }

    public mutating func opened(_ upload: OpenUpload) {
        openUploads.removeAll { $0.uploadID == upload.uploadID }
        openUploads.append(upload)
    }

    public mutating func closed(_ uploadID: String) {
        openUploads.removeAll { $0.uploadID == uploadID }
    }

    // MARK: - bytes

    public func encoded() -> Data {
        (try? JSONEncoder().encode(self)) ?? Data()
    }

    /// A ledger from saved bytes; an empty one when there are none or they
    /// can't be read (the house's `have` and `linked` then keep a fresh
    /// ledger from sending anything twice).
    public static func decoded(_ data: Data?) -> PhoneBackupLedger {
        guard let data, let ledger = try? JSONDecoder().decode(PhoneBackupLedger.self, from: data) else {
            return PhoneBackupLedger()
        }
        return ledger
    }
}

/// Where a ledger is kept.
public protocol PhoneBackupLedgerStore: Sendable {
    func load() -> Data?
    func save(_ data: Data)
}

/// A ledger in memory (tests, and a phone with nowhere to write).
public final class PhoneBackupMemoryLedger: PhoneBackupLedgerStore, @unchecked Sendable {
    private let lock = NSLock()
    private var data: Data?
    public private(set) var saves = 0

    public init(_ data: Data? = nil) { self.data = data }

    public func load() -> Data? { lock.withLock { data } }
    public func save(_ data: Data) { lock.withLock { self.data = data; saves += 1 } }
}

/// A ledger in a file under Application Support, kept out of backups.
public struct PhoneBackupFileLedger: PhoneBackupLedgerStore {
    public let url: URL

    public init(url: URL) { self.url = url }

    /// The file's name for a server and person: a hash, so the name says
    /// neither.
    public static func name(server: String, personID: Int) -> String {
        let key = ServerCredentials.normalize(server) + "#" + String(personID)
        return "ledger-" + PhoneBackupRules.sha256(of: Data(key.utf8)).prefix(24) + ".json"
    }

    public static func forApp(server: String, personID: Int) -> PhoneBackupFileLedger {
        let base = (try? FileManager.default.url(
            for: .applicationSupportDirectory, in: .userDomainMask, appropriateFor: nil, create: true
        )) ?? FileManager.default.temporaryDirectory
        return PhoneBackupFileLedger(url: base.appendingPathComponent("phone-backup", isDirectory: true)
            .appendingPathComponent(name(server: server, personID: personID)))
    }

    public func load() -> Data? { try? Data(contentsOf: url) }

    public func save(_ data: Data) {
        let dir = url.deletingLastPathComponent()
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        try? data.write(to: url, options: .atomic)
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        var marked = url
        try? marked.setResourceValues(values)
    }
}
