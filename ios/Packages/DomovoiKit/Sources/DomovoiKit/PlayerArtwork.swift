import Foundation
import Synchronization

/// Where a queue item's picture comes from, and what is never fetched.
///
/// `android/.../player/CoverArt.kt:1-53` and `player/PodcastArtwork.kt:1-26`,
/// merged into one file because they are one rule read from two routes.
///
/// `GET /api/music/library/{id}/cover` (`web/backend/api/music.py:1680-1724`)
/// answers with the picture built into the track's file, else its album
/// folder's cover image, and **404 when there is neither**. The route is
/// **open** — its own docstring says why: "an `<img>` tag and the phone's lock
/// screen can't send a credential" — so unlike `VideoStream.swift` nothing
/// here puts a token in a query string.
///
/// ## What is not, and why there is no control for it
///
/// A podcast's artwork is loaded **only** from a `/api/…` path. The server
/// fetches each show's artwork itself and serves it, so the `artwork` field
/// the API returns is a server path or nil, never the publisher's URL; an
/// absolute `http(s)` URL from an older server, or a protocol-relative
/// `//host/…`, draws the placeholder (`PodcastArtwork.kt:20`). The phone never
/// contacts a publisher on its own, and there is no setting to let it.
public enum PlayerArtwork {

    /// The server-relative path of a library track's cover.
    public static func libraryPath(trackID: Int64) -> String {
        "/api/music/library/\(trackID)/cover"
    }

    /// The same path at a cover version (V059: the server's `cover_url`,
    /// `/api/music/library/{id}/cover?v={cover_v}`), or the bare route for
    /// none. The server ignores `?v=`; it makes a changed cover a new URL.
    public static func libraryPath(trackID: Int64, coverV: Int?) -> String {
        libraryPath(trackID: trackID, coverV: coverV, size: nil)
    }

    /// The same path at a cover version and a size bucket
    /// (``MusicCoverSize``): `?v={cover_v}&size={s|m|l|xl}`, each part only
    /// when there is one. No size is the original picture. The one place a
    /// library cover's query is written.
    public static func libraryPath(trackID: Int64, coverV: Int?, size: MusicCoverSize?) -> String {
        var query: [String] = []
        if let coverV { query.append("v=\(coverV)") }
        if let size { query.append("size=\(size.rawValue)") }
        let base = libraryPath(trackID: trackID)
        return query.isEmpty ? base : "\(base)?\(query.joined(separator: "&"))"
    }

    /// `path` at `size` when it is a library cover path, its version kept;
    /// anything else (a podcast's art, a phone file, nil) as it is.
    public static func sized(_ path: String?, _ size: MusicCoverSize) -> String? {
        guard let path, let parts = coverPathParts(path) else { return path }
        return libraryPath(trackID: parts.trackID, coverV: parts.version, size: size)
    }

    /// A library cover path's track and version, or nil for anything else
    /// (a podcast's art, a phone file).
    public static func coverPathParts(_ path: String) -> (trackID: Int64, version: Int?)? {
        coverPathPieces(path).map { ($0.trackID, $0.version) }
    }

    /// A library cover path's track, version and size bucket, or nil for
    /// anything else. Query items are read in any order; an unknown one is
    /// ignored.
    public static func coverPathPieces(_ path: String) -> (trackID: Int64, version: Int?, size: MusicCoverSize?)? {
        let prefix = "/api/music/library/"
        guard path.hasPrefix(prefix) else { return nil }
        let rest = path.dropFirst(prefix.count)
        let pieces = rest.split(separator: "?", maxSplits: 1, omittingEmptySubsequences: false)
        guard let head = pieces.first, head.hasSuffix("/cover"),
              let id = Int64(head.dropLast("/cover".count)) else { return nil }
        var version: Int?
        var size: MusicCoverSize?
        if pieces.count == 2 {
            for item in pieces[1].split(separator: "&") {
                let pair = item.split(separator: "=", maxSplits: 1, omittingEmptySubsequences: false)
                guard pair.count == 2 else { continue }
                switch pair[0] {
                case "v": version = Int(pair[1])
                case "size": size = MusicCoverSize(rawValue: String(pair[1]))
                default: continue
                }
            }
        }
        return (id, version, size)
    }

    /// What to hand an image loader for a cover path: a server path resolved
    /// against the active server; an on-device file URL or a full `http(s)`
    /// URL as it is; nil for none.
    ///
    /// `CoverArt.kt:30`. Prefixing a phone song's own URI with the server —
    /// which the Android mini player and queue sheet both used to do — turns
    /// its art into a dead URL, so the leading `/` is the test.
    public static func model(coverPath: String?, absolute: (String) -> String) -> String? {
        guard let coverPath, !coverPath.trimmingCharacters(in: .whitespaces).isEmpty else { return nil }
        return coverPath.hasPrefix("/") ? absolute(coverPath) : coverPath
    }

