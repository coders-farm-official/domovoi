import Foundation
import XCTest
@testable import DomovoiKit

/// The owner's first-install findings, 2026-12-28 (iPhone test notes 1, 2, 4
/// and 6): a fresh install beside its house asks for the token on its own, the
/// status says what is happening now, a Yes to the away-chat offer is carried
/// out and said, and "Who's using this phone?" does not latch an empty list.
///
/// No token value appears in an assertion or a message: the stores hold test
/// strings and nothing here prints them.

// MARK: - the status words (finding 2)

final class ConnectionStatusTests: XCTestCase {

    private func status(
        socketUp: Bool = false, pairing: Bool = false, paired: Bool = true,
        tokenNeeded: Bool = false, unreachable: Bool = false, held: Bool = false,
        server: String = "http://192.168.1.20:6369"
    ) -> ConnectionStatus {
        connectionStatus(
            serverURL: server, socketUp: socketUp, pairingCheckRunning: pairing, paired: paired,
            tokenNeeded: tokenNeeded, unreachable: unreachable, held: held
        )
    }

    func testATryUnderWaySaysConnectingNotNotConnected() {
        XCTAssertEqual(.connecting, status(), "a paired phone whose socket is not up yet is trying")
        XCTAssertEqual("connecting\u{2026}", status().serverWord)
    }

    func testAPastedTokenBeingCheckedSaysPairing() {
        XCTAssertEqual(.pairing, status(pairing: true, paired: false, tokenNeeded: true))
        XCTAssertEqual("pairing\u{2026}", ConnectionStatus.pairing.serverWord)
    }

    func testNotConnectedIsOnlyForAFailedTryOrAHeldOne() {
        XCTAssertEqual(.notConnected, status(unreachable: true))
        XCTAssertEqual(.notConnected, status(held: true), "a refused token or a changed identity: nothing is tried")
        XCTAssertEqual(.notConnected, status(server: ""))
        XCTAssertEqual("not connected", ConnectionStatus.notConnected.serverWord)
    }

    func testALiveSocketIsConnectedWhateverElseIsTrue() {
        XCTAssertEqual(.connected, status(socketUp: true, pairing: true, unreachable: true))
    }

    func testAnUnpairedHouseThatAnsweredNeedsTheToken() {
        XCTAssertEqual(.needsToken, status(paired: false, tokenNeeded: true))
        XCTAssertFalse(ConnectionStatus.needsToken.isTrying)
        XCTAssertTrue(ConnectionStatus.connecting.isTrying)
    }

    func testTheHomePillFollowsTheSameWords() {
        func pill(_ s: ConnectionStatus, live: Bool = false) -> HomeHeaderState {
            HomeHeaderState(name: "domovoi", date: "mon 28 dec", live: live, paired: s != .needsToken, status: s)
        }
        XCTAssertEqual("connecting\u{2026}", pill(.connecting).liveLabel)
        XCTAssertEqual("pairing\u{2026}", pill(.pairing).liveLabel)
        XCTAssertEqual(HomeHeaderStrings.notLive, pill(.notConnected).liveLabel)
        XCTAssertEqual(HomeHeaderStrings.live, pill(.connected, live: true).liveLabel)
        XCTAssertEqual(ConnectionStatusStrings.explainConnecting, pill(.connecting).explanation)
        // A caller with no status reads as before.
        XCTAssertEqual(HomeHeaderStrings.notLive,
                       HomeHeaderState(name: "d", date: "x", live: false, paired: true).liveLabel)
    }
}

// MARK: - the shell asks for the token, and says what it is doing (findings 1, 2)

@MainActor
final class FirstConnectShellTests: XCTestCase {

    private let server = "http://10.0.0.42:6369"

    override func setUp() { super.setUp(); StubURLProtocol.reset() }
    override func tearDown() { StubURLProtocol.reset(); super.tearDown() }

    private func make(token: String?, pinned: Bool = true) -> (ShellModel, AppContainer, InMemoryShellStore) {
        let store = InMemoryShellStore(serverURL: server, token: token)
        store.trustServer(server, identity: pinned ? TestIdentity.real.pin : nil)
        store.upsertKnownServer(url: server, name: "kitchen-box")
        let container = AppContainer(
            store: store,
            vault: TokenVault(items: InMemoryKeychain()),
            lock: HouseholdLock(),
            clock: { 0 },
            configuration: StubURLProtocol.session(timeout: 2),
            log: { _, _ in }
        )
        let model = ShellModel(
            container: container,
            probe: { true },
            clock: { 0 },
            wait: { _ in try await Task.sleep(for: .seconds(3600)) },
            tick: { _ in try await Task.sleep(for: .seconds(3600)) },
            serverAnsweredAtStart: true
        )
        return (model, container, store)
    }

