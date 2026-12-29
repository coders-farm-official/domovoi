import Foundation
import Observation

// ---------------------------------------------------------------------------
// Photos and files between friend houses on the iPhone (1.6.0, P2 and P3):
// the dashboard's `web/static/friend_shares.jsx` at phone width, over the
// web's `web/backend/api/friend_shares.py` (docs/API_REFERENCE.md, the
// `/v1/admin/friend-houses/shares` rows).
//
// What the phone does: the Shares list in and out (each share's sentence,
// its progress, Cancel where `can_cancel`, the data-cap line), the offer
// cards with Accept / Decline / Later (`can_answer`, `needs_sender_ok`,
// `sender_question`, `can_approve`), and "seen" for arrivals someone looked
// at. Who may do what is the server's call: the phone draws a control only
// where a flag says so, and shows the server's own sentence when it says no.
//
// `text`, `sender_question`, `data_cap_line`, `note` and every name come from
// the server (a note and a name from ANOTHER house): shown as written, with
// `Text(verbatim:)` only, never logged, never in a URL. A path carries only
// a checked 32-hex share id.
// ---------------------------------------------------------------------------

/// The share counts the status carries (`shares_unread`): offers waiting for
/// an answer here, and arrivals nobody has looked at.
public struct FhSharesUnread: Equatable, Sendable, Decodable {
    public let offers: Int
    public let arrived: Int
    public let total: Int

    public init(offers: Int = 0, arrived: Int = 0, total: Int? = nil) {
        self.offers = offers
        self.arrived = arrived
        self.total = total ?? (offers + arrived)
    }

    enum CodingKeys: String, CodingKey { case offers, arrived, total }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        offers = max(0, c.fhInt64(.offers).map { Int(clamping: $0) } ?? 0)
        arrived = max(0, c.fhInt64(.arrived).map { Int(clamping: $0) } ?? 0)
        total = max(0, c.fhInt64(.total).map { Int(clamping: $0) } ?? (offers + arrived))
    }
}

/// The one notice the Friend Houses page shows until it is dismissed
/// (`status.notice`): a friend file closed after failed tries
/// (`invite_closed`), or a friend house that removed this one
/// (`unfriended`, "The Smiths removed you as a friend."). `text` is the
/// server's sentence, shown as written.
public struct FhNotice: Equatable, Sendable, Decodable {
    public let kind: String
    public let text: String
    public let at: String?

    public init(kind: String, text: String, at: String? = nil) {
        self.kind = kind
        self.text = text
        self.at = at
    }

    enum CodingKeys: String, CodingKey { case kind, text, at }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        kind = c.fhOptional(String.self, .kind) ?? ""
        // Plain, one line, capped: it came from another house's sentence.
        text = c.fhOptional(String.self, .text).flatMap(ServerNotice.tidy) ?? ""
        at = c.fhOptional(String.self, .at)
    }

    /// The notice that says a friend house removed this one.
    public static let unfriended = "unfriended"
}

/// One share, in or out (`GET /api/friend-houses/shares` `shares`). Only what
/// the phone draws or decides on.
public struct FhShare: Equatable, Sendable, Decodable, Identifiable {
    public let id: String
    /// `in` or `out`.
    public let direction: String
    /// `photos` or `files`.
    public let purpose: String
    public let friendId: String?
    public let friendName: String?
    /// The friend's album, when the share is one (photos).
    public let album: String?
    public let albumName: String?
    /// The album here, once there is one.
    public let albumId: Int64?
    public let senderName: String?
    /// offered, waiting, checking, accepted, moving, paused, done, declined,
    /// cancelled, expired, failed.
    public let state: String
    public let itemCount: Int
    public let itemsDone: Int
    public let note: String?
    /// The plain sentence to show; the phone maps no codes.
    public let text: String
    public let live: Bool
    /// Arrived and not seen yet.
    public let new: Bool
    public let dataCapLine: String?
    public let canCancel: Bool
    public let canAnswer: Bool
    public let canApprove: Bool
    public let canAllowSender: Bool
    public let needsSenderOk: Bool
    public let senderQuestion: String?
    public let defaultAlbumName: String?
    /// Files (P3): "Saved to: Documents → From <friend>" and who is
    /// responsible for what they send.
    public let savedTo: String?
    public let checks: String?

    public init(
        id: String, direction: String = "in", purpose: String = "photos", friendId: String? = nil,
        friendName: String? = nil, album: String? = nil, albumName: String? = nil, albumId: Int64? = nil,
        senderName: String? = nil, state: String = "offered", itemCount: Int = 0, itemsDone: Int = 0,
        note: String? = nil, text: String = "", live: Bool = false, new: Bool = false, dataCapLine: String? = nil,
        canCancel: Bool = false, canAnswer: Bool = false, canApprove: Bool = false, canAllowSender: Bool = false,
        needsSenderOk: Bool = false, senderQuestion: String? = nil, defaultAlbumName: String? = nil,
        savedTo: String? = nil, checks: String? = nil
    ) {
        self.id = id; self.direction = direction; self.purpose = purpose; self.friendId = friendId
        self.friendName = friendName; self.album = album; self.albumName = albumName; self.albumId = albumId
        self.senderName = senderName; self.state = state; self.itemCount = itemCount; self.itemsDone = itemsDone
        self.note = note; self.text = text; self.live = live; self.new = new; self.dataCapLine = dataCapLine
        self.canCancel = canCancel; self.canAnswer = canAnswer; self.canApprove = canApprove
        self.canAllowSender = canAllowSender; self.needsSenderOk = needsSenderOk
        self.senderQuestion = senderQuestion; self.defaultAlbumName = defaultAlbumName
        self.savedTo = savedTo; self.checks = checks
    }

