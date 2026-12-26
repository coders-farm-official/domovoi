import Foundation
import XCTest
@testable import DomovoiKit

/// ``BookTimeout`` — the bound that keeps a server out of reach from holding
/// up play, and the sleep a case passes it.
///
/// **This file exists because review 3 of the 2026-11-03 batch said the
/// guard was probabilistic.** ``BookTimeout/heldShut()`` was added to
/// fix an intermittent red in `AudiobooksModelTests`, and the only thing
/// standing against a regression to `{ _ in }` was that same intermittent
/// case: reverting `heldShut` made it fail **2 of 6** runs, not 6 of 6. A
/// guard that fires a third of the time is a guard the next reader will
/// delete, so the rule is measured here instead, where it is deterministic:
///
/// * `bounded` returns whichever child lands first, so a sleep that returns
///   at once is a timeout that wins on a coin toss.
/// * `heldShut` yields rather than waiting on a clock, so a case costs no
///   real time and the leg that answers is always the work.
/// * and it holds until it is cancelled however many turns that takes, with
///   no ceiling of its own (a count of yields was the flake).
///
/// No clock, no server and no audio: `heldShut`'s whole contract is about the
/// cooperative pool, so these are the only assertions that can be made about
/// it at all.
final class BookTimeoutTests: XCTestCase {

    /// A `work` that only yields still beats the bound.
    ///
    /// This is the shape the audiobook cases are in — a read answered by a
    /// stub, which costs several hops of the pool and no time — and the one
    /// `sleep: { _ in }` lost at random.
    func testTheWorkWinsAgainstASleepThatIsHeldShut() async {
        let answer = await BookTimeout.bounded(ms: 1, sleep: BookTimeout.heldShut()) {
            for _ in 0..<500 { await Task.yield() }
            return 7
        }
        XCTAssertEqual(
            7, answer,
            "the bound fired over work that only yielded, so the sleep did not hold shut"
        )
    }

    /// The sleep does not come back on its own.
    ///
    /// The assertion that fails **every** time against `{ _ in }`, which is
    /// what the intermittent case could not do: two thousand turns of the
    /// pool is far short of `heldShut`'s own ceiling, so a sleep that is
    /// holding shut has not returned and one that returns at once has.
    func testTheHeldShutSleepDoesNotReturnOnItsOwn() async {
        let sleeper = BookTimeout.heldShut()
        let came = Shared(false)
        let task = Task {
            try? await sleeper(3_000)
            came.set(true)
        }

        for _ in 0..<2_000 { await Task.yield() }
        XCTAssertFalse(
            came.current,
            "the sleep returned without being cancelled: in `bounded` that is a timeout "
                + "racing the read, which is the flake this helper was written to end"
        )

        // And it ends on cancellation, which is what `bounded` does to the
        // losing child: a sleep that ignored it would leave a task per call
        // turning the pool for fifty thousand yields.
        task.cancel()
        await task.value
        XCTAssertTrue(came.current, "the sleep outlived its cancellation")
    }

    /// The sleep has no ceiling of its own: it was a count of yields (fifty
    /// thousand) after which it returned and the bound fired over work that
    /// was still in flight, which is a loaded runner's "timeout" on a read
    /// that only needed more turns than that. Here the work takes more than
    /// twice the old ceiling in turns and still wins.
    func testTheHeldShutSleepOutlastsTheOldYieldCeiling() async {
        let answer = await BookTimeout.bounded(ms: 1, sleep: BookTimeout.heldShut()) {
            for _ in 0..<120_000 { await Task.yield() }
            return 7
        }
        XCTAssertEqual(
            7, answer,
            "the sleep gave up after a count of yields and the bound fired over work still in flight"
        )
    }

    /// The bound still fires: when the injected sleep is let go while the
    /// work hangs, `bounded` answers nil and ends the work. This is the case
    /// the old yield ceiling used to stand in for, with the ordering forced
    /// (the sleep ends only when the test opens its gate, after both children
    /// are parked) and a wall budget on the wait, so a broken `bounded`
    /// fails the case instead of hanging the suite.
    @MainActor
    func testTheBoundFiresWhenTheSleepIsReleasedWhileTheWorkHangs() async {
        let sleepGate = HeldGate()
        let workParked = Shared<Bool>(false)
        let workGate = HeldGate()
        let result = Shared<Int??>(nil)
        let task = Task {
            let answer: Int? = await BookTimeout.bounded(
                ms: 1,
                sleep: { _ in try await sleepGate.wait() }
            ) {
                workParked.set(true)
                try await workGate.wait()  // hangs until cancelled
                return 7
            }
            result.set(.some(answer))
        }
        await settleOnWall({ workParked.current }, "the work parking")
        for _ in 0..<500 { await Task.yield() }
        XCTAssertNil(result.current, "nothing has fired while the sleep is held")

        sleepGate.open()
        await settleOnWall({ result.current != nil }, "the bound firing")
        XCTAssertEqual(Optional<Int?>.some(nil), result.current, "the timeout won and the hung work was cancelled")
        await task.value
    }
}
