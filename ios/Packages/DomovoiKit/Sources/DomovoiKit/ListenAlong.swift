import Foundation

// ===========================================================================
// Listen along (1.5.0): the wire, the rules and the words
// ===========================================================================
//
// A paired phone joins the music playing in a room and plays it itself, on
// its speaker or headphones, as a *listener* of that room's queue
// (design-notes/LISTEN-ALONG.md on the house side; core-0082/0083/0084/0095/
// 0096). The house is the reference: `domovoi/music_listeners.py` and
// `music_groups_routes.py`, proxied by the dashboard under
// `/api/music/listen/…` (`web/backend/api/music_groups.py`).
//
// * `POST /api/music/listen/join {room_id, device_id}` → the join answer.
// * `POST /api/music/listen/heartbeat {device_id}` every `heartbeat_sec`
//   (15 s), in the background too → always 200: `listening: true` with the
//   join's fields, or `listening: false` with `reason` and `message`.
// * `POST /api/music/listen/leave {device_id}` → `{left}`; 404
//   `not_listening`.
//
// Refusals carry `detail: {code, message}`. The phone decides on `code`,
// never on the message text, and shows the message as it is.

/// One phone listening along, as the house lists them.
public struct ListenAlongListener: Equatable, Sendable, Decodable {
    public let deviceID: String
    public let name: String

    private enum CodingKeys: String, CodingKey {
        case deviceID = "device_id"
        case name
    }

    public init(deviceID: String, name: String) {
        self.deviceID = deviceID
        self.name = name
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        deviceID = (try? c.decodeIfPresent(String.self, forKey: .deviceID)) ?? ""
        name = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? ""
    }
}

/// The join answer, and the heartbeat's (which adds `listening`, and on
/// `false` carries only `reason` and `message`). Lenient: an odd field never
/// throws the answer away.
public struct ListenAlongAnswer: Equatable, Sendable, Decodable {
    /// Nil on a join (a join that answered 200 is listening); the heartbeat's
    /// verdict otherwise.
    public let listening: Bool?
    public let roomID: String?
    public let hostRoom: String?
    public let streamURL: String?
    public let state: String?
    public let heartbeatSec: Double?
    public let listeners: [ListenAlongListener]
    public let reason: String?
    public let message: String?

    private enum CodingKeys: String, CodingKey {
        case listening, state, listeners, reason, message
        case roomID = "room_id"
        case hostRoom = "host_room"
        case streamURL = "stream_url"
        case heartbeatSec = "heartbeat_sec"
    }

    public init(
        listening: Bool? = nil, roomID: String? = nil, hostRoom: String? = nil,
        streamURL: String? = nil, state: String? = nil, heartbeatSec: Double? = nil,
        listeners: [ListenAlongListener] = [], reason: String? = nil, message: String? = nil
    ) {
        self.listening = listening
        self.roomID = roomID
        self.hostRoom = hostRoom
        self.streamURL = streamURL
        self.state = state
        self.heartbeatSec = heartbeatSec
        self.listeners = listeners
        self.reason = reason
        self.message = message
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        listening = try? c.decodeIfPresent(Bool.self, forKey: .listening)
        roomID = try? c.decodeIfPresent(String.self, forKey: .roomID)
        hostRoom = try? c.decodeIfPresent(String.self, forKey: .hostRoom)
        streamURL = try? c.decodeIfPresent(String.self, forKey: .streamURL)
        state = try? c.decodeIfPresent(String.self, forKey: .state)
        heartbeatSec = try? c.decodeIfPresent(Double.self, forKey: .heartbeatSec)
        listeners = ((try? c.decodeIfPresent([ListenAlongListener].self, forKey: .listeners)) ?? nil) ?? []
        reason = try? c.decodeIfPresent(String.self, forKey: .reason)
        message = try? c.decodeIfPresent(String.self, forKey: .message)
    }

    /// Still listening: a join's 200, or a heartbeat's `listening: true`.
    public var isListening: Bool { listening ?? true }
}

/// The routes, through the dashboard's proxy (as every other music call).
public enum ListenAlongPath {
    public static let join = "/api/music/listen/join"
    public static let leave = "/api/music/listen/leave"
    public static let heartbeat = "/api/music/listen/heartbeat"
}

/// The `code`s and `reason`s, as the house spells them (LISTEN-ALONG.md §2,
/// §9). Decisions are taken on these, never on a message's words.
public enum ListenAlongCode {
    public static let noSuchRoom = "no_such_room"
    public static let nothingPlaying = "nothing_playing"
    public static let noPlayer = "no_player"
    public static let tooManyListeners = "too_many_listeners"
    public static let noDevice = "no_device"
    public static let badDevice = "bad_device"
    public static let notListening = "not_listening"

    /// Heartbeat `reason`s for `listening: false`.
    public static let reasonStopped = "stopped"
    public static let reasonEnded = "ended"
    public static let reasonNotListening = "not_listening"
}

/// The bodies, built by hand for the same reason ``MusicModel/json(_:)`` is.
public enum ListenAlongBodies {
    public static func join(room: String, deviceID: String) -> Data {
        encode(["room_id": room, "device_id": deviceID])
    }

    public static func device(_ deviceID: String) -> Data {
        encode(["device_id": deviceID])
    }

    private static func encode(_ fields: [String: String]) -> Data {
        (try? JSONSerialization.data(withJSONObject: fields, options: [.sortedKeys])) ?? Data("{}".utf8)
    }
}

