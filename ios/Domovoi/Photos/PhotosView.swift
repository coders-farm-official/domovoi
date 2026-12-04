import DomovoiKit
import SwiftUI

/// Photos (1.6.0): the dashboard's Photos and Faces pages on the phone
/// (Android 1ff2f0d7 `PhotosScreen.kt`; ``PhotosModel`` has the routes).
///
/// Tabs, in the owner's order: timeline (every photo and video by date
/// taken, newest first under month headings, a month jump, "On this day",
/// the search and the all / photos / videos filter, select mode to add to an
/// album), favorites (never on a shared screen), albums (Domovoi's own
/// hand-picked sets), folders (the folders in Pictures), people (the faces,
/// only while "Recognize faces" and understanding are on, never on a shared
/// screen) and places (only while photo locations are on, never on a shared
/// screen). A photo opens its details (open full size, share, the heart, add
/// to album, more like this, delete for an admin); a video plays in the
/// Videos player from the moment a search matched, and its Info opens its
/// details. No upload or phone backup here.
struct PhotosView: View {

    let model: ShellModel

    @State private var photos: PhotosModel?
    /// The player Photos opens a video in: the Videos feed, over a model of
    /// its own that is never started (it saves no position, and its close is
    /// Photos').
    @State private var feedVideos: VideosModel?
    @State private var posters: VideoPosterStore?
    @State private var visible = false

    private var shared: Bool { model.visibility.sharedScreen }
    private var adminHeld: Bool {
        if case .signedOut = model.admin.state { return false }
        return true
    }
    private var adminSignedIn: Bool {
        if case .signedIn = model.admin.state { return true }
        return false
    }

    var body: some View {
        Group {
            if let photos { content(photos) } else { ProgressView() }
        }
        .task {
            if photos == nil { photos = PhotosModel(container: model.container) }
            if feedVideos == nil { feedVideos = VideosModel(in: model.container, deviceID: model.deviceID) }
            if posters == nil { posters = VideoPosterStore(in: model.container) }
            photos?.setSharedScreen(shared)
            photos?.start()
        }
        .onAppear { visible = true }
        .onDisappear {
            visible = false
            photos?.stop()
        }
        .onChange(of: shared) { _, now in photos?.setSharedScreen(now) }
        .onChange(of: model.inputs.serverURL) { _, _ in
            guard visible else { return }
            photos?.serverChanged()
            posters?.serverChanged()
        }
        .sheet(item: Binding(
            get: { photos?.open.map(PhotoSheetItem.init) },
            set: { if $0 == nil { photos?.open = nil } }
        ), onDismiss: { photos?.detailsClosed() }) { sheet in
            if let photos {
                PhotoDetailsView(item: sheet.item, photos: photos, model: model)
            }
        }
        .fullScreenCover(item: Binding(
            get: { photos?.playing.map { PhotoFeed(item: $0.item, atS: $0.atS) } },
            set: { if $0 == nil { photos?.stopPlaying() } }
        )) { feed in
            if let feedVideos, let posters {
                VideoFeedView(
                    open: feed.open, videos: feedVideos, posters: posters, model: model,
                    savesPositions: false, onClose: { photos?.stopPlaying() }
                )
            }
        }
    }

