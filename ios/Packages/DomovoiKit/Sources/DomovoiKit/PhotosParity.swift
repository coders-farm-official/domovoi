import Foundation
import Observation

// ---------------------------------------------------------------------------
// Photos parity (server batch 5; web PR #211 and its neighbours): what the
// dashboard's Photos page does that the phone's did not.
//
//   1. Order     the Timeline's "Newest first" / "Oldest first", remembered
//                on this phone the way the browser remembers it
//                (`domovoi.sort.photos`, per browser: no server write).
//   2. Same person?   GET /api/faces/suggestions, POST /api/faces/merge
//                (its `undo` id), POST /api/faces/merge/undo, POST
//                /api/faces/not-same.
//   3. Face tiles     GET /api/faces/face/{id}/thumb: the server's own crop.
//                A `204` until the worker has made it; `media_thumbs.ready`
//                names it as {"kind":"face","path":"<id>"}.
//   4. "Preparing small pictures"   `small_pictures` in
//                GET /api/media-understanding, and POST
//                /api/media-understanding/small-pictures {"paused": bool}
//                (admin: the server refuses anyone else).
//   5. `notice`  what the server says after a forget or a delete, said
//                INSTEAD of "forgotten", as plain text, length-capped.
//
// The words are the dashboard's (web/static/photos.jsx,
// media_understanding.jsx, people.jsx). Android has none of the five.
// ---------------------------------------------------------------------------

// MARK: - 5. the server's notice

/// The server's `notice` after a forget or a delete.
///
/// It is text the server wrote about faces that were or were not removed:
/// drawn as plain text only, with control characters dropped and runs of
/// white space made one space, and cut at ``maxLength``. It is said INSTEAD
/// of a success line, never beside one; with none, the caller says what the
/// dashboard says. A line that says success is only ever said after the
/// server answered 2xx.
public enum ServerNotice {
    /// The longest notice said. A forget or delete notice is a real
    /// instruction that names every other person involved (about 436
    /// characters for one person with short names, 1,448 with 100-character
    /// names, and 525–765 more for each extra person), so it has no small
    /// fixed size. 4,000 is Android's cap, for these and for `merged_warning`.
    public static let maxLength = 4000
    /// The most scalars looked at in one notice, so a body of combining
    /// marks can't make a short-looking line cost a lot to hold or draw.
    /// Never below ``maxLength``, or the scalar cut would come first.
    public static let maxScalars = 10_000
    /// A body longer than this is not read for a notice at all. 64 KiB holds
    /// a 4,000-character notice in any script with JSON around it, even when
    /// every character is `\uXXXX`-escaped (6 bytes) or a 4-byte scalar.
    public static let maxBody = 64 * 1024

    /// The notice in a 2xx body (`{"notice": "…"}`), nil for none: a `204`
    /// (empty), a body that is not an object, no `notice`, one that is not a
    /// string, or one with nothing left once tidied.
    public static func read(_ body: Data) -> String? {
        guard !body.isEmpty, body.count <= maxBody,
              let object = (try? JSONSerialization.jsonObject(with: body)) as? [String: Any],
              let raw = object["notice"] as? String else { return nil }
        return tidy(raw)
    }

    /// Plain, one line of white space, capped (with an ellipsis).
    public static func tidy(_ raw: String) -> String? {
        var out = ""
        var kept = 0
        var looked = 0
        var spaced = false
        for scalar in raw.unicodeScalars {
            looked += 1
            if kept >= maxScalars || looked > 10 * maxScalars { break }
            if scalar.properties.isWhitespace || CharacterSet.controlCharacters.contains(scalar)
                || scalar.properties.generalCategory == .format {
                if scalar.properties.isWhitespace { spaced = true }
                continue
            }
            if spaced && !out.isEmpty { out.append(" ") }
            spaced = false
            out.unicodeScalars.append(scalar)
            kept += 1
        }
        guard !out.isEmpty else { return nil }
        if out.count > maxLength { return String(out.prefix(maxLength - 1)) + "…" }
        return out
    }
}