    enum CodingKeys: String, CodingKey {
        case id, direction, purpose, album, state, note, text, live, new, checks
        case friendId = "friend_id", friendName = "friend_name", albumName = "album_name", albumId = "album_id"
        case senderName = "sender_name", itemCount = "item_count", itemsDone = "items_done"
        case dataCapLine = "data_cap_line", canCancel = "can_cancel", canAnswer = "can_answer"
        case canApprove = "can_approve", canAllowSender = "can_allow_sender", needsSenderOk = "needs_sender_ok"
        case senderQuestion = "sender_question", defaultAlbumName = "default_album_name", savedTo = "saved_to"
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.fhOptional(String.self, .id) ?? ""
        direction = c.fhOptional(String.self, .direction) ?? ""
        purpose = c.fhOptional(String.self, .purpose) ?? "photos"
        friendId = c.fhOptional(String.self, .friendId)
        friendName = c.fhOptional(String.self, .friendName)
        album = c.fhOptional(String.self, .album)
        albumName = c.fhOptional(String.self, .albumName)
        albumId = c.fhInt64(.albumId)
        senderName = c.fhOptional(String.self, .senderName)
        state = c.fhOptional(String.self, .state) ?? ""
        itemCount = max(0, c.fhInt64(.itemCount).map { Int(clamping: $0) } ?? 0)
        itemsDone = max(0, c.fhInt64(.itemsDone).map { Int(clamping: $0) } ?? 0)
        note = c.fhOptional(String.self, .note)
        text = c.fhOptional(String.self, .text) ?? ""
        live = c.fhOptional(Bool.self, .live) ?? false
        new = c.fhOptional(Bool.self, .new) ?? false
        dataCapLine = c.fhOptional(String.self, .dataCapLine)
        canCancel = c.fhOptional(Bool.self, .canCancel) ?? false
        canAnswer = c.fhOptional(Bool.self, .canAnswer) ?? false
        canApprove = c.fhOptional(Bool.self, .canApprove) ?? false
        canAllowSender = c.fhOptional(Bool.self, .canAllowSender) ?? false
        needsSenderOk = c.fhOptional(Bool.self, .needsSenderOk) ?? false
        senderQuestion = c.fhOptional(String.self, .senderQuestion)
        defaultAlbumName = c.fhOptional(String.self, .defaultAlbumName)
        savedTo = c.fhOptional(String.self, .savedTo)
        checks = c.fhOptional(String.self, .checks)
    }

    public var incoming: Bool { direction == "in" }
    public var files: Bool { purpose == "files" }

    /// The progress bar: while it moves and has items (the dashboard's `live`).
    public var progress: (done: Int, of: Int)? {
        guard state == "moving", itemCount > 0 else { return nil }
        return (min(itemsDone, itemCount), itemCount)
    }

    /// Accept waits for the admin's "allow this sender" tick.
    public func acceptable(allowSender: Bool) -> Bool {
        canAnswer && (!needsSenderOk || (canAllowSender && allowSender))
    }
}

struct FhSharesBody: Decodable {
    let shares: [FhShare]

    enum CodingKeys: String, CodingKey { case shares }

    init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        shares = (c.fhOptional([FhMaybe<FhShare>].self, .shares) ?? []).compactMap(\.value)
            .filter { FhPaths.isShareId($0.id) }
    }
}

/// One item of a files offer (`GET /api/friend-houses/shares/{id}` `items`).
public struct FhShareItem: Equatable, Sendable, Decodable {
    public let index: Int
    public let name: String
    public let type: String?
    public let size: Int64?
    public let flagText: String?

    public init(index: Int, name: String, type: String? = nil, size: Int64? = nil, flagText: String? = nil) {
        self.index = index; self.name = name; self.type = type; self.size = size; self.flagText = flagText
    }

    enum CodingKeys: String, CodingKey { case index, name, type, size, flagText = "flag_text" }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        index = c.fhInt64(.index).map { Int(clamping: $0) } ?? 0
        name = c.fhOptional(String.self, .name) ?? ""
        type = c.fhOptional(String.self, .type)
        size = c.fhInt64(.size)
        flagText = c.fhOptional(String.self, .flagText)
    }
}

/// A files offer's details: its items, where it lands, the free space after
/// it arrives, and who is responsible.
public struct FhShareDetail: Equatable, Sendable, Decodable {
    public let items: [FhShareItem]
    public let savedTo: String?
    public let freeAfter: String?
    public let checks: String?

    public init(items: [FhShareItem] = [], savedTo: String? = nil, freeAfter: String? = nil, checks: String? = nil) {
        self.items = items; self.savedTo = savedTo; self.freeAfter = freeAfter; self.checks = checks
    }

    enum CodingKeys: String, CodingKey { case items, checks, savedTo = "saved_to", freeAfter = "free_after" }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        items = (c.fhOptional([FhMaybe<FhShareItem>].self, .items) ?? []).compactMap(\.value)
        savedTo = c.fhOptional(String.self, .savedTo)
        freeAfter = c.fhOptional(String.self, .freeAfter)
        checks = c.fhOptional(String.self, .checks)
    }
}

/// A friend this phone may share with (`/shares/available` `friends`).
public struct FhShareFriend: Equatable, Sendable, Decodable, Identifiable {
    public let id: String
    public let name: String
    public let ready: Bool
    public let connectNote: String?

