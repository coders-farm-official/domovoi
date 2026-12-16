import Foundation
import XCTest
@testable import DomovoiKit

// R8M-CALLSNATIVE-2: `dc_link_free` waits for a DNS lookup the library can't
// cancel, so ending a call must not run it on the main thread.

/// A fake handle bridge whose free blocks until released, noting where it ran.
private final class FakeFree: @unchecked Sendable {
    private let lock = NSLock()
    private(set) var frees = 0
    private(set) var ranOnMain: Bool?
    private(set) var wakes = 0
    let started = DispatchSemaphore(value: 0)
    let gate = DispatchSemaphore(value: 0)
    let done = DispatchSemaphore(value: 0)

    func free(_ id: Int) {
        lock.withLock { frees += 1; ranOnMain = Thread.isMainThread }
        started.signal()
        _ = gate.wait(timeout: .now() + 10)   // the stuck DNS lookup
        done.signal()
    }
    func wake(_ id: Int) { lock.withLock { wakes += 1 } }
}

final class CallerCountedLinkTests: XCTestCase {

    private func make(_ fake: FakeFree) -> CallerCountedLink<Int> {
        CallerCountedLink<Int>(wake: { fake.wake($0) }, free: { fake.free($0) })
    }

    /// Ending a call while connecting: the main actor is back at once, the
    /// free runs once, off the main thread, after the caller leaves.
    @MainActor
    func testCloseWhileConnectingReturnsPromptlyAndFreesOffMain() throws {
        let fake = FakeFree()
        let link = make(fake)
        XCTAssertTrue(link.install(7))
        XCTAssertNotNil(link.acquire())          // the connect, in flight

        let began = Date()
        link.close()                              // the hang-up, on main
        XCTAssertLessThan(Date().timeIntervalSince(began), 0.5)
        XCTAssertNil(link.acquire(), "no call into the library after close begins")
        XCTAssertEqual(fake.wakes, 1)
        XCTAssertEqual(fake.frees, 0, "the free waits for the call in flight")

        let freeBegan = Date()
        link.release()                            // the connect returns
        XCTAssertLessThan(Date().timeIntervalSince(freeBegan), 0.5, "release never waits on the free")
        XCTAssertEqual(fake.started.wait(timeout: .now() + 5), .success)
        fake.gate.signal()
        XCTAssertEqual(fake.done.wait(timeout: .now() + 5), .success)
        link.close()                              // idempotent
        XCTAssertEqual(fake.frees, 1)
        XCTAssertEqual(fake.ranOnMain, false)
    }

    /// Nobody in flight: close on main still returns while the free is stuck.
    @MainActor
    func testCloseIdleReturnsPromptlyWhileFreeIsStuck() throws {
        let fake = FakeFree()
        let link = make(fake)
        XCTAssertTrue(link.install(1))
        let began = Date()
        link.close()
        XCTAssertLessThan(Date().timeIntervalSince(began), 0.5)
        XCTAssertEqual(fake.started.wait(timeout: .now() + 5), .success)
        XCTAssertEqual(fake.ranOnMain, false)
        fake.gate.signal()
        XCTAssertEqual(fake.done.wait(timeout: .now() + 5), .success)
        XCTAssertEqual(fake.frees, 1)
    }

    /// A new call's link opens, works and closes while an old free is stuck.
    @MainActor
    func testNewCallRunsWhileAnOldFreeIsPending() throws {
        let old = FakeFree()
        let oldLink = make(old)
        XCTAssertTrue(oldLink.install(1))
        oldLink.close()
        XCTAssertEqual(old.started.wait(timeout: .now() + 5), .success)

        let fresh = FakeFree()
        fresh.gate.signal()                       // this one's free answers
        let newLink = make(fresh)
        XCTAssertTrue(newLink.install(2))
        XCTAssertNotNil(newLink.acquire())
        newLink.release()
        newLink.close()
        XCTAssertEqual(fresh.done.wait(timeout: .now() + 5), .success)
        XCTAssertEqual(fresh.frees, 1)
        XCTAssertEqual(old.frees, 1)
        old.gate.signal()
    }

    func testInstallRefusedAfterClose() {
        let fake = FakeFree()
        let link = make(fake)
        link.close()
        XCTAssertFalse(link.install(3))
    }
}
