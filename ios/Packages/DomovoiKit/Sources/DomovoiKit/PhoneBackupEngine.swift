import Foundation

// ---------------------------------------------------------------------------
// One backup run: §3.13b's "phone behaviour the house expects", the HEIC
// plan's copies (HEIC-ON-PHONE §2) and the agreed edit scheme (160-0025).
//
//   status → folders → read each source → hash → /check (≤ 500 at a time)
//   → upload what the house asks for (≤ 4 open at once, resumed from
//   `received`, then `finish`) → per photo: the original first, then its JPEG
//   copy, then its latest edit.
//
// It knows nothing of PhotoKit or the screen: a ``PhoneBackupSource`` lists
// and reads files, a ``PhoneBackupHouse`` is the house, and what happens is
// told through ``PhoneBackupEvent``s and the returned ``PhoneBackupOutcome``.
// ---------------------------------------------------------------------------

/// One thing a source holds.
public struct PhoneBackupItem: Sendable, Equatable {
    /// Stable on this phone: the asset's local id, or the path in a folder.
    public let id: String
    /// Its path inside the folder on the house (`2024/IMG_0001.HEIC`).
    public let path: String
    /// Known for a folder file, nil for a Photos asset (PhotoKit says no
    /// size until the bytes are read).
    public let size: Int64?
    /// Milliseconds since 1970: a folder file's modification time, a Photos
    /// asset's creation time (the house dates the stored file with it).
    public let mtimeMs: Int64?
    public let isVideo: Bool
    /// The uniform type PhotoKit gives the resource (ProRAW is
    /// `com.adobe.raw-image`).
    public let uti: String?
    /// Photos stills: edited right now (`hasAdjustments`). Nil where a source
    /// has no edits (folders, videos).
    public let edited: Bool?
    /// Photos: changed since the last full look (or there was none), so its
    /// edit is looked at again.
    public let changed: Bool

    public init(id: String, path: String, size: Int64? = nil, mtimeMs: Int64? = nil, isVideo: Bool = false,
                uti: String? = nil, edited: Bool? = nil, changed: Bool = true) {
        self.id = id
        self.path = path
        self.size = size
        self.mtimeMs = mtimeMs
        self.isVideo = isVideo
        self.uti = uti
        self.edited = edited
        self.changed = changed
    }
}

/// A file a source wrote (or opened) for the engine, and how to let go of it.
public struct PhoneBackupExport: Sendable {
    public let url: URL
    /// The resource's uniform type, when the source knows it.
    public let uti: String?
    private let once: ReleaseOnce

    public init(url: URL, uti: String? = nil, release: @escaping @Sendable () -> Void = {}) {
        self.url = url
        self.uti = uti
        self.once = ReleaseOnce(release)
    }

    /// Let go of the file. Safe to call more than once: only the first does
    /// anything.
    public func release() { once.run() }
}

final class ReleaseOnce: @unchecked Sendable {
    private let lock = NSLock()
    private var action: (@Sendable () -> Void)?

    init(_ action: @escaping @Sendable () -> Void) { self.action = action }

    func run() {
        let todo: (@Sendable () -> Void)? = lock.withLock {
            let a = action
            action = nil
            return a
        }
        todo?()
    }
}

/// What a source holds now.
public struct PhoneBackupScan: Sendable {
    public let items: [PhoneBackupItem]
    /// The Photos library's change token to keep once this run has looked
    /// at everything (nil: nothing to keep).
    public let changeToken: Data?

    public init(items: [PhoneBackupItem], changeToken: Data? = nil) {
        self.items = items
        self.changeToken = changeToken
    }
}

/// A folder this phone backs up: the Photos library, or a picked folder.
public protocol PhoneBackupSource: Sendable {
    /// The stable key sent to `POST /folders` (`ios-photos`).
    var key: String { get }
    /// The folder's name on the house.
    var label: String { get }
    var fromPhotoLibrary: Bool { get }
    /// Everything it holds, oldest first. `assigned` is the path each known
    /// item already has (keep it); `taken` every path the folder uses, lower
    /// case (a new item takes none of them). `changeToken` is the Photos
    /// library's token from the last full run.
    func scan(assigned: [String: String], taken: Set<String>, changeToken: Data?) async throws -> PhoneBackupScan
    /// The item's bytes as a file.
    func export(_ item: PhoneBackupItem) async throws -> PhoneBackupExport
    /// The fingerprint of the item's current edit (the SHA-256 of its edit
    /// recipe), nil when it isn't edited now.
    func editFingerprint(_ item: PhoneBackupItem) async throws -> String?
    /// The item's current edit (`.fullSizePhoto`) as a file.
    func exportEdit(_ item: PhoneBackupItem) async throws -> PhoneBackupExport
    /// Whatever the source left on disk.
    func cleanUp()
}

public extension PhoneBackupSource {
    func editFingerprint(_ item: PhoneBackupItem) async throws -> String? { nil }
    func exportEdit(_ item: PhoneBackupItem) async throws -> PhoneBackupExport {
        throw PhoneBackupRefusal(status: 0, code: "unreadable")
    }
    func cleanUp() {}
}

/// Makes the JPEG: ImageIO in the app, a counter in the tests.
public protocol PhoneBackupConverting: Sendable {
    func convert(_ source: URL, plan: PhoneBackupRules.CopyPlan, to destination: URL) throws
}

public struct PhoneBackupImageIOConverter: PhoneBackupConverting {
    public init() {}
    public func convert(_ source: URL, plan: PhoneBackupRules.CopyPlan, to destination: URL) throws {
        try PhoneBackupJpeg.makeCopy(of: source, plan: plan, to: destination)
    }
}

/// One file left out, and why (the house's `detail` as written).
public struct PhoneBackupSkipped: Codable, Equatable, Sendable {
    public let path: String
    public let code: String
    public let detail: String

    public init(path: String, code: String, detail: String) {
        self.path = path
        self.code = code
        self.detail = detail
    }
}

public struct PhoneBackupSummary: Codable, Equatable, Sendable {
    public var uploaded = 0
    public var alreadyThere = 0
    public var copies = 0
    public var edits = 0
    public var editsRemoved = 0
    public var skipped: [PhoneBackupSkipped] = []
    /// Copies given up on, over the whole ledger.
    public var copyFailures = 0
    public var bytesSent: Int64 = 0
    public var usedBytes: Int64?
    public var limitBytes: Int64?

    public init() {}
}

