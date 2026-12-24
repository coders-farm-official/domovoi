import Foundation
import Observation

/// What is known about one Photos thumbnail.
public enum PhotoThumb: Sendable, Equatable {
    /// Being fetched.
    case loading
    /// The picture's bytes (the view decodes them; this package has no UIKit).
    case image(Data)
    /// The server hasn't made it yet (a `204`): the tile shows its quiet
    /// placeholder, and the thumbnail is asked for again when
    /// `media_thumbs.ready` names it (``PhotoThumbStore/ready(_:)``).
    case waiting
    /// The fetch failed; tried again on the tile's next appearance.
    case failed
}

/// Photos' thumbnails (1.6.0): every tile's picture, read through the app's
/// client like ``VideoPosterStore``'s posters (the household token in a
/// header, never a URL another component fetches), and held here.
///
/// The Android port hands Coil a URL and bounds Coil's caches (a fifth of the
/// app's memory, 256 MB on disk, revalidated by ETag). This app has no image
/// library ([[dependency-license-policy]]), so the cache is this type, with
/// **explicit limits**: at most ``capacity`` pictures and ``byteBudget``
/// bytes, the oldest asked-for going first, in memory only. A grid asks only
/// for the tiles it lays out (a lazy grid), at the tile's size (`size=m`;
/// the details ask for `xl`), and nothing is fetched twice while it is held.
///
/// A thumbnail the house hasn't made yet answers `204`: it waits
/// (``PhotoThumb/waiting``) and is asked for again when the thumbnail
/// worker's `media_thumbs.ready` push names it, as the dashboard's
/// `useMediaThumb` does.
@MainActor
@Observable
public final class PhotoThumbStore {

    /// How many pictures are held at once: a few dozen screens of tiles.
    public static let capacity = 400

    /// How many bytes of pictures are held at once. A tile's WebP is a few
    /// tens of kilobytes; a details picture (`xl`) a few hundred.
    public static let byteBudget = 48 * 1024 * 1024

    /// A body smaller than this is no picture: a `204` has none.
    public static let smallestImage = 64

    private var thumbs: [String: PhotoThumb] = [:]
    /// The ident (``PhotosRules/thumbIdent(libraryID:path:video:size:)``) of
    /// each path, so the push can find a waiting one.
    private var idents: [String: String] = [:]
    private var order: [String] = []
    private var inFlight: Set<String> = []
    private var bytes = 0
    /// Bumped when the app moves house: an answer for the old house lands
    /// nowhere (a path is library + file, which two houses can share).
    private var epoch = 0
    /// Bumped when face crops are dropped (``dropFaces()``): a crop fetched
    /// before the drop and answering after it lands nowhere.
    public private(set) var faceEpoch = 0
    /// Paths that failed and have already been asked for again on this
    /// visit: a failed picture is retried once per visit (``beginVisit()``)
    /// or after the worker's push, not on every appear.
    private var retried: Set<String> = []
    /// Called whenever face crops are let go (``dropFaces()``,
    /// ``serverChanged()``), so the screen's decoded copies go with the bytes.
    public var onFacesDropped: (@MainActor () -> Void)?

    private let fetch: @Sendable (String) async throws -> Data

    public init(fetch: @Sendable @escaping (String) async throws -> Data) {
        self.fetch = fetch
    }

    /// The store the app uses: pictures read through the container's client.
    /// Not a pairing signal (a thumbnail never raises the pairing screen).
    public convenience init(in container: AppContainer) {
        let client = container.client
        self.init(fetch: { path in
            try await client.raw(method: "GET", path: path, trackPairing: false, timeout: 8)
        })
    }

    /// What is known about `path` now, asking for nothing.
    public func thumb(_ path: String) -> PhotoThumb? { thumbs[path] }

    /// Ask for the picture at `path` (``PhotosRules/thumbPath(libraryID:path:video:size:)``),
    /// named `ident` in the worker's push, unless it is held, on its way or
    /// waiting for the worker.
    public func want(_ path: String, ident: String) {
        switch thumbs[path] {
        case .loading, .image, .waiting: return
        case .failed:
            // Once per visit: a screen that appears again and again does not
            // hammer a picture the house cannot make.
            guard retried.insert(path).inserted else { return }
        case nil: break
        }
        idents[path] = ident
        load(path)
    }

