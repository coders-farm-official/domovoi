import Foundation

// ---------------------------------------------------------------------------
// Photos (1.6.0): the dashboard's Photos page and its People tab
// (web/static/photos.jsx) on the phone, over the same routes and the same
// tiers. The port of Android 1ff2f0d7's `ui/screens/photos/PhotosModels.kt`,
// rule for rule and word for word.
//
// Photos only (owner, 2026-12-06): Photos lists photos, never videos. Videos,
// a phone's clips in Pictures among them, are on the Videos screens. The
// search asks for `kind=image`, and a video any list sends anyway is left
// off (``PhotosRules/photosOnly(_:)``). Only a person's page (People) still
// lists their videos, as the dashboard's does.
//
//   GET  /api/media-understanding             switches and progress (household)
//   GET  /api/media/search?q=&kind=image&cursor=   the search (household)
//   GET  /api/media/items/{id}/details        one file's details (household)
//   GET  /api/media/items/details?library_id=&path=   the same, by its file
//   GET  /api/faces/status|people             (household; never a shared screen)
//   GET  /api/faces/groups/{id}               a group's faces
//   GET  /api/faces/people/{id}/items         a person's photos and videos
//   POST /api/faces/groups/{id}/name|hide, /face/{id}/confirm|not-this-person,
//        /split, /people/{id}/forget
//   GET  /api/files/browse                    Folders: the folders in Pictures
//   /api/photos/...                           the Timeline, Favorites, Albums, Places,
//                                             On this day, More like this (PhotosOrganize.swift)
//   POST /api/files/delete                    deleting (admin: the Files rule)
//   Thumbnails: /api/images/thumb (photos), /api/videos/poster (videos).
//
// The server decides every permission; the phone leaves off what it would
// refuse, as the dashboard does. Every caption, tag and piece of text found
// in a picture is untrusted text a model or OCR made: drawn only as plain
// text (`Text(verbatim:)`), and a caption always reads "Might show: …".
//
// No upload and no phone backup here: that is its own feature. Nor the
// admin's face tools (merge, move, hidden groups), the admin's settings, or
// a video's saved position: as Android, those stay on the dashboard.
// ---------------------------------------------------------------------------

/// Photos' sizes and the Pictures library.
public enum PhotosConfig {
    /// One page of the timeline or the search, as the dashboard asks for it.
    public static let pageSize = 40
    /// The search box's longest query (the server's `Q_MAX`).
    public static let queryMax = 300
    /// The Pictures library: what Folders lists the folders of.
    public static let picturesLibrary = "core:pictures"
    /// The pushes that mean the switches or the progress moved.
    public static let understandingEvents: Set<String> = ["media_understanding.changed"]
    /// The thumbnail worker's word that a picture it said 204 for is saved.
    public static let thumbsReady = "media_thumbs.ready"
}

// MARK: - wire models (lenient: a field an older server leaves out is its default)

public struct MuKind: Equatable, Sendable, Decodable {
    public var total = 0, done = 0, left = 0, failed = 0

    public init(total: Int = 0, done: Int = 0, left: Int = 0, failed: Int = 0) {
        self.total = total; self.done = done; self.left = left; self.failed = failed
    }

    enum CodingKeys: String, CodingKey { case total, done, left, failed }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        total = (try? c.decodeIfPresent(Int.self, forKey: .total)) ?? 0
        done = (try? c.decodeIfPresent(Int.self, forKey: .done)) ?? 0
        left = (try? c.decodeIfPresent(Int.self, forKey: .left)) ?? 0
        failed = (try? c.decodeIfPresent(Int.self, forKey: .failed)) ?? 0
    }
}

public struct MuProgress: Equatable, Sendable, Decodable {
    public var photos = MuKind(), videos = MuKind()

    public init(photos: MuKind = MuKind(), videos: MuKind = MuKind()) {
        self.photos = photos; self.videos = videos
    }

    enum CodingKeys: String, CodingKey { case photos, videos }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        photos = (try? c.decodeIfPresent(MuKind.self, forKey: .photos)) ?? MuKind()
        videos = (try? c.decodeIfPresent(MuKind.self, forKey: .videos)) ?? MuKind()
    }
}

public struct MuSettings: Equatable, Sendable, Decodable {
    public var enabled = false, faces = false, places = false, paused = false

    public init(enabled: Bool = false, faces: Bool = false, places: Bool = false, paused: Bool = false) {
        self.enabled = enabled; self.faces = faces; self.places = places; self.paused = paused
    }

    enum CodingKeys: String, CodingKey { case enabled, faces, places, paused }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        enabled = (try? c.decodeIfPresent(Bool.self, forKey: .enabled)) ?? false
        faces = (try? c.decodeIfPresent(Bool.self, forKey: .faces)) ?? false
        places = (try? c.decodeIfPresent(Bool.self, forKey: .places)) ?? false
        paused = (try? c.decodeIfPresent(Bool.self, forKey: .paused)) ?? false
    }
}

/// `GET /api/media-understanding`: what Photos needs of it.
public struct MediaUnderstanding: Equatable, Sendable, Decodable {
    public var settings = MuSettings()
    public var progress = MuProgress()
    /// The newest photos' small pictures being made ahead; nil when the
    /// server has nothing to say (not running, or an older server).
    public var smallPictures: SmallPictures?

    public init(settings: MuSettings = MuSettings(), progress: MuProgress = MuProgress(),
                smallPictures: SmallPictures? = nil) {
        self.settings = settings; self.progress = progress; self.smallPictures = smallPictures
    }

