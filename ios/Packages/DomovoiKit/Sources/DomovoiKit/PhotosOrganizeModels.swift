import Foundation
import Observation
import Synchronization

// ---------------------------------------------------------------------------
// Photos organizing's pages (1.6.0): Albums and one album, Favorites, Places
// and one place, More like this, "On this day", Add to album and select
// mode. Android's `PhotoOrganize.kt`, behaviour for behaviour. Every control
// that changes something is offered only when the answer's flag says this
// phone may (can_create, can_make_private, can_edit, can_change_items,
// can_like, can_organize); a shared screen or a phone that isn't anyone's
// gets them false and sees no control at all.
// ---------------------------------------------------------------------------

/// The tiles picked in select mode, by catalogue id.
@MainActor
@Observable
public final class PhotoSelection {
    public private(set) var selecting = false
    public private(set) var ids: [Int64] = []

    public init() {}

    public func start() { selecting = true }
    public func stop() { selecting = false; ids = [] }

    public func toggle(_ id: Int64) {
        if let at = ids.firstIndex(of: id) { ids.remove(at: at) } else { ids.append(id) }
    }

    public func picked(_ id: Int64?) -> Bool { id.map { ids.contains($0) } ?? false }
}

/// A page of photos as any `/api/photos` list answers it (`items`,
/// `has_more`, `next_cursor`).
@MainActor
func photoPager(in container: AppContainer, path: @escaping @Sendable () -> String?) -> Pager<MediaHit, String> {
    let client = container.client
    return Pager(in: container, pageSize: PhotosConfig.pageSize, keyOf: { $0.key }) { request in
        guard let base = path() else { return Page(items: [], total: 0, serverHasMore: false, nextCursor: nil) }
        let body = try await client.raw(method: "GET", path: Paging.path(base, request))
        return try DomovoiClient.decode(body, as: Page<MediaHit>.self)
    }
}

// MARK: - Albums

/// The Albums tab: the albums this phone may see, and "new album" where it
/// may make one.
@MainActor
@Observable
public final class PhotoAlbumsModel {
    public let read: ApiRead<PhotoAlbums>
    private let api: PhotosOrganizeApi

    public init(in container: AppContainer) {
        let client = container.client
        api = PhotosOrganizeApi(client: client)
        read = ApiRead(in: container) { try await client.get(PhotosOrganizeRules.albumsPath, as: PhotoAlbums.self) }
    }

    public var albums: PhotoAlbums? { read.data }

    /// A new album: the album, or why not in words. Private only where this
    /// phone may make a private one.
    public func create(name: String, isPrivate: Bool) async -> Result<PhotoAlbum, PhotoFacesRefusal> {
        let wantsPrivate = isPrivate && albums?.canMakePrivate == true
        do throws(DomovoiError) {
            let made = try await api.createAlbum(name: name, isPrivate: wantsPrivate)
            read.refresh()
            return .success(made)
        } catch {
            return .failure(PhotoFacesRefusal(said: PhotosOrganizeRules.failed("Making the album", error)))
        }
    }

    public func start() { read.refresh() }
    public func stop() { read.stop() }
}

/// One album: its photos, and what this phone may do with it (each only when
/// its flag says so): rename, who sees it, delete (can_edit), take photos
/// out and pick the cover in select mode.
@MainActor
@Observable
public final class PhotoAlbumPageModel {
    public let albumID: Int64
    /// The album, or nil: deleted, or not this phone's to see (404).
    public let head: ApiRead<PhotoAlbum?>
    public let items: Pager<MediaHit, String>
    public let selection = PhotoSelection()
    public private(set) var busy = false
    /// What the last action said.
    public private(set) var said: String?
    /// The album was deleted here: the page closes.
    public private(set) var gone = false

    private let api: PhotosOrganizeApi

    public init(albumID: Int64, in container: AppContainer) {
        self.albumID = albumID
        let client = container.client
        api = PhotosOrganizeApi(client: client)
        head = ApiRead(in: container) {
            do throws(DomovoiError) {
                return try await client.get(PhotosOrganizeRules.albumPath(albumID) + "?limit=1", as: PhotoAlbumHead.self).album
            } catch let trouble {
                if trouble.failure?.status == 404 { return nil }
                throw trouble
            }
        }
        items = photoPager(in: container) { PhotosOrganizeRules.albumPath(albumID) }
    }

    public var album: PhotoAlbum? { head.data ?? nil }

    /// Deleted, or someone else's: "no such album".
    public var missing: Bool {
        if case .some(.none) = head.data { return true }
        return false
    }

    public var emptyLine: String? { album?.canChangeItems == true ? PhotosOrganizeRules.albumEmptyCanAdd : nil }

