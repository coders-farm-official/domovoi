import DomovoiKit
import SwiftUI

// People: the dashboard's Faces page (photos.jsx FacesOverview, FacesPerson,
// FacesGroup) as Photos' third tab, Android 1ff2f0d7 `PhotoFaces.kt`. Never
// on a shared screen, never while faces are off (``PhotosModel/tabs``; the
// server refuses both anyway). The household views, names, confirms, says
// "not this person" and hides a group; "Forget my face" is an admin's or the
// person's own phone's. An admin's merge, split, move and hidden groups stay
// on the dashboard. Every name is drawn as plain text.

/// A person's or group's best face, read for its card.
struct PhotoGroupFace: View {
    let groupID: Int64?
    let size: CGFloat
    let photos: PhotosModel

    @State private var face: PhotoGroupFaceModel?

    var body: some View {
        PhotoFaceView(face: face?.read.data ?? nil, size: size, thumbs: photos.thumbs)
            .task {
                if face == nil { face = PhotoGroupFaceModel(groupID: groupID, in: photos.container) }
                face?.read.refresh()
            }
            .onDisappear { face?.read.stop() }
    }
}

/// The People tab's first page: named people, unnamed groups.
struct PhotoPeopleOverview: View {
    let photos: PhotosModel
    let model: ShellModel

    @State private var people: PhotoPeopleModel?
    @State private var same: PhotoSameModel?
    @State private var sink: Int?

    private let columns = [GridItem(.adaptive(minimum: 112), spacing: 10)]

    var body: some View {
        Group {
            if let people { content(people) } else { ProgressView().frame(maxWidth: .infinity) }
        }
        .task {
            if people == nil { people = PhotoPeopleModel(in: photos.container) }
            if same == nil {
                let made = PhotoSameModel(in: photos.container)
                made.onChanged = { people?.overview.refresh() }
                same = made
            }
            people?.start()
            same?.start()
            if sink == nil {
                sink = photos.container.onStateEvent { event in
                    Task { @MainActor in people?.received(event) }
                }
            }
        }
        .onChange(of: same?.said) { _, said in
            guard said != nil, let text = same?.takeSaid() else { return }
            model.showToast(text)
        }
        .onDisappear {
            people?.stop()
            same?.stop()
            // No face crop is kept once People is left.
            photos.thumbs.dropFaces()
            if let sink { photos.container.removeStateEventSink(sink) }
            sink = nil
        }
    }

    @ViewBuilder
    private func content(_ people: PhotoPeopleModel) -> some View {
        if let line = PhotoPeopleModel.modelsLine(photos.facesStatus.data ?? nil) { PhotoMuted(line) }
        if let same { PhotoSameCard(same: same, photos: photos) }
        let read = people.overview
        if let o = read.data {
            PhotoHeading("people", sub: "named in your photos and videos")
            if o.people.isEmpty { PhotoMuted("nobody named yet") }
            LazyVGrid(columns: columns, spacing: 10) {
                ForEach(o.people) { p in
                    card(groupID: p.groupID, name: p.name, line: PhotosRules.personLine(p)) { photos.openPerson(p.id) }
                }
            }
            PhotoHeading("unnamed groups", sub: "the same face across photos; add a name to the ones you know")
            if o.groups.isEmpty { PhotoMuted(people.noGroupsLine) }
            LazyVGrid(columns: columns, spacing: 10) {
                ForEach(o.groups) { g in
                    card(groupID: g.groupID, name: nil, line: PhotosRules.faces(g.faces)) { photos.openGroup(g.groupID) }
                }
            }
            HomeLink(people.more ? "show fewer" : "show more") { people.toggleMore() }
            PhotoMuted(people.moreLine)
        } else if let error = read.error {
            VStack(alignment: .leading, spacing: 6) {
                PhotoEmpty(title: "couldn’t load faces", line: error)
                HomeLink("try again") { read.refresh() }
            }
        } else {
            ProgressView().frame(maxWidth: .infinity)
        }
    }

    private func card(groupID: Int64?, name: String?, line: String, open: @escaping () -> Void) -> some View {
        Button(action: open) {
            VStack(spacing: 4) {
                PhotoGroupFace(groupID: groupID, size: 72, photos: photos)
                if let name {
                    Text(verbatim: name).font(.subheadline.weight(.semibold)).lineLimit(1)
                }
                Text(verbatim: line).font(.caption).foregroundStyle(Color.fgMuted)
            }
            .frame(maxWidth: .infinity)
            .padding(4)
            .contentShape(.rect)
        }
        .buttonStyle(.plain)
        .accessibilityElement(children: .combine)
    }
}

