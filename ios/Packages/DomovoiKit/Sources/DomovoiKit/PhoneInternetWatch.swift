import Foundation

/// Which watch a path update belongs to: an update from a watch that was
/// stopped or replaced is dropped.
public struct PhoneInternetGuard: Sendable {
    private var token = 0
    private var running = false
    public init() {}
    /// A new watch begins; returns its token.
    public mutating func begin() -> Int { token += 1; running = true; return token }
    public mutating func end() { token += 1; running = false }
    public func accepts(_ t: Int) -> Bool { running && t == token }
}

#if canImport(Network)
import Network

/// Whether this phone has a working internet connection, from the OS network
/// path (`NWPathMonitor`, `.satisfied`). It drives the away Call buttons
/// (``AwayCallsModel/noteInternet(_:)``): no internet, no buttons, and they
/// come back when the path does. It says nothing about the house.
@MainActor
public final class PhoneInternetWatch {
    // `.satisfied` is the OS's "a route exists", not Android's VALIDATED: Wi-Fi
    // with no WAN, or a captive portal, still counts as internet here. Kept.
    private var monitor: NWPathMonitor?
    private var guardState = PhoneInternetGuard()

    public init() {}

    /// Start watching; `onChange` is told, on the main actor, the path's state
    /// now and each time it changes. Starting again replaces the old watch.
    public func start(onChange: @escaping @MainActor (Bool) -> Void) {
        stop()
        let mine = guardState.begin()
        let monitor = NWPathMonitor()
        monitor.pathUpdateHandler = { [weak self] path in
            let up = path.status == .satisfied
            Task { @MainActor in
                guard let self, self.guardState.accepts(mine), self.monitor != nil else { return }
                onChange(up)
            }
        }
        monitor.start(queue: DispatchQueue(label: "org.codersfarm.domovoi.phone-internet"))
        self.monitor = monitor
    }

    public func stop() {
        guardState.end()
        monitor?.cancel()
        monitor = nil
    }
}
#endif