    /// The server path to load for a podcast artwork value, or nil
    /// (`PodcastArtwork.kt:19`).
    public static func podcastPath(_ url: String?) -> String? {
        guard let trimmed = url?.trimmingCharacters(in: .whitespaces) else { return nil }
        return trimmed.hasPrefix("/api/") ? trimmed : nil
    }

    /// `PodcastArtwork.kt:25`.
    public static func podcastModel(_ url: String?, absolute: (String) -> String) -> String? {
        podcastPath(url).map(absolute)
    }

    // MARK: - the lock screen's fetch

    /// The path the lock screen may fetch for `coverPath`, or nil
    /// (R7-APP2-5).
    ///
    /// **Only the house's own paths**: one that starts with a single `/`,
    /// which ``DomovoiClient`` resolves against the active server. A full
    /// URL (`http(s)://…`, `file://…`), a protocol-relative `//host/…`, a
    /// backslash or a control character is nil, so a cover value can never
    /// make the phone contact another host. Unlike ``model(coverPath:absolute:)``,
    /// which hands a non-`/` value on as a whole URL: no production queue
    /// entry carries one (a phone song has no art, ``PlayerItem/fromDeviceAudio(id:title:artist:album:durationSec:uri:artURI:)``),
    /// and the lock screen must not start trusting one if that changes.
    public static func lockScreenPath(_ coverPath: String?) -> String? {
        guard let coverPath, coverPath.hasPrefix("/"), !coverPath.hasPrefix("//"),
              !coverPath.contains("\\"),
              !coverPath.unicodeScalars.contains(where: { $0.value < 0x20 || $0.value == 0x7F })
        else { return nil }
        return coverPath
    }

    /// What the lock screen's fetch came back with: the bytes and the
    /// status, or nil when nothing usable answered.
    public struct Fetched: Sendable, Equatable {
        public let data: Data
        public let status: Int
    }

    /// The lock screen's fetch, through the app's own client (R7-APP2-5).
    ///
    /// It used to be `URLSession.shared`, which follows any redirect with
    /// the platform's proposal, keeps cookies and keeps an HTTP cache. The
    /// client builds every hop itself (``RedirectPolicy``: no house header
    /// and no token off the active server, no downgrade, the cleartext and
    /// scope rules per hop), keeps no cookies and no cache (so a changed
    /// cover is always asked for afresh, V058), and resolves the path
    /// against the active server only. A path that is not the house's own
    /// (``lockScreenPath(_:)``) is never sent at all.
    public struct Fetcher: Sendable {
        public typealias Call = @Sendable (_ path: String) async throws(DomovoiError) -> (body: Data, response: HTTPURLResponse)

        private let call: Call

        public init(call: @escaping Call) { self.call = call }

        /// Over the app's client: a GET that says nothing about pairing, a
        /// 404 handed back as an answer so it can be remembered as a miss.
        public init(client: DomovoiClient) {
            self.init { path throws(DomovoiError) in
                try await client.rawAnswer(method: "GET", path: path, trackPairing: false, alsoAccept: [404])
            }
        }

        /// Fetch `coverPath` when it is the house's own; nil otherwise, or
        /// when the call failed.
        public func fetch(_ coverPath: String) async -> Fetched? {
            guard let path = PlayerArtwork.lockScreenPath(coverPath) else { return nil }
            guard let (body, response) = try? await call(path) else { return nil }
            return Fetched(data: body, status: response.statusCode)
        }
    }

    // MARK: - the miss memo

    /// Covers the server said it does not have, this run.
    ///
    /// An image loader keeps no record of a failure, so without this every row
    /// scrolled back into view asks for the same missing picture again
    /// (`CoverArt.kt:38`). A `Mutex` rather than a concurrent set because this
    /// is read from the main actor by rows and written from whatever task the
    /// load failed on, and `AppContainer.swift:3` already imports
    /// `Synchronization` for exactly this shape.
    private static let misses = Mutex<Set<String>>([])

    /// Whether `url` already came back "no cover" this run.
    public static func isMissing(_ url: String) -> Bool {
        misses.withLock { $0.contains(url) }
    }

    /// A load of `url` failed with HTTP `status` (nil: no answer at all).
    ///
    /// **Only a 404** — "this track has no cover" — is remembered; a network
    /// blip or a server error is tried again next time the cover is drawn
    /// (`CoverArt.kt:50`). Remembering a 500 would hide a cover for the rest
    /// of the run because the house was restarting.
    public static func noteFailure(_ url: String, status: Int?) {
        guard status == 404 else { return }
        misses.withLock { _ = $0.insert(url) }
    }

    /// Forget every remembered miss (tests, and a server change).
    public static func forgetMisses() {
        misses.withLock { $0.removeAll() }
    }
}
