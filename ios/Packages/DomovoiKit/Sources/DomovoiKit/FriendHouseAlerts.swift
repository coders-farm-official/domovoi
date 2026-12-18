import Foundation
import UserNotifications

// ---------------------------------------------------------------------------
// Friend Houses notifications on the iPhone, with UserNotifications at arm's
// length — Android's `friendhouses/FriendHouseAlerts.kt` (394473e2): the
// decision, and the check that feeds it. ``FriendHousesGate`` runs it after
// every status read; the package tests drive it against a fake sink and a
// stub server.
//
// Each friend's `alert` level (set by an admin on the dashboard) already
// governs what the rooms do with a new message; the phone follows it
// (owner decision 2: least intrusive by default):
//
//   inbox (the default)  the in-app unread badge only, no notification
//   sender               "A message from <name>", with no text
//   read                 the name and the message, cut to about 200
//                        characters, control characters taken out
//
// An alert level this build doesn't know notifies nothing (never louder).
//
// ### Where it runs: while the app is open, and nowhere else
//
// Android rides its background sync's tick (TimerSyncReceiver, about every
// 15 minutes on Wi-Fi). **The iPhone app has no background check at all**:
// its only background mode is `audio` (`ios/project.yml`,
// `DomovoiAppTests` pins it), its timers are scheduled ahead as local
// notifications rather than synced, and there is no `BGAppRefreshTask` —
// calendar sharing made the same call (``CalendarShareStrings``). Nothing
// is added for this: no push, nothing hosted (finding 38), no new background
// mode. So the check runs at each of the gate's reads — at start, on a
// server or token change, on reconnect, on coming back to the app and every
// minute while it is open — and the screen says so
// (``FhWords/phoneOpenOnly``).
//
// It asks `GET /api/friend-houses` for `unread` (the gate's read, shared),
// and only when that changed, the inbox, then the new messages of the
// conversations whose friend asked for more than the inbox. Shares are
// followed by id and state instead (``FriendHouseAlerts/decideShares``):
// their events are read at every check while any is waiting or arrived.
//
// Nothing here logs a name, a title or a message: only counts and the
// check's outcome (``FhTick``).
// ---------------------------------------------------------------------------

/// Notification text is cut to about this many characters.
public let fhNoteTextMax = 200

/// A name in a notification's title, likewise.
public let fhNoteNameMax = 60

/// One conversation's notification. `house` is its 64-hex house key (the
/// notification's slot); `newestId` the newest message it covers.
public struct FhNote: Equatable, Sendable {
    public let house: String
    public let title: String
    /// Nil for the `sender` level: the name only.
    public let text: String?
    public let count: Int
    public let newestId: Int64

    public init(house: String, title: String, text: String?, count: Int, newestId: Int64) {
        self.house = house
        self.title = title
        self.text = text
        self.count = count
        self.newestId = newestId
    }
}

public enum FhNotify {

    /// What a notification never carries (Android 22b3b9c8's `isUnsafe`):
    /// control characters (C0, DEL, C1), every format character (Unicode
    /// Cf: the bidi marks, embeddings, overrides and isolates, zero-width
    /// spaces and joiners U+200B-200D, U+2060-2064, the BOM U+FEFF, the tag
    /// characters U+E0001-E007F, the soft hyphen), and the line and
    /// paragraph separators U+2028/2029. The server strips the bidi and
    /// control ones already.
    static func isUnsafe(_ scalar: Unicode.Scalar) -> Bool {
        let c = scalar.value
        switch scalar.properties.generalCategory {
        case .control, .format, .lineSeparator, .paragraphSeparator: return true
        default: break
        }
        return c < 0x20 || (0x7F...0x9F).contains(c) || (0x200B...0x200F).contains(c)
            || (0x202A...0x202E).contains(c) || (0x2060...0x206F).contains(c) || c == 0xFEFF
            || (0xE0000...0xE007F).contains(c) || c == 0x061C
    }

