import DomovoiKit
import QuickLook
import SwiftUI
import UIKit

/// Reading one of the household's documents, in the app.
///
/// **It says `read-only` on its face.** Android opens the same file in one of
/// three editors; this app has none, writing a document is the dashboard's
/// job, and the one thing this must not do is look like an editor that
/// silently fails to save ([[no-misleading-controls]]).
///
/// **Nothing reaches it today.** That paragraph was written before the
/// Documents editors landed (owner answers 21 and 22). A row opens this sheet
/// only through ``FileKinds/FileAction/read``, which is a `doc-text` file in
/// the Documents library, and ``FileKinds/opensAnEditor(_:in:)`` is true for
/// every one of those — so the editor takes the tap first and this view is
/// unreachable. It is kept rather than deleted because the action it hangs
/// off is still read elsewhere (``FilesModel/offersSave(_:)``), and because
/// the next library that serves text this app may not write would want it
/// back. Said out loud here rather than left as a comment describing a path
/// nobody can take: `batch-2026-11-03/fx-transfers/REPORT.md`.
struct FileTextSheet: View {

    let entry: FileEntry
    let files: FilesModel
    let model: ShellModel

    @State private var reader: FileTextModel?

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    Text(FileStrings.readOnly)
                        .font(.caption)
                        .foregroundStyle(Color.fgMuted)
                        .fixedSize(horizontal: false, vertical: true)
                    content
                }
                .padding(16)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .navigationTitle(entry.displayTitle)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(FileStrings.close) { files.doneReading() }
                }
            }
        }
        .task {
            if reader == nil {
                let built = FileTextModel(entry: entry, in: model.container)
                reader = built
                built.read()
            }
        }
    }

    @ViewBuilder
    private var content: some View {
        switch reader?.load ?? .loading {
        case .loading:
            ProgressView()
                .frame(maxWidth: .infinity, alignment: .center)
        case .ready(let text):
            // Monospaced, selectable, and **not** rendered as Markdown: a
            // `.md` file is being read as the file it is, and interpreting it
            // would hide the characters somebody opened it to look at.
            Text(text)
                .font(.system(.footnote, design: .monospaced))
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
        case .notShowable(let reason):
            // The server's answer, not a failure: this file is not text, or
            // it is too long for the route. Both end in the same place — the
            // phone can still be handed the file.
            refusal(FileTextModel.sentence(for: reason), FileStrings.notShowableSub)
        case .failed(let why):
            VStack(alignment: .leading, spacing: 8) {
                Text(FileStrings.unreachable)
                    .font(.subheadline)
                    .fixedSize(horizontal: false, vertical: true)
                Text(why)
                    .font(.footnote)
                    .foregroundStyle(Color.errInk)
                    .fixedSize(horizontal: false, vertical: true)
                HomeLink(FileStrings.retry) { reader?.read() }
            }
        }
    }

    private func refusal(_ title: String, _ detail: String) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(title)
                .font(.subheadline)
                .fixedSize(horizontal: false, vertical: true)
            Text(detail)
                .font(.footnote)
                .foregroundStyle(Color.fgMuted)
                .fixedSize(horizontal: false, vertical: true)
            // The way out this app does have. `offersSave` is still asked
            // rather than assumed — it is false when the TAP already saves
            // the file, one row one save — but it is no longer about size:
            // since D47 a file of any size can be saved from here.
            if files.offersSave(entry) {
                HomeLink(FileStrings.verbSave) {
                    files.doneReading()
                    files.saveToDevice(entry)
                }
            }
        }
    }
}

/// Looking at one of the household's pictures.
///
/// Any library, not just Documents: a photo in Music's folder art, a plugin's
/// screenshot, a snap on a stick. The bytes come through `/api/images/raw`,
/// which is the server's inert read — it never decodes an SVG, which is why
/// one of those lands here as ``FileStrings/notAPicture``.
struct FileImageSheet: View {

    let entry: FileEntry
    let files: FilesModel
    let model: ShellModel

    @State private var reader: FileImageModel?

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    content
                }
                .padding(16)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .navigationTitle(entry.displayTitle)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(FileStrings.close) { files.doneViewing() }
                }
            }
        }
        .task {
            if reader == nil, let libraryID = files.selectedID {
                let built = FileImageModel(entry: entry, in: model.container)
                reader = built
                built.read(from: libraryID)
            }
        }
    }

    @ViewBuilder
    private var content: some View {
        switch reader?.load ?? .loading {
        case .loading:
            ProgressView()
                .frame(maxWidth: .infinity, alignment: .center)
        case .bytes(let data):
            // `UIImage` and not `AsyncImage`: the bytes have already been
            // fetched through the client, with the household token, the
            // identity gate and the redirect delegate that go with it.
            // `AsyncImage` would ask `URLSession` for the URL again, with
            // none of that.
            if let picture = UIImage(data: data) {
                Image(uiImage: picture)
                    .resizable()
                    .scaledToFit()
                    .frame(maxWidth: .infinity)
                    .accessibilityLabel(entry.displayTitle)
            } else {
                // Bytes that arrived and would not decode. The model's own
                // `failed` covers the fetch; this covers `UIImage` saying no
                // to something the server was happy to send.
                notAPicture
            }
        case .tooBig:
            VStack(alignment: .leading, spacing: 8) {
                Text(FriendPictureStrings.saveOnlyLine(size: entry.size))
                    .font(.subheadline)
                    .fixedSize(horizontal: false, vertical: true)
                if files.offersSave(entry) {
                    HomeLink(FileStrings.verbSave) {
                        files.doneViewing()
                        files.saveToDevice(entry)
                    }
                }
            }
        case .failed(let why):
            VStack(alignment: .leading, spacing: 8) {
                Text(why)
                    .font(.subheadline)
                    .foregroundStyle(Color.errInk)
                    .fixedSize(horizontal: false, vertical: true)
                if let libraryID = files.selectedID {
                    HomeLink(FileStrings.retry) { reader?.read(from: libraryID) }
                }
            }
        }
    }

    private var notAPicture: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(FileStrings.notAPicture)
                .font(.subheadline)
                .fixedSize(horizontal: false, vertical: true)
            Text(FileStrings.notShowableSub)
                .font(.footnote)
                .foregroundStyle(Color.fgMuted)
                .fixedSize(horizontal: false, vertical: true)
            if files.offersSave(entry) {
                HomeLink(FileStrings.verbSave) {
                    files.doneViewing()
                    files.saveToDevice(entry)
                }
            }
        }
    }
}