    enum CodingKeys: String, CodingKey { case settings, progress, smallPictures = "small_pictures" }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        settings = (try? c.decodeIfPresent(MuSettings.self, forKey: .settings)) ?? MuSettings()
        progress = (try? c.decodeIfPresent(MuProgress.self, forKey: .progress)) ?? MuProgress()
        smallPictures = (try? c.decodeIfPresent(SmallPictures.self, forKey: .smallPictures)) ?? nil
    }
}

/// A container's optional field, read leniently: a wrong type is nil.
private extension KeyedDecodingContainer {
    func opt<T: Decodable>(_ type: T.Type, _ key: Key) -> T? { (try? decodeIfPresent(type, forKey: key)) ?? nil }
    func str(_ key: Key) -> String { opt(String.self, key) ?? "" }
    func strs(_ key: Key) -> [String] { opt([String].self, key) ?? [] }
    func flag(_ key: Key) -> Bool { opt(Bool.self, key) ?? false }
}

/// A search hit (`GET /api/media/search` `items`).
public struct MediaHit: Equatable, Sendable, PagedRow {
    public var id: Int64?
    public var libraryID = "", path = ""
    public var name: String?, kind: String?
    public var analysed: Bool?
    public var state: String?, takenAt: String?, dateFrom: String?, mightShow: String?
    public var tags: [String] = []
    public var text: String?, place: String?
    public var atS: Double?

    public init(
        id: Int64? = nil, libraryID: String = "", path: String = "", name: String? = nil, kind: String? = nil,
        analysed: Bool? = nil, state: String? = nil, takenAt: String? = nil, dateFrom: String? = nil,
        mightShow: String? = nil, tags: [String] = [], text: String? = nil, place: String? = nil, atS: Double? = nil
    ) {
        self.id = id; self.libraryID = libraryID; self.path = path; self.name = name; self.kind = kind
        self.analysed = analysed; self.state = state; self.takenAt = takenAt; self.dateFrom = dateFrom
        self.mightShow = mightShow; self.tags = tags; self.text = text; self.place = place; self.atS = atS
    }

    enum CodingKeys: String, CodingKey {
        case id, path, name, kind, analysed, state, tags, text, place
        case libraryID = "library_id", takenAt = "taken_at", dateFrom = "date_from"
        case mightShow = "might_show", atS = "at_s"
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.opt(Int64.self, .id)
        libraryID = c.str(.libraryID); path = c.str(.path)
        name = c.opt(String.self, .name); kind = c.opt(String.self, .kind)
        analysed = c.opt(Bool.self, .analysed); state = c.opt(String.self, .state)
        takenAt = c.opt(String.self, .takenAt); dateFrom = c.opt(String.self, .dateFrom)
        mightShow = c.opt(String.self, .mightShow); tags = c.strs(.tags)
        text = c.opt(String.self, .text); place = c.opt(String.self, .place); atS = c.opt(Double.self, .atS)
    }

    /// The pager's key: the catalogue id, else the file.
    public var key: String { id.map { "\($0)" } ?? "\(libraryID)/\(path)" }
}

/// A person's photo or video (`GET /api/faces/people/{id}/items` `items`).
public struct PersonItem: Equatable, Sendable, PagedRow {
    public var itemID: Int64 = 0
    public var libraryID = "", relPath = ""
    public var kind: String?, takenAt: String?
    public var moments: [Double] = []

    public init(itemID: Int64 = 0, libraryID: String = "", relPath: String = "", kind: String? = nil,
                takenAt: String? = nil, moments: [Double] = []) {
        self.itemID = itemID; self.libraryID = libraryID; self.relPath = relPath
        self.kind = kind; self.takenAt = takenAt; self.moments = moments
    }

    enum CodingKeys: String, CodingKey {
        case kind, moments
        case itemID = "item_id", libraryID = "library_id", relPath = "rel_path", takenAt = "taken_at"
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        itemID = c.opt(Int64.self, .itemID) ?? 0
        libraryID = c.str(.libraryID); relPath = c.str(.relPath)
        kind = c.opt(String.self, .kind); takenAt = c.opt(String.self, .takenAt)
        moments = c.opt([Double].self, .moments) ?? []
    }
}

/// One file in a Pictures folder (`GET /api/files/browse` `entries`).
public struct FolderEntry: Equatable, Sendable, PagedRow {
    public static var itemsKey: String { "entries" }

    public var name = "", rel = ""
    public var isDir = false
    public var kind = "other"
    /// The friend house that sent it (`from_friend`), or nil.
    public var fromFriend: String?

    public init(name: String = "", rel: String = "", isDir: Bool = false, kind: String = "other", fromFriend: String? = nil) {
        self.name = name; self.rel = rel; self.isDir = isDir; self.kind = kind; self.fromFriend = fromFriend
    }

    enum CodingKeys: String, CodingKey { case name, rel, kind, isDir = "is_dir", fromFriend = "from_friend" }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = c.str(.name); rel = c.str(.rel); isDir = c.flag(.isDir)
        kind = c.opt(String.self, .kind) ?? "other"
        // A friend's name that is not text reads as no mark, like FileEntry.
        let friend = (try? c.decodeIfPresent(String.self, forKey: .fromFriend)) ?? nil
        fromFriend = (friend?.isEmpty == false) ? friend : nil
    }

    /// Whether Folders lists this entry: a folder or a photo. Photos only:
    /// a video in Pictures (a phone's clip) is on the Videos screens.
    public var inFolder: Bool { isDir || kind == "image" }

    /// A folder's file: found by its library and path.
    public func item(libraryID: String) -> PhotoItem {
        PhotoItem(
            key: "f\(libraryID)/\(rel)", id: nil, libraryID: libraryID, path: rel,
            name: name.trimmingCharacters(in: .whitespaces).isEmpty ? PhotosRules.fileName(rel) : name,
            video: kind == "video", fromFriend: fromFriend
        )
    }
}

