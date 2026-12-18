import Foundation
import Observation

/// Looking at a picture a friend house sent (a Files row with
/// ``FileEntry/isReceived``), **without decoding it in this app.**
///
/// A friend's file is another house's bytes. The app used to fetch it whole
/// (no size limit) and hand it to `UIImage(data:)`, so a huge or hostile
/// picture could take the app down on a tap (security round 8,
/// R8-IOS-FRIENDS-1). The owner's decision: a friend's picture opens in
/// Apple's previewer (QuickLook, which decodes out of this process), and:
///
/// * the size from the listing is checked **before** anything is fetched:
///   missing, negative or over ``maxBytes``, nothing is fetched for a preview and the sheet offers
///   Save instead;
/// * the bytes go to a temporary file, never into memory, with the same
///   ceiling enforced **while they stream** (the listing may have lied, or
///   have no size at all);
/// * the previewer is handed the file's URL, and the file is deleted when the
///   person is done.
public enum FriendPicturePreview {

    /// The most a friend's picture may weigh for a preview: 50 MB. Well above
    /// any phone photo (a 48-megapixel HEIC is under 10 MB) and well under
    /// what a decoder can be made to blow up on.
    public static let maxBytes: Int64 = 50 * 1_048_576

    /// What to do with a listing's size.
    public enum Verdict: Equatable, Sendable {
        case fetch
        case tooBig
    }

    /// Only a listed size between 0 and the ceiling is fetched. A listing
    /// with no size, a negative one or one over the ceiling gets Save only
    /// (``Verdict/tooBig``): nothing is fetched for a preview on a size the
    /// listing did not give. (A non-numeric size reads as no size:
    /// ``FileEntry``.)
    public static func verdict(size: Int64?) -> Verdict {
        guard let size, size >= 0 else { return .tooBig }
        return size > maxBytes ? .tooBig : .fetch
    }
}

public enum FriendPictureStrings {
    public static let tooBig = "This picture is too big to preview here. You can save it to look at in another app."
    /// The listing gave no size (or a negative one): "too big" would be a
    /// guess, so say what is true (IOS-FIXES-10).
    public static let sizeUnknown = "This picture\u{2019}s size isn\u{2019}t known, so it isn\u{2019}t opened here. You can save it."

    /// The Save-only line for a listing's size: ``tooBig`` for a size over
    /// the ceiling, ``sizeUnknown`` for no size or a negative one.
    public static func saveOnlyLine(size: Int64?) -> String {
        guard let size, size >= 0 else { return sizeUnknown }
        return tooBig
    }
    public static let loading = "Getting the picture…"
    public static let cantShow = "This picture couldn’t be previewed."
    /// A friend's .svg is a document a viewer can run; it is only ever saved.
    public static let svgSaveOnly = "This kind of picture isn’t previewed here. You can save it to look at in another app."
}

@MainActor
@Observable
public final class FriendPicturePreviewModel {

    public enum State: Equatable, Sendable {
        case idle
        case loading
        /// A file on this phone for the previewer.
        case ready(URL)
        /// Too big to preview: Save is the way.
        case tooBig
        case failed(String)
    }

    public private(set) var state: State = .idle
    public let entry: FileEntry

    /// Fetch `path` into the file, never past `maxBytes`.
    private let fetch: @Sendable (_ path: String, _ into: URL, _ maxBytes: Int64) async throws -> URL
    private let activeServer: @MainActor () -> String
    private let slot: String
    private var epoch = 0
    private var running: Task<Void, Never>?

    private static var slots = 0

    public init(
        entry: FileEntry,
        server: @MainActor @escaping () -> String,
        fetch: @Sendable @escaping (_ path: String, _ into: URL, _ maxBytes: Int64) async throws -> URL,
        slot: String? = nil
    ) {
        self.entry = entry
        self.activeServer = server
        self.fetch = fetch
        if let slot {
            self.slot = slot
        } else {
            Self.slots += 1
            self.slot = "friendpicture\(Self.slots)"
        }
    }

    public convenience init(entry: FileEntry, in container: AppContainer, slot: String? = nil) {
        let client = container.client
        self.init(entry: entry, server: { client.baseURL }, fetch: { path, into, cap in
            try await client.downloadFile(path: path, into: into, maxBytes: cap)
        }, slot: slot)
    }

    /// Start: the listing's size first, then the capped download.
    public func start(from libraryID: String) {
        guard state == .idle || isFailed else { return }
        guard !FileKinds.isSVG(entry.name) else {
            state = .failed(FriendPictureStrings.svgSaveOnly)
            return
        }
        guard FriendPicturePreview.verdict(size: entry.size) == .fetch else {
            state = .tooBig
            return
        }
        state = .loading
        epoch += 1
        let mine = epoch
        // The house this was asked of, before the await (the answer is
        // dropped when the phone moved house meanwhile).
        let asked = ServerCredentials.normalize(activeServer())
        let read = fetch
        let path = FilePath.download(libraryID: libraryID, rel: entry.rel)
        let name = FileSaveModel.safeName(for: entry)
        let mySlot = slot
        running = Task { @MainActor [weak self] in
            do {
                let spool = try FileSaveModel.emptySpool(slot: mySlot)
                let into = spool.appendingPathComponent(name, isDirectory: false)
                let url = try await read(path, into, FriendPicturePreview.maxBytes)
                guard let self, mine == self.epoch, !Task.isCancelled,
                      ServerCredentials.normalize(self.activeServer()) == asked else {
                    try? FileManager.default.removeItem(at: url)
                    return
                }
                self.state = .ready(url)
            } catch {
                guard let self, mine == self.epoch else { return }
                if case .notPermitted(let why)? = error as? DomovoiError, why == TransferStrings.overTheCap {
                    self.state = .tooBig
                } else if (error as? DomovoiError)?.wasCancelled == true || error is CancellationError {
                    self.state = .idle
                } else {
                    self.state = .failed(FilesModel.why(error))
                }
            }
        }
    }

    private var isFailed: Bool {
        if case .failed = state { return true }
        return false
    }

    /// The person is done: the temporary file goes.
    public func finish() {
        epoch += 1
        running?.cancel()
        running = nil
        if case .ready(let url) = state { try? FileManager.default.removeItem(at: url) }
        try? FileManager.default.removeItem(at: FileSaveModel.spoolDirectory(slot: slot))
        state = .idle
    }
}
