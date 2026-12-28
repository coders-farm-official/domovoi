import Foundation
import Synchronization

/*
 * A saved copy of the away chat list and of the chats the person opened, so
 * that the list and those chats can be seen again while the house can't be
 * reached (an airplane-mode phone, a house that is down), and a message can
 * be written into one of them to wait in the outbox (``AwayKeptStore``).
 *
 *  - Kept ONLY while chat from away is set up for the house (an enrolment
 *    exists) and only from an away fetch that worked. Each successful fetch
 *    replaces what it covers. The home chat's reads never fill it: the home
 *    list can be the admin's "all chats" or a shared screen's shared-only
 *    list, and the away list is always this device's own plus the shared
 *    ones (`chat_access.visible_sql`, scope mine, for the bridge's device).
 *  - Sealed like the outbox: the same AES-256-GCM sealer type
 *    (``KeychainAwayKeptSealer``), a random Keychain key in the same class
 *    (`WhenUnlockedThisDeviceOnly`, never synchronised, never in a backup),
 *    in a Keychain item of its own so wiping this copy can drop its key
 *    without touching the outbox's. One file, in a folder of the app's own
 *    Application Support that is out of every backup, with file protection
 *    `complete`. Words are never on disk in the clear and never logged.
 *  - Bound to the house AND to this enrolment (and the house's pinned
 *    identity): the binding is checked every time the copy is read or
 *    written, and a copy whose binding is not the current one is deleted
 *    unread.
 *  - Wiped (``forget()``) when chat from away goes (turned off, the
 *    enrolment ended, the house forgotten, the phone changed hands), and
 *    dropped at launch if the binding no longer holds. A wipe counts at once
 *    (``wipes``): a fetch that began before it never writes after it.
 *  - Bounded and expiring (the constants below).
 *  - NOTHING HERE SENDS.
 */

/// One chat of the list, as the list's row draws it.
public struct AwayCopyThread: Codable, Equatable, Sendable, CustomStringConvertible, CustomDebugStringConvertible {
    public var id: Int64
    public var title: String?
    public var updatedAt: String?
    public var messageCount: Int
    public var lastSnippet: String?
    public var archived: Bool
    public var titleByUser: Bool
    public var usedInternet: Bool
    public var shared: Bool?
    public var mine: Bool?
    public var canWrite: Bool?
    public var canShare: Bool?
    public var canDelete: Bool?

    public init(_ t: ChatThread) {
        id = t.id
        title = t.title.map { AwayChatCopy.clip($0, AwayChatCopy.maxTitle) }
        updatedAt = t.updatedAt
        messageCount = t.messageCount
        lastSnippet = t.lastSnippet.map { AwayChatCopy.clip($0, AwayChatCopy.maxSnippet) }
        archived = t.archived
        titleByUser = t.titleByUser
        usedInternet = t.usedInternet
        shared = t.shared
        mine = t.mine
        canWrite = t.canWrite
        canShare = t.canShare
        canDelete = t.canDelete
    }

    public var thread: ChatThread {
        ChatThread(id: id, title: title, updatedAt: updatedAt, messageCount: messageCount, lastSnippet: lastSnippet,
                   archived: archived, titleByUser: titleByUser, usedInternet: usedInternet,
                   shared: shared, mine: mine, canWrite: canWrite, canShare: canShare, canDelete: canDelete)
    }

    public var description: String { "AwayCopyThread(…)" }
    public var debugDescription: String { "AwayCopyThread(…)" }
}

/// One message of a chat the person opened.
public struct AwayCopyMessage: Codable, Equatable, Sendable, CustomStringConvertible, CustomDebugStringConvertible {
    public var id: Int64
    public var role: String
    public var content: String
    public var model: String?
    public var error: String?
    public var createdAt: String?
    public var errorCode: String?
    public var source: String?
    /// How many pictures it had (never the pictures).
    public var pictures: Int

    public init(_ m: ChatMessage) {
        id = m.id
        role = m.role
        content = AwayChatCopy.clip(m.content, AwayChatCopy.maxContent)
        model = m.model
        error = m.error.map { AwayChatCopy.clip($0, AwayChatCopy.maxContent) }
        createdAt = m.createdAt
        errorCode = m.stats?.errorCode
        source = m.source
        pictures = m.images.count
    }

    public var message: ChatMessage {
        ChatMessage(id: id, role: role, content: content, model: model, error: error, createdAt: createdAt,
                    stats: errorCode.map { ChatStats(errorCode: $0) }, source: source,
                    images: Array(repeating: ChatImageRef(), count: pictures))
    }

    public var description: String { "AwayCopyMessage(…)" }
    public var debugDescription: String { "AwayCopyMessage(…)" }
}