public struct FacesStatus: Equatable, Sendable, Decodable {
    public var enabled = false, modelsReady = false
    public var fetchError: String?

    public init(enabled: Bool = false, modelsReady: Bool = false, fetchError: String? = nil) {
        self.enabled = enabled; self.modelsReady = modelsReady; self.fetchError = fetchError
    }

    enum CodingKeys: String, CodingKey { case enabled, modelsReady = "models_ready", fetchError = "fetch_error" }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        enabled = c.flag(.enabled); modelsReady = c.flag(.modelsReady); fetchError = c.opt(String.self, .fetchError)
    }
}

public struct FacePerson: Equatable, Sendable, Decodable, Identifiable {
    public var id: Int64 = 0
    public var name = ""
    public var faces = 0, confirmed = 0
    public var groupID: Int64?
    /// What the server warns before forgetting this person: faces of
    /// another named person, put together with theirs in the last day, go
    /// too. The forget asks again with `confirm_merged` once this is read.
    public var mergedWarning: String?

    public init(id: Int64 = 0, name: String = "", faces: Int = 0, confirmed: Int = 0, groupID: Int64? = nil,
                mergedWarning: String? = nil) {
        self.id = id; self.name = name; self.faces = faces; self.confirmed = confirmed; self.groupID = groupID
        self.mergedWarning = mergedWarning
    }

    enum CodingKeys: String, CodingKey {
        case id, name, faces, confirmed, groupID = "group_id", mergedWarning = "merged_warning"
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.opt(Int64.self, .id) ?? 0; name = c.str(.name)
        faces = c.opt(Int.self, .faces) ?? 0; confirmed = c.opt(Int.self, .confirmed) ?? 0
        groupID = c.opt(Int64.self, .groupID)
        mergedWarning = ServerNotice.tidy(c.str(.mergedWarning))
    }
}

public struct FaceGroupRow: Equatable, Sendable, Decodable, Identifiable {
    public var groupID: Int64 = 0
    public var hidden = false
    public var faces = 0
    public var id: Int64 { groupID }

    public init(groupID: Int64 = 0, hidden: Bool = false, faces: Int = 0) {
        self.groupID = groupID; self.hidden = hidden; self.faces = faces
    }

    enum CodingKeys: String, CodingKey { case hidden, faces, groupID = "group_id" }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        groupID = c.opt(Int64.self, .groupID) ?? 0; hidden = c.flag(.hidden); faces = c.opt(Int.self, .faces) ?? 0
    }
}

public struct FacesOverview: Equatable, Sendable, Decodable {
    public var people: [FacePerson] = []
    public var groups: [FaceGroupRow] = []
    public var shownMinFaces = 3

    public init(people: [FacePerson] = [], groups: [FaceGroupRow] = [], shownMinFaces: Int = 3) {
        self.people = people; self.groups = groups; self.shownMinFaces = shownMinFaces
    }

    enum CodingKeys: String, CodingKey { case people, groups, shownMinFaces = "shown_min_faces" }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        people = c.opt([Lenient<FacePerson>].self, .people)?.compactMap(\.value) ?? []
        groups = c.opt([Lenient<FaceGroupRow>].self, .groups)?.compactMap(\.value) ?? []
        shownMinFaces = c.opt(Int.self, .shownMinFaces) ?? 3
    }
}

public struct FaceRow: Equatable, Sendable, Decodable, Identifiable {
    public var faceID: Int64 = 0
    public var libraryID = "", relPath = ""
    public var kind: String?
    public var atS: Double?, endS: Double?
    public var box: [Double] = []
    public var suggested = false
    public var id: Int64 { faceID }

    public init(faceID: Int64 = 0, libraryID: String = "", relPath: String = "", kind: String? = nil,
                atS: Double? = nil, endS: Double? = nil, box: [Double] = [], suggested: Bool = false) {
        self.faceID = faceID; self.libraryID = libraryID; self.relPath = relPath; self.kind = kind
        self.atS = atS; self.endS = endS; self.box = box; self.suggested = suggested
    }

    enum CodingKeys: String, CodingKey {
        case kind, box, suggested
        case faceID = "face_id", libraryID = "library_id", relPath = "rel_path", atS = "at_s", endS = "end_s"
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        faceID = c.opt(Int64.self, .faceID) ?? 0
        libraryID = c.str(.libraryID); relPath = c.str(.relPath); kind = c.opt(String.self, .kind)
        atS = c.opt(Double.self, .atS); endS = c.opt(Double.self, .endS)
        box = c.opt([Double].self, .box) ?? []; suggested = c.flag(.suggested)
    }
}

public struct FaceGroup: Equatable, Sendable, Decodable {
    public var groupID: Int64 = 0
    public var personID: Int64?
    public var hidden = false
    public var faces: [FaceRow] = []

    public init(groupID: Int64 = 0, personID: Int64? = nil, hidden: Bool = false, faces: [FaceRow] = []) {
        self.groupID = groupID; self.personID = personID; self.hidden = hidden; self.faces = faces
    }

    enum CodingKeys: String, CodingKey { case hidden, faces, groupID = "group_id", personID = "person_id" }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        groupID = c.opt(Int64.self, .groupID) ?? 0; personID = c.opt(Int64.self, .personID)
        hidden = c.flag(.hidden)
        faces = c.opt([Lenient<FaceRow>].self, .faces)?.compactMap(\.value) ?? []
    }
}

/// Someone the house knows (`GET /api/people`), for naming a group.
public struct HouseholdPerson: Equatable, Sendable, Decodable, Identifiable {
    public var id: Int64 = 0
    public var name = ""

    public init(id: Int64, name: String) { self.id = id; self.name = name }

    enum CodingKeys: String, CodingKey { case id, name }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.opt(Int64.self, .id) ?? 0; name = c.str(.name)
    }
}