    /// Message text for a notification: control characters out, line
    /// breaks kept (a tab or a carriage return becomes a space).
    public static func cleanText(_ raw: String) -> String {
        var out = String.UnicodeScalarView()
        for scalar in raw.unicodeScalars {
            let c = scalar.value
            if c == 0x0A {
                out.append(scalar)
            } else if c == 0x09 || c == 0x0D {
                out.append(" ")
            } else if isUnsafe(scalar) {
                continue
            } else {
                out.append(scalar)
            }
        }
        return String(out).trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// A name for a title: one line, control characters out, cut short.
    public static func cleanName(_ raw: String?) -> String {
        var one = cleanText(raw ?? "").replacingOccurrences(of: "\n", with: " ")
        while one.contains("  ") { one = one.replacingOccurrences(of: "  ", with: " ") }
        let cutName = cut(one.trimmingCharacters(in: .whitespaces), max: fhNoteNameMax)
        return cutName.isEmpty ? "a friend house" : cutName
    }

    /// `text` cut to `max` characters (code points, as the server counts,
    /// so never through a surrogate pair), with an ellipsis when it was
    /// longer.
    public static func cut(_ text: String, max: Int = fhNoteTextMax) -> String {
        let scalars = text.unicodeScalars
        if scalars.count <= max { return text }
        var kept = String(String.UnicodeScalarView(scalars.prefix(max)))
        while let last = kept.unicodeScalars.last, CharacterSet.whitespacesAndNewlines.contains(last) {
            kept.unicodeScalars.removeLast()
        }
        return kept + "…"
    }

    /// The notification for `count` new messages from `name`, the newest
    /// `body`, under the friend's `alert` level; nil for none (`inbox`, or a
    /// level this build doesn't know).
    public static func noteFor(
        alert: String?,
        house: String,
        name: String?,
        body: String?,
        count: Int,
        newestId: Int64
    ) -> FhNote? {
        guard count > 0 else { return nil }
        let who = cleanName(name)
        switch alert {
        case "sender":
            return FhNote(house: house, title: "A message from \(who)", text: nil, count: count, newestId: newestId)
        case "read":
            let text = cut(cleanText(body ?? ""))
            return FhNote(house: house, title: who, text: text.isEmpty ? nil : text, count: count, newestId: newestId)
        default:
            return nil
        }
    }
}

/// Where the notifications go. The iPhone's is ``FhNotificationSink``.
public protocol FhSink: Sendable {
    /// Notifications are on for this app.
    func canPost() async -> Bool
    func post(serverKey: String, note: FhNote) async
    /// Take back `house`'s notification: its messages were read.
    func withdraw(serverKey: String, house: String) async
    /// Take back every Friend Houses notification, delivered or pending, for
    /// any server: the phone is becoming a room.
    func withdrawAll() async
    /// A share's notification (1.6.0): the words the friend's alert level
    /// allows (``FhNotify/shareNote(_:alert:)``).
    func postShare(serverKey: String, id: String, text: String) async
    /// Take back a share's notification: it was answered or seen.
    func withdrawShare(serverKey: String, id: String) async
}

extension FhSink {
    public func postShare(serverKey: String, id: String, text: String) async {}
    public func withdrawShare(serverKey: String, id: String) async {}
}

/// What the check remembers per server between runs: the unread total it
/// last saw, and each conversation's newest message id it has dealt with.
public struct FhSeen: Equatable, Sendable, Codable {
    public var unread: Int
    public var lastIds: [String: Int64]
    /// The shares count last seen (1.6.0); nil until the first look at
    /// this server's shares, which is a baseline.
    public var shares: Int?
    /// The share events already dealt with: ``FhShareEvent/seenKey``.
    public var shareKeys: [String]

    public init(unread: Int = 0, lastIds: [String: Int64] = [:], shares: Int? = nil, shareKeys: [String] = []) {
        self.unread = unread
        self.lastIds = lastIds
        self.shares = shares
        self.shareKeys = shareKeys
    }

    enum CodingKeys: String, CodingKey { case unread, lastIds, shares, shareKeys }

    /// A blob from before shares reads as one with none looked at yet.
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        unread = try c.decodeIfPresent(Int.self, forKey: .unread) ?? 0
        lastIds = try c.decodeIfPresent([String: Int64].self, forKey: .lastIds) ?? [:]
        shares = try? c.decodeIfPresent(Int.self, forKey: .shares)
        shareKeys = (try? c.decodeIfPresent([String].self, forKey: .shareKeys)) ?? []
    }

    /// A key the store keeps: `o` or `a` and a 32-hex share id.
    public static func isShareKey(_ key: String) -> Bool {
        guard let first = key.first, first == "o" || first == "a" else { return false }
        return FhPaths.isShareId(String(key.dropFirst()))
    }
}

