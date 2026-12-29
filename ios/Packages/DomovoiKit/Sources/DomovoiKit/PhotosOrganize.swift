import Foundation

// ---------------------------------------------------------------------------
// Photos organizing (1.6.0, design note PHOTOS-ORGANIZE; the web's
// photos_organize.jsx), over /api/photos (web/backend/api/photos_organize.py).
// The twin of Android's `PhotoOrganizeModels.kt`, word for word:
//
//   GET  /api/photos/timeline?month=YYYY-MM&cursor=         the Timeline (opaque cursor)
//   GET  /api/photos/months                                 the month jump
//   GET  /api/photos/favorites?person_id=&cursor=           Mine, or "Liked by X"
//   GET  /api/photos/favorites/people                       who has liked something
//   PUT|DELETE /api/photos/items/{id}/favorite              the heart (can_like)
//   GET  /api/photos/items/{id}/albums                      a photo's albums, again
//   GET|POST /api/photos/albums                             albums (can_create, can_make_private)
//   GET|PATCH|DELETE /api/photos/albums/{id}                one album (can_edit)
//   POST|DELETE /api/photos/albums/{id}/items {item_ids}    add, take out (can_change_items)
//   GET  /api/photos/places, /places/items?name=|at_home=true|no_town=true
//   GET  /api/photos/memories?year=                         "On this day"
//   GET  /api/photos/items/{id}/similar?cursor=             More like this
//   GET  /api/photos/settings                               memories_on_home
//
// The server decides every permission and says so in each answer
// (can_create, can_change_items, can_edit, can_make_private, can_like,
// can_organize): a shared screen or a phone that isn't anyone's gets them
// false. The phone shows a control only when its flag is true, and leaves
// it out (never greys it out) otherwise.
//
// Photos only (owner, 2026-12-06): these lists hold photos, never videos (no
// `kind=` is sent; the server leaves videos out, and the phone drops one it
// sends anyway). Hearting a video or putting one in an album answers 422,
// whose `detail` is shown as the house wrote it.
// ---------------------------------------------------------------------------

/// A container's optional field, read leniently: a wrong type is nil.
private extension KeyedDecodingContainer {
    func opt<T: Decodable>(_ type: T.Type, _ key: Key) -> T? { (try? decodeIfPresent(type, forKey: key)) ?? nil }
    func str(_ key: Key) -> String { opt(String.self, key) ?? "" }
    func flag(_ key: Key) -> Bool { opt(Bool.self, key) ?? false }
    func int(_ key: Key) -> Int { opt(Int.self, key) ?? 0 }
    func rows<T: Decodable>(_ type: T.Type, _ key: Key) -> [T] { opt([Lenient<T>].self, key)?.compactMap(\.value) ?? [] }
}

// MARK: - wire models

/// One month of `GET /api/photos/months`.
public struct PhotoMonthCount: Equatable, Sendable, Decodable {
    public var year = 0, month = 0, count = 0
    public init(year: Int, month: Int, count: Int) { self.year = year; self.month = month; self.count = count }
    enum CodingKeys: String, CodingKey { case year, month, count }
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        year = c.int(.year); month = c.int(.month); count = c.int(.count)
    }
    public var key: PhotoMonth { PhotoMonth(year: year, month: month) }
}

struct PhotoMonthsAnswer: Decodable {
    let months: [PhotoMonthCount]
    enum CodingKeys: String, CodingKey { case months }
    init(from decoder: any Decoder) throws {
        months = try decoder.container(keyedBy: CodingKeys.self).rows(PhotoMonthCount.self, .months)
    }
}

/// Someone who has liked something (`GET /api/photos/favorites/people`).
public struct FavoritePerson: Equatable, Sendable, Decodable, Identifiable {
    public var id: Int64 = 0
    public var name = ""
    public var count = 0
    public init(id: Int64, name: String, count: Int = 0) { self.id = id; self.name = name; self.count = count }
    enum CodingKeys: String, CodingKey { case id, name, count }
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.opt(Int64.self, .id) ?? 0; name = c.str(.name); count = c.int(.count)
    }
}

