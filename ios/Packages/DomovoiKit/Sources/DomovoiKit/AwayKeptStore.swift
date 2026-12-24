import CryptoKit
import Foundation
import Synchronization

/*
 * Away chat messages that haven't reached the house, kept on the phone so
 * that an app the system kills does not lose them. A port of Android's
 * `away/AwayKeptStore.kt` (#165, #177, #202, #212); the design note is
 * `design-notes/stories/phone-outbox-persist.md`.
 *
 *  - Sealed (AES-256-GCM, ``AwayKeptSealer``) under a Keychain key of its own
 *    in the away keys' class (`WhenUnlockedThisDeviceOnly`), in a folder of
 *    the app's own Application Support that is excluded from every backup,
 *    with file protection `complete` on every file that holds words.
 *  - Keyed by house (the server's normalised address) and chat (nil: a chat
 *    not made yet). Another house's chat never sees them.
 *  - NOTHING HERE SENDS. A kept message is only shown; the person taps "Send
 *    now", and it goes with the client id it was first given, so the house
 *    still stores it once (its memory of client ids lasts 24 hours).
 *  - Each message names the house's pinned identity it was written for, and
 *    is shown or sent only while the pin for that address is still it.
 *  - Keychain and disk work runs on one ordered background queue
 *    (``submit(_:)``), never the main thread.
 *  - The words of a new message are first written ahead (``writeAhead``,
 *    on its own small queue so the main queue's work can't hold it up).
 *  - Wiped when the house is gone for away chat (``forget(_:)``, called from
 *    the places listed in the story's report) and when the phone stops being
 *    the person's ("not me", ``forgetAll()``).
 *  - Bounded and expiring (the constants below). Never logged: the one `log`
 *    hook is given fixed words and an error's type name, never a message,
 *    a title, an id or an address.
 */

/// One message waiting on the phone. Its description never says what it says.
public struct KeptMessage: Codable, Equatable, Sendable, CustomStringConvertible, CustomDebugStringConvertible {
    public var house: String
    public var clientId: String
    public var text: String
    /// Milliseconds since 1970.
    public var queuedAt: Int64
    /// The house's thread; nil for a chat not made yet.
    public var chatId: Int64?
    /// The chat's name, for the list's "not sent" line.
    public var chatTitle: String?
    /// A picture is kept beside the index.
    public var picture: Bool
    /// It had a picture that didn't fit: only the words are kept.
    public var pictureDropped: Bool
    /// When a try first started writing it to the house (it may be there).
    public var writtenAt: Int64?
    /// False once the house said it can never take it as it is.
    public var retryable: Bool
    /// The fingerprint of the house's pinned identity when it was kept.
    public var pin: String?
    /// The SHA-256 (hex) of the kept picture: checked when it is shown, so a
    /// picture file swapped for another is never drawn.
    public var pictureSha: String?

    public init(
        house: String, clientId: String, text: String, queuedAt: Int64, chatId: Int64? = nil,
        chatTitle: String? = nil, picture: Bool = false, pictureDropped: Bool = false,
        writtenAt: Int64? = nil, retryable: Bool = true, pin: String? = nil, pictureSha: String? = nil
    ) {
        self.house = house
        self.clientId = clientId
        self.text = text
        self.queuedAt = queuedAt
        self.chatId = chatId
        self.chatTitle = chatTitle
        self.picture = picture
        self.pictureDropped = pictureDropped
        self.writtenAt = writtenAt
        self.retryable = retryable
        self.pin = pin
        self.pictureSha = pictureSha
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        house = try c.decode(String.self, forKey: .house)
        clientId = try c.decode(String.self, forKey: .clientId)
        text = try c.decode(String.self, forKey: .text)
        queuedAt = try c.decode(Int64.self, forKey: .queuedAt)
        chatId = try c.decodeIfPresent(Int64.self, forKey: .chatId)
        chatTitle = try c.decodeIfPresent(String.self, forKey: .chatTitle)
        picture = try c.decodeIfPresent(Bool.self, forKey: .picture) ?? false
        pictureDropped = try c.decodeIfPresent(Bool.self, forKey: .pictureDropped) ?? false
        writtenAt = try c.decodeIfPresent(Int64.self, forKey: .writtenAt)
        retryable = try c.decodeIfPresent(Bool.self, forKey: .retryable) ?? true
        pin = try c.decodeIfPresent(String.self, forKey: .pin)
        pictureSha = try c.decodeIfPresent(String.self, forKey: .pictureSha)
    }

    public var description: String { "KeptMessage(…)" }
    public var debugDescription: String { "KeptMessage(…)" }
}

/// How ``AwayKeptStore/keep(_:jpeg:wipesSeen:)`` ended.
public enum AwayKeepResult: Equatable, Sendable {
    /// In the index (with its picture, or the words only: see ``AwayKept``).
    case kept(pictureKept: Bool)
    /// Not kept: too long, no pin, or no key/disk (the person is told).
    case failed
    /// Not kept because the phone already holds the most it keeps. Nothing
    /// old was thrown out.
    case full
    /// The house was wiped since the conversation opened: not kept, not sent.
    case wiped
}

public final class AwayKeptStore: @unchecked Sendable {
    // @unchecked: every mutable thing is behind `lock`, `markerLock` or
    // `wipeBox`.

    // MARK: bounds

    /// A week: covers a trip or a house that is down for days, without
    /// leaving what someone said on a phone for good.
    public static let keepDays: Int64 = 7
    public static let keepMs: Int64 = keepDays * 24 * 60 * 60 * 1000
    /// The house remembers a client id this long (`SEND_KEEP_HOURS`, 24),
    /// less an hour's margin.
    public static let dedupSafeMs: Int64 = 23 * 60 * 60 * 1000
    /// All houses together.
    public static let maxMessages = 50
    /// One message: the wire's 32,000 characters, as UTF-16 units (two a
    /// character at most).
    public static let maxTextUnits = 2 * AwayWire.maxText
    /// All the words kept, so the index stays quick to rewrite.
    public static let maxTotalTextUnits = 256_000
    /// The chat's name is the house's: only a list line's worth is kept.
    public static let maxTitle = 120
    /// Pictures are 1 MiB at most each.
    public static let maxPictures = 5
    static let clockSlackMs: Int64 = 60 * 60 * 1000

