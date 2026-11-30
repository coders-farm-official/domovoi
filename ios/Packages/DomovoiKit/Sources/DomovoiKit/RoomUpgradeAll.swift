import Foundation
import Observation

// ---------------------------------------------------------------------------
// "Upgrade all" for one room (1.5.0, contract §8): every connected satellite
// the server says is behind (health reason `needs_upgrade`, which it gives
// only to a device that can sync its code), one at a time, through the same
// per-device upgrade route and its per-satellite lock. Truly one at a time:
// the next starts only once the last is back on the new code, or came back
// on its old code, or didn't come back within six minutes. So at most one
// satellite of the room is restarting at any moment. Admin only.
//
// The dashboard's RoomUpgradeAll (satellites.jsx), its words included.
// ---------------------------------------------------------------------------

/// The satellites "Upgrade all" would upgrade (`roomUpgradeTargets`).
public func roomUpgradeTargets(_ room: HouseRoom) -> [HouseSatellite] {
    room.satellites.filter { $0.connected && $0.needsUpgrade }
}

/// `expected_sha` from the upgrade route's answer.
public func roomUpgradeExpectedSha(_ data: Data?) -> String? {
    guard let data, let o = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return nil }
    let sha = o["expected_sha"] as? String
    return sha?.isEmpty == false ? sha : nil
}

/// Where one satellite's upgrade stands in a `GET /api/rooms` answer
/// (`roomUpgradeWatch`).
public enum RoomUpgradeWatch: Equatable, Sendable {
    case running, notBack, rolledBack, oldCode, done
}

public func roomUpgradeWatch(_ doc: HouseRoomsDoc?, satelliteID: String, expected: String?) -> RoomUpgradeWatch {
    guard let sat = doc?.satellite(satelliteID) else { return .running }
    let h = sat.health
    if h?.has("upgrading") == true { return .running }
    if !sat.connected { return .notBack }
    if h?.has("upgrade_rolled_back") == true { return .rolledBack }
    if let expected, let v = sat.version, v != expected { return .oldCode }
    return .done
}

/// How one satellite's upgrade ended.
public enum RoomUpgradeOutcome: String, Equatable, Sendable {
    case done
    case rolledBack = "rolled_back"
    case oldCode = "old_code"
    case notBack = "not_back"
    case timeout
    case already
    case refused

    init(_ watch: RoomUpgradeWatch) {
        switch watch {
        case .done: self = .done
        case .rolledBack: self = .rolledBack
        case .oldCode: self = .oldCode
        case .notBack: self = .notBack
        case .running: self = .timeout
        }
    }

    /// `ROOM_UPGRADE_SAID`: "<name> <this>". Word for word but for where the
    /// logs are: the dashboard has a Logs tab and the app has none, so the
    /// two rolled-back lines say "its logs on the dashboard" (as Android).
    public var said: String {
        switch self {
        case .done: return "upgraded"
        case .rolledBack: return "came back on its old code (its logs on the dashboard say why)"
        case .oldCode: return "is still on its old code (its logs on the dashboard say why)"
        case .notBack: return "didn’t come back yet"
        case .timeout: return "no word within 6 minutes"
        case .already: return "was already upgrading"
        case .refused: return "refused"
        }
    }
}

/// One satellite's line in the results.
public struct RoomUpgradeResult: Equatable, Sendable, Identifiable {
    public let satelliteID: String
    public let name: String
    public let outcome: RoomUpgradeOutcome

    public var id: String { satelliteID }
    public var line: String { "\(name) \(outcome.said)" }

    public init(satelliteID: String, name: String, outcome: RoomUpgradeOutcome) {
        self.satelliteID = satelliteID
        self.name = name
        self.outcome = outcome
    }
}

/// The dashboard's words for "Upgrade all".
public enum RoomUpgradeAllWords {
    public static let button = "Upgrade all"
    public static let busyButton = "Upgrading…"
    public static let confirmButton = "upgrade"
    public static let finished = "Upgrade finished."
    public static let note =
        "One satellite at a time, each once the last is back. While one restarts the room may stop listening for a moment."

    /// "1 satellite here needs an upgrade." / "3 satellites here need an upgrade."
    public static func pending(_ n: Int) -> String {
        n == 1 ? "1 satellite here needs an upgrade." : "\(n) satellites here need an upgrade."
    }

    /// "Upgrading Kitchen Pi (1 of 2)…"
    public static func progress(name: String, index: Int, total: Int) -> String {
        "Upgrading \(name) (\(index + 1) of \(total))…"
    }

    /// The confirm, word for word.
    public static func confirm(names: [String], roomName: String) -> String {
        let count = names.count == 1 ? "1 satellite" : "\(names.count) satellites"
        return "Upgrade \(count) in the \(roomName)?\n\n\(names.joined(separator: "\n"))\n\n"
            + "One at a time: each pulls the new software from the Domovoi server and restarts, and the next "
            + "starts once it is back. While one restarts the room may stop listening for a moment. "
            + "One that won't start on the new code rolls back by itself."
    }

    /// The toast at the end: "Upgraded 1 of 2 · Kitchen phone refused".
    public static func summary(_ results: [RoomUpgradeResult], total: Int) -> String {
        let ok = results.filter { $0.outcome == .done }.count
        return "Upgraded \(ok) of \(total)"
            + results.filter { $0.outcome != .done }.map { " · \($0.line)" }.joined()
    }