/// `GET /api/photos/favorites/people`. `me`: this phone's person, nil when it is nobody's.
public struct FavoritePeople: Equatable, Sendable, Decodable {
    public var people: [FavoritePerson] = []
    public var me: Int64?
    public init(people: [FavoritePerson] = [], me: Int64? = nil) { self.people = people; self.me = me }
    enum CodingKeys: String, CodingKey { case people, me }
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        people = c.rows(FavoritePerson.self, .people); me = c.opt(Int64.self, .me)
    }
}

/// An album's cover, or a town's: always a photo.
public struct PhotoCover: Equatable, Sendable, Decodable {
    public var id: Int64 = 0
    public var libraryID = "", path = ""
    public var kind: String?
    public init(id: Int64, libraryID: String, path: String, kind: String? = nil) {
        self.id = id; self.libraryID = libraryID; self.path = path; self.kind = kind
    }
    enum CodingKeys: String, CodingKey { case id, path, kind, libraryID = "library_id" }
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.opt(Int64.self, .id) ?? 0; libraryID = c.str(.libraryID); path = c.str(.path); kind = c.opt(String.self, .kind)
    }
}

/// One album (`GET /api/photos/albums` `albums`, an album page's `album`).
public struct PhotoAlbum: Equatable, Sendable, Decodable, Identifiable {
    public var id: Int64 = 0
    public var name = ""
    public var isPrivate = false
    public var count = 0
    public var canEdit = false
    public var canChangeItems = false
    public var mine = false
    public var cover: PhotoCover?
    /// 1.6.0: an album that follows a friend house's (its photos come from
    /// them), or nil.
    public var follows: AlbumFollows?
    /// 1.6.0: the friend houses it is shared with, by name.
    public var sharedWith: [String] = []

    public init(id: Int64, name: String, isPrivate: Bool = false, count: Int = 0, canEdit: Bool = false,
                canChangeItems: Bool = false, mine: Bool = false, cover: PhotoCover? = nil,
                follows: AlbumFollows? = nil, sharedWith: [String] = []) {
        self.id = id; self.name = name; self.isPrivate = isPrivate; self.count = count; self.canEdit = canEdit
        self.canChangeItems = canChangeItems; self.mine = mine; self.cover = cover
        self.follows = follows; self.sharedWith = sharedWith
    }

    enum CodingKeys: String, CodingKey {
        case id, name, count, mine, cover, follows
        case isPrivate = "private", canEdit = "can_edit", canChangeItems = "can_change_items"
        case sharedWith = "shared_with"
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.opt(Int64.self, .id) ?? 0; name = c.str(.name); isPrivate = c.flag(.isPrivate); count = c.int(.count)
        canEdit = c.flag(.canEdit); canChangeItems = c.flag(.canChangeItems); mine = c.flag(.mine)
        cover = c.opt(PhotoCover.self, .cover)
        follows = c.opt(AlbumFollows.self, .follows).flatMap { $0.friendName.isEmpty ? nil : $0 }
        sharedWith = c.rows(String.self, .sharedWith)
    }
}

/// An album that follows a friend house's (`follows`): who, and what they
/// call it. Another house's words, shown as written.
public struct AlbumFollows: Equatable, Sendable, Decodable {
    public var friendName = ""
    public var theirTitle = ""
    public init(friendName: String, theirTitle: String) { self.friendName = friendName; self.theirTitle = theirTitle }
    enum CodingKeys: String, CodingKey { case friendName = "friend_name", theirTitle = "their_title" }
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        friendName = c.str(.friendName); theirTitle = c.str(.theirTitle)
    }
}

/// A photo received from a friend house (the item's `received`): who it
/// came from, and whether this phone may make its own copy.
public struct PhotoReceived: Equatable, Sendable, Decodable {
    public var friendName = ""
    public var canCopy = false
    public init(friendName: String, canCopy: Bool) { self.friendName = friendName; self.canCopy = canCopy }
    enum CodingKeys: String, CodingKey { case friendName = "friend_name", canCopy = "can_copy" }
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        friendName = c.str(.friendName); canCopy = c.flag(.canCopy)
    }
}

