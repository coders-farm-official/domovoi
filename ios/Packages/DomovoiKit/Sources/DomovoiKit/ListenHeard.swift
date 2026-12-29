import Foundation
import Observation

// ===========================================================================
// Where the room's song is AS THIS PHONE HEARS IT (1.6.2, listening along)
// ===========================================================================
//
// For the lyrics of listening along: Android's `ListenHeard.kt` and the
// dashboard's `readRoom` (`web/static/player.jsx`). The stream runs a second
// or three behind the rooms, so the room's `elapsed_sec` less what the phone
// has received but not yet played (``ListenAlongAudio/aheadMs``) is where the
// music in the person's ear is. Pure, with the clock passed in, so every rule
// here is a test with no sleeps.

/// One reading: at ``readAtMs`` (``TokenHealth/monotonicMs()``) the phone was
/// hearing ``positionSec`` of ``trackID`` (nil: not a library song, so no
/// lyrics), running on if ``playing``.
///
/// ``measured``: some reading of this session knew how far behind the phone
/// is. The lyrics' timing nudge is kept apart from the room's own cast nudge
/// then, because the delay is already taken off (``ListenHeardRules/nudgeKey(room:measured:)``).
public struct HeardReading: Equatable, Sendable {
    public let trackID: Int64?
    public let positionSec: Double
    public let readAtMs: Int64
    public let playing: Bool
    public let durationSec: Double?
    public let measured: Bool

    public init(
        trackID: Int64?, positionSec: Double, readAtMs: Int64, playing: Bool,
        durationSec: Double?, measured: Bool
    ) {
        self.trackID = trackID
        self.positionSec = positionSec
        self.readAtMs = readAtMs
        self.playing = playing
        self.durationSec = durationSec
        self.measured = measured
    }
}

/// How far behind the stream the phone is, steadied: the player's buffer
/// swings between one and two seconds, so the middle of the last few samples
/// is used and a line doesn't hop back and forth (Android's `HeardLag`).
public struct HeardLag: Sendable {
    /// How many samples are kept.
    public static let keep = 5
    /// A buffer longer than this isn't believed (a bad reading, not a lag).
    public static let maxAheadMs: Int64 = 30_000

    private var samples: [Int64] = []

    public init() {}

    /// Forget them: another stream.
    public mutating func reset() { samples.removeAll() }

    /// Adds `aheadMs` (ignored when unknown or not believable) and gives the
    /// middle one in seconds; nil when nothing was ever known.
    public mutating func add(_ aheadMs: Int64?) -> Double? {
        if let aheadMs, aheadMs >= 0, aheadMs < Self.maxAheadMs {
            samples.append(aheadMs)
            if samples.count > Self.keep { samples.removeFirst(samples.count - Self.keep) }
        }
        guard !samples.isEmpty else { return nil }
        return Double(samples.sorted()[samples.count / 2]) / 1000
    }
}

public enum ListenHeardRules {

    /// The reading after `before`, from the room's `trackID` at `elapsedSec`,
    /// with the phone `behindSec` behind (nil: unknown, taken as none).
    ///
    /// A paused room has nothing left on the way, so nothing is taken off.
    /// When the room has just gone to another song and the phone is still
    /// hearing the end of the last one, the last one is kept.
    public static func next(
        before: HeardReading?,
        trackID: Int64?,
        state: String,
        elapsedSec: Double?,
        durationSec: Double?,
        behindSec: Double?,
        nowMs: Int64
    ) -> HeardReading {
        let playing = state == "play"
        let at = (elapsedSec ?? 0) - (playing ? (behindSec ?? 0) : 0)
        if let before, playing, before.playing, before.trackID != trackID, at < 0 { return before }
        let position = max(at, 0)
        // Still paused at the same place: the same reading, so nothing that
        // watches the listening state is woken for it.
        if let before, !playing, !before.playing, before.trackID == trackID,
           before.positionSec == position, before.durationSec == durationSec {
            return before
        }
        return HeardReading(
            trackID: trackID,
            positionSec: position,
            readAtMs: nowMs,
            playing: playing,
            durationSec: durationSec,
            measured: before?.measured == true || behindSec != nil
        )
    }

    /// The anchor the lyrics of `trackID` run from while listening along; nil
    /// when the phone isn't hearing that song. Nothing runs while the room is
    /// paused or the stream is being opened again.
    public static func anchor(
        _ heard: HeardReading?, trackID: Int64, roomPlaying: Bool, reconnecting: Bool
    ) -> MusicLyricsAnchor? {
        guard let heard, heard.trackID == trackID else { return nil }
        return MusicLyricsAnchor(
            positionSec: heard.positionSec,
            atMs: heard.readAtMs,
            playing: heard.playing && roomPlaying && !reconnecting,
            durationSec: heard.durationSec
        )
    }