/// A named person: their photos and videos, the faces to check, and Forget
/// my face for an admin or the person's own phone.
struct PhotoPersonPage: View {
    let personID: Int64
    let photos: PhotosModel
    let model: ShellModel

    @State private var page: PhotoPersonModel?
    @State private var askForget = false
    /// The merged warning the confirmation showed: only that text is confirmed.
    @State private var shownWarning: String?

    private var server: String { model.inputs.serverURL }
    private var admin: Bool {
        if case .signedOut = model.admin.state { return false }
        return true
    }
    private var owner: Int64? { model.owners.deviceOwner(for: server).map { Int64($0.id) } }

    var body: some View {
        Group {
            if let page { content(page) } else { ProgressView().frame(maxWidth: .infinity) }
        }
        .task {
            if page == nil { page = PhotoPersonModel(personID: personID, in: photos.container) }
            page?.start()
        }
        .onDisappear {
            page?.stop()
            photos.thumbs.dropFaces()
        }
        .onChange(of: page?.said) { _, said in
            guard said != nil, let line = page?.takeSaidWithKind() else { return }
            // The server's notice (after a forget) is said instead of
            // "face forgotten", and stays up longer.
            model.showToast(line.text, notice: line.isNotice)
        }
        .onChange(of: page?.gone) { _, gone in
            guard gone == true else { return }
            // A forgotten face is not kept: no crop of it is held here.
            photos.thumbs.dropFaces()
            photos.closePerson()
        }
    }

    @ViewBuilder
    private func content(_ page: PhotoPersonModel) -> some View {
        if page.overview.data == nil {
            if let error = page.overview.error {
                VStack(alignment: .leading, spacing: 6) {
                    PhotoMuted(error)
                    HomeLink("try again") { page.overview.refresh() }
                }
            } else {
                ProgressView().frame(maxWidth: .infinity)
            }
        } else if let person = page.person {
            head(person, page)
            checks(person, page)
            PhotoHeading("photos and videos", sub: "everything \(person.name) is in")
            let state = page.items.state
            if state.loaded, state.items.isEmpty, state.error == nil { PhotoMuted("none yet") }
            let items = state.items.map(\.item)
            LazyVGrid(columns: photoGridColumns, spacing: 4) {
                ForEach(Array(items.enumerated()), id: \.element.key) { index, item in
                    PhotoTileView(item: item, thumbs: photos.thumbs, onOpen: photos.tapped, onInfo: photos.info)
                        .onAppear {
                            if Paging.nearEnd(totalItems: items.count, lastVisible: index, threshold: Paging.gridThreshold) {
                                page.items.loadMore()
                            }
                        }
                }
            }
            PhotoPagedFoot(state: state) { page.items.retry() }
            forget(person, page)
        } else {
            PhotoEmpty(title: "no faces for this person", line: "Their face may have been forgotten, or never named.")
        }
    }

    private func head(_ person: FacePerson, _ page: PhotoPersonModel) -> some View {
        HStack(spacing: 12) {
            PhotoGroupFace(groupID: person.groupID, size: 64, photos: photos)
            VStack(alignment: .leading, spacing: 2) {
                Text(verbatim: person.name).font(.title3).accessibilityAddTraits(.isHeader)
                if let line = page.headLine { PhotoMuted(line) }
            }
        }
    }

    @ViewBuilder
    private func checks(_ person: FacePerson, _ page: PhotoPersonModel) -> some View {
        let toCheck = page.toCheck
        if !toCheck.isEmpty {
            PhotoHeading("to check", sub: "faces Domovoi thinks are \(person.name)")
            ForEach(toCheck) { f in
                HStack(alignment: .center, spacing: 10) {
                    PhotoFaceView(face: f, size: 72, thumbs: photos.thumbs)
                    VStack(alignment: .leading, spacing: 6) {
                        PhotoMuted(PhotosRules.faceLabel(f))
                        ViewThatFits(in: .horizontal) {
                            HStack(spacing: 8) { yes(f, person, page); no(f, page) }
                            VStack(alignment: .leading, spacing: 8) { yes(f, person, page); no(f, page) }
                        }
                    }
                }
            }
        }
    }