/// What a forget or a delete says once the server confirmed it.
public struct ForgetSaid: Equatable, Sendable {
    public let text: String
    /// The server's notice (said until the person dismisses it) and not the
    /// usual line.
    public let isNotice: Bool

    public init(text: String, isNotice: Bool) { self.text = text; self.isNotice = isNotice }

    /// The server's notice if it sent one, else `usual`.
    public static func from(_ body: Data, usual: String) -> ForgetSaid {
        if let notice = ServerNotice.read(body) { return ForgetSaid(text: notice, isNotice: true) }
        return ForgetSaid(text: usual, isNotice: false)
    }
}

// MARK: - 1. order

/// Photos' orders (`PHOTOS_SORTS`): the Timeline only (a search is best
/// match first, and the control is not shown then).
public enum PhotosSort: String, CaseIterable, Sendable, Equatable {
    case newest, oldest

    public var label: String { self == .newest ? "Newest first" : "Oldest first" }

    /// `Order`, and the control's spoken label.
    public static let heading = "Order"
    public static let spokenLabel = "Order photos by"

    /// The key the browser keeps it under, kept the same here.
    public static let storageKey = "domovoi.sort.photos"
}

/// Whether a house takes `sort` on the Timeline.
public enum PhotosSortSupport: Sendable, Equatable {
    /// Not asked yet, or the answer settled nothing: newest first, no control.
    case unknown
    case supported
    /// An older house: it has one order, newest first.
    case absent
}

/// The order this phone remembers. Per phone, as the browser's is per
/// browser: the web keeps it in `localStorage` and tells the server nothing,
/// so neither does this. A value that is not one of the two is "newest".
public struct PhotosSortStore: Sendable {
    private let place: any SavedState

    public init(place: any SavedState = UserDefaultsSavedState(key: PhotosSort.storageKey)) {
        self.place = place
    }

    public var sort: PhotosSort {
        get {
            place.read().flatMap { String(data: $0, encoding: .utf8) }.flatMap(PhotosSort.init(rawValue:)) ?? .newest
        }
        nonmutating set { place.write(Data(newValue.rawValue.utf8)) }
    }
}

// MARK: - 4. "Preparing small pictures"

/// `small_pictures` in `GET /api/media-understanding`: the newest photos'
/// small pictures made ahead, one at a time, while the house is quiet.
public struct SmallPictures: Equatable, Sendable, Decodable {
    public var paused = false
    public var done = 0
    public var total = 0
    /// Why it is waiting: `music`, `video`, `busy`; nil when it is not.
    public var waiting: String?

    public init(paused: Bool = false, done: Int = 0, total: Int = 0, waiting: String? = nil) {
        self.paused = paused; self.done = done; self.total = total; self.waiting = waiting
    }

    enum CodingKeys: String, CodingKey { case paused, done, total, waiting }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        paused = (try? c.decodeIfPresent(Bool.self, forKey: .paused)) ?? false
        done = (try? c.decodeIfPresent(Int.self, forKey: .done)) ?? 0
        total = (try? c.decodeIfPresent(Int.self, forKey: .total)) ?? 0
        waiting = (try? c.decodeIfPresent(String.self, forKey: .waiting)) ?? nil
    }
}

/// The line and the control, in the dashboard's words
/// (media_understanding.jsx, "Progress").
public enum SmallPicturesRules {
    public static let path = "/api/media-understanding/small-pictures"
    /// The dashboard reads it again this often while some are left (nothing
    /// pushes their count).
    public static let pollSeconds = 15

    /// Shown while some are left, and while paused (that is where Resume is).
    public static func shown(_ s: SmallPictures?) -> Bool {
        guard let s else { return false }
        return s.paused || s.done < s.total
    }

    /// Read again on a timer: some left and not paused.
    public static func shouldPoll(_ s: SmallPictures?) -> Bool {
        guard let s, shown(s) else { return false }
        return !s.paused
    }

    public static func line(_ s: SmallPictures) -> String {
        s.paused ? "Preparing small pictures is paused."
            : "Preparing small pictures: \(PhotosRules.count(s.done)) of \(PhotosRules.count(s.total))"
    }

