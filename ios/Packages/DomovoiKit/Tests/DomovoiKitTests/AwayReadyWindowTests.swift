import XCTest
@testable import DomovoiKit

private let home = "http://192.168.1.20:6369"

/// "Getting ready" is only for the window when a house may still be
/// publishing its onion. After it, with the onion still missing, the chat
/// says the house isn't answering, never "getting ready" (R8M).
@MainActor
final class AwayReadyWindowTests: XCTestCase {

    private func setUpAway(_ clock: HandClock, status: String? = nil)
        async -> (AwayModel, FakeAwayTransport, AwayKeyStore, AwayCalls) {
        let house = FakeAwayHouse()
        let keys = AwayKeyStore()
        keys.wallClock = { clock.now }
        keys.keep(await fakeEnrolment(house: house, server: home))
        keys.noteState("publishing", server: home)
        let calls = AwayCalls()
        let (m, transport) = awayModel(house, keys: keys, calls: calls, clock: clock.clock, readyWindow: 600)
        return (m, transport, keys, calls)
    }

    func testTheLinesAreExact() {
        XCTAssertEqual(AwayStrings.houseNotAnswering, "Your house isn't answering. Away chat may be off \u{2014} check at home.")
    }

    func testInsideTheWindowItSaysGettingReady() async {
        let clock = HandClock()
        let (m, transport, _, _) = await setUpAway(clock)
        transport.failOpens = 1_000
        let c = m.controller
        c.homeChanged(atHome: false)
        c.chatOpened()
        XCTAssertEqual(c.phase, .gettingReady)
        let tried = await awayEventually { transport.opens >= 3 }
        XCTAssertTrue(tried)
        clock.advance(599)
        let more = transport.opens
        _ = await awayEventually { transport.opens >= more + 2 }
        XCTAssertEqual(c.phase, .gettingReady, "599 s after the first failure is still the window")
    }

    func testPastTheWindowWithTheOnionStillMissingItSaysTheHouseIsNotAnswering() async {
        let clock = HandClock()
        let (m, transport, _, _) = await setUpAway(clock)
        transport.failOpens = 1_000
        let c = m.controller
        c.homeChanged(atHome: false)
        c.chatOpened()
        let tried = await awayEventually { transport.opens >= 2 }
        XCTAssertTrue(tried)
        clock.advance(601)
        let said = await awayEventually { c.phase == .failed(AwayStrings.houseNotAnswering) }
        XCTAssertTrue(said, "phase \(c.phase)")
        // It keeps trying quietly, and never goes back to "getting ready".
        let before = transport.opens
        let kept = await awayEventually { transport.opens >= before + 2 }
        XCTAssertTrue(kept)
        XCTAssertEqual(c.phase, .failed(AwayStrings.houseNotAnswering))
    }

    /// The quiet retries after the window never put "Connecting…" over the
    /// line: the header is sampled at the start of every try, not polled.
    func testQuietRetriesNeverShowConnectingOverTheNotAnsweringLine() async {
        let clock = HandClock()
        let (m, transport, _, _) = await setUpAway(clock)
        transport.failOpens = 1_000
        let c = m.controller
        let seen = PhaseLog()
        transport.onOpen = { await MainActor.run { seen.add(c.phase) } }
        c.homeChanged(atHome: false)
        c.chatOpened()
        _ = await awayEventually { transport.opens >= 2 }
        clock.advance(601)
        let said = await awayEventually { c.phase == .failed(AwayStrings.houseNotAnswering) }
        XCTAssertTrue(said, "phase \(c.phase)")
        let mark = seen.count
        let kept = await awayEventually { transport.opens >= mark + 3 }
        XCTAssertTrue(kept)
        let after = seen.phases.dropFirst(mark)
        XCTAssertFalse(after.isEmpty)
        for phase in after {
            XCTAssertEqual(phase, .failed(AwayStrings.houseNotAnswering), "a quiet retry flickered to \(phase)")
        }
    }

    /// Security condition 5 on the phone: the header's failure line lives in
    /// the controller's phase only (there is no saved note to seed it). A
    /// re-check read that fails changes nothing and clears nothing; only the
    /// house's answer over the link does.
    func testAFailingRecheckLeavesTheShownFailureAndASuccessClearsIt() async {
        let clock = HandClock()
        let (m, transport, _, _) = await setUpAway(clock)
        transport.failOpens = 1_000
        let c = m.controller
        let seen = PhaseLog()
        transport.onOpen = { await MainActor.run { seen.add(c.phase) } }
        c.homeChanged(atHome: false)
        c.chatOpened()
        _ = await awayEventually { transport.opens >= 2 }
        clock.advance(601)
        let said = await awayEventually { c.phase == .failed(AwayStrings.houseNotAnswering) }
        XCTAssertTrue(said)
        let link = AwayRecheckTests.CountingLink()
        link.listError = AwayTransportError.unreachable("down")
        let store = InMemoryShellStore(serverURL: "http://192.168.1.20:6369", token: "household-abc")
        let container = AppContainer(store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(),
                                     clock: { 0 }, configuration: StubURLProtocol.session(timeout: 1))
        let chat = ChatModel(in: container, deviceID: "ios-1", pins: ChatPinBook(place: SavedStateBox()),
                             nowMs: { Int64(clock.now * 1000) })
        chat.awayAnswered = { [weak c] error in if error == nil { c?.linkAnswered() } }
        chat.useAway(link)
        try? await Task.sleep(for: .milliseconds(150))
        XCTAssertEqual(c.phase, .failed(AwayStrings.houseNotAnswering), "the first reads failed: nothing softer")
        clock.advance(31)
        chat.awayTrigger(.activation, headerFailed: true)
        try? await Task.sleep(for: .milliseconds(150))
        XCTAssertEqual(c.phase, .failed(AwayStrings.houseNotAnswering), "a failing re-check leaves the line")
        link.listError = nil
        transport.failOpens = 0
        clock.advance(31)
        chat.awayTrigger(.activation, headerFailed: true)
        let cleared = await awayEventually { c.phase == .ready }
        XCTAssertTrue(cleared, "the house answered: it clears")
    }

