import Foundation

/// Time a test advances by hand, for ``ProofLease`` and the gates built on it.
final class ManualTime: @unchecked Sendable {

    private let lock = NSLock()
    private var now: Duration = .zero
    private var next = 1
    private var waiters: [Int: (deadline: Duration, continuation: CheckedContinuation<Void, Error>)] = [:]

    func sleep(_ duration: Duration) async throws {
        let id: Int = lock.withLock { next += 1; return next }
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
                register(id, duration, continuation)
            }
        } onCancel: {
            let waiter = lock.withLock { waiters.removeValue(forKey: id) }
            waiter?.continuation.resume(throwing: CancellationError())
        }
    }

    private func register(_ id: Int, _ duration: Duration, _ continuation: CheckedContinuation<Void, Error>) {
        lock.withLock { waiters[id] = (now + duration, continuation) }
    }

    private func due() -> [CheckedContinuation<Void, Error>] {
        lock.withLock {
            let ready = waiters.filter { $0.value.deadline <= now }
            for key in ready.keys { waiters.removeValue(forKey: key) }
            return ready.values.map(\.continuation)
        }
    }

    private func tick(_ by: Duration) { lock.withLock { now += by } }

    /// Move time on and wake every sleeper whose time has come, then give the
    /// woken tasks the main actor.
    func advance(_ by: Duration) async {
        // Tasks that were just started have not asked to sleep yet.
        await settle()
        tick(by)
        for continuation in due() { continuation.resume() }
        await settle()
    }

    var sleepers: Int { lock.withLock { waiters.count } }
}

/// Let tasks that are ready run.
@MainActor
func settle() async {
    for _ in 0..<40 { await Task.yield() }
    try? await Task.sleep(for: .milliseconds(20))
    for _ in 0..<40 { await Task.yield() }
}
