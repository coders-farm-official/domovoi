import Foundation

// ---------------------------------------------------------------------------
// Phone backup (1.6.0): what the house says, as API_REFERENCE §3.13b has it,
// plus the edit scheme agreed in 160-0025 (`replaces_sha256`, `replaces`,
// `replaced`, `POST /remove`). The routes are `web/backend/api/phone_backup.py`.
//
// Every field the phone does not need to decide on is optional, so a house
// that adds a field, or an older one that lacks a new one, still decodes.
// ---------------------------------------------------------------------------

/// One disk as the house reports it (`house_disk`, `videos_disk`).
public struct PhoneBackupDisk: Codable, Equatable, Sendable {
    public let totalBytes: Int64
    public let freeBytes: Int64
    public let reserveBytes: Int64
    /// What the house can still take: free space minus the reserve it keeps.
    public let availableBytes: Int64

    public init(totalBytes: Int64, freeBytes: Int64, reserveBytes: Int64, availableBytes: Int64) {
        self.totalBytes = totalBytes
        self.freeBytes = freeBytes
        self.reserveBytes = reserveBytes
        self.availableBytes = availableBytes
    }
}

public struct PhoneBackupPerson: Codable, Equatable, Sendable {
    public let id: Int
    public let name: String

    public init(id: Int, name: String) {
        self.id = id
        self.name = name
    }
}

/// `rules` on `/status`: the house's own limits, which win over the phone's
/// defaults when they are smaller.
public struct PhoneBackupHouseRules: Codable, Equatable, Sendable {
    public let chunkMaxBytes: Int64?
    public let maxFileBytes: Int64?
    public let maxCheckFiles: Int?
    public let maxFolders: Int?
    public let maxOpenUploads: Int?

    public init(
        chunkMaxBytes: Int64? = nil, maxFileBytes: Int64? = nil, maxCheckFiles: Int? = nil,
        maxFolders: Int? = nil, maxOpenUploads: Int? = nil
    ) {
        self.chunkMaxBytes = chunkMaxBytes
        self.maxFileBytes = maxFileBytes
        self.maxCheckFiles = maxCheckFiles
        self.maxFolders = maxFolders
        self.maxOpenUploads = maxOpenUploads
    }
}

public struct PhoneBackupFolderRow: Codable, Equatable, Sendable {
    public let id: Int
    public let key: String
    public let label: String
    public let housePath: String?
    public let videosHousePath: String?
    public let files: Int?
    public let bytes: Int64?
    public let lastBackupAt: String?
}

/// `GET /api/phone-backup/status`: what the backup screen shows before it
/// starts.
public struct PhoneBackupStatus: Codable, Equatable, Sendable {
    public let person: PhoneBackupPerson
    public let deviceName: String?
    /// "Pictures › Phone backups › Sam › Pixel 8": where photos land.
    public let housePath: String
    /// Where videos land; nil when the house has no Videos folder now.
    public let videosHousePath: String?
    public let limitBytes: Int64
    public let usedBytes: Int64
    public let leftBytes: Int64?
    public let limitReached: Bool?
    public let limitMessage: String?
    public let houseDisk: PhoneBackupDisk?
    public let videosDisk: PhoneBackupDisk?
    public let lastBackupAt: String?
    public let folders: [PhoneBackupFolderRow]?
    public let rules: PhoneBackupHouseRules?

    public init(
        person: PhoneBackupPerson, deviceName: String? = nil, housePath: String,
        videosHousePath: String? = nil, limitBytes: Int64, usedBytes: Int64, leftBytes: Int64? = nil,
        limitReached: Bool? = nil, limitMessage: String? = nil, houseDisk: PhoneBackupDisk? = nil,
        videosDisk: PhoneBackupDisk? = nil, lastBackupAt: String? = nil,
        folders: [PhoneBackupFolderRow]? = nil, rules: PhoneBackupHouseRules? = nil
    ) {
        self.person = person
        self.deviceName = deviceName
        self.housePath = housePath
        self.videosHousePath = videosHousePath
        self.limitBytes = limitBytes
        self.usedBytes = usedBytes
        self.leftBytes = leftBytes
        self.limitReached = limitReached
        self.limitMessage = limitMessage
        self.houseDisk = houseDisk
        self.videosDisk = videosDisk
        self.lastBackupAt = lastBackupAt
        self.folders = folders
        self.rules = rules
    }

