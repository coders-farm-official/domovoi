import Foundation
import Observation

// ---------------------------------------------------------------------------
// Photos' inner pages (1.6.0, Android 1ff2f0d7): a folder
// (`PhotoFolders.kt`), the people overview, a person and a group
// (`PhotoFaces.kt`), and one photo's details (`PhotoDetails.kt`).
// ---------------------------------------------------------------------------

// MARK: - Folders: the folders in Pictures

/// One folder in the Pictures library, as Files lists it
/// (`GET /api/files/browse`, newest first, a page at a time). A folder is how
/// a house already groups its pictures on disk (a trip, a year, phone
/// backups); albums (``PhotoAlbumPageModel``) are Domovoi's own hand-picked
/// sets and never move a file. Its folders first, then its photos (photos
/// only: a video in Pictures is on the Videos screens).
@MainActor
@Observable
public final class PhotoFolderModel {
    public let path: String
    public let entries: Pager<FolderEntry, String>

    /// Files' own push: a file moved, came or went.
    public static let events: Set<String> = ["files.changed"]

    public init(path: String, deviceID: String?, in container: AppContainer) {
        self.path = path
        let client = container.client
        let base = PhotosRules.folderPath(path, deviceID: deviceID)
        entries = Pager(in: container, eventTypes: Self.events, pageSize: PhotosConfig.pageSize, keyOf: { $0.rel }) { request in
            let body = try await client.raw(method: "GET", path: Paging.path(base, request))
            return try DomovoiClient.decode(body, as: Page<FolderEntry>.self)
        }
    }

    public var shown: [FolderEntry] { entries.state.items.filter(\.inFolder) }
    public var folders: [FolderEntry] { shown.filter(\.isDir) }
    public var files: [PhotoItem] { shown.filter { !$0.isDir }.map { $0.item(libraryID: PhotosConfig.picturesLibrary) } }

    public var title: String { PhotosRules.folderTitle(path) }

    public var empty: (title: String, line: String)? {
        let s = entries.state
        guard s.loaded, shown.isEmpty, !s.hasMore, s.error == nil else { return nil }
        return (path.isEmpty ? "no folders yet" : "nothing in this folder", PhotosOrganizeRules.foldersEmptyLine)
    }

    public func start() {
        entries.resume()
        if !entries.state.loaded { entries.reset() }
    }

    public func stop() { entries.stop() }
    public func received(_ event: StateEvent) { entries.received(event) }
}

// MARK: - faces: one call, said and refused in the server's words

/// Who a faces change goes as.
public enum PhotoFacesAs: Sendable {
    /// This phone, as any household device.
    case phone
    /// An admin: with the admin session, only to its server.
    case admin
    /// The person's own phone: with its claim key.
    case owner(deviceID: String, claimKey: String?)
}

/// One faces change (`facesCall`): its answer, or why not ("not done: …").
public struct PhotoFacesCaller: Sendable {
    let client: DomovoiClient
    let admin: AdminSession
    let server: @Sendable () -> String

    public init(container: AppContainer) {
        client = container.client
        admin = container.admin
        let store = container.store
        server = { store.serverURL }
    }

    public func post(_ path: String, body: Data?, as who: PhotoFacesAs) async -> Result<Data, PhotoFacesRefusal> {
        let client = client
        let sent = body ?? DomovoiClient.emptyObject
        do {
            switch who {
            case .admin:
                return .success(try await admin.act { h, srv in
                    try await client.raw(method: "POST", path: path, body: sent, headers: h, onlyTo: srv)
                })
            case .owner(let deviceID, let key):
                let srv = server()
                return .success(try await client.raw(
                    method: "POST", path: path, body: sent,
                    headers: claimHeaders(deviceID: deviceID, claimKey: key), onlyTo: srv
                ))
            case .phone:
                return .success(try await client.raw(method: "POST", path: path, body: sent, onlyTo: server()))
            }
        } catch {
            return .failure(PhotoFacesRefusal(said: "not done: " + Self.why(error)))
        }
    }

    /// A refusal's sentence without its "not done: " lead.
    public static func unprefixed(_ said: String) -> String {
        said.hasPrefix("not done: ") ? String(said.dropFirst("not done: ".count)) : said
    }

