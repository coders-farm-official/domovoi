import DomovoiKit
import SwiftUI

// Photos and files between friend houses (1.6.0, P2 and P3): the Shares tab,
// the dashboard's `FhSharesCard` and `FhShareCard` at phone width
// (`web/static/friend_shares.jsx`), and the page's one notice. The state is
// ``FhSharesModel``'s. Every sentence is the server's (`text`,
// `sender_question`, `data_cap_line`) and every name and note another
// house's: drawn through ``FhPlainText`` only.

/// The page's notice (`status.notice`): a friend file closed after failed
/// tries, or "The Smiths removed you as a friend." (`unfriended`; the friend
/// is already gone from every list). It stays until someone dismisses it.
struct FhNoticeNote: View {

    let notice: FhNotice
    let onDismiss: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                ToneDot(tone: .warn)
                FhPlainText(text: notice.text, font: .footnote)
                    .layoutPriority(1)
            }
            .accessibilityElement(children: .combine)
            .accessibilityIdentifier("fh.notice")
            Button(action: onDismiss) {
                FhPlainText(text: FhShareWords.dismiss, font: .footnote, colour: Color.brandInk)
                    .frame(minHeight: 44)
                    .contentShape(.rect)
            }
            .buttonStyle(.plain)
            .accessibilityIdentifier("fh.notice.dismiss")
        }
    }
}

/// The Shares tab: what waits for an answer first, then everything in and
/// out, each with its sentence.
struct FhSharesList: View {

    let shares: FhSharesModel
    let onToast: (String) -> Void
    let onPhotos: () -> Void

    var body: some View {
        content
            .onChange(of: shares.toast) { _, said in
                guard said != nil, let text = shares.takeToast() else { return }
                onToast(text)
            }
    }

    @ViewBuilder private var content: some View {
        switch shares.list {
        case nil:
            FhLoading()
        case .problem(let text)?:
            FhProblemLine(text: text)
        case .ok(let rows)?:
            FhMutedLine(text: FhShareWords.sub)
                .accessibilityIdentifier("fh.shares.sub")
            if !shares.waiting.isEmpty {
                FhSectionLabel(text: FhShareWords.waitingHeading)
                ForEach(shares.waiting) { share in
                    FhShareCard(shares: shares, share: share, onPhotos: onPhotos)
                    Divider()
                }
            }
            if !shares.rest.isEmpty {
                FhSectionLabel(text: FhShareWords.inAndOutHeading)
                ForEach(shares.rest) { share in
                    FhShareCard(shares: shares, share: share, onPhotos: onPhotos)
                    Divider()
                }
            }
            if rows.isEmpty {
                FhEmptyNote(title: FhShareWords.none)
            }
        }
    }
}

/// One share: who and which album, its sentence, its progress, a files
/// offer's items, the note, the data-cap line, and the controls its flags
/// allow (Accept / Decline / Later, Cancel, the adult check).
struct FhShareCard: View {

    let shares: FhSharesModel
    let share: FhShare
    let onPhotos: () -> Void

    @State private var albumName: String?
    @State private var allow = false