    static let indexName = "index"
    static let wipePrefix = "wipe-"
    static let gonePrefix = "gone-"
    static let aheadPrefix = "ahead-"
    static let freshPrefix = "fresh-"
    static let picPrefix = "pic-"
    static let seenName = "seen"
    /// How much later than the file the high-water mark is before it is written again.
    static let seenStepMs: Int64 = 10 * 60 * 1000
    /// The most the latest time seen may lead the clock: half the keeping time.
    static let seenLeadCapMs: Int64 = keepMs / 2
    static let hashChars = 64
    static let folderName = "away-outbox"
    /// The salt's own Keychain service, in the class of the markers
    /// (`AfterFirstUnlock`): a wipe made in the background of a locked phone
    /// still can name its files.
    static let saltService = "org.codersfarm.domovoi.away-outbox-salt"
    static let saltAccount = "name-salt"

    // MARK: state

    private let dir: URL
    private let sealer: any AwayKeptSealer
    private let clock: @Sendable () -> Int64
    private let log: @Sendable (String) -> Void
    private let background: Bool
    /// Where the per-install salt of the file names is kept (see ``salt()``).
    private let saltItems: any KeychainItems
    /// The salt once known: never held across Keychain work.
    private let saltBox = Mutex<Data?>(nil)
    /// Held across the Keychain work that makes or reads the salt.
    private let saltMaking = NSLock()
    /// The latest time seen on the clock (the "seen" file): a clock set back
    /// is told by `now` being earlier than it. Under ``lock``.
    private var seenMs: Int64 = 0
    private var seenOnDisk: Int64 = 0
    private var seenLoaded = false
    /// How a file is made (a test spies on the attributes it is given).
    private let createFile: @Sendable (String, Data, [FileAttributeKey: Any]) -> Bool
    /// Messages the house has, or the person deleted, in this run: a
    /// write-ahead that lands late for one of them is not written.
    private let doneIds = Mutex<Set<String>>([])
    private let identityBox = Mutex<@Sendable (String) -> String?>({ _ in nil })

    /// Held across a whole read-modify-write (Android's `@Synchronized`).
    private let lock = NSRecursiveLock()
    private var cache: [KeptMessage]?
    private var dirty = false
    private var removed = Set<String>()
    private var applied = Set<String>()
    /// Held to make or delete a wipe marker, so that a marker just made is
    /// never deleted by a check made before it was. Only file calls under it.
    private let markerLock = NSLock()
    /// Markers of wipes not yet applied: nothing else deletes them
    /// (under ``markerLock``).
    private var pending = Set<String>()

    private struct Wipes {
        var perHouse: [String: Int] = [:]
        var all = 0
        var observers: [UUID: @Sendable () -> Void] = [:]
    }
    private let wipeBox = Mutex(Wipes())
    private let changeBox = Mutex<[UUID: @Sendable () -> Void]>([:])

    private let queue = DispatchQueue(label: "org.codersfarm.domovoi.away-outbox", qos: .utility)
    private let aheadQueue = DispatchQueue(label: "org.codersfarm.domovoi.away-outbox.ahead", qos: .userInitiated)

    private struct DataKey {
        let key: Data
        let wrapped: Data
    }
    private let dataKeyBox = Mutex<DataKey?>(nil)

    public init(
        dir: URL,
        sealer: any AwayKeptSealer,
        identity: @escaping @Sendable (String) -> String? = { _ in nil },
        clock: @escaping @Sendable () -> Int64 = { Int64(Date().timeIntervalSince1970 * 1000) },
        log: @escaping @Sendable (String) -> Void = { _ in },
        background: Bool = false,
        saltItems: any KeychainItems = InMemoryKeychain(),
        createFile: @escaping @Sendable (String, Data, [FileAttributeKey: Any]) -> Bool = {
            FileManager.default.createFile(atPath: $0, contents: $1, attributes: $2)
        }
    ) {
        self.saltItems = saltItems
        self.createFile = createFile
        self.dir = dir
        self.sealer = sealer
        self.clock = clock
        self.log = log
        self.background = background
        identityBox.withLock { $0 = identity }
    }

    /// The app's: `Application Support/away-outbox`, the Keychain sealer, the
    /// wipe's disk work on the queue.
    public static func forApp() -> AwayKeptStore {
        let support = (try? FileManager.default.url(
            for: .applicationSupportDirectory, in: .userDomainMask, appropriateFor: nil, create: true
        )) ?? FileManager.default.temporaryDirectory
        return AwayKeptStore(
            dir: support.appendingPathComponent(folderName, isDirectory: true),
            sealer: KeychainAwayKeptSealer.forApp(),
            background: true,
            saltItems: SystemKeychain(service: saltService)
        )
    }

    /// A store for a screen test or a container nobody sends from: its own
    /// temporary folder, a key in memory.
    public static func inMemory(clock: @escaping @Sendable () -> Int64 = { Int64(Date().timeIntervalSince1970 * 1000) }) -> AwayKeptStore {
        AwayKeptStore(
            dir: FileManager.default.temporaryDirectory
                .appendingPathComponent("away-outbox-\(UUID().uuidString)", isDirectory: true),
            sealer: KeychainAwayKeptSealer(items: InMemoryKeychain()),
            clock: clock
        )
    }

    /// How the pinned identity of a server address is found (the container
    /// sets it once it has its pins).
    public func setIdentity(_ f: @escaping @Sendable (String) -> String?) {
        identityBox.withLock { $0 = f }
    }