/// What was last read of one list (open or archived).
public struct AwayCopyList: Codable, Equatable, Sendable, CustomStringConvertible, CustomDebugStringConvertible {
    /// Milliseconds since 1970.
    public var savedAt: Int64
    public var threads: [AwayCopyThread]
    public var aiOff: Bool?
    public var aiOffNotice: String?

    public var list: ChatThreadList {
        ChatThreadList(threads: threads.map(\.thread), aiOff: aiOff, aiOffNotice: aiOffNotice)
    }

    public var description: String { "AwayCopyList(…)" }
    public var debugDescription: String { "AwayCopyList(…)" }
}

/// What was last read of one chat the person opened: its newest messages.
public struct AwayCopyChat: Codable, Equatable, Sendable, CustomStringConvertible, CustomDebugStringConvertible {
    public var id: Int64
    public var savedAt: Int64
    public var thread: AwayCopyThread?
    public var messages: [AwayCopyMessage]
    public var aiOff: Bool?
    public var aiOffNotice: String?

    public var list: ChatMessageList {
        ChatMessageList(messages: messages.map(\.message), thread: thread?.thread, aiOff: aiOff, aiOffNotice: aiOffNotice)
    }

    public var description: String { "AwayCopyChat(…)" }
    public var debugDescription: String { "AwayCopyChat(…)" }
}

/// Everything the copy holds, as one sealed file.
public struct AwayCopySnapshot: Codable, Equatable, Sendable, CustomStringConvertible, CustomDebugStringConvertible {
    var v = 1
    /// The server's normalised address.
    var house: String
    /// The enrolment and pinned identity it was made under.
    var binding: String
    public var open: AwayCopyList?
    public var archived: AwayCopyList?
    public var chats: [AwayCopyChat] = []

    public func chat(_ id: Int64) -> AwayCopyChat? { chats.first { $0.id == id } }
    public var description: String { "AwayCopySnapshot(…)" }
    public var debugDescription: String { "AwayCopySnapshot(…)" }
}

public final class AwayChatCopy: @unchecked Sendable {
    // @unchecked: the mutable things are behind `lock` and `gen`.

    // MARK: bounds

    /// The newest messages kept of one chat.
    public static let maxMessagesPerChat = 30
    /// Chats whose messages are kept: the most recently read.
    public static let maxChats = 20
    /// Rows kept of each list.
    public static let maxThreadsPerList = 200
    /// Characters of one message kept.
    public static let maxContent = 8_000
    /// All the JSON kept; the oldest-read chats go first (as Android's 600k).
    public static let maxJSONChars = 600_000
    static let maxTitle = 200
    static let maxSnippet = 200
    /// A copy this old is dropped, unread. Every successful fetch renews it.
    public static let keepDays: Int64 = 7
    public static let keepMs: Int64 = keepDays * 24 * 60 * 60 * 1000

    static let folderName = "away-chat-copy"
    static let fileName = "copy"
    static let context = "away-chat-copy-v1"
    /// Its own Keychain service, in the away keys' class (not the outbox's
    /// item, so wiping this one never touches the outbox's key).
    public static let keychainService = "org.codersfarm.domovoi.away-chat-copy"

    /// What a copy is bound to: a hash of the enrolment's keys and the
    /// house's pinned identity. Never the keys.
    public static func binding(of e: AwayEnrolment, pin: String, person: String? = nil) -> String {
        AwayKeptStore.sha256Hex(e.noisePrivate + e.torAuthPrivate + Data(e.onion.utf8) + Data([0x1f])
                                + Data(pin.utf8) + Data([0x1f]) + Data((person ?? "none").utf8))
    }

    static func clip(_ s: String, _ limit: Int) -> String {
        s.count <= limit ? s : String(s.prefix(limit)) + "…"
    }

    // MARK: state

    private let dir: URL
    private let sealer: any AwayKeptSealer
    private let clock: @Sendable () -> Int64
    private let log: @Sendable (String) -> Void
    private let background: Bool
    private let createFile: @Sendable (String, Data, [FileAttributeKey: Any]) -> Bool
    private let bindingBox = Mutex<@Sendable (String) -> String?>({ _ in nil })
    /// Held around every file call (never around Keychain work).
    private let lock = NSLock()
    private let wipeBox = Mutex(0)
    private let queue = DispatchQueue(label: "org.codersfarm.domovoi.away-chat-copy", qos: .utility)

    public init(
        dir: URL,
        sealer: any AwayKeptSealer,
        binding: @escaping @Sendable (String) -> String? = { _ in nil },
        clock: @escaping @Sendable () -> Int64 = { Int64(Date().timeIntervalSince1970 * 1000) },
        log: @escaping @Sendable (String) -> Void = { _ in },
        background: Bool = false,
        createFile: @escaping @Sendable (String, Data, [FileAttributeKey: Any]) -> Bool = {
            FileManager.default.createFile(atPath: $0, contents: $1, attributes: $2)
        }
    ) {
        self.dir = dir
        self.sealer = sealer
        self.clock = clock
        self.log = log
        self.background = background
        self.createFile = createFile
        bindingBox.withLock { $0 = binding }
    }