    public static let why = [
        "music": "Waiting while music is playing.",
        "video": "Waiting while a video is being watched.",
        "busy": "Waiting while the house is busy with other work.",
    ]
    public static let whyDefault = "So Photos opens quickly. It waits while the house is busy."

    /// The sentence after the line.
    public static func reason(_ s: SmallPictures) -> String {
        if !s.paused, let key = s.waiting, let said = why[key] { return said }
        return whyDefault
    }

    public static func buttonLabel(_ s: SmallPictures) -> String { s.paused ? "Resume pictures" : "Pause pictures" }

    /// What is said once the server confirmed it (the dashboard says these,
    /// chosen by the state pressed from).
    public static func done(from s: SmallPictures) -> String { s.paused ? "carrying on" : "paused" }

    /// Body for the pause or the resume.
    public static func body(pause: Bool) -> Data {
        (try? JSONSerialization.data(withJSONObject: ["paused": pause], options: [.sortedKeys])) ?? DomovoiClient.emptyObject
    }

    /// The whole line for a screen reader: the count, a full stop, and why.
    /// (The dashboard sets the reason in a muted colour after the count; the
    /// phone shows it on a line of its own, and says it after a stop.)
    public static func spoken(_ s: SmallPictures) -> String {
        let count = line(s)
        return (count.hasSuffix(".") ? count : count + ".") + " " + reason(s)
    }
}

// MARK: - 3. the server's face crop

public extension PhotosRules {
    /// The server's square picture of one face (`GET /api/faces/face/{id}/thumb`).
    static func faceThumbPath(_ faceID: Int64) -> String { "/api/faces/face/\(faceID)/thumb" }

    /// What `media_thumbs.ready` calls it (`mediaThumbIdent`).
    static func faceThumbIdent(_ faceID: Int64) -> String { ["face", "", String(faceID), ""].joined(separator: "\n") }

    /// A face in a photo has a crop of its own; one in a video shows the
    /// video's poster (there is no frame to crop from).
    static func hasServerCrop(_ face: FaceRow) -> Bool { face.kind != "video" && face.faceID > 0 }
}

/// How a house gives a face's picture. 1.5.0 to 1.6.1 have no
/// `GET /api/faces/face/{id}/thumb` (and no capability or version that names
/// it: a house built from main reports the same version), so the phone asks
/// once, with an id no house has (see ``PhotosRules/faceCropProbePath``).
public enum FaceCropSupport: Sendable, Equatable {
    /// Not asked yet, or the answer settled nothing: no face is drawn.
    case unknown
    /// The house cuts faces: its own crop is drawn.
    case server
    /// An older house: the face is cut on the phone from its photo's
    /// thumbnail, held in memory only and dropped as a server crop is.
    case local
}

// The probes below rely on main's own 422 validation (`face_id` is `ge=1` on
// the face-crop route; `sort` has the pattern `^(newest|oldest)$`) because no
// capability flag exists. Replace them with one if the core adds one.
public extension PhotosRules {
    /// Face id 0 is no face. A house with the route refuses it as a bad id
    /// (a 422, before it looks for a face); a house without the route has no
    /// such page at all (a 404). Asking it costs no face and no picture.
    static let faceCropProbePath = "/api/faces/face/0/thumb"

    /// What the probe's answer says. Only a 404 means no route; a refusal
    /// of the id means the route is there. No status (no reply), or any other
    /// (a 401 may be the gate and not the route, a 5xx the house's trouble),
    /// settles nothing.
    static func faceCropSupport(afterStatus status: Int?) -> FaceCropSupport {
        switch status {
        case 404?: return .local
        case 400?, 422?: return .server
        default: return .unknown
        }
    }