/// `GET /api/photos/albums`.
public struct PhotoAlbums: Equatable, Sendable, Decodable {
    public var albums: [PhotoAlbum] = []
    public var canCreate = false
    public var canMakePrivate = false
    public init(albums: [PhotoAlbum] = [], canCreate: Bool = false, canMakePrivate: Bool = false) {
        self.albums = albums; self.canCreate = canCreate; self.canMakePrivate = canMakePrivate
    }
    enum CodingKeys: String, CodingKey { case albums, canCreate = "can_create", canMakePrivate = "can_make_private" }
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        albums = c.rows(PhotoAlbum.self, .albums); canCreate = c.flag(.canCreate); canMakePrivate = c.flag(.canMakePrivate)
    }
}

/// An album page's head (`GET /api/photos/albums/{id}` `album`).
struct PhotoAlbumHead: Decodable {
    let album: PhotoAlbum?
    enum CodingKeys: String, CodingKey { case album }
    init(from decoder: any Decoder) throws {
        album = try decoder.container(keyedBy: CodingKeys.self).opt(PhotoAlbum.self, .album)
    }
}

/// An album a photo is in (details' `albums`).
public struct AlbumRef: Equatable, Sendable, Decodable, Identifiable {
    public var id: Int64 = 0
    public var name = ""
    public var isPrivate = false
    public init(id: Int64, name: String, isPrivate: Bool = false) { self.id = id; self.name = name; self.isPrivate = isPrivate }
    enum CodingKeys: String, CodingKey { case id, name, isPrivate = "private" }
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.opt(Int64.self, .id) ?? 0; name = c.str(.name); isPrivate = c.flag(.isPrivate)
    }
}

/// Someone who liked a photo (details' `liked_by`).
public struct LikedBy: Equatable, Sendable, Decodable {
    public var id: Int64 = 0
    public var name = ""
    public init(id: Int64, name: String) { self.id = id; self.name = name }
    enum CodingKeys: String, CodingKey { case id, name }
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.opt(Int64.self, .id) ?? 0; name = c.str(.name)
    }
}

/// `PUT` / `DELETE /api/photos/items/{id}/favorite`.
public struct FavoriteAnswer: Equatable, Sendable, Decodable {
    public var favorite = false
    public var likedBy: [LikedBy]?
    enum CodingKeys: String, CodingKey { case favorite, likedBy = "liked_by" }
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        favorite = c.flag(.favorite); likedBy = c.opt([Lenient<LikedBy>].self, .likedBy)?.compactMap(\.value)
    }
}

struct ItemAlbumsAnswer: Decodable {
    let albums: [AlbumRef]
    let received: PhotoReceived?
    enum CodingKeys: String, CodingKey { case albums, received }
    init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        albums = c.rows(AlbumRef.self, .albums)
        received = c.opt(PhotoReceived.self, .received)
    }
}

/// A town of `GET /api/photos/places`.
public struct PlaceTown: Equatable, Sendable, Decodable {
    public var name = ""
    public var count = 0
    public var cover: PhotoCover?
    public init(name: String, count: Int, cover: PhotoCover? = nil) { self.name = name; self.count = count; self.cover = cover }
    enum CodingKeys: String, CodingKey { case name, count, cover }
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = c.str(.name); count = c.int(.count); cover = c.opt(PhotoCover.self, .cover)
    }
}

/// `GET /api/photos/places`. `atHome`: nil when no Home location is set.
public struct PhotoPlaces: Equatable, Sendable, Decodable {
    public var places: [PlaceTown] = []
    public var atHome: Int?
    public var noTown = 0
    public init(places: [PlaceTown] = [], atHome: Int? = nil, noTown: Int = 0) {
        self.places = places; self.atHome = atHome; self.noTown = noTown
    }
    enum CodingKeys: String, CodingKey { case places, atHome = "at_home", noTown = "no_town" }
    enum HomeKeys: String, CodingKey { case count }
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        places = c.rows(PlaceTown.self, .places); noTown = c.int(.noTown)
        if let h = try? c.nestedContainer(keyedBy: HomeKeys.self, forKey: .atHome) { atHome = h.opt(Int.self, .count) ?? 0 }
    }
    /// Nothing to list at all.
    public var isEmpty: Bool { places.isEmpty && (atHome ?? 0) == 0 && noTown == 0 }
}