    private func yes(_ f: FaceRow, _ person: FacePerson, _ page: PhotoPersonModel) -> some View {
        Button { page.confirm(f, name: person.name) } label: { Text(verbatim: "yes, \(person.name)").lineLimit(1) }
            .buttonStyle(BrandFillButtonStyle())
            .frame(minHeight: 44)
            // Nothing is confirmed about a face that is not drawn.
            .disabled(!photos.thumbs.mayAct(on: f, busy: page.busy))
    }

    private func no(_ f: FaceRow, _ page: PhotoPersonModel) -> some View {
        Button("not this person") { page.notThisPerson(f) }
            .buttonStyle(InkOutlineButtonStyle())
            .frame(minHeight: 44)
            .disabled(!photos.thumbs.mayAct(on: f, busy: page.busy))
    }

    @ViewBuilder
    private func forget(_ person: FacePerson, _ page: PhotoPersonModel) -> some View {
        let mine = owner == personID
        if PhotosRules.offersForget(admin: admin, ownerPersonID: owner, personID: personID, shared: photos.sharedScreen) {
            VStack(alignment: .leading, spacing: 6) {
                Text("forget").font(.caption.weight(.semibold)).foregroundStyle(Color.fgMuted)
                if mine && !admin { PhotoMuted("this phone is yours") }
                PhotoMuted("Deletes every saved face of \(person.name). Their photos and videos stay.")
                Button(role: .destructive) {
                    shownWarning = person.mergedWarning
                    askForget = true
                } label: {
                    Text(verbatim: mine ? "Forget my face" : "Forget \(person.name)’s face")
                }
                .buttonStyle(InkOutlineButtonStyle())
                .frame(minHeight: 44)
                .disabled(page.busy)
            }
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Color(.secondarySystemBackground), in: RoundedRectangle(cornerRadius: 12))
            .padding(.top, 12)
            .alert(
                Text(verbatim: PhotosRules.forgetTitle(mine: mine, name: person.name)),
                isPresented: $askForget
            ) {
                Button("Forget face", role: .destructive) {
                    if admin {
                        page.forget(as: .admin, shownWarning: shownWarning)
                    } else if mine, let device = model.deviceID {
                        page.forget(as: .owner(deviceID: device, claimKey: model.owners.claimKey(for: server)), shownWarning: shownWarning)
                    }
                }
                Button("Cancel", role: .cancel) {}
            } message: {
                Text(verbatim: PhotosRules.forgetBody(person.name, warning: shownWarning))
            }
        }
    }
}

/// An unnamed group: add a name, hide it, or take a face out.
struct PhotoGroupPage: View {
    let groupID: Int64
    let photos: PhotosModel
    let model: ShellModel

    @State private var page: PhotoGroupModel?
    @State private var typed = ""

    private let columns = [GridItem(.adaptive(minimum: 120), spacing: 10)]

    var body: some View {
        Group {
            if let page { content(page) } else { ProgressView().frame(maxWidth: .infinity) }
        }
        .task {
            if page == nil { page = PhotoGroupModel(groupID: groupID, in: photos.container) }
            page?.start()
        }
        .onDisappear {
            page?.stop()
            photos.thumbs.dropFaces()
        }
        .onChange(of: page?.said) { _, said in
            guard said != nil, let text = page?.takeSaid() else { return }
            model.showToast(text)
        }
        .onChange(of: page?.namedAs) { _, person in if let person { photos.openPerson(person) } }
        .onChange(of: page?.gone) { _, gone in if gone == true { photos.closeGroup() } }
    }

    @ViewBuilder
    private func content(_ page: PhotoGroupModel) -> some View {
        if let g = page.group.data {
            if let person = g.personID {
                HomeLink("open this person") { photos.openPerson(person) }
            } else {
                PhotoHeading(g.hidden ? "hidden group" : "unnamed group", sub: PhotosRules.faces(g.faces.count))
                if !g.hidden { nameForm(page) }
                LazyVGrid(columns: columns, spacing: 10) {
                    ForEach(g.faces) { f in
                        VStack(spacing: 4) {
                            PhotoFaceView(face: f, size: 96, thumbs: photos.thumbs)
                            Text(verbatim: PhotosRules.faceLabel(f))
                                .font(.caption)
                                .foregroundStyle(Color.fgMuted)
                                .lineLimit(2)
                                .multilineTextAlignment(.center)
                            HomeLink("not the same person") { page.split(f) }
                                .disabled(!photos.thumbs.mayAct(on: f, busy: page.busy))
                        }
                    }
                }
            }
        } else if let error = page.group.error {
            VStack(alignment: .leading, spacing: 6) {
                PhotoEmpty(title: "couldn’t load this group", line: error)
                HomeLink("try again") { page.group.refresh() }
            }
        } else {
            ProgressView().frame(maxWidth: .infinity)
        }
    }