    /// The pinned identity of `house` as it is now.
    public func identityOf(_ house: String) -> String? {
        let f = identityBox.withLock { $0 }
        return f(ServerCredentials.normalize(house))
    }

    // MARK: the queue

    /// Run `block` on the store's ordered queue. It runs even if nobody
    /// waits for it; the job's `value` is its result.
    @discardableResult
    public func submit<T: Sendable>(_ block: @escaping @Sendable (AwayKeptStore) -> T) -> AwayJob<T> {
        let job = AwayJob<T>()
        queue.async { job.finish(block(self)) }
        return job
    }

    /// Run `block` on the write-ahead queue (never behind slow store work).
    @discardableResult
    func submitAhead<T: Sendable>(_ block: @escaping @Sendable (AwayKeptStore) -> T) -> AwayJob<T> {
        let job = AwayJob<T>()
        aheadQueue.async { job.finish(block(self)) }
        return job
    }

    /// Told after every change to the index (carries nothing).
    public func observeChanges(_ f: @escaping @Sendable () -> Void) -> UUID {
        let id = UUID()
        changeBox.withLock { $0[id] = f }
        return id
    }

    public func stopObservingChanges(_ id: UUID) { changeBox.withLock { $0[id] = nil } }

    /// Told at once by every wipe (an open conversation looks again).
    public func observeWipes(_ f: @escaping @Sendable () -> Void) -> UUID {
        let id = UUID()
        wipeBox.withLock { $0.observers[id] = f }
        return id
    }

    public func stopObservingWipes(_ id: UUID) { wipeBox.withLock { $0.observers[id] = nil } }

    private func changed() {
        let all = changeBox.withLock { Array($0.values) }
        for f in all { f() }
    }

    // MARK: write-ahead

    /// Make the data key ``writeAhead`` uses (a Keychain call: on the queue).
    public func prepareWriteAhead() {
        _ = salt()   // the write-ahead queue only ever uses the cached one
        if dataKeyBox.withLock({ $0 != nil }) { return }
        var bytes = [UInt8](repeating: 0, count: 32)
        guard SecRandomCopyBytes(kSecRandomDefault, 32, &bytes) == errSecSuccess else { return }
        let key = Data(bytes)
        do {
            let wrapped = try sealer.seal(key, context: Self.aheadKeyContext)
            dataKeyBox.withLock { if $0 == nil { $0 = DataKey(key: key, wrapped: wrapped) } }
        } catch {
            log("away outbox: no write-ahead key (\(type(of: error)))")
        }
    }

    /// Put a NEW message's words on disk now, before ``keep`` runs on the
    /// queue: no lock the queue holds during Keychain work and no Keychain
    /// call. ``keep`` drops the file once the message is in the index; if
    /// the app is killed first, the next read takes it from here. A picture
    /// is not written ahead. False when nothing was written (no data key
    /// yet, a wipe, too long): the queued ``keep`` is then the only save.
    @discardableResult
    public func writeAhead(_ m: KeptMessage, hadPicture: Bool, wipesSeen: Int) -> Bool {
        guard let data = dataKeyBox.withLock({ $0 }) else { return false }
        guard Self.idOK(m.clientId), !Self.isBlank(m.text), m.text.utf16.count <= Self.maxTextUnits else { return false }
        let house = ServerCredentials.normalize(m.house)
        guard !house.isEmpty, let pin = identityOf(house) else { return false }
        // Late (it ran on its own queue): the house has it already, or it was deleted.
        guard !doneIds.withLock({ $0.contains(m.clientId) }) else { return false }
        var record = m
        record.house = house
        record.pin = pin
        record.chatTitle = m.chatTitle.map { String($0.prefix(Self.maxTitle)) }
        record.picture = false
        record.pictureDropped = hadPicture
        // The cached salt only: this queue never waits on the Keychain. Not
        // cached yet: the queued ``keep`` is the only save.
        guard let name = cachedHash(house).map({ Self.aheadPrefix + $0 + "-" + m.clientId }) else { return false }
        return markerLock.withLock {
            guard wipes(house) == wipesSeen else { return false }
            guard !exists(goneName(m.clientId)) else { return false }
            do {
                ensureDir()
                // Says no try has written it to the house (``load``).
                if m.writtenAt == nil { makeMarker(freshName(m.clientId)) }
                let plain = try JSONEncoder().encode(record)
                let box = try AES.GCM.seal(
                    plain, using: SymmetricKey(data: data.key), authenticating: Self.aheadAAD(name)
                )
                var bytes = Data()
                var size = UInt32(data.wrapped.count).bigEndian
                withUnsafeBytes(of: &size) { bytes.append(contentsOf: $0) }
                bytes.append(data.wrapped)
                guard let combined = box.combined else { throw CocoaError(.fileWriteUnknown) }
                bytes.append(combined)
                try writeFile(bytes, to: name, sync: false)
                return true
            } catch {
                log("away outbox: could not write ahead (\(type(of: error)))")
                return false
            }
        }
    }

    static let aheadKeyContext = "ahead-key"

    private static func aheadAAD(_ name: String) -> Data {
        KeychainAwayKeptSealer.aad + Data(name.utf8)
    }

