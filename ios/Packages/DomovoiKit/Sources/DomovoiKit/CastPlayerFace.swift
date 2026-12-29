import Foundation

// While this phone casts to a room, the full Player tab describes the song the
// ROOM is playing: its title, its cover, its clock and the queue row marked as
// playing. The phone's own `index` is only where the phone's queue was when it
// was sent (and what a hand-back starts from), because the room advances on
// its own — Next, Previous, a natural end, a change by voice or from another
// device.
//
// Android's `CastPlanner.playingRow` / `showsLive` and the dashboard's
// `_roomRow` / `_roomHeard` (PR #253), over this app's types. Pure, so the
// rules are tests and not a Simulator's.

/// The library entry the room's song is, by `trackID`; by title only for a
/// reading that names no track (`CastPlan.kt` `isRoomSong`).
func isRoomSong(_ item: MusicPlayerItem?, title: String?, trackID: Int64?) -> Bool {
    guard let item, item.kind == .library else { return false }
    if let trackID { return item.trackID == trackID }
    guard let title, !title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return false }
    return item.title == title
}

/// The row holding the room's song: `index` itself or the first after it,
/// else the last before it (the room went back); -1 when no library row is it
/// (`CastPlan.kt` `roomRow`).
func roomRow(in queue: [MusicPlayerItem], index: Int, title: String?, trackID: Int64?) -> Int {
    guard !queue.isEmpty else { return -1 }
    let from = min(max(index, 0), queue.count - 1)
    for at in from..<queue.count where isRoomSong(queue[at], title: title, trackID: trackID) {
        return at
    }
    for at in stride(from: from - 1, through: 0, by: -1)
    where isRoomSong(queue[at], title: title, trackID: trackID) {
        return at
    }
    return -1
}

/// The queue row to mark as playing while casting: the one holding the room's
/// song, so the list and the title name the same one. `index` before the room
/// has been read, and for a station the phone sent there; -1 (no row) when the
/// room plays a song the queue does not hold (`CastPlanner.playingRow`).
public func castPlayingRow(
    queue: [MusicPlayerItem],
    index: Int,
    remote: MusicRemoteNowPlaying?
) -> Int {
    guard let remote, roomNamesASong(remote) else { return index }
    if queue.indices.contains(index), queue[index].kind != .library, remote.trackID == nil {
        return index
    }
    return roomRow(in: queue, index: index, title: remote.title, trackID: remote.trackID)
}

private func roomNamesASong(_ remote: MusicRemoteNowPlaying) -> Bool {
    remote.trackID != nil || !(remote.title ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
}

/// What the full Player tab's head, clock and queue draw.
public struct CastPlayerFace: Equatable, Sendable {

    /// The title, or nil when nothing names the song (the view says "unknown").
    public let title: String?
    public let artist: String?
    public let album: String?

    /// The library track whose cover is drawn: the phone's own entry when not
    /// casting, the room's song while casting, nil when the room has not said.
    public let coverTrackID: Int64?

    /// The room's clock, taken from the same reading as the title; nil when the
    /// phone is not casting or the room has not been read (the phone's own
    /// position is then the clock).
    public let roomElapsedSec: Double?

    /// The song's length: the room's while casting, else the entry's own.
    public let durationSec: Double

    /// The queue row marked as playing; -1 when the room's song is not in the
    /// phone's queue.
    public let playingRow: Int

    /// Whether a usable reading of the room being cast to is what this shows.
    public let fromRoom: Bool

    /// The clock's end reads "live": the room is on a stream with no length.
    public let isLive: Bool
}

/// The face for the full Player tab.
///
/// A reading **for another room** is not this cast's (the same rule as
/// ``miniPlayerFace(current:castingTo:remote:isPlaying:positionSec:)``): it is
/// treated as no reading. A reading that names no song is no reading either.
public func castPlayerFace(
    queue: [MusicPlayerItem],
    index: Int,
    castingTo: String?,
    remote: MusicRemoteNowPlaying?
) -> CastPlayerFace {
    let current = queue.indices.contains(index) ? queue[index] : nil
    func phone(coverHidden: Bool) -> CastPlayerFace {
        CastPlayerFace(
            title: current?.title,
            artist: current?.artist,
            album: current?.album,
            coverTrackID: coverHidden ? nil : current?.coverTrackID,
            roomElapsedSec: nil,
            durationSec: current?.durationSec ?? 0,
            playingRow: index,
            fromRoom: false,
            isLive: false
        )
    }
    guard let room = castingTo else { return phone(coverHidden: false) }
    // No cover until the room has been read: what the phone last queued may not
    // be what the room plays.
    guard let reading = remote.flatMap({ $0.roomID == room ? $0 : nil }), roomNamesASong(reading) else {
        return phone(coverHidden: true)
    }
    let row = castPlayingRow(queue: queue, index: index, remote: reading)
    // A station sent to the room is still that station, in its stream's own
    // words when it has some.
    let stationSent = row == index && current != nil && current?.kind != .library && reading.trackID == nil
    let held = queue.indices.contains(row) && !stationSent ? queue[row] : nil
    func words(_ s: String?) -> String? {
        guard let s, !s.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
        return s
    }
    let length = reading.durationSec.flatMap { $0 > 0 && $0.isFinite ? $0 : nil }
    let base = stationSent ? current : held
    return CastPlayerFace(
        title: words(reading.title) ?? base?.title,
        artist: words(reading.artist) ?? base?.artist,
        album: base?.album,
        coverTrackID: reading.trackID ?? (held?.kind == .library ? held?.coverTrackID : nil),
        roomElapsedSec: reading.elapsedSec.isFinite ? max(reading.elapsedSec, 0) : 0,
        durationSec: length ?? held?.durationSec ?? 0,
        playingRow: row,
        fromRoom: true,
        isLive: reading.trackID == nil && length == nil
    )
}

/// Which room readings may be shown: those asked for **after** the newest one
/// shown, and after the last press that changed what the room plays.
///
/// A poll is on the wire for as long as the network takes. A skip made while it
/// is out is answered and read again; the poll then lands and, applied, would
/// put the song before the skip back under the new title. Readings are
/// numbered as they are **asked for**: one asked before the newest applied, or
/// before a press, is dropped (the dashboard's `roomReadRef`).
public struct RoomReadOrder: Equatable, Sendable {
    private var asked = 0
    private var applied = 0

    public init() {}

    /// A reading is about to be asked for. Take its number first, before the
    /// request leaves.
    public mutating func ask() -> Int {
        asked += 1
        return asked
    }

    /// Whether the reading numbered `seq` may be shown; if so, it is the newest.
    public mutating func accept(_ seq: Int) -> Bool {
        guard seq > applied else { return false }
        applied = seq
        return true
    }

    /// Something changed what the room plays (a button, a row picked, a poll
    /// stopped): everything on the wire now is older than that and is dropped.
    public mutating func pressed() {
        applied = asked
    }
}