    private func proveIdentity(_ container: AppContainer, as identity: TestIdentity? = .real, networkChanged: Bool = false) async {
        StubURLProtocol.dispatch { request in
            guard request.url?.path == "/api/health" else { return .json("{}", status: 404) }
            guard let identity else { return .json(TestIdentity.noIdentityBody) }
            let challenge = request.url?.query?
                .split(separator: "&").first { $0.hasPrefix("challenge=") }
                .map { String($0.dropFirst("challenge=".count)) }
            return .json((try? identity.healthBody(challenge: challenge)) ?? "{}")
        }
        if networkChanged { container.identity.networkChanged() }
        guard let base = TokenScope.baseOf(server) else { return XCTFail("the server did not parse") }
        await container.identity.prepare(base)
    }

    /// **Finding 1.** A fresh install beside its house: the house answered and
    /// proved itself, no token is held, no read has been refused. The pairing
    /// screen is up without anyone finding the "pair" link.
    func testAHouseThatAnswersWithNoTokenHeldAsksForTheToken() async {
        let (model, container, _) = make(token: nil)
        defer { model.stop() }
        XCTAssertEqual(.workspace, model.screen, "nothing has proved the house yet")
        await proveIdentity(container)
        model.refresh()
        XCTAssertFalse(container.client.pairingRequired, "no read was refused: this is not the 401's doing")
        XCTAssertEqual(.pairing, model.screen)
        XCTAssertTrue(model.tokenNeeded)
        XCTAssertEqual(.needsToken, model.connectionStatus)
        XCTAssertTrue(model.pairingOffersTheTokenField)
    }

    /// The security review's MEDIUM: the flag is sticky, so the phone must stop
    /// asking when the gate later says no (another network, an impostor at the
    /// same address): a mismatch withdraws the prompt.
    func testThePromptIsWithdrawnWhenTheVerdictTurnsToMismatch() async {
        let (model, container, _) = make(token: nil)
        defer { model.stop() }
        await proveIdentity(container)
        model.refresh()
        XCTAssertEqual(.pairing, model.screen)
        await proveIdentity(container, as: .rogue, networkChanged: true)
        model.refresh()
        XCTAssertNotEqual(.pairing, model.screen, "an impostor at the address gets no paste box")
        XCTAssertNil(model.tokenNeededServer, "and the flag is dropped, not kept")
        XCTAssertFalse(model.tokenNeeded)
    }

    /// Unproven (a pinned house that now answers with no identity) withdraws it too.
    func testThePromptIsWithdrawnWhenTheVerdictTurnsToUnproven() async {
        let (model, container, _) = make(token: nil)
        defer { model.stop() }
        await proveIdentity(container)
        model.refresh()
        XCTAssertEqual(.pairing, model.screen)
        await proveIdentity(container, as: nil, networkChanged: true)
        model.refresh()
        XCTAssertNotEqual(.pairing, model.screen)
        XCTAssertNil(model.tokenNeededServer)
    }

    /// A house that is out of reach shows no pairing screen: the phone falls back
    /// to its own media, even with the flag set and the cache expired.
    func testAnUnreachableHouseShowsNoPairingScreen() async {
        let (model, container, _) = make(token: nil)
        defer { model.stop() }
        await proveIdentity(container)
        model.refresh()
        XCTAssertEqual(.pairing, model.screen)
        model.verdictArrived(true)
        XCTAssertEqual(.localMedia(.outOfReach), model.screen)
        XCTAssertEqual(.notConnected, model.connectionStatus)
        // The cache expiring (a new network, nothing cached yet) does not take
        // the screen away from a house that is in reach.
        model.verdictArrived(false)
        container.identity.networkChanged()
        XCTAssertEqual(.pairing, model.screen)
    }

    /// A house that offers no identity, on a phone with no pin, never opens the
    /// paste box by itself (it could be anything on the LAN).
    func testAnIdentityLessHouseGetsNoAutomaticPrompt() async {
        let (model, container, _) = make(token: nil, pinned: false)
        defer { model.stop() }
        await proveIdentity(container, as: nil)
        XCTAssertEqual(.legacy(offered: nil), container.identity.status?.verdict)
        model.refresh()
        XCTAssertEqual(.workspace, model.screen)
        XCTAssertFalse(model.tokenNeeded)
        XCTAssertEqual(.no, container.client.automaticPairingPrompt())
    }