public protocol FhSeenStore: Sendable {
    func read(serverKey: String) -> FhSeen?
    func write(serverKey: String, seen: FhSeen)
}

/// What one check did (pinned by the tests).
public enum FhTick: Equatable, Sendable {
    /// Posted at least one notification.
    case notified
    /// Asked, and nothing new needed a notification.
    case quiet
    /// The first look at this server: what was there is the baseline.
    case baseline
    /// The phone is a room: nothing asked, nothing posted.
    case roomMode
    /// Friend Houses is off or not offered here: nothing more asked.
    case hidden
    /// No answer.
    case unreachable
    case notificationsOff
    case noServer
}

/// The decision, fed by the gate's status reads.
public final class FriendHouseAlerts: Sendable {

    let api: FriendHousesApi
    let store: any FhSeenStore
    let sink: any FhSink
    let serverKey: @Sendable (String) -> String?
    /// Never handed a name, a title or a message.
    let log: @Sendable (String) -> Void
    /// The phone is a room (``HouseholdLock``): nothing is asked or posted.
    let roomMode: @Sendable () -> Bool

    public init(
        api: FriendHousesApi,
        store: any FhSeenStore,
        sink: any FhSink,
        serverKey: @Sendable @escaping (String) -> String? = { AppContainer.serverKey($0) },
        roomMode: @Sendable @escaping () -> Bool = { false },
        log: @Sendable @escaping (String) -> Void = { _ in }
    ) {
        self.api = api
        self.store = store
        self.sink = sink
        self.serverKey = serverKey
        self.roomMode = roomMode
        self.log = log
    }

    /// Room mode began: every Friend Houses notification goes.
    public func withdrawAll() async {
        await sink.withdrawAll()
    }

    /// After a status read for `server`. Never throws. `shares`: the
    /// `/unread` read's shares count, used when the status carries none.
    public func afterStatus(_ availability: FhAvailability, server: String, shares: Int? = nil) async -> FhTick {
        let result: FhTick
        if roomMode() {
            result = .roomMode
        } else if ServerCredentials.isBlank(server) || serverKey(server) == nil {
            result = .noServer
        } else if !(await sink.canPost()) {
            result = .notificationsOff
        } else {
            switch availability {
            case .hidden: result = .hidden
            case .unknown: result = .unreachable
            case .shown(let status): result = await check(server: server, status: status, shares: shares)
            }
        }
        log("friend houses check: \(result)")
        return result
    }

    /// A conversation was opened here (and marked read): its notification
    /// goes.
    public func opened(server: String, house: String) async {
        guard let key = serverKey(server) else { return }
        await sink.withdraw(serverKey: key, house: house)
    }

    private func check(server: String, status: FhStatus, shares: Int?) async -> FhTick {
        guard let key = serverKey(server) else { return .noServer }
        do {
            let messages = try await decide(server: server, key: key, status: status)
            let total = status.sharesUnread?.total ?? shares
            let fromShares = try await decideShares(server: server, key: key, total: total)
            if messages == .notified || fromShares == .notified { return .notified }
            if messages == .baseline || fromShares == .baseline { return .baseline }
            return .quiet
        } catch {
            // The type only: an error's words could quote what the server sent.
            log("friend houses check failed: \(String(describing: type(of: error)))")
            return .unreachable
        }
    }

