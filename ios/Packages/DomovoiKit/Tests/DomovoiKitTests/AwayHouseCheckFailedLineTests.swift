import Foundation
import XCTest
@testable import DomovoiKit

private let home = "http://192.168.1.20:6369"

/// 160-0049: a house that is 1.6.0 or later and still signs a v1 away
/// document at the home check failed its own start-up DAC2 check. The card
/// says so, in the owner's words, instead of the "needs an update" line (not
/// pinned) or the "used to have" line (pinned, broken by that document).
@MainActor
final class AwayHouseCheckFailedLineTests: XCTestCase {

    private let failed = "Your house couldn't turn on future-proof chat \u{2014} restarting it usually fixes this"
    private let needsUpdate = "Your house needs a Domovoi update for future-proof chat from away. Chat still works and is still encrypted."
    private let lost = "Your house used to have future-proof protection and now doesn't. Connect on your home Wi-Fi to check it."
    private let chat = "Chat from away is future-proof."

    func testTheLineIsTheOwnersWordsExactly() {
        XCTAssertEqual(AwayStrings.futureProofHouseCheckFailed, failed)
        XCTAssertTrue(AwayStrings.futureProofHouseCheckFailed.contains("\u{2014}"))
        XCTAssertFalse(AwayStrings.futureProofHouseCheckFailed.lowercased().contains("quantum"))
    }

    func testTheLinePickerPutsItInsteadOfLines2And3Only() {
        func line(_ p: Bool, _ d: Bool?, _ b: Bool, _ f: Bool) -> String? {
            AwayStrings.futureProofLine(pinned: p, lastConnectionDAC2: d, broken: b, houseCheckFailed: f)
        }
        XCTAssertEqual(line(false, false, false, true), failed, "instead of line 2")
        XCTAssertEqual(line(false, false, false, false), needsUpdate)
        XCTAssertEqual(line(true, true, true, true), failed, "instead of line 3")
        XCTAssertEqual(line(true, true, true, false), lost)
        XCTAssertEqual(line(true, true, false, false), chat)
        XCTAssertNil(line(false, nil, false, true), "nothing connected yet: nothing said")
    }

    // MARK: the version compare

    func testTheVersionCompare() {
        XCTAssertTrue(AwayHouseVersion.atLeast160("1.6.0"))
        XCTAssertTrue(AwayHouseVersion.atLeast160("1.6.0-rc1"), "a suffix is ignored")
        XCTAssertTrue(AwayHouseVersion.atLeast160("1.6.1"))
        XCTAssertTrue(AwayHouseVersion.atLeast160("1.10.0"), "numeric, not text: 10 > 6")
        XCTAssertTrue(AwayHouseVersion.atLeast160("2.0.0"))
        XCTAssertTrue(AwayHouseVersion.atLeast160("v1.6.0+build5"))
        XCTAssertFalse(AwayHouseVersion.atLeast160("1.5.1"))
        XCTAssertFalse(AwayHouseVersion.atLeast160("1.5.99"))
        XCTAssertFalse(AwayHouseVersion.atLeast160("0.9.0"))
        XCTAssertFalse(AwayHouseVersion.atLeast160(nil), "unknown")
        XCTAssertFalse(AwayHouseVersion.atLeast160(""))
        XCTAssertFalse(AwayHouseVersion.atLeast160("dev"))
        XCTAssertFalse(AwayHouseVersion.atLeast160("1.x.0"))
        XCTAssertEqual(AwayHouseVersion.parse("1.6.0-rc1"), [1, 6, 0])
        XCTAssertEqual(AwayHouseVersion.parse("1.10"), [1, 10, 0])
    }

    // MARK: the home check, end to end