    /// What was written ahead and never reached the index. A file that can't
    /// be opened just now stays for a later read; one that never can, goes.
    private func readAhead(have: [KeptMessage], markers: Set<String>) -> [KeptMessage] {
        var out = have
        var keys: [Data: Data] = [:]
        // Houses wiped and not finished: their files go unopened.
        let wiped = markers.filter { $0.hasPrefix(Self.wipePrefix) && $0 != Self.wipePrefix + "all" }
            .map { Self.aheadPrefix + String($0.dropFirst(Self.wipePrefix.count)) + "-" }
        for name in names() where name.hasPrefix(Self.aheadPrefix) && !name.hasSuffix(".tmp") {
            if wiped.contains(where: { name.hasPrefix($0) }) {
                remove(name)
                continue
            }
            do {
                let bytes = try Data(contentsOf: url(name))
                guard bytes.count > 4 else { throw AwayKeptSealError.unreadableForGood }
                let size = Int(bytes.prefix(4).reduce(UInt32(0)) { ($0 << 8) | UInt32($1) })
                guard size >= 1, size <= bytes.count - 4 else { throw AwayKeptSealError.unreadableForGood }
                let wrapped = bytes.subdata(in: 4..<(4 + size))
                let key: Data
                if let known = keys[wrapped] { key = known } else {
                    key = try sealer.open(wrapped, context: Self.aheadKeyContext)
                    keys[wrapped] = key
                }
                let box = try AES.GCM.SealedBox(combined: bytes.subdata(in: (4 + size)..<bytes.count))
                let plain = try AES.GCM.open(box, using: SymmetricKey(data: key), authenticating: Self.aheadAAD(name))
                let m = try JSONDecoder().decode(KeptMessage.self, from: plain)
                let wanted = Self.idOK(m.clientId) && name == hashOf(m.house).map({ Self.aheadPrefix + $0 + "-" + m.clientId })
                    && !isWiped(m.house, markers) && !exists(goneName(m.clientId))
                    && !out.contains(where: { $0.clientId == m.clientId }) && out.count < Self.maxMessages
                    && m.text.utf16.count <= Self.maxTextUnits
                    && out.reduce(0, { $0 + $1.text.utf16.count }) + m.text.utf16.count <= Self.maxTotalTextUnits
                if wanted { out.append(m) } else { remove(name) }
            } catch AwayKeptSealError.unavailable {
                log("away outbox: could not read one written ahead (unavailable)")
            } catch is AwayKeptSealError {
                remove(name)
            } catch is CryptoKitError {
                remove(name)
            } catch is DecodingError {
                remove(name)
            } catch {
                log("away outbox: could not read one written ahead (\(type(of: error)))")
            }
        }
        return out
    }

    /// The written-ahead files that now are in the index, or are done with.
    private func dropAhead(_ clientId: String) {
        for name in names() where Self.aheadId(name) == clientId { remove(name) }
    }

    /// The client id an `ahead-<hash>-<id>` file is for.
    static func aheadId(_ name: String) -> String? {
        guard name.hasPrefix(aheadPrefix), !name.hasSuffix(".tmp") else { return nil }
        let rest = name.dropFirst(aheadPrefix.count + hashChars + 1)
        return rest.isEmpty ? nil : String(rest)
    }

    // MARK: reading

    /// How often `house` was wiped in this process: a conversation that was
    /// open across a wipe keeps nothing of what it shows. Never blocks.
    public func wipes(_ house: String) -> Int {
        let clean = ServerCredentials.normalize(house)
        return wipeBox.withLock { ($0.perHouse[clean] ?? 0) + $0.all }
    }

    /// Drop what has expired (at app start, so it goes even if Chat is never
    /// opened again).
    public func purge() {
        _ = salt()   // warmed here, on the queue, so a wipe never waits for it
        lock.withLock { _ = read() }
    }

    public func forHouse(_ house: String) -> [KeptMessage] {
        let clean = ServerCredentials.normalize(house)
        return lock.withLock { (read() ?? []).filter { $0.house == clean } }
    }

    /// Whether the store could be read just now (false: a locked phone).
    public func readable() -> Bool { lock.withLock { read() != nil } }

    public func forChat(_ house: String, _ chatId: Int64?) -> [KeptMessage] {
        forHouse(house).filter { $0.chatId == chatId }
    }

    /// Everything kept for `house`, for one conversation: its messages and
    /// their pictures, read in one go (Keychain and disk work: on the queue).
    public func forChatWithPictures(_ house: String, _ chatId: Int64?) -> [(KeptMessage, Data?)] {
        forChat(house, chatId).map { ($0, $0.picture ? picture($0.clientId) : nil) }
    }

    /// The kept picture of `clientId`, if any (and readable).
    public func picture(_ clientId: String) -> Data? {
        guard Self.idOK(clientId) else { return nil }
        return lock.withLock {
            guard let record = (read() ?? []).first(where: { $0.clientId == clientId }), record.picture,
                  let sha = record.pictureSha,
                  let bytes = try? Data(contentsOf: url(Self.picPrefix + clientId)),
                  let jpeg = try? sealer.open(bytes, context: Self.picPrefix + clientId),
                  Self.sha256Hex(jpeg) == sha else { return nil }
            return jpeg
        }
    }

    public func pictureDropped(_ clientId: String) -> Bool {
        lock.withLock { (read() ?? []).contains { $0.clientId == clientId && $0.pictureDropped } }
    }

    // MARK: keeping

