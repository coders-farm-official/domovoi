import DomovoiKit
import SwiftUI

// ---------------------------------------------------------------------------
// Photos organizing on the iPhone (1.6.0; PhotosOrganize.swift has the routes
// and the words, PhotosOrganizeModels.swift the pages): Favorites, Albums,
// Places, More like this, "On this day", select mode with Add to album /
// Remove from album, and the details' heart. Android's `PhotoOrganize.kt`.
//
// Every control that changes something shows only when the server's flag
// says this phone may: a shared screen or a phone that isn't anyone's gets
// the flags false, and the controls are simply not there (never greyed out).
// Album names are people's words: drawn verbatim.
// ---------------------------------------------------------------------------

// MARK: - shared pieces

/// A grid of photos from a list: tiles (photos only), the empty words, the foot.
struct PhotoHitsGrid: View {
    let pager: Pager<MediaHit, String>
    let photos: PhotosModel
    var selection: PhotoSelection?
    var empty: (title: String, line: String?)?

    var body: some View {
        let state = pager.state
        let items = PhotosRules.photosOnly(state.items)
        if !state.loaded && state.loading { ProgressView().frame(maxWidth: .infinity) }
        if let empty, state.loaded, items.isEmpty, state.error == nil {
            PhotoEmpty(title: empty.title, line: empty.line ?? "")
        }
        LazyVGrid(columns: photoGridColumns, spacing: 4) {
            ForEach(Array(items.enumerated()), id: \.element.key) { index, item in
                let selecting = selection?.selecting == true && item.id != nil
                PhotoTileView(
                    item: item, thumbs: photos.thumbs,
                    onOpen: { tapped in
                        if selecting, let id = tapped.id { selection?.toggle(id) } else { photos.tapped(tapped) }
                    },
                    onInfo: photos.info,
                    selecting: selecting,
                    selected: selecting && selection?.picked(item.id) == true
                )
                .onAppear {
                    if Paging.nearEnd(totalItems: items.count, lastVisible: index, threshold: Paging.gridThreshold) {
                        pager.loadMore()
                    }
                }
            }
        }
        PhotoPagedFoot(state: state) { pager.retry() }
    }
}

/// A row in a list of albums or places: a cover, a name and a line.
struct PhotoCoverRow: View {
    let cover: PhotoCover?
    let title: String
    let line: String
    var icon = "photo.on.rectangle"
    let thumbs: PhotoThumbStore
    let onOpen: () -> Void

    var body: some View {
        Button(action: onOpen) {
            HStack(spacing: 12) {
                ZStack {
                    Color(.secondarySystemBackground)
                    if let cover {
                        PhotoThumbView(libraryID: cover.libraryID, path: cover.path, video: false, thumbs: thumbs)
                    } else {
                        Image(systemName: icon).foregroundStyle(Color.fgMuted)
                    }
                }
                .frame(width: 56, height: 56)
                .clipShape(RoundedRectangle(cornerRadius: 6))
                VStack(alignment: .leading, spacing: 2) {
                    Text(verbatim: title).font(.body).lineLimit(2)
                    Text(verbatim: line).font(.footnote).foregroundStyle(Color.fgMuted)
                }
                Spacer(minLength: 0)
                Image(systemName: "chevron.right").font(.footnote).foregroundStyle(Color.fgMuted)
            }
            .frame(minHeight: 56)
            .contentShape(.rect)
        }
        .buttonStyle(.plain)
        .accessibilityElement(children: .combine)
    }
}

/// A small outlined button for the organize controls.
struct PhotoActionButton: View {
    let label: String
    var systemImage: String?
    var role: ButtonRole?
    var disabled = false
    let action: () -> Void

    var body: some View {
        Button(role: role, action: action) {
            if let systemImage { Label(label, systemImage: systemImage) } else { Text(verbatim: label) }
        }
        .buttonStyle(InkOutlineButtonStyle())
        .frame(minHeight: 44)
        .disabled(disabled)
    }
}

