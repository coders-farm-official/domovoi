import Foundation
import XCTest
@testable import DomovoiKit

private let home = "http://192.168.1.20:6369"

private func starting(_ code: String = "starting") -> [DomovoiError] {
    let f = ApiFailure(status: 503, message: "HTTP 503", body: #"{"detail":"x","code":"\#(code)"}"#)
    return [.serverTrouble(f), .refused(f)]
}

/// Security round 8, R8-DAC2-1: a house that can speak DAC2 and is still
/// starting answers the enrolment 503 `starting` (nothing stored), signs no
/// status, and closes DAC1 hellos. The phone treats all three as "starting,
/// try again shortly".
@MainActor
final class AwayHouseStartingTests: XCTestCase {

    private let failed = "Your house couldn't turn on future-proof chat \u{2014} restarting it usually fixes this"
    private let lost = "Your house used to have future-proof protection and now doesn't. Connect on your home Wi-Fi to check it."
    private let chat = "Chat from away is future-proof."

    // MARK: 1. the enrolment

    func testTheStartingCodeIsItsOwnRefusalWithTheOwnersWords() {
        for e in starting() { XCTAssertEqual(AwayEnrolRefusal.of(e), .starting) }
        XCTAssertEqual(AwayEnrolRefusal.starting.line, "Your house is still starting. Try again in a minute.")
        XCTAssertEqual(AwayStrings.houseStarting, AwayEnrolRefusal.starting.line)
        XCTAssertNotEqual(AwayEnrolRefusal.of(starting("identity_unavailable")[0]), .starting)
    }

    func testAStartingHouseKeepsNothingSaysSoAndOffersTryAgain() async {
        for e in starting() {
            let calls = AwayCalls()
            calls.answers["POST /api/away/enroll"] = .failure(e)
            let keys = AwayKeyStore()
            let (m, _) = awayModel(FakeAwayHouse(), keys: keys, calls: calls)
            await m.turnOn()
            XCTAssertNil(keys.enrolment(for: home), "nothing saved")
            XCTAssertFalse(m.enrolled)
            XCTAssertEqual(m.line, AwayStrings.houseStarting)
            XCTAssertNotEqual(m.line, AwayStrings.somethingWrong, "not an error line")
            XCTAssertTrue(m.retryOffered, "Try again is offered")
            XCTAssertEqual(calls.seen, ["POST /api/away/enroll"])

            // Once it has started, the same button works.
            calls.answer("POST /api/away/enroll", enrolAnswer(FakeAwayHouse(), state: "ready"))
            await m.turnOn()
            XCTAssertTrue(m.enrolled)
            XCTAssertFalse(m.retryOffered)
        }
    }

    // MARK: 2. an unsigned status

    private func enrolled(_ keys: AwayKeyStore) async -> (AwayModel, AwayCalls) {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answer("POST /api/away/enroll", enrolAnswer(house, state: "ready"))
        let (m, _) = awayModel(house, keys: keys, calls: calls)
        m.serverVersion = { "1.6.0" }
        await m.turnOn()
        XCTAssertNotNil(keys.enrolment(for: home))
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":true,"state":"starting"}"#)
        calls.house.signs = false
        return (m, calls)
    }

    func testAnUnsignedStatusLeavesAPinnedHouseAndItsCardLineAsTheyWere() async {
        let keys = AwayKeyStore()
        let (m, _) = await enrolled(keys)
        keys.pinHandshake(server: home)
        keys.recordConnection(server: home, dac2: true)
        XCTAssertEqual(m.futureProofLine, chat)
        await m.checkAtHome(force: true)
        XCTAssertEqual(m.status?.keys, .notChecked("unsigned"))
        XCTAssertFalse(keys.pqLink(for: home).broken, "not a pin break")
        XCTAssertFalse(keys.pqLink(for: home).houseCheckFailed)
        XCTAssertEqual(keys.pqPin(for: home)?.speaks, true, "and still pinned")
        XCTAssertEqual(m.futureProofLine, chat)
    }

    func testAnUnsignedStatusKeepsABrokenCauseAndTheHouseCheckFailedLine() async {
        // Broken by the home check's v1 document from a 1.6.0 house.
        let keys = AwayKeyStore()
        let (m, _) = await enrolled(keys)
        keys.pinHandshake(server: home)
        keys.recordConnection(server: home, dac2: true)
        keys.markPinBroken(server: home, cause: .homeV1Document(houseCheckFailed: true))
        XCTAssertEqual(m.futureProofLine, failed)
        await m.checkAtHome(force: true)
        XCTAssertTrue(keys.pqLink(for: home).broken)
        XCTAssertTrue(keys.pqLink(for: home).houseCheckFailed, "cause kept")
        XCTAssertEqual(m.futureProofLine, failed)

        // Broken by an away close only: stays the "used to have" line.
        let keys2 = AwayKeyStore()
        let (m2, _) = await enrolled(keys2)
        keys2.pinHandshake(server: home)
        keys2.recordConnection(server: home, dac2: true)
        keys2.markPinBroken(server: home)
        await m2.checkAtHome(force: true)
        XCTAssertTrue(keys2.pqLink(for: home).broken)
        XCTAssertFalse(keys2.pqLink(for: home).houseCheckFailed)
        XCTAssertEqual(m2.futureProofLine, lost)
    }

    func testAnUnsignedStatusIsNeitherAHouseCheckFailureNorADowngradeNorAClear() async {
        // Unpinned 1.6.0 house: no "couldn't turn on" line from an unsigned answer.
        let keys = AwayKeyStore()
        let (m, _) = await enrolled(keys)
        keys.recordConnection(server: home, dac2: false)
        let before = m.futureProofLine
        await m.checkAtHome(force: true)
        XCTAssertFalse(keys.pqLink(for: home).houseCheckFailed)
        XCTAssertFalse(keys.pqLink(for: home).broken)
        XCTAssertEqual(m.futureProofLine, before)
        XCTAssertNotEqual(m.futureProofLine, failed)
        // Not checked: asked again at the next visit home.
        XCTAssertEqual(m.status?.keys, .notChecked("unsigned"))
        XCTAssertNil(m.status?.pqRefusal)
        XCTAssertFalse(m.status?.signedV1 ?? true)
    }

    // MARK: 2b. Set up again against a house that is still starting

    /// The house just started: its status was unsigned ("may not be set up"),
    /// and the enrolment says 503 `starting`. "Set up again" must not have
    /// thrown the keys or the pin away first.
    func testSetUpAgainAgainstAStartingHouseKeepsTheKeysAndThePinAndRetries() async throws {
        for e in starting() {
            let keys = AwayKeyStore()
            let (m, calls) = await enrolled(keys)
            keys.pinHandshake(server: home)
            keys.recordConnection(server: home, dac2: true)
            keys.markMaybeLapsed(home)
            let before = try XCTUnwrap(keys.enrolment(for: home))
            XCTAssertTrue(m.maybeLapsed)

            calls.answers["POST /api/away/enroll"] = .failure(e)
            await m.setUpAgainHere()
            let after = try XCTUnwrap(keys.enrolment(for: home), "the keys were wiped by a starting house")
            XCTAssertEqual(after.noisePrivate, before.noisePrivate)
            XCTAssertEqual(keys.pqPin(for: home)?.speaks, true, "the pin went")
            XCTAssertFalse(keys.pqLink(for: home).broken)
            XCTAssertEqual(m.line, AwayStrings.houseStarting)
            XCTAssertEqual(m.futureProofLine, chat, "no 'used to have' line")
            XCTAssertTrue(m.enrolled)

            // It has started: the same button works, and only then are the
            // keys replaced.
            calls.house.signs = true
            calls.answer("POST /api/away/enroll", enrolAnswer(FakeAwayHouse(), state: "ready"))
            await m.setUpAgainHere()
            let replaced = try XCTUnwrap(keys.enrolment(for: home))
            XCTAssertNotEqual(replaced.noisePrivate, before.noisePrivate)
            XCTAssertFalse(m.maybeLapsed)
        }
    }

    /// An unsigned status from a house that is starting is asked again while
    /// Settings follows it, with nothing lost between the asks.
    func testAnUnsignedStartingStatusIsAskedAgainAndLosesNothing() async throws {
        let keys = AwayKeyStore()
        let (m, calls) = await enrolled(keys)
        keys.pinHandshake(server: home)
        keys.recordConnection(server: home, dac2: true)
        let before = try XCTUnwrap(keys.enrolment(for: home))
        let follow = Task { @MainActor in await m.followStatus(every: 0.01) }
        let asked = await awayEventually(5) { calls.seen.filter { $0 == "GET /api/away/status" }.count >= 3 }
        follow.cancel()
        XCTAssertTrue(asked, "asked again while the house is starting: \(calls.seen)")
        XCTAssertEqual(try XCTUnwrap(keys.enrolment(for: home)).noisePrivate, before.noisePrivate)
        XCTAssertEqual(keys.pqPin(for: home)?.speaks, true)
        XCTAssertFalse(keys.pqLink(for: home).broken)
        XCTAssertFalse(keys.pqLink(for: home).houseCheckFailed)
        XCTAssertFalse(m.maybeLapsed)
        XCTAssertEqual(m.futureProofLine, chat)
        XCTAssertEqual(m.status?.keys, .notChecked("unsigned"))
    }

    // MARK: 3. a DAC1 close during startup

    /// An unpinned phone whose DAC2 attempt is refused and whose DAC1 fallback
    /// is closed too (the starting house): that close breaks no pin.
    func testARefusedDac2AndAClosedDac1DuringStartupDoNotBreakAPin() async throws {
        try requireMlKem()
        let house = FakeAwayHouse()
        await house.setDac2(.off)
        await house.setSilent(true)
        let transport = FakeAwayTransport(house: house)
        let keys = AwayKeyStore()
        keys.keep(await fakeEnrolment(house: house, server: home))
        let c = AwayChatController(keys: keys, transport: transport, version: "1.6.0", server: { home })
        c.homeChanged(atHome: false)
        c.chatOpened()
        let ended = await awayEventually(5) { if case .failed = c.phase { return true } else { return false } }
        XCTAssertTrue(ended, "\(c.phase)")
        XCTAssertEqual(transport.opens, 2, "DAC2, then DAC1 (unpinned)")
        XCTAssertFalse(keys.pqLink(for: home).broken, "the startup close is not a pin break")
        XCTAssertNotEqual(keys.pqPin(for: home)?.speaks, true)
        XCTAssertNil(keys.pqLink(for: home).lastDAC2, "no connection was made")
        XCTAssertNotEqual(c.phase, .failed(AwayStrings.futureProofLost))
        XCTAssertTrue(keys.needsRecheck(home), "asked at the next visit home, as for any silence")
        c.activeChanged(false)
    }

    // MARK: the home check before the house's version is known

    private final class Version: @unchecked Sendable { var value: String? }

    /// Enrolled, the status signing v1, and a version that arrives later.
    private func enrolledWithLateVersion(_ keys: AwayKeyStore) async -> (AwayModel, Version) {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answer("POST /api/away/enroll", enrolAnswer(house, state: "ready"))
        let (m, _) = awayModel(house, keys: keys, calls: calls)
        let version = Version()
        m.serverVersion = { version.value }
        await m.turnOn()
        XCTAssertNotNil(keys.enrolment(for: home))
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":true,"state":"ready"}"#)
        return (m, version)
    }

    func testAPinnedPhoneIsNotBrokenByAV1DocumentBeforeTheVersionArrives() async {
        let keys = AwayKeyStore()
        let (m, version) = await enrolledWithLateVersion(keys)
        keys.pinHandshake(server: home)
        keys.recordConnection(server: home, dac2: true)
        await m.checkAtHome(force: true)
        XCTAssertFalse(keys.pqLink(for: home).broken, "unknown version: not decided")
        XCTAssertNotEqual(m.futureProofLine, lost, "never 'used to have' on an unknown version")
        XCTAssertTrue(keys.needsRecheck(home), "asked again")
        version.value = "1.6.0"
        await m.serverVersionArrived()
        XCTAssertTrue(keys.pqLink(for: home).broken)
        XCTAssertTrue(keys.pqLink(for: home).houseCheckFailed)
        XCTAssertEqual(m.futureProofLine, failed)
        XCTAssertFalse(keys.needsRecheck(home))
    }

    func testANeverPinnedPhoneIsRecheckedWhenTheVersionArrives() async {
        let keys = AwayKeyStore()
        let (m, version) = await enrolledWithLateVersion(keys)
        keys.recordConnection(server: home, dac2: false)
        await m.checkAtHome(force: true)
        XCTAssertFalse(keys.pqLink(for: home).houseCheckFailed)
        XCTAssertTrue(keys.needsRecheck(home), "not 'fine': asked again")
        version.value = "1.6.0"
        await m.serverVersionArrived()
        XCTAssertTrue(keys.pqLink(for: home).houseCheckFailed)
        XCTAssertEqual(m.futureProofLine, failed)
        XCTAssertFalse(keys.needsRecheck(home))
    }

    func testAnOlderVersionWhenItArrivesKeepsTheOldWording() async {
        let keys = AwayKeyStore()
        let (m, version) = await enrolledWithLateVersion(keys)
        keys.pinHandshake(server: home)
        keys.recordConnection(server: home, dac2: true)
        await m.checkAtHome(force: true)
        version.value = "1.5.1"
        await m.serverVersionArrived()
        XCTAssertTrue(keys.pqLink(for: home).broken)
        XCTAssertFalse(keys.pqLink(for: home).houseCheckFailed)
        XCTAssertEqual(m.futureProofLine, lost)
    }

    /// IOS-FIXES-8: while the version is unknown the card says the neutral
    /// line, whether the phone is pinned or never pinned; a link already
    /// marked broken by an earlier run wins over it (see the broken-wins
    /// test); once the version arrives the real line shows.
    func testWhileTheVersionIsUnknownTheCardSaysTheNeutralLine() async {
        let checking = AwayStrings.checkingHouse
        XCTAssertEqual(checking, "Checking your house\u{2026}")

        let keys = AwayKeyStore()
        let (m, version) = await enrolledWithLateVersion(keys)
        keys.recordConnection(server: home, dac2: false)
        await m.checkAtHome(force: true)
        XCTAssertEqual(m.futureProofLine, checking, "never 'needs an update' on an unknown version")
        version.value = "1.6.0"
        await m.serverVersionArrived()
        XCTAssertEqual(m.futureProofLine, failed)

        let pinnedKeys = AwayKeyStore()
        let (p, _) = await enrolledWithLateVersion(pinnedKeys)
        pinnedKeys.pinHandshake(server: home)
        pinnedKeys.recordConnection(server: home, dac2: true)
        await p.checkAtHome(force: true)
        XCTAssertEqual(p.futureProofLine, checking)
        for line in [lost, failed, AwayStrings.futureProofNeedsUpdate] {
            XCTAssertNotEqual(p.futureProofLine, line)
        }
    }

    /// R8 IOS-FIXES-8 wording: a pin already marked broken shows its broken
    /// line even while the version is unknown, not "Checking".
    func testAStoredBrokenLinkWinsOverTheCheckingLine() async {
        let keys = AwayKeyStore()
        let (p, _) = await enrolledWithLateVersion(keys)
        keys.pinHandshake(server: home)
        keys.recordConnection(server: home, dac2: true)
        keys.markPinBroken(server: home, cause: .homeV1Document(houseCheckFailed: true))
        await p.checkAtHome(force: true)
        XCTAssertNotEqual(p.futureProofLine, AwayStrings.checkingHouse)
        XCTAssertEqual(p.futureProofLine, failed)
    }

    // MARK: chat off clears the stored card state

    func testTurningChatOffClearsTheStoredCardState() async {
        let keys = AwayKeyStore()
        let (m, _) = await enrolledWithLateVersion(keys)
        keys.pinHandshake(server: home)
        keys.recordConnection(server: home, dac2: true)
        keys.markPinBroken(server: home, cause: .homeV1Document(houseCheckFailed: true))
        XCTAssertTrue(keys.pqLink(for: home).broken)
        await m.turnOff()
        XCTAssertNil(keys.enrolment(for: home))
        XCTAssertNil(m.futureProofLine)
        // Turned on again: nothing of the old record is there.
        await m.turnOn()
        XCTAssertNotNil(keys.enrolment(for: home))
        let link = keys.pqLink(for: home)
        XCTAssertNil(link.lastDAC2)
        XCTAssertFalse(link.broken)
        XCTAssertFalse(link.houseCheckFailed)
        XCTAssertNotEqual(keys.pqPin(for: home)?.speaks, true)
    }
}
