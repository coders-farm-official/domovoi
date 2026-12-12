import Foundation
import LocalAuthentication

// ===========================================================================
// Kids' room listen-in (1.6.0): the reads, the frames and the phone's check.
// The contract is docs/API_REFERENCE.md §3.13c; the server is
// domovoi/kids_room.py, domovoi/kids_listen.py and
// web/backend/api/kids_rooms.py.
// ===========================================================================

/// The routes and the socket's path.
public enum KidsListenApi {

    /// `GET` — household device + device key: the kids' rooms THIS phone may
    /// listen to.
    public static let mine = "/api/kids-rooms/mine"

    /// `GET` — an admin, or a household member not marked as a child; else
    /// `403 not_a_household_adult`.
    public static func log(limit: Int = 100) -> String {
        "/api/kids-rooms/log?limit=\(min(500, max(1, limit)))"
    }

    /// The core's socket path for one room (`WS /v1/kids-listen/{room_id}`).
    public static let socketPrefix = "/v1/kids-listen/"
}

/// One room from `GET /api/kids-rooms/mine`.
public struct KidsRoom: Equatable, Sendable, Identifiable {
    public let roomID: String
    public let name: String
    public let chime: Bool
    /// This phone may listen now.
    public let allowed: Bool
    /// Why not yet (`parent_device_unconfirmed`), when ``allowed`` is false.
    public let code: String?
    /// The room is listed only when this phone asks as the admin signed in
    /// here: the socket then carries the admin's Bearer. False for a parent's
    /// own room, which goes as the phone alone.
    public let asAdmin: Bool

    public var id: String { roomID }

    public init(roomID: String, name: String, chime: Bool = true, allowed: Bool = true,
                code: String? = nil, asAdmin: Bool = false) {
        self.roomID = roomID
        self.name = name
        self.chime = chime
        self.allowed = allowed
        self.code = code
        self.asAdmin = asAdmin
    }
}

/// `GET /api/kids-rooms/mine`'s answer.
public struct KidsRoomsMine: Equatable, Sendable {
    public let rooms: [KidsRoom]
    /// `device_key_missing` / `shared_screen` when the list is empty for that
    /// reason.
    public let reason: String?
    public let limitSec: Int

    public init(rooms: [KidsRoom], reason: String? = nil, limitSec: Int = 1800) {
        self.rooms = rooms
        self.reason = reason
        self.limitSec = limitSec
    }

    /// Nil when the body isn't the route's object. A room whose id isn't a
    /// room id is left out (it would go into the socket's path).
    public static func parse(_ data: Data, asAdmin: Bool = false) -> KidsRoomsMine? {
        guard let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return nil }
        let rows = object["rooms"] as? [[String: Any]] ?? []
        var rooms: [KidsRoom] = []
        for row in rows {
            guard let id = row["room_id"] as? String, RoomEnrolmentParser.isRoomID(id),
                  !rooms.contains(where: { $0.roomID == id }) else { continue }
            let name = KidsListenStrings.cleanName(row["name"] as? String) ?? DropInStrings.spoken(id)
            rooms.append(KidsRoom(
                roomID: id,
                name: name,
                chime: (row["chime"] as? Bool) ?? true,
                allowed: (row["allowed"] as? Bool) == true,
                code: row["code"] as? String,
                asAdmin: asAdmin
            ))
        }
        // Out of range or not a number: the usual half hour, never a crash.
        let limit = HouseSeconds.whole(object["limit_sec"]) ?? 1800
        return KidsRoomsMine(rooms: rooms, reason: object["reason"] as? String,
                             limitSec: limit > 0 ? limit : 1800)
    }

    /// The phone's own list, then what only the admin signed in here adds: a
    /// room the phone may listen to as itself never goes with the Bearer.
    public static func merge(phone: KidsRoomsMine, admin: KidsRoomsMine?) -> KidsRoomsMine {
        guard let admin else { return phone }
        var rooms = phone.rooms
        for room in admin.rooms where room.allowed {
            if let at = rooms.firstIndex(where: { $0.roomID == room.roomID }) {
                if !rooms[at].allowed { rooms[at] = room }
            } else {
                rooms.append(room)
            }
        }
        return KidsRoomsMine(rooms: rooms, reason: rooms.isEmpty ? phone.reason : nil, limitSec: phone.limitSec)
    }
}