    /// "1:05" (`satUpgradeClock`).
    public static func clock(_ ms: Int64) -> String {
        let sec = max(0, ms / 1000)
        return "\(sec / 60):\(String(format: "%02d", sec % 60))"
    }
}

/// What "Upgrade all" calls out to. Closures, so a test drives it with a
/// fake server and a fake clock.
public struct RoomUpgradeAllDeps: Sendable {
    /// Ask for one upgrade by satellite id; answers the version it should
    /// come back on, when the server said.
    public var upgrade: @Sendable (String) async throws -> String?
    /// `GET /api/rooms`, or nil when it didn't answer.
    public var readRooms: @Sendable () async -> HouseRoomsDoc?
    /// Monotonic milliseconds.
    public var now: @Sendable () -> Int64
    public var sleep: @Sendable (Int64) async throws -> Void
    /// Whether the app is still on the house the run was made for. Asked
    /// before each step and after every await: a run never carries on into
    /// another house, where the same satellite id can be another device.
    public var stillHome: @MainActor @Sendable () -> Bool

    public init(
        upgrade: @escaping @Sendable (String) async throws -> String?,
        readRooms: @escaping @Sendable () async -> HouseRoomsDoc?,
        now: @escaping @Sendable () -> Int64,
        sleep: @escaping @Sendable (Int64) async throws -> Void,
        stillHome: @escaping @MainActor @Sendable () -> Bool = { true }
    ) {
        self.upgrade = upgrade
        self.readRooms = readRooms
        self.now = now
        self.sleep = sleep
        self.stillHome = stillHome
    }
}

/// One room's "Upgrade all": the run, what it is doing now, and the results.
@MainActor
@Observable
public final class RoomUpgradeAll {

    /// At most this long for one satellite to come back (`SAT_UPGRADE_WAIT_MS`).
    public static let waitMs: Int64 = 6 * 60 * 1000
    /// How often the rooms are read while one is away (`ROOM_UPGRADE_POLL_MS`).
    public static let pollMs: Int64 = 3000

    public struct Progress: Equatable, Sendable {
        public let index: Int
        public let total: Int
        public let name: String
        public let startedAt: Int64
    }

    /// The satellite being upgraded now, or nil between runs.
    public private(set) var progress: Progress?
    /// The last run's results, in order (kept after it ends, as the
    /// dashboard keeps its list).
    public private(set) var results: [RoomUpgradeResult] = []
    /// Whether a run has finished since this was made.
    public private(set) var finished = false

    public var busy: Bool { progress != nil }

    private let deps: RoomUpgradeAllDeps

    public init(deps: RoomUpgradeAllDeps) { self.deps = deps }

    /// Upgrade `targets` (id and name each) one at a time; answers the toast.
    /// A sign-in that didn't happen stops it (the rest would be refused too).
    ///
    /// Throws `CancellationError`, and upgrades nothing more, when its task
    /// is cancelled or the app is no longer on the house it started on
    /// (``RoomUpgradeAllDeps/stillHome``): checked before each satellite and
    /// after every await. Nil when a run is already going.
    public func run(_ targets: [(id: String, name: String)]) async throws -> String? {
        guard progress == nil else { return nil }
        results = []
        finished = false
        defer { progress = nil }
        for (i, t) in targets.enumerated() {
            try checkHome()
            progress = Progress(index: i, total: targets.count, name: t.name, startedAt: deps.now())
            var outcome: RoomUpgradeOutcome
            var stop = false
            do {
                let expected = try await deps.upgrade(t.id)
                try checkHome()
                outcome = try await waitBack(t.id, expected: expected)
            } catch {
                if error is CancellationError || Task.isCancelled || !deps.stillHome() { throw CancellationError() }
                let status = Self.status(of: error)
                outcome = status == 409 ? .already : .refused
                stop = status == 401 || status == 403
                    || error is AdminSession.NotSignedIn || error is AdminSession.AdminUnavailable
                if status == 409 {
                    // One is already under way (another phone, the
                    // dashboard): it is waited for like one started here,
                    // so the next still starts only once it is back.
                    _ = try await waitBack(t.id, expected: nil)
                }
            }
            results.append(RoomUpgradeResult(satelliteID: t.id, name: t.name, outcome: outcome))
            if stop { break }
        }
        finished = true
        return RoomUpgradeAllWords.summary(results, total: targets.count)
    }

    private func checkHome() throws {
        if Task.isCancelled || !deps.stillHome() { throw CancellationError() }
    }

    /// Read the rooms until this satellite is back (or not), at most
    /// ``waitMs``: read, then look at the clock, then wait — the dashboard's
    /// order, so the last read before the limit still counts.
    private func waitBack(_ id: String, expected: String?) async throws -> RoomUpgradeOutcome {
        let start = deps.now()
        while true {
            let doc = await deps.readRooms()
            try checkHome()
            let watch = roomUpgradeWatch(doc, satelliteID: id, expected: expected)
            if watch != .running { return RoomUpgradeOutcome(watch) }
            if deps.now() - start > Self.waitMs { return .timeout }
            do {
                try await deps.sleep(Self.pollMs)
            } catch {
                if error is CancellationError || Task.isCancelled { throw CancellationError() }
                return .timeout
            }
            try checkHome()
        }
    }

    static func status(of error: any Error) -> Int? {
        if let f = (error as? DomovoiError)?.failure { return f.status }
        return nil
    }
}