    static func why(_ error: any Error) -> String {
        if let e = error as? DomovoiError {
            if let detail = PhotosRules.refusalDetail(e.failure?.body) { return detail }
            return failureText("change it", e)
        }
        if let why = (error as? AdminSession.AdminUnavailable)?.reason { return why }
        if error is AdminSession.NotSignedIn { return adminOnly }
        return "change it failed"
    }
}

public struct PhotoFacesRefusal: Error, Sendable, Equatable {
    public let said: String
}

// MARK: - People: named people and unnamed groups

/// The People tab's first page (`FacesOverview`): named people, unnamed
/// groups, "show more" for the small ones.
@MainActor
@Observable
public final class PhotoPeopleModel {
    public private(set) var more = false
    public private(set) var overview: ApiRead<FacesOverview>
    private let container: AppContainer

    public init(in container: AppContainer) {
        self.container = container
        overview = Self.read(more: false, in: container)
    }

    private static func read(more: Bool, in container: AppContainer) -> ApiRead<FacesOverview> {
        let client = container.client
        return ApiRead(in: container, eventTypes: PhotosConfig.understandingEvents) {
            try await client.get(PhotosRules.peoplePath(more: more), as: FacesOverview.self)
        }
    }

    public func toggleMore() {
        more.toggle()
        overview.stop()
        overview = Self.read(more: more, in: container)
        overview.refresh()
    }

    public var moreLine: String {
        more ? "Every group, the small ones too."
            : "Groups of fewer than \(overview.data?.shownMinFaces ?? 3) faces are folded away: mostly people in the background."
    }

    public var noGroupsLine: String { more ? "no unnamed groups" : "no unnamed groups yet" }

    /// "getting the face models ready…" while they aren't here.
    public static func modelsLine(_ status: FacesStatus?) -> String? {
        guard let status, !status.modelsReady else { return nil }
        if let e = status.fetchError { return "the face models aren’t here yet: \(e)" }
        return "getting the face models ready…"
    }

    public func start() { overview.refresh() }
    public func stop() { overview.stop() }
    public func received(_ event: StateEvent) { overview.received(event) }
}

/// A person's or group's best face (the server lists confirmed first, then
/// by quality): one read per card, held while it is on screen.
@MainActor
@Observable
public final class PhotoGroupFaceModel {
    public let read: ApiRead<FaceRow?>

    public init(groupID: Int64?, in container: AppContainer) {
        let client = container.client
        read = ApiRead(in: container) {
            guard let groupID else { return nil }
            return try await client.get(PhotosRules.groupPath(groupID, limit: 1), as: FaceGroup.self).faces.first
        }
    }
}

// MARK: - a person

/// A named person (`FacesPerson`): their photos and videos, the faces to
/// check ("yes, Sam" / "not this person"), and "Forget my face" for an admin
/// or the person's own phone.
@MainActor
@Observable
public final class PhotoPersonModel {
    public let personID: Int64
    public let overview: ApiRead<FacesOverview>
    public private(set) var group: ApiRead<FaceGroup?>
    public let items: Pager<PersonItem, Int64>
    public private(set) var busy = false
    public private(set) var said: String?
    /// `said` is the server's notice, said until it is dismissed.
    public private(set) var saidIsNotice = false
    /// The person is gone (forgotten): the page closes.
    public private(set) var gone = false

    private let container: AppContainer
    private let caller: PhotoFacesCaller
    private var groupFor: Int64?

    public init(personID: Int64, in container: AppContainer) {
        self.personID = personID
        self.container = container
        caller = PhotoFacesCaller(container: container)
        let client = container.client
        overview = ApiRead(in: container) {
            try await client.get(PhotosRules.peoplePath(more: true), as: FacesOverview.self)
        }
        group = ApiRead(in: container) { nil }
        items = Pager(in: container, pageSize: PhotosConfig.pageSize, keyOf: { $0.itemID }) { request in
            let body = try await client.raw(method: "GET", path: Paging.path(PhotosRules.personItemsPath(personID), request))
            return try DomovoiClient.decode(body, as: Page<PersonItem>.self)
        }
        overview.onValue = { [weak self] in self?.overviewLanded() }
    }

    public var person: FacePerson? { overview.data?.people.first { $0.id == personID } }

    public var toCheck: [FaceRow] { (group.data ?? nil)?.faces.filter(\.suggested) ?? [] }