    public func start() {
        head.refresh()
        items.resume()
        if !items.state.loaded { items.reset() }
    }

    public func stop() {
        head.stop()
        items.stop()
    }

    public func takeSaid() -> String? { defer { said = nil }; return said }

    private func act(_ what: String, done: String?, after: @escaping @MainActor () -> Void = {},
                     _ call: @escaping @Sendable (PhotosOrganizeApi) async throws -> String?) {
        guard !busy else { return }
        busy = true
        let api = api
        Task { @MainActor [weak self] in
            let out: Result<String?, any Error>
            do { out = .success(try await call(api)) } catch { out = .failure(error) }
            guard let self else { return }
            self.busy = false
            switch out {
            case .success(let line):
                self.said = line ?? done
                after()
            case .failure(let e):
                self.said = PhotosOrganizeRules.failed(what, e)
            }
        }
    }

    private func reread() {
        head.refresh()
        items.reload()
    }

    public func rename(_ name: String) {
        let id = albumID
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, album?.canEdit == true else { return }
        act("Renaming", done: "renamed", after: { [weak self] in self?.reread() }) { api in
            try await api.change(albumID: id, name: trimmed); return nil
        }
    }

    /// Who sees it: everyone at home, or only its maker.
    public func setPrivate(_ isPrivate: Bool) {
        let id = albumID
        guard album?.canEdit == true else { return }
        act("Changing who sees it", done: isPrivate ? "only you see it now" : "everyone at home sees it now",
            after: { [weak self] in self?.reread() }) { api in
            try await api.change(albumID: id, isPrivate: isPrivate); return nil
        }
    }

    public func delete() {
        let id = albumID
        guard album?.canEdit == true else { return }
        act("Deleting the album", done: "album deleted", after: { [weak self] in self?.gone = true }) { api in
            try await api.delete(albumID: id); return nil
        }
    }

    /// Take the selected photos out of the album.
    public func removeSelected() {
        let id = albumID
        let ids = selection.ids
        guard let name = album?.name, album?.canChangeItems == true, !ids.isEmpty else { return }
        act("Taking them out", done: nil, after: { [weak self] in self?.selection.stop(); self?.reread() }) { api in
            let n = try await api.remove(albumID: id, ids: ids)
            return PhotosOrganizeRules.removedLine(n, name)
        }
    }

    /// The one selected photo becomes the cover.
    public func coverSelected() {
        let id = albumID
        guard album?.canEdit == true, selection.ids.count == 1, let pick = selection.ids.first else { return }
        act("Changing the cover", done: "cover changed", after: { [weak self] in self?.selection.stop(); self?.reread() }) { api in
            try await api.change(albumID: id, coverItemID: pick); return nil
        }
    }

    /// Photos were added from here (select mode's Add to album).
    public func added() {
        selection.stop()
        reread()
    }
}

// MARK: - Add to album

/// "Add to album": the albums this phone may add to and, where it may make
/// albums, a new one.
@MainActor
@Observable
public final class PhotoAddToAlbumModel {
    public let ids: [Int64]
    public let read: ApiRead<PhotoAlbums>
    public private(set) var busy = false
    public private(set) var error: String?

    private let api: PhotosOrganizeApi

    public init(ids: [Int64], in container: AppContainer) {
        self.ids = ids
        let client = container.client
        api = PhotosOrganizeApi(client: client)
        read = ApiRead(in: container) { try await client.get(PhotosOrganizeRules.albumsPath, as: PhotoAlbums.self) }
    }

    public var title: String { PhotosOrganizeRules.addTitle(ids.count) }
    public var albums: [PhotoAlbum] { PhotosOrganizeRules.albumsToAddTo(read.data) }
    public var canCreate: Bool { read.data?.canCreate == true }
    public var canMakePrivate: Bool { read.data?.canMakePrivate == true }

    public func start() { read.refresh() }
    public func stop() { read.stop() }

    /// Add to `album`: what happened in words, or nil (the error is shown).
    public func add(to album: PhotoAlbum) async -> String? {
        guard !busy else { return nil }
        busy = true
        error = nil
        defer { busy = false }
        do throws(DomovoiError) {
            try await api.add(albumID: album.id, ids: ids)
            return PhotosOrganizeRules.addedLine(album.name)
        } catch {
            self.error = PhotosOrganizeRules.failed("Adding to the album", error)
            return nil
        }
    }

    /// Make an album, then add to it.
    public func createAndAdd(name: String, isPrivate: Bool) async -> String? {
        guard !busy else { return nil }
        busy = true
        error = nil
        let made: PhotoAlbum
        do throws(DomovoiError) {
            made = try await api.createAlbum(name: name, isPrivate: isPrivate && canMakePrivate)
        } catch {
            self.error = PhotosOrganizeRules.failed("Making the album", error)
            busy = false
            return nil
        }
        busy = false
        return await add(to: made)
    }
}

