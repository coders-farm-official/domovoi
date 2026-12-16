import Foundation

/// The ten minutes of a proof, for a holder of an address or page that
/// carries the household token (R8M-PHONES-1 video, R8M-PHONES-2 editor).
///
/// An address carrying the token is **not usable after the proof it was made
/// under is gone**. The identity gate ends a proof four ways; three of them
/// announce themselves (``IdentityGate/onEvent(_:)``) and the fourth, the
/// ten minutes being up (``IdentityGate/verdictTtlMs``), does not. This is the
/// holder's own clock for that fourth:
///
///  - at ``renewAfter`` (nine minutes) it asks for a **new** proof
///    (`renew`), and when that works the clock starts again — nothing is
///    reloaded, paused or shut;
///  - when the renewal fails, or has not finished by ``lapseAfter``, `lapsed`
///    is called and the holder lets go (the video drops its item, the editor
///    shuts its page's requests) and then re-proves.
///
/// ``lapseAfter`` sits a little inside the ten minutes: the lease starts when
/// the proof call returned, up to a probe's timeout after the proof itself.
@MainActor
public final class ProofLease {

    public static let renewAfter: Duration = .seconds(9 * 60)
    public static let lapseAfter: Duration = .milliseconds(IdentityGate.verdictTtlMs - 5_000)

    private let renewAfter: Duration
    private let lapseAfter: Duration
    private let sleep: @Sendable (Duration) async throws -> Void
    private let renew: @MainActor () async -> Bool
    private let lapsed: @MainActor () -> Void

    private var renewTask: Task<Void, Never>?
    private var lapseTask: Task<Void, Never>?
    private var cycle = 0

    /// - Parameters:
    ///   - sleep: how time passes. A test hands one it can advance.
    ///   - renew: take a new proof; true when the server proved itself.
    ///   - lapsed: the proof is gone (the renewal failed or the time ran out).
    public init(
        renewAfter: Duration = ProofLease.renewAfter,
        lapseAfter: Duration = ProofLease.lapseAfter,
        sleep: @escaping @Sendable (Duration) async throws -> Void = { try await Task.sleep(for: $0) },
        renew: @escaping @MainActor () async -> Bool,
        lapsed: @escaping @MainActor () -> Void
    ) {
        self.renewAfter = renewAfter
        self.lapseAfter = lapseAfter
        self.sleep = sleep
        self.renew = renew
        self.lapsed = lapsed
    }

    /// A proof was just taken and what it covers is now held: count from here.
    public func begin() {
        stop()
        cycle += 1
        let mine = cycle
        let sleep = self.sleep
        let renewAfter = self.renewAfter
        let lapseAfter = self.lapseAfter
        renewTask = Task { [weak self] in
            do { try await sleep(renewAfter) } catch { return }
            guard let self, self.cycle == mine else { return }
            let renewed = await self.renew()
            guard self.cycle == mine, !Task.isCancelled else { return }
            if renewed {
                self.begin()
            } else {
                self.expire(mine)
            }
        }
        lapseTask = Task { [weak self] in
            do { try await sleep(lapseAfter) } catch { return }
            guard let self, self.cycle == mine else { return }
            self.expire(mine)
        }
    }

    /// Nothing is held any more.
    public func stop() {
        renewTask?.cancel()
        lapseTask?.cancel()
        renewTask = nil
        lapseTask = nil
        cycle += 1
    }

    public var isRunning: Bool { renewTask != nil }

    private func expire(_ mine: Int) {
        guard cycle == mine else { return }
        stop()
        lapsed()
    }
}