    public var headLine: String? {
        person.map { "\(PhotosRules.faces($0.faces)) · \(PhotosRules.count($0.confirmed)) confirmed" }
    }

    private func overviewLanded() {
        let gid = person?.groupID
        guard gid != groupFor || group.data == nil else {
            group.refresh()
            return
        }
        groupFor = gid
        group.stop()
        let client = container.client
        group = ApiRead(in: container) {
            guard let gid else { return nil }
            return try await client.get(PhotosRules.groupPath(gid), as: FaceGroup.self)
        }
        group.refresh()
    }

    public func start() {
        overview.refresh()
        items.resume()
        if !items.state.loaded { items.reset() }
    }

    public func stop() {
        overview.stop()
        group.stop()
        items.stop()
    }

    public func takeSaid() -> String? { defer { said = nil }; return said }

    /// What `said` is, with whether it is the server's notice.
    public func takeSaidWithKind() -> (text: String, isNotice: Bool)? {
        guard let text = said else { return nil }
        defer { said = nil; saidIsNotice = false }
        return (text, saidIsNotice)
    }

    private func act(_ path: String, body: Data?, as who: PhotoFacesAs, done: String,
                     after: @escaping @MainActor () -> Void) {
        act(path, body: body, as: who, saying: { _ in ForgetSaid(text: done, isNotice: false) }, after: after)
    }

    private func act(_ path: String, body: Data?, as who: PhotoFacesAs, saying: @escaping @Sendable (Data) -> ForgetSaid,
                     after: @escaping @MainActor () -> Void) {
        guard !busy else { return }
        busy = true
        let caller = caller
        Task { @MainActor [weak self] in
            let out = await caller.post(path, body: body, as: who)
            guard let self else { return }
            self.busy = false
            switch out {
            case .success(let answer):
                let line = saying(answer)
                self.said = line.text
                self.saidIsNotice = line.isNotice
                after()
            case .failure(let f):
                self.saidIsNotice = false
                self.said = f.said
            }
        }
    }

    private func refreshAll() {
        overview.refresh()
        items.reload()
    }

    /// "yes, Sam".
    public func confirm(_ face: FaceRow, name: String) {
        let body = try? JSONSerialization.data(withJSONObject: ["person_id": personID])
        act("/api/faces/face/\(face.faceID)/confirm", body: body, as: .phone, done: "confirmed: \(name)") { [weak self] in
            self?.refreshAll()
        }
    }

    /// "not this person".
    public func notThisPerson(_ face: FaceRow) {
        act("/api/faces/face/\(face.faceID)/not-this-person", body: nil, as: .phone, done: "taken off") { [weak self] in
            self?.refreshAll()
        }
    }

    /// "Forget my face", after the confirmation.
    ///
    /// Said once the server answered: its `notice` when it sent one (some of
    /// the faces were or were not theirs to remove), INSTEAD of "face
    /// forgotten" (the dashboard's words). A person whose faces include
    /// another named person's, put together in the last day, is asked again
    /// with `confirm_merged` once this phone has shown that warning in the
    /// confirmation.
    ///
    /// - Parameter shownWarning: the `merged_warning` the confirmation
    ///   showed (nil if it showed none). `confirm_merged` goes only if the
    ///   person's warning now is that very text; if it changed (or came) since,
    ///   no flag is sent and the server's 409 says what it is, so a person
    ///   never confirms a warning they were not shown.
    public func forget(as who: PhotoFacesAs, shownWarning: String? = nil) {
        let confirmed = shownWarning != nil && shownWarning == person?.mergedWarning
        let body = confirmed ? try? JSONSerialization.data(withJSONObject: ["confirm_merged": true]) : nil
        act("/api/faces/people/\(personID)/forget", body: body, as: who,
            saying: { ForgetSaid.from($0, usual: "face forgotten") }) { [weak self] in
            self?.gone = true
        }
    }
}

// MARK: - an unnamed group

/// An unnamed group (`FacesGroup`): add a name (someone the house knows, or a
/// new name), hide it, or take a face out ("not the same person"). A group
/// that has a person now opens their page.
@MainActor
@Observable
public final class PhotoGroupModel {
    public let groupID: Int64
    public let group: ApiRead<FaceGroup>
    public let people: ApiRead<[HouseholdPerson]>
    public private(set) var busy = false
    public private(set) var said: String?
    /// Named: whose page opens now.
    public private(set) var namedAs: Int64?
    /// Named with no person in the answer, or hidden: the page closes.
    public private(set) var gone = false

