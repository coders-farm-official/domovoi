import Foundation
import Observation
import Synchronization

/// What the timeline asks for: the search, and whether the house has any
/// photo to list yet. Read from the pager's `@Sendable` fetch.
final class PhotosQueryBox: Sendable {
    private struct Value {
        var asked = ""; var ready = false; var month: PhotoMonth?; var sort = PhotosSort.newest
        /// The house takes `sort` (``PhotosModel/sortSupport``): until it does,
        /// no order is asked for and the list is newest first.
        var sortSupported = false
        /// An oldest-first phone is waiting to learn whether the house takes
        /// `sort`: the Timeline is not read in the meantime, so it is never
        /// read newest first first.
        var sortWaiting = false
    }
    private let value = Mutex(Value())
    var asked: String { value.withLock { $0.asked } }
    var ready: Bool { value.withLock { $0.ready } }
    /// The pager may read now.
    var fetchable: Bool { value.withLock { $0.ready && !($0.asked.isEmpty && $0.sortWaiting) } }
    func set(sortSupported: Bool, waiting: Bool) {
        value.withLock { $0.sortSupported = sortSupported; $0.sortWaiting = waiting }
    }
    func set(sortWaiting: Bool) { value.withLock { $0.sortWaiting = sortWaiting } }
    var month: PhotoMonth? { value.withLock { $0.month } }
    func set(asked: String? = nil, ready: Bool? = nil) {
        value.withLock { v in
            if let asked { v.asked = asked }
            if let ready { v.ready = ready }
        }
    }
    func set(month: PhotoMonth?) { value.withLock { $0.month = month } }
    func set(sort: PhotosSort) { value.withLock { $0.sort = sort } }

    /// The Timeline by date taken (`/api/photos/timeline`, from a month when
    /// one was picked, oldest first when that order is chosen); a search by what matched best (`/api/media/search`,
    /// photos only). Neither has a photos/videos choice.
    var path: String {
        value.withLock { v in
            v.asked.isEmpty
                ? PhotosOrganizeRules.timelinePath(month: v.month, sort: v.sortSupported ? v.sort : .newest)
                : PhotosRules.searchPath(v.asked)
        }
    }
}

/// Whether this phone is a shared screen, readable from a fetch.
final class PhotosSharedBox: Sendable {
    private let value = Mutex(false)
    var shared: Bool {
        get { value.withLock { $0 } }
        set { value.withLock { $0 = newValue } }
    }
}

/// The Photos screen (1.6.0, Android 1ff2f0d7 `PhotosScreen.kt`): the
/// switches and progress, whether faces are on, the timeline and its search,
/// the thumbnails, and which page is open.
///
/// Photos only (owner, 2026-12-06): no video in any of these lists, and no
/// photos/videos filter; videos, phone clips included, are on the Videos
/// screens. A video a list sends anyway is left off.
///
/// Tabs, in the owner's order (``PhotosTab``): the **timeline** (every photo
/// by date taken, newest first under month headings, a month jump, "On this
/// day" above it, the dashboard's search, and select mode to add to an
/// album); **favorites** (Mine,
/// or "Liked by X"; never on a shared screen); **albums** (Domovoi's own
/// hand-picked albums, ``PhotoAlbumsModel``); **folders** (the folders in
/// Pictures, ``PhotoFolderModel``); **people** (the faces,
/// ``PhotoPeopleModel``; the Faces page of old, now a tab here), only while
/// the server says "Recognize faces" is on (a refusal or no answer: hidden),
/// never for a guest and never on a shared screen (the web's rule; it no
/// longer also needs understanding on);
/// **places** (by town), only while photo
/// locations are on and never on a shared screen.
@MainActor
@Observable
public final class PhotosModel {

    // MARK: - reads