    /// The path of the picture that draws `face` at a house of this kind;
    /// nil while nothing may be drawn (unknown, or a face with no crop).
    /// A face in a video shows the video's poster at any house.
    static func faceDrawPath(_ face: FaceRow, support: FaceCropSupport) -> String? {
        if face.kind == "video" { return thumbPath(libraryID: face.libraryID, path: face.relPath, video: true) }
        switch support {
        case .unknown: return nil
        case .server: return hasServerCrop(face) ? faceThumbPath(face.faceID) : nil
        case .local: return thumbPath(libraryID: face.libraryID, path: face.relPath, video: false, size: "l")
        }
    }
}

// MARK: - 2. "Same person?"

/// One side of a suggested pair.
public struct FaceSuggestionSide: Equatable, Sendable, Decodable {
    public var groupID: Int64 = 0
    public var personID: Int64?
    public var name: String?
    public var faces = 0
    public var cover: FaceRow?

    public init(groupID: Int64 = 0, personID: Int64? = nil, name: String? = nil, faces: Int = 0, cover: FaceRow? = nil) {
        self.groupID = groupID; self.personID = personID; self.name = name; self.faces = faces; self.cover = cover
    }

    enum CodingKeys: String, CodingKey {
        case name, faces, cover
        case groupID = "group_id", personID = "person_id"
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        groupID = (try? c.decodeIfPresent(Int64.self, forKey: .groupID)) ?? 0
        personID = (try? c.decodeIfPresent(Int64.self, forKey: .personID)) ?? nil
        name = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? nil
        faces = (try? c.decodeIfPresent(Int.self, forKey: .faces)) ?? 0
        cover = (try? c.decodeIfPresent(FaceRow.self, forKey: .cover)) ?? nil
    }
}

/// A pair the house is not sure of: `other` would join `into`.
public struct FaceSuggestion: Equatable, Sendable, Decodable, Identifiable {
    public var into = FaceSuggestionSide()
    public var other = FaceSuggestionSide()
    public var id: String { "\(into.groupID):\(other.groupID)" }

    public init(into: FaceSuggestionSide = FaceSuggestionSide(), other: FaceSuggestionSide = FaceSuggestionSide()) {
        self.into = into; self.other = other
    }

    enum CodingKeys: String, CodingKey { case into, other }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        into = try c.decode(FaceSuggestionSide.self, forKey: .into)
        other = try c.decode(FaceSuggestionSide.self, forKey: .other)
    }

    /// Both groups are real.
    var isUsable: Bool { into.groupID > 0 && other.groupID > 0 && into.groupID != other.groupID }
}

struct FaceSuggestionsAnswer: Decodable {
    let suggestions: [FaceSuggestion]

    enum CodingKeys: String, CodingKey { case suggestions }

    init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let rows = (try? c.decodeIfPresent([LenientRow<FaceSuggestion>].self, forKey: .suggestions)) ?? nil
        // One row per pair: the first of any repeated id stays.
        var seen = Set<String>()
        suggestions = (rows ?? []).compactMap(\.value).filter(\.isUsable).filter { seen.insert($0.id).inserted }
    }
}

private struct LenientRow<Row: Decodable>: Decodable {
    let value: Row?
    init(from decoder: any Decoder) throws { value = try? Row(from: decoder) }
}

/// "Same person?" words and routes (photos.jsx `FacesSameCard`).
public enum SamePersonRules {
    public static let title = "same person?"
    public static let sub = "these look alike, but Domovoi isn’t sure"
    public static let yes = "Yes, same person"
    public static let no = "No"
    public static let putTogether = "put together"
    public static let undone = "undone"
    public static let undoLabel = "Undo"
    public static let dismissLabel = "dismiss"

    public static let suggestionsPath = "/api/faces/suggestions"
    public static let mergePath = "/api/faces/merge"
    public static let undoPath = "/api/faces/merge/undo"
    public static let notSamePath = "/api/faces/not-same"

    public static func isThis(_ name: String) -> String { "Is this \(name)?" }

    public static func notUndone(_ why: String) -> String { "not undone: \(ServerNotice.tidy(why) ?? "")" }

    public static func mergeBody(into: Int64, other: Int64) -> Data {
        (try? JSONSerialization.data(withJSONObject: ["into": into, "groups": [other]], options: [.sortedKeys]))
            ?? DomovoiClient.emptyObject
    }