// MARK: - select mode

/// The bar over a grid in select mode: "select", then "add to album" and,
/// inside an album, "remove from album" and "use as cover". Drawn only
/// where the server says this phone may change albums (`canAdd`: the albums
/// answer's can_create; inside an album, its own can_change_items and
/// can_edit).
struct PhotoSelectBar: View {
    let selection: PhotoSelection
    let canAdd: Bool
    var album: PhotoAlbum?
    var busy = false
    var onRemove: () -> Void = {}
    var onCover: () -> Void = {}
    let onAdded: (String) -> Void
    let model: ShellModel

    @State private var adding = false

    private var canRemove: Bool { album?.canChangeItems == true }
    private var canCover: Bool { album?.canEdit == true }

    var body: some View {
        if canAdd || canRemove || canCover {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 8) { controls }
                VStack(alignment: .leading, spacing: 8) { controls }
            }
            .sheet(isPresented: $adding) {
                PhotoAddToAlbumSheet(ids: selection.ids, model: model) { said in
                    adding = false
                    if let said { onAdded(said) }
                }
            }
        }
    }

    @ViewBuilder private var controls: some View {
        if !selection.selecting {
            PhotoActionButton(label: "select", systemImage: "checkmark.circle") { selection.start() }
        } else {
            Text(verbatim: "\(PhotosRules.count(selection.ids.count)) selected").font(.subheadline)
            if canAdd {
                PhotoActionButton(label: "add to album", disabled: selection.ids.isEmpty || busy) { adding = true }
            }
            if canRemove {
                PhotoActionButton(label: "remove from album", disabled: selection.ids.isEmpty || busy, action: onRemove)
            }
            if canCover, selection.ids.count == 1 {
                PhotoActionButton(label: "use as cover", disabled: busy, action: onCover)
            }
            HomeLink("done") { selection.stop() }
        }
    }
}

// MARK: - albums: new, add to

/// Making an album: a name, and who sees it only where this phone may make
/// a private one, with the owner's exact words.
struct PhotoNewAlbumForm: View {
    let canMakePrivate: Bool
    @Binding var name: String
    @Binding var isPrivate: Bool

    var body: some View {
        Section {
            TextField("Album name", text: Binding(
                get: { name },
                set: { name = String($0.prefix(PhotosOrganizeRules.albumNameMax)) }
            ))
            .autocorrectionDisabled()
        }
        if canMakePrivate {
            Section("Who can see it") {
                Picker("Who can see it", selection: $isPrivate) {
                    Text(verbatim: PhotosOrganizeRules.householdAlbumLabel).tag(false)
                    Text(verbatim: PhotosOrganizeRules.privateAlbumLabel).tag(true)
                }
                .pickerStyle(.inline)
                .labelsHidden()
            }
        }
    }
}

/// "New album" from the Albums tab.
struct PhotoNewAlbumSheet: View {
    let albums: PhotoAlbumsModel
    let onMade: (PhotoAlbum) -> Void

    @State private var name = ""
    @State private var isPrivate = false
    @State private var busy = false
    @State private var error: String?
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                PhotoNewAlbumForm(canMakePrivate: albums.albums?.canMakePrivate == true, name: $name, isPrivate: $isPrivate)
                if let error { Text(verbatim: error).font(.footnote).foregroundStyle(Color.errInk) }
            }
            .navigationTitle("New album")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("make album") { make() }
                        .disabled(name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || busy)
                }
            }
        }
    }

    private func make() {
        busy = true
        error = nil
        Task { @MainActor in
            let out = await albums.create(name: name, isPrivate: isPrivate)
            busy = false
            switch out {
            case .success(let made): onMade(made)
            case .failure(let f): error = f.said
            }
        }
    }
}

/// "Add to album": the albums this phone may add to and, where it may make
/// albums, a new one. `onDone` gets what happened in words, or nil when
/// nothing was added.
struct PhotoAddToAlbumSheet: View {
    let ids: [Int64]
    let model: ShellModel
    let onDone: (String?) -> Void