    /// Enrolled through the model (so the fake house signs for this phone).
    private func enrolled(_ keys: AwayKeyStore, version: String?) async -> (AwayModel, AwayCalls) {
        let house = FakeAwayHouse()
        let calls = AwayCalls()
        calls.answer("POST /api/away/enroll", enrolAnswer(house, state: "ready"))
        let (m, _) = awayModel(house, keys: keys, calls: calls)
        m.serverVersion = { version }
        await m.turnOn()
        XCTAssertNotNil(keys.enrolment(for: home))
        calls.answer("GET /api/away/status", #"{"house":"on","enrolled":true,"state":"ready"}"#)
        return (m, calls)
    }

    func testUnpinnedHouseOf160SigningV1ShowsTheNewLine() async {
        let keys = AwayKeyStore()
        let (m, _) = await enrolled(keys, version: "1.6.0")
        keys.recordConnection(server: home, dac2: false)
        XCTAssertEqual(m.futureProofLine, needsUpdate, "before the home check")
        await m.checkAtHome(force: true)
        XCTAssertEqual(m.futureProofLine, failed)
        XCTAssertNil(keys.pqPin(for: home).flatMap { $0.speaks ? $0 : nil }, "still not pinned")
    }

    func testUnpinnedHouseBelow160OrUnknownKeepsLine2() async {
        for version in ["1.5.1", nil, "dev"] as [String?] {
            let keys = AwayKeyStore()
            let (m, _) = await enrolled(keys, version: version)
            keys.recordConnection(server: home, dac2: false)
            await m.checkAtHome(force: true)
            // An unknown version is not decided (IOS-FIXES-8): the neutral
            // line until it arrives; the older wording for a known older one.
            XCTAssertEqual(m.futureProofLine, version == nil ? AwayStrings.checkingHouse : needsUpdate,
                           "\(version ?? "nil")")
        }
    }

    func testPinnedAndBrokenByAV1DocumentFromA160HouseShowsTheNewLine() async {
        let keys = AwayKeyStore()
        let (m, _) = await enrolled(keys, version: "1.10.0")
        keys.pinHandshake(server: home)
        keys.recordConnection(server: home, dac2: true)
        XCTAssertEqual(m.futureProofLine, chat)
        await m.checkAtHome(force: true)
        XCTAssertEqual(m.futureProofLine, failed, "instead of the used-to-have line")
        XCTAssertTrue(keys.pqLink(for: home).broken, "the pin stays broken")
        XCTAssertEqual(keys.pqPin(for: home)?.speaks, true, "and the house stays pinned: no DAC1")
        // A later DAC2 connection clears it like the others.
        keys.recordConnection(server: home, dac2: true)
        XCTAssertEqual(m.futureProofLine, chat)
        XCTAssertFalse(keys.pqLink(for: home).houseCheckFailed)
    }

    func testPinnedAndBrokenByAV1DocumentFromAnOlderHouseKeepsLine3() async {
        let keys = AwayKeyStore()
        let (m, _) = await enrolled(keys, version: "1.5.1")
        keys.pinHandshake(server: home)
        keys.recordConnection(server: home, dac2: true)
        await m.checkAtHome(force: true)
        XCTAssertTrue(keys.pqLink(for: home).broken)
        XCTAssertEqual(m.futureProofLine, lost)
    }

    func testBrokenByACloseSeenOnlyAwayKeepsLine3() async {
        let keys = AwayKeyStore()
        let (m, _) = await enrolled(keys, version: "1.6.0")
        keys.pinHandshake(server: home)
        keys.recordConnection(server: home, dac2: true)
        keys.markPinBroken(server: home)   // .dac2Unanswered, away
        XCTAssertEqual(m.futureProofLine, lost, "even from a 1.6.0 house: no home check has seen v1")
    }

    func testAChangedCommitmentKeepsLine3AndTakesTheNewCauseAway() async {
        let keys = AwayKeyStore()
        let (m, _) = await enrolled(keys, version: "1.6.0")
        keys.pinHandshake(server: home)
        keys.recordConnection(server: home, dac2: true)
        keys.markPinBroken(server: home, cause: .homeV1Document(houseCheckFailed: true))
        XCTAssertEqual(m.futureProofLine, failed)
        keys.markPinBroken(server: home, cause: .homeCommitmentChanged)
        XCTAssertEqual(m.futureProofLine, lost)
        // An away-only close after a home-check cause doesn't change what is known.
        keys.markPinBroken(server: home, cause: .homeV1Document(houseCheckFailed: true))
        keys.markPinBroken(server: home)
        XCTAssertEqual(m.futureProofLine, failed)
    }

    func testAV2DocumentAtHomeClearsIt() async {
        let keys = AwayKeyStore()
        let (m, _) = await enrolled(keys, version: "1.6.0")
        keys.recordConnection(server: home, dac2: false)
        keys.markHouseCheckFailed(server: home)
        XCTAssertEqual(m.futureProofLine, failed)
        keys.clearPinBroken(server: home)   // what a verified v2 document does
        XCTAssertFalse(keys.pqLink(for: home).houseCheckFailed)
        XCTAssertEqual(m.futureProofLine, needsUpdate)
        // A DAC2 connection too.
        keys.markHouseCheckFailed(server: home)
        keys.recordConnection(server: home, dac2: true)
        XCTAssertFalse(keys.pqLink(for: home).houseCheckFailed)
    }

    func testTheCauseIsNeverWrittenFromAFailedRead() async {
        let items = PinFaultKeychain()
        let keys = AwayKeyStore(items: items)
        keys.keep(await fakeEnrolment(house: FakeAwayHouse(), server: home))
        keys.pinHandshake(server: home)
        keys.recordConnection(server: home, dac2: true)
        let written = items.writes.count
        items.failPinReads = true
        keys.markHouseCheckFailed(server: home)
        keys.markPinBroken(server: home, cause: .homeV1Document(houseCheckFailed: true))
        XCTAssertEqual(items.writes.count, written, "no write after a failed read")
        items.failPinReads = false
        XCTAssertFalse(keys.pqLink(for: home).broken)
        XCTAssertFalse(keys.pqLink(for: home).houseCheckFailed)
        XCTAssertEqual(keys.pqPin(for: home)?.speaks, true)
    }
}
