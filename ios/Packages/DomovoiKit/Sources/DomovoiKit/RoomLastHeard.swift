import Foundation
import Synchronization

// ---------------------------------------------------------------------------
// When a room was last heard from (1.5.1, owner 2026-12-02).
//
// The core stalled for a few minutes and every Home card read "last seen 37d
// ago", with "0 online · 4 offline", though all four rooms had been heard
// moments before. Two causes: the card showed `last_connected_at`, which only
// moves when the room's MPD row is (re)allocated, and while the core is down
// the web backend reads EVERY room as offline. The web's fix is `585afef71`
// (`web/static/home.jsx` `HomeLastSeen` and the status line); this is the
// phone's.
// ---------------------------------------------------------------------------

/// The newest of some server timestamps, as the stamp that was given.
///
/// Blank stamps count as absent. A stamp that does not parse loses to any
/// that does, and is answered only when nothing parses, so a garbled time
/// still reads as an unknown time (an em dash) rather than "never connected".
public func newestStamp(_ stamps: [String?]) -> String? {
    var best: (ms: Int64, stamp: String)?
    var unreadable: String?
    for stamp in stamps {
        guard let stamp, !stamp.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { continue }
        guard let ms = isoMs(stamp) else {
            if unreadable == nil { unreadable = stamp }
            continue
        }
        if best == nil || ms > best!.ms { best = (ms, stamp) }
    }
    return best?.stamp ?? unreadable
}

/// Epoch milliseconds as a UTC ISO 8601 stamp (`2026-12-02T10:00:00Z`), the
/// shape ``parseInstant(_:)`` reads back.
public func isoStamp(ms: Int64) -> String {
    let format = ISO8601DateFormatter()
    format.formatOptions = [.withInternetDateTime]
    format.timeZone = TimeZone(identifier: "UTC")
    return format.string(from: Date(timeIntervalSince1970: Double(ms) / 1000))
}

/// When this phone last saw each room online, from rooms reads made while the
/// core answered: the web's `HOME_SEEN_ONLINE`.
///
/// Kept in memory only, per server and per room, for the life of the app
/// (``AppContainer/roomsSeenOnline``), so leaving Home and coming back keeps
/// it. A read made while the core is down says nothing here: the web backend
/// then reads every room as offline, so only a read the core answered says a
/// room is online.
public final class RoomsSeenOnline: Sendable {

    private let seen = Mutex<[String: [String: Int64]]>([:])

    public init() {}

    /// Note the rooms of a read that came back at `atMs` (epoch ms) as
    /// online then. A later time never goes back to an earlier one.
    public func record(_ rooms: [HomeRoom], server: String, atMs: Int64) {
        let online = rooms.filter(\.online).map(\.roomID).filter { !$0.isEmpty }
        guard !online.isEmpty else { return }
        let key = Self.key(server)
        seen.withLock { all in
            var mine = all[key] ?? [:]
            for room in online { mine[room] = max(mine[room] ?? 0, atMs) }
            all[key] = mine
        }
    }

    /// When `roomID` at `server` was last seen online here, or nil.
    public func lastOnlineMs(server: String, roomID: String) -> Int64? {
        let key = Self.key(server)
        return seen.withLock { $0[key]?[roomID] }
    }

    /// ``record(_:server:atMs:)`` for a read that came from `readFrom` (the
    /// read's ``ApiRead/dataBase``), only while that is still the `active`
    /// server: a rooms answer from house A that lands just after a switch to
    /// house B is A's, and is never written down as B's.
    public func record(_ rooms: [HomeRoom], readFrom: String?, active: String, atMs: Int64) {
        guard let readFrom, Self.same(readFrom, active) else { return }
        record(rooms, server: readFrom, atMs: atMs)
    }

    /// ``applied(to:server:)`` for rooms read from `readFrom`, only while
    /// that is the `active` server; otherwise the rooms as they are (another
    /// house's times are never stamped onto them).
    public func applied(to rooms: [HomeRoom], readFrom: String?, active: String) -> [HomeRoom] {
        guard let readFrom, Self.same(readFrom, active) else { return rooms }
        return applied(to: rooms, server: readFrom)
    }

    /// The rooms with ``HomeRoom/seenOnlineAt`` stamped from this memory.
    public func applied(to rooms: [HomeRoom], server: String) -> [HomeRoom] {
        let key = Self.key(server)
        let mine = seen.withLock { $0[key] ?? [:] }
        guard !mine.isEmpty else { return rooms }
        return rooms.map { room in
            guard let ms = mine[room.roomID] else { return room }
            return room.with(seenOnlineAt: isoStamp(ms: ms))
        }
    }

    private static func key(_ server: String) -> String {
        AppContainer.serverKey(server) ?? server
    }

    private static func same(_ one: String, _ other: String) -> Bool {
        !ServerCredentials.isBlank(one) && key(one) == key(other)
    }
}

extension HomeRoom {

    /// The room with ``seenOnlineAt`` set, nothing else changed.
    func with(seenOnlineAt: String?) -> HomeRoom {
        HomeRoom(
            roomID: roomID,
            status: status,
            lastConnectedAt: lastConnectedAt,
            lastSeenAt: lastSeenAt,
            seenOnlineAt: seenOnlineAt,
            nowPlaying: nowPlaying,
            wifi: wifi,
            inCallWith: inCallWith,
            satType: satType,
            roomLabel: roomLabel,
            display: display
        )
    }
}