    /// The screen is shown again: a picture that failed may be tried once more.
    public func beginVisit() { retried = [] }

    /// `media_thumbs.ready` named these: every waiting one of them is asked
    /// for again.
    public func ready(_ named: [String]) {
        guard !named.isEmpty else { return }
        retried = []
        let wanted = Set(named)
        for (path, ident) in idents where wanted.contains(ident) {
            if case .waiting? = thumbs[path] { load(path) }
        }
    }

    /// A push's frame: read for the ones it names.
    public func received(_ event: StateEvent) {
        guard event.type == PhotosConfig.thumbsReady else { return }
        ready(PhotosRules.readyIdents(RoomQueueWindow.eventData(event)))
    }

    private func load(_ path: String) {
        guard !inFlight.contains(path) else { return }
        inFlight.insert(path)
        remember(path, .loading)
        let fetch = self.fetch
        let asked = epoch
        let face = path.hasPrefix(Self.facePrefix)
        let askedFaces = faceEpoch
        // Still this house, and (for a face) no drop since it was asked.
        let current: @MainActor () -> Bool = { [weak self] in
            guard let self else { return false }
            return self.epoch == asked && (!face || self.faceEpoch == askedFaces)
        }
        Task { @MainActor [weak self] in
            defer { if current() { self?.inFlight.remove(path) } }
            do {
                let data = try await fetch(path)
                guard let self, current() else { return }
                self.remember(path, data.count >= Self.smallestImage ? .image(data) : .waiting)
            } catch {
                guard let self, current() else { return }
                self.remember(path, .failed)
            }
        }
    }

    private static func size(_ t: PhotoThumb?) -> Int {
        if case .image(let d)? = t { return d.count }
        return 0
    }

    private func remember(_ path: String, _ what: PhotoThumb) {
        if thumbs[path] == nil { order.append(path) }
        bytes += Self.size(what) - Self.size(thumbs[path])
        thumbs[path] = what
        evict()
    }

    private func evict() {
        var passes = order.count
        while (order.count > Self.capacity || bytes > Self.byteBudget), passes > 0 {
            passes -= 1
            let oldest = order.removeFirst()
            // One still being fetched would come straight back: keep it.
            if inFlight.contains(oldest) {
                order.append(oldest)
                continue
            }
            bytes -= Self.size(thumbs[oldest])
            thumbs.removeValue(forKey: oldest)
            idents.removeValue(forKey: oldest)
        }
    }

    /// Let go of every face crop held, and any still being fetched: a face is
    /// personal data and the server never keeps a crop for good (a forgotten
    /// face stops being shown), so a forget, leaving People, a change of who
    /// is asking or an admin sign-out does not leave them here. A fetch that
    /// started before the drop is dropped when it answers
    /// (``faceEpoch``). ``onFacesDropped`` lets the screen drop its decoded
    /// copies too.
    public func dropFaces() {
        faceEpoch += 1
        let faces = thumbs.keys.filter { $0.hasPrefix(Self.facePrefix) }
        for path in faces {
            bytes -= Self.size(thumbs[path])
            thumbs.removeValue(forKey: path)
            idents.removeValue(forKey: path)
        }
        order.removeAll { $0.hasPrefix(Self.facePrefix) }
        inFlight = inFlight.filter { !$0.hasPrefix(Self.facePrefix) }
        retried = retried.filter { !$0.hasPrefix(Self.facePrefix) }
        onFacesDropped?()
    }

    static let facePrefix = "/api/faces/face/"

    /// The app moved house: every picture held is the old server's.
    public func serverChanged() {
        thumbs = [:]
        idents = [:]
        order = []
        inFlight = []
        bytes = 0
        retried = []
        epoch += 1
        faceEpoch += 1
        onFacesDropped?()
    }

    /// How many pictures, and how many bytes, are held. For a test.
    public var count: Int { thumbs.count }
    public var heldBytes: Int { bytes }
}
