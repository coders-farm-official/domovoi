import Foundation

// ---------------------------------------------------------------------------
// Satellites live inside their room (1.5.0, owner-approved).
//
// A room is a place; a satellite is a device in it (a Raspberry Pi, a spare
// PC, a phone in room mode). `GET /api/rooms` carries both, and the server
// works out their health once (domovoi/room_health.py): each satellite has a
// `kind` and a `health` {state: ok|warn|down|off, label, hears, reasons}, each
// room a `health` {state: ok|warn|deaf|empty, label, ...}. This file only
// reads and draws what the server said, and never by colour alone: every
// state has a shape and words. The dashboard's twin is components.jsx
// (SatelliteHealthIcons, satHealthName, roomForRow, rowIsOtherRoomsSatellite)
// and satellites.jsx (roomDrawerTarget, roomDrawerForRow, RoomUpgradeAll);
// the words here are the dashboard's, character for character.
//
// Unknown `state`, `code` or `kind` values are forward-compatible: the label
// is shown as given, grey, and nothing fails.
// ---------------------------------------------------------------------------

// MARK: - GET /api/rooms

/// `GET /api/rooms`: the rooms. `merge_offers` and `link_suggestions` are
/// the dashboard's and not read here.
public struct HouseRoomsDoc: Equatable, Sendable, Decodable {
    public let rooms: [HouseRoom]

    public init(rooms: [HouseRoom] = []) { self.rooms = rooms }

    enum CodingKeys: String, CodingKey { case rooms }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        // One room that does not decode is left out, never the whole list.
        let loose = (try? c.decodeIfPresent([Lenient<HouseRoom>].self, forKey: .rooms)) ?? nil
        rooms = (loose ?? []).compactMap(\.value)
    }

    /// The room holding satellite `id`, if any.
    public func roomHolding(_ satelliteID: String) -> HouseRoom? {
        rooms.first { $0.satellites.contains { $0.satelliteID == satelliteID } }
    }

    public func room(_ roomID: String) -> HouseRoom? {
        rooms.first { $0.roomID == roomID }
    }

    /// Satellite `id`, wherever it is.
    public func satellite(_ satelliteID: String) -> HouseSatellite? {
        for r in rooms {
            if let s = r.satellites.first(where: { $0.satelliteID == satelliteID }) { return s }
        }
        return nil
    }
}

/// A value that decodes to nil instead of failing its container.
struct Lenient<T: Decodable>: Decodable {
    let value: T?
    init(from decoder: any Decoder) throws { value = try? T(from: decoder) }
}

/// One room of `GET /api/rooms`.
public struct HouseRoom: Equatable, Sendable, Decodable, Identifiable {
    public let roomID: String
    public let name: String
    public let satellites: [HouseSatellite]
    /// Nil from a server before 1.5.0: then no accent and no label.
    public let health: RoomHealth?

    public var id: String { roomID }

    public init(roomID: String, name: String? = nil, satellites: [HouseSatellite] = [], health: RoomHealth? = nil) {
        self.roomID = roomID
        self.name = name ?? roomID
        self.satellites = satellites
        self.health = health
    }

    enum CodingKeys: String, CodingKey {
        case roomID = "room_id"
        case name, satellites, health
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        roomID = try c.decode(String.self, forKey: .roomID)
        let n = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? nil
        name = (n?.isEmpty == false ? n : nil) ?? roomID
        let sats = (try? c.decodeIfPresent([Lenient<HouseSatellite>].self, forKey: .satellites)) ?? nil
        satellites = (sats ?? []).compactMap(\.value)
        health = (try? c.decodeIfPresent(RoomHealth.self, forKey: .health)) ?? nil
    }
}

/// One satellite of a room.
public struct HouseSatellite: Equatable, Sendable, Decodable, Identifiable {
    public let satelliteID: String
    /// The name it was given, or nil (then "Satellite for the <room>").
    public let name: String?
    public let satType: String?
    public let board: String?
    public let paired: Bool
    public let connected: Bool
    public let speaksForRoom: Bool
    public let needsUpdate: Bool
    /// `voice`, `phone`, `tablet` (a room-mode device whose hello said
    /// `form_factor: "tablet"`), `video`, or one added later.
    public let kind: String?
    /// What THIS satellite's live hello declared (contract rev 3), nil when
    /// it is not connected or declared none (a Pi, which does everything).
    /// Its controls follow its own list, never its room speaker's.
    public let supports: [String]?
    /// Whether the rooms answer carried `supports` at all (even as null):
    /// a server before rev 3 doesn't, and then the device entry or the row
    /// is asked instead (the dashboard's `sat.supports !== undefined`).
    public let supportsSent: Bool
    /// The code version it last synced; nil when it never reported one.
    public let version: String?
    /// ISO 8601: its newest health sample, else its last hello after
    /// pairing; nil when never heard from.
    public let lastSeenAt: String?
    /// Nil from a server before 1.5.0.
    public let health: SatelliteHealth?