    /// An `unavailable` answer (the web backend up, its core down) is never
    /// cached as a verdict, but it is the latest word: it withdraws a prompt
    /// that was standing on an older verified one.
    func testThePromptIsWithdrawnWhenTheHouseAnswersUnavailable() async {
        let (model, container, _) = make(token: nil)
        defer { model.stop() }
        await proveIdentity(container)
        model.refresh()
        XCTAssertEqual(.pairing, model.screen)
        StubURLProtocol.dispatch { request in
            request.url?.path == "/api/health" ? .json(TestIdentity.coreDownBody) : .json("{}", status: 404)
        }
        guard let base = TokenScope.baseOf(server) else { return XCTFail("the server did not parse") }
        _ = await container.identity.renew(base)
        guard case .unavailable = container.identity.status?.verdict else {
            return XCTFail("not unavailable: \(String(describing: container.identity.status?.verdict))")
        }
        XCTAssertEqual(.no, container.client.automaticPairingPrompt())
        model.refresh()
        XCTAssertNotEqual(.pairing, model.screen)
        XCTAssertNil(model.tokenNeededServer)
    }

    /// The way back: after the core answers unavailable and the prompt is
    /// withdrawn, the core answering verified again and the next "answered"
    /// event bring the pairing screen back.
    /// Keep the container's clock fixed here: the unavailable answer and the
    /// later verified one then share a time, and a tie goes to the
    /// non-verdict. So this fails if `record()` stopped clearing it. With a
    /// clock that moves, the newer-of rule would hide that.
    func testThePromptComesBackWhenTheCoreRecovers() async {
        let (model, container, _) = make(token: nil)
        defer { model.stop() }
        await proveIdentity(container)
        model.refresh()
        XCTAssertEqual(.pairing, model.screen)

        StubURLProtocol.dispatch { request in
            request.url?.path == "/api/health" ? .json(TestIdentity.coreDownBody) : .json("{}", status: 404)
        }
        guard let base = TokenScope.baseOf(server) else { return XCTFail("the server did not parse") }
        _ = await container.identity.renew(base)
        model.refresh()
        XCTAssertNotEqual(.pairing, model.screen, "withdrawn while the core is down")
        XCTAssertNil(model.tokenNeededServer)

        StubURLProtocol.dispatch { request in
            guard request.url?.path == "/api/health" else { return .json("{}", status: 404) }
            let challenge = request.url?.query?
                .split(separator: "&").first { $0.hasPrefix("challenge=") }
                .map { String($0.dropFirst("challenge=".count)) }
            return .json((try? TestIdentity.real.healthBody(challenge: challenge)) ?? "{}")
        }
        _ = await container.identity.renew(base)
        XCTAssertEqual(.yes, container.client.automaticPairingPrompt())
        model.reachEventArrived(.answered(server: server))
        XCTAssertEqual(.pairing, model.screen, "back once the core is verified again")
        XCTAssertTrue(model.tokenNeeded)
    }

    /// The same house, not proven: nothing invites a paste into it (A6-03).
    func testAHouseThatHasNotProvedItselfIsNotAskedForTheToken() async {
        let (model, _, _) = make(token: nil)
        defer { model.stop() }
        model.refresh()
        XCTAssertEqual(.workspace, model.screen)
        XCTAssertFalse(model.tokenNeeded)
    }

    func testAPairedPhoneIsNotAsked() async {
        let (model, container, _) = make(token: "household-abc")
        defer { model.stop() }
        await proveIdentity(container)
        model.refresh()
        XCTAssertEqual(.workspace, model.screen)
        XCTAssertFalse(model.tokenNeeded)
    }

    /// "Not now" still works, and a token ends the asking.
    func testNotNowAndAnAcceptedTokenEndIt() async {
        let (model, container, store) = make(token: nil)
        defer { model.stop() }
        await proveIdentity(container)
        model.refresh()
        XCTAssertEqual(.pairing, model.screen)
        model.dismissPairing()
        XCTAssertEqual(.workspace, model.screen)
        store.setToken("household-abc", for: server)
        model.pairingDone()
        XCTAssertFalse(model.tokenNeeded)
        XCTAssertEqual(.workspace, model.screen)
    }

