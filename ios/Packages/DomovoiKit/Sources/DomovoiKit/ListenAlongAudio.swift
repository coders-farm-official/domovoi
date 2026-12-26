#if os(iOS)
import AVFoundation
import Foundation

/// The room's live MP3 stream on this phone: one `AVPlayer` with a short
/// forward buffer, so the phone is about the rooms' own buffer behind them
/// and no more (LISTEN-ALONG.md §3: "iOS `preferredForwardBufferDuration`
/// ~1–2 s").
///
/// * **Starts at once** (`automaticallyWaitsToMinimizeStalling = false`):
///   waiting to build a cushion is exactly the lag this must not add.
/// * **A stall is a drop.** A live stream that stalled and then resumed
///   would carry the stall as extra lag for the rest of the song; starting
///   it again (``ListenAlongModel``'s reconnect) comes back at the live
///   edge.
/// * **Never a seek.** There is nothing to seek in a live stream; everyone
///   hears the same moment.
/// * An interruption (a call, Siri) pauses it; when it ends the stream starts
///   again from now.
///
/// Background playback is the `audio` background mode (`project.yml`) and the
/// `.playback` session ``ListenAlongModel`` activates; while this plays, iOS
/// keeps the app running, which is what keeps the heartbeat going.
@MainActor
public final class AVListenAlongAudio: ListenAlongAudio {

    /// Seconds the player may buffer ahead.
    public static let forwardBufferSec: TimeInterval = 1.5

    public var onDropped: (@MainActor () -> Void)?
    public var onPlaying: (@MainActor () -> Void)?

    private let player = AVPlayer()
    private var itemObservers: [NSObjectProtocol] = []
    private var statusObservation: NSKeyValueObservation?
    private var controlObservation: NSKeyValueObservation?
    private var interruption: NSObjectProtocol?
    private var active = false

    public init() {
        player.automaticallyWaitsToMinimizeStalling = false
        controlObservation = player.observe(\.timeControlStatus, options: [.new]) { [weak self] player, _ in
            let playing = player.timeControlStatus == .playing
            Task { @MainActor in
                guard let self, self.active, playing else { return }
                self.onPlaying?()
            }
        }
        interruption = NotificationCenter.default.addObserver(
            forName: AVAudioSession.interruptionNotification, object: nil, queue: .main
        ) { [weak self] note in
            let raw = note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt
            let ended = raw.flatMap(AVAudioSession.InterruptionType.init(rawValue:)) == .ended
            Task { @MainActor in
                guard let self, self.active, ended else { return }
                self.dropped()
            }
        }
    }

    public func start(_ url: URL) {
        clearItem()
        active = true
        let item = AVPlayerItem(url: url)
        item.preferredForwardBufferDuration = Self.forwardBufferSec
        statusObservation = item.observe(\.status, options: [.new]) { [weak self] item, _ in
            let failed = item.status == .failed
            Task { @MainActor in
                guard failed else { return }
                self?.dropped()
            }
        }
        let centre = NotificationCenter.default
        for name in [
            AVPlayerItem.failedToPlayToEndTimeNotification,
            AVPlayerItem.didPlayToEndTimeNotification,
            AVPlayerItem.playbackStalledNotification,
        ] {
            itemObservers.append(centre.addObserver(forName: name, object: item, queue: .main) { [weak self] _ in
                Task { @MainActor in self?.dropped() }
            })
        }
        player.replaceCurrentItem(with: item)
        player.play()
    }

    /// What the player has received and not yet played: the end of the
    /// buffered range the playhead is in, less the playhead. Nil when the
    /// player can't say (nothing loaded, or no range holds the playhead).
    public var aheadMs: Int64? {
        guard active, let item = player.currentItem else { return nil }
        let now = item.currentTime()
        guard now.isValid, !now.isIndefinite else { return nil }
        for value in item.loadedTimeRanges {
            let range = value.timeRangeValue
            guard range.isValid, CMTimeRangeContainsTime(range, time: now) else { continue }
            let ahead = CMTimeGetSeconds(CMTimeSubtract(CMTimeRangeGetEnd(range), now))
            guard ahead.isFinite, ahead >= 0 else { return nil }
            // Clamped before the conversion: a bad range must not overflow it
            // (the lag ignores anything at or past the cap anyway).
            return Int64((min(ahead, Double(HeardLag.maxAheadMs) / 1000) * 1000).rounded())
        }
        return nil
    }

    public func stop() {
        active = false
        clearItem()
        player.pause()
        player.replaceCurrentItem(with: nil)
    }

    private func dropped() {
        guard active else { return }
        clearItem()
        player.pause()
        player.replaceCurrentItem(with: nil)
        onDropped?()
    }

    private func clearItem() {
        statusObservation?.invalidate()
        statusObservation = nil
        for token in itemObservers { NotificationCenter.default.removeObserver(token) }
        itemObservers = []
    }
}
#endif