    public init(id: String, name: String, ready: Bool = true, connectNote: String? = nil) {
        self.id = id; self.name = name; self.ready = ready; self.connectNote = connectNote
    }

    enum CodingKeys: String, CodingKey { case id, name, ready, connectNote = "connect_note" }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.fhOptional(String.self, .id) ?? ""
        name = c.fhOptional(String.self, .name) ?? ""
        ready = c.fhOptional(Bool.self, .ready) ?? false
        connectNote = c.fhOptional(String.self, .connectNote)
    }
}

/// `GET /api/friend-houses/shares/available`: whether this phone may share at
/// all (the controls are hidden otherwise), and with whom.
public struct FhSharesAvailable: Equatable, Sendable, Decodable {
    public let canShare: Bool
    public let friends: [FhShareFriend]

    public init(canShare: Bool = false, friends: [FhShareFriend] = []) {
        self.canShare = canShare
        self.friends = friends
    }

    enum CodingKeys: String, CodingKey { case friends, canShare = "can_share" }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        canShare = c.fhOptional(Bool.self, .canShare) ?? false
        friends = (c.fhOptional([FhMaybe<FhShareFriend>].self, .friends) ?? []).compactMap(\.value)
            .filter { FhPaths.isFriendId($0.id) }
    }

    /// The friends a share can go to now.
    public var ready: [FhShareFriend] { friends.filter(\.ready) }
}

/// One share event (`GET /api/friend-houses/shares/events` `events`):
/// `share_offer` for an offer waiting here, `share_arrived` for an arrival
/// nobody has looked at. `text` is what a notification says, as written.
public struct FhShareEvent: Equatable, Sendable, Decodable {
    public let kind: String
    public let id: String
    public let text: String
    /// The friend it is from: their alert level decides what a notification
    /// may say, as for a message.
    public let friendId: String?
    /// What this house calls them.
    public let friendName: String?
    /// `photos` or `files`.
    public let purpose: String?

    public init(kind: String, id: String, text: String, friendId: String? = nil, friendName: String? = nil,
                purpose: String? = nil) {
        self.kind = kind
        self.id = id
        self.text = text
        self.friendId = friendId
        self.friendName = friendName
        self.purpose = purpose
    }

    enum CodingKeys: String, CodingKey {
        case kind, id, text, purpose, friendId = "friend_id", friendName = "friend_name"
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        kind = c.fhOptional(String.self, .kind) ?? ""
        id = c.fhOptional(String.self, .id) ?? ""
        text = c.fhOptional(String.self, .text) ?? ""
        friendId = c.fhOptional(String.self, .friendId)
        friendName = c.fhOptional(String.self, .friendName)
        purpose = c.fhOptional(String.self, .purpose)
    }

    public var arrived: Bool { kind == "share_arrived" }

    /// What the alerts remember it by: the kind's letter and the id, so an
    /// offer that later arrives is news twice.
    public var seenKey: String { (kind == "share_arrived" ? "a" : "o") + id }
}

struct FhShareEventsBody: Decodable {
    let events: [FhShareEvent]

    enum CodingKeys: String, CodingKey { case events }

    init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        events = (c.fhOptional([FhMaybe<FhShareEvent>].self, .events) ?? []).compactMap(\.value)
            .filter { FhPaths.isShareId($0.id) && ($0.kind == "share_offer" || $0.kind == "share_arrived") }
    }
}

/// `POST /api/photos/share-preview`, what the send sheet shows (the server
/// says all of it).
public struct FhPhotoPreview: Equatable, Sendable, Decodable {
    public let count: Int
    public let leftOut: [String]
    public let childrenLine: String?
    /// "1 photo hasn't been checked for faces", when the house says so.
    public let uncheckedLine: String?
    public let estimateSmaller: Int64?
    public let estimateFull: Int64?
    public let whatLeaves: String?
    public let responsible: String?
    public let repass: String?
    /// The responsibility notice to tick, or nil when none is needed.
    public let notice: String?

    public init(count: Int = 0, leftOut: [String] = [], childrenLine: String? = nil, uncheckedLine: String? = nil, estimateSmaller: Int64? = nil,
                estimateFull: Int64? = nil, whatLeaves: String? = nil, responsible: String? = nil,
                repass: String? = nil, notice: String? = nil) {
        self.count = count; self.leftOut = leftOut; self.childrenLine = childrenLine
        self.uncheckedLine = uncheckedLine
        self.estimateSmaller = estimateSmaller; self.estimateFull = estimateFull; self.whatLeaves = whatLeaves
        self.responsible = responsible; self.repass = repass; self.notice = notice
    }

    enum CodingKeys: String, CodingKey {
        case count, responsible, repass, notice
        case leftOut = "left_out", childrenLine = "children_line", uncheckedLine = "unchecked_line", estimate = "estimate_bytes", whatLeaves = "what_leaves"
    }

    enum EstimateKeys: String, CodingKey { case smaller, full }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        count = max(0, c.fhInt64(.count).map { Int(clamping: $0) } ?? 0)
        leftOut = (c.fhOptional([FhMaybe<String>].self, .leftOut) ?? []).compactMap(\.value)
        childrenLine = c.fhOptional(String.self, .childrenLine)
        uncheckedLine = c.fhOptional(String.self, .uncheckedLine).flatMap { fhBlank($0) ? nil : $0 }
        let e = try? c.nestedContainer(keyedBy: EstimateKeys.self, forKey: .estimate)
        estimateSmaller = e?.fhInt64(.smaller)
        estimateFull = e?.fhInt64(.full)
        whatLeaves = c.fhOptional(String.self, .whatLeaves)
        responsible = c.fhOptional(String.self, .responsible)
        repass = c.fhOptional(String.self, .repass)
        notice = c.fhOptional(String.self, .notice).flatMap { fhBlank($0) ? nil : $0 }
    }
}

