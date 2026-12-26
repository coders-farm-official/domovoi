import XCTest
@testable import DomovoiKit

private let home = "http://192.168.1.20:6369"

/// A door a test holds shut and opens.
private final class Gate: @unchecked Sendable {
    private let lock = NSLock()
    private var open = false
    private var waiters: [CheckedContinuation<Void, Never>] = []

    func wait() async {
        await withCheckedContinuation { (c: CheckedContinuation<Void, Never>) in
            lock.lock()
            if open { lock.unlock(); c.resume(); return }
            waiters.append(c)
            lock.unlock()
        }
    }

    func release() {
        lock.lock()
        open = true
        let all = waiters
        waiters = []
        lock.unlock()
        all.forEach { $0.resume() }
    }
}

/// The house stage over the real away controller: the two iPhone defects the
/// design note named, each proved, and the proof the header's green needs.
@MainActor
final class HouseStageAwayTests: XCTestCase {

    private func setUpAway() async -> (AwayModel, FakeAwayTransport, FakeAwayHouse) {
        let house = FakeAwayHouse()
        let keys = AwayKeyStore()
        keys.keep(await fakeEnrolment(house: house, server: home))
        let (m, transport) = awayModel(house, keys: keys)
        return (m, transport, house)
    }

    // Defect 1: "Connecting…" staying over a reply that has arrived.
    func testARequestThatWorkedTakesConnectingOffTheStage() async {
        let (m, transport, _) = await setUpAway()
        let gate = Gate()
        transport.onOpen = { await gate.wait() }
        let c = m.controller
        c.homeChanged(atHome: false)
        c.chatOpened()
        let connecting = await awayEventually { c.phase == .connecting }
        XCTAssertTrue(connecting)
        func status(answered: Bool) -> ChatStatus {
            ChatStatusMap.status(ChatStatusInput(link: StageLink(c.phase), answered: answered))
        }
        XCTAssertEqual(status(answered: false).view?.stage, .connecting)
        // A reply is on screen while the header still says connecting: no stage.
        XCTAssertNil(status(answered: true).view)
        // And the answered request (``ChatModel/awayAnswered``) moves the header on.
        c.linkAnswered()
        XCTAssertEqual(c.phase, .ready)
        XCTAssertNil(status(answered: false).view)
        XCTAssertTrue(status(answered: false).connected)
        gate.release()
        c.chatClosed()
    }

    // Defect 2: the saved "turned off" note, after the link is gone.
    func testTheHousesGoodbyeIsKeptForTheConversation() async {
        let (m, _, house) = await setUpAway()
        let c = m.controller
        XCTAssertNil(m.savedNote)
        c.homeChanged(atHome: false)
        c.chatOpened()
        let up = await awayEventually { c.phase == .ready }
        XCTAssertTrue(up)
        XCTAssertNotNil(c.heard?.heardAt, "the handshake is proof the house was there")
        await house.send(.houseBye, 0, #"{"code":"away_off"}"#)
        let said = await awayEventually { c.phase == .failed(AwayStrings.awayOff) }
        XCTAssertTrue(said, "phase \(c.phase)")
        XCTAssertNil(c.heard?.heardAt, "a closed connection drops the proof")
        c.chatClosed()
        let stopped = await awayEventually { !c.running }
        XCTAssertTrue(stopped)
        XCTAssertEqual(c.phase, .off, "the header has nothing left to say")
        // The conversation still says why.
        XCTAssertEqual(m.savedNote, AwayStrings.awayOff)
        let s = ChatStatusMap.status(ChatStatusInput(link: StageLink(c.phase), note: m.savedNote))
        XCTAssertEqual(s.view?.stage, .off)
    }

    func testTheHouseSayingItIsOffAtHomeIsTheSavedNoteAwayToo() async {
        let house = FakeAwayHouse()
        let keys = AwayKeyStore()
        keys.keep(await fakeEnrolment(house: house, server: home))
        let calls = AwayCalls()
        let (m, _) = awayModel(house, keys: keys, calls: calls)
        m.controller.homeChanged(atHome: true)
        calls.answer("GET /api/away/status", #"{"house":"internet_off","enrolled":true,"state":null}"#)
        await m.checkAtHome(force: true)
        m.controller.homeChanged(atHome: false)
        XCTAssertEqual(m.savedNote, AwayStrings.internetOff)
        XCTAssertEqual(ChatStatusMap.status(ChatStatusInput(link: .idle, note: m.savedNote)).view?.stage, .internetOff)
    }

    func testAShuttingDownGoodbyeMakesAWaitingMessageRestarting() async {
        let (m, _, house) = await setUpAway()
        let c = m.controller
        c.homeChanged(atHome: false)
        c.chatOpened()
        let up = await awayEventually { c.phase == .ready }
        XCTAssertTrue(up)
        XCTAssertFalse(c.goodbye)
        await house.send(.houseBye, 0, #"{"code":"shutting_down"}"#)
        let said = await awayEventually { c.goodbye }
        XCTAssertTrue(said)
        let s = ChatStatusMap.status(ChatStatusInput(link: StageLink(c.phase), waiting: 1, goodbye: c.goodbye))
        XCTAssertEqual(s.view?.stage, .restarting)
        // Nothing says "restarting" without that goodbye.
        XCTAssertEqual(ChatStatusMap.status(ChatStatusInput(link: StageLink(c.phase), waiting: 1)).view?.stage, .waiting)
        c.chatClosed()
    }

    func testAConnectionThatWorkedClearsTheGoodbye() async {
        let (m, _, house) = await setUpAway()
        let c = m.controller
        c.homeChanged(atHome: false)
        c.chatOpened()
        _ = await awayEventually { c.phase == .ready }
        await house.send(.houseBye, 0, #"{"code":"shutting_down"}"#)
        _ = await awayEventually { c.goodbye }
        c.linkAnswered()
        XCTAssertFalse(c.goodbye)
        XCTAssertNil(c.houseNote)
        c.chatClosed()
    }
}
