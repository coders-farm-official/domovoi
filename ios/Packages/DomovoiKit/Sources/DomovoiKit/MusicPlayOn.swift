import Foundation
import Observation

// ===========================================================================
// "Play on…" (1.5.0, core-0087/0088): the labelled cast control on every
// full player surface
// ===========================================================================
//
// The owner couldn't find how to send his phone's queue to a room: the cast
// control was an unlabelled icon in Music → Player's control row, and the
// mini player's sheet had none at all. Every full player surface now has one
// labelled button by the transport: "Play on…", or "Playing on <room>" while
// casting. It opens the rooms plus "this phone".
//
// **No misleading controls.** It is drawn only while there is a room to
// send the queue to, or while casting (so the phone can be picked again).
// A house that is not answering offers no rooms. A queue nothing in which a
// room can play still shows the button, with the rooms greyed and the reason
// said in the menu (Android's `showsPlayOn` and `PlayOnButton`, word for
// word in behaviour).

/// The words (the Android app and the web say the same).
public enum MusicPlayOnStrings {
    /// The button while this phone plays its own queue.
    public static let playOn = "Play on…"
    /// The button while the queue is cast to `room`.
    public static func playingOn(_ room: String) -> String { "Playing on \(room)" }
    /// The menu's first entry: this phone, the player's own speaker.
    public static let thisPhone = "this phone"
    /// VoiceOver's hint on the button.
    public static let hint = "Choose where this phone's queue plays"
}

/// What the "Play on…" button draws, or nil for no button.
public struct MusicPlayOnMenu: Equatable, Sendable {
    /// The button's words: ``MusicPlayOnStrings/playOn`` or
    /// ``MusicPlayOnStrings/playingOn(_:)``.
    public let label: String
    /// The room the queue plays in now, nil for this phone.
    public let castingTo: String?
    /// The rooms the menu offers, in the house's order; the one being cast
    /// to is ticked.
    public let rooms: [String]
    /// Why no room can take this queue (``MusicCastPlanner/refusal(_:)``):
    /// said in the menu, with the rooms greyed. Nil when they can.
    public let refusal: String?

    public var isCasting: Bool { castingTo != nil }
}

public enum MusicPlayOn {

    /// The button for a player in this state, or nil when there is nothing it
    /// could do (Android's `showsPlayOn`).
    ///
    /// - Parameters:
    ///   - castingTo: the room the phone's queue is cast to, nil while it
    ///     plays here.
    ///   - rooms: the rooms the house reported, already empty when the house
    ///     is not answering (``PlayOnRooms/rooms``).
    ///   - refusal: why no room can play this queue, or nil.
    public static func menu(
        castingTo: String?,
        rooms: [String],
        refusal: String? = nil
    ) -> MusicPlayOnMenu? {
        guard castingTo != nil || !rooms.isEmpty else { return nil }
        let label = castingTo.map(MusicPlayOnStrings.playingOn) ?? MusicPlayOnStrings.playOn
        return MusicPlayOnMenu(label: label, castingTo: castingTo, rooms: rooms, refusal: refusal)
    }

    /// The rooms a now-playing read offers: its rooms when the newest read
    /// answered, none while the house isn't answering (a stale list would
    /// offer rooms the phone cannot reach). A room with no device connected
    /// (`offline`, MUS-17/21) is no place to send the queue.
    public static func rooms(_ nowPlaying: [NowPlayingRoom]?, failed: Bool, offline: Set<String> = []) -> [String] {
        guard !failed, let nowPlaying else { return [] }
        return MusicPage.playableRooms(MusicPage.castRooms(nowPlaying), offline: offline)
    }
}

/// The house's rooms for a player surface that has no Music page of its own
/// under it — the mini player's sheet. One `GET /api/music/now-playing` while
/// the sheet is up (and again on the house's push), nothing while it is not.
@MainActor
@Observable
public final class PlayOnRooms {

    public let nowPlaying: ApiRead<[NowPlayingRoom]>
    /// The rooms with no device connected (MUS-17/21).
    public let offline: OfflineRooms

    private let container: AppContainer
    private var eventSink: Int?

    public init(container: AppContainer) {
        self.container = container
        let client = container.client
        nowPlaying = ApiRead(in: container, eventTypes: MusicModel.nowPlayingEvents) {
            try await client.get("/api/music/now-playing", as: [NowPlayingRoom].self)
        }
        offline = OfflineRooms(container: container)
    }

    /// The rooms to offer (``MusicPlayOn/rooms(_:failed:)``).
    public var rooms: [String] {
        MusicPlayOn.rooms(nowPlaying.data, failed: nowPlaying.error != nil, offline: offline.names)
    }

    /// The sheet is up.
    public func start() {
        if eventSink == nil {
            eventSink = container.onStateEvent { [weak self] event in
                Task { @MainActor in
                    self?.nowPlaying.received(event)
                    self?.offline.received(event)
                }
            }
        }
        nowPlaying.refresh()
        offline.refresh()
    }

    /// The sheet is gone.
    public func stop() {
        if let eventSink {
            container.removeStateEventSink(eventSink)
            self.eventSink = nil
        }
        nowPlaying.stop()
        offline.stop()
    }
}