    public let understanding: ApiRead<MediaUnderstanding>
    /// `GET /api/faces/status`, asked only off a shared screen; nil there or
    /// when it can't be read.
    public let facesStatus: ApiRead<FacesStatus?>
    public let timeline: Pager<MediaHit, String>
    public let thumbs: PhotoThumbStore
    /// The month jump: the months that have photos.
    public let months: ApiRead<[PhotoMonthCount]>
    /// "On this day", above the Timeline.
    public let memories: PhotoMemoriesModel
    /// The albums answer's flags: whether this phone may make albums (select
    /// mode's "add to album" on the Timeline).
    public let albumFlags: ApiRead<PhotoAlbums?>
    /// Select mode on the Timeline.
    public let selection = PhotoSelection()

    // MARK: - what the screen holds

    public private(set) var tab = "timeline"
    /// The search box, as typed.
    public private(set) var query = ""
    /// The search the timeline shows ("" for none).
    public private(set) var asked = ""
    /// The month the Timeline starts at (the month jump), nil for the newest.
    public private(set) var month: PhotoMonth?
    /// The Timeline's order, as this phone remembers it (``PhotosSortStore``).
    /// What is asked of a house is this only while it takes an order
    /// (``sortSupport``).
    public private(set) var sort = PhotosSort.newest
    /// Whether this house takes `sort` on the Timeline: 1.5.0 to 1.6.1 do not
    /// (they ignore it and answer newest first), and report nothing that says
    /// so. Asked once per house (``PhotosOrganizeRules/sortProbePath``).
    public private(set) var sortSupport = PhotosSortSupport.unknown
    private var sortProbing = false
    private var sortEpoch = 0
    /// The album open (from Albums, or a photo's details).
    public private(set) var albumID: Int64?
    /// The place open, on the Places tab.
    public private(set) var place: PhotoPlaceKey?
    /// More like this, for this photo.
    public private(set) var similarOf: Int64?
    /// Whose favorites, as picked (nil: this phone's person).
    public var likedBy: Int64?
    /// Moves on every album change, so the pages that show albums read again.
    public private(set) var albumsVersion = 0
    /// The folder open (its path in Pictures; "" the top).
    public var folderAt = ""
    /// A person's or group's page, opened from the People tab or a photo's
    /// details.
    public private(set) var personID: Int64?
    public private(set) var groupID: Int64?
    /// The details on screen.
    public var open: PhotoItem?
    /// The video playing, and from when.
    public private(set) var playing: (item: PhotoItem, atS: Double)?

    /// Whether this phone is a shared screen (the view hands it in).
    public private(set) var sharedScreen = false

    public let container: AppContainer
    private let queryBox = PhotosQueryBox()
    private let sharedBox = PhotosSharedBox()
    private var eventSink: Int?

    private let sortStore: PhotosSortStore

    public init(container: AppContainer,
                sortPlace: any SavedState = UserDefaultsSavedState(key: PhotosSort.storageKey)) {
        self.container = container
        let store = PhotosSortStore(place: sortPlace)
        sortStore = store
        let client = container.client
        let box = queryBox
        let sharedBox = sharedBox
        understanding = ApiRead(in: container, eventTypes: PhotosConfig.understandingEvents) {
            try await client.get(PhotosRules.understanding, as: MediaUnderstanding.self)
        }
        facesStatus = ApiRead(in: container, eventTypes: PhotosConfig.understandingEvents) {
            // A shared screen never asks; a refusal (a guest's 401) or no
            // answer is nil, and nil hides People.
            if sharedBox.shared { return nil }
            return try? await client.get(PhotosRules.facesStatus, as: FacesStatus.self)
        }
        timeline = Pager(in: container, pageSize: PhotosConfig.pageSize, keyOf: { $0.key }) { request in
            guard box.fetchable else { return Page(items: [], total: 0, serverHasMore: false, nextCursor: nil) }
            let body = try await client.raw(method: "GET", path: Paging.path(box.path, request))
            return try DomovoiClient.decode(body, as: Page<MediaHit>.self)
        }
        thumbs = PhotoThumbStore(in: container)
        months = ApiRead(in: container) {
            (try? await client.get(PhotosOrganizeRules.monthsPath, as: PhotoMonthsAnswer.self))?.months ?? []
        }
        memories = PhotoMemoriesModel(in: container)
        albumFlags = ApiRead(in: container) { try? await client.get(PhotosOrganizeRules.albumsPath, as: PhotoAlbums.self) }
        understanding.onValue = { [weak self] in self?.understandingLanded() }
        sort = store.sort
        box.set(sort: store.sort)
        // Who is asking, an admin grant or the house changed: no face crop
        // of the last asker stays (a hidden group's go when admin goes).
        container.personScope.observe(self, on: .device) { model in model.thumbs.dropFaces() }
    }