/// One line of the listen log (`GET /api/kids-rooms/log`).
public struct KidsListenLogEntry: Equatable, Sendable, Identifiable {
    public let id: Int
    /// `listen`, `refused`, `cleared`.
    public let kind: String
    public let roomID: String?
    public let roomName: String?
    public let personName: String?
    public let deviceName: String?
    public let asAdmin: Bool
    public let chime: Bool?
    public let startedAt: Date?
    public let endedAt: Date?
    public let endReason: String?
    public let renewals: Int
    public let clearedCount: Int?
    public let live: Bool

    public init(id: Int, kind: String, roomID: String? = nil, roomName: String? = nil, personName: String? = nil,
                deviceName: String? = nil, asAdmin: Bool = false, chime: Bool? = nil, startedAt: Date? = nil,
                endedAt: Date? = nil, endReason: String? = nil, renewals: Int = 0, clearedCount: Int? = nil,
                live: Bool = false) {
        self.id = id
        self.kind = kind
        self.roomID = roomID
        self.roomName = roomName
        self.personName = personName
        self.deviceName = deviceName
        self.asAdmin = asAdmin
        self.chime = chime
        self.startedAt = startedAt
        self.endedAt = endedAt
        self.endReason = endReason
        self.renewals = renewals
        self.clearedCount = clearedCount
        self.live = live
    }
}

/// The log's answer.
public struct KidsListenLog: Equatable, Sendable {
    public let entries: [KidsListenLogEntry]
    public let canClear: Bool

    public static func parse(_ data: Data) -> KidsListenLog? {
        guard let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let rows = object["entries"] as? [[String: Any]] else { return nil }
        let entries: [KidsListenLogEntry] = rows.compactMap { row in
            guard let id = (row["id"] as? NSNumber)?.intValue, let kind = row["kind"] as? String else { return nil }
            return KidsListenLogEntry(
                id: id,
                kind: kind,
                roomID: row["room_id"] as? String,
                roomName: row["room_name"] as? String,
                personName: row["person_name"] as? String,
                deviceName: row["device_name"] as? String,
                asAdmin: (row["as_admin"] as? Bool) == true,
                chime: row["chime"] as? Bool,
                startedAt: (row["started_at"] as? String).flatMap(kidsListenDate),
                endedAt: (row["ended_at"] as? String).flatMap(kidsListenDate),
                endReason: row["end_reason"] as? String,
                renewals: (row["renewals"] as? NSNumber)?.intValue ?? 0,
                clearedCount: (row["cleared_count"] as? NSNumber)?.intValue,
                live: (row["live"] as? Bool) == true
            )
        }
        return KidsListenLog(entries: entries, canClear: (object["can_clear"] as? Bool) == true)
    }
}

/// The server's ISO 8601 times (Python's `isoformat()`: fractional seconds
/// or not, an offset).
func kidsListenDate(_ text: String) -> Date? {
    let withFraction = ISO8601DateFormatter()
    withFraction.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    if let d = withFraction.date(from: text) { return d }
    let plain = ISO8601DateFormatter()
    plain.formatOptions = [.withInternetDateTime]
    return plain.date(from: text)
}

// ---------------------------------------------------------------------------
// The socket
// ---------------------------------------------------------------------------

/// The socket's address: the core's port on the house's own host, as the
/// drop-in socket's (``dropInSocketURL(house:info:room:phoneID:)``), with the
/// kids' listen-in path. Nil when the house doesn't parse, or when the read
/// names another host: the household token, the device key and an admin's
/// Bearer go only to the house's own host, so a socket anywhere else could
/// only be refused.
public func kidsListenSocketURL(house: String, info: DropInPhoneInfo, roomID: String, phoneID: String?) -> String? {
    guard RoomEnrolmentParser.isRoomID(roomID), let base = ServerURL.parse(house) else { return nil }
    if let named = info.domovoiHost?.trimmingCharacters(in: .whitespacesAndNewlines), !named.isEmpty,
       named.lowercased() != base.host.lowercased() {
        return nil
    }
    let scheme = base.isHttps ? "wss" : "ws"
    let authority = base.host.contains(":") ? "[\(base.host)]" : base.host
    let port = info.domovoiPort ?? 6370
    var url = "\(scheme)://\(authority):\(port)\(KidsListenApi.socketPrefix)\(roomID)"
    if let phoneID, !phoneID.isEmpty,
       let escaped = phoneID.addingPercentEncoding(withAllowedCharacters: VideoPath.safe) {
        url += "?phone_id=\(escaped)"
    }
    return url
}