    private let caller: PhotoFacesCaller

    public init(groupID: Int64, in container: AppContainer) {
        self.groupID = groupID
        caller = PhotoFacesCaller(container: container)
        let client = container.client
        group = ApiRead(in: container) {
            try await client.get(PhotosRules.groupPath(groupID), as: FaceGroup.self)
        }
        people = ApiRead(in: container) {
            (try? await client.get(PhotosRules.people, as: [Lenient<HouseholdPerson>].self))?.compactMap(\.value) ?? []
        }
    }

    /// The people the house already knows, matching what is typed (the
    /// dashboard's datalist).
    public func known(_ typed: String) -> [HouseholdPerson] {
        let t = typed.trimmingCharacters(in: .whitespacesAndNewlines)
        return Array((people.data ?? []).filter { t.isEmpty || $0.name.localizedCaseInsensitiveContains(t) }.prefix(8))
    }

    public func start() {
        group.refresh()
        people.refresh()
    }

    public func stop() {
        group.stop()
        people.stop()
    }

    public func takeSaid() -> String? { defer { said = nil }; return said }

    private func act(_ path: String, body: Data?, done: String, after: @escaping @MainActor (Data) -> Void) {
        guard !busy else { return }
        busy = true
        let caller = caller
        Task { @MainActor [weak self] in
            let out = await caller.post(path, body: body, as: .phone)
            guard let self else { return }
            self.busy = false
            switch out {
            case .success(let data):
                self.said = done
                after(data)
            case .failure(let f):
                self.said = f.said
            }
        }
    }

    public func name(_ typed: String) {
        guard let body = PhotosRules.nameBody(typed, people: people.data ?? []) else { return }
        act("/api/faces/groups/\(groupID)/name", body: body, done: "named") { [weak self] data in
            let person = ((try? JSONSerialization.jsonObject(with: data)) as? [String: Any])?["person_id"] as? NSNumber
            if let person { self?.namedAs = person.int64Value } else { self?.gone = true }
        }
    }

    public func hide() {
        let body = try? JSONSerialization.data(withJSONObject: ["hidden": true])
        act("/api/faces/groups/\(groupID)/hide", body: body, done: "hidden") { [weak self] _ in self?.gone = true }
    }

    /// "not the same person": the face into a group of its own.
    public func split(_ face: FaceRow) {
        let body = try? JSONSerialization.data(withJSONObject: ["face_ids": [face.faceID]])
        act("/api/faces/split", body: body, done: "taken out of this group") { [weak self] _ in self?.group.refresh() }
    }
}

// MARK: - one photo's details

/// The full details of one photo or video (`PhotosDetails`): read from the
/// details route; until it answers (or when it can't), what the list already
/// knows. A video's frames and what is said page with "show more".
@MainActor
@Observable
public final class PhotoDetailsModel {
    public let item: PhotoItem
    /// The details, or nil: a folder's file the catalogue hasn't got (404
    /// "not catalogued yet").
    public let read: ApiRead<MediaDetails?>
    public private(set) var extraFrames: [DetailsFrame] = []
    public private(set) var extraLines: [DetailsLine] = []
    public private(set) var framesPage: DetailsPage?
    public private(set) var linesPage: DetailsPage?
    public private(set) var busy = false

    private let base: String
    private let client: DomovoiClient
    private let admin: AdminSession

    public init(item: PhotoItem, in container: AppContainer) {
        self.item = item
        let client = container.client
        self.client = client
        admin = container.admin
        let base = PhotosRules.detailsPath(item)
        self.base = base
        let byFile = item.id == nil
        read = ApiRead(in: container) {
            do throws(DomovoiError) {
                return try await client.get(base, as: MediaDetails.self)
            } catch let trouble {
                if byFile, trouble.failure?.status == 404 { return nil }
                throw trouble
            }
        }
    }

    public var details: MediaDetails? { read.data ?? nil }

    // MARK: organizing (1.6.0): the heart, who liked it, its albums