    @ViewBuilder
    private func content(_ photos: PhotosModel) -> some View {
        let tabs = photos.tabs
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(PhotosRules.title)
                        .font(.title2)
                        .accessibilityAddTraits(.isHeader)
                    PhotoMuted(PhotosRules.subtitle)
                }
                if tabs.count > 1 {
                    // Six tabs at most: a row that scrolls, not a segmented
                    // control squeezed to unreadable at large type.
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 6) {
                            ForEach(tabs, id: \.self) { name in
                                PhotoChip(label: name, chosen: photos.shownTab == name) { photos.pick(tab: name) }
                            }
                        }
                    }
                    .accessibilityElement(children: .contain)
                    .accessibilityLabel(Text("Photos"))
                }
                page(photos)
            }
            .padding(16)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .scrollDismissesKeyboard(.interactively)
    }

    @ViewBuilder
    private func page(_ photos: PhotosModel) -> some View {
        // A person or group opened from a tile's details shows on any tab:
        // the faces pages are reached from there too.
        if let person = photos.personID, photos.facesOn {
            PhotoBackRow(label: "all faces") { photos.closePerson() }
            PhotoPersonPage(personID: person, photos: photos, model: model)
                .id("p\(person)")
        } else if let group = photos.groupID, photos.facesOn {
            PhotoBackRow(label: "all faces") { photos.closeGroup() }
            PhotoGroupPage(groupID: group, photos: photos, model: model)
                .id("g\(group)")
        } else if let like = photos.similarOf, photos.understandingOn {
            // More like this, from a photo's details: hidden with understanding off.
            PhotoBackRow(label: "back") { photos.closeSimilar() }
            PhotoHeading(PhotosOrganizeRules.similarTitle)
            PhotoSimilarPageView(itemID: like, photos: photos, model: model)
                .id("s\(like)")
        } else if let album = photos.albumID {
            // An album, from the Albums tab or a photo's details.
            PhotoBackRow(label: "all albums") { photos.closeAlbum() }
            PhotoAlbumPageView(albumID: album, photos: photos, model: model)
                .id("al\(album)")
        } else {
            switch photos.shownTab {
            case PhotosTab.people.label:
                PhotoPeopleOverview(photos: photos, model: model)
            case PhotosTab.favorites.label:
                PhotoFavoritesTab(photos: photos, model: model)
            case PhotosTab.albums.label:
                PhotoAlbumsTab(photos: photos, model: model)
            case PhotosTab.places.label:
                if let place = photos.place {
                    PhotoBackRow(label: "all places") { photos.closePlace() }
                    PhotoHeading(place.title)
                    PhotoPlacePageView(key: place, photos: photos, model: model)
                        .id("pl\(place.title)")
                } else {
                    PhotoPlacesTab(photos: photos, model: model)
                }
            case PhotosTab.folders.label:
                if let up = PhotosRules.folderUp(photos.folderAt) {
                    PhotoBackRow(label: PhotosRules.folderTitle(up)) { photos.folderAt = up }
                    PhotoHeading(PhotosRules.folderTitle(photos.folderAt))
                }
                PhotoFolderPage(path: photos.folderAt, photos: photos, model: model)
                    .id("f\(photos.folderAt)")
            default:
                timeline(photos)
            }
        }
    }

    // MARK: - the timeline

    @ViewBuilder
    private func timeline(_ photos: PhotosModel) -> some View {
        let mu = photos.understanding
        if mu.data == nil, let error = mu.error {
            // The household's photos are for paired phones (a guest gets 401).
            VStack(alignment: .leading, spacing: 6) {
                PhotoEmpty(title: "couldn’t load the household’s photos and videos", line: error)
                HomeLink("try again") { mu.refresh() }
            }
        } else if let data = mu.data {
            if photos.totals.total == 0 {
                let words = PhotosRules.notReady(data, admin: adminSignedIn)
                PhotoEmpty(title: words.title, line: words.line + " (\(PhotosRules.settingsWhere))")
            } else {
                timelineList(photos)
            }
        } else {
            ProgressView().frame(maxWidth: .infinity)
        }
    }

    @ViewBuilder
    private func timelineList(_ photos: PhotosModel) -> some View {
        if let line = photos.progressLine(admin: adminSignedIn) { PhotoMuted(line) }
        searchBox(photos)
        if photos.facesOn { peopleRow(photos) }
        if photos.asked.isEmpty {
            PhotoMemoriesStrip(memories: photos.memories, thumbs: photos.thumbs, onOpen: photos.tapped)
            monthJump(photos)
        }
        PhotoSelectBar(
            selection: photos.selection,
            canAdd: photos.canAddToAlbums,
            onAdded: { said in
                model.showToast(said)
                photos.selection.stop()
                photos.albumsChanged()
            },
            model: model
        )
        let state = photos.timeline.state
        let items = photos.items
        if state.loaded, items.isEmpty, state.error == nil {
            let words = PhotosRules.emptyGrid(photos.kind, searched: !photos.asked.isEmpty)
            PhotoEmpty(title: words.title, line: words.line)
        }
        let runs = photos.runs
        ForEach(Array(runs.enumerated()), id: \.offset) { _, run in
            if photos.asked.isEmpty {
                Text(verbatim: PhotosRules.monthLabel(run.month))
                    .font(.subheadline.weight(.semibold))
                    .accessibilityAddTraits(.isHeader)
                    .padding(.top, 8)
            }
            LazyVGrid(columns: photoGridColumns, spacing: 4) {
                ForEach(run.items, id: \.key) { item in
                    let selecting = photos.selection.selecting && item.id != nil
                    PhotoTileView(
                        item: item, thumbs: photos.thumbs, onOpen: photos.timelineTapped, onInfo: photos.info,
                        selecting: selecting, selected: selecting && photos.selection.picked(item.id)
                    )
                    .onAppear { nearEnd(item, photos) }
                }
            }
        }
        PhotoPagedFoot(state: state) { photos.timeline.retry() }
        if items.contains(where: { $0.mightShow != nil }) { PhotoMuted(PhotosRules.mightBeWrong) }
    }

    private func nearEnd(_ item: PhotoItem, _ photos: PhotosModel) {
        let items = photos.timeline.state.items
        guard let at = items.firstIndex(where: { $0.item.key == item.key }) else { return }
        if Paging.nearEnd(totalItems: items.count, lastVisible: at, threshold: Paging.gridThreshold) {
            photos.timeline.loadMore()
        }
    }

    private func searchBox(_ photos: PhotosModel) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Image(systemName: "magnifyingglass").foregroundStyle(Color.fgMuted)
                TextField(
                    "search",
                    text: Binding(get: { photos.query }, set: { photos.typed($0) }),
                    prompt: Text(verbatim: PhotosRules.searchHint)
                )
                .submitLabel(.search)
                .onSubmit { photos.search() }
                .autocorrectionDisabled()
                .accessibilityLabel(Text("search photos and videos"))
                if !photos.query.isEmpty || !photos.asked.isEmpty {
                    Button { photos.clearSearch() } label: {
                        Image(systemName: "xmark.circle.fill")
                            .foregroundStyle(Color.fgMuted)
                            .frame(width: 44, height: 44)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(Text("clear"))
                }
            }
            .padding(.horizontal, 10)
            .frame(minHeight: 44)
            .background(Color(.secondarySystemBackground), in: RoundedRectangle(cornerRadius: 8))
            Picker("kind", selection: Binding(get: { photos.kind }, set: { photos.pick(kind: $0) })) {
                ForEach(PhotoKind.allCases, id: \.self) { Text(verbatim: $0.label).tag($0) }
            }
            .pickerStyle(.segmented)
        }
    }

    /// "Jump to": the months that have photos, newest first, and "Newest"
    /// back to the top.
    @ViewBuilder
    private func monthJump(_ photos: PhotosModel) -> some View {
        let months = photos.monthJump
        if !months.isEmpty {
            HStack(spacing: 6) {
                Text("Jump to").font(.footnote).foregroundStyle(Color.fgMuted)
                Menu {
                    Button("Newest") { photos.pick(month: nil) }
                    ForEach(months, id: \.key) { m in
                        Button { photos.pick(month: m.key) } label: { Text(verbatim: PhotosOrganizeRules.monthChoice(m)) }
                    }
                } label: {
                    Text(verbatim: photos.month.map { PhotosRules.monthLabel($0) } ?? "Newest")
                        .font(.subheadline)
                        .foregroundStyle(Color.brandInk)
                        .frame(minHeight: 44)
                }
            }
        }
    }

    /// The named people above the timeline while faces are on.
    @ViewBuilder
    private func peopleRow(_ photos: PhotosModel) -> some View {
        let people = photos.peopleRow.data ?? []
        if !people.isEmpty {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    ForEach(people) { p in
                        Button { photos.openPerson(p.id) } label: {
                            Text(verbatim: p.name)
                                .lineLimit(1)
                                .font(.subheadline)
                                .padding(.horizontal, 12)
                                .frame(minHeight: 36)
                                .background(Color(.secondarySystemBackground), in: Capsule())
                        }
                        .buttonStyle(.plain)
                        .frame(minHeight: 44)
                    }
                }
            }
        }
    }
}

