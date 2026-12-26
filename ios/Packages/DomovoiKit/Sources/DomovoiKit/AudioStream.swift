import Foundation

/// The address `AVPlayer` is given for a song, an episode or a book.
///
/// ### Why a token is in these URLs now
///
/// These three routes used to be open on the server, which is why
/// ``AVQueueAudioEngine`` carried a note forbidding a token in the URL. The
/// server's `outside_signin` gate changed that: a caller whose address is
/// outside the home (a household with its own proxy, tunnel or public
/// address) must present a credential, and `AVPlayer` opens its own
/// connections, so a request it makes carries none. On such a house a paired
/// phone would get `401 outside_home` and stop playing.
///
/// The gate accepts, on GET and HEAD, the household token in the header, the
/// media cookie, or `?device_token=`. A header is not available to `AVPlayer`
/// without `AVURLAssetHTTPHeaderFieldsKey` (undocumented, and
/// ``VideoStream`` already records why that is not shipped through App
/// Review) or a resource-loader delegate that re-implements byte-range
/// loading. The cookie is off (``DomovoiClient`` turns cookies off, on
/// purpose). So this does what ``VideoStream`` does, for the same reason and
/// with the same helpers: the household's own `?device_token=`, built by the
/// same rule the request path uses (``DomovoiClient/tokenForDownload(_:)``) —
/// the active server only, not room mode, not a refused token, nothing while
/// the server says wait, and the identity gate consulted.
///
/// ### What is different from video, said plainly
///
/// * **Only these three routes.** A cover, a position, a list or any other
///   call goes through the app's own client and carries the header, never a
///   query.
/// * **Not under a fresh proof of its own.** ``VideoStream/url(for:in:)``
///   awaits a new proof and the feed drops its item when the proof is gone.
///   A queue is built synchronously, in twenty places, and has to survive the
///   screen going off; so this reads the gate's cached proof (still
///   `requireAdmitted`, so a server that has not proved itself gets **no**
///   token) and the player does not drop a playing item on a network change.
///   The residue is a queued address that outlives its proof; it is why AirPlay
///   hand-off is off for this engine, and it is listed for the owner.
/// * **Never with no token.** An unpaired phone, room mode, a refused or
///   waiting token, an unproved server: the URL is the bare one, with nothing
///   on the end, and the server's answer stands.
///
/// ### Out of logs
///
/// ``redact(_:)`` is the one place a URL or an error text that might hold one
/// is cleaned; nothing in this app prints a media URL.
public enum AudioStream {

    /// Whether `path` (a server path, with or without its query) is one of
    /// the three routes the gate covers and the player loads by URL:
    /// `/api/music/library/{id}/audio`, `/api/podcasts/episodes/{id}/audio`
    /// and `/api/audiobooks/{id}/audio`.
    public static func isGated(_ path: String) -> Bool {
        guard path.hasPrefix("/") else { return false }
        let noFragment = path.split(separator: "#", maxSplits: 1, omittingEmptySubsequences: false)[0]
        let bare = noFragment.split(separator: "?", maxSplits: 1, omittingEmptySubsequences: false)[0]
        let parts = bare.split(separator: "/", omittingEmptySubsequences: false)
        // ["", "api", family, ..., "audio"]
        guard parts.count >= 5, parts[0].isEmpty, parts[1] == "api", parts.last == "audio" else { return false }
        func isID(_ s: Substring) -> Bool { !s.isEmpty && s.allSatisfy(\.isNumber) }
        switch (parts[2], parts.count) {
        case ("music", 6): return parts[3] == "library" && isID(parts[4])
        case ("podcasts", 6): return parts[3] == "episodes" && isID(parts[4])
        case ("audiobooks", 5): return isID(parts[3])
        default: return false
        }
    }

    /// What the player may load for `pathOrURI`: a server path resolved on the
    /// active server, with `?device_token=` (or `&`) added **only** for one of
    /// the three gated routes **and** only when the phone has a token the
    /// request path would send to that server now; anything else — a phone
    /// song's own URI, a station's URL — exactly as given. The token goes
    /// before a `#fragment` when there is one, never into it.
    public static func url(for pathOrURI: String, client: DomovoiClient) -> URL? {
        guard pathOrURI.hasPrefix("/") else { return URL(string: pathOrURI) }
        guard let bare = URL(string: client.absolute(pathOrURI)) else { return nil }
        guard isGated(pathOrURI),
              let token = try? client.tokenForDownload(bare),
              !token.isEmpty
        else { return bare }
        let whole = bare.absoluteString
        let cut = whole.firstIndex(of: "#") ?? whole.endIndex
        let head: String = String(whole[..<cut])
        let tail: String = String(whole[cut...])
        let joiner: String = head.contains("?") ? "&" : "?"
        let escaped: String = VideoPath.esc(token)
        let tokened: String = head + joiner + "device_token=" + escaped + tail
        return URL(string: tokened) ?? bare
    }

    /// Whether `pathOrURI` is a gated route the phone has no token for **only
    /// because the identity gate has not proved the server** (the phone is
    /// paired and a proof would let one through). The player takes the proof
    /// when this is true (``PlayerModel``).
    static func needsProof(_ pathOrURI: String, client: DomovoiClient) -> Bool {
        guard isGated(pathOrURI), client.deviceToken != nil,
              let bare = URL(string: client.absolute(pathOrURI)) else { return false }
        do { _ = try client.tokenForDownload(bare); return false }
        catch DomovoiError.identityHeld(_) { return true }
        catch { return false }
    }

    /// Whether ``url(for:client:)`` would put a token in `pathOrURI` now.
    static func hasToken(_ pathOrURI: String, client: DomovoiClient) -> Bool {
        guard isGated(pathOrURI), let bare = URL(string: client.absolute(pathOrURI)) else { return false }
        return (try? client.tokenForDownload(bare)) != nil
    }

    /// `text` with every `device_token=` value blanked: for a URL, an error's
    /// description, anything that might reach a log, a report or a toast.
    public static func redact(_ text: String) -> String {
        text.replacingOccurrences(
            of: #"(?i)(device_token=)[^&#\s"'<>)]*"#,
            with: "$1REDACTED",
            options: .regularExpression
        )
    }

    /// ``redact(_:)`` for a URL.
    public static func redacted(_ url: URL) -> String { redact(url.absoluteString) }
}