    /// Keep `m` (or update the one with its client id, keeping when it was
    /// first queued and written). Nothing old is ever thrown out to make
    /// room: a message that doesn't fit is not kept (``AwayKeepResult/full``).
    /// A picture that doesn't fit is left out and the words are kept. After a
    /// failure to read or write, a copy ``writeAhead`` made stays: it is the
    /// only one on disk.
    @discardableResult
    public func keep(_ m: KeptMessage, jpeg: Data? = nil, wipesSeen: Int? = nil) -> AwayKeepResult {
        guard Self.idOK(m.clientId), m.text.utf16.count <= Self.maxTextUnits else { return .failed }
        let house = ServerCredentials.normalize(m.house)
        guard !house.isEmpty else { return .failed }
        return lock.withLock {
            // Checked inside the lock: never a copy put back after a wipe.
            if let wipesSeen, wipes(house) != wipesSeen { return .wiped }
            // A message the person is told was not kept is not kept later
            // either: the written-ahead copy goes with every refusal.
            guard let pin = identityOf(house) else { dropAhead(m.clientId); return .failed }
            guard let now = read() else { dropAhead(m.clientId); return .failed }
            let old = now.first { $0.clientId == m.clientId }
            let others = now.filter { $0.clientId != m.clientId }
            if (old == nil && others.count >= Self.maxMessages)
                || others.reduce(0, { $0 + $1.text.utf16.count }) + m.text.utf16.count > Self.maxTotalTextUnits {
                // Said as not kept, so not brought back later either.
                dropAhead(m.clientId)
                return .full
            }
            var hasPicture = old?.picture == true
            var dropped = old?.pictureDropped == true
            var sha = old?.pictureSha
            var wrotePicture = false
            if let jpeg, !hasPicture {
                hasPicture = jpeg.count <= AwayWire.maxPicture && others.filter(\.picture).count < Self.maxPictures
                    && writeSealed(jpeg, to: Self.picPrefix + m.clientId)
                wrotePicture = hasPicture
                sha = hasPicture ? Self.sha256Hex(jpeg) : nil
                dropped = !hasPicture
            }
            // No try has written it yet: the marker says so, and is deleted
            // (which works even on a full disk) before the first one does.
            if old == nil, m.writtenAt == nil { makeMarker(freshName(m.clientId)) }
            removed.remove(m.clientId)
            var next = m
            next.house = house
            next.pin = pin
            next.chatTitle = m.chatTitle.map { String($0.prefix(Self.maxTitle)) }
            next.queuedAt = old?.queuedAt ?? m.queuedAt
            next.writtenAt = old?.writtenAt ?? m.writtenAt
            next.picture = hasPicture
            next.pictureDropped = dropped
            next.pictureSha = hasPicture ? sha : nil
            let list = old == nil ? others + [next] : now.map { $0.clientId == m.clientId ? next : $0 }
            let wasDirty = dirty
            if save(list) {
                // A write-ahead that lands late for it writes nothing.
                doneIds.withLock { _ = $0.insert(m.clientId) }
                dropAhead(m.clientId)
                return .kept(pictureKept: hasPicture)
            }
            // Not saved: what is in memory is what is on disk, so a later
            // write can't keep what the person was told wasn't kept.
            cache = now
            dirty = wasDirty
            if wrotePicture { remove(Self.picPrefix + m.clientId) }
            if old == nil {
                remove(freshName(m.clientId))
                dropAhead(m.clientId)
            }
            changed()
            return .failed
        }
    }

    /// A try is about to write `clientId` to the house. Cheap (one file
    /// delete, no lock, no Keychain), so it is done before the request goes
    /// even when ``markWritten``'s write fails or is still queued: a kept
    /// message without its marker reads "may have been sent".
    public func noteWriting(_ clientId: String) {
        if Self.idOK(clientId) { remove(freshName(clientId)) }
    }

    /// A try is about to write `clientId` to the house: it may have it.
    public func markWritten(_ clientId: String) {
        noteWriting(clientId)
        let at = clock()
        change(clientId) { m in
            guard m.writtenAt == nil else { return m }
            var c = m
            c.writtenAt = at
            return c
        }
    }

    public func setRetryable(_ clientId: String, _ on: Bool) {
        change(clientId) { m in
            var c = m
            c.retryable = on
            return c
        }
    }

    /// These messages now belong to `chatId` (a new chat was made, or their
    /// chat is gone: nil).
    public func move(_ clientIds: Set<String>, to chatId: Int64?) {
        lock.withLock {
            guard let now = read() else { return }
            let next = now.map { m -> KeptMessage in
                guard clientIds.contains(m.clientId) else { return m }
                var c = m
                c.chatId = chatId
                return c
            }
            if next != now { _ = save(next) }
        }
    }

    /// The person deleted `clientId`; ``remove`` follows on the queue. An
    /// empty file, made at once (no lock, no Keychain), so a kill in
    /// between doesn't bring the message back.
    public func markDeleted(_ clientId: String) {
        guard Self.idOK(clientId) else { return }
        doneIds.withLock { _ = $0.insert(clientId) }
        ensureDir()
        makeMarker(goneName(clientId))
    }

    /// The house has it, or the person deleted it. False when that couldn't
    /// be written: it is gone for this run and written again on the next
    /// read, but if the app closes first it can come back.
    @discardableResult
    public func remove(clientId: String) -> Bool {
        guard Self.idOK(clientId) else { return false }
        doneIds.withLock { _ = $0.insert(clientId) }
        return lock.withLock {
            // A delete that can't be written leaves its marker (readable after
            // first unlock): the next run drops the message instead of
            // showing a delivered one as "may have been sent".
            guard let now = read() else {
                removed.insert(clientId)
                dropAhead(clientId)
                makeMarker(goneName(clientId))
                return false
            }
            dropAhead(clientId)
            if !now.contains(where: { $0.clientId == clientId }) {
                if !dirty { remove(goneName(clientId)) } else { makeMarker(goneName(clientId)) }
                return !dirty
            }
            let ok = save(now.filter { $0.clientId != clientId })
            deleteFiles(clientId)
            // Kept while the index still lists it.
            if ok { remove(goneName(clientId)) } else { makeMarker(goneName(clientId)) }
            return ok
        }
    }

    private func change(_ clientId: String, _ f: (KeptMessage) -> KeptMessage) {
        lock.withLock {
            guard let now = read() else { return }
            let next = now.map { $0.clientId == clientId ? f($0) : $0 }
            if next != now { _ = save(next) }
        }
    }

    // MARK: wiping

