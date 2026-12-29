import Foundation

/// The full player's panel tabs: Lyrics · Queue · Hide.
///
/// `android/.../ui/shell/player/PlayerSheetTabs.kt` (3cdd261b), the web's
/// `PlayerSheet`. **Android draws them in the mini player's sheet; this app
/// has no mini player**, and its Music `player` tab is the counterpart — the
/// one surface on the phone that is "the full player": transport, the words
/// and the queue. So the tabs are there (``MusicPlayerTabView``), in place of
/// the tab's fold-open lyrics section and the queue under it.
///
/// The web has an Equalizer tab too; the phone has no equalizer, so it has
/// none — the same call Android made ([[no-misleading-controls]]).
public enum MusicPlayerPanelTab: String, CaseIterable, Sendable {
    case lyrics
    case queue
    case hide

    public var label: String {
        switch self {
        case .lyrics: return "lyrics"
        case .queue: return "queue"
        case .hide: return "hide"
        }
    }

    /// The tab's accessibility identifier, so a UI case can reach it without
    /// colliding with the lyrics panel's own words or the queue's header.
    public var identifier: String { "music-player-panel-\(rawValue)" }
}

/// The tab picked last, kept for this run of the app — Android's
/// `SheetTabMemory`; the web keeps it for the browser tab's session.
@MainActor
public enum MusicPlayerPanelMemory {
    public static var picked: MusicPlayerPanelTab?
}

/// `PlayerSheetTabs.kt`'s rules, pure.
public enum MusicPlayerPanel {

    /// The tabs offered: Lyrics only for a song that can have them — a library
    /// track whose words this viewer may read.
    public static func tabs(lyricsTab: Bool) -> [MusicPlayerPanelTab] {
        lyricsTab ? [.lyrics, .queue, .hide] : [.queue, .hide]
    }

    /// Which panel shows (the web's `playerSheetTab`, minus the Equalizer).
    ///
    /// - `shown`: the tab this open player has settled on (``settled``). It
    ///   stays through every song — even Lyrics on a song with none found,
    ///   which then says so: **skipping a song moves nothing the person did
    ///   not touch.** (It used to be a tab picked *for one song*, and the
    ///   next song fell back to a default of its own: Queue, Lyrics, Queue
    ///   again on every Next, 2026-12-24.)
    /// - a song that cannot have lyrics at all (radio, a podcast) has no
    ///   Lyrics tab, so the Queue shows for as long as it plays — and Lyrics
    ///   is back for the next song that has some;
    /// - else the session's `picked` while it still applies: Hide and Queue
    ///   always do, Lyrics while the song has some (or they are still
    ///   loading);
    /// - else the default: Lyrics when the song has them, otherwise the Queue.
    public static func choose(
        shown: MusicPlayerPanelTab?,
        picked: MusicPlayerPanelTab?,
        lyricsTab: Bool,
        lyricsFound: Bool,
        lyricsLoading: Bool
    ) -> MusicPlayerPanelTab {
        if let shown { return shown == .lyrics && !lyricsTab ? .queue : shown }
        let withLyrics = lyricsTab && (lyricsFound || lyricsLoading)
        if picked == .hide || picked == .queue, let picked { return picked }
        if withLyrics { return .lyrics }
        return .queue
    }

    /// What the open player holds on to after showing `tab`: what it already
    /// held, else `tab` once it is an answer. While the first song's lyrics
    /// are still loading the default is only a guess, so nothing is held yet.
    public static func settled(
        shown: MusicPlayerPanelTab?,
        tab: MusicPlayerPanelTab,
        lyricsLoading: Bool
    ) -> MusicPlayerPanelTab? {
        if let shown { return shown }
        return lyricsLoading && tab == .lyrics ? nil : tab
    }

    /// Whether an answer has words to show: timed lines or plain text
    /// (`lyricsFound`). Instrumental, "still looking" and "none" are not.
    public static func lyricsFound(_ state: MusicLyricsState?) -> Bool {
        switch state {
        case .some(.timed), .some(.plain): return true
        default: return false
        }
    }
}

/// The panel the open full player is on: what its view holds in `@State`, with
/// the rules in ``MusicPlayerPanel``.
public struct MusicPlayerPanelState: Equatable, Sendable {

    public private(set) var shown: MusicPlayerPanelTab?

    public init(shown: MusicPlayerPanelTab? = nil) { self.shown = shown }

    public func tab(
        picked: MusicPlayerPanelTab?,
        lyricsTab: Bool,
        lyricsFound: Bool,
        lyricsLoading: Bool
    ) -> MusicPlayerPanelTab {
        MusicPlayerPanel.choose(
            shown: shown, picked: picked, lyricsTab: lyricsTab,
            lyricsFound: lyricsFound, lyricsLoading: lyricsLoading
        )
    }

    /// The person tapped a tab: the only thing that moves it.
    public mutating func pick(_ tab: MusicPlayerPanelTab) { shown = tab }

    /// What was drawn is now the answer (see ``MusicPlayerPanel/settled``).
    public mutating func settle(on tab: MusicPlayerPanelTab, lyricsLoading: Bool) {
        shown = MusicPlayerPanel.settled(shown: shown, tab: tab, lyricsLoading: lyricsLoading)
    }
}
