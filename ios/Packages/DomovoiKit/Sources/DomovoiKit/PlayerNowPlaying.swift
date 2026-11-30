import Foundation

/// Publishing the lock screen, and taking its commands.
///
/// The one place that touches `MediaPlayer`. ``PlayerRemoteCommands`` decides
/// *what* is enabled and ``PlayerNowPlayingInfo`` decides *what it says*; this
/// only pushes and listens, so both of those are testable on a machine with no
/// lock screen at all.
@MainActor
public protocol PlayerNowPlayingPublisher: AnyObject {

    /// Write the dictionary. Called whenever the current item, the position,
    /// the rate, the target or the room's reading changes — on iOS the
    /// dictionary is a **push**, so there is no listener plumbing to port from
    /// `CastAwarePlayer.refresh()` (`:245`).
    func publish(_ info: PlayerNowPlayingInfo?)

    /// Enable exactly these commands and disable the rest. The second half
    /// matters as much as the first: a command left enabled after a cast
    /// starts is a lock-screen scrubber that does nothing.
    func setEnabled(_ commands: Set<PlayerRemoteCommand>)

    /// Where a command goes. Set once by ``PlayerModel``.
    var handler: (@MainActor (PlayerRemoteCommand, Double?) -> Void)? { get set }

    /// Fetch and attach the artwork for a path, bounded.
    ///
    /// `PlaybackService.kt:147` caps artwork at 1024 px; a print-size embedded
    /// scan must not land in the lock screen as a 36 MB bitmap here either.
    func attachArtwork(path: String?, absolute: @escaping @Sendable (String) -> String)
}

#if os(iOS)
import MediaPlayer
import UIKit

/// The real publisher.
///
/// iOS only. `MPNowPlayingInfoCenter` exists on macOS too, but the package's
/// tests run there and a test process that claims the machine's Now Playing
/// slot is a test that changes the person's lock screen — so the real one is
/// behind the platform check and the tests see a fake.
@MainActor
public final class MPNowPlayingPublisher: PlayerNowPlayingPublisher {

    public var handler: (@MainActor (PlayerRemoteCommand, Double?) -> Void)?

    private var wired = false
    private var artworkTask: Task<Void, Never>?
    private var artworkFor: String?
    /// How the lock screen's artwork is fetched: the app's client
    /// (``PlayerArtwork/Fetcher/init(client:)``). Nil attaches none. A `var`
    /// because the app's one publisher (``shared``) is made before any
    /// client; each system factory sets it to the container's client.
    public var fetcher: PlayerArtwork.Fetcher?

    public init(fetcher: PlayerArtwork.Fetcher? = nil) {
        self.fetcher = fetcher
    }

    /// The one the app uses: `MPRemoteCommandCenter` and the Now Playing slot
    /// are the process's, so the phone's player and listening along share
    /// this publisher and take turns holding ``handler``.
    public static let shared = MPNowPlayingPublisher()

    /// ``shared``, fetching its artwork through `client`.
    public static func sharedFetching(through client: DomovoiClient) -> MPNowPlayingPublisher {
        shared.fetcher = PlayerArtwork.Fetcher(client: client)
        return shared
    }

    public func publish(_ info: PlayerNowPlayingInfo?) {
        wireIfNeeded()
        let centre = MPNowPlayingInfoCenter.default()
        guard let info else {
            centre.nowPlayingInfo = nil
            artworkFor = nil
            return
        }
        var d = centre.nowPlayingInfo ?? [:]
        // Every field, an absent one as nil: the merge keeps the artwork, and
        // must not keep the last item's author or duration with it.
        let fields = info.fields()
        for field in PlayerNowPlayingField.allCases {
            d[Self.key(field)] = fields[field].map(Self.object)
        }
        d[MPNowPlayingInfoPropertyMediaType] = MPNowPlayingInfoMediaType.audio.rawValue
        centre.nowPlayingInfo = d
    }

    /// The `MediaPlayer` key for a field — the one thing the package tests
    /// cannot read, so it is a plain exhaustive switch.
    static func key(_ field: PlayerNowPlayingField) -> String {
        switch field {
        case .title: return MPMediaItemPropertyTitle
        case .artist: return MPMediaItemPropertyArtist
        case .album: return MPMediaItemPropertyAlbumTitle
        case .elapsed: return MPNowPlayingInfoPropertyElapsedPlaybackTime
        case .duration: return MPMediaItemPropertyPlaybackDuration
        case .rate: return MPNowPlayingInfoPropertyPlaybackRate
        case .defaultRate: return MPNowPlayingInfoPropertyDefaultPlaybackRate
        case .isLiveStream: return MPNowPlayingInfoPropertyIsLiveStream
        }
    }

    private static func object(_ value: PlayerNowPlayingValue) -> Any {
        switch value {
        case .text(let s): return s
        case .number(let n): return NSNumber(value: n)
        case .flag(let b): return NSNumber(value: b)
        }
    }

    public func setEnabled(_ commands: Set<PlayerRemoteCommand>) {
        wireIfNeeded()
        let centre = MPRemoteCommandCenter.shared()
        centre.playCommand.isEnabled = commands.contains(.play)
        centre.pauseCommand.isEnabled = commands.contains(.pause)
        centre.togglePlayPauseCommand.isEnabled = commands.contains(.togglePlayPause)
        centre.nextTrackCommand.isEnabled = commands.contains(.nextTrack)
        centre.previousTrackCommand.isEnabled = commands.contains(.previousTrack)
        centre.changePlaybackPositionCommand.isEnabled = commands.contains(.changePlaybackPosition)
        centre.skipForwardCommand.isEnabled = commands.contains(.skipForward)
        centre.skipBackwardCommand.isEnabled = commands.contains(.skipBackward)
        centre.changePlaybackRateCommand.isEnabled = commands.contains(.changePlaybackRate)
    }