    @State private var adder: PhotoAddToAlbumModel?
    @State private var making = false
    @State private var name = ""
    @State private var isPrivate = false

    var body: some View {
        NavigationStack {
            Group {
                if let adder { content(adder) } else { ProgressView() }
            }
            .navigationTitle(Text(verbatim: adder?.title ?? PhotosOrganizeRules.addTitle(ids.count)))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("close") { onDone(nil) } }
            }
        }
        .task {
            if adder == nil { adder = PhotoAddToAlbumModel(ids: ids, in: model.container) }
            adder?.start()
        }
        .onDisappear { adder?.stop() }
    }

    @ViewBuilder
    private func content(_ adder: PhotoAddToAlbumModel) -> some View {
        Form {
            if adder.read.data == nil, adder.read.error != nil {
                Text("Couldn’t load the albums.").foregroundStyle(Color.fgMuted)
            } else if adder.read.data == nil {
                Text("loading…").foregroundStyle(Color.fgMuted)
            }
            if !adder.albums.isEmpty {
                Section {
                    ForEach(adder.albums) { album in
                        VStack(alignment: .leading, spacing: 4) {
                            Button {
                                Task { @MainActor in
                                    if let said = await adder.add(to: album) { onDone(said) }
                                }
                            } label: {
                                Text(verbatim: PhotosOrganizeRules.albumName(album.name, isPrivate: album.isPrivate)).lineLimit(1)
                            }
                            .disabled(adder.busy)
                            if let note = PhotosOrganizeRules.addToAlbumNote(album) { PhotoMuted(note) }
                        }
                    }
                }
            }
            if adder.canCreate {
                if making {
                    PhotoNewAlbumForm(canMakePrivate: adder.canMakePrivate, name: $name, isPrivate: $isPrivate)
                    Button("make album and add") {
                        Task { @MainActor in
                            if let said = await adder.createAndAdd(name: name, isPrivate: isPrivate) { onDone(said) }
                        }
                    }
                    .disabled(name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || adder.busy)
                } else {
                    Button { making = true } label: { Label("new album", systemImage: "plus") }
                }
            }
            if let error = adder.error { Text(verbatim: error).font(.footnote).foregroundStyle(Color.errInk) }
        }
    }
}

// MARK: - the Albums tab and one album

struct PhotoAlbumsTab: View {
    let photos: PhotosModel
    let model: ShellModel

    @State private var albums: PhotoAlbumsModel?
    @State private var making = false

    var body: some View {
        Group {
            if let albums { content(albums) } else { ProgressView().frame(maxWidth: .infinity) }
        }
        .task {
            if albums == nil { albums = PhotoAlbumsModel(in: model.container) }
            albums?.start()
        }
        .onDisappear { albums?.stop() }
        .onChange(of: photos.albumsVersion) { _, _ in albums?.start() }
        .sheet(isPresented: $making) {
            if let albums {
                PhotoNewAlbumSheet(albums: albums) { made in
                    making = false
                    photos.albumsChanged()
                    photos.openAlbum(made.id)
                }
            }
        }
    }

    @ViewBuilder
    private func content(_ albums: PhotoAlbumsModel) -> some View {
        if let data = albums.albums {
            if data.canCreate {
                PhotoActionButton(label: "new album", systemImage: "plus") { making = true }
            }
            if data.albums.isEmpty {
                PhotoEmpty(title: PhotosOrganizeRules.albumsEmptyTitle, line: PhotosOrganizeRules.albumsEmptyLine)
            }
            ForEach(data.albums) { a in
                PhotoCoverRow(cover: a.cover, title: a.name, line: PhotosOrganizeRules.albumLine(a), thumbs: photos.thumbs) {
                    photos.openAlbum(a.id)
                }
            }
        } else if let error = albums.read.error {
            PhotoEmpty(title: "couldn’t load the albums", line: error)
            HomeLink("try again") { albums.read.refresh() }
        } else {
            ProgressView().frame(maxWidth: .infinity)
        }
    }
}