    /// **Finding 2.** The status follows what is happening, not the socket.
    func testTheStatusSaysConnectingThenPairingThenConnected() async {
        let (model, _, _) = make(token: "household-abc")
        defer { model.stop() }
        XCTAssertEqual(.connecting, model.connectionStatus, "paired, socket not up, not out of reach")
        model.pairingCheckChanged(true)
        XCTAssertEqual(.pairing, model.connectionStatus)
        model.pairingCheckChanged(false)
        XCTAssertEqual(.connecting, model.connectionStatus)
        model.verdictArrived(true)
        XCTAssertEqual(.notConnected, model.connectionStatus, "out of reach, nothing in progress")
        model.verdictArrived(false)
        model.socketChanged(connected: true)
        XCTAssertEqual(.connected, model.connectionStatus)
    }
}

// MARK: - "Who's using this phone?" (finding 6)

@MainActor
final class WhoCardRosterRetryTests: XCTestCase {

    private let server = "http://192.168.1.20:6369"

    override func setUp() { super.setUp(); StubURLProtocol.reset() }
    override func tearDown() { StubURLProtocol.reset(); super.tearDown() }

    /// What `GET /api/people` answers, changed by the test.
    private final class House: @unchecked Sendable {
        private let lock = NSLock()
        private var answer = StubURLProtocol.Answer.json(#"{"detail":"X-Device-Token or admin session required"}"#, status: 401)
        private var reads = 0
        var peopleReads: Int { lock.lock(); defer { lock.unlock() }; return reads }
        func people(_ a: StubURLProtocol.Answer) { lock.lock(); answer = a; lock.unlock() }
        func install() {
            StubURLProtocol.dispatch { [self] request in
                guard let path = request.url?.path else { return .json("{}", status: 404) }
                if path == "/api/health" {
                    let challenge = request.url?.query?
                        .split(separator: "&").first { $0.hasPrefix("challenge=") }
                        .map { String($0.dropFirst("challenge=".count)) }
                    return .json((try? TestIdentity.real.healthBody(challenge: challenge)) ?? "{}")
                }
                guard path == "/api/people" else { return .json("{}", status: 404) }
                lock.lock(); reads += 1; let a = answer; lock.unlock()
                return a
            }
        }
    }

    private func shell(_ house: House) -> ShellModel {
        house.install()
        let store = InMemoryShellStore(serverURL: server, token: "household-abc")
        store.trustServer(server, identity: TestIdentity.real.pin)
        let container = AppContainer(
            store: store, vault: TokenVault(items: InMemoryKeychain()), lock: HouseholdLock(),
            clock: { 0 }, configuration: StubURLProtocol.session(timeout: 5)
        )
        return ShellModel(
            container: container,
            wait: { _ in try await Task.sleep(for: .seconds(3600)) },
            tick: { _ in try await Task.sleep(for: .seconds(3600)) },
            serverAnsweredAtStart: true
        )
    }

    private func settle(_ what: String, _ done: () -> Bool) async {
        for _ in 0..<500 where !done() { try? await Task.sleep(for: .milliseconds(10)) }
        XCTAssertTrue(done(), what)
    }

