import Foundation
import Synchronization

/// A gate a test holds a task at until the test lets it through.
///
/// Replaces the "spin for ``settleYieldLimit`` yields, then give up" gates.
/// Those ran off the main actor, where a `Task.yield()` returns at once, so
/// under load the budget was spent before the test reached its `release()`.
/// A waiter that gave up threw `CancellationError` (a debounce then ended
/// without applying its needle) or simply returned early (a "late" answer
/// arrived early). Here a waiter suspends until it is let through or its task
/// is cancelled, however many scheduler turns that takes. A case that never
/// lets it through fails on its own `settle` budget, so the suite cannot hang.
///
/// Two ways through: ``open()`` lets every waiter, present and future,
/// through; ``permit(_:)`` lets that many through, in the order they came.
///
/// `@unchecked Sendable`: everything mutable is read and written only inside
/// `lock`, which is never held across a suspension or a resume.
final class HeldGate: @unchecked Sendable {
    private let lock = NSLock()
    private var opened = false
    private var permits = 0
    private var next = 0
    private var order: [Int] = []
    private var held: [Int: CheckedContinuation<Void, Error>] = [:]

    private static let live = Mutex<[Weak]>([])
    private final class Weak: @unchecked Sendable {
        weak var gate: HeldGate?
        init(_ gate: HeldGate) { self.gate = gate }
    }

    init() {
        Self.live.withLock { list in
            list.removeAll { $0.gate == nil }
            list.append(Weak(self))
        }
    }

    /// Open every gate still alive, for a test's `tearDown`: a wait that
    /// ignores cancellation (a stub standing in for a fetch that does) would
    /// otherwise stay parked past its test if the test left before opening.
    static func openEverything() {
        let gates = live.withLock { list in list.compactMap(\.gate) }
        for gate in gates { gate.open() }
    }

    /// Let every waiter, now and later, through.
    func open() {
        let waiting = lock.withLock { () -> [CheckedContinuation<Void, Error>] in
            opened = true
            defer { held.removeAll(); order.removeAll() }
            return order.compactMap { held[$0] }
        }
        for waiter in waiting { waiter.resume() }
    }

    /// Let `count` waiters through, oldest first; a permit nobody is waiting
    /// for yet is kept for the next one.
    func permit(_ count: Int = 1) {
        let waiting = lock.withLock { () -> [CheckedContinuation<Void, Error>] in
            permits += count
            var out: [CheckedContinuation<Void, Error>] = []
            while permits > 0, let id = order.first {
                order.removeFirst()
                if let c = held.removeValue(forKey: id) {
                    permits -= 1
                    out.append(c)
                }
            }
            return out
        }
        for waiter in waiting { waiter.resume() }
    }

    /// Suspend until let through. With `cancellable`, a cancelled task stops
    /// waiting and throws `CancellationError`; without, it keeps waiting, as a
    /// fetch that ignores cancellation does.
    func wait(cancellable: Bool = true) async throws {
        let id = lock.withLock { () -> Int in next += 1; return next }
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (c: CheckedContinuation<Void, Error>) in
                // Decided under the lock, so a release or a cancel that lands
                // before the continuation is stored is seen here, not lost.
                let verdict = lock.withLock { () -> Result<Void, Error>? in
                    // Cancellation first, above `opened` and the permits: a
                    // cancelled waiter must not spend a permit meant for its
                    // successor (a `stop()` then `start()` while the old poll
                    // still calls the sleeper; RoomsModelTests' poll flake,
                    // 2026-11-17).
                    if cancellable && Task.isCancelled { return .failure(CancellationError()) }
                    if opened { return .success(()) }
                    if permits > 0 { permits -= 1; return .success(()) }
                    held[id] = c
                    order.append(id)
                    return nil
                }
                if let verdict { c.resume(with: verdict) }
            }
        } onCancel: {
            guard cancellable else { return }
            let waiter = lock.withLock { () -> CheckedContinuation<Void, Error>? in
                order.removeAll { $0 == id }
                return held.removeValue(forKey: id)
            }
            waiter?.resume(throwing: CancellationError())
        }
    }
}

/// The injected `sleep`/`wait` of a debounce or a poll, as a ``HeldGate`` a
/// test opens. `asked` records every duration the model asked for.
final class SleepGate: @unchecked Sendable {
    let asked = Shared<[Int64]>([])
    let gate = HeldGate()

    func release() { gate.open() }
    func tick(_ count: Int = 1) { gate.permit(count) }

    var sleeper: @Sendable (Int64) async throws -> Void {
        { [self] ms in
            asked.mutate { $0.append(ms) }
            try await gate.wait()
        }
    }
}

/// A gate that lets the n-th wait through once the level has reached n
/// (``bump()`` raises it): "the second poll may run after the second tick",
/// whichever earlier waits were cancelled on the way. Cancellation ends a held
/// wait with `CancellationError`; there is no budget to run out.
final class LevelGate: @unchecked Sendable {
    private let lock = NSLock()
    private var level = 0
    private var next = 0
    private var held: [Int: (target: Int, continuation: CheckedContinuation<Void, Error>)] = [:]

    func bump() {
        let ready = lock.withLock { () -> [CheckedContinuation<Void, Error>] in
            level += 1
            let hit = held.filter { $0.value.target <= level }
            for key in hit.keys { held[key] = nil }
            return hit.values.map(\.continuation)
        }
        for continuation in ready { continuation.resume() }
    }

    func wait(atLeast target: Int) async throws {
        let id = lock.withLock { () -> Int in next += 1; return next }
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (c: CheckedContinuation<Void, Error>) in
                let verdict = lock.withLock { () -> Result<Void, Error>? in
                    if level >= target { return .success(()) }
                    if Task.isCancelled { return .failure(CancellationError()) }
                    held[id] = (target, c)
                    return nil
                }
                if let verdict { c.resume(with: verdict) }
            }
        } onCancel: {
            let waiter = lock.withLock { held.removeValue(forKey: id) }
            waiter?.continuation.resume(throwing: CancellationError())
        }
    }
}