    public static func undoBody(_ undo: String) -> Data {
        (try? JSONSerialization.data(withJSONObject: ["undo": undo], options: [.sortedKeys])) ?? DomovoiClient.emptyObject
    }

    /// "No": the two covers, as the dashboard sends them. Nil when either
    /// side has no face to point at (the dashboard disables the button).
    public static func notSameBody(_ s: FaceSuggestion) -> Data? {
        guard let a = s.into.cover?.faceID, let b = s.other.cover?.faceID, a > 0, b > 0, a != b else { return nil }
        return try? JSONSerialization.data(withJSONObject: ["faces": [a, b]], options: [.sortedKeys])
    }

    /// The `undo` id in a merge's answer, if there is one worth keeping.
    public static func undoID(in answer: Data) -> String? {
        guard let object = (try? JSONSerialization.jsonObject(with: answer)) as? [String: Any],
              let undo = object["undo"] as? String, (1...64).contains(undo.count) else { return nil }
        return undo
    }
}

/// The Undo offered after a merge. The dashboard's toast stays until it is
/// dismissed or Undo is pressed; the server keeps the record for a day, so
/// the offer ends then too (a little early: the day is the server's).
public struct MergeUndo: Equatable, Sendable {
    /// How long Undo is offered: the server keeps a merge's record for a
    /// day; this is 23 hours.
    public static let window: TimeInterval = 23 * 3600

    public let id: String
    public let offeredAt: Date
    /// The house the merge was made at, and the generation of the screen's
    /// identity then: Undo is offered, and sent, only while both still hold.
    public let server: String
    public let generation: Int

    public init(id: String, offeredAt: Date, server: String = "", generation: Int = 0) {
        self.id = id; self.offeredAt = offeredAt; self.server = server; self.generation = generation
    }

    public func isOpen(now: Date) -> Bool { now.timeIntervalSince(offeredAt) < Self.window }
}

/// The "Same person?" card's model: the pairs, the answers, the Undo.
///
/// "Yes" and "No" go through this phone's own household access (the server
/// lists a pair with a named person in it for an admin's request only, and an
/// admin's merge of named people stays on the dashboard, as before). Nothing
/// is said as done until the server answered 2xx.
///
/// A change of asker in the middle of a merge drops that merge's answer: the
/// merge may well have happened at the server, but nothing is claimed here
/// (no "put together", no Undo) for an asker who did not make it. That is the
/// honest direction.
///
/// **It belongs to one house and one asker.** A change of house
/// (``AppContainer/onServerChange(_:)``) or of who is asking
/// (``PersonScope``) bumps ``generation`` and clears the Undo and the
/// words; an answer that was on its way across the change is dropped; and an
/// Undo made at another house is never offered or sent here.
@MainActor
@Observable
public final class PhotoSameModel {
    public let suggestions: ApiRead<[FaceSuggestion]>
    public private(set) var busy = false
    public private(set) var said: String?
    /// The Undo on offer, if any.
    public private(set) var undo: MergeUndo?
    /// Moves on every change of house or asker.
    public private(set) var generation = 0

    private let caller: PhotoFacesCaller
    private let now: @Sendable () -> Date
    private let container: AppContainer
    private var serverSink: Int?
    /// The house `said` and `undo` were set at: if the screen is shown again
    /// at another, they are not shown (``start()``).
    private var wordsHouse: String?
    /// The People tab reads again after an answer.
    public var onChanged: @MainActor () -> Void = {}

    public init(in container: AppContainer, now: @escaping @Sendable () -> Date = { Date() }) {
        self.container = container
        let client = container.client
        let features = container.houseFeatures
        suggestions = ApiRead(in: container) {
            // A house whose list lacks `face_suggestions` answers 404: no call.
            if features.has(HouseFeatures.faceSuggestions) == false { return [] }
            return try await client.get(SamePersonRules.suggestionsPath, as: FaceSuggestionsAnswer.self).suggestions
        }
        caller = PhotoFacesCaller(container: container)
        self.now = now
        joinTheHouse()
        // Another asker at the same house, or the house itself: a fresh start.
        container.personScope.observe(self, on: .person) { model in model.reset() }
    }

