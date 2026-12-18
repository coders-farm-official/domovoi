import Foundation

/// The house's phone-backup routes (§3.13b, and 160-0025's edit additions),
/// as the engine uses them. Every failure is thrown as a
/// ``PhoneBackupRefusal``.
public protocol PhoneBackupHouse: Sendable {
    func status() async throws -> PhoneBackupStatus
    func addFolder(key: String, label: String) async throws -> PhoneBackupFolderAnswer
    func check(folderID: Int, files: [PhoneBackupFile]) async throws -> PhoneBackupCheckAnswer
    func begin(folderID: Int, file: PhoneBackupFile) async throws -> PhoneBackupUploadAnswer
    func put(uploadID: String, offset: Int64, bytes: Data) async throws -> PhoneBackupChunkAnswer
    func finish(uploadID: String) async throws -> PhoneBackupFinishAnswer
    func cancel(uploadID: String) async throws
    func remove(folderID: Int, path: String, sha256: String) async throws -> PhoneBackupRemoveAnswer
    /// Nil when this house proved its pinned key; otherwise the plain line
    /// for why nothing is backed up to it (R8-IOS-BACKUP-A-4).
    func unprovedLine() async -> String?
    /// A hash of the identity this house proved (its key's fingerprint), or
    /// nil when it has none to name. What the phone's confirmations are held
    /// to (R8F-IOS-BACKUP-CONFIRM-1).
    func identityTag() async -> String?
}

public extension PhoneBackupHouse {
    /// A house with no identity to check (an in-memory one in tests).
    func unprovedLine() async -> String? { nil }
    func identityTag() async -> String? { nil }
}

/// The routes over the app's client: the household token and this phone's
/// device key go as every other call's do (``DeviceKeyRoutes`` carries
/// `/api/phone-backup`), `X-Requested-With` on every call, and nothing to any
/// server but the one the backup was started for (`onlyTo`).
///
/// No answer raises or clears the pairing screen (`trackPairing: false`):
/// a backup that runs on its own must never be what moves the shell.
public struct PhoneBackupClientHouse: PhoneBackupHouse {
    let client: DomovoiClient
    let server: String
    let identity: IdentityGate

    public init(client: DomovoiClient, server: String, identity: IdentityGate) {
        self.client = client
        self.server = server
        self.identity = identity
    }

    /// Backup goes only to a house that proved the key this phone pinned:
    /// the app's identity gate says (the same proof the token waits for),
    /// and an unpinned ("unverified") house is not one.
    public func unprovedLine() async -> String? {
        guard let base = TokenScope.baseOf(server) else { return PhoneBackupStrings.notProved }
        let verdict = try? await identity.verdict(for: base)
        return PhoneBackupRules.unprovedLine(verdict)
    }

    /// The proved identity, hashed: confirmations are kept to this house, and
    /// a rebuilt one at the same address (a different key) starts with none.
    public func identityTag() async -> String? {
        guard let base = TokenScope.baseOf(server),
              case .verified(let fingerprint, _)? = try? await identity.verdict(for: base) else { return nil }
        return PhoneBackupRules.sha256(of: Data(("house-identity:" + fingerprint).utf8))
    }

    static let base = "/api/phone-backup"

    static let encoder: JSONEncoder = {
        let e = JSONEncoder()
        e.keyEncodingStrategy = .convertToSnakeCase
        return e
    }()

    static let decoder: JSONDecoder = {
        let d = JSONDecoder()
        d.keyDecodingStrategy = .convertFromSnakeCase
        return d
    }()