/// The details on screen, as a sheet's identity (an album's file has no
/// catalogue id, so its key is the file's).
struct PhotoSheetItem: Identifiable {
    let item: PhotoItem
    var id: String { item.key }
}

/// A video Photos plays: one video, from a moment.
struct PhotoFeed: Identifiable {
    let item: PhotoItem
    let atS: Double
    var id: String { "\(item.key)@\(atS)" }

    var open: OpenVideoFeed {
        OpenVideoFeed(
            from: .recent,
            videos: [VideoRow(libraryID: item.libraryID, rel: item.path, name: item.name)],
            start: 0,
            resumeSec: Int64(max(0, atS.isFinite ? atS : 0))
        )
    }
}

// MARK: - Albums

/// One album: its folders, then its photos and videos as the timeline's tiles.
struct PhotoFolderPage: View {
    let path: String
    let photos: PhotosModel
    let model: ShellModel

    @State private var album: PhotoFolderModel?

    var body: some View {
        Group {
            if let album {
                content(album)
            } else {
                ProgressView().frame(maxWidth: .infinity)
            }
        }
        .task {
            if album == nil { album = PhotoFolderModel(path: path, deviceID: model.deviceID, in: model.container) }
            album?.start()
        }
        .onDisappear { album?.stop() }
    }

