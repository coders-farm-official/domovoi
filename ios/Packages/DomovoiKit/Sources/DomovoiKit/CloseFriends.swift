import Foundation

// ---------------------------------------------------------------------------
// Close friends in Friend houses (1.6.0). The house keeps an eye on a few
// "close" friends (at most `close_max`, which the server sends: never
// hard-coded here); every other friend is looked up only when somebody asks.
// The words and the rules are the dashboard's (web/static/friend_houses.jsx),
// at phone width. All of it is the admin's: the friends list is the
// "friends & connections" tab, which is there only with admin.
//
// An older house sends none of the new fields. A missing `close_max` means
// that house has no close friends: no toggle, no groups, no check.
// ---------------------------------------------------------------------------

public enum FhCloseWords {
    public static func header(_ count: Int, _ max: Int) -> String { "Close friends (\(count) of \(max))" }
    public static let friendsHeader = "Friends"
    public static let none = "none yet"
    public static let make = "Make close friend"
    public static let remove = "Not a close friend"
    /// Beside the header when the close group is full.
    public static func full(_ max: Int) -> String { "Up to \(max) close friends" }
    public static func note(_ max: Int) -> String {
        "Domovoi now keeps an eye on up to \(max) close friends: the ones you heard from most recently. You can change them."
    }
    public static let gotIt = "Got it"
    public static let checking = "Checking\u{2026}"
    /// The toasts after a change (the dashboard's).
    public static let madeClose = "close friend"
    public static let removedClose = "not a close friend now"
    /// The accessibility label of a presence line that can be pressed.
    public static func checkNow(_ name: String) -> String { "\(name): check now" }

    /// For a house that sends no sentence of its own (an older one, whose
    /// limit is fixed): no number and no setting is promised. Android's
    /// `FhCloseWords.FRIENDS_FULL`.
    public static let friendsFull = "This house has reached its limit of friends. Remove a friend to add another."
    /// The longest `friend_full_words` shown; a longer one is not ours, so the
    /// fallback is shown instead (Android's `FULL_WORDS_MAX`).
    public static let fullWordsMax = 300
    /// What another house's being full says on a request (the server's own
    /// sentence, shown as it comes in the request's `last_error`).
    public static let requestToFullHouse = "That house has reached its limit of friends."
}

public extension FhPaths {
    static let closeNoteDismiss = "\(status)/close-note/dismiss"

    static func friendClose(_ id: String) throws(FhRefusal) -> String {
        let path = try friend(id)
        return "\(path)/close"
    }

    static func friendCheck(_ id: String) throws(FhRefusal) -> String {
        let path = try friend(id)
        return "\(path)/check"
    }
}

/// The friends list is long enough to wait for a Tor connect: the web allows
/// 240 s, so the phone allows a little more.
public let fhCheckTimeout: TimeInterval = 250

/// `POST /friends/{id}/check`: whether that house is on, and whether this
/// call really dialled (`checked`) or only gave the view it had (once per
/// ten minutes the house dials).
public struct FhCheck: Equatable, Sendable, Decodable {
    public let online: Bool
    public let lastSeenAt: String?
    public let checked: Bool

    public init(online: Bool = false, lastSeenAt: String? = nil, checked: Bool = false) {
        self.online = online
        self.lastSeenAt = lastSeenAt
        self.checked = checked
    }

    enum CodingKeys: String, CodingKey {
        case online, checked
        case lastSeenAt = "last_seen_at"
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        online = c.fhOptional(Bool.self, .online) ?? false
        lastSeenAt = c.fhOptional(String.self, .lastSeenAt)
        checked = c.fhOptional(Bool.self, .checked) ?? false
    }
}

/// Where one friend's check stands, for the view.
public enum FhCheckState: Equatable, Sendable {
    case checking
    case done(FhCheck)
}

struct FhCloseBody: Encodable {
    let close: Bool
}

struct FhCloseAnswer: Decodable {
    let close: Bool

    enum CodingKeys: String, CodingKey { case close }

    init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        close = c.fhOptional(Bool.self, .close) ?? false
    }
}

public extension FriendHousesApi {

    /// One on-demand look at a friend's house (household tier). It can take
    /// minutes: a long timeout, and it ends when the calling task is
    /// cancelled.
    func check(friendId: String, server: String? = nil) async throws -> FhCheck {
        let path = try FhPaths.friendCheck(friendId)
        let data = try await client.raw(
            method: "POST", path: path, body: DomovoiClient.emptyObject, timeout: fhCheckTimeout, onlyTo: server
        )
        return try DomovoiClient.decode(data, as: FhCheck.self)
    }
}

public extension FriendHousesAdminApi {