    private var busy: Bool { shares.busy.contains(share.id) }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            FhPlainText(text: FhShareWords.heading(share), weight: .semibold)
                .accessibilityIdentifier("fh.share.heading")
            FhPlainText(text: share.text)
                .accessibilityIdentifier("fh.share.text")
            if let p = share.progress {
                ProgressView(value: Double(p.done), total: Double(p.of))
                    .accessibilityLabel(Text(verbatim: FhShareWords.moved(p.done, p.of, files: share.files)))
                FhMutedLine(text: FhShareWords.moved(p.done, p.of, files: share.files))
            }
            if share.files, share.incoming, share.canAnswer {
                FhShareFilesDetail(shares: shares, share: share, items: true)
            } else if share.files, share.incoming, share.state == "done" {
                // The arrival line says Documents; what Files lists under
                // Other is said beside it.
                FhShareFilesDetail(shares: shares, share: share, items: false)
            }
            if let note = share.note, !note.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                FhMutedLine(text: FhShareWords.note(note))
            }
            if let line = share.dataCapLine {
                FhMutedLine(text: line)
                    .accessibilityIdentifier("fh.share.datacap")
            }
            if share.canAnswer { answer }
            others
            if let said = shares.said[share.id] {
                FhProblemLine(text: said)
                    .accessibilityIdentifier("fh.share.said")
            }
        }
        .padding(.vertical, 4)
    }

    @ViewBuilder private var answer: some View {
        if share.album != nil {
            TextField(
                text: Binding(
                    get: { albumName ?? share.defaultAlbumName ?? "" },
                    set: { albumName = String($0.prefix(80)) }
                ),
                prompt: Text(verbatim: FhShareWords.albumNameHere)
            ) {
                Text(verbatim: FhShareWords.albumNameHere)
            }
            .textFieldStyle(.roundedBorder)
            .disabled(busy)
            .accessibilityIdentifier("fh.share.album")
        }
        if share.needsSenderOk, let question = share.senderQuestion {
            if share.canAllowSender {
                Toggle(isOn: $allow) {
                    FhPlainText(text: question, font: .footnote)
                }
                .disabled(busy)
                .accessibilityIdentifier("fh.share.allow")
            } else {
                FhMutedLine(text: "\(question) \(FhShareWords.adminAnswers)")
                    .accessibilityIdentifier("fh.share.question")
            }
        }
        FhRowOrColumn {
            Button {
                let name = albumName ?? share.defaultAlbumName
                Task { await shares.accept(share, albumName: name, allowSender: allow) }
            } label: {
                Text(verbatim: FhShareWords.accept)
            }
            .buttonStyle(BrandFillButtonStyle())
            .disabled(busy || !share.acceptable(allowSender: allow))
            .accessibilityIdentifier("fh.share.accept")
        } trailing: {
            HStack(spacing: 8) {
                Button {
                    Task { await shares.decline(share) }
                } label: {
                    Text(verbatim: FhShareWords.decline)
                }
                .buttonStyle(InkOutlineButtonStyle())
                .disabled(busy)
                .accessibilityIdentifier("fh.share.decline")
                Button {
                    Task { await shares.later(share) }
                } label: {
                    Text(verbatim: FhShareWords.later)
                }
                .buttonStyle(InkOutlineButtonStyle())
                .disabled(busy)
                .accessibilityIdentifier("fh.share.later")
            }
        }
    }

    @ViewBuilder private var others: some View {
        if share.canApprove {
            Button {
                Task { await shares.approve(share) }
            } label: {
                Text(verbatim: FhShareWords.approve)
            }
            .buttonStyle(InkOutlineButtonStyle())
            .disabled(busy)
            .accessibilityIdentifier("fh.share.approve")
        }
        if share.canCancel, !share.canAnswer {
            Button {
                Task { await shares.cancel(share) }
            } label: {
                Text(verbatim: FhShareWords.cancel)
            }
            .buttonStyle(InkOutlineButtonStyle())
            .disabled(busy)
            .accessibilityIdentifier("fh.share.cancel")
        }
        if share.incoming, !share.files, share.albumId != nil, share.state == "done" {
            Button(action: onPhotos) {
                FhPlainText(text: FhShareWords.openPhotos, font: .footnote, colour: Color.brandInk)
                    .frame(minHeight: 44)
                    .contentShape(.rect)
            }
            .buttonStyle(.plain)
            .accessibilityIdentifier("fh.share.photos")
        }
    }
}

/// A files offer's items, each with its plain kind and its flag in bold,
/// where they land (and which of them Files lists under Other), the free
/// space after, and who is responsible (read once, when the card shows).
/// For an arrival, only the Other line.
struct FhShareFilesDetail: View {

    let shares: FhSharesModel
    let share: FhShare
    /// The offer's whole detail; false: an arrival's Other line only.
    let items: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            switch shares.details[share.id] {
            case nil:
                if items { FhLoading() }
            case .problem(let text)?:
                if items { FhProblemLine(text: text) }
            case .ok(let d)?:
                if items {
                    ForEach(Array(d.items.enumerated()), id: \.offset) { _, item in
                        FhPlainText(text: FhShareWords.item(item), font: .footnote)
                            .accessibilityIdentifier("fh.share.item")
                        if let flag = FhShareWords.itemFlag(item) {
                            FhPlainText(text: flag, font: .footnote, weight: .bold)
                                .accessibilityIdentifier("fh.share.item.flag")
                        }
                    }
                    if let line = d.savedTo { FhMutedLine(text: line) }
                }
                if let line = FhShareWords.otherLine(d.items, friend: share.friendName) {
                    FhMutedLine(text: line)
                        .accessibilityIdentifier("fh.share.other")
                }
                if items {
                    if let line = d.freeAfter { FhMutedLine(text: line) }
                    if let line = d.checks { FhMutedLine(text: line) }
                }
            }
        }
        .task(id: share.id) { await shares.loadDetail(share.id) }
    }
}