public struct DetailsFace: Equatable, Sendable, Decodable {
    public var personID: Int64?
    public var name: String?
    public var confirmed = false
    public var groupID: Int64?
    public var hidden = false
    public var atS: Double?

    public init(personID: Int64? = nil, name: String? = nil, confirmed: Bool = false,
                groupID: Int64? = nil, hidden: Bool = false, atS: Double? = nil) {
        self.personID = personID; self.name = name; self.confirmed = confirmed
        self.groupID = groupID; self.hidden = hidden; self.atS = atS
    }

    enum CodingKeys: String, CodingKey {
        case name, confirmed, hidden
        case personID = "person_id", groupID = "group_id", atS = "at_s"
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        personID = c.opt(Int64.self, .personID); name = c.opt(String.self, .name)
        confirmed = c.flag(.confirmed); groupID = c.opt(Int64.self, .groupID)
        hidden = c.flag(.hidden); atS = c.opt(Double.self, .atS)
    }
}

public struct DetailsFrame: Equatable, Sendable, Decodable {
    public var atS = 0.0
    public var mightShow: String?
    public var tags: [String] = []
    public var text: String?

    public init(atS: Double = 0, mightShow: String? = nil, tags: [String] = [], text: String? = nil) {
        self.atS = atS; self.mightShow = mightShow; self.tags = tags; self.text = text
    }

    enum CodingKeys: String, CodingKey { case tags, text, atS = "at_s", mightShow = "might_show" }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        atS = c.opt(Double.self, .atS) ?? 0; mightShow = c.opt(String.self, .mightShow)
        tags = c.strs(.tags); text = c.opt(String.self, .text)
    }
}

public struct DetailsLine: Equatable, Sendable, Decodable {
    public var startS = 0.0
    public var text = ""

    public init(startS: Double = 0, text: String = "") { self.startS = startS; self.text = text }

    enum CodingKeys: String, CodingKey { case text, startS = "start_s" }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        startS = c.opt(Double.self, .startS) ?? 0; text = c.str(.text)
    }
}

public struct DetailsPage: Equatable, Sendable, Decodable {
    public var more = false
    public var next: Int?

    public init(more: Bool = false, next: Int? = nil) { self.more = more; self.next = next }

    enum CodingKeys: String, CodingKey { case more, next }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        more = c.flag(.more); next = c.opt(Int.self, .next)
    }
}

/// `GET /api/media/items/{id}/details` (or by library and path).
public struct MediaDetails: Equatable, Sendable, Decodable {
    /// The catalogue id (nil from an older server).
    public var id: Int64?
    public var kind: String?, name: String?, folder: String?, library: String?
    public var sizeBytes: Int64?
    public var durationS: Double?
    public var takenAt: String?, dateFrom: String?
    public var missing = false
    // understanding
    public var understandingOn = false, facesShown = false, placesShown = false
    // analysis
    public var state: String?, stage: String?, errorCode: String?, analysedAt: String?, visionModel: String?
    public var mightShow: String?
    public var tags: [String] = []
    public var text: String?
    public var textCut = false
    public var place: String?
    public var faces: [DetailsFace]?
    public var frames: [DetailsFrame] = []
    public var framesPage: DetailsPage?
    public var transcript: [DetailsLine] = []
    public var transcriptPage: DetailsPage?
    public var summaryText: String?, suggestedTitle: String?
    // Photos organizing (1.6.0): the caller's own heart, whether this phone
    // may heart it or add it to an album, who liked it (left out on a shared
    // screen), the albums it is in that the caller may see, and whether More
    // like this is on offer.
    public var favorite = false, canLike = false, canOrganize = false
    public var likedBy: [LikedBy]?
    public var albums: [AlbumRef] = []
    public var similar = false

    public init() {}

    enum CodingKeys: String, CodingKey {
        case id, kind, name, folder, library, missing, understanding, analysis, tags, text, place, faces, frames, transcript, summary
        case favorite, albums, similar, canLike = "can_like", canOrganize = "can_organize", likedBy = "liked_by"
        case sizeBytes = "size_bytes", durationS = "duration_s", takenAt = "taken_at", dateFrom = "date_from"
        case mightShow = "might_show", textCut = "text_cut", framesPage = "frames_page", transcriptPage = "transcript_page"
    }

    enum UKeys: String, CodingKey { case on, facesShown = "faces_shown", placesShown = "places_shown" }
    enum AKeys: String, CodingKey {
        case state, stage, errorCode = "error_code", analysedAt = "analysed_at", visionModel = "vision_model"
    }
    enum SKeys: String, CodingKey { case text, suggestedTitle = "suggested_title" }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.opt(Int64.self, .id)
        kind = c.opt(String.self, .kind); name = c.opt(String.self, .name)
        folder = c.opt(String.self, .folder); library = c.opt(String.self, .library)
        sizeBytes = c.opt(Int64.self, .sizeBytes); durationS = c.opt(Double.self, .durationS)
        takenAt = c.opt(String.self, .takenAt); dateFrom = c.opt(String.self, .dateFrom)
        missing = c.flag(.missing)
        if let u = try? c.nestedContainer(keyedBy: UKeys.self, forKey: .understanding) {
            understandingOn = u.flag(.on); facesShown = u.flag(.facesShown); placesShown = u.flag(.placesShown)
        }
        if let a = try? c.nestedContainer(keyedBy: AKeys.self, forKey: .analysis) {
            state = a.opt(String.self, .state); stage = a.opt(String.self, .stage)
            errorCode = a.opt(String.self, .errorCode); analysedAt = a.opt(String.self, .analysedAt)
            visionModel = a.opt(String.self, .visionModel)
        }
        mightShow = c.opt(String.self, .mightShow); tags = c.strs(.tags)
        text = c.opt(String.self, .text); textCut = c.flag(.textCut); place = c.opt(String.self, .place)
        faces = c.opt([Lenient<DetailsFace>].self, .faces)?.compactMap(\.value)
        frames = c.opt([Lenient<DetailsFrame>].self, .frames)?.compactMap(\.value) ?? []
        framesPage = c.opt(DetailsPage.self, .framesPage)
        transcript = c.opt([Lenient<DetailsLine>].self, .transcript)?.compactMap(\.value) ?? []
        transcriptPage = c.opt(DetailsPage.self, .transcriptPage)
        if let s = try? c.nestedContainer(keyedBy: SKeys.self, forKey: .summary) {
            summaryText = s.opt(String.self, .text); suggestedTitle = s.opt(String.self, .suggestedTitle)
        }
        favorite = c.flag(.favorite); canLike = c.flag(.canLike); canOrganize = c.flag(.canOrganize)
        likedBy = c.opt([Lenient<LikedBy>].self, .likedBy)?.compactMap(\.value)
        albums = c.opt([Lenient<AlbumRef>].self, .albums)?.compactMap(\.value) ?? []
        similar = c.flag(.similar)
    }
}