    /// What is left of the limit, never below zero.
    public var left: Int64 { max(0, leftBytes ?? (limitBytes - usedBytes)) }
}

/// `POST /api/phone-backup/folders`.
public struct PhoneBackupFolderAnswer: Codable, Equatable, Sendable {
    public let id: Int
    public let key: String?
    public let label: String?
    public let housePath: String?
    public let videosHousePath: String?
    public let created: Bool?

    public init(id: Int, key: String? = nil, label: String? = nil, housePath: String? = nil,
                videosHousePath: String? = nil, created: Bool? = nil) {
        self.id = id
        self.key = key
        self.label = label
        self.housePath = housePath
        self.videosHousePath = videosHousePath
        self.created = created
    }
}

/// One file as `/check` and `/uploads` take it.
public struct PhoneBackupFile: Codable, Equatable, Sendable {
    public let path: String
    public let size: Int64
    public let mtimeMs: Int64?
    public let sha256: String
    /// 160-0025: this file takes the place of the phone's own earlier edit at
    /// the same path, whose bytes had this SHA-256. Only ever set on an
    /// `-edited` name.
    public let replacesSha256: String?

    public init(path: String, size: Int64, mtimeMs: Int64?, sha256: String, replacesSha256: String? = nil) {
        self.path = path
        self.size = size
        self.mtimeMs = mtimeMs
        self.sha256 = sha256
        self.replacesSha256 = replacesSha256
    }

    /// The same file, sent the plain way (after `not_replaceable`).
    public var plain: PhoneBackupFile {
        PhoneBackupFile(path: path, size: size, mtimeMs: mtimeMs, sha256: sha256)
    }
}

/// One line of `/check`'s answer.
public struct PhoneBackupCheckResult: Codable, Equatable, Sendable {
    public let path: String
    /// `have`, `linked`, `upload` or `refused`.
    public let status: String
    public let code: String?
    public let detail: String?
    /// 160-0025: `upload` with the replace allowed.
    public let replaces: Bool?

    public init(path: String, status: String, code: String? = nil, detail: String? = nil, replaces: Bool? = nil) {
        self.path = path
        self.status = status
        self.code = code
        self.detail = detail
        self.replaces = replaces
    }
}

public struct PhoneBackupCheckAnswer: Codable, Equatable, Sendable {
    public let files: [PhoneBackupCheckResult]
    public let usedBytes: Int64?
    public let limitBytes: Int64?

    public init(files: [PhoneBackupCheckResult], usedBytes: Int64? = nil, limitBytes: Int64? = nil) {
        self.files = files
        self.usedBytes = usedBytes
        self.limitBytes = limitBytes
    }
}

/// `POST /uploads` and `GET /uploads/{id}`.
public struct PhoneBackupUploadAnswer: Codable, Equatable, Sendable {
    public let uploadId: String
    public let received: Int64
    public let size: Int64
    public let chunkMaxBytes: Int64?
    public let resumed: Bool?

    public init(uploadId: String, received: Int64, size: Int64, chunkMaxBytes: Int64? = nil, resumed: Bool? = nil) {
        self.uploadId = uploadId
        self.received = received
        self.size = size
        self.chunkMaxBytes = chunkMaxBytes
        self.resumed = resumed
    }
}

public struct PhoneBackupChunkAnswer: Codable, Equatable, Sendable {
    public let received: Int64
    public let size: Int64

    public init(received: Int64, size: Int64) {
        self.received = received
        self.size = size
    }
}

/// `POST /uploads/{id}/finish`.
public struct PhoneBackupFinishAnswer: Codable, Equatable, Sendable {
    public let status: String?
    public let stored: String?
    /// `pictures` or `videos`.
    public let library: String?
    public let housePath: String?
    public let keptEarlier: Bool?
    /// 160-0025: the phone's earlier edit was replaced in place.
    public let replaced: Bool?
    public let usedBytes: Int64?
    public let limitBytes: Int64?

