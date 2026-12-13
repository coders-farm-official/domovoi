import DomovoiKit
import SwiftUI
import UIKit

/// The full details of one photo or video (`PhotosDetails`, Android
/// 1ff2f0d7 `PhotoDetails.kt`): the picture, play / open full size / share /
/// delete, the file (name, folder, size, date, place), what the house worked
/// out (state, when, which vision model; the caption, tags, text, people)
/// and, for a video, its frames, what is said and its summary, each moment a
/// button that plays from there.
///
/// Open full size and share fetch the file through the app (the household
/// token in a header): the server's address is never handed to another app.
/// Deleting is the Files delete with the Files rule: offered only while this
/// phone holds admin and never on a shared screen, asked first in the
/// dashboard's words. Every caption, tag, text and transcript is a model's
/// or OCR's untrusted words: drawn verbatim.
struct PhotoDetailsView: View {
    let item: PhotoItem
    let photos: PhotosModel
    let model: ShellModel

    @State private var details: PhotoDetailsModel?
    @State private var saves: SaveToDeviceModel?
    @State private var askDelete = false
    @State private var deleting = false
    @State private var fullSize: Data?
    @State private var fullSizeLoading = false
    @State private var fullSizeOpen = false
    @Environment(\.dismiss) private var dismiss

    private var shared: Bool { model.visibility.sharedScreen }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 10) {
                    PhotoThumbView(libraryID: item.libraryID, path: item.path, video: item.video, size: "xl", fit: true, thumbs: photos.thumbs)
                        .frame(maxWidth: .infinity, minHeight: 200, maxHeight: 420)
                        .clipShape(RoundedRectangle(cornerRadius: 8))
                    actions
                    if let mark = item.friendMark { PhotoMuted(mark).accessibilityIdentifier("photos.received") }
                    if let why = details?.cantOpenFullSizeLine { PhotoMuted(why) }
                    if let line = PhotosRules.deleteLine(model.admin.state, sharedScreen: shared) { PhotoMuted(line) }
                    if let details { worked(details) }
                }
                .padding(16)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .navigationTitle(Text(verbatim: item.name))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("close") { dismiss() }
                }
            }
        }
        .task {
            if details == nil { details = PhotoDetailsModel(item: item, in: model.container) }
            if saves == nil { saves = SaveToDeviceModel(in: model.container) }
            details?.start()
        }
        .onDisappear { details?.stop() }
        .onChange(of: saves?.state) { _, state in
            if case .failed(let why)? = state {
                model.showToast(why)
                saves?.taken()
            }
        }
        .sheet(item: Binding(
            get: { if case .ready(let url, let name)? = saves?.state { return VideosSavedFile(url: url, name: name) } else { return nil } },
            set: { if $0 == nil { saves?.taken() } }
        )) { file in
            FileShareSheet(url: file.url)
        }
        .fullScreenCover(isPresented: $fullSizeOpen) {
            PhotoFullSizeView(name: item.name, data: fullSize) { fullSizeOpen = false }
        }
        .alert(Text(verbatim: AdminDeleteWords.filesTitle(1)), isPresented: $askDelete) {
            Button(AdminDeleteWords.filesConfirmLabel(folder: false), role: .destructive) { deleteNow() }
            Button(AdminDeleteWords.cancel, role: .cancel) {}
        } message: {
            Text(verbatim: AdminDeleteWords.filesBody(folders: 0, paths: [item.path]))
        }
    }

    // MARK: - what can be done with it

    private var actions: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 8) { buttons }
            VStack(alignment: .leading, spacing: 8) { buttons }
        }
    }

    @ViewBuilder private var buttons: some View {
        if item.video {
            Button { photos.play(item, at: 0) } label: { Label("play", systemImage: "play.fill") }
                .buttonStyle(BrandFillButtonStyle())
                .frame(minHeight: 44)
        } else if details?.canOpenFullSize == true {
            // Only a picture this house knows is its own is decoded here; a
            // friend's is saved or shared, never opened by this app. Over the
            // in-memory limit (or of no known size) it is saved to a file,
            // never loaded into memory (R8-IOS-BACKUP-B-4).
            Button { if details?.fullSizeTooBig == true { share() } else { openFullSize() } } label: {
                if details?.fullSizeTooBig == true {
                    Label("save full size", systemImage: "square.and.arrow.down")
                } else {
                    Label("open full size", systemImage: "arrow.up.left.and.arrow.down.right")
                }
            }
                .buttonStyle(InkOutlineButtonStyle())
                .frame(minHeight: 44)
                .disabled(fullSizeLoading)
        }
        Button { share() } label: { Label(shareLabel, systemImage: "square.and.arrow.up") }
            .buttonStyle(InkOutlineButtonStyle())
            .frame(minHeight: 44)
            .disabled(sharing)
        if deletesAdminHeld(model.admin.state, sharedScreen: shared) {
            Button(role: .destructive) { askDelete = true } label: { Label("delete", systemImage: "trash") }
                .buttonStyle(InkOutlineButtonStyle())
                .frame(minHeight: 44)
                .disabled(deleting)
        }
    }

    private var sharing: Bool {
        if case .fetching? = saves?.state { return true }
        return false
    }

    private var shareLabel: String { sharing ? "getting it ready…" : "share" }

    /// A photo goes as its original; a video as its file. Fetched into the
    /// app first, then the share sheet: the file, never the address.
    private func share() {
        saves?.save(path: PhotosRules.sharePath(item), named: FileSaveModel.safeName(item.name))
    }

    private func openFullSize() {
        guard let details, !fullSizeLoading else { return }
        fullSizeLoading = true
        Task { @MainActor in
            let data = await details.fullSize()
            fullSizeLoading = false
            if let data {
                fullSize = data
                fullSizeOpen = true
            } else {
                model.showToast("couldn’t open \"\(item.name)\"")
            }
        }
    }

    private func deleteNow() {
        guard let details, !deleting else { return }
        deleting = true
        Task { @MainActor in
            let out = await details.delete()
            deleting = false
            model.showToast(out.said)
            if out.ok { photos.deleted(item) }
        }
    }

    // MARK: - what the house worked out

    @ViewBuilder
    private func worked(_ m: PhotoDetailsModel) -> some View {
        if m.notCatalogued {
            known
            note(PhotoDetailsModel.notLookedAt(video: item.video))
        } else if let d = m.details {
            facts(m)
            if d.missing { PhotoMuted("This file wasn’t there at the last look at the folder.") }
            // Photos organizing (1.6.0): the heart, who liked it, its albums,
            // add to album and more like this, each only where the server says so.
            PhotoOrganizeSection(details: m, photos: photos, model: model)
            if let n = m.note { note(n) }
            // Off, the server leaves captions, tags and text out: their rows go too.
            if let s = m.caption { plain(PhotosRules.mightShow(s)) }
            if let tags = m.tagsLine { PhotoMuted(tags) }
            if let t = m.textLine { plain(t) }
            if item.video, d.summaryText != nil || d.suggestedTitle != nil {
                PhotoHeading("Summary")
                if let title = d.suggestedTitle { Text(verbatim: title).font(.subheadline.weight(.semibold)) }
                if let s = d.summaryText { plain(s) }
            }
            people(m, d)
            frames(m)
            lines(m)
            if m.showsGuessLine { PhotoMuted(PhotosRules.mightBeWrongOne) }
        } else if let error = m.read.error {
            known
            PhotoMuted("Couldn’t load the rest of the details.")
            PhotoMuted(error)
        } else {
            known
            PhotoMuted("loading…")
        }
    }

    /// What the list already knows, until the details come.
    @ViewBuilder private var known: some View {
        if let taken = item.takenAt {
            PhotoMuted(PhotosRules.dayLabel(taken) + (item.dateFrom == "file" ? " (the file’s date)" : ""))
        }
        if let s = item.mightShow { plain(PhotosRules.mightShow(s)) }
        // Tags are hidden while understanding is off.
        if photos.understandingOn, !item.tags.isEmpty { PhotoMuted(item.tags.joined(separator: ", ")) }
        if let t = item.text { plain("Text in it: \(t)") }
    }

    private func plain(_ text: String) -> some View {
        Text(verbatim: text)
            .font(.body)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func facts(_ m: PhotoDetailsModel) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            ForEach(Array(m.facts.enumerated()), id: \.offset) { _, fact in
                ViewThatFits(in: .horizontal) {
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text(verbatim: fact.label).font(.footnote).foregroundStyle(Color.fgMuted).frame(width: 96, alignment: .leading)
                        factValue(fact)
                    }
                    VStack(alignment: .leading, spacing: 0) {
                        Text(verbatim: fact.label).font(.footnote).foregroundStyle(Color.fgMuted)
                        factValue(fact)
                    }
                }
                .accessibilityElement(children: .combine)
            }
        }
    }

    private func factValue(_ fact: (label: String, value: String)) -> some View {
        Text(verbatim: fact.value)
            .font(fact.label == "Vision model" ? .footnote.monospaced() : .footnote)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func note(_ n: (title: String, line: String)) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(verbatim: n.title).font(.subheadline.weight(.semibold))
            PhotoMuted(n.line)
            PhotoMuted(PhotosRules.settingsWhere)
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color(.secondarySystemBackground), in: RoundedRectangle(cornerRadius: 8))
    }

    @ViewBuilder
    private func people(_ m: PhotoDetailsModel, _ d: MediaDetails) -> some View {
        if m.showsPeople, let faces = d.faces {
            PhotoHeading("People")
            if faces.isEmpty { PhotoMuted("No faces found.") }
            ForEach(Array(faces.enumerated()), id: \.offset) { _, f in
                HStack(spacing: 8) {
                    if item.video, let at = f.atS { moment(at) }
                    let label = PhotosRules.detailsFaceLabel(f)
                    if let person = f.personID, !(f.name ?? "").trimmingCharacters(in: .whitespaces).isEmpty, photos.facesOn {
                        HomeLink(label) { photos.openPerson(person) }
                    } else if let group = f.groupID, photos.facesOn {
                        HomeLink(label) { photos.openGroup(group) }
                    } else {
                        Text(verbatim: label).font(.body)
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func frames(_ m: PhotoDetailsModel) -> some View {
        if item.video, !m.frames.isEmpty {
            PhotoHeading("What it might show")
            ForEach(Array(m.frames.enumerated()), id: \.offset) { _, f in
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    moment(f.atS)
                    VStack(alignment: .leading, spacing: 2) {
                        if let s = f.mightShow, !s.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                            plain(PhotosRules.mightShow(s))
                        }
                        if photos.understandingOn, !f.tags.isEmpty { PhotoMuted(f.tags.joined(separator: ", ")) }
                        if let t = f.text { plain("Text in it: \(t)") }
                    }
                }
            }
            if m.framesMore { HomeLink("show more frames") { m.more(frames: true) }.disabled(m.busy) }
        }
    }

    @ViewBuilder
    private func lines(_ m: PhotoDetailsModel) -> some View {
        if item.video, !m.lines.isEmpty {
            PhotoHeading("What is said")
            ForEach(Array(m.lines.enumerated()), id: \.offset) { _, line in
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    moment(line.startS)
                    plain(line.text)
                }
            }
            if m.linesMore { HomeLink("show more of what is said") { m.more(frames: false) }.disabled(m.busy) }
        }
    }

    /// A moment in a video: a button that plays from there.
    private func moment(_ at: Double) -> some View {
        Button { photos.play(item, at: at) } label: {
            Text(verbatim: fmtDur(at))
                .font(.footnote.monospaced())
                .frame(minWidth: 44, minHeight: 44, alignment: .leading)
                .contentShape(.rect)
        }
        .buttonStyle(.plain)
        .foregroundStyle(Color.brandInk)
        .accessibilityLabel(Text(verbatim: "play from \(fmtDur(at))"))
    }
}

/// "open full size": the original, fetched through the app, on black, with
/// pinch to zoom.
struct PhotoFullSizeView: View {
    let name: String
    let data: Data?
    let onClose: () -> Void

    @State private var zoom: CGFloat = 1
    @State private var settled: CGFloat = 1

    var body: some View {
        ZStack(alignment: .topTrailing) {
            Color.black.ignoresSafeArea()
            if let data, let picture = UIImage(data: data) {
                Image(uiImage: picture)
                    .resizable()
                    .scaledToFit()
                    .scaleEffect(zoom)
                    .gesture(
                        MagnifyGesture()
                            .onChanged { zoom = max(1, min(6, settled * $0.magnification)) }
                            .onEnded { _ in settled = zoom }
                    )
                    .onTapGesture(count: 2) { zoom = 1; settled = 1 }
                    .accessibilityLabel(Text(verbatim: name))
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                Text("not a picture this phone can show")
                    .foregroundStyle(.white)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
            Button(action: onClose) {
                Image(systemName: "xmark")
                    .font(.body.weight(.semibold))
                    .foregroundStyle(.white)
                    .frame(width: 44, height: 44)
                    .contentShape(.rect)
            }
            .accessibilityLabel(Text("close"))
            .padding(8)
        }
        .statusBarHidden()
        .preferredColorScheme(.dark)
    }
}
