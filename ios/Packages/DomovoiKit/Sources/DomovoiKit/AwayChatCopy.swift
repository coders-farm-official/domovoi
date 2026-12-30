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
    /// Why this model answered (`stats.modelRole`) and, for a letter photo,
    /// the vision model that read it: what the details sheet words. Absent in
    /// files saved before they were kept.
    public var modelRole: String?
    public var visionModel: String?
    /// A letter photo that gave no words. Absent in older files (false).
    public var docReadNothing: Bool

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
        modelRole = m.stats?.modelRole
        visionModel = m.stats?.visionModel
        docReadNothing = m.docReadNothing
    }

    /// Older saved files lack the three newer fields: they still load.
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(Int64.self, forKey: .id)
        role = try c.decode(String.self, forKey: .role)
        content = try c.decode(String.self, forKey: .content)
        model = try c.decodeIfPresent(String.self, forKey: .model)
        error = try c.decodeIfPresent(String.self, forKey: .error)
        createdAt = try c.decodeIfPresent(String.self, forKey: .createdAt)
        errorCode = try c.decodeIfPresent(String.self, forKey: .errorCode)
        source = try c.decodeIfPresent(String.self, forKey: .source)
        pictures = try c.decode(Int.self, forKey: .pictures)
        modelRole = try c.decodeIfPresent(String.self, forKey: .modelRole)
        visionModel = try c.decodeIfPresent(String.self, forKey: .visionModel)
        docReadNothing = try c.decodeIfPresent(Bool.self, forKey: .docReadNothing) ?? false
    }

    public var message: ChatMessage {
        let hasStats = errorCode != nil || modelRole != nil || visionModel != nil
        let stats: ChatStats? = hasStats
            ? ChatStats(errorCode: errorCode, modelRole: modelRole, visionModel: visionModel) : nil
        return ChatMessage(id: id, role: role, content: content, model: model, error: error, createdAt: createdAt,
                           stats: stats, source: source,
                           images: Array(repeating: ChatImageRef(), count: pictures),
                           docReadNothing: docReadNothing)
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
    /// When the chat was first found in neither list (deleted at the house?).
    public var orphanedAt: Int64?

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
    private let maxJSON: Int
    static let maxTitle = 200
    static let maxSnippet = 200
    /// Each list lives this long after its own save, and each chat's messages
    /// this long after that chat was last read; a list read renews no chat.
    public static let keepDays: Int64 = 7
    public static let keepMs: Int64 = keepDays * 24 * 60 * 60 * 1000

    static let folderName = "away-chat-copy"
    static let fileName = "copy"
    static let context = "away-chat-copy-v2"
    /// Its own Keychain service, in the away keys' class (not the outbox's
    /// item, so wiping this one never touches the outbox's key).
    public static let keychainService = "org.codersfarm.domovoi.away-chat-copy"

    /// What a copy is bound to: a hash of the enrolment's keys and the
    /// house's pinned identity. Never the keys.
    public static func binding(of e: AwayEnrolment, pin: String, person: String? = nil) -> String {
        let separator = Data([0x1f])
        var bytes = Data()
        bytes.append(e.noisePrivate)
        bytes.append(e.torAuthPrivate)
        bytes.append(Data(e.onion.utf8))
        bytes.append(separator)
        bytes.append(Data(pin.utf8))
        bytes.append(separator)
        let who: String = person ?? "none"
        bytes.append(Data(who.utf8))
        return AwayKeptStore.sha256Hex(bytes)
    }

    /// The sealed file's AAD: its kind, the house and the binding. A file made
    /// for another house, enrolment or person fails to OPEN, so it is deleted
    /// before any text is decoded.
    static func sealContext(house: String, binding: String) -> Data {
        var d = Data(context.utf8)
        d.append(0x1f)
        d.append(Data(house.utf8))
        d.append(0x1f)
        d.append(Data(binding.utf8))
        return d
    }

    /// `s` cut to `limit` unicode scalars (never a count of Characters, which
    /// one long grapheme cluster could stretch), with an ellipsis when cut.
    static func clip(_ s: String, _ limit: Int) -> String {
        var scalars = s.unicodeScalars
        guard scalars.count > limit else { return s }
        scalars = String.UnicodeScalarView(scalars.prefix(limit))
        return String(scalars) + "…"
    }

    // MARK: state

    private let dir: URL
    private let sealer: any AwayKeptSealer
    private let clock: @Sendable () -> Int64
    private let log: @Sendable (String) -> Void
    private let background: Bool
    private let createFile: @Sendable (String, Data, [FileAttributeKey: Any]) -> Bool
    private let removeFile: @Sendable (URL) -> Void
    private let bindingBox = Mutex<@Sendable (String) -> String?>({ _ in nil })
    /// Held around every file call (never around Keychain work).
    private let lock = NSLock()
    private let wipeBox = Mutex(0)
    /// Files written, under ``lock``.
    private var writes = 0
    private let queue = DispatchQueue(label: "org.codersfarm.domovoi.away-chat-copy", qos: .utility)

    public init(
        dir: URL,
        sealer: any AwayKeptSealer,
        binding: @escaping @Sendable (String) -> String? = { _ in nil },
        clock: @escaping @Sendable () -> Int64 = { Int64(Date().timeIntervalSince1970 * 1000) },
        log: @escaping @Sendable (String) -> Void = { _ in },
        background: Bool = false,
        maxJSONChars: Int = AwayChatCopy.maxJSONChars,
        createFile: @escaping @Sendable (String, Data, [FileAttributeKey: Any]) -> Bool = {
            FileManager.default.createFile(atPath: $0, contents: $1, attributes: $2)
        },
        removeFile: @escaping @Sendable (URL) -> Void = { try? FileManager.default.removeItem(at: $0) }
    ) {
        self.removeFile = removeFile
        self.dir = dir
        self.sealer = sealer
        self.clock = clock
        self.log = log
        self.background = background
        self.maxJSON = maxJSONChars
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

    /// The person the binding is made for (nil: nobody, or unclaimed).
    public func setBoundPerson(_ f: @escaping @Sendable (String) -> String?) {
        personBox.withLock { $0 = f }
    }
    private let personBox = Mutex<@Sendable (String) -> String?>({ _ in nil })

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

    private struct Watcher: @unchecked Sendable {
        weak var owner: AnyObject?
        let tell: @Sendable () -> Void
    }
    private let wipeWatchers = Mutex<[Watcher]>([])
    /// `tell` runs (on whatever thread wiped) after every wipe, for views
    /// that are already showing what was saved, for as long as `owner` lives
    /// (a watcher whose owner has gone is dropped at the next wipe).
    public func onWipe(owner: AnyObject, _ tell: @escaping @Sendable () -> Void) {
        wipeWatchers.withLock { all in
            all.removeAll { $0.owner == nil }
            all.append(Watcher(owner: owner, tell: tell))
        }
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
        // No enrolment: nothing may be kept, and nothing is opened.
        guard let binding = bindingOf(clean) else {
            if lock.withLock({ FileManager.default.fileExists(atPath: fileURL.path) }) { discard(ifWipesIs: seen) }
            return nil
        }
        guard let snap = read(house: clean, binding: binding) else { return nil }
        let live = trimmed(snap)
        // A chat saved before any list (a thread opened first) is a copy too:
        // only a snapshot with no list and no chat is empty.
        guard live.open != nil || live.archived != nil || !live.chats.isEmpty else {
            discard(ifWipesIs: seen)
            return nil
        }
        // What expired is gone from the disk too, not only from what is returned.
        if live != snap { _ = update(clean, wipesSeen: seen) { _ in true } }
        return live
    }

    /// Opens the file under the AAD of `house` and `binding`. One that fails
    /// to open (another binding, another key, damaged) is deleted unread.
    private func read(house: String, binding: String) -> AwayCopySnapshot? {
        let seen = wipes
        let bytes: Data? = lock.withLock { try? Data(contentsOf: fileURL) }
        guard let bytes else { return nil }
        do {
            let plain = try sealer.open(bytes, context: Self.sealContext(house: house, binding: binding))
            let snap = try JSONDecoder().decode(AwayCopySnapshot.self, from: plain)
            return snap.house == house && snap.binding == binding ? snap : nil
        } catch AwayKeptSealError.unavailable {
            return nil   // a locked phone: try again later, nothing is deleted
        } catch {
            discard(ifWipesIs: seen)
            return nil
        }
    }

    /// `at`, never later than now (a clock set back, or a bad stamp, never makes a copy last longer).
    private func clamped(_ at: Int64) -> Int64 { min(at, clock()) }

    /// The snapshot without what has expired: each list 7 days after its
    /// save, each chat's messages 7 days after that chat was last read. A
    /// list read renews no chat.
    private func trimmed(_ s: AwayCopySnapshot) -> AwayCopySnapshot {
        var out = s
        let now = clock()
        if let o = out.open, now - clamped(o.savedAt) > Self.keepMs { out.open = nil }
        if let a = out.archived, now - clamped(a.savedAt) > Self.keepMs { out.archived = nil }
        out.chats.removeAll { now - clamped($0.savedAt) > Self.keepMs }
        out.chats.removeAll { $0.orphanedAt.map { now - min($0, now) >= Self.orphanMs } ?? false }
        return out
    }

    // MARK: keeping

    /// The house names whose read this is, and it is not the person the copy
    /// is bound to (or the pages disagreed): the copy goes, and this read saves
    /// nothing (it would sit under the old person's binding). The next read
    /// fills it. A house that doesn't say changes nothing.
    private func personAllows(_ house: String, _ person: AwayListPerson) -> Bool {
        let find = personBox.withLock { $0 }
        let clean = ServerCredentials.normalize(house)
        let bound = find(clean)
        let said: String?
        switch person {
        case .absent: return true
        case .nobody: said = nil
        case .id(let id): said = String(id)
        case .mixed: forget(); return false
        }
        if said != bound {
            forget()
            // Whose phone this is, asked again (Android's `onPersonMismatch`
            // -> `askWhoseAgain`), once for each pair of the house's word and
            // the person held, so a list that keeps arriving does not ask over
            // and over.
            let key = "\(said ?? "-")|\(bound ?? "-")"
            let first = askedFor.withLock { all -> Bool in
                if all[clean] == key { return false }
                all[clean] = key
                return true
            }
            if first, let ask = mismatchBox.withLock({ $0 }) { ask(clean) }
            return false
        }
        askedFor.withLock { _ = $0.removeValue(forKey: clean) }
        return true
    }

    /// Told when the house names another person's chats than the one this
    /// phone thinks it is (the copy is wiped first): the app asks the house
    /// whose phone this is again.
    public func setPersonMismatch(_ f: (@Sendable (String) -> Void)?) {
        mismatchBox.withLock { $0 = f }
    }
    private let mismatchBox = Mutex<(@Sendable (String) -> Void)?>(nil)
    private let askedFor = Mutex<[String: String]>([:])

    /// Replace the open or archived list. `wipesSeen` is ``wipes`` from before the fetch.
    @discardableResult
    public func saveList(_ house: String, archived: Bool, _ list: ChatThreadList, wipesSeen: Int) -> Bool {
        guard personAllows(house, list.person) else { return false }
        var rows: [AwayCopyThread] = []
        for t in list.threads.prefix(Self.maxThreadsPerList) { rows.append(AwayCopyThread(t)) }
        let stamp: Int64 = clock()
        var saved = AwayCopyList(savedAt: stamp, threads: rows)
        saved.aiOff = list.aiOff
        saved.aiOffNotice = list.aiOffNotice
        return update(house, wipesSeen: wipesSeen) { snap in
            if archived { snap.archived = saved } else { snap.open = saved }
            // Both lists from one refresh (the second of the pair has landed):
            // the archived read, or an open read that finds the archived one fresh.
            // (An archived read with no open list saved yet is not a pair: the
            // open list may still hold chats the archived one doesn't.)
            var fresh = archived && snap.open != nil
            if let o = snap.open, let a = snap.archived, abs(o.savedAt - a.savedAt) <= Self.pairWindowMs { fresh = true }
            Self.pruneOrphans(&snap, now: stamp, bothListsFresh: fresh)
            return true
        }
    }

    /// A chat in neither stored list was deleted at the house (or moved
    /// between lists since one of them was read). Its messages go at the next
    /// archived-list read (the second read of a refresh, so both lists are
    /// fresh), or 24 hours after it was first found orphaned, whichever comes
    /// first; one found in a list again is not orphaned.
    static func pruneOrphans(_ snap: inout AwayCopySnapshot, now: Int64, bothListsFresh: Bool) {
        var ids = Set<Int64>()
        for t in snap.open?.threads ?? [] { ids.insert(t.id) }
        for t in snap.archived?.threads ?? [] { ids.insert(t.id) }
        var kept: [AwayCopyChat] = []
        for var chat in snap.chats {
            if ids.contains(chat.id) {
                chat.orphanedAt = nil
            } else if bothListsFresh {
                continue
            } else {
                let since = min(chat.orphanedAt ?? now, now)
                if now - since >= orphanMs { continue }
                chat.orphanedAt = since
            }
            kept.append(chat)
        }
        snap.chats = kept
    }

    /// Two list reads this close are one refresh.
    static let pairWindowMs: Int64 = 5 * 60 * 1000

    /// How long an orphaned chat's messages wait for an archived-list read.
    static let orphanMs: Int64 = 24 * 60 * 60 * 1000

    /// The person archived or unarchived a chat: its row moves to the other
    /// list now, and its saved messages stay.
    @discardableResult
    public func moveThread(_ house: String, id: Int64, archived: Bool, wipesSeen: Int) -> Bool {
        update(house, wipesSeen: wipesSeen) { snap in
            let from = archived ? snap.open : snap.archived
            guard var row = from?.threads.first(where: { $0.id == id }) else { return false }
            row.archived = archived
            if archived {
                snap.open?.threads.removeAll { $0.id == id }
                var list = snap.archived ?? AwayCopyList(savedAt: snap.open?.savedAt ?? 0, threads: [])
                list.threads.removeAll { $0.id == id }
                list.threads.insert(row, at: 0)
                snap.archived = list
            } else {
                snap.archived?.threads.removeAll { $0.id == id }
                var list = snap.open ?? AwayCopyList(savedAt: snap.archived?.savedAt ?? 0, threads: [])
                list.threads.removeAll { $0.id == id }
                list.threads.insert(row, at: 0)
                snap.open = list
            }
            return true
        }
    }

    /// Replace one chat's messages with the newest of `list`.
    @discardableResult
    public func saveChat(_ house: String, id: Int64, _ list: ChatMessageList, wipesSeen: Int) -> Bool {
        // A history that names its person is checked as a list is. One that
        // doesn't say is not checked against anything else: the lists' own
        // check and the binding cover it.
        guard personAllows(house, list.person) else { return false }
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
            return true
        }
    }

    /// `change` answers whether it changed anything; if not, nothing is written.
    private func update(_ house: String, wipesSeen: Int, _ change: (inout AwayCopySnapshot) -> Bool) -> Bool {
        let clean = ServerCredentials.normalize(house)
        guard !clean.isEmpty, wipes == wipesSeen, let binding = bindingOf(clean) else { return false }
        var snap: AwayCopySnapshot
        if let have = read(house: clean, binding: binding) {
            snap = trimmed(have)
        } else {
            snap = AwayCopySnapshot(house: clean, binding: binding)
        }
        guard change(&snap) else { return false }
        do {
            var json = try JSONEncoder().encode(snap)
            // Too big: the chats read longest ago go first (they are sorted
            // newest-read first), then the oldest rows of the lists.
            while json.count > maxJSON, !snap.chats.isEmpty {
                snap.chats.removeLast()
                json = try JSONEncoder().encode(snap)
            }
            while json.count > maxJSON {
                let o = snap.open?.threads.count ?? 0
                let a = snap.archived?.threads.count ?? 0
                guard o + a > 0 else { break }
                let drop = max(1, (o + a) / 10)
                if o >= a { snap.open?.threads.removeLast(min(drop, o)) } else { snap.archived?.threads.removeLast(min(drop, a)) }
                json = try JSONEncoder().encode(snap)
            }
            let sealed = try sealer.seal(json, context: Self.sealContext(house: clean, binding: binding))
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

    /// The copy goes. Counts at once; the file is removed here (one file, no
    /// Keychain work). Only if the file could NOT be removed is its key
    /// dropped as well (on the queue), so what is left can't be read. Every
    /// wipe empties the copy whatever house it was for: `houseGone` is
    /// deliberately not narrowed to one house (one enrolment exists at a time,
    /// and over-wiping only costs a refetch).
    public func forget() {
        wipeBox.withLock { $0 += 1 }
        // Whatever is showing the copy is told at once (any thread).
        let tells: [@Sendable () -> Void] = wipeWatchers.withLock { all in
            all.removeAll { $0.owner == nil }   // watchers whose owner has gone
            return all.map(\.tell)
        }
        for tell in tells { tell() }
        let after: Int = lock.withLock {
            removeFile(fileURL)
            removeFile(tempURL)
            return writes
        }
        if background { queue.async { [self] in finishWipe(writesThen: after) } } else { finishWipe(writesThen: after) }
    }

    /// Everything goes, whatever house it was for (the phone changed hands).
    public func forgetAll() { forget() }

    /// Only when the file is still there after the wipe AND nothing was saved
    /// since (a save made right after the wipe is never cut off from its key).
    private func finishWipe(writesThen: Int) {
        let stuck = lock.withLock { writes == writesThen && FileManager.default.fileExists(atPath: fileURL.path) }
        guard stuck else { return }
        sealer.dropKey()
        lock.withLock { if writes == writesThen { removeFile(fileURL) } }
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
            removeFile(fileURL)
        }
    }

    // MARK: files

    private var fileURL: URL { dir.appendingPathComponent(Self.fileName, isDirectory: false) }
    private var tempURL: URL { dir.appendingPathComponent(Self.fileName + ".tmp", isDirectory: false) }

    /// A temporary file, then a rename over the target. File protection `complete`.
    /// Called with `lock` held.
    private func write(_ data: Data) throws {
        _ = ListenOutbox.excludedFolder(dir)
        removeFile(tempURL)
        guard createFile(tempURL.path, data, [.protectionKey: FileProtectionType.complete]) else {
            throw CocoaError(.fileWriteUnknown)
        }
        guard rename(tempURL.path, fileURL.path) == 0 else {
            removeFile(tempURL)
            throw CocoaError(.fileWriteUnknown)
        }
        writes += 1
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

/// Notices a change of the signed-in person (not an admin sign-in or a shared
/// screen turning on, which move the same identity part for other reasons).
final class AwayCopyPersonWatch: @unchecked Sendable {
    private let lock = NSLock()
    private var last: (server: String, person: Int?)?

    /// True when a person seen signed in at this house is now another one, or
    /// none (they signed out). The first identity seen, one at another house,
    /// and a step from nobody to somebody (the owner read at launch, or a
    /// sign-in) only set the baseline: the binding in the sealed file already
    /// covers a person that differs across launches. A repeated or echoed
    /// `device_owner_changed` moves nothing here; a change of owner shows as
    /// the id changing once the app has re-read it.
    func moved(to now: PersonIdentity) -> Bool {
        lock.lock(); defer { lock.unlock() }
        defer { last = (now.server, now.personID) }
        guard let before = last, !before.server.isEmpty, before.server == now.server,
              let was = before.person else { return false }
        return was != now.personID
    }
}