    public init(status: String? = "saved", stored: String? = nil, library: String? = nil, housePath: String? = nil,
                keptEarlier: Bool? = nil, replaced: Bool? = nil, usedBytes: Int64? = nil, limitBytes: Int64? = nil) {
        self.status = status
        self.stored = stored
        self.library = library
        self.housePath = housePath
        self.keptEarlier = keptEarlier
        self.replaced = replaced
        self.usedBytes = usedBytes
        self.limitBytes = limitBytes
    }
}

/// `POST /api/phone-backup/remove` (160-0025): the phone's own edit, gone.
public struct PhoneBackupRemoveAnswer: Codable, Equatable, Sendable {
    public let status: String?
    public let usedBytes: Int64?
    public let limitBytes: Int64?

    public init(status: String? = "removed", usedBytes: Int64? = nil, limitBytes: Int64? = nil) {
        self.status = status
        self.usedBytes = usedBytes
        self.limitBytes = limitBytes
    }
}

/// A refusal from the house, or a request that never reached it.
///
/// The house answers `{"detail", "code", ...}` with `detail` written to be
/// shown as is; the phone decides on `code` alone (never on the words).
public struct PhoneBackupRefusal: Error, Equatable, Sendable {
    /// The HTTP status; 0 when nothing answered.
    public let status: Int
    /// The house's `code`, or one of the phone's own: `unreachable` (nothing
    /// answered), `not_permitted` (the address rule), `not_domovoi`,
    /// `not_set_up` (501), `not_paired` (401 with no code).
    public let code: String
    /// The house's sentence, as written. Nil when it sent none.
    public let detail: String?
    /// How long to wait before trying again: the `Retry-After` header, else
    /// the body's `retry_after`.
    public let retryAfterMs: Int64?
    /// `received` on `wrong_offset` and `not_complete`.
    public let received: Int64?

    public init(status: Int, code: String, detail: String? = nil, retryAfterMs: Int64? = nil, received: Int64? = nil) {
        self.status = status
        self.code = code
        self.detail = detail
        self.retryAfterMs = retryAfterMs
        self.received = received
    }

    /// The phone's own code for "nothing answered".
    public static let unreachable = "unreachable"

    /// A client error in the backup's terms.
    public static func from(_ error: DomovoiError) -> PhoneBackupRefusal {
        switch error {
        case .noServer, .unreachable, .identityHeld, .tokenThrottled, .probeWiringCycle:
            return PhoneBackupRefusal(status: 0, code: unreachable)
        case .notPermitted(let why):
            return PhoneBackupRefusal(status: 0, code: "not_permitted", detail: why)
        case .notDomovoi(let why):
            return PhoneBackupRefusal(status: 0, code: "not_domovoi", detail: why)
        case .refused(let f), .serverTrouble(let f), .httpError(let f):
            return parse(status: f.status, body: f.body, headerWaitMs: nil)
        case .rateLimited(let f, let waitMs):
            return parse(status: f.status, body: f.body, headerWaitMs: waitMs)
        }
    }

    /// Read `{"detail", "code", "retry_after"?, "received"?}`.
    static func parse(status: Int, body: String, headerWaitMs: Int64?) -> PhoneBackupRefusal {
        let object = body.data(using: .utf8).flatMap {
            try? JSONSerialization.jsonObject(with: $0) as? [String: Any]
        } ?? [:]
        var code = (object["code"] as? String) ?? ""
        let detail = (object["detail"] as? String).flatMap { $0.isEmpty ? nil : $0 }
        if code.isEmpty {
            switch status {
            case 401: code = "not_paired"
            case 501: code = "not_set_up"
            case 429: code = "slow_down"
            default: code = "http_\(status)"
            }
        }
        var wait: Int64?
        if let headerWaitMs, headerWaitMs > 0 {
            wait = headerWaitMs
        } else if let seconds = (object["retry_after"] as? NSNumber)?.int64Value, seconds > 0 {
            wait = seconds * 1000
        }
        let received = (object["received"] as? NSNumber)?.int64Value
        return PhoneBackupRefusal(status: status, code: code, detail: detail, retryAfterMs: wait, received: received)
    }
}
