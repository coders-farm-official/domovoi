import Foundation
import XCTest
@testable import DomovoiKit

private let home = "http://192.168.1.20:6369"

/// A transport whose houses never answer on their own: streams stay in the
/// handshake until the test hangs up the house's end (the far side closing),
/// or until `stop()` (like Tor stopping, which ends the streams it has).
final class HangingTransport: AwayTransport, @unchecked Sendable {
    private let lock = NSLock()
    private var _opens = 0
    private var _stops = 0
    private var phones: [AwayPipeEnd] = []
    private var houses: [AwayPipeEnd] = []

    var available: Bool { true }
    var opens: Int { lock.lock(); defer { lock.unlock() }; return _opens }
    var stops: Int { lock.lock(); defer { lock.unlock() }; return _stops }

    func open(_ endpoint: AwayEndpoint, clientAuth: AwayClientAuthKey) async throws -> any AwayByteStream {
        let (phone, house) = AwayPipeEnd.pair()
        record(phone, house)
        return phone
    }

    func stop() async {
        for end in noteStop() { await end.close() }
    }

    /// The house closes every stream it has, before message 2.
    func hangUp() async {
        for end in housesNow() { await end.close() }
    }

    private func record(_ phone: AwayPipeEnd, _ house: AwayPipeEnd) {
        lock.lock(); _opens += 1; phones.append(phone); houses.append(house); lock.unlock()
    }
    private func noteStop() -> [AwayPipeEnd] {
        lock.lock(); defer { lock.unlock() }
        _stops += 1
        return phones
    }
    private func housesNow() -> [AwayPipeEnd] {
        lock.lock(); defer { lock.unlock() }
        return houses
    }
}

private final class ClosedLog: @unchecked Sendable {
    private let lock = NSLock()
    private var v: [AwayClosed] = []
    func add(_ c: AwayClosed) { lock.lock(); v.append(c); lock.unlock() }
    var all: [AwayClosed] { lock.lock(); defer { lock.unlock() }; return v }
}

@MainActor
private func waitUntil(_ timeout: Double = 3, _ condition: @MainActor () -> Bool) async -> Bool {
    let end = Date().addingTimeInterval(timeout)
    while Date() < end {
        if condition() { return true }
        try? await Task.sleep(for: .milliseconds(10))
    }
    return condition()
}

// MARK: - A2: our own close is never the house closing before message 2

@MainActor
final class AwayOwnCloseTests: XCTestCase {

    private func pinnedKeys() async -> AwayKeyStore {
        let keys = AwayKeyStore()
        keys.keep(await fakeEnrolment(house: FakeAwayHouse(), server: home))
        keys.pinHandshake(server: home)
        return keys
    }

    /// Our own stop in the middle of the handshake of a pinned house.
    func testOurOwnStopMidHandshakeIsNotAnUnansweredDAC2() async throws {
        try requireMlKem()
        let house = FakeAwayHouse()
        let transport = HangingTransport()
        let log = ClosedLog()
        let s = AwaySession(enrolment: await fakeEnrolment(house: house), transport: transport, version: "1.6.0",
                            handshakeTimeout: 30, closed: { log.add($0) }, pin: { AwayPqPin(speaks: true) })
        let dial = Task { try await s.connection() }
        let dialled = await waitUntil { transport.opens == 1 }
        XCTAssertTrue(dialled)
        try await Task.sleep(for: .milliseconds(100))
        await s.stop()
        do {
            _ = try await dial.value
            XCTFail("connected")
        } catch let closed as AwayClosed {
            XCTAssertNotEqual(closed, .dac2Unanswered)
            XCTAssertNotEqual(closed, .silent)
        } catch {
            // cancelled: also ours
        }
        XCTAssertEqual(transport.opens, 1, "no DAC1 dial")
        XCTAssertFalse(log.all.contains(.dac2Unanswered) || log.all.contains(.silent), "\(log.all)")
    }

    /// Our own stop in the middle of an unpinned house's DAC2 attempt.
    func testOurOwnStopMidHandshakeNeverFallsBackToDAC1() async throws {
        try requireMlKem()
        let house = FakeAwayHouse()
        let transport = HangingTransport()
        let log = ClosedLog()
        let s = AwaySession(enrolment: await fakeEnrolment(house: house), transport: transport, version: "1.6.0",
                            handshakeTimeout: 30, closed: { log.add($0) })
        let dial = Task { try await s.connection() }
        let dialled = await waitUntil { transport.opens == 1 }
        XCTAssertTrue(dialled)
        try await Task.sleep(for: .milliseconds(100))
        await s.stop()
        _ = try? await dial.value
        XCTAssertEqual(transport.opens, 1, "no DAC1 dial")
        XCTAssertFalse(log.all.contains(.silent), "\(log.all)")
    }