    public var id: String { satelliteID }

    public init(
        satelliteID: String, name: String? = nil, satType: String? = "voice", board: String? = nil,
        paired: Bool = true, connected: Bool = false, speaksForRoom: Bool = false, needsUpdate: Bool = false,
        kind: String? = "voice", version: String? = nil, lastSeenAt: String? = nil, health: SatelliteHealth? = nil,
        supports: [String]? = nil, supportsSent: Bool = false
    ) {
        self.supports = supports
        self.supportsSent = supportsSent || supports != nil
        self.satelliteID = satelliteID
        self.name = name
        self.satType = satType
        self.board = board
        self.paired = paired
        self.connected = connected
        self.speaksForRoom = speaksForRoom
        self.needsUpdate = needsUpdate
        self.kind = kind
        self.version = version
        self.lastSeenAt = lastSeenAt
        self.health = health
    }

    enum CodingKeys: String, CodingKey {
        case satelliteID = "satellite_id"
        case name
        case satType = "sat_type"
        case board, paired, connected
        case speaksForRoom = "speaks_for_room"
        case needsUpdate = "needs_update"
        case kind, version
        case lastSeenAt = "last_seen_at"
        case health, supports
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        satelliteID = try c.decode(String.self, forKey: .satelliteID)
        let n = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? nil
        name = n?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false ? n : nil
        satType = (try? c.decodeIfPresent(String.self, forKey: .satType)) ?? nil
        board = (try? c.decodeIfPresent(String.self, forKey: .board)) ?? nil
        paired = ((try? c.decodeIfPresent(Bool.self, forKey: .paired)) ?? nil) ?? true
        connected = ((try? c.decodeIfPresent(Bool.self, forKey: .connected)) ?? nil) ?? false
        speaksForRoom = ((try? c.decodeIfPresent(Bool.self, forKey: .speaksForRoom)) ?? nil) ?? false
        needsUpdate = ((try? c.decodeIfPresent(Bool.self, forKey: .needsUpdate)) ?? nil) ?? false
        kind = (try? c.decodeIfPresent(String.self, forKey: .kind)) ?? nil
        version = (try? c.decodeIfPresent(String.self, forKey: .version)) ?? nil
        lastSeenAt = (try? c.decodeIfPresent(String.self, forKey: .lastSeenAt)) ?? nil
        health = (try? c.decodeIfPresent(SatelliteHealth.self, forKey: .health)) ?? nil
        supportsSent = c.contains(.supports)
        supports = (try? c.decodeIfPresent([String].self, forKey: .supports)) ?? nil
    }

    /// A phone in room mode (the server's boards for one).
    public var isPhone: Bool { roomsIsPhoneBoard(board) }

    /// The state to draw: the server's, else (an older server) connected or
    /// not, as the dashboard falls back.
    public var state: SatHealthState {
        if let h = health { return SatHealthState(h.state) }
        return connected ? .ok : .down
    }

    /// Whether the server says it is behind (`needs_upgrade`).
    public var needsUpgrade: Bool { health?.has("needs_upgrade") ?? false }

    /// Whether an upgrade the server asked for is running.
    public var upgrading: Bool { health?.has("upgrading") ?? false }
}

/// A satellite's health, the server's words.
public struct SatelliteHealth: Equatable, Sendable, Decodable {
    public let state: String
    public let label: String
    public let hears: Bool
    public let reasons: [SatelliteHealthReason]

    public init(state: String, label: String, hears: Bool = false, reasons: [SatelliteHealthReason] = []) {
        self.state = state
        self.label = label
        self.hears = hears
        self.reasons = reasons
    }

