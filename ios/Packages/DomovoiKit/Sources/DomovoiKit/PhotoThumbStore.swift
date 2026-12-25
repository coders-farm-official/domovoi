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

    /// Paths that are a face's picture though they are not under
    /// ``facePrefix``: on a house with no face-crop route (1.5.0 to 1.6.1) a
    /// face is cut on the phone from its photo's thumbnail. They are dropped
    /// with the server's crops (``dropFaces()``).
    private var faceOwned: Set<String> = []

    /// How faces are drawn at this house: asked once per house per visit
    /// (``settleFaceCrops()``), so every face of an older house is not a
    /// request that can only fail.
    public private(set) var faceCrops: FaceCropSupport
    private var faceProbing = false
    var isProbingFaces: Bool { faceProbing }
    private let faceProbe: (@Sendable () async -> FaceCropSupport)?
    /// What the house's `api_features` says of `face_thumbs`: true, false, or
    /// nil when it has no list (then the probe decides, as at every house
    /// before the list).
    private let faceFlag: (@Sendable () -> Bool?)?

    private let fetch: @Sendable (String) async throws -> Data

    /// - Parameter faceProbe: asks the house whether it cuts faces itself
    ///   (``PhotosRules/faceCropSupport(afterStatus:)``). Nil: it does (a
    ///   store with no house to ask, as in a test of the cache alone).
    public init(fetch: @Sendable @escaping (String) async throws -> Data,
                faceProbe: (@Sendable () async -> FaceCropSupport)? = nil,
                faceFlag: (@Sendable () -> Bool?)? = nil) {
        self.fetch = fetch
        self.faceProbe = faceProbe
        self.faceFlag = faceFlag
        faceCrops = faceProbe == nil ? .server : .unknown
    }

    /// The store the app uses: pictures read through the container's client.
    /// Not a pairing signal (a thumbnail never raises the pairing screen).
    public convenience init(in container: AppContainer) {
        let client = container.client
        let features = container.houseFeatures
        self.init(fetch: { path in
            try await client.raw(method: "GET", path: path, trackPairing: false, timeout: 8)
        }, faceProbe: {
            do {
                _ = try await client.raw(method: "GET", path: PhotosRules.faceCropProbePath, trackPairing: false, timeout: 8)
                return .server
            } catch {
                return PhotosRules.faceCropSupport(afterStatus: (error as? DomovoiError)?.failure?.status)
            }
        }, faceFlag: {
            features.has(HouseFeatures.faceThumbs)
        })
    }

    /// Learn how this house gives faces, once: the answer is held until the
    /// house changes. An answer that settles nothing (no reply, a refusal of
    /// who is asking, a server error) leaves it unknown, to be asked again at
    /// the next call; no face is asked for, and none is drawn, till then.
    public func settleFaceCrops() {
        guard faceCrops == .unknown, !faceProbing, let faceProbe else { return }
        // A house with a list has said how: listed, it crops faces itself;
        // not listed, a face is cut here. No probe either way. No list: ask.
        if let listed = faceFlag?() {
            faceCrops = listed ? .server : .local
            return
        }
        faceProbing = true
        let asked = epoch
        Task { @MainActor [weak self] in
            let answer = await faceProbe()
            guard let self, self.epoch == asked else { return }
            self.faceProbing = false
            self.faceCrops = answer
        }
    }

    /// Ask for the picture that draws `face` at this house (nothing while it
    /// is not known how: ``settleFaceCrops()``). A server crop and a face cut
    /// from its photo here are both a face's, dropped by ``dropFaces()``.
    public func wantFace(_ face: FaceRow) {
        guard let path = PhotosRules.faceDrawPath(face, support: faceCrops) else { return }
        if face.kind == "video" {
            want(path, ident: PhotosRules.thumbIdent(libraryID: face.libraryID, path: face.relPath, video: true))
        } else if faceCrops == .server {
            want(path, ident: PhotosRules.faceThumbIdent(face.faceID))
        } else {
            want(path, ident: PhotosRules.thumbIdent(libraryID: face.libraryID, path: face.relPath, video: false, size: "l"),
                 face: true)
        }
    }

    /// Whether `face` is drawn: its picture is held, as this house gives it.
    /// What acts on a face (a confirm, a "no", a split) waits for this.
    public func faceDrawn(_ face: FaceRow?) -> Bool {
        guard let face, let path = PhotosRules.faceDrawPath(face, support: faceCrops),
              !undrawable.contains(path) else { return false }
        if case .image? = thumbs[path] { return true }
        return false
    }

    /// Paths whose bytes are held but did not decode (this package has no
    /// UIKit, so the screen says so): not drawn, so nothing acts on them.
    private var undrawable: Set<String> = []

    /// The screen could not decode the picture at `path`.
    public func markUndrawable(path: String) { undrawable.insert(path) }

    /// The screen could not decode `face`'s picture.
    public func markUndrawable(_ face: FaceRow) {
        if let path = PhotosRules.faceDrawPath(face, support: faceCrops) { undrawable.insert(path) }
    }

    /// Whether a button about `face` is enabled: nothing is confirmed, denied
    /// or split about a face that is not drawn, nor while another answer is
    /// on its way.
    public func mayAct(on face: FaceRow?, busy: Bool) -> Bool { !busy && faceDrawn(face) }

    /// What is known about `path` now, asking for nothing.
    public func thumb(_ path: String) -> PhotoThumb? { thumbs[path] }

    /// Ask for the picture at `path` (``PhotosRules/thumbPath(libraryID:path:video:size:)``),
    /// named `ident` in the worker's push, unless it is held, on its way or
    /// waiting for the worker.
    public func want(_ path: String, ident: String, face: Bool = false) {
        if face { faceOwned.insert(path) }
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
        let face = isFace(path)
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
        let faces = thumbs.keys.filter { isFace($0) }
        for path in faces {
            bytes -= Self.size(thumbs[path])
            thumbs.removeValue(forKey: path)
            idents.removeValue(forKey: path)
        }
        order.removeAll { isFace($0) }
        inFlight = inFlight.filter { !isFace($0) }
        retried = retried.filter { !isFace($0) }
        faceOwned = []
        undrawable = []
        onFacesDropped?()
    }

    static let facePrefix = "/api/faces/face/"

    private func isFace(_ path: String) -> Bool { path.hasPrefix(Self.facePrefix) || faceOwned.contains(path) }

    /// The app moved house: every picture held is the old server's.
    public func serverChanged() {
        thumbs = [:]
        idents = [:]
        order = []
        inFlight = []
        bytes = 0
        retried = []
        faceOwned = []
        undrawable = []
        epoch += 1
        faceEpoch += 1
        // The next house may give faces another way.
        faceProbing = false
        faceCrops = faceProbe == nil ? .server : .unknown
        onFacesDropped?()
    }

    /// How many pictures, and how many bytes, are held. For a test.
    public var count: Int { thumbs.count }
    public var heldBytes: Int { bytes }
}
