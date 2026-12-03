import Foundation
import Observation
import Synchronization

/// What the timeline asks for: the search, the kind, and whether the house
/// has anything to list yet. Read from the pager's `@Sendable` fetch.
final class PhotosQueryBox: Sendable {
    private struct Value { var asked = ""; var kind = PhotoKind.all; var ready = false }
    private let value = Mutex(Value())
    var asked: String { value.withLock { $0.asked } }
    var kind: PhotoKind { value.withLock { $0.kind } }
    var ready: Bool { value.withLock { $0.ready } }
    func set(asked: String? = nil, kind: PhotoKind? = nil, ready: Bool? = nil) {
        value.withLock { v in
            if let asked { v.asked = asked }
            if let kind { v.kind = kind }
            if let ready { v.ready = ready }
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
/// the people above it, the thumbnails, and which page is open.
///
/// Three tabs: the **timeline** (every photo and video the house found,
/// newest first under month headings, the dashboard's search and its all /
/// photos / videos filter); **albums** (the folders in Pictures,
/// ``PhotoAlbumModel``); **people** (the faces, ``PhotoPeopleModel``), only
/// while "Recognize faces" is on and never on a shared screen (the
/// dashboard's Faces launcher rule).
@MainActor
@Observable
public final class PhotosModel {

    // MARK: - reads

    public let understanding: ApiRead<MediaUnderstanding>
    /// `GET /api/faces/status`, asked only off a shared screen; nil there or
    /// when it can't be read.
    public let facesStatus: ApiRead<FacesStatus?>
    /// The named people above the timeline while faces are on.
    public let peopleRow: ApiRead<[FacePerson]>
    public let timeline: Pager<MediaHit, String>
    public let thumbs: PhotoThumbStore

    // MARK: - what the screen holds

    public private(set) var tab = "timeline"
    /// The search box, as typed.
    public private(set) var query = ""
    /// The search the timeline shows ("" for none).
    public private(set) var asked = ""
    public private(set) var kind = PhotoKind.all
    /// The album open (its path in Pictures; "" the top).
    public var albumAt = ""
    /// A person's or group's page, opened from the people tab, the row above
    /// the timeline or a photo's details.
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

    public init(container: AppContainer) {
        self.container = container
        let client = container.client
        let box = queryBox
        let sharedBox = sharedBox
        understanding = ApiRead(in: container, eventTypes: PhotosConfig.understandingEvents) {
            try await client.get(PhotosRules.understanding, as: MediaUnderstanding.self)
        }
        facesStatus = ApiRead(in: container, eventTypes: PhotosConfig.understandingEvents) {
            if sharedBox.shared { return nil }
            return try? await client.get(PhotosRules.facesStatus, as: FacesStatus.self)
        }
        peopleRow = ApiRead(in: container, eventTypes: PhotosConfig.understandingEvents) {
            if sharedBox.shared { return [] }
            return (try? await client.get(PhotosRules.peoplePath(more: false), as: FacesOverview.self))?.people ?? []
        }
        timeline = Pager(in: container, pageSize: PhotosConfig.pageSize, keyOf: { $0.key }) { request in
            guard box.ready else { return Page(items: [], total: 0, serverHasMore: false, nextCursor: nil) }
            let base = PhotosRules.searchPath(box.asked, kind: box.kind)
            let body = try await client.raw(method: "GET", path: Paging.path(base, request))
            return try DomovoiClient.decode(body, as: Page<MediaHit>.self)
        }
        thumbs = PhotoThumbStore(in: container)
        understanding.onValue = { [weak self] in self?.understandingLanded() }
    }

    // MARK: - what is drawn

    public var facesOn: Bool { !sharedScreen && facesStatus.data??.enabled == true }

    public var tabs: [String] { PhotosRules.tabs(facesOn: facesOn, shared: sharedScreen) }

    /// The tab drawn: the one picked while it is offered, else the timeline.
    public var shownTab: String { tabs.contains(tab) ? tab : "timeline" }

    public var totals: MuKind { PhotosRules.totals(understanding.data) }

    /// The house has photos or videos to list.
    public var listReady: Bool { understanding.data != nil && totals.total > 0 }

    public var items: [PhotoItem] { timeline.state.items.map(\.item) }

    public var runs: [PhotoMonthRun] { PhotosRules.monthRuns(items, byMonth: asked.isEmpty) }

    public func progressLine(admin: Bool) -> String? { PhotosRules.progressLine(understanding.data, admin: admin) }

    // MARK: - what the screen does

    public func pick(tab name: String) {
        tab = name
        personID = nil
        groupID = nil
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
        timeline.reset()
    }

    public func clearSearch() {
        query = ""
        guard !asked.isEmpty else { return }
        asked = ""
        queryBox.set(asked: "")
        timeline.reset()
    }

    public func pick(kind next: PhotoKind) {
        guard next != kind else { return }
        kind = next
        queryBox.set(kind: next)
        timeline.reset()
    }

    /// A tile's tap: a video plays (from the moment matched), a photo opens
    /// its details.
    public func tapped(_ item: PhotoItem) {
        if item.video { playing = (item, item.atS ?? 0) } else { open = item }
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
        if shared { personID = nil; groupID = nil }
        facesStatus.refresh()
        peopleRow.refresh()
    }

    private func understandingLanded() {
        let ready = listReady
        guard ready != queryBox.ready else { return }
        queryBox.set(ready: ready)
        timeline.reset()
    }

    // MARK: - coming and going

    public func start() {
        if eventSink == nil {
            eventSink = container.onStateEvent { [weak self] event in
                Task { @MainActor in self?.received(event) }
            }
        }
        understanding.refresh()
        facesStatus.refresh()
        peopleRow.refresh()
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
        peopleRow.stop()
        timeline.stop()
    }

    public func received(_ event: StateEvent) {
        understanding.received(event)
        facesStatus.received(event)
        peopleRow.received(event)
        timeline.received(event)
        thumbs.received(event)
    }

    /// The app moved house: nothing held is this house's.
    public func serverChanged() {
        open = nil
        playing = nil
        personID = nil
        groupID = nil
        albumAt = ""
        queryBox.set(ready: false)
        understanding.serverChanged()
        facesStatus.serverChanged()
        peopleRow.serverChanged()
        timeline.serverChanged()
        thumbs.serverChanged()
    }
}