    // MARK: - what is drawn

    /// Understand photos and videos is on: tags, faces and More like this
    /// show only then (hidden, not disabled, while it is off).
    public var understandingOn: Bool { understanding.data?.settings.enabled == true }

    /// Photo locations are on: the Places tab shows only then.
    public var placesOn: Bool { understanding.data?.settings.places == true }

    public var facesOn: Bool {
        PhotosOrganizeRules.facesShown(facesEnabled: facesStatus.data??.enabled, shared: sharedScreen)
    }

    public var tabs: [String] { PhotosRules.tabs(facesOn: facesOn, shared: sharedScreen, placesOn: placesOn) }

    /// Select mode's "add to album" on the Timeline: where this phone may
    /// make albums (a linked phone or an admin; never a shared screen).
    public var canAddToAlbums: Bool { (albumFlags.data ?? nil)?.canCreate == true }

    /// The month jump is offered: not while searching, and with two months or more.
    public var monthJump: [PhotoMonthCount] {
        guard asked.isEmpty, let all = months.data, all.count >= 2 else { return [] }
        return all
    }

    /// The tab drawn: the one picked while it is offered, else the timeline.
    public var shownTab: String { tabs.contains(tab) ? tab : "timeline" }

    public var totals: MuKind { PhotosRules.totals(understanding.data) }

    /// The house has photos to list.
    public var listReady: Bool { understanding.data != nil && totals.total > 0 }

    /// The subtitle: the People tab's own, else Photos'.
    public var subtitle: String { shownTab == PhotosTab.people.label ? PhotosRules.peopleSubtitle : PhotosRules.subtitle }

    /// The Timeline's tiles: photos only (a video sent anyway is left off).
    public var items: [PhotoItem] { PhotosRules.photosOnly(timeline.state.items) }

    public var runs: [PhotoMonthRun] { PhotosRules.monthRuns(items, byMonth: asked.isEmpty) }

    public func progressLine(admin: Bool) -> String? { PhotosRules.progressLine(understanding.data, admin: admin) }

    // MARK: - what the screen does

    public func pick(tab name: String) {
        tab = name
        personID = nil
        groupID = nil
        albumID = nil
        place = nil
        similarOf = nil
        selection.stop()
    }

    /// The month jump: start the Timeline at `next` (nil: the newest).
    public func pick(month next: PhotoMonth?) {
        guard next != month else { return }
        month = next
        queryBox.set(month: next)
        timeline.reset()
    }

    /// "Order": newest or oldest first. Remembered on this phone, and the
    /// Timeline starts again from page one in that order. A search stays best
    /// match first, and the control is not offered while searching.
    public func pick(sort next: PhotosSort) {
        // No order is picked at a house that has only one.
        guard sortSupport == .supported, next != sort else { return }
        sort = next
        sortStore.sort = next
        queryBox.set(sort: next)
        timeline.reset()
    }

    /// The order control is offered on the Timeline, not on a search, and
    /// only where the house takes an order: at an older one it would say
    /// "Oldest first" over a newest-first list.
    public var offersSort: Bool { asked.isEmpty && sortSupport == .supported }

    /// What the Timeline is read in, which is what the list is.
    public var appliedSort: PhotosSort { sortSupport == .supported ? sort : .newest }

