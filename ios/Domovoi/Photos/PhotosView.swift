import DomovoiKit
import SwiftUI

/// Photos (1.6.0): the dashboard's Photos page and its People tab on the
/// phone (Android 1ff2f0d7 `PhotosScreen.kt`; ``PhotosModel`` has the routes).
///
/// Photos only (owner, 2026-12-06): no video in any list here and no
/// photos/videos filter; videos, phone clips included, are on the Videos
/// screens, and the empty words point there.
///
/// Tabs, in the owner's order: timeline (every photo by date taken, newest
/// first under month headings, a month jump, "On this day", the search,
/// select mode to add to an album), favorites (never on a shared screen),
/// albums (Domovoi's own hand-picked sets), folders (the folders in
/// Pictures), people (the faces: the Faces page of old, only while the
/// server says "Recognize faces" is on, never for a guest or on a shared
/// screen) and places (only while photo locations are
/// on, never on a shared screen). A photo opens its details (open full size,
/// share, the heart, add to album, more like this, delete for an admin). A
/// person's page still lists their videos: one plays in the Videos player,
/// and its Info opens its details. No upload or phone backup here.
struct PhotosView: View {

    let model: ShellModel

    @State private var photos: PhotosModel?
    /// The player Photos opens a video in: the Videos feed, over a model of
    /// its own that is never started (it saves no position, and its close is
    /// Photos').
    @State private var feedVideos: VideosModel?
    /// The old feed's save, handed to the next (a fresh start must not lose one in flight).
    @State private var keptSaves: SaveToDeviceModel?
    /// The house the models were built at: a save carried to a rebuilt model is dropped if it moved.
    @State private var serverBuiltFor: String?
    /// The device id the models below were built for (``ShellModel/watchedDeviceID``): the id is per
    /// house, and a fresh start gives a new one, so a model built under the old one is dropped.
    @State private var devicesBuiltFor: String?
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
        .task(id: model.watchedDeviceID) {
            // A house switch made while this screen was covered never reached
            // the visible-only watcher below: the models are told now.
            if DeviceIDWatch.houseMoved(builtAt: serverBuiltFor, now: model.inputs.serverURL) {
                photos?.serverChanged()
                feedVideos?.serverChanged()
                feedVideos?.saves.serverChanged()
                posters?.serverChanged()
                serverBuiltFor = model.inputs.serverURL
            }

            if DeviceIDWatch.moved(builtFor: devicesBuiltFor, to: model.deviceID) {
                keptSaves = feedVideos?.saves
                if serverBuiltFor != model.inputs.serverURL { keptSaves?.serverChanged() }
                feedVideos?.stop()
                feedVideos = nil
                devicesBuiltFor = model.deviceID
                serverBuiltFor = model.inputs.serverURL
            }
            if serverBuiltFor == nil { serverBuiltFor = model.inputs.serverURL }
            if photos == nil { photos = PhotosModel(container: model.container) }
            if feedVideos == nil { feedVideos = VideosModel(in: model.container, deviceID: model.deviceID, saves: keptSaves) }
            if posters == nil { posters = VideoPosterStore(in: model.container) }
            photos?.setSharedScreen(shared)
            photos?.start()
        }
        // Some small pictures left (nothing pushes their count): read the
        // progress again every so often, until they are done or paused.
        .task(id: photos?.pollsSmallPictures ?? false) {
            guard photos?.pollsSmallPictures == true else { return }
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(SmallPicturesRules.pollSeconds))
                if Task.isCancelled { break }
                photos?.understanding.refresh()
            }
        }
        .onChange(of: photos?.said) { _, said in
            guard said != nil, let text = photos?.takeSaid() else { return }
            model.showToast(text)
        }
        .onAppear { visible = true }
        .onDisappear {
            visible = false
            // No face crop is kept once Photos is left.
            photos?.thumbs.dropFaces()
            photos?.stop()
        }
        .onChange(of: shared) { _, now in photos?.setSharedScreen(now) }
        .onChange(of: model.inputs.serverURL) { _, _ in
            guard visible else { return }
            serverBuiltFor = model.inputs.serverURL
            photos?.serverChanged()
            feedVideos?.serverChanged()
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
                    PhotoMuted(photos.subtitle)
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
                PhotoEmpty(title: "couldn’t load the household’s photos", line: error)
                HomeLink("try again") { mu.refresh() }
            }
        } else if let data = mu.data {
            if photos.totals.total == 0 {
                let words = PhotosRules.notReady(data, admin: adminSignedIn)
                PhotoEmpty(title: words.title, line: words.line + " (\(PhotosRules.settingsWhere))")
                videosLink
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
        if photos.showsSmallPictures, let small = photos.smallPictures {
            smallPictures(small, photos)
        }
        searchBox(photos)
        if photos.asked.isEmpty {
            PhotoMemoriesStrip(memories: photos.memories, thumbs: photos.thumbs, onOpen: photos.tapped)
            HStack(spacing: 16) {
                monthJump(photos)
                sortMenu(photos)
            }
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
            let searched = !photos.asked.isEmpty
            let words = PhotosRules.emptyGrid(searched: searched)
            PhotoEmpty(title: words.title, line: words.line)
            if !searched { videosLink }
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
    }

    /// Where the videos are: the Videos screen, a tap away.
    private var videosLink: some View {
        HomeLink(PhotosRules.videosLink) { model.navigate(.videos) }
    }

    private func nearEnd(_ item: PhotoItem, _ photos: PhotosModel) {
        let items = photos.timeline.state.items
        guard let at = items.firstIndex(where: { $0.item.key == item.key }) else { return }
        if Paging.nearEnd(totalItems: items.count, lastVisible: at, threshold: Paging.gridThreshold) {
            photos.timeline.loadMore()
        }
    }

    private func searchBox(_ photos: PhotosModel) -> some View {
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
            .accessibilityLabel(Text("search photos"))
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
    }

    /// "Preparing small pictures: 1,200 of 2,000", and why it waits, with
    /// Pause (Resume) for an admin: the server refuses anyone else, so the
    /// button is there only with admin held. The dashboard's words.
    @ViewBuilder
    private func smallPictures(_ small: SmallPictures, _ photos: PhotosModel) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            VStack(alignment: .leading, spacing: 2) {
                PhotoMuted(SmallPicturesRules.line(small))
                PhotoMuted(SmallPicturesRules.reason(small))
            }
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(Text(verbatim: SmallPicturesRules.spoken(small)))
            if adminHeld && !shared {
                Button(SmallPicturesRules.buttonLabel(small)) { photos.toggleSmallPictures() }
                    .buttonStyle(InkOutlineButtonStyle())
                    .frame(minHeight: 44)
                    .disabled(photos.smallBusy)
            }
        }
    }

    /// "Order": newest or oldest first, remembered on this phone. Not while
    /// searching (the best match first).
    @ViewBuilder
    private func sortMenu(_ photos: PhotosModel) -> some View {
        if photos.offersSort {
            HStack(spacing: 6) {
                Text(verbatim: PhotosSort.heading).font(.footnote).foregroundStyle(Color.fgMuted)
                Picker(
                    PhotosSort.spokenLabel,
                    selection: Binding(get: { photos.sort }, set: { photos.pick(sort: $0) })
                ) {
                    ForEach(PhotosSort.allCases, id: \.self) { Text(verbatim: $0.label).tag($0) }
                }
                .pickerStyle(.menu)
                .tint(Color.brandInk)
                .frame(minHeight: 44)
                .accessibilityLabel(Text(verbatim: PhotosSort.spokenLabel))
            }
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

/// One folder in Pictures: its folders, then its photos as the timeline’s tiles.
struct PhotoFolderPage: View {
    let path: String
    let photos: PhotosModel
    let model: ShellModel

    @State private var album: PhotoFolderModel?
    @State private var albumBuiltFor: String?

    var body: some View {
        Group {
            if let album {
                content(album)
            } else {
                ProgressView().frame(maxWidth: .infinity)
            }
        }
        .task(id: model.watchedDeviceID) {
            if DeviceIDWatch.moved(builtFor: albumBuiltFor, to: model.deviceID) {
                // Built under the old id: stopped and built again.
                album?.stop()
                album = nil
                albumBuiltFor = model.deviceID
            }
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