/// `POST /api/photos/send-to-friend`'s answer.
public struct FhPhotoSent: Equatable, Sendable, Decodable {
    public let count: Int
    public let checking: Int
    public let leftOut: [String]

    public init(count: Int = 0, checking: Int = 0, leftOut: [String] = []) {
        self.count = count; self.checking = checking; self.leftOut = leftOut
    }

    enum CodingKeys: String, CodingKey { case count, checking, leftOut = "left_out" }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        count = max(0, c.fhInt64(.count).map { Int(clamping: $0) } ?? 0)
        checking = max(0, c.fhInt64(.checking).map { Int(clamping: $0) } ?? 0)
        leftOut = (c.fhOptional([FhMaybe<String>].self, .leftOut) ?? []).compactMap(\.value)
    }
}

// MARK: - the routes

extension FhPaths {
    public static let shares = "/api/friend-houses/shares"
    public static let sharesAvailable = "/api/friend-houses/shares/available"
    public static let sharesEvents = "/api/friend-houses/shares/events"
    public static let sharesSeen = "/api/friend-houses/shares/seen"
    /// The page's one notice: `DELETE` dismisses it.
    public static let notice = "/api/friend-houses/notice"
    public static let photoPreview = "/api/photos/share-preview"
    public static let photoSend = "/api/photos/send-to-friend"

    /// A share's id: exactly 32 lowercase hex, as the server makes them.
    public static func isShareId(_ value: String?) -> Bool { isSharedListId(value) }

    /// One share, or one of its actions (`accept`, `decline`, `later`,
    /// `cancel`, `approve`).
    public static func share(_ id: String, _ action: FhShareAction? = nil) throws(FhRefusal) -> String {
        guard isShareId(id) else { throw FhRefusal.notASharedList }
        return "\(shares)/\(id)" + (action.map { "/\($0.rawValue)" } ?? "")
    }
}

/// What a person can do with a share, as the route's last word.
public enum FhShareAction: String, Sendable, CaseIterable {
    case accept, decline, later, cancel, approve
}

/// `{album_name?, allow_sender?}`, and nothing else.
struct FhShareAcceptBody: Encodable {
    let albumName: String?
    let allowSender: Bool?

    enum CodingKeys: String, CodingKey { case albumName = "album_name", allowSender = "allow_sender" }

    func encode(to encoder: any Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encodeIfPresent(albumName, forKey: .albumName)
        try c.encodeIfPresent(allowSender, forKey: .allowSender)
    }
}

struct FhSeenBody: Encodable {
    let ids: [String]
}

struct FhPhotoSendBody: Encodable {
    let friendId: String?
    let itemIds: [Int64]
    let resize: Bool
    let acceptNotice: Bool?

    enum CodingKeys: String, CodingKey {
        case resize, friendId = "friend_id", itemIds = "item_ids", acceptNotice = "accept_notice"
    }

    func encode(to encoder: any Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encodeIfPresent(friendId, forKey: .friendId)
        try c.encode(itemIds, forKey: .itemIds)
        try c.encode(resize, forKey: .resize)
        try c.encodeIfPresent(acceptNotice, forKey: .acceptNotice)
    }
}

extension FriendHousesApi {

    /// Shares in and out, newest first; only `friendId`'s when given (a
    /// friend's conversation).
    public func shares(server: String? = nil, friendId: String? = nil) async throws -> [FhShare] {
        var path = FhPaths.shares
        if let friendId {
            guard FhPaths.isFriendId(friendId) else { throw FhRefusal.notAFriendId }
            path += "?friend_id=\(friendId)"
        }
        let data = try await client.raw(method: "GET", path: path, onlyTo: server)
        return try DomovoiClient.decode(data, as: FhSharesBody.self).shares
    }

    /// One share with its items (a files offer's details).
    public func share(_ id: String, server: String? = nil) async throws -> FhShareDetail {
        let path = try FhPaths.share(id)
        let data = try await client.raw(method: "GET", path: path, onlyTo: server)
        return try DomovoiClient.decode(data, as: FhShareDetail.self)
    }

    /// Whether this phone may share at all. Never throws: anything but an
    /// answer is "no" (the controls stay hidden).
    public func sharesAvailable(server: String? = nil) async -> FhSharesAvailable {
        do throws(DomovoiError) {
            let data = try await client.raw(method: "GET", path: FhPaths.sharesAvailable, trackPairing: false, onlyTo: server)
            return (try? DomovoiClient.decode(data, as: FhSharesAvailable.self)) ?? FhSharesAvailable()
        } catch {
            return FhSharesAvailable()
        }
    }

    /// Offers waiting here and arrivals nobody has looked at, for the alerts.
    public func shareEvents(server: String? = nil) async throws -> [FhShareEvent] {
        let data = try await client.raw(method: "GET", path: FhPaths.sharesEvents, trackPairing: false, onlyTo: server)
        return try DomovoiClient.decode(data, as: FhShareEventsBody.self).events
    }