    /// The heart as changed here, over the details' own.
    private var heartNow: (favorite: Bool, likedBy: [LikedBy]?)?
    /// The albums as read again after an add here.
    private var albumsNow: [AlbumRef]?

    public var favorite: Bool { heartNow?.favorite ?? details?.favorite ?? false }
    public var likedByLine: String? { PhotosOrganizeRules.likedByLine(heartNow?.likedBy ?? details?.likedBy) }
    public var albums: [AlbumRef] { albumsNow ?? details?.albums ?? [] }

    /// The heart, only where the server says this phone may (`can_like`),
    /// and never on a video (photos only: the server says false for one).
    public var offersHeart: Bool {
        guard let d = details, !item.video else { return false }
        return d.canLike && PhotosOrganizeRules.organizable(d)
    }
    /// "add to album", only where the server says so (`can_organize`), and
    /// never for a video (albums hold photos only).
    public var offersAddToAlbum: Bool {
        guard let d = details, !item.video else { return false }
        return d.canOrganize && PhotosOrganizeRules.organizable(d)
    }
    /// "more like this": a photo, understanding on, the server offering it.
    public var offersSimilar: Bool { details.map(PhotosOrganizeRules.offersSimilar) ?? false }

    /// Heart it, or take the heart back: what went wrong in words, or nil.
    public func heart() async -> String? {
        guard offersHeart, let id = details?.id, !busy else { return nil }
        busy = true
        defer { busy = false }
        do throws(DomovoiError) {
            let answer = try await PhotosOrganizeApi(client: client).heart(itemID: id, on: !favorite)
            heartNow = (answer.favorite, answer.likedBy ?? heartNow?.likedBy ?? details?.likedBy)
            return nil
        } catch {
            return PhotosOrganizeRules.failed("Liking it", error)
        }
    }

    // MARK: photos from friend houses (1.6.0)

    /// Who it came from, when a friend house sent it (`received`), else nil.
    public private(set) var received: PhotoReceived?
    /// The house answered whether it was received (a failed read leaves this
    /// false, and then nothing is decoded: see ``canOpenFullSize``).
    public private(set) var sharingKnown = false
    /// "Open full size" decodes the original's bytes in this app, so it is
    /// offered only for a picture this house is sure is its own: the house
    /// said it was not received, or it has no catalogue id to be received
    /// under. A friend's picture is another house's bytes: never decoded here
    /// (security round 8), only saved (the share sheet) or previewed out of
    /// process (Files). An unanswered question is a no.
    public var canOpenFullSize: Bool {
        guard !item.video, received == nil, item.fromFriend == nil else { return false }
        // Only a picture with a catalogue id can be asked "was it received?".
        // Without one (an uncatalogued folder file) the house cannot say it is
        // its own, so it is never opened here (R8F IOS-FIXES-1).
        guard let d = details, d.id != nil else { return false }
        return sharingKnown
    }

    /// Why a picture has no "open full size", when the reason is worth a
    /// line: one this house has not looked at (no catalogue id), or a
    /// friend's. Nil otherwise.
    public var cantOpenFullSizeLine: String? {
        guard !item.video else { return nil }
        if item.fromFriend != nil || received != nil { return PhotoDetailsModel.friendCantOpenLine }
        if notCatalogued || (details != nil && details?.id == nil) { return PhotoDetailsModel.uncataloguedCantOpenLine }
        return nil
    }

    public static let uncataloguedCantOpenLine = "Domovoi hasn’t looked at this picture yet, so it can’t be opened here."
    public static let friendCantOpenLine = "This picture came from a friend, so it can’t be opened here. You can save it."


    /// The friends it may go to, when this phone may share at all
    /// (`/shares/available`), else nil: no "Send to a friend".
    public private(set) var sendTo: FhSharesAvailable?

    /// Read whether it was received, and whether this phone may send it on.
    /// A video, or a file the catalogue hasn't got, has neither.
    public func loadSharing() async {
        guard let id = details?.id, !item.video else { return }
        let client = client
        do throws(DomovoiError) {
            received = try await PhotosOrganizeApi(client: client).itemReceived(itemID: id)
            sharingKnown = true
        } catch {
            // Unknown is not "not received": full size stays closed.
            received = nil
        }
        guard received == nil else {
            sendTo = nil
            return
        }
        let available = await FriendHousesApi(client: client).sharesAvailable()
        sendTo = available.canShare ? available : nil
    }