// MARK: - Favorites

/// Whose favorites are asked for, readable from a fetch.
final class PhotoWhoBox: Sendable {
    private let value = Mutex<Int64?>(nil)
    var who: Int64? {
        get { value.withLock { $0 } }
        set { value.withLock { $0 = newValue } }
    }
}

/// Favorites: Mine (when this phone is someone's) and "Liked by X" for
/// everyone else who liked something. Never on a shared screen.
@MainActor
@Observable
public final class PhotoFavoritesModel {
    public let people: ApiRead<FavoritePeople>
    public let items: Pager<MediaHit, String>
    public private(set) var picked: Int64?
    private let box = PhotoWhoBox()

    public init(in container: AppContainer) {
        let client = container.client
        people = ApiRead(in: container) { try await client.get(PhotosOrganizeRules.favoritePeoplePath, as: FavoritePeople.self) }
        let box = box
        items = photoPager(in: container) { box.who.map(PhotosOrganizeRules.favoritesPath(personID:)) }
        people.onValue = { [weak self] in self?.whoMoved() }
    }

    public var who: Int64? { PhotosOrganizeRules.favoritesWho(picked: picked, doc: people.data) }
    public var choices: [(id: Int64, label: String)] { people.data.map(PhotosOrganizeRules.favoriteChoices) ?? [] }

    /// What the empty grid says, for whoever is shown.
    public var empty: (title: String, line: String?)? {
        guard let who, let doc = people.data else { return nil }
        if who == doc.me { return (PhotosOrganizeRules.favoritesMineEmptyTitle, PhotosOrganizeRules.favoritesMineEmptyLine) }
        return (PhotosOrganizeRules.favoritesTheirsEmpty(doc.people.first { $0.id == who }?.name), nil)
    }

    public func pick(_ id: Int64) {
        picked = id
        whoMoved()
    }

    /// Whether the list has been asked for whoever ``box`` holds.
    private var asked = false

    /// Read the list again only when whose it is moved (or never asked):
    /// the people's read landing again changes nothing.
    private func whoMoved() {
        let now = who
        guard now != box.who || !asked else { return }
        box.who = now
        asked = true
        // Nobody yet ("pick someone"): no list is drawn, so none is asked
        // for (a read started now would find the pick already made).
        guard now != nil else { return }
        items.reset()
    }

    public func start() {
        people.refresh()
        items.resume()
    }

    public func stop() {
        people.stop()
        items.stop()
    }
}

// MARK: - Places

/// Places: "At home", the towns, "No town found". `read` holds nil while
/// photo locations are off (409).
@MainActor
@Observable
public final class PhotoPlacesModel {
    public let read: ApiRead<PhotoPlaces?>

    public init(in container: AppContainer) {
        let client = container.client
        read = ApiRead(in: container) {
            do throws(DomovoiError) {
                return try await client.get(PhotosOrganizeRules.placesPath, as: PhotoPlaces.self)
            } catch let trouble {
                if trouble.failure?.status == 409 { return nil }
                throw trouble
            }
        }
    }

    public var places: PhotoPlaces? { read.data ?? nil }

    /// Photo locations are off.
    public var off: Bool {
        if case .some(.none) = read.data { return true }
        return false
    }

    public func start() { read.refresh() }
    public func stop() { read.stop() }
}

/// One place's photos.
@MainActor
@Observable
public final class PhotoPlacePageModel {
    public let key: PhotoPlaceKey
    public let items: Pager<MediaHit, String>

    public init(key: PhotoPlaceKey, in container: AppContainer) {
        self.key = key
        let path = PhotosOrganizeRules.placeItemsPath(key)
        items = photoPager(in: container) { path }
    }

    public func start() {
        items.resume()
        if !items.state.loaded { items.reset() }
    }

    public func stop() { items.stop() }
}

// MARK: - More like this

/// More like this: 30 at a time, a "load more" button (never on its own as
/// it scrolls), at most 300 ("That's the 300 closest.").
@MainActor
@Observable
public final class PhotoSimilarModel {
    public let itemID: Int64
    public private(set) var items: [MediaHit] = []
    public private(set) var hasMore = false
    public private(set) var capped = false
    public private(set) var loading = false
    public private(set) var loaded = false
    public private(set) var error: String?

    private var next: String?
    private let client: DomovoiClient

    public init(itemID: Int64, in container: AppContainer) {
        self.itemID = itemID
        client = container.client
    }

    /// The first page failed with nothing shown: More like this isn't on
    /// (409), or couldn't be read; the page says so with the reason.
    public var failedFirst: Bool { items.isEmpty && error != nil }