    /// Learn whether this house takes an order, once. An answer that settles
    /// nothing leaves it unknown (newest first, no control), asked again next
    /// time Photos is opened.
    func settleSort() {
        guard sortSupport == .unknown, !sortProbing else { return }
        // A house with a list has said whether it takes `sort`; no probe.
        if let listed = container.houseFeatures.has(HouseFeatures.timelineSort) {
            sortSupport = listed ? .supported : .absent
            queryBox.set(sortSupported: listed, waiting: false)
            return
        }
        sortProbing = true
        let waits = sort == .oldest
        queryBox.set(sortSupported: false, waiting: waits)
        let client = container.client
        let asked = sortEpoch
        Task { @MainActor [weak self] in
            let said: PhotosSortSupport
            do {
                _ = try await client.raw(method: "GET", path: PhotosOrganizeRules.sortProbePath, trackPairing: false, timeout: 8)
                said = PhotosOrganizeRules.sortSupport(afterStatus: 200)
            } catch {
                said = PhotosOrganizeRules.sortSupport(afterStatus: (error as? DomovoiError)?.failure?.status)
            }
            guard let self, self.sortEpoch == asked else { return }
            self.sortProbing = false
            self.sortSupport = said
            self.queryBox.set(sortSupported: said == .supported, waiting: false)
            // An oldest-first phone's first page waited for this.
            if waits { self.timeline.reset() }
        }
    }

    // MARK: small pictures

    /// "Preparing small pictures", read from the progress answer.
    public var smallPictures: SmallPictures? { understanding.data?.smallPictures }

    /// The line is shown while some are left (and while paused: that is
    /// where Resume is).
    public var showsSmallPictures: Bool { SmallPicturesRules.shown(smallPictures) }

    /// Read again on a timer while some are left.
    public var pollsSmallPictures: Bool { SmallPicturesRules.shouldPoll(smallPictures) }

    /// Pause or resume making them ahead: an admin's (the server refuses
    /// anyone else, and the control is offered only with admin held). Said
    /// only once the server answered; a refusal says why instead.
    public func toggleSmallPictures() {
        guard let small = smallPictures, !smallBusy else { return }
        smallBusy = true
        let caller = PhotoFacesCaller(container: container)
        let body = SmallPicturesRules.body(pause: !small.paused)
        Task { @MainActor [weak self] in
            let out = await caller.post(SmallPicturesRules.path, body: body, as: .admin)
            guard let self else { return }
            self.smallBusy = false
            switch out {
            case .success: self.said = SmallPicturesRules.done(from: small)
            case .failure(let refusal): self.said = refusal.said
            }
            self.understanding.refresh()
        }
    }

    public private(set) var smallBusy = false
    /// A line for the shell's toast.
    public private(set) var said: String?
    public func takeSaid() -> String? { defer { said = nil }; return said }

    public func openAlbum(_ id: Int64) {
        open = nil
        similarOf = nil
        albumID = id
    }

    public func closeAlbum() { albumID = nil }

    public func openPlace(_ key: PhotoPlaceKey) { place = key }
    public func closePlace() { place = nil }

    /// More like this for `id`, from its details: hidden while understanding is off.
    public func openSimilar(_ id: Int64) {
        guard understandingOn else { return }
        open = nil
        albumID = nil
        similarOf = id
    }

    public func closeSimilar() { similarOf = nil }

    /// A heart or an album changed: the pages that show them read again.
    public func albumsChanged() {
        albumsVersion += 1
        albumFlags.refresh()
    }

    public func typed(_ text: String) {
        query = String(text.prefix(PhotosConfig.queryMax))
    }

    /// The search key: the box's words become the timeline's search.
    public func search() {
        let words = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard words != asked else { return }
        asked = words
        queryBox.set(asked: words)
        selection.stop()
        timeline.reset()
    }

    public func clearSearch() {
        query = ""
        guard !asked.isEmpty else { return }
        asked = ""
        queryBox.set(asked: "")
        timeline.reset()
    }

