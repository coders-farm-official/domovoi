import Foundation

/// The queue list follows the song playing (`PlayerSheetLayout.kt`'s
/// `queueScrollTarget` and `queueFollows`, #244): on a skip, the playing row
/// is brought into view — unless the person has scrolled the list, in which
/// case it stays where they put it.
///
/// A scroll by hand stops the following until the queue is shown again, or
/// until the list has been left alone for ``pauseSec`` (Android resumes on
/// the tab alone; a person who scrolled, read, and put the phone down should
/// not come back to a list that never follows again).
public struct MusicQueueFollow: Equatable, Sendable {

    /// Rows of context kept above the playing one when the list moves to it.
    public static let rowsAbove = 1

    /// How long a list left alone after a scroll stays where it was put.
    public static let pauseSec: TimeInterval = 20

    /// When the person last touched the list, or nil if they have not since it
    /// was shown.
    public private(set) var touchedAt: Date?

    public init() {}

    /// The person scrolled the list, or has a finger on it.
    public mutating func userScrolled(at now: Date) { touchedAt = now }

    /// The queue came back on screen (its tab shown again): following resumes.
    public mutating func shownAgain() { touchedAt = nil }

    /// Whether the list may move to the playing row now: it is not already in
    /// full view, the person has not scrolled it lately, and nothing is
    /// holding it still (`blocked`: a row being dragged, or the queue's
    /// search box in focus — the shared rule of #246).
    ///
    /// This only says **eligible**. It is asked at a song change and never
    /// from a timer, so 20 s untouched makes the list eligible and the next
    /// song change is what moves it.
    public func follows(inView: Bool, blocked: Bool = false, at now: Date) -> Bool {
        guard !inView, !blocked else { return false }
        guard let touchedAt else { return true }
        return now.timeIntervalSince(touchedAt) >= Self.pauseSec
    }

    /// The row to put at the top of the list so the playing one is in view,
    /// among the rows drawn (0 = the first). Near the top the list stays at the
    /// top.
    public static func scrollRow(playingRow: Int) -> Int {
        playingRow <= rowsAbove + 1 ? 0 : playingRow - rowsAbove
    }

    /// The playing row among the rows drawn, or nil when the playing entry is
    /// not one of them (an Up next pick, which has a section of its own).
    public static func playingRow(rows: [Int], index: Int) -> Int? {
        rows.firstIndex(of: index)
    }
}

/// What a cover box draws between two songs: the last picture, until the
/// next one has loaded (`CoverImage.kt`'s `holdLast`, #244).
public enum MusicCoverHold {

    /// `now` is what the store knows of the cover asked for; `held` the last
    /// picture this box drew. A picture that is there, and a settled "this
    /// track has none", are drawn as they are; a cover still loading (or one
    /// that failed) keeps the last picture instead of the placeholder.
    public static func shown(now: MusicCover?, held: MusicCover?) -> MusicCover? {
        switch now {
        case .some(.image), .some(.absent): return now
        case .none, .some(.loading), .some(.failed):
            if case .some(.image) = held { return held }
            return now
        }
    }

    /// The picture to hold on to after drawing `drawn`: an image, else what was
    /// held. A track with no cover forgets it (Android's `if (!ask) last = null`),
    /// so a later load does not bring back a cover from two songs ago.
    public static func held(after drawn: MusicCover?, was held: MusicCover?) -> MusicCover? {
        switch drawn {
        case .some(.image): return drawn
        case .some(.absent): return nil
        default: return held
        }
    }
}