    enum CodingKeys: String, CodingKey { case state, label, hears, reasons }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        state = ((try? c.decodeIfPresent(String.self, forKey: .state)) ?? nil) ?? ""
        label = ((try? c.decodeIfPresent(String.self, forKey: .label)) ?? nil) ?? ""
        hears = ((try? c.decodeIfPresent(Bool.self, forKey: .hears)) ?? nil) ?? false
        let r = (try? c.decodeIfPresent([Lenient<SatelliteHealthReason>].self, forKey: .reasons)) ?? nil
        reasons = (r ?? []).compactMap(\.value)
    }

    public func has(_ code: String) -> Bool { reasons.contains { $0.code == code } }
}

/// One reason: a stable code, its label, and the state it pushes to
/// (`info` changes nothing: said, not coloured).
public struct SatelliteHealthReason: Equatable, Sendable, Decodable, Identifiable {
    public let code: String
    public let label: String
    public let severity: String

    public var id: String { code }

    public init(code: String, label: String, severity: String) {
        self.code = code
        self.label = label
        self.severity = severity
    }

    /// The shape its line carries (the dashboard draws `info` as `ok`'s dot,
    /// uncoloured meaning).
    public var mark: SatHealthState {
        severity == "info" ? .ok : SatHealthState(severity)
    }
}

/// A room's roll-up.
public struct RoomHealth: Equatable, Sendable, Decodable {
    public let state: String
    public let label: String
    public let hearing: Int
    public let total: Int
    public let problems: Int

    public init(state: String, label: String, hearing: Int = 0, total: Int = 0, problems: Int = 0) {
        self.state = state
        self.label = label
        self.hearing = hearing
        self.total = total
        self.problems = problems
    }

    enum CodingKeys: String, CodingKey { case state, label, hearing, total, problems }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        state = ((try? c.decodeIfPresent(String.self, forKey: .state)) ?? nil) ?? ""
        label = ((try? c.decodeIfPresent(String.self, forKey: .label)) ?? nil) ?? ""
        hearing = ((try? c.decodeIfPresent(Int.self, forKey: .hearing)) ?? nil) ?? 0
        total = ((try? c.decodeIfPresent(Int.self, forKey: .total)) ?? nil) ?? 0
        problems = ((try? c.decodeIfPresent(Int.self, forKey: .problems)) ?? nil) ?? 0
    }

    public var roomState: RoomHealthState { RoomHealthState(state) }
}

// MARK: - states, colours and shapes

/// A satellite's state (contract §3). Colour: ok green, warn yellow, down
/// red, off grey; shape: filled dot, triangle, square, hollow ring. Unknown
/// is grey with the ring, and its label is said as given.
public enum SatHealthState: Equatable, Sendable {
    case ok, warn, down, off
    case unknown(String)

    public init(_ raw: String?) {
        switch raw {
        case "ok": self = .ok
        case "warn": self = .warn
        case "down": self = .down
        case "off": self = .off
        default: self = .unknown(raw ?? "")
        }
    }

    /// The app's tone tokens (`SAT_HEALTH_TONE`: ok, warn, err, idle).
    public var tone: HealthTone {
        switch self {
        case .ok: return .ok
        case .warn: return .warn
        case .down: return .err
        case .off, .unknown: return .idle
        }
    }

    public var shape: SatShapeCue {
        switch self {
        case .ok: return .dot
        case .warn: return .triangle
        case .down: return .square
        case .off, .unknown: return .ring
        }
    }
}

/// The mark in an icon's corner, so colour is never alone.
public enum SatShapeCue: String, Equatable, Sendable {
    case dot, triangle, square, ring
}

/// A room's roll-up state (contract §5): ok green circle-check, warn yellow
/// triangle-alert, deaf red circle-x, empty nothing at all.
public enum RoomHealthState: Equatable, Sendable {
    case ok, warn, deaf, empty
    case unknown(String)

    public init(_ raw: String?) {
        switch raw {
        case "ok": self = .ok
        case "warn": self = .warn
        case "deaf": self = .deaf
        case "empty": self = .empty
        default: self = .unknown(raw ?? "")
        }
    }

    /// The card's accent and the label's ink; nil draws no accent (empty, or
    /// a state this app does not know, which is said in grey).
    public var accent: HealthTone? {
        switch self {
        case .ok: return .ok
        case .warn: return .warn
        case .deaf: return .err
        case .empty, .unknown: return nil
        }
    }