    /// "Make my own copy", only where the server said this phone may
    /// (`can_copy`). What it did, in words.
    public func makeOwnCopy() async -> String {
        guard let id = details?.id, received?.canCopy == true, !busy else { return "" }
        busy = true
        defer { busy = false }
        do throws(DomovoiError) {
            try await PhotosOrganizeApi(client: client).makeOwnCopy(itemID: id)
            return PhotosOrganizeRules.ownCopyDone
        } catch {
            return fhShareProblem("Making your own copy", error)
        }
    }

    /// "Send to a friend": a photo of this house's own (never a received
    /// one), where the server says this phone may share.
    public var offersSend: Bool {
        details?.id != nil && !item.video && received == nil && sendTo?.canShare == true
    }

    /// The albums it is in, read again (after an add).
    public func albumsChanged() {
        guard let id = details?.id else { return }
        let client = client
        Task { @MainActor [weak self] in
            guard let fresh = try? await PhotosOrganizeApi(client: client).itemAlbums(itemID: id) else { return }
            self?.albumsNow = fresh
        }
    }

    /// A folder's file the catalogue hasn't got (404 "not catalogued yet").
    public var notCatalogued: Bool {
        if case .some(.none) = read.data { return true }
        return false
    }

    public var frames: [DetailsFrame] { (details?.frames ?? []) + extraFrames }
    public var lines: [DetailsLine] { (details?.transcript ?? []) + extraLines }
    public var framesMore: Bool { (framesPage ?? details?.framesPage)?.more == true }
    public var linesMore: Bool { (linesPage ?? details?.transcriptPage)?.more == true }