/// One year of "On this day".
public struct MemoryGroup: Equatable, Sendable, Decodable {
    public var year = 0, yearsAgo = 0, count = 0
    public var title = ""
    public var items: [MediaHit] = []
    public init(year: Int, yearsAgo: Int = 0, count: Int, title: String, items: [MediaHit]) {
        self.year = year; self.yearsAgo = yearsAgo; self.count = count; self.title = title; self.items = items
    }
    enum CodingKeys: String, CodingKey { case year, count, title, items, yearsAgo = "years_ago" }
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        year = c.int(.year); yearsAgo = c.int(.yearsAgo); count = c.int(.count); title = c.str(.title)
        items = c.rows(MediaHit.self, .items)
    }
}

/// `GET /api/photos/memories`.
public struct PhotoMemories: Equatable, Sendable, Decodable {
    public var date: String?
    public var groups: [MemoryGroup] = []
    public init(date: String? = nil, groups: [MemoryGroup] = []) { self.date = date; self.groups = groups }
    enum CodingKeys: String, CodingKey { case date, groups }
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        date = c.opt(String.self, .date); groups = c.rows(MemoryGroup.self, .groups)
    }
}

/// `GET /api/photos/settings`.
public struct PhotosSettings: Equatable, Sendable, Decodable {
    public var memoriesOnHome = false
    public init(memoriesOnHome: Bool = false) { self.memoriesOnHome = memoriesOnHome }
    enum CodingKeys: String, CodingKey { case memoriesOnHome = "memories_on_home" }
    public init(from decoder: any Decoder) throws {
        memoriesOnHome = try decoder.container(keyedBy: CodingKeys.self).flag(.memoriesOnHome)
    }
}

/// A page of More like this: `capped` says it stopped at its 300.
public struct SimilarPage: Sendable, Decodable {
    public var items: [MediaHit] = []
    public var hasMore = false
    public var nextCursor: String?
    public var capped = false
    enum CodingKeys: String, CodingKey { case items, capped, hasMore = "has_more", nextCursor = "next_cursor" }
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        items = c.rows(MediaHit.self, .items); hasMore = c.flag(.hasMore)
        nextCursor = c.opt(String.self, .nextCursor); capped = c.flag(.capped)
    }
}

// MARK: - the tabs

/// Photos' tabs, in the owner's order.
public enum PhotosTab: String, CaseIterable, Sendable {
    case timeline, favorites, albums, folders, people, places
    public var label: String { rawValue }
}

/// A place's page: a town by name, "At home", or "No town found".
public enum PhotoPlaceKey: Hashable, Sendable {
    case town(String)
    case atHome
    case noTown

    public var title: String {
        switch self {
        case .town(let name): return name
        case .atHome: return "At home"
        case .noTown: return "No town found"
        }
    }
}

// MARK: - the rules, the routes and the words

public enum PhotosOrganizeRules {

    /// The exact words for a private album (the owner's).
    public static let privateAlbumLabel = "Only me (the photos stay in Pictures for everyone)"
    public static let householdAlbumLabel = "Everyone at home"
    /// More like this: a page, and the most it ever shows.
    public static let similarPage = 30
    public static let similarCapped = "That’s the 300 closest."
    /// The longest album name the server takes.
    public static let albumNameMax = 80

    /// Which tabs show. Favorites (who liked what) and Places never on a
    /// shared screen; Places only while photo locations are on; People only
    /// while faces are shown (``facesShown(facesEnabled:shared:)``).
    public static func tabs(facesOn: Bool, shared: Bool, placesOn: Bool) -> [PhotosTab] {
        PhotosTab.allCases.filter {
            switch $0 {
            case .favorites: return !shared
            case .people: return facesOn && !shared
            case .places: return placesOn && !shared
            default: return true
            }
        }
    }

    /// The People tab and the faces pages: only while "Recognize faces" is on
    /// as the server says (`/api/faces/status` `enabled`; a refusal, which is
    /// what a guest gets, or no answer yet is nil: hidden), never on a shared
    /// screen. The web's rule (`PhotosPage`, `useFacesPage`): it no longer
    /// also needs understanding on.
    public static func facesShown(facesEnabled: Bool?, shared: Bool) -> Bool {
        facesEnabled == true && !shared
    }

    // MARK: routes