    /// Everything kept for `house` goes. If that can't be written (or what
    /// is there can't be read), the whole store goes: a wipe never fails
    /// quiet. The wipe counts at once; the disk work may follow on the
    /// queue, with a marker file so that a kill in between doesn't bring
    /// anything back.
    public func forget(_ house: String) {
        let clean = ServerCredentials.normalize(house)
        let observers = wipeBox.withLock { w -> [@Sendable () -> Void] in
            w.perHouse[clean, default: 0] += 1
            return Array(w.observers.values)
        }
        for f in observers { f() }
        // The cached salt only: never Keychain work on the caller's thread.
        guard let hash = cachedHash(clean) else {
            // The salt isn't known yet (or can't be read), so the files can't
            // be named: everything goes.
            markEverything()
            return
        }
        let marker = Self.wipePrefix + hash
        let aheadPrefix = Self.aheadPrefix + hash + "-"
        // The marker FIRST, then the written-ahead files: a kill in between
        // leaves a marker over files, never files without one.
        markerLock.withLock {
            pending.insert(marker)
            ensureDir()
            makeMarker(marker)
            for name in names() where name.hasPrefix(aheadPrefix) { remove(name) }
        }
        // On the queue even when the marker couldn't be made: never the caller's thread.
        if background { submit { $0.applyWipe(clean) } } else { applyWipe(clean) }
    }

    /// The phone stops being the person's ("not me"): every house goes.
    public func forgetAll() {
        let observers = wipeBox.withLock { w -> [@Sendable () -> Void] in
            w.all += 1
            return Array(w.observers.values)
        }
        for f in observers { f() }
        markEverything()
    }

    /// The whole-store wipe's own marker first, then the written-ahead files
    /// for any house, then the wipe itself.
    private func markEverything() {
        markerLock.withLock {
            pending.insert(Self.wipePrefix + "all")
            ensureDir()
            makeMarker(Self.wipePrefix + "all")
            for name in names() where name.hasPrefix(Self.aheadPrefix) { remove(name) }
        }
        if background { submit { $0.applyWipeAll() } } else { applyWipeAll() }
    }

    private func applyWipeAll() {
        lock.withLock {
            markerLock.withLock { _ = pending.remove(Self.wipePrefix + "all") }
            finishWipeAll()
        }
    }

    /// A whole-store wipe, and, once it is clean ("not me", an owner change,
    /// or one a killed run left a marker for): the key goes with the store, so
    /// the next message is sealed under a fresh one, and the write-ahead data
    /// key (wrapped by the old one) is made anew.
    @discardableResult
    private func finishWipeAll() -> Bool {
        let clean = wipeAll()
        if clean {
            sealer.dropKey()
            dataKeyBox.withLock { $0 = nil }
        }
        return clean
    }

    private func applyWipe(_ clean: String) {
        lock.withLock {
            guard let name = markerName(clean) else {
                wipeAll()
                return
            }
            markerLock.withLock { _ = pending.remove(name) }
            guard let now = read() else {
                wipeAll()
                return
            }
            applied.insert(name)
            let gone = now.filter { $0.house == clean }
            if gone.isEmpty {
                if !dirty {
                    markerLock.withLock { if !pending.contains(name) { remove(name) } }
                    // Done with: a later write must not delete a newer wipe's.
                    applied.remove(name)
                }
                return
            }
            for g in gone { deleteFiles(g.clientId) }
            if !save(now.filter { $0.house != clean }) { wipeAll() }
        }
    }

    @discardableResult
    private func wipeAll() -> Bool {
        let all = names()
        let markers = all.filter { $0.hasPrefix(Self.wipePrefix) }
        var clean = true
        for name in all where !name.hasPrefix(Self.wipePrefix) {
            remove(name)
            if exists(name) { clean = false }
        }
        if clean {
            for m in markers { remove(m) }
            applied.removeAll()
            dirty = false
        } else {
            // The markers stay while anything else does: the next read wipes again.
            log("away outbox: a wipe could not delete every file")
        }
        cache = nil
        removed.removeAll()
        changed()
        return clean
    }

    // MARK: the index

    /// What is kept, expired messages (and those of another identity than
    /// the one pinned now) dropped; nil when it is there and can't be read
    /// just now (the Keychain didn't answer): nothing is written over it
    /// then. A blob this key did not seal is gone for good: starts empty.
    private func read() -> [KeptMessage]? {
        guard let held = cache ?? load() else { return nil }
        let now = clock()
        // The clock is behind the latest time it showed: it was set back, and
        // how long ago anything was is not known. Fail safe: what a try may
        // have written is past the house's memory of ids (never in Send all),
        // and nothing lives longer for it (the age is read from the later time).
        // How far the latest time seen may lead the clock: one far-future
        // reading must not make every new message look old (they'd all be
        // dropped until real time caught up).
        let lead = min(seenMs, now + Self.seenLeadCapMs)
        let clockBack = now + Self.clockSlackMs < lead
        let aged = max(now, lead)
        let dated = held.map { m -> KeptMessage in
            var c = m
            if m.queuedAt > now + Self.clockSlackMs { c.queuedAt = now }
            if let w = m.writtenAt, clockBack || w > now + Self.clockSlackMs,
               now - w <= Self.dedupSafeMs || w > now {
                c.writtenAt = now - Self.dedupSafeMs - 1
            }
            return c
        }
        let live = dated.filter {
            aged - $0.queuedAt < Self.keepMs && !removed.contains($0.clientId) && $0.pin != nil
                && $0.pin == identityOf($0.house)
        }
        cache = live
        if live != held {
            for old in held where !live.contains(where: { $0.clientId == old.clientId }) { deleteFiles(old.clientId) }
            _ = save(live)
        } else if dirty {
            // An earlier write failed: again, without announcing a change.
            _ = write(live)
        }
        noteSeen(now, hasMessages: !live.isEmpty)
        return live
    }

    /// The latest time seen, kept sealed beside the index (only while
    /// something is kept, and a step at a time).
    private func noteSeen(_ now: Int64, hasMessages: Bool) {
        if seenMs > now + Self.seenLeadCapMs {
            // Far ahead of the clock: a wrong date that was since corrected.
            // Taken back to now, so it can't age new messages out.
            seenMs = now
            if hasMessages {
                if writeSealed(Data(String(seenMs).utf8), to: Self.seenName) { seenOnDisk = seenMs }
            } else {
                remove(Self.seenName)
                seenOnDisk = 0
            }
            return
        }
        if now > seenMs { seenMs = now }
        guard hasMessages, seenMs > seenOnDisk + Self.seenStepMs else { return }
        if writeSealed(Data(String(seenMs).utf8), to: Self.seenName) { seenOnDisk = seenMs }
    }

