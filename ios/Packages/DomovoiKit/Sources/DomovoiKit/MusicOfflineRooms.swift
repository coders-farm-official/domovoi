import Foundation

// MARK: - rooms with no device connected (MUS-17/21, 1.6.0)
//
// Music offered Play in a room while every room was offline, and the song
// went to a speaker nobody hears. Android a128ef06 (`PlayOn.kt`
// `offlineRooms`, `playableRooms`): Music, its sheets, "Play on…", the room
// queue's "play now" and Stations' "play in a room" leave out a room with no
// device connected (`GET /api/rooms`). A room is left out only on the
// server's word: while that read hasn't answered, or failed (an older server
// has no `/api/rooms`), none is.

public extension MusicPage {

    /// The rooms `GET /api/rooms` lists with none of their devices connected.
    /// Nil (no answer): none.
    static func offlineRooms(_ doc: HouseRoomsDoc?) -> Set<String> {
        guard let doc else { return [] }
        return Set(doc.rooms.filter { room in
            !room.roomID.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                && !room.satellites.contains(where: \.connected)
        }.map(\.roomID))
    }

    /// The rooms a Play may go to: `rooms` without the ones `offline` names.
    static func playableRooms(_ rooms: [String], offline: Set<String>) -> [String] {
        rooms.filter { !offline.contains($0) }
    }
}

public extension MusicStrings {
    /// An offline room's card, where "play something" would be: why not.
    static func roomOffline(_ room: String) -> String {
        "\(room) is offline: no device there is connected, so nothing can play"
    }

    /// Said where a room Play would be, when rooms exist but none is online.
    static let noRoomOnline = "no rooms online: a room's device has to be connected to play there"
}

/// ``MusicPage/offlineRooms(_:)``, read and kept fresh as the rooms come and
/// go (``RoomsModel/houseRoomEvents``). One per surface that offers a Play in
/// a room; it reads while its owner does. The read never raises or clears the
/// pairing screen: it is a side read, and its failure only means no room is
/// left out.
@MainActor
public final class OfflineRooms {

    public let read: ApiRead<HouseRoomsDoc>

    public init(container: AppContainer) {
        let client = container.client
        read = ApiRead(in: container, eventTypes: RoomsModel.houseRoomEvents) {
            try await client.getUntracked(RoomsApi.houseRooms, as: HouseRoomsDoc.self)
        }
    }

    /// The rooms no device is connected in: none without the server's word.
    public var names: Set<String> {
        read.error != nil ? [] : MusicPage.offlineRooms(read.data)
    }

    public func refresh() { read.refresh() }
    public func stop() { read.stop() }
    public func received(_ event: StateEvent) { read.received(event) }
    public func serverChanged() { read.serverChanged() }
}