    /// A read that failed before the token existed stays **unread**, says so,
    /// and is read again: it is not an empty household for the rest of the run.
    func testAFailedReadStaysUnreadAndIsReadAgain() async {
        let house = House()
        let shell = shell(house)
        defer { shell.stop() }
        await shell.claims.loadPeople()
        XCTAssertNil(shell.claims.people, "a failed read is not an empty household")
        XCTAssertTrue(shell.claims.peopleFailed, "the card says try again")

        house.people(.json(#"[{"id":3,"name":"Sam"},{"id":7,"name":"Alex"}]"#))
        await shell.claims.loadPeople()
        XCTAssertEqual(["Sam", "Alex"], shell.claims.people?.map(\.name))
        XCTAssertFalse(shell.claims.peopleFailed)
    }

    /// The card's button.
    func testTryAgainReadsAgain() async {
        let house = House()
        let shell = shell(house)
        defer { shell.stop() }
        await shell.claims.loadPeople()
        XCTAssertTrue(shell.claims.peopleFailed)
        house.people(.json(#"[{"id":3,"name":"Sam"}]"#))
        shell.claims.retryPeople()
        await settle("the names were not read after try again") { shell.claims.people != nil }
        XCTAssertEqual(["Sam"], shell.claims.people?.map(\.name))
    }

    /// The token arrives: the names are read again without anybody asking.
    func testTheTokenArrivingReadsTheNamesAgain() async {
        let house = House()
        let shell = shell(house)
        defer { shell.stop() }
        await shell.claims.loadPeople()
        XCTAssertNil(shell.claims.people)
        house.people(.json(#"[{"id":3,"name":"Sam"}]"#))
        shell.pairingDone()
        await settle("the names were not read when the token arrived") { shell.claims.people != nil }
        XCTAssertEqual(["Sam"], shell.claims.people?.map(\.name))
    }

    /// The live link coming up retries a read that failed.
    func testTheLinkComingUpRetriesAFailedRead() async {
        let house = House()
        let shell = shell(house)
        defer { shell.stop() }
        await shell.claims.loadPeople()
        XCTAssertTrue(shell.claims.peopleFailed)
        house.people(.json(#"[{"id":3,"name":"Sam"}]"#))
        shell.socketConnectionChanged(true)
        await settle("the names were not read when the link came up") { shell.claims.people != nil }
    }

    /// A failed read at house A never shows (or blocks) names at house B.
    func testAFailedReadAtOneHouseNeverShowsNamesAtAnother() async {
        let house = House()
        let shell = shell(house)
        defer { shell.stop() }
        await shell.claims.loadPeople()
        XCTAssertTrue(shell.claims.peopleFailed)
        let other = "http://192.168.1.21:6369"
        shell.container.store.trustServer(other, identity: TestIdentity.real.pin)
        XCTAssertTrue(shell.container.store.setServerURL(other))
        XCTAssertNil(shell.claims.people, "house A's state is not house B's")
        house.people(.json(#"[{"id":9,"name":"Bo"}]"#))
        shell.refresh()
        await settle("house B's names were not read") { shell.claims.people != nil }
        XCTAssertEqual(["Bo"], shell.claims.people?.map(\.name))
    }

    /// A household that really has nobody is an answer, not a failure.
    func testAnEmptyHouseholdIsAnAnswer() async {
        let house = House()
        house.people(.json("[]"))
        let shell = shell(house)
        defer { shell.stop() }
        await shell.claims.loadPeople()
        XCTAssertEqual([], shell.claims.people?.map(\.name))
        XCTAssertFalse(shell.claims.peopleFailed)
        await shell.claims.loadPeople()
        XCTAssertEqual(1, house.peopleReads, "an answered read is not asked again")
    }
}

// MARK: - the Yes after pairing (finding 4)

@MainActor
final class AwayOfferYesTests: XCTestCase {

    private let home = "http://192.168.1.20:6369"

    private func refusal(_ status: Int, _ code: String) -> DomovoiError {
        .refused(ApiFailure(status: status, message: "HTTP \(status)", body: #"{"detail":"x","code":"\#(code)"}"#))
    }

    /// A Yes while the house is starting: said, tried again by itself, and on
    /// ready said "on".
    func testAYesToAStartingHouseRetriesByItselfAndSaysTheResult() async {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answers["POST /api/away/enroll"] = .failure(refusal(503, "starting"))
        let keys = AwayKeyStore()
        let slept = Shared(0)
        let ready = enrolAnswer(house, state: "ready")
        let clock = AwayClock(now: { 0 }, sleep: { _ in
            slept.mutate { $0 += 1 }
            // The house finishes starting while the phone waits.
            if slept.current == 2 { calls.answer("POST /api/away/enroll", ready) }
        })
        let (m, _) = awayModel(house, keys: keys, calls: calls, clock: clock)
        var said: [String] = []
        m.say = { said.append($0) }
        m.offerRetryEvery = 0

        await m.carryOutOffer()

        XCTAssertTrue(m.enrolled, "the Yes was carried out")
        XCTAssertEqual([AwayStrings.offerHouseStarting, AwayStrings.offerOn], said,
                       "said once that it is trying again, then the result where the Yes was tapped")
    }

    /// A Yes before the connection and token are ready waits for them.
    func testAYesWaitsForTheConnectionAndTheToken() async {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answer("POST /api/away/enroll", enrolAnswer(house, state: "ready"))
        let ready = Shared(false)
        let slept = Shared(0)
        let clock = AwayClock(now: { 0 }, sleep: { _ in
            slept.mutate { $0 += 1 }
            if slept.current == 2 { ready.set(true) }
        })
        let (m, _) = awayModel(house, calls: calls, clock: clock)
        var said: [String] = []
        m.say = { said.append($0) }
        m.connectionReady = { ready.current }
        m.offerRetryEvery = 0

        await m.carryOutOffer()

        XCTAssertEqual(1, calls.seen.filter { $0 == "POST /api/away/enroll" }.count,
                       "one enrolment, and only once it was ready")
        XCTAssertEqual([AwayStrings.offerWaitingForConnection, AwayStrings.offerOn], said)
        XCTAssertTrue(m.enrolled)
    }

    /// The person turns chat off while a Yes is still waiting to try again: the retry is
    /// cancelled and never enrols afterwards (L3).
    func testTurningItOffCancelsAYesStillTryingAgain() async {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answers["POST /api/away/enroll"] = .failure(refusal(503, "starting"))
        let release = Shared(false)
        // The wait between tries lasts until released, and ends at once when cancelled.
        let clock = AwayClock(now: { 0 }, sleep: { _ in
            while !release.current { try await Task.sleep(for: .milliseconds(5)) }
        })
        let (m, _) = awayModel(house, keys: AwayKeyStore(), calls: calls, clock: clock)
        m.offerRetryEvery = 0
        m.offerAnswered(true)
        let tried = await awayEventually { calls.seen.contains("POST /api/away/enroll") }
        XCTAssertTrue(tried)

        await m.turnOff()
        // The house is ready now, and the wait is over: a live retry would enrol here.
        calls.answer("POST /api/away/enroll", enrolAnswer(house, state: "ready"))
        release.set(true)
        try? await Task.sleep(for: .milliseconds(300))

        XCTAssertFalse(m.enrolled, "off stays off")
        XCTAssertEqual(1, calls.seen.filter { $0 == "POST /api/away/enroll" }.count, "no second try after off")
    }

    /// Off is asked while the Yes's enrol call is still on its way: when it returns the phone
    /// ends up not enrolled, and nothing tries again (L3, the in-flight case).
    func testTurningItOffWhileTheEnrolCallIsInFlightLeavesItOff() async {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":false,"state":null}"#)
        calls.answer("POST /api/away/enroll", enrolAnswer(house, state: "ready"))
        let inFlight = Shared(false)
        let release = Shared(false)
        let keys = AwayKeyStore()
        let (m, _) = awayModel(house, keys: keys, calls: calls, hold: { method, path in
            guard method == "POST", path.hasPrefix("/api/away/enroll") else { return }
            inFlight.set(true)
            while !release.current { try? await Task.sleep(for: .milliseconds(5)) }
        })
        m.offerRetryEvery = 0
        m.offerAnswered(true)
        let started = await awayEventually { inFlight.current }
        XCTAssertTrue(started)

        await m.turnOff()          // the model is busy enrolling: the off is kept, not dropped
        release.set(true)
        try? await Task.sleep(for: .milliseconds(500))

        XCTAssertFalse(m.enrolled, "off wins over the call that was in flight")
        XCTAssertNil(keys.enrolment, "the keys it made are gone")
        XCTAssertEqual(1, calls.seen.filter { $0 == "POST /api/away/enroll" }.count, "no retry")
        XCTAssertTrue(calls.seen.contains("DELETE /api/away/enroll"),
                      "the house was told: the unenroll ran outside the cancelled Yes")
    }

    /// A refusal waiting cannot change is said at once, not retried.
    func testARefusalThatWaitingCannotChangeIsSaidAtOnce() async {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answers["POST /api/away/enroll"] = .failure(refusal(409, "away_off"))
        let (m, _) = awayModel(house, calls: calls)
        var said: [String] = []
        m.say = { said.append($0) }
        m.offerRetryEvery = 0

        await m.carryOutOffer()

        XCTAssertEqual([AwayStrings.awayOff], said)
        XCTAssertEqual(1, calls.seen.filter { $0 == "POST /api/away/enroll" }.count)
        XCTAssertFalse(m.enrolled)
    }

    /// A house that never gets ready: not silent. The reason is said, with
    /// where to try by hand.
    func testAYesThatNeverSucceedsIsNeverSilent() async {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answers["POST /api/away/enroll"] = .failure(refusal(503, "starting"))
        let (m, _) = awayModel(house, calls: calls, clock: AwayClock(now: { 0 }, sleep: { _ in }))
        var said: [String] = []
        m.say = { said.append($0) }
        m.offerRetryEvery = 0
        m.offerTries = 3

        await m.carryOutOffer()

        XCTAssertEqual(AwayStrings.offerHouseStarting, said.first)
        XCTAssertEqual(AwayStrings.offerGaveUp(AwayStrings.houseStarting), said.last)
        XCTAssertEqual(3, calls.seen.filter { $0 == "POST /api/away/enroll" }.count)
        XCTAssertFalse(m.enrolled)
    }

    /// A refusal waiting cannot change is never retried: counted.
    func testRefusedYesesAreNotRetried() async {
        for (status, code, line) in [(409, "guest", AwayStrings.guestPhone), (409, "away_off", AwayStrings.awayOff),
                                     (409, "internet_off", AwayStrings.internetOff), (403, "lan_only", AwayStrings.homeNetworkOnly)] {
            let calls = AwayCalls()
            calls.answers["POST /api/away/enroll"] = .failure(refusal(status, code))
            let (m, _) = awayModel(FakeAwayHouse(), calls: calls)
            var said: [String] = []
            m.say = { said.append($0) }
            m.offerRetryEvery = 0
            await m.carryOutOffer()
            XCTAssertEqual(1, calls.seen.filter { $0 == "POST /api/away/enroll" }.count, code)
            XCTAssertEqual([line], said, code)
        }
    }

    /// An enrolment that ends with no refusal (the keys were wiped while it was
    /// on its way) still says so.
    func testAYesThatEndsWithNoRefusalIsNeverSilent() async {
        let house = FakeAwayHouse()
        let keys = AwayKeyStore()
        let calls = AwayCalls()
        calls.answer("POST /api/away/enroll", enrolAnswer(house, state: "ready"))
        let transport = FakeAwayTransport(house: house)
        let api = AwayEnrolApi(deviceID: { "ios-1" }, identity: { AwayTestIdentity.publicKey }) { m, p, b, h throws(DomovoiError) in
            keys.wipe()
            return try calls.call(m, p, b, h)
        }
        let home = home
        let m = AwayModel(keys: keys, api: api, transport: transport, version: "1.5.0", server: { home })
        var said: [String] = []
        m.say = { said.append($0) }
        m.offerRetryEvery = 0
        await m.carryOutOffer()
        XCTAssertFalse(m.enrolled)
        XCTAssertEqual([AwayStrings.somethingWrong], said)
    }

    /// A server change cancels a Yes that is waiting: nothing is enrolled with
    /// house B, and nothing is said about it.
    func testAServerChangeCancelsTheYes() async {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answer("POST /api/away/enroll", enrolAnswer(house, state: "ready"))
        let active = Shared("http://192.168.1.20:6369")
        let transport = FakeAwayTransport(house: house)
        let api = AwayEnrolApi(deviceID: { "ios-1" }, identity: { AwayTestIdentity.publicKey }) { m, p, b, h throws(DomovoiError) in
            try calls.call(m, p, b, h)
        }
        let m = AwayModel(keys: AwayKeyStore(), api: api, transport: transport, version: "1.5.0", server: { active.current })
        var said: [String] = []
        m.say = { said.append($0) }
        m.connectionReady = { false }
        m.offerRetryEvery = 0.01
        m.offerAnswered(true)
        try? await Task.sleep(for: .milliseconds(100))
        active.set("http://192.168.1.21:6369")
        m.serverChanged()
        m.connectionReady = { true }
        try? await Task.sleep(for: .milliseconds(200))
        XCTAssertEqual(0, calls.seen.filter { $0 == "POST /api/away/enroll" }.count, "nothing enrolled with house B")
        XCTAssertEqual([AwayStrings.offerWaitingForConnection], said, "only the waiting line, said before the switch")
        XCTAssertFalse(m.enrolled)
    }

    /// Tapping Yes on the offer goes through the same path.
    func testTappingYesRunsIt() async {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answer("POST /api/away/enroll", enrolAnswer(house, state: "ready"))
        let (m, _) = awayModel(house, calls: calls)
        var said: [String] = []
        m.say = { said.append($0) }
        m.offerAnswered(true)
        let deadline = Date().addingTimeInterval(10)
        while said.isEmpty, Date() < deadline { try? await Task.sleep(for: .milliseconds(10)) }
        XCTAssertEqual([AwayStrings.offerOn], said)
        XCTAssertTrue(m.enrolled)
    }
}