// MARK: - one tile, whatever list it came from

/// A photo or video as a tile and its details: from a search hit, a person's
/// item, or a file in a folder. `id` is its catalogue id, nil for a folder's
/// file (its details are then found by library and path).
public struct PhotoItem: Equatable, Sendable {
    public let key: String
    public let id: Int64?
    public let libraryID: String
    public let path: String
    public let name: String
    public let video: Bool
    public var takenAt: String?
    public var dateFrom: String?
    public var mightShow: String?
    public var tags: [String] = []
    public var text: String?
    public var analysed = true
    public var state: String?
    /// Where a video opens: the moment the search matched, or a person's
    /// first appearance.
    public var atS: Double?
    /// The friend house that sent this file (a Folders row's `from_friend`),
    /// or nil. The mark a received picture carries on its tile and details.
    public var fromFriend: String?

    /// "From The Smiths", or nil for a picture that is this house's own.
    public var friendMark: String? { fromFriend.map(FileStrings.fromFriend) }

    public init(
        key: String, id: Int64?, libraryID: String, path: String, name: String, video: Bool,
        takenAt: String? = nil, dateFrom: String? = nil, mightShow: String? = nil, tags: [String] = [],
        text: String? = nil, analysed: Bool = true, state: String? = nil, atS: Double? = nil,
        fromFriend: String? = nil
    ) {
        self.fromFriend = fromFriend
        self.key = key; self.id = id; self.libraryID = libraryID; self.path = path; self.name = name
        self.video = video; self.takenAt = takenAt; self.dateFrom = dateFrom; self.mightShow = mightShow
        self.tags = tags; self.text = text; self.analysed = analysed; self.state = state; self.atS = atS
    }
}

func blankless(_ s: String?) -> String? {
    guard let s, !s.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
    return s
}

public extension MediaHit {
    /// The dashboard's `photosFromHit`.
    var item: PhotoItem {
        PhotoItem(
            key: "i\(id.map { "\($0)" } ?? "\(libraryID)/\(path)")", id: id, libraryID: libraryID, path: path,
            name: blankless(name) ?? PhotosRules.fileName(path), video: kind == "video",
            takenAt: takenAt, dateFrom: dateFrom, mightShow: blankless(mightShow), tags: tags,
            text: blankless(text), analysed: analysed != false, state: state, atS: atS
        )
    }
}

public extension PersonItem {
    /// The dashboard's `photosFromPersonItem`.
    var item: PhotoItem {
        PhotoItem(
            key: "i\(itemID)", id: itemID, libraryID: libraryID, path: relPath,
            name: PhotosRules.fileName(relPath), video: kind == "video", takenAt: takenAt, atS: moments.first
        )
    }
}

// MARK: - the timeline's months

/// The month a photo belongs to on the timeline, in this phone's zone.
public struct PhotoMonth: Hashable, Sendable {
    public let year: Int
    public let month: Int
    public init(year: Int, month: Int) { self.year = year; self.month = month }
}

/// A run of the timeline under one month heading (nil: no date, or a search's
/// one run).
public struct PhotoMonthRun: Equatable, Sendable {
    public let month: PhotoMonth?
    public let items: [PhotoItem]
}

// MARK: - the rules and the words

public enum PhotosRules {

    public static func fileName(_ path: String) -> String {
        var p = path
        while p.hasSuffix("/") { p.removeLast() }
        return p.split(separator: "/", omittingEmptySubsequences: false).last.map(String.init) ?? p
    }

    /// Photos only: a list's hits as tiles, any video the server sends
    /// anyway left off (it is on the Videos screens).
    public static func photosOnly(_ hits: [MediaHit]) -> [PhotoItem] {
        hits.map(\.item).filter { !$0.video }
    }

    /// The line under a tile: its date, nothing more (owner, 2026-12-06: no
    /// "Might show" guess and no "not looked at yet" on a tile; they are in
    /// the details). Nil when it has no date.
    public static func tileDate(_ item: PhotoItem, in zone: TimeZone = .current) -> String? {
        blankless(dayLabel(item.takenAt, in: zone))
    }

    /// What the runner's state means, in words (`PHOTOS_STATES`).
    public static func stateWords(_ state: String?) -> String {
        switch state {
        case "pending": return "waiting to be looked at"
        case "running": return "being looked at now"
        case "done": return "looked at"
        case "failed": return "couldn’t be read"
        case "skipped": return "skipped"
        case nil: return "unknown"
        case let other?: return other
        }
    }