/// One album: its photos, and what this phone may do with it, each only when
/// its flag says so.
struct PhotoAlbumPageView: View {
    let albumID: Int64
    let photos: PhotosModel
    let model: ShellModel

    @State private var page: PhotoAlbumPageModel?
    @State private var renaming = false
    @State private var newName = ""
    @State private var deleting = false

    var body: some View {
        Group {
            if let page { content(page) } else { ProgressView().frame(maxWidth: .infinity) }
        }
        .task {
            if page == nil { page = PhotoAlbumPageModel(albumID: albumID, in: model.container) }
            page?.start()
        }
        .onDisappear { page?.stop() }
        .onChange(of: page?.busy) { _, _ in
            // An action done (or refused): said, and the lists that show
            // albums read again.
            if let said = page?.takeSaid() {
                model.showToast(said)
                photos.albumsChanged()
            }
            if page?.gone == true {
                photos.albumsChanged()
                photos.closeAlbum()
            }
        }
        .alert("Rename the album", isPresented: $renaming) {
            TextField("Album name", text: $newName)
            Button("rename") {
                page?.rename(String(newName.prefix(PhotosOrganizeRules.albumNameMax)))
            }
            Button("cancel", role: .cancel) {}
        }
        .alert(Text(verbatim: PhotosOrganizeRules.deleteAlbumTitle(page?.album?.name ?? "")), isPresented: $deleting) {
            Button("delete album", role: .destructive) { page?.delete() }
            Button("cancel", role: .cancel) {}
        } message: {
            Text(verbatim: PhotosOrganizeRules.deleteAlbumBody)
        }
    }

    @ViewBuilder
    private func content(_ page: PhotoAlbumPageModel) -> some View {
        if let album = page.album {
            PhotoHeading(album.name, sub: PhotosOrganizeRules.albumWho(album))
            // Photos from friend houses (1.6.0): where they come from, or
            // who they go to. Another house's names, as written.
            if let follows = album.follows { PhotoMuted(PhotosOrganizeRules.followsLine(follows)) }
            if !album.sharedWith.isEmpty { PhotoMuted(PhotosOrganizeRules.sharedWithLine(album.sharedWith)) }
            if album.canEdit {
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 8) { editControls(album) }
                    VStack(alignment: .leading, spacing: 8) { editControls(album) }
                }
            }
            PhotoSelectBar(
                selection: page.selection,
                canAdd: photos.canAddToAlbums,
                album: album,
                busy: page.busy,
                onRemove: { page.removeSelected() },
                onCover: { page.coverSelected() },
                onAdded: { said in
                    model.showToast(said)
                    page.added()
                    photos.albumsChanged()
                },
                model: model
            )
            PhotoHitsGrid(
                pager: page.items, photos: photos, selection: page.selection,
                empty: (PhotosOrganizeRules.albumEmptyTitle, page.emptyLine)
            )
        } else if page.missing {
            PhotoEmpty(title: PhotosOrganizeRules.albumGoneTitle, line: PhotosOrganizeRules.albumGoneLine)
        } else if let error = page.head.error {
            PhotoEmpty(title: "couldn’t load the album", line: error)
            HomeLink("try again") { page.start() }
        } else {
            ProgressView().frame(maxWidth: .infinity)
        }
    }

    @ViewBuilder
    private func editControls(_ album: PhotoAlbum) -> some View {
        PhotoActionButton(label: "rename") {
            newName = album.name
            renaming = true
        }
        if album.isPrivate {
            PhotoActionButton(label: "show to everyone at home", disabled: page?.busy == true) {
                page?.setPrivate(false)
            }
        } else if album.mine {
            PhotoActionButton(label: PhotosOrganizeRules.privateAlbumLabel, disabled: page?.busy == true) {
                page?.setPrivate(true)
            }
        }
        PhotoActionButton(label: "delete album", role: .destructive) { deleting = true }
    }
}