    /// The app's: `Application Support/away-chat-copy`, a Keychain sealer in
    /// the away keys' class.
    public static func forApp() -> AwayChatCopy {
        let support = (try? FileManager.default.url(
            for: .applicationSupportDirectory, in: .userDomainMask, appropriateFor: nil, create: true
        )) ?? FileManager.default.temporaryDirectory
        return AwayChatCopy(
            dir: support.appendingPathComponent(folderName, isDirectory: true),
            sealer: KeychainAwayKeptSealer(items: AwayKeychain(service: keychainService)),
            background: true
        )
    }

    /// For a container nobody reads from: its own temporary folder, a key in memory.
    public static func inMemory(clock: @escaping @Sendable () -> Int64 = { Int64(Date().timeIntervalSince1970 * 1000) }) -> AwayChatCopy {
        AwayChatCopy(
            dir: FileManager.default.temporaryDirectory.appendingPathComponent("away-chat-copy-\(UUID().uuidString)", isDirectory: true),
            sealer: KeychainAwayKeptSealer(items: InMemoryKeychain()),
            clock: clock
        )
    }

    /// How the binding of a house is found: nil without an enrolment (the
    /// container sets it from the away keys and the pinned identity).
    public func setBinding(_ f: @escaping @Sendable (String) -> String?) {
        bindingBox.withLock { $0 = f }
    }

    private func bindingOf(_ house: String) -> String? {
        let f = bindingBox.withLock { $0 }
        return f(ServerCredentials.normalize(house))
    }

    /// Run `block` on the copy's own queue (Keychain and disk work).
    @discardableResult
    public func submit<T: Sendable>(_ block: @escaping @Sendable (AwayChatCopy) -> T) -> AwayJob<T> {
        let job = AwayJob<T>()
        queue.async { job.finish(block(self)) }
        return job
    }

    /// How often the copy was wiped in this process. A fetch notes it before
    /// it starts and hands it back with what it read: a wipe in between
    /// means nothing is written.
    public var wipes: Int { wipeBox.withLock { $0 } }

    // MARK: reading

    /// The copy for `house`, or nil: none, expired, unreadable, or not bound
    /// to the current enrolment (a copy that doesn't match is deleted).
    /// Keychain and disk work: on the queue.
    public func load(_ house: String) -> AwayCopySnapshot? {
        let clean = ServerCredentials.normalize(house)
        let seen = wipes
        guard let snap = read() else { return nil }
        guard snap.house == clean, let now = bindingOf(clean), snap.binding == now, !expired(snap) else {
            discard(ifWipesIs: seen)
            return nil
        }
        return snap
    }

    private func read() -> AwayCopySnapshot? {
        let bytes: Data? = lock.withLock { try? Data(contentsOf: fileURL) }
        guard let bytes else { return nil }
        do {
            let plain = try sealer.open(bytes, context: Self.context)
            return try JSONDecoder().decode(AwayCopySnapshot.self, from: plain)
        } catch AwayKeptSealError.unavailable {
            return nil   // a locked phone: try again later, nothing is deleted
        } catch {
            // Not ours to read (another key, damaged): gone for good.
            lock.withLock { try? FileManager.default.removeItem(at: fileURL) }
            return nil
        }
    }

    private func expired(_ s: AwayCopySnapshot) -> Bool {
        let newest = ([s.open?.savedAt, s.archived?.savedAt] + s.chats.map { $0.savedAt }).compactMap { $0 }.max() ?? 0
        return clock() - newest > Self.keepMs
    }

    // MARK: keeping

    /// Replace the open or archived list. `wipesSeen` is ``wipes`` from before the fetch.
    @discardableResult
    public func saveList(_ house: String, archived: Bool, _ list: ChatThreadList, wipesSeen: Int) -> Bool {
        let rows = list.threads.prefix(Self.maxThreadsPerList).map(AwayCopyThread.init)
        let saved = AwayCopyList(savedAt: clock(), threads: Array(rows), aiOff: list.aiOff, aiOffNotice: list.aiOffNotice)
        return update(house, wipesSeen: wipesSeen) { snap in
            if archived { snap.archived = saved } else { snap.open = saved }
            // A chat in no list any more (deleted at the house) is not kept.
            let ids = Set((snap.open?.threads ?? []).map(\.id) + (snap.archived?.threads ?? []).map(\.id))
            snap.chats.removeAll { !ids.contains($0.id) }
        }
    }

