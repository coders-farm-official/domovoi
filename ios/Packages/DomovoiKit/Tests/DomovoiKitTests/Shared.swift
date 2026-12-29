import Foundation
import XCTest

/// A value several `@Sendable` closures share, as a reference.
///
/// `Synchronization.Mutex` is what the library itself uses and the right tool
/// for this, but it is non-copyable: it cannot be handed to a function
/// without an ownership annotation, `let copy = someMutex` does not compile,
/// and `withLock` wants a `(inout sending Value) -> sending Result` that a
/// generic pass-through cannot satisfy. A test that needs to hand "the clock"
/// or "the token this phone holds" to a client, to a stub's dispatcher and to
/// its own assertions needs something it can pass around, so it passes one of
/// these.
///
/// `@unchecked Sendable` with the reason spelt out, as the house rule asks:
/// the one stored property is read and written only inside `lock`, and the
/// lock is never held across a suspension because none of these methods is
/// async. Nothing else reaches the value.
final class Shared<Value: Sendable>: @unchecked Sendable {
    private let lock = NSLock()
    private var value: Value

    init(_ initial: Value) {
        value = initial
    }

    var current: Value {
        lock.withLock { value }
    }

    func set(_ new: Value) {
        lock.withLock { value = new }
    }

    @discardableResult
    func mutate<Result>(_ body: (inout Value) -> Result) -> Result {
        lock.withLock { body(&value) }
    }
}

extension Shared where Value == Int64 {
    func advance(_ by: Int64) {
        mutate { $0 += by }
    }
}

/// A counter a test can `await`: `bump()` from the code under test (a stub
/// clock's sleeper, a stub request handler), `wait(atLeast:)` from the test.
///
/// This is the deterministic alternative to `for _ in 0..<settleYieldLimit {
/// await Task.yield() }` for waits that depend on work done off the main
/// actor (URLSession answering a stub): a yield loop is a CPU-speed bound, not
/// a signal, and a loaded runner spends the whole budget before the I/O thread
/// is scheduled. This one suspends until the count is reached; the long
/// wall-time `limit` only turns a wiring that never signals into a failure
/// instead of a hang.
final class CountGate: @unchecked Sendable {
    // Both stored properties are read and written only inside `lock`, which is
    // never held across a suspension or while resuming a continuation.
    private let lock = NSLock()
    private var count = 0
    private var waiters: [(id: Int, target: Int, continuation: CheckedContinuation<Bool, Never>)] = []
    private var nextID = 0

    var current: Int { lock.withLock { count } }

    func bump() {
        let ready: [CheckedContinuation<Bool, Never>] = lock.withLock {
            count += 1
            let now = count
            let hit = waiters.filter { $0.target <= now }
            waiters.removeAll { $0.target <= now }
            return hit.map(\.continuation)
        }
        for continuation in ready { continuation.resume(returning: true) }
    }

    /// Whether the count reached `target` before `limit` seconds passed.
    func wait(atLeast target: Int, limit: Double = 60) async -> Bool {
        let id: Int = lock.withLock { nextID += 1; return nextID }
        let timer = Task { [weak self] in
            try? await Task.sleep(for: .seconds(limit))
            guard !Task.isCancelled else { return }
            self?.expire(id)
        }
        let reached = await withCheckedContinuation { (continuation: CheckedContinuation<Bool, Never>) in
            let done: Bool = lock.withLock {
                if count >= target { return true }
                waiters.append((id, target, continuation))
                return false
            }
            if done { continuation.resume(returning: true) }
        }
        timer.cancel()
        return reached
    }

    private func expire(_ id: Int) {
        let hit: CheckedContinuation<Bool, Never>? = lock.withLock {
            guard let at = waiters.firstIndex(where: { $0.id == id }) else { return nil }
            return waiters.remove(at: at).continuation
        }
        hit?.resume(returning: false)
    }
}

/// Wait for `done`, bounded by **wall time**, for conditions that depend on an
/// answer arriving from URLSession's own threads (a stubbed request).
///
/// A count of `Task.yield()`s is a CPU-speed bound, not a time bound: on an
/// idle pool 20 000 yields pass in microseconds, so a loaded CI runner can use
/// the whole budget before the I/O thread has run at all (the 4.09 s "never
/// settled" in `ScanReadTests`). This yields, naps for a millisecond every 64
/// spins so the I/O threads get the CPU, and gives up after `limit` seconds.
/// Where a stub clock can signal the wait, prefer `CountGate`.
@MainActor
func settleOnWall(
    _ done: @MainActor () -> Bool,
    _ what: String,
    limit: Double = 60,
    file: StaticString = #filePath,
    line: UInt = #line
) async {
    let deadline = ContinuousClock.now + .seconds(limit)
    var spins = 0
    while ContinuousClock.now < deadline {
        if done() { return }
        spins += 1
        if spins % 64 == 0 { try? await Task.sleep(for: .milliseconds(1)) } else { await Task.yield() }
    }
    XCTFail("\(what) never settled in \(Int(limit)) s", file: file, line: line)
}

/// How many `Task.yield()`s a `settle` waits before it gives up. Enough that
/// a loop on the cooperative pool has every chance to run, and small enough
/// that giving up takes no time at all.
let settleYieldLimit = 20_000