    public func attachArtwork(path: String?, absolute: @escaping @Sendable (String) -> String) {
        // Only the house's own paths, fetched through the app's client
        // (R7-APP2-5, ``PlayerArtwork/Fetcher``): a full URL or a `//host`
        // in a cover value never reaches the network from here.
        guard let fetcher, let path = PlayerArtwork.lockScreenPath(path) else {
            artworkTask?.cancel()
            dropArtwork()
            return
        }
        // The key the miss memo and the "already on screen" check use: the
        // address the path names on the active server now.
        let url = absolute(path)
        // The same picture is not fetched twice: a plain no-op, because what is
        // on the lock screen is already this track's.
        guard artworkFor != url else { return }
        // A cover the server already said it has none of is not asked for
        // again (``PlayerArtwork/noteFailure(_:status:)``) — but the previous
        // track's sleeve has to come **off**. `publish()` merges into the
        // existing dictionary deliberately, so artwork survives a metadata
        // update; every no-artwork exit therefore has to clear it itself, or
        // track B plays under track A's cover.
        guard !PlayerArtwork.isMissing(url) else {
            artworkTask?.cancel()
            dropArtwork()
            return
        }
        artworkFor = url
        artworkTask?.cancel()
        artworkTask = Task { [weak self] in
            // Never a cached copy: the client keeps no HTTP cache, and a
            // cover can change inside its file with this path unchanged
            // (V058).
            let answer = await fetcher.fetch(path)
            guard !Task.isCancelled else { return }
            guard let answer, answer.status == 200 else {
                PlayerArtwork.noteFailure(url, status: answer?.status)
                self?.dropArtwork()
                return
            }
            let data = answer.data
            guard let image = UIImage(data: data) else { return }
            guard !Task.isCancelled else { return }
            // Bounds-respecting: the lock screen asks for the size it wants
            // and we draw into it, rather than handing over the original.
            let artwork = MPMediaItemArtwork(boundsSize: image.size) { size in
                let format = UIGraphicsImageRendererFormat()
                format.scale = 1
                return UIGraphicsImageRenderer(size: size, format: format).image { _ in
                    image.draw(in: CGRect(origin: .zero, size: size))
                }
            }
            var d = MPNowPlayingInfoCenter.default().nowPlayingInfo ?? [:]
            d[MPMediaItemPropertyArtwork] = artwork
            MPNowPlayingInfoCenter.default().nowPlayingInfo = d
        }
    }

    /// Take any artwork off the lock screen, and forget which cover is on it.
    ///
    /// Written back into `MPNowPlayingInfoCenter` rather than left to the next
    /// `publish()`, which merges and would keep the stale key.
    private func dropArtwork() {
        artworkFor = nil
        var d = MPNowPlayingInfoCenter.default().nowPlayingInfo ?? [:]
        d[MPMediaItemPropertyArtwork] = nil
        MPNowPlayingInfoCenter.default().nowPlayingInfo = d
    }

    private func wireIfNeeded() {
        guard !wired else { return }
        wired = true
        let centre = MPRemoteCommandCenter.shared()
        // The skip buttons say what they do: back 15, forward 30
        // (``PlayerRemoteCommands/skipBackSec``, `SessionMedia.kt:26-29`).
        // The lock screen draws the first interval in each list.
        centre.skipBackwardCommand.preferredIntervals = [NSNumber(value: PlayerRemoteCommands.skipBackSec)]
        centre.skipForwardCommand.preferredIntervals = [NSNumber(value: PlayerRemoteCommands.skipForwardSec)]
        // The remote command centre calls its handlers on the main thread, but
        // the closure's type is not isolated, so the hop is stated rather than
        // assumed by the compiler.
        func bind(_ command: MPRemoteCommand, _ which: PlayerRemoteCommand) {
            _ = command.addTarget { [weak self] event in
                let position = (event as? MPChangePlaybackPositionCommandEvent)?.positionTime
                return MainActor.assumeIsolated {
                    guard let handler = self?.handler else { return .commandFailed }
                    handler(which, position)
                    return .success
                }
            }
        }
        bind(centre.playCommand, .play)
        bind(centre.pauseCommand, .pause)
        bind(centre.togglePlayPauseCommand, .togglePlayPause)
        bind(centre.nextTrackCommand, .nextTrack)
        bind(centre.previousTrackCommand, .previousTrack)
        bind(centre.changePlaybackPositionCommand, .changePlaybackPosition)
        bind(centre.skipForwardCommand, .skipForward)
        bind(centre.skipBackwardCommand, .skipBackward)
        bind(centre.changePlaybackRateCommand, .changePlaybackRate)
    }
}
#endif

/// A publisher that records what it was told — the stand-in on macOS, and what
/// ``PlayerModel``'s tests read to assert the lock screen says the room's
/// title and not the phone's.
@MainActor
public final class RecordingNowPlayingPublisher: PlayerNowPlayingPublisher {
    public var handler: (@MainActor (PlayerRemoteCommand, Double?) -> Void)?
    public private(set) var published: [PlayerNowPlayingInfo?] = []
    public private(set) var enabled: Set<PlayerRemoteCommand> = []
    public private(set) var artworkPaths: [String?] = []

    public init() {}

    public var latest: PlayerNowPlayingInfo? { published.last ?? nil }

    public func publish(_ info: PlayerNowPlayingInfo?) { published.append(info) }

    public func setEnabled(_ commands: Set<PlayerRemoteCommand>) { enabled = commands }

    public func attachArtwork(path: String?, absolute: @escaping @Sendable (String) -> String) {
        artworkPaths.append(path)
    }
}