    /// Replace one chat's messages with the newest of `list`.
    @discardableResult
    public func saveChat(_ house: String, id: Int64, _ list: ChatMessageList, wipesSeen: Int) -> Bool {
        let chat = AwayCopyChat(
            id: id, savedAt: clock(), thread: list.thread.map(AwayCopyThread.init),
            messages: list.messages.suffix(Self.maxMessagesPerChat).map(AwayCopyMessage.init),
            aiOff: list.aiOff, aiOffNotice: list.aiOffNotice
        )
        return update(house, wipesSeen: wipesSeen) { snap in
            snap.chats.removeAll { $0.id == id }
            snap.chats.append(chat)
            snap.chats.sort { $0.savedAt > $1.savedAt }
            if snap.chats.count > Self.maxChats { snap.chats = Array(snap.chats.prefix(Self.maxChats)) }
        }
    }

    private func update(_ house: String, wipesSeen: Int, _ change: (inout AwayCopySnapshot) -> Void) -> Bool {
        let clean = ServerCredentials.normalize(house)
        guard !clean.isEmpty, wipes == wipesSeen, let binding = bindingOf(clean) else { return false }
        var snap: AwayCopySnapshot
        if let have = read(), have.house == clean, have.binding == binding, !expired(have) {
            snap = have
        } else {
            snap = AwayCopySnapshot(house: clean, binding: binding)
        }
        change(&snap)
        do {
            var json = try JSONEncoder().encode(snap)
            // Too big: the chats read longest ago go first (they are sorted newest-read first).
            while json.count > Self.maxJSONChars, !snap.chats.isEmpty {
                snap.chats.removeLast()
                json = try JSONEncoder().encode(snap)
            }
            let sealed = try sealer.seal(json, context: Self.context)
            return try lock.withLock {
                // Checked again inside the lock a wipe takes: never put back after one.
                guard wipes == wipesSeen else { return false }
                try write(sealed)
                return true
            }
        } catch {
            log("away chat copy: could not write (\(type(of: error)))")
            return false
        }
    }

    // MARK: wiping

    /// The copy goes, and so does its key. Counts at once; the file is
    /// removed here (one file, no Keychain work), the key on the queue.
    public func forget() {
        wipeBox.withLock { $0 += 1 }
        lock.withLock {
            try? FileManager.default.removeItem(at: fileURL)
            try? FileManager.default.removeItem(at: tempURL)
        }
        if background { queue.async { [self] in finishWipe() } } else { finishWipe() }
    }

    /// Everything goes, whatever house it was for (the phone changed hands).
    public func forgetAll() { forget() }

    private func finishWipe() {
        // Whatever is left of a file that couldn't be removed can't be read
        // again: its key goes, and a later save makes a new one.
        if lock.withLock({ FileManager.default.fileExists(atPath: fileURL.path) }) == false { return }
        sealer.dropKey()
        lock.withLock { try? FileManager.default.removeItem(at: fileURL) }
    }

    /// Drop a copy that does not match the current enrolment (at launch, or
    /// when it is found not to match). Unless a wipe came meanwhile, which
    /// already did it.
    public func purge() { _ = load(currentHouseHint) }

    /// The house `purge()` checks: set by the container (the active server).
    private let hint = Mutex("")
    public var currentHouseHint: String {
        get { hint.withLock { $0 } }
        set { hint.withLock { $0 = newValue } }
    }

    private func discard(ifWipesIs seen: Int) {
        guard wipes == seen else { return }
        lock.withLock {
            try? FileManager.default.removeItem(at: fileURL)
        }
    }

    // MARK: files

    private var fileURL: URL { dir.appendingPathComponent(Self.fileName, isDirectory: false) }
    private var tempURL: URL { dir.appendingPathComponent(Self.fileName + ".tmp", isDirectory: false) }

    /// A temporary file, then a rename over the target. File protection `complete`.
    /// Called with `lock` held.
    private func write(_ data: Data) throws {
        _ = ListenOutbox.excludedFolder(dir)
        try? FileManager.default.removeItem(at: tempURL)
        guard createFile(tempURL.path, data, [.protectionKey: FileProtectionType.complete]) else {
            throw CocoaError(.fileWriteUnknown)
        }
        guard rename(tempURL.path, fileURL.path) == 0 else {
            try? FileManager.default.removeItem(at: tempURL)
            throw CocoaError(.fileWriteUnknown)
        }
    }
}

/// Where the signed-in person (the device owner's id at a house) is read
/// from, for the saved copy's binding. Set by the shell; until then nobody.
public final class AwayCopyPersonSource: @unchecked Sendable {
    private let lock = NSLock()
    private var source: @Sendable (String) -> String? = { _ in nil }
    public init() {}
    func set(_ f: @escaping @Sendable (String) -> String?) { lock.lock(); source = f; lock.unlock() }
    func read(_ server: String) -> String? { lock.lock(); let f = source; lock.unlock(); return f(server) }
}
