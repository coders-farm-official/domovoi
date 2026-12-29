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

    // Persisted: the note outlives the app (Android's prefs.awayNotes).

    func testTheSavedNoteSurvivesARelaunch() async {
        let house = FakeAwayHouse()
        let items = InMemoryKeychain()
        let flags = SavedStateBox()
        let keys = AwayKeyStore(items: items, flags: flags)
        keys.keep(await fakeEnrolment(house: house, server: home))
        let (m, _) = awayModel(house, keys: keys)
        let c = m.controller
        c.homeChanged(atHome: false)
        c.chatOpened()
        let up = await awayEventually { c.phase == .ready }
        XCTAssertTrue(up)
        await house.send(.houseBye, 0, #"{"code":"away_off"}"#)
        let said = await awayEventually { c.phase == .failed(AwayStrings.awayOff) }
        XCTAssertTrue(said)
        c.chatClosed()
        let stopped = await awayEventually { !c.running }
        XCTAssertTrue(stopped)

        // A new process: new store and model over what is on disk.
        let (fresh, _) = awayModel(house, keys: AwayKeyStore(items: items, flags: flags))
        XCTAssertEqual(fresh.savedNote, AwayStrings.awayOff)
        XCTAssertEqual(ChatStatusMap.status(ChatStatusInput(link: .idle, note: fresh.savedNote)).view?.stage, .off)
    }

    func testTheHomeStatusNoteSurvivesARelaunchAndTheHouseComingBackClearsIt() async {
        let house = FakeAwayHouse()
        let items = InMemoryKeychain()
        let flags = SavedStateBox()
        let keys = AwayKeyStore(items: items, flags: flags)
        keys.keep(await fakeEnrolment(house: house, server: home))
        let calls = AwayCalls()
        let (m, _) = awayModel(house, keys: keys, calls: calls)
        m.controller.homeChanged(atHome: true)
        calls.answer("GET /api/away/status", #"{"house":"internet_off","enrolled":true,"state":null}"#)
        await m.checkAtHome(force: true)

        let (fresh, _) = awayModel(house, keys: AwayKeyStore(items: items, flags: flags), calls: calls)
        fresh.controller.homeChanged(atHome: false)
        XCTAssertEqual(fresh.savedNote, AwayStrings.internetOff, "kept on disk, not only in memory")

        // The house is on again when next read at home.
        fresh.controller.homeChanged(atHome: true)
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":true,"state":"ready"}"#)
        await fresh.checkAtHome(force: true)
        fresh.controller.homeChanged(atHome: false)
        XCTAssertNil(fresh.savedNote)
        XCTAssertNil(AwayKeyStore(items: items, flags: flags).note(home))
    }

    func testANoteIsKeptPerHouseAndTurningOffOrSettingUpAgainClearsIt() async {
        let house = FakeAwayHouse()
        let keys = AwayKeyStore()
        keys.keep(await fakeEnrolment(house: house, server: home))
        keys.setNote(AwayStrings.awayOff, server: home)
        XCTAssertEqual(keys.note(home), AwayStrings.awayOff)
        XCTAssertNil(keys.note("http://192.168.1.99:6369"), "another house has no note")
        keys.setNote(nil, server: "http://192.168.1.99:6369")
        XCTAssertEqual(keys.note(home), AwayStrings.awayOff, "another house can't clear it")
        let (m, _) = awayModel(house, keys: keys)
        m.keysChanged()
        XCTAssertNil(keys.note(home), "keys came or went: what was said is over")
    }

    // MARK: proof the house was there (AwayHeard, onHeard)

    private func ready(_ hand: HandClock, failOpens: Int = 0) async -> (AwayModel, FakeAwayTransport, FakeAwayHouse) {
        let house = FakeAwayHouse()
        let keys = AwayKeyStore()
        keys.keep(await fakeEnrolment(house: house, server: home))
        let (m, transport) = awayModel(house, keys: keys, clock: hand.clock)
        transport.failOpens = failOpens
        return (m, transport, house)
    }

    func testAFrameFromTheHouseIsRecordedAndNothingIsSentForIt() async {
        let hand = HandClock()
        let (m, transport, house) = await ready(hand)
        let c = m.controller
        c.homeChanged(atHome: false)
        c.chatOpened()
        let up = await awayEventually { c.phase == .ready }
        XCTAssertTrue(up)
        let at = c.heard?.heardAt
        XCTAssertEqual(at, hand.now, "the handshake")
        hand.advance(50)
        await house.send(.pong, 0)
        let later = await awayEventually { c.heard?.heardAt == hand.now }
        XCTAssertTrue(later, "a pong is a frame: it proves the house")
        XCTAssertTrue(c.proofFresh)
        XCTAssertEqual(transport.opens, 1, "recording a frame dials and sends nothing")
        hand.advance(106)
        XCTAssertFalse(c.proofFresh, "older than the window")
    }

    func testAFailedAttemptDropsTheProof() async {
        let hand = HandClock()
        let (m, _, _) = await ready(hand, failOpens: 50)
        let c = m.controller
        c.heard?.record()
        c.homeChanged(atHome: false)
        c.chatOpened()
        let failed = await awayEventually { if case .failed = c.phase { return true } else { return false } }
        XCTAssertTrue(failed)
        XCTAssertNil(c.heard?.heardAt)
        XCTAssertFalse(c.proofFresh)
        c.chatClosed()
    }

    func testAClosedConnectionDropsTheProof() async {
        let hand = HandClock()
        let (m, _, house) = await ready(hand)
        let c = m.controller
        c.homeChanged(atHome: false)
        c.chatOpened()
        let up = await awayEventually { c.phase == .ready }
        XCTAssertTrue(up)
        XCTAssertTrue(c.proofFresh)
        await house.hangUp()
        let dropped = await awayEventually { c.heard?.heardAt == nil || c.heard == nil }
        XCTAssertTrue(dropped, "a closed connection drops the proof")
        c.chatClosed()
    }

    func testAStopDropsTheProofAndALateFrameCantBringItBack() async {
        let hand = HandClock()
        let (m, _, _) = await ready(hand)
        let c = m.controller
        c.homeChanged(atHome: false)
        c.chatOpened()
        let up = await awayEventually { c.phase == .ready }
        XCTAssertTrue(up)
        let old = c.heard
        XCTAssertNotNil(old?.heardAt)
        c.chatClosed()
        let stopped = await awayEventually { !c.running }
        XCTAssertTrue(stopped)
        XCTAssertNil(c.heard, "the session's proof is let go")
        // A frame decrypted just before the close, recorded just after it.
        old?.record()
        XCTAssertNil(old?.heardAt)
        XCTAssertFalse(c.proofFresh, "phase .off never shows a fresh proof")
        XCTAssertEqual(c.phase, .off)
    }

    func testAnOlderSessionsFrameDoesNotProveANewerOne() async {
        let hand = HandClock()
        let (m, _, _) = await ready(hand)
        let c = m.controller
        c.homeChanged(atHome: false)
        c.chatOpened()
        var up = await awayEventually { c.phase == .ready }
        XCTAssertTrue(up)
        let first = c.heard
        c.chatClosed()
        let stopped = await awayEventually { !c.running }
        XCTAssertTrue(stopped)
        hand.advance(300)
        c.chatOpened()
        up = await awayEventually { c.phase == .ready }
        XCTAssertTrue(up)
        let second = c.heard
        XCTAssertFalse(first === second)
        let proved = second?.heardAt
        hand.advance(10)
        first?.record()   // the old session's closure, firing late
        XCTAssertEqual(second?.heardAt, proved, "the old session proves nothing for the new one")
        XCTAssertNil(first?.heardAt)
        c.chatClosed()
    }

    // MARK: Try now over the real client

    func testTryNowWhileTheControllersOwnConnectIsRunningDoesNotDialTwice() async throws {
        let house = FakeAwayHouse { m in [(.resp, m.req, #"{"threads":[]}"#, false)] }
        let transport = FakeAwayTransport(house: house)
        let session = AwaySession(enrolment: await fakeEnrolment(house: house), transport: transport,
                                  version: "1.5.0", handshakeTimeout: 5)
        let client = AwayChatClient(session: session)
        // The controller's own connect and a person's tap, at the same time.
        async let own = session.connection()
        async let tapped: Void = client.probe()
        _ = try await own
        try await tapped
        XCTAssertEqual(transport.opens, 1, "one dial, shared")
        // And again on the open connection: still one.
        try await client.probe()
        XCTAssertEqual(transport.opens, 1)
        await session.stop()
    }

    func testTryNowOnAClosedConnectionRedialsOnceLikeAnyRequest() async throws {
        let house = FakeAwayHouse { m in [(.resp, m.req, #"{"threads":[]}"#, false)] }
        let transport = FakeAwayTransport(house: house)
        let session = AwaySession(enrolment: await fakeEnrolment(house: house), transport: transport,
                                  version: "1.5.0", handshakeTimeout: 5)
        let client = AwayChatClient(session: session)
        try await client.probe()
        await house.hangUp()
        try? await Task.sleep(for: .milliseconds(100))
        try await client.probe()
        XCTAssertEqual(transport.opens, 2, "the closed link is dialled again, once")
        await session.stop()
    }

    func testAHouseGoneForgetsItsSavedNoteButTheCallbackAloneDoesNot() async {
        let house = FakeAwayHouse()
        let keys = AwayKeyStore()
        keys.keep(await fakeEnrolment(house: house, server: home))
        final class Told: @unchecked Sendable { var list: [String] = [] }
        let told = Told()
        keys.houseGone = { told.list.append($0) }
        keys.setNote(AwayStrings.awayOff, server: home)
        // The callback is only told (the app drops the unsent messages with it).
        keys.houseGone?(home)
        XCTAssertEqual(keys.note(home), AwayStrings.awayOff)
        // A wipe of that house's keys takes the note with it.
        keys.wipe(server: home)
        XCTAssertNil(keys.note(home))
        XCTAssertEqual(told.list.count, 2)

        keys.keep(await fakeEnrolment(house: house, server: home))
        keys.setNote(AwayStrings.notSetUpAnyMore, server: home)
        keys.wipe()
        XCTAssertNil(keys.note(home))
    }
}