// MARK: - Favorites

/// Favorites: Mine (when this phone is someone's) and "Liked by X" for
/// everyone else who liked something; "pick someone" when this phone is
/// nobody's.
struct PhotoFavoritesTab: View {
    let photos: PhotosModel
    let model: ShellModel

    @State private var favorites: PhotoFavoritesModel?

    var body: some View {
        Group {
            if let favorites { content(favorites) } else { ProgressView().frame(maxWidth: .infinity) }
        }
        .task {
            if favorites == nil { favorites = PhotoFavoritesModel(in: model.container) }
            if let picked = photos.likedBy { favorites?.pick(picked) }
            favorites?.start()
        }
        .onDisappear { favorites?.stop() }
        .onChange(of: photos.albumsVersion) { _, _ in
            favorites?.people.refresh()
            favorites?.items.reload()
        }
    }

    @ViewBuilder
    private func content(_ favorites: PhotoFavoritesModel) -> some View {
        if favorites.people.data == nil, let error = favorites.people.error {
            PhotoEmpty(title: "couldn’t load the favorites", line: error)
            HomeLink("try again") { favorites.people.refresh() }
        } else if favorites.people.data == nil {
            ProgressView().frame(maxWidth: .infinity)
        } else {
            let choices = favorites.choices
            if !choices.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(choices, id: \.id) { choice in
                            PhotoChip(label: choice.label, chosen: favorites.who == choice.id) {
                                favorites.pick(choice.id)
                                photos.likedBy = choice.id
                            }
                        }
                    }
                }
            }
            if favorites.who == nil {
                PhotoEmpty(title: PhotosOrganizeRules.favoritesPickTitle, line: PhotosOrganizeRules.favoritesPickLine)
            } else {
                PhotoHitsGrid(pager: favorites.items, photos: photos, empty: favorites.empty)
            }
        }
    }
}

/// A choice chip: Favorites' whose, the tabs.
struct PhotoChip: View {
    let label: String
    let chosen: Bool
    let onPick: () -> Void

    var body: some View {
        Button(action: onPick) {
            Text(verbatim: label)
                .lineLimit(1)
                .font(.subheadline.weight(chosen ? .semibold : .regular))
                .foregroundStyle(chosen ? Color.primary : Color.fgMuted)
                .padding(.horizontal, 12)
                .frame(minHeight: 36)
                .background(chosen ? Color.brand.opacity(0.18) : Color(.secondarySystemBackground), in: Capsule())
        }
        .buttonStyle(.plain)
        .frame(minHeight: 44)
        .accessibilityAddTraits(chosen ? .isSelected : [])
    }
}

// MARK: - Places

/// Places: "At home", the towns, "No town found".
struct PhotoPlacesTab: View {
    let photos: PhotosModel
    let model: ShellModel

    @State private var places: PhotoPlacesModel?

    var body: some View {
        Group {
            if let places { content(places) } else { ProgressView().frame(maxWidth: .infinity) }
        }
        .task {
            if places == nil { places = PhotoPlacesModel(in: model.container) }
            places?.start()
        }
        .onDisappear { places?.stop() }
    }

