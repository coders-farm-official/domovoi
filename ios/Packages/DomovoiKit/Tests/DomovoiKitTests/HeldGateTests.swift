import Foundation
import XCTest
@testable import DomovoiKit

/// The gate the debounce and poll tests hold a task at. The old gates gave up
/// after ``settleYieldLimit`` scheduler turns; the failing order is "the wait
/// is asked, far more turns pass than that budget, then the test lets it
/// through", and the first case forces exactly that order (the release comes
/// only after the wait has been asked, and after four budgets of main-actor
/// hops), so it does not depend on timing.
@MainActor
final class HeldGateTests: XCTestCase {

    private func asked(_ gate: SleepGate) async {
        await settleOnWall({ !gate.asked.current.isEmpty }, "the wait being asked")
    }

    func testAWaitStaysHeldUntilItIsReleasedHoweverLongThatTakes() async throws {
        let gate = SleepGate()
        let sleeper = gate.sleeper
        let held = Task { try await sleeper(250) }
        await asked(gate)
        for _ in 0..<(settleYieldLimit * 4) { await Task.yield() }

        gate.release()

        try await held.value
        XCTAssertEqual([250], gate.asked.current)
    }

    func testAHeldWaitEndsWhenCancelledAndALateWaitReturnsAtOnce() async throws {
        let gate = SleepGate()
        let sleeper = gate.sleeper
        let held = Task { try await sleeper(250) }
        await asked(gate)
        held.cancel()
        do {
            try await held.value
            XCTFail("a cancelled wait must throw")
        } catch is CancellationError {}

        gate.release()
        try await sleeper(250)
    }

    func testAPermitLetsOneWaitThroughInOrderAndAnEarlyPermitIsKept() async throws {
        let gate = HeldGate()
        gate.permit()  // before anyone waits: kept, not lost
        try await gate.wait()

        let order = Shared<[Int]>([])
        let first = Task { try await gate.wait(); order.mutate { $0.append(1) } }
        for _ in 0..<(settleYieldLimit * 2) { await Task.yield() }
        XCTAssertEqual([], order.current, "no permit, no way through")
        let second = Task { try await gate.wait(); order.mutate { $0.append(2) } }
        for _ in 0..<500 { await Task.yield() }

        gate.permit()
        try await first.value
        XCTAssertEqual([1], order.current, "one permit, one wait, the oldest")
        gate.permit()
        try await second.value
        XCTAssertEqual([1, 2], order.current)
    }

    func testAWaitThatIgnoresCancellationIsStillHeldUntilOpened() async {
        let gate = HeldGate()
        let done = Shared<Bool>(false)
        let held = Task { try? await gate.wait(cancellable: false); done.set(true) }
        for _ in 0..<500 { await Task.yield() }
        held.cancel()
        for _ in 0..<(settleYieldLimit * 2) { await Task.yield() }
        XCTAssertFalse(done.current, "cancelling did not end a wait that ignores cancellation")

        gate.open()
        await held.value
        XCTAssertTrue(done.current)
    }

    /// A cancelled waiter does not spend a permit meant for its successor:
    /// the permit is still there for the next wait.
    func testACancelledWaiterDoesNotTakeAPermit() async throws {
        let gate = HeldGate()
        gate.permit()
        let cancelled = Task {
            withUnsafeCurrentTask { $0?.cancel() }
            try await gate.wait()
        }
        do {
            try await cancelled.value
            XCTFail("a cancelled wait must throw, not take the permit")
        } catch is CancellationError {}

        try await gate.wait()  // the permit is still there
    }
}