    /// The caption, tags and text to show: never a blank row, and no tags
    /// while understanding is off (the server leaves them out then too).
    public var caption: String? { blankless(details?.mightShow) }
    public var tagsLine: String? {
        guard let d = details, d.understandingOn else { return nil }
        let tags = d.tags.filter { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
        return tags.isEmpty ? nil : tags.joined(separator: ", ")
    }
    public var textLine: String? { blankless(details?.text).map { "Text in it: \($0)" + (details?.textCut == true ? " …" : "") } }

    /// Whether the house has looked at it, or has anything to say about it.
    public var analysed: Bool {
        guard let d = details else { return false }
        let anything = d.mightShow != nil || !d.tags.isEmpty || d.text != nil || !frames.isEmpty
            || !lines.isEmpty || d.summaryText != nil || d.suggestedTitle != nil
        return d.state == "done" || anything
    }

    /// The note when there is nothing worked out yet, as the dashboard says it.
    public var note: (title: String, line: String)? {
        guard let d = details else { return nil }
        if !d.understandingOn {
            return ("Understanding is off", "Domovoi looks at photos and videos only while it is on.")
        }
        if !analysed && (d.state == "failed" || d.state == "skipped") {
            return (d.state == "failed" ? "Couldn’t be analysed" : "Skipped", "Domovoi tries again if the file changes.")
        }
        if !analysed { return ("Not analysed yet", "Domovoi looks at photos and videos at night and when the house is quiet.") }
        return nil
    }

    public static func notLookedAt(video: Bool) -> (title: String, line: String) {
        ("Not looked at yet",
         "Domovoi hasn’t looked at this \(video ? "video" : "photo") yet. With Understand photos "
            + "and videos on, it finds new ones within the hour and looks at them at night and when the house is quiet.")
    }

    /// The facts, label and value, in the dashboard's order.
    public var facts: [(label: String, value: String)] {
        guard let d = details else { return [] }
        var out: [(String, String)] = []
        let library = d.library ?? ""
        let folder = (d.folder?.isEmpty == false) ? "\(library) › \(d.folder!)" : library
        out.append(("File", d.name ?? ""))
        out.append(("Folder", folder))
        out.append(("Size", fmtBytes(d.sizeBytes)))
        if item.video, let len = d.durationS { out.append(("Length", fmtDur(len))) }
        if let taken = d.takenAt {
            out.append((d.dateFrom == "photo" ? "Taken" : "Date",
                        PhotosRules.whenLabel(taken) + (d.dateFrom == "file" ? " (the file’s date)" : "")))
        }
        if d.placesShown, let place = d.place, !place.isEmpty { out.append(("Place", place)) }
        out.append(("State", PhotosRules.stateWords(d.state)
            + (d.state == "running" && d.stage != nil ? " (\(d.stage!))" : "")
            + (PhotosRules.errorWords(d.errorCode).map { " · \($0)" } ?? "")))
        if let at = d.analysedAt { out.append(("Analysed", PhotosRules.whenLabel(at))) }
        if let model = d.visionModel { out.append(("Vision model", model)) }
        return out
    }

    /// The people in it, shown while faces are shown, once looked at (or
    /// when it has faces anyway).
    public var showsPeople: Bool {
        // Faces are hidden (not shown empty) while understanding is off.
        guard let d = details, d.understandingOn, d.facesShown, let faces = d.faces else { return false }
        return analysed || !faces.isEmpty
    }

    /// The "a computer's guess" line, under anything a model wrote.
    public var showsGuessLine: Bool {
        guard let d = details else { return false }
        return caption != nil || frames.contains { blankless($0.mightShow) != nil } || d.summaryText != nil
    }

    public func start() { read.refresh() }
    public func stop() { read.stop() }

    /// Delete it: the Files delete, with the Files rule (admin on the server,
    /// through ``AdminSession/act(_:)``, so a tap after the hour asks for
    /// Face ID). Offered only while this phone holds admin and never on a
    /// shared screen, asked first in the dashboard's words.
    public func delete() async -> (ok: Bool, said: String) {
        let api = AdminDeletesApi(client: client)
        let library = item.libraryID
        let path = item.path
        do {
            let r = try await admin.act { h, srv in
                try await api.deleteFiles(libraryID: library, paths: [path], recursive: false, headers: h, onlyTo: srv)
            }
            return (r.deleted > 0, AdminDeleteWords.filesDeleted(ok: r.deleted, failed: r.failed))
        } catch {
            return (false, AdminDeletesModel.problem("delete", error))
        }
    }

    /// Too big (or of unknown size) to open in memory: the button says Save.
    public var fullSizeTooBig: Bool { PhotosRules.fullSizeTooBig(details?.sizeBytes) }

    /// The original picture's bytes, for "open full size": fetched through
    /// the app, never handed to another app as an address.
    ///
    /// Nothing is fetched for a picture over ``PhotosRules/maxFullSizeBytes``
    /// or of a size the house didn't say (R8-IOS-BACKUP-B-4): those are saved
    /// to a file instead, never loaded into memory.
    public func fullSize() async -> Data? {
        guard canOpenFullSize, !fullSizeTooBig else { return nil }
        let path = FilePath.imageRaw(libraryID: item.libraryID, rel: item.path)
        // The catalogue's size can lie (IOS-FIXES-7): stream to a temporary
        // file under a byte cap enforced while it arrives, never read the
        // body whole. Past the cap the transfer is aborted and this is nil.
        let spool: URL
        do { spool = try FileSaveModel.emptySpool(slot: "photofullsize") } catch { return nil }
        defer { try? FileManager.default.removeItem(at: spool) }
        let into = spool.appendingPathComponent("original", isDirectory: false)
        do {
            let landed = try await client.downloadFile(
                path: path, into: into, trackPairing: false, maxBytes: fullSizeCap)
            return try Data(contentsOf: landed)
        } catch {
            return nil
        }
    }

    /// The most ``fullSize()`` will take off the wire. A var only so a test
    /// can use a small one.
    var fullSizeCap: Int64 = PhotosRules.maxFullSizeBytes

    /// "show more frames" / "show more of what is said".
    public func more(frames: Bool) {
        let page = frames ? (framesPage ?? details?.framesPage) : (linesPage ?? details?.transcriptPage)
        guard let page, page.more, let next = page.next, !busy else { return }
        busy = true
        let client = client
        let path = PhotosRules.morePath(base, frames: frames, from: next)
        Task { @MainActor [weak self] in
            let got = try? await client.get(path, as: MediaDetails.self)
            guard let self else { return }
            self.busy = false
            // A failure leaves the button: a later tap tries again.
            guard let got else { return }
            if frames {
                self.extraFrames += got.frames
                self.framesPage = got.framesPage
            } else {
                self.extraLines += got.transcript
                self.linesPage = got.transcriptPage
            }
        }
    }
}