    static func enc(_ s: String) -> String { VideoPath.esc(s) }

    private static func query(_ parts: [(String, String?)]) -> String {
        let kept = parts.compactMap { k, v in v.map { "\(k)=\($0)" } }
        return kept.isEmpty ? "" : "?" + kept.joined(separator: "&")
    }

    public static func monthParam(_ m: PhotoMonth) -> String { String(format: "%04d-%02d", m.year, m.month) }

    /// The Timeline: photos only, so no `kind=`.
    ///
    /// `sort=oldest` only for the oldest first, as the dashboard asks
    /// (newest is the server's own default).
    public static func timelinePath(month: PhotoMonth?, sort: PhotosSort = .newest) -> String {
        "/api/photos/timeline" + query([("month", month.map(monthParam)), ("sort", sort == .oldest ? "oldest" : nil)])
    }

    /// The Timeline asked for an order no house has. One that takes `sort`
    /// refuses it (a 422); an older one (1.5.0 to 1.6.1) ignores a query it
    /// does not know and answers (a page of one).
    public static let sortProbePath = "/api/photos/timeline?limit=1&sort=probe"

    /// What the probe's answer says: only a refusal of the value means the
    /// house takes `sort`; an answer, or no such page, means it does not. No
    /// status (no reply), or any other (a refusal of who is asking, a server
    /// error), settles nothing.
    public static func sortSupport(afterStatus status: Int?) -> PhotosSortSupport {
        switch status {
        case 422?: return .supported
        case 200?, 404?: return .absent
        default: return .unknown
        }
    }

    public static let monthsPath = "/api/photos/months"

    public static func favoritesPath(personID: Int64) -> String { "/api/photos/favorites?person_id=\(personID)" }
    public static let favoritePeoplePath = "/api/photos/favorites/people"
    public static let albumsPath = "/api/photos/albums"
    public static func albumPath(_ id: Int64) -> String { "/api/photos/albums/\(id)" }
    public static func albumItemsPath(_ id: Int64) -> String { "/api/photos/albums/\(id)/items" }
    public static func favoritePath(_ itemID: Int64) -> String { "/api/photos/items/\(itemID)/favorite" }
    public static func itemAlbumsPath(_ itemID: Int64) -> String { "/api/photos/items/\(itemID)/albums" }
    public static func ownCopyPath(_ itemID: Int64) -> String { "/api/photos/items/\(itemID)/make-own-copy" }
    public static let placesPath = "/api/photos/places"
    public static func placeItemsPath(_ key: PhotoPlaceKey) -> String {
        switch key {
        case .town(let name): return "/api/photos/places/items?name=" + enc(name)
        case .atHome: return "/api/photos/places/items?at_home=true"
        case .noTown: return "/api/photos/places/items?no_town=true"
        }
    }
    public static func memoriesPath(year: Int?) -> String { "/api/photos/memories" + query([("year", year.map { "\($0)" })]) }
    /// More like this: the cursor is the page before's, as given (no `limit`:
    /// the server's page is its 30).
    public static func similarPath(_ itemID: Int64, cursor: String?) -> String {
        let base = "/api/photos/items/\(itemID)/similar"
        guard let cursor else { return base }
        return base + "?cursor=" + enc(cursor)
    }
    public static let settingsPath = "/api/photos/settings"

    // MARK: bodies

    static func json(_ object: [String: Any]) -> Data {
        (try? JSONSerialization.data(withJSONObject: object, options: [.sortedKeys])) ?? DomovoiClient.emptyObject
    }

    /// A new album: the name cut to the server's 80, private only when asked.
    public static func createBody(name: String, isPrivate: Bool) -> Data {
        json(["name": String(name.trimmingCharacters(in: .whitespacesAndNewlines).prefix(albumNameMax)), "private": isPrivate])
    }

    public static func idsBody(_ ids: [Int64]) -> Data { json(["item_ids": ids]) }

    // MARK: who, what, and the words

    /// "12 photos", "1 photo".
    public static func photosCount(_ n: Int) -> String { "\(PhotosRules.count(n)) \(n == 1 ? "photo" : "photos")" }