    /// Why a look at a photo or video stopped, in words (the runner's
    /// codes: `domovoi/media_understanding/runner.py`, `photos.py`,
    /// `videos.py`, `faces.py`), for the "State" line; nil for a code that
    /// says nothing the state doesn't (`media-failed` is "couldn’t be read"
    /// already) or one this build doesn't know: a code is never shown as it
    /// is (Testing). Android's `errorWords`, word for word.
    public static func errorWords(_ code: String?) -> String? {
        switch code {
        case "media-interrupted": return "it was interrupted"
        case "media-missing": return "the file wasn’t there"
        case "ai-off": return "AI is off"
        case "photo-unreadable", "video-unreadable", "faces-photo-unreadable": return "the file couldn’t be opened"
        case "photo-too-large", "faces-photo-too-large", "video-too-big": return "it’s too large"
        case "vision-model-missing": return "the picture model isn’t installed"
        case "vision-model-not-local": return "the picture model isn’t on this server"
        case "video-no-tools": return "the video tools aren’t installed"
        case "video-no-picture": return "the video has no picture"
        case "video-format-unsupported", "faces-format-unsupported": return "its format can’t be read"
        case "stt-off": return "speech to text is off"
        case "faces-off": return "faces are off"
        case "faces-models-missing": return "the faces model isn’t installed"
        default: return nil
        }
    }

    public static let mightBeWrongOne = "A description is a computer’s guess at what a picture shows, and is sometimes wrong."
    public static let settingsWhere = "Settings → Chat & AI → Photos and videos, on the dashboard"
    public static let searchHint = "dog at the beach, christmas 2023, snow last winter"
    public static let title = "Photos"
    public static let subtitle = "your photos, by what is in them and when"
    /// The subtitle on the People tab.
    public static let peopleSubtitle = "the people in your photos and videos; only this household sees them"
    /// Where the videos are, under the empty words (a link to Videos).
    public static let videosLink = "Videos"
    /// Deleting on a shared screen: not here (the Files screen's words).
    public static let deleteShared = "deleting is on the dashboard"

    public static func mightShow(_ text: String) -> String { "Might show: \(text)" }

    /// The photos' totals (`photosTotals`): photos only, as the page lists
    /// them; the videos are on the Videos screens.
    public static func totals(_ mu: MediaUnderstanding?) -> MuKind {
        mu?.progress.photos ?? MuKind()
    }

    /// `1,010`: grouped, US style, as the dashboard and Android.
    public static func count(_ n: Int) -> String {
        let f = NumberFormatter()
        f.locale = Locale(identifier: "en_US")
        f.numberStyle = .decimal
        return f.string(from: NSNumber(value: n)) ?? "\(n)"
    }

    /// The line above the timeline (`PhotosProgressLine`); nil: nothing to say.
    public static func progressLine(_ mu: MediaUnderstanding?, admin: Bool) -> String? {
        guard let s = mu?.settings else { return nil }
        if !s.enabled {
            return "Understanding is off: these are listed by date, and found by their file names. "
                + (admin ? "Turn it on in \(settingsWhere)." : "An admin turns it on in Settings.")
        }
        let t = totals(mu)
        if t.left == 0 { return nil }
        return "\(t.done == 0 ? "None" : count(t.done)) of \(count(t.total)) looked at so far. "
            + "Search by what is in them, descriptions, places and people fill in as Domovoi looks at the rest, "
            + "at night and when the house is quiet."
    }

    /// Why there is nothing to list yet (`PhotosNotReady`): title and line.
    public static func notReady(_ mu: MediaUnderstanding, admin: Bool) -> (title: String, line: String) {
        if !mu.settings.enabled {
            return ("no photos found yet",
                    "Domovoi looks through Pictures and the other media folders every hour and lists your photos here by date. "
                    + "Videos are on the Videos page. "
                    + "Understanding photos and videos is off, so it doesn’t search by what is in them; "
                    + "\(admin ? "turn it on" : "an admin turns it on") in Settings. Files shows the folders as they are.")
        }
        return ("no photos found yet",
                "Domovoi looks through Pictures and the other media folders every hour (Rescan in Settings "
                + "looks now), and lists them here as it finds them. Videos are on the Videos page; "
                + "Files shows the folders as they are.")
    }

    /// The empty grid's words (the dashboard's): photos only.
    public static func emptyGrid(searched: Bool) -> (title: String, line: String) {
        if searched { return ("nothing found", "Try other words, or a time like “last summer” or “2023”.") }
        return ("no photos yet", "Put them in the Pictures library. Videos are on the Videos page.")
    }

    /// Which tabs show, in the owner's order (``PhotosOrganizeRules/tabs(facesOn:shared:placesOn:)``).
    public static func tabs(facesOn: Bool, shared: Bool, placesOn: Bool = false) -> [String] {
        PhotosOrganizeRules.tabs(facesOn: facesOn, shared: shared, placesOn: placesOn).map(\.label)
    }

    // MARK: the timeline

    public static func month(of iso: String?, in zone: TimeZone = .current) -> PhotoMonth? {
        guard let date = parseInstant(iso) else { return nil }
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = zone
        let parts = cal.dateComponents([.year, .month], from: date)
        guard let y = parts.year, let m = parts.month else { return nil }
        return PhotoMonth(year: y, month: m)
    }

    public static func monthLabel(_ month: PhotoMonth?) -> String {
        guard let month else { return "no date" }
        let names = ["January", "February", "March", "April", "May", "June", "July", "August",
                     "September", "October", "November", "December"]
        guard (1...12).contains(month.month) else { return "no date" }
        return "\(names[month.month - 1]) \(month.year)"
    }