    /// False when the file is there and can't be opened just now.
    private func loadSeen() -> Bool {
        guard !seenLoaded else { return true }
        guard exists(Self.seenName) else { seenLoaded = true; return true }
        do {
            let plain = try sealer.open(try Data(contentsOf: url(Self.seenName)), context: Self.seenName)
            if let t = Int64(String(decoding: plain, as: UTF8.self)) {
                seenMs = max(seenMs, t)
                seenOnDisk = t
            }
            seenLoaded = true
        } catch AwayKeptSealError.unavailable {
            return false
        } catch {
            seenLoaded = true
        }
        return true
    }

    private func load() -> [KeptMessage]? {
        let indexURL = url(Self.indexName)
        // The names of the files need the salt: without it nothing is read.
        guard salt() != nil else { return nil }
        guard loadSeen() else { return nil }
        if !exists(Self.indexName) {
            let markers = Set(names().filter { $0.hasPrefix(Self.wipePrefix) })
            if markers.contains(Self.wipePrefix + "all") {
                finishWipeAll()
                return cache ?? []
            }
            // A wipe the last process didn't finish: what it left written
            // ahead goes unread, and its marker goes only once those files do.
            let ahead = readAhead(have: [], markers: markers).map(unmarkedIsWritten)
            markerLock.withLock {
                for name in markers where !pending.contains(name) {
                    let prefix = Self.aheadPrefix + String(name.dropFirst(Self.wipePrefix.count)) + "-"
                    if !names().contains(where: { $0.hasPrefix(prefix) }) { remove(name) }
                }
            }
            cache = ahead
            sweep(ahead)
            if !ahead.isEmpty, write(ahead) { for m in ahead { dropAhead(m.clientId) } }
            return ahead
        }
        do {
            let plain = try sealer.open(try Data(contentsOf: indexURL), context: Self.indexName)
            let stored = try JSONDecoder().decode([KeptMessage].self, from: plain)
            // A wipe the last process didn't finish writing.
            let markers = Set(names().filter { $0.hasPrefix(Self.wipePrefix) })
            if markers.contains(Self.wipePrefix + "all") {
                finishWipeAll()
                return cache ?? []
            }
            // Nor a delete it didn't finish writing.
            let afterWipe = stored.filter { !isWiped($0.house, markers) }
            let deleted = afterWipe.filter { exists(goneName($0.clientId)) }
            let kept = afterWipe.filter { !exists(goneName($0.clientId)) }
            applied.formUnion(markers)
            let read = readAhead(have: kept, markers: markers).map(unmarkedIsWritten)
            cache = read
            sweep(read)
            if read != stored || !markers.isEmpty { _ = save(read) }
            if !dirty { for m in read { dropAhead(m.clientId) } }
            if !dirty { for d in deleted { remove(goneName(d.clientId)) } }
            return read
        } catch AwayKeptSealError.unavailable {
            log("away outbox: could not read the kept messages (unavailable)")
            return nil
        } catch is AwayKeptSealError {
            return unreadableForGood()
        } catch is DecodingError {
            // A cut-off blob or a record that isn't ours.
            return unreadableForGood()
        } catch {
            log("away outbox: could not read the kept messages (\(type(of: error)))")
            return nil
        }
    }

    /// No marker: a try may have written it, whatever the record says.
    private func unmarkedIsWritten(_ m: KeptMessage) -> KeptMessage {
        guard m.writtenAt == nil, !exists(freshName(m.clientId)) else { return m }
        var c = m
        c.writtenAt = m.queuedAt
        return c
    }

    private func unreadableForGood() -> [KeptMessage] {
        log("away outbox: what was kept can't be opened any more; starting empty")
        wipeAll()
        cache = []
        return []
    }

    /// Pictures, markers and half-written files no kept message names.
    private func sweep(_ kept: [KeptMessage]) {
        markerLock.withLock {
            var wanted = Set(kept.filter(\.picture).map { Self.picPrefix + $0.clientId })
            wanted.formUnion(kept.map { freshName($0.clientId) })
            wanted.insert(Self.indexName)
            wanted.insert(Self.seenName)
            // One written ahead and not read yet keeps its marker.
            for name in names() where name.hasPrefix(Self.aheadPrefix) && !name.hasSuffix(".tmp") {
                wanted.insert(freshName(String(name.dropFirst(Self.aheadPrefix.count + Self.hashChars + 1))))
            }
            let cutoff = Date(timeIntervalSince1970: Double(clock() - Self.keepMs) / 1000)
            for name in names() {
                // Written ahead for a message that was since sent or deleted.
                if let id = Self.aheadId(name), exists(goneName(id)) {
                    remove(name)
                    continue
                }
                let old = ((try? FileManager.default.attributesOfItem(atPath: url(name).path))?[.modificationDate] as? Date)
                    .map { $0 < cutoff } ?? false
                // A delete's marker may be for a save still queued: it goes
                // with ``remove``, or with age if the app was killed before either.
                if !wanted.contains(name), !name.hasPrefix(Self.wipePrefix),
                   !name.hasPrefix(Self.gonePrefix) || old, !name.hasPrefix(Self.aheadPrefix) || old {
                    remove(name)
                }
            }
        }
    }

    private func save(_ next: [KeptMessage]) -> Bool {
        cache = next
        let ok = write(next)
        noteSeen(clock(), hasMessages: !next.isEmpty)
        changed()
        return ok
    }