    /// An album's line under its name; "From <friend>" only when the name
    /// doesn't say it already (an arrived album is named "From The Smiths").
    public static func albumLine(_ a: PhotoAlbum) -> String {
        let from = a.follows.map { fromFriend($0.friendName) }
            .flatMap { a.name.trimmingCharacters(in: .whitespaces).lowercased().hasPrefix($0.lowercased()) ? nil : $0 }
        return photosCount(a.count) + (a.isPrivate ? " · only me" : "") + (from.map { " · " + $0 } ?? "")
    }

    // MARK: photos from friend houses (1.6.0), the dashboard's words

    /// The received mark: "From The Smiths".
    public static func fromFriend(_ name: String) -> String { "From \(name)" }

    /// Under an album that follows a friend house's.
    public static func followsLine(_ f: AlbumFollows) -> String {
        let who = f.friendName
        let theirs = f.theirTitle.isEmpty ? "" : " \(who) calls it \(f.theirTitle)."
        return "Follows \(who)’s album.\(theirs) Photos come from them."
    }

    /// Under an album shared with friend houses.
    public static func sharedWithLine(_ names: [String]) -> String {
        "This album is shared with \(names.joined(separator: ", ")). Photos you add go to their house. Edits made after sharing go to friends only when you add them again."
    }

    public static let ownCopyLabel = "Make my own copy"
    public static let ownCopyTitle = "Make my own copy?"
    public static let ownCopyExplain =
        "Make my own copy. It’s saved in your Pictures and becomes yours, so you can share it like your own photos."
    public static let ownCopyDone = "Your own copy is in your Pictures."
    public static let sendToFriend = "Send to a friend"
    public static let makeSmaller = "Make photos smaller (about 2048 px)"
    public static let friendHouse = "Friend house"
    public static let noFriendReady = "No friend house can take photos right now."
    public static let send = "Send"

    /// "1 photo, about 3 MB."
    public static func sendCount(_ n: Int, bytes: Int64?) -> String {
        let mb = bytes.flatMap { $0 > 0 ? max(1, Int((Double($0) / 1_048_576).rounded())) : nil }
        return photosCount(n) + (mb.map { ", about \($0) MB" } ?? "") + "."
    }

    /// What a send said: "Sent: 1 photo." and what waits or was left out.
    public static func sentLine(_ s: FhPhotoSent) -> String {
        var out = "Sent: \(photosCount(s.count))."
        if s.checking > 0 {
            out += " \(s.checking) \(s.checking == 1 ? "waits" : "wait") for an admin to approve \(s.checking == 1 ? "it" : "them")."
        }
        if !s.leftOut.isEmpty { out += " " + s.leftOut.joined(separator: " ") }
        return out
    }

    /// An album's name where it is listed by name (details, Add to album).
    public static func albumName(_ name: String, isPrivate: Bool) -> String { name + (isPrivate ? " · only me" : "") }

    /// Who sees the album, under its name on its page.
    public static func albumWho(_ a: PhotoAlbum) -> String {
        a.isPrivate ? "only you see this album; the photos stay in Pictures for everyone" : "everyone at home"
    }

    /// The month jump's words for a month: "July 2024 (312)".
    public static func monthChoice(_ m: PhotoMonthCount) -> String {
        PhotosRules.monthLabel(m.key) + " (\(PhotosRules.count(m.count)))"
    }

    /// "Liked by Sam, Alex", or nil when nobody (or a shared screen, where it is left out).
    public static func likedByLine(_ liked: [LikedBy]?) -> String? {
        guard let liked, !liked.isEmpty else { return nil }
        return "Liked by " + liked.map(\.name).joined(separator: ", ")
    }

    /// The heart's words.
    public static func heartLabel(_ on: Bool) -> String { on ? "liked" : "like" }

    /// The Favorites choices: "Mine" first (only when this phone is someone's), then everyone else.
    public static func favoriteChoices(_ doc: FavoritePeople) -> [(id: Int64, label: String)] {
        (doc.me.map { [($0, "Mine")] } ?? []) + doc.people.filter { $0.id != doc.me }.map { ($0.id, "Liked by \($0.name)") }
    }

    /// Whose favorites show: the one picked, else this phone's person, else nobody yet.
    public static func favoritesWho(picked: Int64?, doc: FavoritePeople?) -> Int64? { picked ?? doc?.me }