    final class PhaseLog: @unchecked Sendable {
        private(set) var phases: [AwayChatController.Phase] = []
        var count: Int { phases.count }
        @MainActor func add(_ p: AwayChatController.Phase) { phases.append(p) }
    }

    func testALaterSuccessfulConnectClearsIt() async {
        let clock = HandClock()
        let (m, transport, keys, _) = await setUpAway(clock)
        transport.failOpens = 1_000
        let c = m.controller
        c.homeChanged(atHome: false)
        c.chatOpened()
        _ = await awayEventually { transport.opens >= 2 }
        clock.advance(601)
        let said = await awayEventually { c.phase == .failed(AwayStrings.houseNotAnswering) }
        XCTAssertTrue(said)
        transport.failOpens = 0
        let ready = await awayEventually { c.phase == .ready }
        XCTAssertTrue(ready, "phase \(c.phase)")
        XCTAssertFalse(keys.gettingReady(home))
    }

    func testAtHomeAwayOffShowsOffAndReplacesTheStaleState() async {
        let clock = HandClock()
        let (m, transport, keys, calls) = await setUpAway(clock)
        transport.failOpens = 1_000
        let c = m.controller
        c.homeChanged(atHome: false)
        c.chatOpened()
        _ = await awayEventually { transport.opens >= 2 }
        clock.advance(601)
        _ = await awayEventually { c.phase == .failed(AwayStrings.houseNotAnswering) }
        // Home again: the house says away chat is off.
        c.homeChanged(atHome: true)
        calls.answer("GET /api/away/status", #"{"house":"away_off","enrolled":false,"state":null}"#)
        await m.checkAtHome(force: true)
        XCTAssertEqual(m.line, AwayStrings.awayOff)
        XCTAssertNotEqual(c.phase, .failed(AwayStrings.houseNotAnswering))
        XCTAssertFalse(keys.gettingReady(home), "the stale \"getting ready\" is gone")
        // Away again: not "getting ready" for a house that said it is off.
        transport.failOpens = 1
        c.homeChanged(atHome: false)
        let notReady = await awayEventually { c.phase != .gettingReady }
        XCTAssertTrue(notReady)
        XCTAssertNotEqual(c.phase, .gettingReady)
    }

    // MARK: the window is the house's word, not the session

    func testReopeningAfterTheWindowSaysNotAnsweringAtOnce() async {
        let clock = HandClock()
        let (m, transport, _, _) = await setUpAway(clock)
        transport.failOpens = 1_000
        let c = m.controller
        c.homeChanged(atHome: false)
        c.chatOpened()
        _ = await awayEventually { transport.opens >= 2 }
        XCTAssertEqual(c.phase, .gettingReady, "inside the window")
        clock.advance(601)
        c.chatClosed()
        let stopped = await awayEventually { !c.running }
        XCTAssertTrue(stopped)
        let before = transport.opens
        c.chatOpened()
        let said = await awayEventually { c.phase == .failed(AwayStrings.houseNotAnswering) }
        XCTAssertTrue(said, "reopened: phase \(c.phase)")
        XCTAssertGreaterThan(transport.opens, before)
    }

    func testAFreshStartingHeardAtHomeGivesTheFullWindow() async {
        let clock = HandClock()
        let (m, transport, keys, calls) = await setUpAway(clock)
        clock.advance(601)
        let c = m.controller
        // Home: the house says it is starting now.
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":true,"state":"starting"}"#)
        await m.checkAtHome(force: true)
        XCTAssertTrue(keys.gettingReady(home))
        clock.advance(599)
        transport.failOpens = 1_000
        c.homeChanged(atHome: false)
        c.chatOpened()
        _ = await awayEventually { transport.opens >= 3 }
        XCTAssertEqual(c.phase, .gettingReady)
        clock.advance(2)
        let said = await awayEventually { c.phase == .failed(AwayStrings.houseNotAnswering) }
        XCTAssertTrue(said, "phase \(c.phase)")
    }

    func testALegacyUntimedFlagCountsAsExpired() async {
        let clock = HandClock()
        let (m, transport, keys, _) = await setUpAway(clock)
        var f = keys.readFlags()
        f.gettingReadyAt = nil
        keys.setFlags(f)
        XCTAssertTrue(keys.gettingReady(home))
        transport.failOpens = 1_000
        let c = m.controller
        c.homeChanged(atHome: false)
        c.chatOpened()
        let said = await awayEventually { c.phase == .failed(AwayStrings.houseNotAnswering) }
        XCTAssertTrue(said, "phase \(c.phase)")
    }

    func testAFutureDatedTimeCountsAsNow() async {
        let clock = HandClock()
        let (m, transport, keys, _) = await setUpAway(clock)
        var f = keys.readFlags()
        f.gettingReadyAt = clock.now + 1_000_000
        keys.setFlags(f)
        XCTAssertEqual(keys.gettingReadySince(home), clock.now)
        transport.failOpens = 1_000
        let c = m.controller
        c.homeChanged(atHome: false)
        c.chatOpened()
        _ = await awayEventually { transport.opens >= 2 }
        XCTAssertEqual(c.phase, .gettingReady)
        clock.advance(601)
        let said = await awayEventually { c.phase == .failed(AwayStrings.houseNotAnswering) }
        XCTAssertTrue(said, "phase \(c.phase)")
    }
}