    /// These arrivals were seen here: they leave the events and the count.
    public func sharesSeen(_ ids: [String], server: String? = nil) async throws {
        let checked = ids.filter { FhPaths.isShareId($0) }
        guard !checked.isEmpty else { return }
        let body = try JSONEncoder().encode(FhSeenBody(ids: checked))
        _ = try await client.raw(method: "POST", path: FhPaths.sharesSeen, body: body, onlyTo: server)
    }

    /// Accept an offer: `albumName` for an album (nil keeps theirs),
    /// `allowSender` the admin's first-time tick.
    public func acceptShare(_ id: String, albumName: String? = nil, allowSender: Bool = false,
                            server: String? = nil) async throws {
        let path = try FhPaths.share(id, .accept)
        let named = albumName.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.flatMap { $0.isEmpty ? nil : $0 }
        let body = try JSONEncoder().encode(FhShareAcceptBody(albumName: named, allowSender: allowSender ? true : nil))
        _ = try await client.raw(method: "POST", path: path, body: body, onlyTo: server)
    }

    /// Decline, Later, Cancel or the admin's check of photos of children.
    public func shareAction(_ id: String, _ action: FhShareAction, server: String? = nil) async throws {
        let path = try FhPaths.share(id, action)
        _ = try await client.raw(method: "POST", path: path, body: DomovoiClient.emptyObject, onlyTo: server)
    }

    /// Dismiss the page's notice.
    public func dismissNotice(server: String? = nil) async throws {
        _ = try await client.raw(method: "DELETE", path: FhPaths.notice, onlyTo: server)
    }

    /// The send sheet's facts for these photos (and the friend, when picked).
    public func photoPreview(itemIds: [Int64], friendId: String?, resize: Bool,
                             server: String? = nil) async throws -> FhPhotoPreview {
        let friend = friendId.flatMap { FhPaths.isFriendId($0) ? $0 : nil }
        let body = try JSONEncoder().encode(FhPhotoSendBody(friendId: friend, itemIds: itemIds, resize: resize, acceptNotice: nil))
        let data = try await client.raw(method: "POST", path: FhPaths.photoPreview, body: body, onlyTo: server)
        return try DomovoiClient.decode(data, as: FhPhotoPreview.self)
    }

    /// Send these photos to a friend house, once.
    public func sendPhotos(itemIds: [Int64], friendId: String, resize: Bool, acceptNotice: Bool,
                           server: String? = nil) async throws -> FhPhotoSent {
        guard FhPaths.isFriendId(friendId) else { throw FhRefusal.notAFriendId }
        let body = try JSONEncoder().encode(
            FhPhotoSendBody(friendId: friendId, itemIds: itemIds, resize: resize, acceptNotice: acceptNotice))
        let data = try await client.raw(method: "POST", path: FhPaths.photoSend, body: body, timeout: 60, onlyTo: server)
        return (try? DomovoiClient.decode(data, as: FhPhotoSent.self)) ?? FhPhotoSent()
    }
}

// MARK: - the words

/// The Shares tab's words, the dashboard's (`friend_shares.jsx`).
public enum FhShareWords {
    public static let tab = "shares"
    public static let title = "Shares"
    public static let sub = "Photos and files between this house and friend houses, over fast transfer."
    public static let waitingHeading = "waiting for an answer"
    public static let inAndOutHeading = "in and out"
    /// Above a friend's share cards in their conversation.
    public static let inConversationHeading = "shares"
    public static let none = "nothing shared yet"
    public static let accept = "Accept"
    public static let decline = "Decline"
    public static let later = "Later"
    public static let cancel = "Cancel"
    public static let approve = "The photos are fine to send"
    /// What Later really does (`shares.later`): nothing changes, nothing is
    /// sent to the sender, and the offer stays "offered" here until it is
    /// answered or its 14 days run out (`EXPIRE_DAYS`: it then expires, and
    /// both houses are told).
    public static let laterSaid = "Nothing changed. It keeps waiting here for an answer, and expires after 14 days."
    public static let albumNameHere = "Album name here"
    public static let adminAnswers = "An admin answers this the first time."
    public static let declined = "declined"
    public static let accepted = "accepted"
    public static let cancelled = "cancelled"
    public static let approved = "sent on"
    public static let dismiss = "Dismiss"
    /// Where an album that arrived is: Photos, Albums.
    public static let openPhotos = "open Photos"