    /// Which stored timing nudge listening along's lyrics use: its own
    /// (`listening:<room>`) once the stream's delay is known and taken off,
    /// the room's own cast nudge until then (the web's `nudgeKey`).
    public static func nudgeKey(room: String, measured: Bool) -> String {
        measured ? "listening:\(room)" : room
    }
}

/// When the listening-along bar offers its **Lyrics** button (Android's
/// `ListenAlongBar`): for a library song whose lyrics the house will give
/// this phone. A stream or a file outside the library, or a house (or a
/// phone) that gives none, gets no button.
public enum ListenLyricsRules {

    /// Whether the offer stands after `result` (nil: not answered yet).
    ///
    /// A **definite** answer decides: a doc, even one with no lyrics (the view
    /// says so), keeps the button; a refusal hides it. A **failed** read
    /// (network, 5xx, timeout) decides nothing, so what was known holds and
    /// the read is asked again (``isDefinite(_:)``).
    public static func offered(was previous: Bool, result: MusicLyricsResult?) -> Bool {
        guard let result, isDefinite(result) else { return previous }
        return result != .hidden
    }

    /// How long to wait before asking again after the `failures`-th failed
    /// read of one song: at once for the first (the poll's own interval is
    /// already 3 s), then 6, 12 and 30 s, and 30 s from there on.
    public static func retryDelayMs(failures: Int) -> Int64 {
        switch failures {
        case ..<2: return 0
        case 2: return 6_000
        case 3: return 12_000
        default: return 30_000
        }
    }

    /// Whether `result` is the house's answer rather than a read that failed.
    public static func isDefinite(_ result: MusicLyricsResult) -> Bool {
        result != .failed
    }

    /// Whether the button is drawn.
    public static func showsButton(trackID: Int64?, offered: Bool) -> Bool {
        trackID != nil && offered
    }
}

/// What the listening-along bar knows about whether to offer **Lyrics**.
///
/// Asked once per song, and again on every now-playing read (and so every
/// heartbeat) until the house has given a definite answer for that song: a
/// failed read is not an answer, so it never hides the button for the rest of
/// the song.
@MainActor
@Observable
public final class ListenLyricsOffer {

    public private(set) var offered = false
    /// The song `offered` is about: the button never shows on another song's answer.
    private var askedTrack: Int64?
    private var settledTrack: Int64?
    private var failures = 0
    private var notBeforeMs: Int64 = 0
    private let clock: @Sendable () -> Int64

    public init(clock: @Sendable @escaping () -> Int64 = TokenHealth.monotonicMs) {
        self.clock = clock
    }

    /// Whether the button is drawn for `trackID`: hidden until this song has
    /// a definite answer.
    public func shows(trackID: Int64?) -> Bool {
        ListenLyricsRules.showsButton(trackID: trackID, offered: offered && askedTrack == trackID)
    }

    /// Ask about `trackID` (nil: a stream or a file outside the library, so
    /// nothing to ask). A track already answered is not asked again.
    public func refresh(trackID: Int64?, store: MusicLyricsStore) async {
        guard let trackID else { return }
        if askedTrack != trackID {
            // Another song: nothing is known of it yet.
            askedTrack = trackID
            offered = false
            settledTrack = nil
            failures = 0
            notBeforeMs = 0
        }
        guard settledTrack != trackID else { return }
        // A failing endpoint is asked for at the back-off times, not on every
        // now-playing read all song long.
        guard clock() >= notBeforeMs else { return }
        let result = await store.forTrack(trackID)
        guard !Task.isCancelled else { return }
        // The song changed while this read was out: its answer is not this
        // song's, and the newer ask owns the state now.
        guard askedTrack == trackID else { return }
        settle(trackID, result)
    }

    /// Take the answer in: a synchronous method, so the counters aren't
    /// changed in place inside the `async` refresh after its `await`.
    private func settle(_ trackID: Int64, _ result: MusicLyricsResult) {
        offered = ListenLyricsRules.offered(was: offered, result: result)
        if ListenLyricsRules.isDefinite(result) {
            settledTrack = trackID
            failures = 0
        } else {
            failures += 1
            notBeforeMs = clock() + ListenLyricsRules.retryDelayMs(failures: failures)
        }
    }
}