    private func decide(server: String, key: String, status: FhStatus) async throws -> FhTick {
        let stored = store.read(serverKey: key)
        let unread = max(0, status.unread)

        guard let seen = stored else {
            // First look: what is already there was there before this phone
            // was asked; the badge shows it, a notification would be old news.
            var ids: [String: Int64] = [:]
            if unread > 0 {
                for c in try await api.inbox(server: server).newestFirst() { ids[c.house] = c.lastId }
            }
            store.write(serverKey: key, seen: FhSeen(unread: unread, lastIds: ids))
            return .baseline
        }
        if unread == seen.unread { return .quiet }
        if unread == 0 {
            // Everything was read (here or elsewhere): take back what is shown.
            for house in seen.lastIds.keys.sorted() { await sink.withdraw(serverKey: key, house: house) }
            var next = seen
            next.unread = 0
            store.write(serverKey: key, seen: next)
            return .quiet
        }

        let inbox = try await api.inbox(server: server).newestFirst()
        let fresh = inbox.filter { c in
            c.unread > 0 && c.lastId > (seen.lastIds[c.house] ?? 0) && c.friendId != nil
        }
        var alerts: [String: String] = [:]
        if !fresh.isEmpty {
            for f in try await api.friends(server: server) { alerts[f.id] = f.alert }
        }
        for c in inbox where c.unread == 0 { await sink.withdraw(serverKey: key, house: c.house) }
        var posted = 0
        for c in fresh {
            guard let friendId = c.friendId, let alert = alerts[friendId], alert == "sender" || alert == "read"
            else { continue }
            let since = seen.lastIds[c.house] ?? 0
            let news = try await api.conversation(c.house, limit: FhPaths.page, server: server)
                .filter { $0.incoming && $0.state == "unread" && $0.id > since }
            guard let newest = news.max(by: { $0.id < $1.id }),
                  let note = FhNotify.noteFor(
                      alert: alert, house: c.house, name: c.name, body: newest.body,
                      count: news.count, newestId: newest.id
                  )
            else { continue }
            // A room that began while this check ran posts nothing.
            if roomMode() { break }
            await sink.post(serverKey: key, note: note)
            posted += 1
        }
        var ids = seen.lastIds
        for c in inbox { ids[c.house] = c.lastId }
        var next = seen
        next.unread = unread
        next.lastIds = ids
        store.write(serverKey: key, seen: next)
        log("friend houses: \(fresh.count) conversations with new messages, \(posted) notified")
        return posted > 0 ? .notified : .quiet
    }

    /// The shares' turn (1.6.0), after the messages'. The count alone can't
    /// say what changed (an accepted offer that arrives leaves it where it
    /// was, and a new offer can bring it back to a number already seen), so
    /// while anything is waiting or arrived the events are read at every
    /// check and each share is followed by its id and state: a notification
    /// for each offer or arrival not dealt with yet, under the friend's
    /// alert level as a message is (``FhNotify/shareNote(_:alert:)``). A
    /// share's notification has one slot, so its arrival replaces its offer;
    /// an event that has gone (answered, ended, or seen somewhere) takes its
    /// notification back. The first look at a server's shares is a baseline.
    /// Seeing an arrival (`POST /shares/seen`) is the Shares tab's, when a
    /// person looks.
    private func decideShares(server: String, key: String, total raw: Int?) async throws -> FhTick {
        guard let raw else { return .quiet }
        let total = max(0, raw)
        var seen = store.read(serverKey: key) ?? FhSeen()
        guard seen.shares != nil else {
            seen.shares = total
            var keys: [String] = []
            if total > 0 { keys = try await api.shareEvents(server: server).map(\.seenKey) }
            seen.shareKeys = keys
            store.write(serverKey: key, seen: seen)
            return .baseline
        }
        let shown = Set(seen.shareKeys.map { String($0.dropFirst()) })
        if total == 0 {
            // Nothing waiting or arrived: every share note goes, unasked.
            guard seen.shares != 0 || !shown.isEmpty else { return .quiet }
            for id in shown.sorted() { await sink.withdrawShare(serverKey: key, id: id) }
            seen.shares = 0
            seen.shareKeys = []
            store.write(serverKey: key, seen: seen)
            return .quiet
        }
        let events = try await api.shareEvents(server: server)
        let now = Set(events.map(\.id))
        for id in shown.subtracting(now).sorted() {
            await sink.withdrawShare(serverKey: key, id: id)
        }
        let known = Set(seen.shareKeys)
        let fresh = events.filter { !known.contains($0.seenKey) }
        var alerts: [String: String] = [:]
        if !fresh.isEmpty {
            for f in try await api.friends(server: server) { alerts[f.id] = f.alert }
        }
        var posted = 0
        for event in fresh {
            if roomMode() { break }
            guard let text = FhNotify.shareNote(event, alert: event.friendId.flatMap { alerts[$0] }) else {
                // Quiet at this level: an offer's note that is now an
                // arrival's still goes.
                if shown.contains(event.id) { await sink.withdrawShare(serverKey: key, id: event.id) }
                continue
            }
            await sink.postShare(serverKey: key, id: event.id, text: text)
            posted += 1
        }
        seen.shares = total
        seen.shareKeys = Array(events.map(\.seenKey).prefix(FhNotify.shareKeysMax))
        store.write(serverKey: key, seen: seen)
        log("friend houses: \(events.count) share events, \(posted) notified")
        return posted > 0 ? .notified : .quiet
    }
}