    /// An album's name without a leading "From <friend>" (the name this
    /// house gives an arrived album: "From The Smiths" or "From The Smiths:
    /// Beach"), so a line that already says who it is from doesn't say it
    /// twice: "" when nothing else is left, the name itself when it doesn't
    /// start so. Android's `albumTail`.
    public static func albumTail(_ albumName: String, friend: String?) -> String {
        let name = albumName.trimmingCharacters(in: .whitespacesAndNewlines)
        let head = "From \(FhWords.friendName(friend))"
        guard name.lowercased().hasPrefix(head.lowercased()) else { return name }
        let rest = name.dropFirst(head.count)
        // "From The Smiths: Beach" / "From The Smiths · Beach", never
        // "From The Smithsons".
        if let first = rest.first, first.isLetter || first.isNumber { return name }
        let marks = CharacterSet(charactersIn: ":\u{00B7}-\u{2013}\u{2014} ")
        return String(String.UnicodeScalarView(rest.unicodeScalars.drop(while: { marks.contains($0) })))
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// "From The Smiths · Camping" or "To The Smiths"; an arrived album
    /// named "From The Smiths" says it once, "From The Smiths: Beach" reads
    /// "From The Smiths · Beach" (Testing).
    public static func heading(_ s: FhShare) -> String {
        let who = FhWords.friendName(s.friendName)
        let head = s.incoming ? "From \(who)" : "To \(who)"
        guard let raw = s.albumName, !fhBlank(raw) else { return head }
        let album = s.incoming ? albumTail(raw, friend: s.friendName) : raw.trimmingCharacters(in: .whitespacesAndNewlines)
        return album.isEmpty ? head : "\(head) \u{00B7} \(album)"
    }

    /// The note the sender wrote, in quotes.
    public static func note(_ text: String) -> String { "\u{201C}\(text)\u{201D}" }

    /// The progress bar's words: "12 of 40 photos moved".
    public static func moved(_ done: Int, _ of: Int, files: Bool) -> String {
        "\(done) of \(of) \(files ? (of == 1 ? "file" : "files") : (of == 1 ? "photo" : "photos")) moved"
    }

    /// A files offer's item: "run.sh · script · 2 KB", a plain kind
    /// (``fhPlainKind(name:type:)``), never a MIME type. Its flag is its own
    /// line, in bold (``itemFlag(_:)``). Android's `fileLine`.
    public static func item(_ i: FhShareItem) -> String {
        [i.name, fhPlainKind(name: i.name, type: i.type), i.size.map(fhShareSize)].compactMap { $0 }
            .joined(separator: " \u{00B7} ")
    }

    /// An item's flag ("Program: only open it if you expected it"), or nil.
    public static func itemFlag(_ i: FhShareItem) -> String? {
        guard let flag = i.flagText?.trimmingCharacters(in: .whitespacesAndNewlines), !flag.isEmpty else { return nil }
        return flag
    }

    /// Where Files lists what isn't a document (Testing W-2). The server
    /// puts every received file in the shared Documents folder (its "Saved
    /// to: Documents → From <friend>"), and Files shows only documents in
    /// Documents: a picture, a program or an archive there is listed in
    /// Other, in the same "From <friend>" folder. Nil when every file is a
    /// document (``FileKinds/isDocument(_:)``, the server's list). Android's
    /// `otherLine`, word for word.
    public static func otherLine(_ items: [FhShareItem], friend: String?) -> String? {
        let names = items.map(\.name)
        let others = names.filter { !FileKinds.isDocument($0) }
        guard !others.isEmpty else { return nil }
        let place = "Other \u{2192} From \(FhWords.friendName(friend))"
        if others.count == names.count {
            return "In Files, \(others.count == 1 ? "it is" : "they are") in \(place)."
        }
        return "In Files, what isn\u{2019}t a document is in \(place)."
    }

    /// The chip's words with the count of shares to look at.
    public static func tabLabel(_ count: Int) -> String { count > 0 ? "\(tab) \(count)" : tab }
}

private let fhPictureExts: Set<String> = ["jpg", "jpeg", "png", "gif", "webp", "heic", "heif", "bmp", "tif", "tiff", "avif", "ico", "svg", "raw", "dng"]
private let fhVideoExts: Set<String> = ["mp4", "m4v", "mov", "webm", "mkv", "avi", "wmv", "3gp"]
private let fhAudioExts: Set<String> = ["mp3", "m4a", "m4b", "aac", "flac", "ogg", "oga", "opus", "wav", "wma"]
private let fhSheetExts: Set<String> = ["xlsx", "xls", "xlsm", "ods", "csv", "tsv", "numbers"]
private let fhDocExts: Set<String> = ["docx", "doc", "odt", "rtf", "pages"]
private let fhSlidesExts: Set<String> = ["pptx", "ppt", "odp", "key"]
private let fhWebExts: Set<String> = ["html", "htm"]
private let fhScriptExts: Set<String> = ["sh", "bash", "zsh", "ps1", "bat", "cmd", "vbs", "py", "js", "jsx", "ts", "tsx", "rb", "pl", "php"]
private let fhProgramExts: Set<String> = ["exe", "msi", "apk", "aab", "dmg", "pkg", "app", "deb", "rpm", "appimage", "jar", "com", "scr", "dll", "so", "bin", "elf"]
private let fhArchiveExts: Set<String> = ["zip", "7z", "rar", "tar", "gz", "tgz", "bz2", "xz", "zst", "iso"]
private let fhTextExts: Set<String> = ["txt", "md", "rst", "log", "json", "yaml", "yml", "ini", "toml", "conf", "cfg", "xml", "css", "sql", "c", "h", "cpp", "java", "go", "rs", "kt", "swift"]

/// A file's kind in plain words, for a files offer (Testing: "text/x-sh"
/// was shown as it came): picture, video, audio, PDF, document,
/// spreadsheet, slides, web page, script, program, archive, text, or file.
/// By the name's extension first, then the server's MIME `type`; never the
/// MIME type itself. Android's `fhPlainKind`, word for word.
public func fhPlainKind(name: String, type: String?) -> String {
    let dot = name.lastIndex(of: ".")
    var ext = ""
    if let dot, dot != name.startIndex, name.index(after: dot) != name.endIndex {
        ext = String(name[name.index(after: dot)...]).lowercased()
    }
    switch ext {
    case _ where fhPictureExts.contains(ext): return "picture"
    case _ where fhVideoExts.contains(ext): return "video"
    case _ where fhAudioExts.contains(ext): return "audio"
    case "pdf": return "PDF"
    case _ where fhSheetExts.contains(ext): return "spreadsheet"
    case _ where fhDocExts.contains(ext): return "document"
    case _ where fhSlidesExts.contains(ext): return "slides"
    case _ where fhWebExts.contains(ext): return "web page"
    case _ where fhScriptExts.contains(ext): return "script"
    case _ where fhProgramExts.contains(ext): return "program"
    case _ where fhArchiveExts.contains(ext): return "archive"
    case _ where fhTextExts.contains(ext): return "text"
    default: break
    }
    let mime = (type ?? "").lowercased().split(separator: ";", omittingEmptySubsequences: false).first
        .map { $0.trimmingCharacters(in: .whitespaces) } ?? ""
    func has(_ words: String...) -> Bool { words.contains { mime.contains($0) } }
    if mime.hasPrefix("image/") { return "picture" }
    if mime.hasPrefix("video/") { return "video" }
    if mime.hasPrefix("audio/") { return "audio" }
    if mime == "application/pdf" { return "PDF" }
    if has("spreadsheet", "excel") || mime == "text/csv" { return "spreadsheet" }
    if has("presentation", "powerpoint") { return "slides" }
    if has("wordprocessing", "msword") || mime == "application/rtf" { return "document" }
    if mime == "text/html" { return "web page" }
    if has("x-sh", "shellscript", "python", "javascript", "x-bat", "powershell") { return "script" }
    if has("executable", "x-msdownload", "x-msi", "android.package", "x-apple-diskimage", "x-mach", "x-elf",
           "java-archive") { return "program" }
    if has("zip", "x-7z", "x-rar", "x-tar", "gzip", "x-xz", "x-bzip") { return "archive" }
    if mime.hasPrefix("text/") { return "text" }
    return "file"
}

/// A size the dashboard's way (`fhShareSize`).
public func fhShareSize(_ n: Int64) -> String {
    if n >= 1_073_741_824 { return String(format: "%.1f GB", Double(n) / 1_073_741_824) }
    if n >= 1_048_576 { return String(format: "%.1f MB", Double(n) / 1_048_576) }
    if n >= 1024 { return "\(Int((Double(n) / 1024).rounded())) KB" }
    return "\(n) bytes"
}

/// What a failed share call shows: the server's own sentence when it sent
/// one (a 400, 403, 404, 409 or 413 says why in words a person reads:
/// "Only an adult on their own phone or browser, or an admin, can answer a
/// share.", a full disk, a sender to allow first), else "<action> failed
/// (<code>)", or the app's failure line when nothing answered.
public func fhShareProblem(_ action: String, _ error: any Error) -> String {
    if let error = error as? DomovoiError, let failure = error.failure,
       [400, 403, 404, 409, 413, 422].contains(failure.status), let said = fhDetail(failure.body) {
        return said
    }
    return fhProblem(action, error)
}

// MARK: - the Shares tab's state

/// The Shares tab: the list, each card's action and its sentence, a files
/// offer's details, and "seen" — the dashboard's `FhSharesCard` and
/// `FhShareCard` as a type the package tests drive. Read with the other
/// Friend Houses lists (``FriendHousesModel/readAll()``), every 15 s while
/// the screen is up; every answer is held to the server it was asked of.
@MainActor
@Observable
public final class FhSharesModel {