/// Wait for `flag`, and **fail rather than hang** when it never comes.
///
/// Every `settle()` in these tests used to be `while !parked.current { await
/// Task.yield() }`, which turns a wiring that never parks into a suite that
/// hangs instead of a test that fails. That is not hypothetical: it left a
/// 3 h 34 m orphaned `xctest` on the shared Mac, which someone had to find
/// and kill. `ShellModelTests.Rig.settleVerdict` was already bounded and said
/// why; this is that bound, in one place, for everything else.
///
/// - Parameters:
///   - flag: the thing that is set when whatever is being waited for happened.
///   - what: named in the failure, so the message says what never parked.
///   - reset: whether to put the flag back to `false` on the way out, which is
///     what a rig that settles repeatedly wants.
@discardableResult
func settle(
    for flag: Shared<Bool>,
    what: String,
    reset: Bool = true,
    file: StaticString = #filePath,
    line: UInt = #line
) async -> Bool {
    // Bounded by wall time, not by a count of yields: a yield count is a
    // CPU-speed bound, and a loaded runner can spend all of it before the
    // task being waited for has been scheduled once. The nap every 64 spins
    // hands the CPU to that task.
    let deadline = ContinuousClock.now + .seconds(settleWallLimit)
    var spins = 0
    while ContinuousClock.now < deadline {
        if flag.current {
            if reset { flag.set(false) }
            return true
        }
        spins += 1
        if spins % 64 == 0 { try? await Task.sleep(for: .milliseconds(1)) } else { await Task.yield() }
    }
    XCTFail("\(what) never parked: nothing set the flag in \(Int(settleWallLimit)) s", file: file, line: line)
    return false
}

/// How long `settle(for:what:reset:file:line:)` waits for its flag, in
/// seconds. Generous on purpose: it only has to turn a wiring that never
/// parks into a failure instead of a hang.
let settleWallLimit: Double = 60

/// Wait until `condition` holds, against a **clock deadline** rather than a
/// count of yields: a yield loop gives up after however long its turns happen
/// to take, which is no time at all on a fast machine and a flaky failure on
/// a busy one. Between tries it sleeps briefly, so a stub's own round trip
/// gets real time to land. Fails (and returns false) at the deadline.
@MainActor
@discardableResult
func waitUntil(
    _ what: String,
    seconds: Double = 10,
    file: StaticString = #filePath,
    line: UInt = #line,
    _ condition: @MainActor () -> Bool
) async -> Bool {
    let deadline = ContinuousClock.now.advanced(by: .milliseconds(Int(seconds * 1000)))
    while ContinuousClock.now < deadline {
        if condition() { return true }
        await Task.yield()
        try? await Task.sleep(for: .milliseconds(2))
    }
    if condition() { return true }
    XCTFail("\(what) never happened within \(seconds) s", file: file, line: line)
    return false
}

/// One request held open at the server, so a test can make something happen
/// **inside** a round trip rather than after it.
///
/// Moved here from `ShellModelSocketTests` on 2026-10-29, where it was
/// private, because the shape it tests — **a value read after an await that
/// should have been captured before it** — has now come up three times on
/// this track, and the only honest test of it needs the switch to happen
/// inside the round trip. A second copy of this helper would be the second
/// mechanism that nobody reads.
final class ParkedRequest: Sendable {

    /// Set when the request reached the stub, so a test waits on the park
    /// itself rather than on `StubURLProtocol.recorded`.
    let arrived = Shared<Bool>(false)

    let release = Shared<Bool>(false)

    /// Set when the park hit its bound instead of being released — which
    /// means the request timed out and whatever the test asserted afterwards
    /// was asserted over an answer that never came. **Assert this is false**:
    /// a park that outlasts the session timeout turns the test it serves into
    /// one that cannot fail, which is what happened on 2026-10-29 when
    /// `StubURLProtocol` still called its dispatcher inside its own lock.
    let ranOut = Shared<Bool>(false)
}

/// A dispatcher that holds `path` open until the park is released.
///
/// It blocks one `URLSession` worker thread and nothing else — a
/// `URLProtocol`'s `startLoading` is synchronous, so there is nowhere else to
/// hold it. **Bounded**, like every wait in this suite, and the bound is
/// **under** the session's own `timeoutIntervalForRequest` (1 s in these
/// rigs): a wiring that never releases fails the test rather than leaving an
/// orphaned `xctest` on the shared Mac, which an unbounded spin loop once did
/// for three and a half hours.
func parkRequest(
    to path: String,
    answering answer: @Sendable @escaping () -> StubURLProtocol.Answer,
    otherwise: @Sendable @escaping (URLRequest) -> StubURLProtocol.Answer = { _ in .json("{}") }
) -> ParkedRequest {
    let park = ParkedRequest()
    StubURLProtocol.dispatch { request in
        guard request.url?.path == path else { return otherwise(request) }
        park.arrived.set(true)
        for step in 0..<400 {
            if park.release.current { return answer() }
            if step == 399 { park.ranOut.set(true) }
            Thread.sleep(forTimeInterval: 0.002)
        }
        return answer()
    }
    return park
}