    /// The albums "Add to album" offers: the ones this phone may add to.
    public static func albumsToAddTo(_ doc: PhotoAlbums?) -> [PhotoAlbum] { (doc?.albums ?? []).filter(\.canChangeItems) }

    /// "Add this photo to an album" / "Add 3 photos to an album".
    public static func addTitle(_ n: Int) -> String {
        n == 1 ? "Add this photo to an album" : "Add \(PhotosRules.count(n)) photos to an album"
    }

    public static func addedLine(_ albumName: String) -> String { "added to \(albumName)" }

    /// Under an album in "Add to album" that is shared with friend houses:
    /// who it goes to (R8-IOS-BACKUP-B-2). Nil for an album that isn't.
    public static func addToAlbumNote(_ album: PhotoAlbum) -> String? {
        album.sharedWith.isEmpty ? nil : sharedWithLine(album.sharedWith)
    }
    public static func removedLine(_ n: Int, _ albumName: String) -> String { "\(PhotosRules.count(n)) taken out of \(albumName)" }

    public static let deleteAlbumBody = "Only the album goes. The photos stay in Pictures and in their other albums."
    public static func deleteAlbumTitle(_ name: String) -> String { "Delete the album “\(name)”?" }

    public static let albumsEmptyTitle = "no albums yet"
    public static let albumsEmptyLine =
        "An album is a hand-picked set of photos. It lives in Domovoi only: your files aren’t moved or changed, and a photo can be in many albums."
    public static let albumEmptyTitle = "nothing in this album yet"
    public static let albumEmptyCanAdd = "Open a photo and choose Add to album, or Select several on the Timeline."
    public static let albumGoneTitle = "no such album"
    public static let albumGoneLine = "It may have been deleted, or it’s someone else’s."

    public static let favoritesPickTitle = "pick someone"
    public static let favoritesPickLine =
        "Each person has their own favorites. This phone isn’t anyone’s yet, so it can show what others liked but can’t heart photos."
    public static let favoritesMineEmptyTitle = "no favorites yet"
    public static let favoritesMineEmptyLine =
        "Open a photo and tap the heart. Your favorites are yours; everyone at home can see what you liked."
    public static func favoritesTheirsEmpty(_ name: String?) -> String { "nothing liked by \(name ?? "them") yet" }

    public static let placesOffTitle = "places aren’t on"
    public static let placesOffLine = "An admin turns on Use photo locations in Settings → Photos and videos."
    public static let placesEmptyTitle = "no places yet"
    public static let placesEmptyLine = "Photos that say where they were taken show up here by town, as Domovoi reads them."
    public static let placeEmptyTitle = "nothing here now"

    public static let similarTitle = "More like this"
    public static let similarEmptyTitle = "nothing like it yet"
    public static let similarEmptyLine =
        "As Domovoi looks at more photos, ones that share what is in them, their album, people or place show up here."
    public static let similarOffTitle = "More like this isn’t on"

    public static let memoriesTitle = "On this day"

    public static let foldersEmptyLine = "The folders in the Pictures library show here. Files moves pictures into them."

    /// Whether the heart and "add to album" can be offered for these details:
    /// a photo with a catalogue id. A video's are never (the server says
    /// `can_like` and `can_organize` false for one, and refuses with 422).
    public static func organizable(_ d: MediaDetails) -> Bool { d.kind != "video" && d.id != nil }

    /// Whether More like this is offered for a photo: the server's
    /// `similar`, a photo (not a video), understanding on, and a catalogue id.
    public static func offersSimilar(_ d: MediaDetails) -> Bool {
        d.similar && d.kind != "video" && d.understandingOn && d.id != nil
    }

    /// Whether a memory's "see all" is offered: there are more than the strip shows.
    public static func memoryHasMore(_ g: MemoryGroup, shown: Int) -> Bool { g.count > shown }

    /// The Home card: the admin's switch on, a paired phone (never a guest)
    /// and never a shared screen.
    public static func memoriesOnHome(_ settings: PhotosSettings?, paired: Bool, shared: Bool) -> Bool {
        paired && !shared && settings?.memoriesOnHome == true
    }

    /// How many of a year's photos the Home card shows.
    public static let homeMemoriesShown = 6