    /// The label's ink: the accent, else grey.
    public var ink: HealthTone { accent ?? .idle }

    /// SF Symbols for the dashboard's circle-check, triangle-alert, circle-x.
    public var symbol: String? {
        switch self {
        case .ok: return "checkmark.circle"
        case .warn: return "exclamationmark.triangle"
        case .deaf: return "xmark.circle"
        case .empty, .unknown: return nil
        }
    }

    /// Whether the card says anything about the room's health at all.
    public var shown: Bool { self != .empty }
}

/// The SF Symbol for a satellite's `kind` (the dashboard's Lucide
/// audio-lines, smartphone, tablet). `video` has none yet, and neither has a
/// kind this app does not know: no icon on a room card, as on the web
/// (`SAT_KIND_ICON`). The Satellites list still draws such a satellite, with
/// its state's shape in place of the icon and its label in words.
public func satKindSymbol(_ kind: String?) -> String? {
    switch kind ?? "voice" {
    case "voice": return "waveform"
    case "phone": return "iphone"
    case "tablet": return "ipad"
    default: return nil
    }
}

// MARK: - words (the dashboard's, components.jsx)

/// The satellite's name, or "Satellite for the <room name>" (`satelliteName`,
/// `roomSatName`).
public func satelliteDisplayName(_ sat: HouseSatellite, roomName: String?) -> String {
    if let n = sat.name { return n }
    if let roomName { return "Satellite for the \(roomName)" }
    return sat.satelliteID
}

/// "Kitchen Pi, online, needs upgrade": an icon's accessibility label
/// (`satHealthName`). A satellite with no health from the server says
/// online or offline.
public func satelliteAccessibilityName(_ sat: HouseSatellite, roomName: String?) -> String {
    let label = sat.health?.label ?? ""
    let tail = !label.isEmpty ? label : (sat.connected ? "online" : "offline")
    return "\(satelliteDisplayName(sat, roomName: roomName)), \(tail)"
}

/// The "+N" link's accessibility label.
public func satellitesMoreLabel(_ more: Int, roomName: String) -> String {
    "\(more) more satellites in the \(roomName)"
}

/// The words of the Satellites tab and the device view, as on the dashboard.
public enum RoomSatelliteWords {
    public static let tab = "satellites"
    public static let allSatellites = "All satellites"
    public static let speaksForRoom = "speaks for the room"
    public static let connected = "connected"
    public static let notConnected = "not connected"
    public static let noSatellites = "no satellites here yet"
    public static let noSatellitesHint = "move one in from another room, or approve a new one into this room"
    public static let notInARoomYet =
        "Not in a room yet. Its controls are all here; it joins a room when it is approved into one or moved."
    public static let notInARoomShort = "not in a room yet"
    public static let satelliteID = "satellite id"
    public static let type = "type"
    public static let board = "board"
    public static let version = "version"
    public static let lastHeard = "last heard"
    public static let activeNow = "active now"
    public static let never = "never"
    public static let pairing = "pairing"
    public static let paired = "paired"
    public static let unpaired = "unpaired"
    public static let notPaired = "not paired"
    public static let voiceInputOff = "voice input off"
    public static let maintenance = "maintenance"
    public static let settings = "settings"
    public static let raspberryPi = "Raspberry Pi"
    public static let updateTheApp = "Update the app on this phone."
    public static let updateTheSoftware = "Update the software on this satellite."
    public static let phoneSettingsStayOnPhone = "The phone’s other settings stay on the phone itself."
    /// A device that offered no remote settings (the dashboard's empty
    /// state, in one line).
    public static let settingsStayOnDevice =
        "This device didn't offer remote settings: change them on the device itself."

    /// "1 satellite" / "3 satellites".
    public static func count(_ n: Int) -> String { n == 1 ? "1 satellite" : "\(n) satellites" }

    /// "Open Kitchen Pi, online": a list row's button.
    public static func open(_ sat: HouseSatellite, roomName: String?) -> String {
        "Open \(satelliteAccessibilityName(sat, roomName: roomName))"
    }

    /// "Kitchen Pi: what needs attention".
    public static func reasonsHeading(_ name: String) -> String { "\(name): what needs attention" }