public enum PhoneBackupEvent: Equatable, Sendable {
    case checking
    case reading
    case status(PhoneBackupStatus)
    case progress(done: Int, total: Int)
    case working(name: String, converting: Bool)
    case waiting(ms: Int64)
    case voicePause
    case used(Int64, limit: Int64?)
}

public enum PhoneBackupOutcome: Equatable, Sendable {
    case finished(PhoneBackupSummary)
    /// `limit_reached`, `house_full`, `no_pictures_folder`: `detail` exactly.
    case stopped(code: String, detail: String, PhoneBackupSummary)
    /// `no_owner`, `shared_screen`, `not_paired`, …: why this phone can't.
    case notAllowed(code: String, detail: String)
    /// Away, or nothing answered.
    case pausedUntilHome(detail: String?, PhoneBackupSummary)
    case roomMode
    /// Stopped by the person, or the system took the time back.
    case cancelled(PhoneBackupSummary)
    case failed(detail: String, PhoneBackupSummary)

    public var summary: PhoneBackupSummary? {
        switch self {
        case .finished(let s), .stopped(_, _, let s), .pausedUntilHome(_, let s), .cancelled(let s), .failed(_, let s):
            return s
        case .notAllowed, .roomMode:
            return nil
        }
    }
}

/// At most `limit` holders at once.
actor PhoneBackupGate {
    /// The one JPEG conversion this app makes at a time, process-wide: a
    /// backup run's copies and edits and a Files upload's (HEIC-ON-PHONE §3,
    /// "one conversion at a time"), so two never hold a decoded photo each.
    static let conversions = PhoneBackupGate(1)

    private let limit: Int
    private var used = 0
    private var waiting: [CheckedContinuation<Void, Never>] = []

    init(_ limit: Int) { self.limit = max(1, limit) }

    func acquire() async {
        if used < limit { used += 1; return }
        await withCheckedContinuation { waiting.append($0) }
    }

    func release() {
        if waiting.isEmpty { used = max(0, used - 1) } else { waiting.removeFirst().resume() }
    }
}