extension FhNotify {
    /// The share events the store remembers, at most (the server lists 50).
    public static let shareKeysMax = 100

    /// A share's notification under the friend's `alert` level, the
    /// messages' rule (``noteFor(alert:house:name:body:count:newestId:)``):
    /// `read` says the event's sentence (cleaned and cut), `sender` only the
    /// house and whether photos or files ("An offer of photos from The
    /// Smiths", "Files from The Smiths arrived"; no count, no person), and
    /// `inbox`, a level this build doesn't know, or no level at all (not a
    /// friend now) nothing. Android's `FhNotify.noteForShare`.
    public static func shareNote(_ event: FhShareEvent, alert: String?) -> String? {
        switch alert {
        case "read": return shareText(event.text)
        case "sender": return shareSenderText(event)
        default: return nil
        }
    }

    /// The `sender` level's words (Android's `shareSenderText`).
    public static func shareSenderText(_ event: FhShareEvent) -> String {
        let things = event.purpose == "files" ? "files" : "photos"
        let who = cleanName(event.friendName)
        return event.arrived ? "\(things.prefix(1).uppercased() + things.dropFirst()) from \(who) arrived"
            : "An offer of \(things) from \(who)"
    }

    /// A share's notification text: the server's sentence, control
    /// characters out, one line, cut short; nil when nothing is left.
    public static func shareText(_ raw: String) -> String? {
        var one = cleanText(raw).replacingOccurrences(of: "\n", with: " ")
        while one.contains("  ") { one = one.replacingOccurrences(of: "  ", with: " ") }
        let cutText = cut(one.trimmingCharacters(in: .whitespaces))
        return cutText.isEmpty ? nil : cutText
    }
}

// MARK: - the iPhone's sink and store

/// A conversation's notification slot: one per server and house, replaced as
/// more arrive (`friend_house:<serverKey>:<house>`, Android's tag).
public func fhNoteIdentifier(serverKey: String, house: String) -> String {
    "friend_house:\(serverKey):\(house)"
}

/// A share's notification slot, one per server and share (an offer's is
/// replaced by its arrival's): `friend_house:<serverKey>:share:<id>`, under
/// the sink's prefix, so room mode takes it back with the rest.
public func fhShareNoteIdentifier(serverKey: String, id: String) -> String {
    "friend_house:\(serverKey):share:\(id)"
}

/// Whether a Friend Houses notification's tap may open Friend houses: only
/// on the server that sent it (``AlertsTapTarget/chatThread(serverKey:thread:title:)``'s
/// rule). A tap from another house, or one with no key, is refused: its
/// inbox is not this house's.
public func fhTapAllowed(serverKey: String?, activeServer: String) -> Bool {
    guard let serverKey, let active = AppContainer.serverKey(activeServer) else { return false }
    return serverKey == active
}

/// Friend Houses' notifications, through the alerts' seam over
/// `UNUserNotificationCenter` (``AlertsNotificationCentre``): their own
/// thread, plain strings only, and a tap that opens Friend houses.
///
/// iOS has no public version for a locked screen (Android posts "A message
/// from a friend house" there); what a locked iPhone shows is the person's
/// own Show Previews setting.
public struct FhNotificationSink: FhSink {

    public static let thread = "friend_houses"

    /// The notification category: its hidden-previews placeholder is what a
    /// locked phone with previews hidden shows instead of the message (the
    /// `read` level carries one) — Android's public version, word for word.
    public static let category = "friend_houses"
    public static let hiddenPreviewsPlaceholder = "A message from a friend house"
    /// Every identifier this sink posts begins with it (any server).
    public static let identifierPrefix = "friend_house:"

    let centre: any AlertsNotificationCentre
    let roomMode: @Sendable () -> Bool

    public init(centre: any AlertsNotificationCentre, roomMode: @Sendable @escaping () -> Bool = { false }) {
        self.centre = centre
        self.roomMode = roomMode
    }

    public func canPost() async -> Bool {
        await centre.authorizationState().canPost
    }

    public func post(serverKey: String, note: FhNote) async {
        // A room shows no household message, whoever asks.
        guard !roomMode() else { return }
        await centre.add(Self.request(serverKey: serverKey, note: note))
    }