    /// A tile's tap: a video plays (from the moment matched), a photo opens
    /// its details.
    public func tapped(_ item: PhotoItem) {
        if item.video { playing = (item, item.atS ?? 0) } else { open = item }
    }

    /// A Timeline tile's tap: in select mode it picks the tile (a photo
    /// with a catalogue id), else ``tapped(_:)``.
    public func timelineTapped(_ item: PhotoItem) {
        if selection.selecting, let id = item.id { selection.toggle(id) } else { tapped(item) }
    }

    /// A tile's Info: its details.
    public func info(_ item: PhotoItem) { open = item }

    /// Play `item` from `at`. From the details, the player comes up once the
    /// details have gone (``detailsClosed()``): one presentation at a time.
    public func play(_ item: PhotoItem, at: Double) {
        if open != nil {
            pendingPlay = (item, at)
            open = nil
        } else {
            playing = (item, at)
        }
    }

    /// The details sheet has gone: a play asked for from it starts now.
    public func detailsClosed() {
        guard let next = pendingPlay else { return }
        pendingPlay = nil
        playing = next
    }

    private var pendingPlay: (item: PhotoItem, atS: Double)?

    public func stopPlaying() { playing = nil }

    public func openPerson(_ id: Int64) {
        open = nil
        groupID = nil
        personID = id
    }

    public func openGroup(_ id: Int64) {
        open = nil
        personID = nil
        groupID = id
    }

    public func closePerson() { personID = nil }
    public func closeGroup() { groupID = nil }

    /// A delete from the details: the tile goes at once.
    public func deleted(_ item: PhotoItem) {
        open = nil
        timeline.remove(item.id.map { "\($0)" } ?? "\(item.libraryID)/\(item.path)")
    }

    /// Whether this phone is a shared screen: faces are neither asked for nor
    /// shown on one.
    public func setSharedScreen(_ shared: Bool) {
        guard shared != sharedScreen else { return }
        sharedScreen = shared
        sharedBox.shared = shared
        if shared { personID = nil; groupID = nil; place = nil; selection.stop() }
        facesStatus.refresh()
    }

    private func understandingLanded() {
        let ready = listReady
        guard ready != queryBox.ready else { return }
        queryBox.set(ready: ready)
        timeline.reset()
    }

    // MARK: - coming and going

    public func start() {
        thumbs.beginVisit()
        thumbs.settleFaceCrops()
        settleSort()
        if eventSink == nil {
            eventSink = container.onStateEvent { [weak self] event in
                Task { @MainActor in self?.received(event) }
            }
        }
        understanding.refresh()
        facesStatus.refresh()
        months.refresh()
        memories.start()
        albumFlags.refresh()
        timeline.resume()
        if !timeline.state.loaded { timeline.reset() }
    }

    public func stop() {
        if let eventSink {
            container.removeStateEventSink(eventSink)
            self.eventSink = nil
        }
        understanding.stop()
        facesStatus.stop()
        months.stop()
        memories.stop()
        albumFlags.stop()
        timeline.stop()
    }

    public func received(_ event: StateEvent) {
        understanding.received(event)
        facesStatus.received(event)
        timeline.received(event)
        thumbs.received(event)
    }

    /// The app moved house: nothing held is this house's.
    public func serverChanged() {
        open = nil
        playing = nil
        personID = nil
        groupID = nil
        folderAt = ""
        albumID = nil
        place = nil
        similarOf = nil
        likedBy = nil
        month = nil
        selection.stop()
        queryBox.set(month: nil)
        queryBox.set(ready: false)
        // The next house may take an order or not.
        sortEpoch += 1
        sortProbing = false
        sortSupport = .unknown
        queryBox.set(sortSupported: false, waiting: false)
        understanding.serverChanged()
        facesStatus.serverChanged()
        months.serverChanged()
        albumFlags.serverChanged()
        memories.serverChanged()
        timeline.serverChanged()
        thumbs.serverChanged()
        // This house, asked afresh (the Photos screen is still on show).
        thumbs.settleFaceCrops()
        settleSort()
    }
}