/// A number of seconds the house sent, made safe before any arithmetic or
/// `Date` math: whole, never negative, and capped at a day. A number that is
/// not finite, or not a number (a Boolean included), is nil. Int.max, 1e30
/// and the like land on the cap rather than trapping an `Int(_:)` or an
/// addition downstream.
public enum HouseSeconds {
    /// A day: far above any real limit, far below anything that overflows.
    public static let ceiling = 86_400

    public static func whole(_ value: Any?) -> Int? {
        guard let n = value as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID() else { return nil }
        let d = n.doubleValue
        guard d.isFinite else { return nil }
        if d <= 0 { return 0 }
        if d >= Double(ceiling) { return ceiling }
        return Int(d.rounded(.down))
    }
}

/// One text frame from the listen-in socket.
public struct KidsListenFrame: Equatable, Sendable {
    public let type: String
    public let code: String?
    public let detail: String?
    public let reason: String?
    public let roomName: String?
    public let chime: Bool?
    public let limitSec: Int?
    public let secondsLeft: Int?

    public init(type: String, code: String? = nil, detail: String? = nil, reason: String? = nil,
                roomName: String? = nil, chime: Bool? = nil, limitSec: Int? = nil, secondsLeft: Int? = nil) {
        self.type = type
        self.code = code
        self.detail = detail
        self.reason = reason
        self.roomName = roomName
        self.chime = chime
        self.limitSec = limitSec
        self.secondsLeft = secondsLeft
    }

    public static let renew = #"{"type":"listen_renew"}"#
    public static let end = #"{"type":"listen_end"}"#

    public static func parse(_ text: String) -> KidsListenFrame? {
        guard let data = text.data(using: .utf8),
              let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let type = object["type"] as? String else { return nil }
        return KidsListenFrame(
            type: type,
            code: object["code"] as? String,
            detail: object["detail"] as? String,
            reason: object["reason"] as? String,
            roomName: object["room_name"] as? String,
            chime: object["chime"] as? Bool,
            limitSec: HouseSeconds.whole(object["limit_sec"]).flatMap { $0 > 0 ? $0 : nil },
            secondsLeft: HouseSeconds.whole(object["seconds_left"])
        )
    }
}

// ---------------------------------------------------------------------------
// The phone's own check, before every start
// ---------------------------------------------------------------------------

/// What the phone's lock said.
public enum KidsListenOwnerAnswer: Equatable, Sendable {
    case confirmed
    case notConfirmed
    /// No passcode on the phone: nobody can be asked, so nothing starts.
    case noPasscode
}

/// Face ID, Touch ID or the passcode, asked before EVERY start: the device
/// key proves the phone, not the hand holding it.
public protocol KidsListenOwnerCheck: Sendable {
    func confirm(reason: String) async -> KidsListenOwnerAnswer
}

/// The phone's: a fresh `LAContext` each time (nothing is reused from an
/// earlier unlock), `.deviceOwnerAuthentication`.
public struct DeviceOwnerCheck: KidsListenOwnerCheck {
    public init() {}

    public func confirm(reason: String) async -> KidsListenOwnerAnswer {
        let context = LAContext()
        var error: NSError?
        guard context.canEvaluatePolicy(.deviceOwnerAuthentication, error: &error) else { return .noPasscode }
        let ok: Bool = await withCheckedContinuation { continuation in
            context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason) { ok, _ in
                continuation.resume(returning: ok)
            }
        }
        return ok ? .confirmed : .notConfirmed
    }
}

/// The answer a test gives, counting the asks.
public final class FixedOwnerCheck: KidsListenOwnerCheck, @unchecked Sendable {
    private let lock = NSLock()
    private var answer: KidsListenOwnerAnswer
    private var reasons: [String] = []

    public init(_ answer: KidsListenOwnerAnswer = .confirmed) { self.answer = answer }

    public var asked: [String] { lock.withLock { reasons } }

    public func set(_ answer: KidsListenOwnerAnswer) { lock.withLock { self.answer = answer } }

    public func confirm(reason: String) async -> KidsListenOwnerAnswer {
        lock.withLock {
            reasons.append(reason)
            return answer
        }
    }
}