    /// A refusal or a failure, in words: the house's own sentence, or
    /// "<what> failed".
    public static func failed(_ what: String, _ error: any Error) -> String {
        if let e = error as? DomovoiError { return failureText(what, e) }
        return failedTryAgain(what)
    }
}

public extension PhotoCover {
    /// A cover as a tile's picture.
    var item: PhotoItem {
        PhotoItem(key: "c\(id)", id: id, libraryID: libraryID, path: path, name: PhotosRules.fileName(path), video: false)
    }
}

// MARK: - the calls that change something

/// Photos organizing's writes, each to the active server as this phone
/// (the server reads who is asking from the device key).
public struct PhotosOrganizeApi: Sendable {
    let client: DomovoiClient

    public init(client: DomovoiClient) { self.client = client }

    public func createAlbum(name: String, isPrivate: Bool) async throws(DomovoiError) -> PhotoAlbum {
        try await client.post(PhotosOrganizeRules.albumsPath,
                              body: PhotosOrganizeRules.createBody(name: name, isPrivate: isPrivate), as: PhotoAlbum.self)
    }

    public func add(albumID: Int64, ids: [Int64]) async throws(DomovoiError) {
        try await client.send(method: "POST", path: PhotosOrganizeRules.albumItemsPath(albumID), body: PhotosOrganizeRules.idsBody(ids))
    }

    /// How many were taken out.
    public func remove(albumID: Int64, ids: [Int64]) async throws(DomovoiError) -> Int {
        let data = try await client.raw(method: "DELETE", path: PhotosOrganizeRules.albumItemsPath(albumID),
                                        body: PhotosOrganizeRules.idsBody(ids))
        let said = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        return (said?["removed"] as? NSNumber)?.intValue ?? ids.count
    }

    /// `PATCH` an album: any of `name`, `private`, `cover_item_id`.
    public func change(albumID: Int64, name: String? = nil, isPrivate: Bool? = nil, coverItemID: Int64? = nil) async throws(DomovoiError) {
        var body: [String: Any] = [:]
        if let name { body["name"] = String(name.trimmingCharacters(in: .whitespacesAndNewlines).prefix(PhotosOrganizeRules.albumNameMax)) }
        if let isPrivate { body["private"] = isPrivate }
        if let coverItemID { body["cover_item_id"] = coverItemID }
        try await client.send(method: "PATCH", path: PhotosOrganizeRules.albumPath(albumID), body: PhotosOrganizeRules.json(body))
    }

    public func delete(albumID: Int64) async throws(DomovoiError) {
        try await client.send(method: "DELETE", path: PhotosOrganizeRules.albumPath(albumID))
    }

    public func heart(itemID: Int64, on: Bool) async throws(DomovoiError) -> FavoriteAnswer {
        let data = try await client.raw(method: on ? "PUT" : "DELETE", path: PhotosOrganizeRules.favoritePath(itemID),
                                        body: on ? DomovoiClient.emptyObject : nil)
        return try DomovoiClient.decode(data, as: FavoriteAnswer.self)
    }

    public func itemAlbums(itemID: Int64) async throws(DomovoiError) -> [AlbumRef] {
        try await client.get(PhotosOrganizeRules.itemAlbumsPath(itemID), as: ItemAlbumsAnswer.self).albums
    }

    /// Whether a photo came from a friend house (1.6.0), from the same read.
    public func itemReceived(itemID: Int64) async throws(DomovoiError) -> PhotoReceived? {
        try await client.get(PhotosOrganizeRules.itemAlbumsPath(itemID), as: ItemAlbumsAnswer.self).received
    }

    /// "Make my own copy" of a received photo: a copy in this person's
    /// Pictures with no received mark.
    public func makeOwnCopy(itemID: Int64) async throws(DomovoiError) {
        _ = try await client.raw(method: "POST", path: PhotosOrganizeRules.ownCopyPath(itemID),
                                 body: DomovoiClient.emptyObject, timeout: 60)
    }

    /// One year's whole day, for "see all".
    public func memories(year: Int) async throws(DomovoiError) -> MemoryGroup? {
        try await client.get(PhotosOrganizeRules.memoriesPath(year: year), as: PhotoMemories.self).groups.first
    }
}