    /// The controller stopped (the person left, a newer dial is coming) while
    /// a pinned house's handshake was open.
    func testAStopMidHandshakeDoesNotBreakThePin() async throws {
        try requireMlKem()
        let keys = await pinnedKeys()
        let transport = HangingTransport()
        let c = AwayChatController(keys: keys, transport: transport, version: "1.6.0", server: { home },
                                   stopDelay: 0.01)
        c.homeChanged(atHome: false)
        c.chatOpened()
        let dialled = await waitUntil { transport.opens == 1 }
        XCTAssertTrue(dialled)
        try await Task.sleep(for: .milliseconds(100))
        c.activeChanged(false)
        let stopped = await waitUntil { transport.stops >= 1 }
        XCTAssertTrue(stopped)
        try await Task.sleep(for: .milliseconds(300))
        XCTAssertFalse(keys.pqLink(for: home).broken, "our own close is not the house's")
        XCTAssertFalse(keys.needsRecheck(home))
        XCTAssertEqual(keys.pqPin(for: home)?.speaks, true)
        XCTAssertEqual(transport.opens, 1)
    }

    /// A newer dial overtakes the old one: the old one's end never marks it.
    func testANewerDialOvertakingTheOldOneDoesNotBreakThePin() async throws {
        try requireMlKem()
        let keys = await pinnedKeys()
        let transport = HangingTransport()
        let c = AwayChatController(keys: keys, transport: transport, version: "1.6.0", server: { home },
                                   stopDelay: 0.01)
        c.homeChanged(atHome: false)
        c.chatOpened()
        let first = await waitUntil { transport.opens == 1 }
        XCTAssertTrue(first)
        try await Task.sleep(for: .milliseconds(100))
        c.activeChanged(false)
        c.activeChanged(true)
        let second = await waitUntil(5) { transport.opens == 2 }
        XCTAssertTrue(second, "the newer dial started: \(transport.opens)")
        try await Task.sleep(for: .milliseconds(300))
        XCTAssertFalse(keys.pqLink(for: home).broken, "the old dial's end is not the house closing")
        XCTAssertFalse(keys.needsRecheck(home))
        c.activeChanged(false)
    }

    /// The house itself closes before message 2 (a restart or an update looks
    /// the same): "can't reach your house", the pin kept, and never DAC1
    /// (R8F-IOS-FIXES-6).
    func testTheHouseClosingBeforeMessage2IsUnreachableAndKeepsThePin() async throws {
        try requireMlKem()
        let keys = await pinnedKeys()
        let transport = HangingTransport()
        let c = AwayChatController(keys: keys, transport: transport, version: "1.6.0", server: { home })
        c.homeChanged(atHome: false)
        c.chatOpened()
        let dialled = await waitUntil { transport.opens == 1 }
        XCTAssertTrue(dialled)
        try await Task.sleep(for: .milliseconds(100))
        await transport.hangUp()
        let failed = await awayEventually { c.phase == .failed(AwayStrings.unreachable) }
        XCTAssertTrue(failed, "\(c.phase)")
        XCTAssertFalse(keys.pqLink(for: home).broken, "a close before the house answers does not break the pin")
        XCTAssertNotEqual(c.phase, .failed(AwayStrings.futureProofLost))
        XCTAssertTrue(keys.needsRecheck(home), "the house is asked next time at home")
        XCTAssertEqual(transport.opens, 1, "and never says DAC1")
        c.activeChanged(false)
    }

    func testTheHouseClosingBeforeMessage2OnTheSessionIsDac2Unanswered() async throws {
        try requireMlKem()
        let transport = HangingTransport()
        let log = ClosedLog()
        let s = AwaySession(enrolment: await fakeEnrolment(house: FakeAwayHouse()), transport: transport,
                            version: "1.6.0", handshakeTimeout: 30, closed: { log.add($0) },
                            pin: { AwayPqPin(speaks: true) })
        let dial = Task { try await s.connection() }
        let dialled = await waitUntil { transport.opens == 1 }
        XCTAssertTrue(dialled)
        try await Task.sleep(for: .milliseconds(100))
        await transport.hangUp()
        do {
            _ = try await dial.value
            XCTFail("connected")
        } catch {
            XCTAssertEqual(error as? AwayClosed, .dac2Unanswered)
        }
        XCTAssertEqual(log.all, [.dac2Unanswered])
        await s.stop()
    }
}