    public private(set) var list: FhRead<[FhShare]>?
    /// Shares with an action in flight, by id.
    public private(set) var busy: Set<String> = []
    /// A card's last sentence (a refusal, or Later's), by id.
    public private(set) var said: [String: String] = [:]
    /// A files offer's details, by id, once asked for.
    public private(set) var details: [String: FhRead<FhShareDetail>] = [:]
    /// A line for the shell's toast.
    public var toast: String?

    @ObservationIgnored private var server: String?
    @ObservationIgnored private var seenKey: String?
    private let api: FriendHousesApi
    private let active: @MainActor () -> String
    /// One friend's shares only (their conversation), or nil for all.
    public let friendId: String?

    public init(api: FriendHousesApi, active: @MainActor @escaping () -> String, friendId: String? = nil) {
        self.api = api
        self.active = active
        self.friendId = friendId
    }

    private func still(_ asked: String) -> Bool {
        ServerCredentials.normalize(active()) == ServerCredentials.normalize(asked)
    }

    /// Offers first, then everything else, in the server's order.
    public var waiting: [FhShare] { list?.value?.filter(\.canAnswer) ?? [] }
    public var rest: [FhShare] { list?.value?.filter { !$0.canAnswer } ?? [] }

    /// The cards a friend's conversation shows (the web's
    /// `FhShareOffersFor`): that friend's shares that wait for an answer,
    /// are still moving, or arrived and nobody has looked yet, in the
    /// server's order. The rest stay in the Shares tab.
    public func forFriend(_ friendId: String?) -> [FhShare] {
        guard let friendId, !friendId.isEmpty else { return [] }
        return (list?.value ?? []).filter { s in s.friendId == friendId && (s.canAnswer || s.live || s.new) }
    }

    /// The phone moved house: nothing of the last one stays.
    public func reset() {
        list = nil
        busy = []
        said = [:]
        details = [:]
        toast = nil
        server = nil
        seenKey = nil
    }

    /// Read the list for `asked`; `look`: the person is looking at it now,
    /// so arrivals shown as new are seen.
    /// True when arrivals were marked seen (the badge can read again).
    @discardableResult
    public func read(_ asked: String, look: Bool) async -> Bool {
        let api = self.api
        let friend = friendId
        let next = await fhRead("load shares") { try await api.shares(server: asked, friendId: friend) }
        guard still(asked) else { return false }
        list = next
        server = asked
        return look ? await markSeen() : false
    }

