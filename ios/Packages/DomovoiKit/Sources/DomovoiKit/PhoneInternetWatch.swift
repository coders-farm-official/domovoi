import Foundation
#if canImport(Network)
import Network

/// Whether this phone has a working internet connection, from the OS network
/// path (`NWPathMonitor`, `.satisfied`). It drives the away Call buttons
/// (``AwayCallsModel/noteInternet(_:)``): no internet, no buttons, and they
/// come back when the path does. It says nothing about the house.
@MainActor
public final class PhoneInternetWatch {
    private var monitor: NWPathMonitor?
    private var token = 0

    public init() {}

    /// Start watching; `onChange` is told, on the main actor, the path's state
    /// now and each time it changes. Starting again replaces the old watch.
    public func start(onChange: @escaping @MainActor (Bool) -> Void) {
        stop()
        token += 1
        let mine = token
        let monitor = NWPathMonitor()
        monitor.pathUpdateHandler = { [weak self] path in
            let up = path.status == .satisfied
            Task { @MainActor in
                guard let self, self.token == mine, self.monitor != nil else { return }
                onChange(up)
            }
        }
        monitor.start(queue: DispatchQueue(label: "org.codersfarm.domovoi.phone-internet"))
        self.monitor = monitor
    }

    public func stop() {
        token += 1
        monitor?.cancel()
        monitor = nil
    }
}
#endif