    @ViewBuilder
    private func content(_ places: PhotoPlacesModel) -> some View {
        if places.off {
            PhotoEmpty(title: PhotosOrganizeRules.placesOffTitle, line: PhotosOrganizeRules.placesOffLine)
        } else if let data = places.places {
            let home = data.atHome ?? 0
            if home > 0 {
                PhotoCoverRow(cover: nil, title: PhotoPlaceKey.atHome.title, line: PhotosOrganizeRules.photosCount(home),
                              icon: "house", thumbs: photos.thumbs) { photos.openPlace(.atHome) }
            }
            ForEach(data.places, id: \.name) { town in
                PhotoCoverRow(cover: town.cover, title: town.name, line: PhotosOrganizeRules.photosCount(town.count),
                              thumbs: photos.thumbs) { photos.openPlace(.town(town.name)) }
            }
            if data.noTown > 0 {
                PhotoCoverRow(cover: nil, title: PhotoPlaceKey.noTown.title, line: PhotosOrganizeRules.photosCount(data.noTown),
                              icon: "location.slash", thumbs: photos.thumbs) { photos.openPlace(.noTown) }
            }
            if data.isEmpty {
                PhotoEmpty(title: PhotosOrganizeRules.placesEmptyTitle, line: PhotosOrganizeRules.placesEmptyLine)
            }
        } else if let error = places.read.error {
            PhotoEmpty(title: "couldn’t load the places", line: error)
            HomeLink("try again") { places.read.refresh() }
        } else {
            ProgressView().frame(maxWidth: .infinity)
        }
    }
}

struct PhotoPlacePageView: View {
    let key: PhotoPlaceKey
    let photos: PhotosModel
    let model: ShellModel

    @State private var page: PhotoPlacePageModel?

    var body: some View {
        Group {
            if let page {
                PhotoHitsGrid(pager: page.items, photos: photos, empty: (PhotosOrganizeRules.placeEmptyTitle, nil))
            } else {
                ProgressView().frame(maxWidth: .infinity)
            }
        }
        .task {
            if page == nil { page = PhotoPlacePageModel(key: key, in: model.container) }
            page?.start()
        }
        .onDisappear { page?.stop() }
    }
}

// MARK: - More like this

/// More like this: 30 at a time, a "load more" button (never on its own as
/// it scrolls), "That's the 300 closest." when it stops there.
struct PhotoSimilarPageView: View {
    let itemID: Int64
    let photos: PhotosModel
    let model: ShellModel

    @State private var similar: PhotoSimilarModel?

    var body: some View {
        Group {
            if let similar { content(similar) } else { ProgressView().frame(maxWidth: .infinity) }
        }
        .task {
            if similar == nil { similar = PhotoSimilarModel(itemID: itemID, in: model.container) }
            similar?.start()
        }
    }

    @ViewBuilder
    private func content(_ similar: PhotoSimilarModel) -> some View {
        if similar.failedFirst, let error = similar.error {
            PhotoEmpty(title: PhotosOrganizeRules.similarOffTitle, line: error)
        } else {
            if !similar.loaded && similar.loading { ProgressView().frame(maxWidth: .infinity) }
            if similar.empty {
                PhotoEmpty(title: PhotosOrganizeRules.similarEmptyTitle, line: PhotosOrganizeRules.similarEmptyLine)
            }
            let items = PhotosRules.photosOnly(similar.items)
            LazyVGrid(columns: photoGridColumns, spacing: 4) {
                ForEach(items, id: \.key) { item in
                    PhotoTileView(item: item, thumbs: photos.thumbs, onOpen: photos.tapped, onInfo: photos.info)
                }
            }
            if similar.loaded && similar.loading { ProgressView().frame(maxWidth: .infinity) }
            if let error = similar.error, !similar.items.isEmpty {
                Text(verbatim: error).font(.footnote).foregroundStyle(Color.errInk)
            }
            if similar.hasMore && !similar.loading { HomeLink("load more") { similar.loadMore() } }
            if similar.capped { PhotoMuted(PhotosOrganizeRules.similarCapped) }
        }
    }
}

// MARK: - On this day

/// "On this day": a row per earlier year. On the Timeline, "see all" for
/// the rest of a day; on Home (`compact`), six of each and "see in Photos".
/// Draws nothing when there are none.
struct PhotoMemoriesStrip: View {
    let memories: PhotoMemoriesModel
    let thumbs: PhotoThumbStore
    let onOpen: (PhotoItem) -> Void
    var onSeePhotos: (() -> Void)?