    /// The arrivals shown as new were seen: once per set of them (the
    /// dashboard's `useFhShareSeen`). A failure is quiet; the next read tries
    /// again.
    /// True when it told the server (the badge can read again).
    @discardableResult
    public func markSeen() async -> Bool {
        guard let asked = server, still(asked) else { return false }
        let ids = (list?.value ?? []).filter { $0.new && $0.incoming }.map(\.id).sorted()
        let key = ids.joined(separator: ",")
        guard !ids.isEmpty, key != seenKey else { return false }
        seenKey = key
        do {
            try await api.sharesSeen(ids, server: asked)
            return true
        } catch {
            if still(asked) { seenKey = nil }
            return false
        }
    }

    /// A files offer's details, read once.
    public func loadDetail(_ id: String) async {
        guard FhPaths.isShareId(id), details[id] == nil, let asked = server, still(asked) else { return }
        let api = self.api
        let got = await fhRead("load the files") { try await api.share(id, server: asked) }
        guard still(asked) else { return }
        details[id] = got
    }

    /// Accept, with the album's name here and the admin's sender tick.
    public func accept(_ share: FhShare, albumName: String?, allowSender: Bool) async {
        guard share.acceptable(allowSender: allowSender) else { return }
        await act(share, "accept", done: FhShareWords.accepted) { api, id, asked in
            try await api.acceptShare(id, albumName: share.album != nil ? albumName : nil,
                                      allowSender: allowSender, server: asked)
        }
    }

    public func decline(_ share: FhShare) async {
        guard share.canAnswer else { return }
        await act(share, "decline", done: FhShareWords.declined) { api, id, asked in
            try await api.shareAction(id, .decline, server: asked)
        }
    }

    /// Later: nothing changes, and the card says so.
    public func later(_ share: FhShare) async {
        guard share.canAnswer else { return }
        await act(share, "later", done: nil, reread: false) { api, id, asked in
            try await api.shareAction(id, .later, server: asked)
        }
        if busy.contains(share.id) == false, said[share.id] == nil { said[share.id] = FhShareWords.laterSaid }
    }

    public func cancel(_ share: FhShare) async {
        guard share.canCancel, !share.canAnswer else { return }
        await act(share, "cancel", done: FhShareWords.cancelled) { api, id, asked in
            try await api.shareAction(id, .cancel, server: asked)
        }
    }

    public func approve(_ share: FhShare) async {
        guard share.canApprove else { return }
        await act(share, "approve", done: FhShareWords.approved) { api, id, asked in
            try await api.shareAction(id, .approve, server: asked)
        }
    }

    private func act(
        _ share: FhShare,
        _ action: String,
        done: String?,
        reread: Bool = true,
        _ call: (FriendHousesApi, String, String) async throws -> Void
    ) async {
        let id = share.id
        guard FhPaths.isShareId(id), !busy.contains(id), let asked = server, still(asked) else { return }
        busy.insert(id)
        said[id] = nil
        defer { if still(asked) { busy.remove(id) } }
        do {
            try await call(api, id, asked)
            guard still(asked) else { return }
            if let done { toast = done }
            if reread { await read(asked, look: false) }
        } catch {
            guard still(asked) else { return }
            said[id] = fhShareProblem(action, error)
        }
    }

    /// The toast's line, once.
    public func takeToast() -> String? {
        defer { toast = nil }
        return toast
    }
}

// MARK: - "Send to a friend" for photos

/// The photo send sheet (the dashboard's `FhShareSheet` for picked photos):
/// the friend, "Make photos smaller", and the server's preview of what
/// leaves, what is left out and why, photos of children and the
/// responsibility lines; then the send. Held to the server it was opened on.
@MainActor
@Observable
public final class FhPhotoSendModel {

    public let itemIds: [Int64]
    public let friends: [FhShareFriend]
    public var friendId: String
    public var smaller = true
    public var noticeTicked = false
    public private(set) var preview: FhPhotoPreview?
    public private(set) var problem: String?
    public private(set) var busy = false

    private let api: FriendHousesApi
    private let server: String

    public init(itemIds: [Int64], available: FhSharesAvailable, api: FriendHousesApi, server: String) {
        self.itemIds = itemIds
        friends = available.ready
        friendId = available.ready.first?.id ?? ""
        self.api = api
        self.server = server
    }

    public var friend: FhShareFriend? { friends.first { $0.id == friendId } }

    public var estimate: Int64? { smaller ? preview?.estimateSmaller : preview?.estimateFull }

    public var canSend: Bool {
        guard !busy, FhPaths.isFriendId(friendId), let p = preview, p.count > 0 else { return false }
        return p.notice == nil || noticeTicked
    }

    /// Ask the server what would go (again after a change of friend or size).
    public func refresh() async {
        let friend = FhPaths.isFriendId(friendId) ? friendId : nil
        do {
            preview = try await api.photoPreview(itemIds: itemIds, friendId: friend, resize: smaller, server: server)
            problem = nil
        } catch {
            problem = fhShareProblem("check the photos", error)
        }
    }

    /// Send: what the toast says, or nil when it didn't go (``problem`` says why).
    public func send() async -> String? {
        guard canSend else { return nil }
        busy = true
        defer { busy = false }
        do {
            let sent = try await api.sendPhotos(itemIds: itemIds, friendId: friendId, resize: smaller,
                                                acceptNotice: noticeTicked, server: server)
            return PhotosOrganizeRules.sentLine(sent)
        } catch {
            problem = fhShareProblem("send", error)
            return nil
        }
    }
}