    private static func formatted(_ iso: String?, date: DateFormatter.Style, time: DateFormatter.Style, zone: TimeZone) -> String {
        guard let d = parseInstant(iso) else { return "" }
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US")
        f.timeZone = zone
        f.dateStyle = date
        f.timeStyle = time
        return f.string(from: d)
    }

    public static func dayLabel(_ iso: String?, in zone: TimeZone = .current) -> String {
        formatted(iso, date: .medium, time: .none, zone: zone)
    }

    public static func whenLabel(_ iso: String?, in zone: TimeZone = .current) -> String {
        formatted(iso, date: .medium, time: .short, zone: zone)
    }

    /// The timeline's months: `items` (newest first, as the catalogue lists
    /// them) cut where the month changes. A search lists by how well each
    /// matched, not by date, so its hits are one run with no heading.
    public static func monthRuns(_ items: [PhotoItem], byMonth: Bool, in zone: TimeZone = .current) -> [PhotoMonthRun] {
        if !byMonth { return items.isEmpty ? [] : [PhotoMonthRun(month: nil, items: items)] }
        var out: [PhotoMonthRun] = []
        var current: PhotoMonth?
        var run: [PhotoItem] = []
        var started = false
        for item in items {
            let m = month(of: item.takenAt, in: zone)
            if started && m != current {
                out.append(PhotoMonthRun(month: current, items: run))
                run = []
            }
            current = m
            started = true
            run.append(item)
        }
        if !run.isEmpty { out.append(PhotoMonthRun(month: current, items: run)) }
        return out
    }

    // MARK: routes

    static func enc(_ s: String) -> String { VideoPath.esc(s) }

    public static let understanding = "/api/media-understanding"
    public static let facesStatus = "/api/faces/status"
    public static let people = "/api/people"