    /// The dashboard's SAT_BOARD_LABELS for the boards a phone can see.
    public static func boardLabel(_ board: String?) -> String {
        switch board {
        case nil, "": return raspberryPi
        case "android_room": return "Android phone"
        case "ios_room": return "iPhone"
        default: return board ?? raspberryPi
        }
    }

    /// The device's own offline word, said plainly (a 404 "not connected"
    /// for a known satellite is a normal answer, contract §8).
    public static func isOffline(_ who: String) -> String { "\(who) is offline" }
}

// MARK: - the icons on a card

/// What a room card's satellite row draws: up to `max` icons (a video
/// satellite gets none), then "+N" for the rest (contract §6).
public struct RoomSatIcons: Equatable, Sendable {
    public let shown: [HouseSatellite]
    public let more: Int

    public static let phoneMax = 4

    public init(_ room: HouseRoom, max: Int = RoomSatIcons.phoneMax) {
        let drawable = room.satellites.filter { satKindSymbol($0.kind) != nil }
        shown = Array(drawable.prefix(max))
        more = Swift.max(0, drawable.count - max)
    }

    /// Whether the row is drawn at all: an icon, or a room label to say.
    public static func drawn(_ room: HouseRoom) -> Bool {
        let any = room.satellites.contains { satKindSymbol($0.kind) != nil }
        let label = room.health.map { $0.roomState.shown } ?? false
        return any || label
    }
}

// MARK: - joining /api/satellites rows and /api/rooms rooms

/// The room a `GET /api/satellites` row belongs to: the room with its id,
/// else the room holding the satellite of that id (`roomForRow`).
/// What a room is called on screen: its name from `GET /api/rooms`
/// ("Kitchen"), never its id ("kitchen"); the id only when the rooms read
/// has no such room (or hasn't answered). #110, as the dashboard's
/// `roomDisplayName`.
public func roomDisplayName(_ id: String, rooms: [HouseRoom]?) -> String {
    guard let rooms, let room = roomForRow(id, rooms: rooms) else { return id }
    return room.name.isEmpty ? id : room.name
}

/// ``roomDisplayName(_:rooms:)`` for every room the read has, by id.
public func roomDisplayNames(_ rooms: [HouseRoom]?) -> [String: String] {
    var names: [String: String] = [:]
    for room in rooms ?? [] where !room.name.isEmpty { names[room.roomID] = room.name }
    return names
}

public func roomForRow(_ rowID: String, rooms: [HouseRoom]) -> HouseRoom? {
    rooms.first { $0.roomID == rowID }
        ?? rooms.first { $0.satellites.contains { $0.satelliteID == rowID } }
}

/// A row that is a satellite of ANOTHER room, already drawn by that room's
/// card: no card of its own (`rowIsOtherRoomsSatellite`). A room with no
/// row of its own is drawn by its first satellite's row, which stands in.
/// Before `GET /api/rooms` answers (`rooms` nil), a row another row lists
/// among its `devices` is hidden too, so a card doesn't show and vanish.
public func rowIsOtherRoomsSatellite(
    _ rowID: String, rooms: [HouseRoom]?, rowIDs: [String], devices: [String: [String]] = [:]
) -> Bool {
    if let rooms {
        if rooms.contains(where: { $0.roomID == rowID }) { return false }
        guard let home = roomForRow(rowID, rooms: rooms) else { return false }
        if rowIDs.contains(home.roomID) { return true }
        let ids = Set(home.satellites.map(\.satelliteID))
        guard let first = rowIDs.first(where: { ids.contains($0) }) else { return false }
        return first != rowID
    }
    return rowIDs.contains { other in
        other != rowID && (devices[other] ?? []).contains(rowID)
    }
}

/// One card of the Rooms screen: a room of `GET /api/rooms` and the row that
/// draws it (its own, or its first satellite's standing in), or a row in no
/// room, or a room with no row at all (every satellite still waiting:
/// contract §5, never dropped).
public struct RoomsCard: Equatable, Sendable, Identifiable {
    public let row: RoomsSatellite?
    public let room: HouseRoom?

    public var id: String { room?.roomID ?? row?.roomID ?? "" }

    public init(row: RoomsSatellite?, room: HouseRoom?) {
        self.row = row
        self.room = room
    }

    /// The card's title: the room's DISPLAY name ("Kitchen") from the rooms
    /// read, never its id; the row's id only before that read, or for a row
    /// in no room (owner decision 2026-11-30, #110).
    public var title: String {
        if let room { return room.name }
        return row?.roomID ?? ""
    }
}