    var body: some View {
        let groups = memories.groups
        if !groups.isEmpty {
            VStack(alignment: .leading, spacing: 8) {
                Text(verbatim: PhotosOrganizeRules.memoriesTitle)
                    .font(.headline)
                    .accessibilityAddTraits(.isHeader)
                ForEach(groups, id: \.year) { g in
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(spacing: 8) {
                            Text(verbatim: g.title).font(.subheadline.weight(.semibold)).lineLimit(1)
                            Text(verbatim: PhotosOrganizeRules.photosCount(g.count)).font(.footnote).foregroundStyle(Color.fgMuted)
                            Spacer(minLength: 0)
                            if memories.offersSeeAll(g) { HomeLink("see all") { memories.seeAll(g) } }
                            if let onSeePhotos { HomeLink("see in Photos", action: onSeePhotos) }
                        }
                        ScrollView(.horizontal, showsIndicators: false) {
                            LazyHStack(spacing: 4) {
                                ForEach(memories.items(g), id: \.key) { item in
                                    PhotoTileView(item: item, thumbs: thumbs, onOpen: onOpen, onInfo: onOpen, showsDate: false)
                                        .frame(width: 88, height: 88)
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

// MARK: - the details sheet's part

/// The heart (only where the server says this phone may: `can_like`), who
/// liked it, the albums it is in, "add to album" (`can_organize`) and "more
/// like this" (`similar`, a photo, understanding on).
struct PhotoOrganizeSection: View {
    let details: PhotoDetailsModel
    let photos: PhotosModel
    let model: ShellModel

    @State private var adding = false

    var body: some View {
        if details.offersHeart || details.offersAddToAlbum || details.offersSimilar {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 8) { controls }
                VStack(alignment: .leading, spacing: 8) { controls }
            }
        }
        if let liked = details.likedByLine { PhotoMuted(liked) }
        PhotoFriendSection(details: details, model: model)
        let albums = details.albums
        if !albums.isEmpty {
            VStack(alignment: .leading, spacing: 2) {
                PhotoMuted("In")
                ForEach(albums) { a in
                    HomeLink(PhotosOrganizeRules.albumName(a.name, isPrivate: a.isPrivate)) { photos.openAlbum(a.id) }
                }
            }
        }
        Color.clear.frame(height: 0)
            .sheet(isPresented: $adding) {
                if let id = details.details?.id {
                    PhotoAddToAlbumSheet(ids: [id], model: model) { said in
                        adding = false
                        if let said {
                            model.showToast(said)
                            details.albumsChanged()
                            photos.albumsChanged()
                        }
                    }
                }
            }
    }

    @ViewBuilder private var controls: some View {
        if details.offersHeart {
            let on = details.favorite
            Button {
                Task { @MainActor in
                    if let why = await details.heart() { model.showToast(why) } else { photos.albumsChanged() }
                }
            } label: {
                Label(PhotosOrganizeRules.heartLabel(on), systemImage: on ? "heart.fill" : "heart")
            }
            .buttonStyle(InkOutlineButtonStyle())
            .frame(minHeight: 44)
            .disabled(details.busy)
            .accessibilityAddTraits(on ? .isSelected : [])
        }
        if details.offersAddToAlbum {
            PhotoActionButton(label: "add to album", systemImage: "rectangle.stack.badge.plus") { adding = true }
        }
        if details.offersSimilar, let id = details.details?.id {
            PhotoActionButton(label: "more like this", systemImage: "square.grid.2x2") { photos.openSimilar(id) }
        }
    }
}

// MARK: - photos from friend houses (1.6.0)

/// A received photo's mark ("From The Smiths") and the deliberate "Make my
/// own copy" (only where the server says `can_copy`); on a photo of this
/// house's own, "Send to a friend", only where the server says this phone
/// may share. Never "Send to a friend" on a received photo.
struct PhotoFriendSection: View {
    let details: PhotoDetailsModel
    let model: ShellModel

    @State private var copying = false
    @State private var sending: FhPhotoSendModel?

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            // Always something on screen, so the read below runs (an empty
            // view's `.task` may never start).
            Color.clear.frame(height: 0)
            if let received = details.received {
                PhotoMuted(PhotosOrganizeRules.fromFriend(received.friendName))
                    .accessibilityIdentifier("photos.received")
                if received.canCopy {
                    PhotoActionButton(label: PhotosOrganizeRules.ownCopyLabel, systemImage: "doc.on.doc",
                                      disabled: details.busy) { copying = true }
                    PhotoMuted(PhotosOrganizeRules.ownCopyExplain)
                }
            } else if details.offersSend, let available = details.sendTo, let id = details.details?.id {
                PhotoActionButton(label: PhotosOrganizeRules.sendToFriend, systemImage: "paperplane") {
                    sending = FhPhotoSendModel(
                        itemIds: [id], available: available,
                        api: FriendHousesApi(client: model.container.client),
                        server: model.container.store.serverURL
                    )
                }
            }
        }
        .task(id: details.details?.id) { await details.loadSharing() }
        .alert(Text(verbatim: PhotosOrganizeRules.ownCopyTitle), isPresented: $copying) {
            Button(PhotosOrganizeRules.ownCopyLabel) {
                Task { @MainActor in model.showToast(await details.makeOwnCopy()) }
            }
            Button("cancel", role: .cancel) {}
        } message: {
            Text(verbatim: PhotosOrganizeRules.ownCopyExplain)
        }
        .sheet(item: Binding(get: { sending.map(PhotoSendBox.init) }, set: { if $0 == nil { sending = nil } })) { box in
            PhotoSendSheet(send: box.model) { said in
                sending = nil
                if let said { model.showToast(said) }
            }
        }
    }
}

/// The sheet's item: one send at a time.
struct PhotoSendBox: Identifiable {
    let model: FhPhotoSendModel
    var id: ObjectIdentifier { ObjectIdentifier(model) }
}

/// "Send to a friend": the friend, the size, and what the server says will
/// leave the house; then Send.
struct PhotoSendSheet: View {
    @Bindable var send: FhPhotoSendModel
    let onDone: (String?) -> Void

    var body: some View {
        NavigationStack {
            Form {
                if send.friends.isEmpty {
                    Text(verbatim: PhotosOrganizeRules.noFriendReady)
                } else {
                    Picker(selection: $send.friendId) {
                        ForEach(send.friends) { f in Text(verbatim: f.name).tag(f.id) }
                    } label: {
                        Text(verbatim: PhotosOrganizeRules.friendHouse)
                    }
                    if let note = send.friend?.connectNote {
                        PhotoMuted("\(note) The photos wait until it can connect.")
                    }
                }
                Toggle(isOn: $send.smaller) { Text(verbatim: PhotosOrganizeRules.makeSmaller) }
                if let p = send.preview {
                    Section {
                        Text(verbatim: PhotosOrganizeRules.sendCount(p.count, bytes: send.estimate))
                        if let line = p.whatLeaves { PhotoMuted(line) }
                        ForEach(Array(p.leftOut.enumerated()), id: \.offset) { _, line in PhotoMuted(line) }
                        if let line = p.childrenLine { PhotoMuted(line) }
                        if let line = p.uncheckedLine { PhotoMuted(line) }
                        if let line = p.repass { PhotoMuted(line) }
                        if let notice = p.notice {
                            Toggle(isOn: $send.noticeTicked) { Text(verbatim: notice).font(.footnote) }
                        } else if let line = p.responsible {
                            PhotoMuted(line)
                        }
                    }
                }
                if let problem = send.problem { PhotoMuted(problem) }
            }
            .navigationTitle(Text(verbatim: PhotosOrganizeRules.sendToFriend))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("cancel") { onDone(nil) }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(PhotosOrganizeRules.send) {
                        Task { @MainActor in
                            if let said = await send.send() { onDone(said) }
                        }
                    }
                    .disabled(!send.canSend)
                }
            }
            .task(id: "\(send.friendId)|\(send.smaller)") { await send.refresh() }
        }
    }
}
