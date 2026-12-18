import Foundation

/// How away chat waits for a house it can't reach yet.
///
/// After the house's serving Tor restarts it publishes the away onion's new
/// descriptor only once all three intro circuits are up, and until then
/// every client gets dead intro points. Most restarts take seconds; some
/// take three or four minutes. The phone can't speed that up, so a message
/// that can't reach the house stays "Sending…" and is tried again, with the
/// same `client_id`, for ``window`` seconds before it is marked "Not sent".
public enum AwayRetry {

    /// How long a send keeps trying to reach the house, in seconds.
    public static let window: Double = 300

    /// Seconds before try number `attempt` + 2 (0 is the wait after the
    /// first failure): 2, 4, 8, 16, then 30 each time. `jitter` scales it
    /// (1 is none); the result never goes past `remaining`.
    static func delay(afterAttempt attempt: Int, jitter: Double, remaining: Double) -> Double {
        let steps: [Double] = [2, 4, 8, 16]
        let base = attempt < steps.count ? steps[attempt] : 30
        return min(max(base * jitter, 0), max(remaining, 0))
    }

    /// Whether a failure means "the house can't be reached (yet)": the
    /// connect or the intro points failed, the handshake timed out, or a
    /// house known to speak DAC2 didn't answer. Anything the house itself
    /// said (a refusal), and any other failure, ends the send at once.
    static func unreachable(_ error: any Error) -> Bool {
        switch error {
        case let t as AwayTransportError:
            if case .unreachable = t { return true }
            return false
        case let c as AwayClosed:
            return c == .timedOut || c == .dac2Unanswered
        default:
            return false
        }
    }
}