/// The Rooms screen's cards, in the rows' order, then every room with no
/// row at all.
public func roomsCards(rows: [RoomsSatellite], rooms: [HouseRoom]?) -> [RoomsCard] {
    let ids = rows.map(\.roomID)
    let devices = Dictionary(rows.map { ($0.roomID, $0.devices) }, uniquingKeysWith: { a, _ in a })
    var cards: [RoomsCard] = []
    var drawn = Set<String>()
    for row in rows where !rowIsOtherRoomsSatellite(row.roomID, rooms: rooms, rowIDs: ids, devices: devices) {
        let room = rooms.flatMap { roomForRow(row.roomID, rooms: $0) }
        if let room { drawn.insert(room.roomID) }
        cards.append(RoomsCard(row: row, room: room))
    }
    for room in rooms ?? [] where !drawn.contains(room.roomID) {
        cards.append(RoomsCard(row: nil, room: room))
    }
    return cards
}

// MARK: - opening a room on a satellite (contract §7)

/// A request to open a room (and a satellite in it), from outside the Rooms
/// screen. `serial` tells two taps on the same icon apart.
public struct RoomsLinkRequest: Equatable, Sendable {
    public let roomID: String?
    public let satelliteID: String?
    /// The "+N": the room on its Satellites tab.
    public let satellitesTab: Bool
    public let serial: Int

    public init(roomID: String?, satelliteID: String?, satellitesTab: Bool = false, serial: Int = 0) {
        self.roomID = roomID
        self.satelliteID = satelliteID
        self.satellitesTab = satellitesTab
        self.serial = serial
    }
}

/// Where a link, a card or an icon opens the room screen.
public enum RoomsLinkTarget: Equatable, Sendable {
    /// The room, on its Satellites tab with `satellite` open when given.
    case room(String, satellite: String?)
    /// A satellite in no room yet: a screen about that one device (its own
    /// `GET /api/satellites` row), with the line "Not in a room yet".
    case lone(String)
    /// Nothing: stay on the Rooms list.
    case none
}

/// The resolution rule (`roomDrawerTarget`): a satellite id opens the room
/// it is in now; else a row in no room opens alone; else a room of that id
/// opens; else nothing. A room id with no satellite opens the room (or a
/// row of that id alone).
public func resolveRoomsLink(
    satelliteID: String?, roomID: String?, rooms: [HouseRoom], rowIDs: [String]
) -> RoomsLinkTarget {
    if let sat = satelliteID, !sat.isEmpty {
        if let home = rooms.first(where: { $0.satellites.contains { $0.satelliteID == sat } }) {
            return .room(home.roomID, satellite: sat)
        }
        if rowIDs.contains(sat), !rooms.contains(where: { $0.roomID == sat }) { return .lone(sat) }
        if rooms.contains(where: { $0.roomID == sat }) { return .room(sat, satellite: nil) }
    }
    if let room = roomID, !room.isEmpty {
        if rooms.contains(where: { $0.roomID == room }) { return .room(room, satellite: nil) }
        if rowIDs.contains(room) { return .lone(room) }
    }
    return .none
}

/// What a card opens (`roomDrawerForRow`): its room; a row that is another
/// room's satellite opens that room on it; a row in no room opens alone; a
/// card with no row opens its room.
public func roomsCardTarget(_ card: RoomsCard, rooms: [HouseRoom]) -> RoomsLinkTarget {
    guard let row = card.row else {
        return card.room.map { .room($0.roomID, satellite: nil) } ?? .none
    }
    if rooms.contains(where: { $0.roomID == row.roomID }) { return .room(row.roomID, satellite: nil) }
    if let home = rooms.first(where: { $0.satellites.contains { $0.satelliteID == row.roomID } }) {
        return .room(home.roomID, satellite: row.roomID)
    }
    return .lone(row.roomID)
}

/// A satellite in no room yet, as the Satellites tab lists it (`satFromRow`).
public func loneSatellite(_ row: RoomsSatellite) -> HouseSatellite {
    let kind: String
    if row.satType == "video" {
        kind = "video"
    } else if row.board == "android_room" || row.board == "ios_room" {
        kind = "phone"
    } else {
        kind = "voice"
    }
    return HouseSatellite(
        satelliteID: row.roomID, name: nil, satType: row.satType, board: row.board,
        paired: row.paired ?? true, connected: row.online, kind: kind,
        version: row.version, lastSeenAt: row.lastSeenAt, health: nil
    )
}