    public var empty: Bool { loaded && items.isEmpty && error == nil }

    public func start() {
        guard !loaded, !loading else { return }
        load(cursor: nil)
    }

    public func loadMore() {
        guard hasMore, !loading, let next else { return }
        load(cursor: next)
    }

    private func load(cursor: String?) {
        loading = true
        error = nil
        let client = client
        let path = PhotosOrganizeRules.similarPath(itemID, cursor: cursor)
        Task { @MainActor [weak self] in
            let out: Result<SimilarPage, DomovoiError>
            do throws(DomovoiError) { out = .success(try await client.get(path, as: SimilarPage.self)) } catch { out = .failure(error) }
            guard let self else { return }
            self.loading = false
            switch out {
            case .success(let page):
                let seen = Set(self.items.map(\.key))
                self.items += page.items.filter { !seen.contains($0.key) }
                self.hasMore = page.hasMore
                self.capped = page.capped
                self.next = page.nextCursor
                self.loaded = true
            case .failure(let e):
                self.error = failureText("More like this", e)
            }
        }
    }
}

// MARK: - On this day

/// "On this day": photos from this day in earlier years, a row per year.
/// The Timeline shows the twelve the server sends and "see all" for the
/// rest of that day; the Home card (``homeCard``) six of each, only when an
/// admin turned it on (`memories_on_home`), never for a guest or on a
/// shared screen.
@MainActor
@Observable
public final class PhotoMemoriesModel {
    public let read: ApiRead<PhotoMemories?>
    /// `GET /api/photos/settings`, read only for the Home card.
    public let settings: ApiRead<PhotosSettings?>
    public let homeCard: Bool
    /// A year's whole day, after "see all".
    public private(set) var all: [Int: [MediaHit]] = [:]

    private let api: PhotosOrganizeApi
    private let gate = PhotoGateBox()

    public init(in container: AppContainer, homeCard: Bool = false) {
        self.homeCard = homeCard
        let client = container.client
        api = PhotosOrganizeApi(client: client)
        let gate = gate
        settings = ApiRead(in: container) {
            guard gate.open else { return nil }
            return try? await client.get(PhotosOrganizeRules.settingsPath, as: PhotosSettings.self)
        }
        read = ApiRead(in: container) {
            guard gate.open else { return nil }
            return try? await client.get(PhotosOrganizeRules.memoriesPath(year: nil), as: PhotoMemories.self)
        }
        if homeCard { settings.onValue = { [weak self] in self?.settingsLanded() } }
    }

    /// The years to draw: none on Home unless the card is on and this phone
    /// may show it.
    public var groups: [MemoryGroup] {
        if homeCard && !PhotosOrganizeRules.memoriesOnHome(settings.data ?? nil, paired: gate.open, shared: false) { return [] }
        return (read.data ?? nil)?.groups ?? []
    }

    /// The photos a year shows: its whole day after "see all"; six on Home.
    public func items(_ g: MemoryGroup) -> [PhotoItem] {
        let hits = all[g.year] ?? g.items
        let shown = homeCard ? Array(hits.prefix(PhotosOrganizeRules.homeMemoriesShown)) : hits
        return PhotosRules.photosOnly(shown)
    }

    public func offersSeeAll(_ g: MemoryGroup) -> Bool {
        !homeCard && PhotosOrganizeRules.memoryHasMore(g, shown: (all[g.year] ?? g.items).count)
    }

    public func seeAll(_ g: MemoryGroup) {
        let api = api
        let year = g.year
        Task { @MainActor [weak self] in
            // A failure leaves the strip as it is.
            guard let whole = try? await api.memories(year: year) else { return }
            self?.all[year] = whole.items
        }
    }

    /// Start reading. `paired` and `shared` decide the Home card: a guest
    /// (an unpaired phone) and a shared screen ask for nothing.
    public func start(paired: Bool = true, shared: Bool = false) {
        let open = homeCard ? (paired && !shared) : true
        let moved = open != gate.open
        gate.open = open
        if moved { all = [:] }
        if homeCard { settings.refresh() } else { read.refresh() }
    }

    private func settingsLanded() {
        if PhotosOrganizeRules.memoriesOnHome(settings.data ?? nil, paired: gate.open, shared: false) { read.refresh() }
    }

    public func stop() {
        read.stop()
        settings.stop()
    }

    /// The app moved house: a year's whole day was the old house's.
    public func serverChanged() {
        all = [:]
        read.serverChanged()
        settings.serverChanged()
    }
}

/// Whether a read may ask at all, readable from a fetch.
final class PhotoGateBox: Sendable {
    private let value = Mutex(false)
    var open: Bool {
        get { value.withLock { $0 } }
        set { value.withLock { $0 = newValue } }
    }
}