    private func nameForm(_ page: PhotoGroupModel) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                TextField("a name", text: Binding(get: { typed }, set: { typed = String($0.prefix(80)) }))
                    .textFieldStyle(.roundedBorder)
                    .frame(minHeight: 44)
                    .submitLabel(.done)
                Button("add name") { page.name(typed) }
                    .buttonStyle(BrandFillButtonStyle())
                    .frame(minHeight: 44)
                    .disabled(page.busy || typed.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
            // The people the house already knows (the dashboard's datalist).
            let known = page.known(typed)
            if !known.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(known) { p in
                            Button { typed = p.name } label: {
                                Text(verbatim: p.name)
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
            Button("hide this group") { page.hide() }
                .buttonStyle(InkOutlineButtonStyle())
                .frame(minHeight: 44)
                .disabled(page.busy)
        }
    }
}

/// "Same person?": pairs the house isn't sure enough to group itself, each
/// answered in one tap, and Undo after a merge (photos.jsx `FacesSameCard`
/// and `facesMerge`). Nothing at all when there is nothing to ask and no
/// Undo to offer. Everything shown is plain text.
struct PhotoSameCard: View {
    let same: PhotoSameModel
    let photos: PhotosModel

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if let offer = same.undoOffer {
                undoRow(offer)
            }
            if !same.pairs.isEmpty {
                PhotoHeading(SamePersonRules.title, sub: SamePersonRules.sub)
                ForEach(same.pairs) { pair in pairRow(pair) }
            }
        }
    }

    /// "put together", Undo, and a way to dismiss it.
    private func undoRow(_ offer: MergeUndo) -> some View {
        HStack(spacing: 8) {
            Text(verbatim: SamePersonRules.putTogether).font(.subheadline)
            Spacer(minLength: 0)
            Button(SamePersonRules.undoLabel) { same.undoMerge() }
                .buttonStyle(InkOutlineButtonStyle())
                .frame(minHeight: 44)
                .disabled(same.busy)
            Button { same.dismissUndo() } label: {
                Image(systemName: "xmark")
                    .foregroundStyle(Color.fgMuted)
                    .frame(width: 44, height: 44)
            }
            .buttonStyle(.plain)
            .accessibilityLabel(Text(verbatim: SamePersonRules.dismissLabel))
        }
        .padding(.horizontal, 12)
        .background(Color(.secondarySystemBackground), in: RoundedRectangle(cornerRadius: 12))
    }

    private func pairRow(_ pair: FaceSuggestion) -> some View {
        // Neither answer is offered over a face that is not drawn.
        let drawn = photos.thumbs.mayAct(on: pair.into.cover, busy: false)
            && photos.thumbs.mayAct(on: pair.other.cover, busy: false)
        return VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 12) {
                PhotoFaceView(face: pair.into.cover, size: 96, thumbs: photos.thumbs)
                PhotoFaceView(face: pair.other.cover, size: 96, thumbs: photos.thumbs)
            }
            if let name = pair.into.name, !name.isEmpty {
                Text(verbatim: SamePersonRules.isThis(name)).font(.subheadline)
            }
            HStack(spacing: 8) {
                Button(SamePersonRules.yes) { same.yes(pair) }
                    .buttonStyle(InkOutlineButtonStyle())
                    .frame(minHeight: 44)
                    .disabled(same.busy || !drawn)
                Button(SamePersonRules.no) { same.no(pair) }
                    .buttonStyle(InkOutlineButtonStyle())
                    .frame(minHeight: 44)
                    .disabled(same.busy || !drawn || SamePersonRules.notSameBody(pair) == nil)
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color(.secondarySystemBackground), in: RoundedRectangle(cornerRadius: 12))
        .accessibilityElement(children: .contain)
    }
}