// MARK: - a friend's picture

/// A picture a friend house sent, in Apple's previewer (QuickLook), which
/// decodes it outside this app. Nothing here makes a `UIImage` from the
/// file's bytes. Too big to preview (``FriendPicturePreview/maxBytes``, by
/// the listing before anything is fetched, or by the bytes while they come):
/// nothing is previewed and Save is offered.
struct FriendPictureSheet: View {

    let entry: FileEntry
    let files: FilesModel
    let model: ShellModel

    @State private var reader: FriendPicturePreviewModel?

    var body: some View {
        NavigationStack {
            content
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .navigationTitle(entry.displayTitle)
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button(FileStrings.close) {
                            reader?.finish()
                            files.doneViewing()
                        }
                    }
                }
        }
        .task {
            if reader == nil, let libraryID = files.selectedID {
                let built = FriendPicturePreviewModel(entry: entry, in: model.container)
                reader = built
                built.start(from: libraryID)
            }
        }
        .onDisappear { reader?.finish() }
    }

    @ViewBuilder
    private var content: some View {
        switch reader?.state ?? .loading {
        case .idle, .loading:
            VStack(spacing: 8) {
                ProgressView()
                Text(FriendPictureStrings.loading).font(.footnote).foregroundStyle(Color.fgMuted)
            }
        case .ready(let url):
            QuickLookPreview(url: url)
                .ignoresSafeArea(edges: .bottom)
        case .tooBig:
            message(FriendPictureStrings.saveOnlyLine(size: entry.size), retry: false)
        case .failed(let why):
            message(why, retry: true)
        }
    }

    private func message(_ text: String, retry: Bool) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(verbatim: text)
                .font(.subheadline)
                .fixedSize(horizontal: false, vertical: true)
            if files.offersSave(entry) {
                HomeLink(FileStrings.verbSave) {
                    reader?.finish()
                    files.doneViewing()
                    files.saveToDevice(entry)
                }
            }
            if retry, let libraryID = files.selectedID {
                HomeLink(FileStrings.retry) { reader?.start(from: libraryID) }
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// `QLPreviewController` over one file URL.
private struct QuickLookPreview: UIViewControllerRepresentable {

    let url: URL

    func makeCoordinator() -> Coordinator { Coordinator(url: url) }

    func makeUIViewController(context: Context) -> QLPreviewController {
        let controller = QLPreviewController()
        controller.dataSource = context.coordinator
        return controller
    }

    func updateUIViewController(_ controller: QLPreviewController, context: Context) {}

    final class Coordinator: NSObject, QLPreviewControllerDataSource {
        let url: URL
        init(url: URL) { self.url = url }
        func numberOfPreviewItems(in controller: QLPreviewController) -> Int { 1 }
        func previewController(_ controller: QLPreviewController, previewItemAt index: Int) -> any QLPreviewItem {
            url as NSURL
        }
    }
}

// MARK: - handing the file over

/// The system share sheet, over a file this app has just written into its own
/// container.
///
/// This is what "save to device" means on iOS: there is no public Downloads
/// folder to write into, so the phone's own answer is the share sheet — Save
/// to Files, AirDrop, Mail, whichever app the person wants. Dismissing it
/// deletes this app's copy (``FileSaveModel/taken()``), because the person
/// has already been handed the one they asked for.
struct FileShareSheet: UIViewControllerRepresentable {

    let url: URL

    func makeUIViewController(context: Context) -> UIActivityViewController {
        // The file **url**, not its bytes: every activity that can take a
        // file reads it from there, and handing over `Data` would put a
        // second copy in memory and lose the name.
        //
        // No `setValue(_:forKey: "subject")` here, however handy that looks
        // in a snippet: `subject` is not a property of
        // `UIActivityViewController`, and KVC into a class that does not have
        // the key throws `NSUnknownKeyException` — a crash on the one screen
        // whose whole job is handing somebody their file. The share sheet
        // shows the file's own name, which is why this view does not carry
        // one: an unread property is a seam nobody can see going wrong.
        UIActivityViewController(activityItems: [url], applicationActivities: nil)
    }

    /// Nothing to update: the sheet is built for one file and a different
    /// file is a different sheet (``FileSheet/id``).
    func updateUIViewController(_ controller: UIActivityViewController, context: Context) {}
}