    private func write(_ next: [KeptMessage]) -> Bool {
        let ok: Bool
        if next.isEmpty {
            remove(Self.indexName)
            ok = !exists(Self.indexName)
        } else if let plain = try? JSONEncoder().encode(next) {
            ok = writeSealed(plain, to: Self.indexName)
        } else {
            ok = false
        }
        dirty = !ok
        if ok {
            markerLock.withLock { for name in applied where !pending.contains(name) { remove(name) } }
            applied.removeAll()
        }
        return ok
    }

    private func deleteFiles(_ clientId: String) {
        remove(Self.picPrefix + clientId)
        remove(freshName(clientId))
    }

    // MARK: files

    private func url(_ name: String) -> URL { dir.appendingPathComponent(name, isDirectory: false) }
    private func exists(_ name: String) -> Bool { FileManager.default.fileExists(atPath: url(name).path) }
    private func names() -> [String] { (try? FileManager.default.contentsOfDirectory(atPath: dir.path)) ?? [] }
    private func remove(_ name: String) { try? FileManager.default.removeItem(at: url(name)) }

    /// The folder, made, and out of every backup.
    private func ensureDir() {
        _ = ListenOutbox.excludedFolder(dir)
    }

    /// An empty file. Not secret (its name is a hash or an id), so it is
    /// readable after first unlock: a wipe or a delete made in the
    /// background still lands.
    @discardableResult
    private func makeMarker(_ name: String) -> Bool {
        ensureDir()
        if exists(name) { return true }
        return createFile(
            url(name).path, Data(), [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication]
        )
    }

    private func writeSealed(_ plain: Data, to name: String) -> Bool {
        do {
            try writeFile(try sealer.seal(plain, context: name), to: name, sync: true)
            return true
        } catch {
            log("away outbox: could not write (\(type(of: error)))")
            return false
        }
    }

    /// A temporary file, then a rename over the target: a reader sees the
    /// old file or the new one, never half of one. File protection `complete`.
    private func writeFile(_ data: Data, to name: String, sync: Bool) throws {
        ensureDir()
        let tmp = url(name + ".tmp")
        try? FileManager.default.removeItem(at: tmp)
        guard createFile(tmp.path, data, [.protectionKey: FileProtectionType.complete]) else { throw CocoaError(.fileWriteUnknown) }
        if sync {
            let handle = try FileHandle(forWritingTo: tmp)
            try handle.synchronize()
            try handle.close()
        }
        guard rename(tmp.path, url(name).path) == 0 else {
            try? FileManager.default.removeItem(at: tmp)
            throw CocoaError(.fileWriteUnknown)
        }
    }

    // MARK: names

    static func idOK(_ id: String) -> Bool {
        (1...64).contains(id.utf8.count) && id.utf8.allSatisfy {
            ($0 >= 0x30 && $0 <= 0x39) || ($0 >= 0x41 && $0 <= 0x5A) || ($0 >= 0x61 && $0 <= 0x7A) || $0 == 0x2D
        }
    }

    static func isBlank(_ s: String) -> Bool { s.allSatisfy(\.isWhitespace) }

    private func freshName(_ id: String) -> String { Self.freshPrefix + id }
    private func goneName(_ id: String) -> String { Self.gonePrefix + id }
    /// Named by a salted hash: a file name says no address, and no one
    /// without the salt can test a guess against it. Nil without the salt.
    func markerName(_ house: String) -> String? { hashOf(house).map { Self.wipePrefix + $0 } }
        private func isWiped(_ house: String, _ markers: Set<String>) -> Bool {
        markerName(house).map { markers.contains($0) } ?? false
    }

    /// HMAC-SHA256 of the house's address under the install's salt (made or
    /// read from the Keychain if need be: on the queue).
    func hashOf(_ house: String) -> String? { salt().map { Self.hmacHex(house, $0) } }

    /// The same under the salt already known: never touches the Keychain, so
    /// it is safe on any thread. Nil when the salt isn't known yet.
    func cachedHash(_ house: String) -> String? { saltBox.withLock { $0 }.map { Self.hmacHex(house, $0) } }

    private static func hmacHex(_ house: String, _ salt: Data) -> String {
        HMAC<SHA256>.authenticationCode(for: Data(house.utf8), using: SymmetricKey(data: salt))
            .map { String(format: "%02x", $0) }.joined()
    }

    /// The per-install random salt of the file names. It is kept in the
    /// Keychain in the class of the markers (`AfterFirstUnlock`, this device
    /// only), NOT in the away keys' class (`WhenUnlocked`): a wipe made in the
    /// background of a locked phone has to name the files it deletes, and it
    /// is no secret that matters once the phone has been unlocked once. Made
    /// on first use; nil when the Keychain can't be read (a phone not yet
    /// unlocked since it started). Keychain work: on the queue (``purge()``
    /// warms it at launch); a wipe uses ``cachedHash(_:)``.
    ///
    /// A salt made NEW while the folder already holds files means the old one
    /// is lost (a Keychain reset): the names of those files can't be told from
    /// any house's, so an unfinished wipe of one could not be found. The whole
    /// store goes then.
    private func salt() -> Data? {
        if let known = saltBox.withLock({ $0 }) { return known }
        saltMaking.lock()
        var madeNew = false
        let result: Data? = {
            if let known = saltBox.withLock({ $0 }) { return known }
            do {
                if let stored = try saltItems.get(account: Self.saltAccount), stored.count == 32 {
                    saltBox.withLock { $0 = stored }
                    return stored
                }
                var bytes = [UInt8](repeating: 0, count: 32)
                guard SecRandomCopyBytes(kSecRandomDefault, 32, &bytes) == errSecSuccess else { return nil }
                try saltItems.set(Data(bytes), account: Self.saltAccount)
                saltBox.withLock { $0 = Data(bytes) }
                madeNew = true
                return Data(bytes)
            } catch {
                return nil
            }
        }()
        saltMaking.unlock()
        if madeNew, !names().isEmpty { forgetAll() }
        return result
    }

    static func sha256Hex(_ data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }
}