    /// Make a friend a close friend or not (admin). A 409 says why not.
    func setClose(friendId: String, close: Bool, headers: [String: String], onlyTo: String) async throws -> Bool {
        let path = try FhPaths.friendClose(friendId)
        let body = try JSONEncoder().encode(FhCloseBody(close: close))
        let data = try await client.raw(method: "PUT", path: path, body: body, headers: headers, onlyTo: onlyTo)
        return (try? DomovoiClient.decode(data, as: FhCloseAnswer.self))?.close ?? close
    }

    /// Clear the one-time note (admin).
    func dismissCloseNote(headers: [String: String], onlyTo: String) async throws {
        _ = try await client.raw(
            method: "POST", path: FhPaths.closeNoteDismiss, body: DomovoiClient.emptyObject,
            headers: headers, onlyTo: onlyTo
        )
    }
}

/// The friends list as the screen draws it.
public struct FhCloseLayout: Equatable, Sendable {
    /// False for an older house (no `close_max`): one plain list.
    public let grouped: Bool
    public let closeFriends: [FhFriend]
    public let others: [FhFriend]
    public let closeMax: Int

    public var full: Bool { grouped && closeFriends.count >= closeMax }

    /// "Close friends (2 of 8)"; nil when not grouped.
    public var header: String? { grouped ? FhCloseWords.header(closeFriends.count, closeMax) : nil }
    /// "Up to 8 close friends", beside the header, only when it is full.
    public var fullLine: String? { full ? FhCloseWords.full(closeMax) : nil }
    public var friendsHeader: String? { grouped && !others.isEmpty ? FhCloseWords.friendsHeader : nil }
    public var noneYet: String? { grouped && closeFriends.isEmpty ? FhCloseWords.none : nil }

    /// The toggle's label for this friend, or nil for no toggle: none on an
    /// older house, and no "Make close friend" while the close group is full.
    public func toggle(for friend: FhFriend) -> String? {
        guard grouped else { return nil }
        if friend.close { return FhCloseWords.remove }
        return full ? nil : FhCloseWords.make
    }

    /// A friend who isn't close is looked up when asked; a close friend's
    /// line is the house's own watching. An older house has no check.
    public func canCheck(_ friend: FhFriend) -> Bool { grouped && !friend.close }

    public static let plain = FhCloseLayout(grouped: false, closeFriends: [], others: [], closeMax: 0)
}

/// Close friends first and the rest after, each in the server's order.
public func fhCloseLayout(_ page: FhFriendsPage) -> FhCloseLayout {
    guard let max = page.closeMax, max > 0 else {
        return FhCloseLayout(grouped: false, closeFriends: [], others: page.friends, closeMax: 0)
    }
    return FhCloseLayout(
        grouped: true,
        closeFriends: page.friends.filter(\.close),
        others: page.friends.filter { !$0.close },
        closeMax: max
    )
}

/// The one-time note: only on a house that has close friends, only while the
/// server says so.
public func fhCloseNote(_ page: FhFriendsPage) -> String? {
    guard page.closeNote, let max = page.closeMax, max > 0 else { return nil }
    return FhCloseWords.note(max)
}

/// What a full house says: the server's `friend_full_words` as plain text,
/// trimmed; or ``FhCloseWords/friendsFull`` when the server sent none (an
/// older house), an empty one, one over ``FhCloseWords/fullWordsMax``
/// characters, or one with control characters (not a short line of text).
/// The same rule as Android's `fhFriendsFullWords`.
public func fhFriendsFullWords(_ words: String?) -> String {
    guard let text = words?.trimmingCharacters(in: .whitespacesAndNewlines), !text.isEmpty,
          text.count <= FhCloseWords.fullWordsMax,
          !text.unicodeScalars.contains(where: { $0.properties.generalCategory == .control })
    else { return FhCloseWords.friendsFull }
    return text
}

/// At `friend_max` friends: the sentence that stands where accepting a
/// friend would be. Nil on a house that doesn't say, or below the limit.
public func fhFriendCapSentence(_ page: FhFriendsPage) -> String? {
    guard let max = page.friendMax, max > 0, let count = page.friendCount, count >= max else { return nil }
    return fhFriendsFullWords(page.friendFullWords)
}

/// A friend's presence line: "Checking…" while a check runs, the checked
/// view once it lands, else what the list said.
public func fhPresenceLine(_ friend: FhFriend, check: FhCheckState?, nowMs: Int64) -> String? {
    switch check {
    case .checking:
        return FhCloseWords.checking
    case .done(let result):
        let fresh = FhFriend(
            id: friend.id, name: friend.name, house: friend.house, alert: friend.alert,
            verified: friend.verified, addedAt: friend.addedAt, online: result.online,
            lastSeenAt: result.lastSeenAt, close: friend.close, unconfirmed: friend.unconfirmed
        )
        return fhPresence(fresh, nowMs: nowMs)
    case nil:
        return fhPresence(friend, nowMs: nowMs)
    }
}