/// When Join is drawn (LISTEN-ALONG.md §7, core-0083/0084): the phone is at
/// home, the room's player is `play` or `pause`, now-playing has a stream
/// URL, the phone holds the household token (a guest never joins in 1.5.0),
/// and there is an engine to play the stream. Otherwise hidden — no
/// misleading controls.
public enum ListenAlongRules {

    public static func mayJoin(
        _ room: NowPlayingRoom,
        paired: Bool,
        away: Bool = false,
        canPlay: Bool
    ) -> Bool {
        guard canPlay, paired, !away else { return false }
        guard room.state == "play" || room.state == "pause" else { return false }
        guard let url = room.streamURL, URL(string: url) != nil, !url.isEmpty else { return false }
        return !room.roomID.isEmpty
    }

    /// The stream `raw` as a URL the phone may play for the house at `house`,
    /// or nil (R7-APP-2): http or https, no whitespace or control characters
    /// (room mode's own rule, ``RoomProtocol/isStreamURL(_:)``), and the same
    /// host as the house (its port may differ: a room's stream is its music
    /// player's). The house hands each phone its stream on the address the
    /// phone dialed, so a stream anywhere else (another host, the internet,
    /// a file) is never the house's, and a hostile answer can't make the
    /// phone fetch it. `AVPlayer` takes any scheme and its fetches skip the
    /// app's cleartext rule, so this is the only gate. The URL returned is
    /// the one checked: the player gets exactly that.
    public static func houseStream(_ raw: String?, house: String?) -> URL? {
        guard let raw, RoomProtocol.isStreamURL(raw),
              let url = URL(string: raw),
              let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https",
              let host = url.host?.lowercased(), !host.isEmpty,
              let house, let houseHost = URL(string: house)?.host?.lowercased(), !houseHost.isEmpty,
              host == houseHost
        else { return nil }
        return url
    }

    /// The backoff before reconnect number `attempt` (1, 2, …) after the
    /// stream dropped: 1, 2, 4, 8 s, then 8 s each time.
    public static func reconnectDelaySec(attempt: Int) -> Double {
        let n = max(attempt, 1)
        return min(pow(2, Double(n - 1)), 8)
    }

    /// How often now-playing is read while listening along (Android's
    /// `NOW_PLAYING_MS`): the lyrics are timed from these reads, and the
    /// phone's buffer is only known once the stream has filled.
    public static let nowPlayingSec: Double = 3

    /// The heartbeat's period: the house's `heartbeat_sec`, kept between 5
    /// and 30 s whatever an odd answer says (the house drops a listener after
    /// 60 s without one).
    public static func heartbeatSec(_ said: Double?) -> Double {
        guard let said, said.isFinite, said > 0 else { return 15 }
        return min(max(said, 5), 30)
    }
}

/// The words (Android says the same).
public enum ListenAlongStrings {
    /// The Join button on a room's now-playing.
    public static let join = "Listen along"
    /// VoiceOver's label for Join (Android's TalkBack `joinLabel`).
    public static func joinLabel(_ room: String) -> String { "Listen along with \(room)" }
    /// The bar's line.
    public static func listeningWith(_ room: String) -> String { "Listening along with \(room)" }
    public static func joiningWith(_ room: String) -> String { "Joining \(room)…" }
    public static let leave = "Leave"
    /// The bar while the stream is opened again after a drop.
    public static let reconnecting = "Reconnecting…"
    /// A listener the house names with nothing (`music_listeners.DEFAULT_NAME`).
    public static let aPhone = "A phone"

    /// The room card's line for the phones listening along — the web card's
    /// words (`music.jsx`, Android's `listenersLine`); nil for none.
    public static func listenersLine(_ listeners: [ListenAlongListener]) -> String? {
        let names = listeners.map { row -> String in
            let name = row.name.trimmingCharacters(in: .whitespacesAndNewlines)
            return name.isEmpty ? aPhone : name
        }
        switch names.count {
        case 0: return nil
        case 1: return "\(names[0]) is listening along"
        case 2: return "\(names[0]) and \(names[1]) are listening along"
        default: return "\(names[0]) and \(names.count - 1) more are listening along"
        }
    }
    public static let addToQueue = "add to queue"
    public static let paused = "paused"
    /// The bar's button to the room's lyrics (Android's `ListenText.LYRICS`).
    public static let lyrics = "Lyrics"
    /// A join refused with no sentence of the house's.
    public static func couldNotJoin(_ room: String) -> String { "Couldn't listen along in \(room)." }
    /// A phone with no device id at this house (it hasn't introduced itself
    /// there): said plainly, so the person knows it is not the room.
    public static func noDeviceID(_ room: String) -> String {
        "Couldn't listen along in \(room): this phone isn't set up with this house yet."
    }
    /// The heartbeat said stop with no message.
    public static func stopped(_ room: String) -> String { "The music in \(room) stopped." }
    /// The house forgot this phone and the room no longer plays.
    public static let notListening = "This phone isn't listening along any more."
    /// The lock screen's second line.
    public static func lockScreenSubtitle(artist: String?, room: String) -> String {
        [artist?.isEmpty == false ? artist : nil, "with \(room)"]
            .compactMap { $0 }
            .joined(separator: PlayerStrings.metadataSeparator)
    }
}