/// The device's own row, for the controls that take one (volume, upgrade):
/// its own `GET /api/satellites` row when there is one, with the rooms
/// API's word on whether it is connected and its version, which wins
/// (`satDeviceRow`). A phone with no row of its own named no abilities, so
/// it restarts and updates itself.
public func satelliteDeviceRow(_ sat: HouseSatellite, rows: [RoomsSatellite]) -> RoomsSatellite {
    let own = rows.first { $0.roomID == sat.satelliteID }
    let status = sat.connected ? "online" : (own?.status == "waiting" ? "waiting" : "offline")
    // Its own entry in a row's `devices[]` (per-satellite `board` and
    // `supports`, contract rev 3); a row's top-level pair is its room
    // speaker's.
    let entry = rows.lazy.flatMap(\.deviceEntries).first { $0.satelliteID == sat.satelliteID }
    // What THIS device declared: the rooms API's word, else its device
    // entry's, else (an older server) its own row's. Never its speaker's: a
    // second satellite has no row of its own, and a null list on a phone
    // board offers neither Restart nor config (``roomsCan(_:_:)``).
    let supports: [String]? = sat.supportsSent ? sat.supports
        : entry?.supportsSent == true ? entry?.supports
        : own?.supports
    let board = entry?.board ?? sat.board ?? own?.board
    return RoomsSatellite(
        roomID: sat.satelliteID,
        status: status,
        lastConnectedAt: own?.lastConnectedAt,
        lastSeenAt: sat.lastSeenAt ?? own?.lastSeenAt,
        nowPlaying: own?.nowPlaying,
        wifi: own?.wifi,
        mpdPorts: own?.mpdPorts,
        volume: own?.volume,
        voice: own?.voice,
        version: sat.version ?? own?.version,
        fullDuplex: own?.fullDuplex ?? false,
        inCallWith: own?.inCallWith,
        ringingPerson: own?.ringingPerson ?? false,
        timersOwnOnly: own?.timersOwnOnly ?? false,
        upgrade: own?.upgrade,
        supports: supports,
        satType: own?.satType ?? sat.satType,
        board: board,
        micEnabled: own?.micEnabled ?? true,
        paired: own?.paired ?? sat.paired
    )
}

/// The device view's "last heard": active now, a relative time, or never.
public func satelliteLastHeard(_ sat: HouseSatellite, nowMs: Int64) -> String {
    if sat.connected { return RoomSatelliteWords.activeNow }
    guard let at = sat.lastSeenAt else { return RoomSatelliteWords.never }
    return relTime(at, nowMs: nowMs)
}

/// Restart and Upgrade for one satellite (the dashboard's SatMaintenance):
/// restart needs it online and able to; upgrade also needs it not known to
/// be up to date. The server's health says whether it is behind, and an
/// upgrade running (its record, or the `upgrading` reason) holds both.
public struct SatelliteMaintenanceButtons: Equatable, Sendable {
    public let restartEnabled: Bool
    public let upgradeEnabled: Bool
    public let upgradePrimary: Bool
    public let upgradeLabel: String
    public let upgrading: Bool
    public let notOffered: String?

    public init(device: RoomsSatellite, sat: HouseSatellite?, coreSha: String?, restarting: Bool, asking: Bool) {
        let canRestart = roomsCan(device, "restart")
        let canUpgrade = roomsCan(device, "code_sync")
        let running = device.upgrade?.running == true || sat?.upgrading == true
        let upToDate = coreSha != nil && device.version != nil && device.version == coreSha
        let behind = sat?.health != nil
            ? sat?.needsUpgrade == true
            : roomsNeedsUpgrade(coreSha: coreSha, roomVersion: device.version)
        upgrading = running
        restartEnabled = !running && !restarting && device.online && canRestart
        upgradeEnabled = !running && !asking && device.online && !upToDate && canUpgrade
        upgradePrimary = behind && canUpgrade
        upgradeLabel = running || asking ? RoomAdminWords.upgrading : RoomAdminWords.upgrade
        notOffered = RoomAdminWords.notOffered(canRestart: canRestart, canUpgrade: canUpgrade)
    }
}
