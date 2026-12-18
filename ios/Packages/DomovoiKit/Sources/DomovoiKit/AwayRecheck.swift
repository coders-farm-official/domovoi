import Foundation
import Network
import Synchronization

/// When away chat may look again by itself (R8M follow-up): the network came
/// back, the app became active, or the chat screen appeared, and something is
/// stale. Only the decision lives here, with a clock handed in, so it is
/// tested without a network; ``ChatModel/awayTrigger(_:headerFailed:)`` acts
/// on it and the view only reports the trigger.
///
/// What it promises (security's conditions):
///  - **Healthy means nothing.** With no message waiting, no reply dropped and
///    no failure line in the header, no trigger sends anything.
///  - **At most one automatic request per ``spacing``**, however many
///    triggers fire (a burst of path updates and an activation is one). The
///    slot is spent when a request is made, whether or not it works, and a
///    failed one schedules nothing: the next trigger is the next chance.
///  - **Read-only, or the same message again.** A request is a thread-list
///    read, a pick-up of a reply the house may be writing (`chat.stream`, the
///    history), or the same message under the same `client_id` as the retry
///    loop already uses. Never a new send.
public struct AwayRecheck: Sendable {

    /// Seconds between two automatic requests. 30 is the retry loop's own
    /// steady-state wait (``AwayRetry/delay(afterAttempt:jitter:remaining:)``),
    /// so triggers never make the phone ask the house more often than the loop
    /// already does, and it is longer than a Tor circuit takes to build, so a
    /// check is not cut off by the next one.
    public static let spacing: Double = 30

    public enum Trigger: String, Sendable {
        case pathReturn = "path return"
        case activation = "activation"
        case appeared = "screen appeared"
    }

    /// What is stale right now.
    public struct Need: Equatable, Sendable {
        /// A message waits for the house inside its retry window, between tries.
        public var pendingSend: Bool
        /// A reply the house may still be writing was cut off mid-way.
        public var replyDropped: Bool
        /// The header shows any failure ("Can't reach your house.", "turned
        /// off", "not answering").
        public var headerFailed: Bool

        public init(pendingSend: Bool = false, replyDropped: Bool = false, headerFailed: Bool = false) {
            self.pendingSend = pendingSend
            self.replyDropped = replyDropped
            self.headerFailed = headerFailed
        }

        var any: Bool { pendingSend || replyDropped || headerFailed }
    }

    public enum Action: Equatable, Sendable {
        /// Wake the retry loop now: the same message, the same `client_id`.
        case retryPending
        /// Ask for the reply (`chat.stream`, then the history), never send.
        case askForReply
        /// One thread-list read.
        case readList
    }

    public enum Decision: Equatable, Sendable {
        case healthy
        case spacing
        case run(Action)
    }

    private var lastRun: Double?

    public init() {}

    /// `now` is seconds on any steady clock.
    public mutating func decide(_ need: Need, now: Double) -> Decision {
        guard need.any else { return .healthy }
        if let last = lastRun, now >= last, now - last < Self.spacing { return .spacing }
        lastRun = now
        if need.pendingSend { return .run(.retryPending) }
        if need.replyDropped { return .run(.askForReply) }
        return .run(.readList)
    }
}

/// The network coming back: a path that was not usable and now is. The first
/// update only records where things stand.
public struct AwayPathReturn: Sendable {
    private var wasSatisfied: Bool?

    public init() {}

    /// True exactly when the path went from unusable to usable.
    public mutating func update(satisfied: Bool) -> Bool {
        defer { wasSatisfied = satisfied }
        guard let was = wasSatisfied else { return false }
        return !was && satisfied
    }
}

#if canImport(Network)
/// A path monitor that runs only while it is started: the away chat screen
/// starts it while it is on screen and the app is active, and stops it on
/// disappear and on the way to the background. Nothing here keeps the app or
/// Tor running in the background.
@MainActor
public final class AwayPathWatch {
    private var monitor: NWPathMonitor?
    private var token = 0

    public init() {}

    public var running: Bool { monitor != nil }

    /// Start watching; `onReturn` is told, on the main actor, each time the
    /// network comes back. Starting again replaces the old watch.
    public func start(onReturn: @escaping @MainActor () -> Void) {
        stop()
        token += 1
        let mine = token
        let monitor = NWPathMonitor()
        let state = Mutex(AwayPathReturn())
        monitor.pathUpdateHandler = { [weak self] path in
            let back = state.withLock { $0.update(satisfied: path.status == .satisfied) }
            guard back else { return }
            Task { @MainActor in
                guard let self, self.token == mine, self.monitor != nil else { return }
                onReturn()
            }
        }
        monitor.start(queue: DispatchQueue(label: "org.codersfarm.domovoi.away-path"))
        self.monitor = monitor
    }

    public func stop() {
        token += 1
        monitor?.cancel()
        monitor = nil
    }
}
#endif