public actor PhoneBackupEngine {

    public struct Hooks: Sendable {
        public var sleep: @Sendable (Int64) async throws -> Void
        /// A voice turn is going on (room mode's): conversions wait.
        public var voiceTurn: @Sendable () -> Bool
        /// The phone became a room: the run ends.
        public var roomMode: @Sendable () -> Bool
        public var report: @Sendable (PhoneBackupEvent) -> Void
        /// How many waits one request may take before the run gives up.
        public var maxWaits: Int
        /// Read files kept on disk while their `/check` batch fills.
        public var keptBytesBudget: Int64
        /// JPEG copies on disk at once (HEIC-ON-PHONE: at most 2).
        public var tempSlots: Int
        /// The most files one run asks the house about; at the limit the run
        /// stops (R8-IOS-BACKUP-A-1) and the next one goes on.
        public var maxFilesChecked: Int
        /// The time now, in ms since 1970 (a confirmation's age).
        public var nowMs: @Sendable () -> Int64

        public init(
            sleep: @escaping @Sendable (Int64) async throws -> Void = { try await Task.sleep(nanoseconds: UInt64(max(0, $0)) * 1_000_000) },
            voiceTurn: @escaping @Sendable () -> Bool = { false },
            roomMode: @escaping @Sendable () -> Bool = { false },
            report: @escaping @Sendable (PhoneBackupEvent) -> Void = { _ in },
            maxWaits: Int = 20,
            keptBytesBudget: Int64 = 512 * 1024 * 1024,
            tempSlots: Int = 2,
            maxFilesChecked: Int = PhoneBackupRules.maxFilesPerRun,
            nowMs: @escaping @Sendable () -> Int64 = { Int64(Date().timeIntervalSince1970 * 1000) }
        ) {
            self.nowMs = nowMs
            self.sleep = sleep
            self.voiceTurn = voiceTurn
            self.roomMode = roomMode
            self.report = report
            self.maxWaits = maxWaits
            self.keptBytesBudget = keptBytesBudget
            self.tempSlots = tempSlots
            self.maxFilesChecked = max(1, maxFilesChecked)
        }
    }

    let house: any PhoneBackupHouse
    let ledgerFor: @Sendable (PhoneBackupStatus) -> any PhoneBackupLedgerStore
    let converter: any PhoneBackupConverting
    let hooks: Hooks
    /// Where JPEG copies are written (tests pass their own folder).
    let tempFile: @Sendable () throws -> URL

    public init(
        house: any PhoneBackupHouse,
        ledgerFor: @escaping @Sendable (PhoneBackupStatus) -> any PhoneBackupLedgerStore,
        converter: any PhoneBackupConverting = PhoneBackupImageIOConverter(),
        hooks: Hooks = Hooks(),
        tempFile: @escaping @Sendable () throws -> URL = { try PhoneBackupJpeg.newTempFile() }
    ) {
        self.house = house
        self.ledgerFor = ledgerFor
        self.converter = converter
        self.hooks = hooks
        self.tempFile = tempFile
    }

    // MARK: - run state

    private(set) var ledger = PhoneBackupLedger()
    private var store: (any PhoneBackupLedgerStore)?
    private var summary = PhoneBackupSummary()
    private var done = 0
    private var total = 0
    private var maxCheck = PhoneBackupRules.maxCheckFiles
    private var openLimit = PhoneBackupRules.maxOpenUploads
    private var chunk = PhoneBackupRules.phoneChunkBytes
    private var checkedFiles = 0
    private var inFlight: Set<String> = []
    private var cancelledStale = false
    private var unsaved = 0
    private let convertGate = PhoneBackupGate.conversions
    private var tempGate = PhoneBackupGate(2)

    /// How a run ends early, inside the engine.
    enum End: Error {
        case stop(String, String)
        case paused(String?)
        case notAllowed(String, String)
        case room
        case cancelled
        case failed(String)
    }

    /// The whole run. Never throws: every ending is an outcome.
    public func run(sources: [any PhoneBackupSource]) async -> PhoneBackupOutcome {
        summary = PhoneBackupSummary()
        done = 0
        total = 0
        inFlight = []
        checkedFiles = 0
        cancelledStale = false
        tempGate = PhoneBackupGate(hooks.tempSlots)
        defer { for s in sources { s.cleanUp() } }
        do {
            try going()
            hooks.report(.checking)
            let house = self.house
            // R8-IOS-BACKUP-A-4: only a house that proved its pinned key.
            if let why = await house.unprovedLine() {
                throw End.notAllowed("house_not_proved", why)
            }
            let status = try await ask { try await house.status() }
            hooks.report(.status(status))
            summary.usedBytes = status.usedBytes
            summary.limitBytes = status.limitBytes
            if status.limitReached == true {
                throw End.stop("limit_reached", status.limitMessage ?? PhoneBackupStrings.stoppedFallback("limit_reached"))
            }
            maxCheck = max(1, min(PhoneBackupRules.maxCheckFiles, status.rules?.maxCheckFiles ?? PhoneBackupRules.maxCheckFiles))
            openLimit = PhoneBackupRules.openUploads(houseMax: status.rules?.maxOpenUploads)
            chunk = PhoneBackupRules.chunkBytes(houseMax: status.rules?.chunkMaxBytes)
            let store = ledgerFor(status)
            self.store = store
            ledger = PhoneBackupLedger.decoded(store.load())
            // R8F-IOS-BACKUP-CONFIRM-1: the house's word is kept to the
            // identity it proved; another house at this address has none.
            ledger.bind(houseTag: await house.identityTag())
            PhoneBackupJpeg.clearTemp()

            var folderIDs: [Int] = []
            for source in sources {
                let key = source.key, label = source.label
                folderIDs.append(try await ask { try await house.addFolder(key: key, label: label) }.id)
            }

            hooks.report(.reading)
            var plans: [[Work]] = []
            var tokens: [Data?] = []
            for source in sources {
                try going()
                let scan: PhoneBackupScan
                do {
                    scan = try await source.scan(
                        assigned: ledger.assigned(source.key), taken: ledger.taken(source.key),
                        changeToken: source.fromPhotoLibrary ? ledger.photoChangeToken : nil
                    )
                } catch let end as End {
                    throw end
                } catch {
                    throw End.failed(PhoneBackupStrings.failedFallback)
                }
                plans.append(scan.items.compactMap { work(for: $0, in: source) })
                // What the house said about a path or bytes that left the
                // plan (or a week ago) is not held on to.
                ledger.pruneConfirmations(source.key, nowMs: hooks.nowMs())
                tokens.append(scan.changeToken)
            }
            await cancelGoneUploads(sources: sources, folderIDs: folderIDs, plans: plans)
            total = plans.reduce(0) { $0 + $1.count }
            hooks.report(.progress(done: 0, total: total))

            for (i, source) in sources.enumerated() {
                try await process(source, folderID: folderIDs[i], plans[i])
            }
            // Every change up to the scan has been looked at: keep the token.
            for (i, source) in sources.enumerated() where source.fromPhotoLibrary {
                if let token = tokens[i] { ledger.photoChangeToken = token }
            }
            return finish(.finished(summary))
        } catch let end as End {
            switch end {
            case .stop(let code, let detail): return finish(.stopped(code: code, detail: detail, summary))
            case .notAllowed(let code, let detail): return finish(.notAllowed(code: code, detail: detail))
            case .paused(let detail): return finish(.pausedUntilHome(detail: detail, summary))
            case .room: return finish(.roomMode)
            case .cancelled: return finish(.cancelled(summary))
            case .failed(let detail): return finish(.failed(detail: detail, summary))
            }
        } catch is CancellationError {
            return finish(.cancelled(summary))
        } catch let refusal as PhoneBackupRefusal {
            // A refusal nothing above handles (`too_many_folders`, say): the
            // house's own words.
            return finish(.failed(detail: refusal.detail ?? PhoneBackupStrings.failedFallback, summary))
        } catch {
            return finish(.failed(detail: PhoneBackupStrings.failedFallback, summary))
        }
    }

    private func finish(_ outcome: PhoneBackupOutcome) -> PhoneBackupOutcome {
        summary.copyFailures = ledger.copyFailures
        save()
        PhoneBackupJpeg.clearTemp()
        switch outcome {
        case .finished: return .finished(summary)
        case .stopped(let c, let d, _): return .stopped(code: c, detail: d, summary)
        case .pausedUntilHome(let d, _): return .pausedUntilHome(detail: d, summary)
        case .cancelled: return .cancelled(summary)
        case .failed(let d, _): return .failed(detail: d, summary)
        case .notAllowed, .roomMode: return outcome
        }
    }

    // MARK: - what each item needs

    enum EditTodo: Equatable, Sendable { case none, look, remove }

    struct Work: Sendable {
        let item: PhoneBackupItem
        let original: Bool
        let copy: Bool
        let edit: EditTodo
    }

    /// Nil: nothing to do for this item.
    func work(for item: PhoneBackupItem, in source: any PhoneBackupSource) -> Work? {
        var entry = ledger.entry(source.key, item.id)
        if let e = entry, !source.fromPhotoLibrary, e.size != item.size || e.mtimeMs != item.mtimeMs {
            // The file changed on the phone: a new original at the same path
            // (the house keeps the earlier one beside it).
            ledger.folders[source.key]?[item.id] = nil
            entry = nil
        }
        // R8M-PHONES-3: a "sent" mark alone never skips a file. It is left
        // out of the plan only while the house's own word about these bytes
        // at this path is under a week old, from the identity proved now
        // (the ledger drops confirmations of any other identity).
        var original = true
        if let e = entry, e.sent,
           ledger.isConfirmed(source.key, path: e.path, sha256: e.sha256, nowMs: hooks.nowMs()) {
            original = false
        }
        let now = hooks.nowMs()
        let copy = ledger.needsWork(source.key, entry?.copy, nowMs: now)
        var edit = EditTodo.none
        if source.fromPhotoLibrary, !item.isVideo, let edited = item.edited {
            if edited {
                if entry?.edit == nil || item.changed || ledger.needsWork(source.key, entry?.edit, nowMs: now) { edit = .look }
            } else if entry?.edit?.sent == true {
                edit = .remove
            } else if entry?.edit != nil {
                ledger.update(source.key, item.id) { $0.edit = nil }
            }
        }
        guard original || copy || edit != .none else { return nil }
        return Work(item: item, original: original, copy: copy, edit: edit)
    }

    /// An item read and hashed (or known from the ledger), ready for `/check`.
    struct Prepared: Sendable {
        let work: Work
        let file: PhoneBackupFile
        let export: PhoneBackupExport?
    }

    struct Job: Sendable {
        let work: Work
        let prepared: Prepared?
        let upload: Bool
    }

    // MARK: - the folder

    func process(_ source: any PhoneBackupSource, folderID: Int, _ work: [Work]) async throws {
        var index = 0
        let house = self.house
        while index < work.count {
            try going()
            var batch: [Prepared] = []
            var later: [Job] = []
            var kept: Int64 = 0
            // R8-IOS-BACKUP-A-1: a run asks about at most `maxFilesChecked`
            // files, then stops with a plain line; what the house confirmed
            // is remembered, so the next run goes on past it.
            if checkedFiles >= hooks.maxFilesChecked {
                throw End.stop("too_many_files", PhoneBackupStrings.tooManyFiles(hooks.maxFilesChecked))
            }
            let room = min(maxCheck, hooks.maxFilesChecked - checkedFiles)
            var known: [Job] = []
            while index < work.count, batch.count < room, kept < hooks.keptBytesBudget {
                let w = work[index]
                index += 1
                guard w.original else {
                    later.append(Job(work: w, prepared: nil, upload: false))
                    continue
                }
                if let p = try await prepare(source, w) {
                    if p.export != nil { kept += p.file.size }
                    if ledger.isConfirmed(source.key, path: p.file.path, sha256: p.file.sha256, nowMs: hooks.nowMs()) {
                        // The house confirmed these very bytes at this path.
                        markOriginal(source, p.work.item, sent: true)
                        summary.alreadyThere += 1
                        known.append(Job(work: p.work, prepared: p, upload: false))
                    } else {
                        batch.append(p)
                    }
                }
            }
            checkedFiles += batch.count
            var jobs = later + known
            if !batch.isEmpty {
                let files = batch.map(\.file)
                let answer = try await ask { try await house.check(folderID: folderID, files: files) }
                for (i, p) in batch.enumerated() {
                    let line = i < answer.files.count && answer.files[i].path == p.file.path
                        ? answer.files[i]
                        : answer.files.first { $0.path == p.file.path }
                    switch line?.status {
                    case "have", "linked":
                        ledger.confirm(source.key, path: p.file.path, sha256: p.file.sha256, nowMs: hooks.nowMs())
                        markOriginal(source, p.work.item, sent: true)
                        summary.alreadyThere += 1
                        jobs.append(Job(work: p.work, prepared: p, upload: false))
                    case "upload":
                        ledger.unconfirm(source.key, path: p.file.path)
                        // R8M-PHONES-5: the house wants the original again, so
                        // its copy and edit are asked about and sent too.
                        ledger.reopenDerived(source.key, p.work.item.id)
                        let item = p.work.item
                        let editable = source.fromPhotoLibrary && !item.isVideo && item.edited == true
                        let w = Work(item: item, original: p.work.original, copy: true,
                                     edit: editable ? .look : p.work.edit)
                        jobs.append(Job(work: w, prepared: Prepared(work: w, file: p.file, export: p.export), upload: true))
                    default:
                        let code = line?.code ?? "refused"
                        if code == "limit_reached" {
                            // IOS-FIXES-3: the house's per-person limit ends
                            // the run, and says so; it isn't a skipped file.
                            for q in batch { q.export?.release() }
                            for j in jobs { j.prepared?.export?.release() }
                            throw End.stop(code, line?.detail ?? PhoneBackupStrings.spaceFull)
                        }
                        let detail = line?.detail ?? PhoneBackupStrings.skippedFallback
                        skip(p.file.path, code, detail)
                        markOriginal(source, p.work.item, sent: false, skipped: code)
                        p.export?.release()
                        step()
                    }
                }
                if let used = answer.usedBytes { summary.usedBytes = used; hooks.report(.used(used, limit: answer.limitBytes)) }
            }
            try await runJobs(source, folderID: folderID, jobs)
            save()
        }
    }

    /// Read and hash an item, or take what the ledger already knows. Nil:
    /// it couldn't be read (listed as skipped).
    func prepare(_ source: any PhoneBackupSource, _ w: Work) async throws -> Prepared? {
        let item = w.item
        if let e = ledger.entry(source.key, item.id) {
            // Known bytes: a Photos original never changes, and a folder file
            // whose size and time didn't move is the same file.
            return Prepared(work: w, file: PhoneBackupFile(path: e.path, size: e.size, mtimeMs: e.mtimeMs, sha256: e.sha256), export: nil)
        }
        hooks.report(.working(name: displayName(item.path), converting: false))
        let export: PhoneBackupExport
        do {
            export = try await source.export(item)
        } catch is CancellationError {
            throw End.cancelled
        } catch let end as End {
            throw end
        } catch {
            skip(item.path, "unreadable", PhoneBackupStrings.unreadable)
            step()
            return nil
        }
        let hashed: (hex: String, size: Int64)
        do {
            hashed = try await Self.hash(export.url)
        } catch {
            export.release()
            skip(item.path, "unreadable", PhoneBackupStrings.unreadable)
            step()
            return nil
        }
        let plan = item.isVideo
            ? PhoneBackupRules.CopyPlan.none
            : PhoneBackupRules.copyPlan(head: Self.head(export.url), uti: export.uti ?? item.uti,
                                        fromPhotoLibrary: source.fromPhotoLibrary)
        ledger.set(source.key, item.id, PhoneBackupLedger.Entry(
            path: item.path, size: hashed.size, mtimeMs: item.mtimeMs, sha256: hashed.hex,
            copy: plan == .none ? nil : PhoneBackupLedger.Part()
        ))
        changed()
        let file = PhoneBackupFile(path: item.path, size: hashed.size, mtimeMs: item.mtimeMs, sha256: hashed.hex)
        // The copy and edit decisions read the ledger, which now knows.
        let refreshed = Work(item: item, original: true, copy: plan != .none, edit: w.edit)
        return Prepared(work: refreshed, file: file, export: export)
    }

    func runJobs(_ source: any PhoneBackupSource, folderID: Int, _ jobs: [Job]) async throws {
        guard !jobs.isEmpty else { return }
        let limit = openLimit
        do {
            try await withThrowingTaskGroup(of: Void.self) { group in
                var running = 0
                for job in jobs {
                    if running >= limit {
                        try await group.next()
                        running -= 1
                    }
                    group.addTask { try await self.runJob(source, folderID: folderID, job) }
                    running += 1
                }
                try await group.waitForAll()
            }
        } catch {
            for job in jobs { job.prepared?.export?.release() }
            throw error
        }
    }

    /// One item: its original (when the house asked for it), then its copy,
    /// then its edit. Each later step needs the one before it on the house.
    func runJob(_ source: any PhoneBackupSource, folderID: Int, _ job: Job) async throws {
        var export = job.prepared?.export
        defer { export?.release() }
        let item = job.work.item
        if job.upload, let prepared = job.prepared {
            var file = prepared.file
            if export == nil {
                let fresh = try await exportVerified(source, item)
                guard let fresh else { step(); return }
                export = fresh.export
                file = fresh.file
            }
            guard let url = export?.url else { step(); return }
            hooks.report(.working(name: displayName(file.path), converting: false))
            if let refused = try await upload(folderID: folderID, file: file, from: url) {
                markOriginal(source, item, sent: false, skipped: refused)
                step()
                return
            }
            ledger.confirm(source.key, path: file.path, sha256: file.sha256, nowMs: hooks.nowMs())
            markOriginal(source, item, sent: true)
            summary.uploaded += 1
        }
        if ledger.entry(source.key, item.id)?.sent == true {
            if ledger.needsWork(source.key, ledger.entry(source.key, item.id)?.copy, nowMs: hooks.nowMs()),
               !(try await stillThere(source, folderID: folderID, item, copy: true)) {
                if export == nil {
                    export = try? await source.export(item)
                }
                if let export {
                    try await copy(source, folderID: folderID, item, from: export)
                }
            }
            switch job.work.edit {
            case .look: try await edit(source, folderID: folderID, item)
            case .remove: try await removeEdit(source, folderID: folderID, item)
            case .none: break
            }
        }
        step()
    }

    /// Read a known item again for an upload, and check it is still the
    /// bytes the house was told about (a changed one gets its new hash).
    func exportVerified(_ source: any PhoneBackupSource, _ item: PhoneBackupItem) async throws -> (export: PhoneBackupExport, file: PhoneBackupFile)? {
        let export: PhoneBackupExport
        do { export = try await source.export(item) } catch {
            skip(item.path, "unreadable", PhoneBackupStrings.unreadable)
            return nil
        }
        guard let hashed = try? await Self.hash(export.url) else {
            export.release()
            skip(item.path, "unreadable", PhoneBackupStrings.unreadable)
            return nil
        }
        ledger.update(source.key, item.id) { e in
            if e.sha256 != hashed.hex { e.sha256 = hashed.hex; e.size = hashed.size; e.state = "pending" }
        }
        let path = ledger.entry(source.key, item.id)?.path ?? item.path
        return (export, PhoneBackupFile(path: path, size: hashed.size, mtimeMs: item.mtimeMs, sha256: hashed.hex))
    }

    /// R8M-PHONES-5: a sent copy or edit whose confirmation is a week old is
    /// first asked about by the path and bytes the ledger holds, with no export
    /// and no conversion. True: the house has it (the word is refreshed), so
    /// nothing more is done. False: ask the long way (or it was never sent).
    func stillThere(_ source: any PhoneBackupSource, folderID: Int, _ item: PhoneBackupItem, copy: Bool) async throws -> Bool {
        guard let entry = ledger.entry(source.key, item.id),
              let part = copy ? entry.copy : entry.edit,
              part.sent, let path = part.path, let sha = part.sha256, let size = part.size else { return false }
        let house = self.house
        let file = PhoneBackupFile(path: path, size: size, mtimeMs: entry.mtimeMs, sha256: sha)
        checkedFiles += 1
        let answer = try await ask { try await house.check(folderID: folderID, files: [file]) }
        let line = answer.files.first { $0.path == path } ?? answer.files.first
        switch line?.status {
        case "have", "linked":
            ledger.confirm(source.key, path: path, sha256: sha, nowMs: hooks.nowMs())
            changed()
            return true
        default:
            return false
        }
    }

    // MARK: - the JPEG copy

    func copy(_ source: any PhoneBackupSource, folderID: Int, _ item: PhoneBackupItem, from export: PhoneBackupExport) async throws {
        guard let entry = ledger.entry(source.key, item.id) else { return }
        let original = export.url
        let plan = PhoneBackupRules.copyPlan(head: Self.head(original), uti: export.uti ?? item.uti,
                                             fromPhotoLibrary: source.fromPhotoLibrary)
        let usePlan = plan == .none ? PhoneBackupRules.CopyPlan.heic : plan
        await tempGate.acquire()
        let dest: URL
        do { dest = try tempFile() } catch { await tempGate.release(); return }
        defer { try? FileManager.default.removeItem(at: dest) }
        do {
            let made = try await convert(original, plan: usePlan, to: dest, name: entry.path)
            guard made else {
                ledger.update(source.key, item.id) { e in
                    let tries = (e.copy?.tries ?? 0) + 1
                    e.copy?.state = "failed:damaged"
                    e.copy?.tries = tries
                }
                changed()
                await tempGate.release()
                return
            }
            let path = entry.copy?.path ?? PhoneBackupRules.copyPath(for: entry.path, taken: ledger.taken(source.key))
            ledger.update(source.key, item.id) { $0.copy?.path = path }
            let sent = try await sendDerived(folderID: folderID, path: path, file: dest, mtimeMs: entry.mtimeMs, replaces: nil)
            ledger.update(source.key, item.id) { e in
                switch sent {
                case .sent(let sha, let size):
                    e.copy?.state = "sent"
                    e.copy?.sha256 = sha
                    e.copy?.size = size
                case .refused(let code):
                    e.copy?.state = "failed:\(code)"
                    e.copy?.tries = PhoneBackupLedger.maxTries
                }
            }
            if case .sent(let sha, _) = sent {
                summary.copies += 1
                ledger.confirm(source.key, path: path, sha256: sha, nowMs: hooks.nowMs())
            }
            changed()
            await tempGate.release()
        } catch {
            await tempGate.release()
            throw error
        }
    }

    /// Convert under the gate, one at a time, never during a voice turn.
    /// False: this phone couldn't (the file is damaged or unreadable).
    func convert(_ source: URL, plan: PhoneBackupRules.CopyPlan, to dest: URL, name: String) async throws -> Bool {
        try await waitWhileVoiceTurn()
        await convertGate.acquire()
        hooks.report(.working(name: displayName(name), converting: true))
        let converter = self.converter
        let result: Result<Void, any Error> = await Task.detached(priority: .utility) {
            Result { try converter.convert(source, plan: plan, to: dest) }
        }.value
        await convertGate.release()
        if case .failure = result { return false }
        return true
    }

    enum Derived: Equatable { case sent(String, Int64), refused(String) }

    /// Hash, `/check` and upload a file the phone made (a copy or an edit).
    func sendDerived(folderID: Int, path: String, file: URL, mtimeMs: Int64?, replaces: String?) async throws -> Derived {
        let hashed = try await Self.hash(file)
        let house = self.house
        var outgoing = PhoneBackupFile(path: path, size: hashed.size, mtimeMs: mtimeMs, sha256: hashed.hex,
                                       replacesSha256: replaces)
        let checked = outgoing
        checkedFiles += 1
        let answer = try await ask { try await house.check(folderID: folderID, files: [checked]) }
        let line = answer.files.first
        switch line?.status {
        case "have", "linked":
            return .sent(hashed.hex, hashed.size)
        case "upload":
            break
        default:
            if line?.code == "not_replaceable" {
                outgoing = outgoing.plain
            } else {
                let code = line?.code ?? "refused"
                skip(path, code, line?.detail ?? PhoneBackupStrings.skippedFallback)
                return .refused(code)
            }
        }
        hooks.report(.working(name: displayName(path), converting: false))
        if let refused = try await upload(folderID: folderID, file: outgoing, from: file) {
            return .refused(refused)
        }
        return .sent(hashed.hex, hashed.size)
    }

    // MARK: - edits (160-0025)

    func edit(_ source: any PhoneBackupSource, folderID: Int, _ item: PhoneBackupItem) async throws {
        guard let entry = ledger.entry(source.key, item.id), entry.sent else { return }
        let fingerprint: String?
        do { fingerprint = try await source.editFingerprint(item) } catch { return }
        guard let fingerprint else {
            // Reverted between the scan and now.
            if entry.edit?.sent == true { try await removeEdit(source, folderID: folderID, item) }
            return
        }
        if let old = entry.edit, old.fingerprint == fingerprint,
           !ledger.needsWork(source.key, old, nowMs: hooks.nowMs()) {
            // The same edit (a favourite, an album change): nothing to send.
            return
        }
        // R8M-PHONES-5: a sent edit whose confirmation aged out is asked about
        // by its stored path and bytes first; nothing is exported for that.
        if entry.edit?.fingerprint == fingerprint,
           try await stillThere(source, folderID: folderID, item, copy: false) { return }
        let export: PhoneBackupExport
        do { export = try await source.exportEdit(item) } catch { return }
        defer { export.release() }
        await tempGate.acquire()
        do {
            var file = export.url
            var ext = "jpg"
            var dest: URL?
            defer { if let dest { try? FileManager.default.removeItem(at: dest) } }
            // The edit is one JPEG: a JPEG goes as it is, anything else
            // (newer iPhones render edits of HEIC photos as HEIC) gets the
            // copy's rules. If this phone can't convert it, it goes as it is,
            // with its own extension, so an edit is never lost (as Android).
            let kind = ChatMorePicture.sniff(Self.head(export.url).prefix(64))
            if kind != .jpeg {
                let out = try tempFile()
                dest = out
                if try await convert(export.url, plan: .heic, to: out, name: entry.path) {
                    file = out
                } else {
                    ext = Self.ownExtension(kind, url: export.url)
                }
            }
            let old = entry.edit
            var taken = ledger.taken(source.key)
            if let p = old?.path { taken.remove(p.lowercased()) }
            var path = PhoneBackupRules.editPath(for: entry.path, copy: entry.copy?.path, taken: taken)
            if ext != "jpg" { path = String(path.dropLast(3)) + ext }
            if let p = old?.path, p.lowercased() == path.lowercased() { path = p }
            // Replace only the phone's own edit at this very path.
            let replaces = old?.sent == true && old?.path == path ? old?.sha256 : nil
            let sent = try await sendDerived(folderID: folderID, path: path, file: file, mtimeMs: entry.mtimeMs,
                                             replaces: replaces)
            if case .sent = sent, let old, old.sent, let oldPath = old.path, oldPath != path, let oldSha = old.sha256 {
                // The edit moved name (a JPEG after an as-is one, or back):
                // the old one goes, as on a Revert.
                let house = self.house
                _ = try? await ask { try await house.remove(folderID: folderID, path: oldPath, sha256: oldSha) }
                ledger.unconfirm(source.key, path: oldPath)
            }
            ledger.update(source.key, item.id) { e in
                switch sent {
                case .sent(let sha, let size):
                    e.edit = PhoneBackupLedger.Part(path: path, sha256: sha, state: "sent", tries: 0, fingerprint: fingerprint, size: size)
                case .refused(let code):
                    if var kept = e.edit, kept.sent {
                        // The house keeps the earlier edit: remember it (a
                        // Revert still removes it), and don't try this one again.
                        kept.fingerprint = fingerprint
                        e.edit = kept
                    } else {
                        e.edit = PhoneBackupLedger.Part(path: path, state: "failed:\(code)", tries: PhoneBackupLedger.maxTries,
                                                        fingerprint: fingerprint)
                    }
                }
            }
            if case .sent(let sha, _) = sent {
                summary.edits += 1
                ledger.confirm(source.key, path: path, sha256: sha, nowMs: hooks.nowMs())
            }
            changed()
            await tempGate.release()
        } catch {
            await tempGate.release()
            throw error
        }
    }

    /// The extension an edit keeps when it goes as it is.
    static func ownExtension(_ kind: ChatMorePictureKind, url: URL) -> String {
        switch kind {
        case .heic: return "heic"
        case .heif: return "heif"
        case .png: return "png"
        case .gif: return "gif"
        case .webp: return "webp"
        case .tiff: return "tiff"
        case .avif: return "avif"
        default:
            let e = url.pathExtension.lowercased()
            return e.isEmpty ? "heic" : e
        }
    }

    /// What `/remove` may answer that means "nothing of this phone's is left
    /// to remove there", so the ledger forgets the edit without a word:
    /// `no_file` (gone already, or deleted in Files), `no_folder` (the folder
    /// isn't this phone's any more, so neither is anything in it), and
    /// `not_replaceable` (someone changed it on the house, which keeps it).
    /// Anything else leaves the entry for the next run to try again.
    static let removeForgets: Set<String> = ["no_file", "no_folder", "not_replaceable"]

    /// The person reverted: the house removes this phone's own edit (the
    /// owner chose remove). See ``removeForgets`` for the refusals that just
    /// clear the ledger's entry.
    func removeEdit(_ source: any PhoneBackupSource, folderID: Int, _ item: PhoneBackupItem) async throws {
        guard let old = ledger.entry(source.key, item.id)?.edit, old.sent,
              let path = old.path, let sha = old.sha256 else { return }
        let house = self.house
        do {
            let answer = try await ask { try await house.remove(folderID: folderID, path: path, sha256: sha) }
            if let used = answer.usedBytes { summary.usedBytes = used }
            summary.editsRemoved += 1
        } catch let r as PhoneBackupRefusal {
            guard Self.removeForgets.contains(r.code) else { return }
        }
        ledger.unconfirm(source.key, path: path)
        ledger.update(source.key, item.id) { $0.edit = nil }
        changed()
    }

    // MARK: - one upload

    /// Start (or resume) one file, send it from `received`, and finish it.
    /// Nil: saved. Otherwise the code the house refused this file with (it
    /// is listed as skipped).
    func upload(folderID: Int, file start: PhoneBackupFile, from url: URL) async throws -> String? {
        let house = self.house
        var file = start
        var restarts = 0
        // Answers for this file that were not what an honest house says
        // (R8F-BACKUP-OFFSET-1, and R8M-PHONES-4: a `not_replaceable` that
        // sends the file the plain way). Declared here, outside the restart
        // loop, so no restart gives the house a fresh budget.
        var irregular = 0
        while true {
            try going()
            let request = file
            let begun: PhoneBackupUploadAnswer
            do {
                begun = try await ask { try await house.begin(folderID: folderID, file: request) }
            } catch let r as PhoneBackupRefusal {
                switch PhoneBackupRules.action(for: r) {
                case .skip(let code, let detail):
                    skip(file.path, code, detail)
                    return code
                case .sendPlain:
                    // R8M-PHONES-4: the plain way is tried once. A house that
                    // says not_replaceable to a plain file is skipped, not looped on.
                    guard file.replacesSha256 != nil, irregular < Self.irregularLimit else {
                        skip(file.path, "not_replaceable", r.detail ?? PhoneBackupStrings.skippedFallback)
                        return "not_replaceable"
                    }
                    irregular += 1
                    file = file.plain
                    continue
                default:
                    throw End.failed(r.detail ?? PhoneBackupStrings.failedFallback)
                }
            }
            let id = begun.uploadId
            for stale in ledger.openUploads
            where stale.folderID == folderID && stale.path == file.path && stale.uploadID != id && !inFlight.contains(stale.uploadID) {
                try? await house.cancel(uploadID: stale.uploadID)
                ledger.closed(stale.uploadID)
            }
            inFlight.insert(id)
            ledger.opened(.init(uploadID: id, folderID: folderID, path: file.path, sha256: file.sha256))
            defer { inFlight.remove(id) }
            var received = begun.received
            guard Self.validOffset(received, size: file.size) else { return await refuseOffset(id, file) }
            let handle: FileHandle
            do { handle = try FileHandle(forReadingFrom: url) } catch {
                skip(file.path, "unreadable", PhoneBackupStrings.unreadable)
                return "unreadable"
            }
            defer { try? handle.close() }
            let size = file.size
            var restart = false
            sending: while true {
                while received < size {
                    try going()
                    let offset = received
                    let count = Int(min(chunk, size - offset))
                    let bytes: Data = try autoreleasepool {
                        try handle.seek(toOffset: UInt64(offset))
                        return try handle.read(upToCount: count) ?? Data()
                    }
                    guard !bytes.isEmpty else {
                        skip(file.path, "changed", PhoneBackupStrings.changedOnTheWay)
                        return "changed"
                    }
                    do {
                        let said = try await ask { try await house.put(uploadID: id, offset: offset, bytes: bytes) }.received
                        guard Self.validOffset(said, size: size) else { return await refuseOffset(id, file) }
                        guard Self.regular(sentAt: offset, bytes: bytes.count, answer: said, irregular: &irregular) else {
                            return await refuseOffset(id, file)
                        }
                        received = said
                    } catch let r as PhoneBackupRefusal {
                        switch PhoneBackupRules.action(for: r) {
                        case .resume(let from):
                            guard Self.validOffset(from, size: size) else { return await refuseOffset(id, file) }
                            guard Self.regular(sentAt: offset, bytes: bytes.count, answer: from, irregular: &irregular) else {
                                return await refuseOffset(id, file)
                            }
                            received = from
                        case .restartFile: restart = true; break sending
                        default: throw End.failed(r.detail ?? PhoneBackupStrings.failedFallback)
                        }
                    }
                }
                do {
                    let answer = try await ask { try await house.finish(uploadID: id) }
                    ledger.closed(id)
                    changed()
                    summary.bytesSent += size
                    if let used = answer.usedBytes {
                        summary.usedBytes = used
                        hooks.report(.used(used, limit: answer.limitBytes ?? summary.limitBytes))
                    }
                    return nil
                } catch let r as PhoneBackupRefusal {
                    switch PhoneBackupRules.action(for: r) {
                    case .resume(let from):
                        guard Self.validOffset(from, size: size) else { return await refuseOffset(id, file) }
                        // A finish that sends the phone back is never what
                        // an honest house does: it counts toward the limit.
                        irregular += 1
                        guard irregular < Self.irregularLimit else { return await refuseOffset(id, file) }
                        received = from
                        continue sending
                    case .restartFile:
                        if r.code == "hash_mismatch" { ledger.closed(id) }
                        restart = true
                        break sending
                    case .sendPlain:
                        // 160-0025: the edit on the house changed meanwhile.
                        // The upload stays; sent again without the replace,
                        // it takes the normal path (the older edit is kept).
                        // R8M-PHONES-4: once only, and it counts toward the
                        // file's budget; a plain file the house still won't
                        // replace is skipped.
                        guard file.replacesSha256 != nil, irregular < Self.irregularLimit else {
                            try? await house.cancel(uploadID: id)
                            ledger.closed(id)
                            changed()
                            skip(file.path, "not_replaceable", r.detail ?? PhoneBackupStrings.skippedFallback)
                            return "not_replaceable"
                        }
                        irregular += 1
                        file = file.plain
                        break sending
                    default:
                        throw End.failed(r.detail ?? PhoneBackupStrings.failedFallback)
                    }
                }
            }
            if restart {
                restarts += 1
                if restarts > 2 {
                    skip(file.path, "changed", PhoneBackupStrings.changedOnTheWay)
                    return "changed"
                }
            }
        }
    }

    /// An offset the house gives (`received`) must lie inside the file:
    /// anything else is a house this phone can't trust with this file.
    static func validOffset(_ offset: Int64, size: Int64) -> Bool { offset >= 0 && offset <= size }

    /// Irregular answers for one file before it is stopped. An honest house
    /// always answers exactly offset sent + bytes sent, so only real resumes
    /// count, and a few are allowed.
    static let irregularLimit = 8

    /// Record the house's answer to a chunk of `bytes` sent at `sent`. An
    /// answer that isn't exactly `sent + bytes` counts; the count never
    /// resets. False once `irregularLimit` have been counted.
    static func regular(sentAt sent: Int64, bytes: Int, answer: Int64, irregular: inout Int) -> Bool {
        if answer != sent + Int64(bytes) { irregular += 1 }
        return irregular < irregularLimit
    }

    /// The house gave an offset outside the file (R8-IOS-BACKUP-A-5): this
    /// file is skipped with a line, its upload given back, and the run goes on.
    func refuseOffset(_ uploadID: String, _ file: PhoneBackupFile) async -> String {
        try? await house.cancel(uploadID: uploadID)
        ledger.closed(uploadID)
        changed()
        skip(file.path, "bad_offset", PhoneBackupStrings.badOffset)
        return "bad_offset"
    }

    // MARK: - asking the house

    /// One request, with the run-wide refusals handled: waits for
    /// `slow_down` and `too_many_uploads`, ends the run for a stop, a gate or
    /// away. Anything else is the caller's.
    func ask<T: Sendable>(_ op: @Sendable () async throws -> T) async throws -> T {
        var waits = 0
        while true {
            try going()
            do {
                return try await op()
            } catch let r as PhoneBackupRefusal {
                switch PhoneBackupRules.action(for: r) {
                case .wait(let ms):
                    waits += 1
                    guard waits <= hooks.maxWaits else {
                        throw End.failed(r.detail ?? PhoneBackupStrings.failedFallback)
                    }
                    if r.code == "too_many_uploads", !cancelledStale {
                        cancelledStale = true
                        await cancelStaleUploads()
                    }
                    hooks.report(.waiting(ms: ms))
                    do { try await hooks.sleep(ms) } catch { throw End.cancelled }
                case .stop(let code, let detail):
                    throw End.stop(code, detail)
                case .notAllowed(let code, let detail):
                    throw End.notAllowed(code, detail)
                case .pausedUntilHome(let detail):
                    throw End.paused(detail)
                default:
                    throw r
                }
            } catch is CancellationError {
                throw End.cancelled
            }
        }
    }

    /// At the start of a run: an unfinished upload from an earlier run whose
    /// file is gone, changed, or in a folder no longer backed up is
    /// cancelled, so it doesn't hold one of the house's four places for a
    /// week. One still wanted (the same path and bytes) is resumed instead.
    func cancelGoneUploads(sources: [any PhoneBackupSource], folderIDs: [Int], plans: [[Work]]) async {
        var wanted: [Int: Set<String>] = [:]
        var bytes: [Int: [String: String]] = [:]
        for (i, source) in sources.enumerated() {
            let id = folderIDs[i]
            var paths = Set<String>()
            var shas: [String: String] = [:]
            for w in plans[i] {
                paths.insert(w.item.path.lowercased())
                if let e = ledger.entry(source.key, w.item.id) {
                    shas[e.path.lowercased()] = e.sha256
                    if let p = e.copy?.path { paths.insert(p.lowercased()) }
                    if let p = e.edit?.path { paths.insert(p.lowercased()) }
                }
            }
            wanted[id] = paths
            bytes[id] = shas
        }
        let gone = ledger.openUploads.filter { open in
            guard let paths = wanted[open.folderID], paths.contains(open.path.lowercased()) else { return true }
            if let sha = bytes[open.folderID]?[open.path.lowercased()], sha != open.sha256 { return true }
            return false
        }
        for upload in gone {
            try? await house.cancel(uploadID: upload.uploadID)
            ledger.closed(upload.uploadID)
        }
        if !gone.isEmpty { changed() }
    }

    /// Uploads an earlier run opened and never finished hold the house's
    /// four places: give them back.
    func cancelStaleUploads() async {
        let stale = ledger.openUploads.filter { !inFlight.contains($0.uploadID) }
        for upload in stale {
            try? await house.cancel(uploadID: upload.uploadID)
            ledger.closed(upload.uploadID)
        }
        if !stale.isEmpty { changed() }
    }

    func going() throws {
        if Task.isCancelled { throw End.cancelled }
        if hooks.roomMode() { throw End.room }
    }

    func waitWhileVoiceTurn() async throws {
        var told = false
        while hooks.voiceTurn() {
            try going()
            if !told { hooks.report(.voicePause); told = true }
            do { try await hooks.sleep(500) } catch { throw End.cancelled }
        }
    }

    // MARK: - bookkeeping

    func markOriginal(_ source: any PhoneBackupSource, _ item: PhoneBackupItem, sent: Bool, skipped: String? = nil) {
        ledger.update(source.key, item.id) { e in
            e.state = sent ? "sent" : "skipped:\(skipped ?? "refused")"
        }
        changed()
    }

    func skip(_ path: String, _ code: String, _ detail: String) {
        summary.skipped.append(PhoneBackupSkipped(path: path, code: code, detail: detail))
    }

    func step() {
        done += 1
        hooks.report(.progress(done: min(done, total), total: total))
    }

    func changed() {
        unsaved += 1
        if unsaved >= 20 { save() }
    }

    func save() {
        guard let store else { return }
        store.save(ledger.encoded())
        unsaved = 0
    }

    func displayName(_ path: String) -> String { PhoneBackupRules.lastSegment(path) }

    static func hash(_ url: URL) async throws -> (hex: String, size: Int64) {
        try await Task.detached(priority: .utility) { try PhoneBackupRules.sha256(ofFile: url) }.value
    }

    /// The first 64 KB: enough to sniff and to find a DNG's version tag.
    static func head(_ url: URL) -> Data {
        guard let handle = try? FileHandle(forReadingFrom: url) else { return Data() }
        defer { try? handle.close() }
        return (try? handle.read(upToCount: 65_536)) ?? Data()
    }
}