    /// The house this phone talks to now, normalised.
    private var house: String { ServerCredentials.normalize(container.store.serverURL) }

    private func joinTheHouse() {
        guard serverSink == nil else { return }
        serverSink = container.onServerChange { [weak self] in
            Task { @MainActor in self?.serverChanged() }
        }
    }

    public func start() {
        joinTheHouse()
        // Stopped, the house changed, shown again: what was said or offered
        // belongs to the other house.
        if let wordsHouse, wordsHouse != house { reset() }
        suggestions.refresh()
    }

    public func stop() {
        suggestions.stop()
        if let serverSink { container.removeServerChangeSink(serverSink) }
        serverSink = nil
    }

    /// Nothing at all when there is nothing to ask.
    public var pairs: [FaceSuggestion] { suggestions.data ?? [] }

    /// The Undo, while it is still on offer: inside its window, at the
    /// house it was made at, for the asker it was made for.
    public var undoOffer: MergeUndo? {
        guard let undo, undo.isOpen(now: now()), undo.server == house, undo.generation == generation else { return nil }
        return undo
    }

    public func takeSaid() -> String? { defer { said = nil }; return said }

    /// "Yes, same person".
    public func yes(_ pair: FaceSuggestion) {
        guard !busy else { return }
        busy = true
        let body = SamePersonRules.mergeBody(into: pair.into.groupID, other: pair.other.groupID)
        let caller = caller
        let at = now()
        let server = house
        let asked = generation
        Task { @MainActor [weak self] in
            let out = await caller.post(SamePersonRules.mergePath, body: body, as: .phone)
            // The house or the asker moved on the way: this answer is not
            // for this screen, and no Undo from it is offered.
            guard let self, self.generation == asked else { return }
            self.busy = false
            self.wordsHouse = server
            switch out {
            case .success(let answer):
                self.undo = SamePersonRules.undoID(in: answer)
                    .map { MergeUndo(id: $0, offeredAt: at, server: server, generation: asked) }
                self.said = SamePersonRules.putTogether
            case .failure(let refusal):
                self.said = refusal.said
            }
            self.answered()
        }
    }

    /// "No": it stops asking about that pair.
    public func no(_ pair: FaceSuggestion) {
        guard !busy, let body = SamePersonRules.notSameBody(pair) else { return }
        busy = true
        let caller = caller
        let asked = generation
        let server = house
        Task { @MainActor [weak self] in
            let out = await caller.post(SamePersonRules.notSamePath, body: body, as: .phone)
            guard let self, self.generation == asked else { return }
            self.busy = false
            self.wordsHouse = server
            if case .failure(let refusal) = out { self.said = refusal.said }
            self.answered()
        }
    }

    /// Undo the last merge. Gone either way once pressed, as the
    /// dashboard's toast is. Sent only to the house it was made at.
    public func undoMerge() {
        guard !busy, let offer = undoOffer else { return }
        busy = true
        undo = nil
        let caller = caller
        let asked = generation
        let server = house
        Task { @MainActor [weak self] in
            let out = await caller.post(SamePersonRules.undoPath, body: SamePersonRules.undoBody(offer.id), as: .phone)
            guard let self, self.generation == asked else { return }
            self.busy = false
            self.wordsHouse = server
            switch out {
            case .success: self.said = SamePersonRules.undone
            case .failure(let refusal): self.said = SamePersonRules.notUndone(PhotoFacesCaller.unprefixed(refusal.said))
            }
            self.answered()
        }
    }

    /// The Undo's ✕.
    public func dismissUndo() { undo = nil }

    private func answered() {
        suggestions.refresh()
        onChanged()
    }

    /// A new house or a new asker: nothing held is this one's.
    private func reset() {
        generation += 1
        undo = nil
        said = nil
        wordsHouse = nil
        busy = false
    }

    /// The app moved house.
    public func serverChanged() {
        reset()
        suggestions.serverChanged()
    }
}