    /// The search: photos only (`kind=image`).
    public static func searchPath(_ query: String) -> String {
        let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines)
        let cut = String(String.UnicodeScalarView(trimmed.unicodeScalars.prefix(PhotosConfig.queryMax)))
        return "/api/media/search?q=\(enc(cut))&kind=image"
    }

    /// The most "open full size" loads into memory: 50 MB. A picture over
    /// it, or of a size the house didn't say, is saved to a file instead
    /// (R8-IOS-BACKUP-B-4; no shared limit existed, so this is the app's own).
    public static let maxFullSizeBytes: Int64 = 50 * 1024 * 1024

    public static func fullSizeTooBig(_ sizeBytes: Int64?) -> Bool {
        guard let sizeBytes, sizeBytes >= 0 else { return true }
        return sizeBytes > maxFullSizeBytes
    }

    /// A tile's picture: a photo's thumbnail at `size` (s, m, l, xl), a
    /// video's poster.
    public static func thumbPath(libraryID: String, path: String, video: Bool, size: String = "m") -> String {
        video
            ? "/api/videos/poster?library_id=\(enc(libraryID))&path=\(enc(path))"
            : "/api/images/thumb?library_id=\(enc(libraryID))&path=\(enc(path))&size=\(size)"
    }

    /// The details route: by catalogue id, or by library and path.
    public static func detailsPath(_ item: PhotoItem) -> String {
        if let id = item.id { return "/api/media/items/\(id)/details" }
        return "/api/media/items/details?library_id=\(enc(item.libraryID))&path=\(enc(item.path))"
    }

    /// The details route with a page of frames, or of what is said, from `from`.
    public static func morePath(_ base: String, frames: Bool, from: Int) -> String {
        base + (base.contains("?") ? "&" : "?") + (frames ? "frames_from=\(from)" : "segments_from=\(from)")
    }

    public static func folderPath(_ path: String, deviceID: String?) -> String {
        FilePath.browse(libraryID: PhotosConfig.picturesLibrary, path: path, deviceID: deviceID) + "&sort=newest"
    }

    /// A photo goes as its original; a video as its file.
    public static func sharePath(_ item: PhotoItem) -> String {
        item.video
            ? FilePath.download(libraryID: item.libraryID, rel: item.path)
            : FilePath.imageRaw(libraryID: item.libraryID, rel: item.path)
    }

    public static func personItemsPath(_ personID: Int64) -> String { "/api/faces/people/\(personID)/items" }
    public static func peoplePath(more: Bool) -> String { "/api/faces/people" + (more ? "?more=true" : "") }
    public static func groupPath(_ groupID: Int64, limit: Int? = nil) -> String {
        "/api/faces/groups/\(groupID)" + (limit.map { "?limit=\($0)" } ?? "")
    }

    // MARK: folders

    /// The title of the folder at `path`: its name, "Pictures" at the top.
    public static func folderTitle(_ path: String) -> String {
        let name = fileName(path)
        return name.trimmingCharacters(in: .whitespaces).isEmpty ? "Pictures" : name
    }

    /// The folder above `path`, or nil at the top.
    public static func folderUp(_ path: String) -> String? {
        var p = path
        while p.hasSuffix("/") { p.removeLast() }
        if p.trimmingCharacters(in: .whitespaces).isEmpty { return nil }
        guard let slash = p.lastIndex(of: "/") else { return "" }
        return String(p[p.startIndex..<slash])
    }

    // MARK: the thumbnail worker's "ready" push

    /// The thumbnail a tile waits for, in the words of `media_thumbs.ready`
    /// (the dashboard's `mediaThumbIdent`): a picture not made yet answers
    /// 204, and the push names it once it is saved.
    public static func thumbIdent(libraryID: String, path: String, video: Bool, size: String = "m") -> String {
        [video ? "poster" : "thumb", libraryID, path, video ? "" : size].joined(separator: "\n")
    }

    /// The thumbnails one `media_thumbs.ready` push names (its `data`).
    public static func readyIdents(_ data: Any?) -> [String] {
        guard let items = (data as? [String: Any])?["items"] as? [Any] else { return [] }
        return items.compactMap { e in
            guard let o = e as? [String: Any] else { return nil }
            func s(_ k: String) -> String { (o[k] as? String) ?? "" }
            let kind = s("kind")
            // A face's crop is named by its id alone.
            if kind == "face" { return s("path").isEmpty ? nil : ["face", "", s("path"), ""].joined(separator: "\n") }
            guard kind == "thumb" || kind == "poster" else { return nil }
            let size = s("size").isEmpty ? "m" : s("size")
            return [kind, s("library_id"), s("path"), kind == "thumb" ? size : ""].joined(separator: "\n")
        }
    }

    // MARK: faces

    /// Where one face sits in its photo's thumbnail, with a margin round it
    /// (`FacesCrop`): the picture drawn `scaleX` × `scaleY` the tile, moved
    /// left and up by `offsetX` and `offsetY` of the tile. How faces are drawn
    /// at a house that has no face-crop route (``FaceCropSupport/local``).
    public struct FaceCrop: Equatable, Sendable {
        public let scaleX: Double, scaleY: Double, offsetX: Double, offsetY: Double
    }

    public static func faceCrop(_ box: [Double]) -> FaceCrop {
        let b = box.count == 4 ? box : [0, 0, 1, 1]
        let pad = 0.35
        let w = min(1, b[2] * (1 + 2 * pad))
        let h = min(1, b[3] * (1 + 2 * pad))
        let x = max(0, min(1 - w, b[0] - b[2] * pad))
        let y = max(0, min(1 - h, b[1] - b[3] * pad))
        let sx = 1 / max(w, 0.01)
        let sy = 1 / max(h, 0.01)
        return FaceCrop(scaleX: sx, scaleY: sy, offsetX: x * sx, offsetY: y * sy)
    }

    /// A face's line under it: its file, and in a video when they appear
    /// (`facesSpan`).
    public static func faceLabel(_ f: FaceRow) -> String {
        let name = fileName(f.relPath)
        guard let at = f.atS else { return name }
        if let end = f.endS, end - at >= 1 { return "\(name) · \(fmtDur(at))–\(fmtDur(end))" }
        return "\(name) · \(fmtDur(at))"
    }

    /// "12 faces", "1 face".
    public static func faces(_ n: Int) -> String { "\(count(n)) \(n == 1 ? "face" : "faces")" }

    /// "12 faces · 3 to check".
    public static func personLine(_ p: FacePerson) -> String {
        faces(p.faces) + (p.faces > p.confirmed ? " · \(count(p.faces - p.confirmed)) to check" : "")
    }

    /// A face in the details: the person, a suggestion, or a group nobody named.
    public static func detailsFaceLabel(_ f: DetailsFace) -> String {
        if let name = blankless(f.name) { return name + (f.confirmed ? "" : " (suggested)") }
        return f.hidden ? "a hidden group" : "someone not named yet"
    }

    /// Naming a group: an existing person by the name typed (case and spaces
    /// ignored), else a new name (`FacesNameForm`). Nil: nothing typed.
    public static func nameBody(_ typed: String, people: [HouseholdPerson]) -> Data? {
        let n = typed.trimmingCharacters(in: .whitespacesAndNewlines)
        if n.isEmpty { return nil }
        let body: [String: Any]
        if let hit = people.first(where: {
            $0.name.trimmingCharacters(in: .whitespacesAndNewlines).caseInsensitiveCompare(n) == .orderedSame
        }) {
            body = ["person_id": hit.id]
        } else {
            body = ["name": n]
        }
        return try? JSONSerialization.data(withJSONObject: body, options: [.sortedKeys])
    }

    /// Whether "Forget my face" is offered on a person's page: an admin, or
    /// this phone when it is that person's (the server checks the rest: the
    /// claim's age and key). Never on a shared screen, where faces aren't
    /// shown at all.
    public static func offersForget(admin: Bool, ownerPersonID: Int64?, personID: Int64, shared: Bool) -> Bool {
        !shared && (admin || ownerPersonID == personID)
    }

    public static func forgetTitle(mine: Bool, name: String) -> String { mine ? "Forget my face?" : "Forget \(name)’s face?" }

    /// `warning`: the server's note that another named person's faces were
    /// put together with theirs in the last day and go too, read in the
    /// People list; said first, as plain text.
    public static func forgetBody(_ name: String, warning: String? = nil) -> String {
        (warning.map { $0 + "\n\n" } ?? "") + forgetBodyLines(name)
    }

    private static func forgetBodyLines(_ name: String) -> String {
        "This deletes every saved face of \(name) and the groups they are in, and keeps a face pattern tied to nobody, "
            + "so new photos of them aren’t grouped or suggested again.\n\n"
            + "It’s permanent: \(name) stays forgotten even if faces are later turned off and on again "
            + "(turning faces off keeps the forget list).\n\n"
            + "Their photos and videos stay, and so does \(name) in People (voice, memories).\n\nThis can’t be undone."
    }

    /// The details' foot when delete isn't offered: on a shared screen it is
    /// the dashboard's; otherwise the dashboard's, or admin on this phone.
    public static func deleteLine(_ state: AdminSession.State, sharedScreen: Bool) -> String? {
        if deletesAdminHeld(state, sharedScreen: sharedScreen) { return nil }
        return sharedScreen ? deleteShared : AdminDeleteWords.filesOrPhone
    }

    /// A refusal's own words: the server's `detail`, when it is text.
    public static func refusalDetail(_ body: String?) -> String? {
        guard let body, let data = body.data(using: .utf8),
              let o = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return nil }
        // The server's sentence, as plain tidy text like a notice: no
        // control characters, one line of white space, capped.
        return (o["detail"] as? String).flatMap(ServerNotice.tidy)
    }
}