    private func call<T: Decodable>(
        _ method: String, _ path: String, body: Data? = nil, contentType: String? = nil,
        timeout: TimeInterval = 60, as: T.Type
    ) async throws -> T {
        let data: Data
        do {
            // A 429 is taken as an answer so its own `Retry-After` can be
            // read (the client's error keeps only a wait with a default in
            // it, which can't tell "no header" from a header).
            let answer = try await client.rawAnswer(
                method: method, path: Self.base + path, body: body, contentType: contentType,
                trackPairing: false, timeout: timeout, onlyTo: server, alsoAccept: [429]
            )
            if answer.response.statusCode == 429 {
                throw PhoneBackupRefusal.parse(
                    status: 429, body: DomovoiClient.text(answer.body),
                    headerWaitMs: Self.retryAfterMs(answer.response.value(forHTTPHeaderField: "Retry-After"))
                )
            }
            data = answer.body
        } catch let refusal as PhoneBackupRefusal {
            throw refusal
        } catch let error as DomovoiError {
            throw PhoneBackupRefusal.from(error)
        } catch {
            throw PhoneBackupRefusal(status: 0, code: PhoneBackupRefusal.unreachable)
        }
        do {
            return try Self.decoder.decode(T.self, from: data)
        } catch {
            throw PhoneBackupRefusal(status: 200, code: "not_domovoi", detail: nil)
        }
    }

    private func json<T: Encodable>(_ value: T) -> Data { (try? Self.encoder.encode(value)) ?? Data("{}".utf8) }

    public func status() async throws -> PhoneBackupStatus {
        try await call("GET", "/status", as: PhoneBackupStatus.self)
    }

    public func addFolder(key: String, label: String) async throws -> PhoneBackupFolderAnswer {
        struct Body: Encodable { let key: String; let label: String }
        return try await call("POST", "/folders", body: json(Body(key: key, label: label)), as: PhoneBackupFolderAnswer.self)
    }

    public func check(folderID: Int, files: [PhoneBackupFile]) async throws -> PhoneBackupCheckAnswer {
        struct Body: Encodable { let folderId: Int; let files: [PhoneBackupFile] }
        return try await call("POST", "/check", body: json(Body(folderId: folderID, files: files)), as: PhoneBackupCheckAnswer.self)
    }

    public func begin(folderID: Int, file: PhoneBackupFile) async throws -> PhoneBackupUploadAnswer {
        struct Body: Encodable {
            let folderId: Int; let path: String; let size: Int64; let mtimeMs: Int64?; let sha256: String
            let replacesSha256: String?
        }
        let body = Body(folderId: folderID, path: file.path, size: file.size, mtimeMs: file.mtimeMs,
                        sha256: file.sha256, replacesSha256: file.replacesSha256)
        return try await call("POST", "/uploads", body: json(body), as: PhoneBackupUploadAnswer.self)
    }

    public func put(uploadID: String, offset: Int64, bytes: Data) async throws -> PhoneBackupChunkAnswer {
        try await call(
            "PUT", "/uploads/\(Self.idSegment(uploadID))?offset=\(offset)", body: bytes,
            contentType: "application/octet-stream", timeout: 300, as: PhoneBackupChunkAnswer.self
        )
    }

    public func finish(uploadID: String) async throws -> PhoneBackupFinishAnswer {
        try await call("POST", "/uploads/\(Self.idSegment(uploadID))/finish", body: Data("{}".utf8),
                       timeout: 300, as: PhoneBackupFinishAnswer.self)
    }

    public func cancel(uploadID: String) async throws {
        struct Any_: Decodable {}
        _ = try await call("DELETE", "/uploads/\(Self.idSegment(uploadID))", as: Any_.self)
    }

    public func remove(folderID: Int, path: String, sha256: String) async throws -> PhoneBackupRemoveAnswer {
        struct Body: Encodable { let folderId: Int; let path: String; let sha256: String }
        return try await call("POST", "/remove", body: json(Body(folderId: folderID, path: path, sha256: sha256)),
                              as: PhoneBackupRemoveAnswer.self)
    }

    /// `Retry-After` in seconds (what the house sends), nil when absent.
    static func retryAfterMs(_ header: String?) -> Int64? {
        guard let s = header?.trimmingCharacters(in: .whitespaces), let n = Int64(s), n > 0 else { return nil }
        return min(n, 3600) * 1000
    }

    /// An upload id is the house's (`token_urlsafe`), but it still goes into
    /// a path: anything outside the url-safe alphabet is dropped.
    static func idSegment(_ id: String) -> String {
        String(id.unicodeScalars.filter {
            ("a"..."z").contains($0) || ("A"..."Z").contains($0) || ("0"..."9").contains($0) || $0 == "-" || $0 == "_"
        }.map(Character.init).prefix(64))
    }
}