    @ViewBuilder
    private func content(_ album: PhotoFolderModel) -> some View {
        let state = album.entries.state
        if !state.loaded && state.loading { ProgressView().frame(maxWidth: .infinity) }
        ForEach(album.folders, id: \.rel) { f in
            Button { photos.folderAt = f.rel } label: {
                HStack(spacing: 12) {
                    Image(systemName: "rectangle.stack").foregroundStyle(Color.brandInk)
                    Text(verbatim: f.name).lineLimit(1)
                    Spacer(minLength: 0)
                    Image(systemName: "chevron.right").foregroundStyle(Color.fgMuted).font(.footnote)
                }
                .frame(minHeight: 44)
                .contentShape(.rect)
            }
            .buttonStyle(.plain)
        }
        let files = album.files
        LazyVGrid(columns: photoGridColumns, spacing: 4) {
            ForEach(Array(files.enumerated()), id: \.element.key) { index, item in
                PhotoTileView(item: item, thumbs: photos.thumbs, onOpen: photos.tapped, onInfo: photos.info)
                    .onAppear {
                        if Paging.nearEnd(totalItems: files.count, lastVisible: index, threshold: Paging.gridThreshold) {
                            album.entries.loadMore()
                        }
                    }
            }
        }
        if let empty = album.empty { PhotoEmpty(title: empty.title, line: empty.line) }
        // A page of other files (documents in Pictures) draws no tile to
        // reach the end with: the next page is a tap away.
        if state.hasMore && !state.loading && state.error == nil {
            HomeLink("load more") { album.entries.loadMore() }
        }
        PhotoPagedFoot(state: state) { album.entries.retry() }
    }
}