    public func withdrawAll() async {
        let delivered = Self.ours(await centre.deliveredIdentifiers())
        if !delivered.isEmpty { await centre.removeDelivered(delivered) }
        let pending = Self.ours(await centre.pendingIdentifiers())
        if !pending.isEmpty { await centre.removePending(pending) }
    }

    /// Of these identifiers, the Friend Houses ones (any server), once each.
    public static func ours(_ identifiers: [String]) -> [String] {
        var seen: Set<String> = []
        return identifiers.filter { $0.hasPrefix(identifierPrefix) && seen.insert($0).inserted }
    }

    #if os(iOS)
    /// Register the category with its placeholder, keeping every other
    /// category the app has. The app calls it once; a package test cannot
    /// (`UNUserNotificationCenter` needs a bundle). iPhone only: the macOS
    /// the package tests build for has no use for it.
    public static func registerCategory(on centre: UNUserNotificationCenter = .current()) async {
        let ours = UNNotificationCategory(
            identifier: category,
            actions: [],
            intentIdentifiers: [],
            hiddenPreviewsBodyPlaceholder: hiddenPreviewsPlaceholder,
            options: []
        )
        let others = await centre.notificationCategories().filter { $0.identifier != category }
        centre.setNotificationCategories(others.union([ours]))
    }
    #endif

    public func withdraw(serverKey: String, house: String) async {
        let id = fhNoteIdentifier(serverKey: serverKey, house: house)
        await centre.removeDelivered([id])
        await centre.removePending([id])
    }

    public func postShare(serverKey: String, id: String, text: String) async {
        guard !roomMode() else { return }
        await centre.add(Self.shareRequest(serverKey: serverKey, id: id, text: text))
    }

    public func withdrawShare(serverKey: String, id: String) async {
        let ident = fhShareNoteIdentifier(serverKey: serverKey, id: id)
        await centre.removeDelivered([ident])
        await centre.removePending([ident])
    }

    /// A share's notification: its `text` as the title, nothing else, and
    /// a tap that opens Friend houses. No category: the message's
    /// hidden-previews placeholder would say the wrong thing.
    public static func shareRequest(serverKey: String, id: String, text: String) -> AlertsRequest {
        AlertsRequest(
            identifier: fhShareNoteIdentifier(serverKey: serverKey, id: id),
            title: text,
            body: nil,
            threadIdentifier: thread,
            userInfo: [
                AlertsPayloadKey.route: FriendHousesGate.route,
                AlertsPayloadKey.serverKey: serverKey,
                AlertsPayloadKey.fhTab: FhTab.shares.rawValue,
            ],
            categoryIdentifier: nil
        )
    }

    /// The notification, as data.
    public static func request(serverKey: String, note: FhNote) -> AlertsRequest {
        AlertsRequest(
            identifier: fhNoteIdentifier(serverKey: serverKey, house: note.house),
            title: note.title,
            body: note.text,
            threadIdentifier: thread,
            userInfo: [AlertsPayloadKey.route: FriendHousesGate.route, AlertsPayloadKey.serverKey: serverKey],
            categoryIdentifier: category
        )
    }
}

/// ``FhSeen`` per server, in one blob of the app's defaults. House keys and
/// numbers only: no text.
public struct FhSeenBook: FhSeenStore {

    public static let key = "domovoi.friend-houses.seen"

    private let place: any SavedState

    public init(place: any SavedState = UserDefaultsSavedState(key: FhSeenBook.key)) {
        self.place = place
    }

    private func all() -> [String: FhSeen] {
        guard let blob = place.read(), let map = try? JSONDecoder().decode([String: FhSeen].self, from: blob)
        else { return [:] }
        return map
    }

    public func read(serverKey: String) -> FhSeen? {
        all()[serverKey]
    }

    public func write(serverKey: String, seen: FhSeen) {
        var map = all()
        map[serverKey] = FhSeen(
            unread: seen.unread,
            lastIds: seen.lastIds.filter { FhPaths.isHouseKey($0.key) },
            shares: seen.shares,
            shareKeys: seen.shareKeys.filter(FhSeen.isShareKey)
        )
        guard let blob = try? JSONEncoder().encode(map) else { return }
        place.write(blob)
    }
}
